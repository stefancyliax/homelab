---
name: product-deal-finder
description: Search the cheapest offer immediately on product intake in the Product Deals Matrix room, store items paused until a price target is requested, and run twice-daily checks for Germany and Europe.
---

# Product Deal Finder

Use this skill on `agent-node` for two tasks:

1. Search the cheapest current offer on product intake and manage tracked items in the `Product Deals` Matrix room (`!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw`).
2. Search open web sources for active items during the twice-daily `product-deal-finder` runs.

## Core Rules

1. **Keep `/home/kay/workspace/homelab` read-only.** Never create, edit, or delete files in `/home/kay/workspace/homelab`. Manage watchlist state only through the `product-deal-finder` CLI under `/home/kay/.local/state/product-deal-finder`.
2. **Exclude shipping from price checks.** Always compare the item price in `EUR` without shipping costs.
3. **Target Germany (`.de`) and Europe (`EUR`).** Search German and European shops and marketplaces. Include eBay (`ebay.de`) and Kleinanzeigen (`kleinanzeigen.de`) when the condition is `used` or `any`.
4. **Skip CAPTCHA-gated sites.** Use web search first. Use `Agent Browser` through `Executor` (`agent-browser` app) when a site needs browser rendering. Never solve or bypass CAPTCHAs or anti-bot walls.
5. **Follow pragmatic ASD-STE100 writing rules.** Write short, active sentences with one idea per sentence. In interactive Matrix replies, match the user's language (German or English).

## Workflow 1: Matrix Intake and Thread Management

`agy-matrix-bridge` passes `MATRIX_ROOM_ID`, `MATRIX_THREAD_ROOT`, and `MATRIX_EVENT_ID` to `agy` through environment variables. The `product-deal-finder` CLI reads these variables by default.

### New Product Post (Top-Level Room Message)

1. Extract the product name and concrete specs (model, storage, color, or edition).
2. Extract the condition (`new`, `used`, or `any`). Default to `new` if the message omits the condition.
3. Check for an optional price target:
   - **No price target:** Run a lookup-only intake (`--target-type none`, stored `paused`).
   - **Fixed limit** (for example, `Limit 100 Euro` or `unter 250 €`): Use `--target-type fixed --max-price <EUR>` (stored `active`).
   - **Relative goal without percentage** (for example, `"billiger"`): Use `--target-type relative` without `--min-discount` (stored `active`).
   - **Relative goal with percentage** (for example, `10% billiger`): Use `--target-type relative --min-discount <PCT>` (stored `active`).
4. Ask one brief clarifying question if the message lacks a clear product name. Do not search or store an incomplete entry.
5. Search German (`.de`) and European (`EUR`) sources immediately for the cheapest verified offer.
   - Apply the same rules as scheduled checks: exclude shipping, match the exact product and condition, include `ebay.de` and `kleinanzeigen.de` for `used` or `any`, and skip CAPTCHA-gated sites.
6. Save the product and the cheapest verified offer (if found) with `product-deal-finder add`:
   - Lookup only (no price target, stored `paused`):
     ```bash
     product-deal-finder add \
       --name "<Product Name>" \
       --query "<Search Query>" \
       --condition new \
       --offer-price 120.00 \
       --offer-merchant "<Shop>" \
       --offer-title "<Listing Title>" \
       --offer-url "https://..." \
       --offer-shipping 4.99 \
       --notes "<Optional Variant Notes>"
     ```
   - Immediate activation with a fixed limit (stored `active`):
     ```bash
     product-deal-finder add \
       --name "<Product Name>" \
       --query "<Search Query>" \
       --condition new \
       --target-type fixed \
       --max-price 100 \
       --offer-price 120.00 \
       --offer-merchant "<Shop>" \
       --offer-title "<Listing Title>" \
       --offer-url "https://..."
     ```
   - Immediate activation with `"billiger"` (stored `active`; add `--min-discount <PCT>` only for an explicit percentage):
     ```bash
     product-deal-finder add \
       --name "<Product Name>" \
       --condition used \
       --target-type relative \
       --offer-price 120.00 \
       --offer-merchant "<Shop>" \
       --offer-title "<Listing Title>" \
       --offer-url "https://..."
     ```
   - Omit the `--offer-*` flags if the search finds no verified offer.
7. Reply concisely in the thread:
   - Report the cheapest verified offer (item price excluding shipping, shop, shipping if known, and link).
   - State clearly if no verified offer was found, and mention skipped CAPTCHA-gated sites briefly.
   - When stored `paused`, share the product ID and note that scheduled checks (`07:00` and `17:00`) start after a reply with a limit or `"billiger"`.
   - When stored `active`, confirm the product ID, condition, price goal (excluding shipping), and check schedule (`07:00` and `17:00` `Europe/Berlin`).

### Manage an Existing Product (Thread Reply)

1. Inspect the item for the current thread:
   ```bash
   product-deal-finder show
   ```
2. Run the matching command for the user's request:
   - Activate with a fixed limit: `product-deal-finder update --target-type fixed --max-price 100 --status active`
   - Activate for strictly cheaper offers (`"billiger"` without percentage): `product-deal-finder update --target-type relative --status active`
   - Activate with an explicit percentage (for example, `10% billiger`): `product-deal-finder update --target-type relative --min-discount 10 --status active`
   - Record a newly found offer and anchor `baseline_price_eur`: `product-deal-finder record-offer --price 115.00 --merchant "<Shop>" --title "<Title>" --url "https://..."`
   - Pause tracking: `product-deal-finder pause`
   - Resume tracking: `product-deal-finder resume`
   - Update fields (limit, condition, or notes): `product-deal-finder update --max-price 85`
   - Remove tracking: `product-deal-finder remove`
   - List all tracked items: `product-deal-finder list`
3. Confirm the updated state concisely in the thread.

## Workflow 2: Scheduled Twice-Daily Deal Search

`product-deal-finder.service` calls `agy -p` sequentially at `07:00` and `17:00` (`Europe/Berlin`) for `active` items with a price target.

1. Search German (`.de`) and European (`EUR`) price comparison sites and shops (for example, Idealo, Geizhals, MyDealz, Billiger.de, and retailer sites).
2. For `used` or `any` products, also search `ebay.de`, `kleinanzeigen.de`, and reputable refurbished shops.
3. Open dynamic pages through `Executor`'s `agent-browser` app when web search lacks exact prices or stock status.
4. Skip any site that blocks access with a CAPTCHA or anti-bot challenge. Record the domain in `skipped_captcha_sources`.
5. Verify that every offer matches the exact product and requested condition. Exclude accessories, spare parts, empty boxes, and broken items.
6. Record each offer's item price in `EUR` excluding shipping in `price_eur`. Put shipping cost in `shipping_eur` if known.
7. Estimate `market_price_eur` (excluding shipping) from standard German or European listings when a `relative` item has no `baseline_price_eur`.
8. Return ONLY the strict JSON object requested by the runner prompt. Do not modify watchlist files during scheduled runs because `runner.py` handles price filtering, baseline updates, deduplication, Matrix thread delivery, and state persistence deterministically.
