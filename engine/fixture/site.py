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
from engine.fixture import matrices as M
from engine.fixture import pins as PN
from engine.fixture import scheme as S

WALL_FRACS = (0.5, 0.1, 0.9, 0.25, 0.75)         # 每块侧面上试哪几处
WORDS = ("零件底面朝下，落到支承上，靠好定位件", "压在支承的正上方")

table = M.site_table


def _p(name: str) -> float:
    return float(table()["params"][name]["value"])


def _grid(v: EC.View) -> list[tuple[float, float]]:
    """底面范围里的格点，对称排"""
    e = v.ends[0]
    lo, hi = F4._span(v.fb, e.faces)
    g = max(_p("grid_min_mm"), max(hi[0] - lo[0], hi[1] - lo[1]) / _p("grid_div"))
    n = [int((hi[k] - lo[k]) / g) for k in (0, 1)]
    return [(e.c[0] + (i - n[0] / 2) * g, e.c[1] + (j - n[1] / 2) * g) for i, j in itertools.product(range(n[0] + 1), range(n[1] + 1))]


def rests(v: EC.View, r: float) -> list[tuple[float, float]]:
    """能放支承的点：离底面的边、孔至少 r"""
    e = v.ends[0]
    return [p for p in _grid(v) if any(S._inside(p, v.poly(i), r - EC.CHORD_MM) for i in e.faces)]


def presses(v: EC.View, pts: Sequence[tuple[float, float]], edge: float, stress: Callable | None) -> list[tuple]:
    """支承点里正上方能压的：[(x, y, 压紧面高, 压紧面号, 短柱应力/单位力)]，应力低的先。短柱没有一路实体的不要"""
    out = []
    for p in pts:
        top = EC.column(v, p, v.ends[0], edge, 0.0)
        if top is None:
            continue
        q = (*p, top[1], top[0])
        s = stress(v, q) if stress else 0.0
        if math.isfinite(s):
            out.append((*q, s))
    out.sort(key=lambda q: (round(q[4], 6), q[2], q[0], q[1]))
    return out


def _few(pts: Sequence[tuple], n: int) -> list[tuple]:
    """散开取 n 个（四角先）"""
    return PN._spread(list(pts), n)


def strapped(v: EC.View, good: Sequence[tuple], n: int, pool, plate, pl, cache_: dict, known: dict) -> tuple[list[tuple], str | None]:
    """散开的压点里，单独一块压板真的放得下的，最多 n 个。放不放得下和别的压点无关，先逐点查清，不用等拼整套才发现。known：查过的"""
    c, out, why = v.ends[0].c, [], None
    for q in _few(good, int(_p("strap_probe"))):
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
            out.append((*q[:4], q[4], known[q[:2]]))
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
        ends = sorted(((a, b) for a, b in itertools.combinations(good(two), 2) if b - a >= max(2 * d + _p("support_gap_min_mm"), _p("spread_min_frac") * two["len"])), key=lambda q: (q[0] - q[1], q[0]))
        mid = (one["lo"][1 - one["ax"]] + one["hi"][1 - one["ax"]]) / 2
        for (a, b), c in itertools.product(ends[:1], sorted(good(one), key=lambda q: (round(abs(q - mid), 3), q))):
            t = EC.Try()
            for k, (s, w) in enumerate(((two, a), (two, b), (one, c))):
                _post(t, v, s, w, f"侧定位柱{k + 1}", plate, pl)
            if all(math.dist(p.origin[:2], q.origin[:2]) >= 2 * d + _p("support_gap_min_mm") for p, q in itertools.combinations(t.pieces, 2)):
                out.append(t)
                break
        if len(out) >= _p("side_try"):
            break
    return out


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
    mk, D, H = EP.side_post(z, plate)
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


def picks(rest: Sequence[tuple], press: Sequence[tuple], k: int, m: int, c, gap: float) -> list[tuple[tuple, tuple]]:
    """k 个支承、其中 m 个上面有压板：[(支承点, 压点)]。压板围得开的先（中心离重心近、彼此远），再补支承到围得住重心"""
    apart = lambda t: all(math.dist(a[:2], b[:2]) >= gap - 1e-6 for a, b in itertools.combinations(t, 2))
    out = []
    ranked = []
    for t in itertools.combinations(press, m):
        if not apart(t):
            continue
        near = math.dist([sum(p[q] for p in t) / m for q in (0, 1)], c)
        wide = min(math.dist(a[:2], b[:2]) for a, b in itertools.combinations(t, 2))
        ranked.append((round(wide - near, 3), t))
    ranked.sort(key=lambda q: (-q[0], [p[:2] for p in q[1]]))
    for _w, t in ranked:
        if len(out) >= _p("layout_try"):
            break
        if any(len(set(t) & set(o)) > max(m - 2, 1) for _s, o in out):
            continue
        need, base = k - m, [p[:2] for p in t]
        if need == 0:
            best = (PN._margin(base, c), base)
        else:
            best = max(((round(PN._margin([*base, *x], c), 3), [*base, *x]) for x in itertools.combinations(rest, need) if apart([*base, *x])), key=lambda q: q[0], default=None)
        if best and best[0] >= _p("cog_margin_mm"):
            out.append((tuple(best[1]), t))
    return out


