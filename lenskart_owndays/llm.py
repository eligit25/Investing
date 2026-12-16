"""
Claude-powered normalisation and (narrow) match adjudication.

Two jobs, both optional — the pipeline runs fully without them:

1. normalise_listings(): map each listing's free-text title + scraped specs
   onto ONE controlled vocabulary (collection, shape, rim, material, colour,
   gender) so Lenskart's and Owndays' differently-worded catalogs can be
   compared like-for-like ("Fox" vs "Cat Eye", "OD TITANIUM" vs "Titanium").

2. adjudicate_pairs(): give a second opinion on the handful of ambiguous cases
   matching.fuzzy_candidates() surfaces (title/URL code conflicts; same
   family + number with different suffix letters). The verdict is stored
   NEXT TO the deterministic result — it never overwrites a code match.

Design notes
  * Structured outputs (JSON schema with enums) + Pydantic validation: the
    model cannot invent new labels, and malformed batches are rejected.
  * Results are cached by a hash of each item's input, so a quarterly re-run
    only pays for new or changed listings.
  * Only public catalog text (titles/specs) is sent to the API.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# ─────────────────────────────────────────────────────────────────────────────
# Controlled vocabulary
# ─────────────────────────────────────────────────────────────────────────────
ProductType = Literal["eyeglasses", "sunglasses", "clip_on", "other"]
Shape = Literal["rectangle", "square", "round", "oval", "cat_eye", "aviator", "geometric",
                "wayfarer", "butterfly", "browline", "other", "unknown"]
Rim = Literal["full_rim", "half_rim", "rimless", "unknown"]
Material = Literal["titanium", "metal", "acetate", "plastic", "ultem_tr90", "mixed", "unknown"]
Colour = Literal["black", "grey_gunmetal", "silver", "gold", "rose_gold", "brown_tortoise",
                 "clear_transparent", "blue", "green", "red_pink", "purple", "multi", "other", "unknown"]
Gender = Literal["men", "women", "unisex", "kids", "unknown"]
Confidence = Literal["high", "medium", "low"]
Verdict = Literal["same_model", "different_model", "cannot_tell"]


class NormalisedItem(BaseModel):
    key: str
    collection: str
    product_type: ProductType
    frame_shape: Shape
    rim_type: Rim
    material_family: Material
    colour_family: Colour
    gender: Gender
    confidence: Confidence


class NormalisedBatch(BaseModel):
    items: list[NormalisedItem]


class PairVerdict(BaseModel):
    pair_id: str
    verdict: Verdict
    confidence: Confidence
    rationale: str


class PairBatch(BaseModel):
    verdicts: list[PairVerdict]


def _enum(lit) -> list[str]:
    return list(lit.__args__)


def _strict(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or list(props), "additionalProperties": False}


NORMALISE_SCHEMA = _strict({
    "items": {"type": "array", "items": _strict({
        "key": {"type": "string"},
        "collection": {"type": "string"},
        "product_type": {"type": "string", "enum": _enum(ProductType)},
        "frame_shape": {"type": "string", "enum": _enum(Shape)},
        "rim_type": {"type": "string", "enum": _enum(Rim)},
        "material_family": {"type": "string", "enum": _enum(Material)},
        "colour_family": {"type": "string", "enum": _enum(Colour)},
        "gender": {"type": "string", "enum": _enum(Gender)},
        "confidence": {"type": "string", "enum": _enum(Confidence)},
    })},
})

PAIR_SCHEMA = _strict({
    "verdicts": {"type": "array", "items": _strict({
        "pair_id": {"type": "string"},
        "verdict": {"type": "string", "enum": _enum(Verdict)},
        "confidence": {"type": "string", "enum": _enum(Confidence)},
        "rationale": {"type": "string"},
    })},
})

NORMALISE_SYSTEM = """You normalise eyewear catalog listings from two retailers (Lenskart India and OWNDAYS) into one controlled vocabulary so their assortments can be compared.

For every input item return exactly one output item with the same `key`.

