"""面向组合夹具的零件设计（ADR-0260 S32）：零件照夹具来改——三只工艺耳放在哪，孔该改到哪个标准直径。

纯函数：不联网、不调 AI、不读写文件；数从规则表 design-for-fixture 来，由调用方给。零件边上哪里接得住耳，由调用方量好了传进来。
耳的底面同高、侧面沿坐标轴，让支承、压板、侧定位柱有地方落；夹紧时落没落在耳上，要看算出来的方案（redesign.on_added）。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

MOST = 36           # 最多拿多少个候选位置两两组合（多了隔着取）
PER_VOLUME = 60.0   # 加的料占零件体积多一成，抵重心余量几毫米的十倍


@dataclass(frozen=True)
class Lug:
    """一只工艺耳：板面上的中心 (x, y)，占的盒子（零件坐标）"""

    at: tuple[float, float]
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]

    @property
    def volume(self) -> float:
        return math.prod(b - a for a, b in zip(self.lo, self.hi, strict=True))


def margin(p: Sequence[Sequence[float]], c: Sequence[float]) -> float:
    """c 在凸多边形 p（顶点绕着排）里离最近的边多远；在外面是负的；三点一线是负无穷"""
    area = sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(p, (*p[1:], p[0]), strict=True))
    if abs(area) < 1.0:
        return -math.inf
    s = 1.0 if area > 0 else -1.0
    return min(s * ((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / math.dist(a, b) for a, b in zip(p, (*p[1:], p[0]), strict=True))


def stance(cands: Sequence[Lug], cog: Sequence[float], width: float, volume: float, margin_min: float) -> tuple[float, tuple[Lug, ...]] | None:
    """三只耳放哪：重心围在里面、离边远，用料少。返回 (分, 三只耳)；围不住重心返回 None"""
    some, best = list(cands)[::max(1, math.ceil(len(cands) / MOST))], None
    for t in itertools.combinations(some, 3):
        p = [q.at for q in t]
        if min(math.dist(a, b) for a, b in itertools.combinations(p, 2)) < 1.5 * width:
            continue
        m = margin(p, cog)
        if m < margin_min:
            continue
        k = m - PER_VOLUME * sum(q.volume for q in t) / volume
        if best is None or k > best[0] + 1e-9:
            best = (k, t)
    return best


def around(four: Sequence[Lug], cog: Sequence[float], volume: float, margin_min: float) -> float | None:
    """四只耳（左、下、右、上绕着排）的分，算法同 stance；有一个角凹进去、围不住重心返回 None"""
    p = [q.at for q in four]
    turn = [(b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) for a, b, c in zip(p, (*p[1:], p[0]), (*p[2:], *p[:2]), strict=True)]
    if min(turn) <= 0 <= max(turn) or (m := margin(p, cog)) < margin_min:
        return None
    return m - PER_VOLUME * sum(q.volume for q in four) / volume


def near_standard(d: float, sizes: Sequence[float], tol: float = 1e-3) -> float | None:
    """这个孔径改到哪个标准直径：最近的一个（一样近取小的）；本来就是标准的返回 None"""
    s = min(sizes, key=lambda q: (round(abs(q - d), 6), q))
    return None if abs(s - d) <= tol else float(s)


def share(before: float, after: float) -> float:
    """加的料占原来体积多少"""
    return (after - before) / before


def params(table: Mapping) -> dict:
    return {k: v["value"] for k, v in table["params"].items()}


def filled(hits: Sequence[float], length: float) -> float:
    """一条从外面伸进来的线，进了料又出来以后，还有多长落在零件里面的空处（孔、内腔）。hits：依次穿过表面的地方"""
    h = sorted(x for x in hits if x <= length)
    return sum((h[i + 1] if i + 1 < len(h) else length) - h[i] for i in range(1, len(h), 2))


@dataclass(frozen=True)
class Root:
    """加的料和零件相接的那个断面：中心、朝零件里的方向（沿坐标轴的单位矢量）、断面。
    断面：(宽, 高) 是矩形，高沿 up；(直径,) 是圆（轴端的方头按相接面积折成圆）。
    share：实际接上的断面占整个矩形的几成：(面积, 上下弯的抗弯模量, 左右弯的抗弯模量)，见 worn"""

    center: tuple[float, float, float]
    into: tuple[float, float, float]
    section: tuple[float, ...]
    share: tuple[float, float, float] = (1.0, 1.0, 1.0)


def _root_stress(r: Root, f: np.ndarray, m: np.ndarray, up: np.ndarray) -> np.ndarray:
    """断面上的合成应力（第四强度理论），f、m：每个工况传过断面的力、弯矩（n×3）。弯、拉、剪、扭各取断面上最大的一点相加，偏大"""
    ax, side = np.array(r.into), np.cross(up, r.into)
    axial, vs, vu = np.abs(f @ ax), f @ side, f @ up
    t, bs, bu = np.abs(m @ ax), np.abs(m @ side), np.abs(m @ up)      # bs：上下弯；bu：左右弯
    if len(r.section) == 1:
        d = r.section[0]
        s = 32 * np.hypot(bs, bu) / (math.pi * d**3) + 4 * axial / (math.pi * d**2)
        q = 16 * t / (math.pi * d**3) + 16 * np.hypot(vs, vu) / (3 * math.pi * d**2)
    else:
        w, h = r.section
        a, b = max(w, h) / 2, min(w, h) / 2
        ka, kb, kc = r.share
        s = 6 * bs / (w * h * h * kb) + 6 * bu / (h * w * w * kc) + axial / (w * h * ka)
        q = t * (3 * a + 1.8 * b) / (8 * a * a * b * b * min(ka, kb, kc)) + 1.5 * np.hypot(vs, vu) / (w * h * ka)
    return np.sqrt(s * s + 3 * q * q)


def worn(on: np.ndarray) -> tuple[float, float, float]:
    """断面只接上一部分时剩几成：on[i, j] 是宽、高方向等分格子接没接上。返回 (面积, 上下弯模量, 左右弯模量) 各占整个矩形的几成；
    模量绕接上那部分的形心算，取离得最远的一格。一格都没接上是 0"""
    if not on.any():
        return 0.0, 0.0, 0.0
    out = [float(on.mean())]
    for axis in (1, 0):                                                    # 先高（上下弯），后宽（左右弯）
        n = on.shape[axis]
        c = on.sum(1 - axis) / on.shape[1 - axis] / n                      # 每一条占整个断面多少
        x = (np.arange(n) + 0.5) / n
        m = float((c * x).sum() / c.sum())
        i = float((c * ((x - m) ** 2 + 1 / (12 * n * n))).sum())
        used = x[c > 0]
        out.append(min(1.0, i / max(float(used.max()) + 0.5 / n - m, m - float(used.min()) + 0.5 / n) * 6))
    return out[0], out[1], out[2]


def roots(rs: Sequence[Root], tips: Sequence[tuple[int, Sequence[float]]], cases: Sequence[Sequence[tuple[Sequence[float], Sequence[float]]]], up: Sequence[float], nu: float = 0.3) -> list[float]:
    """每个接缝断面的最大应力（MPa），载荷按给的大小算，没乘倍数（线性，乘几倍应力就几倍）。
    零件当刚体；每个支承点 tips：(接在哪个断面, 位置) 是一根从断面伸出来的悬臂，端头铰接（只传力，根部弯矩偏大）；
    载荷在各支承点之间按悬臂的刚度分（弯加剪加拉压）。弹性模量约掉了，不用给。cases：每个工况 [(力, 作用点), …]"""
    u = np.array(up, dtype=float)
    p = np.array([t for _, t in tips], dtype=float)
    o, blocks = p.mean(0), []
    for (k, _), t in zip(tips, p, strict=True):
        r = rs[k]
        ax, side = np.array(r.into, dtype=float), np.cross(u, r.into)
        n = max(float((np.array(r.center) - t) @ ax), 1e-3)
        w, h = r.section if len(r.section) == 2 else (r.section[0] * math.sqrt(3) / 2,) * 2          # 圆折成惯性矩差不多的方
        g = 1.0 / (2 * (1 + nu))
        bend = lambda b, d, n=n, w=w, h=h, g=g: 1.0 / (4 * n**3 / (b * d**3) + 1.2 * n / (g * w * h))
        blocks.append(w * h / n * np.outer(ax, ax) + bend(w, h) * np.outer(u, u) + bend(h, w) * np.outer(side, side))
    cross = lambda v: np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    js = [np.hstack([np.eye(3), -cross(t - o)]) for t in p]              # 刚体位移 → 支承点位移
    big = sum(j.T @ b @ j for j, b in zip(js, blocks, strict=True))
    f = np.array([[sum(q[0][i] for q in c) for i in range(3)] for c in cases], dtype=float)
    m = np.array([sum(np.cross(np.array(q[1], dtype=float) - o, q[0]) for q in c) for c in cases], dtype=float)
    x = np.linalg.solve(big, np.hstack([f, m]).T).T
    react = [x @ j.T @ b.T for j, b in zip(js, blocks, strict=True)]       # 每个支承点受的力
    out = []
    for i, r in enumerate(rs):
        mine = [(p[k], react[k]) for k, (q, _) in enumerate(tips) if q == i]
        if not mine:
            out.append(0.0)
            continue
        ft = sum(v for _, v in mine)
        mt = sum(np.cross(t - np.array(r.center), v) for t, v in mine)
        out.append(float(_root_stress(r, ft, mt, u).max()))
    return out


__all__ = ["Lug", "Root", "around", "filled", "margin", "near_standard", "params", "roots", "share", "stance", "worn"]
