"""典型零件案例的装配图（ADR-0260 S6a）：从语料结果（examples/fixtures/auto/<零件>_auto.json，不重跑搜索）画零件 + 孔系底板 + 元件。
    PYTHONPATH=. python3 tools/fixture_m1/render_case.py <STEP 目录> <输出目录> <零件> …
零件按 STEP 真几何剖分（指纹核对）；元件按各自的参数画（自研压板按族参数画板体、螺柱、螺母、阶梯脚和后端支承，支承钉、销画圆柱，
V 形块画 V 槽，孔系底板画真孔位），按角色着色；软件光栅化（深度缓冲、超采样抗锯齿、
半球环境光 + 主光 + 高光、轮廓线），不靠 OpenGL。只画、不判。
"""
from __future__ import annotations

import hashlib
import itertools
import json
import re
import sys
import textwrap
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_topology as RT

from engine.fixture import assemble as A
from engine.fixture import boardmount as BM
from engine.fixture import endparts as EP
from engine.fixture import family as F
from tools.fixture_m1 import board as BD
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import run_job as J
from tools.fixture_m1 import small_bricks as SB

plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "WenQuanYi Zen Hei", "DejaVu Sans"]
COL = {"adapter": (0.60, 0.63, 0.67), "part": (0.82, 0.84, 0.87), "plate": (0.30, 0.32, 0.35), "table": (0.72, 0.74, 0.76), "vise": (0.27, 0.36, 0.47), "hole": (0.10, 0.11, 0.12),
       "support": (0.36, 0.60, 0.46), "locate": (0.90, 0.56, 0.22), "clamp": (0.24, 0.44, 0.74), "aux": (0.66, 0.44, 0.74),
       "bolt": (0.62, 0.60, 0.55)}
ROLE_OF_PIECE = {"board": "locate", "pin": "locate", "support": "support", "vblock": "locate", "stop": "locate",
                 "clamp": "clamp"}
NAME = {"wqls_l": "缝纫机机壳下件", "wq_lowershaft": "缝纫机下轴", "wq_takeuplever": "缝纫机挑线杆"}


def box_tris(lo, hi):
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    v = np.array([(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)], dtype=float)
    q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return np.array([[v[a], v[b], v[c]] for a, b, c, d in q] + [[v[a], v[c], v[d]] for a, b, c, d in q])


def raster(P, rgb, R, W, H, ss=2):
    """同 render_topology.raster，另加半球环境光和按深度跳变描的轮廓线（看得出零件和元件的边）"""
    Wp, Hp = W * ss, H * ss
    V = P @ R.T
    lo, hi = V[..., :2].reshape(-1, 2).min(0), V[..., :2].reshape(-1, 2).max(0)
    s = 0.90 * min(Wp / (hi[0] - lo[0]), Hp / (hi[1] - lo[1]))
    c = (lo + hi) / 2
    X2, Y2, Z = (V[..., 0] - c[0]) * s + Wp / 2, Hp / 2 - (V[..., 1] - c[1]) * s, V[..., 2]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    nc = n @ R.T
    nc *= np.where(nc[:, 2:3] < 0, -1.0, 1.0)            # 背面朝相机的三角形按正面着色（剖分方向不一）
    L = np.array([0.30, 0.50, 0.81])
    L /= np.linalg.norm(L)
    hv = (L + np.array([0, 0, 1.0])) / np.linalg.norm(L + np.array([0, 0, 1.0]))
    up = (np.array([0, 0, 1.0]) @ R.T)
    amb = 0.62 + 0.38 * (nc @ up)                         # 半球环境光：朝上的面亮些
    lam = np.clip(nc @ L, 0, 1)
    spec = np.clip(nc @ hv, 0, 1) ** 48
    col = np.clip(rgb * (0.30 * amb + 0.55 * lam)[:, None] + 0.20 * spec[:, None], 0, 1)
    yy = np.linspace(0, 1, Hp)[:, None, None]
    img = np.ones((Hp, Wp, 3)) * (np.array([0.985, 0.988, 0.993]) * (1 - yy) + np.array([0.90, 0.915, 0.935]) * yy)
    zb = np.full((Hp, Wp), -np.inf)
    for t in np.argsort(Z.mean(1)):
        x, y, z = X2[t], Y2[t], Z[t]
        x0, x1 = int(max(np.floor(x.min()), 0)), int(min(np.ceil(x.max()), Wp - 1))
        y0, y1 = int(max(np.floor(y.min()), 0)), int(min(np.ceil(y.max()), Hp - 1))
        if x1 < x0 or y1 < y0:
            continue
        d = (y[1] - y[2]) * (x[0] - x[2]) + (x[2] - x[1]) * (y[0] - y[2])
        if abs(d) < 1e-12:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        w0 = ((y[1] - y[2]) * (gx - x[2]) + (x[2] - x[1]) * (gy - y[2])) / d
        w1 = ((y[2] - y[0]) * (gx - x[2]) + (x[0] - x[2]) * (gy - y[2])) / d
        w2 = 1 - w0 - w1
        m = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        if not m.any():
            continue
        zz = w0 * z[0] + w1 * z[1] + w2 * z[2]
        sub = zb[y0:y1 + 1, x0:x1 + 1]
        m &= zz > sub
        sub[m] = zz[m]
        img[y0:y1 + 1, x0:x1 + 1][m] = col[t]
    fin = np.isfinite(zb)
    zf = np.where(fin, zb, zb[fin].min() - 50 if fin.any() else 0)
    jump = np.zeros_like(zf, dtype=bool)                  # 轮廓线：相邻像素深度跳变大于零件尺寸的千分之几
    tol = 0.004 * (zf[fin].max() - zf[fin].min() + 1e-9) if fin.any() else 1.0
    jump[:, 1:] |= np.abs(np.diff(zf, axis=1)) > tol
    jump[1:, :] |= np.abs(np.diff(zf, axis=0)) > tol
    img[jump] = img[jump] * 0.35
    return img.reshape(H, ss, W, ss, 3).mean((1, 3))


def _tri_fan(ring, flip=False):
    """凸多边形（逆时针）三角化"""
    out = [[ring[0], ring[k], ring[k + 1]] for k in range(1, len(ring) - 1)]
    return [[a, c, b] for a, b, c in out] if flip else out


