"""
Deterministic normalisation, cross-catalog matching, investor signals and
quarter-over-quarter diffs.

Matching philosophy
-------------------
Model codes are the ground truth. Owndays model codes (e.g. ``EUJD207P-3S``)
appear in both Lenskart's and Owndays' titles/URLs, so overlap is decided by
*code equality*, never by an LLM. The LLM (see llm.py) only (a) normalises
free-text attributes into a common vocabulary and (b) gives an opinion on the
short list of *ambiguous* cases this module surfaces (near-identical codes,
title/URL code conflicts). Its verdicts are stored beside, not instead of, the
deterministic result.

Two match levels matter:
  * model   – same base code (``EUJD207P``), any colour
  * variant – same base code AND same colour code (``EUJD207P`` + ``C1``)
Lenskart frequently stocks *different colourways* of a shared model, so a
variant-only comparison badly undercounts cross-listing.
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Iterable

import pandas as pd

# ─────────────────────────────────────────────────────────────────────────────
# Model-code parsing
# ─────────────────────────────────────────────────────────────────────────────
CODE_RE = re.compile(
    r"""
    (?<![A-Z0-9])
    (?P<base>[A-Z]{1,6}\d{3,6}[A-Z]{0,3})                 # EUAF105T, SUN8024B, E50067, ODE000019
    (?:[\s-]?(?P<series>\d[\s-]?[A-Z](?![A-Z])            # -2A, -2-A, -5S
        |(?<=[-\s])(?:XW|EW|[A-Z])(?![A-Z0-9])))?         # -N, -G, or OD-line size M / XW / EW
    (?:[\s-]+(?:(?:XW|EW|M|N|W)[\s-]+)?(?P<colour>C\d{1,2})(?![0-9]))?   # C1 (optionally after a size token)
    """,
    re.X,
)
# colour code hiding at the end of a slug, e.g. ".../m-c1-eyeglasses", "...-c2-eyeglass"
SLUG_COLOUR_RE = re.compile(r"(?:^|-)(c\d{1,2})(?:-[a-z]{1,2})?-(?:eyeglass(?:es)?|eyeframe|sunglass(?:es)?|eye)$")


def canonical_base(base: str) -> str:
    """Normalise spelling variants of the same code.

    ``ODE000019`` (URL) and ``OD E000019`` (title) are the same Lenskart OD-line
    code; we keep the ``E...`` form.
    """
    base = base.upper()
    if re.fullmatch(r"OD(E\d{4,6}[A-Z]{0,3})", base):
        base = base[2:]
    return base


def parse_code(text: str | None) -> tuple[str, str, str | None] | None:
    """Return (base, series, colour) from free text, or None."""
    if not text:
        return None
    t = text.upper().replace("_", "-")
    m = CODE_RE.search(t)
    if not m:
        return None
    series = re.sub(r"[\s-]", "", m.group("series") or "")
    return canonical_base(m.group("base")), series, m.group("colour")


def slug_of(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".html")


def code_for_listing(title: str | None, url: str, model_name: str | None = None) -> dict:
    """Combine title, PDP model name and URL slug into one code record.

    Precedence for the base/series: PDP model name > title > URL (URLs on
    lenskart.com carry typos such as ``euaf105-t-2a``). Colour codes are most
    often present only in the URL, so colour comes from title, then URL.
    A disagreement between sources is recorded (``alt_base``/``code_conflict``)
    rather than silently resolved.
    """
    slug = slug_of(url)
    srcs = {"model_name": parse_code(model_name), "title": parse_code(title), "url": parse_code(slug)}
    primary_src = next((k for k in ("model_name", "title", "url") if srcs[k]), None)
    if primary_src is None:
        return {"base": None, "series": None, "colour": None, "alt_base": None, "code_conflict": False, "code_source": None}
    base, series, colour = srcs[primary_src]
    for k in ("title", "url"):
        if not colour and srcs[k] and srcs[k][2]:
            colour = srcs[k][2]
    if not colour:
        m = SLUG_COLOUR_RE.search(slug.lower())
        colour = m.group(1).upper() if m else None
    others = {v[0] for k, v in srcs.items() if v and k != primary_src}
    # When one code is a strict prefix of the other, it is a typo that dropped a
    # letter ("euaf105-t-2a" slug, or a title reading EUAF105 for EUAF105T): keep
    # the longer, more specific code and do not report a conflict.
    longer = [b for b in others if b != base and b.startswith(base)]
    if longer:
        base = max(longer, key=len)
    alt = sorted(b for b in others if b != base and not base.startswith(b))
    return {
        "base": base,
        "series": series or None,
        "colour": colour,
        "alt_base": alt[0] if alt else None,
        "code_conflict": bool(alt),
        "code_source": primary_src,
    }


def code_family(base: str | None) -> str | None:
    """Leading letters of a code with the ``EU`` global-line prefix removed: EUJD207P → JD."""
    if not isinstance(base, str) or not base:
        return None
    letters = re.match(r"[A-Z]+", base)
    fam = letters.group(0) if letters else ""
    if fam.startswith("EU") and len(fam) > 2:
        fam = fam[2:]
    return fam


def owndays_line(base: str | None) -> str | None:
    """Classify an Owndays-branded code on Lenskart into the two families seen in the data."""
    if not isinstance(base, str) or not base:
        return None
    if re.fullmatch(r"E\d{4,6}[A-Z]{0,3}", base):
        return "OD line (Lenskart-listed, no Owndays-site code)"
    if base.startswith("EU"):
        return "EU global line"
    return "Owndays core line"


# ─────────────────────────────────────────────────────────────────────────────
# Product type & brand
# ─────────────────────────────────────────────────────────────────────────────
def _type_from_text(s: str) -> str:
    s = s.lower()
    if re.search(r"contact[\s-]?lens|\bcl\b|lens(?:es)?[\s-](?:per[\s-])?(?:box|pack)|solution|candy[\s-]?pack|dailies|"
                 r"colou?r[\s-]lenses|acuvue|freshlook|\blenses?[\s-]box", s):
        return "contact_lenses"
    if re.search(r"gift[\s-]?card|giftcard|gift-ticket", s):
        return "gift_card"
    if re.search(r"clip[\s-]?on[\s-]?only", s):
        return "clip_on"           # SNAP clip-on attachment sold alone (~S$20), not a frame
    if re.search(r"sunglass", s):
        return "sunglasses"
    if re.search(r"goggle", s):
        return "sports_goggles"
    if re.search(r"accessor|\bcase\d*\b|cloth|pouch|magnet|bag\d*|chain|cleaner|spray|strap", s):
        return "accessories"
    if re.search(r"eyeglass|eyeframe|\beye\b|frame|computer[\s-]glasses|reading", s):
        return "eyeglasses"
    return "other"


def product_type(title: str | None, url: str, classification: str | None = None) -> str:
    """Classify from title + URL; the page's `classification` is only a tiebreak.

    Owndays tags some real frames (e.g. the OWNDAYS PC line) with the
    classification "accessories_revenue" - an accounting bucket, not a product
    kind - so it must not override a title that says "Eyeglasses".
    """
    t = _type_from_text(f"{title or ''} {slug_of(url)}")
    if t != "other" or not isinstance(classification, str) or classification.endswith("_revenue"):
        return t
    return _type_from_text(classification)


FRAME_TYPES = {"eyeglasses", "sunglasses"}
DEEP_DISCOUNT_PCT = 50.0

# Longest names first so "Lenskart Air" wins over "Lenskart".
KNOWN_BRANDS = [
    "Lenskart Air", "Lenskart Blu", "Lenskart Studio", "Lenskart Hustlr", "Lenskart Boost", "Lenskart",
    "Vincent Chase", "John Jacobs", "Hooper", "OWNDAYS", "Meller", "Fossil",
    "Lenskart Boost", "Under Armour", "Bausch Lomb", "Aqualens", "Aquacolor", "Hustlr",
    "Le Petit Lunetier", "Polaroid", "OJOS", "Fallon Colby", "Johnson Johnson", "Alcon", "Freshlook",
    "Air",
]


def brand_of(title: str | None, url: str, pdp_brand: str | None = None) -> str:
    if pdp_brand:
        b = pdp_brand.strip()
        return "OWNDAYS" if "owndays" in b.lower() else b
    s = f"{title or ''} {slug_of(url).replace('-', ' ')}".lower()
    if "owndays" in s:
        return "OWNDAYS"
    for b in KNOWN_BRANDS:
        if re.search(r"(?<![a-z])" + re.escape(b.lower()) + r"(?![a-z])", s):
            return b
    return "Other"


# ─────────────────────────────────────────────────────────────────────────────
# Rule-based attribute normalisation (baseline; the LLM step refines it)
# Owndays and Lenskart describe the same things differently: "Wellington" vs
# "Square", "Resin" vs "Plastic", "Fox" vs "Cat Eye". Without a shared
# vocabulary, assortment-mix comparisons are meaningless.
# ─────────────────────────────────────────────────────────────────────────────
SHAPE_RULES = [  # (regex, label) - first match wins; order matters
    (r"cat[\s-]?eye|\bfox\b", "cat_eye"), (r"aviator|pilot|teardrop", "aviator"),
    (r"wayfarer", "wayfarer"), (r"butterfly", "butterfly"), (r"clubmaster|browline", "browline"),
    (r"hexagon|octagon|geometric|polygon", "geometric"), (r"\boval\b", "oval"),
    (r"boston|panto|\bround\b", "round"), (r"wellington|\bsquare\b", "square"),
    (r"rectang", "rectangle"),
]
MATERIAL_RULES = [
    (r"titanium", "titanium"), (r"ultem|tr[\s-]?90|tr motion", "ultem_tr90"), (r"acetate", "acetate"),
    (r"memory metal|stainless|steel|\bmetal\b|alloy|nickel", "metal"), (r"resin|plastic|injection", "plastic"),
]
RIM_RULES = [(r"rimless|3[\s-]?piece|two[\s-]?point", "rimless"), (r"half[\s-]?rim|semi[\s-]?rim|supra", "half_rim"),
             (r"full[\s-]?rim", "full_rim")]


def _first_rule(text: str, rules) -> str | None:
    t = text.lower()
    for rx, label in rules:
        if re.search(rx, t):
            return label
    return None


def rule_normalise(row: dict) -> dict:
    """Map scraped specs (preferred) or the title onto the shared vocabulary."""
    def txt(*cols):
        return " ".join(str(row[c]) for c in cols if isinstance(row.get(c), str))
    spec_shape, spec_mat, spec_rim = txt("frame_shape"), txt("frame_material"), txt("frame_type")
    title = txt("sitemap_title", "title")
    mat_spec = _first_rule(spec_mat, MATERIAL_RULES)
    mat_title = None if mat_spec else _first_rule(title, MATERIAL_RULES)
    return {
        "r_frame_shape": _first_rule(spec_shape, SHAPE_RULES) or _first_rule(title, SHAPE_RULES),
        "r_material_family": mat_spec or mat_title,
        # Titles only name a material when it is a selling point ("OD Titanium"), so
        # title-derived material over-represents premium materials. Keep the source.
        "r_material_source": "spec" if mat_spec else ("title" if mat_title else None),
        "r_rim_type": _first_rule(spec_rim, RIM_RULES) or _first_rule(title, RIM_RULES),
    }


NORM_FIELDS = ["frame_shape", "material_family", "rim_type"]


def finalise_norm_columns(df: pd.DataFrame) -> pd.DataFrame:
    """norm_<field> = LLM value (n_<field>) when present and not 'unknown', else the rule value."""
    for f in NORM_FIELDS:
        llm_col, rule_col = f"n_{f}", f"r_{f}"
        llm = df[llm_col] if llm_col in df else pd.Series([None] * len(df), index=df.index)
        llm = llm.where(llm.notna() & (llm != "unknown"))
        df[f"norm_{f}"] = llm.combine_first(df[rule_col]) if rule_col in df else llm
    return df


# ─────────────────────────────────────────────────────────────────────────────
# Building per-site listing tables
# ─────────────────────────────────────────────────────────────────────────────
PDP_COLS = [
    "product_id", "pdp_title", "brand", "model_name", "classification", "in_stock",
    "price_mrp", "price_list", "price_sale", "currency",
    "frame_shape", "frame_type", "frame_material", "temple_material", "frame_colour",
    "gender", "lens_width_mm", "bridge_mm", "temple_mm", "weight_g", "collection",
]


def build_listing_table(site: str, entries: list[dict], pdp: dict[str, dict] | None = None,
                        fx_to_inr: dict[str, float] | None = None) -> pd.DataFrame:
    """One row per sitemap product URL, enriched with PDP fields when fetched."""
    pdp = pdp or {}
    rows = []
    for e in entries:
        url = e["url"]
        p = pdp.get(url) or {}
        title = p.get("pdp_title") or e.get("image_title")
        code = code_for_listing(e.get("image_title") or p.get("pdp_title"), url, p.get("model_name"))
        brand = brand_of(e.get("image_title") or title, url, p.get("brand"))
        row = {
            "site": site,
            "url": url,
            "slug": slug_of(url),
            "lastmod": e.get("lastmod"),
            "sitemap_title": e.get("image_title"),
            "title": title,
            "brand_norm": brand,
            "is_owndays": brand == "OWNDAYS" or "owndays" in f"{title} {url}".lower() or site.startswith("owndays"),
            "product_type": product_type(title, url, p.get("classification")),
            **code,
            "family": code_family(code["base"]),
            "pdp_fetched": bool(p),
        }
        for c in PDP_COLS:
            row[c] = p.get(c)
        rows.append(row)
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    rn = pd.DataFrame([rule_normalise(r) for r in df.to_dict("records")], index=df.index)
    df = pd.concat([df, rn], axis=1)
    df["owndays_line"] = [owndays_line(b) if od else None for b, od in zip(df["base"], df["is_owndays"])]
    for c in ("price_mrp", "price_list", "price_sale", "lens_width_mm", "bridge_mm", "temple_mm", "weight_g"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    # Cross-market comparisons use the REGULAR price (platform "Lenskart Price"),
    # not the sale price: live data shows transient markdowns of 90%+ (e.g. S$12
    # vs S$178 list) that would swamp a median. Sale price stays for promo tracking.
    df["price_ref"] = df["price_list"].combine_first(df["price_mrp"]).combine_first(df["price_sale"])
    df["discount_pct"] = ((1 - df["price_sale"] / df["price_ref"]) * 100).round(1)
    df["deep_discount"] = df["discount_pct"] >= DEEP_DISCOUNT_PCT
    fx = fx_to_inr or {}
    df["price_ref_inr"] = [
        (p * fx[c]) if pd.notna(p) and c in fx else None for p, c in zip(df["price_ref"], df["currency"])
    ]
    df["price_sale_inr"] = [
        (p * fx[c]) if pd.notna(p) and c in fx else None for p, c in zip(df["price_sale"], df["currency"])
    ]
    df["price_mrp_inr"] = [
        (p * fx[c]) if pd.notna(p) and c in fx else None for p, c in zip(df["price_mrp"], df["currency"])
    ]
    for c in ("price_sale_inr", "price_mrp_inr", "price_ref_inr"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return finalise_norm_columns(df)


def build_jp_table(jp_rows: list[dict], jp_prices: dict[str, list[dict]] | None = None,
                   fx_to_inr: dict[str, float] | None = None) -> pd.DataFrame:
    rows = []
    jp_prices = jp_prices or {}
    fx = fx_to_inr or {}
    for r in jp_rows:
        pc = parse_code(r["jp_code"])
        variants = jp_prices.get(r["url"]) or []
        prices = [v["price_sale"] for v in variants if v.get("price_sale")]
        ccy = next((v.get("currency") for v in variants if v.get("currency")), None)
        price = min(prices) if prices else None
        rows.append({
            "site": "owndays_jp",
            "url": r["url"],
            "jp_code": r["jp_code"],
            "base": pc[0] if pc else None,
            "series": (pc[1] or None) if pc else None,
            "family": code_family(pc[0]) if pc else None,
            "is_frame_code": bool(pc),
            "n_colours": len(variants) or None,
            "price_sale": price,
            "currency": ccy,
            "price_sale_inr": price * fx[ccy] if price and ccy in fx else None,
        })
    df = pd.DataFrame(rows, columns=JP_COLS)
    df["price_sale_inr"] = pd.to_numeric(df["price_sale_inr"], errors="coerce")
    return df


JP_COLS = ["site", "url", "jp_code", "base", "series", "family", "is_frame_code", "n_colours",
           "price_sale", "currency", "price_sale_inr"]


# ─────────────────────────────────────────────────────────────────────────────
# Matching
# ─────────────────────────────────────────────────────────────────────────────
def _frames(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["product_type"].isin(FRAME_TYPES) & df["base"].notna()]


def match_lenskart_to_owndays(lk: pd.DataFrame, sg: pd.DataFrame, jp: pd.DataFrame | None = None) -> pd.DataFrame:
    """Per Owndays-branded frame listing on Lenskart: does the model / variant exist on Owndays SG (and JP)?"""
    lk_od = _frames(lk[lk["is_owndays"]]).copy()
    sg_fr = _frames(sg)
    sg_models = set(sg_fr["base"])
    sg_variants = set(zip(sg_fr["base"], sg_fr["colour"].fillna("")))
    jp_models = set(jp.loc[jp["base"].notna(), "base"]) if jp is not None and not jp.empty else set()

    def hit(row, models):
        for b in (row["base"], row["alt_base"]):
            if isinstance(b, str) and b in models:
                return b
        return None

    lk_od["sg_model_match"] = lk_od.apply(lambda r: hit(r, sg_models), axis=1)
    lk_od["sg_variant_match"] = lk_od.apply(
        lambda r: isinstance(r["sg_model_match"], str) and isinstance(r["colour"], str)
        and (r["sg_model_match"], r["colour"]) in sg_variants,
        axis=1,
    )
    lk_od["jp_model_match"] = lk_od.apply(lambda r: hit(r, jp_models), axis=1)
    lk_od["match_via_alt_code"] = lk_od.apply(
        lambda r: isinstance(r["alt_base"], str) and r["alt_base"] in {r["sg_model_match"], r["jp_model_match"]}, axis=1
    )
    return lk_od


def model_table(lk: pd.DataFrame, sg: pd.DataFrame, jp: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per Owndays model code across all catalogs, with presence and median INR prices."""
    parts = []
    lk_od = _frames(lk[lk["is_owndays"]])
    for site, df in (("lenskart_in", lk_od), ("owndays_sg", _frames(sg))):
        if df.empty:
            continue
        g = df.groupby("base").agg(
            n_variants=("url", "count"),
            colours=("colour", lambda s: ",".join(sorted({c for c in s if isinstance(c, str)}))),
            price_inr=("price_ref_inr", "median"),
            price_local=("price_ref", "median"),
            title=("title", "first"),
            family=("family", "first"),
        )
        g.columns = [f"{site}__{c}" for c in g.columns]
        parts.append(g)
    if jp is not None and not jp.empty:
        j = jp[jp["base"].notna()].groupby("base").agg(price_inr=("price_sale_inr", "median"), jp_code=("jp_code", "first"))
        j.columns = [f"owndays_jp__{c}" for c in j.columns]
        parts.append(j)
    if not parts:
        return pd.DataFrame()
    mt = pd.concat(parts, axis=1)
    mt.index.name = "base"
    mt["on_lenskart_in"] = mt.get("lenskart_in__n_variants", pd.Series(dtype=float)).notna()
    mt["on_owndays_sg"] = mt.get("owndays_sg__n_variants", pd.Series(dtype=float)).notna()
    mt["on_owndays_jp"] = mt["owndays_jp__jp_code"].notna() if "owndays_jp__jp_code" in mt else False
    fam_cols = [c for c in ("lenskart_in__family", "owndays_sg__family") if c in mt]
    mt["family"] = mt[fam_cols].bfill(axis=1).iloc[:, 0] if fam_cols else None
    if "lenskart_in__price_inr" in mt and "owndays_sg__price_inr" in mt:
        mt["lk_vs_sg_price_ratio"] = mt["lenskart_in__price_inr"] / mt["owndays_sg__price_inr"]
    return mt.reset_index()


