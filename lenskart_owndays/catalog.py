"""
Fetching and parsing for the Lenskart India / Owndays catalog tracker.

Everything here reads *public* pages only:
  * sitemaps that each site advertises in robots.txt, and
  * public product pages (PDPs) that robots.txt allows.

No private/internal APIs are called. Requests are rate-limited per host,
robots.txt rules (including `*` and `$` wildcards) are honoured, and raw
responses are cached on disk so an interrupted quarterly run can resume
without re-downloading anything.

Data sources (verified Dec-2026):
  Lenskart India   https://www.lenskart.com/products.xml        ~4.7k products
  Owndays SG       https://www.owndays.com/sg/en/products.xml   ~730 products
                   (Owndays SG runs on Lenskart's platform, so its PDPs have
                   exactly the same Next.js data layout as Lenskart's.)
  Owndays JP       https://www.owndays.com/sitemap-jp-ja.xml    ~800 /products/<MODEL>
                   (legacy platform; model code is in the URL, PDPs are ~3.7 MB
                   so JP pricing is opt-in)
  FX               https://api.frankfurter.app (ECB reference rates)
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

import requests

log = logging.getLogger(__name__)

# A descriptive, generic UA. Deliberately no personal contact details.
DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; catalog-research/0.1; quarterly public-sitemap snapshot)"

LENSKART_ROOT = "https://www.lenskart.com"
LENSKART_PRODUCTS_SITEMAP = f"{LENSKART_ROOT}/products.xml"
OWNDAYS_ROOT = "https://www.owndays.com"
OWNDAYS_SG_PRODUCTS_SITEMAP = f"{OWNDAYS_ROOT}/sg/en/products.xml"
OWNDAYS_JP_SITEMAP = f"{OWNDAYS_ROOT}/sitemap-jp-ja.xml"
FX_API = "https://api.frankfurter.app"

SM_NS = {
    "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "image": "http://www.google.com/schemas/sitemap-image/1.1",
}


class GeoRedirectError(RuntimeError):
    """Raised when lenskart.com bounces us to a non-India storefront.

    Lenskart picks the storefront from the caller's IP address (cookies do not
    override it). Run from an Indian IP to price the India catalog; the
    sitemap-level data (titles, model codes, counts) still works anywhere.
    """


class RobotsDisallowed(RuntimeError):
    pass


class AccessBlocked(RuntimeError):
    """The site refused this client (e.g. a Cloudflare 403 bot challenge).

    We deliberately do NOT try to get around this (no browser impersonation,
    no proxy rotation). Options: run from a normal residential connection, or
    save the public sitemap from a browser and pass it in as a local file.
    """


# ─────────────────────────────────────────────────────────────────────────────
# robots.txt with wildcard support
# (urllib.robotparser only does prefix matching and silently ignores `*`/`$`,
#  which matters for rules like Lenskart's `Disallow: /en-in/*`.)
# ─────────────────────────────────────────────────────────────────────────────
def _robots_rule_to_regex(path: str) -> re.Pattern:
    anchored = path.endswith("$")
    if anchored:
        path = path[:-1]
    pattern = "".join(".*" if ch == "*" else re.escape(ch) for ch in path)
    return re.compile("^" + pattern + ("$" if anchored else ""))


@dataclass
class RobotsRules:
    allow: list[tuple[str, re.Pattern]] = field(default_factory=list)
    disallow: list[tuple[str, re.Pattern]] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str, agent: str = "*") -> "RobotsRules":
        """Collect the rule group that applies to `agent` (falls back to `*`)."""
        groups: dict[str, list[tuple[str, str]]] = {}
        current_agents: list[str] = []
        last_was_agent = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            key, value = (s.strip() for s in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if not last_was_agent:
                    current_agents = []
                current_agents.append(value.lower())
                groups.setdefault(value.lower(), [])
                last_was_agent = True
            elif key in ("allow", "disallow"):
                last_was_agent = False
                for a in current_agents:
                    groups.setdefault(a, []).append((key, value))
            else:
                last_was_agent = False
        chosen = groups.get(agent.lower()) or groups.get("*", [])
        rules = cls()
        for kind, value in chosen:
            if not value:  # "Disallow:" with empty value allows everything
                continue
            (rules.allow if kind == "allow" else rules.disallow).append((value, _robots_rule_to_regex(value)))
        return rules

    def allowed(self, path: str) -> bool:
        """Longest-match wins; Allow wins ties (Google's documented semantics)."""
        best_len, best_allow = -1, True
        for value, rx in self.allow:
            if rx.match(path) and len(value) >= best_len:
                best_len, best_allow = len(value), True
        for value, rx in self.disallow:
            if rx.match(path) and len(value) > best_len:
                best_len, best_allow = len(value), False
        return best_allow


# ─────────────────────────────────────────────────────────────────────────────
# Polite HTTP session
# ─────────────────────────────────────────────────────────────────────────────
class PoliteSession:
    """requests.Session wrapper: robots.txt, per-host delay, retries, disk cache."""

    def __init__(
        self,
        cache_dir: Path | str | None = None,
        min_delay: float = 2.0,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 45.0,
        max_retries: int = 4,
    ):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": user_agent, "Accept-Language": "en-IN,en;q=0.9"})
        self.min_delay = min_delay
        self.timeout = timeout
        self.max_retries = max_retries
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, RobotsRules] = {}
        self.stats = {"network": 0, "cache": 0}

    # -- robots -------------------------------------------------------------
    def _rules_for(self, url: str) -> RobotsRules:
        p = urlparse(url)
        host = f"{p.scheme}://{p.netloc}"
        if host not in self._robots:
            # Fail closed: only a real robots.txt (or a plain 404, which by
            # convention means "no rules") lets us proceed.
            try:
                r = self.s.get(f"{host}/robots.txt", timeout=self.timeout)
            except requests.RequestException as e:
                raise AccessBlocked(f"could not read {host}/robots.txt ({e}); refusing to crawl blind") from e
            ctype = r.headers.get("content-type", "")
            looks_html = "html" in ctype.lower() or r.text.lstrip()[:15].lower().startswith(("<!doctype", "<html"))
            if r.status_code == 404:
                self._robots[host] = RobotsRules()
            elif r.status_code == 200 and not looks_html:
                self._robots[host] = RobotsRules.parse(r.text)
            else:
                raise AccessBlocked(
                    f"{host}/robots.txt returned HTTP {r.status_code} ({ctype or 'no content-type'}) - "
                    "the site is refusing this client; not crawling it"
                )
        return self._robots[host]

    def check_allowed(self, url: str) -> None:
        p = urlparse(url)
        path = p.path + (f"?{p.query}" if p.query else "")
        if "api.frankfurter.app" in p.netloc:
            return  # public JSON API, no robots
        if not self._rules_for(url).allowed(path):
            raise RobotsDisallowed(url)

    # -- cache --------------------------------------------------------------
    def _cache_path(self, url: str) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / (hashlib.sha1(url.encode()).hexdigest() + ".json")

    def get(self, url: str, use_cache: bool = True) -> tuple[str, str, int]:
        """Return (text, final_url, status). Caches only 200 responses."""
        cp = self._cache_path(url)
        if use_cache and cp and cp.exists():
            d = json.loads(cp.read_text())
            self.stats["cache"] += 1
            return d["text"], d["final_url"], d["status"]

        self.check_allowed(url)
        host = urlparse(url).netloc
        for attempt in range(self.max_retries + 1):
            wait = self.min_delay - (time.monotonic() - self._last_hit.get(host, 0))
            if wait > 0:
                time.sleep(wait)
            self._last_hit[host] = time.monotonic()
            try:
                r = self.s.get(url, timeout=self.timeout, allow_redirects=True)
            except requests.RequestException as e:
                if attempt == self.max_retries:
                    raise
                backoff = 2 ** (attempt + 1)
                log.info("network error on %s (%s); retry in %ss", url, e, backoff)
                time.sleep(backoff)
                continue
            self.stats["network"] += 1
            if r.status_code in (401, 403):
                # A refusal is an answer, not a transient error: never retry it.
                raise AccessBlocked(f"HTTP {r.status_code} from {host} for {url} (server={r.headers.get('server')})")
            if r.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                retry_after = r.headers.get("Retry-After")
                backoff = float(retry_after) if retry_after and retry_after.isdigit() else 2 ** (attempt + 2)
                log.info("HTTP %s on %s; backing off %ss", r.status_code, url, backoff)
                time.sleep(backoff)
                continue
            if r.status_code == 200 and cp:
                cp.write_text(json.dumps({"text": r.text, "final_url": r.url, "status": r.status_code}))
            return r.text, r.url, r.status_code
        raise RuntimeError(f"unreachable: {url}")


