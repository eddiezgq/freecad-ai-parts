"""ADR-0239：铸锻件毛坯的仿形粗车（对标清单 D5）"""

import itertools
import math

import pytest

import analysis
from analysis.cam import paths as P
from tests.verification import record

SHAFT = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60], [35, 25], [30, 30]], "chamfer_mm": 1,
         "kienzle": "C45E", "item": "测试轴"}


def test_offset_profile_is_minkowski():
    """均匀偏置：直线段上多出 δ、两端伸出 δ、轴肩外角是半径 δ 的圆弧（45° 方向上离角点正好 δ）"""
    prof = [(0.0, 20.0), (10.0, 20.0), (10.0, 30.0), (20.0, 30.0)]
    off = P.offset_profile(prof, 2.0)
    assert P.d_at(off, 5.0) == pytest.approx(24.0, abs=2e-3) and P.d_at(off, 15.0) == pytest.approx(34.0, abs=2e-3)   # 轮廓化简容差 1e-3
    assert off[0][0] == pytest.approx(-2.0) and off[-1][0] == pytest.approx(22.0, abs=0.05)
    z = 10.0 - 2.0 * math.cos(math.radians(45))                     # 外角 (10, r15) 的圆弧：z = 10 − δcos45° 处 r = 15 + δsin45°
    assert P.d_at(off, z) / 2 == pytest.approx(15.0 + 2.0 * math.sin(math.radians(45)), abs=0.02)
    with pytest.raises(P.CamError):
        P.offset_profile(prof, 0.0)
    record(("仿形粗车：毛坯均匀偏置直线段", "pattern turning: uniform stock offset on a straight"), P.d_at(off, 5.0), 24.0, tol=2e-3,
           formula="d + 2δ")


@pytest.mark.parametrize("allow", [3.0, 6.0])
def test_cast_stock_program_clean(allow):
    """铸锻件毛坯（零件外形放大 3、6 mm）：粗车按仿形，每刀切深不超过粗车 ap；车完没有过切、没有残留；没有快移撞料"""
    r = analysis.run("cam", {**SHAFT, "stock_allow_mm": allow})
    assert r["status"] == "ok", r["messages"]
    for p in r["data"]["programs"]:
        assert "仿形粗车" in p["gcode"]
        assert p["sim"]["ap_max_mm"]["rough"] <= 2.5 + 1e-6
        assert p["sim"]["dev_min_mm"] > -0.01 and p["sim"]["under_mm"] < 0.05
        assert not [c for c in p["checks"] if c["level"] == "error"], [c["text"] for c in p["checks"]]


def test_pattern_fewer_air_than_bar():
    """同一根轴：余量 3 mm 的铸件比外接棒料（毛坯直径 = 铸件最大直径）粗车走的进给路程短"""
    from analysis import cam
    from analysis.cam import machines

    setup = {**SHAFT, "stock_allow_mm": 3.0}
    ctx = cam.turn_context(setup, machines.get("EX-LATHE"))
    sc = ctx["sides"][0]
    pat = P.turn_pattern(sc["tgt"], sc["stock"], 2.5, 0.25)
    bar = P.turn_rough(sc["tgt"], ctx["stock_d"], 2.5, 0.25)

    def feed_len(mv):
        pts = [(m["z"], m["x"] / 2, m["t"]) for m in mv if "x" in m]
        return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in itertools.pairwise(pts) if b[2] == "feed")

    assert feed_len(pat) < feed_len(bar)


def test_stock_profile_validation():
    """毛坯轮廓比零件细、没到零件右端：计算失败并说明"""
    thin = analysis.run("cam", {**SHAFT, "stock_profile": [[-2, 38], [157, 38]]})
    assert thin["status"] == "failed" and "比零件还细" in thin["messages"][0]
    short = analysis.run("cam", {**SHAFT, "stock_profile": [[-2, 46], [150, 46]]})
    assert short["status"] == "failed" and "右端" in short["messages"][0]
    ok = analysis.run("cam", {**SHAFT, "stock_profile": [[-2, 46], [157, 46]]})
    assert ok["status"] == "ok"


@pytest.mark.freecad
def test_workbench_stock_allow():
    """工作台：车削作业 StockAllow 缺省 0（棒料）；填 3 后设置里带 stock_allow_mm"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("pattern0239")
    try:
        m = doc.addObject("Part::Feature", "Shaft")
        m.Shape = Part.makeCylinder(15, 40).fuse(Part.makeCylinder(20, 60, App.Vector(0, 0, 40)))
        doc.recompute()
        job = CO.new_job(doc, m, "turn")
        assert job.StockAllow == 0.0 and "stock_allow_mm" not in CO.turn_setup(job)
        job.StockAllow = 3.0
        assert CO.turn_setup(job)["stock_allow_mm"] == 3.0
    finally:
        App.closeDocument(doc.Name)
