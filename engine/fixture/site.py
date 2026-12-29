"""压点选在厚实处的方案模板（ADR-0260 S24，规则表 scheme-site）：底面放平，支承和压板分开选——支承只要底面平、围得住重心；
压板只放在其中几个支承的正上方，压点到支承一路是实体、短柱应力低。水平方向用两个销，没有合用的孔就用三根侧定位柱。

摆件、压板、查碰撞用 endcyl 的同一套，找孔、插销用 pins 的，找底面、侧面用 flat4 的。确定性，纯函数；零件里实不实由调用方给的函数回答。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from engine.fixture import assemble as A
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import flat4 as F4
from engine.fixture import holes as HO
from engine.fixture import matrices as M
from engine.fixture import pins as PN
from engine.fixture import scheme as S

SIDE_MORE = 6                                    # 凑现成的孔时，侧定位柱多比几倍的立法
WALL_FRACS = (0.5, 0.1, 0.9, 0.25, 0.75)         # 每块侧面上试哪几处
NO_WAY = {"pins": "最低的平面上没有两个能插销的孔", "sides": "没有两个互相垂直的侧面能靠定位柱", "outline": "外形上找不到三处能把零件定死的靠点", "round": "没有能靠两根柱的外圆，或者不是绕它的回转件", "turned": "没有能靠两根柱的外圆，或者最大的外圆不是零件的外形", "nest": "外形上找不到三处能把零件定死的靠点，或者托板的销和螺钉挤在一起"}
WORDS = ("零件底面朝下，落到支承上，靠好定位件", "压在支承的正上方")

table = M.site_table


def _p(name: str) -> float:
    return float(table()["params"][name]["value"])


def levels(v: EC.View, top: float) -> list[EC.End]:
    """朝下的水平面按高度分层，最低的先；高过 top 的支承柱够不着，不要"""
    by: dict[float, list[int]] = {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "plane" and v.up(i) < -1 + 1e-6 and v.z(i) <= top + 1e-6 and v.z(i) >= v.ends[0].z - 1e-6:
            by.setdefault(round(v.z(i), 2), []).append(i)
    out = []
    for z, idx in sorted(by.items()):
        lo, hi = F4._span(v.fb, idx)
        out.append(EC.End(((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2), 0.0, 0.0, v.z(idx[0]), tuple(idx), (), (z, z)))
    return out


def _lattice(lo: float, hi: float, at: float) -> list[float]:
    """范围里和 at 差整数格的位置"""
    a, b = math.ceil((lo - at) / EP.GRID - 1e-9), math.floor((hi - at) / EP.GRID + 1e-9)
    return [round(at + k * EP.GRID, 6) for k in range(a, b + 1)]


def _grid(v: EC.View, e: EC.End, phase=None) -> list[tuple[float, float]]:
    """底面范围里的格点，对称排。phase：孔位格的一个点，给了就只取落在这张格上的（ADR-0260 S31）"""
    lo, hi = F4._span(v.fb, e.faces)
    if phase is not None:
        return list(itertools.product(_lattice(lo[0], hi[0], phase[0]), _lattice(lo[1], hi[1], phase[1])))
    g = max(_p("grid_min_mm"), max(hi[0] - lo[0], hi[1] - lo[1]) / _p("grid_div"))
    n = [int((hi[k] - lo[k]) / g) for k in (0, 1)]
    return [(e.c[0] + (i - n[0] / 2) * g, e.c[1] + (j - n[1] / 2) * g) for i, j in itertools.product(range(n[0] + 1), range(n[1] + 1))]


def _rings(v: EC.View, e: EC.End) -> list[tuple[float, float]]:
    """筒壁正中间的一圈点：壁薄的时候，方格子落不到壁上"""
    fs, by, out = v.geom["faces"], {}, []
    for i, f in enumerate(fs):
        if f["surface"] == "cylinder" and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6 and v.fb[i][1][2] > e.z + 1.0:
            a = S._rot(v.m, f["axis_point"])
            by.setdefault((round(a[0] + v.off[0], 2), round(a[1] + v.off[1], 2)), []).append((f["radius_mm"], bool(f.get("inner"))))
    for c, q in by.items():
        for R in {r for r, inner in q if not inner}:
            if ri := max((r for r, inner in q if inner and r < R), default=0.0):
                m = (R + ri) / 2
                out += [(c[0] + m * math.cos(math.radians(g)), c[1] + m * math.sin(math.radians(g))) for g in range(0, 360, 15)]
    return out


def rests(v: EC.View, e: EC.End, r: float, phase=None) -> list[tuple[float, float, float]]:
    """这一层上能放支承的点 (x, y, 高)：离底面的边、孔至少 r；筒壁正中间的放宽到压点的边距"""
    on = lambda p, m: any(S._inside(p, v.poly(i), m - EC.CHORD_MM) for i in e.faces)
    return [(*p, e.z) for p in (_rings(v, e) if phase is None else ()) if on(p, min(r, _p("edge_min_mm")))] + [(*p, e.z) for p in _grid(v, e, phase) if on(p, r)]


def presses(v: EC.View, e: EC.End, pts: Sequence[tuple], edge: float, firm) -> list[tuple]:
    """支承点里正上方能压的：[(x, y, 压紧面高, 压紧面号, 短柱应力/单位力, 支承高)]，应力低的先。短柱没有一路实体的不要"""
    out = []
    for p in pts:
        top = firm.column(v, p[:2], e, edge)
        if top is None:
            continue
        q = (*p[:2], top[1], top[0])
        s = firm.stress(v, q, e.z)
        if math.isfinite(s):
            out.append((*q, s, e.z))
    out.sort(key=lambda q: (round(q[4], 6), q[2], q[0], q[1]))
    return out


def _few(pts: Sequence[tuple], n: int) -> list[tuple]:
    """散开取 n 个（四角先）"""
    return PN._spread(list(pts), n)


def _some(pts: Sequence[tuple], n: int, near: HO.Near | None) -> list[tuple]:
    """取 n 个：落在现成孔上的先（最多一半），别的散开取"""
    if near is None:
        return _few(pts, n)
    on = [p for p in pts if near.hit(p)]
    on = _few(on, max(1, n // 2)) if on else []
    return [*on, *_few([p for p in pts if p not in on], n - len(on))]


def _nearest(v: EC.View, hows: Sequence, lv, D: float, d: int, k: int, nest: bool, cache_: dict) -> list:
    """几种定法各找一种最凑得上现成孔的摆法，凑得多的先，留 side_try 种；都凑不上的照原来的次序"""
    box = (*(min(b[0][q] for b in v.fb) for q in (0, 1)), *(max(b[1][q] for b in v.fb) for q in (0, 1)))
    out, on = [], {}
    for i, how in enumerate(hows):
        ph = _phase(how)
        key = tuple(round((q / EP.GRID) % 1.0, 5) % 1.0 for q in ph)
        if key not in on:
            r0 = _p("nest_in_mm") if nest else min(D / 2, _p("rest_in_mm" if d > 8 else "rest_in_small_mm"))
            on[key] = [q for e, _r in lv for q in rests(v, e, r0, ph)]
        near = HO.pose(_at(how), on[key], box, EP.PLATES, d, k)
        cache_[("near", id(how))] = near
        out.append((-(near.score if near else 0.0), i, how))
    cache_["hows"] = [*cache_.get("hows", []), hows]                 # 用 id 当键：留着不让回收
    n = int(_p("side_try"))
    top = [h for _s, _i, h in sorted(out, key=lambda q: q[:2])][:n]
    return [*top, *(h for h in hows[:n // 2] if not any(h is t for t in top))]                  # 凑得多的先，再带上原来排在前面的（柱离得开、稳）


def _probe(v: EC.View, e: EC.End, pts: Sequence[tuple], n: int) -> list[tuple]:
    """先查哪些点：筒壁上的全查，别的散开取 n 个"""
    ring = {p for p in _rings(v, e)}
    return [p for p in pts if p[:2] in ring] + _few([p for p in pts if p[:2] not in ring], n)


def strapped(v: EC.View, good: Sequence[tuple], n: int, pool, plate, pl, cache_: dict, known: dict, near: HO.Near | None = None) -> tuple[list[tuple], str | None]:
    """散开的压点里，单独一块压板真的放得下的，最多 n 个。放不放得下和别的压点无关，先逐点查清，不用等拼整套才发现。known：查过的"""
    c, out, why = v.ends[0].c, [], None
    for q in _some(good, int(_p("strap_probe")), near):
        if q[:2] not in known:
            r = math.dist(q[:2], c) or 1.0
            o = ((q[0] - c[0]) / r, (q[1] - c[1]) / r)
            for lift in (0.0, *_lifts(v, q, plate)):
                got = EC._straps(EC.Try(), v, [(q[0], q[1], q[2] + lift, None if lift else q[3], o)], pool, plate, pl, cache_)
                known[q[:2]] = got if isinstance(got, str) else lift
                if not isinstance(got, str):
                    break
        if isinstance(known[q[:2]], str):
            why = known[q[:2]]
        else:
            out.append((*q, known[q[:2]]))
            if len(out) == n:
                break
    return out, why


def _lifts(v: EC.View, q: Sequence[float], plate) -> list[float]:
    """矮压板伸不进来时，用多长的加长压脚：周围比压点高的各个台阶，压板架到它上面。压脚自己要放得进"""
    d = F._plate_thread(plate)[2]
    D = EP._ceil5(1.5 * d)
    if not S._inside(q[:2], v.poly(q[3]), D / 2 - EC.CHORD_MM):
        return []
    tops = sorted({float(EP._ceil5(b[1][2] - q[2] + 1.0)) for b in v.fb if b[1][2] > q[2] + 1.0})
    out = []
    for h in tops:
        h = max(h, 10.0)
        if h > EP.FOOT_L_MAX_D * D or EC._hits(v, A.Box((q[0] - D / 2, q[1] - D / 2, q[2] + 0.5), (q[0] + D / 2, q[1] + D / 2, q[2] + h))):
            break
        if not out or h - out[-1] >= _p("lift_step_mm"):
            out.append(h)
    if tops and tops[-1] <= EP.FOOT_L_MAX_D * D and out and out[-1] < tops[-1]:
        out.append(tops[-1])
    return out


def walls(v: EC.View) -> list[dict]:
    """能靠定位柱的竖直侧面：法向沿坐标轴，同一平面上断开的几块合起来算一面。在零件最外边的先，长的先"""
    by: dict[tuple, list[int]] = {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] == "plane":
            n = S._rot(v.m, f["normal"])
            for ax in (0, 1):
                if abs(abs(n[ax]) - 1) < 1e-6:
                    by.setdefault((ax, round(n[ax]), round(v.fb[i][0][ax], 2)), []).append(i)
    out = []
    for (ax, s, _at), idx in by.items():
        lo, hi = F4._span(v.fb, idx)
        far = (max if s > 0 else min)(b[s > 0][ax] for b in v.fb)
        out.append({"faces": idx, "ax": ax, "s": s, "at": v.fb[idx[0]][0][ax], "lo": lo, "hi": hi, "len": hi[1 - ax] - lo[1 - ax], "out": abs(lo[ax] - far) < EC.ON_MM})
    return sorted(out, key=lambda q: (not q["out"], -round(q["len"], 3), q["ax"], q["s"], q["at"]))[:int(_p("wall_max"))]


def sides(v: EC.View, plate, pl) -> list[EC.Try]:
    """三根侧定位柱怎么立：一个侧面两根、另一个侧面一根，立得下的几种，长的侧面、离得开的先"""
    fs, out, d = walls(v), [], F._plate_thread(plate)[2]
    ok: dict[int, list[float]] = {}

    def good(s: Mapping) -> list[float]:
        """这个侧面上立得下柱的横向位置：每一块取中间和靠两头的几处"""
        if id(s) not in ok:
            o = 1 - s["ax"]
            at = sorted({round(v.fb[i][0][o] + f * (v.fb[i][1][o] - v.fb[i][0][o]), 3) for i in s["faces"] for f in WALL_FRACS})
            ok[id(s)] = [w for w in at if _post(EC.Try(), v, s, w, "", plate, pl)]
        return ok[id(s)]
    for two, one in ((a, b) for a in fs for b in fs if a["ax"] != b["ax"]):
        g2, g1 = good(two), good(one)
        if EP.GRID and g2 and g1:                          # 三根柱同在一张格上：一面的柱沿面挪到和另一面的柱差整数格的地方
            c2, c1 = (_axis(v, s, g[0], plate, pl) for s, g in ((two, g2), (one, g1)))
            g2, g1 = ([w for w in _lattice(s["lo"][1 - s["ax"]], s["hi"][1 - s["ax"]], c) if _post(EC.Try(), v, s, w, "", plate, pl)] for s, c in ((two, c1), (one, c2)))
        ends = sorted(((a, b) for a, b in itertools.combinations(g2, 2) if b - a >= max(2 * d + _p("support_gap_min_mm"), _p("spread_min_frac") * two["len"])), key=lambda q: (q[0] - q[1], q[0]))
        mid = (one["lo"][1 - one["ax"]] + one["hi"][1 - one["ax"]]) / 2
        for (a, b), c in itertools.product(ends[:1] if not EP.PLATES else ends[:SIDE_MORE], sorted(g1, key=lambda q: (round(abs(q - mid), 3), q))):
            t = EC.Try()
            for k, (s, w) in enumerate(((two, a), (two, b), (one, c))):
                _post(t, v, s, w, f"侧定位柱{k + 1}", plate, pl)
            if all(math.dist(p.origin[:2], q.origin[:2]) >= 2 * d + _p("support_gap_min_mm") for p, q in itertools.combinations(t.pieces, 2)):
                out.append(t)
                if not EP.PLATES or len(out) >= SIDE_MORE * _p("side_try"):
                    break
        if len(out) >= _p("side_try") * (SIDE_MORE if EP.PLATES else 1):
            break
    return out


def _axis(v: EC.View, side: Mapping, w: float, plate, pl) -> float:
    """靠在这个侧面上的柱，轴线离侧面那个方向在哪"""
    t = EC.Try()
    _post(t, v, side, w, "", plate, pl)
    return t.pieces[0].origin[side["ax"]]


def _at(how) -> list[tuple[float, float]]:
    """定位件的孔在哪"""
    return [(h.x, h.y) for h in how] if not isinstance(how, EC.Try) else [p.origin[:2] for p in how.pieces]


def _phase(how) -> tuple[float, float] | None:
    """定位件定下的孔位格：过头一个定位件的孔"""
    if not EP.GRID:
        return None
    return (how[0].x, how[0].y) if not isinstance(how, EC.Try) else how.pieces[0].origin[:2]


def _post(t: EC.Try, v: EC.View, side: Mapping, w: float, name: str, plate, pl) -> bool:
    ax, o = side["ax"], 1 - side["ax"]
    top = EP.SIDE_H_MAX_D * EP._ceil5(2.0 * F._plate_thread(plate)[2]) - EP.SIDE_OVER_MM
    zs = []
    for i in side["faces"]:
        z0, h = v.fb[i][0][2], v.fb[i][1][2] - v.fb[i][0][2]
        if v.fb[i][0][o] < w < v.fb[i][1][o] and z0 < top:
            poly = S._face_poly(v.geom, i, v.m, v.off, ax)
            zs += [z for k in range(1, 40) if (z := z0 + h * k / 40) <= top and S._inside((w, z), poly, min(_p("side_edge_mm"), 0.3 * h))]
    if not zs:
        return False
    z = zs[len(zs) // 2]                                    # 能碰的一段的中间
    upto = max(v.fb[i][1][2] for i in side["faces"] if v.fb[i][0][o] < w < v.fb[i][1][o])
    z = EP.touch(zs, upto, z)
    mk, D, H = EP.side_post(z, plate, upto)
    if mk.comp is None:
        return False
    c, at, n = [0.0, 0.0], [0.0, 0.0, z], [0.0, 0.0, 0.0]
    c[ax], c[o] = side["at"] + side["s"] * D / 2, w
    at[ax], at[o], n[ax] = side["at"], w, -float(side["s"])
    boxes = EC._round_boxes(c[0], c[1], D / 2, 0.0, H)
    if any(EC._hits(v, b) for b in boxes) or not EC._loads(v, boxes):
        return False
    cid = mk.comp["id"]
    t.made[cid] = mk.comp
    t.pieces.append(S.Piece(name, cid, "stop", "locate", (EC._cell(pl, *c),), (c[0], c[1], 0.0), 0, boxes, name, True, mk.why))
    t.rows.append(M.Row(name, "locate", M.contact_of("stop"), tuple(at), tuple(n), cid, "stop", True, True))
    t.steps.append(f"{name} {S.short(cid)}（要做）：定位段插进底板的定位孔，拧紧，零件侧面靠在它的外圆上")
    return True


def _spots(v: EC.View, plate, firm, nest: bool = False) -> list[tuple]:
    """外形上能立定位柱的地方：竖直的平面（朝哪边都行）和外圆。[(接触点, 朝零件里面的方向, 柱心, 柱, 高, 面号)]。nest：托板上的销，不是立在底板上的柱"""
    d = F._plate_thread(plate)[2]
    top, cand = EP.SIDE_H_MAX_D * EP._ceil5(2.0 * d) - EP.SIDE_OVER_MM, []
    for i, f in enumerate(v.geom["faces"]):
        z0, z1 = v.fb[i][0][2], min(v.fb[i][1][2], top)
        if z1 - z0 < 1.0:
            continue
        z = (z0 + z1) / 2 if nest else EP.touch([z0 + (z1 - z0) * k / 20 for k in range(1, 20)], v.fb[i][1][2], (z0 + z1) / 2)
        if f["surface"] == "plane":
            n = S._rot(v.m, f["normal"])
            if abs(n[2]) > 1e-6:
                continue
            u = (-n[1], n[0])
            pts = [[a + b for a, b in zip(S._rot(v.m, p), v.off, strict=True)] for p in f["outline"]]
            ws = [p[0] * u[0] + p[1] * u[1] for p in pts]
            h = pts[0][0] * n[0] + pts[0][1] * n[1]
            cand += [((h * n[0] + w * u[0], h * n[1] + w * u[1], z), (n[0], n[1]), i) for q in WALL_FRACS for w in [min(ws) + q * (max(ws) - min(ws))]]
        elif f["surface"] == "cylinder" and not f.get("inner") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a, r = S._rot(v.m, f["axis_point"]), f["radius_mm"]
            for g in range(0, 360, 15):
                n = (math.cos(math.radians(g)), math.sin(math.radians(g)))
                p = (a[0] + v.off[0] + r * n[0], a[1] + v.off[1] + r * n[1], z)
                if all(v.fb[i][0][k] - 0.01 <= p[k] <= v.fb[i][1][k] + 0.01 for k in (0, 1)):
                    cand.append((p, n, i))
    out = []
    for p, n, i in cand:
        mk, D, H = (None, EP.NEST_PIN_MM, min(v.fb[i][1][2] - 0.5, EP.NEST_T_MM + 8.0)) if nest else EP.side_post(p[2], plate, v.fb[i][1][2])
        inward = (-n[0], -n[1], 0.0)
        if mk is not None and mk.comp is None or H < p[2] + 0.5 or not firm.touch(v, p, inward):
            continue
        c = (p[0] + n[0] * D / 2, p[1] + n[1] * D / 2)
        if not firm.round_hits(v, c, D / 2 - 0.05, H):
            out.append((p, inward, c, mk, H, i))
    return out


def _nest(v: EC.View, t: Sequence[tuple], plate, pl) -> EC.Try | None:
    """托板带三销摆在零件正下方"""
    lo, hi = ([f(b[j][k] for b in v.fb) for k in (0, 1)] for j, f in ((0, min), (1, max)))
    c = ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2)
    size = tuple(EP._ceil5(hi[k] - lo[k] + 2 * EP.NEST_EDGE_MM) for k in (0, 1))
    H = min(s[4] for s in t)                                # 三个销一样高：取矮的
    if any(H < s[0][2] + 0.5 for s in t):
        return None
    mk, scr = EP.nest_plate(size, [(s[2][0] - c[0], s[2][1] - c[1]) for s in t], H, plate)
    if mk.comp is None:
        return None
    y, cid = EC.Try(), mk.comp["id"]
    y.made[cid] = mk.comp
    r = EP.NEST_PIN_MM / 2
    boxes = (A.Box((c[0] - size[0] / 2, c[1] - size[1] / 2, 0.0), (c[0] + size[0] / 2, c[1] + size[1] / 2, EP.NEST_T_MM)), *(A.Box((s[2][0] - r, s[2][1] - r, EP.NEST_T_MM), (s[2][0] + r, s[2][1] + r, H)) for s in t))
    y.pieces.append(S.Piece("托板", cid, "locating_plate", "locate", tuple(EC._cell(pl, c[0] + a, c[1] + b) for a, b in scr), (*c, 0.0), 0, boxes, "托板", True, mk.why))
    for k, s in enumerate(t):
        y.rows.append(M.Row(f"托板销{k + 1}", "locate", M.contact_of("stop"), s[0], s[1], cid, "stop", True, True))
    y.steps.append(f"托板 {S.short(cid)}（要做）：四颗沉头的内六角螺钉装在底板上，零件外形靠紧三个销")
    y.geo.append("托板的三个销与零件外形相切：按真实形状查过，不按包络查")
    return y


def outline(v: EC.View, plate, pl, firm, around: bool, nest: bool = False, turned: bool = False) -> list[EC.Try]:
    """按外形立定位柱，外形不必平直、不必沿坐标轴。三根：位置和转角都定死，挑定得最稳的（力臂大、方向错得开）。
    around：回转件，两根柱当 V 形块用，绕轴转不限制。turned：外圆是整圈的就行，允许有偏心的孔、槽，转角靠找正（ADR-0260 S25）"""
    d, sp = F._plate_thread(plate)[2], _spots(v, plate, firm, nest)
    gap = 2 * d + _p("support_gap_min_mm") if not nest else EP.NEST_PIN_MM + 3.0
    fs, sets = v.geom["faces"], []
    if around:
        cy = [i for i, f in enumerate(fs) if f["surface"] == "cylinder" and not f.get("inner") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6]
        if not cy:
            return []
        i = max(cy, key=lambda q: fs[q]["radius_mm"])
        if turned:
            a, R = S._rot(v.m, fs[i]["axis_point"]), fs[i]["radius_mm"]            # 最大外圆就是整个零件的外形
            if any(b[0][k] < a[k] + v.off[k] - R - 0.05 or b[1][k] > a[k] + v.off[k] + R + 0.05 for b in v.fb for k in (0, 1)):
                return []
            same = [q for q in cy if abs(fs[q]["radius_mm"] - R) < 0.01 and math.dist(S._rot(v.m, fs[q]["axis_point"])[:2], a[:2]) < 0.02]
            tall = max(v.fb[q][1][2] for q in same) - min(v.fb[q][0][2] for q in same)
            if sum(fs[q]["area_mm2"] for q in same) < 0.9 * 2 * math.pi * R * tall:                # 不是整圈的外圆（圆角、圆弧边）不算
                return []
            sp = [s for s in sp if s[5] in same]
        elif S._non_revolved_above(v.geom, v.m, {"axis_point": fs[i]["axis_point"], "axis_dir": fs[i]["axis_dir"]}, -math.inf):
            return []
        for a, b in itertools.combinations([s for s in sp if abs(fs[s[5]]["radius_mm"] - fs[i]["radius_mm"]) < 0.01 and fs[s[5]]["surface"] == "cylinder"] if sp else [], 2):
            c = a[1][0] * b[1][0] + a[1][1] * b[1][1]
            if abs(c) < 0.01 and math.dist(a[2], b[2]) >= gap:
                sets.append((1.0, (a, b)))
        sets = sets[::max(1, len(sets) // int(_p("side_try")))]                     # 各个方向都一样稳：散开取，给压板让路
    else:
        L = max(max(b[1][k] for b in v.fb) - min(b[0][k] for b in v.fb) for k in (0, 1)) / 2
        some = sp if len(sp) <= _p("spot_max") else [s for q in {t[5] for t in sp} for s in _few([(*t[0][:2], t) for t in sp if t[5] == q], max(2, int(_p("spot_max") / len({t[5] for t in sp}))))]
        some = [s[2] if len(s) == 3 else s for s in some]
        row = [(s[1][0], s[1][1], (s[0][0] * s[1][1] - s[0][1] * s[1][0]) / L) for s in some]
        for i, j, k in itertools.combinations(range(len(some)), 3):
            a, b, c = row[i], row[j], row[k]
            det = abs(a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]))
            if det >= _p("spot_det_min"):
                sets.append((round(det, 4), (some[i], some[j], some[k])))
        sets.sort(key=lambda q: (-q[0], [s[0] for s in q[1]]))
    out: list[tuple] = []
    for _d, t in sets:
        if any(math.dist(a[2], b[2]) < gap for a, b in itertools.combinations(t, 2)) or any(sum(a is b for a in t for b in o) >= 2 for o, _t in out):
            continue
        y = EC.Try()
        if nest and (y := _nest(v, t, plate, pl)) is None:
            continue
        for k, (p, n, c, mk, H, _i) in enumerate(() if nest else t):
            cid, name = mk.comp["id"], f"侧定位柱{k + 1}"
            y.made[cid] = mk.comp
            y.pieces.append(S.Piece(name, cid, "stop", "locate", (EC._cell(pl, *c),), (c[0], c[1], 0.0), 0, EC._round_boxes(*c, mk.comp["params"]["length_mm"]["value"] / 2, 0.0, H), name, True, mk.why))
            y.rows.append(M.Row(name, "locate", M.contact_of("stop"), p, n, cid, "stop", True, True))
            y.steps.append(f"{name} {S.short(cid)}（要做）：定位段插进底板的定位孔，拧紧，零件外形靠在它的外圆上")
            y.geo.append(f"{name}与零件外形相切：按真实形状查过，不按包络查")
        out.append((t, y))
        if len(out) >= _p("side_try"):
            break
    return [y for _t, y in out]


def _apart(press: Sequence[tuple], m: int, gap: float) -> list[tuple]:
    """m 个压点，彼此离得最远的几组"""
    far = lambda t: min(math.dist(a[:2], b[:2]) for a, b in itertools.combinations(t, 2))
    return sorted((t for t in itertools.combinations(press, m) if far(t) >= gap), key=lambda t: (-round(far(t), 3), [q[:2] for q in t]))[:int(_p("layout_try"))]


def picks(rest: Sequence[tuple], press: Sequence[tuple], k: int, m: int, c, gap: float, near: HO.Near | None = None) -> list[tuple[tuple, tuple]]:
    """k 个支承、其中 m 个上面有压板：[(支承点, 压点)]。压板围得开的先（中心离重心近、彼此远），再补支承到围得住重心。
    near：板上现成的孔，给了就先挑落在孔上多的（ADR-0260 S31）"""
    hits = {p[:2]: near.hit(p) for p in (*rest, *press)} if near else {}
    n_hit = lambda t: sum(hits[p[:2]] for p in t) if near else 0
    apart = lambda t: all(math.dist(a[:2], b[:2]) >= gap - 1e-6 for a, b in itertools.combinations(t, 2))
    out = []
    ranked = []
    for t in itertools.combinations(press, m):
        if not apart(t):
            continue
        off = math.dist([sum(p[q] for p in t) / m for q in (0, 1)], c)
        wide = min(math.dist(a[:2], b[:2]) for a, b in itertools.combinations(t, 2))
        ranked.append((round(wide - off, 3), t))
    ranked.sort(key=lambda q: (-n_hit(q[1]), -q[0], [p[:2] for p in q[1]]))
    for _w, t in ranked:
        if len(out) >= _p("layout_try"):
            break
        if any(len(set(t) & set(o)) > max(m - 2, 1) for _s, o in out):
            continue
        need, base = k - m, [(p[0], p[1], p[5]) for p in t]
        if need == 0:
            best = (PN._margin(base, c), base)
        else:
            best = max(((round(PN._margin([*base, *x], c), 3), [*base, *x]) for x in itertools.combinations(rest, need) if apart([*base, *x])), key=lambda q: (q[0] >= _p("cog_margin_mm") and n_hit(q[1]), q[0]), default=None)
        if best and best[0] >= _p("cog_margin_mm"):
            out.append((tuple(best[1]), t))
    return out


def _build(kind, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    _, sup, how, slim, flat = kind
    t = EC.Try()
    if how.pieces[0].kind == "locating_plate" if isinstance(how, EC.Try) else False:
        t.rows += [M.Row(f"托板面{k + 1}", "support", M.contact_of("rest_pad"), p, (0.0, 0.0, 1.0), how.pieces[0].comp_id, "rest_pad", True, True) for k, p in enumerate(sup)]
    elif w := EC._supports(t, v, list(sup), pool, plate, pl, slim):
        return w
    if flat and any(p.role == "support" for p in t.pieces):
        same = len({round(p[2], 2) for p in sup}) == 1
        t.steps.append(f"{len(sup)} 个支承装好以后，{'顶面一起磨到等高' if same else '同一高度的顶面一起磨平，高低两层的高度差照零件磨准'}（零件底面必须已经加工平）")
    if isinstance(how, EC.Try):
        for k in ("pieces", "rows", "steps", "geo"):
            getattr(t, k).extend(getattr(how, k))
        t.made |= how.made
    elif w := PN._seats(t, v, how, plate, pl):
        return w
    lifts = [q[5] for _, q in pts]
    cache_["phase"], cache_["near"] = _phase(how), cache_.get(("near", id(how)))
    for k, (_, q) in enumerate(pts):
        if q[5]:
            mk, D = EP.press_foot(q[5], plate)
            if mk.comp is None:
                return mk.why
            t.made[mk.comp["id"]] = mk.comp
            t.pieces.append(S.Piece(f"压板{k + 1} 加长压脚", mk.comp["id"], "spacer", "riser", (), (q[0], q[1], q[2]), 0, EC._round_boxes(q[0], q[1], D / 2, q[2], q[2] + q[5]), f"压板{k + 1}", True, mk.why))
            t.steps.append(f"加长压脚 {S.short(mk.comp['id'])}（要做）先固定在压板{k + 1} 的鼻端下面")
    st = EC._straps(t, v, [(q[0], q[1], q[2] + q[5], None if q[5] else q[3], q[4]) for _, q in pts], pool, plate, pl, cache_, (float(F.DRILL_LENGTHS[-1]), float(F.DRILL_WIDTHS[-1])))
    for s in () if isinstance(st, str) else st:             # 螺柱落在零件外形以内：是从零件的孔、槽里穿下去的
        for h in s[4]:
            if v.exact and any(lo[0] < h[0] < hi[0] and lo[1] < h[1] < hi[1] and v.up(i) > 0.99 and A._inside_poly(h, v.poly(i)[0]) for i, (lo, hi) in enumerate(v.fb) if v.geom["faces"][i]["surface"] == "plane"):
                t.steps.append(f"{s[0][0].name} 的螺柱或后端螺钉从零件自己的孔、槽里穿下去：零件放好以后再装")
                break
    return st if isinstance(st, str) else (t, [(ps, sm, bs, (p[0], p[1], p[2] - h), hs) for (ps, sm, bs, p, hs), h in zip(st, lifts, strict=True)])


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None,
          firm=None) -> S.Placement:
    """按模板放件，参数同 endcyl.place。firm：crush.Firm，零件里实不实、短柱应力多大；没有它就不放"""
    out, ent = S.Placement(fid), next(e for e in table()["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm"):
        out.why.append(F4.NO_COG)
        return out
    pool, k, why, best, tried = S._pool(comps, cands), ent["supports"], [], None, 0
    by_pins = ent["by"] == "pins"
    if firm is None:
        out.why.append("没给零件实体，哪里厚实、柱碰不碰零件都查不了")
        return out
    vs = F4.views(geom, _p("base_area_min_frac"))
    for v in vs:
        v.exact = firm.hits
    if not vs:
        out.why.append("没有够大、放平后在最下面的平面")
        return out

    def note(p: S.Placement) -> S.Placement:
        p.notes += [f"压点选在厚实处的模板（{fid}）：试了 {tried} 种摆法", ent["condition"]]
        return p
    for first in sorted((p for p in plates if F.is_drilled(p)), key=lambda p: F._plate_thread(p)[2]):
        d = F._plate_thread(first)[2]
        plate = F.drilled_plate(F.DRILL_LENGTHS[-1], F.DRILL_WIDTHS[-1], first).comp
        i = A.plate_info(plate)                            # 同 flat4：试摆的板面放大，摆好再换成装得下的最小一档
        pl = replace(i, W=i.L, y0=i.x0, ny=i.nx, py=i.px)
        cache_: dict = {"force_need_n": strap_force_n, "series": series}
        queue = [(v, False) for v in vs]
        for v0, was_turned in queue:
            wide, n_ok, e0, bad = False, 0, v0.ends[0], 0
            lo, hi = (tuple(f(b[j][q] for b in v0.fb) for q in (0, 1)) for j, f in ((0, min), (1, max)))
            hs = EC._heights("", v0, pool, plate)
            nest = ent["by"] == "nest"
            if nest and max(hi[q] - lo[q] for q in (0, 1)) > _p("nest_max_mm"):
                why.append("零件大，不用整面的托板")
                continue
            for z0 in [EP.NEST_T_MM] if nest else [*hs, *(z for z in EP.raises(PN.RAISE_MM) if z > max(hs))]:
                v, n_ok = EC.moved(v0, (-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, z0 - e0.z)), 0
                hows = PN.pairs(PN.holes(v)) if by_pins else sides(v, plate, pl) if ent["by"] == "sides" else outline(v, plate, pl, firm, ent["by"] in ("round", "turned"), nest, ent["by"] == "turned")
                if not hows:
                    why.append(NO_WAY[ent["by"]])
                    continue
                cg = S._rot(v.m, geom["centroid_mm"])
                cg = (cg[0] + v.off[0], cg[1] + v.off[1])
                for slim in (False, True):
                    D = F4._pad_d(z0, pool, plate, slim) if not nest else None if slim else 0.0
                    if D is None:
                        continue
                    gap = D + _p("support_gap_min_mm")
                    lv = [(e, r) for e in levels(v, z0 if nest else min(EP.POST_H_MAX_D * D, z0 + _p("level_max_mm"))) if (r := rests(v, e, _p("nest_in_mm") if nest else min(D / 2, _p("rest_in_mm" if d > 8 else "rest_in_small_mm"))))]
                    known: dict = {}
                    spots: dict = {}
                    if EP.PLATES:
                        hows, known["near"] = _nearest(v, hows, lv, D, d, k, nest, cache_), {}
                    for how in hows:
                        ph, near = _phase(how), cache_.get(("near", id(how)))
                        kn = known if near is None else known["near"].setdefault(id(how), {})
                        key = ph and tuple(round((q / EP.GRID) % 1.0, 5) % 1.0 for q in ph)
                        if key not in spots:
                            on = [(e, r if ph is None else rests(v, e, _p("nest_in_mm") if nest else min(D / 2, _p("rest_in_mm" if d > 8 else "rest_in_small_mm")), ph)) for e, r in lv]
                            spots[key] = ([r for _, r in on], sorted((q for e, r in on for q in presses(v, e, _probe(v, e, r, int(_p("probe_max") / len(lv))), _p("edge_min_mm"), firm)), key=lambda q: (round(q[4], 6), q[2], q[0], q[1])))
                        rest0, press0 = spots[key]
                        if len(press0) < 2:
                            why.append("底面上找不到两个上下一路是实体、压板又伸得进来的压点")
                            continue
                        cache_["phase"], cache_["near"] = ph, near
                        lim = press0[0][4] * _p("stress_band") + 1e-12        # 先只用应力低的一批
                        away = [((h.x, h.y), (D + EP._ceil5(max(2.0 * d, h.d + 10.0))) / 2 + _p("support_gap_min_mm")) for h in how] if by_pins else [(p.origin[:2], max((D + EP._ceil5(2.0 * d)) / 2 + 3.0, 2.0 * d)) for p in how.pieces]
                        clear = lambda q: all(math.dist(q[:2], c) >= r for c, r in ([] if nest else away)) and not (near and near.bad(q))      # noqa: B023
                        rest = [q for r in rest0 for q in _some([q for q in r if clear(q)], int(_p("rest_max") / len(rest0)), near)]
                        for good in ([q for q in press0 if q[4] <= lim and clear(q)], [q for q in press0 if clear(q)]):
                            press, w = strapped(v, good, int(_p("press_max")), pool, plate, pl, cache_, kn, near)
                            if w:
                                why.append(w)
                            if len(press) < 2 or len(rest) < k:
                                why.append("躲开定位件以后，压点或支承点不够")
                                continue
                            n0 = tried
                            for m in range(min(k, int(_p("clamp_max"))), 1, -1):
                                sets = picks(rest, press, k, m, cg, gap, near)
                                if near:                    # 凑孔的先试，不行再试稳的：离得开、围得住的
                                    sets += [s for s in picks(rest, press, k, m, cg, gap) if s not in sets]
                                if nest:                    # 整面托着：受力点取底面四角和各压点正下方
                                    corner = _few([q for r in rest0 for q in r], 4)
                                    sets = [(tuple(dict.fromkeys([*corner, *((q[0], q[1], q[5]) for q in t)])), t) for t in _apart(press, m, gap)] if PN._margin(corner, cg) >= _p("nest_cog_mm") else []
                                for sup, pr in sets:
                                    if bad >= _p("fail_max") and not n_ok:
                                        break
                                    r = [math.hypot(p[0] - cg[0], p[1] - cg[1]) or 1.0 for p in pr]
                                    pts = [(v.ends[0], (*p[:4], ((p[0] - cg[0]) / q, (p[1] - cg[1]) / q), p[6])) for p, q in zip(pr, r, strict=True)]
                                    got = EC._finish(fid, ("ST", sup, how, slim, ent["flat_base"]), v, pts, plate, pool, None, 0.0, cache_, _build, WORDS, pl)
                                    tried += 1
                                    if isinstance(got, str):
                                        why.append(got)
                                        bad += 1
                                        wide |= "装不下" in got
                                        continue
                                    n_ok += 1
                                    s = hold(got) if hold else None
                                    done = hold is None or need is not None and s is not None and s >= need
                                    if not done and best is not None and (s or 0.0) <= (best[0] or 0.0) + 1e-6:
                                        continue
                                    if (hit := firm.exact(got) if firm.exact else []):              # 快查漏掉的小重叠：换下一种
                                        why.append(f"精确复核没过：{'；'.join(hit[:2])}")
                                        continue
                                    if done:
                                        return note(got)
                                    if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                                        best = (s, got)
                            if tried == n0:
                                why.append("支承围不住零件重心")
                            if n_ok and len(good) == len(press0):
                                break
                        if n_ok:
                            break
                    if n_ok:
                        break
                if n_ok or wide:                            # 装不下的，垫高也没用
                    break
                bad = 0
            if wide and not n_ok and not was_turned:
                queue.append((F4.turned(v0), True))
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["放不下"]
        return out
    return note(best[1])


__all__ = ["levels", "outline", "picks", "place", "presses", "rests", "sides", "table"]
