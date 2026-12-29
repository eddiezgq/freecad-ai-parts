"""ADR-0345：2.5 轴避让区自动绕行；刀路连接不再从避让区上方低空越过"""

import itertools
import math
from pathlib import Path

import numpy as np
import pytest

from analysis.cam import links2d as LK
from analysis.cam import region2d as RG
from analysis.cam.boundary import poly_sd
from tests.verification import record, record_verdict

SQ = [[15, 5], [25, 5], [25, 15], [15, 15]]       # 避让区 [15, 25] × [5, 15]
SAFE = 5.0
R, CLR, TOL = 3.0, 1.0, 0.01


def _zig(ys, z=-2.0, x0=0.0, x1=40.0):
    """之字形面铣：一层，行距 = ys 间隔，行间按进给横移"""
    mv = [{"t": "rapid", "x": x0, "y": ys[0], "z": SAFE}, {"t": "rapid", "x": x0, "y": ys[0], "z": 1.0},
          {"t": "feed", "x": x0, "y": ys[0], "z": z, "f": 300.0}]
    for i, y in enumerate(ys):
        a, b = (x0, x1) if i % 2 == 0 else (x1, x0)
        if i:
            mv.append({"t": "feed", "x": a, "y": y, "z": z, "f": 1000.0})
        mv.append({"t": "feed", "x": b, "y": y, "z": z, "f": 1000.0})
    mv.append({"t": "rapid", "x": mv[-1]["x"], "y": ys[-1], "z": SAFE})
    return mv


def _dense_low(mv, safe=SAFE, ds=0.05):
    """低于安全高度的动作加密成点（XY）"""
    pts, pv = [], None
    for m in mv:
        if "x" not in m:
            continue
        if pv is not None:
            a = np.array([pv["x"], pv["y"], pv["z"]], float)
            b = np.array([m["x"], m["y"], m["z"]], float)
            n = max(1, math.ceil(np.linalg.norm(b - a) / ds))
            for t in np.linspace(0, 1, n + 1):
                p = a + t * (b - a)
                if p[2] < safe - 1e-6:
                    pts.append(p[:2])
        pv = m
    return np.array(pts)


ROWS = [0.0, 4.0, 8.0, 12.0, 16.0, 20.0]


# ---------------------------------------------------------------- 纯函数
def test_zigzag_detours_around_square():
    """之字形 6 行（行距 4）穿过方形避让区：4 处断开都在切削深度绕过去，快移从 15 条减到 3 条；
    绕行点离方形 ≥ R + 间隙，沿等距线的点不超过 R + 间隙 + 公差/4；加密后没有低于安全高度的点进避让区"""
    reg = RG.Region(R, avoid=[SQ], clear=CLR)
    mv = _zig(ROWS)
    lift, li = RG.clip_moves(mv, reg, top=0.0)
    out, info = RG.clip_moves(mv, reg, top=0.0, link="around", tol=TOL)
    assert info == {"cuts": 4, "detours": 4} and li == {"cuts": 4, "detours": 0}
    n_rapid = sum(m["t"] == "rapid" for m in out)
    assert n_rapid == 3 and sum(m["t"] == "rapid" for m in lift) == 15
    record(("避让区绕行：快移条数（原 15）", "avoid detour: rapid moves (15 before)"), n_rapid, 3, tol=0, rel=False, unit="")
    D = np.array([[m["x"], m["y"]] for m in out if m.get("detour")])
    dist = -poly_sd([np.array(SQ, float)], D)
    assert dist.min() >= R + CLR - 1e-6
    on_line = dist[dist < R + CLR + R / 8]                       # 沿等距线走的点（k = 0）
    assert len(on_line) > 20 and on_line.max() <= R + CLR + TOL / 4 + 1e-6
    record(("避让区绕行：离压板最近", "avoid detour: closest approach to the clamp"), float(dist.min()), R + CLR,
           tol=TOL / 4 + 1e-6, rel=False, unit="mm")
    P = _dense_low(out)
    inside = -poly_sd([np.array(SQ, float)], P) < R + CLR - 1e-6
    record_verdict(("避让区绕行：加密后没有点进避让区", "avoid detour: no densified point inside the avoid zone"), int(inside.sum()), 0)


