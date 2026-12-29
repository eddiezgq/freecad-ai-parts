"""断裂：失效评定与疲劳裂纹扩展寿命（细则-F16 决定 3–6，ADR-0326）。不联网、不调用 LLM；调用本机 CalculiX。

- 失效评定图按瑞典辐射安全局公开报告 SSM 2018:18 式 2.12–2.20（R6 方法，近似 Option 2 曲线）；
- 断裂韧度、裂纹尺寸依据没有缺省值；没给韧度时只给应力强度因子，并反算所需的最小韧度；
- 扩展寿命：每次长大一小步，重画网格重算，累加循环次数；公式不可信的那段（接近断裂）不外推。
"""

from __future__ import annotations

import itertools
import math

import numpy as np

from analysis.common import crack_growth as CG
from analysis.fea import crack as CK
from analysis.fea import trust

RANGE_TOL = 0.03          # 三个积分范围的 K 相差
METHOD_TOL = 0.10         # 能量积分与张开位移两种算法的 K 相差
MIXED = 0.20              # 滑开、撕开分量超过张开分量的 20 %：真实裂纹会拐弯
STEP_TOL = 0.05
SMALL_YIELD = 0.10        # 塑性区不超过裂纹深度、剩余壁厚的 10 %：线弹性断裂力学适用
MEAN_MARGIN = 2.0         # 扩展数据是平均线时，寿命至少要有要求的 2 倍才判通过
LIMIT_COARSEN = 2.0       # 求塑性极限的网格：前缘尺寸是算 K 的 2 倍
LIMIT_TOP = 3.0           # 塑性极限最多加到“远处开始屈服”的 3 倍
MAX_SOLVES = 60
LIMITS = ["平面裂纹、线弹性、小变形；裂纹形状保持椭圆，不算拐弯、分叉和几条裂纹的互相影响",
          "不计焊接、加工的残余应力，不计裂纹面之间的接触和摩擦",
          "受压力的零件：介质进到裂纹里会把它撑开，这一版没有算，应力强度因子偏小",
          "前缘离自由表面一个小单元以内不取值（那里的应力强度因子没有定义）；算扩展时按趋势外推到表面"]
LIMITS_GROWTH = ["裂纹扩展按等幅载荷、室温空气；不计过载后的迟滞、腐蚀环境和高温"]


# ---------- 失效评定图 ----------

def fad_curve(lr: float, yield_mpa: float, ultimate_mpa: float | None, e_mpa: float, plateau: bool = False) -> float:
    """SSM 2018:18 式 2.12–2.20：Kr 的允许值。Lr 超过截止点 → 0。没有抗拉强度时截止点取 1.0。
    plateau：可能有屈服平台的钢，Lr ≥ 1 时取连续屈服、不连续屈服两条曲线中低的一条"""
    if lr > lr_max(yield_mpa, ultimate_mpa):
        return 0.0

    def cy(x):
        return (0.3 + 0.7 * math.exp(-min(0.001 * e_mpa / yield_mpa, 0.6) * x ** 6)) / math.sqrt(1 + 0.5 * x * x)
    if lr < 1 or (lr == 1 and not plateau):
        return cy(lr)
    n = 0.3 * (1 - yield_mpa / ultimate_mpa) if ultimate_mpa else 0.0
    p = (n - 1) / (2 * n) if n > 0 else 0.0
    one = cy(1.0)
    if plateau:
        la = 1 + e_mpa * 0.0375 * max(1 - yield_mpa / 1000, 0.0) / yield_mpa
        one = min(one, 1 / math.sqrt(la + 1 / (2 * la)))
    return one * lr ** p


def lr_max(yield_mpa: float, ultimate_mpa: float | None) -> float:
    return (yield_mpa + ultimate_mpa) / 2 / yield_mpa if ultimate_mpa else 1.0


def load_margin(kr: float, lr: float, curve, cut: float) -> float:
    """载荷还能放大几倍：评定点沿原点射线走到曲线（或截止线）为止"""
    hi = cut / lr if lr > 0 else 1 / kr
    lo = 0.0
    if kr <= 0:
        return hi
    hi = min(hi, 1 / kr)
    if hi * kr <= curve(hi * lr):
        return hi
    for _ in range(80):
        m = (lo + hi) / 2
        if m * kr <= curve(m * lr):
            lo = m
        else:
            hi = m
    return lo


