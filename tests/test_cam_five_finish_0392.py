"""ADR-0392：五轴零件的工序顺序与去毛刺逐段。零件 = 第 37 轮的斜面传感器座（wenquest-cad 细则-对标SW-37）。
修之前：五轴逐孔钻、去毛刺排在铣斜面前面；侧面有孔时五轴去毛刺整道建不成；斜面装夹里先钻孔后面铣；R15 圆弧面没编程也不说。"""

from __future__ import annotations

import json
import math

import pytest


def sensor_seat():
    """100×80×40 块（顶面 Z0）：+Y 上边 30° 斜面（落差 20），斜面上 36×18 深 4 方槽、两个 Ø6.8 深 16；顶面两个 Ø6.8 通孔；
    +X 壁 Ø10.2 深 24；−Y 上棱 R15。体积手算见 test_volume"""
    import FreeCAD as App
    import Part

    V = App.Vector
    sh = Part.makeBox(100, 80, 40, V(-50, -40, -40))
    c = math.cos(math.radians(30))
    y0 = 40 - 20 / math.tan(math.radians(30))
    tri = Part.Face(Part.makePolygon([V(-51, y0 - 2 * c, 1), V(-51, 40 + 2 * c, -21), V(-51, 40 + 2 * c, 1), V(-51, y0 - 2 * c, 1)]))
    sh = sh.cut(tri.extrude(V(102, 0, 0)))
    pl = App.Placement(V(0, (y0 + 40) / 2, -10), App.Rotation(V(0, 0, 1), V(0, 0.5, c)))

    def on_slope(s):
        s.Placement = pl
        return s

    sh = sh.cut(on_slope(Part.makeBox(36, 18, 10, V(-18, -9, -4))))
    for x in (-34, 34):
        sh = sh.cut(on_slope(Part.makeCylinder(3.4, 18, V(x, 0, -16))))
    e = [e for e in sh.Edges if abs(e.BoundBox.YMax + 40) < 1e-6 and abs(e.BoundBox.ZMin) < 1e-6 and e.BoundBox.XLength > 90]
    sh = sh.makeFillet(15, e)
    for x in (-38, 38):
        sh = sh.cut(Part.makeCylinder(3.4, 60, V(x, -15, -50)))
    return sh.cut(Part.makeCylinder(5.1, 25, V(51, -30, -28), V(-1, 0, 0))).removeSplitter()


@pytest.fixture
def seat():
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camfinish")
    m = doc.addObject("Part::Feature", "Seat")
    m.Shape = sensor_seat()
    doc.recompute()
    job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
    job.Kienzle = "C45E"
    job.WorkOffsetZ = 150.0                          # 工件顶面离工作台：侧面孔要把工作台转 90°，零件得垫高
    doc.recompute()
    yield doc, m, job, CO
    App.closeDocument(doc.Name)


def _mouth():
    """竖直壁（x = 50）上 Ø10.2 孔口一圈的采样点"""
    pts = []
    for k in range(73):
        t = math.radians(5 * k)
        pts.append({"p": [50, 5.1 * math.cos(t), -20 + 5.1 * math.sin(t)], "t": [0, -math.sin(t), math.cos(t)],
                    "n1": [1, 0, 0], "n2": [0, -math.cos(t), -math.sin(t)]})
    return pts


def test_pick_other_side_or_skip():
    """不给 skipped 照旧报错；给了就逐点换摆法，都不行才跳过、其余照倒"""
    from analysis.cam import deburr5 as B

    pts, args = _mouth(), (0.3, 45.0, 0.25, 12.0, 400, 100, [0, 0, -20], 90)
    with pytest.raises(B.Deburr5Error, match="朝下"):
        B.moves([pts], *args)
    sk: list = []
    mv = B.moves([pts], *args, clear=lambda C, a: a[0] > 0.9, skipped=sk)          # 只许从壁外进刀
    feeds = [m for m in mv if m["t"] == "feed"]
    assert not sk and len(feeds) == len(pts) and all(m["axis"][0] > 0.99 for m in feeds)
    sk = []
    mv = B.moves([pts], *args, clear=lambda C, a: a[0] > 0.9 and C[1] < 2.0, skipped=sk)
    feeds = [m for m in mv if m["t"] == "feed"]
    assert sk and {w for _p, w in sk} == {"hit"} and len(feeds) + len(sk) == len(pts) and all(m["y"] < 2.0 for m in feeds)
    sk = []
    with pytest.raises(B.Deburr5Error, match="够不着"):
        B.moves([pts], *args, reach=lambda a: False, skipped=sk)
    assert {w for _p, w in sk} == {"reach"}


