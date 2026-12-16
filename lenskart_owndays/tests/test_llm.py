"""LLM step tests with a stub client (no network, no credentials needed)."""
import json
from types import SimpleNamespace

import anthropic
import pytest

from lenskart_owndays import llm as L


def _resp(obj, stop="end_turn"):
    return SimpleNamespace(stop_reason=stop, stop_details=None,
                           content=[SimpleNamespace(type="text", text=json.dumps(obj))])


class StubMessages:
    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def create(self, **kw):
        self.calls.append(kw)
        return self.handler(kw)


class StubClient:
    def __init__(self, handler):
        self.beta = SimpleNamespace(messages=StubMessages(handler))


def _echo_normaliser(kw):
    items = json.loads(kw["messages"][0]["content"])["items"]
    return _resp({"items": [{"key": it["key"], "collection": "John Dillinger", "product_type": "eyeglasses",
                             "frame_shape": "square", "rim_type": "full_rim", "material_family": "titanium",
                             "colour_family": "black", "gender": "unknown", "confidence": "high"} for it in items]})


ROWS = [{"url": f"https://lk/{i}.html", "site": "lenskart_in", "title": f"Black OWNDAYS EUJD20{i}P-3S-C1",
         "base": f"EUJD20{i}P", "frame_shape": float("nan")} for i in range(5)]


def test_request_shape_uses_structured_output_and_fallback():
    c = StubClient(_echo_normaliser)
    L.normalise_listings(ROWS[:1], client=c)
    kw = c.beta.messages.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["fallbacks"] == "default" and kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["output_config"]["effort"] == "low"
    sent = json.loads(kw["messages"][0]["content"])["items"][0]
    assert "frame_shape" not in sent           # NaN fields are dropped, not sent as NaN


def test_normalise_maps_keys_and_caches(tmp_path):
    cache = tmp_path / "c.json"
    c = StubClient(_echo_normaliser)
    out = L.normalise_listings(ROWS, cache_path=cache, client=c, batch_size=2)
    assert set(out) == {r["url"] for r in ROWS}
    assert out[ROWS[0]["url"]]["collection"] == "John Dillinger"
    assert len(c.beta.messages.calls) == 3                     # 2 + 2 + 1
    c2 = StubClient(lambda kw: pytest.fail("should be fully cached"))
    assert L.normalise_listings(ROWS, cache_path=cache, client=c2) == out


def test_normalise_splits_batch_on_max_tokens():
    def handler(kw):
        n = len(json.loads(kw["messages"][0]["content"])["items"])
        return _resp({}, stop="max_tokens") if n > 2 else _echo_normaliser(kw)
    c = StubClient(handler)
    out = L.normalise_listings(ROWS[:4], client=c, batch_size=4)
    assert len(out) == 4


def test_normalise_rejects_out_of_vocabulary_labels():
    def handler(kw):
        r = _echo_normaliser(kw)
        obj = json.loads(r.content[0].text)
        obj["items"][0]["frame_shape"] = "heart"            # not in the enum
        r.content[0].text = json.dumps(obj)
        return r
    assert L.normalise_listings(ROWS[:2], client=StubClient(handler)) == {}


def test_refusal_and_missing_items_are_survivable():
    out = L.normalise_listings(ROWS[:2], client=StubClient(lambda kw: _resp({}, stop="refusal")))
    assert out == {}

    def drop_one(kw):
        r = _echo_normaliser(kw)
        obj = json.loads(r.content[0].text)
        obj["items"] = obj["items"][:1]
        r.content[0].text = json.dumps(obj)
        return r
    assert len(L.normalise_listings(ROWS[:2], client=StubClient(drop_one))) == 1


def test_missing_credentials_raise_llm_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)

    def boom(kw):
        raise TypeError('"Could not resolve authentication method. Expected one of api_key, auth_token"')
    with pytest.raises(L.LLMUnavailable):
        L.normalise_listings(ROWS[:1], client=StubClient(boom))


def test_auth_error_raises_llm_unavailable():
    def boom(kw):
        req = SimpleNamespace(method="POST", url="https://api.anthropic.com/v1/messages")
        raise anthropic.AuthenticationError("bad key", response=SimpleNamespace(status_code=401, headers={}, request=req), body=None)
    with pytest.raises(L.LLMUnavailable):
        L.adjudicate_pairs([{"pair_id": "P0000", "reason": "x"}], client=StubClient(boom))


def test_adjudicate_pairs():
    def handler(kw):
        pairs = json.loads(kw["messages"][0]["content"])["pairs"]
        assert kw["output_config"]["effort"] == "medium"
        return _resp({"verdicts": [{"pair_id": p["pair_id"], "verdict": "cannot_tell", "confidence": "low",
                                    "rationale": "insufficient evidence"} for p in pairs]})
    out = L.adjudicate_pairs([{"pair_id": "P0000", "reason": "title_url_code_conflict", "lk_base": "EUSUN202N",
                               "ref_base": "EUSNP202N"}], client=StubClient(handler))
    assert out["P0000"]["verdict"] == "cannot_tell"
    assert L.adjudicate_pairs([], client=None) == {}


def _walk(schema):
    if schema.get("type") == "object":
        yield schema
        for v in schema["properties"].values():
            yield from _walk(v)
    elif schema.get("type") == "array":
        yield from _walk(schema["items"])


@pytest.mark.parametrize("schema", [L.NORMALISE_SCHEMA, L.PAIR_SCHEMA])
def test_schemas_are_strict(schema):
    for obj in _walk(schema):
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
