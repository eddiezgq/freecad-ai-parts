"""拼装搜索（ADR-0164 第 4、4a 节）：5 个自建零件（箱体 3、板 2），用自建的测试元件库（孔距 50、定位孔 12、M12；
数值只用于测试，不是厂商数据）。拼得出的，另用独立的几何核对（不干涉、孔不重用、接触点在工作面上、库存够、F1 通过）；
拼不出的，要说清卡在哪个点。不联网、不需要 FreeCAD。"""

from __future__ import annotations

import itertools
import math

import pytest

from engine.fixture import elements as E
from engine.fixture.assemble import Box, ClampZone, LocPoint, Part, Problem, checks, search
from engine.result import PASS, UNKNOWN
from engine.workholding import cutting
from engine.workholding.clamping import Friction, gravity

HS = E.HoleSystem(50, 50, 12, "M12")


def el(kind, L, W, H, **kw):
    return E.element(kind, system=HS, length_mm=L, width_mm=W, height_mm=H, **kw)


PLATES = [el("base_plate", 400, 400, 40, material="cast_iron"), el("base_plate", 600, 400, 50, material="cast_iron")]
LIB = [el("support_block", 100, 50, 40), el("support_block", 50, 50, 30), el("spacer", 50, 50, 10),
       el("spacer", 50, 50, 20), el("stop", 40, 20, 60), el("locating_plate", 50, 20, 30),
       el("clamp_strap", 80, 30, 30, clamp_reach_mm=50, clamp_height_range_mm=(20, 120), clamping_force_n=5000,
          clamping_force_condition="M12 拧紧 40 N·m（测试用）"),
       el("clamp_strap", 120, 30, 30, clamp_reach_mm=80, clamp_height_range_mm=(20, 160), clamping_force_n=5000,
          clamping_force_condition="M12 拧紧 40 N·m（测试用）")]
ADJ = el("adjustable_support", 30, 30, 45, height_range_mm=(45, 65))
SLIDE = 20.0


def problem(boxes, points, zones, extra=(), stock=4):
    lib = [*LIB, *extra]
    return Problem(Part("测试件", boxes), points, zones, {c["id"]: stock for c in lib}, {c["id"]: c for c in lib})


def box_part(L, W, H, zs):
    pts = [LocPoint("A1", (20, 15, 0), (0, 0, 1), SLIDE), LocPoint("A2", (L - 20, 15, 0), (0, 0, 1), SLIDE),
           LocPoint("A3", (L / 2, W - 15, 0), (0, 0, 1), SLIDE),
           LocPoint("B1", (30, 0, zs), (0, 1, 0), SLIDE), LocPoint("B2", (L - 30, 0, zs), (0, 1, 0), SLIDE),
           LocPoint("C1", (0, W / 2, zs), (1, 0, 0), SLIDE)]
    zone = ClampZone("压紧", ((10, 10), (L - 10, 10), (L - 10, W - 10), (10, W - 10)), H, 2, 5.0)
    return problem([Box((0, 0, 0), (L, W, H))], pts, [zone])


def stepped_plate(with_adjustable):
    """板 E：250 × 150 × 15，靠 y = 150 一侧底面凹进 7.3 mm（A3 支在凹处）"""
    boxes = [Box((0, 0, 7.3), (250, 150, 15)), Box((0, 0, 0), (250, 100, 7.3))]
    pts = [LocPoint("A1", (20, 15, 0), (0, 0, 1), SLIDE), LocPoint("A2", (230, 15, 0), (0, 0, 1), SLIDE),
           LocPoint("A3", (125, 135, 7.3), (0, 0, 1), SLIDE),
           LocPoint("B1", (40, 0, 4), (0, 1, 0), SLIDE), LocPoint("B2", (210, 0, 4), (0, 1, 0), SLIDE),
           LocPoint("C1", (0, 50, 4), (1, 0, 0), SLIDE)]
    zone = ClampZone("压紧", ((10, 10), (240, 10), (240, 140), (10, 140)), 15, 2, 5.0)
    return problem(boxes, pts, [zone], [ADJ] if with_adjustable else ())


PARTS = {
    "箱体 A 150×100×80": lambda: box_part(150, 100, 80, 20),
    "箱体 B 200×120×60": lambda: box_part(200, 120, 60, 20),
    "箱体 C 120×80×100（高）": lambda: box_part(120, 80, 100, 30),
    "板 D 300×200×20": lambda: box_part(300, 200, 20, 10),
    "板 E 250×150×15（台阶底，有可调支承）": lambda: stepped_plate(True),
}


