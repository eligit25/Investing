"""Claude vision: classify each creative by promotional intensity.

* classify_creatives(): Google creatives (one image + optional ad text / YouTube title each),
  batched 8 per request.
* extract_meta_screens(): Meta Ad Library screenshots you saved yourself. Each tall
  screenshot is cut into overlapping tiles; Claude lists every *fully visible* ad card in a
  tile (Library ID, start date, text) and classifies it in the same pass. Cards are then
  de-duplicated by Library ID across tiles and screenshots.

Structured outputs (strict JSON schema with enums) keep labels inside the taxonomy in
config.py; Pydantic re-validates. Results are cached by a hash of everything sent, so a
creative that runs for six months is paid for once.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from .config import MECHANICS, PRIMARY_CLASSES, SUBJECTS

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
PROMPT_VERSION = "v1"
AD_TYPES = ["shopping_listing", "search_text", "display_image", "video", "app_install",
            "local_store", "social_post", "other"]
MAX_IMAGE_EDGE = 1100   # px; Claude downsamples beyond ~1.15 MP anyway
TILE_HEIGHT = 1500      # Meta screenshot tiles
TILE_OVERLAP = 500      # must exceed one ad card's height so every card is whole in some tile


class LLMUnavailable(Exception):
    """No usable credentials / model. Not a RuntimeError, so per-batch handlers never swallow it."""


# ------------------------------------------------------------------ schema
class Classification(BaseModel):
    creative_id: str
    primary_class: Literal[tuple(PRIMARY_CLASSES)]  # type: ignore[valid-type]
    ad_type: Literal[tuple(AD_TYPES)]  # type: ignore[valid-type]
    mechanics: list[Literal[tuple(MECHANICS)]]  # type: ignore[valid-type]
    discount_depth_pct: int = Field(ge=0, le=100)
    membership_name: str
    subject: Literal[tuple(SUBJECTS)]  # type: ignore[valid-type]
    legibility: Literal["clear", "partial", "unreadable"]
    language: str
    headline: str
    confidence: Literal["high", "medium", "low"]


class MetaCard(Classification):
    fully_visible: bool
    library_id: str
    status: Literal["active", "inactive", "unknown"]
    started_running: str      # YYYY-MM-DD or ""
    page_name: str


def _item_schema(extra: dict | None = None) -> dict:
    props = {
        "creative_id": {"type": "string"},
        "primary_class": {"type": "string", "enum": PRIMARY_CLASSES},
        "ad_type": {"type": "string", "enum": AD_TYPES},
        "mechanics": {"type": "array", "items": {"type": "string", "enum": MECHANICS}},
        "discount_depth_pct": {"type": "integer"},
        "membership_name": {"type": "string"},
        "subject": {"type": "string", "enum": SUBJECTS},
        "legibility": {"type": "string", "enum": ["clear", "partial", "unreadable"]},
        "language": {"type": "string"},
        "headline": {"type": "string"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    }
    props.update(extra or {})
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": _item_schema()}},
    "required": ["items"], "additionalProperties": False,
}
META_EXTRA = {
    "fully_visible": {"type": "boolean"},
    "library_id": {"type": "string"},
    "status": {"type": "string", "enum": ["active", "inactive", "unknown"]},
    "started_running": {"type": "string"},
    "page_name": {"type": "string"},
}
META_SCHEMA = {
    "type": "object",
    "properties": {
        "results_count_text": {"type": "string"},
        "items": {"type": "array", "items": _item_schema(META_EXTRA)},
    },
    "required": ["results_count_text", "items"], "additionalProperties": False,
}

TAXONOMY = """\
primary_class - exactly one:
- discount_led: the main hook is a price incentive: buy-1-get-1 / free second pair; a paid
  membership that unlocks free frames or extra discounts (Lenskart Gold, Gold Max, Hustlr Club,
  or any similar club); % off or "-40%" badges; sale, was/now, flat currency off, trade-in credit
  (e.g. Owndays "下取り" 1,000 yen off - tag price_cut), seasonal fairs with a discount; free frame /
  lenses / gift with purchase; coupons, bank, card, wallet or cashback offers.
- full_price_brand: sells the product, collection, brand, technology, celebrity or design with no
  price incentive. A plain price point ("frames from Rs 999", "starting @ Rs 600") is NOT a
  discount: tag low_price_point and keep full_price_brand. The same goes for a brand's standing
  price policy, e.g. Owndays' "no extra charge for lenses / 追加料金0円" or "price includes lenses":
  that is how they always price, not a promotion.
- store_launch: a new store, store opening, "now open", grand opening or new city. Use it even if
  the opening carries an offer (tag that mechanic too).
- service_or_other: eye-test bookings, home eye check-ups, store-locator / maps ads with no offer
  and no opening, app installs with no offer, hiring, CSR, and anything unreadable.

