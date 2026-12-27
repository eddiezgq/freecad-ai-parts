"""AI 讲“旧方案怎么改成新方案”，程序逐句核对（ADR-0260 S15d）：每个改成了的变型件写三段——用了哪个旧方案、改了哪几处、为什么这样改。

和 fixture_explain 同一套办法：AI 只写句子，数和结论写成占位符 {{键}}，由程序从 examples/fixtures/variants/reuse.json 和旧方案记录代入；
程序逐句核对，有退回的整篇改，最多改两次，还不行就不用。这里另外核三件：
- 必须写明旧方案是谁、最后的倍数和结论；
- 前几档没成的要照实说（试过哪档、差在哪），不许说成一次就成；
- 程序没有对照数据、或并没有更快时，不许说省时间；
- 底板换没换只能用占位符说；按模板放件的（轴、盘套），旧方案只用来认定用哪个模板，不许说成照旧方案改；
- 中文数字、张冠李戴的占位符（如把要求倍数当成算出来的倍数）、没有依据的话（实际切削验证过、零件材料）退回。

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

PROMPT_VERSION = "fixture-reuse-explain/3"
VARIANTS = FX.ROOT / "examples" / "fixtures" / "variants" / "reuse.json"
SCHEMES = FX.ROOT / "examples" / "fixtures" / "variants" / "parents"      # 变型件是照当时（S23 以前）的旧方案改的，讲的也是那一份；库里的后来换过
RECORDINGS_DIR = FX.ROOT / "tests" / "recordings" / "fixture_reuse_explain"
SECTIONS = ("用了哪个旧方案", "改了哪几处", "为什么这样改")
FASTER = re.compile(r"省时|(节?省|缩短|减少)[^，。；]{0,8}时间|时间[^，。；]{0,6}(缩短|减少|少)|更快|快了|快得多|几倍的时间|效率")
AT_ONCE = re.compile(r"一次就成|一次成功|直接就成|第一档就|头一档就|没有(任何)?改动|没有动过|原样照搬|完全照搬")
CN_NUMBER = re.compile(r"[二两三四五六七八九十百]+多?(块|件|倍|个|档|处|秒)|多一倍|一半|几分之")
PLATE_SAID = re.compile(r"底板[^，。；]{0,4}(换了|没换|没有换|不换|不变|照旧|沿用|没动|重做)")
TESTED = re.compile(r"(?<!不是)(?<!没有)(?<!没)(经过|通过了?)?(实际切削|试切|实测)[^，。；]{0,4}(验证|证明|通过|过了)|本来就没问题|铁块|夹爪")
FROM_OLD = re.compile(r"底子|搬过来|当起点|(改|借用|照着)[^，。；]{0,3}旧(夹具)?方案|旧(夹具)?方案[^，。；]{0,6}(来改|上改|改来|改成|改出)")
FASTER_MIN = 1.5                                 # 从头搜用时是改方案的几倍以上，才许说省时间

SYSTEM = ("你是机床夹具设计工程师，给车间和学生讲一套夹具方案是怎么从相似零件的旧方案改出来的。请写三段中文：" + "、".join(SECTIONS)
          + "。规则：凡是数（倍数、件数、相似度等）和结论词，一律写成事实表里的占位符 {{键}}，不许自己写数字，中文数字也不要写；"
          "结论是用示意切削载荷算的，必须照实说“示意”；试过没成的每一档都要照实写；底板换没换只能写 {{plate}}；“两档、五块”这样的中文数字也不许写；事实表里没有写原因的，不要编原因，"
          "只说程序是按什么次序试的；不写标准编号、保证类的话；每段 1 到 3 句，口语、少术语，术语后面括号里用一句话解释；元件是什么材料不写（不要说“铁块”），压板解释成“把零件压住的长条块”。")
TOOL = {"name": "write_reuse_explanation", "description": "提交三段说明",
        "input_schema": {"type": "object", "properties": {"sections": {"type": "array", "minItems": 3, "maxItems": 3, "items": {
            "type": "object", "properties": {"title": {"type": "string", "enum": list(SECTIONS)},
                                             "text": {"type": "string", "description": "这一段，数和结论词用 {{键}}"}},
            "required": ["title", "text"]}}}, "required": ["sections"]}}
METHOD = {"放开压板规格": "旧方案已有的那几种压板不够用，放开到整个系列（一共就几种现成外形）里挑", "定做压板": "系列里的压板夹不住，按这个零件专门做",
          "换按零件开孔的底板": "标准底板上过不了，换成按这个零件打孔的专用底板，压板从最少的块数加起",
          "照旧位置": "压板放在旧方案的位置附近（差不超过一个孔距）", "照旧搭法": "定位方式、压板块数照旧，压板位置重新找",
          "加到": "压板逐块加", "减到": "原来的块数拼不出来，减少块数", "换底板": "换一块大一号的底板",
          "照模板放件": "这一族按模板直接放元件，尺寸跟着零件变", "照模板放在按零件开孔的底板上": "同一个模板，改放在按零件开孔的专用底板上"}


def rows() -> list[dict]:
    return [v for v in FX._read(VARIANTS)["variants"] if v.get("made") and (v.get("reuse") or {}).get("ok")]


def name(pid: str) -> str:
    return FX.NAME.get(pid, pid)


def template(v: Mapping) -> bool:
    """轴、盘套：按模板直接放件，旧方案只用来认定用哪个模板"""
    return v["reuse"]["tries"][0]["stage"].startswith("照模板")


PHASES = (("定做压板", "按这个零件专门做压板"), ("放开压板规格", "在整个压板系列里挑"), ("", "只用旧方案已有的压板规格"))
OWN = "换按零件开孔的底板"


def failed(tries: list) -> list[dict]:
    """最后一档以前没成的：不多于三档的逐档讲；多的按“哪一遍、哪种底板”归并，每组报试了几档、最好的一档（ADR-0260 S16）"""
    early = tries[:-1]
    if len(early) <= 3:
        return [{"stage": t["stage"], "best": t if t.get("assembled") else None} for t in early]
    out: dict[tuple, list] = {}
    for t in early:
        k = next(i for i, (p, _) in enumerate(PHASES) if t["stage"].startswith(p))
        out.setdefault((k, OWN in t["stage"]), []).append(t)
    res = []
    for (k, own), ts in out.items():
        got = [t for t in ts if t.get("assembled")]
        res.append({"stage": PHASES[k][1] + ("，放在按零件开孔的专用底板上" if own else ""), "n": len(ts),
                    "best": max(got, key=lambda t: t.get("s") or 0.0, default=None)})
    return res


def facts(v: Mapping, old: Mapping) -> dict[str, dict]:
    """事实表：键 → {value, text}。v：reuse.json 的一行；old：旧方案记录"""
    r, last, p = v["reuse"], v["reuse"]["tries"][-1], v["reuse"]["parts"]
    plate = "接着用原来那块" if p["plate_same"] else "外形没变，但孔要按新零件重新打" if p["plate_redrill"] else "换了一块"
    f = {"old": (name(v["from"]), "旧方案来自哪个零件"),
         "change": (v["change"], "新零件和它差在哪"),
         "similarity": (v["similarity"], "拓扑相似度（面和面怎么相邻的像不像，越大越像）"),
         "stage": (r["stage"], "哪一档成的"),
         "label": (last["label"], "改完以后夹得住的结论（示意结论）"),
         "s_star": (last["s"], "改完以后切削载荷还能放大到几倍才夹不住"),
         "required": ((old["result"].get("hold") or {}).get("required"), "要求至少几倍（安全系数 K）"),
         "clamps": (last["clamps"], "改完用几块压板"),
         "old_clamps": (sum(1 for c in old["scheme"]["contacts"] if c["role"] == "clamp"), "旧方案用几块压板"),
         "plate": (plate, "底板怎么办，照这几个字写"),
         "same": (p["same"], "和旧方案一模一样、能直接拿来用的元件件数"),
         "resized": (p["resized"], "同一类、换了规格尺寸的件数"),
         "new": (p["new"], "旧方案没有、新加的件数"),
         "dropped": (p["dropped"], "旧方案有、这次不用的件数")}
    for k, g in enumerate(failed(r["tries"]), 1):
        t = g["best"]
        f[f"t{k}_stage"] = (g["stage"], f"第 {k} 步试的做法，没成")
        if "n" in g:
            f[f"t{k}_n"] = (g["n"], "这一步里压板位置、块数、底板一共换着试了几次（后面写“次”）")
        if t:
            f[f"t{k}_label"] = (t["label"], "这一步的结论" + ("（试的几次里最好的一次）" if "n" in g else ""))
            f[f"t{k}_s"] = (t.get("s"), "这一步能放大到几倍" + ("（最好的一次）" if "n" in g else ""))
        else:
            f[f"t{k}_label"] = ("没拼出来", "这一档的结果；为什么没拼出来，数据没给，不要写原因")
    sc = v.get("scratch")
    if sc and not template(v) and sc["label"] == "示意通过" and sc["seconds"] >= FASTER_MIN * r["seconds"]:
        f["faster"] = (round(sc["seconds"] / r["seconds"], 1), "从头搜一遍的用时是改旧方案的几倍（可以说省时间；两边得到的方案不一样，只比用时）")
    return {k: {"value": x, "text": t} for k, (x, t) in f.items() if x is not None}


def request(v: Mapping, old: Mapping, history: list[dict], *, model: str = FX.DEFAULT_MODEL) -> dict:
    lines = "\n".join(f"- {{{{{k}}}}} = {FX._fmt(x['value'])}（{x['text']}）" for k, x in facts(v, old).items())
    how = "\n".join(f"- {t['stage']}：" + "；".join(d for k, d in METHOD.items() if k in t["stage"] and not (k == "照模板放件" and "开孔" in t["stage"]) and not (k == "换底板" and "按零件" in t["stage"]))
                    for t in (v["reuse"]["tries"] if len(v["reuse"]["tries"]) <= 4 else [{"stage": g["stage"]} for g in failed(v["reuse"]["tries"])] + v["reuse"]["tries"][-1:]))
    user = f"新零件：{name(v['from'])} 的变型件（{v['change']}）\n程序依次试的做法（前一档没成才试下一档）：\n{how}\n\n事实表（写数和结论只能用这些占位符）：\n{lines}"
    if template(v):
        user += ("\n\n注意：这一族是按模板直接放元件的。旧方案只用来认定“这类零件用哪个模板”，元件位置、尺寸都按模板和新零件重新定，"
                 "不是在旧方案上改出来的，要照这个意思写，不要写“拿旧方案来改”。")
    for k, h in enumerate(history, 1):
        user += f"\n\n第 {k} 稿被退回：\n" + "\n".join(f"- {x}" for x in h["bad"]) + "\n请改一次，三段都重写。"
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM, "user": user, "tool": TOOL}


def _misused(s: str) -> str | None:
    """占位符用错地方：看紧跟着的字，和同一小句里有没有说明是哪个数"""
    for part in re.split(r"[，；。：！？]", s):
        keys = FX.PLACE.findall(part)
        if "required" in keys and not re.search(r"要求|至少|不小于|安全系数", part):
            return "{{required}} 是要求的倍数，要说明是“要求”"
        if "s_star" in keys and re.search(r"要求|至少", part) and "required" not in keys:
            return "{{s_star}} 是算出来的倍数，不是要求"
        if "old_clamps" in keys and not re.search(r"旧|原来|从|由\s*\{\{\s*old_clamps\s*\}\}\s*块[^，。]{0,4}变", part):
            return "{{old_clamps}} 是旧方案的块数，要说明是旧的"
        if re.search(r"\{\{(old_)?clamps\}\}\s*(?!\s*块)\S", part) or re.search(r"\{\{(same|resized|new|dropped)\}\}\s*(?!\s*件)\S", part):
            return "块数、件数的占位符后面要跟“块”“件”"
        if re.search(r"\{\{(similarity|clamps|old_clamps|same|resized|new|dropped)\}\}\s*倍", part):
            return "不是倍数的占位符当成倍数用了"
    return None


def check(s: str, v: Mapping, fs: Mapping[str, dict]) -> tuple[str, str]:
    """一句的结论。说到前几档结果的小句（用了 t1_label 这类占位符）不拿最后的结论去比，句子里其余的话照查"""
    if "faster" not in fs and FASTER.search(s):
        return "bad", "没有数据说明更省时间，不能说"
    if "t1_stage" in fs and AT_ONCE.search(s):
        return "bad", "前面几档没成，不能说一次就成"
    if m := CN_NUMBER.search(s):
        return "bad", f"写了中文数字“{m[0]}”（数一律用占位符，“这几档”这样说可以）"
    if PLATE_SAID.search(s):
        return "bad", "底板换没换只能写“底板{{plate}}”"
    if m := TESTED.search(s):
        return "bad", f"“{m[0]}”没有依据"
    if template(v) and FROM_OLD.search(s):
        return "bad", "这一族是按模板放件的，不是在旧方案上改的"
    if why := _misused(s):
        return "bad", why
    keys = FX.PLACE.findall(s)
    if unknown := [k for k in keys if k not in fs]:
        return "bad", f"占位符不在事实表里：{'、'.join(unknown)}"
    parts = re.split(r"(?<=[，；：])", s)
    early = [x for x in parts if re.search(r"\{\{\s*t\d+_(label|s)\s*\}\}", x)]
    if early:
        if re.search(r"\d", FX.ALLOWED_DIGITS.sub("", FX.PLACE.sub("", "".join(early)))):
            return "bad", "占位符以外写了数字（数一律用占位符）"
        if re.search(r"最后|改完|现在", "".join(early)):
            return "bad", "把前面几档的结果说成了最后的结果"
        if FX.UNGROUNDED.search("".join(early)):
            return "human", "说到标准编号或保证类的话，事实表里没有依据"
        rest = "".join(x for x in parts if x not in early)
        return FX.check_sentence(rest, fs, fs["label"]["value"]) if rest.strip("。，；： ") else ("ok", "已核对")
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
            st, why = check(sent, v, fs)
            rs.append({"text": FX.PLACE.sub(lambda m: FX._fmt(fs[m[1]]["value"]) if m[1] in fs else m[0], sent), "status": st, "why": why})
            if st == "bad":
                bad.append(f"“{sent.strip()[:60]}”：{why}")
        out.append({"title": s.get("title"), "sentences": rs})
    used = {k for s in secs for k in FX.PLACE.findall(s.get("text", ""))}
    need = {"old": "旧方案是谁", "s_star": "改完的倍数", "label": "改完的结论", "plate": "底板怎么办",
            **{k: "没成的这一档" for k in fs if k.endswith("_stage")}}
    bad += [f"没写{what}：用 {{{{{k}}}}}" for k, what in need.items() if k in fs and k not in used]
    return {"sections": out, "bad": bad}


def _ask(client, req: Mapping) -> dict:
    """模型偶尔不按格式回答（错误信息里写着可重试）：再问一次，还不行就报错"""
    try:
        return client.complete(req)
    except RuntimeError as e:
        if "可重试" not in str(e):
            raise
        return client.complete(req)


def explain(v: Mapping, client, *, model: str = FX.DEFAULT_MODEL) -> dict:
    old = next(r for r in map(FX._read, sorted(SCHEMES.glob("*.json"))) if r["id"] == v["from"])
    rounds, history = [], []
    for _ in range(3):                             # 核得比案例说明严，许改两次
        r = _ask(client, request(v, old, history, model=model))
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
