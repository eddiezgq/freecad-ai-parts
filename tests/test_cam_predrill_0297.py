"""问渠CAM 2.5 轴工序的预钻孔下刀（ADR-0297，对标清单 A14）：下刀点先钻孔，铣刀在孔里直插。
标准题：孔位 = 下面有料的下刀点、同一点取最深；钻尖深度 = 最深下刀 z − 加深；钻头不大于铣刀；非中心切削刀要求加深 ≥ 钻尖锥高。"""

from __future__ import annotations

import itertools
import math

import pytest

from analysis.cam import links2d as L


def _strip(z2=-6.0):
    """两层：第一层在 (0,0) 下刀到 Z−3 走一圈 40×10 的带子，第二层同一点下刀到 z2；再到 (60,0) 下刀到 −3"""
    return [{"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": -3, "f": 200},
            {"t": "feed", "x": 40, "y": 0, "z": -3, "f": 600}, {"t": "feed", "x": 40, "y": 10, "z": -3, "f": 600},
            {"t": "feed", "x": 0, "y": 10, "z": -3, "f": 600}, {"t": "rapid", "x": 0, "y": 10, "z": 5},
            {"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": z2, "f": 200},
            {"t": "feed", "x": 40, "y": 0, "z": z2, "f": 600}, {"t": "rapid", "x": 40, "y": 0, "z": 5},
            {"t": "rapid", "x": 60, "y": 0, "z": 5}, {"t": "feed", "x": 60, "y": 0, "z": -3, "f": 200},
            {"t": "feed", "x": 70, "y": 0, "z": -3, "f": 600}, {"t": "rapid", "x": 70, "y": 0, "z": 5}]


def test_predrill_holes_standard_case():
    mv = _strip()
    out, info = L.relink(mv, d=10, entry="predrill")
    assert out == mv                                            # 刀路不变：孔里直插
    assert info["predrill"] == 3 and info["plunge_left"] == 0
    assert info["holes"] == [(0.0, 0.0, -6.0), (60.0, 0.0, -3.0)]   # 同一点两层只钻一个孔，到最深的 −6


def test_predrill_skips_air_and_keeps_feed_height():
    mv = [{"t": "rapid", "x": -10, "y": 5, "z": 5}, {"t": "feed", "x": -10, "y": 5, "z": -3, "f": 200},
          {"t": "feed", "x": 50, "y": 5, "z": -3, "f": 600}, {"t": "rapid", "x": 50, "y": 5, "z": 5}]
    _, info = L.relink(mv, d=10, entry="predrill", stock_box=(0, 0, 40, 10))
    assert info["holes"] == [] and info["predrill"] == 0      # 毛坯外下刀：下面没料，不钻
    out, info = L.relink(_strip(), d=10, entry="predrill", feed_height=True, clear=1.0)
    rap = [m for m in out if m["t"] == "rapid" and m["x"] == 0 and m["y"] == 0]
    assert [round(m["z"], 9) for m in rap] == [5, 1.0, 5, -2.0]   # 进给高度照常：孔上方 1 mm 起进给
    assert info["holes"][0] == (0.0, 0.0, -6.0)


def test_link_spec_accepts_predrill():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    op = SimpleNamespace(Label="型腔", LinkEntry="predrill")
    assert CO.link_spec(op) == {"entry": "predrill"}


def _spec(d=10.0, center=True, drill="DR9", extra=0.0, peck=0.0):
    from analysis.cam import tools as TL

    lib = TL.load()
    em = {**TL.get(lib, "EM10"), "diameter_mm": d, "center_cutting": center}
    return {"type": "pocket", "title": "型腔", "tool": em, "number": 1,
            "link": {"entry": "predrill", "predrill": {"tool": TL.get(lib, drill), "number": 7, "rpm": 2600, "feed_mm_min": 520,
                                                      "extra_mm": extra, "peck_mm": peck}}}


