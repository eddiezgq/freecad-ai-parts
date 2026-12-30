"""M49 P1 包 F：FreeCAD 1.1 接口（书 5 章⑤、10 章①）——1.1 格式的刀具文件（圆鼻刀 CornerRadius、V 形刀 CuttingEdgeAngle）导入不丢参数；
型腔清料方式属性 1.1 叫 ClearingPattern、1.0 叫 OffsetPattern，两种都认。FreeCAD 1.1 上的端到端题在 CI 的 FreeCAD 1.1 作业里跑。"""

from __future__ import annotations

from pathlib import Path

import pytest

from analysis.cam import tools as TL
from freecad_addon.fc import cam_fc

BIT = Path(__file__).resolve().parent / "fixtures" / "cam-tool" / "freecad" / "Bit"


def test_freecad_11_bullnose_keeps_corner_radius():
    """书 5 章⑤验证题：FreeCAD 1.1 的 6mm_Bullnose（CornerRadius 1.5）导入得 corner_radius_mm = 1.5；1.0 格式（FlatRadius）照旧"""
    lib, skipped = TL.from_freecad(BIT / "bull6_v11.fctb")
    t = lib["tools"][0]
    assert not skipped and t["kind"] == "bull_endmill" and t["corner_radius_mm"] == pytest.approx(1.5)
    lib0, _ = TL.from_freecad(BIT / "bull10.fctb")
    assert lib0["tools"][0]["corner_radius_mm"] == pytest.approx(1.0)


def test_freecad_vbit_keeps_angle_and_tip():
    lib, skipped = TL.from_freecad(BIT / "vbit60_v11.fctb")
    t = lib["tools"][0]
    assert not skipped and t["kind"] == "chamfer_mill"
    assert (t["tip_angle_deg"], t["tip_diameter_mm"]) == (pytest.approx(60.0), pytest.approx(0.2))


class _Op:
    pass


@pytest.mark.parametrize("name", ["ClearingPattern", "OffsetPattern"])
def test_zigzag_offset_sets_whichever_property_exists(name):
    op = _Op()
    setattr(op, name, "Offset")
    op.getEnumerationsOfProperty = lambda _n: ["ZigZag", "Offset", "ZigZagOffset"]
    cam_fc._zigzag_offset(op)
    assert getattr(op, name) == "ZigZagOffset"
    with pytest.raises(cam_fc.CamFcError):
        cam_fc._zigzag_offset(_Op())


def test_zigzag_offset_is_two_properties_in_26_3():
    op = _Op()
    op.ClearingPattern = "Offset"
    op.getEnumerationsOfProperty = lambda _n: ["ZigZag", "Offset"]            # 26.3：没有合在一起的那一项了
    cam_fc._zigzag_offset(op)
    assert (op.ClearingPattern, op.FinishingPasses, op.FinishingOffset) == ("ZigZag", 1, 0.0)
