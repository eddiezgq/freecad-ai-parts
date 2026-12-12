"""ADR-0232：按去除量优化进给（对标清单 E5）"""

import math
import re

import numpy as np
import pytest

from analysis import cam
from analysis.cam import feedopt as FO
from analysis.cam import machines as M
from analysis.cam import paths as P
from analysis.cam import sim
from tests.verification import record

D, Z, RPM, F0 = 10.0, 4, 3000, 600.0
STOCK = [-1.0, -1.0, 70.0, 41.0]           # 外轮廓 (0,0)-(60,40)：左、下、上留 1 mm，右边 10 mm（满刀）——切宽沿刀路变化


def _prog(mv=None, **op):
    mv = mv if mv is not None else P.mill_contour((0, 0, 60, 40), 5, 5, D, 5, F0)
    return {"number": 1, "title": "t", "ops": [{"tool": {"n": 1, "d": D, "kind": "endmill", "name": "EM10", "flutes": Z},
                                               "spindle": {"rpm": RPM}, "safe": 5.0, "moves": mv, "title": "外轮廓", **op}]}


def _run(fo=None, machine="EX-VMC", prog=None):
    s = {"mode": "program", "machine": machine, "kienzle": "C45E", "program": prog or _prog(), "stock": {"box": STOCK, "height": 20}}
    if fo is not None:
        s["feed_opt"] = fo
    r = cam.run(s)
    assert "data" in r, r
    return r["data"]["programs"][0]


def _feeds(gcode):
    return [float(v) for v in re.findall(r"F(\d+(?:\.\d+)?)", gcode)]


def _resim(gcode):
    mach = cam._with_home_z(M.get("EX-VMC"), {})
    parsed = sim.parse(gcode, mach)
    sim.simulate_mill(parsed, {"box": STOCK, "top": 0.0, "height": 20.0}, {1: {"kind": "endmill", "d": D}}, machine=mach, profile=True)
    return [m for m in parsed["moves"] if m["t"] == "feed"]


def test_chip_factor_matches_sin_phi():
    """k = h_max / f_z = sin φ（a_e < D/2）；a_e ≥ D/2 时 1"""
    assert FO.chip_factor(D / 2, D) == 1.0 and FO.chip_factor(D, D) == 1.0
    ae30 = D / 2 * (1 - math.cos(math.radians(30)))
    assert FO.chip_factor(ae30, D) == pytest.approx(0.5, abs=1e-12)
    for phi in (5.0, 20.0, 45.0, 80.0):
        ae = D / 2 * (1 - math.cos(math.radians(phi)))
        assert FO.chip_factor(ae, D) == pytest.approx(math.sin(math.radians(phi)), abs=1e-12)
    record(("切屑变薄系数 a_e = D(1 − cos30°)/2", "chip thinning factor at a_e = D(1 − cos30°)/2"), FO.chip_factor(ae30, D), 0.5,
           tol=1e-9, formula="h_max = f_z·sin φ（Sandvik 铣削；Altintas 2.2）")


def test_contour_raised_within_reference():
    """外轮廓切宽 1 mm 与满刀并存：轻切的段提速，没有段比原进给慢；按新进给重新仿真，每个刀位的 f_z·k 不超参照切屑厚度，
    截面积 × 进给不超参照去除率（各 2 % 余量：重仿真的刀位与第一遍差半格）；加工时间变短"""
    a, b = _run(), _run({"max_increase": 1.5})
    fo = b["feed_opt"]
    ti = fo["tools"]["1"]
    assert fo["raised"] > 0 and fo["lowered"] == 0
    assert b["time"]["total_s"] < a["time"]["total_s"] - 1.0
    assert min(f for f in _feeds(b["gcode"]) if f >= F0 * 0.99) >= F0 and max(_feeds(b["gcode"])) > F0
    assert max(_feeds(b["gcode"])) <= 1.5 * F0 + 1e-9
    worst_h = worst_q = 0.0
    for m in _resim(b["gcode"]):
        if FO._kind(m, {"kind": "endmill", "d": D}, Z) != "cut":
            continue
        _s, k, A = FO._samples(m, {"kind": "endmill", "d": D})
        fz = float(m["f"]) / (RPM * Z)
        worst_h, worst_q = max(worst_h, float(k.max()) * fz), max(worst_q, float(A.max()) * float(m["f"]))
    assert worst_h <= ti["h_ref_mm"] * 1.02, (worst_h, ti)
    assert worst_q <= ti["q_ref_mm3_min"] * 1.02, (worst_q, ti)
    assert any("进给优化（ADR-0232）" in c["text"] and c["level"] == "info" for c in b["checks"])
    record(("优化后最大切屑厚度 ÷ 参照值（≤ 1）", "max chip thickness after optimisation / reference (≤ 1)"),
           max(1.0, worst_h / ti["h_ref_mm"]), 1.0, tol=0.02, formula="不超程序里最重处的 f_z·sin φ（ADR-0232）")


