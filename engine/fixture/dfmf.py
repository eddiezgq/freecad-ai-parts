"""面向成组夹具的设计（ADR-0210）：定位基准按组合夹具系统（底板孔系 + 元件库）来定，拼装之前先查。

两层：
- 点在基准面上放哪儿是夹具设计这边定的：直接按孔距模数取点——底面三点、侧面点顺着底板方向的坐标都落在同一张
  孔距网格上（同一个偏置），零件平移到底面点对上孔时，侧面点也正好在孔排线上；侧面点的高度取在库里元件顶得到的
  高度上（零件底面离底板 z0 时，挡块接触面的高度范围、可调挡块顶丝孔的高度）。
- 面本身满足不了（面上放不下这样的点、高度怎么取都够不到）：判不通过，给出具体的修改建议（交问渠），不去搜。

纯函数：只用孔距和元件库里的数，不联网、不调用 AI。"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from engine.fixture import assemble as A
from engine.fixture import zone2d as Z
from engine.workholding.faces import Face, _axes, _edge_distance, _inside
from engine.workholding.linalg import dot, sub

OFFSET_STEPS = 10          # 网格偏置在一个孔距内试几个（每个方向）
H_SAMPLES = 5              # 挡块接触面高度范围内取几个高度试
EPS = 1e-6


@dataclass(frozen=True)
class Reach:
    """一块底板、一种支承高度下，侧面能顶到的高度"""

    plate: str
    area: float
    z0: float                                       # 零件底面离底板顶面（支承顶面）
    side: tuple[tuple[float, float], ...]           # 侧面元件能顶到的高度（离底板）：挡块接触面是区间，可调挡块顶丝孔是一点


def pitch_of(plates: Sequence[Mapping]) -> float | None:
    """所有底板孔距相同且 x、y 相同时返回孔距，否则 None（不按模数取点）"""
    ps = set()
    for pc in plates:
        try:
            pl = A.plate_info(pc)
        except (KeyError, TypeError):
            continue
        ps.add((round(pl.px, 6), round(pl.py, 6)))
    if len(ps) != 1:
        return None
    px, py = next(iter(ps))
    return px if abs(px - py) < EPS else None


def reaches(plates: Sequence[Mapping], comps: Mapping[str, Mapping], stock: Mapping[str, int]) -> list[Reach]:
    """元件库在各块底板上能做到的“支承高度 → 侧面高度”，底板从小到大、支承从低到高"""
    out = []
    dummy = A.Part("零件", [A.Box((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))])
    for pc in plates:
        try:
            pl = A.plate_info(pc)
        except (KeyError, TypeError):
            continue
        s = A._Search(pl, A.Problem(dummy, [], [], dict(stock), dict(comps)))
        z0s = {round(sh.top.origin[2] + sh.top.elem.H, 6) for sh in s.shapes["rigid"] + s.shapes["pad"]}
        for sh in s.shapes["adjust"]:
            z0s |= {round(sh.height + a, 6) for a in sh.top.elem.adjust}
        side = set()
        for sh in s.shapes["side"]:
            b = sh.top.box()
            side.add((round(b.lo[2], 6), round(b.hi[2], 6)))
        for sh in s.shapes.get("adjstop", []):             # 可调挡块（ADR-0207）：顶丝孔高度
            side |= {(round(sh.top.origin[2] + h, 6),) * 2 for h in sh.top.elem.adj[2]}
        for z0 in sorted(z0s):
            if z0 > EPS and side:
                out.append(Reach(pl.comp_id, pl.L * pl.W, z0, tuple(sorted(side))))
    return sorted(out, key=lambda r: (r.area, r.z0))


# ---------------------------------------------------------------- 面上的点
class _FaceGeo:
    def __init__(self, face: Face, margin: float):
        self.f, self.margin = face, margin
        self.u, self.v = _axes(face.normal)
        self.outer = [self.flat(p) for p in face.outline]
        self.holes = [[self.flat(p) for p in h] for h in face.holes]
        self.lo = tuple(min(p[k] for p in face.outline) for k in range(3))
        self.hi = tuple(max(p[k] for p in face.outline) for k in range(3))
        self.kn = max(range(3), key=lambda k: abs(face.normal[k]))

    def flat(self, p):
        d = sub(p, self.f.origin)
        return dot(d, self.u), dot(d, self.v)

    def room(self, p) -> float:
        q = self.flat(p)
        return min([_edge_distance(q, self.outer)] + [_edge_distance(q, h) for h in self.holes])

    def ok(self, p) -> bool:
        q = self.flat(p)
        if not _inside(q, self.outer) or _edge_distance(q, self.outer) < self.margin - EPS:
            return False
        return not any(_inside(q, h) or _edge_distance(q, h) < self.margin - EPS for h in self.holes)

    def grid(self, k: int, off: float, pitch: float) -> list[float]:
        """沿坐标轴 k、≡ off（mod 孔距）的取值"""
        a = math.ceil((self.lo[k] - off) / pitch - EPS)
        b = math.floor((self.hi[k] - off) / pitch + EPS)
        return [off + i * pitch for i in range(a, b + 1)]


def _r(p) -> tuple[float, float, float]:
    return tuple(round(x, 6) + 0.0 for x in p)


def _tri_area(a, b, c, ka, kb) -> float:
    return abs((b[ka] - a[ka]) * (c[kb] - a[kb]) - (c[ka] - a[ka]) * (b[kb] - a[kb])) / 2


def bottom_points(g: _FaceGeo, ka: int, kb: int, off: tuple[float, float], pitch: float, cover=None, cover_margin: float = 0.0,
                  under: bool = False):
    """底面：网格点里围成三角形面积最大的三点；放不下三点返回 None。给了 cover（压紧面投到 (ka, kb) 平面的多边形）时，
    先在“向里缩 cover_margin 后盖得住某块压紧面”的三角形里取面积最大的，没有再不管 cover（ADR-0260 S5 第七步）。
    under：改成先比“有几块压紧面的形心落在三角形里（离边不小于 UNDER_MM）”再比面积，支承会移到压板下面（ADR-0260 S12）"""
    plane = g.f.origin[g.kn]
    pts = []
    for x in g.grid(ka, off[0], pitch):
        for y in g.grid(kb, off[1], pitch):
            p = [0.0, 0.0, 0.0]
            p[ka], p[kb], p[g.kn] = x, y, plane
            if g.ok(p):
                pts.append(_r(p))
    if len(pts) < 3:
        return None
    if under and cover:
        return _under(pts, ka, kb, cover)
    hull = _hull2(pts, ka, kb)
    best = max(itertools.combinations(hull, 3), key=lambda t: _tri_area(*t, ka, kb), default=None)
    if best is None or _tri_area(*best, ka, kb) <= EPS:
        return None
    hit = False
    if cover:
        for t in sorted(itertools.combinations(hull, 3), key=lambda t: _tri_area(*t, ka, kb), reverse=True)[:2000]:   # 同 realpart.COVER_TRIES
            if _tri_area(*t, ka, kb) <= EPS:
                break
            if Z.covers([(q[ka], q[kb]) for q in t], cover, cover_margin):
                best, hit = t, True
                break
    return list(best), _tri_area(*best, ka, kb), hit


UNDER_MM = 3.0         # 压紧面形心离支承三角形的边至少这么多才算“压在支承范围里”（设计选择）


def _centroid(poly) -> tuple[float, float]:
    a = cx = cy = 0.0
    x0, y0 = poly[0]
    for (x1, y1), (x2, y2) in zip(poly, [*poly[1:], poly[0]], strict=True):
        w = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        a, cx, cy = a + w, cx + w * (x0 + x1 + x2) / 3.0, cy + w * (y0 + y1 + y2) / 3.0
    return (cx / a, cy / a) if abs(a) > EPS else (x0, y0)


def _edge_gap(p, tri) -> float:
    """点到三角形三条边的最小距离，在外面为负"""
    (x1, y1), (x2, y2), (x3, y3) = tri
    s = 1.0 if (x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1) > 0 else -1.0
    return min(s * ((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) / math.hypot(b[0] - a[0], b[1] - a[1])
               for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])))


def _under(pts, ka, kb, cover):
    """最外一圈的格点里取三点：围住的压紧面形心最多，同样多时面积最大，面积也一样时围住的形心离边最远（ADR-0260 S13）。返回同 bottom_points，第三项是围住几块"""
    lo = [min(p[k] for p in pts) for k in (ka, kb)]
    hi = [max(p[k] for p in pts) for k in (ka, kb)]
    rim = sorted({p for p in map(tuple, pts) if p[ka] in (lo[0], hi[0]) or p[kb] in (lo[1], hi[1])} | set(map(tuple, _hull2(pts, ka, kb))))
    cs = [_centroid(c) for c in cover]
    best = None
    for t in itertools.combinations(rim, 3):
        area = _tri_area(*t, ka, kb)
        if area <= EPS:
            continue
        tri = [(q[ka], q[kb]) for q in t]
        inside = [d for c in cs if (d := _edge_gap(c, tri)) >= UNDER_MM - EPS]
        key = (len(inside), round(area, 3), min(inside, default=0.0))
        if best is None or key > best[0]:
            best = (key, t)
    return None if best is None else (list(best[1]), best[0][1], best[0][0])


def _hull2(pts, ka, kb):
    """二维凸包（按 ka、kb 两个坐标）"""
    ps = sorted(set(pts), key=lambda p: (p[ka], p[kb]))
    if len(ps) <= 3:
        return ps

    def cross(o, a, b):
        return (a[ka] - o[ka]) * (b[kb] - o[kb]) - (a[kb] - o[kb]) * (b[ka] - o[ka])
    lo, up = [], []
    for p in ps:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    for p in reversed(ps):
        while len(up) >= 2 and cross(up[-2], up[-1], p) <= 0:
            up.pop()
        up.append(p)
    return lo[:-1] + up[:-1]


def line_points(g: _FaceGeo, n: int, k_along: int, off: float, pitch: float, kv: int, zv: float):
    """侧面：高度坐标 kv 取 zv，沿 k_along 落在网格上的点；2 点取拉得最开的一对，1 点取离边最远的。放不下返回 None"""
    pts = []
    for x in g.grid(k_along, off, pitch):
        p = [0.0, 0.0, 0.0]
        p[k_along], p[kv], p[g.kn] = x, zv, g.f.origin[g.kn]
        if g.ok(p):
            pts.append(_r(p))
    if len(pts) < n:
        return None
    if n == 2:
        return [min(pts, key=lambda p: p[k_along]), max(pts, key=lambda p: p[k_along])]
    return [max(pts, key=g.room)]


# ---------------------------------------------------------------- 取点 + 查高度
@dataclass
class Plan:
    """取点结果：points[i] 对应 faces[i]（第一、第二、第三基准面），reach 是按哪块底板、哪种支承高度取的侧面高度"""

    points: list[list[tuple[float, float, float]]] | None
    reach: Reach | None
    offset: tuple[float, float] | None
    findings: list[tuple[str, str]]                 # (状态, 说明)


def plan(faces: Sequence[Face], margin: float, pitch: float, rs: Sequence[Reach], cover=None, cover_margin: float = 0.0,
         under: bool = False, pad_rs: Sequence[float] = ()) -> Plan:
    """faces：第一（底面，3 点）、第二（侧面，2 点，沿第一、第二基准面交线方向拉开）、第三（侧面，1 点）基准面。
    先按库里能顶到的侧面高度取点（底板从小到大、支承从低到高，第一个三个面都取得到点的为准）；取不到就按面内拉开最大
    取网格点，并判不通过、给出修改建议。
    under 时先让底面点离面边、孔边不小于支承工作面半径（整个面压得住）：pad_rs 从大到小试，围住的压紧面不变少的第一种就用；都变少就退回 margin（ADR-0260 S13）"""
    n1 = faces[0].normal
    kv = max(range(3), key=lambda k: abs(n1[k]))
    ka, kb = [k for k in range(3) if k != kv]
    up = -1.0 if n1[kv] > 0 else 1.0                     # 零件“往上”是第一基准面外法向的反方向
    base = faces[0].origin[kv]
    geo = [_FaceGeo(f, margin) for f in faces]
    if skew := [f.id for f in faces[1:] if all(abs(f.normal[k]) >= 0.5 for k in (ka, kb))]:      # 45° 左右的斜侧面：挡块排线只沿坐标轴（ADR-0260 S30）
        return Plan(None, None, None, [("fail", f"侧面基准 {'、'.join(skew)} 是斜的，不沿底板的孔排线，这里的挡块摆不了")])
    along2 = next(k for k in (ka, kb) if abs(faces[1].normal[k]) < 0.5)
    along3 = next(k for k in (ka, kb) if abs(faces[2].normal[k]) < 0.5)
    offs = [(i * pitch / OFFSET_STEPS, j * pitch / OFFSET_STEPS) for i in range(OFFSET_STEPS) for j in range(OFFSET_STEPS)]

    def coord(axis, off):
        return off[0] if axis == ka else off[1]

    def h_range(g: _FaceGeo):
        return sorted(((g.lo[kv] - base) * up, (g.hi[kv] - base) * up))

    def bottom(g):
        return {off: got for off in offs if (got := bottom_points(g, ka, kb, off, pitch, cover, cover_margin, under))}
    bottoms = bottom(geo[0])
    if under:
        most = max((b[2] for b in bottoms.values()), default=0)
        for r in sorted({r for r in pad_rs if r > margin}, reverse=True):
            full = {off: b for off, b in bottom(_FaceGeo(faces[0], r)).items() if b[2] >= most}
            if full:
                bottoms = full
                break
    if not bottoms:
        return Plan(None, None, None, [("fail", f"底面 {faces[0].id} 上放不下 3 个落在孔距 {pitch:g} 网格上、离边 ≥ {margin:g} mm 的点")])

    def side_hs(r: Reach, g: _FaceGeo) -> list[float]:
        lo, hi = h_range(g)
        hs = []
        for a, b in r.side:
            a, b = max(a - r.z0, lo), min(b - r.z0, hi)
            if a > b + EPS:
                continue
            hs += [a] if b - a < EPS else [a + (b - a) * (i + 0.5) / H_SAMPLES for i in range(H_SAMPLES)]
        return hs

    for r in rs:
        h2, h3 = side_hs(r, geo[1]), side_hs(r, geo[2])
        if not h2 or not h3:
            continue
        best = None
        for off, (bp, area, hit) in bottoms.items():
            s2 = _best_line(geo[1], 2, along2, coord(along2, off), pitch, kv, base, up, h2)
            if s2 is None:
                continue
            s3 = _best_line(geo[2], 1, along3, coord(along3, off), pitch, kv, base, up, h3)
            if s3 is None:
                continue
            key = (hit, area, abs(s2[1][0][along2] - s2[1][1][along2]))   # 盖得住压紧面的先（ADR-0260 S5 第七步）
            if best is None or key > best[0]:
                best = (key, off, [bp, s2[1], s3[1]])
        if best is not None:
            _, off, pts = best
            hs = sorted({round((p[kv] - base) * up, 3) for p in pts[1] + pts[2]})
            grid = (f"定位点按孔距 {pitch:g} 取在同一张网格上（偏置 {off[0]:g}、{off[1]:g} mm）："
                    f"底面点对上孔时，侧面点也在孔排线上")
            high = (f"侧面点离零件底面 {'、'.join(f'{h:g}' for h in hs)} mm，在库里元件顶得到的高度上"
                    f"（底板 {r.plate}，零件底面离底板 {r.z0:g} mm）")
            return Plan(pts, r, off, [("pass", grid), ("pass", high)])
    # 高度怎么取都够不到：按面内拉开最大取网格点，判不通过、给建议
    off, (bp, _, _) = max(bottoms.items(), key=lambda kv_: (kv_[1][2], kv_[1][1]))
    pts = [bp]
    out = []
    both = "孔排线落不到面上" if any(side_hs(r, geo[1]) and side_hs(r, geo[2]) for r in rs) else "两个侧面要的元件高度凑不到同一块底板、同一个支承高度上"
    for g, n, along, name in ((geo[1], 2, along2, "第二"), (geo[2], 1, along3, "第三")):
        lo, hi = h_range(g)
        lo, hi = lo + margin, hi - margin                 # 点离面边不小于余量：能放点的高度
        mid = (lo + hi) / 2
        got = _best_line(g, n, along, coord(along, off), pitch, kv, base, up, [mid])
        pts.append(got[1] if got else None)
        out.append(("fail", _height_advice(name, g.f.id, lo, hi, rs, both)))
    return Plan(pts if all(pts) else None, None, off, out)


def _best_line(g, n, along, off, pitch, kv, base, up, hs):
    """在候选高度 hs 里取第一个放得下点的；2 点按拉得最开的高度"""
    best = None
    for h in hs:
        got = line_points(g, n, along, off, pitch, kv, base + h / up)
        if got is None:
            continue
        spread = abs(got[0][along] - got[-1][along])
        if best is None or spread > best[0]:
            best = (spread, got)
    return best


def _height_advice(name: str, fid: str, lo: float, hi: float, rs: Sequence[Reach], both: str = "孔排线落不到这个面上") -> str:
    """侧面高度够不到时的修改建议：这个面离零件底面 lo–hi mm，库里元件在各种支承高度下能顶到的高度"""
    cands = []
    for r in rs:
        for a, b in r.side:
            a, b = a - r.z0, b - r.z0
            if b < -EPS:
                continue
            gap = lo - b if b < lo else (a - hi if a > hi else 0.0)
            cands.append((gap, a, b, r))
    if not cands:
        return f"{name}基准面 {fid}（离零件底面 {lo:.4g}–{hi:.4g} mm）：库里没有能顶侧面的元件"
    gap, a, b, r = min(cands, key=lambda c: (c[0], c[3].area, c[3].z0))
    reach = f"{a:.4g} mm" if abs(b - a) < EPS else f"{a:.4g}–{b:.4g} mm"
    if gap <= EPS:                                        # 单看高度够得到：卡在别处，不许说“差 0 mm，要抬高”
        return (f"{name}基准面 {fid} 单看高度顶得到（能放点的高度离零件底面 {lo:.4g}–{hi:.4g} mm，库里元件能顶到 {reach}），但{both}："
                f"底面三个点对上底板的孔以后，侧面没有合用的落脚处")
    if b < lo:
        how = f"建议把这个基准面放低到离零件底面 {b:.4g} mm 以内，或给这个点的挡块垫高 {lo - b:.4g} mm 以上"
    else:
        how = f"建议把这个基准面抬高到离零件底面 {a:.4g} mm 以上，或用更矮的支承让零件放低 {a - hi:.4g} mm 以上"
    return (f"{name}基准面 {fid} 能放点的高度离零件底面 {lo:.4g}–{hi:.4g} mm，库里元件最接近的能顶到 {reach}（差 {gap:.3g} mm；"
            f"底板 {r.plate}，零件底面离底板 {r.z0:g} mm）：{how}")
