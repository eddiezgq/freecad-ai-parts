"""拓扑优化器：给定用料比使各工况的应变能（加权和）最小。

方法：规则六面体网格、材料惩罚法（SIMP）、密度过滤（按长度）、逐级黑白化（Heaviside 投影）、最优准则法更新；
方程用几何多重网格预条件的共轭梯度解，细网格的矩阵不组装。
先解没有惩罚的问题（中间密度按实际刚度计，得到的应变能是黑白结果的参考下限），再一点点加惩罚、加黑白化：
直接用惩罚 3 起步会停在差得多的局部最优（三维 Michell 悬臂用料比 0.15：差 10 %，改后 0.2 %，细则-F21 第四节）。
"""

from __future__ import annotations

import itertools

import numpy as np
import scipy.fft as sf
import scipy.sparse as sp
import scipy.sparse.linalg as sl

CORNERS = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)])
E_MIN = 1e-6                         # 空格子的相对刚度
SMOOTH = 0.5                         # 阻尼雅可比的系数
# 过渡方案：（惩罚指数, 黑白化强度），每级最多 PER_LEVEL 步
LEVELS = ((1.0, 0), (1.25, 0), (1.5, 0), (1.75, 1), (2.0, 1), (2.25, 2), (2.5, 2), (2.75, 4), (3.0, 4), (3.0, 4), (3.0, 8), (3.0, 16), (3.0, 32))
EXTRA = (3.0, 64)                    # 走完还灰（格子粗、竖直面多，例如单面加工时一刀切到底）就再加一级；本来就够黑白的不动
START = 0.05                         # 头几级除保留区和过渡带外，至少还有这么多料可以布置（占零件）
GREY = 0.05                          # 中间密度指标的上限
PER_LEVEL = 30
MOVE = 0.05


class Cancelled(RuntimeError):
    pass


def hex_stiffness(size=(1.0, 1.0, 1.0), nu=0.3) -> np.ndarray:
    """八节点六面体的刚度（弹性模量 1），2×2×2 高斯积分"""
    D = np.zeros((6, 6))
    D[:3, :3] = nu
    D[range(3), range(3)] = 1 - nu
    D[range(3, 6), range(3, 6)] = (1 - 2 * nu) / 2
    D /= (1 + nu) * (1 - 2 * nu)
    K, g = np.zeros((24, 24)), 0.5 / 3 ** 0.5
    for p in itertools.product((0.5 - g, 0.5 + g), repeat=3):
        B = np.zeros((6, 24))
        for a, c in enumerate(CORNERS):
            f = [p[k] if c[k] else 1 - p[k] for k in range(3)]
            x, y, z = ((1 if c[k] else -1) / size[k] * np.prod([f[j] for j in range(3) if j != k]) for k in range(3))
            B[:, 3 * a:3 * a + 3] = [[x, 0, 0], [0, y, 0], [0, 0, z], [y, x, 0], [0, z, y], [z, 0, x]]
        K += B.T @ D @ B * np.prod(size) / 8
    return K


def node_id(n, i, j, k):
    return (np.asarray(i) * (n[1] + 1) + j) * (n[2] + 1) + k


class _Level:
    def __init__(self, n):
        self.n, self.nodes = n, int(np.prod([v + 1 for v in n]))
        c = np.stack([a.ravel() for a in np.meshgrid(*map(np.arange, n), indexing="ij")], 1)
        en = node_id(n, *(c[:, None, d] + CORNERS[None, :, d] for d in range(3)))
        self.ed = (3 * en[:, :, None] + np.arange(3)).reshape(len(en), 24)
        self.gather = sp.csr_matrix((np.ones(self.ed.size), (self.ed.ravel(), np.arange(self.ed.size))), (3 * self.nodes, self.ed.size))


