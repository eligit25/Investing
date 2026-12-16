"""Monthly promo-intensity metrics, the spike signal, and quarterly roll-ups.

Unit of measure: *creatives active in the month* (shown at least once). Neither Google nor Meta
publishes impressions or spend for commercial ads outside the EU, so every share here is a share
of creatives, not of spend. Creative counts are a reasonable proxy for what marketing is pushing,
but a single heavily-funded discount ad can outweigh fifty brand ads - read alongside the counts.

Headline metric: ``discount_share_campaign`` - discount-led share of readable *campaign*
creatives (display, video, app-install, social). Shopping listings are excluded because their
"-40%" badges are generated automatically from the MRP vs selling price in the product feed:
they are always on and would swamp any change in deliberate promotional pushes. Search text ads
and local map cards are excluded as mostly evergreen. All-creative shares are reported too.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .config import DISCOUNT_MECHANICS, MECHANICS, PRIMARY_CLASSES, calendar_quarter, india_fy_quarter

NON_CAMPAIGN_TYPES = {"shopping_listing", "search_text", "local_store"}
SPIKE_PP = 10.0          # flag when discount share is >= 10 pp above its trailing 3-month mean
SPIKE_MIN_N = 30         # ...and the month has at least this many readable campaign creatives
TRAILING = 3
# Google shows a rolling ~12-month window (on 2026-12-16 the earliest ads were from 2025-12-11).
# A month that starts before (capture date - HISTORY_WINDOW_DAYS) is only partly visible.
HISTORY_WINDOW_DAYS = 365


def load_month(data_dir: Path, month: str, target: str) -> pd.DataFrame:
    """Creatives captured for one target-month joined to their classifications."""
    d = data_dir / "months" / month / target
    f = d / "classified.jsonl"
    if not f.exists():
        f = d / "creatives.jsonl"
    if not f.exists():
        return pd.DataFrame()
    rows = [json.loads(line) for line in f.read_text().splitlines() if line.strip()]
    return pd.DataFrame(rows)


METRIC_COLUMNS = (["n_labelled", "n_readable", "n_campaign"] + [f"share_{c}" for c in PRIMARY_CLASSES]
                  + ["discount_share_campaign", "discount_share_all"] + [f"mech_{k}" for k in MECHANICS]
                  + ["any_discount_mechanic", "median_discount_depth_pct", "n_store_launch", "n_low_confidence",
                     "n_new", "discount_share_new_campaign"])


def _share(mask: pd.Series, base: pd.Series) -> float:
    n = int(base.sum())
    return float(100.0 * (mask & base).sum() / n) if n else float("nan")


def month_metrics(df: pd.DataFrame, prev_ids: set[str] | None = None) -> dict:
    """Metrics for one target-month. df has one row per creative (classified or not)."""
    m: dict = {"n_creatives": int(len(df))}
    if prev_ids is not None and not df.empty:  # needs no labels
        m["n_new"] = int((~df["creative_id"].astype(str).isin(prev_ids)).sum())
    if df.empty or "primary_class" not in df:
        m["n_labelled"] = 0
        return m
    lab = df["primary_class"].notna()
    readable = lab & (df.get("legibility", pd.Series("clear", index=df.index)) != "unreadable")
    campaign = readable & ~df.get("ad_type", pd.Series("other", index=df.index)).isin(NON_CAMPAIGN_TYPES)
    mech = df.get("mechanics", pd.Series([[]] * len(df), index=df.index)).apply(
        lambda v: set(v) if isinstance(v, (list, tuple, set)) else set())
    disc = df["primary_class"] == "discount_led"

    m.update({"n_labelled": int(lab.sum()), "n_readable": int(readable.sum()), "n_campaign": int(campaign.sum())})
    for c in PRIMARY_CLASSES:
        m[f"share_{c}"] = _share(df["primary_class"] == c, readable)
    m["discount_share_campaign"] = _share(disc, campaign)
    m["discount_share_all"] = m["share_discount_led"]
    for k in MECHANICS:
        m[f"mech_{k}"] = _share(mech.apply(lambda s, k=k: k in s), readable)
    m["any_discount_mechanic"] = _share(mech.apply(lambda s: bool(s & DISCOUNT_MECHANICS)), readable)
    depth = pd.to_numeric(df.get("discount_depth_pct"), errors="coerce")
    pos = depth[(depth > 0) & readable]
    m["median_discount_depth_pct"] = float(pos.median()) if len(pos) else float("nan")
    m["n_store_launch"] = int(((df["primary_class"] == "store_launch") & readable).sum())
    m["n_low_confidence"] = int((df.get("confidence") == "low").sum())
    if prev_ids is not None:
        new = ~df["creative_id"].astype(str).isin(prev_ids)
        m["discount_share_new_campaign"] = _share(disc, campaign & new)
    return m


def build_history(data_dir: Path) -> pd.DataFrame:
    """Recompute metrics for every target-month on disk (cheap) -> one tidy DataFrame."""
    rows = []
    months_root = data_dir / "months"
    if not months_root.exists():
        return pd.DataFrame()
    months = sorted(p.name for p in months_root.iterdir() if p.is_dir())
    ids_by: dict[tuple[str, str], set[str]] = {}
    for month in months:
        for tdir in sorted((months_root / month).iterdir()):
            if not tdir.is_dir():
                continue
            df = load_month(data_dir, month, tdir.name)
            ids_by[(tdir.name, month)] = set(df["creative_id"].astype(str)) if not df.empty else set()
    for month in months:
        for tdir in sorted((months_root / month).iterdir()):
            if not tdir.is_dir() or not (tdir / "capture.json").exists():
                continue  # capture still running (or aborted): no finished record yet
            target = tdir.name
            df = load_month(data_dir, month, target)
            prev_month = _prev(month)
            prev_ids = ids_by.get((target, prev_month))
            m = month_metrics(df, prev_ids)
            cap = tdir / "capture.json"
            meta = json.loads(cap.read_text()) if cap.exists() else {}
            partial = _partial_window(month, meta)
            m.update({"target": target, "month": month, "partial_window": partial,
                      "brand": (meta.get("target") or {}).get("brand") or target.split("_")[0],
                      "platform": (meta.get("target") or {}).get("platform") or target.rsplit("_", 1)[-1],
                      "reported_count": meta.get("reported_count"),
                      "complete": not meta.get("truncated_by_max", False) and not meta.get("is_sample", False)
                      and not partial})
            rows.append(m)
    hist = pd.DataFrame(rows)
    if hist.empty:
        return hist
    for c in METRIC_COLUMNS:  # unlabelled months still get every column (empty)
        if c not in hist:
            hist[c] = np.nan
    hist = hist.sort_values(["target", "month"]).reset_index(drop=True)
    # "new this month" is meaningless right after a partly visible month: blank it
    prev_partial = hist.groupby("target")["partial_window"].shift(1).fillna(False).astype(bool)
    hist.loc[prev_partial, ["n_new", "discount_share_new_campaign"]] = np.nan
    hist["fy_quarter"] = hist["month"].map(india_fy_quarter)
    hist["cal_quarter"] = hist["month"].map(calendar_quarter)
    return add_signal(hist)


def _partial_window(month: str, meta: dict) -> bool:
    """True if Google's rolling history window had already cut into this month at capture time."""
    import datetime as dt
    started = meta.get("started_utc")
    if not started or meta.get("source") == "meta_ad_library_screenshots":
        return False
    captured = dt.datetime.fromisoformat(started).date()
    first_day = dt.date.fromisoformat(f"{month}-01")
    return first_day < captured - dt.timedelta(days=HISTORY_WINDOW_DAYS)


