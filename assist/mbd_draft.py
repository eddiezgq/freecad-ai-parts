"""AI 起草多体模型：原话 → 机构模板 + 参数 → mbd-model/1（问渠 CAD 0.7 细则第 5 项；《多体动力学》书第 43 章线索第 77 条）。

和有限元起草（assist/fea_draft.py）同一规矩：AI 只提议，程序逐项核对，人确认后才能算。
- AI 只做两件事：选机构模板、从原话里抽参数；每个参数附原话引用（quote），推导出来的量写算式（formula）。
- 运动副、机架、转轴、铰点位置、初始位形、质量与惯量（按尺寸、密度算）、重力大小、分析类型、驱动函数都由程序按模板写——
  书第 43 章的 26 种起草错误里，这些占 36 个情形，在这个做法里不会发生。
- 原话核对（纯函数，不联网）：
  C1 引用在原话里；C2 引用里的数按单位换算后等于抽取值（单位换算走 ingest.units）；C3 引用里有这个参数的角色词；
  C4 方向参数的引用里有方向词且与取值相符；C5 必填参数都有、没有模板之外的参数；C6 原话里带单位的数都用上了；
  C7 推导量由程序按引用的数重算，算式交人看（不算错）。C1–C6 不过的不采用，列进“未采用及原因”，人改原话或补充后重新起草。
- 原话没说的方向、构型（初速度朝哪转、连杆在上方还是下方）不猜：缺了就是 C5，写成追问。

模板（第一版，书第 43 章的三个机构，平面机构、y 轴向上）：双摆（可带拉簧）、铰链四杆、曲柄滑块。
LLM 客户端沿用 `ingest.llm_extract`（真实调用、录制、回放）；测试只用假客户端。
"""

from __future__ import annotations

import ast
import copy
import math
import operator
import re
import time
import unicodedata
from datetime import UTC, datetime
from typing import Any

import numpy as np

from ingest.units import UnitError, to_standard

PROMPT_VERSION = "mbd-draft/1"
DEFAULT_MODEL = "claude-sonnet-5-5"
TOOL_NAME = "propose_mbd_model"
G_MM_S2 = 9810.0                      # 重力加速度（程序常数，mm/s²；AI 只给方向）

# 参数：名称 → (字段后缀或 "dir:类别", 中文名, 角色词, 必填)
TEMPLATES: dict[str, dict] = {
    "double_pendulum": {
        "name": "双摆（两根相同的杆首尾铰接，第一根铰在机架上，可在末端挂拉簧到机架）", "dof": 2,
        "keywords": ("双摆",),
        "params": {
            "L": ("_mm", "杆长", ("长",), True), "W": ("_mm", "杆宽", ("宽",), True), "m": ("_kg", "每根杆的质量", ("质量",), True),
            "g_dir": ("dir:g", "重力方向", ("重力",), True),
            "w0": ("_deg_s", "第一根杆的初始角速度", ("角速度",), False),
            "w0_dir": ("dir:rot", "初始角速度的转向", ("第一根杆", "第一根"), False),
            "k": ("_n_per_mm", "拉簧刚度", ("刚度",), False), "c": ("_n_s_per_mm", "拉簧阻尼", ("阻尼",), False),
            "L0": ("_mm", "拉簧自由长度", ("自由长度",), False), "ax": ("_mm", "拉簧机架点 x", ("点",), False),
            "ay": ("_mm", "拉簧机架点 y", ("点",), False), "T": ("_s", "计算时长", ("算",), True)},
        "groups": (("w0", "w0_dir"), ("k", "L0", "ax", "ay"))},
    "four_bar": {
        "name": "铰链四杆（机架水平、曲柄主动匀速转）", "dof": 1, "keywords": ("四杆",),
        "params": {
            "ground": ("_mm", "机架长", ("机架",), True), "crank": ("_mm", "曲柄长", ("曲柄",), True),
            "coupler": ("_mm", "连杆长", ("连杆",), True), "rocker": ("_mm", "摇杆长", ("摇杆",), True),
            "W": ("_mm", "杆宽", ("宽",), True), "t": ("_mm", "杆厚", ("厚",), True), "rho": ("_kg_m3", "密度", ("密度",), True),
            "g_dir": ("dir:g", "重力方向", ("重力",), True), "branch": ("dir:branch", "装配构型（连杆在机架上方 / 下方）", ("连杆在",), True),
            "rpm": ("_deg_s", "曲柄转速", ("曲柄",), True), "rot_dir": ("dir:rot", "曲柄转向", ("曲柄",), True),
            "T": ("_s", "计算时长", ("算",), True)}},
    "slider_crank": {
        "name": "曲柄滑块（滑块沿 x 方向、与曲柄轴共线，曲柄主动匀速转）", "dof": 1, "keywords": ("曲柄滑块", "滑块"),
        "params": {
            "crank": ("_mm", "曲柄长", ("曲柄",), True), "rod": ("_mm", "连杆长", ("连杆",), True),
            "W": ("_mm", "杆宽", ("宽",), True), "t": ("_mm", "杆厚", ("厚",), True), "rho": ("_kg_m3", "密度", ("密度",), True),
            "ms": ("_kg", "滑块质量", ("滑块",), True), "g_dir": ("dir:g", "重力方向", ("重力",), True),
            "rpm": ("_deg_s", "曲柄（主轴）转速", ("主轴", "曲柄"), True), "rot_dir": ("dir:rot", "曲柄（主轴）转向", ("主轴", "曲柄"), True),
            "T": ("_s", "计算时长", ("算",), True)}},
}
DIR_WORDS = {"g": {"竖直向下": -1, "竖直向上": 1},
             "rot": {"逆时针": 1, "顺时针": -1},
             "branch": {"上方": 1, "下方": -1}}
