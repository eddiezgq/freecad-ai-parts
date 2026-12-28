"""变形动画（细则-F19，对标表 9.1）：从结果画成 GIF。不依赖三维视图的状态，不启动求解器。

静力：从零加到满载再回零（线性放大）；模态：正弦来回。放大倍数自动取“最大位移画成零件尺寸的 8 %”，也可以指定，图上写明。"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from assist.i18n import tr as T

SHARE = 0.08            # 自动放大：最大位移 / 零件对角线
FRAMES = 24
MAX_TRI = 60000         # 再多就只画一部分表面三角形会漏洞，改为提示
SIZE = (900, 640)
FINE = 2                # 按几倍尺寸画再缩小：边缘不出锯齿


class AnimError(ValueError):
    pass


def shapes(result: dict, wd: Path) -> list[dict]:
    """结果里能动起来的东西：[{step, name, kind, positions, triangles, u}]。模态各阶从求解器结果文件读，读不到只有第一阶"""
    out = []
    for st in result["data"].get("steps") or []:
        sf = st.get("surface") or {}
        if not sf.get("u") or not sf.get("triangles"):
            continue
        X, tri, u = np.asarray(sf["positions"], float), np.asarray(sf["triangles"], int), np.asarray(sf["u"], float)
        if len(u) != len(X) or not np.abs(u).max() > 0:
            continue
        if st["type"] == "modal":
            for k, U in enumerate(_modes(wd / "solver" / str(st["id"]) / "job.frd", X, len(st["freqs"])) or [u]):
                out.append({"step": st["id"], "name": T(f"分析步 {st['id']}：第 {k + 1} 阶，{st['freqs'][k]['hz']:g} Hz"), "kind": "modal",
                            "positions": X, "triangles": tri, "u": U})
        elif st["type"] in ("drop", "transient"):                  # 撞击过程（细则-F20）：有逐时刻的位移才放
            from freecad_addon.fc import fem_drop

            if mv := fem_drop.motion(st, wd):
                out.append(mv)
        elif st["type"] == "static":
            out.append({"step": st["id"], "name": T(f"分析步 {st['id']}：静力变形"), "kind": "static", "positions": X, "triangles": tri, "u": u})
    return out


def _modes(frd: Path, X, n: int) -> list | None:
    """各阶振型在表面节点上的位移：结果文件里的节点按坐标对回表面节点"""
    if not frd.is_file():
        return None
    from scipy.spatial import cKDTree

    from analysis.fea.solve import _read_mode_blocks

    ids, pts, on = [], [], False
    with open(frd, errors="replace") as f:
        for line in f:
            if line.startswith("    2C"):
                on = True
            elif on and line.startswith(" -1"):
                ids.append(int(line[3:13]))
                pts.append([float(line[13 + 12 * i:25 + 12 * i]) for i in range(3)])
            elif on and line.startswith(" -3"):
                break
    if not pts:
        return None
    d, i = cKDTree(np.array(pts)).query(X)
    if d.max() > 1e-2 * max(np.ptp(X, axis=0).max(), 1e-9):
        return None
    pick = [ids[j] for j in i]
    out = []
    for m in _read_mode_blocks(str(frd)):
        u = np.array([m.get("DISP", {}).get(k, [0, 0, 0])[:3] for k in pick], float)
        top = np.linalg.norm(u, axis=1).max()
        out.append(u / top if top > 0 else u)
    return out[-n:] if len(out) >= n else None          # 零频的阶次不在结果里，排在最前面：对齐到最后 n 阶


def auto_scale(X, u) -> float:
    """自动放大倍数，取成 1、2、5 × 10ⁿ"""
    raw = SHARE * float(np.linalg.norm(np.ptp(X, axis=0))) / float(np.linalg.norm(u, axis=1).max())
    e = math.floor(math.log10(raw))
    return max(b * 10.0 ** e for b in (1, 2, 5) if b * 10.0 ** e <= raw * (1 + 1e-9))


def factors(kind: str, frames: int = FRAMES) -> list[float]:
    """各帧的系数：模态 −1…1 来回，静力 0…1…0"""
    t = [k / frames for k in range(frames)]
    return [math.sin(2 * math.pi * x) for x in t] if kind == "modal" else [(1 - math.cos(2 * math.pi * x)) / 2 for x in t]


def _view(X) -> np.ndarray:
    """等轴测方向的投影矩阵（右、上、朝向观察者）"""
    f = np.array([1.0, -1.2, 0.8])
    f /= np.linalg.norm(f)
    r = np.cross([0, 0, 1.0], f)
    r /= np.linalg.norm(r)
    return np.array([r, np.cross(f, r), f])


def _color(v) -> np.ndarray:
    """0…1 → 颜色（蓝、青、绿、黄、红）"""
    st = np.array([[47, 67, 201], [40, 160, 200], [70, 180, 90], [240, 200, 60], [210, 60, 45]], float)
    x = np.clip(v, 0, 1) * 4
    i = np.minimum(x.astype(int), 3)
    return st[i] + (st[i + 1] - st[i]) * (x - i)[:, None]


def render(sh: dict, path: Path, scale: float | None = None, frames: int = FRAMES) -> dict:
    """画成循环播放的 GIF。返回 {path, scale, frames, peak_mm：图上最大的位移（放大后）}"""
    from PIL import Image, ImageDraw, ImageFont

    X, tri, u = sh["positions"], sh["triangles"], sh["u"]
    if len(tri) > MAX_TRI:
        raise AnimError(T(f"表面有 {len(tri)} 个三角形，超过动画的上限 {MAX_TRI}：把网格尺寸调大再算"))
    moving = sh["kind"] == "motion"                      # 撞击过程：按时间顺序一帧一个时刻，不放大（整体位移比变形大得多）
    s = float(scale) if scale else 1.0 if moving else auto_scale(X, u)
    V = _view(X)
    mag = np.linalg.norm(u, axis=1)
    if moving:
        us = [sh["frames"][int(i)] for i in np.unique(np.linspace(0, len(sh["frames"]) - 1, frames).round())]
    else:
        us = [a * u for a in factors(sh["kind"], frames)]
    far = [us[0], us[-1], u] if moving else [us[int(np.argmin(factors(sh["kind"], frames)))], us[int(np.argmax(factors(sh["kind"], frames)))]]
    ext = np.concatenate([(X + s * x) @ V.T for x in far])
    lo, hi = ext[:, :2].min(axis=0), ext[:, :2].max(axis=0)
    k = min((SIZE[0] - 80) / max(hi[0] - lo[0], 1e-9), (SIZE[1] - 150) / max(hi[1] - lo[1], 1e-9))
    mid = (lo + hi) / 2
    font = _font(ImageFont, 20)
    rest = (X @ V.T)[:, :2]
    to_px = lambda p: FINE * np.stack([SIZE[0] / 2 + (p[:, 0] - mid[0]) * k, SIZE[1] / 2 + 25 - (p[:, 1] - mid[1]) * k], 1)
    edges = _outline(X, tri)
    r0 = to_px(rest)
    imgs = []
    for x in us:
        P = (X + s * x) @ V.T
        q = to_px(P)
        n = np.cross(P[tri[:, 1]] - P[tri[:, 0]], P[tri[:, 2]] - P[tri[:, 0]])
        n /= np.maximum(np.linalg.norm(n, axis=1), 1e-30)[:, None]
        light = 0.45 + 0.55 * np.abs(n[:, 2])
        col = (_color(np.linalg.norm(x, axis=1)[tri].mean(axis=1) / mag.max()) * light[:, None]).astype(np.uint8)
        im = Image.new("RGB", (SIZE[0] * FINE, SIZE[1] * FINE), (250, 250, 252))
        dr = ImageDraw.Draw(im)
        for e in edges:
            dr.line([tuple(r0[e[0]]), tuple(r0[e[1]])], fill=(190, 194, 204), width=FINE)
        for t in np.argsort(P[tri][:, :, 2].mean(axis=1)):
            c = tuple(int(x) for x in col[t])
            dr.polygon([tuple(q[j]) for j in tri[t]], fill=c, outline=c)
        im = im.reduce(FINE)
        dr = ImageDraw.Draw(im)
        dr.text((20, 14), sh["name"], fill=(31, 36, 48), font=font)
        dr.text((20, 42), T("真实位移，没有放大；灰线是碰到之前的位置") if moving else T(f"变形放大 {s:g} 倍；灰线是没变形的样子") if sh["kind"] == "static" else T("振型只有形状没有大小；灰线是没变形的样子"),
                fill=(90, 96, 110), font=_font(ImageFont, 16))
        imgs.append(im.quantize(256))
    path = Path(path)
    imgs[0].save(path, save_all=True, append_images=imgs[1:], duration=60, loop=0)
    return {"path": path, "scale": s, "frames": len(imgs), "peak_mm": float(max(np.linalg.norm(x, axis=1).max() for x in us) * s)}


def _outline(X, tri) -> np.ndarray:
    """没变形时的轮廓：两侧法向夹角大于 30° 的棱边"""
    n = np.cross(X[tri[:, 1]] - X[tri[:, 0]], X[tri[:, 2]] - X[tri[:, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-30)[:, None]
    seen, out = {}, []
    for t, v in enumerate(tri):
        for a, b in ((0, 1), (1, 2), (2, 0)):
            e = (min(v[a], v[b]), max(v[a], v[b]))
            if e in seen:
                if abs(np.dot(n[seen[e]], n[t])) < 0.866:
                    out.append(e)
            else:
                seen[e] = t
    return np.array(out, int).reshape(-1, 2)


def _font(mod, size: int):
    """带中文的字体：用 matplotlib 找得到的（和结果曲线同一套）"""
    from matplotlib import font_manager as fm

    for name in ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Noto Sans CJK JP", "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "PingFang SC", "DejaVu Sans"):
        try:
            return mod.truetype(fm.findfont(name, fallback_to_default=False), size)
        except (ValueError, OSError):
            continue
    return mod.load_default()
