"""M49 P1 包 K1：程序模式与零件比对（书 10 章②、14 章③）——给了零件网格（程序坐标的三角形）就逐格比对过切、残留；
切入切出圆弧在凹角切进零件要报过切错误、不出正式程序（原来只记“没有目标形状”，照样出程序）。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis import cam
from analysis.cam import paths as P
from analysis.cam import sim
from tests.verification import record, record_verdict

R = 5.0
LOOP = [(35, 25), (35, 45), (-5, 45), (-5, -5), (65, -5), (65, 25), (35, 25)]   # L 形零件外轮廓的刀心路径（逆时针），从凹角起


def _l_part(z=0.0):
    """L 形零件顶面（0..60 × 0..20 加 0..30 × 20..40），Z0 在顶面"""
    T = []
    for x0, y0, x1, y1 in ((0, 0, 60, 20), (0, 20, 30, 40)):
        T += [[[x0, y0, z], [x1, y0, z], [x1, y1, z]], [[x0, y0, z], [x1, y1, z], [x0, y1, z]]]
    return T


def _contour(depth=5.0, loop=LOOP):
    return ([{"t": "rapid", "x": loop[0][0], "y": loop[0][1], "z": 5}, {"t": "feed", "x": loop[0][0], "y": loop[0][1], "z": -depth, "f": 200}]
            + [{"t": "feed", "x": x, "y": y, "z": -depth, "f": 600} for x, y in loop[1:]]
            + [{"t": "rapid", "x": loop[0][0], "y": loop[0][1], "z": 5}])


def _run(moves, tris=None, **kw):
    prog = {"number": 6001, "title": "t", "ops": [{"tool": {"n": 1, "d": 2 * R, "kind": "endmill", "name": "EM10", "flutes": 4},
                                                  "spindle": {"rpm": 3000}, "safe": 5.0, "moves": moves}]}
    r = cam.run({"mode": "program", "machine": "EX-VMC", "kienzle": "C45E", "program": prog, "stock": {"box": [-10, -10, 70, 50], "height": 20},
                 **({"target_triangles": tris} if tris is not None else {}), **kw})
    assert r["status"] == "ok", r.get("messages")
    return r["data"]["programs"][0]


def test_mesh_height_matches_plane_and_marks_walls():
    """斜面三角形 z = 0.1x − 0.2y 上各格心高度与解析值一致；顶面边缘的陡壁格为 NaN，没有三角形的格为 −inf"""
    xs = ys = np.arange(0.05, 10, 0.1)
    tri = [[[0, 0, 0], [10, 0, 1], [0, 10, -2]], [[10, 0, 1], [10, 10, -1], [0, 10, -2]]]
    H = sim.mesh_height(tri, xs, ys)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    worst = float(np.nanmax(np.abs(H - (0.1 * X - 0.2 * Y))))
    record(("零件网格高度（斜面，格心取值）", "part mesh height on a sloped plane (cell centres)"), worst, 0.0, tol=1e-9, unit="mm",
           formula="barycentric interpolation vs z = 0.1x − 0.2y")
    assert worst < 1e-9 and not np.isnan(H).any()
    H = sim.mesh_height(_l_part(), np.arange(-9.75, 70, 0.5), np.arange(-9.75, 50, 0.5))
    assert np.isinf(H[0, 0]) and np.isnan(H).sum() > 0 and np.nanmax(H) == 0.0


def test_lead_arc_gouge_at_concave_corner_is_error():
    """书 10 章②：L 形零件外轮廓从凹角起刀，加圆弧切入切出（半径 5）——圆弧切进零件 5 mm：报过切错误、不出正式程序；
    不加圆弧的同一轮廓不过切（轮廓刀心离零件一个半径）"""
    p = _run(_contour(), _l_part())
    assert p["sim"]["over_cells"] == 0 and not [c for c in p["checks"] if c["level"] == "error"]
    assert "外来刀路没有目标形状，过切 / 残留没有比对（看仿真结果确认）" not in [c["text"] for c in p["checks"]]
    q = _run(P.lead_arcs(_contour(), R), _l_part(), post="fanuc")
    err = [c["text"] for c in q["checks"] if c["level"] == "error"]
    assert q["sim"]["over_cells"] > 0 and any(t.startswith("过切：") for t in err), err
    record(("凹角圆弧切入切进零件的深度", "lead-in arc gouge depth at a concave corner"), -q["sim"]["dev_min_mm"], 5.0, tol=1e-6,
           unit="mm", formula="contour depth 5 mm, part top Z0")
    assert q["sim"]["dev_min_mm"] == pytest.approx(-5.0)
    assert q["release"] is None
    record_verdict(("凹角圆弧切入切进零件：报过切、不出程序", "lead-in arc into the part at a concave corner: overcut, withheld"),
                   "fail", "fail")


def test_residual_on_part_is_warned_with_amount():
    """面铣只铣到 Z−0.5、零件顶面在 Z−1（留 0.5）：报残留与最大值；与零件比对只看得到的面，另列一条未知"""
    tri = [[[0, 0, -1.0], [60, 0, -1.0], [60, 40, -1.0]], [[0, 0, -1.0], [60, 40, -1.0], [0, 40, -1.0]]]
    rows = [{"t": "feed", "x": x, "y": y, "z": -0.5, "f": 800} for k, y in enumerate(np.arange(-2, 43, 8.0))
            for x in ((-8, 68) if k % 2 == 0 else (68, -8))]
    mv = [{"t": "rapid", "x": -8, "y": -2, "z": 5}, {"t": "feed", "x": -8, "y": -2, "z": -0.5, "f": 300}, *rows,
          {"t": "rapid", "x": rows[-1]["x"], "y": rows[-1]["y"], "z": 5}]
    p = _run(mv, tri)
    w = [c["text"] for c in p["checks"] if c["text"].startswith("残留：")]
    assert len(w) == 1 and "最多 0.500 mm" in w[0], w
    assert p["sim"]["dev_max_mm"] == pytest.approx(0.5, abs=1e-6) and p["sim"]["over_cells"] == 0
    assert any(c["level"] == "unknown" and c["text"].startswith("与零件比对只看从上往下看得到的面") for c in p["checks"])


def test_without_mesh_keeps_unknown():
    """没给零件网格：照旧列“没有目标形状”未知，不比对"""
    p = _run(_contour())
    assert "外来刀路没有目标形状，过切 / 残留没有比对（看仿真结果确认）" in [c["text"] for c in p["checks"]]
    assert "over_cells" not in p["sim"]


@pytest.mark.freecad
def test_freecad_job_is_compared_with_part():
    """FreeCAD 作业：计算时把零件三角化带上，自适应开粗型腔与零件逐格比对——不过切；不再列“没有目标形状”"""
    import json

    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camk1")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = Part.makeBox(100, 60, 30).cut(Part.makeBox(40, 20, 8, App.Vector(30, 20, 22)))
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        job.ToolLengths = json.dumps({"EM10": 120})
        op = CO.add_op(CO.setups(job)[0], "adaptive")
        CO.confirm(op)
        p = CO.calculate(job)["data"]["programs"][0]
        texts = [c["text"] for c in p["checks"]]
        assert "外来刀路没有目标形状，过切 / 残留没有比对（看仿真结果确认）" not in texts
        assert any(t.startswith("与零件比对只看从上往下看得到的面") for t in texts)
        assert p["sim"]["over_cells"] == 0 and not [t for t in texts if t.startswith("过切")]
    finally:
        App.closeDocument(doc.Name)