UNIT_RE = r"kg/m³|kg/m3|N·s/mm|N·s/m|N/mm|N/m|rad/s|°/s|rpm|mm|cm|kg|g|s|m(?![A-Za-z/²³])"
NUM_UNIT = re.compile(rf"(?<![\d.])(-?\d+(?:\.\d+)?)\s*({UNIT_RE})(?![A-Za-z/·²³])")
TUPLE = re.compile(r"[（(]\s*(-?\d+(?:\.\d+)?)\s*[,，]\s*(-?\d+(?:\.\d+)?)\s*[）)]\s*(mm)")
CODES = {"C1": "引用不在原话里", "C2": "数与引用不符", "C3": "引用里没有这个参数的角色词", "C4": "方向词不对",
         "C5": "参数缺或多", "C6": "原话里的数没用上", "C7": "推导，交人看"}

SYSTEM_PROMPT = """你是机械工程师的助手，把工程师的一句话起草成多体动力学模型。你只做两件事：选机构模板、从原话里抽参数。
运动副、机架、转轴、铰点、初始位形、质量与惯量、重力大小、分析类型都由程序按模板写，你不要写。

规则：
1. template 只能是下面模板清单里的一个；原话说的机构不在清单里，template 写 null，并在 questions 里说明。
2. 每个参数都要有 quote：从工程师原话里逐字摘一段（不改字、不翻译、不补字），里面要有这个参数的数和单位（或方向词）。
3. 数只用原话里的，单位照原话写，不换算。要由原话的几个数算出来的量（例如电机转速经减速比到曲柄），value 写算出的结果，
   formula 写算式（只用原话里的数和 + - * / 括号），quote 要包含算式里的数。
4. 方向参数（名字以 _dir 结尾，或 branch）value 写 +1 或 -1：逆时针、竖直向上、上方为 +1；顺时针、竖直向下、下方为 -1；
   quote 里要有原话说方向的词。原话没说方向就不写这个参数，在 questions 里问，不要猜。
5. 只写模板里有的参数；原话没给的不写，在 questions 里问。
"""
TOOL_INSTRUCTION = "\n必须调用一次工具 {name} 提交起草结果。"
TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "template": {"type": ["string", "null"], "enum": [*TEMPLATES, None]},
        "params": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "value": {"type": "number"}, "unit": {"type": "string"},
            "quote": {"type": "string"}, "formula": {"type": "string"}}, "required": ["name", "value", "quote"]}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["template", "params", "questions"],
}


