import pandas as pd
import pytest

from lenskart_owndays import matching as M


# ── code parsing: real strings seen on the two sites ─────────────────────────
@pytest.mark.parametrize("text,expected", [
    ("Black Full Rim Square Owndays John Dillinger EUJD207P-3S-C1 Eyeglasses", ("EUJD207P", "3S", "C1")),
    ("OWNDAYS | SUN SUN8024B-5S C4 Sunglasses", ("SUN8024B", "5S", "C4")),
    ("OWNDAYS | SUN SNP1015Le-N C3 Sunglasses", ("SNP1015LE", "N", "C3")),
    ("K moriyama KM1127-G C2 Eyeglasses", ("KM1127", "G", "C2")),
    ("Brown Rimless Round OWNDAYS EUAF104T-2A-C1 Eyeglasses", ("EUAF104T", "2A", "C1")),
    ("owndays-euaf104t-2-a-c1-eyeglasses", ("EUAF104T", "2A", "C1")),          # "2-a" typo
    ("Silver Full Rim Cat Eye OWNDAYS Memory Metal OD E50067-C1 Eyeglasses", ("E50067", "", "C1")),
    ("Owndays Titanium OD E50003 M-C3 Eyeglasses", ("E50003", "M", "C3")),    # OD-line size suffix
    ("owndays-ode000019-c10-w-eyeglasses", ("E000019", "", "C10")),          # ODE… == OD E…
    ("KM1141T-1S", ("KM1141T", "1S", None)),                                   # JP URL code
])
def test_parse_code(text, expected):
    assert M.parse_code(text) == expected


@pytest.mark.parametrize("text", [None, "", "Harry Potter x OWNDAYS", "OWNDAYS Clear Vision Monthly CL 4 Box Combo"])
def test_parse_code_none(text):
    assert M.parse_code(text) is None


def test_code_for_listing_title_missing_letter_takes_longer_code():
    c = M.code_for_listing("Brown OWNDAYS EUAF105-2A-C1 Eyeglasses", "https://lk/owndays-euaf105t-2a-c1-eyeglass.html")
    assert (c["base"], c["code_conflict"]) == ("EUAF105T", False)


def test_code_for_listing_slug_typo_is_not_a_conflict():
    c = M.code_for_listing("Brown Rimless Cat Eye OWNDAYS EUAF105T-2A-C1 Eyeglasses",
                           "https://www.lenskart.com/owndays-euaf105-t-2a-c1-eyeglasses.html")
    assert (c["base"], c["colour"], c["code_conflict"]) == ("EUAF105T", "C1", False)


def test_code_for_listing_records_genuine_conflict():
    c = M.code_for_listing("Black Full Rim Round OWNDAYS SNAP EUSUN202N-1S-C1 Polarized Clip On Eyeglasses",
                           "https://www.lenskart.com/owndays-a-eusnp202n-1s-c1-a-sunglasses.html")
    assert c["base"] == "EUSUN202N" and c["alt_base"] == "EUSNP202N" and c["code_conflict"]


def test_code_for_listing_colour_from_slug_and_model_name_precedence():
    c = M.code_for_listing("Rose Gold Black Full Rim Rectangle Owndays Titanium OD E50062 M Eyeglasses",
                           "https://www.lenskart.com/m-c1-eyeglasses.html")
    assert (c["base"], c["colour"]) == ("E50062", "C1")
    c2 = M.code_for_listing("garbled title", "https://x/owndays-x.html", model_name="JD2048B-2A")
    assert c2["base"] == "JD2048B" and c2["code_source"] == "model_name"


@pytest.mark.parametrize("base,family,line", [
    ("EUJD207P", "JD", "EU global line"),
    ("E50067", "E", "OD line (Lenskart-listed, no Owndays-site code)"),
    ("SUN8024B", "SUN", "Owndays core line"),
    (float("nan"), None, None),
])
def test_family_and_line(base, family, line):
    assert M.code_family(base) == family
    assert M.owndays_line(base) == line


