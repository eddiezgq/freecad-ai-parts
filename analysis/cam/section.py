"""在制毛坯的剖切与测量（ADR-0238，对标清单 F8）。纯函数，只用 Z 向 dexel 射线（三轴铣削仿真里一直准确的那组）。

- `section(dx, axis, c)`：用垂直于 X / Y / Z 轴、坐标为 c 的平面剖切毛坯 → 平面里的材料格子（布尔栅格，格宽 = 网格间距 h）
  与边界线段（格子边，按程序坐标）；
- `probe(dx, x, y)`：竖直量 (x, y) 处的材料区间（从下到上，每段 [z0, z1]）——毛坯厚度、台阶高度、通没通；
- `compare_section(stock, part, axis, c)`：毛坯、零件两张剖面一起算 → 留料（毛坯有、零件没有）、过切（零件有、毛坯没有）的格子，
  以及剖面里每根竖线上最多还留多少料、最深过切多少（按 Z 向区间精确算，不受栅格影响）。
剖面平面落在两排射线之间时取最近的一排（离真平面不超过 h/2，结果里写出实际用的坐标）。
"""

from __future__ import annotations

import numpy as np

AXES = "XYZ"


class SectionError(ValueError):
    pass


def _intervals(dx, i, j):
    """Z 向第 (i, j) 根射线上的材料区间 [(s, e), ..]（升序）"""
    S, E = dx.S[2][i, j], dx.E[2][i, j]
    ok = ~np.isnan(S)
    return sorted(zip(S[ok].tolist(), E[ok].tolist(), strict=True))


def _index(dx, k, c):
    i = int(np.floor((c - dx.lo[k]) / dx.h))
    if not 0 <= i < dx.n[k]:
        raise SectionError(f"剖切位置 {AXES[k]} = {c:g} 在毛坯网格外（{dx.lo[k]:g} … {dx.hi[k]:g}）")
    return i


def probe(dx, x: float, y: float) -> list[tuple[float, float]]:
    """(x, y) 处竖直方向的材料区间（取最近的 Z 向射线，离 (x, y) 不超过 h/√2）"""
    return _intervals(dx, _index(dx, 0, x), _index(dx, 1, y))


def section(dx, axis: str, c: float) -> dict:
    """剖面 → {"axis", "c"（实际用的坐标）, "u", "v"（平面里的两根轴名）, "u0", "v0", "h", "cells"（布尔 (nu, nv)）,
    "edges"（[(u1, v1, u2, v2), ..] 材料边界的格子边）, "area_mm2"}"""
    axis = axis.upper()
    if axis not in AXES:
        raise SectionError(f"剖切平面要垂直于 X、Y 或 Z 轴（现在 {axis!r}）")
    k = AXES.index(axis)
    h = float(dx.h)
    i = _index(dx, k, c)
    cc = float(dx.c[k][i])
    nz = int(dx.n[2])
    if axis == "Z":
        S, E = dx.S[2], dx.E[2]
        with np.errstate(invalid="ignore"):
            cells = np.any((S <= cc) & (cc < E), axis=-1)
        u, v, u0, v0 = "X", "Y", float(dx.lo[0]), float(dx.lo[1])
    else:
        other = 1 - k                                     # X 剖：平面里是 (Y, Z)；Y 剖：(X, Z)
        n_o = int(dx.n[other])
        cells = np.zeros((n_o, nz), bool)
        zc = dx.c[2]
        for j in range(n_o):
            ii, jj = (i, j) if k == 0 else (j, i)
            for s, e in _intervals(dx, ii, jj):
                cells[j] |= (zc >= s) & (zc < e)
        u, v, u0, v0 = AXES[other], "Z", float(dx.lo[other]), float(dx.lo[2])
    return {"axis": axis, "c": cc, "u": u, "v": v, "u0": u0, "v0": v0, "h": h, "cells": cells,
            "edges": edges(cells, u0, v0, h), "area_mm2": float(cells.sum()) * h * h}


def edges(cells: np.ndarray, u0: float, v0: float, h: float) -> list[tuple[float, float, float, float]]:
    """布尔栅格的边界：材料格与空格（或栅格外）之间的格子边"""
    p = np.pad(cells, 1)
    out = []
    du = p[1:, 1:-1] != p[:-1, 1:-1]                     # 竖边：第 a 条（a = 0 … nu）位于 u0 + a·h
    for a, b in zip(*np.nonzero(du), strict=True):
        out.append((u0 + a * h, v0 + b * h, u0 + a * h, v0 + (b + 1) * h))
    dv = p[1:-1, 1:] != p[1:-1, :-1]
    for a, b in zip(*np.nonzero(dv), strict=True):
        out.append((u0 + a * h, v0 + b * h, u0 + (a + 1) * h, v0 + b * h))
    return out


def _diff(a, b):
    """区间集 a 减去区间集 b → 剩下的区间"""
    out = []
    for s, e in a:
        cur = [(s, e)]
        for bs, be in b:
            nxt = []
            for cs, ce in cur:
                if be <= cs or bs >= ce:
                    nxt.append((cs, ce))
                    continue
                if bs > cs:
                    nxt.append((cs, bs))
                if be < ce:
                    nxt.append((be, ce))
            cur = nxt
        out += cur
    return [(s, e) for s, e in out if e - s > 1e-12]


def compare_section(stock, part, axis: str, c: float) -> dict:
    """毛坯与零件（同一网格的 dexel）在同一剖面上比 → {"stock", "part": section(..), "left"（留料格）, "gouge"（过切格）,
    "left_max_mm", "gouge_max_mm"（剖面里竖线上最厚的一段留料 / 过切，按 Z 向区间精确算）, "left_at", "gouge_at"（那根竖线的 (x, y)）}"""
    if not (np.allclose(stock.lo, part.lo) and np.allclose(stock.hi, part.hi) and stock.h == part.h):
        raise SectionError("毛坯与零件的 dexel 网格不一样，不能比")
    a, b = section(stock, axis, c), section(part, axis, c)
    k = AXES.index(a["axis"])
    i = _index(stock, k, c)
    lines = ([(i, j) for j in range(int(stock.n[1 - k]))] if k < 2 else
             [(ii, jj) for ii in range(int(stock.n[0])) for jj in range(int(stock.n[1]))])
    if k == 1:
        lines = [(j, i) for j in range(int(stock.n[0]))]
    best = {"left": (0.0, None), "gouge": (0.0, None)}
    for ii, jj in lines:
        s_iv, p_iv = _intervals(stock, ii, jj), _intervals(part, ii, jj)
        for key, rem in (("left", _diff(s_iv, p_iv)), ("gouge", _diff(p_iv, s_iv))):
            if k == 2:                                  # 水平剖面：只看穿过剖切高度的那一段
                rem = [(s, e) for s, e in rem if s <= a["c"] < e]
            t = max((e - s for s, e in rem), default=0.0)
            if t > best[key][0]:
                best[key] = (t, (float(stock.c[0][ii]), float(stock.c[1][jj])))
    return {"stock": a, "part": b, "left": a["cells"] & ~b["cells"], "gouge": b["cells"] & ~a["cells"],
            "left_max_mm": best["left"][0], "left_at": best["left"][1],
            "gouge_max_mm": best["gouge"][0], "gouge_at": best["gouge"][1]}
