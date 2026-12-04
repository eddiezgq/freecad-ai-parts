"""阶段汇报（ADR-0164 第 7 步）：库存台账、夹具记录、相似零件找旧夹具。在 FreeCAD 里一路跑真流程——
箱体 B 的夹具接问渠CAM 出程序、存成夹具记录、装上、拆下（台账跟着记），再拿箱体 B 的变体（长边加 5%，加工特征跟着挪）
找旧夹具、复用、接问渠CAM 出程序——渲染旧夹具、复用后的夹具（变了的柱子标紫）、变体的刀路动画帧；
台账、库存、排序、复用结论写进 summary.json，由 compose.py --records 画成卡片、拼成视频。

    FC=~/.freecad/squashfs-root
    FAP_LANG=zh PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/fixture_media/render_records.py <输出目录> [元件库 json]
    python3 tools/fixture_media/compose.py <输出目录> --records

企业目录建在 <输出目录>/enterprise（每次重建）。元件库 json 是企业库里照厂商样本录的时，图和视频只给本人看，不进仓库。
"""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
OUT = Path(ARGS[0] if ARGS else "fixture_media_records")
STOCK = ARGS[1] if len(ARGS) > 1 else None
del sys.argv[1:]                      # render.py 会读命令行
sys.path.insert(0, str(Path(__file__).resolve().parent))
import render as R

App, Gui, Part = R.App, R.Gui, R.Part
from assist import fixture_design as D
from engine.fixture import assemble as A
from engine.fixture import elements as E
from engine.fixture import inventory as I
from engine.fixture import plan as P
from engine.fixture import similar as S
from engine.fixture.assemble import POWERED_CLAMPS, WORK, _pose_point
from freecad_addon.fc import fixture_cam as FCAM
from freecad_addon.fc.shapes import _primitive
from kb.fixture_store import FixtureStore

HYD = (0.85, 0.2, 0.1)
SUPPORT = (0.1, 0.65, 0.35)
CHANGED = (0.75, 0.2, 0.85)
SRC = (json.loads(Path(STOCK).read_text(encoding="utf-8")).get("caption", "") if STOCK else "") or "测试元件库（测试用尺寸）"


def world(top, prims):
    shape = None
    for q in prims:
        s = _primitive(q)
        shape = s if shape is None else shape.fuse(s)
    shape.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), top.rot)
    shape.translate(App.Vector(*top.origin))
    return shape


def powered_shape(top, comps, press):
    comp = comps[top.elem.comp_id]
    return world(top, E.powered_parts(comp, reach=top.elem.reach, press_z=press[2] - top.origin[2], arm_deg=0.0, lift=0.0,
                                      bolt=top.elem.g("contact_bolt_length_mm")))


def draw(name, part, cand, a, plates, comps, changed=frozenset()):
    """一套夹具（元件真实外形）+ 零件；changed 里的柱子标紫"""
    doc = App.newDocument(name)
    pc = next(p for p in plates if p["id"] == a.plate)
    ps = R.fixture_shape(pc).copy()
    ps.translate(App.Vector(0, 0, -pc["params"]["height_mm"]["value"]))
    R.add(doc, "plate", ps, R.COL["base_plate"])
    for c in a.columns:
        key = (c.target, tuple(c.cell), int(c.rot), tuple(p.elem.comp_id for p in c.parts))
        hot = key in changed
        for i, p in enumerate(c.parts):
            k = p.elem.kind
            if k in POWERED_CLAMPS:
                s, col = powered_shape(p, comps, c.press), HYD
            elif k in WORK:
                comp = json.loads(json.dumps(comps[p.elem.comp_id]))
                comp["params"]["height_mm"]["value"] = p.elem.H
                s, col = world(p, E.powered_parts(comp)), SUPPORT
            else:
                s, col = R.elem_shape(p), R.COL.get(k, (0.5, 0.5, 0.5))
            R.add(doc, f"c{c.cell[0]}_{c.cell[1]}_{i}", s, CHANGED if hot else col)
    faces = {f.id: f for f in part.faces}
    m = P._orientation(faces[cand.datums[0]].normal, faces[cand.datums[1]].normal)
    boxes, _, _ = P._transform(part, cand, m)
    rot, tx, ty, z0 = a.pose
    shapes = []
    for b in boxes:
        c1, c2 = _pose_point(b.lo, rot, (tx, ty, z0)), _pose_point(b.hi, rot, (tx, ty, z0))
        lo = [min(c1[i], c2[i]) for i in range(3)]
        hi = [max(c1[i], c2[i]) for i in range(3)]
        shapes.append(Part.makeBox(*(hi[i] - lo[i] for i in range(3)), App.Vector(*lo)))
    R.add(doc, "part", shapes[0].fuse(shapes[1:]) if len(shapes) > 1 else shapes[0], (0.95, 0.85, 0.3), 45)
    doc.recompute()
    return doc


