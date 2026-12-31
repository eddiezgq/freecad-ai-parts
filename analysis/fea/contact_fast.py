"""接触快解法（细则-F24，ADR-0375）：线弹性、小变形的零件，整体刚度只组装一次，只在接触面上迭代。
纯计算：不联网、不调用 LLM、不启动求解器。

- 接触条件与 CalculiX 那条路相同：罚刚度（压力 = kn × 穿透）、库仑摩擦（粘着刚度 kt，切向力到 μp 就滑）。
  接触按积分点算：从面每个三角形细分成 4 份、共 28 点，沿从面外法线投到主面上。
- 每次迭代更新各点的开 / 粘 / 滑，解一次线性方程（灵活 GMRES，预条件见 contact_mg）；摩擦让矩阵不对称，所以不用共轭梯度。
- **分步**：各点记住滑到了哪里，下一步从那里接着算。一步收不拢就把这一步的载荷分成 2、4、8 份。
- 绑定：同样的积分点，三个方向都用很硬的弹簧拉住。
- 弹簧、轴承、关节、螺栓：按 links.py 的刚体运动算子加几列；螺栓先按预紧力拧紧，再锁住。

不适用就抛 NotSuitable（相对滑动超过一个单元等），收不拢抛 NoConvergence——都不给结果，由调用方改走 CalculiX 或报给人。
"""

from __future__ import annotations

import hashlib
import threading
import time

import numpy as np

from analysis.fea import contact_mg as MG

AVAILABLE = MG.AVAILABLE
TOL = 1e-6                # 残差 / 载荷（或反力）
MOST = 30                 # 一次加载最多迭代几次
SPLITS = (1, 2, 4, 8)     # 收不拢时把这一步分成几份
TIE = 100.0               # 绑定的刚度 = TIE × E / h
SOFT_LOCK = 3e-4          # 连接锁住的方向，预条件里先按这么软算（× 罚刚度），差的那部分精确补上
FACING = -0.2             # 两面外法线点积小于它才算“面对面”
_BUSY = threading.Lock()  # 并行循环不能从两个线程同时进
_kept: dict = {}          # 上一个模型与它算过的各步（分步加载逐步要结果时不重算）


class NotSuitable(RuntimeError):
    """这个模型不满足快解法的假定"""


class NoConvergence(RuntimeError):
    """没收敛，不给结果"""


# ------------------------------------------------------------------ 三角形上的形函数与积分点

def _tri6(L):
    a, b, c = L.T
    return np.stack([a * (2 * a - 1), b * (2 * b - 1), c * (2 * c - 1), 4 * a * b, 4 * b * c, 4 * c * a], 1)


def _tri6_slopes(L):
    """对后两个面积坐标的导数（第一个 = 1 − 另两个）"""
    a, b, c = L.T
    z = 0 * a
    return np.stack([np.stack([1 - 4 * a, 4 * b - 1, z, 4 * (a - b), 4 * c, -4 * c], 1),
                     np.stack([1 - 4 * a, z, 4 * c - 1, -4 * b, 4 * b, 4 * (a - c)], 1)], 2)


def _points():
    """每个三角形分成 4 个小三角形，各 7 点（5 次精度）→ 面积坐标、权重（和为 1）"""
    a1, b1, w1 = 0.059715871789770, 0.470142064105115, 0.132394152788506
    a2, b2, w2 = 0.797426985353087, 0.101286507323456, 0.125939180544827
    g = np.array([[1 / 3] * 3] + [[a if i == k else b for i in range(3)] for a, b in ((a1, b1), (a2, b2)) for k in range(3)])
    w = np.array([0.225] + [w1] * 3 + [w2] * 3)
    c = np.eye(3)
    m = (c + np.roll(c, -1, 0)) / 2                       # 三边中点 01、12、20
    small = [np.array(t) for t in ((c[0], m[0], m[2]), (m[0], c[1], m[1]), (m[2], m[1], c[2]), (m[0], m[1], m[2]))]
    return np.concatenate([g @ t for t in small]), np.tile(w / 4, 4)


PTS, WTS = _points()
_FIT = np.linalg.pinv(PTS)                                # 一个面上各点的值 → 线性拟合后的三个角点值


