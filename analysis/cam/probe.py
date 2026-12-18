"""测头在线测量（ADR-0245，对标清单 I3）：测量项 → 各家数控系统的测量循环写法、回读、仿真用的动作模型。

纯函数：不联网、不调用 LLM。坐标都是程序坐标（工件坐标，Z0 在零件顶面）；Z 是测针球最低点（刀尖，同球头刀），
海德汉的 Q261 是球心高度（TNC 640 测量循环手册：“Coordinate of the ball tip center”），写的时候加球半径。

测量项（dict）：
- kind：bore 孔、boss 外圆、pocket 槽、web 凸台、surface 单面
- x, y：孔 / 外圆 / 槽 / 凸台的中心；单面是测点（surface X / Y 时 x 或 y 是名义面的坐标）
- z：测量时测针球最低点的高度；surface Z 时是名义面的 Z
- d：孔、外圆名义直径；w：槽、凸台名义宽度；axis：槽、凸台、单面的测量轴 x / y（单面还可以 z）
- sign：单面测量时测针走向（+1 沿轴正向、−1 负向；测 Z 面只能 −1）
- top：外圆、凸台的顶面 Z（从它上面 R 处下去）
- action：set_wcs 改工件零点 / inspect 只测量；tol：只测量的尺寸公差（雷尼绍 H）；wcs：54–59；feed：保护定位进给 mm/min

每个测量项三家都写成同样的“前后动作 + 一个循环行”：
  快移到起点 XY（安全高度）→ 进给下到起点高度 → 测量循环 → 快移回安全高度。
回读时西门子 CYCLE977 / 978、海德汉 TCH PROBE 换成同样的雷尼绍宏行，sim.parse 按 expand 展开，与内部 G 代码逐段比对。
"""

from __future__ import annotations

import math
import re

# 《Renishaw Inspection Plus Programming Manual》（H-2000-6222）第 5–7 章：R 径向让刀缺省 5 mm、Q 超程缺省 XY 10 mm / Z 4 mm
RENISHAW_R_MM = 5.0
RENISHAW_Q_XY_MM = 10.0
# 同手册示例程序 “G65P9810Z10.F3000”：保护定位进给
PROTECTED_FEED_MM_MIN = 3000.0
# 测针球放进孔、槽里至少留的单边间隙（球直径加 2 mm 的一半，ADR-0245 第 2 条“面比球直径 + 2 mm 还矮报错”同一个数）
MIN_GAP_MM = 1.0
KINDS = ("bore", "boss", "pocket", "web", "surface")
ACTIONS = ("set_wcs", "inspect")
FAMILIES = ("fanuc", "siemens", "heidenhain")
P_ON, P_OFF, P_MOVE, P_SURF, P_WEB, P_BORE = 9832, 9833, 9810, 9811, 9812, 9814
MACROS = (P_ON, P_OFF, P_MOVE, P_SURF, P_WEB, P_BORE)
NOTE_ISO_EN = "RENISHAW INSPECTION PLUS MACROS O9810-O9833 REQUIRED, PROBE CALIBRATED"
# 同手册第 3 章 3-3 页、第 7 章 O9811 / O9812 / O9814 的可选输入 W（Print data）：W2. 件号加一、特征号重置，W1. 特征号加一；
# 打印宏 O9730（第 2 章第 4 步“不用打印就删掉 O9730”），输出格式见附录 G（ADR-0265 65d）
W_FIRST, W_NEXT = 2, 1
NOTE_PRINT_EN = "RENISHAW PRINT MACRO O9730 AND PRINT OUTPUT DEVICE REQUIRED"


class ProbeError(ValueError):
    pass


def _f(m, k) -> float:
    try:
        return float(m[k])
    except (KeyError, TypeError, ValueError) as exc:
        raise ProbeError(f"测头测量：{m.get('kind')} 缺 {k}") from exc


