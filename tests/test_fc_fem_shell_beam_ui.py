"""壳、梁走界面（细则-F5b 决定 1、2，PR ②）：只用 FEM 工作台的工具手建——Part 面 + “壳厚度”、草图线 + “梁截面”——
在“分析设置”（fem_setup.apply）里选材料、填箱形截面 / 截面方向、选壳单元，计算，对解析解。需要 FreeCAD。"""

from __future__ import annotations

import math
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_section_text_round_trip():
    from freecad_addon.fc import fem_setup as S

    box = {"shape": "box", "width_mm": 60.0, "height_mm": 40.0, "wall_mm": 3.0, "orientation": [0.0, 1.0, 0.0]}
    assert S.parse_section(S.format_section(box)) == box
    assert S.parse_section("方向=0，0，1") == {"orientation": [0.0, 0.0, 1.0]}
    assert S.parse_section("") == {}
    assert S.format_section({"shape": "circle", "diameter_mm": 10}) == ""
    for bad, msg in (("箱形; 宽=60; 高=40; 方向=0,1,0", "壁厚"), ("箱形; 宽=60; 高=40; 壁厚=25; 方向=0,1,0", "一半"),
                     ("宽=60", "只给箱形"), ("方向=0,0,0", "不对"), ("长=3", "没有")):
        with pytest.raises(S.SetupError, match=msg):
            S.parse_section(bad)


@pytest.fixture
def doc(monkeypatch, tmp_path):
    import FreeCAD

    if os.environ.get("DISPLAY"):
        import FreeCADGui

        FreeCADGui.showMainWindow()
    monkeypatch.chdir(ROOT)
    d = FreeCAD.newDocument("shell_beam_ui")
    d.saveAs(str(tmp_path / "sb.FCStd"))
    name = d.Name
    yield d
    if name in FreeCAD.listDocuments():
        FreeCAD.closeDocument(name)


def _analysis(doc, kind="static"):
    import ObjectsFem

    an = ObjectsFem.makeAnalysis(doc, "Analysis")
    solver = ObjectsFem.makeSolverCalculiXCcxTools(doc) if hasattr(ObjectsFem, "makeSolverCalculiXCcxTools") \
        else ObjectsFem.makeSolverCalculiX(doc)
    solver.AnalysisType = kind
    an.addObject(solver)
    return an


def _dir_line(doc, name, v):
    line = doc.addObject("Part::Line", name)
    line.X1, line.Y1, line.Z1 = 0, 0, 0
    line.X2, line.Y2, line.Z2 = v
    doc.recompute()
    return line


def _cfg(an, mat, **kw):
    from freecad_addon.fc import fem_setup as S

    cfg = S.current(an)
    for p in cfg["parts"]:
        p["material"] = mat
        if "section" in kw:
            p["section"] = kw["section"]
    for k in ("mesh_size_mm", "shell_element"):
        if k in kw:
            cfg[k] = kw[k]
    return cfg


def _plate(doc, a=200.0, t=2.0, q=0.01):
    """简支方板：Part 面 a × a、壳厚度 t、四边 z = 0、两条边挡住平面内刚体运动，均布压力 q（MPa）"""
    import FreeCAD
    import ObjectsFem
    import Part

    pl = doc.addObject("Part::Feature", "Plate")
    pl.Shape = Part.makePlane(a, a)
    doc.recompute()
    an = _analysis(doc)
    g = ObjectsFem.makeElementGeometry2D(doc, t, "ShellThickness")
    g.References = [(pl, "Face1")]
    an.addObject(g)
    ss = ObjectsFem.makeConstraintDisplacement(doc, "SimplySupported")
    ss.References = [(pl, tuple(f"Edge{i}" for i in range(1, 5)))]
    ss.xFree, ss.yFree, ss.zFree = True, True, False
    ss.zDisplacement = FreeCAD.Units.Quantity("0 mm")
    an.addObject(ss)
    e = {(round(x.CenterOfMass.x), round(x.CenterOfMass.y)): i + 1 for i, x in enumerate(pl.Shape.Edges)}
    for name, ed, free in (("EdgeX0", e[(0, round(a / 2))], (False, True)), ("EdgeY0", e[(round(a / 2), 0)], (True, False))):
        c = ObjectsFem.makeConstraintDisplacement(doc, name)     # 壳只认边、面：x = 0 边挡 x、y = 0 边挡 y（平面内刚体运动）
        c.References = [(pl, f"Edge{ed}")]
        c.xFree, c.yFree, c.zFree = free[0], free[1], True
        c.xDisplacement = c.yDisplacement = FreeCAD.Units.Quantity("0 mm")
        an.addObject(c)
    pr = ObjectsFem.makeConstraintPressure(doc, "Pressure")
    pr.References = [(pl, "Face1")]
    pr.Pressure = FreeCAD.Units.Quantity(f"{q} MPa")
    an.addObject(pr)
    doc.recompute()
    return an, pl


