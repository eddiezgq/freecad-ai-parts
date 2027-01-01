"""一句话排加载顺序（细则-F24 PR ③）：“先压紧，再横推到 1.5 倍，最后松开” → 分析设置里“分步加载”表的几行。

AI 只提议，程序逐项核对，人在表里看过、点“应用”、再点“计算并核查”才算：
- 每一步都要引用原话；倍数、百分数、力的大小由程序从引用里自己读，对不上就退回；
- 说“加 5 千牛”的，系数由程序按这个工况设好的合力去除，AI 不做除法；这个工况的合力算不出来就追问；
- 系数是这一步结束时的**总量**：前面加上没撤掉的，后面每一步都还在；
- 螺栓预紧在第一步之前就拧好，不占工况；原话里有数没用上就追问。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
from pathlib import Path

from assist.fea_design_draft import _NUM, REPAIR, _Bad, _close, _has, _plain
from assist.fea_draft import DEFAULT_MODEL, _client, _in_statement, provider_model, upper_bound
from ingest.units import UnitError, to_standard

PROMPT_VERSION = "fea-stages/2"
TOOL_NAME = "propose_load_stages"
ROOT = Path(__file__).resolve().parent.parent
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fea_stages"
SAMPLES = ROOT / "tests" / "fixtures" / "fea-stage-draft" / "samples.json"

WORDS = {"三分之一": 1 / 3, "三分之二": 2 / 3, "四分之一": 0.25, "四分之三": 0.75, "一半": 0.5, "半": 0.5, "两倍": 2.0, "三倍": 3.0, "一倍半": 1.5,
         "two thirds": 2 / 3, "two-thirds": 2 / 3, "one third": 1 / 3, "a third": 1 / 3, "three quarters": 0.75, "a quarter": 0.25, "half": 0.5, "halfway": 0.5,
         "twice": 2.0, "double": 2.0, "three times": 3.0}
BACK = ("反", "倒", "往回", "回拉", "相反", "revers", "opposite", "back", "pull")

SYSTEM_PROMPT = """你是机械工程师的助手。工程师已经有一个设好的有限元算例，里面有接触，载荷分成了几个工况。他用一句话说想按什么先后顺序加载、卸载。你把这句话整理成一步一步的提议，程序会逐项核对，工程师看过才计算。

