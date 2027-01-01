"""一句话排载荷谱（细则-F25 PR ④）：“每天启停 20 次，每次过载两下到 1.5 倍，要用 10 年” → 疲劳设置里的载荷块表。

AI 只把话拆开，程序逐项核对、做乘法，人在表里看过、点“应用”、再点“计算并核查”才算：
- 每一级载荷的大小、次数都要引用原话，数由程序从引用里自己读，对不上就退回；
- “每次启停过载两下”由程序乘；每天、每周、每年怎么折算写成说明给人看；
- 缺了就没法折算的（每天工作几小时、要用多久）追问，不补；最小值原话没说的按完全卸掉算，写明；
- 原话里有数没用上就追问，整份不填。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
from pathlib import Path

from assist.fea_design_draft import REPAIR, _Bad, _close, _has, _plain
from assist.fea_draft import DEFAULT_MODEL, _client, _in_statement, provider_model, upper_bound
from assist.fea_stage_draft import _force, _times

PROMPT_VERSION = "fea-fatigue/3"
TOOL_NAME = "propose_load_blocks"
ROOT = Path(__file__).resolve().parent.parent
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fea_fatigue"
SAMPLES = ROOT / "tests" / "fixtures" / "fea-fatigue-draft" / "samples.json"

SECONDS = {"second": 1, "minute": 60, "hour": 3600}
UNITS = ("day", "week", "month", "year")
UNIT_ZH = {"day": "天", "week": "周", "month": "月", "year": "年", "life": "整个寿命"}
WORD = {"second": ("秒", "hz", "赫兹", "second", "/s"), "minute": ("分钟", "分", "min", "rpm"), "hour": ("小时", "钟头", "hour", "/h"),
        "shift": ("班", "shift"), "day": ("天", "日", "day", "daily"), "week": ("周", "星期", "礼拜", "week"), "month": ("月", "month"),
        "year": ("年", "year", "annual"), "each": ("每", "each", "every", "per", "次都")}
BOTH = ("正反", "反", "来回", "往复", "交变", "±", "+/-", "倒", "revers", "alternat", "both direction", "back and forth", "opposite", "either direction")
SWING = ("±", "+/-", "上下", "波动", "浮动", "plus or minus", "fluctuat", "vary", "varies")

SYSTEM_PROMPT = """你是机械工程师的助手。工程师已经有一个设好的有限元算例，载荷分成了几个工况。他用一句话说这个零件平时怎么受载、要用多久。你把这句话拆成几级载荷块，程序会逐项核对并做乘法，工程师看过才算疲劳。

规则：
1. blocks：原话说到的每一种反复载荷写一级。name 用原话的语言起短名字，quote 是原话里说这一级的那一段，逐字。case 用清单里的编号；只有一个工况就用它。
2. max、min：这一级循环里载荷的最大和最小，按设好的大小的倍数说。how 有：
   full 加足到设好的大小（原话说启停、满载、加载而没给数）；times 原话给了倍数、百分数、几分之几，value 写原话的数（“1.5 倍”写 1.5，“120%”写 120，“一半”写 0.5）；
   force 原话给了力的大小，value、unit 照抄；none 完全卸掉、停机；opposite 反方向同样大（正反转、来回、±；只用于 min）；
   plus、minus 在满载上下波动时用：“满载上下波动 10%”写 max = plus 10，min = minus 10；unstated 原话没说最小是多少（只用于 min）。
   “过载 20%”“超载 20%”是比设好的大 20%，写 plus 20；“过载到 1.2 倍”写 times 1.2。
3. count：value 照抄原话的次数（“两下”写 2，“100 万次”写 1000000），per 是按什么说的：second、minute、hour、shift（每班）、day、week、month、year、total（一共多少次）、each（每发生一次别的那一级，就有几次；of 写那一级在 blocks 里的序号，从 1 数起；“每次启动都超载”就是每次 1 次）。
   every：“每两天一次”写 value 1、per day、every 2；“每 10 分钟一次”写 value 1、per minute、every 10；平常写 1。“5 Hz”写 value 5、per second；“每分钟 30 转”按每转一次写 value 30、per minute。
