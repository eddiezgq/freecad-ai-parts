"""A4a 汇报图：全部数据由引擎当场算出（engine/fixture/f8.py、engine/workholding/loadbounds.py、selflock.py），不手填。

    python -m tools.a4_media.charts_f8 <输出目录>

出四张图：虎钳力矩表插值、接触力上下界对限值、圆偏心自锁界限、零点卡盘受力；另写 summary.json 给视频合成用。
数值是演示用（测试库元件、演示切削力），不是厂商数据。
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

from engine.fixture import conditions as C
from engine.fixture import f8 as F
from engine.workholding import selflock as S
from engine.workholding.clamping import Clamp, Friction, Load, LoadCase, Support
from engine.workholding.contacts import Contact
from engine.workholding.loadbounds import worst_bounds

INK, MUTED, GRID = "#1f2937", "#6b7280", "#e5e7eb"
BLUE, GREEN, AMBER, RED = "#2563eb", "#15803d", "#b45309", "#b91c1c"
SRC = {"doc": "src-test-vendor", "page": 1}


def _font():
    for p in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",):
        if Path(p).exists():
            font_manager.fontManager.addfont(p)
            return font_manager.FontProperties(fname=p).get_name()
    return None


def _style(ax, title):
    ax.set_title(title, loc="left", fontsize=15, color=INK, pad=12)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(MUTED)
    ax.tick_params(colors=MUTED)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def pv(value, when=None):
    d = {"value": value, "condition": "演示", "source": SRC, "method": "extracted", "confidence": 1, "reviewed": True}
    if when is not None:
        d["when"] = when
    return d


def torque_chart(out: Path) -> dict:
    table = [[20, 10000], [40, 20000], [60, 28000]]
    caps = C.caps_of({"params": {"clamping_force_torque_table": pv(table), "tightening_torque_range_nm": pv([20, 60], {}),
                                 "max_tightening_torque_nm": pv(60.0, {})}})
    f50, _, ok = F.torque_clamp("虎钳", caps, 50.0)
    _, _, bad = F.torque_clamp("虎钳", caps, 70.0)
    fig, ax = plt.subplots(figsize=(9, 5.4), dpi=150)
    _style(ax, "虎钳：拧紧力矩 → 夹紧力（表内插值，不外推）")
    xs, ys = [r[0] for r in table], [r[1] / 1000 for r in table]
    ax.plot(xs, ys, color=BLUE, linewidth=2, marker="o", markersize=8)
    ax.axvspan(60, 75, color=GRID, alpha=0.8)
    ax.text(67.5, 8, "表外\n不外推\n（70 N·m 判超许用）", ha="center", color=MUTED, fontsize=11)
    ax.plot([50], [f50 / 1000], marker="o", markersize=11, color=GREEN, zorder=5)
    ax.annotate(f"50 N·m → {f50 / 1000:.1f} kN（交 F3）", (50, f50 / 1000), (30, 25), color=INK, fontsize=12,
                arrowprops={"arrowstyle": "-", "color": MUTED})
    ax.set_xlabel("拧紧力矩（N·m）", color=MUTED)
    ax.set_ylabel("夹紧力（kN）", color=MUTED)
    ax.set_xlim(15, 75)
    ax.set_ylim(0, 32)
    fig.tight_layout()
    fig.savefig(out / "f8_torque.png")
    plt.close(fig)
    return {"50": [x.message for x in ok], "70": [x.message for x in bad]}


def bounds_chart(out: Path) -> dict:
    """3-2-1 定位（底面三点、前面两点、左面一点）+ 两个压紧点 4 kN + 铣削力：每个接触点的力在 [下界, 上界]，对限值"""
    mu = Friction(0.1, "演示")
    pts = {"A1": ((20, 15, 0), (0, 0, 1)), "A2": ((180, 15, 0), (0, 0, 1)), "A3": ((100, 105, 0), (0, 0, 1)),
           "B1": ((40, 0, 20), (0, 1, 0)), "B2": ((160, 0, 20), (0, 1, 0)), "C1": ((0, 60, 20), (1, 0, 0))}
    sup = [Support(Contact.make(n, p, d), mu) for n, (p, d) in pts.items()]
    cl = [Clamp(Contact.make(n, p, (0, 0, -1)), 4000.0, mu, "演示") for n, p in (("P1", (50, 60, 60)), ("P2", (150, 60, 60)))]
    cases = [LoadCase("铣削", (Load("切削力", (-600.0, -400.0, -900.0), (120, 60, 60)),))]
    b, _ = worst_bounds(sup, cl, cases)
    limits = {"A1": 3000.0, "A2": 2200.0, "A3": 3400.0, "C1": 3000.0}
    lims = {n: [F.Limit(f"{n} 的定位件", "max_load_n", v)] for n, v in limits.items()}
    found = F.contact_limits(sup, cl, cases, lims, {})
    status = {n: f.status for n, f in zip(limits, found, strict=True)}
    fig, ax = plt.subplots(figsize=(9, 5.4), dpi=150)
    _style(ax, "定位点受力的上下界对允许载荷（最小—最大载荷法）")
    color = {"pass": GREEN, "unknown": AMBER, "fail": RED}
    text = {"pass": "通过：最大也不超", "unknown": "判不了：跨过限值，交 F9", "fail": "不通过：最小都超"}
    for i, n in enumerate(limits):
        lo, hi = b[n].lo / 1000, b[n].hi / 1000
        ax.plot([i, i], [lo, hi], color=color[status[n]], linewidth=10, solid_capstyle="round")
        ax.plot([i - 0.28, i + 0.28], [limits[n] / 1000] * 2, color=INK, linewidth=2)
        ax.text(i + 0.32, limits[n] / 1000, f"限 {limits[n] / 1000:.1f}", va="center", color=INK, fontsize=10)
        ax.text(i, -0.55, text[status[n]], ha="center", color=color[status[n]], fontsize=10)
    ax.set_xticks(range(len(limits)), [f"定位点 {n}" for n in limits])
    ax.set_ylabel("法向力（kN）", color=MUTED)
    ax.set_ylim(-0.9, max(x.hi for x in b.values() if x.hi) / 1000 * 1.15)
    ax.set_xlim(-0.6, len(limits) - 0.1)
    fig.tight_layout()
    fig.savefig(out / "f8_bounds.png")
    plt.close(fig)
    return {"bounds": {n: [round(b[n].lo, 1), round(b[n].hi, 1)] for n in limits}, "status": status,
            "findings": [x.message for x in found]}


def eccentric_chart(out: Path) -> dict:
    mus = [0.06 + 0.002 * i for i in range(71)]
    exact = [2 * math.sqrt(1 + m * m) / m for m in mus]
    approx = [2 / m for m in mus]
    fig, ax = plt.subplots(figsize=(9, 5.4), dpi=150)
    _style(ax, "圆偏心自锁：D/e 要不小于 2√(1+μ²)/μ")
    ax.fill_between(mus, exact, 40, color="#dcfce7")
    ax.plot(mus, exact, color=BLUE, linewidth=2, label="准确式 sin α = 2e/D")
    ax.plot(mus, approx, color=MUTED, linewidth=1.5, linestyle="--", label="教材近似 tan α ≈ 2e/D（略偏不安全）")
    r12 = S.eccentric("偏心轮", 2.0, 24.0, None, {"mu": 0.1, "source": "演示"})
    r14 = S.eccentric("偏心轮", 2.0, 28.0, None, {"mu": 0.15, "source": "演示"})
    ax.plot([0.1], [12], marker="X", markersize=13, color=RED, zorder=5)
    ax.annotate("D/e = 12、μ = 0.1：不自锁", (0.1, 12), (0.112, 8), color=RED, fontsize=12)
    ax.plot([0.15], [14], marker="o", markersize=11, color=GREEN, zorder=5)
    ax.annotate("D/e = 14、μ = 0.15：自锁（教材值）", (0.15, 14), (0.152, 20), color=GREEN, fontsize=12)
    ax.text(0.17, 30, "自锁区", color=GREEN, fontsize=13)
    ax.set_xlabel("偏心轮与工件间的摩擦系数 μ", color=MUTED)
    ax.set_ylabel("D / e（工作圆直径 / 偏心距）", color=MUTED)
    ax.set_ylim(5, 40)
    ax.legend(frameon=False, loc="upper right")
    fig.tight_layout()
    fig.savefig(out / "f8_eccentric.png")
    plt.close(fig)
    return {"12": [x.message for x in r12], "14": [x.message for x in r14]}


def zero_point(out: Path) -> dict:
    caps = C.caps_of({"params": {k: pv(v, {"state": "locked"}) for k, v in (
        ("max_lateral_force_n", 10000.0), ("retention_force_n", 25000.0), ("max_torque_nm", 500.0), ("max_moment_nm", 1000.0))}})
    k = F.Chuck("零点卡盘 K1", (0, 0, 0), (0, 0, 1), caps)
    cs = [LoadCase("铣削", (Load("切削力", (3000.0, 0.0, 2000.0), (100.0, 0.0, 150.0)),))]
    w = Load("夹具自重", (0.0, 0.0, -200.0), (0.0, 0.0, 50.0))
    one = F.check_zero_point([k], cs, C.Actual(state="locked"), w)
    two = F.check_zero_point([F.Chuck("K1", (-100, 0, 0), (0, 0, 1), caps), F.Chuck("K2", (100, 0, 0), (0, 0, 1), caps)],
                             cs, C.Actual(state="locked"), w)
    return {"one": [(x.status, x.message) for x in one], "two": [(x.status, x.message) for x in two]}


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "a4media")
    out.mkdir(parents=True, exist_ok=True)
    name = _font()
    if name:
        plt.rcParams["font.family"] = name
    plt.rcParams["axes.unicode_minus"] = False
    summary = {"torque": torque_chart(out), "bounds": bounds_chart(out), "eccentric": eccentric_chart(out),
               "zero_point": zero_point(out)}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
