"""ADR-0388：大斜面不当倒角。修之前：30° 斜面（斜长 40）被当成顶边倒角，起草报“刀具库里没有锥角 120° 的倒角刀”（红）；
修之后：说明里写“是斜面……不当倒角”，不出倒角工序（绿）。小倒角照旧（tests/test_fc_cam_holes.py 的 1×45°）。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.freecad


def test_big_incline_not_chamfer():
    from freecad_addon.fc import cam_doc
    from tests.test_cam_plane_setups_0387 import _part

    sh = _part()
    cf = cam_doc.chamfer_faces(sh)
    big = [c for c in cf if c["slant"] > cam_doc.CHAMFER_MAX_SLANT]
    assert len(big) == 1 and big[0]["slant"] == pytest.approx(40.0, abs=1e-3)
    from analysis.cam import tools as TL

    plan = cam_doc.mill_plan(sh, TL.load(), "P", max_rpm=12000, pocket=True, profile=False, chamfer=True, drill=False,
                             holes=False, other_holes_note=False, spot=False, ream=False)
    assert not any(o["type"] == "chamfer" for o in plan["ops"])
    assert not any("锥角 120" in n for n in plan["notes"])
    assert any(f"{big[0]['face']} 是斜面（斜长 40 mm）" in n for n in plan["notes"])


def test_small_chamfer_kept():
    """1×45° 顶边倒角（斜长 1.414）照旧当倒角"""
    from freecad_addon.fc import cam_doc
    from tests.test_fc_cam_holes import chamfer_block

    cf = cam_doc.chamfer_faces(chamfer_block())
    assert cf and all(c["slant"] == pytest.approx(2 ** 0.5, abs=1e-3) for c in cf)
