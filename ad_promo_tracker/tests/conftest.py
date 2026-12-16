import json
import re
from types import SimpleNamespace

import pytest
from PIL import Image


def make_image(path, w=400, h=300, color=(200, 30, 30)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (w, h), color).save(path)
    return path


class StubMessages:
    """Mimics client.beta.messages.create for the classifier. `label_fn(creative_id) -> dict`."""

    def __init__(self, label_fn, meta_items=None):
        self.label_fn = label_fn
        self.meta_items = meta_items or []
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        content = kw["messages"][0]["content"]
        text = " ".join(b.get("text", "") for b in content if b["type"] == "text")
        if "Ad Library" in kw["system"]:
            tile = int(re.search(r"Tile (\d+)", text).group(1))
            items = [i for i in self.meta_items if i.pop("_tile", tile) == tile] if self.meta_items else []
            payload = {"results_count_text": "~120 results" if tile == 0 else "", "items": items}
        else:
            ids = re.findall(r"creative_id: (\S+)", text)
            payload = {"items": [self.label_fn(i) for i in ids]}
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(payload))])


def label(cid, cls="discount_led", ad_type="display_image", mechanics=("bogo",), depth=0, legibility="clear"):
    return {"creative_id": cid, "primary_class": cls, "ad_type": ad_type, "mechanics": list(mechanics),
            "discount_depth_pct": depth, "membership_name": "", "subject": "eyeglasses",
            "legibility": legibility, "language": "en", "headline": f"headline {cid}", "confidence": "high"}


@pytest.fixture
def stub_client():
    def make(label_fn=lambda cid: label(cid), meta_items=None):
        msgs = StubMessages(label_fn, meta_items)
        return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs
    return make


@pytest.fixture
def data_dir(tmp_path):
    return tmp_path / "data"


def write_month(data_dir, month, target, recs, brand="lenskart"):
    d = data_dir / "months" / month / target
    d.mkdir(parents=True, exist_ok=True)
    rows = []
    for r in recs:
        cid = r["creative_id"]
        img = make_image(data_dir / "creatives" / "google" / f"{cid}.png")
        rows.append({"platform": "google", "target": target, "brand": brand, "region": "IN", "month": month,
                     "format": "image", "youtube_ids": [], "ad_text": None,
                     "image_path": str(img.relative_to(data_dir)), "image_sha256": cid, **r})
    with open(d / "creatives.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    (d / "capture.json").write_text(json.dumps({"target": {"name": target, "brand": brand, "platform": "google"},
                                                "month": month, "reported_count": len(rows),
                                                "truncated_by_max": False}))
    return rows