@pytest.mark.freecad
@pytest.mark.parametrize("element", ["S6", "S8R"])
def test_hand_built_shell_plate(doc, element):
    """细则-F5b 3.3 的单元测试版：简支方板 a/t = 100，均布压力：跨中挠度对 Kirchhoff（0.00406 q a⁴ / D）≤ 2 %"""
    from analysis.common import materials
    from freecad_addon.fc import fem_flow as F
    from freecad_addon.fc import fem_setup as S

    a, t, q = 200.0, 2.0, 0.01
    an, pl = _plate(doc, a, t, q)
    cur = S.current(an)
    assert [(p["name"], p["kind"]) for p in cur["parts"]] == [(pl.Name, "shell")] and cur["shell_element"] == "S6"
    study = S.apply(an, _cfg(an, "45-QT", shell_element=element, mesh_size_mm=10.0))
    b = study["bodies"][0]
    assert b["kind"] == "shell" and b["thickness_mm"] == pytest.approx(t)
    assert b.get("shell_element", "S6") == element and S.current(an)["shell_element"] == element
    st, wd = F.prepare_run(an)
    res = F.compute(st, wd)
    assert res["status"] == "ok", res.get("messages")
    m = materials.get("45-QT")
    E, nu = m["elastic_modulus_mpa"], m["poisson_ratio"]
    D = E * t ** 3 / (12 * (1 - nu ** 2))
    assert res["data"]["steps"][0]["u_max_mm"] == pytest.approx(0.00406 * q * a ** 4 / D, rel=0.02)


def _beam(doc, L=500.0):
    """悬臂梁：Part 线 0 → L（沿 x）、梁截面（矩形外廓，箱形在“分析设置”里填）、起点固定、终点 −z 力 1000 N"""
    import FreeCAD
    import ObjectsFem
    import Part

    ln = doc.addObject("Part::Feature", "Axis")
    ln.Shape = Part.makeLine(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(L, 0, 0))
    doc.recompute()
    an = _analysis(doc)
    g = ObjectsFem.makeElementGeometry1D(doc, name="BeamSection")
    g.SectionType, g.RectWidth, g.RectHeight = "Rectangular", "60 mm", "40 mm"
    g.References = [(ln, "Edge1")]
    an.addObject(g)
    v0 = next(i + 1 for i, x in enumerate(ln.Shape.Vertexes) if abs(x.X) < 1e-6)
    fix = ObjectsFem.makeConstraintFixed(doc, "Fixed")
    fix.References = [(ln, f"Vertex{v0}")]
    an.addObject(fix)
    f = ObjectsFem.makeConstraintForce(doc, "Force")
    f.References = [(ln, f"Vertex{3 - v0}")]
    f.Force = FreeCAD.Units.Quantity("1000 N")
    f.Direction = (_dir_line(doc, "Down", (0, 0, -10)), ["Edge1"])
    f.Reversed = False
    an.addObject(f)
    doc.recompute()
    return an, ln


