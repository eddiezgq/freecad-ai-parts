"""案例 B2（三轴加旋转）的报告、BOM、两案并排页与“判不通过照样出报告”（ADR-0115 44.5.6.4）。
只读结果文件，不联网、不调用 LLM、不重算。"""

import json
from pathlib import Path

import pytest

from assist import gantry_case
from assist import gantry_report as R
from freecad_addon.core import robot_design as C

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "examples" / "robots" / "sewing-loader-xyz"
OUT = CASE / "out"
B_OUT = ROOT / "examples" / "robots" / "sewing-loader" / "out"


@pytest.fixture(scope="module")
def res():
    return R.load(OUT)


def test_bom_lists_the_rotary_actuator(res):
    b = R.bom(res)
    picks = res["cad"]["reverify"]["picks"]
    act = [r for r in b["purchased"] if r["role"] == "转动模组"]
    assert len(act) == 1 and act[0]["joints"] == ["j4_c"] and act[0]["mass_kg_each"] == picks["j4_c"]["mass_kg"]
    mods = [r for r in b["purchased"] if r["role"] == "直线模组"]
    assert [r["model"] for r in mods] == [picks[j]["model"] for j in ("j1_x", "j2_y", "j3_z")]
    made = [p for p in res["cad"]["cad"]["parts"] if p["kind"] in ("frame", "made")]
    assert [r["name"] for r in b["made"]] == [p["name"] for p in made]
    assert b["made_mass_kg"] == pytest.approx(sum(p["mass_kg"] for p in made), abs=1e-3)
    assert b["mass_not_counted"] == ["抓手 SPF 15"]


def test_report_says_fail_and_by_how_much(res):
    b = R.bom(res)
    txt = R.report(res, b)
    d = res["cad"]["judge"]["deflection"]
    assert d["status"] == "fail"
    head = txt.split("## 需求原话")[0]
    assert txt.startswith("# 案例 B2") and "**结论：不通过。**" in head
    assert f"= {R._n(d['total_mm'], 3)} mm，要求 ±{R._n(d['limit_mm'], 1)} mm" in head
    assert f"超出 {R._n(d['total_mm'] - d['limit_mm'], 2)} mm" in head
    assert "假设值" in head                                                       # 三个假设数标明
    assert "双侧支撑龙门" in txt.split("## 6 卡在哪里")[1]                         # 建议在第 6 节，待项目负责人定
    rows = {r[0]: r for r in R.requirement_rows(res, b)}
    assert rows["放料定位精度"][3] == "不通过" and rows["节拍"][3] == "通过" and rows["一叠最高"][3] == "通过"
    assert rows["放料点侧偏"][2] == "500 mm" and rows["放料转向"][3] == "通过"
    assert "转动模组" in txt and "末端点" in txt and "公式校核（偏保守）" not in txt


def test_case_b_report_is_unchanged():
    """案例 B 的报告与 BOM 逐字不变（同一个程序按构型分支）"""
    rb = R.load(B_OUT)
    b = R.bom(rb)
    assert (B_OUT / "report.md").read_text(encoding="utf-8") == R.report(rb, b)
    assert R._stack_status(R._items(rb), rb) == "pass"


def test_saved_files_match_results(res):
    b = R.bom(res)
    assert json.loads((OUT / "bom.json").read_text(encoding="utf-8")) == json.loads(json.dumps(b))
    assert (OUT / "bom.csv").read_text(encoding="utf-8") == R.bom_csv(b)
    assert (OUT / "report.md").read_text(encoding="utf-8") == R.report(res, b)
    cfg = json.loads((CASE / "pair.json").read_text(encoding="utf-8"))
    rb = R.load(B_OUT)
    assert (OUT / "pair.md").read_text(encoding="utf-8") == R.pair(tuple(cfg["names"]), (R._pair_col(res, b), R._pair_col(rb, R.bom(rb))),
                                                                     cfg.get("note"))
    t = res["timing"]
    assert t["status"] == "pass" and t["verdict"] == "fail"
    assert [s["step"] for s in t["steps"]] == list(gantry_case.STEPS)
    assert t["steps"][2]["note"] == "算完，判不通过"


def test_pair_page_numbers_come_from_both_cases(res):
    rb = R.load(B_OUT)
    a, b = R._pair_col(res, R.bom(res)), R._pair_col(rb, R.bom(rb))
    assert a["结论"] == "不通过" and b["结论"] == "通过"
    assert a["构型"].startswith("4 轴") and b["构型"].startswith("2 轴")
    assert f"{res['cad']['frame_fea']['result']['u_tool_frame_abs_mm']:.4g}"[:4] in a["门架变形 mm"]
    assert "末端点" in a["门架变形 mm"] and b["门架变形 mm"].startswith("跨中")
    assert R.write_pair(B_OUT, R.bom(rb)) is None                                   # 案例 B 目录没有 pair.json，不出


