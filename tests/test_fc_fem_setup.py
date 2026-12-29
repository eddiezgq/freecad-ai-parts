"""分析设置（细则-F2.5 G1）：不用 AI，手点写出多零件、弹塑性、工况组合、谐响应的算例。需要 FreeCAD。

规矩 ①“手点也必须能做”：这里写出的算例与一句话起草写出的是同一种，同样过 validate、同样能算。
"""

from __future__ import annotations

import json
import os

import pytest

from tests.test_fc_fem_flow import ROOT, _hand_built_cantilever

pytestmark = pytest.mark.freecad


@pytest.fixture
def doc(monkeypatch, tmp_path):
    import FreeCAD

    if os.environ.get("DISPLAY"):
        import FreeCADGui

        FreeCADGui.showMainWindow()
    monkeypatch.chdir(ROOT)
    d = FreeCAD.newDocument("fem_setup_test")
    d.saveAs(str(tmp_path / "setup.FCStd"))             # 存过盘：工作目录放在文档旁
    name = d.Name
    yield d
    if name in FreeCAD.listDocuments():
        FreeCAD.closeDocument(name)


def _setup():
    from freecad_addon.fc import fem_setup as S

    return S


def _two_blocks(doc):
    """两块 100×10×10 接成 200 长的悬臂：A 的 x = 0 固定，A、B 在 x = 100 绑定，B 的 x = 200 受 100 N（-z）"""
    import FreeCAD
    import ObjectsFem
    import Part

    a = doc.addObject("Part::Feature", "BlockA")
    a.Shape = Part.makeBox(100, 10, 10)
    b = doc.addObject("Part::Feature", "BlockB")
    b.Shape = Part.makeBox(100, 10, 10, FreeCAD.Vector(100, 0, 0))
    doc.recompute()

    def face(o, x):
        return next(f"Face{i + 1}" for i, f in enumerate(o.Shape.Faces)
                    if abs(f.normalAt(0, 0).x) > 0.99 and abs(f.CenterOfMass.x - x) < 1e-6)
    an = ObjectsFem.makeAnalysis(doc, "Analysis")
    fix = ObjectsFem.makeConstraintFixed(doc, "Fixed")
    fix.References = [(a, face(a, 0))]
    an.addObject(fix)
    tie = ObjectsFem.makeConstraintTie(doc, "Tie")
    tie.References = [(a, face(a, 100)), (b, face(b, 100))]
    an.addObject(tie)
    force = ObjectsFem.makeConstraintForce(doc, "Force")
    force.References = [(b, face(b, 200))]
    force.Force = FreeCAD.Units.Quantity("100 N")
    line = doc.addObject("Part::Line", "Dir")
    line.X1, line.Y1, line.Z1, line.X2, line.Y2, line.Z2 = 0, 0, 0, 0, 0, -10
    doc.recompute()
    force.Direction = (line, ["Edge1"])
    force.Reversed = False
    an.addObject(force)
    doc.recompute()
    return an


def test_current_lists_parts_loads_and_solver_steps(doc, tmp_path):
    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path, "frequency")
    cur = S.current(an)
    assert [p["name"] for p in cur["parts"]] == ["Beam"] and cur["parts"][0]["material"] is None
    assert [x["name"] for x in cur["loads"]] == ["Force"]
    assert cur["steps"][0]["type"] == "modal"                    # 没设置过：按求解器对象的分析类型


def test_two_parts_bonded_without_ai(doc, tmp_path):
    """手建分析原来只接管单个零件；分析设置接管两块，绑定连接读成 bonded，端部挠度对梁理论"""
    from analysis.common import materials
    from freecad_addon.fc import fem_flow as F

    S = _setup()
    an = _two_blocks(doc)
    with pytest.raises(F.FlowError, match="单个零件"):
        F.adopt(an, "45-QT", tmp_path / "p0")
    cur = S.current(an)
    assert sorted(p["name"] for p in cur["parts"]) == ["BlockA", "BlockB"]
    for p in cur["parts"]:
        p["material"] = "45-QT"
    cur["steps"] = [{"id": "s1", "type": "static"}]
    study = S.apply(an, cur, tmp_path / "parts")
    assert F.adopted(an) and len(study["bodies"]) == 2
    assert [c["type"] for c in study["connections"]] == ["bonded"]
    st, wd = F.prepare_run(an)
    st["mesh"] = {"size_mm": 4.0}
    st["checks"] = {"convergence": False}
    res = F.compute(st, wd)
    assert res["status"] == "ok", res.get("messages")
    e = materials.get("45-QT")["elastic_modulus_mpa"]
    theory = 100 * 200 ** 3 / (3 * e * 10 * 10 ** 3 / 12)
    assert res["data"]["steps"][0]["u_max_mm"] == pytest.approx(theory, rel=0.05)


