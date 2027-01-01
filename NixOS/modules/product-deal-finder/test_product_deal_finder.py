#!/usr/bin/env python3
"""Unit tests for product-deal-finder watchlist CLI, price rules, deduplication, and runner."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_MODULE_DIR = Path(__file__).resolve().parent
if str(_MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(_MODULE_DIR))

# Provide lightweight stubs when optional runtime deps (httpx, markdown_it, nh3)
# are not installed in the bare system Python environment.
if "httpx" not in sys.modules:
    httpx_stub = types.ModuleType("httpx")

    class _DummyClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _DummyTimeout:
        def __init__(self, *args, **kwargs):
            pass

    httpx_stub.Client = _DummyClient
    httpx_stub.Timeout = _DummyTimeout
    sys.modules["httpx"] = httpx_stub

if "matrix_format" not in sys.modules:
    mf_stub = types.ModuleType("matrix_format")
    mf_stub.markdown_to_matrix_html = lambda text: f"<p>{text}</p>"
    sys.modules["matrix_format"] = mf_stub
elif not hasattr(sys.modules["matrix_format"], "markdown_to_matrix_html"):
    sys.modules["matrix_format"].markdown_to_matrix_html = lambda text: f"<p>{text}</p>"

import runner  # noqa: E402
import watchlist  # noqa: E402


class WatchlistParsingTests(unittest.TestCase):
    def test_normalize_condition_defaults_and_aliases(self) -> None:
        self.assertEqual(watchlist.normalize_condition(None), "new")
        self.assertEqual(watchlist.normalize_condition(""), "new")
        self.assertEqual(watchlist.normalize_condition("neu"), "new")
        self.assertEqual(watchlist.normalize_condition("Gebraucht"), "used")
        self.assertEqual(watchlist.normalize_condition("second-hand"), "used")
        self.assertEqual(watchlist.normalize_condition("neu oder gebraucht"), "any")
        with self.assertRaises(ValueError):
            watchlist.normalize_condition("broken")

    def test_parse_price_eur_formats(self) -> None:
        self.assertEqual(watchlist.parse_price_eur(100), 100.0)
        self.assertEqual(watchlist.parse_price_eur("99,95 €"), 99.95)
        self.assertEqual(watchlist.parse_price_eur("1.299,50 EUR"), 1299.5)
        self.assertEqual(watchlist.parse_price_eur("EUR 1,299.50"), 1299.5)
        self.assertEqual(watchlist.parse_price_eur("Limit 250 Euro".replace("Limit ", "")), 250.0)
        with self.assertRaises(ValueError):
            watchlist.parse_price_eur(0)
        with self.assertRaises(ValueError):
            watchlist.parse_price_eur("-5")
        with self.assertRaises(ValueError):
            watchlist.parse_price_eur(True)

    def test_canonicalize_offer_key_strips_tracking_and_normalizes_platforms(self) -> None:
        k1 = watchlist.canonicalize_offer_key(
            "https://www.shop.de/item/123/?utm_source=idealo&fbclid=abc&color=black#reviews"
        )
        k2 = watchlist.canonicalize_offer_key(
            "https://shop.de/item/123?color=black&gclid=xyz"
        )
        self.assertEqual(k1, k2)
        self.assertEqual(k1, "url:https://shop.de/item/123?color=black")

        ebay1 = watchlist.canonicalize_offer_key(
            "https://www.ebay.de/itm/Sony-WH-1000XM5/123456789012?hash=item1&mkcid=1"
        )
        ebay2 = watchlist.canonicalize_offer_key(
            "https://m.ebay.de/itm/123456789012"
        )
        self.assertEqual(ebay1, "ebay:itm:123456789012")
        self.assertEqual(ebay1, ebay2)

        ka1 = watchlist.canonicalize_offer_key(
            "https://www.kleinanzeigen.de/s-anzeige/sony-kopfhoerer/2847192041-172-9418"
        )
        ka2 = watchlist.canonicalize_offer_key(
            "https://m.kleinanzeigen.de/s-anzeige/anderer-titel/2847192041-172-9418?utm_medium=share"
        )
        self.assertEqual(ka1, "kleinanzeigen:2847192041")
        self.assertEqual(ka1, ka2)

        amz1 = watchlist.canonicalize_offer_key(
            "https://www.amazon.de/Some-Title/dp/B09XS7JWHH/ref=sr_1_3?tag=foo"
        )
        amz2 = watchlist.canonicalize_offer_key(
            "https://amazon.de/gp/product/b09xs7jwhh"
        )
        self.assertEqual(amz1, "amazon:amazon.de:B09XS7JWHH")
        self.assertEqual(amz1, amz2)


class WatchlistCliTests(unittest.TestCase):
    def _run_cli(self, state_dir: Path, argv: list[str], env: dict[str, str] | None = None) -> dict:
        buf = io.StringIO()
        patch_env = env or {}
        with mock.patch.dict(os.environ, patch_env, clear=False):
            with contextlib.redirect_stdout(buf):
                rc = watchlist.main(["--state-dir", str(state_dir), *argv])
        self.assertEqual(rc, 0)
        return json.loads(buf.getvalue())

    def test_add_update_pause_resume_show_remove_using_matrix_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            env = {
                "MATRIX_ROOM_ID": "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
                "MATRIX_THREAD_ROOT": "$thread-root-1",
                "MATRIX_EVENT_ID": "$thread-root-1",
            }
            added = self._run_cli(
                state_dir,
                [
                    "add",
                    "--name",
                    "Sony WH-1000XM5",
                    "--target-type",
                    "fixed",
                    "--max-price",
                    "250 Euro",
                ],
                env=env,
            )
            self.assertEqual(added["status"], "added")
            item = added["item"]
            self.assertEqual(item["id"], "deal-1")
            self.assertEqual(item["condition"], "new")
            self.assertEqual(item["max_price_eur"], 250.0)
            self.assertEqual(item["thread_root"], "$thread-root-1")
            self.assertEqual(item["room_id"], "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw")

            # Pause via MATRIX_THREAD_ROOT without explicit --id
            paused = self._run_cli(state_dir, ["pause"], env=env)
            self.assertEqual(paused["status"], "paused")
            self.assertEqual(paused["item"]["status"], "paused")

            # Resume and switch to relative ("billiger")
            resumed = self._run_cli(state_dir, ["resume"], env=env)
            self.assertEqual(resumed["item"]["status"], "active")

            updated = self._run_cli(
                state_dir,
                ["update", "--target-type", "billiger", "--condition", "gebraucht"],
                env=env,
            )
            self.assertEqual(updated["item"]["target_type"], "relative")
            self.assertIsNone(updated["item"]["max_price_eur"])
            self.assertEqual(updated["item"]["condition"], "used")
            self.assertIsNone(updated["item"]["min_discount_pct"])

            shown = self._run_cli(state_dir, ["show"], env=env)
            self.assertEqual(shown["item"]["id"], "deal-1")
            self.assertEqual(shown["reported_offers_count"], 0)

            status = self._run_cli(state_dir, ["status"])
            self.assertEqual(status["active_items"], 1)

            removed = self._run_cli(state_dir, ["remove"], env=env)
            self.assertEqual(removed["status"], "removed")

            listed = self._run_cli(state_dir, ["list"])
            self.assertEqual(listed["count"], 0)

    def test_paused_lookup_intake_and_on_demand_activation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            env = {
                "MATRIX_ROOM_ID": "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
                "MATRIX_THREAD_ROOT": "$thread-lookup-1",
                "MATRIX_EVENT_ID": "$thread-lookup-1",
            }
            # Lookup-only intake: no price target -> stored paused with baseline and offer history
            added = self._run_cli(
                state_dir,
                [
                    "add",
                    "--name",
                    "Nintendo Switch Pro Controller",
                    "--offer-price",
                    "120,00 €",
                    "--offer-merchant",
                    "MediaMarkt",
                    "--offer-title",
                    "Nintendo Switch Pro Controller Schwarz",
                    "--offer-url",
                    "https://www.mediamarkt.de/de/product/pro-controller?utm_source=idealo",
                    "--offer-shipping",
                    "4.99",
                ],
                env=env,
            )
            self.assertEqual(added["status"], "added")
            item = added["item"]
            self.assertEqual(item["target_type"], "none")
            self.assertEqual(item["status"], "paused")
            self.assertEqual(item["baseline_price_eur"], 120.0)
            self.assertIsNone(item["max_price_eur"])
            self.assertIsNone(item["min_discount_pct"])
            self.assertEqual(added["recorded_offer"]["price_eur"], 120.0)
            self.assertEqual(added["recorded_offer"]["shipping_eur"], 4.99)

            shown = self._run_cli(state_dir, ["show"], env=env)
            self.assertEqual(shown["reported_offers_count"], 1)
            self.assertEqual(shown["reported_offers"][0]["lowest_reported_price_eur"], 120.0)

            # Cannot resume scheduled checks without a price target
            with mock.patch.dict(os.environ, env, clear=False):
                with self.assertRaises(ValueError):
                    watchlist.main(["--state-dir", str(state_dir), "resume"])

            # Follow-up in thread ("billiger") auto-activates with strict below-baseline matching
            activated = self._run_cli(
                state_dir,
                ["update", "--target-type", "billiger"],
                env=env,
            )
            self.assertEqual(activated["item"]["status"], "active")
            self.assertEqual(activated["item"]["target_type"], "relative")
            self.assertEqual(activated["item"]["baseline_price_eur"], 120.0)
            self.assertIsNone(activated["item"]["min_discount_pct"])

            # Explicit percentage update ("10% billiger")
            pct_updated = self._run_cli(
                state_dir,
                ["update", "--min-discount", "10"],
                env=env,
            )
            self.assertEqual(pct_updated["item"]["min_discount_pct"], 10.0)

            # Switching to fixed limit clears min_discount_pct
            fixed = self._run_cli(
                state_dir,
                ["update", "--max-price", "100 Euro"],
                env=env,
            )
            self.assertEqual(fixed["item"]["target_type"], "fixed")
            self.assertEqual(fixed["item"]["max_price_eur"], 100.0)
            self.assertIsNone(fixed["item"]["min_discount_pct"])

    def test_immediate_activation_and_record_offer_subcommand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            env = {
                "MATRIX_ROOM_ID": "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
                "MATRIX_THREAD_ROOT": "$thread-immediate-1",
                "MATRIX_EVENT_ID": "$thread-immediate-1",
            }
            added = self._run_cli(
                state_dir,
                [
                    "add",
                    "--name",
                    "Garmin Forerunner 265",
                    "--target-type",
                    "billiger",
                    "--offer-price",
                    "399",
                    "--offer-merchant",
                    "Amazon",
                    "--offer-url",
                    "https://www.amazon.de/dp/B0BX123456",
                ],
                env=env,
            )
            self.assertEqual(added["item"]["status"], "active")
            self.assertEqual(added["item"]["target_type"], "relative")
            self.assertEqual(added["item"]["baseline_price_eur"], 399.0)
            self.assertIsNone(added["item"]["min_discount_pct"])

            # Standalone record-offer lowers baseline when cheaper offer is observed
            rec1 = self._run_cli(
                state_dir,
                [
                    "record-offer",
                    "--price",
                    "379.50",
                    "--merchant",
                    "Otto",
                    "--url",
                    "https://www.otto.de/p/garmin-265",
                ],
                env=env,
            )
            self.assertEqual(rec1["status"], "recorded")
            self.assertEqual(rec1["item"]["baseline_price_eur"], 379.5)

            # Higher offer does not raise baseline unless --replace-baseline is passed
            rec2 = self._run_cli(
                state_dir,
                [
                    "record-offer",
                    "--price",
                    "410.00",
                    "--merchant",
                    "Saturn",
                    "--url",
                    "https://www.saturn.de/p/garmin-265",
                ],
                env=env,
            )
            self.assertEqual(rec2["item"]["baseline_price_eur"], 379.5)

            shown = self._run_cli(state_dir, ["show"], env=env)
            self.assertEqual(shown["reported_offers_count"], 3)


class PriceRulesAndDeduplicationTests(unittest.TestCase):
    def test_fixed_price_rule_excludes_shipping_and_checks_condition(self) -> None:
        item = {
            "id": "deal-1",
            "name": "Keychron Q1",
            "condition": "new",
            "target_type": "fixed",
            "max_price_eur": 100.0,
        }
        history = {"version": 1, "products": {}}
        offers = [
            # At exact limit (shipping 6.99 is excluded -> matches)
            {
                "title": "Keychron Q1 ISO DE",
                "merchant": "Shop A",
                "price_eur": 100.0,
                "shipping_eur": 6.99,
                "condition": "new",
                "url": "https://shop-a.de/q1",
            },
            # Above limit -> rejected
            {
                "title": "Keychron Q1 ISO DE",
                "merchant": "Shop B",
                "price_eur": 100.01,
                "shipping_eur": 0.0,
                "condition": "new",
                "url": "https://shop-b.de/q1",
            },
            # Wrong condition (used) -> rejected
            {
                "title": "Keychron Q1 Used",
                "merchant": "Kleinanzeigen",
                "price_eur": 75.0,
                "condition": "used",
                "url": "https://www.kleinanzeigen.de/s-anzeige/keychron-q1/123456789-225-1234",
            },
        ]
        result = watchlist.filter_and_deduplicate_offers(item, offers, history)
        self.assertEqual(len(result["accepted"]), 1)
        self.assertEqual(result["accepted"][0]["merchant"], "Shop A")
        self.assertEqual(len(result["rejected"]), 2)

    def test_relative_billiger_rule_accepts_5_percent_and_above(self) -> None:
        item = {
            "id": "deal-2",
            "name": "Garmin Fenix",
            "condition": "used",
            "target_type": "relative",
            "min_discount_pct": 5.0,
        }
        history = {"version": 1, "products": {}}
        offers = [
            # 4.5% off 200 EUR -> rejected
            {
                "title": "Garmin Fenix",
                "merchant": "eBay",
                "price_eur": 191.0,
                "condition": "used",
                "url": "https://www.ebay.de/itm/111111111",
            },
            # Exactly 5.0% off 200 EUR -> accepted
            {
                "title": "Garmin Fenix",
                "merchant": "eBay",
                "price_eur": 190.0,
                "condition": "used",
                "url": "https://www.ebay.de/itm/222222222",
            },
            # 12.5% off 200 EUR -> accepted
            {
                "title": "Garmin Fenix",
                "merchant": "Kleinanzeigen",
                "price_eur": 175.0,
                "condition": "used",
                "url": "https://www.kleinanzeigen.de/s-anzeige/garmin-fenix/333333333-172-1000",
            },
        ]
        res = watchlist.filter_and_deduplicate_offers(
            item, offers, history, market_price_eur=200.0
        )
        self.assertEqual([o["price_eur"] for o in res["accepted"]], [175.0, 190.0])
        self.assertEqual(res["accepted"][0]["discount_pct"], 12.5)
        self.assertEqual(res["accepted"][1]["discount_pct"], 5.0)
        self.assertEqual(len(res["rejected"]), 1)

        # Missing market price rejects all relative offers without a baseline
        res_no_market = watchlist.filter_and_deduplicate_offers(
            item, offers, history, market_price_eur=None
        )
        self.assertEqual(len(res_no_market["accepted"]), 0)

    def test_strict_below_baseline_billiger_rule(self) -> None:
        item = {
            "id": "deal-3",
            "name": "Bose QC Ultra",
            "condition": "new",
            "target_type": "relative",
            "baseline_price_eur": 120.0,
            "min_discount_pct": None,
        }
        history = {"version": 1, "products": {}}
        offers = [
            # Equal to baseline -> rejected
            {
                "title": "Bose QC Ultra",
                "merchant": "Shop A",
                "price_eur": 120.0,
                "shipping_eur": 0.0,
                "condition": "new",
                "url": "https://shop-a.de/bose",
            },
            # Strictly below baseline by 1 cent (shipping excluded) -> accepted without market price
            {
                "title": "Bose QC Ultra",
                "merchant": "Shop B",
                "price_eur": 119.99,
                "shipping_eur": 6.99,
                "condition": "new",
                "url": "https://shop-b.de/bose",
            },
            # Above baseline -> rejected
            {
                "title": "Bose QC Ultra",
                "merchant": "Shop C",
                "price_eur": 125.0,
                "condition": "new",
                "url": "https://shop-c.de/bose",
            },
        ]
        res = watchlist.filter_and_deduplicate_offers(
            item, offers, history, market_price_eur=None
        )
        self.assertEqual([o["price_eur"] for o in res["accepted"]], [119.99])
        self.assertEqual(res["accepted"][0]["price_rule_reason"], "below_baseline")
        self.assertEqual(len(res["rejected"]), 2)

    def test_explicit_discount_pct_applies_to_baseline_when_anchored(self) -> None:
        item = {
            "id": "deal-4",
            "name": "Bose QC Ultra",
            "condition": "new",
            "target_type": "relative",
            "baseline_price_eur": 120.0,
            "min_discount_pct": 10.0,
        }
        history = {"version": 1, "products": {}}
        offers = [
            # 8.33% off 120 -> rejected
            {
                "title": "Bose QC Ultra",
                "merchant": "Shop A",
                "price_eur": 110.0,
                "condition": "new",
                "url": "https://shop-a.de/bose",
            },
            # Exactly 10% off 120 -> accepted
            {
                "title": "Bose QC Ultra",
                "merchant": "Shop B",
                "price_eur": 108.0,
                "condition": "new",
                "url": "https://shop-b.de/bose",
            },
        ]
        res = watchlist.filter_and_deduplicate_offers(
            item, offers, history, market_price_eur=None
        )
        self.assertEqual([o["price_eur"] for o in res["accepted"]], [108.0])
        self.assertEqual(res["accepted"][0]["price_rule_reason"], "below_baseline_discount")
        self.assertEqual(res["accepted"][0]["discount_pct"], 10.0)
        self.assertEqual(len(res["rejected"]), 1)

    def test_relative_without_baseline_and_none_discount_defaults_to_5_pct_market(self) -> None:
        item = {
            "id": "deal-5",
            "name": "Vintage Lens",
            "condition": "used",
            "target_type": "relative",
            "baseline_price_eur": None,
            "min_discount_pct": None,
        }
        history = {"version": 1, "products": {}}
        offers = [
            {
                "title": "Vintage Lens",
                "merchant": "eBay",
                "price_eur": 192.0,
                "condition": "used",
                "url": "https://www.ebay.de/itm/555555555",
            },
            {
                "title": "Vintage Lens",
                "merchant": "eBay",
                "price_eur": 190.0,
                "condition": "used",
                "url": "https://www.ebay.de/itm/666666666",
            },
        ]
        res = watchlist.filter_and_deduplicate_offers(
            item, offers, history, market_price_eur=200.0
        )
        self.assertEqual([o["price_eur"] for o in res["accepted"]], [190.0])
        self.assertEqual(res["accepted"][0]["price_rule_reason"], "below_market_threshold")

    def test_deduplication_reports_only_new_or_lower_price(self) -> None:
        item = {
            "id": "deal-1",
            "name": "Bambu Lab Filament",
            "condition": "new",
            "target_type": "fixed",
            "max_price_eur": 100.0,
        }
        history = {"version": 1, "products": {}}
        offer_first = [
            {
                "title": "Bambu Pack",
                "merchant": "Shop A",
                "price_eur": 90.0,
                "condition": "new",
                "url": "https://shop-a.de/pack?utm_source=test",
            }
        ]

        # Run 1: new offer accepted
        r1 = watchlist.filter_and_deduplicate_offers(item, offer_first, history)
        self.assertEqual(len(r1["accepted"]), 1)
        self.assertEqual(r1["accepted"][0]["dedup_status"], "new_offer")
        watchlist.record_reported_offers(history, "deal-1", r1["accepted"], now_iso="2027-01-01T07:00:00Z")

        # Run 2: same price with different tracking query -> suppressed
        offer_same = [
            {
                "title": "Bambu Pack",
                "merchant": "Shop A",
                "price_eur": 90.0,
                "condition": "new",
                "url": "https://www.shop-a.de/pack?gclid=999",
            }
        ]
        r2 = watchlist.filter_and_deduplicate_offers(item, offer_same, history)
        self.assertEqual(len(r2["accepted"]), 0)
        self.assertEqual(len(r2["skipped_duplicate"]), 1)

        # Run 3: higher price (still <= 100) -> suppressed
        offer_higher = [{**offer_same[0], "price_eur": 95.0}]
        r3 = watchlist.filter_and_deduplicate_offers(item, offer_higher, history)
        self.assertEqual(len(r3["accepted"]), 0)
        self.assertEqual(len(r3["skipped_duplicate"]), 1)

        # Run 4: strictly lower price -> re-reported as price_drop
        offer_lower = [{**offer_same[0], "price_eur": 82.5}]
        r4 = watchlist.filter_and_deduplicate_offers(item, offer_lower, history)
        self.assertEqual(len(r4["accepted"]), 1)
        self.assertEqual(r4["accepted"][0]["dedup_status"], "price_drop")
        self.assertEqual(r4["accepted"][0]["previous_price_eur"], 90.0)
        watchlist.record_reported_offers(history, "deal-1", r4["accepted"], now_iso="2027-01-01T17:00:00Z")

        # Lowest price updated to 82.5 -> 85.0 is now suppressed
        offer_rebound = [{**offer_same[0], "price_eur": 85.0}]
        r5 = watchlist.filter_and_deduplicate_offers(item, offer_rebound, history)
        self.assertEqual(len(r5["accepted"]), 0)


class RunnerAndThreadPayloadTests(unittest.TestCase):
    def test_parse_deal_search_response_handles_fenced_json(self) -> None:
        raw = 'Here are the offers:\n```json\n{"product_id":"deal-1","market_price_eur":120,"offers":[]}\n```'
        parsed = runner.parse_deal_search_response(raw)
        self.assertEqual(parsed["product_id"], "deal-1")
        self.assertEqual(parsed["offers"], [])

    def test_build_thread_reply_payload_structure(self) -> None:
        payload = runner.build_thread_reply_payload(
            "$root-event-99",
            "Plain deal text",
            "<p>Plain deal text</p>",
        )
        self.assertEqual(payload["msgtype"], "m.text")
        self.assertEqual(payload["body"], "Plain deal text")
        self.assertEqual(payload["format"], "org.matrix.custom.html")
        self.assertEqual(payload["formatted_body"], "<p>Plain deal text</p>")
        relates = payload["m.relates_to"]
        self.assertEqual(relates["rel_type"], "m.thread")
        self.assertEqual(relates["event_id"], "$root-event-99")
        self.assertTrue(relates["is_falling_back"])
        self.assertEqual(relates["m.in_reply_to"], {"event_id": "$root-event-99"})

    def test_run_all_checks_sequential_silent_empty_and_thread_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            watchlist.save_watchlist(
                state_dir,
                {
                    "version": 1,
                    "items": [
                        {
                            "id": "deal-1",
                            "name": "Item One",
                            "query": "Item One",
                            "condition": "new",
                            "target_type": "fixed",
                            "max_price_eur": 100.0,
                            "min_discount_pct": 5.0,
                            "notes": "",
                            "room_id": "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
                            "thread_root": "$root-1",
                            "status": "active",
                        },
                        {
                            "id": "deal-2",
                            "name": "Item Two (Paused)",
                            "query": "Item Two",
                            "condition": "new",
                            "target_type": "fixed",
                            "max_price_eur": 50.0,
                            "min_discount_pct": 5.0,
                            "notes": "",
                            "room_id": "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
                            "thread_root": "$root-2",
                            "status": "paused",
                        },
                        {
                            "id": "deal-3",
                            "name": "Item Three (No Match)",
                            "query": "Item Three",
                            "condition": "new",
                            "target_type": "fixed",
                            "max_price_eur": 80.0,
                            "min_discount_pct": 5.0,
                            "notes": "",
                            "room_id": "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
                            "thread_root": "$root-3",
                            "status": "active",
                        },
                    ],
                },
            )

            cfg = runner.Config(
                agy_bin="/run/current-system/sw/bin/agy",
                bwrap_bin=None,
                agy_project="Homelab",
                agy_model="gemini-helium-medium",
                agy_timeout="10m",
                subprocess_timeout=720.0,
                work_dir=state_dir,
                state_dir=state_dir,
                matrix_homeserver="http://127.0.0.1:8008",
                matrix_access_token="token",
                default_matrix_room_id="!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
            )

            checked_order: list[str] = []
            sent_messages: list[tuple[str, str, str]] = []

            def fake_agy(_cfg, prompt: str) -> runner.AgyResult:
                if "Product ID: deal-1" in prompt:
                    checked_order.append("deal-1")
                    return runner.AgyResult(
                        response=json.dumps(
                            {
                                "product_id": "deal-1",
                                "offers": [
                                    {
                                        "title": "Item One Deal",
                                        "merchant": "Shop DE",
                                        "price_eur": 89.0,
                                        "shipping_eur": 0.0,
                                        "condition": "new",
                                        "url": "https://shop.de/item-one",
                                    }
                                ],
                            }
                        ),
                        conversation_id="c1",
                        status="OK",
                    )
                if "Product ID: deal-3" in prompt:
                    checked_order.append("deal-3")
                    return runner.AgyResult(
                        response=json.dumps({"product_id": "deal-3", "offers": []}),
                        conversation_id="c3",
                        status="OK",
                    )
                raise AssertionError(f"Unexpected prompt: {prompt}")

            def fake_send(_cfg, room_id: str, thread_root: str, plain_body: str, _html: str) -> str:
                sent_messages.append((room_id, thread_root, plain_body))
                return "$sent-1"

            results, errors = runner.run_all_checks(
                cfg,
                local_date="2027-01-01",
                agy_runner=fake_agy,
                matrix_sender=fake_send,
            )
            self.assertEqual(errors, [])
            self.assertEqual(checked_order, ["deal-1", "deal-3"])
            self.assertEqual(len(results), 2)
            # Only deal-1 posted; deal-3 stayed silent; deal-2 was paused
            self.assertEqual(len(sent_messages), 1)
            self.assertEqual(sent_messages[0][0], "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw")
            self.assertEqual(sent_messages[0][1], "$root-1")
            self.assertIn("89.00 EUR", sent_messages[0][2])

            # Second run with identical price must stay silent because of persisted offers.json
            sent_messages.clear()
            results2, errors2 = runner.run_all_checks(
                cfg,
                local_date="2027-01-01",
                agy_runner=fake_agy,
                matrix_sender=fake_send,
            )
            self.assertEqual(errors2, [])
            self.assertEqual(len(results2), 2)
            self.assertEqual(sent_messages, [])

    def test_runner_skips_none_target_dedups_initial_offer_and_updates_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            env = {
                "MATRIX_ROOM_ID": "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
                "MATRIX_THREAD_ROOT": "$root-billiger",
                "MATRIX_EVENT_ID": "$root-billiger",
            }
            # Add active strict below-baseline item with initial offer at 120 EUR
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=False), contextlib.redirect_stdout(buf):
                rc = watchlist.main(
                    [
                        "--state-dir",
                        str(state_dir),
                        "add",
                        "--name",
                        "Anker Powerbank",
                        "--target-type",
                        "billiger",
                        "--offer-price",
                        "120.00",
                        "--offer-merchant",
                        "Shop A",
                        "--offer-url",
                        "https://shop-a.de/anker?utm_source=intake",
                    ]
                )
            self.assertEqual(rc, 0)

            # Add lookup-only item (paused, target_type=none) -> must never be checked
            env_lookup = {
                "MATRIX_ROOM_ID": "!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
                "MATRIX_THREAD_ROOT": "$root-lookup",
                "MATRIX_EVENT_ID": "$root-lookup",
            }
            buf = io.StringIO()
            with mock.patch.dict(os.environ, env_lookup, clear=False), contextlib.redirect_stdout(buf):
                rc = watchlist.main(
                    [
                        "--state-dir",
                        str(state_dir),
                        "add",
                        "--name",
                        "Lookup Only Item",
                        "--offer-price",
                        "50.00",
                        "--offer-merchant",
                        "Shop Z",
                        "--offer-url",
                        "https://shop-z.de/item",
                    ]
                )
            self.assertEqual(rc, 0)

            cfg = runner.Config(
                agy_bin="/run/current-system/sw/bin/agy",
                bwrap_bin=None,
                agy_project="Homelab",
                agy_model="gemini-helium-medium",
                agy_timeout="10m",
                subprocess_timeout=720.0,
                work_dir=state_dir,
                state_dir=state_dir,
                matrix_homeserver="http://127.0.0.1:8008",
                matrix_access_token="token",
                default_matrix_room_id="!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw",
            )

            scenarios = [
                # Run 1: exact same initial offer at 120 EUR -> rejected / deduped, stays silent
                [
                    {
                        "title": "Anker Powerbank",
                        "merchant": "Shop A",
                        "price_eur": 120.0,
                        "condition": "new",
                        "url": "https://www.shop-a.de/anker?gclid=123",
                    }
                ],
                # Run 2: cheaper offer at 112 EUR -> notifies and lowers baseline to 112 EUR
                [
                    {
                        "title": "Anker Powerbank",
                        "merchant": "Shop B",
                        "price_eur": 112.0,
                        "shipping_eur": 0.0,
                        "condition": "new",
                        "url": "https://shop-b.de/anker",
                    }
                ],
                # Run 3: another shop at 115 EUR -> above updated baseline 112 EUR, stays silent
                [
                    {
                        "title": "Anker Powerbank",
                        "merchant": "Shop C",
                        "price_eur": 115.0,
                        "condition": "new",
                        "url": "https://shop-c.de/anker",
                    }
                ],
            ]
            run_idx = {"i": 0}
            prompts_seen: list[str] = []
            sent_messages: list[tuple[str, str, str]] = []

            def fake_agy(_cfg, prompt: str) -> runner.AgyResult:
                prompts_seen.append(prompt)
                self.assertIn("Product ID: deal-1", prompt)
                self.assertNotIn("Lookup Only Item", prompt)
                offers = scenarios[run_idx["i"]]
                return runner.AgyResult(
                    response=json.dumps({"product_id": "deal-1", "offers": offers}),
                    conversation_id=f"c-{run_idx['i']}",
                    status="OK",
                )

            def fake_send(_cfg, room_id: str, thread_root: str, plain_body: str, _html: str) -> str:
                sent_messages.append((room_id, thread_root, plain_body))
                return "$sent-baseline"

            # Run 1: silent
            results1, errors1 = runner.run_all_checks(
                cfg, local_date="2027-01-01", agy_runner=fake_agy, matrix_sender=fake_send
            )
            self.assertEqual(errors1, [])
            self.assertEqual(len(results1), 1)
            self.assertEqual(sent_messages, [])
            self.assertIn("strictly cheaper than 120.00 EUR", prompts_seen[-1])

            # Run 2: notified at 112.00 EUR, baseline updates to 112.00
            run_idx["i"] = 1
            results2, errors2 = runner.run_all_checks(
                cfg, local_date="2027-01-01", agy_runner=fake_agy, matrix_sender=fake_send
            )
            self.assertEqual(errors2, [])
            self.assertEqual(len(sent_messages), 1)
            self.assertIn("< 120.00 EUR excl. shipping (baseline", sent_messages[0][2])
            self.assertIn("112.00 EUR", sent_messages[0][2])
            self.assertIn("vs baseline", sent_messages[0][2])

            saved = watchlist.load_watchlist(state_dir)
            deal1 = watchlist.find_item(saved["items"], item_id="deal-1")
            assert deal1 is not None
            self.assertEqual(deal1["baseline_price_eur"], 112.0)

            # Run 3: 115 EUR rejected against updated baseline 112 EUR
            sent_messages.clear()
            run_idx["i"] = 2
            results3, errors3 = runner.run_all_checks(
                cfg, local_date="2027-01-01", agy_runner=fake_agy, matrix_sender=fake_send
            )
            self.assertEqual(errors3, [])
            self.assertEqual(sent_messages, [])
            self.assertIn("strictly cheaper than 112.00 EUR", prompts_seen[-1])


if __name__ == "__main__":
    unittest.main()