def validate(m: dict, r: float) -> None:
    """测量项自身是否成立（r = 测针球半径）"""
    k = m.get("kind")
    if k not in KINDS:
        raise ProbeError(f"测头测量：不认识的测量类型 {k!r}（只有 {' / '.join(KINDS)}）")
    if m.get("action", "set_wcs") not in ACTIONS:
        raise ProbeError(f"测头测量：测完做什么只能是 {' / '.join(ACTIONS)}")
    if m.get("char") is not None and not re.fullmatch(r"[0-9A-Za-z.\-]{1,20}", str(m["char"])):
        raise ProbeError(f"测头测量：气泡号 {m['char']!r} 只能是字母、数字、点、减号（最多 20 个字，要写进程序注释）")
    if m.get("action") == "inspect" and not (float(m.get("tol") or 0) > 0):
        raise ProbeError("测头测量：只测量要给尺寸公差（mm，大于 0）")
    if not 54 <= int(m.get("wcs", 54)) <= 59:
        raise ProbeError("测头测量：工件零点只能是 G54–G59")
    if r <= 0:
        raise ProbeError("测头测量：测针球直径要大于 0")
    for a in ("x", "y", "z"):
        _f(m, a)
    if k in ("bore", "boss"):
        d = _f(m, "d")
        if k == "bore" and d / 2 < r + MIN_GAP_MM:
            raise ProbeError(f"测头测量：孔 Ø{d:g} 放不下 Ø{2 * r:g} 的测针球（单边至少留 {MIN_GAP_MM:g} mm）")
        if d <= 0:
            raise ProbeError("测头测量：直径要大于 0")
    if k in ("pocket", "web"):
        w = _f(m, "w")
        if m.get("axis") not in ("x", "y"):
            raise ProbeError("测头测量：槽、凸台的测量轴只能是 X 或 Y")
        if k == "pocket" and w / 2 < r + MIN_GAP_MM:
            raise ProbeError(f"测头测量：槽宽 {w:g} 放不下 Ø{2 * r:g} 的测针球（单边至少留 {MIN_GAP_MM:g} mm）")
        if w <= 0:
            raise ProbeError("测头测量：宽度要大于 0")
    if k in ("boss", "web") and _f(m, "top") < _f(m, "z") + r:
        raise ProbeError("测头测量：外圆、凸台的测量高度要低于顶面至少一个球半径")
    if k == "surface":
        if m.get("axis") not in ("x", "y", "z"):
            raise ProbeError("测头测量：单面的测量轴只能是 X、Y 或 Z")
        if int(m.get("sign", 0)) not in (1, -1) or (m["axis"] == "z" and int(m["sign"]) != -1):
            raise ProbeError("测头测量：单面的测针走向只能是 +1 / −1，测 Z 面只能向下（−1）")


def start(m: dict, r: float) -> tuple[float, float, float]:
    """测量循环开始前测针所在的点（快移到 XY、进给下到 Z 之后）"""
    k, x, y, z = m["kind"], float(m["x"]), float(m["y"]), float(m["z"])
    if k in ("boss", "web"):
        return x, y, float(m["top"]) + RENISHAW_R_MM
    if k == "surface":
        s, a = int(m["sign"]), m["axis"]
        if a == "z":
            return x, y, z + RENISHAW_R_MM
        back = RENISHAW_R_MM + r
        return (x - s * back, y, z) if a == "x" else (x, y - s * back, z)
    return x, y, z


def _act(m: dict, num) -> str:
    return f"S{int(m.get('wcs', 54)) - 53}" if m.get("action", "set_wcs") == "set_wcs" else f"H{num(float(m['tol']))}"


def iso_cycle(m: dict, num) -> str:
    """雷尼绍 Inspection Plus 测量宏一行（手册第 5–7 章的写法；Q、R 用宏的缺省值，不写）"""
    k, act = m["kind"], _act(m, num)
    if k == "bore":
        return f"G65 P{P_BORE} D{num(float(m['d']))} {act}" + _w(m)
    if k == "boss":
        return f"G65 P{P_BORE} D{num(float(m['d']))} Z{num(float(m['z']))} {act}" + _w(m)
    if k == "pocket":
        return f"G65 P{P_WEB} {m['axis'].upper()}{num(float(m['w']))} {act}" + _w(m)
    if k == "web":
        return f"G65 P{P_WEB} {m['axis'].upper()}{num(float(m['w']))} Z{num(float(m['z']))} {act}" + _w(m)
    a = m["axis"]
    return f"G65 P{P_SURF} {a.upper()}{num(float(m[a]))} {act}" + _w(m)


