"""阶段汇报用的图和视频（ADR-0164）：在 FreeCAD 里渲染 5 个测试零件的 AI 夹具（真实模型录制里的第一个候选）、
箱体 A 的拼装动画帧，以及“组合夹具”面板截图。拼字幕、出视频和总览图用 tools/fixture_media/compose.py。

    FC=~/.freecad/squashfs-root
    FAP_LANG=zh PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/fixture_media/render.py <输出目录> [录制结果 json]
    python3 tools/fixture_media/compose.py <输出目录>

软件渲染没有光照，按面法向给明暗；压板画的是程序查干涉用的包络（立柱 + 压臂），不是真实形状。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import FreeCAD as App
import FreeCADGui as Gui

Gui.showMainWindow()
import Part
from PySide import QtWidgets

from assist import fixture_design as D
from engine.fixture import plan as P
from engine.fixture.assemble import _pose_point
from freecad_addon.fc.shapes import fixture_shape

APP = QtWidgets.QApplication.instance()
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "fixture_media")
RESULTS = Path(sys.argv[2]) if len(sys.argv) > 2 else max(
    (D.RECORDINGS_DIR / "results").glob("claude-*.json"))
FILES = ["box-a", "box-b", "box-c", "plate-d", "plate-e"]
COL = {"base_plate": (0.55, 0.57, 0.6), "support_block": (0.2, 0.45, 0.8), "spacer": (0.35, 0.6, 0.9),
       "adjustable_support": (0.1, 0.7, 0.7), "stop": (0.85, 0.45, 0.1),
       "locating_plate": (0.95, 0.6, 0.15), "clamp_strap": (0.8, 0.15, 0.15),
       "toggle_clamp": (0.8, 0.15, 0.15)}
LIGHT = App.Vector(-0.4, -0.6, 0.7).normalize()
KINDS = {"A": "底面支承", "B": "侧面定位", "C": "端面挡块"}

PLATES, STOCK, COMPS, SETTINGS = D.load_stock()


def pump(n: int = 30) -> None:
    for _ in range(n):
        APP.processEvents()


def elem_shape(p):
    e = p.elem
    if e.kind in ("clamp_strap", "toggle_clamp", "adjustable_support"):
        shapes = []
        for b in p.boxes():
            size = [b.hi[k] - b.lo[k] for k in range(3)]
            if e.kind == "adjustable_support":
                c = App.Vector((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2, b.lo[2])
                shapes.append(Part.makeCylinder(min(size[0], size[1]) / 2, size[2], c))
            else:
                shapes.append(Part.makeBox(*size, App.Vector(*b.lo)))
        return shapes[0].fuse(shapes[1:]) if len(shapes) > 1 else shapes[0]
    s = fixture_shape(COMPS[e.comp_id]).copy()
    s.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), p.rot)
    s.translate(App.Vector(*p.origin))
    return s


def add(doc, name, shape, color, transp=0):
    o = doc.addObject("Part::Feature", name)
    o.Shape = shape
    add_colors(o, color, transp)
    return o


def add_colors(o, color, transp=0):
    """按面法向给明暗（换了 Shape 之后要重给）"""
    shape = o.Shape
    v = o.ViewObject
    v.ShapeColor = color
    v.LineWidth = 1.0
    cols = []
    for f in shape.Faces:                     # 软件渲染没有光照：按面法向给明暗
        try:
            u0, u1, v0, v1 = f.ParameterRange
            n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        except Exception:  # noqa: BLE001
            n = App.Vector(0, 0, 1)
        k = 0.55 + 0.45 * max(0.0, n.dot(LIGHT))
        cols.append((color[0] * k, color[1] * k, color[2] * k, transp / 100.0))
    v.DiffuseColor = cols
    v.Transparency = transp


def build(part, cand_dict):
    cand = P.candidate_from_tool(cand_dict)
    ev = P.evaluate(cand, part, PLATES, STOCK, COMPS, SETTINGS)
    a = ev.assembly
    doc = App.newDocument(part.name.replace(" ", "_"))
    pc = next(p for p in PLATES if p["id"] == a.plate)
    ps = fixture_shape(pc).copy()
    ps.translate(App.Vector(0, 0, -pc["params"]["height_mm"]["value"]))
    objs = [("底板", add(doc, "plate", ps, COL["base_plate"]))]

    def order(c):
        side = c.parts[-1].elem.kind in ("stop", "locating_plate")
        return (2 if c.press else (1 if side else 0), c.target)
    for c in sorted(a.columns, key=order):
        for k, p in enumerate(c.parts):
            col = COL.get(p.elem.kind, (0.5, 0.5, 0.5))
            objs.append((c.target, add(doc, f"{c.target}_{k}", elem_shape(p), col)))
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
    body = shapes[0].fuse(shapes[1:]) if len(shapes) > 1 else shapes[0]
    part_obj = add(doc, "part", body, (0.95, 0.85, 0.3), 55)
    for nme, pt, _ in a.contacts:
        add(doc, f"pt_{nme}", Part.makeSphere(3.5, App.Vector(*pt)), (0.0, 0.8, 0.0))
    for c in a.columns:
        if c.press:
            add(doc, f"press_{c.cell[0]}_{c.cell[1]}", Part.makeSphere(4, App.Vector(*c.press)),
                (0.9, 0.0, 0.9))
    doc.recompute()
    return doc, objs, part_obj, ev, cand


def shot(path, w=1600, h=1000):
    pump(20)
    Gui.ActiveDocument.ActiveView.saveImage(str(path), w, h, "White")


def animate(doc, objs, part_obj, cand_name, n_pieces):
    """箱体 A：逐个显示元件、放零件、压紧，再整体转一圈；每帧的字幕写进 captions.json"""
    v = Gui.ActiveDocument.ActiveView
    frames = OUT / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    caps: list[str] = []
    cap = [""]

    def fr(n):
        for _ in range(n):
            shot(frames / f"f{len(caps):04d}.png", 1280, 800)
            caps.append(cap[0])

    v.viewIsometric()
    v.fitAll()
    pump(5)
    markers = [o for o in doc.Objects if o.Name.startswith(("pt_", "press_"))]
    for o in [*(o for _, o in objs[1:]), part_obj, *markers]:
        o.ViewObject.Visibility = False
    cap[0] = "1. 孔系底板（孔距 50）"
    fr(14)
    for tgt, o in objs[1:]:
        if tgt.startswith("压紧"):
            continue
        cap[0] = f"2. 定位点 {tgt}：{KINDS.get(tgt[0], '')}（垫块叠高 + 工作元件）"
        o.ViewObject.Visibility = True
        fr(7)
    cap[0] = "3. 放上零件，靠紧挡块"
    part_obj.ViewObject.Visibility = True
    fr(14)
    cap[0] = "4. 压板从上往下压紧"
    for tgt, o in objs[1:]:
        if tgt.startswith("压紧"):
            o.ViewObject.Visibility = True
            fr(7)
    cap[0] = "5. 绿点：6 个定位点（3-2-1）；紫点：压紧点。F1、F2、F5 全部通过"
    for o in markers:
        o.ViewObject.Visibility = True
    fr(16)
    cap[0] = f"AI 的第一个方案（{cand_name}），程序校核通过；{n_pieces} 件（含底板）"
    center = objs[0][1].Shape.BoundBox.Center
    base = {o.Name: o.Placement for o in doc.Objects}
    for k in range(1, 73):                       # 整体绕底板中心的竖直轴转一圈（相机不动）
        r = App.Placement(App.Vector(0, 0, 0), App.Rotation(App.Vector(0, 0, 1), 5 * k), center)
        for o in doc.Objects:
            o.Placement = r.multiply(base[o.Name])
        fr(1)
    (OUT / "captions.json").write_text(json.dumps(caps, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    res = {r["part"]: r for r in json.loads(RESULTS.read_text(encoding="utf-8"))}
    summary = []
    for f in FILES:
        part = D.load_part(D.CASES / f"{f}.json")
        cd = res[part.name]["rounds"][0]["candidates"][0]["candidate"]
        doc, objs, part_obj, ev, cand = build(part, cd)
        pump(30)
        v = Gui.ActiveDocument.ActiveView
        v.viewIsometric()
        v.fitAll()
        shot(OUT / f"{f}.png")
        a = ev.assembly
        summary.append([part.name, cand.name, ev.table(), dict(a.bom), len(a.columns), list(a.pose)])
        if f == "box-a":
            animate(doc, objs, part_obj, cand.name, sum(a.bom.values()))
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    from freecad_addon.gui.fixture_panel import FixturePanel
    from ingest.llm_extract import RecordedClient

    p = FixturePanel()
    p.resize(760, 900)
    p.setFloating(True)
    p.show()
    p.open_part(str(D.CASES / "box-a.json"))
    p.run_ai(RecordedClient(D.RECORDINGS_DIR))
    p.recheck()
    pump(40)
    p.grab().save(str(OUT / "panel.png"))
    print(f"图、帧和面板截图写到 {OUT}")
    os._exit(0)


if __name__ == "__main__":
    main()
