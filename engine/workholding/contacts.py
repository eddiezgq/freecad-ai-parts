"""接触点（ADR-0164 第 3a 节）：定位点、支承点、销与孔的接触。

法向是单位向量，指向零件内部（定位件推零件的方向）。圆柱销在孔里按两个互相垂直的接触算，菱形销按一个
（法向垂直于两销连线）：round_pin、diamond_pin 按这个约定生成。销与孔按双向接触看待，F1 只判约束了哪些自由度。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from engine.workholding.linalg import Vec, cross, unit


@dataclass(frozen=True)
class Contact:
    name: str
    point: Vec
    normal: Vec
    face: str | None = None

    @staticmethod
    def make(name: str, point: Sequence[float], normal: Sequence[float], face: str | None = None) -> Contact:
        if len(point) != 3 or len(normal) != 3:
            raise ValueError(f"接触点 {name} 的位置和法向都要三个分量")
        if not all(math.isfinite(float(x)) for x in (*point, *normal)):
            raise ValueError(f"接触点 {name} 的位置或法向不是有限数")
        try:
            n = unit(tuple(float(x) for x in normal))
        except ValueError:
            raise ValueError(f"接触点 {name} 的法向是零向量") from None
        return Contact(name, tuple(float(x) for x in point), n, face)


def _perp(a: Vec) -> Vec:
    """与 a 垂直的一个单位向量"""
    ref = (1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)
    return unit(cross(a, ref))


def round_pin(name: str, center: Sequence[float], axis: Sequence[float]) -> list[Contact]:
    """圆柱销插在孔里：在销轴上取两个互相垂直、都与销轴垂直的接触"""
    ax = unit(tuple(float(x) for x in axis))
    u = _perp(ax)
    v = cross(ax, u)
    return [Contact.make(f"{name}-1", center, u), Contact.make(f"{name}-2", center, v)]


def diamond_pin(name: str, center: Sequence[float], axis: Sequence[float], toward: Sequence[float]) -> list[Contact]:
    """菱形销：只在垂直于“两销连线”的方向接触。toward 是从这个销指向另一个销（圆柱销）的向量"""
    ax = unit(tuple(float(x) for x in axis))
    line = tuple(float(x) for x in toward)
    try:
        n = unit(cross(ax, line))
    except ValueError:
        raise ValueError(f"菱形销 {name}：两销连线与销轴平行，定不出接触方向") from None
    return [Contact.make(name, center, n)]
