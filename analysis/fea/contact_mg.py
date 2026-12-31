"""接触快解法的线性部分（细则-F24）：二次四面体刚度组装一次；预条件是三层网格——二次单元 → 角点 → 按刚体模态聚合的小网格，
只有最底层直接分解。纯计算，不联网、不调用 LLM、不启动求解器。

矩阵按 3×3 块存。支承按“每个节点放开哪些方向”的投影矩阵处理（圆柱面、斜对称面的局部方向也一样）。
"""

from __future__ import annotations

import numpy as np

try:
    import numba as _nb

    AVAILABLE = True
except ImportError:                               # pragma: no cover — 没装 numba 就不用快解法，照旧走 CalculiX
    AVAILABLE = False

EDGE = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))          # 边中点 4～9 各在哪两个角点之间（CalculiX 次序）
_G, _H = 0.5854101966249685, 0.1381966011250105
GAUSS = np.array([[_G, _H, _H, _H], [_H, _G, _H, _H], [_H, _H, _G, _H], [_H, _H, _H, _G]])


def _slopes(L):
    """10 节点四面体形函数对四个体积坐标的导数"""
    d = np.zeros((10, 4))
    for i in range(4):
        d[i, i] = 4 * L[i] - 1
    for k, (a, b) in enumerate(EDGE):
        d[4 + k, a], d[4 + k, b] = 4 * L[b], 4 * L[a]
    return d


SLOPES = np.array([_slopes(L) for L in GAUSS])
TO_CORNER = np.zeros((10, 4))                     # 二次节点 ← 角点（边中点取两端平均）
TO_CORNER[:4] = np.eye(4)
for _k, (_a, _b) in enumerate(EDGE):
    TO_CORNER[4 + _k, [_a, _b]] = 0.5


def _jit(**kw):
    def wrap(f):
        if not AVAILABLE:                         # pragma: no cover
            return f
        try:
            return _nb.njit(cache=True, **kw)(f)
        except RuntimeError:                      # 安装包里只有字节码时 numba 找不到放缓存的地方（同 mbd/dae/fast.py）
            return _nb.njit(cache=False, **kw)(f)
    return wrap


_range = _nb.prange if AVAILABLE else range


@_jit(fastmath=True)
def _grads(X, dN):
    J = np.zeros((3, 3))
    for i in range(10):
        for a in range(3):
            for b in range(3):
                J[a, b] += X[i, a] * (dN[i, b + 1] - dN[i, 0])
    c00 = J[1, 1] * J[2, 2] - J[1, 2] * J[2, 1]
    c01 = J[1, 2] * J[2, 0] - J[1, 0] * J[2, 2]
    c02 = J[1, 0] * J[2, 1] - J[1, 1] * J[2, 0]
    det = J[0, 0] * c00 + J[0, 1] * c01 + J[0, 2] * c02
    Ji = np.empty((3, 3))
    Ji[0, 0], Ji[1, 0], Ji[2, 0] = c00 / det, c01 / det, c02 / det
    Ji[0, 1] = (J[0, 2] * J[2, 1] - J[0, 1] * J[2, 2]) / det
    Ji[0, 2] = (J[0, 1] * J[1, 2] - J[0, 2] * J[1, 1]) / det
    Ji[1, 1] = (J[0, 0] * J[2, 2] - J[0, 2] * J[2, 0]) / det
    Ji[1, 2] = (J[0, 2] * J[1, 0] - J[0, 0] * J[1, 2]) / det
    Ji[2, 1] = (J[0, 1] * J[2, 0] - J[0, 0] * J[2, 1]) / det
    Ji[2, 2] = (J[0, 0] * J[1, 1] - J[0, 1] * J[1, 0]) / det
    G = np.zeros((10, 3))
    for i in range(10):
        for a in range(3):
            for b in range(3):
                G[i, a] += (dN[i, b + 1] - dN[i, 0]) * Ji[b, a]
    return G, det