def test_predrill_op_depth_and_checks():
    from freecad_addon.fc import cam_fc

    op = cam_fc.predrill_op(_spec(), [(0.0, 0.0, -6.0), (60.0, 0.0, -3.0)], 0.0, "型腔")
    dr = [m for m in op["moves"] if m["t"] == "drill"]
    assert sorted((m["x"], m["z"]) for m in dr) == [(0.0, -6.0), (60.0, -3.0)]      # 钻尖到最深的下刀深度
    assert all(m["r"] == pytest.approx(2.0) and m["q"] == 0.0 for m in dr)
    assert op["spindle"]["rpm"] == 2600 and op["tool"]["d"] == pytest.approx(9.0) and op["title"] == "型腔 预钻孔"
    op = cam_fc.predrill_op(_spec(extra=1.5, peck=2.0), [(0.0, 0.0, -6.0)], 0.0, "型腔")
    assert [(m["z"], m["q"]) for m in op["moves"] if m["t"] == "drill"] == [(-7.5, 2.0)]
    with pytest.raises(cam_fc.CamFcError, match="比铣刀"):
        cam_fc.predrill_op(_spec(d=8.0), [(0.0, 0.0, -6.0)], 0.0, "型腔")
    with pytest.raises(cam_fc.CamFcError, match="钻头"):
        cam_fc.predrill_op(_spec(drill="EM10"), [(0.0, 0.0, -6.0)], 0.0, "型腔")
    cone = 4.5 / math.tan(math.radians(118 / 2))                # DR9：钻尖锥高 = r / tan(顶角/2) ≈ 2.704
    with pytest.raises(cam_fc.CamFcError, match=f"{cone:.2f}"):
        cam_fc.predrill_op(_spec(center=False, extra=1.0), [(0.0, 0.0, -6.0)], 0.0, "型腔")
    op = cam_fc.predrill_op(_spec(center=False, extra=2.8), [(0.0, 0.0, -6.0)], 0.0, "型腔")
    assert [m["z"] for m in op["moves"] if m["t"] == "drill"] == [pytest.approx(-8.8)]


# ---------------------------------------------------------------- FreeCAD 端到端
def _two_pockets():
    import FreeCAD
    import Part

    blk = Part.makeBox(120, 80, 30)
    return blk.cut(Part.makeBox(40, 30, 12, FreeCAD.Vector(10, 25, 18))).cut(Part.makeBox(40, 30, 12, FreeCAD.Vector(70, 25, 18)))


@pytest.mark.freecad
def test_freecad_pocket_predrill_end_to_end():
    """双型腔件：预钻孔下刀在型腔前加一道钻孔；铣刀的每次扎料都落在钻好的孔里；仿真无过切、机床仿真通过、出正式程序"""
    import numpy as np

    from analysis import cam
    from analysis.cam import machines, sim
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    shape = _two_pockets()
    lib = TL.load()
    em = TL.get(lib, "EM10")
    spec = {"type": "pocket", "tool": em, "number": 1, "rpm": 4000, "feed_mm_min": 600, "plunge_mm_min": 200, "step_down_mm": 3,
            "link": {"entry": "predrill", "predrill": {"tool": TL.get(lib, "DR9"), "number": 2, "rpm": 2600, "feed_mm_min": 520}}}
    prog, stock = cam_fc.program(shape, [spec])
    assert prog["ops"][0]["title"].endswith("预钻孔") and len(prog["ops"]) == 2
    holes = [(m["x"], m["y"], m["z"]) for m in prog["ops"][0]["moves"] if m["t"] == "drill"]
    assert 2 <= len(holes) <= 4 and all(z == pytest.approx(-12.0, abs=1e-6) for *_, z in holes)
    # 铣刀每次下刀（同 XY、往下的进给，下面有料）都在某个孔的轴线上
    mv = prog["ops"][1]["moves"]
    downs = [(b["x"], b["y"]) for a, b in itertools.pairwise(mv) if b["t"] == "feed" and "x" in a
             and math.dist((a["x"], a["y"]), (b["x"], b["y"])) < 1e-6 and b["z"] < a["z"] - 1e-6]
    assert downs and all(any(math.dist(p, h[:2]) < 1e-3 for h in holes) for p in downs)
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
    assert float((s["H"] - np.where(pocket, -12.0, 0.0))[inside].min()) >= -0.02     # 不过切（钻尖锥在型腔底之上）
    print(p["time"])
