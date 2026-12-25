"""带初始缺陷的压溃载荷（细则-F15 决定 3，ADR-0313）。不联网、不调用 LLM；调用本机 CalculiX。

做法：线性屈曲 → 失稳形状乘缺陷幅值加到网格上 → 大变形逐步加载。壳走 structural.solve_once，实体走 solve.solve_bodies。
失稳的认定不看“求解器停没停”，看切线刚度：每单位载荷的位移增速涨到最初的 20 倍（切线刚度降到 5 %）才算，
并分清载荷顶点、突然跳变、稳定地变软三种情形。
临近极限时再做一次特征值屈曲不可用（预研：离压溃只差 2 % 时仍报约两倍余量）。
"""

from __future__ import annotations

import copy
import math

from analysis.fea import trust

TANGENT_MIN = 0.05         # 切线刚度降到最初的 5 % 以下算压溃
CLOSE_MODES = 0.10         # 屈曲载荷相差 10 % 以内的各阶形状都试
MAX_SHAPES = 3
REQUIRED = 3.0             # 与附带屈曲核查的判据一致（safety.BUCKLE_MARGIN）
OVER = 1.2                 # 不写 max_load_factor 时加到线性屈曲系数的 1.2 倍
JUMP = 5.0                 # 一个增量的位移增速比前后都大 5 倍：跳变
SOFT_OF_LINEAR = 1 - math.sqrt(TANGENT_MIN)   # 缺陷弯曲 w = w0/(1−P/Pc)，增速 ∝ (1−P/Pc)^−2，到 20 倍时 P/Pc = 1 − 1/√20 = 0.776
MESH_RATIO = 1.4
MESH_TOL = 0.05
MAX_INC, MIN_INC = 0.05, 1e-4
LIMITS = ["压溃载荷用线性屈曲的形状当初始缺陷：真实零件的缺陷形状不一样，这是估计；重要零件要用实测形状或做试验",
          "载荷按同一个比例一起加大；没有计入残余应力、加载偏心（除非已经画在模型里）和动态冲击"]


def decide(rows: list[tuple[float, float]], completed: bool) -> dict:
    """rows：每个收敛增量的（载荷倍数, 位移增速）。→ {factor, kind, collapsed, tangent_ratio}。切线刚度 = 最初的增速 / 当时的增速
    - limit：算不下去、且切线刚度已降到 5 % 以下 → 载荷顶点，最后一个收敛的载荷就是压溃载荷；
    - snap：某一个增量突然跳了很远、之后又变硬 → 跳到了另一个平衡位置，取跳之前的载荷；
    - soft：一直算得下去，但位移越涨越快（细长杆、板的失稳后平衡是稳定的，没有顶点）→ 取降到 5 % 之前的载荷，偏保守；
    - none：加满都没变软，只知道“大于”；unknown：刚度没掉就停了，是没有收敛"""
    if not rows or rows[0][1] <= 0:
        return {"factor": None, "kind": "unknown", "collapsed": None, "tangent_ratio": None}
    k = [rows[0][1] / r if r > 0 else 1.0 for _f, r in rows]
    out = {"tangent_ratio": round(min(k), 5)}
    jump = next((i for i in range(1, len(k) - 1) if k[i] < TANGENT_MIN and rows[i][1] > JUMP * rows[i + 1][1] and rows[i][1] > JUMP * rows[i - 1][1]), None)
    if jump is not None:
        return {"factor": round(rows[jump - 1][0], 6), "kind": "snap", "collapsed": True, **out}
    if not completed:
        end = k[-1] < TANGENT_MIN
        return {"factor": round(rows[-1][0], 6), "kind": "limit" if end else "unknown", "collapsed": True if end else None, **out}
    low = next((i for i, v in enumerate(k) if v < TANGENT_MIN), None)
    if low is not None:
        return {"factor": round(rows[max(low - 1, 0)][0], 6), "kind": "soft", "collapsed": True, **out}
    return {"factor": round(rows[-1][0], 6), "kind": "none", "collapsed": False, **out}


def disp_at(curve: list[dict], factor: float) -> float | None:
    """加载曲线上某个载荷倍数下的最大位移（线性插值，从零载荷起）；超出曲线 → None"""
    f0 = u0 = 0.0
    for p in curve:
        f, u = p["load_factor"], p["u_max_mm"]
        if f >= factor:
            return u if f == f0 else u0 + (u - u0) * (factor - f0) / (f - f0)
        f0, u0 = f, u
    return None


