"""改尺寸后重建零件（细则-F17 PR ②，ADR-0338）：圆角丢边找回、上游失败拦下、原文件不动。需要 FreeCAD。

零件：L 形支架，底板 80 长、厚 a，竖板 70 高、厚 b，宽 50，内圆角 r，竖板两个 φ9 孔。体积有手算公式。"""

from __future__ import annotations

import math

import pytest

from analysis.fea.facesig import sha256

pytestmark = pytest.mark.freecad

HOLE_R = 4.5
ML, MB, MM = 200.0, 20.0, 50.0                      # 纯弯梁：长、宽（mm），端部力矩（N·m）


def volume(a, b, r, lx=80.0, lz=70.0, w=50.0):
    return (lx * a + (lz - a) * b + (1 - math.pi / 4) * r * r) * w - 2 * math.pi * HOLE_R ** 2 * b


def bracket(path, a=8.0, b=8.0, r=6.0, dress="Fillet"):
    """参数化 L 形支架存成 FCStd。dress：Fillet / Chamfer / Outer（内圆角之外再给外侧两条边倒圆）"""
    import FreeCAD as App
    import Part
    import Sketcher

    V, C = App.Vector, Sketcher.Constraint
    doc = App.newDocument("bracket")
    body = doc.addObject("PartDesign::Body", "Body")

    def plane(n):
        return [(next(o for o in body.Origin.OriginFeatures if n in o.Name), "")]

    sk = body.newObject("Sketcher::SketchObject", "Profile")
    sk.AttachmentSupport, sk.MapMode = plane("XZ"), "FlatFace"
    P = [(0, 0), (80, 0), (80, a), (b, a), (b, 70), (0, 70)]
    for i in range(6):
        sk.addGeometry(Part.LineSegment(V(*P[i], 0), V(*P[(i + 1) % 6], 0)), False)
    for i in range(6):
        sk.addConstraint(C("Coincident", i, 2, (i + 1) % 6, 1))
        sk.addConstraint(C("Vertical" if i % 2 else "Horizontal", i))
    sk.addConstraint(C("Coincident", 0, 1, -1, 1))
    for g, v, n in ((0, 80.0, "lx"), (5, 70.0, "lz"), (1, a, "a"), (4, b, "b")):
        sk.renameConstraint(sk.addConstraint(C("Distance", g, v)), n)
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Profile, pad.Length, pad.Midplane = sk, 50, True
    doc.recompute()

    def edge(sh, x, z):
        return next(f"Edge{i}" for i, e in enumerate(sh.Edges, 1)
                    if e.Length > 40 and abs(e.CenterOfMass.x - x) < 1e-6 and abs(e.CenterOfMass.z - z) < 1e-6
                    and abs(e.CenterOfMass.y) < 1e-6)

    kind = "Chamfer" if dress == "Chamfer" else "Fillet"
    f = body.newObject(f"PartDesign::{kind}", "Inner")
    f.Base = (pad, [edge(pad.Shape, b, a)] + ([edge(pad.Shape, 80, a), edge(pad.Shape, b, 70)] if dress == "Outer" else []))
    setattr(f, "Size" if kind == "Chamfer" else "Radius", r)
    doc.recompute()
    hs = body.newObject("Sketcher::SketchObject", "Holes")
    hs.AttachmentSupport, hs.MapMode = plane("YZ"), "FlatFace"
    for y in (-14, 14):
        hs.addGeometry(Part.Circle(V(y, 55, 0), V(0, 0, 1), HOLE_R), False)
    pk = body.newObject("PartDesign::Pocket", "Drill")
    pk.Profile, pk.Type, pk.Midplane = hs, 1, True
    doc.recompute()
    assert all("Invalid" not in o.State for o in doc.Objects)
    doc.saveAs(str(path))
    App.closeDocument(doc.Name)
    return str(path)


@pytest.fixture
def session(tmp_path):
    from freecad_addon.fc.fem_rebuild import Session

    made = []

    def make(**kw):
        p = bracket(tmp_path / "bracket.FCStd", **kw)
        made.append(Session(p, "Body", str(tmp_path / "work")))
        return p, made[-1]

    yield make
    for s in made:
        s.close()


def test_dimensions_listed(session):
    _p, s = session()
    d = {x["cad"]: x for x in s.dims.values()}
    assert d["Profile.Constraints.a"]["value"] == pytest.approx(8) and d["Profile.Constraints.a"]["unit"] == "mm"
    assert d["Pad.Length"]["value"] == 50 and d["Inner.Radius"]["value"] == 6
    assert "Constraints" not in "".join(k for k in d if k.startswith("Holes"))      # 没起名的不列


