"""仿形座：座上照零件的下表面铣一个窝，零件沉进去，压板往下压（ADR-0260 S36，规则表 scheme-pocket）。

窝底 = 零件从下往上看到的第一层表面，所以垂直往下一定放得进、取得出，不会有倒扣。压板压在上下一路是实体的地方，正下方就是窝底；
窝壁只在零件的竖直侧面上算靠点，只能推、不能拉。底面不平、没有孔、侧面不平行的零件也能用。确定性，纯函数；零件里实不实由调用方给的函数回答。
"""

from __future__ import annotations

import hashlib
import itertools
import math
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace

from engine.fixture import assemble as A
from engine.fixture import endcyl as EC
from engine.fixture import endparts as EP
from engine.fixture import family as F
from engine.fixture import flat4 as F4
from engine.fixture import matrices as M
from engine.fixture import pins as PN
from engine.fixture import scheme as S
from engine.fixture import site as SI

table = M.pocket_table
WORDS = ("零件垂直落进仿形座的窝里，贴住窝底", "压在窝底托住的地方")
NAME = "仿形座"
EAR_MM = 4.0                                      # 装螺钉的矮耳在沉孔外面留多宽


def _p(name: str) -> float:
    return float(table()["params"][name]["value"])


def views(geom: Mapping) -> Iterator[EC.View]:
    """零件怎么朝上：每个够大的平面朝上、朝下各一次，再加三个坐标方向；面积大的先，同一个方向只试一次"""
    fs, by = geom["faces"], {}
    for f in fs:
        if f["surface"] == "plane":
            n = tuple(round(x, 4) + 0.0 for x in f["normal"])
            by[n] = by.get(n, 0.0) + f["area_mm2"]
    top = max(by.values(), default=0.0)
    ds = [n for n, a in sorted(by.items(), key=lambda q: (-round(q[1], 2), q[0])) if a >= _p("face_min_frac") * top]
    ds = [*(d for n in ds for d in (n, tuple(-x + 0.0 for x in n))), *(tuple(float(s * (k == a)) for k in range(3)) for a in (2, 1, 0) for s in (-1, 1))]
    seen: list[tuple] = []
    for down in ds:
        if any(sum(a * b for a, b in zip(down, o, strict=True)) > 1 - 1e-4 for o in seen):
            continue
        seen.append(down)
        m = _frame(down)
        fb = [EC._face_box(f, m) for f in fs]
        if any(b is None for b in fb):
            return
        z = min(b[0][2] for b in fb)
        cover = [A.Box(*(tuple(g(p[k] for p in q) for k in range(3)) for g in (min, max))) for b in geom["cover"]["boxes"] for q in [[S._rot(m, p) for p in itertools.product(*zip(*b, strict=True))]]]
        yield EC.View(geom, m, (0.0, 0.0, 0.0), [EC.End((0.0, 0.0), 0.0, 0.0, z, (), (), (z, z))], fb, cover)
        if len(seen) >= _p("view_max"):
            return


def _frame(down) -> tuple:
    """down 转到 -z 的旋转矩阵；沿坐标轴的用整数阵，斜的另外两轴取离坐标轴最近的"""
    if (m := S._frame(down, 2, -1.0)) is not None:
        return m
    r = math.sqrt(sum(x * x for x in down))
    w = tuple(-x / r for x in down)
    k = min(range(3), key=lambda q: abs(w[q]))
    e = [float(q == k) for q in range(3)]
    d = sum(a * b for a, b in zip(e, w, strict=True))
    u = [a - d * b for a, b in zip(e, w, strict=True)]
    s = math.sqrt(sum(x * x for x in u))
    u = tuple(x / s for x in u)
    return (u, (w[1] * u[2] - w[2] * u[1], w[2] * u[0] - w[0] * u[2], w[0] * u[1] - w[1] * u[0]), w)


