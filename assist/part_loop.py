"""AI 设计零件的共同循环（ADR-0330 第一节；法兰盘用，支架、轴承座、箱体照此加）。

原话 → 条件（AI 列、代码核对）→ 方案（AI）→ 手算校核 → 没通过交回 AI 改（最多 4 轮）→ 通过后减重（最多 3 轮）→
对采用的方案做一次有限元；不通过把结论交回 AI 改（最多再改 2 次，先过手算）。

各零件给一个模块 M：
  PART、PROMPT_VERSION、DEFAULT_MODEL、SYSTEM_CONDITIONS、SYSTEM_PROPOSAL、CONDITIONS_TOOL、PROPOSAL_TOOL、ASSUMPTIONS、
  Invalid（方案做不出来时抛的异常）、
  check_conditions(tool_input, statement, library) → (条件, 退回的, 缺的, 引用)、
  context(条件, library) → 给 AI 看的附加内容、
  evaluate(方案, 条件, library) → {items, overall, mass_kg, geometry}、
  finish(评估结果, 条件, 工作目录) → 有限元 {items, overall, …}
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from pathlib import Path

from assist import shaft_design as SD
from assist.design import _margins, ai_questions
from assist.fea_draft import _in_statement, _material_ok, _value_with_unit

MAX_ROUNDS, LIGHTER_ROUNDS, FEA_FIXES = 4, 3, 2
item, feedback = SD._item, SD.feedback
VALUE = {"type": "object", "properties": {"value": {"type": "number"}, "unit": {"type": "string"}, "quote": {"type": "string"}},
         "required": ["value", "quote"]}
MATERIAL = {"type": "object", "properties": {"id": {"type": "string"}, "quote": {"type": "string"}}}
RULES_CONDITIONS = """1. 每个数都要附 quote：从原话里逐字摘一段（不改字、不翻译），数和单位都要在这段里；unit 照原话写。
2. 原话没有的条件不要补、不要估，写进 questions。
3. 材料 id 从清单里选，并给出原话里说材料的那段 quote。"""
LIGHTER = """全部手算校核已通过。现在的质量 {mass:.3f} kg；各项余量如下（数值取三位有效数字 / 要求）：
{margins}
同样满足全部要求时越轻越好。如果你认为还能更轻，就提一个更轻的方案；如果认为已经是最轻的，原样交回现在的方案并说明理由。"""


def overall(items: list[dict]) -> str:
    st = {i["status"] for i in items}
    return "fail" if "fail" in st else "unknown" if "unknown" in st else "pass"


class Reader:
    """核对 AI 给的数：在原话里、单位对得上，才收；记下引用和退回的原因"""

    def __init__(self, statement: str):
        self.statement, self.rejected, self.quotes = statement, [], []

    def number(self, v, field: str | None, what: str, unit: str = "") -> float | None:
        if not v:
            return None
        x, why = _value_with_unit(v, self.statement, field)
        if why:
            self.rejected.append(f"{what}：{why}")
            return None
        self.quotes.append({"what": what, "value": x, "unit": unit, "quote": v["quote"]})
        return x

    def word(self, v, key: str, what: str) -> str | None:
        """文字条件（螺纹规格、性能等级、型号）：写法要逐字在引用里，引用要在原话里"""
        if not isinstance(v, dict) or not v.get(key):
            return None
        w, q = str(v[key]).strip(), v.get("quote")
        if not _in_statement(q, self.statement) or not _in_statement(w, q):
            self.rejected.append(f"{what} {w}：原话“{q}”里没有")
            return None
        self.quotes.append({"what": what, "value": w, "unit": "", "quote": q})
        return w

    def material(self, v) -> str | None:
        from analysis.common import materials

        if not isinstance(v, dict) or not v.get("id"):
            return None
        try:
            m = materials.get(v["id"])
        except materials.MissingData:
            self.rejected.append(f"材料 {v['id']!r} 不在材料库")
            return None
        if not (_in_statement(v.get("quote"), self.statement) and _material_ok(m["id"], m["name"], v["quote"])):
            self.rejected.append(f"材料 {v['id']}：原话“{v.get('quote')}”里没有这个材料")
            return None
        self.quotes.append({"what": "材料", "value": m["id"], "unit": "", "quote": v["quote"]})
        return m["id"]


def conditions_request(M, statement: str, model: str) -> dict:
    from analysis.common import materials

    mats = "\n".join(f"- {m['id']}：{m['name']}" for m in materials.design_materials())
    return {"model": model, "prompt_version": M.PROMPT_VERSION, "system": M.SYSTEM_CONDITIONS,
            "user": f"材料清单：\n{mats}\n\n工程师原话：\n{statement}", "tool": M.CONDITIONS_TOOL}


def proposal_request(M, cond: dict, library, history: list[dict], model: str, lighter: str | None) -> dict:
    prev = ""
    if history:
        last = history[-1]
        prev = (f"\n\n第 {len(history)} 轮你的方案：\n{json.dumps(last['proposal'], ensure_ascii=False, sort_keys=True)}\n"
                f"程序校核的结论（没通过和待确认的项）：\n{last['feedback']}")
    if lighter:
        prev += "\n\n" + lighter
    user = (f"设计条件（已核对；标准单位 mm、N、N·m、kg）：\n{json.dumps(cond, ensure_ascii=False, indent=1, sort_keys=True)}\n\n"
            f"{M.context(cond, library)}{prev}")
    return {"model": model, "prompt_version": M.PROMPT_VERSION, "system": M.SYSTEM_PROPOSAL, "user": user, "tool": M.PROPOSAL_TOOL}


def _bare(p) -> dict:
    return {k: v for k, v in p.items() if k != "reason"} if isinstance(p, dict) else {}


def design(M, statement: str, client, library, *, model: str | None = None, finish: Callable | None = None, work_dir=None,
           progress: Callable | None = None, max_rounds: int = MAX_ROUNDS, lighter_rounds: int = LIGHTER_ROUNDS,
           fea_fixes: int = FEA_FIXES) -> dict:
    """返回全部记录。status：needs_input / stuck / unconfirmed / pass"""
    say = progress or (lambda *_: None)
    model = model or M.DEFAULT_MODEL
    finish = finish or M.finish
    say("AI 列设计条件", None, None)
    r = client.complete(conditions_request(M, statement, model))
    ti = r["tool_input"]
    cond, rejected, missing, quotes = M.check_conditions(ti if isinstance(ti, dict) else {}, statement, library)
    out: dict = {"part_type": M.PART, "statement": statement, "conditions": cond, "rejected": rejected, "missing": missing, "quotes": quotes,
                 "questions": ai_questions(ti), "assumptions": M.ASSUMPTIONS, "rounds": [], "ai": []}

    def note(r):
        out["ai"].append({k: r[k] for k in ("id", "provider", "model", "simulated") if k in r})
    note(r)
    if missing:
        out["status"] = "needs_input"
        return out

    def ask(head: str, lighter: str | None = None) -> dict:
        """一轮：AI 提方案 + 手算；方案与上一轮相同时带 unchanged"""
        k = len(out["rounds"]) + 1
        say(f"第 {k} 轮{head}", None, None)
        r = client.complete(proposal_request(M, cond, library, out["rounds"], model, lighter))
        note(r)
        prop = r["tool_input"]
        if out["rounds"] and _bare(prop) and _bare(prop) == _bare(out["rounds"][-1]["proposal"]):
            rd = {**out["rounds"][-1], "proposal": prop, "unchanged": True}
        else:
            try:
                rep = M.evaluate(prop, cond, library)
            except M.Invalid as ex:
                rep = {"items": [item("方案格式", "fail", note=str(ex))], "overall": "fail"}
            rd = {"proposal": prop, "overall": rep["overall"], "feedback": feedback(rep), "items": rep["items"],
                  "geometry": rep.get("geometry"), "mass_kg": rep.get("mass_kg"), "lighter_round": lighter is not None}
        out["rounds"].append(rd)
        return rd

    best = None
    for _ in range(max_rounds):
        rd = ask(f"（最多 {max_rounds} 轮）：AI 提方案")
        if rd["overall"] == "pass":
            best = rd
            break
        if rd.get("unchanged"):
            break                                            # AI 不再改方案，交给人
    if best is None:
        out["status"] = "stuck"
        return out
    for _ in range(lighter_rounds):
        rd = ask(f"：AI 试更轻的方案（减重最多 {lighter_rounds} 轮）", LIGHTER.format(mass=best["mass_kg"], margins=_margins(best["items"])))
        if rd.get("unchanged"):
            break
        if rd["overall"] == "pass":
            if rd["mass_kg"] >= best["mass_kg"] - 1e-6:
                break
            best = rd
    work = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="wq-part-"))
    left = fea_fixes
    while True:
        out["chosen_round"] = next(i for i, x in enumerate(out["rounds"], 1) if x is best)
        say(f"第 {out['chosen_round']} 轮的方案：有限元校核", None, None)
        fea = finish(best, cond, work)
        best["fea"] = {k: v for k, v in fea.items() if k != "items"}
        best["items"] = [*best["items"], *fea["items"]]
        best["overall"] = overall(best["items"])
        best["feedback"] = feedback({"items": best["items"]})
        if best["overall"] != "fail":
            out["status"] = "pass" if best["overall"] == "pass" else "unconfirmed"
            return out
        failed, best = best, None
        while left > 0 and best is None:
            left -= 1
            if out["rounds"][-1] is not failed:              # 最近一轮是没被采用的减重方案：把有限元结论连同它的方案重新摆在最后
                out["rounds"].append({**failed, "repeated": True})
            rd = ask("：按有限元结论改")
            if rd.get("unchanged"):
                break
            if rd["overall"] == "pass":
                best = rd
            else:
                failed = rd
        if best is None:
            out["status"] = "stuck"
            out.pop("chosen_round", None)
            return out


def fea_recording(path: Path, finish: Callable) -> Callable:
    """现算并记下（几何、条件 → 结论）。有限元末几位各机器不同，结论又会写进提示词：回放用录制时的数"""
    def f(rd, cond, work):
        res = finish(rd, cond, work)
        rows = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        key = _key(rd, cond)
        rows = [x for x in rows if x["key"] != key] + [{"key": key, "result": res}]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return res
    return f


def fea_replaying(path: Path, finish: Callable) -> Callable:
    """几何与条件都和录制时一样就用录制的结论，否则现算"""
    def f(rd, cond, work):
        rows = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        hit = next((x["result"] for x in rows if x["key"] == _key(rd, cond)), None)
        return json.loads(json.dumps(hit)) if hit is not None else finish(rd, cond, work)
    return f


def _key(rd: dict, cond: dict) -> str:
    import hashlib

    return hashlib.sha256(json.dumps([rd["geometry"], cond], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def cli(M, model, about: str, argv: list[str] | None = None) -> int:
    """命令行：回放录制，或 --record 调用真实模型并录下"""
    import argparse
    import sys

    ap = argparse.ArgumentParser(description=about)
    ap.add_argument("statement", type=Path, nargs="?", default=M.EXAMPLE)
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--provider", choices=("claude", "deepseek"))
    ap.add_argument("--model-dir", type=Path)
    ap.add_argument("--recordings", type=Path, help="录制目录（默认：示例的那一份）")
    a = ap.parse_args(argv)
    from kb.library import JsonLibrary

    lib = JsonLibrary(M.ROOT / "data" / "library")
    rec = a.recordings or M.RECORDINGS_DIR
    if a.record:
        from assist.llm import GatewayClient

        client = GatewayClient(a.provider, record_dir=rec)
        name, fin = client.model, fea_recording(rec / "fea.json", M.finish)
    else:
        from ingest.llm_extract import RecordedClient

        client, name, fin = RecordedClient(rec), M.DEFAULT_MODEL, fea_replaying(rec / "fea.json", M.finish)
    res = design(M, a.statement.read_text(encoding="utf-8").replace("\r\n", "\n"), client, lib, model=name, finish=fin,
                 progress=lambda t, *_: print(t, file=sys.stderr, flush=True))
    if a.out:
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"结论：{res['status']}；{len(res['rounds'])} 轮；采用第 {res.get('chosen_round')} 轮", file=sys.stderr)
    for q in res["missing"] + res["rejected"]:
        print(f"  缺 / 退回：{q}", file=sys.stderr)
    for k, rd in enumerate(res["rounds"], 1):
        print(f"第 {k} 轮：{rd['overall']}，{rd.get('mass_kg')} kg  {json.dumps(rd['proposal'], ensure_ascii=False)}\n{rd['feedback']}", file=sys.stderr)
    if a.model_dir and res["status"] in ("pass", "unconfirmed"):
        print(model.generate(res, a.model_dir, lib.get), file=sys.stderr)
    return 0 if res["status"] == "pass" else 1