def test_plunge_and_air_rules():
    """下刀段进给不变；走空段提到提速上限；max_increase = 1 时程序进给全部不变"""
    mv = [{"t": "rapid", "x": 30, "y": -15, "z": 5}, {"t": "feed", "x": 30, "y": -15, "z": -5, "f": 200.0},
          {"t": "feed", "x": 30, "y": -8, "z": -5, "f": F0},           # 走空（毛坯外）
          {"t": "feed", "x": 30, "y": 20, "z": -5, "f": F0},           # 切进毛坯：满槽
          {"t": "rapid", "x": 30, "y": 20, "z": 5}]
    b = _run({"max_increase": 1.5}, prog=_prog(mv))
    f = _feeds(b["gcode"])
    assert 200.0 in f and 900.0 in f
    assert b["feed_opt"]["air"] >= 1
    same = _run({"max_increase": 1.0}, prog=_prog(mv))
    assert sorted(set(_feeds(same["gcode"]))) == sorted(set(_feeds(_run(prog=_prog(mv))["gcode"])))


def test_chip_target_lowers_full_slot():
    """给每齿切屑厚度目标小于程序里的值：满槽段降到 chip_mm · z · n"""
    mv = [{"t": "rapid", "x": 30, "y": -15, "z": 5}, {"t": "feed", "x": 30, "y": -15, "z": -5, "f": 200.0},
          {"t": "feed", "x": 30, "y": 25, "z": -5, "f": F0}, {"t": "rapid", "x": 30, "y": 25, "z": 5}]
    b = _run({"chip_mm": 0.04}, prog=_prog(mv))
    assert 0.04 * Z * RPM in _feeds(b["gcode"])
    assert b["feed_opt"]["lowered"] >= 1


def test_unknowns_and_opt_out():
    """示例机床没写最大切削进给：报未知；工序 feed_opt: false 不改；倾斜面工序：报未知、不优化；设置非法：计算失败"""
    b = _run({"max_increase": 1.5})
    assert any(c["level"] == "unknown" and "进给优化" in c["text"] and "最大切削进给" in c["text"] for c in b["checks"])
    off = _run({"max_increase": 1.5}, prog=_prog(feed_opt=False))
    assert max(_feeds(off["gcode"])) == F0 and off["feed_opt"]["raised"] == 0
    assert FO.options({"max_increase": 2})["round_mm_min"] == 10.0
    pr = _prog()
    pr["ops"][0]["frame"] = {"origin": [0, 0, 0]}
    p2, info, notes = cam._feed_opt(pr, M.get("EX-VMC"), {"feed_opt": {}}, {1: {"kind": "endmill", "d": D}}, {1: {"flutes": Z}},
                                    {"box": STOCK, "top": 0.0})
    assert p2 is pr and info is None and notes[0]["level"] == "unknown" and "倾斜面" in notes[0]["text"]
    with pytest.raises(FO.FeedOptError):
        FO.options({"max_increase": 0.5})
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": _prog(), "stock": {"box": STOCK, "height": 20}, "feed_opt": {"air_f_mm_min": -1}})
    assert r.get("status") == "failed" or "data" not in r or not r["data"].get("programs")


def test_pieces_merge_short():
    """分段：短于最短长度的段并到进给相近的邻段（取小的）"""
    s = np.linspace(0, 20, 41)
    r = np.where((s > 9) & (s < 10), 800.0, 1200.0)
    pcs = FO._pieces(s, r, 5.0)
    assert pcs == [(10.0, 800.0), (20.0, 1200.0)]                 # 1 mm 的慢段并进前面那段：前面整段都按慢的走
    r2 = np.where(s < 10, 800.0, 1200.0)
    pcs2 = FO._pieces(s, r2, 5.0)
    assert [v for _e, v in pcs2] == [800.0, 1200.0] and pcs2[0][0] == pytest.approx(10.0)   # 分界在提速的第一个刀位上（慢段多走半个间距）


@pytest.mark.freecad
def test_ui_feedopt_property():
    """工作台：作业 FeedOpt = 1.5 时设置里带 feed_opt，算出的程序里有比工序设定更高的进给"""
    from pathlib import Path

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    doc = App.newDocument("feedopt0231")
    try:
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        s = CO.setups(job)[0]
        CO.add_op(s, "pocket")
        assert job.FeedOpt == 0.0 and "feed_opt" not in CO.build_setup(job)
        job.FeedOpt = 1.5
        setup = CO.build_setup(job)
        assert setup["feed_opt"] == {"max_increase": 1.5}
        r = cam.run(setup)
        p = r["data"]["programs"][0]
        assert "feed_opt" in p
    finally:
        App.closeDocument(doc.Name)