def test_body_hits_wall():
    """倒角刀 Ø16 竖直：离 20 高的立壁 8.1 mm 不碰、7.9 mm 碰；锥面正好倒 0.3 的那条锐边不算碰"""
    import itertools

    import numpy as np

    from analysis.cam import deburr_clear as DC

    def box(lo, hi):
        v = np.array(list(itertools.product(*zip(lo, hi, strict=True))), float)
        q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        return [v[list(t)] for a, b, c, d in q for t in ((a, b, c), (a, c, d))]

    wall = DC.Body(np.array(box((0, -50, 0), (10, 50, 20))), 0.3, 45.0, 0.25, 16.0, 30.0)
    assert wall.ok((-8.1, 0, 0), (0, 0, 1)) and not wall.ok((-7.9, 0, 0), (0, 0, 1))
    edge = DC.Body(np.array(box((0, -50, -20), (40, 50, 0))), 0.3, 45.0, 0.25, 16.0, 30.0)
    assert edge.ok((-0.75, 0, -0.8), (0, 0, 1))                 # 刀位同 ADR-0382：离壁 r0 + 0.5，刀尖低于倒角底边 0.5
    assert not edge.ok((1.0, 0, -0.8), (0, 0, 1))
    assert DC.runs([0, 1, 1, 0, 1, 0, 1, 1, 1]) == [(1, 2), (6, 8)]


def _cut_into(shape, op, tool) -> float:
    """工序每个进给刀位的刀身（锥面 + 圆柱 30 高）和零件实体相交的最大体积 mm³（程序 Z0 = 零件顶面 Z0）"""
    import FreeCAD as App
    import Part

    al = math.radians(tool["tip_angle_deg"] / 2)
    r0, R = tool["tip_diameter_mm"] / 2, tool["diameter_mm"] / 2
    h = (R - r0) / math.tan(al)
    worst = 0.0
    for m in json.loads(op.Moves):
        if m["t"] != "feed":
            continue
        C, a = App.Vector(m["x"], m["y"], m["z"]), App.Vector(*m.get("axis", (0, 0, 1)))
        body = Part.makeCone(r0, R, h, C, a).fuse(Part.makeCylinder(R, 30, C + a * h, a))
        worst = max(worst, body.common(shape).Volume)
    return worst


@pytest.mark.freecad
def test_volume(seat):
    _d, m, _j, _CO = seat
    y0 = 40 - 20 / math.tan(math.radians(30))
    hand = (100 * 80 * 40 - 100 * (40 - y0) * 20 / 2 - 36 * 18 * 4 - 100 * 15**2 * (1 - math.pi / 4)
            - 2 * math.pi * 3.4**2 * (40 + 16) - math.pi * 5.1**2 * 24)
    assert m.Shape.Volume == pytest.approx(hand, abs=0.01)


@pytest.mark.freecad
def test_concave_edges_are_not_sharp(seat):
    """槽底、盲孔底、槽的内角都是凹边，不算锐边（修之前全算进去，一键去毛刺 28 条里有 11 条是凹边）"""
    from freecad_addon.fc import cam_fc

    _d, m, _j, _CO = seat
    got = cam_fc.spatial_sharp_edges(m.Shape)
    faces = [f for f in m.Shape.Faces if type(f.Surface).__name__ == "Plane"]
    floor = next(f for f in faces if abs(f.Area - 36 * 18) < 1e-3)
    ends = [f for f in faces if min(abs(f.Area - math.pi * r * r) for r in (3.4, 5.1)) < 1e-3]
    assert len(ends) == 3                            # 两个斜孔底、一个侧孔底
    inner = [e for f in (floor, *ends) for e in f.Edges]
    assert got and not [n for n in got if any(m.Shape.getElement(n).isSame(e) for e in inner)]
    assert len(got) == 17                            # 28 条里去掉 11 条：槽底 4、槽角 4、孔底 3


