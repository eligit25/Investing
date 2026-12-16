import json

import pytest

from lenskart_owndays import catalog as C

LENSKART_STYLE_ROBOTS = """
User-agent: *
Disallow: /cart
Disallow: /search
Disallow: /en-in/*

Disallow: *.html/?ditto_*
Disallow: /*/1000$

User-agent: Googlebot
Disallow: /admin

User-agent: Teleport

Disallow: /
"""


@pytest.mark.parametrize("path,allowed", [
    ("/owndays-od-e50134-c1-eyeglasses.html", True),
    ("/products.xml", True),
    ("/en-in/anything.html", False),        # wildcard rule (urllib.robotparser gets this wrong)
    ("/search", False),
    ("/searchresults", False),               # prefix semantics
    ("/x/1000", False),                      # $ anchor
    ("/x/1000/y", True),
    ("/a.html/?ditto_1", False),             # leading-* rule with query string
    ("/cart", False),
])
def test_robots_wildcards(path, allowed):
    assert C.RobotsRules.parse(LENSKART_STYLE_ROBOTS).allowed(path) is allowed


def test_robots_agent_specific_group_and_allow_precedence():
    txt = "User-agent: *\nDisallow: /p/\nAllow: /p/public\n\nUser-agent: special\nDisallow: /\n"
    r = C.RobotsRules.parse(txt)
    assert r.allowed("/p/public/x") and not r.allowed("/p/private")
    assert not C.RobotsRules.parse(txt, agent="special").allowed("/anything")
    assert C.RobotsRules.parse("").allowed("/anything")


def test_parse_product_sitemap(sitemap_xml):
    entries = C.parse_product_sitemap(sitemap_xml)
    assert len(entries) == 2
    assert entries[0].image_title.startswith("Black Full Rim Square Owndays")
    assert entries[0].lastmod.startswith("2026-12-15")
    assert entries[1].image_title is None


def test_jp_product_codes():
    xml = """<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
    <url><loc>https://www.owndays.com/jp/ja/products/KM1141T-1S</loc></url>
    <url><loc>https://www.owndays.com/jp/ja/shops/123</loc></url></urlset>"""
    assert C.jp_product_codes(xml) == [{"url": "https://www.owndays.com/jp/ja/products/KM1141T-1S",
                                        "jp_code": "KM1141T-1S", "lastmod": None}]


def test_parse_platform_pdp_prefers_details_widget(platform_pdp_html):
    r = C.parse_platform_pdp(platform_pdp_html)
    assert r["product_id"] == 242395
    assert r["model_name"] == "SUN8024B-5S"
    # the details widget's prices, not the gallery widget's decoy price
    assert (r["price_mrp"], r["price_list"], r["price_sale"], r["currency"]) == (198, 178, 168, "SGD")
    assert r["frame_shape"] == "Fox" and r["frame_type"] == "Full Rim" and r["gender"] == "Women"
    assert (r["lens_width_mm"], r["bridge_mm"], r["temple_mm"]) == (56, 18, 145)
    assert r["weight_g"] == 37.5 and r["in_stock"] is True
    assert r["platform_sku"] == "sun:owndays-sun-sun8024b-5s-c4-sunglasses"


def test_parse_platform_pdp_jsonld_fallback(jsonld_only_html):
    r = C.parse_platform_pdp(jsonld_only_html)
    assert r["price_sale"] == 4500 and r["currency"] == "INR"
    assert r["in_stock"] is False and r["brand"] == "John Jacobs" and r["product_id"] == "136659"


def test_parse_platform_pdp_not_a_product():
    assert C.parse_platform_pdp("<html><body>404 page</body></html>") is None


def test_parse_jp_pdp(jp_pdp_html):
    rows = C.parse_jp_pdp(jp_pdp_html)
    assert [r["mpn"] for r in rows] == ["KM1141T-1S-C1", "KM1141T-1S-C2"]
    assert rows[0]["price_sale"] == 18800 and rows[0]["currency"] == "JPY"
    assert rows[1]["in_stock"] is False


