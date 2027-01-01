"""后处理（ADR-0059）：把刀路动作表写成 FANUC 风格 G 代码。搬自问渠数字工厂第 13 轮 cae/cam_post.py，机床参数改为传入。"""

from __future__ import annotations

import math


def num(v, nd=3):
    """FANUC 数字：一定带小数点（不带小数点的 X200 在很多 FANUC 系统里是 0.2 mm），去掉多余的 0。"""
    s = f"{float(v):.{nd}f}"
    if "." not in s:                     # 0 位小数：整数照写、补小数点（F600 不能去 0 成 F6）
        s += "."
    s = s.rstrip("0") if s.split(".")[1] else s
    if s.endswith(".") and nd > 0:
        s += "0"
    return {"-0.0": "0.0", "-0.": "0."}.get(s, s)


def lathe_ik_words(mv, pos, fmt=num) -> list[str]:
    """车削圆弧的 I K 字（ADR-0373）：pos 是写出来的起点 {x 直径, z}；I 半径值增量（各家车床通用，FANUC / 哈斯 / 西门子手册例子）"""
    from analysis.cam import arcfit

    i, k = arcfit.lathe_ik(mv, (pos["x"], pos["z"]), fmt)
    return [f"I{i}", f"K{k}"]


def drill_g(mv) -> str:
    """钻孔动作的 FANUC 循环：G73 断屑、G83 排屑、G82 孔底暂停、G81（书 12-④，ADR-0179）；
    铰孔 / 进给退出的镗孔 G85、主轴停快退的镗孔 G86、精镗 G76（ADR-0288）；进给退出带孔底暂停 G89（ADR-0289）；背镗 G87（ADR-0293）"""
    cyc = mv.get("cycle")
    if cyc == "ream" and (mv.get("dwell_s") or 0) > 0:
        return "G89"
    if cyc:
        return {"ream": "G85", "bore_stop": "G86", "bore_orient": "G76", "back_bore": "G87"}[cyc]
    if mv.get("q"):
        return "G73" if mv.get("chip_break") else "G83"
    return "G82" if (mv.get("dwell_s") or 0) > 0 else "G81"


def dwell_ms(mv) -> int:
    """G82 / G89 的 P：FANUC 是毫秒、不带小数点"""
    return round(float(mv["dwell_s"]) * 1000)


def comment(text):
    """注释里不能有括号和 %（% 在 FANUC 里是程序开始 / 结束符）。"""
    return "(" + str(text).replace("(", "[").replace(")", "]").replace("（", "[").replace("）", "]").replace("%", " pct") + ")"


def _header(prog, machine, lines):
    h = prog.get("header", {})
    lines += ["%", f"O{int(prog.get('number', 1)):04d} {comment(prog.get('title', ''))}"]
    for k, lab in (("item", "零件"), ("revision", "版本"), ("operation", "工序"), ("stock", "毛坯"), ("material", "材料"),
                   ("author", "编程")):
        if h.get(k):
            lines.append(comment(f"{lab} {h[k]}"))
    lines.append(comment("机床 " + machine["name"]))
    lines.append(comment(prog.get("generator") or "FreeCAD AI Parts 数控编程"))
    for op in prog["ops"]:
        if op.get("swiss"):                       # 走心机送料段（ADR-0257）不进仿真程序
            continue
        t = op["tool"]
        lines.append(comment(f"T{t['n']:02d} {t.get('name', '')}" + (f" D{num(t['d'])}" if t.get("d") else "")))
    if wear_comp(prog):                         # 磨损模式刀补（ADR-0223）
        lines.append(comment("磨损模式刀补：D 号只放磨损，几何半径填 0"))


def b_turn_note(op) -> str:
    bt = op["b_turn"]
    return f"B-AXIS TURNING T{op['tool']['n']} L{bt['L']:.3f} B{bt['deg']:g} NO TOOL OFFSET X Z = MACHINE AXES"