def _template_text() -> str:
    lines = []
    for tid, t in TEMPLATES.items():
        ps = "；".join(f"{n}（{p[1]}，{'方向 ±1' if p[0].startswith('dir:') else '带单位'}，{'必填' if p[3] else '可选'}）"
                      for n, p in t["params"].items())
        lines.append(f"- {tid}：{t['name']}。参数：{ps}")
    return "\n".join(lines)


def build_request(statement: str, *, model: str = DEFAULT_MODEL) -> dict:
    user = f"工程师原话：\n{statement.strip()}\n\n机构模板：\n{_template_text()}"
    return {"model": model, "prompt_version": PROMPT_VERSION,
            "system": SYSTEM_PROMPT + TOOL_INSTRUCTION.format(name=TOOL_NAME), "user": user,
            "tool": {"name": TOOL_NAME, "description": "提交起草的多体模型（模板与参数）", "input_schema": TOOL_SCHEMA}}


class FakeClient:
    """测试用：返回给定的工具输入（模拟 LLM，不是录制）"""

    def __init__(self, tool_input: dict):
        self.tool_input = tool_input

    def complete(self, request: dict) -> dict:
        return {"id": "fake", "tool_input": copy.deepcopy(self.tool_input), "simulated": True}


# ---------------------------------------------------------------- 原话核对（纯函数）
def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").replace("−", "-").replace("–", "-")
    return re.sub(r"\s+", "", t).casefold()


def nums_in(text: str) -> list[tuple[float, str]]:
    """文字里带单位的数 [(数, 单位)]；“（1000, 300）mm”这种坐标拆成两个"""
    t = unicodedata.normalize("NFKC", text or "").replace("−", "-")
    t = t.replace("kg/m3", "kg/m³")
    out = [(float(m.group(1)), m.group(2)) for m in NUM_UNIT.finditer(t)]
    for a, b, u in TUPLE.findall(t):
        out += [(float(a), u), (float(b), u)]
    return out


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def eval_formula(expr: str) -> float:
    """只认数和 + - * / 括号"""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return float(n.value)
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        raise ValueError("算式只能有数和 + - * / 括号")
    return ev(ast.parse(str(expr).replace("×", "*").replace("÷", "/"), mode="eval"))


def _std(value: float, unit: str, field: str) -> float:
    return to_standard(float(value), unit, f"x{field}")


def check(template: str, params: list[dict], statement: str) -> list[tuple[str, str, str]]:
    """原话核对：[(代号, 参数, 说明)]；C7 是“推导，交人看”，不算错"""
    spec = TEMPLATES[template]["params"]
    issues: list[tuple[str, str, str]] = []
    have = {p.get("name") for p in params}
    for name, (_, label, _, req) in spec.items():
        if req and name not in have:
            issues.append(("C5", name, f"原话里没找到{label}（必填）"))
    for grp in TEMPLATES[template].get("groups", ()):
        got = [n for n in grp if n in have]
        if got and len(got) < len(grp):
            for n in grp:
                if n not in have:
                    issues.append(("C5", n, f"写了{spec[got[0]][1]}，还要{spec[n][1]}"))
    used: set[tuple[float, str]] = set()
    nst = _norm(statement)
    for p in params:
        name = p.get("name")
        if name not in spec:
            issues.append(("C5", str(name), "模板里没有这个参数（原话之外的东西不写）"))
            continue
        field, label, roles, _ = spec[name]
        quote = p.get("quote") or ""
        if not quote.strip():
            issues.append(("C5", name, f"{label}没有出处"))
            continue
        if _norm(quote) not in nst:
            issues.append(("C1", name, f"{label}的引用不在原话里：“{quote}”"))
            continue
        if not any(r in quote for r in roles):
            issues.append(("C3", name, f"{label}的引用“{quote}”里没有“{'、'.join(roles)}”"))
        if field.startswith("dir:"):
            words = DIR_WORDS[field[4:]]
            hits = [(w, s) for w, s in words.items() if w in quote]
            if not hits:
                issues.append(("C4", name, f"{label}的引用“{quote}”里没有方向词（{'、'.join(words)}）"))
            elif all(s != p.get("value") for _, s in hits):
                issues.append(("C4", name, f"{label}：原话说“{hits[0][0]}”，取值 {p.get('value')} 不符"))
            continue
        nums = nums_in(quote)
        if p.get("formula"):
            try:
                val = eval_formula(p["formula"])
            except (ValueError, SyntaxError, ZeroDivisionError) as exc:
                issues.append(("C2", name, f"{label}的算式 {p['formula']} 算不了：{exc}"))
                continue
            fn = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", p["formula"])]
            raw = re.findall(r"\d+(?:\.\d+)?", unicodedata.normalize("NFKC", quote))
            if not all(any(abs(v - float(r)) < 1e-12 for r in raw) for v in fn):
                issues.append(("C2", name, f"{label}的算式 {p['formula']} 里的数不全在引用“{quote}”里"))
            elif abs(val - float(p["value"])) > 1e-9 * max(1.0, abs(val)):
                issues.append(("C2", name, f"{label}的算式 {p['formula']} = {val:g}，与取值 {p['value']:g} 不符"))
            else:
                issues.append(("C7", name, f"{label}：{p['formula']} = {val:g} {p.get('unit', '')}（推导，请核对）"))
            used |= set(nums)
            continue
        if not nums:
            issues.append(("C2", name, f"{label}的引用“{quote}”里没有带单位的数"))
            continue
        try:
            target = _std(p["value"], p.get("unit") or "", field)
        except (UnitError, TypeError, ValueError) as exc:
            issues.append(("C2", name, f"{label}的单位不对：{exc}"))
            continue
        ok = False
        for n, u in nums:
            try:
                if abs(_std(n, u, field) - target) <= 1e-9 * max(1.0, abs(target)):
                    ok = True
                    used.add((n, u))
            except UnitError:
                continue
        if not ok:
            issues.append(("C2", name, f"{label}取 {p['value']:g} {p.get('unit', '')}，与引用“{quote}”里的数不符"))
    for n, u in nums_in(statement):
        if (n, u) not in used:
            issues.append(("C6", f"{n:g} {u}", f"原话里的“{n:g} {u}”没有用上（漏了参数，还是模板里没有这一项？）"))
    return issues