def test_plasticity_cases_combination_and_harmonic(doc, tmp_path):
    """材料模型、工况、组合（系数要写出处）、谐响应分析步都能手点写出，读回与写入一致"""
    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    cur = S.current(an)
    cur["parts"][0].update(material="Q235", plasticity="perfectly_plastic")
    cur["load_cases"] = [{"id": "op", "name": "工作", "kind": "operating"}]
    cur["loads"][0]["case"] = "op"
    cur["combinations"] = [{"id": "c1", "factors": {"op": 1.5}}]
    cur["steps"] = [{"id": "s1", "type": "static", "combination": "c1"},
                    {"id": "h1", "type": "harmonic", "f_min_hz": 10, "f_max_hz": 2000, "n_points": 50, "damping_ratio": 0.02}]
    with pytest.raises(S.SetupError, match="出处"):
        S.apply(an, cur, tmp_path / "parts")
    assert "FapStudy" not in an.PropertiesList                    # 出错不留半截
    cur["combinations"][0]["basis"] = "用户指定"
    with pytest.raises(S.SetupError, match="工况"):
        bad = json.loads(json.dumps(cur))
        bad["loads"][0]["case"] = None
        S.apply(an, bad, tmp_path / "parts")
    with pytest.raises(S.SetupError, match="线性"):           # 程序的校验原样说给人：弹塑性不能做谐响应
        S.apply(an, cur, tmp_path / "parts")
    harmonic = cur["steps"].pop()
    study = S.apply(an, cur, tmp_path / "parts")
    assert study["bodies"][0]["plasticity"] == {"model": "perfectly_plastic"}
    assert study["loads"][0]["case"] == "op" and study["combinations"][0]["factors"] == {"op": 1.5}
    again = S.current(an)
    assert again["parts"][0]["plasticity"] == "perfectly_plastic" and again["loads"][0]["case"] == "op"
    again["parts"][0]["plasticity"] = "elastic"
    again["steps"].append(harmonic)
    study = S.apply(an, again, tmp_path / "parts")
    assert "plasticity" not in study["bodies"][0]
    assert [s["type"] for s in study["steps"]] == ["static", "harmonic"]
    from freecad_addon.fc import fem_flow as F

    st, _wd = F.prepare_run(an)
    assert st["steps"] == study["steps"] and st["loads"][0]["case"] == "op"


def test_cracks_by_hand_round_trip(doc, tmp_path):
    """裂纹表与断裂分析步（细则-F16）：写进算例、读回一致、改一处不影响别的；没选位置、没写出处都拒绝"""
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_crack as CR

    S = _setup()
    an = _two_blocks(doc)
    cur = S.current(an)
    assert cur["cracks"] == []
    for p in cur["parts"]:
        p["material"] = "45-QT"
    cur["cracks"] = [{"id": "k1", "part": "BlockA", "point_mm": [50, 5, 10], "crack": CR.crack_of("深 a mm=2；半长 c mm=3；尺寸依据=磁粉探伤", "surface"),
                      "fracture": CR.fracture_of("断裂韧度 MPa·√m=60；韧度出处=试验报告；扩展数据库=steel-martensitic")}]
    cur["steps"] = [{"id": "s1", **S.step_of("fracture", {"crack": "k1", "compute_limit": True})},
                    {"id": "s2", **S.step_of("crack_growth", {"crack": "k1", "min_over_max": 0.0, "cycles_required": 1e6})}]
    study = S.apply(an, cur, tmp_path / "parts")
    bid = next(b["id"] for b in study["bodies"] if b.get("fracture"))
    assert study["cracks"] == [{"id": "k1", "body": bid, "shape": "surface", "center_mm": [50, 5, 10], "depth_mm": 2, "half_length_mm": 3, "size_basis": "磁粉探伤"}]
    assert next(b for b in study["bodies"] if b["id"] == bid)["fracture"] == {"toughness_mpa_sqrt_m": 60, "toughness_basis": "试验报告", "growth": {"library": "steel-martensitic"}}
    assert B.fem_to_study(an)[0] == study
    again = S.current(an)
    assert again["cracks"][0]["part"] == "BlockA" and again["steps"] == study["steps"]
    assert S.apply(an, again, tmp_path / "parts") == study
    with pytest.raises(S.SetupError, match="还没选位置"):
        S.apply(an, {**again, "cracks": [{**again["cracks"][0], "point_mm": None}]}, tmp_path / "parts")
    assert B.fem_to_study(an)[0] == study                      # 出错时分析节点不变
    gone = S.apply(an, {**again, "cracks": [], "steps": [{"id": "s1", "type": "static"}]}, tmp_path / "parts")
    assert "cracks" not in gone and not any(b.get("fracture") for b in gone["bodies"])


