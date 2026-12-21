"""典型零件案例的装配图（ADR-0260 S6a）：从语料结果（examples/fixtures/auto/<零件>_auto.json，不重跑搜索）画零件 + 孔系底板 + 元件。
    PYTHONPATH=. python3 tools/fixture_m1/render_case.py <STEP 目录> <输出目录> <零件> …
零件按 STEP 真几何剖分（指纹核对），元件按拼装结果的包络（长方体）画，按角色着色；软件光栅化（深度缓冲、超采样抗锯齿、
半球环境光 + 主光 + 高光、轮廓线），不靠 OpenGL。只画、不判。
"""
from __future__ import annotations

import hashlib
import json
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
from tools.fixture_m1 import run_job as J

plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "WenQuanYi Zen Hei", "DejaVu Sans"]
COL = {"part": (0.80, 0.82, 0.85), "plate": (0.36, 0.39, 0.43), "hole": (0.12, 0.13, 0.15),
       "support": (0.33, 0.62, 0.45), "locate": (0.93, 0.55, 0.20), "clamp": (0.22, 0.45, 0.80), "aux": (0.70, 0.42, 0.75)}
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


def scene(part: str, stepdir: Path):
    rec = json.loads((ROOT / f"examples/fixtures/auto/{part}_auto.json").read_text(encoding="utf-8"))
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
    rp, _rc = J.real_library()
    pl = A.plate_info(next(p for p in rp if p["id"] == plate_id))
    plate_at = len(tris)                                  # 底板最后按零件和元件占的范围截一块画（大底板上的小零件看得清）
    used = set()
    if sch:
        for pc in sch["pieces"]:
            k = ROLE_OF_PIECE.get(pc["role"], "locate")
            used.add(k)
            for b0, b1 in pc["boxes"]:
                t = box_tris(b0, b1)
                tris.append(t)
                cols.append(np.tile(COL[k], (len(t), 1)))
    else:
        for c in run["assembly"]["columns"]:
            k = "clamp" if c["press"] is not None else "support"
            used.add(k)
            for p in c["parts"]:
                L_, W_, H_ = p["dims"]
                if p["rot"] % 180:
                    L_, W_ = W_, L_
                ox, oy, oz = p["origin"]
                t = box_tris((ox - L_ / 2, oy - W_ / 2, oz), (ox + L_ / 2, oy + W_ / 2, oz + H_))
                tris.append(t)
                cols.append(np.tile(COL[k], (len(t), 1)))
        for _n, b0, b1 in run["assembly"].get("shown", []):
            used.add("locate")
            t = box_tris(b0, b1)
            tris.append(t)
            cols.append(np.tile(COL["locate"], (len(t), 1)))
        for row in (run.get("system") or {}).get("rows", []):
            if row["role"] == "aux":
                used.add("aux")
                x, y, z = row["point"]
                t = box_tris((x - 10, y - 10, 0), (x + 10, y + 10, z))
                tris.append(t)
                cols.append(np.tile(COL["aux"], (len(t), 1)))
    pts = np.concatenate([t.reshape(-1, 3) for t in tris])
    mg = 1.2 * max(pl.px, pl.py)
    x0, y0 = max(pts[:, 0].min() - mg, -pl.L / 2), max(pts[:, 1].min() - mg, -pl.W / 2)
    x1, y1 = min(pts[:, 0].max() + mg, pl.L / 2), min(pts[:, 1].max() + mg, pl.W / 2)
    full = x0 <= -pl.L / 2 + 1e-6 and x1 >= pl.L / 2 - 1e-6 and y0 <= -pl.W / 2 + 1e-6 and y1 >= pl.W / 2 - 1e-6
    extra = [box_tris((x0, y0, -pl.H), (x1, y1, 0))]
    ecol = [np.tile(COL["plate"], (len(extra[0]), 1))]
    r_h = 0.22 * min(pl.px, pl.py)                        # 孔口画成深色小方块（示意孔位，孔径不按真值）
    for i in range(pl.nx):
        for j in range(pl.ny):
            x, y = pl.hole(i, j)
            if x0 + r_h <= x <= x1 - r_h and y0 + r_h <= y <= y1 - r_h:
                t = box_tris((x - r_h, y - r_h, -0.6), (x + r_h, y + r_h, 0.05))
                extra.append(t)
                ecol.append(np.tile(COL["hole"], (len(t), 1)))
    tris[plate_at:plate_at] = extra
    cols[plate_at:plate_at] = ecol
    return np.concatenate(tris), np.concatenate(cols), rec, used, full


def render(part: str, stepdir: Path, out: Path) -> Path:
    tri, rgb, _rec, used, full = scene(part, stepdir)
    case = json.loads((ROOT / f"examples/fixtures/cases/{part}/case.json").read_text(encoding="utf-8"))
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
             "装夹码：" + "\n            ".join(textwrap.wrap(case['clamp_code']['text'], 30)),
             f"方案族：{sf['name']}" + (f"（模板 {sf['template']}）" if sf.get("template") else ""),
             f"接触矩阵 C：{case['contact_matrix']['rows']} 个接触 · " + "、".join(f"{k} {v}" for k, v in case["contact_matrix"]["by_role"].items()),
             (f"用砖：{sum(b['count'] or 0 for b in case['bricks'])} 件 · 目录件 {sum(1 for b in case['bricks'] if b['kind'] == '目录')} 种、"
             f"自研件 {sum(1 for b in case['bricks'] if b['kind'] == '自研')} 种"),
             f"装得上：{J.WORD.get(ck.get('装得上'), ck.get('装得上'))}",
             f"夹得住：{ck['夹得住_结论']}，载荷可放大 {ck['夹得住_s']} 倍（要求 ≥ 3.93，示意切削载荷）"]
    fig.text(0.655, 0.44, "\n".join(lines), fontsize=11.5, va="top", linespacing=1.75, color="#222")
    names = {"support": "支承", "locate": "定位（定位板、销、V 形块）", "clamp": "压紧（压板）", "aux": "辅助支承"}
    leg = [Patch(color=COL["part"], label="零件（STEP 真几何）"), Patch(color=COL["plate"], label="孔系底板（诺瑞勒目录件" + ("）" if full else "，只画用到的一块）"))] + \
          [Patch(color=COL[k], label=names[k] + "（元件包络）") for k in ("support", "locate", "clamp", "aux") if k in used]
    fig.legend(handles=leg, loc="lower left", bbox_to_anchor=(0.02, 0.0), ncol=len(leg), frameon=False, fontsize=11)
    title = NAME.get(part, part.replace("nist_", "NIST ").upper().replace("_", "-"))
    fig.suptitle(f"{case['class']}｜{title}：自动出的组合夹具方案", fontsize=17, x=0.02, ha="left", y=0.975)
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{part}.png"
    fig.savefig(p, dpi=100)
    plt.close(fig)
    return p


def main() -> None:
    stepdir, out, parts = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    for part in parts:
        print(render(part, stepdir, out))


if __name__ == "__main__":
    main()
