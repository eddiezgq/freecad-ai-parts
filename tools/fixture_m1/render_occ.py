"""汇报图的不用 FreeCAD 版（ADR-0218 S9）：零件 STEP（OpenCascade 剖分）放在拼出来的夹具上，元件画包络长方体，
标出支承点、拉紧点、定位销、辅助支承和加工禁区；出三视角图和转一圈的视频。

    python tools/fixture_m1/render_occ.py <作业.json> <零件.step> <库> <输出目录>

拼装照 `run_job.py`（同一套纯函数）；这里只摆、只画。matplotlib 软件渲染，按面法向给明暗。
"""

from __future__ import annotations

import subprocess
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
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from OCP.BRep import BRep_Tool
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

from engine.fixture import assemble as A
from engine.fixture import plan as P
from tools.fixture_m1 import run_job as J

for f in ("WenQuanYi Zen Hei", "Noto Sans CJK SC", "Droid Sans Fallback"):
    if any(f in x.name for x in font_manager.fontManager.ttflist):
        plt.rcParams["font.family"] = f
        break
plt.rcParams["axes.unicode_minus"] = False

COL = {"支承": "#7a8794", "定位板": "#c8913a", "定位销": "#b02a2a", "底板": "#c9ccd1", "压紧": "#3a6fb0"}


def tris(step: str, defl: float = 1.0):
    s = X.load_step(step)
    BRepMesh_IncrementalMesh(s, defl)
    out = []
    for f in X._items(s, TopAbs_FACE):
        loc = TopLoc_Location()
        t = BRep_Tool.Triangulation_s(TopoDS.Face_s(f), loc)
        if t is None:
            continue
        tr = loc.Transformation()
        pts = [t.Node(k).Transformed(tr) for k in range(1, t.NbNodes() + 1)]
        pts = np.array([[p.X(), p.Y(), p.Z()] for p in pts])
        for k in range(1, t.NbTriangles() + 1):
            a, b, c = t.Triangle(k).Get()
            out.append(pts[[a - 1, b - 1, c - 1]])
    return np.array(out)


def box_faces(lo, hi):
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0], [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]])
    return [v[[0, 1, 2, 3]], v[[4, 5, 6, 7]], v[[0, 1, 5, 4]], v[[2, 3, 7, 6]], v[[1, 2, 6, 5]], v[[0, 3, 7, 4]]]


def shade(polys, rgb, light=(0.3, -0.5, 0.8)):
    li = np.array(light) / np.linalg.norm(light)
    out = []
    for p in polys:
        n = np.cross(p[1] - p[0], p[2] - p[0])
        nn = np.linalg.norm(n)
        k = 0.45 + 0.55 * abs(np.dot(n / nn, li)) if nn > 0 else 0.7
        out.append(np.clip(np.array(rgb) * k, 0, 1))
    return out