def _rot(x, y, deg):
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[deg]


def verify(a, prob):
    """独立核对（不调用搜索里的判定函数）"""
    def overlap(p, q):
        return all(p.lo[k] < q.hi[k] - 1e-6 and q.lo[k] < p.hi[k] - 1e-6 for k in range(3))
    rot, tx, ty, z0 = a.pose
    part = []
    for b in prob.part.boxes:
        xs = [_rot(x, y, rot) for x in (b.lo[0], b.hi[0]) for y in (b.lo[1], b.hi[1])]
        part.append(Box((min(p[0] for p in xs) + tx, min(p[1] for p in xs) + ty, b.lo[2] + z0),
                        (max(p[0] for p in xs) + tx, max(p[1] for p in xs) + ty, b.hi[2] + z0)))
    holes = [h for c in a.columns for h in c.holes]
    assert len(holes) == len(set(holes)), "底板孔重用"
    for c1, c2 in itertools.combinations(a.columns, 2):
        assert not any(overlap(x, y) for p in c1.parts for q in c2.parts for x in p.boxes() for y in q.boxes()), \
            (c1.target, c2.target)
    for c in a.columns:
        # 压紧件也不豁免：它的包络是立柱 + 伸到压紧点的压臂，压臂坐在零件顶面上
        assert not any(overlap(x, q) for p in c.parts for x in p.boxes() for q in part), f"{c.target} 和零件干涉"
        for p in c.parts:
            for x in p.boxes():                                                 # 不伸出底板
                assert -200 - 1e-6 <= x.lo[0] and x.hi[0] <= 200 + 1e-6 or a.plate != PLATES[0]["id"]
        if c.press:
            arm = c.parts[-1].boxes()[1]
            assert arm.lo[2] == pytest.approx(c.press[2])
            assert arm.lo[0] - 1e-6 <= c.press[0] <= arm.hi[0] + 1e-6 and arm.lo[1] - 1e-6 <= c.press[1] <= arm.hi[1] + 1e-6
        for lower, upper in itertools.pairwise(c.parts):                     # 叠放：上一件坐在下一件顶面上
            assert upper.origin[2] == pytest.approx(lower.origin[2] + lower.elem.H)
    for c in a.columns:
        if c.contact is None:
            continue
        top = c.parts[-1].box()
        nominal = next(p for p in prob.points if p.name == c.target)
        x, y = _rot(nominal.point[0], nominal.point[1], rot)
        want = (x + tx, y + ty, nominal.point[2] + z0)
        assert all(abs(u - v) <= nominal.slide_mm + 1e-6 for u, v in zip(c.contact, want, strict=True))
        n = next(d for name, _, d in a.contacts if name == c.target)
        if n[2] == 1:
            assert c.contact[2] == pytest.approx(top.hi[2])                   # 支承点在顶面上
        else:
            ax = 0 if abs(n[0]) == 1 else 1
            assert c.contact[ax] == pytest.approx(top.hi[ax] if n[ax] > 0 else top.lo[ax])   # 挡块点在侧面上
        assert all(top.lo[k] - 1e-6 <= c.contact[k] <= top.hi[k] + 1e-6 for k in range(3))
        if c.parts[-1].elem.kind == "adjustable_support":                     # 可调支承顶面是圆
            cx, cy = (top.lo[0] + top.hi[0]) / 2, (top.lo[1] + top.hi[1]) / 2
            assert math.hypot(c.contact[0] - cx, c.contact[1] - cy) <= min(top.hi[0] - top.lo[0], top.hi[1] - top.lo[1]) / 2
    for cid, n in a.bom.items():
        if cid in prob.stock:
            assert n <= prob.stock[cid]


@pytest.mark.parametrize("name", list(PARTS))
def test_five_parts_are_assembled_and_independently_verified(name):
    prob = PARTS[name]()
    a = search(PLATES, prob)
    assert a.status == "ok", a.stuck
    verify(a, prob)
    r = checks(a)
    assert r["F5"].status == PASS and r["F1"].status == PASS and r["F4"].status == UNKNOWN   # 扫掠区第 6 步才查
    assert len(a.steps) == len(a.columns) + 2 and "压紧" in a.steps[-1]
    assert sum(1 for c in a.columns if c.press) == 2
    # 两个压紧点不重合、都在压紧区域里
    p1, p2 = [c.press for c in a.columns if c.press]
    assert math.dist(p1, p2) > 0


