"""F9 接触刚度（ADR-0184 第 3 节；K. L. Johnson, Contact Mechanics, 1985）。纯函数。单位：mm、N、MPa。

- 平面接触（Boussinesq 刚性平底压头）：只有零件那一边是半空间，k_n = 2a·E_w/(1−ν_w²)，切向（Mindlin，不滑动初始）k_t = 8a·G_w/(2−ν_w)；
  元件那一边的柔度归本体（EA/L 或样本刚度），不再算一次。
- 球面接触（Hertz）：两边合成 1/E* = (1−ν₁²)/E₁ + (1−ν₂²)/E₂，非线性（见 elastic.Hertz）；切向 k_t = 8G*a，1/G* = (2−ν₁)/G₁ + (2−ν₂)/G₂。
- 元件本体：等截面块 k = EA/L；一柱里几件串联 1/k = Σ 1/kᵢ。
平面对平面的粗糙度、波纹度柔度和螺栓连接、结合面柔度都不算，交人给的不确定范围盖住。
"""

from __future__ import annotations

import math


def shear(e: float, nu: float) -> float:
    return e / (2.0 * (1.0 + nu))


def e_star(e1: float, nu1: float, e2: float, nu2: float) -> float:
    return 1.0 / ((1 - nu1 ** 2) / e1 + (1 - nu2 ** 2) / e2)


def g_star(e1: float, nu1: float, e2: float, nu2: float) -> float:
    return 1.0 / ((2 - nu1) / shear(e1, nu1) + (2 - nu2) / shear(e2, nu2))


def flat_normal(diameter_mm: float, e_w: float, nu_w: float) -> float:
    """平面接触、只算零件一边：2a·E_w/(1−ν_w²)"""
    return diameter_mm * e_w / (1 - nu_w ** 2)


def flat_tangential(diameter_mm: float, e_w: float, nu_w: float) -> float:
    """平面接触、只算零件一边：8a·G_w/(2−ν_w)"""
    return 4.0 * diameter_mm * shear(e_w, nu_w) / (2 - nu_w)


def hertz_radius(force_n: float, radius_mm: float, estar: float) -> float:
    """Hertz 接触半径 a = (3FR/(4E*))^{1/3}"""
    return (3.0 * force_n * radius_mm / (4.0 * estar)) ** (1.0 / 3.0)


def sphere_tangential(force_n: float, radius_mm: float, estar: float, gstar: float) -> float:
    """球面接触切向初始刚度 8G*a（a 随法向力变）"""
    return 8.0 * gstar * hertz_radius(force_n, radius_mm, estar)


def bar(e: float, area_mm2: float, length_mm: float) -> float:
    """等截面块沿轴向压缩：EA/L"""
    return e * area_mm2 / length_mm


def series(*ks: float | None) -> float | None:
    """串联；有一个 None（刚体）就略过它；全是 None 返回 None"""
    vals = [k for k in ks if k is not None]
    if not vals:
        return None
    if any(k <= 0 or not math.isfinite(k) for k in vals):
        raise ValueError("刚度要为正的有限数")
    return 1.0 / sum(1.0 / k for k in vals)
