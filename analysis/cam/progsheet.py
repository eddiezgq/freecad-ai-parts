"""程序单要素（ADR-0163 第 5 节，书 33-③）：从放行的程序正文里抽坐标系号、刀具的 H / D 补偿号；毛坯尺寸、工件零点的文字。

都是从程序和设置里“读出来”的，不由人填、不估计：程序里没有的就不写（工艺卡上印“—”或“未知”）。"""

from __future__ import annotations

import re

_COMMENT = re.compile(r"\([^)]*\)|;.*$")
_WCS = re.compile(r"\bG(5[4-9](?:\.1\s*P\d+)?|5[0-9]{2})\b")
_WORD = re.compile(r"([A-Z])\s*(-?\d+(?:\.\d+)?)")


def _code(line: str) -> str:
    """去掉注释（括号、分号后面）的程序行，大写"""
    return _COMMENT.sub("", line).upper()


def work_coords(text: str) -> list[str]:
    """程序里用到的工件坐标系（G54–G59、G54.1 Pn、西门子 G505–G599），按出现顺序去重；没有 → []"""
    out: list[str] = []
    for line in str(text or "").splitlines():
        for m in _WCS.finditer(_code(line)):
            g = "G" + re.sub(r"\.1\s*P", ".1 P", m.group(1))
            if g.startswith("G5") and len(g) == 4 and not ("G54" <= g <= "G59" or "G505" <= g <= "G599"):
                continue
            if g not in out:
                out.append(g)
    return out


def offsets(text: str, *, lathe: bool) -> dict[int, dict[str, list[int]]]:
    """每把刀（刀号）在程序里用的补偿号 {刀号: {"H": [...], "D": [...]}}：
    铣（FANUC 一类）：T 之后的 H（G43 长度补偿）、D（G41 / G42 半径补偿）；西门子：T 之后的 D（刀沿，长度与半径都在里面）；
    车（FANUC 一类）：T 指令四位 Tttoo，后两位 oo 是刀补号（长度与刀尖半径共用），记在 D。
    程序里没出现的号不写。"""
    out: dict[int, dict[str, list[int]]] = {}
    cur: int | None = None

    def add(kind, n):
        if cur is None:
            return
        lst = out.setdefault(cur, {"H": [], "D": []})[kind]
        if n not in lst:
            lst.append(n)

    for line in str(text or "").splitlines():
        code = _code(line)
        for letter, val in _WORD.findall(code):
            if "." in val or val.startswith("-"):
                continue
            n = int(val)
            if letter == "T":
                if lathe and len(val) == 4:
                    cur = int(val[:2])
                    out.setdefault(cur, {"H": [], "D": []})
                    if int(val[2:]):
                        add("D", int(val[2:]))
                else:
                    cur = n
                    out.setdefault(cur, {"H": [], "D": []})
            elif letter == "H" and cur is not None:
                add("H", n)
            elif letter == "D" and cur is not None:
                add("D", n)
    return out


def _g(v) -> str:
    return f"{float(v):g}"


def stock_text(stock: dict | None, kind: str) -> str | None:
    """毛坯尺寸的文字：车 Ø 直径 × 长度；铣 长 × 宽 × 高（没给高度写“高未填”）；读不出 → None"""
    st = stock or {}
    try:
        if kind == "turn" and st.get("d") is not None:
            ln = float(st["z_right"]) - float(st["z_left"]) if st.get("z_right") is not None and st.get("z_left") is not None else None
            return f"Ø{_g(st['d'])} × {_g(ln)}" if ln is not None else f"Ø{_g(st['d'])} × 长度未填"
        if kind == "mill" and len(st.get("box") or []) == 4:
            x0, y0, x1, y1 = (float(v) for v in st["box"])
            h = st.get("height")
            return f"{_g(x1 - x0)} × {_g(y1 - y0)} × {_g(h)}" if h else f"{_g(x1 - x0)} × {_g(y1 - y0)} × 高未填"
    except (TypeError, ValueError, KeyError):
        return None
    return None


def zero_text(stock: dict | None, kind: str) -> str | None:
    """工件零点在毛坯上的位置（程序坐标的约定，analysis.cam 车、铣两种）：读不出 → None"""
    st = stock or {}
    if kind == "turn":
        zr = st.get("z_right")
        return f"X0 在轴线，Z0 在零件右端面（毛坯右端在 Z{_g(zr)}）" if zr is not None else "X0 在轴线，Z0 在零件右端面"
    if kind == "mill" and len(st.get("box") or []) == 4:
        x0, y0, x1, y1 = (float(v) for v in st["box"])
        top = st.get("top", 0.0)
        out = f"Z0 在上表面（毛坯顶面 Z{_g(top or 0.0)}）；毛坯 X {_g(x0)}～{_g(x1)}、Y {_g(y0)}～{_g(y1)}"
        return out + "；" + st["wcs_text"] if st.get("wcs_text") else out     # 设过工件坐标（ADR-0332）：车间照它对刀
    return None
