"""气动、液压夹紧（ADR-0164 第 9 节）：数表插值（手算）、元件生成的核对、F3 里液压支撑的承载上限（手算）、
拼装搜索里的转角缸（臂长、扫掠区）和液压支撑、压力范围与表外的判定。数值只用于测试，不是厂商数据。
不联网、不需要 FreeCAD。"""

from __future__ import annotations

import itertools
import math
from dataclasses import replace

import pytest

from engine.fixture import elements as E
from engine.fixture import plan as P
from engine.fixture.assemble import (
    Box,
    ClampZone,
    LocPoint,
    Part,
    Placed,
    Problem,
    WorkZone,
    _placed_clash,
    _powered_envelope,
    checks,
    elem_info,
    search,
)
from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding import tables
from engine.workholding.clamping import (
    Clamp,
    Friction,
    Load,
    LoadCase,
    Support,
    check_clamping,
    gravity,
)
from engine.workholding.contacts import Contact
from tests.test_fixture_assemble import LIB, PLATES, SLIDE

HS = E.HoleSystem(50, 50, 12, "M12")
# 外形：法兰 60 × 60 × 15、缸体 Ø50 高 70、活塞杆 Ø25、压臂 25 × 25、压紧螺钉 Ø8 伸出 15、转角行程 10（测试用）
SHAPE = {"swing_stroke_mm": 10, "body_diameter_mm": 50, "flange_thickness_mm": 15, "rod_diameter_mm": 25,
         "arm_width_mm": 25, "arm_thickness_mm": 25, "contact_bolt_diameter_mm": 8, "contact_bolt_length_mm": 15}
FORCE = [[10, 40, 4000], [10, 120, 2000], [25, 40, 10000], [25, 120, 5000]]   # 测试用，不是厂商数据


def el(kind, L, W, H, **kw):
    return E.element(kind, system=HS, length_mm=L, width_mm=W, height_mm=H, **kw)


SWING_CLAMP = el("hydraulic_swing_clamp", 60, 60, 70, clamp_height_range_mm=(90, 140), arm_length_range_mm=(40, 120),
                 swing_angle_deg=90, swing_direction="cw", clamp_stroke_mm=12, operating_pressure_range_mpa=(5, 25),
                 clamping_force_table=FORCE, **SHAPE)
WORK_SUPPORT = el("hydraulic_work_support", 40, 40, 40, height_range_mm=(40, 48), operating_pressure_range_mpa=(5, 25),
                  support_load_table=[[10, 3000], [25, 7500]], body_height_mm=30, body_diameter_mm=36,
                  flange_thickness_mm=10, plunger_diameter_mm=16)


# ---------- 数表插值 ----------

def test_force_table_interpolation_by_hand():
    """先按臂长、再按压力线性插值：16 MPa、臂长 80 mm →
    10 MPa 时 (4000 + 2000)/2 = 3000，25 MPa 时 (10000 + 5000)/2 = 7500，按压力 3000 + 4500 × 6/15 = 4800 N"""
    rows = tables.check_table(FORCE, 3, "夹紧力表")
    assert tables.clamping_force(rows, 16, 80) == pytest.approx(4800)
    assert tables.clamping_force(rows, 10, 40) == pytest.approx(4000)        # 表里的点照原样
    assert tables.clamping_force(rows, 25, 120) == pytest.approx(5000)


def test_outside_the_table_is_none_not_extrapolated():
    rows = tables.check_table(FORCE, 3, "夹紧力表")
    for p, arm in ((9.9, 80), (25.1, 80), (16, 39), (16, 121)):
        assert tables.clamping_force(rows, p, arm) is None
    # 两个压力下臂长的范围不同：有一边够不着就不插值
    uneven = tables.check_table([[10, 40, 4000], [10, 80, 3000], [25, 40, 10000], [25, 120, 5000]], 3, "夹紧力表")
    assert tables.clamping_force(uneven, 16, 100) is None
    load = tables.check_table([[10, 3000], [25, 7500]], 2, "承载表")
    assert tables.support_load(load, 16) == pytest.approx(3000 + 4500 * 6 / 15)
    assert tables.support_load(load, 26) is None