Fields:
- collection: the OWNDAYS sub-brand / product line, in canonical Title Case. Known lines include: John Dillinger, Graph Belle, Air Fit, Air Ultem, K.moriyama, NICHE, Junni, lillybell, Memory Metal, OD Titanium, TR Motion, OWNDAYS PC, OWNDAYS SNAP, OWNDAYS SUN, Essential, Back in Black, Harry Potter, Disney. Spell a known line exactly as listed. If the line is not stated or clearly implied by the text, return "Unspecified" - do not guess from the model code alone.
- product_type: clip_on only for clip-on / snap sunglass attachments.
- frame_shape: Lenskart's "Fox" and "Cat Eye" both map to cat_eye; "Hexagonal"/"Geometric" to geometric; "Boston"/"Panto" to round; OWNDAYS' "Wellington" to square.
- rim_type, material_family: use specs when given, else the title. "Memory Metal", "Stainless Steel" and other metals map to metal; "Beta Titanium"/"Titanium" to titanium; "TR90"/"Ultem" to ultem_tr90; OWNDAYS' "Resin" to plastic.
- colour_family: the dominant FRAME colour (first colour word in a Lenskart title is the frame front). Gunmetal → grey_gunmetal; tortoise/havana → brown_tortoise; two clearly different dominant colours → multi.
- gender: only from explicit specs or wording; otherwise unknown.
- confidence: low whenever you had to infer more than one field without direct evidence.

Use "unknown" rather than guessing. Never add, drop, or rename keys."""

ADJUDICATE_SYSTEM = """You review possible catalog matches between Lenskart India listings of OWNDAYS frames and OWNDAYS' own catalog. A deterministic matcher has already matched identical model codes; you only see ambiguous leftovers.

How OWNDAYS model codes work: <collection letters><model number><material letter>-<series>, colour as C1..C4. Examples: EUJD207P-3S C1 (John Dillinger), SNP1018LE-N (SNAP). Model numbers are reused across collections, and siblings differ by one digit, so near-identical codes are often DIFFERENT frames. Different suffix letters on the same family+number (SNP1018LE vs SNP1018N) usually mean different materials/variants of a related design, i.e. different models.

For each pair decide:
- same_model: the two strings denote the same frame model (e.g. one side has an obvious typo or data-entry error).
- different_model: they denote different models.
- cannot_tell: the evidence does not settle it.

