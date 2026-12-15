"""ADR-0256 T1：面邻接图（extract_part_occ.adjacency）和特征、装夹候选识别（engine/fixture/topology）。
合成零件要 OpenCascade；两个机壳件只读仓库里的几何文件，对上零件要求和工序数据里人写的特征。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine.fixture import realpart as R
from engine.fixture import topology as T

ROOT = Path(__file__).resolve().parents[1]
M1 = ROOT / "examples" / "fixtures" / "m1"


def _geom(w: str) -> dict:
    return json.loads((M1 / f"wqls_{w}_geometry.json").read_text(encoding="utf-8"))


def _synthetic():
    """100×60×40 的块：一侧切出 L 形台阶（一条凹棱）、一个 Ø10 通孔、一个 Ø8 深 15 的盲孔、一个 Ø12/Ø6 台阶孔、
    一个 Ø20 高 10 的凸台、一条竖棱倒 R5 圆角"""
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopoDS import TopoDS

    from tools.fixture_m1 import extract_part_occ as X

    def cyl(x, y, z, r, h):
        return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(0, 0, 1)), r, h).Shape()
    s = BRepPrimAPI_MakeBox(100, 60, 40).Shape()
    s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeBox(gp_Pnt(70, -1, 20), 40, 62, 30).Shape()).Shape()   # L 形台阶
    s = BRepAlgoAPI_Cut(s, cyl(15, 15, -1, 5, 50)).Shape()                                         # 通孔 Ø10
    s = BRepAlgoAPI_Cut(s, cyl(15, 45, 25, 4, 20)).Shape()                                         # 盲孔 Ø8 深 15
    s = BRepAlgoAPI_Cut(s, cyl(45, 30, 30, 6, 20)).Shape()                                         # 台阶孔 Ø12 深 10
    s = BRepAlgoAPI_Cut(s, cyl(45, 30, -1, 3, 40)).Shape()                                         #        Ø6 通到底
    s = BRepAlgoAPI_Fuse(s, cyl(85, 30, 20, 10, 10)).Shape()                                       # 台阶面上的凸台 Ø20
    mk = BRepFilletAPI_MakeFillet(s)
    for e in X._items(s, TopAbs_EDGE):                                                              # x = 0、y = 0 那条竖棱
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        g = GProp_GProps()
        BRepGProp.LinearProperties_s(e, g)
        c = g.CentreOfMass()
        if abs(c.X()) < 1e-6 and abs(c.Y()) < 1e-6 and abs(c.Z() - 20) < 1e-6:
            mk.Add(5.0, TopoDS.Edge_s(e))
    s = mk.Shape()
    faces_ = [TopoDS.Face_s(f) for f in X._items(s, TopAbs_FACE)]
    return {"faces": [X.face_summary(i, f) for i, f in enumerate(faces_)], "edges": X.adjacency(s, faces_)}


@pytest.fixture(scope="module")
def syn():
    return _synthetic()


def test_convexity_of_the_l_step_and_hole_rims(syn):
    concave = [e for e in syn["edges"] if e["kind"] == "concave"]
    # L 形台阶内角一条（y 向，长 60）；盲孔底、台阶孔台阶面、凸台根部也是凹棱
    step = [e for e in concave if abs(e["mid"][0] - 70) < 1e-6 and abs(e["mid"][2] - 20) < 1e-6 and e["length_mm"] > 50]
    assert len(step) == 1 and abs(step[0]["dihedral_deg"] - 270) < 1e-6
    rim = [e for e in syn["edges"] if abs(math.hypot(e["mid"][0] - 15, e["mid"][1] - 15) - 5) < 1e-6]
    assert rim and all(e["kind"] == "convex" and abs(e["dihedral_deg"] - 90) < 1e-6 for e in rim)   # 通孔口：材料角 90°
    assert any(e["kind"] == "smooth" for e in syn["edges"])                                             # 圆角与平面相切


def test_holes_bosses_fillets_on_the_synthetic_block(syn):
    r = T.recognize(syn)
    holes = sorted((f for f in r["features"] if f["kind"] == "hole"), key=lambda f: f["diameters_mm"])
    got = [(f["diameters_mm"], f["lengths_mm"], f["through"]) for f in holes]
    assert got == [([6.0, 12.0], [30.0, 10.0], True), ([8.0], [15.0], False), ([10.0], [40.0], True)]
    boss = [f for f in r["features"] if f["kind"] == "boss"]
    assert len(boss) == 1 and boss[0]["diameters_mm"] == [20.0] and boss[0]["length_mm"] == 10.0
    fil = next(f for f in r["features"] if f["kind"] == "fillet")
    assert fil["count"] == 1 and syn["faces"][fil["faces"][0]]["radius_mm"] == 5.0
    assert r["unclassified"] == []
    # 短圆柱加端面：凸台顶面、台阶面都与它相邻、法向沿轴
    sc = [c for c in r["clamp_candidates"] if c["kind"] == "short-cylinder+face"]
    assert len(sc) == 1 and len(sc[0]["end_planes"]) == 2
    tri = [c for c in r["clamp_candidates"] if c["kind"] == "3-2-1"]
    feats = {f["id"]: f for f in r["features"]}
    n0 = [feats[p]["normal"] for p in tri[0]["planes"]]
    assert [abs(round(x)) for v in n0 for x in v] == [0, 0, 1, 0, 1, 0, 1, 0, 0]  # 面积最大的一组：底面、前（后）侧面、端面


@pytest.mark.parametrize("w,req", [("l", "wqls_hsg_l.json"), ("u", "wqls_hsg_u.json")])
def test_housing_features_written_by_hand_are_recognized(w, req):
    """验收（ADR-0256 T1）：零件要求和工序数据里人写的每个特征，程序认出的是同一类、同一组面"""
    g = _geom(w)
    r = T.recognize(g)
    mf = [R.ModelFace.from_dict(f) for f in g["faces"]]
    plan = json.loads((ROOT / "examples/process/wqls_hsg_plan.json").read_text(encoding="utf-8"))
    defs = json.loads((ROOT / "examples/partreq" / req).read_text(encoding="utf-8"))["features"] + \
        [a for a in plan["aux_features"] if a["workpiece"] == w]
    owner = {i: f for f in r["features"] if f["kind"] != "pattern" for i in f["faces"]}
    patterns = [f for f in r["features"] if f["kind"] == "pattern"]
    assert len(defs) == {"l": 11, "u": 7}[w]
    for fd in defs:
        idx, why = R.feature_faces(fd, mf)
        assert idx and not why, fd["id"]
        mine = {owner[i]["id"] for i in idx}
        kinds = {owner[i]["kind"] for i in idx}
        if fd["kind"] == "plane":
            assert kinds == {"plane"} and len(mine) == 1, fd["id"]              # 几块面合成同一个平面组
        elif fd["kind"] == "hole":
            assert kinds == {"hole"}, fd["id"]
        else:                                                                    # 孔组：同一个识别出的孔组正好是这几个孔
            assert kinds == {"hole"}, fd["id"]
            assert any(set(p["holes"]) == mine for p in patterns), fd["id"]


def test_lower_housing_best_pin_candidate_is_the_process_holes():
    """下件：孔距最大的一面两销候选就是工序用的两个工艺孔 Ø10（底面上，孔距 507.86，问渠图纸写 507.9）"""
    g = _geom("l")
    r = T.recognize(g)
    best = next(c for c in r["clamp_candidates"] if c["kind"] == "plane+2holes")
    mf = [R.ModelFace.from_dict(f) for f in g["faces"]]
    plan = json.loads((ROOT / "examples/process/wqls_hsg_plan.json").read_text(encoding="utf-8"))
    req = json.loads((ROOT / "examples/partreq/wqls_hsg_l.json").read_text(encoding="utf-8"))
    proc, _ = R.feature_faces(next(a for a in req["features"] + plan["aux_features"] if a["id"] == "proc"), mf)
    feats = {f["id"]: f for f in r["features"]}
    assert {i for h in best["holes"] for i in feats[h]["faces"]} >= set(proc)
    assert best["diameters_mm"] == [10.0, 10.0] and abs(best["hole_distance_mm"] - 507.86) < 0.01


def test_upper_process_holes_are_a_blind_pattern_on_the_joint_plane():
    """上件：工艺孔 2 × Ø9（模型孔深 12，盲孔）认成开在接合面平面组上的孔组；只看几何排不到螺孔前面（要读公差，T2/T4）"""
    r = T.recognize(_geom("u"))
    pat = [p for p in r["features"] if p["kind"] == "pattern" and p["diameters_mm"] == [9.0]]
    assert len(pat) == 1 and pat[0]["count"] == 2
    feats = {f["id"]: f for f in r["features"]}
    assert all(feats[h]["lengths_mm"] == [12.0] and feats[h]["through"] is False for h in pat[0]["holes"])
    mf = [R.ModelFace.from_dict(f) for f in _geom("u")["faces"]]
    req = json.loads((ROOT / "examples/partreq/wqls_hsg_u.json").read_text(encoding="utf-8"))
    joint, _ = R.feature_faces(next(f for f in req["features"] if f["id"] == "joint"), mf)
    assert set(joint) <= set(feats[pat[0]["on_plane"]]["faces"])                 # 开在接合面上


def test_counts_cover_every_face():
    for w in "lu":
        g = _geom(w)
        r = T.recognize(g)
        faces = set(r["unclassified"])
        for f in r["features"]:
            assert len(f["faces"]) == len(set(f["faces"])), f["id"]             # 特征里没有重复的面
            if f["kind"] != "pattern":
                assert not faces & set(f["faces"]), f["id"]                      # 一个面只归一个特征
                faces |= set(f["faces"])
        assert faces == set(range(len(g["faces"])))
        free = {g["faces"][i].get("surface_type") for i in r["unclassified"]}
        assert free <= {"BSplineSurface", "SurfaceOfExtrusion", "SurfaceOfRevolution", "Sphere"}  # 未归类的只有自由曲面


def test_old_geometry_without_edges_is_refused():
    g = _geom("l")
    g.pop("edges")
    with pytest.raises(ValueError, match="edges"):
        T.recognize(g)


def test_add_edges_checks_the_step_fingerprint(tmp_path):
    pytest.importorskip("OCP")
    from tools.fixture_m1 import extract_part_occ as X
    step = tmp_path / "x.step"
    step.write_text("not a step")
    gp = tmp_path / "g.json"
    gp.write_text(json.dumps({"step_sha256": "0" * 64, "faces": []}))
    with pytest.raises(ValueError, match="指纹"):
        X.add_edges(str(step), str(gp))


def _plate():
    """120×80×20 的板：两个 Ø8 通孔（孔距 100）、一个 Ø6 带 118° 钻尖的盲孔、一个 Ø10 深 12 底角 R2 的盲孔；
    另一个实体：Ø20 × 100 的轴"""
    pytest.importorskip("OCP")
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopoDS import TopoDS

    from tools.fixture_m1 import extract_part_occ as X
    down = gp_Dir(0, 0, -1)
    s = BRepPrimAPI_MakeBox(120, 80, 20).Shape()
    for x in (10, 110):
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 40, 21), down), 4, 22).Shape()).Shape()
    tip = 3 / math.tan(math.radians(59))
    drill = BRepAlgoAPI_Fuse(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(40, 20, 21), down), 3, 11).Shape(),
                             BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(40, 20, 10), down), 3, 0, tip).Shape()).Shape()
    s = BRepAlgoAPI_Cut(s, drill).Shape()
    s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(80, 20, 21), down), 5, 13).Shape()).Shape()
    mk = BRepFilletAPI_MakeFillet(s)
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    for e in X._items(s, TopAbs_EDGE):                       # Ø10 盲孔底的圆棱（z = 8，绕 (80, 20)）
        g = GProp_GProps()
        BRepGProp.LinearProperties_s(e, g)
        c = g.CentreOfMass()
        if abs(c.Z() - 8) < 1e-6 and math.hypot(c.X() - 80, c.Y() - 20) < 1e-6 and g.Mass() > 30:
            mk.Add(2.0, TopoDS.Edge_s(e))
    s = mk.Shape()
    shaft = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 200, 10), gp_Dir(1, 0, 0)), 10, 100).Shape()
    out = []
    for sh in (s, shaft):
        fs = [TopoDS.Face_s(f) for f in X._items(sh, TopAbs_FACE)]
        out.append({"faces": [X.face_summary(i, f) for i, f in enumerate(fs)], "edges": X.adjacency(sh, fs)})
    return out


@pytest.fixture(scope="module")
def plate():
    return _plate()


def test_blind_holes_with_drill_point_or_bottom_fillet(plate):
    """审查发现：钻尖、底角圆角的盲孔原来认成通孔"""
    r = T.recognize(plate[0])
    holes = {tuple(f["diameters_mm"]): f for f in r["features"] if f["kind"] == "hole"}
    assert holes[(6.0,)]["through"] is False                                     # 钻尖
    assert holes[(10.0,)]["through"] is False                                    # 平底带 R2 底角
    assert holes[(8.0,)]["through"] is True
    for f in r["features"]:
        assert len(f["faces"]) == len(set(f["faces"]))


def test_plate_pattern_and_pin_candidate_and_shaft_v_block(plate):
    r = T.recognize(plate[0])
    pats = [f for f in r["features"] if f["kind"] == "pattern"]
    assert [(p["diameters_mm"], p["count"]) for p in pats] == [([8.0], 2)]      # 通孔开在顶、底两面：只留一个孔组
    pin = next(c for c in r["clamp_candidates"] if c["kind"] == "plane+2holes")
    assert pin["diameters_mm"] == [8.0, 8.0] and abs(pin["hole_distance_mm"] - 100.0) < 1e-6
    rs = T.recognize(plate[1])
    vb = [c for c in rs["clamp_candidates"] if c["kind"] == "v-block"]
    assert len(vb) == 1 and vb[0]["diameter_mm"] == 20.0 and abs(vb[0]["length_mm"] - 100.0) < 1e-6