def _opposite(tris, T):
    """每个表面三角形所在四面体的第四个角点（定外法线用）"""
    f = np.array([[0, 1, 2], [0, 1, 3], [1, 2, 3], [0, 2, 3]])
    c = T[:, :4]
    key = np.sort(np.concatenate([c[:, x] for x in f]), 1)
    opp = np.concatenate([c[:, 3], c[:, 2], c[:, 0], c[:, 1]])
    n = int(T.max()) + 1
    code = (key[:, 0] * n + key[:, 1]) * n + key[:, 2]
    s = np.argsort(code)
    want = np.sort(tris[:, :3], 1)
    want = (want[:, 0] * n + want[:, 1]) * n + want[:, 2]
    i = s[np.minimum(np.searchsorted(code, want, sorter=s), len(s) - 1)]
    if (code[i] != want).any():
        raise NotSuitable("接触面上的三角形不在四面体网格里")
    return opp[i]


def _outward(X, tri, opp):
    n = np.cross(X[tri[:, 1]] - X[tri[:, 0]], X[tri[:, 2]] - X[tri[:, 0]])
    n /= np.linalg.norm(n, axis=1)[:, None]
    return n * np.sign(np.einsum("ia,ia->i", n, X[tri[:, 0]] - X[opp]))[:, None]


def _pair(X, T, S, M, reach, deep):
    """从面 S 上的积分点沿外法线投到主面 M：间隙（正 = 开着）、两侧的形函数。
    只认面对面的；间隙超过 reach、压入超过 deep 的不算对上"""
    from scipy.spatial import cKDTree
    nf, k = len(S), len(WTS)
    so, mn = _opposite(S, T), _outward(X, M, _opposite(M, T))
    L, w, fi = np.tile(PTS, (nf, 1)), np.tile(WTS, nf), np.repeat(np.arange(nf), k)
    N, Xs = _tri6(L), X[S[fi]]
    x = np.einsum("gi,gia->ga", N, Xs)
    t = np.einsum("gia,gik->gak", Xs, _tri6_slopes(L))
    n = np.cross(t[:, :, 0], t[:, :, 1])
    J = np.linalg.norm(n, axis=1)
    n /= J[:, None]
    n *= np.sign(np.einsum("ga,ga->g", n, x - X[so[fi]]))[:, None]
    many = min(24, len(M))
    cand = cKDTree(X[M[:, :3]].mean(1)).query(x, k=many)[1].reshape(len(x), many)
    best, at, Lm = np.full(len(x), np.inf), np.zeros(len(x), int), np.zeros((len(x), 3))
    for j in range(many):
        f = cand[:, j]
        Xm, b, s = X[M[f]], np.full((len(x), 2), 1 / 3), np.zeros(len(x))
        for _ in range(5):                                # 射线与二次曲面求交
            Lb = np.column_stack([1 - b.sum(1), b])
            r = np.einsum("gi,gia->ga", _tri6(Lb), Xm) - x - s[:, None] * n
            A = np.concatenate([np.einsum("gia,gik->gak", Xm, _tri6_slopes(Lb)), -n[:, :, None]], 2)
            ok = np.abs(np.linalg.det(A)) > 1e-14
            d = np.zeros((len(x), 3))
            d[ok] = np.linalg.solve(A[ok], -r[ok][:, :, None])[:, :, 0]
            b = np.clip(b + d[:, :2], -3, 4)
            s += d[:, 2]
        Lb = np.column_stack([1 - b.sum(1), b])
        ok = (Lb.min(1) > -1e-3) & (s < reach) & (s > -deep) & (np.abs(s) < np.abs(best)) & (np.einsum("ga,ga->g", n, mn[f]) < FACING)
        best[ok], at[ok], Lm[ok] = s[ok], f[ok], Lb[ok]
    ok = np.isfinite(best)
    return {"nodes": np.concatenate([S[fi], M[at]], 1)[ok], "N": np.concatenate([N, -_tri6(Lm)], 1)[ok],
            "cn": np.concatenate([S[fi][:, :3], M[at][:, :3]], 1)[ok], "L": np.concatenate([L, -Lm], 1)[ok],
            "n": n[ok], "w": (w * J / 2)[ok], "g0": best[ok], "face": fi[ok], "pt": np.tile(np.arange(k), nf)[ok]}, float((w * J / 2).sum())