def _w(m: dict) -> str:
    """打印测量结果（ADR-0265 65d）：只测量、写了气泡号的测量项带 W；W2. 是这一件的第一个特征"""
    return f" W{int(m['print_w'])}." if m.get("print_w") in (W_FIRST, W_NEXT) else ""


def printed(m: dict) -> bool:
    """这个测量项的结果要打印出来回传质量（只测量、写了气泡号）"""
    return m.get("action") == "inspect" and bool(str(m.get("char") or "").strip())


def mark_prints(ops: list[dict]) -> list[dict]:
    """给一个程序里要打印的测量项编 W：第一个 W2.（新的一件），其余 W1.。返回新的工序列表，不改原来的。
    打印出来的特征号 = 程序里要打印的测量项的顺序（1、2、3…），读回时按它对气泡号"""
    first, out = True, []
    for op in ops:
        if not op.get("probe"):
            out.append(op)
            continue
        items = []
        for m in op["probe"]:
            if printed(m):
                m = {**m, "print_w": W_FIRST if first else W_NEXT}
                first = False
            items.append(m)
        out.append({**op, "probe": items})
    return out


def print_order(ops: list[dict]) -> list[dict]:
    """要打印的测量项，按打印出来的特征号排（第 1 个是特征 1）"""
    return [m for op in ops if op.get("probe") for m in op["probe"] if printed(m)]


def lines(m: dict, r: float, safe: float, fam: str, num, fnum, h=None) -> list[str]:
    """一个测量项的全部程序行（不含换刀、测头开关）：快移到起点 XY → 进给下到起点高度 → 测量循环 → 快移回安全高度。
    fam：fanuc（雷尼绍宏）/ siemens / heidenhain；num、fnum：后处理的坐标、进给格式；h：海德汉正号"""
    validate(m, r)
    sx, sy, sz = start(m, r)
    f = float(m.get("feed") or PROTECTED_FEED_MM_MIN)
    if fam == "fanuc":
        tag = [f"(CHAR {m['char']})"] if m.get("print_w") else []      # 打印的特征对哪个气泡号：写在测量宏前（ADR-0265 65d）
        return [f"G00 X{num(sx)} Y{num(sy)}", f"G65 P{P_MOVE} Z{num(sz)} F{fnum(f, 1)}", *tag, iso_cycle(m, num), f"G00 Z{num(safe)}"]
    if fam == "siemens":
        return [f"G0 X{num(sx)} Y{num(sy)}", f"G1 Z{num(sz)} F{fnum(f, 1)}", sie_cycle(m, r, num), f"G0 Z{num(safe)}"]
    if fam == "heidenhain":
        if m.get("action") == "inspect":
            raise ProbeError("海德汉只测量（TCH PROBE 421、422 等）的参数还没按手册核对，不出程序（ADR-0245 第 3 条）")
        return [f"L X{h(num(sx))} Y{h(num(sy))} R0 FMAX", f"L Z{h(num(sz))} R0 F{fnum(f, 1)}",
                *kl_cycle(m, r, safe, num, h), f"L Z{h(num(safe))} R0 FMAX"]
    raise ProbeError(f"{fam} 系统的测头循环还没做（ADR-0245 第 4 条）：有测头工序的程序不出")


# ---------------------------------------------------------------- 西门子
# 《SINUMERIK 840D sl / 828D Measuring cycles Programming Manual》§4.1.5 CYCLE978、§4.1.7 CYCLE977 的参数顺序：
# CYCLE978(S_MVAR, S_KNUM, S_KNUM1, S_PRNUM, S_SETV, S_FA, S_TSA, S_MA, S_MD, …)
# CYCLE977(S_MVAR, S_KNUM, S_KNUM1, S_PRNUM, S_SETV, S_SETV0, S_SETV1, S_FA, S_TSA, S_STA1, S_ID, S_SZA, S_SZO, S_MA, …)
# S_MVAR 个位 1 孔 2 外圆 3 槽 4 凸台（CYCLE978 个位 0 = 面），百位 1 改工件零点、0 只测量；S_KNUM 1 = G54（第 1 个可设定零点），
# 0 = 不改；S_KNUM1 0 = 不改刀补；S_PRNUM = 第 1 组测头数据（1–12）；S_MA 1 / 2 / 3 = X / Y / Z；S_MD 1 正向、2 负向。
# S_FA（测量行程）取雷尼绍的 XY 超程缺省 10 mm，S_TSA（安全范围）取雷尼绍让刀缺省 5 mm；后面的参数留空用循环缺省。
SIE_FA_MM, SIE_TSA_MM, SIE_PRNUM = RENISHAW_Q_XY_MM, RENISHAW_R_MM, 1
_SIE_UNIT = {"bore": 1, "boss": 2, "pocket": 3, "web": 4}