class Under:
    """零件的下表面：每条竖线上从下往上的实体段，查过的记住"""

    def __init__(self, v: EC.View, firm):
        self.v, self.firm, self.up, self.got = v, firm, [v.m[2][k] for k in range(3)], {}

    def runs(self, x: float, y: float) -> list[tuple[float, float]]:
        k = (round(x, 3), round(y, 3))
        if k not in self.got:
            z0 = self.v.ends[0].z - 1.0
            self.got[k] = sorted((z0 + a, z0 + b) for a, b in self.firm.chords(self.firm._back(self.v, (x, y, z0)), self.up) if b - a > 0.05 and b > 0)
        return self.got[k]

    def low(self, x: float, y: float) -> float | None:
        r = self.runs(x, y)
        return r[0][0] if r else None


def seats(u: Under, step: float) -> tuple[list[tuple], list[tuple]]:
    """(窝底能托的点, 其中正上方能压的点)。托：下表面在那一小片是平的；压：竖线上只有一段实体、顶上是平面，离边够远。
    点 = (x, y, 压紧面高, 压紧面号, 短柱应力/单位力, 托的高)"""
    v, edge, r = u.v, _p("edge_mm"), _p("flat_mm")
    lo, hi = ([f(b[j][k] for b in v.fb) for k in (0, 1)] for j, f in ((0, min), (1, max)))
    rest, press = [], []
    n = [max(1, int((hi[k] - lo[k]) / step)) for k in (0, 1)]
    for i, j in itertools.product(range(n[0] + 1), range(n[1] + 1)):
        p = ((lo[0] + hi[0]) / 2 + (i - n[0] / 2) * step, (lo[1] + hi[1]) / 2 + (j - n[1] / 2) * step)
        z = u.low(*p)
        if z is None or any((q := u.low(p[0] + r * math.cos(g), p[1] + r * math.sin(g))) is None or abs(q - z) > 0.02 for g in (k * math.pi / 4 for k in range(8))):
            continue
        rest.append((*p, z))
        if len(u.runs(*p)) > 1:
            continue
        top = u.firm.column(v, p, EC.End(p, 0.0, 0.0, z, (), (), (z, z)), edge)
        if top is not None and math.isfinite(s := u.firm.stress(v, (*p, top[1], top[0]), z)):
            press.append((*p, top[1], top[0], s, z))
    press.sort(key=lambda q: (round(q[4], 6), q[0], q[1]))
    return rest, press


def walls(u: Under, H: float, screws: Sequence[tuple] = (), clear: float = 0.0) -> list[tuple]:
    """窝壁能顶的地方：零件的竖直侧面，座顶以下、往下没有更宽的地方（不然窝铣得比那里大，碰不到），
    后面的壁够厚、离装座的螺钉至少 clear。[(点, 朝零件里面的方向)]"""
    v, out = u.v, []
    for i, f in enumerate(v.geom["faces"]):
        z0, z1 = v.fb[i][0][2], min(v.fb[i][1][2], H - 0.3)
        if z1 - z0 < _p("wall_min_mm"):
            continue
        z = (z0 + z1) / 2
        if f["surface"] == "plane":
            n = S._rot(v.m, f["normal"])
            if abs(n[2]) > 1e-6:
                continue
            t = (-n[1], n[0])
            pts = [[a + b for a, b in zip(S._rot(v.m, p), v.off, strict=True)] for p in f["outline"]]
            ws, h = [p[0] * t[0] + p[1] * t[1] for p in pts], pts[0][0] * n[0] + pts[0][1] * n[1]
            cand = [((h * n[0] + w * t[0], h * n[1] + w * t[1], z), n) for q in SI.WALL_FRACS for w in [min(ws) + q * (max(ws) - min(ws))]]
        elif f["surface"] == "cylinder" and not f.get("inner") and abs(abs(S._rot(v.m, f["axis_dir"])[2]) - 1) < 1e-6:
            a, r = S._rot(v.m, f["axis_point"]), f["radius_mm"]
            cand = [((a[0] + v.off[0] + r * math.cos(g), a[1] + v.off[1] + r * math.sin(g), z), (math.cos(g), math.sin(g), 0.0)) for g in (math.radians(q) for q in range(0, 360, 15))]
            cand = [(p, n) for p, n in cand if all(v.fb[i][0][k] - 0.01 <= p[k] <= v.fb[i][1][k] + 0.01 for k in (0, 1))]
        else:
            continue
        for p, n in cand:
            if any(math.dist(p[:2], x) < clear for x in screws) or not u.firm.touch(v, p, (-n[0], -n[1], 0.0)):
                continue
            if all((q := u.low(p[0] + t_ * n[0], p[1] + t_ * n[1])) is None or q >= z for t_ in (0.3, 3.0, 6.0, 9.0, 12.0)):      # 外面近处又有零件的，那段壁是薄片，不算
                out.append((p, (-n[0], -n[1], 0.0)))
    return out


