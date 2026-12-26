"""AI 设计减速箱箱体（ADR-0335）：单级平行轴、直齿、上下剖分，箱座和箱盖两个铸件。

AI 选壁厚、凸缘、底脚、轴承凸台壁、筋；内腔由齿轮和间隙定，螺钉位置按规则排。
坐标：两轴平行 x，箱体对称于 x = 0；剖分面 z = 轴线高；小齿轮轴在 y = 0，大齿轮轴在 y = 中心距；底面 z = 0。
"""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path

from assist import flange_design as F
from assist import housing_design as H
from assist import part_loop as L
from engine import bolt_group as B
from engine.adapters import EDGE_MM

PART = "gearbox"
PROMPT_VERSION = "gearbox/1"
DEFAULT_MODEL = F.DEFAULT_MODEL
ROOT = F.ROOT
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "gearbox_design"
EXAMPLE = ROOT / "examples" / "ai-design" / "gearbox-housing" / "requirement.txt"
FILLET_MM = 4.0                     # 铸造内角圆角
CAVITY_R_MM = 6.0                   # 内腔竖棱圆角；外侧同心
PLATE_R_MM = 6.0                    # 凸缘、底脚板四角
GAP_MM = 1.0
MIN_WALL_MM = 6.35                  # 砂型灰铸铁最小壁厚 0.25 in（Engineers Edge, Design For Sand Casting）
MAX_RATIO = 2.0                     # 相邻壁厚比（同上；Atlas Foundry, Gray Iron Casting Design 第 8 条）
COVER_SPIGOT_MM = 2.0
RIB_INSET_MM = 6.0                  # 筋的外端比凸台端面缩进
END_ROW = 8.0                       # 凸缘端部离轴承旁螺钉超过 8 倍螺钉直径时加一排（本模块的规则，不是标准）
FIT = "H7"
RA_BORE_UM = 1.6
Invalid = F.Invalid

_V, _W = L.VALUE, H._W
_GEAR = {"type": "object", "properties": {"pitch_diameter": _V, "tip_diameter": _V}}
_BRG = {"type": "object", "properties": {"model": {"type": "string"}, "quote": {"type": "string"}}}
_SCREW = {"type": "object", "properties": {"size": {**_W, "description": "如 M8"}, **F._BOLT}}
CONDITIONS_TOOL = {"name": "list_conditions", "description": "列出减速箱箱体的设计条件（每个数附原话引用）", "input_schema": {
    "type": "object", "properties": {
        "center_distance": {**_V, "description": "两轴中心距"}, "pinion": {**_GEAR, "description": "小齿轮"}, "gear": {**_GEAR, "description": "大齿轮"},
        "face_width": {**_V, "description": "齿宽（两轮不等宽时取宽的）"}, "pressure_angle": {**_V, "description": "压力角，按度填数"},
        "centered_quote": {"type": "string", "description": "原话里说齿轮在两轴承正中间的那一段；没说就不填"},
        "torque": {**_V, "description": "小齿轮轴的扭矩"}, "alternating": {"type": "boolean", "description": "长期反复作用为 true，偶尔一次的极限载荷为 false"},
        "nature_quote": {"type": "string", "description": "原话里说明是反复还是偶尔的那一段"},
        "no_overhung_quote": {"type": "string", "description": "原话里说轴的外伸端没有外加径向力、轴向力的那一段；没说就不填"},
        "pinion_bearing": {**_BRG, "description": "小齿轮轴的轴承型号"}, "gear_bearing": {**_BRG, "description": "大齿轮轴的轴承型号"},
        "axis_height": {**_V, "description": "轴线到安装底面的高度"}, "side_clearance": {**_V, "description": "齿轮端面到箱体内壁的距离"},
        "tip_clearance": {**_V, "description": "齿顶到侧壁、箱顶内壁的距离"}, "bottom_clearance": {**_V, "description": "大齿轮齿顶到箱底内壁的最小距离"},
        "cover_screws": {"type": "object", "properties": {"size": {**_W, "description": "如 M5"}, "count": _V}, "description": "每个轴承孔固定端盖的螺钉"},
        "bolts_joint": {**_SCREW, "description": "连接箱盖和箱座的螺钉"}, "bolts_base": {**_SCREW, "description": "把箱座固定到机架的螺钉"},
        "interface_friction": {**_V, "description": "箱盖和箱座接合面的摩擦系数"},
        "material": L.MATERIAL, "required_safety": _V, "max_center_change": {**_V, "description": "受载后中心距变化的上限"},
        "questions": {"type": "array", "items": {"type": "string"}}},
    "required": ["center_distance", "pinion", "gear", "face_width", "torque", "pinion_bearing", "gear_bearing", "axis_height", "bolts_joint", "bolts_base"]}}
