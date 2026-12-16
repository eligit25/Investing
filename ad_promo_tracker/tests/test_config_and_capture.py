import datetime as dt

import pytest

from ad_promo_tracker import config as C
from ad_promo_tracker import google_atc as G


def test_months_and_quarters():
    assert C.month_bounds("2026-02") == ("2026-02-01", "2026-02-28")
    assert C.month_bounds("2028-02") == ("2028-02-01", "2028-02-29")
    assert C.previous_month(dt.date(2027, 1, 2)) == "2026-12"
    assert C.iter_months("2026-11", "2027-02") == ["2026-11", "2026-12", "2027-01", "2027-02"]
    assert C.shift_month("2026-01", -1) == "2025-12"
    assert C.india_fy_quarter("2026-12") == "FY27 Q3"
    assert C.india_fy_quarter("2026-04") == "FY27 Q1"
    assert C.india_fy_quarter("2027-03") == "FY27 Q4"
    assert C.calendar_quarter("2026-11") == "2026Q4"
    with pytest.raises(ValueError):
        C.month_bounds("2026-13x")


def test_build_url():
    t = C.TARGETS_BY_NAME["lenskart_in_google"]
    assert G.build_url(t, "2026-11") == ("https://adstransparency.google.com/?region=IN&domain=lenskart.com"
                                         "&start-date=2026-11-01&end-date=2026-11-30")
    pinned = C.Target("x", "lenskart", "google", "AE", advertiser_id="AR123")
    assert G.build_url(pinned).startswith("https://adstransparency.google.com/advertiser/AR123?region=AE")
    with pytest.raises(ValueError):
        G.build_url(C.TARGETS_BY_NAME["lenskart_in_meta"])


@pytest.mark.parametrize("text,n", [("~2K ads", 2000), ("~1.5K ads", 1500), ("77 ads", 77), ("1 ad", 1),
                                    ("blah\n~700 ads\n", 700), ("No ads found", 0), ("nothing", None)])
def test_parse_count(text, n):
    assert G.parse_count(text)[0] == n


def test_card_helpers():
    assert G.parse_creative_href("/advertiser/AR117/creative/CR083?region=IN") == ("AR117", "CR083")
    assert G.parse_creative_href(None) == (None, None)
    assert G.is_blocked("https://www.google.com/sorry/index", "")
    assert G.is_blocked("https://x", "Our systems have detected unusual traffic")
    assert G.is_blocked("https://x", "", 429)
    assert not G.is_blocked("https://adstransparency.google.com/", "~2K ads")
    assert G.guess_format({"text": "videocam\nLENSKART"}) == "video"
    assert G.guess_format({"imgs": ["https://tpc.googlesyndication.com/archive/simgad/1"]}) == "image"
    assert G.guess_format({"iframes": 1}) == "html"
    assert G.advertiser_name_from_card("videocam\nLENSKART SOLUTIONS LIMITED\nVerified") == "LENSKART SOLUTIONS LIMITED"
    assert G.youtube_ids(["https://i.ytimg.com/vi/4AbpJXk9FsE/hqdefault.jpg",
                          "https://www.youtube.com/embed/4AbpJXk9FsE?x", "https://a/b.png"]) == ["4AbpJXk9FsE"]
