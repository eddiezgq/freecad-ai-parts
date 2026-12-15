"""有限元 F4 PR ④（细则-F4）：界面与报告里的接触、连接——不需要 FreeCAD、不调求解器的部分。"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from freecad_addon.fc import fem_results as R

FIELDS = {"points_mm": [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], "triangles": [[0, 1, 2], [1, 3, 2]],
          "status": [0, 1, 2, 1], "pressure_mpa": [0, 3.5, 4, 5], "penetration_mm": [0, 1e-4, 2e-4, 0],
          "slip_mm": [0, 0, 0.2, 0], "frictional": True}


def test_contact_vtu_is_valid_unstructured_grid():
    root = ET.fromstring(R.contact_vtu(FIELDS))
    piece = root.find("UnstructuredGrid/Piece")
    assert piece.get("NumberOfPoints") == "4" and piece.get("NumberOfCells") == "2"
    cells = {a.get("Name"): a.text.split() for a in piece.find("Cells")}
    assert cells["connectivity"] == ["0", "1", "2", "1", "3", "2"] and cells["offsets"] == ["3", "6"]
    assert cells["types"] == ["5", "5"]                       # VTK_TRIANGLE
    pd = {a.get("Name"): [float(x) for x in a.text.split()] for a in piece.find("PointData")}
    assert pd[R.T(R.FIELDS[0][1])] == [0, 1, 2, 1] and pd[R.T(R.FIELDS[1][1])] == [0, 3.5, 4, 5]
    assert len(pd) == 4


def test_contact_and_link_lines():
    st = {"contact": {"pairs": [{"id": "c1", "open_fraction": 0.1, "stick_fraction": 0.6, "slide_fraction": 0.3,
                                 "max_pressure_mpa": 12.5, "normal_force_n": 1000.0, "max_penetration_mm": 0.001,
                                 "max_slip_mm": 0.02, "max_gap_mm": 0.0,
                                 "action_reaction": {"mismatch": 0.002}},
                                {"id": "c2", "open_fraction": 0.5, "closed_fraction": 0.5, "max_pressure_mpa": 1.0,
                                 "normal_force_n": 10.0, "max_penetration_mm": 0.0, "max_slip_mm": 0.0, "max_gap_mm": 0.05}],
                      "stabilized": {"bodies": ["blk"], "share": 0.003}},
          "links": [{"id": "b1", "type": "bearing", "grounded": True, "force_n": [0, 250, 0], "moment_nmm": [0, 0, 0],
                     "relative_translation_mm": [0, 0, 0.01], "relative_rotation_rad": [0, 0.001, 0]}]}
    c = R.contact_lines(st)
    assert len(c) == 3 and "粘着 60.0 %" in c[0] and "作用—反作用差 0.2 %" in c[0] and "合 50.0 %" in c[1]
    assert "稳定弹簧" in c[2] and "0.3 %" in c[2]
    lk = R.link_lines(st)
    assert len(lk) == 1 and lk[0].startswith("轴承 b1（接地）") and "(0, 250, 0) N" in lk[0]
