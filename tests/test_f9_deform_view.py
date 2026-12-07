"""F9 零件变形的着色与 FreeCAD 显示（ADR-0184 实现记录 PR ④）。"""

from __future__ import annotations

import numpy as np
import pytest

from freecad_addon.core.deform_colors import MID, NEG, POS, diverging, legend_stops


def test_diverging_is_symmetric_with_neutral_zero():
    c = diverging([-2.0, -1.0, 0.0, 1.0, 2.0, 5.0], vmax=2.0)
    assert c[2] == MID and c[0] == pytest.approx(NEG) and c[4] == pytest.approx(POS) and c[5] == pytest.approx(POS)
    # 等大反号离中点一样远
    d_neg = np.linalg.norm(np.subtract(c[1], MID))
    d_pos = np.linalg.norm(np.subtract(c[3], MID))
    assert d_neg / np.linalg.norm(np.subtract(NEG, MID)) == pytest.approx(0.5)
    assert d_pos / np.linalg.norm(np.subtract(POS, MID)) == pytest.approx(0.5)
    assert diverging([0.0, 0.0]) == [MID, MID]
    assert [v for v, _ in legend_stops(0.1, 3)] == pytest.approx([-0.1, 0.0, 0.1])
    with pytest.raises(ValueError):
        legend_stops(1.0, 1)


@pytest.mark.freecad
def test_show_colors_vertices_by_normal_displacement():
    import FreeCAD

    from freecad_addon.fc.fixture_deform_view import show

    s = {"positions": np.array([[0, 0, 0], [10, 0, 0], [0, 10, 0], [10, 10, 0]], float),
         "triangles": np.array([[0, 1, 2], [1, 3, 2]]),
         "u": np.array([[0, 0, -0.01], [0, 0, 0.0], [0, 0, 0.0], [0, 0, 0.01]]), "face_of_triangle": np.array([1, 1])}
    doc = FreeCAD.newDocument("f9_view_test")
    try:
        o = show(doc, s, (0, 0, 1), scale=100, vmax=0.01, notes={"Verdict": "unknown"})
        assert o.Mesh.CountPoints == 4 and o.Mesh.CountFacets == 2
        z = {round(p.x): round(p.z, 6) for p in o.Mesh.Points if round(p.y) == round(p.x)}
        assert z == {0: -1.0, 10: 1.0}                                   # 放大 100 倍
        cols = {(round(p.x), round(p.y)): tuple(o.VertexColors[i][:3]) for i, p in enumerate(o.Mesh.Points)}
        assert cols[(0, 0)] == pytest.approx(NEG, abs=0.01) and cols[(10, 10)] == pytest.approx(POS, abs=0.01)
        assert cols[(10, 0)] == pytest.approx(MID, abs=0.01)
        assert o.Verdict == "unknown" and o.ColorRange == "±0.01 mm"
    finally:
        FreeCAD.closeDocument(doc.Name)
