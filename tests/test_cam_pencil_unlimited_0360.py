"""ADR-0360：清根不限偏置（偏到加厚刀留下的残料区外为止）、坡度范围（按清根线本身的倾角）——对标清单 B7"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.cam import finish3d as F
from tests.test_cam_finish3d import fillet_wall, heightfield
from tests.verification import record

SMALL = {"kind": "ballend", "d": 3.0}


def _xmed(P):
    return float(np.median(P[:, 0]))


def test_unlimited_covers_fillet_band():
    """R5 内圆角（圆角从 x = 5 起、竖壁 x = 10）、R1.5 球头、加厚 4.5（假想 R6）：不限偏置往圆角一侧一条条偏，
    偏到真刀贴壁（刀心 x = 10 − 1.5）前一个行距内为止，相邻两条不超过 2 个行距；底面一侧没有残料不偏；刀路都不上壁顶；不过切"""
    M = F.Mesh(fillet_wall(5.0))
    c = F.Cutter.from_spec(SMALL)
    so = 0.5
    one = F.pencil(M, c, (-10, -10), (20, 30), tol=0.01, overthickness=4.5, stepover=so)
    L = F.pencil(M, c, (-10, -10), (20, 30), tol=0.01, overthickness=4.5, stepover=so, unlimited=True)
    assert len(one) == 1 and len(L) > 5
    xs = sorted(_xmed(P) for P in L)
    x0 = _xmed(one[0])
    assert abs(xs[0] - x0) < 1e-6 and min(xs) >= x0 - 1e-6             # 底面一侧不偏
    reach = (10 - 1.5) - xs[-1]
    assert 0 <= reach <= so + 0.02
    assert max(np.diff(xs)) <= 2 * so + 1e-6
    assert max(float(P[:, 2].max()) for P in L) < 5.0                   # 不上壁顶（z = 10）
    assert F.check(M, c, L, 0.01) == []
    record(("清根不限偏置：最后一条离真刀贴壁位置", "pencil unlimited offsets: last pass to wall-contact position"),
           reach, 0.0, tol=so + 0.02, rel=False, unit="mm", formula="≤ 行距")
    with pytest.raises(ValueError, match="不限偏置要写加厚"):
        F.pencil(M, c, (-10, -10), (20, 30), unlimited=True)


def test_slope_range_by_line_inclination():
    """V 形槽：y < 20 槽底水平，y > 20 以 26.6° 往上走。坡度 10–90 只留斜的那段，0–10 只留水平那段，两段合起来是全线；范围写错报错"""
    M = F.Mesh(heightfield(lambda X, Y: np.abs(X - 20) + 0.5 * np.maximum(Y - 20, 0), (0, 0), (40, 40), 80))
    c = F.Cutter.from_spec(SMALL)
    full = F.pencil(M, c, (5, 2), (35, 38), floor=0.0)
    steep = F.pencil(M, c, (5, 2), (35, 38), floor=0.0, slope_from=10.0)
    flat = F.pencil(M, c, (5, 2), (35, 38), floor=0.0, slope_to=10.0)
    assert len(full) == len(steep) == len(flat) == 1

    def ang(P):
        d = np.diff(P, axis=0)
        return np.degrees(np.arctan2(np.abs(d[:, 2]), np.hypot(d[:, 0], d[:, 1])))
    assert ang(steep[0]).min() >= 10 - 1e-9 and ang(flat[0]).max() <= 10 + 1e-9
    assert float(steep[0][:, 1].min()) > 19 and float(flat[0][:, 1].max()) < 21
    span = (float(flat[0][:, 1].max()) - float(full[0][:, 1].min())) + (float(full[0][:, 1].max()) - float(steep[0][:, 1].min()))
    whole = float(full[0][:, 1].max() - full[0][:, 1].min())
    assert abs(span - whole) < 0.5
    worst = max(float(ang(steep[0]).min() < 10), float(ang(flat[0]).max() > 10))
    record(("清根坡度范围：分段倾角越界的段数", "pencil slope range: segments outside the range"), worst, 0.0, tol=0, rel=False, unit="")
    with pytest.raises(ValueError, match="坡度范围"):
        F.pencil(M, c, (5, 2), (35, 38), slope_from=40.0, slope_to=30.0)


def test_pencil_spec_new_fields():
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    op = SimpleNamespace(Label="清根", PencilOverthick=4.5, PencilUnlimited=True, PencilSlopeFrom=10.0, PencilSlopeTo=80.0)
    sp = CO.pencil_spec(op)
    assert sp["pencil_unlimited"] is True and (sp["pencil_slope_from_deg"], sp["pencil_slope_to_deg"]) == (10.0, 80.0)
    with pytest.raises(CO.CamObjError, match="不限偏置要写加厚"):
        CO.pencil_spec(SimpleNamespace(Label="清根", PencilUnlimited=True))
    with pytest.raises(CO.CamObjError, match="坡度范围"):
        CO.pencil_spec(SimpleNamespace(Label="清根", PencilSlopeFrom=50.0, PencilSlopeTo=40.0))
    assert "PencilUnlimited" in CO.PENCIL_PROPS and "PencilSlopeTo" in CO.PENCIL_PROPS


@pytest.mark.freecad
def test_fc_pencil_unlimited_end_to_end():
    """型腔底四周 R5 圆角，球头 Ø3 清根、加厚 4.5、不限偏置、坡度 0–10：计算没有错误级检查，注释写了“不限偏置”“坡度 0°–10°”；复制工序带上"""
    import json

    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO

    blk = Part.makeBox(60, 40, 20)
    pocket = Part.makeBox(40, 20, 16, App.Vector(10, 10, 5))
    shape = blk.cut(pocket)
    fe = [e for e in shape.Edges if abs(e.BoundBox.ZMin - 5) < 1e-6 and abs(e.BoundBox.ZMax - 5) < 1e-6
          and e.BoundBox.XMin > 9 and e.BoundBox.XMax < 51 and e.BoundBox.YMin > 9 and e.BoundBox.YMax < 31]
    shape = shape.makeFillet(5.0, fe)
    doc = App.newDocument("pc0360")
    try:
        part = doc.addObject("Part::Feature", "Part")
        part.Shape = shape
        doc.recompute()
        job = CO.new_job(doc, part, "mill", machine="EX-VMC", post="fanuc")
        op = CO.add_op(CO.setups(job)[0], "pencil")
        op.StepOver = 0.5
        op.PencilOverthick, op.PencilUnlimited, op.PencilSlopeTo = 4.5, True, 10.0
        CO.regenerate(op)
        mv = json.loads(op.Moves)
        txt = " ".join(m.get("text", "") for m in mv if m.get("t") == "comment")
        assert "不限偏置" in txt and "坡度 0°–10°" in txt, txt
        assert any(m["t"] == "feed" for m in mv)
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        assert not [c for c in cks if c["level"] == "error"], [c["text"] for c in cks if c["level"] == "error"]
        c2 = CO.copy_op(op)
        assert c2.PencilUnlimited is True and c2.PencilSlopeTo == 10.0
    finally:
        App.closeDocument(doc.Name)
