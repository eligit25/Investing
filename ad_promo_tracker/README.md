# Ad promo intensity tracker - Lenskart vs Owndays

Every month: collect every ad creative Lenskart and Owndays ran, have Claude label each one by
promotional intensity, and track whether **discount-led ads are rising as a share of all live
creatives**. A jump suggests same-store sales growth (SSSG) is being bought with promotions rather
than coming from organic demand - and that customer-acquisition cost is rising.

```
Google Ads Transparency Center ──(headless browser, monthly date filter)──┐
Meta Ad Library ──(screenshots you take in your browser)──────────────────┤
                                                                          ▼
                    Claude vision: discount_led / full_price_brand / store_launch / service_or_other
                    + mechanics (BOGO, membership, % off, price cut, free item, coupon, urgency, low price point)
                                                                          ▼
               monthly shares → spike flag → Indian-FY quarters → (optional) vs reported SSSG
```

## Where the ads come from - and why it works this way

| Source | India / Japan commercial ads? | How this tool uses it |
|---|---|---|
| **Google Ads Transparency Center** website | **Yes** - all regions, ~1 year of history | Automated: public pages in a headless browser, one month at a time |
| Google's BigQuery dataset of the same data | No - only ads served in the EEA and Turkey | Not used |
| **Meta Ad Library** website | **Yes** | **Manual**: you take screenshots; the tool reads them |
| Meta Ad Library API | No - commercial ads only if delivered in the EU (political ads worldwide) | Not used |

- **Google:** the Transparency Center publishes no robots.txt (the path returns 404), so it does
  not disallow automated access. The tool loads the same public pages a visitor sees - no private
  endpoints called directly, no forged headers - waits 2.5 s between scrolls, and **stops at the
  first captcha / "unusual traffic" page** instead of trying to get around it. Review Google's
  Terms of Service yourself before scheduling it.
- **Meta:** facebook.com's robots.txt states that automated collection is prohibited without
  Meta's written permission. So this tool never loads facebook.com. You browse the Ad Library as
  normal and save screenshots; the tool only reads image files on your disk.

