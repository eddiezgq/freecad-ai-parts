"""结果曲线（细则-F2.5 G2、G3）：谐响应、瞬态、瞬态温度场的结果是曲线，不是逐点场，进不了 FEM 的后处理；
这里从结果文件取数画图，存进工作目录，界面里打开看。不需要 FreeCAD；数全部来自结果文件，不另算。

- `charts(result)`：结构结果 → 图的清单（每张：标题、横纵轴名、横纵坐标、峰值标注）。
- `thermal_charts(result)`：热分析（瞬态）→ 最高、平均温度—时间（结果文件里的 series：时间、最高、平均）。
- `draw(charts, png)`：用 matplotlib 画成一张图（每张一格）。
"""

from __future__ import annotations

import math
from pathlib import Path

from assist.i18n import tr as T

FONTS = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Noto Sans SC", "PingFang SC", "WenQuanYi Zen Hei", "DejaVu Sans"]


def crack_charts(st: dict) -> list[dict]:
    """裂纹：尺寸—次数、失效评定图、前缘的应力强度因子"""
    sid, out = st["id"], []
    g = st.get("growth") or []
    if len(g) > 1:
        crit = st.get("critical_size_mm")
        out.append({"step": sid, "title": T(f"分析步 {sid}：裂纹深度—循环次数"), "x_label": T("循环次数"), "y_label": T("裂纹尺寸 mm"), "x": [p["cycles"] for p in g],
                    "y": [p["depth_mm"] for p in g], "y2": [p["half_length_mm"] for p in g], "labels": (T("深度 a"), T("半长 c")), "log_y": False,
                    "mark": (g[-1]["cycles"], crit[0]) if crit else None, "mark_text": T("临界深度")})
    f = st.get("fad")
    if f:
        out.append({"step": sid, "title": T(f"分析步 {sid}：失效评定图（点在曲线下面为安全）"), "x_label": T("Lr = 载荷 ÷ 塑性极限载荷"), "y_label": T("Kr = 应力强度因子 ÷ 断裂韧度"),
                    "x": [p[0] for p in f["curve"]], "y": [p[1] for p in f["curve"]], "log_y": False,
                    "mark": (f["lr"], f["kr"]) if f.get("kr") is not None else None, "mark_text": T("评定点 Kr =")})
    fr = st["front"]
    out.append({"step": sid, "title": T(f"分析步 {sid}：裂纹前缘的应力强度因子（沿前缘）"), "x_label": T("沿前缘的距离 mm"), "y_label": "K, MPa·√m", "x": fr["s_mm"],
                "y": fr["k1_mpa_sqrt_m"], "log_y": False, "mark": None})
    return out


WHIRL = {"forward": "正进动", "backward": "反进动", "mixed": "直线晃动"}


def _nan(ys) -> list:
    return [float("nan") if v is None else v for v in ys]


def place_name(p: dict) -> str:
    return f"{T('轴承' if p['where'] == 'bearing' else '不平衡量')} {p['name']}"


