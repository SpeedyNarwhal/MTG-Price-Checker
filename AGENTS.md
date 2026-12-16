# AGENTS.md

## Project Overview

MTG Price Checker is a terminal-based Python application that compares Magic: The Gathering card prices across multiple Canadian game stores.

Input:

- A text file containing card names (one per line)

Output:

- A CSV price matrix:

  - rows = cards
  - columns = stores
  - cell = lowest Near Mint in-stock CAD price OR status indicator

- An optional audit CSV (only when `--audit` is set) with debugging and traceability details:

  - status
  - chosen product URL
  - notes/errors

- An optional Excel workbook (`--excel` or desktop **Download Excel**) with Prices + Shopping Lists

The project is intentionally modular so new stores can be added independently.

---

# Input File Format

Parsed by `input/decklist_parser.py`:

- One card per line
- Optional quantity prefix: `4 Sol Ring` (quantity is parsed but **not used** in pricing today)
- Lines starting with `#` are treated as comments and ignored
- Encodings tried in order: `utf-8-sig`, `utf-8`, `utf-16`

---

# Output Format

Written by `output/csv_writer.py` (CSV) and `output/xlsx_writer.py` (Excel):

**Price matrix cells:**

- `FOUND` → `$X.XX`
- `NOT_FOUND` / `OUT_OF_STOCK` → status string
- `ERROR` → `ERROR: {notes}`

**Audit CSV:**

- Optional; requires `--audit path/to/audit.csv`
- One row per card/store with status, price, product URL, and notes

**Excel workbook:**

- Optional CLI: `--excel path/to/prices.xlsx`
- Desktop app: **Download Excel** on the results screen (includes current Buy-at picks)
- Sheets: `Prices` (Qty + store prices as clickable links + Buy-at dropdown) and `Shopping Lists` (static rows from current Buy-at picks + per-store subtotals)

---

# Current Supported Stores

Implemented:

- Danireon
- Silver Goblin
- Hobbiesville
- Face to Face Games
- Wizard Tower
- Imaginaire
- `demo` — offline fake Face to Face + Danireon adapters (Sol Ring / Arcane Signet only; no HTTP)

Planned:

- (none)

---

# High-Level Architecture

```text
src/mtg_price_checker/
├── cli.py
├── domain/
├── stores/
│   ├── danireon.py
│   ├── silvergoblin.py
│   ├── hobbiesville.py
│   ├── facetoface.py
│   ├── wizardtower.py
│   ├── imaginaire.py
│   ├── shopify_common.py
│   └── fake.py
├── services/
│   ├── price_checker.py
│   └── store_registry.py
├── infra/
│   ├── http_client.py
│   ├── browser_http_client.py
│   ├── chrome_launcher.py
│   └── imaginaire_http_client.py
├── input/
│   └── decklist_parser.py
├── output/
│   └── csv_writer.py
└── tests/

scripts/
└── debug_http_status.py
```

## Important Modules

### `stores/`

Contains one adapter per store.

Each store has completely custom parsing logic because every website behaves differently.

Current adapters:

- `danireon.py`
- `silvergoblin.py`
- `hobbiesville.py`
- `facetoface.py`
- `wizardtower.py`
- `shopify_common.py` (shared Shopify JSON helpers)
- `fake.py` (demo/offline adapters)

### `services/price_checker.py`

Shared orchestration logic:

- batch preload for `BatchStoreAdapter` stores (Face to Face, Wizard Tower, Imaginaire) before the card loop
- per-card store queries (sequential or parallel via `ThreadPoolExecutor`)
- selects lowest valid in-stock quote (respects `finish_preference` and `min_condition`, default NM)
- handles statuses and audit notes (`Checked N product listings.`)
- store circuit-breaker logic (403/429 disables store for remainder of run)
- thread-safe circuit breaker when `--parallel-stores` is active
- progress logging to stderr for lists over 20 cards: `[i/N] Card — Store STATUS, ...`

