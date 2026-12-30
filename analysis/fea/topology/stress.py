"""用料固定、让最大应力最小（细则-F23，ADR-0366）。

最大值不能求导，用 p 范数代替：把所有格子、所有工况的相当应力合成一个光滑的数。每个工况多解一次方程（伴随法）得到导数。
格子上的应力只用来找形状：边缘是台阶，数有误差，达没达标看变回实体后的有限元。
"""

from __future__ import annotations

import numpy as np

from analysis.fea.topology import core

NORM = 12.0                                            # p 范数的次数：越大越像最大值，也越难收敛
RELAX = 0.5                                            # 半密度格子的应力乘 ρ^0.5：不然材料越少应力越大，永远去不干净
#        黑白化, 步数, 每步最多改多少。停在 11：再往上，格子边缘台阶处的应力乱跳，把形状带坏（细则-F23 施工记录）；剩下的灰边由变成实体那一步收尾
STAGES = ((4.0, 25, 0.03), (5.6, 12, 0.03), (8.0, 15, 0.03), (11.0, 15, 0.02))
THIN = 0.65                                            # 强度、刚度按削薄一圈的形状算（投影门槛 0.65）：太薄的皮削没了就不出力，优化不会留它。
#        用料按加胖一圈的算（门槛 1 − 0.65）：太窄的缝加胖后闭合、省不了料，优化也不会留它；不然变成实体时被填实，用料对不上
SOFTER_PLAIN = 1.4                                     # 只按正常形状算时，最多比刚度最大的软多少倍
SOFTER = 10.0                                          # 削薄后的形状最多比削薄前刚度最大的方案软这么多倍（削薄本身的影响已折算）。放得很宽，只防断开：
#        1.4 时它一直顶着，用料守不住；不设就塌成一堆断料（细则-F23，12-30）。做不到要的用料时，返回的 ratio 比要的大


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


def rim(active, size, radius, width, along=None):
    """滤波球落在零件里的那一份：外表面处约一半，里面是 1。原零件自己就不到 width 厚的地方给 1（削了就没了）；
    沿 along 等截面的，两个端面不削"""
    from scipy.ndimage import binary_dilation
    from scipy.signal import fftconvolve

    from analysis.fea.topology.solid import _rolls

    k = [int(np.ceil(radius / s)) for s in size]
    g = np.meshgrid(*[s * np.arange(-n, n + 1) for s, n in zip(size, k)], indexing="ij")
    w = np.maximum(0, radius - np.sqrt(sum(v * v for v in g)))
    a = active.astype(float)
    for ax, n in enumerate(k):
        a = np.pad(a, [(n, n) if i == ax else (0, 0) for i in range(3)], mode="edge" if ax == along else "constant")
    c = np.clip(fftconvolve(a, w / w.sum(), mode="valid"), 0, 1)
    pad = [(1, 1)] * 3
    if along is not None:
        thick = np.repeat(_rolls(np.pad(active.any(along, keepdims=True).repeat(9, along), pad), width, size)[tuple(slice(1, -1) for _ in range(3))].any(along, keepdims=True), active.shape[along], along)
    else:
        thick = _rolls(np.pad(active, pad), width, size)[1:-1, 1:-1, 1:-1]
    # 棱角处球滚不到，不等于原零件薄：往外让出一圈
    return np.where(binary_dilation(thick, iterations=max(1, round(0.45 * width / min(size)))) & active, c, 1.0)


def optimize(problem: core.Problem, size, look, ratio: float, nu: float = 0.3, stages=STAGES, softer=None, watch=None, start=None, thin=THIN) -> dict:
    """先照 core 使刚度最大（得到起点和刚度的底线），再固定用料压低最大应力。thin：0.5 就是只按正常形状算（等截面的用这个，
    薄不薄由草图和核查管）；大于 0.5 时正常形状、削薄一圈的形状的应力一起压：前者管原零件内角这种真实的应力集中，后者管薄皮。
    返回 core.optimize 的各项，加 stress（格子上的最大应力）、stress_stiffest（只管刚度时的）、stiffest（那个方案的密度）"""
    P, S = problem, Stress(problem, size, look, nu)
    seen, slim_too = {}, thin > 0.5
    softer = softer or (SOFTER if slim_too else SOFTER_PLAIN)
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
    dm, nd, hist, best = P.design, float(P.active.sum()), [], None
    limit = softer * first["energy"]
    if slim_too:                                                  # 刚度的底线按削薄后的形状算：整块零件削一圈会软多少，先折算掉
        whole = P.active.astype(float)
        limit *= P.energy(P.density(whole, stages[-1][0], thin), 3.0)[0] / P.energy(whole, 3.0)[0]
    slim, plain = Stress(problem, size, look, nu), P.u
    lean = [None] * len(P.cases)                                  # 两种形状的位移各存各的，接着上一步的解

    def both(x, beta, slope=True):
        """（目标, 正常形状的最大应力, 目标对变量的导数, 限刚度用的应变能, 它对变量的导数, 正常形状的密度）"""
        rho = P.density(x, beta)
        P.u = plain
        n, top, d, c, dc = S.solve(rho, slope=slope)
        g, gc = P.to_variable(x, beta, d, dc) if slope else (None, None)
        if not slim_too:
            return n, top, g, c, gc, rho
        P.u = lean
        try:
            m, _t, d, c, dc = slim.solve(P.density(x, beta, thin), slope=slope)
        finally:
            P.u = plain
        if slope:
            a, gc = P.to_variable(x, beta, d, dc, eta=thin)
            g = g / n + a / m                                     # 两个应力按比例一起降：log 之和
        return float(np.log(n) + np.log(m)), top, g, c, gc, rho
    for k, (beta, steps, move) in enumerate(stages):
        mma = Mma()
        for step in range(steps):
            _goal, top, a, c, b, rho = both(x, beta)
            hist.append(top)
            if watch and watch(first["iterations"] + len(hist), k, len(stages), top, rho) is False:
                raise core.Cancelled("已停止")
            v, = P.to_variable(x, beta, np.full(P.n, 1 / nd), eta=1 - thin)
            scale = max(float(np.abs(a[dm]).mean()), 1e-30)
            used, fat = float(rho[P.active].mean()), float(P.density(x, beta, 1 - thin)[P.active].mean())
            if step % 5 == 0:                                     # 限的是正常形状的用料：加胖形状的限额按两者之比折算，隔几步更新一次
                room = ratio * fat / used
            xn = x.copy()
            xn[dm] = mma.step(x[dm], a[dm] / scale, [50 * (fat / room - 1), 10 * (c / limit - 1)], [50 * v[dm] / room, 10 * b[dm] / limit], move)
            x = np.where(dm, P.tie(xn), xn)
            if k == len(stages) - 1:                              # 最后一级里挑应力最低、用料不超的那一步
                rho = P.density(x, beta)
                if float(rho[P.active].mean()) <= ratio * 1.01:
                    now = both(x, beta, slope=False)
                    if now[3] <= limit * 1.02 and (best is None or now[0] < best[0]):
                        best = (now[0], now[1], rho)
    if best is None:
        now = both(x, stages[-1][0], slope=False)
        best = (now[0], now[1], now[5])
    rho = best[2]
    total, _dc, each, res = P.energy(rho, 3.0, 1e-5)
    return {**first, "rho": rho, "energy": total, "cases": each, "grey": core.greyness(rho, P.active), "iterations": first["iterations"] + len(hist), "residual": res,
            "ratio": float(rho[P.active].mean()), "stress": best[1], "stress_stiffest": worst0, "stiffest": first["rho"], "energy_stiffest": first["energy"], "history_stress": hist}