KEYS = {"wall_mm": "箱壁厚（箱座、箱盖相同）", "flange_thickness_mm": "接合面凸缘厚（上下各一块，一样厚）", "side_flange_mm": "轴承一侧（x 方向）凸缘、底脚从箱壁外面伸出多少，轴承凸台和它齐平",
        "end_flange_mm": "两端（y 方向）凸缘从箱壁外面伸出多少", "foot_thickness_mm": "底脚板厚，也是箱底厚", "foot_end_mm": "两端（y 方向）底脚从箱壁外面伸出多少",
        "boss_wall_mm": "轴承孔壁厚", "rib_thickness_mm": "轴承凸台下面的筋厚"}
PROPOSAL_TOOL = {"name": "propose_gearbox", "description": "提交减速箱箱体方案", "input_schema": {
    "type": "object", "properties": {**{k: {"type": "number", "description": v} for k, v in KEYS.items()},
                                     "reason": {"type": "string", "description": "为什么这样定、改了什么（中文）"}}, "required": [*KEYS, "reason"]}}
SYSTEM_CONDITIONS = f"""你在帮机械工程师设计一个单级平行轴减速箱的箱体（箱座加箱盖）。先把工程师原话里的设计条件列出来，程序会逐项核对。
{L.RULES_CONDITIONS}
4. 摩擦系数、拧紧力矩、性能等级尤其不能按常识补。螺钉的摩擦系数（friction）和接合面的摩擦系数（interface_friction）是两回事，分开填。
5. 齿轮在两轴承正中间、轴的外伸端没有外加力，原话说了才填对应的 quote；没说就不填，由程序去问。
6. 无量纲的数（安全系数、摩擦系数、螺钉个数）和压力角不写 unit。轴承的尺寸由程序从零件库取。
必须调用一次工具 list_conditions。"""
SYSTEM_PROPOSAL = f"""你在设计一个单级平行轴减速箱的箱体，灰铸铁铸造后机加工，沿两轴所在水平面剖分成箱座和箱盖。结构已定：
箱座是矩形箱壁，下面是底脚板（兼箱底），上口是凸缘，四个半圆轴承凸台，每个凸台下面一条筋；箱盖是矩形箱壁带箱顶、凸缘、四个半圆轴承凸台。
内腔尺寸由齿轮和间隙定。螺钉位置由程序排：每个轴承孔两旁都有合箱螺钉（两孔之间共用一颗），端部太远时再加一排；地脚螺钉在两端、凸缘外面，从上面能直接拧。
坐标：x 沿轴线，y 是中心距方向，z 向上。
1. 你只选：{'、'.join(v.split('（')[0].split('，')[0] for v in KEYS.values())}。
2. 壁厚至少 {MIN_WALL_MM:g} mm；凸缘、底脚板、轴承孔壁、筋的厚度都不能超过箱壁厚的 {MAX_RATIO:g} 倍，否则铸造时冷却不匀。
3. 轴承孔壁要放得下端盖螺孔，螺孔两边各留至少 3 mm。轴承凸台长 = 箱壁厚 + 轴承一侧凸缘伸出，要放得下轴承和端盖止口、端盖螺孔不能钻穿。
4. 凸缘越厚，两孔之间的螺钉头越容易避开圆凸台；太薄时螺钉头会压在凸台的圆角上。
5. 各处伸出的下限由程序给；强度、螺钉、不分开、不掀起都由程序算，没通过的项按给出的数字和要求改，说清改了什么。
6. 灰铸铁越厚强度越低，程序按最厚处折减。重量主要由箱壁厚和各处伸出决定：先取几何下限附近，再看强度，不要一点点试。
7. 尺寸取整到 0.5 mm 或常用尺寸；不要编造条件里没有的东西。
必须调用一次工具 propose_gearbox。"""
ASSUMPTIONS = [*F.ASSUMPTIONS[:2], "正转、反转各算一次；齿轮力平均分给两端的轴承，轴承力作用在整段轴承孔上",
               "合箱螺钉：每个轴承的力只由它两旁的两颗螺钉分担，不计别的螺钉帮忙", "接合面不分开由手算保证，有限元里箱座和箱盖按一个整体算",
               "有限元模型没有合箱螺孔和端盖螺孔；形状、载荷左右对称，只算一半", "底脚按刚性、整个底面贴合，不计箱体和齿轮的自重；机架一侧的螺纹没有校核",
               "灰铸铁强度按最厚处的壁厚取铸件本体预期抗拉强度；疲劳用拉压疲劳极限，按同一比例折减",
               "轴承寿命、轴和齿轮的强度不在这里校核", "拔模斜度、铸造外圆角、加工余量没有建进模型"]
_val = F._pv


def _down(sf: float) -> float:
    return H._down(sf)


