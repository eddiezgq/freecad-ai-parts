"""凑现成的孔（ADR-0260 S31）：零件往现有的底板上摆在哪，定位件、支承能落在最多的现成孔上。

纯函数：不联网、不调 AI、不读写文件。只用来排先后和挑选点；孔重不重合、离得够不够、伸不伸出板边，最后由 shelf.fit_plate 按成组底板的规则从头查。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from engine.fixture.groupplate import SAME_MM

AROUND_MM = 120.0            # 零件外面这么宽一圈里的孔，压板够得着
MAX_POSES = 6000             # 最多比几种摆法（多了隔着取）


@dataclass(frozen=True)
class Near:
    """选定的摆法：holes 是板上现有的孔，已换到零件的坐标里；d 孔径"""

    plate: str
    score: float
    holes: np.ndarray
    d: float
    feet: tuple = ()                # 别的零件的调高螺钉踩在哪 (x, y, 离孔中心至少多远)

    def _dist(self, p: Sequence[float]) -> float:
        return float(np.hypot(self.holes[:, 0] - p[0], self.holes[:, 1] - p[1]).min()) if len(self.holes) else math.inf

    def hit(self, p: Sequence[float]) -> bool:
        """这里已经有孔"""
        return self._dist(p) <= SAME_MM

    def bad(self, p: Sequence[float]) -> bool:
        """这里不能用：离现成的孔不到 2d 又不重合，或者在别人的调高螺钉脚底下"""
        return SAME_MM < self._dist(p) < 2.0 * self.d - 1e-6 or any(math.hypot(p[0] - x, p[1] - y) < r - 1e-6 for x, y, r in self.feet)

    def under(self, p: Sequence[float], r: float) -> bool:
        """调高螺钉的脚踩在这里，会踩到现成的孔"""
        return self._dist(p) < r - 1e-6

    def fresh(self, pts: Sequence[Sequence[float]]) -> int:
        """这几个孔里要新打几个"""
        return sum(not self.hit(p) for p in pts)


def pose(fixed: Sequence[Sequence[float]], spots: Sequence[Sequence[float]], box: Sequence[float], plates: Sequence[Mapping], d: float, k: int) -> Near | None:
    """fixed：定位件的孔；spots：能放支承的点；box：零件占地 (x0, y0, x1, y1)；plates：架上的底板；k：要几个支承。
    挑（定位件重合几个 + 支承能重合几个，最多算 k 个 + 周围的孔越多越好一点）最高的一种平移。一个孔都重合不了的返回 None"""
    F, S = np.array(fixed, float).reshape(-1, 2), np.array([p[:2] for p in spots], float).reshape(-1, 2)
    P, best = np.vstack([F, S]), None
    lo, hi = np.array(box[:2], float), np.array(box[2:], float)
    for b in plates:
        if float(b["thread"][1:]) != float(d) or not b["holes"] or not len(P):
            continue
        H = np.array([h[:2] for h in b["holes"]], float)
        tree, half = cKDTree(H), np.array(b["size_mm"][:2], float) / 2
        T = np.unique(np.round((H[:, None] - P[None]).reshape(-1, 2), 3), axis=0)
        T = T[np.all((T + lo >= -half) & (T + hi <= half), axis=1)]
        T = T[np.all((T[:, None] + F[None] >= -half + 2 * d) & (T[:, None] + F[None] <= half - 2 * d), axis=(1, 2))] if len(F) else T
        T = T[::max(1, math.ceil(len(T) / MAX_POSES))]
        for part in np.array_split(T, max(1, math.ceil(len(T) / 500))):
            if not len(part):
                continue
            q = tree.query(part[:, None] + P[None])[0]              # 每种平移、每个点离最近的现成孔多远
            f, s = q[:, :len(F)], q[:, len(F):]
            ok = ~np.any((f > SAME_MM) & (f < 2 * d - 1e-6), axis=1)
            near = np.all((H[None] >= part[:, None] + lo - AROUND_MM) & (H[None] <= part[:, None] + hi + AROUND_MM), axis=2).sum(axis=1)
            v = np.where(ok, (f <= SAME_MM).sum(axis=1) + np.minimum((s <= SAME_MM).sum(axis=1), k) + 0.01 * near, -1.0)
            i = int(np.argmax(v))
            if v[i] >= 1.0 and (best is None or v[i] > best.score + 1e-9):
                best = Near(str(b["id"]), float(v[i]), H - part[i], float(d), tuple((x - part[i][0], y - part[i][1], r) for x, y, r in b["feet"]))
    return best


__all__ = ["Near", "pose"]
