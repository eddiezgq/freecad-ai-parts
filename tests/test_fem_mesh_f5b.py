"""细则-F5b PR ①：网格信息与坏单元在 FreeCAD 里标出来（决定 3、4）。不联网、不调用 LLM。"""
from __future__ import annotations

import pytest

from freecad_addon.fc import fem_results as FR

ST = {"id": "s1", "type": "static", "mesh_size_mm": 6.0,
      "mesh_quality": {"elements": 1234, "straight_sided": False, "straightened": 2,
                       "straightened_at": [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
                       "thin_wall": {"min_mm": 2.0, "at_mm": [30.0, 0.0, 10.0], "points": 40},
                       "coarse_face": {"face": 7, "kind": "小圆角", "feature_size_mm": 0.5, "min_size_mm": 1.5,
                                       "bbox_mm": [0, 0, 0, 1, 1, 1], "to_vm_max_mm": 12.0},
                       "bad_elements": [{"at_mm": [10.0, 0.0, 0.0], "gamma": 0.02, "min_sj": -0.1, "to_vm_max_mm": 3.5},
                                        {"at_mm": [20.0, 0.0, 0.0], "gamma": 0.08, "min_sj": 0.3, "to_vm_max_mm": 40.0}]}}


def test_mesh_lines_say_what_the_mesh_did():
    t = "\n".join(FR.mesh_lines(ST))
    assert "1234" in t and "按壁厚放细" in t and "最薄处 2 mm" in t and "3 倍" in t
    assert "面 7" in t and "判未知" in t and "局部改直 2 个" in t and "坏单元 2 个" in t


def test_bad_list_kinds_and_distance():
    b = FR.bad_list(ST)
    assert [x["kind"] for x in b] == ["inverted", "distorted", "straightened", "straightened"]
    assert "离最大应力点 3.5 mm" in FR.bad_line(b[0]) and "gamma" in FR.bad_line(b[1]) and "gamma" not in FR.bad_line(b[2])


def test_clean_mesh_says_no_bad_elements():
    st = {"id": "s1", "type": "static", "mesh_quality": {"elements": 10, "bad_elements": []}}
    assert FR.bad_list(st) == [] and "坏单元 0 个" in "\n".join(FR.mesh_lines(st))


@pytest.mark.freecad
def test_markers_in_model_tree_and_cleared_on_rerun():
    import FreeCAD
    import ObjectsFem

    doc = FreeCAD.newDocument("f5b_markers")
    try:
        an = ObjectsFem.makeAnalysis(doc, "Analysis")
        g = FR.markers(an, ST)
        grp = doc.getObject(g)
        pts = [o for o in grp.Group if o.TypeId == "Part::Vertex"]
        assert len(pts) == 4 and grp in an.Group
        assert (pts[0].X, pts[0].Y, pts[0].Z) == (10.0, 0.0, 0.0) and "翻转" in pts[0].Label
        assert FR.markers(an, {"id": "s2", "type": "static", "mesh_quality": {"bad_elements": []}}) is None
        FR.clear_markers(doc)
        assert not [o for o in doc.Objects if o.Name.startswith(FR.MARK)]
    finally:
        FreeCAD.closeDocument(doc.Name)
