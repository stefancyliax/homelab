#!/usr/bin/env python3
"""Watchlist and offer-history state manager and CLI for product-deal-finder.

Manages two JSON files under STATE_DIR (default `/home/kay/.local/state/product-deal-finder`):
  - `watchlist.json`: tracked products with condition, price target, and Matrix thread metadata.
  - `offers.json`: previously reported offers per product with their lowest reported price.

Subcommands:
  add           Add a tracked product (or update an existing entry for the same thread root).
  update        Update an existing tracked product by `--id` or `--thread-root`.
  record-offer  Record an observed offer in `offers.json` and update `baseline_price_eur`.
  pause         Pause tracking for a product.
  resume        Resume tracking for a paused product.
  remove        Remove a product from the watchlist (and its offer history unless `--keep-history`).
  list          List tracked products.
  show          Show a tracked product and its reported offer history.
  status        Show summary statistics for the watchlist and offer history.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any

DEFAULT_STATE_DIR = Path("/home/kay/.local/state/product-deal-finder")
DEFAULT_MIN_DISCOUNT_PCT = 5.0
PRICE_DROP_EPSILON = 0.005

VALID_CONDITIONS = frozenset({"new", "used", "any"})
VALID_TARGET_TYPES = frozenset({"none", "fixed", "relative"})
VALID_STATUSES = frozenset({"active", "paused"})

CONDITION_ALIASES: dict[str, str] = {
    "new": "new",
    "neu": "new",
    "neuware": "new",
    "ovp": "new",
    "used": "used",
    "gebraucht": "used",
    "secondhand": "used",
    "second-hand": "used",
    "second hand": "used",
    "refurbished": "used",
    "generalüberholt": "used",
    "any": "any",
    "both": "any",
    "egal": "any",
    "beides": "any",
    "neu oder gebraucht": "any",
    "new or used": "any",
}

TARGET_TYPE_ALIASES: dict[str, str] = {
    "none": "none",
    "lookup": "none",
    "lookup-only": "none",
    "once": "none",
    "kein": "none",
    "keine": "none",
    "keins": "none",
    "fixed": "fixed",
    "limit": "fixed",
    "max": "fixed",
    "fest": "fixed",
    "relative": "relative",
    "billiger": "relative",
    "cheaper": "relative",
    "discount": "relative",
    "market": "relative",
}

TRACKING_QUERY_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "ref",
        "ref_",
        "tag",
        "campid",
        "mkevt",
        "mkcid",
        "mkrid",
        "toolid",
        "customid",
        "srsltid",
        "psc",
        "qid",
        "sr",
        "sprefix",
        "dib",
        "dib_tag",
        "th",
        "mc_cid",
        "mc_eid",
        "igshid",
        "s",
        "si",
    }
)

TRACKING_QUERY_PREFIXES = (
    "utm_",
    "aff_",
    "affiliate",
    "pd_rd_",
    "pf_rd_",
    "pk_",
    "wt_",
    "icid",
)

_EBAY_ITEM_RE = re.compile(r"/itm/(?:[^/]+/)?(\d{6,})(?:/|$)")
_KLEINANZEIGEN_ID_RE = re.compile(r"/s-anzeige/(?:[^/]+/)?(\d{6,})(?:-\d+-\d+)?(?:/|$)")
_AMAZON_ASIN_RE = re.compile(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)", re.IGNORECASE)


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_state_dir(override: str | None = None) -> Path:
    if override:
        return Path(override)
    env_dir = os.environ.get("PRODUCT_DEAL_STATE_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return DEFAULT_STATE_DIR


def load_json_file(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return json.loads(json.dumps(default))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else json.loads(json.dumps(default))
    except Exception:
        return json.loads(json.dumps(default))


def save_json_file(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load_watchlist(state_dir: Path) -> dict[str, Any]:
    doc = load_json_file(state_dir / "watchlist.json", {"version": 1, "items": []})
    if not isinstance(doc.get("items"), list):
        doc["items"] = []
    return doc


def save_watchlist(state_dir: Path, doc: dict[str, Any]) -> None:
    save_json_file(state_dir / "watchlist.json", doc)


def load_offer_history(state_dir: Path) -> dict[str, Any]:
    doc = load_json_file(state_dir / "offers.json", {"version": 1, "products": {}})
    if not isinstance(doc.get("products"), dict):
        doc["products"] = {}
    return doc


def save_offer_history(state_dir: Path, doc: dict[str, Any]) -> None:
    save_json_file(state_dir / "offers.json", doc)


def normalize_condition(raw: str | None, *, default: str = "new") -> str:
    if raw is None or not str(raw).strip():
        return default
    key = re.sub(r"\s+", " ", str(raw).strip().lower())
    normalized = CONDITION_ALIASES.get(key)
    if normalized is None:
        raise ValueError(
            f"Unsupported condition {raw!r}; expected one of: new, used, any"
        )
    return normalized


def normalize_target_type(raw: str | None, *, default: str | None = None) -> str:
    if raw is None or not str(raw).strip():
        if default is not None:
            return default
        raise ValueError("target_type is required (none, fixed, or relative)")
    key = str(raw).strip().lower()
    normalized = TARGET_TYPE_ALIASES.get(key)
    if normalized is None:
        raise ValueError(
            f"Unsupported target type {raw!r}; expected 'none', 'fixed', or 'relative'"
        )
    return normalized


def parse_price_eur(raw: Any) -> float:
    """Parse a positive EUR price from float/int or localized string."""
    if isinstance(raw, bool):
        raise ValueError(f"Invalid price: {raw!r}")
    if isinstance(raw, (int, float)):
        value = float(raw)
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            raise ValueError("Price cannot be empty")
        cleaned = re.sub(r"(?i)\b(?:eur|euro|€)\b", "", cleaned)
        cleaned = cleaned.replace("€", "").replace("\u00a0", "").replace(" ", "").strip()
        if not cleaned:
            raise ValueError(f"Invalid price: {raw!r}")
        if "," in cleaned and "." in cleaned:
            if cleaned.rfind(",") > cleaned.rfind("."):
                # German style: 1.299,50
                cleaned = cleaned.replace(".", "").replace(",", ".")
            else:
                # US/UK style: 1,299.50
                cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            parts = cleaned.split(",")
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                cleaned = f"{parts[0]}.{parts[1]}"
            else:
                cleaned = cleaned.replace(",", "")
        try:
            value = float(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid price: {raw!r}") from exc
    else:
        raise ValueError(f"Invalid price type: {type(raw).__name__}")

    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"Price must be a positive number, got {raw!r}")
    return round(value, 2)


def parse_min_discount_pct(raw: Any, *, default: float = DEFAULT_MIN_DISCOUNT_PCT) -> float:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if isinstance(raw, bool):
        raise ValueError(f"Invalid min discount percentage: {raw!r}")
    if isinstance(raw, str):
        cleaned = raw.strip().rstrip("%").replace(",", ".").strip()
        value = float(cleaned)
    else:
        value = float(raw)
    if not math.isfinite(value) or value <= 0 or value >= 100:
        raise ValueError(f"min_discount_pct must be between 0 and 100, got {raw!r}")
    return round(value, 2)


def canonicalize_offer_key(url: str) -> str:
    """Create a stable deduplication key from an offer URL."""
    raw = str(url or "").strip()
    parsed = urllib.parse.urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Offer URL must be http(s): {url!r}")

    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]
    path = re.sub(r"/{2,}", "/", parsed.path or "/").rstrip("/") or "/"

    if host == "ebay.de" or host.startswith("ebay.") or host.endswith(".ebay.de"):
        match = _EBAY_ITEM_RE.search(path)
        if match:
            return f"ebay:itm:{match.group(1)}"

    if host == "kleinanzeigen.de" or host.endswith(".kleinanzeigen.de"):
        match = _KLEINANZEIGEN_ID_RE.search(path)
        if match:
            return f"kleinanzeigen:{match.group(1)}"

    if host == "amazon.de" or host.startswith("amazon."):
        match = _AMAZON_ASIN_RE.search(path)
        if match:
            return f"amazon:{host}:{match.group(1).upper()}"

    kept_params: list[tuple[str, str]] = []
    for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
        lower_key = key.lower()
        if lower_key in TRACKING_QUERY_PARAMS:
            continue
        if any(lower_key.startswith(prefix) for prefix in TRACKING_QUERY_PREFIXES):
            continue
        kept_params.append((key, val))
    kept_params.sort()

    query_str = urllib.parse.urlencode(kept_params)
    base = f"url:{scheme}://{host}{path}"
    return f"{base}?{query_str}" if query_str else base


def condition_matches(required: str, offer_condition: str | None) -> bool:
    req = normalize_condition(required, default="new")
    if req == "any":
        return True
    try:
        actual = normalize_condition(offer_condition, default="new")
    except ValueError:
        return False
    return actual == req


def parse_optional_shipping_eur(raw: Any) -> float | None:
    if raw is None or str(raw).strip() == "":
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Invalid shipping cost: {raw!r}")
    if isinstance(raw, (int, float)):
        val = float(raw)
    else:
        cleaned = re.sub(r"(?i)\b(?:eur|euro|€)\b", "", str(raw)).replace("€", "").strip()
        cleaned = cleaned.replace(",", ".")
        val = float(cleaned)
    if not math.isfinite(val) or val < 0:
        raise ValueError(f"Shipping cost must be >= 0, got {raw!r}")
    return round(val, 2)


def parse_optional_min_discount_pct(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, str) and raw.strip().lower() in {"", "none", "null", "clear"}:
        return None
    return parse_min_discount_pct(raw)


def parse_optional_baseline_price_eur(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, str) and raw.strip().lower() in {"", "none", "null", "clear"}:
        return None
    return parse_price_eur(raw)


def evaluate_offer_price(
    item: dict[str, Any],
    price_eur: float,
    market_price_eur: float | None = None,
) -> tuple[bool, float | None, str]:
    """Check whether an item price (excl. shipping) meets the product's price rule."""
    target_type = normalize_target_type(item.get("target_type"), default="none")
    if target_type == "none":
        return False, None, "no_target"

    if target_type == "fixed":
        max_price_raw = item.get("max_price_eur")
        if max_price_raw is None:
            return False, None, "missing_max_price"
        max_price = parse_price_eur(max_price_raw)
        if price_eur <= max_price + 1e-9:
            savings_pct = round(((max_price - price_eur) / max_price) * 100.0, 2)
            return True, savings_pct, "at_or_below_limit"
        return False, None, "above_limit"

    # Relative ("billiger") target:
    # 1. If baseline_price_eur is set and no explicit min_discount_pct is configured,
    #    match any offer strictly cheaper than baseline_price_eur (excl. shipping).
    # 2. If baseline_price_eur is set and an explicit min_discount_pct is configured
    #    (e.g. "10% billiger"), require at least that percentage below baseline_price_eur.
    # 3. If no baseline_price_eur is anchored, fall back to market_price_eur with
    #    min_discount_pct (default 5%).
    baseline_raw = item.get("baseline_price_eur")
    explicit_discount_raw = item.get("min_discount_pct")
    explicit_discount = (
        parse_min_discount_pct(explicit_discount_raw)
        if explicit_discount_raw is not None and str(explicit_discount_raw).strip() != ""
        else None
    )

    if baseline_raw is not None and str(baseline_raw).strip() != "":
        baseline = parse_price_eur(baseline_raw)
        savings_pct = round(((baseline - price_eur) / baseline) * 100.0, 2)
        if explicit_discount is None:
            if price_eur < baseline - PRICE_DROP_EPSILON:
                return True, savings_pct, "below_baseline"
            return False, savings_pct, "not_below_baseline"
        if savings_pct + 1e-9 >= explicit_discount:
            return True, savings_pct, "below_baseline_discount"
        return False, savings_pct, "discount_too_small"

    if market_price_eur is None:
        return False, None, "missing_market_price"
    market = parse_price_eur(market_price_eur)
    min_discount = (
        explicit_discount if explicit_discount is not None else DEFAULT_MIN_DISCOUNT_PCT
    )
    discount_pct = round(((market - price_eur) / market) * 100.0, 2)
    if discount_pct + 1e-9 >= min_discount:
        return True, discount_pct, "below_market_threshold"
    return False, discount_pct, "discount_too_small"


