"""约束行的编译版（问渠 CAD 0.7.3 性能，Eddie 12-03 定用 numba）：球铰三行、两种点积行、欧拉参数归一行成批算值、
一阶、二阶系数（_phi3）和解析雅可比（jac）。公式与 system.py 的 numpy 成批版逐项相同（A(p) 是 p 的齐次二次式，
A1 = (A(p+ṗ) − A(p−ṗ))/2、A2 = 2A(ṗ)，B 矩阵是 A·a 对 p 的精确导数），测试里逐个模型对比到舍入误差。

没装 numba 时 AVAILABLE = False，system.py 照常用 numpy 成批版（结果一样，只是慢）。"""

from __future__ import annotations

import math

import numpy as np

try:
    import numba as _nb

    AVAILABLE = True
except ImportError:          # pragma: no cover — 没装 numba
    _nb = None
    AVAILABLE = False

KIND = {"sph": 0, "dot1": 1, "dot2": 2, "norm": 3}


def _njit(f):
    if not AVAILABLE:
        return f
    try:
        return _nb.njit(cache=True, fastmath=False)(f)
    except RuntimeError:
        # 安装包里只有字节码、没有这个源文件：numba 找不到放缓存的地方就报错（cannot cache function … no locator available），
        # 整个求解器导入失败、多体一个也算不了。不缓存照样编译，只是每次启动第一次算多等几秒
        return _nb.njit(cache=False, fastmath=False)(f)


@_njit
def _A(e0, e1, e2, e3, out):
    """A(p) = (e0² − e·e)I + 2(e eᵀ + e0 ẽ)，写进 out（3×3）"""
    s = e0 * e0 - (e1 * e1 + e2 * e2 + e3 * e3)
    out[0, 0] = s + 2 * e1 * e1
    out[0, 1] = 2 * (e1 * e2 - e0 * e3)
    out[0, 2] = 2 * (e1 * e3 + e0 * e2)
    out[1, 0] = 2 * (e2 * e1 + e0 * e3)
    out[1, 1] = s + 2 * e2 * e2
    out[1, 2] = 2 * (e2 * e3 - e0 * e1)
    out[2, 0] = 2 * (e3 * e1 - e0 * e2)
    out[2, 1] = 2 * (e3 * e2 + e0 * e1)
    out[2, 2] = s + 2 * e3 * e3


@_njit
def _bodies(q, qd, nb, moving):
    """全部构件 + 地面（下标 nb）的 R0、R1、A0、A1、A2"""
    R0 = np.zeros((nb + 1, 3))
    R1 = np.zeros((nb + 1, 3))
    A0 = np.zeros((nb + 1, 3, 3))
    A1 = np.zeros((nb + 1, 3, 3))
    A2 = np.zeros((nb + 1, 3, 3))
    Ap = np.zeros((3, 3))
    Am = np.zeros((3, 3))
    for b in range(nb):
        o = 7 * b
        for c in range(3):
            R0[b, c] = q[o + c]
        _A(q[o + 3], q[o + 4], q[o + 5], q[o + 6], A0[b])
        if moving:
            for c in range(3):
                R1[b, c] = qd[o + c]
            _A(q[o + 3] + qd[o + 3], q[o + 4] + qd[o + 4], q[o + 5] + qd[o + 5], q[o + 6] + qd[o + 6], Ap)
            _A(q[o + 3] - qd[o + 3], q[o + 4] - qd[o + 4], q[o + 5] - qd[o + 5], q[o + 6] - qd[o + 6], Am)
            for r in range(3):
                for c in range(3):
                    A1[b, r, c] = 0.5 * (Ap[r, c] - Am[r, c])
            _A(qd[o + 3], qd[o + 4], qd[o + 5], qd[o + 6], A2[b])
            for r in range(3):
                for c in range(3):
                    A2[b, r, c] *= 2.0
    for c in range(3):
        A0[nb, c, c] = 1.0
    return R0, R1, A0, A1, A2


@_njit
def _mv(M, a, out):
    for r in range(3):
        out[r] = M[r, 0] * a[0] + M[r, 1] * a[1] + M[r, 2] * a[2]