4. life：要用多久，value 照抄，unit 是 day、week、month、year。原话只说了总次数就写 null。
5. work：原话说到每天工作几小时、每班几小时、每天几班、每周几天、每年多少天时照抄，没说写 null。“两班倒，每班 8 小时”写 hours_per_shift 8、shifts_per_day 2，不要自己乘。
6. 所有的数只能来自原话，照抄，不换算、不相乘、不估计。每个数附 quote：原话里逐字的一段，要包含这个数和它的单位。
7. questions：每条写 text（用原话的语言）和 about（问的是什么）：count 某一级没说次数，load 载荷没有对应的工况，life 没说用多久，hours 没说每天工作几小时，shifts 没说每天几班，other 别的没法算的，min 最小值，calendar 工作日历，confirm 只是请他确认。缺了就没法算的才问：每秒、每分钟、每小时的次数却没说每天工作多久；每班的次数却没说每天几班；既没说用多久、也没说总次数；某一级没说次数（“偶尔”“经常”）。原话说清楚的不要问，不要请他确认。没说最小值的不要问，也不要猜成回到满载，写 unstated。次数已经按天、周、月、年说的，没说工作日历也不要问：程序按每天都用算，并写给工程师看。
8. 原话说到的载荷在清单里没有对应的工况，不要硬配：在 questions 里问。温度、腐蚀、表面状态、安全系数这类没有地方填的，也在 questions 里说。"""

_N, _S = {"type": ["number", "null"]}, {"type": ["string", "null"]}


def _level(hows):
    return {"type": "object", "properties": {"how": {"enum": hows}, "value": _N, "unit": _S, "quote": {"type": "string"}}, "required": ["how", "value", "unit", "quote"]}


_QTY = {"type": ["object", "null"], "properties": {"value": {"type": "number"}, "quote": {"type": "string"}}, "required": ["value", "quote"]}
TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "blocks": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "quote": {"type": "string"}, "case": {"type": "string"},
            "max": _level(["full", "times", "force", "plus"]), "min": _level(["none", "times", "force", "opposite", "minus", "unstated"]),
            "count": {"type": "object", "properties": {
                "value": {"type": "number"}, "per": {"enum": ["second", "minute", "hour", "shift", "day", "week", "month", "year", "total", "each"]},
                "every": _N, "of": {"type": ["integer", "null"]}, "quote": {"type": "string"}}, "required": ["value", "per", "every", "of", "quote"]}},
            "required": ["name", "quote", "case", "max", "min", "count"]}},
        "life": {"type": ["object", "null"], "properties": {"value": {"type": "number"}, "unit": {"enum": list(UNITS)}, "quote": {"type": "string"}},
                 "required": ["value", "unit", "quote"]},
        "work": {"type": "object", "properties": {"hours_per_day": _QTY, "hours_per_shift": _QTY, "shifts_per_day": _QTY, "days_per_week": _QTY, "days_per_year": _QTY},
                 "required": ["hours_per_day", "hours_per_shift", "shifts_per_day", "days_per_week", "days_per_year"]},
        "questions": {"type": "array", "items": {"type": "object", "properties": {
            "about": {"enum": ["count", "load", "life", "hours", "shifts", "other", "min", "calendar", "confirm"]}, "text": {"type": "string"}}, "required": ["about", "text"]}},
    },
    "required": ["blocks", "life", "work", "questions"],
}


def build_request(statement: str, model_: dict, *, model: str = DEFAULT_MODEL) -> dict:
    """model_：{cases: [{id, name, what, force_n}]}（与分步加载起草用同一份说明）"""
    rows = "\n".join(f"- {c['id']}{'（' + c['name'] + '）' if c.get('name') and c['name'] != c['id'] else ''}：{c.get('what') or '—'}" for c in model_["cases"])
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM_PROMPT + f"\n必须调用一次工具 {TOOL_NAME} 提交提议。",
            "user": f"工程师原话：\n{statement.strip()}\n\n工况：\n{rows or '（没有分工况）'}",
            "tool": {"name": TOOL_NAME, "description": "提交载荷块提议", "input_schema": TOOL_SCHEMA}}


# ---------------------------------------------------------------- 读数（纯函数）

_ZH = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"两": 2, "〇": 0}
_UNIT = {"十": 10, "百": 100, "千": 1000}
_BIG = {"万": 1e4, "亿": 1e8, "百万": 1e6, "千万": 1e7, "million": 1e6, "thousand": 1e3, "billion": 1e9}
_EN = {w: i for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"])} | {
    "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "hundred": 100, "once": 1, "twice": 2, "a couple of": 2, "a dozen": 12}
_ARABIC = re.compile(r"(?<![\d.a-z_])(\d+(?:\.\d+)?)(?:\s*(?:e|(?:×|x|\*)\s*10\s*\^?)\s*(\d+))?\s*(百万|千万|万|亿|million\b|thousand\b|billion\b)?")


def _clean(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", _plain(text))


def zh_number(s: str) -> float | None:
    """中文数字：二十、两百五十、一万二千、三千万；写法不合规矩的给 None"""
    total, part, d = 0.0, 0.0, None
    for c in s:
        if c in _ZH:
            d = _ZH[c] if d in (None, 0) else d * 10 + _ZH[c]
        elif c in _UNIT:
            part += (1 if d is None else d) * _UNIT[c]
            d = None
        elif c in "万亿":
            total = (total + part + (d or 0) or 1) * _BIG[c]
            part, d = 0.0, None
        else:
            return None
    return total + part + (d or 0) if s else None


def numbers_in(text: str) -> list[tuple[float, float]]:
    """一段话里的数：(阿拉伯数字本身或 nan, 值)。“100 万次”→ (100, 1e6)，“二十次”→ (nan, 20)，“2e5”→ (2, 2e5)"""
    t, out = _clean(text), []
    for m in _ARABIC.finditer(t):
        out.append((float(m[1]), float(m[1]) * 10 ** int(m[2] or 0) * _BIG.get(m[3], 1)))
    for m in re.finditer(r"[零〇一二两三四五六七八九十百千万亿]+", re.sub(r"\d+(?:\.\d+)?\s*[百千]?[万亿]?", " ", t)):
        if (v := zh_number(m.group())) is not None and m.group() not in "万亿":
            out.append((math.nan, v))
    return out + [(math.nan, float(v)) for w, v in _EN.items() if re.search(rf"(?<![a-z]){w}(?![a-z])", t)]


def _number(x, statement: str, used: list, words=()) -> float:
    """核对一个数：引用在原话里、数在引用里、引用里有该有的单位词"""
    q, v = (x or {}).get("quote"), (x or {}).get("value")
    if not _in_statement(q, statement):
        raise _Bad(f"引用“{q}”不在原话里")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        raise _Bad("没有数值")
    if v == 1 and words is WORD["each"] and _has(words, _plain(q)):
        return 1.0                                             # “每次启动都超载”：一次对一次，不用写数
    hit = next(((a, b) for a, b in numbers_in(q) if math.isclose(b, v, rel_tol=1e-9)), None)
    if hit is None:
        raise _Bad(f"数值 {v:g} 不在引用“{q}”里")
    if words and not _has(words, _plain(q)):
        raise _Bad(f"引用“{q}”里没有说按什么计")
    used.append(hit[0])
    return float(hit[1])


def _factor(x: dict, case: dict, statement: str, used: list, top: float | None = None) -> float | None:
    """一级载荷的最大或最小 → 系数；原话没说最小 → None。top：这一级的最大（只有算最小时给）"""
    how = (x or {}).get("how")
    if how == "unstated":
        return None
    if not _in_statement(x.get("quote"), statement):
        raise _Bad(f"引用“{x.get('quote')}”不在原话里")
    if how == "full":                                          # “100% load”“1 倍”：这个数就是满载，算用上了
        used += [float(m.group(1)) for m in re.finditer(r"(?<![\d.])(100|1(?:\.0+)?)\s*(?:%|percent|倍|times)", _plain(x["quote"]))]
        return 1.0
    if how == "none":
        return 0.0
    if how == "opposite":
        if not _has(BOTH, _plain(x["quote"])):
            raise _Bad(f"“{x['quote']}”没有说反方向")
        return -top
    if how == "times":
        return _times(x, statement, used)
    if how == "force":
        return _force(x, case, statement, used)
    d = _times(x, statement, used)
    if how == "minus" and not _has(SWING, _plain(x["quote"])):
        raise _Bad(f"“{x['quote']}”没有说上下波动")
    return 1 + d if how == "plus" else 1 - d


# ---------------------------------------------------------------- 折算（纯函数）

def calendar(work: dict) -> tuple[dict, list[str]]:
    """每天几小时、一周几天、一年几天、一年几周；返回 (折算, 说明)。没说工作日历的按每天都用"""
    h, w, y = (work.get(k) for k in ("hours_per_day", "days_per_week", "days_per_year"))
    hs, sh = work.get("hours_per_shift"), work.get("shifts_per_day")
    if h is None and hs:
        h = hs * (sh or 1)                                     # 说了每班几小时、没说几班：按一班
    notes = []
    if y:
        notes.append(f"一年按 {y:g} 天算")
    elif w:
        y = 52 * w
        notes.append(f"一年按 52 周 × {w:g} 天 = {y:g} 天算")
    weeks = 52.0 if (w or work.get("days_per_year")) else 365 / 7
    y = y or 365.0
    return {"hours": h, "shifts": sh, "week": w or y / weeks, "year": y, "weeks": weeks, "stated": bool(notes)}, notes


def per(unit: str, big: str, c: dict) -> float:
    """一个 big 里有几个 unit（天、周、月、年）"""
    year = {"day": c["year"], "week": c["weeks"], "month": 12.0, "year": 1.0}
    return year[unit] / year[big]


def schedule(rates: list[dict], life: tuple[float, str] | None, c: dict) -> tuple[str, list[float], float]:
    """各级次数折成“一遍”：取能让每一级都不少于 1 次的最短周期（天、周、月、年），再不行就把整个寿命当一遍。
    rates：[{value, per, every}]，per 为 second～year、shift 或 total。返回 (一遍是多久, 每遍各几次, 要重复几遍)"""
    daily = []
    for r in rates:
        n = r["value"] / r["every"]
        if r["per"] in SECONDS:
            if not c["hours"]:
                raise _Bad("原话按每秒、每分钟或每小时说次数，没说每天工作几小时")
            n *= 3600 * c["hours"] / SECONDS[r["per"]]
        if r["per"] == "shift":
            if not c["shifts"]:
                raise _Bad("原话按每班说次数，没说每天几班")
            n *= c["shifts"]
        daily.append((n, "day" if r["per"] in SECONDS or r["per"] == "shift" else r["per"]))
    if not any(u == "total" for _n, u in daily):
        if life is None:
            raise _Bad("没有说要用多久")
        start = max(UNITS.index(u) for _n, u in daily)
        for big in UNITS[start:]:
            n = [v * per(u, big, c) for v, u in daily]
            rep = life[0] * per(big, life[1], c)
            if min(n) >= 1 - 1e-9 and rep >= 1 - 1e-9:
                return big, n, rep
    if life is None and any(u != "total" for _n, u in daily):
        raise _Bad("有的载荷说了总次数，有的按时间说，没有说要用多久")
    return "life", [v if u == "total" else v * life[0] * per(u, life[1], c) for v, u in daily], 1.0


# ---------------------------------------------------------------- 核对

def verify(out, statement: str, model_: dict) -> dict:
    """返回 {blocks, repeats, unit, notes, questions, rejected}。blocks：[{case, name, max, min, cycles}]"""
    out = out if isinstance(out, dict) else {}
    cases = {c["id"]: c for c in model_["cases"]}
    said = [(q.get("about"), q["text"].strip()) for q in out.get("questions") or [] if isinstance(q, dict) and isinstance(q.get("text"), str) and q["text"].strip()]
    # 缺没缺由程序自己查：最小值、日历有写明的算法，只是请人确认的不挡路；用多久、几小时、几班，下面折算时真缺了会问
    asks = [t for a, t in said if a not in ("min", "calendar", "confirm", "life", "hours", "shifts")]
    hints = [t for a, t in said if a in ("min", "calendar", "confirm")]
    used, rejected, blocks, rates, notes = [], [], [], [], []
    raw = [b for b in out.get("blocks") or [] if isinstance(b, dict)]
    for n, b in enumerate(raw, 1):
        name = str(b.get("name") or "").strip()[:80] or f"第 {n} 级"
        try:
            if not _in_statement(b.get("quote"), statement):
                raise _Bad(f"引用“{b.get('quote')}”不在原话里")
            case = cases.get(b.get("case"))
            if case is None:
                raise _Bad(f"算例里没有工况 {b.get('case')}")
            top = _factor(b.get("max"), case, statement, used)
            if top is None:
                raise _Bad("没有说最大是多少")
            low = _factor(b.get("min"), case, statement, used, top)
            if low is None:
                low = 0.0
                notes.append(f"{name}：原话没说最小是多少，按完全卸掉算（偏保守）")
            if not top > low:
                raise _Bad(f"最大 {top:g} 倍不大于最小 {low:g} 倍")
            c = b.get("count") or {}
            v = _number(c, statement, used, () if c.get("per") == "total" else WORD.get(c.get("per"), ("\0",)))
            every = 1.0
            if c.get("every") not in (None, 0, 1):
                every = _number({"value": c["every"], "quote": c.get("quote")}, statement, used)
            r = {"value": v, "per": c.get("per"), "every": every, "of": c.get("of")}
            if r["per"] == "each" and not (isinstance(r["of"], int) and 1 <= r["of"] <= len(raw) and r["of"] != n):
                raise _Bad("“每次”指的是哪一级没有说清")
            blocks.append({"case": case["id"], "name": name, "max": round(top, 6), "min": round(low, 6)})
            rates.append(r)
        except _Bad as e:
            rejected.append({"what": f"第 {n} 级（{name}）", "reason": str(e)})
    life, work = None, {}
    try:
        if out.get("life"):
            u = out["life"].get("unit")
            life = (_number(out["life"], statement, used, WORD.get(u, ("\0",))), u)
    except _Bad as e:
        rejected.append({"what": "要用多久", "reason": str(e)})
    for k, t, w in (("hours_per_day", "每天工作几小时", WORD["hour"]), ("hours_per_shift", "每班几小时", WORD["hour"]), ("shifts_per_day", "每天几班", WORD["shift"]), ("days_per_week", "每周几天", WORD["day"]), ("days_per_year", "每年多少天", WORD["day"])):
        x = (out.get("work") or {}).get(k)
        if not x:
            continue
        try:
            work[k] = _number(x, statement, used, w)
            if work[k] > {"hours_per_day": 24, "hours_per_shift": 24, "shifts_per_day": 6, "days_per_week": 7, "days_per_year": 366}[k]:
                raise _Bad(f"{work[k]:g} 太大")
        except _Bad as e:
            rejected.append({"what": t, "reason": str(e)})
    if len({b["case"] for b in blocks}) > 1:
        asks.append("几级载荷用了不同的工况：载荷块只能乘在一个工况上。先后发生的请分开算；同时作用的请导入逐点历程")
    unit, repeats = None, None
    if blocks and not rejected and len(blocks) == len(raw):
        try:
            for _ in rates:                                     # “每次启停过载两下”：换成那一级的次数 × 2；几层嵌套就做几遍
                for r in rates:
                    if r["per"] == "each" and rates[r["of"] - 1]["per"] != "each":
                        p = rates[r["of"] - 1]
                        notes.append(f"{blocks[rates.index(r)]['name']}：每次{blocks[r['of'] - 1]['name']}有 {r['value'] / r['every']:g} 次，次数跟着它乘")
                        r.update(value=p["value"] * r["value"], per=p["per"], every=p["every"] * r["every"])
            if any(r["per"] == "each" for r in rates):
                raise _Bad("“每次”互相指来指去，数不出次数")
            cal, more = calendar(work)
            unit, n, repeats = schedule(rates, life, cal)
            for b, v in zip(blocks, n, strict=True):
                b["cycles"] = float(f"{v:.10g}")
            repeats = float(f"{repeats:.10g}")
            if unit == "life":
                notes.append("一遍 = 整个寿命，重复 1 遍")
            else:
                u = {"day": "天", "week": "周", "month": "个月", "year": "年"}
                notes += more
                notes.append(f"一遍的长度：1 {u[unit]}；要用 {life[0]:g} {u[life[1]]}，共 {repeats:g} 遍" + ("（一年按 365 天算）" if not cal["stated"] and unit in ("day", "week") and life[1] != unit else ""))
        except _Bad as e:
            asks.append({"没有说要用多久": "这个零件要用多久（几年或总共多少次）？", "原话按每秒、每分钟或每小时说次数，没说每天工作几小时": "每天工作几个小时？", "原话按每班说次数，没说每天几班": "每天几班？"}.get(str(e), str(e)))
            blocks = []
    if not raw and not asks:
        asks.append("载荷大概怎么变、每天几次、要用多久？")
    text = re.sub(r"第\s*\d+\s*[步级]", " ", _clean(statement))
    for c in sorted(cases, key=len, reverse=True):
        text = re.sub(rf"(?<![a-z\d]){re.escape(_plain(c))}(?![a-z\d])", " ", text)
    left = [float(m[1]) for m in _ARABIC.finditer(text)]
    left = [x for x in left if not any(math.isclose(x, u, rel_tol=1e-3) for u in used if not math.isnan(u))]
    if left:
        asks.append(f"原话里的 {'、'.join(f'{x:g}' for x in dict.fromkeys(left))} 没有用上，是指什么？")
    if rejected or asks:                                        # 缺一样，寿命就不是原来的意思：整份不填
        blocks = []
    if not blocks:
        unit, repeats, notes = None, None, []
    else:
        notes += [f"AI 提醒：{t}" for t in hints]
    return {"blocks": blocks, "repeats": repeats, "unit": unit, "notes": list(dict.fromkeys(notes)), "questions": list(dict.fromkeys(asks)), "rejected": rejected}


def draft(statement: str, model_: dict, client, *, model: str = DEFAULT_MODEL) -> dict:
    """起草 → 核对 → 写错的带理由让 AI 改一次"""
    if not statement.strip():
        raise ValueError("先写一句话：平时怎么受载、每天几次、要用多久")
    req = build_request(statement, model_, model=model)
    resp = client.complete(req)
    r = verify(resp["tool_input"], statement, model_)
    first, fixed = copy.deepcopy(r), False
    if r["rejected"] or resp.get("invalid_json"):
        why = "\n".join(f"- {x['what']}：{x['reason']}" for x in r["rejected"]) or "- 输出不是合法的 JSON"
        prev = json.dumps(resp["tool_input"], ensure_ascii=False, sort_keys=True)
        resp = client.complete({**req, "user": req["user"] + REPAIR.format(prev=prev, why=why)})
        r, fixed = verify(resp["tool_input"], statement, model_), True
    return {**r, "first": first, "repaired": fixed, "provider": resp.get("provider"), "model": resp.get("model") or model, "simulated": bool(resp.get("simulated"))}


# ---------------------------------------------------------------- 评测

def score(r: dict, want: dict) -> dict:
    """逐项打分：级数、每一级的工况、最大、最小、整个寿命里的总次数，该问的；多问也算错。
    比总次数（每遍次数 × 遍数），不比一遍取多长：那是程序定的"""
    wrong, w = [], want.get("blocks", [])
    got = sorted(r["blocks"], key=lambda b: (b["max"], b["min"], b["cycles"]))
    w = sorted(w, key=lambda b: (b["max"], b["min"], b["total"]))
    if len(got) != len(w):
        wrong.append(f"级数 {len(got)}")
    for a, b in zip(got, w, strict=False):
        if a["case"] != b["case"]:
            wrong.append(f"工况 {a['case']}")
        if not (_close(a["max"], b["max"]) or abs(a["max"] - b["max"]) < 1e-3) or abs(a["min"] - b["min"]) > 1e-3:
            wrong.append(f"大小 {a['min']}～{a['max']}")
        if not math.isclose(a["cycles"] * r["repeats"], b["total"], rel_tol=1e-3):
            wrong.append(f"总次数 {a['cycles'] * r['repeats']:g}")
    wrong += ["缺一级"] * 3 * max(0, len(w) - len(got))
    if want.get("ask"):
        if not any(_has(want["ask"], q) for q in r["questions"]):
            wrong.append("该问的没问")
    elif r["questions"]:
        wrong.append(f"多问了：{'；'.join(r['questions'])}")
    return {"items": 2 + 3 * len(w), "errors": min(len(wrong), 2 + 3 * len(w)), "wrong": wrong}


def load_samples(path: Path = SAMPLES) -> tuple[dict, list[dict]]:
    d = json.loads(path.read_text(encoding="utf-8"))
    return d["models"], d["samples"]


def evaluate(client, *, model: str | None = None, path: Path = SAMPLES) -> dict:
    """门槛（与起草算例相同）：逐项错误率单侧 95 % 上界 ≤ 10 %"""
    model = model or getattr(client, "model", None) or DEFAULT_MODEL
    models, samples = load_samples(path)
    rows = []
    for s in samples:
        r = draft(s["statement"], models[s["model"]], client, model=model)
        rows.append({"id": s["id"], "holdout": bool(s.get("holdout")), **score(r, s["answer"]), "first_errors": score(r["first"], s["answer"])["errors"],
                     "repaired": r["repaired"], "rejected": r["rejected"], "questions": r["questions"]})

    def total(xs, key="errors"):
        n, e = sum(x["items"] for x in xs), sum(x[key] for x in xs)
        return {"samples": len(xs), "items": n, "errors": e, "error_upper_95": upper_bound(e, n) if n else None}

    whole = total(rows)
    return {**whole, "holdout": total([x for x in rows if x["holdout"]]), "first_pass": total(rows, "first_errors"), "repaired": sum(x["repaired"] for x in rows),
            "rows": rows, "passed": whole["error_upper_95"] <= 0.10}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fea_fatigue_draft", description="一句话排载荷谱的评测（细则-F25）")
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
