"""应变寿命与变幅载荷（细则-F25 PR ③，ADR-0384）：纯计算（numpy），不调用求解器。

- 载荷历程：一个工况乘一条系数，或几个工况各乘一条、同步叠加；分级块只走前两遍，其余的遍数按权重加上。
- 数循环：重复的历程从绝对值最大处切开，用栈走一遍（同 ASTM E1049 的重复历程）；哪个循环先闭合只由历程决定，
  和应力放大多少无关，所以各节点只差一个比例时只走一次，再按比例查损伤表。
- 应变寿命：局部应力应变按材料记忆走——初载用循环应力—应变曲线 ε = σ/E + (σ/K′)^(1/n′)，之后每一段用两倍曲线（Masing），
  每段由 Neuber σ·ε = S²/E 定；平均应力取走出来的回线的，不用名义平均。平均应力修正 Morrow 或 SWT。
- Glinka 等效能量法：把 Neuber 式里的塑性项乘 2/(n′+1)。局部应变比 Neuber 小，寿命长；只用来给寿命范围的另一头，不定结论。
- 应力寿命：每个循环的名义幅值、平均 → Goodman → S-N → Miner，与恒幅同一套公式。
- 统一材料律（Bäumel–Seeger 1990）：只有抗拉强度时估算六个参数；只用于非合金与低合金钢、铝合金、钛合金。
"""

from __future__ import annotations

import math

import numpy as np

LIFE_MAX_CYCLES = 1e8       # 预测总循环数超过它，结论只给“未知”（细则-F25 第四节建议 3）
TABLE_POINTS = 97           # 损伤表的比例点数
TABLE_SPAN = 100.0          # 损伤表从最大比例往下覆盖多少倍；再小的节点按不损伤
EXACT_TOP = 12              # 查表后重新精算的节点数
MULTI_TOP = 200             # 多工况叠加时，两种排序各取多少个节点精算
TIE = 0.02                  # 最大、最小主应力的绝对值相差不到它（接近纯剪）：符号定不准，两种都算，取损伤大的


class HistoryError(ValueError):
    pass


# ---------- 历程 → 循环的结构 ----------

def turning(x) -> np.ndarray:
    """转折点的下标：去掉相等的相邻点和单调段中间的点"""
    x = np.asarray(x, float)
    keep = np.r_[True, np.diff(x) != 0]
    i = np.nonzero(keep)[0]
    if len(i) < 3:
        return i
    d = np.sign(np.diff(x[i]))
    return i[np.r_[True, d[1:] != d[:-1], True]]


def expand_blocks(blocks) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """分级块 → (点, 每点属于哪一级, 每级次数)。次数大于 1 的级走两遍，第一个在级内闭合的循环补上其余的次数"""
    pts, lev, n = [], [], []
    for i, b in enumerate(blocks):
        c = float(b["cycles"])
        for _ in range(1 if c <= 1 else 2):
            pts += [float(b["max"]), float(b["min"])]
            lev += [i, i]
        n.append(c)
    return np.array(pts), np.array(lev), np.array(n)