def post_lathe(prog, machine):
    """数控车：G18（ZX 平面）、X 直径编程、G99 每转进给、G96 恒线速 + G50 限速。"""
    lines: list[str] = []
    _header(prog, machine, lines)
    lines.append("G21 G18 G40 G97 G99")
    hx, hz = machine["home"]
    for op in prog["ops"]:
        if op.get("swiss"):                        # 走心机送料段（ADR-0257）不进仿真程序
            continue
        t, sp = op["tool"], op["spindle"]
        if op.get("interp"):                       # 车铣：动力刀铣削工序（ADR-0106 C2b），仿真用的写法
            lines += millturn_lines(op, (hx, hz), None)
            continue
        lines.append(comment(op.get("title", "")))
        lines.append(f"G00 X{num(hx)} Z{num(hz)}")
        lines.append(f"T{t['n']:02d}{t.get('offset', t['n']):02d}")
        if op.get("b_turn"):                       # B 轴车削（ADR-0106 C4a）：B 定位，走刀写 B 轴回转中心的位置
            lines += [comment(b_turn_note(op)), f"G00 B{num(op['b_turn']['deg'])}"]
        if sp.get("css"):
            lines.append(f"G50 S{int(min(sp.get('max_rpm', machine['max_rpm']), machine['max_rpm']))}")
            lines.append(f"G96 S{round(sp['css'])} M03")
        else:
            lines.append(f"G97 S{round(sp['rpm'])} M03")
        first, last_f, mode = True, None, None
        pos = {"x": hx, "z": hz}
        for mv in op["moves"]:
            if mv["t"] == "comment":
                lines.append(comment(mv["text"]))
                continue
            g = {"rapid": "G00", "thread": "G32"}.get(mv["t"], "G01")
            if mv["t"] == "arc":                     # 车削圆弧（ADR-0373）：I 是半径值的圆心增量
                g = "G02" if mv["cw"] else "G03"
                ik = lathe_ik_words(mv, pos)
            ax = []
            for a in ("x", "z"):
                if a not in pos or abs(pos[a] - mv[a]) > 5e-4:
                    ax.append(a.upper() + num(mv[a]))
                    pos[a] = mv[a]
            cw = comp_words(mv, t, lathe=True)       # 磨损模式刀尖圆弧补偿（ADR-0227）：G42 / G41 / G40，刀补号随 T
            if not ax and cw:                        # 开关补偿的段没有移动：照写坐标（出正式程序时报错，postproc._lathe）
                ax = [f"X{num(mv['x'])}", f"Z{num(mv['z'])}"]
            if not ax:
                continue
            w = [g] if g != mode else []
            mode = g
            w += cw
            w += ax
            if mv["t"] == "arc":
                w += ik
            if g == "G32":
                w.append("F" + num(mv["pitch"], 4))
                last_f = None
            elif g in ("G01", "G02", "G03") and mv.get("f") != last_f:
                w.append("F" + num(mv["f"], 3))
                last_f = mv["f"]
            if first:
                w.append("M08")
                first = False
            lines.append(" ".join(w))
        lines += [f"G00 X{num(hx)} Z{num(hz)} M09", "M05"]
    lines += ["M30", "%"]
    return "\n".join(lines) + "\n"


TILT_RETRACT_CLEAR_MM = 2.0   # 倾斜面转完后沿刀轴退到毛坯最高角点以上的距离


CYCLE_SAFE_MM = 5.0      # 钻孔、攻丝段没写 safe 时的初始平面 Z（各写法里 mv.get("safe", 5.0) 的 5.0）


def tilt_retract(frame, box, top, bottom, safe):
    """倾斜面转完回转轴后先退到的平面 Z（书稿 17 章②）：毛坯包围盒 8 个角点在平面坐标里的最大 Z 加余量，不低于工序的安全高度。
    摆头机床转完以后刀尖的平面 Z 取决于转之前的机床位置，先走 XY 会扫过毛坯"""
    import numpy as np

    from analysis.cam import tilt

    R = tilt.matrix(frame)
    o = np.asarray(frame["origin"], float)
    zc = max(float((R.T @ (np.array([x, y, z], float) - o))[2]) for x in (box[0], box[2]) for y in (box[1], box[3])
             for z in (top, bottom))
    return max(float(safe), zc + TILT_RETRACT_CLEAR_MM)


def tilt_lines(op) -> list[str]:
    """3+2 倾斜面（ADR-0106 C2a）：工序带 frame 时写 G68.2（平面原点 + Z-X-Z 欧拉角）和 G53.1（刀轴转到平面法向）；
    这道工序的坐标都是平面坐标，工序结束 G69 取消"""
    if op.get("index"):
        return index_lines(op, "fanuc")
    fr = op.get("frame")
    if not fr:
        return []
    from analysis.cam import tilt

    i, j, k = tilt.euler_zxz(tilt.matrix(fr))
    o = fr["origin"]
    # 转工作台前先把 Z 退到机床原点（刀具离开工件），再定倾斜面、转回转轴
    return ["G91 G28 Z0.0", "G90", f"G68.2 X{num(o[0])} Y{num(o[1])} Z{num(o[2])} I{num(i, 4)} J{num(j, 4)} K{num(k, 4)}", "G53.1"]


def index_lines(op, dialect: str, fmt=None, h=None) -> list[str]:
    """四轴分度（ADR-0375）：先把 Z 退到机床原点，再转转台到这道工序的角度（不倾斜的工序转回 0）；
    之后是普通三轴程序（坐标已是转台转过以后的）。fanuc / siemens / heidenhain（h 是海德汉的数字写法）"""
    nm, h = fmt or num, h or (lambda v: v)
    w = " ".join(f"{a}{h(nm(v))}" for a, v in op["index"].items())
    if dialect == "heidenhain":
        return ["M140 MB MAX", f"L {w} R0 FMAX"]
    if dialect == "siemens":
        return ["G0 SUPA Z0", f"G0 {w}"]
    return ["G91 G28 Z0.0", "G90", f"G00 {w}"]


