"""AI 设计电机安装支架（ADR-0331）：L 形，可加两条侧筋；底板用 4 个螺钉固定，立板上装伺服电机。

AI 选底板长、宽、两块板的厚度、筋厚、底板孔位；轴高取原话，电机孔组、止口孔照零件库取，其余按规则。
坐标：底板底面 z = 0；立板 x = 0 … tv，电机贴在 x = tv 一侧、悬在底板上方，轴指向 −x；对称于 y = 0。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

from assist import flange_design as F
from assist import part_loop as L
from engine import bolt_group as B
from engine import structural as S
from engine.adapters import EDGE_MM, HOLE_GAP_MM

PART = "bracket"
PROMPT_VERSION = "bracket/2"
DEFAULT_MODEL = F.DEFAULT_MODEL
ROOT = F.ROOT
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "bracket_design"
EXAMPLE = ROOT / "examples" / "ai-design" / "motor-bracket" / "requirement.txt"
FILLET_MM = 3.0                     # 内角圆角
RIB_LAND_MM = 5.0                   # 筋两头的平头
HEAD_GAP_MM = 1.0
Invalid = F.Invalid

_V = L.VALUE
CONDITIONS_TOOL = {"name": "list_conditions", "description": "列出电机安装支架的设计条件（每个数附原话引用）", "input_schema": {
    "type": "object", "properties": {
        "motor": {"type": "object", "properties": {"model": {"type": "string"}, "quote": {"type": "string"}}, "description": "装在支架上的电机型号"},
        "axis_height": {**_V, "description": "电机轴线到支架安装底面的高度"},
        "loads": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "alternating": {"type": "boolean", "description": "长期反复作用的工作载荷为 true，偶尔一次的极限载荷为 false"},
            "nature_quote": {"type": "string", "description": "原话里说明是反复还是偶尔的那一段"},
            "belt_force": {**_V, "description": "皮带作用在轴上的合力"}, "direction": {"enum": ["up", "down", "side"]},
            "direction_quote": {"type": "string", "description": "原话里说皮带力方向的那一段"},
            "offset": {**_V, "description": "皮带轮中心到电机安装面的轴向距离"}, "torque": _V}, "required": ["name", "alternating", "nature_quote"]}},
        "bolts_motor": {"type": "object", "properties": F._BOLT, "description": "固定电机的螺钉"},
        "bolts_base": {"type": "object", "properties": {
            "size": {"type": "object", "properties": {"value": {"type": "string", "description": "如 M8"}, "quote": {"type": "string"}}}, **F._BOLT},
            "description": "把底板固定到机架的螺钉（4 个）"},
        "interface_friction": {**_V, "description": "接合面摩擦系数"},
        "material": L.MATERIAL, "required_safety": _V, "max_displacement": {**_V, "description": "支架位移上限"},
        "max_width": {**_V, "description": "支架宽度上限"}, "max_length": {**_V, "description": "底板长度上限"},
        "questions": {"type": "array", "items": {"type": "string"}}},
    "required": ["motor", "axis_height", "loads", "bolts_motor", "bolts_base"]}}
PROPOSAL_TOOL = {"name": "propose_bracket", "description": "提交支架方案", "input_schema": {
    "type": "object", "properties": {
        "length_mm": {"type": "number", "description": "底板长（x 方向，含立板厚）"}, "width_mm": {"type": "number", "description": "支架宽（y 方向）"},
        "base_thickness_mm": {"type": "number"}, "plate_thickness_mm": {"type": "number", "description": "立板厚"},
        "rib_thickness_mm": {"type": "number", "description": "两侧筋的厚度，0 为不加筋"},
        "hole_x1_mm": {"type": "number", "description": "靠立板的一排底板孔的 x"}, "hole_x2_mm": {"type": "number", "description": "远离立板的一排底板孔的 x"},
        "hole_pitch_y_mm": {"type": "number", "description": "底板孔横向孔距"},
        "reason": {"type": "string", "description": "为什么这样排、改了什么（中文）"}},
    "required": ["length_mm", "width_mm", "base_thickness_mm", "plate_thickness_mm", "rib_thickness_mm", "hole_x1_mm", "hole_x2_mm", "hole_pitch_y_mm", "reason"]}}

SYSTEM_CONDITIONS = f"""你在帮机械工程师设计一个伺服电机安装支架。先把工程师原话里的设计条件列出来，程序会逐项核对。
{L.RULES_CONDITIONS}
4. 摩擦系数、拧紧力矩、性能等级尤其不能按常识补。螺钉的摩擦系数（friction）和接合面的摩擦系数（interface_friction）是两回事，分开填。
5. 皮带力方向只有向上 up、向下 down、水平 side 三种，并给出原话里说方向的那段。
6. 无量纲的数（安全系数、摩擦系数）不写 unit。电机的质量、孔位由程序从零件库取，不用你给。
必须调用一次工具 list_conditions。"""
SYSTEM_PROPOSAL = """你在设计一个伺服电机安装支架，整块料铣出来。结构已定：L 形，底板在下、立板竖直；电机装在立板朝底板的一侧，悬在底板上方，轴穿过立板朝外；
两侧可以加三角筋（从底板外端斜到立板顶），筋在电机两旁；内角倒 R3。电机的安装孔、止口孔、立板高度由程序取。
坐标：x 从立板外侧面量起，沿底板；y 横向，支架对称于 y = 0；z 向上。
1. 你只选：底板长、支架宽、底板厚、立板厚、筋厚（0 为不加）、底板 4 个螺钉孔的两个 x 位置和横向孔距。
2. 加筋时：支架宽 − 2 × 筋厚 至少比电机法兰宽 6 mm（两边各 3 mm）；底板孔的螺钉头要在两条筋之间，离筋、立板至少 4 mm（圆角 3 mm + 1 mm）。
3. 不加筋时，支架宽不小于电机法兰宽。孔边到板边至少 3 mm。
4. 防滑、不分开、底板不掀起、螺钉强度、头下压强、螺纹咬合、板的强度都由程序算；没通过的项按给出的数字和要求改，说清改了什么。
5. 强度余量通常很大，重量主要由外形尺寸决定：底板放得下两排螺钉就够，不必和电机一样长。减重时一次减到几何下限附近，不要一点点试。
6. 有位移要求时，加薄筋比加厚板有效；不加筋、把立板加厚到位移刚好够，有时更轻，两种都可以试。手算的位移只计立板，偏小，要留一倍以上余量。
7. 尺寸取整到 0.5 mm 或常用尺寸；不要编造条件里没有的东西。
必须调用一次工具 propose_bracket。"""
ASSUMPTIONS = [*F.ASSUMPTIONS[:2], "电机重心按机身长度的一半，自重方向向下（零件库没有重心位置）",
               "底板按刚性、整个底面贴合；机架一侧的螺纹、电机法兰的头下压强没有校核（不是本零件）",
               "先把支架固定到机架，再装电机：底板螺钉在电机下方时，装上电机后拧不到"]
DIRECTIONS = {"up": (r"上|up", (0.0, 1.0)), "down": (r"下|down", (0.0, -1.0)), "side": (r"水平|横|侧|horizontal|side", (1.0, 0.0))}      # (y, z)


def _val(d, key):
    v = (d or {}).get(key)
    return (v.get("value", v.get("nominal")) if isinstance(v, dict) else v)


def motor_data(comp: dict) -> tuple[dict | None, str | None]:
    """零件库的电机 → 支架要用的数；缺什么说什么"""
    port = next((p for p in comp.get("ports", []) if p["id"] == "mount_flange"), None)
    body = next((p for p in (comp.get("envelope") or {}).get("parts", []) if p.get("label") == "body"), None)
    s = (port or {}).get("spec") or {}
    got = {"square_mm": _val(s, "square_size_mm"), "pilot_mm": _val(s, "pilot_diameter_mm"), "mass_kg": _val(comp.get("params"), "mass_kg"),
           "body_length_mm": _val(body, "length_mm")}
    miss = [k for k, v in got.items() if v is None]
    if port is None or miss or _val(s, "pilot_kind") != "male":
        return None, "零件库缺安装法兰的" + "、".join(miss or ["止口"])
    try:
        h = S.mating(port, comp["model"])
    except S.StructuralError as ex:
        return None, str(ex)
    if h.pattern != "circle" or h.kind != "threaded":
        return None, "电机法兰不是分布圆通孔"
    return {**{k: float(v) for k, v in got.items()}, "id": comp["id"], "size": h.thread, "count": h.count, "pcd_mm": h.pcd_mm,
            "hole_d_mm": float(_val(s, "hole_diameter_mm")), "offset_deg": h.offset_deg or (45.0 if h.count == 4 else 0.0)}, None


def check_conditions(ti: dict, statement: str, library) -> tuple[dict, list[str], list[str], list[dict]]:
    import re

    rd = L.Reader(statement)
    c: dict = {}
    missing: list[str] = []
    model = rd.word(ti.get("motor"), "model", "电机")
    if model:
        hit = next((x for x in library.all() if str(x.get("model", "")).upper() == model.upper() and x.get("category") == "servo_motor"), None)
        if hit is None:
            rd.rejected.append(f"电机 {model} 不在零件库")
        else:
            m, why = motor_data(hit)
            if m is None:
                rd.rejected.append(f"电机 {model}：{why}")
            else:
                c["motor"] = m
    for key, field, what in (("axis_height", "length_mm", "电机轴线高度"), ("max_displacement", "length_mm", "位移上限"),
                             ("max_width", "length_mm", "支架宽度上限"), ("max_length", "length_mm", "底板长度上限")):
        x = rd.number(ti.get(key), field, what, "mm")
        if x is not None:
            c[key + "_mm"] = x
    for key, what in (("interface_friction", "接合面摩擦系数"), ("required_safety", "安全系数要求")):
        x = rd.number(ti.get(key), None, what)
        if x is not None:
            c[key] = x
    loads = []
    for i, ld in enumerate(ti.get("loads") or [], 1):
        if not isinstance(ld, dict):
            continue
        name = str(ld.get("name") or f"工况 {i}")[:40]
        f = rd.number(ld.get("belt_force"), "force_n", f"{name} 皮带力", "N") or 0.0
        off = rd.number(ld.get("offset"), "length_mm", f"{name} 皮带轮到电机安装面", "mm")
        t = rd.number(ld.get("torque"), "torque_nm", f"{name} 扭矩", "N·m") or 0.0
        alt = bool(ld.get("alternating"))
        if not L._in_statement(ld.get("nature_quote"), statement):
            rd.rejected.append(f"{name}：没有引用原话说明是反复作用还是偶尔一次")
            alt = True
        d, dq = ld.get("direction"), ld.get("direction_quote")
        if f and not (d in DIRECTIONS and L._in_statement(dq, statement) and re.search(DIRECTIONS[d][0], dq or "", re.IGNORECASE)):
            missing.append(f"{name}：皮带力朝哪个方向（向上、向下、水平）")
            continue
        if f and off is None:
            missing.append(f"{name}：皮带轮中心离电机安装面多远")
            continue
        if f or t:
            loads.append({"name": name, "alternating": alt, "belt_force_n": f, "direction": d if f else "down", "offset_mm": off or 0.0, "torque_nm": t})
    c["loads"] = loads
    c["bolts_motor"] = F._bolt(rd, ti.get("bolts_motor"), "电机")
    if c.get("motor"):
        c["bolts_motor"]["size"] = c["motor"]["size"]
    b = ti.get("bolts_base") if isinstance(ti.get("bolts_base"), dict) else {}
    c["bolts_base"] = F._bolt(rd, b, "底板")
    size = rd.word(b.get("size"), "value", "底板螺钉规格")
    if size:
        c["bolts_base"]["size"] = size.upper()
    mat = rd.material(ti.get("material"))
    if mat:
        c["material"] = mat
    for need, what in (("motor", "电机（零件库里要有它的安装法兰）"), ("axis_height_mm", "电机轴线高度"), ("loads", "载荷"), ("material", "材料"),
                       ("interface_friction", "接合面摩擦系数"), ("required_safety", "安全系数")):
        if not c.get(need):
            missing.append(f"原话里没有核对得上的{what}")
    for key, side in (("bolts_motor", "电机"), ("bolts_base", "底板")):
        missing += F.bolt_missing(c[key], side)
    if not c["bolts_base"].get("size"):
        missing.append("底板螺钉的规格")
    return c, rd.rejected, missing, rd.quotes


def context(cond: dict, library) -> str:
    m, s = cond["motor"], F.seats()["iso4762"][cond["bolts_base"]["size"]]
    return (f"电机（程序已取）：方形法兰 {m['square_mm']:g} mm，机身长 {m['body_length_mm']:g} mm，质量 {m['mass_kg']:g} kg；立板上攻 {m['count']} 个 {m['size']}，"
            f"分布圆 {m['pcd_mm']:g} mm，止口孔 Ø{m['pilot_mm']:g}。立板顶高 {cond['axis_height_mm'] + m['square_mm'] / 2:g} mm，"
            f"电机底面离支架底面 {cond['axis_height_mm'] - m['square_mm'] / 2:g} mm。\n"
            f"底板螺钉 {cond['bolts_base']['size']}：通孔 Ø{s['dh']:g}，头径 {s['dk']:g} mm，头高 {float(cond['bolts_base']['size'][1:]):g} mm。")


def geometry(p: dict, cond: dict) -> dict:
    keys = ("length_mm", "width_mm", "base_thickness_mm", "plate_thickness_mm", "rib_thickness_mm", "hole_x1_mm", "hole_x2_mm", "hole_pitch_y_mm")
    try:
        g = {k: float(p[k]) for k in keys}
    except (KeyError, TypeError, ValueError) as ex:
        raise Invalid(f"方案缺尺寸或不是数：{ex}") from ex
    if not all(math.isfinite(v) for v in g.values()) or min(v for k, v in g.items() if k != "rib_thickness_mm") <= 0 or g["rib_thickness_mm"] < 0:
        raise Invalid("尺寸要为正")
    m, s = cond["motor"], F.seats()["iso4762"]
    g.update(axis_height_mm=cond["axis_height_mm"], height_mm=cond["axis_height_mm"] + m["square_mm"] / 2, fillet_mm=FILLET_MM, rib_land_mm=RIB_LAND_MM,
             pilot_mm=m["pilot_mm"],
             motor={"size": m["size"], "count": m["count"], "pcd_mm": m["pcd_mm"], "offset_deg": m["offset_deg"], "thread_d_mm": float(m["size"][1:]),
                    "pitch_mm": s[m["size"]]["pitch"]},
             base={"size": cond["bolts_base"]["size"], "hole_d_mm": s[cond["bolts_base"]["size"]]["dh"]})
    if g["length_mm"] < g["plate_thickness_mm"] + 2 * FILLET_MM + RIB_LAND_MM or g["height_mm"] < g["base_thickness_mm"] + 2 * FILLET_MM + RIB_LAND_MM:
        raise Invalid("底板太短或太厚，做不成 L 形")
    if g["rib_thickness_mm"] and g["width_mm"] - 2 * g["rib_thickness_mm"] <= 2 * FILLET_MM:
        raise Invalid("两条筋之间没有空间")
    return g


def motor_holes(g: dict) -> list[tuple[float, float]]:
    """电机安装孔心 (y, z)"""
    return [(y, z + g["axis_height_mm"]) for y, z in F.centers(g["motor"])]


def base_holes(g: dict) -> list[tuple[float, float]]:
    return [(x, sy * g["hole_pitch_y_mm"] / 2) for x in (g["hole_x1_mm"], g["hole_x2_mm"]) for sy in (-1, 1)]


def rib_profile(g: dict) -> list[tuple[float, float]]:
    """筋的轮廓 (x, z)"""
    tv, tb, e = g["plate_thickness_mm"], g["base_thickness_mm"], g["rib_land_mm"]
    return [(tv, tb), (g["length_mm"], tb), (g["length_mm"], tb + e), (tv + e, g["height_mm"]), (tv, g["height_mm"])]


def fillet_gain_mm3(g: dict) -> tuple[float, float]:
    """内角圆角填上的体积：（按内棱全长的上限, 估计值）"""
    k = (1 - math.pi / 4) * g["fillet_mm"] ** 2
    tr, r = g["rib_thickness_mm"], g["fillet_mm"]
    if not tr:
        return k * g["width_mm"], k * g["width_mm"]
    full = g["width_mm"] - 2 * tr + 2 * (g["length_mm"] - g["plate_thickness_mm"]) + 2 * (g["height_mm"] - g["base_thickness_mm"])
    return k * full, k * (full - 4 * r)


def volume_mm3(g: dict) -> float:
    """没倒圆角的体积"""
    L_, W, tb, tv, tr = (g[k] for k in ("length_mm", "width_mm", "base_thickness_mm", "plate_thickness_mm", "rib_thickness_mm"))
    v = L_ * W * tb + tv * W * (g["height_mm"] - tb)
    if tr:
        pr = rib_profile(g)
        area = abs(sum(x0 * z1 - x1 * z0 for (x0, z0), (x1, z1) in zip(pr, [*pr[1:], pr[0]], strict=True))) / 2
        v += 2 * tr * area
    m = g["motor"]
    return v - math.pi / 4 * (tv * g["pilot_mm"] ** 2 + tv * m["count"] * F.tap_drill(m) ** 2 + 4 * tb * g["base"]["hole_d_mm"] ** 2)


def _geometry_items(g: dict, cond: dict) -> list[dict]:
    out = []

    def least(name, value, limit, note=""):
        out.append(L.item(name, "pass" if value >= limit - 1e-6 else "fail", round(value, 3), f"≥ {limit:g} mm", note))
    m, s = cond["motor"], F.seats()["iso4762"][cond["bolts_base"]["size"]]
    L_, W, tb, tv, tr = (g[k] for k in ("length_mm", "width_mm", "base_thickness_mm", "plate_thickness_mm", "rib_thickness_mm"))
    head, dh, inner = s["dk"] / 2, s["dh"] / 2, W / 2 - tr
    if tr:
        least("筋到电机的间隙", inner - m["square_mm"] / 2, g["fillet_mm"])
        least("螺钉头到筋的间隙", inner - g["hole_pitch_y_mm"] / 2 - head, g["fillet_mm"] + HEAD_GAP_MM)
        least("筋厚", tr, 4.0, "再薄铣的时候会颤")
    else:
        least("支架宽比电机法兰宽", W - m["square_mm"], 0.0)
        least("底板孔边到侧边", W / 2 - g["hole_pitch_y_mm"] / 2 - dh, EDGE_MM)
    least("螺钉头到立板的间隙", g["hole_x1_mm"] - tv - head, g["fillet_mm"] + HEAD_GAP_MM)
    least("底板孔边到外端", L_ - g["hole_x2_mm"] - dh, EDGE_MM)
    least("两排底板孔的间距", g["hole_x2_mm"] - g["hole_x1_mm"], 2 * head + HEAD_GAP_MM)
    least("底板孔横向间距", g["hole_pitch_y_mm"], 2 * head + HEAD_GAP_MM)
    k = float(cond["bolts_base"]["size"][1:])               # ISO 4762 头高 = 公称直径
    least("电机下方放得下螺钉头", g["axis_height_mm"] - m["square_mm"] / 2 - tb - k, HEAD_GAP_MM, "先装支架、后装电机")
    least("止口孔到底板的距离", g["axis_height_mm"] - g["pilot_mm"] / 2 - tb, g["fillet_mm"])
    near = m["pcd_mm"] / 2 - g["pilot_mm"] / 2 - g["motor"]["thread_d_mm"] / 2
    least("电机孔到止口孔的净距", near, HOLE_GAP_MM)
    least("电机孔边到立板边", min(min(W / 2 - abs(y), g["height_mm"] - z) for y, z in motor_holes(g)) - g["motor"]["thread_d_mm"] / 2, EDGE_MM)
    for key, k2, name in (("max_width_mm", "width_mm", "支架宽度"), ("max_length_mm", "length_mm", "底板长度")):
        if cond.get(key):
            out.append(L.item(name, "pass" if g[k2] <= cond[key] + 1e-6 else "fail", g[k2], f"≤ {cond[key]:g} mm"))
    return out


def point_forces(ld: dict, g: dict, cond: dict) -> list[tuple[tuple[float, float, float], tuple[float, float, float]]]:
    """一个工况的集中力：[(作用点, 力)]；扭矩另计（绕 x）"""
    dy, dz = DIRECTIONS[ld["direction"]][1]
    tv, h, m = g["plate_thickness_mm"], g["axis_height_mm"], cond["motor"]
    out = [((tv + m["body_length_mm"] / 2, 0.0, h), (0.0, 0.0, -9.81 * m["mass_kg"]))]
    if ld["belt_force_n"]:
        out.append(((tv - ld["offset_mm"], 0.0, h), (0.0, dy * ld["belt_force_n"], dz * ld["belt_force_n"])))
    return out


def resultant(ld: dict, g: dict, cond: dict, at: tuple[float, float, float], sign: int = 1) -> tuple[list[float], list[float]]:
    """对 at 点的合力 N、合力矩 N·m；sign：扭矩的正反"""
    f, mo = [0.0] * 3, [sign * ld["torque_nm"], 0.0, 0.0]
    for p, q in point_forces(ld, g, cond):
        r = [a - b for a, b in zip(p, at, strict=True)]
        f = [a + b for a, b in zip(f, q, strict=True)]
        c = (r[1] * q[2] - r[2] * q[1], r[2] * q[0] - r[0] * q[2], r[0] * q[1] - r[1] * q[0])
        mo = [a + b / 1000 for a, b in zip(mo, c, strict=True)]
    return f, mo


def _bolt_items(g: dict, cond: dict) -> list[dict]:
    from analysis.common import materials

    mat, Sreq, mu = materials.get(cond["material"]), cond["required_safety"], cond["interface_friction"]
    out = []
    xc = (g["hole_x1_mm"] + g["hole_x2_mm"]) / 2
    area, wy, wx = g["length_mm"] * g["width_mm"], g["width_mm"] * g["length_mm"] ** 2 / 6, g["length_mm"] * g["width_mm"] ** 2 / 6
    for key, side in (("bolts_motor", "电机"), ("bolts_base", "底板")):
        spec, motor = cond[key], key == "bolts_motor"
        pre = F.preload(spec)
        f0, fmax = pre["preload_n"], 0.0
        for ld in cond["loads"]:
            worst: dict = {}
            for sign in (1, -1):
                if motor:                                    # 接合面 x = tv，拉开方向 +x：局部 (u, v, n) = (y, z, x)
                    f, m = resultant(ld, g, cond, (g["plate_thickness_mm"], 0.0, g["axis_height_mm"]), sign)
                    r = B.check(motor_holes(g), f0, mu, fx=f[1], fy=f[2], fz=f[0], mx=m[1], my=m[2], mz=m[0])
                else:
                    f, m = resultant(ld, g, cond, (xc, 0.0, 0.0), sign)
                    r = B.check(base_holes(g), f0, mu, fx=f[0], fy=f[1], fz=f[2], mx=m[0], my=m[1], mz=m[2])
                    fc, mc = resultant(ld, g, cond, (g["length_mm"] / 2, 0.0, 0.0), sign)      # 接触面形心
                    clamp = 4 * f0 / area - abs(4 * f0 * (xc - g["length_mm"] / 2)) / wy       # 预紧力偏在一边时，压力小的那条边
                    lost = max(fc[2], 0.0) / area + abs(mc[0]) * 1000 / wx + abs(mc[1]) * 1000 / wy
                    r["lift_safety"] = (clamp / lost if clamp > 0 else 0.0) if lost > 0 else None
                fmax = max(fmax, r["max_bolt_force_n"])
                for k2 in ("slip_safety", "separation_safety", "lift_safety"):
                    if r.get(k2) is not None:
                        worst[k2] = min(worst.get(k2, math.inf), r[k2])
            for k2, what in (("slip_safety", "防滑"), ("separation_safety", "不分开"), ("lift_safety", "不掀起")):
                if k2 in worst:
                    out.append(L.item(f"{side}{what}（{ld['name']}）", "pass" if worst[k2] >= Sreq else "fail", round(worst[k2], 2), Sreq,
                                      f"预紧力 {f0 / 1000:.1f} kN"))
        out.append(F.bolt_strength_item(spec, pre, fmax, side))
        if motor:
            out.append(F.thread_item(spec["size"], g["plate_thickness_mm"], fmax, mat, Sreq, side))
        else:
            out.append(F.seat_item(spec["size"], cond["material"], fmax, side))
    return out


def _section(parts: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    """组合截面：[(宽, 起, 止)]（弯曲方向的起止）→ (面积, 惯性矩, 最远纤维距离)"""
    a = sum(w * (e - s) for w, s, e in parts)
    c = sum(w * (e - s) * (s + e) / 2 for w, s, e in parts) / a
    i = sum(w * (e - s) ** 3 / 12 + w * (e - s) * ((s + e) / 2 - c) ** 2 for w, s, e in parts)
    return a, i, max(max(abs(s - c), abs(e - c)) for _, s, e in parts)


def _plate_items(g: dict, cond: dict) -> list[dict]:
    """立板各高度、底板各长度的名义应力（组合截面）；有位移限值时另算立板弯曲的位移"""
    from analysis.common import materials

    mat, Sreq = materials.get(cond["material"]), cond["required_safety"]
    strength, what = ((mat["yield_strength_mpa"], "屈服强度") if mat.get("yield_strength_mpa") else (mat["ultimate_strength_mpa"], "抗拉强度"))
    L_, W, tb, tv, tr, H = (g[k] for k in ("length_mm", "width_mm", "base_thickness_mm", "plate_thickness_mm", "rib_thickness_mm", "axis_height_mm"))
    (x1, z1), (x2, z2) = rib_profile(g)[2], rib_profile(g)[3]
    n = 24
    worst_v = worst_b = 0.0
    defl = 0.0
    for ld in cond["loads"]:
        slope = w = 0.0
        dz = (H - tb) / n
        for i in range(n + 1):                               # 立板：从根部到轴线
            z = tb + i * dz
            f, m = resultant(ld, g, cond, (tv / 2, 0.0, z))
            hole = 2 * math.sqrt(max((g["pilot_mm"] / 2) ** 2 - (z - H) ** 2, 0.0))
            depth = max(0.0, min(L_, x1 + (x2 - x1) * (z - z1) / (z2 - z1)) - tv) if tr else 0.0
            parts = [(W - hole, 0.0, tv)] + ([(2 * tr, tv, tv + depth)] if depth > 0 else [])
            a, iy, cy = _section(parts)
            iz = tv * (W ** 3 - hole ** 3) / 12 + (2 * depth * (tr ** 3 / 12 + tr * (W / 2 - tr / 2) ** 2) if depth else 0.0)
            j = ((W - hole) * tv ** 3 + 2 * depth * tr ** 3) / 3
            sig = abs(f[2]) / a + abs(m[1]) * 1000 * cy / iy + abs(m[0]) * 1000 * (W / 2) / iz
            tau = 1.5 * math.hypot(f[0], f[1]) / a + abs(m[2]) * 1000 * max(tv, tr) / j
            worst_v = max(worst_v, math.sqrt(sig ** 2 + 3 * tau ** 2))
            if i:
                w += slope * dz + m[1] * 1000 / (mat["elastic_modulus_mpa"] * iy) * dz * dz / 2
                slope += m[1] * 1000 / (mat["elastic_modulus_mpa"] * iy) * dz
        defl = max(defl, abs(w))
        x_far = g["hole_x2_mm"]
        for i in range(n + 1):                               # 底板：从立板根部到远端螺钉，弯矩按直线降到 0（偏保守：近端螺钉不分担）
            x = tv + i * (x_far - tv) / n
            f, m = resultant(ld, g, cond, (tv / 2, 0.0, tb / 2))
            holes = 2 * g["base"]["hole_d_mm"] if min(abs(x - g["hole_x1_mm"]), abs(x - g["hole_x2_mm"])) <= g["base"]["hole_d_mm"] / 2 else 0.0
            top = max(tb, z1 + (z2 - z1) * (x - x1) / (x2 - x1)) if tr else tb
            parts = [(W - holes, 0.0, tb)] + ([(2 * tr, tb, min(top, g["height_mm"]))] if top > tb else [])
            a, iy, cy = _section(parts)
            sig = abs(m[1]) * 1000 * (1 - (x - tv) / (x_far - tv)) * cy / iy
            tau = 1.5 * math.hypot(f[1], f[2]) / a + abs(m[0]) * 1000 * tb / (W * tb ** 3 / 3)
            worst_b = max(worst_b, math.sqrt(sig ** 2 + 3 * tau ** 2))
    out = []
    for name, s in (("立板", worst_v), ("底板", worst_b)):
        if s > 0:
            out.append(L.item(f"{name}的名义强度", "pass" if strength / s >= Sreq else "fail", round(strength / s, 2), Sreq, f"当量应力 {s:.1f} MPa，对{what}"))
    lim = cond.get("max_displacement_mm")
    if lim:
        out.append(L.item("立板弯曲位移（手算）", "pass" if defl <= lim else "fail", round(defl, 4), f"≤ {lim:g} mm", "只计立板弯曲，偏小；最后以有限元为准"))
    return out


def evaluate(p: dict, cond: dict, library=None) -> dict:
    from analysis.common import materials

    if not isinstance(p, dict):
        raise Invalid("方案不是对象")
    g = geometry(p, cond)
    items = _geometry_items(g, cond)
    if not any(i["status"] == "fail" for i in items):
        items += _bolt_items(g, cond) + _plate_items(g, cond)
    mass = (volume_mm3(g) + fillet_gain_mm3(g)[1]) * materials.get(cond["material"])["density_kg_m3"] * 1e-9
    return {"items": items, "overall": L.overall(items), "mass_kg": round(mass, 5), "geometry": g}


def finish(rd: dict, cond: dict, work: Path) -> dict:
    from assist import bracket_model

    return bracket_model.fea(rd["geometry"], cond, work)


def design(statement: str, client, library, **kw) -> dict:
    return L.design(sys.modules[__name__], statement, client, library, **kw)


def main(argv: list[str] | None = None) -> int:
    from assist import bracket_model

    return L.cli(sys.modules[__name__], bracket_model, "AI 设计电机安装支架、代码校核（ADR-0331）", argv)


if __name__ == "__main__":
    raise SystemExit(main())
