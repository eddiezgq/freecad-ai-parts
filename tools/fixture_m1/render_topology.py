"""零件拓扑识别的汇报图（ADR-0256 T1）：零件 STEP 按识别出的特征着色，另一张标出最好的一面两销候选。

    python tools/fixture_m1/render_topology.py <零件.step> <几何.json> <标题> <输出.png>

软件光栅化（numpy 深度缓冲、两倍超采样抗锯齿、Lambert + 高光），不靠 OpenGL；只画、不判。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools" / "fixture_m1"))

import matplotlib

matplotlib.use("Agg")
import extract_part_occ as X
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager
from matplotlib.patches import Patch
from OCP.BRep import BRep_Tool
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

from engine.fixture import topology as T

for f in ("Noto Sans CJK SC", "WenQuanYi Zen Hei", "Droid Sans Fallback"):
    if any(f in x.name for x in font_manager.fontManager.ttflist):
        plt.rcParams["font.family"] = f
        break

KIND_RGB = {"plane": (0.80, 0.82, 0.85), "hole": (0.16, 0.42, 0.78), "boss": (0.10, 0.60, 0.55),
            "fillet": (0.86, 0.80, 0.66), "free": (0.62, 0.62, 0.64)}
KIND_TXT = {"plane": "平面组", "hole": "孔", "boss": "外圆", "fillet": "圆角", "free": "自由曲面（未归类）"}


def face_tris(step: str, defl: float):
    shape = X.load_step(step)
    faces = [TopoDS.Face_s(f) for f in X._items(shape, TopAbs_FACE)]
    BRepMesh_IncrementalMesh(shape, defl, False, 0.3)
    P, F = [], []
    for i, f in enumerate(faces):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        if tri is None:
            continue
        tr = loc.Transformation()
        pts = [tri.Node(k).Transformed(tr) for k in range(1, tri.NbNodes() + 1)]
        rev = f.Orientation().name == "TopAbs_REVERSED"
        for k in range(1, tri.NbTriangles() + 1):
            a, b, c = tri.Triangle(k).Get()
            if rev:
                b, c = c, b
            P.append([[pts[j - 1].X(), pts[j - 1].Y(), pts[j - 1].Z()] for j in (a, b, c)])
            F.append(i)
    return np.asarray(P, float), np.asarray(F, int)


def view_matrix(az: float, el: float):
    a, e = np.radians(az), np.radians(el)
    fwd = -np.array([np.cos(e) * np.cos(a), np.cos(e) * np.sin(a), np.sin(e)])   # 视线方向（从相机指向零件）
    right = np.cross(fwd, [0, 0, 1.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    return np.stack([right, up, -fwd])          # 行：屏幕 x、屏幕 y、朝向相机


def raster(P, rgb, R, W=1500, H=1000, ss=2):
    """P：三角形顶点 (n,3,3)；rgb：每个三角形颜色 (n,3)；R：视图矩阵。返回 (H,W,3) 图像"""
    Wp, Hp = W * ss, H * ss
    V = P @ R.T                                   # 相机坐标
    lo, hi = V[..., :2].reshape(-1, 2).min(0), V[..., :2].reshape(-1, 2).max(0)
    s = 0.88 * min(Wp / (hi[0] - lo[0]), Hp / (hi[1] - lo[1]))
    c = (lo + hi) / 2
    X2 = (V[..., 0] - c[0]) * s + Wp / 2
    Y2 = Hp / 2 - (V[..., 1] - c[1]) * s
    Z = V[..., 2]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    nc = n @ R.T
    L = np.array([0.35, 0.55, 0.76])
    L /= np.linalg.norm(L)
    h = L + np.array([0, 0, 1.0])
    h /= np.linalg.norm(h)
    lam = np.clip(nc @ L, 0, 1)
    spec = np.clip(nc @ h, 0, 1) ** 40
    col = np.clip(rgb * (0.50 + 0.50 * lam)[:, None] + 0.15 * spec[:, None], 0, 1)
    img = np.ones((Hp, Wp, 3)) * np.array([0.975, 0.978, 0.985])
    zb = np.full((Hp, Wp), -np.inf)
    for t in np.argsort(Z.mean(1)):
        x, y, z = X2[t], Y2[t], Z[t]
        x0, x1 = int(max(np.floor(x.min()), 0)), int(min(np.ceil(x.max()), Wp - 1))
        y0, y1 = int(max(np.floor(y.min()), 0)), int(min(np.ceil(y.max()), Hp - 1))
        if x1 < x0 or y1 < y0:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        d = (y[1] - y[2]) * (x[0] - x[2]) + (x[2] - x[1]) * (y[0] - y[2])
        if abs(d) < 1e-12:
            continue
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
    proj = lambda q: (((np.asarray(q) @ R.T)[0] - c[0]) * s / ss + W / 2, H / 2 - ((np.asarray(q) @ R.T)[1] - c[1]) * s / ss)
    return img.reshape(H, ss, W, ss, 3).mean((1, 3)), proj


def colors(geom: dict, rec: dict, highlight: dict | None):
    kind = {}
    for f in rec["features"]:
        if f["kind"] in ("plane", "hole", "boss", "fillet"):
            for i in f["faces"]:
                kind[i] = f["kind"]
    rgb = {i: KIND_RGB[kind.get(i, "free")] for i in range(len(geom["faces"]))}
    if highlight:
        rgb = {i: tuple(0.62 + 0.33 * np.array(c)) for i, c in rgb.items()}       # 其余面压淡
        for i, c in highlight.items():
            rgb[i] = c
    return rgb


def main() -> None:
    step, gpath, title, out = sys.argv[1:5]
    geom = json.loads(Path(gpath).read_text(encoding="utf-8"))
    rec = T.recognize(geom)
    P, F = face_tris(step, 0.4)
    feats = {f["id"]: f for f in rec["features"]}
    pin = next((c for c in rec["clamp_candidates"] if c["kind"] == "plane+2holes"), None)
    hl = {}
    if pin:
        for i in feats[pin["plane"]]["faces"]:
            hl[i] = (0.95, 0.55, 0.15)
        for h in pin["holes"]:
            for i in feats[h]["faces"]:
                hl[i] = (0.85, 0.12, 0.12)
    c = rec["counts"]
    fig = plt.figure(figsize=(16, 13), dpi=110)
    fig.patch.set_facecolor("white")
    base = colors(geom, rec, None)
    slots = [([0.01, 0.50, 0.485, 0.42], "识别出的特征（上方看）", base, (-58, 32), 1300, 760),
             ([0.505, 0.50, 0.485, 0.42], "识别出的特征（下方看）", base, (122, -38), 1300, 760)]
    if pin:
        down = feats[pin["plane"]]["normal"][2] < 0
        slots.append(([0.08, 0.07, 0.84, 0.42],
                      (f"只看几何、孔距最大的一面两销候选（螺孔、精孔要读公差才分得出）：平面组 {pin['plane']} + 孔 {pin['holes'][0]}、{pin['holes'][1]}"
                       f"（Ø{pin['diameters_mm'][0]:g}、Ø{pin['diameters_mm'][1]:g}，孔距 {pin['hole_distance_mm']:.1f} mm）"),
                      colors(geom, rec, hl), (122, -55) if down else (-58, 40), 2000, 900))
    for box, t, rgbmap, (az, el), W, H in slots:
        rgb = np.array([rgbmap[i] for i in F])
        img, proj = raster(P, rgb, view_matrix(az, el), W, H)
        ax = fig.add_axes(box)
        ax.imshow(img)
        ax.set_axis_off()
        ax.set_title(t, fontsize=12)
        if pin and rgbmap is not base:
            for h in pin["holes"]:
                x, y = proj(feats[h]["axis_point"])
                ax.add_patch(plt.Circle((x, y), 26, fill=False, lw=2.2, color=(0.85, 0.12, 0.12)))
                ax.annotate(f"{h}  Ø{min(feats[h]['diameters_mm']):g}", (x, y), xytext=(x + 40, y - 50), fontsize=11,
                            color=(0.6, 0.05, 0.05), arrowprops={"arrowstyle": "-", "color": (0.6, 0.05, 0.05)})
    leg = [Patch(color=KIND_RGB[k], label=f"{KIND_TXT[k]}") for k in ("plane", "hole", "boss", "fillet", "free")]
    if pin:
        leg += [Patch(color=(0.95, 0.55, 0.15), label="一面两销：定位平面"), Patch(color=(0.85, 0.12, 0.12), label="一面两销：两个孔")]
    fig.legend(handles=leg, loc="lower center", ncol=7, frameon=False, fontsize=11, bbox_to_anchor=(0.5, 0.005))
    fig.suptitle(f"{title}：面邻接图上自动识别（{c['faces']} 个面 → 平面组 {c.get('plane', 0)}、孔 {c.get('hole', 0)}、"
                 f"孔组 {c.get('pattern', 0)}、外圆 {c.get('boss', 0)}、圆角 {c.get('fillet', 0)} 面；未归类 {c['unclassified']} 面）",
                 fontsize=14, y=0.985)
    fig.savefig(out, dpi=110)


if __name__ == "__main__":
    main()
