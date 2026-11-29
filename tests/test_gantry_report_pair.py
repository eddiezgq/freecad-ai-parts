"""案例 B2 双侧支撑的报告、BOM、并排页与面板第四个示例（ADR-0115 44.5.7.4）。只读结果文件；面板回放不调用 AI。"""

import json
from pathlib import Path

import pytest

from assist import gantry_report as R
from freecad_addon.core import robot_design as C

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "examples" / "robots" / "sewing-loader-xyz-bridge"
OUT = CASE / "out"
B2 = ROOT / "examples" / "robots" / "sewing-loader-xyz" / "out"


@pytest.fixture(scope="module")
def res():
    return R.load(OUT)


def test_bom_counts_two_x_modules(res):
    b = R.bom(res)
    x = [r for r in b["purchased"] if r["joints"] == ["j1_x"]]
    assert len(x) == 1 and x[0]["qty"] == 2 and x[0]["mass_kg_each"] == res["cad"]["reverify"]["picks"]["j1_x"]["mass_kg"]
    pm = sum(r["mass_kg_each"] * r["qty"] for r in b["purchased"] if r["mass_kg_each"] is not None)
    assert b["purchased_mass_kg"] == pytest.approx(pm, abs=1e-4)
    assert sum(r["name"].startswith("端横撑") for r in b["made"]) == 2


def test_report_header_says_unknown_not_pass(res):
    txt = R.report(res, R.bom(res))
    head = txt.split("## 需求原话")[0]
    d = res["cad"]["judge"]["deflection"]
    assert res["cad"]["status"] == "unknown" and d["status"] == "unknown" and d["total_mm"] <= d["limit_mm"]
    assert "**结论：待确认。**" in head and "不判通过" in head and "**结论：不通过" not in head
    assert "由人选" in head and "双侧支撑" in head
    assert "两端各用一块连接板挂在两个 X 滑台下" in txt and "沿 +y 悬臂" not in txt
    assert "两根横梁跨中截面各推到末端点" in txt and "两滑台中心距" in txt


def test_saved_files_match_results(res):
    b = R.bom(res)
    assert json.loads((OUT / "bom.json").read_text(encoding="utf-8")) == json.loads(json.dumps(b))
    assert (OUT / "bom.csv").read_text(encoding="utf-8") == R.bom_csv(b)
    assert (OUT / "report.md").read_text(encoding="utf-8") == R.report(res, b)
    cfg = json.loads((CASE / "pair.json").read_text(encoding="utf-8"))
    rb = R.load(B2)
    assert (OUT / "pair.md").read_text(encoding="utf-8") == R.pair(tuple(cfg["names"]), (R._pair_col(res, b), R._pair_col(rb, R.bom(rb))),
                                                                     cfg.get("note"))
    t = res["timing"]
    assert t["status"] == "pass" and t["verdict"] == "unknown"


def test_pair_page_against_cantilever(res):
    a = R._pair_col(res, R.bom(res))
    rb = R.load(B2)
    b = R._pair_col(rb, R.bom(rb))
    assert a["X 支撑"].startswith("两边") and b["X 支撑"] == "单边"
    assert a["结论"] == "待确认" and b["结论"] == "不通过" and a["外购件"] == "5 项 6 件"


def test_panel_fourth_example_replays_the_bridge(tmp_path):
    """面板载入“双侧支撑”示例：原话与 B2 一样，按载入的示例带上 gantry.json（人选构型、X 两边），门架有限元按指纹复用"""
    pytest.importorskip("gmsh")
    pytest.importorskip("mujoco")
    assert C.example_text(C.GANTRY3_NAME) == C.example_text(C.GANTRY2_NAME)
    r = C.run(C.example_text(C.GANTRY3_NAME), C.example_client(), replay=True, out_dir=tmp_path, example=C.GANTRY3_NAME)
    assert r["kind"] == "gantry" and r["stopped_at"] is None, r["steps"]
    assert [s["status"] for s in r["steps"]] == ["pass", "pass", "pass", "unknown", "pass"] and r["status"] == "unknown"
    assert "用案例已算的有限元结果" in r["steps"][3]["note"]
    o = tmp_path / "out"
    assert (o / "bom.csv").read_text(encoding="utf-8") == (OUT / "bom.csv").read_text(encoding="utf-8")
    assert json.loads((o / "concept-result.json").read_text(encoding="utf-8"))["chosen_candidate"] == 1
    r2 = C.run(C.example_text(C.GANTRY2_NAME), C.example_client(), replay=True, out_dir=tmp_path / "b2", example=C.GANTRY2_NAME)
    assert json.loads((tmp_path / "b2" / "out" / "concept-result.json").read_text(encoding="utf-8"))["chosen_candidate"] == 0
    assert r2["status"] == "fail"
