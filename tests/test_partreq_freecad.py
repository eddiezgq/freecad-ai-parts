"""读真实零件给三维标注（ADR-0164 第 13.1 节第 1、5 条）：面的摘要、严格检查、网格距离与精确距离、外包长方体组。"""

from __future__ import annotations

import math

import numpy as np
import pytest

pytestmark = pytest.mark.freecad


def _part():
    """100×60×40 的块，顶面打一个 Ø20 通孔、侧面一个 Ø10 盲孔、顶面一个 45° 锥坑。"""
    import FreeCAD as App
    import Part

    b = Part.makeBox(100, 60, 40)
    b = b.cut(Part.makeCylinder(10, 40, App.Vector(30, 30, 0)))
    b = b.cut(Part.makeCylinder(5, 25, App.Vector(100, 30, 20), App.Vector(-1, 0, 0)))
    b = b.cut(Part.makeCone(0, 8, 8, App.Vector(75, 30, 32)))
    assert b.isValid()
    return b


def test_face_summary_and_check_roundtrip():
    from engine.partreq.check import check
    from engine.partreq.faces import ModelFace, selector_from_face
    from freecad_addon.fc import partreq_model as M

    faces = [ModelFace.from_dict(d) for d in M.read_faces(_part())]
    top = [f for f in faces if f.surface == "plane" and f.normal[2] > 0.99 and abs(f.point[2] - 40) < 1e-9]
    bore = [f for f in faces if f.surface == "cylinder" and abs(f.radius_mm - 10) < 1e-9]
    side = [f for f in faces if f.surface == "cylinder" and abs(f.radius_mm - 5) < 1e-9]
    cone = [f for f in faces if f.surface == "cone"]
    assert len(top) == 1 and len(bore) == 1 and len(side) == 1 and len(cone) == 1
    assert bore[0].inner is True and side[0].inner is True
    assert cone[0].half_angle_deg == pytest.approx(45)
    assert abs(abs(side[0].axis_dir[0]) - 1) < 1e-12
    doc = {
        "format": "part-requirements/1", "part": {"name": "块"}, "units": "mm",
        "features": [{"id": "top", "name": "顶面", "kind": "plane", "faces": [selector_from_face(top[0])]},
                     {"id": "b20", "name": "通孔", "kind": "hole", "faces": [selector_from_face(bore[0])]}],
        "datums": [{"label": "A", "feature": "top"}],
        "datum_systems": [{"id": "DS-A", "refs": ["A"]}],
        "characteristics": [
            {"id": "c1", "balloon": 1, "type": "fit", "features": ["b20"], "nominal_mm": 20, "fit": "H7", "size_kind": "diameter",
             "source": {"kind": "person", "ref": "测试"}},
            {"id": "c2", "balloon": 2, "type": "geometric", "features": ["b20"], "symbol": "perpendicularity", "tolerance_mm": 0.02,
             "zone": "diameter", "datum_system": "DS-A", "source": {"kind": "person", "ref": "测试"}},
            {"id": "c3", "balloon": 3, "type": "fit", "features": ["b20"], "nominal_mm": 22, "fit": "H7", "size_kind": "diameter",
             "source": {"kind": "person", "ref": "测试"}},
        ],
    }
    r = check(doc, faces)
    assert r.by_characteristic == {"c1": "pass", "c2": "pass", "c3": "fail"}  # Ø22 与模型 Ø20 对不上


def test_strict_check_valid_and_located_self_intersection():
    import FreeCAD as App
    import Part

    from freecad_addon.fc import partreq_model as M

    ok = M.strict_check(_part())
    assert ok["ok"] and ok["valid"] and not ok["faces"]
    # 两块相互穿插的面拼成一个壳：整体报自相交，两两复查能指出是哪两个面
    a = Part.makePlane(10, 10, App.Vector(0, 0, 0))
    b = Part.makePlane(10, 10, App.Vector(5, 5, -5), App.Vector(1, 0, 0))
    rev = M.strict_check(_part().reversed())            # 朝向反了：平面外法向会全部朝里
    assert not rev["ok"] and "实体朝向反了" in rev["whole"]
    assert not M.strict_check(Part.Shape())["ok"]        # 空模型
    bad = M.strict_check(Part.makeCompound([a, b]))
    assert not bad["ok"]
    assert "自相交" in bad["whole"]
    assert [p["faces"] for p in bad["self_intersections"]] == [[0, 1]]


def test_mesh_distance_vs_exact_within_chord_error():
    """网格最小距离与 OCC 精确距离之差不超过两边弦高之和（合法实体上）。"""
    import FreeCAD as App
    import Part

    from engine import meshgeom as G
    from freecad_addon.fc import partreq_model as M

    part = _part()
    tools = [Part.makeSphere(6, App.Vector(30, 30, 52)),                                   # 球对孔口的圆边
             Part.makeCylinder(4, 30, App.Vector(110, 30, 20), App.Vector(1, 0, 0)),     # 与侧面平行的柱
             Part.makeTorus(12, 3, App.Vector(75, 30, 47))]                               # 环对锥坑
    defl = 0.05
    k = G.CHORD_FACTOR
    VA, FA, _ = M.mesh(part, defl)
    for t in tools:
        exact = part.distToShape(t)[0]
        VB, FB, _ = M.mesh(t, defl)
        d, _ = G.min_distance(VA, FA, VB, FB, cutoff_mm=50)
        assert abs(d - exact) <= 2 * k * defl, (d, exact)   # 两边各 k·δ
        assert abs(d - exact) <= 2 * defl + 1e-6, (d, exact)  # 实测还在两边各 δ 以内