```mermaid
flowchart TD
    preload[F2F preload_cards batch POST]
    cardLoop[For each card]
    parallel{parallel_stores?}
    threadPool[ThreadPoolExecutor per store]
    sequential[Sequential store loop]
    query[search_card + build_price_result]
    breaker[Circuit breaker on 403/429]

    preload --> cardLoop
    cardLoop --> parallel
    parallel -->|yes| threadPool --> query
    parallel -->|no| sequential --> query
    query --> breaker
```

### `services/store_registry.py`

Store wiring via `build_stores()`:

- each real store adapter gets its **own** `HttpClient` or `BrowserHttpClient` instance (separate session and rate-limit clock)
- all clients share the same disk cache directory (`.cache/http`, keyed by URL hash)
- `--use-browser` applies to Danireon, Silver Goblin, and Hobbiesville; Imaginaire always uses `ImaginaireHttpClient` (hidden system Chrome over CDP); Face to Face and Wizard Tower always use plain `HttpClient`
- per-store default max products: Danireon 12, Silver Goblin 12, Hobbiesville 12, Face to Face 5, Wizard Tower 100 (lookup returns all products per card)

Supported store IDs and aliases:

- `danireon`
- `silvergoblin`, `silver-goblin`, `silver_goblin`
- `hobbiesville`, `hobbies-ville`, `hobbies_ville`
- `facetoface`, `face-to-face`, `face_to_face`, `f2f`
- `wizardtower`, `wizard-tower`, `wizard_tower`, `wt`
- `demo`

### `infra/http_client.py`

Shared HTTP infrastructure:

- request delay (`min_seconds_between_requests`)
- disk caching (GET and POST)
- 429 retry with `Retry-After` or 45s backoff (up to 2 retries)
- GET text / GET JSON / POST JSON / POST form helpers (via shared `requests.Session`)
- per-host session warmup (homepage visit before first request)
- browser navigation headers (`Referer`, `Sec-Fetch-*`)
- optional cookies file import

### `infra/browser_http_client.py`

Playwright-backed HTTP client for Shopify stores when `--use-browser` is set:

- no disk cache
- no `min_seconds_between_requests` throttling
- requires `pip install mtg-price-checker[browser]` and `playwright install chromium`

### `domain/`

Shared domain models:

- `RequestedCard` (includes `finish_preference` default `EITHER`, `min_condition` default `NM`)
- `StoreQuote`
- `PriceResult`
- enums for condition, finish, result status

---

# Core Business Rules

## Valid Quote Selection

The app only considers:

- condition at least as good as `RequestedCard.min_condition` (default: `NM`)
- in-stock
- CAD prices
- finish matching `RequestedCard.finish_preference` (default: either foil or nonfoil)

Condition ladder (best → worst): `NM` > `LP` > `MP` > `HP` > `DMG`.

Store labels are normalized into that ladder (e.g. Imaginaire `SP` and Face to Face `PL` → `LP`; Danireon “Lightly Played” → `LP`).

CLI: `--min-condition LP` (aliases: `SP`, `PL`, `lightly-played`, …) accepts NM and LP quotes and picks the lowest price among them.

The final selected result per store/card is:

- lowest valid in-stock price meeting condition + finish preferences

## Product Discovery — No Price-Sorted Search

**Never sort search results by price.** Stores mix TCGs; cheap wrong-game products can rank first if sorted by price.

Safe pipeline:

1. Discover product URLs in relevance order (suggest + HTML search merge)
2. Fetch up to N candidate product pages
3. Exact card name match filters wrong-TCG hits
4. Choose lowest NM in-stock quote among valid matches

## Status Semantics

### `FOUND`

At least one valid NM in-stock quote exists.

### `OUT_OF_STOCK`

Card exists at the store but no valid NM in-stock quote exists.

### `NOT_FOUND`

No matching product/card found.

### `ERROR`

HTTP errors, parsing failures, unexpected response shapes, etc.

---

# Current Store Implementations

# Danireon

Strategy (JSON-first):

