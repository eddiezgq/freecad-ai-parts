"""B1a 汇报的图（ADR-0164 第 13.2.2 节）：机壳 F 版上件、下件、合件的加工要求，在 FreeCAD 里按视图显示三维标注，逐个截图。
每个视图框住它所列要求指到的面；只有整件通用要求的视图框整件。

    FC=~/.freecad/squashfs-root
    FAP_LANG=zh PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/partreq_media/render_hsg_f.py <STEP 或 上件.step+下件.step> <要求 json> <输出目录>

软件渲染没有光照，按面法向给明暗。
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
from PySide import QtWidgets

from freecad_addon.core.partreq_doc import ReqDoc
from freecad_addon.fc import partreq_model as M
from freecad_addon.fc import partreq_view as PV

APP = QtWidgets.QApplication.instance()
STEP, EXAMPLE, OUT = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
OUT.mkdir(parents=True, exist_ok=True)


def pump(n: int = 40) -> None:
    for _ in range(n):
        APP.processEvents()


def frame(view, direction, pts, margin=1.25) -> None:
    """正交相机：沿 direction 看，框住 pts。"""
    from pivy import coin

    d = PV._unit(App.Vector(*direction))
    up = App.Vector(0, 0, 1)
    x = PV._unit(d.cross(up))
    y = x.cross(d)
    c = sum(pts, App.Vector()) * (1.0 / len(pts))
    w = max(abs((p - c).dot(x)) for p in pts) * 2
    h = max(abs((p - c).dot(y)) for p in pts) * 2
    cam = view.getCameraNode()
    cam.position.setValue(*(c - d * 2000))
    z = d * -1
    m = coin.SbMatrix(x.x, x.y, x.z, 0, y.x, y.y, y.z, 0, z.x, z.y, z.z, 0, 0, 0, 0, 1)
    cam.orientation.setValue(coin.SbRotation(m))
    if hasattr(cam, "height"):
        cam.height.setValue(max(h, w * 1200 / 1920) * margin)
    cam.nearDistance.setValue(10)
    cam.farDistance.setValue(5000)


def main() -> None:
    doc = App.newDocument("PartReq")
    if "+" in STEP:                        # 合件：几个零件在内存里拼（partreq_model.load_assembly）
        shape, sha = M.load_assembly(STEP.split("+"))
    else:
        shape, sha = M.load_step(STEP), M.sha256_file(STEP)
    obj = doc.addObject("Part::Feature", "Housing")
    obj.Shape = shape
    doc.recompute()
    mw = Gui.getMainWindow()
    mw.resize(1920, 1200)
    gd = Gui.getDocument(doc.Name)
    view = gd.ActiveView
    view.setCameraType("Orthographic")
    faces = M.read_faces(shape)
    rd = ReqDoc.load(EXAMPLE, faces, sha)
    errs, rep = rd.check()
    assert not errs, errs
    ann = PV.Annotations(view, obj, faces)
    ann.use_shading()
    ann.alpha = 0.55                      # 半透明：轴承孔、针杆孔在机壳里面
    ff = rd.feature_faces(rep)
    shots = []
    for k, v in enumerate(rd.data["views"]):
        direction = v["camera"]["direction"]
        feats = sorted({f for cid in v["show"] for f in rd.characteristic(cid).get("features", [])}) if v["name"] != "全部" else []
        ann.update(rd, rep, v["show"], mode="tightness")
        pump()
        if feats:
            pts = [App.Vector(*faces[i]["center"]) for f in feats for i in ff[f]]
            c0 = sum(pts, App.Vector()) * (1.0 / len(pts))
            pts += [c0 + App.Vector(s * ann.h * 16, t * ann.h * 16, u * ann.h * 13) for s in (-1, 1) for t in (-1, 1) for u in (-1, 1)]
        else:
            b = shape.BoundBox
            pts = [App.Vector(x, y, z) for x in (b.XMin, b.XMax) for y in (b.YMin, b.YMax) for z in (b.ZMin, b.ZMax)]
        frame(view, direction, pts, margin=1.2 if feats else 1.05)
        pump()
        name = f"view{k + 1}.png"
        view.saveImage(str(OUT / name), 1920, 1200, "White")
        shots.append({"file": name, "view": v["name"], "show": v["show"]})
    # 按核对结果上色的全貌
    ann.update(rd, rep, None, mode="status")
    pump()
    view.saveImage(str(OUT / "status.png"), 1920, 1200, "White")
    shots.append({"file": "status.png", "view": "按核对结果上色"})
    (OUT / "shots.json").write_text(json.dumps({"shots": shots, "report": rep.to_dict()}, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    print("done", len(shots))


main()
App.closeDocument("PartReq")
sys.exit(0)