class Path:
    """一条重复历程走出来的循环。origin[k]：第 k 个转折点那一段从哪个转折点出发（−1 是初载）；loops：(起点, 终点, 权重)"""

    def __init__(self, x, level=None, level_cycles=None):
        x = np.asarray(x, float)
        if len(x) < 2 or not np.all(np.isfinite(x)) or np.ptp(x) == 0:
            raise HistoryError("载荷历程没有变化，数不出循环")
        i0 = int(np.argmax(np.abs(x)))
        order = np.r_[np.arange(i0, len(x)), np.arange(0, i0 + 1)]
        order = order[turning(x[order])]
        self.x = x[order]
        lev = None if level is None else np.asarray(level)[order]
        tol = 1e-9 * np.ptp(x)
        origin = np.full(len(order), -1)
        loops, st, extra = [], [0], set()
        xs = self.x.tolist()
        for k in range(1, len(xs)):
            while len(st) >= 2 and abs(xs[k] - xs[st[-1]]) >= abs(xs[st[-1]] - xs[st[-2]]) - tol:
                a, b = st[-2], st[-1]
                w = 1.0
                if lev is not None and lev[a] == lev[b] and int(lev[a]) not in extra and level_cycles[lev[a]] > 1:
                    extra.add(int(lev[a]))
                    w = float(level_cycles[lev[a]]) - 1
                loops.append((a, b, w))
                del st[-2:]
                if not st:                          # 回到起点（绝对值最大处）：从它重新出发
                    st = [a]
                    break
            if st[-1] != k and abs(xs[k] - xs[st[-1]]) > tol:
                origin[k] = st[-1]
                st.append(k)
        if level_cycles is not None:
            miss = [i for i, c in enumerate(level_cycles) if c > 1 and i not in extra]
            if miss:
                raise HistoryError(f"第 {miss[0] + 1} 级载荷没有数出循环")
        self.origin = origin
        self.a = np.array([q[0] for q in loops])
        self.b = np.array([q[1] for q in loops])
        self.w = np.array([q[2] for q in loops], float)
        self.cycles = float(self.w.sum())

    def nominal(self):
        """每个循环的（幅值, 平均, 次数），历程自己的单位"""
        p, q = self.x[self.a], self.x[self.b]
        return np.abs(p - q) / 2, (p + q) / 2, self.w


# ---------- 局部应力应变与寿命 ----------

def params(mat: dict, factor: float = 1.0) -> dict:
    """材料的循环性能 → 计算用的参数；factor（表面 × 尺寸系数）乘在疲劳强度系数上"""
    c = mat["cyclic"]
    return {"E": float(mat["elastic_modulus_mpa"]), "sf": float(c["fatigue_strength_coefficient_mpa"]) * factor,
            "b": float(c["fatigue_strength_exponent"]), "ef": float(c["fatigue_ductility_coefficient"]),
            "c": float(c["fatigue_ductility_exponent"]), "K": float(c["cyclic_strength_coefficient_mpa"]),
            "n": float(c["cyclic_hardening_exponent"])}


def estimate(mat: dict) -> dict | None:
    """统一材料律（Bäumel–Seeger）：由抗拉强度估算循环性能；材料类别不适用或没有抗拉强度 → None"""
    rm, e, fam = mat.get("ultimate_strength_mpa"), mat.get("elastic_modulus_mpa"), mat.get("family")
    if not rm or not e:
        return None
    rm, e = float(rm), float(e)
    if fam == "steel":
        psi = 1.0 if rm / e <= 0.003 else max(1.375 - 125 * rm / e, 0.0)
        if psi <= 0:
            return None
        v = (1.5 * rm, -0.087, 0.59 * psi, -0.58, 1.65 * rm, 0.15)
    elif fam in ("aluminum", "titanium"):
        v = (1.67 * rm, -0.095, 0.35, -0.69, 1.61 * rm, 0.11)
    else:
        return None
    return dict(zip(("fatigue_strength_coefficient_mpa", "fatigue_strength_exponent", "fatigue_ductility_coefficient",
                     "fatigue_ductility_exponent", "cyclic_strength_coefficient_mpa", "cyclic_hardening_exponent"), v, strict=True))


def _local_table(p: dict, smax: float, rule: str):
    """单幅曲线上“弹性应力 S → 局部应力 σ”的密表（对数插值）。两倍曲线：Δσ(ΔS) = 2·σ(ΔS/2)"""
    k = 1.0 if rule == "neuber" else 2 / (p["n"] + 1)
    hi = smax
    s = np.exp(np.linspace(math.log(hi * 1e-7), math.log(hi), 6000))
    with np.errstate(over="ignore"):
        S = np.sqrt(s * (s + k * p["E"] * (s / p["K"]) ** (1 / p["n"])))
    return np.log(S), np.log(s)


def local(S, p: dict, tab):
    """单幅曲线：弹性应力幅（≥ 0）→ 局部应力、应变"""
    S = np.asarray(S, float)
    with np.errstate(divide="ignore"):
        s = np.where(S > 0, np.exp(np.interp(np.log(np.where(S > 0, S, 1.0)), *tab)), 0.0)
    s = np.where(S < math.exp(tab[0][0]), S, s)                     # 表的下端以下是纯弹性
    return s, s / p["E"] + (s / p["K"]) ** (1 / p["n"])


