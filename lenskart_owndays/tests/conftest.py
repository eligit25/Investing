import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def _next_data_page(data: dict) -> str:
    nd = {"props": {"pageProps": {"data": data}}, "page": "/[...slug]"}
    return f'<html><head></head><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(nd)}</script></body></html>'


@pytest.fixture
def platform_pdp_html():
    """Synthetic PDP with the same layout as lenskart.com / owndays.com/sg pages."""
    details = {
        "id": 242395,
        "title": "OWNDAYS | SUN SUN8024B-5S C4 sunglasses",
        "brandName": "OWNDAYS | SUN",
        "modelName": "SUN8024B-5S",
        "classification": "sunglasses",
        "qty": 4,
        "prices": [
            {"name": "Market Price", "currencyCode": "SGD", "price": 198},
            {"name": "Lenskart Price", "currencyCode": "SGD", "price": 178},
            {"name": "Sales Price", "currencyCode": "SGD", "price": 168},
        ],
        "specifications": [
            {"name": "general", "items": [
                {"name": "Model No.", "name_en": "Model No.", "value": "SUN8024B-5S", "value_en": "SUN8024B-5S"},
                {"name": "Frame Dimensions", "name_en": "Frame Dimensions", "value": "56-18-145-43-43", "value_en": "56-18-145-43-43"},
                {"name": "Frame colour", "name_en": "Frame colour", "value": "Clear Brown", "value_en": "Clear Brown"},
                {"name": "Weight", "name_en": "Weight", "value": "37.5 gm", "value_en": "37.5 gm"},
                {"name": "Frame Material", "name_en": "Frame Material", "value": "Plastic", "value_en": "Plastic"},
                {"name": "Gender", "name_en": "Gender", "value": "Women", "value_en": "Women"},
            ]},
            {"name": "technical", "items": [
                {"name": "Frame Type", "name_en": "Frame Type", "value": "Full Rim", "value_en": "Full Rim"},
                {"name": "Frame Shape", "name_en": "Frame Shape", "value": "Fox", "value_en": "Fox"},
            ]},
        ],
    }
    gallery = dict(details, prices=[{"name": "Sales Price", "currencyCode": "SGD", "price": 1}])
    gallery.pop("specifications")
    data = {
        "id": "242395",
        "productDetailData": {
            "result": [
                {"type": "breadcrumb", "data": None},
                {"type": "gallery", "data": gallery},
                {"type": "details", "data": details},
            ],
            "meta": {"seo": {"sku": "sun:owndays-sun-sun8024b-5s-c4-sunglasses"}},
        },
    }
    jsonld = {"@context": "https://schema.org/", "@type": "Product", "name": "OWNDAYS | SUN SUN8024B-5S",
              "model": "SUN8024B-5S", "offers": {"@type": "Offer", "priceCurrency": "SGD", "price": "168",
                                                  "availability": "https://schema.org/InStock"}}
    return _next_data_page(data).replace(
        "<head></head>", f'<head><script type="application/ld+json">{json.dumps(jsonld)}</script></head>')


@pytest.fixture
def jsonld_only_html():
    jsonld = {"@context": "https://schema.org/", "@type": "Product", "name": "John Jacobs JJ E12834AF",
              "model": "JJ E12834AF", "mpn": "136659", "brand": {"@type": "Brand", "name": "John Jacobs"},
              "offers": {"@type": "Offer", "priceCurrency": "INR", "price": "4,500",
                         "availability": "https://schema.org/OutOfStock"}}
    return f'<html><head><script type="application/ld+json">{json.dumps(jsonld)}</script></head><body></body></html>'


@pytest.fixture
def jp_pdp_html():
    group = {
        "@context": "https://schema.org/", "@type": "ProductGroup", "productGroupID": "KM1141T-1S",
        "brand": {"@type": "Brand", "name": "K.moriyama"}, "material": "チタニウム",
        "hasVariant": [
            {"@type": "Product", "mpn": "KM1141T-1S-C1", "name": "KM1141T-1S C1", "color": "ダークグレー",
             "offers": {"@type": "Offer", "price": 18800, "priceCurrency": "JPY", "availability": "https://schema.org/InStock"}},
            {"@type": "Product", "mpn": "KM1141T-1S-C2", "name": "KM1141T-1S C2", "color": "ネイビー",
             "offers": {"@type": "Offer", "price": 18800, "priceCurrency": "JPY", "availability": "https://schema.org/OutOfStock"}},
        ],
    }
    return f'<html><head><script type="application/ld+json">{json.dumps(group, ensure_ascii=False)}</script></head></html>'


SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
  <url><loc>https://www.lenskart.com/owndays-eujd207p-3s-c1-eyeglass.html</loc><lastmod>2026-12-15T21:00:08+00:00</lastmod>
    <image:image><image:loc>https://static5.lenskart.com/x.png</image:loc>
    <image:title>Black Full Rim Square Owndays John Dillinger EUJD207P-3S-C1 Eyeglasses</image:title></image:image></url>
  <url><loc>https://www.lenskart.com/vincent-chase-vc-e19076-black-gold-eyeglasses.html</loc></url>
</urlset>"""


@pytest.fixture
def sitemap_xml():
    return SITEMAP_XML
