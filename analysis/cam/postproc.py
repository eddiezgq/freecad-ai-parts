"""问渠CAM 后处理（ADR-0104 第 2、4 节；C1：FANUC 车 / 铣、西门子车 / 铣、广州数控车）。

输入是刀路的中间格式（`paths.py` 的动作表：工序 ops，每道工序 tool、spindle、moves），按数控系统写成程序。
安全底线（ADR-0104 第 4 节，写死在这里）：
1. 没有整机仿真结果、或整机仿真不通过，`render` 拒绝输出（ReleaseError）。
2. 程序头写：机床、后处理名称与版本、仿真指纹、仿真结论，以及“首件须空运行、单段试切确认”。
3. 没在实机上验证过的后处理（`POSTS[...]["verified"]` 为 False，现在全部是），程序头写“未经实机验证”，结果里 verified = False，界面标黄。

注释：FANUC、广数的注释只用英文 ASCII（不少系统遇到中文报警或乱码）；西门子用中文。
钻孔一律展开成 G00 / G01（不用各家不同的钻孔循环），啄钻每次退到 R 平面。
广数：恒线速限速各型号做法不同（参数或 G50 S），未经实机核实前一律用 G97 恒转速，按本道工序最大直径算转速（偏慢、安全）。
"""

from __future__ import annotations

import contextvars
import functools
import hashlib
import itertools
import json
import math
import re
import subprocess
from pathlib import Path

from analysis.cam import arcfit as _arcfit
from analysis.cam import fagor, klartext, okuma, postcfg
from analysis.cam import num as numcnc
from analysis.cam import paths as _P
from analysis.cam import post as _post
from analysis.cam import probe as _PR
from analysis.cam.post import drill_g as _drill_g
from analysis.cam.post import dwell_ms as _dwell_ms
from analysis.cam.post import num as _num
from analysis.cam.sim import G73_RETRACT_MM

# 按后处理配置的小数位、注释写法（ADR-0106 Q5a）：render 时设，写法函数里读
_FMT_DEFAULT = {"coord": 3, "feed": None, "utf8": False, "sie_en": False, "turn_cycles": True, "drill_cycles": False}
_FMT: contextvars.ContextVar = contextvars.ContextVar("fmt", default=None)


def _fmt() -> dict:
    return _FMT.get() or _FMT_DEFAULT


def num(v, nd=None):
    """坐标按配置的小数位（缺省 3）；明确给了位数的（螺距等）照给的"""
    return _num(v, _fmt()["coord"] if nd is None else nd)


def fnum(v, nd):
    """进给：配置给了进给小数位就用配置的，否则用写法里的缺省（车 3 位、铣 1 位）"""
    f = _fmt()["feed"]
    if f is None:
        return _num(v, nd)
    # 车削每转进给（缺省 3 位）不按铣削的进给小数位截：1 位时 0.05 mm/r 会写成 F0.1（书稿 28 章③）
    return _num(v, max(f, nd) if nd >= 3 else f)

VERSION = "c1.1"
FIRST_PART_CN = "首件须空运行、单段试切确认"
FIRST_PART_EN = "FIRST PART: DRY RUN AND SINGLE BLOCK REQUIRED"


class ReleaseError(ValueError):
    """不满足安全底线，不输出程序"""


def _ascii(text: str) -> str:
    s = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in str(text))
    return " ".join(s.replace("(", "[").replace(")", "]").replace("%", " pct").split())


def _paren(text: str) -> str:
    if _fmt()["utf8"]:                       # 配置要中文注释（ISO 家族）：只去掉括号和 %
        t = " ".join(str(text).replace("(", "[").replace(")", "]").replace("（", "[").replace("）", "]").replace("%", " pct").split())
    else:
        t = _ascii(text)
    return f"({t})" if t else ""


def _semi(text: str) -> str:
    if _fmt()["sie_en"]:                     # 英文注释（ADR-0381）：只留 ASCII；留不下字的是一个分号，出程序前去掉
        return f"; {_ascii(text)}".rstrip()
    return "; " + str(text).replace("\n", " ")


def _sie_head(prog, items) -> list[str]:
    """西门子程序头：中文（缺省），或英文（配置“注释”不是 utf8，ADR-0381；英文的说法与 FANUC 一样）"""
    if _fmt()["sie_en"]:
        return [_semi(f"PROGRAM {prog.get('number', 1)} {prog.get('title_en') or 'WENQUEST CAM'}"),
                *[_semi(f"{en} {v}" if en else v) for en, _cn, v in items]]
    return [_semi(f"程序 {prog.get('number', 1)} {prog.get('title', '')}"),
            *[_semi(f"{cn}：{v}" if cn else (FIRST_PART_CN if v == FIRST_PART_EN else
                                             "后处理未经实机验证" if v.startswith("POST NOT") else "示例机床，参数虚构")) for _en, cn, v in items]]


def _sie_op(k: int, op, station: str = "") -> str:
    """西门子的工序注释；英文的写法与 FANUC 一样：OP1 T03 D10"""
    if _fmt()["sie_en"]:
        t = op["tool"]
        return _semi(f"OP{k} T{t['n']:02d}" + (" PROBE" if op.get("probe") else "") + (f" D{num(t['d'])}" if t.get("d") else "") + station)
    return _semi(f"工序 {k}：{op.get('title', '')}{station}")


def canonical_text(text: str) -> str:
    """程序的规范文本（ADR-0163 第 5 节）：换行统一为 \\n，去行尾空白，去文件末尾空行后补一个 \\n"""
    lines = [ln.rstrip() for ln in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) + "\n"


def program_sha256(text: str) -> str:
    """程序身份：规范文本（UTF-8）的 SHA-256。仿真指纹答的是“仿真查过什么”，不是程序身份"""
    return hashlib.sha256(canonical_text(text).encode("utf-8")).hexdigest()


@functools.lru_cache(maxsize=1)
def cam_version() -> str:
    """问渠CAM 版本（ADR-0163 第 5 节）：安装包里按打包时写进 BUNDLE.json 的提交号；源码运行时取 git 提交号，有未提交改动注明"""
    root = Path(__file__).resolve().parents[2]
    try:
        c = json.loads((root / "BUNDLE.json").read_text(encoding="utf-8")).get("commit")
        if c:
            return str(c)
    except (OSError, ValueError):
        pass
    try:
        rev = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                             timeout=10, check=False).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                               text=True, timeout=10, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return (rev or "unknown") + (" MODIFIED" if rev and dirty else "")


def _deviations(prog, machine, post) -> list[tuple[str, str]]:
    """后处理配置有意不照中间格式写的地方（书 28-⑥）：[(英文, 中文)]。冷却不编程（发格、三菱等的缺省）、广数恒线速换恒转速"""
    try:
        cfg = postcfg.resolved(post.get("cfg") or {})
    except postcfg.PostConfigError:
        return []
    out = []
    if cfg.get("coolant") == "off":
        out.append(("COOLANT NOT PROGRAMMED - SET BY OPERATOR", "程序里不写冷却，由操作者开"))
    lathe = machine.get("kind") in ("lathe", "mill_turn")
    if lathe and cfg.get("family") == "gsk" and any((op.get("spindle") or {}).get("css") and not any(mv.get("t") == "thread" for mv in op.get("moves") or [])
                                                    for op in prog.get("ops") or []):
        out.append(("CSS REPLACED BY G97 AT MAX DIAMETER OF EACH OP", "恒线速改恒转速，按每道工序最大直径算"))
    return out


def wear_d_numbers(prog) -> list[int]:
    """磨损模式刀补用到的 D 号（与长度补偿 H 同号，ADR-0223）"""
    return sorted({int(op["tool"].get("offset", op["tool"]["n"])) for op in (prog or {}).get("ops") or []
                   if any(mv.get("comp") for mv in op.get("moves") or [])})


def _wear_tools(prog) -> list[dict]:
    """有磨损模式刀补的工序用的刀（按刀号去重）"""
    out = {}
    for op in (prog or {}).get("ops") or []:
        if any(mv.get("comp") for mv in op.get("moves") or []):
            out.setdefault(int(op["tool"]["n"]), op["tool"])
    return [out[k] for k in sorted(out)]


def _lathe_wear_items(prog, fam) -> list[tuple[str, str, str]]:
    """程序头（车床，ADR-0227）：刀补号的刀尖 R 只放磨损；假想刀尖方位外圆 3（G42）、内孔 2（G41），FANUC 编号"""
    tips: dict = {}
    for op in (prog or {}).get("ops") or []:
        for mv in op.get("moves") or []:
            if mv.get("comp") in ("left", "right"):
                tips.setdefault((int(op["tool"]["n"]), int(op["tool"].get("offset", op["tool"]["n"]))), 2 if mv["comp"] == "left" else 3)
    if not tips:
        return []
    if fam in ("siemens", "fagor"):                 # 刀沿 D1 随 T（西门子 §10.8 刀沿位置、发格 §13.1.1 位置码）
        items = " ".join(f"T{n} D1 TIP{tip}" for (n, _o), tip in sorted(tips.items()))
    elif fam == "num":                              # NUM 刀补号 D = 刀号，刀具表有刀尖方位 C
        items = " ".join(f"T{n} D{n} TIP{tip}" for (n, _o), tip in sorted(tips.items()))
    elif fam == "okuma":                            # T 码 6 位：刀尖半径补偿号、刀号、刀补号（P-46、P-60）
        items = " ".join(f"T{o:02d}{n:02d}{o:02d} TIP{tip}" for (n, o), tip in sorted(tips.items()))
    else:
        items = " ".join(f"T{n:02d}{o:02d} TIP{tip}" for (n, o), tip in sorted(tips.items()))
    return [("NOSE R WEAR COMP - NOSE R WEAR ONLY, GEOMETRY R 0, TIP 3 OD / 2 ID (X+ UP)",
             "刀尖圆弧磨损模式补偿：刀尖 R 几何填 0、只放磨损；假想刀尖方位外圆 3、内孔 2（X+ 朝上看）", items)]


def _wear_items(prog, post, lathe=False) -> list[tuple[str, str, str]]:
    """程序头：磨损模式刀补的 D 号怎么填（ADR-0223；西门子、海德汉、NUM、发格 ADR-0224；车床 ADR-0227）"""
    try:
        fam = postcfg.resolved(post.get("cfg") or {}).get("family")
    except postcfg.PostConfigError:
        fam = None
    if lathe:
        return _lathe_wear_items(prog, fam)
    tools = _wear_tools(prog)
    if not tools:
        return []
    if fam == "heidenhain":                         # 补偿值 = R + DR表 + DR程序（TNC 640 手册 139 页）：TOOL CALL 写 DR−名义半径
        return [("WEAR COMP - TOOL CALL DR CANCELS NOMINAL R, TOOL TABLE R = TOOL RADIUS, WEAR IN TABLE DR",
                 "磨损模式刀补：TOOL CALL 的 DR 抵掉名义半径，刀具表 R 填刀具半径，磨损填刀具表 DR",
                 " ".join(f"T{t['n']} R{num(float(t['d']) / 2)}" for t in tools))]
    if fam in ("siemens", "fagor"):                 # 刀沿 D1 随 T（西门子 §10.1、发格 §6.13）
        return [("WEAR COMP - D WEAR ONLY, GEOMETRY RADIUS 0", "磨损模式刀补：D 号只放磨损，几何半径填 0",
                 " ".join(f"T{t['n']} D1" for t in tools))]
    return [("WEAR COMP - D WEAR ONLY, GEOMETRY RADIUS 0", "磨损模式刀补：D 号只放磨损，几何半径填 0",
             " ".join(f"D{d:02d}" for d in wear_d_numbers(prog)))]


def _header_items(prog, machine, sim_res, post):
    m = machine.get("model") or machine
    lathe = "lathe" in (m.get("kind"), machine.get("kind")) or "mill_turn" in (m.get("kind"), machine.get("kind"))
    items = [("MACHINE", "机床", f"{m['id']} {m['name']}"),
             ("POST", "后处理", f"{post['name']} {VERSION}"),
             ("WENQUEST CAM", "问渠CAM 版本", cam_version()),
             ("SIM FINGERPRINT", "整机仿真指纹", sim_res["fingerprint"]),
             ("SIM RESULT", "整机仿真结论", {"pass": "PASS", "unknown": "PASS WITH UNKNOWN ITEMS"}[sim_res["status"]]),
             ("", "", FIRST_PART_EN)]
    acked = prog.get("ack_unknowns") or []          # 人逐条确认过的未知项（P0-3）：“编号 原文”；只认 ASCII 的注释里留下编号
    for i, t in enumerate(acked, 1):
        items.append(("CONFIRMED UNKNOWN", "已确认的未知项", f"{i}/{len(acked)} {t}"))
    for m in prog.get("measured_tools") or []:      # 按实测刀径出程序（ADR-0162 T9）：刀号、实测与名义
        items.append(("MEASURED DIAMETER", "按实测刀径出程序",
                      f"T{m['t']} D{m['d_mm']:g} (NOMINAL D{m['nominal_mm']:g}) {m.get('date') or ''}".rstrip()))
    items += _wear_items(prog, post, lathe=lathe)
    for c in (post.get("cfg") or {}).get("checks") or []:      # 实机之前核对到哪一级（ADR-0124）
        items.append(("CHECKED", "已核对", f"{c['level']} {c['tool']} {c['date']}"))
    for en, cn in _deviations(prog, machine, post):  # 配置里有意的偏离（书 28-⑥）：程序头逐项写明，免得在机床前当成漏写
        items.append(("DEVIATION", "有意偏离", f"{en} / {cn}" if cn else en))
    try:
        fam = postcfg.resolved(post.get("cfg") or {}).get("family")
    except postcfg.PostConfigError:
        fam = None
    for en, cn in _tilt_notes(prog, machine, fam):      # 倾斜面挑解（ADR-0161 D1）
        items.append(("TILT", "倾斜面挑解", f"{en} / {cn}"))
    if any(op.get("probe") for op in prog.get("ops") or []):     # 测头测量（ADR-0245）：要装测头、宏程序或测量循环，测头已标定
        items.append(("PROBE", "测头", _PR.NOTE_ISO_EN if fam not in ("siemens", "heidenhain") else
                      "CONTROL MEASURING CYCLES REQUIRED, PROBE CALIBRATED"))
        if fam not in ("siemens", "heidenhain") and _PR.print_order(prog.get("ops") or []):   # 打印测量结果回传质量（ADR-0265 65d）
            items.append(("PRINT", "测量结果打印", _PR.NOTE_PRINT_EN))
    if not post["verified"]:
        items.append(("", "", "POST NOT VERIFIED ON A REAL MACHINE"))
    if machine.get("example") or m.get("example"):
        items.append(("", "", "EXAMPLE MACHINE - FICTIONAL DATA"))
    return items


def _op_dmax(op):
    xs = [mv["x"] for mv in op["moves"] if mv.get("t") in ("feed", "thread", "arc") and "x" in mv]
    return max(xs) if xs else 0.0


def _lathe_moves(op):
    return [mv for mv in op["moves"] if mv["t"] in ("rapid", "feed", "thread")]


