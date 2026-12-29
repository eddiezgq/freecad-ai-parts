"""AI 设计零件工程图上的公差、形位公差、粗糙度（ADR-0318）。纯函数：不联网、不调用 AI、不依赖 FreeCAD。

依据是 NSK 样本 CAT. No. E1103c Part A（data/sources.yaml 的 src-nsk-e1103c-part-a）：
  - 第 A164 页表 8.3 “Fits of Radial Bearings (Normal Class, Class 6X, and Class 6) With Shafts”，球轴承一栏，
    Rotating Inner Ring Load or Indeterminate Direction of Load；表注：只适用于实心钢轴；
  - 第 A270 页表 13.1 “Tolerance and Roughness of Shaft and Housing”，Normal, Class 6。
没有依据的不给数，写进 todo 交给人。
"""

from __future__ import annotations

import re
from collections.abc import Callable

from engine.values import capacity, nominal

SOURCE = "NSK CAT. No. E1103c Part A"
LIGHT, NORMAL = 0.05, 0.12                 # P/Cr：轻 < 0.05，正常 0.05–0.12，重 > 0.12（球轴承）
# (直径下限（含）, 上限（不含）, 轴公差带)；表里“js5 or js6”一类取较严的
FITS = {"light": ((0, 18, "js5"), (18, 100, "js6"), (100, 200, "k6")),
        "normal": ((0, 18, "js5"), (18, 100, "k5"), (100, 140, "m5"), (140, 200, "m6"), (200, 280, "n6"))}
LOAD_TEXT = {"light": "轻载荷", "normal": "正常载荷", "heavy": "重载荷"}
RA_SEAT_UM = 0.8
# ISO 286-1 标准公差（µm）：(直径上限（含）, IT3, IT4)
IT = ((3, 2, 3), (6, 2.5, 4), (10, 2.5, 4), (18, 3, 5), (30, 4, 6), (50, 4, 7), (80, 5, 8), (120, 6, 10), (180, 8, 12), (250, 10, 14))
ROLE_TEXT = {"crank_seat": "曲柄座", "cam_seat": "凸轮、偏心轮座", "pulley_seat": "带轮座", "gear_seat": "齿轮座", "end": "轴端"}


def it_um(d_mm: float, grade: int) -> float | None:
    """标准公差 IT3、IT4（µm）；超出表的范围返回 None"""
    for top, it3, it4 in IT:
        if 0 < d_mm <= top:
            return {3: it3, 4: it4}[grade]
    return None


def load_ratio(items: list[dict], z_center_mm: float) -> float | None:
    """轴承载荷比 P/C：由校核里的寿命反算 (10⁶ / (60·n·L10h))^(1/3)，取各转速里最大的；找不到返回 None"""
    out = []
    for it in items or []:
        m = re.search(r"（z (-?[\d.]+)）\s*([\d.]+) r/min 寿命", it.get("item", ""))
        if m and abs(float(m[1]) - z_center_mm) <= 0.5 and isinstance(it.get("value"), (int, float)) and it["value"] > 0:
            out.append((1e6 / (60 * float(m[2]) * it["value"])) ** (1 / 3))
    return max(out) if out else None


def load_class(ratio: float) -> str:
    return "light" if ratio < LIGHT else "normal" if ratio <= NORMAL else "heavy"


def shaft_fit(d_mm: float, ratio: float) -> str | None:
    """球轴承的轴公差带；表里是空的返回 None"""
    for lo, hi, code in FITS.get(load_class(ratio), ()):
        if lo <= d_mm < hi:
            return code
    return None


def _round(d: float) -> float:
    return round(d, 4)


