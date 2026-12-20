"""库总览的数据（ADR-0256 T3）：从 examples/fixtures/auto/ 的自动方案汇出两张表——
每个零件一行（大类、族、定位方式、装得上、夹得住、用时、卡在哪），每种元件一行（被哪些零件的方案用、用了几件）。

    python -m tools.fixture_m1.library_overview      → examples/fixtures/auto/overview_parts.json、overview_elements.json

只汇总已有结果，不判任何东西。
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
AUTO = ROOT / "examples" / "fixtures" / "auto"
WORD = {"pass": "通过", "warn": "通过（有提醒）", "fail": "不通过", "unknown": "判不了", None: "没拼"}
LIB = {"test": "真实底板 + 测试元件", "real": "公开库真实件"}


def _hold_text(h: dict, status) -> str:
    """夹得住：有示意标签用标签（ADR-0260 S2a）；F3 示意通过但别的项判不了时注明"""
    lab = h.get("label")
    if not lab:
        return WORD.get(status, status)
    note = h.get("label_note") or ("另有判不了的项" if status == "unknown" else "")
    return lab + (f"（{note}）" if note else "")


def _first(items: dict, key: str) -> str:
    it = items.get(key) or {}
    for lvl in ("fail", "unknown"):
        for f in it.get("findings", []):
            if f[0] == lvl:
                return f[1]
    return ""


def _name(cid: str) -> str:
    if cid.startswith("MADE-PIN-PLATE"):
        return "一面两销定位板（要做，自研）"
    if cid.startswith("MADE-DISC-PLATE"):
        return "盘套定位支承板（要做，自研）"
    if cid.startswith("MADE-CENTER-PIN"):
        return "定心销（要做，按孔配做）"
    if ".fap-design." in cid:                           # 自研族生成件：型号里有小数点，取整个型号
        return f"{cid.split('.fap-design.', 1)[1]}（要做，自研）"
    tail = cid.rsplit(".", 1)[-1]
    if ".fap-generated.cs-" in cid:
        return f"压板 {tail.split('-')[1]}（测试元件）"
    if "norelem" in cid:
        return f"诺瑞勒孔系底板 {tail}" if tail.startswith("01126") else f"诺瑞勒 {tail}"
    return tail


def build() -> tuple[list[dict], list[dict]]:
    summ = json.loads((AUTO / "summary.json").read_text(encoding="utf-8"))
    parts, use = [], defaultdict(lambda: defaultdict(list))
    for r in summ["parts"]:
        d = json.loads((AUTO / f"{r['part']}_auto.json").read_text(encoding="utf-8"))
        run = d["runs"].get("test", {})
        it = run.get("items", {})
        fit, hold = (it.get("装得上") or {}).get("status"), (it.get("夹得住") or {}).get("status")
        stuck = "；".join(d["auto"].get("why", [])) if not d["auto"]["ok"] else (_first(it, "装得上") if fit != "pass" else _first(it, "夹得住"))
        parts.append({"part": r["part"], "class": d["code"]["shape_name"], "family": d["code"]["family"],
                      "preferred": d["code"].get("preferred") or "", "mode": d["auto"].get("mode") or "",
                      "scheme": d["auto"].get("scheme_family") if d["auto"].get("scheme_used") else "",
                      "fit": WORD.get(fit, fit), "hold": _hold_text(it.get("夹得住") or {}, hold), "seconds": d["seconds"].get("合计"),
                      "stuck": stuck[:160]})
        for lib, rr in d["runs"].items():
            for cid, n in ((rr.get("assembly") or {}).get("bom") or {}).items():
                use[(lib, cid)]["parts"].append(r["part"])
                use[(lib, cid)]["n"].append(n)
    elems = [{"element": _name(cid), "id": cid, "library": LIB.get(lib, lib), "parts": len(v["parts"]), "pieces": sum(v["n"]),
              "used_by": "、".join(v["parts"])} for (lib, cid), v in sorted(use.items(), key=lambda kv: (-len(kv[1]["parts"]), kv[0]))]
    return parts, elems


def main() -> None:
    parts, elems = build()
    (AUTO / "overview_parts.json").write_text(json.dumps(parts, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (AUTO / "overview_elements.json").write_text(json.dumps(elems, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(parts), len(elems))


if __name__ == "__main__":
    main()