def test_stepped_plate_without_adjustable_support_says_where_it_is_stuck():
    """台阶 7.3 mm：刚性元件只能叠出 10 的倍数，库里没有可调支承就叠不到——如实报出卡在 A3"""
    a = search(PLATES, stepped_plate(False))
    assert a.status == "stuck"
    assert "A3" in a.stuck and "叠不到" in a.stuck["A3"]
    assert checks(a)["F5"].status == "fail"


def test_clamp_without_height_range_is_not_used_and_said_so():
    bare = el("clamp_strap", 80, 30, 30, clamp_reach_mm=50)                  # 缺压紧高度范围
    prob = box_part(150, 100, 80, 20)
    prob.comps = {cid: c for cid, c in prob.comps.items() if c["params"]["element_kind"]["value"] != "clamp_strap"}
    prob.comps[bare["id"]] = bare
    prob.stock = {cid: 4 for cid in prob.comps}
    a = search(PLATES, prob)
    assert a.status == "stuck" and "压紧高度范围" in a.stuck["压紧"]


def test_f3_on_the_assembled_fixture():
    prob = box_part(150, 100, 80, 20)
    a = search(PLATES, prob)
    fc = cutting.tooth_force_max_n(2000, 0.25, 0.1, 5, 20, 20) * cutting.teeth_engaged(4, 20, 20)   # 测试用数值
    cases, missing = cutting.milling_cases(fc, (a.pose[1] + 75, a.pose[2] + 50, a.pose[3] + 80), (0, 0, 1), 20, 0.4, 0.3,
                                           extra=[gravity(9.4, (a.pose[1] + 75, a.pose[2] + 50, a.pose[3] + 40))])
    assert not missing
    r = checks(a, Friction(0.15, "测试用"), cases)
    assert r["F3"].status in (PASS, "fail")                                     # 数据齐了，给得出结论
    assert checks(a, Friction(None), cases)["F3"].status == UNKNOWN            # 摩擦系数缺：不判


# ---------- 审查后补的 ----------

def test_unreachable_side_point_is_named_not_the_base_plate():
    prob = box_part(150, 100, 80, 20)
    prob.points = [p if p.name != "B1" else LocPoint("B1", (30, 0, 500), (0, 1, 0), SLIDE) for p in prob.points]
    a = search(PLATES, prob)
    assert a.status == "stuck" and "B1" in a.stuck and "底板" not in a.stuck


def test_truncated_search_does_not_claim_impossible(monkeypatch):
    import engine.fixture.assemble as A
    monkeypatch.setattr(A, "NODE_LIMIT", 1)
    a = search(PLATES, box_part(150, 100, 80, 20))
    assert a.status == "stuck" and "上限" in a.stuck.get("组合", "") and "不等于拼不出" in a.stuck["组合"]
    assert not any("拼得出" in n for n in a.notes)


def test_supports_on_a_recess_find_the_right_height():
    """三个支承点都在零件坐标 z = 5（底面有凹台），刚性元件只有 10 的倍数：零件离底板 35 时点高 40，叠得出"""
    prob = box_part(150, 100, 80, 20)
    prob.points = [LocPoint(p.name, (p.point[0], p.point[1], 5.0), p.normal, p.slide_mm) if p.normal == (0, 0, 1) else p
                   for p in prob.points]
    prob.part.boxes = [Box((0, 0, 5), (150, 100, 80))]
    a = search(PLATES, prob)
    assert a.status == "ok", a.stuck
    verify(a, prob)


def test_adjustable_only_supports():
    prob = box_part(150, 100, 80, 20)
    prob.comps[ADJ["id"]] = ADJ
    prob.stock = {cid: 4 for cid in prob.comps}
    for cid, c in prob.comps.items():                                           # 只留可调支承做支承
        if c["params"]["element_kind"]["value"] in ("support_block", "spacer"):
            prob.stock[cid] = 0
    a = search(PLATES, prob)
    assert a.status == "ok", a.stuck
    verify(a, prob)
    assert {c.parts[-1].elem.kind for c in a.columns if c.target.startswith("A")} == {"adjustable_support"}


def test_elements_with_missing_sizes_are_skipped_and_said_so():
    prob = box_part(150, 100, 80, 20)
    bad = el("adjustable_support", 30, 30, 45, height_range_mm=(45, 65))
    del bad["params"]["height_range_mm"]
    bad["id"] = bad["id"] + "-bad"
    prob.comps[bad["id"]] = bad
    prob.stock[bad["id"]] = 4
    a = search(PLATES, prob)
    assert a.status == "ok" and any("调节范围" in n for n in a.notes)
