"""柔性体对解析解（wenquest-cad 细则-0.7.6 第十三节 5，对标 Adams 5.1 Flex）。需要 FreeCAD、gmsh、CalculiX。

6061-T6 铝杆 400 × 10 × 10 mm，一端用固定副焊在机架上（运动副落在端面中心 → 端面整面连接），模态缩减后静平衡再线性化：
前三阶弯曲频率对欧拉–伯努利悬臂梁 f = (βL)²/(2πL²)·√(EI/(ρA))，βL = 1.8751、4.6941、7.8548，差 < 1 %。
原来运动副取 2 倍网格尺寸的球（把侧面一截也焊死）、缺省网格厚度方向只有一层，频率高 13 %。
"""
from __future__ import annotations

import math

import pytest

pytestmark = pytest.mark.freecad

L, A_ = 400.0, 10.0


@pytest.fixture
def bar():
    import FreeCAD as App
    import Part

    from analysis.common.solvers import find_ccx

    pytest.importorskip("gmsh")
    if find_ccx() is None:
        pytest.skip("没有 CalculiX")
    doc = App.newDocument("cantilever")
    o = doc.addObject("Part::Feature", "Bar")
    o.Shape = Part.makeBox(L, A_, A_, App.Vector(0, -A_ / 2, -A_ / 2))
    doc.recompute()
    yield o
    App.closeDocument(doc.Name)


def test_default_mesh_size_and_face_interface(bar):
    from freecad_addon.fc import mbd_flex as MF

    s = MF.default_mesh_size(bar.Shape)
    assert s == pytest.approx(5.0)                                   # 厚度 10 mm 的一半（对角线 / 30 是 13.4）
    itf = MF._interfaces({"joints": [{"body_i": "ground", "body_j": "Bar", "point_mm": [0, 0, 0]}]}, "Bar", bar.Shape, s)
    assert itf[0]["normal"] == pytest.approx([-1, 0, 0]) or itf[0]["normal"] == pytest.approx([1, 0, 0])


def test_cantilever_frequencies_vs_euler_bernoulli(bar):
    from analysis.mbd.dae.run import run_model
    from freecad_addon.fc import mbd_flex as MF

    model = {"format": "mbd-model/1", "name": "悬臂梁", "gravity_mm_s2": [0, 0, 0],
             "analysis": {"type": "static_then_linear", "end_time_s": 1, "output_steps": 1},
             "bodies": [{"id": "Bar", "mass_kg": 1.0, "cm_mm": [200, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-2, "izz": 1e-2},
                         "source": "FreeCAD Bar，测试"}],
             "joints": [{"id": "weld", "type": "fixed", "body_i": "ground", "body_j": "Bar", "point_mm": [0, 0, 0]}]}
    MF.make_flexible(model, {"Bar": bar}, {"Bar": {"material": "6061-T6"}})
    d, _ = run_model(model)
    f = sorted(m["frequency_hz"] for m in d["linear"]["modes"] if m["frequency_hz"] > 1e-3)
    E, rho = 68900e6, 2700.0
    base = math.sqrt(E * (A_ * 1e-3) ** 4 / 12 / (rho * (A_ * 1e-3) ** 2)) / (2 * math.pi * (L * 1e-3) ** 2)
    for got, bl in zip((f[0], f[2], f[4]), (1.8751, 4.6941, 7.8548), strict=True):
        assert got == pytest.approx(bl * bl * base, rel=0.01)
    assert f[0] == pytest.approx(f[1], rel=1e-3)                    # 方截面：两个方向相同


def test_damping_column_reaches_model_and_silences_residual_hint(bar):
    """ADR-0250：突加自重后无阻尼悬臂梁一直振，算完提示；“阻尼比”一栏填 0.1（面板 flex_settings 给出的格式）传进模型，末段已衰减，不提示"""
    from analysis.mbd.dae.run import run_model
    from freecad_addon.fc import mbd_flex as MF

    def run(spec):
        model = {"format": "mbd-model/1", "name": "悬臂梁", "gravity_mm_s2": [0, 0, -9810],
                 "analysis": {"type": "dynamic", "end_time_s": 0.3, "output_steps": 300},
                 "bodies": [{"id": "Bar", "mass_kg": 1.0, "cm_mm": [200, 0, 0], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-2, "izz": 1e-2},
                             "source": "FreeCAD Bar，测试"}],
                 "joints": [{"id": "weld", "type": "fixed", "body_i": "ground", "body_j": "Bar", "point_mm": [0, 0, 0]}]}
        MF.make_flexible(model, {"Bar": bar}, {"Bar": spec})
        return model, *run_model(model)

    model, d, msgs = run({"material": "6061-T6"})
    assert model["bodies"][0]["flex"]["damping_ratio"] == 0.0
    assert d["flex"]["Bar"]["residual_vibration"]["share"] > 0.05 and any("没有阻尼" in str(m) for m in msgs)
    model, d, msgs = run({"material": "6061-T6", "damping_ratio": 0.1})
    assert model["bodies"][0]["flex"]["damping_ratio"] == 0.1
    assert "residual_vibration" not in d["flex"]["Bar"] and not any("没有阻尼" in str(m) for m in msgs)

