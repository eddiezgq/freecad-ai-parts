"""AI 设计轴承座（ADR-0332）：整体式，带底脚；轴承从端面装入、另一头有挡肩，端盖用螺钉固定。

AI 选底脚宽、长度、底脚厚、孔筒外径、底脚螺钉排布、筋厚；轴承孔、挡肩、圆角照零件库取，轴线高取原话，其余按规则。
坐标：底面 z = 0；轴承孔轴线平行 x、高 H，装端盖的端面在 x = 0；对称于 y = 0。
"""

from __future__ import annotations

import math
import sys
from functools import cache
from pathlib import Path

import yaml

from assist import flange_design as F
from assist import part_loop as L
from engine import bolt_group as B
from engine.adapters import EDGE_MM

PART = "housing"
PROMPT_VERSION = "housing/1"
DEFAULT_MODEL = F.DEFAULT_MODEL
ROOT = F.ROOT
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "housing_design"
EXAMPLE = ROOT / "examples" / "ai-design" / "bearing-housing" / "requirement.txt"
CAST_IRON = ROOT / "analysis" / "common" / "cast_iron.yaml"
FILLET_MM = 3.0                     # 铸造内角圆角
HEAD_GAP_MM = 1.0
MIN_WALL_MM = 5.0                   # 灰铸铁强度表从壁厚 5 mm 起（GB/T 9439-2010 表 1）
COVER_SPIGOT_MM = 2.0               # 轴承孔比轴承宽多出的深度，端盖止口压进去
RIB_LAND_MM = 5.0                   # 筋外端的平头
RIB_HEIGHT = 0.75                   # 筋顶在底脚上面到轴线之间的位置
FIT = "H7"
RA_BORE_UM = 1.6
Invalid = F.Invalid

_V = L.VALUE
_W = {"type": "object", "properties": {"value": {"type": "string"}, "quote": {"type": "string"}}}
CONDITIONS_TOOL = {"name": "list_conditions", "description": "列出轴承座的设计条件（每个数附原话引用）", "input_schema": {
    "type": "object", "properties": {
        "bearing": {"type": "object", "properties": {"model": {"type": "string"}, "quote": {"type": "string"}}, "description": "轴承型号"},
        "axis_height": {**_V, "description": "轴承孔轴线到安装底面的高度"},
        "outer_ring_still_quote": {"type": "string", "description": "原话里说外圈不转、载荷方向不随外圈转的那一段；没说就不填"},
        "speed": _V, "life": {**_V, "description": "轴承寿命要求"}, "equivalent_load": {**_V, "description": "原话给的轴承当量载荷"},
        "loads": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "alternating": {"type": "boolean", "description": "长期反复作用的工作载荷为 true，偶尔一次的极限载荷为 false"},
            "nature_quote": {"type": "string", "description": "原话里说明是反复还是偶尔的那一段"},
            "radial_force": {**_V, "description": "轴作用在轴承座上的径向力"}, "direction": {"enum": ["up", "down", "side"]},
            "direction_quote": {"type": "string", "description": "原话里说这个力方向的那一段"},
            "axial_force": {**_V, "description": "轴向力"}}, "required": ["name", "alternating", "nature_quote"]}},
        "cover_screws": {"type": "object", "properties": {"size": {**_W, "description": "如 M4"}, "count": _V, **F._BOLT}, "description": "固定端盖的螺钉"},
        "bolts_base": {"type": "object", "properties": {"size": {**_W, "description": "如 M6"}, **F._BOLT}, "description": "把底脚固定到机架的螺钉"},
        "interface_friction": {**_V, "description": "底面与机架的摩擦系数"},
        "material": L.MATERIAL, "required_safety": _V, "max_displacement": {**_V, "description": "轴承中心位移上限"},
        "max_width": {**_V, "description": "底脚宽度上限"}, "max_length": {**_V, "description": "沿轴线的长度上限"},
        "questions": {"type": "array", "items": {"type": "string"}}},
    "required": ["bearing", "axis_height", "loads", "cover_screws", "bolts_base"]}}
