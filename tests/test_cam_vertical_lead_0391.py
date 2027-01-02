"""ADR-0391：外轮廓竖直切入 / 切出圆弧。修之前 lead_arcs 没有 vr、连接设置没有 lead_vr_mm，全红；修之后绿。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import machines, sim
from analysis.cam import paths as P

VMC = machines.get("EX-VMC")
LOOP = [(50, -5), (105, -5), (105, 65), (-5, 65), (-5, -5), (50, -5)]


def _mv():
    mv = [{"t": "rapid", "x": 50, "y": -5, "z": 5.0}, {"t": "rapid", "x": 50, "y": -5, "z": 2.0}]
    for z in (-5.0, -10.0):
        mv.append({"t": "feed", "x": 50, "y": -5, "z": z, "f": 200.0})
        mv += [{"t": "feed", "x": x, "y": y, "z": z, "f": 600.0} for x, y in LOOP[1:]]
    return mv


@pytest.mark.parametrize("comp", [None, "wear"])
def test_vertical_arcs_geometry(comp):
    """R5 水平切入 + R3 竖直切入：竖直圆弧各点在竖直面里、到圆心（落点上方 3）的距离 = 3；落到水平切入起点时水平、
    与水平切入同向；切出竖直圆弧同样；vr = 0 与原来逐点一样；零件上没切到"""
    base = P.lead_arcs(_mv(), 5.0, comp=comp)
    assert P.lead_arcs(_mv(), 5.0, comp=comp, vr=0.0) == base
    out = P.lead_arcs(_mv(), 5.0, comp=comp, vr=3.0)
    k = 18
    ins = [i for i in range(1, len(out) - k) if out[i].get("lead") and not out[i - 1].get("lead")
           and all(out[j]["z"] < out[j - 1]["z"] - 1e-12 for j in range(i + 1, i + k))]
    assert len(ins) == 2
    for i in ins:
        arc = out[i:i + k]
        E0, z = (arc[-1]["x"], arc[-1]["y"]), arc[-1]["z"]
        c = (E0[0], E0[1], z + 3.0)
        assert max(abs(math.dist((m["x"], m["y"], m["z"]), c) - 3.0) for m in arc) < 1e-9
        a, b = arc[-2], arc[-1]
        nxt = out[i + k]
        d_end = np.array([b["x"] - a["x"], b["y"] - a["y"]])
        d_next = np.array([nxt["x"] - b["x"], nxt["y"] - b["y"]])
        assert d_end @ d_next / np.linalg.norm(d_end) / np.linalg.norm(d_next) > 0.99     # 与水平切入同向（相切）
        assert (b["z"] - a["z"]) / math.hypot(*d_end) > -0.1                             # 到底时接近水平
    prog = {"number": 1, "title": "t", "ops": [{"tool": {"n": 1, "d": 10.0}, "spindle": {"rpm": 3000}, "safe": 5.0, "moves": out}]}
    s = sim.simulate_mill(sim.parse(cam.post.post(prog, VMC), VMC), {"box": [-20, -20, 120, 80], "top": 0.0},
                          {1: {"kind": "endmill", "d": 10.0}}, h=0.1)
    X, Y = np.meshgrid(s["x"], s["y"], indexing="ij")
    part = (X > 0.1) & (X < 99.9) & (Y > 0.1) & (Y < 59.9)
    assert float(s["H"][part].min()) == pytest.approx(0.0)


def test_vertical_exit_arc():
    """切出：水平切出后竖直圆弧抬起 3（终点在切出方向前方 3、高 +3），再快速抬刀"""
    out = P.lead_arcs(_mv(), 5.0, vr=3.0)
    ups = [i for i in range(1, len(out)) if out[i]["t"] == "rapid" and out[i - 1]["t"] == "feed" and out[i]["z"] == 5.0]
    assert len(ups) == 2
    for i in ups:
        top = out[i - 1]
        assert top["z"] == pytest.approx(-5.0 + 3.0) or top["z"] == pytest.approx(-10.0 + 3.0)


def test_link_spec_vr():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    assert CO.link_spec(SimpleNamespace(Label="外轮廓", LinkLeadVR=2.5)) == {"lead_vr_mm": 2.5}
    with pytest.raises(CO.CamObjError):
        CO.link_spec(SimpleNamespace(Label="外轮廓", LinkLeadVR=-1.0))


@pytest.mark.freecad
def test_freecad_profile_vertical_lead():
    """FreeCAD 外轮廓（100×60×10 块，Ø10，分两层）：竖直切入切出 R3——每层一段竖直圆弧下、一段抬；机床仿真通过，零件没切到"""
    import FreeCAD  # noqa: F401  先载 FreeCAD 再载 Part
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    shape = Part.makeBox(100, 60, 10)
    em = TL.get(TL.load(), "EM10")
    spec = {"type": "profile", "tool": em, "number": 1, "rpm": 4000, "feed_mm_min": 600, "plunge_mm_min": 200, "step_down_mm": 5}
    p0, stock = cam_fc.program(shape, [spec])
    p1, _ = cam_fc.program(shape, [{**spec, "link": {"lead_vr_mm": 3.0}}])
    mv0, mv1 = p0["ops"][0]["moves"], p1["ops"][0]["moves"]
    vert = [m for m in mv1 if m.get("lead") and m["t"] == "feed"]
    assert len(vert) > len([m for m in mv0 if m.get("lead")])
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": p1, "stock": stock, "post": "fanuc",
                 "machine_sim": {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}})
    q = r["data"]["programs"][0]
    assert q["release"] is not None, [c["text"] for c in q["checks"] if c["level"] == "error"]
    s = sim.simulate_mill(sim.parse(q["gcode"], VMC), {"box": stock["box"], "top": 0.0}, {1: {"kind": "endmill", "d": 10.0}}, h=0.1)
    X, Y = np.meshgrid(s["x"], s["y"], indexing="ij")
    part = (X > 0.1) & (X < 99.9) & (Y > 0.1) & (Y < 59.9)
    assert float(s["H"][part].min()) == pytest.approx(0.0)
