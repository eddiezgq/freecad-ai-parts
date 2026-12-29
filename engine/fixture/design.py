"""面向组合夹具的零件设计（ADR-0260 S32）：零件照夹具来改——三只工艺耳放在哪，孔该改到哪个标准直径。

纯函数：不联网、不调 AI、不读写文件；数从规则表 design-for-fixture 来，由调用方给。零件边上哪里接得住耳，由调用方量好了传进来。
耳的底面同高、侧面沿坐标轴，让支承、压板、侧定位柱有地方落；夹紧时落没落在耳上，要看算出来的方案（redesign.on_added）。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

MOST = 36           # 最多拿多少个候选位置两两组合（多了隔着取）
PER_VOLUME = 60.0   # 加的料占零件体积多一成，抵重心余量几毫米的十倍


@dataclass(frozen=True)
class Lug:
    """一只工艺耳：板面上的中心 (x, y)，占的盒子（零件坐标）"""

    at: tuple[float, float]
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]

    @property
    def volume(self) -> float:
        return math.prod(b - a for a, b in zip(self.lo, self.hi, strict=True))


def margin(p: Sequence[Sequence[float]], c: Sequence[float]) -> float:
    """c 在三角形 p 里离最近的边多远；在外面是负的；三点一线是负无穷"""
    area = (p[1][0] - p[0][0]) * (p[2][1] - p[0][1]) - (p[2][0] - p[0][0]) * (p[1][1] - p[0][1])
    if abs(area) < 1.0:
        return -math.inf
    s = 1.0 if area > 0 else -1.0
    return min(s * ((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / math.dist(a, b) for a, b in zip(p, (*p[1:], p[0]), strict=True))


def stance(cands: Sequence[Lug], cog: Sequence[float], width: float, volume: float, margin_min: float) -> tuple[float, tuple[Lug, ...]] | None:
    """三只耳放哪：重心围在里面、离边远，用料少。返回 (分, 三只耳)；围不住重心返回 None"""
    some, best = list(cands)[::max(1, math.ceil(len(cands) / MOST))], None
    for t in itertools.combinations(some, 3):
        p = [q.at for q in t]
        if min(math.dist(a, b) for a, b in itertools.combinations(p, 2)) < 1.5 * width:
            continue
        m = margin(p, cog)
        if m < margin_min:
            continue
        k = m - PER_VOLUME * sum(q.volume for q in t) / volume
        if best is None or k > best[0] + 1e-9:
            best = (k, t)
    return best


def near_standard(d: float, sizes: Sequence[float], tol: float = 1e-3) -> float | None:
    """这个孔径改到哪个标准直径：最近的一个（一样近取小的）；本来就是标准的返回 None"""
    s = min(sizes, key=lambda q: (round(abs(q - d), 6), q))
    return None if abs(s - d) <= tol else float(s)


def share(before: float, after: float) -> float:
    """加的料占原来体积多少"""
    return (after - before) / before


def params(table: Mapping) -> dict:
    return {k: v["value"] for k, v in table["params"].items()}


__all__ = ["Lug", "margin", "near_standard", "params", "share", "stance"]


def filled(hits: Sequence[float], length: float) -> float:
    """一条从外面伸进来的线，进了料又出来以后，还有多长落在零件里面的空处（孔、内腔）。hits：依次穿过表面的地方"""
    h = sorted(x for x in hits if x <= length)
    return sum((h[i + 1] if i + 1 < len(h) else length) - h[i] for i in range(1, len(h), 2))
