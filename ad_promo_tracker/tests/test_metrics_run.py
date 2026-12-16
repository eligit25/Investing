import json

import numpy as np
import pandas as pd

from ad_promo_tracker import metrics as M
from ad_promo_tracker import run as R
from .conftest import label, write_month


def _df(rows):
    return pd.DataFrame(rows)


def test_month_metrics_excludes_shopping_from_headline():
    rows = [label("a", "discount_led", "shopping_listing", ["percent_off"], 40),
            label("b", "discount_led", "display_image", ["bogo"]),
            label("c", "full_price_brand", "video", []),
            label("d", "store_launch", "display_image", ["percent_off"], 20),
            label("e", "service_or_other", "display_image", [], legibility="unreadable")]
    m = M.month_metrics(_df(rows), prev_ids={"a", "b"})
    assert m["n_readable"] == 4 and m["n_campaign"] == 3
    assert m["discount_share_campaign"] == 100 / 3
    assert m["discount_share_all"] == 50.0
    assert m["mech_percent_off"] == 50.0
    assert m["any_discount_mechanic"] == 75.0
    assert m["median_discount_depth_pct"] == 30.0
    assert m["n_store_launch"] == 1
    assert m["n_new"] == 3
    assert m["discount_share_new_campaign"] == 0.0  # c, d new campaign; neither discount-led


def test_signal_and_quarterly():
    hist = pd.DataFrame({
        "target": ["t"] * 5, "brand": ["lenskart"] * 5,
        "month": ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11"],
        "discount_share_campaign": [20.0, 22.0, 21.0, 40.0, 41.0],
        "discount_share_all": [30.0] * 5, "n_campaign": [50, 50, 50, 50, 10], "n_readable": [60] * 5,
        "n_creatives": [60] * 5, "mech_bogo": [5.0] * 5, "mech_membership": [1.0] * 5,
        "mech_percent_off": [10.0] * 5, "share_store_launch": [0.0] * 5, "share_full_price_brand": [50.0] * 5,
    })
    from ad_promo_tracker.config import india_fy_quarter
    hist["fy_quarter"] = hist["month"].map(india_fy_quarter)
    h = M.add_signal(hist)
    oct_ = h[h.month == "2026-10"].iloc[0]
    assert round(oct_["chg_vs_trailing_pp"], 1) == 19.0 and bool(oct_["spike"])
    assert not bool(h[h.month == "2026-11"].iloc[0]["spike"])  # only 10 campaign creatives
    q = M.quarterly(h)
    q2 = q[q.fy_quarter == "FY27 Q2"].iloc[0]  # Jul-Sep
    assert q2["months"] == 3 and round(q2["discount_share_campaign"], 2) == 21.0
    q3 = q[q.fy_quarter == "FY27 Q3"].iloc[0]  # Oct-Nov, weighted 50:10
    assert round(q3["discount_share_campaign"], 2) == round((40 * 50 + 41 * 10) / 60, 2)


def test_end_to_end_classify_and_report(data_dir, stub_client, monkeypatch, capsys):
    write_month(data_dir, "2026-10", "lenskart_in_google", [{"creative_id": "CR1"}, {"creative_id": "CR2"}])
    write_month(data_dir, "2026-11", "lenskart_in_google",
                [{"creative_id": "CR2"}, {"creative_id": "CR3"}, {"creative_id": "CR4"}])
    labels = {"CR1": label("CR1", "full_price_brand", mechanics=[]), "CR2": label("CR2", "full_price_brand", mechanics=[]),
              "CR3": label("CR3"), "CR4": {**label("CR4", "discount_led", mechanics=["membership"]),
                                            "membership_name": "Hustlr Club"}}
    client, msgs = stub_client(lambda cid: labels[cid])
    from ad_promo_tracker import classify as K
    monkeypatch.setattr(K, "make_client", lambda: client)
    assert R.main(["--data-dir", str(data_dir), "classify", "--from", "2026-10", "--to", "2026-11",
                   "--targets", "lenskart_in_google"]) == 0
    assert len(msgs.calls) == 2  # CR2 is cached from October
    assert R.main(["--data-dir", str(data_dir), "report"]) == 0
    hist = pd.read_csv(data_dir / "history" / "monthly_metrics.csv")
    nov = hist[hist.month == "2026-11"].iloc[0]
    assert round(nov["discount_share_campaign"], 1) == 66.7 and nov["n_new"] == 2
    md = (data_dir / "reports" / "2026-11.md").read_text()
    assert "| lenskart_in_google | 3 (~3) |" in md
    assert "Hustlr Club" in md
    assert (data_dir / "history" / "quarterly_fy.csv").exists()


def test_classify_without_credentials_exits_2(data_dir, monkeypatch):
    write_month(data_dir, "2026-11", "lenskart_in_google", [{"creative_id": "CR1"}])
    from ad_promo_tracker import classify as K

    def nope():
        raise K.LLMUnavailable("no creds")
    monkeypatch.setattr(K, "make_client", nope)
    assert R.main(["--data-dir", str(data_dir), "classify", "--month", "2026-11",
                   "--targets", "lenskart_in_google"]) == 2