def _prev(month: str) -> str:
    y, m = map(int, month.split("-"))
    return f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"


def add_signal(hist: pd.DataFrame, metric: str = "discount_share_campaign") -> pd.DataFrame:
    """Change vs previous month and vs trailing-3-month mean; spike flag."""
    hist = hist.copy()
    if metric not in hist:
        hist[metric] = np.nan
    g = hist.groupby("target")[metric]
    hist["chg_mom_pp"] = g.diff()
    hist["trailing_mean"] = g.transform(lambda s: s.shift(1).rolling(TRAILING, min_periods=2).mean())
    hist["chg_vs_trailing_pp"] = hist[metric] - hist["trailing_mean"]
    n = hist.get("n_campaign", pd.Series(0, index=hist.index)).fillna(0)
    hist["spike"] = (hist["chg_vs_trailing_pp"] >= SPIKE_PP) & (n >= SPIKE_MIN_N)
    return hist


def quarterly(hist: pd.DataFrame, by: str = "fy_quarter") -> pd.DataFrame:
    """Creative-month weighted shares per target and quarter (a creative live for 3 months
    counts 3 times - a rough stand-in for exposure)."""
    if hist.empty:
        return hist
    rows = []
    for (target, q), g in hist.groupby(["target", by], sort=True):
        def wavg(col, wcol):
            w = g[wcol].fillna(0)
            v = g[col]
            ok = v.notna() & (w > 0)
            return float((v[ok] * w[ok]).sum() / w[ok].sum()) if ok.any() else float("nan")
        rows.append({
            "target": target, by: q, "brand": g["brand"].iloc[0], "months": int(len(g)),
            "creative_months": int(g["n_creatives"].sum()),
            "discount_share_campaign": wavg("discount_share_campaign", "n_campaign"),
            "discount_share_all": wavg("discount_share_all", "n_readable"),
            "mech_bogo": wavg("mech_bogo", "n_readable"),
            "mech_membership": wavg("mech_membership", "n_readable"),
            "mech_percent_off": wavg("mech_percent_off", "n_readable"),
            "share_store_launch": wavg("share_store_launch", "n_readable"),
            "share_full_price_brand": wavg("share_full_price_brand", "n_readable"),
        })
    return pd.DataFrame(rows)


def load_sssg(data_dir: Path) -> pd.DataFrame:
    """Optional analyst file data/sssg.csv: brand,fy_quarter,sssg_pct (e.g. lenskart,FY26 Q3,12.5)."""
    f = data_dir / "sssg.csv"
    if not f.exists():
        return pd.DataFrame(columns=["brand", "fy_quarter", "sssg_pct"])
    return pd.read_csv(f)
