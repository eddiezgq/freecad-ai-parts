"""AI 起草有限元算例（ADR-0093 补充十一第 4 步）：AI 只提议，代码逐项核对，人确认。

流程：
1. 程序识别各零件的特征（`assist.features`，确定性），编号 F1、F2……给 AI 看；
2. AI 用一次工具调用提议：实体与材料、支承、载荷、连接、分析步、工况与组合，每项写明用哪几个特征、数值和单位、原话里的引用；
3. 代码核对（本模块，纯函数，不联网）——不过的不采用，列进“未采用及原因”，缺的改成追问：
   - 引用必须是原话里的一段；数值以完整数字紧跟单位出现在引用里，单位经 `ingest.units` 换算；
   - 特征存在、属于该实体，类型合乎这项（轴承载荷、圆柱支承、扭矩要轴段或孔，对称要平面；圆角、倒角不加载）；轴线取特征的轴线；
   - 方向必须在原话里按零件坐标写明（“-z”“y 轴负向”等），与 AI 写的一致；只说“向下”不算（零件文件看不出哪边朝上），改成追问；轴承载荷要垂直于轴线；
   - 材料在材料库里，且原话里有它的牌号；
   - 原话没给的大小、方向、材料、工况系数一律不猜，改成追问；网格、核查用缺省并注明“缺省”；
4. 输出算例草稿（provenance.drafted_by = "ai"、confirmed_by_human = false，带每项依据与追问）；人改完、清掉追问、确认后才能算。

LLM 客户端沿用 `ingest.llm_extract`（真实调用、录制、回放）；测试只用假客户端与录制回放。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sys
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from assist import fea_draft_checks as checks
from assist import fea_draft_f11 as F11
from ingest.units import UnitError, to_standard

PROMPT_VERSION = "fea-draft/6"                  # F11：螺栓、按面温度、疲劳（细则-F11 决定 7）；fea-draft/5 起写错的项带理由改一次、静力步由程序定
DEFAULT_MODEL = "claude-sonnet-5-5"
TOOL_NAME = "propose_fea_study"
ROOT = Path(__file__).resolve().parent.parent
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fea_draft"
SAMPLES = ROOT / "tests" / "fixtures" / "fea-draft" / "samples.json"
STANDARD_GRAVITY = 9.80665           # 标准重力加速度（定义值，CGPM 1901）

SUPPORTS = ("fixed", "cyl_support", "symmetry", "pinned")
LOADS = ("force", "pressure", "torque", "moment", "bearing_load", "gravity", "remote_load", "face_temperature")
CONNECTIONS = ("bonded", "bolt_preload", "bolt")
STEPS = ("static", "modal")
TYPES = SUPPORTS + LOADS + CONNECTIONS + STEPS
AXIAL = ("shaft_segment", "bore")                    # 有轴线的特征
PLANAR = ("end_face", "shoulder", "keyway_or_flat")
NO_LOAD = ("fillet", "chamfer")                      # 圆角、倒角不当支承、不加载
ALLOWED = {"cyl_support": AXIAL, "bearing_load": AXIAL, "torque": AXIAL, "symmetry": PLANAR}
# 数值字段 → 换算用的字段名（后缀决定标准单位）
FIELD = {"force": "force_n", "bearing_load": "force_n", "remote_load": "force_n", "torque": "torque_nm",
         "moment": "moment_nm", "pressure": "pressure_mpa", "gravity": "acceleration_m_s2"}
CASE_WORDS = {"dead": ("自重", "重力", "self-weight", "self weight", "dead"),
              "operating": ("工作", "运行", "operating", "working", "service"),
              "accidental": ("急停", "冲击", "碰撞", "事故", "emergency", "impact", "crash", "accidental"),
              "test": ("试验", "测试", "test", "proof")}
MODAL_WORDS = ("模态", "固有频率", "振型", "共振", "modal", "natural frequenc", "mode shape", "eigen")
GRAVITY_WORDS = ("自重", "重力", "self-weight", "self weight", "gravity", "own weight")
DOF_WORDS = {"radial": ("径向", "radial"), "axial": ("轴向", "axial"),
             "tangential": ("切向", "周向", "转动", "tangential", "rotation", "circumferential")}
# 壳、梁（ADR-0095；起草见 ADR-0096 第 1 步）：能用的类型、各类特征作用在哪（面、边、顶点）
THIN_TYPES = {"shell": ("fixed", "pinned", "force", "pressure", "gravity", "static", "modal"),
              "beam": ("fixed", "pinned", "force", "gravity", "static", "modal")}
THIN_WHERE = {"shell_face": "faces", "shell_edge": "edges", "beam_member": "edges", "beam_end": "vertices",
              "beam_joint": "vertices"}
PINNED_WORDS = ("简支", "铰支", "铰接", "铰链", "pinned", "simply supported", "simple support", "hinged")
SECTION_WORDS = {"rect": ("矩形", "方钢", "扁钢", "rectangular", "rectangle", "square bar", "flat bar"),
                 "circle": ("圆钢", "实心圆", "圆截面", "圆棒", "solid round", "round bar", "solid circular"),
                 "pipe": ("圆管", "钢管", "管", "pipe", "tube")}
SECTION_DIMS = {"rect": ("width", "height"), "circle": ("diameter",), "pipe": ("outer_diameter", "wall")}
HEAT = {"QT": ("调质", "quenched and tempered", "q&t", "qt"), "CQ": ("渗碳", "carburiz", "case harden"),
        "T6": ("t6",)}

SYSTEM_PROMPT = """你是机械工程师的助手，把工程师的一句话起草成有限元算例。你只提议，程序会逐项核对，工程师确认后才计算。

规则：
1. 零件的面只能用下面清单里的特征编号（F1、F2……）引用，不要写面号；清单里找不到合适的特征，就写进 questions。
2. 每一项都要有 quote：从工程师原话里逐字摘一段（不改字、不翻译、不补字），作为这一项的依据。
   这一项的数值、方向、阶数的引用（magnitude.quote、direction_quote、n_modes.quote）都应是它自己 quote 里的一段：
   原话把方向写在后一个分句里的，quote 摘到那里为止。
3. 数值（力、扭矩、压力、加速度、阶数、组合系数）只能用原话里出现的数，单位照原话写；原话没给的数一律不填（null），并在 questions 里问。
   不要用常识或经验补数，不要换算。
4. 方向（力、轴承载荷、重力、力矩）写成 +x、-x、+y、-y、+z、-z 之一，并给出原话里说方向的那段 direction_quote；原话没说方向就不填，并提问。
5. 材料用材料库的 id；原话没说材料就不填，并提问。
6. 扭矩、圆柱支承、轴承载荷的轴线由程序按所选特征的轴线定，你只选特征。圆柱支承的约束方向（radial、tangential、axial）按原话写。
   原话说径向力（经轴承、销、齿轮等配合件传来）作用在轴段或孔（圆柱面）上的，用 bearing_load（只压一侧），不用 force。
7. 原话分了工况、给了组合系数才写 load_cases 和 combinations；系数只用原话里的数。
8. 原话要求模态 / 固有频率才写 modal 分析步。
9. 原话里有而你拿不准的（哪个面、哪个方向、载荷属于哪个工况），宁可提问，不要猜。
10. 清单里标“壳（STEP 是中面）”的零件：bodies 里写 thickness（厚度，原话里的数和单位）；支承、载荷选壳面或边的特征
    （边界边上的固定、简支、力用边）。只能用 fixed、pinned、force、pressure、gravity。
11. 清单里标“梁（STEP 是轴线）”的零件：bodies 里写 section（截面）：shape 为 rect（矩形实心）、circle（实心圆）、pipe（圆管）之一，
    尺寸只用原话里的数（rect 写 width、height 和 orientation——宽度方向，按零件坐标 ±x/±y/±z，附 orientation_quote；
    circle 写 diameter；pipe 写 outer_diameter、wall），并附 section_quote（原话里说截面的那段，
    要包含说形状的词，如“矩形”“实心圆”“圆钢”“钢管”“圆管”）。
    支承、载荷选杆件（边）或端点、节点（顶点）。只能用 fixed、pinned、force、gravity。
12. 原话说“简支 / 铰支 / pinned”的用 pinned（只限平动、不限转动）；说“固定 / 固支 / 夹紧”的用 fixed。
13. 静力分析步（static）只在至少有一项载荷给全了（大小、方向都在原话里，方向能落到 ±x、±y、±z 之一）时写；
    载荷都还缺数或方向说不清时不写，只提问，等工程师补上。原话没说做哪种分析时也照这条办。
    反例：原话“受 600 N 的力，方向向下”，而零件坐标看不出“向下”是哪个轴——这项载荷没给全，方向要提问；
    没有别的给全的载荷，就不写 static。
