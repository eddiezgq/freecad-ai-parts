"""数控编程（ADR-0059，M11 第二步）：阶梯轴车削、2.5 轴铣削生成 FANUC 风格 G 代码；读任意 FANUC 风格 G 代码（包括 FreeCAD CAM
工作台输出的）算加工时间、仿真切削、检查撞料、过切 / 残留、超程、转速、切削功率。搬自问渠数字工厂第 13 轮。

设置（单位 mm、m/min、mm/r、mm/min）：
  mode: "turn" | "mill" | "check"；machine: 机床 id（analysis/cam/machines.py：示例机床为虚构，企业在 machines.yaml 填自己的）
  kienzle: Kienzle 表行（analysis/common/kienzle.yaml 的 key）；不填时切削功率为待确认
  turn：segments [[直径, 长度], ..]（从左到右）、chamfer_mm、stock_d_mm（毛坯直径；缺省 = 最大直径 + 4 向上取整）、
        face_allow_mm（每端车端面余量，缺省 1）、finish_allow_mm（粗车单边留量，缺省 0.5）、max_rpm（G50 限速，缺省 3000 与机床取小）、
        cut: {"rough": {"vc", "f", "ap"}, "finish": {"vc", "f"}}（缺省见 DEFAULT_CUT）
        先车右端到最大直径段，调头再车左端；每次装夹一个程序，粗车 T01、精车 T02。
        grooves: [{"z": 槽右边（零件坐标，Z0 在零件右端，向左为负）, "width", "d": 槽底直径, "tool_w": 刀宽（缺省 = 槽宽）}]  T03
        threads: [{"z_start", "z_end"（z_end 在左）, "d": 大径, "pitch"}]  外螺纹，T04，G97 恒转速、G32 逐刀，牙底按 ISO 965-1 d3
        bore: {"segments": [[直径, 深度], ..]（从孔口往里）, "drill_d", "drill_depth"（缺省 = 内孔总深）, "from": "right" | "left"}
              先钻 T05（X0）再镗 T06；槽、螺纹按位置自动分到所在的那次装夹
  mill：stock: {"box": [x0, y0, x1, y1]}（上表面 Z0）；features: [
          {"type": "slot", "a": [x, y], "b": [x, y], "width", "depth", "troch": 摆线（ADR-0229）, "pitch": 摆线步距},
          {"type": "pocket", "rect": [x0, y0, x1, y1], "corner_r", "depth"},
          {"type": "contour", "rect": [..], "corner_r", "depth"},
          {"type": "holes", "d", "points": [[x, y], ..], "depth", "depth_ref": "full" | "tip", "tip_angle_deg",
           "through", "breakthrough_mm"}]，每项可给 tool_d 与 cut（缺省见 DEFAULT_CUT）。孔深口径（ADR-0174）：full = 全径深（图纸口径），
           钻尖到 −(depth + L)，L = d/2 / tan(σ/2)，σ 是 tip_angle_deg，没写这组孔不出程序、报未知；tip = 钻尖深（−depth）；没写 depth_ref
           按钻尖深出、报未知；through: true 是通孔，钻尖到 −(毛坯高 stock.height + 破出量 + L)，破出量没写按缺省教学示意值 1 mm
  program：中间格式程序 program {number, title, ops: [{tool: {n, d, kind}, spindle: {rpm}, moves: [...]}]}（FreeCAD CAM 的 2.5 轴刀路换过来的，
         freecad_addon/fc/cam_fc.py）+ stock {box, height}；同样做切削仿真、整机仿真（machine_sim）、正式程序（post）
  check：gcode（程序文本）；可选 stock（车：{"d", "z_right", "z_left"}；铣：{"box"}）与 tools（{刀号: {"kind": "turn" | "groove" | "endmill" |
         "drill", "d" 或 "w"}}）——给了毛坯才仿真
  machine_sim（可选，三种 mode 都认）：整机仿真（analysis/cam/machine_sim.py）——work_offset_mm、fixtures、tool_library、
         tools {刀号: {"tool": 刀具库 id, "length_mm": 刀长}}、clearance_mm、step_mm；铣削毛坯另可给 stock.height。
         turn、mill 生成的程序整机仿真不通过就不输出（gcode 为 null）；check 只报不扣。
  post（可选，turn、mill）：数控系统 fanuc | siemens | gsk（广数只有车）——出正式程序 programs[].release
         {controller, post, version, verified, fingerprint, text}。没给 machine_sim、整机仿真不通过、回读刀路与仿真不一致，都不出（release 为 null）；检查有错误不出；有 unknown 项时，设置里 ack_unknowns（未知项编号 U…或检查原文的列表）
         的列在 release.unconfirmed（{id, text}），确认了的写进程序头、列在 release.confirmed；没确认完的不能保存（cam_study.save 拒绝）。有错误的程序，gcode（仿真用，回放要用）末尾带 (NOT FOR MACHINE: N ERRORS)，not_for_machine 为真。
结果 data：programs [{title, gcode, time（cut_s、rapid_s、tool_s、total_s）, checks [{line, level, text}], sim, power}]、
  total_time_s、verdict（error / warn / unknown / ok：检查中最严重的一级）、complete（没有 unknown 条目才为 true——verdict 是 warn
  或 error 时也要看它：有没查的项）、unknowns（unknown 条目数）、machine（id、name、example）。
  check 模式读不懂的码（不在 sim.G_KNOWN 表里的 G 码、宏变量、M98 / M99、G41 / G42 等）和缺的数据（毛坯、零件、功率、最大进给、
  快移方式、刀具）都记 unknown 条目，不静默通过（M49）。
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
import statistics
import time

import numpy as np

from analysis.cam import arcfit, post, postcfg, postproc, power, sim
from analysis.cam import bar as BAR
from analysis.cam import fixture as FX
from analysis.cam import holders as H
from analysis.cam import machine_model as MM
from analysis.cam import machine_sim as MS
from analysis.cam import machines as M
from analysis.cam import paths as P
from analysis.cam import probe as _PRB
from analysis.cam import toolprops as TP
from analysis.common import progress as _PG
from analysis.common import result

MODULE = {
    "id": "cam", "name": "数控编程", "version": "1",
    "description": "阶梯轴车削、2.5 轴铣削生成 G 代码；检查任意 FANUC 风格程序：时间、仿真、撞料、过切、超程、切削功率",
    "python": ["numpy", "yaml"], "solvers": [],
    "install": '安装：pip install -e ".[fea]"（numpy）',
}
# 缺省切削参数：教学示意值（45 钢、硬质合金车刀 / 立铣刀，高速钢键槽铣刀、麻花钻），搬自数字工厂第 13 轮；按刀具样本改
DEFAULT_CUT = {
    "turn_rough": {"vc": 120.0, "f": 0.3, "ap": 2.5},
    "turn_finish": {"vc": 150.0, "f": 0.15},
    "slot": {"vc": 25.0, "fz": 0.03, "z": 2, "ap": 1.0},
    "endmill": {"vc": 100.0, "fz": 0.04, "z": 4, "ap_d": 0.5, "stepover": 0.45},
    "drill": {"vc": 20.0, "f": 0.12},
    "groove": {"vc": 80.0, "f": 0.05},
    "thread": {"vc": 60.0},
    "lathe_drill": {"vc": 20.0, "f": 0.1},          # 不写 peck：孔深 > 3 倍径按 1 倍径啄钻，与铣床同（书 9 章⑤）
    "bore": {"vc": 100.0, "f": 0.15, "ap": 1.0, "f_finish": 0.08},
    "face_groove": {"vc": 80.0, "f": 0.04},
    "part": {"vc": 80.0, "f": 0.05},
}
ENDMILLS = (20.0, 16.0, 12.0, 10.0, 8.0, 6.0, 5.0, 4.0, 3.0)
LEVEL = {"error": 3, "warn": 2, "unknown": 1}
LIMITS = ["仿真简化：车刀刀尖圆弧按刀具库刀片的 rε（没对应上刀具库的刀按尖刀），钻头按平底，不计刀具变形与让刀",
          "缺省切削参数是教学示意值（45 钢），实际按刀具样本与材料改",
          "机床行程、功率按所选机床的参数；示例机床是虚构的"]


class SetupError(ValueError):
    pass


def _uses_default_cut(setup, mode) -> bool:
    """有工序用了 DEFAULT_CUT（没给切削参数）：铣削看各特征的 cut，车削看 setup.cut 与给定工序的 cut"""
    if mode == "mill":
        return any(not f.get("cut") for f in setup.get("features") or [])
    if mode == "turn":
        if setup.get("cut"):
            return False
        given = setup.get("ops") or {}
        return not any(sp.get("cut") for side in given.values() for sp in side or [])
    return False


def _verdict(progs):
    """最严重的一级（error > warn > unknown > ok）。warn 会盖住 unknown，所以 run() 另给 data.complete 与 data.unknowns：
    有没查的项就是 False——两者一起看，“有提醒”时也看得见还有没查的（M49，27-①）"""
    worst = max((LEVEL.get(c["level"], 0) for p in progs for c in p["checks"]), default=0)
    return {3: "error", 2: "warn", 1: "unknown", 0: "ok"}[worst]


def _unknowns(progs) -> int:
    """没查 / 读不懂的条目数（level unknown）；0 才算查全了（data.complete）"""
    return sum(1 for p in progs for c in p["checks"] if c["level"] == "unknown")


def _cut(given, default):
    return {**default, **(given or {})}


def _msim_hook(setup, mach, parsed):
    """整机仿真（ADR-0104 C1）：设置里有 machine_sim 才跑。返回 (高度图钩子, 钩子查出的问题列表)"""
    cfg = setup.get("machine_sim")
    if not cfg or parsed["lathe"]:
        return None, []
    specs, _ = MS.tool_specs(mach["model"], cfg, parsed)
    extra: list = []
    return MS.heightmap_hook(specs, extra, float(cfg.get("clearance_mm", MS.DEFAULT_CLEARANCE_MM))), extra


def _vise_support_item(cfg, parsed, stock):
    """ADR-0178 第 2 条：平口钳装夹（夹具标 vise）没建垫铁、钳体（夹具标 support）时，刀具进到毛坯底面以下报未知（书 31 章②）"""
    fx = cfg.get("fixtures") or []
    if not any(f.get("vise") for f in fx) or any(f.get("support") for f in fx) or not (stock or {}).get("height"):
        return None
    zb = float(stock.get("top", 0.0)) - float(stock["height"])
    zs = [min(float(mv["a"][2]), float(mv["b"][2])) for mv in parsed["moves"] if mv["t"] != "rapid" and not mv.get("home")]
    if not zs or min(zs) >= zb - 1e-6:
        return None
    return {"line": None, "level": "unknown",
            "text": f"平口钳的垫铁和钳体没建模：刀具低于毛坯底面 {zb - min(zs):.2f} mm 的部分没查碰撞"
                    "（FreeCAD 作业“装夹”写“夹持, 垫铁高, 钳体高”，ADR-0178）"}


VISE_MIN_GRIP_MM = 3.0      # 平口钳最少夹持深度：缺省教学示意值（ADR-0178 第 3 条），作业 fixture.vise.min_grip_mm 可改


def _vise_grip_item(setup, cfg, stock):
    """ADR-0178 第 3 条（书 31 章③）：平口钳钳口夹进毛坯的深度（钳口顶面 − 毛坯底面）不够报错误"""
    jaws = [f for f in cfg.get("fixtures") or [] if f.get("vise") and f.get("box_mm")]
    if not jaws or not (stock or {}).get("height"):
        return None
    zb = float(stock.get("top", 0.0)) - float(stock["height"])
    grip = min(float(f["box_mm"][5]) for f in jaws) - zb
    need = float((((setup.get("fixture") or {}).get("vise")) or {}).get("min_grip_mm", VISE_MIN_GRIP_MM))
    if grip >= need - 1e-9:
        return None
    return {"line": None, "level": "error",
            "text": f"平口钳只夹 {grip:g} mm，最少 {need:g} mm（缺省教学示意值，作业 fixture.vise.min_grip_mm 可改；ADR-0178）"}


def _msim(setup, mach, parsed, gcode, stock, extra, prog, withhold, expect_d=None):
    """跑整机仿真，结果并进程序的检查；withhold 时不通过就扣下程序（ADR-0104 安全底线第 1 条）。
    expect_d：程序按什么刀径算的（{刀号: 直径}）——与刀具库里对应的刀不一样就报错"""
    cfg = setup.get("machine_sim")
    if not cfg:
        return
    res = MS.run(mach["model"], parsed, cfg, stock, gcode)
    if "replay_in" in prog:                      # 整机运动回放（ADR-0152）：回放时按同一份机床模型、仿真设置、毛坯再逆解一遍
        prog["replay_in"]["machine"] = {"model": {k: v for k, v in mach["model"].items() if k != "_dir"},
                                        "dir": str(mach["model"].get("_dir") or ""), "cfg": cfg, "stock": stock}
        if mach.get("nonrtcp"):                  # 没开刀尖跟随的五轴联动：程序是各轴位置，回放解析要按刀长、工件零点正解（否则 B、C 丢了）
            prog["replay_in"]["nonrtcp"] = {str(k): v for k, v in mach["nonrtcp"].items()}
    later: list = []                             # 提醒、未知：并进程序的检查，但不改整机仿真的结论
    if not parsed["lathe"]:
        it = _vise_support_item(cfg, parsed, stock)
        if it:
            later.append(it)
        it = _vise_grip_item(setup, cfg, stock)
        if it:
            extra.append(it)
    measured_used: list = []
    for t, d in (expect_d or {}).items():        # 刀径核对四档（ADR-0162 T9、T10）：名义通过；实测在容差内提醒；实测没写容差未知；其余错误
        lib = (res.get("tool_lib") or {}).get(t)
        if lib is None or lib["tool"].get("diameter_mm") is None:
            continue
        r = TP.diameter_check(lib["tool"], d)
        if r is None:
            continue
        item = {"line": None, "level": r["level"], "text": f"T{t}：{r['text']}"}
        (extra if r["level"] == "error" else later).append(item)
        if r["measured"]:
            m = lib["tool"]["measured"]
            measured_used.append({"t": t, "tool": lib["tool"]["id"], "d_mm": d, "nominal_mm": lib["tool"]["diameter_mm"],
                                  "date": m.get("date"), "by": m.get("by")})
    if not parsed["lathe"]:                      # 直落下刀要刀能过中心（T4）
        for t, lines in TP.plunges(parsed, stock).items():
            lib = (res.get("tool_lib") or {}).get(t)
            it = TP.center_cut_item(lib["tool"], t, lines) if lib else None
            if it:
                (extra if it["level"] == "error" else later).append(it)
    for t, lib in sorted((res.get("tool_lib") or {}).items()):      # 镗杆刚度、L/d（T6–T8）；只在有镗杆数据时查
        if BAR.is_bar(lib["tool"]):
            later += [{"line": None, "level": c["level"], "text": c["text"]} for c in
                      BAR.checks(lib["tool"], lib.get("holder"), lib.get("stickout_mm"), (setup.get("machine_sim") or {}).get("radial_force_n"))
                      if c["level"] != "pass"]
    res = MS.finish(res, extra)
    prog["checks"] += res["checks"] + later
    if measured_used:
        prog["measured_tools"] = measured_used
    prog["machine_sim"] = {"status": res["status"], "fingerprint": res["fingerprint"], "samples": res["samples"],
                           "calibration": res.get("calibration")}      # ADR-0161 C2：用的是名义值还是实测（日期、谁）
    if withhold and res["status"] == "error":
        if "replay_in" in prog:                  # 回放还要看是在哪里撞的：仿真用的程序留给回放，不当正式程序
            prog["replay_in"]["gcode"] = prog["gcode"]
        prog["gcode"] = None
        prog["checks"].append({"line": None, "level": "error", "text": "整机仿真不通过，程序没有输出（改好再算）"})


def _siemens_turn_cycles(setup) -> bool:
    """选的后处理是西门子、配置里车削循环开着（ADR-0190）"""
    ctl = setup.get("post")
    if not ctl:
        return False
    try:
        pc = postproc.posts().get(ctl)
    except postcfg.PostConfigError:
        return False
    return bool(pc and pc["family"] == "siemens" and pc["lathe"] and postcfg.resolved(pc["cfg"])["cycles"]["turn"])


def wear_notes(prog, setup, lathe=False) -> list[dict]:
    """磨损模式刀补（ADR-0223、0224；车床 ADR-0227）的提醒：仿真按磨损为 0 走，机床上按所选系统怎么填"""
    if not post.wear_comp(prog):
        return []
    fam = _post_family(setup.get("post"))
    if lathe:
        return [{"line": None, "level": "warn", "text": (
            "精车 / 精镗用磨损模式刀尖圆弧补偿（外圆 G42、内孔 G41，G40 关）：程序已按刀片名义 rε 补偿好，"
            "机床刀补号的刀尖 R 几何填 0、只填磨损，假想刀尖方位外圆 3、内孔 2（X+ 朝上看的 FANUC 编号）；"
            "填了名义 rε 会多补一个 rε。X+ 朝操作者的机床左右与方位号按说明书核对；大隈 T 码写 6 位，刀尖半径补偿号与刀补号相同。"
            "仿真按磨损为 0 走（ADR-0227）" if fam == "okuma" else
            "精车 / 精镗用磨损模式刀尖圆弧补偿（外圆 G42、内孔 G41，G40 关）：程序已按刀片名义 rε 补偿好，"
            "机床刀补号的刀尖 R 几何填 0、只填磨损，假想刀尖方位外圆 3、内孔 2（X+ 朝上看的 FANUC 编号）；"
            "填了名义 rε 会多补一个 rε。X+ 朝操作者的机床左右与方位号按说明书核对。仿真按磨损为 0 走（ADR-0227）")}]
    return [{"line": None, "level": "warn", "text": (
        "外轮廓用磨损模式刀补（RL / R0）：TOOL CALL 写 DR 负的名义半径抵掉半径，刀具表 R 填刀具半径、磨损填刀具表 DR；"
        "TOOL CALL 的 DR 改掉或删掉会多偏一个半径（零件小一圈）。仿真按磨损为 0 走（ADR-0224）" if fam == "heidenhain" else
        "外轮廓用磨损模式刀补（G41 / G40，D 号与 H 同号）：机床 D 号的几何半径填 0、只填磨损；"
        "填了刀具半径会多偏一个半径（零件小一圈）。仿真按磨损为 0 走（ADR-0223）")}]


def _post_family(ctl):
    """后处理配置的家族（没选、配置坏了都是 None）"""
    if not ctl:
        return None
    try:
        return (postproc.posts().get(ctl) or {}).get("family")
    except postcfg.PostConfigError:
        return None


def _sim_gcode(prog, mach, setup):
    """仿真用的程序：post.post 的 FANUC 写法；选了后处理时加上配置里会动机床的换刀前后动作、选择停（与正式程序一致，ADR-0106 Q5a）；
    配置打开圆弧时，铣削按与正式程序同一个拟合写圆弧（ADR-0180）"""
    ctl = setup.get("post")
    pc = None
    if ctl:
        try:
            pc = postproc.posts().get(ctl)
        except postcfg.PostConfigError:
            pc = None
        if pc and not (_lathe(mach) and pc["lathe"] or not _lathe(mach) and pc["mill"]):
            pc = None
    if pc and not _lathe(mach):
        rcfg = postcfg.resolved(pc["cfg"])
        on, tol = arcfit.enabled(rcfg)
        if on:
            prog = arcfit.apply(prog, tol, helix=arcfit.helix_ok(rcfg), planes=arcfit.planes_ok(rcfg))   # 螺旋、G18 / G19 与正式程序同一个判断
    elif pc:
        rcfg = postcfg.resolved(pc["cfg"])
        on, tol = arcfit.enabled(rcfg)
        if on and arcfit.lathe_ok(rcfg):
            prog = arcfit.apply_lathe(prog, tol)       # 车削圆弧（ADR-0373）：与正式程序同一个拟合
    g = post.post(prog, mach)
    if pc:
        g = postcfg.tool_change_actions(g, postcfg.resolved(pc["cfg"]), mach["kind"] == "lathe")
    return g


AXIS_WORDS = re.compile(r"(?<![A-Z])([XYZIJKRUWABC])([-+]?\d+)(?![\d.])")


def _no_point(text):
    """不带小数点、不是 0 的坐标字（FANUC 等按最小设定单位读：Z5 是 0.005 mm，书 28 章②）"""
    n = 0
    for raw in text.splitlines():
        line = sim._strip(raw)
        if line.startswith("O"):
            continue
        n += sum(1 for _k, v in AXIS_WORDS.findall(line) if int(v) != 0)
    return n


def _same_move(x, y, has):
    """回读两段是否一致（书 28 章②，定义 28.3.1）：类型、终点，以及当时的刀号、主轴转向与转速、进给与进给方式；
    长度补偿号、工件坐标系、冷却、恒线速只在正式程序里写了这类代码时比（有的后处理按配置不写冷却、把恒线速换成恒转速，
    有的写法回读时不还原这些代码——各家独立回读是书 28 章④，另做）。has：正式程序里写了哪几类"""
    if x["t"] != y["t"] or max(abs(u - v) for u, v in zip(x["b"], y["b"], strict=True)) >= 1e-3:
        return False
    if x.get("tool") != y.get("tool"):
        return False
    if "rc" in has and (x.get("rc"), x.get("rcd")) != (y.get("rc"), y.get("rcd")):   # 磨损模式刀补：开关在同一段、D 号相同（ADR-0223）
        return False
    if "tlo" in has and x["t"] != "rapid" and x.get("tlo") != y.get("tlo"):   # 长度补偿只比切削段（海德汉换刀即带补偿，换刀后的快移早开不算）
        return False
    if "wcs" in has and (x.get("wcs") or 54) != (y.get("wcs") or 54):
        return False
    if "cool" in has and x["t"] != "rapid" and bool(x.get("cool")) != bool(y.get("cool")):   # 冷却只比切削段（开冷却早一段、晚一段不算）
        return False
    if x.get("mill") or y.get("mill"):            # 车铣的动力刀：各家用自己的 M 码、S 字开动力头，回读还不还原（书 28 章④另做），主轴状态不比
        return x["t"] == "rapid" or bool(x.get("per_rev")) == bool(y.get("per_rev")) and _same_feed(x, y)
    if bool(x.get("spin")) != bool(y.get("spin")) or (x.get("spin") and bool(x.get("ccw")) != bool(y.get("ccw"))):
        return False
    if "css" in has and x.get("css") is not None:          # 参考是恒线速：回读也要是（参考是恒转速时车铣动力刀的 S 可能被读成恒线速，不比）
        if y.get("css") is None:
            return False
        if x.get("css") is not None and abs(x["css"] - y["css"]) > 0.01 * abs(x["css"]) + 1e-9:
            return False
    rx, ry = float(x.get("rpm") or 0), float(y.get("rpm") or 0)
    if x.get("spin") and x.get("css") is None and y.get("css") is None and rx and ry and abs(rx - ry) > 0.01 * rx + 0.5:
        return False
    if x.get("smax") is not None and y.get("smax") is not None and abs(x["smax"] - y["smax"]) > 0.5:
        return False
    return x["t"] == "rapid" or bool(x.get("per_rev")) == bool(y.get("per_rev")) and _same_feed(x, y)


def _same_feed(x, y):
    """进给差不超过 1%（或 0.0051：每转进给的末位）"""
    fx, fy = float(x.get("f_eq") or x.get("f") or 0), float(y.get("f_eq") or y.get("f") or 0)
    return abs(fx - fy) <= max(0.01 * abs(fx), 0.0051)


def _same_path(a_text, b_text, mach, iso=False, wear=False):
    """两份程序回读后的刀路是否一致：逐段比类型、终点（容差 1e-3 mm）、刀号、主轴转向与转速、进给与进给方式（书 28 章②）。
    回读程序里写了长度补偿、工件坐标系、冷却、恒线速代码的，这几项也比（各家都比；海德汉回读把 TOOL CALL 还原成 G43 H、
    预设点还原成 G54，书 28 章④）；冷却只比切削段。
    iso：ISO 家族（FANUC、广数、华中）——正式程序里多出不带小数点、不是 0 的坐标字（按最小设定单位读，Z5 是 0.005 mm）也算不一致"""
    pa = [m for m in sim.parse(a_text, mach, wear_comp=wear)["moves"] if not m.get("home")]
    pb = [m for m in sim.parse(b_text, mach, wear_comp=wear)["moves"] if not m.get("home")]
    if len(pa) != len(pb) or (iso and _no_point(b_text) > _no_point(a_text)):
        return False
    for ms in (pa, pb):                             # G93 段（ADR-0188）：换成等效刀尖进给 F·L（L 是这一行的刀尖路程），与每分进给比
        blk: dict = {}
        for m in ms:
            if m.get("inv") and m["t"] != "rapid":
                blk[m["line"]] = blk.get(m["line"], 0.0) + math.dist(m["a"], m["b"])
        for m in ms:
            if m.get("inv") and m["t"] != "rapid":
                m["f_eq"] = float(m["f"]) * blk[m["line"]]
    pats = {"rc": r"G4[12](?![.\d])", "tlo": r"G43(?![.\d])", "wcs": r"G5[4-9](?![.\d])|G50[5-9]|CYCL DEF 247", "cool": r"M0?[789](?!\d)", "css": r"G96(?!\d)"}
    has = {k for k, pat in pats.items() if re.search(r"(?<![A-Z\d.])(?:" + pat + ")", b_text)}
    return all(_same_move(x, y, has) for x, y in zip(pa, pb, strict=True))


def _mark_not_for_machine(prog):
    """有错误的程序，仿真用的 G 代码（给回放、画刀路用）末尾加一行 (NOT FOR MACHINE: N ERRORS)，并标 not_for_machine。
    加在最后一行，检查里的行号不动；正式程序（release）本来就不出，这份文本不能上机（P0-3）"""
    n = sum(1 for c in prog.get("checks") or [] if c.get("level") == "error")
    g = prog.get("gcode")
    prog["not_for_machine"] = bool(n)
    if n and isinstance(g, str):
        prog["gcode"] = g.rstrip("\n") + f"\n(NOT FOR MACHINE: {n} ERRORS)\n"


def unknown_id(text: str) -> str:
    """未知项编号（P0-3）：检查原文的 SHA-1 前 6 位，前面加 U。程序头只认 ASCII 的数控系统（FANUC 等）靠它对得上是哪一项；
    原文改了编号就变，要重新确认"""
    return "U" + hashlib.sha1(str(text).encode("utf-8")).hexdigest()[:6].upper()


def unknown_gate(unknown_texts, ack):
    """未知项逐条确认（P0-3）：→ (还没确认的, 已确认的)（都是检查原文）；ack 里写编号（unknown_id）或原文都认，逐字匹配"""
    ack = {a for a in (ack or []) if isinstance(a, str)}
    uniq = list(dict.fromkeys(unknown_texts))
    ok = [t for t in uniq if t in ack or unknown_id(t) in ack]
    return [t for t in uniq if t not in ok], ok


def program_filename(item, prog: dict) -> str:
    """保存的文件名 <零件号>_O<程序号>_<后处理 id>_<哈希前 8 位>.nc（ADR-0163 第 5 节）：同号、不同后处理、改过的程序都不会互相覆盖"""
    rel = prog["release"]
    part = re.sub(r"[\\/:*?\"<>|\s]+", "_", str(item or "").strip()).strip("_") or "part"
    return f"{part}_O{int(rel.get('number', prog.get('number', 1))):04d}_{rel['controller']}_{rel['sha256'][:8]}.nc"


def program_number(setup, k: int, default: int, given=None) -> tuple[int, str]:
    """第 k 个程序（按零件、装夹顺序，从 0 起）的程序号与来源（ADR-0163 第 5 节）：
    given 是程序本身带的号（外来刀路）；setup["program_numbers"] 是人逐个指定的列表，或企业设置 {"start", "step"}；
    都没给 → 占位号 default，来源 placeholder（放行清单报未知）。号不是正整数、列表里重号 → 来源 bad / dup（报错误）"""
    def ok(n):
        return isinstance(n, int) and not isinstance(n, bool) and n > 0

    if given is not None:
        return (given, "given") if ok(given) else (default, "bad")
    pn = setup.get("program_numbers")
    if isinstance(pn, list):
        if k >= len(pn):
            return default, "placeholder"
        n = pn[k]
        if not ok(n):
            return default, "bad"
        return n, ("dup" if pn.count(n) > 1 else "given")
    if isinstance(pn, dict):
        st, sp = pn.get("start"), pn.get("step")
        if not ok(st) or not ok(sp):
            return default, "bad"
        return st + k * sp, "company"
    if pn is not None:
        return default, "bad"
    return default, "placeholder"


def _number_checks(prog, ctl) -> list[dict]:
    """程序号的检查：占位 → 未知；坏号、同号、超过后处理的位数 → 错误（ADR-0163 第 5 节）"""
    n, src = prog["number"], prog.get("number_src", "given")
    out = []
    if src == "placeholder":
        out.append({"line": None, "level": "unknown", "text": f"程序号没分配，O{n} 是占位：在作业里指定程序号，或在企业设置里写 program_numbers 的起始号与步长"})
    elif src == "bad":
        out.append({"line": None, "level": "error", "text": "程序号设置不对：program_numbers 要是正整数列表或 {start, step}（正整数），程序里的号要是正整数"})
    elif src == "dup":
        out.append({"line": None, "level": "error", "text": f"同一作业里两个程序都是 O{n}：存进同一目录会分不清，改成不同的号"})
    from analysis.cam import postcfg

    try:
        post = postproc.posts().get(ctl)
        digits = postcfg.resolved(post["cfg"])["program"]["number_digits"] if post else None
    except Exception:  # noqa: BLE001 — 后处理配置有问题时 render 会报
        digits = None
    if digits and n >= 10 ** int(digits):
        out.append({"line": None, "level": "error", "text": f"程序号 O{n} 超过后处理配置的 {digits} 位"})
    return out


def _release(setup, mach, prog, out):
    """正式程序（ADR-0104 第 4 节）：设置里 post 给了数控系统才出。没跑整机仿真或不通过不出；
    出了以后回读一遍，与整机仿真用的刀路逐段比对，不一致也不出"""
    ctl = setup.get("post")
    if not ctl:
        return
    _tool_life_one(setup, out)                    # 寿命的未知项也要逐条确认（ADR-0251）
    out["checks"] += _number_checks(prog, ctl)
    errs = [c for c in out["checks"] if c["level"] == "error"]
    if errs:                                      # 安全底线第 1 条：“有一项不通过”不出程序（ADR-0104），工艺检查的错误也算
        out["release"] = None
        out["checks"].append({"line": None, "level": "error",
                              "text": f"正式程序没有输出：检查有 {len(errs)} 项错误（ADR-0104 安全底线第 1 条），改好再算"})
        return
    # 未知项逐条确认（P0-3）：确认了的（编号 + 原文）写进程序头；没确认完的列出来，保存正式程序时拒绝（cam_study.save）
    pending, acked = unknown_gate([c["text"] for c in out["checks"] if c["level"] == "unknown"], setup.get("ack_unknowns"))
    prog["ack_unknowns"] = [f"{unknown_id(t)} {t}" for t in acked]
    prog["measured_tools"] = out.get("measured_tools") or []        # 按实测刀径出的程序：程序头写明（ADR-0162 T9）
    try:
        rel = postproc.render(prog, mach, ctl, out.get("machine_sim"))
        back = postproc.to_fanuc(postproc.strip_swiss(rel["text"]), ctl, _lathe(mach), noses=postproc.noses_of(prog), probes=postproc.probes_of(prog))
        fam_ = (postproc.posts().get(ctl) or {}).get("family", ctl)
        if out.get("gcode") and not _same_path(out["gcode"], back, mach, iso=fam_ in postcfg.ISO, wear=post.wear_comp(prog)):
            raise postproc.ReleaseError("后处理出的程序回读后与整机仿真用的刀路不一致，不输出")
    except postproc.ReleaseError as exc:
        out["release"] = None
        out["checks"].append({"line": None, "level": "error", "text": f"正式程序没有输出：{exc}"})
        return
    rel["confirmed"] = [{"id": unknown_id(t), "text": t} for t in acked]
    rel["unconfirmed"] = [{"id": unknown_id(t), "text": t} for t in pending]
    out["release"] = rel
    if prog.get("cycles") and ctl in ("fanuc", "gsk") and any(op.get("cycles") for op in prog["ops"]):
        out["checks"].append({"line": None, "level": "warn",
                              "text": "程序里用了固定循环（G71 / G70 / G76）：仿真按问渠的展开规则走，数控系统实际的分层、退刀可能略有不同，首件单段确认"})
    if re.search(r"^CYCLE95\(", rel["text"], re.MULTILINE):
        out["checks"].append({"line": None, "level": "warn",
                              "text": "程序里用了西门子毛坯切削循环 CYCLE95：仿真按 Cycles 手册 §4.5 的动作顺序展开（每刀切深平均分、车到轮廓后沿轮廓回到上一层），"
                                      "循环内部的起点、安全距离手册没给数，按作业的安全距离、退刀量算；余量只用沿轮廓的 FAL（轴向余量取径向的值）；"
                                      "刀尖半径按刀具库，机床 D 号里要填同一个值；首件单段确认"})
    if re.search(r"^CYCLE83\(", rel["text"], re.MULTILINE):
        out["checks"].append({"line": None, "level": "warn",
                              "text": "程序里用了西门子深孔钻循环 CYCLE83：按手册最后两刀平均分（仿真按每刀 Q、最后剩多少钻多少算），"
                                      "孔位、孔深、退刀平面相同，只是中间的啄钻点不同；首件单段确认"})
    if re.search(r"^CYCLE86\(|CYCL DEF 202", rel["text"], re.MULTILINE):
        out["checks"].append({"line": None, "level": "warn",
                              "text": "程序里用了精镗循环（西门子 CYCLE86 / 海德汉 CYCL DEF 202）：主轴定向角、让刀方向按机床文件写，"
                                      "装镗刀时刀尖要朝让刀方向的反面；首件单段、主轴定向后先看刀尖朝向再退刀（ADR-0289）"})
    if re.search(r"\bG87\b|CYCL DEF 204", rel["text"]):
        out["checks"].append({"line": None, "level": "warn",
                              "text": "程序里用了背镗（G87 / 海德汉 CYCL DEF 204）：工件下面要空出刀刃高度 + 2 mm 以上（垫块、夹具别挡），"
                                      "镗杆偏心距、刀刃高度按工序里填的；首件单段、主轴定向后先看偏移方向朝刀尖反面再下刀（ADR-0293）"})
    if re.search(r"\bG99 G[78]4\b", rel["text"]):
        out["checks"].append({"line": None, "level": "warn",
                              "text": "哈斯啄式攻丝（同一孔位连写几段 G84 / G74）：机床要打开设定 133（REPT RIGID TAP），否则第二刀起螺纹对不上会乱牙；"
                                      "设定 130 退刀倍率按 1 时退刀与仿真同速；首件单段确认（ADR-0296）"})
    if re.search(r"\bG[78]4\b[^\n]*\bQ|\bG99 G[78]4\b|CYCL DEF 209|^G331[^\n]*\n(?:[^\n]*\n)G331", rel["text"], re.MULTILINE):
        out["checks"].append({"line": None, "level": "warn",
                              "text": "程序里用了啄式攻丝：仿真按每刀攻进 Q、反转退回 R 平面算；FANUC 实际退多少看机床参数 5200#5 PCP"
                                      "（1 = 退到 R 点，同仿真；0 = 高速啄式，只退参数 5213 的距离），海德汉 209 的每刀深度从工件表面量起"
                                      "（中间几刀比仿真深 2 mm 以内，孔底相同）；首件单段确认（ADR-0295）"})
    brk = sorted({float(m["retract"]) for op in prog["ops"] for m in op.get("moves") or [] if m.get("t") == "tap" and m.get("retract")})
    if brk:                                       # 断屑式啄攻（ADR-0306）
        ds = " / ".join(f"{d:g}" for d in brk)
        out["checks"].append({"line": None, "level": "warn",
                              "text": f"程序里用了断屑式啄攻（每刀只反转退 {ds} mm）：FANUC 程序与排屑式相同，机床参数 5200#5 PCP 要设 0、"
                                      f"参数 5213 设成 {ds}，否则每刀退回 R 点；西门子逐段写、海德汉 209 的 Q256 = 退刀 / 螺距；"
                                      "仿真按每刀退回 R 算（查碰偏安全、时间偏长）；首件单段确认（ADR-0306）"})
    if re.search(r"\bG8[13]\b|CYCL DEF 200", rel["text"]):
        out["checks"].append({"line": None, "level": "warn",
                              "text": "程序里用了钻孔循环：仿真按啄钻每次退到 R 平面、再快移到上次深度上方 0.5 mm 算，"
                                      "数控系统实际的提前停止距离由系统参数定，首件单段确认"})
    if not rel["verified"]:
        out["checks"].append({"line": None, "level": "warn",
                              "text": f"{rel['post']} 后处理还没在实机上验证过：首件空运行、单段试切确认"})


# ---------------------------------------------------------------- 车削
def _turn_features(setup, total, reach_right):
    """槽、螺纹按所在位置分到两次装夹，换成该次装夹的坐标（Z0 在本次右端面，向左为负）。
    零件坐标：Z0 在零件右端，向左为负（与第一次装夹相同）。调头后 z' = -(z + 全长)，左右翻过来"""
    def side(z_hi, z_lo):
        if z_lo >= -reach_right - 1e-9:
            return "right"
        if z_hi <= -reach_right + 1e-9:
            return "left"
        raise SetupError(f"Z{z_hi:g} ~ Z{z_lo:g} 跨在两次装夹之间（第一次装夹车到 Z{-reach_right:g}），放不进一次装夹")

    out = {"right": {"grooves": [], "threads": []}, "left": {"grooves": [], "threads": []}}
    ins3 = (_lib_tools(setup).get(3) or {}).get("insert") or {}          # 切槽刀片（书 9 章①②）：刀宽、刀尖圆角按刀具库
    for gi, g in enumerate(setup.get("grooves") or []):
        z, w, d = float(g["z"]), float(g["width"]), float(g["d"])
        if w <= 0 or d <= 0:
            raise SetupError("槽宽、槽底直径要大于 0")
        sd = side(z, z - w)
        zz = z if sd == "right" else -(z - w + total)
        lw = ins3.get("width_mm")
        tw = float(g.get("tool_w") or lw or w)
        out[sd]["grooves"].append({"z": zz, "width": w, "d": d, "tool_w": tw, "cut": g.get("cut"), "gi": gi,
                                   "tool_w_given": g.get("tool_w") is not None, "lib_w": lw,
                                   **({"corner_r": float(ins3["nose_radius_mm"])} if ins3.get("nose_radius_mm") else {})})
    for ti, t in enumerate(setup.get("threads") or []):
        za, zb, d, pch = float(t["z_start"]), float(t["z_end"]), float(t["d"]), float(t["pitch"])
        if zb >= za:
            raise SetupError("螺纹 z_end 要在 z_start 左边（更负）")
        sd = side(za, zb)
        taper = float(t.get("taper") or 0.0)
        if t.get("internal") and taper > 0:
            taper = -taper                          # 内锥螺纹（Rc、NPT 内）孔口大、往里变小（书 8 章②）：锥度不分内外写，方向按内外定
        if sd == "left":
            # 调头：原来的左端变成起刀端；锥螺纹的大径换到新的起刀处（原来 z_end 处）
            d = d + taper * (za - zb)
            taper = -taper
            za, zb = -(zb + total), -(za + total)
        out[sd]["threads"].append({"z_start": za, "z_end": zb, "d": d, "pitch": pch, "internal": bool(t.get("internal")),
                                   "taper": taper, "starts": int(t.get("starts") or 1), "form": t.get("form") or "iso",
                                   "cut": t.get("cut"), "gi": ti, **_thread_cut(setup, t, d, pch),
                                   **({"min_step": float(t["min_infeed_mm"])} if t.get("min_infeed_mm") else {})})
    return out


