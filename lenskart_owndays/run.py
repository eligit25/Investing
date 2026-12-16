"""
Quarterly Lenskart India vs Owndays catalog snapshot + diff.

  # take this quarter's snapshot (≈25 min: ~850 product pages at 2 s/request)
  python -m lenskart_owndays.run snapshot

  # compare the two most recent snapshots (or name them)
  python -m lenskart_owndays.run diff
  python -m lenskart_owndays.run diff --from 2026Q3 --to 2026Q4

Useful snapshot flags
  --lenskart-sitemap-file PATH   use a products.xml you saved from a browser
                                 (if lenskart.com refuses scripted requests)
  --lenskart-scope owndays|all|none   which Lenskart PDPs to price (default owndays)
  --max-pdp N                    cap product pages per site (quick test runs)
  --no-llm                       skip the Claude normalisation/adjudication step
  --jp-prices                    also price Owndays JP (~3.7 MB per page; slow)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
import time
from pathlib import Path

import pandas as pd

from . import catalog as C
from . import matching as M

log = logging.getLogger("lenskart_owndays")

DEFAULT_DATA = Path(__file__).resolve().parent / "data"


# ─────────────────────────────────────────────────────────────────────────────
def current_quarter(today: dt.date | None = None) -> str:
    d = today or dt.date.today()
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def quarter_end(q: str) -> dt.date:
    y, n = int(q[:4]), int(q[-1])
    month = n * 3
    nxt = dt.date(y + (month == 12), (month % 12) + 1, 1)
    return nxt - dt.timedelta(days=1)


def _read_jsonl(path: Path) -> dict[str, dict]:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                d = json.loads(line)
                out[d["url"]] = d.get("record")
    return out


def fetch_pdps(session: C.PoliteSession, urls: list[str], store: Path, site: str,
               max_n: int | None, warnings: list[str], check_geo: bool = False) -> dict[str, dict]:
    """Fetch and parse product pages, appending to a JSONL file so runs can resume."""
    done = _read_jsonl(store)
    todo = [u for u in urls if u not in done]
    if max_n is not None:
        todo = todo[: max(0, max_n - len(done))]
    log.info("%s PDPs: %d already stored, %d to fetch", site, len(done), len(todo))
    t0 = time.time()
    with store.open("a") as fh:
        for i, url in enumerate(todo, 1):
            try:
                html, final_url, status = session.get(url, use_cache=False)
            except C.AccessBlocked as e:
                warnings.append(f"{site}: stopped product-page fetching - {e}")
                log.warning("%s", warnings[-1])
                break
            except C.RobotsDisallowed:
                warnings.append(f"{site}: robots.txt disallows {url}; skipped")
                continue
            except Exception as e:  # network trouble on one page shouldn't kill the run
                warnings.append(f"{site}: failed {url}: {e}")
                continue
            if check_geo and C.is_geo_redirected(url, final_url):
                warnings.append(
                    f"{site}: lenskart.com redirected to {final_url} - the India storefront is chosen by IP. "
                    "Re-run from an Indian IP to get INR prices; sitemap-level data is unaffected."
                )
                log.warning("%s", warnings[-1])
                break
            rec = C.parse_platform_pdp(html) if status == 200 else None
            done[url] = rec
            fh.write(json.dumps({"url": url, "status": status, "record": rec}, ensure_ascii=False) + "\n")
            fh.flush()
            if i % 25 == 0:
                rate = (time.time() - t0) / i
                log.info("  %s %d/%d (≈%.0f min left)", site, i, len(todo), rate * (len(todo) - i) / 60)
    return {u: r for u, r in done.items() if r}


def fetch_jp_prices(session, jp_rows, store: Path, max_n, warnings) -> dict[str, list]:
    done = {}
    if store.exists():
        for line in store.read_text().splitlines():
            d = json.loads(line)
            done[d["url"]] = d["variants"]
    todo = [r["url"] for r in jp_rows if M.parse_code(r["jp_code"]) and r["url"] not in done]
    if max_n is not None:
        todo = todo[: max(0, max_n - len(done))]
    with store.open("a") as fh:
        for url in todo:
            try:
                html, _, status = session.get(url, use_cache=False)
            except Exception as e:
                warnings.append(f"owndays_jp: {url}: {e}")
                continue
            variants = C.parse_jp_pdp(html) if status == 200 else []
            done[url] = variants
            fh.write(json.dumps({"url": url, "variants": variants}, ensure_ascii=False) + "\n")
    return done


def get_sitemap(session, url: str, local_file: str | None, label: str, warnings: list[str]) -> str | None:
    if local_file:
        log.info("%s: reading sitemap from %s", label, local_file)
        return Path(local_file).read_text()
    try:
        text, _, status = session.get(url, use_cache=False)
    except C.AccessBlocked as e:
        warnings.append(f"{label}: {e}")
        return None
    if status != 200:
        warnings.append(f"{label}: sitemap HTTP {status}")
        return None
    return text


# ─────────────────────────────────────────────────────────────────────────────
def cmd_snapshot(a) -> int:
    quarter = a.quarter or current_quarter()
    data = Path(a.data_dir)
    out = data / "snapshots" / quarter
    out.mkdir(parents=True, exist_ok=True)
    session = C.PoliteSession(cache_dir=data / "cache" / "http", min_delay=a.delay)
    warnings: list[str] = []
    started = dt.datetime.now(dt.timezone.utc)

    # 1. sitemaps -------------------------------------------------------------
    lk_xml = get_sitemap(session, C.LENSKART_PRODUCTS_SITEMAP, a.lenskart_sitemap_file, "lenskart_in", warnings)
    if lk_xml is None:
        print("\nCould not read Lenskart's product sitemap:\n  " + "\n  ".join(warnings) +
              "\n\nlenskart.com is refusing this client. Not working around it. Instead:\n"
              "  1. open https://www.lenskart.com/products.xml in a normal browser,\n"
              "  2. save it (Ctrl/Cmd+S) e.g. as products.xml,\n"
              "  3. re-run with --lenskart-sitemap-file products.xml\n", file=sys.stderr)
        return 2
    sg_xml = get_sitemap(session, C.OWNDAYS_SG_PRODUCTS_SITEMAP, a.owndays_sitemap_file, "owndays_sg", warnings)
    if sg_xml is None:
        print("Could not read the Owndays SG sitemap:\n  " + "\n  ".join(warnings), file=sys.stderr)
        return 2
    jp_xml = None if a.no_jp else get_sitemap(session, C.OWNDAYS_JP_SITEMAP, None, "owndays_jp", warnings)

    lk_entries = C.entry_dicts(C.parse_product_sitemap(lk_xml))
    sg_entries = C.entry_dicts(C.parse_product_sitemap(sg_xml))
    jp_rows = C.jp_product_codes(jp_xml) if jp_xml else []
    log.info("sitemaps: lenskart %d, owndays SG %d, owndays JP %d", len(lk_entries), len(sg_entries), len(jp_rows))

    # 2. product pages ----------------------------------------------------------
    pre_lk = M.build_listing_table("lenskart_in", lk_entries)
    if a.lenskart_scope == "all":
        lk_urls = pre_lk["url"].tolist()
    elif a.lenskart_scope == "owndays":
        lk_urls = pre_lk.loc[pre_lk["is_owndays"], "url"].tolist()
    else:
        lk_urls = []
    pre_sg = M.build_listing_table("owndays_sg", sg_entries)
    sg_urls = pre_sg.loc[pre_sg["product_type"].isin(M.FRAME_TYPES), "url"].tolist()

    lk_pdp = fetch_pdps(session, lk_urls, out / "pdp_lenskart_in.jsonl", "lenskart_in", a.max_pdp, warnings, check_geo=True) \
        if lk_urls else {}
    sg_pdp = fetch_pdps(session, sg_urls, out / "pdp_owndays_sg.jsonl", "owndays_sg", a.max_pdp, warnings) \
        if not a.no_pdp else {}
    if a.no_pdp:
        lk_pdp = {}
    jp_prices = fetch_jp_prices(session, jp_rows, out / "pdp_owndays_jp.jsonl", a.max_pdp, warnings) if a.jp_prices else {}

    # 3. FX ---------------------------------------------------------------------------
    ccys = {r.get("currency") for r in list(lk_pdp.values()) + list(sg_pdp.values())} | \
           {v.get("currency") for vs in jp_prices.values() for v in vs}
    q_end = quarter_end(quarter)
    fx_date = q_end.isoformat() if q_end < dt.date.today() else None
    try:
        fx = C.fetch_fx_to_inr(session, ccys | {"SGD", "JPY"}, fx_date)
    except Exception as e:
        warnings.append(f"FX fetch failed ({e}); INR conversions left blank")
        fx = {"INR": 1.0}
    if any(r.get("currency") not in (None, "INR") for r in lk_pdp.values()):
        warnings.append("some Lenskart prices are not in INR - the page came from a non-India storefront")

    # 4. tables + matching --------------------------------------------------------------
    lk = M.build_listing_table("lenskart_in", lk_entries, lk_pdp, fx)
    sg = M.build_listing_table("owndays_sg", sg_entries, sg_pdp, fx)
    jp = M.build_jp_table(jp_rows, jp_prices, fx)
    matches = M.match_lenskart_to_owndays(lk, sg, jp)
    models = M.model_table(lk, sg, jp)
    pairs = M.fuzzy_candidates(lk, sg, jp)

    # 5. optional Claude step -------------------------------------------------------------
    llm_status = "skipped (--no-llm)"
    if not a.no_llm:
        from . import llm as L
        try:
            rows = pd.concat([lk[lk["is_owndays"] & lk["product_type"].isin(M.FRAME_TYPES)],
                              sg[sg["product_type"].isin(M.FRAME_TYPES)]]).to_dict("records")
            norm = L.normalise_listings(rows, cache_path=data / "cache" / "llm_normalise.json")
            verdicts = L.adjudicate_pairs(pairs.to_dict("records"), cache_path=data / "cache" / "llm_pairs.json")
            for df in (lk, sg):
                for col in ("collection", "product_type", "frame_shape", "rim_type", "material_family",
                            "colour_family", "gender", "confidence"):
                    df[f"n_{col}"] = df["url"].map(lambda u, c=col: (norm.get(u) or {}).get(c))
            if not pairs.empty:
                for col in ("verdict", "confidence", "rationale"):
                    pairs[f"llm_{col}"] = pairs["pair_id"].map(lambda p, c=col: (verdicts.get(p) or {}).get(c))
            for df in (lk, sg):
                M.finalise_norm_columns(df)
            llm_status = f"ok: {len(norm)} listings normalised, {len(verdicts)} pairs reviewed"
        except L.LLMUnavailable as e:
            llm_status = f"skipped: {e}"
            warnings.append(f"LLM step skipped - {e}")
    log.info("LLM: %s", llm_status)

    # 6. write ------------------------------------------------------------------------------
    signals = M.compute_signals(lk, sg, jp)
    lk.to_csv(out / "lenskart_in.csv", index=False)
    sg.to_csv(out / "owndays_sg.csv", index=False)
    jp.to_csv(out / "owndays_jp.csv", index=False)
    matches.to_csv(out / "lenskart_owndays_matches.csv", index=False)
    models.to_csv(out / "owndays_models.csv", index=False)
    pairs.to_csv(out / "ambiguous_pairs.csv", index=False)
    (out / "signals.json").write_text(json.dumps(signals, indent=2))
    meta = {
        "quarter": quarter,
        "started_utc": started.isoformat(timespec="seconds"),
        "finished_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "fx_to_inr": fx,
        "fx_date": fx_date or "latest",
        "counts": {"lenskart_sitemap": len(lk_entries), "owndays_sg_sitemap": len(sg_entries),
                   "owndays_jp_sitemap": len(jp_rows), "lenskart_pdps_parsed": len(lk_pdp),
                   "owndays_sg_pdps_parsed": len(sg_pdp), "owndays_jp_pdps_parsed": len(jp_prices)},
        "lenskart_scope": a.lenskart_scope,
        "lenskart_sitemap_source": a.lenskart_sitemap_file or C.LENSKART_PRODUCTS_SITEMAP,
        "llm": llm_status,
        "http": session.stats,
        "warnings": warnings,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2))
    (out / "summary.md").write_text(snapshot_markdown(quarter, signals, meta, matches, models, pairs))
    print(f"\nSnapshot written to {out}")
    print(json.dumps({k: v for k, v in signals.items() if not isinstance(v, dict)}, indent=2))
    if warnings:
        print("\nWarnings:\n  - " + "\n  - ".join(warnings))
    return 0


# ─────────────────────────────────────────────────────────────────────────────
def _md_table(df: pd.DataFrame, max_rows: int = 40) -> str:
    if df is None or df.empty:
        return "_none_\n"
    df = df.head(max_rows).copy()
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, float):
                if v != v:
                    v = ""
                elif v.is_integer() and c not in ("value", "previous", "current", "change") or abs(v) >= 100:
                    v = f"{v:,.0f}"
                elif v.is_integer():
                    v = f"{int(v):,}"
                else:
                    v = f"{v:,.2f}"
            cells.append(str(v).replace("|", "/"))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


SIGNAL_LABELS = {
    "lenskart_total_listings": "Lenskart India - total product URLs",
    "lenskart_frame_listings": "Lenskart India - frame listings (eye + sun)",
    "owndays_listings_on_lenskart": "Owndays-branded frame listings on Lenskart India",
    "owndays_models_on_lenskart": "… distinct Owndays models",
    "owndays_share_of_lenskart_frames_pct": "… share of Lenskart frame listings (%)",
    "lenskart_owndays_od_line_models": "… of which 'OD' line models (no Owndays-site code)",
    "lenskart_owndays_eu_line_models": "… of which EU (international) line models",
    "owndays_sg_frame_listings": "Owndays SG - frame listings",
    "models_shared_lk_jp": "Models on both Lenskart India and Owndays JP",
    "models_shared_lk_any_owndays": "Models on Lenskart India and any Owndays site",
    "listings_with_code_conflicts": "Lenskart listings with title/URL code conflicts",
    "lk_owndays_priced_listings": "Owndays listings on Lenskart with a scraped price",
    "n_shared_models_priced_both_sides": "Shared models priced on both sides",
    "owndays_sg_models": "Owndays SG - frame models",
    "owndays_jp_models": "Owndays JP - models (home catalog)",
    "models_shared_lk_sg": "Models on both Lenskart India and Owndays SG",
    "lk_owndays_models_from_jp_core_catalog": "Lenskart's Owndays models that are in the JP core catalog",
    "pct_lk_owndays_models_found_on_owndays_sites": "% of Lenskart's Owndays models found on an Owndays site",
    "pct_sg_models_cross_listed_on_lk": "% of Owndays SG models cross-listed on Lenskart",
    "variant_matches_lk_sg": "Exact colourway matches LK↔SG",
    "lk_owndays_median_price_inr": "Median Owndays regular price on Lenskart (INR)",
    "sg_frames_median_price_inr": "Median Owndays SG regular frame price (INR equiv.)",
    "median_lk_vs_sg_price_ratio_shared_models": "Median LK/SG regular-price ratio, shared models",
    "lk_owndays_deep_discount_listings": "Owndays listings on Lenskart ≥50% below regular price",
    "sg_frames_deep_discount_listings": "Owndays SG frames ≥50% below regular price",
}


def snapshot_markdown(quarter, signals, meta, matches, models, pairs) -> str:
    sig = pd.DataFrame([{"metric": SIGNAL_LABELS.get(k, k), "value": v}
                        for k, v in signals.items() if not isinstance(v, dict)])
    mix = pd.DataFrame(sorted(signals["lenskart_frame_brand_mix"].items(), key=lambda kv: -kv[1]),
                       columns=["brand", "frame_listings"])
    shared = models[models.get("on_lenskart_in", False) & models.get("on_owndays_sg", False)] if not models.empty else models
    shared_cols = [c for c in ["base", "family", "lenskart_in__colours", "owndays_sg__colours",
                               "lenskart_in__price_inr", "owndays_sg__price_inr", "lk_vs_sg_price_ratio"] if c in shared]
    s = [f"# Lenskart India vs Owndays - catalog snapshot {quarter}\n",
         f"Run {meta['started_utc']} → {meta['finished_utc']} UTC. FX ({meta['fx_date']}): "
         + ", ".join(f"1 {k} = {v:.4g} INR" for k, v in meta["fx_to_inr"].items() if k != "INR") + "\n",
         f"LLM step: {meta['llm']}\n",
         "## Signals\n", _md_table(sig, 60),
         "\n## Lenskart India frame listings by brand\n", _md_table(mix, 40),
         "\n## Owndays models on both Lenskart India and Owndays SG\n", _md_table(shared[shared_cols] if len(shared) else shared, 80),
         "\n## Ambiguous cases for review\n",
         _md_table(pairs.drop(columns=[c for c in ("lk_url", "ref_url") if c in pairs]) if not pairs.empty else pairs)]
    if meta["warnings"]:
        s += ["\n## Warnings\n", "\n".join(f"- {w}" for w in meta["warnings"]) + "\n"]
    return "\n".join(s)


# ─────────────────────────────────────────────────────────────────────────────
def cmd_diff(a) -> int:
    root = Path(a.data_dir) / "snapshots"
    qs = list(M.iter_quarters(root))
    q_to = a.to or (qs[-1] if qs else None)
    q_from = a.from_ or (qs[-2] if len(qs) >= 2 else None)
    if not q_from or not q_to:
        print(f"Need two snapshots under {root}; found {qs}", file=sys.stderr)
        return 2
    prev, cur = M.load_snapshot(root / q_from), M.load_snapshot(root / q_to)
    sp = json.loads((root / q_from / "signals.json").read_text())
    sc = json.loads((root / q_to / "signals.json").read_text())
    sig = M.diff_signals(sp, sc)
    sig["metric"] = sig["metric"].map(lambda k: SIGNAL_LABELS.get(k, k))

    lk_od = M.diff_listings(M.owndays_only(prev["lenskart_in"]), M.owndays_only(cur["lenskart_in"]))
    lk_all = M.diff_listings(prev["lenskart_in"], cur["lenskart_in"])
    sg = M.diff_listings(prev["owndays_sg"], cur["owndays_sg"])

    mp = pd.read_csv(root / q_from / "owndays_models.csv") if (root / q_from / "owndays_models.csv").exists() else pd.DataFrame()
    mc = pd.read_csv(root / q_to / "owndays_models.csv") if (root / q_to / "owndays_models.csv").exists() else pd.DataFrame()

    def shared(df):
        return set(df.loc[df["on_lenskart_in"] & df["on_owndays_sg"], "base"]) if not df.empty else set()

    new_x, dropped_x = sorted(shared(mc) - shared(mp)), sorted(shared(mp) - shared(mc))
    brand_prev = pd.Series(sp.get("lenskart_frame_brand_mix", {}), name=q_from)
    brand_cur = pd.Series(sc.get("lenskart_frame_brand_mix", {}), name=q_to)
    brand = pd.concat([brand_prev, brand_cur], axis=1).fillna(0).astype(int)
    brand["change"] = brand[q_to] - brand[q_from]
    brand = brand.sort_values(q_to, ascending=False).reset_index(names="brand")

    rep_dir = Path(a.data_dir) / "reports"
    rep_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{q_to}_vs_{q_from}"
    for name, d in (("lenskart_owndays", lk_od), ("lenskart_all", lk_all), ("owndays_sg", sg)):
        for kind, df in d.items():
            df.to_csv(rep_dir / f"{stem}__{name}__{kind}.csv", index=False)

    md = [f"# Catalog diff {q_from} → {q_to}\n",
          "## Signals\n", _md_table(sig, 60),
          f"\n## Cross-listing changes (models on both Lenskart India and Owndays SG)\n",
          f"- **Newly cross-listed ({len(new_x)}):** {', '.join(new_x) or 'none'}",
          f"- **No longer cross-listed ({len(dropped_x)}):** {', '.join(dropped_x) or 'none'}\n",
          "## Lenskart India frame listings by brand\n", _md_table(brand, 40),
          f"\n## Owndays listings on Lenskart India\n",
          f"Added {len(lk_od['added'])}, removed {len(lk_od['removed'])}, price changed {len(lk_od['price_changed'])}.\n",
          "### Added\n", _md_table(lk_od["added"], 50),
          "### Removed\n", _md_table(lk_od["removed"], 50),
          "### Price changes\n", _md_table(lk_od["price_changed"], 50),
          f"\n## Owndays SG\nAdded {len(sg['added'])}, removed {len(sg['removed'])}, price changed {len(sg['price_changed'])}.\n",
          "### Price changes\n", _md_table(sg["price_changed"], 30),
          f"\n## Lenskart India - whole catalog\nAdded {len(lk_all['added'])}, removed {len(lk_all['removed'])}, "
          f"price changed {len(lk_all['price_changed'])} (prices only where product pages were fetched).\n",
          f"\nDetail CSVs: `{rep_dir}/{stem}__*.csv`\n"]
    path = rep_dir / f"{stem}.md"
    path.write_text("\n".join(md))
    print(f"Diff report: {path}")
    print(sig.to_string(index=False))
    return 0


# ─────────────────────────────────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m lenskart_owndays.run", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", default=str(DEFAULT_DATA))
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot", help="take a quarterly snapshot")
    s.add_argument("--quarter", help="label, e.g. 2026Q4 (default: current quarter)")
    s.add_argument("--lenskart-scope", choices=["owndays", "all", "none"], default="owndays")
    s.add_argument("--lenskart-sitemap-file")
    s.add_argument("--owndays-sitemap-file")
    s.add_argument("--max-pdp", type=int, help="cap product pages fetched per site")
    s.add_argument("--no-pdp", action="store_true", help="sitemaps only, no product pages")
    s.add_argument("--no-jp", action="store_true", help="skip the Owndays JP sitemap")
    s.add_argument("--jp-prices", action="store_true", help="also fetch Owndays JP product pages")
    s.add_argument("--no-llm", action="store_true")
    s.add_argument("--delay", type=float, default=2.0, help="seconds between requests to one host (min 1)")

    d = sub.add_parser("diff", help="compare two snapshots")
    d.add_argument("--from", dest="from_")
    d.add_argument("--to")

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if a.cmd == "snapshot":
        a.delay = max(1.0, a.delay)
        return cmd_snapshot(a)
    return cmd_diff(a)


if __name__ == "__main__":
    sys.exit(main())
