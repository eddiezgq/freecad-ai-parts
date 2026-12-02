"""加工时间的加减速规划（ADR-0161 A1–A4）：梯形 / S 形、拐角交接速度、前后两遍、前瞻、快移、车螺纹伺服。

闭式照《数控编程与 CAM》第 27 章 27.7 节（命题 27.7.1–27.7.3、式 27.7.3）与第 8 章 8.5 节（命题 8.5.1）；
mini-cam 的 ch27_check/motion.py 是参照实现。单位：mm、s（速度 mm/s、加速度 mm/s²、加加速度 mm/s³）。

每段可以有自己的路径加速度 a_k（由各轴加速度和这段的方向定：a = min_i a_i/|u_i|），所以前后两遍的 R_k 带下标 k。
"""

from __future__ import annotations

import math

import numpy as np

INF = math.inf
TINY_ANGLE = 1e-9


# ---------------------------------------------------------------- 拐角
def corner_radius(phi: float, eps: float) -> float:
    c = math.cos(phi / 2)
    return INF if c >= 1.0 - 1e-15 else eps * c / (1.0 - c)


def turn_angle(u1, u2) -> float:
    u1, u2 = np.asarray(u1, float), np.asarray(u2, float)
    c = float(np.dot(u1, u2) / (np.linalg.norm(u1) * np.linalg.norm(u2)))
    return math.acos(max(-1.0, min(1.0, c)))


def corner_speed(phi: float, a: float, eps: float, J: float | None = None, L1: float | None = None, L2: float | None = None) -> float:
    """命题 27.6.1：过渡圆放得下（R ≤ min(L1, L2) / (2 tan(φ/2))）时 v_c = min(√(aR), (J R²)^{1/3})"""
    if phi < TINY_ANGLE:
        return INF
    if phi > math.pi - 1e-9:
        return 0.0
    R = corner_radius(phi, eps)
    if L1 is not None and L2 is not None:
        R = min(R, min(L1, L2) / (2 * math.tan(phi / 2)))
    v = math.sqrt(a * R)
    if J is not None:
        v = min(v, (J * R * R) ** (1 / 3))
    return v


# ---------------------------------------------------------------- 梯形
def trap_time(L: float, v0: float, v1: float, vmax: float, a: float):
    """命题 27.7.1：→ (时间, 峰值速度)。两端速度在这段里接不上时按能接上的最近值（前后两遍保证接得上，只吃浮点误差）"""
    vmax = max(vmax, v0, v1)
    vp = min(vmax, math.sqrt(max((2 * a * L + v0 * v0 + v1 * v1) / 2, 0.0)))
    vp = max(vp, v0, v1)
    d_acc = (vp * vp - v0 * v0) / (2 * a)
    d_dec = (vp * vp - v1 * v1) / (2 * a)
    cruise = max(0.0, L - d_acc - d_dec)
    return (vp - v0) / a + (vp - v1) / a + (cruise / vp if vp > 0 else 0.0), vp


def reach_trap(v: float, L: float, a: float, vcap: float = INF) -> float:
    return min(vcap, math.sqrt(v * v + 2 * a * L))


# ---------------------------------------------------------------- S 形
def scurve_dv(v0: float, v1: float, a: float, J: float):
    """命题 27.7.3：速度 v0 → v1（加速度从 0 起、回到 0）的时间与路程"""
    dv = abs(v1 - v0)
    T = dv / a + a / J if dv >= a * a / J else 2.0 * math.sqrt(dv / J)
    return T, 0.5 * (v0 + v1) * T


def reach_s(v: float, L: float, a: float, J: float, vcap: float = INF) -> float:
    """从 v 出发、路程 L 内按 S 形能加到的最高速度（单调，二分）"""
    if math.isfinite(vcap) and scurve_dv(v, vcap, a, J)[1] <= L:
        return vcap
    lo = v
    hi = vcap if math.isfinite(vcap) else v + math.sqrt(2 * a * L) + (J * L * L) ** (1 / 3) + 1.0
    for _ in range(70):
        mid = 0.5 * (lo + hi)
        if scurve_dv(v, mid, a, J)[1] <= L:
            lo = mid
        else:
            hi = mid
    return lo


def scurve_time(L: float, v0: float, v1: float, vmax: float, a: float, J: float):
    """一段的 S 形时间：先找峰值 vp（两次变速的路程之和不超过 L），再匀速。→ (时间, 峰值)"""
    vmax = max(vmax, v0, v1)
    lo = max(v0, v1)

    def need(vp):
        return scurve_dv(v0, vp, a, J)[1] + scurve_dv(vp, v1, a, J)[1]

    if need(vmax) <= L:
        vp = vmax
    else:
        hi = vmax
        for _ in range(70):
            mid = 0.5 * (lo + hi)
            if need(mid) <= L:
                lo = mid
            else:
                hi = mid
        vp = lo
    T1, D1 = scurve_dv(v0, vp, a, J)
    T2, D2 = scurve_dv(vp, v1, a, J)
    rest = max(0.0, L - D1 - D2)
    return T1 + T2 + (rest / vp if vp > 0 else 0.0), vp


def seg_time(L, v0, v1, vmax, a, J=None):
    return trap_time(L, v0, v1, vmax, a)[0] if J is None else scurve_time(L, v0, v1, vmax, a, J)[0]


def rest_time(L: float, vmax: float, a: float, J: float | None = None) -> float:
    """静止到静止走 L"""
    return seg_time(L, 0.0, 0.0, vmax, a, J)


