"""一面两销的直接模板（ADR-0260 S21，规则表 scheme-pins）：底面放平，两个销插底面上离得最远的两个孔，压板从低的台阶、底边压起，
每块正对一个支承，中间一路是实体。三个支承不够再试四个、六个（那时底面要先加工平）。

摆件、压板、查碰撞用 endcyl 的同一套，找底面、转 90° 用 flat4 的。前提（模型里看不出来，单子上写明由人确认）：两个孔是加工过的精孔。
确定性，纯函数。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from engine.fixture import assemble as A
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import flat4 as F4
from engine.fixture import matrices as M
from engine.fixture import scheme as S

WORDS = ("零件底面朝下，两个孔套上两个销，落到支承上", "压在支承的正上方")
RAISE_MM = (30.0, 45.0)                         # 目录支承钉的高度放不下时，再垫高到多少（定高支承柱）
WALL_FRAC = 0.75                                # 孔壁面积至少是整圈的多少倍才算完整的孔

table = M.pins_table


def _p(name: str) -> float:
    return float(table()["params"][name]["value"])


@dataclass(frozen=True)
class Hole:
    x: float
    y: float
    d: float
    depth: float                                # 孔壁长
    into: float                                 # 销伸进多深
    stepped: bool = False                       # 孔底接着更小的同心孔：多半是螺钉沉头窝，不是精孔


def _through(v: EC.View, x: float, y: float, r: float, top: float) -> bool:
    """孔的上口真的通到一个朝上的面：孔口就在孔壁上端，或者隔着一圈倒角"""
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] != "plane" or v.up(i) < 1 - 1e-6:
            continue
        dz = v.z(i) - top
        for h in v.poly(i)[1]:
            q = EC._around(h, (x, y))
            if q is not None and (abs(dz) < 0.05 and abs(q - r) < 0.05 or 0.05 <= dz <= _p("hole_open_mm") and 0.2 <= (q - r) / dz <= 5.0):
                return True
    return False


def _clear(v: EC.View, x: float, y: float, r: float, z0: float, z1: float, own: Sequence[int]) -> bool:
    """销占的那一段（孔壁以内、z0 到 z1）里没有别的面：中间有凸台的环槽不是孔。别处的大曲面只有外包，看不出的不算"""
    for i, f in enumerate(v.geom["faces"]):
        lo, hi = v.fb[i]
        if i in own or hi[2] < z0 - 0.01 or lo[2] > z1 - 0.01 or not (lo[0] < x + r - 0.05 and hi[0] > x - r + 0.05 and lo[1] < y + r - 0.05 and hi[1] > y - r + 0.05):
            continue
        if f["surface"] == "plane" and abs(abs(v.up(i)) - 1) < 1e-6:
            po, hs = v.poly(i)
            if any((q := EC._around(h, (x, y))) is not None and q >= r - 0.05 for h in hs) or not A._inside_poly((x, y), po) and A._edge_dist((x, y), po) >= r - 0.05:
                continue
            return False
        if f["surface"] == "cylinder" and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a = S._rot(v.m, f["axis_point"])
            if abs(math.dist((a[0] + v.off[0], a[1] + v.off[1]), (x, y)) - f["radius_mm"]) >= r - 0.05 or math.dist((a[0] + v.off[0], a[1] + v.off[1]), (x, y)) < 0.01 and f.get("inner") and f["radius_mm"] >= r - 0.05:
                continue
            return False
        if f["surface"] == "plane" or lo[0] > x - r + 0.05 and hi[0] < x + r - 0.05 and lo[1] > y - r + 0.05 and hi[1] < y + r - 0.05:
            return False                                    # 斜的、竖的平面穿过来，或者整个曲面缩在孔里
    return True


def holes(v: EC.View) -> list[Hole]:
    """开在底面上、和底面垂直、孔壁完整的孔（拆成几个面的合起来算）"""
    e, by = v.ends[0], {}
    for i, f in enumerate(v.geom["faces"]):
        if f["surface"] != "cylinder" or not f.get("inner") or abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) > 1e-6:
            continue
        a = S._rot(v.m, f["axis_point"])
        by.setdefault((round(a[0] + v.off[0], 2), round(a[1] + v.off[1], 2), round(f["radius_mm"], 3)), []).append(i)
    out = []
    for (x, y, r), idx in by.items():
        lo = min(v.fb[i][0][2] for i in idx)
        if lo > e.z + _p("hole_open_mm") or not _p("hole_d_min_mm") <= 2 * r <= _p("hole_d_max_mm"):
            continue
        # 同轴、同半径但中间断开的两段：只要开在底面上的那一段
        segs = sorted((v.fb[i][0][2], v.fb[i][1][2], i) for i in idx)
        top, use = segs[0][1], []
        for a, b, i in segs:
            if a <= top + 0.05:
                top = max(top, b)
                use.append(i)
        if sum(v.geom["faces"][i]["area_mm2"] for i in use) < WALL_FRAC * 2 * math.pi * r * (top - lo):
            continue
        if not any((q := EC._around(h, (x, y))) is not None and r - 0.05 <= q <= r + _p("hole_open_mm") for i in e.faces for h in v.poly(i)[1]):
            continue                                        # 底面上看不到这个孔的整圈孔口
        into = min(_p("pin_in_max_mm"), _p("pin_in_frac") * (top - e.z))
        if into - (lo - e.z) < _p("pin_in_min_mm"):         # 薄板：通孔的销可以一直伸到上口
            into = min(_p("pin_in_max_mm"), top - e.z) if _through(v, x, y, r, top) else 0.0
        if into - (lo - e.z) < _p("pin_in_min_mm"):
            continue
        if not _clear(v, x, y, r, e.z, e.z + into, use):
            continue
        small = any(q[:2] == (x, y) and q[2] < r - 0.05 and any(abs(v.fb[i][0][2] - top) < _p("hole_open_mm") for i in w) for q, w in by.items())
        out.append(Hole(x, y, 2 * r, top - lo, into, small))
    return sorted(out, key=lambda h: (h.x, h.y, h.d))


def pairs(hs: Sequence[Hole]) -> list[tuple[Hole, Hole]]:
    """先用孔径够大的，离得远的先；没有才用细孔；像螺钉沉头窝的（孔底接着更小的同心孔）最后才用"""
    for least, step in ((_p("hole_d_first_mm"), False), (0.0, False), (0.0, True)):
        ok = [h for h in hs if h.d >= least - 1e-6 and (step or not h.stepped)]
        if got := sorted(((a, b) for a, b in itertools.combinations(ok, 2) if math.dist((a.x, a.y), (b.x, b.y)) > 1.0),
                         key=lambda q: (-round(math.dist((q[0].x, q[0].y), (q[1].x, q[1].y)), 2), q[0].x, q[0].y)):
            return got[:int(_p("pair_try"))]
    return []


def _spread(pts: list, n: int) -> list:
    """散开取 n 个：先取四个角上的，再逐个加离已选最远的"""
    if len(pts) <= n:
        return list(pts)
    sel = []
    for sx, sy in F4.CORNERS:
        b = max(pts, key=lambda p: (round(sx * p[0] + sy * p[1], 6), p))
        if b not in sel:
            sel.append(b)
    near = [min(math.dist(p[:2], q[:2]) for q in sel) for p in pts]
    while len(sel) < n:
        k = max(range(len(pts)), key=lambda i: (round(near[i], 6), -i))
        sel.append(pts[k])
        near = [min(d, math.dist(p[:2], pts[k][:2])) for d, p in zip(near, pts, strict=True)]
    return sel


def _reach(v: EC.View, p, d: int) -> bool:
    """压板伸得进来吗：某个方向上，压板身子（压紧面以上）和压紧螺栓都不碰零件"""
    w, L = (30.0, 165.0) if d >= 16 else (20.0, 120.0)
    x, y, z = p[:3]
    for ux, uy in EC.DIRS:                                  # u：鼻端朝向；身子在反方向
        ax, bx = sorted((x + 5 * ux, x - L * ux)) if ux else (x - w, x + w)
        ay, by = sorted((y + 5 * uy, y - L * uy)) if uy else (y - w, y + w)
        nose = A.Box((x - (0.0 if ux else 5.0) - 5.0 * abs(ux), y - (0.0 if uy else 5.0) - 5.0 * abs(uy), z + 0.5), (x + 5.0, y + 5.0, z + 25.0))
        body = [x - 12.0 * ux, y - 12.0 * uy]
        ax, bx = sorted((body[0], x - L * ux)) if ux else (ax, bx)
        ay, by = sorted((body[1], y - L * uy)) if uy else (ay, by)
        if EC._hits(v, nose) or EC._hits(v, A.Box((ax, ay, z + 1.0), (bx, by, z + 25.0))):
            continue
        for a in EC.REACH[:12]:
            q = (x - a * ux, y - a * uy)
            if not EC._hits(v, A.Box((q[0] - d / 2, q[1] - d / 2, 0.0), (q[0] + d / 2, q[1] + d / 2, z))):
                return True
    return False


def _margin(sel, c) -> float:
    """重心离支承围成的多边形边最近多远；在外面是负的"""
    q = sorted(sel, key=lambda p: math.atan2(p[1] - c[1], p[0] - c[0]))
    out = math.inf
    for a, b in zip(q, [*q[1:], q[0]], strict=True):
        n = math.dist(a[:2], b[:2])
        if n < 1e-6:
            return -1.0
        out = min(out, ((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / n)
    return out


def layouts(cand: list, k: int, c, gap: float) -> list[tuple]:
    """k 个支承怎么挑：重心离边最远的先；几种摆法之间至少换两个点"""
    apart = lambda t: all(math.dist(a[:2], b[:2]) >= gap - 1e-6 for a, b in itertools.combinations(t, 2))
    n = min(k, 4)
    pool = cand if n == 3 else cand[:18]
    rank = sorted(((round(m, 3), t) for t in itertools.combinations(pool, n) if (m := _margin(t, c)) >= _p("cog_margin_mm")), key=lambda q: (-q[0], [p[:2] for p in q[1]]))
    out: list[tuple] = []
    for _m, t in rank:
        if len(out) >= _p("layout_try"):
            break
        if not apart(t) or any(len(set(t) & set(o)) > n - 2 for o in out):
            continue
        while len(t) < k:                                   # 五、六个的：在四个上加离已选最远的
            more = [p for p in cand if p not in t and apart((*t, p))]
            if not more:
                break
            t = (*t, max(more, key=lambda p: (round(min(math.dist(p[:2], q[:2]) for q in t), 6), p[:2])))
        if len(t) == k and not any(set(t) == set(o) for o in out):
            out.append(t)
    return out


def _seats(t: EC.Try, v: EC.View, pair, plate, pl) -> str | None:
    e, (a, b) = v.ends[0], pair
    L = math.dist((a.x, a.y), (b.x, b.y))
    u = ((b.x - a.x) / L, (b.y - a.y) / L)
    for h, kind, name in ((a, "round", "圆柱销座"), (b, "diamond", "菱形销座")):
        into = h.into
        mk, D = EP.pin_seat(kind, h.d, into, e.z, plate)
        if mk.comp is None:
            return mk.why
        cid, top = mk.comp["id"], e.z - 1.0
        body = EC._round_boxes(h.x, h.y, D / 2, 0.0, top)
        if any(EC._hits(v, q) for q in body):
            return f"{name}碰到零件别的地方"
        t.made[cid] = mk.comp
        pin = A.Box((h.x - h.d / 2, h.y - h.d / 2, top), (h.x + h.d / 2, h.y + h.d / 2, e.z + into))
        t.pieces.append(S.Piece(name, cid, f"locating_pin_{kind}", "locate", (EC._cell(pl, h.x, h.y),), (h.x, h.y, 0.0), 0, (*body, pin), name, True, mk.why))
        p = (h.x, h.y, e.z + into / 2)
        dirs = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)) if kind == "round" else ((-u[1], u[0], 0.0),)
        for i, n in enumerate(dirs):
            t.rows.append(M.Row(f"{name[:3]}-{i + 1}" if len(dirs) > 1 else name[:3], "locate", M.contact_of(f"locating_pin_{kind}"), p, n, cid, f"locating_pin_{kind}", True, False))
        t.steps.append(f"{name} {S.short(cid)}（要做）：定位段插进底板的定位孔，拧紧，{'圆柱销' if kind == 'round' else '菱形销'}插在顶面孔里" + ("，削边对着两孔连线，再锁顶丝" if kind == "diamond" else "，锁顶丝"))
        t.geo.append(f"{name}与零件的孔 Ø{h.d:g}：名义相等，配合出图定；伸进孔 {into:.3g} mm，不按包络查")
    return None


def _build(kind, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    _, pair, slim, flat = kind
    t, e = EC.Try(), v.ends[0]
    if w := EC._supports(t, v, [(q[0], q[1], e.z) for _, q in pts], pool, plate, pl, slim):
        return w
    if flat:
        t.steps.append(f"{len(pts)} 个支承装好以后，顶面一起磨到等高（零件底面必须已经加工平）")
    if w := _seats(t, v, pair, plate, pl):
        return w
    st = EC._straps(t, v, [q for _, q in pts], pool, plate, pl, cache_, (float(F.DRILL_LENGTHS[-1]), float(F.DRILL_WIDTHS[-1])))
    return st if isinstance(st, str) else (t, st)


def candidates(v: EC.View, D: float, seats: Sequence[tuple[float, float, float]], d: int) -> list[tuple]:
    """能放支承、正上方能压的点：[(x, y, 压紧面高, 压紧面号)]，低的先。seats：[(x, y, 座外径)]"""
    e = v.ends[0]
    lo, hi = F4._span(v.fb, e.faces)
    g = max(5.0, max(hi[0] - lo[0], hi[1] - lo[1]) / 50)
    out = []
    for i, j in itertools.product(range(int((hi[0] - lo[0]) / g) + 1), range(int((hi[1] - lo[1]) / g) + 1)):
        p = (e.c[0] + (i - int((hi[0] - lo[0]) / g) / 2) * g, e.c[1] + (j - int((hi[1] - lo[1]) / g) / 2) * g)
        if any(math.dist(p, s[:2]) < (D + s[2]) / 2 + _p("support_gap_min_mm") for s in seats):
            continue
        if (top := EC.column(v, p, e, _p("edge_min_mm"), D / 2 - EC.CHORD_MM)) is not None:
            out.append((*p, top[1], top[0]))
    return sorted(out, key=lambda q: (round(q[2], 3), q[0], q[1]))


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None) -> S.Placement:
    """按模板放件，参数同 endcyl.place。先试 M12 的底板再试 M16；倍数到了 need 就停，都不到取最大的"""
    out, ent = S.Placement(fid), next(e for e in table()["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm"):
        out.why.append(F4.NO_COG)
        return out
    pool, k, why, best, tried = S._pool(comps, cands), ent["supports"], [], None, 0
    vs = [(v, q) for v in F4.views(geom, _p("base_area_min_frac")) if (q := pairs(holes(v)))]
    if not vs:
        out.why.append("最低的平面上没有两个能插销的孔（和底面垂直、孔口开在底面上、孔壁完整）")
        return out

    def note(p: S.Placement) -> S.Placement:
        p.notes += [f"一面两销的模板（{fid}）：试了 {tried} 种摆法", ent["condition"]]
        return p
    for first in sorted((p for p in plates if F.is_drilled(p)), key=lambda p: F._plate_thread(p)[2]):
        d = F._plate_thread(first)[2]
        plate = F.drilled_plate(F.DRILL_LENGTHS[-1], F.DRILL_WIDTHS[-1], first).comp
        i = A.plate_info(plate)                            # 同 flat4：试摆的板面放大，摆好再换成装得下的最小一档
        pl = replace(i, W=i.L, y0=i.x0, ny=i.nx, py=i.px)
        cache_: dict = {"force_need_n": strap_force_n, "series": series}
        queue = [(v, False) for v, _ in vs]
        for v0, was_turned in queue:
            wide, n_ok, e0, bad = False, 0, v0.ends[0], 0
            lo, hi = (tuple(f(b[j][q] for b in v0.fb) for q in (0, 1)) for j, f in ((0, min), (1, max)))
            hs = EC._heights("", v0, pool, plate)
            for z0 in [*hs, *(z for z in EP.raises(RAISE_MM) if z > max(hs))]:
                v, n_ok = EC.moved(v0, (-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, z0 - e0.z)), 0
                cg = S._rot(v.m, geom["centroid_mm"])
                cg = (cg[0] + v.off[0], cg[1] + v.off[1])
                D = F4._pad_d(z0, pool, plate, False)
                if D is None:
                    continue
                for pair in pairs(holes(v)):
                    seats = [(h.x, h.y, EP._ceil5(max(2.0 * d, h.d + 10.0))) for h in pair]
                    allp = candidates(v, D, seats, d)
                    if len(allp) < k:
                        why.append("底面上找不到够多上下一路是实体的压紧点")
                        continue
                    n_lv, seen = 0, set()
                    for H in sorted({round(p[2], 1) for p in allp}):
                        some = [p for p in _spread([p for p in allp if p[2] <= H + 0.1], int(4 * _p("candidate_max"))) if _reach(v, p, d)]
                        cand = tuple(_spread(some, int(_p("candidate_max"))))
                        lays = layouts(list(cand), k, cg, D + _p("support_gap_min_mm")) if len(cand) >= k and cand not in seen else []
                        seen.add(cand)
                        if not lays:
                            why.append("压板伸得进来的压紧点围不住零件重心")
                            continue
                        n_lv += 1
                        for lay in lays:
                            if bad >= _p("fail_max") and not n_ok:
                                break
                            m = [math.hypot(p[0] - cg[0], p[1] - cg[1]) or 1.0 for p in lay]
                            pts = [(v.ends[0], (*p, ((p[0] - cg[0]) / r, (p[1] - cg[1]) / r))) for p, r in zip(lay, m, strict=True)]
                            got = EC._finish(fid, ("PN", pair, False, ent["flat_base"]), v, pts, plate, pool, None, 0.0, cache_, _build, WORDS, pl)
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
                        if n_lv >= _p("level_try"):
                            break
                    if n_ok:                                # 离得最远的一对孔放得下，不换孔
                        break
                if n_ok or wide or bad >= _p("fail_max"):   # 装不下的，垫高也没用
                    break
            if wide and not n_ok and not was_turned:
                queue.append((F4.turned(v0), True))
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["放不下"]
        return out
    return note(best[1])


__all__ = ["candidates", "holes", "layouts", "pairs", "place", "table"]
