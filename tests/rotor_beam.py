"""转子动力学的参考解：铁木辛柯梁（计转动惯量与陀螺效应）+ 刚性盘 + 弹簧轴承。只给测试用，与 analysis/fea/rotor.py 没有共用代码。
单位 mm、t、N、s；每个节点 4 个自由度 x、y、θx、θy。"""

from __future__ import annotations

import numpy as np
import scipy.linalg as sl

RPM = 30 / np.pi


class Beam:
    def __init__(self, seg, e=206000.0, rho=7.85e-9, nu=0.3, h=5.0, shear=True, fixed0=False):
        """seg = [(z0, z1, 内径, 外径)]；fixed0：z 最小的一端固定"""
        g = e / 2 / (1 + nu)
        z, el = [seg[0][0]], []
        for a, b, di, do in seg:
            n = max(1, int(np.ceil((b - a) / h)))
            for k in range(n):
                z.append(a + (b - a) * (k + 1) / n)
                el.append((di, do))
        self.z, self.fixed0 = np.array(z), fixed0
        n = 4 * len(z)
        self.K, self.M, self.G, self.C = (np.zeros((n, n)) for _ in range(4))
        s4 = np.diag([1.0, -1, 1, -1])                                    # x' = θy，y' = −θx
        for i, (di, do) in enumerate(el):
            l = self.z[i + 1] - self.z[i]
            A, I, m = np.pi / 4 * (do ** 2 - di ** 2), np.pi / 64 * (do ** 4 - di ** 4), di / do
            kap = 6 * (1 + nu) * (1 + m * m) ** 2 / ((7 + 6 * nu) * (1 + m * m) ** 2 + (20 + 12 * nu) * m * m)
            p = 12 * e * I / (g * A * kap * l * l) if shear else 0.0
            k = e * I / ((1 + p) * l ** 3) * np.array(
                [[12, 6 * l, -12, 6 * l], [6 * l, (4 + p) * l * l, -6 * l, (2 - p) * l * l],
                 [-12, -6 * l, 12, -6 * l], [6 * l, (2 - p) * l * l, -6 * l, (4 + p) * l * l]])
            mt, mr = np.zeros((4, 4)), np.zeros((4, 4))
            for t, w in zip(*np.polynomial.legendre.leggauss(4), strict=True):
                x, w, c = (t + 1) / 2, w * l / 2, 1 / (1 + p)
                nw = c * np.array([1 - 3 * x ** 2 + 2 * x ** 3 + p * (1 - x), l * (x - 2 * x ** 2 + x ** 3 + p / 2 * (x - x * x)),
                                   3 * x ** 2 - 2 * x ** 3 + p * x, l * (-x ** 2 + x ** 3 + p / 2 * (x * x - x))])
                nt = c * np.array([6 / l * (x * x - x), 1 - 4 * x + 3 * x * x + p * (1 - x), 6 / l * (x - x * x), 3 * x * x - 2 * x + p * x])
                mt += rho * A * w * np.outer(nw, nw)
                mr += rho * I * w * np.outer(nt, nt)
            a, b = [4 * i, 4 * i + 3, 4 * i + 4, 4 * i + 7], [4 * i + 1, 4 * i + 2, 4 * i + 5, 4 * i + 6]
            self.K[np.ix_(a, a)] += k
            self.K[np.ix_(b, b)] += s4 @ k @ s4
            self.M[np.ix_(a, a)] += mt + mr
            self.M[np.ix_(b, b)] += s4 @ (mt + mr) @ s4
            self.G[np.ix_(b, a)] -= s4 @ (2 * mr)                         # 圆截面：极惯量 = 2 × 直径惯量
            self.G[np.ix_(a, b)] += (2 * mr) @ s4

    def at(self, z):
        return 4 * int(np.argmin(abs(self.z - z)))

    def disc(self, z, m, ip, idd, off=0.0):
        """刚性盘：质量 t、惯量 t·mm²，质心在节点前方 off"""
        n = self.at(z)
        t = np.eye(4)
        t[0, 3], t[1, 2] = off, -off
        j = np.zeros((4, 4))
        j[2, 3], j[3, 2] = ip, -ip
        self.M[n:n + 4, n:n + 4] += t.T @ np.diag([m, m, idd, idd]) @ t
        self.G[n:n + 4, n:n + 4] += t.T @ j @ t
        return self

    def bearing(self, z, k, c=((0, 0), (0, 0))):
        n = self.at(z)
        self.K[n:n + 2, n:n + 2] += np.asarray(k, float)
        self.C[n:n + 2, n:n + 2] += np.asarray(c, float)
        return self

    def mats(self):
        s = 4 if self.fixed0 else 0
        return [a[s:, s:] for a in (self.K, self.M, self.G, self.C)]

    def criticals(self):
        """转/分，从低到高（正、反进动都在内）"""
        k, m, g, _c = self.mats()
        mu = sl.eigh(m - 1j * g, (k + k.T) / 2, eigvals_only=True)
        return np.sort(1 / np.sqrt(mu[mu > 1e-14])) * RPM

    def eigs(self, rpm, n=30):
        k, m, g, c = self.mats()
        _w, p = sl.eigh((k + k.T) / 2, m, subset_by_index=[0, n - 1])
        k, g, c = (p.T @ a @ p for a in (k, g, c))
        lam = np.linalg.eigvals(np.block([[np.zeros((n, n)), np.eye(n)], [-k, -(c + rpm / RPM * g)]]))
        lam = lam[lam.imag > 1]
        return lam[np.argsort(lam.imag)]

    def unstable_from(self, lo, hi):
        """失稳转速：lo 稳定、hi 不稳定，二分"""
        bad = lambda x: (self.eigs(x).real / abs(self.eigs(x))).max() > 1e-7
        assert not bad(lo) and bad(hi)
        for _ in range(40):
            mid = (lo + hi) / 2
            lo, hi = (lo, mid) if bad(mid) else (mid, hi)
        return hi

    def orbit(self, rpm, z, unbalance_t_mm, z_u):
        """z 处轨迹的长半轴（mm）"""
        k, m, g, c = self.K, self.M, self.G, self.C
        assert not self.fixed0
        w, n = rpm / RPM, self.at(z_u)
        f = np.zeros(len(k), complex)
        f[n], f[n + 1] = unbalance_t_mm * w * w, -1j * unbalance_t_mm * w * w
        q = np.linalg.solve(k - w * w * m + 1j * w * (c + w * g), f)
        x, y = q[self.at(z)], q[self.at(z) + 1]
        return (abs(x + 1j * y) + abs(x - 1j * y)) / 2


