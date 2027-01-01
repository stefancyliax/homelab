#!/usr/bin/env python3
"""Twice-daily sequential product deal finder runner for agent-node.

Reads active items from `/home/kay/.local/state/product-deal-finder/watchlist.json`,
checks each item sequentially with `agy -p` (`gemini-helium-medium`) to avoid
contention on the shared `Agent Browser` profile, applies deterministic price and
deduplication rules, and posts matching offers as Matrix `m.thread` replies inside
each product's original thread. Runs with no matches stay completely silent.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

_SHARED_LIB = _HERE.parent / "lib"
if _SHARED_LIB.is_dir() and str(_SHARED_LIB) not in sys.path:
    sys.path.insert(0, str(_SHARED_LIB))

from matrix_format import markdown_to_matrix_html  # noqa: E402
from watchlist import (  # noqa: E402
    DEFAULT_MIN_DISCOUNT_PCT,
    filter_and_deduplicate_offers,
    load_offer_history,
    load_watchlist,
    normalize_target_type,
    parse_price_eur,
    record_reported_offers,
    save_offer_history,
    save_watchlist,
    utc_now_iso,
)

LOG = logging.getLogger("product-deal-finder")


def parse_duration_seconds(value: str, default: float = 600.0) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value)
    if not match:
        return default
    amount = float(match.group(1))
    unit = match.group(2)
    multiplier = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return amount * multiplier


@dataclasses.dataclass(frozen=True)
class Config:
    agy_bin: str
    bwrap_bin: str | None
    agy_project: str | None
    agy_model: str
    agy_timeout: str
    subprocess_timeout: float
    work_dir: Path
    state_dir: Path
    matrix_homeserver: str
    matrix_access_token: str
    default_matrix_room_id: str

    @classmethod
    def from_env(cls) -> Config:
        token = os.environ.get("MATRIX_ACCESS_TOKEN", "").strip()
        if not token:
            raise RuntimeError("MATRIX_ACCESS_TOKEN is required")
        room_id = os.environ.get("MATRIX_ROOM_ID", "").strip()
        if not room_id.startswith("!"):
            raise RuntimeError(f"Invalid MATRIX_ROOM_ID: {room_id!r}")

        timeout_str = os.environ.get("AGY_TIMEOUT", "10m").strip() or "10m"
        project_raw = os.environ.get("AGY_PROJECT", "Homelab").strip()
        return cls(
            agy_bin=os.environ.get("AGY_BIN", "/run/current-system/sw/bin/agy"),
            bwrap_bin=os.environ.get("BWRAP_BIN", "").strip() or None,
            agy_project=project_raw or None,
            agy_model=os.environ.get("AGY_MODEL", "gemini-helium-medium").strip()
            or "gemini-helium-medium",
            agy_timeout=timeout_str,
            subprocess_timeout=parse_duration_seconds(timeout_str, default=600.0) + 120.0,
            work_dir=Path(os.environ.get("WORK_DIR", "/home/kay/workspace/homelab")),
            state_dir=Path(
                os.environ.get("STATE_DIR", "/home/kay/.local/state/product-deal-finder")
            ),
            matrix_homeserver=os.environ.get(
                "MATRIX_HOMESERVER", "http://10.1.23.12:8008"
            ).rstrip("/"),
            matrix_access_token=token,
            default_matrix_room_id=room_id,
        )


@dataclasses.dataclass
class AgyResult:
    response: str
    conversation_id: str | None
    status: str | None


def parse_agy_output(stdout: str) -> AgyResult:
    text = stdout.strip()
    if not text:
        return AgyResult(response="", conversation_id=None, status=None)

    data: dict[str, Any] | None = None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            data = parsed
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    data = parsed
                    break
            except json.JSONDecodeError:
                continue

    if data is None:
        return AgyResult(response=text, conversation_id=None, status=None)

    conv_id = data.get("conversation_id") or data.get("conversationId") or data.get("session_id")
    if conv_id is not None:
        conv_id = str(conv_id).strip() or None

    response = data.get("response")
    if response is None:
        response = data.get("result")
    if response is None:
        response = data.get("text")
    if response is None:
        response = ""
    elif not isinstance(response, str):
        response = json.dumps(response, ensure_ascii=False)

    status = data.get("status")
    status = str(status) if status is not None else None
    return AgyResult(response=response.strip(), conversation_id=conv_id, status=status)


def parse_deal_search_response(response_text: str) -> dict[str, Any]:
    """Extract the structured JSON payload returned by `agy` for a product deal search."""
    text = response_text.strip()
    if not text:
        raise ValueError("Empty response from deal search agent")

    candidates: list[str] = [text]
    for match in re.finditer(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL | re.IGNORECASE):
        candidates.append(match.group(1).strip())

    # Also try extracting from the first `{` to the last `}`.
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace : last_brace + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("offers"), list):
            return parsed

    raise ValueError(f"Could not extract valid deal search JSON from response: {text[:300]!r}")


def build_item_check_prompt(item: dict[str, Any], local_date: str) -> str:
    target_type = normalize_target_type(item.get("target_type"), default="none")
    condition = str(item.get("condition", "new"))
    baseline_raw = item.get("baseline_price_eur")
    baseline = parse_price_eur(baseline_raw) if baseline_raw is not None else None
    explicit_discount = item.get("min_discount_pct")

    if target_type == "fixed":
        target_line = (
            f"Fixed price limit: at or below {float(item['max_price_eur']):.2f} EUR "
            "(item price excluding shipping)."
        )
        market_rule = (
            "- Optionally record `market_price_eur` (excluding shipping) if standard reference prices are clear."
        )
    elif baseline is not None and explicit_discount is None:
        target_line = (
            f"Relative goal ('billiger'): strictly cheaper than {baseline:.2f} EUR "
            "(item price excluding shipping; previous cheapest baseline price)."
        )
        market_rule = (
            "- `market_price_eur` is optional here because this item compares directly against the baseline price."
        )
    elif baseline is not None and explicit_discount is not None:
        min_disc = float(explicit_discount)
        threshold = round(baseline * (1.0 - min_disc / 100.0), 2)
        target_line = (
            f"Relative goal ('billiger'): at least {min_disc:g}% below baseline {baseline:.2f} EUR "
            f"(at or below {threshold:.2f} EUR, item price excluding shipping)."
        )
        market_rule = (
            "- `market_price_eur` is optional here because this item compares directly against the baseline price."
        )
    else:
        min_disc = float(
            explicit_discount if explicit_discount is not None else DEFAULT_MIN_DISCOUNT_PCT
        )
        target_line = (
            f"Relative goal ('billiger'): at least {min_disc:g}% below the current market price "
            "(item price excluding shipping)."
        )
        market_rule = (
            "- Determine a realistic `market_price_eur` (excluding shipping) from standard German/EU listings."
        )

    used_hint = (
        "Include German and European used marketplaces such as eBay (ebay.de) and Kleinanzeigen (kleinanzeigen.de)."
        if condition in {"used", "any"}
        else "Return only new retail offers (skip used, open-box, or defective listings)."
    )

    notes = str(item.get("notes") or "").strip()
    notes_line = f"- Extra constraints: {notes}\n" if notes else ""

    return (
        "Run the `product-deal-finder` skill in scheduled deal-search mode for this single product.\n"
        "\n"
        f"- Date (Europe/Berlin): {local_date}\n"
        f"- Product ID: {item['id']}\n"
        f"- Product name: {item['name']}\n"
        f"- Search query: {item.get('query') or item['name']}\n"
        f"- Required condition: {condition}\n"
        f"- Price goal: {target_line}\n"
        f"{notes_line}"
        "\n"
        "Search rules:\n"
        "- Search open web sources targeting Germany (.de) and Europe (EUR).\n"
        f"- {used_hint}\n"
        "- Use web search first. Use `Agent Browser` via `Executor` (`agent-browser` app) when a site needs browser rendering.\n"
        "- Never solve or bypass CAPTCHAs or anti-bot walls. Skip CAPTCHA-gated sites and list them in `skipped_captcha_sources`.\n"
        "- Extract item prices strictly excluding shipping in EUR. Record shipping separately in `shipping_eur` if known.\n"
        f"{market_rule}\n"
        "- Stay strictly read-only on `/home/kay/workspace/homelab` and do not modify watchlist state files during this search.\n"
        "\n"
        "Return ONLY a valid JSON object matching this exact schema (no extra prose):\n"
        "{\n"
        f'  "product_id": "{item["id"]}",\n'
        '  "market_price_eur": 199.0,\n'
        '  "market_price_source": "short note on reference prices",\n'
        '  "checked_sources": ["example.de"],\n'
        '  "skipped_captcha_sources": [],\n'
        '  "offers": [\n'
        "    {\n"
        '      "title": "Exact listing title",\n'
        '      "merchant": "Shop or platform name",\n'
        '      "price_eur": 149.99,\n'
        '      "shipping_eur": 4.99,\n'
        f'      "condition": "{condition if condition != "any" else "new"}",\n'
        '      "url": "https://...",\n'
        '      "notes": "Short stock or variant detail"\n'
        "    }\n"
        "  ]\n"
        "}\n"
        'Return `"offers": []` when no candidate offers match.'
    )


def build_agy_command(config: Config, prompt: str) -> list[str]:
    agy_cmd = [config.agy_bin]
    if config.agy_project:
        agy_cmd.extend(["--project", config.agy_project])
    agy_cmd.extend(
        [
            "--model",
            config.agy_model,
            "--dangerously-skip-permissions",
            "--print-timeout",
            config.agy_timeout,
            "--output-format",
            "json",
            "--add-dir",
            str(config.state_dir),
            "-p",
            prompt,
        ]
    )

    bwrap_bin = config.bwrap_bin or shutil.which("bwrap")
    if not bwrap_bin:
        return agy_cmd

    work_dir_str = str(config.work_dir)
    return [
        bwrap_bin,
        "--dev-bind",
        "/",
        "/",
        "--ro-bind",
        work_dir_str,
        work_dir_str,
        "--chdir",
        work_dir_str,
        "--die-with-parent",
        "--",
        *agy_cmd,
    ]


def run_agy(config: Config, prompt: str) -> AgyResult:
    cmd = build_agy_command(config, prompt)
    env = os.environ.copy()
    env["PATH"] = f"/run/current-system/sw/bin:/home/kay/.local/bin:{env.get('PATH', '')}"

    LOG.info(
        "Running agy deal check (project=%s, model=%s, timeout=%s)",
        config.agy_project or "-",
        config.agy_model,
        config.agy_timeout,
    )
    proc = subprocess.run(
        cmd,
        cwd=str(config.work_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=config.subprocess_timeout,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"agy exited with {proc.returncode}: {detail[:800]}")

    result = parse_agy_output(proc.stdout)
    if result.status and result.status.upper() not in {"SUCCESS", "OK", "COMPLETED"}:
        raise RuntimeError(f"agy returned status {result.status}: {result.response[:500]}")
    if not result.response:
        raise RuntimeError("agy returned an empty response")
    return result


def format_eur(amount: float) -> str:
    return f"{amount:.2f} EUR"


def format_deal_notification(
    item: dict[str, Any],
    accepted_offers: list[dict[str, Any]],
    *,
    market_price_eur: float | None = None,
    market_price_source: str | None = None,
) -> str:
    """Format matching offers into concise ASD-STE100 Markdown for a Matrix thread reply."""
    count = len(accepted_offers)
    noun = "deal" if count == 1 else "deals"
    lines: list[str] = [f"🏷️ **Found {count} matching {noun} for {item['name']}** (`{item['id']}`)"]

    baseline_raw = item.get("baseline_price_eur")
    baseline = parse_price_eur(baseline_raw) if baseline_raw is not None else None
    explicit_discount = item.get("min_discount_pct")

    if item.get("target_type") == "fixed":
        lines.append(
            f"- **Target:** <= {format_eur(float(item['max_price_eur']))} excl. shipping "
            f"(condition: `{item.get('condition', 'new')}`)"
        )
    elif baseline is not None and explicit_discount is None:
        lines.append(
            f"- **Target:** < {format_eur(baseline)} excl. shipping "
            f"(baseline, condition: `{item.get('condition', 'new')}`)"
        )
    elif baseline is not None and explicit_discount is not None:
        min_disc = float(explicit_discount)
        lines.append(
            f"- **Target:** >= {min_disc:g}% below baseline {format_eur(baseline)} excl. shipping "
            f"(condition: `{item.get('condition', 'new')}`)"
        )
    else:
        min_disc = float(
            explicit_discount if explicit_discount is not None else DEFAULT_MIN_DISCOUNT_PCT
        )
        market_text = f"market {format_eur(market_price_eur)}" if market_price_eur else "market price"
        if market_price_source:
            market_text = f"{market_text} ({market_price_source})"
        lines.append(
            f"- **Target:** >= {min_disc:g}% below {market_text} excl. shipping "
            f"(condition: `{item.get('condition', 'new')}`)"
        )

    lines.append("")
    for offer in accepted_offers:
        price_str = format_eur(float(offer["price_eur"]))
        badges: list[str] = []
        if offer.get("dedup_status") == "price_drop" and offer.get("previous_price_eur") is not None:
            badges.append(f"price drop from {format_eur(float(offer['previous_price_eur']))}")
        if item.get("target_type") == "relative" and offer.get("discount_pct") is not None:
            ref_label = "baseline" if baseline is not None else "market"
            badges.append(f"-{float(offer['discount_pct']):.1f}% vs {ref_label}")
        if offer.get("shipping_eur") is not None:
            ship = float(offer["shipping_eur"])
            badges.append("free shipping" if ship == 0 else f"+ {format_eur(ship)} shipping")

        detail_suffix = f" ({', '.join(badges)})" if badges else ""
        title = offer.get("title") or item["name"]
        merchant = offer.get("merchant") or "Unknown"
        url = offer["url"]
        bullet = f"- **{price_str}**{detail_suffix} — **{merchant}**: [{title}]({url})"
        if offer.get("notes"):
            bullet = f"{bullet} — {offer['notes']}"
        lines.append(bullet)

    return "\n".join(lines)


def build_thread_reply_payload(
    thread_root: str,
    plain_body: str,
    html_body: str,
) -> dict[str, Any]:
    """Build a Matrix `m.thread` reply payload targeting the product's original thread."""
    if not thread_root or not str(thread_root).strip():
        raise ValueError("thread_root is required for Matrix thread replies")
    return {
        "msgtype": "m.text",
        "body": plain_body,
        "format": "org.matrix.custom.html",
        "formatted_body": html_body,
        "m.relates_to": {
            "rel_type": "m.thread",
            "event_id": thread_root,
            "is_falling_back": True,
            "m.in_reply_to": {"event_id": thread_root},
        },
    }