def needed_toughness(k: float, lr: float, need: float, curve) -> float | None:
    """载荷放大 need 倍仍合格所需的最小韧度；塑性垮塌已经不够时 → None"""
    f = curve(need * lr)
    return need * k / f if f > 0 else None


# ---------- 核查 ----------

def crack_items(c: dict) -> list[dict]:
    out = [trust.item("积分范围", trust.PASS if c["range_spread"] <= RANGE_TOL else trust.UNKNOWN,
                      f"三个大小的积分范围算出的应力强度因子相差 {c['range_spread']:.1%}（要求不超过 {RANGE_TOL:.0%}）", "把裂纹挪离尖角、小圆角，或把网格调细后重算",
                      spread=round(c["range_spread"], 5)),
           trust.item("两种算法", trust.PASS if c["method_diff"] <= METHOD_TOL else trust.UNKNOWN,
                      f"能量积分与裂纹面张开位移两种算法相差 {c['method_diff']:.1%}（要求不超过 {METHOD_TOL:.0%}）", "把网格调细后重算",
                      difference=round(c["method_diff"], 5))]
    if c["state"] == "closed":
        out.append(trust.item("裂纹张开", trust.PASS, "在这组载荷下裂纹受压闭合，张开分量为 0，裂纹不会因张开而扩展", state="closed"))
    elif c["state"] == "partial":
        out.append(trust.item("裂纹张开", trust.UNKNOWN, "裂纹有一部分受压闭合；这一版不算裂纹面的接触，应力强度因子不能信", "检查载荷方向，或把裂纹面法向改成垂直于最大拉应力", state="partial"))
    else:
        out.append(trust.item("裂纹张开", trust.PASS, "整条裂纹都张开", state="open"))
    return out


def turning_item(mix: float) -> dict:
    return trust.item("裂纹拐弯", trust.PASS if mix <= MIXED else trust.UNKNOWN, f"滑开、撕开分量最大是张开分量的 {mix:.0%}" + (
        "，按平面扩展可以接受" if mix <= MIXED else "，超过 20 %：真实裂纹会拐弯，寿命不能信"), "把裂纹面法向改成垂直于最大拉应力", ratio=round(mix, 4))


def yielding_item(k: float, sy: float | None, a: float, lig: float | None) -> dict:
    if not sy:
        return trust.item("塑性区", trust.UNKNOWN, "没有屈服强度，判断不了裂纹尖端的塑性区大不大", "在断裂性能里填屈服强度")
    r = (k * CK.ROOT_M / sy) ** 2 / (6 * math.pi)
    lim = min(x for x in (a, lig) if x)
    ok = r <= SMALL_YIELD * lim
    return trust.item("塑性区", trust.PASS if ok else trust.UNKNOWN,
                      f"裂纹尖端的塑性区约 {r:.3g} mm，是裂纹深度和剩余壁厚中较小者的 {r / lim:.1%}" + ("，线弹性算法适用" if ok else "，超过 10 %：单看应力强度因子偏危险"),
                      "用失效评定图（填断裂韧度，算塑性极限载荷）", plastic_zone_mm=round(r, 6))


def _front(field: dict, c: dict) -> dict:
    return {"s_mm": [round(float(x), 5) for x in field["s_mm"]], "angle_deg": [round(math.degrees(float(x)) % 360, 3) for x in field["phi"]],
            "points_mm": [[round(float(v), 4) for v in x] for x in field["x_mm"]],
            **{n: [round(float(x), 5) for x in c[k]] for n, k in (("k1_mpa_sqrt_m", "k1"), ("k2_mpa_sqrt_m", "k2"), ("k3_mpa_sqrt_m", "k3"),
                                                                   ("k_total_mpa_sqrt_m", "k_total"))},
            "j_n_per_mm": [round(float(x), 8) for x in field["J"][-2]]}


def _geometry(crk: dict, fr: dict) -> dict:
    return {"id": crk["id"], "shape": crk["shape"], "depth_mm": fr["a"], "half_length_mm": fr["c"], "center_mm": [round(float(x), 4) for x in fr["center"]],
            "normal": [round(float(x), 6) for x in fr["normal"]], "depth_direction": [round(float(x), 6) for x in fr["deep"]],
            "normal_source": crk.get("normal_source", "given"), "moved_mm": round(fr["moved_mm"], 5), "size_basis": crk["size_basis"],
            "front_element_mm": round(fr["h"], 5), "ligament_mm": None if fr["ligament"] is None else round(fr["ligament"], 4)}


