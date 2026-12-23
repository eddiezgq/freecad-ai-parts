"""问渠CAM 三维开粗的预钻孔下刀（ADR-0298，对标清单 B1）：每层每个区域在起点直插，下刀点先钻孔。
标准题：孔位 = 下刀点、同一 XY 取最深、毛坯顶以上不记；下刀动作与直插逐点相同。"""

from __future__ import annotations

import itertools
import math

import pytest

from analysis.cam import rough3d as R3


def _res(start, end):
    return {"HelixCenterPoint": start, "StartPoint": start, "AdaptivePaths": [(R3.CUT, [start, end])]}


def _level(z, z_above, ramp, holes=None):
    res = [_res((10.0, 0.0), (20.0, 0.0))] + ([_res((40.0, 0.0), (50.0, 0.0))] if z > -3 else [])
    return R3.level_moves(res, z, z_above, safe=5.0, f=600, f_plunge=200, ramp=ramp, holes=holes)


def test_rough3d_predrill_holes_standard_case():
    holes: list = []
    pd = _level(-2.0, 0.0, "predrill", holes) + _level(-4.0, -2.0, "predrill", holes)
    pl = _level(-2.0, 0.0, "plunge") + _level(-4.0, -2.0, "plunge")
    assert pd == pl                                                       # 刀路与直插逐点相同
    assert holes == [(10.0, 0.0, -2.0), (40.0, 0.0, -2.0), (10.0, 0.0, -4.0)]
    assert R3.merge_holes(holes, 0.0) == [(10.0, 0.0, -4.0), (40.0, 0.0, -2.0)]   # 同一点只钻一个孔，到最深
    assert R3.merge_holes([(1.0, 2.0, 0.0), (3.0, 4.0, 0.5), (5.0, 6.0, -1.0)], 0.0) == [(5.0, 6.0, -1.0)]   # 毛坯顶以上不钻
    hx: list = []
    _level(-2.0, 0.0, "helix", hx)
    assert hx == []                                                       # 螺旋下刀不记孔


def test_rough3d_spec_accepts_predrill():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    op = SimpleNamespace(Label="开粗", RampType="predrill")
    assert CO.rough3d_spec(op) == {"ramp_type": "predrill"}
    with pytest.raises(CO.CamObjError):
        CO.rough3d_spec(SimpleNamespace(Label="开粗", RampType="ramp"))


# ---------------------------------------------------------------- FreeCAD 端到端
def _two_pockets():
    import FreeCAD
    import Part

    blk = Part.makeBox(120, 80, 30)
    return blk.cut(Part.makeBox(40, 30, 12, FreeCAD.Vector(10, 25, 18))).cut(Part.makeBox(40, 30, 12, FreeCAD.Vector(70, 25, 18)))


@pytest.mark.freecad
def test_freecad_rough3d_predrill_end_to_end():
    """双型腔件三维开粗：前面多一道预钻孔；每个孔都在开粗某次下刀的轴线上、深度 = 那里最深的下刀（已清区域里的再下刀不钻）；仿真无过切、出正式程序"""
    import numpy as np

    from analysis import cam
    from analysis.cam import machines, sim
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    shape = _two_pockets()
    lib = TL.load()
    spec = {"type": "rough3d", "tool": TL.get(lib, "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 300,
            "step_down_mm": 4.0, "step_over_pct": 20, "stock_to_leave": 0.3, "tolerance_mm": 0.2, "ramp_type": "predrill",
            "link": {"entry": "predrill", "predrill": {"tool": TL.get(lib, "DR9"), "number": 2, "rpm": 2600, "feed_mm_min": 520}}}
    prog, stock = cam_fc.program(shape, [spec])
    assert len(prog["ops"]) == 2 and prog["ops"][0]["title"].endswith("预钻孔")
    holes = [(m["x"], m["y"], m["z"]) for m in prog["ops"][0]["moves"] if m["t"] == "drill"]
    mv = prog["ops"][1]["moves"]
    downs = [(b["x"], b["y"], b["z"]) for a, b in itertools.pairwise(mv) if b["t"] == "feed" and a["t"] == "rapid"
             and math.dist((a["x"], a["y"]), (b["x"], b["y"])) < 1e-6 and b["z"] < a["z"] - 1e-6]
    assert holes and downs and len(holes) <= len(downs)
    for x, y, z in holes:                                     # 孔深 = 这个点最深的一次下刀
        zs = [d[2] for d in downs if math.dist((x, y), d[:2]) < 1e-3]
        assert zs and z == pytest.approx(min(zs), abs=1e-6)
    assert all(-12.0 + 0.3 - 1e-6 <= z < 0 for *_, z in holes)
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": stock, "post": "fanuc",
                 "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120},
                                                                         "2": {"tool": "DR9", "length_mm": 130}}}})
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert "G81" in p["release"]["text"] or "G81" in p["gcode"]
    s = sim.simulate_mill(sim.parse(p["gcode"], machines.get("EX-VMC")), {"box": stock["box"], "top": 0.0},
                          {1: {"kind": "endmill", "d": 10.0}, 2: {"kind": "drill", "d": 9.0, "tip_angle": 118.0}})
    X, Y = np.meshgrid(s["x"], s["y"], indexing="ij")
    pocket = (((X > 10) & (X < 50)) | ((X > 70) & (X < 110))) & (Y > 25) & (Y < 55)
    inside = (X > 0.05) & (X < 119.95) & (Y > 0.05) & (Y < 79.95)
    assert float((s["H"] - np.where(pocket, -12.0, 0.0))[inside].min()) >= -0.02     # 不过切
    print(len(holes), p["time"])