def _bearing(rd: L.Reader, v, library, side: str) -> dict | None:
    model = rd.word(v, "model", f"{side}轴承")
    if not model:
        return None
    hit = next((x for x in library.all() if str(x.get("model", "")).upper() == model.upper() and x.get("category") == "bearing"), None)
    b, why = H.bearing_data(hit) if hit else (None, "不在零件库")
    if b is None:
        rd.rejected.append(f"轴承 {model}：{why}")
        return None
    return {k: b[k] for k in ("id", "model", "outer_d_mm", "width_mm")}


def check_conditions(ti: dict, statement: str, library) -> tuple[dict, list[str], list[str], list[dict]]:
    rd = L.Reader(statement)
    c: dict = {}
    missing: list[str] = []
    rows = [("center_distance", "length_mm", "中心距", "mm", "center_distance_mm"), ("face_width", "length_mm", "齿宽", "mm", "face_width_mm"),
            ("pressure_angle", None, "压力角", "°", "pressure_angle_deg"), ("torque", "torque_nm", "小齿轮轴扭矩", "N·m", "torque_nm"),
            ("axis_height", "length_mm", "轴线高度", "mm", "axis_height_mm"), ("side_clearance", "length_mm", "齿轮端面到内壁的距离", "mm", "side_clearance_mm"),
            ("tip_clearance", "length_mm", "齿顶到侧壁和箱顶的距离", "mm", "tip_clearance_mm"), ("bottom_clearance", "length_mm", "大齿轮齿顶到箱底的最小距离", "mm", "bottom_clearance_mm"),
            ("interface_friction", None, "接合面摩擦系数", "", "interface_friction"), ("required_safety", None, "安全系数要求", "", "required_safety")]
    for key, field, what, unit, name in rows:
        x = rd.number(ti.get(key), field, what, unit)
        if x is not None and x > 0:
            c[name] = x
        else:
            missing.append(f"原话里没有核对得上的{what}")
    x = rd.number(ti.get("max_center_change"), "length_mm", "中心距变化上限", "mm")
    if x:
        c["max_center_change_mm"] = x
    for key, side in (("pinion", "小齿轮"), ("gear", "大齿轮")):
        v = ti.get(key) if isinstance(ti.get(key), dict) else {}
        d, da = rd.number(v.get("pitch_diameter"), "length_mm", f"{side}分度圆直径", "mm"), rd.number(v.get("tip_diameter"), "length_mm", f"{side}齿顶圆直径", "mm")
        if d and da:
            c[key] = {"pitch_d_mm": d, "tip_d_mm": da}
        else:
            missing.append(f"{side}的分度圆直径和齿顶圆直径")
    if c.get("pinion") and c.get("gear") and c.get("center_distance_mm"):
        s = (c["pinion"]["pitch_d_mm"] + c["gear"]["pitch_d_mm"]) / 2
        if abs(s - c["center_distance_mm"]) > 0.01:
            missing.append(f"中心距 {c['center_distance_mm']:g} mm 与两个分度圆算出的 {s:g} mm 对不上（变位齿轮还不会）")
        if c["pinion"]["pitch_d_mm"] > c["gear"]["pitch_d_mm"]:
            missing.append("小齿轮比大齿轮大：两个齿轮填反了")
    for key, side in (("pinion_bearing", "小齿轮轴"), ("gear_bearing", "大齿轮轴")):
        b = _bearing(rd, ti.get(key), library, side)
        if b:
            c[key] = b
        else:
            missing.append(f"{side}的轴承（零件库里要有）")
    q = ti.get("centered_quote")
    if not (L._in_statement(q, statement) and re.search(r"正中|中间|centered|midway", q or "", re.IGNORECASE)):
        missing.append("齿轮是不是装在两轴承的正中间（不在中间的还不会）")
    q = ti.get("no_overhung_quote")
    if not (L._in_statement(q, statement) and re.search(r"没有|无|不受|no ", q or "", re.IGNORECASE)):
        missing.append("轴的外伸端有没有外加的径向力、轴向力（皮带、链轮）")
    c["alternating"] = bool(ti.get("alternating"))
    if not L._in_statement(ti.get("nature_quote"), statement):
        rd.rejected.append("扭矩：没有引用原话说明是反复作用还是偶尔一次")
        c["alternating"] = True
    cs = ti.get("cover_screws") if isinstance(ti.get("cover_screws"), dict) else {}
    size, n = rd.word(cs.get("size"), "value", "端盖螺钉规格"), rd.number(cs.get("count"), None, "每个轴承孔的端盖螺钉个数")
    if size and size.upper() in F.seats()["iso4762"] and n in (4, 6, 8):
        c["cover_screws"] = {"size": size.upper(), "count": int(n)}
    else:
        missing.append(f"端盖螺钉的规格（现有 {'、'.join(F.seats()['iso4762'])}）和个数（4、6、8，要避开剖分面）")
    for key, side in (("bolts_joint", "合箱"), ("bolts_base", "地脚")):
        v = ti.get(key) if isinstance(ti.get(key), dict) else {}
        c[key] = F._bolt(rd, v, side)
        size = rd.word(v.get("size"), "value", f"{side}螺钉规格")
        if size:
            c[key]["size"] = size.upper()
        else:
            missing.append(f"{side}螺钉的规格")
        missing += F.bolt_missing(c[key], side)
    mat = rd.material(ti.get("material"))
    if mat and isinstance(H.cast_iron().get(mat), dict) and "body_rm" in H.cast_iron()[mat]:
        c["material"] = mat
    else:
        if mat:
            rd.rejected.append(f"材料 {mat}：减速箱箱体现在只会 HT200、HT250（别的材料没有按壁厚的强度数据）")
        missing.append("原话里没有核对得上的材料")
    return c, rd.rejected, missing, rd.quotes


