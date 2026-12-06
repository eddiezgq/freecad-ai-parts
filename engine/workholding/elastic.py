"""F9 弹性接触分力（ADR-0184 第 3、4 节；Li、Melkote, J. Manuf. Sci. Eng. 121(3):485, 1999）。纯计算：不联网、不调用 LLM、不读数据库。

零件当刚体，每个接触当弹簧：
- 定位点、支承点：法向只推不拉（受拉就整点去掉，法向、切向一起），切向是弹簧，|F_t| ≤ μN，超了换成与滑动方向相反、大小 μN 的摩擦力；
- 压紧点（力控：气缸、液压缸、拧到力矩的螺钉）：法向力是给定的夹紧力，切向同样是弹簧加摩擦；
- 锁住的压紧件、液压支撑：带预载的弹簧，总法向力 = 预载 + 刚度 × 压入增量；掉到 0 以下照样整点去掉。
法向刚度可以是线性的，也可以是球面 Hertz 接触串联元件本体（非线性：F = (4/3)E*√R·δ_h^{3/2}，总压入 δ = δ_h + F/k_body），牛顿法解。

刚体位移 u = (平移 t, 小转角 θ)；接触点位移 d = t + θ × r = J u，J = [I, −[r]×]，r = 接触点 − 参考点；
接触推零件的力 f 折成广义力 Jᵀ f = (f, r × f)。牛顿迭代：K_T Δu = Σ Jᵀ f + w，K_T = Σ Jᵀ K_i J。

单位：mm、N、MPa。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

MAX_ITER = 300


@dataclass(frozen=True)
class Hertz:
    """球面接触串联元件本体：e_star 合成弹性模量（MPa），radius_mm 球半径，k_body 本体刚度（N/mm，None 为刚体）"""

    e_star: float
    radius_mm: float
    k_body: float | None = None

    def _c(self) -> float:
        return 4.0 / 3.0 * self.e_star * math.sqrt(self.radius_mm)

    def force(self, delta: float) -> tuple[float, float]:
        """总压入量 δ → (法向力, 切线刚度 dF/dδ)。切线刚度 = 1 / (1/(2E*a) + 1/k_body)"""
        if delta <= 0:
            return 0.0, 0.0
        c = self._c()
        if self.k_body is None:
            return c * delta ** 1.5, 1.5 * c * math.sqrt(delta)
        lo, hi = 0.0, delta                                   # δ_h ∈ (0, δ]，g 单调增：二分 + 牛顿
        dh = delta
        for _ in range(200):
            g = dh + c * dh ** 1.5 / self.k_body - delta
            if g > 0:
                hi = dh
            else:
                lo = dh
            dg = 1.0 + 1.5 * c * math.sqrt(dh) / self.k_body
            nxt = dh - g / dg
            dh = nxt if lo < nxt < hi else (lo + hi) / 2
            if hi - lo <= 1e-14 * delta or abs(g) <= 1e-14 * delta:
                break
        kh = 1.5 * c * math.sqrt(dh)                          # = 2E*a
        return c * dh ** 1.5, 1.0 / (1.0 / kh + 1.0 / self.k_body)

    def delta_of(self, f: float) -> float:
        """法向力 f 对应的总压入量（预载用）"""
        if f <= 0:
            return 0.0
        return (f / self._c()) ** (2.0 / 3.0) + (f / self.k_body if self.k_body else 0.0)


@dataclass(frozen=True)
class Spring:
    """一个接触。normal：单位向量，接触推零件的方向。定位、支承点 k_n、hertz 二选一；力控的压紧点只给 clamp_force"""

    name: str
    point: tuple[float, float, float]
    normal: tuple[float, float, float]
    mu: float
    k_t: float | None = None                 # 切向刚度；None：切向不传力
    k_n: float | None = None
    hertz: Hertz | None = None
    preload: float = 0.0                     # 锁住前的法向预载（N）
    clamp_force: float | None = None         # 力控的压紧点：法向力固定


@dataclass
class Result:
    status: str                              # ok；unstable：剩下的接触约束不住零件；slip：摩擦不够会滑；no_converge
    normal: dict[str, float] = field(default_factory=dict)
    tangential: dict[str, tuple[float, float, float]] = field(default_factory=dict)
    sliding: tuple[str, ...] = ()
    separated: tuple[str, ...] = ()
    u: tuple[float, ...] = ()
    message: str = ""


def _skew(r: np.ndarray) -> np.ndarray:
    return np.array([[0.0, -r[2], r[1]], [r[2], 0.0, -r[0]], [-r[1], r[0], 0.0]])


class _Model:
    def __init__(self, springs: Sequence[Spring], loads, center):
        names = [s.name for s in springs]
        if len(set(names)) != len(names):
            raise ValueError("接触点重名")
        for s in springs:
            if s.clamp_force is None and (s.k_n is None) == (s.hertz is None):
                raise ValueError(f"接触 {s.name} 的法向刚度要给 k_n 或 hertz 之一")
            if abs(math.sqrt(sum(x * x for x in s.normal)) - 1.0) > 1e-9:
                raise ValueError(f"接触 {s.name} 的法向不是单位向量")
        self.s = list(springs)
        pts = np.array([s.point for s in springs], float)
        self.c = np.array(center, float) if center is not None else pts.mean(axis=0)
        self.r = pts - self.c
        self.n = np.array([s.normal for s in springs], float)
        self.J = [np.hstack([np.eye(3), -_skew(r)]) for r in self.r]
        self.P = [np.eye(3) - np.outer(v, v) for v in self.n]
        self.w = np.zeros(6)
        for f, p in loads:
            f = np.asarray(f, float)
            self.w[:3] += f
            self.w[3:] += np.cross(np.asarray(p, float) - self.c, f)
        self.L = max(float(np.max(np.linalg.norm(self.r, axis=1))), 1.0)
        self.pen0: dict[int, float] = {}
        self.fref = max(1.0, float(np.abs(self.w).max()), *(abs(s.clamp_force or 0) + s.preload for s in springs)) / len(springs)

    def normal(self, i: int, d: np.ndarray) -> tuple[float, float]:
        """(法向力, 法向切线刚度)"""
        s = self.s[i]
        if s.clamp_force is not None:
            return s.clamp_force, 0.0
        pen = -float(d @ self.n[i]) - self.pen0.get(i, 0.0)     # 锁住件：压入量从“预载已平衡”的状态算起
        if s.hertz is not None:
            f, k = s.hertz.force(pen + s.hertz.delta_of(s.preload))
            if k == 0.0:                                       # 还没压上：给牛顿法一个起步刚度（只影响迭代方向，不影响力）
                k = s.hertz.force(s.hertz.delta_of(self.fref))[1]
            return f, k
        return s.preload + s.k_n * pen, s.k_n

    def forces(self, u, active, slide):
        """各接触推零件的力（法向力, 切向力向量）、广义合力、切线刚度"""
        R = self.w.copy()
        K = np.zeros((6, 6))
        out = {}
        for i, s in enumerate(self.s):
            if not active[i]:
                continue
            d = self.J[i] @ u
            N, kn = self.normal(i, d)
            if s.k_t is None:
                ft = np.zeros(3)
            elif i in slide:                                       # 滑动点：力 μN 沿试算切向力方向，加一致切线刚度（return mapping）
                trial = -s.k_t * (self.P[i] @ d)
                nt = float(np.linalg.norm(trial))
                t = trial / nt if nt > 0 else slide[i]
                ft = s.mu * max(N, 0.0) * t
                if nt > 0:
                    K += (s.mu * max(N, 0.0) * s.k_t / nt) * (self.J[i].T @ (self.P[i] - np.outer(t, t)) @ self.J[i])
                K += s.mu * kn * np.outer(self.J[i].T @ t, self.J[i].T @ self.n[i])
            else:
                ft = -s.k_t * (self.P[i] @ d)
                K += s.k_t * (self.J[i].T @ self.P[i] @ self.J[i])
            f = N * self.n[i] + ft
            R += self.J[i].T @ f
            K += kn * np.outer(self.J[i].T @ self.n[i], self.J[i].T @ self.n[i])
            out[i] = (N, ft)
        return out, R, K


def solve(springs: Sequence[Spring], loads: Sequence[tuple[Sequence[float], Sequence[float]]],
          center: Sequence[float] | None = None) -> Result:
    """loads：[(力 N, 作用点 mm)]。返回各接触的法向力、切向力。
    每轮按当前位移重定接触状态（不留历史，适用于单调加载的准静态）：法向受拉的整点离开、压入了又回来；
    切向试算力 k_t·|d_t| 不超过 μN 就粘着（弹簧），超了就滑（力 = μN，沿试算力方向）。状态不再变、位移收敛才算解出"""
    m = _Model(springs, loads, center)
    pre = [i for i, s in enumerate(m.s) if s.preload > 0 and s.clamp_force is None]
    if pre:
        # 第一步：带预载的件当力控（力 = 预载），连同夹紧力、不加外载，解出锁住时的位置 u0；第二步：锁住，压入量从 u0 起算
        from dataclasses import replace

        first = [replace(s, clamp_force=s.preload, k_n=None, hertz=None) if i in pre else s for i, s in enumerate(m.s)]
        r0 = _solve(_Model(first, [], center))
        if r0.status != "ok":
            return Result(r0.status, message="锁住前（只有预载、夹紧力）就平衡不了：" + r0.message)
        u0 = np.array(r0.u)
        m.pen0 = {i: -float((m.J[i] @ u0) @ m.n[i]) for i in pre}
    return _solve(m)


def _solve(m: _Model) -> Result:
    sc = np.array([1, 1, 1, 1 / m.L, 1 / m.L, 1 / m.L])      # 转角乘 L 后与平移同量级
    active = [True] * len(m.s)
    slide: dict[int, np.ndarray] = {}
    u = np.zeros(6)
    fscale = max(1.0, float(np.abs(m.w).max()), *(abs(s.clamp_force or 0) + s.preload for s in m.s))
    seen: dict = {}
    for _it in range(MAX_ITER):
        out, R, K = m.forces(u, active, slide)
        Ks = K * np.outer(sc, sc)
        rs = sc * R
        # 只约束了部分方向（如只有竖直支承、没有切向刚度）也行，只要没约束的方向上没有载荷：最小范数解，再核方程真被满足
        du_s, *_ = np.linalg.lstsq(Ks, rs, rcond=1e-12)
        if float(np.abs(Ks @ du_s - rs).max()) > 1e-9 * fscale and not slide:
            return Result("unstable", message="剩下的接触约束不住零件（有载荷的方向上没有刚度），平衡不了")
        du = sc * du_s                                         # 有接触在滑时方程可能暂时不相容：取最小二乘，迭代到最后再核平衡
        u = u + du
        new_active = []
        for i, s in enumerate(m.s):
            if s.clamp_force is not None:
                new_active.append(True)
            else:
                new_active.append(m.normal(i, m.J[i] @ u)[0] >= -1e-9 * fscale)
        new_slide: dict[int, np.ndarray] = {}
        for i, s in enumerate(m.s):
            if not new_active[i] or s.k_t is None:
                continue
            N = max(m.normal(i, m.J[i] @ u)[0], 0.0)
            trial = -s.k_t * (m.P[i] @ (m.J[i] @ u))
            nt = float(np.linalg.norm(trial))
            if i in slide:                                    # 已在滑：沿当前滑动方向的试算判断是否回到粘着
                d_old = slide[i]
                if nt <= s.mu * N * (1 - 1e-9):
                    continue
                new_slide[i] = trial / nt if nt > 0 else d_old
            elif nt > s.mu * N * (1 + 1e-9) + 1e-12 * fscale:
                new_slide[i] = trial / nt
        changed = new_active != active or set(new_slide) != set(slide) or any(
            float(np.linalg.norm(new_slide[i] - slide[i])) > 1e-9 for i in new_slide if i in slide)
        active, slide = new_active, new_slide
        if not changed and float(np.abs(du[:3]).max() + m.L * np.abs(du[3:]).max()) <= 1e-12 * m.L:
            break
        key = (tuple(active), tuple(sorted(slide)))
        if not changed:
            continue
        seen[key] = seen.get(key, 0) + 1
        if seen[key] >= 10:                                    # 同一个状态回来十次：在几个状态之间来回跳（牛顿迭代中偶尔回到旧状态是正常的）
            return _stuck(m, active, slide)
    else:
        return _stuck(m, active, slide)
    out, R, _ = m.forces(u, active, slide)
    res = Result("ok", u=tuple(float(x) for x in u))
    for i, s in enumerate(m.s):
        N, ft = out.get(i, (0.0, np.zeros(3)))
        res.normal[s.name] = float(N)
        res.tangential[s.name] = tuple(float(x) for x in ft)
    res.sliding = tuple(m.s[i].name for i in sorted(slide) if active[i])
    res.separated = tuple(s.name for i, s in enumerate(m.s)
                          if not active[i] or (s.hertz is not None and res.normal[s.name] <= 0.0))
    if float(np.abs(R[:3]).max()) > 1e-6 * fscale or float(np.abs(R[3:]).max()) > 1e-6 * fscale * m.L:
        res.status, res.message = "slip", "摩擦不够，零件平衡不了（会滑）"
    return res


def _stuck(m: _Model, active, slide) -> Result:
    """没收敛：能传切向力的接触全在滑时，是摩擦不够（会滑）；否则照实说没收敛"""
    tang = [i for i, s in enumerate(m.s) if active[i] and s.k_t is not None]
    if tang and all(i in slide for i in tang):
        return Result("slip", sliding=tuple(m.s[i].name for i in sorted(slide)), message="摩擦不够，零件平衡不了（会滑）")
    return Result("no_converge", message="接触状态来回变，没收敛")


# ---------------------------------------------------------------- 刚度不确定范围：角点枚举（ADR-0184 第 4 节）
MAX_CORNERS_EXP = 12                 # 2^12 = 4096 个角点，每个完整求解；再多判 unknown，不抽样


@dataclass
class Envelope:
    """各接触法向力在不确定范围所有角点下的最小、最大值。rigorous 为假时只作估计（接触状态变了、有滑动或有 Hertz 非线性接触）"""

    lo: dict[str, float] = field(default_factory=dict)
    hi: dict[str, float] = field(default_factory=dict)
    nominal: dict[str, float] = field(default_factory=dict)
    rigorous: bool = True
    status: str = "ok"                       # ok；too_many：角点太多没算；其余同 Result.status（标称解就不行）
    notes: list[str] = field(default_factory=list)
    corners: int = 0


def _scaled(s: Spring, lam: float) -> Spring:
    from dataclasses import replace

    return replace(s, k_n=None if s.k_n is None else s.k_n * lam, k_t=None if s.k_t is None else s.k_t * lam,
                   hertz=None if s.hertz is None else Hertz(s.hertz.e_star * lam, s.hertz.radius_mm,
                                                            None if s.hertz.k_body is None else s.hertz.k_body * lam))


def envelope(springs: Sequence[Spring], loads, low: float, high: float, center=None) -> Envelope:
    """各接触刚度（法向、切向一起）分别取 low、high 两头，枚举全部 2^m 个角点（不抽样）。
    只有法向线性弹簧（没有切向弹簧、没有 Hertz）、接触状态不变时，每个接触力对单个刚度是秩一修正下的线性分式、单调，最值必在角点，
    结论严格；否则标“只作估计”。注意：受力对各刚度同乘一个数不变，但这不能把角点减半（换算后的刚度落在盒子外），所以全部枚举"""
    if not (0 < low <= 1 <= high):
        raise ValueError("不确定范围要 0 < low ≤ 1 ≤ high")
    env = Envelope()
    nom = solve(springs, loads, center)
    env.status = nom.status
    if nom.status != "ok":
        env.notes.append(nom.message)
        return env
    env.nominal = dict(nom.normal)
    idx = [i for i, s in enumerate(springs) if s.k_n is not None or s.hertz is not None or s.k_t is not None]
    m = len(idx)
    if m > MAX_CORNERS_EXP:
        env.status = "too_many"
        env.notes.append(f"有刚度的接触 {m} 个，角点 2^{m} 个太多，没算（不抽样）")
        return env
    if low == high == 1.0:
        env.lo, env.hi, env.corners = dict(nom.normal), dict(nom.normal), 1
        return env
    nonlinear = any(s.hertz is not None for s in springs)
    if any(s.k_t is not None and s.name not in nom.separated for s in springs):
        env.rigorous = False
        env.notes.append("有切向弹簧：刚度乘一个数是秩三修正，受力对它不一定单调，角点结论只作估计")
    if nonlinear:
        env.rigorous = False
        env.notes.append("有球面（Hertz）接触，力对刚度不一定单调，角点结论只作估计")
    if nom.sliding:
        env.rigorous = False
        env.notes.append("标称解里有接触在滑动，角点结论只作估计")
    names = [s.name for s in springs]
    lo = {n: math.inf for n in names}
    hi = {n: -math.inf for n in names}
    state = (set(nom.separated), set(nom.sliding))
    for bits in range(1 << m):
        lam = {idx[j]: (high if bits >> j & 1 else low) for j in range(m)}
        sp = [_scaled(s, lam.get(i, 1.0)) for i, s in enumerate(springs)]
        r = solve(sp, loads, center)
        if r.status != "ok":
            env.rigorous = False
            env.status = r.status
            env.notes.append(f"有角点平衡不了：{r.message}")
            break
        if (set(r.separated), set(r.sliding)) != state:
            if env.rigorous:
                env.notes.append("有角点的接触状态（离开、滑动）与标称解不同，角点结论只作估计")
            env.rigorous = False
        for n in names:
            v = r.normal[n]
            lo[n] = min(lo[n], v)
            hi[n] = max(hi[n], v)
    env.corners = 1 << m
    env.lo, env.hi = lo, hi
    return env
