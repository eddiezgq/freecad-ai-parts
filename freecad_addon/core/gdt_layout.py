"""三维标注的版面（ADR-0164 第 13.1 节第 2 条）：把一条加工要求排成公差框格、基准符号、球标的线条和文字。

只算二维版面（单位：字高 = 1），不画图：FreeCAD 一侧（`fc/partreq_view.py`）把它放到标注面上。纯 Python，可单独测试。
符号按 ISO 1101 的图形画成线（不靠字体里有没有这些字符）；框格从左到右：特征符号、公差（Ø、值、/每长、修饰符）、基准。
三维里只写 ASCII 和符号（三维文字的字体不一定有中文）；中文名字在面板里看。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence

Seg = tuple[tuple[float, float], tuple[float, float]]
H = 1.6          # 框格高（字高 1）
CHAR_W = 0.62    # 等宽字符的宽（估算框格宽度用）
PAD = 0.3


def _circle(cx, cy, r, n=24, a0=0.0, a1=2 * math.pi) -> list[Seg]:
    pts = [(cx + r * math.cos(a0 + (a1 - a0) * i / n), cy + r * math.sin(a0 + (a1 - a0) * i / n)) for i in range(n + 1)]
    return list(itertools.pairwise(pts))


def _poly(pts) -> list[Seg]:
    return list(itertools.pairwise(pts))


def _arrow(x0, y0, x1, y1, head=0.25) -> list[Seg]:
    a = math.atan2(y1 - y0, x1 - x0)
    return [((x0, y0), (x1, y1)), ((x1, y1), (x1 - head * math.cos(a - 0.45), y1 - head * math.sin(a - 0.45))),
            ((x1, y1), (x1 - head * math.cos(a + 0.45), y1 - head * math.sin(a + 0.45)))]


def symbol(name: str, x: float, y: float, s: float = H) -> list[Seg]:
    """在格子 [x, x+s] × [y, y+s] 里画 ISO 1101 的特征符号。"""
    cx, cy, r = x + s / 2, y + s / 2, s * 0.3
    L, R, B, T = x + 0.2 * s, x + 0.8 * s, y + 0.2 * s, y + 0.8 * s
    if name == "straightness":
        return [((L, cy), (R, cy))]
    if name == "flatness":
        k = 0.15 * s
        return _poly([(L + k, y + 0.35 * s), (R + k * 0.3, y + 0.35 * s), (R - k * 0.3, y + 0.65 * s), (L - k * 0.3 + k, y + 0.65 * s),
                      (L + k, y + 0.35 * s)])
    if name == "circularity":
        return _circle(cx, cy, r)
    if name == "cylindricity":
        return _circle(cx, cy, r * 0.8) + [((cx - r * 1.2, B), (cx - r * 0.2, T)), ((cx + r * 0.2, B), (cx + r * 1.2, T))]
    if name == "profile_line":
        return _circle(cx, y + 0.3 * s, r * 1.1, n=16, a0=0, a1=math.pi)
    if name == "profile_surface":
        return _circle(cx, y + 0.3 * s, r * 1.1, n=16, a0=0, a1=math.pi) + [((cx - r * 1.1, y + 0.3 * s), (cx + r * 1.1, y + 0.3 * s))]
    if name == "parallelism":
        return [((L, B), (cx - 0.05 * s, T)), ((cx + 0.05 * s, B), (R, T))]
    if name == "perpendicularity":
        return [((L, B), (R, B)), ((cx, B), (cx, T))]
    if name == "angularity":
        return [((L, B), (R, B)), ((L, B), (R, T - 0.1 * s))]
    if name == "position":
        return _circle(cx, cy, r * 0.8) + [((L - 0.05 * s, cy), (R + 0.05 * s, cy)), ((cx, B - 0.05 * s), (cx, T + 0.05 * s))]
    if name in ("coaxiality", "concentricity"):
        return _circle(cx, cy, r) + _circle(cx, cy, r * 0.5)
    if name == "symmetry":
        return [((L + 0.1 * s, y + 0.3 * s), (R - 0.1 * s, y + 0.3 * s)), ((L, cy), (R, cy)),
                ((L + 0.1 * s, y + 0.7 * s), (R - 0.1 * s, y + 0.7 * s))]
    if name == "circular_runout":
        return _arrow(L, B, R, T)
    if name == "total_runout":
        return _arrow(L, B, cx, T) + _arrow(cx, B, R, T) + [((L, B), (cx, B))]
    raise ValueError(f"没有这个符号：{name}")


def _diameter(x: float, y: float) -> list[Seg]:
    """Ø：圆加一条斜线（宽 1）。"""
    return _circle(x + 0.5, y + 0.5, 0.33) + [((x + 0.12, y + 0.08), (x + 0.88, y + 0.92))]


def _ref_text(ref: str) -> list[tuple[str, bool]]:
    """基准格里的文字：B(M) → [("B", False), ("M", True)]（True 表示画圈）。"""
    if ref.endswith(")") and "(" in ref:
        base, mod = ref[:-1].split("(")
        return [(base, False), (mod, True)]
    return [(ref, False)]


class Layout:
    def __init__(self):
        self.lines: list[Seg] = []
        self.texts: list[tuple[float, float, str]] = []   # 左下角 x, y（基线下沿），文字；字高 1
        self.width = 0.0
        self.height = 0.0

    def text(self, x: float, y: float, s: str) -> float:
        self.texts.append((x, y, s))
        return len(s) * CHAR_W

    def box(self, x0, y0, x1, y1) -> None:
        self.lines += _poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])

    def circled(self, x: float, y: float, s: str) -> float:
        w = max(1.0, len(s) * CHAR_W) + 0.2
        self.lines += _circle(x + w / 2, y + 0.5, w / 2 + 0.05)
        self.text(x + 0.1, y, s)
        return w + 0.1

    def to_dict(self) -> dict:
        return {"lines": [[list(a), list(b)] for a, b in self.lines], "texts": [list(t) for t in self.texts],
                "width": self.width, "height": self.height}


def _num(v: float) -> str:
    return f"{v:g}"


def _frame_row(lay: Layout, y: float, sym: str | None, c: Mapping, tol: float, refs: Sequence[str]) -> float:
    x = 0.0
    if sym:
        lay.lines += symbol(sym, x, y)
        x += H
        lay.lines.append(((x, y), (x, y + H)))
    tx = x + PAD
    ty = y + (H - 1) / 2
    if c.get("zone") == "diameter":
        lay.lines += _diameter(tx, ty)
        tx += 1.35
    elif c.get("zone") == "sphere":
        tx += lay.text(tx, ty, "S")
        lay.lines += _diameter(tx, ty)
        tx += 1.35
    tx += lay.text(tx, ty, _num(tol) + (f"/{_num(c['per_length_mm'])}" if c.get("per_length_mm") else ""))
    for m in c.get("modifiers", []) if sym else []:
        tx += 0.15
        tx += lay.circled(tx, ty, m) if m in ("M", "L", "P", "F") else lay.text(tx, ty, m)
        if m == "P" and c.get("projected_length_mm"):
            tx += lay.text(tx, ty, _num(c["projected_length_mm"]))
    x = tx + PAD
    for ref in refs:
        lay.lines.append(((x, y), (x, y + H)))
        rx = x + PAD
        for t, ring in _ref_text(ref):
            rx += lay.circled(rx, ty, t) if ring else lay.text(rx, ty, t)
        x = rx + PAD
    return x


def direction_label(v: Sequence[float]) -> str:
    """宽度带方向的短写（ADR-0199）：坐标轴写 x、-y 等，其余写成 (a,b,c)；只用 ASCII（三维文字的字体没有中文）。"""
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    for i, name in enumerate("xyz"):
        if abs(abs(v[i]) / n - 1) < 1e-9:
            return ("-" if v[i] < 0 else "") + name
    return "(" + ",".join(_num(x) for x in v) + ")"


def _direction_box(lay: Layout, x: float, v: Sequence[float]) -> float:
    """框格右边另一个小框：箭头 + 方向（宽度带两平行面之间的距离沿这个方向量）。"""
    ty = (H - 1) / 2
    lay.lines += _arrow(x + PAD, H / 2, x + PAD + 1.0, H / 2)
    tx = x + PAD + 1.2
    tx += lay.text(tx, ty, direction_label(v))
    lay.box(x, 0, tx + PAD, H)
    return tx + PAD


def characteristic(c: Mapping, systems: Mapping[str, Sequence[str]] | None = None) -> Layout:
    """一条要求的版面：形位公差画框格（复合公差两行），其余写成一行文字；左边一个球标。"""
    systems = systems or {}
    lay = Layout()
    t = c["type"]
    if t == "geometric":
        refs = systems.get(c.get("datum_system", ""), [])
        if "refinement" not in c:
            w = _frame_row(lay, 0.0, c["symbol"], c, c["tolerance_mm"], refs)
            lay.box(0, 0, w, H)
            if c.get("zone_direction"):
                w = _direction_box(lay, w + PAD, c["zone_direction"])
            lay.width, lay.height = w, H
        else:
            # 复合公差（ISO 1101 组合公差带）：符号格跨两行，上格是 tolerance_mm，下格是 refinement
            low = c["refinement"]
            sub = Layout()
            w_up = _frame_row(sub, H, None, c, c["tolerance_mm"], refs)
            w_lo = _frame_row(sub, 0.0, None, c, low["tolerance_mm"], systems.get(low.get("datum_system", ""), []))
            for (x0, y0), (x1, y1) in sub.lines:
                lay.lines.append(((x0 + H, y0), (x1 + H, y1)))
            lay.texts += [(x + H, y, s_) for x, y, s_ in sub.texts]
            lay.lines += symbol(c["symbol"], 0, H / 2)
            w = H + max(w_up, w_lo)
            lay.box(0, 0, H, 2 * H)
            lay.box(H, H, H + w_up, 2 * H)
            lay.box(H, 0, H + w_lo, H)
            lay.width, lay.height = w, 2 * H
    else:
        lay.width = _text_line(lay, c)
        lay.height = H
    return lay


def _text_line(lay: Layout, c: Mapping) -> float:
    t = c["type"]
    y = (H - 1) / 2
    x = 0.0
    if t in ("size", "fit"):
        kind = c.get("size_kind")
        if kind == "diameter":
            lay.lines += _diameter(x, y)
            x += 1.35
        elif kind == "radius":
            x += lay.text(x, y, "R")
        x += lay.text(x, y, _num(c["nominal_mm"]))
        if t == "fit":
            x += lay.text(x + 0.2, y, c["fit"]) + 0.2
        else:
            up, lo = c["upper_mm"], c["lower_mm"]
            x += lay.text(x + 0.2, y, f"±{_num(up)}" if up == -lo else f"{up:+g}/{lo:+g}") + 0.2
        if c.get("envelope"):
            x += 0.15 + lay.circled(x + 0.15, y, "E")
    elif t == "roughness":
        # 去除材料的粗糙度符号：√ 加横线（ISO 1302 的图形，简化）
        lay.lines += [((x, y + 0.5), (x + 0.3, y)), ((x + 0.3, y), (x + 0.9, y + 1.2)), ((x + 0.9, y + 1.2), (x + 3.6, y + 1.2)),
                      ((x + 0.15, y + 0.25), (x + 0.6, y + 0.25))]
        x += 1.0
        val = f"Ra {_num(c['ra_um'])}" if "ra_um" in c else f"Rz {_num(c['rz_um'])}"
        if c.get("roughness_rule") == "max":
            val += " max"
        x += lay.text(x, y + 0.05, val)
    elif t == "allowance":
        x += lay.text(x, y, f"RMAG {c['rmag']}" if "rmag" in c else f"+{_num(c['allowance_mm'])}" + ("/side" if c.get("basis") == "per_side" else " dia"))
    elif t == "casting_tolerance":
        x += lay.text(x, y, f"DCTG {c['dctg']}" if "dctg" in c else f"CT {_num(c['tolerance_mm'])}")
    elif t == "general_tolerance":
        x += lay.text(x, y, str(c["standard"]))
    else:  # note：中文在面板看
        x += lay.text(x, y, "NOTE")
    lay.box(-PAD, 0, x + PAD, H)
    return x + PAD


def datum_symbol(label: str) -> Layout:
    """基准符号：方框里写字母，下面一条线连到实心三角（三角贴在基准要素上，原点在三角底边中点）。"""
    lay = Layout()
    w = max(1.0, len(label) * CHAR_W) + 2 * PAD
    y0 = 2.0
    lay.box(-w / 2, y0, w / 2, y0 + H)
    lay.text(-w / 2 + PAD, y0 + (H - 1) / 2, label)
    lay.lines += [((0, y0), (0, 0.6)), ((-0.5, 0), (0.5, 0)), ((-0.5, 0), (0, 0.6)), ((0.5, 0), (0, 0.6))]
    lay.width, lay.height = w, y0 + H
    return lay


def balloon(n: int) -> Layout:
    lay = Layout()
    s = str(n)
    r = max(0.9, len(s) * CHAR_W / 2 + 0.35)
    lay.lines += _circle(0, 0, r, n=32)
    lay.text(-len(s) * CHAR_W / 2, -0.5, s)
    lay.width = lay.height = 2 * r
    return lay