def rotor_charts(st: dict) -> list[dict]:
    """转子（细则-F18）：坎贝尔图（圆点 = 会被不平衡量激起来的临界转速）、各处振幅—转速"""
    sid, c = st["id"], st["campbell"]
    x = c["speed_rpm"]
    top = max(1.15 * x[-1] / 60, *(ln["hz"][0] for ln in c["lines"][:2]))
    lines, seen = [], set()
    for ln in c["lines"]:
        name = WHIRL[ln["whirl"]]
        lines.append({"x": x, "y": ln["hz"], "label": None if name in seen else T(name),
                      "color": {"forward": "#2f43c9", "backward": "#d24a2c"}.get(ln["whirl"], "#7a5bb5"), "style": "-"})
        seen.add(name)
    for k, nm in (("torsion", "扭转"), ("axial", "轴向")):
        for j, m in enumerate([m for m in st.get("other_modes") or [] if m["kind"] == k and m["hz"] > 0]):
            lines.append({"x": [x[0], x[-1]], "y": [m["hz"]] * 2, "label": None if j else T(nm), "color": "#9aa3b5", "style": "--" if k == "torsion" else ":"})
    lines.append({"x": [x[0], x[-1]], "y": [x[0] / 60, x[-1] / 60], "label": T("频率 = 转速"), "color": "#1f2430", "style": ":"})
    crit = [k for k in st["criticals"] if k["excited"] and k["in_range"]]
    out = [{"step": sid, "title": T(f"分析步 {sid}：坎贝尔图（各阶频率随转速的变化）"), "x_label": T("转速 转/分"), "y_label": T("频率 Hz"), "x": x, "y": [],
            "lines": lines, "y_top": top, "points_at": [(k["rpm"], k["rpm"] / 60, f"{k['rpm']:.0f}") for k in crit], "log_y": False, "mark": None}]
    r = st.get("response")
    for p in (r or {}).get("places") or []:
        pk = p.get("peak")
        out.append({"step": sid, "title": T(f"分析步 {sid}：振幅—转速，") + place_name(p), "x_label": T("转速 转/分"), "y_label": T("振幅 µm"),
                    "x": r["speed_rpm"], "y": _nan(p["amplitude_um"]), "log_y": True,
                    "mark": (pk["rpm"], pk["amplitude_um"]) if pk else None, "mark_text": T("峰值 µm")})
    return out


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
        if st.get("type") == "response_spectrum" and st.get("modes"):
            out.append({"step": sid, "title": T(f"分析步 {sid}：各阶固有频率处的谱加速度"), "x_label": T("频率 Hz"), "y_label": T("加速度 m/s²"),
                        "x": [m["hz"] for m in st["modes"]], "y": [m["accel_m_s2"] for m in st["modes"]], "log_y": False, "mark": None, "points": True})
        for ln in st.get("linearized") or []:                     # 应力线性化（细则-F13 PR ⑥）：画环向（或切向）分布与线性化直线
            if ln.get("curve"):
                k = "hoop" if "hoop" in ln["curve"] else "tangent1"
                x, m, b = ln["curve"]["distance_mm"], ln["membrane"][k], ln["bending_start"][k]
                out.append({"step": sid, "title": T(f"分析步 {sid}：线性化 {ln['id']}，环向应力沿壁厚") if k == "hoop" else T(f"分析步 {sid}：线性化 {ln['id']}，切向应力沿壁厚"),
                            "x_label": T("离起点 mm"), "y_label": T("应力 MPa"), "x": x, "y": ln["curve"][k],
                            "y2": [m + b * (1 - 2 * v / x[-1]) for v in x], "labels": (T("有限元"), T("薄膜 + 弯曲")), "log_y": False, "mark": None})
        for b in st.get("bolt_history") or []:                    # 预紧力松弛（细则-F15 决定 5）
            out.append({"step": sid, "title": T(f"分析步 {sid}：螺栓 {b['id']} 的拉力—时间（松弛）"), "x_label": T("时间 h"), "y_label": T("力 N"),
                        "x": b["time_h"], "y": b["force_n"], "log_y": False, "mark": None})
        if st.get("type") == "creep" and st.get("creep_history"):   # 细则-F14 决定 3
            ch = st["creep_history"]
            for key, title, unit in (("u_max_mm", T(f"分析步 {sid}：最大位移—时间（蠕变）"), T("位移 mm")),
                                     ("vm_max_mpa", T(f"分析步 {sid}：最大 von Mises 应力—时间（蠕变）"), T("应力 MPa")),
                                     ("creep_strain_max", T(f"分析步 {sid}：最大蠕变应变—时间"), T("蠕变应变"))):
                out.append({"step": sid, "title": title, "x_label": T("时间 h"), "y_label": unit, "x": ch["time_h"], "y": ch[key], "log_y": False, "mark": None})
        if st.get("type") in ("fracture", "crack_growth") and st.get("front"):       # 裂纹（细则-F16）
            out += crack_charts(st)
        if st.get("type") == "rotor" and st.get("campbell"):          # 转子（细则-F18）
            out += rotor_charts(st)
        if st.get("type") == "collapse" and st.get("runs"):       # 压溃（细则-F15 决定 3）
            w = next((r for r in st["runs"] if r["factor"] == st.get("collapse_factor") and r["mode"] == st.get("worst_mode")), st["runs"][0])
            out.append({"step": sid, "title": T(f"分析步 {sid}：载荷倍数—最大位移（缺陷 {abs(w['amplitude_mm']):g} mm）"), "x_label": T("位移 mm"),
                        "y_label": T("工作载荷的倍数"), "x": [0.0] + [c["u_max_mm"] for c in w["curve"]], "y": [0.0] + [c["load_factor"] for c in w["curve"]],
                        "log_y": False, "mark": None})
            if st.get("sensitivity"):
                soft = all(r.get("u_max_mm") is not None for r in st["sensitivity"])      # 没有顶点的失稳：倍数与缺陷无关，画变形
                out.append({"step": sid, "title": T(f"分析步 {sid}：初始缺陷—最大位移（{st['sensitivity'][0]['at_factor']:.4g} 倍载荷）") if soft
                            else T(f"分析步 {sid}：初始缺陷—承载"), "x_label": T("缺陷幅值 mm"), "y_label": T("位移 mm") if soft else T("工作载荷的倍数"),
                            "x": [r["amplitude_mm"] for r in st["sensitivity"]], "y": [r["u_max_mm" if soft else "factor"] for r in st["sensitivity"]],
                            "log_y": False, "mark": None})
        hist = (st.get("nonlinear") or {}).get("history") or []
        if hist and "u_rate_mm" in hist[0]:                       # 壳的大变形（细则-F15 决定 4）：给定位移时画驱动力—位移，否则载荷比例—位移
            from analysis.fea.structural import drive_curve

            pts, pk = drive_curve(hist), st["nonlinear"].get("peak")
            if pts:
                out.append({"step": sid, "title": T(f"分析步 {sid}：力—给定位移"), "x_label": T("位移 mm"), "y_label": T("力 N"),
                            "x": [0.0] + [d for d, _f in pts], "y": [0.0] + [f for _d, f in pts], "log_y": False,
                            "mark": (pk["displacement_mm"], pk["force_n"]) if pk else None, "mark_text": T("失稳顶点")})
            else:
                out.append({"step": sid, "title": T(f"分析步 {sid}：载荷比例—最大位移"), "x_label": T("位移 mm"), "y_label": T("载荷比例"),
                            "x": [0.0] + [h["u_max_mm"] for h in hist], "y": [0.0] + [h["load_fraction"] for h in hist], "log_y": False, "mark": None})
        ad = st.get("adaptive")
        if ad and len(ad["rounds"]) > 1:                          # 细则-F14 决定 4
            out.append({"step": sid, "title": T(f"分析步 {sid}：按误差加密，误差—节点数"), "x_label": T("节点数"), "y_label": T("误差 %"),
                        "x": [r["nodes"] for r in ad["rounds"]], "y": [100 * r["error_ratio_elsewhere"] for r in ad["rounds"]],
                        "y2": [100 * ad["target_error_ratio"]] * len(ad["rounds"]), "labels": (T("误差估计"), T("目标")), "log_y": False, "mark": None})
        if st.get("type") == "transient" and st.get("method") == "direct" and st.get("times_s"):
            for key, title, unit in (("u_max_curve_mm", T(f"分析步 {sid}：全模型最大位移—时间"), T("位移 mm")),
                                     ("vm_max_curve_mpa", T(f"分析步 {sid}：全模型最大 von Mises 应力—时间"), T("应力 MPa"))):
                out.append({"step": sid, "title": title, "x_label": T("时间 s"), "y_label": unit,
                            "x": st["times_s"], "y": st[key], "log_y": False, "mark": None})
            for c in st.get("contact_forces") or []:
                out.append({"step": sid, "title": T(f"分析步 {sid}：接触 {c['id']} 的法向合力—时间"), "x_label": T("时间 s"), "y_label": T("力 N"),
                            "x": st["times_s"], "y": [float("nan") if v is None else v for v in c["normal_force_n"]], "log_y": False, "mark": None})
        if st.get("type") == "drop" and st.get("force_curve"):       # 跌落（细则-F20）
            from freecad_addon.fc import fem_drop

            out += fem_drop.charts(st)
        if st.get("type") in ("transient", "drop") and st.get("times_s"):
            for p in st.get("probes") or []:
                u = p.get("u_mm") or []
                if len(u) == 3:
                    mag = [(a * a + b * b + c * c) ** 0.5 for a, b, c in zip(*u, strict=True)]
                    out.append({"step": sid, "title": T(f"分析步 {sid}：测点 {p['id']} 位移—时间"), "x_label": T("时间 s"),
                                "y_label": T("位移 mm"), "x": st["times_s"], "y": mag, "log_y": False, "mark": None})
    return out