@_jit()
def _pattern(T, n):
    """每个节点和哪些节点同单元（行指针、列号，列号递增）"""
    cnt = np.zeros(n + 1, np.int64)
    for e in range(len(T)):
        for i in range(10):
            cnt[T[e, i] + 1] += 1
    for i in range(n):
        cnt[i + 1] += cnt[i]
    inc = np.empty(cnt[-1], np.int64)
    p = cnt[:-1].copy()
    for e in range(len(T)):
        for i in range(10):
            inc[p[T[e, i]]] = e
            p[T[e, i]] += 1
    mark = np.full(n, -1, np.int64)
    ptr = np.zeros(n + 1, np.int64)
    for i in range(n):
        c = 0
        for q in range(cnt[i], cnt[i + 1]):
            for j in T[inc[q]]:
                if mark[j] != i:
                    mark[j] = i
                    c += 1
        ptr[i + 1] = ptr[i] + c
    col = np.empty(ptr[-1], np.int32)
    mark[:] = -1
    for i in range(n):
        c = ptr[i]
        for q in range(cnt[i], cnt[i + 1]):
            for j in T[inc[q]]:
                if mark[j] != i:
                    mark[j] = i
                    col[c] = j
                    c += 1
        col[ptr[i]:c] = np.sort(col[ptr[i]:c])
    return ptr, col


@_jit(fastmath=True)
def _assemble(T, X, lame, dN, ptr, col, val, small, Pe):
    """单元刚度加进 val；small：同一个单元在四个角点上的粗网格刚度"""
    ke = np.zeros((10, 10, 3, 3))
    for e in range(len(T)):
        la, mu = lame[e]
        ke[:] = 0
        for q in range(4):
            G, det = _grads(X[T[e]], dN[q])
            w = det / 24
            for i in range(10):
                for j in range(10):
                    d = (G[i, 0] * G[j, 0] + G[i, 1] * G[j, 1] + G[i, 2] * G[j, 2]) * mu * w
                    for a in range(3):
                        for b in range(3):
                            ke[i, j, a, b] += w * (la * G[i, a] * G[j, b] + mu * G[i, b] * G[j, a])
                        ke[i, j, a, a] += d
        for i in range(10):
            r = T[e, i]
            for j in range(10):
                val[ptr[r] + np.searchsorted(col[ptr[r]:ptr[r + 1]], T[e, j])] += ke[i, j]
        for a in range(4):
            for b in range(4):
                for i in range(10):
                    if Pe[i, a] == 0:
                        continue
                    for j in range(10):
                        if Pe[j, b] != 0:
                            small[e, a, b] += Pe[i, a] * Pe[j, b] * ke[i, j]


@_jit(parallel=True, fastmath=True)
def _times(ptr, col, val, x, y):
    for i in _range(len(ptr) - 1):
        a = b = c = 0.0
        for s in range(ptr[i], ptr[i + 1]):
            j = 3 * col[s]
            v = val[s]
            a += v[0, 0] * x[j] + v[0, 1] * x[j + 1] + v[0, 2] * x[j + 2]
            b += v[1, 0] * x[j] + v[1, 1] * x[j + 1] + v[1, 2] * x[j + 2]
            c += v[2, 0] * x[j] + v[2, 1] * x[j + 1] + v[2, 2] * x[j + 2]
        y[3 * i], y[3 * i + 1], y[3 * i + 2] = a, b, c


@_jit()
def _stress(T, X, U, lame, dN):
    """每个单元四个积分点的应力（xx yy zz xy yz zx，和 CalculiX 结果文件同序）"""
    out = np.zeros((len(T), 4, 6))
    for e in range(len(T)):
        la, mu = lame[e]
        for q in range(4):
            G, _d = _grads(X[T[e]], dN[q])
            H = np.zeros((3, 3))
            for i in range(10):
                for a in range(3):
                    for b in range(3):
                        H[a, b] += U[T[e, i], a] * G[i, b]
            t = la * (H[0, 0] + H[1, 1] + H[2, 2])
            for a in range(3):
                out[e, q, a] = t + 2 * mu * H[a, a]
            out[e, q, 3] = mu * (H[0, 1] + H[1, 0])
            out[e, q, 4] = mu * (H[1, 2] + H[2, 1])
            out[e, q, 5] = mu * (H[0, 2] + H[2, 0])
    return out


@_jit()
def _group(ptr, col, free):
    """贪心聚合：先取邻居都还没归组的节点当中心，剩下的并进相邻的组"""
    n = len(free)
    g = np.full(n, -1, np.int64)
    k = 0
    for i in range(n):
        if g[i] >= 0 or not free[i]:
            continue
        ok = True
        for j in col[ptr[i]:ptr[i + 1]]:
            if g[j] >= 0:
                ok = False
                break
        if ok:
            for j in col[ptr[i]:ptr[i + 1]]:
                if free[j]:
                    g[j] = k
            g[i] = k
            k += 1
    out = g.copy()
    for i in range(n):
        if g[i] < 0 and free[i]:
            for j in col[ptr[i]:ptr[i + 1]]:
                if g[j] >= 0:
                    out[i] = g[j]
                    break
    for i in range(n):
        if out[i] < 0 and free[i]:
            out[i] = k
            k += 1
    return out, k


