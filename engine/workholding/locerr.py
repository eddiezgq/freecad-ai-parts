"""F7 定位误差：教材公式（ADR-0164 第 13.2、13.2.1 节）。纯函数，不联网、不调 LLM、不读数据库。

定位误差 ΔD = ΔB（基准不重合误差）± ΔY（基准位移误差）：同一批零件里，工序基准沿工序尺寸方向的最大变动量。
公式从问渠数字工厂 `factory/digital/hub/tolerance.py`（问渠提交 0e6f288）移植，同一组输入两边算的数一致
（`tests/test_f7_locerr.py` 里记着问渠算出的数）。一般布局用雅可比法（`locjac.py`），标准情况两套算出同一个数。

单位 mm，角度度。偏差都是相对基本尺寸的（上偏差、下偏差），公差 = 上 − 下。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from engine.result import FAIL, PASS, UNKNOWN, WARN, Finding

CHECK = "locating_error"
FRACTION = 1 / 3
RULE = ("教材经验判据：定位误差不超过工序公差的三分之一，给加工和测量留余地"
        "（ADR-0164 第 13.2.1 节第 2 条，Eddie 2026-12-04 定）")


def _tol3(t: Sequence[float], what: str) -> tuple[float, float, float]:
    if len(t) != 3:
        raise ValueError(f"{what} 要写成（基本尺寸, 上偏差, 下偏差）")
    n, es, ei = (float(x) for x in t)
    if not all(math.isfinite(x) for x in (n, es, ei)) or n <= 0 or es < ei:
        raise ValueError(f"{what} 不对：基本尺寸要为正，上偏差不小于下偏差（{t}）")
    return n, es, ei


# ---------------------------------------------------------------- 尺寸链（ΔB 用）
@dataclass(frozen=True)
class Link:
    """尺寸链的组成环：基本尺寸、上下偏差，增环 +1 / 减环 −1。"""

    name: str
    nominal: float
    es: float = 0.0
    ei: float = 0.0
    sense: int = +1

    @property
    def T(self) -> float:  # 教材记号
        return self.es - self.ei


def extreme(links: Sequence[Link]) -> tuple[float, float, float]:
    """极值法求封闭环：(基本尺寸, 上偏差, 下偏差)。A0 = Σ增 − Σ减；ES0 = Σ增ES − Σ减EI；EI0 = Σ增EI − Σ减ES。"""
    a0 = sum(lk.sense * lk.nominal for lk in links)
    es = sum(lk.es if lk.sense > 0 else -lk.ei for lk in links)
    ei = sum(lk.ei if lk.sense > 0 else -lk.es for lk in links)
    return a0, es, ei


def datum_mismatch(links: Sequence[Link]) -> float:
    """基准不重合误差 ΔB：联系设计基准与定位基准的各尺寸的公差之和（极值法）。"""
    return sum(lk.T for lk in links)


def locate_error(d_b: float, d_y: float, same_dir: bool = True) -> float:
    """ΔD = ΔB ± ΔY：两者由同一个误差源引起、使工序基准同向移动时相加，反向时相减（取绝对值）；
    来自不同误差源时按同向（相加）算。"""
    return d_b + d_y if same_dir else abs(d_b - d_y)


# ---------------------------------------------------------------- V 形块
def v_block(td: float, alpha_deg: float = 90.0, measure: str = "center") -> float:
    """外圆在 V 形块上定位，直径公差 Td 引起的定位误差（工序尺寸沿 V 形块对称面方向）。

    工序基准是轴心 ΔY = Td / (2 sin(α/2))；上母线 ΔY + Td/2；下母线 ΔY − Td/2（下母线的基准不重合与基准位移反向）。"""
    if not (td >= 0 and 0 < alpha_deg < 180):
        raise ValueError("直径公差要不小于 0，V 形块夹角在 0°–180° 之间")
    dy = td / (2 * math.sin(math.radians(alpha_deg) / 2))
    try:
        return {"center": dy, "top": dy + td / 2, "bottom": dy - td / 2}[measure]
    except KeyError:
        raise ValueError(f"工序基准只能是 center、top、bottom：{measure}") from None


def v_block_contact(radius: float, alpha_deg: float = 90.0, wear_left: float = 0.0, wear_right: float = 0.0) -> tuple[float, float]:
    """按接触几何求圆柱在 V 形块上的中心（不用公式，核对用）。V 形块顶点在原点、对称面为 y 轴；工作面磨损沿法向后退。"""
    h = math.radians(alpha_deg) / 2
    nl = (math.cos(h), math.sin(h))
    nr = (-math.cos(h), math.sin(h))
    bl, br = radius - wear_left, radius - wear_right
    det = nl[0] * nr[1] - nl[1] * nr[0]
    return (bl * nr[1] - nl[1] * br) / det, (nl[0] * br - bl * nr[0]) / det


# ---------------------------------------------------------------- 销与孔
def pin_clearance(hole: Sequence[float], pin: Sequence[float], contact: str = "any") -> float:
    """孔套在圆柱销（心轴）上，间隙配合引起的基准位移误差。hole、pin = (基本尺寸, 上偏差, 下偏差)。

    contact="any"：孔可以偏向任意方向，ΔY = Xmax = Dmax − dmin；
    contact="one"：总靠向同一侧（重力或夹紧力单向），ΔY = (TD + Td)/2。"""
    dn, des, dei = _tol3(hole, "孔")
    pn, pes, pei = _tol3(pin, "销")
    if (dn + dei) < (pn + pes) - 1e-12:
        raise ValueError(f"孔最小 {dn + dei:g} 小于销最大 {pn + pes:g}：不是间隙配合，装不进")
    if contact == "one":
        return ((des - dei) + (pes - pei)) / 2
    if contact != "any":
        raise ValueError(f"contact 只能是 any 或 one：{contact}")
    return (dn + des) - (pn + pei)


def two_pins(length: float, hole1: Sequence[float], pin1: Sequence[float], x2max: float) -> dict:
    """一面两销（圆柱销 + 削边销）：圆柱销处的最大间隙 X1max、削边销方向的最大间隙 X2max、最大转角 Δθ。

    Δθ = arctan((X1max + X2max) / (2L))，两孔偏向相反时最大；转角是 ±Δθ（变动范围 2Δθ）。"""
    if not (length > 0 and x2max >= 0):
        raise ValueError("两销中心距要为正，削边销间隙不小于 0")
    x1 = pin_clearance(hole1, pin1)
    th = math.degrees(math.atan((x1 + x2max) / (2 * length)))
    return {"X1max": x1, "X2max": x2max, "rot_deg": th, "rot_mm_per_100": math.tan(math.radians(th)) * 100}


def two_pins_point(x: float, length: float, x1: float, x2: float) -> dict:
    """两销连线上离圆柱销 x 处一点的位置变动范围（两孔偏向相反时最大）。

    垂直于连线：X1·|1 − x/L| + X2·|x/L|；沿连线：削边销不起作用，X1。"""
    if length <= 0:
        raise ValueError("两销中心距要为正")
    return {"perp": x1 * abs(1 - x / length) + x2 * abs(x / length), "along": x1}


def diamond_pin(hole2: Sequence[float], b: float, d_lk: float, d_lj: float, t_pin: float) -> dict:
    """削边销设计：hole2 = (孔基本尺寸, 上偏差, 下偏差)；b 削边销圆柱部分宽度（照标准表或厂商样本，写出处）；
    ±d_lk 工件两孔中心距公差（半值）、±d_lj 夹具两销中心距公差（半值）；t_pin 销的直径公差。

    最小间隙 X2min = 2b(δLK + δLJ)/D2（δ 为半值），销最大直径 d2max = D2min − X2min，X2max = D2max − d2min。"""
    d, es, ei = _tol3(hole2, "削边销孔")
    if not (b > 0 and d_lk >= 0 and d_lj >= 0 and t_pin >= 0):
        raise ValueError("削边销宽度要为正，孔距公差、销距公差、销径公差不小于 0")
    x2min = 2 * b * (d_lk + d_lj) / d
    d2max = d + ei - x2min
    d2min = d2max - t_pin
    return {"X2min": x2min, "d2max": d2max, "d2min": d2min, "X2max": (d + es) - d2min}


def diamond_pin_b_max(hole2: Sequence[float], x2min: float, d_lk: float, d_lj: float) -> float:
    """反算：削边销与孔的最小间隙给定为 x2min 时，削边销宽度 b 最大能取多少（b = X2min·D2 / (2(δLK + δLJ))）。"""
    d, _, _ = _tol3(hole2, "削边销孔")
    if d_lk + d_lj <= 0:
        return math.inf
    return x2min * d / (2 * (d_lk + d_lj))


# ---------------------------------------------------------------- 顶尖、卡盘
def center_hole_axial(d_diam: float, cone_deg: float = 60.0) -> float:
    """两顶尖装夹：中心孔锥面直径变动 dD 引起的工件轴向位移 dD / (2 tan(锥角/2))。"""
    return d_diam / (2 * math.tan(math.radians(cone_deg) / 2))


def offset_to_zone(e: float) -> float:
    """中心偏移 e 占用对称度、同轴度、位置度公差带（直径或宽度）的量：2e。"""
    return 2 * e


# ---------------------------------------------------------------- 判定
def judge(delta_d: float | None, tol: float, missing: Sequence[str] = (), what: str = "",
          lower: float | None = None) -> Finding:
    """按 ADR-0164 第 13.2.1 节第 2 条判：ΔD ≤ T/3 通过；T/3 < ΔD ≤ T 提醒；ΔD > T 不通过；缺数据判 unknown。

    缺数据时给了下限 lower（缺的按 0 算；定位误差随各误差源单调不减，真值不会比它小）：下限已超过公差本身判不通过。"""
    if not (tol > 0 and math.isfinite(tol)):
        raise ValueError(f"公差要为正：{tol}")
    pre = f"{what}：" if what else ""
    if delta_d is None or missing:
        lack = "；".join(missing or ["数据"])
        if lower is not None and lower > tol + 1e-12:
            return Finding(FAIL, f"{pre}缺的数按 0 算，定位误差已有 {lower:.4g} mm，超过公差 {tol:g} mm（缺：{lack}）",
                           measured=lower, limit=tol * FRACTION, unit="mm")
        low = f"；缺的按 0 算至少 {lower:.4g} mm" if lower is not None else ""
        return Finding(UNKNOWN, f"{pre}定位误差算不出，缺：{lack}{low}", limit=tol * FRACTION, unit="mm")
    r = delta_d / tol
    txt = f"{pre}定位误差 {delta_d:.4g} mm，公差 {tol:g} mm，占 {r:.0%}"
    if delta_d <= tol * FRACTION + 1e-12:
        return Finding(PASS, txt + "（≤ 1/3）", measured=delta_d, limit=tol * FRACTION, unit="mm")
    if delta_d <= tol + 1e-12:
        return Finding(WARN, txt + "：超过 1/3，留给加工的余地不够", measured=delta_d, limit=tol * FRACTION, unit="mm")
    return Finding(FAIL, txt + "：超过公差本身", measured=delta_d, limit=tol * FRACTION, unit="mm")
