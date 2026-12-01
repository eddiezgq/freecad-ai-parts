"""盘形凸轮：运动规律、轮廓、压力角、曲率半径、跳动转速、点表精度（ADR-0147；问渠 CAD 0.6 细则第 4 项；
《多体动力学》书第 23 章线索第 35、39 条）。纯函数，国际单位、弧度。

对心直动滚子从动件。凸轮转角 θ 时从动件升程 s(θ)，一圈分四段：升程、远停、回程、近停。
s′、s″ 是对凸轮转角的导数；凸轮匀速 ω 时从动件加速度 = ω² s″。
"""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

LAWS = ("cycloidal", "modified_trapezoid", "polynomial_345", "harmonic")
G = 9.81


@lru_cache(maxsize=1)
def _mt_table(n: int = 20001):
    """改进梯形（无量纲）：加速度在 1/8、3/8、5/8、7/8 处分段（正弦—常值—余弦—常值—余弦），积分两次并归一到 s(1) = 1"""
    x = np.linspace(0.0, 1.0, n)
    a = np.where(x < 1 / 8, np.sin(4 * np.pi * x),
                 np.where(x < 3 / 8, 1.0, np.where(x < 5 / 8, np.cos(4 * np.pi * (x - 3 / 8)),
                                                   np.where(x < 7 / 8, -1.0, -np.cos(4 * np.pi * (x - 7 / 8))))))
    dx = x[1] - x[0]
    v = np.concatenate([[0.0], np.cumsum((a[1:] + a[:-1]) / 2) * dx])
    s = np.concatenate([[0.0], np.cumsum((v[1:] + v[:-1]) / 2) * dx])
    k = 1.0 / s[-1]
    return x, s * k, v * k, a * k


def unit_law(law: str, x: float) -> tuple[float, float, float]:
    """无量纲升程 f(x)、f′、f″（x ∈ [0, 1]，f(0) = 0，f(1) = 1）"""
    if law == "cycloidal":
        return (x - math.sin(2 * math.pi * x) / (2 * math.pi), 1 - math.cos(2 * math.pi * x), 2 * math.pi * math.sin(2 * math.pi * x))
    if law == "polynomial_345":
        return (10 * x ** 3 - 15 * x ** 4 + 6 * x ** 5, 30 * x ** 2 - 60 * x ** 3 + 30 * x ** 4, 60 * x - 180 * x ** 2 + 120 * x ** 3)
    if law == "harmonic":
        return ((1 - math.cos(math.pi * x)) / 2, math.pi / 2 * math.sin(math.pi * x), math.pi ** 2 / 2 * math.cos(math.pi * x))
    if law == "modified_trapezoid":
        xs, s, v, a = _mt_table()
        return float(np.interp(x, xs, s)), float(np.interp(x, xs, v)), float(np.interp(x, xs, a))
    raise ValueError(f"不认识的运动规律：{law}（可选 {'、'.join(LAWS)}）")