def numeric_core(base: str | None) -> str | None:
    """The model number inside a code: EUJD207P → '207', SUN8024B → '8024'."""
    if not isinstance(base, str):
        return None
    m = re.search(r"\d{3,6}", base)
    return m.group(0) if m else None


def _core_key(base: str) -> tuple:
    return (code_family(base), base.startswith("EU"), numeric_core(base))


def fuzzy_candidates(lk: pd.DataFrame, sg: pd.DataFrame, jp: pd.DataFrame | None = None) -> pd.DataFrame:
    """Ambiguous cases worth a second opinion (human or LLM).

    Owndays numbers models sequentially, so codes one digit apart (EUAF104T vs
    EUAF107T) are *different sibling models*; plain string similarity would
    flood review with false pairs. A genuine ambiguity is the *same model
    number* written with different letters, e.g. EUSUN202N vs EUSNP202N, so a
    candidate must share the collection family (JD, AF, GB, ...), the EU/non-EU
    line and the model number, differing only in suffix letters (EUAF105 vs
    EUAF105T). Model numbers are reused *across* collections (EUAF104T Air Fit
    and EUGB104B Graph Belle are unrelated), so family must match. Title/URL
    code conflicts on a single Lenskart listing are surfaced too.
    """
    matched = match_lenskart_to_owndays(lk, sg, jp)
    ref_frames = [_frames(sg)[["base", "title", "url"]].assign(ref_site="owndays_sg")]
    if jp is not None and not jp.empty:
        ref_frames.append(jp[jp["base"].notna()][["base", "jp_code", "url"]]
                          .rename(columns={"jp_code": "title"}).assign(ref_site="owndays_jp"))
    ref = pd.concat(ref_frames).drop_duplicates("base")
    by_core: dict[tuple, list[dict]] = {}
    for r in ref.to_dict("records"):
        by_core.setdefault(_core_key(r["base"]), []).append(r)

    rows = []
    unmatched = matched[matched["sg_model_match"].isna() & matched["jp_model_match"].isna()]
    for base, grp in unmatched.groupby("base"):
        for cand in by_core.get(_core_key(base), []):
            if cand["base"] == base:
                continue
            rows.append({"reason": "same_family_and_number_different_suffix", "lk_base": base,
                         "lk_title": grp["title"].iloc[0], "lk_url": grp["url"].iloc[0],
                         "ref_base": cand["base"], "ref_title": cand["title"], "ref_site": cand["ref_site"],
                         "ref_url": cand["url"],
                         "similarity": round(difflib.SequenceMatcher(None, base, cand["base"]).ratio(), 3)})
    for _, r in matched[matched["code_conflict"]].iterrows():
        rows.append({"reason": "title_url_code_conflict", "lk_base": r["base"], "lk_title": r["title"],
                     "lk_url": r["url"], "ref_base": r["alt_base"], "ref_title": f"URL slug: {r['slug']}",
                     "ref_site": "lenskart_in (same listing)", "ref_url": r["url"], "similarity": None})
    out = pd.DataFrame(rows, columns=["reason", "lk_base", "lk_title", "lk_url", "ref_base", "ref_title",
                                      "ref_site", "ref_url", "similarity"])
    out.insert(0, "pair_id", [f"P{i:04d}" for i in range(len(out))])
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Investor signals
# ─────────────────────────────────────────────────────────────────────────────
def compute_signals(lk: pd.DataFrame, sg: pd.DataFrame, jp: pd.DataFrame | None = None) -> dict:
    lk_fr = lk[lk["product_type"].isin(FRAME_TYPES)]
    lk_od = _frames(lk[lk["is_owndays"]])
    sg_fr = _frames(sg)
    m = match_lenskart_to_owndays(lk, sg, jp)
    lk_models = set(lk_od["base"])
    sg_models = set(sg_fr["base"])
    jp_models = set(jp.loc[jp["base"].notna(), "base"]) if jp is not None and not jp.empty else set()
    shared_sg = {b for b in m["sg_model_match"].dropna()}
    shared_jp = {b for b in m["jp_model_match"].dropna()}
    global_line = lk_od[lk_od["owndays_line"] == "EU global line"]

    mt = model_table(lk, sg, jp)
    ratio = mt["lk_vs_sg_price_ratio"].dropna() if "lk_vs_sg_price_ratio" in mt else pd.Series(dtype=float)
    lk_priced = lk_od["price_ref_inr"].dropna()
    sg_priced = sg_fr["price_ref_inr"].dropna()

    s = {
        "lenskart_total_listings": int(len(lk)),
        "lenskart_frame_listings": int(len(lk_fr)),
        "owndays_listings_on_lenskart": int(len(lk_od)),
        "owndays_models_on_lenskart": len(lk_models),
        "owndays_share_of_lenskart_frames_pct": round(100 * len(lk_od) / max(len(lk_fr), 1), 2),
        "lenskart_owndays_od_line_models": int(lk_od.loc[lk_od["owndays_line"].str.startswith("OD line", na=False), "base"].nunique()),
        "lenskart_owndays_eu_line_models": int(global_line["base"].nunique()),
        "owndays_sg_frame_listings": int(len(sg_fr)),
        "owndays_sg_models": len(sg_models),
        "owndays_jp_models": len(jp_models),
        "models_shared_lk_sg": len(shared_sg),
        "models_shared_lk_jp": len(shared_jp),
        "models_shared_lk_any_owndays": len(shared_sg | shared_jp),
        "pct_lk_owndays_models_found_on_owndays_sites": round(100 * len(shared_sg | shared_jp) / max(len(lk_models), 1), 2),
        "pct_sg_models_cross_listed_on_lk": round(100 * len(shared_sg) / max(len(sg_models), 1), 2),
        "lk_owndays_models_from_jp_core_catalog": len(shared_jp),
        "variant_matches_lk_sg": int(m["sg_variant_match"].sum()),
        "listings_with_code_conflicts": int(lk_od["code_conflict"].sum()),
        "lk_owndays_priced_listings": int(len(lk_priced)),
        "lk_owndays_median_price_inr": round(float(lk_priced.median()), 0) if len(lk_priced) else None,
        "sg_frames_median_price_inr": round(float(sg_priced.median()), 0) if len(sg_priced) else None,
        "median_lk_vs_sg_price_ratio_shared_models": round(float(ratio.median()), 3) if len(ratio) else None,
        "lk_owndays_deep_discount_listings": int(lk_od["deep_discount"].sum()),
        "sg_frames_deep_discount_listings": int(sg_fr["deep_discount"].sum()),
        "n_shared_models_priced_both_sides": int(len(ratio)),
    }
    brand_mix = lk_fr["brand_norm"].value_counts()
    s["lenskart_frame_brand_mix"] = {k: int(v) for k, v in brand_mix.items()}
    return s