PROPOSAL_TOOL = {"name": "propose_housing", "description": "提交轴承座方案", "input_schema": {
    "type": "object", "properties": {
        "width_mm": {"type": "number", "description": "底脚宽（y 方向）"}, "length_mm": {"type": "number", "description": "沿轴线的长度（x 方向）"},
        "base_thickness_mm": {"type": "number", "description": "底脚厚"}, "barrel_diameter_mm": {"type": "number", "description": "孔筒外径，立座与它等宽"},
        "holes_per_side": {"type": "integer", "description": "每侧底脚螺钉数，1 或 2"},
        "hole_pitch_y_mm": {"type": "number", "description": "左右两侧底脚孔的间距"},
        "hole_pitch_x_mm": {"type": "number", "description": "每侧 2 个螺钉时的前后孔距；1 个时填 0"},
        "rib_thickness_mm": {"type": "number", "description": "筋厚，0 为不加；每侧 2 个螺钉时才能加"},
        "reason": {"type": "string", "description": "为什么这样排、改了什么（中文）"}},
    "required": ["width_mm", "length_mm", "base_thickness_mm", "barrel_diameter_mm", "holes_per_side", "hole_pitch_y_mm", "hole_pitch_x_mm",
                 "rib_thickness_mm", "reason"]}}

SYSTEM_CONDITIONS = f"""你在帮机械工程师设计一个整体式轴承座。先把工程师原话里的设计条件列出来，程序会逐项核对。
{L.RULES_CONDITIONS}
4. 摩擦系数、拧紧力矩、性能等级尤其不能按常识补。螺钉的摩擦系数（friction）和接合面的摩擦系数（interface_friction）是两回事，分开填。
5. 力的方向只有向上 up、向下 down、水平 side 三种；原话给了几个方向的力，每个方向单独列成一个工况，并给出原话里说方向的那段。
6. 无量纲的数（安全系数、摩擦系数、螺钉个数）不写 unit。轴承的尺寸、额定载荷由程序从零件库取，不用你给。
必须调用一次工具 list_conditions。"""
SYSTEM_PROPOSAL = """你在设计一个整体式轴承座，灰铸铁铸造后机加工。结构已定：底脚在下，中间是与孔筒等宽的实心立座，上面是半圆的孔筒；沿轴线（x）从头到尾截面相同。
轴承从 x = 0 的端面装入，靠里面的挡肩定位；端盖用螺钉固定在这个端面上。轴承孔、挡肩孔、端盖螺孔由程序取。
坐标：x 沿轴线，y 横向（对称于 y = 0），z 向上，底面 z = 0。
1. 你只选：底脚宽、长度、底脚厚、孔筒外径、每侧底脚螺钉数（1 或 2）、孔距、筋厚。
2. 长度 = 轴承孔深（程序给）+ 挡肩厚，挡肩厚至少 5 mm。每侧 1 个螺钉时，螺钉自动正对轴承中心；这时长度只要放得下螺钉和挡肩。
3. 孔筒外径：孔壁要放得下端盖螺孔，螺孔两边各留至少 3 mm。
4. 底脚螺钉头离立座至少 4 mm（圆角 3 mm + 1 mm），孔边到底脚外边至少 3 mm。各处壁厚至少 5 mm。
5. 筋只能在每侧 2 个螺钉时加在两个螺钉中间，离螺钉头至少 4 mm。小轴承座通常不用加筋。
6. 防滑、不分开、底脚不掀起、螺钉强度、头下压强、寿命、强度都由程序算；没通过的项按给出的数字和要求改，说清改了什么。
7. 灰铸铁越厚强度越低，程序按最厚处折减。重量主要由外形决定：先取几何下限附近，再看强度和位移，不要一点点试。
8. 尺寸取整到 0.5 mm 或常用尺寸；不要编造条件里没有的东西。
必须调用一次工具 propose_housing。"""
ASSUMPTIONS = [*F.ASSUMPTIONS[:2], "底脚按刚性、整个底面贴合；机架一侧的螺纹没有校核（不是本零件）",
               "灰铸铁强度按最厚处的壁厚取铸件本体预期抗拉强度；疲劳用拉压疲劳极限，按同一比例折减",
               "轴承孔比轴承宽深 2 mm，由端盖止口压住外圈；端盖不是本零件", "拔模斜度、铸造圆角、加工余量没有建进模型"]
DIRECTIONS = {"up": (r"上|up", (0.0, 1.0)), "down": (r"下|down", (0.0, -1.0)), "side": (r"水平|横|侧|horizontal|side", (1.0, 0.0))}      # (y, z)
_val = F._pv


@cache
def cast_iron() -> dict:
    return yaml.safe_load(CAST_IRON.read_text(encoding="utf-8"))


