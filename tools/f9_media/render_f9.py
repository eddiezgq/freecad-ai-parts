"""A4b 汇报的图和视频帧：散热器 LS-HS 在 FreeCAD 里——零件（半透明）、六个定位点（黄锥）、四个压板（灰块 + 箭头）、
切削力（红箭头）；变形后的表面按沿加工面法向的位移着色（`freecad_addon.fc.fixture_deform_view`），放大显示。

    python tools/f9_media/lshs_f9.py              # 先算，出 examples/f9/ls_hs_f9_surface.npz
    FC=/home/claude/.freecad/squashfs-root
    PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" $FC/usr/bin/python tools/f9_media/render_f9.py <输出目录>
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
import numpy as np
from PySide import QtWidgets

from freecad_addon.fc.fixture_deform_view import show
from tools.f9_media import lshs_f9 as H

APP = QtWidgets.QApplication.instance()
OUT = Path(next(a for a in sys.argv[1:] if not a.startswith("--")))
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "frames").mkdir(exist_ok=True)


def add(doc, name, shape, color, transp=0):
    o = doc.addObject("Part::Feature", name)
    o.Shape = shape
    o.ViewObject.ShapeColor = color
    o.ViewObject.LineColor = color
    o.ViewObject.Transparency = transp
    return o


def camera(view, direction, center, height):
    from pivy import coin

    d = App.Vector(*direction).normalize()
    up = App.Vector(0, 0, 1) if abs(d.z) < 0.99 else App.Vector(-1, 0, 0)
    x = d.cross(up).normalize()
    y = x.cross(d)
    z = d * -1
    cam = view.getCameraNode()
    cam.position.setValue(*(App.Vector(*center) - d * 2000))
    m = coin.SbMatrix(x.x, x.y, x.z, 0, y.x, y.y, y.z, 0, z.x, z.y, z.z, 0, 0, 0, 0, 1)
    cam.orientation.setValue(coin.SbRotation(m))
    cam.height.setValue(height)
    cam.nearDistance.setValue(10)
    cam.farDistance.setValue(6000)


def pump(n: int = 30) -> None:
    for _ in range(n):
        APP.processEvents()


def arrow(doc, name, tip, vec, length, color):
    d = App.Vector(*vec).normalize()
    tip = App.Vector(*tip)
    base = tip - d * length
    shaft = Part.makeCylinder(1.0, length * 0.75, base, d)
    head = Part.makeCone(3.0, 0, length * 0.25, base + d * length * 0.75, d)
    return add(doc, name, shaft.fuse(head), color)


def surface(z, key):
    return {f: z[f"{key}_{f}"] for f in ("positions", "triangles", "face_of_triangle", "u")}


def scene(doc, part, surf, normal, scale, vmax, label):
    for o in list(doc.Objects):
        if o.Name.startswith("Def"):
            doc.removeObject(o.Name)
    o = show(doc, surf, normal, name="Def", scale=scale, vmax=vmax, notes={"Show": label})
    part.ViewObject.Visibility = True
    return o


def main() -> None:
    z = np.load(H.OUT / "ls_hs_f9_surface.npz")
    res = json.loads((H.OUT / "ls_hs_f9.json").read_text(encoding="utf-8"))["result"]
    doc = App.newDocument("F9")
    mw = Gui.getMainWindow()
    mw.resize(1920, 1200)
    part = add(doc, "LSHS", Part.read(str(H.STEP)), (0.80, 0.80, 0.82), 80)
    for s in H.springs():
        p, d = App.Vector(*s["point_mm"]), App.Vector(*s["direction"])
        add(doc, f"Loc_{s['name']}", Part.makeCone(4, 0.8, 14, p - d * 14, d), (0.95, 0.80, 0.10))
    for ld in H.loads():
        v = ld["vector_n"]
        if ld["name"].startswith("P"):
            p = App.Vector(*ld["point_mm"])
            add(doc, f"Clamp_{ld['name']}", Part.makeBox(16, 4, 4, p + App.Vector(-8, -2, 0)), (0.45, 0.45, 0.50))
            arrow(doc, f"F_{ld['name']}", (p.x, p.y, p.z + 4), v, 22, (0.30, 0.30, 0.35))
        elif ld["name"].startswith("Q"):                       # 侧推：灰箭头，与压板同色
            arrow(doc, f"F_{ld['name']}", ld["point_mm"], v, 22, (0.30, 0.30, 0.35))
        else:
            arrow(doc, "F_cut", ld["point_mm"], v, 26, (0.75, 0.10, 0.10))
    doc.recompute()
    view = Gui.getDocument(doc.Name).ActiveView
    view.setCameraType("Orthographic")
    pump()
    cut = surface(z, "cut")
    clamp = surface(z, "clamp")
    side = next(m for m in res["machined"] if m["name"] == H.MACHINED[0]["name"])
    top = next(m for m in res["machined"] if m["name"] == H.MACHINED[1]["name"])
    c = (60, 40, 18)
    shots = []

    def shoot(name, direction, height, center=c):
        camera(view, direction, center, height)
        pump()
        view.saveImage(str(OUT / name), 1920, 1200, "White")
        shots.append(name)

    vmax_cut = max(abs(side["cutting_mm"]), 1e-9)
    scale_cut = 8.0 / vmax_cut                                    # 最大让刀放大到约 8 mm 显示
    o = scene(doc, part, cut, (0, -1, 0), scale_cut, vmax_cut, "cut")
    shoot("f9_overview.png", (0.6, 0.9, -0.55), 190)
    nf = 0 if "--stills" in sys.argv else 150
    for k in range(nf):
        a = math.radians(-60 + 360 * k / nf)
        camera(view, (math.cos(a), math.sin(a), -0.5), c, 190)
        pump(6)
        view.saveImage(str(OUT / "frames" / f"o{k:04d}.png"), 1920, 1200, "White")
    shoot("f9_cut_front.png", (0.55, 0.35, -0.75), 165, (60, 35, 25))     # 斜上方看第 3 片筋（正对端面时背光发黑）
    doc.removeObject(o.Name)
    doc.getObject("F_cut").ViewObject.Visibility = False                  # 只夹紧：不画切削力
    vmax_cl = max(abs(top["springback_mm"]), 1e-9)
    clamp_top = dict(clamp)
    scale_cl = 6.0 / max(float(np.abs(clamp["u"][:, 2]).max()), 1e-9)
    scene(doc, part, clamp_top, (0, 0, 1), scale_cl, None, "clamp")
    shoot("f9_clamp.png", (0.6, 0.9, -0.55), 190)
    meta = {"shots": shots, "frames": nf, "scale_cut": scale_cut, "vmax_cut_mm": vmax_cut, "scale_clamp": scale_cl,
            "vmax_clamp_mm": float(np.abs(clamp["u"] @ np.array([0, 0, 1.0])).max()), "springback_top_mm": vmax_cl}
    (OUT / "shots.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print("done", meta)


main()
App.closeDocument("F9")
sys.exit(0)
