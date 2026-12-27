"""刀路显示（ADR-0325，对标清单 H4）：工序动作 → 逐段分类（快移 / 下刀 / 退刀 / 切削 / 切入切出 / 孔加工），线框按它上色。纯函数。
ADR-0343：快移切成虚线节（dashes）；动作带 "lead" 标记 = 切入切出，带 "entry" 标记（斜线 / 螺旋下刀）= 下刀。
ADR-0354：带 "exit" 标记 = 退刀；车削（turn=True）不按方向判，没标记的进给都是切削（纵车往 −Z 走不是下刀）。

坐标是程序坐标（倾斜面工序是平面坐标），调用方再换到模型坐标。线框的边与这里的段一一对应、顺序相同。
"""

from __future__ import annotations

import math

KINDS = ("rapid", "plunge", "retract", "cut", "lead", "hole", "axis")
TYPE_COLORS = {"rapid": (0.96, 0.62, 0.05), "plunge": (0.86, 0.18, 0.18), "retract": (0.58, 0.32, 0.80),
               "cut": (0.10, 0.42, 0.86), "lead": (0.00, 0.72, 0.70), "hole": (0.13, 0.60, 0.30), "axis": (0.45, 0.45, 0.45)}
START_COLOR = (0.10, 0.75, 0.25)
# 按刀上色：12 色循环（色相均匀分开，深浅适中，白底黑底都看得清）
TOOL_COLORS = ((0.12, 0.47, 0.71), (1.00, 0.50, 0.05), (0.17, 0.63, 0.17), (0.84, 0.15, 0.16), (0.58, 0.40, 0.74),
               (0.55, 0.34, 0.29), (0.89, 0.47, 0.76), (0.50, 0.50, 0.50), (0.74, 0.74, 0.13), (0.09, 0.75, 0.81),
               (0.00, 0.30, 0.55), (0.60, 0.20, 0.00))
FEEDS = ("feed", "thread")
EPS = 1e-9
DASH_MM = 5.0        # 快移虚线一个周期（实 + 空）的名义长度
DASH_ON = 0.6        # 一个周期里实线占的比例
DASH_MIN = 1.0       # 短于它的快移画一节实线
DASH_CAP = 20000     # 一道工序虚线节数上限


def _pt(m, z=None):
    return (float(m["x"]), float(m.get("y", 0.0)), float(m["z"] if z is None else z))


def classify_feed(a, b) -> str:
    """一段进给：陡于 45° 往下 = 下刀，陡于 45° 往上 = 退刀，其余 = 切削"""
    dz = b[2] - a[2]
    h = math.hypot(b[0] - a[0], b[1] - a[1])
    if abs(dz) > h + EPS:
        return "plunge" if dz < 0 else "retract"
    return "cut"


def segments(moves, rapids: bool = True, turn: bool = False) -> list[dict]:
    """→ [{"kind", "a", "b"}]（程序坐标）。rapids=False 时不出快移段（位置照样跟着走）。
    turn=True（车削，ADR-0354）：没标记的进给一律算切削，不按 45° 规则判"""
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
            elif m.get("lead"):
                kind = "lead"
            elif m.get("entry"):
                kind = "plunge"
            elif m.get("exit"):
                kind = "retract"
            elif turn:
                kind = "cut"
            else:
                kind = classify_feed(pos, p)
            if kind != "rapid" or rapids:
                out.append({"kind": kind, "a": pos, "b": p})
        pos = p
    return out


def dash_period(segs) -> float:
    """一道工序快移虚线的周期：名义 5 mm；快移总长 / 上限节数更大时取它（ADR-0343）"""
    total = sum(math.dist(s["a"], s["b"]) for s in segs if s["kind"] == "rapid")
    return max(DASH_MM, total / DASH_CAP)


def dashes(a, b, period: float = DASH_MM) -> list[tuple]:
    """一段快移 → 虚线节 [(起, 终)]：节数 n = max(1, round(L / 周期))，每节长 L/n·0.6，从起点开始（ADR-0343）"""
    L = math.dist(a, b)
    if L < DASH_MIN:
        return [(tuple(a), tuple(b))]
    n = max(1, round(L / period))
    out = []
    for k in range(n):
        u0, u1 = k / n, (k + DASH_ON) / n
        out.append((tuple(a[i] + (b[i] - a[i]) * u0 for i in range(3)), tuple(a[i] + (b[i] - a[i]) * u1 for i in range(3))))
    return out


def start_point(segs) -> tuple | None:
    """第一段切削（或下刀、切入、孔加工）的起点；没有返回 None"""
    for s in segs:
        if s["kind"] in ("cut", "plunge", "lead", "hole"):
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