def _thread_cut(setup, t, d, pitch) -> dict:
    """车螺纹最后一刀的切深（书 8 章①）：刀具库里有刀片刀尖圆弧时按它和公差带（缺省 6g / 6H）定；没有 → 标准牙深、depth_basis standard（报未知）"""
    from analysis.cam import threads as TH

    internal, form = bool(t.get("internal")), t.get("form") or "iso"
    tool = _lib_tools(setup).get(7 if internal else 4) or {}
    r = (tool.get("insert") or {}).get("nose_radius_mm")
    c = TH.cut_depth(d, pitch, internal=internal, form=form, nose_r=r, cls=t.get("cls"))
    out = {"depth": c["depth"], "depth_basis": c["basis"]}
    if c["basis"] == "nose_r":
        out["nose_r"] = c["nose_r"]
        if c.get("cls"):
            out["cls"] = c["cls"]
    return out


def turn_context(setup, mach):
    """车削的公共数据：设计轮廓、毛坯、两次装夹各自的目标轮廓与槽 / 螺纹 / 内孔（ADR-0106 Q1：工序可以单独算）"""
    if not _lathe(mach):
        raise SetupError(f"{mach['name']} 不是车床")
    segs = [[float(d), float(seg_len)] for d, seg_len in setup.get("segments") or []]
    if setup.get("profile"):                          # 外圆轮廓（带锥面、圆弧；从模型截面读出，ADR-0106 Q3a）
        prof = P.simplify([(float(t), float(d)) for t, d in setup["profile"]])
        if prof[0][0] > 1e-9 or any(b[0] < a[0] - 1e-9 for a, b in itertools.pairwise(prof)):
            raise SetupError("外圆轮廓要从左端 t = 0 开始、t 不减")
    else:
        prof = P.design_profile(segs, float(setup.get("chamfer_mm", 0)))
    total = prof[-1][0]
    dmax = max(d for _, d in prof)
    stock_d = float(setup.get("stock_d_mm") or math.ceil(dmax + 4))
    if stock_d < dmax:
        raise SetupError(f"毛坯直径 {stock_d:g} 小于零件最大直径 {dmax:g}")
    e = float(setup.get("face_allow_mm", 1.0))
    sp = None                                         # 铸锻件毛坯的外形（ADR-0239）：给轮廓，或给均匀余量由零件轮廓偏置
    if setup.get("stock_profile"):
        sp = P.simplify([(float(t), float(d)) for t, d in setup["stock_profile"]])
        if any(b[0] < a[0] - 1e-9 for a, b in itertools.pairwise(sp)):
            raise SetupError("毛坯轮廓 stock_profile 要按 t 从左到右（t 不减），与零件轮廓同一坐标")
    elif setup.get("stock_allow_mm"):
        sp = P.offset_profile(prof, float(setup["stock_allow_mm"]))
    if sp:
        bad = [t for t, d_ in prof if P.d_at(sp, t) < d_ - 1e-6]
        if bad:
            raise SetupError(f"毛坯轮廓在 t = {bad[0]:g} 处比零件还细：毛坯要把零件包住")
        stock_d = max(d_ for _, d_ in sp)
        if sp[-1][0] < total - 1e-9:
            raise SetupError(f"毛坯轮廓右端 t = {sp[-1][0]:g} 没到零件右端 {total:g}")
        e = max(e, sp[-1][0] - total)
    max_rpm = min(float(setup.get("max_rpm", 3000)), mach["max_rpm"])
    # 第一次装夹最多车到哪里：毛坯左端要留够卡爪夹的长度（min_grip_mm，缺省 8）再加 2 mm 间隙；最大直径段太靠左时在中间分开
    ta, tb, _ = P.plateau(prof)
    part_w = float((setup.get("parting") or {}).get("tool_w") or 0.0)     # 棒料切断：毛坯在零件左边多出刀宽 + 10 mm（与仿真毛坯一致）
    limit = total + e + (part_w + 10.0 if part_w else 0.0) - float(setup.get("min_grip_mm", 8.0)) - 2.0
    split = None
    if total - ta > limit:
        split = total - limit
        if split > tb + 1e-9:
            raise SetupError(f"零件太短或最大直径段太靠左：第一次装夹车到 Z{-limit:g} 就会碰卡爪，调头后也接不上（最大直径段在离左端 {ta:g} ~ {tb:g}）")
    _, reach_right = P.setup_profile(prof, "right", split)
    feats = _turn_features(setup, total, reach_right)
    bore = setup.get("bore")
    sides = []
    for k, side in enumerate(("right", "left")):
        tgt, reach = P.setup_profile(prof, side, split)
        if not tgt:
            continue
        sides.append({"side": side, "k": k, "tgt": tgt, "reach": reach, "grooves": feats[side]["grooves"],
                      "threads": feats[side]["threads"], "bore": bore if bore and bore.get("from", "right") == side else None,
                      "face_grooves": [{**fg, "fi": i} for i, fg in enumerate(setup.get("face_grooves") or [])
                                       if fg.get("side", "right") == side],
                      "parting": setup.get("parting") if side == "right" else None,
                      "stock": (None if not sp else [(t - total, d_) for t, d_ in reversed(sp)] if side == "right"
                                else [(-t, d_) for t, d_ in sp]),
                      "title": "右端（第一次装夹）" if side == "right" else "左端（调头装夹）"})
    # 棒料切断、调头那边只剩左端一个 45° 倒角（没有别的特征）：倒角在切断前用切断刀倒，不再调头装夹
    if setup.get("parting") and len(sides) == 2:
        lf = sides[1]
        tg = lf["tgt"]
        only_chamfer = (len(tg) == 2 and abs(tg[0][0]) < 1e-9 and abs((tg[1][1] - tg[0][1]) / 2 - lf["reach"]) < 1e-6
                        and not (lf["grooves"] or lf["threads"] or lf["bore"] or lf["face_grooves"]))
        if only_chamfer and lf["reach"] <= float(setup["parting"].get("tool_w") or 3.0) + 1e-9:
            sides[0]["parting"] = {**setup["parting"], "chamfer": lf["reach"], "d_part": tg[1][1]}
            sides.pop()
    return {"segs": segs, "prof": prof, "total": total, "stock_d": stock_d, "e": e,
            "allow": float(setup.get("finish_allow_mm", 0.5)), "max_rpm": max_rpm, "sides": sides}


def _c95_contour(tgt):
    """CYCLE95 程序里写的轮廓（ADR-0190）：零件轮廓 [(z, d), …]，按程序的 3 位小数舍入（展开、回读都用舍入后的数）"""
    return [(float(post.num(z)), float(post.num(d))) for z, d in P.simplify(tgt)]


def _g7x_blocks(tgt, nose_r, z0):
    """G71 / G70 的轮廓程序段 [(x, z), …]：第一段只动 X（到轮廓起点直径，Z 在起点），后面是按刀尖圆弧补偿后的精车轮廓"""
    prof = P.nose_comp(tgt, nose_r)
    return [(prof[0][1], z0)] + [(d, z) for z, d in prof]


def _g76_segments(mv, tv, internal, taper, starts):
    """车螺纹工序展开后的刀路 → 每个头一段 G76（段的起止下标、参数），后处理照此写 G76，回读时按同样的规则展开"""
    thr = [i for i, m in enumerate(mv) if m["t"] == "thread"]
    per = len(thr) // starts
    out = []
    gp = P.g76_params(tv.get("depth") or P.thread_depth(tv["pitch"], internal, tv.get("form") or "iso"), min_step=tv.get("min_step"))
    k_um, dd_um = gp["k_um"], gp["dd_um"]
    for s in range(starts):
        i_first = thr[s * per] - 2                  # 这个头第一刀前的两次快移：到 (xo, zs)、到切深
        i_last = thr[s * per + per - 1] + 3          # 最后一刀后的两次快移
        xo, zs = mv[i_first]["x"], mv[i_first]["z"]
        x_end_root = mv[thr[s * per + per - 1]]["x"]
        x_start_root = mv[thr[s * per + per - 1] - 1]["x"]
        # 刀路按程序里写出的数展开（书 8-③）：机床走的是 G76 按 X、R（各 3 位小数）与 P、Q（微米）算出的各刀，
        # 不是未舍入的几何；各刀终点、起刀直径照 sim 的展开规则重算，整机仿真与回读才是同一条刀路
        i_r = float(post.num((x_start_root - x_end_root) / 2)) if taper else 0.0
        x_r = float(post.num(x_end_root))
        k = k_um / 1000.0
        dep = P.g76_depths(k, dd_um / 1000.0, 1, gp["dmin_um"] / 1000.0)
        if len(dep) == per:
            for j, a in enumerate(dep):
                t = thr[s * per + j]
                xe = x_r + 2 * (k - a) if x_r < xo else x_r - 2 * (k - a)
                mv[t]["x"], mv[t - 1]["x"] = xe, xe + 2 * i_r
        out.append({"type": "G76", "i0": i_first + 1, "i1": i_last, "x0": xo, "z0": zs, "x": x_end_root, "z": tv["z_end"],
                    "i": i_r, "k_um": k_um, "dd_um": dd_um, "dmin_um": gp["dmin_um"], "m": 1, "lead": mv[thr[0]]["pitch"]})
    return out


def _lathe(mach) -> bool:
    """车床或车铣中心（车削、车铣按车床读程序）"""
    return mach["kind"] in ("lathe", "mill_turn")


def _bar_len(setup, total, e) -> float:
    """棒料切断时伸出卡盘端面的长度：零件 + 端面余量 + 切断刀宽 + 10 mm 空当，再加卡爪夹的长度（整机仿真设置写了 chuck 时）。
    卡爪从棒料这一段的左端起夹，夹的那段不能挡着切断刀（ADR-0106 C4d 改）"""
    w = float((setup.get("parting") or {}).get("tool_w") or 0.0)
    ch = (setup.get("machine_sim") or {}).get("chuck") or {}
    return total + e + (w + 10.0 + float(ch.get("jaw_len") or 0.0) if w else 0.0)



def _with_home_z(mach: dict, cfg: dict) -> dict:
    """回参考点（程序起点、G28）的刀尖工件 Z 按刀号算好交给仿真（ADR-0154；书 2 章②）：基准点 Z + Z 行程上限 − 刀长 − 工件零点 Z。
    用在程序写工件坐标的真实铣床上：三轴（G54 + G43）和开了刀尖跟随的五轴。没开刀尖跟随的五轴程序写机床各轴位置，回参考点就是机床 Z 上限，照旧。
    真实机床缺刀长、工件零点或基准点时标 home_z_unknown：仿真仍按 Z 行程上限估，报未知（不按它下结论）。示例机床照旧"""
    model = mach.get("model") or {}
    rot = any(a["type"] == "rotary" for a in model.get("axes") or [])
    if model.get("example") or mach.get("kind") != "mill" or (rot and not (model.get("features") or {}).get("rtcp")):
        return mach
    off = cfg.get("work_offset_mm")
    gp = (model.get("tool") or {}).get("gauge_point_mm")
    zax = next((a for a in model.get("axes") or [] if a["id"] == "Z"), None)
    if zax is None or zax.get("carrier", "tool") != "tool" or list(zax["direction"]) != [0, 0, 1] or "max" not in zax:
        return mach
    hz = {} if off is None or gp is None else {
        int(t): float(gp[2]) + float(zax["max"]) - float(v["length_mm"]) - float(off[2])
        for t, v in (cfg.get("tools") or {}).items() if (v or {}).get("length_mm") is not None}
    return {**mach, "home_z": hz} if hz else {**mach, "home_z_unknown": True}


def _chuck_clamp(setup, mach, ctx, sc, prog, items, back):
    """ADR-0161 B 组：这次车削装夹的卡盘检查（夹持力、卡盘转速，书 31.5.1–31.5.3 式）。只在作业写了 machine_sim.chuck（有装夹要查）时查；
    back：副主轴一侧的背面加工，用 sub_spindle.chuck。返回 (检查条目, 明细 | None)"""
    ms = setup.get("machine_sim") or {}
    cfg = ms.get("chuck")
    if not cfg:
        return [], None
    spindle = "sub_spindle" if back else "spindle"
    row = power.row(setup["kienzle"]) if setup.get("kienzle") else None
    kz = {"kc11_mpa": float(row["kc11_mpa"]), "mc": float(row["mc"])} if row else None
    jl = float(cfg.get("jaw_len") or 0.0)
    d_grip = ctx["stock_d"] if sc["side"] == "right" else FX.grip_diameter(ctx["prof"], jl, "right")
    cases = []
    for name, _kind, x in items:
        d_cut = ctx["stock_d"] if name == "粗车" else max(float(d) for _z, d in sc["tgt"])
        cases.append({"name": name, "ap": x["ap"], "f": x["f"], "vc": x["vc"], "d_cut": d_cut, "d_grip": d_grip})
    rpms = [float(sp.get("rpm") or sp.get("max_rpm") or 0.0) for sp in (op.get("spindle") or {} for op in prog["ops"])]
    return FX.clamp_checks(mach["model"], spindle, cfg, ms.get("safety"), cases, max(rpms) if any(rpms) else None, kz, sc["title"])


GRIP_D_RATIO = 0.5          # 车削最短夹持 = max(min_grip_mm, 0.5·D)：缺省教学示意值（ADR-0178 第 3 条）
OVERHANG_RATIO = 6.0        # 悬伸 / 夹持长超过它、又没有尾座时提示：缺省教学示意值
FP_FC_DEFAULT = 0.4         # 径向力 / 主切削力：材料表没写时的缺省教学示意值（ADR-0178 第 4 条）


def fixture_draft(setup) -> dict:
    """装夹草稿（ADR-0188，书 31 章⑤）：和刀具一样只是草稿，人确认才写进作业（apply_fixture）。
    车削：卡爪夹持长度 = 各次装夹 max(min_grip_mm（缺省 8）, ⌈0.5·夹持直径⌉) 里的最大（ADR-0178 第 3 条的下限，教学示意值），
    第一次装夹夹毛坯、调头夹车好的右端（夹持直径按这个长度在零件右端取最小，同 _grip_d）；调头次序按 turn_context 的分法。
    铣削：平口钳夹持深度 = 毛坯高 − 最深特征 − 1 mm（钳口顶面低于最深的刀 1 mm），不到 3 mm（ADR-0178 缺省）报“夹不住”；
    垫铁高、钳体高取决于自己的平口钳，不起草。返回 {"kind", "status": "draft" | "unknown", "text": [...], ...}"""
    mach = M.get(setup.get("machine", ""))
    mode = setup.get("mode")
    if mode == "turn":
        ctx = turn_context(setup, mach)
        mg = float(setup.get("min_grip_mm", 8.0))
        need = lambda d: max(mg, float(math.ceil(GRIP_D_RATIO * d - 1e-9)))
        jl = need(ctx["stock_d"])
        two = len(ctx["sides"]) == 2 and not setup.get("parting")
        d_l = None
        for _ in range(3):                             # 调头夹的直径取决于夹多长：迭代到不变
            if not two:
                break
            d_l = float(FX.grip_diameter(ctx["prof"], jl, "right"))
            jl2 = max(jl, need(d_l))
            if jl2 == jl:
                break
            jl = jl2
        grips = [{"setup": ctx["sides"][0]["title"], "d_mm": ctx["stock_d"], "len_mm": jl, "what": f"毛坯 Ø{ctx['stock_d']:g}"}]
        if two:
            grips.append({"setup": ctx["sides"][1]["title"], "d_mm": d_l, "len_mm": jl, "what": f"车好的右端（最小 Ø{d_l:g}）"})
        text = [f"卡爪夹持长度 {jl:g} mm（最少 {mg:g} mm、不少于夹持直径的一半，教学示意值）"] + \
               [f"{g['setup']}：夹{g['what']}，夹 {g['len_mm']:g} mm" for g in grips]
        if two:
            text.append("调头次序：先车右端，调头夹右端车左端")
        return {"kind": "chuck", "status": "draft", "jaw_len_mm": jl, "grips": grips,
                "order": [sc["title"] for sc in ctx["sides"]], "text": text}
    if mode == "mill":
        st = setup.get("stock") or {}
        H = st.get("height")
        depths = [float(f["depth"]) for f in setup.get("features") or [] if f.get("depth") is not None]
        if H is None or not depths:
            return {"kind": "vise", "status": "unknown", "text": ["没有毛坯高度或特征深度：平口钳夹持深度起草不了"]}
        g = math.floor((float(H) - max(depths) - 1.0) * 10) / 10
        if g < VISE_MIN_GRIP_MM:
            return {"kind": "vise", "status": "unknown", "grip_mm": g,
                    "text": [(f"毛坯高 {float(H):g}、最深特征 {max(depths):g}：钳口顶面要低于最深的刀 1 mm，只能夹 {g:g} mm，"
                              f"不到 {VISE_MIN_GRIP_MM:g} mm——换高一点的毛坯或另想装夹")]}
        return {"kind": "vise", "status": "draft", "grip_mm": g,
                "text": [f"平口钳夹持深度 {g:g} mm（毛坯高 {float(H):g} − 最深特征 {max(depths):g} − 1）；垫铁高、钳体高按自己的平口钳填"]}
    return {"kind": None, "status": "unknown", "text": [f"{mode} 作业的装夹草稿还没做"]}


def apply_fixture(setup: dict, fx: dict) -> dict:
    """人确认装夹草稿后写进作业（不改原设置，返回新的）：车削写 machine_sim.chuck.jaw_len；铣削的夹持深度在 FreeCAD 作业的“装夹”栏填"""
    import copy

    s = copy.deepcopy(setup)
    if fx.get("kind") == "chuck" and fx.get("status") == "draft":
        s.setdefault("machine_sim", {}).setdefault("chuck", {})["jaw_len"] = float(fx["jaw_len_mm"])
    return s


def _grip_d(setup, ctx, sc) -> float:
    """这次装夹卡爪夹的直径：第一次装夹夹毛坯；调头夹车好的右端那段（与卡盘夹持力检查同一口径，ADR-0161 B 组）"""
    jl = float(((setup.get("machine_sim") or {}).get("chuck") or {}).get("jaw_len") or 0.0)
    return float(ctx["stock_d"]) if sc["side"] == "right" else float(FX.grip_diameter(ctx["prof"], jl, "right"))


def _grip_checks(setup, stock_len, jl, stock_d) -> list:
    """ADR-0178 第 3、4 条（书 31 章③④）：卡爪夹持长度下限、悬伸比、悬伸让刀估算"""
    out = []
    d = float(stock_d)
    mg = float(setup.get("min_grip_mm", 8.0))
    if jl < mg - 1e-9:
        out.append({"line": None, "level": "error",
                    "text": f"夹持太短：卡爪只夹 {jl:g} mm，最少 {mg:g} mm（作业 min_grip_mm，缺省 8；ADR-0178）"})
    elif jl < GRIP_D_RATIO * d - 1e-9:      # 0.5·D 是经验值：提示，不扣程序（ADR-0178 实现补记）
        out.append({"line": None, "level": "warn",
                    "text": f"夹持偏短：卡爪夹 {jl:g} mm，不到夹持直径 Ø{d:g} 的一半（{GRIP_D_RATIO * d:g} mm，缺省教学示意值）："
                            "夹持力和刚性可能不够，能多夹就多夹（ADR-0178）"})
    L = float(stock_len) - jl
    if setup.get("_guided"):                    # 走心机导套支撑（ADR-0257）：悬伸不按卡盘估
        return out
    if setup.get("tailstock"):                  # 尾座顶尖（ADR-0322）：不按悬臂提示让刀；顶尖与刀没画、没查，逐条确认
        out.append({"line": None, "level": "unknown",
                    "text": "用了尾座顶尖：右端端面、中心孔要在顶上之前车好；整机仿真的夹具里没有尾座套筒、顶尖外形时，右端面附近的刀路不查与顶尖的碰撞——"
                            "核对离顶尖够远，或在夹具里写上尾座套筒（ADR-0322）"})
        return out
    slender = jl > 0 and L / jl > OVERHANG_RATIO
    if slender:
        out.append({"line": None, "level": "warn",
                    "text": f"悬伸 {L:g} mm 是夹持长 {jl:g} mm 的 {L / jl:.1f} 倍（超过缺省教学示意值 {OVERHANG_RATIO:g} 倍），没有尾座："
                            "工件容易让刀、振动，考虑加尾座（作业写 tailstock: true）或调头装夹（ADR-0178）"})
    if slender or setup.get("tolerance_mm") is not None:
        out += _deflection_items(setup, L, d)
    return out


def _deflection_items(setup, L, d) -> list:
    """悬臂梁估精车让刀 δ = F_p·L³ / (3·E·I)，I = π·d⁴/64，直径误差 ≈ 2δ（ADR-0178 第 4 条）。
    E 只用材料表里有出处的 E_MPa，没有报未知；F_p = fp_fc·F_c，fp_fc 没写用缺省教学示意值 0.4 并写明"""
    row = power.row(setup["kienzle"]) if setup.get("kienzle") else None
    if not row or row.get("e_mpa") is None:
        return [{"line": None, "level": "unknown",
                 "text": f"悬伸 {L:g} mm 的精车让刀没估：材料表没有这种材料的弹性模量 E_MPa（ADR-0178）"}]
    fin = {**DEFAULT_CUT["turn_finish"], **((setup.get("cut") or {}).get("finish") or {})}
    ap = float(setup.get("finish_allow_mm", 0.5))
    fc = power.turning_force_n(float(row["kc11_mpa"]), float(row["mc"]), ap, float(fin["f"]))
    ratio = row.get("fp_fc")
    fp = (float(ratio) if ratio is not None else FP_FC_DEFAULT) * fc
    inertia = math.pi * d ** 4 / 64.0
    delta = fp * L ** 3 / (3.0 * float(row["e_mpa"]) * inertia)
    note = "" if ratio is not None else f"（径向力按主切削力的 {FP_FC_DEFAULT:g} 倍，缺省教学示意值）"
    tol = setup.get("tolerance_mm")
    if tol is not None and 2 * delta > float(tol) / 3.0:
        return [{"line": None, "level": "warn",
                 "text": f"悬伸 {L:g} mm 精车让刀约 {delta:.3f} mm，直径差约 {2 * delta:.3f} mm，超过公差 {float(tol):g} 的 1/3{note}："
                         "加尾座、减小切深或分段车（ADR-0178）"}]
    return [{"line": None, "level": "warn",
             "text": f"悬伸 {L:g} mm 精车让刀估约 {delta:.3f} mm，直径差约 {2 * delta:.3f} mm{note}（悬臂梁估算，ADR-0178）"}]


def _compare_tol(setup) -> float | None:
    """作业的比对公差 compare_tol_mm（ADR-0188 第一节）：给了就按它比过切、残留，并让网格跟它挂钩；没给照旧"""
    v = setup.get("compare_tol_mm")
    try:
        v = float(v) if v is not None else None
    except (TypeError, ValueError):
        raise SetupError(f"compare_tol_mm = {v!r} 不是数") from None
    if v is not None and not (math.isfinite(v) and v > 0):
        raise SetupError(f"compare_tol_mm = {v!r} 要大于 0")
    return v


def accuracy_note(mach, tol) -> list[dict]:
    """比对公差小于机床定位精度（ADR-0188，书 29 章⑥）：仿真比得再细，机床做不到这个公差，提示"""
    acc = ((mach or {}).get("model") or {}).get("accuracy") or {}
    pos = acc.get("positioning_mm")
    if not tol or not pos or tol >= float(pos):
        return []
    std = f"（{acc['standard']}）" if acc.get("standard") else ""
    return [{"line": None, "level": "warn",
             "text": f"比对公差 {tol:g} mm 小于 {mach.get('name', '机床')} 的定位精度 {float(pos):g} mm{std}：仿真通过不代表机床做得到"}]


def resolution_unknown(h, tol, what) -> list[dict]:
    """网格比公差的一半粗：采样点上按公差比了，采样点之间的过切、残留没下结论（ADR-0188 第一节第 4 条；书 25 章⑥）"""
    if not tol or not h or h <= tol / 2 + 1e-12:
        return []
    return [{"line": None, "level": "unknown",
             "text": f"{what}网格 {h:.3g} mm 比比对公差 {tol:g} mm 的一半粗：采样点上按公差比过了，采样点之间的过切、残留没下结论"
                     "（加密网格的代价太大，没加密）"}]


