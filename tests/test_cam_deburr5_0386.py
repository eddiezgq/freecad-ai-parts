"""ADR-0386：五轴空间锐边去毛刺（analysis/cam/deburr5.py）。修之前模块不存在，全红；修之后绿。
核对方法：两个面上的倒角边（离边 w）都正好在倒角刀锥面上（到刀轴的距离 = r0 + h·tanα，h 是离刀尖的轴向距离），
h 落在刀刃上（r0 起、D/2 止）；水平 90° 边 + 90° 倒角刀时刀轴竖直，与三轴去毛刺一致。"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from analysis.cam import deburr5 as B


def _f(n1, n2, t):
    f = np.cross(n1, t)
    f = -f if f @ n2 > 0 else f
    return f / np.linalg.norm(f)


def _cone_gap(P, C, a, half, r0):
    d = P - C
    h = d @ a
    return h, float(np.linalg.norm(d - h * a) - (r0 + h * math.tan(math.radians(half))))


CASES = [((0, 0, 1), (1, 0, 0)), ((0, 0, 1), (math.sin(0.6), 0, math.cos(0.6))), ((0, 0, 1), (0, -1, 0)),
         ((0.3, 0.2, 0.93), (-0.8, 0.5, 0.2)), ((0.0, 0.7071, 0.7071), (1, 0, 0))]


@pytest.mark.parametrize("n1,n2", CASES)
@pytest.mark.parametrize("half", [45.0, 30.0])
def test_pose_touches_both_faces(n1, n2, half):
    n1, n2 = np.asarray(n1, float) / np.linalg.norm(n1), np.asarray(n2, float) / np.linalg.norm(n2)
    t = np.cross(n1, n2)
    t /= np.linalg.norm(t)
    w, r0, D = 0.5, 0.25, 12.0
    C, a, _band = B.pose([0, 0, 0], t, n1, n2, w, half, r0, D)
    assert abs(a @ t) < 1e-9                              # 刀轴在垂直于边的平面里
    for f in (_f(n1, n2, t), _f(n2, n1, t)):
        h, gap = _cone_gap(w * f, C, a, half, r0)
        assert gap == pytest.approx(0.0, abs=1e-9)
        assert 0 < h and r0 + h * math.tan(math.radians(half)) <= D / 2
    b = (n1 + n2) / np.linalg.norm(n1 + n2)
    assert (C - w * _f(n1, n2, t)) @ b > 0                 # 刀尖在倒角面外侧（不进材料）
    assert math.degrees(math.acos(abs(a @ b))) == pytest.approx(90 - half, abs=1e-9)


def test_horizontal_edge_vertical_tool():
    """上面朝上、壁朝 +X、90° 倒角刀：刀轴竖直，刀尖在壁外、边下面"""
    C, a, _ = B.pose([0, 0, 0], [0, 1, 0], [0, 0, 1], [1, 0, 0], 0.5, 45.0, 0.25, 12.0)
    assert a == pytest.approx([0, 0, 1], abs=1e-12)
    assert C[0] > 0 and C[2] < -0.5


def test_errors():
    with pytest.raises(B.Deburr5Error, match="相切"):
        B.pose([0, 0, 0], [0, 1, 0], [0, 0, 1], [0.05, 0, 1], 0.5, 45.0, 0.25, 12.0)
    with pytest.raises(B.Deburr5Error, match="不够大"):
        B.pose([0, 0, 0], [0, 1, 0], [0, 0, 1], [1, 0, 0], 3.0, 45.0, 0.25, 6.0)
    bottom = [{"p": [0, y, -20], "t": [0, 1, 0], "n1": [0, 0, -1], "n2": [1, 0, 0]} for y in (0, 5)]
    with pytest.raises(B.Deburr5Error, match="朝下"):
        B.moves([bottom], 0.3, 45, 0.25, 12, 300, 100, [0, 0, -10], 80, min_axis_z=0.1)


def test_moves_chain_and_links():
    """两条链：一条上边（竖直刀轴）、一条 45° 斜面与顶面的交线；刀尖点逐点对上 pose，链间在安全球上、刀轴插值"""
    top = [{"p": [x, 0, 0], "t": [1, 0, 0], "n1": [0, 0, 1], "n2": [0, -1, 0]} for x in (0, 10, 20)]
    s = 1 / math.sqrt(2)
    incl = [{"p": [x, 30, 0], "t": [1, 0, 0], "n1": [0, 0, 1], "n2": [0, s, s]} for x in (0, 10, 20)]
    c, R = [10, 15, -10], 60.0
    mv = B.moves([top, incl], 0.3, 45.0, 0.25, 12.0, 400, 100, c, R)
    feeds = [m for m in mv if m.get("t") == "feed"]
    assert len(feeds) == 6
    for m, s_ in zip(feeds, top + incl, strict=True):
        C, a, _ = B.pose(s_["p"], s_["t"], s_["n1"], s_["n2"], 0.3, 45.0, 0.25, 12.0)
        assert [m["x"], m["y"], m["z"]] == pytest.approx(list(C), abs=1e-9)
        assert m["axis"] == pytest.approx(list(a), abs=1e-9)
    links = [m for m in mv if m.get("link")]
    assert links and all(abs(math.dist([m["x"], m["y"], m["z"]], c) - R) < 1e-6 for m in links)
    assert feeds[0]["entry"] and feeds[0]["f"] == 100 and feeds[1]["f"] == 400



def test_joint_split_and_floor():
    """接头处刀轴变化 > 5° 链断开（两段各自从安全球进出）；刀刃伸到底面以下的点去掉"""
    s = 1 / math.sqrt(2)
    a = [{"p": [x, 0, 0], "t": [1, 0, 0], "n1": [0, 0, 1], "n2": [0, -1, 0]} for x in (0, 10)]
    b = [{"p": [10, y, 0], "t": [0, 1, 0], "n1": [0, 0, 1], "n2": [s, 0, s]} for y in (0, 10)]
    b[0]["joint"] = True
    mv = B.moves([a + b], 0.3, 45.0, 0.25, 12.0, 400, 100, [5, 5, -10], 60)
    assert sum(1 for m in mv if m.get("entry")) == 2
    vert = [{"p": [0, 0, z], "t": [0, 0, 1], "n1": [1, 0, 0], "n2": [0, -1, 0]} for z in (0, -5, -10, -15, -20)]
    mv = B.moves([vert], 0.3, 45.0, 0.25, 12.0, 400, 100, [0, 0, -10], 60, floor_z=-20.0)
    feeds = [m for m in mv if m["t"] == "feed"]
    assert feeds and all(B.lowest_z([m["x"], m["y"], m["z"]], m["axis"], 45.0, 0.25, 12.0) >= -20.0 for m in feeds)
    assert max(m["z"] for m in feeds) > -1 and min(m["z"] for m in feeds) > -20 + 5   # 下面那几个点去掉了
    with pytest.raises(B.Deburr5Error, match="底面"):
        B.moves([vert], 0.3, 45.0, 0.25, 12.0, 400, 100, [0, 0, -10], 60, floor_z=10.0)

def _wedge():
    """80×60×30 的块（顶面 Z0、底面 Z−30），+Y 上边削出 30° 斜面（斜面与 +Y 壁交在 Z−10）"""
    import FreeCAD as App
    import Part

    blk = Part.makeBox(80, 60, 30, App.Vector(-40, -30, -30))
    y0 = 30 - 10 / math.tan(math.radians(30))
    w = Part.makePolygon([App.Vector(-41, 30.01, 0.01), App.Vector(-41, y0, 0.0), App.Vector(-41, 30.01, -10.0), App.Vector(-41, 30.01, 0.01)])
    return blk.cut(Part.Face(w).extrude(App.Vector(82, 0, 0))).removeSplitter()


def _job(doc, machine):
    from freecad_addon.fc import cam_objects as CO

    m = doc.addObject("Part::Feature", "Wedge")
    m.Shape = _wedge()
    prev = doc.addObject("Part::Feature", "Prev")             # 毛坯 = 前面工序做完的零件（去毛刺是最后一道）
    prev.Shape = m.Shape.copy()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine=machine, post="fanuc")
    job.Kienzle = "C45E"
    job.StockModel = prev
    doc.recompute()
    for s in CO.setups(job):
        for o in CO.ops(s):
            doc.removeObject(o.Name)
    return m, job


@pytest.mark.freecad
def test_deburr5_one_click_freecad():
    """EX-5AX-AC 一键五轴去毛刺：三轴够不着的 8 条凸锐边（顶面∩斜面、斜面∩+Y 壁、斜面∩±X 壁、4 条竖直棱）；
    三轴去毛刺的 3 条（顶面∩±X、−Y 壁）和底面上的边不算。刀位逐点对上 deburr5.pose；刀刃不伸到底面以下；
    出程序没有错误、程序写回转轴"""
    import FreeCAD as App

    from analysis.cam import deburr5 as B5
    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camdeburr5")
    try:
        m, job = _job(doc, "EX-5AX-AC")
        sh = m.Shape
        flat = set(cam_fc.sharp_edges(sh))
        sp = cam_fc.spatial_sharp_edges(sh)
        assert len(flat) == 3 and len(sp) == 8 and not flat & set(sp)
        vert = [n for n in sp if sh.getElement(n).BoundBox.ZLength > 19]
        assert len(vert) == 4
        r = CO.deburr5_edges(job)
        op = r["ops"][0]
        assert op.Label == "五轴去毛刺 C0.3（8 条边）" and not r["notes"]
        mv = json.loads(op.Moves)
        feeds = [x for x in mv if x["t"] == "feed"]
        tilts = {round(math.degrees(math.acos(x["axis"][2]))) for x in feeds}
        assert {15, 30, 90} <= tilts                         # 顶面∩斜面 15°、斜面∩+Y 壁 30°、竖直棱 90°（刀轴水平）
        t = next(x for x in CO._lib(job)["tools"] if x["id"] == op.ToolId)
        half, r0, d = float(t["tip_angle_deg"]) / 2, float(t.get("tip_diameter_mm", 0.0)) / 2, float(t["diameter_mm"])
        assert min(B5.lowest_z([x["x"], x["y"], x["z"]], x["axis"], half, r0, d) for x in feeds) >= -30.0 - 1e-6
        # 顶面∩斜面那条边（Z0、Y = 30 − 10/tan30）：刀位与 pose 一致，两个面上离边 0.3 处都在锥面上（pose 单元测试核过）
        y0 = 30 - 10 / math.tan(math.radians(30))
        C, a, _ = B5.pose([0, y0, 0], [1, 0, 0], [0, 0, 1], [0, 0.5, math.cos(math.radians(30))], 0.3, half, r0, d)
        mid = [x for x in feeds if abs(x["x"]) < 30]
        near = min(mid, key=lambda x: math.hypot(x["y"] - C[1], x["z"] - C[2]))
        assert math.hypot(near["y"] - C[1], near["z"] - C[2]) < 1e-3       # 斜面是用 30.01 处的三角柱切的，斜率差万分之几
        assert near["axis"] == pytest.approx(list(a), abs=1e-3)
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert p["gcode"] and any(" A" in f" {ln}" for ln in p["gcode"].splitlines())
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_deburr5_needs_rotary():
    """三轴立加的作业：报“没有回转轴”"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camdeburr5b")
    try:
        _m, job = _job(doc, "EX-VMC")
        with pytest.raises(CO.CamObjError, match="没有回转轴"):
            CO.deburr5_edges(job)
    finally:
        App.closeDocument(doc.Name)