def send_matrix_thread_reply(
    config: Config,
    room_id: str,
    thread_root: str,
    plain_body: str,
    html_body: str,
) -> str | None:
    r_enc = urllib.parse.quote(room_id, safe="")
    txn_id = uuid.uuid4().hex
    payload = build_thread_reply_payload(thread_root, plain_body, html_body)
    url = f"{config.matrix_homeserver}/_matrix/client/v3/rooms/{r_enc}/send/m.room.message/{txn_id}"
    with httpx.Client(
        headers={"Authorization": f"Bearer {config.matrix_access_token}"},
        timeout=httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0),
    ) as client:
        resp = client.put(url, json=payload)
        resp.raise_for_status()
        event_id = resp.json().get("event_id")
        return str(event_id) if event_id else None


def check_item(
    config: Config,
    item: dict[str, Any],
    history_doc: dict[str, Any],
    *,
    local_date: str,
    agy_runner=run_agy,
    matrix_sender=send_matrix_thread_reply,
) -> dict[str, Any]:
    """Run a single sequential deal check for one tracked product."""
    prompt = build_item_check_prompt(item, local_date)
    agy_result = agy_runner(config, prompt)
    payload = parse_deal_search_response(agy_result.response)

    market_price_eur: float | None = None
    raw_market = payload.get("market_price_eur")
    if raw_market is not None and str(raw_market).strip() != "":
        try:
            market_price_eur = parse_price_eur(raw_market)
        except ValueError:
            LOG.warning("Ignoring invalid market_price_eur %r for %s", raw_market, item["id"])

    market_source = str(payload.get("market_price_source") or "").strip() or None
    offers = payload.get("offers", [])
    evaluation = filter_and_deduplicate_offers(
        item,
        offers,
        history_doc,
        market_price_eur=market_price_eur,
    )

    now_iso = utc_now_iso()
    item["last_checked_at"] = now_iso
    if market_price_eur is not None:
        item["last_market_price_eur"] = market_price_eur

    accepted = evaluation["accepted"]
    if not accepted:
        LOG.info(
            "Product %s (%s): no new or cheaper matching offers (candidates=%d, duplicates=%d, rejected=%d)",
            item["id"],
            item["name"],
            len(offers),
            len(evaluation["skipped_duplicate"]),
            len(evaluation["rejected"]),
        )
        return {
            "product_id": item["id"],
            "notified": False,
            "accepted_count": 0,
            "event_id": None,
        }

    plain_body = format_deal_notification(
        item,
        accepted,
        market_price_eur=market_price_eur,
        market_price_source=market_source,
    )
    html_body = markdown_to_matrix_html(plain_body)
    room_id = str(item.get("room_id") or config.default_matrix_room_id)
    thread_root = str(item.get("thread_root") or "").strip()
    if not thread_root:
        raise RuntimeError(f"Product {item['id']} is missing thread_root")

    event_id = matrix_sender(config, room_id, thread_root, plain_body, html_body)
    record_reported_offers(history_doc, str(item["id"]), accepted, now_iso=now_iso)
    if (
        normalize_target_type(item.get("target_type"), default="none") == "relative"
        and item.get("baseline_price_eur") is not None
        and item.get("min_discount_pct") is None
    ):
        lowest_accepted = min(float(offer["price_eur"]) for offer in accepted)
        item["baseline_price_eur"] = round(
            min(float(item["baseline_price_eur"]), lowest_accepted), 2
        )
        item["updated_at"] = now_iso
    LOG.info(
        "Product %s (%s): posted %d offer(s) to thread %s (event=%s)",
        item["id"],
        item["name"],
        len(accepted),
        thread_root,
        event_id or "-",
    )
    return {
        "product_id": item["id"],
        "notified": True,
        "accepted_count": len(accepted),
        "event_id": event_id,
    }