def limits(cond: dict) -> dict:
    """螺钉头、螺孔要占的地方：各处伸出的下限"""
    s = F.seats()["iso4762"]
    j, b = s[cond["bolts_joint"]["size"]], s[cond["bolts_base"]["size"]]
    near = lambda x: FILLET_MM + GAP_MM + x["dk"] / 2                      # 螺钉到箱壁外面
    edge = lambda x: max(x["dk"] / 2, x["dh"] / 2 + EDGE_MM)               # 螺钉到外边
    return {"joint_off": near(j), "joint_edge": edge(j), "base_edge": edge(b), "base_near": near(b), "head_j": j["dk"] / 2, "head_b": b["dk"] / 2,
            "side": near(j) + edge(j) + 0.5, "cover_wall": float(cond["cover_screws"]["size"][1:]) + 2 * EDGE_MM}


def context(cond: dict, library) -> str:
    q = limits(cond)
    wide = max(cond["pinion_bearing"]["width_mm"], cond["gear_bearing"]["width_mm"]) + COVER_SPIGOT_MM
    d, p = float(cond["cover_screws"]["size"][1:]), F.seats()["iso4762"][cond["cover_screws"]["size"]]["pitch"]
    return (f"程序算好的下限：轴承一侧伸出至少 {q['side']:g} mm；两端凸缘伸出至少 {q['side']:g} mm；"
            f"两端底脚伸出至少 max(凸缘伸出, {FILLET_MM:g}) + {GAP_MM + q['head_b'] + q['base_edge'] + 0.5:g} mm；轴承孔壁至少 {q['cover_wall']:g} mm。\n"
            f"轴承凸台长（箱壁厚 + 轴承一侧伸出）至少 {max(wide, 2 * d + 3 * p + GAP_MM):g} mm。\n"
            f"轴承孔：小齿轮轴 Ø{cond['pinion_bearing']['outer_d_mm']:g}，大齿轮轴 Ø{cond['gear_bearing']['outer_d_mm']:g}。")


def beside(r: float, bore_r: float, tf: float, head: float, hole_r: float) -> float:
    """轴承旁的螺钉离轴线多远：螺钉头要放在凸台根部圆角外面的平面上，螺孔离轴承孔至少 3 mm"""
    R = FILLET_MM
    flat = math.sqrt(max((r + R) ** 2 - (tf + R) ** 2, 0.0))
    return _up(max(flat + GAP_MM + head, bore_r + hole_r + EDGE_MM))


def _up(x: float) -> float:
    """往上取到 0.5 mm"""
    return math.ceil(2 * x - 1e-9) / 2