# ---------------------------------------------------------------- 车
def _lathe(prog, machine, sim_res, post, dialect):
    m = machine.get("model") or machine
    home = machine.get("home") or m.get("lathe_home_mm")
    if not home:
        raise ReleaseError("机床文件没写车床换刀点 lathe_home_mm")
    hx, hz = home
    max_rpm = float(machine["max_rpm"])
    L: list[str] = []
    sie = dialect == "siemens"
    use_cycles = bool(prog.get("cycles")) and dialect in ("fanuc", "gsk", "siemens") and _fmt()["turn_cycles"]   # 西门子只出 CYCLE95（ADR-0190）
    c95: dict = {}                                    # 西门子 CYCLE95 的轮廓段：轮廓 → 标号序号
    g71_blocks: dict = {}
    nblock = [100]
    if sie:
        L += _sie_head(prog, _header_items(prog, machine, sim_res, post))
        L.append("G18 G90 G95 DIAMON G40")
    else:
        L += ["%", f"O{int(prog.get('number', 1)):04d} {_paren(prog.get('title_en') or 'WENQUEST CAM')}".rstrip()]
        for en, _cn, v in _header_items(prog, machine, sim_res, post):
            L.append(_paren(f"{en} {v}" if en else v))
        L.append("G21 G18 G40 G97 G99")
    for k, op in enumerate(prog["ops"], 1):
        if op.get("twin"):                          # 双主轴交接（ADR-0106 C4b、ADR-0121）：程序行按后处理配置 twin
            L += _twin_lines(op, sie)
            continue
        if op.get("swiss"):                         # 走心机送料段（ADR-0257）
            L += _swiss_lines(op, sie)
            continue
        if op.get("interp"):                        # 车铣的铣削工序（ADR-0106 C2b、ADR-0110）：开 / 关动力刀、C 轴的程序行按后处理配置
            mt = _fmt().get("millturn")
            if not mt:
                raise ReleaseError("后处理配置没写动力刀、C 轴的 M 代码（millturn，按机床说明书填，ADR-0110），带铣削段的车铣程序不出")
            if op.get("b_mill") is not None and not mt.get("b_tool_comp"):
                raise ReleaseError("B 轴车铣中心的铣削：刀装在 B 轴主轴上，刀长要沿刀轴补，各家开这种补偿的写法不同；"
                                   "后处理配置 millturn 没写 b_tool_comp（按机床说明书填，ADR-0120），带铣削段的程序不出")
            fnd = _fmt()["feed"] if _fmt()["feed"] is not None else 1
            hx, hz = op.get("home_xz") or home   # 副主轴一侧：换刀点按副主轴坐标（Z 反向，ADR-0151）
            if sie:
                mt0 = len(L)
                L += _post.millturn_lines_siemens(op, (hx, hz), mt, nd=_fmt()["coord"], fnd=fnd, cm=_semi)
                if _fmt()["sie_en"]:            # 第一行是工序名（中文）
                    L[mt0] = _sie_op(k, op)
            else:
                L += _post.millturn_lines(op, (hx, hz), mt, nd=_fmt()["coord"], fnd=fnd, cm=_paren)
            continue
        t, sp = op["tool"], op["spindle"]
        hx, hz = op.get("home_xz") or home       # 副主轴一侧：换刀点按副主轴坐标（Z 反向）
        L.append(_sie_op(k, op) if sie else _paren(f"OP{k} T{t['n']:02d}"))
        L.append(f"G0 X{num(hx)} Z{num(hz)}" if sie else f"G00 X{num(hx)} Z{num(hz)}")
        L.append(f"T{t['n']} D{0 if op.get('b_turn') else 1}" if sie else f"T{t['n']:02d}{t.get('offset', t['n']):02d}")
        if op.get("b_turn"):                    # B 轴车削（ADR-0106 C4a）：B 定位；X、Z 是 B 轴回转中心的位置（不用刀补）
            if dialect not in ("fanuc", "siemens"):
                raise ReleaseError("B 轴车铣中心的程序只出 FANUC、西门子（ADR-0106 C4a）")
            L += [_semi(_post.b_turn_note(op)) if sie else _paren(_post.b_turn_note(op)),
                  f"G0 B{num(op['b_turn']['deg'])}" if sie else f"G00 B{num(op['b_turn']['deg'])}"]
        threading = any(mv["t"] == "thread" for mv in op["moves"])
        css = sp.get("css") if not threading else None
        if css and dialect == "gsk":            # 广数：用 G97，按本工序最大直径算转速
            rpm = min(1000.0 * css / (math.pi * max(_op_dmax(op), 1.0)), float(sp.get("max_rpm", max_rpm)), max_rpm)
            css = None
        else:
            rpm = sp.get("rpm")
        if css:
            lim = int(min(float(sp.get("max_rpm", max_rpm)), max_rpm))
            L += [f"G96 S{round(css)} LIMS={lim} M3"] if sie else [f"G50 S{lim}", f"G96 S{round(css)} M03"]
        else:
            if rpm is None:
                raise ReleaseError(f"工序 {k} 没有转速")
            if rpm > max_rpm + 1e-9:
                raise ReleaseError(f"工序 {k} 转速 {rpm:.0f} 超过机床最高转速 {max_rpm:g}")
            L.append(f"G97 S{round(rpm)} M3" if sie else f"G97 S{round(rpm)} M03")
        pos = {"x": hx, "z": hz}
        mode, last_f, first = None, None, True
        segs = {c["i0"]: c for c in op.get("cycles") or [] if not _g76_skip(c)} if use_cycles else {}
        moves = op["moves"]
        i = 0
        while i < len(moves):
            if i in segs and sie and segs[i]["type"] == "CYCLE95":
                seg = segs[i]
                if first:
                    L.append("M8")
                    first = False
                L.append(_cycle95_line(seg, c95))
                last = next(m for m in reversed(moves[seg["i0"]:seg["i1"]]) if m["t"] in ("rapid", "feed"))
                pos = {"x": last["x"], "z": last["z"]}
                mode, last_f = None, None
                i = seg["i1"]
                continue
            if i in segs and not sie and segs[i]["type"] in ("G71", "G70", "G76") and (segs[i]["type"] != "G70" or _blocks_key(segs[i]) in g71_blocks):
                seg = segs[i]
                if first:
                    L.append("M08")
                    first = False
                L += _cycle_lines(seg, g71_blocks, nblock)
                if seg["type"] == "G71":
                    nblock[0] += len(seg["blocks"]) + 10
                last = next(m for m in reversed(moves[seg["i0"]:seg["i1"]]) if m["t"] in ("rapid", "feed", "thread"))
                pos = {"x": last["x"], "z": last["z"]}
                mode, last_f = None, None
                i = seg["i1"]
                continue
            mv = moves[i]
            i += 1
            if mv["t"] not in ("rapid", "feed", "thread", "arc"):
                continue
            if mv["t"] == "arc":                    # 车削圆弧（ADR-0373）：G02 / G03 X Z I K，I 半径值增量
                g = ("G2" if sie else "G02") if mv["cw"] else ("G3" if sie else "G03")
                ik = _post.lathe_ik_words(mv, pos, num)
            else:
                g = {"rapid": "G0" if sie else "G00", "feed": "G1" if sie else "G01", "thread": "G33" if sie else "G32"}[mv["t"]]
            ax = []
            for a in ("x", "z"):
                if abs(pos[a] - mv[a]) > 5e-4:
                    ax.append(a.upper() + num(mv[a]))
                    pos[a] = mv[a]
            cw = _post.comp_words(mv, t, lathe=True)   # 磨损模式刀尖圆弧补偿（ADR-0227）：G42 / G41 / G40，不带 D（刀补号随 T）
            if cw and op.get("b_turn"):
                raise ReleaseError("B 轴车削的程序是 B 轴回转中心的位置，不用刀尖圆弧补偿（ADR-0227）")
            if cw and not ax:
                raise ReleaseError(f"工序 {k} 开、关刀尖圆弧补偿的那一段没有移动（大隈 P-65 / P-85 等要求开关段是有移动的 G00 / G01，ADR-0227）")
            if not ax:
                continue
            w = [g] if g != mode else []
            mode = g
            w += cw
            w += ax
            if mv["t"] == "arc":
                w += ik
            if mv["t"] == "thread":
                w.append(("K" if sie else "F") + num(mv["pitch"], 4))
                last_f = None
            elif mv["t"] in ("feed", "arc") and mv.get("f") != last_f:
                w.append("F" + fnum(mv["f"], 3))
                last_f = mv["f"]
            if first:
                w.append("M8" if sie else "M08")
                first = False
            L.append(" ".join(w))
        L += [f"G0 X{num(hx)} Z{num(hz)} M9", "M5"] if sie else [f"G00 X{num(hx)} Z{num(hz)} M09", "M05"]
    L += ["M30"] if sie else ["M30", "%"]
    for cont, k in c95.items():                       # CYCLE95 的轮廓写在 M30 之后、两个标号之间（Cycles 手册 §4.5 例 2）
        L += [f"KTR{k}A:", f"G1 X{num(cont[0][1])} Z{num(cont[0][0])}"] + [f"X{num(d)} Z{num(z)}" for z, d in cont[1:]] + [f"KTR{k}E:"]
    return "\n".join(x for x in L if x) + "\n"


def _c95_sections(pairs):
    """取出 M30 之后标号 KTRnA: … KTRnE: 之间的 CYCLE95 轮廓（ADR-0190），返回 ({n: [(z, d), …]}, 去掉这些段的 [(行号, 行)]）"""
    sec, keep, cur = {}, [], None
    for i, ln in pairs:
        s = re.sub(r"^N\d+\s+", "", ln.split(";")[0].strip())
        ma = re.fullmatch(r"KTR(\d+)A:", s)
        if ma:
            cur = int(ma.group(1))
            sec[cur] = []
            continue
        if cur is not None:
            if re.fullmatch(rf"KTR{cur}E:", s):
                cur = None
                continue
            x = re.search(r"\bX([-+]?\d+(?:\.\d*)?)", s)
            z = re.search(r"\bZ([-+]?\d+(?:\.\d*)?)", s)
            if not (x and z) or not re.fullmatch(r"(G1 )?X[-+]?\d+(?:\.\d*)? Z[-+]?\d+(?:\.\d*)?", s):
                raise ReleaseError(f"CYCLE95 轮廓段只认问渠写的 G1 X Z 直线：{s}")
            sec[cur].append((float(z.group(1)), float(x.group(1))))
            continue
        keep.append((i, ln))
    if cur is not None:
        raise ReleaseError(f"CYCLE95 轮廓段 KTR{cur}A: 没有结束标号")
    return sec, keep


def _cycle95_back(args, sections, cur_xy, tool, noses, line):
    """CYCLE95 一行 → FANUC 写法的直线段（与中间格式用同一个 paths.cycle95_rough / finish 展开）。只认问渠写的那种参数"""
    from analysis.cam import paths as P

    if len(args) != 14 or args[2:4] != ["0", "0"] or args[9:11] != ["0", "0"] or args[12:] != ["1", "2"] or args[8] not in ("1", "5"):
        raise ReleaseError(f"CYCLE95 回读只认问渠写的参数（FALZ = FALX = 0、不断屑、_GMODE = 1、_DMODE = 2、VARI 1 / 5）：{line}")
    mk = re.fullmatch(r'"KTR(\d+)A:KTR\1E"', args[0])
    if not mk or int(mk.group(1)) not in sections:
        raise ReleaseError(f"CYCLE95 的轮廓标号找不到：{line}")
    if noses is None or tool not in noses:
        raise ReleaseError(f"回读 CYCLE95 要 T{tool} 的刀尖圆弧半径（相当于机床 D 号里的值）")
    if cur_xy[0] is None or cur_xy[2] is None:
        raise ReleaseError(f"CYCLE95 前没有起点（X、Z）：{line}")
    cont = sections[int(mk.group(1))]
    mid, fal, ff1, ff3, vrt = (float(args[i]) for i in (1, 4, 5, 7, 11))
    x0, z0 = cur_xy[0], cur_xy[2]
    if args[8] == "1":
        mv = P.cycle95_rough(cont, noses[tool], fal, x0, z0, mid, vrt, ff1)
    else:
        mv = P.cycle95_finish(cont, noses[tool], fal, x0, z0, ff3)
    out = []
    for m in mv:
        if m["t"] == "rapid":
            out.append(f"G00 X{num(m['x'])} Z{num(m['z'])}")
        else:
            out.append(f"G01 X{num(m['x'])} Z{num(m['z'])} F{fnum(m['f'], 3)}")
    return out, (mv[-1]["x"], mv[-1]["z"])


def _cycle95_line(seg, c95):
    """西门子 CYCLE95 一行（ADR-0190；Job Planning 08/2018 §20.1.28 的 14 个参数）：NPP 写本程序里的标号段，
    MID 按半径（_GMODE = 1），余量只用沿轮廓的 FAL，_DMODE = 2（循环内 G18）"""
    key = tuple(seg["contour"])
    k = c95.setdefault(key, len(c95) + 1)
    a = [f'"KTR{k}A:KTR{k}E"', num(seg["mid"]), "0", "0", num(seg["fal"]), fnum(seg["f"], 3), fnum(seg["f"], 3),
         fnum(seg["f_fin"], 3), str(seg["vari"]), "0", "0", num(seg["vrt"]), "1", "2"]
    return f"CYCLE95({', '.join(a)})"


TWIN_KEYS = ("sync_on", "sync_off", "sub_clamp", "sub_unclamp", "sub_select", "main_select", "sub_offset")


def _twin_lines(op, sie):
    """双主轴交接的几段程序行。in：同步、副主轴快移到夹持位置前、进给到夹持位置（每分进给）、夹紧；out：副主轴退回、停同步；
    sub：切到副主轴编程、副主轴工件坐标；main：松开副主轴卡盘（卸件）、切回主主轴"""
    tw = _fmt().get("twin") or {}
    cm = _semi if sie else _paren
    g0, g1 = ("G0", "G1") if sie else ("G00", "G01")
    if op["twin"] in ("wait", "head"):              # 多通道（ADR-0106 C4c、ADR-0123）：等待指令、通道程序开头的行
        return list(op["lines"])
    ax = op["axis"]
    if op["twin"] == "in":
        ph = [ln.replace("{deg}", num(op["phase"])) for ln in tw.get("phase_sync") or []] if op.get("phase") is not None else []
        return [cm("SUB SPINDLE PICK-UP"), *tw["sync_on"], *ph, f"{g0} {ax}{num(op['approach'])}",
                *(["G94"] if sie else ["G98"]), f"{g1} {ax}{num(op['grip'])} F{fnum(op['f'], 1)}", *(["G95"] if sie else ["G99"]), *tw["sub_clamp"]]
    if op["twin"] == "out":
        return [f"{g0} {ax}{num(op['home'])}", *tw["sync_off"]]
    if op["twin"] == "sub2":
        return [cm(f"CHANNEL {op['ch']} SUB SPINDLE BACK WORKING Z = -Z PART  SUB OFFSET Z0 AT B{num(op['home'])}: MACHINE Z{num(op['z0'])}"),
                *tw["sub_offset"]]
    if op["twin"] == "eject":
        return [*tw["sub_unclamp"]]
    if op["twin"] == "sub":
        return [cm(f"SUB SPINDLE BACK WORKING Z = -Z PART  SUB OFFSET Z0 AT B{num(op['home'])}: MACHINE Z{num(op['z0'])}"),
                *tw["sub_select"], *tw["sub_offset"]]
    return [*tw["sub_unclamp"], *tw["main_select"]]


SWISS_KEYS = ("collet_open", "collet_close")
SWISS_MARK, SWISS_END = "SWISS BAR FEED", "SWISS BAR FEED END"


def _swiss_lines(op, sie):
    """走心机送料段（ADR-0257）：切断刀先回到切断位置 Z 的退刀 X，再下到挡块位置（X = stop_x），主夹头松开，主轴箱后退到 Z = 端面余量 + 切断刀宽，
    夹紧，X 退出。夹头的程序行按后处理配置 swiss（机床说明书）"""
    sw = _fmt().get("swiss") or {}
    miss = [k for k in SWISS_KEYS if not sw.get(k)]
    if miss:
        raise ReleaseError(f"后处理配置 swiss 没写 {'、'.join(miss)}（走心机主夹头松开、夹紧的 M 代码各家不同，按机床说明书填，ADR-0257），"
                           "走心机程序不出")
    cm = _semi if sie else _paren
    g0 = "G0" if sie else "G00"
    return [cm(SWISS_MARK), f"{g0} X{num(op['x_out'])} Z{num(op['z_part'])}", f"{g0} X{num(op['x_stop'])}", *sw["collet_open"],
            f"{g0} Z{num(op['z_back'])}",
            *sw["collet_close"], f"{g0} X{num(op['x_out'])}", cm(SWISS_END)]