def test_detour_stays_in_own_cut_area():
    """绕行段刀盘上的点离原刀路（这一层水平进给）都不超过 R + 公差：不出本工序的切削范围"""
    reg = RG.Region(R, avoid=[SQ], clear=CLR)
    mv = _zig(ROWS)
    out, _ = RG.clip_moves(mv, reg, top=0.0, link="around", tol=TOL)
    segs = [(np.array([a["x"], a["y"]]), np.array([b["x"], b["y"]])) for a, b in itertools.pairwise(mv)
            if b["t"] == "feed" and a["z"] == b["z"] == -2.0]
    A = np.array([s[0] for s in segs])
    B = np.array([s[1] for s in segs])
    D = _dense_low([m for m in out if m.get("detour")], ds=0.2)
    th = np.linspace(0, 2 * math.pi, 72, endpoint=False)
    worst = 0.0
    for p in D:
        Q = p[None] + R * np.column_stack([np.cos(th), np.sin(th)])
        w = Q[:, None] - A[None]
        d = B - A
        t = np.clip((w * d[None]).sum(2) / np.maximum((d * d).sum(1), 1e-30)[None], 0, 1)
        e = np.linalg.norm(w - t[..., None] * d[None], axis=2).min(1)
        worst = max(worst, float(e.max()))
    assert worst <= R + TOL
    record(("避让区绕行：刀盘离原刀路最远", "avoid detour: farthest tool-disc point from the original path"), worst, R,
           tol=TOL, rel=False, unit="mm")


def test_cannot_go_around_full_width_clamp_lifts():
    """避让区横穿整个面（[15, 25] × [−10, 30]）：两边都出了切削范围，绕不过去，照旧抬刀；lift 与 ADR-0342 逐条相同"""
    wide = [[15, -10], [25, -10], [25, 30], [15, 30]]
    reg = RG.Region(R, avoid=[wide], clear=CLR)
    mv = _zig(ROWS)
    out, info = RG.clip_moves(mv, reg, top=0.0, link="around")
    base, _ = RG.clip_moves(mv, reg, top=0.0)
    assert info["detours"] == 0 and info["cuts"] == 6 and out == base
    reg2 = RG.Region(R, avoid=[SQ], clear=CLR)
    a, _ = RG.clip_moves(mv, reg2, top=0.0)
    b, _ = RG.clip_moves(mv, reg2, top=0.0, link="lift")
    assert a == b and not any(m.get("detour") for m in a)
    with pytest.raises(ValueError):
        RG.clip_moves(mv, reg2, link="zigzag")


def test_boundary_break_does_not_detour():
    """加工边界（不是避让区）截断的地方不绕：断点不在避让区等距线上"""
    reg = RG.Region(R, polys=[[[-5, -5], [12, -5], [12, 25], [-5, 25]]], avoid=[[[30, 30], [32, 30], [32, 32]]], clear=CLR)
    _out, info = RG.clip_moves(_zig(ROWS), reg, top=0.0, link="around")
    assert info["detours"] == 0


def _line(y, z=-2.0):
    return [{"t": "rapid", "x": 0.0, "y": y, "z": SAFE}, {"t": "rapid", "x": 0.0, "y": y, "z": 1.0},
            {"t": "feed", "x": 0.0, "y": y, "z": z, "f": 300.0}, {"t": "feed", "x": 40.0, "y": y, "z": z, "f": 1000.0},
            {"t": "rapid", "x": 40.0, "y": y, "z": SAFE}]


def _in_avoid(mv, poly=SQ):
    P = _dense_low(mv)
    return int((-poly_sd([np.array(poly, float)], P) < R + CLR - 1e-6).sum()) if len(P) else 0


def test_minimum_retract_no_longer_crosses_clamp():
    """错一次补一测（修之前红、修之后绿）：ADR-0342 裁完再最小抬刀，原来抬到料顶 + 1 mm 平移穿过压板；
    传 blocked 后照常回安全高度"""
    reg = RG.Region(R, avoid=[SQ], clear=CLR)
    mv, _ = RG.clip_moves(_line(10.0), reg, top=0.0)
    old, oi = LK.relink(mv, d=2 * R, top=0.0, retract="minimum")
    assert oi["retract_min"] == 1 and _in_avoid(old) > 0              # 不传 blocked：这就是原来的漏洞
    new, ni = LK.relink(mv, d=2 * R, top=0.0, retract="minimum", blocked=reg.blocked)
    assert ni["retract_min"] == 0
    record_verdict(("最小抬刀不再低空穿过避让区", "minimum retract no longer crosses the avoid region low"), _in_avoid(new), 0)


