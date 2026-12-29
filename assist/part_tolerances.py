"""盘类零件图上的公差、粗糙度取值（ADR-0349，纯函数，不依赖界面）。

Eddie 2026-12-26：“没有材料和公差，这些图纸没什么用。” AI 出的法兰图原来只有形状尺寸，公差列成“请人补”。
这里按每个尺寸起什么作用给公差带，写明依据；和别的零件配合、而零件库又没有对方公差的（上游的定心止口），仍旧不编，留给人。
数值由问渠的配合公差表（GB/T 1800.1-2020）算，这里只给代号或偏差。
"""

from __future__ import annotations

THICK = "±0.1"               # 贴合面之间的厚度
FLAT_MM, PARALLEL_MM = 0.03, 0.04
RA_FACE, RA_REST = "3.2", "6.3"


def disc(g: dict) -> dict:
    """法兰盘。g：assist/flange_model 的 geometry。返回 {"fits": {哪个尺寸: 代号或偏差}, "flat", "parallel", "ra", "ra_rest", "marks": [依据]}"""
    d = g["diameter_mm"]
    fits = {"outer": "h8", "total": THICK, "hole_a": "H13"}
    marks = ["外圆 h8：一次装夹车出，作基准 B（孔组的位置、找正都量它）",
             "通孔、沉孔 H13：GB/T 5277（ISO 273）中等装配、GB/T 152.3（ISO 4762 螺钉的沉孔）",
             f"总厚 {THICK}：两个贴合面之间，关系到小臂的轴向位置；设计取值，整机有要求时照整机改"]
    if g.get("boss_height_mm"):
        fits |= {"boss": "h11", "boss_h": THICK}
        marks.append("凸台外圆 h11：不和别的零件配合，只防碰")
    if g.get("bore_mm"):
        fits["bore"] = "H11"
        marks.append("中心孔 H11：让位、过线，不配合")
    marks += [f"两个贴合面平行度 {PARALLEL_MM:g}：倾斜最多 {PARALLEL_MM / d * 1000:.2f} mm/m；设计取值",
              f"A 面平面度 {FLAT_MM:g}、贴合面 Ra {RA_FACE}：靠摩擦传扭矩的干贴合面；设计取值",
              "螺纹 6H：GB/T 197 推荐的内螺纹公差带（中等精度）"]
    return {"fits": fits, "flat": FLAT_MM, "parallel": PARALLEL_MM, "ra": RA_FACE, "ra_rest": RA_REST, "thread": "6H", "marks": marks}
