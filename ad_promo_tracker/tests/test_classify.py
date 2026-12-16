import json

import pytest

from ad_promo_tracker import classify as K
from .conftest import label, make_image


def _recs(data_dir, ids):
    out = []
    for i in ids:
        p = make_image(data_dir / "creatives" / "google" / f"{i}.png")
        out.append({"creative_id": i, "brand": "lenskart", "region": "IN", "format": "image",
                    "image_path": str(p.relative_to(data_dir)), "image_sha256": i,
                    "youtube_ids": ["vid1"], "ad_text": "Buy 1 Get 1"})
    return out


def test_classify_batches_and_caches(data_dir, stub_client):
    recs = _recs(data_dir, [f"CR{i}" for i in range(11)])
    client, msgs = stub_client()
    out = K.classify_creatives(recs, data_dir, client=client, yt_titles={"vid1": "Hustlr Club"}, log_fn=lambda *a: None)
    assert set(out) == {r["creative_id"] for r in recs}
    assert len(msgs.calls) == 2  # 8 + 3
    first = msgs.calls[0]
    blocks = first["messages"][0]["content"]
    assert sum(b["type"] == "image" for b in blocks) == 8
    assert "YouTube video title: Hustlr Club" in blocks[0]["text"]
    assert first["output_config"]["format"]["type"] == "json_schema"
    assert first["fallbacks"] == "default"
    # second run: everything cached, no API calls (client=None would raise if used)
    out2 = K.classify_creatives(recs, data_dir, client=None, yt_titles={"vid1": "Hustlr Club"}, log_fn=lambda *a: None)
    assert out2 == out


def test_invalid_labels_are_dropped(data_dir, stub_client):
    recs = _recs(data_dir, ["CRa", "CRb"])
    client, _ = stub_client(lambda cid: label(cid) if cid == "CRa" else {**label(cid), "primary_class": "mystery"})
    out = K.classify_creatives(recs, data_dir, client=client, log_fn=lambda *a: None)
    assert set(out) == {"CRa"}


def test_overflow_splits_batch(data_dir, stub_client):
    recs = _recs(data_dir, ["CR1", "CR2", "CR3"])
    client, msgs = stub_client()
    real = msgs.create

    def create(**kw):
        n = sum(b["type"] == "image" for b in kw["messages"][0]["content"])
        if n > 1:
            msgs.calls.append(kw)
            raise OverflowError("too long")
        return real(**kw)
    msgs.create = create
    # _call raises OverflowError on max_tokens; emulate by raising from create directly
    out = K.classify_creatives(recs, data_dir, client=client, log_fn=lambda *a: None)
    assert set(out) == {"CR1", "CR2", "CR3"}


def test_missing_credentials_raise_unavailable(data_dir, stub_client):
    recs = _recs(data_dir, ["CR1"])
    client, msgs = stub_client()

    def create(**kw):
        raise TypeError('Could not resolve authentication method. Expected either api_key or auth_token to be set.')
    msgs.create = create
    with pytest.raises(K.LLMUnavailable):
        K.classify_creatives(recs, data_dir, client=client, log_fn=lambda *a: None)


def test_tiles_overlap_enough():
    import tempfile, pathlib
    p = pathlib.Path(tempfile.mkdtemp()) / "tall.png"
    make_image(p, w=800, h=4000)
    tiles = K.tile_image(p, tile_h=1500, overlap=500)
    assert [t.size[1] for t in tiles] == [1500, 1500, 1500, 1000]
    assert len(K.tile_image(make_image(p.with_name("short.png"), h=900))) == 1


def test_meta_cards_deduplicated(data_dir, stub_client):
    shot = make_image(data_dir / "inbox" / "a.png", w=800, h=2500)

    def meta(lid, full, tile):
        d = label(lid)
        d.update({"fully_visible": full, "library_id": lid, "status": "active", "started_running": "2026-11-03",
                  "page_name": "Lenskart", "_tile": tile})
        return d
    items = [meta("111", True, 0), meta("222", False, 0), meta("222", True, 1), meta("333", False, 1),
             meta("Library ID unreadable", True, 1)]
    client, msgs = stub_client(meta_items=items)
    cards, counts = K.extract_meta_screens([shot], data_dir, client=client, log_fn=lambda *a: None)
    by = {c["library_id"]: c for c in cards}
    assert set(by) == {"111", "222", "333"}
    assert by["222"]["fully_visible"] is True
    assert by["333"]["confidence"] == "low"  # only ever seen cut off
    assert counts == ["~120 results"]
    assert len(msgs.calls) == 2
