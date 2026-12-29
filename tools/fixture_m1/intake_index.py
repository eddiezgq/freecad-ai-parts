"""送件总表（ADR-0260 S17）：送过的零件各是什么结果；库里先补什么（按等着它的零件数排）；进库后零件族重算；每个旧方案被套用几次。

    python -m tools.fixture_m1.intake_index        # 写 examples/fixtures/intake/{index.json,README.md}

只读送件记录和几何，不重新算方案。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import clampcode as C
from engine.fixture import matrices as M
from engine.fixture import partfamily as PF
from tools.fixture_m1 import intake as I
from tools.fixture_m1.part_families import corpus

WORD = {"passed": "示意通过", "unsuited": "不适合压板夹具", "crushed": "夹得住，但会压坏", "failed": "做不成", "timeout": "还没有结论", "rejected": "零件收不了"}
ROUTE = {"same_part": "直接用旧方案", "reuse": "改旧方案", "template": "套模板", "scratch": "从头搜", "shelf": "先用现成的", "none": "没走到"}


def needs(records) -> list[dict]:
    """缺什么、哪些零件等着：等的零件多的在前。不适合压板夹具的不等"""
    out: dict[str, set] = {}
    for r in records:
        for g in r.get("gaps", []):
            if g.get("need") and r["verdict"] != "unsuited":
                out.setdefault(g["need"], set()).add(r["id"])
    return [{"need": k, "parts": sorted(v)} for k, v in sorted(out.items(), key=lambda kv: (-len(kv[1]), kv[0]))]


WHY = (("加工的面", "加工面被压着或没朝上"), ("钳口|平口钳", "没有能用平口钳夹的一对侧面"), ("卡盘|爪", "没有卡盘能抱的圆柱面"), ("压出印子", "会压出印子"), ("底面是毛坯", "底面是毛坯"), ("没有两个互相垂直", "没有两个互相垂直的外侧面"), ("没有认出|没有够大|没有两段够长", "没有这族模板要的面"), ("没有在零件中间", "中间没有能插销的孔"), ("没有两个能插销", "底面上没有两个能插销的孔"), ("围不住", "压板伸不进来或围不住重心"), ("会翻", "放上去会翻"), ("扳手", "支承之间留不出扳手的地方"),
       ("支承点|压紧点|支承钉", "找不到下面是实体的压紧点"), ("压板", "压板没地方放"), ("夹得住", "夹不住"), ("底板", "底板装不下"), ("挡块|侧面|V 形块|定位盘|孔|外圆", "侧面或圆柱面上靠不住"))


def fits(records) -> list[dict]:
    """每族模板：套上哪几件，套不上的按卡在哪归类（第一条原因算）。以后先做哪族新模板看这张表（ADR-0260 S20）"""
    out = []
    for k, name in I.TEMPLATES.items():
        d: dict = {"family": k, "name": name, "passed": [], "failed": {}, "no_answer": []}
        for r in records:
            for t in r.get("templates", []):
                if t["family"] != k:
                    continue
                if t["outcome"] == "passed":
                    d["passed"].append(r["id"])
                elif t["outcome"] == "failed":
                    d["failed"].setdefault(next((w for rx, w in WHY if re.search(rx, t["why"][0])), "别的原因"), []).append(r["id"])
                else:
                    d["no_answer"].append(r["id"])
        d["failed"] = dict(sorted(d["failed"].items(), key=lambda kv: (-len(kv[1]), kv[0])))
        out.append(d)
    return out


RERUN = ROOT / "examples/fixtures/intake-s20"             # S20 用空库把 12 件重送一遍的送件记录：只作证据，方案不进库


def index(records) -> dict:
    parts = {n: g for n, g, _ in corpus()} | {r["id"]: r["part"]["geometry"] for r in records if r["part"].get("geometry")}
    coded = {}
    for n, p in parts.items():
        g = json.loads((ROOT / p).read_text(encoding="utf-8"))
        coded[n] = (C.code(g), PF.fingerprint(M.part_matrix(g)))
    new = {r["id"] for r in records}
    return {"format": "fixture-intake-index/1",
            "parts": [{"id": r["id"], "step": r["part"]["step"], "verdict": r["verdict"], "route": r["route"], "seconds": r["seconds"]["合计"],
                       "gaps": [g["kind"] for g in r.get("gaps", [])]} for r in records],
            "needs": needs(records), "usage": I.usage(records), "templates": fits(list(({r["id"]: r for p in sorted(RERUN.glob("*.json")) for r in [json.loads(p.read_text(encoding="utf-8"))]} | {r["id"]: r for r in records if r.get("templates")}).values())),
            "families": [f for f in PF.families(coded) if len(f["members"]) > 1 and new & set(f["members"])]}


def markdown(d: dict) -> str:
    n = {k: sum(p["verdict"] == k for p in d["parts"]) for k in WORD}
    o = ["# 送件总表", "", f"共 {len(d['parts'])} 件：" + "，".join(f"{WORD[k]} {v}" for k, v in n.items() if v) + "。切削载荷是示意值。由 `python -m tools.fixture_m1.intake_index` 生成。", "",
         "| 零件 | 结果 | 走哪条路 | 用时，秒 |", "|---|---|---|---|"]
    o += [f"| {p['id']} | {WORD[p['verdict']]}{'，但要另配库里没有的件' if p['verdict'] == 'passed' and p['gaps'] else ''} | {ROUTE[p['route']]} | {p['seconds']:.0f} |" for p in d["parts"]]
    o += ["", "## 先补什么", "", "| 要补的 | 等着它的零件 |", "|---|---|"] + [f"| {x['need']} | {len(x['parts'])} 件：{'、'.join(x['parts'])} |" for x in d["needs"]]
    if any(t["passed"] or t["failed"] for t in d.get("templates", [])):
        o += ["", "## 模板套得上谁", "", "| 模板 | 套上了 | 套不上，卡在哪 |", "|---|---|---|"]
        o += [f"| {t['name']} | {'、'.join(t['passed']) or '—'} | {'；'.join(w + f' {len(v)} 件（' + '、'.join(v) + '）' for w, v in t['failed'].items()) or '—'} |" for t in d["templates"]]
    o += ["", "## 旧方案被套用", "", "| 旧方案 | 试过 | 成了 | 到时间停下 |", "|---|---|---|---|"] + [f"| {k} | {v['tried']} | {v['passed']} | {v['timeout']} |" for k, v in d["usage"].items()]
    o += ["", "## 新零件归进的族", "", *([f"- {'、'.join(f['members'])}" for f in d["families"]] or ["没有：新零件各自成族"])]
    return "\n".join(o) + "\n"


def main() -> int:
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(I.HOME.glob("*/intake.json"))]
    d = index(recs)
    (I.HOME / "index.json").write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (I.HOME / "README.md").write_text(markdown(d), encoding="utf-8")
    print(markdown(d))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