@_njit
def phi3(q, qd, nb, moving, need2, kind, bi, bj, ri, si, sj, ai, aj, kk):
    """成批行的 (值, 一阶, 二阶)：3 × n；moving = 有速度且 need ≥ 2（同 system._phi3）"""
    n = len(kind)
    res = np.zeros((3, n))
    R0, R1, A0, A1, A2 = _bodies(q, qd, nb, moving)
    xi = np.zeros(3)
    xj = np.zeros(3)
    d_i = np.zeros(3)
    d_j = np.zeros(3)
    dd_i = np.zeros(3)
    dd_j = np.zeros(3)
    ui = np.zeros(3)
    uj = np.zeros(3)
    u1i = np.zeros(3)
    u1j = np.zeros(3)
    u2i = np.zeros(3)
    u2j = np.zeros(3)
    for m in range(n):
        k_ = kind[m]
        i, j = bi[m], bj[m]
        if k_ == 0 or k_ == 2:              # 点：P = R + A s
            _mv(A0[i], si[m], xi)
            _mv(A0[j], sj[m], xj)
            for c in range(3):
                xi[c] += R0[i, c]
                xj[c] += R0[j, c]
            if moving:
                _mv(A1[i], si[m], d_i)
                _mv(A1[j], sj[m], d_j)
                _mv(A2[i], si[m], dd_i)
                _mv(A2[j], sj[m], dd_j)
                for c in range(3):
                    d_i[c] += R1[i, c]
                    d_j[c] += R1[j, c]
        if k_ == 0:
            c = kk[m]
            res[0, m] = xj[c] - xi[c]
            if moving:
                res[1, m] = d_j[c] - d_i[c]
                res[2, m] = dd_j[c] - dd_i[c]
        elif k_ == 1 or k_ == 2:
            _mv(A0[i], ai[m], ui)
            if moving:
                _mv(A1[i], ai[m], u1i)
                _mv(A2[i], ai[m], u2i)
            if k_ == 1:                      # (A_i a_i)·(A_j a_j)
                _mv(A0[j], aj[m], uj)
                if moving:
                    _mv(A1[j], aj[m], u1j)
                    _mv(A2[j], aj[m], u2j)
            else:                            # (A_i a_i)·(P_j − P_i)
                for c in range(3):
                    uj[c] = xj[c] - xi[c]
                    if moving:
                        u1j[c] = d_j[c] - d_i[c]
                        u2j[c] = dd_j[c] - dd_i[c]
            v = 0.0
            d = 0.0
            dd = 0.0
            for c in range(3):
                v += ui[c] * uj[c]
                if moving:
                    d += u1i[c] * uj[c] + ui[c] * u1j[c]
                    dd += u2i[c] * uj[c] + 2 * u1i[c] * u1j[c] + ui[c] * u2j[c]
            res[0, m] = v
            if moving:
                res[1, m] = d
                res[2, m] = dd
        else:                                # 欧拉参数归一：p·p − 1
            o = 7 * ri[m] + 3
            v = 0.0
            d = 0.0
            dd = 0.0
            for c in range(4):
                v += q[o + c] * q[o + c]
                if need2:
                    d += q[o + c] * qd[o + c]
                    dd += qd[o + c] * qd[o + c]
            res[0, m] = v - 1.0
            if need2:
                res[1, m] = 2 * d
                res[2, m] = 2 * dd
    return res


@_njit
def _Bacc(J, row, col0, sign, coef, e0, e1, e2, e3, a):
    """J[row, col0:col0+4] += sign · coefᵀ B(p, a)，B = 2[m a, e aᵀ − m ã]，m = e0 I + ẽ"""
    m = np.zeros((3, 3))
    m[0, 0] = e0
    m[1, 1] = e0
    m[2, 2] = e0
    m[0, 1], m[0, 2] = -e3, e2
    m[1, 0], m[1, 2] = e3, -e1
    m[2, 0], m[2, 1] = -e2, e1
    sa = np.zeros((3, 3))
    sa[0, 1], sa[0, 2] = -a[2], a[1]
    sa[1, 0], sa[1, 2] = a[2], -a[0]
    sa[2, 0], sa[2, 1] = -a[1], a[0]
    e = (e1, e2, e3)
    B = np.zeros((3, 4))
    for r in range(3):
        B[r, 0] = 2 * (m[r, 0] * a[0] + m[r, 1] * a[1] + m[r, 2] * a[2])
        for c in range(3):
            B[r, 1 + c] = 2 * (e[r] * a[c] - (m[r, 0] * sa[0, c] + m[r, 1] * sa[1, c] + m[r, 2] * sa[2, c]))
    for c in range(4):
        J[row, col0 + c] += sign * (coef[0] * B[0, c] + coef[1] * B[1, c] + coef[2] * B[2, c])