def material(body: dict, mat: dict) -> dict:
    """断裂性能：算例里写的优先，屈服、抗拉强度没写时取材料库的值"""
    f = dict(body.get("fracture") or {})
    f.setdefault("yield_mpa", mat.get("yield_strength_mpa"))
    f.setdefault("ultimate_mpa", mat.get("ultimate_strength_mpa"))
    f["e_mpa"] = float(mat["elastic_modulus_mpa"])
    f["plateau"] = mat.get("family") == "steel"
    return f


def run_fracture(st: dict, crk: dict, fm: dict, solve_crack, solve_limit) -> tuple[dict, dict, dict]:
    """solve_crack(裂纹) → (统计, 表面, 坐标系, 场)；solve_limit(时限) → {"factor", "reached", "seconds", …}"""
    from analysis.fea import solve

    solve.stage("断裂：带裂纹的网格求解")
    stats, surface, fr, field = solve_crack(crk)
    c = CK.combine(field)
    need, k = float(st.get("required_factor", 1.0)), float(c["k_total"].max())
    i = int(c["k_total"].argmax())
    out = {**stats, "crack": _geometry(crk, fr), "front": _front(field, c), "k_max_mpa_sqrt_m": round(k, 5), "k_max_angle_deg": round(math.degrees(float(field["phi"][i])) % 360, 2),
           "k_max_at_mm": [round(float(x), 4) for x in field["x_mm"][i]], "crack_state": c["state"], "required_factor": need,
           "opening_max_mm": round(field["opening_max_mm"], 8)}
    items = [trust.mesh_quality(stats["mesh_quality"]), trust.balance(stats.get("balance")), *crack_items(c)]
    kmat, sy, su = fm.get("toughness_mpa_sqrt_m"), fm.get("yield_mpa"), fm.get("ultimate_mpa")
    lim, ll = None, st.get("limit_load")
    if ll and not sy:
        items.append(trust.item("塑性极限", trust.UNKNOWN, "没有屈服强度，不能做失效评定", "在断裂性能里填屈服强度"))
    elif ll and ll["method"] == "given":
        lim = {"factor": float(ll["factor"]), "source": "given", "basis": ll["basis"]}
    elif ll:
        solve.stage("断裂：求塑性极限载荷")
        lim = {"source": "computed", **solve_limit(crk, float(ll.get("time_limit_s", 1200)), sy, stats)}
    if lim:
        out["limit_load"] = lim
    if lim and lim.get("factor"):
        lr, cut = 1 / lim["factor"], lr_max(sy, su)

        def curve(x):
            return fad_curve(x, sy, su, fm["e_mpa"], fm["plateau"])
        fad = {"lr": round(lr, 6), "lr_max": round(cut, 6), "yield_mpa": sy, "ultimate_mpa": su, "plateau": fm["plateau"],
               "curve": [[round(float(x), 4), round(curve(float(x)), 5)] for x in np.linspace(0, cut, 61)]}
        nt = needed_toughness(k, lr, need, curve)
        fad["needed_toughness_mpa_sqrt_m"] = None if nt is None else round(nt, 4)
        out["fad"] = fad
        low = "" if lim["source"] == "given" or lim.get("reached") else "（塑性极限没有算到底，用的是下限，偏安全）"
        if need * lr > cut:
            items.append(trust.item("塑性垮塌", trust.FAIL if not low else trust.UNKNOWN, f"载荷放大 {need:g} 倍时已超过塑性极限的截止点：Lr = {need * lr:.3g}，允许 {cut:.3g}{low}",
                                    "加大剩余截面、降低载荷，或换强度更高的材料", lr=round(need * lr, 5)))
        if kmat:
            m = load_margin(k / kmat, lr, curve, cut)
            fad.update(kr=round(k / kmat, 6), load_margin=round(m, 5))
            out["load_margin"] = round(m, 5)
            items.append(trust.item("失效评定", trust.PASS if m >= need else trust.UNKNOWN if low else trust.FAIL,
                                    f"Kr = {k / kmat:.3g}、Lr = {lr:.3g}：载荷还能放大 {m:.3g} 倍才到失效评定曲线，要求不小于 {need:g} 倍{low}",
                                    "修掉裂纹、降低载荷，或换断裂韧度更高的材料", load_margin=round(m, 5), required=need))
        elif nt is not None:
            items.append(trust.item("失效评定", trust.UNKNOWN, f"没有给断裂韧度，不能下结论；要合格，断裂韧度至少 {nt:.3g} MPa·√m", "填材料的断裂韧度并写出处", needed_toughness=round(nt, 4)))
    else:
        nt = need * k
        out["needed_toughness_floor_mpa_sqrt_m"] = round(nt, 4)
        if kmat and nt > kmat:
            items.append(trust.item("失效评定", trust.FAIL, f"应力强度因子 {k:.3g} × {need:g} 倍已超过断裂韧度 {kmat:g} MPa·√m（还没算塑性垮塌的影响）", "修掉裂纹、降低载荷，或换断裂韧度更高的材料"))
        else:
            items.append(trust.item("失效评定", trust.UNKNOWN, f"没有塑性极限载荷，不能做失效评定；只看脆断，断裂韧度至少要 {nt:.3g} MPa·√m，实际还要更高", "在分析步里选“算塑性极限载荷”，或填手册公式算出的值"))
        items.append(yielding_item(k, sy, fr["a"], fr["ligament"]))
    if kmat:
        out["toughness_mpa_sqrt_m"], out["toughness_basis"] = kmat, fm["toughness_basis"]
    return out, surface, {"verdict": trust.verdict(items), "items": items}


