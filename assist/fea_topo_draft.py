"""一句话起草拓扑优化（细则-F21 PR 4）：“减重一半，只能从上面铣” → 面板里各栏。

AI 只提议，程序逐项核对，人在面板里看过、点“开始算”才算：
- 每一项都要引用原话；数由程序从引用里自己读，与 AI 报的对不上就退回；“减重 30 %”换成“留 70 %”由程序算；
- 加工方向、对称方向要在引用里有对应的方向词，没说方向就追问，不猜；
- 只要求安全系数、没说减多少的，就是“按安全系数找最轻”（细则-F23）；两样都说了，按说的用料算，安全系数算完看复核；
- 应力、频率之类的限制优化时管不了，明说，算完看复核；原话里有数没用上就追问。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
from pathlib import Path

from assist.fea_design_draft import _NUM, REPAIR, _around, _Bad, _close, _has, _number, _plain
from assist.fea_draft import DEFAULT_MODEL, _client, _in_statement, provider_model, upper_bound

PROMPT_VERSION = "fea-topology/2"
TOOL_NAME = "propose_topology_optimization"
ROOT = Path(__file__).resolve().parent.parent
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fea_topology"
SAMPLES = ROOT / "tests" / "fixtures" / "fea-topology-draft" / "samples.json"

REMOVED = ("减", "去掉", "轻", "省", "砍", "remove", "reduc", "lighter", "less", "cut", "save", "saving", "shed", "take off", "drop", "lose")
KEPT = ("留", "剩", "用料", "keep", "kept", "retain", "remain", "left", "leave", "of the material", "of the original")
WORDS = {"三分之一": 100 / 3, "三分之二": 200 / 3, "四分之一": 25, "四分之三": 75, "五分之一": 20, "五分之二": 40, "五分之三": 60, "五分之四": 80, "一半": 50,
         "two thirds": 200 / 3, "two-thirds": 200 / 3, "one third": 100 / 3, "one-third": 100 / 3, "a third": 100 / 3,
         "three quarters": 75, "three-quarters": 75, "a quarter": 25, "one quarter": 25, "half": 50}
TENTHS = {c: 10 * (i + 1) for i, c in enumerate("一二三四五六七八九")} | {"两": 20}
SIDE = {"+x": ("右", "right"), "-x": ("左", "left"), "+y": ("后", "back", "rear", "behind"), "-y": ("前", "正面", "front"),
        "+z": ("上", "顶", "top", "above"), "-z": ("下", "底", "bottom", "below", "underneath")}
AXIS = {"x": ("左右", "左", "右", "left", "right"), "y": ("前后", "前", "后", "front", "back"), "z": ("上下", "上", "下", "竖", "高度", "top", "bottom", "vertical", "up")}
SIDE_NAME = {"+x": "右", "-x": "左", "+y": "后", "-y": "前", "+z": "上", "-z": "下"}
WAYS = ("printed", "one_side", "two_sides", "uniform")
WAY_WORDS = {"printed": ("打印", "增材", "print", "additive"),
             "one_side": ("铣", "加工", "刀", "单面", "一面", "一侧", "mill", "machin", "tool", "one side", "side"),
             "two_sides": ("两面", "双面", "两侧", "正反", "两半", "模", "铸", "压铸", "注塑", "both", "two", "mold", "mould", "cast"),
             "uniform": ("等截面", "截面", "板", "切割", "型材", "挤", "拉伸", "线切割", "激光", "水刀", "uniform", "section", "plate", "extru", "waterjet", "laser", "cut", "profile")}

SYSTEM_PROMPT = """你是机械工程师的助手。工程师已经有一个设好的有限元算例，现在用一句话说想怎样做拓扑优化（去掉多余的材料）。你把这句话整理成一份提议，程序会逐项核对，工程师看过才计算。