# ─────────────────────────────────────────────────────────────────────────────
# Sitemaps
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class SitemapEntry:
    url: str
    lastmod: str | None = None
    image_url: str | None = None
    image_title: str | None = None


def parse_product_sitemap(xml_text: str) -> list[SitemapEntry]:
    """Parse a <urlset> product sitemap (with optional image extension)."""
    root = ET.fromstring(xml_text.encode() if isinstance(xml_text, str) else xml_text)
    out: list[SitemapEntry] = []
    for u in root.findall("sm:url", SM_NS):
        loc = (u.findtext("sm:loc", default="", namespaces=SM_NS) or "").strip()
        if not loc:
            continue
        out.append(
            SitemapEntry(
                url=loc,
                lastmod=(u.findtext("sm:lastmod", namespaces=SM_NS) or None),
                image_url=(u.findtext("image:image/image:loc", namespaces=SM_NS) or None),
                image_title=(u.findtext("image:image/image:title", namespaces=SM_NS) or None),
            )
        )
    return out


def jp_product_codes(xml_text: str) -> list[dict]:
    """Owndays JP legacy sitemap → [{url, jp_code}] for /jp/ja/products/<CODE> pages."""
    out = []
    for e in parse_product_sitemap(xml_text):
        m = re.match(r"^https://www\.owndays\.com/jp/ja/products/([^/?#]+)$", e.url)
        if m:
            out.append({"url": e.url, "jp_code": m.group(1), "lastmod": e.lastmod})
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Product pages (Lenskart India + Owndays SG share one Next.js layout)
# ─────────────────────────────────────────────────────────────────────────────
NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
JSONLD_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S)

