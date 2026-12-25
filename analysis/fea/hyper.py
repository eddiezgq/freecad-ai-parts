"""超弹性材料（细则-F14 决定 1、2，ADR-0308）：应变能函数、试验数据拟合、稳定性、适用范围、写给 CalculiX 的参数。
纯函数：不联网、不读文件。

不可压缩时主伸长比 λ1·λ2·λ3 = 1，名义应力（拉伸方向）：
  单轴 P = ∂W/∂λ − …，用 dW/dλ 沿各自的加载路径直接求：单轴 (λ, λ^-½, λ^-½) P = dW/dλ；
  等双轴 (λ, λ, λ^-2) P = ½ dW/dλ；平面拉伸 (λ, 1, λ^-1) P = dW/dλ。
"""

from __future__ import annotations

import math

import numpy as np

MODELS = ("neo_hookean", "mooney_rivlin", "yeoh", "ogden")
NAMES = {"neo_hookean": "Neo-Hookean", "mooney_rivlin": "Mooney–Rivlin", "yeoh": "Yeoh", "ogden": "Ogden"}
PATHS = {"uniaxial": (1.0, -0.5, 1.0), "equibiaxial": (1.0, 1.0, 0.5), "planar": (1.0, 0.0, 1.0)}   # (λ1、λ2 的指数, P 的系数)
MODE_NAMES = {"uniaxial": "单轴", "equibiaxial": "等双轴", "planar": "平面拉伸（纯剪）"}
K_OVER_G = 100.0                # 没给体积模量时取的倍数；也是四面体的上限（细则-F14 决定 2）
SCAN = (0.3, 8.0)               # 查稳定性的伸长比范围
STRAIN_SHARE = 0.5              # 判“主要受力方式”时只看对数应变大于最大值一半的点


def _terms(h: dict) -> list[tuple[float, float]]:
    return [(float(t["mu_mpa"]), float(t["alpha"])) for t in h["ogden"]]


def shear_modulus(h: dict) -> float:
    """初始剪切模量 G"""
    if h["model"] == "ogden":
        return sum(m for m, _ in _terms(h))
    return 2 * (float(h["c10_mpa"]) + float(h.get("c01_mpa") or 0.0))


def energy(h: dict, l1, l2):
    """不可压缩的应变能密度 W(λ1, λ2)，λ3 = 1 / (λ1 λ2)"""
    l1, l2 = np.asarray(l1, float), np.asarray(l2, float)
    l3 = 1 / (l1 * l2)
    if h["model"] == "ogden":
        return sum(2 * m / a ** 2 * (l1 ** a + l2 ** a + l3 ** a - 3) for m, a in _terms(h))
    i1 = l1 ** 2 + l2 ** 2 + l3 ** 2 - 3
    w = float(h["c10_mpa"]) * i1
    if h["model"] == "mooney_rivlin":
        w = w + float(h["c01_mpa"]) * (l1 ** -2 + l2 ** -2 + l3 ** -2 - 3)
    if h["model"] == "yeoh":
        w = w + float(h["c20_mpa"]) * i1 ** 2 + float(h["c30_mpa"]) * i1 ** 3
    return w


def nominal(h: dict, mode: str, lam):
    """名义应力（MPa）"""
    lam = np.asarray(lam, float)
    a, b, f = PATHS[mode]
    d = 1e-5 * lam
    return f * (energy(h, (lam + d) ** a, (lam + d) ** b) - energy(h, (lam - d) ** a, (lam - d) ** b)) / (2 * d)


def stable(h: dict, l1, l2) -> np.ndarray:
    """Drucker 稳定：dτ : dε > 0，即 W 对对数应变 (ε1, ε2) 的二阶导矩阵正定"""
    e1, e2 = np.log(np.asarray(l1, float)), np.log(np.asarray(l2, float))
    d = 1e-3

    def w(a, b):
        return energy(h, np.exp(e1 + a), np.exp(e2 + b))
    w0 = w(0, 0)
    h11 = (w(d, 0) - 2 * w0 + w(-d, 0)) / d ** 2
    h22 = (w(0, d) - 2 * w0 + w(0, -d)) / d ** 2
    h12 = (w(d, d) - w(d, -d) - w(-d, d) + w(-d, -d)) / (4 * d ** 2)
    return (h11 > 0) & (h11 * h22 - h12 ** 2 > 0)


def stability(h: dict) -> dict:
    """三种受力方式各自从 λ = 1 往两边扫，第一个失稳的伸长比；没有就是 None"""
    out = {}
    for mode, (a, b, _f) in PATHS.items():
        r = {}
        for key, end in (("compression", SCAN[0]), ("tension", SCAN[1])):
            lam = np.exp(np.linspace(0, math.log(end), 400))
            bad = np.nonzero(~stable(h, lam ** a, lam ** b))[0]
            r[key] = round(float(lam[bad[0]]), 4) if len(bad) else None
        out[mode] = r
    return out


