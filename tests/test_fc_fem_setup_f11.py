"""分析设置的螺栓、温度、疲劳（细则-F11 PR ⑤）：不用 AI，手点写出螺栓连接、按面温度、疲劳设置，与一句话起草写出的是同一种算例。
需要 FreeCAD。
"""

from __future__ import annotations

import os

import pytest

from tests.test_fc_fem_flow import ROOT, _hand_built_cantilever
from tests.test_fc_fem_setup import _end_face

pytestmark = pytest.mark.freecad


@pytest.fixture
def doc(monkeypatch, tmp_path):
    import FreeCAD

    if os.environ.get("DISPLAY"):
        import FreeCADGui

        FreeCADGui.showMainWindow()
    monkeypatch.chdir(ROOT)
    d = FreeCAD.newDocument("fem_setup_f11")
    d.saveAs(str(tmp_path / "setup.FCStd"))
    name = d.Name
    yield d
    if name in FreeCAD.listDocuments():
        FreeCAD.closeDocument(name)


def _setup():
    from freecad_addon.fc import fem_setup as S

    return S


def _bolted_plates(doc):
    """盖板 40×40×10（z 10–20，中间 Ø9 光孔）压在底座 40×40×10（z 0–10，中间 Ø6.8 螺纹底孔）上：底座底面固定，
    两块之间绑定，盖板顶面受 1 kN（+z）"""
    import FreeCAD
    import ObjectsFem
    import Part

    cap = doc.addObject("Part::Feature", "Cap")
    cap.Shape = Part.makeBox(40, 40, 10, FreeCAD.Vector(0, 0, 10)).cut(
        Part.makeCylinder(4.5, 10, FreeCAD.Vector(20, 20, 10)))
    base = doc.addObject("Part::Feature", "Base")
    base.Shape = Part.makeBox(40, 40, 10).cut(Part.makeCylinder(3.4, 10, FreeCAD.Vector(20, 20, 0)))
    doc.recompute()

    def zface(o, z):
        return next(f"Face{i + 1}" for i, f in enumerate(o.Shape.Faces)
                    if abs(f.normalAt(0, 0).z) > 0.99 and abs(f.CenterOfMass.z - z) < 1e-6)

    def hole(o):
        return next(f"Face{i + 1}" for i, f in enumerate(o.Shape.Faces) if f.Surface.__class__.__name__ == "Cylinder")
    an = ObjectsFem.makeAnalysis(doc, "Analysis")
    fix = ObjectsFem.makeConstraintFixed(doc, "Fixed")
    fix.References = [(base, zface(base, 0))]
    an.addObject(fix)
    tie = ObjectsFem.makeConstraintTie(doc, "Tie")
    tie.References = [(cap, zface(cap, 10)), (base, zface(base, 10))]
    an.addObject(tie)
    force = ObjectsFem.makeConstraintForce(doc, "Force")
    force.References = [(cap, zface(cap, 20))]
    force.Force = FreeCAD.Units.Quantity("1000 N")
    line = doc.addObject("Part::Line", "Dir")
    line.X1, line.Y1, line.Z1, line.X2, line.Y2, line.Z2 = 0, 0, 0, 0, 0, 10
    doc.recompute()
    force.Direction = (line, ["Edge1"])
    force.Reversed = False
    an.addObject(force)
    doc.recompute()
    return an, {"head": zface(cap, 20), "thread": hole(base)}


def test_bolt_by_hand_round_trip_and_computes(doc, tmp_path):
    """螺栓行：规格 M8 查粗牙应力截面积 36.6 mm²，10.9 级取 42CrMo-QT；拧紧力矩 + K 写进算例；再打开读得回；能算出螺栓力"""
    from freecad_addon.fc import fem_flow as F

    S = _setup()
    an, f = _bolted_plates(doc)
    cur = S.current(an)
    for p in cur["parts"]:
        p["material"] = "6061-T6"
    cur["steps"] = [{"id": "s1", "type": "static"}]
    params = S.parse_params("bolt", "规格=M8；性能等级=10.9；拧紧力矩 N·m=20；扭矩系数 K=0.2", S.LINK_PARAMS, S.LINK_NAMES)
    cur["links"] = [{"kind": "bolt", "id": "m8", "a": {"part": "Cap", "faces": [f["head"]]},
                     "b": {"part": "Base", "faces": [f["thread"]]}, "params": params}]
    study = S.apply(an, cur, tmp_path / "parts")
    b = next(c for c in study["connections"] if c["type"] == "bolt")
    assert b["stress_area_mm2"] == 36.6 and b["material"] == "42CrMo-QT" and b["nominal_diameter_mm"] == 8
    assert b["tightening_torque_nm"] == 20 and b["torque_coefficient"] == 0.2 and "preload_n" not in b
    again = [x for x in S.current(an)["links"] if x["kind"] == "bolt"]
    assert len(again) == 1 and again[0]["params"] == {"size": "M8", "property_class": "10.9", "tightening_torque_nm": 20,
                                                       "torque_coefficient": 0.2}
    assert again[0]["a"]["faces"] == [f["head"]] and again[0]["b"]["faces"] == [f["thread"]]
    st, wd = F.prepare_run(an)
    st["mesh"] = {"size_mm": 4.0}
    st["checks"] = {"convergence": False}
    res = F.compute(st, wd)
    assert res["status"] == "ok", res.get("messages")
    bolt = next(x for x in res["data"]["steps"][0]["bolts"] if x["id"] == "m8")
    assert bolt["preload_n"] == pytest.approx(20e3 / (0.2 * 8), rel=1e-9)        # F = T /(K·d) = 12.5 kN


