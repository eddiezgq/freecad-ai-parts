"""G 代码读取、加工时间、仿真与检查（ADR-0059，M11 第二步）。搬自问渠数字工厂第 13 轮 cae/cam_sim.py，机床参数改为传入，
铣削毛坯为矩形或多边形（不依赖 shapely）。

读 FANUC 风格程序（本模块生成的、FreeCAD CAM 工作台等输出的）：G00/G01/G02/G03、G32（车螺纹，西门子 G33 同样处理）、G90/G91、G17/G18、G20/G21、G28、G50（限速）、
G96/G97、G94/G95、G98/G99（车：每分 / 每转进给；铣：钻孔循环返回平面）、G80/G81/G83、G84（刚性攻丝，M29；带 Q 是啄式攻丝，ADR-0295）、T、M03/M04/M05/M06/M08/M09/M30、S、F。

仿真：
  车削——沿轴线的半径网格（每 0.02 mm 一格）。外圆车刀按“刀尖在左下角，刀体朝右上”处理；切槽刀刀宽 w，刀尖在右刀尖。外圆刀、镗刀的刀尖圆弧按 rε 扫过（ADR-0106 Q2）。
  铣削——高度图（XY 网格，每格记录剩下材料的顶面高度）。平底立铣刀按圆柱扫过；钻头按平底处理。
检查：快移碰到材料、与目标比对过切 / 残留、超程、转速超限、G96 没有 G50 限速、没开主轴就切削、G01 没有 F。
"""

from __future__ import annotations

import itertools
import math
import re

import numpy as np

from analysis.cam import paths as _P
from analysis.cam import probe as _PR
from analysis.cam.paths import d_at
from analysis.cam.paths import tap_pecks as _tap_pecks
from analysis.common import progress as _PG

WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")

# 读程序认得的 G 码（M49，ADR-0106 施工记录）：不在表里的一律记一条 unknown，这一段不仿真（不再按当前运动方式当快移走）。
# “认得”= 按它的意思处理了，或确定不影响刀尖在工件坐标里的路径（G40 取消刀补、G43 长度补偿、G54–G59 选工件坐标系、
# G61 / G64 准停与连续、G05.1 / G08 预读、G15 取消极坐标）
G_KNOWN = {0, 1, 2, 3, 4, 5.1, 8, 15, 17, 18, 19, 20, 21, 28, 32, 33, 40, 41, 42, 43, 49, 54, 54.1, 55, 56, 57, 58, 59,
           61, 64, 80, 81, 82, 83, 84, 90, 91, 94, 95, 96, 97, 98, 99}
G_KNOWN_MILL = {43.4, 53.1, 68.2, 69, 73, 74, 76, 85, 86, 87, 89, 93}  # 铣床另认：五轴 / 倾斜面、G73 / G74 / G76 / G85 / G86 / G87 / G89 钻镗循环（G76 精镗 ADR-0288，G87 背镗 ADR-0293）
G_KNOWN_LATHE = {7.1, 12.1, 13.1, 50, 70, 71, 76,                  # 车床另认：车铣插补、G50、G70 / G71 / G76 复合循环；
                 43.4, 43.7}   # B 轴车铣的刀具补偿（配置 millturn.b_tool_comp，ADR-0120）：程序点已按 B 角、刀长换回刀尖，不再动
# 不认的码里几个常见的，说清楚是什么、为什么不可信；非模态的（只管这一段）读完不影响后面的运动方式
G_UNKNOWN_TEXT = {
    10: "G10 在程序里改写工件零点 / 刀补：仿真按原来的零点和刀补算，这一段没执行，之后的刀路没核对",
    52: "G52 局部坐标系：仿真按原来的零点算，之后的刀路没核对",
    92: "G92（铣床：设定坐标系；车床：螺纹切削循环）读不了：这一段没仿真，之后的刀路没核对",
    53: "G53 机床坐标移动：没有工件零点，这一段没仿真，之后的位置不可信",
    31: "G31 跳跃（测量）移动：实际停在碰到的地方，这一段没仿真（不当快移查撞料）",
    65: "G65 宏程序调用（如测头循环）：宏里的动作读不了，这一段没仿真",
    66: "G66 模态宏程序调用：之后每段的动作由宏定，这些段没仿真",
    68: "G68 坐标旋转：仿真不转，之后到 G69 的刀路按没旋转算，没核对",
    51: "G51 比例缩放 / 镜像：仿真不缩放，之后的刀路没核对",
    16: "G16 极坐标编程：仿真按直角坐标读，之后的刀路没核对",
}
G_NONMODAL = {10, 52, 92, 53, 31, 65, 27, 30}      # 只管这一段：不认它，后面的段照常按原来的运动方式读
G_XFORM = {68, 51, 16, 51.1}                     # 模态的坐标变换 / 进给方式：这一行不是移动；后面的段按名义读（已报未知）
G_MOTION = {0, 1, 2, 3, 32, 33, 73, 74, 76, 81, 82, 83, 84, 85, 86, 87, 88, 89}   # 同一组（01 / 09）：一段写两个就冲突
SHORT_BLOCK_S = 0.004   # 一段切削不到 4 ms 算短段（ADR-0188：机床文件没写程序段处理时间时提示）
ARC_SAG_MM = 0.001                                   # 仿真读圆弧：拆成的直线段弦高不超过它（ADR-0180）
DWELL_P_MS = 1000.0                                  # FANUC：G04 / G82 / G89 的 P 是毫秒（不带小数点）
G73_RETRACT_MM = 0.5     # G73 每次回退量、G83 快速下到离上次深度多远：数控系统参数（FANUC 5114 / 5115），只影响时间，与 G83 同按 0.5
ARC_TOL_MM = 0.002       # 圆弧终点离圆 / R 比半弦短：程序数值圆整到 0.001 时的上界（2√2 × 0.0005 ≈ 0.0014）以内不报
ARC_ERR_MM = 0.05        # 超过它按错误报：LinuxCNC（0.028）、FANUC 常用设定（0.01）都会报警；中间一段取决于数控系统参数，报提示


def _gfmt(gg) -> str:
    return f"G{gg:g}"


# ---------------------------------------------------------------- 读程序
def _strip(line):
    line = re.sub(r"\([^)]*\)", " ", line)
    return line.split(";")[0].strip().upper()


def _zhome(m: dict, tool) -> float:
    """铣床回参考点（G28 Z）时刀尖的工件 Z。默认取 Z 行程上限（老约定：机床坐标与工件坐标差不多）；
    有回转轴、给了刀长和工件零点的机床（cam.run 写进 home_z，按刀号）按“基准点 Z + Z 上限 − 刀长 − 工件零点 Z”算——
    哈斯 UMC 用本机机床坐标（Z 上限是 0，ADR-0153），按老约定刀会停在工件表面（ADR-0154）"""
    hz = m.get("home_z") or {}
    if hz:
        return float(hz.get(tool, min(hz.values())))
    return float(m["z"][1])


def _rot_only(st, rb):
    """只转回转轴、刀不动的段（分度、非 RTCP 定位）的用时记进 st["rot_only_s"]（ADR-0385）：G00 按各轴快移，G01 按 F（°/min）"""
    if not rb:
        return
    if st["motion"] == 0:
        t = rot_rapid_s(st["rot"], rb, st["_m"])
    else:
        da = max((abs(float(v) - float(st["rot"].get(k, 0.0))) for k, v in rb.items()), default=0.0)
        t = 60.0 * da / st["f"] if st["f"] > 0 else 0.0
    st["rot_only_s"] = st.get("rot_only_s", 0.0) + t