def live_on_lines(cfg_mt, rpm) -> list[str]:
    """开动力刀的程序行：行里写了 {rpm} 的（如哈斯 M133 P{rpm}）把转速填进去、不再另写 S；没写的照旧随后写 S 转速（ADR-0124）"""
    lines = cfg_mt.get("live_on", [])
    if any("{rpm}" in ln for ln in lines):
        return [ln.replace("{rpm}", str(rpm)) for ln in lines]
    return [*lines, f"S{rpm}"]


def millturn_lines(op, home, cfg_mt, nd=3, fnd=1, cm=comment) -> list[str]:
    """车铣的铣削工序：极坐标插补 interp = "polar"（G12.1 … G13.1，程序 X 直径、C 毫米）或圆柱插补 interp = {"cyl": 半径}
    （G7.1 C 半径 … G7.1 C0，程序 C 角度）；每分进给 G98，完了回 G99。
    cfg_mt：后处理配置的 millturn（开 / 关动力刀、C 轴的程序行）；None 时是仿真用的程序：主轴写 G97 S M03 代替动力刀（仿真只认“主轴在转”）"""
    hx, hz = home
    t, sp = op["tool"], op["spindle"]
    rpm = round(float(sp["rpm"]))
    out = [cm(op.get("title", "")), f"G00 X{num(hx, nd)} Z{num(hz, nd)}", f"T{t['n']:02d}{t.get('offset', t['n']):02d}"]
    if op.get("b_mill") is not None:          # B 轴车铣中心（ADR-0106 C4a）：轴向 B90、径向 B0 定位；正式程序随后开沿刀轴的刀长补偿（ADR-0120）
        out.append(f"G00 B{num(op['b_mill'], nd)}")
        if cfg_mt is not None:
            out += cfg_mt.get("b_tool_comp", [])
    if cfg_mt is None:
        out += ["G98", f"G97 S{rpm} M03"]
    else:
        out += ["G98", "M05", *cfg_mt.get("c_on", []), *live_on_lines(cfg_mt, rpm)]
    cyl = op["interp"].get("cyl") if isinstance(op["interp"], dict) else None
    idx = op["interp"].get("index") if isinstance(op["interp"], dict) else None
    if idx is not None:                       # C 轴分度 + Y 轴铣（G19，ADR-0106 C2b）
        out += [f"G00 C{num(idx, nd)}", "G19"]
    else:
        out.append(f"G07.1 C{num(cyl, nd)}" if cyl else "G12.1")
    pos, mode, last_f = {}, None, None
    for mv in op["moves"]:
        if mv["t"] == "comment":
            out.append(cm(mv["text"]))
            continue
        g = "G00" if mv["t"] == "rapid" else "G01"
        ax = []
        for a in (("x", "y", "z") if idx is not None else ("x", "c", "z")):
            if a in mv and (a not in pos or abs(pos[a] - mv[a]) > 5e-4):
                ax.append(a.upper() + num(mv[a], nd))
                pos[a] = mv[a]
        if not ax:
            continue
        w = [g] if g != mode else []
        mode = g
        w += ax
        if g == "G01" and mv.get("f") != last_f:
            w.append("F" + num(mv["f"], fnd))
            last_f = mv["f"]
        out.append(" ".join(w))
    out += ["G00 Y0.0", "G18"] if idx is not None else ["G07.1 C0" if cyl else "G13.1"]
    if cfg_mt is None:
        out += ["M05", "G99", f"G00 X{num(hx, nd)} Z{num(hz, nd)}"]
    else:
        out += [*cfg_mt.get("live_off", []), *cfg_mt.get("c_off", []), "G99", f"G00 X{num(hx, nd)} Z{num(hz, nd)}"]
    return out