def _sie_mvar_knum(m) -> tuple[int, int]:
    setw = m.get("action", "set_wcs") == "set_wcs"
    return (100 if setw else 0), (int(m.get("wcs", 54)) - 53 if setw else 0)


def sie_cycle(m: dict, r: float, num) -> str:
    hundreds, knum = _sie_mvar_knum(m)
    k = m["kind"]
    if k == "surface":
        a = m["axis"]
        ma = "xyz".index(a) + 1
        md = 1 if int(m["sign"]) > 0 else 2
        return f"CYCLE978({hundreds},{knum},0,{SIE_PRNUM},{num(float(m[a]))},{num(SIE_FA_MM)},{num(SIE_TSA_MM)},{ma},{md})"
    mvar = hundreds + _SIE_UNIT[k]
    setv = float(m["d"]) if k in ("bore", "boss") else float(m["w"])
    sid = float(m["z"]) - start(m, r)[2] if k in ("boss", "web") else 0.0    # 外圆、凸台：从起点下降到测量高度的增量（负）
    ma = ("xy".index(m["axis"]) + 1) if k in ("pocket", "web") else 0
    return (f"CYCLE977({mvar},{knum},0,{SIE_PRNUM},{num(setv)},0,0,{num(SIE_FA_MM)},{num(SIE_TSA_MM)},0,{num(sid)},0,0,{ma})")


_SIE_RE = re.compile(r"CYCLE97([78])\(([^)]*)\)")


def sie_to_iso(line: str, pos, num) -> str | None:
    """回读：问渠写的 CYCLE977 / 978 → 同样的雷尼绍宏行（pos = 循环前测针所在点）。不是问渠的写法返回 None（别人的写法不猜）"""
    mm = _SIE_RE.fullmatch(line.strip())
    if not mm:
        return None
    a = [s.strip() for s in mm.group(2).split(",")]

    def v(i, default=None):
        try:
            return float(a[i]) if a[i] != "" else default
        except (IndexError, ValueError):
            return default

    mvar, knum = int(v(0, -1)), int(v(1, 0))
    if mvar // 100 % 10 not in (0, 1) or v(2) != 0 or v(3) != SIE_PRNUM:
        return None
    setw = mvar // 100 % 10 == 1
    if setw and not 1 <= knum <= 6:
        return None
    act = f"S{knum}" if setw else ""               # 只测量：公差不在循环里（结果在 _OVR），回读不带 H（动作与 S / H 无关）
    if mm.group(1) == "8":
        if len(a) != 9 or mvar % 100 != 0 or v(5) != SIE_FA_MM or v(6) != SIE_TSA_MM:
            return None
        ma, md = int(v(7, 0)), int(v(8, 0))
        if ma not in (1, 2, 3) or md not in (1, 2):
            return None
        word = f"{'XYZ'[ma - 1]}{num(v(4))}"
        return f"G65 P{P_SURF} {word} {act}".rstrip()
    if len(a) != 14 or mvar % 100 not in (1, 2, 3, 4) or v(7) != SIE_FA_MM or v(8) != SIE_TSA_MM:
        return None
    unit, setv, sid, ma = mvar % 100, v(4), v(10, 0.0), int(v(13, 0))
    if unit == 1:
        out = f"G65 P{P_BORE} D{num(setv)} {act}"
    elif unit == 2:
        out = f"G65 P{P_BORE} D{num(setv)} Z{num(pos[2] + sid)} {act}"
    elif ma not in (1, 2):
        return None
    else:
        ax = "XY"[ma - 1]
        out = f"G65 P{P_WEB} {ax}{num(setv)} {act}" if unit == 3 else f"G65 P{P_WEB} {ax}{num(setv)} Z{num(pos[2] + sid)} {act}"
    return out.rstrip()


