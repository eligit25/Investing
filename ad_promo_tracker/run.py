"""Command line: monthly ad-creative capture -> Claude labels -> promo-intensity report.

    python -m ad_promo_tracker.run monthly                 # last month: capture + classify + report
    python -m ad_promo_tracker.run backfill --from 2025-12 --to 2026-11
    python -m ad_promo_tracker.run meta-ingest --month 2026-11
    python -m ad_promo_tracker.run report
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

from .config import DEFAULT_TARGETS, TARGETS_BY_NAME, Target, iter_months, previous_month

DEFAULT_DATA = Path(__file__).resolve().parent / "data"
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}


def _targets(names: list[str] | None, platform: str | None = None) -> list[Target]:
    ts = [TARGETS_BY_NAME[n] for n in names] if names else DEFAULT_TARGETS
    return [t for t in ts if platform is None or t.platform == platform]


def _months(args) -> list[str]:
    if getattr(args, "start", None) or getattr(args, "end", None):
        end = args.end or previous_month()
        return iter_months(args.start or end, end)
    return [args.month or previous_month()]


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ------------------------------------------------------------------ steps
def cmd_capture(args) -> int:
    from .google_atc import AccessBlocked, capture
    for month in _months(args):
        for t in _targets(args.targets, "google"):
            done = args.data_dir / "months" / month / t.name / "capture.json"
            if args.skip_existing and done.exists() and not json.loads(done.read_text()).get("truncated_by_max"):
                print(f"  {t.name} {month}: already captured, skipping")
                continue
            try:
                capture(t, month, args.data_dir, max_creatives=args.max_creatives, scroll_delay=args.delay)
            except AccessBlocked as e:
                print(f"\nSTOPPED: Google served a block page ({e}).\nWait a few hours and re-run with "
                      "--skip-existing; the tool does not try to get around blocks.", file=sys.stderr)
                return 3
    return 0


def cmd_classify(args) -> int:
    from .classify import LLMUnavailable, classify_creatives
    from .google_atc import youtube_titles
    for month in _months(args):
        for t in _targets(args.targets, "google"):
            d = args.data_dir / "months" / month / t.name
            recs = _read_jsonl(d / "creatives.jsonl")
            if not recs:
                continue
            vids = [v for r in recs for v in (r.get("youtube_ids") or [])]
            titles = youtube_titles(vids, args.data_dir / "cache" / "youtube_titles.json") if vids else {}
            try:
                labels = classify_creatives(recs, args.data_dir, yt_titles=titles, effort=args.effort)
            except LLMUnavailable as e:
                print(f"\nClaude step skipped: {e}\nCaptures are saved; re-run `classify` after signing in.",
                      file=sys.stderr)
                return 2
            for r in recs:
                r["youtube_titles"] = [titles.get(v) for v in r.get("youtube_ids") or [] if titles.get(v)]
                r.update(labels.get(r["creative_id"], {}))
            _write_jsonl(d / "classified.jsonl", recs)
            print(f"  {t.name} {month}: {sum('primary_class' in r for r in recs)}/{len(recs)} labelled")
    return 0


def cmd_meta_ingest(args) -> int:
    from .classify import LLMUnavailable, extract_meta_screens
    for month in _months(args):
        for t in _targets(args.targets, "meta"):
            inbox = args.data_dir / "inbox" / month / t.name
            shots = sorted(p for p in inbox.glob("*") if p.suffix.lower() in IMG_EXT) if inbox.exists() else []
            if not shots:
                print(f"  {t.name} {month}: no screenshots in {inbox}")
                continue
            try:
                cards, counts = extract_meta_screens(shots, args.data_dir, effort=args.effort)
            except LLMUnavailable as e:
                print(f"\nClaude step skipped: {e}", file=sys.stderr)
                return 2
            for c in cards:
                c.update({"platform": "meta", "target": t.name, "brand": t.brand, "region": t.region,
                          "month": month, "format": c.get("ad_type")})
            d = args.data_dir / "months" / month / t.name
            _write_jsonl(d / "classified.jsonl", cards)
            (d / "capture.json").write_text(json.dumps({
                "target": t.to_dict(), "month": month, "source": "meta_ad_library_screenshots",
                "screenshots": [p.name for p in shots], "results_count_text": counts[:3],
                "captured": len(cards), "is_sample": True}, indent=2))
            print(f"  {t.name} {month}: {len(cards)} ads read from {len(shots)} screenshot(s)")
    return 0


def cmd_report(args) -> int:
    from .metrics import build_history, quarterly
    hist = build_history(args.data_dir)
    if hist.empty:
        print("No data yet: run `capture` first.")
        return 1
    hdir = args.data_dir / "history"
    hdir.mkdir(parents=True, exist_ok=True)
    hist.to_csv(hdir / "monthly_metrics.csv", index=False)
    quarterly(hist, "fy_quarter").to_csv(hdir / "quarterly_fy.csv", index=False)
    month = args.month or hist["month"].max()
    md = render_report(hist, month, args.data_dir)
    rdir = args.data_dir / "reports"
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / f"{month}.md").write_text(md)
    print(md)
    from .dashboard import write_dashboard
    print(f"Dashboard: {write_dashboard(args.data_dir)}")
    return 0


def cmd_dashboard(args) -> int:
    from .dashboard import write_dashboard
    out = write_dashboard(args.data_dir)
    print(f"Dashboard: {out}  (open it in a browser)")
    return 0


def cmd_monthly(args) -> int:
    rc = cmd_capture(args)
    if rc:
        return rc
    rc = cmd_classify(args)
    cmd_meta_ingest(args)
    cmd_report(args)
    return rc


# ------------------------------------------------------------------ report
def _fmt(v, pct=True) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return "-"
    return f"{v:.0f}%" if pct else (f"{v:+.0f}" if isinstance(v, float) else str(v))


def _int(v) -> int:
    return 0 if v is None or (isinstance(v, float) and v != v) else int(v)


def render_report(hist: pd.DataFrame, month: str, data_dir: Path) -> str:
    cur = hist[hist["month"] == month]
    lines = [f"# Ad promo intensity - {month}", "",
             "Share of creatives *active in the month* (not spend). Headline = discount-led share of "
             "readable campaign creatives (display / video / app / social; Shopping listings, search "
             "text and map cards excluded - see README).", "",
             "| Target | Creatives (site says) | Campaign, readable | Discount-led, campaign | vs trailing 3m | "
             "Discount-led, all | BOGO | Membership | % off | Store launches | Flag |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for _, r in cur.sort_values("target").iterrows():
        site = r.get("reported_count")
        site = "-" if site is None or site != site else f"~{int(site):,}"
        chg = r.get("chg_vs_trailing_pp")
        chg = "-" if chg is None or chg != chg else f"{chg:+.0f} pp"
        flag = "SPIKE" if r.get("spike") else ("sample" if not r.get("complete", True) else "")
        if not _int(r.get("n_labelled")):
            flag = (flag + " unlabelled").strip()
        lines.append(f"| {r['target']} | {int(r['n_creatives']):,} ({site}) | {_int(r.get('n_campaign'))} | "
                     f"{_fmt(r.get('discount_share_campaign'))} | {chg} | {_fmt(r.get('discount_share_all'))} | "
                     f"{_fmt(r.get('mech_bogo'))} | {_fmt(r.get('mech_membership'))} | "
                     f"{_fmt(r.get('mech_percent_off'))} | {_int(r.get('n_store_launch'))} | {flag} |")
    lines += ["", "## Discount-led campaign creatives this month (sample)", ""]
    from .metrics import NON_CAMPAIGN_TYPES, load_month
    for t in sorted(cur["target"]):
        df = load_month(data_dir, month, t)
        if df.empty or "primary_class" not in df:
            continue
        d = df[(df["primary_class"] == "discount_led") & ~df["ad_type"].isin(NON_CAMPAIGN_TYPES)]
        if d.empty:
            continue
        lines.append(f"**{t}** ({len(d)})")
        for h in d["headline"].dropna().value_counts().head(8).index:
            lines.append(f"- {h}")
        names = sorted({n for n in df.get("membership_name", pd.Series(dtype=str)).dropna() if n})
        if names:
            lines.append(f"- memberships mentioned: {', '.join(names)}")
        lines.append("")
    lines += ["## Caveats", "",
              "- Counts are creatives, not impressions or spend (not published outside the EU).",
              "- Google's month filter is in Pacific time; ~1 year of history is visible, so the oldest "
              "month of a backfill can be incomplete.",
              "- Meta rows come from screenshots you took (a sample of the Ad Library), marked 'sample'.",
              "- Video ads are labelled from thumbnail + YouTube title + ad text; their confidence is lower."]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ad_promo_tracker.run")
    ap.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, months=True):
        p.add_argument("--targets", nargs="+", choices=sorted(TARGETS_BY_NAME))
        if months:
            p.add_argument("--month", help="YYYY-MM (default: last month)")
            p.add_argument("--from", dest="start", help="first month YYYY-MM for a range")
            p.add_argument("--to", dest="end", help="last month YYYY-MM for a range")
        p.add_argument("--effort", default="low", choices=["low", "medium", "high"])

    for name, fn in [("capture", cmd_capture), ("monthly", cmd_monthly), ("backfill", cmd_capture)]:
        p = sub.add_parser(name)
        common(p)
        p.add_argument("--max-creatives", type=int, help="stop after N creatives per target-month (testing)")
        p.add_argument("--delay", type=float, default=2.5, help="seconds between scrolls (min 1.5)")
        p.add_argument("--skip-existing", action="store_true", default=(name == "backfill"))
        p.set_defaults(fn=fn)
    for name, fn in [("classify", cmd_classify), ("meta-ingest", cmd_meta_ingest)]:
        p = sub.add_parser(name)
        common(p)
        p.set_defaults(fn=fn)
    p = sub.add_parser("dashboard", help="write data/dashboard.html from everything captured so far")
    p.set_defaults(fn=cmd_dashboard)
    p = sub.add_parser("report")
    p.add_argument("--month")
    p.set_defaults(fn=cmd_report)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