1. Search via Shopify Predictive Search:
   `/search/suggest.json?q=...&resources[type]=product&resources[limit]=10&resources[limit_scope]=each`
2. Also fetch full HTML search page and merge product URLs (relevance order, no price sort)
3. Parse product URLs from JSON (never skip HTML search when suggest returns results)
4. Fetch product details via `/products/{handle}.js` for up to N candidates
5. Parse condition/price/inventory from variant JSON (HTML product page fallback)

Notes:

- Uses shared helpers in `shopify_common.py`
- Session warmup + browser-like headers reduce 403 rate limits
- Default max product detail fetches per card: 12
- Exact card name match filters wrong-TCG search hits before price comparison

---

# Silver Goblin

Strategy (JSON-first):

1. Search via `/search/suggest.json` plus full HTML search merge (relevance order, no price sort)
2. Fetch `/products/{handle}.js` for up to N candidate products
3. Parse variants for condition, price, inventory
4. HTML product page fallback only for non-403/429 parse failures

Notes:

- Uses shared helpers in `shopify_common.py`
- Default max product detail fetches per card: 12
- Exact card name match filters wrong-TCG search hits before price comparison

---

# Hobbiesville

Strategy (JSON-first):

1. Search via `/search/suggest.json` plus full HTML search merge (relevance order, no price sort)
2. Fetch `/products/{handle}.js` for up to N candidate products
3. Parse variants for condition (`NM` / `LP` / `MP`), price (cents), and availability
4. No HTML product-page fallback (`.js` is the primary path); HTML search merge is usually empty because product links are JS-embedded

Notes:

- Uses shared helpers in `shopify_common.py` (including abbreviated condition labels)
- Titles like `Sol Ring (LTC-284)` / `Sol Ring (Borderless) (SOC-427) Foil`
- Default max product detail fetches per card: 12
- Exact card name match filters wrong-TCG / toy search hits before price comparison
- Multi-TCG catalog; no deck builder endpoint

---

# Wizard Tower

IMPORTANT:
The **primary** path uses the Deck Builder lookup JSON endpoint (no HTML scraping, no browser).

## Primary Path — Deck Builder Batch POST

### Endpoint

```text
POST https://store.wizardtower.com/apps/deckbuilder/lookup
```

### Payload Shape

```json
{
  "game": "magic",
  "names": ["Sol Ring", "Arcane Signet"]
}
```

### Response Shape

Useful data is under `results[]`:

- `cardName`
- `match` (`exact` or `none`)
- `products[]` with `title`, `full_title`, `url`, `card_set`, `collector_number`, `tags`, `variants[]`

Each variant contains:

- `condition_code` (`NM` / `SP` / `MP` / `HP`)
- `price` (CAD number)
- `inventory_quantity`
- `available`

Finish comes from tag `mtg_mtg_finish` (`Regular` → nonfoil; any `*Foil*` → foil). `SP` maps to `LP`.

### Batch Preload Architecture

Wizard Tower supports batch loading via `BatchStoreAdapter`:

- one POST per chunk of up to **100** card names (API max)
- preload all results into an internal quote cache
- parse **all** product variants returned for each exact match (no pre-price truncation)
- `search_card()` reads from preloaded data

No HTML / Shopify `.js` fallback in v1.

---

# Face to Face Games

IMPORTANT:
The **primary** path uses the Deck Builder JSON endpoint, not HTML search scraping.

## Primary Path — Deck Builder Batch POST

### Endpoint

```text
POST https://facetofacegames.com/apps/prod-indexer/deckBuilder/search
```

### Payload Shape

```json
{
  "sort": false,
  "filters": [
    {
      "field": "Card Name",
      "values": ["Sol Ring", "Arcane Signet"]
    },
    {
      "field": "in_stock",
      "values": ["1"]
    }
  ]
}
```

### Response Shape

Useful data is under:

```json
{
  "Cards": {
    "Sol Ring": [...],
    "Arcane Signet": [...]
  }
}
```