def plan(result: dict, segs: list[dict], get: Callable[[str], dict | None], bore_mm: float = 0.0) -> dict:
    """{"seats": [{z0, z1, d, bearing, model, code, cylindricity_mm, runout_mm, shoulder_z, ra_um, basis}], "todo": [文字]}

    segs 是建模轴段（core.ai_design.segments）；阶梯轴的轴承写在段上，关节空心轴的轴承写在方案里、段名以“轴承位”开头。"""
    rd = (result.get("rounds") or [{}])[(result.get("chosen_round") or 1) - 1]
    default = (rd.get("proposal") or {}).get("bearing")
    seats, todo, z = [], [], 0.0
    spans = []
    for s in segs:
        spans.append((s, z, z + s["L"]))
        z += s["L"]
    for i, (s, z0, z1) in enumerate(spans):
        cid = s.get("bearing") or (default if str(s.get("name", "")).startswith("轴承位") else None)
        if not cid:
            continue
        comp = get(cid) or {}
        model = comp.get("model", cid)
        d = float(s["d"])
        seat = {"z0": z0, "z1": z1, "d": d, "bearing": cid, "model": model, "code": None, "cylindricity_mm": None,
                "runout_mm": None, "shoulder_z": None, "ra_um": RA_SEAT_UM, "basis": []}
        kind = ((comp.get("params") or {}).get("bearing_kind") or {}).get("value")
        width = capacity((comp.get("params") or {}).get("width_mm")) or nominal((comp.get("dims") or {}).get("width_mm")) or (z1 - z0)
        ratio = load_ratio(rd.get("items") or [], z1 - width / 2) or load_ratio(rd.get("items") or [], z0 + width / 2)
        name = f"轴承位 Ø{d:g}（z {z0:g}～{z1:g}，{model}）"
        if bore_mm > 0:
            todo.append(f"{name}的公差带：空心轴，样本的配合表只适用于实心钢轴")
        elif kind != "deep_groove":
            todo.append(f"{name}的公差带：不是深沟球轴承，规则没有收")
        elif ratio is None:
            todo.append(f"{name}的公差带：校核里没有这个轴承的寿命，算不出载荷大小")
        else:
            seat["code"] = shaft_fit(d, ratio)
            if seat["code"] is None:
                todo.append(f"{name}的公差带：{LOAD_TEXT[load_class(ratio)]}（P/C = {ratio:.3f}），样本的表里没有这一格")
            else:
                seat["basis"].append(f"{name}用 {seat['code']}：P/C = {ratio:.3f}，{LOAD_TEXT[load_class(ratio)]}（{SOURCE} 第 A164 页表 8.3）")
        it3, it4 = it_um(d, 3), it_um(d, 4)
        if it4 is not None:
            seat["cylindricity_mm"] = _round(it4 / 2000)
            left = spans[i - 1][0]["d"] if i else 0.0
            right = spans[i + 1][0]["d"] if i + 1 < len(spans) else 0.0
            if max(left, right) > d:
                seat["shoulder_z"] = z0 if left > d else z1
                seat["runout_mm"] = _round(it3 / 1000)
            if seat["runout_mm"]:
                seat["basis"].append(f"{name}圆柱度 {seat['cylindricity_mm']:g}（IT4/2）、轴肩跳动 {seat['runout_mm']:g}（IT3）、Ra {RA_SEAT_UM:g}（{SOURCE} 第 A270 页表 13.1）")
            else:
                seat["basis"].append(f"{name}圆柱度 {seat['cylindricity_mm']:g}（IT4/2）、Ra {RA_SEAT_UM:g}（{SOURCE} 第 A270 页表 13.1）")
        seats.append(seat)
    for s, z0, z1 in spans:
        if s.get("role") in ROLE_TEXT:
            todo.append(f"{ROLE_TEXT[s['role']]} Ø{s['d']:g}（z {z0:g}～{z1:g}）的公差带：要看装上去的零件")
    todo.append("其余表面的粗糙度")
    if str((result.get("conditions") or {}).get("material") or "").endswith("-QT"):
        todo.append("调质后的硬度")
    return {"seats": seats, "todo": todo}


def seat_note(seats: list[dict], runs: list[dict]) -> str | None:
    """轴承位的公差只对哪几段有效的那一句（轴承位和旁边的轴段同径、图上是一段时才要）"""
    parts = []
    for s in seats:
        r = next((r for r in runs if r["z0"] - 1e-6 <= s["z0"] and s["z1"] <= r["z1"] + 1e-6), None)
        if r and (s["z0"] - r["z0"] > 1e-6 or r["z1"] - s["z1"] > 1e-6):
            parts.append(f"{s['z0']:g}–{s['z1']:g}")
    return f"轴承位的公差、Ra {RA_SEAT_UM:g} 只对距左端 {', '.join(parts)} 处有效" if parts else None