@pytest.mark.parametrize("rows, match", [
    ([[10, 40, 4000]], "至少要两行"),
    ([[10, 40], [25, 40]], "每行要 3 个数"),
    ([[10, 40, 4000], [10, 40, 5000]], "重复"),
    ([[10, 40, 4000], [25, -1, 5000]], "臂长"),
    ([[10, 40, 4000], [25, 40, float("nan")]], "有限数"),
    ([[0, 40, 4000], [25, 40, 5000]], "为正"),
])
def test_bad_tables_are_refused(rows, match):
    with pytest.raises(ValueError, match=match):
        tables.check_table(rows, 3, "夹紧力表")


# ---------- 元件生成 ----------

def test_generated_powered_elements_carry_actuation_and_tables():
    p = SWING_CLAMP["params"]
    assert p["actuation"]["value"] == "hydraulic" and p["clamping_force_table"]["value"] == sorted(FORCE)
    assert el("pneumatic_cylinder", 50, 40, 60)["params"]["actuation"]["value"] == "pneumatic"
    assert "actuation" not in el("clamp_strap", 80, 30, 30)["params"]                 # 第 1a 步的元件不变
    assert E.regenerate(SWING_CLAMP) == SWING_CLAMP and E.regenerate(WORK_SUPPORT) == WORK_SUPPORT


@pytest.mark.parametrize("kind, kw, match", [
    ("clamp_strap", {"clamping_force_table": FORCE}, "只有气动、液压缸有夹紧力表"),
    ("hydraulic_block_cylinder", {"clamping_force_table": FORCE}, "臂长写 0"),
    ("hydraulic_swing_clamp", {"clamping_force_table": [[10, 0, 4000], [25, 0, 9000]]}, "臂长要为正"),
    ("hydraulic_swing_clamp", {"clamp_reach_mm": 50}, "允许臂长"),
    ("hydraulic_swing_clamp", {"swing_direction": "left"}, "cw"),
    ("hydraulic_swing_clamp", {"swing_angle_deg": 200}, "180"),
    ("hydraulic_block_cylinder", {"swing_angle_deg": 90}, "只有转角缸有转角"),
    ("hydraulic_swing_clamp", {"clamping_force_n": 5000, "clamping_force_condition": "x"}, "单个夹紧力"),
    ("hydraulic_swing_clamp", {"operating_pressure_range_mpa": (25, 5)}, "工作压力范围"),
    ("clamp_strap", {"operating_pressure_range_mpa": (5, 25)}, "只有气动、液压元件"),
    ("hydraulic_swing_clamp", {"support_load_table": [[10, 1], [20, 2]]}, "只有液压支撑有承载表"),
])
def test_wrong_powered_options_are_refused(kind, kw, match):
    with pytest.raises(E.FixtureError, match=match):
        el(kind, 60, 60, 70, **kw)


def test_work_support_needs_its_height_range():
    with pytest.raises(E.FixtureError, match="液压支撑要给高度调节范围"):
        el("hydraulic_work_support", 40, 40, 40)


# ---------- F3：液压支撑的承载上限 ----------

def test_capped_supports_limit_the_load_by_hand():
    """三个无摩擦支承，每个上限 1000 N；夹紧 1000 N、向下的载荷 500 N 都在三点的形心上：
    支承合力最多 3000 N → s* = (3000 − 1000) / 500 = 4；不设上限时向下的载荷被顶住，与大小无关"""
    free = Friction(0.0, "测试用：按无摩擦")
    pts = ((20, 10), (80, 10), (50, 50))
    c = (50.0, 70 / 3)

    def sup(cap):
        return [Support(Contact.make(f"A{i}", (x, y, 0), (0, 0, 1)), free, cap) for i, (x, y) in enumerate(pts, 1)]
    clamp = [Clamp(Contact.make("Q", (*c, 40), (0, 0, -1)), 1000.0, free, "测试用")]
    case = [LoadCase("下压", (Load("下压", (0, 0, -500), (*c, 40)),))]
    assert check_clamping(sup(1000.0), clamp, case).s_star == pytest.approx(4.0, rel=1e-6)
    assert math.isinf(check_clamping(sup(None), clamp, case).s_star)
    with pytest.raises(ValueError, match="上限"):
        check_clamping(sup(-1.0), clamp, case)


# ---------- 转角缸的扫掠区 ----------

