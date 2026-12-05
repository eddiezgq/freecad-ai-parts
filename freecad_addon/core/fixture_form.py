"""“按尺寸生成”夹具元件的表单（ADR-0164 第 1a 步）：表单里有哪些格子、表单初值，以及把填好的表单变成
generate_fixture_element 的入参。纯函数，不依赖 FreeCAD 与 Qt。

尺寸初值只是表单初值（人会改），不写进任何元件数据。孔系（孔距、定位孔径、螺纹）没有初值：按人手里的元件目录填，
程序不猜；同一会话里填过一次，下次打开表单时带上次填的（FixtureMemory）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from engine.fixture import elements as E

TREE = Path(__file__).resolve().parents[2] / "data" / "taxonomy" / "fixture.json"


def _leaf_kinds() -> dict[str, str]:
    """分类树叶节点 id → 元件种类（读 data/taxonomy/fixture.json）"""
    out: dict[str, str] = {}

    def walk(nodes):
        for n in nodes:
            kinds = ((n.get("match") or {}).get("params") or {}).get("element_kind")
            if isinstance(kinds, str):
                out[n["id"]] = kinds
            walk(n.get("children") or [])

    walk(json.loads(TREE.read_text(encoding="utf-8"))["nodes"])
    return out


# (字段, 标签, 表单初值)
DIMENSIONS: dict[str, list[tuple[str, str, float]]] = {
    k: [("length_mm", "长（mm，x 向）", L), ("width_mm", "宽（mm，y 向）", W), ("height_mm", "高（mm，安装面到工作面）", H)]
    for k, (L, W, H) in {
        "base_plate": (400, 400, 40), "base_angle": (200, 100, 150), "base_cube": (150, 150, 150),
        "support_block": (100, 50, 40), "spacer": (50, 50, 10), "adjustable_support": (30, 30, 45),
        "locating_pin_round": (20, 20, 30), "locating_pin_diamond": (20, 20, 30), "locating_plate": (50, 20, 30),
        "v_block": (100, 50, 40), "stop": (40, 20, 25), "clamp_strap": (80, 30, 30), "side_clamp": (50, 40, 30),
        "toggle_clamp": (60, 40, 50), "connection_plate": (150, 50, 20), "hydraulic_swing_clamp": (60, 60, 80),
        "hydraulic_block_cylinder": (60, 50, 60), "pneumatic_swing_clamp": (50, 50, 80), "pneumatic_cylinder": (50, 40, 60),
        "hydraulic_work_support": (40, 40, 60)}.items()
}
# 分类树叶节点 → 种类。有表单（当场生成器）的才进 KINDS；只能从目录入库的（零点卡盘、虎钳、钻套、紧固件等，ADR-0177）进
# CATALOG_ONLY：浏览器对这些叶节点不显示“生成”，只列已入库的元件。
_LEAVES = _leaf_kinds()
KINDS = {leaf: k for leaf, k in _LEAVES.items() if k in DIMENSIONS}
CATALOG_ONLY = {leaf: k for leaf, k in _LEAVES.items() if k not in DIMENSIONS}
# 种类专属：(字段, 标签, 必填)
OPTIONS: dict[str, list[tuple[str, str, bool]]] = {
    "adjustable_support": [("height_max_mm", "最大高度（mm；最小高度即上面的高）", True)],
    "locating_pin_round": [("pin_diameter_mm", "销径（mm，与工件配合的工作段）", True)],
    "locating_pin_diamond": [("pin_diameter_mm", "销径（mm）", True), ("pin_land_width_mm", "圆弧带宽（mm）", True)],
    "v_block": [("v_angle_deg", "V 形夹角（度）", True), ("v_width_mm", "V 口开口宽度（mm）", True)],
    "clamp_strap": [("clamp_reach_mm", "压紧点到安装孔中心（mm）", False),
                    ("clamp_height_min_mm", "能压的最低高度（mm，离安装面）", False),
                    ("clamp_height_max_mm", "能压的最高高度（mm，离安装面）", False), ("clamping_force_n", "夹紧力（N，厂商给的）", False),
                    ("clamping_force_condition", "夹紧力的工况（厂商原文，如拧紧力矩）", False)],
    "side_clamp": [("clamp_reach_mm", "压紧点到安装孔中心（mm）", False),
                    ("clamp_height_min_mm", "能压的最低高度（mm，离安装面）", False),
                    ("clamp_height_max_mm", "能压的最高高度（mm，离安装面）", False), ("clamping_force_n", "夹紧力（N，厂商给的）", False),
                   ("clamping_force_condition", "夹紧力的工况（厂商原文）", False)],
    "toggle_clamp": [("clamp_reach_mm", "压紧点到安装孔中心（mm）", False),
                    ("clamp_height_min_mm", "能压的最低高度（mm，离安装面）", False),
                    ("clamp_height_max_mm", "能压的最高高度（mm，离安装面）", False), ("clamping_force_n", "夹紧力（N，厂商给的）", False),
                     ("clamping_force_condition", "夹紧力的工况（厂商原文）", False)],
}
_HEIGHTS = [("clamp_height_min_mm", "能压的最低高度（mm，离安装面）", False),
            ("clamp_height_max_mm", "能压的最高高度（mm，离安装面）", False)]
_PRESSURE = [("pressure_min_mpa", "最低工作压力（MPa）", False), ("pressure_max_mpa", "最高工作压力（MPa）", False)]
_SWING = [*_HEIGHTS, ("arm_min_mm", "最短臂长（mm）", False), ("arm_max_mm", "最长臂长（mm）", False),
          ("swing_angle_deg", "转角（度）", False), ("swing_direction", "转向（cw 顺时针 / ccw 逆时针，从上往下看压下时）", False),
          ("clamp_stroke_mm", "压紧行程（mm，转角之后）", False), *_PRESSURE,
          ("clamping_force_table", "夹紧力表（每行 压力 MPa, 臂长 mm, 夹紧力 N；行间用分号）", False)]
_STRAIGHT = [("clamp_reach_mm", "压紧点到安装孔中心（mm）", False), *_HEIGHTS,
             ("clamp_stroke_mm", "压紧行程（mm）", False), *_PRESSURE,
             ("clamping_force_table", "夹紧力表（每行 压力 MPa, 0, 夹紧力 N；行间用分号）", False)]
_BODY = [("body_diameter_mm", "缸体直径（mm，圆柱缸体；方块缸体不填）", False),
         ("flange_thickness_mm", "法兰厚（mm，法兰外形即上面的长、宽）", False)]
_ARM = [("rod_diameter_mm", "活塞杆直径（mm）", False), ("arm_width_mm", "压臂宽（mm）", False),
        ("arm_thickness_mm", "压臂厚（mm）", False), ("contact_bolt_diameter_mm", "压紧螺钉直径（mm）", False),
        ("contact_bolt_length_mm", "压紧螺钉伸出压臂底面的长度（mm）", False)]
_SWING += [("swing_stroke_mm", "转角行程（mm，边转边升的那段）", False), *_BODY, *_ARM,
           ("admissible_pressure_table", "允许压力表（每行 臂长 mm, 最高压力 MPa；行间用分号）", False)]
_STRAIGHT += [*_BODY, *_ARM]
OPTIONS.update({
    "hydraulic_swing_clamp": _SWING, "pneumatic_swing_clamp": _SWING,
    "hydraulic_block_cylinder": _STRAIGHT, "pneumatic_cylinder": _STRAIGHT,
    "hydraulic_work_support": [("height_max_mm", "最大高度（mm；最小高度即上面的高）", True), *_PRESSURE,
                               ("support_load_table", "承载表（每行 压力 MPa, 承载力 N；行间用分号）", False),
                               ("body_height_mm", "缸体高（mm，柱塞从这里伸出）", False), *_BODY,
                               ("plunger_diameter_mm", "柱塞直径（mm）", False)],
})
TEXT_OPTIONS = ("clamping_force_condition", "swing_direction")
TABLE_OPTIONS = ("clamping_force_table", "support_load_table", "admissible_pressure_table")
SYSTEM = [("pitch_x_mm", "孔距 x（mm）", True), ("pitch_y_mm", "孔距 y（mm）", True),
          ("locating_bore_diameter_mm", "定位孔径（mm）", True), ("thread", "螺纹（如 M12）", False),
          ("locating_fit", "定位孔公差带（如 H7）", False), ("system_name", "孔系名称（目录里的叫法）", False),
          ("source", "孔系来历（如：某厂目录第几页）", False)]
MATERIALS = [("steel", "钢"), ("cast_iron", "铸铁"), ("aluminum_alloy", "铝合金")]
CUBE_FACES = [("top", "顶面"), ("front", "前面（−y）"), ("back", "后面（+y）"), ("left", "左面（−x）"), ("right", "右面（+x）")]


def parts_for(which: str, components) -> list:
    """分类树只列自己的零件：夹具元件库只列 fixture_element，机器人库列其余的（不让对方的零件挤进“未归类”）"""
    fixture = which == "fixture"
    return [c for c in components if (c.get("category") == "fixture_element") == fixture]


class FormError(ValueError):
    pass


@dataclass
class FixtureMemory:
    """同一会话里上次填的孔系（下次打开表单时带上）；不存盘，不进任何元件数据"""

    system: dict[str, str] = field(default_factory=dict)


MEMORY = FixtureMemory()


def _num(text: str, what: str) -> float:
    try:
        v = float(text)
    except (TypeError, ValueError):
        raise FormError(f"{what} 要填数字") from None
    if v <= 0:
        raise FormError(f"{what} 要为正")
    return v


def _table(text: str, what: str) -> list[list[float]]:
    """“10, 60, 3000; 25, 60, 7000” → [[10, 60, 3000], [25, 60, 7000]]（行间分号或换行，格间逗号或空格）"""
    rows = []
    for line in text.replace("\n", ";").replace("；", ";").split(";"):
        cells = line.replace("，", ",").replace(",", " ").split()
        if not cells:
            continue
        try:
            rows.append([float(c) for c in cells])
        except ValueError:
            raise FormError(f"{what} 要填数字") from None
    return rows


def tool_args(kind: str, dims: Mapping[str, str], system: Mapping[str, str], material: str,
              options: Mapping[str, str], faces: list[str] | None = None) -> dict:
    """填好的表单 → generate_fixture_element 的入参；填得不对时抛 FormError（说清哪一格）"""
    if kind not in E.KIND_TEXT:
        raise FormError(f"不认识的元件种类 {kind}")
    labels = {k: t for k, t, _ in DIMENSIONS[kind]}
    d = {k: _num(dims.get(k, ""), labels[k]) for k in labels}
    sysd: dict = {}
    for key, label, need in SYSTEM:
        text = (system.get(key) or "").strip()
        if not text:
            if need:
                raise FormError(f"孔系的“{label}”要填（按你的元件目录，程序不猜）")
            continue
        sysd[key] = _num(text, label) if key.endswith("_mm") else text
    opt: dict = {}
    for key, label, need in OPTIONS.get(kind, []):
        text = (options.get(key) or "").strip()
        if not text:
            if need:
                raise FormError(f"“{label}”要填")
            continue
        if key in TEXT_OPTIONS:
            opt[key] = text
        elif key in TABLE_OPTIONS:
            opt[key] = _table(text, label)
        else:
            opt[key] = _num(text, label)
    if "height_max_mm" in opt:
        opt["height_range_mm"] = [d["height_mm"], opt.pop("height_max_mm")]
    if ("clamp_height_min_mm" in opt) != ("clamp_height_max_mm" in opt):
        raise FormError("能压的最低、最高高度要一起填，或者都不填")
    if "clamp_height_min_mm" in opt:
        opt["clamp_height_range_mm"] = [opt.pop("clamp_height_min_mm"), opt.pop("clamp_height_max_mm")]
    for lo, hi, name, what in (("pressure_min_mpa", "pressure_max_mpa", "operating_pressure_range_mpa", "最低、最高工作压力"),
                               ("arm_min_mm", "arm_max_mm", "arm_length_range_mm", "最短、最长臂长")):
        if (lo in opt) != (hi in opt):
            raise FormError(f"{what}要一起填，或者都不填")
        if lo in opt:
            opt[name] = [opt.pop(lo), opt.pop(hi)]
    if ("clamping_force_n" in opt) != ("clamping_force_condition" in opt):
        raise FormError("夹紧力和它的工况要一起填（照厂商原文），或者都不填")
    if kind == "base_cube":
        if not faces:
            raise FormError("方箱至少选一个带孔网的工作面")
        opt["faces"] = list(faces)
    MEMORY.system = {k: str(v) for k, v in system.items() if (v or "").strip()}
    return {"kind": kind, "dimensions": d, "system": sysd, "material": material, "options": opt}