def parse(text, m, wear_comp=False):
    """→ {"moves": [...], "tools": [...], "warnings": [...], "rpm_max": ..}
    move：{"t": "rapid"|"feed", "a": (x, y, z), "b": (x, y, z), "line": 行号, "tool": 刀号, "f": 进给, "per_rev": bool,
           "css": 恒线速 m/min 或 None, "rpm": 转速, "smax": G50 限速, "home": 回参考点, "cycle": 钻孔循环}
    车床的 x 是直径，y 恒为 0。
    wear_comp：问渠自己的磨损模式程序（ADR-0223）——G41 / G42 + D 按 D 号为 0 走刀心，不报未知；
    各段记补偿状态 rc（41 / 42 / None）、rcd（D 号），开关补偿、补偿中各段按规则核对。外来程序检查不传，G41 / G42 照旧报未知"""
    lathe = m["kind"] in ("lathe", "mill_turn")          # 车铣中心：车削按车床读，铣削（G12.1 / G7.1）另记工件坐标（ADR-0106 C2b）
    st = {"pos": [0.0, 0.0, 0.0], "abs": True, "motion": 0, "f": 0.0, "per_rev": lathe, "css": None, "rpm": 0.0,
          "smax": None, "tool": 0, "scale": 1.0, "ret98": True, "plane": 18 if lathe else 17, "spin": False, "pending_tool": 0,
          "frame": None, "mt": None, "rtcp": False, "rot": {}, "_m": m}
    rot_ids = [] if lathe else list(m.get("rotary") or [])     # 五轴：程序里的回转轴字（ADR-0106 C3a）
    model = m.get("model") or {}
    from analysis.cam import machine_model as _MM

    ix_ax = None if lathe or not model.get("axes") else _MM.index_axis(model)   # 四轴分度的转台轴（ADR-0375）
    hx, hz = m.get("home", (m["x"][1], m["z"][1]))
    if lathe:
        st["pos"] = [hx, 0.0, hz]
    else:
        st["pos"] = [0.0, 0.0, _zhome(m, None)]
    moves, warns, tools, tool_changes = [], [], [], []
    if m.get("home_z_unknown"):                     # 书 2 章②：起点、G28 的程序 Z 实际是 Z 上限 − 刀长 − 工件零点 Z，缺数据只能按 Z 上限估
        warns.append({"line": None, "level": "unknown",
                      "text": "起点和回参考点（G28）的程序 Z 按机床 Z 行程上限估：实际是 Z 上限 − 刀长 − 工件零点 Z，"
                              "作业没给工件零点（machine_sim.work_offset_mm）、刀长（tools.*.length_mm）或机床没写基准点，"
                              "从起点下到第一个刀位那一段的碰撞和空走时间没按实际算"})
    rpm_req = 0.0
    cyc = None
    lines = text.splitlines()
    nmap = {}                                       # 程序段号 N → 行号（G71 / G70 的 P、Q 找轮廓用）
    for ln, raw in enumerate(lines, 1):
        mm = re.match(r"N(\d+)", _strip(raw))
        if mm:
            nmap[int(mm.group(1))] = ln
    skip = set()
    g71p = g76p = None

    def blocks(ns, nf, z_start):
        """N ns ~ N nf 的轮廓段 → [(x, z), …] 与段里的 F（绝对坐标；第一段没写 Z 就是起点的 Z）"""
        if ns not in nmap or nf not in nmap:
            raise ValueError(f"固定循环的 P{ns} / Q{nf} 程序段找不到")
        pts, x, z, f = [], None, z_start, None
        for k in range(nmap[ns], nmap[nf] + 1):
            ww = {kk: float(v) for kk, v in WORD.findall(_strip(lines[k - 1])) if kk in "XZF"}
            x = ww.get("X", x)
            z = ww.get("Z", z)
            f = ww.get("F", f)
            if "X" in ww or "Z" in ww:
                pts.append((x, z))
            skip.add(k)
        return pts, f

    def emit(t, b, line, **kw):
        if st["mt"] is not None and not kw.get("home"):   # 车铣：程序坐标（极坐标插补 X C Z / 圆柱插补 X C° Z）→ 工件坐标小段
            from analysis.cam import millturn as _MT

            a0, b0 = tuple(st["pos"]), tuple(float(v) for v in b)
            if max(abs(b0[i] - a0[i]) for i in range(3)) <= 1e-9:
                return
            if st["mt"] == "polar":
                pa, pb = _MT.polar_to_work(*a0), _MT.polar_to_work(*b0)
                pieces = [(pa, pb, (0.0, 0.0, 1.0))]
                da, db = 2 * math.hypot(pa[0], pa[1]), 2 * math.hypot(pb[0], pb[1])
            elif st["mt"][0] == "index":
                th = st["mt"][1]
                pa, pb = _MT.index_to_work(a0, th), _MT.index_to_work(b0, th)
                pieces = [(pa, pb, _MT.index_axis(th, st["mt"][2] if len(st["mt"]) > 2 else 0.0))]   # B 轴车铣中心：刀轴按 B 角倒（ADR-0196）
                da, db = 2 * math.hypot(pa[0], pa[1]), 2 * math.hypot(pb[0], pb[1])
                kw = {**kw, "y_prog": (a0[1], b0[1])}         # 分度铣的程序 Y 就是机床 Y：超程照查（书 23 章④）
            else:
                pts = [_MT.cyl_to_work(*a0)] + _MT.cyl_segment(a0, b0)
                pieces = []
                for p0, p1 in itertools.pairwise(pts):
                    r = math.hypot(p1[0], p1[1]) or 1.0
                    pieces.append((p0, p1, (p1[0] / r, p1[1] / r, 0.0)))
                da, db = a0[0], b0[0]
                kw = {**kw, "cyl": (float(st["mt"][1]), b0[1] - a0[1])}   # 圆柱插补：进给按 G7.1 给的参考半径上的展开路程（书 23 章②）
            moves.append(dict(t=t, a=(da, 0.0, a0[2]), b=(db, 0.0, b0[2]), line=line, tool=st["tool"], f=st["f"], per_rev=st["per_rev"], inv=st.get("inv", False),
                              css=None, rpm=st["rpm"], smax=st["smax"], spin=st["spin"], ccw=st.get("ccw", False), cool=st.get("cool", False),
                              wcs=st.get("wcs"), tlo=st.get("tlo"), mill=_mill_kind(st["mt"]),
                              pieces=pieces, **kw))
            st["pos"] = list(b0)
            return
        if not kw.get("home"):
            st["homed"] = False
        if st.get("approach"):
            kw = {**kw, "approach": True}
            if st["approach"] == "tilt":         # 倾斜面：先沿刀轴退（只动 Z）、再走 XY；走完 XY 刀尖位置就确定了（书稿 17 章②）
                if abs(float(b[0]) - st["pos"][0]) > 1e-9 or abs(float(b[1]) - st["pos"][1]) > 1e-9:
                    st["approach"] = False
            elif abs(float(b[2]) - st["pos"][2]) > 1e-9:
                st["approach"] = False
        a = tuple(st["pos"])
        b = tuple(float(v) for v in b)
        b_mach = b
        bt = (m.get("bturn") or {}).get(st["tool"]) if lathe else None
        if bt is not None and not kw.get("home"):    # B 轴车削（ADR-0106 C4a）：程序是机床 X、Z 的位置，按刀长、B 角换回刀尖
            from analysis.cam import millturn as _MT

            ox, oz = _MT.b_turn_offset(model, st.get("bdeg", 0.0), bt)
            rad = math.radians(st.get("bdeg", 0.0))
            a = (a[0] + ox, a[1], a[2] + oz)
            b = (b[0] + ox, b[1], b[2] + oz)
            kw = {**kw, "axis": (math.cos(rad), 0.0, math.sin(rad)), "b_deg": st.get("bdeg", 0.0)}
        turned = kw.get("axis_b") is not None and float(np.linalg.norm(np.subtract(kw["axis_b"], kw["axis"]))) > 1e-12
        if kw.get("rot_b") is not None:          # 回转轴角度变了就算动了（附录 F.26.3 第 1 条：换组时刀尖、刀轴都不变，回转轴转了半圈）
            ra0 = kw.get("rot_a") or {}
            turned = turned or any(abs(float(v) - float(ra0.get(k, 0.0))) > 1e-9 for k, v in kw["rot_b"].items())
        if max(abs(b[i] - a[i]) for i in range(3)) > 1e-9 or turned:
            if st["frame"] is not None:              # 倾斜面（G68.2）：程序坐标是平面坐标，刀路记工件坐标和刀轴方向
                o, R = st["frame"]
                kw = {**kw, "axis": tuple(float(v) for v in R[:, 2])}
                aw, bw = tuple(float(v) for v in o + R @ np.array(a)), tuple(float(v) for v in o + R @ np.array(b))
            else:
                aw, bw = a, b
            if st.pop("stop_next", False):
                kw = {**kw, "stop_before": True}
            moves.append(dict(t=t, a=aw, b=bw, line=line, tool=st["tool"], f=st["f"], per_rev=st["per_rev"], inv=st.get("inv", False), css=st["css"],
                              rpm=st["rpm"], smax=st["smax"], spin=st["spin"], ccw=st.get("ccw", False),
                              cool=st.get("cool", False), wcs=st.get("wcs"), tlo=st.get("tlo"), rc=st.get("rc"), rcd=st.get("rcd"), **kw))
        st["pos"] = list(b_mach)

    known = G_KNOWN | (G_KNOWN_LATHE if lathe else G_KNOWN_MILL)
    end_ln = None

    def unknown(ln, text):
        warns.append({"line": ln, "level": "unknown", "text": f"第 {ln} 行：{text}"})

    for ln, raw in enumerate(lines, 1):
        if ln in skip:
            continue
        line = _strip(raw)
        if not line or line in ("%",) or line.startswith("O"):
            continue
        # 词法：宏变量、表达式、读不成“字母 + 数”的字符——读不懂就说，不静默跳过（M49）
        if "#" in line or "[" in line:
            unknown(ln, "宏变量 / 表达式（# 或 [ ]）读不了：这一段没执行，之后的刀路（含被改写的刀补、零点）没核对")
            continue
        rest = WORD.sub(" ", line).strip()
        if rest:
            unknown(ln, f"读不懂“{rest[:20]}”：这一段没仿真，之后的刀路不可信")
            continue
        words = WORD.findall(line)
        if not words:
            continue
        g = [round(float(v), 1) for k, v in words if k == "G"]
        mc = [int(float(v)) for k, v in words if k == "M"]
        w = {}
        dup = set()
        for k, v in words:
            if k not in "GMN":
                if k in w:
                    dup.add(k)
                w[k] = float(v)
        grp = {gg for gg in g if gg in G_MOTION and not (lathe and gg not in (0, 1, 2, 3, 32, 33))}
        if dup or len(grp) > 1:
            if dup:
                unknown(ln, f"同一段写了两个 {'、'.join(sorted(dup))}，各数控系统处理不同（取后一个或报警）：这一段没仿真，之后的运动方式不明")
            else:
                unknown(ln, f"同一段写了同组的 {'、'.join(_gfmt(x) for x in sorted(grp))}，各数控系统处理不同（取后一个或报警）："
                            "这一段没仿真，之后的运动方式不明")
            st["motion"] = None
            continue
        if any(x in mc for x in (97, 98, 99)):
            unknown(ln, "子程序调用 / 返回（M97 / M98 / M99）读不了：子程序里的刀路没仿真")
            continue
        if 65 in g and m.get("probe_balls") and not lathe and st["frame"] is None and int(w.get("P", 0)) in _PR.MACROS and len(g) == 1:
            # 雷尼绍 Inspection Plus 测头宏（ADR-0245）：只认问渠自己出的有测头工序的程序（给了 probe_balls）——外来程序里的 G65
            # 不知道机床上装的是不是这套宏，照旧报未知。按问渠的动作模型展开成直线段；碰面那一段标 touch，仿真停在碰面前一个网格
            p = int(w["P"])
            if p == _PR.P_MOVE and "F" in w:
                st["f"] = w["F"]
            ball = (m.get("probe_balls") or {}).get(st["tool"])
            if ball is None and p not in (_PR.P_ON, _PR.P_OFF, _PR.P_MOVE):
                unknown(ln, f"G65 P{p} 测头测量：T{st['tool']} 的测针球径没给，测量动作没仿真（只仿真了保护定位）")
            try:
                pts = _PR.expand(p, {k: v for k, v in w.items() if k != "P"}, st["pos"], None if ball is None else ball / 2)
            except _PR.ProbeError as exc:
                warns.append({"line": ln, "level": "error", "text": f"第 {ln} 行：{exc}"})
                continue
            for tgt, touch in pts:
                emit("feed", tgt, ln, probe=True, touch=touch)
            continue
        bad = [gg for gg in g if gg not in known]
        if bad:
            for gg in bad:
                unknown(ln, G_UNKNOWN_TEXT.get(gg) or f"{_gfmt(gg)} 不认识（不在问渠CAM 认得的 G 码表里）：这一段没仿真，之后的刀路不可信")
                axes_here = any(k in w for k in "XYZUWABC")
                if gg not in G_NONMODAL and gg not in G_XFORM and (axes_here or gg in (66, 66.1)):
                    # 带轴字的不认的码可能是一种运动方式：之后只写坐标的段也不按旧的运动方式走；
                    # 单独一个码（如双主轴的主轴选择 G14）多半是切换状态，报未知、不改运动方式
                    st["motion"] = None
                    st["motion_g"] = gg
            if 30 in mc or 2 in mc:
                end_ln = ln
                break
            continue
        if (41 in g or 42 in g) and not wear_comp:
            unknown(ln, f"{'G41' if 41 in g else 'G42'} 刀具半径补偿：仿真按编程轮廓走，实际刀心偏一个刀具半径（D 号的半径）；"
                        "撞料、过切、整机碰撞都按没偏算，不可信")
        elif 41 in g or 42 in g:                   # 磨损模式（ADR-0223）：D 号只放磨损，按 0 走刀心；车床刀补号随 T（ADR-0227）
            if "D" not in w and not lathe:
                warns.append({"line": ln, "level": "error", "text": f"第 {ln} 行：G4{1 if 41 in g else 2} 没写 D 号（磨损模式要写 D，ADR-0223）"})
            st["rc"], st["rcd"] = (41 if 41 in g else 42), (int(w["D"]) if "D" in w else None)
        if 40 in g:
            st["rc"], st["rcd"] = None, None
        tilt_line = False
        dwell = None
        for gg in g:
            if gg == 20:
                st["scale"] = 25.4
                warns.append({"line": ln, "level": "warn", "text": "G20 英制：已按 1 in = 25.4 mm 换算"})
            elif gg == 21:
                st["scale"] = 1.0
            elif gg == 90:
                st["abs"] = True
            elif gg == 91:
                st["abs"] = False
            elif gg in (17, 18, 19):
                st["plane"] = int(gg)
                if m["kind"] == "mill_turn" and (st["mt"] is None or st["mt"][0] == "index"):
                    # 车铣中心：G19 = C 轴分度后 Y 轴铣（ADR-0106 C2b），程序 X 直径、Y、Z，C 锁在分度角；G18 回车削
                    st["mt"] = ("index", st.get("c", 0.0), _b_mill(model, st)) if gg == 19 else None
            elif gg == 96:
                st["css"] = w.get("S", st["css"])
            elif gg == 97:
                st["css"] = None
                if "S" in w:
                    st["rpm"] = w["S"]
            elif gg == 93:                           # 反比时间进给（ADR-0188，书 20 章④）：F 是 1 / 段时间（1/min），每段都要写 F
                st["inv"] = True
                st["per_rev"] = False
            elif gg == 94:
                st["per_rev"] = False
                st["inv"] = False
            elif gg == 95:
                st["per_rev"] = True
                st["inv"] = False
            elif gg == 98:
                if lathe:
                    st["per_rev"] = False
                else:
                    st["ret98"] = True
            elif gg == 99:
                if lathe:
                    st["per_rev"] = True
                else:
                    st["ret98"] = False
            elif gg in (0, 1, 2, 3, 32, 33):
                st["motion"] = 32 if gg in (32, 33) else int(gg)
                st["motion_warned"] = False
                cyc = None
            elif gg in (81, 82, 83, 84) or (not lathe and gg in (73, 74, 76, 85, 86, 87, 89)):
                st["motion"] = int(gg)
                st["motion_warned"] = False
            elif gg == 4:                             # 暂停：P 毫秒（FANUC，带小数点按秒——RS274NGC 写法），X / U 秒；轴字不是移动
                pv = next((v for k, v in words if k == "P"), None)
                if pv is not None:
                    dwell = float(pv) if "." in pv else float(pv) / DWELL_P_MS
                    if "." in pv:
                        warns.append({"line": ln, "level": "warn",
                                      "text": f"第 {ln} 行 G04 P{pv} 带小数点：按秒计（RS274NGC 写法）；FANUC 的 P 是毫秒、不收小数点"})
                else:
                    dwell = w.get("X", w.get("U", 0.0))
            elif gg == 80:
                cyc = None
                st["motion"] = 0
                st["motion_warned"] = False
            elif gg == 68.2 and not lathe:            # 倾斜面：X Y Z 是平面原点（当前坐标），I J K 是 Z-X-Z 欧拉角（ADR-0106 C2a）
                from analysis.cam import tilt as _TT

                o0, R0 = st["frame"] if st["frame"] is not None else (np.zeros(3), np.eye(3))
                pw = o0 + R0 @ np.array(st["pos"])
                org = o0 + R0 @ np.array([w.get("X", 0.0), w.get("Y", 0.0), w.get("Z", 0.0)])
                R = R0 @ _TT.from_zxz(w.get("I", 0.0), w.get("J", 0.0), w.get("K", 0.0))
                st["frame"] = (org, R)
                st["pos"] = [float(v) for v in R.T @ (pw - org)]
                tilt_line = True
            elif gg == 43.4 and not lathe:           # 刀尖跟随（RTCP，ADR-0106 C3a）：X Y Z 是刀尖的工件坐标，回转轴字定刀轴
                st["rtcp"] = True
                st["tlo"] = int(w["H"]) if "H" in w else st.get("tlo")
                st["approach"] = True                    # 从机床 Z 原点到第一个刀位：数控系统按刀尖跟随走，整机仿真不逐点查
            elif gg == 49 and not lathe:
                st["rtcp"] = False
                st["tlo"] = None
            elif gg == 43 and not lathe:                 # 长度补偿号（书 28 章②：回读要比得出 H 写错、G43 漏了）
                st["tlo"] = int(w["H"]) if "H" in w else st.get("tlo")
            elif gg in (54, 55, 56, 57, 58, 59):
                st["wcs"] = int(gg)
            elif gg == 69 and not lathe:
                if st["frame"] is not None:
                    o0, R0 = st["frame"]
                    st["pos"] = [float(v) for v in o0 + R0 @ np.array(st["pos"])]
                st["frame"] = None
            elif gg == 12.1 and lathe:               # 极坐标插补开：程序 X 直径、C 毫米（虚拟轴）
                st["mt"] = "polar"
                st["pos"] = [st["pos"][0], 0.0, st["pos"][2]]
            elif gg == 13.1 and lathe:
                if st["mt"] == "polar":
                    st["pos"] = [2 * math.hypot(st["pos"][0] / 2, st["pos"][1]), 0.0, st["pos"][2]]
                st["mt"] = None
            elif gg == 7.1 and lathe:                # 圆柱插补：G7.1 C 半径 开，G7.1 C0 关；程序 C 是角度（度）
                if w.get("C", 0.0) > 0:
                    st["mt"] = ("cyl", w["C"])
                    st["pos"] = [st["pos"][0], 0.0, st["pos"][2]]
                else:
                    st["mt"] = None
                    st["pos"] = [st["pos"][0], 0.0, st["pos"][2]]
                tilt_line = True
            elif gg == 53.1:                         # 刀轴转到平面法向：刀具在机床 Z 原点（G28 退过）时，转完仍在刀轴方向的最高处
                if st["frame"] is not None and st.get("homed"):
                    st["pos"][2] = max(st["pos"][2], float(_zhome(m, st["tool"])))
                    st["approach"] = "tilt"              # 到走完第一段 XY 为止：机床 Z 在原点，实际位置由数控系统的倾斜面功能定
                tilt_line = True
        if tilt_line:                                # G68.2 / G53.1 这一行的 X Y Z I J K 不是移动
            continue
        if dwell is not None:                        # G04 这一行的 X / U / P 是时间，不是移动
            st["dwell_s"] = st.get("dwell_s", 0.0) + max(dwell, 0.0)
            st["stop_next"] = True                   # 暂停处进给停住：下一段起算要从静止开始（ADR-0161 A1 两遍规划断链）
            continue
        sc = st["scale"]
        if "F" in w:
            st["f"] = w["F"] * sc
        if "S" in w and 50 not in g and 96 not in g:
            if st["css"] is not None:
                st["css"] = w["S"]
            else:
                st["rpm"] = w["S"]
                rpm_req = max(rpm_req, w["S"])
        if 50 in g:
            if "S" in w:
                st["smax"] = w["S"]
            if "X" in w or "Z" in w:
                warns.append({"line": ln, "level": "warn", "text": "G50 X/Z 设定坐标系：本仿真不处理，请用 G54 或刀补"})
            continue
        if 96 in g and "S" in w:
            st["css"] = w["S"]
        # 换刀
        if "T" in w:
            tv = int(w["T"])
            n = tv // 100 if lathe and tv >= 100 else tv
            if lathe:
                if n != st["tool"]:
                    tool_changes.append(ln)
                st["tool"] = n
                tools.append(n)
            else:
                st["pending_tool"] = n
        if 6 in mc:
            if st["pending_tool"] != st["tool"]:
                tool_changes.append(ln)
            st["tool"] = st["pending_tool"]
            tools.append(st["tool"])
        if 3 in mc or 4 in mc:
            st["spin"] = True
            st["ccw"] = 4 in mc                     # 主轴反转：顺逆铣对调（书 10 章④）
        if 5 in mc:
            st["spin"] = False
        if 7 in mc or 8 in mc:                         # 冷却（书 28 章②）
            st["cool"] = True
        if 9 in mc:
            st["cool"] = False
        if lathe and any(x in g for x in (70, 71, 76)):     # 车削固定循环：按 paths 里的展开规则展开（与出刀路同一套）
            P_ = int(w.get("P", 0))
            x0, z0 = st["pos"][0], st["pos"][2]
            try:
                if 71 in g and "P" not in w:
                    g71p = {"d": w.get("U", 1.0), "e": w.get("R", 0.5)}
                    continue
                if 71 in g:
                    pts, f_fin = blocks(P_, int(w["Q"]), z0)
                    exp = _P.g71_expand(pts, x0, z0, (g71p or {}).get("d", 1.0), (g71p or {}).get("e", 0.5),
                                        w.get("U", 0.0), w.get("W", 0.0), w.get("F", st["f"]))
                elif 70 in g:
                    pts, f_fin = blocks(P_, int(w["Q"]), z0)
                    exp = _P.g70_expand(pts, x0, z0, f_fin or st["f"])
                elif "X" not in w and "Z" not in w:
                    pp = f"{P_:06d}"
                    g76p = {"m": int(pp[:2]), "a": int(pp[4:]), "dmin": w.get("Q", 0) / 1000.0}
                    continue
                else:
                    xr, ze, lead = w["X"], w["Z"], w["F"]
                    k, dd, ii = w.get("P", 0) / 1000.0, w.get("Q", 0) / 1000.0, w.get("R", 0.0)
                    if (g76p or {}).get("a", 0):
                        warns.append({"line": ln, "level": "unknown", "text": "G76 斜进（刀尖角 a ≠ 0）：仿真按径向进刀展开"})
                    exp = []
                    for a in _P.g76_depths(k, dd, (g76p or {}).get("m", 1), (g76p or {}).get("dmin", 0.0)):
                        xe = xr + 2 * (k - a) if xr < x0 else xr - 2 * (k - a)
                        exp += [{"t": "rapid", "x": xe + 2 * ii, "z": z0}, {"t": "thread", "x": xe, "z": ze, "pitch": lead},
                                {"t": "rapid", "x": x0, "z": ze}, {"t": "rapid", "x": x0, "z": z0}]
            except (ValueError, KeyError) as exc:
                warns.append({"line": ln, "level": "error", "text": f"固定循环读不懂：{exc}"})
                continue
            for e in exp:
                if e["t"] == "thread":
                    st["f"] = e["pitch"]
                    n0 = len(moves)
                    emit("thread", (e["x"], 0.0, e["z"]), ln, pitch=e["pitch"])
                    if len(moves) > n0:
                        moves[-1]["per_rev"] = True
                else:
                    if "f" in e:
                        st["f"] = e["f"]
                    emit(e["t"], (e["x"], 0.0, e["z"]), ln)
            st["motion"] = 0
            continue
        if 28 in g:
            if lathe:
                st["pos"] = [hx, 0.0, hz]
            elif st["frame"] is not None:            # 倾斜面里回参考点：机床 Z 退到顶（按工件坐标算终点）
                o0, R0 = st["frame"]
                pw = o0 + R0 @ np.array(st["pos"])
                st["frame"], st["pos"] = None, list(pw)
                emit("rapid", (pw[0], pw[1], _zhome(m, st["tool"])), ln, home=True)
                st["frame"] = (o0, R0)
                st["pos"] = list(R0.T @ (np.array(st["pos"]) - o0))
            elif any(k in w for k in "XY"):          # G28 X Y（书 3 章⑬）：先到中间点，再回写了的轴的参考点；没写 Z 时 Z 不动
                mid = [st["pos"][i] if k not in w else (w[k] * st["scale"] if st["abs"] else st["pos"][i] + w[k] * st["scale"])
                       for i, k in enumerate("XYZ")]
                if max(abs(mid[i] - st["pos"][i]) for i in range(3)) > 1e-9:
                    emit("rapid", tuple(mid), ln)
                if "Z" in w:
                    emit("rapid", (mid[0], mid[1], _zhome(m, st["tool"])), ln, home=True)
                warns.append({"line": ln, "level": "unknown",
                              "text": "G28 回 X / Y 参考点：机床文件没写 X、Y 参考点在工件坐标里的位置，仿真停在中间点，"
                                      "之后到下一个刀位那段快移的碰撞和时间没按实际算"})
            else:
                emit("rapid", (st["pos"][0], st["pos"][1], _zhome(m, st["tool"])), ln, home=True)
            st["homed"] = True
            continue
        if m["kind"] == "mill_turn" and "C" in w and (st["mt"] is None or st["mt"][0] == "index"):
            st["c"] = w.pop("C")                    # C 轴分度（不在插补里）：记下角度，分度铣按它换工件坐标
            if st["mt"] is not None:
                st["mt"] = ("index", st["c"], _b_mill(model, st))
        sub = model.get("sub_spindle") if lathe else None
        if sub:                                     # 双主轴：副主轴移动 / C 轴的字只动副主轴，不动刀（ADR-0106 C4b-1）
            for a in (sub["axis"], sub.get("c_axis")):
                if a and a in w:
                    w.pop(a)
        if lathe and "B" in w and any(a["id"] == "B" for a in model.get("axes", [])):
            st["bdeg"] = w.pop("B")                 # B 轴车削：B 定位（ADR-0106 C4a）
            if not any(k in w for k in "XZUW"):
                continue
        if st["mt"] is not None and "C" in w and not any(k in w for k in "XYZUW"):
            w["Y"] = w["C"]                         # 车铣插补里只写 C 的段：C 是第二个坐标
        if st["mt"] is not None and "C" in w:
            w["Y"] = w["C"]
        rws = [k for k in rot_ids if k in w]
        rot_b = None
        if rws:
            rot_b = dict(st["rot"])
            for k in rws:
                rot_b[k] = w[k] if st["abs"] else rot_b.get(k, 0.0) + w[k]
        nr = None if st["rtcp"] or lathe else (m.get("nonrtcp") or {}).get(st["tool"])
        if rws and ix_ax is not None and nr is None and not st["rtcp"] and 28 not in g \
                and (any(k in w for k in "XYZ") and st["motion"] in (0, 1) or st["motion"] == 1):   # 只写 A 的 G01 也是切削（环槽）
            # 四轴立加联动（缠绕，ADR-0376）：机床 X Y Z、A 同时线性插补，刀尖在工件上走弯——按 A 每 1° 拆一小段，
            # 各点工件坐标 = c + Mᵀ(A)·(p′ − c)、刀轴 = Mᵀ·Z；F 按 FANUC 合成速度（度当毫米），每小段记合成路程 deg_len
            from analysis.cam import kinematics as _K

            tgt = list(st["pos"])
            for i, a_ in enumerate("XYZ"):
                if a_ in w:
                    tgt[i] = w[a_] * sc if st["abs"] else tgt[i] + w[a_] * sc
            aid = ix_ax["id"]
            th0, th1 = float(st["rot"].get(aid, 0.0)), float(rot_b[aid])
            kk = max(1, math.ceil(abs(th1 - th0) / 1.0))
            comp = math.sqrt(sum((tgt[i] - st["pos"][i]) ** 2 for i in range(3)) + (th1 - th0) ** 2)
            cc = np.asarray(m.get("index_center_mm") or [0.0, 0.0, 0.0], float)

            def _wk(j, th0=th0, th1=th1, kk=kk, tgt=tgt, cc=cc, aid=aid):
                th = th0 + (th1 - th0) * j / kk
                Mt = _K.rot(ix_ax["direction"], th).T
                pp = np.array([st["pos"][i] + (tgt[i] - st["pos"][i]) * j / kk for i in range(3)])
                return tuple(float(v) for v in cc + Mt @ (pp - cc)), tuple(float(v) for v in Mt[:, 2]), {aid: th}

            prev = _wk(0)
            for j in range(1, kk + 1):
                cur = _wk(j)
                moves.append({"t": "rapid" if st["motion"] == 0 else "feed", "a": prev[0], "b": cur[0], "line": ln, "tool": st["tool"],
                              "f": st["f"], "per_rev": False, "inv": st.get("inv", False), "inv_k": kk, "deg_len": comp / kk,
                              "css": None, "rpm": st["rpm"], "smax": st["smax"], "spin": st["spin"], "cool": st.get("cool", False),
                              "wcs": st.get("wcs"), "tlo": st.get("tlo"),
                              "axis": prev[1], "axis_b": cur[1], "rot_a": prev[2], "rot_b": cur[2], "index4": True})
                prev = cur
            st["pos"], st["rot"] = tgt, rot_b
            Mt = _K.rot(ix_ax["direction"], th1).T
            st["frame"] = None if abs(math.remainder(th1, 360.0)) < 1e-9 else (cc - Mt @ cc, Mt)
            if st["motion"] == 1 and st["f"] <= 0:
                warns.append({"line": ln, "level": "error", "text": "G01 没有进给速度 F"})
            continue
        if rws and ix_ax is not None and nr is None and not st["rtcp"] and not any(k in w for k in "XYZ"):
            # 四轴分度（ADR-0375）：只转转台的段——刀不动，之后的 X Y Z 是转台转过 A 以后、以工件零点（在 A 轴线上）为原点的坐标；
            # 记成倾斜面（工件坐标 = Mᵀ · 程序坐标，M 使工件转到当前角度），A 回 0 就取消
            from analysis.cam import kinematics as _K

            _rot_only(st, rot_b)
            st["rot"] = rot_b
            th = float(rot_b[ix_ax["id"]])
            if abs(math.remainder(th, 360.0)) < 1e-9:
                st["frame"] = None
            else:                                        # 工件坐标 = c + Mᵀ·(p′ − c)，c 是 A 轴线上一点（设置 index_center_mm）
                Mt = _K.rot(ix_ax["direction"], th).T
                cc = np.asarray(m.get("index_center_mm") or [0.0, 0.0, 0.0], float)
                st["frame"] = (cc - Mt @ cc, Mt)
            continue
        if nr is not None and (rot_b is not None or any(k in w for k in "XYZ")) and 28 not in g:
            # 非 RTCP 的五轴联动（ADR-0106 C3c-2）：程序是机床各轴位置，按刀长、工件零点正解成工件坐标里的刀尖与刀轴；
            # 机床直线插补时刀尖走弯，按回转轴每 1° 拆一小段
            from analysis.cam import fiveaxis as _FA
            from analysis.cam import kinematics as _K

            rb = rot_b if rot_b is not None else dict(st["rot"])
            if not any(k in w for k in "XYZ"):
                _rot_only(st, rb)
                st["rot"] = rb                           # 只转回转轴（刀具在机床 Z 原点）：定位
                continue
            lin = [a["id"] for a in model["axes"] if a["type"] == "linear"]
            qa = {**dict(zip(lin, st["pos"])), **st["rot"]}
            tgt = list(st["pos"])
            for i, a in enumerate("XYZ"):
                if a in w:
                    tgt[i] = w[a] * sc if st["abs"] else tgt[i] + w[a] * sc
            qb = {**dict(zip(lin, tgt)), **rb}
            k = max(1, math.ceil(max([abs(qb[r] - qa.get(r, 0.0)) for r in rb] + [0.0]) / 1.0))
            off = np.asarray(nr["off"], float)
            prev = None
            for j in range(k + 1):
                q = {x: qa.get(x, 0.0) + (qb[x] - qa.get(x, 0.0)) * j / k for x in qb}
                tip, ax = _K.forward(model, q, float(nr["L"]))
                cur = (tuple(float(v) for v in tip - off), tuple(float(v) for v in ax), {r: q[r] for r in rb})
                if prev is not None:
                    moves.append({"t": "rapid" if st["motion"] == 0 else "feed", "a": prev[0], "b": cur[0], "line": ln, "tool": st["tool"],
                                  "f": st["f"], "per_rev": False, "inv": st.get("inv", False), "inv_k": k,
                                  "css": None, "rpm": st["rpm"], "smax": st["smax"], "spin": st["spin"],
                                  "axis": prev[1], "axis_b": cur[1], "rot_a": prev[2], "rot_b": cur[2], "nonrtcp": True})
                prev = cur
            st["pos"], st["rot"] = tgt, rb
            if st["motion"] == 1 and st["f"] <= 0:
                warns.append({"line": ln, "level": "error", "text": "G01 没有进给速度 F"})
            continue
        if rws and not st["rtcp"]:
            if any(k in w for k in "XYZ"):
                warns.append({"line": ln, "level": "error",
                              "text": "回转轴和直线轴同一段、没开刀尖跟随（G43.4），也没给这把刀的刀长和工件零点：非 RTCP 的五轴程序读不了"})
            _rot_only(st, rot_b)
            st["rot"] = rot_b                            # 刀尖跟随外单写回转轴：定位（刀具在机床 Z 原点），不算走刀
            continue
        if (any(k in w for k in "XYZUW") or rot_b is not None) and not (lathe and 28 in g):
            tgt = list(st["pos"])
            for i, a in enumerate("XYZ"):
                if a in w:
                    v = w[a] * sc
                    tgt[i] = v if st["abs"] else tgt[i] + v
            if lathe:
                if "U" in w:
                    tgt[0] += w["U"] * sc
                if "W" in w:
                    tgt[2] += w["W"] * sc
            mo = st["motion"]
            if mo is None:                                   # 运动方式不明（前面有不认的 G 码）：不仿真，位置按程序终点记
                if not st.get("motion_warned"):
                    unknown(ln, f"运动方式不明（前面不认的 {_gfmt(st.get('motion_g', 0))} 之后只写了坐标）：从这一段起到下一个 "
                                "G00 / G01 / G02 / G03 的刀路没仿真")
                    st["motion_warned"] = True
                st["pos"] = list(tgt)
                if 30 in mc or 2 in mc:
                    end_ln = ln
                    break
                continue
            if mo in (74, 84):                               # 刚性攻丝（G74 左旋）：进到底、主轴反转按同样螺距退回 R 平面（ADR-0106 Q3b）
                cyc = _cycle(cyc, w, st, sc)
                if cyc["missing"]:
                    unknown(ln, f"钻孔循环第一个孔没写 {'、'.join(cyc['missing'])}：按 R2、Z0 算，孔深与退刀没核对")
                x, y = tgt[0], tgt[1]
                z0 = cyc["init"]
                pitch = st["f"] / st["rpm"] if st["rpm"] > 0 else 0.0
                emit("rapid", (x, y, st["pos"][2]), ln, cycle=True)   # 先在当前高度定位 XY（G99 时就是上一个孔的 R 平面），再快移到 R（M49 P0-7）
                emit("rapid", (x, y, cyc["r"]), ln, cycle=True)
                for zd in _tap_pecks(cyc["r"], cyc["z"], cyc["q"] if "Q" in w or cyc.get("tap_q") else 0.0):   # 啄式攻丝 Q：每刀退回 R（ADR-0295）
                    emit("feed", (x, y, zd), ln, cycle=True, tap=pitch)
                    emit("feed", (x, y, cyc["r"]), ln, cycle=True, tap=pitch)
                cyc["tap_q"] = cyc["q"] > 0 and ("Q" in w or cyc.get("tap_q"))
                emit("rapid", (x, y, z0 if st["ret98"] else cyc["r"]), ln, cycle=True)
            elif mo == 87:                                   # 背镗（ADR-0293）：料在零件底面（倒扣），高度图 / dexel 都不去料、不查碰
                cyc = _cycle(cyc, w, st, sc)
                if not st["ret98"]:
                    warns.append({"line": ln, "level": "error", "text": "G87 背镗只能 G98（回初始平面）：G99 时 FANUC 报警"})
                if not st.get("g87_warned"):
                    warns.append({"line": ln, "level": "unknown",
                                  "text": "G87 背镗：料在零件底面，仿真没去料、没查碰（工件下面要空出刀刃高度 + 2 mm）；"
                                          "偏移方向由数控系统参数定（FANUC 5101 RD1 / RD2），首件单段确认"})
                    st["g87_warned"] = True
                if cyc["missing"]:
                    unknown(ln, f"钻孔循环第一个孔没写 {'、'.join(cyc['missing'])}：按 R2、Z0 算，孔深与退刀没核对")
                x, y = tgt[0], tgt[1]
                emit("rapid", (x, y, st["pos"][2]), ln, cycle=True)   # 只在初始平面定位；孔里的动作按时间记
                if st["f"] > 0 and cyc["z"] > cyc["r"]:
                    st["dwell_s"] = st.get("dwell_s", 0.0) + (cyc["z"] - cyc["r"]) / st["f"] * 60.0
                if cyc["p"] > 0:
                    st["dwell_s"] = st.get("dwell_s", 0.0) + cyc["p"] / DWELL_P_MS
                st["pos"] = [x, y, cyc["init"]]
            elif mo in (81, 82, 83, 73, 76, 85, 86, 89):
                cyc = _cycle(cyc, w, st, sc)
                if mo == 76 and not st.get("g76_warned"):        # 精镗（ADR-0288）：孔底主轴定向、刀尖偏移 Q 后快退
                    warns.append({"line": ln, "level": "unknown",
                                  "text": "G76 精镗：孔底主轴定向、刀尖按 Q 偏移后快退，偏移方向由数控系统参数定（FANUC 5101 RD1 / RD2），"
                                          "仿真按原地快退算；首件确认主轴定向后刀尖朝孔中心退"})
                    st["g76_warned"] = True
                if cyc["missing"]:
                    unknown(ln, f"钻孔循环第一个孔没写 {'、'.join(cyc['missing'])}：按 R2、Z0 算，孔深与退刀没核对")
                x, y = tgt[0], tgt[1]
                z0 = cyc["init"]
                emit("rapid", (x, y, st["pos"][2]), ln, cycle=True)   # 先在当前高度定位 XY（G99 时就是上一个孔的 R 平面），再快移到 R（M49 P0-7）
                emit("rapid", (x, y, cyc["r"]), ln, cycle=True)
                if mo == 83 and cyc["q"] > 0:
                    depth, first = cyc["r"], True
                    while depth > cyc["z"] + 1e-9:            # 每次钻 Q 深，退回 R 平面排屑，再快移到上次深度上方 0.5 mm 继续
                        nd = max(depth - cyc["q"], cyc["z"])
                        if not first:
                            emit("rapid", (x, y, depth + G73_RETRACT_MM), ln, cycle=True)
                        emit("feed", (x, y, nd), ln, cycle=True)
                        emit("rapid", (x, y, cyc["r"]), ln, cycle=True)
                        depth, first = nd, False
                elif mo == 73 and cyc["q"] > 0:                # 高速深孔：每次钻 Q 深，回退一点断屑（不退回 R 平面）
                    depth = cyc["r"]
                    while depth > cyc["z"] + 1e-9:
                        nd = max(depth - cyc["q"], cyc["z"])
                        emit("feed", (x, y, nd), ln, cycle=True)
                        if nd > cyc["z"] + 1e-9:
                            emit("rapid", (x, y, nd + G73_RETRACT_MM), ln, cycle=True)
                        depth = nd
                else:
                    emit("feed", (x, y, cyc["z"]), ln, cycle=True)
                if mo in (82, 89) and cyc["p"] > 0:             # 孔底暂停 P 毫秒
                    st["dwell_s"] = st.get("dwell_s", 0.0) + cyc["p"] / DWELL_P_MS
                if mo in (85, 89):                             # 镗孔：按进给退回 R 平面
                    emit("feed", (x, y, cyc["r"]), ln, cycle=True)
                emit("rapid", (x, y, z0 if st["ret98"] else cyc["r"]), ln, cycle=True)
            elif mo in (2, 3) and st["mt"] is not None:
                warns.append({"line": ln, "level": "error", "text": "车铣插补（G12.1 / G7.1）里的圆弧还读不了（ADR-0106 C2b）"})
                st["pos"] = list(tgt)
            elif mo in (2, 3) and st["rtcp"]:
                warns.append({"line": ln, "level": "error", "text": "刀尖跟随（G43.4）里的圆弧还读不了（五轴联动刀路都是直线段，ADR-0106 C3a）"})
                st["pos"] = list(tgt)
            elif mo in (2, 3):
                if st["f"] <= 0:
                    warns.append({"line": ln, "level": "error", "text": f"G0{mo} 没有进给速度 F"})
                arc_issues: list = []                        # 铣床 G18 / G19 的圆弧按平面算（ADR-0361）
                for p in _arc(st, tgt, w, mo, lathe, sc, arc_issues):
                    emit("feed", p, ln, arc=True)
                warns.extend({"line": ln, **it, "text": f"第 {ln} 行：{it['text']}"} for it in arc_issues)
            elif mo == 32:                                   # 车螺纹：F 是螺距（每转走一个螺距），与 G98 / G99 无关
                n0 = len(moves)
                emit("thread", tgt, ln, pitch=st["f"])
                if len(moves) > n0:
                    moves[-1]["per_rev"] = True
            elif st["rtcp"]:                                 # 刀尖跟随：刀尖直线走，刀轴按回转轴角度从起点转到终点
                from analysis.cam import fiveaxis as _FA

                ra, rb = dict(st["rot"]), (rot_b if rot_b is not None else dict(st["rot"]))
                emit("rapid" if mo == 0 else "feed", tgt, ln, rtcp=True, rot_a=ra, rot_b=rb,
                     axis=tuple(float(v) for v in _FA.axis_from_rotary(model, ra)),
                     axis_b=tuple(float(v) for v in _FA.axis_from_rotary(model, rb)))
                st["rot"] = rb
                if mo == 1 and st["f"] <= 0:
                    warns.append({"line": ln, "level": "error", "text": "G01 没有进给速度 F"})
            else:
                emit("rapid" if mo == 0 else "feed", tgt, ln)
                if mo == 1 and st["f"] <= 0:
                    warns.append({"line": ln, "level": "error", "text": "G01 没有进给速度 F"})
        if 30 in mc or 2 in mc:
            end_ln = ln
            break
    if end_ln is not None:                          # M30 / M02 之后还有程序段：不会执行（子程序 O 号开头的另算，M49）
        after = []
        for k in range(end_ln, len(lines)):
            t = _strip(lines[k])
            if t.startswith("O") or t == "%":
                break
            if t and WORD.search(t):
                after.append(k + 1)
        if after:
            warns.append({"line": after[0], "level": "warn",
                          "text": f"第 {after[0]} 行起 {len(after)} 段在 M30 / M02（第 {end_ln} 行）之后，不会执行：程序结束写早了？"})
    if wear_comp:
        warns += comp_rules(moves, st.get("rc"), lathe=lathe)
    return {"moves": moves, "tools": sorted(set(tools)), "tool_changes": tool_changes, "warnings": warns, "rpm_req": rpm_req,
            "lathe": lathe, "dwell_s": st.get("dwell_s", 0.0), "rot_only_s": st.get("rot_only_s", 0.0)}