def test_rotor_on_bearings_only_round_trip(doc, tmp_path):
    """转子表与转子分析步（细则-F18）：轴上没有任何 FEM 约束也能认出零件；轴承自动编号、按轴颈面对上；读回一致"""
    import FreeCAD
    import ObjectsFem
    import Part

    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_rotor as RO

    S = _setup()
    sh = doc.addObject("Part::Feature", "Shaft")
    s = [Part.makeCylinder(d / 2, b - a, FreeCAD.Vector(0, 0, a)) for a, b, d in ((0, 10, 18), (10, 90, 20), (90, 100, 18))]
    sh.Shape = s[0].multiFuse(s[1:])
    an = ObjectsFem.makeAnalysis(doc, "Analysis")
    doc.recompute()
    cyl = lambda z: next(f"Face{i + 1}" for i, f in enumerate(sh.Shape.Faces) if "Cylinder" in f.Surface.TypeId and abs(f.CenterOfMass.z - z) < 1e-6)
    cur = S.current(an)
    assert [p["name"] for p in cur["parts"]] == ["Shaft"] and cur["rotor"] == []
    cur["parts"][0]["material"] = "Q235"
    side = lambda z: {"part": "Shaft", "faces": [cyl(z)]}
    cur["links"] = [{"kind": "bearing", "a": side(z), "params": S.parse_params("bearing", "轴向方向=0,0,1", S.LINK_PARAMS, S.LINK_NAMES)} for z in (5, 95)]
    cur["rotor"] = [{"kind": "attachment", "side": side(50), "params": RO.params_of("attachment", "名称=盘；质量 kg=2；绕转轴的惯量 kg·m²=0.01；绕横向轴的惯量 kg·m²=0.005")},
                    {"kind": "bearing", "side": side(95), "params": RO.params_of("bearing", "kxx N/mm=2000；kyy N/mm=1000；出处=样本")},
                    {"kind": "unbalance", "side": side(50), "params": RO.params_of("unbalance", "不平衡量 g·mm=10")}]
    cur["steps"] = [{"id": "s1", **S.step_of("rotor", S.parse_params("rotor", "轴线上一点 mm=0,0,0；轴线方向=0,0,1；最高转速 转/分=9000"))}]
    study = S.apply(an, cur, tmp_path / "parts")
    st = study["steps"][0]
    ids = [c["id"] for c in study["connections"]]
    assert study["supports"] == [] and len(set(ids)) == 2 and st["bearings"][0]["connection"] == ids[1]
    assert st["attachments"][0]["faces"] == st["unbalance"][0]["faces"]
    assert B.fem_to_study(an)[0] == study
    again = S.current(an)
    assert [r["kind"] for r in again["rotor"]] == ["attachment", "bearing", "unbalance"] and again["rotor"][1]["side"] == side(95)
    assert S.apply(an, again, tmp_path / "parts") == study


