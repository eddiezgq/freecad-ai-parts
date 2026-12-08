"""B1c 第 3 步：机壳工序数据的余量、工序尺寸链、覆盖、基准原则（ADR-0164 第 13.2.2 节“B1c-3 分方案”）。不用 FreeCAD、不用模型。

    python tools/process_hsg/build_chain.py      → examples/process/wqls_hsg_chain.json

输入：`examples/process/wqls_hsg_plan.json`（B1c-1）与它引用的三份零件要求。输出四张表（余量、图纸尺寸、覆盖、基准原则），
另汇总缺数据清单与没查的项；记下工序数据与零件要求的内容指纹，测试按指纹核对没有手改。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.process.chain import SECTION_TEXT, evaluate
from engine.process.check import content_sha256

PLAN = ROOT / "examples" / "process" / "wqls_hsg_plan.json"
OUT = ROOT / "examples" / "process" / "wqls_hsg_chain.json"


def build(plan: dict, reqs: dict) -> dict:
    rep = evaluate(plan, reqs)
    lack: dict[str, list[str]] = {}
    for r in rep.rows:
        for m in r.missing:
            lack.setdefault(m, []).append(f"{SECTION_TEXT[r.section]}：{r.item}")
    return {
        "what": "机壳余量、工序尺寸链、覆盖、基准原则（ADR-0164 第 13.2.2 节 B1c 第 3 步）",
        "plan_content_sha256": content_sha256(plan),
        "requirements_content_sha256": {w: content_sha256(d) for w, d in sorted(reqs.items())},
        "rule": "余量：Z_min ≤ 0 不通过、> 0 通过（只表示尺寸上余量为正）；名义余量与规程计划余量不一致提醒；"
                "图纸尺寸：工序公差带落在图纸公差带里通过，间接得到的按极值法算封闭环；覆盖：要有工步做出、有检验，"
                "只有零件要求写了检验方法的提醒；基准原则只提醒。待定项引到这一行的，通过、提醒改判不了",
        "status": rep.status,
        "counts": rep.counts(),
        "not_checked": rep.not_checked,
        "missing": [{"what": k, "rows": v} for k, v in lack.items()],
        "sections": {s: [r.to_dict() for r in rep.section(s)] for s in SECTION_TEXT},
    }


def main() -> None:
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    reqs = {w["id"]: json.loads((ROOT / w["requirements"]["path"]).read_text(encoding="utf-8")) for w in plan["workpieces"]}
    out = build(plan, reqs)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(out["status"], out["counts"])
    for s, rows in out["sections"].items():
        for r in rows:
            if r["status"] not in ("pass", "not_applicable"):
                print(s, r["status"], r.get("op", ""), r.get("step", ""), r["item"], "|", r["message"])


if __name__ == "__main__":
    main()