def millturn_lines_siemens(op, home, cfg_mt, nd=3, fnd=1, cm=comment) -> list[str]:
    """西门子的车铣铣削工序（ADR-0106 C2b）：端面 TRANSMIT、圆柱面 TRACYL(d)，都在半径编程 DIAMOF 下写，完了 TRAFOOF、DIAMON。
    中间格式与 FANUC 写法相同（极坐标：x 直径、c 毫米；圆柱：x 直径、c 度），这里换成：
    TRANSMIT：X = x/2、Y = c（端面上的直角坐标，mm）；TRACYL(d)：X = x/2（半径，下刀深度）、Y = c·π·d/360（工作直径 d 上展开的弧长 mm）。
    每分进给 G94，完了回 G95。开 / 关动力刀、C 轴的程序行按后处理配置（例如切主主轴 SETMS(2) 由配置写）。"""
    hx, hz = home
    t, sp = op["tool"], op["spindle"]
    rpm = round(float(sp["rpm"]))
    cyl = op["interp"].get("cyl") if isinstance(op["interp"], dict) else None
    idx = op["interp"].get("index") if isinstance(op["interp"], dict) else None
    d = 2.0 * float(cyl) if cyl else None
    out = [cm(op.get("title", "")), f"G0 X{num(hx, nd)} Z{num(hz, nd)}", f"T{t['n']} D1",
           *([f"G0 B{num(op['b_mill'], nd)}", *cfg_mt.get("b_tool_comp", [])] if op.get("b_mill") is not None else []), "M5",
           *cfg_mt.get("c_on", []), *live_on_lines(cfg_mt, rpm), "G94"]
    if idx is not None:                       # C 轴分度 + Y 轴铣：直径编程照旧，G19 平面
        cn = op.get("c_name") or "C"          # 副主轴 C 轴的名字（机床文件），带数字时写成 C2=90（ADR-0192）
        out += [f"G0 {cn}{'=' if cn[-1].isdigit() else ''}{num(idx, nd)}", "G19"]
    else:
        n = op.get("trafo_n")                 # 第 n 组变换（副主轴一侧，ADR-0192）；不写是第 1 组
        out += ["DIAMOF", *([f"TRACYL({num(d, nd)}{f', {n}' if n else ''})", "G19"] if cyl else [f"TRANSMIT({n})" if n else "TRANSMIT", "G17"])]
    pos, mode, last_f = {}, None, None
    for mv in op["moves"]:
        if mv["t"] == "comment":
            out.append(cm(mv["text"]))
            continue
        g = "G0" if mv["t"] == "rapid" else "G1"
        v = ({"X": mv["x"], "Y": mv["y"], "Z": mv["z"]} if idx is not None else
             {"X": mv["x"] / 2.0, "Y": (mv["c"] * math.pi * d / 360.0) if cyl else mv["c"], "Z": mv["z"]})
        ax = []
        for a in ("X", "Y", "Z"):
            if a not in pos or abs(pos[a] - v[a]) > 5e-4:
                ax.append(a + num(v[a], nd))
                pos[a] = v[a]
        if not ax:
            continue
        w = [g] if g != mode else []
        mode = g
        w += ax
        if g == "G1" and mv.get("f") != last_f:
            w.append("F" + num(mv["f"], fnd))
            last_f = mv["f"]
        out.append(" ".join(w))
    out += ["G0 Y0.0", "G18"] if idx is not None else ["TRAFOOF", "DIAMON", "G18"]
    out += [*cfg_mt.get("live_off", []), *cfg_mt.get("c_off", []), "G95", f"G0 X{num(hx, nd)} Z{num(hz, nd)}"]
    return out


def simul5_lines(op, machine, safe) -> list[str]:
    """五轴联动（刀尖跟随 RTCP，ADR-0106 C3a）：FANUC 写法。先退 Z 到机床原点、转回转轴到第一个刀轴，再 G43.4 开刀尖跟随，
    每段写刀尖工件坐标 + 回转轴角度；完了 G49 关、退 Z。走刀点都要带刀轴 axis"""
    from analysis.cam import fiveaxis as FA

    model = machine.get("model") or {}
    mvs = [mv for mv in op["moves"] if mv["t"] in ("rapid", "feed")]
    if not mvs or any(mv.get("axis") is None for mv in mvs):
        raise ValueError("五轴联动工序的每个走刀点都要带刀轴 axis")
    rots = FA.rotary_path(model, [mv["axis"] for mv in mvs], breaks=[i for i, mv in enumerate(mvs) if mv["t"] == "rapid"])
    t = op["tool"]
    if op.get("_nonrtcp"):
        return nonrtcp_lines(op, machine, mvs, rots, "fanuc")
    from analysis.cam import machine_model as _MM

    if _MM.index_axis(model) is not None:              # 四轴立加没开刀尖跟随：转台联动（ADR-0376）
        return index4_lines(op, machine, mvs, rots, "fanuc")
    L = ["G91 G28 Z0.0", "G90", "G00 " + " ".join(f"{k}{num(v)}" for k, v in FA.rotary_words(model, rots[0])),
         f"G43.4 H{t.get('offset', t['n']):02d}"]
    pos, rprev, mode, last_f = {}, {}, None, None
    for k, (mv, q) in enumerate(zip(mvs, rots)):
        g = "G00" if mv["t"] == "rapid" else "G01"
        w = []
        for a in ("x", "y", "z"):
            if a in mv and (a not in pos or abs(pos[a] - mv[a]) > 5e-4):
                w.append(a.upper() + num(mv[a]))
                pos[a] = mv[a]
        for a, v in FA.rotary_words(model, q):
            if a not in rprev or abs(rprev[a] - v) > 5e-4:
                w.append(a + num(v))
                rprev[a] = v
        if not w:
            continue
        line = ([g] if g != mode else []) + w
        mode = g
        if g == "G01" and mv.get("f") != last_f:
            line.append("F" + num(mv["f"], 1))
            last_f = mv["f"]
        if k == 0:
            line.append("M08")
        lines_ok = " ".join(line)
        L.append(lines_ok)
    L += ["G49", "G91 G28 Z0.0", "G90", "M09", "M05"]
    return L


