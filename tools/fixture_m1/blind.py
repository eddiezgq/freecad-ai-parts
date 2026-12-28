"""盲测成绩单（ADR-0260 S25）：把一批送件结果汇成一张表。

    python -m tools.fixture_m1.blind <名单.json> <输出.json>

过关的标准和送件一样：夹得住、压不坏都过。到时间没搜完、没有结论单独记，不算过关，也不算做不成。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOME = ROOT / "examples/fixtures/intake"


def row(p: dict, home: Path = HOME) -> dict:
    r = json.loads((home / p["id"] / "intake.json").read_text(encoding="utf-8"))
    crush = (r.get("crush") or {}).get("status")
    return {"id": p["id"], "kind": p["kind"], "verdict": r["verdict"], "route": r["route"], "crush": crush, "seconds": r["seconds"]["合计"],
            "templates": [{k: t[k] for k in ("family", "outcome", "s_star", "torque", "why") if t.get(k)} for t in r.get("templates", [])], "gaps": r.get("gaps", [])}


def main() -> int:
    lst = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["parts"]
    rows = [row(p) for p in lst]
    kinds = {}
    for x in rows:
        k = kinds.setdefault(x["kind"], [0, 0])
        k[0] += x["verdict"] == "passed"
        k[1] += 1
    Path(sys.argv[2]).write_text(json.dumps({"passed": sum(k[0] for k in kinds.values()), "of": len(rows), "by_kind": {k: f"{a}/{b}" for k, (a, b) in kinds.items()}, "parts": rows}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print({k: f"{a}/{b}" for k, (a, b) in kinds.items()}, sum(k[0] for k in kinds.values()), "/", len(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