def knockdown(r_mm: float, t_mm: float, length_mm: float) -> dict:
    """NASA/SP-8007-2020/REV 2 第 4.1.1.1 节，各向同性圆筒轴压：γ = 1 − 0.901(1 − e^(−φ))，φ = √(r/t)/16（r/t < 1500）"""
    rt = r_mm / t_mm
    if rt >= 1500:
        return {"applicable": False, "r_over_t": round(rt, 3), "note": f"r/t = {rt:.4g}，超出 NASA SP-8007 公式的范围（< 1500）"}
    phi = math.sqrt(rt) / 16
    out = {"applicable": True, "r_over_t": round(rt, 3), "l_over_r": round(length_mm / r_mm, 3), "gamma": round(1 - 0.901 * (1 - math.exp(-phi)), 5)}
    if length_mm / r_mm > 5:
        out["note"] = f"L/r = {length_mm / r_mm:.3g} 大于 5：这个范围没有试验验证，折减系数谨慎使用"
    return out


def axial_cylinder(body: dict, loads: list) -> dict | None:
    """是不是轴向受压的薄壁圆筒（壳）：全部面同轴、同半径、合起来是整圈；载荷只有沿轴的力。是 → 半径、长度"""
    from analysis.fea.geometry import faces

    if body.get("kind") != "shell" or not loads or any(x["type"] != "force" for x in loads):
        return None
    fs = faces(body["step_path"])[0]
    if not fs or any(f["kind"] != "cylinder" or not f.get("axis") or not f.get("radius_mm") for f in fs):
        return None
    ax, r, o = fs[0]["axis"], float(fs[0]["radius_mm"]), fs[0]["axis_origin"]
    for f in fs:
        d = [a - b for a, b in zip(f["axis_origin"], o, strict=True)]
        along = sum(a * b for a, b in zip(d, ax, strict=True))
        if abs(abs(sum(a * b for a, b in zip(f["axis"], ax, strict=True))) - 1) > 1e-6 or abs(f["radius_mm"] - r) > 1e-6 * r \
                or math.sqrt(max(sum(x * x for x in d) - along ** 2, 0.0)) > 1e-6 * r:
            return None
    i = max(range(3), key=lambda k: abs(ax[k]))
    if abs(ax[i]) < 0.9999:                                   # 轴线不沿坐标轴时长度用面积换算
        length = sum(f["area_mm2"] for f in fs) / (2 * math.pi * r)
    else:
        length = max(f["bbox"][i + 3] for f in fs) - min(f["bbox"][i] for f in fs)
    if abs(sum(f["area_mm2"] for f in fs) / (2 * math.pi * r * length) - 1) > 0.01:      # 不是整圈，或开了孔
        return None
    for x in loads:
        v = x["vector_n"]
        n = math.sqrt(sum(c * c for c in v))
        if abs(abs(sum(a * b for a, b in zip(v, ax, strict=True))) / n - 1) > 1e-6:
            return None
    return {"radius_mm": r, "length_mm": length}


def scale_loads(loads: list, k: float) -> list:
    """全部载荷乘 k（离心按转速平方）"""
    out = copy.deepcopy(loads)
    for x in out:
        for key in ("vector_n", "force_n", "vector_nm", "vector_nmm", "acceleration_m_s2"):
            if key in x:
                x[key] = [v * k for v in x[key]]
        for key in ("value_mpa", "value_nm"):
            if key in x:
                x[key] *= k
        if x["type"] == "centrifugal":
            for key in ("speed_rpm", "omega_rad_s"):
                if key in x:
                    x[key] *= math.sqrt(k)
    return out


