"""“几何准备”页的文档操作（细则-F12 决定 8）：装配 STEP 体检、按缺省勾选应用——拆出的零件成对象、候选连接成绑定对象、
算例写进 geometry_prep、准备后的几何另放一组，原零件只隐藏；读回的算例能过校验、能算。需要 FreeCAD。"""

from __future__ import annotations

import os

import pytest

from tests.test_fc_fem_flow import ROOT

pytestmark = pytest.mark.freecad


@pytest.fixture
def doc(monkeypatch, tmp_path):
    import FreeCAD

    if os.environ.get("DISPLAY"):
        import FreeCADGui

        FreeCADGui.showMainWindow()
    monkeypatch.chdir(ROOT)
    d = FreeCAD.newDocument("fem_geomprep_test")
    d.saveAs(str(tmp_path / "geomprep.FCStd"))
    name = d.Name
    yield d
    if name in FreeCAD.listDocuments():
        FreeCAD.closeDocument(name)


def test_assembly_apply_default_choice(doc, tmp_path):
    import analysis
    from analysis.fea.study import validate
    from assist import fea_geom
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_geomprep as G
    from tests.test_fea_geomcheck_f12 import _assembly

    p = _assembly(tmp_path)
    st = {"format": "fea-study/1", "name": "asm", "bodies": [{"id": "asm", "step_path": p, "material": "45-QT"}],
          "supports": [], "loads": [], "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 4.0}}
    an = B.study_to_fem(doc, st)
    study, sv = G.survey(an)
    chosen = fea_geom.default_choice(sv)
    assert sorted(x["kind"] for x in sv["items"] if x["id"] in chosen) == ["assembly", "contact", "contact", "contact"]
    r = G.apply(an, study, sv, chosen, tmp_path / "work")
    assert not r["refused"] and sorted(r["parts"]) == ["asm__1", "asm__2", "asm__3"] and r["connections"] == 3
    assert len(r["prepared"]) == 3 and doc.getObject(G.PREP_GROUP) is not None
    from femtools.femutils import is_of_type

    ties = [o for o in an.Group if is_of_type(o, "Fem::ConstraintTie")]
    assert len(ties) == 3
    back, note = B.fem_to_study(an)
    assert not note["unsupported"]
    assert [b["id"] for b in back["bodies"]] == ["asm"] and back["geometry_prep"]["multi_solid"][0]["action"] == "split"
    assert len(back["connections"]) == 3 and all(c.get("detected") for c in back["connections"])
    parts = G._parts(doc)
    base = next(b for b in ("asm__1", "asm__2", "asm__3")
                if any(abs(f.CenterOfMass.z) < 1e-6 for f in parts[b].Shape.Faces))
    shaft = next(b for b in ("asm__1", "asm__2", "asm__3")
                 if any(abs(f.CenterOfMass.z - 80) < 1e-6 for f in parts[b].Shape.Faces))
    from tests.test_fea_bench import _faces, _plane

    fb = _faces(B._jget(parts[base], "FapBody")["step_path"])
    fs = _faces(B._jget(parts[shaft], "FapBody")["step_path"])
    back["supports"] = [{"type": "fixed", "body": base, "faces": [_plane(fb, 2, 0)]}]
    back["loads"] = [{"type": "force", "body": shaft, "faces": [_plane(fs, 2, 80)], "vector_n": [100, 0, 0]}]
    back["bodies"][0]["step_path"] = B._abs(back["bodies"][0]["step_path"], doc)
    validate(back)
    res = analysis.run("fea", back)
    assert res["status"] == "ok", res["messages"]
    assert any("拆成" in n for n in res["data"]["geometry"]["prepared"])
