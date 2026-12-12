"""ADR-0218 S10：有限元前查模型、修相切零壁厚、去小圆角（analysis/fea/heal.py）。要 OpenCascade；网格那条还要 gmsh。

合成零件按问渠生成器的做法造：草图面（外框 + 内孔）拉伸，内孔与外框一条边相切——圆柱面和侧平面沿一条直线接触，
那条线不是两面的公共边（相切零壁厚），gmsh 划不出网格。"""

import math
from pathlib import Path

import pytest

pytest.importorskip("OCP")

from analysis.fea import heal as H


def _part(path, holes, size=(40.0, 30.0, 10.0), seam=(1.0, 0.0, 0.0)):
    """size 外框 x、y 与拉伸高度；holes：[(cx, cy, r)]；seam：圆的起点方向（拉伸后圆柱面的接缝线在这个方向）"""
    from OCP.BRepBuilderAPI import (
        BRepBuilderAPI_MakeEdge,
        BRepBuilderAPI_MakeFace,
        BRepBuilderAPI_MakePolygon,
        BRepBuilderAPI_MakeWire,
    )
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt, gp_Vec
    from OCP.TopoDS import TopoDS
    X, Y, Z = size
    poly = BRepBuilderAPI_MakePolygon(gp_Pnt(0, 0, 0), gp_Pnt(X, 0, 0), gp_Pnt(X, Y, 0), gp_Pnt(0, Y, 0), True).Wire()
    mf = BRepBuilderAPI_MakeFace(poly)
    for cx, cy, r in holes:
        w = BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(gp_Circ(gp_Ax2(gp_Pnt(cx, cy, 0), gp_Dir(0, 0, 1), gp_Dir(*seam)), r)).Edge()).Wire()
        mf.Add(TopoDS.Wire_s(w.Reversed()))
    H.save(BRepPrimAPI_MakePrism(mf.Face(), gp_Vec(0, 0, Z)).Shape(), path)
    return path


def test_finds_the_tangent_contact(tmp_path):
    s = H.load(_part(tmp_path / "a.step", [(35.0, 15.0, 5.0)]))
    c = H.contacts(s)
    assert len(c["edges"]) == 1 and not c["vertices"] and not c["zero_length_edges"] and len(c["tangents"]) == 1
    t = c["tangents"][0]
    assert sorted(t["line"]) == [pytest.approx([40.0, 15.0, 0.0], abs=1e-6), pytest.approx([40.0, 15.0, 10.0], abs=1e-6)]
    e = c["edges"][0]
    assert e["point"] == pytest.approx([40.0, 15.0, 5.0], abs=1e-6)        # 接触线中点：孔与 x = 40 侧面相切处
    f = H.faces(s)
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.TopoDS import TopoDS
    assert BRepAdaptor_Surface(TopoDS.Face_s(f[e["owners"][0]])).GetType() == GeomAbs_Cylinder
    assert BRepAdaptor_Surface(TopoDS.Face_s(f[e["face"]])).GetType() == GeomAbs_Plane


def test_tangency_without_any_edge_is_found_and_repaired(tmp_path):
    """接缝线转到别处：切线上没有任何一条边，查边、查角点都查不到（机壳下件 F305 与 F298 就是这样），按几何查切线才查得到"""
    src = _part(tmp_path / "s.step", [(35.0, 15.0, 5.0)], seam=(-1.0, 0.0, 0.0))
    c = H.contacts(H.load(src))
    assert not c["edges"] and not c["vertices"] and len(c["tangents"]) == 1
    assert c["tangents"][0]["normal"] == pytest.approx([-1.0, 0.0, 0.0])
    r = H.repair(src, tmp_path / "s_h.step")
    assert r["ok"] and len(r["fills"]) == 1 and r["added_mm3"] > 0