def test_swing_sweep_box_by_hand():
    """孔在原点，臂沿 +x 长 50；压臂宽 25，半宽 12.5，扇形半径 50 + 12.5 = 62.5。
    压下时顺时针转 90° → 松开的位置在 +y 一侧：x ∈ [−12.5, 75]，y ∈ [−12.5, 75]；逆时针时 y ∈ [−75, 12.5]。
    高度：压紧点 100 到 压臂顶（100 + 螺钉 15 + 臂厚 25）+ 压紧行程 12 + 转角行程 10 = 162"""
    e = elem_info(SWING_CLAMP)
    for direction, ylo, yhi in (("cw", -12.5, 75), ("ccw", -75, 12.5)):
        top = Placed(replace(e, reach=50.0, swing=(90.0, direction)), (0.0, 0.0, 0.0), 0)
        _, sweep = _powered_envelope(top, (50.0, 0.0, 100.0))
        assert sweep.lo == pytest.approx((-12.5, ylo, 100)) and sweep.hi == pytest.approx((75, yhi, 162))


# ---------- 拼装搜索 ----------

def box_problem(work=1, act="hydraulic", pressures=None, stock_extra=(SWING_CLAMP, WORK_SUPPORT)):
    L, W, H = 150, 100, 80
    pts = [LocPoint("A1", (20, 15, 0), (0, 0, 1), SLIDE), LocPoint("A2", (L - 20, 15, 0), (0, 0, 1), SLIDE),
           LocPoint("A3", (L / 2, W - 15, 0), (0, 0, 1), SLIDE),
           LocPoint("B1", (30, 0, 20), (0, 1, 0), SLIDE), LocPoint("B2", (L - 30, 0, 20), (0, 1, 0), SLIDE),
           LocPoint("C1", (0, W / 2, 20), (1, 0, 0), SLIDE)]
    zone = ClampZone("压紧", ((10, 10), (L - 10, 10), (L - 10, W - 10), (10, W - 10)), H, 2, 5.0)
    wz = [WorkZone("液压支撑", ((10, 10), (L - 10, 10), (L - 10, W - 10), (10, W - 10)), 0.0, work, 5.0)] if work else []
    lib = [*LIB, *stock_extra]
    return Problem(Part("箱体 A", [Box((0, 0, 0), (L, W, H))]), pts, [zone], {c["id"]: 4 for c in lib},
                   {c["id"]: c for c in lib}, wz, act, dict(pressures if pressures is not None else {"hydraulic": 16}))


def _inside(q, poly, margin):
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs) + margin - 1e-6 <= q[0] <= max(xs) - margin + 1e-6 and min(ys) + margin - 1e-6 <= q[1] <= max(ys) - margin + 1e-6