def blocks_times(M, r):
    """逐节点 3×3 块乘"""
    return np.einsum("iab,ib->ia", M, r.reshape(-1, 3)).ravel()


def chebyshev(A, J, top, b, x, low, k=3):
    """切比雪夫光滑：只压高频误差（特征值在 top/low 到 top 之间）"""
    th, de = top * (1 + 1 / low) / 2, top * (1 - 1 / low) / 2
    sg = th / de
    rh = 1 / sg
    d = J(b if x is None else b - A(x)) / th
    x = d.copy() if x is None else x + d
    for _ in range(k - 1):
        r2 = 1 / (2 * sg - rh)
        d = r2 * rh * d + 2 * r2 / de * J(b - A(x))
        rh = r2
        x = x + d
    return x


def top_eigenvalue(f, n, seed=0, k=14):
    x = np.random.default_rng(seed).random(n)
    for _ in range(k):
        x = f(x / np.linalg.norm(x))
    return 1.1 * float(np.linalg.norm(x))


class Corner:
    """角点网格上的两层：块雅可比—切比雪夫光滑 + 刚体模态聚合的小网格直接解"""

    def __init__(self, X, graph, Q):
        import scipy.sparse as sp
        n = len(X)
        g, k = _group(graph.indptr, graph.indices, np.trace(Q, axis1=1, axis2=2) > 1e-9)
        on = g >= 0
        cnt = np.maximum(np.bincount(g[on], minlength=k), 1)
        c = np.stack([np.bincount(g[on], X[on, a], k) / cnt for a in range(3)], 1)
        r = np.zeros((n, 3))
        r[on] = X[on] - c[g[on]]
        r /= float(np.ptp(X, axis=0).max()) / n ** (1 / 3)
        B = np.zeros((n, 3, 6))
        B[:, 0, 0] = B[:, 1, 1] = B[:, 2, 2] = 1
        B[:, 0, 4], B[:, 0, 5] = r[:, 2], -r[:, 1]
        B[:, 1, 3], B[:, 1, 5] = -r[:, 2], r[:, 0]
        B[:, 2, 3], B[:, 2, 4] = r[:, 1], -r[:, 0]
        B = Q @ B
        G = np.zeros((k, 6, 6))
        np.add.at(G, g[on], np.einsum("iab,iac->ibc", B[on], B[on]))
        w, V = np.linalg.eigh(G)
        s = np.where(w > 1e-8 * np.maximum(w[:, -1:], 1e-300), 1 / np.sqrt(np.maximum(w, 1e-300)), 0)
        i = np.nonzero(on)[0]
        B = np.einsum("iab,ibc->iac", B[i], (V * s[:, None, :])[g[i]])
        rr = np.broadcast_to((3 * i[:, None] + np.arange(3))[:, :, None], B.shape)
        cc = np.broadcast_to((6 * g[i][:, None] + np.arange(6))[:, None, :], B.shape)
        self.T = sp.coo_matrix((B.ravel(), (rr.ravel(), cc.ravel())), (3 * n, 6 * k)).tocsr()

    def setup(self, A, W=None, kw=None):
        """A：角点网格矩阵；W、kw：连接单元（少数几列，不并进 A，免得填满）"""
        import scipy.sparse as sp
        import scipy.sparse.linalg as sl
        n = A.shape[0] // 3
        bs = A.tobsr((3, 3))
        d = np.zeros((n, 3, 3))
        row = np.repeat(np.arange(n), np.diff(bs.indptr))
        m = row == bs.indices
        d[row[m]] = bs.data[m]
        self.iD = np.linalg.inv(d)
        ID = sp.bsr_matrix((self.iD, np.arange(n), np.arange(n + 1)), A.shape).tocsr()
        self.A = A
        self.W, self.kw = (W, kw) if W is not None and W.shape[1] else (None, None)
        self.top = top_eigenvalue(lambda x: ID @ self._times(x), 3 * n, 1)
        self.P = (self.T - (4 / 3 / self.top) * (ID @ (A @ self.T))).tocsr()
        self.R = self.P.T.tocsr()
        C = self.R @ (A @ self.P)
        if self.W is not None:
            w = (self.R @ W).tocsr()
            C = C + w @ sp.diags(kw) @ w.T
        dg = C.diagonal()
        C = C + sp.diags(np.where(dg <= 1e-12 * dg.max(), 1.0, 0.0))
        self.f = sl.splu(C.tocsc(), permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0, options={"SymmetricMode": True})

    def _times(self, x):
        y = self.A @ x
        return y if self.W is None else y + self.W @ (self.kw * (self.W.T @ x))

    def _cycle(self, b):
        def J(r):
            return blocks_times(self.iD, r)
        x = chebyshev(self._times, J, self.top, b, None, 10)
        x = x + self.P @ self.f.solve(self.R @ (b - self._times(x)))
        return chebyshev(self._times, J, self.top, b, x, 10)

    def solve(self, b):
        x = self._cycle(b)
        return x + self._cycle(b - self._times(x))