def geometry(p: dict, cond: dict) -> dict:
    try:
        g = {k: float(p[k]) for k in KEYS}
    except (KeyError, TypeError, ValueError) as ex:
        raise Invalid(f"方案缺尺寸或不是数：{ex}") from ex
    if not all(math.isfinite(v) and v > 0 for v in g.values()):
        raise Invalid("尺寸要为正")
    s, q = F.seats()["iso4762"], limits(cond)
    j, b, cs = s[cond["bolts_joint"]["size"]], s[cond["bolts_base"]["size"]], cond["cover_screws"]
    a, H0, t, tf = cond["center_distance_mm"], cond["axis_height_mm"], g["wall_mm"], g["flange_thickness_mm"]
    tip, r2 = cond["tip_clearance_mm"], cond["gear"]["tip_d_mm"] / 2
    d, pitch = float(cs["size"][1:]), s[cs["size"]]["pitch"]
    xi = cond["face_width_mm"] / 2 + cond["side_clearance_mm"]
    X = xi + t + g["side_flange_mm"]
    y0, y1 = -cond["pinion"]["tip_d_mm"] / 2 - tip, a + r2 + tip
    g.update(center_distance_mm=a, axis_height_mm=H0, inner_half_mm=xi, half_length_mm=X, inner_y_mm=[y0, y1], roof_mm=H0 + r2 + tip, height_mm=H0 + r2 + tip + t,
             fillet_mm=FILLET_MM, cavity_r_mm=CAVITY_R_MM, plate_r_mm=PLATE_R_MM, boss_length_mm=t + g["side_flange_mm"], rib_x_mm=X - RIB_INSET_MM,
             bores=[{"y": y, "d": cond[k]["outer_d_mm"], "boss_d": cond[k]["outer_d_mm"] + 2 * g["boss_wall_mm"]} for y, k in ((0.0, "pinion_bearing"), (a, "gear_bearing"))],
             cover={"size": cs["size"], "count": cs["count"], "offset_deg": 180.0 / cs["count"], "thread_d_mm": d, "pitch_mm": pitch, "thread_depth_mm": 2 * d,
                    "drill_depth_mm": 2 * d + 3 * pitch, "pcd_mm": [round(cond[k]["outer_d_mm"] + g["boss_wall_mm"], 3) for k in ("pinion_bearing", "gear_bearing")]})
    dj = float(cond["bolts_joint"]["size"][1:])
    s1, s2 = (beside(x["boss_d"] / 2, x["d"] / 2, tf, q["head_j"], j["dh"] / 2) for x in g["bores"])
    ys = [-s1, s1 + math.floor(max(a - s1 - s2, 0.0)) / 2, a + s2]
    e0, e1 = -_up(t + q["joint_off"] - y0), a + _up(y1 - a + t + q["joint_off"])
    if ys[0] - e0 > END_ROW * dj:
        ys = [e0, *ys]
    if e1 - ys[-1] > END_ROW * dj:
        ys.append(e1)
    xj, xb = _up(xi + t + q["joint_off"]), math.floor(2 * (X - q["base_edge"])) / 2
    off = max(g["end_flange_mm"], FILLET_MM) + GAP_MM + q["head_b"]
    g.update(joint={"size": cond["bolts_joint"]["size"], "hole_d_mm": j["dh"], "thread_d_mm": dj, "pitch_mm": j["pitch"], "x_mm": xj,
                    "y_mm": ys, "middle_gap_mm": round(a - s1 - s2, 3)},
             base={"size": cond["bolts_base"]["size"], "hole_d_mm": b["dh"], "x_mm": xb, "y_mm": [-_up(t + off - y0), a + _up(y1 - a + t + off)]})
    if min(x["boss_d"] for x in g["bores"]) / 2 <= tf + FILLET_MM or H0 - max(x["boss_d"] for x in g["bores"]) / 2 - g["foot_thickness_mm"] <= 2 * FILLET_MM + 2:
        raise Invalid("轴承凸台要比凸缘高，下面要放得下筋")
    if a <= sum(x["boss_d"] for x in g["bores"]) / 2:
        raise Invalid("两个轴承凸台连在一起：中心距放不下这样的轴承孔壁")
    if g["roof_mm"] - H0 <= max(x["boss_d"] for x in g["bores"]) / 2 + FILLET_MM or g["rib_thickness_mm"] >= min(x["boss_d"] for x in g["bores"]) / 2:
        raise Invalid("箱盖要比轴承凸台高，筋要比凸台窄")
    if g["end_flange_mm"] <= PLATE_R_MM or g["foot_end_mm"] <= PLATE_R_MM or g["side_flange_mm"] <= RIB_INSET_MM + FILLET_MM:
        raise Invalid("凸缘和底脚伸出太少")
    if y0 - t >= -g["bores"][0]["boss_d"] / 2 + 1 and g["end_flange_mm"] < g["bores"][0]["boss_d"] / 2 + y0 - t + FILLET_MM:
        raise Invalid("小齿轮轴的轴承凸台伸到了凸缘外面：加大两端凸缘")
    return g


def joint_holes(g: dict) -> list[tuple[float, float]]:
    return [(sx * g["joint"]["x_mm"], y) for y in g["joint"]["y_mm"] for sx in (-1, 1)]


def base_holes(g: dict) -> list[tuple[float, float]]:
    return [(sx * g["base"]["x_mm"], y) for y in g["base"]["y_mm"] for sx in (-1, 1)]


def cover_holes(g: dict, lid: bool) -> list[tuple[float, float]]:
    """端盖螺孔心 (y, z)，只给上半（箱盖）或下半（箱座）的"""
    cv, out = g["cover"], []
    for b, pcd in zip(g["bores"], cv["pcd_mm"], strict=True):
        for i in range(cv["count"]):
            th = math.radians(cv["offset_deg"] + 360 * i / cv["count"])
            if (math.sin(th) > 0) == lid:
                out.append((b["y"] + pcd / 2 * math.cos(th), g["axis_height_mm"] + pcd / 2 * math.sin(th)))
    return out


def _segment(r: float, h: float) -> float:
    """圆在离圆心 h 以外的弓形面积"""
    return r * r * math.acos(h / r) - h * math.sqrt(r * r - h * h)