def _down(sf: float) -> float:
    """安全系数向下取两位：1.998 写 1.99，不写成“2.0（要求 2.0）不通过”"""
    return math.floor(sf * 100) / 100


def allowable(material: str, wall_mm: float) -> dict:
    """灰铸铁按壁厚折减后的 {static_mpa, fatigue_mpa, scale, note}；查不到的写 None"""
    t = cast_iron().get(material)
    if not isinstance(t, dict) or "body_rm" not in t:
        return {"static_mpa": None, "fatigue_mpa": None, "scale": None, "note": f"材料 {material} 没有按壁厚的强度数据"}
    row = next((r for r in t["body_rm"] if r[0] <= wall_mm <= r[1]), None)
    if row is None:
        return {"static_mpa": None, "fatigue_mpa": None, "scale": None, "note": f"壁厚 {wall_mm:g} mm 超出强度表的范围"}
    k = min(row[2] / t["bar_rm"], 1.0)
    return {"static_mpa": k * t["bar_rm"], "fatigue_mpa": k * t["fatigue_axial_mpa"], "scale": k,
            "note": f"最厚处 {wall_mm:g} mm，本体抗拉强度 {k * t['bar_rm']:g} MPa、疲劳极限 {k * t['fatigue_axial_mpa']:.4g} MPa"}


def bearing_data(comp: dict) -> tuple[dict | None, str | None]:
    p = comp.get("params") or {}
    port = next((x for x in comp.get("ports", []) if x["id"] == "outer"), None)
    got = {"outer_d_mm": _val((port or {}).get("spec") or {}, "diameter_mm"), "width_mm": _val(p, "width_mm"), "cr_n": _val(p, "dynamic_load_rating_n"),
           "c0_n": _val(p, "static_load_rating_n"), "shoulder_max_d_mm": _val(p, "abutment_housing_max_mm"), "fillet_max_mm": _val(p, "fillet_max_mm")}
    miss = [k for k, v in got.items() if v is None]
    if miss:
        return None, "零件库缺 " + "、".join(miss)
    if _val(p, "bearing_kind") != "deep_groove":
        return None, "只会深沟球轴承"
    return {**{k: float(v) for k, v in got.items()}, "id": comp["id"], "model": comp["model"]}, None