def _interp(nf, nc):
    """粗格点 → 细格点：三线性插值"""
    def one(m, c):
        r = np.arange(m + 1)
        a, w = r // 2, (r % 2) / 2
        o = w > 0
        return sp.csr_matrix((np.r_[1 - w, w[o]], (np.r_[r, r[o]], np.r_[a, a[o] + 1])), (m + 1, c + 1))
    return sp.kron(sp.kron(sp.kron(one(nf[0], nc[0]), one(nf[1], nc[1])), one(nf[2], nc[2])), sp.identity(3)).tocsr()


def _child_maps():
    """粗单元的 8 个子单元：节点插值的 24×24 小矩阵"""
    out = []
    for o in CORNERS:
        q = (o[None] + CORNERS) / 2
        w = np.array([[np.prod([p[k] if c[k] else 1 - p[k] for k in range(3)]) for c in CORNERS] for p in q])
        out.append(np.kron(w, np.eye(3)))
    return out


def levels_for(n, most=6) -> int:
    """能粗化几层：每个方向都要能被 2 整除，最粗一层每向至少 2 格"""
    k = 1
    while k < most and all(v % 2 ** k == 0 and v // 2 ** k >= 2 for v in n):
        k += 1
    return k


class Solver:
    """K(E) u = f。fixed：自由度是否固定；skew：[(格点编号, 单位方向)]，沿该方向不许动（斜面、圆孔的径向）"""

    def __init__(self, n, size=(1.0, 1.0, 1.0), nu=0.3, fixed=None, skew=()):
        self.ke = hex_stiffness(size, nu)
        self.L, self.P = [_Level(tuple(n))], []
        fixed = np.asarray(fixed, bool)
        self.dirs = None
        if len(skew):
            self.dirs = (np.array([s[0] for s in skew], int), np.array([s[1] for s in skew], float))
        masks = [fixed]
        for _ in range(levels_for(n) - 1):
            c = tuple(v // 2 for v in self.L[-1].n)
            P = _interp(self.L[-1].n, c)
            self.L.append(_Level(c))
            self.P.append(P)
            masks.append(np.asarray(P.T @ masks[-1].astype(float)).ravel() > 0.999)      # 粗格点压着固定的细格点：也固定
        self.free = [~m for m in masks]
        self.maps = [m.astype(np.float32) for m in _child_maps()]
        self.fine = np.stack([m.T @ self.ke @ m for m in _child_maps()])

    def _children(self, lv):
        n, c = self.L[lv].n, self.L[lv + 1].n
        i, j, k = np.meshgrid(*map(np.arange, c), indexing="ij")
        return np.stack([(((2 * i + o[0]) * n[1] + 2 * j + o[1]) * n[2] + 2 * k + o[2]).ravel() for o in CORNERS], 1)

    def set(self, E):
        """每个格子的弹性模量"""
        self.E = np.asarray(E, float).ravel()
        self.K = [None]
        if len(self.L) > 1:
            self.K.append(np.tensordot(self.E[self._children(0)], self.fine, 1).astype(np.float32))
        for lv in range(1, len(self.L) - 1):
            ch = self._children(lv)
            self.K.append(sum(m.T @ self.K[lv][ch[:, a]] @ m for a, m in enumerate(self.maps)))
        self.D = []
        for lv, L in enumerate(self.L):
            d = self.E[:, None] * np.diag(self.ke) if lv == 0 else np.einsum("eii->ei", self.K[lv])
            d = L.gather @ d.ravel()
            self.D.append(np.where(self.free[lv], 1 / d, 0.0))
        L = self.L[-1]
        Ke = self.K[-1] if len(self.L) > 1 else self.E[:, None, None] * self.ke
        A = sp.csc_matrix((np.asarray(Ke, float).ravel(), (np.repeat(L.ed, 24, 1).ravel(), np.tile(L.ed, (1, 24)).ravel())))
        self.keep = np.flatnonzero(self.free[-1])
        self.lu = sl.splu(A[self.keep][:, self.keep].tocsc())

    def _project(self, r):
        if self.dirs is not None:
            nodes, d = self.dirs
            v = r.reshape(-1, 3)
            for _ in range(2):                                  # 同一格点有两个方向时逐个投影，两遍足够（方向互相垂直）
                np.add.at(v, nodes, -d * np.einsum("ij,ij->i", v[nodes], d)[:, None])
        return r

    def apply(self, lv, u):
        ue = u[self.L[lv].ed]
        f = (ue @ self.ke) * self.E[:, None] if lv == 0 else np.einsum("eij,ej->ei", self.K[lv], ue)
        r = self.L[lv].gather @ f.ravel()
        r[~self.free[lv]] = 0
        return self._project(r) if lv == 0 else r

    def _cycle(self, lv, r):
        if lv == len(self.L) - 1:
            u = np.zeros(len(r))
            u[self.keep] = self.lu.solve(r[self.keep])
            return self._project(u) if lv == 0 else u
        w = SMOOTH * self.D[lv]
        fix = self._project if lv == 0 else (lambda v: v)
        u = fix(w * r)
        u += fix(w * (r - self.apply(lv, u)))
        rc = self.P[lv].T @ (r - self.apply(lv, u))
        rc[~self.free[lv + 1]] = 0
        e = self.P[lv] @ self._cycle(lv + 1, rc)
        e[~self.free[lv]] = 0
        u += fix(e)
        for _ in range(2):
            u += fix(w * (r - self.apply(lv, u)))
        return u

    def solve(self, f, x0=None, tol=1e-3, most=400):
        """返回（位移, 迭代次数, 相对残差）"""
        b = self._project(np.where(self.free[0], f, 0.0))
        nb = float(np.linalg.norm(b))
        x = np.zeros(len(b)) if x0 is None else x0.copy()
        if nb == 0:
            return np.zeros(len(b)), 0, 0.0
        r = b - self.apply(0, x)
        z = self._cycle(0, r)
        p, rz, k, e = z.copy(), float(r @ z), 0, float(np.linalg.norm(r)) / nb
        while e > tol and k < most:
            q = self.apply(0, p)
            a = rz / float(p @ q)
            x += a * p
            r -= a * q
            k, e = k + 1, float(np.linalg.norm(r)) / nb
            if e <= tol:
                break
            z = self._cycle(0, r)
            new = float(r @ z)
            p, rz = z + new / rz * p, new
        return x, k, e

    def element_energy(self, u):
        """每个格子的 uᵀ k0 u（模量 1）"""
        ue = u[self.L[0].ed]
        return np.einsum("ei,ei->e", ue @ self.ke, ue)


class Filter:
    """按长度加权平均的密度过滤：权重 max(0, R − 距离)，只在零件内的格子之间"""

    def __init__(self, active, radius, size=(1.0, 1.0, 1.0), beyond=None):
        r = [int(np.ceil(radius / s)) - 1 if radius > s else 0 for s in size]
        g = np.meshgrid(*(np.arange(-k, k + 1) * s for k, s in zip(r, size)), indexing="ij")
        h = np.maximum(0.0, radius - np.sqrt(sum(a * a for a in g)))
        # 快速傅里叶变换做卷积：耗时与过滤长度无关（直接卷积在过滤 6 格时占掉九成时间）
        self.cut = tuple(slice(k, k + n) for k, n in zip(r, active.shape))
        self.full = [sf.next_fast_len(n + 2 * k, real=True) for k, n in zip(r, active.shape)]
        self.kernel = sf.rfftn(h, self.full)
        self.a = active.astype(float)
        self.w = np.maximum(self._conv(self.a), 1e-12)
        if beyond is not None:                                     # 零件外面按空的算的格子（form.Form.beyond）也占权重
            out = beyond(r).astype(float)
            big = [sf.next_fast_len(n + 2 * k, real=True) for k, n in zip(r, out.shape)]
            w = sf.irfftn(sf.rfftn(out, big) * sf.rfftn(h, big), big)
            self.w = self.w + np.maximum(w[tuple(slice(2 * k, 2 * k + n) for k, n in zip(r, active.shape))], 0.0)

    def _conv(self, x):
        return sf.irfftn(sf.rfftn(x, self.full) * self.kernel, self.full)[self.cut]

    def forward(self, x):
        return np.clip(self._conv(x * self.a) / self.w, 0.0, 1.0) * self.a

    def back(self, g):
        return self._conv(g * self.a / self.w) * self.a


def project(t, beta, eta=0.5):
    if not beta:
        return t
    return (np.tanh(beta * eta) + np.tanh(beta * (t - eta))) / (np.tanh(beta * eta) + np.tanh(beta * (1 - eta)))


def project_slope(t, beta, eta=0.5):
    if not beta:
        return np.ones_like(t)
    return beta * (1 - np.tanh(beta * (t - eta)) ** 2) / (np.tanh(beta * eta) + np.tanh(beta * (1 - eta)))


def greyness(rho, where) -> float:
    """中间密度指标：全黑白为 0，全是 0.5 为 1"""
    v = rho[where]
    return float((4 * v * (1 - v)).mean()) if v.size else 0.0


class Problem:
    """n 格数、size 格子边长；active 零件占的格子；keep 必须保留的格子；cases [(权重, 节点力)]"""

    def __init__(self, n, size, active, keep, fixed, cases, radius, nu=0.3, skew=(), form=None):
        self.n, self.active, self.keep = tuple(n), active, keep & active
        self.cases = cases
        self.solver = Solver(n, size, nu, fixed, skew)
        self.filter = Filter(active, radius, size, form.beyond if form and form.access else None)
        self.form = form                                          # 制造约束（form.Form）；没有就不管
        self.design = active & ~self.keep
        self.u = [None] * len(cases)

    def tie(self, a):
        return self.form.tie(a) if self.form else a

    def _reach(self, x):
        t = np.where(self.keep, 1.0, self.filter.forward(x))
        return self.form.shade(t) if self.form else (t, None)

    rim = None                                         # 0–1：削薄时外表面也往里削（贴着外表面的薄皮不许靠“外面还有料”蒙混）；见 stress.rim

    def density(self, x, beta, eta=0.5):
        """eta > 0.5：削薄一圈的形状（太薄的地方会消失）；< 0.5：加胖一圈的（太窄的缝会闭合）"""
        t = self._reach(x)[0]
        r = project(t if eta <= 0.5 or self.rim is None else self.rim * t, beta, eta)
        return np.where(self.keep, 1.0, np.where(self.active, r, 0.0))

    def to_variable(self, x, beta, *slopes, eta=0.5):
        """对密度的导数 → 对设计变量的导数"""
        t, inner = self._reach(x)
        d = (project_slope(t, beta, eta) if eta <= 0.5 or self.rim is None else project_slope(self.rim * t, beta, eta) * self.rim) * self.design
        back = (lambda g: self.form.shade_back(g, inner)) if self.form else (lambda g: g)
        return [self.tie(self.filter.back(back(g * d) * self.design)) for g in slopes]

    def modulus(self, rho, p):
        return np.where(self.active, E_MIN + rho ** p * (1 - E_MIN), E_MIN)

    def energy(self, rho, p, tol=1e-3):
        """（加权应变能之和 Σ w·fᵀu, 对密度的导数, 各工况的 fᵀu, 最大残差）"""
        E = self.modulus(rho, p)
        self.solver.set(E)
        total, slope, each, worst = 0.0, np.zeros(self.n), [], 0.0
        for k, (w, f) in enumerate(self.cases):
            self.u[k], _it, err = self.solver.solve(f, self.u[k], tol)
            ce = self.solver.element_energy(self.u[k]).reshape(self.n)
            c = float((E * ce).sum())
            each.append(c)
            total += w * c
            slope -= w * p * np.where(self.active, rho, 0) ** (p - 1) * (1 - E_MIN) * ce
            worst = max(worst, err)
        return total, np.where(self.active, slope, 0.0), each, worst

    def _update(self, x, dc, dv, beta, ratio, move):
        B = np.sqrt(np.maximum(-dc, 0) / np.maximum(dv, 1e-30))
        lo, hi = np.maximum(0, x - move), np.minimum(1, x + move)
        top = float((x * B).max())
        if top <= 0:
            return x
        a, b = 1e-9 * top, 1e9 * top                              # 除数 s = √λ：越大材料越少
        for _ in range(80):
            s = (a * b) ** 0.5
            xn = np.where(self.design, np.clip(x * B / s, lo, hi), x)
            if self.density(xn, beta)[self.active].mean() > ratio:
                a = s
            else:
                b = s
            if b / a < 1 + 1e-6:
                break
        return np.where(self.design, np.clip(x * B / b, lo, hi), x)

    def optimize(self, ratio, levels=LEVELS, per_level=PER_LEVEL, move=MOVE, watch=None, max_iterations=None):
        """返回 {rho, energy, cases, bound, grey, iterations, history, residual}。bound：没有惩罚时的最小应变能（参考下限）"""
        def even(a):
            return np.where(self.keep, 1.0, np.where(self.active, a, 0.0))

        def used(x, beta):
            return float(self.density(x, beta)[self.active].mean())
        least = used(even(0.0), 16)                               # 保留区，加上它下面刀具够不着、只能留着的料
        if ratio <= least + 1e-9:
            why = "（含它下面刀具够不着的地方）" if self.form and self.form.access else ""
            raise ValueError(f"保留区{why}已占零件的 {least:.0%}，用料比 {ratio:.0%} 做不到")
        # 没有黑白化的头几级，保留区旁边的过渡带也算用料；用料比小时光它就占满了，会从空零件起步、断开着走，参考下限也没有意义。
        # 所以每级的用料至少比“什么都不加”多 START，黑白化以后过渡带变窄，自然收紧到要求的用料
        def aim(beta):
            return max(ratio, min(1.0, used(even(0.0), beta) + START))
        lo, hi = 0.0, 1.0                                         # 从处处相同、用料正好的状态出发
        for _ in range(30):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if used(even(mid), levels[0][1]) < aim(levels[0][1]) else (lo, mid)
        x = even((lo + hi) / 2)
        if max_iterations:                                        # 步数少时每级都少走几步；砍掉后几级就没有黑白化，结果是断的
            per_level = min(per_level, max(2, max_iterations // len(levels)))
        hist, bound, res = [], None, 0.0
        for k, (p, beta) in enumerate((*levels, EXTRA)):
            if k == len(levels) and greyness(self.density(x, levels[-1][1]), self.active) <= GREY:
                break
            share = aim(beta) if k + 1 < len(levels) and beta < levels[-1][1] else ratio
            for _ in range(per_level):
                rho = self.density(x, beta)
                c, dc, _each, res = self.energy(rho, p)
                hist.append(c)
                if watch and watch(len(hist), min(k, len(levels) - 1), len(levels), c, rho) is False:
                    raise Cancelled("已停止")
                xn = self._update(x, *self.to_variable(x, beta, dc, np.ones(self.n)), beta, share, move)
                change, x = float(np.abs(xn - x).max()), xn
                if change < 0.01:
                    break
            if k == 0:
                bound = self.energy(self.density(x, 0), 1.0)[0]
            last = beta
        rho = self.density(x, last)
        total, _dc, each, res = self.energy(rho, 3.0, 1e-5)
        return {"rho": rho, "energy": total, "cases": each, "bound": bound, "grey": greyness(rho, self.active), "iterations": len(hist),
                "history": hist, "residual": res, "ratio": float(rho[self.active].mean())}