def _under_arc(r: float, w: float) -> float:
    """∫(−w..w) √(r²−y²) dy"""
    return w * math.sqrt(r * r - w * w) + r * r * math.asin(w / r)


def _rounded(x: float, y: float, r: float) -> float:
    return x * y - (4 - math.pi) * r * r


def volumes_mm3(g: dict) -> tuple[float, float]:
    """箱座、箱盖没倒内角圆角的体积"""
    c = lambda d: math.pi * d * d / 4
    xi, X, t, tf, tb, H0 = (g[k] for k in ("inner_half_mm", "half_length_mm", "wall_mm", "flange_thickness_mm", "foot_thickness_mm", "axis_height_mm"))
    (y0, y1), rc, rp, cv, Lb = g["inner_y_mm"], g["cavity_r_mm"], g["plate_r_mm"], g["cover"], g["boss_length_mm"]
    outer = _rounded(2 * (xi + t), y1 - y0 + 2 * t, rc + t)
    inner = _rounded(2 * xi, y1 - y0, rc)
    flange = _rounded(2 * X, y1 - y0 + 2 * (t + g["end_flange_mm"]), rp)
    foot = _rounded(2 * X, y1 - y0 + 2 * (t + g["foot_end_mm"]), rp)
    out = X - xi - t                                                         # 凸台露在箱壁外面的长度
    boss = sum(_segment(b["boss_d"] / 2, tf) for b in g["bores"]) * 2 * out
    half_bore = sum(c(b["d"]) / 2 for b in g["bores"]) * 2 * Lb
    cover = 2 * cv["count"] * c(F.tap_drill(cv)) * cv["drill_depth_mm"]              # 每半边：2 端 × 2 孔 × 一半的个数
    n = 2 * len(g["joint"]["y_mm"])
    w = g["rib_thickness_mm"] / 2
    ribs = sum(2 * w * (H0 - tb) - _under_arc(b["boss_d"] / 2, w) for b in g["bores"]) * 2 * (g["rib_x_mm"] - xi - t)
    base = foot * tb + (outer - inner) * (H0 - tb) + (flange - outer) * tf + boss + ribs - half_bore - cover
    base -= n * c(F.tap_drill(g["joint"])) * tf + 4 * c(g["base"]["hole_d_mm"]) * tb
    top = g["roof_mm"] - H0
    lid = outer * (top + t) - inner * top + (flange - outer) * tf + boss - half_bore - cover - n * c(g["joint"]["hole_d_mm"]) * tf
    return base, lid


def fillet_gain_mm3(g: dict) -> tuple[float, float]:
    """内角圆角填上的体积的估计（箱座、箱盖）；两件都含内腔底（顶）一圈"""
    k = (1 - math.pi / 4) * g["fillet_mm"] ** 2
    xi, X, t, tf, tb, H0 = (g[k_] for k_ in ("inner_half_mm", "half_length_mm", "wall_mm", "flange_thickness_mm", "foot_thickness_mm", "axis_height_mm"))
    y0, y1 = g["inner_y_mm"]
    ring = 4 * (xi + t) + 2 * (y1 - y0 + 2 * t)
    cavity = 4 * xi + 2 * (y1 - y0)
    out = X - xi - t
    arcs = sum(2 * math.sqrt((b["boss_d"] / 2) ** 2 - tf ** 2) * 2 for b in g["bores"])      # 凸台占掉的凸缘根部
    round_ = sum(b["boss_d"] * math.acos(2 * tf / b["boss_d"]) for b in g["bores"]) * 2           # 凸台与箱壁
    sides = 8 * out                                                                             # 凸台与凸缘
    lid = k * (ring - arcs + round_ + sides + cavity)
    rib = sum(H0 - b["boss_d"] / 2 - tb for b in g["bores"]) * 4 + 16 * (g["rib_x_mm"] - xi - t)
    return lid + k * (ring + rib), lid


