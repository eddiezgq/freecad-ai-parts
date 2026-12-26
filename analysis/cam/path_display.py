"""刀路显示（ADR-0325，对标清单 H4）：工序动作 → 逐段分类（快移 / 下刀 / 退刀 / 切削 / 孔加工），线框按它上色。纯函数。

坐标是程序坐标（倾斜面工序是平面坐标），调用方再换到模型坐标。线框的边与这里的段一一对应、顺序相同。
"""

from __future__ import annotations

import math

KINDS = ("rapid", "plunge", "retract", "cut", "hole", "axis")
TYPE_COLORS = {"rapid": (0.96, 0.62, 0.05), "plunge": (0.86, 0.18, 0.18), "retract": (0.58, 0.32, 0.80),
               "cut": (0.10, 0.42, 0.86), "hole": (0.13, 0.60, 0.30), "axis": (0.45, 0.45, 0.45)}
START_COLOR = (0.10, 0.75, 0.25)
# 按刀上色：12 色循环（色相均匀分开，深浅适中，白底黑底都看得清）
TOOL_COLORS = ((0.12, 0.47, 0.71), (1.00, 0.50, 0.05), (0.17, 0.63, 0.17), (0.84, 0.15, 0.16), (0.58, 0.40, 0.74),
               (0.55, 0.34, 0.29), (0.89, 0.47, 0.76), (0.50, 0.50, 0.50), (0.74, 0.74, 0.13), (0.09, 0.75, 0.81),
               (0.00, 0.30, 0.55), (0.60, 0.20, 0.00))
FEEDS = ("feed", "thread")
EPS = 1e-9


def _pt(m, z=None):
    return (float(m["x"]), float(m.get("y", 0.0)), float(m["z"] if z is None else z))


def classify_feed(a, b) -> str:
    """一段进给：陡于 45° 往下 = 下刀，陡于 45° 往上 = 退刀，其余 = 切削"""
    dz = b[2] - a[2]
    h = math.hypot(b[0] - a[0], b[1] - a[1])
    if abs(dz) > h + EPS:
        return "plunge" if dz < 0 else "retract"
    return "cut"


def segments(moves, rapids: bool = True) -> list[dict]:
    """→ [{"kind", "a", "b"}]（程序坐标）。rapids=False 时不出快移段（位置照样跟着走）"""
    out: list[dict] = []
    pos = None
    for m in moves or []:
        t = m.get("t")
        if t in ("drill", "tap"):
            top = _pt(m, m.get("r", m.get("safe", 5.0)) if t == "tap" else m.get("safe", 5.0))
            bot = _pt(m)
            out.append({"kind": "hole", "a": top, "b": bot})
            pos = top
            continue
        if t not in ("rapid",) + FEEDS:
            continue
        p = _pt(m)
        if pos is not None and math.dist(p, pos) > EPS:
            if t == "rapid":
                kind = "rapid"
            elif t == "thread":
                kind = "hole"
            else:
                kind = classify_feed(pos, p)
            if kind != "rapid" or rapids:
                out.append({"kind": kind, "a": pos, "b": p})
        pos = p
    return out


def start_point(segs) -> tuple | None:
    """第一段切削（或下刀、孔加工）的起点；没有返回 None"""
    for s in segs:
        if s["kind"] in ("cut", "plunge", "hole"):
            return s["a"]
    return None


def colors(kinds, mode: str = "type", tool_number: int = 1) -> list[tuple]:
    """每条边的颜色：type 按类型；tool 按刀号（整道工序一个颜色，快移仍用快移色、刀轴灰，好分出走空）"""
    tc = TOOL_COLORS[(max(int(tool_number or 1), 1) - 1) % len(TOOL_COLORS)]
    out = []
    for k in kinds:
        if mode == "tool" and k not in ("rapid", "axis"):
            out.append(tc)
        else:
            out.append(TYPE_COLORS[k])
    return out
