"""M1 汇报图（ADR-0164 第 14 节）：真实零件（问渠 STEP）放在拼出来的组合夹具上，标出定位点、加工禁区、写了却用不了的夹紧部位。

    FC=~/.freecad/squashfs-root
    PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/fixture_m1/render_m1.py <作业.json> <零件.step> <输出目录>

拼装和校核照 `tools/fixture_m1/run_job.py`（同一套纯函数），这里只摆实体、截图、出转一圈的帧。
软件渲染没有光照，按面法向给明暗；压板画的是程序查干涉用的包络。
"""

from __future__ import annotations

import json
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
from engine.fixture import realpart as R
from freecad_addon.fc import partreq_model as M
from freecad_addon.fc.shapes import fixture_shape
from tools.fixture_m1 import run_job as J

APP = QtWidgets.QApplication.instance()
JOB, STEP, OUT = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3])
COL = {"base_plate": (0.55, 0.57, 0.6), "support_block": (0.2, 0.45, 0.8), "spacer": (0.35, 0.6, 0.9),
       "adjustable_support": (0.1, 0.7, 0.7), "stop": (0.85, 0.45, 0.1), "locating_plate": (0.95, 0.6, 0.15),
       "clamp_strap": (0.8, 0.15, 0.15)}
LIGHT = App.Vector(-0.4, -0.6, 0.7).normalize()


def pump(n: int = 30) -> None:
    for _ in range(n):
        APP.processEvents()


def add(doc, name, shape, color, transp=0):
    o = doc.addObject("Part::Feature", name)
    o.Shape = shape
    v = o.ViewObject
    v.ShapeColor = color
    cols = []
    for f in shape.Faces:
        try:
            u0, u1, v0, v1 = f.ParameterRange
            n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        except Exception:  # noqa: BLE001
            n = App.Vector(0, 0, 1)
        k = 0.55 + 0.45 * max(0.0, n.dot(LIGHT))
        cols.append((color[0] * k, color[1] * k, color[2] * k, transp / 100.0))
    v.DiffuseColor = cols
    v.Transparency = transp
    return o


def placed(shape, res: R.Result, geom: R.Geometry):
    """零件坐标 → 转向（第一基准面朝下）→ 最低角到原点 → 拼装位姿（绕 z 转、平移）"""
    m = res.rotation
    mat = App.Matrix(m[0][0], m[0][1], m[0][2], 0, m[1][0], m[1][1], m[1][2], 0, m[2][0], m[2][1], m[2][2], 0, 0, 0, 0, 1)
    s = shape.copy()
    s = s.transformGeometry(mat)
    lo, hi = geom.bbox
    corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    off = [-min(sum(m[r][c] * p[c] for c in range(3)) for p in corners) for r in range(3)]
    s.translate(App.Vector(*off))
    rot, tx, ty, z0 = res.assembly.pose
    s.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), rot)
    s.translate(App.Vector(tx, ty, z0))
    return s


def elem_shape(p, comps):
    e = p.elem
    if e.kind in ("clamp_strap", "toggle_clamp", "adjustable_support"):
        shapes = []
        for b in p.boxes():
            size = [b.hi[k] - b.lo[k] for k in range(3)]
            shapes.append(Part.makeBox(*size, App.Vector(*b.lo)))
        return shapes[0].fuse(shapes[1:]) if len(shapes) > 1 else shapes[0]
    s = fixture_shape(comps[e.comp_id]).copy()
    s.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), p.rot)
    s.translate(App.Vector(*p.origin))
    return s


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    job, geom, setup, feats, rj = J.load(JOB)
    real_plates, _ = J.real_library()
    lib = job["libraries"]["test"]
    _, stock, comps, _ = D.load_stock(ROOT / lib["stock"])
    res = R.run(geom, setup, feats, rj, real_plates, stock, comps)
    a = res.assembly
    shape = M.load_step(STEP)
    doc = App.newDocument("m1")
    pc = next(p for p in real_plates if p["id"] == a.plate)
    ps = fixture_shape(pc).copy()
    ps.translate(App.Vector(0, 0, -pc["params"]["height_mm"]["value"]))
    add(doc, "plate", ps, COL["base_plate"])
    allc = {**comps, **{p["id"]: p for p in real_plates}}
    for c in a.columns:
        for k, p in enumerate(c.parts):
            add(doc, f"{c.target.replace('.', '_')}_{k}", elem_shape(p, allc), COL.get(p.elem.kind, (0.5, 0.5, 0.5)))
    body = placed(shape, res, geom)
    add(doc, "part", body, (0.95, 0.85, 0.3), 45)
    for nme, pt, _ in a.contacts:
        add(doc, f"pt_{nme.replace('.', '_')}", Part.makeSphere(5, App.Vector(*pt)), (0.0, 0.75, 0.0))
    # 写了却用不了的夹紧部位（红）、加工面（蓝）
    for i in res.clamp_faces:
        f = placed(shape.Faces[i], res, geom)
        add(doc, f"clamp_F{i}", f, (0.9, 0.1, 0.1))
    for i in res.machined:
        f = placed(shape.Faces[i], res, geom)
        add(doc, f"made_F{i}", f, (0.15, 0.35, 0.95))
    doc.recompute()
    v = Gui.ActiveDocument.ActiveView
    shots = {}
    for name, view in (("iso", "viewIsometric"), ("front", "viewFront"), ("right", "viewRight"), ("top", "viewTop"), ("bottom", "viewBottom")):
        for o in doc.Objects:                         # 从下面看：藏起底板和元件，只看零件和红色的夹紧部位
            o.ViewObject.Visibility = view != "viewBottom" or o.Name.startswith(("part", "clamp_"))
        v.setAnimationEnabled(False)                  # 切视角不要过渡动画，免得截到半路
        getattr(v, view)()
        v.fitAll()
        pump(40)
        p = OUT / f"m1_{name}.png"
        v.saveImage(str(p), 1600, 1000, "White")
        shots[name] = p.name
    for o in doc.Objects:
        o.ViewObject.Visibility = True
    # 转一圈
    frames = OUT / "frames"
    frames.mkdir(exist_ok=True)
    v.viewIsometric()
    v.fitAll()
    center = doc.getObject("plate").Shape.BoundBox.Center
    base = {o.Name: o.Placement for o in doc.Objects}
    for k in range(72):
        r = App.Placement(App.Vector(0, 0, 0), App.Rotation(App.Vector(0, 0, 1), 5 * k), center)
        for o in doc.Objects:
            o.Placement = r.multiply(base[o.Name])
        pump(5)
        v.saveImage(str(frames / f"f{k:04d}.png"), 1280, 800, "White")
    (OUT / "shots.json").write_text(json.dumps({"shots": shots, "verdict": R.verdict(res), "summary": res.summary()},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
    print("done", shots)
    App.closeDocument(doc.Name)
    Gui.getMainWindow().close()


main()