def strip_swiss(text: str) -> str:
    """回读前剥掉送料段（ADR-0257 第 3 条：夹头松开时棒料跟着刀走，不是刀走过工件，不与仿真刀路比）"""
    out, skip = [], False
    for ln in text.split("\n"):
        if SWISS_END in ln:
            skip = False
            continue
        if SWISS_MARK in ln:
            skip = True
            continue
        if not skip:
            out.append(ln)
    return "\n".join(out)


def render_twin(prog_r: dict, prog_l: dict, twin: dict, machine: dict, controller: str, sim_res: dict | None) -> dict:
    """双主轴一个程序（ADR-0106 C4b）：右端各工序 → 接料 → 切断 → 副主轴退回 → 切到副主轴 → 左端各工序（Z 反向、不用固定循环） → 卸件、切回主主轴。
    twin：{axis, approach, grip, home, f, z0}（副主轴移动轴的位置）。后处理配置 twin 缺一项、或不是 FANUC / 西门子 → ReleaseError"""
    post = posts().get(controller)
    if post is None:
        raise ReleaseError(f"没有 {controller!r} 的后处理")
    cfg = postcfg.resolved(post["cfg"])
    if cfg["family"] not in ("fanuc", "siemens"):
        raise ReleaseError("双主轴程序只出 FANUC、西门子（ADR-0106 C4b）")
    tw = cfg.get("twin") or {}
    prog_l = {**prog_l, "ops": _sie_sub_trafo(prog_l["ops"], tw, machine)} if cfg["family"] == "siemens" else prog_l
    miss = [k for k in TWIN_KEYS if not tw.get(k)]
    if miss:
        raise ReleaseError(f"后处理配置 twin 没写 {'、'.join(miss)}（主副主轴同步、夹紧、切换的写法各家不同，按机床说明书填，ADR-0121），双主轴程序不出")
    if any(op.get("cycles") for op in prog_l["ops"]):
        raise ReleaseError("副主轴一侧不用固定循环")
    phase = twin.get("phase_deg")
    if phase is not None and not tw.get("phase_sync"):
        raise ReleaseError("作业写了交接相位（sub_spindle.phase_deg），后处理配置 twin 没写 phase_sync（带相位的主副主轴同步，"
                           "各家写法不同，按机床说明书填，{deg} 处填相位差；ADR-0188），双主轴程序不出")
    ops_r = [op for op in prog_r["ops"] if not op.get("part") and not op.get("swiss")]
    part = [op for op in prog_r["ops"] if op.get("part")]
    feed = [op for op in prog_r["ops"] if op.get("swiss")]      # 走心机送料段：副主轴退回之后（ADR-0257 第 4 条）
    home = machine.get("home") or (machine.get("model") or machine).get("lathe_home_mm")
    common = {"axis": twin["axis"], "home": twin["home"]}
    s = twin.get("sub_c_sign")
    ops_l = [{**op, "home_xz": (home[0], -home[1]), "moves": [{**mv, "z": -mv["z"]} if "z" in mv else mv for mv in op["moves"]]}
             for op in sub_live_ops(prog_l["ops"], s, phase or 0.0)]
    ops = [*ops_r, {"twin": "in", **common, "approach": twin["approach"], "grip": twin["grip"], "f": twin["f"], "phase": phase}, *part,
           {"twin": "out", **common}, *feed, {"twin": "sub", **common, "z0": twin["z0"]}, *ops_l, {"twin": "main", **common}]
    return render({**prog_r, "ops": ops, "cycles": prog_r.get("cycles")}, machine, controller, sim_res)


def _sie_sub_trafo(ops: list, tw: dict, machine: dict) -> list:
    """西门子背面的铣削工序（ADR-0192）：端面用 TRANSMIT 第 n 组、圆柱面用 TRACYL 第 n 组（后处理配置 twin.sub_trafo，按机床说明书填），
    分度铣的 C 轴用机床文件里副主轴 C 轴的名字；缺哪一项不出，写明"""
    st = tw.get("sub_trafo") or {}
    sub = ((machine.get("model") or machine).get("sub_spindle") or {})
    out = []
    for op in ops:
        it = op.get("interp")
        if not it:
            out.append(op)
            continue
        if it == "polar" or (isinstance(it, dict) and it.get("cyl")):
            key = "transmit" if it == "polar" else "tracyl"
            if not st.get(key):
                raise ReleaseError(f"西门子：副主轴一侧用第几组 {key.upper()} 由机床数据定，后处理配置 twin.sub_trafo.{key} 没写（按机床说明书填），背面的动力刀工序不出（ADR-0192）")
            out.append({**op, "trafo_n": int(st[key])})
        else:
            if not sub.get("c_axis"):
                raise ReleaseError("副主轴没有 C 轴（机床文件 sub_spindle.c_axis），背面的动力刀工序不出（ADR-0151）")
            out.append({**op, "c_name": sub["c_axis"]})
    return out


def _wrap360(a: float) -> float:
    a = math.fmod(a, 360.0)
    return a + 360.0 if a < -1e-9 else (0.0 if abs(a) < 1e-9 or abs(a - 360.0) < 1e-9 else a)


def _polar_sub(m: dict, s: int, phase: float) -> dict:
    """极坐标插补的一点换到副主轴坐标：(x, c) → (−x, −s·c)，再绕中心转 phase"""
    ca, sa = math.cos(math.radians(phase)), math.sin(math.radians(phase))
    u, v = -m["x"] / 2.0, -s * m["c"]
    return {**m, "x": 2.0 * (ca * u - sa * v), "c": sa * u + ca * v}


def sub_live_ops(ops: list, s: int | None, phase: float = 0.0) -> list:
    """副主轴一侧（背面）的动力刀工序换到副主轴自己的坐标（ADR-0151）：仿真是调头坐标（C′、y′），副主轴上 C = s·(C′ + 180°)、Y = −y′；
    极坐标插补 (x, c) → (−x, −s·c)。s = +1：副主轴 C 正向与主主轴相反（ISO 841，各主轴绕自己指向刀的 Z 轴右手转）；−1：与主主轴同向。
    phase：交接相位差（ADR-0188）——同一工件朝向下副主轴 C 的读数比同相位交接时多 phase：分度、圆柱插补的 C 加 phase，
    极坐标插补平面上的点绕中心转 phase（平面上的角度与 C 同向，见 test_sub_side_transform_geometry）。
    只改铣削工序（interp），车削工序原样；没有铣削工序时 s 可以是 None"""
    out = []
    for op in ops:
        it = op.get("interp")
        if not it:
            out.append(op)
            continue
        if s not in (1, -1):
            raise ReleaseError("副主轴没有 C 轴（机床文件 sub_spindle.c_axis），背面的动力刀工序不出（ADR-0151）")
        if it == "polar":
            mv = [_polar_sub(m, s, phase) if m.get("t") in ("rapid", "feed") else m for m in op["moves"]]
            out.append({**op, "moves": mv})
        elif "index" in it:
            mv = [{**m, "y": -m["y"]} if m.get("t") in ("rapid", "feed") and "y" in m else m for m in op["moves"]]
            out.append({**op, "interp": {**it, "index": _wrap360(s * (float(it["index"]) + 180.0) + phase)}, "moves": mv})
        else:                                     # 圆柱插补：C 是角度；整道工序平移同一个 ±180°，不跨 0 / 360 跳
            cs = [m["c"] for m in op["moves"] if m.get("t") in ("rapid", "feed")]
            sh = -180.0 if cs and max(cs) >= 180.0 else 180.0
            mv = [{**m, "c": s * (m["c"] + sh) + phase} if m.get("t") in ("rapid", "feed") else m for m in op["moves"]]
            out.append({**op, "moves": mv})
    return out


def lower_live_ops(ops: list, s: int | None, phase: float = 0.0, y2: int | None = None) -> list:
    """两个刀架的双主轴，背面由下刀架（X2 朝 −X）做的动力刀工序（ADR-0193）：仿真是整台机床绕 Z 转 180° 后的样子，
    先按 ADR-0151 换到副主轴坐标，再转回真机床——C 角（圆柱、分度）加 180°，极坐标插补 (x, c) → (−x, −c)。
    分度 + Y 轴铣（ADR-0197）：y2 是下刀架 Y 轴在机床上的朝向（+1 朝机床 +Y、−1 朝 −Y，机床文件里读），
    仿真里的 y 在转过 180° 的机床上，真机床上的位置是 −y，Y2 的指令值 = −y2·y；没有 Y 轴（y2 为 None）不出"""
    out = []
    for op in sub_live_ops(ops, s, phase):                 # 交接相位（ADR-0188）在副主轴坐标里加，再转回真机床
        it = op.get("interp")
        if not it:
            out.append(op)
            continue
        if it == "polar":
            mv = [{**m, "x": -m["x"], "c": -m["c"]} if m.get("t") in ("rapid", "feed") else m for m in op["moves"]]
        elif "index" in it:
            if y2 not in (1, -1):
                raise ReleaseError("两个刀架：下刀架没有沿机床 Y 的轴（机床文件里干副主轴的通道没写 Y 轴），背面分度 + Y 轴铣不出（ADR-0197）")
            mv = [{**m, "y": -y2 * m["y"]} if m.get("t") in ("rapid", "feed") and "y" in m else m for m in op["moves"]]
            out.append({**op, "interp": {**it, "index": _wrap360(float(it["index"]) + 180.0)}, "moves": mv})
            continue
        else:
            cs = [m["c"] + 180.0 for m in op["moves"] if m.get("t") in ("rapid", "feed")]
            sh = 180.0 - (360.0 if cs and min(cs) >= 360.0 else 0.0)
            mv = [{**m, "c": m["c"] + sh} if m.get("t") in ("rapid", "feed") else m for m in op["moves"]]
        out.append({**op, "moves": mv})
    return out


CH_TWIN_KEYS = ("sync_on", "sync_off", "sub_clamp", "sub_unclamp", "sub_offset")


def render_channels(prog_r: dict, prog_l: dict, twin: dict, mach1: dict, mach2: dict, controller: str, sim_res: dict | None) -> list[dict]:
    """双主轴两个刀架（ADR-0106 C4c）：两条程序。通道 1：右端各工序 → 等待 w → 接料 → 切断 → 副主轴退回 → 等待 w+1；
    通道 2：副主轴工件坐标 → 等待 w → 等待 w+1 → 背面各工序（Z 反向、不用固定循环） → 松开副主轴卡盘（卸件）。
    程序循环跑：通道 2 车第 n 件的背面时，通道 1 车第 n+1 件的右端；第一件开机时通道 2 在等待 w 空等。
    等待号从后处理配置 channels.wait_first 起。配置没写 channels、twin 缺项、不是 FANUC / 西门子 → ReleaseError"""
    post = posts().get(controller)
    if post is None:
        raise ReleaseError(f"没有 {controller!r} 的后处理")
    cfg = postcfg.resolved(post["cfg"])
    if cfg["family"] not in ("fanuc", "siemens"):
        raise ReleaseError("两个刀架的程序只出 FANUC、西门子（ADR-0106 C4c）")
    chc = cfg.get("channels")
    if not chc:
        raise ReleaseError("后处理配置没写 channels（两个通道之间等待指令的写法各家不同，按机床说明书填，ADR-0123），两个刀架的程序不出")
    tw = cfg.get("twin") or {}
    miss = [k for k in CH_TWIN_KEYS if not tw.get(k)]
    if miss:
        raise ReleaseError(f"后处理配置 twin 没写 {'、'.join(miss)}（主副主轴同步、夹紧的写法各家不同，按机床说明书填，ADR-0121），两个刀架的程序不出")
    if any(op.get("cycles") for op in prog_l["ops"]):
        raise ReleaseError("副主轴一侧不用固定循环")
    w = int(chc["wait_first"])
    heads = chc.get("heads") or []

    def wait(n):
        return {"twin": "wait", "lines": [chc["wait"].replace("{n}", str(n))]}

    def head(i):
        return [{"twin": "head", "lines": heads[i]}] if i < len(heads) and heads[i] else []

    ops_r = [op for op in prog_r["ops"] if not op.get("part") and not op.get("swiss")]
    part = [op for op in prog_r["ops"] if op.get("part")]
    feed = [op for op in prog_r["ops"] if op.get("swiss")]      # 走心机送料段：通道 1 副主轴退回之后、等待点之前（ADR-0257 第 4 条）
    home2 = mach2.get("home") or (mach2.get("model") or mach2).get("lathe_home_mm")
    common = {"axis": twin["axis"], "home": twin["home"]}
    phase = twin.get("phase_deg")
    if phase is not None and not tw.get("phase_sync"):
        raise ReleaseError("作业写了交接相位（sub_spindle.phase_deg），后处理配置 twin 没写 phase_sync（带相位的主副主轴同步，"
                           "各家写法不同，按机床说明书填，{deg} 处填相位差；ADR-0188），双主轴程序不出")
    lops = lower_live_ops(prog_l["ops"], twin.get("sub_c_sign"), phase or 0.0, twin.get("lower_y_sign"))      # 下刀架的动力刀（ADR-0193、0197）
    if cfg["family"] == "siemens":
        lops = _sie_sub_trafo(lops, tw, mach2)
    ops_l = [{**op, "home_xz": (home2[0], -home2[1]), "moves": [{**mv, "z": -mv["z"]} if "z" in mv else mv for mv in op["moves"]]}
             for op in lops]
    ops1 = [*head(0), *ops_r, wait(w), {"twin": "in", **common, "approach": twin["approach"], "grip": twin["grip"], "f": twin["f"],
                                        "phase": phase},
            *part, {"twin": "out", **common}, *feed, wait(w + 1)]
    ops2 = [*head(1), {"twin": "sub2", "ch": 2, **common, "z0": twin["z0"]}, wait(w), wait(w + 1), *ops_l, {"twin": "eject", **common}]
    return [render({**prog_r, "ops": ops1, "cycles": prog_r.get("cycles")}, mach1, controller, sim_res),
            render({**prog_l, "ops": ops2, "cycles": False}, mach2, controller, sim_res)]


def strip_waits(text: str, controller: str) -> str:
    """回读前去掉等待指令行（多通道，ADR-0123；不动刀）"""
    post = posts().get(controller)
    chc = postcfg.resolved(post["cfg"]).get("channels") if post else None
    if not chc:
        return text
    pat = re.compile(re.escape(chc["wait"]).replace(re.escape("{n}"), r"\d+"))
    return "\n".join(ln for ln in text.split("\n") if not pat.fullmatch(ln.strip()))


def _blocks_key(seg):
    return tuple((round(x, 4), round(z, 4)) for x, z in seg["blocks"])


def _g76_skip(seg) -> bool:
    """马扎克写法（ADR-0217）没有最小切深 Q：最小切深卡住了各刀切深的那段螺纹不出 G76，照旧逐刀 G32"""
    if seg["type"] != "G76" or not _fmt().get("g76_mm"):
        return False
    from analysis.cam import paths as P

    k, dd = seg["k_um"] / 1000.0, seg["dd_um"] / 1000.0
    return P.g76_depths(k, dd, 1, (seg.get("dmin_um") or 1) / 1000.0) != P.g76_depths(k, dd, 1, 0.0)


