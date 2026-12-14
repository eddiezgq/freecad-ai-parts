"""F3 标定工具的纯函数部分（不调 CalculiX、不划网格）"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import fea_scale_calib as C


def test_pick_faces_ends_of_longest_axis():
    faces = [{"id": 1, "bbox": [0, 0, 0, 0, 10, 5]},          # x = 0 端
             {"id": 2, "bbox": [0, 0, 0, 100, 10, 0]},        # 底面，跨全长
             {"id": 3, "bbox": [100, 0, 0, 100, 10, 5]},      # x = 100 端
             {"id": 4, "bbox": [0.2, 2, 1, 0.3, 4, 2]}]       # 端面上的小面
    lo, hi, a, b = C.pick_faces(faces, [0, 0, 0, 100, 10, 5])
    assert (lo, hi, a, b) == ([1, 4], [3], 0, 2)


def test_count_and_solver_line():
    inp = ("*NODE, NSET=NALL\n1, 0, 0, 0\n2, 1, 0, 0\n3, 0, 1, 0\n*ELEMENT, TYPE=C3D10, ELSET=E1\n1, 1, 2, 3\n"
           "*ELEMENT, TYPE=C3D10, ELSET=E2\n2, 1, 2, 3\n*STEP\n*STATIC, SOLVER=SPOOLES\n*END STEP\n")
    assert C._count(inp, "NODE") == 3
    assert C._count(inp, "ELEMENT") == 2
    out = C.with_solver(inp, "ITERATIVE CHOLESKY")
    assert "*STATIC, SOLVER=ITERATIVE CHOLESKY" in out and "SPOOLES" not in out


def test_skip_after_timeout():
    assert C.skip_reason("SPOOLES", 1000, {"timed_out": True}, 100)
    assert C.skip_reason("SPOOLES", 1000, {"seconds": 40.0}, 100)
    assert C.skip_reason("SPOOLES", 1000, {"seconds": 1.0}, 100) == ""
