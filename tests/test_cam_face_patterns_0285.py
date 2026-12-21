"""ADR-0285：面铣走刀方式（之字形 / 单向、角度）+ 最后一刀精铣（对标清单 A1）"""
import math
from itertools import pairwise

import numpy as np
import pytest

from freecad_addon.fc import cam_fc

BOX = (0.0, 0.0, 120.0, 100.0)
SPEC = {"type": "face", "tool": {"kind": "endmill", "diameter_mm": 50.0}, "number": 1, "rpm": 2000, "feed_mm_min": 1200,
        "plunge_mm_min": 400, "step_down_mm": 1.0, "step_over_pct": 70, "finish_step_mm": 0.3, "finish_feed_mm_min": 800}


def _sim(mv, top=2.0, d=50.0, box=BOX):
    from analysis.cam import sim as SM

    segs, p = [], None
    for m in mv:
        q = [m["x"], m["y"], m["z"]]
        if p is not None and m["t"] != "rapid":
            segs.append({"t": "feed", "tool": 1, "a": p, "b": q, "line": 1, "f": 1000.0})
        p = q
    s = SM.simulate_mill({"moves": segs}, {"box": list(box), "top": top}, {1: {"kind": "endmill", "d": d}}, h=0.5)
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    inb = (X > box[0] + 0.3) & (X < box[2] - 0.3) & (Y > box[1] + 0.3) & (Y < box[3] - 0.3)
    return s["H"][inb]


def _cuts(mv):
    """切削段：同一 z 上的进给直线（不含下刀）→ [(角度°, 长度, a, b)]"""
    out = []
    for a, b in pairwise(mv):
        if b["t"] == "feed" and abs(a["z"] - b["z"]) < 1e-9:
            L = math.hypot(b["x"] - a["x"], b["y"] - a["y"])
            if L > 1e-6:
                out.append((math.degrees(math.atan2(b["y"] - a["y"], b["x"] - a["x"])) % 360, L, a, b))
    return out


def _outside(p, box=BOX, r=25.0):
    """刀在点 p 时整个刀在毛坯外"""
    return p["x"] <= box[0] - r + 1e-6 or p["x"] >= box[2] + r - 1e-6 or p["y"] <= box[1] - r + 1e-6 or p["y"] >= box[3] + r - 1e-6


@pytest.mark.parametrize("pattern", ["zigzag", "oneway"])
def test_face_layers_finish_and_coverage(pattern):
    """120 × 100 毛坯、顶面高 2、φ50、行距 70 %、吃刀 1、精铣 0.3：层深 0.85、0.85、0.3，精铣层用精铣进给，全部铣到 0"""
    from tests.verification import record

    mv = cam_fc.face_moves({**SPEC, "pattern": pattern}, BOX, 2.0)
    zs = sorted({round(m["z"], 6) for m in mv if m["t"] == "feed"}, reverse=True)
    assert zs == [1.15, 0.3, 0.0]
    assert {m["f"] for m in mv if m["t"] == "feed" and abs(m["z"]) < 1e-9 and m["f"] != 400} == {800.0}
    assert {m["f"] for m in mv if m["t"] == "feed" and m["z"] > 0.1 and m["f"] != 400} == {1200.0}
    H = _sim(mv)
    dev = float(np.abs(H).max())
    assert dev < 0.01
    cuts = _cuts(mv)
    if pattern == "oneway":
        assert {round(c[0]) for c in cuts if c[1] > 100} == {0}
        for a, b in pairwise(mv):        # 行间：抬刀快移，不在料里横走
            if a["t"] == "feed" and b["t"] == "feed" and abs(a["z"] - b["z"]) < 1e-9 and abs(b["y"] - a["y"]) > 1e-6:
                raise AssertionError("单向走刀行间不该有进给横移")
        record(("面铣单向 + 精铣：毛坯顶面与 0 的最大偏差", "Face one-way + finish pass: max deviation of the stock top from 0"),
               dev, 0.0, tol=0.01, rel=False, unit="mm", formula="≤ 0.01")
    else:
        assert {round(c[0]) for c in cuts if c[1] > 100} == {0, 180}
        for ang, L, a, b in cuts:           # 行间连接都在毛坯外
            if L < 100:
                assert _outside(a) and _outside(b)


def test_face_angle_and_stepover():
    """走刀角度 30°：切削行方向只有 30° / 210°（之字形）或 30°（单向），仍全部铣到 0；相邻行中心距 ≤ 行距"""
    for pattern, dirs in (("zigzag", {30, 210}), ("oneway", {30})):
        spec = {**SPEC, "pattern": pattern, "angle_deg": 30.0, "finish_step_mm": 0.0}
        mv = cam_fc.face_moves(spec, BOX, 2.0)
        long_cuts = [c for c in _cuts(mv) if c[1] > 60]
        assert {round(c[0]) for c in long_cuts} == dirs
        assert float(np.abs(_sim(mv)).max()) < 0.01
    v = (-math.sin(math.radians(30)), math.cos(math.radians(30)))
    first = [c for c in long_cuts if abs(c[2]["z"] - long_cuts[0][2]["z"]) < 1e-9]
    cs = sorted(c[2]["x"] * v[0] + c[2]["y"] * v[1] for c in first)
    assert max(b - a for a, b in pairwise(cs)) <= 0.7 * 50 + 1e-9