def _errors(h: dict, data: list[dict]) -> dict:
    """各受力方式的平均相对误差（均方根，分母不小于该组最大应力的 1/10）"""
    out = {}
    for d in data:
        lam = np.array([p["stretch"] for p in d["points"]], float)
        s = np.array([p["nominal_stress_mpa"] for p in d["points"]], float)
        w = np.maximum(np.abs(s), 0.1 * np.abs(s).max())
        out[d["mode"]] = round(float(np.sqrt(np.mean(((nominal(h, d["mode"], lam) - s) / w) ** 2))), 6)
    return out


def _check_data(data: list[dict]) -> None:
    modes = [d["mode"] for d in data]
    if len(set(modes)) != len(modes):
        raise ValueError("同一种受力方式的试验数据写了两遍：请合成一组")
    for d in data:
        n = sum(1 for p in d["points"] if abs(p["stretch"] - 1) > 1e-6)
        if n < 3:
            raise ValueError(f"{MODE_NAMES[d['mode']]}的试验点太少（伸长比不等于 1 的至少 3 个）")
        for p in d["points"]:
            if (p["stretch"] - 1) * p["nominal_stress_mpa"] < 0:
                raise ValueError(f"{MODE_NAMES[d['mode']]}：伸长比 {p['stretch']} 处应力的正负号不对（受拉为正、受压为负）")


def fit(data: list[dict]) -> dict:
    """拟合全部模型（最小二乘，按相对误差），推荐“在试验范围内稳定、误差小”的一个。{"models": [...], "recommended": 序号或 None}"""
    from scipy.optimize import least_squares

    _check_data(data)
    lam, s, w, mode = [], [], [], []
    for d in data:
        m = max(abs(p["nominal_stress_mpa"]) for p in d["points"])
        n = len(d["points"])
        for p in d["points"]:
            if abs(p["stretch"] - 1) <= 1e-6:
                continue
            lam.append(p["stretch"])
            s.append(p["nominal_stress_mpa"])
            w.append(1 / (max(abs(p["nominal_stress_mpa"]), 0.1 * m) * math.sqrt(n)))        # 各组数据同样重
            mode.append(d["mode"])
    lam, s, w = map(np.array, (lam, s, w))
    groups = {m: np.array([x == m for x in mode]) for m in set(mode)}

    def model_p(h):
        out = np.zeros(len(lam))
        for m, g in groups.items():
            out[g] = nominal(h, m, lam[g])
        return out

    found = []
    for name, keys in (("neo_hookean", ("c10_mpa",)), ("mooney_rivlin", ("c10_mpa", "c01_mpa")),
                       ("yeoh", ("c10_mpa", "c20_mpa", "c30_mpa"))):                        # 对参数是线性的：直接解
        if len(lam) < len(keys):
            continue
        A = np.stack([model_p({"model": name, **dict.fromkeys(keys, 0.0), k: 1.0}) for k in keys], axis=1)
        c = np.linalg.lstsq(A * w[:, None], s * w, rcond=None)[0]
        found.append({"model": name, **{k: float(x) for k, x in zip(keys, c)}})
    g0 = max(2 * found[0]["c10_mpa"], 1e-3)
    for n_t, starts in ((1, ((2.0,), (4.0,), (-2.0,))), (2, ((1.5, 5.0), (2.0, -2.0), (1.3, 8.0))),
                        (3, ((1.3, 5.0, -2.0), (1.5, 4.0, -1.0), (2.0, 8.0, -3.0)))):
        if len(lam) < 2 * n_t:
            continue
        best = None
        for al in starts:
            def h_of(x, n_t=n_t):
                return {"model": "ogden", "ogden": [{"mu_mpa": float(x[i]) * g0, "alpha": float(x[n_t + i])} for i in range(n_t)]}
            mu0 = [1.0] if n_t == 1 else [0.9, 0.02, 0.08][:n_t]
            try:
                r = least_squares(lambda x: (model_p(h_of(x)) - s) * w, [*mu0, *al], max_nfev=2000, x_scale="jac",
                                  bounds=([-20] * n_t + [-15] * n_t, [20] * n_t + [15] * n_t))
            except (ValueError, FloatingPointError):
                continue
            if np.isfinite(r.cost) and all(abs(a) > 1e-3 for a in r.x[n_t:]) and (best is None or r.cost < best[0]):
                best = (r.cost, h_of(r.x))
        if best:
            found.append(best[1])
    rows = []
    for h in found:
        e = _errors(h, data)
        ok = shear_modulus(h) > 0 and _stable_in(h, data)
        rows.append({**h, "terms": len(h["ogden"]) if h["model"] == "ogden" else None, "errors": e,
                     "error": round(math.sqrt(sum(v * v for v in e.values()) / len(e)), 6), "stability": stability(h),
                     "stable_in_data": bool(ok), "shear_modulus_mpa": round(shear_modulus(h), 6)})
    good = [i for i, r in enumerate(rows) if r["stable_in_data"]]
    rec = None
    for i in good:                                         # 参数多的要明显更准（误差小 10 % 以上，且原来的误差超过 1 %）才换过去
        if rec is None or (rows[i]["error"] < 0.9 * rows[rec]["error"] and rows[rec]["error"] > 0.01):
            rec = i
    return {"models": rows, "recommended": rec}


