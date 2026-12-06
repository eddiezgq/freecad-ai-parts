"""F8 自锁校核（ADR-0164 第 12 节十之 2、ADR-0181）。纯函数：不联网、不调用 LLM、不读数据库。

三种靠摩擦锁住的夹紧机构，夹紧后撤掉作用力、受到反推时会不会自己松开：
- 斜楔：楔角 α ≤ φ₁ + φ₂（两个滑动面的摩擦角之和，φ = arctan μ）。
- 圆偏心：最大升角 sin αₚ = 2e/D（转轴、偏心圆心、接触点三角形里用正弦定理；教材写 tan αₚ ≈ 2e/D 是小角近似，略偏不安全），
  要求 αₚ ≤ φ₂（偏心轮与工件接触面），为安全不计转轴处的摩擦（φ₁ = 0），即 D/e ≥ 2√(1+μ²)/μ。样本给了最大升角就用样本的。
- 螺旋：螺纹升角 λ = arctan(Ph / (π d₂)) ≤ 当量摩擦角 φ′ = arctan(μ / cos(β/2))；Ph 导程，d₂ 中径，β 牙型角。
  公制普通螺纹 β = 60°，粗牙螺距按 ISO 261，中径 d₂ = d − 0.649519·P（ISO 724）；统一螺纹（UNC/UNF）β = 60°，
  d₂ = d − 0.649519/n 英寸（ASME B1.1）。单线螺纹 Ph = P。梯形螺纹在元件格式里还没有，查不到判 unknown。
摩擦系数由人给、带出处（夹具记录设置 self_lock_friction）；缺了判 unknown，不猜。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass

from engine.result import FAIL, PASS, UNKNOWN, WARN, Finding

# ISO 261 公制粗牙螺距（mm）：公称直径 → 螺距
ISO261_COARSE = {3: 0.5, 4: 0.7, 5: 0.8, 6: 1.0, 8: 1.25, 10: 1.5, 12: 1.75, 14: 2.0, 16: 2.0, 18: 2.5, 20: 2.5,
                 22: 2.5, 24: 3.0, 27: 3.0, 30: 3.5, 33: 3.5, 36: 4.0, 39: 4.0, 42: 4.5, 48: 5.0}
K_D2 = 0.649519                  # d₂ = d − 0.649519·P（60° 牙型：2 × 3/8 × H，H = 0.866025·P）
INCH = 25.4


@dataclass(frozen=True)
class Thread:
    d_mm: float
    pitch_mm: float
    lead_mm: float
    flank_deg: float
    d2_mm: float


def thread(designation: str) -> Thread | None:
    """螺纹规格 → 几何；认不出、或粗牙表里没有返回 None"""
    s = designation.strip().replace("×", "x").replace(" ", "")
    m = re.fullmatch(r"M(\d+(?:\.\d+)?)(?:x(\d+(?:\.\d+)?))?", s)
    if m:
        d = float(m.group(1))
        p = float(m.group(2)) if m.group(2) else ISO261_COARSE.get(int(d)) if d.is_integer() else None
        if p is None:
            return None
        return Thread(d, p, p, 60.0, d - K_D2 * p)
    m = re.fullmatch(r"(\d+)(?:/(\d+))?-(\d+)UN(?:C|F|EF|S)?(?:-\d[AB])?", s)
    if m:
        d_in = float(m.group(1)) / float(m.group(2)) if m.group(2) else float(m.group(1))
        n = float(m.group(3))
        return Thread(d_in * INCH, INCH / n, INCH / n, 60.0, (d_in - K_D2 / n) * INCH)
    m = re.fullmatch(r"#(\d+)-(\d+)UN(?:C|F)", s)
    if m:
        d_in = 0.060 + 0.013 * int(m.group(1))          # ASME B1.1 号数螺纹：0.060 + 0.013 × 号数
        n = float(m.group(2))
        return Thread(d_in * INCH, INCH / n, INCH / n, 60.0, (d_in - K_D2 / n) * INCH)
    return None


def _mu(fr: Mapping | None, *keys: str) -> tuple[list[float] | None, str]:
    if not isinstance(fr, Mapping):
        return None, ""
    vals = [fr.get(k) for k in keys]
    src = fr.get("source")
    if not (isinstance(src, str) and src.strip()) or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0 for v in vals):
        return None, ""
    return [float(v) for v in vals], src.strip()


def wedge(who: str, angle_deg: float | None, friction: Mapping | None) -> list[Finding]:
    if angle_deg is None or not (math.isfinite(angle_deg) and 0 < angle_deg < 90):
        return [Finding(UNKNOWN, f"{who}：楔角没写，自锁判不了")]
    mu, src = _mu(friction, "mu_1", "mu_2")
    if mu is None:
        return [Finding(UNKNOWN, f"{who}：没给楔块两个面的摩擦系数（设置 self_lock_friction.wedge），自锁判不了")]
    lim = math.degrees(math.atan(mu[0]) + math.atan(mu[1]))
    if angle_deg <= lim + 1e-9:
        out = [Finding(PASS, f"{who}：楔角 {angle_deg:g}° ≤ 两面摩擦角之和 {lim:.3g}°（μ {mu[0]:g}、{mu[1]:g}，{src}），能自锁",
                       measured=angle_deg, limit=round(lim, 6))]
    else:
        out = [Finding(FAIL, f"{who}：楔角 {angle_deg:g}° 大于两面摩擦角之和 {lim:.3g}°（μ {mu[0]:g}、{mu[1]:g}，{src}），"
                             "撤掉作用力会退出，不自锁", measured=angle_deg, limit=round(lim, 6))]
    return out + [Finding(WARN, f"{who}：斜楔靠摩擦锁住，铣削等振动大的工序有松脱风险")]


def eccentric(who: str, e_mm: float | None, d_mm: float | None, rise_deg: float | None,
              friction: Mapping | None) -> list[Finding]:
    if rise_deg is not None and math.isfinite(rise_deg) and 0 < rise_deg < 90:
        alpha, how = rise_deg, "样本给的最大升角"
    elif e_mm is not None and d_mm is not None and e_mm > 0 and d_mm > 2 * e_mm:
        alpha, how = math.degrees(math.asin(2 * e_mm / d_mm)), f"sin αₚ = 2e/D（e {e_mm:g} mm，D {d_mm:g} mm，D/e = {d_mm / e_mm:.3g}）"
    else:
        return [Finding(UNKNOWN, f"{who}：偏心距、工作圆直径（或最大升角）没写全，自锁判不了")]
    mu, src = _mu(friction, "mu")
    if mu is None:
        return [Finding(UNKNOWN, f"{who}：没给偏心轮与工件接触面的摩擦系数（设置 self_lock_friction.eccentric），自锁判不了")]
    phi = math.degrees(math.atan(mu[0]))
    if alpha <= phi + 1e-9:
        out = [Finding(PASS, f"{who}：最大升角 {alpha:.3g}°（{how}）≤ 摩擦角 {phi:.3g}°（μ {mu[0]:g}，{src}），能自锁",
                       measured=round(alpha, 6), limit=round(phi, 6))]
    else:
        out = [Finding(FAIL, f"{who}：最大升角 {alpha:.3g}°（{how}）大于摩擦角 {phi:.3g}°（μ {mu[0]:g}，{src}），"
                             "受反推会转回去，不自锁", measured=round(alpha, 6), limit=round(phi, 6))]
    return out + [Finding(WARN, f"{who}：偏心轮靠摩擦锁住，铣削等振动大的工序有松脱风险")]


def screw(who: str, designation: str | None, friction: Mapping | None) -> list[Finding]:
    if not designation:
        return [Finding(UNKNOWN, f"{who}：螺纹规格没写，自锁判不了")]
    t = thread(designation)
    if t is None:
        return [Finding(UNKNOWN, f"{who}：螺纹 {designation} 查不到螺距或中径（粗牙表里没有，或不是公制、统一螺纹），自锁判不了")]
    mu, src = _mu(friction, "mu")
    if mu is None:
        return [Finding(UNKNOWN, f"{who}：没给螺纹的摩擦系数（设置 self_lock_friction.thread），自锁判不了")]
    lam = math.degrees(math.atan(t.lead_mm / (math.pi * t.d2_mm)))
    phi = math.degrees(math.atan(mu[0] / math.cos(math.radians(t.flank_deg / 2))))
    if lam <= phi + 1e-9:
        return [Finding(PASS, f"{who}：{designation} 升角 {lam:.3g}°（导程 {t.lead_mm:.4g} mm，中径 {t.d2_mm:.4g} mm）"
                              f"≤ 当量摩擦角 {phi:.3g}°（μ {mu[0]:g}，{src}），能自锁", measured=round(lam, 6), limit=round(phi, 6))]
    return [Finding(FAIL, f"{who}：{designation} 升角 {lam:.3g}° 大于当量摩擦角 {phi:.3g}°（μ {mu[0]:g}，{src}），不自锁",
                    measured=round(lam, 6), limit=round(phi, 6))]
