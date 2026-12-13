"""ADR-0218 S13：机壳上件那类接触——凸台立在底面上、侧面贴着壁（平面或拔模的 B 样条壁），凸台顶面比壁低。
补块端面与凸台顶面齐平时布尔结果留接触，第二遍补块两端各伸 0.5、往壁里伸一个厚度；伸到零件外面的部分记体积，
碰到算例要用的面就不修。要 OpenCascade。"""

import math

import pytest

pytest.importorskip("OCP")

from analysis.fea import heal as H

R, TOP = 5.0, 20.0


def _boss_part(path, nurbs=False):
    """底板 40×30×5、左侧立壁 5×30×30、R5 凸台（轴 z，圆心 (10, 15)，高 0–20）：凸台侧面沿 x = 5 的壁面相切，
    z 5–20 一段（z < 5 在底板里）。nurbs：立壁先转成 B 样条，壁面成一般曲面（问渠铸件的拔模壁就是 B 样条）"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    floor = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 40, 30, 5).Shape()
    wall = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 5, 30, 30).Shape()
    if nurbs:
        wall = BRepBuilderAPI_NurbsConvert(wall, True).Shape()
    boss = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(10, 15, 0), gp_Dir(0, 0, 1)), R, TOP).Shape()
    H.save(BRepAlgoAPI_Fuse(BRepAlgoAPI_Fuse(floor, wall).Shape(), boss).Shape(), path)
    return path


def _boss_top(path):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopoDS import TopoDS
    for i, f in enumerate(H.faces(H.load(path))):
        s = BRepAdaptor_Surface(TopoDS.Face_s(f))
        if s.GetType() == GeomAbs_Plane and abs(s.Plane().Location().Z() - TOP) < 1e-9 and abs(abs(s.Plane().Axis().Direction().Z()) - 1) < 1e-9:
            return i
    raise AssertionError


def _clean(step):
    return H.contacts(H.load(step)) == {"edges": [], "vertices": [], "zero_length_edges": [], "tangents": []}


def test_contact_line_ends_are_exact():
    """接触段两端二分到 1e-4：取样只有 21 个点（步长 1.6），不二分时补块短一截，留一段接触（上件第一次修就是这样）"""
    def test(v):
        return 3.3 <= v <= 17.1
    on = [v for v in (32 * k / 20 for k in range(21)) if test(v)]
    a, b = H._ends(test, on, 0.0, 32.0)
    assert a == pytest.approx(3.3, abs=1e-4) and b == pytest.approx(17.1, abs=1e-4)
    assert a >= 3.3 and b <= 17.1                                                  # 端点取在接触段里面
    a, b = H._ends(lambda v: v <= 32.0, list(32 * k / 20 for k in range(21)), 0.0, 32.0)
    assert (a, b) == (0.0, 32.0)                                                   # 到面的边界就不再往外找


def test_boss_flush_top_needs_second_pass_and_outside_volume_matches_hand_calc(tmp_path):
    """第一遍补块端面与凸台顶面齐平、补完还有接触；第二遍两端伸 0.5、往壁里伸 0.5（贴平面的只伸这么多）。
    伸出零件外形的只有凸台顶上那一片：厚 t = R/4 = 1.25、宽 2w、高 0.5；底下那端伸进底板，不算"""
    src = _boss_part(tmp_path / "b.step")
    c = H.contacts(H.load(src))
    assert c["tangents"] and all(t["line"][0][2] == pytest.approx(5.0, abs=1e-4) and t["line"][1][2] == pytest.approx(TOP, abs=1e-4)
                                 for t in c["tangents"])
    r = H.repair(src, tmp_path / "b_h.step")
    assert r["ok"] and r["fill_pass"] == 2 and len(r["fills"]) == 1
    f = r["fills"][0]
    t = R / 4
    w = math.sqrt(2 * R * t) + t
    assert f["end_ext_mm"] == pytest.approx(H.FILL_EXT) and f["into_wall_mm"] == pytest.approx(H.FILL_EXT)
    assert r["outside_mm3"] == pytest.approx(t * 2 * w * H.FILL_EXT, rel=1e-6)
    assert _clean(tmp_path / "b_h.step")


def test_boss_tangent_to_freeform_wall_is_found_and_repaired(tmp_path):
    """壁面是 B 样条（不是平面）：按“圆柱轴到面的距离 = R、接触沿母线”查出，法向朝凸台轴，修过无接触"""
    src = _boss_part(tmp_path / "n.step", nurbs=True)
    c = H.contacts(H.load(src))
    ts = c["tangents"]
    assert len(ts) == 1 and ts[0]["freeform"] and ts[0]["normal"] == pytest.approx([1.0, 0.0, 0.0], abs=1e-6)
    assert ts[0]["radius_mm"] == pytest.approx(R)
    r = H.repair(src, tmp_path / "n_h.step")
    assert r["ok"] and r["fills"][0]["freeform"] and _clean(tmp_path / "n_h.step")


def test_outside_part_touching_used_face_is_refused(tmp_path):
    """凸台顶面是算例要用的面（比如支承点在上面）：伸出的那片贴在它上面，不自动修、不写文件"""
    src = _boss_part(tmp_path / "k.step")
    r = H.repair(src, tmp_path / "k_h.step", keep_faces=[_boss_top(src)])
    assert not r["ok"] and "碰到算例要用的面" in r["why"]
    assert not (tmp_path / "k_h.step").exists()


def _bloated_box():
    """40×30×10 的方块，(40, 30, 10) 那个角的顶点公差放大到 1 mm（像上件口框圆角没做全的角：几条边差着、靠公差接上）。
    STEP 不存顶点公差（读进来时按缝隙重算），所以在内存里造"""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopoDS import TopoDS
    s = BRepPrimAPI_MakeBox(40, 30, 10).Shape()
    for v in H._items(s, TopAbs_VERTEX):
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(v))
        if (p.X(), p.Y(), p.Z()) == (40, 30, 10):
            BRep_Builder().UpdateVertex(TopoDS.Vertex_s(v), 1.0)
    return s


def test_notch_boxes_merge_overlapping():
    bad = [{"point": [0, 0, 0], "tol_mm": 1.0}, {"point": [3, 0, 0], "tol_mm": 0.6}, {"point": [20, 0, 0], "tol_mm": 0.6}]
    boxes = H._notch_boxes(bad, margin=1.0)
    assert len(boxes) == 2                                                         # 前两个的方块相交、并成一块
    assert boxes[0] == ([-2.0, -2.0, -2.0], [4.6, 2.0, 2.0])


def test_bad_corner_is_notched_and_removed_volume_matches_hand_calc():
    """坏角挖掉边长 2(公差 + 1) = 4 的方块，只有落在零件里的那个八分之一：2 × 2 × 2 = 8 mm³；挖完没有坏角"""
    s = _bloated_box()
    bad = H.bad_vertices(s)
    assert len(bad) == 1 and bad[0]["point"] == pytest.approx([40, 30, 10]) and bad[0]["tol_mm"] == pytest.approx(1.0)
    cut, removed = H._notch(s, H._notch_boxes(bad))
    assert cut is not None and removed == pytest.approx(8.0, rel=1e-9)
    assert H.volume(cut) == pytest.approx(12000.0 - 8.0, rel=1e-9) and not H.bad_vertices(cut)


def test_repair_notches_bad_corner_or_refuses_when_it_touches_used_face(tmp_path, monkeypatch):
    """repair 里挖坏角：记下坏角、方块、挖掉的体积；方块碰到算例要用的面（x = 40 的侧面）就不修、不写文件"""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    src = tmp_path / "t.step"
    H.save(BRepPrimAPI_MakeBox(40, 30, 10).Shape(), src)
    real = H.load
    monkeypatch.setattr(H, "load", lambda p: _bloated_box() if str(p) == str(src) else real(p))
    r = H.repair(src, tmp_path / "t_h.step")
    assert r["ok"] and len(r["bad_vertices"]) == 1 and len(r["notches"]) == 1
    assert r["notch_removed_mm3"] == pytest.approx(8.0, rel=1e-9) and r["volume_after_mm3"] == pytest.approx(11992.0, rel=1e-9)
    side = next(i for i, f in enumerate(H.faces(_bloated_box())) if H._box(f, 0).CornerMin().X() == pytest.approx(40))
    r2 = H.repair(src, tmp_path / "t_k.step", keep_faces=[side])
    assert not r2["ok"] and "碰到算例要用的面" in r2["why"] and not (tmp_path / "t_k.step").exists()


def test_freeform_wall_off_by_gap_or_point_contact_is_not_tangent(tmp_path):
    """反例：凸台离 B 样条壁 0.5 mm（轴到面距离 ≠ R）不算相切；凸台斜放（轴不与壁平行，只在一点碰）也不当沿母线相切补"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    floor = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 40, 30, 5).Shape()
    wall = BRepBuilderAPI_NurbsConvert(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 5, 30, 30).Shape(), True).Shape()
    gap = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(10.5, 15, 0), gp_Dir(0, 0, 1)), R, TOP).Shape()
    H.save(BRepAlgoAPI_Fuse(BRepAlgoAPI_Fuse(floor, wall).Shape(), gap).Shape(), tmp_path / "g.step")
    assert H.contacts(H.load(tmp_path / "g.step"))["tangents"] == []
    tilt = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(14, 15, 0), gp_Dir(-0.2, 0, 1)), R, TOP).Shape()
    H.save(BRepAlgoAPI_Fuse(BRepAlgoAPI_Fuse(floor, wall).Shape(), tilt).Shape(), tmp_path / "t.step")
    assert all(not t.get("freeform") for t in H.contacts(H.load(tmp_path / "t.step"))["tangents"])