@pytest.mark.parametrize("title,url,expected", [
    ("OWNDAYS | SUN SUN8024B-5S C4 Sunglasses", "https://x/sun-sun8024b-5s-c4-sunglasses.html", "sunglasses"),
    ("John Dillinger JD2048B-2A C3 Eyeglasses", "https://x/johndillinger-jd2048b-2a-c3-eyeframe.html", "eyeglasses"),
    ("Owndays Clear Vision Daily Disposable Contact Lens 8 Box", "https://x/a.html", "contact_lenses"),
    ("Freshlook Colorblends Turquoise Color Lenses 2 Lens per Box", "https://x/b.html", "contact_lenses"),
    ("Harry Potter x OWNDAYS", "https://x/harry-potter-owndays-hp-case06-6a-c1-accessory.html", "accessories"),
    ("OWNDAYS GC000001 C1 Gift Cards", "https://x/owndays-gc000001-c1-giftcard.html", "gift_card"),
    ("Navy Blue Lenskart Boost Sports LKB S15546 Swimming Goggles", "https://x/c.html", "sports_goggles"),
    ("[Clip on only]  OWNDAYS | SUN  Full Rim Rectangle Sunglasses", "https://x/sun-snp1012le-t-c5-sunglasses.html", "clip_on"),
    ("Black Full Rim Round OWNDAYS SNAP EUSUN202N-1S-C1 Polarized Clip On Eyeglasses", "https://x/d.html", "eyeglasses"),
])
def test_product_type(title, url, expected):
    assert M.product_type(title, url) == expected


@pytest.mark.parametrize("title,url,expected", [
    ("Light Gold Lenskart Air LA E13068 Eyeglasses", "https://x/lenskart-air-la-e13068-c6-eyeglasses.html", "Lenskart Air"),
    ("Black Lenskart LK E1 Eyeglasses", "https://x/lenskart-lk-e1.html", "Lenskart"),
    ("Silver Owndays Titanium OD E50003", "https://x/m-c3-eyeglasses.html", "OWNDAYS"),
    ("Something unknown", "https://x/zzz.html", "Other"),
])
def test_brand_of(title, url, expected):
    assert M.brand_of(title, url) == expected


# ── matching on small synthetic catalogs ─────────────────────────────────────
def _lk():
    entries = [
        {"url": "https://lk/owndays-eujd207p-3s-c1-eyeglass.html", "image_title": "Black Owndays John Dillinger EUJD207P-3S-C1 Eyeglasses"},
        {"url": "https://lk/owndays-eujd207p-3s-c3-eyeglass.html", "image_title": "Tortoise OWNDAYS EUJD207P-3S-C3 Eyeglasses"},
        {"url": "https://lk/owndays-euaf105t-2a-c1-eyeglass.html", "image_title": "Brown OWNDAYS EUAF105-2A-C1 Eyeglasses"},
        {"url": "https://lk/owndays-euaf104t-2a-c1-eyeglass.html", "image_title": "Brown OWNDAYS EUAF104T-2A-C1 Eyeglasses"},
        {"url": "https://lk/owndays-eunc201x-3s-c1-eyeglass.html", "image_title": "Black OWNDAYS EUNC201X-3S-C1 Eyeglasses"},
        {"url": "https://lk/owndays-od-e50067-c1-eyeglasses.html", "image_title": "Silver OWNDAYS Memory Metal OD E50067-C1 Eyeglasses"},
        {"url": "https://lk/owndays-a-eusnp202n-1s-c1-a-sunglasses.html", "image_title": "Black OWNDAYS SNAP EUSUN202N-1S-C1 Clip On Eyeglasses"},
        {"url": "https://lk/vincent-chase-vc-e19076-c1-eyeglasses.html", "image_title": "Black Vincent Chase VC E19076 Eyeglasses"},
    ]
    pdp = {entries[0]["url"]: {"pdp_title": entries[0]["image_title"], "price_sale": 7000.0, "currency": "INR"}}
    return M.build_listing_table("lenskart_in", entries, pdp, {"INR": 1.0, "SGD": 70.0})


def _sg():
    entries = [
        {"url": "https://od/sg/en/johndillinger-eujd207p-3s-c3-eyeframe.html", "image_title": "John Dillinger EUJD207P-3S C3 Eyeglasses"},
        {"url": "https://od/sg/en/air-euaf105t-2a-c3-eyeframe.html", "image_title": "OWNDAYS | AIR EUAF105T-2A C3 Eyeglasses"},
        {"url": "https://od/sg/en/air-euaf107t-2a-c1-eyeframe.html", "image_title": "OWNDAYS | AIR EUAF107T-2A C1 Eyeglasses"},
        {"url": "https://od/sg/en/sun-sun8024b-5s-c4-sunglasses.html", "image_title": "OWNDAYS | SUN SUN8024B-5S C4 Sunglasses"},
        {"url": "https://od/sg/en/niche-eunc201b-2a-c3-eyeglasses.html", "image_title": "NICHE EUNC201B-2A C3 Eyeglasses"},
    ]
    pdp = {entries[0]["url"]: {"pdp_title": entries[0]["image_title"], "price_sale": 100.0, "currency": "SGD"}}
    return M.build_listing_table("owndays_sg", entries, pdp, {"INR": 1.0, "SGD": 70.0})