规则：
1. 每一项都附 quote：原话里逐字的一段。数只能来自原话，照抄，不换算、不计算、不估计。原话没说的写 null 或空表，不要补。
2. amounts：留多少或去掉多少材料，原话每说一个数写一项。kind：说减重、去掉、轻多少的是 removed；说留下、剩下多少的是 kept。percent 写原话的百分数；“一半”写 50，“三成”写 30，“三分之一”写 33.3。不要把“减重 30 %”换成 70。quote 要同时包含这个数和说明是减还是留的词；几个数共用一个词时，各项引用同一段。
3. min_wall：最薄的壁、最细的筋至少多厚。keep_depth：受力面、安装面、孔周围往里保留多厚。两样不要混。unit 照原话写，没写单位就写 null。
4. making：printed 3D 打印；one_side 只能从一面加工；two_sides 从相反的两面加工，或两半模、铸造；uniform 等截面（板件切割、型材）。原话没说怎么做就写 null。direction：one_side 写刀具从哪一侧进来（+x 右、-x 左、+y 后、-y 前、+z 上、-z 下）；two_sides、uniform 只写轴 x、y 或 z；printed 写 null。原话没说方向就写 null，不要猜。quote 要包含方向词。
5. symmetry：原话要求形状对称才写。左右对称 x，前后对称 y，上下对称 z。
6. weights：原话说了各工况的权重数值才写，case 用清单里的编号。
7. safety：原话对安全系数的要求，value 照抄。move：原话说最大位移、变形不超过多少，value 和 unit 照抄。没说就写 null。这两样写了就不要再写进 beyond。
   beyond：对应力、频率、疲劳、温度、重量公斤数的要求，拓扑优化本身管不了，把那一段原话写进来。