# ─────────────────────────────────────────────────────────────────────────────
# Quarter-over-quarter diff
# ─────────────────────────────────────────────────────────────────────────────
def listing_key(df: pd.DataFrame) -> pd.Series:
    """Stable identity for a listing across quarters: base+colour when parseable, else URL slug.
    (Lenskart sometimes rewrites slugs; codes are steadier.)"""
    def k(r):
        if isinstance(r.get("base"), str) and isinstance(r.get("colour"), str):
            return f"{r['base']}|{r['colour']}|{r['product_type']}"
        return f"slug:{r['slug']}"
    return df.apply(k, axis=1)


def diff_listings(prev: pd.DataFrame, cur: pd.DataFrame, price_col: str = "price_ref") -> dict[str, pd.DataFrame]:
    """Added / removed listings and regular-price changes (pass price_col="price_sale" for promo moves)."""
    prev = prev.copy()
    cur = cur.copy()
    prev["key"] = listing_key(prev)
    cur["key"] = listing_key(cur)
    prev = prev.drop_duplicates("key")
    cur = cur.drop_duplicates("key")
    pk, ck = set(prev["key"]), set(cur["key"])
    cols = [c for c in ["key", "brand_norm", "product_type", "base", "colour", "title", "url", price_col, "currency"] if c in cur]
    added = cur[cur["key"].isin(ck - pk)][cols]
    removed = prev[prev["key"].isin(pk - ck)][[c for c in cols if c in prev]]
    both = prev.merge(cur, on="key", suffixes=("_prev", "_cur"))
    pc_prev, pc_cur = f"{price_col}_prev", f"{price_col}_cur"
    changed = pd.DataFrame()
    if pc_prev in both and pc_cur in both:
        mask = both[pc_prev].notna() & both[pc_cur].notna() & (both[pc_prev] != both[pc_cur])
        changed = both.loc[mask, ["key", "title_cur", "url_cur", pc_prev, pc_cur, "currency_cur"]].copy()
        changed["pct_change"] = (100 * (changed[pc_cur] / changed[pc_prev] - 1)).round(2)
        changed = changed.sort_values("pct_change")
    return {"added": added, "removed": removed, "price_changed": changed}


def diff_signals(prev: dict, cur: dict) -> pd.DataFrame:
    rows = []
    for k, v in cur.items():
        if isinstance(v, dict):
            continue
        p = prev.get(k)
        delta = (v - p) if isinstance(v, (int, float)) and isinstance(p, (int, float)) else None
        rows.append({"metric": k, "previous": p, "current": v, "change": round(delta, 3) if delta is not None else None})
    return pd.DataFrame(rows)


def load_snapshot(path: Path) -> dict:
    path = Path(path)
    out = {"meta": json.loads((path / "meta.json").read_text())}
    for name in ("lenskart_in", "owndays_sg", "owndays_jp"):
        f = path / f"{name}.csv"
        try:
            out[name] = pd.read_csv(f) if f.exists() else pd.DataFrame()
        except pd.errors.EmptyDataError:
            out[name] = pd.DataFrame()
    return out


def owndays_only(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["is_owndays"]] if "is_owndays" in df and not df.empty else df


def iter_quarters(root: Path) -> Iterable[str]:
    return sorted(p.name for p in Path(root).iterdir() if p.is_dir() and re.fullmatch(r"\d{4}Q[1-4]", p.name))