def _jp():
    return M.build_jp_table([{"url": "https://od/jp/ja/products/SUN8024B-5S", "jp_code": "SUN8024B-5S"},
                             {"url": "https://od/jp/ja/products/gift-ticket", "jp_code": "gift-ticket"}])


def test_build_listing_table_basics():
    lk = _lk()
    assert lk["is_owndays"].sum() == 7
    assert lk.loc[0, "price_sale_inr"] == 7000.0
    assert set(lk["owndays_line"].dropna()) == {"EU global line", "OD line (Lenskart-listed, no Owndays-site code)"}


def test_model_vs_variant_matching():
    m = M.match_lenskart_to_owndays(_lk(), _sg(), _jp()).set_index("colour")
    jd = m[m["base"] == "EUJD207P"]
    # both Lenskart colourways match the model; only C3 is the same colourway as SG
    assert set(jd["sg_model_match"]) == {"EUJD207P"}
    assert dict(zip(jd.index, jd["sg_variant_match"])) == {"C1": False, "C3": True}


def test_signals_and_model_table():
    s = M.compute_signals(_lk(), _sg(), _jp())
    assert s["owndays_listings_on_lenskart"] == 7
    assert s["models_shared_lk_sg"] == 2            # EUJD207P, and EUAF105T (title dropped the "T")
    assert s["variant_matches_lk_sg"] == 1
    assert s["lenskart_owndays_od_line_models"] == 1
    assert s["median_lk_vs_sg_price_ratio_shared_models"] == 1.0   # ₹7,000 vs S$100 × 70
    assert s["lenskart_frame_brand_mix"]["Vincent Chase"] == 1


def test_fuzzy_candidates_rules():
    pairs = M.fuzzy_candidates(_lk(), _sg(), _jp())
    got = {(r["reason"], r["lk_base"], r["ref_base"]) for _, r in pairs.iterrows()}
    # same family + same model number, different suffix → review
    assert ("same_family_and_number_different_suffix", "EUNC201X", "EUNC201B") in got
    # sibling model one digit away (EUAF104T vs EUAF107T) is NOT flagged
    assert not any(r[1] == "EUAF104T" for r in got)
    # a dropped-letter typo is resolved, not flagged
    assert not any("EUAF105" in (r[1], r[2]) for r in got)
    # title/URL conflict on one listing is flagged
    assert ("title_url_code_conflict", "EUSUN202N", "EUSNP202N") in got
    assert list(pairs["pair_id"]) == [f"P{i:04d}" for i in range(len(pairs))]


def test_fuzzy_candidates_empty_has_columns():
    lk = _lk()
    lk = lk[~lk["is_owndays"]]
    pairs = M.fuzzy_candidates(lk.assign(is_owndays=False), _sg(), None)
    assert pairs.empty and "pair_id" in pairs.columns


# ── quarter-over-quarter diff ────────────────────────────────────────────────
def test_diff_listings():
    prev = _lk()
    cur = _lk()
    cur = cur[cur["base"] != "E50067"].copy()                      # removed
    cur.loc[cur["base"] == "EUJD207P", "price_ref"] = 7700.0        # +10% regular price (only C1 had a price)
    extra = M.build_listing_table("lenskart_in", [{"url": "https://lk/owndays-eunc201b-2a-c2-eyeglass.html",
                                                    "image_title": "OWNDAYS EUNC201B-2A-C2 Eyeglasses"}])
    cur = pd.concat([cur, extra], ignore_index=True)
    d = M.diff_listings(prev, cur)
    assert list(d["added"]["base"]) == ["EUNC201B"]
    assert list(d["removed"]["base"]) == ["E50067"]
    assert d["price_changed"]["pct_change"].tolist() == [10.0]


def test_listing_key_survives_slug_change():
    a = M.build_listing_table("lenskart_in", [{"url": "https://lk/old-slug-eujd207p-3s-c1-eyeglass.html",
                                               "image_title": "OWNDAYS EUJD207P-3S-C1 Eyeglasses"}])
    b = M.build_listing_table("lenskart_in", [{"url": "https://lk/new-slug-eujd207p-3s-c1-eyeglasses.html",
                                               "image_title": "OWNDAYS EUJD207P-3S-C1 Eyeglasses"}])
    assert M.listing_key(a).iloc[0] == M.listing_key(b).iloc[0]