# ---------- 扩展寿命 ----------

def ends(phi: np.ndarray, k: np.ndarray, span: tuple[float, float] | None = None) -> tuple[float, float]:
    """前缘上深度方向（±90°）、长度方向（0°、180°）两处的 K：每个方向有两端时取大的。
    span：前缘的起止角（没有闭合成圈时）。取值点离自由表面有一个单元，K 朝表面升高时按最后两点直线外推到表面——不外推会低估扩展速率"""
    lo, hi = float(phi.min()), float(phi.max())
    k = np.array(k, float)
    if span:
        for i, j, edge in ((0, 1, span[0]), (-1, -2, span[1])):
            k[i] += max((k[i] - k[j]) * (edge - phi[i]) / (phi[i] - phi[j]), 0.0)

    def pick(angles):
        got = []
        for a in angles:
            for t in (a - 2 * math.pi, a, a + 2 * math.pi):
                if lo - 0.35 <= t <= hi + 0.35:
                    got.append(float(k[int(np.abs(phi - t).argmin())]))
        return max(got) if got else float(k.max())
    return pick((math.pi / 2, 1.5 * math.pi)), pick((0.0, math.pi))


def _count(p: dict, q: dict) -> float:
    """两点之间的循环次数：用长得快的那个方向，梯形积分 1/速率"""
    i = 0 if p["rate"][0] / p["size"][0] >= p["rate"][1] / p["size"][1] else 1
    if min(p["rate"][i], q["rate"][i]) <= 0:
        return math.inf
    return (q["size"][i] - p["size"][i]) * 0.5 * (1 / p["rate"][i] + 1 / q["rate"][i])