def spin(doc, frames: Path, start: int, n: int, step_deg: float) -> int:
    R.pump(30)                                              # 新文档的视图要先显示出来，再设视角（第一份文档尤其）
    v = Gui.ActiveDocument.ActiveView
    for _ in range(2):
        v.viewIsometric()
        v.fitAll()
        R.pump(15)
    center = doc.getObject("plate").Shape.BoundBox.Center
    base = {o.Name: o.Placement for o in doc.Objects}
    for k in range(n):
        r = App.Placement(App.Vector(0, 0, 0), App.Rotation(App.Vector(0, 0, 1), step_deg * k), center)
        for o in doc.Objects:
            o.Placement = r.multiply(base[o.Name])
        R.shot(frames / f"f{start + k:04d}.png", 1280, 800)
    return start + n


def toolpath(r, frames: Path, start: int) -> int:
    doc = App.newDocument("cam")
    shape = r.shape.copy()
    shape.translate(App.Vector(0, 0, -shape.BoundBox.ZMax))
    for i, f in enumerate(r.fixtures):
        x0, y0, z0, x1, y1, z1 = f["box_mm"]
        col = R.COL["base_plate"] if f["id"] == "plate" else (0.35, 0.5, 0.8)
        R.add(doc, f"fx{i}", Part.makeBox(x1 - x0, y1 - y0, z1 - z0, App.Vector(x0, y0, z0)), col)
    R.add(doc, "part", shape, (0.95, 0.85, 0.3), 30)
    pts, cut = [], []
    for op in r.program["ops"]:
        prev = None
        for mv in op["moves"]:
            if mv["t"] not in ("feed", "rapid", "drill"):
                continue
            p = App.Vector(mv["x"], mv["y"], mv["z"])
            pts.append(p)
            if prev is not None and mv["t"] != "rapid" and (p - prev).Length > 1e-6:
                cut.append(Part.makeLine(prev, p))
            if mv["t"] == "drill":
                cut.append(Part.makeLine(App.Vector(mv["x"], mv["y"], mv.get("r", 2.0)), p))
            prev = p
    if cut:
        o = doc.addObject("Part::Feature", "path")
        o.Shape = Part.Compound(cut)
        o.ViewObject.LineColor = (0.9, 0.0, 0.9)
        o.ViewObject.LineWidth = 2.0
    tool = R.add(doc, "tool", Part.makeCylinder(5, 35).fuse(Part.makeCylinder(17.5, 35, App.Vector(0, 0, 35))), (0.75, 0.75, 0.8))
    doc.recompute()
    v = Gui.ActiveDocument.ActiveView
    v.viewIsometric()
    v.fitAll()
    R.pump(20)
    step = max(1, len(pts) // 90)
    for k, p in enumerate(pts[::step]):
        tool.Placement = App.Placement(p, App.Rotation())
        R.shot(frames / f"f{start + k:04d}.png", 1280, 800)
    return start + len(pts[::step])


def names(comps, plates) -> dict[str, str]:
    out = {}
    for p in plates:
        q = p["params"]
        out[p["id"]] = f"孔系底板 {q['length_mm']['value']:g}×{q['width_mm']['value']:g}×{q['height_mm']['value']:g}"
    for k, c in comps.items():
        e = A.elem_info(c)
        out[k] = f"{E.KIND_TEXT[e.kind]} {e.L:g}×{e.W:g}×{e.H:g}"
    return out


def scaled(pt: P.PartDef, f: float) -> P.PartDef:
    from engine.workholding.faces import Face

    def sp(q):
        return (q[0] * f, q[1], q[2])

    return P.PartDef(pt.name + "′（长边加 5%）", [A.Box(sp(b.lo), sp(b.hi)) for b in pt.boxes],
                     [Face.make(fc.id, sp(fc.origin), fc.normal, [sp(q) for q in fc.outline]) for fc in pt.faces],
                     pt.machined, pt.mass_kg)


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    frames = OUT / "frames"
    frames.mkdir(parents=True)
    pl, st, co, se = D.load_stock(Path(STOCK) if STOCK else D.CASES / "stock.json")
    R.COMPS.update(co)
    se = replace(se, clearance_mm=10.0)
    res = json.loads(R.RESULTS.read_text(encoding="utf-8"))
    part = D.load_part(D.CASES / "box-b.json")
    cand = P.candidate_from_tool(next(x for x in res if x["part"] == part.name)["rounds"][0]["candidates"][0]["candidate"])
    job = FCAM.load_job(D.CASES / "cam" / "box-b.json")
    store = FixtureStore(OUT / "enterprise")
    store.receive({**st, **{p["id"]: 1 for p in pl}}, "张工", "接台账：按元件库文件的件数入库，底板每块 1 件")
    nm = names(co, pl)
    summary = {"source": SRC, "part": part.name, "ledger": [], "stock": {}}

    r = FCAM.run(part, job, cand, pl, st, co, se, ack_unknowns=True)
    assert r.evaluation.passed, r.evaluation.feedback
    rec = I.build_record(store.next_id(), part, cand, se, r.evaluation, co, pl, "李工", I_now(), revision="A",
                         features=job.features, programs=FCAM.released_programs(part.name, r.cam))
    store.save(rec)
    bom = rec["bom"]
    summary["record"] = {"id": rec["id"], "part_sha": rec["part"]["sha256"][:12], "comp_sha": rec["components_sha256"][:12],
                         "bom": [[nm[k], n] for k, n in bom.items()], "programs": rec.get("programs", []),
                         "checks": {k: v["status"] for k, v in rec["checks"].items()}}

    def stock_rows(tag):
        have = store.stock()
        summary["stock"][tag] = [[nm[k], have.get(k, 0)] for k in bom]

    stock_rows("before")
    store.mount(rec["id"], "王工")
    stock_rows("mounted")
    summary["state_mounted"] = store.state(rec["id"])
    store.dismount(rec["id"], "王工")
    stock_rows("after")
    summary["state_after"] = store.state(rec["id"])
    summary["ledger"] = [[x["seq"], I.KIND_TEXT[x["kind"]], x["operator"], x.get("record", ""), sum(x["items"].values()),
                          x["hash"][:10], (x["prev"] or "—")[:10]] for x in store.lines()]

    v = scaled(part, 1.05)
    feats = []
    for f in job.features:
        g = dict(f)
        if f["type"] == "pocket":
            b = list(f["box"])
            g["box"] = [b[0] * 1.05, b[1], b[2], b[3] * 1.05, b[4], b[5]]
        else:
            g["x"] = f["x"] * 1.05
        feats.append(g)
    ranked = S.rank(v, store.records(), feats)
    summary["rank"] = [[m.record_id, m.part_name, round(m.score, 4), m.note] for m in ranked]
    ru = S.reuse(store.record(ranked[0].record_id), v, pl, store.stock(), co, se)
    summary["reuse"] = {"kind": ru.kind, "changed": ru.changed, "notes": ru.notes, "usable": ru.usable}
    r2 = FCAM.run(v, replace(job, features=feats), ru.candidate, ru.plates, ru.stock, co, se, ack_unknowns=True)
    summary["variant"] = {"part": v.name, "passed": r2.evaluation.passed, "table": r2.evaluation.table(),
                          "programs": FCAM.released_programs(v.name, r2.cam) if r2.cam else []}
    if r2.evaluation.passed:
        rec2 = I.build_record(store.next_id(), v, ru.candidate, se, r2.evaluation, co, pl, "李工", I_now(), revision="A",
                              features=feats, programs=summary["variant"]["programs"])
        store.save(rec2)
        summary["variant"]["record"] = rec2["id"]
        p0 = next((p for p in r2.cam["data"]["programs"] if p.get("release")), None)
        summary["variant"]["head"] = (p0["release"]["text"].splitlines()[:14] if p0 else [])

    n = spin(draw("old", part, cand, r.evaluation.assembly, pl, co), frames, 0, 36, 10)
    summary["seg_old"] = [0, n]
    final = I.assembly_dict(r2.evaluation.assembly)              # 接问渠CAM 时按刀具扫掠区重拼过：以它为准
    summary["reuse"]["changed_final"] = S._diff(rec["assembly"], final)
    summary["names"] = nm
    old_keys = S._col_keys(rec["assembly"]["columns"])
    new_keys = S._col_keys(final["columns"])
    changed = frozenset((new_keys - old_keys).keys())
    n2 = spin(draw("new", v, ru.candidate, r2.evaluation.assembly, pl, co, changed), frames, n, 36, 10)
    summary["seg_new"] = [n, n2]
    n3 = toolpath(r2, frames, n2)
    summary["seg_cam"] = [n2, n3]
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"帧和数据写到 {OUT}")
    import os
    os._exit(0)


def I_now() -> str:
    from kb.fixture_store import now

    return now()


if __name__ == "__main__":
    main()
