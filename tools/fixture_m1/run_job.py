"""M1（ADR-0164 第 14 节）：按作业文件在真实零件上拼组合夹具、出可行性五项。不用 FreeCAD。

    python -m tools.fixture_m1.run_job examples/fixtures/m1/wqls_l_op10.json [输出.json]

每种元件库各拼一次：只用公开库里的真实件（看缺什么）；真实底板 ＋ 测试元件（看拼装和校核走得通）；
真实底板 ＋ 真实支承钉 ＋ 测试挡块、压板（M1b：底面支承换成真实件）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from assist import fixture_design as D
from engine.fixture import realpart as R
from engine.result import FAIL, PASS, UNKNOWN, WARN

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "data" / "library" / "fixture_element"
REAL_STOCK = 6              # 公开库真实件每种按 6 件算（只为拼装搜索，不是库存数据；ADR-0215 侧压后可调挡块定位 3 件、侧压 3 件）
WORD = {PASS: "通过", WARN: "提醒", FAIL: "不通过", UNKNOWN: "判不了", "not_applicable": "不适用"}


def real_library():
    comps = {}
    for f in sorted(LIB.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        comps[d["id"]] = d
    plates = [c for c in comps.values() if c["params"]["element_kind"]["value"] == "base_plate"]
    others = {k: c for k, c in comps.items() if c["params"]["element_kind"]["value"] != "base_plate"}
    return plates, others


def load(job_path: Path):
    job = json.loads(job_path.read_text(encoding="utf-8"))
    geom = R.Geometry.from_dict(json.loads((ROOT / job["geometry"]).read_text(encoding="utf-8")), job["note"])
    req = json.loads((ROOT / job["requirements"]).read_text(encoding="utf-8"))
    plan = json.loads((ROOT / job["plan"]).read_text(encoding="utf-8"))
    feats = {f["id"]: f for f in req["features"]}
    feats.update({a["id"]: a for a in plan.get("aux_features", []) if a["workpiece"] == job["workpiece"]})
    op = next(o for o in plan["operations"] if o["seq"] == job["operation"])
    setup = next(s for s in op["setups"] if s["id"] == job["setup"])
    s = job["settings"]
    v = lambda k: s[k]["value"] if k in s else None
    rj = R.Job(v("edge_margin_mm"), v("clamp_margin_mm"), v("clamp_count"),
               {k: x["value"] for k, x in s.get("tool_radius_mm", {}).items()}, float(v("slide_mm") or 0.0))
    return job, geom, setup, feats, rj


def run(job_path: Path, adopt: bool = True, only: str | None = None) -> dict:
    """adopt：采用补件决策（ADR-0218 S6，默认）；only：只跑这一套库（测试用）"""
    job, geom, setup, feats, rj = load(job_path)
    real_plates, real_comps = real_library()
    out = {"job": str(job_path.relative_to(ROOT)), "note": job["note"], "step_sha256": geom.step_sha256, "runs": {}}
    for key, lib in job["libraries"].items():
        if only is not None and key != only:
            continue
        if key == "real":
            plates, comps, stock = real_plates, real_comps, {k: REAL_STOCK for k in real_comps}
        else:
            _, stock, comps, _ = D.load_stock(ROOT / lib["stock"])
            plates = real_plates
            if "test_kinds" in lib:            # 只留测试库里这几类，其余换成公开库的真实件
                comps = {k: c for k, c in comps.items() if c["params"]["element_kind"]["value"] in lib["test_kinds"]}
                stock = {k: n for k, n in stock.items() if k in comps}
            for k, c in real_comps.items():
                if c["params"]["element_kind"]["value"] in lib.get("real_kinds", ()):
                    comps[k], stock[k] = c, REAL_STOCK
            have = {c["params"]["element_kind"]["value"] for c in comps.values()}
            if bad := [k for k in (*lib.get("test_kinds", ()), *lib.get("real_kinds", ())) if k not in have]:
                raise ValueError(f"元件库 {key}：没有这几类元件 {bad}（类别写错或库里没有）")
        # 缺口反推（ADR-0218 S1）的候选：公开库里库存以外的真实件，加上作业指定的候选文件（ADR-0222 C3：测试目录侧压器）
        cands = {k: c for k, c in real_comps.items() if k not in comps}
        for f in lib.get("candidates", ()):
            c = json.loads((ROOT / f).read_text(encoding="utf-8"))
            cands[c["id"]] = c
        res = R.run(geom, setup, feats, rj, plates, stock, comps, candidates=cands, adopt=adopt)
        out["runs"][key] = to_dict(res, lib["text"])
    return out


def to_dict(res: R.Result, text: str) -> dict:
    a = res.assembly
    d = {"library": text, "verdict": R.verdict(res), "datums": [[x, f"F{i}"] for x, i in res.datums],
         "points": [[n, list(p)] for n, p in res.points], "clamp_faces": [f"F{i}" for i in res.clamp_faces],
         "machined": [f"F{i}" for i in res.machined], "rotation": res.rotation,
         "items": {k: {"status": r.status, "findings": [[f.status, f.message] for f in r.findings]} for k, r in res.items.items()},
         "notes": res.notes}
    if a is not None:
        d["assembly"] = {"status": a.status, "plate": a.plate, "pose": a.pose, "bom": a.bom, "steps": a.steps, "stuck": a.stuck,
                         "notes": a.notes, "contacts": [[n, list(p), list(q)] for n, p, q in a.contacts],
                         "columns": [{"target": c.target, "cell": list(c.cell), "rot": c.rot,
                                      "parts": [{"id": p.elem.comp_id, "kind": p.elem.kind, "dims": [p.elem.L, p.elem.W, p.elem.H], "origin": list(p.origin), "rot": p.rot}
                                                for p in c.parts],
                                      "press": list(c.press) if c.press else None,
                                      "press_dir": list(c.press_dir) if c.press else None,
                                      "contact": list(c.contact) if c.contact else None}
                                     for c in a.columns]}
    if res.bom_lines:                                   # 最终夹具的元件清单按来源分（ADR-0218 S6）
        d["bom_lines"] = res.bom_lines
    if res.adopted is not None:
        d["adopted"] = {"route": res.adopted.route, "comp": res.adopted.comp_id, "new_pieces": res.adopted.new_pieces}
        lo = res.located_only
        d["located_only"] = None if lo is None else {"status": lo.status, "plate": lo.plate, "bom": lo.bom}
    d["keepout"] = [[list(b.lo), list(b.hi)] for b in res.keepout]
    if res.gap is not None:
        d["gap"] = {"needs": [{"point": n.point, "push": list(n.push), "contact": list(n.contact), "height_mm": n.height_mm,
                               "room_mm": n.room_mm, "interface": n.interface, "force": n.force} for n in res.gap.needs],
                    "supplied": [[c, t] for c, t in res.gap.supplied], "ok_with": res.gap.ok_with,
                    "design_why": res.gap.design_why, "design": res.gap.design,
                    "plated": [[cid, a is not None, t, [c["id"] for c in mp]] for cid, a, t, mp in res.gap.plated],
                    "decision": None if res.gap.decision is None else {
                        "choice": None if res.gap.decision.choice is None else {
                            "route": res.gap.decision.choice.route, "comp": res.gap.decision.choice.comp_id,
                            "new_pieces": res.gap.decision.choice.new_pieces},
                        "reason": res.gap.decision.reason,
                        "options": [[o.route, o.comp_id, o.ok, o.new_pieces, o.total_pieces] for o in res.gap.decision.options]}}
    return d


def text(rec: dict) -> str:
    lines = [rec["note"]]
    for r in rec["runs"].values():
        lines.append(f"\n== {r['library']} → 结论 {WORD.get(r['verdict'], r['verdict'])}")
        for k, it in r["items"].items():
            lines.append(f"  {k}：{WORD.get(it['status'], it['status'])}")
            for st, m in it["findings"]:
                if st != PASS:
                    lines.append(f"     [{WORD.get(st, st)}] {m}")
        a = r.get("assembly")
        if a:
            lines.append(f"  拼装：{a['status']}，底板 {a['plate']}，元件 {sum(a['bom'].values()) if a['bom'] else 0} 件")
            for k, why in (a.get("stuck") or {}).items():
                lines.append(f"     卡在 {k}：{why}")
    return "\n".join(lines)


def _short(cid: str) -> str:
    parts = cid.split(".", 2)
    return parts[2] if len(parts) == 3 else cid


def solution_md(rec: dict) -> str:
    """方案书（ADR-0218 S6）：每套元件库一节——结论、元件清单（按来源）、拼装步骤、可行性六项、判不了的缺什么。
    全部取自记录（同一套确定性计算），这里只排版"""
    out = [f"# 夹具方案书：{rec['job']}", "", rec["note"], "",
           f"零件模型指纹 `{rec['step_sha256']}`。本文件由 `tools/fixture_m1/run_job.py` 从记录生成，不手改。", ""]
    for key, r in rec["runs"].items():
        out += [f"## {key}", "", r["library"], "", f"**结论：{WORD.get(r['verdict'], r['verdict'])}**", ""]
        if key == "real":
            out += [(f"这套库的库存件数是拼装搜索用的假设（公开库真实件每种按 {REAL_STOCK} 件算，不是库存数据），"
                     "清单里的“库存现有”只表示库里有这种件。"), ""]
        a, ad = r.get("assembly"), r.get("adopted")
        if ad:
            lo = r.get("located_only") or {}
            out += [(f"原库拼不上夹紧（只拼了定位，{sum((lo.get('bom') or {}).values())} 件）；采用补件决策：**{ad['route']}**"
                     f"（{_short(ad['comp'])}，新件 {ad['new_pieces']} 件）。下面的清单、步骤、六项都按采用后的夹具。"), ""]
        if a and a["status"] == "ok":
            out += [f"底板 {_short(a['plate'])}，拼装 {sum(a['bom'].values())} 件。", "", "### 元件清单", "",
                    "| 来源 | 元件 | 件数 | 说明 |", "|---|---|---|---|"]
            for b in r.get("bom_lines", []):
                out.append(f"| {b['source']} | {_short(b['id'])} | {b['count']} | {b.get('note', '')} |")
            out += ["", "### 拼装步骤", ""] + [f"{i}. {t}" for i, t in enumerate(a["steps"], 1)] + [""]
        else:
            out += ["夹具没拼出来。", ""]
            for k, why in ((a or {}).get("stuck") or {}).items():
                out.append(f"- 卡在 {k}：{why}")
            out.append("")
        out += ["### 可行性六项", "", "| 项 | 结论 | 主要原因 |", "|---|---|---|"]
        gaps = []
        for k, it in r["items"].items():
            bad = [m for st, m in it["findings"] if st == it["status"]] or [""]
            bad.sort(key=lambda m: not m.startswith("采用补件决策"))     # 采用了补件决策时先说这一条
            out.append(f"| {k} | {WORD.get(it['status'], it['status'])} | {bad[0][:160].replace('|', '/')} |")
            gaps += [f"{k}：{m}" for st, m in it["findings"] if st == UNKNOWN]
        out += ["", "### 判不了的项缺什么（补上就能判）", ""]
        out += [f"- {g}" for g in dict.fromkeys(gaps)] or ["- 没有"]
        out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    rec = run(Path(sys.argv[1]).resolve())
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        Path(sys.argv[2]).with_suffix(".md").write_text(solution_md(rec), encoding="utf-8")
    print(text(rec))