def _cycle_lines(seg, g71_blocks, nblock):
    """一段固定循环的程序行（FANUC / 广数写法）。G71 后面紧跟轮廓段 N ns ~ N nf，G70 引用同一组段号"""
    t = seg["type"]
    if t == "G71":
        ns = nblock[0]
        nf = ns + len(seg["blocks"]) - 1
        g71_blocks[_blocks_key(seg)] = (ns, nf)
        out = [f"G71 U{num(seg['d'])} R{num(seg['e'])}",
               f"G71 P{ns} Q{nf} U{num(seg['u'])} W{num(seg['w'])} F{fnum(seg['f'], 3)}"]
        x0, _z0 = seg["blocks"][0]
        out.append(f"N{ns} G00 X{num(x0)}")
        for j, (x, z) in enumerate(seg["blocks"][1:], 1):
            out.append(f"N{ns + j} G01 X{num(x)} Z{num(z)}" + (f" F{fnum(seg['f_fin'], 3)}" if j == 1 else ""))
        return out
    if t == "G70":
        ns, nf = g71_blocks[_blocks_key(seg)]
        return [f"G70 P{ns} Q{nf}"]
    # G76：P(m 精车次数)(r 倒角)(a 刀尖角 0 = 径向进刀) Q(最小切深 μm) R(精车余量)；X Z R(锥度 i) P(牙高 μm) Q(第一刀 μm) F(导程)
    second = f"G76 X{num(seg['x'])} Z{num(seg['z'])}" + (f" R{num(seg['i'])}" if abs(seg["i"]) > 5e-4 else "") + \
        f" P{int(seg['k_um'])} Q{int(seg['dd_um'])} F{num(seg['lead'], 4)}"
    if _fmt().get("g76_mm"):                          # 马扎克（ADR-0217，手册 14-2-7、14-33 例子）：第一段没有 Q，牙高 P、第一刀 Q 写毫米带小数点
        second = f"G76 X{num(seg['x'])} Z{num(seg['z'])}" + (f" R{num(seg['i'])}" if abs(seg["i"]) > 5e-4 else "") + \
            f" P{num(seg['k_um'] / 1000.0)} Q{num(seg['dd_um'] / 1000.0)} F{num(seg['lead'], 4)}"
        return [f"G76 P{int(seg['m']):02d}0000 R{num(0.0)}", second]
    return [f"G76 P{int(seg['m']):02d}0000 Q{int(seg.get('dmin_um') or 1)} R0", second]


# ---------------------------------------------------------------- 铣
def _peck_tap_check(mv=None):
    """啄式攻丝（ADR-0295）只出手册核对过的写法：FANUC（G84 Q）、哈斯（连写几段 G84，ADR-0296）、西门子（G331 / G332 逐刀），
    海德汉另写 209；其余拒出。断屑式（刀位带 retract，ADR-0306）：0 < retract < q，哈斯没有断屑写法拒出"""
    fam, f = _fmt()["fam"], _fmt()
    d = float((mv or {}).get("retract") or 0.0)
    if d:
        q = float(mv.get("q") or 0.0)
        if d < 0 or q <= 0 or d >= q - 1e-9:
            raise ReleaseError(f"断屑式啄攻退刀距离 {d:g} 要大于 0、小于每次攻进深度 {q:g}（没有 q 不能写 retract，ADR-0306）")
        if fam == "fanuc" and f.get("rigid_tap") == []:
            raise ReleaseError("哈斯啄式攻丝是同一孔位连写几段 G84、每段都退回 R 平面，没有断屑写法，不出："
                               "把断屑退刀改成 0（每次退回 R 排屑）或换数控系统（ADR-0306）")
    if fam in ("siemens", "heidenhain") or (fam == "fanuc" and not f.get("tap") and f.get("rigid_tap") in (None, [])):
        return
    raise ReleaseError({"hnc": "华中啄式攻丝的写法没按手册核对，不出：改成一次攻到底或换数控系统（ADR-0295）",
                        "fagor": "发格啄式攻丝的写法没按手册核对，不出：改成一次攻到底或换数控系统（ADR-0295）",
                        "num": "NUM啄式攻丝的写法没按手册核对，不出：改成一次攻到底或换数控系统（ADR-0295）",
                        "okuma": "大隈啄式攻丝的写法没按手册核对，不出：改成一次攻到底或换数控系统（ADR-0295）"}.get(
        fam, "这家数控系统啄式攻丝的写法没按手册核对，不出：改成一次攻到底或换数控系统（ADR-0295）"))


def _mill_moves(op):
    """钻孔展开成 G00 / G01（安全高度 → R 平面 → 逐次钻到底，每次退到 R → 回安全高度）；配置要钻孔循环时原样留着（写 G81 / G83）"""
    out = []
    keep = _fmt()["drill_cycles"]
    for mv in op["moves"]:
        cyc = mv.get("cycle") if mv["t"] == "drill" else None
        if mv["t"] == "drill" and keep:              # 西门子 CYCLE85 / 86、海德汉 201 / 202 也写成循环（ADR-0289）
            out.append(mv)
        elif cyc == "back_bore":                     # 背镗 G87 要主轴定向停、偏移（ADR-0293）：只能用循环写
            raise ReleaseError("背镗（G87）要主轴定向停、刀尖偏移，只能用钻孔循环写：后处理配置打开钻孔循环（cycles.drill）；"
                               "大隈、发格、NUM 的背镗写法还没做，不出（ADR-0293）")
        elif cyc in ("bore_stop", "bore_orient"):     # 镗孔 G86 / G76 要主轴停、定向（ADR-0288）：只能用循环写
            g = "G86" if cyc == "bore_stop" else "G76"
            raise ReleaseError(f"精镗退刀（{g}）要主轴停或定向，只能用钻孔循环写：后处理配置打开钻孔循环（cycles.drill），"
                               "或把精镗改成进给退出（G85）（ADR-0288）")
        elif cyc == "ream":                          # 铰孔 / 进给退出的镗孔（同 G85）：进给到底、进给退回 R 平面、快退到安全高度
            if (mv.get("dwell_s") or 0) > 0:
                raise ReleaseError("精镗孔底暂停（G89）要用钻孔循环写：后处理配置打开钻孔循环（cycles.drill），或把孔底暂停改成 0（ADR-0289）")
            safe = mv.get("safe", 5.0)
            x, y = mv["x"], mv["y"]
            out += [{"t": "rapid", "x": x, "y": y, "z": safe}, {"t": "rapid", "x": x, "y": y, "z": mv["r"]},
                    {"t": "feed", "x": x, "y": y, "z": mv["z"], "f": mv["f"]}, {"t": "feed", "x": x, "y": y, "z": mv["r"], "f": mv["f"]},
                    {"t": "rapid", "x": x, "y": y, "z": safe}]
        elif mv["t"] == "drill":
            safe = mv.get("safe", 5.0)
            x, y, r, zb = mv["x"], mv["y"], mv["r"], mv["z"]
            out += [{"t": "rapid", "x": x, "y": y, "z": safe}, {"t": "rapid", "x": x, "y": y, "z": r}]
            depth, first = r, True
            q = mv.get("q") or 0.0
            if (mv.get("dwell_s") or 0) > 0:
                raise ReleaseError("孔底暂停（G82）要用钻孔循环写：后处理配置打开钻孔循环（cycles.drill），或在 FreeCAD 里关掉暂停（书 12-④）")
            if q > 0 and mv.get("chip_break"):       # 断屑（同 G73）：每次钻 Q 深，回退 0.5 断屑、不退回 R，钻到底快退到安全高度
                while depth > zb + 1e-9:
                    nd = max(depth - q, zb)
                    out.append({"t": "feed", "x": x, "y": y, "z": nd, "f": mv["f"]})
                    if nd > zb + 1e-9:
                        out.append({"t": "rapid", "x": x, "y": y, "z": nd + G73_RETRACT_MM})
                    depth = nd
                out.append({"t": "rapid", "x": x, "y": y, "z": safe})
                continue
            if q <= 0:                               # 一次钻到底（同 G81）：钻到底直接快退到安全高度
                out += [{"t": "feed", "x": x, "y": y, "z": zb, "f": mv["f"]}, {"t": "rapid", "x": x, "y": y, "z": safe}]
                continue
            while depth > zb + 1e-9:
                nd = max(depth - q, zb) if q > 0 else zb
                if not first:
                    out.append({"t": "rapid", "x": x, "y": y, "z": depth + 0.5})
                out += [{"t": "feed", "x": x, "y": y, "z": nd, "f": mv["f"]}, {"t": "rapid", "x": x, "y": y, "z": r}]
                depth, first = nd, False
            out.append({"t": "rapid", "x": x, "y": y, "z": safe})
        elif mv["t"] in ("rapid", "feed", "tap", "arc"):    # 攻丝不能拆成 G01（主轴要与进给同步），照样写攻丝指令
            out.append(mv)
    return out


def _tilt(op) -> list[str]:
    """倾斜面（ADR-0106 C2a）：FANUC 写法 G68.2 + G53.1，坐标位数按配置；四轴分度（ADR-0375）：退 Z、转转台"""
    if op.get("index"):
        return _post.index_lines(op, "fanuc", num)
    fr = op.get("frame")
    if not fr:
        return []
    from analysis.cam import tilt

    i, j, k = tilt.euler_zxz(tilt.matrix(fr))
    o = fr["origin"]
    # 转工作台前先把 Z 退到机床原点（刀具离开工件），再定倾斜面、转回转轴
    return ["G91 G28 Z0.0", "G90", f"G68.2 X{num(o[0])} Y{num(o[1])} Z{num(o[2])} I{num(i, 4)} J{num(j, 4)} K{num(k, 4)}", "G53.1"]


# 西门子钻孔循环的写法（《SINUMERIK 840D sl / 828D Job Planning》08/2018 第 20.1.21、20.1.23 节参数表；
# 《Milling Operating Manual》07/2021 第 11.2.5 节动作）。RFP = R 平面、SDIS = 0（R 平面就是 FANUC 的 R 点），RTP = 安全高度（同 G98）；
# _DMODE = 1（循环内 G17）。CYCLE83：VARI = 1 排屑（每刀退到 RFP + SDIS），FDPR = Q（第一刀，相对 RFP），_DAM = 100 %（每刀一样深），
# _DIS1 = 0.5（重新接近留 0.5 mm，同问渠仿真），FRF = 1（第一刀不降速）。_AMODE 各位见手册：
# CYCLE81 = 12（孔深绝对、停留按秒）；CYCLE83 = 2211112（孔深绝对、三个停留按秒、第一刀深增量、递减按百分比、V3 手动、FRF 按系数）
_SIE81_AMODE, _SIE83_AMODE = 12, 2211112
# ADR-0289（《Job Planning》03/2013 §18.1.3、§18.1.4、§18.1.6）：CYCLE82 / 85 / 86 的 _AMODE 同 CYCLE81 = 12（孔深绝对、停留按秒）；
# CYCLE85 进给到底、停 DTB、按 RFF 退到 RFP + SDIS（= G85 / G89，RFF 写成和 FFR 一样）；
# CYCLE86 SDIR = 3（M3）、主轴停在 POSS、按 RPA / RPO（增量带符号）让开后快退，_GMODE 个位 0 让刀（G76）/ 1 不让刀（G86）
_SIE8X_AMODE = 12
_LIFT_XY = {"+X": (1, 0), "-X": (-1, 0), "+Y": (0, 1), "-Y": (0, -1)}
_KL_FMAX = 99999.0                                    # 海德汉 Q208 退刀进给写 99999 = 快移（手册例子的写法）
_KL_Q214 = {"-X": 1, "-Y": 2, "+X": 3, "+Y": 4}       # 海德汉 202 的 Q214：1 −主轴、2 −副轴、3 +主轴、4 +副轴（TNC 620 循环手册）


def _bore_orient(machine, cyc, code: str) -> tuple[float, str | None]:
    """精镗循环要写的主轴定向角、让刀方向（机床文件 spindle，ADR-0289）；没写就拒出，不编数。code 如 CYCLE86 G76"""
    m = (machine or {}).get("model") or machine or {}
    sp = m.get("spindle") or {}
    ang, d = sp.get("orient_angle_deg"), sp.get("bore_lift_dir")
    if ang is None:
        raise ReleaseError(f"精镗循环 {code} 要在程序里写主轴定向角：机床文件 spindle 没写 orient_angle_deg，程序不出；"
                           "看机床说明书或在机床上定向试过后填进机床文件，或把精镗改成进给退出（G85）（ADR-0289）")
    if cyc == "bore_orient" and d is None:
        raise ReleaseError(f"精镗循环 {code} 要在程序里写刀尖让刀方向：机床文件 spindle 没写 bore_lift_dir（+X / -X / +Y / -Y），程序不出；"
                           "看机床说明书或在机床上定向试过后填进机床文件，或把精镗改成进给退出（G85）（ADR-0289）")
    return float(ang), d


def _sie_drill(mv, machine=None) -> str:
    sf, r, z, q = mv.get("safe", 5.0), mv["r"], mv["z"], mv.get("q") or 0.0
    cyc, dw = mv.get("cycle"), float(mv.get("dwell_s") or 0.0)
    if cyc == "ream":                                # 铰孔 / 进给退出的镗孔 G85、带孔底暂停 G89
        f = fnum(mv["f"], 1)
        return f"CYCLE85({num(sf)},{num(r)},0,{num(z)},,{num(dw)},{f},{f},0,1,{_SIE8X_AMODE})"
    if cyc in ("bore_stop", "bore_orient"):          # 精镗 G76 / 主轴停快退 G86
        poss, d = _bore_orient(machine, cyc, f"CYCLE86 {'G76' if cyc == 'bore_orient' else 'G86'}")
        sx, sy = _LIFT_XY[d] if cyc == "bore_orient" else (0, 0)
        sh = float(mv.get("shift") or 0.0)
        gm = 0 if cyc == "bore_orient" else 1
        return (f"CYCLE86({num(sf)},{num(r)},0,{num(z)},,0,3,{num(sx * sh)},{num(sy * sh)},0,{num(poss)},{gm},1,{_SIE8X_AMODE})")
    if q <= 0 and dw > 0:                            # 孔底暂停 G82
        return f"CYCLE82({num(sf)},{num(r)},0,{num(z)},,{num(dw)},0,1,{_SIE8X_AMODE})"
    if q <= 0:
        return f"CYCLE81({num(sf)},{num(r)},0,{num(z)},,0,0,1,{_SIE81_AMODE})"
    # 断屑（同 G73，ADR-0289）：VARI = 0、_VRT = 每次回退量（与仿真的 G73 回退量一样）；排屑 VARI = 1、_VRT = 0（不用）
    vari, vrt = ("0", num(G73_RETRACT_MM)) if mv.get("chip_break") else ("1", "0")
    return f"CYCLE83({num(sf)},{num(r)},0,{num(z)},,,{num(q)},100,0,0,1,{vari},0,{num(q)},{vrt},0,0.5,0,1,{_SIE83_AMODE})"


