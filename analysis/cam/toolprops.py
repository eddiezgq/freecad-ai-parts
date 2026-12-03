"""刀具属性检查（ADR-0162 T4、T5、T9、T10）：直落下刀能否过中心、端面槽第一刀、名义 / 实测刀径核对。纯函数。"""

from __future__ import annotations

import math

CENTER_KINDS = {"flat_endmill", "bull_endmill", "ball_endmill"}
TOL = 1e-6


# ---------------------------------------------------------------- T9、T10 刀径核对
def diameter_check(tool: dict, d_prog: float) -> dict | None:
    """程序按 d_prog 算的刀径对刀具库的刀：名义 → None（通过）；实测且偏差在 wear_tolerance_mm 内 → warn（"measured": True）；
    实测但没写容差 → unknown；其余 error。名义 diameter_mm 永远不被实测覆盖。→ {"level", "text", "measured"} 或 None"""
    nom = tool.get("diameter_mm")
    if nom is None or abs(d_prog - nom) <= TOL:
        return None
    m = (tool.get("measured") or {}).get("diameter_mm")
    tid = tool.get("id", "")
    if m is not None and abs(d_prog - m) <= TOL:
        tol = tool.get("wear_tolerance_mm")
        if tol is None:
            return {"level": "unknown", "measured": False,
                    "text": f"{tid}：程序按实测 Ø{d_prog:g} 算，名义 Ø{nom:g}，刀具库没写 wear_tolerance_mm（企业允许的实测偏差），偏差 {abs(m - nom):g} mm 判不了"}
        if abs(m - nom) <= tol + 1e-9:
            return {"level": "warn", "measured": True,
                    "text": f"{tid}：程序按实测 Ø{d_prog:g} 算（名义 Ø{nom:g}，偏差 {abs(m - nom):g} mm，在允许的 {tol:g} mm 内）"}
        return {"level": "error", "measured": False,
                "text": f"{tid}：实测 Ø{m:g} 与名义 Ø{nom:g} 差 {abs(m - nom):g} mm，超过允许的 {tol:g} mm，不按实测出程序"}
    return {"level": "error", "measured": False, "text": f"{tid}：程序按 Ø{d_prog:g} 算，刀具库里对应的刀是 Ø{nom:g}"}


# ---------------------------------------------------------------- T4 直落下刀
def plunges(parsed: dict, stock: dict | None) -> dict:
    """程序里的直落下刀（进给、XY 不动、Z 往下、刀轴竖直、落进毛坯顶面以下、刀心在毛坯范围内）→ {刀号: [行号, …]}"""
    top = float((stock or {}).get("top") or 0.0)
    box = (stock or {}).get("box")
    out: dict = {}
    for mv in parsed["moves"]:
        if mv.get("t") != "feed" or mv.get("home"):
            continue
        a, b = mv["a"], mv["b"]
        ax = mv.get("axis")
        if ax is not None and abs(ax[2] - 1.0) > 1e-9:
            continue
        if math.hypot(b[0] - a[0], b[1] - a[1]) > TOL or b[2] >= a[2] - TOL or b[2] >= top - TOL:
            continue
        if box and not (box[0] < b[0] < box[2] and box[1] < b[1] < box[3]):
            continue
        out.setdefault(mv["tool"], []).append(mv["line"])
    return out


def center_cut_item(tool: dict, t: int, lines: list) -> dict | None:
    """T4：这把刀有直落下刀。true 通过（None）；false 错误；没写未知。只管平底、圆鼻、球头立铣刀"""
    if tool.get("kind") not in CENTER_KINDS or not lines:
        return None
    cc = tool.get("center_cutting")
    where = f"第 {lines[0]} 行起共 {len(lines)} 处"
    if cc is True:
        return None
    if cc is False:
        return {"line": lines[0], "level": "error",
                "text": f"T{t}（{tool.get('id', '')}）不能过中心，程序却直落下刀（{where}）：改螺旋或斜线下刀"}
    return {"line": lines[0], "level": "unknown",
            "text": f"T{t}（{tool.get('id', '')}）：刀具没写能否过中心（center_cutting），程序有直落下刀（{where}），没核对"}


def entry_for(tool: dict) -> str:
    """起草型腔下刀方式：能过中心 → 斜线（现有走法）；不能或没写 → 螺旋"""
    return "ramp" if tool.get("center_cutting") is True else "helix"


# ---------------------------------------------------------------- T5 端面槽
def is_face_groove(tool: dict) -> bool:
    return tool.get("kind") == "groove" and bool(tool.get("face_groove"))


def first_cut(d_in: float, d_out: float, tool_w: float, rng: dict | None) -> tuple[float | None, tuple | None]:
    """第一刀外刀尖直径：落在刀具的第一刀直径范围与槽 [d_in + 2w, d_out] 的交集里（书推论 9.3.2），取交集下端
    （刀内刃贴着内壁，之后往外扩）。→ (直径或 None, 交集或 None)；没给范围（rng None）返回 (d_out, None)，即照旧从外往里"""
    if rng is None:
        return d_out, None
    lo = max(float(rng.get("min", -math.inf)), d_in + 2 * tool_w)
    hi = min(float(rng.get("max", math.inf)), d_out)
    if lo > hi + 1e-9:
        return None, (lo, hi)
    return lo, (lo, hi)
