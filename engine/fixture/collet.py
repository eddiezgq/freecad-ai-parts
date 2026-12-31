"""弹簧夹头抱外圆（chuck-C）、胀套心轴撑内孔（chuck-M）的直接模板（ADR-0260 S39，规则表 scheme-chuck）：三爪卡盘夹不了的细圆件、只能撑孔的套。

夹头、胀套都开三条槽，三段弧几乎包满一圈。三段的力一样大，只有厂家给的那么大，全靠摩擦挡刀；压坏核算沿圆周细分（crush.spread）。
坐标同 chuck：轴线是 z，z = 0 是夹头座（心轴法兰）的底面，直接放在机床工作台上。确定性，纯函数。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Mapping
from dataclasses import replace

from engine.fixture import assemble as A
from engine.fixture import chuck as CH
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import grip as G
from engine.fixture import matrices as M
from engine.fixture import scheme as S

_p = CH._p
SLIP = 0.1                       # 夹头、胀套松开时每边只多出 0.2–0.3 mm：比夹的圆柱粗（孔里比它细）0.1 mm 以上的就当装不进


def devices(comps: Mapping, inner: bool) -> list[Mapping]:
    """库里的弹簧夹头座、胀套心轴，力小的先"""
    key = "grip_internal_range_mm" if inner else "grip_external_range_mm"
    return sorted((c for c in comps.values() if c["params"]["element_kind"]["value"] == "chuck" and key in c["params"] and "jaw_width_mm" not in c["params"]), key=lambda c: (c["params"]["clamping_force_n"]["value"], c["id"]))


def _free(v: EC.View, firm, r0: float, r1: float, z0: float, z1: float) -> bool:
    """半径 r0–r1 的一圈、高 z0–z1 里没有零件：先隔 3 mm 一圈、一圈里隔 3 mm 一条竖线粗查，过了再按真实实体求交"""
    up, n = [v.m[2][k] for k in range(3)], max(1, math.ceil((r1 - r0) / 3.0))
    for i in range(n + 1):
        r = r0 + (r1 - r0) * i / n
        for j in range(max(8, math.ceil(2 * math.pi * r / 3.0))):
            a = 2 * math.pi * j / max(8, math.ceil(2 * math.pi * r / 3.0))
            if any(t1 > 0.05 and t0 < z1 - z0 - 0.05 for t0, t1 in CH._chords(v, firm, (r * math.cos(a), r * math.sin(a), z0), up)):
                return False
    return firm.overlap is None or firm.overlap(v.m, v.off, r0, r1, z0, z1) < 0.2


def _rests(v: EC.View, firm, degs, radii, z: float):
    for r in radii:
        q = [(r * math.cos(math.radians(d)), r * math.sin(math.radians(d)), z) for d in degs]
        if all(CH._skin(v, firm, p, (0.0, 0.0, 1.0)) for p in q):
            return q
    return None


def _hold(v: EC.View, firm, g: CH.Grip, inner: bool, lo: float, hi: float, radii, z: float, step: float):
    """转到哪个角度三段弧都贴着圆柱、三处都托得到：(角度, 托的三点, 每段的接触点)"""
    e = min(float(_p("edge_mm")), (hi - lo) / 4)
    zs, why = [lo + e, hi - e], "下端面托不到三处"
    for half, k in itertools.product(_p("arc_half_deg"), range(round(120 / step))):      # 有扁、有槽的：弧窄一点，只算真贴到的
        w = 2 * g.r * math.sin(math.radians(half))
        degs = [k * step + 120.0 * j for j in range(3)]
        rest = _rests(v, firm, degs, radii, z)
        if rest is None:
            continue
        touch = [CH._touch(v, firm, g, inner, d, zs, w, pie=CH.PIE) for d in degs]
        if all(t is not None for t in touch):
            return degs, rest, touch, w
        why = "圆柱面有缺口，三段弧都贴不上"
    return why


def _build(fid: str, v: EC.View, firm, g: CH.Grip, inner: bool, dev: Mapping, mk: EP.Made, got, lo: float, hi: float, kit: tuple, geom: list[str], steps: list[str], part: float = 1.0) -> S.Placement | str:
    degs, rest, touch, w = got
    q = {k: dev["params"][k]["value"] for k in ("height_mm", "length_mm", "clamping_force_n", "max_tightening_torque_nm")}
    high, wide = CH._covered(v, firm, g, inner, degs, lo, hi, w)
    if high * wide < 1.0:
        return "碰到的圆柱面太少"
    out, cid, jid = S.Placement(fid), dev["id"], mk.comp["id"]
    out.ok, out.plate, out.plate_comp, out.rotation, out.offset = True, cid, dict(dev), v.m, v.off
    out.part_boxes = [A.Box(*(tuple(f(b[j][k] for b in v.fb) for k in range(3)) for j, f in ((0, min), (1, max))))]
    out.designed[jid] = mk.comp
    name, R = "胀套心轴" if inner else "弹簧夹头座", q["length_mm"] / 2
    out.pieces = [S.Piece(name, cid, "chuck", "clamp", (), (0.0, 0.0, 0.0), 0, (A.Box((-R, -R, 0.0), (R, R, q["height_mm"])),), name, False, "固定在机床工作台上"),
                  S.Piece("胀套和挡环" if inner else "夹头和挡块", jid, "multi_clamp_block", "locate", (), (0.0, 0.0, kit[0][0][2]), 0, tuple(A.Box(*b) for b in kit), "胀套和挡环" if inner else "夹头和挡块", True, mk.why)]
    rows = [M.Row(f"{'挡环' if inner else '挡块'}{k + 1}", "support", "point", p, (0.0, 0.0, 1.0), jid, "multi_clamp_block") for k, p in enumerate(rest)]
    what = "胀套" if inner else "夹头"
    rows += [M.Row(f"{what}{k + 1}-{j + 1}", "locate" if k else "clamp", "point" if k else "clamp_point", p, n, jid if k else cid, "multi_clamp_block" if k else "chuck", bool(k) and j == 0, pushed=bool(k)) for k, t in enumerate(touch) for j, (p, n) in enumerate(t)]
    half = math.asin(min(w / 2 / g.r, 1.0))
    t = math.floor(10 * part * q["max_tightening_torque_nm"]) / 10
    if part < 1.0:
        geom = [*geom, f"只撑住胀套全长的 {part:.0%}，力矩也只许拧到最大的 {part:.0%}：{t:g} N·m"]
    out.straps[cid] = {"chuck": cid, "round": True, "torque": t, "max": t, "force_n": q["clamping_force_n"] / 3.0 * t / q["max_tightening_torque_nm"], "points": len(touch[0]),
                       "full": {"r": g.r, "arc_deg": round(2 * math.degrees(half) / CH.PIE, 3), "over": round(half / math.sin(half), 4), **({"inner": True} if inner else {})},
                       "bored": [{"where": what, "points": len(touch[0]), "r": g.r, "length": round(high, 3), "width": round(wide, 3), "inner": inner}]}
    out.system = G.system(v.geom, cid, out.pieces, rows, "装在座子上")
    out.axis = ((0.0, 0.0, rest[0][2]), (0.0, 0.0, 1.0))
    out.by_geometry, out.steps = geom, steps
    return out


def _collet(fid: str, v0: EC.View, g: CH.Grip, dev: Mapping, firm, step: float) -> S.Placement | str:
    low, top = min(b[0][2] for b in v0.fb), max(b[1][2] for b in v0.fb)
    more = any(b[1][2] > g.z1 + 0.1 for b in v0.fb)                  # 上面还有大头：和夹头端面留一点
    face = min(g.z1 - (_p("collet_gap_mm") if more else 0.0), top - _p("expose_mm"))
    lo = max(g.z0, face - _p("grip_max_mm"))
    if face - lo < _p("grip_min_mm"):
        return f"外圆 Ø{2 * g.r:.4g} 太短，夹头抱不住"
    if face - low > _p("collet_reach_mm"):
        return f"要插进夹头 {face - low:.4g} mm，太深"
    H = dev["params"]["height_mm"]["value"]
    d = (-g.c[0], -g.c[1], H - face)
    v, h = EC.moved(v0, d), replace(g, c=(0.0, 0.0), z0=g.z0 + d[2], z1=g.z1 + d[2])
    far = max(math.hypot(x, y) for b in v.fb for x in (b[0][0], b[1][0]) for y in (b[0][1], b[1][1]))
    if far > g.r + SLIP and not _free(v, firm, g.r + SLIP, min(far, dev["params"]["length_mm"]["value"] / 2 * math.sqrt(2)), low + d[2] - 1.0, H):
        return "夹头端面下面有比夹的圆柱粗的地方"
    got = _hold(v, firm, h, False, lo + d[2], H, [(g.r - 0.5) * q for q in (0.85, 0.7, 0.5, 0.95)], low + d[2], step)
    if isinstance(got, str):
        return got
    deep, r = face - low, math.hypot(*got[1][0][:2])
    mk = EP.collet_kit(2 * g.r, deep, max(g.r - 0.5, 1.0))
    kit = (((0.5 - g.r, 0.5 - g.r, H - deep - 10.0), (g.r - 0.5, g.r - 0.5, H - deep)), ((-50.0, -50.0, H - 53.0), (50.0, 50.0, H)))      # 挡块；夹头（总长 53 mm）
    return _build(fid, v, firm, h, False, dev, mk, got, lo + d[2], H, kit,
                  [f"弹簧夹头和外圆 Ø{2 * g.r:.4g}：抱住 {face - lo:.4g} mm 高，插进去 {deep:.4g} mm，下端面在半径 {r:.4g} mm 处顶住挡块；夹头端面下面没有更粗的地方（按真实形状每 3 mm 查过）"],
                  [f"夹头座 {dev['model']} 固定在机床工作台上，百分表找正夹头孔", f"换上 Ø{round(4 * g.r) / 2:g} 的光面夹头，装好挡块，顶面离夹头端面 {deep:.4g} mm",
                   "零件转成图上的方向插进夹头，下端面贴实挡块；要角度的先找正再夹", "扳手拧紧，力矩照单子上的表"])


def _mandrel(fid: str, v0: EC.View, g: CH.Grip, dev: Mapping, firm, step: float) -> S.Placement | str:
    q = {k: dev["params"][k]["value"] for k in ("height_mm", "grip_length_mm", "mandrel_protrusion_mm", "draw_bolt_head_height_mm", "stop_diameter_mm")}
    low, top = min(b[0][2] for b in v0.fb), max(b[1][2] for b in v0.fb)
    tall = min(g.z1, top - _p("expose_mm")) if g.z1 < top - 0.1 else top - _p("expose_mm")          # 孔上面收口的，心轴头不能顶到
    thick = max(_p("stop_min_mm"), q["mandrel_protrusion_mm"] - (tall - low))
    end = low + q["mandrel_protrusion_mm"] - thick                   # 心轴头的顶
    hi = min(g.z1, end - q["draw_bolt_head_height_mm"])
    lo = max(g.z0, end - q["draw_bolt_head_height_mm"] - q["grip_length_mm"], low)
    if hi - lo < _p("grip_min_mm"):
        return f"孔 Ø{2 * g.r:.4g} 太短，胀套撑不住（{dev['model']}）"
    d = (-g.c[0], -g.c[1], q["height_mm"] + thick - low)
    v, h = EC.moved(v0, d), replace(g, c=(0.0, 0.0), z0=g.z0 + d[2], z1=g.z1 + d[2])
    if not _free(v, firm, 0.0, g.r - SLIP, low + d[2], end + d[2] + 1.0):
        return "孔里有东西，心轴穿不进"
    if not _free(v, firm, 0.0, _p("key_free_mm"), end + d[2], top + d[2] + 1.0):
        return "孔上面不通，扳手够不到心轴的拉杆"
    wide = max(q["stop_diameter_mm"], 2 * g.r + 20.0)
    got = _hold(v, firm, h, True, lo + d[2], hi + d[2], [g.r + x for x in (4.0, 2.0, 7.0, 1.2)], low + d[2], step)
    if isinstance(got, str):
        return got
    mk = EP.mandrel_kit(2 * g.r, thick, wide)
    z = low + d[2]
    kit = (((-wide / 2, -wide / 2, z - thick), (wide / 2, wide / 2, z)), ((-g.r, -g.r, z), (g.r, g.r, end + d[2])))
    part = min(1.0, (hi - lo) / q["grip_length_mm"])              # 只撑住胀套的一段：力按长度打折，不让露着的一段多受力
    return _build(fid, v, firm, h, True, dev, mk, got, lo + d[2], hi + d[2], kit,
                  [f"胀套和孔 Ø{2 * g.r:.4g}：撑住 {hi - lo:.4g} mm 高，心轴头比零件顶面低 {top - end:.4g} mm，刀碰不到；孔里按真实形状每 3 mm 查过，没有东西挡着"],
                  [f"心轴 {dev['model']} 用法兰固定在机床工作台上，百分表找正", f"按孔 Ø{2 * g.r:.4g} 换上胀套，装好 {thick:.4g} mm 厚的挡环",
                   "零件转成图上的方向套上去，下端面贴实挡环；要角度的先找正再夹", "扳手从上面拧拉杆，力矩照单子上的表"], part)


def lays(v0: EC.View, fid: str, comps: Mapping, firm, why: list[str]) -> Iterator[S.Placement]:
    inner = fid == "chuck-M"
    key = "grip_internal_range_mm" if inner else "grip_external_range_mm"
    for g in CH.grips(v0, inner):
        fit = [c for c in devices(comps, inner) if c["params"][key]["value"][0] <= 2 * g.r <= c["params"][key]["value"][1]]
        if not fit:
            why.append(f"{'孔' if inner else '外圆'} Ø{2 * g.r:.4g} 不在库里{'胀套心轴' if inner else '弹簧夹头'}的范围里")
        for c in fit:
            got = (_mandrel if inner else _collet)(fid, v0, g, c, firm, _p("turn_step_deg"))
            if isinstance(got, str):
                why.append(got)
            else:
                yield got


__all__ = ["devices", "lays"]