AXIS_NAMES = (("N", "轴力", "N"), ("Vy", "剪力", "N"), ("Vz", "剪力", "N"), ("T", "扭矩", "N·mm"),
              ("My", "弯矩", "N·mm"), ("Mz", "弯矩", "N·mm"))
AXIS_TOL = 0.01                       # 独立 Timoshenko 复核与 CalculiX 差多少以内才画（细则-F5b 决定 2）


def _chain(diagram: list[dict]) -> list[tuple[dict, bool]] | None:
    """梁单元首尾相连排成一条线（(单元, 是否反向)）；有分叉、断开就返回 None"""
    def key(p):
        return tuple(round(float(x), 6) for x in p)
    ends: dict = {}
    for i, e in enumerate(diagram):
        for k in ("a_mm", "b_mm"):
            ends.setdefault(key(e[k]), []).append(i)
    if any(len(v) > 2 for v in ends.values()):
        return None
    tips = [p for p, v in ends.items() if len(v) == 1]
    if len(tips) != 2:
        return None
    start = min(tips)
    out, used, here = [], set(), start
    while len(out) < len(diagram):
        nxt = [i for i in ends[here] if i not in used]
        if not nxt:
            return None
        i = nxt[0]
        used.add(i)
        rev = key(diagram[i]["a_mm"]) != here
        out.append((diagram[i], rev))
        here = key(diagram[i]["a_mm"] if rev else diagram[i]["b_mm"])
    return out