def _with_chuck(setup, stock_len, reach, checks, stock_d, info=None, mach=None, d_grip=None, side=None):
    """整机仿真设置里写了 chuck {jaw_len, jaw_d}：每次装夹的卡爪夹持长度取 min(jaw_len, 这次没车的毛坯长度 − 2)。
    卡爪转起来扫过的是毛坯外面的一圈（毛坯外径 ~ jaw_d），按 ±X 两侧各一个长方体包住（刀架在哪一侧都查得到）；
    卡盘体是毛坯左端以外的圆柱。钻头、镗刀在毛坯里面，不会碰到卡爪。夹不到 3 mm 报错。"""
    ms = setup.get("machine_sim") or {}
    ch = ms.get("chuck")
    if not ch:
        if setup.get("machine_sim") and "work_offset_mm" not in ms and ((mach or {}).get("model") or {}).get("components"):
            # 没写卡爪、机床文件画了卡盘：工件左端同样靠在卡盘端面上，否则毛坯落在卡盘里面，处处报“碰到卡盘”（ADR-0152 第二步）
            return {**setup, "machine_sim": {**ms, "work_offset_mm": [0.0, 0.0, float(stock_len)]}}
        return setup
    free = stock_len - reach - 2.0
    if free < 3.0:
        checks.append({"line": None, "level": "error", "text": f"这次装夹夹不住：没车的部分只剩 {max(free + 2.0, 0):.1f} mm"})
        return setup
    jl = min(float(ch["jaw_len"]), free)
    sw = MM.swiss((mach or {}).get("model") or {})
    if sw and sw.get("guide_bushing"):        # 走心机有导套：工件由导套支撑，悬伸是刀尖到导套的距离，不按卡盘悬伸估（ADR-0257）
        checks += _grip_checks({**setup, "_guided": True}, stock_len, jl, stock_d if d_grip is None else d_grip)
        checks.append({"line": None, "level": "warn",
                       "text": f"走心机有导套：工件在导套里支撑，切削处悬伸约 {float(sw['gb_gap_mm']):g} mm（刀尖到导套），卡盘悬伸比、悬伸让刀不估（ADR-0257）"})
    else:
        checks += _grip_checks(setup, stock_len, jl, stock_d if d_grip is None else d_grip)
    if side == "left":                        # 调头夹的是第一次装夹车好的右端：夹在外螺纹上会压伤牙形（书 1 章④、31 章⑥）
        for th in setup.get("threads") or []:
            if not th.get("internal") and float(th["z_start"]) > -jl + 1e-9:
                checks.append({"line": None, "level": "warn",
                               "text": f"调头装夹卡爪夹在外螺纹上（零件 Z0 ~ Z{-jl:g} 与螺纹 Z{float(th['z_start']):g} ~ Z{float(th['z_end']):g} 重叠）："
                                       "会压伤牙形，用软爪、包铜皮或调换两次装夹的顺序"})
    z_left = -stock_len
    rj, rs = float(ch["jaw_d"]) / 2, (stock_d if d_grip is None else d_grip) / 2   # 卡爪内面按实际夹的直径放（书 1 章④）
    if info is not None:                      # 装夹图用（ADR-0106 Q6a）：卡爪从 z_left 起夹 jaw_len
        info.update({"jaw_len": jl, "jaw_d": float(ch["jaw_d"]), "z_left": z_left})
    jaws = [{"id": "jaws", "name": "卡爪", "box_mm": [rs, -rj, z_left, rj, rj, z_left + jl]},
            {"id": "jaws2", "name": "卡爪", "box_mm": [-rj, -rj, z_left, -rs, rj, z_left + jl]},
            {"id": "chuck", "name": "卡盘", "cylinder_mm": {"p0": [0, 0, z_left - 40.0], "p1": [0, 0, z_left], "r": rj}}]
    ms2 = {**ms, "fixtures": [*(ms.get("fixtures") or []), *jaws]}
    if "work_offset_mm" not in ms and ((mach or {}).get("model") or {}).get("components"):
        ms2["work_offset_mm"] = [0.0, 0.0, float(stock_len)]   # 机床文件画了卡盘：工件左端靠在卡盘端面（机床 Z0）上（ADR-0106 C2b）
    return {**setup, "machine_sim": ms2}


def _heights(c) -> dict:
    """工序的“高度与进退刀”：安全距离 clear（离端面 / 外圆，mm）、退刀量 retract（每层车完斜退，半径方向 mm）"""
    return {"clear": float(c.get("clear") or P.CLEAR), "retract": float(c.get("retract") or 0.5)}


def _bore_profile(b):
    """内孔轮廓：profile（带锥面、倒角的内轮廓，Q3a 内孔仿形）或 segments"""
    return (P.simplify([(float(z), float(d)) for z, d in b["profile"]]) if b.get("profile")
            else P.inner_profile([[float(d), float(L)] for d, L in b["segments"]]))


def turn_profile_checks(sc, specs, cut_of, cyc) -> list:
    """车削轮廓的事先检查（M49 P1 包 B）：二型轮廓不出固定循环（书 6 章①）；G71 粗车刀与精车刀刀尖圆弧不同（6 章④）；
    凹处容不下刀尖圆弧（7 章②）"""
    out = []
    tgt = sc["tgt"]
    kinds = {sp["kind"]: sp for sp in specs}
    if cyc and P.profile_type(tgt) == 2 and ("rough" in kinds or "finish" in kinds):
        out.append({"line": None, "level": "warn",
                    "text": f"这次装夹的外圆轮廓有凹槽（二型，Z{P.pocket_z(tgt):.2f} 处往左变小）：不出 G71 / G70 固定循环（一型 G71 在要求轮廓单调的数控系统上会报警或走法不同），粗、精车按展开的直线段出"})
    elif cyc and "rough" in kinds and "finish" in kinds:
        r1, r2 = cut_of(kinds["rough"]).get("nose_r", 0.0), cut_of(kinds["finish"]).get("nose_r", 0.0)
        if abs(r1 - r2) > 1e-9:
            gap = abs(r1 - r2) * (math.sqrt(2) - 1)
            text = (f"G71 粗车按精车刀的刀尖圆弧 R{r2:g} 补偿的轮廓走，粗车刀是 R{r1:g}：斜面上余量多留，45° 处多 {gap:.3f} mm（半径）" if r1 > r2 else
                    f"G71 粗车按精车刀的刀尖圆弧 R{r2:g} 补偿的轮廓走，粗车刀是 R{r1:g}：斜面上余量少留，45° 处少 {gap:.3f} mm（半径），余量小时会车进零件")
            out.append({"line": None, "level": "warn", "text": text})
    for kind, inner, prof in (("finish", False, tgt), ("bore", True, _bore_profile(sc["bore"]) if sc.get("bore") else None)):
        sp = kinds.get(kind) or (kinds.get("rough") if kind == "finish" else None)
        if sp is None or not prof:
            continue
        r = cut_of(sp).get("nose_r", 0.0)
        out += [{"line": None, "level": "warn", "text": t} for t in P.nose_fit_notes(prof, r, inner=inner)]
    return out


def turn_op_specs(sc):
    """这次装夹的工序（缺省顺序）：[{"kind": rough | finish | groove | thread | drill | bore, "i": 第几个槽 / 螺纹}]"""
    out = [{"kind": "rough"}, {"kind": "finish"}]
    out += [{"kind": "groove", "i": i} for i in range(len(sc["grooves"]))]
    out += [{"kind": "thread", "i": i} for i in range(len(sc["threads"]))]
    if sc["bore"]:
        out += [{"kind": "drill"}, {"kind": "bore"}]
    out += [{"kind": "face_groove", "i": i} for i in range(len(sc.get("face_grooves") or []))]
    if sc.get("parting"):
        out.append({"kind": "part"})
    return out


def turn_default_cut(setup, sc, spec):
    k = spec["kind"]
    if k == "rough":
        return _cut((setup.get("cut") or {}).get("rough"), DEFAULT_CUT["turn_rough"])
    if k == "finish":
        return _cut((setup.get("cut") or {}).get("finish"), DEFAULT_CUT["turn_finish"])
    if k == "groove":
        return _cut(sc["grooves"][spec["i"]]["cut"], DEFAULT_CUT["groove"])
    if k == "thread":
        return _cut(sc["threads"][spec["i"]]["cut"], DEFAULT_CUT["thread"])
    if k == "face_groove":
        return _cut(sc["face_grooves"][spec["i"]].get("cut"), DEFAULT_CUT["face_groove"])
    if k == "part":
        return _cut(sc["parting"].get("cut"), DEFAULT_CUT["part"])
    if k == "drill":
        return _cut(sc["bore"].get("drill_cut"), DEFAULT_CUT["lathe_drill"])
    return _cut(sc["bore"].get("cut"), DEFAULT_CUT["bore"])


def turn_build_op(ctx, sc, spec, c):
    """一道车削工序 → {"op": 程序里的工序, "tools": {刀号: 仿真用的刀}, "target": 比对用的增量}"""
    k, max_rpm, stock_d, tgt = spec["kind"], ctx["max_rpm"], ctx["stock_d"], sc["tgt"]
    comp = c.get("comp")
    if comp not in (None, "computer", "wear"):
        raise SetupError(f"车削切削参数 comp 只能是 computer（电脑补偿）或 wear（磨损模式，ADR-0227）：{comp!r}")
    if comp == "wear" and k not in ("finish", "bore"):
        raise SetupError("磨损模式刀补（ADR-0227）只用于精车外圆、镗孔的精镗：别的车削工序不要写 comp")
    comp = comp if comp == "wear" else None
    if k == "rough":
        e = ctx["e"]
        hz = _heights(c)
        strat, vary = c.get("strategy") or "layers", c.get("ap_vary") or 0.0
        if strat not in ("layers", "prime"):
            raise SetupError(f"粗车 strategy 只能是 layers（常规分层）或 prime（全向反向纵车，ADR-0255）：{strat!r}")
        fixed = ("铸锻件毛坯的仿形粗车" if sc.get("stock") else "CYCLE95" if c.get("cycle95") else "G71 固定循环" if c.get("cycles") else None)
        if fixed and strat == "prime":
            raise SetupError(f"全向反向纵车（ADR-0255）不能与{fixed}一起用：反向纵车只做棒料毛坯、展开成直线段")
        if fixed and vary:
            raise SetupError(f"变切深 ap_vary（ADR-0255）不能与{fixed}一起用：{fixed}按固定切深分层")
        if strat == "prime":
            if c.get("kappa_deg") is None:
                raise SetupError("全向反向纵车（ADR-0255）要写 kappa_deg：刀片朝 +Z 走刀那条刃的主偏角（度，照刀具样本填，不设缺省）")
            c["f"], prime_note = P.prime_feed(c["kappa_deg"], c.get("f"), c.get("hex"))
        f_face = c["f"] * math.sin(math.radians(c["kappa_deg"])) if strat == "prime" else c["f"]   # 反向纵车放大的 f 不用于车端面（ADR-0255）
        mv = ([dict(m, face=True) for m in
               P.turn_face(stock_d, e, max(min(c["ap"], 2.0), 0.2), f_face, nose_r=c.get("nose_r", 0.0), clear=hz["clear"])]
              if e > 1e-3 else [])                     # face：车端面这几步（B 轴车削可另转一个 B，书 5 章①）
        op = {"tool": {"n": 1, "name": "外圆粗车刀"}, "spindle": {"css": c["vc"], "max_rpm": max_rpm}, "moves": mv, "title": "粗车"}
        if sc.get("stock"):                        # 铸锻件毛坯：仿形粗车（ADR-0239），展开成直线段（不出 G73 循环）
            mv += P.turn_pattern(tgt, sc["stock"], c["ap"], c["f"], c.get("allow_r", ctx["allow"]), c.get("allow_z", 0.1),
                                 nose_r=c.get("nose_r", 0.0), **hz)
        elif c.get("cycle95"):                     # 西门子 CYCLE95 粗车（ADR-0190）：程序里写零件轮廓，循环按本刀刀尖半径补偿、沿轮廓留 FAL
            cont, x0, z0 = _c95_contour(tgt), float(post.num(stock_d)), float(post.num(hz["clear"]))
            mid, fal, vrt = float(post.num(c["ap"])), float(post.num(c.get("allow_r", ctx["allow"]))), float(post.num(hz["retract"]))
            mv += [{"t": "comment", "text": f"CYCLE95 分层粗车（每层 ap≤{mid:g}，沿轮廓留余量 {fal:g}）"}, {"t": "rapid", "x": x0, "z": z0}]
            i0 = len(mv)
            mv += P.cycle95_rough(cont, c.get("nose_r", 0.0), fal, x0, z0, mid, vrt, c["f"])
            op["cycles"] = [{"type": "CYCLE95", "vari": 1, "i0": i0, "i1": len(mv), "x0": x0, "z0": z0, "mid": mid, "fal": fal,
                             "vrt": vrt, "f": c["f"], "f_fin": c.get("finish_f", c["f"]), "contour": cont, "nose_r": c.get("nose_r", 0.0)}]
        elif c.get("cycles"):                      # G71：精车轮廓（按精车刀补偿）偏移余量，按 G71 的规则分层
            blocks = _g7x_blocks(tgt, c.get("finish_nose", 0.0), hz["clear"])
            allow_r, allow_z = c.get("allow_r", ctx["allow"]), c.get("allow_z", 0.1)
            mv += [{"t": "comment", "text": f"G71 分层粗车（每层 ap={c['ap']:g}，留余量 径向 {allow_r:g} 轴向 {allow_z:g}）"},
                   {"t": "rapid", "x": stock_d, "z": hz["clear"]}]
            i0 = len(mv)
            mv += P.g71_expand(blocks, stock_d, hz["clear"], c["ap"], hz["retract"], 2 * allow_r, allow_z, c["f"])
            op["cycles"] = [{"type": "G71", "i0": i0, "i1": len(mv), "x0": stock_d, "z0": hz["clear"], "d": c["ap"],
                             "e": hz["retract"], "u": 2 * allow_r, "w": allow_z, "f": c["f"], "blocks": blocks,
                             "f_fin": c.get("finish_f", c["f"])}]
        elif strat == "prime":                     # 全向反向纵车（ADR-0255）：从轴肩切入、往 +Z 车出
            mv += P.turn_prime(tgt, stock_d, c["ap"], c["f"], c["kappa_deg"], f_plunge=c.get("f_plunge"),
                               allow_r=c.get("allow_r", ctx["allow"]), allow_z=c.get("allow_z", 0.1),
                               nose_r=c.get("nose_r", 0.0), ap_vary=vary, note=prime_note, **hz)
            return {"op": op, "tools": {1: {"kind": "turn", "nose_r": c.get("nose_r", 0.0), "trail_deg": float(c["kappa_deg"]),
                                            "prime": True}}, "target": {}}
        else:
            mv += P.turn_rough(tgt, stock_d, c["ap"], c["f"], c.get("allow_r", ctx["allow"]), c.get("allow_z", 0.1),
                               nose_r=c.get("nose_r", 0.0), ap_vary=vary, **hz)
        return {"op": op, "tools": {1: {"kind": "turn", "nose_r": c.get("nose_r", 0.0)}}, "target": {}}
    if k == "finish":
        hz = _heights(c)
        op = {"tool": {"n": 2, "name": "外圆精车刀"}, "spindle": {"css": c["vc"], "max_rpm": max_rpm}, "title": "精车"}
        if c.get("cycle95"):                       # 西门子 CYCLE95 精车（VARI 5，ADR-0190）
            cont, x0, z0 = _c95_contour(tgt), float(post.num(stock_d)), float(post.num(hz["clear"]))
            fal = float(post.num(c.get("fal", 0.0)))
            mv = [{"t": "comment", "text": "CYCLE95 精车轮廓（循环按刀尖圆弧补偿）"}, {"t": "rapid", "x": x0, "z": z0}]
            mv += P.cycle95_finish(cont, c.get("nose_r", 0.0), fal, x0, z0, c["f"])
            op["cycles"] = [{"type": "CYCLE95", "vari": 5, "i0": 2, "i1": len(mv), "x0": x0, "z0": z0, "mid": float(post.num(c["ap"])) if c.get("ap") else 1.0,
                             "fal": fal, "vrt": float(post.num(hz["retract"])), "f": c["f"], "f_fin": c["f"], "contour": cont,
                             "nose_r": c.get("nose_r", 0.0)}]
        elif c.get("cycles"):                      # G70：沿 G71 那段的精车轮廓走一遍
            blocks = _g7x_blocks(tgt, c.get("nose_r", 0.0), hz["clear"])
            mv = [{"t": "comment", "text": f"G70 精车轮廓（刀尖圆弧 R{c.get('nose_r', 0.0):g} 已补偿）"},
                  {"t": "rapid", "x": stock_d, "z": hz["clear"]}]
            mv += P.g70_expand(blocks, stock_d, hz["clear"], c["f"])
            op["cycles"] = [{"type": "G70", "i0": 2, "i1": len(mv), "x0": stock_d, "z0": hz["clear"], "blocks": blocks}]
        else:
            mv = P.turn_finish(tgt, stock_d, c["f"], nose_r=c.get("nose_r", 0.0), clear=hz["clear"], comp=comp)
        op["moves"] = mv
        return {"op": op, "tools": {2: {"kind": "turn", "nose_r": c.get("nose_r", 0.0)}}, "target": {}}
    if k == "groove":
        gv = sc["grooves"][spec["i"]]
        d_from = P.d_at(tgt, gv["z"] - gv["width"] / 2)
        mv = P.turn_groove(gv["z"], gv["d"], gv["width"], d_from, c["f"], gv["tool_w"], clear=_heights(c)["clear"],
                           corner_r=gv.get("corner_r", 0.0))
        return {"op": {"tool": {"n": 3, "name": f"切槽刀 宽 {gv['tool_w']:g}"}, "spindle": {"css": c["vc"], "max_rpm": max_rpm},
                       "moves": mv, "title": f"切槽 {spec['i'] + 1}"},
                "tools": {3: {"kind": "groove", "w": gv["tool_w"], **({"corner_r": gv["corner_r"]} if gv.get("corner_r") else {})}},
                "target": {"grooves": [(gv["z"], gv["width"], gv["d"], gv.get("corner_r", 0.0))]}}
    if k == "thread":
        tv = sc["threads"][spec["i"]]
        run_in = max(2 * tv.get("starts", 1) * tv["pitch"], _heights(c)["clear"])
        need = run_in + (tv.get("starts", 1) - 1) * tv["pitch"]   # 多头：第 k 头起刀点再往右 k 个螺距（书 8 章④）
        free = tv["z_start"] >= -1e-9 or any(gv["z"] >= tv["z_start"] + need - 1e-9 and gv["z"] - gv["width"] <= tv["z_start"] + 1e-9
                                             for gv in sc["grooves"])
        if not free:
            extra = f"＝引入 {run_in:g} + {tv['starts'] - 1} × 螺距 {tv['pitch']:g}，多头起刀点依次往右挪" if tv.get("starts", 1) > 1 else ""
            raise SetupError(f"螺纹起刀处（本次装夹 Z{tv['z_start']:g} 右边 {need:g} mm{extra}）没有退刀槽，也不在端面——起刀会撞工件；"
                             f"退刀槽右边要到 Z{tv['z_start'] + need:g}")
        rpm = P.spindle_rpm(c["vc"], tv["d"], max_rpm)
        internal, taper, starts = tv.get("internal", False), tv.get("taper", 0.0), tv.get("starts", 1)
        if internal and not sc["bore"]:
            raise SetupError(f"内螺纹 M{tv['d']:g} 所在的这次装夹没有内孔（底孔要按小径镗出来，ISO 螺纹 D1 = D − 1.0825P）")
        mv = P.turn_thread(tv["z_start"], tv["z_end"], tv["d"], tv["pitch"], run_in=run_in,
                           internal=internal, taper=taper, starts=starts, clear=_heights(c)["clear"], g76=bool(c.get("cycles")),
                           form=tv.get("form") or "iso", depth=tv.get("depth"), min_step=tv.get("min_step"))
        cyc = _g76_segments(mv, tv, internal, taper, starts) if c.get("cycles") else None
        n_tool = 7 if internal else 4
        depth = tv.get("depth") or P.thread_depth(tv["pitch"], internal, tv.get("form") or "iso")
        root_a = (tv["d"] - 2 * P.thread_depth(tv["pitch"], True, tv.get("form") or "iso") + 2 * depth) if internal else tv["d"] - 2 * depth
        root_b = root_a + taper * (tv["z_start"] - tv["z_end"])
        return {"op": {"tool": {"n": n_tool, "name": f"{'内' if internal else '外'}螺纹车刀 P{tv['pitch']:g}"},
                       "spindle": {"rpm": round(rpm)}, "moves": mv, "title": f"车螺纹 {spec['i'] + 1}",
                       **({"cycles": cyc} if cyc else {})},
                "tools": {n_tool: {"kind": "thread_in" if internal else "thread"}},
                "target": {"threads": [{"za": tv["z_start"], "zb": tv["z_end"], "root_a": root_a, "root_b": root_b,
                                        "internal": internal}]}}
    if k == "face_groove":
        fg = sc["face_grooves"][spec["i"]]
        w = float(fg.get("tool_w") or (float(fg["d_out"]) - float(fg["d_in"])) / 2)
        first_d = None
        if fg.get("first_cut_d_mm"):               # 刀具的第一刀直径范围（ADR-0162 T5）：交集为空报错误
            first_d, ix = TP.first_cut(float(fg["d_in"]), float(fg["d_out"]), w, fg["first_cut_d_mm"])
            if first_d is None:
                raise P.CamError(f"端面槽 Ø{fg['d_in']:g} ~ Ø{fg['d_out']:g}：刀具的第一刀直径范围 Ø{fg['first_cut_d_mm'].get('min', 0):g} ~ "
                                 f"Ø{fg['first_cut_d_mm'].get('max', 0):g} 与槽能放第一刀的范围 Ø{ix[0]:g} ~ Ø{ix[1]:g} 没有交集，这把刀做不了这个槽")
        mv = P.turn_face_groove(float(fg["d_in"]), float(fg["d_out"]), float(fg["depth"]), c["f"], w,
                                clear=_heights(c)["clear"], peck=float(c.get("peck") or 0.0), first_d=first_d)
        return {"op": {"tool": {"n": 9, "name": f"端面切槽刀 宽 {w:g}"}, "spindle": {"css": c["vc"], "max_rpm": max_rpm},
                       "moves": mv, "title": f"端面槽 {spec['i'] + 1}"},
                "tools": {9: {"kind": "face_groove", "w": w}},
                "target": {"face_grooves": [{"d_in": float(fg["d_in"]), "d_out": float(fg["d_out"]), "depth": float(fg["depth"])}]}}
    if k == "part":
        w = float(sc["parting"].get("tool_w") or 3.0)
        ch = float(sc["parting"].get("chamfer") or 0.0)
        mv = P.turn_part(-ctx["total"], stock_d, c["f"], w, clear=_heights(c)["clear"], chamfer=ch, d_part=sc["parting"].get("d_part"))
        return {"op": {"tool": {"n": 8, "name": f"切断刀 宽 {w:g}"}, "spindle": {"css": c["vc"], "max_rpm": max_rpm},
                       "moves": mv, "title": "切断", "part": True},
                "tools": {8: {"kind": "groove", "w": w}}, "target": {"parted": [-ctx["total"]],
                                                                    **({"part_chamfer": [[-ctx["total"], ch, float(sc["parting"]["d_part"])]]} if ch else {})}}
    b = sc["bore"]
    inner = _bore_profile(b)
    dd = float(b["drill_d"])
    if k == "drill":
        depth = float(b.get("drill_depth") or -inner[-1][0])
        rpm = P.spindle_rpm(c["vc"], dd, max_rpm)
        pk = c.get("peck")                         # 没写啄钻量：孔深 > 3 倍径按 1 倍径啄钻（与铣床钻孔同，书 9 章⑤）；写 0 表示不啄
        pk = (round(dd, 3) if depth > 3 * dd else 0.0) if pk is None else float(pk)
        return {"op": {"tool": {"n": 5, "name": f"麻花钻 Ø{dd:g}", "d": dd}, "spindle": {"rpm": round(rpm)},
                       "moves": P.lathe_drill(depth, dd, c["f"], pk), "title": "钻孔"},
                "tools": {5: {"kind": "drill", "d": dd}}, "target": {}}
    return {"op": {"tool": {"n": 6, "name": "镗刀"}, "spindle": {"css": c["vc"], "max_rpm": max_rpm},
                   "moves": P.turn_bore(inner, dd, c["ap"], c["f"], c.get("allow_r", 0.3), f_finish=c.get("f_finish"),
                                        nose_r=c.get("nose_r", 0.0), comp=comp, **_heights(c)),
                   "title": "镗孔"},
            "tools": {6: {"kind": "bore", "nose_r": c.get("nose_r", 0.0)}}, "target": {"inner": inner}}


def _jsonable(v):
    """元组 → 列表（结果要能存成 JSON）"""
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return float(v) if hasattr(v, "dtype") else v


def tool_numbers(setup) -> dict:
    """车削工序的刀号对照 {内部刀号: 工序里的刀号}（ADR-0321）：内部按固定刀号算（粗车 1、精车 2、切槽 3、外螺纹 4、钻 5、镗 6、
    内螺纹 7、切断 8、端面槽 9），出程序时换成工序里写的刀号；不写 = 不换"""
    tn = setup.get("tool_numbers") or {}
    if not isinstance(tn, dict):
        raise SetupError(f"tool_numbers 要是 {{内部刀号: 刀号}}：{tn!r}")
    out = {}
    for k, v in tn.items():
        try:
            d, u = int(k), int(v)
        except (TypeError, ValueError):
            raise SetupError(f"tool_numbers 的刀号要是整数：{k!r}: {v!r}") from None
        if u < 1:
            raise SetupError(f"tool_numbers 的刀号要大于 0：{k!r}: {v!r}")
        out[d] = u
    if len(set(out.values())) != len(out):
        raise SetupError(f"tool_numbers 里两类工序用了同一个刀号：{out}")
    return out


def _internal_given(setup) -> dict:
    """整机仿真设置里的刀（按工序刀号）→ 按内部刀号查的视图（ADR-0321）"""
    given = dict(((setup.get("machine_sim") or {}).get("tools")) or {})
    tn = tool_numbers(setup)
    if not tn:
        return given
    out = {k: v for k, v in given.items() if int(k) not in set(tn.values())}
    for d, u in tn.items():
        if str(u) in given:
            out[str(d)] = given[str(u)]
    return out


def _lib_tools(setup) -> dict:
    """整机仿真设置里 {刀号: 刀具库刀具}（没对应上的不写）"""
    ms = setup.get("machine_sim") or {}
    given = _internal_given(setup)
    if not given:
        return {}
    from analysis.cam import tools as TL

    lib = TL.load(ms["tool_library"]) if ms.get("tool_library") else TL.load()
    ids = {t["id"]: t for t in lib["tools"]}
    return {int(k): ids[v["tool"]] for k, v in given.items() if v.get("tool") in ids}


THREAD_ANGLE = {"iso": 60.0, "npt": 60.0, "r": 55.0}


def thread_sync_checks(mach, infos) -> list[dict]:
    """ADR-0161 A7（书 8.5 节）：车螺纹起刀处伺服还没跟上主轴，要有足够的引入长。
    机床文件有伺服时间常数 T（或位置环增益）：δ1 = vT(ln(1/a) − 1 + a)（a = 1 %），引入长不够就报起刀处的导程误差和该转速下引入长够用的最高转速；
    收尾 δ2 = vT 报出来（螺纹终点后要留退刀槽或倒角）。没有 T：引入长照原来的算法，报未知，不替它估。"""
    from analysis.cam import dynamics as D
    from analysis.cam import motion as MO

    out = []
    if not infos:
        return out
    T = D.servo_time_const_s((mach or {}).get("model") or {}, "Z")
    if T is None:
        return [{"line": None, "level": "unknown",
                 "text": "没有伺服时间常数，起刀处导程误差没算（机床文件 Z 轴要写 servo_time_const_s 或 position_loop_gain_per_s）"}]
    for it in infos:
        tv = it["tv"]
        lead = float(tv["pitch"]) * float(tv.get("starts", 1))
        v = lead * it["rpm"] / 60.0
        d1, d2 = MO.delta1(v, T), MO.delta2(v, T)
        name = f"M{float(tv['d']):g}×{float(tv['pitch']):g}"
        if it["run_in"] + 1e-9 < d1:
            e = MO.lead_error_at(it["run_in"], v, T)
            nmax = MO.n_max_runin(it["run_in"], lead, T)
            out.append({"line": None, "level": "warn",
                        "text": f"{name} 引入长 {it['run_in']:g} mm 不够：转速 {it['rpm']:g} r/min、伺服时间常数 {T:g} s 时要 δ1 = {d1:.2f} mm，"
                                f"起刀处导程误差 {e['rel'] * 100:.1f} %、轴向偏 {e['dz']:.3f} mm（第一扣牙侧偏）；"
                                f"加长引入长，或把转速降到 {nmax:.0f} r/min 以下"})
        out.append({"line": None, "level": "warn",
                    "text": f"{name} 收尾：伺服落后 δ2 = {d2:.2f} mm，螺纹终点后要留够退刀槽或用螺纹倒角，否则最后一扣不完整"})
    return out


def thread_insert_checks(setup, threads) -> list[dict]:
    """车螺纹刀片的牙型角与螺纹标准对不对（ADR-0108 加了 thread_angle_deg）：不对 → 错误；没写 → 锥管螺纹报未知（普通螺纹默认 60° 刀片，不报）"""
    lib = _lib_tools(setup)
    out = []
    for tv in threads:
        form = tv.get("form") or "iso"
        n = 7 if tv.get("internal") else 4
        tool = lib.get(n)
        want = THREAD_ANGLE[form]
        ang = (tool or {}).get("thread_angle_deg")
        if ang is not None and abs(float(ang) - want) > 0.5:
            out.append({"line": None, "level": "error",
                        "text": f"T{n} {tool['id']} 是 {float(ang):g}° 牙型的刀片，{P.THREAD_FORMS[form]} 螺纹要 {want:g}°"})
        elif ang is None and form in ("r", "npt"):
            out.append({"line": None, "level": "unknown",
                        "text": f"{P.THREAD_FORMS[form]} 锥管螺纹要用这个牙型的刀片：刀具库里这把刀没写牙型角，刀片对不对没核对"})
        if tv.get("depth_basis") == "standard":           # 书 8 章①：刀尖圆弧不知道，牙深只能按标准牙底圆弧算，中径对不对不知道
            what = f"M{float(tv['d']):g}×{float(tv['pitch']):g}"
            out.append({"line": None, "level": "unknown",
                        "text": f"T{n} 螺纹刀片的刀尖圆弧不知道（刀具库没配这把刀或没写 nose_radius_mm）：{what} 牙深按标准牙底圆弧算，"
                                "牙侧只到基本中径，中径在不在公差带里没核对"})
    return out


def _lib_has_internal(setup) -> bool:
    from analysis.cam import tools as TL

    ms = setup.get("machine_sim") or {}
    lib = TL.load(ms["tool_library"]) if ms.get("tool_library") else TL.load()
    return any(t.get("internal") for t in lib["tools"])


def inner_tool_checks(setup, sc) -> list[dict]:
    """内孔刀（ADR-0113）：内螺纹（T7）、镗孔（T6）用的刀要是内孔刀（internal，镗刀种类本身算），外圆工序（T1、T2、T4）不用内孔刀；
    孔比刀的最小孔径 min_bore_mm 小 → 错误（内螺纹按小径 D1 = D − 1.0825·P，镗孔按最小的一段孔径）"""
    lib = _lib_tools(setup)
    out = []

    def inner(t):
        return bool(t.get("internal")) or t.get("kind") == "bore"

    holes = []
    for tv in sc["threads"]:
        if tv.get("internal"):
            tp = float(tv.get("taper") or 0.0)
            d_small = float(tv["d"]) + (min(0.0, tp * (float(tv["z_start"]) - float(tv["z_end"]))) if tp else 0.0)   # 内锥取孔里小的一端
            holes.append((7, d_small - 2 * P.thread_depth(float(tv["pitch"]), True, tv.get("form") or "iso"), "内螺纹",
                          f"内螺纹 M{float(tv['d']):g}×{float(tv['pitch']):g} 的小径"))
    if sc.get("bore"):
        b = sc["bore"]
        ds = [float(d) for _z, d in b["profile"]] if b.get("profile") else [float(d) for d, _ in b["segments"]]   # 只给 profile 的内孔（书 7 章⑥）
        holes.append((6, min(ds + ([float(b["drill_d"])] if b.get("drill_d") else [])), "内孔",
                      "钻孔与内孔里最小的"))
    for n, dia, short, what in holes:
        t = lib.get(n)
        if t is None:
            continue
        if not inner(t):
            if _lib_has_internal(setup):                        # 库里分了内外才报（ADR-0113 以前的库没分）
                out.append({"line": None, "level": "error", "text": f"T{n} {t['id']} 是外圆刀，不能车{short}"})
        else:
            hd = ((setup.get("machine_sim") or {}).get("tools") or {}).get(str(n), {}).get("holder") or t.get("holder") or {}
            for mb, who in ((t.get("min_bore_mm"), f"T{n} {t['id']}"), (hd.get("min_bore_mm"), f"T{n} 的镗杆 {hd.get('iso6261') or hd.get('vendor_code', '')}")):
                if mb and dia < float(mb) - 1e-9:
                    out.append({"line": None, "level": "error", "text": f"{who} 最小能进 Ø{float(mb):g} 的孔，{what} Ø{dia:.3f} 进不去"})
    for n in (1, 2, 4):
        t = lib.get(n)
        if t is not None and t.get("internal"):
            out.append({"line": None, "level": "error", "text": f"T{n} {t['id']} 是内孔刀，不能车外圆"})
    return out


def _groove_depth(tgt, gv) -> float:
    """槽深（半径方向）：槽两边外圆取大的，减槽底直径，除以 2"""
    d0 = max(P.d_at(tgt, float(gv["z"])), P.d_at(tgt, float(gv["z"]) - float(gv["width"])))
    return max(0.0, (d0 - float(gv["d"])) / 2.0)


def groove_depths(setup, mach) -> dict:
    """起草配切槽刀杆用（ADR-0118）：{"groove": 各槽里最深的（mm，半径方向）, "part": 切断要切的深度（毛坯半径）}；没有的不给"""
    ctx = turn_context(setup, mach)
    out = {}
    gd = [_groove_depth(sd["tgt"], gv) for sd in ctx["sides"] for gv in sd["grooves"]]
    if gd:
        out["groove"] = max(gd)
    if setup.get("parting"):
        out["part"] = ctx["stock_d"] / 2.0
    return out