class Model:
    """一个装配：刚度、支承、接触点、连接单元。Bs、conns、links 是 solve._solve_bodies_once 里的数据"""

    def __init__(self, Bs, conns, links, travel=0.0):
        import scipy.sparse as sp
        ids = np.unique(np.concatenate([B["tets"].ravel() for B in Bs]))
        self.ids = ids
        self.idx = {int(n): i for i, n in enumerate(ids)}
        self.n = n = len(ids)
        P = {}
        for B in Bs:
            P.update(B["P"])
        self.X = X = np.array([P[int(i)] for i in ids], float)
        T = np.searchsorted(ids, np.concatenate([B["tets"][:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]] for B in Bs]))
        E_nu = np.concatenate([np.tile([B["mat"]["elastic_modulus_mpa"], B["mat"]["poisson_ratio"]], (len(B["tets"]), 1)) for B in Bs])
        Q = np.tile(np.eye(3), (n, 1, 1))
        Q, self.fixed = self._supports(Bs, Q)
        ground = np.zeros(n)
        for B in Bs:
            for m, k in B["springs"]:
                ground[self.idx[int(m)]] += k
        self.K = MG.Stiffness(X, T, E_nu.astype(float), Q, ground)
        self.ground = np.repeat(ground, 3)
        self._contacts(Bs, conns, T, travel)
        self._links(links, sp)
        self.log = lambda _m: None
        self.stop = lambda: None

    # ---------- 支承

    def _supports(self, Bs, Q):
        def hold(node, axes):
            i = self.idx.get(int(node))
            if i is None:
                return
            for a in axes:                                # 已经限住的方向先扣掉，两个支承共用一个节点也对
                a = Q[i] @ np.asarray(a, float)
                m = float(np.linalg.norm(a))
                if m > 1e-9:
                    Q[i] -= np.outer(a, a) / m ** 2
        I = np.eye(3)
        for B in Bs:
            for m in B["fixed"]:
                hold(m, I)
            for nodes, vals in B["dsp"]:
                for m in nodes:
                    hold(m, [I[d - 1] for d in vals])
            for nodes, o, d, dofs in B["cyl"]:
                o, d = np.asarray(o, float), np.asarray(d, float) / np.linalg.norm(d)
                for m in nodes:
                    r = np.asarray(B["P"][int(m)], float) - o
                    r = r - (r @ d) * d
                    if np.linalg.norm(r) < 1e-9:
                        raise NotSuitable("圆柱面支承有节点落在轴线上")
                    r /= np.linalg.norm(r)
                    ax = (r, np.cross(d, r), d)
                    hold(m, [ax[k - 1] for k in dofs])
            for nodes, a, b, dofs in B["rect"]:
                a = np.asarray(a, float) / np.linalg.norm(a)
                c = np.cross(a, np.asarray(b, float))
                c /= np.linalg.norm(c)
                ax = (a, np.cross(c, a), c)
                for m in nodes:
                    hold(m, [ax[k - 1] for k in dofs])
        return Q, np.einsum("iaa->i", Q) < 3 - 1e-9

    def prescribed(self, dsp):
        """强制位移 → 每个自由度的给定值"""
        u = np.zeros((self.n, 3))
        for nodes, vals in dsp:
            for m in nodes:
                for d, v in vals.items():
                    u[self.idx[int(m)], d - 1] = v
        return u.ravel()

    def nodal(self, forces):
        f = np.zeros((self.n, 3))
        for m, v in forces.items():
            f[self.idx[int(m)]] += np.asarray(v, float)
        return f.ravel()

    # ---------- 接触点

    def _contacts(self, Bs, conns, T, travel):
        X, parts, self.pairs = self.X, [], []
        for c in conns:
            S, M = (np.searchsorted(self.ids, np.concatenate([Bs[c[s + "_body"]]["conn"][f] for f in c[s + "_faces"]])) for s in ("a", "b"))
            h = float(np.linalg.norm(X[S[:, 0]] - X[S[:, 1]], axis=1).mean())
            tie = c["type"] == "bonded"
            hm = float(np.linalg.norm(X[M[:, 0]] - X[M[:, 1]], axis=1).mean())
            if tie and hm < h:                            # 与 CalculiX 那条路一样：从面取网格细的一侧
                S, M, h, hm = M, S, hm, h
            reach = c["tolerance_mm"] if tie else 5 * h + travel
            q, area = _pair(X, T, S, M, reach, reach if tie else max(h, 2 * float((c.get("initial") or {}).get("max_penetration_mm") or 0)))
            if tie and not len(q["w"]):
                raise NotSuitable("绑定的两面没有贴着的地方")
            e = max(Bs[c[s + "_body"]]["mat"]["elastic_modulus_mpa"] for s in ("a", "b"))
            m = len(q["w"])
            kn = TIE * e / min(h, hm) if tie else c["penalty"]
            q.update(kn=np.full(m, kn), kt=np.full(m, kn if tie else c.get("stick_slope") or 0.0), mu=np.full(m, 0.0 if tie else c["mu"]),
                     tie=np.full(m, tie), pair=np.full(m, len(self.pairs)))
            if tie:
                q["g0"] = np.zeros(m)
            self.pairs.append({"tie": tie, "S": S, "h": h, "area": area, "mu": 0.0 if tie else c["mu"], "id": c.get("id")})
            parts.append(q)
        self.c = {k: np.concatenate([q[k] for q in parts]) for k in parts[0]}

    # ---------- 连接单元

    def _links(self, links, sp):
        rows, cols, vals, k, lock, self.axial, self.preload = [], [], [], [], [], [], []
        self.links = links
        for L in links:
            i = np.array([self.idx[int(m)] for m in L["nodes"]])
            dof = (3 * i[:, None] + np.arange(3)).ravel()
            for j, kk in enumerate(L["k"]):
                if not kk:
                    continue
                if L.get("adj") and j == 2:
                    self.axial.append(len(k))
                    self.preload.append(float(L["bolt"]["preload_n"]))
                g = np.asarray(L["G"][j])
                rows.append(dof)
                cols.append(np.full(len(dof), len(k)))
                vals.append(g)
                lock.append(SOFT_LOCK * (L["kpen"] if j < 3 else L["kpen"] * L["rho2"]))
                k.append(float(kk))
        m = len(k)
        self.kw = np.array(k)
        self.soft = np.minimum(self.kw, np.array(lock)) if m else self.kw
        self.W = sp.coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), (3 * self.n, m)).tocsr() \
            if m else sp.csr_matrix((3 * self.n, 0))
        q = self.K.Q
        QB = sp.bsr_matrix((q, np.arange(self.n), np.arange(self.n + 1)), (3 * self.n, 3 * self.n)).tocsr()
        self.QW = (QB @ self.W).tocsr()
        self.CW = (self.K.PT @ self.QW).tocsr()

    # ---------- 接触的力与切线

    def _rel(self, u):
        return np.einsum("gi,gia->ga", self.c["N"], u.reshape(-1, 3)[self.c["nodes"]])

    def _spread(self, q):
        """各点单位面积的力 → 节点力（从面取正号）"""
        v = self.c["N"][:, :, None] * (q * self.c["w"][:, None])[:, None, :]
        i = self.c["nodes"].ravel()
        return np.stack([np.bincount(i, v[:, :, a].ravel(), self.n) for a in range(3)], 1).ravel()

    def _law(self, u, slip, first=False):
        c = self.c
        r, n = self._rel(u), c["n"]
        rn = np.einsum("ga,ga->g", r, n)
        pen = rn - c["g0"]
        tie = c["tie"]
        on = pen > 0
        p = np.where(on & ~tie, c["kn"] * pen, 0.0)
        ut = r - rn[:, None] * n
        nn = np.einsum("ga,gb->gab", n, n)
        across = np.eye(3) - nn
        trial = c["kt"][:, None] * (ut - slip)
        m = np.linalg.norm(trial, axis=1)
        rough = (c["mu"] > 0) & ~tie
        slide = on & rough & (m > c["mu"] * p)
        stick = on & rough & ~slide
        D = c["kn"][:, None, None] * nn * (on & ~tie)[:, None, None]
        tau = np.zeros_like(r)
        tau[stick] = trial[stick]
        D[stick] += c["kt"][stick][:, None, None] * across[stick]
        if slide.any():
            t = trial[slide] / m[slide][:, None]
            lim = (c["mu"] * p)[slide]
            tau[slide] = lim[:, None] * t
            D[slide] += (c["mu"] * c["kn"])[slide][:, None, None] * np.einsum("ga,gb->gab", t, n[slide]) \
                + (lim * c["kt"][slide] / m[slide])[:, None, None] * (across[slide] - np.einsum("ga,gb->gab", t, t))
        if first and not (on & ~tie).any():               # 还没有哪里压着：先当贴着的地方都粘住，零件才不会被推跑
            near = ~tie & (c["g0"] <= 1e-6 * np.maximum(np.abs(c["g0"]).max(), 1e-9) + 1e-9)
            D[near] = c["kn"][near][:, None, None] * nn[near] + c["kt"][near][:, None, None] * across[near]
        q = p[:, None] * n + tau
        q[tie] = c["kn"][tie][:, None] * r[tie]
        D[tie] = c["kn"][tie][:, None, None] * np.eye(3)
        return {"q": q, "D": D, "p": p, "tau": tau, "on": on & ~tie, "slide": slide, "pen": pen, "ut": ut}

    # ---------- 线性方程

    def _A0(self, x):
        return self.K.free(self.K.times(x) + self.ground * x + self._spread(np.einsum("gab,gb->ga", self.D, self._rel(x))))

    def _A1(self, x):
        y = self._A0(x)
        return y + self.QW @ (self.k1 * (self.QW.T @ x)) if len(self.kw) else y

    def _A(self, x):
        y = self._A0(x)
        return y + self.QW @ (self.kn_ * (self.QW.T @ x)) if len(self.kw) else y

    def _factor(self, D, kw):
        """接触切线变了：更新各层。kw：连接单元各列现在的刚度（拧紧时螺栓轴向为 0）"""
        import scipy.sparse as sp
        self.D, self.kn_ = D, kw
        self.k1 = np.minimum(kw, self.soft)
        c, K = self.c, self.K
        S = (D + D.transpose(0, 2, 1)) / 2
        b = K.diag.copy()
        np.add.at(b, c["nodes"].ravel(), np.einsum("gi,gab->giab", c["N"] ** 2 * c["w"][:, None], S).reshape(-1, 3, 3))
        self.iD = np.linalg.inv(K.Q @ b @ K.Q + np.eye(3) - K.Q)
        v = np.einsum("gi,gj,gab->giajb", c["L"] * c["w"][:, None], c["L"], S)
        i = 3 * K.at[c["cn"]][:, :, None] + np.arange(3)
        r, q = np.broadcast_to(i[:, :, :, None, None], v.shape), np.broadcast_to(i[:, None, None, :, :], v.shape)
        M = K.Ac + sp.coo_matrix((v.ravel(), (r.ravel(), q.ravel())), K.Ac.shape).tocsr()
        K.low.setup((K.Qc @ M @ K.Qc + K.held).tocsr(), self.CW, self.k1)
        self.top = MG.top_eigenvalue(lambda x: self._J(self._A1(K.free(x))), 3 * self.n)
        extra = np.nonzero(kw - self.k1 > 1e-12 * np.maximum(kw, 1e-300))[0]
        self.fix = None
        if len(extra):                                    # 锁住的方向特别硬：差的那部分按低秩公式精确补上
            W = self.QW[:, extra]
            Z = np.column_stack([self._mg(np.asarray(W[:, j].todense()).ravel()) for j in range(len(extra))])
            self.fix = W, Z, np.linalg.inv(np.diag(1 / (kw - self.k1)[extra]) + W.T @ Z)

    def _J(self, r):
        return MG.blocks_times(self.iD, r)

    def _mg(self, r):
        K = self.K
        x = MG.chebyshev(self._A1, self._J, self.top, r, None, 8)
        x = x + K.free(K.P @ (K.Qc @ K.low.solve(K.Qc @ (K.PT @ (r - self._A1(x))))))
        return MG.chebyshev(self._A1, self._J, self.top, r, x, 8)

    def _M(self, r):
        x = self._mg(r)
        if self.fix:
            W, Z, S = self.fix
            x = x - Z @ (S @ (W.T @ x))
        return x

    def _krylov(self, b, tol, most=100):
        be = float(np.linalg.norm(b))
        V, Z = [b / be], []
        H, e = np.zeros((most + 1, most)), np.zeros(most + 1)
        e[0] = be
        for j in range(most):
            self.stop()
            z = self._M(V[j])
            w = self._A(z)
            Z.append(z)
            for _ in range(2):
                for i in range(j + 1):
                    h = float(V[i] @ w)
                    H[i, j] += h
                    w -= h * V[i]
            H[j + 1, j] = np.linalg.norm(w)
            y = np.linalg.lstsq(H[:j + 2, :j + 1], e[:j + 2], rcond=None)[0]
            left = float(np.linalg.norm(e[:j + 2] - H[:j + 2, :j + 1] @ y))
            if left < tol * be or H[j + 1, j] < 1e-14 * be:
                break
            V.append(w / H[j + 1, j])
        return sum(a * z for a, z in zip(y, Z)), left / be

    # ---------- 一次加载

    def _load(self, st, f, ub, tight):
        """从状态 st 加到外载 f、强制位移 ub。tight：正在拧螺栓（轴向按预紧力拉，不挂弹簧）。收不拢返回 None"""
        K, kw, off = self.K, self.kw.copy(), np.zeros(len(self.kw))
        if self.axial:
            if tight:
                kw[self.axial] = 0.0
                f = f - self.W[:, self.axial] @ np.array(self.preload)
            else:
                off[self.axial] = st["adj"]
        u = K.free(st["u"]) + ub
        size = float(np.abs(K.diag[:, 0, 0]).max())

        def inner(v, law):
            y = K.times(v) + self.ground * v + self._spread(law["q"])
            return y + self.W @ (kw * (self.W.T @ v - off)) if len(kw) else y
        for it in range(MOST):
            self.stop()
            law = self._law(u, st["slip"], first=it == 0)
            fi = inner(u, law)
            r = K.free(f - fi)
            R = float(np.linalg.norm(r))
            ref = max(np.linalg.norm(f), np.linalg.norm(fi - K.free(fi)), 1e-7 * size * np.linalg.norm(u), 1e-300)
            self.iterations += 1
            self.log(it, R / ref)
            if R <= TOL * ref or (it == 0 and self._untouched(st, f, ub, law)):
                return {**self._advance(st, u, law, tight), "law": law, "f_int": fi, "f": f}
            if not np.isfinite(R):
                return None
            self._factor(law["D"], kw)
            du, _left = self._krylov(r, 1e-4 if it == 0 else max(1e-8, min(1e-3, 0.1 * R / ref)))
            a = 1.0
            for _ in range(5):                            # 走一整步反而更不平衡：缩短
                v = u + a * du
                R2 = float(np.linalg.norm(K.free(f - inner(v, self._law(v, st["slip"])))))
                if R2 < R or it == 0:
                    break
                a /= 2
            u = u + a * du
        return None

    def _untouched(self, st, f, ub, law) -> bool:
        """什么都没加、也没动过（分步加载里“还没有外载”的一步）：接触面上只剩坐标舍入出来的力，它没有可比的载荷，相对残差永远是 1。
        真有初始过盈时接触力远大于舍入，照常求解"""
        if f.any() or ub.any() or st["u"].any():
            return False
        return float(np.abs(law["q"]).max(initial=0.0)) <= 1e-9 * float(self.c["kn"].max(initial=0.0))      # = 压进去不到 1e-9 mm

    def _advance(self, st, u, law, tight):
        kt = np.maximum(self.c["kt"], 1e-300)[:, None]
        slip = np.where(law["on"][:, None], law["ut"] - law["tau"] / kt, law["ut"])      # 开着的点：再碰上时从新位置算起
        adj = st["adj"]
        if tight and self.axial:
            adj = self.W[:, self.axial].T @ u - np.array(self.preload) / self.kw[self.axial]      # 拉力 = k ×（相对位移 − 调节量）
        return {"u": u, "slip": slip, "adj": adj}

    def start(self):
        return {"u": np.zeros(3 * self.n), "slip": np.zeros((len(self.c["w"]), 3)), "adj": np.zeros(len(self.axial)),
                "f": np.zeros(3 * self.n), "ub": np.zeros(3 * self.n)}

    def advance(self, st, f, ub, tight=False):
        """加到 (f, ub)；一次收不拢就分份加"""
        for parts in SPLITS:
            s = st
            for k in range(1, parts + 1):
                t = k / parts
                out = self._load(s, st["f"] + t * (f - st["f"]), st["ub"] + t * (ub - st["ub"]), tight)
                if out is None:
                    break
                s = out
            else:
                return {**s, "f": f, "ub": ub, "parts": parts}
        raise NoConvergence(f"接触状态来回跳，分成 {SPLITS[-1]} 份加载也没收敛")

    # ---------- 结果

    def result(self, st):
        """→ 与 CalculiX 结果文件同样的几块：DISP、STRESS、FORC、CONTACT（节点号 → 数值），以及各接触对的精确统计"""
        u, law, c = st["u"].reshape(-1, 3), st["law"], self.c
        ids = [int(i) for i in self.ids]
        inside = (self.K.times(st["u"]) + self.ground * st["u"] + self._spread(law["q"])).reshape(-1, 3)
        blocks = {"DISP": dict(zip(ids, u.tolist())), "STRESS": dict(zip(ids, self.K.stress(st["u"]).tolist())),
                  "FORC": dict(zip(ids, inside.tolist())), "CONTACT": {}}
        slipped = np.linalg.norm(law["ut"], axis=1)
        pairs, val, cnt = [], np.zeros((self.n, 6)), np.zeros(self.n)
        for k, pr in enumerate(self.pairs):
            if pr["tie"]:
                pairs.append(None)
                continue
            i = c["pair"] == k
            w, on, sl = c["w"][i], law["on"][i], law["slide"][i]
            area = pr["area"]
            shut = float(w[on].sum())
            slid = float(w[sl].sum())
            most = float(slipped[i][on].max()) if on.any() else 0.0
            if most > pr["h"]:
                raise NotSuitable(f"接触对 {pr['id']} 相对滑动 {most:.3g} mm，超过一个单元（{pr['h']:.3g} mm）")
            out = {"normal_force_n": round(float((law["p"][i] * w).sum()), 4), "open_fraction": round(1 - shut / area, 4),
                   "max_penetration_mm": round(float(max(law["pen"][i].max(initial=0.0), 0.0)), 7), "max_slip_mm": round(most, 6)}
            out.update({"stick_fraction": round((shut - slid) / area, 4), "slide_fraction": round(slid / area, 4)} if pr["mu"] > 0
                       else {"closed_fraction": round(shut / area, 4)})
            pairs.append(out)
            # 面上各点线性拟合到角点（不超出这个面上实际出现的范围），边中点取平均，各面再平均
            nf = len(pr["S"])
            full = np.zeros((nf, len(WTS), 5))
            axes = self._axes(c["n"][i])
            data = np.column_stack([np.where(on, -law["pen"][i], 0), *(np.where(on, np.einsum("ga,ga->g", v, a), 0) for v, a in
                                    ((law["ut"][i], axes[0]), (law["ut"][i], axes[1]))), *(np.einsum("ga,ga->g", law["tau"][i], a) for a in axes)])
            full[c["face"][i], c["pt"][i]] = data
            pres = np.zeros((nf, len(WTS)))
            pres[c["face"][i], c["pt"][i]] = law["p"][i]
            full = np.concatenate([full[:, :, :3], pres[:, :, None], full[:, :, 3:]], 2)
            co = np.einsum("cp,fpv->fcv", _FIT, full)
            co = np.clip(co, full.min(1)[:, None], full.max(1)[:, None])
            al = np.concatenate([co, (co + np.roll(co, -1, 1)) / 2], 1)
            np.add.at(val, pr["S"].ravel(), al.reshape(-1, 6))
            np.add.at(cnt, pr["S"].ravel(), 1)
        for j in np.nonzero(cnt)[0]:
            blocks["CONTACT"][ids[j]] = (val[j] / cnt[j]).tolist()
        aux = {}
        for L in self.links:
            i = np.array([self.idx[int(m)] for m in L["nodes"]])
            rel = L["G"] @ u[i].ravel()
            aux[L["dt"]], aux[L["dr"]] = rel[:3].tolist(), rel[3:].tolist()
        for L, a in zip([L for L in self.links if L.get("adj")], st["adj"]):
            aux[L["adj"]] = [float(a), 0.0, 0.0]
        return {"blocks": blocks, "aux": aux, "pairs": pairs, "iterations": self.iterations, "parts": st.get("parts", 1),
                "mesh": (ids, self.X, self.K.T)}

    @staticmethod
    def _axes(n):
        t = np.where(np.abs(n[:, [0]]) < 0.9, np.array([[1.0, 0, 0]]), np.array([[0, 1.0, 0]]))
        a = np.cross(n, t)
        a /= np.linalg.norm(a, axis=1)[:, None]
        return a, np.cross(n, a)


