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
            self.assertEqual(updated["item"]["min_discount_pct"], 5.0)

            shown = self._run_cli(state_dir, ["show"], env=env)
            self.assertEqual(shown["item"]["id"], "deal-1")
            self.assertEqual(shown["reported_offers_count"], 0)

            status = self._run_cli(state_dir, ["status"])
            self.assertEqual(status["active_items"], 1)

            removed = self._run_cli(state_dir, ["remove"], env=env)
            self.assertEqual(removed["status"], "removed")

            listed = self._run_cli(state_dir, ["list"])
            self.assertEqual(listed["count"], 0)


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

        # Missing market price rejects all relative offers
        res_no_market = watchlist.filter_and_deduplicate_offers(
            item, offers, history, market_price_eur=None
        )
        self.assertEqual(len(res_no_market["accepted"]), 0)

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
                agy_bin="/home/kay/.local/bin/agy",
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


if __name__ == "__main__":
    unittest.main()
