"""疲劳接上有限元（细则-F11 决定 6，ADR-0281）：对整个网格逐节点算寿命。纯计算（numpy），不调用求解器。

- 应力寿命：每个节点的应力张量 → 幅值张量、平均张量 → 幅值取 von Mises、平均取带符号的 von Mises（符号取绝对值最大的主应力）→
  Goodman（平均应力为拉才修正，压不折减、也不受益）→ S-N（Basquin，σ₋₁ × 表面系数 × 尺寸系数，拐点 N_D、斜率 k；
  低于拐点按 Haibach 2k−1 或不损伤）→ Miner：损伤 = 要求的循环次数 / 寿命。
  载荷怎么变：对称循环（±S）、脉动（0 → S）、两个工况交替（A ↔ B）。
- 比例与非比例：两个工况交替时，逐节点看 A、B 两个张量是否成比例（6 维向量夹角余弦 ≥ 0.999，或其中一个近乎为零）。
  成比例的按上面算；不成比例（主方向变了）的用 Findley 临界面法：每个平面上剪应力矢量的幅值 τa（两点历程，取 A、B 两点连线
  的一半）+ k·该平面最大正应力，取所有平面里最大的 f。k 由材料的弯曲、扭转疲劳极限之比定：
  τ₋₁·√(1 + k²) = σ₋₁·(√(1 + k²) + k)/2；换成等效的对称弯曲幅值 σeq = 2f /(√(1 + k²) + k) 再进 S-N（正应力已在 f 里，不再做 Goodman）。
  临界面只对“幅值最大的 FINDLEY_TOP 个不成比例节点”搜（球面上 FINDLEY_DIRS 个方向）；材料没有扭转疲劳极限 → 这些节点判未知。
- 缺口支持效应（FKM 按相对应力梯度修正疲劳极限）：FKM 的材料组常数 a_G、b_G 没找到可公开引用的来源，这一版不算（支持系数取 1，
  偏保守），结果里写明。
- 应变寿命：compute 转给 fatigue_history（细则-F25）；本文件的 strain_life 是恒幅、名义平均应力的逐点写法，留作对照。Neuber（σ·ε = σe²/E，循环应力—应变曲线 ε = σ/E + (σ/K′)^(1/n′)）求局部应力、应变幅值；
  Coffin–Manson–Basquin + Morrow：εa = (σ′f·β·ε_s − σm)/E·(2N)^b + ε′f·(2N)^c，二分法解 N。要材料有循环性能参数（cyclic），没有 → 未知。
"""

from __future__ import annotations

import math

import numpy as np

PROP_COS = 0.999            # 两个工况的应力张量夹角余弦不小于它算成比例
FINDLEY_TOP = 400           # 临界面搜索的节点数（不成比例节点里幅值最大的这些）
FINDLEY_DIRS = 2000         # 半球面上的方向数（斐波那契网格，相邻方向约 2.3°）


def _mat3(s6):
    """6 分量（xx, yy, zz, xy, yz, zx）→ 3×3 对称张量（支持批量）"""
    s = np.asarray(s6, float)
    m = np.empty(s.shape[:-1] + (3, 3))
    m[..., 0, 0], m[..., 1, 1], m[..., 2, 2] = s[..., 0], s[..., 1], s[..., 2]
    m[..., 0, 1] = m[..., 1, 0] = s[..., 3]
    m[..., 1, 2] = m[..., 2, 1] = s[..., 4]
    m[..., 0, 2] = m[..., 2, 0] = s[..., 5]
    return m


def von_mises(s):
    s = np.asarray(s, float)
    xx, yy, zz, xy, yz, zx = (s[..., i] for i in range(6))
    return np.sqrt(0.5 * ((xx - yy) ** 2 + (yy - zz) ** 2 + (zz - xx) ** 2) + 3 * (xy ** 2 + yz ** 2 + zx ** 2))


def signed_von_mises(s):
    """带符号的 von Mises：符号取绝对值最大的主应力的符号"""
    s = np.atleast_2d(np.asarray(s, float))
    ev = np.linalg.eigvalsh(_mat3(s))
    big = ev[np.arange(len(ev)), np.argmax(np.abs(ev), axis=1)]
    return np.where(big < 0, -1.0, 1.0) * von_mises(s)