def comp_rules(moves, rc_end, lathe=False) -> list:
    """磨损模式刀补的规则（ADR-0223 第 4 条）：开、关补偿的段是 G17 里 XY 有移动的直线（不是圆弧）；
    补偿中每段 XY 都要动；补偿中不换刀；程序结束时补偿已关。违反报错误。
    车床（G18，ADR-0227）：开、关补偿的段是有移动的 G00 / G01，补偿中可以只走 X 或只走 Z；补偿中不车螺纹"""
    out, prev = [], None

    def err(mv, text):
        out.append({"line": mv["line"], "level": "error", "text": f"第 {mv['line']} 行：{text}"})

    for mv in moves:
        if mv.get("home"):
            continue
        cur = mv.get("rc")
        if lathe:
            if cur and mv["t"] == "thread":
                err(mv, "刀尖圆弧补偿中车螺纹：要先 G40 关补偿（大隈 P-90，ADR-0227）")
            if cur != (prev or {}).get("rc") and (mv.get("arc") or mv["t"] not in ("rapid", "feed")):
                err(mv, "开、关刀尖圆弧补偿的那一段要是 G00 / G01 直线，不能是圆弧（ADR-0227）")
            if cur and prev and prev.get("rc") and mv.get("tool") != prev.get("tool"):
                err(mv, "刀尖圆弧补偿没关（G40）就换了刀（ADR-0227）")
            prev = mv
            continue
        xy = abs(mv["b"][0] - mv["a"][0]) > 1e-9 or abs(mv["b"][1] - mv["a"][1]) > 1e-9
        if cur != (prev or {}).get("rc"):
            if mv.get("arc") or not xy:
                err(mv, "开刀具半径补偿的那一段要是 XY 平面里的 G00 / G01 直线，不能是圆弧或只走 Z（ADR-0223）" if cur else
                    "关刀具半径补偿的那一段要是 XY 平面里的 G00 / G01 直线，不能是圆弧或只走 Z（ADR-0223）")
        elif cur and not xy:
            err(mv, "刀具半径补偿中有只走 Z 的段：数控系统前瞻看不到下一段的方向，可能过切（ADR-0223）")
        if cur and prev and prev.get("rc") and mv.get("tool") != prev.get("tool"):
            err(mv, "刀具半径补偿没关（G40）就换了刀（ADR-0223）")
        prev = mv
    if rc_end:
        out.append({"line": None, "level": "error", "text": "程序结束时刀具半径补偿还开着（没写 G40，ADR-0223）"})
    return out