def run(st: dict, buckle, nonlinear, *, convergence: bool, cylinder: dict | None = None, thickness_mm: float | None = None,
        composite: bool = False) -> tuple[dict, dict]:
    """buckle(refine) → {"load_factors", "shapes", "mesh_quality", …}；
    nonlinear(shape, amplitude, max_factor, refine) → {"rows": [(倍数, 增速)], "u": [位移], "completed", "seconds", "nodes"}"""
    from analysis.fea import scale, solve

    amp, need = float(st["imperfection"]["amplitude_mm"]), float(st.get("required_factor", REQUIRED))
    solve.stage("压溃：线性屈曲")
    b = buckle(1.0)
    lf = b["load_factors"]
    pos = [i for i, f in enumerate(lf) if f > 0]
    out = {"linear_load_factors": lf, "imperfection_mm": amp, "imperfection_basis": st["imperfection"]["basis"], "required_factor": need,
           "nodes": b.get("nodes"), "elements": b.get("elements"), "mesh_size_mm": b.get("mesh_size_mm"), "mesh_quality": b.get("mesh_quality"), "runs": []}
    if thickness_mm:
        out["imperfection_over_thickness"] = round(amp / thickness_mm, 4)
    items = [trust.mesh_quality(b["mesh_quality"])] if b.get("mesh_quality") else []
    if not pos:
        items.append(trust.item("压溃", trust.UNKNOWN, "线性屈曲没有给出正的系数：载荷方向上不会受压失稳，或者支承、载荷有问题", "检查载荷方向和支承"))
        return out, {"verdict": trust.verdict(items), "items": items}
    l1 = lf[pos[0]]
    top = float(st.get("max_load_factor") or OVER * l1)
    out["max_load_factor"] = round(top, 6)
    shapes = [i for i in pos if lf[i] <= l1 * (1 + CLOSE_MODES)][:MAX_SHAPES]
    both = (1,) if cylinder else (1, -1)                              # 整圈圆筒：形状反号等于转一个角度，不必都算
    cases = [(i, 1.0, s) for i in shapes for s in (both if i == shapes[0] else (1,))]
    extra = 2 if st.get("sensitivity", True) else 0
    total = len(cases) + extra + (4 if convergence else 0)

    def one(i, k, sign, refine=1.0, shp=None):
        solve.stage(f"压溃：第 {len(out['runs']) + 1} 次加载（第 {i + 1} 阶形状，缺陷 {k * amp:g} mm）")
        r = nonlinear((shp or b["shapes"])[i], sign * k * amp, top, refine)
        d = decide(r["rows"], r["completed"])
        row = {"mode": i + 1, "amplitude_mm": round(sign * k * amp, 9), "refine": refine, **d, "u_max_mm": r["u"][-1] if r["u"] else None,
               "nodes": r.get("nodes"), "seconds": r.get("seconds"),
               "curve": [{"load_factor": round(f, 6), "u_max_mm": round(u, 8)} for (f, _v), u in zip(r["rows"], r["u"], strict=True)]}
        out["runs"].append(row)
        return row

    got = []
    for n, (i, k, s) in enumerate(cases):
        got.append(one(i, k, s))
        if n == 0 and total > 1:                                    # 第一遍算完就知道后面要多久：超过 5 分钟先问
            scale.confirm({"seconds": round((got[0]["seconds"] or 0) * (total - 1), 1), "nodes": got[0]["nodes"], "mb": None, "nonlinear": True},
                          "压溃分析余下的加载", scale.LEVELS_ASK_SECONDS)
    bad = [r for r in got if r["collapsed"] is None]
    if bad:
        r = bad[0]
        items.append(trust.item("压溃", trust.UNKNOWN,
                                f"加到 {r['factor'] or 0:.4g} 倍时算不下去了，但切线刚度还有最初的 {r['tangent_ratio'] or 1:.0%}：是求解器没有收敛，不能当成失稳",
                                "把网格调细一点，或检查局部有没有点载荷、尖角", tangent_ratio=r["tangent_ratio"]))
        return out, {"verdict": trust.verdict(items), "items": items}
    worst = min(got, key=lambda r: (not r["collapsed"], r["factor"]))
    hit = bool(worst["collapsed"])
    out.update(collapse_factor=worst["factor"] if hit else None, collapse_above=None if hit else round(top, 6), worst_mode=worst["mode"], kind=worst["kind"],
               knockdown_from_imperfection=round(worst["factor"] / l1, 4) if hit else None)
    use, src = worst["factor"], "带缺陷的计算值"
    if cylinder and thickness_mm:
        if composite:
            out["nasa_sp8007"] = {"applicable": False, "note": "铺层圆筒不套用各向同性圆筒的折减公式"}
        else:
            kd = knockdown(cylinder["radius_mm"], thickness_mm, cylinder["length_mm"])
            out["nasa_sp8007"] = kd
            if kd["applicable"]:
                kd["factor"] = round(kd["gamma"] * l1, 6)
                if kd["factor"] < use:
                    use, src = kd["factor"], "NASA SP-8007 经验折减值"
    out["governing_factor"], out["governing_source"] = round(use, 6), src
    f = f"{worst['factor']:.4g}"
    what = {"limit": f"在工作载荷的 {f} 倍压溃", "snap": f"在工作载荷的 {f} 倍突然跳变（失稳）",
            "soft": f"没有载荷顶点，但从工作载荷的 {f} 倍起位移急剧增大", "none": f"加到工作载荷的 {f} 倍仍没有失稳"}[worst["kind"]]
    txt = f"{what}（线性屈曲 {l1:.4g} 倍）；判断用{src} {use:.4g} 倍，要求不小于 {need:g} 倍"
    items.append(trust.item("压溃", trust.PASS if use >= need else trust.FAIL if hit or src.startswith("NASA") else trust.UNKNOWN, txt,
                            "加厚、加筋、缩短受压长度，或降低载荷" if hit else "把最大加载倍数调大后重算", factor=use, required=need))
    if extra:
        sg = 1 if worst["amplitude_mm"] > 0 else -1
        half, two = one(worst["mode"] - 1, 0.5, sg), one(worst["mode"] - 1, 2.0, sg)
        out["sensitivity"] = [{"amplitude_mm": abs(r["amplitude_mm"]), "factor": r["factor"], "collapsed": r["collapsed"]} for r in (half, worst, two)]
        if two["collapsed"] is None or half["collapsed"] is None:
            items.append(trust.item("缺陷敏感度", trust.UNKNOWN, "缺陷取 0.5 倍或 2 倍时没有算收敛，说不清缺陷的影响", "把网格调细一点后重算"))
        elif worst["kind"] == "soft" and two["kind"] == "soft":
            # 没有顶点时判据总在线性屈曲的约 78 % 触发，和缺陷大小无关：不能说成“缺陷没有影响”，影响在变形上
            at = min(half["factor"], worst["factor"], two["factor"])
            u = [disp_at(r["curve"], at) for r in (half, worst, two)]
            for row, v in zip(out["sensitivity"], u, strict=True):
                row.update(at_factor=at, u_max_mm=v)
            items.append(trust.item("缺陷敏感度", trust.UNKNOWN,
                                    f"这种失稳没有载荷顶点，上面的倍数约为线性屈曲的 {SOFT_OF_LINEAR:.0%}，由判据决定，看不出缺陷的影响；"
                                    f"缺陷影响的是变形：在 {at:.4g} 倍载荷下，缺陷取 0.5、1、2 倍时最大位移 {u[0]:.4g}、{u[1]:.4g}、{u[2]:.4g} mm",
                                    "按允许的变形和应力判断能不能用；缺陷幅值要查实", at_factor=at))
        else:
            drop = 1 - two["factor"] / worst["factor"]
            ok = two["factor"] >= need
            items.append(trust.item("缺陷敏感度", trust.PASS if ok else trust.UNKNOWN,
                                    f"缺陷大一倍时为 {two['factor']:.4g} 倍（{'降 ' + format(drop, '.0%') if drop > 5e-3 else '几乎不变'}）"
                                    + ("，仍够" if ok else "，低于要求：结论全靠缺陷不超过填的幅值"),
                                    "把缺陷幅值查实（实测），或加大余量", drop_ratio=round(drop, 4)))
    else:
        items.append(trust.item("缺陷敏感度", trust.UNKNOWN, "没有核查缺陷大小的影响", "勾上“敏感度核查”后重算"))
    if convergence:
        solve.stage("压溃：加密网格复核")
        b2 = buckle(1 / MESH_RATIO)
        sg = 1 if worst["amplitude_mm"] > 0 else -1
        if len(shapes) > 1:                                         # 形状相近的几阶加密后会换次序：同样的几个都试，取最低
            fine = [one(i, 1.0, sg, 1 / MESH_RATIO, b2["shapes"]) for i in shapes if i < len(b2["shapes"])]
        else:                                                       # 特征向量的正负号是任意的：两个方向都试
            fine = [one(shapes[0], 1.0, s, 1 / MESH_RATIO, b2["shapes"]) for s in both]
        out["linear_load_factors_fine"] = b2["load_factors"]
        if any(r["collapsed"] is None for r in fine):
            items.append(trust.item("网格收敛（压溃载荷）", trust.UNKNOWN, "加密后的网格没有算收敛", "换个网格尺寸重算"))
        else:
            f2 = min(r["factor"] for r in fine)
            d = abs(f2 / worst["factor"] - 1)
            items.append(trust.item("网格收敛（压溃载荷）", trust.PASS if d <= MESH_TOL else trust.UNKNOWN,
                                    f"单元缩小到 1/{MESH_RATIO:g} 后为 {f2:.4g} 倍，差 {d:.1%}", "把网格调细后重算", relative_change=round(d, 5)))
    else:
        items.append(trust.item("网格收敛（压溃载荷）", trust.UNKNOWN, "没有做网格收敛核查", "勾上网格收敛核查后重算"))
    return out, {"verdict": trust.verdict(items), "items": items}
