"""B1c 第 4 步 a：与问渠精度分析逐项对照、工序表、缺数据清单（ADR-0164 第 13.2.2 节“B1c-4 分方案”第 1 条）。不用 FreeCAD。

    python tools/process_hsg/build_b1c4.py <问渠仓库目录>     → examples/process/wqls_hsg_compare.json、wqls_hsg_sheet.json、
                                                               wqls_hsg_sheet.md、wqls_hsg_missing.json
    python tools/process_hsg/build_b1c4.py                    → 用对照记录里存的问渠摘录重算（测试用这个）

只读 B1c-1–3 的记录（工序数据、wqls_hsg_f7.json、wqls_hsg_chain.json）与零件要求，不重算定位误差和余量。问渠精度分析只摘录
`budgets` 与 `g51_record.scheme_III`，连同问渠提交号存进对照记录。
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.process.check import content_sha256

EX = ROOT / "examples" / "process"
PLAN, F7, CHAIN = EX / "wqls_hsg_plan.json", EX / "wqls_hsg_f7.json", EX / "wqls_hsg_chain.json"
COMPARE, SHEET, SHEET_MD, MISSING = (EX / "wqls_hsg_compare.json", EX / "wqls_hsg_sheet.json", EX / "wqls_hsg_sheet.md",
                                     EX / "wqls_hsg_missing.json")
WQ_FILE = "docs/设计/WQ-LS/G5/精度分析.json"

# 问渠预算名 → 本仓库特性（问渠特性号见零件要求出处）；测试核对两边公差相同
BUDGET_CHAR = {
    "压脚杆孔对针杆孔平行度 0.03/100": "u:C11",
    "针杆孔对旋梭轴孔 位置度 Ø0.05": "p:C1",
    "针杆孔对上轴孔 B 位置度 Ø0.05": "p:C2",
    "送布摆轴两孔同轴度 Ø0.04": "p:C32",
    "抬牙摆轴两孔同轴度 Ø0.03": "p:C35",
    "上轴前、后轴承孔同轴度 Ø0.02": "p:C7",
    "上轴中间轴套孔对公共轴线同轴度 Ø0.03": "p:C8",
    "下轴两孔同轴度 Ø0.02": "p:C12",
    "齿轮中心距 31.058 ± 0.015": "p:C16",
    "上轴中心高 262 ± 0.05（对 A）": "p:C9",
    "上轴对下轴平行度 0.03/300": "p:C18",
}
LOCATING, EXCLUDED, MACHINE = "locating", "excluded", "machine"
ITEM_CLASS_TEXT = {LOCATING: "定位误差（B1c-2 算的）", EXCLUDED: "对定误差、夹紧与弹性变形（B1c-2 规定不算）",
                   MACHINE: "机床、刀具、热漂移、分度（B4 精度预算算）"}
# 问渠误差项按名称归类：先查“不算的”，再查“定位”，其余是机床刀具；测试把全部 45 项的归类逐项钉住
_EXCLUDED_WORDS = ("夹紧变形", "弹性变形", "支承钉顶面对托盘")
_LOCATING_WORDS = ("塞规", "测头", "支承钉贴合", "涨销", "销间隙")
ASK_GROUP = {"问渠": "问渠（工艺、设计数据）", "铸造厂": "铸造厂", "program": "程序限制（本仓库）", "later": "本仓库后续步骤"}


def item_class(name: str) -> str:
    if any(w in name for w in _EXCLUDED_WORDS):
        return EXCLUDED
    if any(w in name for w in _LOCATING_WORDS):
        return LOCATING
    return MACHINE


def wq_commit(wq: Path) -> str:
    return subprocess.run(["git", "-C", str(wq), "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


def extract(doc: dict) -> dict:
    """问渠精度分析里本步用到的部分：11 项预算、合箱方案 III。"""
    return {"budgets": doc["budgets"], "scheme_III": doc["g51_record"]["scheme_III"]}


def _rss(xs) -> float:
    return math.sqrt(sum(x * x for x in xs))


def _tol(c: dict) -> float | None:
    if "tolerance_mm" in c:
        return float(c["tolerance_mm"])
    if "upper_mm" in c and "lower_mm" in c:
        return float(c["upper_mm"]) - float(c["lower_mm"])
    return None


# ---------------------------------------------------------------- 对照
def compare(ext: dict, f7: dict, reqs: dict) -> list[dict]:
    rows_by_char = {r["char"]: r for r in f7["rows"]}
    chars = {f"{w}:{c['id']}": c for w, d in reqs.items() for c in d["characteristics"]}
    out = []
    for name, b in ext["budgets"].items():
        cref = BUDGET_CHAR.get(name)
        row = {"budget": name, "char": cref}
        items = [{"name": it["name"], "kind": it["kind"], "range_mm": it["range"], "class": item_class(it["name"]),
                  "class_text": ITEM_CLASS_TEXT[item_class(it["name"])]} for it in b["items"]]
        row["wq"] = {"T_mm": b["T"], "sys_mm": b["sys"], "rand_mm": b["rand"], "total_mm": b["total"], "share": b["share"],
                     "items": items}
        loc = [it["range_mm"] for it in items if it["class"] == LOCATING]
        row["wq_locating_rss_mm"] = round(_rss(loc), 6) if loc else 0.0
        if cref is None or cref not in chars:
            row["note"] = "本仓库零件要求里没有对应特性"
            out.append(row)
            continue
        c = chars[cref]
        row["tol_mm"] = _tol(c)
        r = rows_by_char.get(cref)
        if r is None:
            row["note"] = "本仓库 F7 没有这一行（特性没有挂到工步）"
            out.append(row)
            continue
        ours = {k: r[k] for k in ("op", "step", "class", "class_text", "status", "delta_mm", "rss_mm", "lower_mm", "ratio")
                if k in r}
        row["ours"] = ours
        row["note"] = _why(row, r, loc)
        out.append(row)
    for cref, r in sorted(rows_by_char.items()):
        if r.get("delta_mm") and cref not in BUDGET_CHAR.values():
            out.append({"budget": None, "char": cref, "ours": {k: r[k] for k in ("op", "step", "class", "status", "delta_mm")},
                        "note": "本仓库算出了定位误差，问渠没做这一项的预算"})
    return out


def _why(row: dict, r: dict, loc: list[float]) -> str:
    cls = r["class"]
    if cls == "same_setup":
        return ("本仓库：同一次装夹，定位误差 0；问渠这一项" +
                ("也没有定位误差项，全是机床、刀具、热漂移等（B4 再算）" if not loc else "却列了定位误差项，要看"))
    if cls == "measured":
        d, s = r.get("delta_mm"), r.get("rss_mm")
        return (f"两边算同样的测点误差项：问渠按平方和 {row['wq_locating_rss_mm']:.4f}（外推放大按两测点系数平方和取一个数），"
                f"本仓库概率法 {s:.4f}（差 {abs(s - row['wq_locating_rss_mm']):.4f}，是外推系数取整的差）、极值法 {d:.4f}"
                "（两测点系数取绝对值相加）；判定本仓库用极值法")
    if cls == "coincident" and r.get("lower_mm") is not None:
        return (f"问渠把底面 A 平面度与支承贴合按 {row['wq_locating_rss_mm']:.3f} 估（4 点，取 0.02）；本仓库按 A2 规则平面度公差 "
                f"0.05 全用、各支承独立，下限已 {r['lower_mm']:.3f}，又缺支承位置与等高，判不了——差在平面度取值和支承数据")
    return f"本仓库分类：{r.get('class_text', cls)}"


def scheme_iii(ext: dict, f7: dict) -> dict:
    s = ext["scheme_III"]
    links = s.get("links", [])
    r = next((x for x in f7["rows"] if x["char"] == "p:C24"), None)
    return {"char": "p:C24", "wq": s, "wq_links_sum_half_mm": round(sum(x["half"] for x in links), 6),
            "ours": {k: r[k] for k in ("op", "step", "class", "status")} if r else None,
            "note": "合件 C24 在本仓库零件要求里只有文字（针板座哪几个面给检具定位问渠没写），F7 判不适用；问渠方案 III 四项半宽相加 "
                    f"{sum(x['half'] for x in links):.3f}，Ø 带约 {2 * sum(x['half'] for x in links):.3f}，占 Ø0.1 的 "
                    f"{2 * sum(x['half'] for x in links) / 0.1:.0%}——问渠补上基准后 B1c-4c 结构化再算"}


# ---------------------------------------------------------------- 工序表
def sheet(plan: dict, f7: dict, chain: dict) -> list[dict]:
    f7_by = {}
    for r in f7["rows"]:
        f7_by.setdefault((r["op"], r["setup"]), []).append(r)
    allow = {}
    for r in chain["sections"]["allowance"]:
        allow.setdefault(r.get("op"), []).append(r)
    rows = []
    for op in plan["operations"]:
        if not op.get("setups"):
            rows.append({"op": op["seq"], "workpiece": op["workpiece"], "name": op["name"], "kind": op["kind"],
                         "content": op.get("content", "")})
            continue
        for s in op["setups"]:
            locs = []
            for loc in s["locating"]:     # 粗基准：工序数据写明铸面的（B1c-1 已核对写得对不对）
                locs.append({"id": loc["id"], "method": loc["method"], "features": loc["features"],
                             "rough": loc.get("surface_state") == "as_cast"})
            made, dims = [], []
            for st in s["steps"]:
                for p in st.get("produces", []):
                    made.append(f"{p['feature']}（{p['state']}）")
                for d in st.get("process_dims", []):
                    if "upper_mm" in d:
                        dims.append(f"{d['id']} {d['nominal_mm']:g}（{d['upper_mm']:+g}/{d['lower_mm']:+g}）")
            f7rows = [{"char": r["char"], "step": r["step"], "class": r["class"], "status": r["status"],
                       **({"ratio": r["ratio"]} if "ratio" in r else {})} for r in f7_by.get((op["seq"], s["id"]), [])]
            steps = {st["id"] for st in s["steps"]}
            arows = [r for r in allow.get(op["seq"], []) if r.get("step") in steps]
            counts: dict[str, int] = {}
            for r in arows:
                counts[r["status"]] = counts.get(r["status"], 0) + 1
            rows.append({"op": op["seq"], "workpiece": op["workpiece"], "name": op["name"], "workstation": op.get("workstation", ""),
                         "fixture": op.get("fixture", ""), "setup": s["id"], "locating": locs,
                         "clamping": [{"method": c["method"], "at": c.get("at", [])} for c in s.get("clamping", [])],
                         "produces": made, "toleranced_dims": dims, "realizes": f7rows, "allowance": counts})
    return rows


STATUS_TEXT = {"pass": "通过", "warn": "提醒", "fail": "不通过", "unknown": "判不了", "not_applicable": "不适用"}


def sheet_md(rows: list[dict]) -> str:
    lines = ["# 机壳工序表（B1c 汇总，ADR-0164 第 13.2.2 节）", "",
             ("由 `tools/process_hsg/build_b1c4.py` 从 B1c-1–3 的记录生成，不要手改。定位误差占比 = 极值法 ΔD / 公差；"
              "“粗”表示这次装夹用铸面定位。"), ""]
    lines += ["| 工序 | 件 | 名称 | 装夹 | 定位 | 做出的要求（定位误差占比、判定） | 余量 |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        if "setup" not in r:
            lines.append(f"| {r['op']} | {r['workpiece']} | {r['name']} | — | {r['kind']} | — | — |")
            continue
        loc = "；".join(f"{x['method']} {'、'.join(x['features'])}{'（粗）' if x['rough'] else ''}" for x in r["locating"])
        shown = [x for x in r["realizes"] if x["class"] not in ("unrelated", "text")]
        rz = "；".join(f"{x['char']} {x['ratio']:.0%} {STATUS_TEXT[x['status']]}" if x.get("ratio") is not None
                       else f"{x['char']} {STATUS_TEXT[x['status']]}" for x in shown)
        n_other = len(r["realizes"]) - len(shown)
        rz = "；".join(t for t in (rz, f"另 {n_other} 条与定位无关或只有文字" if n_other else "") if t) or "—"
        al = "、".join(f"{STATUS_TEXT[k]} {v}" for k, v in sorted(r["allowance"].items())) or "—"
        lines.append(f"| {r['op']} | {r['workpiece']} | {r['name']} | {r['setup']} | {loc} | {rz} | {al} |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 缺数据清单
def missing(plan: dict, reqs: dict, f7: dict, chain: dict) -> list[dict]:
    out: list[dict] = []
    for q in plan.get("open_questions", []):
        out.append({"group": "问渠" if "问渠" in q.get("ask", "") else q.get("ask", ""), "what": f"工序数据待定项 {q['id']}：{q['text']}",
                    "from": "B1c-1", "affects": q.get("refs", []) + [f"工序 {o}" for o in q.get("operations", [])]})
    for w, d in sorted(reqs.items()):
        for q in d.get("open_questions", []):
            ask = q.get("ask", "")
            g = "铸造厂" if "铸造厂" in ask else "问渠" if "问渠" in ask else ask
            out.append({"group": g, "what": f"零件要求 {w} 待定项 {q['id']}：{q['text']}", "from": "B1a",
                        "affects": [f"{w}:{c}" for c in q.get("characteristics", [])]})
    seen: dict[str, dict] = {}
    for r in f7["rows"]:
        for m in r.get("missing", []):
            what = f"工序 {r['op']} 装夹 {r['setup']} {m}" if m.startswith("定位") else m
            grp = "program" if "本步算不了" in m else "问渠"
            seen.setdefault(what, {"group": grp, "what": what, "from": "B1c-2", "affects": []})["affects"].append(r["char"])
    for m in chain.get("missing", []):
        seen.setdefault(m["what"], {"group": "问渠", "what": m["what"], "from": "B1c-3", "affects": []})["affects"] += m["rows"]
    grouped: dict[tuple, dict] = {}       # “要素：缺什么”同一件事合成一条，列出各要素
    for x in seen.values():
        head, sep, rest = x["what"].partition("：")
        key = (x["from"], rest) if sep and ":" in head else (x["from"], x["what"])
        g = grouped.setdefault(key, {"group": x["group"], "what": key[1], "from": x["from"], "features": [], "affects": []})
        if sep and ":" in head:
            g["features"].append(head)
        g["affects"] += [a for a in x["affects"] if a not in g["affects"]]
    out += list(grouped.values())
    for t in chain.get("not_checked", []):
        if t.startswith("零件要求"):        # 零件要求的待定项上面已列
            continue
        g = "program" if "程序" in t else "铸造厂" if "铸造厂" in t or "毛坯余量" in t else "later"
        out.append({"group": g, "what": t, "from": "B1c-3（没查的项）", "affects": []})
    for x in out:
        x["group_text"] = ASK_GROUP.get(x["group"], x["group"])
    return out


# ---------------------------------------------------------------- 生成
def build(ext: dict, wq_ref: str) -> dict[str, object]:
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    reqs = {w["id"]: json.loads((ROOT / w["requirements"]["path"]).read_text(encoding="utf-8")) for w in plan["workpieces"]}
    f7 = json.loads(F7.read_text(encoding="utf-8"))
    chain = json.loads(CHAIN.read_text(encoding="utf-8"))
    src = {"plan_content_sha256": content_sha256(plan), "f7_content_sha256": content_sha256(f7),
           "chain_content_sha256": content_sha256(chain)}
    rows = sheet(plan, f7, chain)
    return {
        "compare": {"what": "与问渠精度分析逐项对照（ADR-0164 第 13.2.2 节 B1c-4a）", "wenquest": wq_ref, **src,
                    "rule": "问渠：sys 直接相加、rand 平方和开方、合计 = sys + rand；本仓库 F7 只算定位误差，极值法判、概率法参考。"
                            "两边不是同一个量，只并列、说差在哪，不判谁对",
                    "extract": ext, "rows": compare(ext, f7, reqs), "scheme_III": scheme_iii(ext, f7)},
        "sheet": {"what": "机壳工序表（B1c 汇总）", **src, "rows": rows},
        "sheet_md": sheet_md(rows),
        "missing": {"what": "机壳缺数据清单（B1a、B1c-1–3 合并）", **src, "items": missing(plan, reqs, f7, chain)},
    }


def write(out: dict) -> None:
    COMPARE.write_text(json.dumps(out["compare"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    SHEET.write_text(json.dumps(out["sheet"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    SHEET_MD.write_text(out["sheet_md"], encoding="utf-8")
    MISSING.write_text(json.dumps(out["missing"], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> None:
    if len(sys.argv) > 1:
        wq = Path(sys.argv[1])
        ext = extract(json.loads((wq / WQ_FILE).read_text(encoding="utf-8")))
        ref = f"问渠 {wq_commit(wq)} {WQ_FILE}"
    else:
        old = json.loads(COMPARE.read_text(encoding="utf-8"))
        ext, ref = old["extract"], old["wenquest"]
    out = build(ext, ref)
    write(out)
    for r in out["compare"]["rows"]:
        print(r["budget"], r["char"], r.get("ours", {}).get("class"), r.get("wq_locating_rss_mm"), "|", r.get("note", ""))
    print(out["compare"]["scheme_III"]["note"])
    print(len(out["missing"]["items"]), "条缺数据")


if __name__ == "__main__":
    main()
