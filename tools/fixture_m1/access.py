"""挡刀（ADR-0260 S33）：零件夹好以后从上面看，朝上的平面、孔，刀连半径下得去几成。

做法：把零件从上往下照成高度图（每格最高处多高），耳、压板、柱、螺柱按包围盒叠上去。
一层平面上，刀心能放的地方 = 刀的圆盖着的格子里没有比这层高的东西；刀心能放的地方外扩一个刀半径，就是铣得到的。
只看静止的刀柱（刀杆按和刀一样粗），不管刀长、刀柄。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from scipy.ndimage import distance_transform_edt

EPS = 0.05


def height_map(ray, lo: Sequence[float], hi: Sequence[float], step: float, room: float) -> tuple[np.ndarray, tuple[float, float]]:
    """零件（底板坐标）的高度图，没有料的格子是负无穷。ray(x, y) → 这条竖线上零件最高处，没碰到返回 None。room：四周多留多少"""
    x0, y0 = lo[0] - room, lo[1] - room
    nx, ny = (math.ceil((hi[k] - lo[k] + 2 * room) / step) for k in (0, 1))
    z = np.full((nx, ny), -np.inf)
    for i in range(nx):
        x = x0 + (i + 0.5) * step
        if lo[0] <= x <= hi[0]:
            for j in range(ny):
                y = y0 + (j + 0.5) * step
                if lo[1] <= y <= hi[1] and (t := ray(x, y)) is not None:
                    z[i, j] = t
    return z, (x0, y0)


def with_boxes(z: np.ndarray, at: tuple[float, float], step: float, boxes: Sequence) -> np.ndarray:
    out = z.copy()
    for lo, hi in boxes:
        a = [max(0, math.floor((lo[k] - at[k]) / step + 0.5)) for k in (0, 1)]
        b = [max(0, math.floor((hi[k] - at[k]) / step + 0.5)) for k in (0, 1)]
        s = out[a[0]:b[0], a[1]:b[1]]
        np.maximum(s, hi[2], out=s)
    return out


def reached(z: np.ndarray, face: np.ndarray, level: float, r: float) -> np.ndarray:
    """face 这些格子里，半径 r（按格数）的刀在 level 高度铣得到的"""
    high = np.pad(z > level + EPS, 1)
    free = distance_transform_edt(~high) > r if high.any() else np.ones_like(high)
    can = distance_transform_edt(~free) <= r if free.any() else np.zeros_like(high)
    return can[1:-1, 1:-1] & face


def share(z: np.ndarray, full: np.ndarray, step: float, level: float, d_mm: float) -> tuple[float, float] | None:
    """这一层平面：(没有夹具时铣得到几成, 夹好以后还剩其中的几成)。这层没有露出来的格子返回 None；本来就铣不到的不算在后一个数里"""
    face = np.abs(z - level) <= EPS
    if not face.any():
        return None
    r = d_mm / 2 / step
    a = reached(z, face, level, r)
    if not a.any():
        return 0.0, 1.0
    return float(a.sum() / face.sum()), float((reached(full, face, level, r) & a).sum() / a.sum())


__all__ = ["height_map", "reached", "share", "with_boxes"]