def test_bolt_row_errors(doc, tmp_path):
    S = _setup()
    an, f = _bolted_plates(doc)
    cur = S.current(an)
    for p in cur["parts"]:
        p["material"] = "6061-T6"
    a, b = {"part": "Cap", "faces": [f["head"]]}, {"part": "Base", "faces": [f["thread"]]}
    for text, b_side, msg in (("规格=M8；性能等级=8.8；拧紧力矩 N·m=20", b, "扭矩系数 K"),
                              ("性能等级=8.8；预紧力 N=10000", b, "规格"),
                              ("规格=M30；性能等级=8.8；预紧力 N=10000", b, "应力截面积"),
                              ("规格=M8；预紧力 N=10000", b, "性能等级"),
                              ("规格=M8；性能等级=8.8；预紧力 N=10000", None, "螺纹孔")):
        cur["links"] = [{"kind": "bolt", "a": a, "b": b_side,
                         "params": S.parse_params("bolt", text, S.LINK_PARAMS, S.LINK_NAMES)}]
        with pytest.raises(S.SetupError, match=msg):
            S.apply(an, cur, tmp_path / "parts")
    assert not S.current(an)["links"]                                   # 出错时分析节点不变


def test_temperatures_reference_and_fatigue_by_hand(doc, tmp_path):
    """按面温度两端 120 / 20 ℃、参考温度 20 ℃、疲劳（正负交替、10⁶ 次、表面 0.9、尺寸 0.85）：写进算例、读得回、能算；
    删掉后都没了"""
    from freecad_addon.fc import fem_flow as F

    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    beam = doc.getObject("Beam")
    x0 = next(f"Face{i + 1}" for i, fc in enumerate(beam.Shape.Faces)
              if abs(fc.normalAt(0, 0).x) > 0.99 and abs(fc.CenterOfMass.x) < 1e-6)
    cur = S.current(an)
    assert cur["temps"] == [] and cur["fatigue"] is None and cur["reference_temperature_c"] is None
    cur["parts"][0]["material"] = "45-QT"
    cur["steps"] = [{"id": "s1", "type": "static"}]
    cur["temps"] = [{"kind": "face_temperature", "side": {"part": "Beam", "faces": [_end_face(an)]}, "value": "120"},
                    {"kind": "face_temperature", "side": {"part": "Beam", "faces": [x0]}, "value": "20"}]
    cur["reference_temperature_c"] = 20.0
    cur["fatigue"] = {"loading": "fully_reversed", "cycles_required": 1e6, "surface_factor": 0.9, "size_factor": 0.85}
    study = S.apply(an, cur, tmp_path / "parts")
    temps = [x for x in study["loads"] if x["type"] == "face_temperature"]
    assert sorted(x["temperature_c"] for x in temps) == [20, 120]
    assert study["reference_temperature_c"] == 20 and study["fatigue"] == cur["fatigue"]
    again = S.current(an)
    assert sorted(t["value"] for t in again["temps"]) == ["120", "20"] and again["fatigue"] == cur["fatigue"]
    assert [x["name"] for x in again["loads"]] == ["Force"]              # 温度不进“载荷 → 工况”表
    st, wd = F.prepare_run(an)
    st["mesh"] = {"size_mm": 5.0}
    st["checks"] = {"convergence": False}
    res = F.compute(st, wd)
    assert res["status"] == "ok", res.get("messages")
    t = res["data"]["steps"][0]["temperatures"][0]
    assert t["t_max_c"] == pytest.approx(120, abs=1e-6) and t["t_min_c"] == pytest.approx(20, abs=1e-6)
    assert res["data"]["fatigue"]["cycles_required"] == 1e6
    cur = S.current(an)
    cur["temps"], cur["fatigue"], cur["reference_temperature_c"] = [], None, None
    study = S.apply(an, cur, tmp_path / "parts")
    assert not [x for x in study["loads"] if x["type"] == "face_temperature"]
    assert "fatigue" not in study and "reference_temperature_c" not in study