def sn_life(sa_eq, s_d, n_d, k, haibach=True):
    """S-N（Basquin）：σᵏN = 常数；低于疲劳极限按 Haibach 2k−1 或不损伤（inf）"""
    sa = np.asarray(sa_eq, float)
    out = np.full(sa.shape, np.inf)
    hi = sa >= s_d
    lo = (sa > 0) & ~hi
    with np.errstate(divide="ignore"):
        out[hi] = n_d * (s_d / sa[hi]) ** k
        if haibach:
            out[lo] = n_d * (s_d / sa[lo]) ** (2 * k - 1)
    return out


def goodman(sa, sm, rm):
    """平均应力为拉时 Goodman 修正；压不修正。σm ≥ Rm → inf（已静力破坏，另由强度核查管）"""
    sa, sm = np.asarray(sa, float), np.asarray(sm, float)
    r = np.clip(sm / rm, 0.0, None)
    with np.errstate(divide="ignore"):
        return np.where(r < 1.0, sa / (1.0 - r), np.inf)


def findley_k(sigma_1, tau_1):
    """由 τ₋₁/σ₋₁ 解 Findley 系数 k：τ₋₁√(1+k²) = σ₋₁(√(1+k²)+k)/2。比值须在 0.5～1 之间"""
    r = tau_1 / sigma_1
    if not 0.5 <= r < 1.0:
        raise ValueError(f"扭转、弯曲疲劳极限之比 {r:.3g} 不在 0.5～1 之间，Findley 系数定不出")
    lo, hi = 0.0, 50.0
    for _ in range(200):
        k = (lo + hi) / 2
        g = (math.sqrt(1 + k * k) + k) / (2 * math.sqrt(1 + k * k))
        lo, hi = (k, hi) if g < r else (lo, k)
    return (lo + hi) / 2


def _dirs(n=FINDLEY_DIRS):
    """半球面上近似均匀的 n 个单位法向（斐波那契网格）"""
    i = np.arange(n) + 0.5
    z = i / n
    phi = math.pi * (1 + 5 ** 0.5) * i
    r = np.sqrt(1 - z * z)
    return np.stack([r * np.cos(phi), r * np.sin(phi), z], axis=1)


def findley(a6, b6, k, dirs=None):
    """两点历程 A ↔ B 的 Findley 参数 f = max_n [τa(n) + k·max(σn_A, σn_B)]；返回 (f, 临界面法向)"""
    d = _dirs() if dirs is None else dirs
    A, B = _mat3(np.asarray(a6, float)), _mat3(np.asarray(b6, float))
    tA, tB = d @ A, d @ B                          # 各平面上的应力矢量
    snA, snB = np.einsum("ij,ij->i", tA, d), np.einsum("ij,ij->i", tB, d)
    shA, shB = tA - snA[:, None] * d, tB - snB[:, None] * d
    ta = np.linalg.norm(shA - shB, axis=1) / 2
    f = ta + k * np.maximum(snA, snB)
    j = int(np.argmax(f))
    return float(f[j]), d[j]


def proportional(a6, b6):
    """逐行判断两个应力张量（6 维，剪应力按 √2 计权）是否成比例"""
    w = np.array([1, 1, 1, 2 ** 0.5, 2 ** 0.5, 2 ** 0.5])
    a, b = np.asarray(a6, float) * w, np.asarray(b6, float) * w
    na, nb = np.linalg.norm(a, axis=-1), np.linalg.norm(b, axis=-1)
    tiny = 1e-9 * max(float(na.max(initial=0)), float(nb.max(initial=0)), 1e-30)
    with np.errstate(invalid="ignore", divide="ignore"):
        c = np.abs(np.einsum("...i,...i->...", a, b)) / (na * nb)
    return (na <= tiny) | (nb <= tiny) | (c >= PROP_COS)


