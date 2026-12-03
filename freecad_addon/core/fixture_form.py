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


KINDS = _leaf_kinds()

# (字段, 标签, 表单初值)
DIMENSIONS: dict[str, list[tuple[str, str, float]]] = {
    k: [("length_mm", "长（mm，x 向）", L), ("width_mm", "宽（mm，y 向）", W), ("height_mm", "高（mm，安装面到工作面）", H)]
    for k, (L, W, H) in {
        "base_plate": (400, 400, 40), "base_angle": (200, 100, 150), "base_cube": (150, 150, 150),
        "support_block": (100, 50, 40), "spacer": (50, 50, 10), "adjustable_support": (30, 30, 45),
        "locating_pin_round": (20, 20, 30), "locating_pin_diamond": (20, 20, 30), "locating_plate": (50, 20, 30),
        "v_block": (100, 50, 40), "stop": (40, 20, 25), "clamp_strap": (80, 30, 30), "side_clamp": (50, 40, 30),
        "toggle_clamp": (60, 40, 50), "connection_plate": (150, 50, 20)}.items()
}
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
        opt[key] = text if key == "clamping_force_condition" else _num(text, label)
    if "height_max_mm" in opt:
        opt["height_range_mm"] = [d["height_mm"], opt.pop("height_max_mm")]
    if ("clamp_height_min_mm" in opt) != ("clamp_height_max_mm" in opt):
        raise FormError("能压的最低、最高高度要一起填，或者都不填")
    if "clamp_height_min_mm" in opt:
        opt["clamp_height_range_mm"] = [opt.pop("clamp_height_min_mm"), opt.pop("clamp_height_max_mm")]
    if ("clamping_force_n" in opt) != ("clamping_force_condition" in opt):
        raise FormError("夹紧力和它的工况要一起填（照厂商原文），或者都不填")
    if kind == "base_cube":
        if not faces:
            raise FormError("方箱至少选一个带孔网的工作面")
        opt["faces"] = list(faces)
    MEMORY.system = {k: str(v) for k, v in system.items() if (v or "").strip()}
    return {"kind": kind, "dimensions": d, "system": sysd, "material": material, "options": opt}