def cycles_to_initiation(ea, sm, smax, p: dict, mean: str):
    """应变幅、平均应力、最大应力 → 起裂循环数（≥ 0.5；超过 1e12 当作不损伤，inf）。对数坐标二分"""
    ea, sm, smax = np.broadcast_arrays(*(np.asarray(v, float) for v in (ea, sm, smax)))
    E, sf, b, ef, c = (p[k] for k in ("E", "sf", "b", "ef", "c"))

    def over(x):                                    # 寿命 10**x 时曲线还在这个循环之上
        r = 2 * 10.0 ** x
        if mean == "swt":
            return sf ** 2 / E * r ** (2 * b) + sf * ef * r ** (b + c) > smax * ea
        return (sf - np.maximum(sm, 0.0)) / E * r ** b + ef * r ** c > ea

    lo, hi = np.full(ea.shape, math.log10(0.5)), np.full(ea.shape, 12.0)
    short, endless = ~over(lo), over(hi)
    for _ in range(48):
        x = (lo + hi) / 2
        g = over(x)
        lo, hi = np.where(g, x, lo), np.where(g, hi, x)
    n = 10.0 ** ((lo + hi) / 2)
    n = np.where(short, 0.5, n)
    if mean == "swt":
        endless = endless | (smax <= 0)
    else:
        n = np.where(sm >= sf, 0.5, n)
        endless = endless & (sm < sf)
    return np.where(endless | (ea <= 0), np.inf, n)


def walk(path: Path, scale, p: dict, rule: str = "neuber"):
    """按材料记忆走一遍历程。scale：弹性应力 = scale × 历程（可带符号，一组一起算）→ 每个循环的（应变幅, 平均应力, 最大应力），
    形状（循环数, 比例数）"""
    scale = np.atleast_1d(np.asarray(scale, float))
    x, o = path.x, path.origin
    big = float(np.abs(scale).max()) * float(np.abs(x).max())
    if big <= 0:
        z = np.zeros((len(path.w), len(scale)))
        return z, z, z
    tab = _local_table(p, max(big, 1e-9), rule)
    mag, sg = np.abs(scale), np.sign(scale)
    s, e = np.zeros((len(x), len(scale))), np.zeros((len(x), len(scale)))
    s0, e0 = local(abs(x[0]) * mag, p, tab)
    s[0], e[0] = np.sign(x[0]) * sg * s0, np.sign(x[0]) * sg * e0
    later = np.nonzero(o >= 0)[0]
    d = x[later] - x[o[later]]
    ds, de = local(np.abs(d)[:, None] / 2 * mag, p, tab)
    ds, de = 2 * ds * np.sign(d)[:, None] * sg, 2 * de * np.sign(d)[:, None] * sg
    for k, i in enumerate(later):
        s[i] = s[o[i]] + ds[k]
        e[i] = e[o[i]] + de[k]
    a, b = path.a, path.b
    return np.abs(e[a] - e[b]) / 2, (s[a] + s[b]) / 2, np.maximum(s[a], s[b])


