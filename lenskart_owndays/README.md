# Lenskart India vs Owndays — quarterly catalog diff

Tracks how Lenskart is integrating **Owndays** (the Japanese optical chain it took a
majority stake in during 2022) into its Indian storefront, using only the two
companies' **public** product catalogs. Each quarter it snapshots both catalogs,
matches SKUs by Owndays model code, normalises attributes into one vocabulary
(optionally with Claude), and diffs against the previous quarter.

```
sitemaps + product pages ──► listing tables ──► code matching ──► signals ──► QoQ diff
 (catalog.py)                 (matching.py)      model & variant    signals.json  reports/*.md
                                   │
                                   └──► Claude: normalise attributes, review ambiguous codes (llm.py, optional)
```

## Quick start

```bash
pip install -r lenskart_owndays/requirements.txt

# this quarter's snapshot (~25 min: ~850 product pages at 2 s/request; resumable)
python -m lenskart_owndays.run snapshot

# next quarter, compare against the previous one
python -m lenskart_owndays.run diff
```

Then open `lenskart_owndays_catalog_diff.ipynb` (repo root) for charts, tables and an Excel export.

Optional Claude step: `ant auth login` (or set `ANTHROPIC_API_KEY`). Without credentials it
is skipped and a rule-based vocabulary map is used instead — everything else still runs.

### Things to know before your first run

