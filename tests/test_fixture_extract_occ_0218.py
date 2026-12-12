"""ADR-0218 S9：零件几何读取的 OpenCascade 版（不用 FreeCAD）。合成零件写成 STEP 再读，按解析值核对。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

pytest.importorskip("OCP")

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder  # noqa: E402
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt  # noqa: E402
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "fixture_m1"))
import extract_part_occ as X  # noqa: E402

from engine.fixture.realpart import Geometry  # noqa: E402


@pytest.fixture(scope="module")
def block(tmp_path_factory):
    """100 × 60 × 20 的方块，正中一个 Ø20 通孔，旁边一个 Ø10 外圆凸台（高 10）"""
    box = BRepPrimAPI_MakeBox(100.0, 60.0, 20.0).Shape()
    hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(50, 30, -1), gp_Dir(0, 0, 1)), 10.0, 22.0).Shape()
    shape = BRepAlgoAPI_Cut(box, hole).Shape()
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    boss = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(15, 15, 20), gp_Dir(0, 0, 1)), 5.0, 10.0).Shape()
    shape = BRepAlgoAPI_Fuse(shape, boss).Shape()
    p = tmp_path_factory.mktemp("occ") / "block.step"
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(p))
    return X.extract(str(p), "合成零件")


def test_bbox_volume(block):
    lo, hi = block["bbox_mm"]
    assert lo == pytest.approx([0, 0, 0], abs=1e-6) and hi == pytest.approx([100, 60, 30], abs=1e-6)
    v = 100 * 60 * 20 - math.pi * 10**2 * 20 + math.pi * 5**2 * 10
    assert block["volume_mm3"] == pytest.approx(v, rel=1e-6)


def test_planes_outward_and_holes(block):
    planes = [f for f in block["faces"] if f["surface"] == "plane"]
    bottom = next(f for f in planes if f["normal"] == pytest.approx([0, 0, -1]))
    assert bottom["area_mm2"] == pytest.approx(6000 - math.pi * 100, rel=1e-6)
    assert len(bottom["holes"]) == 1 and len(bottom["outline"]) >= 4
    r = [math.dist(q[:2], (50, 30)) for q in bottom["holes"][0]]
    assert min(r) == pytest.approx(10, abs=0.06) and max(r) == pytest.approx(10, abs=1e-6)   # 折线弦高 0.05
    side = next(f for f in planes if f["normal"] == pytest.approx([1, 0, 0]))
    assert side["center"] == pytest.approx([100, 30, 10])
    top = next(f for f in planes if f["normal"] == pytest.approx([0, 0, 1]) and f["center"][2] == pytest.approx(20))
    assert len(top["holes"]) == 2                      # 通孔和凸台的根部


def test_cylinders_inner_outer(block):
    cyl = {round(f["radius_mm"]): f for f in block["faces"] if f["surface"] == "cylinder"}
    assert cyl[10]["inner"] is True and cyl[5]["inner"] is False
    assert [abs(x) for x in cyl[10]["axis_dir"]] == pytest.approx([0, 0, 1])
    assert cyl[10]["axis_point"][:2] == pytest.approx([50, 30])


def test_cover_contains_part_and_loads(block):
    g = Geometry.from_dict(block, "合成零件")
    assert len(g.faces) == len(block["faces"])
    boxes = block["cover"]["boxes"]
    for p in [(0.2, 0.2, 0.2), (99.8, 59.8, 19.8), (15, 15, 29.8), (50, 59.8, 10), (50, 39.8, 10)]:   # 贴着表面（0.2 mm 内）的点都被盖住：只包表面一层
        assert any(all(b[0][k] <= p[k] <= b[1][k] for k in range(3)) for b in boxes)
    assert not any(all(b[0][k] <= p[k] <= b[1][k] for k in range(3)) for b in boxes for p in [(50, 30, 10), (15, 15, 40)])  # 孔心、凸台上方是空的