@pytest.mark.parametrize("fat, msg", [
    ({"loading": "fully_reversed", "cycles_required": 1e6, "surface_factor": None, "size_factor": 0.9}, "表面系数"),
    ({"loading": "pulsating", "cycles_required": 1e6, "surface_factor": 0.9, "size_factor": 1.2}, "尺寸系数"),
    ({"loading": "alternate_cases", "cycles_required": 1e6, "surface_factor": 0.9, "size_factor": 0.9, "cases": ["A"]}, "两个"),
    ({"loading": "fully_reversed", "cycles_required": 1e6, "surface_factor": 0.9, "size_factor": 0.9, "step": "s9"}, "s9"),
])
def test_fatigue_and_temperature_errors(doc, tmp_path, fat, msg):
    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    cur = S.current(an)
    cur["parts"][0]["material"] = "45-QT"
    cur["steps"] = [{"id": "s1", "type": "static"}]
    cur["fatigue"] = fat
    with pytest.raises(S.SetupError, match=msg):
        S.apply(an, cur, tmp_path / "parts")
    cur["fatigue"] = None
    cur["temps"] = [{"kind": "face_temperature", "side": {"part": "Beam", "faces": [_end_face(an)]}, "value": "abc"}]
    with pytest.raises(S.SetupError, match="不是合适的数"):
        S.apply(an, cur, tmp_path / "parts")
    assert S.current(an)["fatigue"] is None and not S.current(an)["temps"]


def test_panel_bolt_temperature_and_fatigue(doc, tmp_path):
    """面板：温度表取选中的面、填 ℃；疲劳下拉与系数；应用后算例里都有"""
    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    import FreeCADGui

    from freecad_addon.fc import fem_flow as F
    from freecad_addon.gui import fem_setup_panel

    FreeCADGui.showMainWindow()
    an = _hand_built_cantilever(doc, tmp_path)
    p = fem_setup_panel.SetupPanel(an)
    box = p.parts.cellWidget(0, 1)
    box.setCurrentIndex(box.findData("45-QT"))
    p._add_temp({"kind": "face_temperature"})
    FreeCADGui.Selection.clearSelection()
    FreeCADGui.Selection.addSelection(doc.getObject("Beam"), _end_face(an))
    p._pick_temp()
    p.temps.item(0, 2).setText("90")
    p.ref_temp.setText("25")
    p.fat_loading.setCurrentIndex(p.fat_loading.findData("pulsating"))
    for k, v in (("cycles_required", "2000000"), ("surface_factor", "0.8"), ("size_factor", "0.9")):
        p.fat_fields[k].setText(v)
    assert p.apply(), p.info.text()
    st, _wd = F.prepare_run(an)
    assert [x["temperature_c"] for x in st["loads"] if x["type"] == "face_temperature"] == [90]
    assert st["reference_temperature_c"] == 25
    assert st["fatigue"] == {"loading": "pulsating", "cycles_required": 2e6, "surface_factor": 0.8, "size_factor": 0.9}


def test_section_probe_by_hand(doc, tmp_path):
    """截面合力探针（9.3）：悬臂固定面上的探针 = 支承反力 (0, 0, 100) N；再打开读得回；删掉后没了"""
    from freecad_addon.fc import fem_flow as F

    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    beam = doc.getObject("Beam")
    x0 = next(f"Face{i + 1}" for i, fc in enumerate(beam.Shape.Faces)
              if abs(fc.normalAt(0, 0).x) > 0.99 and abs(fc.CenterOfMass.x) < 1e-6)
    cur = S.current(an)
    assert cur["probes"] == []
    cur["parts"][0]["material"] = "45-QT"
    cur["steps"] = [{"id": "s1", "type": "static"}]
    cur["probes"] = [{"id": "root", "side": {"part": "Beam", "faces": [x0]}}]
    study = S.apply(an, cur, tmp_path / "parts")
    assert study["probes"][0]["id"] == "root" and len(study["probes"][0]["section"]["faces"]) == 1
    assert S.current(an)["probes"] == cur["probes"]
    st, wd = F.prepare_run(an)
    st["mesh"] = {"size_mm": 4.0}
    st["checks"] = {"convergence": False}
    res = F.compute(st, wd)
    assert res["status"] == "ok", res.get("messages")
    pr = res["data"]["steps"][0]["probes"][0]
    assert pr["force_n"][2] == pytest.approx(100, rel=0.005)
    cur = S.current(an)
    cur["probes"] = []
    assert "probes" not in S.apply(an, cur, tmp_path / "parts")