def _digest(*arrays) -> str:
    h = hashlib.sha256()
    for a in arrays:
        h.update(np.ascontiguousarray(a).tobytes() if isinstance(a, np.ndarray) else repr(a).encode())
    return h.hexdigest()


def solve(Bs, conns, links, stages, travel=0.0, progress=None, stop=None) -> dict:
    """stages：[(节点力 {节点: 力}, 强制位移 [(节点集合, {自由度: 值})])]，按顺序加载；返回最后一步的结果。
    travel：各步里最大的强制位移（开着的两面最远隔多少还要找）。螺栓在第一步之前先拧好（外载、强制位移为 0），再锁住。同一个模型接着要后面几步时从算过的地方接着走"""
    t0 = time.time()
    key = _digest(*(B["tets"] for B in Bs), *(B["xyz"] for B in Bs), [(sorted(B["fixed"]), [(sorted(n), sorted(v)) for n, v in B["dsp"]],
                  [(sorted(n), list(o), list(d), x) for n, o, d, x in B["cyl"] + B["rect"]], sorted(B["springs"]),
                  B["mat"]["elastic_modulus_mpa"], B["mat"]["poisson_ratio"]) for B in Bs],
                  [(c["type"], c["a_body"], list(c["a_faces"]), c["b_body"], list(c["b_faces"]), c.get("mu"), c.get("penalty"), c.get("stick_slope")) for c in conns],
                  [(L["nodes"], L["k"], (L.get("bolt") or {}).get("preload_n")) for L in links], *(L["G"] for L in links), travel)
    with _BUSY:
        m = _kept.get(key)
        if m is None:
            _kept.clear()
            m = Model(Bs, conns, links, travel)
            m.done = []                                   # [(这一步的载荷摘要, 状态)]
        m.log = (lambda it, r: progress(it, r)) if progress else (lambda _i, _r: None)
        m.stop = stop or (lambda: None)
        m.iterations = 0
        try:
            loads = [(m.nodal(f), m.prescribed(d)) for f, d in stages]
            names = [_digest(f, u) for f, u in loads]
            k = 0
            while k < min(len(m.done), len(names)) and m.done[k][0] == names[k]:
                k += 1
            m.done = m.done[:k]
            if k:
                st = m.done[-1][1]
            else:
                st = m.start()
                if m.axial:
                    st = m.advance(st, st["f"], st["ub"], tight=True)
            for (f, u), nm in zip(loads[k:], names[k:]):
                st = m.advance(st, f, u)
                m.done.append((nm, st))
            out = m.result(st)
        finally:
            m.log, m.stop = (lambda _i, _r: None), (lambda: None)
        _kept[key] = m
    out["seconds"] = time.time() - t0
    return out


