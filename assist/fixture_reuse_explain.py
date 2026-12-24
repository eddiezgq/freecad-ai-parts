"""AI 讲“旧方案怎么改成新方案”，程序逐句核对（ADR-0260 S15d）：每个改成了的变型件写三段——用了哪个旧方案、改了哪几处、为什么这样改。

和 fixture_explain 同一套办法：AI 只写句子，数和结论写成占位符 {{键}}，由程序从 examples/fixtures/variants/reuse.json 和旧方案记录代入；
程序逐句核对，有退回的整篇改一次，改了还不行就不用。这里另外核三件：
- 必须写明旧方案是谁、最后的倍数和结论；
- 前几档没成的要照实说（试过哪档、差在哪），不许说成一次就成；
- 程序没有对照数据、或并没有更快时，不许说省时间。

命令：python -m assist.fixture_reuse_explain --all [--record --provider deepseek] [-o result.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from assist import fixture_explain as FX

PROMPT_VERSION = "fixture-reuse-explain/1"
VARIANTS = FX.ROOT / "examples" / "fixtures" / "variants" / "reuse.json"
SCHEMES = FX.ROOT / "examples" / "fixtures" / "schemes"
RECORDINGS_DIR = FX.ROOT / "tests" / "recordings" / "fixture_reuse_explain"
SECTIONS = ("用了哪个旧方案", "改了哪几处", "为什么这样改")
FASTER = re.compile(r"省时|省了?[^，。；]{0,6}时间|更快|快了|快得多|几倍的时间")
AT_ONCE = re.compile(r"一次就成|一次成功|直接就成|没有(任何)?改动|原样照搬|完全照搬")
FASTER_MIN = 1.5                                 # 从头搜用时是改方案的几倍以上，才许说省时间

SYSTEM = ("你是机床夹具设计工程师，给车间和学生讲一套夹具方案是怎么从相似零件的旧方案改出来的。请写三段中文：" + "、".join(SECTIONS)
          + "。规则：凡是数（倍数、件数、相似度等）和结论词，一律写成事实表里的占位符 {{键}}，不许自己写数字，中文数字也不要写；"
          "结论是用示意切削载荷算的，必须照实说“示意”；试过没成的那几档要照实写；事实表里没有写原因的，不要编原因，"
          "只说程序是按什么次序试的；不写标准编号、保证类的话；每段 1 到 3 句，口语、少术语，术语后面括号里用一句话解释。")
TOOL = {"name": "write_reuse_explanation", "description": "提交三段说明",
        "input_schema": {"type": "object", "properties": {"sections": {"type": "array", "minItems": 3, "maxItems": 3, "items": {
            "type": "object", "properties": {"title": {"type": "string", "enum": list(SECTIONS)},
                                             "text": {"type": "string", "description": "这一段，数和结论词用 {{键}}"}},
            "required": ["title", "text"]}}}, "required": ["sections"]}}
METHOD = {"照旧位置": "压板放在旧方案的位置附近（差不超过一个孔距）", "照旧搭法": "定位方式、底板、压板块数都照旧，压板位置重新找",
          "加到": "压板逐块加", "减到": "这么多压板摆不下，减少块数", "换底板": "换一块大一号的底板",
          "照模板放件": "这一族按模板直接放元件，尺寸跟着零件变", "照模板放在按零件开孔的底板上": "同一个模板，改放在按零件开孔的专用底板上"}


def rows() -> list[dict]:
    return [v for v in FX._read(VARIANTS)["variants"] if v.get("made") and (v.get("reuse") or {}).get("ok")]


def name(pid: str) -> str:
    return FX.NAME.get(pid, pid)


def facts(v: Mapping, old: Mapping) -> dict[str, dict]:
    """事实表：键 → {value, text}。v：reuse.json 的一行；old：旧方案记录"""
    r, last, p = v["reuse"], v["reuse"]["tries"][-1], v["reuse"]["parts"]
    f = {"old": (name(v["from"]), "旧方案来自哪个零件"),
         "change": (v["change"], "新零件和它差在哪"),
         "similarity": (v["similarity"], "拓扑相似度（面和面怎么相邻的像不像，1 是一样）"),
         "stage": (r["stage"], "哪一档成的"),
         "label": (last["label"], "改完以后夹得住的结论（示意结论）"),
         "s_star": (last["s"], "改完以后切削载荷还能放大到几倍才夹不住"),
         "required": ((old["result"].get("hold") or {}).get("required"), "要求至少几倍（安全系数 K）"),
         "clamps": (last["clamps"], "改完用几块压板"),
         "old_clamps": (sum(1 for c in old["scheme"]["contacts"] if c["role"] == "clamp"), "旧方案用几块压板"),
         "plate": ("没换" if p["plate_same"] else "换了", "底板换没换"),
         "same": (p["same"], "和旧方案一模一样、能直接拿来用的元件件数"),
         "resized": (p["resized"], "同一类、换了规格尺寸的件数"),
         "new": (p["new"], "旧方案没有、新加的件数"),
         "dropped": (p["dropped"], "旧方案有、这次不用的件数")}
    for k, t in enumerate(r["tries"][:-1], 1):
        f[f"t{k}_stage"] = (t["stage"], f"第 {k} 档试的做法，没成")
        if t.get("assembled"):
            f[f"t{k}_label"] = (t["label"], "这一档的结论")
            f[f"t{k}_s"] = (t.get("s"), "这一档能放大到几倍")
        else:
            f[f"t{k}_label"] = ("压板摆不下", "这一档的结果")
    sc = v.get("scratch")
    if sc and sc["label"] == "示意通过" and sc["seconds"] >= FASTER_MIN * r["seconds"]:
        f["faster"] = (round(sc["seconds"] / r["seconds"], 1), "从头搜一遍的用时是改旧方案的几倍（可以说省时间）")
    return {k: {"value": x, "text": t} for k, (x, t) in f.items() if x is not None}


def request(v: Mapping, old: Mapping, history: list[dict], *, model: str = FX.DEFAULT_MODEL) -> dict:
    lines = "\n".join(f"- {{{{{k}}}}} = {FX._fmt(x['value'])}（{x['text']}）" for k, x in facts(v, old).items())
    how = "\n".join(f"- {t['stage']}：" + next((d for k, d in METHOD.items() if k in t["stage"] and (k != "照模板放件" or t["stage"] == k)), "")
                    for t in v["reuse"]["tries"])
    user = f"新零件：{name(v['from'])} 的变型件（{v['change']}）\n程序依次试的做法（前一档没成才试下一档）：\n{how}\n\n事实表（写数和结论只能用这些占位符）：\n{lines}"
    for k, h in enumerate(history, 1):
        user += f"\n\n第 {k} 稿被退回：\n" + "\n".join(f"- {x}" for x in h["bad"]) + "\n请改一次，三段都重写。"
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM, "user": user, "tool": TOOL}


def check(s: str, fs: Mapping[str, dict]) -> tuple[str, str]:
    """一句的结论。说到前几档结果的（用了 t1_label 这类占位符），数和占位符照查，不拿最后的结论去比"""
    keys = FX.PLACE.findall(s)
    if "faster" not in fs and FASTER.search(s):
        return "bad", "没有数据说明更省时间，不能说"
    if len([k for k in fs if k.endswith("_stage")]) and AT_ONCE.search(s):
        return "bad", "前面几档没成，不能说一次就成"
    if any(re.fullmatch(r"t\d+_(label|s)", k) for k in keys):
        if unknown := [k for k in keys if k not in fs]:
            return "bad", f"占位符不在事实表里：{'、'.join(unknown)}"
        if re.search(r"\d", FX.ALLOWED_DIGITS.sub("", FX.PLACE.sub("", s))):
            return "bad", "占位符以外写了数字（数一律用占位符）"
        return "ok", "已核对"
    return FX.check_sentence(s, fs, fs["label"]["value"])


def audit(tool_input: Mapping, v: Mapping, old: Mapping) -> dict:
    fs = facts(v, old)
    secs = (tool_input or {}).get("sections") or []
    out, bad = [], []
    if [s.get("title") for s in secs] != list(SECTIONS):
        bad.append(f"三段的标题、顺序要是：{'、'.join(SECTIONS)}")
    for s in secs:
        rs = []
        for sent in FX._sentences(s.get("text", "")):
            st, why = check(sent, fs)
            rs.append({"text": FX.PLACE.sub(lambda m: FX._fmt(fs[m[1]]["value"]) if m[1] in fs else m[0], sent), "status": st, "why": why})
            if st == "bad":
                bad.append(f"“{sent.strip()[:60]}”：{why}")
        out.append({"title": s.get("title"), "sentences": rs})
    used = {k for s in secs for k in FX.PLACE.findall(s.get("text", ""))}
    need = {"old": "旧方案是谁", "s_star": "改完的倍数", "label": "改完的结论", **({"t1_stage": "先试过哪一档没成"} if "t1_stage" in fs else {})}
    bad += [f"没写{what}：用 {{{{{k}}}}}" for k, what in need.items() if k in fs and k not in used]
    return {"sections": out, "bad": bad}


def explain(v: Mapping, client, *, model: str = FX.DEFAULT_MODEL) -> dict:
    old = next(r for r in map(FX._read, sorted(SCHEMES.glob("*.json"))) if r["id"] == v["from"])
    rounds, history = [], []
    for _ in range(2):
        r = client.complete(request(v, old, history, model=model))
        a = audit(r.get("tool_input") or {}, v, old)
        rounds.append({"provider": r.get("provider"), "model": r.get("model"), **a})
        if not a["bad"]:
            break
        history.append({"bad": a["bad"]})
    final = rounds[-1]
    return {"id": v["id"], "from": v["from"], "rounds": rounds, "accepted": not final["bad"], "sections": None if final["bad"] else final["sections"],
            "human": sum(x["status"] == "human" for s in final["sections"] for x in s["sentences"])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fixture_reuse_explain", description="AI 讲旧方案怎么改成新方案、程序逐句核对（ADR-0260 S15d）")
    ap.add_argument("id", nargs="?")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--provider", choices=("claude", "deepseek"))
    ap.add_argument("--model", help="回放时请求里写的模型名（默认 Claude 的）")
    a = ap.parse_args(argv)
    if a.record:
        from assist.llm import GatewayClient

        client = GatewayClient(a.provider, record_dir=RECORDINGS_DIR)
        model = client.model
    else:
        from ingest.llm_extract import RecordedClient

        client, model = RecordedClient(RECORDINGS_DIR), a.model or FX.DEFAULT_MODEL
    todo = [v for v in rows() if a.all or v["id"] == a.id]
    if not todo:
        ap.error("给一个改成了的变型件编号，或用 --all")
    res = []
    for v in todo:
        try:
            r = explain(v, client, model=model)
        except Exception as exc:  # noqa: BLE001  网关出错、没有录制：这一件记为没写成
            r = {"id": v["id"], "accepted": False, "error": str(exc)[:300]}
        res.append(r)
        print(f"{v['id']}：{'通过核对' if r['accepted'] else '没通过核对'}，{len(r.get('rounds', []))} 稿，须人核对 {r.get('human', '—')} 句"
              + (f"；出错 {r['error']}" if "error" in r else "") + "".join(f"\n    {b}" for b in (r.get("rounds") or [{}])[-1].get("bad", [])), file=sys.stderr)
    ok = sum(r["accepted"] for r in res)
    print(f"{len(res)} 件：{ok} 件通过逐句核对", file=sys.stderr)
    if a.out:
        a.out.write_text(json.dumps({"accepted": ok, "results": res}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0 if ok == len(res) else 1


if __name__ == "__main__":
    raise SystemExit(main())