def test_swing_clamps_and_work_support_assemble_and_check_out():
    prob = box_problem()
    a = search(PLATES, prob)
    assert a.status == "ok", a.stuck
    rot, tx, ty, z0 = a.pose
    clamps = [c for c in a.columns if c.press]
    works = [c for c in a.columns if c.parts[-1].elem.kind == "hydraulic_work_support"]
    assert len(clamps) == 2 and all(c.parts[-1].elem.kind == "hydraulic_swing_clamp" for c in clamps)
    assert len(works) == 1
    # 独立核对：所有包络（含扫掠区）互不重叠、不碰零件；孔不重用
    cs = [{0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[rot] for x in (0, 150) for y in (0, 100)]
    part = Box((min(c[0] for c in cs) + tx, min(c[1] for c in cs) + ty, z0),
               (max(c[0] for c in cs) + tx, max(c[1] for c in cs) + ty, z0 + 80))

    def overlap(p, q):
        return all(p.lo[k] < q.hi[k] - 1e-6 and q.lo[k] < p.hi[k] - 1e-6 for k in range(3))
    holes = [h for c in a.columns for h in c.holes]
    assert len(holes) == len(set(holes))
    for c1, c2 in itertools.combinations(a.columns, 2):
        assert not any(overlap(x, y) for p in c1.parts for q in c2.parts for x in p.boxes() for y in q.boxes())
    for c in a.columns:
        assert not any(overlap(x, part) for p in c.parts for x in p.boxes()), c.target
    poly = [(part.lo[0] + 10, part.lo[1] + 10), (part.hi[0] - 10, part.hi[1] - 10)]
    for c in clamps:
        top = c.parts[-1]
        assert top.sweep is not None and top.sweep.hi[2] == pytest.approx(c.press[2] + 15 + 25 + 12 + 10)
        e = top.elem
        assert 40 <= e.reach <= 120 and _inside(c.press, poly, 5.0)
        # 取的是最短臂长：短 1 mm 就落不进区域
        if e.reach - 1 >= 40:
            mx, my = top.origin[0], top.origin[1]
            d = ((c.press[0] - mx) / e.reach, (c.press[1] - my) / e.reach)
            shorter = (mx + d[0] * (e.reach - 1), my + d[1] * (e.reach - 1))
            assert not _inside(shorter, poly, 5.0)
    w = works[0]
    assert w.contact[2] == pytest.approx(z0) and _inside(w.contact, poly, 5.0)
    assert any("液压系统压力调到 16 MPa" in s for s in a.steps)
    assert "先给液压支撑通压锁住，再压紧" in a.steps[-1]
    assert any("压臂长" in s for s in a.steps)

    mu = Friction(0.15, "测试用")
    cases = [LoadCase("横向", (Load("切削", (800, 300, -200), (75, 50, 80)), gravity(9.4, (75, 50, 40))))]
    r = checks(a, mu, cases, 2.0, prob.pressures)
    pw = r["气液压"]
    assert pw.status == PASS
    for c in clamps:                                                   # 夹紧力按压力、臂长手算插值
        arm = c.parts[-1].elem.reach
        want = ((4000 + (2000 - 4000) * (arm - 40) / 80) * 9 + (10000 + (5000 - 10000) * (arm - 40) / 80) * 6) / 15
        assert any(f.measured == pytest.approx(want, rel=1e-6) for f in pw.findings)
    assert any(f.measured == pytest.approx(4800) for f in pw.findings)       # 液压支撑承载 16 MPa
    assert r["F3"].status == PASS and r["F1"].status == PASS
    assert any("扫过的区域" in f.message for f in r["F4"].findings)


def test_actuation_filter_keeps_manual_clamps_out():
    a = search(PLATES, box_problem(work=0))
    assert a.status == "ok" and all(c.parts[-1].elem.actuation == "hydraulic" for c in a.columns if c.press)
    m = search(PLATES, box_problem(work=0, act="manual"))
    assert m.status == "ok" and all(c.parts[-1].elem.kind == "clamp_strap" for c in m.columns if c.press)


def test_pressure_out_of_range_fails_and_missing_pressure_is_unknown():
    a = search(PLATES, box_problem())
    assert checks(a, pressures={"hydraulic": 30})["气液压"].status == FAIL
    r = checks(a, pressures={})
    assert r["气液压"].status == UNKNOWN
    b = search(PLATES, box_problem(pressures={}))
    assert any("液压系统压力没给" in s for s in b.steps)
    mu = Friction(0.15, "测试用")
    f3 = checks(a, mu, [LoadCase("x", (Load("切削", (500, 0, 0), (75, 50, 80)),))], None, {})["F3"]
    assert f3.status == UNKNOWN and any("夹紧力" in f.message for f in f3.findings)
    assert any("承载力不知道" in f.message for f in f3.findings)


def test_outside_force_table_is_unknown():
    """系统压力在工作压力范围里，但低于表里最低的压力：夹紧力判 unknown，不外推"""
    a = search(PLATES, box_problem())
    r = checks(a, pressures={"hydraulic": 6})
    assert r["气液压"].status == UNKNOWN and any("表外" in f.message for f in r["气液压"].findings)


def test_swing_clamp_missing_swing_data_is_skipped_with_a_note():
    bare = el("hydraulic_swing_clamp", 60, 60, 70, clamp_height_range_mm=(90, 140), arm_length_range_mm=(40, 120))
    a = search(PLATES, box_problem(work=0, stock_extra=(bare,)))
    assert a.status == "stuck" and any("转角和转向" in v for v in a.stuck.values())


def test_work_support_that_cannot_reach_is_reported():
    short = el("hydraulic_work_support", 40, 40, 21, height_range_mm=(21, 28))      # 垫块都是 10 的倍数：叠不到
    a = search(PLATES, box_problem(stock_extra=(SWING_CLAMP, short)))
    assert a.status == "stuck" and "液压支撑" in a.stuck


# ---------- 方案层 ----------

def test_plan_with_hydraulic_settings():
    part = P.PartDef("箱体 A", [Box((0, 0, 0), (150, 100, 80))], P.box_faces(150, 100, 80), (), 9.4)
    cand = P.Candidate("液压", ("bottom", "front", "left"),
                       [P.CandPoint("A1", "bottom", (20, 15, 0)), P.CandPoint("A2", "bottom", (130, 15, 0)),
                        P.CandPoint("A3", "bottom", (75, 85, 0)), P.CandPoint("B1", "front", (30, 0, 20)),
                        P.CandPoint("B2", "front", (120, 0, 20)), P.CandPoint("C1", "left", (0, 50, 20))], "top", 2)
    lib = [*LIB, SWING_CLAMP, WORK_SUPPORT]
    stock, comps = {c["id"]: 4 for c in lib}, {c["id"]: c for c in lib}
    s = P.Settings(SLIDE, 3.0, 5.0, pressure_mpa={"hydraulic": 16}, clamp_actuation="hydraulic", work_supports=1)
    ev = P.evaluate(cand, part, PLATES, stock, comps, s)
    assert ev.passed and ev.results["气液压"].status == PASS
    assert sum(c.parts[-1].elem.kind == "hydraulic_work_support" for c in ev.assembly.columns) == 1
    bad = P.evaluate(cand, part, PLATES, stock, comps, P.Settings(SLIDE, 3.0, 5.0, pressure_mpa={"hydraulic": 30},
                                                                    clamp_actuation="hydraulic"))
    assert not bad.passed and P.verdict(bad) == "fail"


# ---------- 审查后补的 ----------

def test_arm_prefers_lengths_the_force_table_covers():
    """允许臂长 40–120，夹紧力表只有 70–120：落进区域的臂长里先取表里查得到的，夹紧力不会因臂长偏短而判不了"""
    narrow = el("hydraulic_swing_clamp", 60, 60, 70, clamp_height_range_mm=(90, 140), arm_length_range_mm=(40, 120),
                swing_angle_deg=90, swing_direction="cw", clamp_stroke_mm=12, operating_pressure_range_mpa=(5, 25),
                clamping_force_table=[[10, 70, 3500], [10, 120, 2000], [25, 70, 9000], [25, 120, 5000]], **SHAPE)
    a = search(PLATES, box_problem(work=0, stock_extra=(narrow,)))
    assert a.status == "ok"
    assert all(c.parts[-1].elem.reach >= 70 for c in a.columns if c.press)
    assert checks(a, pressures={"hydraulic": 16})["气液压"].status == PASS


def test_two_swing_clamps_swinging_together():
    """两个转角缸沿 y 隔 100 mm，压臂都沿 +x、长 50，臂宽 25，转 90°：
    都是顺时针（松开时都朝 +y）——扫掠区的外接长方体在 y 87.5–100 附近重叠，但同步转动时两根臂平行、相距 100，不碰；
    第二个改成逆时针（松开时朝 −y）——刚开始转时两根臂迎面伸到 y 37.5–62.5，碰"""
    e = elem_info(SWING_CLAMP)

    def placed(y, direction):
        top = Placed(replace(e, reach=50.0, swing=(90.0, direction)), (0.0, y, 0.0), 0)
        env, sw = _powered_envelope(top, (50.0, y, 100.0))
        return replace(top, envelope=env, sweep=sw)
    a = placed(0.0, "cw")
    assert not _placed_clash(a, placed(100.0, "cw"))
    assert _placed_clash(a, placed(100.0, "ccw"))


def test_overloaded_work_support_is_named_in_the_reason():
    free = Friction(0.0, "测试用")
    sup = [Support(Contact.make("W", (50, 30, 0), (0, 0, 1)), free, 500.0)]
    clamp = [Clamp(Contact.make("Q", (50, 30, 40), (0, 0, -1)), 1000.0, free, "测试用")]
    r = check_clamping(sup, clamp, [LoadCase("x", (Load("x", (0, 0, -1), (50, 30, 40)),))])
    assert r.status == FAIL and "液压支撑承载不够" in r.result.findings[0].message


def test_powered_straight_cylinder_needs_its_stroke_and_names_must_differ():
    cyl = el("hydraulic_block_cylinder", 60, 50, 60, clamp_reach_mm=40, clamp_height_range_mm=(60, 140))
    a = search(PLATES, box_problem(work=0, stock_extra=(cyl,)))
    assert a.status == "stuck" and any("压紧行程" in v for v in a.stuck.values())
    prob = box_problem()
    prob.work = [replace(prob.work[0], name="压紧")]
    with pytest.raises(ValueError, match="名称"):
        search(PLATES, prob)


def test_form_turns_table_text_into_rows():
    from freecad_addon.core import fixture_form as F
    args = F.tool_args("hydraulic_swing_clamp", {"length_mm": "60", "width_mm": "60", "height_mm": "70"},
                       {"pitch_x_mm": "50", "pitch_y_mm": "50", "locating_bore_diameter_mm": "12"}, "steel",
                       {"arm_min_mm": "40", "arm_max_mm": "120", "swing_direction": "cw", "pressure_min_mpa": "5",
                        "pressure_max_mpa": "25", "clamping_force_table": "10, 40, 4000；10 120 2000; 25,40,10000\n25, 120, 5000"})
    o = args["options"]
    assert o["arm_length_range_mm"] == [40, 120] and o["operating_pressure_range_mpa"] == [5, 25]
    assert o["clamping_force_table"] == FORCE and o["swing_direction"] == "cw"
    with pytest.raises(F.FormError, match="最短、最长臂长"):
        F.tool_args("hydraulic_swing_clamp", {"length_mm": "60", "width_mm": "60", "height_mm": "70"},
                    {"pitch_x_mm": "50", "pitch_y_mm": "50", "locating_bore_diameter_mm": "12"}, "steel", {"arm_min_mm": "40"})


@pytest.mark.parametrize("kw, match", [
    ({"body_diameter_mm": 50}, "法兰厚"),
    ({"body_diameter_mm": 70, "flange_thickness_mm": 15}, "缸体直径"),
    ({"flange_thickness_mm": 80}, "法兰厚要小于缸体高"),
    ({"arm_width_mm": 10, "contact_bolt_diameter_mm": 12}, "压紧螺钉直径"),
    ({"plunger_diameter_mm": 10}, "没有柱塞直径"),
    ({"rod_diameter_mm": -1}, "为正"),
])
def test_wrong_shape_dimensions_are_refused(kw, match):
    with pytest.raises(E.FixtureError, match=match):
        el("hydraulic_swing_clamp", 60, 60, 70, **kw)


def test_clamp_without_its_real_shape_is_not_used():
    """活塞杆、压臂尺寸缺了查不了干涉：这个缸不用，写明缺什么（不用假设值顶替）"""
    bare = el("hydraulic_swing_clamp", 60, 60, 70, clamp_height_range_mm=(90, 140), arm_length_range_mm=(40, 120),
              swing_angle_deg=90, swing_direction="cw", clamp_stroke_mm=12, swing_stroke_mm=10)
    a = search(PLATES, box_problem(work=0, stock_extra=(bare,)))
    assert a.status == "stuck" and any("活塞杆直径" in v and "压臂宽" in v and "压紧螺钉伸出长" in v for v in a.stuck.values())


def test_real_shape_parts_and_work_support_envelope():
    parts = E.powered_parts(SWING_CLAMP, reach=60.0, press_z=100.0)
    kinds = [p["shape"] for p in parts]
    assert kinds == ["box", "cylinder", "cylinder", "bar", "cylinder"]        # 法兰、缸体、活塞杆、压臂、压紧螺钉
    bar = parts[3]
    assert bar["start_mm"][2] == pytest.approx(115) and bar["end_mm"][:2] == pytest.approx([60, 0])
    a = search(PLATES, box_problem())
    w = next(c for c in a.columns if c.parts[-1].elem.kind == "hydraulic_work_support").parts[-1]
    body_flange, body, plunger = w.envelope
    assert plunger.hi[0] - plunger.lo[0] == pytest.approx(16) and plunger.hi[2] == pytest.approx(w.origin[2] + w.elem.H)
    assert body.hi[0] - body.lo[0] == pytest.approx(36) and body_flange.hi[2] == pytest.approx(w.origin[2] + 10)


def _adm_by_hand(rows, x):
    """独立写的：表里的点照原值，两点之间取两端里小的，表外 None"""
    rows = sorted(rows)
    for a, v in rows:
        if abs(x - a) < 1e-9:
            return v
    for (a0, v0), (a1, v1) in itertools.pairwise(rows):
        if a0 < x < a1:
            return min(v0, v1)
    return None


ADM = [[40, 25], [60, 22], [80, 19], [100, 16], [120, 10]]


def test_admissible_pressure_falls_with_arm_length():
    """允许压力表 [臂长, 最高压力]（测试用）：两点之间取两端里小的（偏安全）。按每个压紧柱的实际臂长手算允许值，
    16 MPa 不超就 pass，超了 fail；26 MPa 一定 fail"""
    adm = el("hydraulic_swing_clamp", 60, 60, 70, clamp_height_range_mm=(90, 140), arm_length_range_mm=(40, 120),
             swing_angle_deg=90, swing_direction="cw", clamp_stroke_mm=12, operating_pressure_range_mpa=(5, 25),
             clamping_force_table=FORCE, admissible_pressure_table=ADM, **SHAPE)
    assert E.regenerate(adm) == adm
    a = search(PLATES, box_problem(work=0, stock_extra=(adm,)))
    assert a.status == "ok"
    r = checks(a, pressures={"hydraulic": 16})["气液压"]
    lims = [_adm_by_hand(ADM, c.parts[-1].elem.reach) for c in a.columns if c.press]
    for lim in lims:
        assert any(f.limit == pytest.approx(lim) for f in r.findings)
    assert all(lim >= 16 for lim in lims) and r.status == PASS      # 系统压力已定：超允许压力的臂长搜索时就不用
    assert checks(a, pressures={"hydraulic": 26})["气液压"].status == FAIL
    with pytest.raises(E.FixtureError, match="只有转角缸有允许压力表"):
        el("hydraulic_block_cylinder", 60, 50, 60, admissible_pressure_table=[[40, 25], [120, 10]])


def test_arm_outside_admissible_table_is_unknown_and_in_table_arms_come_first():
    assert tables.admissible(ADM, 70) == 19 and tables.admissible(ADM, 130) is None
    short = el("hydraulic_swing_clamp", 60, 60, 70, clamp_height_range_mm=(90, 140), arm_length_range_mm=(40, 120),
               swing_angle_deg=90, swing_direction="cw", clamp_stroke_mm=12, operating_pressure_range_mpa=(5, 25),
               clamping_force_table=FORCE, admissible_pressure_table=[[90, 20], [120, 15]], **SHAPE)
    a = search(PLATES, box_problem(work=0, stock_extra=(short,)))
    assert a.status == "ok" and all(c.parts[-1].elem.reach >= 90 for c in a.columns if c.press)
    out = el("hydraulic_swing_clamp", 60, 60, 70, clamp_height_range_mm=(90, 140), arm_length_range_mm=(70, 120),
             swing_angle_deg=90, swing_direction="cw", clamp_stroke_mm=12, operating_pressure_range_mpa=(5, 25),
             clamping_force_table=FORCE, admissible_pressure_table=[[40, 25], [60, 20]], **SHAPE)
    b = search(PLATES, box_problem(work=0, stock_extra=(out,)))
    r = checks(b, pressures={"hydraulic": 16})["气液压"]
    assert r.status == UNKNOWN and any("允许压力表外" in f.message for f in r.findings)


def test_total_search_budget_stops_with_a_note(monkeypatch):
    """所有零件位置合计的结点上限：到了就停，如实写明“拼不出是在已试的位置里拼不出”"""
    from engine.fixture import assemble as A
    monkeypatch.setattr(A, "TOTAL_NODES", 1)
    real = A._search_pose

    def never(*args, **kw):                                          # 每个位置都当拼不出，但照常消耗检查次数
        real(*args, **kw)
        return None, {"组合": "测试：当作拼不出"}, 1
    monkeypatch.setattr(A, "_search_pose", never)
    a = search(PLATES, box_problem(work=0))
    assert a.status == "stuck" and any("合计的搜索检查次数到了上限" in n for n in a.notes)


def test_adapter_plate_and_top_flange():
    """上法兰液压支撑装在 100 × 100 × 54 的安装座里（测试用尺寸）：安装位置是安装座上对孔系的 4 个孔（中心留给缸体），
    法兰 70 × 50 × 23 压在安装座上（缸体高 = 54 + 23），柱塞从 77 伸出；恢复时照样生成"""
    ws = el("hydraulic_work_support", 100, 100, 93, height_range_mm=(93, 105), adapter_thickness_mm=54,
            flange_length_mm=70, flange_width_mm=50, flange_thickness_mm=23, flange_mount="top", body_height_mm=77,
            plunger_diameter_mm=20)
    pos = next(p for p in ws["ports"] if p["id"] == "mount")["spec"]["positions_mm"]
    assert len(pos) == 4 and E.regenerate(ws) == ws
    prims = E.powered_parts(ws)
    assert [p["shape"] for p in prims] == ["box", "box", "cylinder"]
    adapter, flange, plunger = prims
    assert adapter["size_mm"] == [100, 100, 54] and flange["min_mm"][2] == 54 and flange["size_mm"] == [70, 50, 23]
    assert plunger["base_mm"][2] == 77 and plunger["length_mm"] == 16
    with pytest.raises(E.FixtureError, match="上法兰"):
        el("hydraulic_work_support", 100, 100, 93, height_range_mm=(93, 105), adapter_thickness_mm=50,
           flange_thickness_mm=23, flange_mount="top", body_height_mm=77)
    with pytest.raises(E.FixtureError, match="法兰不能比"):
        el("hydraulic_swing_clamp", 60, 60, 133, adapter_thickness_mm=20, flange_length_mm=70, flange_thickness_mm=22)
    one = el("hydraulic_swing_clamp", 60, 60, 133, adapter_thickness_mm=20, flange_length_mm=55, flange_width_mm=60,
             flange_thickness_mm=22, body_diameter_mm=45)
    assert len(next(p for p in one["ports"] if p["id"] == "mount")["spec"]["positions_mm"]) == 1
    assert E.regenerate(one) == one


def test_adjustable_contact_bolt_is_chosen_by_the_search():
    """压紧螺钉伸出 5–45 可调、压臂底面最低 120（测试用）、压紧行程 12：压紧点高 z 的伸出量让压臂底落在行程中段，
    即 b = 126 − z，夹到 [5, 45]；能压的高度 (120 − 45, 132 − 5] = (75, 127]"""
    adj = el("hydraulic_swing_clamp", 60, 60, 70, arm_length_range_mm=(40, 120), swing_angle_deg=90,
             swing_direction="cw", clamp_stroke_mm=12, operating_pressure_range_mpa=(5, 25), clamping_force_table=FORCE,
             swing_stroke_mm=10, body_diameter_mm=50, flange_thickness_mm=15, rod_diameter_mm=25, arm_width_mm=25,
             arm_thickness_mm=25, contact_bolt_diameter_mm=8, contact_bolt_length_range_mm=(5, 45), arm_bottom_height_mm=120)
    assert E.regenerate(adj) == adj
    assert elem_info(adj).clamp_h == pytest.approx((75.001, 127))
    a = search(PLATES, box_problem(work=0, stock_extra=(adj,)))
    assert a.status == "ok"
    for c in a.columns:
        if c.press:
            top = c.parts[-1]
            z_rel = c.press[2] - top.origin[2]
            b = top.elem.g("contact_bolt_length_mm")
            assert b == pytest.approx(min(max(126 - z_rel, 5), 45)) and 120 < z_rel + b <= 132
    assert any("压紧螺钉伸出" in s for s in a.steps)
    with pytest.raises(E.FixtureError, match="二选一"):
        el("hydraulic_swing_clamp", 60, 60, 70, contact_bolt_length_mm=10, contact_bolt_length_range_mm=(5, 45),
           arm_bottom_height_mm=120)


def test_adapter_holes_skip_the_center():
    """上法兰安装座 150 × 50，只用两侧 ±50 的孔（中心镗孔装缸体）"""
    ws = el("hydraulic_work_support", 150, 50, 93, height_range_mm=(93, 105), adapter_thickness_mm=54,
            adapter_holes_mm=[[-50, 0], [50, 0]], flange_length_mm=70, flange_width_mm=50, flange_thickness_mm=23,
            flange_mount="top", body_height_mm=77, plunger_diameter_mm=20)
    port = next(p for p in ws["ports"] if p["id"] == "mount")
    assert port["spec"]["positions_mm"] == [[0.0, 0.0], [100.0, 0.0]] and port["frame"]["origin_mm"][:2] == [-50.0, 0.0]
    assert E.regenerate(ws) == ws
    with pytest.raises(E.FixtureError, match="孔距的整数倍"):
        el("hydraulic_work_support", 150, 50, 93, height_range_mm=(93, 105), adapter_thickness_mm=54,
           adapter_holes_mm=[[-50, 0], [30, 0]], flange_thickness_mm=23, flange_mount="top", body_height_mm=77)