def pick_walls(ws: Sequence[tuple], c, L: float) -> list[tuple] | None:
    """挑靠点：头三个把水平位置和转角定得最稳，再补几个，让哪个方向推、往哪边转都有壁顶着"""
    row = lambda w: (w[1][0], w[1][1], ((w[0][0] - c[0]) * w[1][1] - (w[0][1] - c[1]) * w[1][0]) / L)
    rs = [row(w) for w in ws]
    keep: list[int] = []
    for g in (0, 180, 90, 270, 45, 225, 135, 315, 22, 202, 112, 292, 67, 247, 157, 337):      # 每个方向上推得最正的里面，左右转各留一个；对着的方向先
        d = (math.cos(math.radians(g)), math.sin(math.radians(g)))
        some = [i for i, r in enumerate(rs) if r[0] * d[0] + r[1] * d[1] > 0.92]
        for s in (1, -1):
            if some and (i := max(some, key=lambda i: (round(s * rs[i][2], 6), -i))) not in keep:
                keep.append(i)
    best = None
    for t in itertools.combinations(keep, 3):
        a, b, e = (rs[i] for i in t)
        det = abs(a[0] * (b[1] * e[2] - b[2] * e[1]) - a[1] * (b[0] * e[2] - b[2] * e[0]) + a[2] * (b[0] * e[1] - b[1] * e[0]))
        if best is None or det > best[0] + 1e-9:
            best = (det, t)
    if best is None or best[0] < _p("wall_det_min"):
        return None
    return [ws[i] for i in (*best[1], *(i for i in keep if i not in best[1]))][:int(_p("wall_max"))]


def _cells(u: Under, H: float) -> tuple[dict[tuple[int, int], float], set]:
    """座的形状：每格一个高。零件外面一圈壁到 H，零件底下到窝底（取一格里最低的）。只用来查碰撞和画图，实际照零件的下表面铣。另给零件底下是哪些格"""
    v, g, w = u.v, _p("cell_mm"), _p("rim_mm")
    lo, hi = ([f(b[j][k] for b in v.fb) for k in (0, 1)] for j, f in ((0, min), (1, max)))
    c, out, part = [(lo[k] + hi[k]) / 2 for k in (0, 1)], {}, set()
    n = [math.ceil(((hi[k] - lo[k]) / 2 + w) / g) for k in (0, 1)]
    for i, j in itertools.product(range(-n[0], n[0]), range(-n[1], n[1])):
        zs = [z for a, b in ((0.5, 0.5), (0.02, 0.02), (0.02, 0.98), (0.98, 0.02), (0.98, 0.98)) if (z := u.low(c[0] + (i + a) * g, c[1] + (j + b) * g)) is not None]
        if zs:
            part.add((i, j))
            out[i, j] = min(H, round(min(zs), 3) if max(zs) - min(zs) < 0.02 else math.floor((min(zs) - 0.01) / 2.0) * 2.0)      # 平的地方就是窝底，不平的取低一点
    k = math.ceil(w / g)
    for i, j in part:
        for a, b in itertools.product(range(-k, k + 1), repeat=2):
            if (i + a, j + b) not in out and math.hypot(a, b) * g <= w + 0.5 * g:
                out[i + a, j + b] = H
    return {q: h for q, h in out.items() if h > 0.5}, part


def _merge(cells: Mapping[tuple[int, int], float]) -> list[tuple[int, int, int, int, float]]:
    """一样高的格子并成长方形"""
    left, out = dict(cells), []
    for i, j in sorted(cells):
        if (i, j) not in left:
            continue
        h, b = left[i, j], j
        while left.get((i, b + 1)) == h:
            b += 1
        a = i
        while all(left.get((a + 1, q)) == h for q in range(j, b + 1)):
            a += 1
        for q in itertools.product(range(i, a + 1), range(j, b + 1)):
            del left[q]
        out.append((i, j, a + 1, b + 1, h))
    return out