@pytest.mark.parametrize("dress", ["Fillet", "Chamfer", "Outer"])
def test_wall_thickness_keeps_the_dressup(session, tmp_path, dress):
    """改壁厚会让 FreeCAD 丢掉圆角的边（预研）：要找回，体积对手算公式 ≤ 0.01 %；原文件一个字节不动"""
    p, s = session(dress=dress, r=3.0 if dress == "Outer" else 6.0)
    before = sha256(p)
    r0 = 3.0 if dress == "Outer" else 6.0
    for i, (a, b) in enumerate([(10, 8), (5.5, 11), (12, 4.25), (8, 8)]):
        r = s.rebuild({"Profile.Constraints.a": a, "Profile.Constraints.b": b}, str(tmp_path / f"p{i}.step"))
        assert r["ok"], r
        v = volume(a, b, r0)
        if dress == "Chamfer":
            v += (0.5 - (1 - math.pi / 4)) * r0 ** 2 * 50
        if dress == "Outer":
            v -= 2 * (1 - math.pi / 4) * r0 ** 2 * 50
        assert r["volume_mm3"] == pytest.approx(v, rel=1e-4)
        assert (tmp_path / f"p{i}.step").is_file()
        lost = [f for f in r["named_faces"] if not f["now_mm"]]      # 重做过的圆角面自己会换名字，其余的面名字都在
        assert len(lost) <= (3 if dress == "Outer" else 1)
    assert s.check_base() == ""
    assert sha256(p) == before


def test_fillet_that_does_not_fit_is_refused(session, tmp_path):
    """圆角放不下：下游的孔特征仍有形状（旧的），不能拿去算；下一个方案不受影响"""
    _p, s = session()
    r = s.rebuild({"Inner.Radius": 75.0}, str(tmp_path / "bad.step"))
    assert not r["ok"] and "Inner" in r["reason"] and not (tmp_path / "bad.step").exists()
    assert s.obj.Shape.Volume > 0                                     # 形状还在——正因为这样才必须查上游
    r = s.rebuild({"Profile.Constraints.a": 10.0}, str(tmp_path / "ok.step"))
    assert r["ok"] and r["volume_mm3"] == pytest.approx(volume(10, 8, 6), rel=1e-4)      # 没写的半径回到原值 6


def test_unknown_or_impossible_dimension(session, tmp_path):
    from freecad_addon.fc.fem_rebuild import RebuildError

    _p, s = session()
    with pytest.raises(RebuildError, match="没有可以改的尺寸"):
        s.rebuild({"Profile.Constraints.nope": 1.0}, str(tmp_path / "x.step"))
    r = s.rebuild({"Pad.Length": 0.0}, str(tmp_path / "x.step"))
    assert not r["ok"]
    assert s.check_base() == ""


def test_ambiguous_edge_is_not_guessed(session):
    """两条边夹在同样两个面之间、原来只引用了一条：分不清就不找"""
    from collections import Counter

    from freecad_addon.fc import fem_rebuild as R

    _p, s = session()
    f = s.doc.getObject("Inner")
    want = R._refs(f)
    key = next(iter(want))
    assert len(R._find(f, want)) == 1
    assert R._find(f, Counter({key: 2})) is None and R._find(f, Counter({("Edge", ("x", "y")): 1})) is None


def test_worker_protocol(tmp_path):
    """走后台进程的 JSON 接口：打开、重建、核对、关闭"""
    from freecad_addon.fc import worker

    p = bracket(tmp_path / "b.FCStd")

    def call(m, **kw):
        return worker.handle({"id": 1, "method": m, "params": kw})

    assert call("rebuild_point", values={}, step_path="x")["error"]["kind"] == "input"
    r = call("rebuild_open", document=p, object="Body", work_dir=str(tmp_path / "w"))["result"]
    assert r["volume_mm3"] == pytest.approx(volume(8, 8, 6), rel=1e-6)
    r = call("rebuild_point", values={"Profile.Constraints.b": 10}, step_path=str(tmp_path / "q.step"))["result"]
    assert r["ok"] and r["repaired"] == ["Inner"]
    assert call("rebuild_check")["result"]["reason"] == ""
    assert call("rebuild_close")["result"] == {}


# ---------------------------------------------------------------- 重建 + 真算（PR ③ 的标准题，用真的求解器）

def beam(tmp_path):
    """长方体梁（零件工作台的盒子），返回（FCStd, STEP）"""
    import FreeCAD as App

    doc = App.newDocument("beam")
    o = doc.addObject("Part::Box", "Beam")
    o.Length, o.Width, o.Height = ML, MB, 20
    doc.recompute()
    p, st = str(tmp_path / "beam.FCStd"), str(tmp_path / "beam.step")
    doc.saveAs(p)
    o.Shape.exportStep(st)
    App.closeDocument(doc.Name)
    return p, st


