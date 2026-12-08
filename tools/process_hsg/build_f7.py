"""B1c 第 2 步：机壳工序数据逐道算定位误差（ADR-0164 第 13.2.2 节“B1c-2 分方案”）。不用 FreeCAD、不用模型。

    python tools/process_hsg/build_f7.py      → examples/process/wqls_hsg_f7.json

输入：`examples/process/wqls_hsg_plan.json`（B1c-1）与它引用的三份零件要求。输出每条要求一行（工序、工步、分类、ΔD、概率法、
公差、占比、判定、各误差项与出处、缺什么），另汇总缺数据清单；记下工序数据与零件要求的内容指纹，测试按指纹核对没有手改。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.process.check import content_sha256
from engine.process.locating import evaluate

PLAN = ROOT / "examples" / "process" / "wqls_hsg_plan.json"
OUT = ROOT / "examples" / "process" / "wqls_hsg_f7.json"


def build(plan: dict, reqs: dict) -> dict:
    rep = evaluate(plan, reqs)
    lack: dict[str, list[str]] = {}
    for r in rep.rows:
        for m in r.missing:
            lack.setdefault(m, []).append(r.char)
    return {
        "what": "机壳逐道定位误差（ADR-0164 第 13.2.2 节 B1c 第 2 步）",
        "plan_content_sha256": content_sha256(plan),
        "requirements_content_sha256": {w: content_sha256(d) for w, d in sorted(reqs.items())},
        "rule": "ΔD ≤ T/3 通过、T/3 < ΔD ≤ T 提醒、ΔD > T 不通过（极值法，ADR-0164 第 13.2.1 节第 2 条）；概率法只作参考；"
                "机床、刀具、热漂移、分度、夹紧变形、夹具对机床的误差不是定位误差，不算",
        "status": rep.status,
        "counts": rep.counts(),
        "missing": [{"what": k, "chars": v} for k, v in lack.items()],
        "rows": [r.to_dict() for r in rep.rows],
    }


def main() -> None:
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    reqs = {w["id"]: json.loads((ROOT / w["requirements"]["path"]).read_text(encoding="utf-8")) for w in plan["workpieces"]}
    out = build(plan, reqs)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(out["status"], out["counts"])
    for r in out["rows"]:
        if r["class"] not in ("unrelated", "same_setup"):
            print(r["char"], r["op"], r["step"], r["class"], r["status"], r.get("delta_mm"), r.get("lower_mm"), r["message"])


if __name__ == "__main__":
    main()
