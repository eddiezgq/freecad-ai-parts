"""定位板怎么装到底板上（ADR-0260 S16b，族 locating_plate_mount）。确定性，纯函数：不联网、不调用 AI、不读写文件。

夹具拼好以后再定这几个孔：4 颗沉头螺钉尽量靠四角，两个圆柱销离得尽量远。坐标都以底板中心为原点。
只给位置和规格，螺钉受力、定位板变形、销的剪切没有依据可校，不判。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass

FAMILY = "locating_plate_mount"
CSK_HEAD_MM = {8: (17.92, 4.96), 10: (22.40, 6.20), 12: (26.88, 7.44), 16: (33.60, 8.80)}      # boellhoff-iso10642：(头径最大理论值, 头高最大)
CSK_LENGTHS = (16, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 80, 90, 100)                    # 同上
CSK_FROM = {8: 16, 12: 20, 16: 30}         # R1：从多长起取
SCREWS, SCREWS_MIN = 4, 2                  # R1：要几颗；标准底板最少几颗
WALL_MM = 2.0                              # R3
HEAD_SPARE_MM = 0.5                        # R3
GROW_STEP_MM, GROW_MAX_MM = 5.0, 60.0      # R4
PAD_HALF_MM = 7.5                          # R3：支承垫按边长 15 的方块算
EPS = 1e-6
XY = tuple[float, float]
Rect = tuple[XY, XY]


@dataclass(frozen=True)
class Mount:
    d: int                                 # 螺纹公称直径
    screws: tuple[XY, ...] = ()
    dowels: tuple[XY, ...] = ()
    dowel_d: float = 0.0
    length: float | None = None            # 螺钉长
    missing: str = ""                      # 缺什么；空串就是齐了


def screw_length(d: int, thick: float, longest: bool = False) -> float | None:
    """R1：板厚 + 1.0d 到 板厚 + 2d 之间最短的一档；longest（标准底板，孔口有一段定位孔没有螺纹）取最长的"""
    ok = [float(x) for x in CSK_LENGTHS if x >= CSK_FROM.get(d, math.inf) and thick + d - EPS <= x <= thick + 2 * d + EPS]
    return (ok[-1] if longest else ok[0]) if ok else None


def _gap(c: XY, r: Rect) -> float:
    """点到长方形的距离，在里面是 0"""
    return math.hypot(max(r[0][0] - c[0], 0.0, c[0] - r[1][0]), max(r[0][1] - c[1], 0.0, c[1] - r[1][1]))


def _outside(rects: Sequence[Rect]) -> tuple[Rect, list[Rect]]:
    """(外包, 外包里没有板的那几格)：板开了让位缺口就不是整块"""
    xs, ys = (sorted({p[k] for r in rects for p in r}) for k in (0, 1))
    empty = []
    for (x0, x1), (y0, y1) in itertools.product(itertools.pairwise(xs), itertools.pairwise(ys)):
        c = ((x0 + x1) / 2, (y0 + y1) / 2)
        if not any(_gap(c, r) == 0.0 for r in rects):
            empty.append(((x0, y0), (x1, y1)))
    return ((xs[0], ys[0]), (xs[-1], ys[-1])), empty


def _fits(c: XY, r: float, box: Rect, empty, pins, pads) -> bool:
    """半径 r 的孔开在板上：到板边、缺口、定位销、支承垫都留够壁厚（R3）"""
    r += WALL_MM - EPS
    return (min(c[0] - box[0][0], box[1][0] - c[0], c[1] - box[0][1], box[1][1] - c[1]) >= r and all(_gap(c, e) >= r for e in empty)
            and all(math.dist(c, p) >= r + q for p, q in pins)
            and all(_gap(c, ((x - PAD_HALF_MM, y - PAD_HALF_MM), (x + PAD_HALF_MM, y + PAD_HALF_MM))) >= r for x, y in pads))


def _far_pair(pts: Sequence[XY], least: float) -> tuple[XY, ...]:
    """离得最远的两个点：最远的一对一定是各方向上最靠外的点，只在这些点里挑"""
    if len(pts) < 2:
        return ()
    ends = sorted(pts)
    if len(pts) > 72:
        dirs = [(math.cos(math.radians(k * 5)), math.sin(math.radians(k * 5))) for k in range(72)]
        ends = sorted({max(pts, key=lambda p, u=u: (round(p[0] * u[0] + p[1] * u[1], 6), p)) for u in dirs})
    a, b = max(itertools.combinations(ends, 2), key=lambda q: (round(math.dist(*q), 6), q))
    return (a, b) if math.dist(a, b) >= least - EPS else ()


def _corners(pts: Sequence[XY], box: Rect, n: int, least: float) -> tuple[XY, ...]:
    """每个角挑离它最近的一个，彼此不挤；角上挑不满再从剩下的里挑离已有的最远的"""
    out: list[XY] = []
    ok = lambda p: all(math.dist(p, q) >= least - EPS for q in out)
    for i, j in ((0, 0), (1, 1), (0, 1), (1, 0)):
        got = min((p for p in pts if ok(p)), key=lambda p: (round(math.dist(p, (box[i][0], box[j][1])), 6), p), default=None)
        if got is not None and len(out) < n:
            out.append(got)
    return tuple(sorted(out))


def choose(rects: Sequence[Rect], thick: float, d: int, dowel_d: float, screw_at: Sequence[XY], dowel_at: Sequence[XY], *,
           pins: Sequence[tuple[XY, float]] = (), pads: Sequence[XY] = (), least: float = 0.0, screws_min: int = SCREWS, longest: bool = False) -> Mount:
    """挑螺钉和销的位置。rects：定位板的外形（开缺口的几块）；screw_at、dowel_at：底板上许打孔（或现成有孔）的位置；
    pins：板上的定位销 (中心, 半径)；pads：支承垫中心；least：底板上两孔中心至少相距多少（标准底板的现成孔给 0）"""
    head, length = CSK_HEAD_MM.get(d), screw_length(d, thick, longest)
    if head is None or length is None:
        return Mount(d, missing=f"M{d} 沉头螺钉的尺寸或长度系列里没有合用的")
    if thick < head[1] + HEAD_SPARE_MM - EPS:
        return Mount(d, missing=f"板厚 {thick:g} mm 沉不下 M{d} 沉头（头高 {head[1]:g} mm）")
    box, empty = _outside(rects)
    rs, rd = head[0] / 2, dowel_d / 2
    ss = [p for p in screw_at if _fits(p, rs, box, empty, pins, pads)]
    dd = [p for p in dowel_at if _fits(p, rd, box, empty, pins, pads)]
    ss_gap, sd_gap, dd_gap = (max(least, a + b + WALL_MM) for a, b in ((rs, rs), (rs, rd), (rd, rd)))
    tries = []
    dw = _far_pair(dd, dd_gap)                                # 先放销（离得最远），再放螺钉
    tries.append((_corners([p for p in ss if all(math.dist(p, q) >= sd_gap - EPS for q in dw)], box, SCREWS, ss_gap), dw))
    for n in range(SCREWS, screws_min - 1, -1):               # 挤不下就先放螺钉，再放销
        sc = _corners(ss, box, n, ss_gap)
        tries.append((sc, _far_pair([p for p in dd if all(math.dist(p, q) >= sd_gap - EPS for q in sc)], dd_gap)))
    sc, dw = max(tries, key=lambda t: (len(t[1]) == 2 and len(t[0]) >= screws_min, len(t[0]) + len(t[1])))
    lack = [*([f"装板螺钉只放得下 {len(sc)} 颗，不到 {screws_min} 颗"] if len(sc) < screws_min else []), *(["两个定位销没有位置"] if len(dw) < 2 else [])]
    return Mount(d, sc, dw, dowel_d, length, "；".join(lack))


def grown(rects: Sequence[Rect], free, plate_half: XY):
    """R4：定位板往外加宽的各种做法，加的面积小的在前。free(长方形)：这块地方有没有别的件。逐个给出 (加宽后的外形, 四边各加多少)"""
    (x0, y0), (x1, y1) = _outside(rects)[0]
    n = round(GROW_MAX_MM / GROW_STEP_MM)
    w, h = x1 - x0, y1 - y0
    ways = sorted(((w + a + b) * (h + c + e) - w * h, a + b + c + e, (a, b, c, e))
                  for a, b, c, e in itertools.product([k * GROW_STEP_MM for k in range(n + 1)], repeat=4) if a + b + c + e > 0)
    for *_, (a, b, c, e) in ways:
        lo, hi = (x0 - a, y0 - c), (x1 + b, y1 + e)
        if max(-lo[0], hi[0]) > plate_half[0] + EPS or max(-lo[1], hi[1]) > plate_half[1] + EPS:
            continue
        add = [r for r, on in ((((lo[0], lo[1]), (x0, hi[1])), a), (((x1, lo[1]), (hi[0], hi[1])), b), (((x0, lo[1]), (x1, y0)), c), (((x0, y1), (x1, hi[1])), e)) if on]
        if all(free(r) for r in add):
            yield [*rects, *add], (a, b, c, e)
