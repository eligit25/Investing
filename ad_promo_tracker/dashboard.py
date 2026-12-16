"""Build a self-contained HTML dashboard from everything captured so far.

The page is a single file written to <data_dir>/dashboard.html: data embedded as JSON, charts
drawn in the browser with plain SVG (no libraries, works offline). Creative thumbnails in the
gallery are linked by relative path, so keep the file inside the data folder.

History is cumulative: Google only shows ~12 months, but every month this tracker captures stays
in data/months/, so the dashboard's span grows by one month each run.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

import pandas as pd

from .config import DEFAULT_TARGETS, TARGETS_BY_NAME
from .metrics import (HISTORY_WINDOW_DAYS, NON_CAMPAIGN_TYPES, SPIKE_MIN_N, SPIKE_PP, build_history, load_month,
                      load_sssg, quarterly)

TEMPLATE = Path(__file__).with_name("dashboard_template.html")
COUNTRY = {"IN": "India", "JP": "Japan", "SG": "Singapore", "TH": "Thailand", "TW": "Taiwan", "AE": "UAE", "SA": "Saudi Arabia"}
GALLERY_MAX = 16
ROW_FIELDS = ["target", "month", "n_creatives", "n_new", "n_labelled", "n_readable", "n_campaign", "reported_count",
              "discount_share_campaign", "discount_share_all", "discount_share_new_campaign", "trailing_mean",
              "chg_vs_trailing_pp", "chg_mom_pp", "spike", "partial_window", "complete",
              "share_discount_led", "share_full_price_brand", "share_store_launch", "share_service_or_other",
              "mech_bogo", "mech_membership", "mech_percent_off", "mech_price_cut", "mech_free_item",
              "mech_coupon_or_cashback", "mech_urgency", "mech_low_price_point", "n_store_launch", "fy_quarter"]

NOTES = [
    "Unit: creatives shown at least once in the month, not impressions or spend (neither platform publishes those "
    "for commercial ads outside the EU).",
    "Headline share excludes Google Shopping listings (their '-40%' badges come automatically from MRP vs selling "
    "price), search text ads and map cards.",
    f"Spike: discount-led share >= {SPIKE_PP:.0f} pp above its trailing 3-month mean in a month with >= {SPIKE_MIN_N} "
    "readable campaign creatives.",
    f"Google keeps a rolling ~12 months ({HISTORY_WINDOW_DAYS} days used here). The month that window cuts into is "
    "marked partial; nothing older can be fetched. This dashboard keeps every month captured, so its history grows "
    "by one month per run - keep the data folder and back it up.",
    "Google's '~2K ads' header is a loose estimate; the captured count is the full list the site returns.",
    "Labels are Claude's reading of each creative (image, ad text, YouTube title); video ads are judged from a "
    "thumbnail and carry lower confidence. Spot-check the gallery.",
]


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if hasattr(v, "item"):  # numpy scalar
        v = v.item()
        if isinstance(v, float) and math.isnan(v):
            return None
    return v


def _records(df: pd.DataFrame, fields: list[str]) -> list[dict]:
    cols = [c for c in fields if c in df.columns]
    return [{c: _clean(r[c]) for c in cols} for _, r in df[cols].iterrows()]


def target_label(name: str) -> str:
    t = TARGETS_BY_NAME.get(name)
    if not t:
        return name
    return f"{t.brand.capitalize()} · {COUNTRY.get(t.region, t.region)} · {t.platform.capitalize()}"


def gallery_items(data_dir: Path, hist: pd.DataFrame, target: str) -> list[dict]:
    lab = hist[(hist["target"] == target) & (hist["n_labelled"].fillna(0) > 0)]
    if lab.empty:
        return []
    month = lab["month"].max()
    df = load_month(data_dir, month, target)
    if df.empty or "primary_class" not in df:
        return []
    d = df[(df["primary_class"] == "discount_led") & ~df["ad_type"].isin(NON_CAMPAIGN_TYPES)].copy()
    if d.empty:
        return []
    d["_conf"] = d["confidence"].map({"high": 0, "medium": 1, "low": 2}).fillna(3)
    d = d.sort_values(["_conf"]).head(GALLERY_MAX)
    out = []
    for _, r in d.iterrows():
        img = r.get("image_path")
        out.append({"month": month, "creative_id": str(r["creative_id"]),
                    "image": img if isinstance(img, str) and (data_dir / img).exists() else None,
                    "headline": _clean(r.get("headline")) or "",
                    "mechanics": list(r.get("mechanics") or []) if isinstance(r.get("mechanics"), list) else [],
                    "membership_name": _clean(r.get("membership_name")) or "",
                    "detail_url": _clean(r.get("detail_url"))})
    return out


def build_payload(data_dir: Path) -> dict:
    hist = build_history(data_dir)
    names = list(hist["target"].unique()) if not hist.empty else []
    order = [t.name for t in DEFAULT_TARGETS if t.name in names] + sorted(n for n in names if n not in TARGETS_BY_NAME)
    targets = []
    for n in order:
        t = TARGETS_BY_NAME.get(n)
        targets.append({"name": n, "label": target_label(n), "brand": t.brand if t else n.split("_")[0],
                        "platform": t.platform if t else ""})
    rows = _records(hist, ROW_FIELDS) if not hist.empty else []
    if not hist.empty:  # sample flag for Meta rows
        for r, (_, h) in zip(rows, hist.iterrows()):
            r["is_sample"] = bool(h.get("platform") == "meta")
    q = quarterly(hist) if not hist.empty else pd.DataFrame()
    sssg = load_sssg(data_dir)
    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "months": sorted(hist["month"].unique()) if not hist.empty else [],
        "targets": targets,
        "default_target": "lenskart_in_google" if "lenskart_in_google" in order else (order[0] if order else ""),
        "rows": rows,
        "quarterly": _records(q, ["target", "fy_quarter", "months", "creative_months", "discount_share_campaign"]) if not q.empty else [],
        "sssg": [{"brand": str(r["brand"]), "fy_quarter": str(r["fy_quarter"]), "sssg_pct": _clean(float(r["sssg_pct"]))}
                 for _, r in sssg.iterrows() if pd.notna(r.get("sssg_pct"))],
        "gallery": {n: gallery_items(data_dir, hist, n) for n in order},
        "has_meta": any(t["platform"] == "meta" for t in targets),
        "spike_pp": SPIKE_PP, "spike_min_n": SPIKE_MIN_N,
        "notes": NOTES,
    }


def render(payload: dict) -> str:
    # Embedded as JSON inside <script type="application/json">: escape "<" so no value can close the tag.
    blob = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    return TEMPLATE.read_text(encoding="utf-8").replace("__PAYLOAD__", blob)


def write_dashboard(data_dir: Path) -> Path:
    out = Path(data_dir) / "dashboard.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(build_payload(Path(data_dir))), encoding="utf-8")
    return out
