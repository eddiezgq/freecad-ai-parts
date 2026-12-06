"""F8 带条件的能力：工况对得上才用（ADR-0177 第 4 条、ADR-0181）。纯函数：不联网、不调用 LLM、不读数据库。

规矩：
- 能力参数（保持力、锁紧保持力、侧向力、扭矩、倾覆力矩、许用拧紧力矩、允许载荷……）带结构化工况 `when` 且与这次的实际工况对得上，
  这个数才用；没写 `when`、`when: {}` 却没复核、或对不上，判 unknown 并说清原因；
- 压力、力矩按相对差 1e-6 算相同（只防浮点误差）；压力范围含端点；状态要相同；
- 快速夹钳保持力的 `distance_mm` 是压点离压臂转轴的距离：压点更远按力矩折减（DESTACO 的算法），更近照样本值用、不往上放大；
- 表（[拧紧力矩, 夹紧力]、[压力, 拉紧力]）的工况就是表的列：表内插值、不外推；同一个量表与单值并存时以表为准。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from engine.result import PASS, UNKNOWN
from engine.workholding import tables

REL = 1e-6
CAPS = ("clamping_force_n", "max_load_n", "holding_force_n", "retention_force_n", "pull_in_force_n", "max_lateral_force_n",
        "max_torque_nm", "max_moment_nm", "max_tightening_torque_nm", "tightening_torque_range_nm",
        "clamping_force_torque_table", "pull_in_force_table")
TEXT = {"clamping_force_n": "夹紧力", "max_load_n": "允许载荷", "holding_force_n": "保持力", "retention_force_n": "锁紧保持力",
        "pull_in_force_n": "拉紧力", "max_lateral_force_n": "允许侧向力", "max_torque_nm": "允许扭矩",
        "max_moment_nm": "允许倾覆力矩", "max_tightening_torque_nm": "许用拧紧力矩",
        "tightening_torque_range_nm": "允许拧紧力矩范围", "clamping_force_torque_table": "夹紧力随拧紧力矩表",
        "pull_in_force_table": "拉紧力随压力表"}
STATE_TEXT = {"locked": "锁住", "pressurized": "有压", "unpressurized": "断压后"}


@dataclass(frozen=True)
class Cap:
    """一个能力参数，整理成程序好比的样子。when 为 None：没写结构化工况"""

    name: str
    value: float | tuple | None              # 单值；范围参数是 (最小, 最大)；表是行的元组
    when: tuple | None                       # 排好序的 (键, 值)；() 是空对象
    reviewed: bool
    condition: str


@dataclass(frozen=True)
class Actual:
    """这次装夹的实际工况；None 是不知道"""

    pressure_mpa: float | None = None
    torque_nm: float | None = None
    distance_mm: float | None = None
    state: str | None = None


def cap_of(comp: Mapping, name: str) -> Cap | None:
    pv = comp.get("params", {}).get(name)
    if not isinstance(pv, Mapping):
        return None
    v = pv.get("value")
    if isinstance(v, (list, tuple)):
        v = tuple(tuple(float(x) for x in r) if isinstance(r, (list, tuple)) else float(r) for r in v)
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        v = float(v)
    elif "nominal" in pv:
        v = float(pv["nominal"])
    elif "min" in pv or "max" in pv:
        v = (pv.get("min"), pv.get("max"))
    else:
        v = None
    w = pv.get("when")
    return Cap(name, v, tuple(sorted(w.items())) if isinstance(w, Mapping) else None, bool(pv.get("reviewed")),
               str(pv.get("condition") or ""))


def caps_of(comp: Mapping) -> tuple[Cap, ...]:
    return tuple(c for c in (cap_of(comp, n) for n in CAPS) if c is not None)


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= REL * max(abs(a), abs(b), 1e-12)


def applies(cap: Cap, actual: Actual) -> tuple[str, str]:
    """(PASS, "") 能用；(UNKNOWN, 原因) 不能用"""
    what = TEXT.get(cap.name, cap.name)
    if cap.when is None:
        return UNKNOWN, f"{what}的工况没写成能核的格式（只有文字：{cap.condition or '无'}）"
    if cap.when == () and not cap.reviewed:
        return UNKNOWN, f"{what}写了“全部范围都成立”，但还没复核"
    w = dict(cap.when)
    p = actual.pressure_mpa
    if "pressure_mpa" in w:
        if p is None:
            return UNKNOWN, f"{what}是 {w['pressure_mpa']:g} MPa 时的值，不知道实际压力"
        if not _same(p, w["pressure_mpa"]):
            return UNKNOWN, f"{what}的工况对不上（样本 {w['pressure_mpa']:g} MPa，实际 {p:g} MPa）"
    lo, hi = w.get("pressure_min_mpa"), w.get("pressure_max_mpa")
    if lo is not None or hi is not None:
        rng = f"{lo:g}" if lo is not None else "", f"{hi:g}" if hi is not None else ""
        if p is None:
            return UNKNOWN, f"{what}在 {rng[0]}–{rng[1]} MPa 内成立，不知道实际压力"
        if (lo is not None and p < lo and not _same(p, lo)) or (hi is not None and p > hi and not _same(p, hi)):
            return UNKNOWN, f"{what}的工况对不上（样本 {rng[0]}–{rng[1]} MPa，实际 {p:g} MPa）"
    if "tightening_torque_nm" in w:
        t = actual.torque_nm
        if t is None:
            return UNKNOWN, f"{what}是拧紧力矩 {w['tightening_torque_nm']:g} N·m 时的值，没给实际拧紧力矩"
        if not _same(t, w["tightening_torque_nm"]):
            return UNKNOWN, f"{what}的工况对不上（样本 {w['tightening_torque_nm']:g} N·m，实际 {t:g} N·m）"
    if "distance_mm" in w and actual.distance_mm is None:
        return UNKNOWN, f"{what}是压点离转轴 {w['distance_mm']:g} mm 时的值，不知道实际压点离转轴多远"
    if "state" in w:
        s = actual.state
        if s is None:
            return UNKNOWN, f"{what}是{STATE_TEXT[w['state']]}的值，不知道实际状态"
        if s != w["state"]:
            return UNKNOWN, f"{what}的工况对不上（样本{STATE_TEXT[w['state']]}，实际{STATE_TEXT.get(s, s)}）"
    return PASS, ""


def scalar(cap: Cap | None, actual: Actual) -> tuple[float | None, str]:
    """能用的单值（快速夹钳保持力已按压点距离折减）；不能用 (None, 原因)"""
    if cap is None:
        return None, "没有这个数"
    st, why = applies(cap, actual)
    if st != PASS:
        return None, why
    if not isinstance(cap.value, float) or not math.isfinite(cap.value):
        return None, f"{TEXT.get(cap.name, cap.name)}不是一个数"
    w = dict(cap.when or ())
    d_ref, d = w.get("distance_mm"), actual.distance_mm
    if d_ref is not None and d is not None and d > d_ref:
        return cap.value * d_ref / d, f"压点离转轴 {d:g} mm，比样本的 {d_ref:g} mm 远，按力矩折减"
    return cap.value, ""


def table_value(cap: Cap | None, x: float, unit: str) -> tuple[float | None, str]:
    """两列表 [x, y] 内插值；表外 None（不外推）"""
    if cap is None or not isinstance(cap.value, tuple) or not cap.value:
        return None, "没有这张表"
    rows = tables.check_table([list(r) for r in cap.value], 2, TEXT.get(cap.name, cap.name))
    v = tables.support_load(rows, x)
    if v is None:
        return None, f"{x:g} {unit} 落在{TEXT.get(cap.name, cap.name)}外（{rows[0][0]:g}–{rows[-1][0]:g} {unit}），不外推"
    return v, f"{TEXT.get(cap.name, cap.name)}在 {x:g} {unit} 处插值"


def find(caps: tuple[Cap, ...], name: str) -> Cap | None:
    return next((c for c in caps if c.name == name), None)