def strain_damage(path: Path, scale, p: dict, mean: str = "morrow", rule: str = "neuber") -> np.ndarray:
    """每遍历程的损伤（Miner），一个比例一个值"""
    scale = np.atleast_1d(np.asarray(scale, float))
    out = np.zeros(len(scale))
    step = max(1, int(4e6 // max(len(path.x), 1)))               # 长历程分批，免得占太多内存
    for i in range(0, len(scale), step):
        ea, sm, smax = walk(path, scale[i:i + step], p, rule)
        out[i:i + step] = (path.w[:, None] / cycles_to_initiation(ea, sm, smax, p, mean)).sum(axis=0)
    return out


def stress_damage(path: Path, scale, s_d: float, n_d: float, k: float, rm: float, haibach: bool) -> np.ndarray:
    """应力寿命：名义幅值、平均 → Goodman → S-N → Miner，每遍历程的损伤"""
    from analysis.fea.fatigue_fe import goodman, sn_life
    sa, sm, w = path.nominal()
    out = []
    for c in np.atleast_1d(np.asarray(scale, float)):
        n = sn_life(goodman(sa * abs(c), sm * c, rm), s_d, n_d, k, haibach)
        out.append(float((w / np.maximum(n, 1e-300)).sum()))
    return np.array(out)


def by_scale(fn, scale) -> np.ndarray:
    """一批节点的比例 → 损伤：正、负各建一张对数表去查，最大的几个重新精算"""
    scale = np.asarray(scale, float)
    out = np.zeros(len(scale))
    top = float(np.abs(scale).max(initial=0.0))
    if top <= 0:
        return out
    if len(scale) <= TABLE_POINTS:
        return fn(scale)
    grid = top * np.exp(np.linspace(-math.log(TABLE_SPAN), 0, TABLE_POINTS))
    for sg in (1.0, -1.0):
        sel = (np.sign(scale) == sg) & (np.abs(scale) >= grid[0])
        if not sel.any():
            continue
        d = fn(sg * grid)
        with np.errstate(divide="ignore"):
            ld = np.log(d)
        q = np.log(np.abs(scale[sel]))
        ok = np.isfinite(ld)
        v = np.zeros(int(sel.sum()))
        if ok.any():
            lg = np.log(grid)
            r = q >= lg[ok][0]
            v[r] = np.exp(np.interp(q[r], lg[ok], ld[ok]))
        out[sel] = v
    hot = np.argsort(-out)[:EXACT_TOP]
    out[hot] = fn(scale[hot])
    return out


# ---------- 名义截面屈服 ----------

def section_yielded(tets, pos, vm, limit: float, min_share: float = 0.01) -> bool:
    """等效应力超过 limit 的单元去掉以后，剩下的实体断成两大块（各占 ≥ 1 % 体积）：说明有一整个截面屈服了，Neuber 不再成立。
    弯曲时中性轴附近一直是弹性的，这个办法认不出来"""
    t = np.asarray(tets, np.int64)[:, :4]
    hot = np.array([all(vm.get(int(n), 0.0) > limit for n in e) for e in t])
    if not hot.any():
        return False
    if hot.all():
        return True
    ids, inv = np.unique(t, return_inverse=True)
    inv = inv.reshape(t.shape)
    P = np.array([pos[int(n)] for n in ids], float)
    v = np.abs(np.einsum("ij,ij->i", P[inv[:, 1]] - P[inv[:, 0]], np.cross(P[inv[:, 2]] - P[inv[:, 0]], P[inv[:, 3]] - P[inv[:, 0]]))) / 6

    def pieces(keep):
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        e = inv[keep]
        r, c = e[:, [0, 0, 0]].ravel(), e[:, 1:].ravel()
        _k, lab = connected_components(coo_matrix((np.ones(len(r)), (r, c)), shape=(len(ids), len(ids))), directed=False)
        vol = np.bincount(lab[e[:, 0]], weights=v[keep])
        return int((vol >= min_share * v.sum()).sum())

    return pieces(~hot) > pieces(np.ones(len(t), bool))


# ---------- 整个网格 ----------

def channels_of(cfg: dict) -> tuple[list[str], np.ndarray, np.ndarray | None, np.ndarray | None]:
    """算例的 history → (工况名, 系数矩阵 [工况 × 点], 每点的级, 每级次数)"""
    h = cfg["history"]
    if "blocks" in h:
        x, lev, n = expand_blocks(h["blocks"])
        return [h["case"]], x[None, :], lev, n
    return [c["case"] for c in h["channels"]], np.array([c["points"] for c in h["channels"]], float), None, None


def _reference(T):
    """每个节点：几个工况的应力张量 [工况 × 节点 × 6] → 参考方向上的带符号等效应力 [工况 × 节点]、是否成比例、符号是否定不准"""
    from analysis.fea.fatigue_fe import PROP_COS, _mat3, signed_von_mises, von_mises
    w = np.array([1, 1, 1, 2 ** 0.5, 2 ** 0.5, 2 ** 0.5])
    vm = von_mises(T)
    k = np.argmax(vm, axis=0)
    j = np.arange(T.shape[1])
    R = T[k, j]
    nr = np.linalg.norm(R * w, axis=-1)
    with np.errstate(invalid="ignore", divide="ignore"):
        cos = np.einsum("kni,ni->kn", T * w, R * w) / (np.linalg.norm(T * w, axis=-1) * nr)
    cos = np.where(np.isfinite(cos), cos, 1.0)
    tiny = vm <= 1e-6 * max(float(vm.max(initial=0)), 1e-30)
    prop = ((np.abs(cos) >= PROP_COS) | tiny).all(axis=0)
    s = signed_von_mises(R)
    ev = np.linalg.eigvalsh(_mat3(R))
    big = np.abs(ev).max(axis=1)
    tie = np.abs(ev[:, 0] + ev[:, 2]) <= TIE * np.maximum(big, 1e-30)
    return np.sign(s) * np.sign(np.where(cos == 0, 1.0, cos)) * vm, prop, tie


def _damage_fn(cfg, mat, beta, mean=None, rule="neuber"):
    """(路径, 比例) → 损伤。应变寿命按 mean、rule；应力寿命忽略这两个"""
    if cfg.get("method", "stress_life") == "strain_life":
        p = params(mat, beta)
        mean = mean or cfg.get("mean_stress", "morrow")
        return lambda path, c: strain_damage(path, c, p, mean, rule)
    a = (float(mat["fatigue_limit_bending_mpa"]) * beta, float(mat["sn_knee_cycles"]), float(mat["sn_exponent"]),
         float(mat["ultimate_strength_mpa"]), cfg.get("miner", "haibach") == "haibach")
    return lambda path, c: stress_damage(path, c, *a)


def _body(H, lev, n_lev, s, prop, tie, fn):
    """一个实体里各节点的每遍损伤。返回 (损伤, 没精算的节点, 说明)"""
    D = np.zeros(s.shape[1])
    skipped = np.zeros(s.shape[1], bool)
    notes = []
    if len(H) == 1:
        path = Path(H[0], lev, n_lev)
        D = by_scale(lambda c: fn(path, c), s[0])
        if tie.any():
            D[tie] = np.maximum(D[tie], by_scale(lambda c: fn(path, c), -s[0][tie]))
        return D, skipped, notes
    idx = np.nonzero(prop)[0]
    rng, proxy = np.zeros(len(idx)), np.zeros(len(idx))
    step = max(1, int(2e7 // H.shape[1]))
    for i in range(0, len(idx), step):              # 两种排序：总幅度、相邻变化的 5 次方之和（近似损伤）
        y = s[:, idx[i:i + step]].T @ H
        rng[i:i + step] = np.ptp(y, axis=1)
        proxy[i:i + step] = (np.abs(np.diff(y, axis=1)) ** 5).sum(axis=1)
    pick = np.unique(np.r_[np.argsort(-rng)[:MULTI_TOP], np.argsort(-proxy)[:MULTI_TOP]])
    for j in idx[pick]:
        y = s[:, j] @ H
        if np.ptp(y) <= 1e-9 * max(float(np.abs(s).max()), 1e-30):
            continue
        path = Path(y)
        D[j] = fn(path, [1.0])[0]
        if tie[j]:
            D[j] = max(D[j], fn(path, [-1.0])[0])
    skipped[np.setdiff1d(idx, idx[pick])] = True
    if skipped.any():
        notes.append(f"几个工况叠加：{len(idx)} 个节点里精算了变化最大的 {len(pick)} 个，其余没有算寿命")
    return D, skipped, notes


def compute(cfg: dict, cases: list[dict], node_body: dict, mats: list[dict], pos: dict, eval_nodes=None, tets=None) -> dict:
    """逐节点的变幅疲劳（恒幅的应变寿命也走这里）。cases：与 channels_of 同顺序的各工况应力 {节点: 6 分量}；
    tets：{实体下标: 四面体}，用来查有没有整个截面屈服。返回结果 dict（字段同 fatigue_fe.compute，另有 range、history）"""
    from analysis.fea.fatigue_fe import von_mises
    strain = cfg.get("method", "stress_life") == "strain_life"
    names, H, lev, n_lev = channels_of(cfg)
    beta, eps = float(cfg["surface_factor"]), float(cfg["size_factor"])
    nreq = float(cfg["repeats_required"])
    ids = np.array(sorted(n for n in cases[0] if n in node_body and all(n in c for c in cases[1:])
                          and (eval_nodes is None or n in eval_nodes)), np.int64)
    T = np.array([[c[int(n)][:6] for n in ids] for c in cases], float)
    nb = np.array([node_body[int(n)] for n in ids])
    s, prop, tie = _reference(T)
    life = np.full(len(ids), np.nan)
    unknown, notes, bodies, est = [], [], [], []
    use = {}
    for bi, m in enumerate(mats):
        sel = np.nonzero(nb == bi)[0]
        if not len(sel):
            continue
        name = m.get("name") or m.get("id")
        if strain and not m.get("cyclic"):
            e = estimate(m) if cfg.get("estimate_cyclic") else None
            if e is None:
                unknown.append(f"{name} 缺循环性能数据（σ′f、b、ε′f、c、K′、n′），应变寿命算不了"
                               + ("；这类材料也不能按抗拉强度估算" if cfg.get("estimate_cyclic") else ""))
                continue
            m = {**m, "cyclic": e}
            est.append(name)
            unknown.append(f"{name} 没有循环性能试验数据，六个参数是按抗拉强度估算的（统一材料律），寿命只供参考")
        if not strain:
            need = [k for k in ("fatigue_limit_bending_mpa", "sn_knee_cycles", "sn_exponent", "ultimate_strength_mpa") if k not in m]
            if need:
                unknown.append(f"{name} 缺疲劳数据：{'、'.join(need)}")
                continue
        use[bi] = m
        fn = _damage_fn(cfg, m, beta * eps)
        D, skipped, more = _body(H, lev, n_lev, s[:, sel], prop[sel], tie[sel], fn)
        notes += [f"{name}：{x}" for x in more]
        bad = np.nonzero(~prop[sel])[0]
        if len(bad):                                # 主方向变化：按各工况最大值直接相加估一个上限；上限都不如最危险点危险的，不影响结论
            cap = (np.abs(H).max(axis=1)[:, None] * von_mises(T[:, sel[bad]])).sum(axis=0)
            pair = Path([1.0, -1.0])
            most = by_scale(lambda c, fn=fn, pair=pair: fn(pair, c), cap) * H.shape[1] * 0.5
            over = most > D.max(initial=0.0)
            if over.any():
                unknown.append(f"{name} 有 {int(over.sum())} 个受力较大的节点主应力方向随载荷变化，变幅疲劳这一版只算方向不变的")
            skipped[bad] = True
            notes.append(f"{name}：{len(bad)} 个节点主应力方向随载荷变化，没有算寿命")
        with np.errstate(divide="ignore"):
            life[sel] = np.where(skipped, np.nan, 1 / D)
        if strain:
            top = np.array([np.abs(s[:, sel[i:i + 2000]].T @ H).max(axis=1) for i in range(0, len(sel), 2000)], dtype=object)
            top = np.concatenate(list(top)).astype(float)
            if len(bad):
                top[bad] = cap                     # 方向变化的节点用各工况相加的上限
            peak = dict(zip(ids[sel].tolist(), top.tolist(), strict=True))
            ys = m.get("yield_strength_mpa")
            if ys is None:
                unknown.append(f"{name} 没有屈服强度，查不了截面有没有整个屈服")
            elif tets is None or tets.get(bi) is None:
                unknown.append(f"{name}：这种网格查不了截面有没有整个屈服")
            elif max(peak.values()) > float(ys) and section_yielded(tets[bi], pos, peak, float(ys)):
                unknown.append(f"{name} 有一整个截面的弹性应力超过屈服强度 {float(ys):g} MPa，应变寿命的局部塑性近似不成立，请改用弹塑性分析")
    ok = ~np.isnan(life)
    per = None
    out = {"method": cfg.get("method", "stress_life"), "loading": cfg["loading"], "cycles_required": nreq,
           "miner": cfg.get("miner", "haibach"), "factors": {"surface_factor": beta, "size_factor": eps, "source": "用户填写"},
           "notch_support": "没算（FKM 材料组常数没有可公开引用的来源，支持系数取 1，偏保守）" if cfg.get("notch_support", True) else "不用",
           "nodes": len(ids), "nonproportional_nodes": int((~prop).sum()), "findley_nodes": 0, "unknown": unknown, "notes": notes}
    if est:
        out["estimated_cyclic"] = est
    if ok.any():
        idx = np.nonzero(ok)[0]
        j = int(idx[np.argmin(life[idx])])
        L = float(life[j])
        y = s[:, j] @ H
        m = use[int(nb[j])]
        path = Path(y, lev, n_lev) if np.ptp(y) > 0 else None
        out["worst"] = {"node": int(ids[j]), "at": [round(float(x), 4) for x in pos[int(ids[j])]], "life_cycles": None if math.isinf(L) else L,
                        "damage": 0.0 if math.isinf(L) else nreq / L, "nonproportional": False, "body": int(nb[j])}
        if path is not None:
            sa, sm, _w = path.nominal()
            k = int(np.argmax(sa))
            out["worst"].update(sigma_a_mpa=round(float(sa[k]), 8), sigma_m_mpa=round(float(sm[k]), 8), sigma_a_eq_mpa=round(float(sa[k]), 8))
            per = path.cycles
            out["history"] = {"cases": names, "points": int(H.shape[1]) if lev is None else None, "levels": None if lev is None else len(n_lev),
                              "turning_points": len(path.x) - 1, "cycles_per_repeat": per,
                              "life_total_cycles": None if math.isinf(L) else L * per}
            sg = -1.0 if tie[j] and _damage_fn(cfg, m, beta * eps)(path, [-1.0])[0] > _damage_fn(cfg, m, beta * eps)(path, [1.0])[0] else 1.0
            out["distribution"] = distribution(path, sg, _damage_fn(cfg, m, beta * eps), strain and params(m, beta * eps), cfg)
            if strain:
                rg = {}
                for rule in ("neuber", "glinka"):
                    for mean in ("morrow", "swt"):
                        d = float(_damage_fn(cfg, m, beta * eps, mean, rule)(path, [sg])[0])
                        rg[f"{rule}_{mean}"] = None if d <= 0 else 1 / d
                out["range"] = {"mean_stress": cfg.get("mean_stress", "morrow"), "life": rg}
        for bi, _m in enumerate(mats):
            sel = ok & (nb == bi)
            if sel.any():
                Lb = float(life[sel].min())
                bodies.append({"body": bi, "life_cycles": None if math.isinf(Lb) else Lb, "damage": 0.0 if math.isinf(Lb) else nreq / Lb})
    if strain and out.get("worst"):
        L = out["worst"]["life_cycles"]
        if L is None or (per and L * per > LIFE_MAX_CYCLES):
            out["too_long"] = True
    out["bodies"] = bodies
    out["life_field"] = {int(n): (None if math.isinf(v) else float(v)) for n, v in zip(ids, life) if not math.isnan(v)}
    return out


def distribution(path: Path, sg: float, fn, p, cfg, bins: int = 24) -> list[dict]:
    """最危险点每遍历程的循环分布：按应力幅值分档，每档的次数与占总损伤的比例"""
    sa, sm, w = path.nominal()
    if p:
        ea, m, x = walk(path, [sg], p)
        d = w / cycles_to_initiation(ea[:, 0], m[:, 0], x[:, 0], p, cfg.get("mean_stress", "morrow"))
    else:
        d = np.array([fn(_One(a, b, c), [sg])[0] for a, b, c in zip(sa, sm, w)])
    top = float(sa.max())
    k = np.minimum((sa / top * bins).astype(int), bins - 1)
    tot = float(d.sum())
    return [{"sigma_a_mpa": round(top * (i + 0.5) / bins, 6), "cycles": float(w[k == i].sum()),
             "damage_share": float(d[k == i].sum() / tot) if tot > 0 else 0.0} for i in range(bins) if (k == i).any()]


class _One:
    """单个循环，给 distribution 逐个算应力寿命的损伤"""

    def __init__(self, a, m, w):
        self._v = (np.array([a]), np.array([m]), np.array([w]))

    def nominal(self):
        return self._v