def _stable_in(h: dict, data: list[dict]) -> bool:
    for d in data:
        a, b, _f = PATHS[d["mode"]]
        ls = [p["stretch"] for p in d["points"]] + [1.0]
        lam = np.linspace(min(ls), max(ls), 200)
        if not stable(h, lam ** a, lam ** b).all():
            return False
    return True


def kind(e1, e2) -> np.ndarray:
    """受力方式：0 单轴、1 平面、2 等双轴（按对数主应变之比 ε2/ε1，不可压缩）。单向压缩等价于等双轴拉伸"""
    r = np.asarray(e2, float) / np.maximum(np.asarray(e1, float), 1e-12)
    return np.where(r < -0.25, 0, np.where(r > 0.5, 2, 1))


def covered(h: dict) -> dict:
    """试验数据覆盖的最大对数应变 ε1，按受力方式。单轴受压 λ < 1 等价于等双轴拉伸 λ^-½，反过来也一样"""
    c = {0: 0.0, 1: 0.0, 2: 0.0}
    for d in h.get("test_data") or []:
        ls = np.log([p["stretch"] for p in d["points"]])
        up, dn = max(ls.max(), 0.0), max(-ls.min(), 0.0)
        if d["mode"] == "uniaxial":
            c[0], c[2] = max(c[0], up), max(c[2], dn / 2)
        elif d["mode"] == "equibiaxial":
            c[2], c[0] = max(c[2], up), max(c[0], 2 * dn)
        else:
            c[1] = max(c[1], up, dn)
    if c[0] and c[2]:                                      # 两头都有数据，中间的平面拉伸也算覆盖到较小的那一个
        c[1] = max(c[1], min(c[0], c[2]))
    return c


def material(h: dict, hexes: bool = False) -> dict:
    """求解器用的材料：名义弹性模量 3G（只用来定接触刚度等）、CalculiX 的超弹性参数、实际取的体积模量"""
    g = shear_modulus(h)
    if g <= 0:
        raise ValueError(f"超弹性材料 {h['name']} 的初始剪切模量 {g:.4g} MPa 不大于 0：参数不对")
    k = float(h.get("bulk_modulus_mpa") or K_OVER_G * g)
    origin = "given" if h.get("bulk_modulus_mpa") else "assumed"
    if not hexes and k > K_OVER_G * g * (1 + 1e-9):
        k, origin = K_OVER_G * g, "capped"
    if k <= 2 * g:
        raise ValueError(f"超弹性材料 {h['name']} 的体积模量 {k:.4g} MPa 太小（不到剪切模量的 2 倍）：检查单位")
    return {"id": f"hyperelastic:{h['name']}", "name": h["name"], "family": "rubber", "elastic_modulus_mpa": 3 * g,
            "poisson_ratio": (3 * k - 2 * g) / (6 * k + 2 * g), "density_kg_m3": float(h.get("density_kg_m3") or 0.0),
            "sources": [h["source"]], "hyper": {**h, "bulk_used_mpa": k, "bulk_origin": origin, "shear_modulus_mpa": g}}


def card(m: dict, k_scale: float = 1.0) -> str:
    """*HYPERELASTIC（D1 = 2 / K）"""
    h = m["hyper"]
    d = 2 / (h["bulk_used_mpa"] * k_scale)
    if h["model"] == "neo_hookean":
        return f"*HYPERELASTIC, NEO HOOKE\n{h['c10_mpa']:.9g},{d:.9g}\n"
    if h["model"] == "mooney_rivlin":
        return f"*HYPERELASTIC, MOONEY-RIVLIN\n{h['c10_mpa']:.9g},{h['c01_mpa']:.9g},{d:.9g}\n"
    if h["model"] == "yeoh":
        return f"*HYPERELASTIC, YEOH\n{h['c10_mpa']:.9g},{h['c20_mpa']:.9g},{h['c30_mpa']:.9g},{d:.9g},0,0\n"
    v = [x for t in _terms(h) for x in t] + [d] + [0.0] * (len(h["ogden"]) - 1)
    lines = [v[i:i + 8] for i in range(0, len(v), 8)]
    return f"*HYPERELASTIC, OGDEN, N={len(h['ogden'])}\n" + "".join(",".join(f"{x:.9g}" for x in ln) + "\n" for ln in lines)


def stretches(strain: np.ndarray) -> np.ndarray:
    """Green–Lagrange 应变 (N, 6)：xx, yy, zz, xy, yz, xz → 主伸长比 (N, 3)，从大到小"""
    e = np.asarray(strain, float)
    T = np.zeros((len(e), 3, 3))
    for k, (i, j) in enumerate(((0, 0), (1, 1), (2, 2), (0, 1), (1, 2), (0, 2))):
        T[:, i, j] = T[:, j, i] = e[:, k]
    return np.sqrt(np.maximum(1 + 2 * np.linalg.eigvalsh(T)[:, ::-1], 1e-12))