def check_conditions(ti: dict, statement: str, library) -> tuple[dict, list[str], list[str], list[dict]]:
    import re

    from engine import rules

    rd = L.Reader(statement)
    c: dict = {}
    missing: list[str] = []
    model = rd.word(ti.get("bearing"), "model", "轴承")
    if model:
        hit = next((x for x in library.all() if str(x.get("model", "")).upper() == model.upper() and x.get("category") == "bearing"), None)
        if hit is None:
            rd.rejected.append(f"轴承 {model} 不在零件库")
        else:
            b, why = bearing_data(hit)
            if b is None:
                rd.rejected.append(f"轴承 {model}：{why}")
            else:
                c["bearing"] = b
    still = ti.get("outer_ring_still_quote")
    if still and L._in_statement(still, statement) and re.search(r"外圈.*(不转|不旋转|静止|固定)|outer ring.*(stationary|does not rotate|fixed)", still, re.IGNORECASE):
        c["outer_ring"] = "stationary"
        if c.get("bearing") and rules.bearing_fit_classes("outer", "stationary", "deep_groove", c["bearing"]["outer_d_mm"]) != {FIT}:
            rd.rejected.append("轴承孔公差带：规则库给的不是唯一的 H7，请人定")
    else:
        missing.append("轴承外圈转不转、载荷方向随不随外圈转（定轴承孔的公差带）")
    for key, field, what, unit, name in (("axis_height", "length_mm", "轴线高度", "mm", "axis_height_mm"), ("speed", "speed_rpm", "转速", "r/min", "speed_rpm"),
                                         ("life", "life_h", "轴承寿命要求", "h", "life_h"), ("equivalent_load", "force_n", "轴承当量载荷", "N", "equivalent_load_n"),
                                         ("max_displacement", "length_mm", "轴承中心位移上限", "mm", "max_displacement_mm"),
                                         ("max_width", "length_mm", "底脚宽度上限", "mm", "max_width_mm"), ("max_length", "length_mm", "长度上限", "mm", "max_length_mm"),
                                         ("interface_friction", None, "接合面摩擦系数", "", "interface_friction"), ("required_safety", None, "安全系数要求", "", "required_safety")):
        x = rd.number(ti.get(key), field, what, unit)
        if x is not None:
            c[name] = x
    loads = []
    for i, ld in enumerate(ti.get("loads") or [], 1):
        if not isinstance(ld, dict):
            continue
        name = str(ld.get("name") or f"工况 {i}")[:40]
        f = rd.number(ld.get("radial_force"), "force_n", f"{name} 径向力", "N") or 0.0
        a = rd.number(ld.get("axial_force"), "force_n", f"{name} 轴向力", "N") or 0.0
        alt = bool(ld.get("alternating"))
        if not L._in_statement(ld.get("nature_quote"), statement):
            rd.rejected.append(f"{name}：没有引用原话说明是反复作用还是偶尔一次")
            alt = True
        d, dq = ld.get("direction"), ld.get("direction_quote")
        if f and not (d in DIRECTIONS and L._in_statement(dq, statement) and re.search(DIRECTIONS[d][0], dq or "", re.IGNORECASE)):
            missing.append(f"{name}：径向力朝哪个方向（向上、向下、水平）")
            continue
        if f or a:
            loads.append({"name": name, "alternating": alt, "radial_force_n": f, "direction": d if f else "down", "axial_force_n": a})
    c["loads"] = loads
    axial = any(ld["axial_force_n"] for ld in loads)
    if axial and not c.get("equivalent_load_n"):
        missing.append("有轴向力：轴承的当量载荷（轴向系数没有收录，程序不估）")
    cs = ti.get("cover_screws") if isinstance(ti.get("cover_screws"), dict) else {}
    c["cover_screws"] = F._bolt(rd, cs, "端盖")
    n = rd.number(cs.get("count"), None, "端盖螺钉个数")
    if n is not None and n == int(n) and 3 <= n <= 12:
        c["cover_screws"]["count"] = int(n)
    b = ti.get("bolts_base") if isinstance(ti.get("bolts_base"), dict) else {}
    c["bolts_base"] = F._bolt(rd, b, "底脚")
    for spec, src, side in ((c["cover_screws"], cs, "端盖"), (c["bolts_base"], b, "底脚")):
        size = rd.word(src.get("size"), "value", f"{side}螺钉规格")
        if size:
            spec["size"] = size.upper()
        else:
            missing.append(f"{side}螺钉的规格")
    if not c["cover_screws"].get("count"):
        missing.append("端盖螺钉的个数（3 到 12）")
    if c["cover_screws"].get("size") and c["cover_screws"]["size"] not in F.seats()["iso4762"]:
        missing.append(f"端盖螺钉 {c['cover_screws']['size']}：尺寸没有收录（现有 {'、'.join(F.seats()['iso4762'])}）")
    mat = rd.material(ti.get("material"))
    if mat:
        if isinstance(cast_iron().get(mat), dict) and "body_rm" in cast_iron()[mat]:
            c["material"] = mat
        else:
            rd.rejected.append(f"材料 {mat}：轴承座现在只会 HT200、HT250（别的材料没有按壁厚的强度数据）")
    for need, what in (("bearing", "轴承（零件库里要有）"), ("axis_height_mm", "轴线高度"), ("speed_rpm", "转速"), ("life_h", "轴承寿命要求"), ("loads", "载荷"),
                       ("material", "材料"), ("interface_friction", "接合面摩擦系数"), ("required_safety", "安全系数")):
        if not c.get(need):
            missing.append(f"原话里没有核对得上的{what}")
    missing += F.bolt_missing(c["bolts_base"], "底脚")
    if axial:
        missing += F.bolt_missing(c["cover_screws"], "端盖")
    return c, rd.rejected, missing, rd.quotes


def cover_wall_min(cond: dict) -> float:
    """放得下端盖螺孔的孔壁"""
    return float(cond["cover_screws"]["size"][1:]) + 2 * EDGE_MM


def context(cond: dict, library) -> str:
    b, s = cond["bearing"], F.seats()["iso4762"][cond["bolts_base"]["size"]]
    return (f"轴承 {b['model']}（程序已取）：孔 Ø{b['outer_d_mm']:g} 深 {b['width_mm'] + COVER_SPIGOT_MM:g} mm，挡肩孔 Ø{b['shoulder_max_d_mm']:g}；轴线高 {cond['axis_height_mm']:g} mm。\n"
            f"端盖螺钉 {cond['cover_screws']['count']} 个 {cond['cover_screws']['size']}：孔壁至少 {cover_wall_min(cond):g} mm。\n"
            f"底脚螺钉 {cond['bolts_base']['size']}：通孔 Ø{s['dh']:g}，头径 {s['dk']:g} mm。每侧 1 个时螺钉在 x = {COVER_SPIGOT_MM + b['width_mm'] / 2:g} mm。")


