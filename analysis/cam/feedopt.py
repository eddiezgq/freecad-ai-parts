"""按去除量优化进给（ADR-0232，对标清单 E5）：按仿真量出的每段切宽、切下截面积逐段改进给 F。

- 恒最大切屑厚度：h_max = f_z · k(a_e)，k 是径向切屑变薄系数（a_e < D/2 时 sin φ = 2√(r(1 − r))，r = a_e / D；否则 1）；
- 材料去除率上限：Q = A · v_f（A 是仿真量出的切下截面积 mm²）；
- 参照值取自程序本身（每把刀各切削段的最大 h_max、最大 Q），使用者可另给目标；
- 走空段提到空走进给；下刀、钻孔类、球头刀、每转进给、没量出截面积的段不改。
纯函数：不联网、不调 LLM。
"""

from __future__ import annotations

import math

import numpy as np

MILL_KINDS = ("endmill", "bullnose")
DEFAULTS = {"max_increase": 1.5, "round_mm_min": 10.0}
PLUNGE_RATIO = 0.1          # Z 下降超过水平走的 1/10 算向下切入（轴向切入不按径向切屑变薄算）
AIR_VOL = 1e-6              # 切下截面积小于这个（mm²）算走空


class FeedOptError(ValueError):
    pass


def chip_factor(ae: float, d: float) -> float:
    """径向切屑变薄系数 k = h_max / f_z（Sandvik 铣削、Altintas 2.2 节：h_max = f_z · sin φ）"""
    if d <= 0:
        raise FeedOptError(f"刀径要大于 0（现在 {d}）")
    r = min(max(ae / d, 0.0), 1.0)
    return 1.0 if r >= 0.5 else 2.0 * math.sqrt(r * (1.0 - r))


def _per_tool(v, t):
    if v is None:
        return None
    if isinstance(v, dict):
        x = v.get(t, v.get(str(t)))
        return None if x is None else float(x)
    return float(v)


def options(raw: dict | None) -> dict:
    o = {**DEFAULTS, **{k: v for k, v in (raw or {}).items() if v is not None}}
    if float(o["max_increase"]) < 1.0:
        raise FeedOptError(f"进给优化：提速上限 max_increase 不能小于 1（现在 {o['max_increase']}）")
    if float(o["round_mm_min"]) <= 0:
        raise FeedOptError(f"进给优化：取整 round_mm_min 要大于 0（现在 {o['round_mm_min']}）")
    for k in ("air_f_mm_min", "chip_mm", "mrr_mm3_min"):
        v = o.get(k)
        for x in (v.values() if isinstance(v, dict) else [v]):
            if x is not None and float(x) <= 0:
                raise FeedOptError(f"进给优化：{k} 要大于 0（现在 {x}）")
    return o


def _plunge(mv) -> bool:
    a, b = mv["a"], mv["b"]
    dz = b[2] - a[2]
    return dz < -1e-9 and -dz > PLUNGE_RATIO * math.hypot(b[0] - a[0], b[1] - a[1])


def _kind(mv, tl, z):
    """这段怎么处理：'cut'（按切屑厚度、去除率改）、'air'（走空提速）或 None（不改）"""
    if mv["t"] != "feed" or mv.get("cycle") or mv.get("home") or mv.get("per_rev") or not mv.get("f") or not mv.get("rpm"):
        return None
    if tl is None or tl.get("kind", "endmill") not in MILL_KINDS or not z or _plunge(mv):
        return None
    if not mv.get("ap") and not mv.get("cut_area"):
        return "air"
    if mv.get("ap") and mv.get("cut_area") and (mv.get("ae_peak") or mv.get("ae")):
        return "cut"
    return None


def _samples(mv, tl):
    """这段逐刀位的 (s 离段起点的距离, k 切屑变薄系数, A 切下截面积 mm²)。有仿真剖面（_prof）且段长不短于一个刀径时逐刀位算，
    截面积按前后各半个刀径的窗口量；否则整段一个值（k 按最大切宽，A 按仿真的截面积）"""
    d = float(tl["d"])
    pr = mv.get("_prof")
    if pr is not None and len(pr) >= 2 and pr[-1][0] >= d:
        s = np.asarray(pr[:, 0], float)
        R = d / 2
        ae = R * (1.0 - np.cos(np.radians(np.minimum(pr[:, 1], 180.0))))
        k = np.array([chip_factor(a, d) if p > 0 else 0.0 for a, p in zip(ae, pr[:, 1], strict=True)])
        lo, hi = np.clip(s - R, 0.0, s[-1]), np.clip(s + R, 0.0, s[-1])
        A = (np.interp(hi, s, pr[:, 2]) - np.interp(lo, s, pr[:, 2])) / np.maximum(hi - lo, 1e-12)
        return s, k, A
    L = math.dist(mv["a"], mv["b"])
    return (np.array([L]), np.array([chip_factor(float(mv.get("ae_peak") or mv["ae"]), d)]), np.array([float(mv["cut_area"])]))


def _erode(s, f, w):
    """每个刀位取前后 w 以内的最小进给：提速的地方离切削变重的地方至少留 w"""
    if len(s) == 1:
        return f.copy()
    a, b = np.searchsorted(s, s - w, "left"), np.searchsorted(s, s + w, "right")
    return np.array([f[i:j].min() for i, j in zip(a, b, strict=True)])