@pytest.mark.parametrize("req,final,expected", [
    ("https://www.lenskart.com/a.html", "https://www.lenskart.com/en-us/a.html", True),
    ("https://www.lenskart.com/a.html", "https://www.lenskart.com/a.html", False),
    ("https://www.lenskart.com/en-ae/a.html", "https://www.lenskart.com/en-ae/a.html", False),
    ("https://www.owndays.com/in/en/", "https://www.owndays.com/sg/en/", False),
])
def test_geo_redirect(req, final, expected):
    assert C.is_geo_redirected(req, final) is expected


def test_parse_dimensions_partial():
    assert C.parse_dimensions("50-21") == {"lens_width_mm": 50.0, "bridge_mm": 21.0, "temple_mm": None}
    assert C.parse_dimensions(None)["lens_width_mm"] is None


# ── PoliteSession behaviour with a fake transport ────────────────────────────
class FakeResp:
    def __init__(self, status=200, text="", ctype="text/plain", url="", headers=None):
        self.status_code, self.text, self.url = status, text, url
        self.headers = {"content-type": ctype, **(headers or {})}

    @property
    def ok(self):
        return self.status_code < 400


class FakeHTTP:
    def __init__(self, routes):
        self.routes, self.calls, self.headers = routes, [], {}

    def get(self, url, **kw):
        self.calls.append(url)
        r = self.routes[url]
        r = r.pop(0) if isinstance(r, list) else r
        r.url = r.url or url
        return r


def _session(routes, tmp_path=None):
    s = C.PoliteSession(cache_dir=tmp_path, min_delay=0)
    s.s = FakeHTTP(routes)
    return s


def test_session_fails_closed_on_html_robots():
    s = _session({"https://x.test/robots.txt": FakeResp(403, "<!DOCTYPE html>challenge", "text/html")})
    with pytest.raises(C.AccessBlocked):
        s.get("https://x.test/products.xml")


def test_session_missing_robots_means_allow_all():
    s = _session({"https://x.test/robots.txt": FakeResp(404, "nf", "text/html"),
                  "https://x.test/p": FakeResp(200, "ok")})
    assert s.get("https://x.test/p")[0] == "ok"


def test_session_respects_robots_disallow():
    s = _session({"https://x.test/robots.txt": FakeResp(200, "User-agent: *\nDisallow: /cart\n")})
    with pytest.raises(C.RobotsDisallowed):
        s.get("https://x.test/cart")


def test_session_never_retries_403(monkeypatch):
    monkeypatch.setattr(C.time, "sleep", lambda *_: None)
    s = _session({"https://x.test/robots.txt": FakeResp(200, ""),
                  "https://x.test/p": FakeResp(403, "blocked", "text/html", headers={"server": "cloudflare"})})
    with pytest.raises(C.AccessBlocked):
        s.get("https://x.test/p")
    assert s.s.calls.count("https://x.test/p") == 1


def test_session_retries_429_then_caches(monkeypatch, tmp_path):
    monkeypatch.setattr(C.time, "sleep", lambda *_: None)
    s = _session({"https://x.test/robots.txt": FakeResp(200, ""),
                  "https://x.test/p": [FakeResp(429, "slow down", headers={"Retry-After": "1"}), FakeResp(200, "body")]},
                 tmp_path)
    assert s.get("https://x.test/p")[0] == "body"
    assert s.get("https://x.test/p")[0] == "body"           # second read comes from disk cache
    assert s.s.calls.count("https://x.test/p") == 2 and s.stats["cache"] == 1


def test_fx_inversion(monkeypatch):
    s = _session({})
    monkeypatch.setattr(s, "get", lambda url, use_cache=True: (json.dumps({"rates": {"SGD": 0.0125, "JPY": 2.0}}), url, 200))
    fx = C.fetch_fx_to_inr(s, ["SGD", "JPY", None, "INR"])
    assert fx == {"SGD": 80.0, "JPY": 0.5, "INR": 1.0}
