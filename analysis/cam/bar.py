"""镗杆刚度、让刀与 L/d 检查（ADR-0162 T6、T7、T8；书 5.4.3、9.8.1）。纯函数：不联网。

悬臂刚度 k = 3EI/L³，I = πd⁴/64（实心圆杆）；E 查 `libraries/bar-materials.json`（公开出处，取偏保守的下限）。
T7 有 `bar_stiffness_n_per_mm` + `at_overhang_mm` 时代替 T6 的估算，并按 L³ 律换到实际伸出长。
`damped`（减振杆）不估算，没有 T7 就是未知。伸出长 L = `stickout_mm`（T8）。缺什么都报 unknown，绝不当通过。
让刀 δ = F/k（F 是背向力，由调用方给；本模块不猜背向力系数）。
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

MATERIALS = Path(__file__).resolve().parent / "libraries" / "bar-materials.json"
BAR_KEYS = ("bar_d_mm", "bar_material", "bar_stiffness_n_per_mm", "at_overhang_mm")


@lru_cache(maxsize=1)
def materials() -> dict:
    return json.loads(MATERIALS.read_text(encoding="utf-8"))


def is_bar(tool: dict) -> bool:
    return tool.get("kind") == "bore" or bool(tool.get("internal"))


def merged_holder(tool: dict, drafted: dict | None = None) -> dict:
    """刀具库里的 holder 与起草配的刀杆合并（后者的键覆盖）"""
    return {**(tool.get("holder") or {}), **(drafted or {})}


def has_bar_data(tool: dict, holder: dict, stickout=None) -> bool:
    """一点镗杆数据都没有（没有杆径、材料、刚度、伸出长）：已有“没写刀杆”的未知覆盖它，这里不再重复报"""
    return any(holder.get(k) is not None for k in BAR_KEYS) or tool.get("stickout_mm") is not None or stickout is not None


def _item(name, level, text, value=None):
    return {"item": name, "level": level, "text": text, "value": value}


def stiffness(tool: dict, holder: dict, stickout_mm: float | None = None) -> dict:
    """→ {"k_n_per_mm", "basis": "T7" | "T6" | None, "l_mm", "d_mm", "e_mpa", "reason"}；算不出 k 为 None、reason 写缺什么"""
    L = stickout_mm if stickout_mm is not None else tool.get("stickout_mm")
    d = holder.get("bar_d_mm")
    out = {"k_n_per_mm": None, "basis": None, "l_mm": L, "d_mm": d, "e_mpa": None, "reason": ""}
    if L is None or not L > 0:
        out["reason"] = "没写伸出长 stickout_mm（刀杆夹持端面到刀尖）"
        return out
    k0, l0 = holder.get("bar_stiffness_n_per_mm"), holder.get("at_overhang_mm")
    if k0 is not None and l0 is not None:                       # T7 代替 T6
        out.update(k_n_per_mm=float(k0) * (float(l0) / float(L)) ** 3, basis="T7")
        return out
    mat = holder.get("bar_material")
    if mat is None:
        out["reason"] = "没写镗杆材料 bar_material，也没写实测刚度 bar_stiffness_n_per_mm"
        return out
    if mat == "damped":
        out["reason"] = "减振杆不估算，要写 bar_stiffness_n_per_mm 和 at_overhang_mm"
        return out
    row = materials()["materials"].get(mat)
    if row is None:
        out["reason"] = f"材料表里没有 {mat}"
        return out
    if d is None or not d > 0:
        out["reason"] = "没写杆径 bar_d_mm"
        return out
    e = float(row["e_mpa"]["min"])
    out.update(k_n_per_mm=3.0 * e * math.pi * float(d) ** 4 / 64.0 / float(L) ** 3, basis="T6", e_mpa=e)
    return out


def deflection_mm(k_n_per_mm: float, force_n: float) -> float:
    """刀尖让开量 δ = F / k（悬臂，式 5.4.3）"""
    return float(force_n) / float(k_n_per_mm)


def ld_limit(holder: dict) -> float | None:
    mat = holder.get("bar_material")
    row = materials()["materials"].get(mat) if mat else None
    return None if row is None else float(row["ld_max"])


def checks(tool: dict, drafted_holder: dict | None = None, stickout_mm: float | None = None,
           radial_force_n: float | None = None) -> list[dict]:
    """镗杆检查条目（level：pass / warn / unknown）：刚度、L/d、（给了背向力时）让刀。没有任何镗杆数据返回 []"""
    h = merged_holder(tool, drafted_holder)
    if not has_bar_data(tool, h, stickout_mm):
        return []
    st = stiffness(tool, h, stickout_mm)
    tid = tool.get("id", "")
    out = []
    if st["k_n_per_mm"] is None:
        out.append(_item("镗杆刚度", "unknown", f"镗杆 {tid}：{st['reason']}，让刀没算"))
    else:
        out.append(_item("镗杆刚度", "pass", f"镗杆 {tid} 刀尖刚度 {st['k_n_per_mm']:.0f} N/mm（{st['basis']}，伸出 {st['l_mm']:g} mm）",
                         st["k_n_per_mm"]))
        if radial_force_n is not None:
            dl = deflection_mm(st["k_n_per_mm"], radial_force_n)
            out.append(_item("让刀", "pass", f"背向力 {radial_force_n:g} N 时刀尖让开 {dl:.4f} mm，孔径小 {2 * dl:.4f} mm", dl))
    L, d = st["l_mm"], h.get("bar_d_mm")
    lim = ld_limit(h)
    if L is None or d is None:
        out.append(_item("镗杆 L/d", "unknown", f"镗杆 {tid}：伸出长或杆径没写，L/d 没核"))
    elif lim is None:
        out.append(_item("镗杆 L/d", "unknown", f"镗杆 {tid}：没有这种杆的 L/d 上限（没写材料或是减振杆），L/d = {L / d:.2f} 没核"))
    elif L / d > lim + 1e-9:
        out.append(_item("镗杆 L/d", "warn", f"镗杆 {tid} 的 L/d = {L / d:.2f}，超过 {h['bar_material']} 杆的建议上限 {lim:g}", L / d))
    else:
        out.append(_item("镗杆 L/d", "pass", f"镗杆 {tid} 的 L/d = {L / d:.2f}，不超过建议上限 {lim:g}", L / d))
    return out