@pytest.mark.freecad
def test_hand_built_box_beam(doc):
    """细则-F5b 3.4 的单元测试版：悬臂箱形梁 60 × 40 × 3、长 1000（L/h = 25），端部 1000 N：挠度对 PL³/3EI + PL/(κGA) ≤ 2 %；
    根部弯矩、剪力（独立 Timoshenko 复核）对 PL、P ≤ 0.1 %，“沿轴线”画得出；没填方向时算前报“要填截面方向”。
    （长 500、L/h = 12.5 时 CalculiX 的箱形截面剪切比按腹板面积算的 Timoshenko 硬，轴线位移差 1.3 %，复核判未知、不画——
    这是本来就该有的结果，见细则-F5b 第六节）"""
    from analysis.common import materials
    from analysis.fea import frame
    from freecad_addon.fc import fem_flow as F
    from freecad_addon.fc import fem_setup as S

    L, P = 1000.0, 1000.0
    an, _ln = _beam(doc, L)
    cur = S.current(an)
    assert cur["parts"][0]["kind"] == "beam" and cur["parts"][0]["section"] == ""
    with pytest.raises(S.SetupError, match="方向"):
        S.apply(an, _cfg(an, "45-QT"))
    box = "箱形; 宽=60; 高=40; 壁厚=3; 方向=0,1,0"
    study = S.apply(an, _cfg(an, "45-QT", section=S.parse_section(box), mesh_size_mm=20.0))
    b = study["bodies"][0]
    assert b["kind"] == "beam" and b["section"] == S.parse_section(box)
    assert S.current(an)["parts"][0]["section"] == box
    st, wd = F.prepare_run(an)
    res = F.compute(st, wd)
    assert res["status"] == "ok", res.get("messages")
    m = materials.get("45-QT")
    E, nu = m["elastic_modulus_mpa"], m["poisson_ratio"]
    c = frame.section(b["section"], nu)
    G = E / (2 * (1 + nu))
    ref = P * L ** 3 / (3 * E * c["Iy"]) + P * L / (c["kz"] * G * c["A"])
    s0 = res["data"]["steps"][0]
    assert s0["u_max_mm"] == pytest.approx(ref, rel=0.02)
    sf = s0["beam"]["section_forces_max"]
    assert abs(sf["My"]["value"]) == pytest.approx(P * L, rel=1e-3) and abs(sf["Vz"]["value"]) == pytest.approx(P, rel=1e-3)
    assert math.isclose(abs(sf["My"]["at_mm"][0]), 0.0, abs_tol=1e-6)
    from freecad_addon.fc import fem_curves as FC

    items, note = FC.axis_charts(s0)                    # “沿轴线”一页：根部弯矩 PL、全长剪力 P
    assert note is None
    my = next(c for c in items if "My" in c["title"])
    vz = next(c for c in items if "Vz" in c["title"])
    root = my["y"][0] if my["x"][0] == 0 and abs(my["y"][0]) > abs(my["y"][-1]) else my["y"][-1]
    assert abs(root) == pytest.approx(P * L, rel=1e-3) and min(abs(v) for v in my["y"]) < 1e-6 * P * L
    assert all(abs(v) == pytest.approx(P, rel=1e-3) for v in vz["y"])


def _beam_step(diff=0.001):
    """两段悬臂（0→250→500，沿 x），端部 −z 1000 N：单元端力按 frame.py 的约定（a 端是作用在单元上的力）"""
    seg = [((0, 0, 0), (250, 0, 0), 500000.0, 250000.0), ((500, 0, 0), (250, 0, 0), 0.0, 250000.0)]     # 第二段反着存
    dia = []
    for a, b, ma, mb in seg:
        rev = a[0] > b[0]
        vz = -1000.0 if rev else 1000.0
        dia.append({"a_mm": list(a), "b_mm": list(b), **{f"{k}_a": 0.0 for k in ("N", "Vy", "T", "Mz")},
                    **{f"{k}_b": 0.0 for k in ("N", "Vy", "T", "Mz")}, "Vz_a": -vz, "Vz_b": vz, "My_a": -ma, "My_b": mb})
    return {"id": "s1", "type": "static", "beam": {"diagram": dia, "review_diff_ratio": diff}}


def test_axis_charts_order_and_unknown():
    from freecad_addon.fc import fem_curves as FC

    items, note = FC.axis_charts(_beam_step())
    assert note is None and len(items) == 6
    my = next(c for c in items if "My" in c["title"])
    assert my["x"] == [0.0, 250.0, 250.0, 500.0]
    assert my["y"][0] == pytest.approx(500000.0) and my["y"][-1] == pytest.approx(0.0)
    items, note = FC.axis_charts(_beam_step(0.05))
    assert not items and "未知" in note and "5.00%" in note
    st = {"id": "s1", "shell_layers": {"vm_top_max_mpa": 30.0, "vm_mid_max_mpa": 2.0, "vm_bottom_max_mpa": 29.0,
                                        "vm_top_max_at": [1, 2, 3], "vm_mid_max_at": [0, 0, 0], "vm_bottom_max_at": [1, 2, 2],
                                        "max_surface": "top"}}
    assert FC.shell_surface(st, "bottom") == {"vm_max_mpa": 29.0, "at_mm": [1, 2, 2], "max_surface": "top"}
    assert FC.shell_surface({"id": "x"}, "top") is None