def _earclip(poly):
    """简单多边形（逆时针）耳切三角化，V 形块截面这种凹多边形用"""
    idx, out = list(range(len(poly))), []
    cross = lambda a, b, c: (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    guard = 0
    while len(idx) > 3 and guard < 500:
        guard += 1
        for k in range(len(idx)):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
            a, b, c = poly[i0], poly[i1], poly[i2]
            if cross(a, b, c) <= 1e-9:
                continue
            if any(cross(a, b, poly[j]) > 0 and cross(b, c, poly[j]) > 0 and cross(c, a, poly[j]) > 0
                   for j in idx if j not in (i0, i1, i2)):
                continue
            out.append((i0, i1, i2))
            idx.pop(k)
            break
    out.append(tuple(idx))
    return out


def prism(poly, z0, z1, frame=((0.0, 0.0), (1.0, 0.0))):
    """二维截面 poly（局部 u、v，逆时针）沿 z 拉伸；frame = (原点 xy, u 方向单位向量)"""
    (ox, oy), (ux, uy) = frame
    w = [(ox + p[0] * ux - p[1] * uy, oy + p[0] * uy + p[1] * ux) for p in poly]
    tri = []
    for a, b, c in _earclip(list(poly)):
        tri.append([(*w[a], z1), (*w[b], z1), (*w[c], z1)])
        tri.append([(*w[a], z0), (*w[c], z0), (*w[b], z0)])
    n = len(w)
    for k in range(n):
        p0, p1 = w[k], w[(k + 1) % n]
        tri.append([(*p0, z0), (*p1, z0), (*p1, z1)])
        tri.append([(*p0, z0), (*p1, z1), (*p0, z1)])
    return np.array(tri, dtype=float)


def cylinder(cx, cy, z0, z1, r, n=28):
    return prism([(r * np.cos(2 * np.pi * k / n), r * np.sin(2 * np.pi * k / n)) for k in range(n)], z0, z1, ((cx, cy), (1.0, 0.0)))


def tube(cx, cy, z0, z1, r0, r1, n=96, slit=0.0, turn=0.0):
    """一圈墙：内半径 r0、外半径 r1；slit：剖成两半，缝多宽；turn：缝的方向（度）"""
    if slit:
        out = []
        for s in (1, -1):
            i, o = (np.linspace(np.arcsin(slit / 2 / r), np.pi - np.arcsin(slit / 2 / r), n // 2 + 1) for r in (r0, r1))
            P = [[(r * np.cos(t), s * r * np.sin(t)) for t in a] for r, a in ((r0, i), (r1, o))]
            out += [prism([P[0][k], P[1][k], P[1][k + 1], P[0][k + 1]][::s], z0, z1, ((cx, cy), (np.cos(np.radians(turn)), np.sin(np.radians(turn))))) for k in range(n // 2)]
        return np.concatenate(out)
    a = [(np.cos(2 * np.pi * k / n), np.sin(2 * np.pi * k / n)) for k in range(n + 1)]
    return np.concatenate([prism([(r0 * p[0], r0 * p[1]), (r1 * p[0], r1 * p[1]), (r1 * q[0], r1 * q[1]), (r0 * q[0], r0 * q[1])], z0, z1, ((cx, cy), (1.0, 0.0))) for p, q in itertools.pairwise(a)])


def hexprism(cx, cy, z0, z1, af):
    r = af / np.sqrt(3)
    return prism([(r * np.cos(np.pi / 3 * k + np.pi / 6), r * np.sin(np.pi / 3 * k + np.pi / 6)) for k in range(6)], z0, z1,
                 ((cx, cy), (1.0, 0.0)))


def _bx(b):
    return tuple(b[0]), tuple(b[1])


STRAP_ID = re.compile(r"cs[hs]-m(\d+)-([\d.]+)x([\d.]+)x([\d.]+)-a([\d.]+)-z([\d.]+)-")


def series_strap(d, L, W, t, a, z, center, rot, boxes):
    """系列压板（族 clamp_strap_series，ADR-0260 S16）：板体带长槽、鼻端窄条和凸台、螺柱螺母、调高螺钉和锁紧螺母、平顶垫块（或支承钉）。
    长槽、鼻端按规则表的外形画，螺钉、垫块照拼装给的包络"""
    s = next(q for q in F.STRAP_SERIES[d] if F.series_length(d, q) == L and q.width == W)
    u = (np.cos(np.radians(rot)), np.sin(np.radians(rot)))
    fr, zb, land = (center[:2], u), z + F.LAND_H_MM, F.LAND_MM[d]
    loc = lambda p: ((p[0] - center[0]) * u[0] + (p[1] - center[1]) * u[1], -(p[0] - center[0]) * u[1] + (p[1] - center[1]) * u[0])
    at = lambda x: (center[0] + x * u[0], center[1] + x * u[1])
    rect = lambda x0, x1, y0, y1: [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    out, xr, yc, nw = [], L / 2, 0.0, 0.0
    flat = [b for b in boxes if abs(b[0][2] - zb) < 0.06 and abs(b[1][2] - zb - t) < 0.06]
    if len(flat) == 2:                                    # 鼻端窄条照拼装给的位置（可偏一侧）
        nose = max(flat, key=lambda b: loc([(b[0][k] + b[1][k]) / 2 for k in (0, 1)])[0])
        (x0, y0), (x1, y1) = loc(nose[0]), loc(nose[1])
        xr, yc, nw = min(x0, x1), (y0 + y1) / 2, abs(y1 - y0)
        out.append(("clamp", prism(rect(xr, L / 2, yc - nw / 2, yc + nw / 2), zb, zb + t, fr)))
    tip = L / 2 - land / 2                                # 压紧点
    sl, r = (d + 2.0) / 2, (d + 2.0) / 2
    s0, s1 = tip - s.a1 - r, tip - s.a0 + d + r           # 长槽两端（往鼻端多出 d 供后退）
    for q in (rect(-L / 2, s0, -W / 2, W / 2), rect(s1, xr, -W / 2, W / 2), rect(s0, s1, -W / 2, -sl), rect(s0, s1, sl, W / 2)):
        out.append(("clamp", prism(q, zb, zb + t, fr)))
    lw = F.LAND_W_MM[d] / 2
    out.append(("clamp", prism(rect(L / 2 - land, L / 2, yc - lw, yc + lw), z, zb, fr)))
    af, nut = F.ISO4032_NUT[d]
    top = lambda x: max((b[1][2] for b in boxes if abs(b[0][2] - zb - t) < 0.06 and abs(loc([(b[0][k] + b[1][k]) / 2 for k in (0, 1)])[0] - x) < 0.5), default=zb + t + nut)
    (bx, by), xh = at(tip - a), tip - s.c
    hx, hy = at(xh)
    out.append(("bolt", cylinder(bx, by, 0.0, top(tip - a), d / 2)))
    out.append(("bolt", hexprism(bx, by, zb + t, zb + t + nut, af)))
    foot = next(b for b in boxes if abs(b[1][2] - zb) < 0.06 and abs(b[1][0] - b[0][0] - s.heel) < 0.1 and abs(b[1][1] - b[0][1] - s.heel) < 0.1)
    out.append(("bolt", cylinder(hx, hy, foot[0][2], top(xh), s.heel / 2)))
    out.append(("bolt", hexprism(hx, hy, zb + t, zb + t + 0.5 * s.heel, 1.5 * s.heel)))
    for b0, b1 in boxes:                                  # 平顶垫块
        if b0[2] < 0.01 and abs(b1[2] - foot[0][2]) < 0.02 and min(b1[0] - b0[0], b1[1] - b0[1]) > 1.5 * s.heel:
            out.append(("support", box_tris(b0, b1)))
    if 0.5 < foot[0][2] < 24.5:                           # 顶在支承钉上
        out.append(("support", cylinder(hx, hy, 0.0, foot[0][2], 8.5 if d == 8 else 11.0)))
    return out


def strap(cid, center, rot, boxes, pad_h, heel=True, rear=False):
    """自研压板（族 clamp_strap_heel）按它自己的参数画：板体（长 × 宽 × 厚，底面比压紧点高一个凸台）、鼻端底面凸台（R9）、螺柱、六角螺母、
    后端阶梯脚、脚下的支承钉（和等高支承；rear：窄等高支承，顺着压板往后排，ADR-0260 S11）。参数从元件 id 读（族生成 id 时把这些写进去了），后端脚取拼装给的包络"""
    m = STRAP_ID.search(cid)
    if m is None:
        return None
    d, L, W, t, a, z = (float(v) for v in m.groups())
    if ".css-" in cid:
        return series_strap(int(d), L, W, t, a, z, center, rot, boxes)
    u = (np.cos(np.radians(rot)), np.sin(np.radians(rot)))
    out = []
    land, zb, yc = F.LAND_MM[int(d)], z + F.LAND_H_MM, 0.0
    flat = [(b0, b1) for b0, b1 in boxes if z - 0.01 < b0[2] < zb + 0.01 and abs(b1[2] - zb - t) < 0.01 and b1[2] - b0[2] < t + 1.5 and b0[2] > 0.5]      # 板体、鼻端窄条的包络
    if len(flat) == 2:                                    # 收窄的（ADR-0260 S10）：窄条照拼装给的位置画，板体从收窄处到后端
        nose = max(flat, key=lambda b: ((b[0][0] + b[1][0]) / 2 - center[0]) * u[0] + ((b[0][1] + b[1][1]) / 2 - center[1]) * u[1])   # 最靠前的那块
        loc = lambda p: ((p[0] - center[0]) * u[0] + (p[1] - center[1]) * u[1], -(p[0] - center[0]) * u[1] + (p[1] - center[1]) * u[0])
        (x0, y0), (x1, y1) = loc(nose[0]), loc(nose[1])
        xr, yl, yh = min(x0, x1), min(y0, y1), max(y0, y1)
        ch = min(4.0, 0.3 * (L / 2 - xr))                 # 收窄处画小斜角，只为好看
        lo, hi, yc = yl - ch, yh + ch, (yl + yh) / 2
        body = [(-L / 2, -W / 2), *([(xr - ch, -W / 2), (xr, lo)] if lo > -W / 2 + 0.01 else [(xr, -W / 2)]),
                *([(xr, hi), (xr - ch, W / 2)] if hi < W / 2 - 0.01 else [(xr, W / 2)]), (-L / 2, W / 2)]
        out.append(("clamp", prism([(xr, yl), (L / 2, yl), (L / 2, yh), (xr, yh)], zb, zb + t, (center[:2], u))))
    else:
        body = [(-L / 2, -W / 2), (L / 2, -W / 2), (L / 2, W / 2), (-L / 2, W / 2)]
    out.append(("clamp", prism(body, zb, zb + t, (center[:2], u))))
    lw = F.LAND_W_MM[int(d)] / 2                          # 凸台：前沿与鼻端端面齐平（R9）
    out.append(("clamp", prism([(L / 2 - land, yc - lw), (L / 2, yc - lw), (L / 2, yc + lw), (L / 2 - land, yc + lw)], z, zb, (center[:2], u))))
    xb = L / 2 - a - land / 2                             # 螺钉轴线到凸台中心是 a
    bx, by = center[0] + xb * u[0], center[1] + xb * u[1]
    af, nut = F.ISO4032_NUT.get(int(d), (1.5 * d, 0.9 * d))
    out.append(("bolt", cylinder(bx, by, 0.0, zb + t + nut + 0.5 * d, d / 2)))
    out.append(("bolt", hexprism(bx, by, zb + t, zb + t + nut, af)))
    pad_r, rl, rw = (8.5, 42.5, 17.5) if d == 8 else (12.5, 75, 25)      # 支承钉半径、等高支承半长半宽：M8 孔距 25，其余照 M12 孔距 50
    for b0, b1 in boxes:                                  # 后端阶梯脚：包络里顶面正好在板体底面、比板薄的那块
        if abs(b1[2] - zb) < 0.5 and b1[2] - b0[2] <= t + 1e-6:
            out.append(("clamp", box_tris(b0, b1)))
            if not heel:                                  # 模板放件另给了后端支承钉、等高支承的包络，照它画
                continue
            fx, fy, zf = (b0[0] + b1[0]) / 2, (b0[1] + b1[1]) / 2, b0[2]
            h = min(pad_h, zf)
            out.append(("support", cylinder(fx, fy, zf - h, zf, pad_r)))
            if zf - h > 0.5:                              # 等高支承（横着放，长 150、宽 50）
                if rear:
                    s1, s2 = F.rear_steps(int(d), F.DRILL_PITCH_MM)
                    ln, wd = F._ceil5(4 * d + s1 + s2), F._ceil5(3 * d + 2)
                    out.append(("support", prism([(2 * d - ln, -wd / 2), (2 * d, -wd / 2), (2 * d, wd / 2), (2 * d - ln, wd / 2)], 0.0, zf - h, ((fx, fy), u))))
                    continue
                vx, vy = -u[1], u[0]
                out.append(("support", prism([(-rl, -rw), (rl, -rw), (rl, rw), (-rl, rw)], 0.0, zf - h, ((fx, fy), (vx, vy)))))
    return out


def vblock(b0, b1):
    """V 形块：按包络画 90° V 槽（槽沿包络长的那个水平方向）"""
    (x0, y0, z0), (x1, y1, z1) = b0, b1
    along_x = (x1 - x0) >= (y1 - y0)
    w = (y1 - y0) if along_x else (x1 - x0)
    h = z1 - z0
    depth = min(0.45 * w, 0.6 * h)
    sec = [(-w / 2, 0), (w / 2, 0), (w / 2, h), (depth, h), (0, h - depth), (-depth, h), (-w / 2, h)]
    if along_x:                                           # 截面在 y-z 面内，沿 x 拉伸：换个写法，直接按三角形转坐标
        P = prism(sec, x0, x1)
        return np.stack([P[..., 2], P[..., 0] + (y0 + y1) / 2, P[..., 1] + z0], axis=-1)
    P = prism(sec, y0, y1)
    return np.stack([P[..., 0] + (x0 + x1) / 2, P[..., 2], P[..., 1] + z0], axis=-1)


def end_parts(cid: str, origin, rot, boxes):
    """各族模板的自研件（ADR-0260 S18、S21）按各自的规则画：竖放 V 形块画竖直 V 槽，定位盘画圆盘、三个凸台和止口，支承柱画圆柱。认不出返回 None"""
    x, y, z = origin
    top = max(b[1][2] for b in boxes)
    fr = ((x, y), (np.cos(np.radians(rot)), np.sin(np.radians(rot))))
    if m := re.search(r"\.vu-m(\d+)-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):
        d, dia, L, W, H = (float(v) for v in m.groups())
        h = F._ceil5(dia / (2 * np.sqrt(2)) + 5.0)
        sec = [(-L / 2, -W / 2), (L / 2, -W / 2), (L / 2, -h), (L / 2 - h, 0.0), (L / 2, h), (L / 2, W / 2), (-L / 2, W / 2)]
        out = [("locate", prism(sec, 0.0, H, fr))]
        xs, ys = -L / 2 + (L - h) / 2, W / 2 - 2 * d
        for s in (1, -1):                                 # 沉孔里的螺钉头位置：顶面画一个深色圆
            out.append(("hole", cylinder(x + xs * fr[1][0] - s * ys * fr[1][1], y + xs * fr[1][1] + s * ys * fr[1][0], H - 0.5, H + 0.15, F.SHCS_HEAD_MM[int(d)][0] / 2 + 1)))
        return out
    if m := re.search(r"\.ld-m(\d+)-d([\d.]+)-od([\d.]+)x([\d.]+?)-", cid):
        _, dia, od, _H = (float(v) for v in m.groups())
        h1 = min(b[1][2] for b in boxes)
        return [("locate", cylinder(x, y, 0.0, h1 - 2.0, od / 2, 72)), ("locate", cylinder(x, y, h1 - 2.0, top, dia / 2, 72)),
                ("locate", cylinder(x, y, h1 - 2.0, h1, od / 2 - 2, 72))]
    if m := re.search(r"\.rp-m\d+-d([\d.]+)x", cid):
        return [("support", cylinder(x, y, z, top, float(m[1]) / 2, 40))]
    if m := re.search(r"\.ps-m\d+-([cr])([\d.]+)-od([\d.]+)x", cid):      # 销座：圆柱座加销，菱形销画细一点示意削边
        zt = min(b[1][2] for b in boxes)
        return [("locate", cylinder(x, y, z, zt, float(m[3]) / 2, 48)), ("locate", cylinder(x, y, zt, top, float(m[2]) / 2 * (1.0 if m[1] == "c" else 0.8), 40))]
    if m := re.search(r"\.hs-m(\d+)-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):      # 半圆座：中间立一块开半圆槽，两边凸缘各一颗螺钉（ADR-0260 S26）
        d, r, L, W, H = (float(q) for q in m.groups())
        d, r = int(d), r / 2
        tf, rh = min(b[1][2] for b in boxes), r + d / 2
        arc = [(r * np.cos(a), H - r * np.sin(a)) for a in np.linspace(0, np.pi, 25)]
        z0, rect = min(tf, H - r), lambda a, b, c, e: [(a, c), (b, c), (b, e), (a, e)]
        secs = [rect(-W / 2, W / 2, 0.0, tf), rect(-rh, -r, z0, H), rect(r, rh, z0, H), *([(q[0], z0), (p[0], z0), p, q] for p, q in itertools.pairwise(arc))]
        out = [("locate", np.stack([P[..., 2], P[..., 0] + y, P[..., 1]], axis=-1)) for s in secs for P in [prism(s, x - L / 2, x + L / 2)]]
        half = np.ceil(2 * r + d + F.SHCS_HEAD_MM[d][0] + 2.0 - 1e-9) / 2
        return [*out, *(("bolt", cylinder(x, y + s * half, tf - 0.5, tf + 0.3, F.SHCS_HEAD_MM[d][0] / 2)) for s in (1, -1))]
    if m := re.search(r"\.(cb|cc)-m\d+(?:-s(\d+))?-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):      # 两半抱紧座（ADR-0260 S35）：下半座两边有凸缘，上盖两头螺柱、螺母
        r, L = float(m[3]) / 2, float(m[4])
        low, turn = m[1] == "cb", lambda P: np.stack([P[..., 2], P[..., 0] + y, P[..., 1]], axis=-1)
        rh = (boxes[0][1][1] - boxes[0][0][1]) / 2
        za, zf = (boxes[0][1][2], 0.0) if low else (boxes[0][0][2], boxes[0][1][2])
        arc = [(r * np.cos(a), (-1 if low else 1) * r * np.sin(a)) for a in np.linspace(0, np.pi, 25)]
        secs = [[(-rh, zf), (-r, zf), (-r, za), (-rh, za)], [(r, zf), (rh, zf), (rh, za), (r, za)], *([(q[0], zf), (p[0], zf), (p[0], za + p[1]), (q[0], za + q[1])] for p, q in itertools.pairwise(arc))]
        out = [("locate" if low else "clamp", turn(prism(s if low else s[::-1], x - L / 2, x + L / 2))) for s in secs]
        if low:
            tf, W = min(b[1][2] for b in boxes), float(m[5])
            hd = F.SHCS_HEAD_MM[int(re.search(r"cb-m(\d+)", cid)[1])][0]
            for s in (1, -1):
                out += [("locate", box_tris((x - L / 2, min(s * rh, s * W / 2) + y, 0.0), (x + L / 2, max(s * rh, s * W / 2) + y, tf))),
                        ("bolt", cylinder(x, y + s * np.ceil(2 * rh + hd + 2.0 - 1e-9) / 2, tf - 0.5, tf + 0.3, hd / 2))]
            return out
        for (a0, a1, _), (b0, b1, zt) in boxes[1:]:
            d = (b0 - a0) / 2
            out += [("bolt", hexprism((a0 + b0) / 2, (a1 + b1) / 2, zf, zf + 0.8 * d, 1.6 * d)), ("bolt", cylinder((a0 + b0) / 2, (a1 + b1) / 2, zf, zt, d / 2))]
        return out
    if m := re.search(r"\.sf-(\d)d\d+x[\d.]+-r([\d.]+)-b([\d.]+)x", cid):      # 扶正架：立柱、扶正板
        k, ring = int(m[1]), boxes[int(m[1]):]
        cx, cy = (float(np.mean([(b[0][i] + b[1][i]) / 2 for b in ring])) for i in (0, 1))
        zt, hr = ring[0][1][2], {25: 8.0, 32: 9.0, 40: 9.0}[int(re.search(r"-\dd(\d+)x", cid)[1])]      # 柱顶螺钉的头：沉在板里，画平
        return [*(("bolt", cylinder((b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2, zt - 0.5, zt + 0.2, hr, 40)) for b in boxes[:k]),
                *(("locate", cylinder((b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2, b[0][2], b[1][2], (b[1][0] - b[0][0]) / 2, 64)) for b in boxes[:k]), ("locate", tube(cx, cy, ring[0][0][2], ring[0][1][2], float(m[3]) / 2, float(m[2]), slit=3.0, turn=float(re.search(r"-c\d+a(\d+)-", cid)[1])))]
    if re.search(r"\.bs-m\d+-d", cid):                     # 锁紧座：圆底、凸台、销
        by = {}
        for b in boxes:
            by.setdefault((round(b[1][0] - b[0][0], 3), round(b[0][2], 3), round(b[1][2], 3)), []).append(((b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2))
        out = []
        for (w, z0, z1), cs in by.items():
            if len(cs) < 24:
                out += [("locate", cylinder(*c, z0, z1, w / 2, 96)) for c in cs]
                continue
            P = np.array(cs)                                 # 排成一圈的：画成一圈墙、止口。同高的凸台也在这圈上，圆心按最小二乘
            s = np.linalg.lstsq(np.c_[2 * P, np.ones(len(P))], (P**2).sum(axis=1), rcond=None)[0]
            c, r = s[:2], float(np.sqrt(s[2] + s[0] ** 2 + s[1] ** 2))
            out.append(("locate", tube(*c, z0, z1, r - w / 2, r + w / 2)))
        return out
    if re.search(r"\.lsu-m\d+", cid):                      # 从背面穿上来的螺钉：画露在座上面的一截
        return [("bolt", cylinder(x, y, b[0][2], b[1][2], (b[1][0] - b[0][0]) / 2, 48)) for b in boxes]
    if re.search(r"\.lsw?-m\d+(?:p[\d.]+)?x", cid):                   # 螺钉头、垫圈
        *wash, head = boxes
        return [*(("clamp", cylinder(x, y, b[0][2], b[1][2], (b[1][0] - b[0][0]) / 2, 48)) for b in wash), ("bolt", cylinder(x, y, head[0][2], head[1][2], (head[1][0] - head[0][0]) / 2, 48))]
    if m := re.search(r"\.ab-(\d)m(\d+)-d([\d.]+)-od([\d.]+)x([\d.]+?)-", cid):      # 带法兰的心轴
        base = float(m[5])
        low = [("locate", cylinder(x, y, 0.0, EP.seat_flange(int(m[2])), float(f_[1]) / 2, 72))] if (f_ := re.search(r"-f([\d.]+?)-", cid)) else []
        return [*low, ("locate", cylinder(x, y, 0.0, base, float(m[4]) / 2, 72)), ("locate", cylinder(x, y, base, top, float(m[3]) / 2, 60))]
    if m := re.search(r"\.ew-(\d)m(\d+)-d([\d.]+)x([\d.]+?)-", cid):      # 端面垫圈和螺母
        n, d, t = int(m[1]), int(m[2]), float(m[4])
        at = 0.0 if n == 1 else (max(b[1][0] for b in boxes[-1:]) - x) - F.SHCS_HEAD_MM[d][0] / 2
        out = [("clamp", cylinder(x, y, z, z + t, float(m[3]) / 2, 72))]
        for a, b in EP.stud_holes(n, at):
            out += [("bolt", hexprism(x + a, y + b, z + t, z + t + 0.8 * d, 1.6 * d)), ("bolt", cylinder(x + a, y + b, z + t, z + t + 1.5 * d, d / 2))]
        return out
    if m := re.search(r"\.sd-m\d+-d([\d.]+)-([\d.]+)x([\d.]+)x([\d.]+?)-", cid):       # 压瓦：下面是包住轴顶的圆弧
        r, L, W, H = (float(q) / (2 if k == 0 else 1) for k, q in enumerate(m.groups()))
        arc = [(r * np.sin(a), r * np.cos(a) - r * 0.5) for a in np.linspace(-np.pi / 3, np.pi / 3, 17)]
        ps = [(-W / 2, 0.0), *arc, (W / 2, 0.0)]
        return [("clamp", np.stack([P[..., 2], P[..., 0] + y, P[..., 1] + z], axis=-1)) for p, q in itertools.pairwise(ps) for P in [prism([p, q, (q[0], H), (p[0], H)], x - L / 2, x + L / 2)]]
    if ".02040-" in cid and len(boxes) > 1:               # 目录支承钉按圆柱画
        return [("support", cylinder(x, y, z, top, max(b[1][1] - b[0][1] for b in boxes) / 2, 40))]
    return None


def form_seat(boxes, part, rim: float = 15.0, gap: float = 0.4, ears=(), ear_r: float = 0.0, ear_h: float = 0.0):
    """仿形座（ADR-0260 S36）：按零件自己的三角片画。零件在座顶以下的投影是窝，外面一圈是壁；轮廓用距离场描，不画成格子的锯齿。窝底画到零件的下表面；ears：壁外面装螺钉的矮耳"""
    from scipy import ndimage as ND
    H, g = max(b[1][2] for b in boxes), 0.5
    T = part[part[..., 2].min(axis=1) < H - 0.05]
    lo = np.floor(T[..., :2].reshape(-1, 2).min(axis=0) - rim - 3)
    n = np.ceil((T[..., :2].reshape(-1, 2).max(axis=0) + rim + 3 - lo) / g).astype(int)
    on, low = np.zeros(n, bool), np.full(n, np.inf)
    for t3 in T:
        t = t3[:, :2]
        a, b = np.floor((t.min(axis=0) - lo) / g).astype(int), np.ceil((t.max(axis=0) - lo) / g).astype(int) + 1
        X, Y = np.meshgrid(lo[0] + g * (np.arange(a[0], b[0]) + 0.5), lo[1] + g * (np.arange(a[1], b[1]) + 0.5), indexing="ij")
        s = [(t[(k + 1) % 3, 0] - t[k, 0]) * (Y - t[k, 1]) - (t[(k + 1) % 3, 1] - t[k, 1]) * (X - t[k, 0]) for k in range(3)]
        hit = (np.minimum.reduce(s) >= -1e-9) | (np.maximum.reduce(s) <= 1e-9)
        on[a[0]:b[0], a[1]:b[1]] |= hit
        q = low[a[0]:b[0], a[1]:b[1]]
        q[hit] = np.minimum(q[hit], t3[:, 2].min())
    D = ND.gaussian_filter((ND.distance_transform_edt(~on) - ND.distance_transform_edt(on)) * g, 1.6)
    f = np.minimum(D - gap, rim - D)[::2, ::2]
    out = [t for x, y in ears for t in cylinder(x, y, 0.0, ear_h, ear_r, 40)]
    for i, j in np.argwhere(np.isfinite(low[::4, ::4])):        # 窝底
        x, y, z = lo[0] + 4 * g * i, lo[1] + 4 * g * j, min(low[4 * i, 4 * j] - 0.05, H)
        out += [[(x, y, z), (x + 4 * g, y, z), (x + 4 * g, y + 4 * g, z)], [(x, y, z), (x + 4 * g, y + 4 * g, z), (x, y + 4 * g, z)]]
    at = lambda i, j: (lo[0] + g * (2 * i + 0.5), lo[1] + g * (2 * j + 0.5))
    for i, j in np.argwhere(np.maximum.reduce([f[:-1, :-1], f[1:, :-1], f[1:, 1:], f[:-1, 1:]]) > 0):
        c = [(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)]
        ring, cut = [], []
        for k in range(4):                                  # 按 f = 0 把这一格切开
            p, q = c[k], c[(k + 1) % 4]
            a, b = f[p], f[q]
            if a > 0:
                ring.append(at(*p))
            if (a > 0) != (b > 0):
                w = a / (a - b)
                m = tuple(u + w * (v - u) for u, v in zip(at(*p), at(*q), strict=True))
                ring.append(m)
                cut.append((m, a > 0))
        out += [[(*ring[0], H), (*ring[k], H), (*ring[k + 1], H)] for k in range(1, len(ring) - 1)]
        for k in range(0, len(cut) - 1, 2):
            p, q = (cut[k][0], cut[k + 1][0]) if cut[k][1] else (cut[k + 1][0], cut[k][0])
            out += [[(*q, 0.0), (*p, 0.0), (*p, H)], [(*q, 0.0), (*p, H), (*q, H)]]
    return np.array(out, dtype=float)


def bench_vise(boxes):
    """平口钳：钳身、钳口高度和宽照说明书；钳身在前后方向的位置、丝杠和手柄六角头的细节是示意"""
    (b0, b1), (f0, f1), (m0, m1) = boxes
    (W, bed), w, t = (b1[0], b1[2]), f1[0], 12.0
    y0, y1, yf, ym = b0[1], b1[1], f0[1], m1[1]
    P = prism([(-W, 0.0), (W, 0.0), (W, 0.28 * bed), (0.8 * W, 0.36 * bed), (0.8 * W, bed), (-0.8 * W, bed), (-0.8 * W, 0.36 * bed), (-W, 0.28 * bed)], y0 + 14, y1)
    out = [("vise", np.stack([P[..., 0], P[..., 2], P[..., 1]], axis=-1)[:, ::-1])]
    out += [("vise", box_tris((-0.92 * w, yf + t, bed), (0.92 * w, f1[1], f1[2] - 4))), ("clamp", box_tris((-w, yf, bed), (w, yf + t, f1[2]))),
            ("vise", box_tris((-0.92 * w, m0[1], bed), (0.92 * w, ym - t, m1[2] - 4))), ("clamp", box_tris((-w, ym - t, bed), (w, ym, m1[2])))]
    for r, a, b, k in ((13.0, y0 - 4, y0 + 14, "bolt"), (9.0, y0 - 26, y0 - 4, "bolt")):
        P = prism([(r * np.cos(q), r * np.sin(q)) for q in np.linspace(0, 2 * np.pi, 7 if r < 10 else 29)[:-1]], a, b)
        out.append((k, np.stack([P[..., 0], P[..., 2], P[..., 1] + 0.62 * bed], axis=-1)))
    return out


def slotted(r0, r1, z0, z1, gap=2.0):
    """开三条槽的套：三段扇形，画夹头、胀套用"""
    out = []
    for k in range(3):
        for j in range(12):
            q = [np.radians(120 * k) + (np.pi / 3 - np.arcsin(min(gap / 2 / r, 1.0))) * (np.array([j, j + 1]) / 6 - 1) for r in (r0, r1)]
            out.append(prism([(r0 * np.cos(q[0][0]), r0 * np.sin(q[0][0])), (r1 * np.cos(q[1][0]), r1 * np.sin(q[1][0])), (r1 * np.cos(q[1][1]), r1 * np.sin(q[1][1])), (r0 * np.cos(q[0][1]), r0 * np.sin(q[0][1]))], z0, z1))
    return out


def ring(r0, r1, z0, z1, n=48):
    c = [(np.cos(2 * np.pi * k / n), np.sin(2 * np.pi * k / n)) for k in range(n + 1)]
    return [prism([(r0 * a[0], r0 * a[1]), (r1 * a[0], r1 * a[1]), (r1 * b[0], r1 * b[1]), (r0 * b[0], r0 * b[1])], z0, z1) for a, b in itertools.pairwise(c)]


def round_holder(cid, boxes):
    """弹簧夹头座、胀套心轴的座子：外形、高照目录，细节是示意"""
    (x0, _, _), (x1, _, h) = boxes[0]
    r = (x1 - x0) / 2
    if ".mando-" in cid:                                    # 法兰、锥面过渡
        return [("vise", cylinder(0.0, 0.0, 0.0, 25.0, r, 96)), ("vise", cylinder(0.0, 0.0, 25.0, h, 0.72 * r, 96)), *(("hole", cylinder(0.86 * r * np.cos(a), 0.86 * r * np.sin(a), 25.0, 25.3, 5.5)) for a in np.radians(range(30, 390, 60)))]
    k = 0.72 * r                                            # 切角的方座，中间露出夹头
    sq = [(k, -r), (r, -k), (r, k), (k, r), (-k, r), (-r, k), (-r, -k), (-k, -r)]
    return [("vise", prism(sq, 0.0, h - 16.0)), *(("vise", t) for t in ring(51.0, 0.8 * r, h - 16.0, h - 2.0))]


def round_kit(cid, boxes):
    """夹头、胀套和挡块、挡环：直径从编号取"""
    if m := re.search(r"\.clh-o([\d.]+)-", cid):
        zt = max(b[1][2] for b in boxes)
        return [("clamp", t) for t in slotted(float(m[1]) / 2, 50.0, zt - 53.0, zt)] + [("locate", cylinder(0.0, 0.0, boxes[0][0][2], boxes[0][1][2], float(m[1]) / 2 - 0.5, 48))]
    r, (z0, z1), end = float(re.search(r"\.mdk-i([\d.]+)-", cid)[1]) / 2, (boxes[0][0][2], boxes[0][1][2]), boxes[1][1][2]
    return [("locate", t) for t in ring(r + 0.5, boxes[0][1][0], z0, z1)] + [("clamp", t) for t in slotted(0.55 * r, r, z1 - 2.0, end - 10.0)] + [("bolt", cylinder(0.0, 0.0, end - 10.0, end, 0.74 * r, 48)), ("hole", hexprism(0.0, 0.0, end, end + 0.3, 0.5 * r))]


def scroll_chuck(boxes):
    """三爪卡盘的盘体：外径、高照目录，三条爪槽、扳手孔是示意"""
    (x0, _, _), (x1, _, h) = boxes[0]
    r = (x1 - x0) / 2
    return [("vise", cylinder(0.0, 0.0, 0.0, 0.3 * h, r, 96)), ("vise", cylinder(0.0, 0.0, 0.3 * h, h, 0.985 * r, 96)),
            *(("hole", prism([(0.2 * r, -4.0), (0.97 * r, -4.0), (0.97 * r, 4.0), (0.2 * r, 4.0)], h, h + 0.3, ((0.0, 0.0), (np.cos(a), np.sin(a))))) for a in np.radians((0, 120, 240)))]


def chuck_jaw(cid, origin, rot, boxes):
    """软爪：爪面按零件直径加工成圆弧，带一圈台阶。尺寸从编号和外包取"""
    m = re.search(r"\.sjc-([io])([\d.]+)-([\d.]+)x([\d.]+)x", cid)
    inner, r, L, w = m[1] == "i", float(m[2]) / 2, float(m[3]), float(m[4])
    zf, zl, zt = origin[2], min(b[1][2] for b in boxes), max(b[1][2] for b in boxes)
    a = np.radians(rot)
    more = {k: float(v or 1) for k, v in re.findall(r"-([ptl])([\d.]*)", cid[m.end():])}      # 扇形、尖头、台阶宽（ADR-0260 S38）
    ux, uy, lg = np.cos(a), np.sin(a), more.get("l", 5.0)
    c = (origin[0] - r * ux, origin[1] - r * uy)            # 轴线
    if not inner and ("p" in more or "t" in more):          # 外形沿爪面弧线走一圈，再接外边
        tip = w if "p" in more else more["t"]
        out = []
        for za, zb, rin in ((zf, zl, r - lg), (zl, zt, r)):
            q = np.linspace(-1, 1, 13) * np.arcsin(min(tip / 2 / r, 1.0))
            face = [(rin * np.cos(t), rin * np.sin(t)) for t in q]
            far = r + L - lg
            wide = np.pi / 3 - np.arcsin(1.0 / far)          # 扇形爪的边和 120° 扇区的边平行、留 1 mm，外边比爪面张得开
            back = [(far * np.cos(t), far * np.sin(t)) for t in np.linspace(1, -1, 13) * wide] if "p" in more else [(far, w / 2), (min((w / 2 + 2) / np.sqrt(3), far), w / 2), (min((w / 2 + 2) / np.sqrt(3), far), -w / 2), (far, -w / 2)]
            if "p" in more:
                poly = [[face[k], back[12 - k], back[11 - k], face[k + 1]] for k in range(12)]
            else:
                x = max(back[1][0], face[6][0])
                poly = [[(face[k][0], face[k][1]), (x, face[k][1] / max(abs(face[0][1]), 1e-9) * w / 2), (x, face[k + 1][1] / max(abs(face[0][1]), 1e-9) * w / 2), (face[k + 1][0], face[k + 1][1])] for k in range(12)] + [[(x, -w / 2), (far, -w / 2), (far, w / 2), (x, w / 2)]]
            out += [("clamp", prism(p, za, zb, (c, (ux, uy)))) for p in poly]
        return out
    ys = np.linspace(-w / 2, w / 2, 9)
    arc = [(np.sqrt(max(r * r - y * y, 0.0)), y) for y in ys]
    lo, hi = (r - (L - lg), r + lg) if inner else (r - lg, r + (L - lg))
    out = []
    for (x0, y0), (x1, y1) in itertools.pairwise(arc):
        for za, xa, xb in ((zl, lo, hi), (zt, None, None)):
            q = [(xa, y0), (xb, y0), (xb, y1), (xa, y1)] if xa is not None else [(lo, y0), (x0, y0), (x1, y1), (lo, y1)] if inner else [(x0, y0), (hi, y0), (hi, y1), (x1, y1)]
            out.append(("clamp", prism(q, zf if xa is not None else zl, za, (c, (ux, uy)))))
    return out


def soft_jaw(step, box, m, off):
    """软钳口：毛坯减去零件的真实形状"""
    import tempfile

    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from tools.fixture_m1 import extract_part_occ as X
    back = lambda p: [sum(m[r][k] * (p[r] - off[r]) for r in range(3)) for k in range(3)]
    p, q = back(box[0]), back(box[1])
    cut = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(gp_Pnt(*[min(c) for c in zip(p, q, strict=True)]), gp_Pnt(*[max(c) for c in zip(p, q, strict=True)])).Shape(), X.load_step(str(step))).Shape()
    with tempfile.TemporaryDirectory() as tmp:
        w = STEPControl_Writer()
        w.Transfer(cut, STEPControl_AsIs)
        w.Write(f"{tmp}/jaw.step")
        t, _ = RT.face_tris(f"{tmp}/jaw.step", 0.3)
    return t @ np.array(m, dtype=float).T + np.array(off, dtype=float)


def side_clamp(comp, origin, rot, press):
    """侧压器：外形、推压面高度和宽按元件参数，钳口画到顶住零件的位置；底座、凸轮盘、六角头的细节比例是示意"""
    v = lambda k: (comp["params"].get(k) or {}).get("value")
    if None in (v("push_face_height_range_mm"), v("push_face_width_mm"), v("length_mm"), v("width_mm"), v("height_mm")):
        return None
    (zl, zh), pw, half, W, H = v("push_face_height_range_mm"), v("push_face_width_mm"), v("length_mm") / 2, v("width_mm"), v("height_mm")
    u = (np.cos(np.radians(rot)), np.sin(np.radians(rot)))
    cx, cy, z = origin
    tip = (press[0] - cx) * u[0] + (press[1] - cy) * u[1]
    zb, fr = 0.6 * zl, ((cx, cy), u)
    rect = lambda a, b, w: [(a, -w / 2), (b, -w / 2), (b, w / 2), (a, w / 2)]
    back = -0.55 * W
    return [("clamp", prism(rect(back, half - 2.0, W), z, z + zb, fr)),
            ("clamp", prism(rect(half - 0.42 * W, half - 0.25 * W, pw), z + zb, z + zh, fr)),      # 钳口臂
            ("clamp", prism(rect(half - 0.25 * W, tip, pw), z + zl, z + zh, fr)),                    # 钳口：推压面
            ("clamp", cylinder(cx, cy, z + zb, z + zl + 0.3 * (H - zl), 0.42 * W)),
            ("bolt", hexprism(cx, cy, z + zl + 0.3 * (H - zl), z + H, 0.55 * W))]


def piece(kind, b0, b1):
    """按元件种类画一块包络里的形状：支承钉、销画圆柱，V 形块画 V 槽，其他画长方体"""
    cx, cy = (b0[0] + b1[0]) / 2, (b0[1] + b1[1]) / 2
    r = min(b1[0] - b0[0], b1[1] - b0[1]) / 2
    if kind in ("rest_pad", "locating_pin_round", "adjustable_support"):
        return cylinder(cx, cy, b0[2], b1[2], r)
    if kind == "v_block":
        return vblock(b0, b1)
    return box_tris(b0, b1)


def scene(part: str, stepdir: Path, rec: dict | None = None, shared: dict | None = None):
    """rec：现成的方案记录（改旧方案的结果，ADR-0260 S15d），不给读语料结果。shared：成组底板（families/*.json 里的一块），
    给了就把这套夹具挪到它在成组底板上的位置，底板画成组的那块"""
    rec = rec or json.loads((ROOT / f"examples/fixtures/auto/{part}_auto.json").read_text(encoding="utf-8"))
    g = json.loads((ROOT / rec["geometry"]).read_text(encoding="utf-8"))
    step = stepdir / g["step"]
    if hashlib.sha256(step.read_bytes()).hexdigest() != g["step_sha256"]:
        raise ValueError(f"{step} 与 {rec['geometry']} 指纹对不上")
    run = rec["runs"]["real"]
    sch = run.get("scheme")
    lo, hi = g["bbox_mm"]
    if sch:                                               # 模板放件：底板坐标 = m·v + offset
        m, off = np.array(sch["rotation"], dtype=float), np.array(sch["offset"], dtype=float)
        place = lambda v: v @ m.T + off
        plate_id = sch["plate"]
    else:                                                 # 拼装搜索：先转向、贴零件外包最小角，再按位姿转、平移
        if not run.get("rotation") or not (run.get("assembly") or {}).get("pose"):
            raise ValueError(f"{part}：记录里没有转向或位姿，画不了")
        m = np.array(run["rotation"], dtype=float)
        corners = np.array([(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        off = -(corners @ m.T).min(0)
        rot, tx, ty, tz = run["assembly"]["pose"]

        def place(v):
            r = v @ m.T + off
            c_, s_ = np.cos(np.radians(rot)), np.sin(np.radians(rot))
            return np.stack([r[..., 0] * c_ - r[..., 1] * s_ + tx, r[..., 0] * s_ + r[..., 1] * c_ + ty, r[..., 2] + tz], axis=-1)
        plate_id = run["assembly"]["plate"]
    Pt, _F = RT.face_tris(str(step), max(0.15, g["obb"]["size_mm"][0] / 600))
    tris, cols = [place(Pt)], [np.tile(COL["part"], (len(Pt), 1))]
    rp, rc = J.real_library()
    ad = [c for b in rp for c in SB.adapters(b)] if run.get("base_plate") else []     # 小孔距过渡板（ADR-0260 S9）
    bench = bool(sch) and sch["pieces"][0]["kind"] in ("vise", "chuck")      # 平口钳：下面画一块机床工作台
    drill = run.get("drill")                              # 按零件开孔的底板（ADR-0260 S11）：整块画，只画表里的孔
    if drill:
        ref = next(r for r in [*DR.refs(rp), *DR.small_plates(rp)] if f"-m{F._plate_thread(r)[2]}-" in plate_id)
        pl = A.plate_info(F.drilled_plate(int(drill["size_mm"][0]), int(drill["size_mm"][1]), ref).comp)
    elif bench:
        pl = A.Plate(plate_id, 900.0, 900.0, 25.0, {}, 0.0, 0.0, 25.0, 25.0, 0, 0)
    else:
        pl = A.plate_info(next(p for p in (*rp, *ad) if p["id"] == plate_id))
    plate_at = len(tris)                                  # 底板最后按零件和元件占的范围截一块画（大底板上的小零件看得清）
    used = set()
    pad_h = next((float(A._num(rc[b["id"]], "height_mm")) for b in run.get("bom_lines") or []
                  if b["id"] in rc and rc[b["id"]]["params"]["element_kind"]["value"] == "rest_pad"
                  and "height_mm" in rc[b["id"]]["params"]), 10.0)

    def add(k, t):
        used.add(k)
        tris.append(t)
        cols.append(np.tile(COL[k], (len(t), 1)))
    if sch:
        for pc in sch["pieces"]:
            if pc["kind"] == "vise":
                for k, t in bench_vise(pc["boxes"]):
                    add(k, t)
                continue
            if ".hainbuch." in pc["id"] or ".clh-" in pc["id"] or ".mdk-" in pc["id"]:
                for k, t in round_holder(pc["id"], pc["boxes"]) if pc["kind"] == "chuck" else round_kit(pc["id"], pc["boxes"]):
                    add(k, t)
                continue
            if pc["kind"] == "chuck" or ".sjc-" in pc["id"]:
                for k, t in scroll_chuck(pc["boxes"]) if pc["kind"] == "chuck" else chuck_jaw(pc["id"], pc["origin"], pc["rot"], pc["boxes"]):
                    add(k, t)
                continue
            if m_ := re.search(r"\.bs-m(\d+)-d[\d.]+x([\d.]+)-", pc["id"]):      # 锁紧座装底板的螺钉
                for x, y in (pl.hole(*h) for h in pc["holes"]):
                    add("bolt", cylinder(x, y, float(m_[2]) - 0.5, float(m_[2]) + 0.3, F.SHCS_HEAD_MM[int(m_[1])][0] / 2, 40))
            if ".fs-m" in pc["id"]:
                d = int(re.search(r"\.fs-m(\d+)", pc["id"])[1])
                hs = [pl.hole(*h) for h in pc["holes"]]
                body = [b for b in pc["boxes"] if b[1][2] > EP.seat_flange(d) + 0.01 or len({round(q[1][2], 3) for q in pc["boxes"]}) == 1]
                out = [h for h in hs if not any(b[0][0] <= h[0] <= b[1][0] and b[0][1] <= h[1] <= b[1][1] for b in body)]
                add("locate", form_seat(pc["boxes"], tris[0], ears=out, ear_r=F.SHCS_HEAD_MM[d][0] / 2 + 7.0, ear_h=EP.seat_flange(d)))
                for x, y in out:
                    near = min((np.array([np.clip(x, b[0][0], b[1][0]), np.clip(y, b[0][1], b[1][1])]) for b in body), key=lambda q: np.hypot(*(q - (x, y))))
                    gap_, w = float(np.hypot(*(near - (x, y)))), F.SHCS_HEAD_MM[d][0] / 2 + 6.5
                    if gap_ > 0.1:                          # 耳和壁连成一片
                        add("locate", prism([(0.0, -w), (gap_ + 8.0, -w), (gap_ + 8.0, w), (0.0, w)], 0.0, EP.seat_flange(d), ((x, y), tuple((near - (x, y)) / gap_))))
                    add("bolt", cylinder(x, y, EP.seat_flange(d) - 0.5, EP.seat_flange(d) + 0.3, F.SHCS_HEAD_MM[d][0] / 2))
                continue
            if ".sjv-" in pc["id"]:
                add("clamp" if pc["role"] == "clamp" else "locate", soft_jaw(step, pc["boxes"][0], sch["rotation"], sch["offset"]))
                continue
            if pc["kind"] == "clamp_strap":
                got = strap(pc["id"], pc["origin"], pc["rot"], pc["boxes"], pad_h, heel=False)
                if got is not None:
                    for k, t in got:
                        add(k, t)
                    continue
            if (got := end_parts(pc["id"], pc["origin"], pc["rot"], pc["boxes"])) is not None:
                for k, t in got:
                    add(k, t)
                continue
            k = ROLE_OF_PIECE.get(pc["role"], "support" if pc["role"] in ("heel", "riser") else "locate")
            for b0, b1 in pc["boxes"]:
                add(k, piece(pc["kind"], b0, b1))
    else:
        for c in run["assembly"]["columns"]:
            for p in c["parts"]:
                if p["kind"] == "clamp_strap":
                    got = strap(p["id"], p["origin"], p["rot"], p.get("solids", []), pad_h, rear=bool(drill))
                    if got is not None:
                        for k, t in got:
                            add(k, t)
                        continue
                if p["kind"] == "side_clamp" and p["id"] in rc and c["press"] is not None:
                    got = side_clamp(rc[p["id"]], p["origin"], p["rot"], c["press"])
                    if got is not None:
                        for k, t in got:
                            add(k, t)
                        continue
                k = "clamp" if c["press"] is not None else ("locate" if p["kind"] in ("stop", "locating_pin_round") else "support")
                for b0, b1 in p.get("solids") or []:
                    add(k, piece(p["kind"], b0, b1))
        for n, b0, b1 in run["assembly"].get("shown", []):
            add("locate", cylinder((b0[0] + b1[0]) / 2, (b0[1] + b1[1]) / 2, b0[2], b1[2], (b1[0] - b0[0]) / 2)
                if "销" in n else box_tris(b0, b1))
        for row in (run.get("system") or {}).get("rows", []):
            if row["role"] == "aux":
                x, y, z = row["point"]
                add("aux", cylinder(x, y, 0.0, z, 10.0))
    if bm := run.get("board_mount"):                      # 定位板的沉头螺钉（六角坑）和两个销，头都和板面平（ADR-0260 S16b）
        top, d = BD.shape(run)["thick"], float(re.sub(r"\D", "", (bm.get("screw") or "-M8x").split("-")[1].split("x")[0]))
        for x, y in bm["screws"]:
            add("bolt", cylinder(x - pl.L / 2, y - pl.W / 2, top - 0.6, top + 0.08, BM.CSK_HEAD_MM[int(d)][0] / 2, 32))
            add("hole", hexprism(x - pl.L / 2, y - pl.W / 2, top - 0.5, top + 0.16, 0.65 * d))
        for x, y in bm["dowels"]:
            add("bolt", cylinder(x - pl.L / 2, y - pl.W / 2, top - 0.6, top + 0.08, float(bm["dowel"][5:]) / 2, 24))
    if shared:
        sp = shared["spots"][part]
        sg = -1.0 if sp["turn"] else 1.0
        tris = [t * np.array([sg, sg, 1.0]) + np.array([sp["dx"], sp["dy"], 0.0]) for t in tris]
        drill = shared
        ref = next(r for r in [*DR.refs(rp), *DR.small_plates(rp)] if f"M{F._plate_thread(r)[2]}" == shared["thread"])
        pl = A.plate_info(F.drilled_plate(int(shared["size_mm"][0]), int(shared["size_mm"][1]), ref).comp)
    pts = np.concatenate([t.reshape(-1, 3) for t in tris])
    mg = 1.2 * max(pl.px, pl.py)
    x0, y0 = max(pts[:, 0].min() - mg, -pl.L / 2), max(pts[:, 1].min() - mg, -pl.W / 2)
    x1, y1 = min(pts[:, 0].max() + mg, pl.L / 2), min(pts[:, 1].max() + mg, pl.W / 2)
    if drill:
        x0, y0, x1, y1 = -pl.L / 2, -pl.W / 2, pl.L / 2, pl.W / 2
    full = x0 <= -pl.L / 2 + 1e-6 and x1 >= pl.L / 2 - 1e-6 and y0 <= -pl.W / 2 + 1e-6 and y1 >= pl.W / 2 - 1e-6
    extra = [box_tris((x0, y0, -pl.H), (x1, y1, 0))]
    ecol = [np.tile(COL["table" if bench else "plate"], (len(extra[0]), 1))]
    r_h = 0.13 * min(pl.px, pl.py)                        # 孔口画成深色圆（M12 螺纹孔，孔径按孔距比例示意）
    if run.get("base_plate"):                             # 过渡板下面的大底板：只画过渡板四周一圈（错开半个小孔距，孔正对装板螺钉）
        x0, y0, x1, y1 = -pl.L / 2, -pl.W / 2, pl.L / 2, pl.W / 2
        full = False
        extra = [box_tris((x0, y0, -pl.H), (x1, y1, 0)), box_tris((x0 - 15, y0 - 15, -pl.H - 15), (x1 + 15, y1 + 15, -pl.H))]
        m = next(q for q in next(c for c in ad if c["id"] == plate_id)["ports"] if q["id"] == "mount")
        ecol = [np.tile(COL["adapter"] if k == 0 else COL["plate"], (len(e), 1)) for k, e in enumerate(extra)]
        for u, v in m["spec"]["positions_mm"]:            # 四颗 M12 装板螺钉的沉孔口
            t = cylinder(m["frame"]["origin_mm"][0] + u, m["frame"]["origin_mm"][1] + v, -0.6, 0.05, 10.0, 28)
            extra.append(t)
            ecol.append(np.tile(COL["bolt"], (len(t), 1)))
        used.add("adapter")
    spots = ([(h["x_mm"] - pl.L / 2, h["y_mm"] - pl.W / 2) for h in drill["holes"]] if drill else
             [pl.hole(i, j) for i in range(pl.nx) for j in range(pl.ny)])
    if drill:
        r_h = float(re.sub(r"\D", "", drill["holes"][0]["thread"])) / 2
    for x, y in spots:
        if x0 + r_h <= x <= x1 - r_h and y0 + r_h <= y <= y1 - r_h:
            t = cylinder(x, y, -0.6, 0.05, r_h, 20)
            extra.append(t)
            ecol.append(np.tile(COL["hole"], (len(t), 1)))
    tris[plate_at:plate_at] = extra
    cols[plate_at:plate_at] = ecol
    return np.concatenate(tris), np.concatenate(cols), rec, used, full


def render(part: str, stepdir: Path, out: Path, rec: dict | None = None, case: dict | None = None) -> Path:
    tri, rgb, _rec, used, full = scene(part, stepdir, rec)
    case = case or json.loads((ROOT / f"examples/fixtures/cases/{part}/case.json").read_text(encoding="utf-8"))
    fig = plt.figure(figsize=(16, 9.6), dpi=100)
    ax = fig.add_axes((0.0, 0.07, 0.64, 0.86))
    ax.imshow(raster(tri, rgb, RT.view_matrix(-48, 30), 1050, 820))
    ax.set_axis_off()
    ax2 = fig.add_axes((0.64, 0.50, 0.36, 0.43))
    ax2.imshow(raster(tri, rgb, RT.view_matrix(-90, 89.5), 600, 470))
    ax2.set_axis_off()
    ax2.set_title("俯视", fontsize=12, color="#444")
    ck = case["checks"]
    sf = case["scheme_family"]
    lines = [(f"零件族：{case['family']['group']['key'] if case['family']['group'] else '—'}"
             f"（同组 {len(case['family']['group']['members']) if case['family']['group'] else 0} 个零件）"),
             "装夹码：" + "\n            ".join(textwrap.wrap(case['clamp_code']['text'], 36)),
             "方案族：" + "\n            ".join(textwrap.wrap(sf["name"] + (f"（模板 {sf['template']}）" if sf.get("template") else ""), 34)),
             f"接触矩阵 C：{case['contact_matrix']['rows']} 个接触 · " + "、".join(f"{k} {v}" for k, v in case["contact_matrix"]["by_role"].items()),
             (f"用砖：{sum(b['count'] or 0 for b in case['bricks'])} 件 · 目录件 {sum(1 for b in case['bricks'] if b['kind'] == '目录')} 种、"
             f"自研件 {sum(1 for b in case['bricks'] if b['kind'] == '自研')} 种"),
             f"装得上：{J.WORD.get(ck.get('装得上'), ck.get('装得上'))}",
             f"夹得住：{ck['夹得住_结论'] or '—'}，载荷可放大 {ck['夹得住_s'] if ck['夹得住_s'] is not None else '—'} 倍"
             + (f"（要求 ≥ {ck['夹得住_要求']:.3g}" if ck.get("夹得住_要求") else "（") + "，示意切削载荷）"]
    cr = case.get("crush") or {}                          # 夹得住不等于过关，压不压得坏一起写（ADR-0260 S23）
    lines.append({"pass": "压不坏：通过，有的压板要降力矩，照单子上的力矩表拧" if cr.get("eased") else f"压不坏：通过，螺栓拧到规定力矩的 {cr.get('torque_low', 0) * 100:.0f}%–{cr.get('torque_high', 0) * 100:.0f}%",
                  "fail": "压不坏：不通过，压板会把零件压坏"}.get(cr.get("status"), "压不坏：没有结论"))
    if kt := case.get("kits"):                            # 小零件：两种载荷都写，不只写好看的（ADR-0260 S9）
        x = kt["table"][kt["used"]]
        lines[-1] = lines[-1].replace("示意切削载荷", "示意载荷小件档")
        lines += [f"{kt['used']}按普通档载荷另拼（{x['普通档']['clamps']} 块压板）：{x['普通档']['label'] or '判不了'}"
                  + (f"，{x['普通档']['s']:.3g} 倍" if x["普通档"]["s"] is not None else ""),
                  f"压板盖住零件：{x['小件档']['cover'] * 100:.0f}%" if x["小件档"]["cover"] is not None else "压板盖住零件：量不出"]
    fig.text(0.655, 0.44, "\n".join(lines), fontsize=11.5, va="top", linespacing=1.75, color="#222")
    names = {"support": "支承（支承钉、等高支承）", "locate": "定位（定位板、销、V 形块、挡块）", "clamp": "压紧（压板、侧压器）",
             "aux": "辅助支承", "vise": "平口钳（Kurt DX6）" if ".kurt-" in str(case["fixture_matrix"].get("plate")) else "弹簧夹头座、胀套心轴（HAINBUCH）" if ".hainbuch." in str(case["fixture_matrix"].get("plate")) else "三爪卡盘（Röhm DURO）", "adapter": "小孔距过渡板", "bolt": "螺柱、螺母、螺钉和销"}
    leg = [Patch(color=COL["part"], label="零件（STEP 真几何）"), Patch(color=COL["table"], label="机床工作台") if "vise" in used else Patch(color=COL["plate"], label="按零件开孔的底板（自研件）" if case.get("drill") else "孔系底板（诺瑞勒目录件" + ("）" if full else "，只画用到的一块）"))] + \
          [Patch(color=COL[k], label=names[k]) for k in ("adapter", "vise", "support", "locate", "clamp", "bolt", "aux") if k in used]
    fig.legend(handles=leg, loc="lower left", bbox_to_anchor=(0.02, 0.0), ncol=len(leg), frameon=False, fontsize=11 if len(leg) < 7 else 9.5, columnspacing=1.4)
    title = NAME.get(part, part.replace("nist_", "NIST ").upper().replace("_", "-"))
    fig.suptitle(f"{case['class']}｜{title}：自动出的组合夹具方案", fontsize=17, x=0.02, ha="left", y=0.975)
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{part}.png"
    fig.savefig(p, dpi=100)
    plt.close(fig)
    return p


def hole_drawing(part: str, out: Path, case: dict | None = None) -> Path | None:
    """底板开孔图（ADR-0260 S11）：板外形、孔位、孔号，右边开孔表；尺寸从左下角量起。不是按零件开孔的底板返回 None"""
    case = case or json.loads((ROOT / f"examples/fixtures/cases/{part}/case.json").read_text(encoding="utf-8"))
    dr = case.get("drill")
    if not dr:
        return None
    L, W, H = dr["size_mm"]
    fig = plt.figure(figsize=(16, 9), dpi=100)
    ax = fig.add_axes((0.045, 0.09, 0.56, 0.80))
    ax.add_patch(plt.Rectangle((0, 0), L, W, fc="#f4f6f8", ec="#222", lw=1.6))
    for h in dr["holes"]:
        d = float(re.sub(r"\D", "", h["thread"]))
        ax.add_patch(plt.Circle((h["x_mm"], h["y_mm"]), d / 2, fc="white", ec="#1f4e79", lw=1.2))
        ax.plot([h["x_mm"] - 0.9 * d, h["x_mm"] + 0.9 * d], [h["y_mm"]] * 2, color="#888", lw=0.5)
        ax.plot([h["x_mm"]] * 2, [h["y_mm"] - 0.9 * d, h["y_mm"] + 0.9 * d], color="#888", lw=0.5)
        ax.annotate(h["no"], (h["x_mm"], h["y_mm"]), xytext=(5, 5), textcoords="offset points", fontsize=8, color="#b03a2e")
    ax.set_xlim(-0.03 * L, 1.03 * L)
    ax.set_ylim(-0.04 * W, 1.04 * W)
    ax.set_aspect("equal")
    ax.set_xlabel(f"x（mm），板长 {L:g}")
    ax.set_ylabel(f"y（mm），板宽 {W:g}")
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    tx = fig.add_axes((0.63, 0.05, 0.36, 0.86))
    tx.set_axis_off()
    rows = [[h["no"], f"{h['x_mm']:g}", f"{h['y_mm']:g}", h["thread"], f"{h['depth_mm']:g}", "—" if h["bore_mm"] is None else f"Ø{h['bore_mm']:g}",
             h["use"]] for h in dr["holes"]]
    tb = tx.table(cellText=rows, colLabels=["孔号", "x", "y", "螺纹", "深", "孔口定位孔", "装什么"], loc="upper center", cellLoc="center",
                  colWidths=[0.08, 0.1, 0.1, 0.09, 0.07, 0.15, 0.41])
    tb.auto_set_font_size(False)
    tb.set_fontsize(9 if len(rows) <= 30 else 7.5)
    tb.scale(1, min(1.5, 40.0 / (len(rows) + 1)))
    title = NAME.get(part, part.replace("nist_", "NIST ").upper().replace("_", "-"))
    fig.suptitle(f"{title}：底板开孔图（{L:g} × {W:g} × {H:g}，S355J2，{len(rows)} 个孔）", fontsize=16, x=0.03, ha="left", y=0.965)
    fig.text(0.03, 0.015, "尺寸从板左下角量起，单位 mm。" + (dr.get("missing", "") and dr["missing"] + "。") + "装到机床上的孔、板的变形没有依据，没定。", fontsize=10, color="#444")
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{part}_holes.png"
    fig.savefig(p, dpi=100)
    plt.close(fig)
    return p


def main() -> None:
    stepdir, out, parts = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    for part in parts:
        print(render(part, stepdir, out))
        if p := hole_drawing(part, out):
            print(p)


if __name__ == "__main__":
    main()