def axis_charts(st: dict) -> tuple[list[dict], str | None]:
    """梁的“沿轴线”：轴力、两向剪力、扭矩、两向弯矩随弧长（细则-F5b 决定 2）。数取自独立 Timoshenko 复核的单元端力
    （frame.py 已换成两端的截面内力）；复核与 CalculiX 差 > 1 % 时不画，返回说明（结果判未知）"""
    bm = st.get("beam") or {}
    if not bm.get("diagram"):
        return [], None
    d = bm.get("review_diff_ratio")
    if d is None or d > AXIS_TOL:
        sid = st.get("id")
        if d is None:
            return [], T(f"分析步 {sid}：截面内力未知——没读到 CalculiX 的轴线位移，不画沿轴线的曲线")
        return [], T(f"分析步 {sid}：截面内力未知——独立 Timoshenko 梁程序与 CalculiX 差 {d:.2%}（超过 1 %），不画沿轴线的曲线。"
                     "把网格调细（每段梁十几个单元以上）后重算")
    seq = _chain(bm["diagram"])
    if seq is None:
        return [], T(f"分析步 {st.get('id')}：梁有分叉或断开，沿轴线的曲线这一版只画一根连续的梁；截面内力最大值见报告")
    s, xs, ys = 0.0, [], {k: [] for k, _t, _u in AXIS_NAMES}
    for e, rev in seq:
        a, b = (e["b_mm"], e["a_mm"]) if rev else (e["a_mm"], e["b_mm"])
        L = sum((float(p) - float(q)) ** 2 for p, q in zip(a, b, strict=True)) ** 0.5
        xs += [s, s + L]
        for k, _t, _u in AXIS_NAMES:
            ia, ib = float(e[f"{k}_a"]), float(e[f"{k}_b"])         # 复核程序记的已是两端的截面内力（frame.py：a 端已取负）
            ys[k] += [ib, ia] if rev else [ia, ib]
        s += L
    sid = st.get("id")
    out = []
    for k, t, u in AXIS_NAMES:
        name = f"{T(t)} {k}"
        out.append({"step": sid, "title": T(f"分析步 {sid}：沿轴线 {name}"), "x_label": T("弧长 mm"), "y_label": f"{name} ({u})",
                    "x": xs, "y": ys[k], "log_y": False, "mark": None})
    return out, None