class Stiffness:
    """整个模型的弹性刚度与它的角点网格版本（只组装一次）。T：10 节点四面体（CalculiX 次序），E_nu：每个单元的弹性模量、泊松比；
    Q：每个节点放开方向的投影（3×3）；ground：每个节点的接地弹簧刚度（三个方向相同）"""

    def __init__(self, X, T, E_nu, Q, ground):
        import scipy.sparse as sp
        self.X, self.T, self.Q, self.ground = X, T, Q, ground
        self.n = n = len(X)
        E, nu = E_nu.T
        self.lame = np.column_stack([E * nu / ((1 + nu) * (1 - 2 * nu)), E / (2 * (1 + nu))])
        self.ptr, self.col = _pattern(T, n)
        self.val = np.zeros((self.ptr[-1], 3, 3))
        small = np.zeros((len(T), 4, 4, 3, 3))
        _assemble(T, X, self.lame, SLOPES, self.ptr, self.col, self.val, small, TO_CORNER)
        row = np.repeat(np.arange(n), np.diff(self.ptr))
        self.diag = self.val[row == self.col] + ground[:, None, None] * np.eye(3)
        self.corner = np.unique(T[:, :4])
        self.at = np.full(n, -1)                  # 节点 → 角点网格里的号
        self.at[self.corner] = np.arange(len(self.corner))
        nc = len(self.corner)
        tc = self.at[T[:, :4]]
        r = np.broadcast_to(3 * tc[:, :, None, None, None] + np.arange(3)[:, None], small.shape)
        c = np.broadcast_to(3 * tc[:, None, :, None, None] + np.arange(3), small.shape)
        self.Ac = sp.coo_matrix((small.ravel(), (r.ravel(), c.ravel())), (3 * nc, 3 * nc)).tocsr() \
            + sp.diags(np.repeat(ground[self.corner], 3))
        del small
        ends = np.column_stack([self.at, self.at])
        for k, (a, b) in enumerate(EDGE):
            ends[T[:, 4 + k], 0], ends[T[:, 4 + k], 1] = tc[:, a], tc[:, b]
        P = sp.coo_matrix((np.full(2 * n, 0.5), (np.repeat(np.arange(n), 2), ends.ravel())), (n, nc)).tocsr()
        self.P = sp.kron(P, sp.eye(3)).tocsr()
        self.PT = self.P.T.tocsr()
        Qc = Q[self.corner]
        i = np.arange(nc)
        self.Qc = sp.bsr_matrix((Qc, i, np.arange(nc + 1)), (3 * nc, 3 * nc)).tocsr()
        self.held = sp.bsr_matrix((np.eye(3) - Qc, i, np.arange(nc + 1)), (3 * nc, 3 * nc)).tocsr()
        graph = sp.coo_matrix((np.ones(16 * len(T)), (np.repeat(tc, 4, 1).ravel(), np.tile(tc, (1, 4)).ravel())), (nc, nc)).tocsr()
        self.low = Corner(X[self.corner], graph, Qc)

    def times(self, x):
        """弹性刚度乘位移（不含接地弹簧）"""
        y = np.empty_like(x)
        _times(self.ptr, self.col, self.val, x, y)
        return y

    def free(self, x):
        return blocks_times(self.Q, x)

    def stress(self, u):
        """节点应力：积分点外推到角点、边中点取两端平均、各单元取平均（与 CalculiX 的做法相同）"""
        g = _stress(self.T, self.X, u.reshape(-1, 3), self.lame, SLOPES)
        co = np.einsum("ij,ejk->eik", np.linalg.inv(GAUSS), g)
        al = np.concatenate([co] + [(co[:, [a]] + co[:, [b]]) / 2 for a, b in EDGE], 1)
        i = self.T.ravel()
        S = np.stack([np.bincount(i, al[:, :, k].ravel(), self.n) for k in range(6)], 1)
        return S / np.bincount(i, minlength=self.n)[:, None]