@_njit
def jac(q, J, rows, nb, kind, bi, bj, ri, rj, si, sj, ai, aj, kk):
    """把成批行的雅可比写进 J（行号 rows[m]；地面 ri/rj < 0 的项跳过）"""
    R0, _R1, A0, _A1, _A2 = _bodies(q, q, nb, False)
    ui = np.zeros(3)
    uj = np.zeros(3)
    xi = np.zeros(3)
    xj = np.zeros(3)
    c3 = np.zeros(3)
    for m in range(len(kind)):
        row = rows[m]
        k_ = kind[m]
        i, j, r_i, r_j = bi[m], bj[m], ri[m], rj[m]
        if k_ == 3:
            o = 7 * r_i + 3
            for c in range(4):
                J[row, o + c] += 2 * q[o + c]
            continue
        if k_ == 0:
            for c in range(3):
                c3[c] = 0.0
            c3[kk[m]] = 1.0
            if r_j >= 0:
                J[row, 7 * r_j + kk[m]] += 1.0
                _Bacc(J, row, 7 * r_j + 3, 1.0, c3, q[7 * r_j + 3], q[7 * r_j + 4], q[7 * r_j + 5], q[7 * r_j + 6], sj[m])
            if r_i >= 0:
                J[row, 7 * r_i + kk[m]] -= 1.0
                _Bacc(J, row, 7 * r_i + 3, -1.0, c3, q[7 * r_i + 3], q[7 * r_i + 4], q[7 * r_i + 5], q[7 * r_i + 6], si[m])
            continue
        _mv(A0[i], ai[m], ui)
        if k_ == 1:
            _mv(A0[j], aj[m], uj)
            if r_i >= 0:
                _Bacc(J, row, 7 * r_i + 3, 1.0, uj, q[7 * r_i + 3], q[7 * r_i + 4], q[7 * r_i + 5], q[7 * r_i + 6], ai[m])
            if r_j >= 0:
                _Bacc(J, row, 7 * r_j + 3, 1.0, ui, q[7 * r_j + 3], q[7 * r_j + 4], q[7 * r_j + 5], q[7 * r_j + 6], aj[m])
            continue
        _mv(A0[j], sj[m], xj)
        _mv(A0[i], si[m], xi)
        for c in range(3):
            c3[c] = (R0[j, c] + xj[c]) - (R0[i, c] + xi[c])
        if r_i >= 0:
            _Bacc(J, row, 7 * r_i + 3, 1.0, c3, q[7 * r_i + 3], q[7 * r_i + 4], q[7 * r_i + 5], q[7 * r_i + 6], ai[m])
            for c in range(3):
                J[row, 7 * r_i + c] -= ui[c]
            _Bacc(J, row, 7 * r_i + 3, -1.0, ui, q[7 * r_i + 3], q[7 * r_i + 4], q[7 * r_i + 5], q[7 * r_i + 6], si[m])
        if r_j >= 0:
            for c in range(3):
                J[row, 7 * r_j + c] += ui[c]
            _Bacc(J, row, 7 * r_j + 3, 1.0, ui, q[7 * r_j + 3], q[7 * r_j + 4], q[7 * r_j + 5], q[7 * r_j + 6], sj[m])


def plan_arrays(plan):
    """system._plan 的成批行 → 内核要的连续数组（只算一次，存进 plan）"""
    if "_fast" not in plan:
        plan["_fast"] = (np.array([KIND[k] for k in plan["kind"]], np.int64), plan["i"].astype(np.int64),
                         plan["j"].astype(np.int64), plan["ri"].astype(np.int64), plan["rj"].astype(np.int64),
                         np.ascontiguousarray(plan["si"], float), np.ascontiguousarray(plan["sj"], float),
                         np.ascontiguousarray(plan["ai"], float), np.ascontiguousarray(plan["aj"], float),
                         plan["k"].astype(np.int64))
    return plan["_fast"]