For a `title_url_code_conflict`, both codes come from the SAME Lenskart listing (its title vs its URL); say same_model if they plausibly denote one frame and name which code looks correct in the rationale.
Keep rationale to one sentence citing the specific evidence. Prefer cannot_tell over a low-evidence guess."""


# ─────────────────────────────────────────────────────────────────────────────
# Cache
# ─────────────────────────────────────────────────────────────────────────────
class JsonCache:
    def __init__(self, path: Path | str | None):
        self.path = Path(path) if path else None
        self.data: dict[str, Any] = {}
        if self.path and self.path.exists():
            self.data = json.loads(self.path.read_text())

    @staticmethod
    def key(obj: Any, namespace: str) -> str:
        blob = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
        return namespace + ":" + hashlib.sha256(blob.encode()).hexdigest()[:24]

    def get(self, k: str):
        return self.data.get(k)

    def put(self, k: str, v: Any) -> None:
        self.data[k] = v

    def save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1, ensure_ascii=False, sort_keys=True))


# ─────────────────────────────────────────────────────────────────────────────
# API plumbing
# ─────────────────────────────────────────────────────────────────────────────
class LLMUnavailable(Exception):
    """No usable credentials/model. Deliberately NOT a RuntimeError, so the
    per-batch error handlers below never swallow it: the whole step stops."""


def make_client():
    """Return an Anthropic client, or raise LLMUnavailable with a helpful reason."""
    try:
        import anthropic
    except ImportError as e:
        raise LLMUnavailable("the `anthropic` package is not installed (pip install anthropic)") from e
    return anthropic.Anthropic()


def _structured_call(client, system: str, payload: Any, schema: dict, effort: str, max_tokens: int = 16000) -> dict:
    """One structured-output request. Returns the parsed JSON object.

    Uses the server-side refusal fallback so a rare classifier decline is
    retried on a fallback model inside the same call.
    """
    import anthropic

    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            system=system,
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        )
    except anthropic.AuthenticationError as e:
        raise LLMUnavailable("Anthropic rejected the credentials (run `ant auth login` or check ANTHROPIC_API_KEY)") from e
    except TypeError as e:
        # The SDK raises TypeError while building headers when no credential exists at all.
        if "authentication method" in str(e):
            raise LLMUnavailable("no Anthropic credentials found (run `ant auth login` or set ANTHROPIC_API_KEY)") from e
        raise
    except anthropic.PermissionDeniedError as e:
        raise LLMUnavailable(f"Anthropic API permission denied: {e.message}") from e
    except anthropic.NotFoundError as e:
        raise LLMUnavailable(f"model or endpoint not available: {e.message}") from e

    if resp.stop_reason == "refusal":
        cat = getattr(getattr(resp, "stop_details", None), "category", None)
        raise RuntimeError(f"request declined (category={cat})")
    if resp.stop_reason == "max_tokens":
        raise OverflowError("response hit max_tokens")
    text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
    if text is None:
        raise RuntimeError("no text block in response")
    return json.loads(text)


def _batches(seq: list, n: int):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# ─────────────────────────────────────────────────────────────────────────────
# Public functions
# ─────────────────────────────────────────────────────────────────────────────
NORMALISE_FIELDS = ["site", "title", "sitemap_title", "brand_norm", "base", "colour", "product_type",
                    "frame_shape", "frame_type", "frame_material", "temple_material", "frame_colour",
                    "gender", "collection", "url"]


def listing_payload(row: dict) -> dict:
    """The subset of a listing sent for normalisation (public catalog text only)."""
    out = {}
    for f in NORMALISE_FIELDS:
        v = row.get(f)
        if v is None or (isinstance(v, float) and v != v):  # drop None/NaN
            continue
        out[f] = v
    return out


def normalise_listings(rows: list[dict], cache_path: Path | str | None = None, client=None,
                       batch_size: int = 40, effort: str = "low") -> dict[str, dict]:
    """Return {url: normalised attributes} for the given listing rows.

    Rows are listing dicts from matching.build_listing_table(); `url` is the key.
    Cached items are not re-sent. Raises LLMUnavailable if no credentials.
    """
    cache = JsonCache(cache_path)
    results: dict[str, dict] = {}
    todo: list[tuple[str, dict, str]] = []
    for r in rows:
        payload = listing_payload(r)
        ck = JsonCache.key(payload, "norm")
        hit = cache.get(ck)
        if hit:
            results[r["url"]] = hit
        else:
            todo.append((r["url"], payload, ck))
    log.info("normalise: %d cached, %d to send", len(results), len(todo))
    if not todo:
        return results
    client = client or make_client()

    def run(batch):
        items = [{"key": f"i{i}", **payload} for i, (_, payload, _) in enumerate(batch)]
        try:
            raw = _structured_call(client, NORMALISE_SYSTEM, {"items": items}, NORMALISE_SCHEMA, effort)
            parsed = NormalisedBatch.model_validate(raw)
        except OverflowError:
            if len(batch) == 1:
                raise
            mid = len(batch) // 2
            run(batch[:mid]); run(batch[mid:])
            return
        except (ValidationError, json.JSONDecodeError, RuntimeError) as e:
            log.warning("normalise batch of %d failed (%s); leaving those items unnormalised", len(batch), e)
            return
        by_key = {it.key: it for it in parsed.items}
        for i, (url, _, ck) in enumerate(batch):
            it = by_key.get(f"i{i}")
            if it is None:
                log.warning("model omitted item for %s", url)
                continue
            d = it.model_dump(exclude={"key"})
            results[url] = d
            cache.put(ck, d)
        cache.save()

    try:
        for b in _batches(todo, batch_size):
            run(b)
    finally:
        cache.save()
    return results


def adjudicate_pairs(pairs: list[dict], cache_path: Path | str | None = None, client=None,
                     effort: str = "medium") -> dict[str, dict]:
    """Return {pair_id: {verdict, confidence, rationale}} for fuzzy_candidates() rows."""
    if not pairs:
        return {}
    cache = JsonCache(cache_path)
    fields = ["reason", "lk_base", "lk_title", "ref_base", "ref_title", "ref_site"]
    results, todo = {}, []
    for p in pairs:
        payload = {f: p.get(f) for f in fields}
        ck = JsonCache.key(payload, "pair")
        hit = cache.get(ck)
        if hit:
            results[p["pair_id"]] = hit
        else:
            todo.append((p["pair_id"], payload, ck))
    if not todo:
        return results
    client = client or make_client()
    for batch in _batches(todo, 25):
        req = {"pairs": [{"pair_id": pid, **payload} for pid, payload, _ in batch]}
        try:
            parsed = PairBatch.model_validate(_structured_call(client, ADJUDICATE_SYSTEM, req, PAIR_SCHEMA, effort))
        except (ValidationError, json.JSONDecodeError, RuntimeError, OverflowError) as e:
            log.warning("adjudication batch failed (%s)", e)
            continue
        got = {v.pair_id: v for v in parsed.verdicts}
        for pid, _, ck in batch:
            if pid in got:
                d = got[pid].model_dump(exclude={"pair_id"})
                results[pid] = d
                cache.put(ck, d)
    cache.save()
    return results


def credentials_hint() -> str:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "credentials found in environment"
    return "no ANTHROPIC_API_KEY in environment (an `ant auth login` profile also works)"