规则：
1. stages：按先后顺序，原话说几步写几步。每步一个短名字 name（用原话的语言），附 quote：原话里说这一步的那一段，逐字。
2. loads：这一步**结束时还在作用**的每个工况写一项，case 用清单里的编号。前面加上、原话没说撤掉的，后面每一步都要继续写。撤掉、松开、卸掉的就不写。
3. how：full 按算例里设好的大小加足（原话没给数）；times 原话给了倍数、百分数或几分之几，value 写原话的数，“一半”写 0.5，“120%”写 120；force 原话给了力的大小，value 和 unit 照抄。继续保持前面某一步的大小时，how、value、unit 照那一步的写，quote 用那一步说数的那一段。原话的力和工况设好的力不一样大是正常的，照抄，程序会换算。同一步里一个工况只写一项。
4. reverse：原话说往反方向推、拉回来时写 true，其余 false。
5. 数只能来自原话，照抄，不换算、不计算、不估计。
6. displacement：算例里有强制位移，而且原话说到推、拉、移动的是这个位移时，写这一步结束时的位移：how 为 full（到设好的位移）、none（还没推、回到原位）、times（原话给了倍数、百分数）。推到以后，原话没说拉回来，后面各步就一直保持，不因为松开夹紧而回去。算例里没有强制位移就写 null。
7. 螺栓预紧由程序在第一步之前拧好。原话把“拧紧螺栓”单独说成一步的，照样写一步，loads 写空表（只看拧紧后的状态）；没单独说的不用加。
8. “松开”“卸掉”“unload”“release”指撤掉外加的载荷，螺栓始终拧着。只说撤一个的，别的保持。
9. questions：只问缺了就没法排的，用原话的语言，一般是空的。原话已经说清楚的、按上面规则能定的（往哪个方向推、力是不是一样大、是不是继续保持、要不要单列拧紧），不要问，也不要请他确认。
10. 原话说到的载荷或动作（加热、转动等）在清单里没有对应的工况，不要硬配，不要跳过，也不要为它写一步：在 questions 里问。"""

_Q = {"type": ["string", "null"]}
TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "stages": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "quote": {"type": "string"},
            "loads": {"type": "array", "items": {"type": "object", "properties": {
                "case": {"type": "string"}, "how": {"enum": ["full", "times", "force"]}, "value": {"type": ["number", "null"]}, "unit": _Q,
                "reverse": {"type": "boolean"}, "quote": {"type": "string"}}, "required": ["case", "how", "value", "unit", "reverse", "quote"]}},
            "displacement": {"type": ["object", "null"], "properties": {
                "how": {"enum": ["full", "none", "times"]}, "value": {"type": ["number", "null"]}, "reverse": {"type": "boolean"}, "quote": {"type": "string"}},
                "required": ["how", "value", "reverse", "quote"]}},
            "required": ["name", "quote", "loads", "displacement"]}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["stages", "questions"],
}


def build_request(statement: str, model_: dict, *, model: str = DEFAULT_MODEL) -> dict:
    """model_：{cases: [{id, name, what, force_n}], displacement: “沿 x 0.2 mm”或 null, bolts: 有没有螺栓}"""
    rows = "\n".join(f"- {c['id']}{'（' + c['name'] + '）' if c.get('name') and c['name'] != c['id'] else ''}：{c.get('what') or '—'}" for c in model_["cases"])
    user = (f"工程师原话：\n{statement.strip()}\n\n工况：\n{rows or '（没有分工况）'}\n强制位移：{model_.get('displacement') or '没有'}\n"
            f"螺栓：{'有，第一步之前拧好' if model_.get('bolts') else '没有'}")
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM_PROMPT + f"\n必须调用一次工具 {TOOL_NAME} 提交提议。", "user": user,
            "tool": {"name": TOOL_NAME, "description": "提交加载顺序提议", "input_schema": TOOL_SCHEMA}}


# ---------------------------------------------------------------- 核对（纯函数）

def factors_in(text: str) -> list[tuple[float, float]]:
    """一段话里的倍数：(原话里的数, 系数)。“1.5 倍”→ (1.5, 1.5)，“30%”→ (30, 0.3)，“一半”→ (0.5, 0.5)，“三成”→ (3, 0.3)"""
    t, out = _plain(text), []
    for w, x in WORDS.items():
        if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])" if w.isascii() else re.escape(w), t):
            out.append((x, x))
            t = t.replace(w, " ")
    for m in re.finditer(r"([一二两三四五六七八九])成", t):
        k = 2 if m[1] == "两" else "一二三四五六七八九".index(m[1]) + 1
        out.append((k, k / 10))
    for m in _NUM.finditer(t):
        x = float(m.group())
        out.append((x, x / 100 if re.match(r"\s*(%|percent)", t[m.end():]) else x))
    return out


def _times(x: dict, statement: str, used: list) -> float:
    q, v = x.get("quote"), x.get("value")
    if not _in_statement(q, statement):
        raise _Bad(f"引用“{q}”不在原话里")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise _Bad("没有数值")
    got = factors_in(q)
    if len(got) == 1 and any(w in _plain(q) for w in WORDS):    # “三分之二”：只有一个数，就按原话读，不管 AI 写成 2 还是 0.67
        used.append(got[0][0])
        return got[0][1]
    hit = next(((a, b) for a, b in got if math.isclose(a, abs(v), rel_tol=1e-3) or math.isclose(b, abs(v), rel_tol=1e-3)
                or math.isclose(100 * b, abs(v), rel_tol=1e-3) and a != b), None)
    if hit is None:
        raise _Bad(f"数值 {v:g} 不在引用“{q}”里")
    used.append(hit[0])
    return hit[1]


def _force(x: dict, case: dict, statement: str, used: list) -> float:
    """原话给了力的大小 → 系数 = 这个力 ÷ 工况里设好的合力"""
    q, v = x.get("quote"), x.get("value")
    if not _in_statement(q, statement):
        raise _Bad(f"引用“{q}”不在原话里")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not any(math.isclose(float(m.group()), abs(v), rel_tol=1e-9) for m in _NUM.finditer(_plain(q))):
        raise _Bad(f"数值 {v} 不在引用“{q}”里")
    unit = (x.get("unit") or "").strip()
    if not unit or unit.casefold() not in _plain(q):
        raise _Bad(f"“{q}”没有写单位")
    try:
        f = abs(to_standard(float(v), {"牛": "N", "牛顿": "N", "千牛": "kN", "公斤": "kgf"}.get(unit, unit), "force_n"))
    except UnitError as e:
        raise _Bad(str(e)) from None
    used.append(abs(float(v)))
    if not case.get("force_n"):
        raise _Bad(f"工况 {case['id']} 的合力算不出来，请改说倍数")
    return f / case["force_n"]


def verify(out, statement: str, model_: dict) -> dict:
    """返回 {stages, notes, questions, rejected}。stages 直接填表：[{id, name, factors, displacement_factor?}]"""
    out = out if isinstance(out, dict) else {}
    cases = {c["id"]: c for c in model_["cases"]}
    stages, rejected, notes, used, same = [], [], [], [], []
    asks = [q.strip() for q in out.get("questions") or [] if isinstance(q, str) and q.strip()]
    for n, s in enumerate(out.get("stages") or [], 1):
        name, bad = str(s.get("name") or "").strip()[:80] or f"第 {n} 步", []
        if not _in_statement(s.get("quote"), statement):
            bad.append(f"引用“{s.get('quote')}”不在原话里")
        fac = {}
        for x in s.get("loads") or []:
            c = cases.get(x.get("case"))
            try:
                if c is None:
                    raise _Bad(f"算例里没有工况 {x.get('case')}")
                if c["id"] in fac:
                    raise _Bad(f"工况 {c['id']} 写了两次")
                if x.get("how") == "full":
                    if not _in_statement(x.get("quote"), statement):
                        raise _Bad(f"引用“{x.get('quote')}”不在原话里")
                    f = 1.0
                else:
                    f = _times(x, statement, used) if x.get("how") == "times" else _force(x, c, statement, used)
                if x.get("reverse"):
                    if not _has(BACK, _plain(str(x.get("quote")) + str(s.get("quote")))):
                        raise _Bad(f"“{x.get('quote')}”没有说反方向")
                    f = -f
                if f:
                    fac[c["id"]] = round(f, 6)
            except _Bad as e:
                bad.append(str(e))
        row = {"name": name, "factors": fac}
        d = s.get("displacement")
        if model_.get("displacement"):
            try:
                if not d or d.get("how") == "none":
                    row["displacement_factor"] = 0.0
                else:
                    if not _in_statement(d.get("quote"), statement):
                        raise _Bad(f"引用“{d.get('quote')}”不在原话里")
                    f = 1.0 if d.get("how") == "full" else _times(d, statement, used)
                    row["displacement_factor"] = round(-f if d.get("reverse") else f, 6)
            except _Bad as e:
                bad.append(str(e))
        rejected += [{"what": f"第 {n} 步（{name}）", "reason": r} for r in bad]
        if not bad and stages and all(stages[-1].get(k) == row.get(k) for k in ("factors", "displacement_factor")):
            same.append(name)                                   # “压住不动”：和前一步一样，不用再算一遍
        elif not bad:
            stages.append({"id": f"p{len(stages) + 1}", **row})
    if same and asks:                                           # 说了要做什么、清单里却没有：缺着这一步的顺序不能填
        stages = []
    elif same:
        notes.append(f"{'、'.join(same)}：和前一步的载荷一样，没有单列")
    if len(stages) == 1 and not rejected and not asks:
        asks.insert(0, "只有一步，用不着分步加载：后面还要加什么、撤什么？")
        stages = []
    elif not stages and not rejected and not asks:
        asks.append("先加什么、再加什么、最后撤什么？")
    idle = [c for c in cases if stages and not any(c in s["factors"] for s in stages)]
    if idle:
        notes.append(f"工况 {'、'.join(idle)} 哪一步都没有加：不对就在表里补上")
    text = _plain(statement)
    for c in sorted(cases, key=len, reverse=True):
        text = re.sub(rf"(?<![a-z\d]){re.escape(_plain(c))}(?![a-z\d])", " ", text)
    text = re.sub(r"第\s*\d+\s*步|step\s*\d+|(?<!\d)\d+\s*[)）、]", " ", text)                       # “第 2 步”“2）”不是数
    left = [float(m.group()) for m in _NUM.finditer(text)]
    left = [x for x in left if not any(math.isclose(x, u, rel_tol=1e-3) for u in used)]
    if left:
        asks.append(f"原话里的 {'、'.join(f'{x:g}' for x in dict.fromkeys(left))} 没有用上，是指什么？")
    if rejected or left or (len(stages) == 1 and asks):
        stages = []                                                                              # 顺序里缺一步就不是原来的意思：整份不填
    return {"stages": stages, "notes": notes, "questions": list(dict.fromkeys(asks)), "rejected": rejected}


def draft(statement: str, model_: dict, client, *, model: str = DEFAULT_MODEL) -> dict:
    """起草 → 核对 → 写错的带理由让 AI 改一次。返回 verify 的结果，另带 first（第一次的）、repaired、provider、model"""
    if not statement.strip():
        raise ValueError("先写一句话：先加什么、再加什么、最后撤什么")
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
    """逐项打分：步数、每一步各工况的系数与强制位移、该问的；多问也算错"""
    wrong, w = [], want.get("stages", [])
    if len(r["stages"]) != len(w):
        wrong.append(f"步数 {len(r['stages'])}")
    for k, (a, b) in enumerate(zip(r["stages"], w), 1):
        if set(a["factors"]) != set(b.get("factors", {})) or not all(_close(a["factors"][c], v) or abs(a["factors"][c] - v) < 1e-3 for c, v in b.get("factors", {}).items()):
            wrong.append(f"第 {k} 步系数 {a['factors']}")
        if a.get("displacement_factor") != b.get("displacement_factor"):
            wrong.append(f"第 {k} 步位移 {a.get('displacement_factor')}")
    wrong += [f"缺第 {k + 1} 步" for k in range(len(r["stages"]), len(w))]
    if want.get("ask"):
        if not any(_has(want["ask"], q) for q in r["questions"]):
            wrong.append("该问的没问")
    elif r["questions"]:
        wrong.append(f"多问了：{'；'.join(r['questions'])}")
    return {"items": 2 + 2 * len(w), "errors": len(wrong), "wrong": wrong}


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
    ap = argparse.ArgumentParser(prog="python -m assist.fea_stage_draft", description="一句话排加载顺序的评测（细则-F24）")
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