def test_fill_piercing_thin_wall_is_refused(tmp_path):
    """立壁只有 1 mm 厚（比补块往壁里伸的 t = 1.25 薄）：补块会穿出壁外，不自动修"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    floor = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 40, 30, 5).Shape()
    wall = BRepBuilderAPI_NurbsConvert(BRepPrimAPI_MakeBox(gp_Pnt(4, 0, 0), 1, 30, 30).Shape(), True).Shape()
    boss = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(10, 15, 0), gp_Dir(0, 0, 1)), R, TOP).Shape()
    src = tmp_path / "w.step"
    H.save(BRepAlgoAPI_Fuse(BRepAlgoAPI_Fuse(floor, wall).Shape(), boss).Shape(), src)
    r = H.repair(src, tmp_path / "w_h.step")
    assert not r["ok"] and "穿出了壁" in r["why"] and not (tmp_path / "w_h.step").exists()


def test_contact_only_at_two_ends_is_not_a_line():
    """只有两头两个取样点接触（中间是平面上的缺口，只在两个公共顶点上碰着）：不算接触线；取最长的一段相邻取样点"""
    assert len(H._run(lambda v: v in (0.0, 32.0), 0.0, 32.0)) < 2                 # 调用处要求至少两个相邻点
    got = H._run(lambda v: v <= 4.8 or 12.0 <= v <= 24.1, 0.0, 32.0)
    assert got[0] == pytest.approx(12.8) and got[-1] == pytest.approx(24.0)