def test_clean_part_has_no_contact(tmp_path):
    s = H.load(_part(tmp_path / "b.step", [(20.0, 15.0, 5.0)]))
    assert H.contacts(s) == {"edges": [], "vertices": [], "zero_length_edges": [], "tangents": []}


def test_fill_volume_matches_hand_calc(tmp_path):
    """补块厚 t = R/4 = 1.25、宽 2w（w = √(2Rt) + t），沿接触线全长 10；补进的只是孔里那一块弓形：
    弓形离圆心 d = R − t = 3.75，面积 R²·acos(d/R) − d·√(R² − d²)，乘高 10"""
    src = _part(tmp_path / "c.step", [(35.0, 15.0, 5.0)])
    r = H.repair(src, tmp_path / "c_h.step")
    assert r["ok"] and len(r["fills"]) == 1
    R, d = 5.0, 3.75
    seg = R * R * math.acos(d / R) - d * math.sqrt(R * R - d * d)
    assert r["added_mm3"] == pytest.approx(seg * 10.0, rel=1e-3)
    f = r["fills"][0]
    assert f["thickness_mm"] == pytest.approx(1.25) and f["half_width_mm"] == pytest.approx(math.sqrt(2 * 5 * 1.25) + 1.25)
    assert f["normal"] == pytest.approx([-1.0, 0.0, 0.0])                       # 从平面朝孔的轴补
    new = H.load(tmp_path / "c_h.step")
    assert H.contacts(new) == {"edges": [], "vertices": [], "zero_length_edges": [], "tangents": []}
    fm = r["face_map"]
    assert all(fm[i] for i in fm)                                               # 每个原始面都对得上
    assert len(fm[f_side(src)]) == 2                                            # 侧面被补块分成两块


def f_side(path):
    """x = 40 的侧平面的原始面号"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopoDS import TopoDS
    for i, f in enumerate(H.faces(H.load(path))):
        s = BRepAdaptor_Surface(TopoDS.Face_s(f))
        if s.GetType() == GeomAbs_Plane and abs(s.Plane().Location().X() - 40.0) < 1e-9 and abs(abs(s.Plane().Axis().Direction().X()) - 1) < 1e-9:
            return i
    raise AssertionError


def test_healed_part_meshes(tmp_path):
    """原模型 gmsh 划不出、修过的划得出。gmsh 自带一份 OpenCascade，与 cadquery-ocp 的那份同进程会冲突
    （CI 上原模型划网格那一步段错误），所以划网格放到子进程里"""
    pytest.importorskip("gmsh")
    import subprocess
    import sys
    src = _part(tmp_path / "m.step", [(35.0, 15.0, 5.0)])
    r = H.repair(src, tmp_path / "m_h.step")
    code = ("import sys, gmsh\nfrom analysis.fea import solve as S\ngmsh.initialize()\ngmsh.option.setNumber('General.Terminal', 0)\n"
            "gmsh.model.occ.importShapes(sys.argv[1])\ngmsh.model.occ.synchronize()\n"
            "try:\n    print('TETS', len(S.mesh(gmsh, 3.0)[2]))\nexcept Exception as e:\n    print('FAIL', e)\n")

    def mesh(p):
        out = subprocess.run([sys.executable, "-c", code, str(p)], capture_output=True, text=True, timeout=300, check=False,
                             cwd=Path(__file__).resolve().parents[1])
        return out.stdout
    bad = mesh(src)
    assert "TETS" not in bad and ("FAIL" in bad or bad == "")                  # 原模型划不出（报错，或子进程崩溃）
    assert r["ok"] and "TETS" in mesh(tmp_path / "m_h.step")


def test_unrecognized_contact_is_not_repaired(tmp_path):
    """两个孔互相相切（圆柱贴圆柱）：不是“圆柱与平面”，不自动修，照实返回、不写文件"""
    src = _part(tmp_path / "u.step", [(15.0, 15.0, 5.0), (25.0, 15.0, 5.0)])
    assert H.contacts(H.load(src))["edges"]
    r = H.repair(src, tmp_path / "u_h.step")
    assert not r["ok"] and "不自动修" in r["why"] and r["unrecognized"]
    assert not (tmp_path / "u_h.step").exists()


def test_defeature_removes_small_fillets_only_and_keeps_used_faces(tmp_path):
    """外框四角倒 R2 圆角、中间一个 R3 孔：去 R ≤ 3 的小圆角时四个圆角没了，孔留着；指定保留的圆角留着"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Line
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    box = BRepPrimAPI_MakeBox(40, 30, 10).Shape()
    mf = BRepFilletAPI_MakeFillet(box)
    ex = TopExp_Explorer(box, TopAbs_EDGE)
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        c = BRepAdaptor_Curve(e)
        if c.GetType() == GeomAbs_Line and abs(abs(c.Line().Direction().Z()) - 1) < 1e-9:   # 四条竖棱
            mf.Add(2.0, e)
        ex.Next()
    s = BRepAlgoAPI_Cut(mf.Shape(), BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 15, -1), gp_Dir(0, 0, 1)), 3.0, 12).Shape()).Shape()
    src = tmp_path / "f.step"
    H.save(s, src)
    fs = H.faces(H.load(src))
    cyl = {i: BRepAdaptor_Surface(TopoDS.Face_s(f)).Cylinder().Radius() for i, f in enumerate(fs)
           if BRepAdaptor_Surface(TopoDS.Face_s(f)).GetType() == GeomAbs_Cylinder}
    fillets = sorted(i for i, r in cyl.items() if abs(r - 2.0) < 1e-9)
    holes = sorted(i for i, r in cyl.items() if abs(r - 3.0) < 1e-9)
    assert len(fillets) == 4 and holes
    assert H.contacts(H.load(src))["tangents"] == []                            # 圆角与平面相切在公共边上：正常，不算
    r = H.repair(src, tmp_path / "f_h.step", defeature_radius_mm=3.0, keep_faces=[fillets[0]])
    assert r["ok"] and sorted(r["defeatured"]) == fillets[1:]
    assert all(r["face_map"][i] for i in holes) and r["face_map"][fillets[0]]


