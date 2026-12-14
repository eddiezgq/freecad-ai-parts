"""问渠CAM 例子库（ADR-0248，对标清单 I4）：例子 05–12 的零件、作业、正式程序、教程。不开界面，用 FreeCAD 的 Python 跑：

    <FreeCAD 的 python> examples/wenquest-cam/build_library.py [--only 05,07] [--save]

每个例子：脚本建零件 → 新建作业 → 加工序 → 计算 → 逐道确认 → 未知项逐条确认 → 再算出正式程序。
--save：存 `<零件>.FCStd`（设好的作业）、`<零件>.step`、正式程序、results.json，并更新 catalog.json。
示例机床、示例刀具库都是虚构的，只用来演示。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("FAP_LANG", "zh")             # 例子文件里的工序名、说明用中文（界面另按用户的语言显示）
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------- 零件
def flange():
    """法兰盘：Ø120 × 20 盘；中心 Ø30 通孔；Ø90 节圆上 4 个 M10 螺纹孔（Ø8.5 底孔，深 15 盲孔）、2 个 Ø11 通孔带 90° 锪孔口 Ø15"""
    import FreeCAD as App
    import Part

    s = Part.makeCylinder(60, 20)
    s = s.cut(Part.makeCylinder(15, 20))
    for k in range(4):
        a = math.radians(90 * k + 45)
        s = s.cut(Part.makeCylinder(4.25, 15, App.Vector(45 * math.cos(a), 45 * math.sin(a), 5)))
    for x in (-45.0, 45.0):
        s = s.cut(Part.makeCylinder(5.5, 20, App.Vector(x, 0, 0)))
        s = s.cut(Part.makeCone(5.5, 7.5, 2.0, App.Vector(x, 0, 18)))
    return s.removeSplitter()


def mold_cavity():
    """模具型腔：100 × 80 × 40 块，顶面一个 60 × 40 的腔，腔底是起伏曲面（Z 28–32，即深 8–12）"""
    import FreeCAD as App
    import Part

    b = Part.makeBox(100, 80, 40)
    n = 24
    pts = [[App.Vector(20 + 60 * i / n, 20 + 40 * j / n, 30 + 2 * math.sin(math.pi * i / n) * math.cos(1.5 * math.pi * j / n))
            for j in range(n + 1)] for i in range(n + 1)]
    bs = Part.BSplineSurface()
    bs.interpolate(pts)
    cav = bs.toShape().extrude(App.Vector(0, 0, 15))
    return b.cut(cav).removeSplitter()


def nameplate():
    """铭牌：80 × 40 × 6 板"""
    import FreeCAD  # noqa: F401  (先载 FreeCAD 再载 Part，不然 Part 载不进来)
    import Part

    return Part.makeBox(80, 40, 6)


def probe_block():
    """测头检测：80 × 60 × 30 块，Ø20 深 15 的平底孔（Ø10 立铣刀螺旋铣）、旁边 20 × 30 × 6 的型腔"""
    import FreeCAD as App
    import Part

    b = Part.makeBox(80, 60, 30)
    b = b.cut(Part.makeCylinder(10, 15, App.Vector(25, 30, 15)))
    return b.cut(Part.makeBox(20, 30, 6, App.Vector(50, 15, 24))).removeSplitter()


def small_block():
    """多工位的小块：50 × 30 × 20，顶面 20 × 12 × 4 的槽、一个 Ø8.5 通孔"""
    import FreeCAD as App
    import Part

    b = Part.makeBox(50, 30, 20)
    b = b.cut(Part.makeBox(20, 12, 4, App.Vector(8, 9, 16)))
    return b.cut(Part.makeCylinder(4.25, 20, App.Vector(40, 15, 0))).removeSplitter()


def millturn_shaft():
    """车铣轴（轴线沿 Z）：Ø30 × 30、Ø40 × 30、Ø30 × 40；右端 Ø30 段上 8 宽 × 4 深、全长 25 的键槽（从 +X 侧铣，两端半圆）"""
    import FreeCAD as App
    import Part

    s = Part.makeCylinder(15, 30).fuse(Part.makeCylinder(20, 30, App.Vector(0, 0, 30)))
    s = s.fuse(Part.makeCylinder(15, 40, App.Vector(0, 0, 60)))
    x0, z0, z1 = 11.0, 69.0, 86.0
    key = Part.makeBox(10, 8, z1 - z0, App.Vector(x0, -4, z0))
    for z in (z0, z1):
        key = key.fuse(Part.makeCylinder(4, 10, App.Vector(x0, 0, z), App.Vector(1, 0, 0)))
    return s.cut(key).removeSplitter()


def thread_block():
    """铣螺纹：60 × 60 × 25 块，中心 M20 螺纹孔（粗牙 2.5，底孔 Ø17.5 通），一角 Ø16 通孔"""
    import FreeCAD as App
    import Part

    b = Part.makeBox(60, 60, 25)
    b = b.cut(Part.makeCylinder(8.75, 25, App.Vector(30, 30, 0)))
    return b.cut(Part.makeCylinder(8, 25, App.Vector(12, 12, 0))).removeSplitter()


def dome():
    """五轴曲面：R40 半球顶坐在 120 × 120 × 15 的底座上"""
    import FreeCAD as App
    import Part

    s = Part.makeSphere(40, App.Vector(0, 0, 15)).common(Part.makeBox(100, 100, 50, App.Vector(-50, -50, 15)))
    return s.fuse(Part.makeBox(120, 120, 15, App.Vector(-60, -60, 0))).removeSplitter()


# ---------------------------------------------------------------- 作业
def _doc(name: str, shape):
    import FreeCAD as App

    doc = App.newDocument(name)
    doc.UndoMode = 0
    p = doc.addObject("Part::Feature", name)
    p.Shape = shape
    doc.recompute()
    return doc, p


def _errors(r) -> list[str]:
    return [c["text"] for p in r["data"].get("programs", []) for c in p["checks"] if c["level"] == "error"]


def release(job, extra_posts=()) -> dict:
    """计算 → 逐道确认 → 未知项逐条确认 → 再算出正式程序；extra_posts 另出几家的程序。→ {"r", "programs": {文件名: 程序}}"""
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_objects as CO

    r = CO.calculate(job)
    errs = _errors(r)
    if errs:
        raise RuntimeError(f"{job.Label}：草稿就有错误：{errs[:3]}")
    for s in CO.setups(job):
        for o in CO.ops(s):
            CO.confirm(o, by="示例")
    r = CO.calculate(job)
    ids = [u["id"] for u in S.unconfirmed(r)]
    if ids:
        CO.acknowledge_unknowns(job, ids)
        r = CO.calculate(job)
    errs = _errors(r)
    if extra_posts is None:                           # 只仿真不出程序（车铣：动力刀、C 轴的 M 代码要按机床说明书填进后处理配置）
        left = [e for e in errs if "millturn" not in e]
        if left:
            raise RuntimeError(f"{job.Label}：确认后有错误：{left[:3]}")
        return {"r": r, "programs": {}, "not_released": errs}
    if errs:
        raise RuntimeError(f"{job.Label}：确认后有错误：{errs[:3]}")
    progs = dict(json.loads(job.Programs or "{}"))
    if not progs:
        raise RuntimeError(f"{job.Label}：没有出正式程序")
    main_post = job.Post
    for post in extra_posts:
        job.Post = post
        r2 = CO.calculate(job)
        ids = [u["id"] for u in S.unconfirmed(r2)]
        if ids:
            CO.acknowledge_unknowns(job, sorted(set(ids) | set(json.loads(job.AckUnknowns or "[]"))))
            r2 = CO.calculate(job)
        more = json.loads(job.Programs or "{}")
        if not more:
            raise RuntimeError(f"{job.Label}：{post} 没出正式程序：{_errors(r2)[:3]}")
        progs.update(more)
    if extra_posts:
        job.Post = main_post
        r = CO.calculate(job)
    return {"r": r, "programs": progs}


def ex05():
    """法兰盘：钻孔、攻丝、锪孔口、螺旋铣孔"""
    from freecad_addon.fc import cam_objects as CO

    doc, p = _doc("Flange", flange())
    job = CO.new_job(doc, p, "mill", machine="EX-VMC", post="fanuc")
    job.Item = "法兰盘（示例）"
    CO.draft(job)                                   # 规则起草：按孔特征定钻孔、锪孔口、螺旋铣孔
    CO.add_op(CO.setups(job)[0], "tap")              # Ø8.5 盲孔推测是 M10 螺纹底孔：人确认后加攻丝
    return doc, job, ("siemens",)


def ex06():
    """模具型腔：三维开粗、等残高精加工、清根"""
    from freecad_addon.fc import cam_objects as CO

    doc, p = _doc("MoldCavity", mold_cavity())
    job = CO.new_job(doc, p, "mill", machine="EX-VMC", post="fanuc")
    job.Item = "模具型腔（示例）"
    s = CO.setups(job)[0]
    for k in ("rough3d", "scallop", "pencil"):
        CO.add_op(s, k)
    return doc, job, ("heidenhain",)


def ex07():
    """铭牌：沿线刻文字、V 刻文字"""
    from freecad_addon.fc import cam_objects as CO

    doc, p = _doc("Nameplate", nameplate())
    job = CO.new_job(doc, p, "mill", machine="EX-VMC", post="fanuc")
    job.Item = "铭牌（示例）"
    s = CO.setups(job)[0]
    CO.add_op(s, "engrave", engrave={"text": "WENQUEST", "x": 6, "y": 24, "size": 8, "depth": 0.2})
    CO.add_op(s, "engrave", engrave={"text": "CAM 2026", "x": 6, "y": 6, "size": 10, "depth": 1.0, "mode": "vcarve"})
    return doc, job, ("siemens",)


def ex08():
    """测头在机检测：铣完孔和型腔，测头测孔径、孔位（只测量，不改零点）"""
    from freecad_addon.fc import cam_objects as CO

    doc, p = _doc("ProbeBlock", probe_block())
    job = CO.new_job(doc, p, "mill", machine="EX-VMC", post="fanuc")
    job.Item = "测头在机检测（示例）"
    s = CO.setups(job)[0]
    CO.add_op(s, "pocket")                          # 铣削作业的毛坯是方料：孔要先铣出来，测头才有东西可测
    CO.add_op(s, "helix")                           # 平底孔归孔加工（ADR-0106 Q3b），型腔工序不铣
    cyl = next(f"Face{i + 1}" for i, f in enumerate(p.Shape.Faces) if type(f.Surface).__name__ == "Cylinder")
    op = CO.add_op(s, "probe", edges=[cyl])
    op.ProbeAction = "inspect"
    op.ProbeTol = 0.05                              # 例子设的尺寸公差 ±0.05 mm，超差由机床上的宏程序报警
    CO.regenerate_probe(op)
    return doc, job, ("siemens",)


def ex09():
    """多工位：同一个小块排 4 个工位"""
    from freecad_addon.fc import cam_objects as CO

    doc, p = _doc("SmallBlock", small_block())
    job = CO.new_job(doc, p, "mill", machine="EX-VMC", post="fanuc")
    job.Item = "多工位小块（示例）"
    if not hasattr(job, "Stations"):
        job.Proxy.setup(job)
    job.Stations = 4
    job.StationPitch = "70, 0"                      # 一排 4 台虎钳，零点间距 70 mm
    s = CO.setups(job)[0]
    for k in ("pocket", "drill"):
        CO.add_op(s, k)
    return doc, job, ("siemens",)


def ex10():
    """车铣轴：车外圆 + 动力刀铣键槽"""
    from freecad_addon.fc import cam_objects as CO

    doc, p = _doc("MillTurnShaft", millturn_shaft())
    job = CO.new_job(doc, p, "turn", machine="EX-MT-CY", post="fanuc")
    job.Item = "车铣轴（示例）"
    CO.draft(job)
    key = next(f"Face{i + 1}" for i, f in enumerate(p.Shape.Faces)
               if type(f.Surface).__name__ == "Plane" and abs(f.normalAt(0, 0).x - 1) < 1e-6 and f.BoundBox.XMin > 10)
    right = next(s for s in CO.setups(job) if s.Side == "right") if any(s.Side == "right" for s in CO.setups(job)) else CO.setups(job)[0]
    CO.add_live_op(right, "live_keyway", key)
    return doc, job, None                             # 示例车铣中心的动力刀、C 轴 M 代码没有出处：只仿真，不出正式程序


def ex11():
    """铣螺纹：M20 螺纹孔铣螺纹、角上 Ø16 孔螺旋铣"""
    from freecad_addon.fc import cam_objects as CO

    doc, p = _doc("ThreadBlock", thread_block())
    job = CO.new_job(doc, p, "mill", machine="EX-VMC", post="fanuc")
    job.Item = "铣螺纹（示例）"
    s = CO.setups(job)[0]
    for k in ("helix", "helix", "thread_mill"):      # 两个孔各螺旋铣一道（M20 的底孔 Ø17.5 先铣出来），再铣螺纹
        CO.add_op(s, k)
    return doc, job, ("siemens",)


def ex12():
    """五轴曲面：半球顶曲面精加工，刀轴背离球心、倾角上限 30°"""
    from freecad_addon.fc import cam_objects as CO

    doc, p = _doc("Dome", dome())
    job = CO.new_job(doc, p, "mill", machine="EX-5AX-AC", post="siemens")
    job.Item = "五轴半球顶（示例）"
    s = CO.setups(job)[0]
    sph = next(f"Face{i + 1}" for i, f in enumerate(p.Shape.Faces) if type(f.Surface).__name__ == "Sphere")
    op = CO.add_five_op(s, "surface5", [sph])
    if not op.Vc:                                     # 示例刀具库的球头刀没写这个材料组的样本参数：填示例值（README 写明）
        op.Vc, op.Feed = 120.0, 0.04
    op.AxisMode, op.AxisRef, op.TiltMax, op.PoleMin = "away_point", "[0, 0, -40]", 30.0, 0.0
    CO.regenerate(op)
    return doc, job, ("fanuc",)


# ---------------------------------------------------------------- 目录、教程
EXAMPLES = {
    "05": {"dir": "05-flange-holes", "file": "flange", "build": ex05,
           "zh": "法兰盘：钻孔、攻丝、锪孔口、螺旋铣孔", "en": "Flange: drilling, tapping, countersinking, helical hole milling",
           "steps_zh": ["新建铣削作业：选零件“Flange”，机床“示例立式加工中心”，后处理 FANUC。",
                        "作业右键“起草”：规则按孔特征定出钻 Ø8.5、锪孔口 Ø15×90°、螺旋铣 Ø11（刀具库里没有 Ø11 钻头，用 Ø10 立铣刀螺旋铣）。",
                        "Ø8.5 盲孔推测是 M10 螺纹底孔（模型上一般不画螺纹）：确认后“新建工序 → 攻丝”。",
                        "“计算并检查”：切削仿真、整机仿真、三维比对都通过；逐道确认工序，未知项逐条确认后出正式程序。",
                        "后处理改成西门子再算一遍：攻丝写 G331 / G332，钻孔写 CYCLE81。"],
           "steps_en": ["New milling job: select the part “Flange”, machine “Example VMC”, post FANUC.",
                        "Right-click the job, “Draft”: the rules pick drilling Ø8.5, countersink Ø15×90°, helical milling Ø11 (no Ø11 drill in the library, so a Ø10 end mill mills it).",
                        "The Ø8.5 blind holes are guessed to be M10 tap drills (threads are usually not modelled): after confirming, “New operation → Tapping”.",
                        "“Calculate and check”: cutting simulation, machine simulation and 3D comparison pass; confirm each operation and each unknown item, then the released program is written.",
                        "Switch the post to Siemens and calculate again: tapping becomes G331 / G332, drilling CYCLE81."],
           "limits_zh": "中心 Ø30 孔示例里当作车床上已做好（刀具库里没有能螺旋铣它的刀）。", "limits_en": "The Ø30 centre hole is treated as done on the lathe (no tool in the library can helix-mill it)."},
    "06": {"dir": "06-mold-cavity", "file": "mold-cavity", "build": ex06,
           "zh": "模具型腔：三维开粗、等残高精加工、清根", "en": "Mould cavity: 3D roughing, scallop finishing, pencil cleanup",
           "steps_zh": ["新建铣削作业：选零件“MoldCavity”（腔底是起伏曲面）。",
                        "新建工序 → 三维开粗：平底刀分层开粗，留余量。",
                        "新建工序 → 等残高精加工：球头刀，残留高 0.005，相邻两圈沿曲面等距；刀路按公差抽稀（ADR-0247）。",
                        "新建工序 → 清根：小球头刀清腔底与侧壁的交线。",
                        "计算并检查、确认、出 FANUC 与海德汉程序。"],
           "steps_en": ["New milling job: select the part “MoldCavity” (a curved cavity floor).",
                        "New operation → 3D roughing: layered roughing with a flat end mill, leaving stock.",
                        "New operation → Scallop finishing: ball end mill, cusp 0.005, rings equidistant along the surface; the toolpath is thinned within tolerance (ADR-0247).",
                        "New operation → Pencil: a small ball cleans the floor–wall junction.",
                        "Calculate and check, confirm, write FANUC and HEIDENHAIN programs."],
           "limits_zh": "", "limits_en": ""},
    "07": {"dir": "07-nameplate", "file": "nameplate", "build": ex07,
           "zh": "铭牌：沿线刻字、V 刻", "en": "Nameplate: trace engraving and V-carving",
           "steps_zh": ["新建铣削作业：选零件“Nameplate”。",
                        "新建工序 → 刻字 / 刻线：不选边，弹框里填“WENQUEST”；工序窗口“刻字”页：字高 8、刻深 0.2、沿线刻、位置 X6 Y24。",
                        "再加一道刻字：“CAM 2026”，字高 10，方式改 V 刻，最大刻深 1（V 形刀走中轴线，笔画越宽刻得越深）。",
                        "计算并检查：刻进零件模型的部分按刻字处理，不算过切；确认后出 FANUC、西门子程序。"],
           "steps_en": ["New milling job: select the part “Nameplate”.",
                        "New operation → Engrave: with no edge selected, type “WENQUEST”; on the “Engrave” page: height 8, depth 0.2, trace, position X6 Y24.",
                        "Add another engraving: “CAM 2026”, height 10, mode V-carve, maximum depth 1 (the V bit follows the medial axis, deeper where strokes are wider).",
                        "Calculate and check: cuts into the part model by engraving are not overcuts; confirm and write FANUC and Siemens programs."],
           "limits_zh": "", "limits_en": ""},
    "08": {"dir": "08-probe-inspect", "file": "probe-block", "build": ex08,
           "zh": "测头在机检测：铣完孔和型腔，测孔径、孔位", "en": "Probing: mill a bore and a pocket, then inspect the bore on the machine",
           "steps_zh": ["新建铣削作业：选零件“ProbeBlock”。",
                        "新建工序 → 铣型腔，再新建工序 → 螺旋铣孔（Ø20 平底孔归孔加工，型腔工序不铣它）。",
                        "在视图里点孔的圆柱面 → 新建工序 → 测头测量：自动认出“孔 Ø20”；工序窗口“测头”页，测完做什么选“只测量”、尺寸公差填 0.05（要用测量结果改零点就选“改工件零点”）。",
                        "计算并检查：测针碰料会报错；确认后出程序——FANUC 写雷尼绍宏 G65 P9814，西门子写 CYCLE977。"],
           "steps_en": ["New milling job: select the part “ProbeBlock”.",
                        "New operation → Pocket, then New operation → Helical milling (the Ø20 flat-bottom bore counts as a hole, not a pocket).",
                        "Click the bore’s cylinder face in the view → New operation → Probing: recognised as “bore Ø20”; on the “Probing” page choose “measure only”, tolerance 0.05 (choose “set work offset” to use the result as G54).",
                        "Calculate and check: the stylus touching material is an error; after confirming, FANUC gets Renishaw G65 P9814, Siemens CYCLE977."],
           "limits_zh": "机床要装测头与宏程序 / 测量循环，测头已标定。海德汉只测量（TCH PROBE 421 等）参数还没按手册核对，暂不出；改成“改工件零点”时海德汉写 TCH PROBE 412。", "limits_en": "The machine needs a probe and the macros / measuring cycles, with the probe calibrated. HEIDENHAIN measure-only (TCH PROBE 421 etc.) is not yet checked against the manual and is not written; with “set work offset” HEIDENHAIN gets TCH PROBE 412."},
    "09": {"dir": "09-multi-station", "file": "small-block", "build": ex09,
           "zh": "多工位：一排 4 个工位", "en": "Multiple stations: four vises in a row",
           "steps_zh": ["新建铣削作业：选零件“SmallBlock”。", "作业设置：工位数 4、相邻工位零点间距“70, 0”、按刀具排序。",
                        "新建工序 → 铣型腔、钻孔。", "计算并检查：每个工位一个工件坐标 G54–G57，一把刀干完所有工位再换刀；确认后出程序。"],
           "steps_en": ["New milling job: select the part “SmallBlock”.", "Job settings: 4 stations, station pitch “70, 0”, order by tool.",
                        "New operations → Pocket, Drilling.", "Calculate and check: one work offset per station (G54–G57), each tool finishes all stations before the next tool; confirm and write programs."],
           "limits_zh": "", "limits_en": ""},
    "10": {"dir": "10-millturn-shaft", "file": "millturn-shaft", "build": ex10,
           "zh": "车铣轴：两头车外圆 + 动力刀铣键槽", "en": "Mill-turn shaft: turning plus a live-tool keyway",
           "steps_zh": ["新建车削作业：选零件“MillTurnShaft”，机床“示例车铣中心 C/Y 轴动力刀”。", "作业右键“起草”：粗车、精车外圆。",
                        "在视图里点键槽底面 → 动力刀工序 → 圆柱面键槽：C 轴定位、动力铣刀沿 Z 铣。", "计算并检查、确认：车削、动力刀铣键槽、整机仿真都通过（出正式程序见“限制”）。"],
           "steps_en": ["New turning job: select the part “MillTurnShaft”, machine “Example mill-turn with C/Y live tools”.", "Right-click the job, “Draft”: roughing and finishing.",
                        "Click the keyway floor in the view → Live-tool operation → Keyway on a cylinder: C-axis positioning, live end mill along Z.", "Calculate and check, confirm: turning, live-tool keyway and machine simulation pass (for the released program see “Limits”)."],
           "limits_zh": "只仿真、不出正式程序：车铣程序要在后处理配置里按机床说明书填动力刀、C 轴的 M 代码（ADR-0110），示例机床是虚构的，没有出处可填。",
           "limits_en": "Simulation only, no released program: a mill-turn program needs the live-tool and C-axis M codes from the machine manual in the post configuration (ADR-0110); the example machine is fictional, so there is nothing to fill in."},
    "11": {"dir": "11-thread-mill", "file": "thread-block", "build": ex11,
           "zh": "铣螺纹：螺旋铣底孔、铣 M20 螺纹", "en": "Thread milling: helical-mill the bores, mill an M20 thread",
           "steps_zh": ["新建铣削作业：选零件“ThreadBlock”。", "新建工序 → 螺旋铣孔（两次：Ø16、Ø17.5）。",
                        "Ø17.5 通孔推测是 M20 螺纹底孔：新建工序 → 铣螺纹（单齿螺纹铣刀，任意螺距）。", "计算并检查、确认、出 FANUC、西门子程序。"],
           "steps_en": ["New milling job: select the part “ThreadBlock”.", "New operation → Helical hole milling (twice: Ø16, Ø17.5).",
                        "The Ø17.5 through hole is guessed to be an M20 tap drill: New operation → Thread milling (single-tooth thread mill, any pitch).", "Calculate and check, confirm, write FANUC and Siemens programs."],
           "limits_zh": "", "limits_en": ""},
    "12": {"dir": "12-dome-5axis", "file": "dome", "build": ex12,
           "zh": "五轴半球顶：曲面精加工、刀轴控制", "en": "5-axis dome: surface finishing with tool axis control",
           "steps_zh": ["新建铣削作业：选零件“Dome”，机床“示例摇篮式五轴加工中心 AC”，后处理西门子。",
                        "在视图里点球面 → 五轴工序 → 五轴曲面精加工（球头刀）。",
                        "工序窗口“刀轴”页：刀轴方式“背离点”，参考 [0, 0, -40]（球心），刀轴与 +Z 夹角上限 30°；应用。",
                        "计算并检查：五轴整机仿真；确认后出西门子 TRAORI、FANUC G43.4 程序。"],
           "steps_en": ["New milling job: select the part “Dome”, machine “Example trunnion 5-axis AC”, post Siemens.",
                        "Click the sphere face → 5-axis operation → 5-axis surface finishing (ball end mill).",
                        "“Tool axis” page: mode “away from point”, reference [0, 0, -40] (the sphere centre), maximum angle from +Z 30°; apply.",
                        "Calculate and check: 5-axis machine simulation; after confirming, Siemens TRAORI and FANUC G43.4 programs."],
           "limits_zh": "示例刀具库的 Ø6 球头刀没写钢件的样本切削参数，例子里填示例值 vc 120 m/min、fz 0.04 mm（不是厂家推荐值）。",
           "limits_en": "The example Ø6 ball end mill has no catalogue cutting data for steel; the example uses vc 120 m/min, fz 0.04 mm (not manufacturer values)."},
}


def readme(n: str, meta: dict, res: dict) -> str:
    progs = sorted(res["programs"])
    s = [f"# 例子 {n}：{meta['zh']} / Example {n}: {meta['en']}", "",
         (f"零件 `{meta['file']}.step`，设好的作业 `{meta['file']}.FCStd`（在 FreeCAD 里打开，或问渠CAM 菜单“打开例子…”）。"
          f" / Part `{meta['file']}.step`, ready-made job `{meta['file']}.FCStd` (open it in FreeCAD, or WenQuest CAM menu “Open example…”)."), "",
         ("示例机床、示例刀具库都是虚构的，只用来演示；正式加工前换成自己的机床、刀具。"
          " / The example machine and tool library are fictional, for demonstration only; use your own machine and tools for real work."), "",
         "## 步骤 / Steps", ""]
    for i, (z, e) in enumerate(zip(meta["steps_zh"], meta["steps_en"], strict=True), 1):
        s += [f"{i}. {z}", f"   {e}"]
    s += ["", "## 结果 / Results", "", f"- 加工时间 / machining time: {res['summary']['total_time_s']:.0f} s",
          (f"- 正式程序 / released programs: {', '.join(f'`{p}`' for p in progs)}" if progs else
           "- 正式程序 / released programs: —（见限制 / see Limits）"), ""]
    if meta["limits_zh"]:
        s += ["## 限制 / Limits", "", f"- {meta['limits_zh']}", f"  {meta['limits_en']}", ""]
    return "\n".join(s)


def save(n: str, doc, job, res) -> list[Path]:
    meta = EXAMPLES[n]
    out = HERE / meta["dir"]
    out.mkdir(parents=True, exist_ok=True)
    files = []
    step = out / f"{meta['file']}.step"
    job.Model.Shape.exportStep(str(step))
    files.append(step)
    for name, text in res["programs"].items():
        f = out / name
        f.write_text(text, encoding="utf-8")
        files.append(f)
    summary = {"total_time_s": round(float(res["r"]["data"]["total_time_s"]), 2),
               "programs": sorted(res["programs"]),
               "machine": res["r"]["data"]["machine"],
               "errors": [e for e in _errors(res["r"]) if e not in res.get("not_released", [])]}
    if res.get("not_released"):                       # 只仿真的例子：不出正式程序的原因（见 README“限制”），不算错误
        summary["not_released"] = res["not_released"]
    (out / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    files.append(out / "results.json")
    (out / "README.md").write_text(readme(n, meta, {**res, "summary": summary}) + "\n", encoding="utf-8")
    files.append(out / "README.md")
    fc = out / f"{meta['file']}.FCStd"
    doc.saveAs(str(fc))
    files.append(fc)
    return files


def write_catalog() -> Path:
    """catalog.json：全部例子（01–04 原有的 + 05–12），“打开例子…”按它列"""
    old = [{"id": "01", "dir": "01-shaft-turning", "file": "shaft.step", "zh": "带螺纹的阶梯轴：车削两次装夹",
            "en": "Threaded stepped shaft: two-setup turning"},
           {"id": "02", "dir": "02-block-milling", "file": "block.step", "zh": "带型腔和孔的块：2.5 轴铣、平口钳", "en": "Block with a pocket and a hole: 2.5-axis milling, vise"},
           {"id": "03", "dir": "03-cone-5axis", "file": "cone.step", "zh": "五轴联动侧刃铣圆锥台", "en": "5-axis swarf milling of a cone"},
           {"id": "04", "dir": "04-four-faces-32", "file": "", "zh": "3+2 定位铣四个斜面", "en": "3+2 milling of four inclined faces"}]
    new = [{"id": n, "dir": m["dir"], "file": f"{m['file']}.FCStd", "zh": m["zh"], "en": m["en"]} for n, m in EXAMPLES.items()]
    p = HERE / "catalog.json"
    p.write_text(json.dumps({"format": "wenquest-cam-examples/1", "examples": old + new}, ensure_ascii=False, indent=1) + "\n",
                 encoding="utf-8")
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="问渠CAM 例子库（ADR-0248）")
    ap.add_argument("--only", default="")
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args(argv)
    import FreeCAD as App

    todo = [x.strip() for x in a.only.split(",") if x.strip()] or list(EXAMPLES)
    for n in todo:
        doc, job, extra = EXAMPLES[n]["build"]()
        res = release(job, extra)
        print(n, EXAMPLES[n]["dir"], sorted(res["programs"]))
        if a.save:
            for f in save(n, doc, job, res):
                print("  ", f.relative_to(ROOT))
        App.closeDocument(doc.Name)
    if a.save:
        print(write_catalog().relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