def test_remote_table_round_trip(doc, tmp_path):
    """远端点表（细则-F19）：四种条目写进算例、读回一致；把约束改成载荷会换对象；删掉就没了"""
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_remote as RM

    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    cur = S.current(an)
    assert cur["remote"] == []
    cur["parts"][0]["material"] = "Q235"
    part = cur["parts"][0]["name"]
    row = lambda kind, text, n: {"kind": kind, "side": {"part": part, "faces": [f"Face{n}"]}, "params": RM.params_of(kind, text)}
    cur["remote"] = [row("remote_displacement", "远端点 mm=1,2,3；连接方式=刚性；x 位移 mm=0；绕 y 转角 °=0.1", 2),
                     row("mass", "质量 kg=2；质心 mm=9,0,0；绕 x 惯量 kg·m²=0.005；绕 y 惯量 kg·m²=0.003；绕 z 惯量 kg·m²=0.003；连接方式=柔性", 3),
                     row("remote_load", "远端点 mm=9,0,0；力 N=0,0,5", 4), row("elastic_support", "单位面积刚度 N/mm³=10", 5)]
    study = S.apply(an, cur, tmp_path / "parts")
    sup = {x["type"]: x for x in study["supports"]}
    lo = {x["type"]: x for x in study["loads"]}
    assert sup["remote_displacement"]["ry_deg"] == 0.1 and sup["remote_displacement"]["behavior"] == "rigid" and "uy_mm" not in sup["remote_displacement"]
    assert sup["elastic_support"]["stiffness_n_per_mm3"] == 10 and lo["remote_load"]["force_n"] == [0, 0, 5]
    assert lo["mass"]["inertia_kg_m2"] == {"ixx": 0.005, "iyy": 0.003, "izz": 0.003} and lo["mass"]["point_mm"] == [9, 0, 0]
    assert B.fem_to_study(an)[0] == study
    again = S.current(an)
    assert sorted(r["kind"] for r in again["remote"]) == sorted(r["kind"] for r in cur["remote"])
    assert S.apply(an, again, tmp_path / "parts") == study
    r = next(x for x in again["remote"] if x["kind"] == "remote_displacement")
    r.update(kind="remote_load", params=RM.params_of("remote_load", "远端点 mm=1,2,3；力矩 N·m=0,1,0"))
    again["remote"] = [x for x in again["remote"] if x["kind"] == "remote_load"]
    study = S.apply(an, again, tmp_path / "parts")
    assert {x["type"] for x in study["supports"]} == {"fixed"} and [x["type"] for x in study["loads"]].count("remote_load") == 2


def test_curve_needs_points_and_source(doc, tmp_path):
    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    cur = S.current(an)
    cur["parts"][0].update(material="Q235", plasticity="curve", curve={"points": [{"true_stress_mpa": 235, "plastic_strain": 0}]})
    with pytest.raises(S.SetupError, match="出处"):
        S.apply(an, cur, tmp_path / "parts")
    cur["parts"][0]["curve"] = {"points": [{"true_stress_mpa": 235, "plastic_strain": 0}, {"true_stress_mpa": 300, "plastic_strain": 0.05}],
                                "source": "试验报告 QR-T-1"}
    study = S.apply(an, cur, tmp_path / "parts")
    assert study["bodies"][0]["plasticity"]["model"] == "curve" and study["bodies"][0]["plasticity"]["source"] == "试验报告 QR-T-1"


def test_setup_button_in_fem_workbench():
    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    import FreeCADGui

    from freecad_addon.gui import fem_commands

    FreeCADGui.showMainWindow()
    fem_commands.register()
    try:
        assert "FAP_FemSetup" in fem_commands.CMDS and FreeCADGui.Command.get("FAP_FemSetup") is not None
        assert "FAP_FemCurves" in fem_commands.CMDS and FreeCADGui.Command.get("FAP_FemCurves") is not None
    finally:
        FreeCADGui.removeWorkbenchManipulator(FreeCADGui._fap_fem_manipulator)
        del FreeCADGui._fap_fem_manipulator