SPEC_FIELD_MAP = {
    "Model No.": "spec_model_no",
    "Frame Dimensions": "frame_dimensions",
    "Frame colour": "frame_colour",
    "Frame Colour": "frame_colour",
    "Temple Colour": "temple_colour",
    "Weight": "weight",
    "Frame Material": "frame_material",
    "Temple Material": "temple_material",
    "Gender": "gender",
    "Lens Height": "lens_height",
    "Height": "height",
    "Frame Width": "frame_width",
    "Frame Size": "frame_size",
    "Brand Name": "spec_brand",
    "Product Type": "product_type",
    "Frame Type": "frame_type",
    "Frame Shape": "frame_shape",
    "Collection": "collection",
    "Sub Brand": "sub_brand",
}


def _jsonld_blocks(html: str) -> list[Any]:
    out = []
    for raw in JSONLD_RE.findall(html):
        try:
            out.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return out


def _num(x: Any) -> float | None:
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse_dimensions(dim: str | None) -> dict:
    """'56-18-145-43-43' → lens width, bridge, temple length (mm)."""
    out = {"lens_width_mm": None, "bridge_mm": None, "temple_mm": None}
    if not dim:
        return out
    nums = re.findall(r"\d+(?:\.\d+)?", dim)
    for key, val in zip(("lens_width_mm", "bridge_mm", "temple_mm"), nums):
        out[key] = float(val)
    return out


def parse_platform_pdp(html: str) -> dict | None:
    """Extract one product record from a Lenskart-platform PDP.

    Primary source: __NEXT_DATA__ → props.pageProps.data.productDetailData.result[*].data
    (the widget with type "details", else any widget carrying `specifications`).
    Fallback: schema.org Product JSON-LD (name / model / price / availability).
    Returns None if the page holds no product (e.g. a 404 template).
    """
    rec: dict[str, Any] = {}
    m = NEXT_DATA_RE.search(html)
    if m:
        try:
            nd = json.loads(m.group(1))
            data = nd.get("props", {}).get("pageProps", {}).get("data", {}) or {}
            page_id = data.get("id")
            results = (data.get("productDetailData") or {}).get("result") or []
            widgets = [r for r in results if isinstance(r, dict) and isinstance(r.get("data"), dict)]
            cands = [w["data"] for w in widgets if "specifications" in w["data"]]
            details = next((w["data"] for w in widgets if w.get("type") == "details" and "specifications" in w["data"]), None)
            pd_ = details or (cands[0] if cands else None)
            if pd_ is not None:
                rec["product_id"] = pd_.get("id", page_id)
                rec["pdp_title"] = pd_.get("title")
                rec["brand"] = pd_.get("brandName_en") or pd_.get("brandName")
                rec["model_name"] = pd_.get("modelName")
                rec["classification"] = pd_.get("classification")
                qty = pd_.get("qty")
                rec["in_stock"] = (qty > 0) if isinstance(qty, (int, float)) else None
                for p in pd_.get("prices") or []:
                    name = (p.get("name") or "").lower()
                    key = {"market price": "price_mrp", "lenskart price": "price_list", "sales price": "price_sale"}.get(name)
                    if key:
                        rec[key] = _num(p.get("price"))
                        rec["currency"] = p.get("currencyCode")
                for group in pd_.get("specifications") or []:
                    for item in group.get("items") or []:
                        label = item.get("name_en") or item.get("name")
                        col = SPEC_FIELD_MAP.get(label)
                        if col and col not in rec:
                            rec[col] = item.get("value_en") or item.get("value")
            seo = ((data.get("productDetailData") or {}).get("meta") or {}).get("seo") or {}
            rec.setdefault("platform_sku", seo.get("sku"))
        except (json.JSONDecodeError, AttributeError, TypeError) as e:
            log.debug("__NEXT_DATA__ parse failed: %s", e)

    for block in _jsonld_blocks(html):
        items = block if isinstance(block, list) else [block]
        for b in items:
            if not isinstance(b, dict) or b.get("@type") != "Product":
                continue
            offers = b.get("offers") or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            rec.setdefault("pdp_title", b.get("name"))
            rec.setdefault("model_name", b.get("model"))
            brand = b.get("brand")
            rec.setdefault("brand", brand.get("name") if isinstance(brand, dict) else brand)
            rec.setdefault("platform_sku", b.get("sku"))
            if rec.get("price_sale") is None and offers.get("price") is not None:
                rec["price_sale"] = _num(offers.get("price"))
                rec["currency"] = offers.get("priceCurrency")
            avail = str(offers.get("availability") or "")
            if rec.get("in_stock") is None and avail:
                rec["in_stock"] = avail.endswith("InStock")
            if not rec.get("product_id") and b.get("mpn"):
                rec["product_id"] = b.get("mpn")

    if not rec.get("pdp_title") and rec.get("price_sale") is None:
        return None
    rec.update(parse_dimensions(rec.get("frame_dimensions")))
    w = rec.get("weight")
    rec["weight_g"] = _num(re.sub(r"[^\d.]", "", w)) if isinstance(w, str) and re.search(r"\d", w) else None
    return rec