def _pieces(s, r, lmin):
    """按进给分段 → [(终点距离, 进给)]；短于 lmin 的段并到进给相近的邻段（取两者小的）"""
    out = []
    for i, v in enumerate(r):
        if out and out[-1][1] == v:
            out[-1][0] = s[i]
        else:
            if out:                                   # 分界：放在低进给一侧的刀位上（低进给多走半个刀位间距）
                out[-1][0] = s[i] if v > out[-1][1] else s[i - 1]
            out.append([s[i], v])
    out[-1][0] = s[-1]
    while len(out) > 1:
        lens = [p[0] - (out[n - 1][0] if n else 0.0) for n, p in enumerate(out)]
        n = min(range(len(out)), key=lambda q: lens[q])
        if lens[n] >= lmin:
            break
        nb = [m for m in (n - 1, n + 1) if 0 <= m < len(out)]
        m = min(nb, key=lambda q: abs(out[q][1] - out[n][1]))
        lo, hi = min(n, m), max(n, m)
        out[lo:hi + 1] = [[out[hi][0], min(out[lo][1], out[hi][1])]]
    return [(float(e), float(v)) for e, v in out]


def plan(moves: list[dict], tools: dict, flutes: dict, opts: dict | None = None, max_feed: float | None = None,
         skip: set | None = None) -> dict:
    """moves：仿真后的各段（sim.simulate_mill 补过 ap、ae、ae_peak、cut_area，profile=True 时还有逐刀位剖面 _prof）；
    tools：{刀号: {"kind", "d"}}；flutes：{刀号: 齿数}；max_feed：机床最大切削进给 mm/min（None = 不知道）；skip：不参加优化的段号。
    → {"pieces": [每段 None（不改）或 [(终点占全段的比例, 进给), ..]], "tools": {刀号: {h_ref_mm, q_ref_mm3_min, ...}},
       "raised", "lowered", "air"：按分出的小段计数}"""
    o = options(opts)
    up, step = float(o["max_increase"]), float(o["round_mm_min"])
    skip = skip or set()
    kinds, samp = [], []
    ref: dict = {}
    for i, mv in enumerate(moves):
        t = mv.get("tool")
        tl, z = tools.get(t), flutes.get(t)
        k = None if i in skip else _kind(mv, tl, z)
        kinds.append(k)
        samp.append(None)
        if k == "cut":
            vf, n = float(mv["f"]), float(mv["rpm"])
            sm = samp[-1] = _samples(mv, tl)
            r = ref.setdefault(t, {"h": 0.0, "q": 0.0})
            r["h"] = max(r["h"], float(sm[1].max()) * vf / (n * int(z)))
            r["q"] = max(r["q"], float(sm[2].max()) * vf)
    tinfo = {}
    for t, r in ref.items():
        hc, qc = _per_tool(o.get("chip_mm"), t), _per_tool(o.get("mrr_mm3_min"), t)
        tinfo[t] = {"h_prog_mm": r["h"], "q_prog_mm3_min": r["q"], "h_ref_mm": hc if hc is not None else r["h"],
                    "q_ref_mm3_min": qc if qc is not None else r["q"], "target": hc is not None or qc is not None}
    out, cnt = [], {"raised": 0, "lowered": 0, "air": 0}
    air_f = o.get("air_f_mm_min")
    for mv, k, sm in zip(moves, kinds, samp, strict=True):
        if k is None:
            out.append(None)
            continue
        t, vf = mv["tool"], float(mv["f"])
        cap = up * vf
        if max_feed:
            cap = min(cap, float(max_feed))
        if k == "air":
            f = math.floor(min(cap, float(air_f) if air_f is not None else cap) / step + 1e-9) * step
            if f > vf:
                out.append([(1.0, f)])
                cnt["air"] += 1
            else:
                out.append(None)
            continue
        ti, tl, z, n = tinfo[t], tools[t], int(flutes[t]), float(mv["rpm"])
        s, kf, A = sm
        with np.errstate(divide="ignore"):
            fh = np.where(kf > 0, ti["h_ref_mm"] * z * n / np.where(kf > 0, kf, 1.0), np.inf)
            fq = np.where(A > AIR_VOL, ti["q_ref_mm3_min"] / np.where(A > AIR_VOL, A, 1.0), np.inf)
        f = _erode(s, np.minimum(np.minimum(fh, fq), cap), float(tl["d"]) / 2)
        r = np.floor(f / step + 1e-9) * step
        if not ti["target"]:
            r = np.maximum(r, vf)                     # 没给目标只提速：数值误差、取整、机床上限都不把原进给往下降
        L = float(s[-1]) if s[-1] > 0 else 1.0
        pcs = _pieces(s, r, float(tl["d"]) / 2) if len(s) > 1 else [(L, float(r[0]))]
        if all(abs(v - vf) < 1e-9 for _e, v in pcs):
            out.append(None)
            continue
        out.append([(min(e / L, 1.0), v) for e, v in pcs[:-1]] + [(1.0, pcs[-1][1])])
        for _e, v in pcs:
            if v > vf + 1e-9:
                cnt["raised"] += 1
            elif v < vf - 1e-9:
                cnt["lowered"] += 1
    return {"pieces": out, "tools": tinfo, **cnt, "options": o}
