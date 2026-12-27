"""一句话起草设计方案（细则-F17 决定 11，PR ⑤）：“变形不超过 1 mm，越轻越好”→ 改哪几个量、范围、目标与限制。

AI 只提议，程序逐项核对，人在面板里看过、点“开始算”才算：
- 要改的量必须在清单里；数字必须在原话里逐字出现；单位换算由程序做；
- 原话没给范围时由程序按现值 ±30 % 给，并写明；AI 不许自己编数；
- 原话里有数字没用上、自动找却没有限制 → 追问，不猜。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
import unicodedata
from pathlib import Path

from assist.fea_draft import (
    DEFAULT_MODEL,
    _client,
    _in_statement,
    _norm,
    materials_catalog,
    provider_model,
    upper_bound,
)

PROMPT_VERSION = "fea-design/1"
TOOL_NAME = "propose_design_study"
ROOT = Path(__file__).resolve().parent.parent
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fea_design"
SAMPLES = ROOT / "tests" / "fixtures" / "fea-design-draft" / "samples.json"
DEFAULT_SPAN = 0.3
MAX_VARS = 6

GOALS = {"mass": ("轻", "重量", "质量", "省料", "减重", "薄", "light", "thin", "mass", "weight"),
         "stress": ("应力", "stress"), "disp": ("变形", "位移", "挠度", "刚", "displacement", "deflection", "deformation", "stiff"),
         "freq": ("频率", "共振", "frequency", "resonan")}
LIMITS = {"safety": ("min", None, ("安全系数", "安全裕度", "safety factor", "factor of safety")),
          "stress": ("max", "MPa", ("应力", "stress")),
          "disp": ("max", "mm", ("变形", "位移", "挠度", "下垂", "displacement", "deflection", "deform", "move", "sag")),
          "freq": ("min", "Hz", ("频率", "frequency")),
          "buckling": ("min", None, ("屈曲", "失稳", "buckling")),
          "mass": ("max", "kg", ("重量", "质量", "重", "mass", "weigh"))}
OPPOSITE = {"max": ("不低于", "不小于", "至少", "以上", "at least", "no less", "not less", "minimum of"),
            "min": ("不超过", "不大于", "至多", "以下", "以内", "at most", "no more", "not exceed", "maximum of")}
UNIT = {"mm": {"mm": 1, "毫米": 1, "cm": 10, "厘米": 10, "m": 1000, "米": 1000, "um": 1e-3, "μm": 1e-3, "微米": 1e-3, "in": 25.4, "inch": 25.4, "inches": 25.4},
        "MPa": {"mpa": 1, "兆帕": 1, "gpa": 1000, "pa": 1e-6, "ksi": 6.894757293, "psi": 6.894757293e-3},
        "Hz": {"hz": 1, "赫兹": 1, "赫": 1, "khz": 1000}, "kg": {"kg": 1, "公斤": 1, "千克": 1, "g": 1e-3, "克": 1e-3, "lb": 0.45359237, "lbs": 0.45359237},
        "N": {"n": 1, "牛": 1, "牛顿": 1, "kn": 1000, "千牛": 1000, "lbf": 4.4482216152605}, "deg": {"deg": 1, "度": 1, "°": 1, "degrees": 1},
        "N·m": {"n·m": 1, "nm": 1, "n.m": 1, "牛米": 1, "牛·米": 1}}
_NUM = re.compile(r"(?<![\d.A-Za-z_])\d+(?:\.\d+)?")

SYSTEM_PROMPT = """你是机械工程师的助手。工程师已经有一个算好的有限元算例，现在用一句话说想怎么改尺寸、比较或优化。你把这句话整理成一份提议，程序会逐项核对，工程师看过才计算。