def body(u: Under, H: float, plate, keep_off: Sequence[tuple], pl) -> tuple | str:
    """座本身：(元件, 外形方块, 螺钉位置)。螺钉头沉进座里，躲开托住压板的地方"""
    v, g = u.v, _p("cell_mm")
    lo, hi = ([f(b[j][k] for b in v.fb) for k in (0, 1)] for j, f in ((0, min), (1, max)))
    c, (cells, part) = [(lo[k] + hi[k]) / 2 for k in (0, 1)], _cells(u, H)
    d = F._plate_thread(plate)[2]
    dk = F.SHCS_HEAD_MM[d][0] + 1.0
    at = lambda q: (c[0] + (q[0] + 0.5) * g, c[1] + (q[1] + 0.5) * g)

    def disc(r: float) -> list[tuple[int, int]]:
        n = math.ceil(r / g)
        return [(i, j) for i, j in itertools.product(range(-n, n + 1), repeat=2) if math.hypot(i, j) * g <= r + 0.5 * g]
    hole, ear, near = disc(dk / 2 + 1.0), disc(dk / 2 + EAR_MM), disc(dk / 2 + 1.0 + g)
    # 沉孔整个落在窝底：打在壁上会把壁挖空（独立审查查出）
    ok = [q for q in cells if all((q[0] + i, q[1] + j) in part for i, j in hole) and all(math.dist(at(q), k[:2]) >= dk / 2 + _p("flat_mm") + 1.0 for k in keep_off)]
    scr: list[tuple] = []
    far = lambda some, sx, sy: max(some, key=lambda q: (sx * (at(q)[0] - c[0]) + sy * (at(q)[1] - c[1]), q))
    for sx, sy in ((-1, -1), (1, 1), (-1, 1), (1, -1)):
        if some := [q for q in ok if all(math.dist(at(q), x) >= 3 * d for x in scr)]:
            scr.append(at(far(some, sx, sy)))
    span = 0.4 * max(hi[0] - lo[0], hi[1] - lo[1])
    ears = 0
    if len(scr) < 2 or max(math.dist(x, y) for x, y in itertools.combinations(scr, 2)) < span:      # 窝底放不下，或者挤在一头：壁外面加矮耳
        solid = set(cells)
        rim = [q for q in {(i + a, j + b) for i, j in solid for a, b in ear} if q not in solid and all((q[0] + i, q[1] + j) not in solid for i, j in hole) and sum((q[0] + i, q[1] + j) in solid for i, j in near) >= 2]      # 紧挨着壁，连得上
        for sx, sy in ((-1, -1), (1, 1), (-1, 1), (1, -1)):
            some = [q for q in rim if all(math.dist(at(q), x) >= 3 * d for x in scr)]
            if not some or ears == 2 and len(scr) >= 3:
                continue
            q = far(some, sx, sy)
            scr.append(at(q))
            ears += 1
            to = min(solid, key=lambda s: (math.dist(s, q), s))
            for t_ in (0.0, 0.5, 1.0):                         # 从耳到壁一路连过去，和耳一样宽
                for i, j in ear:
                    cells.setdefault((round(q[0] + t_ * (to[0] - q[0])) + i, round(q[1] + t_ * (to[1] - q[1])) + j), EP.seat_flange(d))
    if len(scr) < 2:
        return "仿形座上放不下两颗装底板的螺钉"
    boxes = tuple(A.Box((c[0] + a * g, c[1] + b * g, 0.0), (c[0] + a2 * g, c[1] + b2 * g, h)) for a, b, a2, b2, h in _merge(cells))
    r = _p("flat_mm") / 2                                       # 托点周围已经查过是平的：窝底铣到正好，补成准确的高
    pads = tuple(A.Box((p[0] - r, p[1] - r, 0.0), (p[0] + r, p[1] + r, p[2])) for p in keep_off)
    size = tuple(max(b.hi[k] for b in boxes) - min(b.lo[k] for b in boxes) for k in (0, 1))
    tag = hashlib.sha256(repr(sorted(cells.items())).encode()).hexdigest()[:6]
    mk = EP.form_seat(size, H, tag, [(x - c[0], y - c[1]) for x, y in scr], plate)
    return mk.why if mk.comp is None else (mk, (*boxes, *pads), scr, c)