def test_panel_round_trip_and_curves_window(doc, tmp_path):
    """面板：选材料、改分析步为谐响应（参数文字）、应用；算完点“结果曲线”出两条曲线的图"""
    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    import FreeCADGui

    from freecad_addon.fc import fem_flow as F
    from freecad_addon.gui import fea_panel, fem_commands, fem_setup_panel

    FreeCADGui.showMainWindow()
    an = _hand_built_cantilever(doc, tmp_path)
    p = fem_setup_panel.SetupPanel(an)
    assert "没有应用" in (p.apply() or p.info.text())              # 还没选材料
    box = p.parts.cellWidget(0, 1)
    box.setCurrentIndex(box.findData("45-QT"))
    kind = p.steps.cellWidget(0, 1)
    kind.setCurrentIndex(kind.findData("harmonic"))
    assert "最低频率 Hz" in p.hint.text()
    p.steps.item(0, 2).setText("最低频率 Hz=50；最高频率 Hz=3000；阻尼比=0.02；点数=60；模态数=6")
    assert p.apply(), p.info.text()
    assert "已写进分析节点" in p.info.text()
    st, wd = F.prepare_run(an)
    assert st["steps"][0]["type"] == "harmonic" and st["steps"][0]["f_max_hz"] == 3000
    st["mesh"] = {"size_mm": 4.0}
    res = F.compute(st, wd)
    assert res["status"] == "ok", res.get("messages")
    F.finish_run(an, res, wd)
    FreeCADGui.Selection.clearSelection()
    FreeCADGui.Selection.addSelection(an)
    fem_commands.FemCurvesCommand().Activated()
    dlg = fea_panel.LAST_CURVES
    assert dlg is not None and (wd / "curves.png").is_file()
    dlg.close()


def test_thermal_window_transient_fields():
    """热分析窗口（细则-F2.5 G3）：勾“瞬态”就带上时长、步数、初温；没填数就说清楚，不猜"""
    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    import FreeCADGui

    from freecad_addon.gui import fea_panel

    FreeCADGui.showMainWindow()
    p = fea_panel.FeaPanel()
    p.step_path = "x.step"
    assert "transient" not in p.setup()
    p.transient.setChecked(True)
    with pytest.raises(ValueError):
        p.setup()
    p.t_duration.setText("60")
    p.t_steps.setText("30")
    p.t_t0.setText("20")
    assert p.setup()["transient"] == {"duration_s": 60.0, "steps": 30, "t0_c": 20.0}


def test_mesh_size(doc, tmp_path):
    """细则-F3：网格尺寸在分析设置里手填；空 = 自动；不是正数报错"""
    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    cur = S.current(an)
    cur["parts"][0]["material"] = "45-QT"
    cur["mesh_size_mm"] = -1
    with pytest.raises(S.SetupError, match="网格尺寸"):
        S.apply(an, cur, tmp_path / "parts")
    cur["mesh_size_mm"] = 1.5
    study = S.apply(an, cur, tmp_path / "parts")
    assert study["mesh"]["size_mm"] == 1.5 and S.current(an)["mesh_size_mm"] == 1.5
    cur["mesh_size_mm"] = None
    study = S.apply(an, cur, tmp_path / "parts")
    assert "size_mm" not in (study.get("mesh") or {})
    cur["mesh_element"] = "hex8"                      # 细则-F5：分析设置里选扫掠六面体
    study = S.apply(an, cur, tmp_path / "parts")
    assert study["mesh"] == {"element": "hex", "hex_type": "C3D8I"} and S.current(an)["mesh_element"] == "hex8"
    cur["mesh_element"] = "tet"
    study = S.apply(an, cur, tmp_path / "parts")
    assert "element" not in (study.get("mesh") or {}) and S.current(an)["mesh_element"] == "tet"
    cur["mesh_element"] = "pyramid"
    with pytest.raises(S.SetupError, match="网格单元"):
        S.apply(an, cur, tmp_path / "parts")


def _end_face(an):
    beam = an.Document.getObject("Beam")
    return next(f"Face{i + 1}" for i, f in enumerate(beam.Shape.Faces)
                if abs(f.normalAt(0, 0).x) > 0.99 and abs(f.CenterOfMass.x - 100) < 1e-6)


