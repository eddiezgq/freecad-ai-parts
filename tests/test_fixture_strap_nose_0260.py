"""ADR-0260 S10：自研压板鼻端收窄——窄条尺寸（手算对照）、包络、偏置范围不缩小、盖住零件少的拼法优先。"""
import json
import math
from dataclasses import replace
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import family as F
from tools.fixture_m1 import run_job as J
from tools.fixture_m1 import small_bricks as SB

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def lib():
    rp, rc = J.real_library()
    return next(p for p in rp if p["model"] == "01126-21240060"), rc


def _v(c, k):
    return c["params"][k]["value"]


def test_nose_size_by_hand(lib):
    base, rc = lib
    small = SB.adapters(base)[1]
    m = F.clamp_strap(12.0, 40.0, small, rc)
    c = m.comp
    # M8、a 40、凸台长 5（R9，ADR-0260 S14：鼻端端面在压紧点前 2.5）：槽孔前端留 d → 40 + 2.5 − (8 + 5 + 8) = 21.5，向下取 21；根部 σ：FM,max 按 T 19 N·m、μ 0.08、头下半径 5
    assert (_v(c, "nose_width_mm"), _v(c, "nose_length_mm")) == (12.0, 21.0)
    assert (_v(c, "nose_land_length_mm"), _v(c, "nose_land_width_mm")) == (5.0, 8.0)
    d2 = 8 - 0.649519 * 1.25
    fm = 19000 / (0.16 * 1.25 + 0.58 * d2 * 0.08 + 5 * 0.08)
    fn = fm * 33.5 / 73.5
    sigma = 6 * fn * 21 / (12 * 20 ** 2)
    assert sigma < 345 and f"{sigma:.1f} MPa" in c["note"]
    assert f"= {fm * 33.5 / (37.5 + 33.5) / (5 * 8):.0f} MPa（压在平面上、整个凸台贴平时" in c["note"]
    assert (_v(c, "length_mm"), _v(c, "width_mm"), _v(c, "height_mm"), _v(c, "clamp_reach_mm")) == (80.0, 30.0, 20.0, 40.0)            # 长 40 + 2.5 + 25 + 8.5 = 76 → 80
    assert _v(c, "clamping_force_n") == pytest.approx(2909.5 * (40 + 16.5) / (42.5 + 16.5), abs=0.5)     # 下限按合力在凸台前沿：臂 42.5


def test_nose_is_shortened_not_thickened(lib):
    kw = {"d": 8, "torque_nm": 19.0, "b_mm": 25.0, "pad_mm": 17.0, "slot_mm": 10.0, "slot_len_mm": 8.0, "width_mm": 30.0}
    (w, c), _text = F.strap_nose(a_mm=70.0, t_mm=20.0, **kw)
    assert w == 12.0 and c < 70 - 21                                       # 槽孔允许 49，强度不许
    sig = lambda x: float(F.strap_nose(a_mm=70.0, t_mm=20.0, **kw)[1].split("= ")[-2].split(" MPa")[0]) * x / c
    assert sig(c) <= 345 < sig(c + 1)
    got, why = F.strap_nose(a_mm=25.0, t_mm=20.0, **kw)
    assert got is None and "不收" in why                                   # 25 − 21 = 4 < 5


def _placed(lib, rot):
    base, rc = lib
    c = F.clamp_strap(13.0, 40.0, base, rc).comp
    return A.Placed(A.elem_info(c), (0.0, 0.0, 0.0), rot), c


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_envelope_inside_the_straight_one(lib, rot):
    top, c = _placed(lib, rot)
    e = top.elem
    h = A._rot(*e.mount, rot)
    for off in (0.0, 4.0, 13.0, -15.0):
        tip = tuple(a + b for a, b in zip(h, A._rot(e.reach, 0.0, rot), strict=True))
        q = (*(a + b for a, b in zip(tip, A._rot(0.0, off, rot), strict=True)), 13.0)
        post, body, nose = A._clamp_envelope(top, q, True, tip)
        p0, arm = A._clamp_envelope(replace(top, elem=replace(e, nose=None)), q, True, tip)
        assert post == p0
        for b in (body, nose):
            assert all(b.lo[k] >= arm.lo[k] - 1e-9 and b.hi[k] <= arm.hi[k] + 1e-9 for k in range(3))
        size = sorted(nose.hi[k] - nose.lo[k] for k in (0, 1))
        assert size == pytest.approx(sorted((_v(c, "nose_width_mm"), _v(c, "nose_length_mm"))))
        # 压紧点在窄条端面上；偏到头时离窄条侧边不小于 5（压紧区余量）
        assert all(nose.lo[k] - 1e-9 <= q[k] <= nose.hi[k] + 1e-9 for k in (0, 1))
        assert abs(off - A.nose_shift(e, off)) <= _v(c, "nose_width_mm") / 2 - 5 + 1e-9
        ax = 0 if rot in (0, 180) else 1
        assert (body.hi[ax] == pytest.approx(nose.lo[ax])) or (body.lo[ax] == pytest.approx(nose.hi[ax]))