def _build(kind, v: EC.View, pts, plate, pl, pool, stops, z0: float, margin: float, cache_):
    sup, wall, (mk, boxes, scr, c), shift = kind
    dx, dy = v.off[0] - shift[0], v.off[1] - shift[1]
    mv = lambda p: (p[0] + dx, p[1] + dy, *p[2:])
    t, cid = EC.Try(), mk.comp["id"]
    t.made[cid] = mk.comp
    t.pieces.append(S.Piece(NAME, cid, "locating_plate", "locate", tuple(EC._cell(pl, *mv(s)) for s in scr), (c[0] + dx, c[1] + dy, 0.0), 0,
                            tuple(A.Box(mv(b.lo), mv(b.hi)) for b in boxes), NAME, True, mk.why))
    t.rows += [M.Row(f"窝底{k + 1}", "support", M.contact_of("rest_pad"), mv(p), (0.0, 0.0, 1.0), cid, "rest_pad", True, True) for k, p in enumerate(sup)]
    t.rows += [M.Row(f"窝壁{k + 1}", "locate", M.contact_of("stop"), mv(p), n, cid, "stop", k < 3, True, True) for k, (p, n) in enumerate(wall)]
    t.steps.append(f"仿形座 {S.short(cid)}（要做）：{len(scr)} 颗沉头的内六角螺钉装在底板上")
    t.geo.append("仿形座的窝和零件下表面：按几何保证（照零件的下表面铣），不按包络查；四周的间隙出图时定")
    st = EC._straps(t, v, [(*q[:5],) for _, q in pts], pool, plate, pl, cache_, (float(F.DRILL_LENGTHS[-1]), float(F.DRILL_WIDTHS[-1])))
    return st if isinstance(st, str) else (t, st)


def layouts(rest: Sequence[tuple], press: Sequence[tuple], m: int, cg, gap: float) -> list[tuple[tuple, tuple]]:
    """[(窝底的受力点, 压点)]：压点围得住重心的先；围不住的，窝底别处也托着，补上底面散开的几点"""
    out = SI.picks([], press, m, m, cg, gap) if m >= 3 else []
    wide = PN._spread(list(rest), 6)
    for t in SI._apart(press, m, gap):
        sup = tuple(dict.fromkeys([*((q[0], q[1], q[5]) for q in t), *wide]))
        if PN._margin([p[:2] for p in sup], cg) >= _p("cog_margin_mm") and all(t != o for _s, o in out):
            out.append((sup, t))
    return out[:int(_p("layout_try"))]


