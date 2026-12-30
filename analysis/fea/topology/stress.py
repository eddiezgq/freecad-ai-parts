"""用料固定、让最大应力最小（细则-F23，ADR-0366）。

最大值不能求导，用 p 范数代替：把所有格子、所有工况的相当应力合成一个光滑的数。每个工况多解一次方程（伴随法）得到导数。
格子上的应力只用来找形状：边缘是台阶，数有误差，达没达标看变回实体后的有限元。
"""

from __future__ import annotations

import numpy as np

from analysis.fea.topology import core

NORM = 12.0                                            # p 范数的次数：越大越像最大值，也越难收敛
RELAX = 0.5                                            # 半密度格子的应力乘 ρ^0.5：不然材料越少应力越大，永远去不干净
#        黑白化, 步数, 每步最多改多少。一级一级慢慢加：一次翻倍会让边缘的应力突然跳高（预研里最后一级就没降回来）
STAGES = ((4.0, 25, 0.03), (5.6, 12, 0.03), (8.0, 15, 0.03), (11.0, 12, 0.02), (16.0, 15, 0.02), (22.0, 15, 0.015), (32.0, 20, 0.01))
SOFTER = 1.4                                           # 最多比刚度最大的方案软多少倍：防止细杆断开


def _matrices(size, nu):
    """格子中心：应变 → 应力 → 相当应力（模量 1）。返回 S（6×24）和 V（相当应力² = sᵀVs）"""
    D = np.zeros((6, 6))
    D[:3, :3] = nu
    D[range(3), range(3)] = 1 - nu
    D[range(3, 6), range(3, 6)] = (1 - 2 * nu) / 2
    D /= (1 + nu) * (1 - 2 * nu)
    B = np.zeros((6, 24))
    for a, c in enumerate(core.CORNERS):
        x, y, z = ((1 if c[k] else -1) / 4 / size[k] for k in range(3))
        B[:, 3 * a:3 * a + 3] = [[x, 0, 0], [0, y, 0], [0, 0, z], [y, x, 0], [0, z, y], [z, 0, x]]
    V = np.zeros((6, 6))
    V[:3, :3] = -0.5
    V[range(3), range(3)] = 1
    V[range(3, 6), range(3, 6)] = 3
    return D @ B, V


class Stress:
    """problem：core.Problem；look：看应力的格子（约束、受力处边上的不看，和有限元核查同一口径）"""

    def __init__(self, problem: core.Problem, size, look, nu: float = 0.3):
        self.p, self.look = problem, look & problem.active
        self.S, self.V = _matrices(size, nu)
        self.back = [None] * len(problem.cases)

    def solve(self, rho, tol=1e-3, slope=True, norm=NORM, penalty=3.0):
        """（p 范数, 真正的最大值, 对密度的导数, 应变能, 应变能对密度的导数）。应力是模量 1 时的数，乘不乘模量都一样"""
        P, L = self.p, self.p.solver.L[0]
        energy, d_energy, _each, _e = P.energy(rho, penalty, tol)
        root = np.maximum(rho, 0) ** RELAX
        vm, st = [], []
        for u in P.u:
            s = u[L.ed] @ self.S.T
            st.append(s)
            vm.append(np.sqrt(np.maximum(np.einsum("ei,ij,ej->e", s, self.V, s), 1e-30)).reshape(P.n))
        r = [np.where(self.look, root * v, 0.0) for v in vm]
        top = max(float(a.max()) for a in r)
        if top <= 0:
            raise ValueError("要看应力的地方没有材料")
        size = top * sum(float(((a / top) ** norm).sum()) for a in r) ** (1 / norm)
        if not slope:
            return size, top, None, energy, d_energy
        d = np.zeros(P.n)
        inner = np.where(P.active, np.maximum(rho, 0), 0) ** (penalty - 1)
        for k, (a, v, s) in enumerate(zip(r, vm, st)):
            g = (a / size) ** (norm - 1)                          # ∂范数/∂(这一格的 r)
            d += np.where(self.look, g * RELAX * np.maximum(rho, 1e-6) ** (RELAX - 1) * v, 0.0)
            q = ((g * root / v).ravel()[:, None] * (s @ self.V)) @ self.S
            self.back[k], _it, _e = P.solver.solve(L.gather @ q.ravel(), self.back[k], tol)
            lam, u = self.back[k][L.ed], P.u[k][L.ed]
            d -= penalty * (1 - core.E_MIN) * inner * np.einsum("ei,ei->e", lam @ P.solver.ke, u).reshape(P.n)
        return size, top, np.where(P.active, d, 0.0), energy, d_energy