def test_land_fits_under_the_nose():
    """R9：凸台不比鼻端宽、压紧点总在窄条中线上，横向能偏 (B − w)/2；凸台不比最短的窄条长太多"""
    for d, b in ((8, 30), (10, 35), (12, 40), (16, 50)):
        assert 0 < F.NOSE_W_MM[d] < b and 5 <= F.LAND_MM[d] <= F.LAND_W_MM[d] <= F.NOSE_W_MM[d]


def test_open_score_prefers_less_cover_then_spread():
    class C:
        def __init__(self, bits, press):
            self.bits, self.press, self.press_dir = bits, press, (0.0, 0.0, -1.0)
    a, b, c = C(0b0011, (0, 0, 0)), C(0b0110, (10, 0, 0)), C(0b1100, (50, 0, 0))
    f = lambda *cs: A._open_score(cs, lambda x: x.bits)
    assert f(a, b) > f(a, c)                                               # 并集 3 点比 4 点好
    assert f(a, C(0b0011, (30, 0, 0))) > f(a, C(0b0011, (10, 0, 0)))       # 一样多比间距


def test_top_points_follow_the_turned_part():
    from types import SimpleNamespace as N

    from engine.fixture.realpart import top_points
    up = N(normal=(0.0, 0.0, 1.0), outline=[(10, 20, 5), (50, 20, 5), (50, 40, 5), (10, 40, 5)], holes=[[(20, 25, 5), (30, 25, 5), (30, 35, 5), (20, 35, 5)]])
    side = N(normal=(1.0, 0.0, 0.0), outline=[(0, 0, 0), (0, 90, 0), (0, 90, 9)], holes=[])
    p = top_points([up, side])
    cell = (40 / 60) ** 2
    assert len(p) * cell == pytest.approx(40 * 20 - 100, rel=0.05)
    assert all(10 <= x <= 50 and 20 <= y <= 40 for x, y in p) and not any(20 < x < 30 and 25 < y < 35 for x, y in p)


def test_321_uses_the_turned_faces(monkeypatch):
    """3-2-1 的取样点要用转正以后的面（审查意见：原来拿了没转的面）"""
    import tools.fixture_m1.auto_plan as AU
    from engine.fixture import autoplan as AP
    from engine.fixture import clampcode as C
    from engine.fixture import realpart as R
    from engine.fixture import topology as T
    g = json.loads((ROOT / "examples/fixtures/parts/nist_ftc_06_geometry.json").read_text(encoding="utf-8"))
    rec = T.recognize(g)
    b = AP.build(g, rec, C.code(g, rec))
    seen = []

    class Stop(Exception):
        pass

    def search(plates, prob, *a, **k):
        seen.append(prob)
        raise Stop
    monkeypatch.setattr(R.A, "search", search)
    rp, rc = J.real_library()
    cfg = AU.settings()
    job = R.Job(cfg["edge_margin_mm"]["value"], cfg["clamp_margin_mm"]["value"], 2, {}, float(cfg["slide_mm"]["value"]), None, None, prefer_open=True)
    with pytest.raises(Stop):
        R.run(R.Geometry.from_dict(g, "x"), b["setup"], b["feats"], job, rp, dict.fromkeys(rc, 6), rc, design=True)
    pts, bx = seen[0].top_points, seen[0].part.boxes
    lo, hi = [min(q.lo[k] for q in bx) for k in (0, 1)], [max(q.hi[k] for q in bx) for k in (0, 1)]
    assert pts and all(lo[k] - 1 <= p[k] <= hi[k] + 1 for p in pts for k in (0, 1))
    span = [max(p[k] for p in pts) - min(p[k] for p in pts) for k in (0, 1)]
    assert all(span[k] == pytest.approx(hi[k] - lo[k], rel=0.1) for k in (0, 1))


def test_take_up_lever_result():
    r = json.loads((ROOT / "tests/fixtures/before_s24/auto/wq_takeuplever_auto.json").read_text(encoding="utf-8"))["runs"]["real"]
    x = r["kits"]["table"][r["kits"]["used"]]["小件档"]
    # 盖住：S10 是 17%，那时第一块压板只用鼻端尖搭住端头一点；S14 起凸台要整个落在臂上，搭不住一点了，升到 36%
    assert x["cover"] <= 0.36 and x["s"] >= 3.93 and x["label"] == "示意通过"
    cl = [c for c in r["assembly"]["columns"] if c["press"]]
    assert all("nose_shift_mm" in c for c in cl)
    shifted = [c for c in cl if abs(c["nose_shift_mm"]) > 1e-9]
    assert sum("照此加工" in s for s in r["assembly"]["steps"]) == len(shifted)
    assert math.isfinite(sum(c["nose_shift_mm"] for c in cl))
