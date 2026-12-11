"""结果曲线（细则-F2.5 G2、G3）：谐响应、瞬态、瞬态温度场的结果是曲线，不是逐点场，进不了 FEM 的后处理；
这里从结果文件取数画图，存进工作目录，界面里打开看。不需要 FreeCAD；数全部来自结果文件，不另算。

- `charts(result)`：结构结果 → 图的清单（每张：标题、横纵轴名、横纵坐标、峰值标注）。
- `thermal_charts(result)`：热分析（瞬态）→ 最高、平均温度—时间（结果文件里的 series：时间、最高、平均）。
- `draw(charts, png)`：用 matplotlib 画成一张图（每张一格）。
"""

from __future__ import annotations

from pathlib import Path

from assist.i18n import tr as T

FONTS = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Noto Sans SC", "PingFang SC", "WenQuanYi Zen Hei", "DejaVu Sans"]


def charts(result: dict) -> list[dict]:
    out: list[dict] = []
    for st in (result.get("data") or {}).get("steps") or []:
        sid = st.get("id")
        if st.get("type") == "harmonic" and st.get("frequencies_hz"):
            f = st["frequencies_hz"]
            pk, sp = st.get("peak") or {}, st.get("stress_peak") or {}
            out.append({"step": sid, "title": T(f"分析步 {sid}：最大位移幅值—频率"), "x_label": T("频率 Hz"), "y_label": T("位移幅值 mm"),
                        "x": f, "y": st["u_amp_max_mm"], "log_y": True,
                        "mark": (pk.get("frequency_hz"), pk.get("u_amp_mm")) if pk else None})
            if st.get("vm_amp_max_mpa"):
                out.append({"step": sid, "title": T(f"分析步 {sid}：最大 von Mises 应力幅值—频率"), "x_label": T("频率 Hz"),
                            "y_label": T("应力幅值 MPa"), "x": f, "y": st["vm_amp_max_mpa"], "log_y": True,
                            "mark": (sp.get("frequency_hz"), sp.get("vm_amp_max_mpa")) if sp else None})
        if st.get("type") == "transient" and st.get("times_s"):
            for p in st.get("probes") or []:
                u = p.get("u_mm") or []
                if len(u) == 3:
                    mag = [(a * a + b * b + c * c) ** 0.5 for a, b, c in zip(*u, strict=True)]
                    out.append({"step": sid, "title": T(f"分析步 {sid}：测点 {p['id']} 位移—时间"), "x_label": T("时间 s"),
                                "y_label": T("位移 mm"), "x": st["times_s"], "y": mag, "log_y": False, "mark": None})
    return out


def thermal_charts(result: dict) -> list[dict]:
    d = result.get("data") or {}
    series = (d.get("stats") or d).get("series") if isinstance(d, dict) else None
    if not series:
        return []
    t = [r[0] for r in series]
    return [{"step": "thermal", "title": T("瞬态温度场：最高 / 平均温度—时间"), "x_label": T("时间 s"), "y_label": T("温度 ℃"),
             "x": t, "y": [r[1] for r in series], "y2": [r[2] for r in series], "labels": (T("最高"), T("平均")),
             "log_y": False, "mark": None}]


def draw(items: list[dict], png: str | Path) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    plt.rcParams["font.sans-serif"] = FONTS
    plt.rcParams["axes.unicode_minus"] = False
    n = max(len(items), 1)
    fig, axes = plt.subplots(n, 1, figsize=(8, 3.2 * n), squeeze=False)
    for ax, c in zip(axes[:, 0], items, strict=False):
        ax.plot(c["x"], c["y"], color="#2f43c9", lw=1.6, label=(c.get("labels") or (None,))[0])
        if c.get("y2") is not None:
            ax.plot(c["x"], c["y2"], color="#d24a2c", lw=1.6, label=c["labels"][1])
            ax.legend(loc="best", frameon=False)
        if c.get("log_y") and min(c["y"]) > 0:
            ax.set_yscale("log")
        m = c.get("mark")
        if m and m[0] is not None and m[1] is not None:
            ax.plot([m[0]], [m[1]], "o", color="#d24a2c")
            ax.annotate(f"{m[0]:.4g} Hz, {m[1]:.4g}", (m[0], m[1]), textcoords="offset points", xytext=(8, 6), fontsize=9)
        ax.set_title(c["title"], fontsize=11, loc="left")
        ax.set_xlabel(c["x_label"])
        ax.set_ylabel(c["y_label"])
        ax.grid(True, color="#e3e6ea", lw=0.6)
    fig.tight_layout()
    png = Path(png)
    png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png, dpi=110)
    plt.close(fig)
    return png