8. keep_faces：原话要求另外保留某些面、孔、边时，把那一段写进来（要工程师自己在图上选）。受力面、约束面本来就保留，不用写。
9. questions：缺了就没法做的才问，一句话一个问题，用原话的语言。没说留多少也没说安全系数、说了单面加工却没说方向，都要问。只说了安全系数、越轻越好的，不要问留多少。原话说清楚了就不要问；最小壁厚、怎么加工没说不用问。"""

_Q = {"type": ["string", "null"]}
_LENGTH = {"type": ["object", "null"], "properties": {"value": {"type": "number"}, "unit": _Q, "quote": {"type": "string"}}, "required": ["value", "unit", "quote"]}
_QUOTES = {"type": "array", "items": {"type": "string"}}
TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "amounts": {"type": "array", "items": {"type": "object", "properties": {
            "kind": {"enum": ["kept", "removed"]}, "percent": {"type": "number"}, "quote": {"type": "string"}}, "required": ["kind", "percent", "quote"]}},
        "min_wall": _LENGTH,
        "keep_depth": _LENGTH,
        "making": {"type": ["object", "null"], "properties": {"way": {"enum": list(WAYS)}, "direction": {"enum": [*SIDE, *AXIS, None]}, "quote": {"type": "string"}},
                   "required": ["way", "direction", "quote"]},
        "symmetry": {"type": "array", "items": {"type": "object", "properties": {"axis": {"enum": list(AXIS)}, "quote": {"type": "string"}}, "required": ["axis", "quote"]}},
        "weights": {"type": "array", "items": {"type": "object", "properties": {"case": {"type": "string"}, "value": {"type": "number"}, "quote": {"type": "string"}},
                                               "required": ["case", "value", "quote"]}},
        "safety": {"type": ["object", "null"], "properties": {"value": {"type": "number"}, "quote": {"type": "string"}}, "required": ["value", "quote"]},
        "move": _LENGTH,
        "beyond": _QUOTES,
        "keep_faces": _QUOTES,
        "questions": _QUOTES,
    },
    "required": ["amounts", "min_wall", "keep_depth", "making", "symmetry", "weights", "safety", "move", "beyond", "keep_faces", "questions"],
}


def build_request(statement: str, part: dict, *, model: str = DEFAULT_MODEL) -> dict:
    """part：{size: [长, 宽, 高]（mm，沿 x、y、z）, cases: [工况编号]}"""
    size = " × ".join(f"{x:g}" for x in part["size"])
    user = f"工程师原话：\n{statement.strip()}\n\n零件外形：{size} mm（沿 x、y、z）\n工况：{'、'.join(part['cases']) or '只有一个'}"
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM_PROMPT + f"\n必须调用一次工具 {TOOL_NAME} 提交提议。", "user": user,
            "tool": {"name": TOOL_NAME, "description": "提交拓扑优化提议", "input_schema": TOOL_SCHEMA}}


# ---------------------------------------------------------------- 核对（纯函数）

def amounts_in(text: str) -> list[float]:
    """一段话里的百分数：35 %、35、三成、三成五、一半、三分之一、two thirds"""
    t = _plain(text)
    out = []
    for w, x in WORDS.items():                                     # 长的写在前面，“三分之一”不会先被别的吃掉
        if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])" if w.isascii() else re.escape(w), t):
            out.append(x)
            t = t.replace(w, " ")
    for m in re.finditer(r"([一二两三四五六七八九])成([一二三四五六七八九]|半)?", t):
        out.append(TENTHS[m[1]] + (0 if not m[2] else 5 if m[2] == "半" else TENTHS[m[2]] / 10))
    return out + [float(m.group()) for m in _NUM.finditer(t)]


def _amount(a: dict, statement: str, used: list) -> float:
    """留下的百分数。减还是留由引用（连同前后半句）里的词决定，与 AI 说的不一致就退回"""
    q, x = a.get("quote"), a.get("percent")
    if not _in_statement(q, statement):
        raise _Bad(f"引用“{q}”不在原话里")
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise _Bad("没有数值")
    hit = next((y for y in amounts_in(q) if abs(y - x) < 0.5), None)
    if hit is None:
        raise _Bad(f"数值 {x:g} 不在引用“{q}”里")
    near = q if _has(REMOVED + KEPT, q) else _around(q, statement)
    less, kept = _has(REMOVED, near), _has(KEPT, near)
    if not less and not kept:
        raise _Bad(f"“{q}”没有说是减掉还是留下")
    if less != kept and (a.get("kind") == "removed") != less:
        raise _Bad(f"“{q}”说的是减掉多少，不是留下多少" if less else f"“{q}”说的是留下多少，不是减掉多少")
    used.append(hit)
    y = 100 - hit if a.get("kind") == "removed" else hit
    if not 5 <= y <= 95:
        raise _Bad(f"留下 {y:g} % 不在 5 到 95 之间")
    return round(y, 1)


def _axis_said(axis: str, text: str) -> bool:
    return _has(AXIS[axis], text) or bool(re.search(rf"(?<![a-z]){axis}(?![a-z])", _plain(text)))


def _side_said(side: str, text: str) -> bool:
    return _has(SIDE[side], text) or bool(re.search(rf"(?<![a-z]){re.escape(side)}(?![a-z])", _plain(text)))


def verify(out, statement: str, part: dict) -> dict:
    """返回 {config, notes, questions, rejected}。config 直接填面板：ratios（留下的百分数）、min_size、depth（mm）、making、symmetry、weights、safety、move（mm）；原话没说的不写"""
    out = out if isinstance(out, dict) else {}
    cfg: dict = {"ratios": [], "symmetry": [], "weights": {}}
    rejected, notes, used = [], [], []
    asks = [q.strip() for q in out.get("questions") or [] if isinstance(q, str) and q.strip()]

    def bad(what: str, why) -> None:
        rejected.append({"what": what, "reason": str(why)})

    for a in out.get("amounts") or []:
        try:
            y = _amount(a, statement, used)
        except _Bad as e:
            bad("留下的材料", e)
            continue
        if y not in cfg["ratios"]:
            cfg["ratios"].append(y)
    cfg["ratios"].sort(reverse=True)
    if len(cfg["ratios"]) > 4:
        bad("留下的材料", "一次最多比较 4 个用料比")
        cfg["ratios"] = cfg["ratios"][:4]
    for key, field, what in (("min_wall", "min_size", "最小壁厚"), ("keep_depth", "depth", "保留厚度")):
        if out.get(key) is None:
            continue
        try:
            y = _number(out[key], statement, "mm", need_unit=False, used=used)
            if not 0 < y < min(part["size"]):
                raise _Bad(f"{y:g} mm 不在 0 到零件最薄方向的尺寸 {min(part['size']):g} mm 之间")
            cfg[field] = y
        except _Bad as e:
            bad(what, e)

    m = out.get("making")
    if m:
        q, way, d = m.get("quote"), m.get("way"), m.get("direction")
        try:
            if way not in WAYS or not _in_statement(q, statement):
                raise _Bad(f"引用“{q}”不在原话里")
            if not _has(WAY_WORDS[way], q):
                raise _Bad(f"引用“{q}”里没有说到这种做法")
            if way == "printed":
                cfg["making"] = ""
            elif not d:
                asks.append("刀具从哪一侧进来：上、下、左、右、前还是后？" if way == "one_side" else "沿哪个方向：左右（x）、前后（y）还是上下（z）？")
            elif way == "one_side":
                if d not in SIDE:
                    raise _Bad("单面加工要写刀具从哪一侧进来")
                if not _side_said(d, q):
                    raise _Bad(f"引用“{q}”里没有说到{SIDE_NAME[d]}面")
                cfg["making"] = f"one{d}"
                notes.append(f"刀具从{SIDE_NAME[d]}面进来，按 {d} 方向算：请对照图上的坐标轴")
            else:
                d = d[-1]
                if not _axis_said(d, q):
                    raise _Bad(f"引用“{q}”里没有说到 {d} 方向")
                cfg["making"] = f"{'two' if way == 'two_sides' else 'even'}{d}"
                notes.append(f"加工方向按 {d} 轴算：请对照图上的坐标轴")
        except _Bad as e:
            bad("怎么加工", e)

    for s in out.get("symmetry") or []:
        a, q = s.get("axis"), s.get("quote")
        if a not in AXIS or not _in_statement(q, statement):
            bad("形状对称", f"引用“{q}”不在原话里")
        elif not _has(("对称", "symmetr", "mirror"), _around(q, statement)) or not _axis_said(a, q):
            bad("形状对称", f"引用“{q}”里没有说到这个方向对称")
        elif a not in cfg["symmetry"]:
            cfg["symmetry"].append(a)
    cfg["symmetry"].sort()

    for w in out.get("weights") or []:
        try:
            if w.get("case") not in part["cases"]:
                raise _Bad("算例里没有这个工况")
            cfg["weights"][w["case"]] = _number(w, statement, None, need_unit=False, used=used)
        except _Bad as e:
            bad(f"工况 {w.get('case')} 的权重", e)

    s, u = out.get("safety"), out.get("move")
    if s:
        try:
            q = s.get("quote")
            if not _has(("安全系数", "安全因子", "安全裕", "safety", "factor of"), _around(q, statement) if _in_statement(q, statement) else ""):
                raise _Bad(f"引用“{q}”里没有说到安全系数")
            y = _number({**s, "unit": None}, statement, None, need_unit=False, used=used)
            if not 1 <= y <= 100:
                raise _Bad(f"安全系数 {y:g} 不在 1 到 100 之间")
            if cfg["ratios"]:
                notes.append(f"“{q.strip()}”优化时管不了：先按最硬找形状，算完看复核结果")
            else:
                cfg["safety"] = y
        except _Bad as e:
            bad("安全系数", e)
    if u:
        try:
            y = _number(u, statement, "mm", need_unit=False, used=used)
            if y <= 0:
                raise _Bad("最大位移要大于 0")
            if cfg.get("safety"):
                cfg["move"] = y
            else:
                notes.append(f"“{u['quote'].strip()}”优化时管不了：先按最硬找形状，算完看复核结果")
        except _Bad as e:
            bad("最大位移", e)
    for q in out.get("beyond") or []:
        if _in_statement(q, statement):
            used += [float(x.group()) for x in _NUM.finditer(_plain(q))]
            notes.append(f"“{q.strip()}”优化时管不了：先按最硬找形状，算完看复核结果")
    for q in out.get("keep_faces") or []:
        if _in_statement(q, statement):
            used += [float(x.group()) for x in _NUM.finditer(_plain(q))]
            notes.append(f"“{q.strip()}”：请在三维视图里选中这些面，再点“加上选中的面”")

    if cfg["ratios"]:                                               # 用料定了，安全系数算完看复核，不用追问
        asks = [q for q in asks if not _has(("安全系数", "safety factor", "factor of safety"), q)]
    if not cfg["ratios"] and cfg.get("safety"):
        asks = [q for q in asks if not amounts_asked(q)]
    elif not cfg["ratios"]:
        asks = [q for q in asks if not amounts_asked(q)]
        asks.insert(0, "留下多少材料，或者安全系数至少多少？")
    text = _plain(statement)
    for c in sorted(part["cases"], key=len, reverse=True):          # 工况编号里的数字不算“没用上的数”
        text = re.sub(rf"(?<![a-z\d]){re.escape(_plain(c))}(?![a-z\d])", " ", text)
    left = [x for x in _numbers_of(text) if not any(math.isclose(x, u, rel_tol=1e-9) for u in used)]
    if left:
        asks.append(f"原话里的 {'、'.join(f'{x:g}' for x in dict.fromkeys(left))} 没有用上，是指什么？")
    return {"config": cfg, "notes": notes, "questions": list(dict.fromkeys(asks)), "rejected": rejected}


def _numbers_of(text: str) -> list[float]:
    """“3D 打印”的 3 不是数"""
    return [float(m.group()) for m in _NUM.finditer(re.sub(r"(?<!\d)3\s*-?d(?![a-z])", " ", text))]


def amounts_asked(q: str) -> bool:
    """AI 自己已经问了留多少：程序那句更完整，只留一句"""
    return _has(("多少", "百分", "比例", "how much", "percent", "%", "fraction"), q)


def draft(statement: str, part: dict, client, *, model: str = DEFAULT_MODEL) -> dict:
    """起草 → 核对 → 写错的带理由让 AI 改一次。返回 verify 的结果，另带 first（第一次的）、repaired、provider、model"""
    if not statement.strip():
        raise ValueError("先写一句话：减重多少、怎么加工")
    req = build_request(statement, part, model=model)
    resp = client.complete(req)
    r = verify(resp["tool_input"], statement, part)
    first, fixed = copy.deepcopy(r), False
    if r["rejected"] or resp.get("invalid_json"):
        why = "\n".join(f"- {x['what']}：{x['reason']}" for x in r["rejected"]) or "- 输出不是合法的 JSON"
        prev = json.dumps(resp["tool_input"], ensure_ascii=False, sort_keys=True)
        resp = client.complete({**req, "user": req["user"] + REPAIR.format(prev=prev, why=why)})
        r, fixed = verify(resp["tool_input"], statement, part), True
    return {**r, "first": first, "repaired": fixed, "provider": resp.get("provider"), "model": resp.get("model") or model, "simulated": bool(resp.get("simulated"))}


# ---------------------------------------------------------------- 评测

def score(r: dict, want: dict) -> dict:
    """逐项打分：用料比、壁厚、保留厚度、怎么加工、对称、权重、该说明的（管不了的、要自己选的面）、该问的；没说却填了也算错"""
    c, wrong = r["config"], []

    def item(ok: bool, what: str) -> None:
        if not ok:
            wrong.append(what)

    w = want.get("ratios", [])
    item(len(c["ratios"]) == len(w) and all(abs(a - b) < 0.11 for a, b in zip(c["ratios"], w)), f"留下 {c['ratios']}")
    for k in ("min_size", "depth", "safety", "move"):
        item(_close(c.get(k), want[k]) if k in want else k not in c, f"{k} {c.get(k)}")
    item(c.get("making") == want.get("making"), f"怎么加工 {c.get('making')}")
    item(c["symmetry"] == want.get("symmetry", []), f"对称 {c['symmetry']}")
    item(c["weights"] == want.get("weights", {}), f"权重 {c['weights']}")
    told = [sum("优化时管不了" in n for n in r["notes"]), sum("加上选中的面" in n for n in r["notes"])]
    item(told == [want.get("beyond", 0), want.get("keep_faces", 0)], f"说明 {told}")
    if want.get("ask"):
        item(any(_has(want["ask"], q) for q in r["questions"]), "该问的没问")
    else:
        item(not r["questions"], f"多问了：{'；'.join(r['questions'])}")
    return {"items": 10, "errors": len(wrong), "wrong": wrong}


def load_samples(path: Path = SAMPLES) -> tuple[dict, list[dict]]:
    d = json.loads(path.read_text(encoding="utf-8"))
    return d["parts"], d["samples"]


def evaluate(client, *, model: str | None = None, path: Path = SAMPLES) -> dict:
    """门槛（与起草算例相同）：逐项错误率单侧 95 % 上界 ≤ 10 %"""
    model = model or getattr(client, "model", None) or DEFAULT_MODEL
    parts, samples = load_samples(path)
    rows = []
    for s in samples:
        r = draft(s["statement"], parts[s["part"]], client, model=model)
        rows.append({"id": s["id"], "holdout": bool(s.get("holdout")), **score(r, s["answer"]), "first_errors": score(r["first"], s["answer"])["errors"],
                     "repaired": r["repaired"], "rejected": r["rejected"], "questions": r["questions"]})

    def total(xs, key="errors"):
        n, e = sum(x["items"] for x in xs), sum(x[key] for x in xs)
        return {"samples": len(xs), "items": n, "errors": e, "error_upper_95": upper_bound(e, n) if n else None}

    whole = total(rows)
    return {**whole, "holdout": total([x for x in rows if x["holdout"]]), "first_pass": total(rows, "first_errors"), "repaired": sum(x["repaired"] for x in rows),
            "rows": rows, "passed": whole["error_upper_95"] <= 0.10}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fea_topo_draft", description="一句话起草拓扑优化的评测（细则-F21）")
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