14. 螺栓连接用 bolt：part、features 是螺栓头压着的零件和面（如盖板端面），part_b、features_b 是拧进去的零件和螺纹孔（每个孔一颗螺栓，
    选几个孔就是几颗）；size 写规格（value 为直径数字，quote 摘到“M8”这样的字），count 写原话的颗数；property_class 写性能等级
    （如 "10.9"）并附 property_class_quote；预紧力写 magnitude（N），或拧紧力矩写 torque（N·m）并配 torque_coefficient（扭矩系数 K）。
    原话给了拧紧力矩却没给 K，不要用常识补 K（K 随润滑、表面处理变化很大），写进 questions 问。螺栓实体不用建，也不用 bolt_preload。
15. 某个面保持某个温度（如“电机端面 90 ℃”）用 face_temperature：选那个面，temperature 写原话的温度（单位 ℃）。
16. 原话要求疲劳寿命时写 fatigue：loading 为 fully_reversed（正反转、往复、正负交替）或 pulsating（启停、从零到最大），
    附 loading_quote；循环次数写 cycles（原话直接给的次数，“100 万次”写 value 100、quote 含“100 万”），
    或 per_day（每天几次）与 years（几年）；surface_factor、size_factor 只用原话里的数，原话没给就不填并提问。
"""
TOOL_INSTRUCTION = "\n必须调用一次工具 {name} 提交起草结果。"

_VAL = {"type": ["object", "null"], "properties": {"value": {"type": "number"}, "unit": {"type": "string"},
                                                   "quote": {"type": "string"}}, "required": ["value", "quote"]}
TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "算例名（简短，英文或拼音）"},
        "bodies": {"type": "array", "items": {"type": "object", "properties": {
            "part": {"type": "integer", "description": "零件序号（清单里的“零件 k”）"},
            "material": {"type": ["string", "null"], "description": "材料库 id"},
            "material_quote": {"type": ["string", "null"]},
            "thickness": {**_VAL, "description": "壳：厚度"},
            "section": {"type": ["object", "null"], "description": "梁：截面", "properties": {
                "shape": {"enum": ["rect", "circle", "pipe"]},
                "width": _VAL, "height": _VAL, "diameter": _VAL, "outer_diameter": _VAL, "wall": _VAL,
                "orientation": {"type": ["string", "null"], "enum": ["+x", "-x", "+y", "-y", "+z", "-z", None]},
                "orientation_quote": {"type": ["string", "null"]},
                "section_quote": {"type": "string"}}, "required": ["shape", "section_quote"]}}, "required": ["part"]}},
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "type": {"enum": list(TYPES)},
            "part": {"type": "integer"},
            "features": {"type": "array", "items": {"type": "string"}},
            "part_b": {"type": "integer", "description": "bonded：另一侧的零件"},
            "features_b": {"type": "array", "items": {"type": "string"}},
            "magnitude": _VAL,
            "direction": {"type": ["string", "null"], "enum": ["+x", "-x", "+y", "-y", "+z", "-z", None]},
            "direction_quote": {"type": ["string", "null"]},
            "dofs": {"type": "array", "items": {"enum": ["radial", "tangential", "axial"]}},
            "n_modes": _VAL,
            "case": {"type": ["string", "null"]},
            "size": {**_VAL, "description": "bolt：螺纹规格（M8 的 8）"},
            "count": {**_VAL, "description": "bolt：原话说的颗数"},
            "property_class": {"type": ["string", "null"], "description": "bolt：性能等级，如 10.9"},
            "property_class_quote": {"type": ["string", "null"]},
            "torque": {**_VAL, "description": "bolt：拧紧力矩"},
            "torque_coefficient": {**_VAL, "description": "bolt：扭矩系数 K"},
            "temperature": {**_VAL, "description": "face_temperature：温度（℃）"},
            "quote": {"type": "string"}}, "required": ["type", "quote"]}},
        "fatigue": {"type": ["object", "null"], "properties": {
            "loading": {"enum": ["fully_reversed", "pulsating"]}, "loading_quote": {"type": "string"},
            "cycles": _VAL, "per_day": _VAL, "years": _VAL, "surface_factor": _VAL, "size_factor": _VAL}},
        "load_cases": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "name": {"type": "string"},
            "kind": {"enum": ["dead", "operating", "accidental", "test", "other"]}, "quote": {"type": "string"}},
            "required": ["id", "kind", "quote"]}},
        "combinations": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "name": {"type": "string"}, "quote": {"type": "string"},
            "factors": {"type": "array", "items": {"type": "object", "properties": {
                "case": {"type": "string"}, "value": {"type": "number"}}, "required": ["case", "value"]}}},
            "required": ["id", "factors", "quote"]}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["bodies", "items", "questions"],
}


# ---------------------------------------------------------------- 零件特征清单


def part_features(step_paths: list[str], library=None) -> list[dict]:
    """每个零件：{"part": k, "path", "recog", "ids": {"F3": 特征}}；特征编号全局连续，给 AI 看的清单在 "text" 里"""
    from assist.features import geometry_kind, recognize, recognize_thin

    if library is None:
        from kb.library import JsonLibrary

        library = list(JsonLibrary(ROOT / "data" / "library").all())
    out, n = [], 0
    for k, p in enumerate(step_paths, 1):
        kind = geometry_kind(str(p))
        r = recognize(str(p), library) if kind == "solid" else recognize_thin(str(p))
        faces = {f["id"]: f for f in r["faces"]}
        ids, lines = {}, [f"零件 {k}：{Path(p).name}；{r['text'].splitlines()[0]}"]
        for x in r["features"]:
            n += 1
            fid = f"F{n}"
            ids[fid] = x
            bb = [faces[i]["bbox"] for i in x.get("faces") or [] if i in faces] or [x["bbox"]]
            lo = np.min([b[:3] for b in bb], axis=0)
            hi = np.max([b[3:] for b in bb], axis=0)
            span = "，".join(f"{a} {lo[j]:.1f}…{hi[j]:.1f}" if hi[j] - lo[j] > 0.05 else f"{a} = {lo[j]:.1f}"
                            for j, a in enumerate("xyz"))
            extra = f"；轴线方向 {[round(v, 3) for v in x['axis']]}" if isinstance(x.get("axis"), list) else ""
            lines.append(f"- {fid}（零件 {k}）{x['text']}；范围 {span}{extra}")
        out.append({"part": k, "path": str(p), "kind": kind, "recog": r, "ids": ids, "text": "\n".join(lines)})
    return out


def materials_catalog() -> list[dict]:
    from analysis.common import materials

    return [{"id": m["id"], "name": m["name"]} for m in materials.draft_materials()]


def build_request(statement: str, parts: list[dict], *, model: str = DEFAULT_MODEL) -> dict:
    mats = "\n".join(f"- {m['id']}：{m['name']}" for m in materials_catalog())
    user = (f"工程师原话：\n{statement.strip()}\n\n零件特征清单（程序识别，面编号对应 STEP）：\n"
            + "\n\n".join(p["text"] for p in parts) + f"\n\n材料库：\n{mats}")
    return {"model": model, "prompt_version": PROMPT_VERSION,
            "system": SYSTEM_PROMPT + TOOL_INSTRUCTION.format(name=TOOL_NAME), "user": user,
            "tool": {"name": TOOL_NAME, "description": "提交起草的有限元算例", "input_schema": TOOL_SCHEMA}}


class FakeClient:
    """测试用：返回给定的工具输入（模拟 LLM，不是录制）"""

    def __init__(self, tool_input: dict):
        self.tool_input = tool_input

    def complete(self, request: dict) -> dict:
        return {"id": "fake", "tool_input": copy.deepcopy(self.tool_input), "simulated": True}


# ---------------------------------------------------------------- 核对（纯函数）

_NUM = re.compile(r"(?<![\d.])[+\-]?\d+(?:\.\d+)?(?![\d.])")


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").replace("−", "-").replace("–", "-")
    return re.sub(r"\s+", "", t).casefold()


def _in_statement(quote: Any, statement: str) -> bool:
    return isinstance(quote, str) and bool(quote.strip()) and _norm(quote) in _norm(statement)


def _value_with_unit(v: dict, statement: str, field: str | None) -> tuple[float | None, str | None]:
    """核对一个数值：引用在原话里、数值是引用里一个完整的数且紧跟单位；返回 (标准单位的值, 不通过的原因)"""
    if not isinstance(v, dict) or not isinstance(v.get("value"), (int, float)) or isinstance(v.get("value"), bool):
        return None, "没有数值"
    if not _in_statement(v.get("quote"), statement):
        return None, f"数值的引用“{v.get('quote')}”不在原话里"
    q = _norm(v["quote"])
    unit = _norm(v.get("unit") or "")
    hits = [m for m in _NUM.finditer(q) if math.isclose(float(m.group()), float(v["value"]), rel_tol=1e-9, abs_tol=1e-12)]
    if not hits:
        return None, f"数值 {v['value']} 不在引用“{v['quote']}”里（不采用编造或换算过的数）"
    if field is None:                                  # 无量纲（阶数、组合系数）
        return float(v["value"]), None
    if not unit or not any(q[m.end():].startswith(unit) for m in hits):
        return None, f"单位“{v.get('unit')}”没有紧跟数值出现在引用里"
    try:
        return to_standard(float(v["value"]), v["unit"], field), None
    except UnitError as e:
        return None, f"单位不对：{e}"


_AXIS = {"x": 0, "y": 1, "z": 2}


def parse_direction(quote: str) -> tuple[str | None, str]:
    """从原话的一段里读方向：只认按零件坐标写明的 ±x/y/z（含“z 轴负向”“negative z”）。
    “向下 / 向上”不认：零件文件看不出哪边朝上，按某个轴猜就是编造（真实 LLM 验收时 AI 自己也是这样问的）"""
    t = unicodedata.normalize("NFKC", quote or "").replace("−", "-").casefold()
    m = re.search(r"(?<![a-z0-9])([+\-])\s*([xyz])(?![a-z])", t)
    if m:
        return m.group(1) + m.group(2), ""
    m = re.search(r"(?<![a-z])([xyz])\s*轴?\s*(正|负)\s*(?:向|方向)", t)
    if m:
        return ("+" if m.group(2) == "正" else "-") + m.group(1), ""
    m = re.search(r"\b(positive|negative)\s+([xyz])\b", t)
    if m:
        return ("+" if m.group(1) == "positive" else "-") + m.group(2), ""
    return None, ""


def _vec(d: str, mag: float) -> list[float]:
    v = [0.0, 0.0, 0.0]
    v[_AXIS[d[1]]] = mag if d[0] == "+" else -mag
    return v


def _has(word: str, q: str) -> bool:
    """原话的一段 q 里有 word，且前后不紧挨字母数字（“45”不能匹配到“Q345”里）。保留空格比，
    否则“40Cr quenched”去掉空格成了“40crquenched”，牌号后面紧挨字母就认不出来"""
    t = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", q or "")).casefold()
    w = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", word)).casefold().strip()
    return re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", t) is not None


def _material_ok(mid: str, name: str, quote: str) -> bool:
    """原话里要有这个材料：id 或名称，或牌号 + 对应的热处理词（“45 钢调质”“40Cr quenched and tempered”）"""
    q = _norm(quote)
    raw = quote or ""
    grade, _, heat = mid.partition("-")
    plain = re.sub(r"[（(].*?[）)]", "", name)
    if _has(mid, raw) or _norm(name) in q:
        return True
    if heat:
        return _has(grade, raw) and (any(_norm(w) in q for w in HEAT.get(heat, ())) or _has(heat, raw))
    return _has(plain, raw)


def _feat_line(fid: str, x: dict) -> str:
    return f"{fid}：{x['text']}"[:120]


def _section_shape(quote: str) -> str | None:
    """原话里说的截面形状：矩形管（方管）本版不支持，返回 "box"；认不出返回 None"""
    q = _norm(quote)
    if any(_norm(w) in q for w in ("方管", "矩形管", "rectangular tube", "square tube", "box section", "hollow section")):
        return "box"
    for shape in ("pipe", "rect", "circle"):            # 先认管（“圆钢管”里有“圆钢”）
        if any(_norm(w) in q for w in SECTION_WORDS[shape]):
            return shape
    return None


def _thin_body(b: dict, part: dict, statement: str, members: list[dict]) -> tuple[dict, list[dict], str | None]:
    """壳的厚度、梁的截面：只用原话里的数。返回（要并进实体的字段, 依据, 不通过的原因）"""
    if part["kind"] == "shell":
        val, why = _value_with_unit(b.get("thickness"), statement, "thickness_mm")
        if why:
            return {}, [], f"厚度：{why}"
        return {"thickness_mm": val}, [{"target": "thickness_mm", "quote": b["thickness"]["quote"]}], None
    sec = b.get("section")
    if not isinstance(sec, dict) or not _in_statement(sec.get("section_quote"), statement):
        return {}, [], "截面：原话里找不到说截面的那段"
    said = _section_shape(sec["section_quote"])
    if said == "box":
        return {}, [], "截面：矩形管（方管）本版不支持（只有矩形实心、实心圆、圆管）"
    if said is None or said != sec.get("shape"):
        return {}, [], f"截面：AI 写的形状 {sec.get('shape')} 与原话“{sec['section_quote']}”不符"
    out, basis = {"shape": said}, []
    for d in SECTION_DIMS[said]:
        val, why = _value_with_unit(sec.get(d), statement, f"{d}_mm")
        if why:
            return {}, [], f"截面的 {d}：{why}"
        out[f"{d}_mm"] = val
        basis.append({"target": f"section/{d}_mm", "quote": sec[d]["quote"]})
    if said == "rect":
        oq = sec.get("orientation_quote")
        d, _ = parse_direction(oq) if _in_statement(oq, statement) else (None, "")
        if d is None or d != sec.get("orientation"):
            return {}, [], "截面：矩形截面的宽度方向原话没按零件坐标写明（±x / ±y / ±z）"
        vec = _vec(d, 1.0)
        if any(abs(float(np.dot(vec, m["direction"]))) > 1e-6 for m in members if "direction" in m):
            return {}, [], f"截面：宽度方向 {d} 不垂直于杆件轴线"
        out["orientation"] = vec
        basis.append({"target": "section/orientation", "quote": oq})
    if said == "pipe" and out["wall_mm"] * 2 > out["outer_diameter_mm"]:
        return {}, [], "截面：壁厚超过外半径"
    return {"section": out}, basis, None


THIN_ASK = {"shell": "零件 {k}（{name}）是壳（中面）：板厚是多少（mm）？",
            "beam": "零件 {k}（{name}）是梁（轴线）：截面是什么（矩形宽 × 高与宽度方向、实心圆直径、圆管外径 × 壁厚，mm）？"}


def verify(tool_input: Any, statement: str, parts: list[dict], *, response_id: str = "", model: str = "") -> dict:
    """核对 AI 的提议，拼成算例草稿。返回 {"study", "questions", "rejected", "errors"}"""
    if not isinstance(tool_input, dict):
        raise TypeError("AI 的提议不是一个对象")
    lifted = [x for x in tool_input.get("items") or [] if isinstance(x, dict) and x.get("type") == "fatigue"]
    if lifted and not tool_input.get("fatigue"):          # 疲劳设置写成了一项（DeepSeek 12-20 录制）：挪到顶层再核对，内容照原样
        tool_input = {**tool_input, "fatigue": {k: v for k, v in lifted[0].items() if k not in ("type", "quote")},
                      "items": [x for x in tool_input["items"] if x not in lifted]}
    by_part = {p["part"]: p for p in parts}
    basis: list[dict] = []
    questions = [str(q)[:300] for q in tool_input.get("questions") or [] if str(q).strip()]
    rejected: list[dict] = []
    n_ai = len(questions)
    asked: dict[str, str] = {}                       # 程序补问 → 它问的是哪一类（归并用，F9-3）

    def ask_(typ, text):
        questions.append(text[:300])
        asked.setdefault(text[:300], typ)

    def reject(i, typ, why, ask=None, fix=False):
        """fix = 这一项写错了而不是原话缺东西（引用不在原话、数与引用对不上、方向与原话相反、选的特征不对），
        可以带着理由让模型改一次（F9b 第九节）；原话缺的（没说大小、方向）不让改，只追问"""
        rejected.append({"item": i, "type": typ, "reason": why, "fixable": fix})
        if ask:
            ask_(typ, ask)

    # 实体与材料
    mats = {m["id"]: m for m in materials_catalog()}
    bodies, bid = [], {}
    for b in tool_input.get("bodies") or []:
        k = b.get("part")
        if k not in by_part or k in bid:
            reject(None, "body", f"零件序号 {k} 不存在或重复")
            continue
        bid[k] = f"b{k}"
        body = {"id": bid[k], "step_path": by_part[k]["path"]}
        m, mq = b.get("material"), b.get("material_quote")
        if m in mats and _in_statement(mq, statement) and _material_ok(m, mats[m]["name"], mq):
            body["material"] = m
            basis.append({"target": f"/bodies/{len(bodies)}/material", "source": "statement", "quote": mq[:200],
                          "note": f"{m}：{mats[m]['name']}"})
        else:
            why = "原话没说材料" if not m else f"材料 {m} 不在材料库或原话里没有这个牌号"
            reject(None, "material", f"零件 {k}：{why}", f"零件 {k}（{Path(by_part[k]['path']).name}）用什么材料（材料库里的牌号）？",
                   fix=bool(m and mq))
        kind = by_part[k].get("kind", "solid")
        if kind != "solid":
            body["kind"] = kind
            members = [x for x in by_part[k]["ids"].values() if x["type"] == "beam_member"]
            extra, bs, why = _thin_body(b, by_part[k], statement, members)
            if why:
                reject(None, kind, f"零件 {k}：{why}", THIN_ASK[kind].format(k=k, name=Path(by_part[k]["path"]).name))
            body.update(extra)
            for x in bs:
                basis.append({"target": f"/bodies/{len(bodies)}/{x['target']}", "source": "statement", "quote": x["quote"][:200]})
        bodies.append(body)
    for k, p in by_part.items():
        if k not in bid:
            bid[k] = f"b{k}"
            body = {"id": bid[k], "step_path": p["path"]}
            if p.get("kind", "solid") != "solid":
                body["kind"] = p["kind"]
                ask_(p["kind"], THIN_ASK[p["kind"]].format(k=k, name=Path(p["path"]).name))
            bodies.append(body)
            ask_("material", f"零件 {k}（{Path(p['path']).name}）用什么材料（材料库里的牌号）？")

    # 工况与组合
    cases, combos = [], []
    for c in tool_input.get("load_cases") or []:
        if not _in_statement(c.get("quote"), statement) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", str(c.get("id", ""))):
            reject(None, "load_case", f"工况 {c.get('id')} 的引用不在原话里或 id 不合格")
            continue
        q = _norm(c["quote"])
        hit = [k for k, ws in CASE_WORDS.items() if any(_norm(w) in q for w in ws)]
        if hit and c["kind"] not in hit:
            reject(None, "load_case", f"工况 {c['id']} 的类别 {c['kind']} 与原话“{c['quote']}”不符（应为 {hit[0]}）")
            continue
        cases.append({"id": c["id"], "name": str(c.get("name") or c["id"])[:80], "kind": c["kind"]})
        basis.append({"target": f"/load_cases/{len(cases) - 1}", "source": "statement", "quote": c["quote"][:200]})
    case_ids = {c["id"] for c in cases}
    for c in tool_input.get("combinations") or []:
        if not _in_statement(c.get("quote"), statement):
            reject(None, "combination", f"组合 {c.get('id')} 的引用不在原话里")
            continue
        fac, bad = {}, None
        for f in c.get("factors") or []:
            v, why = _value_with_unit({"value": f.get("value"), "quote": c["quote"]}, statement, None)
            if f.get("case") not in case_ids or why:
                bad = why or f"组合引用了不存在的工况 {f.get('case')}"
                break
            fac[f["case"]] = v
        if bad or not fac:
            reject(None, "combination", f"组合 {c.get('id')}：{bad or '没有系数'}",
                   f"组合 {c.get('id')} 的各工况系数是多少（按哪本标准）？")
            continue
        combos.append({"id": c["id"], "name": str(c.get("name") or c["id"])[:80], "factors": fac,
                       "basis": c["quote"][:200]})
        basis.append({"target": f"/combinations/{len(combos) - 1}", "source": "statement", "quote": c["quote"][:200]})

    supports, loads, conns, steps = [], [], [], []
    ftab, c5_out = checks.feature_table(parts), set()
    for i, it in enumerate(tool_input.get("items") or []):
        typ = it.get("type")
        if typ not in TYPES:
            reject(i, typ, "不认识的类型")
            continue
        if not _in_statement(it.get("quote"), statement):
            reject(i, typ, f"引用“{it.get('quote')}”不在原话里",
                   f"AI 提议了一项 {typ}，但在原话里找不到依据（没采用）；需要的话请写明作用在哪、多大", fix=True)
            continue
        if typ == "force" and checks.c5_radial(it, ftab):  # 规则 6：径向力压在圆柱面上用 bearing_load；写成均布力的带理由让模型改一次
            c5_out.add(i)
            reject(i, typ, "原话说径向力、选的是圆柱面：要用 bearing_load（只压一侧），不用 force（提示词规则 6）",
                   f"“{it['quote']}”的径向力按轴承载荷（只压一侧）加吗？", fix=True)
            continue
        if typ in STEPS:
            if typ == "static":
                steps.append(({"id": "s1", "type": "static"}, {"source": "statement", "quote": it["quote"][:200]}))
                continue
            if not any(_norm(w) in _norm(it["quote"]) for w in MODAL_WORDS):
                reject(i, typ, "原话没要求模态 / 固有频率")
                continue
            st, b = {"id": "m1", "type": "modal"}, {"source": "statement", "quote": it["quote"][:200]}
            if it.get("n_modes"):
                n, why = _value_with_unit(it["n_modes"], statement, None)
                if why or n is None or n != int(n) or not 1 <= n <= 50:
                    reject(i, typ, f"阶数：{why or '不是 1–50 的整数'}")
                    continue
                st["n_modes"] = int(n)
                b["note"] = f"阶数按原话“{it['n_modes']['quote']}”"
            else:
                b["note"] = "阶数原话没给，用缺省 6 阶"
            steps.append((st, b))
            continue
        if typ == "bolt":                                # 细则-F11 决定 7：螺栓连接（不建螺栓实体）
            kk = it.get("part")
            if kk not in by_part:
                reject(i, typ, f"零件序号 {kk} 不存在", f"“{it['quote']}”：螺栓头压在哪个零件的哪个面上？", fix=True)
                continue
            got, bb, asks = F11.bolt(it, kk, by_part, bid, statement, _in_statement, _value_with_unit, _feat_line)
            if not got:
                reject(i, typ, asks[0] if asks else "螺栓不全", asks[0] if asks else None)
                continue
            for c in got:
                conns.append((c, bb))
            continue
        if typ == "bolt_preload":
            reject(i, typ, "算例里没有螺栓实体，不能加螺栓预紧",
                   "螺栓预紧怎么处理：把螺栓作为实体加进来，还是简化（例如螺栓孔处固定、或按等效压力加在螺栓头支承面）？")
            continue
        k = it.get("part")
        owners = {q for q, x in by_part.items() for f in it.get("features") or [] if f in x["ids"]}
        if k is None and typ != "gravity" and len(owners) == 1:
            k = owners.pop()                      # 特征编号全局唯一：AI 漏写零件序号时，由所选特征定（不是猜）
        if (typ != "gravity" or k is not None) and k not in by_part:
            reject(i, typ, f"零件序号 {k} 不存在", f"“{it['quote']}”作用在哪个零件的哪个面上？", fix=True)
            continue
        fids = it.get("features") or []
        feats = []
        thin = by_part[k].get("kind", "solid") if k is not None else "solid"
        if thin != "solid" and typ not in THIN_TYPES[thin]:
            reject(i, typ, f"{'壳' if thin == 'shell' else '梁'}本版只能用 {'、'.join(THIN_TYPES[thin])}",
                   f"“{it['quote']}”在{'壳' if thin == 'shell' else '梁'}上怎么处理（固定、简支、力"
                   + ("、压力" if thin == "shell" else "") + "）？")
            continue
        if typ == "pinned":
            if thin == "solid":
                reject(i, typ, "实体零件不用简支：用固定或圆柱支承", f"“{it['quote']}”的支承限制哪些方向？")
                continue
            if not any(_norm(w) in _norm(it["quote"]) for w in PINNED_WORDS):
                reject(i, typ, "原话没说简支 / 铰支", f"“{it['quote']}”是固定（夹紧）还是简支（只限平动）？")
                continue
        where = "faces"
        if typ != "gravity":
            if not fids:
                reject(i, typ, "没有选特征", f"“{it['quote']}”作用在哪个面上？")
                continue
            missing = [f for f in fids if f not in by_part[k]["ids"]]
            if missing:
                reject(i, typ, f"特征 {missing} 不在零件 {k} 上", f"“{it['quote']}”作用在零件 {k} 的哪个面上？", fix=True)
                continue
            feats = [by_part[k]["ids"][f] for f in fids]
            if thin != "solid":
                kinds = {THIN_WHERE.get(x["type"]) for x in feats}
                if None in kinds or len(kinds) != 1 or (typ == "pressure" and kinds != {"faces"}):
                    need = "壳面" if typ == "pressure" else "同一类特征（都是面、都是边或都是顶点）"
                    reject(i, typ, f"特征 {fids} 不合乎 {typ}（要{need}）", f"“{it['quote']}”作用在哪里？", fix=True)
                    continue
                where = kinds.pop()
            wrong = [f for f, x in zip(fids, feats, strict=True)
                     if x["type"] in NO_LOAD or (typ in ALLOWED and x["type"] not in ALLOWED[typ])]
            if wrong:
                need = {"cyl_support": "轴段或孔（圆柱面）", "bearing_load": "轴段或孔（圆柱面）", "torque": "轴段或孔",
                        "symmetry": "平面"}.get(typ, "不是圆角、倒角的面")
                reject(i, typ, f"特征 {wrong} 的类型不合乎 {typ}（要{need}）", f"“{it['quote']}”作用在哪个面上？", fix=True)
                continue
        faces = sorted({f for x in feats for f in x.get(where) or []})
        b = {"source": "statement", "quote": it["quote"][:200], "features": [_feat_line(f, x) for f, x in zip(fids, feats, strict=True)]}
        notes = []
        axis = None
        if typ in ("cyl_support", "bearing_load", "torque"):
            a0 = feats[0]
            if any(not _same_axis(a0, x) for x in feats[1:]):
                reject(i, typ, "所选特征不同轴", f"“{it['quote']}”用哪一段轴 / 孔？")
                continue
            axis = {"origin_mm": [float(v) for v in a0["axis_origin"]], "dir": [float(v) for v in a0["axis"]]}
            notes.append("轴线取特征的轴线")
        rec: dict[str, Any] = {"type": typ, "body": bid[k] if k is not None else None}
        if typ != "gravity":
            rec[where] = faces
        if typ == "pinned":                              # 简支 = 三个平动为零、转动自由（ADR-0095）
            rec = {"type": "displacement", "body": rec["body"], where: faces, "ux_mm": 0.0, "uy_mm": 0.0, "uz_mm": 0.0}
            notes.append("简支：三个平动为零、转动不限")
        if typ == "cyl_support":
            dofs = [d for d in it.get("dofs") or [] if any(_norm(w) in _norm(it["quote"]) for w in DOF_WORDS.get(d, ()))]
            if not dofs or len(dofs) != len(it.get("dofs") or []):
                reject(i, typ, "约束方向在原话里找不到", f"“{it['quote']}”的支承限制哪些方向（径向 / 切向 / 轴向）？")
                continue
            rec.update(axis=axis, dofs=dofs)
        if typ in FIELD:
            mag = it.get("magnitude")
            if typ == "gravity" and not mag:
                if not any(_norm(w) in _norm(it["quote"]) for w in GRAVITY_WORDS):
                    reject(i, typ, "原话没说自重 / 重力")
                    continue
                val = STANDARD_GRAVITY
                notes.append("大小取标准重力加速度 9.80665 m/s²（定义值）")
                b["source"] = "statement"
            else:
                val, why = _value_with_unit(mag, statement, FIELD[typ])
                if why:
                    ask = f"“{it['quote']}”的大小是多少（带单位）？"
                    reject(i, typ, f"大小：{why}", ask, fix=why != "没有数值")
                    continue
            if typ in ("force", "bearing_load", "remote_load", "gravity", "moment"):
                d, dnote = parse_direction(it.get("direction_quote") or "") if _in_statement(it.get("direction_quote"), statement) else (None, "")
                if d is None or d != it.get("direction"):
                    why = "原话没说方向" if d is None else f"AI 写的方向 {it.get('direction')} 与原话（{d}）不符"
                    reject(i, typ, why, f"“{it['quote']}”朝哪个方向（零件坐标的 ±x / ±y / ±z）？",
                           fix=d is not None or (bool(it.get("direction_quote")) and not _in_statement(it.get("direction_quote"), statement)))
                    continue
                if dnote:
                    notes.append(dnote)
                v = _vec(d, val)
                if typ == "bearing_load" and abs(np.dot(v, axis["dir"])) > 1e-6 * val:
                    reject(i, typ, f"轴承载荷的方向 {d} 不垂直于轴线", f"“{it['quote']}”的径向力朝哪个方向（要垂直于轴线）？")
                    continue
                key = {"force": "vector_n", "bearing_load": "force_n", "remote_load": "force_n", "gravity": "acceleration_m_s2",
                       "moment": "vector_nm"}[typ]
                rec[key] = v
                if typ == "bearing_load":
                    rec["axis"] = axis
                if typ == "remote_load":
                    reject(i, typ, "远端载荷要给作用点坐标，本版起草不处理", f"“{it['quote']}”的作用点在哪（坐标 mm）？")
                    continue
            elif typ == "torque":
                rec.update(value_nm=val, axis=axis)
                notes.append("扭矩方向按特征轴线的正向（线弹性下正负不影响应力大小）")
            elif typ == "pressure":
                rec["value_mpa"] = val
        if typ == "face_temperature":                    # 细则-F11 决定 7：按面温度
            tv, why = F11.face_temperature(it, statement, _in_statement)
            if why:
                reject(i, typ, f"温度：{why}", f"“{it['quote']}”的温度是多少（℃）？", fix=why != "没有数值")
                continue
            rec["temperature_c"] = tv
        if typ == "gravity":
            if k is None:
                targets = list(by_part)
            else:
                targets = [k]
        if cases and typ in LOADS:
            if it.get("case") not in case_ids:
                reject(i, typ, "有工况时每个载荷都要归到一个工况", f"“{it['quote']}”属于哪个工况？")
                continue
            rec["case"] = it["case"]
        if typ == "bonded":
            kb = it.get("part_b")
            fb = it.get("features_b") or []
            if kb not in by_part or kb == k or not fb or any(f not in by_part[kb]["ids"] for f in fb):
                reject(i, typ, "绑定的另一侧零件或特征不对", f"“{it['quote']}”连接的是哪两个面？")
                continue
            xb = [by_part[kb]["ids"][f] for f in fb]
            conns.append(({"type": "bonded", "a": {"body": bid[k], "faces": faces},
                           "b": {"body": bid[kb], "faces": sorted({f for x in xb for f in x["faces"]})}},
                          {**b, "features": b["features"] + [_feat_line(f, x) for f, x in zip(fb, xb, strict=True)]}))
            continue
        if notes:
            b["note"] = "；".join(notes)
        if typ == "gravity":
            for t in targets:
                r = {**rec, "body": bid[t]}
                loads.append((r, b))
        elif typ in SUPPORTS:
            supports.append((rec, b))
        else:
            loads.append((rec, b))

    # 疲劳（细则-F11 决定 7）：必要数都在原话里才写；缺的追问
    fat, fasks, fnote = F11.fatigue(tool_input.get("fatigue"), statement, _in_statement)
    for q_ in fasks:
        ask_("fatigue", q_)
    # 螺栓的两个被连件之间要有接合面（绑定或接触），否则只靠螺栓连着
    for c, _b in conns:
        if c["type"] == "bolt":
            pair = {c["head"]["body"], c["thread"]["body"]}
            if not any(x["type"] in ("bonded", "contact") and {x["a"]["body"], x["b"]["body"]} == pair for x, _ in conns):
                ask_("bolt", "螺栓连着的两个零件之间的接合面怎么处理：绑定（不分开），还是接触（能判松脱）？")
                break
    # 分析步：静力步只在至少有一项载荷给全了（核对通过）时才有——载荷都缺数、方向说不清时 AI 写了也去掉，等补全（F9b 第九节 1，
    # 由程序定，不靠模型自觉）；有载荷而 AI 没提静力的，缺省加一个静力步；有组合时每个组合一个静力步
    adjusted = []
    if not loads and not combos and any(s["type"] == "static" for s, _ in steps):
        steps = [x for x in steps if x[0]["type"] != "static"]
        adjusted.append({"type": "static", "reason": "没有一项给全的载荷，先不做静力分析；载荷补全后再加"})
    if loads and not any(s["type"] == "static" for s, _ in steps):
        steps.insert(0, ({"id": "s1", "type": "static"}, {"source": "default", "note": "有载荷，缺省做静力分析"}))
    if combos:
        rest = [x for x in steps if x[0]["type"] != "static"]
        steps = [({"id": f"s_{c['id']}", "type": "static", "combination": c["id"]},
                  {"source": "statement", "quote": c["basis"], "note": f"按组合 {c['id']} 算"}) for c in combos] + rest
    if not supports:
        ask_("support", "零件怎么支承（哪个面固定或限制哪些方向）？")

    # 补充核对（F9-2）：合规但可能选错的，只追问
    flags = [f for f in checks.check(tool_input, statement, ftab) if not (f["check"] == "C5" and f["item"] in c5_out)]
    for f in flags:
        ask_("check", f["question"])
    questions, merged = _merge_questions(questions, n_ai, asked)

    study: dict[str, Any] = {"format": "fea-study/1", "name": _name(tool_input.get("name")), "bodies": bodies,
                             "supports": [s for s, _ in supports], "loads": [x for x, _ in loads],
                             "steps": [s for s, _ in steps]}
    if conns:
        study["connections"] = [c for c, _ in conns]
    if fat and any(s["type"] == "static" for s in study["steps"]):
        study["fatigue"] = fat
        basis.append({"target": "/fatigue", "source": "statement", "quote": str(tool_input["fatigue"].get("loading_quote"))[:200],
                      "note": fnote})
    elif fat:
        ask_("fatigue", "疲劳要用静力结果：载荷补全后再算疲劳")
    if cases:
        study["load_cases"] = cases
        study["combinations"] = combos
    for key, rows in (("supports", supports), ("loads", loads), ("connections", conns), ("steps", steps)):
        for j, (_x, b) in enumerate(rows):
            basis.append({"target": f"/{key}/{j}", **b})
    basis.append({"target": "/mesh", "source": "default", "note": "网格尺寸缺省（包围盒对角线 / 30，载荷面加密）"})
    basis.append({"target": "/checks", "source": "default", "note": "可信度核查缺省：反力平衡、网格质量、三层网格收敛"})
    study["provenance"] = {"drafted_by": "ai", "confirmed_by_human": False, "basis": basis,
                           "questions": questions,
                           "note": f"AI 起草（提示词 {PROMPT_VERSION}，模型 {model or '未记录'}，响应 {response_id or '未记录'}）；"
                                   "未采用的提议见起草记录。须工程师逐项核对、清掉追问后确认"}
    return {"study": study, "questions": study["provenance"]["questions"], "rejected": rejected,
            "flags": flags, "merged_questions": merged, "adjusted": adjusted, "errors": check_study(study)}


def _same_axis(a: dict, b: dict) -> bool:
    d1, d2 = np.array(a["axis"]), np.array(b["axis"])
    if abs(abs(np.dot(d1, d2)) - 1) > 1e-3:
        return False
    v = np.array(b["axis_origin"]) - np.array(a["axis_origin"])
    return float(np.linalg.norm(v - d1 * np.dot(v, d1))) < max(0.05, 0.002 * a["diameter_mm"] / 2)


def _name(x: Any) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(x or "ai-draft")).strip("-")
    return (s or "ai-draft")[:60]


def _dedupe(xs: list[str]) -> list[str]:
    seen, out = set(), []
    for x in xs:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


ASPECTS = {"magnitude": ("大小", "多少", "多大", "数值", "magnitude", "how large", "how much"),
           "direction": ("方向", "朝哪", "direction"),
           "thickness": ("板厚", "厚度", "thickness"),
           "section": ("截面", "section"),
           "material": ("材料", "牌号", "material")}
SUBJECT = {"bearing_load": ("轴承载荷", "径向力", "径向载荷", "bearing"), "force": ("力", "force", "load"),
           "torque": ("扭矩", "转矩", "torque"), "pressure": ("压力", "pressure"), "gravity": ("重力", "自重", "gravity"),
           "moment": ("力矩", "弯矩", "moment"), "shell": ("壳", "板", "shell", "plate"), "beam": ("梁", "截面", "beam"),
           "material": ("材料", "material")}


def _aspects(q: str) -> set[str]:
    t = _norm(q)
    return {a for a, ws in ASPECTS.items() if any(_norm(w) in t for w in ws)}


def _merge_questions(questions: list[str], n_ai: int, asked: dict[str, str]) -> tuple[list[str], list[dict]]:
    """追问按项归并（F9-3）：程序补问的事，AI 自己已经问过（问的是同一类事——大小、方向、板厚、截面、材料——
    又说到同一样东西）就不再另起一条。一条 AI 的追问对上程序的几条时都保留，免得一句笼统的话盖掉几项"""
    ai = questions[:n_ai]
    prog = _dedupe([q for q in questions[n_ai:] if q not in ai])
    hits: dict[str, list[int]] = {}
    for q in prog:
        typ = asked.get(q)
        asp = _aspects(q)
        quote = (re.search(r"“([^”]+)”", q) or [None, ""])[1]
        if typ not in SUBJECT or not asp:
            continue
        for j, a in enumerate(ai):
            if asp & _aspects(a) and (any(_norm(w) in _norm(a) for w in SUBJECT[typ])
                                      or (quote and checks._common(_norm(quote), _norm(a)) >= 4)):
                hits[q] = hits.get(q, []) + [j]
                break
    used: dict[int, int] = {}
    for js in hits.values():
        used[js[0]] = used.get(js[0], 0) + 1
    drop = {q for q, js in hits.items() if used[js[0]] == 1}
    merged = [{"dropped": q, "kept": ai[hits[q][0]]} for q in prog if q in drop]
    return _dedupe(ai) + [q for q in prog if q not in drop], merged


def check_study(study: dict) -> list[str]:
    """按算例的全部规则核对（假定已确认），返回不通过的原因；草稿缺东西时这里会列出来"""
    from analysis.fea.study import StudyInvalid, validate

    s = copy.deepcopy(study)
    s["provenance"] = {**s.get("provenance", {}), "confirmed_by_human": True}
    try:
        validate(s)
    except StudyInvalid as e:
        return [str(e)]
    return []


# ---------------------------------------------------------------- 起草、确认


REPAIR_NOTE = ("\n\n——\n你上一次提交的提议（JSON）：\n{prev}\n\n程序核对时退回了下面几项（理由附后）：\n{why}\n\n"
               "请对照原话和零件特征清单改正这几项：引用必须是原话里逐字出现的一段，数值必须是引用里的数、单位紧跟其后，"
               "方向按原话，特征要选对类型。没被退回的项照旧保留。改不了的（原话确实没给）就不写这一项，改成提问。"
               "重新提交完整的提议。")


def repair_request(request: dict, prev: Any, rejected: list[dict]) -> dict:
    """第二次请求：原样的系统提示与原话，后面附上一次的提议和退回理由（F9b 第九节 2）"""
    why = "\n".join(f"- {'第 ' + str(r['item'] + 1) + ' 项' if r.get('item') is not None else '实体'}（{r.get('type')}）：{r['reason']}"
                    for r in rejected)
    return {**request, "user": request["user"] + REPAIR_NOTE.format(prev=json.dumps(prev, ensure_ascii=False, sort_keys=True), why=why)}


def draft(statement: str, step_paths: list[str], client, *, model: str = DEFAULT_MODEL, library=None) -> dict:
    t0 = time.perf_counter()
    parts = part_features(step_paths, library)
    request = build_request(statement, parts, model=model)
    t1 = time.perf_counter()
    resp = client.complete(request)
    model = resp.get("model") or model                   # 网关换了另一家时，记实际回答的模型（ADR-0096 第 2 步）
    out = verify(resp["tool_input"], statement, parts, response_id=resp.get("id", ""), model=model)
    bad_json = [{"item": None, "type": "output", "reason": f"输出不是合法的 JSON（{resp['invalid_json'][:200]}）", "fixable": True}] \
        if resp.get("invalid_json") else []
    out["rejected"] = bad_json + out["rejected"]
    first = {"study": out["study"], "questions": out["questions"], "rejected": out["rejected"]}
    fixable = [r for r in out["rejected"] if r.get("fixable")]
    repair = None
    if fixable:                                          # 写错的项带着理由让模型改一次（F9b 第九节 2）；第二次还不过照旧退回
        resp2 = client.complete(repair_request(request, resp.get("invalid_json") or resp["tool_input"], fixable))
        model = resp2.get("model") or model
        out = verify(resp2["tool_input"], statement, parts, response_id=resp2.get("id", ""), model=model)
        if resp2.get("invalid_json"):
            out["rejected"].insert(0, {"item": None, "type": "output", "reason": "改过一次的输出仍不是合法的 JSON", "fixable": True})
        repair = {"first_rejected": fixable, "first_response_id": resp.get("id", ""), "response_id": resp2.get("id", ""),
                  "still_rejected": [r for r in out["rejected"] if r.get("fixable")]}
        out["study"]["provenance"]["note"] += f"；第一次提议有 {len(fixable)} 项写错，带理由让 AI 改过一次（第一次的响应 {resp.get('id', '') or '未记录'}）"
        resp = {**resp2, "simulated": resp.get("simulated") or resp2.get("simulated")}
    t2 = time.perf_counter()
    out["first"] = first
    out["repair"] = repair
    out["features"] = [p["text"] for p in parts]
    out["simulated"] = bool(resp.get("simulated"))
    out["provider"] = resp.get("provider") or ("claude" if model.startswith("claude") else None)
    out["elapsed_s"] = {"features": round(t1 - t0, 2), "llm": round(t2 - t1, 2), "check": round(time.perf_counter() - t2, 2)}
    return out


class ConfirmRefused(ValueError):
    pass


def confirm(study: dict, by: str, at: datetime | None = None) -> dict:
    """工程师确认：追问清掉、算例全部规则通过才记确认人与时间；不代签"""
    if not str(by or "").strip():
        raise ConfirmRefused("要写确认人")
    pv = study.get("provenance") or {}
    if pv.get("questions"):
        raise ConfirmRefused("还有追问没答：" + "；".join(pv["questions"][:5]) + "（答完把它们从 provenance.questions 里删掉）")
    errs = check_study(study)
    if errs:
        raise ConfirmRefused("算例不能算：" + "；".join(errs))
    from analysis.fea import facesig

    s = facesig.sign(study)                       # ADR-0125：确认时记下 STEP 散列和被引用面的签名，几何改过能认出来
    s["provenance"] = {**pv, "drafted_by": pv.get("drafted_by", "human"), "confirmed_by_human": True,
                       "confirmed_by": by.strip()[:80],
                       "confirmed_at": (at or datetime.now(UTC)).isoformat(timespec="seconds")}
    return s


# ---------------------------------------------------------------- 验收打分（与人工标注答案比）


def _where(x: dict) -> set:
    """作用位置：面号照旧用整数；边、顶点（壳、梁）加前缀，免得与面号相混"""
    return (set(x.get("faces", ())) | {f"e{i}" for i in x.get("edges", ())} | {f"v{i}" for i in x.get("vertices", ())}
            | {f"t{i}" for i in x.get("thread_faces", ())})          # 螺栓标注：螺纹一侧的面（细则-F11）


DIR_TOL = 1e-6


def _unit(v) -> list[float] | None:
    n = float(np.linalg.norm(v)) if v is not None else 0.0
    return [float(x) / n for x in v] if n > 0 else None


def _direction(d: Any) -> list[float] | None:
    """标注答案里的方向：“-z”或向量"""
    if isinstance(d, str):
        m = re.fullmatch(r"\s*([+\-]?)\s*([xyz])\s*", d.casefold())
        return _vec(("-" if m.group(1) == "-" else "+") + m.group(2), 1.0) if m else None
    return _unit(d) if d is not None else None


def _items(study: dict) -> list[dict]:
    """逐项打分用的清单：载荷逐项（大小、方向各自比）；支承按（类型，实体）合并——
    同一类支承分成几项写、或合成一项写，物理上一样（F9-1：只有支承这样合，载荷不合）"""
    out, sup = [], {}
    for x in study["supports"]:
        g = sup.setdefault((x["type"], x["body"]), {"type": x["type"], "body": x["body"], "where": set(),
                                                   "value": None, "dir": None})
        g["where"] |= _where(x)
    out += list(sup.values())
    for x in study["loads"]:
        v = x.get("value_nm", x.get("value_mpa", x.get("temperature_c")))
        vec = x.get("vector_n") or x.get("force_n") or x.get("acceleration_m_s2") or x.get("vector_nm")
        if v is None and vec:
            v = float(np.linalg.norm(vec))
        out.append({"type": x["type"], "body": x["body"], "where": _where(x), "value": None if v is None else float(v),
                    "dir": _unit(vec) if vec else None})
    for c in study.get("connections") or []:
        sd = c.get("a") or c.get("head") or {"body": c.get("body"), "faces": []}     # 螺栓连接是 head / thread（细则-F11）
        where = set(sd["faces"]) | ({f"t{f}" for f in c["thread"]["faces"]} if c.get("thread") else set())
        v = c.get("preload_n", c.get("tightening_torque_nm"))
        out.append({"type": c["type"], "body": sd["body"], "where": where, "value": None if v is None else float(v), "dir": None})
    return out


def _pair(want: list[dict], got: list[dict]) -> list[tuple[int, int]]:
    """逐项配对（同类型、同实体才配）：先比位置，再比大小，再比方向；配不上的一方算漏或多"""
    from scipy.optimize import linear_sum_assignment

    if not want or not got:
        return []
    big = 1e6
    cost = np.full((len(want), len(got)), big)
    for i, w in enumerate(want):
        for j, g in enumerate(got):
            if (w["type"], w["body"]) != (g["type"], g["body"]):
                continue
            c = 0.0 if w["where"] == g["where"] else 4.0 + len(w["where"] ^ g["where"]) / (1 + len(w["where"] | g["where"]))
            if w["value"] is not None and (g["value"] is None or abs(g["value"] - w["value"]) > 1e-9 * max(1.0, abs(w["value"]))):
                c += 2.0
            if w["dir"] is not None and (g["dir"] is None or np.dot(w["dir"], g["dir"]) < 1 - DIR_TOL):
                c += 1.0
            cost[i, j] = c
    rows, cols = linear_sum_assignment(cost)
    return [(int(i), int(j)) for i, j in zip(rows, cols, strict=True) if cost[i, j] < big]


def _round(x: Any) -> Any:
    if isinstance(x, float):
        return round(x, 9) + 0.0
    if isinstance(x, list):
        return [_round(v) for v in x]
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    return x


def score(result: dict, answer: dict) -> dict:
    """与人工标注的答案逐项比（F9-1）。answer：{"items": [{type, body, faces | edges | vertices, value?, direction?}],
    "bodies": [...], "questions": [[关键词…]…], "steps": [...]}。

    每个标注项与草稿里同类型、同实体的一项配对（位置优先，其次大小、方向），配上的再看：位置不同 = 面选错，
    大小不同 = 数错，方向不同 = 方向错；配不上的标注项 = 漏（原话给全了却变成追问，也算漏），配不上的草稿项 = 多（计入面选错）。
    两个力的大小或方向对调，各自都判错。errors = 有错的项数（错误率的分子），expected = 标注项数 + 壳厚、梁截面等实体属性数"""
    got = _items(result["study"])
    want = [{"type": e["type"], "body": e["body"], "where": _where(e),
             "value": float(e["value"]) if "value" in e else None, "dir": _direction(e.get("direction"))}
            for e in answer.get("items", [])]
    # 标注里同一类支承分几项写的，也合起来（与草稿同法）
    merged: dict[tuple, dict] = {}
    for w in want:
        if w["type"] in SUPPORTS + ("displacement",) and w["value"] is None:
            g = merged.setdefault((w["type"], w["body"]), {**w, "where": set()})
            g["where"] = g["where"] | w["where"]
    want = list(merged.values()) + [w for w in want if (w["type"], w["body"]) not in merged]
    right = wrong_face = missing = wrong_value = wrong_dir = 0
    pairs = _pair(want, got)
    for i, j in pairs:
        w, g = want[i], got[j]
        if w["where"] != g["where"]:
            wrong_face += 1
        elif w["value"] is not None and (g["value"] is None or abs(g["value"] - w["value"]) > 1e-9 * max(1.0, abs(w["value"]))):
            wrong_value += 1
        elif w["dir"] is not None and (g["dir"] is None or np.dot(w["dir"], g["dir"]) < 1 - DIR_TOL):
            wrong_dir += 1
        else:
            right += 1
    missing = len(want) - len(pairs)
    paired = {j for _, j in pairs}
    extra = [[g["type"], g["body"]] for j, g in enumerate(got) if j not in paired]
    # 壳的厚度、梁的截面（answer.bodies：[{"body", "thickness_mm" | "section"}]）：没起草算漏，数不对算数错
    have = {b["id"]: b for b in result["study"]["bodies"]}
    n_attr = 0
    for e in answer.get("bodies", []):
        b = have.get(e["body"], {})
        for key, val in e.items():
            if key in ("body", "kind"):
                continue
            n_attr += 1
            if key not in b:
                missing += 1
            elif json.dumps(_round(b[key]), sort_keys=True) != json.dumps(_round(val), sort_keys=True):
                wrong_value += 1
            else:
                right += 1
    fa = result["study"].get("fatigue") or {}            # 疲劳设置（细则-F11）：每个字段算一个属性
    for key, val in (answer.get("fatigue") or {}).items():
        n_attr += 1
        if key not in fa:
            missing += 1
        elif json.dumps(_round(fa[key])) != json.dumps(_round(val)):
            wrong_value += 1
        else:
            right += 1
    n = max(1, len(want))
    qs = " ".join(result["questions"]).casefold()
    q_hit = [any(w.casefold() in qs for w in group) for group in answer.get("questions", [])]
    steps = sorted(s["type"] for s in result["study"]["steps"])
    errors = wrong_face + len(extra) + wrong_value + wrong_dir + missing
    return {"expected": len(want) + n_attr, "right": right, "wrong_face": wrong_face + len(extra), "extra": extra,
            "wrong_value": wrong_value, "wrong_direction": wrong_dir, "missing": missing, "errors": errors,
            "face_error_rate": (wrong_face + len(extra)) / n,
            "questions_expected": len(q_hit), "questions_hit": sum(q_hit),
            "steps_ok": steps == sorted(answer["steps"]) if "steps" in answer else None}


def upper_bound(k: int, n: int, alpha: float = 0.05) -> float:
    """k 个错、n 项：错误率的 Clopper–Pearson 单侧 (1 − alpha) 上界（0 错时 n ≥ 29 才 ≤ 10 %）"""
    from scipy.stats import beta

    return 1.0 if n <= 0 or k >= n else float(beta.ppf(1 - alpha, k + 1, n - k))


LIBRARY_SNAPSHOT = ROOT / "tests" / "fixtures" / "fea-draft" / "library-snapshot.json"


def library_snapshot(path: Path = LIBRARY_SNAPSHOT) -> list[dict]:
    """评测用的零件库快照（F9-1）：只留特征识别对照配合尺寸要用的字段（型号、端口的直径与止口、包络直径）。
    零件库以后增删型号，特征清单里“与零件库相符”的说明就会变，录制按请求哈希就对不上——评测固定用这份快照"""
    return json.loads(path.read_text(encoding="utf-8"))["components"]


def write_library_snapshot(path: Path = LIBRARY_SNAPSHOT) -> int:
    from kb.library import JsonLibrary

    keep = []
    for c in JsonLibrary(ROOT / "data" / "library").all():
        ports = []
        for q in c.get("ports") or []:
            spec = {k: v for k, v in (q.get("spec") or {}).items() if k in ("diameter_mm", "pilot_diameter_mm", "pilot_kind")}
            if spec:
                ports.append({"id": q.get("id"), "type": q.get("type"), "spec": spec})
        env = [{"diameter_mm": x["diameter_mm"]} for x in (c.get("envelope") or {}).get("parts") or [] if "diameter_mm" in x]
        if ports or env:
            keep.append({"id": c.get("id"), "model": c.get("model", c.get("id")), "ports": ports,
                         **({"envelope": {"parts": env}} if env else {})})
    path.write_text(json.dumps({"about": "AI 起草评测用的零件库快照（assist.fea_draft.write_library_snapshot 生成；"
                                         "只含配合尺寸对照要用的字段）", "components": keep},
                               ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return len(keep)


def _batch(h) -> str | None:
    """样例的留出批次：true = 第一批（提示词 fea-draft/3 之后写的），字符串 = 写在那个提示词版本之后（F9b）"""
    if not h:
        return None
    return "fea-draft/3" if h is True else str(h)


def evaluate(client, samples_path: Path = SAMPLES, *, model: str | None = None, library: list[dict] | None = None) -> dict:
    """跑全部样例逐项打分（F9-1）。门槛：全部项、当前留出批次（holdout = 当前提示词版本，改提示词之后才写的）各自的错误率单侧 95 % 上界
    都 ≤ 10 %，并且没有漏项、数错、方向错，
    该问的都问到，分析步对，起草（不含 LLM）< 60 s。零件库用快照。model 缺省用客户端的"""
    model = model or getattr(client, "model", None) or DEFAULT_MODEL
    library = library_snapshot() if library is None else library
    samples = json.loads(samples_path.read_text(encoding="utf-8"))["samples"]
    rows, part_files = [], set()
    for s in samples:
        part_files |= set(s["parts"])
        r = draft(s["statement"], [str(ROOT / p) for p in s["parts"]], client, model=model, library=library)
        sc = score(r, s["answer"])
        sc1 = score(r["first"], s["answer"]) if r.get("repair") else sc
        rows.append({"id": s["id"], "holdout": _batch(s.get("holdout")), **sc, "first_errors": sc1["errors"],
                     "first_steps_ok": sc1["steps_ok"], "repaired": bool(r.get("repair")),
                     "rejected": len(r["rejected"]), "flags": len(r["flags"]),
                     "elapsed_s": r["elapsed_s"], "simulated": r["simulated"]})
    n = sum(x["expected"] for x in rows) or 1
    wrong = sum(x["wrong_face"] for x in rows)
    errors = sum(x["errors"] for x in rows)
    q_exp = sum(x["questions_expected"] for x in rows)
    ub = upper_bound(errors, n)
    held = [x for x in rows if x["holdout"] == PROMPT_VERSION]     # 当前提示词之后才写的那批（F9b：每改一次提示词另写一批）
    h_n, h_err = sum(x["expected"] for x in held), sum(x["errors"] for x in held)
    h_ub = upper_bound(h_err, h_n) if held else None
    batches = {}
    for b in sorted({x["holdout"] for x in rows if x["holdout"]}):
        bx = [x for x in rows if x["holdout"] == b]
        bn, be = sum(x["expected"] for x in bx), sum(x["errors"] for x in bx)
        batches[b] = {"samples": len(bx), "items": bn, "errors": be, "error_upper_95": upper_bound(be, bn),
                      "unseen": b == PROMPT_VERSION}
    max_s = max(x["elapsed_s"]["features"] + x["elapsed_s"]["check"] for x in rows)
    return {"samples": rows, "n_samples": len(rows), "n_parts": len(part_files), "items": n,
            "errors": errors, "error_rate": errors / n, "error_upper_95": ub,
            "first_pass": {"errors": sum(x["first_errors"] for x in rows), "repaired": sum(x["repaired"] for x in rows),
                           "steps_wrong": sum(x["first_steps_ok"] is False for x in rows),
                           "error_upper_95": upper_bound(sum(x["first_errors"] for x in rows), n)},
            "holdout": {"batch": PROMPT_VERSION, "samples": len(held), "items": h_n, "errors": h_err, "error_upper_95": h_ub},
            "holdout_batches": batches,
            "face_error_rate": wrong / n, "flags": sum(x["flags"] for x in rows),
            "question_hit_rate": (sum(x["questions_hit"] for x in rows) / q_exp) if q_exp else None,
            "max_local_s": max_s,
            "passed": ub <= 0.10 and (h_ub is None or h_ub <= 0.10) and all(x["missing"] == 0 and x["wrong_value"] == 0 and x["wrong_direction"] == 0
                                         and x["steps_ok"] is not False
                                         and x["questions_hit"] == x["questions_expected"] for x in rows)
            and max_s < 60}


# ---------------------------------------------------------------- 命令行


def provider_model(provider: str | None) -> str:
    """回放时请求里写的模型名：claude 用 DEFAULT_MODEL，deepseek 用网关的 DeepSeek 模型（录制按请求哈希存）"""
    if provider == "deepseek":
        import llm_gateway

        return os.environ.get("FAP_DEEPSEEK_MODEL") or llm_gateway.DEEPSEEK_MODEL
    return DEFAULT_MODEL


def _client(args):
    """--provider 给了就经模型网关（只用这一家）；没给照旧直连 Claude"""
    from ingest.llm_extract import AnthropicClient, RecordedClient

    if args.record is not None or args.live:
        if args.provider:
            from assist.llm import GatewayClient

            return GatewayClient(args.provider, record_dir=args.record)
        return AnthropicClient(record_dir=args.record) if args.record is not None else AnthropicClient()
    return RecordedClient(args.replay or RECORDINGS_DIR)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fea_draft", description="AI 起草有限元算例（ADR-0093 补充十一）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft", help="起草：一句话 + STEP 零件 → 算例草稿")
    d.add_argument("statement")
    d.add_argument("steps", nargs="+")
    d.add_argument("-o", "--out", type=Path, default=Path("study.draft.json"))
    c = sub.add_parser("confirm", help="工程师确认（追问清掉后）")
    c.add_argument("study", type=Path)
    c.add_argument("--by", required=True)
    e = sub.add_parser("eval", help="在真实零件样例上打分（面选对率、追问）")
    for p in (d, e):
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--replay", type=Path, default=None)
        mode.add_argument("--record", type=Path, nargs="?", const=RECORDINGS_DIR, default=None)
        mode.add_argument("--live", action="store_true")
        p.add_argument("--provider", choices=("claude", "deepseek"), default=None,
                       help="经模型网关、只用这一家（ADR-0096 第 2 步）；不给则直连 Claude")
    a = ap.parse_args(argv)
    if a.cmd == "confirm":
        s = json.loads(a.study.read_text(encoding="utf-8"))
        try:
            s = confirm(s, a.by)
        except ConfirmRefused as ex:
            print(f"没有确认：{ex}", file=sys.stderr)
            return 2
        a.study.write_text(json.dumps(s, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"已确认：{s['provenance']['confirmed_by']} {s['provenance']['confirmed_at']}")
        return 0
    client = _client(a)
    model = getattr(client, "model", None) or provider_model(a.provider)
    if a.cmd == "eval":
        r = evaluate(client, model=model)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if r["passed"] else 1
    r = draft(a.statement, a.steps, client, model=model)
    a.out.write_text(json.dumps(r["study"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"算例草稿写到 {a.out}（AI 起草，未确认，不能算）")
    if r.get("repair"):
        print(f"第一次提议有 {len(r['repair']['first_rejected'])} 项写错，已带理由让 AI 改过一次")
    for x in r.get("adjusted") or []:
        print(f"程序调整：{x['type']}：{x['reason']}")
    for x in r["rejected"]:
        print(f"未采用：{x['type']}：{x['reason']}")
    for q in r["questions"]:
        print(f"追问：{q}")
    for x in r["errors"]:
        print(f"还不能算：{x}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
