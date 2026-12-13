"""铣削切削力 → F3 的载荷工况（ADR-0164 第 3b 节）。

每齿最大主切削力（Kienzle）：F_c = k_c1.1 · b · h^(1 − m_c)，b = a_p / sin κ，h = f_z · sin φ_max · sin κ；
侧铣 a_e < D/2 时 sin φ_max = 2√(a_e/D · (1 − a_e/D))，否则为 1。同时切削齿数 ⌈z · φ_e / 2π⌉，φ_e = arccos(1 − 2a_e/D)；
合力按“齿数 × 每齿最大力”取上限（偏安全）。k_c1.1、m_c 由人从问渠CAM 的 Kienzle 表（analysis/common/kienzle.yaml，每行带出处）
里选一行，不按牌号近似。

刀具转一圈，主切削力方向也转一圈；主轴转向、螺旋角方向都按两种算（偏安全）：24 个方向 × 切向两向 × 轴向两向。
方向是离散采样的（每 15°）：最不利方向落在两个采样之间时，s* 最多偏高约 1 − cos 7.5° ≈ 0.9%（略偏危险）。
径向力、轴向力与主切削力之比由人或企业给；没给时返回缺的项，F3 判 unknown（只算主切削力会偏危险）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from engine.workholding.clamping import Load, LoadCase
from engine.workholding.contacts import _perp
from engine.workholding.linalg import add, cross, scale, unit

DIRECTIONS = 24


def _positive(**kw) -> None:
    for k, v in kw.items():
        if v is None or not math.isfinite(v) or v <= 0:
            raise ValueError(f"铣削参数 {k} 要为正的有限数")


def tooth_force_max_n(kc11_mpa: float, mc: float, fz_mm: float, ap_mm: float, ae_mm: float, d_mm: float,
                      kappa_deg: float = 90.0) -> float:
    """每齿最大主切削力 N"""
    _positive(kc11_mpa=kc11_mpa, fz_mm=fz_mm, ap_mm=ap_mm, ae_mm=ae_mm, d_mm=d_mm, kappa_deg=kappa_deg)
    if not 0 <= mc < 1:
        raise ValueError("Kienzle 指数 m_c 要在 [0, 1)")
    k = math.radians(kappa_deg)
    r = min(ae_mm / d_mm, 1.0)
    sin_phi = 1.0 if r >= 0.5 else 2.0 * math.sqrt(r * (1.0 - r))
    h = fz_mm * sin_phi * math.sin(k)
    return kc11_mpa * (ap_mm / math.sin(k)) * h ** (1.0 - mc)


def edge_force_n(kc11_mpa: float, mc: float, f_edge_mm: float, ap_mm: float, kappa_deg: float = 90.0) -> float:
    """车、镗每刃主切削力 N（Kienzle）：切削厚度 h = f_刃·sin κr，切削宽度 b = ap / sin κr，Fc = kc1.1·b·h^(1−mc)。
    多刃镗刀每刃进给 f_刃 = 每转进给 / 刃数（ADR-0218 S9）"""
    _positive(kc11_mpa=kc11_mpa, f_edge_mm=f_edge_mm, ap_mm=ap_mm, kappa_deg=kappa_deg)
    if not 0 <= mc < 1:
        raise ValueError("Kienzle 指数 m_c 要在 [0, 1)")
    k = math.radians(kappa_deg)
    return kc11_mpa * (ap_mm / math.sin(k)) * (f_edge_mm * math.sin(k)) ** (1.0 - mc)


def teeth_engaged(z: int, ae_mm: float, d_mm: float) -> int:
    _positive(ae_mm=ae_mm, d_mm=d_mm)
    if z < 1:
        raise ValueError("齿数要不小于 1")
    phi_e = math.acos(1.0 - 2.0 * min(ae_mm / d_mm, 1.0))
    return max(1, math.ceil(z * phi_e / (2 * math.pi) - 1e-12))


def milling_cases(fc_n: float, tool_center: Sequence[float], tool_axis: Sequence[float], d_mm: float,
                  radial_ratio: float | None, axial_ratio: float | None, name: str = "铣削",
                  extra: Sequence[Load] = (), spindle: str | None = None,
                  feed: Sequence[float] | None = None, axial_sign: int | None = None) -> tuple[list[LoadCase], list[str]]:
    """主切削力合力上限 fc_n → 载荷工况；extra（如重力）加到每个工况里。返回 (工况, 缺的数据)。
    tool_axis：加工面外法向（指向主轴）。spindle（ADR-0218 S12）："M03"/"M04" 给了，主切削力方向按刀齿速度定
    （M03 从主轴往工件看顺时针，角速度沿 −刀轴；工件受力沿刀齿速度）；不给正反都算。轴向力的符号由刀的几何（轴向前角、螺旋方向）定，
    与转向无关：axial_sign 给了（+1 拉向主轴、−1 推离主轴）才定，不给正反都算。
    feed：走刀方向（会投到面内），给了只算刀前半圈的切削点（切屑厚度与径矢·走刀方向成正比，后半圈切不到）"""
    if not (math.isfinite(fc_n) and fc_n >= 0):
        raise ValueError("主切削力要为不小于 0 的有限数")
    _positive(d_mm=d_mm)
    if not all(math.isfinite(float(x)) for x in (*tool_center, *tool_axis)):
        raise ValueError("刀具位置或轴向不是有限数")
    missing = []
    if radial_ratio is None:
        missing.append("径向力与主切削力之比")
    if axial_ratio is None:
        missing.append("轴向力与主切削力之比")
    if missing:
        return [], missing
    for k, v in (("radial_ratio", radial_ratio), ("axial_ratio", axial_ratio)):
        if not math.isfinite(v) or v < 0:
            raise ValueError(f"{k} 要为不小于 0 的有限数")
    ax = unit(tuple(map(float, tool_axis)))
    u = _perp(ax)
    v = cross(ax, u)
    c0 = tuple(map(float, tool_center))
    if spindle not in (None, "M03", "M04"):
        raise ValueError(f"主轴转向只能是 M03、M04：{spindle!r}")
    fd = None
    if feed is not None:
        f = tuple(map(float, feed))
        f = tuple(f[k] - sum(f[j] * ax[j] for j in range(3)) * ax[k] for k in range(3))   # 投到面内
        if math.sqrt(sum(x * x for x in f)) < 1e-9:
            raise ValueError("走刀方向沿刀轴（投到加工面内为零）")
        fd = unit(f)
    # 刀齿速度 = 角速度 × 径矢；M03 角速度沿 −刀轴：速度 = −(ax × p) → 主切削力取 tang 的 −1 倍；M04 取 +1
    st_set = (1, -1) if spindle is None else ((-1,) if spindle == "M03" else (1,))
    if axial_sign not in (None, 1, -1):
        raise ValueError(f"轴向力符号只能是 +1、−1：{axial_sign!r}")
    sa_set = (1, -1) if axial_sign is None else (axial_sign,)
    cases = []
    for i in range(DIRECTIONS):
        t = 2 * math.pi * i / DIRECTIONS
        p = add(scale(u, math.cos(t)), scale(v, math.sin(t)))      # 刀心 → 切削点
        if fd is not None and sum(p[k] * fd[k] for k in range(3)) < -1e-9:
            continue                                                # 刀后半圈不切（满刀宽时切前半圈）
        tang = cross(ax, p)
        point = add(c0, scale(p, d_mm / 2))
        for st in st_set:
            for sa in sa_set:
                f = add(add(scale(tang, st * fc_n), scale(p, radial_ratio * fc_n)), scale(ax, sa * axial_ratio * fc_n))
                cases.append(LoadCase(f"{name} {360 * i / DIRECTIONS:g}°{'+' if st > 0 else '−'}{'+' if sa > 0 else '−'}",
                                      (Load("切削力", f, point), *extra)))
    return cases, []
