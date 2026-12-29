"""订货图的数据（ADR-0319）：减速器的电机侧法兰按所选电机订做，这里取出电机安装法兰的数。纯函数。

只照录电机样本里的数和页码。止口高度、法兰厚度、外形没有数时按示意画，并在图上写明；螺纹、公差、厚度由减速器厂定。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping

THICKNESS_MM, PILOT_MM = 8.0, 3.0            # 只用来画三维，图上写明是示意
NEEDED = {"pcd_mm": "分度圆直径", "hole_count": "孔数", "hole_diameter_mm": "孔径", "pilot_diameter_mm": "止口直径"}


class OrderDataError(ValueError):
    pass


def _num(pv: Mapping | None) -> float | None:
    v = (pv or {}).get("value", (pv or {}).get("nominal"))
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def flange_data(order: Mapping, resolve: Callable[[str], dict | None]) -> dict:
    """一条定制要求（engine.custom）→ 画图用的数；电机样本缺数时报错，不估"""
    mate = resolve(order["mate"]["component_id"]) or {}
    port = next((p for p in mate.get("ports", []) if p["id"] == order["mate"]["port"]), None)
    if port is None:
        raise OrderDataError(f"组件库里找不到 {order['mate']['model']} 的 {order['mate']['port']}")
    spec = port.get("spec") or {}
    vals = {k: _num(spec.get(k)) for k in NEEDED}
    lost = [NEEDED[k] for k, v in vals.items() if v is None]
    if lost:
        raise OrderDataError(f"{order['mate']['model']} 的样本缺：{'、'.join(lost)}")
    n = int(vals["hole_count"])
    if n < 2 or n % 2:
        raise OrderDataError(f"孔数 {n} 不是偶数，订货图还不会标这种孔位")
    pilot, square, offset = spec["pilot_diameter_mm"], _num(spec.get("square_size_mm")), _num(spec.get("hole_angle_offset_deg"))
    start = 45.0 if offset is None else offset
    r = vals["pcd_mm"] / 2
    return {
        "reducer": order["model"], "motor": order["mate"]["model"], "pcd": vals["pcd_mm"], "holes": n, "hole": vals["hole_diameter_mm"],
        "pilot": vals["pilot_diameter_mm"], "pilot_tol": (pilot.get("tol_lower"), pilot.get("tol_upper")),
        "pilot_male": (spec.get("pilot_kind") or {}).get("value") == "male",
        "square": square, "outline": square or math.ceil(vals["pcd_mm"] + 2.5 * vals["hole_diameter_mm"]), "angle_known": offset is not None,
        "centres": [(r * math.cos(math.radians(start + 360 * i / n)), r * math.sin(math.radians(start + 360 * i / n))) for i in range(n)],
        "items": [dict(i) for i in order["items"]],
    }


def notes(d: Mapping) -> list[str]:
    """图上的说明（中文模板，显示时翻译）"""
    out = [f"订货对象：{d['reducer']} 的电机侧法兰", f"图示为所配电机 {d['motor']} 的安装法兰，减速器法兰的孔位和止口须与它相配",
           "减速器一侧的螺纹、公差和厚度由减速器厂确定"]
    out.append("法兰厚度、止口高度按示意画" if d["square"] else "法兰外形、厚度、止口高度按示意画")
    if not d["angle_known"]:
        out.append("孔的起始角样本没给，按 45° 画")
    return out


def sources(d: Mapping) -> dict[str, list[tuple[str, str]]]:
    """数据出处 → [(名称, 值)]：同一出处的几个数归在一起"""
    by: dict[str, list[tuple[str, str]]] = {}
    for i in d["items"]:
        by.setdefault(i["source"], []).append((i["name"], i["value"]))
    return by