def strain_life(sa_e, sm, mat, beta_size):
    """应变寿命：Neuber 局部应力应变 + Coffin–Manson–Basquin + Morrow。sa_e 为弹性应力幅值（MPa），返回寿命（循环数）"""
    c = mat["cyclic"]
    E = float(mat["elastic_modulus_mpa"])
    sf, b = float(c["fatigue_strength_coefficient_mpa"]) * beta_size, float(c["fatigue_strength_exponent"])
    ef, cc = float(c["fatigue_ductility_coefficient"]), float(c["fatigue_ductility_exponent"])
    K, n = float(c["cyclic_strength_coefficient_mpa"]), float(c["cyclic_hardening_exponent"])
    out = []
    for se, m in zip(np.atleast_1d(sa_e), np.atleast_1d(sm)):
        if se <= 0:
            out.append(math.inf)
            continue
        target = se * se / E
        lo, hi = 0.0, se                           # Neuber：σ(σ/E + (σ/K′)^(1/n′)) = σe²/E，σ ≤ σe
        for _ in range(200):
            s = (lo + hi) / 2
            lo, hi = (s, hi) if s * (s / E + (s / K) ** (1 / n)) < target else (lo, s)
        s = (lo + hi) / 2
        ea = s / E + (s / K) ** (1 / n)
        mm = min(float(m), 0.999 * sf) if m > 0 else 0.0
        def f(N, mm=mm, ea=ea):
            return (sf - mm) / E * (2 * N) ** b + ef * (2 * N) ** cc - ea
        if f(1e12) > 0:
            out.append(math.inf)
            continue
        if f(0.5) < 0:
            out.append(0.5)
            continue
        lo, hi = math.log10(0.5), 12.0
        for _ in range(200):
            x = (lo + hi) / 2
            lo, hi = (x, hi) if f(10 ** x) > 0 else (lo, x)
        out.append(10 ** ((lo + hi) / 2))
    return np.array(out)


def as_history(cfg):
    """恒幅的三种载荷写成变幅的历程：对称 1 ↔ −1，脉动 0 ↔ 1，两工况交替 A ↔ B（细则-F25）"""
    ch = {"fully_reversed": [("", [1.0, -1.0])], "pulsating": [("", [1.0, 0.0])]}.get(cfg["loading"])
    ch = ch or [(c, p) for c, p in zip(cfg["cases"], ([1.0, 0.0], [0.0, 1.0]), strict=True)]
    return {**cfg, "history": {"channels": [{"case": c, "points": p} for c, p in ch]}, "repeats_required": cfg["cycles_required"]}