def test_face_own_switch_and_edge_cases():
    assert not cam_fc.face_own({"type": "face"}) and not cam_fc.face_own({"type": "face", "pattern": "keep"})
    assert cam_fc.face_own({"type": "face", "pattern": "oneway"}) and cam_fc.face_own({"type": "face", "finish_step_mm": 0.2})
    assert not cam_fc.face_own({"type": "pocket", "pattern": "oneway"})
    assert cam_fc.face_moves({**SPEC, "pattern": "zigzag"}, BOX, 0.0) == []
    one = cam_fc.face_moves({**SPEC, "pattern": "zigzag", "finish_step_mm": 5.0}, BOX, 2.0)     # 精铣量比余量大：只走一层精铣
    assert {round(m["z"], 6) for m in one if m["t"] == "feed"} == {0.0}
    with pytest.raises(cam_fc.CamFcError):
        cam_fc.face_moves({**SPEC, "pattern": "zigzag", "step_over_pct": 0}, BOX, 2.0)


@pytest.mark.freecad
def test_program_face_patterns():
    """program：缺省“沿用原来”与不填一样（FreeCAD）；单向 + 毛坯四周余量 12 铣满放大毛坯顶面；倾斜面选单向报错"""
    import FreeCAD  # noqa: F401  先载 FreeCAD 再载 Part
    import Part

    from analysis.cam import tools as TL

    shape = Part.makeBox(100, 80, 20)
    spec = {"type": "face", "tool": TL.get(TL.load(), "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500,
            "plunge_mm_min": 500, "step_down_mm": 1.0, "step_over_pct": 70}
    plain, _ = cam_fc.program(shape, [spec], stock_top=1.0)
    keep, _ = cam_fc.program(shape, [{**spec, "pattern": "keep"}], stock_top=1.0)
    assert keep["ops"][0]["moves"] == plain["ops"][0]["moves"]
    p, st = cam_fc.program(shape, [{**spec, "pattern": "oneway"}], stock_top=1.0, stock_side=12.0)
    mv = p["ops"][0]["moves"]
    assert float(np.abs(_sim(mv, top=1.0, d=10.0, box=tuple(st["box"]))).max()) < 0.01
    assert p["ops"][0]["title"] == "面铣"
    p2, st2 = cam_fc.program(shape, [{**spec, "pattern": "spiral"}], stock_top=1.0, stock_side=12.0)   # 回字形（ADR-0287）
    assert float(np.abs(_sim(p2["ops"][0]["moves"], top=1.0, d=10.0, box=tuple(st2["box"]))).max()) < 0.01
    with pytest.raises(cam_fc.CamFcError, match="倾斜面"):
        cam_fc.program(shape, [{**spec, "pattern": "oneway"}], stock_top=1.0, stock_box={"box": [0, 0, 1, 1]})


def test_face_spiral_climb_coverage():
    """回字形（ADR-0287）：120 × 100、φ50 行距 70 %：全部铣到 0（±0.01）；每圈顺时针（顺铣）、相邻圈间距 = 行距；
    从毛坯外下刀；行距 40 % 照样铣满；窄长毛坯（200 × 18，缩不出一圈）只走中线一刀也铣满"""
    from tests.verification import record

    spec = {**SPEC, "pattern": "spiral"}
    mv = cam_fc.face_moves(spec, BOX, 2.0)
    dev = float(np.abs(_sim(mv)).max())
    assert dev < 0.01
    record(("面铣回字形 + 精铣：毛坯顶面与 0 的最大偏差", "Face spiral (offset) + finish pass: max deviation of the stock top from 0"),
           dev, 0.0, tol=0.01, rel=False, unit="mm", formula="≤ 0.01")
    plunges = [b for a, b in pairwise(mv) if b["t"] == "feed" and b["z"] < a["z"] - 1e-9]
    assert plunges and all(_outside(p) for p in plunges)
    loops = cam_fc._face_spiral(*BOX, 50.0, 35.0)
    for lp in loops[:-1]:
        area2 = sum(a[0] * b[1] - b[0] * a[1] for a, b in pairwise(lp))
        assert area2 < 0                                # 顺时针
    ins = [lp[0][0] - BOX[0] for lp in loops[:-1]]
    assert ins[0] == pytest.approx(35.0 - 25.0) and all(b - a == pytest.approx(35.0) for a, b in pairwise(ins))
    assert float(np.abs(_sim(cam_fc.face_moves({**spec, "step_over_pct": 40}, BOX, 2.0))).max()) < 0.01
    thin = (0.0, 0.0, 200.0, 18.0)
    mt = cam_fc.face_moves({**spec, "finish_step_mm": 0.0}, thin, 1.0)
    assert len(cam_fc._face_spiral(*thin, 50.0, 35.0)) == 1
    assert float(np.abs(_sim(mt, top=1.0, box=thin)).max()) < 0.01