def place(fid: str, geom: Mapping, plates: Sequence[Mapping], comps: Mapping, stock: Mapping, cands: Mapping | None,
          hold: Callable[[S.Placement], float | None] | None = None, strap_force_n: float | None = None, series=False, need: float | None = None, firm=None) -> S.Placement:
    """按模板放件，参数同 site.place"""
    out, ent = S.Placement(fid), next(e for e in table()["entries"] if e["id"] == fid)
    if any(f["surface"] != "plane" and "bbox_mm" not in f for f in geom["faces"]) or not (geom.get("cover") or {}).get("boxes"):
        out.why.append(EC.NEED)
        return out
    if not geom.get("centroid_mm") or firm is None:
        out.why.append(F4.NO_COG if firm else "没给零件实体，下表面什么样查不了")
        return out
    pool, why, best, tried = S._pool(comps, cands), [], None, 0
    good = lambda: best is not None and (hold is None or need is not None and (best[0] or 0.0) >= need)
    vs = list(views(geom))
    for first, v0 in itertools.product(sorted((p for p in plates if F.is_drilled(p)), key=lambda p: F._plate_thread(p)[2]), vs):
        if good():
            break
        v0.exact = firm.hits
        d = F._plate_thread(first)[2]
        plate = F.drilled_plate(F.DRILL_LENGTHS[-1], F.DRILL_WIDTHS[-1], first).comp
        i = A.plate_info(plate)
        pl = replace(i, W=i.L, y0=i.x0, ny=i.nx, py=i.px)
        lo, hi = ([f(b[j][k] for b in v0.fb) for k in range(3)] for j, f in ((0, min), (1, max)))
        if max(hi[0] - lo[0], hi[1] - lo[1]) > _p("part_max_mm"):
            why.append("零件大，不做整块的仿形座")
            continue
        floor = float(EP._ceil5(F.SHCS_HEAD_MM[d][1] + 3.5))
        v = EC.moved(v0, (-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, floor - lo[2]))
        u, top = Under(v, firm), hi[2] - lo[2] + floor
        rest, press = seats(u, max(_p("grid_min_mm"), max(hi[0] - lo[0], hi[1] - lo[1]) / _p("grid_div")))
        if len(press) < 2:
            why.append("找不到两个上下一路是实体、窝底又托得住的压点")
            continue
        cg = S._rot(v.m, geom["centroid_mm"])
        cg = (cg[0] + v.off[0], cg[1] + v.off[1])
        cache_: dict = {"force_need_n": strap_force_n, "series": series}
        lim, known, bad = press[0][4] * _p("stress_band") + 1e-12, {}, 0
        for some in ([q for q in press if q[4] <= lim], press):
            got_, w = SI.strapped(v, some, int(_p("press_max")), pool, plate, pl, cache_, known)
            if w:
                why.append(w)
            for m in (4, 3, 2):
                for sup, pr in layouts(rest, [q for q in got_ if not q[6]], m, cg, 2 * d + 10.0):
                    H = round(min(min(q[2] for q in pr) - 1.5, top - _p("cut_mm")), 3)
                    if H < floor + _p("wall_min_mm"):
                        why.append("零件太薄，窝壁没有高度")
                        continue
                    b = body(u, H, plate, sup, pl)
                    if isinstance(b, str):
                        why.append(b)
                        continue
                    ws = pick_walls(walls(u, H, b[2], (F.SHCS_HEAD_MM[d][0] + 1.0) / 2 + 3.0), cg, max(hi[0] - lo[0], hi[1] - lo[1]) / 2)
                    if ws is None:
                        why.append("座顶以下没有够高的竖直侧面让窝壁顶住")
                        continue
                    r = [math.hypot(p[0] - cg[0], p[1] - cg[1]) or 1.0 for p in pr]
                    pts = [(v.ends[0], (*p[:4], ((p[0] - cg[0]) / q, (p[1] - cg[1]) / q))) for p, q in zip(pr, r, strict=True)]
                    got = EC._finish(fid, (sup, ws, b, v.off), v, pts, plate, pool, None, 0.0, cache_, _build, WORDS, pl)
                    tried += 1
                    if isinstance(got, str):
                        why.append(got)
                        bad += 1
                        if bad >= _p("fail_max"):
                            break
                        continue
                    s = hold(got) if hold else None
                    if (best is None or (s or 0.0) > (best[0] or 0.0) + 1e-6) and not (hit := firm.exact(got) if firm.exact else []):
                        best = (s, got)
                    elif best is None:
                        why.append(f"精确复核没过：{'；'.join(hit[:2])}")
                    if good():
                        break
                if good() or bad >= _p("fail_max"):
                    break
            if good() or len(some) == len(press) or bad >= _p("fail_max"):
                break
    if best is None:
        out.why += list(dict.fromkeys(why))[:6] or ["放不下"]
        return out
    low = best[1].part_boxes[0].lo[2]
    tall = max(b.hi[2] for p in best[1].pieces if p.name == NAME for b in p.boxes) - low
    if tall < _p("wall_note_mm"):
        best[1].notes.append(f"窝壁只顶住零件侧面下沿 {tall:.2g} mm 高：下沿要去毛刺、不许有大倒角，不然零件会骑到壁上；侧面压痕没有核")
    best[1].notes += [f"仿形座的模板（{fid}）：试了 {tried} 种摆法", ent["condition"]]
    return best[1]


__all__ = ["Under", "body", "layouts", "pick_walls", "place", "seats", "table", "views", "walls"]