def test_diff_signals():
    df = M.diff_signals({"a": 1, "b": 2.5, "mix": {"x": 1}}, {"a": 3, "b": None, "mix": {"x": 2}})
    assert df.set_index("metric").loc["a", "change"] == 2
    assert "mix" not in set(df["metric"])


# ── rule-based normalisation ─────────────────────────────────────────────────
@pytest.mark.parametrize("row,expected", [
    ({"frame_shape": "Wellington", "frame_material": "Resin", "frame_type": "Full Rim"}, ("square", "plastic", "full_rim")),
    ({"frame_shape": "Boston", "frame_material": "Beta Titanium", "frame_type": "Half Rim"}, ("round", "titanium", "half_rim")),
    ({"frame_shape": "Fox", "frame_material": "TR90"}, ("cat_eye", "ultem_tr90", None)),
    ({"sitemap_title": "Gunmetal Rimless Rectangle OWNDAYS OD Titanium E50134 Eyeglasses"}, ("rectangle", "titanium", "rimless")),
    ({"sitemap_title": "Silver Full Rim Cat Eye OWNDAYS Memory Metal OD E50067-C1"}, ("cat_eye", "metal", "full_rim")),
    ({"frame_shape": "Square", "sitemap_title": "Round thing"}, ("square", None, None)),   # spec beats title
])
def test_rule_normalise(row, expected):
    r = M.rule_normalise(row)
    assert (r["r_frame_shape"], r["r_material_family"], r["r_rim_type"]) == expected


def test_finalise_prefers_llm_unless_unknown():
    df = pd.DataFrame({"r_frame_shape": ["square", "round", None], "n_frame_shape": ["rectangle", "unknown", None],
                       "r_material_family": ["metal"] * 3, "r_rim_type": ["full_rim"] * 3})
    out = M.finalise_norm_columns(df)
    assert out["norm_frame_shape"].tolist()[:2] == ["rectangle", "round"]
    assert pd.isna(out["norm_frame_shape"].iloc[2])
    assert out["norm_material_family"].tolist() == ["metal"] * 3


def test_reference_price_and_deep_discount():
    entries = [{"url": "https://od/sg/en/johndillinger-jd1042b-3a-c1-eyeframe.html", "image_title": "John Dillinger JD1042B-3A C1 Eyeglasses"},
               {"url": "https://od/sg/en/johndillinger-jd2048b-2a-c1-eyeframe.html", "image_title": "John Dillinger JD2048B-2A C1 Eyeglasses"}]
    pdp = {entries[0]["url"]: {"pdp_title": "x", "price_mrp": 178.0, "price_list": 178.0, "price_sale": 12.0, "currency": "SGD"},
           entries[1]["url"]: {"pdp_title": "y", "price_mrp": 198.0, "price_list": 178.0, "price_sale": 178.0, "currency": "SGD"}}
    df = M.build_listing_table("owndays_sg", entries, pdp, {"SGD": 70.0, "INR": 1.0})
    assert df["price_ref"].tolist() == [178.0, 178.0]               # list price, not the S$12 markdown
    assert df["price_ref_inr"].tolist() == [12460.0, 12460.0]
    assert df["deep_discount"].tolist() == [True, False]
    assert df["discount_pct"].tolist() == [93.3, 0.0]


def test_material_source_tracks_title_bias():
    assert M.rule_normalise({"frame_material": "Resin"})["r_material_source"] == "spec"
    assert M.rule_normalise({"sitemap_title": "OWNDAYS OD Titanium E50134"})["r_material_source"] == "title"
    assert M.rule_normalise({"sitemap_title": "Black Full Rim Square"})["r_material_source"] is None


def test_product_type_ignores_revenue_bucket_classification():
    # live Owndays SG data: real PC eyeglasses carry classification "accessories_revenue"
    assert M.product_type("OWNDAYS PC Grey  Boston Eyeglasses", "https://od/sg/en/owndays-pc-eupc201n-1s-c1-eyeglasses.html",
                          "accessories_revenue") == "eyeglasses"
    assert M.product_type("Mystery item", "https://od/x/zz.html", "eyeframe") == "eyeglasses"     # tiebreak
    assert M.product_type("Mystery item", "https://od/x/zz.html", "accessories_revenue") == "other"