def test_judged_fail_continues_to_report(tmp_path):
    """门架有限元算完判不通过：一条命令照样往下出报告；算不了（没有结果、没有判定）照旧停"""
    o = tmp_path
    assert gantry_case._judged(1, o) == 1                                            # 没有结果文件
    (o / "cad-result.json").write_text(json.dumps({"status": "fail", "note": "选不出 X"}), encoding="utf-8")
    assert gantry_case._judged(1, o) == 1                                            # 复核选件就没过：停
    (o / "cad-result.json").write_text(json.dumps({"status": "fail", "judge": {"deflection": {}}, "frame_fea": {"result": {}}}),
                                       encoding="utf-8")
    assert gantry_case._judged(1, o) == 0 and gantry_case._judged(0, o) == 0


def test_panel_knows_the_third_example_and_c_axis_gantry():
    assert C.GANTRY2_NAME in C.EXAMPLES and C.EXAMPLES[C.GANTRY2_NAME] == ("gantry", CASE)
    t = C.example_text(C.GANTRY2_NAME)
    assert C.which_example(t) == C.GANTRY2_NAME and C.which_example(C.example_text(C.GANTRY_NAME)) == C.GANTRY_NAME
    chosen = json.loads((OUT / "concept-result.json").read_text(encoding="utf-8"))["chosen"]
    assert C.is_gantry(chosen)                                                       # 三个移动关节 + 末端 C 轴
    arm = {"joints": [{"type": "revolute"}, {"type": "revolute"}]}
    assert not C.is_gantry(arm) and not C.is_gantry({"joints": [{"type": "revolute"}]})
    assert C.gantry_reuse(CASE)["fingerprint"] == res_fp()


def res_fp():
    return json.loads((OUT / "cad-result.json").read_text(encoding="utf-8"))["frame_fea"]["fingerprint"]


def test_panel_verdict_step_does_not_stop_the_report(tmp_path):
    calls = []

    def make(k, st="pass"):
        def f(_case):
            calls.append(k)
            return st, f"第 {k} 步"
        return f
    steps = {n: make(k) for k, n in enumerate(C.GANTRY_STEPS)}
    steps[C.GANTRY_STEPS[3]] = make(3, "fail")                                       # 门架有限元判不通过
    r = C.run("x", None, out_dir=tmp_path, steps=steps, kind="gantry")
    assert calls == [0, 1, 2, 3, 4] and r["stopped_at"] is None and r["status"] == "fail"
    timing = json.loads((tmp_path / "out" / "timing.json").read_text(encoding="utf-8"))
    assert timing["status"] == "pass" and timing["steps"][3]["note"] == "算完，判不通过"
    calls.clear()
    steps[C.GANTRY_STEPS[2]] = make(2, "fail")                                       # 装配复核没算成：停
    r = C.run("x", None, out_dir=tmp_path, steps=steps, kind="gantry")
    assert calls == [0, 1, 2] and r["stopped_at"] == C.GANTRY_STEPS[2]


def test_panel_replays_b2_to_a_fail_report(tmp_path):
    """面板回放案例 B2：构型回放录制，选件、装配、复核现算，门架有限元按指纹复用；判不通过照样出报告，BOM 与案例一样"""
    pytest.importorskip("gmsh")
    pytest.importorskip("mujoco")
    r = C.run(C.example_text(C.GANTRY2_NAME), C.example_client(), replay=True, out_dir=tmp_path)
    assert r["kind"] == "gantry" and r["stopped_at"] is None, r["steps"]
    assert [s["status"] for s in r["steps"]] == ["pass", "pass", "pass", "fail", "pass"] and r["status"] == "fail"
    assert "用案例已算的有限元结果" in r["steps"][3]["note"]
    o = tmp_path / "out"
    assert (o / "bom.csv").read_text(encoding="utf-8") == (OUT / "bom.csv").read_text(encoding="utf-8")
    assert "**结论：不通过。**" in (o / "report.md").read_text(encoding="utf-8")
    assert not (o / "pair.md").exists()                                              # 临时目录没有 pair.json
    t = dict(C.tabs(CASE, "gantry"))
    assert all(t.values()) and "门架有限元" in t["仿真"] and "转动模组" in t["BOM"]