| Situation | What happens / what to do |
|---|---|
| **Lenskart prices need an Indian IP.** lenskart.com chooses the storefront by IP (cookies don't override it) and redirects foreign visitors to `/en-us/` etc. | The run detects the redirect, stops fetching Lenskart product pages and records a warning. Sitemap-level data (titles, codes, counts, brand mix) is unaffected. Run from India for INR prices. |
| **lenskart.com may refuse scripted requests** (Cloudflare HTTP 403 — seen from a cloud server; a home connection may be fine). | The tool **does not try to get around this**. It stops and tells you. Open `https://www.lenskart.com/products.xml` in a browser, save it, and run `snapshot --lenskart-sitemap-file products.xml`. |
| Owndays JP product pages are ~3.7 MB each. | JP is used for model codes from its sitemap only (no page fetches). Add `--jp-prices` to also price JP (~3 GB download). |
| Quick test run | `snapshot --max-pdp 20 --no-llm` |

Useful flags: `--lenskart-scope owndays|all|none` (which Lenskart pages to price — `all` is
~4.7k pages, ~2.6 h), `--no-pdp` (sitemaps only), `--delay` (seconds between requests; min 1),
`--quarter 2026Q4`, `--data-dir`.

## Data sources (verified Dec-2026)

| Source | Contents | Size |
|---|---|---|
| `lenskart.com/products.xml` | every Lenskart India product URL + image title (title carries colour, rim, shape, brand, model) | ~4.7k |
| Lenskart product pages | MRP / list / sale price (INR), full spec table, stock flag | Owndays subset by default |
| `owndays.com/sg/en/products.xml` + pages | Owndays Singapore — runs on **Lenskart's platform**, so pages have the identical data layout | ~730 URLs / ~600 frames |
| `owndays.com/sitemap-jp-ja.xml` | Owndays Japan (home market, legacy platform); model code is in the URL | ~800 |
| `api.frankfurter.app` | ECB reference FX at quarter-end | — |

Owndays has **no India storefront** (`owndays.com/in/...` redirects to Singapore), so Owndays
SG + JP are the reference catalogs. Product data is read from each page's embedded Next.js
data (`__NEXT_DATA__`) with schema.org JSON-LD as fallback — no fragile HTML scraping, and no
private/internal APIs.

**Politeness:** robots.txt is honoured with full `*`/`$` wildcard support (Python's built-in
parser silently ignores these, which matters for Lenskart's `Disallow: /en-in/*`); the client
fails closed if robots.txt can't be read; ≥1 s (default 2 s) between requests per host;
429/5xx back off and retry; 401/403 are never retried. The User-Agent is generic and carries
no personal details.

## How matching works

Owndays model codes (`EUJD207P-3S`, colour `C1`) appear in both sites' titles and URLs, so
overlap is decided by **code equality**, never by an LLM. Two levels:

* **model** — same base code (`EUJD207P`), any colour
* **variant** — same base code and colour (`EUJD207P` + `C1`)

Lenskart usually stocks *different colourways* of a shared model than Owndays SG does, so a
variant-only comparison would badly undercount cross-listing.

Code parsing handles real-world mess seen in the data: slug typos (`euaf105-t-2a`,
`euaf104t-2-a`), titles that drop a letter (`EUAF105` for `EUAF105T` → the longer code wins),
`ODE000019` vs `OD E000019`, Lenskart OD-line size suffixes (`M`, `XW`), colour only in the
URL (`.../m-c1-eyeglasses`). When a listing's title and URL give genuinely different codes
(e.g. `EUSUN202N` vs `EUSNP202N`) both are kept, matching tries each, and the listing is
flagged for review.

**Ambiguous cases** go to `ambiguous_pairs.csv` (and to Claude for a second opinion when
enabled): title/URL code conflicts, and codes with the same collection + model number but a
different suffix letter (`SNP1018LE` vs `SNP1018N`). Codes one digit apart (`EUAF104T` vs
`EUAF107T`) are *sibling models* and are deliberately not flagged; model numbers are also
reused across collections (`EUAF104T` Air Fit vs `EUGB104B` Graph Belle are unrelated).

**Prices:** cross-market comparisons use the *regular* price (the platform's "Lenskart Price"),
not the sale price — live data shows transient markdowns of 90%+ (S$12 against S$178 list).
Listings ≥50% below regular price are counted and listed separately.

## The Claude step (optional)

`llm.py` calls `claude-opus-5-5` with structured outputs (strict JSON schema with enum
vocabularies, validated again with Pydantic) to:

1. **normalise** each Owndays listing on both sites into one vocabulary — collection, product
   type, shape, rim, material family, colour family, gender (Owndays says "Wellington"/"Resin",
   Lenskart says "Square"/"Plastic"); and
2. **adjudicate** the few ambiguous code pairs (`same_model` / `different_model` / `cannot_tell`
   + one-line rationale), stored *next to* the deterministic result, never replacing it.

Results are cached by a hash of each item's input (`data/cache/llm_*.json`), so each quarter only
pays for new or changed listings (~860 listings in the first run, in batches of 40). Only public
catalog text is sent. The server-side refusal fallback is enabled (`fallbacks: "default"`).
Final columns `norm_*` use Claude's label where available, else the rule-based map.

## Outputs

`data/snapshots/<quarter>/`

| File | Contents |
|---|---|
| `summary.md` | human-readable snapshot report |
| `signals.json` | headline metrics (below) |
| `lenskart_in.csv`, `owndays_sg.csv`, `owndays_jp.csv` | one row per listing: code, colour, type, brand, prices (local + INR), specs, `norm_*` attributes |
| `lenskart_owndays_matches.csv` | each Owndays listing on Lenskart with its SG/JP model and variant match |
| `owndays_models.csv` | one row per Owndays model across all catalogs: presence, colours, median INR price, LK/SG ratio |
| `ambiguous_pairs.csv` | cases for review (+ Claude verdicts) |
| `meta.json` | run times, FX used, page counts, HTTP stats, LLM status, warnings |
| `pdp_*.jsonl` | parsed product pages (makes the run resumable) |

`data/reports/<to>_vs_<from>.md` (+ CSVs) — signal changes, newly / no-longer cross-listed models,
brand-mix changes, added / removed / repriced Owndays listings on Lenskart and Owndays SG.

`data/` is git-ignored by default (see `.gitignore`).

### Signals

| Signal | Why it matters |
|---|---|
| Owndays listings / models on Lenskart India, share of frame listings | pace of the Owndays roll-out in India |
| split: OD line / EU international line / JP core | **what kind** of Owndays product Lenskart sells |
| Lenskart's Owndays models found in the JP core catalog | deeper catalog integration if this moves off zero |
| % of Owndays SG models cross-listed on Lenskart; exact colourway matches | breadth of catalog sharing |
| median Lenskart/SG regular-price ratio on shared models | price positioning of Owndays in India |
| listings ≥50% below regular price | promo / clearance intensity |
| Lenskart frame listings by brand | own-brand mix vs third-party and Owndays |

## First snapshot — what the data shows (2026Q4; Lenskart from its sitemap, Owndays SG with product pages)

* Lenskart India lists **4,688 products / 4,382 frames**; **248 Owndays-branded frame listings
  (174 models, 5.7% of frames)**. Own brands dominate (Vincent Chase 1,108, John Jacobs ~1,000,
  Lenskart Air 568, …).
* Lenskart's Owndays assortment is **133 "OD line" models** (codes like `OD E50067`, e.g. Memory
  Metal / OD Titanium, that do not exist on Owndays' own sites) plus **41 "EU" international-line
  models**. **None** come from Owndays' Japanese core catalog — Japan carries no EU-line codes at all.
* **16 models** are on both Lenskart India and Owndays SG, but only **2 exact colourways** match —
  Lenskart picks different colours.
* Lenskart's Owndays range skews to **rimless / half-rim** frames: ~44% of its 248 Owndays listings
  vs ~11% of Owndays SG's 544 frame listings (rim type read from titles and specs).
* Owndays SG: **544 frame listings / 312 models**; median regular price ≈ **₹12,600** (S$ converted at
  the quarter's FX rate). **103 listings are marked down 50% or more**, so comparisons use the regular
  (pre-markdown) price, not the sale price.

These are listing counts from public catalogs, not sales; a listing's presence says nothing about
volume. INR price comparisons need a run from an Indian IP (see above).

## Scheduling

Quarterly via cron (2nd day after each quarter-end, 06:13 — run it from an Indian connection
for INR prices). Use a fixed day-of-month: cron ORs day-of-month with day-of-week, so
"first Monday" can't be written as `1-7 … 1`.

```cron
13 6 2 1,4,7,10 *  cd /path/to/Investing && python -m lenskart_owndays.run snapshot --quarter "$(date -d '5 days ago' +\%Y)Q$(( ($(date -d '5 days ago' +\%-m) - 1) / 3 + 1 ))" && python -m lenskart_owndays.run diff
```

The `--quarter` expression labels the snapshot with the quarter that just ended (it dates back
5 days, so a run on 2 January 2027 is labelled `2026Q4`; GNU `date`). Without it, the label is the quarter the run
happens in.

## Tests

```bash
python -m pytest lenskart_owndays/tests -q
```

Synthetic fixtures mirror the real page/sitemap structures; cases cover the real-world code
quirks above, robots wildcard semantics, fail-closed fetching, the LLM step against a stub client
(batching, caching, `max_tokens` splitting, refusals, out-of-vocabulary labels, missing
credentials), and the diff command end to end.

## Limitations

* Lenskart prices require an Indian IP; Lenskart may block scripted requests from some networks.
* Listing counts ≠ sales or inventory depth. Sitemaps can lag the live site by a day.
* "OD line" is a label for Lenskart's `OD E…` codes (not found on Owndays' sites); how these are
  designed/sourced is not visible from catalog data.
* Code-based matching only sees what codes reveal; a re-coded identical frame would look new.
  Ambiguous cases are surfaced for review rather than guessed.
* The site structures were verified in Dec-2026; if either site changes its page layout,
  `catalog.parse_platform_pdp` has a JSON-LD fallback but may need updating.