def _cycle(old, w, st, sc):
    """钻镗循环的初始平面、R 平面、孔底（绝对 Z）、每次深 Q、孔底暂停 P（毫秒）。模态：没写的沿用上一个孔的。
    G91 时 R 是从初始平面量的增量、Z 是从 R 平面量的增量（FANUC 固定循环的规定；M49 改，原来当绝对值）。
    第一个孔就没写 R / Z 时沿用旧缺省（R2、Z0），由调用处报未知"""
    old = old or {}
    init = old.get("init", st["pos"][2])
    if st["abs"]:
        r = w["R"] * sc if "R" in w else old.get("r", 2.0)
        z = w["Z"] * sc if "Z" in w else old.get("z", 0.0)
    else:
        r = init + w["R"] * sc if "R" in w else old.get("r", init)
        z = r + w["Z"] * sc if "Z" in w else old.get("z", r)
    missing = [k for k in "RZ" if k not in w and k.lower() not in old]
    return {"init": init, "r": r, "z": z, "q": abs(w["Q"]) * sc if "Q" in w else old.get("q", 0.0),
            "p": w["P"] if "P" in w else old.get("p", 0.0), "missing": missing, "tap_q": old.get("tap_q", False)}


def _b_mill(model, st) -> float:
    """分度铣时铣刀的 B 角：B 轴车铣中心（机床有 B 轴）按程序里最近一次 B 定位，其他车铣中心是径向动力刀（0）"""
    return float(st.get("bdeg", 0.0)) if any(a["id"] == "B" for a in (model or {}).get("axes", [])) else 0.0


def _mill_kind(mt) -> str:
    """车铣铣削段的种类：polar（极坐标插补）、cyl（圆柱插补）、index（C 轴分度 + Y 轴铣）"""
    return "polar" if mt == "polar" else "index" if mt[0] == "index" else "cyl"


def _arc(st, tgt, w, mo, lathe, sc, issues=None):
    """圆弧插补拆成小直线段（每段 ≤ 3°）。issues（列表）给了就把读圆弧时发现的毛病放进去（M49）：
    终点离圆（I J K 圆弧，起点半径与终点半径差）、R 比半弦短、R 写整圆、没有圆心——差在 ARC_TOL_MM 以内不报，
    超过 ARC_ERR_MM 是错误，中间是提示（各数控系统的允差参数不同）"""
    a = st["pos"]
    plane = 17 if lathe else st.get("plane", 17)
    if lathe:                                   # (u, v) = (z, 半径)
        ua, va, ub, vb = a[2], a[0] / 2, tgt[2], tgt[0] / 2
        ci, cj = w.get("K", 0.0) * sc, w.get("I", 0.0) * sc
    elif plane == 18:                           # 铣床 G18（ADR-0361）：(u, v) = (Z, X)，ISO 转向在这个坐标系里看
        ua, va, ub, vb = a[2], a[0], tgt[2], tgt[0]
        ci, cj = w.get("K", 0.0) * sc, w.get("I", 0.0) * sc
    elif plane == 19:                           # 铣床 G19：(u, v) = (Y, Z)
        ua, va, ub, vb = a[1], a[2], tgt[1], tgt[2]
        ci, cj = w.get("J", 0.0) * sc, w.get("K", 0.0) * sc
    else:
        ua, va, ub, vb = a[0], a[1], tgt[0], tgt[1]
        ci, cj = w.get("I", 0.0) * sc, w.get("J", 0.0) * sc
    cw = mo == 2
    if "R" in w:
        r = w["R"] * sc
        dx, dy = ub - ua, vb - va
        q = math.hypot(dx, dy)
        h = math.sqrt(max(r * r - (q / 2) ** 2, 0.0))
        if issues is not None:
            short = q / 2 - abs(r)
            if q < 1e-9:
                issues.append({"level": "warn", "text": f"G0{mo} 用 R 写了整圆（起点 = 终点）：FANUC 不动，几乎一定是写错了；整圆要用 I J K"})
            elif short > ARC_TOL_MM:
                issues.append({"level": "error" if short > ARC_ERR_MM else "warn",
                               "text": f"G0{mo} 的 R{abs(r):g} 比半弦长 {q / 2:.4f} 短 {short:.4f} mm：圆弧画不出来，数控系统会报警或按半圆走"})
        mx, my = (ua + ub) / 2, (va + vb) / 2
        nx, ny = -dy / max(q, 1e-12), dx / max(q, 1e-12)
        sgn = (-1 if cw else 1) * (1 if r > 0 else -1)
        cu, cv = mx + sgn * h * nx, my + sgn * h * ny
    else:
        cu, cv = ua + ci, va + cj
        if issues is not None:
            r0, r1 = math.hypot(ua - cu, va - cv), math.hypot(ub - cu, vb - cv)
            if r0 < 1e-9:
                issues.append({"level": "error", "text": f"G0{mo} 没有圆心（没写 I J K，也没写 R）"})
            elif abs(r1 - r0) > ARC_TOL_MM:
                issues.append({"level": "error" if abs(r1 - r0) > ARC_ERR_MM else "warn",
                               "text": f"G0{mo} 终点不在圆上：起点半径 {r0:.4f}、终点半径 {r1:.4f}，差 {abs(r1 - r0):.4f} mm"
                                       "（数控系统超出允差会报警，允差内按螺旋走）；仿真最后一段直接连到终点"})
    t0 = math.atan2(va - cv, ua - cu)
    t1 = math.atan2(vb - cv, ub - cu)
    rad = math.hypot(ua - cu, va - cv)
    if cw:
        while t1 >= t0 - 1e-12:
            t1 -= 2 * math.pi
    else:
        while t1 <= t0 + 1e-12:
            t1 += 2 * math.pi
    if math.hypot(ub - ua, vb - va) < 1e-9:       # 整圆
        t1 = t0 + (-2 * math.pi if cw else 2 * math.pi)
    n = max(2, int(abs(t1 - t0) / math.radians(3)) + 1)
    if rad > ARC_SAG_MM:                          # 同时弦高 ≤ ARC_SAG_MM（书 3-⑤：大半径按 3° 拆弦高可达 R·(1 − cos 1.5°)，三维比对误报；ADR-0180）
        n = max(n, math.ceil(abs(t1 - t0) / (2 * math.acos(1 - ARC_SAG_MM / rad)) - 1e-9))
    out = []
    for k in range(1, n + 1):
        t = t0 + (t1 - t0) * k / n
        u, v = cu + rad * math.cos(t), cv + rad * math.sin(t)
        if lathe:
            out.append((2 * v, 0.0, u))
        elif plane == 18:                         # 第三轴 Y 线性（螺旋）
            out.append((v, a[1] + (tgt[1] - a[1]) * k / n, u))
        elif plane == 19:                         # 第三轴 X 线性
            out.append((a[0] + (tgt[0] - a[0]) * k / n, u, v))
        else:
            out.append((u, v, a[2] + (tgt[2] - a[2]) * k / n))
    out[-1] = tuple(tgt)
    return out


# ---------------------------------------------------------------- 加工时间
def _rpm(mv, x_diam, m):
    cap = min(mv["smax"] or m["max_rpm"], m["max_rpm"])
    if mv["css"]:
        return min(1000.0 * mv["css"] / (math.pi * max(abs(x_diam), 1e-3)), cap)
    return min(mv["rpm"], m["max_rpm"])


def rot_rapid_s(ra, rb, m) -> float:
    """回转轴快移用时（秒，ADR-0385）：各回转轴同时转，取最慢的——|Δ角| / 该轴快移速度（°/min，机床模型 axes[].rapid）。
    机床没写这根轴的快移速度时不计（还是下限）"""
    if not rb:
        return 0.0
    rap = {a["id"]: float(a["rapid"]) for a in (m.get("model") or {}).get("axes", []) if a["type"] == "rotary" and a.get("rapid")}
    return 60.0 * max((abs(float(v) - float((ra or {}).get(k, 0.0))) / rap[k] for k, v in rb.items() if k in rap), default=0.0)


def move_time(mv, m, lathe):
    """一段的时间（秒）。快移各轴同时走，取最慢的轴；切削按进给速度，每转进给按当时转速（G96 时随直径变）分段积分。
    车铣的铣削段（极坐标、圆柱插补）按工件坐标里的路程算：快移取最慢的直线轴，切削按每分进给（每转进给时乘主轴转速）"""
    if mv.get("inv") and mv["t"] != "rapid":       # G93：这一段用时 1 / F 分钟，与路程无关
        return 60.0 / max(mv["f"], 1e-9) / mv.get("inv_k", 1)   # 非 RTCP 回读把一段拆成 k 小段，各占 1/k
    if mv.get("deg_len") is not None:              # 四轴联动（ADR-0376）：F 是合成速度（度当毫米），快移取最慢的轴（含 A）
        if mv["t"] != "rapid":
            return 60.0 * mv["deg_len"] / max(mv["f"], 1e-9)
        rr = m["rapid"]
        lin = [abs(mv["b"][i] - mv["a"][i]) for i in range(3)]
        da = max((abs(float(v) - float((mv.get("rot_a") or {}).get(k, 0.0))) for k, v in (mv.get("rot_b") or {}).items()), default=0.0)
        ra = next((float(a["rapid"]) for a in (m.get("model") or {}).get("axes", []) if a["type"] == "rotary" and "rapid" in a), None)
        return 60.0 * max(max(lin) / min(rr.values()), da / ra if ra else 0.0)
    if mv.get("pieces"):
        L = sum(math.dist(p0, p1) for p0, p1, _w in mv["pieces"])
        if mv.get("cyl") and mv["t"] != "rapid":   # 圆柱插补的 F 是参考半径 r 处展开面上的速度：路程按 r·ΔC 算，不按刀尖半径（书 23 章②）
            rr, dc = mv["cyl"]
            L = math.sqrt((rr * math.radians(dc)) ** 2 + (mv["b"][2] - mv["a"][2]) ** 2 + ((mv["b"][0] - mv["a"][0]) / 2) ** 2)
        if mv["t"] == "rapid":
            return 60.0 * L / min(m["rapid"].values())
        f = mv["f"] * (mv["rpm"] if mv["per_rev"] else 1.0)
        return 60.0 * L / max(f, 1e-9)
    a, b = mv["a"], mv["b"]
    if lathe:
        d = (abs(b[0] - a[0]) / 2, 0.0, abs(b[2] - a[2]))
    else:
        d = tuple(abs(b[i] - a[i]) for i in range(3))
    if mv["t"] == "rapid":
        rr = m["rapid"]
        t_lin = 60.0 * max(d[0] / rr["x"], d[1] / rr.get("y", rr["x"]), d[2] / rr["z"])
        if mv.get("rot_b") is not None:            # 五轴快移（刀尖跟随 / 非 RTCP）：回转轴同时转，取较慢的（ADR-0385）
            return max(t_lin, rot_rapid_s(mv.get("rot_a"), mv["rot_b"], m))
        return t_lin
    L = math.sqrt(sum(v * v for v in d))
    if not mv["per_rev"]:
        return 60.0 * L / max(mv["f"], 1e-9)
    n = max(1, int(L / 0.5))
    t = 0.0
    for k in range(n):
        x = a[0] + (b[0] - a[0]) * (k + 0.5) / n
        rpm = _rpm(mv, x, m)
        t += 60.0 * (L / n) / max(mv["f"] * rpm, 1e-9)
    return t


def _axes_ids(lathe: bool) -> str:
    return "XZ" if lathe else "XYZ"


def vec_(mv, lathe):
    a, b = mv["a"], mv["b"]
    if lathe:
        return [abs(b[0] - a[0]) / 2, 0.0, abs(b[2] - a[2])]
    return [abs(b[i] - a[i]) for i in range(3)]


def _plan_times(parsed, m, naive):
    """ADR-0161 A1–A4：按机床文件的加速度（加加速度）做两遍规划，→ (每段时间 | None, time_model, 说明)。
    不能规划（没有加速度、含五轴联动或极坐标 / 圆柱插补的段）→ None：整个程序按下限算（lower_bound），不拿一半规划一半不规划冒充估计"""
    from analysis.cam import dynamics as D
    from analysis.cam import motion as MO

    model = m.get("model")
    if not model:
        return None, "lower_bound", []
    lathe = parsed["lathe"]
    ids = _axes_ids(lathe)
    dyn = D.dynamics(model, ids)
    ax = dyn["axes"]
    have = [k for k in ax if ax[k]["accel"] is not None]
    if not have:
        return None, "lower_bound", []
    notes = []
    lack = [k.upper() for k in ax if ax[k]["accel"] is None]
    if lack:
        return None, "lower_bound", [f"{'、'.join(lack)} 轴没写加速度：加减速没算，按下限算"]
    if any(mv.get("pieces") or mv.get("rot_b") is not None for mv in parsed["moves"]):
        return None, "lower_bound", ["程序里有五轴联动或极坐标、圆柱插补的段：回转轴的加减速没算，按下限算"]
    s_curve = all(ax[k]["jerk"] is not None for k in ax)
    if not s_curve:
        notes.append("未计加加速度：有加速度、没有（全部）轴的加加速度，按梯形算")
    la = dyn["lookahead"]
    if la is None:
        notes.append("没写前瞻段数：按不限前瞻算")
    eps = dyn["corner_tol"]
    rates = {k: float(m["rapid"][k]) / 60.0 for k in ids.lower() if k in m.get("rapid", {})}
    if len(rates) < len(ids):
        return None, "lower_bound", ["快移速度不全：加减速没算，按下限算"]
    mode = dyn["rapid_mode"]
    if mode == "unknown" and any(mv["t"] == "rapid" and sum(x > 1e-9 for x in vec_(mv, lathe)) > 1 for mv in parsed["moves"]):
        notes.append("没写快移方式：多轴快移按直线插补算（比各轴独立走慢的一种）")
    corner_unknown = False

    def vec(mv):
        a, b = mv["a"], mv["b"]
        if lathe:
            return [abs(b[0] - a[0]) / 2, 0.0, abs(b[2] - a[2])]
        return [abs(b[i] - a[i]) for i in range(3)]

    def sel(d):
        return [d[0], d[2]] if lathe else d

    keys = list(ids.lower())
    acc = [ax[k]["accel"] for k in keys]
    jrk = [ax[k]["jerk"] for k in keys]
    n = len(parsed["moves"])
    out = [None] * n
    # 快移：每段静止到静止
    for i, mv in enumerate(parsed["moves"]):
        if mv["t"] != "rapid":
            continue
        d = sel(vec(mv))
        out[i] = MO.rapid_time(d, [rates[k] for k in keys], acc, jrk if s_curve else [None] * len(keys), mode == "dogleg")
    # 进给：连着走的一串
    i = 0
    while i < n:
        mv = parsed["moves"][i]
        if mv["t"] == "rapid":
            i += 1
            continue
        chain = [i]
        j = i + 1
        while j < n:
            nx = parsed["moves"][j]
            if nx["t"] == "rapid" or nx["tool"] != mv["tool"] or nx.get("stop_before"):
                break
            chain.append(j)
            j += 1
        i = j
        segs = []                                   # (索引, L, u, vm, a, J)
        for k in chain:
            d = vec(parsed["moves"][k])
            L = math.sqrt(sum(x * x for x in d))
            if L < 1e-9 or naive[k] <= 0:
                out[k] = naive[k]
                continue
            u = sel([x / L for x in d])
            mvx = [q for q in range(len(keys)) if u[q] > 1e-9]
            a_p = min(acc[q] / u[q] for q in mvx)
            J_p = min(jrk[q] / u[q] for q in mvx) if s_curve else None
            segs.append((k, L, u, L / naive[k], a_p, J_p))
        if not segs:
            continue
        lengths = [x[1] for x in segs]
        vm = [x[3] for x in segs]
        a_l = [x[4] for x in segs]
        J_l = [x[5] for x in segs] if s_curve else None
        caps = []
        for q in range(len(segs) - 1):
            phi = MO.turn_angle(segs[q][2], segs[q + 1][2])
            if phi < MO.TINY_ANGLE:
                caps.append(MO.INF)
            elif eps is None:
                caps.append(0.0)
                corner_unknown = True
            else:
                aa = min(a_l[q], a_l[q + 1])
                jj = None if J_l is None else min(J_l[q], J_l[q + 1])
                caps.append(MO.corner_speed(phi, aa, eps, jj, lengths[q], lengths[q + 1]))
        ts = MO.plan_chain(lengths, vm, a_l, J_l, caps, la)
        for x, t in zip(segs, ts, strict=True):
            out[x[0]] = t
    if corner_unknown:
        notes.append("没写拐角容差：有转角的拐角按准停（速度 0）算，偏慢")
    return out, ("s_curve" if s_curve else "trapezoid"), notes