def main() -> None:
    job_path, step, key, out = Path(sys.argv[1]).resolve(), sys.argv[2], sys.argv[3], Path(sys.argv[4])
    out.mkdir(parents=True, exist_ok=True)
    job, geom, setup, feats, rj = J.load(job_path)
    st, cond = J.conditions(job)
    rp, rc = J.real_library()
    plates, stock, comps, cands = J.library(key, job["libraries"][key], rp, rc)
    from engine.fixture import realpart as R
    res = R.run(geom, setup, feats, rj, plates, stock, comps, settings=st, candidates=cands, cond=cond)
    a = res.assembly
    if a is None or a.status != "ok":
        raise SystemExit("夹具没拼出来，不画")
    rot, tx, ty, tz = a.pose
    m = res.rotation
    lo, hi = geom.bbox
    corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    off = np.array([-min(P._apply(m, c)[k] for c in corners) for k in range(3)])
    M = np.array(m, dtype=float)

    def place(v):
        r = v @ M.T + off
        c, s_ = np.cos(np.radians(rot)), np.sin(np.radians(rot))
        x, y = r[..., 0] * c - r[..., 1] * s_, r[..., 0] * s_ + r[..., 1] * c
        return np.stack([x + tx, y + ty, r[..., 2] + tz], axis=-1)

    T = place(tris(step))
    pc = next(p for p in plates if p["id"] == a.plate)
    pl = A.plate_info(pc)
    polys, colors = [], []
    pb = box_faces((-pl.L / 2, -pl.W / 2, -pl.H), (pl.L / 2, pl.W / 2, 0))
    polys += pb
    colors += shade(pb, matplotlib.colors.to_rgb(COL["底板"]))
    for c in a.columns:
        kind = "压紧" if c.press is not None else "支承"
        for p in c.parts:
            for b in p.solid():
                f = box_faces(b.lo, b.hi)
                polys += f
                colors += shade(f, matplotlib.colors.to_rgb(COL[kind]))
    for name, b in res.shown:
        f = box_faces(b.lo, b.hi)
        polys += f
        colors += shade(f, matplotlib.colors.to_rgb(COL.get(name, "#888888")))
    part_col = shade(T, (0.55, 0.62, 0.70))
    pts = {n: q for n, q, _ in a.contacts}

    def draw(ax, elev, azim, title=""):
        allf = list(polys) + list(T)                    # 一个集合里一起按深度排序（分开加会前后错乱）
        fc = [(*c, 1.0) for c in colors] + [(*c, 0.85) for c in part_col]
        ec = [(0, 0, 0, 0.35)] * len(polys) + [(0, 0, 0, 0)] * len(T)
        ax.add_collection3d(Poly3DCollection(allf, facecolors=fc, edgecolors=ec, linewidths=0.3))
        for q in pts.values():
            ax.scatter(*q, color="#d4302a", s=18, depthshade=False)
        allp = np.vstack([T.reshape(-1, 3), np.array([[-pl.L / 2, -pl.W / 2, -pl.H], [pl.L / 2, pl.W / 2, 0]])])
        lo_, hi_ = allp.min(0), allp.max(0)
        c = (lo_ + hi_) / 2
        r = (hi_ - lo_).max() / 2
        ax.set_xlim(c[0] - r, c[0] + r)
        ax.set_ylim(c[1] - r, c[1] + r)
        ax.set_zlim(c[2] - r, c[2] + r)
        ax.set_box_aspect((1, 1, 1))
        ax.view_init(elev, azim)
        ax.set_axis_off()
        if title:
            ax.set_title(title, fontsize=11)

    fig = plt.figure(figsize=(15, 5.4), dpi=110)
    for k, (e, az, t) in enumerate([(22, -60, "斜视"), (0, -90, "正视（−y 看）"), (90, -90, "俯视")]):
        draw(fig.add_subplot(1, 3, k + 1, projection="3d"), e, az, t)
    v = res.summary()
    fig.suptitle(f"机壳上件工序 20 · {key} 库\n" + "，".join(f"{k} {J.WORD.get(s, s)}" for k, s in v.items())
                 + "\n灰：底板、支承；橙：自研一面两销定位支承板；红：定位销、支承点", fontsize=10)
    fig.tight_layout()
    fig.savefig(out / f"u_op20_{key}.png")
    plt.close(fig)
    frames = out / f"frames_{key}"
    frames.mkdir(exist_ok=True)
    for i in range(36):
        fig = plt.figure(figsize=(7.2, 6), dpi=100)
        draw(fig.add_subplot(1, 1, 1, projection="3d"), 22, -60 + i * 10, f"机壳上件工序 20（{key} 库）：一面两销定位支承板 + 拉紧")
        fig.savefig(frames / f"{i:03d}.png")
        plt.close(fig)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", "6", "-i", str(frames / "%03d.png"),
                    "-vf", "scale=720:-2", "-pix_fmt", "yuv420p", str(out / f"u_op20_{key}.mp4")], check=True)
    print(out / f"u_op20_{key}.png", out / f"u_op20_{key}.mp4")


if __name__ == "__main__":
    main()