def _geometry_items(g: dict, cond: dict) -> list[dict]:
    out, q = [], limits(cond)

    def least(name, value, limit, note=""):
        out.append(L.item(name, "pass" if value >= limit - 1e-6 else "fail", round(value, 3), f"≥ {limit:g} mm", note))
    t, tf, tb, tw, tr, cv = (g[k] for k in ("wall_mm", "flange_thickness_mm", "foot_thickness_mm", "boss_wall_mm", "rib_thickness_mm", "cover"))
    cast = "砂型灰铸铁的最小壁厚"
    least("箱壁厚", t, MIN_WALL_MM, cast)
    least("筋厚", tr, MIN_WALL_MM, cast)
    least("轴承孔壁厚", tw, max(MIN_WALL_MM, q["cover_wall"]), "端盖螺孔两边各留 3 mm")
    least("凸缘厚", tf, MIN_WALL_MM, cast)
    least("底脚板厚", tb, MIN_WALL_MM, cast)
    thick = max((tf, "凸缘"), (tb, "底脚板"), (tw, "轴承孔壁"), (tr, "筋"))
    ratio = max(thick[0], t) / min(t, tr)
    out.append(L.item("相邻壁厚比", "pass" if ratio <= MAX_RATIO + 1e-9 else "fail", round(ratio, 3), f"≤ {MAX_RATIO:g}", f"最厚的是{thick[1]} {thick[0]:g} mm"))
    least("轴承一侧伸出", g["side_flange_mm"], q["side"], "放得下合箱螺钉头")
    least("两端凸缘伸出", g["end_flange_mm"], q["side"], "放得下合箱螺钉头")
    y0, y1 = g["inner_y_mm"]
    foot = min(g["base"]["y_mm"][0] - (y0 - t - g["foot_end_mm"]), y1 + t + g["foot_end_mm"] - g["base"]["y_mm"][1])
    least("地脚孔边到底脚外边", foot - g["base"]["hole_d_mm"] / 2, q["base_edge"] - g["base"]["hole_d_mm"] / 2,
          "地脚螺钉排在凸缘外面，从上面能直接拧")
    least("中间合箱螺钉头的位置", g["joint"]["middle_gap_mm"], 0.0, "螺钉头要避开两边凸台的圆角：凸缘加厚或孔壁减薄")
    wide = max(cond["pinion_bearing"]["width_mm"], cond["gear_bearing"]["width_mm"]) + COVER_SPIGOT_MM
    least("轴承凸台长", g["boss_length_mm"], wide, "轴承宽加端盖止口 2 mm")
    least("端盖螺孔不钻穿", g["boss_length_mm"] - cv["drill_depth_mm"], GAP_MM, f"螺纹深 {cv['thread_depth_mm']:g}，光孔深 {cv['drill_depth_mm']:g} mm")
    gap = min(abs(y - yc) for y in g["joint"]["y_mm"] for yc, z in cover_holes(g, True) if z - g["axis_height_mm"] < tf + cv["thread_d_mm"]) \
        if any(z - g["axis_height_mm"] < tf + cv["thread_d_mm"] for _, z in cover_holes(g, True)) else math.inf
    if gap < math.inf:
        least("合箱螺孔与端盖螺孔的净距", gap - (g["joint"]["hole_d_mm"] + cv["thread_d_mm"]) / 2, EDGE_MM)
    least("大齿轮齿顶到箱底", g["axis_height_mm"] - cond["gear"]["tip_d_mm"] / 2 - tb, cond["bottom_clearance_mm"], "原话要求")
    return out


def cases(cond: dict) -> list[dict]:
    """正转、反转：每个轴承上的力 [(y, fy, fz) 小齿轮轴, 大齿轮轴]"""
    ft = 2000 * cond["torque_nm"] / cond["pinion"]["pitch_d_mm"]
    fr = ft * math.tan(math.radians(cond["pressure_angle_deg"]))
    a = cond["center_distance_mm"]
    return [{"name": n, "alternating": cond["alternating"], "tangential_n": ft, "radial_n": fr,
             "bearings": [(0.0, -fr / 2, -s * ft / 2), (a, fr / 2, s * ft / 2)]} for n, s in (("正转", 1), ("反转", -1))]


def neighbours(g: dict, k: int) -> list[float]:
    """第 k 个轴承孔（0 小、1 大）两旁的合箱螺钉离轴线的距离"""
    y = g["bores"][k]["y"]
    return [y - max(v for v in g["joint"]["y_mm"] if v < y), min(v for v in g["joint"]["y_mm"] if v > y) - y]


