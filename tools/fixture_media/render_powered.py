"""阶段汇报（ADR-0164 第 5b 步）：一个测试零件（默认箱体 B）用液压转角缸和液压支撑装夹——AI 的第一个候选（真实模型录制）换成
液压测试元件库（examples/fixtures/stock-hydraulic.json）重新拼装、校核，出图和动画帧。

    FC=~/.freecad/squashfs-root
    FAP_LANG=zh PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/fixture_media/render_powered.py <输出目录> [零件，如 box-b] [元件库 json]
    python3 tools/fixture_media/compose.py <输出目录> --powered

画的是程序查干涉用的包络：缸体、活塞杆、压臂按长方体；淡蓝色半透明的是压臂转开、抬起的扫掠区。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PART = sys.argv[2] if len(sys.argv) > 2 else "box-b"
STOCK = sys.argv[3] if len(sys.argv) > 3 else None      # 元件库 json（企业库里照厂商样本录的，不提交）
SRC = (json.loads(Path(STOCK).read_text(encoding="utf-8")).get("caption", "") if STOCK else "") or "测试用尺寸"
del sys.argv[2:]                     # render.py 把第二个参数当录制结果
sys.path.insert(0, str(Path(__file__).resolve().parent))
import render as R

App, Gui, Part = R.App, R.Gui, R.Part
from assist import fixture_design as D
from engine.fixture import elements as E
from engine.fixture import plan as P
from engine.fixture.assemble import POWERED_CLAMPS, WORK, _pose_point
from freecad_addon.fc.shapes import _primitive

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "fixture_media_powered")
HYD = (0.85, 0.2, 0.1)
SUPPORT = (0.1, 0.65, 0.35)
SWEEP = (0.3, 0.7, 1.0)


def box(b):
    return Part.makeBox(*(b.hi[k] - b.lo[k] for k in range(3)), App.Vector(*b.lo))


def build():
    plates, stock, comps, settings = D.load_stock(Path(STOCK) if STOCK else D.CASES / "stock-hydraulic.json")
    part = D.load_part(D.CASES / f"{PART}.json")
    res = {r["part"]: r for r in json.loads(R.RESULTS.read_text(encoding="utf-8"))}
    cand = P.candidate_from_tool(res[part.name]["rounds"][0]["candidates"][0]["candidate"])
    ev = P.evaluate(cand, part, plates, stock, comps, settings)
    a = ev.assembly
    assert a.status == "ok", a.stuck
    doc = App.newDocument("hydraulic")
    pc = next(p for p in plates if p["id"] == a.plate)
    ps = R.fixture_shape(pc).copy()
    ps.translate(App.Vector(0, 0, -pc["params"]["height_mm"]["value"]))
    objs = {"plate": R.add(doc, "plate", ps, R.COL["base_plate"]), "locate": [], "work": [], "clamp": [], "sweep": []}
    for c in a.columns:
        top = c.parts[-1]
        k = top.elem.kind
        if k in POWERED_CLAMPS:
            base = [R.add(doc, f"{c.target}_{c.cell}_{i}", R.elem_shape(p), R.COL.get(p.elem.kind, (0.5, 0.5, 0.5)))
                    for i, p in enumerate(c.parts[:-1])]
            body = R.add(doc, f"cyl_{c.cell[0]}_{c.cell[1]}", world(top, body_prims(top, comps)), HYD)
            arm = R.add(doc, f"arm_{c.cell[0]}_{c.cell[1]}", arm_shape(top, comps, c.press, 0.0, 0.0), HYD)
            sw = R.add(doc, f"sweep_{c.cell[0]}_{c.cell[1]}", box(top.sweep), SWEEP, 80)
            objs["clamp"].append((c, base + [body], arm))
            objs["sweep"].append(sw)
        else:
            col = SUPPORT if k in WORK else R.COL.get(k, (0.5, 0.5, 0.5))
            shapes = []
            for p in c.parts:
                if p.elem.kind in WORK:                     # 液压支撑：法兰、缸体、柱塞伸到托住零件的高度
                    comp = json.loads(json.dumps(comps[p.elem.comp_id]))
                    comp["params"]["height_mm"]["value"] = p.elem.H
                    shapes.append(world(p, E.powered_parts(comp)))
                else:
                    shapes.append(R.elem_shape(p))
            for i, s in enumerate(shapes):
                o = R.add(doc, f"{c.target}_{c.cell[0]}_{c.cell[1]}_{i}", s,
                          col if i == len(shapes) - 1 else R.COL.get(c.parts[i].elem.kind, (0.5, 0.5, 0.5)))
                objs["work" if k in WORK else "locate"].append((c.target, o))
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
    objs["part"] = R.add(doc, "part", shapes[0].fuse(shapes[1:]) if len(shapes) > 1 else shapes[0], (0.95, 0.85, 0.3), 55)
    markers = [R.add(doc, f"pt_{n}", Part.makeSphere(3.5, App.Vector(*p)), (0.0, 0.8, 0.0)) for n, p, _ in a.contacts]
    for c in a.columns:
        if c.press:
            markers.append(R.add(doc, f"press_{c.cell[0]}_{c.cell[1]}", Part.makeSphere(4, App.Vector(*c.press)), (0.9, 0.0, 0.9)))
        elif c.parts[-1].elem.kind in WORK:
            markers.append(R.add(doc, f"ws_{c.cell[0]}_{c.cell[1]}", Part.makeSphere(4, App.Vector(*c.contact)), (0.0, 0.4, 1.0)))
    objs["markers"] = markers
    doc.recompute()
    return doc, objs, ev, cand, part, settings, comps


def world(top, prims):
    """元件坐标的外形描述 → 底板坐标的实体（按元件的转角、原点摆好）"""
    shape = None
    for q in prims:
        s = _primitive(q)
        shape = s if shape is None else shape.fuse(s)
    shape.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), top.rot)
    shape.translate(App.Vector(*top.origin))
    return shape


def _moving(prims, comp):
    body_h = (comp["params"].get("body_height_mm") or comp["params"]["height_mm"])["value"]
    return [q for q in prims if q["shape"] == "bar" or (q["shape"] == "cylinder" and q["base_mm"][2] >= body_h - 1e-6)]


def body_prims(top, comps):
    comp = comps[top.elem.comp_id]
    prims = E.powered_parts(comp, reach=top.elem.reach)
    moving = _moving(prims, comp)
    return [q for q in prims if q not in moving]


def arm_shape(top, comps, press, arm_deg, lift):
    """活塞杆 + 压臂 + 压紧螺钉：按实际臂长、压紧高度，转过 arm_deg（元件坐标，逆时针为正）、抬起 lift"""
    comp = comps[top.elem.comp_id]
    prims = E.powered_parts(comp, reach=top.elem.reach, press_z=press[2] - top.origin[2], arm_deg=arm_deg, lift=lift,
                            bolt=top.elem.g("contact_bolt_length_mm"))
    return world(top, _moving(prims, comp))


def pose_arm(obj, c, comps, angle_deg, lift):
    obj.Shape = arm_shape(c.parts[-1], comps, c.press, angle_deg, lift)
    R.add_colors(obj, HYD)


def animate(doc, objs, ev, settings, comps):
    v = Gui.ActiveDocument.ActiveView
    frames = OUT / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    caps: list[str] = []
    cap = [""]

    def fr(n):
        for _ in range(n):
            R.shot(frames / f"f{len(caps):04d}.png", 1280, 800)
            caps.append(cap[0])

    v.viewIsometric()
    v.fitAll()
    R.pump(5)
    everything = [o for o in doc.Objects if o.Name != "plate"]
    for o in everything:
        o.ViewObject.Visibility = False
    cap[0] = "1. 孔系底板"
    fr(10)
    for tgt, o in objs["locate"]:
        cap[0] = f"2. 定位点 {tgt}（垫块叠高 + 工作元件）"
        o.ViewObject.Visibility = True
        fr(4)
    if objs["work"]:
        cap[0] = "3. 液压支撑（绿色）：定位后才锁住，只加刚性，不当定位点"
        for _, o in objs["work"]:
            o.ViewObject.Visibility = True
        fr(12)
    cap[0] = "4. 液压转角缸装好，压臂在松开位置（转开、抬起：转角行程 + 压紧行程）"
    opened = []
    for c, fixed, arm in objs["clamp"]:
        e = c.parts[-1].elem
        sign = 1 if e.swing[1] == "cw" else -1             # 压下时顺时针转 → 松开的位置在逆时针一侧
        sw = e.g("swing_stroke_mm") or 0.0
        opened.append((arm, c, sign * e.swing[0], e.stroke, sw))
        for o in [*fixed, arm]:
            o.ViewObject.Visibility = True
        pose_arm(arm, c, comps, sign * e.swing[0], e.stroke + sw)
    fr(12)
    cap[0] = "5. 放上零件，靠紧挡块"
    objs["part"].ViewObject.Visibility = True
    fr(12)
    if objs["work"]:
        cap[0] = "6. 先给液压支撑通压锁住"
        fr(8)
    cap[0] = f"7. 再夹紧：压臂转过来，然后往下压（液压 {settings.pressure_mpa['hydraulic']:g} MPa）"
    for k in range(1, 13):                                 # 边转边降一个转角行程
        for arm, c, ang, stroke, sw in opened:
            pose_arm(arm, c, comps, ang * (1 - k / 12), stroke + sw * (1 - k / 12))
        fr(1)
    for k in range(1, 7):                                  # 再直着压下一个压紧行程
        for arm, c, _, stroke, _ in opened:
            pose_arm(arm, c, comps, 0.0, stroke * (1 - k / 6))
        fr(1)
    fr(6)
    cap[0] = "8. 淡蓝：压臂转开、抬起扫过的区域，程序查过不碰零件、不碰别的元件"
    for o in objs["sweep"]:
        o.ViewObject.Visibility = True
    fr(18)
    for o in objs["sweep"]:
        o.ViewObject.Visibility = False
    t = ev.table()
    ok = "、".join(k for k in ("F1", "F2", "F3", "F5", "气液压") if t.get(k) == "pass")
    cap[0] = f"9. 绿点定位、紫点压紧{'、蓝点液压支撑' if objs['work'] else ''}；{ok} 通过"
    for o in objs["markers"]:
        o.ViewObject.Visibility = True
    fr(16)
    cap[0] = f"AI 的第一个方案换成液压件，程序重新拼装、校核通过（{SRC}）"
    center = objs["plate"].Shape.BoundBox.Center
    base = {o.Name: o.Placement for o in doc.Objects}
    for k in range(1, 73):
        r = App.Placement(App.Vector(0, 0, 0), App.Rotation(App.Vector(0, 0, 1), 5 * k), center)
        for o in doc.Objects:
            o.Placement = r.multiply(base[o.Name])
        fr(1)
    for o in doc.Objects:
        o.Placement = base[o.Name]
    (OUT / "captions.json").write_text(json.dumps(caps, ensure_ascii=False), encoding="utf-8")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    doc, objs, ev, cand, part, settings, comps = build()
    for o in objs["sweep"]:
        o.ViewObject.Visibility = False
    R.pump(30)
    v = Gui.ActiveDocument.ActiveView
    v.viewIsometric()
    v.fitAll()
    R.shot(OUT / "powered_iso.png")
    for o in objs["sweep"]:
        o.ViewObject.Visibility = True
    v.viewTop()
    v.fitAll()
    R.shot(OUT / "powered_top.png")
    for o in objs["sweep"]:
        o.ViewObject.Visibility = False
    a = ev.assembly
    summary = {"source": SRC, "part": part.name, "pressure": settings.pressure_mpa.get("hydraulic"), "candidate": cand.name, "table": ev.table(), "steps": a.steps,
               "findings": {k: [[f.status, f.message] for f in r.findings] for k, r in ev.results.items()},
               "bom": a.bom, "pieces": sum(a.bom.values())}
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    animate(doc, objs, ev, settings, comps)
    print(f"图和帧写到 {OUT}")
    import os
    os._exit(0)


if __name__ == "__main__":
    main()