def timing(parsed, m):
    lathe = parsed["lathe"]
    cut = rap = 0.0
    Lc = Lr = 0.0
    naive = [move_time(mv, m, lathe) for mv in parsed["moves"]]
    planned, model, notes = _plan_times(parsed, m, naive)
    from analysis.cam import dynamics as _DY

    bt = _DY.motion_field(m.get("model") or {}, "block_time_ms")      # 程序段处理时间（ADR-0188，书 15 章⑤）
    base = naive if planned is None else planned
    per_line: dict = {}
    for k, mv in enumerate(parsed["moves"]):
        if mv["t"] == "feed":
            per_line.setdefault(mv["line"], []).append(k)
    if bt:
        planned = list(base)
        for ks in per_line.values():                 # 一段（一行）至少要处理时间那么久：短段密集时进给到不了编程值
            tot = sum(base[k] for k in ks)
            if tot < bt / 1000.0 and tot > 0:
                for k in ks:
                    planned[k] = base[k] * (bt / 1000.0) / tot
        model = (model or "") + f"；每段至少 {bt:g} ms（程序段处理时间）"

    by_tool: dict = {}                               # 按刀号的切削进给用量（ADR-0251 第 2 条）
    for k, mv in enumerate(parsed["moves"]):
        t = naive[k] if planned is None else planned[k]
        a, b = mv["a"], mv["b"]
        if mv.get("pieces"):                       # 车铣铣削段：工件坐标里的路程（书 23 章③：原来按 (X/2, Z) 算，丢了周向）
            L = sum(math.dist(p0, p1) for p0, p1, _w in mv["pieces"])
        else:
            L = math.dist((a[0] / 2, a[2]), (b[0] / 2, b[2])) if lathe else math.dist(a, b)
        if mv["t"] == "rapid":
            rap += t
            Lr += L
        else:
            cut += t
            Lc += L
            u = by_tool.setdefault(int(mv.get("tool") or 0), {"cut_s": 0.0, "cut_len_mm": 0.0, "holes": set(), "rpm": 0.0, "vc": 0.0})
            u["cut_s"] += t
            u["cut_len_mm"] += L
            if lathe and not mv.get("pieces"):     # 车削：主轴转速随直径变（G96），切削速度按两端直径取大
                for x in (a[0], b[0]):
                    r_ = _rpm(mv, x, m)
                    u["rpm"] = max(u["rpm"], r_)
                    u["vc"] = max(u["vc"], math.pi * abs(x) * r_ / 1000.0)
            else:
                u["rpm"] = max(u["rpm"], min(float(mv.get("rpm") or 0.0), m["max_rpm"]))
            if mv.get("cycle"):                   # 钻孔循环：一个孔位记一次（同一行 G91 K 重复的孔位置不同）
                u["holes"].add((mv["line"], round(a[0], 4), round(a[1], 4)))
        mv["dt"] = t
    tc = len(parsed["tool_changes"]) * m["tool_change_s"]
    dw = float(parsed.get("dwell_s") or 0.0)         # G04、G82 / G89 孔底暂停（M49）
    rap += float(parsed.get("rot_only_s") or 0.0)    # 只转回转轴的定位段（分度、非 RTCP 定位，ADR-0385）
    out = {"cut_s": cut, "rapid_s": rap, "tool_s": tc, "total_s": cut + rap + tc + dw, "cut_len_mm": Lc, "rapid_len_mm": Lr,
           "tool_changes": len(parsed["tool_changes"]), "time_model": model}
    if by_tool:
        out["by_tool"] = {str(k): {"cut_s": round(v["cut_s"], 3), "cut_len_mm": round(v["cut_len_mm"], 3),
                                   **({"holes": len(v["holes"])} if v["holes"] else {}),
                                   **({"rpm_max": round(v["rpm"], 3)} if v["rpm"] > 0 else {}),
                                   **({"vc_work_max_m_min": round(v["vc"], 3)} if v["vc"] > 0 else {})}
                          for k, v in sorted(by_tool.items())}
    if notes:
        out["time_notes"] = notes
    if dw:
        out["dwell_s"] = dw
    return out


# ---------------------------------------------------------------- 检查（机床）
FLIP_DEG = 30.0          # 五轴联动切削中回转轴一段转过这么多度就算突变（ADR-0106 C3a）
SINGULAR_DEG = 1.0       # 刀轴离某根回转轴不到这么多度：奇异点附近


def _prog_feed(mv, m) -> float:
    """这一段的进给换算成 mm/min：每转进给乘主轴转速（G96 取这一段里转速最高处，即直径最小处）"""
    if not mv["per_rev"]:
        return float(mv["f"])
    if mv["css"]:
        xs = [abs(mv["a"][0]), abs(mv["b"][0])]
        return float(mv["f"]) * _rpm(mv, min(xs), m)
    return float(mv["f"]) * float(mv["rpm"])


def _feed_limit(mv, m, lathe, out, seen, unlimited):
    """ADR-0161 A6：进给不超过各轴的最大进给（max_feed_mm_min）。路径进给 F 沿各轴的分量 F·|u_i| 与该轴上限比；
    机床文件没写（或真实机床没出处）的轴记进 unlimited，由调用方报“未知”，绝不当通过"""
    from analysis.cam import dynamics as D

    model = m.get("model")
    a, b = mv["a"], mv["b"]
    d = [abs(b[0] - a[0]) / 2, 0.0, abs(b[2] - a[2])] if lathe else [abs(b[i] - a[i]) for i in range(3)]
    L = math.sqrt(sum(x * x for x in d))
    if L < 1e-9 or not model:
        return
    f = _prog_feed(mv, m)
    for i, name in enumerate("XYZ"):
        if d[i] < 1e-9 * L or (lathe and i == 1):
            continue
        lim = D.axis_field(model, name, "max_feed_mm_min")
        if lim is None:
            unlimited.add(name)
            continue
        fa = f * d[i] / L
        if fa > lim + 1e-6 and ("maxfeed", name) not in seen:
            seen.add(("maxfeed", name))
            how = f"F{mv['f']:g} × S{mv['rpm']:g} = {f:.0f}" if mv["per_rev"] else f"F{mv['f']:g}"
            out.append({"line": mv["line"], "level": "error",
                        "text": f"第 {mv['line']} 行进给 {how} mm/min，{name} 轴分量 {fa:.0f} mm/min 超过 {m['name']} 的 {name} 轴最大进给 {lim:g} mm/min"
                                "（每转进给 G95 写成每分 G94 的话，数相差一个转速）"})


def machine_checks(parsed, m):
    out = list(parsed["warnings"])
    lathe = parsed["lathe"]
    axes = (("X", 0, m["x"]), ("Z", 2, m["z"])) if lathe else (("X", 0, m["x"]), ("Y", 1, m["y"]), ("Z", 2, m["z"]))
    seen = set()
    unlimited: set = set()                              # 走过进给、但机床文件没写最大进给的轴（ADR-0161 A6）
    tilted = sing_on = False
    over: dict = {}                                   # 五轴联动回转轴超速段（按轴汇总）
    norate: set = set()                               # 五轴联动转过、机床文件没写速度的回转轴
    for mv in parsed["moves"]:
        if mv.get("home"):
            continue
        if mv.get("rot_b") is not None:                 # 五轴联动（ADR-0106 C3a / C3c-2）：刀尖跟随要机床开了；回转轴角速度看机床能力
            feats = (m.get("model") or {}).get("features") or {}
            if mv.get("rtcp") and not feats.get("rtcp") and ("rtcp", 0) not in seen:
                seen.add(("rtcp", 0))
                out.append({"line": mv["line"], "level": "error", "simul5": True,
                            "text": f"{m['name']} 没开刀尖跟随（RTCP），五轴联动程序（G43.4）不能用"})
            from analysis.cam import fiveaxis as _FA

            model5 = m.get("model") or {}
            marg, which = _FA.singular_margin(model5, mv["rot_b"])
            calm = which is not None and abs(mv["rot_b"].get(which, 0.0) - mv["rot_a"].get(which, 0.0)) <= 1.0   # 穿过极点、那根轴基本不动（19 章④）
            if marg < SINGULAR_DEG and not calm:
                if not sing_on:
                    out.append({"line": mv["line"], "level": "warn", "text": _FA.singular_text(mv["line"], marg, which, line=True)})
                sing_on = True
            else:
                sing_on = False
            jumps = [(k, mv["rot_b"].get(k, 0.0) - mv["rot_a"].get(k, 0.0)) for k in mv["rot_b"]]
            big = max(jumps, key=lambda x: abs(x[1]), default=(None, 0.0))
            pole = (mv["t"] == "feed" and abs(big[1]) > FLIP_DEG and model5
                    and _FA.crosses_pole(model5, mv["rot_a"], mv["rot_b"], big[0], max(SINGULAR_DEG, 1.0)))   # 穿过极点不是换组（19 章⑥）
            if mv["t"] == "feed" and abs(big[1]) > FLIP_DEG and not pole and ("flip", mv["line"]) not in seen:
                seen.add(("flip", mv["line"]))
                out.append({"line": mv["line"], "level": "error", "simul5": True,
                            "text": f"第 {mv['line']} 行回转轴 {big[0]} 一步转了 {big[1]:+.1f}°（切削中超过 {FLIP_DEG:g}°）：多半是过了奇异点或回转轴到了行程头换了一组解，"
                                    "刀尖会在工件上乱走；改刀轴或装夹位置"})
            if mv["t"] == "feed" and mv.get("f") and (abs(big[1]) <= FLIP_DEG or pole):
                L = math.dist(mv["a"], mv["b"])
                for ax in model5.get("axes") or []:
                    if ax["type"] != "rotary":
                        continue
                    dq = abs(mv["rot_b"].get(ax["id"], 0.0) - mv["rot_a"].get(ax["id"], 0.0))
                    if dq < 1e-9:
                        continue
                    if not ax.get("rapid"):                       # 缺数据报未知，不静默跳过（19 章③）
                        norate.add(ax["id"])
                        continue
                    need = dq * mv["f"] / max(L, 1e-9)            # 刀尖按 F 走完这段时回转轴要转多快（度/分）
                    if need > float(ax["rapid"]) + 1e-6:          # 超速段汇总报（19 章③）：段数、最大值、行号范围
                        r = over.setdefault(ax["id"], {"n": 0, "max": 0.0, "first": mv["line"], "last": mv["line"], "cap": float(ax["rapid"])})
                        r["n"] += 1
                        r["max"] = max(r["max"], need)
                        r["last"] = mv["line"]
            tilted = True
            continue
        if mv.get("axis") is not None and abs(mv["axis"][2] - 1.0) > 1e-9:
            if not m.get("rotary") and ("tilt", 0) not in seen:      # 三轴机床转不了刀轴
                seen.add(("tilt", 0))
                out.append({"line": mv["line"], "level": "error", "text": f"{m['name']} 没有回转轴，做不了倾斜面加工（G68.2）"})
            tilted = True
            continue                                     # 倾斜面上的移动：直线轴超程由整机仿真按回转后的机床坐标查
        if lathe and mv.get("y_prog") and m.get("y"):          # 车铣中心分度铣（G19）的 Y 轴超程（书 23 章④：原来只比 X、Z）
            lo, hi = m["y"]
            v = mv["y_prog"][1]
            if (v < lo - 1e-6 or v > hi + 1e-6) and ("Y", mv["line"]) not in seen:
                seen.add(("Y", mv["line"]))
                out.append({"line": mv["line"], "level": "error",
                            "text": "Y 超程：Y{:.3f}，{} 行程 {:g} ~ {:g}".format(v, m["name"], lo, hi)})
        for name, i, (lo, hi) in axes:
            v = mv["b"][i]
            if name == "Z" and m.get("home_z") and (mv.get("home") or any(abs(v - h) < 1e-6 for h in m["home_z"].values())):
                continue                                 # 停在回参考点：机床 Z 就在行程上限（程序 Z 按刀长、工件零点算出来的，书 2 章②）
            if (v < lo - 1e-6 or v > hi + 1e-6) and (name, mv["line"]) not in seen:
                seen.add((name, mv["line"]))
                out.append({"line": mv["line"], "level": "error",
                            "text": "{} 超程：{}{:.3f}，{} 行程 {:g} ~ {:g}".format(name, name, v, m["name"], lo, hi)})
        if mv["t"] == "feed" and not mv["spin"] and not mv.get("probe") and ("spin", 0) not in seen:   # 测头不开主轴（ADR-0245）
            seen.add(("spin", 0))
            out.append({"line": mv["line"], "level": "error", "text": "主轴没有转（缺 M03）就开始切削"})
        if mv["t"] == "feed" and ("feed", 0) not in seen and not mv.get("pieces"):
            # 进给合理性（M49）：机床文件没有最大切削进给，只能与快移速度比——切削进给比快移还快一定是写错了（多半是 G94 / G95 混了）
            f = 0.0 if mv["per_rev"] and mv["css"] else mv["f"] * (mv["rpm"] if mv["per_rev"] else 1.0)
            fast = max(float(v) for v in m["rapid"].values())
            if f > fast + 1e-6:
                seen.add(("feed", 0))
                how = f"F{mv['f']:g} × S{mv['rpm']:g} = {f:.0f}" if mv["per_rev"] else f"F{mv['f']:g}"
                out.append({"line": mv["line"], "level": "warn",
                            "text": f"第 {mv['line']} 行进给 {how} mm/min，比 {m['name']} 的快移速度 {fast:g} mm/min 还快：不合理，"
                                    "是不是 G94 / G95（每分 / 每转）写混了？加工时间按它算的不可信"})
        if mv["t"] == "feed" and not mv.get("pieces") and mv.get("rot_b") is None:
            _feed_limit(mv, m, lathe, out, seen, unlimited)
    for k, r in sorted(over.items()):
        rng = f"第 {r['first']} 行" if r["first"] == r["last"] else f"第 {r['first']}–{r['last']} 行"
        out.append({"line": r["first"], "level": "warn",
                    "text": f"五轴联动有 {r['n']} 段回转轴 {k} 超速（{rng}），最多要转 {r['max']:.0f}°/分，机床能力 {r['cap']:g}°/分："
                            "数控系统会降进给，实际时间比算的长；刀轴离极点太近时把刀路改成正好穿过极点或离远一些"})
    for k in sorted(norate):
        out.append({"line": None, "level": "unknown",
                    "text": f"机床文件没写回转轴 {k} 的最高速度：五轴联动段的回转轴降速与时间没查"})
    out += polar_c_checks(parsed, m)
    parsed["tilted"] = tilted
    parsed["feed_unlimited_axes"] = sorted(unlimited)
    if parsed["rpm_req"] > m["max_rpm"]:
        out.append({"line": None, "level": "error", "text": "转速 S{:g} 超过机床最高转速 {}".format(parsed["rpm_req"], m["max_rpm"])})
    th = next((mv for mv in parsed["moves"] if mv["t"] == "thread" and mv["css"]), None)
    if th:
        out.append({"line": th["line"], "level": "error", "text": "车螺纹时还是 G96 恒线速：转速会变、乱牙，车螺纹前要 G97 恒转速"})
    if lathe and any(mv["css"] and not mv["smax"] for mv in parsed["moves"]):
        out.append({"line": None, "level": "warn", "text": "用了 G96 恒线速却没有 G50 限速：车到小直径时转速会冲到机床最高转速"})
    for mv in parsed["moves"]:
        if mv["css"] and mv["smax"] and mv["smax"] > m["max_rpm"]:
            out.append({"line": mv["line"], "level": "error", "text": "G50 限速 S{:g} 超过机床最高转速 {}".format(mv["smax"], m["max_rpm"])})
            break
    for path, e in sorted(((m.get("model") or {}).get("field_sources") or {}).items()):   # ADR-0188（书 2 章③）：按惯例填、没核对的字段
        if isinstance(e, dict) and e.get("kind") == "unverified":
            out.append({"line": None, "level": "unknown",
                        "text": f"机床文件的 {path} 没核对（按惯例填的：{e.get('ref', '')}）：用到它的结论待实机确认"})
    return out


def polar_c_peak(pa, pb, f_mm_min):
    """极坐标插补一段直线（工件 XY，回转中心在原点）上 C 轴的峰值（ADR-0178 第 1 条，书 23 章①）。
    刀心匀速 v 沿直线走，离中心垂距 h、沿线坐标 s：ω = v·h / (h² + s²)，α = 2·v²·h·|s| / (h² + s²)²；
    α 在 s = h/√3 处最大，为 (3√3/8)·v²/h²。返回 (ω °/min, α °/s², 过中心)"""
    ax, ay, bx, by = float(pa[0]), float(pa[1]), float(pb[0]), float(pb[1])
    dx, dy = bx - ax, by - ay
    L = math.hypot(dx, dy)
    if L < 1e-9 or f_mm_min <= 0:
        return 0.0, 0.0, False
    ux, uy = dx / L, dy / L
    h = abs(ax * uy - ay * ux)                       # 直线到中心的垂距
    s0 = ax * ux + ay * uy                           # 起点的沿线坐标（垂足处为 0）
    s1 = s0 + L
    if h < 1e-3:
        return 0.0, 0.0, s0 < 0.0 < s1               # 刀心直线过中心：C 要瞬间转半圈
    v = f_mm_min / 60.0
    s_near = min(max(0.0, s0), s1)
    w = v * h / (h * h + s_near * s_near)             # rad/s
    cand = [s0, s1] + [x for x in (h / math.sqrt(3.0), -h / math.sqrt(3.0)) if s0 <= x <= s1]
    a = max(2.0 * v * v * h * abs(x) / (h * h + x * x) ** 2 for x in cand)
    return math.degrees(w) * 60.0, math.degrees(a), False


def polar_c_checks(parsed, m):
    """极坐标插补（G12.1 / TRANSMIT）的 C 轴速度、加速度与机床能力比（ADR-0178 第 1 条，书 23 章①）：超了报错误；
    机床文件缺 C 轴最高速度或加速度（或没出处，ADR-0161）报未知；刀心直线过中心报错误"""
    from analysis.cam import dynamics as _DY

    model = m.get("model") or {}
    cax = next((a for a in model.get("axes") or [] if a.get("id") == "C" and a.get("type") == "rotary"), None)
    worst = {"w": None, "a": None}
    through = None
    for mv in parsed["moves"]:
        if mv.get("mill") != "polar" or mv["t"] == "rapid" or mv.get("home"):
            continue
        f = float(mv.get("f") or 0.0)
        if mv.get("per_rev"):
            f *= float(mv.get("rpm") or 0.0)
        for pa, pb, _ax in mv.get("pieces") or []:
            w, a, thr = polar_c_peak(pa, pb, f)
            if thr and through is None:
                through = mv["line"]
            for k, v in (("w", w), ("a", a)):
                if worst[k] is None or v > worst[k][0]:
                    worst[k] = (v, mv["line"])
    out = []
    if through is not None:
        out.append({"line": through, "level": "warn",       # 原定错误；FreeCAD 端面槽起草就是过中心的直线，暂报提示（ADR-0178 实现补记）
                    "text": f"第 {through} 行：极坐标插补的刀心直线穿过回转中心，C 轴要瞬间转半圈，数控系统会在中心降速或停顿；"
                            "改成 C 分度 + X / Y 走刀更好（ADR-0178）"})
    if worst["w"] is None:
        return out
    for k, key, unit, name in (("w", "rapid", "°/分", "速度"), ("a", "accel_deg_s2", "°/s²", "加速度")):
        need, ln = worst[k]
        cap = (cax or {}).get(key)
        if cap is None or not _DY.sourced(model, f"axes.C.{key}"):
            out.append({"line": None, "level": "unknown",
                        "text": f"机床文件没写 C 轴最高{name}（或没写出处）：极坐标插补段 C 轴要 {need:.0f} {unit}，没和机床能力比（ADR-0178）"})
        elif need > float(cap) + 1e-6:
            out.append({"line": ln, "level": "error",
                        "text": f"第 {ln} 行：极坐标插补 C 轴要 {need:.0f} {unit}，机床最高 {float(cap):g} {unit}——刀心离回转中心太近；"
                                "让刀路离中心远一些、降进给，或改成 C 分度 + X / Y 走刀（ADR-0178）"})
    return out


