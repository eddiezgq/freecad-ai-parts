"""大隈 OSP 加工中心（OSP-P200M / P200MA / P20M）的基本写法（ADR-0214，ADR-0106 E3）：问渠CAM 先按 FANUC 写法写好，
再按固定对照表逐行换成大隈写法；回读时按同一张表换回 FANUC 写法，交给 sim.parse 与仿真比。换不回来的写法一律报错。

依据：Okuma《OSP-P200M / OSP-P200MA / OSP-P20M Programming Manual》Pub No. 5228-E-R9（ME33-018-R10，2010-10；
网上转载的原厂手册，douglasrudd.com/manuals/Okuma-OSP-P200M-ProgManual.pdf；下面的 P-n 是手册页码）。

- `to_okuma(text)`：FANUC 写法 → 大隈写法（`postproc.render` 里 `postcfg.finish` 之后）。
- `to_fanuc(text)`：大隈写法 → FANUC 写法（回读前；行尾的 `(#Ln)` 行号标记跟着走）。
- `check_codes(text, extra_m)`：程序里每个 G、M 代码都要在手册代码表里且是本表用到的，否则不出。

车床（OSP-P200L / P20L，ADR-0216）：`lathe=True`。依据 Okuma《OSP-P200L / P20L Programming Manual》3rd Edition，Pub No. 5238-E-R2
（LE33-013-R3，2007-08；转载 douglasrudd.com/manuals/Okuma-OSP-P200L-Programming.pdf）。OSP-L 的 G21 是 ATC 原点返回、G32 是端面螺纹循环、
G71 / G76 是螺纹复合循环 / 自动倒圆，所以第一行模态整行换、车螺纹 G32 → G34（从当前位置单段车，P-102），回读换回。
"""

from __future__ import annotations

import re

# 手册代码表（P-262 起 G、P-269 起 M）里有、问渠CAM 会写的代码：代码 → 页码
CODES_G = {"0": "P-32", "1": "P-34", "2": "P-38", "3": "P-38", "15": "P-45", "17": "P-35", "18": "P-35", "19": "P-35",
           "21": "P-46", "30": "P-24", "40": "P-57", "41": "P-58", "42": "P-58", "53": "P-57", "56": "P-57", "71": "P-118",
           "80": "P-122", "84": "P-126", "90": "P-24", "91": "P-24", "94": "P-26", "95": "P-26"}
CODES_M = {"0": "P-269", "1": "P-269", "2": "P-2", "3": "P-54", "4": "P-54", "5": "P-54", "6": "P-55", "8": "P-269",
           "9": "P-269", "30": "P-2", "53": "P-105", "54": "P-105"}
MANUAL = "Okuma OSP-P200M Programming Manual 5228-E-R9"
# 车床手册（5238-E-R2）代码表（P-331 起 G、P-337 起 M）里有、问渠CAM 会写的代码：代码 → 页码（G02 / G03：P-26，I K 是起点到圆心的增量、按半径值，ADR-0373）
CODES_G_LATHE = {"0": "P-24", "1": "P-24", "2": "P-26", "3": "P-26", "34": "P-102", "40": "P-56", "41": "P-60", "42": "P-60", "50": "P-42", "95": "P-43", "96": "P-44",
                 "97": "P-44"}
CODES_M_LATHE = {"0": "P-47", "1": "P-47", "2": "P-47", "3": "P-47", "4": "P-47", "5": "P-47", "8": "P-337", "9": "P-337", "30": "P-47"}
MANUAL_LATHE = "Okuma OSP-P200L Programming Manual 5238-E-R2"
LATHE_MODAL = ("G21 G18 G40 G97 G99", "G40 G95")   # FANUC 车床第一行模态 → 大隈（G21 = ATC 原点返回，G99 → G95，G97 要带 S）
HOME = "G30 P1 (HOME POSITION 1, CHECK PARAMETER)"


class OkumaError(ValueError):
    pass


_TAG = re.compile(r"\s*\(#L\d+\)$")
_NUM = r"-?\d+(?:\.\d*)?"


def _split(line: str):
    """→ (顺序号前缀, 程序段, 行尾行号标记)"""
    s = line.strip()
    mt = _TAG.search(s)
    tail = mt.group(0) if mt else ""
    s = s[: len(s) - len(tail)]
    m = re.match(r"^(N\d+\s+)(.*)$", s)
    return (m.group(1), m.group(2), tail) if m else ("", s, tail)