规则：
1. 只能改清单里列出的量，用清单里的名称。原话点名的量必须选上；原话没点名、只说“改尺寸”“减重”之类时，从清单里挑 1–3 个最影响结果的零件尺寸（优先壁厚、板厚、直径、圆角），quote 写 null。孔的位置、外形配合尺寸不要挑。载荷和壳厚只有原话点名才选。
2. 数字只能来自原话，照抄原话里的数，不换算、不计算、不估计。每个数附 quote：原话里逐字的一段，要包含这个数；原话有单位就把单位也包含进来。unit 照原话写，原话没写单位就写 null。
3. 范围：原话给了上下限就填 low、high；给了“±20 %”之类就填 percent。原话没给范围，三个都写 null，由程序给。
4. method：原话列出具体数值要逐个比较的，用 table，写进 points；说“从 A 到 B 分 n 个”的，用 table，填 low、high 和 even，points 留空；要找最轻、最省、最好的，或给了限制让你去找的，用 search。
5. goal 只用于 search：mass 最轻，stress 应力最小，disp 变形最小，freq 一阶频率最高。原话没说目标、但说了限制要找合适尺寸的，用 mass，quote 写 null。
6. limits：原话里每一条限制写一项。safety 安全系数至少，stress 应力至多，disp 变形或位移至多，freq 一阶频率至少，buckling 屈曲系数至少，mass 重量至多。table 时原话有限制也照写。
7. materials：原话要比较几种材料时才写，用材料库里的编号；只提到一种不写。
8. questions：缺了就没法做的才问，一句话一个问题，用原话的语言。要找最轻却一条限制都没给，要问强度或变形的限制。原话用百分比说目标（如减重 20 %）时问清具体数值，不要自己算。原话说清楚了就不要问。"""

_Q = {"type": ["string", "null"]}
_VALUE = {"type": ["object", "null"], "properties": {"value": {"type": "number"}, "unit": _Q, "quote": {"type": "string"}},
          "required": ["value", "unit", "quote"]}
TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "variables": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "quote": _Q, "low": _VALUE, "high": _VALUE, "step": _VALUE,
            "percent": {**_VALUE, "description": "±百分之几，照原话的数"}}, "required": ["name", "quote", "low", "high", "step", "percent"]}},
        "method": {"enum": ["table", "search"]},
        "points": {"type": "array", "items": {"type": "object", "properties": {
            "values": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"}, "value": {"type": "number"}, "unit": _Q, "quote": {"type": "string"}},
                "required": ["name", "value", "unit", "quote"]}}}, "required": ["values"]}},
        "even": {**_VALUE, "description": "从下限到上限均分几个方案"},
        "goal": {"type": ["object", "null"], "properties": {"kind": {"enum": list(GOALS)}, "quote": _Q}, "required": ["kind", "quote"]},
        "limits": {"type": "array", "items": {"type": "object", "properties": {
            "kind": {"enum": list(LIMITS)}, "value": {"type": "number"}, "unit": _Q, "quote": {"type": "string"}},
            "required": ["kind", "value", "unit", "quote"]}},
        "materials": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "quote": {"type": "string"}},
                                                 "required": ["id", "quote"]}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["variables", "method", "points", "even", "goal", "limits", "materials", "questions"],
}


def build_request(statement: str, items: list[dict], kinds: list[str], *, model: str = DEFAULT_MODEL) -> dict:
    """items：能改的量 [{name, label, value, unit}]；kinds：算例能给出的结果（GOALS / LIMITS 的键）"""
    qs = "\n".join(f"- {q['name']}：{q['label']}，现值 {q['value']:g} {'' if q['unit'] == '1' else q['unit']}".rstrip() for q in items)
    mats = "\n".join(f"- {m['id']}：{m['name']}" for m in materials_catalog())
    user = f"工程师原话：\n{statement.strip()}\n\n能改的量：\n{qs}\n\n这个算例能给出的结果：{'、'.join(kinds)}\n\n材料库：\n{mats}"
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM_PROMPT + f"\n必须调用一次工具 {TOOL_NAME} 提交提议。", "user": user,
            "tool": {"name": TOOL_NAME, "description": "提交设计方案提议", "input_schema": TOOL_SCHEMA}}


# ---------------------------------------------------------------- 核对（纯函数）

class _Bad(ValueError):
    pass


def _plain(text: str) -> str:
    """找数字用：全角转半角、小写，**空格留着**（去掉空格，“at least 1.8”就成了“atleast1.8”，数认不出来）"""
    return unicodedata.normalize("NFKC", text or "").replace("−", "-").replace("–", "-").casefold()


def _around(quote: str, statement: str) -> str:
    """引用所在的那半句：往前到上一个标点或数字，往后到下一个标点或数字。AI 常只引“150 MPa”，说的是什么结果、上限还是下限在前后"""
    t, q = _plain(statement), _plain(quote)
    i = t.find(q)
    if i < 0:
        return q
    cut = r"[，。；、,;:：!?！？\n]|\.(?!\d)|\d"
    before = [m.end() for m in re.finditer(cut, t[:i])]
    after = re.search(cut, t[i + len(q):])
    return t[before[-1] if before else 0: i + len(q) + (after.start() if after else len(t))]


def _number(v, statement: str, unit: str | None, *, need_unit: bool, used: list) -> float:
    """核对一个数：引用在原话里、数在引用里、单位对得上；换成标准单位"""
    if not isinstance(v, dict) or isinstance(v.get("value"), bool) or not isinstance(v.get("value"), (int, float)):
        raise _Bad("没有数值")
    q = v.get("quote")
    if not _in_statement(q, statement):
        raise _Bad(f"引用“{q}”不在原话里")
    n = _norm(q)
    if not any(math.isclose(float(m.group()), abs(float(v["value"])), rel_tol=1e-9) for m in _NUM.finditer(_plain(q))):
        raise _Bad(f"数值 {v['value']} 不在引用“{q}”里")
    used.append(abs(float(v["value"])))
    u = _norm(v.get("unit") or "")
    if unit is None:
        return float(v["value"])
    if not u:
        if need_unit:
            raise _Bad(f"“{q}”没有写单位")
        return float(v["value"])
    if u not in UNIT.get(unit, {}):
        raise _Bad(f"单位“{v['unit']}”不对，应当是 {unit}")
    if u not in n and u not in _norm(statement):
        raise _Bad(f"单位“{v['unit']}”不在原话里")
    return float(v["value"]) * UNIT[unit][u]


def _has(words, text: str) -> bool:
    t = (text or "").casefold()
    return any(w in t for w in words)


def _aliases(items: list[dict]) -> dict:
    """AI 有时把说明当名称（“壳厚 b1”“x2 壳厚 b1”）：说得准是哪一个的就认，重名的说明不认"""
    out = {q["name"]: q for q in items}
    for q in items:
        for k in (q["label"], f"{q['name']} {q['label']}", f"{q['name']}：{q['label']}"):
            if sum(x["label"] == q["label"] for x in items) == 1:
                out.setdefault(k, q)
    return out


def _split_points(points: list) -> list:
    """一个方案里同一个量写了几个值（“取 6、8、10、12”全塞进一个方案）：只有这一个量时拆成几个方案"""
    out = []
    for p in points:
        cells = p.get("values") or []
        one = len({c.get("name") for c in cells}) == 1 and len(cells) > 1
        out += [{"values": [c]} for c in cells] if one else [p]
    return out


def verify(out, statement: str, items: list[dict], kinds: list[str]) -> dict:
    """返回 {config, notes, questions, rejected}；config 直接填进面板（freecad_addon.fc.fem_design.build 的 cfg，变量多带 name）"""
    out = out if isinstance(out, dict) else {}
    by = _aliases(items)
    rejected, notes, used = [], [], []
    asks = [q.strip() for q in out.get("questions") or [] if isinstance(q, str) and q.strip()]

    def bad(what: str, why: str) -> None:
        rejected.append({"what": what, "reason": why})

    vs = []
    for v in out.get("variables") or []:
        q = by.get(v.get("name"))
        if q is None:
            bad(str(v.get("name")), "清单里没有这个量")
            continue
        if any(x["name"] == q["name"] for x in vs):
            continue
        if v.get("quote") and not _in_statement(v["quote"], statement):
            bad(q["name"], f"引用“{v['quote']}”不在原话里")
            continue
        if q.get("path") and not v.get("quote"):
            bad(q["name"], "载荷、壳厚只有原话点名才改")
            continue
        unit = None if q["unit"] == "1" else q["unit"]
        x = {**q, "said": bool(v.get("quote"))}
        try:
            for k in ("low", "high", "step"):
                if v.get(k) is not None:
                    x[k] = _number(v[k], statement, unit, need_unit=False, used=used)
            if v.get("percent") is not None:
                p = abs(_number(v["percent"], statement, None, need_unit=False, used=used)) / 100
                if not 0 < p < 1:
                    raise _Bad("百分比要在 0 到 100 之间")
                x["low"], x["high"] = sorted((q["value"] * (1 - p), q["value"] * (1 + p)))
        except _Bad as e:
            bad(q["name"], str(e))
            continue
        if q["value"] < 0 and x.get("low", -1) >= 0 and x.get("high", -1) >= 0:          # 载荷分量是负的，原话说的是大小
            x["low"], x["high"] = -x["high"], -x["low"]
        vs.append(x)
    if len(vs) > MAX_VARS:
        bad("、".join(x["name"] for x in vs[MAX_VARS:]), f"一次最多改 {MAX_VARS} 个量")
        vs = vs[:MAX_VARS]

    method = out.get("method") if out.get("method") in ("table", "search") else "search"
    points = []
    if method == "table":
        for n, p in enumerate(_split_points(out.get("points") or []), 1):
            vals = {}
            try:
                for c in p.get("values") or []:
                    q = by.get(c.get("name"))
                    if q is None or q["name"] not in {x["name"] for x in vs}:
                        raise _Bad(f"没有选中叫 {c.get('name')} 的量")
                    if q["name"] in vals:                                                 # 悄悄留最后一个就丢了方案
                        raise _Bad(f"同一个方案里 {q['name']} 写了几个值：每个方案里一个量只写一个值")
                    if isinstance(c.get("value"), (int, float)) and math.isclose(c["value"], q["value"], rel_tol=1e-9):
                        vals[q["name"]] = q["value"]                                      # 照抄现值（这个方案里不动它），不用引用
                        used.append(abs(q["value"]))
                        continue
                    y = _number(c, statement, None if q["unit"] == "1" else q["unit"], need_unit=False, used=used)
                    vals[q["name"]] = -y if q["value"] < 0 < y else y
            except _Bad as e:
                bad(f"方案 {n}", str(e))
                continue
            if vals and vals not in points:
                points.append(vals)
    for x in vs:                                                                          # 补范围
        at = [p[x["name"]] for p in points if x["name"] in p]
        if at:
            x["low"], x["high"] = min([*at, x.get("low", at[0]), x["value"]]), max([*at, x.get("high", at[0]), x["value"]])
            if x["low"] == x["high"]:
                x["low"], x["high"] = sorted((0.7 * x["value"], 1.3 * x["value"]))
        elif "low" not in x or "high" not in x:
            lo, hi = sorted(((1 - DEFAULT_SPAN) * x["value"], (1 + DEFAULT_SPAN) * x["value"]))
            x.setdefault("low", lo)
            x.setdefault("high", hi)
            notes.append(f"{x['name']} 的范围原话没有给全，缺的按现值 ±30 % 填，请看一下")
        if not x["low"] < x["high"]:
            bad(x["name"], f"下限 {x['low']:g} 不小于上限 {x['high']:g}")
        elif not x["low"] <= x["value"] <= x["high"]:
            notes.append(f"{x['name']} 的现值 {x['value']:g} 不在范围 {x['low']:g}–{x['high']:g} 里，请确认是这个意思")
    vs = [x for x in vs if x["low"] < x["high"]]
    if vs and not any(x["said"] for x in vs):
        notes.append(f"原话没有点名改哪个尺寸，AI 建议改：{'、'.join(x['name'] for x in vs)}")

    even = None
    if method == "table" and not points and out.get("even") is not None:
        try:
            even = _number(out["even"], statement, None, need_unit=False, used=used)
            if even != int(even) or not 2 <= even <= 50:
                raise _Bad("均分的个数要在 2 到 50 之间")
            if len(vs) != 1:
                raise _Bad("只改一个量时才能均分")
            even, x = int(even), vs[0]
            points = [{x["name"]: x["low"] + (x["high"] - x["low"]) * i / (even - 1)} for i in range(even)]
        except _Bad as e:
            bad("均分", str(e))

    limits = {}
    for c in out.get("limits") or []:
        k = c.get("kind")
        if k not in LIMITS:
            bad(str(k), "不认识的限制")
            continue
        side, unit, words = LIMITS[k]
        try:
            y = _number(c, statement, unit, need_unit=unit is not None, used=used)
            if k not in kinds:
                raise _Bad("这个算例没有对应的分析步，给不出这个结果")
            near = _around(c["quote"], statement)
            if not _has(words, near):
                raise _Bad(f"引用“{c['quote']}”里没有说到这个结果")
            if _has(OPPOSITE[side], near):
                raise _Bad(f"“{c['quote']}”的方向反了：这一项只能写不超过多少" if side == "max" else f"“{c['quote']}”的方向反了：这一项只能写不低于多少")
            if y <= 0:
                raise _Bad("限制要大于零")
        except _Bad as e:
            bad(k, str(e))
            continue
        limits[k] = y

    mats = []
    known = {m["id"] for m in materials_catalog()}
    for m in out.get("materials") or []:
        if m.get("id") not in known:
            bad(str(m.get("id")), "材料库里没有")
        elif not _in_statement(m.get("quote"), statement):
            bad(m["id"], f"引用“{m.get('quote')}”不在原话里")
        elif m["id"] not in mats:
            mats.append(m["id"])
    if len(mats) == 1:
        mats = []

    goal = None
    if method == "search":
        g = out.get("goal") or {}
        goal = g.get("kind") if g.get("kind") in GOALS else "mass"
        if g.get("quote") and (not _in_statement(g["quote"], statement) or not _has(GOALS[goal], g["quote"])):
            bad("目标", f"引用“{g['quote']}”对不上")
            goal = None
        elif not g.get("quote"):
            notes.append("原话没有说目标，按“重量最轻”找")
            goal = "mass"
        if goal and goal not in kinds:
            bad("目标", "这个算例没有对应的分析步，给不出这个结果")
            goal = None
        if not limits:
            asks.append("自动找至少要一条限制：安全系数、应力或变形不能超过多少？")
    elif not points and not mats:
        if limits or any("low" in x for x in vs):
            bad("方法", "原话没有列出要逐个比较的数值，只给了范围或限制：应当用 search 去找")
        asks.append("要比较哪几个数值？")
    if not vs and not mats:
        asks.append("要改哪个尺寸？")
    left = [float(m.group()) for m in _NUM.finditer(_strip_names(_plain(statement), known, items))]
    left = [x for x in left if not any(math.isclose(x, u, rel_tol=1e-9) for u in used)]
    if left:                                                                              # 原话里有数没用上：不当没看见
        asks.append(f"原话里的 {'、'.join(f'{x:g}' for x in dict.fromkeys(left))} 没有用上，是指什么？")
    cfg = {"variables": vs, "materials": mats, "method": method, "limits": limits,
           **({"goal": goal} if goal else {}), **({"points": points} if method == "table" else {})}
    return {"config": cfg, "notes": notes, "questions": list(dict.fromkeys(asks)), "rejected": rejected}


def _strip_names(text: str, known, items) -> str:
    """材料牌号、量的名称里的数字不算“没用上的数”"""
    names = {_norm(m) for m in known} | {_norm(m).split("-")[0] for m in known} | {_norm(q["name"]) for q in items}
    for n in sorted((n for n in names if re.search(r"\d", n)), key=len, reverse=True):
        # 纯数字的牌号（45、304）后面跟着“钢、号、不锈钢”才算牌号：“45 mm”不是
        text = re.sub(rf"(?<![\d.]){re.escape(n)}(?=\s*(?:钢|号|不锈|steel|stainless))" if n.isdigit() else re.escape(n), " ", text)
    return text


REPAIR = ("\n\n——\n你上一次提交的提议（JSON）：\n{prev}\n\n程序核对时退回了下面几项：\n{why}\n\n"
          "请改正这几项，其余照旧，重新提交完整的提议。引用必须是原话里逐字的一段，数必须是引用里的数。原话确实没给的就不写。")


def draft(statement: str, items: list[dict], kinds: list[str], client, *, model: str = DEFAULT_MODEL) -> dict:
    """起草 → 核对 → 写错的带理由让 AI 改一次。返回 verify 的结果，另带 first（第一次的）、repaired、provider、model"""
    if not statement.strip():
        raise ValueError("先写一句话：想改什么、有什么要求")
    req = build_request(statement, items, kinds, model=model)
    resp = client.complete(req)
    r = verify(resp["tool_input"], statement, items, kinds)
    first, fixed = copy.deepcopy(r), False
    if r["rejected"] or resp.get("invalid_json"):
        why = "\n".join(f"- {x['what']}：{x['reason']}" for x in r["rejected"]) or "- 输出不是合法的 JSON"
        prev = json.dumps(resp["tool_input"], ensure_ascii=False, sort_keys=True)
        resp = client.complete({**req, "user": req["user"] + REPAIR.format(prev=prev, why=why)})
        r, fixed = verify(resp["tool_input"], statement, items, kinds), True
    return {**r, "first": first, "repaired": fixed, "provider": resp.get("provider"), "model": resp.get("model") or model,
            "simulated": bool(resp.get("simulated"))}


# ---------------------------------------------------------------- 评测

def _close(a, b) -> bool:
    return a is not None and b is not None and math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-9)


def score(r: dict, want: dict) -> dict:
    """逐项打分：方法、目标、每个量（原话给了范围的连范围）、每条限制、方案、材料、该问的；多出来的也算错"""
    c = r["config"]
    wrong, n = [], 0

    def item(ok: bool, what: str) -> None:
        nonlocal n
        n += 1
        if not ok:
            wrong.append(what)

    item(c["method"] == want["method"], f"方法 {c['method']}")
    if want["method"] == "search":
        item(c.get("goal") == want["goal"], f"目标 {c.get('goal')}")
    got = {v["name"]: v for v in c["variables"]}
    for name, rng in want.get("variables", {}).items():
        v = got.get(name)
        item(v is not None and (rng is None or (_close(v["low"], rng[0]) and _close(v["high"], rng[1]) and
                                                (len(rng) < 3 or _close(v.get("step"), rng[2])))), f"量 {name}")
    if "any_of" in want:                                                                 # 原话没点名：挑的都要在合理的里面
        item(bool(got) and set(got) <= set(want["any_of"]), f"建议的量 {sorted(got)}")
    else:
        for name in set(got) - set(want.get("variables", {})):
            item(False, f"多了量 {name}")
    for k, y in want.get("limits", {}).items():
        item(_close(c["limits"].get(k), y), f"限制 {k}")
    for k in set(c["limits"]) - set(want.get("limits", {})):
        item(False, f"多了限制 {k}")
    if "points" in want:
        p = c.get("points") or []
        item(len(p) == len(want["points"]) and all(any(set(a) == set(b) and all(_close(a[k], b[k]) for k in b) for a in p) for b in want["points"]), "方案")
    if want.get("materials") or c["materials"]:
        item(set(c["materials"]) == set(want.get("materials", [])), f"材料 {c['materials']}")
    if want.get("ask"):
        item(any(_has(want["ask"], q) for q in r["questions"]), "该问的没问")
    else:
        item(not r["questions"], f"多问了：{'；'.join(r['questions'])}")
    return {"items": n, "errors": len(wrong), "wrong": wrong}


def load_samples(path: Path = SAMPLES) -> tuple[dict, list[dict]]:
    d = json.loads(path.read_text(encoding="utf-8"))
    return d["parts"], d["samples"]


def evaluate(client, *, model: str | None = None, path: Path = SAMPLES) -> dict:
    """门槛（与起草算例相同）：逐项错误率单侧 95 % 上界 ≤ 10 %"""
    model = model or getattr(client, "model", None) or DEFAULT_MODEL
    parts, samples = load_samples(path)
    rows = []
    for s in samples:
        p = parts[s["part"]]
        r = draft(s["statement"], p["items"], p["kinds"], client, model=model)
        rows.append({"id": s["id"], "holdout": bool(s.get("holdout")), **score(r, s["answer"]), "first_errors": score(r["first"], s["answer"])["errors"],
                     "repaired": r["repaired"], "rejected": r["rejected"], "questions": r["questions"]})

    def total(xs, key="errors"):
        n, e = sum(x["items"] for x in xs), sum(x[key] for x in xs)
        return {"samples": len(xs), "items": n, "errors": e, "error_upper_95": upper_bound(e, n) if n else None}

    whole, held = total(rows), total([x for x in rows if x["holdout"]])
    return {**whole, "holdout": held, "first_pass": total(rows, "first_errors"), "repaired": sum(x["repaired"] for x in rows), "rows": rows,
            "passed": whole["error_upper_95"] <= 0.10}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fea_design_draft", description="一句话起草设计方案的评测（细则-F17）")
    e = ap.add_subparsers(dest="cmd", required=True).add_parser("eval")
    mode = e.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path, default=RECORDINGS_DIR)
    mode.add_argument("--record", type=Path, nargs="?", const=RECORDINGS_DIR, default=None)
    mode.add_argument("--live", action="store_true")
    e.add_argument("--provider", choices=("claude", "deepseek"), default=None)
    a = ap.parse_args(argv)
    client = _client(a)
    r = evaluate(client, model=getattr(client, "model", None) or provider_model(a.provider))
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0 if r["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
