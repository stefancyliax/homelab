---
name: product-deal-finder
description: Manage tracked products in the Product Deals Matrix room and run twice-daily web deal checks for Germany and Europe with deterministic price and deduplication filters.
---

# Product Deal Finder

Use this skill on `agent-node` for two tasks:

1. Manage tracked products in the `Product Deals` Matrix room (`!k0SHjtydwY1hXPK4Di1F2cHKK6AD1rlIiI-pbhvEHrw`).
2. Search open web sources for matching offers during the twice-daily `product-deal-finder` runs.

## Core Rules

1. **Keep `/home/kay/workspace/homelab` read-only.** Never create, edit, or delete files in `/home/kay/workspace/homelab`. Manage watchlist state only through the `product-deal-finder` CLI under `/home/kay/.local/state/product-deal-finder`.
2. **Exclude shipping from price checks.** Always compare the item price in `EUR` without shipping costs.
3. **Target Germany (`.de`) and Europe (`EUR`).** Search German and European shops and marketplaces. Include eBay (`ebay.de`) and Kleinanzeigen (`kleinanzeigen.de`) when the product condition is `used` or `any`.
4. **Skip CAPTCHA-gated sites.** Use web search first. Use `Agent Browser` through `Executor` (`agent-browser` app) when a site needs browser rendering. Never solve or bypass CAPTCHAs or anti-bot walls.
5. **Follow pragmatic ASD-STE100 writing rules.** Write short, active sentences with one idea per sentence. In interactive Matrix replies, match the user's language (German or English).

## Workflow 1: Matrix Intake and Thread Management

`agy-matrix-bridge` passes `MATRIX_ROOM_ID`, `MATRIX_THREAD_ROOT`, and `MATRIX_EVENT_ID` to `agy` through environment variables. The `product-deal-finder` CLI reads these variables by default.

### Add a New Product (Top-Level Room Message)

1. Extract the product name and concrete search specs (model, storage, color, or edition).
2. Extract the product condition (`new`, `used`, or `any`). Default to `new` if the message omits the condition.
3. Extract the price target:
   - **Fixed limit** (for example, `Limit 100 Euro` or `unter 250 €`): use `--target-type fixed --max-price <EUR>`.
   - **Relative goal** (for example, `"billiger"` or `10% billiger`): use `--target-type relative` with `--min-discount 5` (or the requested higher percentage).
4. If the message lacks a clear product name or price goal, ask one brief clarifying question in the thread. Do not store an incomplete entry.
5. Save the tracked product with the CLI:
   ```bash
   product-deal-finder add \
     --name "<Product Name>" \
     --query "<Search Query>" \
     --condition new \
     --target-type fixed \
     --max-price 100 \
     --notes "<Optional Variant Notes>"
   ```
   For a relative `"billiger"` entry:
   ```bash
   product-deal-finder add \
     --name "<Product Name>" \
     --condition used \
     --target-type relative \
     --min-discount 5
   ```
6. Reply concisely with the saved product ID, condition, price goal (excluding shipping), and check schedule (`07:00` and `17:00` `Europe/Berlin`).

### Manage an Existing Product (Thread Reply)

1. Inspect the item for the current thread:
   ```bash
   product-deal-finder show
   ```
2. Run the matching command for the user's request:
   - Pause tracking: `product-deal-finder pause`
   - Resume tracking: `product-deal-finder resume`
   - Update fields (for example, price limit, condition, or notes): `product-deal-finder update --max-price 85`
   - Remove tracking: `product-deal-finder remove`
   - List all tracked items: `product-deal-finder list`
3. Confirm the updated state concisely in the thread.

## Workflow 2: Scheduled Twice-Daily Deal Search

`product-deal-finder.service` calls `agy -p` once per active item at `07:00` and `17:00` (`Europe/Berlin`).

1. Search German (`.de`) and European (`EUR`) price comparison sites and shops (for example, Idealo, Geizhals, MyDealz, Billiger.de, and retailer sites).
2. For `used` or `any` products, also search `ebay.de`, `kleinanzeigen.de`, and reputable refurbished shops.
3. Open dynamic pages through `Executor`'s `agent-browser` app when web search lacks exact prices or stock status.
4. Skip any site that blocks access with a CAPTCHA or anti-bot challenge. Record the domain in `skipped_captcha_sources`.
5. Verify that every offer matches the exact product and requested condition. Exclude accessories, spare parts, empty boxes, and broken items.
6. Record each offer's item price in `EUR` excluding shipping in `price_eur`. Put shipping cost in `shipping_eur` if known.
7. For `relative` (`"billiger"`) products, estimate a realistic current market price (`market_price_eur`, excluding shipping) from standard in-stock German or European listings.
8. Return ONLY the strict JSON object requested by the runner prompt. Do not modify watchlist files during scheduled runs because `runner.py` applies price filtering, deduplication, Matrix thread delivery, and state persistence deterministically.