def _is_comment(body: str) -> bool:
    return not body or (body.startswith("(") and body.endswith(")"))


def _word(body: str, a: str):
    m = re.search(rf"(?<![A-Z]){a}({_NUM})", re.sub(r"\([^)]*\)", "", body))
    return m.group(1) if m else None


def _fmt(v: float) -> str:
    s = f"{v:.4f}".rstrip("0")
    return s + "0" if s.endswith(".") else s


def _pitch(f: str, s: str) -> str:
    """FANUC 攻丝 F（mm/min）÷ S → 螺距；乘回去要逐字还原原来的 F，否则不出"""
    p = _fmt(float(f) / int(s))
    if _feed_back(p, s) != f:
        raise OkumaError(f"攻丝 F{f} ÷ S{s} 写成螺距后换不回原来的 F，不出（ADR-0214）")
    return p


def _feed_back(p: str, s: str) -> str:
    """螺距 × 转速，按 FANUC 写法的进给（1 位小数）写"""
    return f"{float(p) * int(s):.1f}"


_WCS = {f"G{54 + k}": f"G15 H{k + 1}" for k in range(6)}
_WCS_BACK = {v: k for k, v in _WCS.items()}


def _nose_t_lines(lines) -> set:
    """车床：换刀后（下一次换刀前）开了刀尖半径补偿 G41 / G42 的 T 行（ADR-0227）"""
    out, cur = set(), None
    for k, ln in enumerate(lines):
        body = _split(ln)[1]
        if re.fullmatch(r"T\d{4}", body):
            cur = k
        elif cur is not None and re.search(r"\bG4[12]\b", body):
            out.add(cur)
    return out


def to_okuma(text: str, lathe: bool = False) -> str:
    lines = text.rstrip("\n").split("\n")
    out, i, head_done, gline_done, z_now = [], 0, False, False, None
    nose_t = _nose_t_lines(lines) if lathe else set()
    while i < len(lines):
        pre, body, tail = _split(lines[i])
        if body == "%":
            i += 1
            continue
        m = re.match(r"^O(\d+)\s*(.*)$", body)
        if m and not head_done:                                  # P-3：O 后最多 4 位；程序名这一段不许有别的指令，注释另起一行
            if len(m.group(1)) > 4:
                raise OkumaError(f"大隈程序名 O 后最多 4 个字符（P-3），O{m.group(1)} 太长")
            out.append(f"{pre}O{m.group(1)}{tail}")
            if m.group(2):
                out.append(f"{m.group(2)}{tail}")
            head_done = True
            i += 1
            continue
        if _is_comment(body):
            out.append(lines[i])
            i += 1
            continue
        tok = body.split()
        if lathe:
            if i in nose_t:                                       # 刀尖半径补偿：T 码 6 位，刀尖半径补偿号 = 刀补号（P-46、P-60，ADR-0227）
                out.append(f"{pre}T{body[3:5]}{body[1:5]}{tail}")
                i += 1
                continue
            out.append(_lathe_line(pre, body, tail, gline_done))
            gline_done = gline_done or tok[0] == "G21"
            i += 1
            continue
        if not gline_done and tok[0] == "G21":                  # 第一行模态：G49 → G53（取消刀长补偿，P-57）；G21 是单位核对（P-46）
            out.append(pre + " ".join("G53" if t == "G49" else t for t in tok) + tail)
            gline_done = True
            i += 1
            continue
        if body in _WCS:                                        # P-45：G15 H 选工件坐标系；OSP 的 G54–G59 是各轴刀长补偿
            out.append(f"{pre}{_WCS[body]}{tail}")
            i += 1
            continue
        mt = re.fullmatch(r"M29 S(\d+)", body)
        if mt:                                                  # 攻丝：G95、G71 初始平面、G84 F螺距 M53、G80（停主轴）、S M03、G94
            nxt = [_split(lines[i + k]) if i + k < len(lines) else ("", "", "") for k in (1, 2)]
            if re.search(r"\bG74\b", nxt[0][1]):              # 左旋攻丝（ADR-0294）：这家的左旋写法没核对，不出
                raise OkumaError("大隈左旋攻丝（G74）的写法没按手册核对，不出：改右旋丝锥或换数控系统（ADR-0294）")
            m84 = re.fullmatch(r"(G9[89]) G84 X(\S+) Y(\S+) Z(\S+) R(\S+) F(\S+)", nxt[0][1])
            if not m84 or nxt[1][1] != "G80":
                raise OkumaError(f"大隈攻丝只认 M29 S / G98（G99）G84 X Y Z R F / G80 这一组：{body}")
            s = mt.group(1)
            ret, x, y, z, r, f = m84.groups()
            p = _pitch(f, s)
            if ret == "G98":
                if z_now is None:
                    raise OkumaError(f"攻丝前的 Z 不知道，初始平面定不了：{nxt[0][1]}")
                out += [f"{pre}G95{tail}", f"G71 Z{z_now}{tail}",
                        f"{nxt[0][0]}G84 X{x} Y{y} Z{z} R{r} F{p} M53{nxt[0][2]}"]
            else:
                out += [f"{pre}G95{tail}", f"{nxt[0][0]}G84 X{x} Y{y} Z{z} R{r} F{p} M54{nxt[0][2]}"]
                z_now = r
            out += [f"{nxt[1][0]}G80{nxt[1][2]}", f"S{s} M03{nxt[1][2]}", f"G94{nxt[1][2]}"]
            i += 3
            continue
        if body == "G91 G28 Z0.0":                              # P-24：回原点 G30 P；后面跟着的 G90 一起换掉
            out.append(f"{pre}{HOME}{tail}")
            if i + 1 < len(lines) and _split(lines[i + 1])[1] == "G90":
                i += 1
            z_now = None
            i += 1
            continue
        if "G43" in tok:                                        # P-57：Z 向刀长补偿 G56 Z H
            if not (_word(body, "Z") and re.search(r"\bH\d+\b", body)):
                raise OkumaError(f"大隈刀长补偿只按 G43 Z H 换成 G56 Z H（P-57）：{body}")
            tok = ["G56" if t == "G43" else t for t in tok]
            body = " ".join(tok)
        if re.search(r"\bG(44|49|54\.1)\b", body):
            raise OkumaError(f"{re.search(r'G(44|49|54.1)', body).group(0)} 在大隈 OSP 意思不同或还没按手册做（ADR-0214），程序不出：{body}")
        z = _word(body, "Z")
        if z is not None:
            z_now = z
        out.append(pre + body + tail)
        i += 1
    return "\n".join(out) + "\n"