def filter_and_deduplicate_offers(
    item: dict[str, Any],
    offers: list[dict[str, Any]],
    history_doc: dict[str, Any],
    *,
    market_price_eur: float | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Apply condition, price-target, and lowest-price deduplication rules deterministically."""
    product_id = str(item.get("id", ""))
    required_condition = normalize_condition(item.get("condition"), default="new")
    products = history_doc.get("products") if isinstance(history_doc.get("products"), dict) else {}
    product_hist = products.get(product_id) if isinstance(products.get(product_id), dict) else {}
    seen_offers = product_hist.get("offers") if isinstance(product_hist.get("offers"), dict) else {}

    best_by_key: dict[str, dict[str, Any]] = {}
    rejected: list[dict[str, Any]] = []
    skipped_duplicate: list[dict[str, Any]] = []

    for raw_offer in offers:
        if not isinstance(raw_offer, dict):
            continue
        url = str(raw_offer.get("url", "")).strip()
        try:
            offer_key = canonicalize_offer_key(url)
        except ValueError as exc:
            rejected.append({"offer": raw_offer, "reason": f"invalid_url: {exc}"})
            continue

        try:
            price_eur = parse_price_eur(raw_offer.get("price_eur"))
        except ValueError as exc:
            rejected.append({"offer": raw_offer, "reason": f"invalid_price: {exc}"})
            continue

        raw_shipping = raw_offer.get("shipping_eur")
        shipping_eur: float | None = None
        if raw_shipping is not None and str(raw_shipping).strip() != "":
            try:
                if isinstance(raw_shipping, (int, float)) and not isinstance(raw_shipping, bool):
                    val = float(raw_shipping)
                else:
                    val = float(str(raw_shipping).replace("€", "").replace(",", ".").strip())
                if math.isfinite(val) and val >= 0:
                    shipping_eur = round(val, 2)
            except ValueError:
                shipping_eur = None

        offer_cond_raw = raw_offer.get("condition")
        if not condition_matches(required_condition, offer_cond_raw):
            rejected.append(
                {
                    "offer": raw_offer,
                    "offer_key": offer_key,
                    "reason": f"condition_mismatch (wanted {required_condition}, got {offer_cond_raw!r})",
                }
            )
            continue
        offer_condition = normalize_condition(offer_cond_raw, default="new")

        matches_price, pct_metric, price_reason = evaluate_offer_price(
            item, price_eur, market_price_eur=market_price_eur
        )
        if not matches_price:
            rejected.append(
                {
                    "offer": raw_offer,
                    "offer_key": offer_key,
                    "price_eur": price_eur,
                    "reason": price_reason,
                }
            )
            continue

        candidate = {
            "offer_key": offer_key,
            "title": str(raw_offer.get("title") or item.get("name") or "Offer").strip(),
            "merchant": str(raw_offer.get("merchant") or "Unknown").strip(),
            "price_eur": price_eur,
            "shipping_eur": shipping_eur,
            "condition": offer_condition,
            "url": url,
            "notes": str(raw_offer.get("notes") or "").strip(),
            "price_rule_reason": price_reason,
            "discount_pct": pct_metric,
        }

        existing_in_batch = best_by_key.get(offer_key)
        if existing_in_batch is None or price_eur < existing_in_batch["price_eur"]:
            best_by_key[offer_key] = candidate

    accepted: list[dict[str, Any]] = []
    for offer_key, cand in best_by_key.items():
        prior = seen_offers.get(offer_key)
        if isinstance(prior, dict) and prior.get("lowest_reported_price_eur") is not None:
            prev_lowest = float(prior["lowest_reported_price_eur"])
            if cand["price_eur"] < prev_lowest - PRICE_DROP_EPSILON:
                cand["dedup_status"] = "price_drop"
                cand["previous_price_eur"] = round(prev_lowest, 2)
                accepted.append(cand)
            else:
                skipped_duplicate.append(
                    {
                        **cand,
                        "dedup_status": "already_reported",
                        "previous_price_eur": round(prev_lowest, 2),
                    }
                )
        else:
            cand["dedup_status"] = "new_offer"
            cand["previous_price_eur"] = None
            accepted.append(cand)

    accepted.sort(key=lambda x: (x["price_eur"], x["merchant"].lower(), x["title"].lower()))
    return {
        "accepted": accepted,
        "rejected": rejected,
        "skipped_duplicate": skipped_duplicate,
    }


def record_reported_offers(
    history_doc: dict[str, Any],
    product_id: str,
    accepted_offers: list[dict[str, Any]],
    *,
    now_iso: str | None = None,
) -> None:
    """Persist reported offers and update their lowest reported price."""
    ts = now_iso or utc_now_iso()
    products = history_doc.setdefault("products", {})
    product_entry = products.setdefault(product_id, {"offers": {}})
    offers_map = product_entry.setdefault("offers", {})

    for offer in accepted_offers:
        key = str(offer["offer_key"])
        price = round(float(offer["price_eur"]), 2)
        existing = offers_map.get(key)
        if isinstance(existing, dict):
            prev_lowest = float(existing.get("lowest_reported_price_eur", price))
            existing["lowest_reported_price_eur"] = round(min(prev_lowest, price), 2)
            existing["last_reported_at"] = ts
            existing["report_count"] = int(existing.get("report_count", 1)) + 1
            existing["url"] = offer.get("url", existing.get("url", ""))
            existing["merchant"] = offer.get("merchant", existing.get("merchant", ""))
            existing["title"] = offer.get("title", existing.get("title", ""))
            existing["condition"] = offer.get("condition", existing.get("condition", "new"))
            if "shipping_eur" in offer:
                existing["shipping_eur"] = offer.get("shipping_eur")
        else:
            offers_map[key] = {
                "offer_key": key,
                "url": offer.get("url", ""),
                "merchant": offer.get("merchant", ""),
                "title": offer.get("title", ""),
                "condition": offer.get("condition", "new"),
                "shipping_eur": offer.get("shipping_eur"),
                "lowest_reported_price_eur": price,
                "first_reported_at": ts,
                "last_reported_at": ts,
                "report_count": 1,
            }


def build_offer_record(
    *,
    url: str,
    price: Any,
    merchant: str | None = None,
    title: str | None = None,
    condition: str | None = None,
    shipping: Any = None,
    notes: str | None = None,
    default_title: str = "Offer",
    default_condition: str = "new",
) -> dict[str, Any]:
    """Validate and normalize an observed offer for storage in `offers.json`."""
    raw_url = str(url or "").strip()
    offer_key = canonicalize_offer_key(raw_url)
    price_eur = parse_price_eur(price)
    shipping_eur = parse_optional_shipping_eur(shipping)
    fallback_cond = default_condition if default_condition in {"new", "used"} else "new"
    offer_condition = normalize_condition(condition, default=fallback_cond)
    if offer_condition == "any":
        offer_condition = fallback_cond
    return {
        "offer_key": offer_key,
        "url": raw_url,
        "merchant": str(merchant or "Unknown").strip() or "Unknown",
        "title": str(title or default_title).strip() or default_title,
        "condition": offer_condition,
        "price_eur": price_eur,
        "shipping_eur": shipping_eur,
        "notes": str(notes or "").strip(),
    }


def next_item_id(items: list[dict[str, Any]]) -> str:
    used: list[int] = []
    for item in items:
        match = re.fullmatch(r"deal-(\d+)", str(item.get("id", "")))
        if match:
            used.append(int(match.group(1)))
    return f"deal-{(max(used) + 1) if used else 1}"


def find_item(
    items: list[dict[str, Any]],
    *,
    item_id: str | None = None,
    thread_root: str | None = None,
) -> dict[str, Any] | None:
    if item_id:
        for item in items:
            if item.get("id") == item_id:
                return item
    if thread_root:
        for item in items:
            if item.get("thread_root") == thread_root:
                return item
    return None


def _env_room_id(arg_val: str | None) -> str:
    val = (arg_val or os.environ.get("MATRIX_ROOM_ID", "")).strip()
    if not val or not val.startswith("!"):
        raise ValueError("Matrix room ID is required (--room-id or MATRIX_ROOM_ID)")
    return val


def _env_thread_root(arg_val: str | None, *, required: bool = True) -> str | None:
    val = (
        arg_val
        or os.environ.get("MATRIX_THREAD_ROOT", "")
        or os.environ.get("MATRIX_EVENT_ID", "")
    ).strip()
    if required and not val:
        raise ValueError(
            "Matrix thread root is required (--thread-root or MATRIX_THREAD_ROOT)"
        )
    return val or None


def cmd_add(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    doc = load_watchlist(state_dir)
    items: list[dict[str, Any]] = doc["items"]

    name = args.name.strip()
    if not name:
        raise ValueError("Product name cannot be empty")
    query = (args.query or name).strip()
    condition = normalize_condition(args.condition, default="new")
    min_discount_pct = parse_optional_min_discount_pct(args.min_discount)

    if args.target_type is not None:
        target_type = normalize_target_type(args.target_type)
    elif args.max_price is not None:
        target_type = "fixed"
    elif min_discount_pct is not None:
        target_type = "relative"
    else:
        target_type = "none"

    max_price_eur: float | None = None
    if target_type == "fixed":
        if args.max_price is None:
            raise ValueError("--max-price is required when --target-type is fixed")
        if min_discount_pct is not None:
            raise ValueError("--min-discount cannot be set when --target-type is fixed")
        max_price_eur = parse_price_eur(args.max_price)
    elif target_type == "relative":
        if args.max_price is not None:
            raise ValueError("--max-price cannot be set when --target-type is relative")
    else:
        if args.max_price is not None:
            raise ValueError("--max-price cannot be set when --target-type is none")
        if min_discount_pct is not None:
            raise ValueError("--min-discount cannot be set when --target-type is none")

    if args.status is not None:
        status = args.status.strip().lower()
        if status not in VALID_STATUSES:
            raise ValueError(f"Unsupported status {args.status!r}; expected active or paused")
    else:
        status = "paused" if target_type == "none" else "active"

    if target_type == "none" and status == "active":
        raise ValueError(
            "Cannot activate scheduled checks without a price target "
            "(set --target-type fixed --max-price <EUR> or --target-type relative)"
        )

    initial_offer: dict[str, Any] | None = None
    if args.offer_url is not None or args.offer_price is not None:
        if not args.offer_url:
            raise ValueError(
                "--offer-url is required when --offer-price is set "
                "(use --baseline-price if no offer URL is available)"
            )
        if args.offer_price is None:
            raise ValueError("--offer-price is required when --offer-url is set")
        initial_offer = build_offer_record(
            url=args.offer_url,
            price=args.offer_price,
            merchant=args.offer_merchant,
            title=args.offer_title,
            condition=args.offer_condition,
            shipping=args.offer_shipping,
            notes=args.offer_notes,
            default_title=name,
            default_condition=condition,
        )

    if args.baseline_price is not None:
        baseline_price_eur = parse_optional_baseline_price_eur(args.baseline_price)
    elif initial_offer is not None:
        baseline_price_eur = initial_offer["price_eur"]
    else:
        baseline_price_eur = None

    room_id = _env_room_id(args.room_id)
    thread_root = _env_thread_root(args.thread_root, required=True)
    assert thread_root is not None
    now = utc_now_iso()

    existing = find_item(items, thread_root=thread_root)
    if existing is not None:
        existing["name"] = name
        existing["query"] = query
        existing["condition"] = condition
        existing["target_type"] = target_type
        existing["max_price_eur"] = max_price_eur
        existing["min_discount_pct"] = min_discount_pct
        if args.baseline_price is not None or initial_offer is not None:
            existing["baseline_price_eur"] = baseline_price_eur
        elif "baseline_price_eur" not in existing:
            existing["baseline_price_eur"] = None
        existing["notes"] = (args.notes or "").strip()
        existing["room_id"] = room_id
        existing["status"] = status
        existing["updated_at"] = now
        save_watchlist(state_dir, doc)
        if initial_offer is not None:
            history = load_offer_history(state_dir)
            record_reported_offers(history, str(existing["id"]), [initial_offer], now_iso=now)
            save_offer_history(state_dir, history)
        out: dict[str, Any] = {"status": "updated", "item": existing}
        if initial_offer is not None:
            out["recorded_offer"] = initial_offer
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    entry = {
        "id": next_item_id(items),
        "name": name,
        "query": query,
        "condition": condition,
        "target_type": target_type,
        "max_price_eur": max_price_eur,
        "min_discount_pct": min_discount_pct,
        "baseline_price_eur": baseline_price_eur,
        "notes": (args.notes or "").strip(),
        "room_id": room_id,
        "thread_root": thread_root,
        "status": status,
        "created_at": now,
        "updated_at": now,
        "last_checked_at": None,
        "last_market_price_eur": None,
    }
    items.append(entry)
    save_watchlist(state_dir, doc)
    if initial_offer is not None:
        history = load_offer_history(state_dir)
        record_reported_offers(history, str(entry["id"]), [initial_offer], now_iso=now)
        save_offer_history(state_dir, history)
    out = {"status": "added", "item": entry}
    if initial_offer is not None:
        out["recorded_offer"] = initial_offer
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def _locate_target(doc: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    thread_root = _env_thread_root(args.thread_root, required=False) if not args.id else None
    item = find_item(doc["items"], item_id=args.id, thread_root=thread_root)
    if item is None:
        ref = args.id or thread_root or "(none)"
        raise ValueError(f"Tracked product not found for {ref}")
    return item


def cmd_update(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    doc = load_watchlist(state_dir)
    item = _locate_target(doc, args)
    prev_target_type = normalize_target_type(item.get("target_type"), default="none")

    if args.name is not None:
        name = args.name.strip()
        if not name:
            raise ValueError("Product name cannot be empty")
        item["name"] = name
        if args.query is None:
            item["query"] = name
    if args.query is not None:
        query = args.query.strip()
        if not query:
            raise ValueError("Search query cannot be empty")
        item["query"] = query
    if args.condition is not None:
        item["condition"] = normalize_condition(args.condition)
    if args.target_type is not None:
        item["target_type"] = normalize_target_type(args.target_type)
    if args.max_price is not None:
        item["max_price_eur"] = parse_price_eur(args.max_price)
        if args.target_type is None:
            item["target_type"] = "fixed"
    if args.min_discount is not None:
        parsed_discount = parse_optional_min_discount_pct(args.min_discount)
        item["min_discount_pct"] = parsed_discount
        if parsed_discount is not None and args.target_type is None and item.get("target_type") != "relative":
            item["target_type"] = "relative"
    elif args.target_type is not None and item["target_type"] == "relative":
        item["min_discount_pct"] = None
    if args.baseline_price is not None:
        item["baseline_price_eur"] = parse_optional_baseline_price_eur(args.baseline_price)
    if args.notes is not None:
        item["notes"] = args.notes.strip()

    target_type = normalize_target_type(item.get("target_type"), default="none")
    item["target_type"] = target_type
    if target_type == "none":
        item["max_price_eur"] = None
        item["min_discount_pct"] = None
    elif target_type == "relative":
        item["max_price_eur"] = None
    else:
        item["min_discount_pct"] = None
        if item.get("max_price_eur") is None:
            raise ValueError("Fixed target requires --max-price")

    if args.status is not None:
        status = args.status.strip().lower()
        if status not in VALID_STATUSES:
            raise ValueError(f"Unsupported status {args.status!r}; expected active or paused")
        item["status"] = status
    elif target_type == "none":
        item["status"] = "paused"
    elif prev_target_type == "none" and target_type in {"fixed", "relative"}:
        item["status"] = "active"

    if target_type == "none" and item.get("status") == "active":
        raise ValueError(
            "Cannot activate scheduled checks without a price target "
            "(set --target-type fixed --max-price <EUR> or --target-type relative)"
        )

    item["updated_at"] = utc_now_iso()
    save_watchlist(state_dir, doc)
    print(json.dumps({"status": "updated", "item": item}, indent=2, ensure_ascii=False))
    return 0


def cmd_record_offer(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    doc = load_watchlist(state_dir)
    item = _locate_target(doc, args)
    now = utc_now_iso()

    offer = build_offer_record(
        url=args.url,
        price=args.price,
        merchant=args.merchant,
        title=args.title,
        condition=args.condition,
        shipping=args.shipping,
        notes=args.notes,
        default_title=str(item.get("name") or "Offer"),
        default_condition=str(item.get("condition") or "new"),
    )

    history = load_offer_history(state_dir)
    record_reported_offers(history, str(item["id"]), [offer], now_iso=now)
    save_offer_history(state_dir, history)

    if not args.no_baseline:
        prev_baseline = item.get("baseline_price_eur")
        if args.replace_baseline or prev_baseline is None:
            item["baseline_price_eur"] = offer["price_eur"]
        else:
            item["baseline_price_eur"] = round(min(float(prev_baseline), offer["price_eur"]), 2)
        item["updated_at"] = now
        save_watchlist(state_dir, doc)

    print(
        json.dumps(
            {"status": "recorded", "item": item, "offer": offer},
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_set_status(args: argparse.Namespace, new_status: str) -> int:
    state_dir = get_state_dir(args.state_dir)
    doc = load_watchlist(state_dir)
    item = _locate_target(doc, args)
    if new_status == "active" and normalize_target_type(item.get("target_type"), default="none") == "none":
        raise ValueError(
            "Cannot resume scheduled checks without a price target; "
            "run 'update' with --max-price or --target-type relative first"
        )
    item["status"] = new_status
    item["updated_at"] = utc_now_iso()
    save_watchlist(state_dir, doc)
    print(json.dumps({"status": new_status, "item": item}, indent=2, ensure_ascii=False))
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    doc = load_watchlist(state_dir)
    item = _locate_target(doc, args)
    item_id = str(item["id"])
    doc["items"] = [x for x in doc["items"] if x.get("id") != item_id]
    save_watchlist(state_dir, doc)

    if not args.keep_history:
        history = load_offer_history(state_dir)
        if item_id in history.get("products", {}):
            del history["products"][item_id]
            save_offer_history(state_dir, history)

    print(json.dumps({"status": "removed", "item": item}, indent=2, ensure_ascii=False))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    doc = load_watchlist(state_dir)
    items = doc["items"]
    if args.status and args.status != "all":
        items = [x for x in items if x.get("status") == args.status]
    if args.thread_root:
        items = [x for x in items if x.get("thread_root") == args.thread_root]
    print(json.dumps({"count": len(items), "items": items}, indent=2, ensure_ascii=False))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    doc = load_watchlist(state_dir)
    item = _locate_target(doc, args)
    history = load_offer_history(state_dir)
    product_hist = history.get("products", {}).get(item["id"], {"offers": {}})
    offers = list(product_hist.get("offers", {}).values())
    offers.sort(key=lambda x: float(x.get("lowest_reported_price_eur", 0.0)))
    print(
        json.dumps(
            {
                "item": item,
                "reported_offers_count": len(offers),
                "reported_offers": offers,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state_dir = get_state_dir(args.state_dir)
    doc = load_watchlist(state_dir)
    history = load_offer_history(state_dir)
    items = doc["items"]
    active = sum(1 for x in items if x.get("status") == "active")
    paused = sum(1 for x in items if x.get("status") == "paused")
    total_offers = sum(
        len(p.get("offers", {}))
        for p in history.get("products", {}).values()
        if isinstance(p, dict)
    )
    print(
        json.dumps(
            {
                "state_dir": str(state_dir),
                "total_items": len(items),
                "active_items": active,
                "paused_items": paused,
                "tracked_reported_offers": total_offers,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="product-deal-finder")
    parser.add_argument("--state-dir", default=None, help="Override state directory")
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="Add or update a tracked product for a Matrix thread")
    p_add.add_argument("--name", required=True, help="Human-readable product name")
    p_add.add_argument("--query", default=None, help="Optional search query override")
    p_add.add_argument(
        "--condition",
        default="new",
        help="Product condition: new, used, or any (default: new)",
    )
    p_add.add_argument(
        "--target-type",
        default=None,
        help="Target type: none (lookup only, paused), fixed (price limit), or relative ('billiger')",
    )
    p_add.add_argument(
        "--max-price",
        default=None,
        help="Maximum item price in EUR excluding shipping (implies fixed target)",
    )
    p_add.add_argument(
        "--min-discount",
        default=None,
        help="Optional explicit discount %% for relative targets (omit for strict below-baseline)",
    )
    p_add.add_argument(
        "--baseline-price",
        default=None,
        help="Optional cheapest known item price in EUR excluding shipping",
    )
    p_add.add_argument(
        "--offer-price",
        default=None,
        help="Item price in EUR excluding shipping for an initially found offer to record",
    )
    p_add.add_argument(
        "--offer-url",
        default=None,
        help="URL of an initially found offer to record in offers.json",
    )
    p_add.add_argument("--offer-merchant", default=None, help="Shop or platform name of the initial offer")
    p_add.add_argument("--offer-title", default=None, help="Listing title of the initial offer")
    p_add.add_argument("--offer-condition", default=None, help="Condition of the initial offer (new or used)")
    p_add.add_argument("--offer-shipping", default=None, help="Optional shipping cost in EUR for the initial offer")
    p_add.add_argument("--offer-notes", default="", help="Optional note for the initial offer")
    p_add.add_argument("--notes", default="", help="Optional extra constraints or variant details")
    p_add.add_argument(
        "--status",
        default=None,
        help="Optional status override: active or paused (defaults to paused for target-type none, active otherwise)",
    )
    p_add.add_argument("--room-id", default=None, help="Matrix room ID (defaults to MATRIX_ROOM_ID)")
    p_add.add_argument(
        "--thread-root",
        default=None,
        help="Matrix thread root event ID (defaults to MATRIX_THREAD_ROOT or MATRIX_EVENT_ID)",
    )
    p_add.set_defaults(func=cmd_add)

    p_upd = sub.add_parser("update", help="Update an existing tracked product")
    p_upd.add_argument("--id", default=None, help="Product ID (e.g. deal-1)")
    p_upd.add_argument(
        "--thread-root",
        default=None,
        help="Matrix thread root event ID (defaults to MATRIX_THREAD_ROOT)",
    )
    p_upd.add_argument("--name", default=None, help="New product name")
    p_upd.add_argument("--query", default=None, help="New search query")
    p_upd.add_argument("--condition", default=None, help="New condition: new, used, or any")
    p_upd.add_argument("--target-type", default=None, help="New target type: none, fixed, or relative")
    p_upd.add_argument("--max-price", default=None, help="New max price in EUR excl. shipping")
    p_upd.add_argument(
        "--min-discount",
        default=None,
        help="New explicit min discount %% for relative target (or 'none' to clear)",
    )
    p_upd.add_argument(
        "--baseline-price",
        default=None,
        help="New baseline item price in EUR excl. shipping (or 'none' to clear)",
    )
    p_upd.add_argument("--notes", default=None, help="New notes")
    p_upd.add_argument("--status", default=None, help="New status: active or paused")
    p_upd.set_defaults(func=cmd_update)

    p_rec = sub.add_parser(
        "record-offer",
        help="Record an observed offer in offers.json and anchor baseline_price_eur",
    )
    p_rec.add_argument("--id", default=None, help="Product ID (e.g. deal-1)")
    p_rec.add_argument(
        "--thread-root",
        default=None,
        help="Matrix thread root event ID (defaults to MATRIX_THREAD_ROOT or MATRIX_EVENT_ID)",
    )
    p_rec.add_argument("--price", required=True, help="Item price in EUR excluding shipping")
    p_rec.add_argument("--url", required=True, help="Offer URL")
    p_rec.add_argument("--merchant", default="Unknown", help="Shop or platform name")
    p_rec.add_argument("--title", default=None, help="Listing title")
    p_rec.add_argument("--condition", default=None, help="Offer condition: new or used")
    p_rec.add_argument("--shipping", default=None, help="Optional shipping cost in EUR")
    p_rec.add_argument("--notes", default="", help="Optional offer note")
    p_rec.add_argument(
        "--no-baseline",
        action="store_true",
        help="Record in offers.json without updating baseline_price_eur",
    )
    p_rec.add_argument(
        "--replace-baseline",
        action="store_true",
        help="Overwrite baseline_price_eur even if higher than existing baseline",
    )
    p_rec.set_defaults(func=cmd_record_offer)

    p_pause = sub.add_parser("pause", help="Pause tracking for a product")
    p_pause.add_argument("--id", default=None, help="Product ID (e.g. deal-1)")
    p_pause.add_argument("--thread-root", default=None, help="Matrix thread root event ID")
    p_pause.set_defaults(func=lambda a: cmd_set_status(a, "paused"))

    p_resume = sub.add_parser("resume", help="Resume tracking for a paused product")
    p_resume.add_argument("--id", default=None, help="Product ID (e.g. deal-1)")
    p_resume.add_argument("--thread-root", default=None, help="Matrix thread root event ID")
    p_resume.set_defaults(func=lambda a: cmd_set_status(a, "active"))

    p_rm = sub.add_parser("remove", help="Remove a product from the watchlist")
    p_rm.add_argument("--id", default=None, help="Product ID (e.g. deal-1)")
    p_rm.add_argument("--thread-root", default=None, help="Matrix thread root event ID")
    p_rm.add_argument(
        "--keep-history",
        action="store_true",
        help="Keep previously reported offer history for this product ID",
    )
    p_rm.set_defaults(func=cmd_remove)

    p_list = sub.add_parser("list", help="List tracked products")
    p_list.add_argument(
        "--status",
        default="all",
        choices=["active", "paused", "all"],
        help="Filter by product status (default: all)",
    )
    p_list.add_argument("--thread-root", default=None, help="Filter by Matrix thread root")
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser("show", help="Show one product and its reported offer history")
    p_show.add_argument("--id", default=None, help="Product ID (e.g. deal-1)")
    p_show.add_argument("--thread-root", default=None, help="Matrix thread root event ID")
    p_show.set_defaults(func=cmd_show)

    p_status = sub.add_parser("status", help="Show watchlist summary statistics")
    p_status.set_defaults(func=cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        raise SystemExit(1)