def index4_points(machine, mvs, rots) -> list[tuple[list[float], float]]:
    """四轴立加联动（ADR-0376）：刀位（工件坐标刀尖、A 角）→ 程序坐标 p′ = c + M(A)·(p − c)（M 绕 A 轴方向转 A 角，c 是 A 轴线上一点，
    机床 index_center_mm）。刀轴固定是机床 Z、长度补偿照常，所以与刀长无关。→ [(程序 X Y Z, A)]"""
    import numpy as np

    from analysis.cam import kinematics as _K
    from analysis.cam import machine_model as _MM

    ax = _MM.index_axis(machine.get("model") or {})
    c = np.asarray(machine.get("index_center_mm") or [0.0, 0.0, 0.0], float)
    out = []
    for mv, q in zip(mvs, rots, strict=True):
        th = float(q[ax["id"]])
        p = c + _K.rot(ax["direction"], th) @ (np.array([mv["x"], mv["y"], mv["z"]], float) - c)
        out.append(([float(v) for v in p], th))
    return out


def index4_lines(op, machine, mvs, rots, dialect, fmt=None, ffmt=None, inv=None) -> list[str]:
    """四轴立加联动（缠绕，ADR-0376）：先退 Z、转台转到第一点的 A，走到第一点上方（G43），再逐点写 X Y Z A。
    进给：后处理文件写了反比时间进给（dialect.inverse_time）就按 G93 写（每段 F = 刀尖进给 / 刀尖路程）；没写按 FANUC 的约定
    “直线轴与回转轴同时走时 F 是合成速度、度当毫米算”（西门子写 FGROUP(X, Y, Z, A) 同样算法），每段 F = 刀尖进给 × 合成路程 / 刀尖路程
    ——刀尖路程按刀尖在工件上走过的长度（半径取两端平均）。fanuc / siemens"""
    import math as _m

    from analysis.cam import machine_model as _MM

    ax = _MM.index_axis(machine.get("model") or {})["id"]
    nm, fm = fmt or num, ffmt or num
    sie = dialect == "siemens"
    pts = index4_points(machine, mvs, rots)
    c = machine.get("index_center_mm") or [0.0, 0.0, 0.0]
    t = op["tool"]
    (x0, y0, z0), a0 = pts[0]
    L = index_lines({"index": {ax: a0}}, dialect, nm)
    L += [f"G0 X{nm(x0)} Y{nm(y0)}", f"G0 Z{nm(z0)} M8"] if sie else \
        [f"G00 X{nm(x0)} Y{nm(y0)}", f"G43 Z{nm(z0)} H{t.get('offset', t['n']):02d} M08"]
    if sie:
        L.append(f"FGROUP(X,Y,Z,{ax})")
    prev = {"X": x0, "Y": y0, "Z": z0, ax: a0}
    mode, last_f, inv_on = None, None, False
    for k in range(1, len(pts)):
        mv, (p, a) = mvs[k], pts[k]
        q = {"X": p[0], "Y": p[1], "Z": p[2], ax: a}
        w = [f"{key}{nm(v)}" for key, v in q.items() if abs(v - prev[key]) > 5e-4]
        if not w:
            continue
        pm, pa = [prev["X"], prev["Y"], prev["Z"]], prev[ax]
        g = ("G0" if sie else "G00") if mv["t"] == "rapid" else ("G1" if sie else "G01")
        fw = []
        if mv["t"] != "rapid":
            r0, r1 = (_m.hypot(pm[1] - c[1], pm[2] - c[2]), _m.hypot(p[1] - c[1], p[2] - c[2]))
            lin = _m.dist(pm, p)
            tip = _m.hypot(lin, (r0 + r1) / 2 * _m.radians(a - pa))      # 程序坐标的直线路程 + 半径 × 转角
            f = float(mv["f"])
            if inv:
                fv = f / max(tip, 1e-6)
                if not inv_on:
                    L.append(inv["on"])
                    inv_on = True
                fw = [f"F{fm(fv, 3)}"]
            else:
                comp = _m.sqrt(lin * lin + (a - pa) ** 2)
                fs = fm(f * comp / tip if tip > 1e-9 else f, 1)
                if fs != last_f:
                    fw = [f"F{fs}"]
                    last_f = fs
        L.append(" ".join(([g] if g != mode else []) + w + fw))
        mode = g
        prev = q
    if inv_on:
        L.append(inv["off"])
    if sie:
        L += ["FGROUP()", "G0 SUPA Z0", "M9", "M5"]
    else:
        L += ["G91 G28 Z0.0", "G90", "M09", "M05"]
    return L