def write_frd(path, model_ids, X, T, blocks) -> None:
    """写成 CalculiX 结果文件的格式（.frd），给 FreeCAD 原生后处理读"""
    heads = {"DISP": (["D1", "D2", "D3"], 2), "STRESS": (["SXX", "SYY", "SZZ", "SXY", "SYZ", "SZX"], 4), "FORC": (["F1", "F2", "F3"], 2)}
    kinds = {"DISP": [(1, 0), (2, 0), (3, 0)], "FORC": [(1, 0), (2, 0), (3, 0)], "STRESS": [(1, 1), (2, 2), (3, 3), (1, 2), (2, 3), (3, 1)]}
    n = len(model_ids)
    with open(path, "w", encoding="ascii") as w:
        w.write("    1C\n    1UWenQuest CAE\n    1UPGM               WenQuest contact solver\n")
        w.write(f"    2C{'':18}{n:12d}{'':37}1\n")
        w.writelines(f" -1{i:10d}{x:12.5E}{y:12.5E}{z:12.5E}\n" for i, (x, y, z) in zip(model_ids, X))
        w.write(f" -3\n    3C{'':18}{len(T):12d}{'':37}1\n")
        w.writelines(f" -1{e:10d}    6    0    1\n -2" + "".join(f"{model_ids[j]:10d}" for j in t) + "\n" for e, t in enumerate(T, 1))
        w.write(" -3\n")
        for k, name in enumerate(("DISP", "STRESS", "FORC"), 1):
            cols, kind = heads[name]
            total = kind == 2
            w.write(f"    1PSTEP{k:26d}{1:12d}{1:12d}\n  100CL  101 1.000000000{n:12d}{'':21}0{1:5d}{'':11}1\n")
            w.write(f" -4  {name:<8}{len(cols) + total:5d}    1\n")
            w.writelines(f" -5  {c:<8}{1:5d}{kind:5d}{a:5d}{b:5d}\n" for c, (a, b) in zip(cols, kinds[name]))
            if total:
                w.write(" -5  ALL         1    2    0    0    1ALL\n")
            b = blocks[name]
            w.writelines(f" -1{i:10d}" + "".join(f"{v:12.5E}" for v in b[i]) + "\n" for i in model_ids)
            w.write(" -3\n")
        w.write(" 9999\n")