def geometry(p: dict, cond: dict) -> dict:
    keys = ("width_mm", "length_mm", "base_thickness_mm", "barrel_diameter_mm", "hole_pitch_y_mm", "hole_pitch_x_mm", "rib_thickness_mm")
    try:
        g = {k: float(p[k]) for k in keys}
        g["holes_per_side"] = int(p["holes_per_side"])
    except (KeyError, TypeError, ValueError) as ex:
        raise Invalid(f"方案缺尺寸或不是数：{ex}") from ex
    if not all(math.isfinite(v) for v in g.values()) or min(g[k] for k in keys[:5]) <= 0 or min(g["hole_pitch_x_mm"], g["rib_thickness_mm"]) < 0:
        raise Invalid("尺寸要为正")
    if g["holes_per_side"] not in (1, 2):
        raise Invalid("每侧底脚螺钉只能是 1 个或 2 个")
    if g["holes_per_side"] == 1:
        if g["rib_thickness_mm"]:
            raise Invalid("每侧 1 个螺钉时没有地方加筋")
        g["hole_pitch_x_mm"] = 0.0
    b, s = cond["bearing"], F.seats()["iso4762"]
    size, cs = cond["bolts_base"]["size"], cond["cover_screws"]
    d, pitch = float(cs["size"][1:]), s[cs["size"]]["pitch"]
    H, tb, Do = cond["axis_height_mm"], g["base_thickness_mm"], g["barrel_diameter_mm"]
    depth = b["width_mm"] + COVER_SPIGOT_MM
    g.update(axis_height_mm=H, height_mm=H + Do / 2, fillet_mm=FILLET_MM, bore_d_mm=b["outer_d_mm"], bore_depth_mm=depth, shoulder_d_mm=b["shoulder_max_d_mm"],
             bore_fillet_mm=math.floor(b["fillet_max_mm"] * 10 + 1e-9) / 10, bearing_x_mm=COVER_SPIGOT_MM + b["width_mm"] / 2,
             cover={"size": cs["size"], "count": cs["count"], "pcd_mm": round(b["outer_d_mm"] + Do, 3) / 2, "offset_deg": 180.0 / cs["count"], "thread_d_mm": d,
                    "pitch_mm": pitch, "thread_depth_mm": 2 * d, "drill_depth_mm": 2 * d + 3 * pitch},
             base={"size": size, "hole_d_mm": s[size]["dh"]}, rib_land_mm=RIB_LAND_MM, rib_top_mm=round(tb + RIB_HEIGHT * (H - tb), 3))
    g["hole_x_mm"] = [g["bearing_x_mm"]] if g["holes_per_side"] == 1 else [g["length_mm"] / 2 - g["hole_pitch_x_mm"] / 2, g["length_mm"] / 2 + g["hole_pitch_x_mm"] / 2]
    if g["length_mm"] <= depth or Do <= b["outer_d_mm"] or g["width_mm"] <= Do + 2 * FILLET_MM or H - tb <= FILLET_MM:
        raise Invalid("长度要大于孔深，孔筒要大于轴承，底脚要伸出立座，底脚要低于轴线")
    if g["rib_thickness_mm"] and ((g["width_mm"] - Do) / 2 <= RIB_LAND_MM + FILLET_MM or g["rib_top_mm"] - tb <= RIB_LAND_MM + FILLET_MM
                                  or g["length_mm"] - g["rib_thickness_mm"] <= 2 * FILLET_MM):
        raise Invalid("放不下筋")
    return g


def base_holes(g: dict) -> list[tuple[float, float]]:
    return [(x, sy * g["hole_pitch_y_mm"] / 2) for x in g["hole_x_mm"] for sy in (-1, 1)]


def cover_holes(g: dict) -> list[tuple[float, float]]:
    """端盖螺孔心 (y, z)"""
    return [(y, z + g["axis_height_mm"]) for y, z in F.centers(g["cover"])]


def rib_profile(g: dict) -> list[tuple[float, float]]:
    """右侧（y > 0）筋的轮廓 (y, z)"""
    r, tb, w, e = g["barrel_diameter_mm"] / 2, g["base_thickness_mm"], g["width_mm"] / 2, g["rib_land_mm"]
    return [(r, tb), (w, tb), (w, tb + e), (r, g["rib_top_mm"])]


