"""ADR-0260 S18：端面加圆柱的模板——压板只压在壁上、正下方有支承，三种定法，三族元件。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import gapcause as G
from engine.fixture import scheme as S
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parents[1]


def _ring(r, z, up, n=48, c=(0.0, 0.0)):
    p = [[c[0] + r * math.cos(2 * math.pi * k / n), c[1] + r * math.sin(2 * math.pi * k / n), z] for k in range(n)]
    return p if up else p[::-1]


def _cup(R=60.0, ri=50.0, h=100.0, floor=10.0, c=(0.0, 0.0), z=0.0, roof=False):
    """竖放的杯子：外圆 R、内腔 ri，底厚 floor，口朝上；roof：上面也封死（厚 floor）"""
    A2 = math.pi * R * R
    pl = lambda n, zz, r, holes, a: {"surface": "plane", "normal": [0, 0, n], "point": [c[0], c[1], zz], "center": [c[0], c[1], zz], "area_mm2": a, "outline": _ring(r, zz, n > 0, c=c), "holes": holes}
    cy = lambda r, z0, z1, inner: {"surface": "cylinder", "axis_point": [c[0], c[1], z0], "axis_dir": [0, 0, 1], "radius_mm": r, "inner": inner, "center": [c[0], c[1], (z0 + z1) / 2],
                                   "area_mm2": 2 * math.pi * r * (z1 - z0), "bbox_mm": [[c[0] - r, c[1] - r, z0], [c[0] + r, c[1] + r, z1]]}
    top = z + h
    fs = [cy(R, z, top, False), pl(-1, z, R, [], A2), cy(ri, z + floor, top - floor if roof else top, True), pl(1, z + floor, ri, [], math.pi * ri * ri)]
    fs += [pl(1, top, R, [], A2), pl(-1, top - floor, ri, [], 1.0)] if roof else [pl(1, top, R, [_ring(ri, top, False, c=c)], A2 - math.pi * ri * ri)]
    return fs


def _geom(faces):
    for i, f in enumerate(faces):
        f["index"] = i
    pts = [p for f in faces for p in (f.get("outline") or f.get("bbox_mm"))]
    lo, hi = [min(p[k] for p in pts) for k in range(3)], [max(p[k] for p in pts) for k in range(3)]
    return {"faces": faces, "bbox_mm": [lo, hi], "obb": {"size_mm": sorted((b - a for a, b in zip(lo, hi, strict=True)), reverse=True)}, "cover": {"boxes": [[lo, hi]]}}


@pytest.fixture(scope="module")
def kit():
    cfg = AU.settings()
    rp, rc = J.real_library()
    _, stock, comps, cands = J.library("real", cfg["libraries"]["real"], rp, rc)
    return rp, stock, comps, cands


def _place(fid, g, kit, **kw):
    rp, stock, comps, cands = kit
    return EC.place(fid, g, DR.first_plates(g, rp), comps, stock, cands, series=True, **kw)


# ---------------------------------------------------------------- 压在壁上、下面是实体
def test_column_is_solid_only_through_the_wall():
    v = EC.view(_geom(_cup(roof=True)), (0, 0, -1.0))
    e = v.ends[0]
    assert (e.R, e.ri, e.ring) == pytest.approx((60.0, 50.0, 55.0))
    assert EC.column(v, (55.0, 0.0), e, 3.0)[1] == 100.0          # 壁的中间
    assert EC.column(v, (0.0, 0.0), e, 3.0) is None               # 压在空腔上
    assert EC.column(v, (48.0, 0.0), e, 3.0) is None              # 盖板边上，下面是空腔
    assert EC.column(v, (51.0, 0.0), e, 3.0) is None              # 离内壁不到 3 mm


def test_unknown_surface_over_the_point_counts_as_hollow():
    fs = _cup(roof=True)
    fs.append({"surface": "other", "center": [55, 0, 50], "area_mm2": 1.0, "bbox_mm": [[50, -5, 40], [60, 5, 60]]})
    v = EC.view(_geom(fs), (0, 0, -1.0))
    assert EC.column(v, (55.0, 0.0), v.ends[0], 3.0) is None and EC.column(v, (-55.0, 0.0), v.ends[0], 3.0) is not None


def test_old_geometry_without_face_bounds_is_not_judged(kit):
    g = _geom(_cup())
    del g["faces"][0]["bbox_mm"]
    p = _place("endcyl-V", g, kit)
    assert not p.ok and p.why == [EC.NEED]


# ---------------------------------------------------------------- 放件
def _check(p, v_ok=True):
    sup = [r for r in p.system.rows if r.role == "support"]
    cl = [r for r in p.system.rows if r.role == "clamp"]
    assert len(sup) == len(cl) == 3
    for c in cl:                                            # 每块压板正对一个支承
        assert min(math.dist(c.point[:2], s.point[:2]) for s in sup) < 1e-6
    assert not p.clashes and p.plate_comp["id"] == p.plate and F.is_drilled(p.plate_comp)
    assert not EC.clashes(None, p.pieces, p.plate_comp)


def test_revolved_cup_uses_an_upright_vee(kit):
    p = _place("endcyl-V", _geom(_cup(roof=True)), kit)
    assert p.ok, p.why
    _check(p)
    vee = [r for r in p.system.rows if r.kind == "v_block"]
    c = p.axis[0]
    assert len(vee) == 2 and all(math.isclose(math.dist(r.point[:2], c[:2]), 60.0, abs_tol=1e-6) for r in vee)      # 接触点在外圆上
    assert all(r.normal[0] * (c[0] - r.point[0]) + r.normal[1] * (c[1] - r.point[1]) > 0 for r in vee)              # 推向轴线
    assert abs(sum(a * b for a, b in zip(vee[0].normal, vee[1].normal, strict=True))) < 1e-9                        # 90°


def test_two_ended_part_gets_vee_stop_and_uneven_supports(kit):
    g = _geom(_cup(roof=True) + _cup(R=45.0, ri=37.0, c=(300.0, 0.0), z=10.0, roof=True))
    p = _place("endcyl-VS", g, kit)
    assert p.ok, p.why
    _check(p)
    zs = sorted({round(r.point[2], 3) for r in p.system.rows if r.role == "support"})
    assert len(zs) == 2 and math.isclose(zs[1] - zs[0], 10.0)                                                       # 两头端面差 10 mm
    from engine.fixture import matrices as M
    assert M.locating(p.system, M.scheme_family("endcyl-VS")).result.status == "pass"


def test_vee_alone_is_refused_when_the_part_is_not_revolved(kit):
    g = _geom(_cup(roof=True) + _cup(R=45.0, ri=37.0, c=(300.0, 0.0), z=0.0, roof=True))
    assert not _place("endcyl-V", g, kit).ok


def test_best_hold_wins(kit):
    g = _geom(_cup(roof=True) + _cup(R=45.0, ri=37.0, c=(300.0, 0.0), z=10.0, roof=True))
    seen = []

    def hold(q):
        seen.append(len(seen) + 1.0)
        return seen[-1]
    p = _place("endcyl-VS", g, kit, hold=hold)
    assert p.ok and len(seen) > 1 and "取示意载荷下夹得住倍数最大的一种" in p.notes[-1]


def test_vee_and_stop_need_a_real_surface(kit):
    """审查发现：外圆中间断开一段（槽、开口），接触点正好落在断开的地方，不能算靠住了"""
    v = EC.view(_geom(_cup(roof=True)), (0, 0, -1.0))
    e = v.ends[0]
    assert EC._touches(v, e, (1.0, 0.0), 30.0)
    fs = _cup(roof=True)
    lo, hi = json.loads(json.dumps(fs[0])), json.loads(json.dumps(fs[0]))
    lo["bbox_mm"][1][2], hi["bbox_mm"][0][2] = 8.0, 92.0                      # 只剩上下两圈
    v = EC.view(_geom([lo, *fs[1:], hi]), (0, 0, -1.0))
    assert not EC._touches(v, v.ends[0], (1.0, 0.0), 30.0)
    assert not _place("endcyl-V", _geom([lo, *fs[1:], hi]), kit).ok
    fs = _cup(roof=True)
    fs.append({"surface": "cylinder", "axis_point": [60, 0, 30], "axis_dir": [1, 0, 0], "radius_mm": 8.0, "inner": True, "center": [55, 0, 30], "area_mm2": 9.0, "bbox_mm": [[50, -8, 22], [60, 8, 38]]})
    v = EC.view(_geom(fs), (0, 0, -1.0))
    assert not EC._touches(v, v.ends[0], (1.0, 0.0), 30.0) and EC._touches(v, v.ends[0], (-1.0, 0.0), 30.0)        # 侧面有个孔


def test_part_must_drop_in_from_above():
    from engine.fixture import assemble as A
    v = EC.moved(EC.view(_geom(_cup() + _cup(R=80.0, ri=70.0, h=10.0, floor=4.0)), (0, 0, -1.0)), (0.0, 0.0, 10.0))      # 下面有一圈法兰
    assert not EC._loads(v, [A.Box((65.0, -10.0, 40.0), (100.0, 10.0, 60.0))])       # 件在法兰上方：挡住
    assert EC._loads(v, [A.Box((85.0, -10.0, 0.0), (120.0, 10.0, 60.0))])            # 在法兰外面


def test_support_must_rest_on_something(kit):
    p = _place("endcyl-V", _geom(_cup(roof=True)), kit)
    assert EC.floating(p) == []
    from dataclasses import replace
    p.system.rows[0] = replace(p.system.rows[0], point=(*p.system.rows[0].point[:2], p.system.rows[0].point[2] + 10.0))
    assert len(EC.floating(p)) == 1 and "悬空" in EC.floating(p)[0]


# ---------------------------------------------------------------- 三族元件
def test_made_elements_follow_the_format_and_rules(kit):
    from tests.test_schema import _validator
    plate = DR.first_plates(_geom(_cup()), kit[0])[0]
    vm, u = EP.v_upright(119.0, 10.0, 40.0, plate)
    dm, d = EP.step_disc(118.0, 80.0, 130.0, (90, 225, 315), (62.0, 6.0), plate)
    for mk in (vm, dm, EP.rest_post(20.0, plate)):
        assert not list(_validator("component.schema.json").iter_errors(mk.comp)), mk.why
    assert u.h > 119.0 / (2 * math.sqrt(2)) + 4.9 and u.L == u.h + u.e and u.H == 55.0
    assert d.h1 == 20.0 and d.spigot == 8.0 and all(math.hypot(*q) + 10.0 <= 59.0 for q in d.screws)
    assert EP.step_disc(39.0, 80.0, 75.0, (0, 120, 240), (28.0, 18.0), plate)[0].comp is None                       # 孔太小
    assert EP.rest_post(5.0, plate).comp is None and EP.rest_post(500.0, plate).comp is None
    std = next(p for p in kit[0] if not F.is_drilled(p))
    assert EP.v_upright(119.0, 10.0, 40.0, std)[0].comp is None                                                     # 只装按零件开孔的底板


# ---------------------------------------------------------------- 送件结果
@pytest.mark.parametrize("rid", ["arm_upper", "arm_fore", "arm_base"])
def test_arm_shells_hold_with_library_or_made_elements_only(rid):
    d = ROOT / "examples/fixtures/intake" / rid
    rec, auto = (json.loads((d / f"{n}.json").read_text(encoding="utf-8")) for n in ("intake", "auto"))
    run = auto["runs"]["real"]
    # S23 加算压不压得坏：夹得住、装得出来都没变，只是压点离壁边太近，会压坏
    assert rec["verdict"] == "crushed" and [g["kind"] for g in rec["gaps"]] == ["part_crushed"] and run["items"]["夹得住"]["label"] == "示意通过"
    assert not run["drill"].get("depends") and not run["drill"]["bad"]
    sup = [r["point"] for r in run["system"]["rows"] if r["role"] == "support"]
    for r in run["system"]["rows"]:
        if r["role"] == "clamp":
            assert min(math.dist(r["point"][:2], s[:2]) for s in sup) < 1e-3
    assert run["system"]["locating"]["status"] == "pass"


def test_base_says_how_high_the_load_was():
    """底座最高处不是平面：载荷放在 119.5 mm，零件高到 257.5 mm，资料页要写明"""
    from tools.fixture_m1 import sheet as SH
    auto = json.loads((ROOT / "examples/fixtures/intake/arm_base/auto.json").read_text(encoding="utf-8"))
    assert any("119.5" in m and "257.5" in m for m in SH.higher(auto))


def test_template_reason_is_the_one_reported():
    got = G.causes({}, said=["首选定位方式“无”现有拼装器还不会拼", G.ENDS + "壁上找不到上下一路是实体的压紧点"])
    assert [g["kind"] for g in got] == ["no_support_place"] and "need" not in got[0]
    got = G.causes({}, said=["首选定位方式“无”现有拼装器还不会拼", G.ENDS + "没有认出轴线竖直、下端是平端面的外圆"])          # 零件没有外圆：说原来的原因
    assert [g["kind"] for g in got] == ["no_locating"] and "拼装器" in got[0]["text"]


def test_scheme_module_still_rejects_unknown_family():
    with pytest.raises(ValueError):
        S.run("nothing-X", {}, {}, [], {}, {}, None, 3.0, {})


def test_schema_accepts_the_new_modes():
    sch = json.loads((ROOT / "schema/fixture-scheme-record.schema.json").read_text(encoding="utf-8"))
    for rid in ("arm_upper", "arm_fore", "arm_base"):
        assert not list(Draft202012Validator(sch).iter_errors(json.loads((ROOT / f"examples/fixtures/schemes/{rid}.json").read_text(encoding="utf-8"))))