def test_stay_down_no_longer_crosses_clamp():
    """错一次补一测：压板伸到毛坯外（下面没料），不抬刀原来直线平移穿过压板；传 blocked 后抬刀"""
    reg = RG.Region(R, avoid=[SQ], clear=CLR)
    mv, _ = RG.clip_moves(_line(12.0), reg, top=0.0)
    box = (0.0, 0.0, 40.0, 8.0)                                       # 毛坯只到 y = 8，y = 12 这一行下面没料
    old, oi = LK.relink(mv, d=2 * R, top=0.0, stay_down=50.0, stock_box=box)
    assert oi["stay_down"] == 1 and _in_avoid(old) > 0
    new, ni = LK.relink(mv, d=2 * R, top=0.0, stay_down=50.0, stock_box=box, blocked=reg.blocked)
    assert ni["stay_down"] == 0
    record_verdict(("不抬刀不再穿过避让区", "stay-down no longer crosses the avoid region"), _in_avoid(new), 0)


def test_blocked_geometry():
    reg = RG.Region(R, avoid=[SQ], clear=CLR)
    assert reg.blocked((0, 10), (40, 10)) and reg.blocked((0, 2), (40, 2))      # 离下边 3 < 4
    assert not reg.blocked((0, 0.5), (40, 0.5)) and not RG.Region(R).blocked((0, 10), (40, 10))


# ---------------------------------------------------------------- FreeCAD
def _job(name):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument(name)
    doc.UndoMode = 1
    m = doc.addObject("Part::Feature", "Step")
    m.Shape = Part.makeBox(60, 40, 20).cut(Part.makeBox(20, 15, 8, App.Vector(40, 25, 12)))
    doc.recompute()
    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
    job.StockTop = 1.0
    return doc, m, job, CO.setups(job)[0]


def _loop(doc, name, pts, z=20.0):
    import FreeCAD as App
    import Part

    o = doc.addObject("Part::Feature", name)
    o.Shape = Part.makePolygon([App.Vector(x, y, z) for x, y in pts + pts[:1]])
    doc.recompute()
    return o


@pytest.mark.freecad
def test_fc_face_avoid_around():
    """面铣（之字形）加压板 [20, 30] × [10, 20]：around 有绕行、快移比 lift 少、低于安全高度的刀位都在压板外；
    最小抬刀不再从压板上方低空过；自适应开粗设 around 报错"""
    import json

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, _m, job, s = _job("around0345a")
    try:
        op = CO.add_op(s, "face")
        op.FacePattern = "zigzag"
        clamp = [[20, 10], [30, 10], [30, 20], [20, 20]]
        op.AvoidSketches = [_loop(doc, "Clamp", clamp)]
        op.AvoidClear = 1.0
        op.LinkRetract = "minimum"
        CO.regenerate(op)
        lift = json.loads(op.Moves)
        op.AvoidLink = "around"
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        R0 = float(CO._mill_spec(job, op)["tool"]["diameter_mm"]) / 2
        safe = max(x["z"] for x in mv if x.get("t") == "rapid")
        assert any("绕过" in x.get("text", "") for x in mv)
        nr, nl = sum(x.get("t") == "rapid" for x in mv), sum(x.get("t") == "rapid" for x in lift)
        assert nr < nl
        record_verdict(("面铣绕过压板：快移少于抬刀越过", "face mill around the clamp: fewer rapids than lifting"), nr < nl, True)
        for prog in (mv, lift):
            P = _dense_low(prog, safe)
            margin = float(-poly_sd([np.array(clamp, float)], P).max())
            assert margin >= R0 + 1.0 - 0.01, margin
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        ad = CO.add_op(s, "adaptive")
        ad.AvoidSketches = [doc.getObject("Clamp")]
        ad.AvoidLink = "around"
        with pytest.raises(CO.CamObjError, match="不能绕过避让区"):
            CO.region_spec(ad)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_avoid_link_combo():
    """界面：面铣面板“加工边界”页有“碰到避让区”下拉，选绕过去、应用后属性是 around"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, _m, _j, s = _job("around0345g")
    try:
        op = CO.add_op(s, "face")
        pn = GP.edit(op)
        assert pn.bd_link.findData("around") >= 0
        pn.bd_link.setCurrentIndex(pn.bd_link.findData("around"))
        pn.apply()
        assert op.AvoidLink == "around"
    finally:
        App.closeDocument(doc.Name)