def nonrtcp_lines(op, machine, mvs, rots, dialect, h=None, fmt=None, ffmt=None, inv=None) -> list[str]:
    """五轴联动、机床没开刀尖跟随（ADR-0106 C3c-2）：写机床各轴位置（按刀长、工件零点在机床坐标里的位置逐点逆解；
    机床直线插补时刀尖走弯超过 0.01 mm 就插点）。不加长度补偿，G54 要设为 0；换刀长、换装夹要重出程序（程序头写明）。
    dialect：fanuc / siemens / heidenhain（h 是海德汉的数字写法）。
    inv（ADR-0188，书 20 章④）：后处理文件的 inverse_time {"on", "off"}；给了就按反比时间进给写切削段：
    每段 F = 刀尖进给 / 刀尖路程（1/min，即 1 / 段时间），每段都写 F；刀尖不动的段（只转回转轴）沿用上一段的 F；
    第一段切削前写 on，结束写 off。海德汉不用（没有反比时间进给）"""
    from analysis.cam import fiveaxis as FA

    model = machine.get("model") or {}
    nr = op["_nonrtcp"]
    L0, off = float(nr["L"]), [float(v) for v in nr["off"]]
    pts = FA.machine_points(model, [[mv["x"], mv["y"], mv["z"]] for mv in mvs], [mv["axis"] for mv in mvs], rots, L0, off)
    h = h or (lambda v: v)
    nm = fmt or num
    kl, sie = dialect == "heidenhain", dialect == "siemens"
    note = f"NON-RTCP T{op['tool']['n']} L{L0:.3f} WORK ZERO X{off[0]:g} Y{off[1]:g} Z{off[2]:g} G54=0 NO LENGTH OFFSET"
    order = [a["id"] for a in model["axes"]]
    first = pts[0][0]
    rot0 = " ".join(f"{a}{h(nm(first[a]))}" for a in order if a in first and any(x["id"] == a and x["type"] == "rotary" for x in model["axes"]))
    if kl:
        L = [f"; {note}", "M140 MB MAX", f"L {rot0} R0 FMAX"]
    elif sie:
        L = [f"; {note}", "G0 SUPA Z0", f"G0 {rot0}"]
    else:
        L = [f"({note})", "G49", "G91 G28 Z0.0", "G90", f"G00 {rot0}"]
    prev, mode, last_f = {}, None, None
    inv = None if kl else inv
    inv_on, last_tip, inv_f = False, None, None
    for k, (q, _tip, _w, i) in enumerate(pts):
        mv = mvs[i]
        seg = math.dist(_tip, last_tip) if last_tip is not None else 0.0
        last_tip = _tip
        w = []
        for a in order:
            if a in q and (a not in prev or abs(prev[a] - q[a]) > 5e-4):
                w.append(a + h(nm(q[a])))
                prev[a] = q[a]
        if not w:
            continue
        fw = ""
        if inv and mv["t"] == "feed":
            if seg > 1e-4:
                inv_f = float(mv["f"]) / seg
            if inv_f is None:                        # 第一段就只转回转轴：按 1 mm 的刀尖路程算，保守地慢
                inv_f = float(mv["f"])
            fw = ffmt(inv_f, 3) if ffmt else num(inv_f, 3)
        elif mv["t"] == "feed" and mv.get("f") != last_f:
            fw = ffmt(mv["f"], 1) if ffmt else num(mv["f"], 1)
            last_f = mv["f"]
        if k == 0 and op.get("_pre32") and mv["t"] == "rapid" and any(x.startswith("Z") for x in w):
            # 预转程序（ADR-0188）：Z 在机床最高处，先走 X、Y（回转轴已到位），再下 Z——不在转完的位置斜着扫下去（书 17 章②）
            wz = [x for x in w if x.startswith("Z")]
            wo = [x for x in w if not x.startswith("Z")]
            if wo:
                L.append(f"L {' '.join(wo)} R0 FMAX" if kl else " ".join([("G0" if sie else "G00"), *wo]))
            w = wz
            mode = None if kl else ("G0" if sie else "G00")
        if kl:
            L.append(" ".join(f"L {' '.join(w)} R0 {'FMAX' if mv['t'] == 'rapid' else (f'F{fw}' if fw else '')}".split()))
            continue
        g = ("G0" if sie else "G00") if mv["t"] == "rapid" else ("G1" if sie else "G01")
        if inv and mv["t"] == "feed" and not inv_on:
            L.append(inv["on"])
            inv_on = True
        L.append(" ".join(([g] if g != mode else []) + w + ([f"F{fw}"] if fw else [])))
        mode = g
    if inv_on:
        L.append(inv["off"])
    if kl:
        L += ["M140 MB MAX", "M9", "M5"]
    elif sie:
        L += ["G0 SUPA Z0", "M9", "M5"]
    else:
        L += ["G91 G28 Z0.0", "G90", "M09", "M05"]
    return L