# Nelson & McVaugh (1976) 的转子；参考临界转速取自 ANSYS 验证手册 VM247（表里标成“直径”的其实是半径）
NELSON = [(0, 0, 5.1), (12.7, 0, 10.2), (50.8, 0, 7.6), (76.2, 0, 20.3), (88.9, 0, 20.3), (101.6, 0, 33.0), (106.7, 15.2, 33.0),
          (114.3, 17.8, 25.4), (127.0, 0, 25.4), (134.6, 0, 12.7), (165.1, 0, 12.7), (190.5, 0, 15.2), (228.6, 0, 15.2),
          (266.7, 0, 12.7), (287.0, 0, 12.7), (304.8, 0, 38.1), (315.0, 0, 20.3), (345.4, 15.2, 20.3)]
NELSON_SEG = [(a, NELSON[i + 1][0] if i + 1 < len(NELSON) else 355.0, 2 * di, 2 * do) for i, (a, di, do) in enumerate(NELSON)]
NELSON_E, NELSON_RHO = 207800.0, 7.806e-9
NELSON_BEARINGS, NELSON_K = (165.1, 287.0), 43780.0
NELSON_DISC = {"z": 88.9, "m": 1.401e-3, "ip": 2.0, "idd": 1.36}
NELSON_CRITICALS = [15470, 17159, 46612, 49983, 64752, 96547]