def _sie_drill_back(name: str, a: list, xyz: list, f, line: str) -> str:
    """回读：问渠写的 CYCLE81 / CYCLE83 → FANUC G98 G81 / G83（ADR-0106 F2）。参数与 _sie_drill 写的不一样就不认（别人的写法不猜），
    RTP 要等于循环前刀所在的 Z（同 G98 回初始平面）"""
    def v(i):
        try:
            return float(a[i])
        except (IndexError, ValueError):
            raise ReleaseError(f"{name} 回读只认问渠写的参数：{line}") from None
    n = {"CYCLE81": 9, "CYCLE82": 9, "CYCLE85": 11, "CYCLE86": 14}.get(name, 20)
    if len(a) != n or None in xyz[:2] or f is None:
        raise ReleaseError(f"{name} 回读只认问渠写的参数（{n} 个）、循环前要有 X、Y 定位和 F：{line}")
    rtp, rfp, sdis, dp = v(0), v(1), v(2), v(3)
    if xyz[2] is None or abs(xyz[2] - rtp) > 5e-4:
        raise ReleaseError(f"{name} 的退回平面 {rtp:g} 要等于循环前刀所在的 Z（同 G98）：{line}")
    head = f"G98 {{}} X{xyz[0]:g} Y{xyz[1]:g} Z{dp:g} R{rfp + sdis:g}"
    if name == "CYCLE81":
        if a[4] != "" or v(5) != 0 or a[6:] != ["0", "1", str(_SIE81_AMODE)]:
            raise ReleaseError(f"CYCLE81 回读只认问渠写的参数：{line}")
        return head.format("G81") + f" F{f:g}"
    if name in ("CYCLE82", "CYCLE85", "CYCLE86"):     # ADR-0289：只认 _sie_drill 写的那种（SDIS 0、DPR 空、_DMODE 1、_AMODE 12）
        dtb = v(5)
        tail = {"CYCLE82": 6, "CYCLE85": 8, "CYCLE86": 11}[name]
        if abs(sdis) > 0 or a[4] != "" or dtb < 0 or a[tail + 1:] != ["1", str(_SIE8X_AMODE)]:
            raise ReleaseError(f"{name} 回读只认问渠写的参数：{line}")
        if name == "CYCLE82":
            if a[6] != "0" or dtb <= 0:
                raise ReleaseError(f"CYCLE82 回读只认问渠写的参数：{line}")
            return head.format("G82") + f" P{round(dtb * 1000)} F{f:g}"
        if name == "CYCLE85":
            ffr, rff = v(6), v(7)
            if a[8] != "0" or abs(ffr - rff) > 5e-4:
                raise ReleaseError(f"CYCLE85 回读只认问渠写的参数（退刀进给 = 进给）：{line}")
            return head.format("G89") + f" P{round(dtb * 1000)} F{ffr:g}" if dtb > 0 else head.format("G85") + f" F{ffr:g}"
        rpa, rpo, rpap, poss = v(7), v(8), v(9), v(10)
        if dtb != 0 or a[6] != "3" or rpap != 0 or not 0 <= poss < 360 or a[11] not in ("0", "1"):
            raise ReleaseError(f"CYCLE86 回读只认问渠写的参数：{line}")
        if a[11] == "1":
            if rpa != 0 or rpo != 0:
                raise ReleaseError(f"CYCLE86 不让刀（_GMODE 1）时 RPA / RPO 要是 0：{line}")
            return head.format("G86") + f" F{f:g}"
        if (rpa != 0) == (rpo != 0):
            raise ReleaseError(f"CYCLE86 回读只认沿 X 或 Y 一个方向让刀：{line}")
        return head.format("G76") + f" Q{abs(rpa) + abs(rpo):g} F{f:g}"
    q = v(6)
    fixed = {4: "", 5: "", 7: "100", 8: "0", 9: "0", 10: "1", 12: "0", 15: "0", 16: "0.5", 17: "0", 18: "1",
             19: str(_SIE83_AMODE)}
    brk = (a[11], a[14]) == ("0", num(G73_RETRACT_MM))      # 断屑（ADR-0289）→ G73；排屑 → G83
    if (any(a[i] != t for i, t in fixed.items()) or abs(v(13) - q) > 5e-4 or abs(sdis) > 0
            or not (brk or (a[11], a[14]) == ("1", "0"))):
        raise ReleaseError(f"CYCLE83 回读只认问渠写的参数：{line}")
    return head.format("G73" if brk else "G83") + f" Q{q:g} F{f:g}"


def _tilt_choice(machine) -> dict | None:
    """ADR-0161 D1：倾斜面两组解挑哪组（dynamics.tilt_rule）＋西门子参考轴；没写规则 → None（维持现状）"""
    from analysis.cam import dynamics

    m = machine.get("model") or machine
    r = dynamics.tilt_rule(m)
    if r is None:
        return None
    ref = ((m.get("tilt_solution") or {}).get("siemens_ref_axis"))
    return {**r, "siemens_ref_axis": ref}


def _sie_dir(machine) -> int:
    """CYCLE800 的 _DIR：−1 / +1 = 参考轴取负 / 正方向的解（参考轴是数控系统回转数据组里定的，机床文件 siemens_ref_axis 写明）。
    规则是 master_pos / master_neg、且参考轴就是主轴时按规则写 ±1；其他情况维持现状 −1（程序头注明，见 _tilt_notes）"""
    ch = _tilt_choice(machine)
    if ch and ch["rule"] in ("master_pos", "master_neg") and ch["siemens_ref_axis"] == ch["master_axis"]:
        return 1 if ch["rule"] == "master_pos" else -1
    return -1


def _tilt_notes(prog, machine, fam) -> list[tuple[str, str]]:
    """程序里有倾斜面时，挑解写不进程序或写得不完整的情况在程序头注明（ADR-0161 D1）：[(英文, 中文)]"""
    if not any(op.get("frame") for op in prog.get("ops") or []):
        return []
    ch = _tilt_choice(machine)
    if ch is None:
        return []
    rule = ch["rule"] + (f" {ch['master_axis']}" if ch["master_axis"] else "")
    if fam in ("fanuc", "gsk", "hnc", "fagor", "num", "okuma"):
        return [(f"TILT SOLUTION BY CNC PARAMETER - MACHINE RULE {rule}", f"倾斜面挑哪组解由数控系统参数定（机床规则 {rule}），首件确认")]
    if fam == "siemens" and not (ch["rule"] in ("master_pos", "master_neg") and ch["siemens_ref_axis"] == ch["master_axis"]):
        return [(f"TILT _DIR=-1 BY SWIVEL DATA SET - MACHINE RULE {rule}",
                 f"倾斜面 _DIR 写 −1（参考轴由回转数据组定，与机床规则 {rule} 不一定是同一组），首件确认")]
    return []


def _sie_tilt(op, machine=None) -> list[str]:
    """西门子倾斜面（ADR-0106 C2a）：CYCLE800(_FR, _TC, _ST, _MODE, _X0, _Y0, _Z0, _A, _B, _C, _X1, _Y1, _Z1, _DIR, _FR_I, _DMODE)。
    _FR = 1 先退 Z；_TC = "" 用机床当前的回转数据组；_ST = 0 新平面；_MODE = 57 逐轴旋转、顺序 X、Y、Z（内旋）；
    _X0 _Y0 _Z0 平面原点；_DIR = −1 回转轴取较小的解。取消：CYCLE800()。四轴分度（ADR-0375）：退 Z、转转台"""
    if op.get("index"):
        return _post.index_lines(op, "siemens", num)
    fr = op.get("frame")
    if not fr:
        return []
    from analysis.cam import tilt

    a, b, c = tilt.axis_xyz(tilt.matrix(fr))
    o = fr["origin"]
    d = _sie_dir(machine) if machine is not None else -1
    return [f'CYCLE800(1,"",0,57,{num(o[0])},{num(o[1])},{num(o[2])},{num(a, 4)},{num(b, 4)},{num(c, 4)},0,0,0,{d},0,0)']


def _simul5(op, machine, dialect: str, inv=None) -> list[str]:
    """五轴联动（刀尖跟随，ADR-0106 C3a）：退 Z → 转到第一个刀轴 → 开刀尖跟随 → 刀尖工件坐标 + 回转轴角度 → 关 → 退 Z。
    FANUC / 华中 G43.4 … G49；西门子 TRAORI … TRAFOOF；海德汉 FUNCTION TCPM … FUNCTION RESET TCPM（与 M128 / M129 同一功能）"""
    from analysis.cam import fiveaxis as FA

    model = machine.get("model") or {}
    mvs = [mv for mv in op["moves"] if mv["t"] in ("rapid", "feed")]
    try:
        rots = FA.rotary_path(model, [mv["axis"] for mv in mvs], breaks=[i for i, mv in enumerate(mvs) if mv["t"] == "rapid"])
        if op.get("_pre32") or not (model.get("features") or {}).get("rtcp"):   # 没开刀尖跟随、预转程序（ADR-0188）：写机床各轴位置（ADR-0106 C3c-2）
            from analysis.cam import machine_model as _MM

            if not op.get("_nonrtcp") and _MM.index_axis(model) is not None and dialect in ("fanuc", "siemens"):
                return _post.index4_lines(op, machine, mvs, rots, dialect, fmt=num, ffmt=fnum, inv=inv)   # 四轴立加转台联动（ADR-0376）
            if not op.get("_nonrtcp") and _MM.index_axis(model) is not None:
                raise ReleaseError(f"{machine['name']}：海德汉的四轴联动（缠绕）还没做（ADR-0376），换 FANUC 或西门子写法")
            if not op.get("_nonrtcp"):
                raise ReleaseError(f"{machine['name']} 没开刀尖跟随（RTCP），非 RTCP 输出要给刀长和工件零点（machine_sim）")
            from analysis.cam import post as _PO

            return _PO.nonrtcp_lines(op, machine, mvs, rots, dialect, h=klartext.hnum if dialect == "heidenhain" else None, fmt=num, ffmt=fnum,
                                     inv=inv)
    except FA.FiveAxisError as exc:
        raise ReleaseError(str(exc)) from exc
    t = op["tool"]
    kl = dialect == "heidenhain"
    sie = dialect == "siemens"
    h = klartext.hnum if kl else (lambda v: v)
    r0 = " ".join(f"{a}{h(num(v))}" for a, v in FA.rotary_words(model, rots[0]))
    if kl:
        L = ["M140 MB MAX", f"L {r0} R0 FMAX", "FUNCTION TCPM F TCP AXIS POS PATHCTRL AXIS"]
    elif sie:
        L = ["G0 SUPA Z0", f"G0 {r0}", "TRAORI"]
    else:
        L = ["G91 G28 Z0.0", "G90", f"G00 {r0}", f"G43.4 H{t.get('offset', t['n']):02d}"]
    pos, rprev, mode, last_f = {}, {}, None, None
    for k, (mv, q) in enumerate(zip(mvs, rots)):
        w = []
        for a in ("x", "y", "z"):
            if a not in pos or abs(pos[a] - mv[a]) > 5e-4:
                w.append(a.upper() + h(num(mv[a])))
                pos[a] = mv[a]
        for a, v in FA.rotary_words(model, q):
            if a not in rprev or abs(rprev[a] - v) > 5e-4:
                w.append(a + h(num(v)))
                rprev[a] = v
        if not w:
            continue
        fw = ""
        if mv["t"] == "feed" and mv.get("f") != last_f:
            fw = fnum(mv["f"], 1)
            last_f = mv["f"]
        if kl:
            L.append(f"L {' '.join(w)} R0 " + ("FMAX" if mv["t"] == "rapid" else (f"F{fw}" if fw else "")).strip() + (" M8" if k == 0 else ""))
            L[-1] = " ".join(L[-1].split())
            continue
        g = ("G0" if sie else "G00") if mv["t"] == "rapid" else ("G1" if sie else "G01")
        line = ([g] if g != mode else []) + w + ([f"F{fw}"] if fw else []) + ([("M8" if sie else "M08")] if k == 0 else [])
        mode = g
        L.append(" ".join(line))
    if kl:
        L += ["FUNCTION RESET TCPM", "M140 MB MAX", "M9", "M5"]
    elif sie:
        L += ["TRAFOOF", "G0 SUPA Z0", "M9", "M5"]
    else:
        L += ["G49", "G91 G28 Z0.0", "G90", "M09", "M05"]
    return L


def _st(op) -> str:
    """多工位的工序注释带上工位（ADR-0206）；单工位不加，程序与原来逐字相同"""
    return f" STATION {int(op['wcs']) - 53}" if "wcs" in op else ""


def wcs_word(op, sie: bool = False) -> str:
    """工件坐标（ADR-0206）：第 1–6 个 = G54–G59；西门子 G58、G59 是可编程平移，第 5、6 个用可设定零点 G505、G506"""
    w = int(op.get("wcs", 54))
    return f"G{w}" if not sie or w <= 57 else f"G{500 + w - 53}"


