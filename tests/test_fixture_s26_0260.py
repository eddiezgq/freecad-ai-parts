"""ADR-0260 S26：压板、V 形块压在外圆上的接触压强，半圆座托轴，平口钳夹平行侧面。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from engine.fixture import axle as AX
from engine.fixture import crush as CR
from engine.fixture import endcyl as EC
from engine.fixture import flat4 as F4
from engine.fixture import scheme as S
from engine.fixture import vise as VI
from ingest import kurt_vise as KV
from tests.test_fixture_axle_bore_0260 import _shaft
from tests.test_fixture_endcyl_0260 import kit  # noqa: F401
from tests.test_fixture_flat4_0260 import _block
from tools.fixture_m1 import crush as KR
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import sheet as SH

ROOT = Path(__file__).resolve().parents[1]
E, NU = 206000.0, 0.3
VISE = KV.build()
SHAFT = [(0.0, 80.0, 20.0), (80.0, 110.0, 26.0), (110.0, 190.0, 17.5)]


# ---------------------------------------------------------------- 压痕
def test_line_contact_matches_the_textbook_formula():
    """钢圆柱压钢平面：p0 = 0.418·√(q·E/R)（ν = 0.3 的教材系数）"""
    assert CR.hertz(100.0, 10.0, None, E, NU, E, NU) == pytest.approx(0.418 * math.sqrt(100.0 * E / 10.0), rel=2e-3)
    assert CR.hertz(100.0, 10.0, 10.025, E, NU, E, NU) < CR.hertz(100.0, 10.0, None, E, NU, E, NU) / 15      # 贴合的槽小得多
    assert CR.hertz(400.0, 10.0, None, E, NU, E, NU) == pytest.approx(2 * CR.hertz(100.0, 10.0, None, E, NU, E, NU))      # 随力的平方根


def test_tight_groove_never_reads_below_the_mean_pressure():
    """间隙趋于零时赫兹公式趋于零，这时按投影面积上的余弦分布算"""
    assert CR._press_on(10000.0, 50.0, 10.0, 10.0 + 1e-9, 20.0, E, NU) == pytest.approx(4 / math.pi * 10000.0 / (20.0 * 50.0))


def _axle(kit, fid="axle-VV"):  # noqa: F811
    _m16, stock, comps, cands = kit
    from tools.fixture_m1 import run_job as J
    g = _shaft(SHAFT)
    p = AX.place(fid, g, DR.first_plates(g, J.real_library()[0]), comps, stock, cands, series=True)
    assert p.ok, p.why
    return g, p


def _contacts(g, p):
    back = lambda q, off: [sum(p.rotation[r][k] * (q[r] - (p.offset[r] if off else 0.0)) for r in range(3)) for k in range(3)]
    return [{"name": r.name, "role": r.role, "element": r.element, "point_mm": back(r.point, True), "normal": back(r.normal, False)} for r in p.system.rows]


def test_v_blocks_mark_a_shaft_and_half_seats_do_not(kit):  # noqa: F811
    seen = {}
    for fid in ("axle-VV", "cradle-HH"):
        g, p = _axle(kit, fid)
        cs = _contacts(g, p)
        press, why = CR.forces(cs, p.straps)
        assert why is None
        sch = {"rotation": p.rotation, "offset": p.offset, "pieces": [q.to_json() for q in p.pieces]}
        got, why = CR.dents(cs, press, sch, g, E, NU)
        assert why is None and got
        seen[fid] = max(q for _, q in got)
    lim = CR._p("dent_yield_ratio") * 235.0
    assert seen["axle-VV"] > 2 * lim > lim > seen["cradle-HH"]


def test_dent_without_piece_positions_is_unknown_not_fine(kit):  # noqa: F811
    g, p = _axle(kit)
    cs = _contacts(g, p)
    got, why = CR.dents(cs, CR.forces(cs, p.straps)[0], {}, g, E, NU)
    assert got == [] and "量不出来" in why


def test_flat_pressing_has_no_line_contact_to_judge():
    g = _block()
    cs = [{"name": "c", "role": "clamp", "point_mm": [0, 0, 40.0], "normal": [0, 0, -1]}]
    assert CR.dents(cs, [1000.0], {}, g, E, NU) == ([], None)


# ---------------------------------------------------------------- 半圆座
def test_half_seats_carry_both_journals_and_nothing_overlaps(kit):  # noqa: F811
    _g, p = _axle(kit, "cradle-HH")
    seats = [q for q in p.pieces if ".hs-" in q.comp_id]
    pads = [q for q in p.pieces if ".sd-" in q.comp_id]
    assert len(seats) == len(pads) == 2 and not p.clashes
    axis = p.axis[0][2]
    for s in seats:                                         # 座顶不高过轴线，轴放得进去
        assert max(b.hi[2] for b in s.boxes) < axis
    for r in p.system.rows:
        if r.role == "clamp":                               # 压板压在压瓦的平顶上
            assert any(abs(q.boxes[0].hi[2] - next(x for x in p.pieces if x.name == r.name).boxes[0].lo[2]) < 1.5 for q in pads)
    up = [r for r in p.system.rows if r.name.startswith("V1") and r.role == "locate"]
    assert all(r.normal[2] == pytest.approx(math.cos(math.radians(30))) for r in up)


# ---------------------------------------------------------------- 平口钳
def test_vise_force_follows_the_makers_table():
    assert CR.vise_force(108.5) == 32694 and CR.vise_force(0.0) == 0.0
    assert CR.vise_force(20.35) == pytest.approx((2224 + 6450) / 2)
    for (ft, lbf), (nm, n) in zip(KV.FORCE_LBF, CR._vise("force_curve"), strict=True):      # 规则表就是说明书的表换算来的
        assert nm == pytest.approx(ft * KV.FTLB_NM, abs=0.1) and n == pytest.approx(lbf * KV.LBF_N, abs=1.0)
    for f in (0.1, 0.45, 0.8, 1.0):
        assert CR.vise_force(CR.vise_torque(f, 108.5)) == pytest.approx(f * 32694)


def test_library_vise_is_what_the_ingest_builds():
    d = json.loads((ROOT / "data/library/fixture_element" / f"{VISE['id']}.json").read_text(encoding="utf-8"))
    assert d == json.loads(json.dumps(VISE))
    assert VISE["params"]["push_face_height_range_mm"]["value"] == [73.02, 117.09] and VISE["params"]["height_mm"]["value"] == pytest.approx(4.61 * 25.4, abs=0.01)      # 说明书的总高 4.61 英寸


def _vised(g, **kw):
    return VI.place("vise-PP", g, [], {VISE["id"]: VISE}, {}, {}, **kw)


def test_block_sits_in_the_vise():
    g = _block(50.0, 40.0, 38.0)
    p = _vised(g)
    assert p.ok, p.why
    n = {k: [r for r in p.system.rows if r.role == k] for k in ("support", "locate", "clamp")}
    assert (len(n["support"]), len(n["locate"]), len(n["clamp"])) == (4, 4, 4)
    for a, b in zip(n["locate"], n["clamp"], strict=True):       # 活动钳口的点正对着固定钳口的点
        assert (a.point[0], a.point[2]) == (b.point[0], b.point[2]) and a.normal[1] == -b.normal[1] == -1.0
    bed, top = VISE["params"]["push_face_height_range_mm"]["value"]
    assert all(bed < r.point[2] < top for r in n["clamp"])
    assert p.part_boxes[0].hi[2] >= top + VI._p("expose_mm") - 1e-6
    assert sum(p.clamp_force_n) == pytest.approx(0.75 * 32694)
    assert S.bom_of(p, p.plate) == {VISE["id"]: 1, **{k: 2 for k in p.designed}}      # 平口钳不数两遍


def test_locating_is_complete_but_for_the_slide_along_the_jaw():
    from engine.fixture import matrices as M
    p = _vised(_block(50.0, 40.0, 38.0))
    fam = M.scheme_family("vise-PP")
    assert M.locating(p.system, fam, *p.axis).result.status == "pass"
    bare = M.locating(p.system, {k: v for k, v in fam.items() if k != "exempt_dof"}, *p.axis)
    assert bare.result.status != "pass" and len(bare.free) == 1 and "移动" in bare.free[0].describe()


def test_short_part_goes_on_parallels_tall_part_on_the_bed():
    low, tall = _vised(_block(50.0, 40.0, 20.0)), _vised(_block(60.0, 58.0, 55.0))
    assert [q.name for q in low.pieces] == ["平口钳", "平行垫铁1", "平行垫铁2"] and [q.name for q in tall.pieces] == ["平口钳"]
    assert not any(a.hi[1] > b.lo[1] and b.hi[1] > a.lo[1] for a in low.pieces[1].boxes for b in low.pieces[2].boxes)


def test_part_wider_than_the_opening_or_too_flat_is_refused():
    assert not _vised(_block(300.0, 290.0, 260.0)).ok
    p = _vised(_block(50.0, 40.0, 8.0))                     # 夹 6 mm、露 5 mm 都做不到
    assert not p.ok and "太矮" in "".join(p.why)


def test_nothing_may_stick_out_past_the_jaws():
    """夹持的侧面外面还有更宽的一截落在钳口高度里：贴不上，不能放"""
    g = _block(50.0, 40.0, 38.0)
    v = next(q for u in F4.views(g) for q in (u, F4.turned(u)) if abs(q.fb[q.ends[0].faces[0]][1][1] - 20.0) < 1e-6)      # 宽 40 的方向朝着钳口
    v.fb.append(((-5.0, -30.0, v.ends[0].z + 5), (5.0, -20.0, v.ends[0].z + 10)))
    v.cover.append(EC.A.Box((-5.0, -30.0, v.ends[0].z + 5), (5.0, -20.0, v.ends[0].z + 10)))
    v.geom = g | {"faces": [*g["faces"], g["faces"][0]]}
    a, b = VI.pairs(EC.View(g, v.m, v.off, v.ends, v.fb[:-1], v.cover[:-1]))[0]
    d = (0.0, 0.0, 73.02 - v.ends[0].z)
    assert "凸出来" in VI._put("vise-PP", EC.moved(v, d), a, b, 0.0, VISE, None)


class _Solid:
    """整块实心的长方体，零件坐标"""

    def __init__(self, x, y, z):
        self.box = ((-x / 2, x / 2), (-y / 2, y / 2), (0.0, z))

    def solid(self, a, b):
        return all(lo - 0.01 <= (p + q) / 2 <= hi + 0.01 for (lo, hi), p, q in zip(self.box, a, b, strict=True))

    def chords(self, p, d):
        lo, hi = -1e9, 1e9
        for (a, b), q, u in zip(self.box, p, d, strict=True):
            if abs(u) < 1e-12:
                if not a <= q <= b:
                    return []
                continue
            s, t = sorted(((a - q) / u, (b - q) / u))
            lo, hi = max(lo, s), min(hi, t)
        return [(lo, hi)] if hi > lo else []


def test_vise_is_eased_until_the_part_is_not_crushed():
    p, sb = _vised(_block(50.0, 40.0, 38.0)), _Solid(50.0, 40.0, 38.0)
    f = CR.Firm(sb.solid, sb.chords, 80.0)
    before = list(p.clamp_force_n)
    assert f.ease(p)
    s = p.straps[VISE["id"]]
    assert s["torque"] < s["rated"] == 108.5 and all(a < b for a, b in zip(p.clamp_force_n, before, strict=True))
    assert sum("手柄只拧到" in t for t in p.steps) == 1         # 四个接触点是一把钳，只说一遍
    cs = _contacts(None, p)
    press, why = CR.forces(cs, p.straps)
    assert why is None and sum(press) == pytest.approx(1.25 * CR.vise_force(s["torque"]))
    assert CR.straight(cs, press, sb.solid, sb.chords) <= 80.0 * (1 + 1e-6)


def test_sheet_turns_force_shares_into_handle_torque():
    run = {"straps": {VISE["id"]: {"vise": VISE["id"], "torque": 108.5, "points": 4}}, "scheme": {"family": "vise-PP"}}
    t = SH.torque(run, {"status": "pass", "torque_low": 0.2, "torque_high": 0.8})
    assert "平口钳手柄" in t and f"–{math.floor(CR.vise_torque(0.8, 108.5))} N·m" in t
    said = KR.say({"share_of": "force", "status": "pass", "by": "geometry", "material": "Q235", "assumed": True, "allow_mpa": 156.7, "stress_mpa": 90.0, "torque_low": 0.2, "torque_high": 0.8})
    assert "钳口两边正对着" in said and "夹紧力用到最大的 20%–80%" in said and "力矩拧到" not in said      # 几成是力的几成，不能说成力矩


def test_four_jaw_points_on_a_small_part_are_added_up():
    """接触点挤在一起、共用一段实体：合力除以整个断面也不许超"""
    p, sb = _vised(_block(18.0, 40.0, 20.0)), _Solid(18.0, 40.0, 20.0)
    allow = 156.7
    assert p.ok and CR.Firm(sb.solid, sb.chords, allow).ease(p)
    cs = _contacts(None, p)
    press, _ = CR.forces(cs, p.straps)
    lo, hi = p.part_boxes[0].lo, p.part_boxes[0].hi
    x, z = min(hi[0], 76.2) - max(lo[0], -76.2), min(hi[2], 117.09) - lo[2]
    assert sum(press) / (x * z) <= CR.straight(cs, press, sb.solid, sb.chords) <= allow * (1 + 1e-6)


def test_twin_straps_each_get_their_own_torque_line():
    from types import SimpleNamespace as N
    row = lambda n, role, x, z, nz: N(name=n, role=role, element="css", point=(x, 0.0, z), normal=(0.0, 0.0, nz))
    p = N(system=N(rows=[row("s1", "support", 0.0, 0.0, 1.0), row("s2", "support", 60.0, 0.0, 1.0), row("压板1", "clamp", 0.0, 20.0, -1.0), row("压板2", "clamp", 60.0, 20.0, -1.0)]),
          straps={"css": {"body": "css-m16-175x60x40", "heel": 20, "b": 95, "a": 45.0, "torque": 156.0}}, rotation=((1, 0, 0), (0, 1, 0), (0, 0, 1)), offset=(0, 0, 0),
          clamp_force_n=[27000.0, 27000.0], clamp_force=["", ""], steps=[])
    sb = _Solid(200.0, 40.0, 20.0)
    f = CR.Firm(sb.solid, sb.chords, 1.0)
    f.allow = 0.7 * f._unit_stress((0, 0, 20.0), (0, 0, 0.0), [0, 0, -1]) * CR.press_max(p.straps["css"])
    assert f.ease(p) and [t[:3] for t in p.steps] == ["压板1", "压板2"]


def test_shaft_lying_askew_or_pressed_on_a_flat_is_still_looked_at(kit):  # noqa: F811
    g, p = _axle(kit)
    cs, sch = _contacts(g, p), {"rotation": p.rotation, "offset": p.offset, "pieces": [q.to_json() for q in p.pieces]}
    press = CR.forces(cs, p.straps)[0]
    a = math.radians(5)
    bent = g | {"faces": [f | {"axis_dir": [0.0, math.sin(a), math.cos(a)]} if f["surface"] == "cylinder" else f for f in g["faces"]]}
    p0 = bent["faces"][0]
    c = {"name": "c", "role": "clamp", "point_mm": [p0["radius_mm"], *p0["axis_point"][1:]], "normal": [-1.0, 0.0, 0.0]}
    got, why = CR.dents([c], [1000.0], sch, bent, E, NU)
    assert got == [] and "轴线不沿" in why
    flat = [q | {"point_mm": [x - 3.0 * y for x, y in zip(q["point_mm"], [-n for n in q["normal"]], strict=True)]} if q["role"] == "clamp" else q for q in cs]      # 压点沉下去 3 mm：压在铣扁上
    got, why = CR.dents(flat, press, sch, g, E, NU)
    assert why is None and {n for n, _ in got} == {"V1", "V2"}


def test_half_seat_may_not_be_explained_as_a_v_block():
    from assist import fixture_explain as FE
    case = json.loads((ROOT / "examples/fixtures/cases/wq_lowershaft/case.json").read_text(encoding="utf-8"))
    assert case["scheme_family"]["template"] == "cradle-HH" and "不要说成 V 形块" in FE.request(case, [])["user"]
    said = lambda t: FE.audit({"sections": [{"title": q, "text": t} for q in FE.SECTIONS]}, case)["bad"]
    assert any("半圆座" in b for b in said("半圆座是用两个斜面把圆柱夹正的 V 形座。"))
    assert not any("斜面" in b for b in said("半圆座代替 V 形块，整片托住外圆。"))