def groove_holder_checks(setup, sc, stock_d) -> list[dict]:
    """切槽刀（T3）、切断刀（T8）的刀杆最大槽深（样本 CDX，ADR-0118）：槽比它深 → 错误（刀杆撞工件）；
    两刃刀片且刀杆另注了两刃最大切深的按它查，刃数没写而深度超过它 → unknown（ADR-0119）；
    厂家代号的方柄刀杆没写最大槽深 → unknown"""
    lib = _lib_tools(setup)
    given = (setup.get("machine_sim") or {}).get("tools") or {}
    need = []
    out = []
    for gv in sc.get("grooves") or []:                # 刀宽（书 9 章②）：设定的刀宽与刀具库刀片不符 → 错误；都没有 → 按槽宽，未知
        if gv.get("tool_w_given") and gv.get("lib_w") is not None and abs(float(gv["lib_w"]) - gv["tool_w"]) > 1e-6:
            out.append({"line": None, "level": "error",
                        "text": f"切槽 宽 {gv['width']:g}：设定的刀宽 {gv['tool_w']:g} 与 T3 刀片宽 {float(gv['lib_w']):g} 不符，"
                                f"排刀按 {gv['tool_w']:g} 算会留料或切宽"})
        elif not gv.get("tool_w_given") and gv.get("lib_w") is None:
            out.append({"line": None, "level": "unknown",
                        "text": f"切槽 宽 {gv['width']:g}：刀宽没写（刀具库也没有 T3 刀片宽），按槽宽一刀切，实际刀宽不同时会留料"})
    if sc.get("grooves"):
        need.append((3, max(_groove_depth(sc["tgt"], gv) for gv in sc["grooves"]), False))
    if sc.get("parting"):
        need.append((8, float(stock_d) / 2.0, True))
    for n, depth, parting in need:
        t = lib.get(n)
        hd = (given.get(str(n)) or {}).get("holder") or (t or {}).get("holder") or {}
        code = hd.get("vendor_code") or hd.get("iso5608") or hd.get("id") or ""
        if hd.get("max_depth_mm") is not None:
            edges = ((t or {}).get("insert") or {}).get("edges")
            two = hd.get("max_depth_two_edge_mm")
            mx = float(two) if two is not None and edges == 2 else float(hd["max_depth_mm"])
            if two is not None and edges is None and float(two) + 1e-9 < depth <= float(hd["max_depth_mm"]) + 1e-9:
                out.append({"line": None, "level": "unknown", "text":
                            f"T{n} 的刀杆 {code} 装两刃刀片最深 {float(two):g} mm，要切 {depth:.3f} mm；刀片刃数没写，够不够没查"})
                continue
            if depth > mx + 1e-9:
                out.append({"line": None, "level": "error", "text": (
                    f"T{n} 的刀杆 {code} 最大槽深 {mx:g} mm，切断要切到毛坯中心（{depth:.3f} mm）切不到（刀杆撞工件），换切断刀杆" if parting else
                    f"T{n} 的刀杆 {code} 最大槽深 {mx:g} mm，槽深 {depth:.3f} mm 切不到（刀杆撞工件），换槽深够的刀杆")})
        elif hd.get("vendor_code") and hd.get("h_mm"):
            out.append({"line": None, "level": "unknown", "text": f"T{n} 的刀杆 {code} 没写最大槽深，要切 {depth:.3f} mm 够不够没查"})
    return out


def turn_b(setup) -> dict:
    """B 轴车削（ADR-0106 C4a）：各车刀的固定 B 角（β，度，正 = 主偏角变大）{刀号: β}；没写的按 0"""
    return {int(k): float(v) for k, v in (setup.get("turn_b_deg") or {}).items()}


def insert_angle_checks(setup, sc, face=False) -> list[dict]:
    """外圆粗车（T1）、精车（T2）能车的斜度（ADR-0106 C4a）：刀杆形式定主偏角 κ、刀片形状定刀尖角 ε，副偏角 κ′ = 180 − κ − ε；
    往上台阶 > κ + β、往下斜角 > κ′ − β − 2° → 错误；刀杆或刀片查不到 → unknown（只在轮廓有下坡或比 90° 还陡的台阶时报）"""
    lib = _lib_tools(setup)
    given = (setup.get("machine_sim") or {}).get("tools") or {}
    up, down = H.profile_slopes(sc["tgt"])
    beta = turn_b(setup)
    out = []
    for n, what in ((1, "粗车"), (2, "精车")):
        t = lib.get(n)
        if t is None:
            continue
        hd = (given.get(str(n)) or {}).get("holder") or t.get("holder") or {}
        code = hd.get("iso5608") or ""
        ins = (t.get("insert") or {}).get("iso", "")
        ang = H.turn_angles(code, ins) if code else None
        if ang is None:
            if face and n == 1:
                out.append({"line": None, "level": "unknown",
                            "text": f"T1（粗车）的刀杆 {code}、刀片 {ins} 查不到主偏角，往中心车端面会不会切进端面没查" if code and ins else
                                    "T1（粗车）没写刀杆代号或刀片代号，往中心车端面会不会切进端面没查"})
            if down > 1e-6 or up > 90.0 + 1e-6:
                txt = (f"T{n}（{what}）的刀杆 {code}、刀片 {ins} 查不到主偏角或刀尖角，轮廓的斜度车不车得到没查" if code and ins else
                       f"T{n}（{what}）没写刀杆代号或刀片代号，轮廓的斜度车不车得到没查")
                out.append({"line": None, "level": "unknown", "text": txt})
            continue
        b = beta.get(n, 0.0)
        bf = float((setup.get("turn_b_face_deg") or {}).get(str(n), b))     # B 轴车削：车端面那几步另转的 B
        if face and n == 1 and ang[0] + bf < 90.0 - 1e-6:          # 粗车刀还要往中心车端面（书 5 章①）
            out.append({"line": None, "level": "error",
                        "text": f"T1（粗车，{code} + {ins}）往中心车端面：主偏角 {ang[0] + bf:g}° 小于 90°，主切削刃在刀尖后面切进端面 "
                                f"{90.0 - ang[0] - bf:g}°；车端面换主偏角不小于 90° 的刀杆（如 L 95°、J 93°）"})
        for msg in H.angle_issues(ang[0], ang[1], up, down, b):
            out.append({"line": None, "level": "error", "text": f"T{n}（{what}，{code} + {ins}，B 转 {b:g}°）：{msg}" if b else
                        f"T{n}（{what}，{code} + {ins}）：{msg}"})
    return out


def trail_angles(setup) -> dict:
    """外圆粗车、精车刀（T1、T2）转过 B 以后的副偏角 κ′ − β {刀号: 度}；查不到的不给（仿真按 0，ADR-0106 C4a）"""
    lib = _lib_tools(setup)
    given = (setup.get("machine_sim") or {}).get("tools") or {}
    beta = turn_b(setup)
    out = {}
    for n in (1, 2):
        t = lib.get(n)
        if t is None:
            continue
        hd = (given.get(str(n)) or {}).get("holder") or t.get("holder") or {}
        ang = H.turn_angles(hd.get("iso5608") or "", (t.get("insert") or {}).get("iso", ""))
        if ang is not None:
            out[n] = max(0.0, ang[1] - beta.get(n, 0.0))
    return out


AXIAL_TURN_TOOLS = (5, 6, 7, 9)                    # 钻头、镗刀、内螺纹刀、端面切槽刀：刀杆沿 Z（B 轴机床上 B = 90°）


def _b_turn(setup, mach, prog, sc):
    """B 轴车铣中心的车削（ADR-0106 C4a）：车刀装在 B 轴主轴上，每道工序固定一个 B 角。
    外圆刀 B = β（缺省 0；T1、T2 车不了轮廓的斜度时自动挑一个车得到的 β），钻头、镗刀、内螺纹刀、端面切槽刀 B = 90° + β。
    走刀从刀尖换成机床 X、Z 轴的位置（按机床运动链和刀长正解，不用刀补，程序头写明）。
    返回 (程序, 带 bturn 的机床, 各刀的 β)"""
    cfg = setup.get("machine_sim") or {}
    tools = cfg.get("tools") or {}
    beta = turn_b(setup)
    if "turn_b_deg" not in setup and sc is not None:
        lib = _lib_tools(setup)
        up, down = H.profile_slopes(sc["tgt"])
        for n in (1, 2):
            t = lib.get(n)
            hd = (tools.get(str(n)) or {}).get("holder") or (t or {}).get("holder") or {}
            ang = H.turn_angles(hd.get("iso5608") or "", ((t or {}).get("insert") or {}).get("iso", "")) if t else None
            if ang is not None and H.angle_issues(ang[0], ang[1], up, down):
                b = H.pick_beta(ang[0], ang[1], up, down)
                if b is not None:
                    beta[n] = float(b)
    face_beta = {}                                  # 粗车刀车端面要主偏角不小于 90°（书 5 章①）：转了 β 不够就车端面那几步另转一个 B
    if sc is not None:
        lib = _lib_tools(setup)
        t1 = lib.get(1)
        hd1 = (tools.get("1") or {}).get("holder") or (t1 or {}).get("holder") or {}
        ang1 = H.turn_angles(hd1.get("iso5608") or "", ((t1 or {}).get("insert") or {}).get("iso", "")) if t1 else None
        if ang1 is not None and ang1[0] + beta.get(1, 0.0) < 90.0 - 1e-6:
            face_beta[1] = float(math.ceil(90.0 - ang1[0] - 1e-9))
    lens, ops = {}, []
    split = []
    for op in prog["ops"]:
        n = int(op["tool"]["n"])
        mv0 = op.get("moves") or []
        if n in face_beta and not op.get("interp") and not op.get("b_turn") and any(m.get("face") for m in mv0):
            split.append({**op, "moves": [m for m in mv0 if m.get("face")], "title": "车端面", "_beta": face_beta[n]})
            split.append({**op, "moves": [m for m in mv0 if not m.get("face")]})
        else:
            split.append(op)
    for op in split:
        if op.get("interp") or op.get("b_turn"):
            if op.get("b_turn"):
                lens[int(op["tool"]["n"])] = float(op["b_turn"]["L"])
            ops.append(op)
            continue
        n = int(op["tool"]["n"])
        L = (tools.get(str(n)) or {}).get("length_mm")
        if L is None:
            raise SetupError(f"{mach['name']} 是 B 轴车铣中心：车刀装在 B 轴主轴上，程序按刀长算机床 X、Z 的位置，"
                             f"machine_sim 里要写 T{n} 的 length_mm")
        L = float(L)
        lens[n] = L
        from analysis.cam import millturn as MTN

        bn = op["_beta"] if "_beta" in op else beta.get(n, 0.0)
        deg = (90.0 if n in AXIAL_TURN_TOOLS else 0.0) + MTN.b_kappa_sign(mach["model"]) * bn   # β 正 = 主偏角变大，换成机床 B

        ox, oz = MTN.b_turn_offset(mach["model"], deg, L)
        mv = [dict(m, x=m["x"] - ox, z=m["z"] - oz) if m["t"] in ("rapid", "feed", "thread") else m for m in op["moves"]]
        o = {k: v for k, v in op.items() if k not in ("cycles", "_beta")}
        ops.append({**o, "moves": mv, "tool": {**op["tool"], "offset": 0}, "b_turn": {"deg": deg, "L": L}})
    if face_beta:
        beta = {**beta, "face": face_beta}
    return {**prog, "ops": ops, "cycles": False}, {**mach, "bturn": lens}, beta


def lib_tools(setup) -> dict:
    """整机仿真设置里刀号对应的刀具库刀具 {刀号: 刀具}；没对应上的刀不在里面（整机仿真会报）"""
    ms = setup.get("machine_sim") or {}
    given = _internal_given(setup)
    if not given:
        return {}
    from analysis.cam import tools as TL

    lib = TL.load(ms["tool_library"]) if ms.get("tool_library") else TL.load()
    ids = {t["id"]: t for t in lib["tools"]}
    return {int(k): ids[v.get("tool")] for k, v in given.items() if v.get("tool") in ids}


def nose_radii(setup) -> dict:
    """车刀刀尖圆弧半径 {刀号: rε}：按整机仿真设置里刀号对应的刀具库刀具（刀片 nose_radius_mm）。
    没对应上的刀按尖刀算（与以前一样）；刀尖圆弧补偿与仿真都用这个值（ADR-0106 Q2 第 4 步）。"""
    out = {}
    for k, tool in lib_tools(setup).items():
        r = (tool.get("insert") or {}).get("nose_radius_mm")
        if r is not None and tool.get("kind") in ("turn", "bore"):
            out[k] = float(r)
    return out


def turn_power_items(setup, ctx, sc, built, ap_sim):
    """这次装夹各道车削工序的功率、扭矩项（M49 P1 包 C，书 F.1.3 第 7 条、F.4.3 第 1、3、5 条）→ (items, 没算的工序名)。
    粗车、精车的 a_p 取仿真量出的最大值；切槽、切断、端面槽按直角切削（a_p = 刃宽）；镗孔 a_p 取设定值；
    每项带这道工序切到的最大直径 d（算扭矩）；车刀的主偏角、钻头的顶角取刀具库（没对应上刀具库按 90°、不计顶角）。
    车螺纹每刀切削面积在变，没算，列为待确认"""
    tl = lib_tools(setup)

    def kr(n):
        v = ((tl.get(n) or {}).get("insert") or {}).get("cutting_edge_angle_deg")
        return {"kr_deg": float(v)} if v else {}

    stock_d, tgt = ctx["stock_d"], sc["tgt"]
    items, skipped = [], []
    for spec, c, op in built:
        k, title = spec["kind"], op["title"]
        if k == "rough":
            if c.get("strategy") == "prime":       # 反向纵车（ADR-0255）：按 +Z 那一刀算——切深取设定 ap、主偏角取 kappa_deg
                items.append((title, "turn", {"vc": c["vc"], "f": c["f"], "ap": float(c["ap"]), "d": stock_d, "kr_deg": float(c["kappa_deg"])}))
            else:
                items.append((title, "turn", {"vc": c["vc"], "f": c["f"], "ap": max(ap_sim.get(1, 0.0), 1e-3), "d": stock_d, **kr(1)}))
        elif k == "finish":
            items.append((title, "turn", {"vc": c["vc"], "f": c["f"], "ap": max(ap_sim.get(2, 0.0), 1e-3),
                                          "d": max(d for _z, d in tgt), **kr(2)}))
        elif k == "groove":
            gv = sc["grooves"][spec["i"]]
            items.append((title, "turn", {"vc": c["vc"], "f": c["f"], "ap": float(gv["tool_w"]),
                                          "d": P.d_at(tgt, gv["z"] - gv["width"] / 2)}))
        elif k == "part":
            items.append((title, "turn", {"vc": c["vc"], "f": c["f"], "ap": float(sc["parting"].get("tool_w") or 3.0), "d": stock_d}))
        elif k == "face_groove":
            fg = sc["face_grooves"][spec["i"]]
            w = float(fg.get("tool_w") or (float(fg["d_out"]) - float(fg["d_in"])) / 2)
            items.append((title, "turn", {"vc": c["vc"], "f": c["f"], "ap": w, "d": float(fg["d_out"])}))
        elif k == "drill":
            tip = (tl.get(5) or {}).get("tip_angle_deg")
            items.append((title, "drill", {"vc": c["vc"], "f": c["f"], "d": float(sc["bore"]["drill_d"]),
                                           "rpm": float(op["spindle"]["rpm"]), **({"tip_deg": float(tip)} if tip else {})}))
        elif k == "bore":
            b = sc["bore"]
            dmax = (max(float(d) for _z, d in b["profile"]) if b.get("profile") else max(float(d) for d, _L in b["segments"]))
            items.append((title, "turn", {"vc": c["vc"], "f": c["f"], "ap": float(c["ap"]), "d": dmax, **kr(6)}))
        else:
            skipped.append(title)
    return items, skipped


def _raw(mach, cid=1):
    """机床文件原样（带副主轴的轴、各通道），多通道时按通道 cid 看（ADR-0106 C4c）"""
    return MM.channel_model(M.model(mach["id"]), cid)


def _twin_back_machine(setup, mach, twin, cid=1):
    """背面整机仿真（ADR-0106 C4b-2）：整台机床沿 Z 镜像，副主轴卡盘停在退回位置；工件零点 = −（副主轴工件零点的机床 Z）。
    程序是左端的仿真刀路（调头坐标 z′），镜像后与主主轴上的加工一样算。主主轴调头的卡爪不加（夹工件的是副主轴卡盘）"""
    raw = _raw(mach, cid)
    mb = {**mach, "model": MM.mirror_z(MM.main_model(raw, twin["home"]))}
    ms = {k: v for k, v in (setup.get("machine_sim") or {}).items() if k not in ("chuck", "fixtures")}
    ms["work_offset_mm"] = [0.0, 0.0, -float(twin["z0"])]
    return mb, {**setup, "machine_sim": ms}


def _twin_transfer_checks(setup, mach, twin, prog_r, parsed, setup_r, out):
    """交接时的碰撞（ADR-0106 C4b-2）：① 副主轴从退回位置移到夹持位置，部件按 5 mm 一步扫过，与停在换刀点的刀（接料前最后一把）查；
    ② 切断：副主轴停在夹持位置，切断的刀路与副主轴卡盘查；③ 副主轴退回：同 ①，刀是切断刀。查出的问题并进右端的整机仿真"""
    cfg = setup_r.get("machine_sim")
    if not cfg:
        return
    raw = _raw(mach)
    home = mach.get("home") or mach["model"].get("lathe_home_mm")
    ops = [op for op in prog_r["ops"] if not op.get("twin") and not op.get("swiss")]
    part_n = next((op["tool"]["n"] for op in ops if op.get("part")), None)
    before = [op["tool"]["n"] for op in ops if not op.get("part")]
    found: list = []

    def run(model_, moves, what):
        res = MS.run(model_, {**parsed, "moves": moves}, cfg)
        for c in res["checks"]:
            text = f"{what}：{re.sub(r'，第 0 行', '', c['text'])}"
            if c["level"] == "error" and text not in {f["text"] for f in found}:
                found.append({**c, "line": c["line"] or None, "text": text})

    lo, hi = sorted((twin["home"], twin["grip"]))
    steps = [lo + (hi - lo) * j / max(1, math.ceil((hi - lo) / 5.0)) for j in range(max(1, math.ceil((hi - lo) / 5.0)) + 1)]
    for n_, what in ((before[-1] if before else None, "副主轴过来接料"), (part_n, "副主轴带工件退回")):
        if n_ is None:
            continue
        pt = (float(home[0]), 0.0, float(home[1]))
        mv = [{"t": "rapid", "a": pt, "b": pt, "tool": n_, "line": 0}]
        for sp_ in steps:
            run(MM.main_model(raw, sp_), mv, what)
    for ch in MM.channels(M.model(mach["id"])) or []:    # 两个刀架：交接时另一个刀架停在它的换刀点，也要查（书 24 章④）
        if ch["id"] == mach["model"].get("channel", 1):
            continue
        raw2 = _raw(mach, ch["id"])
        h2 = raw2.get("lathe_home_mm")
        parked = sorted({int(v) for v in (setup.get("back_tools") or {}).values()})   # 停着的是哪把要看上一件做到哪：背面用到的刀都查
        if not h2 or not parked:
            continue
        pt = (float(h2[0]), 0.0, float(h2[1]))
        for n_ in parked:
            mv = [{"t": "rapid", "a": pt, "b": pt, "tool": n_, "line": 0}]
            for sp_ in steps:
                run(MM.main_model(raw2, sp_), mv, f"副主轴过来接料、退回（通道 {ch['id']} 停在换刀点的 T{n_}）")
    if part_n is not None:
        run(MM.main_model(raw, twin["grip"]), [m for m in parsed["moves"] if m["tool"] == part_n and not m.get("home")], "切断时副主轴夹着工件")
    if found:
        out["checks"] += found
        if out.get("machine_sim"):
            out["machine_sim"]["status"] = "error"


def twin_grip(ctx, mach, setup) -> dict:
    """双主轴接料（ADR-0106 C4b）：副主轴夹零件右端的圆柱段（端部 ≤ 2 mm 的倒角让开）；夹持长度取 grip_mm 范围内、不超过圆柱段长度的最大值。
    返回 {axis, d, c, grip_len, grip, approach, home, f, z0, zwo}：grip / approach / home 是副主轴移动轴的位置，
    z0 是副主轴退回后左端面（副主轴工件坐标原点）的机床 Z。夹不住、超行程 → SetupError"""
    sub = MM.sub_spindle(mach["model"])
    ax = sub["axis_def"]
    pr = list(reversed(ctx["prof"]))                  # 从右端往左 (t, d)
    total = ctx["total"]
    i, c = 0, 0.0
    if len(pr) > 2 and abs(pr[1][1] - pr[0][1]) > 1e-9 and total - pr[1][0] <= 2.0 + 1e-9:
        i, c = 1, total - pr[1][0]
    cyl = pr[i][0] - pr[i + 1][0] if i + 1 < len(pr) and abs(pr[i + 1][1] - pr[i][1]) < 1e-9 else 0.0
    lo, hi = (float(v) for v in sub["grip_mm"])
    g = min(hi, cyl)
    if g < lo - 1e-9:
        raise SetupError(f"副主轴夹不住：零件右端圆柱段只有 {cyl:g} mm，副主轴最短要夹 {lo:g} mm（机床文件 sub_spindle.grip_mm）")
    for gv in setup.get("grooves") or []:
        if float(gv["z"]) > -(c + g) and float(gv["z"]) - float(gv["width"]) < -c:
            raise SetupError(f"副主轴夹持段 Z{-c:g} ~ Z{-(c + g):g} 上有槽，夹不住")
    for th in setup.get("threads") or []:
        if not th.get("internal") and float(th["z_start"]) > -(c + g) and float(th["z_end"]) < -c:
            raise SetupError(f"副主轴夹持段 Z{-c:g} ~ Z{-(c + g):g} 上有螺纹，夹了会伤螺纹")
    ms = setup.get("machine_sim") or {}
    if ms.get("work_offset_mm"):
        zwo = float(ms["work_offset_mm"][2])
    elif mach["model"].get("components"):
        zwo = _bar_len(setup, total, ctx["e"])        # 与 _with_chuck 的缺省相同：棒料伸出卡盘端面这么长
    else:
        raise SetupError("双主轴要知道工件零点在机床上的位置：machine_sim 里写 work_offset_mm")
    dz = float(ax["direction"][2])
    if abs(abs(dz) - 1.0) > 1e-9:
        raise SetupError(f"副主轴移动轴 {ax['id']} 要沿 Z 轴")
    face_z = float(sub["face_z_mm"])
    grip = (zwo - (c + g) - face_z) / dz
    approach = (zwo - (c + g) + 2.0 - face_z) / dz
    home = 0.0 if float(ax["min"]) <= 0.0 <= float(ax["max"]) else (float(ax["max"]) if dz < 0 else float(ax["min"]))
    for v in (grip, approach):
        if not float(ax["min"]) - 1e-9 <= v <= float(ax["max"]) + 1e-9:
            raise SetupError(f"副主轴移到夹持位置要 {ax['id']}{v:.3f}，超出行程 {ax['min']:g} ~ {ax['max']:g}")
    z_right = zwo + (home - grip) * dz                # 退回后零件右端的机床 Z
    return {"axis": ax["id"], "d": pr[i][1], "c": c, "grip_len": g, "grip": round(grip, 4), "approach": round(approach, 4),
            "home": home, "f": 500.0, "z0": round(z_right - total, 4), "zwo": zwo}


def _mirror_z(text: str) -> str:
    """副主轴一侧：程序 Z 取反（仿真用的 FANUC 写法里只有 G00 / G01 / G32 的 X Z，没有圆弧、固定循环）"""
    def flip(mo):
        v = -float(mo.group(1))
        return "Z" + post.num(v)
    return "\n".join(re.sub(r"Z(-?\d+(?:\.\d*)?)", flip, ln) if not ln.lstrip().startswith("(") else ln for ln in text.split("\n"))


def _y_axis(raw: dict, cid: int | None = None) -> tuple[str, list[float]] | None:
    """沿机床 Y 的直线轴（方向主分量沿 Y）：两个刀架时只在通道 cid 的轴里找；没有 None"""
    axes = {a["id"]: a for a in raw.get("axes") or []}
    ids = next(c["axes"] for c in raw["channels"] if c["id"] == cid) if cid is not None and raw.get("channels") else list(axes)
    for a in ids:
        ax = axes[a]
        if ax["type"] != "linear":
            continue
        d = [float(v) for v in ax["direction"]]
        if max(range(3), key=lambda i: abs(d[i])) == 1:
            return a, d
    return None


def lower_y_sign(raw: dict, cid: int) -> int | None:
    """两个刀架：干副主轴那个通道（下刀架）沿机床 Y 的轴朝哪（ADR-0197）：+1 朝机床 +Y，−1 朝 −Y；没有这根轴 None。
    斜装的 Y 轴按主分量的正负算：程序按直角坐标写 Y，由数控系统的斜轴控制换到斜轴上（ADR-0200）"""
    y = _y_axis(raw, cid)
    return None if y is None else (1 if y[1][1] > 0 else -1)


def y_tilt_note(raw: dict, cid: int | None = None) -> dict | None:
    """Y 轴斜装（不正沿机床 Y）时的检查清单提示（ADR-0200）；正装或没有 Y 轴 None"""
    y = _y_axis(raw, cid)
    if y is None:
        return None
    a, d = y
    n = math.sqrt(sum(v * v for v in d))
    ang = math.degrees(math.acos(min(1.0, abs(d[1]) / n)))
    if ang < 1e-6:
        return None
    toward = " / ".join(f"{'+' if v * d[1] > 0 else '−'}{k}" for k, v in (("X", d[0]), ("Z", d[2])) if abs(v) > 1e-9)
    zh = (f"Y 轴 {a} 斜装（与机床 Y 成 {ang:.2f}°，偏向 {toward}）：分度 + Y 轴铣的程序按直角坐标写 Y，整机仿真按斜轴算行程；"
          f"数控系统要开斜轴控制（FANUC 斜轴控制、西门子 TRAANG、三菱斜轴控制），角度设 {ang:.2f}°，没开的机床不能直接用这个程序（ADR-0200）")
    return {"line": None, "level": "warn", "text": zh}


def sub_c_sign(raw: dict) -> int:
    """副主轴 C 轴的正向（ADR-0151）：+1 与主主轴 C 轴相反（ISO 841，各绕自己指向刀的 Z 轴右手转），−1 同向；
    机床文件没写副主轴 C 轴、或不沿 Z → SetupError"""
    sp = raw.get("sub_spindle") or {}
    axes = {a["id"]: a for a in raw.get("axes") or []}
    cid = sp.get("c_axis")
    if not cid or cid not in axes:
        raise SetupError("双主轴：机床文件没写副主轴的 C 轴（sub_spindle.c_axis），背面的动力刀工序做不了（ADR-0151）")
    sub_axes = {sp.get("axis"), cid}
    main = next((a for a in axes.values() if a["type"] == "rotary" and a["id"] not in sub_axes
                 and abs(abs(float(a["direction"][2])) - 1.0) < 1e-9), None)
    dz = float(axes[cid]["direction"][2])
    if main is None or abs(abs(dz) - 1.0) > 1e-9:
        raise SetupError("双主轴：主主轴、副主轴的 C 轴都要沿 Z（ADR-0151）")
    return 1 if dz * float(main["direction"][2]) < 0 else -1


def _phase_note(setup, twin) -> dict:
    """背面铣削的相对角度（ADR-0151、ADR-0188）：写了交接相位按它换算；没写时按同相位换算——
    正面也有铣削（两面的特征有相对角度要求）报未知，只有背面铣削的照旧提醒首件核对"""
    ph = twin.get("phase_deg")
    if ph is not None:
        return {"line": None, "level": "warn",
                "text": f"背面铣削的 C 角按交接相位差 {ph:g}°（sub_spindle.phase_deg）、副主轴 C 轴按机床文件的方向换算（ADR-0188）："
                        "首件核对背面特征与正面特征的相对角度"}
    if (setup.get("live_ops") or {}).get("right"):
        return {"line": None, "level": "unknown",
                "text": "正面、背面都有铣削，作业没写交接相位（sub_spindle.phase_deg）：背面 C 角按主副主轴同相位换算，"
                        "两面特征的相对角度没核对（ADR-0188）"}
    return {"line": None, "level": "warn",
            "text": "背面铣削的 C 角按交接时主副主轴同相位、副主轴 C 轴按机床文件的方向换算（ADR-0151）："
                    "首件核对背面特征与正面特征的相对角度"}


def _sub_side_gcode(setup, mach, twin, pl, lf, lower=False) -> str:
    """回读比对用的背面仿真程序：有动力刀工序时，铣削按副主轴坐标换算过（与正式程序同一个换算，ADR-0151；下刀架 ADR-0193），车削原样"""
    if not any(op.get("interp") for op in pl["ops"]):
        return lf["gcode"]
    mb, sb = _twin_back_machine(setup, mach, twin, mach["model"].get("channel", 1))
    args = (pl["ops"], twin.get("sub_c_sign"), twin.get("phase_deg") or 0.0)
    ops = postproc.lower_live_ops(*args, twin.get("lower_y_sign")) if lower else postproc.sub_live_ops(*args)
    return _sim_gcode({**pl, "ops": ops}, mb, sb)


def _twin_finish(setup, mach, twin, progs_in, outs):
    """双主轴：两段合成一个正式程序，回读与两段仿真刀路逐段一致；副主轴一侧整机仿真没做完（C4b-2）之前不出"""
    (pr, pl), (r, lf) = progs_in, outs
    r["twin"] = {k: twin[k] for k in ("axis", "d", "grip_len", "grip", "approach", "home", "z0")}
    lf["twin_of"] = r["number"]
    lf["release"] = None
    ctl = setup.get("post")
    if not ctl:
        return
    if any(c["level"] == "error" and "back_tools" in c["text"] for c in lf["checks"]):
        r["release"] = None
        r["checks"].append({"line": None, "level": "error", "text": "正式程序没有输出：背面加工的刀没换成朝副主轴的刀（back_tools）"})
        return
    st = [o.get("machine_sim") or {} for o in (r, lf)]
    sim_res = None if not all(st) else {"status": "error" if any(x["status"] == "error" for x in st) else
                                        ("unknown" if any(x["status"] == "unknown" for x in st) else "pass"),
                                        "fingerprint": "+".join(x["fingerprint"] for x in st)}
    try:
        rel = postproc.render_twin(pr, pl, twin, mach, ctl, sim_res)
        back = [m for m in sim.parse(postproc.to_fanuc(postproc.strip_swiss(rel["text"]), ctl, True, noses={**postproc.noses_of(pr), **postproc.noses_of(pl)}), mach)["moves"] if not m.get("home")]
        want = [m for g in (r["gcode"], _mirror_z(_sub_side_gcode(setup, mach, twin, pl, lf))) for m in sim.parse(g, mach)["moves"] if not m.get("home")]
        if len(back) != len(want) or any(x["t"] != y["t"] or max(abs(u - v) for u, v in zip(x["b"], y["b"], strict=True)) >= 1e-3
                                          for x, y in zip(back, want, strict=True)):
            raise postproc.ReleaseError("双主轴程序回读后与两段仿真刀路不一致，不输出")
        r["twin"]["readback"] = "ok"
    except postproc.ReleaseError as exc:
        r["release"] = None
        r["checks"].append({"line": None, "level": "error", "text": f"正式程序没有输出：{exc}"})
        return
    r["release"] = rel
    if not rel["verified"]:
        r["checks"].append({"line": None, "level": "warn", "text": f"{rel['post']} 后处理还没在实机上验证过：首件空运行、单段试切确认"})


def _channel_fixed(raw, twin, ctx, stock):
    """时间线里不动的东西（机床坐标）：通道 1 会碰到的（副主轴停在退回位置的部件、副主轴上的工件），
    通道 2 会碰到的（主主轴一侧的部件、主主轴上的棒料）"""
    import numpy as np

    from analysis.cam import collide as CL

    ax = MM.sub_spindle(MM.main_model(raw))["axis_def"]
    off = np.eye(4)
    off[:3, 3] = np.asarray(ax["direction"], float) * float(twin["home"])
    sx = MM.sub_axes(raw)
    chax = {a for c in MM.channels(raw) for a in c["axes"]}
    fixed1, fixed2 = [], []
    for c in raw.get("components") or []:
        if c.get("attached_to") in chax:
            continue
        s_ = CL.shape(c)
        if s_ is None:
            continue
        if c.get("attached_to") in sx:
            fixed1.append((f"副主轴的{c.get('name', c['id'])}", s_.moved(off)))
        else:
            fixed2.append((f"主主轴一侧的{c.get('name', c['id'])}", s_))
    zwo, z0 = float(twin["zwo"]), float(twin["z0"])
    fixed1.append(("副主轴上的工件", CL.Cylinder(np.array([0.0, 0.0, z0]), np.array([0.0, 0.0, z0 + ctx["total"]]),
                                              max(d for _t, d in ctx["prof"]) / 2.0)))
    fixed2.append(("主主轴上的棒料", CL.Cylinder(np.array([0.0, 0.0, zwo + stock["z_left"]]), np.array([0.0, 0.0, zwo + stock["z_right"]]),
                                              stock["d"] / 2.0)))
    return fixed1, fixed2


