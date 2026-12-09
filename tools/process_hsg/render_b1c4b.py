"""B1c-4b 汇报图（ADR-0164 第 13.2.2 节）：机壳每道工序、每次装夹在 FreeCAD 里显示定位面、夹紧部位、辅助支承、做出的面、
测点与测出的轴线，从定位一侧和加工一侧各截一张。

    FC=~/.freecad/squashfs-root
    PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/process_hsg/render_b1c4b.py <STEP 目录> <输出目录>

STEP 目录里要有问渠 `tools/wqls/cad/housing.py` 生成的 `housing_upper.step`、`housing_lower.step`（不进仓库）。
输出每张图和 `shots.json`（每次装夹的表头、没法显示的、几个角色同一个面的、在模型上没找到的面）。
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

from freecad_addon.core import process_view_doc as D
from freecad_addon.fc import partreq_model as M
from freecad_addon.fc import partreq_view as PV
from freecad_addon.fc.process_view import ProcessView

APP = QtWidgets.QApplication.instance()
STEPDIR, OUT = Path(sys.argv[1]), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
EX = ROOT / "examples"
FILES = {"u": "housing_upper.step", "l": "housing_lower.step"}


def pump(n: int = 40) -> None:
    for _ in range(n):
        APP.processEvents()


def frame(view, direction, pts, margin=1.0) -> None:
    """正交相机：沿 direction 看，框住 pts（与 tools/partreq_media/render_hsg_f.py 相同）。"""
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


def view_dirs(pv: ProcessView, disp) -> list[tuple[str, App.Vector]]:
    """定位一侧：看向定位面、夹紧部位（相机方向与这些面的平均外法向相反，再斜一点看出立体）；加工一侧：反过来。"""
    n = App.Vector()
    for key, idx in pv.resolved.items():
        if key.split()[0] in ("made", "measure"):
            continue
        for i in idx:
            f = pv.faces[i]
            if f.get("normal"):
                n += App.Vector(*f["normal"])
            else:
                n += PV._unit(App.Vector(*f["center"]) - pv.center)
    n = PV._unit(n) if n.Length > 1e-6 else App.Vector(0, 0, -1)
    # 8 个等轴测方向里挑：定位一侧看得最正的（相机方向与外法向最相反），加工一侧取它的反方向
    iso = [PV._unit(App.Vector(x, y, z)) for x in (-1, 1) for y in (-1, 1) for z in (-0.8, 0.8)]
    a = min(iso, key=lambda d: d.dot(n))
    b = a * -1
    return [("定位一侧", a), ("加工一侧", b)]


def main() -> None:
    plan = json.loads((EX / "process" / "wqls_hsg_plan.json").read_text(encoding="utf-8"))
    reqs = {k: json.loads((EX / "partreq" / f"wqls_hsg_{k}.json").read_text(encoding="utf-8")) for k in "ulp"}
    rows = json.loads((EX / "process" / "wqls_hsg_sheet.json").read_text(encoding="utf-8"))["rows"]
    mw = Gui.getMainWindow()
    mw.resize(1920, 1200)
    shots, cache = [], {}
    for su in D.setups(plan):
        disp = D.display(plan, reqs, su["op"], su["setup"], rows)
        key = "+".join(disp["models"])
        if key not in cache:
            for d in list(App.listDocuments()):
                App.closeDocument(d)
            doc = App.newDocument("Proc")
            paths = [str(STEPDIR / FILES[m]) for m in disp["models"]]
            shape = M.load_assembly(paths)[0] if len(paths) > 1 else M.load_step(paths[0])
            obj = doc.addObject("Part::Feature", "Housing")
            obj.Shape = shape
            doc.recompute()
            view = Gui.getDocument(doc.Name).ActiveView
            view.setCameraType("Orthographic")
            pv = ProcessView(view, obj, M.read_faces(shape))
            pv.use_shading()
            pv.alpha = 0.6
            cache = {key: (view, pv, shape)}
        view, pv, shape = cache[key]
        pv.show(disp)
        pump()
        b = shape.BoundBox
        pts = [App.Vector(x, y, z) for x in (b.XMin, b.XMax) for y in (b.YMin, b.YMax) for z in (b.ZMin, b.ZMax)]
        files = []
        for k, (side, d) in enumerate(view_dirs(pv, disp)):
            frame(view, d, pts)
            pump()
            name = f"op{su['op']}_{su['setup']}_{k + 1}.png"
            view.saveImage(str(OUT / name), 1920, 1200, "White")
            files.append({"file": name, "side": side})
        shots.append({"op": su["op"], "setup": su["setup"], "workpiece": su["workpiece"], "files": files,
                      "header": disp["header"], "gaps": disp["gaps"], "notes": disp["notes"], "overlaps": pv.overlaps,
                      "faces": sorted({i for v in pv.resolved.values() for i in v}), "arrows": pv.n_arrows,
                      "unresolved": pv.unresolved, "painted": sorted(pv.painted),
                      "marks": [{"role": m["role"], "tag": m["tag"], "ref": m["ref"],
                                 "faces": len(pv.resolved.get(f"{m['role']} {m['ref']}", []))} for m in disp["marks"]],
                      "points": [{"role": p["role"], "tag": p["tag"], "xyz": p["xyz"]} for p in disp["points"]],
                      "axes": [{"tag": a["tag"], "from": a["from"]} for a in disp["axes"]]})
        print(su["op"], su["setup"], "unresolved", len(pv.unresolved))
    (OUT / "shots.json").write_text(json.dumps({"shots": shots}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("done", len(shots))


main()
sys.exit(0)
