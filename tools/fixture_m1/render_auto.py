"""自动出的方案拼好的样子（ADR-0256 T3）：零件 + 底板 + 支承、销、压紧的元件包络，一个零件一格。只画、不判。

    python tools/fixture_m1/render_auto.py <输出.png> <STEP 映射.json> <零件几何.json> …

拼装照 auto_plan（同一套纯函数）；元件画包络长方体（同 render_occ），零件用 OpenCascade 剖分。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools" / "fixture_m1"))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import render_topology as RT
from matplotlib.patches import Patch

from engine.fixture import assemble as A
from engine.fixture import autoplan as AP
from engine.fixture import clampcode as C
from engine.fixture import realpart as R
from engine.fixture import topology as T
from tools.fixture_m1 import auto_plan as AU
from tools.fixture_m1 import run_job as J

COL = {"part": (0.70, 0.74, 0.80), "plate": (0.36, 0.40, 0.46), "support": (0.93, 0.60, 0.18), "press": (0.20, 0.47, 0.80),
       "other": (0.80, 0.20, 0.20)}


def box_tris(lo, hi):
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0], [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]])
    q = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]   # 外法向朝外的四边形
    out = []
    for a, b, c, d in q:
        out += [[v[a], v[b], v[c]], [v[a], v[c], v[d]]]
    return np.array(out)


def scene(gpath: str, step: str, cfg, rp, rc):
    g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
    if hashlib.sha256(Path(step).read_bytes()).hexdigest() != g["step_sha256"]:
        raise ValueError(f"{step} 与 {gpath} 指纹对不上")
    rec = T.recognize(g)
    cc = C.code(g, rec)
    b = AP.build(g, rec, cc)
    pp = cfg["pin_plate"]
    pin_plate = None
    if b["mode"] == "plane+2holes":
        hole = min(AU.rec_hole_len(rec, h) for h in b["candidate"]["holes"])
        pin_plate = {"margin_mm": pp["margin_mm"]["value"], "gap_mm": pp["gap_mm"]["value"],
                     "engage_mm": min(pp["engage_max_mm"]["value"], pp["engage_ratio"]["value"] * hole)}
    rj = R.Job(cfg["edge_margin_mm"]["value"], cfg["clamp_margin_mm"]["value"], cfg["clamp_count"]["value"], {},
               float(cfg["slide_mm"]["value"]), None, pin_plate)
    plates, stock, comps, cands = J.library("test", cfg["libraries"]["test"], rp, rc)
    res = R.run(R.Geometry.from_dict(g), b["setup"], b["feats"], rj, plates, stock, comps, candidates=cands)
    a = res.assembly
    rot, tx, ty, tz = a.pose
    m = np.array(res.rotation, dtype=float)
    lo, hi = g["bbox_mm"]
    corners = np.array([(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    off = -(corners @ m.T).min(0)

    def place(v):
        r = v @ m.T + off
        c, s_ = np.cos(np.radians(rot)), np.sin(np.radians(rot))
        x, y = r[..., 0] * c - r[..., 1] * s_, r[..., 0] * s_ + r[..., 1] * c
        return np.stack([x + tx, y + ty, r[..., 2] + tz], axis=-1)

    Pt, _F = RT.face_tris(step, max(0.3, g["obb"]["size_mm"][0] / 400))
    tris, cols = [place(Pt)], [np.tile(COL["part"], (len(Pt), 1))]
    pl = A.plate_info(next(p for p in plates if p["id"] == a.plate))
    pb = box_tris((-pl.L / 2, -pl.W / 2, -pl.H), (pl.L / 2, pl.W / 2, 0))
    tris.append(pb)
    cols.append(np.tile(COL["plate"], (len(pb), 1)))
    for c in a.columns:
        k = "press" if c.press is not None else "support"
        for p in c.parts:
            for bx in p.solid():
                t = box_tris(bx.lo, bx.hi)
                tris.append(t)
                cols.append(np.tile(COL[k], (len(t), 1)))
    for _name, bx in res.shown:
        t = box_tris(bx.lo, bx.hi)
        tris.append(t)
        cols.append(np.tile(COL["other"], (len(t), 1)))
    return np.concatenate(tris), np.concatenate(cols), cc, b, J.to_dict(res, "")


def main() -> None:
    out, mp, paths = sys.argv[1], json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")), sys.argv[3:]
    cfg = AU.settings()
    rp, rc = J.real_library()
    n = len(paths)
    cols = min(n, 4)
    rows = (n + cols - 1) // cols
    fig = plt.figure(figsize=(5.2 * cols, 4.6 * rows + 1.0))
    modes = {m["candidate"]: m["name"] for m in C.table()["locating_modes"]}
    for k, gp in enumerate(paths):
        tri, rgb, cc, b, d = scene(gp, mp[gp], cfg, rp, rc)
        img, _ = RT.raster(tri, rgb, RT.view_matrix(-52, 28), 700, 560)
        ax = fig.add_subplot(rows, cols, k + 1)
        ax.imshow(img)
        ax.set_axis_off()
        name = Path(gp).stem.replace("_geometry", "").replace("wqls_l", "机壳下件").replace("wqls_u", "机壳上件")
        st = d["items"]["装得上"]["status"]
        ax.set_title(f"{name}：{cc['shape_name']}｜{modes[b['mode']]}｜装得上 {J.WORD.get(st, st)}", fontsize=11)
    leg = [Patch(color=COL["plate"], label="孔系底板（诺瑞勒，真实件）"), Patch(color=COL["support"], label="支承（测试元件包络）"),
           Patch(color=COL["press"], label="压紧（测试元件包络）"), Patch(color=COL["other"], label="定位板、销等"),
           Patch(color=COL["part"], label="零件")]
    fig.legend(handles=leg, loc="lower center", ncol=5, frameon=False, fontsize=11)
    fig.suptitle("自动出方案：读模型 → 编装夹码 → 自动写定位、夹紧 → 拼装、校核（20 个零件合计 44 秒，没有人填数据）", fontsize=14, y=0.995)
    fig.tight_layout(rect=(0, 0.04, 1, 0.97))
    fig.savefig(out, dpi=80)


if __name__ == "__main__":
    main()