class Mma:
    """移动渐近线法（Svanberg 1987）：目标加几个“≤ 0”的限制，变量在 0–1"""

    def __init__(self):
        self.x1 = self.x2 = self.low = self.up = None

    def step(self, x, slope, g, slopes, move):
        if self.x2 is None:
            self.low, self.up = x - 0.5, x + 0.5
        else:
            z = (x - self.x1) * (self.x1 - self.x2)
            w = np.where(z > 0, 1.2, np.where(z < 0, 0.7, 1.0))
            self.low, self.up = np.clip(x - w * (self.x1 - self.low), x - 10, x - 0.01), np.clip(x + w * (self.up - self.x1), x + 0.01, x + 10)
        lo = np.maximum(np.maximum(0, x - move), self.low + 0.1 * (x - self.low))
        hi = np.minimum(np.minimum(1, x + move), self.up - 0.1 * (self.up - x))

        def split(d):
            t = 1e-3 * np.abs(d) + 1e-6
            return (self.up - x) ** 2 * (np.maximum(d, 0) + t), (x - self.low) ** 2 * (np.maximum(-d, 0) + t)
        p0, q0 = split(slope)
        pq = [split(d) for d in slopes]
        rest = [gi - float((p / (self.up - x) + q / (x - self.low)).sum()) for gi, (p, q) in zip(g, pq)]
        lam = np.zeros(len(g))

        def best():
            a = np.sqrt(p0 + sum(v * p for v, (p, _q) in zip(lam, pq)))
            b = np.sqrt(q0 + sum(v * q for v, (_p, q) in zip(lam, pq)))
            return np.clip((a * self.low + b * self.up) / (a + b), lo, hi)

        def over(i):
            y = best()
            return rest[i] + float((pq[i][0] / (self.up - y) + pq[i][1] / (y - self.low)).sum())
        for _ in range(12 if len(g) > 1 else 1):                  # 对偶问题：逐个限制二分
            before = lam.copy()
            for i in range(len(g)):
                lam[i] = 0.0
                if over(i) <= 0:
                    continue
                b = 1.0
                lam[i] = b
                while over(i) > 0 and b < 1e10:
                    b *= 4
                    lam[i] = b
                a = 0.0
                for _k in range(40):
                    lam[i] = (a + b) / 2
                    a, b = (lam[i], b) if over(i) > 0 else (a, lam[i])
                lam[i] = b
            if np.abs(lam - before).max() <= 1e-6 * max(1.0, lam.max()):
                break
        y = best()
        self.x2, self.x1 = self.x1, x.copy()
        return y


def optimize(problem: core.Problem, size, look, ratio: float, nu: float = 0.3, stages=STAGES, softer=SOFTER, watch=None, start=None) -> dict:
    """先照 core 使刚度最大（得到起点和刚度的底线），再固定用料压低最大应力。
    返回 core.optimize 的各项，加 stress（格子上的最大应力）、stress_stiffest（只管刚度时的）、stiffest（那个方案的密度）"""
    P, S = problem, Stress(problem, size, look, nu)
    seen = {}
    old = P._update

    def keep(x, dc, dv, beta, r, move):
        seen[beta] = x
        return old(x, dc, dv, beta, r, move)
    if start is None:
        P._update = keep
        try:
            first = P.optimize(ratio, watch=watch)
        finally:
            del P._update
        x = seen.get(4.0, seen[min(seen, key=lambda b: abs(b - 4))])
    else:
        first, x = start
    x = x.copy()
    worst0 = S.solve(first["rho"], slope=False)[1]
    dm, nd, limit, hist, best = P.design, float(P.active.sum()), softer * first["energy"], [], None
    for k, (beta, steps, move) in enumerate(stages):
        mma = Mma()
        for _ in range(steps):
            rho = P.density(x, beta)
            _norm, top, ds, c, dc = S.solve(rho)
            hist.append(top)
            if watch and watch(first["iterations"] + len(hist), k, len(stages), top, rho) is False:
                raise core.Cancelled("已停止")
            a, b, v = P.to_variable(x, beta, ds, dc, np.full(P.n, 1 / nd))
            scale = max(float(np.abs(a[dm]).mean()), 1e-30)
            used = float(rho[P.active].mean())
            xn = x.copy()
            xn[dm] = mma.step(x[dm], a[dm] / scale, [50 * (used / ratio - 1), 10 * (c / limit - 1)], [50 * v[dm] / ratio, 10 * b[dm] / limit], move)
            x = np.where(dm, P.tie(xn), xn)
            if k == len(stages) - 1:                              # 最后一级里挑应力最低、用料不超的那一步
                rho = P.density(x, beta)
                if float(rho[P.active].mean()) <= ratio * 1.01:
                    now = S.solve(rho, slope=False)
                    if now[3] <= limit * 1.02 and (best is None or now[0] < best[0]):
                        best = (now[0], now[1], rho, now[3])
    if best is None:
        rho = P.density(x, stages[-1][0])
        n = S.solve(rho, slope=False)
        best = (n[0], n[1], rho, n[3])
    rho = best[2]
    total, _dc, each, res = P.energy(rho, 3.0, 1e-5)
    return {**first, "rho": rho, "energy": total, "cases": each, "grey": core.greyness(rho, P.active), "iterations": first["iterations"] + len(hist), "residual": res,
            "ratio": float(rho[P.active].mean()), "stress": best[1], "stress_stiffest": worst0, "stiffest": first["rho"], "energy_stiffest": first["energy"], "history_stress": hist}