def post_mill(prog, machine):
    """2.5 轴铣：G17、G90 绝对、G94 每分进给、G54、M06 换刀、G43 长度补偿、G81 / G83 钻孔循环。"""
    lines: list[str] = []
    _header(prog, machine, lines)
    lines.append("G21 G17 G40 G49 G80 G90 G94")
    for op in prog["ops"]:
        t, sp = op["tool"], op["spindle"]
        safe = op.get("safe", 50.0)
        op["_line"] = len(lines) + 1             # 这道工序从程序第几行起（仿真后按工序统计用，如自适应开粗的切宽）
        lines.append(comment(op.get("title", "")))
        wcs = f"G{int(op.get('wcs', 54))}"
        if op.get("probe"):                      # 测头测量（ADR-0245）：雷尼绍 Inspection Plus 宏，不开主轴、不开冷却
            from analysis.cam import probe as _PR

            lines += [f"T{t['n']} M06", wcs, *_PR.op_body(op, "fanuc", num, num)]
            continue
        if op.get("keep_tool"):                  # 多工位同一把刀换工位（ADR-0206）：不换刀，回 Z 参考点后换工件坐标
            lines += ["G91 G28 Z0.0", "G90", wcs, f"S{round(sp['rpm'])} M03"]
        else:
            lines += [f"T{t['n']} M06", wcs, f"S{round(sp['rpm'])} M03"]
        if op.get("simul5"):
            lines += simul5_lines(op, machine, safe)
            continue
        lines += tilt_lines(op)
        mvs = [mv for mv in op["moves"] if mv["t"] != "comment"]
        x0 = next((mv for mv in mvs if "x" in mv), {"x": 0, "y": 0})
        if op.get("frame") or op.get("index"):   # 倾斜面、四轴分度：转完先沿刀轴退到毛坯以上，再走 XY，再下到安全高度（书稿 17 章②）
            zr = float(op.get("_zr", safe))
            lines.append(f"G43 Z{num(zr)} H{t.get('offset', t['n']):02d} M08")
            lines.append(f"G00 X{num(x0['x'])} Y{num(x0['y'])}")
            if zr > safe + 5e-4:
                lines.append(f"Z{num(safe)}")
        else:
            lines.append(f"G00 X{num(x0['x'])} Y{num(x0['y'])}")
            lines.append(f"G43 Z{num(safe)} H{t.get('offset', t['n']):02d} M08")
        last_f, mode, cyc = None, None, None
        pos = {"x": x0["x"], "y": x0["y"], "z": safe}
        plane = "xy"
        for mv in op["moves"]:
            if mv["t"] == "comment":
                lines.append(comment(mv["text"]))
                continue
            pl = mv.get("plane", "xy") if mv["t"] == "arc" else "xy"
            if pl != plane:                               # G18 / G19 平面圆弧前后换平面（ADR-0361）
                from analysis.cam import arcfit as _AF

                lines.append(_AF.PLANE_G[pl])
                plane, mode = pl, None
            if mv["t"] == "tap":                          # 刚性攻丝 G84：F = 螺距 × 转速（G94）
                f = mv["pitch"] * float(sp["rpm"])
                key = ("tap", mv["z"], mv["r"], mv["pitch"], mv.get("hand"), mv.get("q") or 0)
                if cyc != key:
                    if cyc is not None:
                        lines.append("G80")
                    g = "G74" if mv.get("hand") == "L" else "G84"          # 左旋 G74（ADR-0294）
                    lines += [f"G00 Z{num(mv.get('safe', 5.0))}", f"M29 S{round(sp['rpm'])}",
                              f"G98 {g} X{num(mv['x'])} Y{num(mv['y'])} Z{num(mv['z'])} R{num(mv['r'])}"
                              + (f" Q{num(mv['q'])}" if mv.get("q") else "") + f" F{num(f, 1)}"]      # 啄式攻丝 Q（ADR-0295）
                    cyc, mode, last_f = key, None, f
                else:
                    lines.append(f"X{num(mv['x'])} Y{num(mv['y'])}")
                pos = {"x": mv["x"], "y": mv["y"], "z": mv.get("safe", 5.0)}
                continue
            if mv["t"] == "drill":
                key = (mv["z"], mv["r"], mv.get("q") or 0, mv["f"], bool(mv.get("chip_break")), mv.get("dwell_s") or 0,
                       mv.get("cycle"), mv.get("shift") or 0)
                if cyc != key:
                    if cyc is not None:
                        lines.append("G80")
                    lines.append(f"G00 Z{num(mv.get('safe', 5.0))}")
                    g = drill_g(mv)
                    w = ["G98", g, "X" + num(mv["x"]), "Y" + num(mv["y"]), "Z" + num(mv["z"]), "R" + num(mv["r"])]
                    if g in ("G76", "G87"):               # 精镗、背镗：Q 是刀尖偏移量（不是啄钻深度，ADR-0288、0293）
                        w.append("Q" + num(mv["shift"]))
                    elif mv.get("q") and not mv.get("cycle"):
                        w.append("Q" + num(mv["q"]))
                    if g in ("G82", "G89") or (g == "G87" and (mv.get("dwell_s") or 0) > 0):
                        w.append(f"P{dwell_ms(mv)}")
                    w.append("F" + num(mv["f"], 1))
                    lines.append(" ".join(w))
                    cyc, mode, last_f = key, None, mv["f"]
                else:
                    lines.append(f"X{num(mv['x'])} Y{num(mv['y'])}")
                pos = {"x": mv["x"], "y": mv["y"], "z": mv.get("safe", 5.0)}
                continue
            if cyc is not None:
                lines.append("G80")
                cyc = None
            if mv["t"] == "arc":                          # 圆弧（ADR-0180）：I J 相对写出来的起点
                from analysis.cam import arcfit

                g = "G02" if mv["cw"] else "G03"
                if mv.get("plane", "xy") == "xy":
                    i, j = arcfit.ij(mv, (pos["x"], pos["y"]), num)
                    w = [g, "X" + num(mv["x"]), "Y" + num(mv["y"])]
                    if abs(pos.get("z", mv["z"]) - mv["z"]) > 5e-4:
                        w.append("Z" + num(mv["z"]))
                    w += ["I" + i, "J" + j]
                else:                                     # G18：X Z I K；G19：Y Z J K（ADR-0361）
                    ax2 = sorted(arcfit.PLANE_AXES[mv["plane"]])
                    w = [g] + [a.upper() + num(mv[a]) for a in ax2] + [k + v for k, v in arcfit.ijk(mv, pos, num)]
                if mv.get("f") != last_f:
                    w.append("F" + num(mv["f"], 1))
                    last_f = mv["f"]
                lines.append(" ".join(w))
                mode = g
                pos.update(x=mv["x"], y=mv["y"], z=mv["z"])
                continue
            g = "G00" if mv["t"] == "rapid" else "G01"
            ax = []
            for a in ("x", "y", "z"):
                if a in mv and (a not in pos or abs(pos[a] - mv[a]) > 5e-4):
                    ax.append(a.upper() + num(mv[a]))
                    pos[a] = mv[a]
            if not ax:
                continue
            w = [g] if g != mode else []
            mode = g
            w += comp_words(mv, t)
            w += ax
            if g == "G01" and mv.get("f") != last_f:
                w.append("F" + num(mv["f"], 1))
                last_f = mv["f"]
            lines.append(" ".join(w))
        if cyc is not None:
            lines.append("G80")
        if plane != "xy":                        # 最后一段是 G18 / G19 圆弧：回 G17（ADR-0361）
            lines.append("G17")
        if op.get("hold"):                       # 多工位：下一段同一把刀换工位，不停主轴、不关冷却（ADR-0206）
            if pos.get("z") is None or abs(pos["z"] - safe) > 5e-4:
                lines.append(f"G00 Z{num(safe)}")
        else:
            lines += [f"G00 Z{num(safe)} M09", "M05"]
        if op.get("frame"):
            lines.append("G69")
    lines += ["G91 G28 Z0.0", "G90", "M30", "%"]
    return "\n".join(lines) + "\n"


def comp_words(mv, tool, lathe=False) -> list[str]:
    """磨损模式刀补（ADR-0223）：切入段 G41（顺铣）/ G42 + D（与长度补偿 H 同号），切出段 G40。
    车床（ADR-0227）：刀补号随 T，G41 / G42 不带 D"""
    c = mv.get("comp")
    if c == "off":
        return ["G40"]
    if c in ("left", "right"):
        g = "G41" if c == "left" else "G42"
        return [g] if lathe else [g, f"D{tool.get('offset', tool['n']):02d}"]
    return []


def wear_comp(prog) -> bool:
    """程序里有没有磨损模式刀补的段（ADR-0223）"""
    return any(mv.get("comp") for op in (prog or {}).get("ops") or [] for mv in op.get("moves") or [])


def post(prog, machine):
    return post_lathe(prog, machine) if machine["kind"] in ("lathe", "mill_turn") else post_mill(prog, machine)