# ---------------------------------------------------------------- 车削仿真
def _seg_points(a, b, step):
    n = max(1, math.ceil(math.dist(a, b) / step))
    t = np.linspace(0.0, 1.0, n + 1)
    return np.outer(1 - t, a) + np.outer(t, b)


def _trail(cut, zc, trail_deg):
    """外圆刀刀尖右边（+Z 一侧）的刀体：副切削刃从刀尖往 +Z 抬 trail_deg（副偏角，ADR-0106 C4a）；没给就按 0（刀尖右边整个都是刀，最保守）。
    刀片几何与走刀方向无关：给了就对所有走刀方向都用（书 7 章④，M49 P1 包 B；原来只用在 −Z 走刀上，+X、+Z 退刀和凹槽里的下刀把右边“切平”，报假过切）。
    例外：走到中心线以下的段（车端面车过中心、在那里退刀）仍按 0——按副偏角，车过中心的量不够时中心会留一个小锥，
    要车过多少另按副偏角定（书 7 章④余项，待做）"""
    if not trail_deg or trail_deg <= 0:
        return np.minimum.accumulate(cut)
    tn = math.tan(math.radians(min(float(trail_deg), 89.0)))
    return np.minimum.accumulate(cut - zc * tn) + zc * tn


def simulate_turn(parsed, stock, tools, target=None, h=0.02, tol=0.01, history=None):
    """stock：{"d": 毛坯直径, "z_right": 毛坯右端（端面余量）, "z_left": 毛坯左端（卡盘处，负数）}，可另给 "bore_d"（毛坯已有的内孔）
    tools：{刀号: {"kind": "turn"} | {"kind": "groove", "w": 刀宽} | {"kind": "thread"} | {"kind": "thread_in"} | {"kind": "drill", "d": 直径}
           | {"kind": "bore"} | {"kind": "face_groove", "w": 刀宽（半径方向）}}
           外圆刀、镗刀可带 "nose_r"（刀尖圆弧半径）：程序点是假想刀尖（外圆刀方位 3、镗刀方位 2），按半径 nose_r 的圆扫过去切（ADR-0106 Q2）；
           外圆刀可带 "trail_deg"（副偏角，刀尖右边的刀体按它往上抬，ADR-0106 C4a；没给按 0）；
           外圆刀、镗刀可带 "tip"（刀尖方位）：外圆 3（缺省）/ 4（反车），镗刀 2（缺省）/ 1（反镗），圆心按方位换（书 9 章⑥）
    target：比对用轮廓 [(z, d), …]（成品或本工序尺寸），或 {"outer": 轮廓, "grooves": [(z 右边, 宽, 槽底直径)], "threads": [(z 起, z 止, 牙底直径)],
            "inner": 内轮廓 [(z, d), …]}。返回最终半径网格（外 r、内 ri）、碰撞、过切 / 残留。
    材料在 ri < 半径 < r 之间。螺纹按整圈切（不计螺旋线），比对时螺纹段看牙底直径；钻头按平底。"""
    z0, z1 = float(stock["z_left"]), float(stock["z_right"])
    n = round((z1 - z0) / h)
    zc = z0 + (np.arange(n) + 0.5) * h
    r = np.full(n, stock["d"] / 2.0)
    ri = np.full(n, float(stock.get("bore_d", 0.0)) / 2.0)
    if stock.get("profile"):                     # 上一道工序留下的轮廓作毛坯（例如精车用粗车后的形状），z 超出轮廓右端是空的
        zmax = max(z for z, _ in stock["profile"])
        r = np.array([d_at(stock["profile"], z) / 2 if z <= zmax + 1e-9 else 0.0 for z in zc])
    issues, ap_max = [], 0.0
    missing: dict = {}
    void = np.full((n, 2), np.nan)                # 端面槽切出的环形空腔 [内半径, 外半径]（每个 Z 一个）
    if history is not None:                       # 回放用：开始时和每段走完的 (z, r, ri)
        history.append((zc, r.copy(), ri.copy()))

    def idx_of(zs):
        k = np.ceil((np.asarray(zs) - z0) / h - 0.5).astype(int)
        return k

    n_mv = len(parsed["moves"])
    for i_mv, mv in enumerate(parsed["moves"]):
        _PG.tick(i_mv, n_mv)                       # 进度、中断（ADR-0235）
        if mv.get("mill"):                         # 车铣的铣削段（动力刀）不是车削：车削仿真不算它（ADR-0106 C2b）
            if history is not None:                 # 回放的帧与历史一一对应：铣削段记一份没变的
                history.append((zc, r.copy(), ri.copy()))
            continue
        tl = tools.get(mv["tool"])
        if tl is None:                             # 没给的刀按外圆车刀（旧做法），但要说出来（M49）
            if not mv.get("home"):
                missing[mv["tool"]] = missing.get(mv["tool"], 0) + 1
            tl = {"kind": "turn"}
        kind = tl.get("kind", "turn")
        a = np.array([mv["a"][2], mv["a"][0] / 2])
        b = np.array([mv["b"][2], mv["b"][0] / 2])
        rn = float(tl.get("nose_r") or 0.0) if kind in ("turn", "bore") else 0.0
        pts = _seg_points(a, b, h / 4 if rn <= 0 else h)
        solid = r > ri + 1e-12
        new_r, new_ri = r.copy(), ri.copy()
        if kind == "face_groove":                     # 端面槽：刀位点在外侧刀尖，刀宽沿半径往里，刀从这点往 +Z 一侧都占着
            w = float(tl.get("w", 3.0))
            for zp, rp in pts:
                k0 = max(0, math.ceil((zp - z0) / h - 0.5))
                if k0 >= n:
                    continue
                lo, hi = rp - w, rp
                cur = void[k0:]
                fresh = np.isnan(cur[:, 0])
                touch = ~fresh & (lo <= cur[:, 1] + h) & (hi >= cur[:, 0] - h)
                apart = ~fresh & ~touch & (r[k0:] > ri[k0:] + 1e-12)
                if apart.any() and not any("每个 Z 只算一个端面槽" in i["text"] for i in issues):
                    issues.append({"line": mv["line"], "level": "unknown",
                                   "text": "两个端面槽在同一段 Z 上：仿真每个 Z 只算一个端面槽，这一段的比对没做"})
                cur[fresh] = [lo, hi]
                cur[touch, 0] = np.minimum(cur[touch, 0], lo)
                cur[touch, 1] = np.maximum(cur[touch, 1], hi)
            if history is not None:
                history.append((zc, r.copy(), ri.copy()))
            continue
        if kind in ("bore", "drill", "thread_in"):
            grow = np.full(n, -np.inf)
            if kind == "drill":
                on_axis = np.abs(pts[:, 1]) < 1e-6
                if on_axis.any():
                    zmin = pts[on_axis, 0].min()
                    zmax_p = pts[on_axis, 0].max()
                    sel = (zc >= zmin) & (zc <= max(zmax_p, z1))
                    grow[sel] = tl["d"] / 2
            elif rn > 0:                                  # 镗刀刀尖圆弧：圆心 = 假想刀尖 + (±rε, −rε)，切到圆的上半边
                sz = -1.0 if int(tl.get("tip") or 2) == 1 else 1.0   # 方位 1（反镗）圆心在假想刀尖 −Z 一侧（书 9 章⑥）
                k, rr = _nose_envelope(pts[:, 0] + sz * rn, pts[:, 1] - rn, rn, z0, h, n, upper=True)
                np.maximum.at(grow, k, rr)
            else:
                k = idx_of(pts[:, 0])
                ok = (k >= 0) & (k < n)
                np.maximum.at(grow, k[ok], pts[ok, 1])
            new_ri = np.where(solid, np.maximum(ri, np.minimum(grow, r)), ri)
            removed = np.where(solid, new_ri - ri, 0.0)
        else:
            cut = np.full(n, np.inf)
            if kind == "groove":
                w = tl.get("w", 3.0)
                rc = float(tl.get("corner_r", 0.0))   # 刀片两角的圆角（书 9 章①）：两边 rc 以内刀刃往上翘
                for zp, rp in pts:
                    i0 = max(0, math.ceil((zp - w - z0) / h - 0.5))
                    i1 = min(n, math.floor((zp - z0) / h - 0.5) + 1)
                    if i1 > i0:
                        prof = np.full(i1 - i0, rp)
                        if rc > 0:
                            e = np.minimum(zc[i0:i1] - (zp - w), zp - zc[i0:i1])
                            near = e < rc
                            prof[near] = rp + rc - np.sqrt(np.clip(rc * rc - (rc - e[near]) ** 2, 0.0, None))
                        np.minimum(cut[i0:i1], prof, out=cut[i0:i1])
            elif rn > 0:                                  # 外圆刀刀尖圆弧：圆心 = 假想刀尖 + (±rε, rε)，切到圆的下半边
                back = int(tl.get("tip") or 3) == 4           # 方位 4（反车）圆心在假想刀尖 −Z 一侧，刀体在 −Z 一侧，不按 +Z 刀体算（书 9 章⑥）
                k, rr = _nose_envelope(pts[:, 0] + (-rn if back else rn), pts[:, 1] + rn, rn, z0, h, n, upper=False)
                np.minimum.at(cut, k, rr)
                if not back:
                    cut = _trail(cut, zc, tl.get("trail_deg") if min(a[1], b[1]) >= 0 else None)
            else:
                k = idx_of(pts[:, 0])
                ok = (k >= 0) & (k < n)
                np.minimum.at(cut, k[ok], pts[ok, 1])
                if kind == "turn" and int(tl.get("tip") or 3) != 4:
                    cut = _trail(cut, zc, tl.get("trail_deg") if min(a[1], b[1]) >= 0 else None)
            new_r = np.where(solid, np.maximum(np.minimum(r, cut), ri), r)
            removed = np.where(solid, r - new_r, 0.0)
        if removed.max() > 0.005:
            if mv["t"] == "rapid":
                i = int(removed.argmax())
                issues.append({"line": mv["line"], "level": "error",
                               "text": f"快移撞到工件：Z{zc[i]:.2f} 处切进 {removed[i]:.2f} mm（快移不能切削）"})
            else:
                # 切深 = 垂直于走刀方向切掉多厚（M49 P1 包 G，书 6 章②：原来按 45° 一刀切开，45° 锥面记 9.96、实约 2.71）：
                #   走刀方向 u = (uz, ur)；切掉的面积 A = Σ removed·h，切到的 Z 长 Lz = 格数·h，A·|uz| / Lz 就是垂直厚度
                #   （纵向走刀即半径方向平均切掉多厚，斜走连续过渡）；几乎横走（|uz| < 0.2：端面、切槽）看轴向切掉多宽
                dz_, dr_ = mv["b"][2] - mv["a"][2], (mv["b"][0] - mv["a"][0]) / 2
                uz = abs(dz_) / max(math.hypot(dz_, dr_), 1e-12)
                hit = removed > 0.005
                lz = float(hit.sum() * h)
                ap = float(removed[hit].sum() * h * uz / lz) if uz >= 0.2 else lz
                ap_max = max(ap_max, ap)
                mv["ap"] = ap
        r, ri = new_r, new_ri
        if history is not None:
            history.append((zc, r.copy(), ri.copy()))
    issues += _missing_tools(missing, True)
    res = {"z": zc, "r": r, "ri": ri, "issues": issues, "ap_max": ap_max, "void": void}
    if target:
        tg = target if isinstance(target, dict) else {"outer": target}
        outer = tg.get("outer")
        if outer:
            zt = min(z for z, _ in outer)
            sel = (zc <= 0.0) & (zc >= zt)
            rt = np.array([d_at(outer, z) / 2 for z in zc])
            rt_lo, rt_hi = _cell_span(outer, zc, h, rt)   # 格里有竖直端面时设计半径不唯一：过切按小的、残留按大的（书 7 章⑤）
            ra = rt                                   # 残留按“做得到的轮廓”比，过切按设计轮廓比
            rn = float(tg.get("nose_outer") or 0.0)
            if rn > 0:                                # 刀尖圆弧做得到的轮廓：凹拐角补成 R rε 圆角
                d_end = max(d for z, d in outer if abs(z - zt) < 1e-9)      # 轮廓左端以外是最后那个轴肩的大直径
                ext = np.where(zc < zt, d_end / 2, np.where(zc > 1e-9, 0.0, rt))   # 端面右边是空的
                ra = np.where(zc > 1e-9, rt, achievable(zc, ext, rn, h))
                if ((ra - rt)[sel] > tol).any():
                    res["fillet_outer"] = rn
            skip = np.zeros(n, bool)
            for gr in tg.get("grooves") or []:
                zr, w, db = gr[:3]
                rc = float(gr[3]) if len(gr) > 3 else 0.0      # 切槽刀片圆角：槽底两角做得到的是 R rc（书 9 章①）
                g = (zc <= zr + 1e-9) & (zc >= zr - w - 1e-9)
                rt = np.where(g, db / 2, rt)
                rt_lo, rt_hi = np.where(g, db / 2, rt_lo), np.where(g, db / 2, rt_hi)
                rg = np.full(n, db / 2)
                if rc > 0:
                    e = np.minimum(zc - (zr - w), zr - zc)
                    near = g & (e < rc)
                    rg[near] = db / 2 + rc - np.sqrt(np.clip(rc * rc - (rc - e[near]) ** 2, 0.0, None))
                    res["fillet_groove"] = rc
                ra = np.where(g, rg, ra)
            for t in tg.get("threads") or []:
                t = _thread_entry(t)
                th = (zc <= t["za"]) & (zc >= t["zb"])
                if t["internal"]:
                    continue                          # 内螺纹在内孔那边比
                skip |= th
                root = t["root_a"] + (t["root_b"] - t["root_a"]) * (t["za"] - zc) / max(t["za"] - t["zb"], 1e-12)
                left = th & (r > root / 2 + tol)
                if left.any():
                    k = int(np.argmax(np.where(left, r - root / 2, -np.inf)))
                    res["issues"].append({"line": None, "level": "error",
                                          "text": f"螺纹没车到牙底：Z{zc[k]:.2f} 处直径 {2 * r[k]:.3f}，牙底应为 {root[k]:.3f}"})
            sel &= ~skip
            ra = np.maximum(ra, rt_hi)
            rs, r_lo, r_t = r[sel], rt_lo[sel], rt[sel]
            dev = np.where(rs < r_lo, rs - r_lo, np.where(rs < r_t, 0.0, rs - r_t))
            dev_a = np.where(dev < 0, dev, np.maximum(r[sel] - ra[sel], 0.0))
            res["dev_min"] = float(dev.min()) if dev.size else 0.0
            res["dev_max"] = float(dev_a.max()) if dev.size else 0.0
            over = np.nonzero(dev < -tol)[0]
            if len(over):
                zs = zc[sel][over]
                res["issues"].append({"line": None, "level": "error",
                                      "text": f"过切：Z{zs.max():.2f} ~ Z{zs.min():.2f}，最多切多了 {-dev.min():.3f} mm（半径）"})
            dev = dev_a
            under = np.nonzero(dev > tol)[0]
            res["under_mm"] = float(dev[under].max()) if len(under) else 0.0
            res["under_z"] = [float(zc[sel][under].max()), float(zc[sel][under].min())] if len(under) else None
            # 端面（Z0 右边）应全部车掉
            right = zc > 1e-9
            res["face_left"] = max(0.0, float((r[right] - ri[right]).max())) if right.any() else 0.0
        for zp in tg.get("parted") or []:          # 切断：零件左端面以左到中心都要切开
            cut_zone = (zc < zp - h) & (zc > zp - h * 3)
            if cut_zone.any() and (r[cut_zone] - ri[cut_zone] > tol).any():
                res["issues"].append({"line": None, "level": "error", "text": f"没切断：Z{zp:g} 处还连着（切断刀没走到中心）"})
        for zp, ch, dp in tg.get("part_chamfer") or []:   # 切断前倒角：零件左端 Z zp ~ zp + ch，外径从 dp − 2ch 斜到 dp
            zone = (zc > zp + h) & (zc < zp + ch - h)
            if zone.any():
                want = (dp / 2 - ch) + (zc[zone] - zp)
                dv = r[zone] - want
                if (dv < -tol).any():
                    res["issues"].append({"line": None, "level": "error", "text": f"切断前倒角切多了：C{ch:g} 处最多 {-dv.min():.3f} mm"})
                elif (dv > tol).any():
                    res["issues"].append({"line": None, "level": "error", "text": f"切断前倒角没倒到位：C{ch:g} 处最多留了 {dv.max():.3f} mm"})
        for fg in tg.get("face_grooves") or []:     # 端面槽：Z −深 ~ 0 之间，空腔要盖住 [内径, 外径]，不能更宽更深
            a_in, a_out, dp = fg["d_in"] / 2, fg["d_out"] / 2, fg["depth"]
            zone = (zc <= 0.0) & (zc >= -dp + h / 2)
            v = void[zone]
            miss = np.isnan(v[:, 0]) | (v[:, 0] > a_in + tol) | (v[:, 1] < a_out - tol)
            if miss.any():
                res["issues"].append({"line": None, "level": "error",
                                      "text": f"端面槽没切到位：Ø{fg['d_in']:g} ~ Ø{fg['d_out']:g}、深 {dp:g} 里有没切的地方"})
            wide = ~np.isnan(v[:, 0]) & ((v[:, 0] < a_in - tol) | (v[:, 1] > a_out + tol))
            deep = (zc < -dp - tol) & ~np.isnan(void[:, 0]) & (zc > -dp - 5)
            if wide.any() or deep.any():
                res["issues"].append({"line": None, "level": "error",
                                      "text": f"端面槽切多了：Ø{fg['d_in']:g} ~ Ø{fg['d_out']:g}、深 {dp:g} 以外也切了"})
        inner = tg.get("inner")
        if inner:
            zt = min(z for z, _ in inner)
            sel = (zc <= 0.0) & (zc >= zt)
            rt = np.array([d_at(inner, z) / 2 for z in zc[sel]])
            rt_lo, rt_hi = _cell_span(inner, zc[sel], h, rt)   # 内孔：镗大了按大的、残留按小的（书 7 章⑤）
            rn = float(tg.get("nose_inner") or 0.0)
            ra = rt
            if rn > 0:
                ra = -achievable(zc[sel], -rt, rn, h)        # 内孔：把半径取负，同一套算法
                if (rt - ra > tol).any():
                    res["fillet_inner"] = rn
            ra = np.minimum(ra, rt_lo)
            dev = np.where(rt_hi - ri[sel] < 0, rt_hi - ri[sel], np.maximum(ra - ri[sel], 0.0))   # 镗大了按设计比，残留按做得到的比
            zs_in = zc[sel]
            for t in tg.get("threads") or []:
                t = _thread_entry(t)
                if not t["internal"]:
                    continue
                th = (zs_in <= t["za"]) & (zs_in >= t["zb"])
                dev = np.where(th, 0.0, dev)              # 内螺纹段：小径按底孔比不适用，看是否车到大径
                root = t["root_a"] + (t["root_b"] - t["root_a"]) * (t["za"] - zs_in) / max(t["za"] - t["zb"], 1e-12)
                short = th & (ri[sel] < root / 2 - tol)
                if short.any():
                    k = int(np.argmax(np.where(short, root / 2 - ri[sel], -np.inf)))
                    res["issues"].append({"line": None, "level": "error",
                                          "text": f"内螺纹没车到大径：Z{zs_in[k]:.2f} 处直径 {2 * ri[sel][k]:.3f}，大径应为 {root[k]:.3f}"})
            res["inner_dev_min"] = float(dev.min()) if dev.size else 0.0
            res["inner_dev_max"] = float(dev.max()) if dev.size else 0.0
            if dev.size and dev.min() < -tol:
                res["issues"].append({"line": None, "level": "error", "text": f"内孔镗大了：最多 {-dev.min():.3f} mm（半径）"})
            if dev.size and dev.max() > tol:
                zz = zc[sel][dev > tol]
                res["issues"].append({"line": None, "level": "error",
                                      "text": f"内孔残留：Z{zz.max():.2f} ~ Z{zz.min():.2f}，最多 {dev.max():.3f} mm（半径）"})
    return res