def _lathe_line(pre: str, body: str, tail: str, gline_done: bool) -> str:
    """车床一行：第一行模态整行换（ADR-0216 第 2 条）；G32 → G34（P-102）；其余原样"""
    if not gline_done and body.split()[0] == "G21":
        if body != LATHE_MODAL[0]:
            raise OkumaError(f"大隈车床只认问渠车床程序的第一行模态 {LATHE_MODAL[0]}：{body}")
        return pre + LATHE_MODAL[1] + tail
    if re.search(r"\bG(21|18|31|33|34|35|98|99|7\d)\b", body):
        g = re.search(r"\bG(21|18|31|33|34|35|98|99|7\d)\b", body).group(0)
        raise OkumaError(f"{g} 在大隈 OSP-L 意思不同或还没按手册做（ADR-0216），程序不出：{body}")
    if re.search(r"(?<![A-Z(])[BCY]-?\d", re.sub(r"\([^)]*\)", "", body)):
        raise OkumaError(f"大隈车床只做了 X、Z 两轴车削，B 轴、C 轴、Y 轴的程序不出（ADR-0216）：{body}")
    return pre + " ".join("G34" if w == "G32" else w for w in body.split()) + tail


def _lathe_back(pre: str, body: str, tail: str, gline_done: bool) -> str:
    if not gline_done and body == LATHE_MODAL[1]:
        return pre + LATHE_MODAL[0] + tail
    mt = re.fullmatch(r"T(\d\d)(\d\d)(\d\d)", body)
    if mt:                                                         # 6 位 T（ADR-0227）：刀尖半径补偿号要等于刀补号
        if mt.group(1) != mt.group(3):
            raise OkumaError(f"刀尖半径补偿号与刀补号不同，问渠没这样写过：{body}")
        return f"{pre}T{mt.group(2)}{mt.group(3)}{tail}"
    if re.search(r"\bG(21|18|31|32|33|35|99)\b", body) or ("G34" in body.split() and _word(body, "E") is not None):
        raise OkumaError(f"这一段在大隈 OSP-L 上意思不同，换不回 FANUC 写法：{body}")
    return pre + " ".join("G32" if w == "G34" else w for w in body.split()) + tail