def _bolt_items(g: dict, cond: dict) -> list[dict]:
    from analysis.common import materials

    S, out = cond["required_safety"], []
    spec, mu = cond["bolts_joint"], cond["interface_friction"]
    pre = F.preload(spec)
    f0, fmax = pre["preload_n"], 0.0
    for ld in cases(cond):
        for k, (_, fy, fz) in enumerate(ld["bearings"]):
            if fz <= 0:                                      # 朝下的力由箱座直接承受
                continue
            l1, l2 = neighbours(g, k)
            pull = [fz * l2 / (l1 + l2), fz * l1 / (l1 + l2)]
            fmax = max(fmax, f0 + max(pull))
            side = ("小齿轮轴", "大齿轮轴")[k]
            sep, slip = f0 / max(pull), (2 * f0 - fz) * mu / abs(fy)
            note = f"每个轴承向上 {fz:.0f} N、水平 {abs(fy):.0f} N，由两旁两颗螺钉承担；预紧力 {f0 / 1000:.1f} kN"
            out.append(L.item(f"合箱面不分开（{side}轴承）", "pass" if sep >= S else "fail", _down(sep), S, note))
            out.append(L.item(f"合箱面防滑（{side}轴承）", "pass" if slip >= S else "fail", _down(slip), S, note))
    out += [F.bolt_strength_item(spec, pre, fmax, "合箱"), F.seat_item(spec["size"], cond["material"], fmax, "合箱"),
            F.thread_item(spec["size"], g["flange_thickness_mm"], fmax, materials.get(cond["material"]), S, "合箱")]
    spec = cond["bolts_base"]
    pre = F.preload(spec)
    f0 = pre["preload_n"]
    pts = base_holes(g)
    moment = 2 * sum(y * fz for y, _, fz in cases(cond)[0]["bearings"]) / 1000               # 两端轴承合起来，绕 x
    y0, y1 = g["inner_y_mm"]
    wide, lx = y1 - y0 + 2 * (g["wall_mm"] + g["foot_end_mm"]), 2 * g["half_length_mm"]
    worst, fmax = math.inf, 0.0
    for m in (moment, -moment):
        r = B.check(pts, f0, mu, mx=m)
        worst, fmax = min(worst, r["separation_safety"]), max(fmax, r["max_bolt_force_n"])
    lift = 4 * f0 / (wide * lx) / (abs(moment) * 1000 / (lx * wide ** 2 / 6))
    note = f"箱体受的翻转力矩 {abs(moment):.0f} N·m（两轴扭矩之和），预紧力 {f0 / 1000:.1f} kN"
    out += [L.item("地脚不分开", "pass" if worst >= S else "fail", _down(worst), S, note), L.item("地脚不掀起", "pass" if lift >= S else "fail", _down(lift), S, note),
            F.bolt_strength_item(spec, pre, fmax, "地脚"), F.seat_item(spec["size"], cond["material"], fmax, "地脚")]
    return out


def wall_mm(g: dict) -> float:
    return max(g[k] for k in ("wall_mm", "flange_thickness_mm", "foot_thickness_mm", "boss_wall_mm", "rib_thickness_mm"))


def _strength_items(g: dict, cond: dict) -> list[dict]:
    al, S = H.allowable(cond["material"], wall_mm(g)), cond["required_safety"]
    if al["static_mpa"] is None:
        return [L.item("箱体强度", "unknown", note=al["note"])]
    limit, what = (al["fatigue_mpa"], "疲劳极限") if cond["alternating"] else (al["static_mpa"], "抗拉强度")
    ld = cases(cond)[0]
    f = math.hypot(ld["tangential_n"], ld["radial_n"]) / 2
    tw, Lb = g["boss_wall_mm"], g["boss_length_mm"]
    ring = max(6 * 0.318 * f * (b["d"] + tw) / 2 / (Lb * tw * tw) + f / (2 * Lb * tw) for b in g["bores"])
    moment = ld["tangential_n"] * cond["center_distance_mm"]
    ys = g["base"]["y_mm"]
    y0, y1 = g["inner_y_mm"]
    pull = moment / (ys[1] - ys[0])                          # 一端两颗地脚螺钉多受的力
    arm = max(y0 - g["wall_mm"] - ys[0], ys[1] - y1 - g["wall_mm"])
    foot = 6 * pull * arm / ((2 * g["half_length_mm"] - 2 * g["base"]["hole_d_mm"]) * g["foot_thickness_mm"] ** 2)
    return [L.item(f"{k}的名义强度", "pass" if limit / sig >= S else "fail", _down(limit / sig), S, f"应力 {sig:.1f} MPa，对{what}；{al['note']}")
            for k, sig in (("轴承孔壁", ring), ("底脚", foot))]


def evaluate(p: dict, cond: dict, library=None) -> dict:
    from analysis.common import materials

    if not isinstance(p, dict):
        raise Invalid("方案不是对象")
    g = geometry(p, cond)
    items = _geometry_items(g, cond)
    if not any(i["status"] == "fail" for i in items):
        items += [*_bolt_items(g, cond), *_strength_items(g, cond)]
    rho = materials.get(cond["material"])["density_kg_m3"] * 1e-9
    mass = (sum(volumes_mm3(g)) + sum(fillet_gain_mm3(g))) * rho
    return {"items": items, "overall": L.overall(items), "mass_kg": round(mass, 4), "geometry": g}


def finish(rd: dict, cond: dict, work: Path) -> dict:
    from assist import gearbox_model

    return gearbox_model.fea(rd["geometry"], cond, work)


def design(statement: str, client, library, **kw) -> dict:
    return L.design(sys.modules[__name__], statement, client, library, **kw)


def main(argv: list[str] | None = None) -> int:
    from assist import gearbox_model

    return L.cli(sys.modules[__name__], gearbox_model, "AI 设计减速箱箱体、代码校核（ADR-0335）", argv)


if __name__ == "__main__":
    raise SystemExit(main())