def _channels_finish(setup, mach, mach2, twin, ctx, progs_in, outs, parsed_lr):
    """双主轴两个刀架（ADR-0106 C4c-2）：时间线查两个刀架同时干时的碰撞、算节拍；两条程序，各自回读与各自的仿真刀路一致才出"""
    import numpy as np

    from analysis.cam import channels as CH

    (pr, pl), (r, lf), (par_r, par_l) = progs_in, outs, parsed_lr
    r["twin"] = {k: twin[k] for k in ("axis", "d", "grip_len", "grip", "approach", "home", "z0")}
    lf["twin_of"] = r["number"]
    r["channel"], lf["channel"] = 1, 2
    lf["release"] = None
    raw = M.model(mach["id"])
    cfg = setup.get("machine_sim") or {}
    part_n = next((op["tool"]["n"] for op in pr["ops"] if op.get("part")), None)
    zwo, z0 = float(twin["zwo"]), float(twin["z0"])

    def tip1(x, z):
        return np.array([x / 2.0, 0.0, z + zwo])

    def tip2(x, z):                       # 背面程序是调头坐标：机床 Z = z0 − z′；下刀架在 −X 一侧
        return np.array([-x / 2.0, 0.0, z0 - z])

    mv_r = [m_ for m_ in par_r["moves"] if m_["tool"] != part_n]
    t1 = CH.track(mv_r, mach, tip1)
    tp = CH.track([m_ for m_ in par_r["moves"] if m_["tool"] == part_n], mach, tip1)
    t2 = CH.track(par_l["moves"], mach2, tip2)
    ax = MM.sub_spindle(MM.main_model(raw))["axis_def"]
    rb = float(ax["rapid"])
    tb = 60.0 * (abs(twin["approach"] - twin["home"]) / rb + abs(twin["grip"] - twin["approach"]) / twin["f"]
                 + abs(twin["grip"] - twin["home"]) / rb)
    from analysis.cam import dynamics as DY

    sub_t = {k: DY.sub_spindle_time(raw, k) for k in CH.SUB_KEYS}
    r["channels"] = CH.report(t1, tp, tb, t2, sub_t)
    cyc = r["channels"]["cycle_s"]
    for k in CH.SUB_KEYS:                             # ADR-0161 F1：副主轴没写的时间不估，节拍标下限
        if sub_t[k] is not None:
            continue
        text = (f"未知：副主轴没写夹紧时间（clamp_s），节拍没计入这一项，循环节拍 {cyc:g} s 是下限，不是实际节拍" if k == "clamp_s" else
                f"未知：副主轴没写同步时间（sync_s），节拍没计入这一项，循环节拍 {cyc:g} s 是下限，不是实际节拍" if k == "sync_s" else
                f"未知：副主轴没写送料时间（bar_feed_s），节拍没计入这一项，循环节拍 {cyc:g} s 是下限，不是实际节拍")
        r["checks"].append({"line": None, "level": "unknown", "text": text})
    found: list = []
    if cfg:
        fixed1, fixed2 = _channel_fixed(raw, twin, ctx, r["replay_in"]["stock"])
        asm1 = CH.assembly(raw, 1, cfg, {"moves": mv_r, "tools": []})
        asm2 = CH.assembly(raw, 2, cfg, par_l)
        found = CH.clashes(t1, t2, asm1, asm2, fixed1, fixed2, float(cfg.get("clearance_mm", 1.0)))
        r["checks"] += found
        if found and r.get("machine_sim"):
            r["machine_sim"]["status"] = "error"
    ctl = setup.get("post")
    if not ctl:
        return
    r["release"] = None
    if any(c["level"] == "error" and "back_tools" in c["text"] for c in lf["checks"]):
        r["checks"].append({"line": None, "level": "error", "text": "正式程序没有输出：背面加工的刀没换成下刀架上的刀（back_tools）"})
        return
    st = [o.get("machine_sim") or {} for o in (r, lf)]
    sim_res = None if not all(st) else {"status": "error" if any(x["status"] == "error" for x in st) else
                                        ("unknown" if any(x["status"] == "unknown" for x in st) else "pass"),
                                        "fingerprint": "+".join(x["fingerprint"] for x in st)}
    try:
        rels = postproc.render_channels(pr, pl, twin, mach, mach2, ctl, sim_res)
        g2 = _mirror_z(_sub_side_gcode(setup, mach2, twin, pl, lf, lower=True))     # 下刀架的动力刀按同一换算（ADR-0193）
        for rel, g, m_, what in ((rels[0], r["gcode"], mach, "通道 1"), (rels[1], g2, mach2, "通道 2")):
            back = [x for x in sim.parse(postproc.to_fanuc(postproc.strip_swiss(postproc.strip_waits(rel["text"], ctl)), ctl, True,
                                                     noses={**postproc.noses_of(pr), **postproc.noses_of(pl)}), m_)["moves"] if not x.get("home")]
            want = [x for x in sim.parse(g, m_)["moves"] if not x.get("home")]
            if len(back) != len(want) or any(x["t"] != y["t"] or max(abs(u - v) for u, v in zip(x["b"], y["b"], strict=True)) >= 1e-3
                                              for x, y in zip(back, want, strict=True)):
                raise postproc.ReleaseError(f"{what}的程序回读后与仿真刀路不一致，不输出")
        r["twin"]["readback"] = "ok"
    except postproc.ReleaseError as exc:
        r["checks"].append({"line": None, "level": "error", "text": f"正式程序没有输出：{exc}"})
        return
    r["release"], lf["release"] = rels
    if not rels[0]["verified"]:
        r["checks"].append({"line": None, "level": "warn", "text": f"{rels[0]['post']} 后处理还没在实机上验证过：首件空运行、单段试切确认"})


SWISS_OD_KINDS = ("turn", "groove", "thread")


def swiss_feed_op(setup, prog, stock_d, e, w) -> dict:
    """走心机送料段（ADR-0257 第 3 条）：切断刀回到切断位置 Z、X = 毛坯直径一半（作业 swiss.stop_x_mm 可改）当挡块，
    主夹头松开，主轴箱后退到 Z = 端面余量 + 切断刀宽，夹紧，X 退到切断后的退刀位置"""
    part = next(op for op in prog["ops"] if op.get("part"))
    rap = [m for m in part["moves"] if m["t"] == "rapid"]
    sx = (setup.get("swiss") or {}).get("stop_x_mm")
    if sx is not None and (isinstance(sx, bool) or not isinstance(sx, (int, float)) or not 0 <= float(sx) < float(stock_d)):
        raise SetupError(f"swiss.stop_x_mm（切断刀当挡块的 X，直径）要在 0 ~ 毛坯直径 Ø{stock_d:g} 之间：{sx!r}")
    return {"swiss": "feed", "x_stop": float(stock_d) / 2 if sx is None else float(sx), "z_part": float(rap[0]["z"]),
            "z_back": float(e) + float(w), "x_out": float(rap[-1]["x"]), "tool_n": part["tool"]["n"]}


def swiss_checks(sw: dict, parsed: dict, tools_sim: dict, stock_d: float, feed: dict | None, titles: dict, home=None) -> list[dict]:
    """走心机（ADR-0257 第 3 条）：① 主轴箱行程 = 刀相对工件的 Z 范围（含送料段终点），超过 z_stroke_mm 报错误；
    ② 有导套：车过的外圆（外圆刀、切槽刀、外螺纹刀的进给段，直径小于毛坯、Z < 0）退回导套里——刀回到 Z > 车过的最左 Z + gb_gap_mm——
    每把刀报一条提示，写最多退进去多少 mm"""
    out = []
    def at_home(m):                              # 回换刀点（排刀换刀，主轴箱不为它走 Z）
        return home is not None and abs(m["b"][0] - float(home[0])) < 1e-6 and abs(m["b"][2] - float(home[1])) < 1e-6
    mv = [m for m in parsed["moves"] if not m.get("home") and not at_home(m)]
    if not mv:
        return out
    zs = [m["b"][2] for m in mv]                 # 终点：第一段的起点是换刀点（排刀换刀不走 Z）
    hi, lo = max(zs), min(zs)
    if feed is not None:
        hi = max(hi, feed["z_back"])
    need, stroke = hi - lo, float(sw["z_stroke_mm"])
    if need > stroke + 1e-6:
        out.append({"line": None, "level": "error",
                    "text": f"走心机主轴箱行程不够：这件要走 {need:.3f} mm（Z{lo:.3f} ~ Z{hi:.3f}，含送料），机床 swiss.z_stroke_mm 只有 {stroke:g} mm；"
                            "要中途换夹（副主轴夹住、主轴箱后拉再夹紧），问渠还没做（ADR-0257），改短零件或分两段做"})
    if sw.get("guide_bushing"):
        gap = float(sw["gb_gap_mm"])
        part_n = feed["tool_n"] if feed else None
        zmin, worst = None, {}
        for m in mv:
            n = m["tool"]
            if zmin is not None:
                d = m["b"][2] - gap - zmin
                if d > 0.01:
                    worst[n] = max(worst.get(n, 0.0), d)
            kind = (tools_sim.get(n) or {}).get("kind")
            if m["t"] != "rapid" and kind in SWISS_OD_KINDS and n != part_n and min(m["a"][0], m["b"][0]) < stock_d - 1e-6:
                z_cut = min(m["a"][2], m["b"][2])
                if z_cut < -1e-6:
                    zmin = z_cut if zmin is None else min(zmin, z_cut)
        for n, d in worst.items():
            out.append({"line": None, "level": "warn",
                        "text": f"导套：T{n}（{titles.get(n, '')}）把车过的外圆退回导套里最多 {d:.2f} mm（刀尖到导套 {gap:g} mm）："
                                "外圆失去导向、刮伤，切屑带进导套；一刀车到尺寸、分段车或改无导套模式（ADR-0257）"})
    return out


def _turn(setup, mach):
    """setup 可另给 ops：{"right" | "left": [{"kind", "i"?, "cut": {...}}, ...]}——按给的顺序和参数出这次装夹的工序（加工树里的工序，ADR-0106 Q1）；
    不给时按缺省顺序，参数取 setup 的 cut 与各项自带的 cut"""
    ctx = turn_context(setup, mach)
    stock_d, e, total = ctx["stock_d"], ctx["e"], ctx["total"]
    given = setup.get("ops") or {}
    progs = []
    twin, twin_progs, twin_parsed, mach2 = None, [], [], None
    sub = MM.sub_spindle(mach["model"])
    if sub and setup.get("parting") and len(ctx["sides"]) == 2:     # 双主轴：副主轴接料、背面加工（ADR-0106 C4b）
        twin = twin_grip(ctx, mach, setup)
        ctx["sides"][1]["title"] = "左端（副主轴背面加工）"
        chs = MM.channels(M.model(mach["id"]))
        if (setup.get("live_ops") or {}).get("left"):     # 副主轴一侧（背面）的动力刀工序（ADR-0151）：C 角按副主轴 C 轴的方向换算
            twin["sub_c_sign"] = sub_c_sign(M.model(mach["id"]))
        ph = (setup.get("sub_spindle") or {}).get("phase_deg")
        if ph is not None:                        # 交接相位差（ADR-0188，书 24 章⑥）：同一工件朝向下副主轴 C 比同相位交接时多 ph
            if not isinstance(ph, (int, float)) or isinstance(ph, bool) or not -360.0 < float(ph) < 360.0:
                raise SetupError(f"sub_spindle.phase_deg 要是 −360 ~ 360 之间的角度：{ph!r}")
            twin["phase_deg"] = float(ph)
        if chs:                                   # 两个刀架（ADR-0106 C4c）：背面由干副主轴的那个通道做
            c_sub = next((c["id"] for c in chs if c["spindle"] == "sub"), None)
            if c_sub is None or not any(c["spindle"] == "main" for c in chs):
                raise SetupError("双主轴两个刀架：机床文件 channels 里要有一个干主主轴（main）、一个干副主轴（sub）的通道")
            mach2 = MM.legacy_view(_raw(mach, c_sub))
            if (setup.get("live_ops") or {}).get("left"):
                twin["lower_y_sign"] = lower_y_sign(M.model(mach["id"]), c_sub)     # 下刀架 Y 轴朝向（ADR-0197）
            ctx["sides"][1]["title"] = f"左端（副主轴背面加工，通道 {c_sub}）"
            ctx["sides"][0]["title"] = "右端（主主轴，通道 1）"
    mach0 = mach
    sw = MM.swiss(mach["model"])
    if sw and not setup.get("parting"):
        raise SetupError("走心机（机床 swiss，ADR-0257）要切断（作业写 parting）：送料段以切断刀为挡块")
    for sc in ctx["sides"]:
        side, k, tgt, reach, title = sc["side"], sc["k"], sc["tgt"], sc["reach"], sc["title"]
        mach = mach2 if (mach2 is not None and side == "left") else mach0      # 两个刀架：背面按通道 2 的刀架算
        specs = given.get(side) if side in given else turn_op_specs(sc)
        cyc = bool(setup.get("cycles")) and not (twin and side == "left")      # 副主轴一侧 Z 反向，不用固定循环
        pno, psrc = program_number(setup, k, 1001 + k)
        prog = {"number": pno, "number_src": psrc, "title": f"{setup.get('item') or '阶梯轴'} 车削 {title}", "cycles": cyc,
                "header": {"item": setup.get("item"), "stock": f"Ø{stock_d:g} 棒料" if setup.get("parting") else f"Ø{stock_d:g}×{total + 2 * e:g}"}, "ops": []}
        tools_sim: dict = {}
        sync_info: list = []
        tg = {"outer": tgt, "grooves": [], "threads": []}
        cuts = {}
        built: list = []
        noses = nose_radii(setup)

        def cut_of(spec, sc=sc, noses=noses):
            c = _cut(spec.get("cut"), turn_default_cut(setup, sc, spec)) if spec.get("cut") else turn_default_cut(setup, sc, spec)
            n_tool = {"rough": 1, "finish": 2, "bore": 6}.get(spec["kind"])
            if n_tool in noses and "nose_r" not in c:
                c = {**c, "nose_r": noses[n_tool]}
            return c

        fin = next((cut_of(sp) for sp in specs if sp["kind"] == "finish"), None)
        pre = turn_profile_checks(sc, specs, cut_of, cyc)
        cyc_outer = cyc and P.profile_type(tgt) == 1           # 二型轮廓不出 G71 / G70（书 6 章①）
        c95 = cyc_outer and _siemens_turn_cycles(setup)          # 西门子：粗、精车出 CYCLE95（ADR-0190）
        for spec in specs:
            c = cut_of(spec)
            if c.get("comp") == "wear" and (twin or MM.b_axis(mach["model"]) is not None):
                raise SetupError("磨损模式刀补（ADR-0227）：双主轴（副主轴一侧 Z 反向）、B 轴车削（程序是 B 轴回转中心）还没做，"
                                 "精车、镗孔改用电脑补偿（去掉 comp）")
            wear_fin = spec["kind"] == "finish" and c.get("comp") == "wear"   # 磨损模式的精车不出 G70 / CYCLE95（ADR-0227 第 3 条）
            if (cyc_outer or spec["kind"] == "thread") and cyc and spec["kind"] in ("rough", "finish", "thread") and not wear_fin:
                c = {**c, "cycles": True}
                if spec["kind"] == "rough":
                    c["finish_nose"] = (fin or c).get("nose_r", 0.0)
                    c["finish_f"] = (fin or c)["f"]
                if c95 and spec["kind"] in ("rough", "finish"):
                    c["cycle95"] = True
            b = turn_build_op(ctx, sc, spec, c)
            if twin and side == "left" and b["op"]["spindle"].get("max_rpm") is not None:   # 副主轴的最高转速
                b["op"]["spindle"] = {**b["op"]["spindle"], "max_rpm": min(float(b["op"]["spindle"]["max_rpm"]), float(sub["max_rpm"]))}
            prog["ops"].append(b["op"])
            if spec["kind"] == "thread":                  # ADR-0161 A7：车螺纹同步检查要转速和引入长
                tv_ = sc["threads"][spec["i"]]
                sync_info.append({"tv": tv_, "rpm": float(b["op"]["spindle"]["rpm"]), "side": side,
                                  "run_in": max(2 * tv_.get("starts", 1) * tv_["pitch"], _heights(c)["clear"])})
            tools_sim.update(b["tools"])
            built.append((spec, c, b["op"]))
            for key, v in b["target"].items():
                tg[key] = (tg.get(key) or []) + v if isinstance(v, list) and key != "inner" else v
            cuts[spec["kind"]] = c
        if twin and side == "right":                    # 切断时副主轴夹着工件：切断刀先在换刀点 X 上沿 Z 走过去再下刀，切完先退到换刀点 X（ADR-0106 C4b-2）
            hx_ = float((mach.get("home") or mach["model"].get("lathe_home_mm"))[0])
            for op in prog["ops"]:
                if op.get("part"):
                    if op["spindle"].get("max_rpm") is not None:     # 同步切断：两个主轴一起转，限速取主、副主轴最高转速小的那个（书 24 章②）
                        op["spindle"] = {**op["spindle"], "max_rpm": min(float(op["spindle"]["max_rpm"]), float(sub["max_rpm"]))}
                    mv = op["moves"]
                    i0 = next(i for i, m_ in enumerate(mv) if m_["t"] == "rapid")
                    last = next(m_ for m_ in reversed(mv) if m_["t"] in ("rapid", "feed"))
                    op["moves"] = [*mv[:i0], {"t": "rapid", "x": hx_, "z": mv[i0]["z"]}, *mv[i0:], {"t": "rapid", "x": hx_, "z": last["z"]}]
        back_missing, nmap = [], {}
        live = (setup.get("live_ops") or {}).get(side) or []
        if twin and side == "left":                     # 背面工序换成朝副主轴的刀（ADR-0106 C4b-2）；动力刀也一样（ADR-0151）
            bt = {int(k): int(v) for k, v in (setup.get("back_tools") or {}).items()}
            back_missing = sorted({op["tool"]["n"] for op in [*prog["ops"], *live]} - set(bt))
            if not back_missing and live:
                live = [{**op, "tool": {**op["tool"], "n": bt[int(op["tool"]["n"])], "offset": bt[int(op["tool"]["n"])]}} for op in live]
            if not back_missing:
                for op in prog["ops"]:
                    n0 = op["tool"]["n"]
                    op["tool"] = {**op["tool"], "n": bt[n0], "offset": bt[n0]}
                tools_sim = {bt.get(n0, n0): v for n0, v in tools_sim.items()}
                nmap = bt
        elif tool_numbers(setup):                       # 工序里改过的刀号（ADR-0321）：内部按固定刀号算完，出程序换成工序的刀号
            tn = tool_numbers(setup)
            for op in prog["ops"]:
                n0 = op["tool"]["n"]
                if n0 in tn:
                    op["tool"] = {**op["tool"], "n": tn[n0], "offset": tn[n0]}
            tools_sim = {tn.get(n0, n0): v for n0, v in tools_sim.items()}
            nmap = tn
        setup_b = setup
        if MM.b_axis(mach["model"]) is not None:          # B 轴车铣中心（ADR-0106 C4a）
            prog, mach, bdeg = _b_turn(setup, mach, prog, sc)
            fb = bdeg.pop("face", {})
            setup_b = {**setup, "turn_b_deg": {str(n): v for n, v in bdeg.items()},
                       **({"turn_b_face_deg": {str(n): v for n, v in fb.items()}} if fb else {})}
        for n_, tr in trail_angles(setup_b).items():      # 外圆刀的副偏角：仿真里刀尖右边的刀体按它抬起来（ADR-0106 C4a）
            n_ = nmap.get(n_, n_)
            if n_ in tools_sim and tools_sim[n_].get("kind") == "turn" and not tools_sim[n_].get("prime"):   # 反向纵车按 kappa_deg（ADR-0255）
                tools_sim[n_] = {**tools_sim[n_], "trail_deg": tr}
        part_w = float((sc.get("parting") or {}).get("tool_w") or 0.0)
        slen = _bar_len(setup, total, e) if part_w else total + e   # 棒料切断：卡爪、卡盘按棒料伸出的长度放
        stock = {"d": stock_d, "z_right": e, "z_left": -(total + e + (part_w + 10.0 if part_w else 0.0))}
        if sc.get("stock"):                        # 铸锻件毛坯（ADR-0239）：仿真按毛坯外形
            stock["profile"] = sc["stock"]
        # 精车（没有精车就粗车）、镗刀的刀尖圆弧：轴肩根部、内孔台阶根部车出来是 R rε 的圆角，按“做得到的轮廓”比
        tg["nose_outer"] = (tools_sim.get(nmap.get(2, 2)) or tools_sim.get(nmap.get(1, 1)) or {}).get("nose_r", 0.0)
        tg["nose_inner"] = (tools_sim.get(nmap.get(6, 6)) or {}).get("nose_r", 0.0)
        g = _sim_gcode(prog, mach, setup)
        parsed = sim.parse(g, mach, wear_comp=post.wear_comp(prog))
        checks = sim.machine_checks(parsed, mach) + feed_limit_unknowns(parsed, mach) + pre + wear_notes(prog, setup, lathe=True)
        tm = sim.timing(parsed, mach)
        ct = _compare_tol(setup)
        s = sim.simulate_turn(parsed, stock, tools_sim, target=tg, **({"h": min(0.02, ct / 2), "tol": ct} if ct else {}))   # ADR-0188：网格不超过公差的一半
        checks += s["issues"] + accuracy_note(mach, ct)
        if s.get("fillet_groove"):
            checks.append({"line": None, "level": "warn",
                           "text": f"槽底两角车出来是 R{s['fillet_groove']:g} 的圆角（切槽刀片圆角）；图纸要清角就换圆角小的刀片"})
        for side_name, rr in (("轴肩根部", s.get("fillet_outer")), ("内孔台阶根部", s.get("fillet_inner"))):
            if rr:
                checks.append({"line": None, "level": "warn",
                               "text": f"{side_name}车出来是 R{rr:g} 的圆角（刀尖圆弧）；图纸要清角就要加退刀槽或换小圆弧刀片"})
        checks += thread_insert_checks(setup, sc["threads"])
        checks += thread_sync_checks(mach, sync_info)
        checks += inner_tool_checks(setup, sc)
        checks += groove_holder_checks(setup, sc, stock_d)
        checks += insert_angle_checks(setup_b, sc, face=ctx["e"] > 1e-3)
        if s.get("under_mm", 0) > 0.05:
            checks.append({"line": None, "level": "error", "text": f"残留：最多 {s['under_mm']:.3f} mm（半径），Z{s['under_z'][0]:.2f} ~ Z{s['under_z'][1]:.2f}"})
        if s.get("face_left", 0) > 0.01:
            checks.append({"line": None, "level": "error", "text": "端面没车干净"})
        ap = {t: max((m.get("ap", 0.0) for m in parsed["moves"] if m["tool"] == nmap.get(t, t)), default=0.0) for t in (1, 2)}
        items, skipped = turn_power_items(setup, ctx, sc, built, ap)
        pw, pdet = power.check(setup.get("kienzle"), mach, items, skipped)
        checks += pw
        ck_checks, ck_detail = _chuck_clamp(setup, mach, ctx, sc, prog, [it for it in items if it[0] in ("粗车", "精车")],
                                            twin and side == "left")
        checks += ck_checks
        feed = None
        if sw and side == "right":                # 走心机（ADR-0257）：送料段、主轴箱行程、导套回退
            feed = swiss_feed_op(setup, prog, stock_d, e, part_w)
            checks += swiss_checks(sw, parsed, tools_sim, stock_d, feed, {op["tool"]["n"]: op.get("title", "") for op in prog["ops"]},
                                   home=mach.get("home") or mach["model"].get("lathe_home_mm"))
            checks.append({"line": None, "level": "warn",
                           "text": f"走心机送料段（切断后 T{feed['tool_n']} 在 X{feed['x_stop']:g} Z{feed['z_part']:g} 当挡块、主夹头松开、主轴箱后退到 "
                                   f"Z{feed['z_back']:g}、夹紧）不进材料仿真、不计节拍；每件用料 = 零件 {total:g} + 切断刀宽 {part_w:g} + 端面余量 {e:g} mm；"
                                   "首件确认送料机推力、挡块位置（ADR-0257）"})
            if live and not twin:
                checks.append({"line": None, "level": "warn",
                               "text": "走心机带动力刀工序（单主轴）：送料段还没接进车铣程序（ADR-0257），正式程序里没有送料，要手动加"})
                feed = None
            elif feed:
                prog["ops"].append(feed)
        out = {"title": title, "side": side, "number": prog["number"], "gcode": g, "time": tm, "checks": checks,
               "sim": {"dev_min_mm": round(s.get("dev_min", 0.0), 4), "dev_max_mm": round(s.get("dev_max", 0.0), 4),
                       "under_mm": round(s.get("under_mm", 0.0), 4), "ap_max_mm": {"rough": round(ap[1], 3), "finish": round(ap[2], 3)},
                       "reach_mm": reach,
                       **({"inner_dev_min_mm": round(s["inner_dev_min"], 4), "inner_dev_max_mm": round(s["inner_dev_max"], 4)}
                          if "inner_dev_min" in s else {})},
               "power": pdet, "target": [[float(z), float(d)] for z, d in tgt],
               **({"chuck_check": ck_detail} if ck_detail else {}),
               "replay_in": {"kind": "turn", "stock": stock, "tools": {str(k): v for k, v in tools_sim.items()},
                             "target": _jsonable(tg)}}
        if setup_b is not setup:
            out["turn_b_deg"] = setup_b["turn_b_deg"]
            if setup_b.get("turn_b_face_deg"):
                out["turn_b_face_deg"] = setup_b["turn_b_face_deg"]
        clamp: dict = {}
        if live and twin and side == "left":     # 副主轴一侧（背面）的动力刀（ADR-0151）：整段在 Z 镜像的机床上按调头坐标算，正式程序合成后出
            if back_missing:
                miss = "、".join(f"T{n}" for n in back_missing)
                checks.append({"line": None, "level": "error",
                               "text": f"背面加工要用刀片朝副主轴的刀：设置里写 back_tools（原刀号对应朝副主轴的刀号），缺 {miss}（ADR-0106 C4b-2）"})
            else:
                mb, sb = _twin_back_machine(setup, mach, twin, mach["model"].get("channel", 1))
                _live_join(setup, mb, prog, live, stock, tools_sim, {**sb, "post": None}, out)
                out["checks"].append(_phase_note(setup, twin))
                if mach["model"].get("channel", 1) != 1:
                    out["checks"].append({"line": None, "level": "warn",
                                          "text": "背面由下刀架做（ADR-0193）：下刀架在 −X 一侧，C 角在副主轴坐标上再加了 180°，首件同样核对相对角度"})
                    if any("index" in (op.get("interp") or {}) for op in live if isinstance(op.get("interp"), dict)):
                        out["checks"].append({"line": None, "level": "warn",
                                              "text": "下刀架分度 + Y 轴铣（ADR-0197）：Y 按机床文件里下刀架 Y 轴的朝向换算，首件空运行核对 Y 向偏置的方向"})
                if (postproc.posts().get(setup.get("post") or "") or {}).get("family") == "siemens":
                    out["checks"].append({"line": None, "level": "warn",
                                          "text": "西门子背面用后处理配置 twin.sub_trafo 写的第 n 组 TRANSMIT / TRACYL（ADR-0192）：首件确认这一组配的是副主轴的 C 轴"})
            twin_progs.append({**prog, "ops": _with_live(prog["ops"], live)})
            twin_parsed.append(parsed)
        elif live:                               # 车铣中心：车削之后接动力刀工序，整段按车铣算（ADR-0106 C2b 界面）
            cs = _with_chuck(setup, slen, reach, checks, stock_d, clamp, mach, d_grip=_grip_d(setup, ctx, sc), side=sc["side"])
            if twin:                             # 双主轴（ADR-0106 F4）：右端连铣削一起仿真，正式程序在接料后合成一个，这里不单独出
                cs = {**cs, "post": None}
            _live_join(setup, mach, prog, live, stock, tools_sim, cs, out)
            if twin:
                _twin_transfer_checks(setup, mach, twin, prog, parsed, _with_chuck(setup, slen, reach, [], stock_d, None, mach), out)
                twin_progs.append({**prog, "ops": _with_live(prog["ops"], live)})
                twin_parsed.append(parsed)
        else:
            if twin and side == "left":
                if back_missing:
                    miss = "、".join(f"T{n}" for n in back_missing)
                    checks.append({"line": None, "level": "error",
                                   "text": f"背面加工要用刀片朝副主轴的刀：设置里写 back_tools（原刀号对应朝副主轴的刀号），缺 {miss}（ADR-0106 C4b-2）"})
                else:
                    mb, sb = _twin_back_machine(setup, mach, twin, mach["model"].get("channel", 1))
                    _msim(sb, mb, parsed, g, stock, [], out, withhold=True)
            else:
                _msim(_with_chuck(setup, slen, reach, checks, stock_d, clamp, mach, d_grip=_grip_d(setup, ctx, sc), side=sc["side"]), mach, parsed, g, stock, [], out, withhold=True)
            if twin and side == "right":
                _twin_transfer_checks(setup, mach, twin, prog, parsed, _with_chuck(setup, slen, reach, [], stock_d, None, mach), out)
            if twin:
                twin_progs.append(prog)
                twin_parsed.append(parsed)
            else:
                _release(setup, mach, prog, out)
        if clamp:
            out["clamp"] = clamp
        progs.append(out)
    mach = mach0
    if twin and mach2 is not None:
        _channels_finish(setup, mach, mach2, twin, ctx, twin_progs, progs, twin_parsed)
    elif twin:
        _twin_finish(setup, mach, twin, twin_progs, progs)
    return progs, {"profile": [[float(t), float(d)] for t, d in ctx["prof"]], "stock_d_mm": stock_d, "length_mm": total}


# ---------------------------------------------------------------- 铣削
def _sdf_rrect(X, Y, rect, r):
    import numpy as np

    x0, y0, x1, y1 = rect
    cx, cy, hw, hh = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    r = max(0.0, min(r, hw, hh))
    qx, qy = np.abs(X - cx) - (hw - r), np.abs(Y - cy) - (hh - r)
    return np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r


def _sdf_seg(X, Y, a, b, r):
    import numpy as np

    ax, ay = a
    bx, by = b
    vx, vy = bx - ax, by - ay
    t = np.clip(((X - ax) * vx + (Y - ay) * vy) / max(vx * vx + vy * vy, 1e-12), 0, 1)
    return np.hypot(X - (ax + t * vx), Y - (ay + t * vy)) - r


def _hole_bottom(n, f, d, depth, through, stock, out):
    """铣削孔的钻尖 Z（ADR-0174）→ (z, 注释口径 ref, 毛坯高, 破出量, 顶角 σ 或 None)；全径深 / 通孔要钻尖长度而顶角没写时 z 为 None
    （不出程序），未知项与缺省提示追加到 out"""
    tip = f.get("tip_angle_deg")
    tip = float(tip) if tip else None
    L = P.drill_tip_len(d, tip) if tip else None
    ref = f.get("depth_ref")
    no_tip = {"line": None, "level": "unknown",
              "text": f"钻孔 Ø{d:g}（第 {n} 项）：刀具没写顶角，钻尖长度算不出，孔没出程序；在刀具库或特征里写 tip_angle_deg"}
    if through:
        h = (stock or {}).get("height")
        if not h:
            raise SetupError(f"第 {n} 项是通孔：要写毛坯高 stock.height，才算得出钻到哪")
        if L is None:
            out.append(no_tip)
            return None, None, None, None, None
        bt = f.get("breakthrough_mm")
        if bt is None:
            bt = 1.0
            out.append({"line": None, "level": "unknown",
                        "text": f"钻孔 Ø{d:g}（第 {n} 项）：通孔破出量没写，按缺省教学示意值 1 mm，请按垫铁与夹具改 breakthrough_mm"})
        return -(float(h) + float(bt) + L), "through", float(h), float(bt), tip
    if ref == "full":
        if L is None:
            out.append(no_tip)
            return None, None, None, None, None
        return -(depth + L), "full", None, None, tip
    if ref == "tip":
        return -depth, "tip", None, None, tip
    if ref is not None:
        raise SetupError(f"第 {n} 项孔深口径 depth_ref 只能是 full 或 tip")
    if L is not None:
        txt = f"钻孔 Ø{d:g}（第 {n} 项）：孔深口径没写：按钻尖深出程序，盲孔全径段比 depth 浅 L = {L:.2f} mm；照图纸填的请写 depth_ref: full"
    else:
        txt = f"钻孔 Ø{d:g}（第 {n} 项）：孔深口径没写：按钻尖深出程序，盲孔全径段比 depth 浅一个钻尖长度（刀具没写顶角，算不出）；照图纸填的请写 depth_ref: full"
    out.append({"line": None, "level": "unknown", "text": txt})
    return -depth, "unset", None, None, tip