@pytest.mark.freecad
def test_order_face_then_holes_then_five_axis_finish(seat):
    """斜面装夹里面铣、型腔在钻孔前面；五轴逐孔钻、两种去毛刺、曲面都在最后的收尾组；整份程序没有错误、出程序"""
    from analysis.cam import tools as TL

    _d, m, job, CO = seat
    d = CO.draft(job)
    slope = next(s for s in CO.setups(job) if getattr(s, "Frame", "") and abs(json.loads(s.Frame)["z"][1] - 0.5) < 1e-6)
    assert [o.OpKind for o in CO.ops(slope)] == ["face", "pocket", "drill"]
    r15 = next(f"Face{i + 1}" for i, f in enumerate(m.Shape.Faces) if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Radius - 15) < 1e-6)
    assert [n for n in d["notes"] if "是曲面" in n] == [f"未知：{r15} 是曲面，起草没编程：点这个面，加“五轴曲面精加工（球头刀）”或三维曲面工序"]
    for s in CO.setups(job):                         # 孔改用五轴逐孔钻
        for o in CO.ops(s):
            if o.OpKind == "drill":
                job.Document.removeObject(o.Name)
    CO.drill5_holes(job)
    fin = CO.setups(job)[-1]
    s5 = CO.add_five_op(CO.finish_setup(job), "surface5", [r15])
    CO.deburr_sharp_edges(CO.finish_setup(job))
    r = CO.deburr5_edges(job)
    assert not getattr(fin, "Frame", "") and CO.setups(job)[-1] == fin and CO.finish_setup(job) == fin
    assert [o.OpKind for o in CO.ops(fin)] == ["drill5", "surface5", "chamfer", "deburr5"]
    op = r["ops"][0]
    assert len(r["notes"]) == 4 and all("% 的长度没倒：刀身会切进" in n for n in r["notes"])   # 斜面方槽口的四条边：尖内角处刀进不去
    assert "没倒" in op.Reason
    mouth = [x for x in json.loads(op.Moves) if x["t"] == "feed" and x["x"] > 48 and math.hypot(x["y"] + 30, x["z"] + 28) < 6]
    assert len(mouth) > 100 and all(x["axis"][0] > 0.99 for x in mouth)                     # +X 壁上的孔口整圈从壁外进刀
    assert _cut_into(m.Shape, op, TL.get(CO._lib(job), op.ToolId)) < 3.0   # 刀身没切进零件（修之前 2603 mm³；长边上一刀倒角本来就盖住一小条）
    CO.plane_setups(job)                             # 再按一次：不重复建，收尾组还在最后
    assert CO.setups(job)[-1] == fin
    job.Document.removeObject(s5.Name)               # 曲面没填切削参数（示例球头刀没有钢件样本值），不算
    res = CO.calculate(job)["data"]["programs"][0]
    assert not [c["text"] for c in res["checks"] if c["level"] == "error"]
    assert res["gcode"]


@pytest.mark.freecad
def test_3ax_deburr_keeps_off_the_wall():
    """三轴锐边去毛刺：底座锐边、孔口离凸台立壁比刀半径近的地方不倒，刀身不切进凸台；说明写明有边段没倒。
    修之前刀身切进凸台 467 mm³，三维比对当刻字豁免、不报过切（0.23.0 里就有）"""
    import FreeCAD as App
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camdeburrwall")
    try:
        V = App.Vector
        sh = Part.makeBox(80, 60, 20, V(-40, -30, -35)).fuse(Part.makeBox(40, 60, 15, V(-40, -30, -15))).removeSplitter()
        sh = sh.cut(Part.makeCylinder(5, 40, V(8, 0, -40)))             # 孔边离立壁 3 mm
        m = doc.addObject("Part::Feature", "Step")
        m.Shape = sh
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc")
        job.Kienzle = "C45E"
        doc.recompute()
        op = CO.deburr_sharp_edges(CO.setups(job)[0])
        assert _cut_into(sh, op, TL.get(CO._lib(job), op.ToolId)) < 3.0
        assert cam_fc.DEBURR_SKIP in op.Reason
        feeds = [x for x in json.loads(op.Moves) if x["t"] == "feed"]
        assert any(x["x"] > 40 for x in feeds) and any(x["x"] < -40 for x in feeds)     # 离立壁远的边照倒
        n = op.Reason.count(cam_fc.DEBURR_SKIP)
        CO.regenerate(op)
        assert op.Reason.count(cam_fc.DEBURR_SKIP) == n == 1                            # 重算不重复写
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_tilt_setup_goes_before_finish(seat):
    """收尾组先建好了，再加一个倾斜面装夹：插在收尾组前面"""
    _d, _m, job, CO = seat
    CO.hole_setups(job)
    fin = CO.finish_setup(job)
    n = len(CO.setups(job))
    CO._add_tilt_setup(job, {"origin": [0, 0, 0], "x": [1, 0, 0], "z": [0, -1, 0]}, "倾斜面 {}（{}）", "test")
    ss = CO.setups(job)
    assert len(ss) == n + 1 and ss[-1] == fin


@pytest.mark.freecad
def test_failed_step_leaves_nothing(seat):
    """界面里撤销是开着的：工序建不成，空工序、收尾组一起撤掉"""
    doc, _m, job, CO = seat
    CO.hole_setups(job)
    doc.UndoMode = 1
    before = len(doc.Objects)
    with pytest.raises(CO.CamObjError), CO.undoable(doc, "t"):
        CO.add_five_op(CO.finish_setup(job), "surface5", ["Edge1"])
    assert len(doc.Objects) == before