# ---------------------------------------------------------------- 程序建模（模板）
def _bar(bid, a, b, m, w):
    a, b = np.asarray(a, float), np.asarray(b, float)
    L = float(np.linalg.norm(b - a))
    izz = m * ((L / 1000) ** 2 + (w / 1000) ** 2) / 12
    ixx = m * 2 * (w / 1000) ** 2 / 12
    return {"id": bid, "mass_kg": m, "cm_mm": [float(x) for x in (a + b) / 2], "inertia_kg_m2": {"ixx": ixx, "iyy": izz, "izz": izz}}


def _rev(jid, i, j, p):
    return {"id": jid, "type": "revolute", "body_i": i, "body_j": j, "point_mm": [float(x) for x in p], "axis": [0.0, 0.0, 1.0]}


def values(template: str, params: list[dict]) -> dict[str, float]:
    """抽取 → 标准单位（mm、kg、°/s、N/mm、N·s/mm、kg/m³、s；方向 ±1）"""
    spec = TEMPLATES[template]["params"]
    out = {}
    for p in params:
        field = spec[p["name"]][0]
        out[p["name"]] = float(p["value"]) if field.startswith("dir:") else _std(p["value"], p.get("unit") or "", field)
    return out


def build(template: str, v: dict[str, float]) -> dict:
    """模板 + 参数（标准单位）→ mbd-model/1。平面机构在 xy 面内、转轴 z、y 轴向上"""
    g = [0.0, G_MM_S2 * v["g_dir"], 0.0]
    if template == "double_pendulum":
        L, W, m = v["L"], v["W"], v["m"]
        w0 = v.get("w0", 0.0) * v.get("w0_dir", 1.0)
        model = {"bodies": [_bar("b1", (0, 0, 0), (L, 0, 0), m, W), _bar("b2", (L, 0, 0), (2 * L, 0, 0), m, W)],
                 "joints": [dict(_rev("j1", "ground", "b1", (0, 0, 0)), initial_speed=w0),
                            dict(_rev("j2", "b1", "b2", (L, 0, 0)), initial_speed=0.0)]}
        if "k" in v:
            model["forces"] = [{"id": "k1", "type": "spring_damper", "body_i": "ground", "point_i_mm": [v["ax"], v["ay"], 0.0],
                                "body_j": "b2", "point_j_mm": [2 * L, 0.0, 0.0], "stiffness_n_per_mm": v["k"],
                                "damping_n_s_per_mm": v.get("c", 0.0), "free_length_mm": v["L0"]}]
        an, name = "dynamic", "双摆"
    elif template == "four_bar":
        a, b, c, d = v["crank"], v["coupler"], v["rocker"], v["ground"]
        A, B = np.array([a, 0.0]), np.array([d, 0.0])
        dist = float(np.linalg.norm(B - A))
        x = (b * b - c * c + dist * dist) / (2 * dist)
        if b * b - x * x < 0:
            raise ValueError("这几根杆长装不成四杆机构（曲柄在起始位置时连杆、摇杆够不着）")
        h = math.sqrt(b * b - x * x) * v["branch"]
        C = A + x * (B - A) / dist + h * np.array([-(B - A)[1], (B - A)[0]]) / dist
        mass = lambda L: v["rho"] * (L / 1000) * (v["W"] / 1000) * (v["t"] / 1000)
        PA, PB, PC = (A[0], A[1], 0), (B[0], B[1], 0), (C[0], C[1], 0)
        model = {"bodies": [_bar("crank", (0, 0, 0), PA, mass(a), v["W"]), _bar("coupler", PA, PC, mass(b), v["W"]),
                            _bar("rocker", PB, PC, mass(c), v["W"])],
                 "joints": [_rev("j1", "ground", "crank", (0, 0, 0)), _rev("j2", "crank", "coupler", PA),
                            _rev("j3", "ground", "rocker", PB), _rev("j4", "coupler", "rocker", PC)],
                 "motions": [{"id": "d1", "joint": "j1", "dof": "rotation", "speed": v["rpm"] / 6.0 * v["rot_dir"]}]}
        an, name = "kinematic", "铰链四杆"
    elif template == "slider_crank":
        r, L = v["crank"], v["rod"]
        mass = lambda Lx: v["rho"] * (Lx / 1000) * (v["W"] / 1000) * (v["t"] / 1000)
        Bx, ms = r + L, v["ms"]
        model = {"bodies": [_bar("crank", (0, 0, 0), (r, 0, 0), mass(r), v["W"]), _bar("rod", (r, 0, 0), (Bx, 0, 0), mass(L), v["W"]),
                            {"id": "slider", "mass_kg": ms, "cm_mm": [Bx, 0.0, 0.0],
                             "inertia_kg_m2": {"ixx": ms * 2e-4 / 12, "iyy": ms * 2e-4 / 12, "izz": ms * 2e-4 / 12}}],
                 "joints": [_rev("j1", "ground", "crank", (0, 0, 0)), _rev("j2", "crank", "rod", (r, 0, 0)),
                            _rev("j3", "rod", "slider", (Bx, 0, 0)),
                            {"id": "j4", "type": "translational", "body_i": "ground", "body_j": "slider", "point_mm": [Bx, 0.0, 0.0],
                             "axis": [1.0, 0.0, 0.0]}],
                 "motions": [{"id": "d1", "joint": "j1", "dof": "rotation", "speed": v["rpm"] / 6.0 * v["rot_dir"]}]}
        an, name = "kinematic", "曲柄滑块"
    else:
        raise ValueError(f"没有模板 {template}")
    model.update({"format": "mbd-model/1", "name": name, "gravity_mm_s2": g,
                  "analysis": {"type": an, "end_time_s": v["T"], "output_steps": 400}})
    return model