def _mill_target(features, tools=None):
    """铣削目标高度。孔按出程序时的钻尖算（ADR-0174）：有顶角的是钻尖锥，通孔里面不比对；没出程序的孔（tools 里没有）不算"""
    import numpy as np

    def target(X, Y):
        T = np.zeros_like(X)
        band = np.zeros(X.shape, bool)
        for n, f in enumerate(features, 1):
            if f["type"] == "holes" and tools is not None:
                tl = tools.get(n)
                if tl is None:
                    continue
                R = f["d"] / 2
                rho = np.min([np.hypot(X - x, Y - y) for x, y in f["points"]], axis=0)
                inside = rho - R < -0.05
                if f.get("through"):
                    T = np.where(inside, np.nan, T)
                    band |= np.abs(rho - R) <= 0.05
                    continue
                zb = tl["z_bottom"]
                tz = zb + rho / math.tan(math.radians(tl["tip_angle"] / 2)) if tl.get("tip_angle") else np.full_like(X, zb)
                T = np.where(inside, np.minimum(T, tz), T)
                band |= np.abs(rho - R) <= 0.05
                continue
            if f["type"] == "contour":
                sd = -_sdf_rrect(X, Y, f["rect"], f.get("corner_r", 0))  # 外面是要铣掉的
            elif f["type"] == "pocket":
                sd = _sdf_rrect(X, Y, f["rect"], f.get("corner_r", 0))
            elif f["type"] == "slot":
                sd = _sdf_seg(X, Y, f["a"], f["b"], f["width"] / 2)
            else:
                sd = np.min([np.hypot(X - x, Y - y) - f["d"] / 2 for x, y in f["points"]], axis=0)
            T = np.where(sd < -0.05, np.minimum(T, -f["depth"]), T)
            band |= np.abs(sd) <= 0.05
        T[band] = np.nan
        return T

    return target


def flip_notes(setup) -> list[dict]:
    """翻面作业（ADR-0333）：毛坯是按“第一次装夹已铣完零件底面以上的料”推出来的，没铣到的料看不到——逐条确认；
    毛坯取上一作业的加工结果（ADR-0336）：写明重建精度——逐条确认"""
    sf = setup.get("stock_from")
    if sf:                                         # 毛坯取上一作业的加工结果（ADR-0336）：不再按“已铣完”推算
        return [{"line": None, "level": "unknown",
                 "text": f"毛坯取作业（{sf.get('job', '')}）的加工结果，按回放网格重建（格距 {float(sf.get('h', 0)):.2f} mm，尖角圆掉约半格，"
                         "简化误差 0.05 mm）；上一作业改了要重新建这个作业的毛坯（ADR-0336）"}]
    src = setup.get("flip_of")
    if not src:
        return []
    return [{"line": None, "level": "unknown",
             "text": f"翻面装夹：毛坯按第一次装夹（{src}）已把零件底面以上的料全部铣到零件算；没铣到的地方（侧壁倒扣、孔底、清不到的角）"
                     "翻面后仍有料，这里的仿真看不到——核对第一次装夹的回放没有残留（ADR-0333）"}]


# ---------------------------------------------------------------- 多工位（ADR-0206，对标清单 A12）
STATION_MAX = 6                                       # G54–G59；扩展工件坐标（G54.1 P、G154 P、G505 以后）另做


def stations(setup) -> dict | None:
    """多工位设置 stations = {count, start, order, pitch_mm | offsets_mm} → {"codes": [54…], "order", "offsets"}；
    没写、或只有一个工位且用 G54 → None（程序与原来逐字相同）"""
    st = setup.get("stations")
    if not st:
        return None
    if not isinstance(st, dict):
        raise SetupError("stations 要写成 {count, start, order, pitch_mm}（ADR-0206）")
    try:
        count, start = int(st.get("count", 1)), int(st.get("start", 1))
    except (TypeError, ValueError) as exc:
        raise SetupError(f"stations.count、start 要是整数：{st!r}") from exc
    order = st.get("order", "tool")
    if count < 1 or start < 1:
        raise SetupError(f"工位数 count、起始工位 start 都从 1 起（start 1 = G54）：count={count}、start={start}")
    if start + count - 1 > STATION_MAX:
        raise SetupError(f"多工位最多用到 G59（第 {STATION_MAX} 个工件坐标）：start={start}、count={count} 用到了第 {start + count - 1} 个；"
                         "扩展工件坐标（FANUC G54.1 P、哈斯 G154 P、西门子 G507 以后）还没做（ADR-0206）")
    if order not in ("tool", "station"):
        raise SetupError(f"stations.order 要是 tool（按刀具：一把刀干完所有工位再换刀）或 station（按工位：一个工位干完再到下一个）：{order!r}")
    if count == 1 and start == 1:
        return None
    return {"codes": [53 + start + i for i in range(count)], "order": order,
            "pitch": st.get("pitch_mm"), "offsets": st.get("offsets_mm")}


def expand_stations(ops: list, info: dict | None) -> list:
    """工序按工位复制（ADR-0206）：每份记 wcs（54–59）；按刀具排时同一把刀连着干下一个工位（keep_tool：不换刀，
    回 Z 参考点后换工件坐标再下刀），上一份标 hold（工序末了不停主轴、不关冷却）。倾斜面、五轴联动的工序照常换刀"""
    if not info:
        return ops
    codes = info["codes"]
    pairs = [(op, c) for op in ops for c in codes] if info["order"] == "tool" else [(op, c) for c in codes for op in ops]
    out: list = []
    for op, c in pairs:
        o = {k: v for k, v in op.items() if k not in ("keep_tool", "hold", "_line")}
        o["wcs"] = c
        prev = out[-1] if out else None
        plain = not (op.get("frame") or op.get("simul5"))
        if prev is not None and plain and not (prev.get("frame") or prev.get("simul5")) and prev["tool"]["n"] == op["tool"]["n"] \
                and float(prev["spindle"]["rpm"]) == float(op["spindle"]["rpm"]):
            o["keep_tool"] = True
            prev["hold"] = True
        out.append(o)
    return out


def station_offsets(setup, info: dict | None) -> dict | None:
    """各工位的工件零点（整机仿真用，machine_sim 坐标）：{wcs: [x, y, z]}。第一个工位 = machine_sim.work_offset_mm（或 offsets_mm[0]）；
    其余按 pitch_mm 递增或 offsets_mm 逐个给。各工位 Z 要相同（工作台上一排虎钳，ADR-0206 第 4 条）"""
    ms = setup.get("machine_sim")
    if not info or not ms:
        return None
    n = len(info["codes"])
    if info.get("offsets") is not None:
        offs = info["offsets"]
        if not isinstance(offs, (list, tuple)) or len(offs) != n:
            raise SetupError(f"stations.offsets_mm 要给 {n} 个工位的工件零点 [x, y, z]")
    elif info.get("pitch") is not None:
        p = info["pitch"]
        if not isinstance(p, (list, tuple)) or len(p) != 3:
            raise SetupError(f"stations.pitch_mm 要是 [dx, dy, dz]：{p!r}")
        base = [float(v) for v in (ms.get("work_offset_mm") or [0.0, 0.0, 0.0])]
        offs = [[base[j] + i * float(p[j]) for j in range(3)] for i in range(n)]
    else:
        raise SetupError("多工位要写各工位的工件零点：stations.pitch_mm（相邻工位间距）或 offsets_mm（逐个），整机仿真按它查行程和碰撞（ADR-0206）")
    try:
        offs = [[float(v) for v in o] for o in offs]
    except (TypeError, ValueError) as exc:
        raise SetupError(f"工位的工件零点要是三个数：{offs!r}") from exc
    if any(len(o) != 3 or not all(math.isfinite(v) for v in o) for o in offs):
        raise SetupError(f"工位的工件零点要是三个有限数：{offs!r}")
    if any(abs(o[2] - offs[0][2]) > 1e-6 for o in offs):
        raise SetupError("各工位的工件零点 Z 要相同（工作台上的一排虎钳、夹具）；高度不同的（如立柱、多面夹具）还没做（ADR-0206）")
    box = (setup.get("stock") or {}).get("box")
    for i, a in enumerate(offs):
        for j in range(i + 1, len(offs)):
            b = offs[j]
            if math.dist(a, b) < 1e-6:
                raise SetupError("两个工位的工件零点重合：pitch_mm 或 offsets_mm 写错了")
            if box and len(box) == 4:                 # 毛坯在工作台上的投影不能重叠（零点间距小于毛坯尺寸）
                w, h = abs(float(box[2]) - float(box[0])), abs(float(box[3]) - float(box[1]))
                if abs(a[0] - b[0]) < w - 1e-6 and abs(a[1] - b[1]) < h - 1e-6:
                    raise SetupError(f"工位 G{info['codes'][i]} 与 G{info['codes'][j]} 的毛坯重叠：零点相距 X {abs(a[0] - b[0]):g}、"
                                     f"Y {abs(a[1] - b[1]):g} mm，毛坯 {w:g} × {h:g} mm")
    return {c: o for c, o in zip(info["codes"], offs, strict=True)}


def _station_setup(setup) -> tuple[dict, dict | None]:
    """多工位：machine_sim 补上各工位零点（station_offsets_mm），第一个工位的零点就是 work_offset_mm"""
    info = stations(setup)
    offs = station_offsets(setup, info)
    if offs:
        first = offs[info["codes"][0]]
        setup = {**setup, "machine_sim": {**setup["machine_sim"], "work_offset_mm": first,
                                          "station_offsets_mm": {str(k): v for k, v in offs.items()}}}
    return setup, info


def station_notes(info: dict | None, ops: list) -> list[dict]:
    if not info:
        return []
    codes = "、".join(f"G{c}" for c in info["codes"])
    keep = sum(1 for op in ops if op.get("keep_tool"))
    return [{"line": None, "level": "info",
             "text": f"多工位：{len(info['codes'])} 个工位（{codes}），{'按刀具' if info['order'] == 'tool' else '按工位'}排序，"
                     f"共 {len(ops)} 段工序、少换刀 {keep} 次；换工位不换刀时先回 Z 参考点再换工件坐标（ADR-0206）。"
                     "上机前逐个工位对刀、核对工件坐标"}]


def _mill(setup, mach):
    if mach["kind"] != "mill":
        raise SetupError(f"{mach['name']} 不是铣床 / 加工中心")
    stock = setup.get("stock") or {}
    if len(stock.get("box") or []) != 4:
        raise SetupError("铣削要给毛坯 stock.box = [x0, y0, x1, y1]")
    box = [float(v) for v in stock["box"]]
    feats = setup.get("features") or []
    if not feats:
        raise SetupError("没有要加工的特征")
    ops, tools, items = [], {}, []
    hole_checks = []                                  # 孔深口径（ADR-0174）的未知项与缺省提示
    feat_notes: list[dict] = []                       # 型腔行距封顶等提示（书 11 章③）
    for n, f in enumerate(feats, 1):
        kind = f.get("type")
        ring = {}                                     # 型腔：逐环接触角用的行距（书 36 章④）
        through = kind == "holes" and bool(f.get("through"))
        depth = float(f.get("depth", 0)) if not through else 0.0
        if depth <= 0 and not through:
            raise SetupError(f"第 {n} 项深度要大于 0")
        if kind == "holes":
            c = _cut(f.get("cut"), DEFAULT_CUT["drill"])
            d = float(f.get("tool_d") or f["d"])
            zb, ref, hh, bt, tip = _hole_bottom(n, f, d, depth, through, stock, hole_checks)
            if zb is None:                            # 顶角没写、全径深算不出钻尖到哪：这组孔不出程序
                continue
            rpm = P.spindle_rpm(c["vc"], d, mach["max_rpm"])
            feed = round(c["f"] * rpm, 1)
            mv = P.drill([tuple(p) for p in f["points"]], depth, round(d, 3) if -zb > 3 * d else 0.0, feed, z=zb, ref=ref, height=hh, bt=bt)
            tools[n] = {"kind": "drill", "d": d, "z_bottom": zb, **({"tip_angle": tip} if tip else {})}
            name = f"钻孔 Ø{d:g}"
            items.append((name, "drill", {"vc": c["vc"], "f": c["f"], "d": d, "rpm": rpm, **({"tip_deg": tip} if tip else {})}))
        elif kind == "slot" and f.get("troch"):      # 摆线铣槽（ADR-0229）：刀比槽窄，立铣刀切削参数，切宽 = 步距，每齿进给按切屑变薄放大
            from analysis.cam import tools as TL

            c = _cut(f.get("cut"), DEFAULT_CUT["endmill"])
            w = float(f["width"])
            if f.get("tool_d"):
                d = float(f["tool_d"])
            else:
                fit = [t for t in ENDMILLS if t <= P.TROCH_TOOL_MAX * w + 1e-9 and (w - t) / 2 > P.TROCH_PITCH_D * t + 1e-9]
                if not fit:
                    raise SetupError(f"摆线铣槽：槽宽 {w:g} 太窄，没有合适的立铣刀（刀径不大于槽宽 {P.TROCH_TOOL_MAX:g} 倍）")
                d = fit[0]
            pitch = float(f["pitch"]) if f.get("pitch") is not None else P.TROCH_PITCH_D * d
            ap = c["ap"] if c.get("ap") is not None else d * c["ap_d"]
            fz = round(TL.thin_chip_fz(c["fz"], c["stepover"] * d, pitch, d), 4)
            rpm = P.spindle_rpm(c["vc"], d, mach["max_rpm"])
            feed = round(P.mill_feed(fz, c["z"], rpm), 1)
            try:
                mv = P.mill_slot_troch(f["a"], f["b"], w, depth, d, ap, feed, pitch=pitch)
            except P.CamError as exc:
                raise SetupError(str(exc)) from exc
            tools[n] = {"kind": "endmill", "d": d}
            name = f"摆线铣槽 宽 {w:g}"
            items.append((name, "mill", {"fz": fz, "ap": min(ap, depth), "ae": round(pitch, 4), "d": d, "vf": feed, "rpm": rpm}))
        elif kind == "slot":
            c = _cut(f.get("cut"), DEFAULT_CUT["slot"])
            d = float(f.get("tool_d") or f["width"])
            rpm = P.spindle_rpm(c["vc"], d, mach["max_rpm"])
            feed = round(P.mill_feed(c["fz"], c["z"], rpm), 1)
            mv = P.mill_slot(f["a"], f["b"], float(f["width"]), depth, d, c["ap"], feed, feed)
            tools[n] = {"kind": "endmill", "d": d}
            name = f"铣槽 宽 {f['width']:g}"
            items.append((name, "mill", {"fz": c["fz"], "ap": min(c["ap"], depth), "ae": d, "d": d, "vf": feed, "rpm": rpm}))
        elif kind in ("pocket", "contour"):
            c = _cut(f.get("cut"), DEFAULT_CUT["endmill"])
            x0, y0, x1, y1 = (float(v) for v in f["rect"])
            cr = float(f.get("corner_r", 0))
            if f.get("tool_d"):
                d = float(f["tool_d"])
            elif kind == "contour":
                d = 10.0
            else:
                lim = min(x1 - x0, y1 - y0) * (1 if cr > 0 else 1 / 3)
                fit = [t for t in ENDMILLS if t <= lim and (cr <= 0 or t <= 2 * cr + 1e-9)]
                d = fit[0] if fit else ENDMILLS[-1]
            rpm = P.spindle_rpm(c["vc"], d, mach["max_rpm"])
            feed = round(P.mill_feed(c["fz"], c["z"], rpm), 1)
            ap = c["ap"] if c.get("ap") is not None else d * c["ap_d"]   # 0 不当“没给”：交给刀路生成器报错
            comp = f.get("comp") or "computer"
            if comp not in ("computer", "wear"):
                raise SetupError(f"第 {n} 项 comp 只能是 computer（电脑补偿）或 wear（磨损模式，ADR-0223）：{comp!r}")
            if kind == "pocket":
                mv = P.mill_pocket((x0, y0, x1, y1), cr, depth, d, c["stepover"], ap, feed, round(feed / 3, 1), entry=f.get("entry") or "ramp",
                                   comp=comp if comp == "wear" else None)
                name = "铣型腔"
                ae = d
                ring = {"ae_step": min(float(c["stepover"]), P.POCKET_STEP_MAX) * d}
                if float(c["stepover"]) > P.POCKET_STEP_MAX + 1e-9:
                    feat_notes.append({"line": None, "level": "warn",
                                       "text": f"铣型腔（第 {n} 项）：行距 {float(c['stepover']):g} 倍刀径大于 0.70，直角处环与环之间会留残岛，"
                                               f"按 0.70 倍刀径排环"})
            else:
                mv = P.mill_contour((x0, y0, x1, y1), cr, depth, d, ap, feed, comp=comp if comp == "wear" else None)
                name = "铣外轮廓"
                ae = max(0.1, min(d, x0 - box[0], y0 - box[1], box[2] - x1, box[3] - y1))
            tools[n] = {"kind": "endmill", "d": d}
            items.append((name, "mill", {"fz": c["fz"], "ap": min(ap, depth), "ae": ae, "d": d, "vf": feed, "rpm": rpm}))
        else:
            raise SetupError(f"第 {n} 项类型 {kind!r} 不认识：slot、pocket、contour、holes")
        f["tool_d"] = d
        ops.append({"tool": {"n": n, "name": ("麻花钻" if kind == "holes" else "立铣刀") + f" Ø{d:g}", "d": d},
                    "spindle": {"rpm": round(rpm)}, "moves": mv, "title": name, **ring})
    if not ops:
        raise SetupError("没有能出程序的工序：孔都没写顶角，全径深算不出钻尖到哪；在刀具库或特征里写 tip_angle_deg")
    st_info = stations(setup)
    ops = expand_stations(ops, st_info)
    pno, psrc = program_number(setup, 0, 5001)
    prog = {"number": pno, "number_src": psrc, "title": f"{setup.get('item') or '零件'} 铣削", "header": {"item": setup.get("item")}, "ops": ops}
    g = _sim_gcode(prog, mach, setup)
    parsed = sim.parse(g, mach, wear_comp=post.wear_comp(prog))
    feat_notes += wear_notes(prog, setup)
    checks = hole_checks + feat_notes + station_notes(st_info, ops) + sim.machine_checks(parsed, mach) + feed_limit_unknowns(parsed, mach)
    tm = sim.timing(parsed, mach)
    hook, extra = _msim_hook(setup, mach, parsed)
    ct = _compare_tol(setup)
    s = sim.simulate_mill(parsed, {"box": box, "top": 0.0}, tools, _mill_target(feats, tools), on_move=hook, machine=mach,
                          **({"tol": ct} if ct else {}))
    checks += s["issues"] + resolution_unknown(s.get("h"), ct, "高度图") + accuracy_note(mach, ct)
    checks += ring_engagement_checks(parsed, ops)
    under = int(s["under_mask"].sum()) if "under_mask" in s else 0
    if under:
        checks.append({"line": None, "level": "warn",
                       "text": f"残留：{under} 格比目标高，最多 {s['dev_max']:.3f} mm"
                               "（型腔转角圆角小于刀具半径时转角留料；外轮廓离毛坯角太远时一圈铣不到）"})
    # 切深、切宽按刀具样本核对（ADR-0162 T2、书 F.32.3 第 1 条）：起草把样本的 ap_max / ae_max / ref_ae_mm 写进特征的 cut，写了才核对
    limits = {n: {"name": o["tool"].get("name"), **{k: float(f["cut"][k]) for k in ("ap_max", "ae_max", "ref_ae", "flute_len") if f["cut"].get(k)}}
              for n, f, o in ((o["tool"]["n"], feats[o["tool"]["n"] - 1], o) for o in ops)
              if f.get("type") != "holes" and any((f.get("cut") or {}).get(k) for k in ("ap_max", "ae_max", "ref_ae"))}
    cl = cut_limit_checks(parsed, limits) if limits else []
    extra += [c for c in cl if c["level"] == "error"]
    checks += [c for c in cl if c["level"] != "error"]
    if not setup.get("machine_sim"):
        checks += [c for c in cl if c["level"] == "error"]
    pw, pdet = power.check(setup.get("kienzle"), mach, items)
    checks += pw
    out = {"title": "铣削", "number": prog["number"], "gcode": g, "time": tm, "checks": checks, "power": pdet,
           "sim": {"over_cells": s.get("over", 0), "under_cells": under, "dev_min_mm": round(s.get("dev_min", 0.0), 4),
                   "dev_max_mm": round(s.get("dev_max", 0.0), 4), "ap_max_mm": round(s["ap_max"], 3), "cell_mm": round(s["h"], 4)},
           "tools": {str(k): v for k, v in tools.items()},
           "replay_in": {"kind": "mill", "stock": {"box": box, "top": 0.0, "height": stock.get("height")},
                         "tools": {str(k): v for k, v in tools.items()}}}
    _msim(setup, mach, parsed, g, {"box": box, "top": 0.0, "height": stock.get("height")}, extra, out, withhold=True,
          expect_d={k: v["d"] for k, v in tools.items()})
    _release(setup, mach, prog, out)
    return [out], {}


# ---------------------------------------------------------------- 外来刀路（FreeCAD CAM 等）
def _pre_rotated(ops: list, stock: dict) -> list:
    """预转程序（ADR-0106 C2a 第 4 条的“机床坐标输出”，ADR-0188 书 17 章③）：倾斜面工序（带 frame）的平面坐标换成工件坐标、
    每点刀轴 = 平面法向，改成写机床各轴位置的定轴工序（回转轴先转到位、整道工序不动），后处理按机床模型逆解，不用 G68.2 / CYCLE800 / PLANE。
    只收直线走刀：钻孔、攻丝循环在倾斜面上照写倾斜面指令（换 tilt_output = plane）。
    回转轴转到位后先沿刀轴到平面 Z = 退刀高度（毛坯包围盒在平面坐标里的最高处 + 余量，同倾斜面程序的 tilt_retract），
    再走第一点；工序末也先沿刀轴退到这个高度——摆头机床转完先走 XY 会扫过毛坯（书 17 章②）"""
    from analysis.cam import tilt as TT

    out = []
    for k, op in enumerate(ops, 1):
        fr = op.get("frame")
        if not fr:
            out.append(op)
            continue
        bad = sorted({mv.get("t") for mv in op.get("moves") or []} - {"rapid", "feed", "comment"})
        if bad:
            raise SetupError(f"第 {k} 道工序（倾斜面）有 {'、'.join(map(str, bad))}：预转程序只收直线走刀，钻孔、攻丝循环用倾斜面指令（tilt_output = plane）")
        R = TT.matrix(fr)
        o = np.asarray(fr["origin"], float)
        w = [round(float(v), 12) for v in R[:, 2]]
        pl = [m for m in op.get("moves") or [] if m["t"] != "comment"]
        if len(stock.get("box") or []) == 4 and pl:
            top = float(stock.get("top", 0.0))
            zr = post.tilt_retract(fr, [float(v) for v in stock["box"]], top, top - float(stock.get("height") or 0.0), op.get("safe", 50.0))
            a_, e_ = pl[0], pl[-1]
            pl = [{"t": "rapid", "x": a_["x"], "y": a_["y"], "z": zr}, *pl, {"t": "rapid", "x": e_["x"], "y": e_["y"], "z": zr}]
        mv = []
        for m in pl:
            p = o + R @ np.array([float(m["x"]), float(m["y"]), float(m["z"])])
            mv.append({**m, "x": float(p[0]), "y": float(p[1]), "z": float(p[2]), "axis": w})
        out.append({**{key: v for key, v in op.items() if key != "frame"}, "simul5": True, "_pre32": True, "moves": mv,
                    "title": op.get("title", "")})
    return out


def _drill5_ops(ops: list, setup: dict, mach: dict | None = None) -> list:
    """五轴逐孔钻（ADR-0379，对标清单 C2）：drill5 = {"holes": [{"p", "axis", "depth", "peck"?}], "f": 进给, "r_clear": R 平面离孔口,
    "sphere": {"c", "r"}（安全球，缺省按毛坯外接球 + 10）} → 五轴联动工序（每点刀尖 + 刀轴，analysis.cam.drill5）。
    后处理照五轴联动写：开了刀尖跟随写 G43.4 / TRAORI / M128，没开写机床各轴位置，四轴立加写转台联动（ADR-0376）"""
    from analysis.cam import drill5 as D5

    stock = setup.get("stock") or {}
    out = []
    for k, op in enumerate(ops, 1):
        d5 = op.get("drill5")
        if d5 is None:
            out.append(op)
            continue
        if op.get("frame") or op.get("simul5") or "wrap" in op:
            raise SetupError(f"第 {k} 道工序：五轴逐孔钻不能和倾斜面、五轴联动、缠绕一起用")
        sph = d5.get("sphere") or {}
        if sph:
            c, R = sph["c"], float(sph["r"])
        else:
            if len(stock.get("box") or []) != 4 or not stock.get("height"):
                raise SetupError(f"第 {k} 道工序（五轴逐孔钻）：要毛坯 stock.box、height 定安全球，或写 drill5.sphere")
            c, R = D5.safe_sphere(stock["box"], float(stock.get("top", 0.0)), float(stock["height"]))
        holes = d5.get("holes") or []
        if d5.get("order", True) and len(holes) > 2:  # 孔序（ADR-0383）：按连接用时（球面快移、刀轴转角）最近邻 + 2-opt
            rap = (mach or {}).get("rapid") or {}
            v_lin = min((float(v) for k_, v in rap.items() if k_ in ("x", "y", "z")), default=20000.0)
            v_rot = min((float(a["rapid"]) for a in ((mach or {}).get("model") or {}).get("axes", [])
                         if a["type"] == "rotary" and a.get("rapid")), default=9000.0)
            try:
                holes = D5.order(holes, c, R, v_lin, v_rot)
            except D5.Drill5Error as exc:
                raise SetupError(f"第 {k} 道工序（五轴逐孔钻）：{exc}") from exc
        try:
            mv = D5.moves(holes, float(d5.get("f") or 0.0) or 100.0, float(d5.get("r_clear", 2.0)), c, R)
        except D5.Drill5Error as exc:
            raise SetupError(f"第 {k} 道工序（五轴逐孔钻）：{exc}") from exc
        out.append({**{key: v for key, v in op.items() if key != "drill5"}, "simul5": True, "moves": mv, "drill5_holes": len(holes)})
    return out


def _wrapped(ops: list, model: dict, ax: dict, c=(0.0, 0.0, 0.0)) -> list:
    """缠绕（ADR-0376，对标清单 A13 第二部分）：wrap = {"radius_mm": R} 的工序，刀路在展开面上——x 沿 A 轴（工件 X）、
    y 是半径 R 处的弧长（从顶上往 +Y 量）、z 是离圆柱面的径向距离（0 = 圆柱面、负 = 切进去）。
    换成工件坐标的四轴联动工序：φ = y / R，刀尖 = c + (x, r·sinφ, r·cosφ)（r = R + z，c 是 A 轴线上一点），刀轴 = 径向
    (0, sinφ, cosφ)；后处理按四轴立加写 X Y Z A（ADR-0376），展开面上的直线写出来就是圆柱面上的螺旋 / 圆弧（X、A、Z 同时线性插补）。
    只收直线走刀；A 轴要平行工件 X"""
    if abs(abs(float(np.dot(_unit3(ax["direction"]), [1.0, 0.0, 0.0]))) - 1.0) > 1e-9:
        raise SetupError(f"缠绕要 {ax['id']} 轴平行工件 X（ADR-0376）")
    cc = np.asarray(c, float)
    out = []
    for k, op in enumerate(ops, 1):
        if "wrap" not in op:
            out.append(op)
            continue
        w = op.get("wrap") or {}
        if op.get("frame") or op.get("simul5"):
            raise SetupError(f"第 {k} 道工序：缠绕不能和倾斜面、五轴联动一起用")
        R = float(w.get("radius_mm") or 0.0)
        if R <= 0:
            raise SetupError(f"第 {k} 道工序（缠绕）要写圆柱半径 wrap.radius_mm")
        bad = sorted({mv.get("t") for mv in op.get("moves") or []} - {"rapid", "feed", "comment"})
        if bad:
            raise SetupError(f"第 {k} 道工序（缠绕）有 {'、'.join(map(str, bad))}：缠绕只收直线走刀")
        mv = []
        for m in op.get("moves") or []:
            if m["t"] == "comment":                  # 联动工序只收走刀，注释不带过去
                continue
            r = R + float(m["z"])
            if r <= 0:
                raise SetupError(f"第 {k} 道工序（缠绕）：切深 {-float(m['z']):g} 超过圆柱半径 {R:g}")
            ph = float(m["y"]) / R
            p = cc + np.array([float(m["x"]) - cc[0], r * math.sin(ph), r * math.cos(ph)])
            mv.append({**m, "x": float(p[0]), "y": float(p[1]), "z": float(p[2]),
                       "axis": [0.0, round(math.sin(ph), 15), round(math.cos(ph), 15)], "wrap_r": r})
        out.append({**{key: v for key, v in op.items() if key != "wrap"}, "simul5": True, "moves": mv, "wrap_radius": R})
    return out


def _unit3(v) -> np.ndarray:
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def _indexed(ops: list, model: dict, ax: dict, c=(0.0, 0.0, 0.0)) -> list:
    """四轴分度（ADR-0375，对标清单 A13）：立加加数控转台、数控系统没开倾斜面时，倾斜面工序改成“转台转到 A 角 + 普通三轴刀路”。
    A 角按机床运动学解（平面法向转到刀轴 +Z；几个解取离上一道工序最近的，第一道取绝对值最小的）；转台转 A 以后工件坐标 p 到
    程序坐标 p' = c + M·(p − c)（M = 绕 A 轴方向转 A 角，c = A 轴线上一点的工件坐标，设置 index_center_mm，缺省工件零点在
    A 轴线上——G54 的 Y、Z 对到 A 轴中心）；倾斜面的平面坐标 q 到程序坐标 = Q·q + t，Q = M·R 只绕 Z 转，t = c + M·(o − c)，所以平面里的圆弧、钻孔循环原样成立（Z 只差常数 t_z）。
    同一份程序里不倾斜的工序转回 A0。达不到的方向（法向不垂直于 A 轴）报设置错误"""
    from analysis.cam import kinematics as _K
    from analysis.cam import tilt as TT

    out, prev = [], 0.0
    for k, op in enumerate(ops, 1):
        fr = op.get("frame")
        if not fr:
            out.append({**op, "index": {ax["id"]: 0.0}} if not op.get("simul5") and not op.get("probe") else op)
            if not op.get("simul5") and not op.get("probe"):
                prev = 0.0
            continue
        R = TT.matrix(fr)
        try:
            sols = _K._rotary_solutions(model, R[:, 2], {ax["id"]: prev})
        except _K.KinematicsError as exc:
            raise SetupError(f"第 {k} 道工序（倾斜面）：{model['name']} 的 {ax['id']} 轴转不到平面法向 "
                             f"({', '.join(f'{v:.3f}' for v in R[:, 2])})：四轴分度只能加工法向垂直于 {ax['id']} 轴的面（{exc}）") from exc
        th = min((float(q[ax["id"]]) for q in sols), key=lambda v: (abs(v - prev), abs(v)))
        M = _K.rot(ax["direction"], th)
        Q = M @ R
        cc = np.asarray(c, float)
        t = cc + M @ (np.asarray(fr["origin"], float) - cc)
        if abs(Q[2, 2] - 1.0) > 1e-9:
            raise SetupError(f"第 {k} 道工序（倾斜面）：转 {ax['id']}{th:g} 以后平面法向没对上刀轴")
        mv = []
        for m in op.get("moves") or []:
            m2 = dict(m)
            if all(c in m for c in ("x", "y", "z")):
                p = Q @ np.array([float(m["x"]), float(m["y"]), float(m["z"])]) + t
                m2.update(x=float(p[0]), y=float(p[1]), z=float(p[2]))
            if "cx" in m and "cy" in m:
                c = Q[:2, :2] @ np.array([float(m["cx"]), float(m["cy"])]) + t[:2]
                m2.update(cx=float(c[0]), cy=float(c[1]))
            if m.get("t") in ("drill", "tap") and "safe" not in m:
                m2["safe"] = post.CYCLE_SAFE_MM              # 钻孔、攻丝的初始平面缺省是平面 Z 5（各后处理同一个缺省），也要换到转过以后的 Z
            for key in ("r", "safe"):
                if key in m2:
                    m2[key] = float(m2[key]) + float(t[2])
            mv.append(m2)
        op2 = {key: v for key, v in op.items() if key != "frame"}
        op2.update(moves=mv, index={ax["id"]: th}, safe=float(op.get("safe", 50.0)) + float(t[2]))
        if "_zr" in op:
            op2["_zr"] = float(op["_zr"]) + float(t[2])
        out.append(op2)
        prev = th
    return out


MOVE_KEYS = {"rapid": ("x", "y", "z"), "feed": ("x", "y", "z", "f"), "drill": ("x", "y", "z", "r", "f"),
             "tap": ("x", "y", "z", "r", "pitch"), "comment": ("text",)}