def test_beam_height_table_against_hand_formula(tmp_path):
    """端部纯力矩的梁改高度 5 个方案：σ = 6M/(b h²)、u = M L²/(2EI)、质量 ρLbh，都 ≤ 2 %（1.4 设计点）"""
    from analysis.common import materials
    from analysis.fea import design as D
    from analysis.fea.geometry import faces
    from freecad_addon.fc import fem_rebuild

    doc, st = beam(tmp_path)
    fs = faces(st)[0]
    at = {x: next(f["id"] for f in fs if abs(f["center"][0] - x) < 1e-6) for x in (0.0, ML)}
    d = {"format": "fea-design/1", "name": "beam",
         "study": {"format": "fea-study/1", "name": "beam", "bodies": [{"id": "b1", "step_path": st, "material": "6061-T6"}],
                   "supports": [{"type": "fixed", "body": "b1", "faces": [at[0.0]]}],
                   "loads": [{"type": "moment", "body": "b1", "faces": [at[ML]], "vector_nm": [0, MM, 0]}],
                   "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": 5.0}},
         "geometry": [{"body": "b1", "document": doc, "object": "Beam"}],
         "variables": [{"name": "h", "label": "梁高", "cad": "Beam.Height", "unit": "mm", "low": 12, "high": 32}],
         "method": "table", "points": [{"values": {"h": h}} for h in (12, 16, 20, 25, 32)],
         "metrics": [{"id": "m", "kind": "mass"}, {"id": "vm", "kind": "stress_max", "step": "s"},
                     {"id": "u", "kind": "displacement_max", "step": "s"}]}
    before = sha256(doc)
    r = D.run(d, D.Evaluator(d, tmp_path / "w", fem_rebuild.handle), journal=tmp_path / "points.jsonl")
    mat = materials.get("6061-T6")
    for p in r["points"]:
        h = p["values"]["h"]
        assert p["ok"], p
        assert p["metrics"]["vm"] == pytest.approx(6 * MM * 1e3 / (MB * h * h), rel=0.02)
        assert p["metrics"]["u"] == pytest.approx(MM * 1e3 * ML ** 2 * 6 / (mat["elastic_modulus_mpa"] * MB * h ** 3), rel=0.02)
        assert p["metrics"]["m"] == pytest.approx(mat["density_kg_m3"] * 1e-9 * ML * MB * h, rel=1e-6)
    assert r["base_check"]["ok"] and sha256(doc) == before


def test_impossible_point_does_not_stop_the_table(tmp_path):
    """圆角放不下的方案标“做不出来”，其余照算；载荷面在每个方案里都认对（1.4.2）"""
    import FreeCAD as App

    from analysis.fea import design as D
    from analysis.fea.geometry import faces
    from freecad_addon.fc import fem_rebuild

    p = bracket(tmp_path / "b.FCStd")
    doc = App.openDocument(p)
    st = str(tmp_path / "b.step")
    doc.Body.Shape.exportStep(st)
    App.closeDocument(doc.Name)
    fs = faces(st)[0]
    holes = [f["id"] for f in fs if f["kind"] == "cylinder" and abs(f["axis"][0]) > 0.9]
    end = [f["id"] for f in fs if f["kind"] == "plane" and abs(f["center"][0] - 80) < 1e-6]
    fillet = [f["id"] for f in fs if f["kind"] == "cylinder" and abs(f["axis"][1]) > 0.9]
    d = {"format": "fea-design/1", "name": "bracket",
         "study": {"format": "fea-study/1", "name": "b", "bodies": [{"id": "b1", "step_path": st, "material": "6061-T6"}],
                   "supports": [{"type": "fixed", "body": "b1", "faces": holes}],
                   "loads": [{"type": "force", "body": "b1", "faces": end, "vector_n": [0, 0, -600]}],
                   "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": 8.0, "refine_faces": fillet}},
         "geometry": [{"body": "b1", "document": p, "object": "Body"}],
         "variables": [{"name": "a", "cad": "Profile.Constraints.a", "unit": "mm", "low": 4, "high": 12},
                       {"name": "r", "cad": "Inner.Radius", "unit": "mm", "low": 2, "high": 80}],
         "method": "table", "points": [{"values": {"a": 8}}, {"values": {"r": 75}}, {"values": {"a": 11, "r": 13}}],
         "metrics": [{"id": "m", "kind": "mass"}, {"id": "vm", "kind": "stress_max", "step": "s"},
                     {"id": "u", "kind": "displacement_max", "step": "s"}]}
    r = D.run(d, D.Evaluator(d, tmp_path / "w", fem_rebuild.handle))
    a, bad, c = r["points"]
    assert not bad["ok"] and "做不出来" in bad["reason"] and "Inner" in bad["reason"] and "metrics" not in bad
    assert a["ok"] and c["ok"] and c["metrics"]["u"] < a["metrics"]["u"] and c["metrics"]["vm"] < a["metrics"]["vm"]
    assert c["metrics"]["m"] == pytest.approx(2700e-9 * volume(11, 8, 13), rel=1e-3)
    assert set(a["stress_face"].values()) == set(c["stress_face"].values()) == {fillet[0]}      # 圆角变大后仍认得是同一个面