def parse_jp_pdp(html: str) -> list[dict]:
    """Owndays JP legacy PDP → one row per colour variant from JSON-LD ProductGroup."""
    rows = []
    for block in _jsonld_blocks(html):
        items = block if isinstance(block, list) else [block]
        for b in items:
            if not isinstance(b, dict) or b.get("@type") != "ProductGroup":
                continue
            brand = b.get("brand")
            for v in b.get("hasVariant") or []:
                offers = v.get("offers") or {}
                if isinstance(offers, list):
                    offers = offers[0] if offers else {}
                rows.append({
                    "jp_group": b.get("productGroupID"),
                    "brand": brand.get("name") if isinstance(brand, dict) else brand,
                    "material_ja": b.get("material"),
                    "mpn": v.get("mpn"),
                    "variant_name": v.get("name"),
                    "colour_ja": v.get("color"),
                    "price_sale": _num(offers.get("price")),
                    "currency": offers.get("priceCurrency"),
                    "in_stock": str(offers.get("availability", "")).endswith("InStock") if offers.get("availability") else None,
                })
    return rows


def is_geo_redirected(requested_url: str, final_url: str) -> bool:
    """True when a root-level lenskart.com URL landed on a /xx-yy/ locale storefront."""
    req, fin = urlparse(requested_url), urlparse(final_url)
    if "lenskart.com" not in fin.netloc:
        return False
    req_locale = re.match(r"^/[a-z]{2}-[a-z]{2}/", req.path)
    fin_locale = re.match(r"^/[a-z]{2}-[a-z]{2}/", fin.path)
    return bool(fin_locale) and not req_locale


# ─────────────────────────────────────────────────────────────────────────────
# FX (ECB reference rates via frankfurter.app; supports historical dates)
# ─────────────────────────────────────────────────────────────────────────────
def fetch_fx_to_inr(session: PoliteSession, currencies: Iterable[str], on_date: str | None = None) -> dict[str, float]:
    """Return {CCY: INR per 1 unit of CCY}. `on_date` = 'YYYY-MM-DD' or None for latest."""
    ccys = sorted({c for c in currencies if c and c != "INR"})
    if not ccys:
        return {"INR": 1.0}
    url = f"{FX_API}/{on_date or 'latest'}?from=INR&to={','.join(ccys)}"
    text, _, status = session.get(url, use_cache=on_date is not None)
    if status != 200:
        raise RuntimeError(f"FX fetch failed ({status}) for {url}")
    rates = json.loads(text)["rates"]  # units of CCY per 1 INR
    out = {c: round(1.0 / float(r), 6) for c, r in rates.items()}
    out["INR"] = 1.0
    return out


def entry_dicts(entries: list[SitemapEntry]) -> list[dict]:
    return [asdict(e) for e in entries]