def to_fanuc(text: str, lathe: bool = False) -> str:
    """to_okuma 的逆：换回 FANUC 写法（回读用）"""
    lines = text.rstrip("\n").split("\n")
    out, i, head_done, gline_done = [], 0, False, False
    while i < len(lines):
        pre, body, tail = _split(lines[i])
        m = re.fullmatch(r"O(\w+)", body)
        if m and not head_done:
            nb = _split(lines[i + 1])[1] if i + 1 < len(lines) else ""
            if nb.startswith("(") and nb.endswith(")"):
                out.append(f"{pre}O{m.group(1)} {nb}{tail}")
                i += 2
            else:
                out.append(lines[i])
                i += 1
            head_done = True
            continue
        if _is_comment(body):
            out.append(lines[i])
            i += 1
            continue
        tok = body.split()
        if lathe:
            out.append(_lathe_back(pre, body, tail, gline_done))
            gline_done = gline_done or body == LATHE_MODAL[1]
            i += 1
            continue
        if not gline_done and tok[0] == "G21":
            out.append(pre + " ".join("G49" if t == "G53" else t for t in tok) + tail)
            gline_done = True
            i += 1
            continue
        if body in _WCS_BACK:
            out.append(f"{pre}{_WCS_BACK[body]}{tail}")
            i += 1
            continue
        if body == "G95":                                       # 攻丝一组
            grp = [_split(lines[i + k]) if i + k < len(lines) else ("", "", "") for k in range(6)]
            off = 1 if re.fullmatch(rf"G71 Z{_NUM}", grp[1][1]) else 0
            g84, g80, sm3, g94 = grp[1 + off], grp[2 + off], grp[3 + off], grp[4 + off]
            m84 = re.fullmatch(r"G84 X(\S+) Y(\S+) Z(\S+) R(\S+) F(\S+) (M5[34])", g84[1])
            ms = re.fullmatch(r"S(\d+) M03", sm3[1])
            if not m84 or g80[1] != "G80" or not ms or g94[1] != "G94" or (m84.group(6) == "M53") != bool(off):
                raise OkumaError(f"大隈攻丝这一组换不回 FANUC 写法：{g84[1]}")
            x, y, z, r, p, mret = m84.groups()
            s = ms.group(1)
            f = _feed_back(p, s)
            ret = "G98" if mret == "M53" else "G99"
            out += [f"{pre}M29 S{s}{tail}", f"{g84[0]}{ret} G84 X{x} Y{y} Z{z} R{r} F{f}{g84[2]}", f"{g80[0]}G80{g80[2]}"]
            i += 5 + off
            continue
        if body == HOME:
            out += [f"{pre}G91 G28 Z0.0{tail}", f"G90{tail}"]
            i += 1
            continue
        if re.search(r"\bG(43|44|49|54|55|57|58|59)\b", body):
            raise OkumaError(f"这一段在大隈 OSP 上意思不同，换不回 FANUC 写法：{body}")
        if "G56" in tok:
            body = " ".join("G43" if t == "G56" else t for t in tok)
        out.append(pre + body + tail)
        i += 1
    return "\n".join(out) + "\n"


def check_codes(text: str, extra_m=(), lathe: bool = False) -> None:
    """大隈程序里的 G、M 代码都要在手册表里（CODES_G、CODES_M；车床 CODES_G_LATHE、CODES_M_LATHE；配置换刀前后动作里的 M 代码也认），否则不出"""
    body = "\n".join(re.sub(r"\([^)]*\)", "", ln) for ln in text.split("\n"))

    def norm(c: str) -> str:
        a, _, b = c.partition(".")
        return str(int(a)) + (f".{b}" if b else "")

    codes_g, codes_m = (CODES_G_LATHE, CODES_M_LATHE) if lathe else (CODES_G, CODES_M)
    have_m = set(codes_m) | {norm(m) for m in extra_m}
    bad_g = sorted({norm(g) for g in re.findall(r"\bG(\d+(?:\.\d)?)", body) if norm(g) not in codes_g}, key=float)
    bad_m = sorted({norm(m) for m in re.findall(r"\bM(\d+)", body)} - have_m, key=float)
    if bad_g or bad_m:
        miss = "、".join([f"G{g}" for g in bad_g] + [f"M{m}" for m in bad_m])
        raise OkumaError(f"大隈程序里有手册代码表外（或还没按手册做）的 {miss}，程序不出（{'ADR-0216' if lathe else 'ADR-0214'}）")
    if re.search(r"\b[ONGM]\d+\.", body.replace("G54.1", "")):
        raise OkumaError("大隈 O、N、G、M 不许带小数点（P-18），程序不出")