def program_power_items(parsed, tools, info):
    """程序模式的功率、扭矩项（M49 P1 包 C，书 F.11.3 第 2 条）：每段按仿真量出的切深 a_p、最大接触角换算的切宽 a_e（包 G），
    f_z 由进给、转速、齿数得出，平均切屑厚度按精确式（书 (4.4.3)）；每把刀取功率最大的那一段，报行号。
    钻头按进给与转速算每转进给。齿数没写、球头 / 倒角 / 丝锥 / 螺纹铣刀、仿真没量切深（倾斜面）的刀：报待确认。
    → (items, 待确认条目)"""
    best, unk, cut_tools = {}, [], set()
    for mv in parsed["moves"]:
        if mv["t"] == "rapid" or not mv.get("f") or not mv.get("rpm"):
            continue
        t = mv["tool"]
        tl = tools.get(t)
        if tl is None:
            continue
        rpm, F = float(mv["rpm"]), float(mv["f"])
        vf = F * rpm if mv.get("per_rev") else F
        if tl["kind"] == "drill":
            x = {"vc": math.pi * tl["d"] * rpm / 1000.0, "f": vf / rpm, "d": tl["d"], "rpm": rpm,
                 **({"tip_deg": float(info[t]["tip_angle_deg"])} if (info.get(t) or {}).get("tip_angle_deg") else {})}
            key = ("drill", x["f"] * x["vc"])
        elif tl["kind"] in ("endmill", "bullnose") and mv.get("ap") and (mv.get("ae_peak") or mv.get("ae")):
            cut_tools.add(t)
            z = (info.get(t) or {}).get("flutes")
            if not z:
                continue
            x = {"fz": vf / (rpm * int(z)), "ap": float(mv["ap"]), "ae": float(mv.get("ae_peak") or mv["ae"]), "d": tl["d"], "vf": vf, "rpm": rpm}
            key = ("mill", power.milling_kw(1.0, 0.0, x["fz"], x["ap"], x["ae"], x["d"], x["vf"]))
        else:
            continue
        if t not in best or key[1] > best[t][1]:
            best[t] = (key[0], key[1], x, mv["line"])
    items = []
    for t, (kind, _v, x, line) in sorted(best.items()):
        nm = (info.get(t) or {}).get("name") or ""
        items.append((f"T{t} {nm}（最大处第 {line} 行）", kind, x))
    for t in sorted(cut_tools - set(best)):
        unk.append({"line": None, "level": "unknown", "text": f"T{t}：刀具没写齿数，切削功率与扭矩没算"})
    for t in sorted(set(tools) - set(best) - cut_tools):
        if any(mv["tool"] == t and mv["t"] != "rapid" for mv in parsed["moves"]):
            unk.append({"line": None, "level": "unknown", "text": f"T{t}：这种刀（或这种刀路）的切削功率与扭矩没算"})
    return items, unk


def _feed_opt(prog, mach, setup, tools, tnames, sim_stock):
    """按去除量优化进给（ADR-0232）：按原进给出一遍仿真程序（不拟合圆弧）、仿真，逐段改中间格式的 f。
    → (改过进给的 prog, 结果摘要或 None, 检查条目)"""
    from analysis.cam import dynamics as _D
    from analysis.cam import feedopt as FO

    ops = prog["ops"]
    if any(op.get("frame") or op.get("simul5") for op in ops):
        return prog, None, [{"line": None, "level": "unknown",
                             "text": "进给优化还没做倾斜面、五轴联动工序：这份程序没优化进给（ADR-0232）"}]
    try:
        opts = FO.options(setup.get("feed_opt"))
    except FO.FeedOptError as exc:
        raise SetupError(str(exc)) from exc
    g0 = post.post(prog, mach)
    parsed0 = sim.parse(g0, mach, wear_comp=post.wear_comp(prog))
    t0 = sim.timing(parsed0, mach)["total_s"]
    sim.simulate_mill(parsed0, sim_stock, tools, machine=mach, profile=True)
    pm = [mv for mv in parsed0["moves"] if mv["t"] == "feed" and not mv.get("cycle") and not mv.get("home")]
    refs = [(k, j) for k, op in enumerate(ops) for j, m in enumerate(op.get("moves") or []) if m.get("t") == "feed"]
    same = len(pm) == len(refs) and all(
        max(abs(mv["b"][0] - float(ops[k]["moves"][j]["x"])), abs(mv["b"][1] - float(ops[k]["moves"][j]["y"])),
            abs(mv["b"][2] - float(ops[k]["moves"][j]["z"]))) < 1e-3 for mv, (k, j) in zip(pm, refs, strict=False))
    if not same:
        return prog, None, [{"line": None, "level": "unknown",
                             "text": "进给优化：仿真程序的切削段与工序刀路对不上（后处理改写了刀路），这份程序没优化进给（ADR-0232）"}]
    ax = _D.axes_dynamics(mach.get("model") or {}, "XYZ")
    mf = [v["max_feed"] for v in ax.values()]
    max_feed = min(mf) if all(v is not None for v in mf) else None
    skip = {i for i, (k, _j) in enumerate(refs) if ops[k].get("feed_opt") is False}
    flutes = {t: int(v["flutes"]) for t, v in tnames.items() if v.get("flutes")}
    r = FO.plan(pm, tools, flutes, opts, max_feed, skip)
    rep = {}                                          # (工序, 段) → 拆成的几段（同一条直线上加中间点，各段自己的进给）
    for pcs, mv, (k, j) in zip(r["pieces"], pm, refs, strict=True):
        if pcs is None:
            continue
        m0 = ops[k]["moves"][j]
        if m0.get("comp") is not None:                # 开关刀补的段不拆，取最小的进给
            pcs = [(1.0, min(v for _e, v in pcs))]
        a, b = np.array(mv["a"], float), np.array(mv["b"], float)
        seg = []
        for e, f in pcs[:-1]:
            p = a + e * (b - a)
            seg.append({**{key: v for key, v in m0.items() if key != "comp"}, "x": float(p[0]), "y": float(p[1]), "z": float(p[2]), "f": f})
        seg.append({**m0, "f": pcs[-1][1]})
        rep[(k, j)] = seg
    new_ops = []
    for k, op in enumerate(ops):
        mvs = []
        for j, m in enumerate(op.get("moves") or []):
            mvs += rep.get((k, j), [dict(m)])
        new_ops.append(dict(op, moves=mvs))
    notes = []
    if max_feed is None:
        notes.append({"line": None, "level": "unknown",
                      "text": f"进给优化：{mach['name']} 的机床文件没写最大切削进给，优化后的进给只受提速上限（{opts['max_increase']:g} 倍）约束"})
    info = {"tools": {str(t): {k: round(v, 6) if isinstance(v, float) else v for k, v in ti.items()} for t, ti in r["tools"].items()},
            "raised": r["raised"], "lowered": r["lowered"], "air": r["air"], "time_before_s": round(t0, 3),
            "max_increase": float(opts["max_increase"]), "max_feed_mm_min": max_feed}
    return {**prog, "ops": new_ops}, info, notes


def _program(setup, mach):
    """中间格式程序（ADR-0104：FreeCAD CAM 的 2.5 轴刀路换过来，freecad_addon/fc/cam_fc.py）→ 同一套仿真、整机仿真、后处理"""
    if mach["kind"] != "mill":
        raise SetupError(f"{mach['name']} 不是铣床 / 加工中心")
    prog = dict(setup.get("program") or {})
    prog["number"], prog["number_src"] = program_number(setup, 0, 6001, prog.get("number"))
    ops = prog.get("ops") or []
    if not ops:
        raise SetupError("program 里没有工序")
    if setup.get("tilt_output") not in (None, "plane", "machine"):
        raise SetupError(f"tilt_output 要是 plane（倾斜面指令）或 machine（预转程序）：{setup.get('tilt_output')!r}")
    if any("drill5" in op for op in ops):             # 五轴逐孔钻（ADR-0379）：任意方向的孔一道工序逐孔转刀轴钻
        ops = _drill5_ops(ops, setup, mach)
        prog["ops"] = ops
    st_info = stations(setup)
    if st_info and any(op.get("probe") for op in ops):
        raise SetupError("多工位的测头测量还没做（每个工位要各测各改，ADR-0245 第 7 条）")
    if st_info and (setup.get("tilt_output") == "machine" or any(op.get("simul5") for op in ops)):
        raise SetupError("多工位还没做五轴联动、预转程序的工序（要按每个工位的零点重算机床各轴位置，ADR-0206）")
    ix_ax = MM.index_axis(mach.get("model") or {})
    c_ = setup.get("index_center_mm") or [0.0, 0.0, 0.0]
    if len(c_) != 3:
        raise SetupError("index_center_mm 要写 A 轴线上一点在工件坐标里的 [x, y, z]（缺省 [0, 0, 0]：工件零点在 A 轴线上）")
    c_ = [float(v) for v in c_]
    if ix_ax is not None:
        mach = {**mach, "index_center_mm": c_}
    if any("wrap" in op for op in ops):              # 缠绕（ADR-0376）：展开面上的刀路缠到 A 轴上，改成四轴联动工序
        if ix_ax is None:
            raise SetupError(f"{mach['name']} 不是四轴立加（三直线轴 + 带工件的回转轴、没开倾斜面）：缠绕要在四轴机床上做（ADR-0376）")
        ops = _wrapped(ops, mach["model"], ix_ax, c_)
        prog["ops"] = ops
    frames = [op["frame"] for op in ops if op.get("frame")]
    if frames and setup.get("tilt_output") == "plane" and ix_ax is not None:
        raise SetupError(f"{mach['name']} 没开倾斜面功能（G68.2 / CYCLE800）：四轴分度写转台角度 + 转过以后的坐标（不写 tilt_output，ADR-0375），"
                         "或 tilt_output = machine 写机床各轴位置")
    if setup.get("tilt_output") == "machine" and frames:
        ops = _pre_rotated(ops, setup.get("stock") or {})                        # 预转程序（ADR-0188，书 17 章③）：倾斜面工序改写机床各轴位置
        prog["ops"] = ops
    tools, tnames = {}, {}
    for k, op in enumerate(ops, 1):
        t = op.get("tool") or {}
        if "n" not in t or not t.get("d"):
            raise SetupError(f"第 {k} 道工序要写刀号 tool.n 和刀径 tool.d")
        if not (op.get("spindle") or {}).get("rpm") and not op.get("probe"):     # 测头工序不开主轴（ADR-0245）
            raise SetupError(f"第 {k} 道工序没有转速")
        if op.get("probe"):                           # 测头测量（ADR-0245）：测头刀、三轴、测量项各自成立
            if t.get("kind") != "probe":
                raise SetupError(f"第 {k} 道工序（测头测量）的刀要是测头（kind = probe）")
            if op.get("frame") or op.get("simul5") or op.get("moves"):
                raise SetupError(f"第 {k} 道工序（测头测量）只能是三轴、不带走刀：倾斜面、五轴上的测量还没做（ADR-0245 第 7 条）")
            for m_ in op["probe"]:
                try:
                    _PRB.validate({**m_, "wcs": op.get("wcs", 54)}, float(t["d"]) / 2)
                except _PRB.ProbeError as exc:
                    raise SetupError(f"第 {k} 道工序：{exc}") from exc
        elif t.get("kind") == "probe":
            raise SetupError(f"第 {k} 道工序用了测头（kind = probe）但不是测头测量工序：测头不能切削")
        if op.get("simul5"):                          # 五轴联动（ADR-0106 C3a）：机床要有回转轴；走刀点都要带刀轴；不和倾斜面混用
            if not mach.get("rotary"):
                raise SetupError(f"{mach['name']} 没有回转轴，做不了五轴联动（第 {k} 道工序）")
            if op.get("frame"):
                raise SetupError(f"第 {k} 道工序同时写了倾斜面 frame 和五轴联动 simul5，只能选一个")
            for mv in op.get("moves") or []:
                if mv.get("t") not in ("rapid", "feed"):
                    raise SetupError(f"第 {k} 道工序（五轴联动）只能有 rapid、feed 走刀，不能有 {mv.get('t')!r}")
                ax = mv.get("axis")
                if not ax or len(ax) != 3 or sum(float(v) ** 2 for v in ax) < 1e-12:
                    raise SetupError(f"第 {k} 道工序（五轴联动）的每个走刀点都要带刀轴 axis = [i, j, k]")
        for mv in op.get("moves") or []:
            need = MOVE_KEYS.get(mv.get("t"))
            if need is None:
                raise SetupError(f"第 {k} 道工序有不认识的动作 {mv.get('t')!r}")
            if any(mv.get(x) is None for x in need):
                raise SetupError(f"第 {k} 道工序的 {mv['t']} 动作缺 {', '.join(x for x in need if mv.get(x) is None)}")
            if mv.get("comp") is not None:            # 磨损模式刀补（ADR-0223）：只在三轴平面工序的直线切削段上
                if mv["comp"] not in ("left", "right", "off") or mv["t"] != "feed":
                    raise SetupError(f"第 {k} 道工序：comp 只能写在 feed 段上，值是 left、right、off（ADR-0223）")
                if op.get("simul5") or op.get("frame"):
                    raise SetupError(f"第 {k} 道工序：五轴联动、倾斜面上的刀补还没做（ADR-0225）")
        tools[int(t["n"])] = {"kind": t.get("kind", "endmill"), "d": float(t["d"]),
                              **{k: float(t[k]) for k in ("pitch", "tip_d", "angle", "core_d", "half_angle", "corner_r", "L", "seg_r", "taper")
                                 if t.get(k) is not None},
                              **({"form": str(t["form"])} if t.get("form") else {}),           # 圆弧段刀具形状（ADR-0259）
                              **({"tip_angle": float(t["tip_angle_deg"])} if t.get("kind") == "drill" and t.get("tip_angle_deg") else {})}
        tnames.setdefault(int(t["n"]), {k: t[k] for k in ("name", "flutes", "tip_angle_deg") if t.get(k) is not None})
    if st_info:
        ops = expand_stations(ops, st_info)
        prog["ops"] = ops
    mach = _with_home_z(mach, setup.get("machine_sim") or {})
    balls = {n: v["d"] for n, v in tools.items() if v["kind"] == "probe"}
    if balls:                                         # 测头（ADR-0245）：sim.parse 按测针球径展开测量动作
        mach = {**mach, "probe_balls": balls}
    rtcp = ((mach.get("model") or {}).get("features") or {}).get("rtcp")
    s5 = [op for op in ops if op.get("simul5") and (op.get("_pre32") or (not rtcp and ix_ax is None))]   # 四轴立加的联动另写（ADR-0376）
    nr_notes: list[dict] = []
    if s5:
        # 机床没开刀尖跟随：五轴联动写机床各轴位置（ADR-0106 C3c-2），要刀长和工件零点在机床坐标里的位置；
        # 预转程序（ADR-0188）不管机床有没有 RTCP 都这样写
        cfg = setup.get("machine_sim") or {}
        n5 = {int(op["tool"]["n"]) for op in s5}
        ids5 = {id(op) for op in s5}
        if {int(op["tool"]["n"]) for op in ops if id(op) not in ids5} & n5:
            raise SetupError("写机床各轴位置的工序（没开刀尖跟随的五轴联动、预转程序）的刀号不能再用在别的工序上（按刀号认刀长）")
        nr = {}
        for t in sorted(n5):
            Lt = ((cfg.get("tools") or {}).get(str(t)) or {}).get("length_mm")
            if not cfg or Lt is None:
                raise SetupError(f"{mach['name']} 没开刀尖跟随（RTCP）：五轴联动要按刀长、工件零点算机床各轴位置，"
                                 f"machine_sim 里要写 T{t} 的 length_mm 和 work_offset_mm")
            nr[t] = {"L": float(Lt), "off": [float(v) for v in (cfg.get("work_offset_mm") or [0, 0, 0])]}
        mach = {**mach, "nonrtcp": nr}
        try:
            pc_ = postproc.posts().get(setup.get("post")) if setup.get("post") else None
        except postcfg.PostConfigError:
            pc_ = None
        inv_ = (postcfg.resolved(pc_["cfg"]).get("dialect") or {}).get("inverse_time") if pc_ else None
        if not inv_ and any(not op.get("_pre32") for op in s5):   # ADR-0188（书 20 章④）：没有反比时间进给，F 照写刀尖进给（预转程序回转轴不动，不用）
            nr_notes.append({"line": None, "level": "warn",
                             "text": "非 RTCP 五轴程序：后处理文件没写反比时间进给（G93），F 照写刀尖进给——回转轴转得多的段，"
                                     "数控系统按机床轴合成速度走，刀尖实际进给会偏离 F；在后处理文件 dialect.inverse_time 按手册填上就改用 G93"})
        prog = {**prog, "ops": [dict(op, _nonrtcp=nr[int(op["tool"]["n"])]) if id(op) in ids5 else op for op in ops]}
        ops = prog["ops"]
    stock = setup.get("stock") or {}
    if len(stock.get("box") or []) != 4:
        raise SetupError("要给毛坯 stock.box = [x0, y0, x1, y1]（上表面 Z0）")
    box = [float(v) for v in stock["box"]]
    top = float(stock.get("top", 0.0))                # 毛坯顶面（程序 Z0 在零件顶面；有面铣余量时毛坯高出 Z0）
    bottom = top - float(stock["height"]) if stock.get("height") else top
    for op in ops:                                    # 倾斜面：转完先退到的平面 Z（书稿 17 章②）
        if op.get("frame"):
            op["_zr"] = post.tilt_retract(op["frame"], box, top, bottom, op.get("safe", 50.0))
    if ix_ax is not None and any(op.get("frame") for op in ops):
        ops = _indexed(ops, mach["model"], ix_ax, c_)    # 四轴分度（ADR-0375）：倾斜面工序写转台角度 + 转过以后的坐标
        prog["ops"] = ops
        angs = sorted({round(float(v), 3) for op in ops for v in (op.get("index") or {}).values()})
        nr_notes.append({"line": None, "level": "info",
                         "text": f"四轴分度（ADR-0375）：{ix_ax['id']} 转 {'、'.join(f'{v:g}°' for v in angs)}；程序坐标以 A 轴线为准——"
                                 + ("G54 的 Y、Z 要对到 A 轴中心线上" if not any(c_) else
                                    f"A 轴线过工件坐标 ({', '.join(f'{float(v):g}' for v in c_)})，G54 照工件零点对")})
    from analysis.cam import fiveaxis as _FA

    fo_info, fo_notes = None, []
    if setup.get("feed_opt"):                         # 按去除量优化进给（ADR-0232）：改过进给后整份程序照原流程再走一遍
        sstock = {"box": box, "top": top, **({"height": float(stock["height"])} if stock.get("height") else {}),
                  **({"top_triangles": stock["top_triangles"]} if stock.get("top_triangles") is not None else {})}
        with _PG.stage("进给优化", 0.0, 0.25):
            prog, fo_info, fo_notes = _feed_opt(prog, mach, setup, tools, tnames, sstock)
        ops = prog["ops"]
    try:
        g = _sim_gcode(prog, mach, setup)
    except _FA.FiveAxisError as exc:                  # 五轴联动：刀轴机床达不到、回转轴超程
        raise SetupError(f"五轴联动刀路：{exc}") from exc
    parsed = sim.parse(g, mach, wear_comp=post.wear_comp(prog))
    checks = station_notes(st_info, ops) + sim.machine_checks(parsed, mach) + feed_limit_unknowns(parsed, mach) + nr_notes
    checks += wear_notes(prog, setup) + flip_notes(setup)
    tm = sim.timing(parsed, mach)
    tilted = any(mv.get("axis") is not None and abs(mv["axis"][2] - 1.0) > 1e-9 for mv in parsed["moves"])
    if tilted:                                   # 3+2 倾斜面（ADR-0106 C2a）：高度图只能竖着切，改用三向 dexel 算材料去除
        hook = None
        with _PG.stage("切削仿真", 0.25, 0.6):
            s = _dexel_mill(parsed, box, top, stock, tools, setup.get("machine_sim"))
        extra = [c for c in s["issues"] if c["level"] == "error"]      # 快移切到材料：扣下程序（经整机仿真结论报出）
        s = {**s, "issues": [c for c in s["issues"] if c["level"] != "error"]}
    else:
        hook, extra = _msim_hook(setup, mach, parsed)
        tris = setup.get("target_triangles")
        tgt = None
        if tris is not None and len(tris):            # 零件网格（程序坐标）：逐格比对过切、残留（M49 P1 包 K1，书 10 章②、14 章③）
            def tgt(X, Y, tris=tris):
                return sim.mesh_height(tris, X[:, 0], Y[0, :])
        eng = [op for op in ops if op.get("engrave")]
        if tgt is not None and eng:                   # 刻字 / 刻线（ADR-0241）：刻进零件是有意的，比对目标按刻字刀扫过的地方降下去
            tgt = _engrave_target(tgt, prog, eng, mach, setup, box, tools)
            checks.append({"line": None, "level": "info",
                           "text": f"刻字 / 刻线 {len(eng)} 道：刻进零件模型的部分按刻字处理，不算过切；其余工序照常比对"})
        with _PG.stage("切削仿真", 0.25, 0.6):
            s = sim.simulate_mill(parsed, {"box": box, "top": top, **({"height": float(stock["height"])} if stock.get("height") else {}),
                                           **({"top_triangles": stock["top_triangles"]}
                                              if stock.get("top_triangles") is not None else {})},
                                  tools, tgt, on_move=hook, machine=mach, tol=TARGET_TOL if tgt else 0.01)
    fa_err = [c for c in checks if c.get("simul5") and c["level"] == "error"]   # 五轴联动的突变、没开 RTCP：经整机仿真结论扣下程序
    extra += fa_err
    checks = [c for c in checks if c not in fa_err]
    if fa_err and not setup.get("machine_sim"):
        checks += fa_err
    checks += s["issues"]
    # 每段切深、切宽按刀具样本核对（外来刀路也查；超出 ap 是错误，经整机仿真结论扣下程序）
    limits = {int(op["tool"]["n"]): {"name": op["tool"].get("name"), **{k: float(op["tool"][k]) for k in ("ap_max", "ae_max", "ref_ae", "flute_len") if op["tool"].get(k)}}
              for op in ops if (op.get("tool") or {}).get("kind", "endmill") not in ("drill", "tap", "chamfer", "thread_mill")}
    adaptive = adaptive_width(parsed, ops, s["h"])
    for a in adaptive:                           # 99 % 的刀位接触角不超过设定 + 5°（书 11 章①）；最大值连同行号、位置写进提示
        if a["phi_p99"] > a["phi_set"] + ADAPTIVE_PHI_TOL:
            x_, y_ = (a["at"] or [0.0, 0.0])[:2]
            checks.append({"line": a["line"], "level": "warn",
                           "text": f"{a['title']}：自适应开粗设定接触角 {a['phi_set']:.0f}°（切宽 {a['ae_set']:.2f} mm），仿真量出 99 % 的刀位在 "
                                   f"{a['phi_p99']:.0f}° 以内、最大 {a['phi_max']:.0f}°（第 {a['line']} 行，X{x_:.1f} Y{y_:.1f}），切宽没保持住"})
    checks += cut_mode_checks(parsed, ops) + ring_engagement_checks(parsed, ops)
    cl = cut_limit_checks(parsed, limits)
    extra += [c for c in cl if c["level"] == "error"]
    checks += [c for c in cl if c["level"] != "error"]
    if not setup.get("machine_sim"):
        checks += [c for c in cl if c["level"] == "error"]
    p_items, p_unk = program_power_items(parsed, tools, tnames)
    pw, pdet = power.check(setup.get("kienzle"), mach, p_items)
    checks += pw + p_unk
    out = {"title": prog.get("title") or "外来刀路", "number": prog["number"], "gcode": g, "time": tm, "checks": checks,
           "power": pdet, "sim": {"ap_max_mm": round(s["ap_max"], 3), "cell_mm": round(s["h"], 4),
                                                   **({"removed_mm3": round(s["removed_mm3"], 1)} if "removed_mm3" in s else {}),
                                                   **({"adaptive": adaptive} if adaptive else {})},
           "tools": {str(k): v for k, v in tools.items()}, "generator": prog.get("generator", ""),
           "replay_in": {"kind": "mill", "stock": {"box": box, "top": top, "height": stock.get("height")},
                         "tools": {str(k): v for k, v in tools.items()},
                         **({"index_center_mm": list(mach["index_center_mm"])} if mach.get("index_center_mm") else {})}}   # 四轴：回放按同一条 A 轴线读（ADR-0378）
    out["checks"] += fo_notes
    eng_all = [op for op in ops if op.get("engrave") and not op.get("frame")]
    if eng_all:                                       # 刻字 / 刻线（ADR-0241）：三维比对时零件模型先按这些刀路刻掉
        # 按仿真用的同一份程序写法（选了后处理且开了圆弧时同样拟合成圆弧）读回来的走刀刻，与回放切毛坯的几何逐段相同
        # （ADR-0248 例子 07 查出：两道刻字、开了圆弧拟合时，按工序原始折线刻零件、按圆弧切毛坯，差出 0.02 mm 的“过切”）
        pe = sim.parse(_sim_gcode({**prog, "ops": eng_all}, mach, setup), mach)
        by_n = {int(op["tool"]["n"]): op["tool"] for op in eng_all}
        groups: list = []
        for mv in pe["moves"]:
            if mv.get("home") or mv["tool"] not in by_n:
                continue
            if not groups or groups[-1]["n"] != mv["tool"]:
                groups.append({"n": mv["tool"], "tool": by_n[mv["tool"]], "moves": [[*map(float, mv["a"]), False]]})
            if mv.get("axis") is not None:            # 四轴联动（缠绕刻字，ADR-0378）：刀轴不竖直，零件按同一刀轴刻（起点、终点刀轴）
                groups[-1]["moves"].append([*map(float, mv["b"]), mv["t"] == "feed", *map(float, mv["axis"]),
                                            *map(float, mv.get("axis_b") or mv["axis"])])
            else:
                groups[-1]["moves"].append([*map(float, mv["b"]), mv["t"] == "feed"])
        out["engrave"] = [{"tool": g_["tool"], "moves": g_["moves"]} for g_ in groups]
    if fo_info is not None:
        fo_info["time_after_s"] = round(tm["total_s"], 3)
        out["feed_opt"] = fo_info
        out["checks"].append({"line": None, "level": "info",
                              "text": f"进给优化（ADR-0232）：{fo_info['raised']} 段按切屑厚度、去除率提速，{fo_info['lowered']} 段降速，"
                                      f"{fo_info['air']} 段走空提速；加工时间 {fo_info['time_before_s']:.0f} s → {tm['total_s']:.0f} s"})
    if "dev_min" in s:
        under = int(s["under_mask"].sum())
        out["sim"].update({"over_cells": s.get("over", 0), "under_cells": under, "dev_min_mm": round(s["dev_min"], 4),
                           "dev_max_mm": round(s["dev_max"], 4)})
        if under:
            out["checks"].append({"line": None, "level": "warn",
                                  "text": f"残留：{under} 格比零件高，最多 {s['dev_max']:.3f} mm（开粗留的余量、刀够不到的转角或曲面残高）"})
        out["checks"].append({"line": None, "level": "unknown",
                              "text": "与零件比对只看从上往下看得到的面：侧面倒扣、陡壁（坡度陡于 63°）处的过切 / 残留没有比对"})
    else:                                         # 没给零件网格、倾斜面 / 五轴（高度图比不了）
        out["checks"].append({"line": None, "level": "unknown", "text": "外来刀路没有目标形状，过切 / 残留没有比对（看仿真结果确认）"})
    if tilted and not setup.get("machine_sim"):
        out["checks"].append({"line": None, "level": "unknown",
                              "text": "倾斜面上的移动：直线轴超程、碰撞要按回转后的机床坐标查，没跑整机仿真就没查"})
    with _PG.stage("整机仿真", 0.6, 0.98):
        _msim(setup, mach, parsed, g, {"box": box, "top": top, "height": stock.get("height")}, extra, out, withhold=True,
              expect_d={k: v["d"] for k, v in tools.items()})
    _release(setup, mach, prog, out)
    if frames and mach.get("rotary"):                 # 装夹方向建议（ADR-0188，书 17 章③）：只看回转轴转多少、够不够得着
        from analysis.cam import tilt as _TT

        try:
            out["orientations"] = _TT.orientations(mach["model"], [_TT.matrix(f)[:, 2] for f in frames])
        except _TT.TiltError:
            pass
    return [out], {}


def _shank_tools(tools, cfg):
    """刀杆（刃长以上到伸出长）的 dexel 形状（ADR-0188，书 22 章⑥）：{刀号: Tool}；刀具库里查不到刃长、整机仿真没给伸出长的刀 → 缺的说明"""
    from analysis.cam import dexel as DX
    from analysis.cam import tools as TLS

    given = {int(k): v for k, v in ((cfg or {}).get("tools") or {}).items()}
    lib = None
    out, miss = {}, []
    for t, v in tools.items():
        g = given.get(int(t)) or {}
        L = g.get("length_mm")
        lf = None
        rs = float(v["d"]) / 2
        if g.get("tool"):
            try:
                lib = lib or (TLS.load(cfg["tool_library"]) if (cfg or {}).get("tool_library") else TLS.load())
                lt = TLS.get(lib, g["tool"])
                lf = lt.get("flute_length_mm")
                if lt.get("shank_diameter_mm"):
                    rs = float(lt["shank_diameter_mm"]) / 2
            except (TLS.ToolError, OSError, ValueError):
                lf = None
        if v.get("L") and lf is None:
            lf = v["L"]
        if lf is None or L is None or float(L) <= float(lf):
            miss.append(f"T{t}")
            continue
        out[int(t)] = DX.Tool([(float(lf), float(L), rs, rs)])
    return out, miss


def _engrave_target(tgt, prog, eng, mach, setup, box, tools):
    """比对目标 = min(零件高度, 刻字刀扫过的最低面)（ADR-0241）：只走刻字工序、毛坯顶面取得很高地仿真一遍，
    网格与正式仿真相同（同一毛坯框、同一组刀）"""
    g = _sim_gcode({**prog, "ops": eng}, mach, setup)
    pe = sim.parse(g, mach)
    hi = 1.0e3
    se = sim.simulate_mill(pe, {"box": box, "top": hi}, tools, None)
    xs, ys, He = se["x"], se["y"], se["H"]

    def tgt2(X, Y, tgt=tgt):
        T = tgt(X, Y)
        ix = np.clip(np.searchsorted(xs, X[:, 0] - 1e-9), 0, len(xs) - 1)
        iy = np.clip(np.searchsorted(ys, Y[0, :] - 1e-9), 0, len(ys) - 1)
        E = He[np.ix_(ix, iy)]
        E = np.where(E < hi - 1e-6, E, np.inf)
        with np.errstate(invalid="ignore"):
            return np.where(np.isnan(T), T, np.minimum(T, E))
    return tgt2


def _dexel_stock(lo, hi, h, pad, stock):
    """倾斜面 / 五轴联动仿真的初始毛坯：长方体 lo～hi；给了毛坯模型的三角网格（stock.top_triangles，程序坐标）时三向射线按模型求交（ADR-0337）"""
    from analysis.cam import dexel as DX

    st = DX.Dexel.box(lo, hi, h, pad=pad)
    tris = stock.get("top_triangles")
    if tris is not None and len(tris):
        tri = np.asarray(tris, float).reshape(-1, 3, 3)
        for k in range(3):
            st._set_from_triangles(k, tri)
    return st


def _dexel_mill(parsed, box, top, stock, tools, cfg=None):
    """倾斜面程序的材料去除：三向 dexel（任意刀轴）。快移切到材料报错；每段走之前查刀杆（刃长以上、刀具伸出长以内）碰不碰
    剩余材料（ADR-0188，书 22 章⑥：剩余材料包着成品零件，碰到就是刀杆蹭零件或蹭没切的料）。每段切深、切宽、刀柄这里不量，报“未知”"""
    from analysis.cam import dexel as DX

    h_st = float(stock.get("height") or 50.0)
    lo, hi = [box[0], box[1], top - h_st], [box[2], box[3], top]
    h = max(0.5, max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 200.0)
    kinds = {"endmill": "endmill", "ballend": "ballend", "drill": "drill", "chamfer": "chamfer", "tap": "tap",
             "bullnose": "bullnose", "taper": "taper", "barrel": "barrel", "probe": "ballend"}
    specs = {}
    for t, v in tools.items():
        sp = {"kind": kinds.get(v.get("kind", "endmill"), "endmill"), "d": v["d"]}
        if v.get("kind") == "probe":                 # 测头（ADR-0245）：按球头刀的形状查碰，不切料
            sp["probe"] = True
        if sp["kind"] == "bullnose" and not v.get("corner_r"):
            sp["kind"] = "endmill"
        for k in ("tip_d", "angle", "half_angle", "corner_r", "L", "form", "seg_r", "taper"):     # 锥度刀（ADR-0188）：半锥角、刃长、刀尖圆角
            if v.get(k) is not None:
                sp[k] = v[k]
        specs[t] = sp
    st = _dexel_stock(lo, hi, h, max(v["d"] for v in tools.values()) + 2 * h, stock)
    shanks, miss = _shank_tools(tools, cfg)
    hits: list = []

    def on_move(i, mv, stock_):
        sh = shanks.get(mv["tool"])
        if sh is None or mv.get("home"):
            return
        w0 = mv.get("axis", (0, 0, 1))
        for p, w in ((mv["a"], w0), (mv["b"], mv.get("axis_b") or w0)):
            if stock_.probe(sh, p, w) > 1.5 * stock_.h:              # 一格半以上才算（网格误差）
                hits.append(mv["line"])
                return
    r = DX.simulate(parsed, st, specs, on_move=on_move if shanks else None)
    issues = list(r["issues"])
    if hits:
        issues.append({"line": hits[0], "level": "error",
                       "text": f"刀杆碰到剩余材料（零件或没切的料，第 {hits[0]} 行）；同样的问题共 {len(hits)} 段——加长刀具伸出或改刀轴"})
    if miss:
        issues.append({"line": None, "level": "unknown",
                       "text": f"{'、'.join(miss)} 没有刃长（刀具库 flute_length_mm）或伸出长（machine_sim 的 length_mm）：刀杆碰剩余材料没查"})
    issues.append({"line": None, "level": "unknown",
                   "text": f"倾斜面 / 五轴联动程序按三向 dexel（网格 {h:.2f} mm）算材料去除：每段切深、切宽没量，刀柄与剩余材料的碰撞没查"})
    return {"issues": issues, "ap_max": 0.0, "h": h, "removed_mm3": r["removed"], "ae": {}}


