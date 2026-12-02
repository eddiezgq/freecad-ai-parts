"""ADR-0161 实现 ③：挑解与部件（D1 tilt_solution、E1 components[].role、F1 sub_spindle 的 clamp_s / sync_s / bar_feed_s）。

标准题：17-①（倾斜面两组解，规则不同仿真结论不同；程序里 SEQ / _DIR 部分在 M43 窗口，这里不测）、
26-④（HAAS-VF-2 加一个只有 table 的部件；全不标 role）、24-③（双主轴节拍下限）。
示例机床文件只在测试里用副本补字段；真实机床（HAAS-VF-2）的副本在内存里构造，仓库文件不动。
Y 行程不对称、A 行程放宽到 ±120°、夹紧 / 同步 / 送料时间都是测试设定，不是哪台机床的参数。
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from analysis import cam
from analysis.cam import dynamics as D
from analysis.cam import kinematics as K
from analysis.cam import machine_sim as MS
from analysis.cam import machines, sim
from analysis.cam import tilt as TT
from tests.test_cam_channels_c4c import PART as TWIN_PART
from tests.test_cam_channels_c4c import _post
from tests.verification import record_verdict

ROOT = Path(__file__).resolve().parents[1]
MDIR = ROOT / "analysis" / "cam" / "machines"
SRC = {"kind": "manual", "ref": "测试用出处"}
AMBIG = "倾斜面回转轴取哪组由数控系统参数定"


def _install(tmp_path, monkeypatch, model):
    d = tmp_path / "machines"
    d.mkdir(exist_ok=True)
    (d / f"{model['id']}.json").write_text(json.dumps(model), encoding="utf-8")
    monkeypatch.setenv("FAP_MACHINES_DIR", str(d))
    monkeypatch.setenv("FAP_MACHINES", str(tmp_path / "none.yaml"))


# ---------------------------------------------------------------- D1 倾斜面挑解（17-①）

FRAME = {"origin": [0, 30, 10], "x": [1, 0, 0], "z": [0, -math.sqrt(0.5), math.sqrt(0.5)]}      # 绕 X 倾 45° 的平面


def _tilt_prog():
    i, j, k = TT.euler_zxz(TT.matrix(FRAME))
    return "\n".join(["%", "O1", "G21 G17 G40 G49 G80 G90 G94", "T1 M06", "G54", "S6000 M03", "G91 G28 Z0.0", "G90",
                      f"G68.2 X0 Y30 Z10 I{i:.4f} J{j:.4f} K{k:.4f}", "G53.1", "G00 X0 Y0 Z10", "G01 Z-3 F200", "X30", "G00 Z10",
                      "G69", "M30", "%"]) + "\n"


FLAT = "%\nO2\nG21 G17 G40 G49 G80 G90 G94\nT1 M06\nG54\nS6000 M03\nG00 X0 Y0 Z10\nG01 Z-3 F200\nX30\nG00 Z10\nM30\n%\n"


def _five(ymin=-250.0, ymax=250.0, rule=None, example=True, sourced=True):
    """EX-5AX-AC 的副本：A 行程放宽到 ±120°（两组解才都在行程里）、Y 行程可以不对称、可写 tilt_solution"""
    m = copy.deepcopy(machines.get("EX-5AX-AC"))
    mod = m["model"]
    for a in mod["axes"]:
        if a["id"] == "A":
            a["min"], a["max"] = -120.0, 120.0
        if a["id"] == "Y":
            a["min"], a["max"] = ymin, ymax
    if rule:
        mod["tilt_solution"] = rule
    if not example:
        mod["example"] = False
        if sourced:
            mod["field_sources"] = {"tilt_solution": SRC}
    return m


def _msim(m, gcode=None):
    g = gcode or _tilt_prog()
    cfg = {"work_offset_mm": [0, 0, 60], "tools": {"1": {"tool": "EM10", "length_mm": 120.0}}}
    return MS.run(m["model"], sim.parse(g, m), cfg, {"box": [-90, -90, 90, 90], "height": 30}, g)


def _texts(res, level):
    return [c["text"] for c in res["checks"] if c["level"] == level]


def test_17_1_two_solutions_geometry():
    """同一刀尖、同一刀轴两组解：A = −45° / C = 0° 和 A = +45° / C = −180°，Y 互为相反数（书 17.3.2：两组解切削等价、机床上位置不同）"""
    m = _five()["model"]
    import numpy as np
    w = np.array([0.0, -math.sqrt(0.5), math.sqrt(0.5)])
    g = K.feasible_groups(m, np.array([20.0, 30.0, 40.0]), w, 120.0)
    assert len(g) == 2
    a_m, a_p = sorted(g, key=lambda s: s["A"])
    assert (a_m["A"], a_p["A"]) == pytest.approx((-45.0, 45.0)) and a_m["Y"] == pytest.approx(-a_p["Y"])


def test_17_1_rule_decides_verdict_with_asymmetric_y():
    """Y 行程 −250 ~ 20（不对称）：A − 的一组 Y 在 +141 mm 超程，A + 的一组在行程内。
    master_pos → 通过；master_neg、shortest（从零位起 C 0° 比 −180° 近，取 A −45°）→ 超程错误；没写规则 → 仿真先要行程内的，只有一组可行，不报挑解未知"""
    out = {}
    for name, rule in (("pos", {"rule": "master_pos", "master_axis": "A"}), ("neg", {"rule": "master_neg", "master_axis": "A"}),
                       ("short", {"rule": "shortest"}), ("none", None)):
        out[name] = _msim(_five(-250.0, 20.0, rule))
    assert not _texts(out["pos"], "error") and not any(AMBIG in t for t in _texts(out["pos"], "unknown"))
    for k in ("neg", "short"):
        e = _texts(out[k], "error")
        assert e and "挑解规则" in e[0] and "Y = 141.4214 超出行程 [-250, 20]" in e[0]
        assert out[k]["status"] == "error"
    assert not _texts(out["none"], "error") and not any(AMBIG in t for t in _texts(out["none"], "unknown"))
    assert {k: v["status"] for k, v in out.items()}["pos"] == "unknown"       # 倾斜面首段仍是“没查”的未知（原有），不是通过
    record_verdict(("倾斜面两组解：规则不同仿真结论不同（17-①）", "tilted plane two solutions: different rule, different verdict (17-1)"), "error", "error")


def test_17_1_no_rule_both_feasible_is_unknown_and_names_the_group():
    """Y 行程对称、两组都行：没写规则报“未知：倾斜面回转轴取哪组由数控系统参数定，仿真按 A = -45°, C = 0° 这组，首件确认”；
    写了规则（任何一种）就不再报"""
    r = _msim(_five())
    amb = [t for t in _texts(r, "unknown") if AMBIG in t]
    assert len(amb) == 1 and "仿真按 A = -45°, C = 0° 这组" in amb[0] and "首件确认" in amb[0]
    assert r["status"] == "unknown"
    for rule in ({"rule": "master_pos", "master_axis": "A"}, {"rule": "master_neg", "master_axis": "A"}, {"rule": "shortest"}):
        rr = _msim(_five(rule=rule))
        assert not any(AMBIG in t for t in _texts(rr, "unknown")), rule
        assert not _texts(rr, "error")
    # master_pos 真的取 A 为正的那组：回放 trace 里 A = +45°
    m = _five(rule={"rule": "master_pos", "master_axis": "A"})
    g, tr = _tilt_prog(), []
    MS.run(m["model"], sim.parse(g, m), {"work_offset_mm": [0, 0, 60], "tools": {"1": {"tool": "EM10", "length_mm": 120.0}}}, None, g,
           trace=tr, collisions=False)
    assert tr and all(q["A"] == pytest.approx(45.0) for _, _, q in tr)


def test_17_1_no_tilt_in_program_no_ambiguity_unknown():
    """程序里没有倾斜面：不报挑解未知"""
    r = _msim(_five(), FLAT)
    assert not any(AMBIG in t for t in _texts(r, "unknown"))


def test_17_1_real_machine_rule_needs_source():
    """真实机床里的 tilt_solution 没出处当它不存在：仍按现法挑并报未知；有出处才按规则"""
    bad = _five(-250.0, 20.0, {"rule": "master_neg", "master_axis": "A"}, example=False, sourced=False)
    assert D.tilt_rule(bad["model"]) is None and "tilt_solution" in D.unsourced_fields(bad["model"])
    assert not _texts(_msim(bad), "error")                        # 规则没用上：行程内的那组
    ok = _five(-250.0, 20.0, {"rule": "master_neg", "master_axis": "A"}, example=False, sourced=True)
    assert D.tilt_rule(ok["model"]) == {"rule": "master_neg", "master_axis": "A"}
    assert _texts(_msim(ok), "error")


def test_17_1_incomplete_rule_is_ignored():
    """master_* 的 master_axis 不在机床里或不是回转轴：规则读不出（None），不靠它挑"""
    m = _five()["model"]
    for ax in ("Q", "X", None):
        m["tilt_solution"] = {"rule": "master_pos", **({"master_axis": ax} if ax else {})}
        assert D.tilt_rule(m) is None


# ---------------------------------------------------------------- E1 部件类别（26-④）

TABLE = {"id": "table", "name": "工作台", "attached_to": "Y", "box_mm": [-500, -250, -400, 500, 250, -100]}
HEAD = {"id": "head", "name": "主轴头", "attached_to": "Z", "cylinder_mm": {"p0": [0, 0, 500], "p1": [0, 0, 800], "r": 90}}
BED = {"id": "bed", "name": "床身", "attached_to": "base", "box_mm": [-600, -400, -400, 600, 400, -60]}
HAAS_RAW = json.loads((MDIR / "HAAS-VF-2.json").read_text(encoding="utf-8"))


def _haas(comps, roles=True, sourced=True):
    """HAAS-VF-2 的内存副本（真实机床，example: false）：加部件；roles 为真时写 role；sourced 为真时给出处"""
    m = copy.deepcopy(HAAS_RAW)
    m["components"] = [{**c, **({"role": r} if roles and r else {})} for c, r in comps]
    if roles and sourced:
        m["field_sources"] = {"components": SRC}
    return m


def test_26_4_table_only_reports_spindle_head_unchecked():
    """只有一个 role = table 的部件：“主轴头没查”的未知；工作台、转台有了，不报"""
    g = MS.component_gaps(_haas([(TABLE, "table")]))
    assert len(g) == 1 and g[0].startswith("主轴头没查") and "spindle_head" in g[0]


def test_26_4_all_roles_present_no_gap():
    assert MS.component_gaps(_haas([(TABLE, "table"), (HEAD, "spindle_head")])) == []
    assert MS.component_gaps(_haas([(TABLE, "rotary_table"), (HEAD, "spindle_head"), (BED, "bed")])) == []


def test_26_4_head_only_reports_table_unchecked():
    g = MS.component_gaps(_haas([(HEAD, "spindle_head")]))
    assert len(g) == 1 and g[0].startswith("工作台、转台没查")


def test_26_4_no_role_at_all_reports_unclassified():
    """全不标 role：“部件没分类别，判不了哪类缺了”（还照旧按跟着哪一侧动查一遍）"""
    g = MS.component_gaps(_haas([(TABLE, None), (HEAD, None)], roles=False))
    assert any("部件没分类别" in t and "判不了哪类缺了" in t for t in g)


def test_26_4_unsourced_role_on_real_machine_counts_as_unclassified():
    """真实机床里的 role 没出处当它不存在"""
    m = _haas([(TABLE, "table"), (HEAD, "spindle_head")], sourced=False)
    assert D.component_role(m, m["components"][0]) is None
    assert any("部件没分类别" in t for t in MS.component_gaps(m))
    assert "components.table.role" in D.unsourced_fields(m)


def test_26_4_partial_roles_name_the_unlabeled():
    g = MS.component_gaps(_haas([(TABLE, "table"), (HEAD, None)]))
    assert any(t.startswith("部件 head 没分类别") for t in g) and any(t.startswith("主轴头没查") for t in g)


def test_26_4_no_components_is_one_note_not_two():
    """一个部件都没有：P0 第 4 包那一条，不再重复报“没分类别”"""
    g = MS.component_gaps(_haas([]))
    assert len(g) == 1 and g[0].startswith("机床文件没写部件")


def test_26_4_lathe_needs_turret_and_mill_turn_accepts_turret():
    lathe = copy.deepcopy(machines.model("EX-MT-CY"))
    lathe["kind"] = "lathe"
    lathe["components"] = [c for c in lathe["components"] if c["role"] != "turret"]
    assert any(t.startswith("转塔没查") for t in MS.component_gaps(lathe))
    assert MS.component_gaps(machines.model("EX-MT-CY")) == []         # 车铣中心：转塔算刀具一侧，卡盘算工件一侧


@pytest.mark.parametrize("with_roles, want", [(False, "没分类别"), (True, "主轴头没查")])
def test_26_4_whole_run_is_unknown_not_pass(tmp_path, monkeypatch, with_roles, want):
    """整机仿真：机床有部件但没分类别 / 缺主轴头，整机仿真结论是未知，不是通过"""
    comps = [(TABLE, "table")] if with_roles else [(TABLE, None)]
    _install(tmp_path, monkeypatch, _haas(comps, roles=with_roles))
    mill = {"mode": "mill", "machine": "HAAS-VF-2", "stock": {"box": [0, 0, 100, 60], "height": 40},
            "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8, "tool_d": 10}],
            "machine_sim": {"work_offset_mm": [0, 0, 5], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}
    p = cam.run(mill)["data"]["programs"][0]
    assert p["machine_sim"]["status"] == "unknown"
    assert any(want in c["text"] for c in p["checks"] if c["level"] == "unknown")
    record_verdict(("机床有部件但缺类别：整机仿真未知（26-④）", "machine has components but a class is missing: unknown (26-4)"), "unknown", "unknown")


# ---------------------------------------------------------------- F1 副主轴节拍（24-③）

def _tt(tmp_path, monkeypatch, **times):
    m = json.loads((MDIR / "EX-MT-TT.json").read_text(encoding="utf-8"))
    m["sub_spindle"] = {**m["sub_spindle"], **times}
    m["field_sources"] = {"sub_spindle": SRC}                  # 装进企业目录的机床都算真实机床：新字段要有出处
    _install(tmp_path, monkeypatch, m)
    _post(tmp_path, monkeypatch)


def _cycle(setup):
    r = cam.run(setup)
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"]
    return p[0]["channels"], [c["text"] for c in p[0]["checks"] if c["level"] == "unknown" and "副主轴没写" in c["text"]]


def test_24_3_missing_times_are_unknown_and_cycle_is_lower_bound(tmp_path, monkeypatch):
    """三项都没写：节拍标下限，三条未知各写明缺哪项；数值与原来一致（max(右端, 背面) + 切断 + 副主轴移动）"""
    _tt(tmp_path, monkeypatch)
    c, unk = _cycle({**TWIN_PART, "post": "tw"})
    assert c["cycle_model"] == "lower_bound" and c["cycle_unknown"] == ["clamp_s", "sync_s", "bar_feed_s"] and c["sub_extra_s"] == 0.0
    assert c["cycle_s"] == pytest.approx(max(c["right_s"], c["back_s"]) + c["part_s"] + c["sub_move_s"], abs=2e-3)
    assert len(unk) == 3 and all("下限" in t for t in unk)
    assert [k for k in ("夹紧时间", "同步时间", "送料时间") if any(k in t for t in unk)] == ["夹紧时间", "同步时间", "送料时间"]
    record_verdict(("双主轴节拍缺夹紧、同步、送料时间：标下限（24-③）", "twin-spindle cycle without clamp / sync / bar-feed time: lower bound (24-3)"), "unknown", "unknown")


def test_24_3_partial_times_add_the_known_ones(tmp_path, monkeypatch):
    """只写夹紧 0.8 s、同步 1.2 s：计入节拍（+2.0 s），仍缺送料：下限，只报送料一条"""
    _tt(tmp_path, monkeypatch, clamp_s=0.8, sync_s=1.2)
    c, unk = _cycle({**TWIN_PART, "post": "tw"})
    assert c["sub_extra_s"] == pytest.approx(2.0) and c["cycle_model"] == "lower_bound" and c["cycle_unknown"] == ["bar_feed_s"]
    assert c["cycle_s"] == pytest.approx(max(c["right_s"], c["back_s"]) + c["part_s"] + c["sub_move_s"] + 2.0, abs=2e-3)
    assert len(unk) == 1 and "送料时间" in unk[0]


def test_24_3_all_times_complete_no_unknown(tmp_path, monkeypatch):
    """三项都写（0.8、1.2、2.5 s，测试设定）：节拍多 4.5 s，不再标下限，不报未知；0 也算写了"""
    _tt(tmp_path, monkeypatch, clamp_s=0.8, sync_s=1.2, bar_feed_s=2.5)
    c, unk = _cycle({**TWIN_PART, "post": "tw"})
    assert c["sub_extra_s"] == pytest.approx(4.5) and c["cycle_model"] == "complete" and c["cycle_unknown"] == [] and not unk
    assert c["cycle_s"] == pytest.approx(max(c["right_s"], c["back_s"]) + c["part_s"] + c["sub_move_s"] + 4.5, abs=2e-3)
    assert c["single_s"] == pytest.approx(c["right_s"] + c["back_s"] + c["transfer_s"], abs=2e-3)


def test_24_3_zero_counts_as_written():
    m = copy.deepcopy(machines.model("EX-MT-TT"))
    m["sub_spindle"]["bar_feed_s"] = 0
    assert D.sub_spindle_time(m, "bar_feed_s") == 0.0 and D.sub_spindle_time(m, "clamp_s") is None


def test_24_3_real_machine_needs_source():
    m = copy.deepcopy(machines.model("EX-MT-TT"))
    m["example"] = False
    m["sub_spindle"]["clamp_s"] = 0.8
    assert D.sub_spindle_time(m, "clamp_s") is None and "sub_spindle.clamp_s" in D.unsourced_fields(m)
    m["field_sources"] = {"sub_spindle.clamp_s": SRC}
    assert D.sub_spindle_time(m, "clamp_s") == 0.8


def test_role_does_not_change_the_simulation_fingerprint():
    """部件类别只是分类、不影响仿真几何：写不写 role 指纹一样（已发的示例程序头里的指纹不变）；挑解规则会改指纹"""
    m = machines.model("EX-VMC")
    bare = {**m, "components": [{k: v for k, v in c.items() if k != "role"} for c in m["components"]]}
    f = lambda mm: MS.fingerprint(mm, "G0 X0\n", {}, None, {})
    assert f(m) == f(bare)
    assert f({**m, "tilt_solution": {"rule": "shortest"}}) != f(m)
