"""送件结果的中文说明（ADR-0260 S17）：做成的沿用方案说明（fixture_explain，逐句核对）；做不成的讲卡在哪、库里补什么最划算。

做不成的那份，AI 只能讲程序给的原因：每条原因有编号，说到哪条就写占位符 {{g1}}，由程序代入原话；要补的件也只能从程序给的缺口里选。
程序核对（纯函数，不联网）：不许自己写数字；每条原因都要说到；没试完的不许说做不成；不许说改零件；建议要在清单里。没过核对就不放，页面照旧只有程序写的表。

命令：python -m assist.fixture_intake_explain --all [--record --provider deepseek] [-o result.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from assist import fixture_explain as FE

PROMPT_VERSION = "fixture-intake-explain/1"
ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "examples" / "fixtures" / "intake"
RECORDINGS_DIR = ROOT / "tests" / "recordings" / "fixture_intake_explain"
PLACE = re.compile(r"\{\{\s*(g\d+)\s*\}\}")
DIGITS = re.compile(r"3-2-1|V 形块")
GRADE = re.compile(r"(?<![A-Za-z0-9])[A-Z]\d{2,4}(?![\d.A-Za-z])")      # 材料牌号，如 Q235：是名字，不是数；只放过程序的原因里写了的那个
NUM = re.compile(r"\d|[一二两三四五六七八九十]+(倍|块|件|颗|秒|分钟|毫米|成)")
IMPOSSIBLE = re.compile(r"做不成|做不了|没有办法|不可能")
CHANGE_PART = re.compile(r"(改|修改|调整|换)(一下)?(这个)?零件")
KIND = {"part_file": "零件文件有问题", "part_size": "零件太大", "no_locating": "定不了位", "no_support_place": "支承没有落脚处", "no_clamp_place": "压板压不到", "missing_element": "库里缺件",
        "missing_data": "缺数据", "hold_short": "夹不住", "other_check": "别的检查没过", "part_crushed": "压板会把零件压坏", "time_limit": "到时间没搜完"}

SYSTEM = ("你是机床夹具设计工程师。程序给一个零件配夹具，没有配成。给你程序查出的原因（带编号）和库里能补的东西。写两小段中文给车间的人看："
          "第一段讲卡在哪，每条原因都要说到，说到时写它的占位符（如 {{g1}}，程序会换成这条原因的类名），再用大白话解释为什么这会让零件装不稳或压不住；"
          "第二段讲先补哪一样最划算、为什么，只能从给你的清单里选，用编号填在 pick 里；清单是空的，就说这不是补件能解决的，pick 填 0。"
          "规则：不许自己写数字；不许编原因；不许建议改零件；程序没搜完的（到时间停下）不许说做不成，要说还没有结论。每段两到三句，术语后面括号里解释。")
TOOL = {"name": "write_reason", "description": "提交说明", "input_schema": {"type": "object", "properties": {
    "why": {"type": "string", "description": "卡在哪，每条原因用占位符"}, "next": {"type": "string", "description": "先补哪一样"},
    "pick": {"type": "integer", "minimum": 0, "description": "选清单里第几样；清单空就填 0"}}, "required": ["why", "next", "pick"]}}


def needs(rec: Mapping) -> list[str]:
    return list(dict.fromkeys(g["need"] for g in rec["gaps"] if g.get("need")))


def request(rec: Mapping, history: list[dict], *, model: str) -> dict:
    gs = "\n".join(f"- {{{{g{k}}}}} = {KIND[g['kind']]}：{g['text']}" for k, g in enumerate(rec["gaps"], 1))
    ns = "\n".join(f"{k}. {n}" for k, n in enumerate(needs(rec), 1)) or "（空）"
    user = f"零件：{rec['part']['name']}\n程序的结论：{'到时间没搜完，还没有结论' if rec['verdict'] == 'timeout' else '没有配成'}\n原因：\n{gs}\n能补的清单：\n{ns}"
    for k, h in enumerate(history, 1):
        user += f"\n\n第 {k} 稿被退回：\n" + "\n".join(f"- {x}" for x in h["bad"]) + "\n请重写。"
    return {"model": model, "prompt_version": PROMPT_VERSION, "system": SYSTEM, "user": user, "tool": TOOL}


def audit(t: Mapping, rec: Mapping) -> dict:
    why, nxt, pick = str(t.get("why") or ""), str(t.get("next") or ""), t.get("pick")
    ns, n, bad = needs(rec), len(rec["gaps"]), []
    used = {int(k[1:]) for k in PLACE.findall(why + nxt)}
    if lost := [k for k in range(1, n + 1) if k not in used]:
        bad.append(f"没说到这几条原因：{'、'.join(f'{{{{g{k}}}}}' for k in lost)}")
    if any(k < 1 or k > n for k in used):
        bad.append("占位符不在原因里")
    known = {m for g in rec["gaps"] for m in GRADE.findall(g["text"])}
    for s in FE._sentences(why + nxt):
        if NUM.search(GRADE.sub(lambda m: "" if m[0] in known else m[0], DIGITS.sub("", PLACE.sub("", s)))):
            bad.append(f"“{s.strip()[:50]}”：自己写了数")
        if CHANGE_PART.search(s):
            bad.append(f"“{s.strip()[:50]}”：不许建议改零件")
        if rec["verdict"] == "timeout" and IMPOSSIBLE.search(s) and not re.search(r"不等于|不能说|还不能|不代表", s):
            bad.append(f"“{s.strip()[:50]}”：没搜完，不能说做不成")
    if not isinstance(pick, int) or not (0 if not ns else 1) <= pick <= len(ns):
        bad.append(f"pick 要在 {'1–' + str(len(ns)) if ns else '0'} 里")
    if not why.strip() or not nxt.strip():
        bad.append("两段都要写")
    fill = lambda s: PLACE.sub(lambda m: KIND[rec["gaps"][int(m[1][1:]) - 1]["kind"]] if 0 < int(m[1][1:]) <= n else m[0], s)
    row = lambda s: [{"text": x, "status": "ok", "why": "只用了程序给的原因"} for x in FE._sentences(fill(s))]
    return {"sections": [{"title": "卡在哪", "sentences": row(why)}, {"title": "先补什么", "sentences": row(nxt)}],
            "pick": ns[pick - 1] if ns and isinstance(pick, int) and 1 <= pick <= len(ns) else None, "bad": bad}


def explain(rec: Mapping, case: Mapping | None, client, *, model: str) -> dict:
    """一份送件结果的说明：{part, accepted, sections, rounds}"""
    if rec["verdict"] == "passed":
        return FE.explain_case(case, client, model=model)
    rounds, history = [], []
    for _ in range(3):
        r = client.complete(request(rec, history, model=model))
        a = audit(r.get("tool_input") or {}, rec)
        rounds.append({"provider": r.get("provider"), "model": r.get("model"), **a})
        if not a["bad"]:
            break
        history.append({"bad": a["bad"]})
    end = rounds[-1]
    return {"part": rec["id"], "rounds": rounds, "accepted": not end["bad"], "sections": end["sections"] if not end["bad"] else None, "pick": end["pick"], "human": 0}


def load(rid: str) -> tuple[dict, dict | None]:
    d = HOME / rid
    c = d / "case.json"
    return json.loads((d / "intake.json").read_text(encoding="utf-8")), json.loads(c.read_text(encoding="utf-8")) if c.exists() else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m assist.fixture_intake_explain")
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--provider", choices=("claude", "deepseek"))
    ap.add_argument("--model")
    a = ap.parse_args(argv)
    if a.record:
        from assist.llm import GatewayClient

        client = GatewayClient(a.provider, record_dir=RECORDINGS_DIR)
        model = client.model
    else:
        from ingest.llm_extract import RecordedClient

        client, model = RecordedClient(RECORDINGS_DIR), a.model or FE.DEFAULT_MODEL
    out = []
    for rid in sorted(p.parent.name for p in HOME.glob("*/intake.json")) if a.all else a.ids:
        try:
            r = explain(*load(rid), client, model=model)
        except Exception as exc:  # noqa: BLE001  网关出错、回答不合格式：这个零件记为没写成
            r = {"part": rid, "accepted": False, "error": str(exc)[:300]}
        out.append(r)
        print(f"{rid}：{'通过核对' if r['accepted'] else '没通过核对'}{'；' + r['error'] if 'error' in r else ''}", file=sys.stderr)
    if a.out:
        a.out.write_text(json.dumps({"accepted": sum(r["accepted"] for r in out), "results": out}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0 if all(r["accepted"] for r in out) else 1


if __name__ == "__main__":
    raise SystemExit(main())