class Cam:
    """lift_m 升程；segments_deg = (升程、远停、回程、近停)，加起来 360；base_radius_m 实际轮廓基圆半径；roller_radius_m 滚子半径"""

    def __init__(self, law: str, base_radius_m: float, roller_radius_m: float, lift_m: float, segments_deg):
        if law not in LAWS:
            raise ValueError(f"不认识的运动规律：{law}（可选 {'、'.join(LAWS)}）")
        seg = [float(x) for x in segments_deg]
        if len(seg) != 4 or any(x < 0 for x in seg) or abs(sum(seg) - 360.0) > 1e-6 or seg[0] <= 0 or seg[2] <= 0:
            raise ValueError("segments_deg 要四段（升程、远停、回程、近停），升程、回程大于 0，加起来 360°")
        self.law, self.Rb, self.r, self.h = law, float(base_radius_m), float(roller_radius_m), float(lift_m)
        self.b = [math.radians(x) for x in seg]

    @property
    def R0(self):
        """理论基圆半径（滚子中心最低时到转轴的距离）"""
        return self.Rb + self.r

    def motion(self, th: float) -> tuple[float, float, float]:
        """s、s′、s″（对凸轮转角）"""
        b1, b2, b3, _ = self.b
        th = th % (2 * math.pi)
        if th < b1:
            f, f1, f2 = unit_law(self.law, th / b1)
            return self.h * f, self.h * f1 / b1, self.h * f2 / b1 ** 2
        if th < b1 + b2:
            return self.h, 0.0, 0.0
        if th < b1 + b2 + b3:
            f, f1, f2 = unit_law(self.law, (th - b1 - b2) / b3)
            return self.h * (1 - f), -self.h * f1 / b3, -self.h * f2 / b3 ** 2
        return 0.0, 0.0, 0.0

    def pressure_angle(self, th: float) -> float:
        s, s1, _ = self.motion(th)
        return math.atan2(abs(s1), self.R0 + s)

    def pitch_curvature_radius(self, th: float) -> float:
        """理论轮廓（滚子中心轨迹，极坐标 ρ = R0 + s）的曲率半径；实际轮廓的 = 它 − 滚子半径（凸处）"""
        s, s1, s2 = self.motion(th)
        rho = self.R0 + s
        den = rho * rho + 2 * s1 * s1 - rho * s2
        return math.inf if abs(den) < 1e-300 else float((rho * rho + s1 * s1) ** 1.5 / den)

    def summary(self, n: int = 7201) -> dict:
        ths = np.linspace(0, 2 * math.pi, n, endpoint=False)
        pa = [self.pressure_angle(t) for t in ths]
        rc = [self.pitch_curvature_radius(t) for t in ths]
        k = int(np.argmax(pa))
        convex = [x for x in rc if x > 0]
        m = int(np.argmin(convex)) if convex else None
        return {"pressure_angle_max_deg": math.degrees(pa[k]), "pressure_angle_at_deg": math.degrees(ths[k]),
                "pitch_radius_min_m": float(min(convex)) if convex else math.inf,
                "undercut": bool(convex and min(convex) <= self.r),
                "pitch_radius_min_at_deg": math.degrees(ths[[i for i, x in enumerate(rc) if x > 0][m]]) if convex else None}

    def jump_speed(self, mass_kg: float, spring_n_per_m: float = 0.0, preload_n: float = 0.0,
                   gravity_axial_m_s2: float = 0.0, n: int = 72001) -> float:
        """从动件保持接触的最高凸轮角速度（rad/s）：接触力 N = m ω² s″ + k s + F₀ + m g ≥ 0。
        gravity_axial_m_s2：重力沿从动件向凸轮方向的分量（从动件在凸轮上方时为 g）。处处 s″ ≥ 0 或恢复力处处够时返回 inf"""
        best = math.inf
        for t in np.linspace(0, 2 * math.pi, n, endpoint=False):
            s, _, s2 = self.motion(t)
            if s2 < 0:
                hold = spring_n_per_m * s + preload_n + mass_kg * gravity_axial_m_s2
                if hold <= 0:
                    return 0.0
                best = min(best, hold / (mass_kg * -s2))
        return math.sqrt(best)

    def profile(self, n: int = 1440, turn: str = "ccw") -> np.ndarray:
        """实际轮廓点（凸轮坐标系，m）：理论轮廓向内偏一个滚子半径。凸轮逆时针（ccw）转 θ 时，从动件对着凸轮上极角 −θ 处"""
        sg = -1.0 if turn == "ccw" else 1.0
        out = []
        for t in np.linspace(0, 2 * math.pi, n, endpoint=False):
            s, s1, _ = self.motion(t)
            rho = self.R0 + s
            e = np.array([math.cos(sg * t), math.sin(sg * t)])
            ep = sg * np.array([-math.sin(sg * t), math.cos(sg * t)])
            P, P1 = rho * e, s1 * e + rho * ep
            nrm = np.array([P1[1], -P1[0]]) / np.linalg.norm(P1)
            if nrm @ P < 0:
                nrm = -nrm
            out.append(P - self.r * nrm)
        return np.array(out)


def spline_accuracy(points_m, roller_radius_m: float, rel_target: float = 0.01) -> dict:
    """点表轮廓（闭合、绕转轴一圈）给对心直动滚子从动件时的加速度误差估计（线索第 35 条）。

    轮廓用弧长参数的周期三次样条；向外偏一个滚子半径得滚子中心轨迹，按极角取半径 ρ(φ)，从动件 s″ 就是 ρ 对转角的二阶导。
    样条的 s″ 误差 ~ 1/N²：隔一个点取一半点再算一次，误差(N/2) ≈ 4·误差(N)，所以 误差(N) ≈ max|s″_half − s″_full| / 3。
    返回 {n, accel_error_rel（相对 max|s″|）, points_needed（误差到 rel_target 以内要的点数）}"""
    from scipy.interpolate import CubicSpline

    P = np.asarray(points_m, float)
    n = len(P)
    grid = np.linspace(-math.pi, math.pi, 4096, endpoint=False)

    def s2(Q):
        Qc = np.vstack([Q, Q[:1]])
        u = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(Qc, axis=0), axis=1))])
        sp = CubicSpline(u / u[-1], Qc, bc_type="periodic")
        uu = np.linspace(0, 1, 40000, endpoint=False)
        X, d = sp(uu), sp(uu, 1)
        nrm = np.column_stack([d[:, 1], -d[:, 0]]) / np.linalg.norm(d, axis=1)[:, None]
        nrm *= np.sign(np.sum(nrm * X, axis=1))[:, None]                 # 朝外
        C = X + roller_radius_m * nrm
        phi, rho = np.arctan2(C[:, 1], C[:, 0]), np.linalg.norm(C, axis=1)
        k = np.argsort(phi)
        phi, rho = phi[k], rho[k]
        rr = np.interp(grid, phi, rho, period=2 * math.pi)
        h = grid[1] - grid[0]
        return (np.roll(rr, -1) - 2 * rr + np.roll(rr, 1)) / h ** 2

    full, half = s2(P), s2(P[::2])
    err = float(np.max(np.abs(half - full)) / 3 / np.max(np.abs(full)))
    need = n if err <= rel_target else math.ceil(n * math.sqrt(err / rel_target))
    return {"n": n, "accel_error_rel": err, "points_needed": need}
