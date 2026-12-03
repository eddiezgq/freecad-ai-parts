"""阶段汇报（ADR-0164 第 6 步）：组合夹具接问渠CAM 一路走到程序——画夹具（交给整机仿真的包络）、零件（带加工特征）、
刀路，刀具（刃部 + 刀柄）沿刀路走一遍出动画帧；校核结果、程序开头写进 summary.json。

    FC=~/.freecad/squashfs-root
    FAP_LANG=zh PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/fixture_media/render_cam.py <输出目录> <零件，如 box-b> [元件库 json] [--nokeep]
    python3 tools/fixture_media/compose.py <输出目录> --cam

坐标都是程序坐标（毛坯顶面为 Z0）。夹具画的是交给整机仿真的长方体包络，不是元件的真实外形。
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
NOKEEP = "--nokeep" in sys.argv
OUT = Path(ARGS[0] if ARGS else "fixture_media_cam")
PART = ARGS[1] if len(ARGS) > 1 else "box-b"
STOCK = ARGS[2] if len(ARGS) > 2 else None
del sys.argv[1:]                      # render.py 会读命令行
sys.path.insert(0, str(Path(__file__).resolve().parent))
import render as R

App, Gui, Part = R.App, R.Gui, R.Part
from assist import fixture_design as D
from engine.fixture import plan as P
from freecad_addon.fc import fixture_cam as FCAM

COLORS = {"孔系底板": (0.33, 0.34, 0.36), "支承块": (0.2, 0.45, 0.8), "垫块": (0.35, 0.6, 0.9), "挡块": (0.85, 0.45, 0.1),
          "定位板": (0.95, 0.6, 0.15), "可调支承": (0.1, 0.7, 0.7), "压板": (0.8, 0.15, 0.15),
          "液压转角缸": (0.8, 0.15, 0.15), "液压支撑": (0.1, 0.65, 0.35)}


def color(name: str):
    return next((c for k, c in COLORS.items() if k in name), (0.5, 0.5, 0.5))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    pl, st, co, se = D.load_stock(Path(STOCK) if STOCK else D.CASES / "stock.json")
    se = replace(se, clearance_mm=10.0)
    res = json.loads(R.RESULTS.read_text(encoding="utf-8"))
    part = D.load_part(D.CASES / f"{PART}.json")
    job = FCAM.load_job(D.CASES / "cam" / f"{PART}.json")
    cd = next(x for x in res if x["part"] == part.name)["rounds"][0]["candidates"][0]["candidate"]
    r = FCAM.run(part, job, P.candidate_from_tool(cd), pl, st, co, se, ack_unknowns=True, use_keepout=not NOKEEP)
    ev = r.evaluation
    summary = {"part": part.name, "keepout": not NOKEEP, "table": ev.table(),
               "findings": {k: [[f.status, f.message] for f in x.findings] for k, x in ev.results.items()},
               "source": (json.loads(Path(STOCK).read_text(encoding="utf-8")).get("caption", "") if STOCK else "") or "测试元件库",
               "programs": []}
    if r.cam:
        for p in r.cam["data"]["programs"]:
            nc = (p.get("release") or {}).get("text") or p.get("gcode") or ""
            summary["programs"].append({"number": p.get("number"), "released": bool(p.get("release")),
                                        "head": nc.splitlines()[:28] if isinstance(nc, str) else []})
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    if r.shape is None:
        print("没走到整机仿真：", ev.table())
        import os
        os._exit(0)
    doc = App.newDocument("cam")
    shape = r.shape.copy()
    shape.translate(App.Vector(0, 0, -shape.BoundBox.ZMax))           # 程序坐标：顶面 Z0
    for i, f in enumerate(r.fixtures):
        x0, y0, z0, x1, y1, z1 = f["box_mm"]
        R.add(doc, f"fx{i}", Part.makeBox(x1 - x0, y1 - y0, z1 - z0, App.Vector(x0, y0, z0)), color(f["name"]))
    part_obj = R.add(doc, "part", shape, (0.95, 0.85, 0.3), 30)
    pts = [App.Vector(mv["x"], mv["y"], mv["z"]) for op in r.program["ops"] for mv in op["moves"]
           if mv["t"] in ("feed", "rapid", "drill")]
    cut = []
    for op in r.program["ops"]:
        prev = None
        for mv in op["moves"]:
            p = App.Vector(mv["x"], mv["y"], mv["z"])
            if prev is not None and mv["t"] != "rapid" and (p - prev).Length > 1e-6:
                cut.append(Part.makeLine(prev, p))
            if mv["t"] == "drill":
                cut.append(Part.makeLine(App.Vector(mv["x"], mv["y"], mv.get("r", 2.0)), p))
            prev = p
    if cut:
        path = doc.addObject("Part::Feature", "path")
        path.Shape = Part.Compound(cut)
        path.ViewObject.LineColor = (0.9, 0.0, 0.9)
        path.ViewObject.LineWidth = 2.0
    tool = R.add(doc, "tool", Part.makeCylinder(5, 35).fuse(Part.makeCylinder(17.5, 35, App.Vector(0, 0, 35))), (0.75, 0.75, 0.8))
    doc.recompute()
    R.pump(30)
    v = Gui.ActiveDocument.ActiveView
    v.viewIsometric()
    v.fitAll()
    tool.ViewObject.Visibility = False
    R.shot(OUT / "cam_iso.png")
    v.viewTop()
    v.fitAll()
    R.shot(OUT / "cam_top.png")
    v.viewIsometric()
    v.fitAll()
    tool.ViewObject.Visibility = True
    frames = OUT / "frames"
    frames.mkdir(exist_ok=True)
    caps = []
    step = max(1, len(pts) // 160)
    cap = "刀具沿程序走一遍（快移在夹具最高点 + 10 mm 以上）" if not NOKEEP else "反例：拼装时没排除刀具扫掠区"
    for k, p in enumerate(pts[::step]):
        tool.Placement = App.Placement(p, App.Rotation())
        R.shot(frames / f"f{k:04d}.png", 1280, 800)
        caps.append(cap)
    (OUT / "captions.json").write_text(json.dumps(caps, ensure_ascii=False), encoding="utf-8")
    del part_obj
    print(f"图和帧写到 {OUT}")
    import os
    os._exit(0)


if __name__ == "__main__":
    main()
