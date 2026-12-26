"""送件总表（ADR-0260 S17）：送过的零件各是什么结果；库里先补什么（按等着它的零件数排）；进库后零件族重算；每个旧方案被套用几次。

    python -m tools.fixture_m1.intake_index        # 写 examples/fixtures/intake/{index.json,README.md}

只读送件记录和几何，不重新算方案。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import clampcode as C
from engine.fixture import matrices as M
from engine.fixture import partfamily as PF
from tools.fixture_m1 import intake as I
from tools.fixture_m1.part_families import corpus

WORD = {"passed": "示意通过", "failed": "做不成", "timeout": "还没有结论", "rejected": "零件收不了"}
ROUTE = {"same_part": "直接用旧方案", "reuse": "改旧方案", "scratch": "从头搜", "none": "没走到"}


def needs(records) -> list[dict]:
    """缺什么、哪些零件等着：等的零件多的在前"""
    out: dict[str, set] = {}
    for r in records:
        for g in r.get("gaps", []):
            if g.get("need"):
                out.setdefault(g["need"], set()).add(r["id"])
    return [{"need": k, "parts": sorted(v)} for k, v in sorted(out.items(), key=lambda kv: (-len(kv[1]), kv[0]))]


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
            "needs": needs(records), "usage": I.usage(records),
            "families": [f for f in PF.families(coded) if len(f["members"]) > 1 and new & set(f["members"])]}


def markdown(d: dict) -> str:
    n = {k: sum(p["verdict"] == k for p in d["parts"]) for k in WORD}
    o = ["# 送件总表", "", f"共 {len(d['parts'])} 件：" + "，".join(f"{WORD[k]} {v}" for k, v in n.items() if v) + "。切削载荷是示意值。由 `python -m tools.fixture_m1.intake_index` 生成。", "",
         "| 零件 | 结果 | 走哪条路 | 用时，秒 |", "|---|---|---|---|"]
    o += [f"| {p['id']} | {WORD[p['verdict']]}{'，但要另配库里没有的件' if p['verdict'] == 'passed' and p['gaps'] else ''} | {ROUTE[p['route']]} | {p['seconds']:.0f} |" for p in d["parts"]]
    o += ["", "## 先补什么", "", "| 要补的 | 等着它的零件 |", "|---|---|"] + [f"| {x['need']} | {len(x['parts'])} 件：{'、'.join(x['parts'])} |" for x in d["needs"]]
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