def _area(pts: list[tuple[float, float]]) -> float:
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, [*pts[1:], pts[0]], strict=True))) / 2


def fillet_gain_mm3(g: dict) -> tuple[float, float]:
    """内角圆角填上的体积：（上限, 估计值）。轴承孔底圆角一起算"""
    k = (1 - math.pi / 4) * g["fillet_mm"] ** 2
    small = (1 - math.pi / 4) * g["bore_fillet_mm"] ** 2 * math.pi * (g["bore_d_mm"] - 2 * 0.2234 * g["bore_fillet_mm"])
    tr = g["rib_thickness_mm"]
    if not tr:
        return 2 * k * g["length_mm"] + small, 2 * k * g["length_mm"] + small
    foot = (g["width_mm"] - g["barrel_diameter_mm"]) / 2
    run = 2 * (2 * foot + 2 * (g["rib_top_mm"] - g["base_thickness_mm"]) + g["length_mm"] - tr + tr)          # 每侧：底脚上两条、立座上两条、立座根部、筋顶
    return k * run + small, k * (run - 8 * g["fillet_mm"]) + small


def volume_mm3(g: dict) -> float:
    """没倒内角圆角的体积"""
    c = lambda d: math.pi * d * d / 4
    Lx, Do, cv = g["length_mm"], g["barrel_diameter_mm"], g["cover"]
    v = (g["width_mm"] * g["base_thickness_mm"] + Do * (g["axis_height_mm"] - g["base_thickness_mm"]) + c(Do) / 2) * Lx
    v += 2 * g["rib_thickness_mm"] * _area(rib_profile(g))
    v -= c(g["bore_d_mm"]) * g["bore_depth_mm"] + c(g["shoulder_d_mm"]) * (Lx - g["bore_depth_mm"])
    v -= cv["count"] * c(F.tap_drill(cv)) * min(cv["drill_depth_mm"], Lx)
    return v - 2 * g["holes_per_side"] * c(g["base"]["hole_d_mm"]) * g["base_thickness_mm"]


def _geometry_items(g: dict, cond: dict) -> list[dict]:
    out = []

    def least(name, value, limit, note=""):
        out.append(L.item(name, "pass" if value >= limit - 1e-6 else "fail", round(value, 3), f"≥ {limit:g} mm", note))
    s, b, cv = F.seats()["iso4762"][cond["bolts_base"]["size"]], cond["bearing"], g["cover"]
    Lx, W, tb, Do, tr, r = g["length_mm"], g["width_mm"], g["base_thickness_mm"], g["barrel_diameter_mm"], g["rib_thickness_mm"], g["fillet_mm"]
    head, dh, wall = s["dk"] / 2, s["dh"] / 2, (Do - g["bore_d_mm"]) / 2
    cast = "灰铸铁的强度表从壁厚 5 mm 起"
    least("孔壁厚", wall, max(MIN_WALL_MM, cover_wall_min(cond)), "端盖螺孔两边各留 3 mm")
    least("挡肩厚", Lx - g["bore_depth_mm"], MIN_WALL_MM, cast)
    least("底脚厚", tb, MIN_WALL_MM, cast)
    least("孔壁下面到底面", g["axis_height_mm"] - g["bore_d_mm"] / 2, MIN_WALL_MM, cast)
    if tr:
        least("筋厚", tr, MIN_WALL_MM, cast)
        least("螺钉头到筋的间隙", g["hole_pitch_x_mm"] / 2 - tr / 2 - head, r + HEAD_GAP_MM)
    elif g["holes_per_side"] == 2:
        least("前后螺钉头的间隙", g["hole_pitch_x_mm"] - 2 * head, HEAD_GAP_MM)
    least("螺钉头到立座的间隙", g["hole_pitch_y_mm"] / 2 - head - Do / 2, r + HEAD_GAP_MM)
    least("底脚孔边到外边", W / 2 - g["hole_pitch_y_mm"] / 2 - dh, EDGE_MM)
    least("底脚孔边到端面", min(g["hole_x_mm"][0], Lx - g["hole_x_mm"][-1]) - dh, EDGE_MM)
    left = Lx - cv["drill_depth_mm"]
    out.append(L.item("端盖螺孔不钻穿", "pass" if left >= HEAD_GAP_MM - 1e-6 else "fail", round(left, 3), f"≥ {HEAD_GAP_MM:g} mm", f"螺纹深 {cv['thread_depth_mm']:g}，光孔深 {cv['drill_depth_mm']:g} mm"))
    out.append(L.item("挡肩内径", "pass", g["shoulder_d_mm"], f"≤ {b['shoulder_max_d_mm']:g} mm", "照轴承样本"))
    for key, k2, name in (("max_width_mm", "width_mm", "底脚宽度"), ("max_length_mm", "length_mm", "长度")):
        if cond.get(key):
            out.append(L.item(name, "pass" if g[k2] <= cond[key] + 1e-6 else "fail", g[k2], f"≤ {cond[key]:g} mm"))
    return out