ad_type: shopping_listing (product photo + price or discount badge generated from a product feed),
search_text, display_image, video, app_install, local_store (maps / location card), social_post
(Meta feed / story / reel), other.
mechanics: every mechanic visibly present, possibly none: bogo, membership, percent_off, price_cut,
free_item, coupon_or_cashback, urgency, low_price_point.
discount_depth_pct: largest explicit percentage off; 0 if none or not expressed as a percentage.
membership_name: e.g. "Gold Max", "Hustlr Club"; "" if none.
subject: eyeglasses, sunglasses, contact_lenses, kids, eye_test_or_service, store, app,
brand_or_campaign, other.
legibility: clear / partial / unreadable (blank, "Sorry, we're not able to show you this ad",
loading placeholders only). Unreadable ads are service_or_other with confidence low.
language: ISO code of the ad copy, e.g. en, hi, ja, th, zh.
headline: the main visible message in <= 15 words, translated to English if needed.
confidence: low when guessing from a video thumbnail or tiny text.
"""

CLASSIFY_SYSTEM = (
    "You label eyewear retail ads (Lenskart, Owndays) by promotional intensity for an equity "
    "analyst who tracks whether same-store sales growth is being bought with discounts.\n"
    "Each creative comes as an image (the ad as rendered by Google's Ads Transparency Center; "
    "grey bars around it are Google's mock-up of the page, not the ad) plus, when available, the "
    "ad's text and its YouTube video title. Use all of them; trust the text when the image is "
    "too small to read. Label only what is visible - do not assume an offer that is not shown.\n\n"
    + TAXONOMY + "\nReturn one item per creative, with the creative_id exactly as given."
)

META_SYSTEM = (
    "You read screenshots of the Meta Ad Library (facebook.com/ads/library) taken by an analyst "
    "and label each ad by promotional intensity.\n"
    "The screenshot is one tile of a longer page. List every ad card whose Library ID line AND "
    "creative are both fully inside this tile (fully_visible=true). Also list cards that are cut "
    "off, with fully_visible=false, so they can be matched to another tile. For each card read: "
    "library_id (digits after 'Library ID:'), status ('Active'/'Inactive'), started_running "
    "('Started running on ...' as YYYY-MM-DD, '' if not shown), page_name, and set creative_id to "
    "the library_id (or 'tile-N' if no ID is visible). If the page header shows a result count "
    "such as '~1,200 results', copy it into results_count_text, else ''.\n\n" + TAXONOMY
)


# ------------------------------------------------------------------ helpers
def make_client():
    try:
        import anthropic
    except ImportError as e:  # pragma: no cover
        raise LLMUnavailable("the anthropic package is not installed (pip install anthropic)") from e
    return anthropic.Anthropic()


def image_block(path: Path | str, max_edge: int = MAX_IMAGE_EDGE) -> dict:
    from PIL import Image
    im = Image.open(path).convert("RGB")
    im.thumbnail((max_edge, max_edge))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(buf.getvalue()).decode()}}


def tile_image(path: Path | str, tile_h: int = TILE_HEIGHT, overlap: int = TILE_OVERLAP) -> list:
    """Cut a tall screenshot into overlapping PIL tiles (width kept)."""
    from PIL import Image
    im = Image.open(path).convert("RGB")
    w, h = im.size
    if h <= tile_h:
        return [im]
    step = tile_h - overlap
    tiles, top = [], 0
    while True:
        bottom = min(top + tile_h, h)
        tiles.append(im.crop((0, top, w, bottom)))
        if bottom >= h:
            return tiles
        top += step


def pil_block(im, max_edge: int = 1568) -> dict:
    im = im.copy()
    im.thumbnail((max_edge, max_edge))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(buf.getvalue()).decode()}}


class JsonCache:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, k):
        return self.data.get(k)

    def put(self, k, v):
        self.data[k] = v

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False))
        tmp.replace(self.path)


def cache_key(*parts) -> str:
    h = hashlib.sha256()
    for p in (MODEL, PROMPT_VERSION) + parts:
        h.update(str(p).encode())
        h.update(b"\x00")
    return h.hexdigest()


def _call(client, system: str, content: list, schema: dict, effort: str, max_tokens: int) -> dict:
    import anthropic
    try:
        resp = client.beta.messages.create(
            model=MODEL, max_tokens=max_tokens,
            betas=[FALLBACK_BETA], fallbacks="default",
            system=system,
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": content}],
        )
    except anthropic.AuthenticationError as e:
        raise LLMUnavailable("Anthropic rejected the credentials (run `ant auth login` or check ANTHROPIC_API_KEY)") from e
    except TypeError as e:
        if "authentication method" in str(e):
            raise LLMUnavailable("no Anthropic credentials found (run `ant auth login` or set ANTHROPIC_API_KEY)") from e
        raise
    except anthropic.PermissionDeniedError as e:
        raise LLMUnavailable(f"Anthropic API permission denied: {e.message}") from e
    except anthropic.NotFoundError as e:
        raise LLMUnavailable(f"model or endpoint not available: {e.message}") from e
    if resp.stop_reason == "refusal":
        raise RuntimeError("request declined")
    if resp.stop_reason == "max_tokens":
        raise OverflowError("response hit max_tokens")
    text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
    if text is None:
        raise RuntimeError("no text block in response")
    return json.loads(text)


# ------------------------------------------------------------------ Google creatives
def creative_context(rec: dict, yt_titles: dict | None = None) -> str:
    lines = [f"creative_id: {rec['creative_id']}", f"brand: {rec.get('brand')}",
             f"shown in: {rec.get('region')}", f"format reported by Google: {rec.get('format')}"]
    titles = [t for t in ((yt_titles or {}).get(v) for v in rec.get("youtube_ids") or []) if t]
    if titles:
        lines.append("YouTube video title: " + " / ".join(titles))
    if rec.get("ad_text"):
        lines.append("ad text: " + " ".join(rec["ad_text"].split())[:800])
    return "\n".join(lines)


def classify_creatives(records: list[dict], data_dir: Path, *, client=None, yt_titles: dict | None = None,
                       batch_size: int = 8, effort: str = "low", log_fn=print) -> dict[str, dict]:
    """Return {creative_id: classification dict} for every record with an image."""
    cache = JsonCache(data_dir / "cache" / "classifications.json")
    out, todo = {}, []
    for rec in records:
        ctx = creative_context(rec, yt_titles)
        key = cache_key("google", rec.get("image_sha256"), ctx)
        hit = cache.get(key)
        if hit:
            out[rec["creative_id"]] = hit
        elif rec.get("image_path") and (data_dir / rec["image_path"]).exists():
            todo.append((rec, ctx, key))
    if not todo:
        return out
    client = client or make_client()
    log_fn(f"  classifying {len(todo)} new creatives ({len(out)} cached)")

    def run(batch):
        content = []
        for rec, ctx, _ in batch:
            content.append({"type": "text", "text": ctx})
            content.append(image_block(data_dir / rec["image_path"]))
        content.append({"type": "text", "text": f"Label these {len(batch)} creatives."})
        res = _call(client, CLASSIFY_SYSTEM, content, CLASSIFY_SCHEMA, effort, 1200 * len(batch) + 1000)
        by_id = {}
        for item in res.get("items", []):
            try:
                c = Classification(**item)
            except ValidationError:
                continue
            by_id[c.creative_id] = c.model_dump()
        return by_id

    for i in range(0, len(todo), batch_size):
        batch = todo[i:i + batch_size]
        try:
            got = run(batch)
        except OverflowError:
            got = {}
            for one in batch:
                got.update(run([one]))
        except RuntimeError as e:
            log_fn(f"  batch {i // batch_size}: {e}; retrying one by one")
            got = {}
            for one in batch:
                try:
                    got.update(run([one]))
                except RuntimeError:
                    pass
        for rec, _, key in batch:
            c = got.get(rec["creative_id"])
            if c:
                cache.put(key, c)
                out[rec["creative_id"]] = c
        cache.save()
    return out


# ------------------------------------------------------------------ Meta screenshots
def extract_meta_screens(paths: list[Path], data_dir: Path, *, client=None, effort: str = "low",
                         log_fn=print) -> tuple[list[dict], list[str]]:
    """Read saved Meta Ad Library screenshots. Returns (cards de-duplicated by library_id,
    result-count strings seen in page headers)."""
    cache = JsonCache(data_dir / "cache" / "meta_tiles.json")
    cards: dict[str, dict] = {}
    partial: dict[str, dict] = {}
    counts: list[str] = []
    for path in sorted(paths):
        raw = Path(path).read_bytes()
        for ti, tile in enumerate(tile_image(path)):
            key = cache_key("meta", hashlib.sha256(raw).hexdigest(), ti, TILE_HEIGHT, TILE_OVERLAP)
            res = cache.get(key)
            if res is None:
                client = client or make_client()
                content = [pil_block(tile), {"type": "text", "text": f"Tile {ti} of {Path(path).name}."}]
                try:
                    res = _call(client, META_SYSTEM, content, META_SCHEMA, effort, 12000)
                except OverflowError:
                    log_fn(f"  {Path(path).name} tile {ti}: too many cards for one reply; skipped")
                    continue
                cache.put(key, res)
                cache.save()
            if res.get("results_count_text"):
                counts.append(res["results_count_text"])
            for item in res.get("items", []):
                try:
                    c = MetaCard(**item).model_dump()
                except ValidationError:
                    continue
                c["screenshot"] = Path(path).name
                lid = c["library_id"].strip()
                if not lid.isdigit():
                    continue  # cannot de-duplicate a card without its ID; it will be whole in another tile
                c["creative_id"] = lid
                if c["fully_visible"]:
                    cards.setdefault(lid, c)
                else:
                    partial.setdefault(lid, c)
    for lid, c in partial.items():  # a card only ever seen cut off: keep it, flagged
        if lid not in cards:
            c["confidence"] = "low"
            cards[lid] = c
    return list(cards.values()), counts