def _mill(prog, machine, sim_res, post, dialect):
    inv = (postcfg.resolved(post.get("cfg") or {}).get("dialect") or {}).get("inverse_time")   # ADR-0188：非 RTCP 五轴用 G93
    sie = dialect == "siemens"
    max_rpm = float(machine["max_rpm"])
    L: list[str] = []
    if sie:
        L += _sie_head(prog, _header_items(prog, machine, sim_res, post))
        L.append("G17 G90 G94 G40 G71")
    else:
        L += ["%", f"O{int(prog.get('number', 1)):04d} {_paren(prog.get('title_en') or 'WENQUEST CAM')}".rstrip()]
        for en, _cn, v in _header_items(prog, machine, sim_res, post):
            L.append(_paren(f"{en} {v}" if en else v))
        L.append("G21 G17 G40 G49 G80 G90 G94")
    ops = prog["ops"] if sie else _PR.mark_prints(prog["ops"])   # 雷尼绍打印测量结果（W，ADR-0265 65d）；西门子还没做
    for k, op in enumerate(ops, 1):
        t, sp = op["tool"], op["spindle"]
        safe = op.get("safe", 50.0)
        rpm = float(sp["rpm"])
        if rpm > max_rpm + 1e-9:
            raise ReleaseError(f"工序 {k} 转速 {rpm:.0f} 超过机床最高转速 {max_rpm:g}")
        if op.get("probe"):                       # 测头测量（ADR-0245）：雷尼绍宏 / 西门子 CYCLE977、978，不开主轴、不开冷却
            try:
                if sie:
                    L += [_sie_op(k, op), f"T{t['n']} M6", "D1", wcs_word(op, True),
                          *_PR.op_body(op, "siemens", num, fnum)]
                else:
                    L += [_paren(f"OP{k} T{t['n']:02d} PROBE D{num(t['d'])}"), f"T{t['n']} M06", wcs_word(op),
                          *_PR.op_body(op, "fanuc", num, fnum)]
            except _PR.ProbeError as exc:
                raise ReleaseError(f"工序 {k}：{exc}") from exc
            continue
        if op.get("simul5"):
            if sie:
                L += [_sie_op(k, op), f"T{t['n']} M6", "D1", wcs_word(op, True), f"S{round(rpm)} M3", *_simul5(op, machine, "siemens", inv)]
            else:
                L += [_paren(f"OP{k} T{t['n']:02d}" + (f" D{num(t['d'])}" if t.get("d") else "")), f"T{t['n']} M06", wcs_word(op),
                      f"S{round(rpm)} M03", *_simul5(op, machine, "fanuc", inv)]
            continue
        mvs = _mill_moves(op)
        x0 = next((mv for mv in mvs if "x" in mv), {"x": 0.0, "y": 0.0})
        zr = float(op.get("_zr", safe))
        low = [f"{'G0' if sie else 'G00'} Z{num(safe)}"] if zr > safe + 5e-4 else []
        if sie and op.get("keep_tool"):            # 多工位同一把刀换工位（ADR-0206）：不换刀，回机床 Z 零点后换工件坐标
            L += [_sie_op(k, op, _st(op)), "G0 SUPA Z0", wcs_word(op, True), f"S{round(rpm)} M3",
                  f"G0 X{num(x0['x'])} Y{num(x0['y'])}", f"G0 Z{num(safe)} M8"]
        elif sie:
            L += [_sie_op(k, op, _st(op)), f"T{t['n']} M6", "D1", wcs_word(op, True), f"S{round(rpm)} M3", *_sie_tilt(op, machine)]
            if op.get("frame") or op.get("index"):   # 倾斜面、四轴分度：先沿刀轴退到毛坯以上，再走 XY（书稿 17 章②）
                L += [f"G0 Z{num(zr)} M8", f"G0 X{num(x0['x'])} Y{num(x0['y'])}", *low]
            else:
                L += [f"G0 X{num(x0['x'])} Y{num(x0['y'])}", f"G0 Z{num(safe)} M8"]
        elif op.get("keep_tool"):
            L += [_paren(f"OP{k} T{t['n']:02d}" + (f" D{num(t['d'])}" if t.get("d") else "") + _st(op)), "G91 G28 Z0.0", "G90", wcs_word(op),
                  f"S{round(rpm)} M03", f"G00 X{num(x0['x'])} Y{num(x0['y'])}", f"G43 Z{num(safe)} H{t.get('offset', t['n']):02d} M08"]
        else:
            L += [_paren(f"OP{k} T{t['n']:02d}" + (f" D{num(t['d'])}" if t.get("d") else "") + _st(op)), f"T{t['n']} M06", wcs_word(op),
                  f"S{round(rpm)} M03", *_tilt(op)]
            hw = f"H{t.get('offset', t['n']):02d} M08"
            if op.get("frame") or op.get("index"):
                L += [f"G43 Z{num(zr)} {hw}", f"G00 X{num(x0['x'])} Y{num(x0['y'])}", *low]
            else:
                L += [f"G00 X{num(x0['x'])} Y{num(x0['y'])}", f"G43 Z{num(safe)} {hw}"]
        pos = {"x": x0["x"], "y": x0["y"], "z": safe}
        mode, last_f = None, None
        plane = "xy"
        for mv in mvs:
            pl = mv.get("plane", "xy") if mv["t"] == "arc" else "xy"
            if pl != plane and mv["t"] != "comment":    # G18 / G19 平面圆弧前后换平面（ADR-0361）
                L.append(_arcfit.PLANE_G[pl])
                plane, mode = pl, None
            if mv["t"] == "drill" and sie and (mv.get("dwell_s") or 0) > 0 and (mv.get("q") or 0) > 0 and not mv.get("cycle"):
                raise ReleaseError("西门子啄钻带孔底暂停还没写：不出程序；关掉后处理的钻孔循环，或在 FreeCAD 里关掉暂停（书 12-④）")
            if mv["t"] == "drill" and sie and mv.get("cycle") == "back_bore":
                raise ReleaseError("西门子标准循环里没有背镗（CYCLE86 只往下镗）：背镗不出程序；改用 FANUC 系或海德汉机床，"
                                   "或把底面沉孔翻面另装夹、按精镗做（ADR-0293）")
            if mv["t"] == "drill" and sie:            # 西门子钻孔循环（ADR-0106 F2）：先定位，再调 CYCLE81 / CYCLE83（非模态，一孔一次）
                sf = mv.get("safe", 5.0)
                if abs(pos["z"] - sf) > 5e-4:
                    L.append(f"G0 Z{num(sf)}")
                L += [f"G0 X{num(mv['x'])} Y{num(mv['y'])}", f"F{fnum(mv['f'], 1)}", _sie_drill(mv, machine)]
                pos = {"x": mv["x"], "y": mv["y"], "z": sf}
                mode, last_f = None, None
                continue
            if mv["t"] == "drill":                    # 钻孔循环（配置打开，ISO 家族）：G98 回初始平面，一孔一段，G80 取消
                sf = mv.get("safe", 5.0)
                if abs(pos["z"] - sf) > 5e-4:
                    L.append(f"G00 Z{num(sf)}")
                q = mv.get("q") or 0.0
                g = _drill_g(mv)
                w = ["G98", g, f"X{num(mv['x'])}", f"Y{num(mv['y'])}", f"Z{num(mv['z'])}", f"R{num(mv['r'])}"]
                if g in ("G76", "G87"):               # 精镗、背镗：Q 是刀尖偏移量（ADR-0288、0293）
                    w.append(f"Q{num(mv['shift'])}")
                elif q and not mv.get("cycle"):
                    w.append(f"Q{num(q)}")
                if g in ("G82", "G89") or (g == "G87" and (mv.get("dwell_s") or 0) > 0):
                    w.append(f"P{_dwell_ms(mv)}")
                L += [" ".join(w + [f"F{fnum(mv['f'], 1)}"]), "G80"]
                pos = {"x": mv["x"], "y": mv["y"], "z": sf}
                mode, last_f = None, None
                continue
            if mv["t"] == "tap":                      # 刚性攻丝：FANUC M29 + G84（F = 螺距 × 转速），西门子 G331 / G332（K = 螺距）
                sf = mv.get("safe", 5.0)
                x, y = mv["x"], mv["y"]
                left = mv.get("hand") == "L"             # 左旋（ADR-0294）：FANUC 系 G74、西门子负螺距、海德汉 Q239 负
                if mv.get("q") or mv.get("retract"):
                    _peck_tap_check(mv)
                if sie:
                    kp = num(-mv["pitch"] if left else mv["pitch"], 4)
                    cuts = []                            # 啄式攻丝（ADR-0295）：每刀 G331 攻进、G332 退回 R（§9.11.2）
                    zs = _P.tap_pecks(mv["r"], mv["z"], mv.get("q") or 0.0)
                    brk = float(mv.get("retract") or 0.0)        # 断屑式（ADR-0306）：中间几刀只退 retract，最后一刀退回 R
                    for j, zd in enumerate(zs):
                        back = mv["r"] if (brk <= 0 or j == len(zs) - 1) else zd + brk
                        cuts += [f"G331 Z{num(zd)} K{kp}" + (f" S{round(rpm)}" if j == 0 else ""), f"G332 Z{num(back)} K{kp}"]
                    L += [f"G0 Z{num(sf)}" if abs(pos["z"] - sf) > 5e-4 else "", f"G0 X{num(x)} Y{num(y)}", f"G0 Z{num(mv['r'])}", "SPOS=0",
                          *cuts, f"G0 Z{num(sf)}", f"S{round(rpm)} M3"]
                elif _fmt().get("tap"):               # 整段攻丝模板（ADR-0143）：用孔的原数据填，螺距不从每分进给倒算
                    v = {"x": num(x), "y": num(y), "z": num(mv["z"]), "r": num(mv["r"]), "s": str(round(rpm)), "p": num(mv["pitch"], 4)}
                    tpl = postcfg.left_tap(_fmt()["tap"]) if left else _fmt()["tap"]
                    L += [f"G00 Z{num(sf)}" if abs(pos["z"] - sf) > 5e-4 else ""] + [postcfg.fill_tap(t, v) for t in tpl]
                elif mv.get("q") and _fmt().get("rigid_tap") == []:   # 哈斯啄式攻丝（ADR-0296）：同一孔位连写几段 G84，中间 G99、最后 G98
                    zs = _P.tap_pecks(mv["r"], mv["z"], mv["q"])
                    L += [f"G00 Z{num(sf)}" if abs(pos["z"] - sf) > 5e-4 else "", f"M29 S{round(rpm)}",
                          f"G99 {'G74' if left else 'G84'} X{num(x)} Y{num(y)} Z{num(zs[0])} R{num(mv['r'])} F{fnum(mv['pitch'] * rpm, 1)}",
                          *[f"Z{num(z)}" for z in zs[1:-1]], f"G98 Z{num(zs[-1])}", "G80"]
                else:
                    qw = f" Q{num(mv['q'])}" if mv.get("q") else ""      # 啄式攻丝（ADR-0295，B-64304EN §5.2.3）
                    L += [f"G00 Z{num(sf)}" if abs(pos["z"] - sf) > 5e-4 else "", f"M29 S{round(rpm)}",
                          f"G98 {'G74' if left else 'G84'} X{num(x)} Y{num(y)} Z{num(mv['z'])} R{num(mv['r'])}{qw} F{fnum(mv['pitch'] * rpm, 1)}", "G80"]
                pos = {"x": x, "y": y, "z": sf}
                mode, last_f = None, None
                continue
            if mv["t"] == "arc":                      # 圆弧（ADR-0180）：G02 / G03（西门子 G2 / G3）X Y I J，I J 相对写出来的起点
                g = ("G2" if sie else "G02") if mv["cw"] else ("G3" if sie else "G03")
                if mv.get("plane", "xy") == "xy":
                    i, j = _arcfit.ij(mv, (pos["x"], pos["y"]), num)
                    w = [g, f"X{num(mv['x'])}", f"Y{num(mv['y'])}"] + ([f"Z{num(mv['z'])}"] if abs(pos["z"] - mv["z"]) > 5e-4 else [])
                    w += [f"I{i}", f"J{j}"]
                else:                                 # G18：X Z I K；G19：Y Z J K（ADR-0361；西门子同）
                    w = [g] + [a.upper() + num(mv[a]) for a in sorted(_arcfit.PLANE_AXES[mv["plane"]])]
                    w += [k + v for k, v in _arcfit.ijk(mv, pos, num)]
                if mv.get("f") != last_f:
                    w.append("F" + fnum(mv["f"], 1))
                    last_f = mv["f"]
                L.append(" ".join(w))
                mode = g
                pos.update(x=mv["x"], y=mv["y"], z=mv["z"])
                continue
            g = ("G0" if sie else "G00") if mv["t"] == "rapid" else ("G1" if sie else "G01")
            ax = []
            for a in ("x", "y", "z"):
                if a in mv and abs(pos[a] - mv[a]) > 5e-4:
                    ax.append(a.upper() + num(mv[a]))
                    pos[a] = mv[a]
            if not ax:
                continue
            w = [g] if g != mode else []
            mode = g
            cw = _post.comp_words(mv, t)          # 磨损模式刀补（ADR-0223）：G41 D / G40；西门子 D1 随 T，G41 不带 D（§10.1，ADR-0224）
            w += [x for x in cw if not x.startswith("D")] if sie else cw
            w += ax
            if mv["t"] == "feed" and mv.get("f") != last_f:
                w.append("F" + fnum(mv["f"], 1))
                last_f = mv["f"]
            L.append(" ".join(w))
        if plane != "xy":                          # 最后一段是 G18 / G19 圆弧：回 G17（ADR-0361）
            L.append("G17")
        if op.get("hold"):                         # 下一段同一把刀换工位：不停主轴、不关冷却（ADR-0206）
            if abs(pos["z"] - safe) > 5e-4:
                L.append(f"{'G0' if sie else 'G00'} Z{num(safe)}")
        else:
            L += [f"G0 Z{num(safe)} M9", "M5"] if sie else [f"G00 Z{num(safe)} M09", "M05"]
        if op.get("frame"):
            L.append("CYCLE800()" if sie else "G69")
    L += ["G0 SUPA Z0 D0", "M30"] if sie else ["G91 G28 Z0.0", "G90", "M30", "%"]
    return "\n".join(x for x in L if x) + "\n"


def _kl_comment(text: str) -> str:
    t = " ".join(str(text).split()) if _fmt()["utf8"] else " ".join(_ascii(text).split())
    return f"; {t}" if t else ""


def _kl_tilt(op, machine=None) -> list[str]:
    """海德汉倾斜面（ADR-0106 C2a）：先沿刀轴退到行程尽头，零点平移到平面原点（CYCL DEF 7），再 PLANE SPATIAL（外旋 A、B、C）转回转轴。
    四轴分度（ADR-0375）：退到行程尽头、转转台"""
    if op.get("index"):
        return _post.index_lines(op, "heidenhain", num, klartext.hnum)
    fr = op.get("frame")
    if not fr:
        return []
    from analysis.cam import tilt

    a, b, c = tilt.spatial_abc(tilt.matrix(fr))
    o = fr["origin"]
    h = klartext.hnum
    return ["M140 MB MAX", "CYCL DEF 7.0 DATUM SHIFT", f"CYCL DEF 7.1 X{h(num(o[0]))}", f"CYCL DEF 7.2 Y{h(num(o[1]))}",
            f"CYCL DEF 7.3 Z{h(num(o[2]))}", f"PLANE SPATIAL SPA{h(num(a, 4))} SPB{h(num(b, 4))} SPC{h(num(c, 4))} TURN MB MAX FMAX{_kl_seq(machine)}"]


def _kl_seq(machine) -> str:
    """PLANE 的挑解 SEQ（ADR-0161 D1）：master_pos → SEQ+、master_neg → SEQ−（主轴取零位的正 / 负一侧）；shortest、没写规则不写
    （不写时数控系统取路径短的那组，TNC 640 用户手册“Selection of tilting possibilities SYM (SEQ)”）。写在定位方式、进给之后"""
    ch = _tilt_choice(machine) if machine is not None else None
    if ch and ch["rule"] == "master_pos":
        return " SEQ+"
    if ch and ch["rule"] == "master_neg":
        return " SEQ-"
    return ""