def test_meta_ingest(data_dir, stub_client, monkeypatch):
    from .conftest import make_image
    make_image(data_dir / "inbox" / "2026-11" / "lenskart_in_meta" / "p1.png", w=800, h=1200)
    item = {**label("999"), "fully_visible": True, "library_id": "999", "status": "active",
            "started_running": "2026-11-02", "page_name": "Lenskart", "_tile": 0}
    client, _ = stub_client(meta_items=[item])
    from ad_promo_tracker import classify as K
    monkeypatch.setattr(K, "make_client", lambda: client)
    assert R.main(["--data-dir", str(data_dir), "meta-ingest", "--month", "2026-11",
                   "--targets", "lenskart_in_meta"]) == 0
    rows = [json.loads(x) for x in (data_dir / "months/2026-11/lenskart_in_meta/classified.jsonl").read_text().splitlines()]
    assert rows[0]["creative_id"] == "999" and rows[0]["platform"] == "meta"
    cap = json.loads((data_dir / "months/2026-11/lenskart_in_meta/capture.json").read_text())
    assert cap["is_sample"] and cap["results_count_text"] == ["~120 results"]
    hist = M.build_history(data_dir)
    assert not bool(hist.iloc[0]["complete"])


def test_history_without_labels_and_unfinished_capture(data_dir):
    write_month(data_dir, "2026-11", "owndays_jp_google", [{"creative_id": "CR1"}], brand="owndays")
    (data_dir / "months" / "2026-11" / "lenskart_in_google").mkdir(parents=True)  # capture in progress
    hist = M.build_history(data_dir)
    assert list(hist["target"]) == ["owndays_jp_google"]
    assert hist.iloc[0]["n_creatives"] == 1 and np.isnan(hist.iloc[0]["discount_share_campaign"])
    assert R.main(["--data-dir", str(data_dir), "report"]) == 0
    assert "unlabelled" in (data_dir / "reports" / "2026-11.md").read_text()


def test_partial_window_flag(data_dir):
    write_month(data_dir, "2025-12", "lenskart_in_google", [{"creative_id": "CR1"}])
    write_month(data_dir, "2026-01", "lenskart_in_google", [{"creative_id": "CR1"}, {"creative_id": "CR2"}])
    for m in ("2025-12", "2026-01"):
        f = data_dir / "months" / m / "lenskart_in_google" / "capture.json"
        meta = json.loads(f.read_text()); meta["started_utc"] = "2026-12-16T08:00:00+00:00"; f.write_text(json.dumps(meta))
    hist = M.build_history(data_dir)
    dec, jan = hist.iloc[0], hist.iloc[1]
    assert bool(dec["partial_window"]) and not bool(dec["complete"])
    assert not bool(jan["partial_window"]) and np.isnan(jan["n_new"])  # previous month only partly visible


def test_dashboard_payload_and_html(data_dir, stub_client, monkeypatch):
    from ad_promo_tracker import dashboard as Dsh
    write_month(data_dir, "2026-10", "lenskart_in_google", [{"creative_id": "CR1"}])
    write_month(data_dir, "2026-11", "lenskart_in_google", [{"creative_id": "CR1"}, {"creative_id": "CR2"}])
    write_month(data_dir, "2026-11", "owndays_jp_google", [{"creative_id": "CR9"}], brand="owndays")
    labels = {"CR1": label("CR1", "full_price_brand", mechanics=[]),
              "CR2": {**label("CR2"), "headline": "Free frame </script><b>x</b>"}, "CR9": label("CR9")}
    client, _ = stub_client(lambda cid: labels[cid])
    from ad_promo_tracker import classify as K
    monkeypatch.setattr(K, "make_client", lambda: client)
    R.main(["--data-dir", str(data_dir), "classify", "--from", "2026-10", "--to", "2026-11"])
    (data_dir / "sssg.csv").write_text("brand,fy_quarter,sssg_pct\nlenskart,FY27 Q3,14.5\n")
    p = Dsh.build_payload(data_dir)
    assert p["months"] == ["2026-10", "2026-11"] and p["default_target"] == "lenskart_in_google"
    assert [t["name"] for t in p["targets"]] == ["lenskart_in_google", "owndays_jp_google"]
    assert p["targets"][0]["label"] == "Lenskart · India · Google"
    nov = [r for r in p["rows"] if r["target"] == "lenskart_in_google" and r["month"] == "2026-11"][0]
    assert nov["discount_share_campaign"] == 50.0 and nov["n_new"] == 1
    assert all(v is None or v == v for r in p["rows"] for v in r.values())  # no NaN leaks into JSON
    assert p["gallery"]["lenskart_in_google"][0]["creative_id"] == "CR2"
    assert p["sssg"] == [{"brand": "lenskart", "fy_quarter": "FY27 Q3", "sssg_pct": 14.5}]
    assert R.main(["--data-dir", str(data_dir), "dashboard"]) == 0
    html = (data_dir / "dashboard.html").read_text()
    assert "__PAYLOAD__" not in html and "</script><b>" not in html  # payload cannot break out of its tag
    blob = html.split('id="payload">', 1)[1].split("</script>", 1)[0]
    assert json.loads(blob)["months"] == ["2026-10", "2026-11"]