# ---------------------------------------------------------------- 海德汉
# 《TNC 640 测量循环用户手册》（1303409-20）示例程序段的参数顺序：412 / 413（内圆 / 外圆找正）、408 / 409（槽 / 凸台中心）、
# 419（单轴）、417（刀轴方向）。Q305 = 预设点表行号（同 ADR-0206 CYCL DEF 247：工位 n = 第 n 行），Q303 = 1 写入，
# Q331 / Q332 / Q405 / Q333 = 测到的位置设成名义坐标；Q381 = 0 不另测刀轴方向；Q423 = 4 点、Q247 = 90° 步距；
# Q301：孔、槽 0（测点之间在测量高度走，同问渠的动作模型），外圆、凸台 1（回安全高度再下）；Q320 = 0（用测头表的安全距离）；
# Q261 = 测量高度的球心坐标 = 刀尖 Z + 球半径。
def kl_cycle(m: dict, r: float, safe: float, num, h) -> list[str]:
    k, row = m["kind"], int(m.get("wcs", 54)) - 53
    x, y, zc = float(m["x"]), float(m["y"]), float(m["z"]) + r

    def blk(title, qs):
        out = [f"TCH PROBE {title} ~"]
        for j, (n, val, d) in enumerate(qs):
            out.append(f"  Q{n}={val} ;{d}" + (" ~" if j < len(qs) - 1 else ""))
        return out

    tail = [("381", "0", "PROBE IN TS AXIS"), ("382", "+0", "1ST CO. FOR TS AXIS"), ("383", "+0", "2ND CO. FOR TS AXIS"),
            ("384", "+0", "3RD CO. FOR TS AXIS"), ("333", "+0", "PRESET")]
    if k in ("bore", "boss"):
        qs = [("321", h(num(x)), "CENTER IN 1ST AXIS"), ("322", h(num(y)), "CENTER IN 2ND AXIS"),
              ("262", num(float(m["d"])), "NOMINAL DIAMETER"), ("325", "+0", "STARTING ANGLE"), ("247", "+90", "STEPPING ANGLE"),
              ("261", h(num(zc)), "MEASURING HEIGHT"), ("320", "0", "SET-UP CLEARANCE"), ("260", h(num(safe)), "CLEARANCE HEIGHT"),
              ("301", "0" if k == "bore" else "1", "MOVE TO CLEARANCE"), ("305", str(row), "NUMBER IN TABLE"),
              ("331", h(num(x)), "PRESET"), ("332", h(num(y)), "PRESET"), ("303", "+1", "MEAS. VALUE TRANSFER"), *tail,
              ("423", "4", "NO. OF PROBE POINTS"), ("365", "1", "TYPE OF TRAVERSE")]
        return blk("412 PRESET INSIDE CIRCLE" if k == "bore" else "413 PRESET OUTS. CIRCLE", qs)
    if k in ("pocket", "web"):
        ax = m["axis"]
        qs = [("321", h(num(x)), "CENTER IN 1ST AXIS"), ("322", h(num(y)), "CENTER IN 2ND AXIS"),
              ("311", num(float(m["w"])), "SLOT WIDTH" if k == "pocket" else "RIDGE WIDTH"), ("272", str("xy".index(ax) + 1), "MEASURING AXIS"),
              ("261", h(num(zc)), "MEASURING HEIGHT"), ("320", "0", "SET-UP CLEARANCE"), ("260", h(num(safe)), "CLEARANCE HEIGHT")]
        if k == "pocket":                            # 409 没有 Q301（手册示例）
            qs.append(("301", "0", "MOVE TO CLEARANCE"))
        qs += [("305", str(row), "NUMBER IN TABLE"), ("405", h(num(x if ax == "x" else y)), "PRESET"),
               ("303", "+1", "MEAS. VALUE TRANSFER"), *tail]
        return blk("408 SLOT CENTER PRESET" if k == "pocket" else "409 RIDGE CENTER PRESET", qs)
    a = m["axis"]
    if a == "z":
        qs = [("263", h(num(x)), "1ST POINT 1ST AXIS"), ("264", h(num(y)), "1ST POINT 2ND AXIS"),
              ("294", h(num(float(m["z"]))), "1ST POINT 3RD AXIS"), ("320", "0", "SET-UP CLEARANCE"), ("260", h(num(safe)), "CLEARANCE HEIGHT"),
              ("305", str(row), "NUMBER IN TABLE"), ("333", h(num(float(m["z"]))), "PRESET"), ("303", "+1", "MEAS. VALUE TRANSFER")]
        return blk("417 PRESET IN TS AXIS", qs)
    qs = [("263", h(num(x)), "1ST POINT 1ST AXIS"), ("264", h(num(y)), "1ST POINT 2ND AXIS"),
          ("261", h(num(zc)), "MEASURING HEIGHT"), ("320", "0", "SET-UP CLEARANCE"), ("260", h(num(safe)), "CLEARANCE HEIGHT"),
          ("272", str("xy".index(a) + 1), "MEASURING AXIS"), ("267", "+1" if int(m["sign"]) > 0 else "-1", "TRAVERSE DIRECTION"),
          ("305", str(row), "NUMBER IN TABLE"), ("333", h(num(float(m[a]))), "PRESET"), ("303", "+1", "MEAS. VALUE TRANSFER")]
    return blk("419 PRESET IN ONE AXIS", qs)


