"""车削理论表面粗糙度（牙尖在刀尖圆弧上）：Ra 的闭式与按 Ra 反求进给上限（CAM 书第 4 章命题 4.7.2、第 32 章式 32.5.1；ADR-0106 末节 ADR-0162 实现①）。

只是几何：牙形是半径 r 的圆弧，相邻两转的牙形相交；只管 f ≤ 2·r 的情形（牙尖在刀尖圆弧上）。
副偏角、刀尖磨损、积屑瘤、振动都没算，所以实际 Ra 只会更差——起草时进给再乘余量 MARGIN。
"""

from __future__ import annotations

import math

MARGIN = 0.8        # 起草取进给上限的 0.8 倍（书 F.32.3 第 6 条：“圆弧式偏保守，可用数值牙形并乘 0.8 的余量”）


def _F(x: float, r: float) -> float:
    """∫₀ˣ √(r² − t²) dt"""
    return (x * math.sqrt(r * r - x * x) + r * r * math.asin(x / r)) / 2


def ra_um(f: float, r: float) -> float:
    """进给 f（mm/r）、刀尖圆弧 r（mm）下的理论 Ra（μm）；f 必须在 (0, 2r] 内"""
    if not (f > 0 and r > 0 and f <= 2 * r):
        raise ValueError("f 要在 (0, 2r] 内，r > 0")
    ybar = r - 2.0 / f * _F(f / 2, r)                       # 牙形平均高度
    x0 = math.sqrt(r * r - (r - ybar) ** 2)                 # 牙形与中线的交点
    return 1000.0 * 4.0 / f * (_F(x0, r) - (r - ybar) * x0)


def f_for_ra(ra_target_um: float, r: float) -> float:
    """理论 Ra 不超过 ra_target_um 的最大进给（mm/r；二分求 ra_um 的逆）"""
    if not (ra_target_um > 0 and r > 0):
        raise ValueError("Ra 与刀尖圆弧都要大于 0")
    lo, hi = 1e-9, 2 * r
    if ra_um(hi, r) <= ra_target_um:
        return hi
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if ra_um(mid, r) < ra_target_um:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)