def compute(cfg, stress_a, stress_b, node_body, mats, pos, eval_nodes=None, tets=None):
    """逐节点疲劳。cfg：算例的 fatigue；stress_a：{节点: 6 分量}（对称、脉动时就是这一步的结果；交替时是工况 A）；
    stress_b：工况 B 或 None；node_body：{节点: 实体下标}；mats：[材料]；pos：{节点: 坐标}；
    eval_nodes：只在这些节点上评估（与静力最大应力同一个评估区，排除约束面附近的奇异点）。返回结果 dict"""
    loading, method = cfg["loading"], cfg.get("method", "stress_life")
    if method == "strain_life":                       # 细则-F25：应变寿命不论恒幅、变幅都按材料记忆走
        from analysis.fea import fatigue_history as FH
        c = {"cases": ["A", "B"], **cfg} if loading == "alternate_cases" else cfg
        return FH.compute(as_history(c), [stress_a] + ([stress_b] if stress_b is not None else []), node_body, mats, pos, eval_nodes, tets)
    beta, eps = float(cfg["surface_factor"]), float(cfg["size_factor"])
    haibach = cfg.get("miner", "haibach") == "haibach"
    nreq = float(cfg["cycles_required"])
    ids = np.array(sorted(n for n in stress_a if n in node_body and (stress_b is None or n in stress_b)
                          and (eval_nodes is None or n in eval_nodes)), np.int64)
    A = np.array([stress_a[int(n)][:6] for n in ids], float)
    B = np.array([stress_b[int(n)][:6] for n in ids], float) if stress_b is not None else None
    if loading == "fully_reversed":
        Ta, Tm = A, np.zeros_like(A)
    elif loading == "pulsating":
        Ta, Tm = A / 2, A / 2
    else:
        Ta, Tm = (A - B) / 2, (A + B) / 2
    sa, sm = von_mises(Ta), signed_von_mises(Tm) if np.any(Tm) else np.zeros(len(ids))
    prop = proportional(A, B) if B is not None else np.ones(len(ids), bool)
    life = np.full(len(ids), np.nan)
    sa_eq = np.full(len(ids), np.nan)
    unknown, bodies, notes = [], [], []
    nb = np.array([node_body[int(n)] for n in ids])
    findley_done = 0
    for bi, m in enumerate(mats):
        sel = nb == bi
        if not sel.any():
            continue
        name = m.get("name") or m.get("id")
        need = [k for k in ("fatigue_limit_bending_mpa", "sn_knee_cycles", "sn_exponent", "ultimate_strength_mpa") if k not in m]
        if need:
            unknown.append(f"{name} 缺疲劳数据：{'、'.join(need)}")
            continue
        s_d = float(m["fatigue_limit_bending_mpa"]) * beta * eps
        p = sel & prop
        sa_eq[p] = goodman(sa[p], sm[p], float(m["ultimate_strength_mpa"]))
        life[p] = sn_life(sa_eq[p], s_d, float(m["sn_knee_cycles"]), float(m["sn_exponent"]), haibach)
        q = np.nonzero(sel & ~prop)[0]
        if len(q):
            if "fatigue_limit_torsion_mpa" not in m:
                unknown.append(f"{name} 有主方向变化的节点（非比例），临界面法要扭转疲劳极限，材料库里没有")
                continue
            k = findley_k(float(m["fatigue_limit_bending_mpa"]), float(m["fatigue_limit_torsion_mpa"]))
            top = q[np.argsort(-sa[q])[:FINDLEY_TOP]]
            d = _dirs()
            for j in top:
                f, _n = findley(A[j], B[j], k, d)
                sa_eq[j] = 2 * f / (math.sqrt(1 + k * k) + k)
            findley_done += len(top)
            sa_eq[top] = np.maximum(sa_eq[top], 0.0)
            life[top] = sn_life(sa_eq[top], s_d, float(m["sn_knee_cycles"]), float(m["sn_exponent"]), haibach)
            rest = np.setdiff1d(q, top)
            if len(rest):                          # 没搜临界面的非比例节点：幅值都比搜过的小，寿命取不小于搜过的最小寿命的值，不进最危险点
                life[rest] = np.inf
                notes.append(f"{name}：{len(q)} 个节点主方向变化，临界面法只算了幅值最大的 {len(top)} 个")
    ok = ~np.isnan(life)
    out = {"method": method, "loading": loading, "cycles_required": nreq, "miner": "haibach" if haibach else "original",
           "factors": {"surface_factor": beta, "size_factor": eps, "source": "用户填写"},
           "notch_support": "没算（FKM 材料组常数没有可公开引用的来源，支持系数取 1，偏保守）" if cfg.get("notch_support", True) else "不用",
           "nodes": len(ids), "nonproportional_nodes": int((~prop).sum()), "findley_nodes": int(findley_done),
           "unknown": unknown, "notes": notes}
    if ok.any():
        idx = np.nonzero(ok)[0]
        j = int(idx[np.argmin(life[idx])])
        L = float(life[j])
        out["worst"] = {"node": int(ids[j]), "at": [round(float(x), 4) for x in pos[int(ids[j])]], "life_cycles": None if math.isinf(L) else L,
                        "damage": 0.0 if math.isinf(L) else nreq / L, "sigma_a_mpa": round(float(sa[j]), 8),
                        "sigma_m_mpa": round(float(sm[j]), 8), "sigma_a_eq_mpa": round(float(sa_eq[j]), 8),
                        "nonproportional": bool(not prop[j]), "body": int(nb[j])}
        for bi, m in enumerate(mats):
            sel = ok & (nb == bi)
            if sel.any():
                jj = int(np.nonzero(sel)[0][np.argmin(life[sel])])
                Lb = float(life[jj])
                bodies.append({"body": bi, "life_cycles": None if math.isinf(Lb) else Lb, "damage": 0.0 if math.isinf(Lb) else nreq / Lb})
    out["bodies"] = bodies
    out["life_field"] = {int(n): (None if math.isinf(v) or math.isnan(v) else float(v)) for n, v in zip(ids, life)}
    return out
