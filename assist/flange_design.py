"""AI 设计法兰盘（ADR-0324 第四节）：一面带凸台贴上游零件（减速器输出端），螺钉头沉进另一面；另一面攻螺纹接下游零件。

AI 选外径、盘厚、凸台直径、中心孔、B 面分布圆 / 孔数 / 转角；A 面孔组、通孔、沉孔由程序照零件库和标准取。
坐标：A 面（凸台端面）在 z = 0，z 指向零件里；盘在 z = 凸台高 … 凸台高 + 盘厚。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from functools import cache
from pathlib import Path

import yaml

from assist import part_loop as L
from engine import bolt_group as B
from engine.adapters import EDGE_MM, HOLE_GAP_MM

PART = "flange"
PROMPT_VERSION = "flange/1"
DEFAULT_MODEL = "claude-sonnet-5-5"
ROOT = Path(__file__).resolve().parents[1]
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "flange_design"
EXAMPLE = ROOT / "examples" / "ai-design" / "cobot-j2-flange" / "requirement.txt"
SEATS = ROOT / "analysis" / "common" / "bolt_seats.yaml"
ROOT_FILLET_MM = 1.0               # 凸台根部圆角：直角是应力奇异点，也不该那样加工
MIN_UNDER_HEAD_MM = 3.0            # 沉孔底到 A 面至少留这么厚（与孔边距同一个数）

_V = L.VALUE
_BOLT = {"property_class": {"type": "object", "properties": {"value": {"type": "string"}, "quote": {"type": "string"}}},
         "tightening_torque": _V, "friction": {**_V, "description": "螺纹和螺钉头下的摩擦系数"}, "torque_coefficient": {**_V, "description": "扭矩系数 K"},
         "preload": {**_V, "description": "直接给出的预紧力"}}
CONDITIONS_TOOL = {"name": "list_conditions", "description": "列出法兰盘的设计条件（每个数附原话引用）", "input_schema": {
    "type": "object", "properties": {
        "upstream": {"type": "object", "properties": {"model": {"type": "string"}, "quote": {"type": "string"}}, "description": "A 面接的零件型号（减速器、执行器）"},
        "loads": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "alternating": {"type": "boolean", "description": "长期反复作用的工作载荷为 true，偶尔一次的极限载荷为 false"},
            "nature_quote": {"type": "string", "description": "原话里说明是反复还是偶尔的那一段"},
            "torque": _V, "radial_force": _V, "radial_offset": {**_V, "description": "径向力作用点到 A 面（与上游零件的贴合面）的轴向距离"},
            "axial_force": {**_V, "description": "把法兰拉离上游零件的轴向力"}}, "required": ["name", "alternating", "nature_quote"]}},
        "bolts_a": {"type": "object", "properties": _BOLT, "description": "A 面（接上游零件）的螺钉"},
        "bolts_b": {"type": "object", "properties": {
            "size": {"type": "object", "properties": {"value": {"type": "string", "description": "如 M6"}, "quote": {"type": "string"}}},
            "count": _V, "pcd": _V, **_BOLT}, "description": "B 面（接下游零件）的螺钉；孔数、分布圆原话给定时才填"},
        "interface_friction": {**_V, "description": "接合面摩擦系数"},
        "material": L.MATERIAL, "required_safety": _V, "max_diameter": _V,
        "boss_max_diameter": {**_V, "description": "A 面凸台直径上限"}, "boss_height": {**_V, "description": "A 面凸台高出盘面多少"},
        "center_hole": {"type": "object", "properties": {"needed": {"type": "boolean"}, "quote": {"type": "string"},
                                                          "min_diameter": {**_V, "description": "原话给的最小直径"}}, "description": "原话要求中间开孔（走线、过轴）时填"},
        "questions": {"type": "array", "items": {"type": "string"}}},
    "required": ["upstream", "loads", "bolts_a", "bolts_b"]}}
PROPOSAL_TOOL = {"name": "propose_flange", "description": "提交法兰盘方案", "input_schema": {
    "type": "object", "properties": {
        "diameter_mm": {"type": "number", "description": "盘外径"}, "thickness_mm": {"type": "number", "description": "盘厚（不含凸台）"},
        "boss_diameter_mm": {"type": "number", "description": "A 面凸台直径"},
        "center_bore_mm": {"type": "number", "description": "贯通中心孔直径，0 为不开"},
        "b_count": {"type": "integer"}, "b_pcd_mm": {"type": "number"}, "b_offset_deg": {"type": "number", "description": "B 面第一个孔相对 A 面第一个孔的转角"},
        "reason": {"type": "string", "description": "为什么这样排、改了什么（中文）"}},
    "required": ["diameter_mm", "thickness_mm", "boss_diameter_mm", "center_bore_mm", "b_count", "b_pcd_mm", "b_offset_deg", "reason"]}}

SYSTEM_CONDITIONS = f"""你在帮机械工程师设计一个连接法兰盘。先把工程师原话里的设计条件列出来，程序会逐项核对。
{L.RULES_CONDITIONS}
4. 摩擦系数、拧紧力矩、性能等级尤其不能按常识补。螺钉的摩擦系数（friction）和接合面的摩擦系数（interface_friction）是两回事，分开填。
5. 原话要求中间开孔（走线、过轴）时填 center_hole；没说多大就只填 needed 和 quote。
6. 无量纲的数（安全系数、摩擦系数、孔数）不写 unit。
必须调用一次工具 list_conditions。"""
SYSTEM_PROPOSAL = """你在设计一个连接法兰盘。结构已定：圆盘，A 面有凸台，贴着上游零件；A 面螺钉从 B 面穿下去拧进上游零件，螺钉头沉在盘里；
B 面攻螺纹（通的），下游零件用螺钉拧在上面。A 面的孔组、沉孔由程序取。
1. 你只选：盘外径、盘厚、凸台直径、中心孔、B 面孔数和分布圆、B 面孔的转角。
2. 凸台直径要包住 A 面孔（孔边到凸台边至少 3 mm），不能超过给定的上限；B 面孔不能和 A 面的沉孔碰上，净距至少 2 mm，孔边到外圆至少 3 mm。
3. B 面螺纹孔要整个落在凸台以外或整个落在凸台以内，不要骑在凸台边上：孔边离凸台边至少 2 mm（凸台根部有 R1 圆角）。
4. 条件里有 center_bore_min_mm 就必须开中心孔，直径不小于它；没有就不必开。
5. 防滑、不分开、螺栓强度、头下压强、螺纹咬合、盘的强度都由程序算；没通过的项按给出的数字和要求改，说清改了什么。
6. 尺寸取整到 0.5 mm 或常用尺寸；不要编造条件里没有的东西。
必须调用一次工具 propose_flange。"""
ASSUMPTIONS = ["预紧力按名义值，没有计拧紧的离散和使用中的松弛，由安全系数包住",
               "外力全由夹紧力的减少承担、又全加在螺栓上，两边都取偏安全的，不估刚度比",
               "下游零件的头下压强、上游零件的螺纹没有校核（不是本零件）"]


class Invalid(ValueError):
    pass


@cache
def seats() -> dict:
    return yaml.safe_load(SEATS.read_text(encoding="utf-8"))


def _pv(params, key):
    v = params.get(key)
    return v.get("value") if isinstance(v, dict) else v


def _bolt(rd: L.Reader, v, side: str) -> dict:
    v = v if isinstance(v, dict) else {}
    out = {"property_class": rd.word({"value": (v.get("property_class") or {}).get("value"), "quote": (v.get("property_class") or {}).get("quote")},
                                     "value", f"{side}螺钉性能等级"),
           "tightening_torque_nm": rd.number(v.get("tightening_torque"), "tightening_torque_nm", f"{side}螺钉拧紧力矩", "N·m"),
           "friction": rd.number(v.get("friction"), None, f"{side}螺钉摩擦系数"),
           "torque_coefficient": rd.number(v.get("torque_coefficient"), None, f"{side}螺钉扭矩系数 K"),
           "preload_n": rd.number(v.get("preload"), "preload_n", f"{side}螺钉预紧力", "N")}
    return {k: x for k, x in out.items() if x is not None}


def check_conditions(ti: dict, statement: str, library) -> tuple[dict, list[str], list[str], list[dict]]:
    rd = L.Reader(statement)
    c: dict = {}
    missing: list[str] = []
    model = rd.word(ti.get("upstream"), "model", "上游零件")
    if model:
        hit = [x for x in library.all() if str(x.get("model", "")).upper() == model.upper()]
        port = next((p for x in hit for p in x.get("ports", []) if p["id"] == "output_flange"), None)
        if not hit:
            rd.rejected.append(f"上游零件 {model} 不在零件库")
        elif port is None:
            rd.rejected.append(f"上游零件 {model} 在零件库里没有输出法兰的孔位")
        else:
            s = port["spec"]
            thread, n, pcd = _pv(s, "thread"), _pv(s, "hole_count"), _pv(s, "pcd_mm")
            if not (thread and n and pcd):
                rd.rejected.append(f"上游零件 {model} 的输出法兰缺螺纹、孔数或分布圆（零件库没有收录）")
            else:
                c["upstream"] = hit[0]["id"]
                c["bolts_a"] = {"size": thread.split("x")[0], "count": int(n), "pcd_mm": float(pcd)}
    loads = []
    for i, ld in enumerate(ti.get("loads") or [], 1):
        if not isinstance(ld, dict):
            continue
        name = str(ld.get("name") or f"工况 {i}")[:40]
        x = {"name": name, "alternating": bool(ld.get("alternating")),
             "torque_nm": rd.number(ld.get("torque"), "torque_nm", f"{name} 扭矩", "N·m") or 0.0,
             "radial_force_n": rd.number(ld.get("radial_force"), "force_n", f"{name} 径向力", "N") or 0.0,
             "axial_force_n": rd.number(ld.get("axial_force"), "force_n", f"{name} 轴向力", "N") or 0.0}
        if not L._in_statement(ld.get("nature_quote"), statement):
            rd.rejected.append(f"{name}：没有引用原话说明是反复作用还是偶尔一次")
            x["alternating"] = True                          # 说不清就按反复作用算（偏严）
        off = rd.number(ld.get("radial_offset"), "length_mm", f"{name} 径向力到 A 面的距离", "mm")
        if x["radial_force_n"] and off is None:
            missing.append(f"{name}：径向力作用在离贴合面多远")
        x["radial_offset_mm"] = off or 0.0
        if x["torque_nm"] or x["radial_force_n"] or x["axial_force_n"]:
            loads.append(x)
    c["loads"] = loads
    c["bolts_a"] = {**c.get("bolts_a", {}), **_bolt(rd, ti.get("bolts_a"), "A 面")}
    b = ti.get("bolts_b") if isinstance(ti.get("bolts_b"), dict) else {}
    c["bolts_b"] = _bolt(rd, b, "B 面")
    size = rd.word(b.get("size"), "value", "B 面螺钉规格")
    if size:
        c["bolts_b"]["size"] = size.upper()
    for key, field, k2 in (("count", None, "count"), ("pcd", "length_mm", "pcd_mm")):
        x = rd.number(b.get(key), field, "B 面孔数" if key == "count" else "B 面分布圆", "" if key == "count" else "mm")
        if x is not None:
            c["bolts_b"][k2] = int(x) if key == "count" else x
    mat = rd.material(ti.get("material"))
    if mat:
        c["material"] = mat
    for key, field, what, unit in (("interface_friction", None, "接合面摩擦系数", ""), ("required_safety", None, "安全系数要求", ""),
                                   ("max_diameter", "length_mm", "外径上限", "mm"), ("boss_max_diameter", "length_mm", "凸台直径上限", "mm"),
                                   ("boss_height", "length_mm", "凸台高", "mm")):
        x = rd.number(ti.get(key), field, what, unit)
        if x is not None:
            c[{"max_diameter": "max_diameter_mm", "boss_max_diameter": "boss_max_diameter_mm", "boss_height": "boss_height_mm"}.get(key, key)] = x
    hole = ti.get("center_hole") if isinstance(ti.get("center_hole"), dict) else {}
    if hole.get("needed"):                                   # 原话要开孔却没说多大：问，不许 AI 当成不开
        x = rd.number(hole.get("min_diameter"), "length_mm", "中心孔最小直径", "mm")
        if x is None:
            missing.append("中间的孔要多大")
        else:
            c["center_bore_min_mm"] = x
    for need, what in (("upstream", "A 面接的零件（零件库里要有它的输出法兰）"), ("loads", "载荷"), ("material", "材料"),
                       ("interface_friction", "接合面摩擦系数"), ("required_safety", "安全系数")):
        if not c.get(need):
            missing.append(f"原话里没有核对得上的{what}")
    for key, side in (("bolts_a", "A 面"), ("bolts_b", "B 面")):
        b = c[key]
        if key == "bolts_b" and not b.get("size"):
            missing.append("B 面螺钉的规格")
        if b.get("size") and b["size"] not in seats()["iso4762"]:
            missing.append(f"{side}螺钉 {b['size']}：头下尺寸没有收录（现有 {'、'.join(seats()['iso4762'])}）")
        if not b.get("property_class"):
            missing.append(f"{side}螺钉的性能等级")
        if not b.get("preload_n") and not (b.get("tightening_torque_nm") and (b.get("friction") or b.get("torque_coefficient"))):
            missing.append(f"{side}螺钉的拧紧力矩和摩擦系数（或扭矩系数 K），或者直接给预紧力")
    c.setdefault("boss_height_mm", 0.0)
    return c, rd.rejected, missing, rd.quotes


def context(cond: dict, library) -> str:
    a, s = cond["bolts_a"], seats()["iso4762"][cond["bolts_a"]["size"]]
    return (f"A 面（程序已取）：{a['count']} 个 {a['size']} 螺钉，分布圆 {a['pcd_mm']:g} mm，通孔 Ø{s['dh']:g}，"
            f"从 B 面沉孔 Ø{s['cb_d']:g} 深 {s['cb_t']:g}。盘厚 + 凸台高 {cond['boss_height_mm']:g} 至少比沉孔深多 {MIN_UNDER_HEAD_MM:g} mm。")


def geometry(p: dict, cond: dict) -> dict:
    """方案 → 全部尺寸（造型、校核、出图都用它）。方案做不出来就抛 Invalid"""
    try:
        D, t, db, bore = (float(p[k]) for k in ("diameter_mm", "thickness_mm", "boss_diameter_mm", "center_bore_mm"))
        nb, pb, off = int(p["b_count"]), float(p["b_pcd_mm"]), float(p["b_offset_deg"])
    except (KeyError, TypeError, ValueError) as ex:
        raise Invalid(f"方案缺尺寸或不是数：{ex}") from ex
    if not all(math.isfinite(x) for x in (D, t, db, bore, pb, off)) or min(D, t, db, pb) <= 0 or bore < 0 or not 3 <= nb <= 24:
        raise Invalid("尺寸要为正，B 面孔数在 3 到 24 之间")
    a, b, h = cond["bolts_a"], cond["bolts_b"], cond["boss_height_mm"]
    s = seats()["iso4762"]
    if h <= 0:
        db = D                                               # 没有凸台：整个 A 面贴合
    ga = {"size": a["size"], "count": a["count"], "pcd_mm": a["pcd_mm"], "offset_deg": 0.0, "hole_d_mm": s[a["size"]]["dh"],
          "cb_d_mm": s[a["size"]]["cb_d"], "cb_depth_mm": s[a["size"]]["cb_t"]}
    gb = {"size": b["size"], "count": nb, "pcd_mm": pb, "offset_deg": off, "thread_d_mm": float(b["size"][1:]), "pitch_mm": s[b["size"]]["pitch"]}
    return {"diameter_mm": D, "thickness_mm": t, "boss_diameter_mm": db, "boss_height_mm": h, "root_fillet_mm": min(ROOT_FILLET_MM, h / 2) if 0 < h and D > db + 2 * ROOT_FILLET_MM else 0.0,
            "bore_mm": bore, "a": ga, "b": gb}


def centers(g: dict) -> list[tuple[float, float]]:
    r = g["pcd_mm"] / 2
    return [(r * math.cos(math.radians(g["offset_deg"] + 360 * i / g["count"])), r * math.sin(math.radians(g["offset_deg"] + 360 * i / g["count"])))
            for i in range(g["count"])]


def volume_mm3(g: dict) -> float:
    a, b, t, h = g["a"], g["b"], g["thickness_mm"], g["boss_height_mm"]
    circle = lambda d: math.pi * d * d / 4
    total = t + h
    v = circle(g["diameter_mm"]) * t + circle(g["boss_diameter_mm"]) * h - circle(g["bore_mm"]) * total
    v -= a["count"] * (circle(a["hole_d_mm"]) * (total - a["cb_depth_mm"]) + circle(a["cb_d_mm"]) * a["cb_depth_mm"])
    r = g["root_fillet_mm"]
    v += 2 * math.pi * (g["boss_diameter_mm"] / 2 + 0.22340 * r) * (1 - math.pi / 4) * r * r      # 圆角填上的那圈（形心离角 0.2234 r）
    inside = b["pcd_mm"] / 2 < g["boss_diameter_mm"] / 2
    return v - b["count"] * circle(tap_drill(b)) * (total if inside else t)


def tap_drill(b: dict) -> float:
    """粗牙螺纹底孔 = 公称直径 − 螺距"""
    return b["thread_d_mm"] - b["pitch_mm"]


def _geometry_items(g: dict, cond: dict) -> list[dict]:
    a, b, D, db = g["a"], g["b"], g["diameter_mm"], g["boss_diameter_mm"]
    out = []

    def least(name, value, limit, note=""):
        out.append(L.item(name, "pass" if value >= limit - 1e-6 else "fail", round(value, 3), f"≥ {limit:g} mm", note))
    least("A 面孔边到凸台边", (db - a["pcd_mm"] - a["hole_d_mm"]) / 2, EDGE_MM)
    least("B 面孔边到外圆", (D - b["pcd_mm"] - b["thread_d_mm"]) / 2, EDGE_MM)
    least("沉孔底到 A 面的厚度", g["thickness_mm"] + g["boss_height_mm"] - a["cb_depth_mm"], MIN_UNDER_HEAD_MM)
    gap = min(math.dist(p, q) for p in centers(a) for q in centers(b)) - (a["cb_d_mm"] + b["thread_d_mm"]) / 2
    least("沉孔与 B 面孔的净距", gap, HOLE_GAP_MM)
    least("相邻 B 面孔的净距", b["pcd_mm"] * math.sin(math.pi / b["count"]) - b["thread_d_mm"], HOLE_GAP_MM)
    least("相邻沉孔的净距", a["pcd_mm"] * math.sin(math.pi / a["count"]) - a["cb_d_mm"], 0.5, "照零件库的孔位，只查沉孔不相碰")
    if cond.get("center_bore_min_mm"):
        least("中心孔直径", g["bore_mm"], cond["center_bore_min_mm"], "原话要求")
    if g["bore_mm"]:
        least("中心孔到沉孔的净距", (a["pcd_mm"] - a["cb_d_mm"] - g["bore_mm"]) / 2, HOLE_GAP_MM)
    if g["boss_height_mm"] > 0:
        least("外圆比凸台大", (D - db) / 2, 0.0)
        ride = abs(b["pcd_mm"] - db) / 2 - b["thread_d_mm"] / 2
        least("B 面孔到凸台边（不骑边）", ride, 1.0 + ROOT_FILLET_MM)
    for value, lim, name in ((D, cond.get("max_diameter_mm"), "外径"), (db if g["boss_height_mm"] > 0 else None, cond.get("boss_max_diameter_mm"), "凸台直径")):
        if value is not None and lim is not None:
            out.append(L.item(name, "pass" if value <= lim + 1e-6 else "fail", value, f"≤ {lim:g} mm"))
    for key, k2, name in (("count", "count", "B 面孔数"), ("pcd_mm", "pcd_mm", "B 面分布圆")):
        want = cond["bolts_b"].get(key)
        if want is not None and abs(want - b[k2]) > 1e-6:
            out.append(L.item(f"{name}照原话", "fail", b[k2], f"= {want:g}"))
    return out


def preload(b: dict) -> dict:
    """一颗螺钉的预紧力与进螺纹的扭矩（ADR-0324 第二节第 4 条）"""
    s = seats()["iso4762"][b["size"]]
    d = float(b["size"][1:])
    if b.get("preload_n"):
        return {"preload_n": b["preload_n"], "thread_torque_nm": None}
    T = b["tightening_torque_nm"]
    if b.get("friction"):
        return B.preload_from_friction(T, d, s["pitch"], b["friction"], s["dw"], s["dh"])
    return {"preload_n": T * 1000 / (b["torque_coefficient"] * d), "thread_torque_nm": T}


def at_plane(ld: dict, z: float) -> dict:
    """工况 → 接合面 z 处的力（径向力沿 +x，弯矩是绝对值，方向另外转着取最不利）"""
    return {"mz": ld["torque_nm"], "shear": ld["radial_force_n"], "moment": abs(ld["radial_force_n"] * (ld["radial_offset_mm"] - z)) / 1000,
            "fz": ld["axial_force_n"]}


def group(g: dict, p: dict, f0: float, mu: float) -> dict:
    """径向力方向随姿态变：转一圈（每 5°）取最不利"""
    worst: dict = {"slip_safety": None, "separation_safety": None, "max_bolt_force_n": 0.0}
    for k in range(72):
        th = math.radians(5 * k)
        r = B.check(centers(g), f0, mu, fx=p["shear"] * math.cos(th), fy=p["shear"] * math.sin(th), fz=p["fz"],
                    mx=-p["moment"] * math.sin(th), my=p["moment"] * math.cos(th), mz=p["mz"])
        for key in ("slip_safety", "separation_safety"):
            if r[key] is not None and (worst[key] is None or r[key] < worst[key]):
                worst[key] = r[key]
        worst["max_bolt_force_n"] = max(worst["max_bolt_force_n"], r["max_bolt_force_n"])
    return worst


def _bolt_items(g: dict, cond: dict) -> list[dict]:
    from analysis.common import materials
    from analysis.fea import bolts

    out = []
    S, mu, mat = cond["required_safety"], cond["interface_friction"], materials.get(cond["material"])
    total = g["thickness_mm"] + g["boss_height_mm"]
    for key, side, z in (("a", "A 面", 0.0), ("b", "B 面", total)):
        spec = cond["bolts_a" if key == "a" else "bolts_b"]
        size, s = spec["size"], seats()["iso4762"][spec["size"]]
        pre = preload(spec)
        f0, fmax = pre["preload_n"], 0.0
        for ld in cond["loads"]:
            r = group(g[key], at_plane(ld, z), f0, mu)
            fmax = max(fmax, r["max_bolt_force_n"])
            for k2, what in (("slip_safety", "防滑"), ("separation_safety", "不分开")):
                if r[k2] is not None:
                    out.append(L.item(f"{side}{what}（{ld['name']}）", "pass" if r[k2] >= S else "fail", round(r[k2], 2), S,
                                      f"预紧力 {f0 / 1000:.1f} kN"))
        area = bolts.coarse_stress_area(size)
        d = float(size[1:])
        st = bolts.strength({"id": f"{side} {size}", "stress_area_mm2": area, "force_n": fmax, "preload_n": f0, "nominal_diameter_mm": d,
                             "property_class": spec["property_class"], "tightening_torque_nm": pre["thread_torque_nm"]})
        out.append(L.item(f"{side}螺钉强度（占保证应力）", st["verdict"], st.get("utilization", st.get("utilization_axial")), "≤ 1", _bolt_note(st, spec)))
        if key == "a":
            row = seats()["surface_pressure"].get(cond["material"])
            p = fmax / s["ap"]
            if row is None:
                out.append(L.item("A 面螺钉头下压强", "unknown", round(p, 1), None, f"材料 {cond['material']} 的许用压强没有收录"))
            else:
                out.append(L.item("A 面螺钉头下压强 MPa", "pass" if p <= row["p_mpa"] else "fail", round(p, 1), f"≤ {row['p_mpa']}",
                                  f"许用压强按 {row['row']}，{row['edition']}"))
        else:
            deep = g["thickness_mm"] if g["b"]["pcd_mm"] > g["boss_diameter_mm"] else total
            strip = 0.875 * math.pi * d * deep * mat["ultimate_strength_mpa"] / math.sqrt(3) / fmax
            out.append(L.item("B 面螺纹咬合强度", "pass" if strip >= S else "fail", round(strip, 2), S, f"螺纹长 {deep:g} mm，按螺钉拧满全长"))
    return out


def _bolt_note(st: dict, spec: dict) -> str:
    if spec.get("preload_n") or "utilization" not in st:
        return st["text"]
    how = "螺纹里的扭矩由摩擦系数算出" if spec.get("friction") else "拧紧力矩全部按螺纹扭转算，偏保守"
    return f"等效应力 {st['equivalent_stress_mpa']:.0f} MPa（拉 {st['axial_stress_mpa']:.0f}、扭 {st['torsion_stress_mpa']:.0f}），保证应力 {st['proof_stress_mpa']:g} MPa；{how}"


def _plate_items(g: dict, cond: dict) -> list[dict]:
    """两个圆柱截面的名义应力：沉孔下（A 面分布圆处）、凸台边缘处。弯曲按悬臂条，应力集中不计（留给有限元）"""
    from analysis.common import materials

    mat, S = materials.get(cond["material"]), cond["required_safety"]
    strength = mat.get("yield_strength_mpa") or mat["ultimate_strength_mpa"]
    what = "屈服强度" if mat.get("yield_strength_mpa") else "抗拉强度"
    a, rb = g["a"], g["b"]["pcd_mm"] / 2
    total = g["thickness_mm"] + g["boss_height_mm"]
    cuts = [("沉孔下剩余厚度处", a["pcd_mm"] / 2, total - a["cb_depth_mm"], 1 - a["count"] * a["hole_d_mm"] / (math.pi * a["pcd_mm"]))]
    if g["boss_height_mm"] > 0 and rb > g["boss_diameter_mm"] / 2:
        cuts.append(("凸台边缘处", g["boss_diameter_mm"] / 2, g["thickness_mm"], 1.0))
    out = []
    for name, r, th, net in cuts:
        if th <= 0 or net <= 0:
            continue                                         # 几何项已经判了不通过
        worst = 0.0
        for ld in cond["loads"]:
            p = at_plane(ld, 0.0)
            q = p["moment"] * 1000 / (math.pi * r * r) + abs(p["fz"]) / (2 * math.pi * r)
            sig = 6 * q * abs(rb - r) / th ** 2 / net
            tau = (p["mz"] * 1000 / (2 * math.pi * r * r) + p["shear"] / (math.pi * r) + 1.5 * q) / th / net
            worst = max(worst, math.sqrt(sig ** 2 + 3 * tau ** 2))
        sf = strength / worst if worst else None
        if sf is not None:
            out.append(L.item(f"盘的名义强度：{name}", "pass" if sf >= S else "fail", round(sf, 2), S, f"当量应力 {worst:.1f} MPa，对{what}"))
    return out


def evaluate(p: dict, cond: dict, library=None) -> dict:
    from analysis.common import materials

    if not isinstance(p, dict):
        raise Invalid("方案不是对象")
    g = geometry(p, cond)
    items = _geometry_items(g, cond)
    if not any(i["status"] == "fail" for i in items):        # 几何做不出来时，强度没有意义
        items += _bolt_items(g, cond) + _plate_items(g, cond)
    mass = volume_mm3(g) * materials.get(cond["material"])["density_kg_m3"] * 1e-9
    return {"items": items, "overall": L.overall(items), "mass_kg": round(mass, 5), "geometry": g}


def finish(rd: dict, cond: dict, work: Path) -> dict:
    from assist import flange_model

    return flange_model.fea(rd["geometry"], cond, work)


def design(statement: str, client, library, **kw) -> dict:
    return L.design(sys.modules[__name__], statement, client, library, **kw)


def main(argv: list[str] | None = None, mod=None) -> int:
    M = mod or sys.modules[__name__]
    ap = argparse.ArgumentParser(description="AI 设计法兰盘、代码校核（ADR-0324）")
    ap.add_argument("statement", type=Path, nargs="?", default=M.EXAMPLE)
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--provider", choices=("claude", "deepseek"))
    ap.add_argument("--model-dir", type=Path)
    a = ap.parse_args(argv)
    from kb.library import JsonLibrary

    lib = JsonLibrary(ROOT / "data" / "library")
    rec = M.RECORDINGS_DIR
    if a.record:
        from assist.llm import GatewayClient

        client = GatewayClient(a.provider, record_dir=rec)
        model, fin = client.model, L.fea_recording(rec / "fea.json", M.finish)
    else:
        from ingest.llm_extract import RecordedClient

        client, model, fin = RecordedClient(rec), M.DEFAULT_MODEL, L.fea_replaying(rec / "fea.json", M.finish)
    res = design(a.statement.read_text(encoding="utf-8"), client, lib, model=model, finish=fin,
                 progress=lambda t, *_: print(t, file=sys.stderr, flush=True))
    if a.out:
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"结论：{res['status']}；{len(res['rounds'])} 轮；采用第 {res.get('chosen_round')} 轮", file=sys.stderr)
    for q in res["missing"] + res["rejected"]:
        print(f"  缺 / 退回：{q}", file=sys.stderr)
    for k, rd in enumerate(res["rounds"], 1):
        print(f"第 {k} 轮：{rd['overall']}，{rd.get('mass_kg')} kg  {json.dumps(rd['proposal'], ensure_ascii=False)}\n{rd['feedback']}", file=sys.stderr)
    if a.model_dir and res["status"] in ("pass", "unconfirmed"):
        from assist import flange_model

        print(flange_model.generate(res, a.model_dir, lib.get), file=sys.stderr)
    return 0 if res["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