Each product entry contains:

- `_source.handle`
- `_source.General_Card_Name`
- `_source.MTG_Set_Name`
- `_source.MTG_Collector_Number`
- `_source.MTG_Foil_Option`
- `_source.variants`

Each variant contains:

- `price`
- `inventoryQuantity`
- `selectedOptions`

Condition is found in:

- `selectedOptions`
- option name `"Condition"`

### Batch Preload Architecture

Face to Face supports batch loading.

It should:

- make ONE POST request for the full card list
- preload all results
- store quotes internally
- parse **all** in-stock printings returned for each card (no pre-price truncation)

`search_card()` should:

- read from preloaded data
- not make one POST per card during normal runs

This is implemented via:

- `BatchStoreAdapter` protocol and `preload_cards()` call before card/store loops

This dramatically improves:

- speed
- request count
- reliability

## Fallback Path — HTML Search

If batch preload fails (except HTTP 429, which is re-raised):

1. HTML search page `/search?q=...&type=product`
2. Up to N product detail pages (default 5)
3. Parse condition/price from product HTML

This fallback exists in `facetoface.py` but should not be the normal code path.

---

# Imaginaire

Imaginaire's only batch source is its **deck builder** (`/fr/magic/constructeur-de-deck.html`). The whole site sits behind a Cloudflare JavaScript challenge, so every request goes through a real Chrome that the app keeps **off-screen**.

## Why a hidden browser (and not plain HTTP)

- Plain `requests` gets `403` with `cf-mitigated: challenge` on every path (search, deck builder, AJAX). A TLS fingerprint fix (`curl_cffi`) does not help: the challenge needs JavaScript.
- Exported `cf_clearance` cookies are bound to the browser that earned them; importing them into another client loops.
- `POST /ajax/getDeckBuilder.asp` only **serializes** the list (`|qty=1|name=sol ring*...^condition=NM`). The page then form-POSTs that to `/fr/magic/recherche-avancee/resultatsDeckBuilder.html`, and that route returns a 404 page unless it is a real form navigation, so in-page `fetch()` cannot replace the submit.

## Flow (`infra/imaginaire_http_client.py`)

1. `chrome_launcher.ensure_chrome_for_imaginaire()` attaches to Chrome at `--browser-cdp-url` (default `http://127.0.0.1:9222`) if something is listening there; otherwise it launches system Chrome **off-screen** on that port (`--window-position=-32000,-32000` plus anti-throttling flags so the challenge script keeps running) with profile `~/.mtg-chrome-profile`.
2. Playwright attaches over CDP and opens the deck builder.
3. **Cloudflare**: usually auto-passes in ~1–6 s while hidden. If the deck builder is not ready within 20 s, the window is moved on-screen (CDP `Browser.setWindowBounds`) so the user can solve the check, then moved back off-screen. An attached (user-owned) Chrome is never moved.
4. **Submit from page JavaScript**: set the textarea (one lowercase name per line), set condition `NM`, call `#send2.click()`. No mouse, keyboard, or clipboard. Readiness waits for `window.__cfRLUnblockHandlers` because Cloudflare Rocket Loader swallows the click until its deferred scripts run; a click that does not navigate within 10 s is retried once.
5. **Capture**: poll the results page until listings stream in and `div.magicdecklist` summaries fill (they appear all at once at the end), or the DOM is quiet for 8 s (the site silently drops unknown names). Return the joined `li.card-listing` HTML.
6. A challenge on the results page triggers one re-clear and retry.
7. `close()` disconnects, and closes Chrome only if the client launched it.

Batching: `stores/imaginaire.py` preloads in chunks of **100** names (probed fine up to 120; ~30 s for 40 cards, ~40 s for 120).

## Parsing (`stores/imaginaire.py`)