def grow(st: dict, a0: float, c0: float, law: dict, kmat: float | None, k_at) -> dict:
    """裂纹从 (a0, c0) 长到断裂、数据用完或画不了网格为止。k_at(a, c) → {"k": (深度方向, 长度方向), "k_total", "mixed", "state"}。
    每步长大 growth_step 的一半；隔一点取一点重新积分，就是整步的结果，两者之差当作步长核查"""
    r0 = float(st["min_over_max"])
    r, step = max(r0, 0.0), float(st.get("growth_step", 0.25)) / 2
    th, rng = CG.threshold(law, r), CG.trusted_range(law, r)

    def solve_at(a, c):
        q = k_at(a, c)
        dk = [(1 - r) * max(x, 0.0) for x in q["k"]]
        rate = [CG.rate_mm_per_cycle(law, x, r) if x > 0 and (th is None or x > th) else 0.0 for x in dk]
        return {"size": (a, c), "dk": dk, "rate": rate, **q}

    p = solve_at(a0, c0)
    pts, n, why, frac = [{**p, "n": 0.0}], 0.0, None, 1.0
    if p["state"] == "partial":
        why = "partial"
    elif p["state"] == "closed" or max(p["rate"]) <= 0:
        why = "no_growth"
    elif kmat and p["k_total"] >= kmat:
        why = "critical"
    elif rng and max(p["dk"]) > rng[1]:
        why = "data"
    while why is None:
        if len(pts) >= MAX_SOLVES:
            why = "solves"
            break
        g = [p["rate"][i] / p["size"][i] for i in (0, 1)]
        d = [step * p["size"][i] * g[i] / max(g) for i in (0, 1)]
        a, c = p["size"][0] + d[0], p["size"][1] + d[1]
        try:
            q = solve_at(a, c)
        except CK.CrackError as e:
            why, stop = "geometry", str(e)
            break
        dn = _count(p, q)
        if not math.isfinite(dn):
            why = "no_growth"
            break
        lead = 0 if g[0] >= g[1] else 1                                 # 慢的方向按两端平均速率修正
        q["size"] = tuple(q["size"][i] if i == lead else p["size"][i] + dn * 0.5 * (p["rate"][i] + q["rate"][i]) for i in (0, 1))
        if q["state"] != "open":
            why = "partial"
            break
        hit = []                                                       # 这一步中途就到头的：按线性插值截断
        if kmat and q["k_total"] >= kmat:
            hit.append(((kmat - p["k_total"]) / (q["k_total"] - p["k_total"]), "critical"))
        if rng and max(q["dk"]) > rng[1]:
            hit.append(((rng[1] - max(p["dk"])) / (max(q["dk"]) - max(p["dk"])), "data"))
        if hit:
            frac, why = min(hit)
            cut = {k: tuple(p[k][i] + frac * (q[k][i] - p[k][i]) for i in (0, 1)) for k in ("size", "dk", "rate", "k")}
            q = {**q, **cut, "k_total": p["k_total"] + frac * (q["k_total"] - p["k_total"])}
            dn = _count(p, q)
        n += dn
        pts.append({**q, "n": n})
        p = q
    out = {"points": pts, "cycles": n, "end": why, "r": r, "threshold": th, "range": rng}
    if why == "geometry":
        out["stopped_by"] = stop
    if len(pts) >= 3:
        keep = [*pts[0:-1:2], pts[-1]]
        full = sum(_count(x, y) for x, y in itertools.pairwise(keep))
        out["step_difference"] = abs(full / n - 1) if n else None
    return out


def _cycles_at(pts: list[dict], a: float) -> float | None:
    """裂纹深度第一次到 a 时的次数（线性插值）；没长到 → None"""
    for p, q in itertools.pairwise(pts):
        if q["size"][0] >= a > p["size"][0]:
            return p["n"] + (q["n"] - p["n"]) * (a - p["size"][0]) / (q["size"][0] - p["size"][0])
    return None


END_TEXT = {"critical": "应力强度因子达到断裂韧度", "data": "裂纹变大后超出扩展数据可信的范围，不外推", "geometry": "裂纹快穿透，或网格太大，算不下去",
            "solves": "已经算了 60 个尺寸", "no_growth": "不扩展", "partial": "裂纹有一部分闭合"}


