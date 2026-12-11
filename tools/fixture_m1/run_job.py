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


def run(job_path: Path) -> dict:
    job, geom, setup, feats, rj = load(job_path)
    real_plates, real_comps = real_library()
    out = {"job": str(job_path.relative_to(ROOT)), "note": job["note"], "step_sha256": geom.step_sha256, "runs": {}}
    for key, lib in job["libraries"].items():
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
        res = R.run(geom, setup, feats, rj, plates, stock, comps, candidates=cands)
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


if __name__ == "__main__":
    rec = run(Path(sys.argv[1]).resolve())
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(text(rec))