# ---------------------------------------------------------------- 起草、确认
def verify(tool_input: Any, statement: str, *, response_id: str = "", model: str = "") -> dict:
    """AI 的提议 → 草稿 {template, model（参数全过才有）, basis, formulas, rejected, questions, provenance}"""
    ti = tool_input if isinstance(tool_input, dict) else {}
    tpl = ti.get("template")
    params = [p for p in ti.get("params") or [] if isinstance(p, dict)]
    questions = [str(q) for q in ti.get("questions") or [] if str(q).strip()]
    out = {"template": tpl, "model": None, "basis": [], "formulas": [], "rejected": [], "questions": questions,
           "provenance": {"drafted_by": "ai", "model": model, "response_id": response_id, "prompt_version": PROMPT_VERSION,
                          "statement": statement, "confirmed_by_human": False}}
    if tpl not in TEMPLATES:
        out["questions"].append("原话说的机构不在模板里（现在有：" + "、".join(t["name"].split("（")[0] for t in TEMPLATES.values())
                                + "），请换个说法或手工建模")
        return out
    if not any(k in statement for k in TEMPLATES[tpl]["keywords"]):
        out["rejected"].append({"code": "C3", "param": "template", "reason": f"原话里没有说是{TEMPLATES[tpl]['name'].split('（')[0]}"})
    issues = check(tpl, params, statement)
    bad = {n for c, n, _ in issues if c != "C7"}
    spec = TEMPLATES[tpl]["params"]
    for c, n, why in issues:
        if c == "C7":
            out["formulas"].append(why)
        else:
            out["rejected"].append({"code": c, "param": n, "reason": why})
            if c in ("C4", "C5", "C6"):
                out["questions"].append(why)
    for p in params:
        if p.get("name") in spec and p["name"] not in bad:
            out["basis"].append({"name": p["name"], "label": spec[p["name"]][1], "value": p["value"], "unit": p.get("unit", ""),
                                 "quote": p["quote"], **({"formula": p["formula"]} if p.get("formula") else {})})
    if not any(r["code"] in ("C1", "C2", "C3", "C4", "C5") for r in out["rejected"]):
        try:
            out["model"] = build(tpl, values(tpl, params))
        except (ValueError, KeyError, UnitError) as exc:
            out["rejected"].append({"code": "build", "param": tpl, "reason": f"建不成模型：{exc}"})
    out["questions"] = list(dict.fromkeys(out["questions"]))
    return out