def kl_to_iso(title: str, q: dict, r: float, num) -> str:
    """回读：问渠写的 TCH PROBE 块（q = {Q 号: 值}）→ 同样的雷尼绍宏行。参数不是问渠的写法就报错（别人的写法不猜）"""
    n = title.split()[0] if title else ""

    def need(*ks):
        miss = [k for k in ks if k not in q]
        if miss:
            raise ProbeError(f"TCH PROBE {n} 缺 Q{', Q'.join(miss)}")

    need("305", "303")
    row = int(q["305"])
    if q["303"] != 1 or not 1 <= row <= 6:
        raise ProbeError(f"TCH PROBE {n}：回读只认 Q303 = 1、Q305 = 1–6（对应 G54–G59）")
    act = f"S{row}"
    if n in ("412", "413"):
        need("262", "261", "381", "423")
        if q["381"] != 0 or q["423"] != 4:
            raise ProbeError(f"TCH PROBE {n}：回读只认 Q381 = 0、Q423 = 4")
        d = num(q["262"])
        return f"G65 P{P_BORE} D{d} {act}" if n == "412" else f"G65 P{P_BORE} D{d} Z{num(q['261'] - r)} {act}"
    if n in ("408", "409"):
        need("311", "272", "261", "381")
        if q["381"] != 0 or q["272"] not in (1, 2):
            raise ProbeError(f"TCH PROBE {n}：回读只认 Q381 = 0、Q272 = 1 / 2")
        ax = "XY"[int(q["272"]) - 1]
        w = num(q["311"])
        return f"G65 P{P_WEB} {ax}{w} {act}" if n == "408" else f"G65 P{P_WEB} {ax}{w} Z{num(q['261'] - r)} {act}"
    if n == "419":
        need("263", "264", "272", "267", "333")
        a = int(q["272"])
        if a not in (1, 2):
            raise ProbeError("TCH PROBE 419：回读只认 Q272 = 1 / 2")
        return f"G65 P{P_SURF} {'XY'[a - 1]}{num(q['333'])} {act}"
    if n == "417":
        need("294", "333")
        return f"G65 P{P_SURF} Z{num(q['333'])} {act}"
    raise ProbeError(f"TCH PROBE {n} 回读不认（问渠只写 408、409、412、413、417、419）")