def shell_surface(st: dict, which: str) -> dict | None:
    """壳的“表面”三选一（细则-F5b 决定 1）：上 / 中 / 下表面的最大 von Mises 与位置"""
    lay = st.get("shell_layers") or {}
    v = lay.get(f"vm_{which}_max_mpa")
    return None if v is None else {"vm_max_mpa": v, "at_mm": lay.get(f"vm_{which}_max_at"), "max_surface": lay.get("max_surface")}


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
        for ln in c.get("lines") or []:                                  # 几条线画在一张图里（坎贝尔图）
            ax.plot(ln["x"], ln["y"], ln["style"], color=ln["color"], lw=1.6, label=ln["label"])
        if c.get("lines"):
            for j, (px, py, t) in enumerate(c.get("points_at") or []):          # 一上一下错开，相近的两个不叠在一起
                ax.plot([px], [py], "o", color="#1f2430")
                ax.annotate(t, (px, py), textcoords="offset points", xytext=(8, -14) if j % 2 else (-8, 9), ha="left" if j % 2 else "right", fontsize=9)
            ax.set_ylim(0, c["y_top"])
            ax.legend(loc="upper left", frameon=False, fontsize=9, ncols=3)
        if not c.get("lines"):
            ax.plot(c["x"], c["y"], "o" if c.get("points") else "-", color="#2f43c9", lw=1.6, label=(c.get("labels") or (None,))[0])
        if c.get("markers"):
            ax.plot(c["x"], c["y"], "o", color="#2f43c9")
        if c.get("dots"):                                                # 真算过的方案（投影到这一个量上）
            ax.plot(*c["dots"], "o", color="#9aa3b5", ms=4, label=c.get("dots_label"))
            ax.legend(loc="best", frameon=False, fontsize=9)
        if c.get("y2") is not None:
            ax.plot(c["x"], c["y2"], color="#d24a2c", lw=1.6, label=c["labels"][1])
            ax.legend(loc="best", frameon=False)
        if c.get("log_y") and min((v for v in c["y"] if not math.isnan(v)), default=0) > 0:
            ax.set_yscale("log")
            if c.get("mark"):
                ax.margins(y=0.15)                                       # 峰值的标注不压标题
            ax.yaxis.set_major_formatter(lambda v, _p: f"{v:g}")         # 上标的负号在不少中文字体里是方块
        m = c.get("mark")
        if m and m[0] is not None and m[1] is not None:
            ax.plot([m[0]], [m[1]], "o", color="#d24a2c")
            ax.annotate(f"{c['mark_text']} {m[1]:.4g}" if c.get("mark_text") else f"{m[0]:.4g} Hz, {m[1]:.4g}", (m[0], m[1]), textcoords="offset points", xytext=(8, 6), fontsize=9)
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