def _cell_span(prof, zs, h, rt):
    """每格 [z − h/2, z + h/2] 内设计半径的最小、最大值（只在格里有竖直端面时与格心值不同）"""
    zv = sorted({z for z, _ in prof})
    lo, hi = rt.copy(), rt.copy()
    for zk in zv:
        k = np.nonzero(np.abs(zs - zk) <= h / 2 + 1e-9)[0]
        for i in k:
            ds = [d_at(prof, zz) / 2 for zz in (zs[i] - h / 2 + 1e-9, zk - 1e-7, zk + 1e-7, zs[i] + h / 2 - 1e-9)]
            lo[i], hi[i] = min(lo[i], *ds), max(hi[i], *ds)
    return lo, hi


def _thread_entry(t):
    """比对用的螺纹：旧格式 (z 起, z 止, 牙底直径) 或 {"za", "zb", "root_a", "root_b", "internal"}"""
    if isinstance(t, dict):
        return {"za": float(t["za"]), "zb": float(t["zb"]), "root_a": float(t["root_a"]),
                "root_b": float(t.get("root_b", t["root_a"])), "internal": bool(t.get("internal"))}
    za, zb, droot = t
    return {"za": float(za), "zb": float(zb), "root_a": float(droot), "root_b": float(droot), "internal": False}


def achievable(zc, rt, rn, h):
    """外圆目标轮廓 rt(z)（网格 zc）→ 半径 rn 的刀尖圆弧从外面车得到的轮廓：圆心能到的最低位置
    c(z) = max(rt(z′) + √(rn² − (z′ − z)²))，车出来的表面 = min(c(z′) − √(rn² − (z′ − z)²))（形态学开运算）。
    凸的地方不变，凹拐角（轴肩根部）补成 R rn 的圆角。"""
    m = max(1, math.ceil(rn / h))
    dz = np.arange(-m, m + 1)
    w = np.sqrt(np.clip(rn * rn - (dz * h) ** 2, 0.0, None))
    n = len(rt)
    pad = np.concatenate([np.full(m, rt[0]), rt, np.full(m, rt[-1])])
    c = np.max(np.stack([pad[m + k: m + k + n] + w[i] for i, k in enumerate(dz)]), 0)
    cp = np.concatenate([np.full(m, c[0]), c, np.full(m, c[-1])])
    return np.min(np.stack([cp[m + k: m + k + n] - w[i] for i, k in enumerate(dz)]), 0)


def _nose_envelope(cz, cr, rn, z0, h, n, upper):
    """一串刀尖圆弧圆心 (cz, cr) → 圆在网格格心上的最低点（外圆，upper=False）或最高点（内孔）：(格号, r)。
    按格心的 z 精确算（不能先在圆上取点再四舍五入到格：圆边上坡很陡，差半格就差好几丝）。"""
    m = math.ceil(rn / h) + 1
    kc = np.floor((cz - z0) / h).astype(int)
    kk = kc[:, None] + np.arange(-m, m + 1)[None, :]
    dz = z0 + (kk + 0.5) * h - cz[:, None]
    ok = (np.abs(dz) <= rn) & (kk >= 0) & (kk < n)
    dr = np.sqrt(np.clip(rn * rn - dz * dz, 0.0, None))
    rr = cr[:, None] + (dr if upper else -dr)
    return kk[ok], rr[ok]


def _missing_tools(missing, lathe):
    """没给刀具的刀号 → unknown 条目（27-②）。铣削：这些段跳过；车削：按外圆车刀仿真（旧做法）"""
    out = []
    for t, k in sorted(missing.items()):
        if lathe:
            text = (f"T{t} 没给刀具（tools）：这把刀的 {k} 段走刀按外圆车刀仿真，之后的快移撞料、切深都不可信" if t else
                    f"换刀前（还没有 T）的 {k} 段走刀按外圆车刀仿真，之后的快移撞料、切深都不可信")
        else:
            text = (f"T{t} 没给刀具（tools）：这把刀的 {k} 段走刀没仿真，之后的快移撞料、切深都不可信" if t else
                    f"换刀前（还没有 T）的 {k} 段走刀没仿真，之后的快移撞料、切深都不可信")
        out.append({"line": None, "level": "unknown", "text": text})
    return out


# ---------------------------------------------------------------- 铣削仿真
def _in_polygon(X, Y, poly):
    """点是否在多边形内（射线法，向量化）。"""
    inside = np.zeros(X.shape, bool)
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        if y0 == y1:
            continue
        cross = ((y0 > Y) != (y1 > Y)) & (X < x0 + (Y - y0) * (x1 - x0) / (y1 - y0))
        inside ^= cross
    return inside


def _rapid_mode(machine) -> str:
    from analysis.cam import dynamics as D

    return D.rapid_mode((machine or {}).get("model") or {})


def _rapid_legs(mv, machine):
    """ADR-0161 A5：快移段各轴按自己的快移速度独立走时的折线顶点；不适用（没给机床、不是快移、回参考点、倾斜 / 五轴、
    只有一根轴在动、各轴用时相同——这时折线就是直线）返回 None"""
    if machine is None or mv["t"] != "rapid" or mv.get("home") or mv.get("rot_b") is not None:
        return None
    ax = mv.get("axis")
    if ax is not None and abs(ax[2] - 1.0) > 1e-9:
        return None
    r = machine.get("rapid") or {}
    if not all(k in r for k in "xyz"):
        return None
    from analysis.cam import motion as MO

    pts = MO.dogleg_vertices(mv["a"], mv["b"], [r["x"], r["y"], r["z"]])
    return pts if len(pts) > 2 else None


def _box_depth(pre, xs, ys, mv, R, ball, cone, pi0, pj0, pi1, pj1) -> float:
    """轴向长方体包络（A 到 B 的各轴范围）：刀在包络里任何位置都算，最低的刀位取 Z 的较小者；返回切进材料的最深处"""
    a, b = mv["a"], mv["b"]
    x0, x1 = sorted((a[0], b[0]))
    y0, y1 = sorted((a[1], b[1]))
    z = min(a[2], b[2])
    X = xs[pi0:pi1, None]
    Y = ys[None, pj0:pj1]
    dx = np.maximum(np.maximum(x0 - X, X - x1), 0.0)
    dy = np.maximum(np.maximum(y0 - Y, Y - y1), 0.0)
    rho2 = dx * dx + dy * dy
    msk = rho2 <= R * R
    if ball:
        zt = z + R - np.sqrt(np.clip(R * R - rho2, 0.0, None))
    else:
        zt = z if cone is None else z + np.maximum(np.sqrt(rho2) - cone[0], 0.0) / cone[1]
    ref = pre[2]
    hr = msk & (ref > zt)
    if not hr.any():
        return 0.0
    return float((ref[hr] - zt[hr] if (cone is not None or ball) else ref[hr] - z).max())


def thread_phase_checks(parsed) -> list[dict]:
    """车螺纹各刀是否同一条螺旋线（书 8 章⑤，检查程序用）：同一段螺纹（终点 Z、导程相同）的各刀，起点 Z 之差要是导程的整数倍，
    导程要一样，否则乱扣。差的是导程的几分之一：多头螺纹就对、单头会乱扣，程序里分不出来，报未知"""
    out, groups = [], {}
    for mv in parsed["moves"]:
        if mv["t"] != "thread":
            continue
        key = round(float(mv["b"][2]), 3)
        groups.setdefault(key, []).append(mv)
    for _ze, mvs in sorted(groups.items()):
        p0 = float(mvs[0].get("pitch") or 0.0)
        z0 = float(mvs[0]["a"][2])
        for mv in mvs[1:]:
            p = float(mv.get("pitch") or 0.0)
            if abs(p - p0) > 1e-6:
                out.append({"line": mv["line"], "level": "error",
                            "text": f"第 {mv['line']} 行车螺纹导程 F{p:g} 与同一段螺纹第一刀的 F{p0:g} 不同，会乱扣"})
                break
            if p0 <= 0:
                break
            q = (float(mv["a"][2]) - z0) / p0
            frac = abs(q - round(q))
            if frac * p0 > 1e-3:
                out.append({"line": mv["line"], "level": "unknown",
                            "text": f"第 {mv['line']} 行车螺纹起点 Z 与第一刀差 {abs(float(mv['a'][2]) - z0):.3f} mm，不是导程 {p0:g} 的整数倍："
                                    "多头螺纹就对，单头螺纹会乱扣（程序里分不出来）"})
                break
    return out


def mesh_height(tris, xs, ys, steep=None):
    """零件网格（程序坐标的三角形 [[[x, y, z] × 3], ..]）在网格 (xs, ys) 上的顶面高度：逐个三角形按重心坐标取最高；
    没有三角形的格为 −inf（不比对）；陡壁格（与相邻格高差超过 steep，缺省两格宽，即坡度陡于 63°）为 NaN——壁上的格心落在哪一侧说不准（M49 P1 包 K1，书 10 章②、14 章③）"""
    T = np.asarray(tris, float).reshape(-1, 3, 3)
    H = np.full((len(xs), len(ys)), -np.inf)
    if not len(T):
        return H
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    for a, b, c in T:
        det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(det) < 1e-14:
            continue
        i0, i1 = np.searchsorted(xs, min(a[0], b[0], c[0])), np.searchsorted(xs, max(a[0], b[0], c[0]), side="right")
        j0, j1 = np.searchsorted(ys, min(a[1], b[1], c[1])), np.searchsorted(ys, max(a[1], b[1], c[1]), side="right")
        if i1 <= i0 or j1 <= j0:
            continue
        x, y = X[i0:i1, j0:j1], Y[i0:i1, j0:j1]
        l1 = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / det
        l2 = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / det
        l3 = 1 - l1 - l2
        ins = (l1 >= -1e-9) & (l2 >= -1e-9) & (l3 >= -1e-9)
        sub = H[i0:i1, j0:j1]
        H[i0:i1, j0:j1] = np.where(ins, np.maximum(sub, l1 * a[2] + l2 * b[2] + l3 * c[2]), sub)
    if steep is None:
        steep = 2 * float(xs[1] - xs[0]) if len(xs) > 1 else 0.05
    P = np.pad(H, 1, mode="edge")
    nb = np.stack([P[:-2, 1:-1], P[2:, 1:-1], P[1:-1, :-2], P[1:-1, 2:]])
    with np.errstate(invalid="ignore"):
        jump = np.abs(nb - H[None]).max(0)
    steepm = ~(jump <= steep)                       # 含 −inf 邻格（零件边缘）
    return np.where(steepm & np.isfinite(H), np.nan, H)


RING_OFFSET = 0.0   # 接触角取样圈就在刀具圆周上（M49 P1 包 G）。有料 = 还没切、或在最近 R/4 刀路长度内刚被切掉（本刀位前面那一薄条），
# 四个格心双线性加权过半判。与精确几何对照：侧铣（h = 0.05）差 0.1° 以内，FreeCAD 自适应开粗各分位差 2° 以内


_BARRELS: dict = {}


def _barrel(tl: dict):
    """圆弧段刀具（ADR-0259）的刀刃外形，按参数缓存"""
    from analysis.cam import barrel as BR

    key = (tl["form"], tl["d"], tl["corner_r"], tl["seg_r"], tl.get("taper"), tl.get("L"))
    if key not in _BARRELS:
        _BARRELS[key] = BR.from_spec(tl)
    return _BARRELS[key]