def _build(kind, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    _, sup, how, slim, flat = kind
    t, e = EC.Try(), v.ends[0]
    if w := EC._supports(t, v, [(x, y, e.z) for x, y in sup], pool, plate, pl, slim):
        return w
    if flat:
        t.steps.append(f"{len(sup)} 个支承装好以后，顶面一起磨到等高（零件底面必须已经加工平）")
    if isinstance(how, EC.Try):
        for k in ("pieces", "rows", "steps", "geo"):
            getattr(t, k).extend(getattr(how, k))
        t.made |= how.made
    elif w := PN._seats(t, v, how, plate, pl):
        return w
    lifts = [q[5] for _, q in pts]
    for k, (_, q) in enumerate(pts):
        if q[5]:
            mk, D = EP.press_foot(q[5], plate)
            if mk.comp is None:
                return mk.why
            t.made[mk.comp["id"]] = mk.comp
            t.pieces.append(S.Piece(f"压板{k + 1} 加长压脚", mk.comp["id"], "spacer", "riser", (), (q[0], q[1], q[2]), 0, EC._round_boxes(q[0], q[1], D / 2, q[2], q[2] + q[5]), f"压板{k + 1}", True, mk.why))
            t.steps.append(f"加长压脚 {S.short(mk.comp['id'])}（要做）先固定在压板{k + 1} 的鼻端下面")
    st = EC._straps(t, v, [(q[0], q[1], q[2] + q[5], None if q[5] else q[3], q[4]) for _, q in pts], pool, plate, pl, cache_, (float(F.DRILL_LENGTHS[-1]), float(F.DRILL_WIDTHS[-1])))
    return st if isinstance(st, str) else (t, [(ps, sm, bs, (p[0], p[1], p[2] - h), hs) for (ps, sm, bs, p, hs), h in zip(st, lifts, strict=True)])


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None,
          stress: Callable | None = None) -> S.Placement:
    """按模板放件，参数同 endcyl.place。stress(v, 压点)：正下方托住时短柱里的应力（单位力）；不给就不按应力挑"""
    out, ent = S.Placement(fid), next(e for e in table()["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm"):
        out.why.append(F4.NO_COG)
        return out
    pool, k, why, best, tried = S._pool(comps, cands), ent["supports"], [], None, 0
    by_pins = ent["by"] == "pins"
    vs = F4.views(geom, _p("base_area_min_frac"))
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
            for z0 in [*hs, *(z for z in PN.RAISE_MM if z > max(hs))]:
                v, n_ok = EC.moved(v0, (-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, z0 - e0.z)), 0
                if by_pins:
                    hows = PN.pairs(PN.holes(v))
                else:
                    hows = sides(v, plate, pl)
                if not hows:
                    why.append("最低的平面上没有两个能插销的孔" if by_pins else "没有两个互相垂直、在最外边的侧面能靠定位柱")
                    continue
                cg = S._rot(v.m, geom["centroid_mm"])
                cg = (cg[0] + v.off[0], cg[1] + v.off[1])
                for slim in (False, True):
                    D = F4._pad_d(z0, pool, plate, slim)
                    if D is None:
                        continue
                    gap = D + _p("support_gap_min_mm")
                    rest0 = rests(v, min(D / 2, _p("rest_in_mm")))
                    press0 = presses(v, _few(rest0, int(_p("probe_max"))), _p("edge_min_mm"), stress)
                    if len(press0) < 2:
                        why.append("底面上找不到两个上下一路是实体、压板又伸得进来的压点")
                        continue
                    known: dict = {}
                    lim = press0[0][4] * _p("stress_band") + 1e-12        # 先只用应力低的一批
                    for how in hows:
                        clear = lambda q: not by_pins or all(math.dist(q[:2], (h.x, h.y)) >= (D + EP._ceil5(max(2.0 * d, h.d + 10.0))) / 2 + _p("support_gap_min_mm") for h in how)      # noqa: B023
                        rest = _few([q for q in rest0 if clear(q)], int(_p("rest_max")))
                        for good in ([q for q in press0 if q[4] <= lim and clear(q)], [q for q in press0 if clear(q)]):
                            press, w = strapped(v, good, int(_p("press_max")), pool, plate, pl, cache_, known)
                            if w:
                                why.append(w)
                            if len(press) < 2 or len(rest) < k:
                                why.append("躲开定位件以后，压点或支承点不够")
                                continue
                            n0 = tried
                            for m in range(min(k, int(_p("clamp_max"))), 1, -1):
                                for sup, pr in picks(rest, press, k, m, cg, gap):
                                    if bad >= _p("fail_max") and not n_ok:
                                        break
                                    r = [math.hypot(p[0] - cg[0], p[1] - cg[1]) or 1.0 for p in pr]
                                    pts = [(v.ends[0], (*p[:4], ((p[0] - cg[0]) / q, (p[1] - cg[1]) / q), p[5])) for p, q in zip(pr, r, strict=True)]
                                    got = EC._finish(fid, ("ST", sup, how, slim, ent["flat_base"]), v, pts, plate, pool, None, 0.0, cache_, _build, WORDS, pl)
                                    tried += 1
                                    if isinstance(got, str):
                                        why.append(got)
                                        bad += 1
                                        wide |= "装不下" in got
                                        continue
                                    n_ok += 1
                                    s = hold(got) if hold else None
                                    if hold is None or need is not None and s is not None and s >= need:
                                        return note(got)
                                    if best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6:
                                        best = (s, got)
                            if tried == n0:
                                why.append("支承围不住零件重心")
                            if n_ok:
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


__all__ = ["picks", "place", "presses", "rests", "sides", "table"]