def test_f9_heal_step_remaps_faces_and_step(tmp_path):
    """f9_job.heal_step：修过的模型换进算例，支承、载荷、加工面的面号（gmsh 号 = 面号 + 1）换成新面号；
    修不了时照实返回，原因里列出接触位置"""
    from tools.fixture_m1 import f9_job as F
    src = _part(tmp_path / "p.step", [(35.0, 15.0, 5.0)])
    side = f_side(src)
    st = {"bodies": [{"id": "b", "step_path": str(src)}],
          "supports": [{"type": "point_spring", "faces": [side + 1], "name": "L1"}],
          "loads": [{"type": "patch_force", "faces": [side + 1], "name": "C1"}]}
    mach = [{"name": "侧面", "faces": [side + 1]}]
    job = {"conditions": {"deform": {}}}
    r = F.heal_step(job, src, st, mach, tmp_path)
    assert r["ok"] and r["record"]["contacts"] == 1 and len(r["record"]["fills"]) == 1
    new = H.repair(src, tmp_path / "chk.step")["face_map"][side]
    assert st["supports"][0]["faces"] == [j + 1 for j in new] == st["loads"][0]["faces"] == mach[0]["faces"]
    assert st["bodies"][0]["step_path"].endswith("p_healed.step")
    bad = _part(tmp_path / "q.step", [(15.0, 15.0, 5.0), (25.0, 15.0, 5.0)])
    st2 = {"bodies": [{"id": "b", "step_path": str(bad)}], "supports": [], "loads": []}
    r2 = F.heal_step(job, bad, st2, [], tmp_path)
    assert not r2["ok"] and "不自动修" in r2["why"] and "@(20, 15, 5)" in r2["why"]
    assert st2["bodies"][0]["step_path"] == str(bad)
