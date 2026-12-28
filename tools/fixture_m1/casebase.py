"""案例卡（ADR-0260 S28）：由零件 × 夹法矩阵生成；另做留一法自考。

    python -m tools.fixture_m1.casebase            # 写 examples/fixtures/casebase/{cards.json,README.md}

一张卡 = 零件特征 + 十族模板各自行不行（几倍、力矩范围、用几件、不行卡在哪）。不重新算方案。
留一法：每次藏起一个零件，用其余的卡猜它该先试哪族，和“总猜最常见的那族”“固定次序”比。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import casebase as B
from tools.fixture_m1 import intake as I
from tools.fixture_m1.methods import HOME as METHODS

OUT = I.CARDS
FAMS = list(I.TEMPLATES)


def card(d: dict) -> dict:
    g = json.loads((ROOT / d["geometry"]).read_text(encoding="utf-8"))
    ms = {r["family"]: {k: r[k] for k in ("outcome", "s_star", "torque", "pieces", "made") if r.get(k) is not None} | ({"why": r["why"][0]} if r.get("why") else {}) for r in d["methods"]}
    return {"id": d["id"], "step_sha256": g["step_sha256"], "geometry": d["geometry"], "features": B.features(g), "methods": ms}


def works(c: dict) -> list[str]:
    return [f for f, m in c["methods"].items() if m["outcome"] == "passed"]


def tries(order: list[str], c: dict) -> int | None:
    """照这个先后试到第几族才成；一族都不成是 None"""
    ok = works(c)
    return next((i + 1 for i, f in enumerate(order) if f in ok), None)


def leave_one_out(cards: list[dict], k: int = B.K) -> dict:
    """只数至少有一族行得通的零件"""
    rows = []
    for c in cards:
        if not works(c):
            continue
        rest = [x for x in cards if x["id"] != c["id"] and x["step_sha256"] != c["step_sha256"]]
        near = B.nearest(c["features"], rest, k)
        got = [p.family for p in B.vote(near, rest, FAMS)]
        n = {f: sum(f in works(x) for x in rest) for f in FAMS}
        common = sorted(FAMS, key=lambda f: (-n[f], FAMS.index(f)))
        rows.append({"id": c["id"], "works": works(c), "first": got[0], "near": [x.id for x in near[:3]], "tries": {"cases": tries(got, c), "common": tries(common, c), "fixed": tries(FAMS, c)}})
    m = len(rows)
    say = lambda key: {"first": sum(r["tries"][key] == 1 for r in rows), "top3": sum(r["tries"][key] <= 3 for r in rows), "mean_tries": round(sum(r["tries"][key] for r in rows) / m, 2)}
    return {"parts": m, **{key: say(key) for key in ("cases", "common", "fixed")}, "rows": rows}


def markdown(cards: list[dict], t: dict) -> str:
    word = {"passed": "行", "failed": "—", "crushed": "会压坏", "unknown": "没结论", "timeout": "没搜完", "error": "出错"}
    say = lambda m: "" if not m else (f"**{m['s_star']:.3g}**" if m["outcome"] == "passed" else word[m["outcome"]] + (f" {m['s_star']:.3g}" if m.get("s_star") else ""))
    o = ["# 案例库", "", f"{len(cards)} 个零件，每件把 {len(FAMS)} 族模板全套一遍；{t['parts']} 件至少有一族行得通。粗体是夹得住的倍数（载荷是示意值）。由 `python -m tools.fixture_m1.casebase` 生成。", "",
         "## 零件 × 夹法", "", "| 零件 | " + " | ".join(I.TEMPLATES.values()) + " |", "|---|" + "---|" * len(FAMS)]
    o += [f"| {c['id']} | " + " | ".join(say(c["methods"].get(f)) for f in FAMS) + " |" for c in cards]
    name = {"cases": "先找像的案例", "common": "总猜最常见的那族", "fixed": "固定次序"}
    o += ["", "## 留一法自考", "", f"藏起一个零件，用其余的猜它先试哪族（{t['parts']} 件）。", "", "| 办法 | 第一猜就行 | 前三猜里有 | 平均试几族 |", "|---|---|---|---|"]
    o += [f"| {name[k]} | {t[k]['first']} | {t[k]['top3']} | {t[k]['mean_tries']} |" for k in name]
    return "\n".join(o) + "\n"


def build() -> tuple[list[dict], dict]:
    cards = [card(json.loads(p.read_text(encoding="utf-8"))) for p in sorted(METHODS.glob("*.json"))]
    return cards, leave_one_out(cards)


def main() -> int:
    cards, t = build()
    I._write(OUT, {"format": "fixture-casebase/1", "cards": cards})
    I._write(OUT.parent / "loo.json", t)
    (OUT.parent / "README.md").write_text(markdown(cards, t), encoding="utf-8")
    print({k: t[k] for k in ("parts", "cases", "common", "fixed")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