def test_box_cover_holds_10k_points():
    from engine import meshgeom as G
    from engine.partreq.faces import ModelFace
    from freecad_addon.fc import partreq_model as M

    part = _part()
    defl = 0.05
    V, F, _ = M.mesh(part, defl)
    boxes = G.box_cover(V, F, cell_mm=5, pad_mm=G.CHORD_FACTOR * defl)
    P = G.sample_surface(V, F, 10_000, seed=7)
    assert G.points_in_boxes(P, boxes).all()
    # 精确曲面上的点（孔壁上按参数均匀取）也全在里面
    rng = np.random.default_rng(1)
    Q = []
    for f in part.Faces:
        u0, u1, v0, v1 = f.ParameterRange
        for _ in range(200):
            p = f.valueAt(rng.uniform(u0, u1), rng.uniform(v0, v1))
            if f.isInside(p, 1e-6, True):
                Q.append([p.x, p.y, p.z])
    assert len(Q) > 1000 and G.points_in_boxes(np.array(Q), boxes).all()
    # 比整个包围盒小：孔里是空的
    assert not G.points_in_boxes([[30, 30, 20]], boxes).any()
    assert math.isfinite(boxes.sum())
    # 整体剖分判里外：壁里是里，孔里是外
    W, T = M.mesh_whole(part, defl)
    assert G.contains(W, T, (5, 5, 5)) and not G.contains(W, T, (30, 30, 20))
    # 外圆柱：轴
    import Part

    shaft = [ModelFace.from_dict(d) for d in M.read_faces(Part.makeCylinder(5, 10))]
    assert [f.inner for f in shaft if f.surface == "cylinder"] == [False]


def test_panel_flow(tmp_path):
    """面板真走一遍：打开 STEP、选面建特征、设基准、加要求（填错的不收）、核对、存。"""
    import FreeCADGui as Gui

    if not hasattr(Gui, "getMainWindow") or Gui.getMainWindow() is None:
        Gui.showMainWindow()
    from freecad_addon.gui.partreq_panel import PartReqPanel

    step = tmp_path / "block.step"
    _part().exportStep(str(step))
    p = PartReqPanel()
    p.open_step(str(step))
    faces = p.doc.faces
    bore = next(f["index"] for f in faces if f["surface"] == "cylinder" and abs(f["radius_mm"] - 10) < 1e-9)
    top = next(f["index"] for f in faces if f["surface"] == "plane" and f["normal"][2] > 0.99 and abs(f["point"][2] - 40) < 1e-9)
    p.feat_name.setText("通孔")
    p.add_feature([bore])
    p.feat_name.setText("顶面")
    p.add_feature([top])
    p.datum_label.setText("A")
    p.datum_feats.setText("F2")
    p.add_datum()
    p.req_type.setCurrentIndex(0)
    p.req_feats.setText("F1")
    p.nominal.setText("20")
    p.fit.setText("H7")
    p.src_ref.setText("测试")
    p.add_requirement()
    p.req_type.setCurrentIndex(2)
    p.symbol.setCurrentIndex(1)            # 平面度
    p.tol.setText("0.05")
    p.dia_zone.setChecked(True)            # 平面度写成 Ø：不收
    p.req_feats.setText("F2")
    p.add_requirement()
    assert len(p.doc.data["characteristics"]) == 1 and "没加上" in p.status.text()
    p.dia_zone.setChecked(False)
    p.add_requirement()
    assert p.report.by_characteristic == {"C1": "pass", "C2": "pass"}
    assert p.table.rowCount() == 2
    p.save(str(tmp_path / "r.json"))
    assert (tmp_path / "r.json").exists()
    p.ann.remove()


def test_load_assembly_faces_in_file_order_and_fingerprint(tmp_path):
    """合件：几个零件在内存里拼，面序号先第一个文件后第二个；指纹随任一文件变"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import partreq_model as M

    a, b = tmp_path / "a.step", tmp_path / "b.step"
    _part().exportStep(str(a))
    Part.makeBox(10, 10, 10, App.Vector(0, 0, -10)).exportStep(str(b))
    shape, sha = M.load_assembly([str(a), str(b)])
    na = len(M.load_step(str(a)).Faces)
    assert len(shape.Faces) == na + 6
    assert M.face_summary(na, shape.Faces[na])["center"][2] <= 0           # 第二个文件的面接在后面
    assert sha == M.load_assembly([str(a), str(b)])[1]
    assert sha != M.load_assembly([str(b), str(a)])[1]
    Part.makeBox(10, 10, 12, App.Vector(0, 0, -12)).exportStep(str(b))
    assert sha != M.load_assembly([str(a), str(b)])[1]