def draft(statement: str, client, *, model: str = DEFAULT_MODEL) -> dict:
    t0 = time.perf_counter()
    resp = client.complete(build_request(statement, model=model))
    t1 = time.perf_counter()
    model = resp.get("model") or model
    out = verify(resp.get("tool_input"), statement, response_id=resp.get("id", ""), model=model)
    out["simulated"] = bool(resp.get("simulated"))
    out["elapsed_s"] = {"llm": round(t1 - t0, 2), "check": round(time.perf_counter() - t1, 3)}
    return out


class ConfirmRefused(ValueError):
    pass


def confirm(d: dict, by: str, *, questions_handled: bool = False, at: datetime | None = None) -> dict:
    """工程师确认：有未采用的参数（原话核对没过）不能确认，要改原话重新起草；追问要声明处理了；不代签。
    返回 {"model", "provenance"}（模型格式里没有出处字段，出处另存）"""
    if not str(by or "").strip():
        raise ConfirmRefused("要写确认人")
    if d.get("model") is None or any(r["code"] != "C6" for r in d.get("rejected", [])):
        raise ConfirmRefused("草稿还有没通过原话核对的参数：" + "；".join(r["reason"] for r in d.get("rejected", [])[:5])
                             + "（改原话后重新起草）")
    if d.get("questions") and not questions_handled:
        raise ConfirmRefused("还有追问没处理：" + "；".join(d["questions"][:5]))
    pv = {**d["provenance"], "confirmed_by_human": True, "confirmed_by": by.strip()[:80],
          "confirmed_at": (at or datetime.now(UTC)).isoformat(timespec="seconds"), "formulas_shown": list(d.get("formulas", []))}
    return {"model": copy.deepcopy(d["model"]), "provenance": pv}


def summary(d: dict) -> str:
    """给人看的草稿说明（面板、命令行用）"""
    lines = [f"模板：{TEMPLATES[d['template']]['name'] if d.get('template') in TEMPLATES else '（没选出）'}"]
    for b in d.get("basis", []):
        lines.append(f"- {b['label']} = {b['value']:g} {b['unit']}　依据：“{b['quote']}”")
    if d.get("formulas"):
        lines.append("请核对推导：")
        lines += [f"- {x}" for x in d["formulas"]]
    if d.get("rejected"):
        lines.append("未采用及原因：")
        lines += [f"- {r['reason']}" for r in d["rejected"]]
    if d.get("questions"):
        lines.append("追问：")
        lines += [f"- {q}" for q in d["questions"]]
    return "\n".join(lines)