def simulate_mill(parsed, stock, tools, target=None, h=None, tol=0.01, on_move=None, machine=None, profile=False):
    """stock：{"box": (xmin, ymin, xmax, ymax), "top": 0} 或 {"polygon": [[x, y], ..], "top": 0}（轴上铣键槽另给 "cyl_r"；
    毛坯模型另给 "top_triangles"：程序坐标的三角形，顶面逐格取高度，ADR-0286）
    tools：{刀号: {"kind": "endmill" | "ballend" | "drill" | "tap" | "chamfer" | "thread_mill", "d": 直径, "pitch": 丝锥螺距, "tip_d": 倒角刀刀尖直径,
           "angle": 倒角刀锥角, "core_d": 螺纹铣刀齿根直径}；"taper"（锥度立铣刀）另给 "half_angle" 半锥角、"L" 刃长}
    target(x, y 网格) → 目标高度数组（None 表示不比对）。返回高度图、碰撞、过切 / 残留
    on_move(mv, H, xs, ys)：每段走刀切削之前调用（整机仿真查刀杆、刀柄碰剩下的材料，machine_sim.heightmap_hook）
    machine：旧字段视图（machines.get）。给了就按机床文件的快移方式查快移段（ADR-0161 A5）：linear 按直线；dogleg 各轴按自己的快移速度
    同时起步、先到先停（折线）；没写 / unknown：直线、折线两种走法和轴向长方体包络都查——两种走法都撞报错误，
    只有一种撞或只有包络相交报“未知：可能撞，取决于快移方式”；不给 machine 沿用原来的直线查法
    profile：进给优化（ADR-0232）用——每段切削记逐刀位剖面 mv["_prof"] = (s 离段起点的距离, φ 接触角°（没料为 0）, 累计切掉的体积 mm³)"""
    poly = np.asarray(stock["polygon"], float) if stock.get("polygon") else None
    if poly is not None:
        bx0, by0 = poly.min(0)
        bx1, by1 = poly.max(0)
    else:
        bx0, by0, bx1, by1 = (float(v) for v in stock["box"])
    xmin, ymin, xmax, ymax = bx0, by0, bx1, by1
    pad = max(t.get("d", 10) for t in tools.values()) if tools else 10.0
    xmin, ymin, xmax, ymax = xmin - pad, ymin - pad, xmax + pad, ymax + pad
    h = h or max(0.1, max(xmax - xmin, ymax - ymin) / 500.0)
    nx, ny = math.ceil((xmax - xmin) / h), math.ceil((ymax - ymin) / h)
    xs = xmin + (np.arange(nx) + 0.5) * h
    ys = ymin + (np.arange(ny) + 0.5) * h
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    inside = _in_polygon(X, Y, poly) if poly is not None else (X >= bx0) & (X <= bx1) & (Y >= by0) & (Y <= by1)
    top = float(stock.get("top", 0.0))
    AIR = -1e6
    H = np.where(inside, top, AIR)
    S = np.full(H.shape, -np.inf)                    # 每格最后一次被切的刀路累计长度（接触角：刚切过的算本刀位前面的料）
    cum = 0.0
    if stock.get("top_triangles") is not None and len(stock["top_triangles"]):   # 毛坯模型（铸锻件、上一道工序的工件；ADR-0286）
        M = mesh_height(stock["top_triangles"], xs, ys, steep=math.inf)     # 顶面逐格取高度，模型外面是空气
        H = np.where(inside & np.isfinite(M), M, AIR)
    if stock.get("cyl_r"):                       # 轴类零件铣键槽：毛坯顶面是圆柱面（轴线沿 X，最高点 Z0）
        R0 = float(stock["cyl_r"])
        H = np.where(inside & (np.abs(Y) < R0), np.sqrt(np.clip(R0 ** 2 - Y ** 2, 0, None)) - R0, AIR)
    issues, ap_max = [], 0.0
    missing: dict = {}                               # 刀具表里没有的刀号 → 跳过的段数（M49：不再静默跳过）
    win: list = []                                   # 最近几段（同一把刀、连续切削）的 (切掉体积, 走过长度)：切下截面积按 ≥ 2 格长度的窗口算
    flat_drill = np.zeros(H.shape, bool)             # 没写顶角、按平底钻出来的格（ADR-0174：攻丝底孔核对报未知）
    tap_flat: list = []
    low = None                                       # 毛坯模型逐格的底面高度（攻丝核对用到时才算）
    n_mv = len(parsed["moves"])
    for i_mv, mv in enumerate(parsed["moves"]):
        _PG.tick(i_mv, n_mv)                          # 进度、中断（ADR-0235）
        if on_move is not None:
            on_move(mv, H, xs, ys)
        tl = tools.get(mv["tool"])
        if not tl:
            if not mv.get("home"):
                missing[mv["tool"]] = missing.get(mv["tool"], 0) + 1
            continue
        R = (tl["core_d"] if tl.get("kind") == "thread_mill" else tl["d"]) / 2   # 螺纹铣刀：牙不画，按齿根圆柱去料（到小径）
        if tl.get("kind") == "taper":                 # 锥度立铣刀（ADR-0188）：刃长内锥面张开，按刃长处的半径算覆盖范围
            R += float(tl.get("L") or 3 * tl["d"]) * math.tan(math.radians(float(tl["half_angle"])))
        k = math.ceil(R / h) + 1
        if tl.get("kind") == "probe":                 # 测头（ADR-0245）：不切料；测针球、杆碰到材料就是错误。碰面那一段停在碰面前一个网格
            b_ = _PR.touch_trim(mv["a"], mv["b"], 2 * h) if mv.get("touch") else mv["b"]
            for x, y, z in _seg_points(np.array(mv["a"]), np.array(b_), h / 2):
                ix, iy = int((x - xmin) / h), int((y - ymin) / h)
                a0, a1, b0, b1 = max(ix - k, 0), min(ix + k + 1, nx), max(iy - k, 0), min(iy + k + 1, ny)
                d2 = (xs[a0:a1, None] - x) ** 2 + (ys[None, b0:b1] - y) ** 2
                zb = z + R - np.sqrt(np.clip(R * R - d2, 0.0, None))
                if ((d2 <= R * R) & (H[a0:a1, b0:b1] > zb + 1e-6)).any():
                    issues.append({"line": mv["line"], "level": "error",
                                   "text": f"测头碰到工件（X{x:.2f} Y{y:.2f} Z{z:.2f}）：测针只能碰被测面，要测的特征还没加工出来或测量位置不对"})
                    break
            continue
        if mv.get("tap") is not None or tl.get("kind") == "tap":   # 丝锥：不按切削去料；查底孔钻到位、螺距与丝锥一致（ADR-0106 Q3b）
            if mv["t"] != "rapid" and mv["b"][2] < mv["a"][2]:
                pt = float(tl.get("pitch") or 0.0)
                if pt and abs((mv.get("tap") or 0.0) - pt) > 1e-3:
                    issues.append({"line": mv["line"], "level": "error",
                                   "text": f"攻丝进给 F 与转速 S 之比 {mv.get('tap') or 0:.3f} mm 不等于丝锥螺距 {pt:g}（会乱牙、断丝锥）"})
                r1 = (tl["d"] - 1.0825 * pt) / 2 - h if pt else R * 0.8
                x, y, z = mv["b"]
                ix, iy = int((x - xmin) / h), int((y - ymin) / h)
                a0, a1, b0, b1 = max(ix - k, 0), min(ix + k + 1, nx), max(iy - k, 0), min(iy + k + 1, ny)
                sub = H[a0:a1, b0:b1]
                msk = ((xs[a0:a1, None] - x) ** 2 + (ys[None, b0:b1] - y) ** 2) <= r1 * r1
                bottom = top - float(stock["height"]) if stock.get("height") else -math.inf   # 毛坯底面以下是空的
                if stock.get("top_triangles") is not None and len(stock["top_triangles"]):    # 毛坯模型：逐格取底面，台阶底面以下也是空的
                    if low is None:
                        low = -mesh_height(np.asarray(stock["top_triangles"], float).reshape(-1, 3, 3) * [1.0, 1.0, -1.0], xs, ys, steep=math.inf)
                    lb = low[a0:a1, b0:b1]
                    bottom = np.maximum(bottom, np.where(np.isfinite(lb), lb, -math.inf))
                if (msk & (sub > np.maximum(z, bottom) + 0.05)).any():
                    issues.append({"line": mv["line"], "level": "error",
                                   "text": f"攻丝前底孔没钻到位：丝锥 M{tl['d']:g} 到 Z{z:.2f} 处还有材料（底孔至少要到小径、到攻丝深度）"})
                elif (msk & flat_drill[a0:a1, b0:b1] & (z > bottom + 0.05)).any():
                    tap_flat.append(mv["line"])
            continue
        ball = tl.get("kind") == "ballend"            # 球头刀（ADR-0106 Q3c 曲面评估）
        bprof = _barrel(tl) if tl.get("kind") == "barrel" else None   # 圆弧段刀具（ADR-0259）：刀刃最低点 z(r)
        cone = None                                   # 倒角刀（锥形）：刀尖小端半径、tan(半锥角)
        if tl.get("kind") == "chamfer":
            cone = (float(tl.get("tip_d", 0.0)) / 2, math.tan(math.radians(float(tl.get("angle", 90.0)) / 2)))
        elif tl.get("kind") == "taper":               # 锥度立铣刀：刀尖平面半径 d/2，往上按半锥角张开（刀尖圆角在高度图里不计，多切不超过圆角）
            cone = (float(tl["d"]) / 2, math.tan(math.radians(max(float(tl["half_angle"]), 1e-6))))
        elif tl.get("kind") == "drill" and tl.get("tip_angle"):      # 钻头按真钻尖锥（ADR-0174）；没写顶角按平底，攻丝底孔核对报未知
            cone = (0.0, math.tan(math.radians(float(tl["tip_angle"]) / 2)))
        pts = _seg_points(np.array(mv["a"]), np.array(mv["b"]), h / 2)
        legs = _rapid_legs(mv, machine)               # 快移的各轴独立走法折线顶点（只在多轴、各轴用时不同时有）
        rmode = _rapid_mode(machine) if legs else "linear"
        if legs and rmode == "dogleg":
            pts = np.vstack([pts_ for pts_ in (_seg_points(np.array(p0), np.array(p1), h / 2) for p0, p1 in itertools.pairwise(legs))])
        worst = 0.0
        pre = None                                    # 快移：撞深按“这一段走之前”的高度算，不能拿边走边切后的高度比（M49 P0-7）
        if mv["t"] == "rapid":
            ci, cj = (pts[:, 0] - xmin) / h, (pts[:, 1] - ymin) / h
            pi0, pi1 = max(int(ci.min()) - k, 0), min(int(ci.max()) + k + 1, nx)
            pj0, pj1 = max(int(cj.min()) - k, 0), min(int(cj.max()) + k + 1, ny)
            pre = (pi0, pj0, H[pi0:pi1, pj0:pj1].copy())
        # 接触角 φ（M49 P1 包 G，书 11 章①）：每个刀位在刀具圆周上取一圈点（每格弧长 4 点），数走刀方向前半圆上有料的点（还没切、或刚被本段前几个刀位切掉）
        # （高于刀底 0.005），φ = 有料的点数 / 一圈点数 × 360°；每段记 φ 的中位数（ae）、最大值与位置（ae_peak），ae = R(1 − cos φ)。
        # 原来量“新切掉的格在走刀垂直方向上铺多宽”、整段取中位数，拐角的接触角尖峰（直角处接近满槽）看不见
        dxy = np.array(mv["b"][:2], float) - np.array(mv["a"][:2], float)
        lxy = float(np.hypot(*dxy))
        fwd = dxy / lxy if lxy >= h and mv["t"] != "rapid" else None
        if fwd is not None:
            nring = max(144, math.ceil(4 * 2 * math.pi * R / h))
            th = np.arange(nring) * (2 * math.pi / nring)
            rx, ry = (R + RING_OFFSET * h) * np.cos(th), (R + RING_OFFSET * h) * np.sin(th)
            front = (np.cos(th) * fwd[0] + np.sin(th) * fwd[1]) >= -1e-9
            rx, ry = rx[front], ry[front]
        phis, phi_at = [], None
        vol, plen = 0.0, 0.0                         # 这段切掉的体积、走过的长度：切下截面积 = vol / plen（ADR-0176 补充）
        n_conv = n_climb = 0                         # 顺逆铣（书 10 章④）：有料的一侧在走刀方向左边 = 逆铣（主轴正转）
        prev_p = None
        prof = [] if (profile and mv["t"] == "feed") else None
        for x, y, z in pts:
            if prev_p is not None:
                d_ = math.dist(prev_p, (x, y, z))
                cum += d_
                plen += d_
            prev_p = (x, y, z)
            if prof is not None:
                if prof:
                    prof.append([plen, 0.0, prof[-1][2]])
                else:
                    prof.append([plen, 0.0, 0.0])
            ix, iy = int((x - xmin) / h), int((y - ymin) / h)
            a0, a1 = max(ix - k, 0), min(ix + k + 1, nx)
            b0, b1 = max(iy - k, 0), min(iy + k + 1, ny)
            if a1 <= a0 or b1 <= b0:
                continue
            sub = H[a0:a1, b0:b1]
            rho2 = (xs[a0:a1, None] - x) ** 2 + (ys[None, b0:b1] - y) ** 2
            msk = rho2 <= R * R                                                          # 刀具圆盘盖住的格（按格中心）
            if ball:                                                                     # 球头刀：刀尖在球的最低点
                zt = z + R - np.sqrt(np.clip(R * R - rho2, 0.0, None))
            elif bprof is not None:
                zt = z + bprof.lower(np.minimum(np.sqrt(rho2), R))
            else:
                zt = z if cone is None else z + np.maximum(np.sqrt(rho2) - cone[0], 0.0) / cone[1]   # 倒角刀：锥面
            hit = msk & (sub > zt)
            # 切深、切下截面积只量刀具圆盘里离刀沿超过 tol 的格（ADR-0184）：格心正好落在零件面上的那一格，刀沿只“擦”到
            # 圆弧拟合、弦高留下的零点几微米，按格却算整格高——型腔竖角里 R2.5 报 2.86 mm，三维 dexel 实切 0.33 mm。去料照样按整个圆盘
            core = msk if (pre is not None or R <= 2 * tol) else (rho2 <= (R - tol) ** 2)
            hc = hit & core
            if pre is not None:
                ref = pre[2][a0 - pre[0]:a1 - pre[0], b0 - pre[1]:b1 - pre[1]]
                hr = msk & (ref > zt)
                if hr.any():
                    worst = max(worst, float((ref[hr] - zt[hr] if (cone is not None or ball or bprof is not None) else ref[hr] - z).max()))
            if hit.any():
                if pre is None and hc.any():
                    worst = max(worst, float((sub[hc] - zt[hc] if (cone is not None or ball or bprof is not None) else sub[hc] - z).max()))
                if fwd is not None and (hit & (sub - z > 0.005)).any():
                    u = (x + rx - xmin) / h - 0.5               # 双线性：四个格心的“有料”按距离加权，过半算有料（边界估到格内）
                    v = (y + ry - ymin) / h - 0.5
                    i0, j0 = np.floor(u).astype(int), np.floor(v).astype(int)
                    fu, fv = u - i0, v - j0
                    frac = np.zeros(len(u))
                    for di, dj, w in ((0, 0, (1 - fu) * (1 - fv)), (1, 0, fu * (1 - fv)), (0, 1, (1 - fu) * fv), (1, 1, fu * fv)):
                        ii, jj = i0 + di, j0 + dj
                        okk = (ii >= 0) & (ii < nx) & (jj >= 0) & (jj < ny)
                        frac[okk] += w[okk] * ((H[ii[okk], jj[okk]] > z + 0.005) | (cum - S[ii[okk], jj[okk]] <= 0.25 * R))
                    mat = frac >= 0.5
                    phi = 360.0 * float(mat.sum()) / nring
                    if mat.any() and phi < 170.0:            # 满槽两边都有料，不分顺逆
                        side = float(np.mean(fwd[0] * ry[mat] - fwd[1] * rx[mat])) / R
                        if side > 0.2:
                            n_conv += 1
                        elif side < -0.2:
                            n_climb += 1
                    if not phis or phi > max(phis):
                        phi_at = (float(x), float(y), float(z))
                    phis.append(phi)
                    if prof is not None:
                        prof[-1][1] = phi
                newz = zt[hit] if (cone is not None or ball or bprof is not None) else z
                if mv["t"] != "rapid" and hc.any():
                    vol += float(np.sum(sub[hc] - (zt[hc] if (cone is not None or ball or bprof is not None) else z))) * h * h
                    if prof is not None:
                        prof[-1][2] = vol
                sub[hit] = newz
                S[a0:a1, b0:b1][hit] = cum
            if tl.get("kind") == "drill" and cone is None and mv["t"] != "rapid":
                flat_drill[a0:a1, b0:b1] |= msk
        if prof:
            mv["_prof"] = np.asarray(prof, float)
        if legs and rmode == "unknown":
            def _depth(pp, pre=pre, R=R, h=h, xmin=xmin, ymin=ymin, ball=ball, cone=cone, k=k):
                w_ = 0.0
                for x, y, z in pp:
                    ix, iy = int((x - xmin) / h), int((y - ymin) / h)
                    a0, a1 = max(ix - k, 0), min(ix + k + 1, nx)
                    b0, b1 = max(iy - k, 0), min(iy + k + 1, ny)
                    a0, a1 = max(a0, pre[0]), min(a1, pre[0] + pre[2].shape[0])      # 折线顶点在格边界上差一点点：只查快照覆盖的格
                    b0, b1 = max(b0, pre[1]), min(b1, pre[1] + pre[2].shape[1])
                    if a1 <= a0 or b1 <= b0:
                        continue
                    rho2 = (xs[a0:a1, None] - x) ** 2 + (ys[None, b0:b1] - y) ** 2
                    msk = rho2 <= R * R
                    if ball:
                        zt = z + R - np.sqrt(np.clip(R * R - rho2, 0.0, None))
                    else:
                        zt = z if cone is None else z + np.maximum(np.sqrt(rho2) - cone[0], 0.0) / cone[1]
                    ref = pre[2][a0 - pre[0]:a1 - pre[0], b0 - pre[1]:b1 - pre[1]]
                    hr = msk & (ref > zt)
                    if hr.any():
                        w_ = max(w_, float((ref[hr] - zt[hr] if (cone is not None or ball) else ref[hr] - z).max()))
                return w_
            alt = np.vstack([_seg_points(np.array(p0), np.array(p1), h / 2) for p0, p1 in itertools.pairwise(legs)])
            w_dog = _depth(alt)
            w_box = _box_depth(pre, xs, ys, mv, R, ball, cone, pi0, pj0, pi1, pj1)
            lin_hit, dog_hit = worst > 0.005, w_dog > 0.005
            if w_box > 0.005 or lin_hit or dog_hit:
                if lin_hit and dog_hit:
                    issues.append({"line": mv["line"], "level": "error",
                                   "text": f"快移撞到工件：切进 {min(worst, w_dog):.2f} mm（直线插补、各轴独立两种走法都撞；快移不能切削）"})
                else:
                    issues.append({"line": mv["line"], "level": "unknown",
                                   "text": f"第 {mv['line']} 行快移：未知：可能撞，取决于快移方式（机床文件没写快移方式；"
                                           f"直线走法切进 {worst:.2f} mm，各轴独立走法切进 {w_dog:.2f} mm，轴向长方体包络切进 {w_box:.2f} mm）"})
            worst = 0.0
        if worst > 0.005:
            if mv["t"] == "rapid":
                issues.append({"line": mv["line"], "level": "error", "text": f"快移撞到工件：切进 {worst:.2f} mm（快移不能切削）"})
            else:
                ap_max = max(ap_max, worst)
                mv["ap"] = worst
                # 切下截面积（mm²，ADR-0176 补充）：切掉的体积 ÷ 走过的长度，直接量，竖直下刀、球头埋在角里也量得出。
                # 三维精加工一段常比一个格还短，体积按格算会忽有忽无：往前连同几段（同一把刀、连续切削）凑满一个刀径长再除
                wl = max(2 * h, 2 * R)                # 窗口取一个刀径：与按整段取中位数的切宽一样看稳态，拐角尖峰另由接触角检查管
                vs, ls = vol, plen
                for v_, l_, _t in reversed(win):
                    if ls >= wl:
                        break
                    vs, ls = vs + v_, ls + l_
                if ls >= wl or plen >= 2 * h:
                    mv["cut_area"] = vs / ls
                if phis:                              # 接触角换成切宽：ae 取这段的中位数（稳态），ae_peak 取最大（拐角、段尾的尖峰，连位置）；
                    pm = max(phis)                    # 各刀位的 φ 留给自适应开粗统计
                    mv["ae"] = R * (1 - math.cos(math.radians(min(float(np.median(phis)), 180.0))))
                    mv["ae_peak"] = R * (1 - math.cos(math.radians(min(pm, 180.0))))
                    mv["phi_max"], mv["phi_at"], mv["_phis"] = pm, phi_at, np.asarray(phis, np.float32)
                    if mv.get("ccw"):                 # 主轴反转：左右对调
                        n_conv, n_climb = n_climb, n_conv
                    mv["conv_n"], mv["climb_n"] = n_conv, n_climb
        if mv["t"] == "rapid" or mv.get("home"):
            win = []
        else:
            if win and win[-1][2] != mv["tool"]:
                win = []
            win.append((vol, plen, mv["tool"]))
            if len(win) > 4096:                  # 窗口只往回看一个刀径，留够段数就行
                win = win[-2048:]
    issues += _missing_tools(missing, False)
    if tap_flat:
        issues.append({"line": tap_flat[0], "level": "unknown",
                       "text": f"攻丝底孔（{len(tap_flat)} 处，第 {tap_flat[0]} 行起）：钻头没写顶角，按平底算够深；钻尖锥里底孔够不够深没查"})
    res = {"x": xs, "y": ys, "H": H, "inside": inside, "issues": issues, "ap_max": ap_max, "h": h}
    if target is not None:
        T = target(X, Y)
        m = inside & ~np.isnan(T)
        dev = np.where(m & np.isfinite(T), H - T, 0.0)
        res["dev_min"] = float(dev.min())
        res["dev_max"] = float(dev.max())
        res["over"] = int((dev < -tol).sum())
        res["under_mask"] = dev > tol
        if res["over"]:
            res["issues"].append({"line": None, "level": "error", "text": "过切：{} 格比目标低，最多 {:.3f} mm".format(res["over"], -dev.min())})
    return res