def life_item(cond: dict) -> dict:
    from assist.shaft_design import bearing_life

    b = cond["bearing"]
    p = cond.get("equivalent_load_n") or max(ld["radial_force_n"] for ld in cond["loads"])
    _, h = bearing_life(b["cr_n"], [p], cond["speed_rpm"])
    how = "原话给的" if cond.get("equivalent_load_n") else "取最大径向力，偏保守"
    return L.item(f"轴承 {b['model']} 寿命 h", "pass" if h >= cond["life_h"] else "fail", round(h), cond["life_h"], f"当量载荷 {p:g} N（{how}），C = {b['cr_n']:g} N")


def force(ld: dict) -> tuple[float, float, float]:
    dy, dz = DIRECTIONS[ld["direction"]][1]
    return ld["axial_force_n"], dy * ld["radial_force_n"], dz * ld["radial_force_n"]


def resultant(ld: dict, g: dict, at: tuple[float, float, float], sign: int = 1) -> tuple[list[float], list[float]]:
    """对 at 点的合力 N、合力矩 N·m；sign：轴向力的正反。力作用在轴承中心"""
    fx, fy, fz = force(ld)
    f = [sign * fx, fy, fz]
    r = [g["bearing_x_mm"] - at[0], -at[1], g["axis_height_mm"] - at[2]]
    return f, [v / 1000 for v in (r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0])]


def _bolt_items(g: dict, cond: dict) -> list[dict]:
    Sreq, mu, spec, out = cond["required_safety"], cond["interface_friction"], cond["bolts_base"], []
    pts = base_holes(g)
    n, xc, Lx, W = len(pts), sum(g["hole_x_mm"]) / len(g["hole_x_mm"]), g["length_mm"], g["width_mm"]
    area, wy, wx = Lx * W, W * Lx ** 2 / 6, Lx * W ** 2 / 6
    pre = F.preload(spec)
    f0, fmax = pre["preload_n"], 0.0
    for ld in cond["loads"]:
        worst: dict = {}
        for sign in (1, -1) if ld["axial_force_n"] else (1,):
            f, m = resultant(ld, g, (xc, 0.0, 0.0), sign)
            if n == 2 and abs(m[1]) > 1e-9:                  # 两颗螺钉排在一条线上，轴向力会让底脚绕这条线翘
                return [L.item("底脚螺钉数", "fail", 1, 2, "有轴向力时每侧要 2 个螺钉")]
            r = B.check(pts, f0, mu, fx=f[0], fy=f[1], fz=f[2], mx=m[0], my=m[1], mz=m[2])
            fc, mc = resultant(ld, g, (Lx / 2, 0.0, 0.0), sign)
            clamp = n * f0 / area - abs(n * f0 * (xc - Lx / 2)) / wy
            lost = max(fc[2], 0.0) / area + abs(mc[0]) * 1000 / wx + abs(mc[1]) * 1000 / wy
            r["lift_safety"] = (clamp / lost if clamp > 0 else 0.0) if lost > 0 else None
            fmax = max(fmax, r["max_bolt_force_n"])
            for k in ("slip_safety", "separation_safety", "lift_safety"):
                if r.get(k) is not None:
                    worst[k] = min(worst.get(k, math.inf), r[k])
        for k, what in (("slip_safety", "防滑"), ("separation_safety", "不分开"), ("lift_safety", "不掀起")):
            if k in worst:
                out.append(L.item(f"底脚{what}（{ld['name']}）", "pass" if worst[k] >= Sreq else "fail", _down(worst[k]), Sreq, f"预紧力 {f0 / 1000:.1f} kN"))
    out += [F.bolt_strength_item(spec, pre, fmax, "底脚"), F.seat_item(spec["size"], cond["material"], fmax, "底脚")]
    axial = max(ld["axial_force_n"] for ld in cond["loads"])
    if axial:                                                # 轴向力朝端盖时由端盖螺钉受拉
        from analysis.common import materials

        cs, cv = cond["cover_screws"], g["cover"]
        pc = F.preload(cs)
        each = axial / cv["count"]
        sf = pc["preload_n"] / each
        out.append(L.item("端盖不分开", "pass" if sf >= Sreq else "fail", _down(sf), Sreq, f"轴向力 {axial:g} N 全由端盖螺钉承担，预紧力 {pc['preload_n'] / 1000:.1f} kN"))
        out.append(F.bolt_strength_item(cs, pc, pc["preload_n"] + each, "端盖"))
        out.append(F.thread_item(cs["size"], cv["thread_depth_mm"], pc["preload_n"] + each, materials.get(cond["material"]), Sreq, "端盖"))
    return out