def run_all_checks(
    config: Config,
    *,
    local_date: str | None = None,
    agy_runner=run_agy,
    matrix_sender=send_matrix_thread_reply,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Check all active watchlist products sequentially and persist updated state."""
    watchlist_doc = load_watchlist(config.state_dir)
    history_doc = load_offer_history(config.state_dir)
    active_items = [
        item
        for item in watchlist_doc.get("items", [])
        if item.get("status") == "active"
        and normalize_target_type(item.get("target_type"), default="none") != "none"
    ]

    if not active_items:
        LOG.info("No active watchlist items; staying silent.")
        return [], []

    run_date = local_date or dt.datetime.now().astimezone().strftime("%Y-%m-%d")
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for item in active_items:
        item_id = str(item.get("id", "unknown"))
        try:
            res = check_item(
                config,
                item,
                history_doc,
                local_date=run_date,
                agy_runner=agy_runner,
                matrix_sender=matrix_sender,
            )
            results.append(res)
            save_watchlist(config.state_dir, watchlist_doc)
            if res["notified"]:
                save_offer_history(config.state_dir, history_doc)
        except Exception as exc:
            LOG.exception("Deal check failed for %s (%s): %s", item_id, item.get("name", ""), exc)
            errors.append({"product_id": item_id, "error": str(exc)})

    return results, errors


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    config = Config.from_env()
    results, errors = run_all_checks(config)
    notified = sum(1 for r in results if r.get("notified"))
    LOG.info(
        "Product deal check run complete: checked=%d, notified=%d, errors=%d",
        len(results),
        notified,
        len(errors),
    )
    if errors:
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        LOG.exception("Product deal finder run failed: %s", exc)
        raise SystemExit(1)