- Cheapest NM in-stock price per card is read from **`div.magicdecklist`** (deck builder summary row), not the first `div.price-listing`
- Summary shape: `div.magicdecklist div.listinfo` contains two spans — line text (`1 x Set Name (NM)`) and price (`2.49$`)
- When the summary condition is worse than `--min-condition` (e.g. `(SP)` with default NM), the parser falls back to scanning `div.price-listing` tables
- Listing rows emit all in-stock conditions; shared selection keeps quotes at/above `min_condition` (Imaginaire `SP` maps to `LP`)

## Install and probe

```powershell
pip install -e ".[browser]"
python scripts/probe_imaginaire.py                      # hidden Chrome end-to-end
python scripts/probe_imaginaire.py "Sol Ring" "Counterspell"
python scripts/probe_imaginaire.py --browser-cdp-url http://127.0.0.1:9222   # attach to your own Chrome
```

Requires Google Chrome installed (Playwright's bundled Chromium is not used for Imaginaire). Reset a stuck profile by deleting `~/.mtg-chrome-profile`.

**CLI flags:** `--browser-cdp-url` (attach target / launch port), `--browser-profile-dir` (Chrome user-data dir).

---

# HTTP Infrastructure

## Shared HttpClient Features

Features:

- request delay between live (uncached) requests
- disk caching for GET and POST responses
- 429 retry: up to 2 retries, honoring `Retry-After` header or 45s backoff
- GET text / GET JSON / POST JSON / POST form helpers
- per-host session warmup
- browser navigation headers
- optional cookies file import

Note: 429 retry is distinct from the circuit breaker. Retries happen within a single request; the circuit breaker disables the entire store for the run after a 403 or 429 propagates as an error.

## Cache

Cache entries currently expire after:

- 24 hours (configurable via `--cache-ttl-hours`)

Reason:
Store inventory updates daily.

Cache directory: `.cache/http` (URL-hash filenames, shared across all store HttpClient instances).

Cache hits skip both network requests and request-delay sleeps.

## Request Delay

The app intentionally spaces live HTTP requests to avoid hammering stores.

CLI tuning options exist for:

- request delay
- max products per card

---

# Important Reliability Features

# Store Circuit Breaker

The app disables stores during a run after:

- HTTP 403
- HTTP 429

Reason:
Avoid repeatedly hammering a blocked/rate-limited store.

Behavior:

- first 403/429:

  - current request becomes ERROR
  - store disabled for remainder of run
- subsequent cards:

  - store is skipped
  - ERROR returned immediately

Other stores continue normally.

In parallel mode, circuit-breaker state updates are protected by a thread lock.

---

# HTTP Headers and Session Behavior

The shared HttpClient uses browser-like headers:

- User-Agent
- Accept
- Accept-Language
- Sec-Fetch-* navigation headers

Session behavior:

- cookies persist across requests within a run (do not clear between GETs)
- first request to each store host warms up via homepage GET
- optional `--cookies-file` loads Netscape-format cookies from a browser export

---

# Tools / Diagnostics

## `scripts/debug_http_status.py`

Probes Danireon and Silver Goblin HTTP behavior under run-like patterns (cold vs warmed session, suggest vs product fetch).

```powershell
python scripts/debug_http_status.py
python scripts/debug_http_status.py --cards "Sol Ring" "Counterspell" --delay-seconds 2
```

Useful when diagnosing 403/429 issues before tuning CLI flags.

---

# Troubleshooting 403 / 429 Errors

If Shopify stores start returning errors again:

1. Increase delay: `--request-delay-seconds 15`
2. Lower product cap: `--max-products-per-card 2`
3. Export browser cookies and pass `--cookies-file path/to/cookies.txt`
4. Use Playwright fallback for Shopify stores: `--use-browser` (requires `pip install mtg-price-checker[browser]` and `playwright install chromium`)
5. Run `python scripts/debug_http_status.py` to compare cold vs warmed session behavior

The circuit breaker disables a store for the remainder of a run after the first 403 or 429, so other stores continue normally.

---

# CLI Features

Entry point: `mtg-prices` (or `python -m mtg_price_checker.cli`).

| Flag | Default | Notes |
|------|---------|-------|
| `input_file` | (required) | Deck list text file |
| `--stores` | `danireon` | Space-separated store IDs |
| `--min-condition` | `NM` | Worst accepted condition (`NM`, `LP`/`SP`/`PL`, `MP`, `HP`, `DMG`) |
| `--output` / `-o` | `output/prices.csv` | Price matrix CSV |
| `--audit` | off | Optional audit CSV path |
| `--excel` | off | Optional Excel workbook path (Prices + Shopping Lists) |
| `--max-products-per-card` | per-store defaults | Bulk sets 8 unless overridden |
| `--request-delay-seconds` | 8.0 accurate / 2.0 bulk | Resolved by `build_cli_run_options()` |
| `--cache-ttl-hours` | 24 | Cache TTL |
| `--no-cache` | off | Disable cache reads/writes |
| `--cookies-file` | off | Netscape cookie export |
| `--use-browser` | off | Playwright for Danireon, Silver Goblin, Hobbiesville |
| `--browser-headed` | off | With `--use-browser`: visible Playwright window |
| `--browser-cdp-url` | `http://127.0.0.1:9222` | Imaginaire: attach to Chrome here, else launch hidden Chrome on this port |
| `--browser-profile-dir` | `~/.mtg-chrome-profile` | Imaginaire Chrome user-data directory |
| `--bulk` | off | Fast mode preset (see below) |
| `--parallel-stores` | off | Parallel per-card store queries; auto-on with `--bulk` |
| `--no-parallel-stores` | off | Force sequential even with `--bulk` |

Progress lines on stderr are automatic when the input list has more than 20 cards.

## Accurate mode (default)

Best for small lists or when you want the broadest product discovery:

- `--request-delay-seconds 8` (default)
- `--max-products-per-card 12` for Shopify stores (default)
- sequential store queries

```powershell
mtg-prices cards.txt `
  --stores danireon silvergoblin facetoface `
  --request-delay-seconds 8 `
  --max-products-per-card 12 `
  --output output/prices.csv `
  --audit output/audit.csv
```

## Bulk mode (`--bulk`)

Fast scan for large deck lists (~20–25 minutes cold for ~84 cards across three stores; verified ~22 min smoke test with 0 ERROR rows):

- `--request-delay-seconds 2`
- `--max-products-per-card 8`
- parallel store queries per card
- progress lines on stderr for lists over 20 cards

```powershell
mtg-prices american-muscle-6-16.txt `
  --bulk `
  --stores danireon silvergoblin facetoface `
  --output output/bulk-prices.csv `
  --audit output/bulk-audit.csv
```

Each store adapter gets its own `HttpClient` instance so parallel Shopify requests do not share a single global rate-limit clock. Cache files are still shared by URL hash under `.cache/http`.

Explicit flags override bulk presets, e.g. `--bulk --request-delay-seconds 5`.

Cached replay (same day, omit `--no-cache`): typically a few minutes regardless of mode.

---

# Testing

The project uses pytest.

Important tests:

- parser tests per store (`test_danireon_parser.py`, `test_silver_goblin_parser.py`, `test_hobbiesville_parser.py`, `test_face_to_face_parser.py`)
- Face to Face batch preload tests
- circuit breaker and parallel vs sequential parity tests (`test_price_checker.py`)
- quote selection tests
- Shopify common helper tests (`test_shopify_common.py`)
- bulk CLI wiring (`test_cli.py`)
- per-store HttpClient instances (`test_store_registry.py`)
- decklist parser tests (`test_decklist_parser.py`)

Always run before commit:

```powershell
ruff format .
ruff check . --fix
pytest
```

---

# Development Guidelines

## Design Philosophy

Keep:

- store-specific parsing isolated
- shared business logic centralized
- HTTP infrastructure reusable
- adapters modular

## When Adding New Stores

Preferred order of strategies:

1. Official/public JSON endpoint
2. Search endpoint returning structured JSON
3. Embedded product JSON
4. HTML scraping
5. If nothing else works:
- browser automation
- Playwright/Selenium unless absolutely necessary
- copying cookies
- anti-bot bypass techniques

## Desired Future Improvements

Potential future milestones:

- async request pipeline
- better fuzzy card matching
- Scryfall metadata integration
- pretty UI/web frontend
- deck import formats
- price history
- buy optimization across stores

---

# Known Current Situation

All milestones (including Imaginaire) are on `main`:

- Danireon, Silver Goblin, Hobbiesville, Face to Face, Wizard Tower adapters
- Imaginaire batch deck-builder adapter (hidden system Chrome over CDP)
- reliability infrastructure (headers, cache, circuit breaker, cookies, Playwright fallback)
- bulk mode with parallel store queries and per-store HttpClient instances

Live store strategies:

- **Face to Face**: stable, fastest adapter, single batch Deck Builder POST
- **Wizard Tower**: batch Deck Builder lookup POST (`game=magic`, chunks of ≤100 names)
- **Danireon**: JSON suggest search + product `.js` parsing
- **Silver Goblin**: JSON suggest search + product `.js` parsing
- **Hobbiesville**: JSON suggest search + product `.js` parsing (NM/LP/MP variant options)
- **Imaginaire**: deck builder driven in an off-screen Chrome (JS submit, DOM capture, chunks of 100); NM summary from `div.listinfo`, else price-listing tables

Reliability features in place:

- browser-like headers and session warmup
- request throttling and 24h cache TTL
- 429 retry within requests; circuit breaker on persistent 403/429
- optional cookies file and Playwright fallback for Shopify stores
- Imaginaire Cloudflare auto-passes in hidden Chrome; window shown only for a human check

---

# Manual Smoke Tests

## Face to Face

```powershell
Set-Content -Path f2f-test.txt -Value @(
  "Sol Ring",
  "Arcane Signet",
  "Counterspell"
) -Encoding utf8

mtg-prices f2f-test.txt `
  --stores facetoface `
  --output output/f2f-prices.csv `
  --audit output/f2f-audit.csv
```

## Hobbiesville

```powershell
Set-Content -Path hobbiesville-test.txt -Value @(
  "Sol Ring",
  "Arcane Signet",
  "Counterspell"
) -Encoding utf8

mtg-prices hobbiesville-test.txt `
  --stores hobbiesville `
  --output output/hobbiesville-prices.csv `
  --audit output/hobbiesville-audit.csv
```

## Wizard Tower

```powershell
Set-Content -Path wt-test.txt -Value @(
  "Sol Ring",
  "Arcane Signet",
  "Counterspell"
) -Encoding utf8

mtg-prices wt-test.txt `
  --stores wizardtower `
  --output output/wt-prices.csv `
  --audit output/wt-audit.csv
```

## Imaginaire

```powershell
Set-Content -Path imaginaire-test.txt -Value @(
  "Sol Ring",
  "Arcane Signet",
  "Counterspell"
) -Encoding utf8

mtg-prices imaginaire-test.txt `
  --stores imaginaire `
  --output output/imaginaire-prices.csv `
  --audit output/imaginaire-audit.csv
```

No window should appear. If Cloudflare wants a human check, Chrome pops up on its own; solve it and the run continues.

## Multi-store (accurate)

```powershell
Set-Content -Path three-store-test.txt -Value @(
  "Sol Ring",
  "Arcane Signet",
  "Counterspell",
  "Command Tower",
  "Blood Crypt"
) -Encoding utf8

mtg-prices three-store-test.txt `
  --stores danireon silvergoblin facetoface `
  --request-delay-seconds 8 `
  --max-products-per-card 12 `
  --output output/three-store-prices.csv `
  --audit output/three-store-audit.csv
```

## Bulk deck list

```powershell
mtg-prices american-muscle-6-16.txt `
  --bulk `
  --stores danireon silvergoblin facetoface `
  --output output/bulk-prices.csv `
  --audit output/bulk-audit.csv
```