# ---------------------------------------------------------------- 前后两遍
def plan(lengths, caps, a, J=None, vmax=None):
    """命题 27.7.2。lengths：N 段长；caps：N + 1 个交接点的速度上限（含起止）；a、J：每段的路径加速度、加加速度（序列）；
    vmax：每段程序速度。→ N + 1 个交接速度（可行组里逐个最大）"""
    N = len(lengths)
    vm = list(vmax) if vmax is not None else [INF] * N
    c = [float(x) for x in caps]
    for j in range(N + 1):
        if j > 0:
            c[j] = min(c[j], vm[j - 1])
        if j < N:
            c[j] = min(c[j], vm[j])

    def R(v, k):
        return reach_trap(v, lengths[k], a[k], vm[k]) if J is None else reach_s(v, lengths[k], a[k], J[k], vm[k])

    v = c[:]
    for j in range(N - 1, -1, -1):
        v[j] = min(v[j], R(v[j + 1], j))
    for j in range(1, N + 1):
        v[j] = min(v[j], R(v[j - 1], j - 1))
    return v


def lookahead_caps(lengths, caps, a, J, n):
    """只看 n 段：第 j 个交接点的速度还要能在 j + n 处停下（梯形用 Σ a_k L_k；S 形用窗口里最小的 a、J 按 S 形停车距离）。
    j + n 超过链尾的不限（链尾本来就停）"""
    M = len(lengths)
    out = list(caps)
    for j in range(M + 1):
        k = j + n
        if k >= M:
            continue
        if J is None:
            lim = math.sqrt(2 * sum(a[i] * lengths[i] for i in range(j, k)))
        else:
            lim = reach_s(0.0, sum(lengths[j:k]), min(a[j:k]), min(J[j:k]))
        out[j] = min(out[j], lim)
    return out


def plan_chain(lengths, vmax, a, J, caps_corner, lookahead=None):
    """一串连着走的段（两端停）→ 每段时间。caps_corner：N - 1 个内部交接点的拐角速度上限"""
    N = len(lengths)
    caps = [0.0, *caps_corner, 0.0]
    if lookahead is not None:
        caps = lookahead_caps(lengths, caps, a, J, lookahead)
    v = plan(lengths, caps, a, J, vmax)
    return [seg_time(lengths[k], v[k], v[k + 1], vmax[k], a[k], None if J is None else J[k]) for k in range(N)]


# ---------------------------------------------------------------- 快移（命题 27.7.5）
def rapid_axis_time(d: float, r: float, a: float, J: float | None) -> float:
    """第 i 轴单独静止到静止走 d（r：mm/s）"""
    return rest_time(d, r, a, J) if d > 0 else 0.0


def rapid_time(d, r, a, J, dogleg: bool) -> float:
    """一段快移各轴位移 d（|Δ|）、速度 r（mm/s）、加速度 a、加加速度 J（序列，J 元素可为 None）。
    狗腿 = 各轴各自走、取最慢的；直线 = 沿直线，路径速度 min r_i/|u_i|、路径加速度 min a_i/|u_i|、路径加加速度 min J_i/|u_i|"""
    n = len(d)
    jerks = all(x is not None for x in J)
    if dogleg:
        return max(rapid_axis_time(d[i], r[i], a[i], J[i] if jerks else None) for i in range(n))
    L = math.sqrt(sum(x * x for x in d))
    if L <= 0:
        return 0.0
    mv = [i for i in range(n) if d[i] > 0]
    u = [d[i] / L for i in range(n)]
    vp = min(r[i] / u[i] for i in mv)
    ap = min(a[i] / u[i] for i in mv)
    Jp = min(J[i] / u[i] for i in mv) if jerks else None
    return rest_time(L, vp, ap, Jp)


# ---------------------------------------------------------------- 车螺纹伺服（8.5 节）
def delta1(v: float, T: float, a: float = 0.01) -> float:
    """引入长（式 8.5.x）：速度误差降到 a 以内之前走过的距离 vT(ln(1/a) − 1 + a)"""
    return v * T * (math.log(1 / a) - 1 + a)


def delta2(v: float, T: float) -> float:
    """收尾落后：指令停下时实际还落后 vT"""
    return v * T


def lead_error_at(x: float, v: float, T: float) -> dict:
    """离起动点 x 处的相对导程误差 e^{−τ} 与轴向偏差 vT·e^{−τ}（解 x = vT(τ − 1 + e^{−τ})）"""
    lo, hi = 0.0, 50.0
    s = x / (v * T)
    for _ in range(100):
        mid = (lo + hi) / 2
        if mid - 1 + math.exp(-mid) < s:
            lo = mid
        else:
            hi = mid
    tau = (lo + hi) / 2
    return {"tau": tau, "rel": math.exp(-tau), "dz": v * T * math.exp(-tau)}


def n_max_runin(run: float, lead: float, T: float, a: float = 0.01) -> float:
    """引入长 run 够用的最高转速 r/min"""
    return 60 * run / (lead * T * (math.log(1 / a) - 1 + a))


def dogleg_vertices(a, b, rates):
    """命题 27.5.1：第 i 轴以 r_i 走 |Δ_i|，先到的先停，路径是折线。→ 顶点列表（含起终点）。rates 单位随意，只比比例"""
    a, b = np.asarray(a, float), np.asarray(b, float)
    d = b - a
    r = np.asarray(rates, float)
    t = np.abs(d) / r
    pts = [a.copy()]
    for tk in sorted(set(t[t > 1e-12])):
        pts.append(a + np.sign(d) * r * np.minimum(tk, t))
    if len(pts) == 1:
        pts.append(b.copy())
    pts[-1] = b.copy()
    return pts
