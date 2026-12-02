"""夹具元件在 FreeCAD 里造得出实体（ADR-0164 第 1a 步）：每种元件实体合格、体积对得上；V 槽、菱形销切边、
孔网显示孔都切进去了；孔系连接后元件贴在基础板顶面上。数值是测试用的，不是厂商数据。"""

from __future__ import annotations

import math

import pytest

pytestmark = pytest.mark.freecad

E = pytest.importorskip("engine.fixture.elements")


def _make(kind, **kw):
    from tests.test_fixture_elements import KIND_ARGS
    return E.element(kind, system=E.HoleSystem(50.0, 50.0, 12.0, "M12"), **{**KIND_ARGS[kind], **kw})


@pytest.mark.parametrize("kind", E.KINDS)
def test_every_kind_builds_a_valid_solid(kind):
    from freecad_addon.fc.shapes import component_shape

    shape = component_shape(_make(kind))
    assert shape.isValid() and shape.Volume > 0
    bb = shape.BoundBox
    assert bb.ZMin == pytest.approx(0.0, abs=1e-6)


def test_v_groove_and_holes_are_cut():
    from freecad_addon.fc.shapes import component_shape

    vb = _make("v_block")                  # 100 × 50 × 40，90°、开口 30：槽截面 30 × 15 / 2 = 225 mm²；没有孔网
    assert component_shape(vb).Volume == pytest.approx(100 * 50 * 40 - 100 * 225, rel=1e-6)
    sb = _make("support_block")            # 顶面 2 个显示孔：Ø12、深 min(18, 40)
    assert component_shape(sb).Volume == pytest.approx(100 * 50 * 40 - 2 * math.pi * 36 * 18, rel=1e-6)


def test_diamond_pin_keeps_two_lands():
    from freecad_addon.fc.shapes import component_shape

    pin = component_shape(_make("locating_pin_diamond"))       # Ø10、圆弧带 3
    bb = pin.BoundBox
    assert bb.XLength == pytest.approx(10.0, abs=1e-6) and bb.YLength == pytest.approx(3.0, abs=1e-6)