def _with_live(ops, live):
    """车削工序 + 动力刀工序：铣削排在切断之前（切断了工件就掉了），其余车削工序之后"""
    return [*[o for o in ops if not o.get("part") and not o.get("swiss")], *live, *[o for o in ops if o.get("part")],
            *[o for o in ops if o.get("swiss")]]                      # 走心机送料段在切断之后（ADR-0257）


def _live_join(setup, mach, prog, live, stock, tools_sim, chuck_setup, out):
    """车削程序 + 动力刀工序 → 车铣程序（_millturn 算铣削去料、整机仿真、出程序）；车削的比对、残留、功率留在 out 里"""
    if mach["kind"] != "mill_turn":
        raise SetupError(f"{mach['name']} 不是车铣中心，不能加动力刀工序")
    comb = {**prog, "ops": _with_live(prog["ops"], live)}
    mt_setup = {**chuck_setup, "program": comb, "stock": stock, "turn_tools": {str(k): v for k, v in tools_sim.items()}}
    (mo,), _ = _millturn(mt_setup, mach)
    have = {c["text"] for c in out["checks"]}
    out["checks"] += [c for c in mo["checks"] if c["text"] not in have]
    out["gcode"], out["time"] = mo["gcode"], mo["time"]
    out["sim"]["mill_removed_mm3"] = mo["sim"]["mill_removed_mm3"]
    out["replay_in"] = {**out["replay_in"], "mill_tools": mo["replay_in"]["mill_tools"]}   # 回放：车削段照旧，铣削段在 dexel 上切
    for k in ("machine", "gcode"):              # 整机运动回放（ADR-0152 第二步）：车铣整段的整机仿真输入
        if k in mo["replay_in"]:
            out["replay_in"][k] = mo["replay_in"][k]
    for k in ("machine_sim", "release"):
        if k in mo:
            out[k] = mo[k]


def _millturn(setup, mach):
    """车铣复合程序（ADR-0106 C2b 第 4 步）：车削工序（x 直径、z）与动力刀铣削工序（interp = "polar" 极坐标插补，
    或 {"cyl": 半径} 圆柱插补；动作 x 直径、c、z、f 每分进给）在同一个程序里。
    毛坯 stock = {"d", "z_right", "z_left"}。车削按车削仿真；铣削在车完的外形上用 dexel 切；整机仿真按机床文件的 live_tools 逆解 C 轴（没写就报“未知”）。"""
    from analysis.cam import millturn as MTN

    if mach["kind"] != "mill_turn":
        raise SetupError(f"{mach['name']} 不是车铣中心")
    prog = dict(setup.get("program") or {})
    prog["number"], prog["number_src"] = program_number(setup, 0, 3001, prog.get("number"))
    ops = prog.get("ops") or []
    if not ops:
        raise SetupError("program 里没有工序")
    stock = setup.get("stock") or {}
    if not all(k in stock for k in ("d", "z_right", "z_left")):
        raise SetupError("车铣要给毛坯 stock = {d, z_right, z_left}")
    turn_tools, mill_tools = {}, {}
    for k, op in enumerate(ops, 1):
        t = op.get("tool") or {}
        if "n" not in t:
            raise SetupError(f"第 {k} 道工序要写刀号 tool.n")
        if not ((op.get("spindle") or {}).get("rpm") or (op.get("spindle") or {}).get("css")):
            raise SetupError(f"第 {k} 道工序没有转速")
        it = op.get("interp")
        need = ("x", "y", "z") if isinstance(it, dict) and "index" in it else ("x", "c", "z") if it else ("x", "z")
        for mv in op.get("moves") or []:
            if mv.get("t") == "comment" or (not it and setup.get("turn_tools") and mv.get("t") in ("thread", "cycle")):
                continue                         # 车削作业带过来的车削工序（螺纹、循环）已在车削里查过
            if mv.get("t") not in ("rapid", "feed") or any(mv.get(x) is None for x in need) or (mv["t"] == "feed" and not mv.get("f")):
                raise SetupError(f"第 {k} 道工序的动作要有 {', '.join(need)}（切削还要 f）：{mv}")
        if it:
            if it != "polar" and not (isinstance(it, dict) and (float(it.get("cyl", 0)) > 0 or isinstance(it.get("index"), (int, float)))):
                raise SetupError(f"第 {k} 道工序的 interp 要是 \"polar\"、{{\"cyl\": 半径}} 或 {{\"index\": 角度}}")
            if not t.get("d"):
                raise SetupError(f"第 {k} 道工序（动力刀）要写刀径 tool.d")
            if isinstance(it, dict) and it.get("b") is not None:      # 任意 B 角的分度铣（斜孔、斜面，ADR-0196）
                if "index" not in it:
                    raise SetupError(f"第 {k} 道工序：B 角只能配分度铣（interp 写 index 和 b）")
                if MM.b_axis(mach["model"]) is None:
                    raise SetupError(f"{mach['name']} 没有 B 轴：第 {k} 道工序的斜向铣削做不了（ADR-0196）")
            mill_tools[int(t["n"])] = {"kind": t.get("kind", "endmill"), "d": float(t["d"]),
                                       **({"tip_angle": float(t["tip_angle"])} if t.get("tip_angle") else {})}
        else:
            turn_tools[int(t["n"])] = {"kind": t.get("kind", "turn"), **({"w": float(t["w"])} if t.get("w") else {}),
                                       **({"nose_r": float(t["nose_r"])} if t.get("nose_r") else {}),
                                       **({"tip": int(t["tip"])} if t.get("tip") else {})}
    if setup.get("turn_tools"):                  # 车削作业带过来的车削刀（刀尖圆弧等，ADR-0106 C2b 界面）
        turn_tools = {int(k): v for k, v in setup["turn_tools"].items()}
    if MM.b_axis(mach["model"]) is not None:     # B 轴车铣中心（ADR-0106 C4a）：车削按刀长写机床位置，铣削先 B 定位（轴向 90°、径向 0°）
        prog, mach, _b = _b_turn(setup, mach, prog, None)
        prog = {**prog, "ops": [dict(op, b_mill=90.0 if op["interp"] == "polar" else float(op["interp"].get("b", 0.0)))
                                if op.get("interp") else op for op in prog["ops"]]}
    g = _sim_gcode(prog, mach, setup)
    parsed = sim.parse(g, mach)
    checks = sim.machine_checks(parsed, mach) + feed_limit_unknowns(parsed, mach)
    if any(isinstance(op.get("interp"), dict) and "index" in op["interp"] for op in ops):    # 分度 + Y 轴铣：Y 轴斜装要开斜轴控制（ADR-0200）
        raw_m = M.model(mach["id"])
        yn = y_tilt_note(raw_m, mach["model"].get("channel", 1) if raw_m.get("channels") else None)
        if yn:
            checks.append(yn)
    tm = sim.timing(parsed, mach)
    st = {"d": float(stock["d"]), "z_right": float(stock["z_right"]), "z_left": float(stock["z_left"])}
    ts = sim.simulate_turn(parsed, st, turn_tools)
    checks += ts["issues"]
    # 车完的外形：半径网格压成折线（半径变了才记点），回转成 dexel 毛坯再铣
    prof = MTN.grid_profile(ts["z"], ts["r"], st["z_right"], st["z_left"])
    extra: list = []
    mres = {"removed_mm3": 0.0, "issues": []}
    if mill_tools:
        mres = MTN.mill_on_turned(parsed, prof, mill_tools)
        extra += [c for c in mres["issues"] if c["level"] == "error"]
        checks.append({"line": None, "level": "unknown",
                       "text": "车铣的铣削段在车完的外形上按三向 dexel 算去料：每段切深、切宽没量，刀杆与剩余材料的碰撞没查"})
    checks.append({"line": None, "level": "unknown", "text": "车铣复合程序的切削功率与主轴扭矩没算"})     # 不静默（书 F.4.3 附带观察③）
    out = {"title": prog.get("title") or "车铣", "number": prog["number"], "gcode": g, "time": tm, "checks": checks,
           "power": {"status": "unknown"}, "sim": {"mill_removed_mm3": round(mres["removed_mm3"], 1), "profile": prof},
           "replay_in": {"kind": "turn", "stock": st, "tools": {str(k): v for k, v in turn_tools.items()},
                         "mill_tools": {str(k): v for k, v in mill_tools.items()}}}
    if setup.get("machine_sim"):
        _msim(setup, mach, parsed, g, st, extra, out, withhold=True)
    elif extra:
        out["checks"] += extra
    _release(setup, mach, prog, out)
    return [out], {}


TARGET_TOL = 0.02   # 程序模式与零件网格比对的允差（mm）：网格三角化弦高 0.01 + 格心取样（M49 P1 包 K1）
ADAPTIVE_PHI_TOL = 5.0   # 自适应开粗：刀位接触角的 99 % 分位超过设定接触角 5° 才提示（书 11 章①）


def ring_engagement_checks(parsed, ops) -> list[dict]:
    """型腔环切逐环接触角（书 36 章④）：工序带 "ae_step"（设定行距 mm）的，不算满槽段（切宽到刀径的 95 %，第一圈、下刀）
    以外，哪段的最大切宽超过行距的 1.5 倍报提示，写最大值、行号与位置（原来只收一个行距，转角吃刀看不见）"""
    starts = [(op.get("_line") or 0, op) for op in ops]
    out = []
    for k, (l0, op) in enumerate(starts):
        st = op.get("ae_step")
        if not st:
            continue
        D = float((op.get("tool") or {}).get("d", 0.0))
        l1 = starts[k + 1][0] if k + 1 < len(starts) else 10 ** 9
        ms = [m for m in parsed["moves"] if l0 <= m["line"] < l1 and m.get("ae_peak") is not None and m["ae_peak"] < 0.95 * D]
        bad = [m for m in ms if m["ae_peak"] > 1.5 * float(st) + 1e-9]
        if bad:
            w = max(bad, key=lambda m: m["ae_peak"])
            x_, y_ = (w.get("phi_at") or [0.0, 0.0])[:2]
            out.append({"line": w["line"], "level": "warn",
                        "text": f"{op.get('title', '')}：行距 {float(st):.2f} mm，{len(bad)} 段切宽超过 1.5 倍，最大 {w['ae_peak']:.2f} mm"
                                f"（第 {w['line']} 行，X{x_:.1f} Y{y_:.1f}）——转角吃刀大，减小行距或改自适应开粗"})
    return out


def cut_mode_checks(parsed, ops) -> list[dict]:
    """顺逆铣（书 10 章④）：工序写了 "cut_mode"（climb 顺铣 / conventional 逆铣）的，按仿真逐刀位看有料的一侧
    （主轴正转：料在走刀方向右边 = 顺铣），与声明相反的刀位超过 5 %（且不少于 10 个）报提示，写第一段的行号。
    FreeCAD 的型腔在断开、有岛时会有整圈反向（PocketShape 的 Climb 只管外圈方向）"""
    starts = [(op.get("_line") or 0, op) for op in ops]
    out = []
    for k, (l0, op) in enumerate(starts):
        mode = op.get("cut_mode")
        if mode not in ("climb", "conventional"):
            continue
        l1 = starts[k + 1][0] if k + 1 < len(starts) else 10 ** 9
        ms = [m for m in parsed["moves"] if l0 <= m["line"] < l1 and ("conv_n" in m)]
        conv = sum(m["conv_n"] for m in ms)
        climb = sum(m["climb_n"] for m in ms)
        wrong, total = (conv, conv + climb) if mode == "climb" else (climb, conv + climb)
        if total and wrong >= 10 and wrong > 0.05 * total:
            first = next(m for m in ms if (m["conv_n"] if mode == "climb" else m["climb_n"]) > 0)
            if mode == "climb":
                txt = f"{op.get('title', '')}：设定顺铣，仿真里 {100.0 * wrong / total:.0f} % 的刀位是逆铣（第 {first['line']} 行起）——型腔断开或有岛时常见"
            else:
                txt = f"{op.get('title', '')}：设定逆铣，仿真里 {100.0 * wrong / total:.0f} % 的刀位是顺铣（第 {first['line']} 行起）"
            out.append({"line": first["line"], "level": "warn", "text": txt})
    return out


def adaptive_width(parsed, ops, h):
    """自适应开粗（ADR-0106 Q3b；M49 P1 包 G，书 11 章①）：工序带 "ae_set"（设定切宽 mm）的，按仿真逐刀位量出的接触角统计：
    设定接触角 φ_set = arccos(1 − ae_set/R)；切到半层以上深的平走段里各刀位 φ 的 99 % 分位、最大值与位置。
    → [{"title", "ae_set", "phi_set", "phi_p99", "phi_max", "at", "line": 最大那段的行号, "ae_median", "ae_max", "n": 段数}]。
    工序的起止行由 post.post 记下（op["_line"]）"""
    starts = [(op.get("_line") or 0, op) for op in ops]
    out = []
    for k, (l0, op) in enumerate(starts):
        if not op.get("ae_set"):
            continue
        l1 = starts[k + 1][0] if k + 1 < len(starts) else 10 ** 9
        ms = [m for m in parsed["moves"] if l0 <= m["line"] < l1 and m.get("ae") is not None and abs(m["b"][2] - m["a"][2]) < 1e-6]
        ap_top = max((m.get("ap", 0.0) for m in ms), default=0.0)
        ms = [m for m in ms if m.get("ap", 0.0) >= 0.5 * ap_top]   # 只看切到半层以上深的段：螺旋下刀到底那一圈切的是螺旋留下的斜坡，宽但很浅
        if not ms:
            continue
        R = float((op.get("tool") or {}).get("d", 0.0)) / 2
        arrs = [m["_phis"] for m in ms if m.get("_phis") is not None and len(m["_phis"])]
        phis = np.concatenate(arrs) if arrs else np.zeros(0)
        ae = [m["ae"] for m in ms]
        worst = max(ms, key=lambda m: m.get("phi_max", 0.0))
        phi_set = math.degrees(math.acos(max(-1.0, 1 - float(op["ae_set"]) / R))) if R > 0 else 180.0
        out.append({"title": op.get("title", ""), "ae_set": float(op["ae_set"]), "phi_set": round(phi_set, 1),
                    "phi_p99": round(float(np.percentile(phis, 99)), 1) if len(phis) else 0.0,
                    "phi_max": round(worst.get("phi_max", 0.0), 1), "at": [round(v, 2) for v in worst.get("phi_at") or ()],
                    "ae_median": round(statistics.median(ae), 3), "ae_max": round(worst["ae"], 3), "line": worst["line"], "n": len(ms)})
    return out


def cut_limit_checks(parsed, limits, tol=0.05):
    """逐段核对仿真量出的切深 ap、切宽 ae 与刀具样本（ADR-0106 Q3b）。limits：{刀号: {"ap_max", "ae_max", "name"}}，样本没给的项不写。
    - ap 超过样本 ap_max：错误（不出程序），报第一段的行号和最大值；切宽比参考切宽窄的段按切下面积相等放宽到
      ap_max · ae_ref / ae、刃长 flute_len 封顶（ADR-0176），刃长没写时这些段报未知；
    - 样本没给 ap_max：未知；
    - 切宽超过样本 ae_max 的段（开槽、型腔第一圈）：样本只给了这个切宽以内的 ap，这些段的 ap 对不对没核对，报未知；
      limits 里有 ref_ae（样本给这组参数时的参考切宽，ADR-0162 T2）时，切宽超过它的段升为提醒（参数是按更窄的切宽给的，切屑比样本本意厚）。"""
    out = []
    by_tool: dict = {}
    for mv in parsed["moves"]:
        if mv.get("ap") is not None and mv["t"] != "rapid":
            by_tool.setdefault(mv["tool"], []).append(mv)
    for t, mvs in sorted(by_tool.items()):
        if t not in limits:                       # 钻头等：不按 ap 核对
            continue
        lim = limits[t]
        name = lim.get("name") or f"T{t}"
        ap_max = lim.get("ap_max")
        if ap_max is None:
            out.append({"line": None, "level": "unknown", "text": f"T{t} {name}：刀具样本没给最大切深 ap，切深没核对"})
            continue
        ae_max = lim.get("ae_max")
        ref_ae = lim.get("ref_ae")
        ae_ref = ref_ae if ref_ae is not None else ae_max          # 窄切宽放宽切深（ADR-0176）：切下面积相等、刃长封顶
        flute = lim.get("flute_len")

        def allow(m, ae_ref=ae_ref, flute=flute, ap_max=ap_max):
            """允许切深。ADR-0176 补充：有量出的切下截面积 A 时，A 不超过样本 ap_max × ae_ref 就允许到刃长（截面积相等）；
            没量出 A 时退回按切宽 ae 换算：ap_max · ae_ref / ae"""
            if ae_ref is None:
                return ap_max, False
            area = m.get("cut_area")
            if area is not None:
                if area > (ap_max + tol) * ae_ref:
                    return ap_max, False
                a = math.inf
            else:
                ae = m.get("ae")
                if not ae or ae >= ae_ref:
                    return ap_max, False
                a = ap_max * ae_ref / ae
            if flute is None:
                return a, True                               # 能放宽但刃长没写：未知
            return max(ap_max, min(a, float(flute))), False

        over, unk = [], []
        for m in mvs:
            if m["ap"] <= ap_max + tol:
                continue
            a, no_flute = allow(m)
            if m["ap"] > a + tol:
                over.append((m, a))
            elif no_flute:
                unk.append(m)
        if over:
            worst, wa = max(over, key=lambda x: x[0]["ap"])
            if wa > ap_max + tol:
                txt = (f"T{t} {name}：切深 ap 最大 {worst['ap']:.2f} mm（第 {worst['line']} 行，切宽 {worst['ae']:.2f} mm），"
                       f"按切宽放宽后上限 {wa:.2f} mm 也超了（样本 {ap_max:g} mm）——分层切或换刀，程序不输出")
            elif worst.get("cut_area") is not None and ae_ref is not None:
                txt = (f"T{t} {name}：切深 ap 最大 {worst['ap']:.2f} mm（第 {worst['line']} 行），超出刀具样本的 {ap_max:g} mm，"
                       f"切下截面积 {worst['cut_area']:.2f} mm² 也超过样本的 {ap_max:g} × {ae_ref:g} = {ap_max * ae_ref:.2f} mm²"
                       "——分层切或换刀，程序不输出")
            else:
                txt = f"T{t} {name}：切深 ap 最大 {worst['ap']:.2f} mm（第 {worst['line']} 行），超出刀具样本的 {ap_max:g} mm——分层切或换刀，程序不输出"
            out.append({"line": over[0][0]["line"], "level": "error", "text": txt})
        if unk:
            w = max(unk, key=lambda m: m["ap"])
            out.append({"line": unk[0]["line"], "level": "unknown",
                        "text": f"T{t} {name}：{len(unk)} 段切宽窄、切深超过样本的 {ap_max:g} mm（最深 {w['ap']:.2f} mm，第 {w['line']} 行），"
                                f"刀具没写刃长，窄切宽下的切深没核对"})
        if ae_max is not None:
            wide = [m for m in mvs if (m.get("ae") or 0.0) > ae_max + tol]
            if wide:
                out.append({"line": wide[0]["line"], "level": "warn" if ref_ae is not None else "unknown",
                            "text": f"T{t} {name}：{len(wide)} 段切宽 ae 超过样本的 {ae_max:g} mm（最宽 {max(m['ae'] for m in wide):.1f} mm，开槽或型腔第一圈），"
                                    f"样本没给这种切宽下的切深，这些段的切深没核对"
                                    + ("；参数是按更窄的切宽给的，切屑比样本本意厚" if ref_ae is not None else "")})
        if ref_ae is not None and (ae_max is None or ref_ae < ae_max - tol):
            mid = [m for m in mvs if (m.get("ae") or 0.0) > ref_ae + tol and (ae_max is None or (m.get("ae") or 0.0) <= ae_max + tol)]
            if mid:
                out.append({"line": mid[0]["line"], "level": "warn",
                            "text": f"T{t} {name}：{len(mid)} 段切宽 ae 超过样本给这组参数时的参考切宽 {ref_ae:g} mm（最宽 {max(m['ae'] for m in mid):.1f} mm），"
                                    f"参数是按更窄的切宽给的，切屑比样本本意厚，进给、转速要按这个切宽核对"})
    return out


# ---------------------------------------------------------------- 检查已有程序
def _check(setup, mach):
    text = setup.get("gcode") or ""
    if not text.strip():
        raise SetupError("没有 G 代码")
    parsed = sim.parse(text, mach)
    if not parsed["moves"]:
        raise SetupError("程序里没有读到运动")
    checks = sim.machine_checks(parsed, mach) + feed_limit_unknowns(parsed, mach) + sim.thread_phase_checks(parsed)
    msim_on = bool(setup.get("machine_sim"))
    for c in checks:                                # 程序坐标比机床行程（2-①）：没有工件零点，比不准
        if c["level"] == "error" and re.match(r"[XYZ] 超程：", c["text"]):
            c["level"] = "unknown"
            c["text"] += "——按程序坐标比的（check 模式没有工件零点）：给 machine_sim 按机床坐标查"
    if msim_on and not parsed["lathe"]:             # 铣床给了整机仿真：行程按机床坐标由整机仿真查，程序坐标的比法不再报
        checks[:] = [c for c in checks if not (c["level"] == "unknown" and "按程序坐标比的" in c["text"])]
    tm = sim.timing(parsed, mach)
    checks.append({"line": None, "level": "unknown", "text": "程序检查不知道材料、刀具齿数与切宽，切削功率与主轴扭矩没算"})
    out = {"title": "检查", "gcode": text, "time": tm, "checks": checks, "power": {"status": "unknown"},
           "tools_used": parsed["tools"], "moves": len(parsed["moves"])}
    stock = setup.get("stock")
    extra: list = []
    # 缺数据就说没查（27-①，M49）：check 模式每条规则要的数据，缺哪项记一条 unknown
    if not stock:
        checks.append({"line": None, "level": "unknown",
                       "text": "没给毛坯（stock）：快移撞料、切深、刀具碰剩料都没仿真"})
    checks.append({"line": None, "level": "unknown", "text": "check 模式不比零件形状：过切、残留没查"})
    checks.append({"line": None, "level": "unknown",
                   "text": "check 模式不算切削功率（没有材料与刀具几何）：主轴功率够不够没查"})
    from analysis.cam import dynamics as _D

    if stock and _D.rapid_mode(mach.get("model") or {}) == "unknown" and any(
            sum(abs(mv["b"][i] - mv["a"][i]) > 1e-9 for i in range(3)) > 1
            for mv in parsed["moves"] if mv["t"] == "rapid" and not mv.get("home")):
        checks.append({"line": None, "level": "unknown",
                       "text": "机床文件没写快移方式（直线插补还是各轴独立）：多轴同时的快移直线、各轴独立两种走法都查了，"
                               "结论不同的地方单独报“可能撞，取决于快移方式”"})
    if stock:
        tools = {int(k): v for k, v in (setup.get("tools") or {}).items()}
        if parsed["lathe"]:
            s = sim.simulate_turn(parsed, {k: float(v) for k, v in stock.items()}, tools)
            out["sim"] = {"ap_max_mm": round(s["ap_max"], 3)}
        else:
            if not tools:
                raise SetupError("铣削仿真要给 tools（刀号 → 类型与直径）")
            hook, extra = _msim_hook(setup, mach, parsed)
            s = sim.simulate_mill(parsed, {"box": stock["box"], "top": 0.0}, tools, on_move=hook, machine=mach)
            out["sim"] = {"ap_max_mm": round(s["ap_max"], 3), "cell_mm": round(s["h"], 4)}
        checks += s["issues"]
    _msim(setup, mach, parsed, text, stock, extra, out, withhold=False)
    if (setup.get("gcode2") or "").strip():          # 外来的两份通道程序联查（ADR-0188，书 24 章⑥）
        checks += _check_channel2(setup, mach, text, setup["gcode2"])
    return [out], {}


def _check_channel2(setup, mach, text1, text2) -> list:
    """check 模式的第二个通道：等待指令按出现先后配对（写法按 post 的 channels.wait，没给 post 按 M100–M199 / WAITM 认）；
    第二个通道的行程按机床文件里通道 2 的刀架查；两个刀架互碰、节拍没查（外来程序没有交接的时间线），报未知"""
    from analysis.cam import channels as CH

    tpl = None
    if setup.get("post"):
        pst = postproc.posts().get(setup["post"])
        if pst is None:
            raise SetupError(f"没有 {setup['post']!r} 的后处理")
        tpl = (postcfg.resolved(pst["cfg"]).get("channels") or {}).get("wait")
    out = CH.pair_waits(text1, text2, tpl)
    chs = MM.channels(M.model(mach["id"])) or []
    if len(chs) >= 2:
        m2 = MM.legacy_view(_raw(mach, chs[1]["id"]))
        p2 = sim.parse(text2, m2)
        for c in sim.machine_checks(p2, m2):
            if c["level"] not in ("error", "unknown"):
                continue
            lv, tx = c["level"], c["text"]
            if lv == "error" and re.match(r"[XYZ] 超程：", tx):     # 同通道 1：没有工件零点，按程序坐标比不准
                lv, tx = "unknown", tx + "——按程序坐标比的（check 模式没有工件零点）"
            where = f"通道 {chs[1]['id']} 第 {c['line']} 行" if c.get("line") else f"通道 {chs[1]['id']}"
            out.append({"line": None, "level": lv, "text": f"{where}：{tx}"})
    else:
        out.append({"line": None, "level": "unknown", "text": "机床文件没写 channels（两个刀架）：第二个通道的程序只配了等待指令，行程没查"})
    out.append({"line": None, "level": "unknown", "text": "两个刀架互碰、节拍没查（外来程序没有交接的时间线）"})
    return out


def _nonfinite(x, path="setup") -> list[str]:
    """设置里所有 NaN / 无穷的位置（后面的计算、四舍五入、结果校验都会被它弄崩或弄挂）"""
    if isinstance(x, dict):
        return [p for k, v in x.items() for p in _nonfinite(v, f"{path}.{k}")]
    if isinstance(x, (list, tuple)):
        return [p for i, v in enumerate(x) for p in _nonfinite(v, f"{path}[{i}]")]
    if isinstance(x, float) and not math.isfinite(x):
        return [path]
    return []


def _finite_copy(x):
    """失败结果里照录设置用：非有限数写成文字（结果文件只收有限数）"""
    if isinstance(x, dict):
        return {k: _finite_copy(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_finite_copy(v) for v in x]
    if isinstance(x, float) and not math.isfinite(x):
        return str(x)
    return x


def run(setup: dict) -> dict:
    t0 = time.time()
    mode = setup.get("mode")
    try:
        bad = _nonfinite(setup)
        if bad:
            raise SetupError("设置里有非有限数（NaN 或无穷）：" + "、".join(bad[:5]))
        mach = M.get(setup.get("machine", ""))
        if setup.get("stations") and stations(setup):   # 多工位（ADR-0206）：只做了铣削；各工位零点补进 machine_sim
            if mode not in ("mill", "program"):
                raise SetupError("多工位（stations）只做了铣削（mode = mill、program）")
            setup, _ = _station_setup(setup)
        if mode in ("mill", "check", "program"):        # 回参考点的程序 Z（书 2 章②）
            mach = _with_home_z(mach, setup.get("machine_sim") or {})
        fn = {"turn": _turn, "mill": _mill, "check": _check, "program": _program, "millturn": _millturn}.get(mode)
        if fn is None:
            raise SetupError(f"mode 要是 turn、mill、check、program 或 millturn：{mode!r}")
        progs, extra = fn(setup, mach)
        _tool_life(setup, progs)
    except (SetupError, P.CamError, M.MachineError, MS.SimSetupError) as exc:
        return result.failed("cam", MODULE["version"], _finite_copy(setup), str(exc))
    except (ValueError, MemoryError) as exc:          # 没预料到的坏输入：也给结构化的“计算失败”，不把异常抛给调用方（ADR-0104）
        return result.failed("cam", MODULE["version"], _finite_copy(setup), f"计算失败：{type(exc).__name__}：{exc}")
    if mode != "check":
        for pr in progs:
            _mark_not_for_machine(pr)
    msgs = []
    if mach.get("example"):
        msgs.append(f"{mach['name']} 是示例机床（参数虚构）；用于真实加工前请在 machines.yaml 填自己的机床")
    if _uses_default_cut(setup, mode):             # 书 32 章⑧、33 章⑤：铣削参数写在各特征的 cut 里，原来只看 setup.cut 误报
        msgs.append("切削参数用的是缺省教学示意值（45 钢），请按刀具样本与材料改")
    data = {"mode": mode, "machine": {"id": mach["id"], "name": mach["name"], "example": bool(mach.get("example"))},
            "programs": progs, "total_time_s": round(sum(p["time"]["total_s"] for p in progs), 3), "verdict": _verdict(progs),
            "complete": _unknowns(progs) == 0, "unknowns": _unknowns(progs), **extra}
    return result.make("cam", MODULE["version"], setup, data, limitations=LIMITS, messages=msgs, elapsed_s=time.time() - t0)


def _tool_life(setup, progs) -> None:
    """刀具寿命核对（ADR-0251）：设置写了 tool_life 才做；每个程序加 checks 条目与 tool_life 表。
    出正式程序的在 _release 开头已经做过（寿命的未知项要和别的未知项一样逐条确认、写进程序头），这里补没出正式程序的"""
    for pr in progs:
        _tool_life_one(setup, pr)


def _tool_life_one(setup, out) -> None:
    from analysis.cam import toollife as LF

    if "tool_life" in out:
        return
    try:
        opts = LF.options(setup.get("tool_life"))
    except LF.LifeSetupError as exc:
        raise SetupError(str(exc)) from exc
    if opts is None:
        return
    lib = _lib_tools(setup)
    row = power.row(setup["kienzle"]) if setup.get("kienzle") else None
    iso = (row or {}).get("iso_group") or None
    checks, rows = LF.check((out.get("time") or {}).get("by_tool") or {}, lib, iso, opts)
    out.setdefault("checks", []).extend(checks)     # 原地加：调用方手里的 checks 列表还会接着用
    out["tool_life"] = rows


def feed_limit_unknowns(parsed, mach) -> list[dict]:
    """ADR-0161 A6：机床文件没写最大切削进给（或只写了部分轴）→ 进给上限报未知。所有模式都报（生成程序的进给虽取自刀具样本，
    G95 乘高转速照样可能超机床上限）。"""
    from analysis.cam import dynamics as _D0

    out = []
    sb = None
    if _D0.motion_field(mach.get("model") or {}, "block_time_ms") is None:   # ADR-0188（书 15 章⑤）：短段密集、没写程序段处理时间
        per: dict = {}
        for mv in parsed["moves"]:
            if mv["t"] == "feed":
                per[mv["line"]] = per.get(mv["line"], 0.0) + sim.move_time(mv, mach, parsed["lathe"])
        short = sum(1 for v in per.values() if v < sim.SHORT_BLOCK_S)
        if per and short > 0.1 * len(per):
            sb = (short, len(per))
    if sb:
        n, tot = sb
        out.append({"line": None, "level": "unknown",
                    "text": f"{n} 段切削（占 {n / tot:.0%}）每段不到 {sim.SHORT_BLOCK_S * 1000:g} ms：{mach['name']} 的机床文件没写程序段处理时间"
                            "（motion.block_time_ms），数控系统处理不过来时实际进给到不了编程值，加工时间可能偏短"})
    unl = parsed.get("feed_unlimited_axes") or []
    has_any = any(v["max_feed"] is not None for v in _D0.axes_dynamics(mach.get("model") or {}, sim._axes_ids(parsed["lathe"])).values())
    if not has_any or not any(mv["t"] != "rapid" for mv in parsed["moves"]):
        return out + [{"line": None, "level": "unknown",
                       "text": f"机床文件没有最大切削进给：进给只与 {mach['name']} 的快移速度比过，切削进给上限没查"}]
    if unl:
        return out + [{"line": None, "level": "unknown",
                       "text": f"机床文件没写 {'、'.join(unl)} 轴的最大进给：这几根轴上的切削进给上限没查"}]
    return out