# ---------------------------------------------------------------- 仿真动作模型
def expand(p: int, w: dict, pos, r: float | None) -> list[tuple[tuple[float, float, float], bool]]:
    """雷尼绍宏 → 测针走过的点 [(点, 是否碰面)]，从 pos（宏开始时的刀尖位置）出发。
    r = None（球径没给）：测量动作不展开（只展开保护定位）。动作模型见模块说明与 ADR-0245 第 5 条"""
    x0, y0, z0 = (float(v) for v in pos)
    if p in (P_ON, P_OFF):
        return []
    if p == P_MOVE:
        return [((w.get("X", x0), w.get("Y", y0), w.get("Z", z0)), False)]
    if r is None:
        return []
    out: list = []
    if p == P_SURF:
        ks = [k for k in "XYZ" if k in w]
        if len(ks) != 1:
            raise ProbeError("G65 P9811 要写且只写 X、Y、Z 中的一个")
        k = ks[0]
        i = "XYZ".index(k)
        cur = [x0, y0, z0]
        tgt = list(cur)
        if k == "Z":
            tgt[2] = w["Z"]
        else:
            s = 1.0 if w[k] > cur[i] else -1.0
            tgt[i] = w[k] - s * r
        return [(tuple(tgt), True), ((x0, y0, z0), False)]
    if p == P_BORE:
        if "D" not in w:
            raise ProbeError("G65 P9814 要写 D（名义直径）")
        dirs = [(1, 0), (-1, 0), (0, 1), (0, -1)]
        half = w["D"] / 2
        if "Z" not in w:                             # 孔
            rr = half - r
            if rr <= 0:
                raise ProbeError("G65 P9814：孔比测针球还小")
            for dx, dy in dirs:
                out += [((x0 + dx * rr, y0 + dy * rr, z0), True), ((x0, y0, z0), False)]
            return out
        return _outside(x0, y0, z0, w["Z"], half, r, dirs)
    if p == P_WEB:
        ks = [k for k in "XY" if k in w]
        if len(ks) != 1:
            raise ProbeError("G65 P9812 要写且只写 X、Y 中的一个（宽度）")
        k = ks[0]
        dirs = [(1, 0), (-1, 0)] if k == "X" else [(0, 1), (0, -1)]
        half = w[k] / 2
        if "Z" not in w:                             # 槽
            rr = half - r
            if rr <= 0:
                raise ProbeError("G65 P9812：槽比测针球还窄")
            for dx, dy in dirs:
                out += [((x0 + dx * rr, y0 + dy * rr, z0), True), ((x0, y0, z0), False)]
            return out
        return _outside(x0, y0, z0, w["Z"], half, r, dirs)
    raise ProbeError(f"G65 P{p}：问渠只认雷尼绍 Inspection Plus 的 9810、9811、9812、9814、9832、9833")


def _outside(x0, y0, z0, zm, half, r, dirs):
    """外圆、凸台：在 z0 从中心走到面外 R + 球半径，下到测量高度，向内走到碰面，退出，升回"""
    out, far, touch = [], half + RENISHAW_R_MM + r, half + r
    for dx, dy in dirs:
        o = (x0 + dx * far, y0 + dy * far)
        out += [((o[0], o[1], z0), False), ((o[0], o[1], zm), False), ((x0 + dx * touch, y0 + dy * touch, zm), True),
                ((o[0], o[1], zm), False), ((o[0], o[1], z0), False)]
    out.append(((x0, y0, z0), False))
    return out


def touch_trim(a, b, h: float):
    """碰面那一段在仿真里停在碰面前 h（一个网格），免得网格误差报碰"""
    d = [b[i] - a[i] for i in range(3)]
    L = math.sqrt(sum(v * v for v in d))
    if L <= h:
        return tuple(a)
    k = (L - h) / L
    return tuple(a[i] + d[i] * k for i in range(3))


# ---------------------------------------------------------------- 整道工序
def op_body(op: dict, fam: str, num, fnum, h=None) -> list[str]:
    """测头工序换刀、选工件零点之后的程序行：到第一个测量起点上方（长度补偿）、测头开、各测量项、测头关。
    不开主轴、不开冷却；工序结束测头停在安全高度"""
    t = op["tool"]
    r = float(t["d"]) / 2
    safe = float(op.get("safe", 50.0))
    ms = [{**m, "wcs": int(op.get("wcs", 54))} for m in op["probe"]]
    if not ms:
        raise ProbeError("测头工序没有测量项")
    sx, sy, _ = start(ms[0], r)
    body = []
    for m in ms:
        body += lines(m, r, safe, fam, num, fnum, h)
    if fam == "fanuc":
        return [f"G00 X{num(sx)} Y{num(sy)}", f"G43 Z{num(safe)} H{int(t.get('offset', t['n'])):02d}", f"G65 P{P_ON}",
                *body[1:], f"G65 P{P_OFF}"]
    if fam == "siemens":
        return [f"G0 X{num(sx)} Y{num(sy)}", f"G0 Z{num(safe)}", *body[1:]]
    return [f"L X{h(num(sx))} Y{h(num(sy))} R0 FMAX", f"L Z{h(num(safe))} R0 FMAX", *body[1:]]