def _heidenhain_mill(prog, machine, sim_res, post):
    """海德汉 TNC 对话格式（ADR-0106 Q5b）→ (程序头注释, 程序段)；段号、BEGIN / END PGM、配置开关由 klartext.finish 加"""
    max_rpm = float(machine["max_rpm"])
    h = klartext.hnum
    head = [_kl_comment(f"WENQUEST CAM {prog.get('title_en') or ''}")]
    for en, _cn, v in _header_items(prog, machine, sim_res, post):
        head.append(_kl_comment(f"{en} {v}" if en else v))
    body: list[str] = []
    for k, op in enumerate(prog["ops"], 1):
        t, sp = op["tool"], op["spindle"]
        safe = op.get("safe", 50.0)
        rpm = float(sp["rpm"])
        if rpm > max_rpm + 1e-9:
            raise ReleaseError(f"工序 {k} 转速 {rpm:.0f} 超过机床最高转速 {max_rpm:g}")
        if op.get("probe"):                       # 测头测量（ADR-0245）：TCH PROBE 408 / 409 / 412 / 413 / 417 / 419
            datum = (["CYCL DEF 247 DATUM SETTING ~", f"  Q339={h(str(int(op['wcs']) - 53))} ;DATUM NUMBER"] if "wcs" in op else [])
            try:
                body += [_kl_comment(f"OP{k} T{t['n']:02d} PROBE D{num(t['d'])}"), f"TOOL CALL {t['n']} Z", *datum,
                         *_PR.op_body(op, "heidenhain", num, fnum, h)]
            except _PR.ProbeError as exc:
                raise ReleaseError(f"工序 {k}：{exc}") from exc
            continue
        if op.get("simul5"):
            body += [_kl_comment(f"OP{k} T{t['n']:02d}" + (f" D{num(t['d'])}" if t.get("d") else "")), f"TOOL CALL {t['n']} Z S{round(rpm)}",
                     "M3", *_simul5(op, machine, "heidenhain")]
            continue
        mvs = _mill_moves(op)
        x0 = next((mv for mv in mvs if "x" in mv), {"x": 0.0, "y": 0.0})
        datum = (["CYCL DEF 247 DATUM SETTING ~", f"  Q339={h(str(int(op['wcs']) - 53))} ;DATUM NUMBER"]   # 多工位：预设点表第 n 行（ADR-0206）
                 if "wcs" in op else [])
        cm = _kl_comment(f"OP{k} T{t['n']:02d}" + (f" D{num(t['d'])}" if t.get("d") else "") + _st(op))
        wear = any(mv.get("comp") for mv in mvs)
        if wear and op.get("keep_tool"):
            raise ReleaseError(f"工序 {k}：海德汉磨损模式刀补要在 TOOL CALL 里写 DR，多工位不换刀的工序还没做（ADR-0224）")
        if wear and not t.get("d"):
            raise ReleaseError(f"工序 {k}：海德汉磨损模式刀补要用刀具名义直径写 DR，刀具没有直径（ADR-0224）")
        # 磨损模式（ADR-0224）：补偿值 = R + DR表 + DR程序（TNC 640 手册 139 页），TOOL CALL 写 DR−名义半径，补偿只剩刀具表的磨损
        dr = f" DR{h(num(-float(t['d']) / 2))}" if wear else ""
        if op.get("keep_tool"):                    # 多工位同一把刀换工位：不换刀，退到机床 Z 上限后换预设点
            body += [cm, "M140 MB MAX", *datum]
        else:
            body += [cm, f"TOOL CALL {t['n']} Z S{round(rpm)}{dr}", *datum, *_kl_tilt(op, machine)]
        if op.get("frame") or op.get("index"):   # 倾斜面、四轴分度：先沿刀轴退到毛坯以上，再走 XY（书稿 17 章②）
            zr = float(op.get("_zr", safe))
            body += [f"L Z{h(num(zr))} R0 FMAX M3", f"L X{h(num(x0['x']))} Y{h(num(x0['y']))} R0 FMAX",
                     f"L Z{h(num(safe))} R0 FMAX M8"]
        else:
            body += [f"L X{h(num(x0['x']))} Y{h(num(x0['y']))} R0 FMAX M3", f"L Z{h(num(safe))} R0 FMAX M8"]
        pos = {"x": x0["x"], "y": x0["y"], "z": safe}
        last_f, last_def = None, None
        rc = "R0"                                    # 当前半径补偿：R0 / RL / RR（每个 L、C 段都写，手册 140 页）
        for mv in mvs:
            if mv.get("comp"):
                rc = {"left": "RL", "right": "RR", "off": "R0"}[mv["comp"]]
            if mv["t"] in ("drill", "tap"):           # CYCL DEF 200 / 207：表面 = R 平面 − 2，第二安全距离回到安全高度
                sf = mv.get("safe", 5.0)
                if sf < mv["r"] - 1e-9:
                    raise ReleaseError(f"工序 {k}：安全高度 Z{sf:g} 低于 R 平面 Z{mv['r']:g}")
                if abs(pos["z"] - sf) > 5e-4:
                    body.append(f"L Z{h(num(sf))} R0 FMAX")
                top = mv["r"] - 2.0
                if mv["t"] == "drill" and mv.get("cycle") == "back_bore":   # 背镗：CYCL DEF 204（ADR-0293，TNC 128 / 620 循环手册）
                    ang, d = _bore_orient(machine, "bore_orient", "CYCL DEF 204 G87")
                    top = float(mv["top"])
                    qs = [("200", 2.0, "SET-UP CLEARANCE"), ("249", float(mv["depth"]), "DEPTH OF COUNTERBORE"),
                          ("250", top - float(mv["bottom"]), "MATERIAL THICKNESS"), ("251", float(mv["shift"]), "OFF-CENTER DISTANCE"),
                          ("252", float(mv["edge"]), "TOOL EDGE HEIGHT"), ("253", _KL_FMAX, "F PRE-POSITIONING"),
                          ("254", mv["f"], "F COUNTERBORING"), ("255", float(mv.get("dwell_s") or 0.0), "DWELL TIME"),
                          ("203", top, "SURFACE COORDINATE"), ("204", sf - top, "2ND SET-UP CLEARANCE"),
                          ("214", _KL_Q214[d], "DISENGAGING DIRECTN"), ("336", ang, "ANGLE OF SPINDLE")]
                    title = "204 BACK BORING"
                elif mv["t"] == "drill" and mv.get("cycle"):    # 铰孔 / 镗孔：CYCL DEF 201 / 202（ADR-0289，TNC 620 循环手册）
                    cyc = mv["cycle"]
                    dw = float(mv.get("dwell_s") or 0.0)
                    qs = [("200", 2.0, "SET-UP CLEARANCE"), ("201", mv["z"] - top, "DEPTH"), ("206", mv["f"], "FEED RATE FOR PLNGNG"),
                          ("211", dw, "DWELL TIME AT DEPTH"),
                          ("208", mv["f"] if cyc == "ream" else _KL_FMAX, "RETRACTION FEED RATE"),   # 铰孔进给退出；镗孔快退（同 G76 / G86）
                          ("203", top, "SURFACE COORDINATE"), ("204", sf - top, "2ND SET-UP CLEARANCE")]
                    title = "201 REAMING"
                    if cyc in ("bore_stop", "bore_orient"):
                        ang, d = _bore_orient(machine, cyc, f"CYCL DEF 202 {'G76' if cyc == 'bore_orient' else 'G86'}")
                        qs += [("214", _KL_Q214[d] if cyc == "bore_orient" else 0, "DISENGAGING DIRECTN"),
                               ("336", ang, "ANGLE OF SPINDLE")]
                        if cyc == "bore_orient":
                            qs.append(("357", float(mv["shift"]), "CLEARANCE TO SIDE"))
                        title = "202 BORING"
                elif mv["t"] == "drill" and mv.get("chip_break"):   # 断屑（同 G73，ADR-0289）：CYCL DEF 203，每次回退 Q256，
                    depth = top - mv["z"]                           # Q213 = 啄钻次数（不到孔底不整退），孔底不暂停、快退
                    q = mv.get("q") or depth
                    if (mv.get("dwell_s") or 0) > 0:
                        raise ReleaseError("海德汉断屑带孔底暂停还没写：不出程序；在 FreeCAD 里关掉暂停（书 12-④）")
                    qs = [("200", 2.0, "SET-UP CLEARANCE"), ("201", mv["z"] - top, "DEPTH"), ("206", mv["f"], "FEED RATE FOR PLNGNG"),
                          ("202", q, "PLUNGING DEPTH"), ("210", 0.0, "DWELL TIME AT TOP"), ("203", top, "SURFACE COORDINATE"),
                          ("204", sf - top, "2ND SET-UP CLEARANCE"), ("212", 0.0, "DECREMENT"),
                          ("213", math.ceil(depth / q - 1e-9), "NR OF BREAKS"), ("205", 0.0, "MIN. PLUNGING DEPTH"),
                          ("211", 0.0, "DWELL TIME AT DEPTH"), ("208", _KL_FMAX, "RETRACTION FEED RATE"),
                          ("256", G73_RETRACT_MM, "DIST FOR CHIP BRKNG"), ("395", 0, "DEPTH REFERENCE")]
                    title = "203 UNIVERSAL DRILLING"
                elif mv["t"] == "drill":
                    depth = top - mv["z"]
                    q = mv.get("q") or 0.0
                    qs = [("200", 2.0, "SET-UP CLEARANCE"), ("201", mv["z"] - top, "DEPTH"), ("206", mv["f"], "FEED RATE FOR PLNGNG"),
                          ("202", q if q > 0 else depth, "PLUNGING DEPTH"), ("210", 0.0, "DWELL TIME AT TOP"),
                          ("203", top, "SURFACE COORDINATE"), ("204", sf - top, "2ND SET-UP CLEARANCE"),
                          ("211", float(mv.get("dwell_s") or 0.0), "DWELL TIME AT DEPTH")]
                    title = "200 DRILLING"
                else:
                    qs = [("200", 2.0, "SET-UP CLEARANCE"), ("201", mv["z"] - top, "DEPTH OF THREAD"),
                          ("239", -mv["pitch"] if mv.get("hand") == "L" else mv["pitch"], "THREAD PITCH"),   # 负 = 左旋（ADR-0294）
                          ("203", top, "SURFACE COORDINATE"), ("204", sf - top, "2ND SET-UP CLEARANCE")]
                    title = "207 RIGID TAPPING"
                    if mv.get("retract") and not mv.get("q"):
                        _peck_tap_check(mv)
                    if mv.get("q"):                         # 啄式攻丝：CYCL DEF 209，Q256 = 0 每次退出孔（排屑，ADR-0295；TNC 620 循环手册 131 页）
                        _peck_tap_check(mv)                   # 断屑式（ADR-0306）：Q256 = 退刀距离 / 螺距（控制系统乘螺距，81760x-06 §5.4）
                        qs += [("257", float(mv["q"]), "DEPTH FOR CHIP BRKNG"),
                               ("256", round(float(mv.get("retract") or 0.0) / mv["pitch"], 4), "DIST FOR CHIP BRKNG"),
                               ("336", 0.0, "ANGLE OF SPINDLE"), ("403", 1.0, "RPM FACTOR")]
                        title = "209 TAPPING W/ CHIP BRKG"
                vals = tuple((n, str(v) if n in ("213", "214", "395") else num(v, 4) if n in ("256", "239") else num(v) if n not in ("206", "208", "253", "254") else fnum(v, 1))
                             for n, v, _d in qs)
                if (title, vals) != last_def:
                    body.append(f"CYCL DEF {title} ~")
                    for j, ((n, v), (_n, _v, d)) in enumerate(zip(vals, qs, strict=True)):
                        body.append(f"  Q{n}={h(v)} ;{d}" + (" ~" if j < len(qs) - 1 else ""))
                    last_def = (title, vals)
                body.append(f"L X{h(num(mv['x']))} Y{h(num(mv['y']))} R0 FMAX M99")
                pos = {"x": mv["x"], "y": mv["y"], "z": sf}
                last_f = None
                continue
            if mv["t"] == "arc":                      # 圆弧（ADR-0180）：CC 绝对圆心 + C 终点、DR− 顺时针 / DR+ 逆时针（平面圆弧，Z 不变）
                fw = ""
                if mv.get("f") != last_f:
                    fw = " F" + fnum(mv["f"], 1)
                    last_f = mv["f"]
                body += [f"CC X{h(num(mv['cx']))} Y{h(num(mv['cy']))}",
                         f"C X{h(num(mv['x']))} Y{h(num(mv['y']))} DR{'-' if mv['cw'] else '+'} {rc}{fw}"]
                pos.update(x=mv["x"], y=mv["y"], z=mv["z"])
                continue
            ax = []
            for a in ("x", "y", "z"):
                if a in mv and abs(pos[a] - mv[a]) > 5e-4:
                    ax.append(a.upper() + h(num(mv[a])))
                    pos[a] = mv[a]
            if not ax:
                continue
            if mv["t"] == "rapid":
                body.append(f"L {' '.join(ax)} {rc} FMAX")
            else:
                fw = ""
                if mv.get("f") != last_f:
                    fw = " F" + fnum(mv["f"], 1)
                    last_f = mv["f"]
                body.append(f"L {' '.join(ax)} {rc}{fw}")
        if op.get("hold"):                         # 多工位：下一段同一把刀换工位，不停主轴、不关冷却（ADR-0206）
            body += [f"L Z{h(num(safe))} R0 FMAX"] if abs(pos["z"] - safe) > 5e-4 else []
        else:
            body += [f"L Z{h(num(safe))} R0 FMAX M9", "M5"]
        if op.get("frame"):                        # 取消倾斜面与零点平移（回转轴留在原处：STAY）
            body += ["PLANE RESET STAY", "CYCL DEF 7.0 DATUM SHIFT", "CYCL DEF 7.1 X+0", "CYCL DEF 7.2 Y+0", "CYCL DEF 7.3 Z+0"]
    body += ["M140 MB MAX", "M30"]
    return [x for x in head if x], [x for x in body if x]


def posts() -> dict:
    """可选的后处理：{id: {"name", "lathe", "mill", "verified", "family", "cfg"}}（内置配置 + 用户配置，ADR-0109）"""
    out = {}
    for k, c in postcfg.configs().items():
        out[k] = {"name": c["name"], "lathe": "lathe" in c["kinds"], "mill": "mill" in c["kinds"], "verified": bool(c.get("verified")),
                  "family": c["family"], "cfg": c}
    return out


POSTS = {k: {kk: vv for kk, vv in v.items() if kk != "cfg"} for k, v in posts().items()}   # 内置的（兼容以前的调用）


def available(kind: str) -> list[str]:
    return [k for k, v in posts().items() if v["lathe" if kind == "lathe" else "mill"]]


def render(prog: dict, machine: dict, controller: str, sim_res: dict | None) -> dict:
    """按后处理配置写程序。machine 是旧字段视图（machines.get），带 model；sim_res 是 machine_sim.run 的结果"""
    try:
        post = posts().get(controller)
    except postcfg.PostConfigError as exc:
        raise ReleaseError(str(exc)) from exc
    kind = "lathe" if machine["kind"] in ("lathe", "mill_turn") else "mill"
    if post is None or not post[kind]:
        raise ReleaseError(f"没有 {controller!r} 的{'车床' if kind == 'lathe' else '铣床'}后处理；可选：{', '.join(available(kind))}")
    if not sim_res:
        raise ReleaseError("没有跑整机仿真，不输出程序（ADR-0104 安全底线第 1 条）")
    if sim_res.get("status") == "error":
        raise ReleaseError("整机仿真不通过，不输出程序（ADR-0104 安全底线第 1 条）")
    cfg = postcfg.resolved(post["cfg"])
    fam = cfg["family"]
    on, tol = _arcfit.enabled(cfg)
    if on and kind == "mill":                        # 圆弧（ADR-0180）：与仿真用的程序同一个拟合
        prog = _arcfit.apply(prog, tol, helix=_arcfit.helix_ok(cfg), planes=_arcfit.planes_ok(cfg))   # 螺旋（ADR-0307）、G18 / G19（ADR-0361）
    elif on and _arcfit.lathe_ok(cfg):               # 车削圆弧（ADR-0373）
        prog = _arcfit.apply_lathe(prog, tol)
    dialect = "fanuc" if fam in ("hnc", "fagor", "num", "okuma") else fam       # 华中按 FANUC 写法，程序头另改；发格按 FANUC 写好再换（ADR-0126）
    tok = _FMT.set({"coord": cfg["decimals"]["coord"], "feed": cfg["decimals"]["feed"],
                    "utf8": cfg["comments"] == "utf8" and fam != "siemens",
                    "sie_en": fam == "siemens" and cfg["comments"] != "utf8",
                    "turn_cycles": cfg["cycles"]["turn"], "drill_cycles": cfg["cycles"]["drill"], "fam": fam,
                    "millturn": cfg.get("millturn"), "twin": cfg.get("twin"), "swiss": cfg.get("swiss"), "tap": (cfg.get("dialect") or {}).get("tap"),
                    "rigid_tap": (cfg.get("dialect") or {}).get("rigid_tap"),
                    "g76_mm": (cfg.get("dialect") or {}).get("turn_cycles") == "two_block_g76_mm"})
    if any(op.get("probe") for op in prog.get("ops") or []) and fam not in _PR.FAMILIES:
        _FMT.reset(tok)
        raise ReleaseError(f"{post['name']}：本系统的测头循环还没做（ADR-0245 第 4 条），有测头工序的程序不出")
    if any(op.get("swiss") for op in prog.get("ops") or []) and fam not in (*postcfg.ISO, "siemens"):
        _FMT.reset(tok)
        raise ReleaseError(f"{post['name']}：走心机送料段只做了 FANUC、广数、华中、西门子的写法（ADR-0257），程序不出")
    if fam == "gsk" and any(op.get("simul5") for op in prog.get("ops") or []):
        _FMT.reset(tok)
        raise ReleaseError("广数系统没有刀尖跟随（RTCP），五轴联动程序不输出（ADR-0106 C3a）")
    try:
        if fam == "heidenhain":
            text = klartext.finish(*_heidenhain_mill(prog, machine, sim_res, post), cfg, int(prog.get("number", 1)))
            return _rel(controller, post, sim_res, text, prog)
        fn = _lathe if kind == "lathe" else _mill
        text = fn(prog, machine, sim_res, post, dialect)
        if fam == "fagor":                           # ADR-0126：按 FANUC 家族加工好，再按对照表换成发格写法、查手册代码表
            text = postcfg.finish(text, {**cfg, "family": "fanuc", "subprograms": False}, kind == "lathe", int(prog.get("number", 1)))
            text = fagor.to_fagor(text, kind == "lathe")
            if cfg["subprograms"]:                   # 每道工序一个局部子程序 %L OPk … M17，主程序 LL OPk（§16；ADR-0194）
                text = fagor.to_subroutines(text, kind == "lathe")
            tc, mt = cfg["tool_change"], cfg.get("millturn") or {}
            own = tc["before"] + tc["after"] + [ln for k in ("live_on", "live_off", "c_on", "c_off") for ln in mt.get(k, [])]
            fagor.check_codes(text, kind == "lathe", re.findall(r"\bM(\d+)", " ".join(own)))   # 配置里的 M 代码也认（ADR-0131）
        elif fam == "num":                           # ADR-0127：同发格的做法，换成 NUM 写法、查手册代码表
            if any(int(op.get("wcs", 54)) != 54 for op in prog.get("ops") or []):
                raise ReleaseError("NUM 选工件零点不是 G55–G59（问渠收的手册代码表里只有 G54），多工位还没按 NUM 手册做，程序不出（ADR-0206）")
            text = postcfg.finish(text, {**cfg, "family": "fanuc", "subprograms": False}, kind == "lathe", int(prog.get("number", 1)))
            text = numcnc.to_num(text, kind == "lathe")
            if cfg["subprograms"]:                   # 每道工序一个子程序：G77 N起 N止，段放在 M02 之后（§5.15.1；ADR-0106 F3）
                text = numcnc.to_subroutines(text)
            tc, mt = cfg["tool_change"], cfg.get("millturn") or {}
            own = tc["before"] + tc["after"] + [ln for k in ("live_on", "live_off", "c_on", "c_off") for ln in mt.get(k, [])]
            numcnc.check_codes(text, kind == "lathe", re.findall(r"\bM(\d+)", " ".join(own)))   # 配置里的 M 代码也认（ADR-0128）
        elif fam == "okuma":                         # ADR-0214（加工中心）、ADR-0216（车床）：同 NUM 的做法，换成大隈 OSP 写法、查手册代码表
            text = postcfg.finish(text, {**cfg, "family": "fanuc", "subprograms": False}, kind == "lathe", int(prog.get("number", 1)))
            text = okuma.to_okuma(text, kind == "lathe")
            tc = cfg["tool_change"]
            okuma.check_codes(text, re.findall(r"\bM(\d+)", " ".join(tc["before"] + tc["after"])), kind == "lathe")
        else:
            if _fmt()["sie_en"]:                     # 注释里只有中文的，去掉后剩一个分号：整行不写
                text = "\n".join(ln for ln in text.split("\n") if ln != ";")
            text = postcfg.finish(text, cfg, kind == "lathe", int(prog.get("number", 1)))
        postcfg.check_codes(text, cfg)               # 手册代码表里没有的代码不出（ADR-0125）
    except (postcfg.PostConfigError, klartext.KlartextError, fagor.FagorError, numcnc.NumError, okuma.OkumaError) as exc:
        raise ReleaseError(str(exc)) from exc
    finally:
        _FMT.reset(tok)
    return _rel(controller, post, sim_res, text, prog)