# ---------------------------------------------------------------- 实体接触（ADR-0170；0.7.3 性能第二轮）
@_njit
def _closest_tri(px, py, pz, a, b, c, out):
    """点到一个三角形的最近点（Ericson 5.1.5，与 contact._closest_on_triangles 分支相同）"""
    abx, aby, abz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    acx, acy, acz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    apx, apy, apz = px - a[0], py - a[1], pz - a[2]
    d1 = abx * apx + aby * apy + abz * apz
    d2 = acx * apx + acy * apy + acz * apz
    if d1 <= 0 and d2 <= 0:
        out[0], out[1], out[2] = a[0], a[1], a[2]
        return
    bpx, bpy, bpz = px - b[0], py - b[1], pz - b[2]
    d3 = abx * bpx + aby * bpy + abz * bpz
    d4 = acx * bpx + acy * bpy + acz * bpz
    if d3 >= 0 and d4 <= d3:
        out[0], out[1], out[2] = b[0], b[1], b[2]
        return
    vc = d1 * d4 - d3 * d2
    if vc <= 0 and d1 >= 0 and d3 <= 0:
        v = d1 / (d1 - d3)
        out[0], out[1], out[2] = a[0] + v * abx, a[1] + v * aby, a[2] + v * abz
        return
    cpx, cpy, cpz = px - c[0], py - c[1], pz - c[2]
    d5 = abx * cpx + aby * cpy + abz * cpz
    d6 = acx * cpx + acy * cpy + acz * cpz
    if d6 >= 0 and d5 <= d6:
        out[0], out[1], out[2] = c[0], c[1], c[2]
        return
    vb = d5 * d2 - d1 * d6
    if vb <= 0 and d2 >= 0 and d6 <= 0:
        w = d2 / (d2 - d6)
        out[0], out[1], out[2] = a[0] + w * acx, a[1] + w * acy, a[2] + w * acz
        return
    va = d3 * d6 - d5 * d4
    if va <= 0 and (d4 - d3) >= 0 and (d5 - d6) >= 0:
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        out[0], out[1], out[2] = b[0] + w * (c[0] - b[0]), b[1] + w * (c[1] - b[1]), b[2] + w * (c[2] - b[2])
        return
    den = 1.0 / (va + vb + vc)
    v = vb * den
    w = vc * den
    out[0], out[1], out[2] = a[0] + abx * v + acx * w, a[1] + aby * v + acy * w, a[2] + abz * v + acz * w


@_njit
def points_in_solid(P, V, F, lo, hi):
    """P 里在闭合网格 (V, F) 里面的点（广义绕数 |w| > 0.5）→ (点, 表面最近点, 深度)，先按包围盒筛"""
    n = P.shape[0]
    pts = np.zeros((n, 3))
    qs = np.zeros((n, 3))
    deps = np.zeros(n)
    cnt = 0
    tmp = np.zeros(3)
    for k in range(n):
        px, py, pz = P[k, 0], P[k, 1], P[k, 2]
        if px < lo[0] or py < lo[1] or pz < lo[2] or px > hi[0] or py > hi[1] or pz > hi[2]:
            continue
        w = 0.0
        for t in range(F.shape[0]):
            a, b, c = V[F[t, 0]], V[F[t, 1]], V[F[t, 2]]
            ax, ay, az = a[0] - px, a[1] - py, a[2] - pz
            bx, by, bz = b[0] - px, b[1] - py, b[2] - pz
            cx, cy, cz = c[0] - px, c[1] - py, c[2] - pz
            la = math.sqrt(ax * ax + ay * ay + az * az)
            lb = math.sqrt(bx * bx + by * by + bz * bz)
            lc = math.sqrt(cx * cx + cy * cy + cz * cz)
            det = ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx)
            den = la * lb * lc + (ax * bx + ay * by + az * bz) * lc + (bx * cx + by * cy + bz * cz) * la + \
                (cx * ax + cy * ay + cz * az) * lb
            w += 2 * math.atan2(det, den)
        if abs(w / (4 * math.pi)) <= 0.5:
            continue
        best = 1e300
        bq0, bq1, bq2 = 0.0, 0.0, 0.0
        for t in range(F.shape[0]):
            _closest_tri(px, py, pz, V[F[t, 0]], V[F[t, 1]], V[F[t, 2]], tmp)
            dx, dy, dz = tmp[0] - px, tmp[1] - py, tmp[2] - pz
            d = math.sqrt(dx * dx + dy * dy + dz * dz)
            if d < best:
                best, bq0, bq1, bq2 = d, tmp[0], tmp[1], tmp[2]
        if best > 1e-15:
            pts[cnt, 0], pts[cnt, 1], pts[cnt, 2] = px, py, pz
            qs[cnt, 0], qs[cnt, 1], qs[cnt, 2] = bq0, bq1, bq2
            deps[cnt] = best
            cnt += 1
    return pts[:cnt], qs[:cnt], deps[:cnt]