def wall_mm(g: dict) -> float:
    """最厚处的壁厚：立座（沿 x 与沿 y 较小的一个）"""
    return max(min(g["length_mm"], g["barrel_diameter_mm"]), g["base_thickness_mm"])


def _strength_items(g: dict, cond: dict) -> list[dict]:
    al, Sreq = allowable(cond["material"], wall_mm(g)), cond["required_safety"]
    Lx, tb, Do = g["length_mm"], g["base_thickness_mm"], g["barrel_diameter_mm"]
    if al["static_mpa"] is None:
        return [L.item("轴承座强度", "unknown", note=al["note"])]
    t = (Do - g["bore_d_mm"]) / 2
    rm = (Do + g["bore_d_mm"]) / 4
    worst: dict = {}
    for ld in cond["loads"]:
        _, fy, fz = force(ld)
        F_ = math.hypot(fy, fz)
        ring = 6 * 0.318 * F_ * rm / (Lx * t * t) + F_ / (2 * Lx * t)
        _, m = resultant(ld, g, (Lx / 2, 0.0, tb))
        root = 6 * (abs(m[0]) / (Lx * Do * Do) + abs(m[1]) / (Do * Lx * Lx)) * 1000 + abs(fz) / (Lx * Do)
        _, m0 = resultant(ld, g, (Lx / 2, 0.0, 0.0))
        pull = max(fz, 0.0) / 2 + abs(m0[0]) * 1000 / g["hole_pitch_y_mm"]      # 一侧螺钉多受的力，由底脚悬臂传
        net = Lx - g["holes_per_side"] * g["base"]["hole_d_mm"]
        foot = 6 * pull * (g["hole_pitch_y_mm"] - Do) / 2 / (net * tb * tb)
        limit = al["fatigue_mpa"] if ld["alternating"] else al["static_mpa"]
        for name, sig in (("孔筒", ring), ("立座根部", root), ("底脚", foot)):
            if sig > 0 and limit / sig < worst.get(name, (math.inf,))[0]:
                worst[name] = (limit / sig, sig, "疲劳极限" if ld["alternating"] else "抗拉强度")
    return [L.item(f"{k}的名义强度", "pass" if sf >= Sreq else "fail", _down(sf), Sreq, f"应力 {sig:.1f} MPa，对{what}；{al['note']}") for k, (sf, sig, what) in worst.items()]


def evaluate(p: dict, cond: dict, library=None) -> dict:
    from analysis.common import materials

    if not isinstance(p, dict):
        raise Invalid("方案不是对象")
    g = geometry(p, cond)
    items = _geometry_items(g, cond)
    if not any(i["status"] == "fail" for i in items):
        items += [life_item(cond), *_bolt_items(g, cond), *_strength_items(g, cond)]
    mass = (volume_mm3(g) + fillet_gain_mm3(g)[1]) * materials.get(cond["material"])["density_kg_m3"] * 1e-9
    return {"items": items, "overall": L.overall(items), "mass_kg": round(mass, 5), "geometry": g}


def finish(rd: dict, cond: dict, work: Path) -> dict:
    from assist import housing_model

    return housing_model.fea(rd["geometry"], cond, work)


def design(statement: str, client, library, **kw) -> dict:
    return L.design(sys.modules[__name__], statement, client, library, **kw)


def main(argv: list[str] | None = None) -> int:
    from assist import housing_model

    return L.cli(sys.modules[__name__], housing_model, "AI 设计轴承座、代码校核（ADR-0332）", argv)


if __name__ == "__main__":
    raise SystemExit(main())