def _rel(controller, post, sim_res, text, prog) -> dict:
    """正式程序：文本、文件哈希（身份）、仿真指纹、问渠CAM 版本、程序号（ADR-0163 第 5 节）"""
    return {"controller": controller, "post": post["name"], "version": VERSION, "verified": post["verified"],
            "fingerprint": sim_res["fingerprint"], "text": text, "sha256": program_sha256(text), "cam_version": cam_version(),
            "number": int(prog.get("number", 1))}


# ---------------------------------------------------------------- 回读（验证用）
def tag(i: int) -> str:
    """回读后的程序行末尾记原程序的行号（括号注释，sim.parse 不读），程序对比用它找回原来的行"""
    return f"(#L{i})"


def probes_of(prog) -> dict:
    """测头工序的 {刀号: 测针球直径}（回读海德汉 TCH PROBE 用，ADR-0245）"""
    return {int(op["tool"]["n"]): float(op["tool"]["d"]) for op in prog.get("ops") or [] if op.get("probe")}


def noses_of(prog) -> dict:
    """程序里各把车刀的刀尖圆弧半径 {刀号: rε}（西门子 CYCLE95 回读要用，相当于机床 D 号里的刀尖半径，ADR-0190）"""
    out = {}
    for op in (prog or {}).get("ops", []):
        for seg in op.get("cycles") or []:
            if seg.get("type") == "CYCLE95" and op.get("tool"):
                out[int(op["tool"]["n"])] = float(seg.get("nose_r", 0.0))
    return out


def _sie_tap_break(pairs):
    """西门子断屑式啄攻（ADR-0306）回读：一组连续的 G331 / G332 里中间几次 G332 只退一小段的，核对每次退的距离相同、
    大于 0、小于第一刀攻进量、下一刀更深、最后一次 G332 退回 R 平面，再把中间几次 G332 改成退回 R（与仿真的排屑式展开逐段比）"""
    def word(raw):
        line = re.sub(r"^N\d+\s+", "", raw.split(";")[0].strip())
        ws = line.split()
        return (ws[0] if ws else ""), next((w for w in ws if re.fullmatch(r"Z[-+]?\d+(?:\.\d*)?", w)), None)

    out, k = list(pairs), 0
    while k < len(out):
        if word(out[k][1])[0] != "G331":
            k += 1
            continue
        e = k
        while e < len(out) and word(out[e][1])[0] in ("G331", "G332"):
            e += 1
        run = out[k:e]
        ws = [word(raw) for _i, raw in run]
        backs = [z for g, z in ws if g == "G332"]
        if len(set(backs)) > 1:
            if len(ws) % 2 or any(g != ("G331" if j % 2 == 0 else "G332") for j, (g, _z) in enumerate(ws)) or any(z is None for _g, z in ws):
                raise ReleaseError(f"西门子断屑式啄攻回读不了：G331 / G332 要一攻一退成对写（第 {run[0][0]} 行起，ADR-0306）")
            cuts = [float(z[1:]) for z in [z for g, z in ws if g == "G331"]]
            rets = [float(b[1:]) for b in backs]
            r, d = rets[-1], rets[0] - cuts[0]
            bad = (d <= 0 or d >= r - cuts[0] - 1e-9 or any(abs(b - c - d) > 1e-3 for b, c in zip(rets[:-1], cuts[:-1], strict=True))
                   or any(b <= a for a, b in itertools.pairwise(-c for c in cuts)))
            if bad:
                raise ReleaseError(f"西门子断屑式啄攻回读不了：每次退的距离要相同、大于 0、小于第一刀攻进量，下一刀要更深，"
                                   f"最后退回 R 平面（第 {run[0][0]} 行起，ADR-0306）")
            for j in range(1, len(run) - 1, 2):
                i, raw = run[j]
                run[j] = (i, raw.replace(ws[j][1], backs[-1], 1))
            out[k:e] = run
        k = e
    return out


def to_fanuc(text: str, controller: str, lathe: bool, *, tags: bool = False, noses: dict | None = None,
             probes: dict | None = None) -> str:
    """把程序换回 FANUC 写法，交给 sim.parse 回读（验证后处理与中间格式一致）：先按配置还原（子程序展开、华中程序头），
    西门子再换写法；ISO 家族其余原样。tags：每行末尾记原程序行号（tag）。
    noses：车刀刀尖半径 {刀号: rε}，西门子 CYCLE95 按它展开（ADR-0190）"""
    post = posts().get(controller)
    fam = post["family"] if post else controller
    if fam == "heidenhain":
        try:
            return klartext.to_iso(text, tags=tags, probes=probes)
        except klartext.KlartextError as exc:
            raise ReleaseError(f"海德汉程序回读不了：{exc}") from exc
    if tags and fam in (*postcfg.ISO, "fagor", "num", "okuma"):
        text = "\n".join(f"{ln} {tag(i)}" if ln.strip() else ln for i, ln in enumerate(text.split("\n"), 1))
    if fam == "fagor":                               # 发格写法换回 FANUC 写法（ADR-0126）
        try:
            return fagor.to_fanuc(text, lathe)
        except fagor.FagorError as exc:
            raise ReleaseError(f"发格程序回读不了：{exc}") from exc
    if fam == "okuma":                               # 大隈写法换回 FANUC 写法（ADR-0214）
        try:
            return okuma.to_fanuc(text, lathe)
        except okuma.OkumaError as exc:
            raise ReleaseError(f"大隈程序回读不了：{exc}") from exc
    if fam == "num":                                 # NUM 写法换回 FANUC 写法（ADR-0127）
        try:
            return numcnc.to_fanuc(text, lathe)
        except numcnc.NumError as exc:
            raise ReleaseError(f"NUM 程序回读不了：{exc}") from exc
    if post:
        text = postcfg.expand(text, postcfg.resolved(post["cfg"]))
        if fam in postcfg.ISO:                       # 这家的写法换回 FANUC 写法（ADR-0124）
            text = postcfg.undo_dialect(text, post["cfg"], lathe)
    elif fam in postcfg.ISO:
        text = postcfg.expand(text, postcfg.resolved({"family": fam}))
    if fam in postcfg.ISO:
        return text
    try:
        pairs = postcfg.sie_expand(text)          # 西门子程序段 REPEAT 展开，行号仍记原程序的（ADR-0191）
    except postcfg.PostConfigError as exc:
        raise ReleaseError(f"西门子程序回读不了：{exc}") from exc
    sections, pairs = _c95_sections(pairs)
    pairs = _sie_tap_break(pairs)
    out = ["%", "O0001"]
    lims = None
    trafo = None
    rtcp, cur_tool = False, 0
    spd = 0.0
    cur_xy, cur_f = [None, None, None], None          # 钻孔循环回读要用：当前 X、Y、Z（工件坐标）、进给
    mark, prev = len(out), 0
    for i, raw in pairs:
        if tags:
            out[mark:] = [f"{x} {tag(prev)}" for x in out[mark:]]
            mark, prev = len(out), i
        line = re.sub(r"^N\d+\s+", "", raw.split(";")[0].strip())     # 顺序号不影响刀路（ADR-0191 查出：西门子开顺序号原来回读不了）
        if not line or line.startswith("SPOS") or re.fullmatch(r"SETMS(\(\s*\d+\s*\))?", line):   # 主轴定位、切主主轴：不影响刀路
            continue
        ws = line.split()
        spd = next((float(w[1:]) for w in ws if w.startswith("S") and w[1:].replace(".", "").isdigit()), spd)
        cur_tool = next((int(w[1:]) for w in ws if w.startswith("T") and w[1:].isdigit()), cur_tool)
        if not line.startswith("CYCLE") and "SUPA" not in line:
            for w in ws:
                if re.fullmatch(r"[XYZF][-+]?\d+(?:\.\d*)?", w):
                    if w[0] == "F":
                        cur_f = float(w[1:])
                    else:
                        cur_xy["XYZ".index(w[0])] = float(w[1:])
        if "SUPA" in line:
            cur_xy[2] = None
        if ws[0] in ("G331", "G332"):             # 西门子刚性攻丝 → 进给直线（回读只比路径；进给 = 螺距 × 转速）
            kk = abs(next(float(w[1:]) for w in ws if w.startswith("K")))     # 负螺距 = 左旋（ADR-0294），进给按绝对值
            out.append(" ".join(["G01"] + [w for w in ws[1:] if w[0] in "XYZ"] + [f"F{kk * spd:g}"]))
            continue
        if line.startswith("CYCLE800("):         # 倾斜面：退 Z、平面原点 + 逐轴 X-Y-Z 角 → G68.2（Z-X-Z 欧拉角）+ G53.1；空参数是取消
            args = [x.strip() for x in line[len("CYCLE800("):-1].split(",")] if line.endswith(")") else []
            if not args or args == [""]:
                out.append("G69")
                continue
            from analysis.cam import plane_read, tilt

            v = [float(x) if re.fullmatch(r"[-+]?\d+(?:\.\d*)?", x) else None for x in args]
            if args[3] != "57" or any(v[i] is None for i in (4, 5, 6, 7, 8, 9)):
                raise ReleaseError(f"CYCLE800 回读只认 _MODE = 57：{line}")
            R = tilt.from_axis_xyz(v[7], v[8], v[9])
            try:                                  # 另一套按手册定义的读法核对约定（书 17 章④、29 章②）
                plane_read.check_same(plane_read.cycle800_axis_frame(v[7], v[8], v[9]), R, line)
            except plane_read.PlaneReadError as exc:
                raise ReleaseError(str(exc)) from exc
            i, j, k = tilt.euler_zxz(R)
            if args[0] == "1":
                out += ["G91 G28 Z0.0", "G90"]
            out += [f"G68.2 X{v[4]:g} Y{v[5]:g} Z{v[6]:g} I{i:.9f} J{j:.9f} K{k:.9f}", "G53.1"]
            continue
        m95 = re.fullmatch(r"CYCLE95\((.*)\)", line)
        if m95:                                  # 西门子毛坯切削循环（ADR-0190）→ 按同一套规则展开成直线段
            lines, end = _cycle95_back([x.strip() for x in m95.group(1).split(",")], sections, cur_xy, cur_tool, noses, line)
            out += lines
            cur_xy[0], cur_xy[2] = end
            continue
        if re.fullmatch(r"CYCLE97[78]\(.*\)", line):    # 西门子测量循环（ADR-0245）→ 同样的雷尼绍宏行（只认问渠写的参数）
            if None in cur_xy:
                raise ReleaseError(f"西门子测量循环回读：循环前测头位置不明：{line}")
            iso = _PR.sie_to_iso(line, cur_xy, _num)
            if iso is None:
                raise ReleaseError(f"西门子测量循环回读只认问渠写的参数：{line}")
            out.append(iso)
            continue
        mcy = re.fullmatch(r"(CYCLE8[12356])\((.*)\)", line)
        if mcy:                                  # 西门子钻孔循环（ADR-0106 F2；82 / 85 / 86 ADR-0289）→ FANUC G98 G81 / G82 / G83 / G85 / G89 / G86 / G76（只认问渠写的那种参数）
            out.append(_sie_drill_back(mcy.group(1), [x.strip() for x in mcy.group(2).split(",")], cur_xy, cur_f, line))
            out.append("G80")
            continue
        if re.fullmatch(r"TRANSMIT(\(\s*\d+\s*\))?", line):   # 车铣（ADR-0106 C2b）：端面、圆柱面变换 → FANUC G12.1 / G7.1；坐标在下面换
            trafo = ("transmit", None)              # TRANSMIT(n)：第 n 组变换（副主轴一侧，ADR-0192）
            out.append("G12.1")
            continue
        mtc = re.fullmatch(r"TRACYL\(\s*([-+]?\d+(?:\.\d*)?)\s*(?:,\s*\d+\s*)?\)", line)
        if mtc:
            trafo = ("tracyl", float(mtc.group(1)))
            out.append(f"G07.1 C{float(mtc.group(1)) / 2:g}")
            continue
        if line.startswith("FGROUP("):          # 四轴联动（ADR-0376）：FGROUP(X,Y,Z,A) 的 F 与 FANUC 合成速度同一算法，回读不另写
            continue
        if line == "TRAORI":                     # 五轴刀尖跟随（ADR-0106 C3a）→ G43.4
            out.append(f"G43.4 H{cur_tool:02d}")
            rtcp = True
            continue
        if line == "TRAFOOF":
            if trafo:
                out.append("G13.1" if trafo[0] == "transmit" else "G07.1 C0")
            elif rtcp:
                out.append("G49")
            trafo, rtcp = None, False
            continue
        if line == "DIAMOF" or (line in ("G17", "G19") and trafo):   # TRANSMIT / TRACYL 里的平面；外面的 G19 / G18 是分度铣，照留
            continue
        if "SUPA" in line:                       # 回机床 Z 零点
            out += ["G91 G28 Z0.0", "G90"]
            continue
        conv = []
        for w in line.split():
            if w.startswith("LIMS="):
                lims = w[5:]
                continue
            if w in ("DIAMON", "G71") or (w.startswith("D") and w[1:].isdigit()):
                continue
            if w in ("G0", "G1", "G2", "G3"):
                w = "G0" + w[1]
            elif re.fullmatch(r"G50[5-6]", w):     # 西门子第 5、6 个可设定零点 → FANUC G58、G59（ADR-0206）
                w = f"G{int(w[1:]) - 447}"
            elif w == "G33":
                w = "G32"
            elif w.startswith("K") and not re.search(r"(?<![A-Z\d.])G0?[23](?![.\d])", line):   # 车螺纹导程 K；圆弧的 K 是圆心（ADR-0361）
                w = "F" + w[1:]
            elif trafo and w[0] in "XY" and re.fullmatch(r"[-+]?\d+(?:\.\d*)?", w[1:]):
                v = float(w[1:])
                if w[0] == "X":                  # DIAMOF 下的半径 → 直径
                    w = f"X{2 * v:.6f}"
                else:                            # TRANSMIT：Y 就是虚拟 C（mm）；TRACYL：展开弧长 → 角度
                    w = f"C{v:.6f}" if trafo[0] == "transmit" else f"C{v * 360.0 / (math.pi * trafo[1]):.6f}"
            elif re.fullmatch(r"C\d+=[-+]?\d+(?:\.\d*)?", w):   # 副主轴 C 轴的名字带数字（如 C2=90，ADR-0192）
                w = "C" + w.split("=", 1)[1]
            elif w in ("G94", "G95") and lathe:              # 车床：西门子 G94 / G95 = FANUC 车床 G98 / G99
                w = "G98" if w == "G94" else "G99"
            elif w.startswith("T") and w[1:].isdigit() and lathe:
                w = f"T{int(w[1:]):02d}{int(w[1:]):02d}"
            elif w in ("M3", "M5", "M6", "M8", "M9"):
                w = "M0" + w[1]
            elif w in ("G41", "G42") and not lathe:      # 磨损模式刀补（ADR-0224）：西门子刀沿 D1 随 T，回读补成 FANUC 的 D 号 = 刀号
                conv += [w, f"D{cur_tool:02d}"]
                continue
            conv.append(w)
        if lims and any(c == "G96" for c in conv):
            out.append(f"G50 S{lims}")
            lims = None
        if conv:
            out.append(" ".join(conv))
    if tags:
        out[mark:] = [f"{x} {tag(prev)}" for x in out[mark:]]
    out.append("%")
    return "\n".join(out) + "\n"
