"""A2 阶段汇报的图和视频帧（ADR-0164 第 13.2.1 节第 6 条）：机壳上件 + 示例工序的定位元件（三个支承、圆柱销、削边销），
基准 B 轴线（绿）、针杆孔轴线（红），圆柱销到针杆孔的“杠杆”（品红）。环绕一圈出视频帧，另出两张静图。

    FC=/home/claude/.freecad/squashfs-root
    PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/f7_media/render_f7.py <housing_upper.step> <输出目录>
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import FreeCAD as App
import FreeCADGui as Gui
import Part

Gui.showMainWindow()
from PySide import QtWidgets

from freecad_addon.core.partreq_doc import ReqDoc
from freecad_addon.fc import partreq_model as M
from tools.f7_media import housing_f7 as H

APP = QtWidgets.QApplication.instance()
STEP, OUT = sys.argv[1], Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "frames").mkdir(exist_ok=True)
EXAMPLE = ROOT / "examples" / "partreq" / "wqls_housing_upper.json"


def pump(n: int = 30) -> None:
    for _ in range(n):
        APP.processEvents()


def add(doc, name, shape, color, transp=0):
    o = doc.addObject("Part::Feature", name)
    o.Shape = shape
    o.ViewObject.ShapeColor = color
    o.ViewObject.LineColor = color
    o.ViewObject.Transparency = transp
    return o


def rod(a, b, r):
    a, b = App.Vector(*a), App.Vector(*b)
    return Part.makeCylinder(r, (b - a).Length, a, b - a)


def camera(view, direction, center, height):
    from pivy import coin

    d = App.Vector(*direction).normalize()
    up = App.Vector(0, 0, 1) if abs(d.z) < 0.99 else App.Vector(-1, 0, 0)
    x = d.cross(up).normalize()
    y = x.cross(d)
    z = d * -1
    cam = view.getCameraNode()
    cam.position.setValue(*(App.Vector(*center) - d * 3000))
    m = coin.SbMatrix(x.x, x.y, x.z, 0, y.x, y.y, y.z, 0, z.x, z.y, z.z, 0, 0, 0, 0, 1)
    cam.orientation.setValue(coin.SbRotation(m))
    cam.height.setValue(height)
    cam.nearDistance.setValue(10)
    cam.farDistance.setValue(8000)


def main() -> None:
    doc = App.newDocument("F7")
    shape = M.load_step(STEP)
    faces = M.read_faces(shape)
    rd = ReqDoc.load(EXAMPLE, faces, M.sha256_file(STEP))
    errs, rep = rd.check()
    assert not errs, errs
    ff = rd.feature_faces(rep)
    mw = Gui.getMainWindow()
    mw.resize(1920, 1200)
    add(doc, "Housing", shape, (0.80, 0.80, 0.82), 72)
    res = H.analyse("h6")
    pick = {"joint": (0.55, 0.75, 0.95), "bore35": (0.15, 0.70, 0.25), "bore32": (0.15, 0.70, 0.25),
            "needle": (0.90, 0.10, 0.10), "pins": (0.95, 0.60, 0.10)}
    for fid, col in pick.items():
        add(doc, f"F_{fid}", Part.makeCompound([shape.Faces[i] for i in ff[fid]]), col, 0)
    for k, p in H.SUPPORTS.items():
        add(doc, f"Sup_{k}", Part.makeCone(9, 2, 30, App.Vector(p[0], p[1], -30)), (0.95, 0.85, 0.10))
    rp, dp = res["pins"]["round"], res["pins"]["diamond"]
    add(doc, "RoundPin", Part.makeCylinder(4.99, 40, App.Vector(rp[0], rp[1], -22)), (0.10, 0.60, 0.10))
    ang = math.degrees(math.atan2(rp[1] - dp[1], rp[0] - dp[0]))      # 两销连线方向
    slab = Part.makeBox(4, 12, 40, App.Vector(-2, -6, 0))                 # 沿连线窄（削边）、垂直连线宽（接触）
    slab.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), ang)
    slab.translate(App.Vector(dp[0], dp[1], -22))
    diamond = Part.makeCylinder(4.99, 40, App.Vector(dp[0], dp[1], -22)).common(slab)
    add(doc, "DiamondPin", diamond, (0.10, 0.30, 0.90))
    ne = res["geometry"]["needle_axis"]
    add(doc, "NeedleAxis", rod((0, 0, ne[0][2] - 25), (0, 0, ne[1][2] + 25), 1.6), (0.90, 0.10, 0.10))
    add(doc, "BAxis", rod((-20, 0, 200), (430, 0, 200), 1.6), (0.15, 0.70, 0.25))
    add(doc, "Lever", rod((rp[0], rp[1], 0), (0, 0, 0), 1.2), (0.85, 0.10, 0.85))
    add(doc, "PinLine", rod((rp[0], rp[1], 0), (dp[0], dp[1], 0), 1.2), (0.85, 0.10, 0.85))
    doc.recompute()
    gd = Gui.getDocument(doc.Name)
    view = gd.ActiveView
    view.setCameraType("Orthographic")
    pump()
    b = shape.BoundBox
    c = ((b.XMin + b.XMax) / 2, (b.YMin + b.YMax) / 2, (b.ZMin + b.ZMax) / 2 - 15)
    shots = []
    nf = 150
    for k in range(nf):
        a = math.radians(-120 + 360 * k / nf)
        camera(view, (math.cos(a), math.sin(a), -0.45), c, 560)
        pump(6)
        view.saveImage(str(OUT / "frames" / f"o{k:04d}.png"), 1920, 1200, "White")
    camera(view, (0.55, 0.9, -0.5), c, 560)
    pump()
    view.saveImage(str(OUT / "f7_overview.png"), 1920, 1200, "White")
    shots.append("f7_overview.png")
    camera(view, (0.0, 0.0, 1.0), (190, 20, 0), 620)      # 从下往上看接合面，连针杆孔一起框进来
    pump()
    view.saveImage(str(OUT / "f7_joint.png"), 1920, 1200, "White")
    shots.append("f7_joint.png")
    camera(view, (0.0, 1.0, 0.0), (200, 0, 110), 520)     # 侧视：针杆孔、B 轴线、杠杆
    pump()
    view.saveImage(str(OUT / "f7_side.png"), 1920, 1200, "White")
    shots.append("f7_side.png")
    (OUT / "shots.json").write_text(json.dumps({"shots": shots, "frames": nf}, ensure_ascii=False), encoding="utf-8")
    print("done")


main()
App.closeDocument("F7")
sys.exit(0)
