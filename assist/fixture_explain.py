"""AI 给夹具方案写说明，程序逐句核对（ADR-0260 S6c 第 2 件）：按 S6a 的案例链（examples/fixtures/cases/<零件>/case.json）
写四段中文说明——为什么这样定位、为什么这样压紧、校核结论、要人改的地方。

AI 只写句子：凡是数（倍数、件数、接触数）和结论词（示意通过 / 示意不通过）一律写成占位符 {{键}}，由程序从案例数据代入；
程序逐句核对（纯函数，不联网）：
- 占位符要在事实表里；
- 占位符以外不许有自己编的数字（零件代号、“3-2-1”这类方式名除外；照抄给它的数据原文里的数标“须人核对”）；
- 下结论的句子（主语是方案、零件，说夹得住 / 通过）要与案例的结论一致，示意结论要带“示意”；提到夹得住 / 通过
  但不是下结论的（“才会到夹不住的边界”“别的项出现不通过”）标“须人核对”；
- 说到标准编号、“保证”“一定”“绝对安全”这类事实表里没有依据的，标“须人核对”。
有退回的整篇交回 AI 改一次；改了还有退回的，说明不用，案例页照旧只放数据。

模型走现有网关（assist/llm.py）：国内部署用已备案模型（DeepSeek），国外用 Claude。测试只回放录制；真实运行用手动工作流
fixture-ai-eval.yml（task = explain），录制推到新分支。

命令：python -m assist.fixture_explain --all [--record --provider deepseek] [-o result.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path

PROMPT_VERSION = "fixture-explain/2"            # /2：结论句只认主语是方案、零件的；照抄数据原文里的数标须人核对
DEFAULT_MODEL = "claude-sonnet-5-5"
ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "examples" / "fixtures" / "cases"
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fixture_explain"
SECTIONS = ("为什么这样定位", "为什么这样压紧", "校核结论", "要人改的地方")
PLACE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
ALLOWED_DIGITS = re.compile(r"3-2-1|FTC-\d+|CTC-\d+|M\d+|F\d+|L\d(\.\d)?|S\d|ADR-\d+|一面两销|V 形块")
UNGROUNDED = re.compile(r"GB/?T?\s?\d|ISO\s?\d|DIN\s?\d|保证|一定能|绝对|肯定安全|完全不会|万无一失")
HOLD_SAID = re.compile(r"夹得住|夹不住|通过|不通过|过关|不够")
SIDE_PUSH = re.compile(r"侧压|侧推|侧面[^，。；]{0,8}(推|压|夹)|推向[^，。；]{0,4}(挡块|基准)")
STEEL45_YIELD_MPA = 355.0      # 45 钢正火屈服强度常用值，只用来说压强高不高，不参与校核
PLATE_ID = re.compile(r"01126-|\.dbp-")                 # 底板：目录孔系底板、按零件开孔的底板
NAME = {"wqls_l": "缝纫机机壳下件", "nist_ftc_09": "NIST FTC-09", "nist_ctc_03": "NIST CTC-03", "nist_ftc_06": "NIST FTC-06",
        "nist_ftc_11": "NIST FTC-11", "wq_lowershaft": "缝纫机下轴", "wq_takeuplever": "缝纫机挑线杆"}

SYSTEM = ("你是机床夹具设计工程师，给车间和学生写夹具方案说明。给你一个零件的方案数据和一张事实表。请写四段中文说明："
          + "、".join(SECTIONS) + "。规则：凡是数（倍数、件数、接触数等）和结论词，一律写成事实表里的占位符 {{键}}，"
          "不许自己写数字；结论是示意结论（用示意切削载荷算的），必须照实说“示意”，不许说成正式通过；"
          "不写事实表里没有的标准编号、保证类的话；每段 2 到 4 句，口语、少术语，术语后面括号里用一句话解释。")
TOOL = {"name": "write_explanation", "description": "提交四段说明",
        "input_schema": {"type": "object", "properties": {"sections": {"type": "array", "minItems": 4, "maxItems": 4, "items": {
            "type": "object", "properties": {"title": {"type": "string", "enum": list(SECTIONS)},
                                             "text": {"type": "string", "description": "这一段，数和结论词用 {{键}}"}},
            "required": ["title", "text"]}}}, "required": ["sections"]}}


def _read(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def facts(case: Mapping) -> dict[str, dict]:
    """事实表：键 → {value, text}。value 是代入的字，text 是给 AI 看的说明"""
    ck, cm, sf = case["checks"], case["contact_matrix"], case["scheme_family"]
    f = {
        "part": (NAME.get(case["part"], case["part"]), "零件名"),
        "class": (case["class"], "大类"),
        "scheme": (sf["name"], "方案族（定位方式）"),
        "family": ((case["family"].get("group") or {}).get("key", "—"), "零件族（装夹码分组）"),
        "family_size": (len((case["family"].get("group") or {}).get("members", [])), "同组零件数"),
        "contacts": (cm["rows"], "接触总数"),
        "in_rank": (cm["in_rank"], "进定位秩的接触数（限制自由度的那几个）"),
        "label": (ck.get("夹得住_结论") or "—", "夹得住的结论（示意结论）"),
        "s_star": (ck.get("夹得住_s"), "切削载荷还能放大到几倍才夹不住"),
        "required": (ck.get("夹得住_要求"), "要求至少几倍（安全系数 K）"),
        "bricks_total": (sum(b["count"] or 0 for b in case["bricks"] if not PLATE_ID.search(b["id"])), "元件件数（不含底板）"),
        "bricks_catalog": (sum(1 for b in case["bricks"] if b["kind"] == "目录" and not PLATE_ID.search(b["id"])), "目录件种数"),
        "bricks_made": (sum(1 for b in case["bricks"] if b["kind"] == "自研" and not PLATE_ID.search(b["id"])), "自研件种数（要做，不含底板）"),
        "gaps": (len(case["gaps"]), "判不了或缺数据的条数"),
    }
    if n_std := sum(b["count"] or 0 for b in case["bricks"] if b["kind"] == "标准件"):
        f["n_std"] = (n_std, "标准螺钉、销的件数（另购，已算在元件件数里；不是目录件也不是自研件）")
    if kt := case.get("kits"):                            # 小零件：换普通档载荷的结论也要说（ADR-0260 S9）
        x = kt["table"][kt["used"]]["普通档"]
        f["heavy_label"] = (x["label"], "同样这种砖、换成普通档（刀大、切得深）示意载荷时的结论，“校核结论”那段必须单独用一句说出来")
        f["heavy_s"] = (x["s"], "换成普通档载荷时，载荷能放大到几倍")
    if dr := case.get("drill"):                           # 按零件开孔的底板（ADR-0260 S11）
        std = case["plates"]["table"]["标准底板"] if case.get("plates") else None      # 模板直接用这种底板的，没有标准底板那套可比（ADR-0260 S18）
        f["plate_holes"] = (len(dr["holes"]), "底板是按这个零件专门开孔的（专用件，换零件要重做），板上开了几个孔")
        if std:
            f["std_s"] = (std["s"], f"改用标准孔距底板时载荷只能放大到几倍（结论{std['label'] or '判不了'}），所以才换按零件开孔的底板")
    if lh := case.get("load_height"):                    # 最高处不是平面，载荷没放在最高处（ADR-0260 S18）
        f["load_z"] = (lh["load_z_mm"], "示意切削载荷放在离底板多少毫米的平面上，“校核结论”那段必须单独用一句说：要在更高处加工得重算")
        f["top_z"] = (lh["top_z_mm"], "零件最高处离底板多少毫米（和 load_z 一起说）")
    if bd := case.get("bend"):                           # 支承钉受力、零件弯曲（ADR-0260 S12）
        f["pad_kn"] = (round(max(bd["pads_n"]) / 1000), "压板下面最重的一个支承钉大约要扛多少千牛；目录没给允许载荷，扛不扛得住判不了，“校核结论”那段必须说出来")
        if any(bd.get("pads_mpa") or []):
            top = max(m for m in bd["pads_mpa"] if m)
            f["pad_mpa"] = (top, "支承钉压在零件上的平均压强最高约多少兆帕，" + (
                "和 45 钢的屈服强度（约 355 兆帕）差不多甚至更高，会压出印子" if top >= 0.8 * STEEL45_YIELD_MPA else
                f"约是 45 钢屈服强度（约 355 兆帕）的 {top / STEEL45_YIELD_MPA * 100:.0f}%，不要说会压出印子；零件材料没给，换成软的材料要重看"))
        f["bend_mm"] = (round(bd["deflection_mm"], 2), "估算：压板按最大力压时，两个支承之间的零件往下弯多少毫米；只是估算，“校核结论”那段必须说出来")
        if bd.get("torque_ratio"):
            f["torque_pct"] = (round(bd["torque_ratio"] * 100), "拧紧力矩可以降到原来的百分之几仍够要求的倍数，弯曲也跟着变小")
    if need := next((b["count"] for b in case["bricks"] if b["id"].startswith("辅助支承")), None):
        f["aux_need"] = (need, "压板正下方要另加几个辅助支承，型号还没有；没有它们结论不成立，“校核结论”那段必须单独用一句说出来")
    for role, n in cm["by_role"].items():
        key = {"支承": "n_support", "定位": "n_locate", "压紧": "n_clamp", "辅助支承": "n_aux"}.get(role)
        if key:
            f[key] = (n, f"{role}接触数")
    return {k: {"value": v, "text": t} for k, (v, t) in f.items() if v is not None}


def _fmt(v) -> str:
    return f"{v:.3g}" if isinstance(v, float) else str(v)


def request(case: Mapping, history: list[dict], *, model: str = DEFAULT_MODEL) -> dict:
    fs = facts(case)
    lines = "\n".join(f"- {{{{{k}}}}} = {_fmt(v['value'])}（{v['text']}）" for k, v in fs.items())
    sk = "；".join(f"{e['role']} {e['count']}（{e['where']}）" for e in case["scheme_family"].get("skeleton") or [])
    steps = "\n".join(f"- {n}" for n in case.get("notes", [])) or "- 无"
    if case.get("side_clamps") == 0:
        sk += "（骨架是模板：这套实际没有装从侧面推零件的件，不要写有）"
    if _half_seat(case):
        sk += "（半圆座：上面镗出半圆槽、整片托住外圆的座；压瓦：扣在外圆顶上的半圆垫块。它们代替 V 形块，没有斜面，不要说成 V 形块）"
    gaps = "\n".join(f"- {g[:160]}" for g in case.get("gaps", [])[:8]) or "- 无"
    user = (f"零件：{NAME.get(case['part'], case['part'])}（{case['class']}）\n方案骨架：{sk}\n"
            f"方案怎么一步步改出来的：\n{steps}\n判不了、缺数据的：\n{gaps}\n\n事实表（写数和结论只能用这些占位符）：\n{lines}")
    for k, h in enumerate(history, 1):
        user += f"\n\n第 {k} 稿被退回：\n" + "\n".join(f"- {x}" for x in h["bad"]) + "\n请改一次，四段都重写。"
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM, "user": user, "tool": TOOL}


def _half_seat(case: Mapping) -> bool:
    return str(case["scheme_family"].get("template")).startswith("cradle-")


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[。！？；])", text) if s.strip()]


SUBJECT = re.compile(r"(这个方案|这套夹具|方案|它|零件|现在|目前|结果|最后|总的来看)[^，。；]{0,6}(示意)?(夹得住|夹不住|通过|不通过|过关)")


def check_sentence(s: str, fs: Mapping[str, dict], label: str, data_text: str = "") -> tuple[str, str]:
    """一句的结论：("ok" | "bad" | "human", 说明)。
    - 占位符不在表里、自己编的数（不在事实表也不在给 AI 的数据原文里）：退回；
    - 结论（主语是方案、零件，说夹得住 / 通过）与案例相反、或示意结论没带“示意”：退回；
    - 照抄数据原文里的数、提到夹得住 / 通过但不是在下结论（如“才会到夹不住的边界”“别的项出现不通过”）、
      标准编号和保证类的话：标“须人核对”"""
    keys = PLACE.findall(s)
    unknown = [k for k in keys if k not in fs]
    if unknown:
        return "bad", f"占位符不在事实表里：{'、'.join(unknown)}"
    bare = ALLOWED_DIGITS.sub("", PLACE.sub("", s))
    nums = re.findall(r"\d+(?:\.\d+)?", bare)
    quoted = False
    if nums:
        if not all(re.search(rf"(?<![\d.]){re.escape(n)}(?![\d.])", data_text) for n in nums):
            return "bad", "占位符以外写了数据里没有的数字（数一律用占位符）"
        quoted = True
    filled = PLACE.sub(lambda m: str(fs[m[1]]["value"]), s)
    if "heavy_label" in keys:                             # 说的是换普通档载荷的结论：由占位符代入，和小件档的结论分开说
        return ("human", "一句里说了两种载荷的结论：要人看一眼") if "label" in keys else ("ok", "已核对")
    concl = SUBJECT.search(filled)
    if concl:
        said = concl.group(0)
        if label.startswith("示意") and "示意" not in filled:
            return "bad", "下结论说“通过 / 夹得住”要带“示意”（这是示意结论）"
        if label == "示意不通过" and re.search(r"夹得住|(?<!不)通过|过关", said) and not re.search(r"不通过|夹不住", said):
            return "bad", "结论是示意不通过，句子说成了夹得住"
        if label == "示意通过" and re.search(r"夹不住|不通过", said):
            return "bad", "结论是示意通过，句子说成了夹不住"
    elif HOLD_SAID.search(filled) and "{{label}}" not in s.replace(" ", ""):
        return "human", "提到夹得住 / 通过，但不是用结论占位符下的结论：要人看一眼"
    if UNGROUNDED.search(s):
        return "human", "说到标准编号或保证类的话，事实表里没有依据"
    if quoted:
        return "human", "照抄了数据原文里的数（不在事实表里）：要人看一眼数对不对得上"
    return "ok", "已核对" if keys else "无数、无结论"


def audit(tool_input: Mapping, case: Mapping) -> dict:
    fs = facts(case)
    label = case["checks"].get("夹得住_结论") or ""
    data_text = "\n".join([*case.get("notes", []), *case.get("gaps", [])[:8]])
    secs = (tool_input or {}).get("sections") or []
    out, bad = [], []
    if [s.get("title") for s in secs] != list(SECTIONS):
        bad.append(f"四段的标题、顺序要是：{'、'.join(SECTIONS)}")
    for s in secs:
        rows = []
        for sent in _sentences(s.get("text", "")):
            st, why = check_sentence(sent, fs, label, data_text)
            filled = PLACE.sub(lambda m, fs=fs: _fmt(fs[m[1]]["value"]) if m[1] in fs else m[0], sent)
            rows.append({"text": filled, "status": st, "why": why})
            if st == "bad":
                bad.append(f"“{sent.strip()[:60]}”：{why}")
        out.append({"title": s.get("title"), "sentences": rows})
    if "heavy_label" in fs and not any("heavy_label" in PLACE.findall(s.get("text", "")) for s in secs):
        bad.append("没说换普通档载荷的结论：“校核结论”那段加一句，用 {{heavy_label}}")
    for k, what in (("pad_kn", "支承钉受力"), ("bend_mm", "零件弯曲估算")):
        if k in fs and not any(k in PLACE.findall(s.get("text", "")) for s in secs):
            bad.append(f"没说{what}：“校核结论”那段加一句，用 {{{{{k}}}}}")
    if "aux_need" in fs and not any("aux_need" in PLACE.findall(s.get("text", "")) for s in secs):
        bad.append("没说结论要靠辅助支承：“校核结论”那段加一句，用 {{aux_need}}，说明型号还没有、没有它们不成立")
    if case.get("side_clamps") == 0:                      # 骨架模板里有侧推，这套没装：不许说有（ADR-0260 S12）
        for s in secs:
            for sent in _sentences(s.get("text", "")):
                if SIDE_PUSH.search(sent) and not re.search(r"没有|没装|不用|不需要|没加|没用", sent):
                    bad.append(f"“{sent.strip()[:60]}”：这套夹具没有从侧面推零件的件，不能说有")
    if _half_seat(case):                                  # 半圆座不是 V 形块（ADR-0260 S26）
        for s in secs:
            for sent in _sentences(s.get("text", "")):
                if re.search(r"斜面|V ?形", sent) and not re.search(r"不是|代替|没有|不用|而不", sent):
                    bad.append(f"“{sent.strip()[:60]}”：这套用的是半圆座，整片托住外圆，没有 V 形块、斜面")
    return {"sections": out, "bad": bad}


def explain(part: str, client, *, model: str = DEFAULT_MODEL) -> dict:
    return explain_case(_read(CASES / part / "case.json"), client, model=model)


def explain_case(case: Mapping, client, *, model: str = DEFAULT_MODEL) -> dict:
    """给一份案例链写说明（七个案例，或送件的结果，ADR-0260 S17）"""
    part = case["part"]
    rounds, history = [], []
    for _ in range(2):
        r = client.complete(request(case, history, model=model))
        a = audit(r.get("tool_input") or {}, case)
        rounds.append({"provider": r.get("provider"), "model": r.get("model"), **a})
        if not a["bad"]:
            break
        history.append({"bad": a["bad"]})
    final = rounds[-1]
    return {"part": part, "rounds": rounds, "accepted": not final["bad"], "sections": final["sections"] if not final["bad"] else None,
            "human": sum(1 for s in final["sections"] for x in s["sentences"] if x["status"] == "human")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fixture_explain", description="AI 写夹具方案说明、程序逐句核对（ADR-0260 S6c）")
    ap.add_argument("part", nargs="?")
    ap.add_argument("--all", action="store_true", help="七个案例")
    ap.add_argument("-o", "--out", type=Path)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--record", action="store_true")
    ap.add_argument("--provider", choices=("claude", "deepseek"))
    ap.add_argument("--model", help="回放时请求里写的模型名（默认 Claude 的）")
    a = ap.parse_args(argv)
    if a.record:
        from assist.llm import GatewayClient

        client = GatewayClient(a.provider, record_dir=RECORDINGS_DIR)
        model = client.model
    else:
        from ingest.llm_extract import RecordedClient

        client, model = RecordedClient(Path(a.replay or RECORDINGS_DIR)), a.model or DEFAULT_MODEL
    parts = [c["part"] for c in _read(CASES / "cases.json")["cases"]] if a.all else [a.part]
    if not all(parts):
        ap.error("给一个案例零件名（如 wqls_l），或用 --all")
    results = []
    for p in parts:
        try:
            r = explain(p, client, model=model)
        except Exception as exc:  # noqa: BLE001  网关出错、回答被截断、模型没调工具：这个案例记为没写成
            r = {"part": p, "accepted": False, "error": str(exc)[:300]}
        results.append(r)
        print(f"{p}：{'通过核对' if r.get('accepted') else '没通过核对'}，{len(r.get('rounds', []))} 稿，须人核对 {r.get('human', '—')} 句"
              + (f"；出错 {r['error']}" if "error" in r else ""), file=sys.stderr)
    ok = sum(1 for r in results if r.get("accepted"))
    print(f"七个案例：{ok} 个说明通过逐句核对", file=sys.stderr)
    if a.out:
        a.out.write_text(json.dumps({"accepted": ok, "results": results}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