def run_growth(st: dict, crk: dict, fm: dict, solve_crack) -> tuple[dict, dict, dict]:
    from analysis.fea import scale, solve

    law = CG.get(fm["growth"]["library"]) if "library" in fm["growth"] else dict(fm["growth"])
    first, seen = {}, []

    def k_at(a, c):
        solve.stage(f"裂纹扩展：第 {len(seen) + 1} 个尺寸（深 {a:.3g} mm）")
        fixed = {"depth_direction": first["frame"]["deep"].tolist()} if first else {}        # 坐标系以第一次为准，长大时不再重定
        try:
            stats, surface, fr, field = solve_crack({**crk, **fixed, "depth_mm": a, "half_length_mm": c})
        except solve.TooBig as e:                         # 前面的尺寸已经算出来：到此为止，不丢掉整条曲线
            if not first:
                raise
            raise CK.CrackError(str(e)) from None
        cb = CK.combine(field)
        if not first:
            first.update(stats=stats, surface=surface, frame=fr, field=field, combined=cb)
            scale.confirm({"seconds": round(12 * float(stats.get("seconds") or 0), 1), "nodes": stats.get("nodes"), "mb": None, "nonlinear": False},
                          "裂纹扩展余下的尺寸（约 12 个）", scale.LEVELS_ASK_SECONDS)
        k1 = float(cb["k1"].max())
        side = float(max(np.abs(cb["k2"]).max(), np.abs(cb["k3"]).max()))
        seen.append({"range_spread": cb["range_spread"], "method_diff": cb["method_diff"], "ligament": fr["ligament"]})
        two = ends(field["phi"], cb["k1"], None if fr["closed"] else (fr["phi0"], fr["phi1"]))
        return {"k": two, "k_total": max(float(cb["k_total"].max()), *two), "mixed": side / k1 if k1 > 0 else 0.0, "state": cb["state"]}

    a0, c0, kmat = float(crk["depth_mm"]), float(crk["half_length_mm"]), fm.get("toughness_mpa_sqrt_m")
    g = grow(st, a0, c0, law, kmat, k_at)
    pts, need, n, end = g["points"], float(st["cycles_required"]), g["cycles"], g["end"]
    last = pts[-1]
    out = {**first["stats"], "crack": _geometry(crk, first["frame"]), "front": _front(first["field"], first["combined"]), "crack_state": pts[0]["state"],
           "k_max_mpa_sqrt_m": round(pts[0]["k_total"], 5), "min_over_max": float(st["min_over_max"]), "cycles_required": need, "end": end, "end_text": END_TEXT[end],
           "cycles": None if end in ("no_growth", "partial") else round(n, 1), "solves": len(seen),
           "growth_law": {k: law[k] for k in ("id", "name", "c", "n", "walker_m", "basis", "conditions", "source", "sources") if k in law},
           "threshold_mpa_sqrt_m": g["threshold"], "trusted_range_mpa_sqrt_m": g["range"],
           "growth": [{"cycles": round(p["n"], 1), "depth_mm": round(p["size"][0], 5), "half_length_mm": round(p["size"][1], 5),
                       "delta_k_depth": round(p["dk"][0], 4), "delta_k_length": round(p["dk"][1], 4), "k_total": round(p["k_total"], 4)} for p in pts]}
    if g.get("stopped_by"):
        out["stopped_by"] = g["stopped_by"]
    worst = {"range_spread": max(x["range_spread"] for x in seen), "method_diff": max(x["method_diff"] for x in seen), "state": pts[0]["state"]}
    items = [trust.mesh_quality(first["stats"]["mesh_quality"]), trust.balance(first["stats"].get("balance")), *crack_items(worst)]
    if end == "no_growth" and len(pts) == 1:
        dk = max(pts[0]["dk"])
        if pts[0]["state"] == "closed":
            items.append(trust.item("扩展寿命", trust.PASS, "裂纹在最大载荷下闭合，不扩展"))
        else:
            near = dk * math.sqrt(2) > g["threshold"]                    # 深一倍时 K 约大 √2 倍
            items.append(trust.item("扩展寿命", trust.UNKNOWN if near else trust.PASS, f"应力强度因子变化范围 {dk:.3g}，低于门槛值 {g['threshold']:.3g} MPa·√m：裂纹不扩展"
                                    + ("；但余量小，裂纹如果深一倍就会开始扩展" if near else ""), "把裂纹尺寸查实，或把裂纹尺寸改大一倍再算一次寿命", delta_k=round(dk, 4)))
        if kmat and pts[0]["k_total"] >= kmat:
            items.append(trust.item("断裂", trust.FAIL, f"应力强度因子 {pts[0]['k_total']:.3g} 已达到断裂韧度 {kmat:g} MPa·√m", "修掉裂纹或降低载荷"))
        return out, first["surface"], {"verdict": trust.verdict(items), "items": items}
    if end == "partial":
        items.append(trust.item("扩展寿命", trust.UNKNOWN, "裂纹有一部分闭合，算不出可信的寿命", "检查载荷方向和裂纹面的法向"))
        return out, first["surface"], {"verdict": trust.verdict(items), "items": items}
    out["final_size_mm"] = [round(x, 4) for x in last["size"]]
    if end == "critical":
        out["critical_size_mm"] = out["final_size_mm"]
    enough = n >= need
    if end == "critical" and len(pts) == 1:
        items.append(trust.item("扩展寿命", trust.FAIL, f"现在的应力强度因子 {last['k_total']:.3g} 已达到断裂韧度 {kmat:g} MPa·√m", "修掉裂纹或降低载荷", cycles=0))
    else:
        v = trust.PASS if enough and kmat else trust.FAIL if not enough and end == "critical" else trust.UNKNOWN
        items.append(trust.item("扩展寿命", v, f"从深 {a0:g} mm 长到 {last['size'][0]:.3g} mm 约 {n:.3g} 次，要求 {need:.3g} 次；到此为止的原因：{END_TEXT[end]}"
                                + ("" if kmat else "；没有给断裂韧度，中途会不会突然断不知道"),
                                "修掉裂纹、降低载荷，或缩短检查间隔" if v == trust.FAIL else "填断裂韧度并写出处" if not kmat else "换覆盖范围更大的扩展数据，或降低载荷", cycles=round(n, 1)))
    if law.get("basis") == "best_fit":
        ok = n >= MEAN_MARGIN * need
        items.append(trust.item("扩展数据", trust.PASS if ok else trust.UNKNOWN, "扩展数据是试验的平均线，约一半零件会比它长得快" + (
            f"；寿命是要求的 {n / need:.3g} 倍，够" if ok else f"；寿命只有要求的 {n / need:.3g} 倍，不到 {MEAN_MARGIN:g} 倍"), "加大寿命余量，或用偏安全的上限数据"))
    if g["range"]:
        low = min(max(p["dk"]) for p in pts) < g["range"][0]
        items.append(trust.item("数据范围", trust.PASS, "计算用到的变化范围都在扩展数据可信的范围以内" if not low else
                                f"开始的变化范围低于数据下限 {g['range'][0]:.3g} MPa·√m，那一段按公式外推"))
    elif "id" in law and law.get("coverage"):
        items.append(trust.item("数据范围", trust.UNKNOWN, f"扩展数据没有覆盖应力比 {g['r']:.3g}", "换一个应力比合适的数据"))
    mix = max(p["mixed"] for p in pts)
    items.append(turning_item(mix))
    items.append(yielding_item(last["k_total"], fm.get("yield_mpa"), last["size"][0], seen[min(len(pts), len(seen)) - 1]["ligament"]))
    d = g.get("step_difference")
    if st.get("step_check", True) and d is not None:
        items.append(trust.item("步长", trust.PASS if d <= STEP_TOL else trust.UNKNOWN, f"每步长大的比例加倍后，次数差 {d:.1%}", "把每步长大的比例调小后重算", relative_change=round(d, 5)))
    else:
        items.append(trust.item("步长", trust.UNKNOWN, "没有核查每步长大的比例对次数的影响", "勾上步长核查，或把每步长大的比例调小后重算"))
    if st.get("size_sensitivity", True):
        n2 = _cycles_at(pts, 2 * a0)
        if n2 is None:
            items.append(trust.item("初始尺寸", trust.UNKNOWN, "裂纹还没长大一倍就到头了：初始尺寸稍有误差，结论就会变", "把裂纹尺寸查实，或加大寿命余量"))
        else:
            left = n - n2
            out["cycles_if_twice_as_deep"] = round(left, 1)
            items.append(trust.item("初始尺寸", trust.PASS if left >= need else trust.UNKNOWN, f"如果裂纹其实已经深一倍，只剩 {left:.3g} 次" + (
                "，仍够" if left >= need else "，不够：结论全靠裂纹尺寸查得准"), "把裂纹尺寸查实（换更准的探伤方法），或缩短检查间隔", cycles=round(left, 1)))
    else:
        items.append(trust.item("初始尺寸", trust.UNKNOWN, "没有核查初始尺寸的影响", "勾上初始尺寸核查后重算"))
    if st.get("inspection_factor"):
        out["inspection_factor"] = float(st["inspection_factor"])
        if kmat:
            out["inspection_interval_cycles"] = round(n / float(st["inspection_factor"]), 1)
    return out, first["surface"], {"verdict": trust.verdict(items), "items": items}
