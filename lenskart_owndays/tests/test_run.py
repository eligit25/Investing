import datetime as dt
import json

import pandas as pd

from lenskart_owndays import matching as M
from lenskart_owndays import run as R


def test_quarter_helpers():
    assert R.current_quarter(dt.date(2026, 12, 16)) == "2026Q4"
    assert R.current_quarter(dt.date(2026, 1, 1)) == "2026Q1"
    assert R.quarter_end("2026Q4") == dt.date(2026, 12, 31)
    assert R.quarter_end("2026Q1") == dt.date(2026, 3, 31)
    assert R.quarter_end("2024Q1") == dt.date(2024, 3, 31)


def _write_snapshot(root, q, lk_entries, sg_entries):
    out = root / "snapshots" / q
    out.mkdir(parents=True)
    lk = M.build_listing_table("lenskart_in", lk_entries)
    sg = M.build_listing_table("owndays_sg", sg_entries)
    jp = M.build_jp_table([])
    lk.to_csv(out / "lenskart_in.csv", index=False)
    sg.to_csv(out / "owndays_sg.csv", index=False)
    jp.to_csv(out / "owndays_jp.csv", index=False)
    M.model_table(lk, sg, jp).to_csv(out / "owndays_models.csv", index=False)
    (out / "signals.json").write_text(json.dumps(M.compute_signals(lk, sg, jp)))
    (out / "meta.json").write_text(json.dumps({"quarter": q}))


SG = [{"url": "https://od/sg/en/johndillinger-eujd207p-3s-c3-eyeframe.html", "image_title": "John Dillinger EUJD207P-3S C3 Eyeglasses"},
      {"url": "https://od/sg/en/niche-eunc201b-2a-c3-eyeglasses.html", "image_title": "NICHE EUNC201B-2A C3 Eyeglasses"}]


def test_diff_command_end_to_end(tmp_path, capsys):
    _write_snapshot(tmp_path, "2026Q3",
                    [{"url": "https://lk/owndays-eujd207p-3s-c1-eyeglass.html", "image_title": "OWNDAYS EUJD207P-3S-C1 Eyeglasses"},
                     {"url": "https://lk/vincent-chase-vc-e1-c1-eyeglasses.html", "image_title": "Vincent Chase VC E1 Eyeglasses"}], SG)
    _write_snapshot(tmp_path, "2026Q4",
                    [{"url": "https://lk/owndays-eujd207p-3s-c1-eyeglass.html", "image_title": "OWNDAYS EUJD207P-3S-C1 Eyeglasses"},
                     {"url": "https://lk/owndays-eunc201b-2a-c2-eyeglass.html", "image_title": "OWNDAYS EUNC201B-2A-C2 Eyeglasses"}], SG)
    assert R.main(["--data-dir", str(tmp_path), "diff"]) == 0
    report = (tmp_path / "reports" / "2026Q4_vs_2026Q3.md").read_text()
    assert "**Newly cross-listed (1):** EUNC201B" in report
    added = pd.read_csv(tmp_path / "reports" / "2026Q4_vs_2026Q3__lenskart_owndays__added.csv")
    assert list(added["base"]) == ["EUNC201B"]
    brand = report.split("## Lenskart India frame listings by brand")[1]
    assert "| Vincent Chase | 1 | 0 | -1 |" in brand


def test_diff_needs_two_snapshots(tmp_path):
    (tmp_path / "snapshots" / "2026Q4").mkdir(parents=True)
    assert R.main(["--data-dir", str(tmp_path), "diff"]) == 2


def test_md_table_formatting():
    md = R._md_table(pd.DataFrame({"metric": ["a", "b", "c"], "value": [41.0, 5.66, 11527.0]}))
    assert "| a | 41 |" in md and "| b | 5.66 |" in md and "| c | 11,527 |" in md
