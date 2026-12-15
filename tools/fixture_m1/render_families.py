"""装夹码与分族的汇报图（ADR-0256 T2）：每个零件一格，写大类、装夹码，按首选定位方式标出用哪些面。

    python tools/fixture_m1/render_families.py <输出.png> <STEP 目录映射.json>

映射文件：{零件几何路径: STEP 路径}（STEP 不入 git，按几何文件里的指纹核对）。只画、不判。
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

from engine.fixture import clampcode as C
from engine.fixture import topology as T

BASE = (0.74, 0.76, 0.80)
C1, C2, C3 = (0.95, 0.55, 0.15), (0.85, 0.12, 0.12), (0.20, 0.45, 0.80)


def highlight(rec: dict, code: dict) -> dict[int, tuple]:
    """首选定位方式用到的面：主基准 / 端面橙、孔或外圆红、第二第三基准蓝"""
    feats = {f["id"]: f for f in rec["features"]}
    cand = next((c for c in rec["clamp_candidates"] if c["kind"] == code["preferred"]), None)
    hl: dict[int, tuple] = {}
    if cand is None:
        return hl
    k = cand["kind"]
    if k == "plane+2holes":
        hl |= {i: C1 for i in feats[cand["plane"]]["faces"]}
        hl |= {i: C2 for h in cand["holes"] for i in feats[h]["faces"]}
    elif k == "3-2-1":
        for p, col in zip(cand["planes"], (C1, C3, C2)):
            hl |= {i: col for i in feats[p]["faces"]}
    elif k == "hole+face":
        hl |= {i: C1 for i in feats[cand["plane"]]["faces"]}
        hl |= {i: C2 for i in feats[cand["hole"]]["faces"]}
    elif k in ("v-block", "short-cylinder+face"):
        hl |= {i: C2 for i in feats[cand["boss"]]["faces"]}
        for p in cand.get("end_planes", [])[:1]:
            hl |= {i: C1 for i in feats[p]["faces"]}
    return hl


def main() -> None:
    out, mp = sys.argv[1], json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    items = []
    for gpath, step in mp.items():
        g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
        if hashlib.sha256(Path(step).read_bytes()).hexdigest() != g["step_sha256"]:
            raise ValueError(f"{step} 与 {gpath} 的指纹对不上")
        rec = T.recognize(g)
        items.append((gpath, step, g, rec, C.code(g, rec)))
    order = [c["id"] for c in C.table()["shape_classes"]]
    items.sort(key=lambda x: (order.index(x[4]["shape_class"]), x[4]["family"], x[0]))
    n = len(items)
    cols = 5
    rows = (n + cols - 1) // cols
    fig = plt.figure(figsize=(20, 4.3 * rows + 1.2))
    modes = {m["candidate"]: m["name"] for m in C.table()["locating_modes"]}
    for k, (gpath, step, g, rec, code) in enumerate(items):
        P, F = RT.face_tris(step, max(0.3, g["obb"]["size_mm"][0] / 400))
        hl = highlight(rec, code)
        rgb = np.array([hl.get(i, BASE) for i in F])
        best = None
        for az, el in ((-55, 30), (125, 30), (-55, -35), (125, -35)):        # 挑一个看得见标色面最多的视角
            img, _ = RT.raster(P, rgb, RT.view_matrix(az, el), 520, 390)
            score = int(np.sum(np.abs(img - np.array(BASE) * 0.9).sum(-1) > 0.35)) if hl else 0
            if best is None or score > best[0]:
                best = (score, img)
        ax = fig.add_subplot(rows, cols, k + 1)
        ax.imshow(best[1])
        ax.set_axis_off()
        name = Path(gpath).stem.replace("_geometry", "").replace("wqls_l", "机壳下件").replace("wqls_u", "机壳上件")
        ax.set_title(f"{name}：{code['shape_name']}｜首选 {modes.get(code['preferred'], '—')}\n装夹码 {code['family']}", fontsize=11)
    leg = [Patch(color=C1, label="主基准面 / 端面"), Patch(color=C2, label="定位孔 / 外圆"), Patch(color=C3, label="第二基准面（3-2-1）")]
    fig.legend(handles=leg, loc="lower center", ncol=3, frameon=False, fontsize=12)
    fams = C.families({it[0]: it[4] for it in items})
    fig.suptitle(f"{n} 个零件自动编装夹码、分族（{len(fams)} 族）：大类 → 首选定位方式 → 方案骨架；标色的面是首选定位方式要用的面", fontsize=15, y=0.995)
    fig.tight_layout(rect=(0, 0.03, 1, 0.98))
    fig.savefig(out, dpi=80)


if __name__ == "__main__":
    main()