def test_grounded_spring_link_by_hand(doc, tmp_path):
    """细则-F4 PR ④：分析设置里手加连接——悬臂端面接一根接地弹簧（沿 z，刚度 = 梁端刚度 3EI/L³），端部挠度减半；
    再打开面板读得回这一行；删掉这一行后连接没了"""
    from analysis.common import materials
    from freecad_addon.fc import fem_flow as F

    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    e = materials.get("45-QT")["elastic_modulus_mpa"]
    kb = 3 * e * (10 * 10 ** 3 / 12) / 100 ** 3
    cur = S.current(an)
    assert cur["links"] == []
    cur["parts"][0]["material"] = "45-QT"
    cur["steps"] = [{"id": "s1", "type": "static"}]
    cur["links"] = [{"kind": "spring", "id": "k1", "a": {"part": "Beam", "faces": [_end_face(an)]}, "b": None,
                     "params": S.parse_params("spring", f"方向=0, 0, 1；刚度 N/mm={kb:.6g}", S.LINK_PARAMS, S.LINK_NAMES)}]
    study = S.apply(an, cur, tmp_path / "parts")
    lk = study["connections"][0]
    assert lk["type"] == "spring" and "b" not in lk and lk["direction"] == [0, 0, 1] and lk["stiffness_n_per_mm"] == pytest.approx(kb)
    again = S.current(an)["links"]
    assert len(again) == 1 and again[0]["a"]["faces"] == [_end_face(an)] and again[0]["b"] is None
    assert S.format_params(again[0]["params"], S.LINK_PARAMS, "spring").startswith("方向=0, 0, 1")
    st, wd = F.prepare_run(an)
    st["mesh"] = {"size_mm": 4.0}
    st["checks"] = {"convergence": False}
    res = F.compute(st, wd)
    assert res["status"] == "ok", res.get("messages")
    s1 = res["data"]["steps"][0]
    alone = 100 / kb
    assert s1["u_max_mm"] == pytest.approx(alone / 2, rel=0.05)          # 梁与弹簧并联：F / (kb + k)
    assert s1["links"][0]["force_n"][2] == pytest.approx(-50, rel=0.05) or s1["links"][0]["force_n"][2] == pytest.approx(50, rel=0.05)
    cur = S.current(an)
    cur["links"] = []
    study = S.apply(an, cur, tmp_path / "parts")
    assert not study.get("connections") and not S.current(an)["links"]


def test_link_needs_faces_and_known_params(doc, tmp_path):
    S = _setup()
    an = _hand_built_cantilever(doc, tmp_path)
    cur = S.current(an)
    cur["parts"][0]["material"] = "45-QT"
    cur["links"] = [{"kind": "bearing", "a": None, "b": None, "params": {}}]
    with pytest.raises(S.SetupError, match="还没选一侧的面"):
        S.apply(an, cur, tmp_path / "parts")
    with pytest.raises(S.SetupError, match="没有参数“刚度”"):
        S.parse_params("bearing", "刚度=5", S.LINK_PARAMS, S.LINK_NAMES)
    assert S.parse_params("bearing", "轴向方向=1,0,0；轴向固定=是", S.LINK_PARAMS, S.LINK_NAMES) == {"axis_dir": [1, 0, 0], "axial": "fixed"}
    assert not S.current(an)["links"]                                   # 出错时分析节点不变


def test_panel_adds_link(doc, tmp_path):
    """面板：加一行轴承、一侧取选中的面、另一侧接地、写参数，应用后算例里有这个轴承"""
    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    import FreeCADGui

    from freecad_addon.gui import fem_setup_panel

    FreeCADGui.showMainWindow()
    an = _hand_built_cantilever(doc, tmp_path)
    p = fem_setup_panel.SetupPanel(an)
    box = p.parts.cellWidget(0, 1)
    box.setCurrentIndex(box.findData("45-QT"))
    p._add_link({"kind": "bearing"})
    assert "径向刚度 N/mm" in p.hint.text()
    FreeCADGui.Selection.clearSelection()
    FreeCADGui.Selection.addSelection(doc.getObject("Beam"), _end_face(an))
    p._pick(1)
    assert p.links.item(0, 1).data(256) == {"part": "Beam", "faces": [_end_face(an)]}
    p.links.item(0, 3).setText("轴向方向=1, 0, 0；径向刚度 N/mm=5000")
    assert p.apply(), p.info.text()
    from freecad_addon.fc import fem_flow as F

    st, _wd = F.prepare_run(an)
    assert st["connections"][0] == {"type": "bearing", "a": st["connections"][0]["a"], "axis_dir": [1, 0, 0],
                                    "radial_stiffness_n_per_mm": 5000.0}
