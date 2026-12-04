"""阶段汇报的图（ADR-0164 第 13.1 节 A1）：机壳上件按 G5 录入的加工要求，在 FreeCAD 里按视图显示三维标注，逐个截图；
再出一张模型缺陷图（严格检查报的面标品红）。拼字幕、出视频用 compose.py。

    FC=~/.freecad/squashfs-root
    FAP_LANG=zh PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/partreq_media/render_housing.py <housing_upper.step> <输出目录> [严格检查结果 json]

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
STEP, OUT = sys.argv[1], Path(sys.argv[2])
STRICT = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8")) if len(sys.argv) > 3 else None
OUT.mkdir(parents=True, exist_ok=True)
EXAMPLE = ROOT / "examples" / "partreq" / "wqls_housing_upper.json"

# 每个视图要框进来的范围（特征）；视线方向用视图里存的相机
FRAME = {"上轴孔系与基准 B": None, "针杆孔": ["needle"], "电机座": ["spigot", "flange"], "面板口法兰": ["panel"], "接合面与销孔": ["joint", "pins"],
         "整件通用": None, "全部": None}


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
    shape = M.load_step(STEP)
    obj = doc.addObject("Part::Feature", "HousingUpper")
    obj.Shape = shape
    doc.recompute()
    mw = Gui.getMainWindow()
    mw.resize(1920, 1200)
    gd = Gui.getDocument(doc.Name)
    view = gd.ActiveView
    view.setCameraType("Orthographic")
    faces = M.read_faces(shape)
    rd = ReqDoc.load(EXAMPLE, faces, M.sha256_file(STEP))
    errs, rep = rd.check()
    assert not errs, errs
    ann = PV.Annotations(view, obj, faces)
    ann.use_shading()
    ann.alpha = 0.55                      # 半透明：轴承孔、针杆孔在机壳里面
    ff = rd.feature_faces(rep)
    shots = []
    for k, v in enumerate(rd.data["views"]):
        direction, feats = v["camera"]["direction"], FRAME[v["name"]]
        ann.update(rd, rep, v["show"], mode="tightness")
        pump()
        if feats:
            pts = [App.Vector(*faces[i]["center"]) for f in feats for i in ff[f]]
            c0 = sum(pts, App.Vector()) * (1.0 / len(pts))
            pts += [c0 + App.Vector(s * ann.h * 13, t * ann.h * 13, u * ann.h * 11) for s in (-1, 1) for t in (-1, 1) for u in (-1, 1)]
        else:
            b = shape.BoundBox
            pts = [App.Vector(x, y, z) for x in (b.XMin, b.XMax) for y in (b.YMin, b.YMax) for z in (b.ZMin, b.ZMax)]
        frame(view, direction, pts, margin=1.15 if feats else 1.05)
        pump()
        name = f"view{k + 1}.png"
        view.saveImage(str(OUT / name), 1920, 1200, "White")
        shots.append({"file": name, "view": v["name"], "show": v["show"]})
    # 按核对结果上色的全貌
    ann.update(rd, rep, None, mode="status")
    pump()
    view.saveImage(str(OUT / "status.png"), 1920, 1200, "White")
    shots.append({"file": "status.png", "view": "按核对结果上色"})
    if STRICT:
        s = STRICT["housing_upper"]["strict"]
        bad = [f["index"] for f in s["faces"]] + [i for p in s["self_intersections"] for i in p["faces"]]
        ann.update(rd, rep, [], defects=bad, datums=False)
        b = shape.BoundBox
        frame(view, (0.35, 1.0, -0.45), [App.Vector(x, y, z) for x in (b.XMin, b.XMax) for y in (b.YMin, b.YMax)
                                         for z in (b.ZMin, b.ZMax)], margin=1.05)
        pump()
        view.saveImage(str(OUT / "defects.png"), 1920, 1200, "White")
        shots.append({"file": "defects.png", "view": "模型缺陷（品红）", "n": len(set(bad))})
    (OUT / "shots.json").write_text(json.dumps({"shots": shots, "report": rep.to_dict()}, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    print("done", len(shots))


main()
App.closeDocument("PartReq")
sys.exit(0)
