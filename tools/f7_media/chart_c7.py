"""A2 汇报图：C7 针杆孔位置度的定位误差下限（各方案）与公差 T、T/3 比较。要 matplotlib 和中文字体。

    python3 tools/f7_media/chart_c7.py <输出 png>
"""

from __future__ import annotations

import glob
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.f7_media import housing_f7 as H

for f in glob.glob("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
    font_manager.fontManager.addfont(f)
plt.rcParams["font.family"] = "Noto Sans CJK JP"

res = {p: H.analyse(p) for p in H.PIN_OPTIONS}
c7 = {p: next(r for r in res[p]["results"] if r["id"] == "C7") for p in res}
tol = c7["h6"]["tolerance_mm"]
rows = [("两道工序，圆柱销 g6", c7["g6"]["lower_mm"]), ("两道工序，圆柱销 h6", c7["h6"]["lower_mm"]),
        ("同一次装夹（B 轴转 90°）", res["h6"]["alternatives"][0]["c7_delta_d_mm"])]
fig, ax = plt.subplots(figsize=(12.8, 6.0), dpi=150)
ys = range(len(rows))
ax.barh(list(ys), [v for _, v in rows], height=0.5, color="#257de0")
for y, (_, v) in zip(ys, rows, strict=True):
    ax.text(v + 0.006, y, f"≥ {v:.3f}" if v > 0 else "0", va="center", color="#191919", fontsize=14)
ax.set_yticks(list(ys), [n for n, _ in rows], fontsize=14, color="#191919")
for x, lab, dy in ((tol, f"公差 T = Ø{tol:g}", -0.35), (tol / 3, "T/3", -0.1)):
    ax.axvline(x, color="#666666", lw=1.5, ls="--")
    ax.text(x + 0.003, len(rows) + dy - 0.25, lab, color="#666666", fontsize=13, ha="left",
            bbox={"facecolor": "white", "edgecolor": "none", "pad": 1})
ax.set_xlabel("定位误差 ΔD（mm；夹具一侧、削边销按理想时的下限）", fontsize=13, color="#191919")
ax.set_title("C7 针杆孔位置度 Ø0.05（对基准 B）", fontsize=17, color="#191919", loc="left")
for s in ("top", "right"):
    ax.spines[s].set_visible(False)
ax.spines["left"].set_color("#999999")
ax.spines["bottom"].set_color("#999999")
ax.set_xlim(0, max(v for _, v in rows) * 1.2)
ax.set_ylim(-0.6, len(rows) - 0.2)
fig.tight_layout()
fig.savefig(sys.argv[1], facecolor="white")
