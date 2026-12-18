"""F8 条件检查（ADR-0164 第 12 节十之 1、ADR-0181）。纯函数：不联网、不调用 LLM、不读数据库。

三件事：
1. 拧紧力矩：人给的力矩在许用范围、许用上限内；虎钳、夹紧螺钉的夹紧力按“拧紧力矩 → 夹紧力”表查出，交 F3 用。
2. 接触力上下界对限值（engine/workholding/loadbounds.py）：定位件、支承件的允许载荷，液压支撑的承载力，压紧件的允许侧向力；
   快速夹钳等锁住的压紧件，保持力只核反推力。
3. 零点卡盘：传到卡盘上的力和力矩比侧向力、扭矩、倾覆力矩、锁紧保持力。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from engine.fixture.conditions import Actual, Cap, applies, find, scalar, table_value
from engine.result import FAIL, PASS, UNKNOWN, WARN, Finding
from engine.workholding.clamping import Clamp, Load, LoadCase, Support
from engine.workholding.linalg import Vec, add, cross, dot, norm, scale, sub
from engine.workholding.loadbounds import lateral_upper, worst_bounds

CHECK = "F8 条件"


def torque_for(kind: str, settings: Mapping[str, float] | None, rated: float | None = None) -> float | None:
    """人给的拧紧力矩：按种类找，没有再找 *；都没有 None。给了却不是正的有限数直接报错（格式层本该拦住）。
    写 "rated" 表示按元件自己的额定拧紧力矩拧（ADR-0260 S2a），rated 是这件的 max_tightening_torque_nm，没写就 None"""
    if not settings:
        return None
    t = settings.get(kind, settings.get("*"))
    if t is None:
        return None
    if t == "rated":
        return rated
    if not (isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t) and t > 0):
        raise ValueError(f"拧紧力矩要为正的有限数（{kind}：{t!r}）")
    return float(t)


def torque_clamp(who: str, caps: tuple[Cap, ...], torque: float | None) -> tuple[float | None, str | None, list[Finding]]:
    """手动拧紧的压紧件：(按力矩查出的夹紧力, 出处, 发现)。没有力矩表返回 (None, None, [])，调用者照旧用 clamping_force_n"""
    table = find(caps, "clamping_force_torque_table")
    rng, top = find(caps, "tightening_torque_range_nm"), find(caps, "max_tightening_torque_nm")
    out: list[Finding] = []
    if torque is None:
        if table is not None or rng is not None or top is not None:
            out.append(Finding(UNKNOWN, f"{who}：没给拧紧力矩（设置 tightening_torque_nm），力矩合不合适、夹紧力多大判不了"))
        return None, None, out
    act = Actual(torque_nm=torque)
    if rng is not None:
        st, why = applies(rng, act)
        v = rng.value
        if st != PASS:
            out.append(Finding(UNKNOWN, f"{who}：{why}"))
        elif isinstance(v, tuple) and len(v) == 2 and all(isinstance(x, float) for x in v):
            if v[0] - 1e-9 <= torque <= v[1] + 1e-9:
                out.append(Finding(PASS, f"{who}：拧紧力矩 {torque:g} N·m 在允许范围 {v[0]:g}–{v[1]:g} N·m 内", measured=torque))
            else:
                out.append(Finding(FAIL, f"{who}：拧紧力矩 {torque:g} N·m 不在允许范围 {v[0]:g}–{v[1]:g} N·m 里", measured=torque))
    if top is not None:
        lim, why = scalar(top, act)
        if lim is None:
            out.append(Finding(UNKNOWN, f"{who}：{why}"))
        else:
            if torque <= lim + 1e-9:
                out.append(Finding(PASS, f"{who}：拧紧力矩 {torque:g} N·m 没超许用 {lim:g} N·m", measured=torque, limit=lim))
            else:
                out.append(Finding(FAIL, f"{who}：拧紧力矩 {torque:g} N·m 超过许用 {lim:g} N·m", measured=torque, limit=lim))
    if table is None:
        return None, None, out
    f, why = table_value(table, torque, "N·m")
    if f is None:
        out.append(Finding(UNKNOWN, f"{who}：{why}"))
        return None, None, out
    out.append(Finding(PASS, f"{who}：拧紧力矩 {torque:g} N·m 时夹紧力 {f:.5g} N（表内插值，交 F3）", measured=round(f, 3)))
    return f, f"夹紧力随拧紧力矩表插值（{torque:g} N·m）", out


@dataclass(frozen=True)
class Limit:
    """一个接触点要核的上限：who 给人看；caps 为空时 value 直接用（液压支撑按压力表查出的承载力）"""

    who: str
    name: str                    # 能力参数名
    value: float | None
    why: str = ""                # value 为 None 时的原因


def contact_limits(supports: Sequence[Support], clamps: Sequence[Clamp], cases: Sequence[LoadCase],
                   support_limits: Mapping[str, Sequence[Limit]], clamp_limits: Mapping[str, Sequence[Limit]]
                   ) -> list[Finding]:
    """接触力上下界对限值：上界也不超 pass；下界都超 fail；跨在中间、或没有上界 unknown（交 F9）"""
    out: list[Finding] = []
    if not any(support_limits.values()) and not any(clamp_limits.values()):
        return out
    bounds, bad = worst_bounds(supports, clamps, cases)
    if bad:
        out.append(Finding(UNKNOWN, f"这些工况零件平衡不了（F3 判夹不住），接触力的界没算：{'、'.join(bad)}"))
    for name, lims in support_limits.items():
        b = bounds.get(name)
        for lim in lims:
            if lim.value is None:
                out.append(Finding(UNKNOWN, f"{lim.who}：{lim.why}"))
                continue
            if b is None:
                if not bad:
                    out.append(Finding(UNKNOWN, f"{lim.who}：接触点 {name} 不在受力模型里，限值没核"))
                continue
            hi = "没有上界（刚体模型分不出）" if b.hi is None else f"{b.hi:.5g} N"
            span = f"刚体模型下它受的力在 {b.lo:.5g} N 到 {hi}"
            if b.hi is not None and b.hi <= lim.value + 1e-9:
                out.append(Finding(PASS, f"{lim.who}：{span}，不超过{_txt(lim)} {lim.value:.5g} N",
                                   measured=round(b.hi, 3), limit=lim.value))
            elif b.lo > lim.value + 1e-9:
                out.append(Finding(FAIL, f"{lim.who}：{span}，最小也超过{_txt(lim)} {lim.value:.5g} N",
                                   measured=round(b.lo, 3), limit=lim.value))
            else:
                out.append(Finding(UNKNOWN, f"{lim.who}：{span}，跨过{_txt(lim)} {lim.value:.5g} N；"
                                            "力怎么分取决于刚度，交 F9", limit=lim.value))
    by = {cl.contact.name: cl for cl in clamps}
    for name, lims in clamp_limits.items():
        cl = by.get(name)
        for lim in lims:
            if lim.value is None:
                out.append(Finding(UNKNOWN, f"{lim.who}：{lim.why}"))
                continue
            if cl is None or cl.force_n is None:
                out.append(Finding(UNKNOWN, f"{lim.who}：压紧点 {name} 不在受力模型里或夹紧力不知道，限值没核"))
                continue
            if lim.name == "max_lateral_force_n":
                t = lateral_upper(cl)
                if t <= lim.value + 1e-9:
                    out.append(Finding(PASS, f"{lim.who}：侧向力不超过 μ × 夹紧力 = {t:.5g} N，没超允许侧向力 {lim.value:.5g} N",
                                       measured=round(t, 3), limit=lim.value))
                else:
                    out.append(Finding(UNKNOWN, f"{lim.who}：侧向力最大可到 μ × 夹紧力 = {t:.5g} N，超过允许侧向力 "
                                                f"{lim.value:.5g} N；实际多大取决于刚度，交 F9", limit=lim.value))
            elif lim.name == "holding_force_n":
                if cl.force_n > lim.value + 1e-9:
                    out.append(Finding(FAIL, f"{lim.who}：夹紧力 {cl.force_n:.5g} N 比保持力 {lim.value:.5g} N 还大，"
                                             "锁不住（或样本数、工况不对）", measured=cl.force_n, limit=lim.value))
                else:
                    out.append(Finding(UNKNOWN, f"{lim.who}：锁住后切削力顶回来的反推力多大取决于刚度（刚体模型里锁住的压紧件"
                                                f"与对面的定位件可互相顶出任意大的力），保持力 {lim.value:.5g} N 够不够交 F9",
                                       limit=lim.value))
    return out


def _txt(lim: Limit) -> str:
    return {"max_load_n": "允许载荷", "support_load": "承载力"}.get(lim.name, lim.name)


def limit_of(who: str, caps: tuple[Cap, ...], name: str, actual: Actual) -> Limit | None:
    cap = find(caps, name)
    if cap is None:
        return None
    v, why = scalar(cap, actual)
    return Limit(who + ("（" + why + "）" if v is not None and why else ""), name, v, why)


# ---------------------------------------------------------------- 零点卡盘
@dataclass(frozen=True)
class Chuck:
    """一个零点卡盘：位置 mm、轴向（从卡盘指向托盘、拉脱的方向）、能力参数"""

    name: str
    point: Vec
    axis: Vec
    caps: tuple[Cap, ...]


def check_zero_point(chucks: Sequence[Chuck], cases: Sequence[LoadCase], actual: Actual,
                     fixture_weight: Load | None, gravity: Vec = (0.0, 0.0, -1.0)) -> list[Finding]:
    """载荷是作用在托盘以上（夹具 + 零件）的外力（切削力、零件重力）；fixture_weight 是托盘以上夹具的自重（作用在其重心），
    给了就加进每个工况，None 是不知道。力矩对卡盘点（卡盘上端面中心）取。
    夹具自重不知道时：重力沿卡盘轴压向卡盘的，侧向力、拉脱力、绕轴扭矩不算自重偏安全，照算；否则这三项判 unknown；
    倾覆力矩一律判 unknown（自重偏离卡盘轴就有倾覆力矩）。
    拉脱与倾覆分别对厂商给的两个值比（厂商一般分别给）；两者同时作用时一侧拉脱更大，提醒写在拉紧力那条里。
    拉脱力超过这次压力下的拉紧力时报提醒：托盘会离缝、丢定位（拉紧力有表按表、没表用带 when 的单值）"""
    out: list[Finding] = []
    if not chucks:
        return out
    if fixture_weight is not None:
        cases = [LoadCase(cs.name, (*cs.loads, fixture_weight)) for cs in cases]
    ax = scale(chucks[0].axis, 1.0 / norm(chucks[0].axis))
    if any(abs(abs(dot(scale(k.axis, 1.0 / norm(k.axis)), ax)) - 1.0) > 1e-9 for k in chucks):
        out.append(Finding(UNKNOWN, "几个零点卡盘的轴不平行，按合力核不了，交 F9"))
        return out
    lims = {n: [] for n in ("max_lateral_force_n", "retention_force_n", "max_torque_nm", "max_moment_nm")}
    for k in chucks:
        for n, rows in lims.items():
            cap = find(k.caps, n)
            v, why = scalar(cap, actual) if cap is not None else (None, "没有这个数")
            rows.append((k.name, v, why))
    pull: list[float] = []
    for k in chucks:
        tab = find(k.caps, "pull_in_force_table")
        v = table_value(tab, actual.pressure_mpa, "MPa")[0] if tab is not None and actual.pressure_mpa is not None else None
        if v is None and tab is None:
            v = scalar(find(k.caps, "pull_in_force_n"), Actual(actual.pressure_mpa, state="pressurized"))[0]
        pull.append(v)
    fixture_weight_known = fixture_weight is not None
    single = len(chucks) == 1
    o = chucks[0].point if single else scale(tuple(sum(k.point[i] for k in chucks) for i in range(3)), 1.0 / len(chucks))
    for cs in cases:
        f, m = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        for ld in cs.loads:
            f = add(f, ld.force)
            m = add(m, cross(sub(ld.point, o), ld.force))
        axial = dot(f, ax)                                   # 沿轴向外为正：拉脱
        lateral = norm(sub(f, scale(ax, axial)))
        torque = abs(dot(m, ax)) / 1000.0
        tip = norm(sub(m, scale(ax, dot(m, ax)))) / 1000.0
        if axial > 0 and all(v is not None for v in pull) and axial > sum(pull) + 1e-9:
            out.append(Finding(WARN, f"工况“{cs.name}”拉脱力 {axial:.5g} N 超过拉紧力 {sum(pull):.5g} N：托盘会离缝、丢定位"
                                     "（锁紧保持力够也一样）", measured=round(axial, 3), limit=sum(pull)))
        g = scale(gravity, 1.0 / norm(gravity))
        pushes_in = dot(g, ax) < -1.0 + 1e-9
        items = (("max_lateral_force_n", "侧向力", lateral, "N", fixture_weight_known or pushes_in),
                 ("retention_force_n", "拉脱力", max(axial, 0.0), "N", fixture_weight_known or pushes_in),
                 ("max_torque_nm", "绕轴扭矩", torque, "N·m", fixture_weight_known or pushes_in),
                 ("max_moment_nm", "倾覆力矩", tip, "N·m", fixture_weight_known))
        for name, what, need, unit, can in items:
            if need <= 0 and can:
                continue
            rows = lims[name]
            if any(v is None for _, v, _ in rows):
                why = "；".join(f"{n}：{w}" for n, v, w in rows if v is None)
                out.append(Finding(UNKNOWN, f"工况“{cs.name}”{what} {need:.5g} {unit}：{why}"))
                continue
            if not can:
                out.append(Finding(UNKNOWN, f"工况“{cs.name}”{what}：夹具自重没算（缺元件质量），判不了"))
                continue
            cap_sum = sum(v for _, v, _ in rows)
            if single:
                if need <= cap_sum + 1e-9:
                    out.append(Finding(PASS, f"工况“{cs.name}”{chucks[0].name} {what} {need:.5g} {unit}，没超允许 {cap_sum:.5g} {unit}",
                                       measured=round(need, 3), limit=cap_sum))
                else:
                    out.append(Finding(FAIL, f"工况“{cs.name}”{chucks[0].name} {what} {need:.5g} {unit}，超过允许 {cap_sum:.5g} {unit}",
                                       measured=round(need, 3), limit=cap_sum))
            elif unit == "N" and need > cap_sum + 1e-9:
                out.append(Finding(FAIL, f"工况“{cs.name}”{what}合力 {need:.5g} N 超过 {len(chucks)} 个卡盘能力之和 {cap_sum:.5g} N",
                                   measured=round(need, 3), limit=cap_sum))
            else:
                if unit == "N":
                    out.append(Finding(UNKNOWN, f"工况“{cs.name}”{what} {need:.5g} {unit}：{len(chucks)} 个卡盘怎么分取决于刚度，交 F9"))
                else:
                    out.append(Finding(UNKNOWN, f"工况“{cs.name}”{what} {need:.5g} {unit}：{len(chucks)} 个卡盘怎么分取决于刚度"
                                                "（力矩靠卡盘间的力偶抵抗，不按能力之和判），交 F9"))
    return out