Third-party ad-intelligence vendors sell Meta/Google ad data for India. If you buy one, its export
can be fed in the same way as the Meta screenshots (ask and I'll add an importer for its format).

## Install

```bash
pip install -r ad_promo_tracker/requirements.txt
```
```bash
playwright install chromium
```

Claude labelling needs Anthropic credentials:

```bash
ant auth login   # or set ANTHROPIC_API_KEY
```

If Claude Code warns that its own `/login` is expiring or has ended, run `/login` first;
otherwise Claude Code can switch to this sign-in without asking, which bills the conversation to
that Console organization.

## Run it

First time - backfill the ~12 months Google still shows (slow: Lenskart India is 300-2,000
creatives a month at ~1 s each; re-runs reuse every creative already seen):

```bash
python -m ad_promo_tracker.run backfill --from 2025-12 --to 2026-11
```
```bash
python -m ad_promo_tracker.run classify --from 2025-12 --to 2026-11
```
```bash
python -m ad_promo_tracker.run report
```

Every month after that (captures last month, labels it, writes the report):

```bash
python -m ad_promo_tracker.run monthly
```

Open `ad_promo_tracker/data/dashboard.html` in any browser for the dashboard (`report` and
`monthly` rewrite it; `python -m ad_promo_tracker.run dashboard` rebuilds it alone), or
`ad_promo_intensity.ipynb` (repo root) for the notebook version and the Excel export.

### The dashboard

One self-contained HTML file (no server, no internet needed; ad images load from `data/creatives/`,
so keep it inside the `data` folder). It has:

- **Headline tiles** for the selected market: discount-led share of campaign creatives and its gap
  to the trailing 3-month mean, creatives live, new creatives this month, and the spike flag.
- **Discount-led share over time** with the trailing mean as a dashed line; hover (or focus the
  chart and use the arrow keys) for each month's numbers. Hollow dots are months with fewer than
  30 readable creatives or a partial month.
- **Every market side by side** on the same 0-100% scale.
- **Creatives live per month**, split into carried-over and new.
- **What the ads are selling** (label mix), **promotion mechanics** (BOGO, membership, % off...),
  **Indian fiscal quarters** with your SSSG underneath when `data/sssg.csv` exists.
- **A gallery** of the latest month's discount-led creatives to spot-check Claude's labels, and a
  **monthly table**. Every chart has a *Table* button; light/dark follows your system or the toggle.

Before `classify` runs, the share charts say "not labelled yet" and only the volume charts fill in.

### How far back it goes

Google's Ads Transparency Center only serves a rolling ~12 months: asking for anything older
returns no ads, even though its date picker goes back to 2018 (checked December 2026: Lenskart
India had ads from 11 Dec 2025 onwards and none before). Google's BigQuery copy of the data only
covers ads shown in the EEA and Turkey, and web archives hold no copies of these pages, so older
months of Indian or Asian ads cannot be recovered from anywhere free.

The tracker gets round this by keeping every month it captures. Each monthly run adds one month,
and the dashboard shows the whole saved history ("All months"), so after two years of runs it
shows two years. Two consequences:

- **Don't delete `ad_promo_tracker/data/`, and back it up** - it is git-ignored and is the only
  copy of months Google has dropped.
- **The oldest month of a backfill is partial**: Google's window cuts into it. It is flagged
  *partial month*, drawn hollow, and the next month's new-vs-carried-over split is left blank.

Outputs in `ad_promo_tracker/data/` (git-ignored):

| Path | What |
|---|---|
| `months/<YYYY-MM>/<target>/creatives.jsonl` | every creative shown that month (ids, format, ad text, image path) |
| `months/<YYYY-MM>/<target>/classified.jsonl` | the same plus Claude's labels |
| `creatives/google/<CR id>.png` | one screenshot per creative, reused across months |
| `history/monthly_metrics.csv`, `quarterly_fy.csv` | all metrics, monthly and per Indian-FY quarter |
| `reports/<YYYY-MM>.md` | the month's table, spike flags, example headlines |
| `dashboard.html` | the dashboard (open in a browser) |

### Meta screenshots (optional, monthly)

1. In your browser open the [Meta Ad Library](https://www.facebook.com/ads/library/), set
   *Country = India*, *Ad category = All ads*, search **Lenskart** and pick the Lenskart page from
   the advertiser suggestions. Filter *Active status = Active ads*.
2. Scroll until at least ~100 ads are loaded (use the same number every month - the Library's own
   ordering is the sample, so keep the protocol identical).
3. Take a full-page screenshot - Chrome: DevTools → `Ctrl/Cmd+Shift+P` → "Capture full size
   screenshot"; Firefox: right-click → *Take Screenshot* → *Save full page*. Several smaller
   screenshots are fine too.
4. Save them in `ad_promo_tracker/data/inbox/<YYYY-MM>/lenskart_in_meta/` (Owndays Japan:
   `owndays_jp_meta/`), then run

```bash
python -m ad_promo_tracker.run meta-ingest --month 2026-11
```

Tall screenshots are cut into overlapping tiles; Claude lists each ad card (Library ID, start
date, text) and labels it; cards are de-duplicated by Library ID. Meta rows are marked *sample* in
the report because they are not the full population.

### Quarterly SSSG overlay

Create `ad_promo_tracker/data/sssg.csv` with reported SSSG from Lenskart's results:

```csv
brand,fy_quarter,sssg_pct
lenskart,FY26 Q4,
lenskart,FY27 Q1,
```

The notebook plots it under the quarterly discount share (separate panels, same quarters).

### Scheduling

Cron, 2nd of each month at 07:17 (runs last month):

```cron
17 7 2 * *  cd /path/to/Investing && python -m ad_promo_tracker.run monthly >> ad_promo_tracker/data/cron.log 2>&1
```

On Windows use Task Scheduler with the same command. Run it monthly without gaps: Google keeps
only about a year of history, so a missed month can be backfilled for a while, but not forever,
and anything older than that exists only in your saved `data/` folder.

## How to read the numbers

- **Headline = discount-led share of *campaign* creatives** (display, video, app install, social).
  Google Shopping listings are excluded: their "-40%" badges are generated automatically from the
  MRP vs selling price in Lenskart's product feed, are always on, and would drown out deliberate
  promotional pushes. Search text ads and map/location cards are excluded as mostly evergreen.
  The all-creative share is reported alongside.
- **Spike flag:** headline share ≥ 10 pp above its trailing 3-month mean, in a month with ≥ 30
  readable campaign creatives (constants in `metrics.py`).
- **New creatives** (not seen the previous month) are the leading edge - a promo push shows up
  there first.
- **Membership offers** (Lenskart Gold / Gold Max / Hustlr Club - "₹2,600 frame free with Hustlr
  Club at ₹499") count as discount-led and are also tracked as their own mechanic.
- A plain price point ("frames from ₹999") is *not* a discount: it is labelled `low_price_point`
  and stays full-price.

## Limits - read before drawing conclusions

- **Creatives, not spend.** Neither platform publishes impressions or spend for commercial ads
  outside the EU. Fifty brand videos and one heavily-funded BOGO ad count 50:1.
- **Google's month filter** is in Pacific time and "shown in the month" is Google's definition.
  The oldest month of a backfill (~12 months back) can be incomplete.
- **Video ads** are labelled from a thumbnail, the ad text around it and the YouTube title, so
  their confidence is lower. Reports count low-confidence labels.
- **The site's "~" counts are estimates.** Exact counts (under ~100) always match the capture;
  rounded ones ("~200", "~2K") are often well above the list the site actually returns (e.g. Owndays
  Japan July 2026: "~200 ads", list ends at 112 however long you scroll). The capture takes the
  whole list; `capture.json` records the result pages fetched and whether the list ended.
- **Classification is a model's judgement.** It is cached per creative, so it is consistent month
  to month; spot-check the gallery in the notebook each month.
- Changing the prompt (`PROMPT_VERSION` in `classify.py`) relabels everything at the next run;
  keep it fixed for a comparable history.

## Tests

```bash
python -m pytest ad_promo_tracker/tests -q
```

The tests use a stand-in for Claude and synthetic images; they need no network or credentials.
