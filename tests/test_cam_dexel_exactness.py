"""三向 dexel 的计算修正（P0-5）：《数控编程》书第 22、25、29 章附录 F 查出的复现例子，逐条与解析值、独立算法比。

- 29-①：射线与刀具侧面相切时整根射线被删（±1e9 哨兵 + 判别式舍入）；
- 25-①：取刀位个数只看垂直于射线的位移，几乎沿射线的走刀在射线上多留料、比对报假残留；
- 25-②：平底刀槽边宽约 h²/(8R) 的缝里，Z 射线整根没切；
- 25-③：比对的残留按到零件采样点的距离量，只会偏大；
- 22-①：牛鼻刀的刀底写成高 1e-9 的截圆锥，刀轴倾斜时出假交点、多切。
"""

import math

import numpy as np
import pytest
from scipy.spatial import ConvexHull

from analysis.cam import dexel as D
from tests.verification import record

FLAT10 = {"kind": "endmill", "d": 10, "L": 30}


# ---------------------------------------------------------------- 独立的参照：平底刀水平直线走刀的扫掠体（跑道形 × 高度）
def _stadium_line(c0, p0, p1, R):
    """平面里直线 {第 0 个坐标任意、第 1 个坐标 = c0} 上，离线段 p0p1 不超过 R 的那一段 → (lo, hi) 或 None"""
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    ivs = []
    for p in (p0, p1):                                      # 两端的圆
        dy = c0 - p[1]
        if abs(dy) <= R:
            w = math.sqrt(R * R - dy * dy)
            ivs.append((p[0] - w, p[0] + w))
    L = float(np.linalg.norm(p1 - p0))
    if L > 0:                                               # 中间的长方形：0 ≤ s ≤ L、|d| ≤ R，s、d 都是 x 的线性函数
        e = (p1 - p0) / L
        nrm = np.array([-e[1], e[0]])
        lo, hi = -math.inf, math.inf
        for coef, const, a, b in ((e[0], (c0 - p0[1]) * e[1], 0.0, L), (nrm[0], (c0 - p0[1]) * nrm[1], -R, R)):
            # a ≤ coef·(x − p0x) + const ≤ b
            if abs(coef) < 1e-15:
                if not a <= const <= b:
                    lo, hi = math.inf, -math.inf
                continue
            x0, x1 = (a - const) / coef + p0[0], (b - const) / coef + p0[0]
            lo, hi = max(lo, min(x0, x1)), min(hi, max(x0, x1))
        if lo <= hi:
            ivs.append((lo, hi))
    if not ivs:
        return None
    return min(i[0] for i in ivs), max(i[1] for i in ivs)


def _seg_dist2d(P, p0, p1):
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    m = p1 - p0
    s = np.clip(((P - p0) @ m) / (m @ m), 0, 1)
    return np.linalg.norm(P - p0 - s[..., None] * m, axis=-1)


def _flat_slot_part(dx, a, b, R, L):
    """dx 的同一套射线上，精确减去平底刀（刀轴竖直）从 a 水平走到 b 扫过的体积"""
    part = dx.copy()
    z0, z1 = a[2], a[2] + L
    for k in (0, 1):                                        # 水平射线：在 z 范围内时就是跑道形与直线求交
        iu, iv, s, e = [], [], [], []
        u, v = [i for i in range(3) if i != k]
        for i, cu in enumerate(dx.c[u]):
            iv_ = _stadium_line(cu, (a[k], a[u]), (b[k], b[u]), R)
            if iv_ is None:
                continue
            for j, cv in enumerate(dx.c[v]):
                if z0 - 1e-9 <= cv <= z1 + 1e-9:
                    iu.append(i)
                    iv.append(j)
                    s.append(iv_[0])
                    e.append(iv_[1])
        part.subtract(k, np.array(iu), np.array(iv), np.array(s), np.array(e))
    X, Y = np.meshgrid(dx.c[0], dx.c[1], indexing="ij")
    hit = _seg_dist2d(np.stack([X, Y], -1), a[:2], b[:2]) <= R
    iu, iv = np.nonzero(hit)
    part.subtract(2, iu, iv, np.full(len(iu), z0), np.full(len(iu), z1))
    return part


# ---------------------------------------------------------------- 29-①
def test_tangent_rays_are_not_deleted():
    """书 F.29.3 第 1 条：毛坯 (−60, −60, −10)–(60, 60, 0)，h = 0.4，Ø10 平底从 (−20, 0, −2) 走到 (20, 0, −2)。
    改前 Y 组 185 根射线（离某个刀位的刀轴恰好 R）整根 120 mm 被删，Y 组体积多 3257 mm³。
    每根射线切掉的长度 ≤ 2R（Y 组）、≤ 走刀长 + 2R（X 组）、= 切深（Z 组）；三组体积都接近解析值；转 1° 每组变化很小。"""
    R, V_ex = 5.0, (40 * 10 + math.pi * 25) * 2
    tool = D.Tool.from_spec(FLAT10)
    vols = {}
    for deg in (0.0, 1.0):
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        st = D.Dexel.box((-60, -60, -10), (60, 60, 0), 0.4)
        L0 = [st.lengths(k).copy() for k in range(3)]
        st.cut(tool, (-20 * c, -20 * s, -2), (20 * c, 20 * s, -2))
        cut = [L0[k] - st.lengths(k) for k in range(3)]
        if deg == 0.0:
            assert cut[1].max() <= 2 * R + 1e-6
            assert cut[0].max() <= 40 + 2 * R + 1e-6
            assert cut[2].max() <= 2 + 1e-9
        vols[deg] = [float(cut[k].sum()) * 0.16 for k in range(3)]
    record(("dexel 相切射线：Y 组去除体积（网格 0.4）", "dexel tangent rays: Y-family removed volume (grid 0.4)"),
           vols[0.0][1], V_ex, tol=0.01, unit="mm³", formula="V = (L·D + π·R²)·ap；改前多 3257 / was 3257 too much")
    for deg in (0.0, 1.0):
        for k in range(3):
            assert vols[deg][k] == pytest.approx(V_ex, rel=0.05)
    for k in range(3):                                      # 变形关系：转 1° 体积几乎不变（改前 Y 组差 3259 mm³）
        assert abs(vols[0.0][k] - vols[1.0][k]) <= 0.05 * V_ex


# ---------------------------------------------------------------- 25-①
@pytest.fixture(scope="module")
def m6():
    """书 F.25.3 第 1 条 M6：毛坯 60×40×6.4，h = 0.2；Ø10 平底，刀尖 (10, 17, −1.5) 沿与 X 差 1° 的方向走 40"""
    lo, hi = np.array([0.0, 0, -6.4]), np.array([60.0, 40, 0])
    a = np.array([10.0, 17, -1.5])
    b = a + 40 * np.array([math.cos(math.radians(1)), math.sin(math.radians(1)), 0])
    st = D.Dexel.box(lo, hi, 0.2, pad=8)
    part = _flat_slot_part(st, a, b, 5.0, 30.0)
    st.cut(D.Tool.from_spec(FLAT10), a, b)
    return st, part


def test_nearly_along_ray_move_matches_exact_intervals(m6):
    """改前 X 组 48 根射线比精确区间多留，最长 7.47 mm。现在三组每根射线都与精确扫掠区间一致"""
    st, part = m6
    worst = max(float(np.abs(st.lengths(k) - part.lengths(k)).max()) for k in range(3))
    record(("dexel 与 X 差 1° 的走刀：射线长度与精确区间之差", "dexel 1° off X move: ray length vs exact interval"),
           worst, 0.0, tol=1e-3, rel=False, unit="mm", formula="跑道形扫掠体闭式 / closed-form stadium sweep")
    assert worst < 1e-3


def test_nearly_along_ray_move_has_no_false_leftover(m6):
    """拿精确切出的槽当零件比：改前 compare 报残留 0.154 mm（真值 0）"""
    st, part = m6
    c = D.compare(st, part, 0.02)
    assert c["under_max"] < 0.02 and c["over_max"] < 0.02


def _ball_x_interval(y, z, tip, R, L):
    """球头刀（刀轴竖直，刀尖 tip，球心 tip + R）与沿 X 的射线 (y, z) 的交 → (lo, hi)，不相交为 nan（逐刀位，闭式）"""
    cx, cy, cz = tip[..., 0], tip[..., 1], tip[..., 2] + R
    dy = y - cy
    w_s = np.sqrt(np.clip(R * R - dy * dy - (z - cz) ** 2, 0, None))
    in_s = dy * dy + (z - cz) ** 2 <= R * R
    in_c = (np.abs(dy) <= R) & (z >= cz) & (z <= tip[..., 2] + L)
    w_c = np.sqrt(np.clip(R * R - dy * dy, 0, None))
    w = np.where(in_c, np.maximum(w_c, w_s), w_s)
    hit = in_s | in_c
    return np.where(hit, cx - w, np.nan), np.where(hit, cx + w, np.nan)


def test_ball_ramp_along_x_matches_dense_reference():
    """书 F.25.3 第 1 条 M4：Ø10 球头沿 X 斜下刀 (30, 10, −0.5) → (44, 10, −4)。改前 X 组 672 根射线多留，最长 0.111 mm。
    参照：4001 个刀位，每个刀位按球、圆柱闭式求交，取最小进入、最大离开"""
    lo, hi = np.array([0.0, 0, -6.4]), np.array([60.0, 40, 0])
    a, b = np.array([30.0, 10, -0.5]), np.array([44.0, 10, -4])
    st = D.Dexel.box(lo, hi, 0.2, pad=8)
    L0 = st.lengths(0).copy()
    st.cut(D.Tool.from_spec({"kind": "ballend", "d": 10, "L": 30}), a, b)
    cut = L0 - st.lengths(0)
    Y, Z = np.meshgrid(st.c[1], st.c[2], indexing="ij")
    sel = (np.abs(Y - 10) <= 5.5) & (Z > lo[2]) & (Z < hi[2])
    y, z = Y[sel][:, None], Z[sel][:, None]
    tips = a + (b - a) * np.linspace(0, 1, 4001)[:, None]
    ti, to = _ball_x_interval(y, z, tips[None], 5.0, 30.0)
    ref = np.nan_to_num(np.fmax.reduce(to, 1) - np.fmin.reduce(ti, 1), nan=0.0)
    diff = cut[sel] - ref
    record(("dexel 球头沿 X 斜下刀：射线长度与逐刀位参照之差", "dexel ball ramp along X: ray length vs dense reference"),
           float(np.abs(diff).max()), 0.0, tol=2e-3, rel=False, unit="mm", formula="4001 个刀位闭式求交 / 4001 closed-form poses")
    assert np.abs(diff).max() < 2e-3


# ---------------------------------------------------------------- 25-②
def test_flat_slot_edges_have_no_uncut_columns():
    """书 F.25.3 第 2 条：20 段随机方向的 Ø10 平底直槽（切深 5），离槽中心线 < R 的 Z 射线都要切到底。
    改前 6 根整根没切（离槽壁 0.0006 mm 以内，相邻刀位之间宽约 h²/(8R) 的缝），留下 5 mm 高的细柱"""
    rng = np.random.default_rng(0)
    h = 0.2
    lo, hi = np.array([0.0, 0, -20]), np.array([60.0, 40, 0])
    tool = D.Tool.from_spec(FLAT10)
    missed, rays = 0, 0
    for _ in range(20):
        off = np.array([rng.random(), rng.random(), 0.5])
        st = D.Dexel(lo - 8 + off * h, hi + 8, h)
        st.fill(lambda k, U, V: D._box_interval(k, U, V, lo, hi))
        a = np.array([rng.uniform(8, 20), rng.uniform(8, 32), -5.0])
        ang = rng.uniform(0, np.pi)
        b = a + rng.uniform(10, 30) * np.array([math.cos(ang), math.sin(ang), 0])
        st.cut(tool, a, b)
        X, Y = np.meshgrid(st.c[0], st.c[1], indexing="ij")
        d2 = _seg_dist2d(np.stack([X, Y], -1), a[:2], b[:2])
        top = np.fmax.reduce(np.nan_to_num(st.E[2], nan=-np.inf), -1)
        ins = (X > 0) & (X < 60) & (Y > 0) & (Y < 40) & (d2 < 5 - 1e-9)
        missed += int((ins & (top > -5 + 1e-6)).sum())
        rays += int(ins.sum())
    record(("dexel 平底刀槽边漏切的射线", "dexel flat end mill: uncut rays at slot edges"), missed, 0, tol=0, rel=False,
           unit="根", formula=f"{rays} 根该切到底的 Z 射线 / Z rays that must be cut to depth")
    assert missed == 0


# ---------------------------------------------------------------- 25-③
def _clipped_box(n, c, size=(20.0, 10.0, 10.0)):
    """长方体 [0, size] 被半空间 n·p ≤ c 截下的凸多面体 → 三角形 (m, 3, 3)"""
    sx, sy, sz = size
    corners = np.array([[x, y, z] for x in (0, sx) for y in (0, sy) for z in (0, sz)], float)
    pts = [p for p in corners if p @ n <= c + 1e-12]
    for i in range(8):
        for j in range(i + 1, 8):
            p, q = corners[i], corners[j]
            if np.count_nonzero(p != q) != 1:
                continue
            fp, fq = p @ n - c, q @ n - c
            if fp * fq < 0:
                pts.append(p + (q - p) * fp / (fp - fq))
    pts = np.array(pts)
    return pts[ConvexHull(pts).simplices]


@pytest.mark.parametrize("deg", [10.0, 45.0, 80.0])
@pytest.mark.parametrize("t", [0.01, 0.05])
def test_leftover_is_measured_to_the_part_surface(deg, t):
    """书 F.25.3 第 3 条：斜面楔块，毛坯沿斜面法向多留 t。改前按到零件采样点量，80° 坡 t = 0.01 报 0.058、
    大部分点超 0.02；现在给了零件三角网格时最大残留按精确距离算，就是 t"""
    th = math.radians(deg)
    n = np.array([math.sin(th), 0, math.cos(th)])
    x1 = 20 - min(15.0, 0.6 * 10 / math.tan(th))          # 斜面从顶面 x1 处往右下，交右侧面（两条棱都是钝角）
    c = n @ np.array([x1, 0, 10])
    part_t, stock_t = _clipped_box(n, c), _clipped_box(n, c + t)
    glo, ghi = np.array([-1.0, -1, -1]), np.array([21.0, 11, 11])
    part = D.Dexel.from_triangles(part_t, 0.2, lo=glo, hi=ghi)
    stock = D.Dexel.from_triangles(stock_t, 0.2, lo=glo, hi=ghi)
    r = D.compare(stock, part, 0.02, tris=part_t)
    record((f"三维比对残留：{deg:g}° 斜面多留 {t:g}", f"3D comparison leftover: {deg:g}° slope, {t:g} left"),
           r["under_max"], t, tol=1e-6, rel=False, unit="mm", formula="到零件三角网格的精确距离 / exact distance to part mesh")
    assert r["under_max"] == pytest.approx(t, abs=1e-6)
    assert not r["over"]


# ---------------------------------------------------------------- 22-①
@pytest.mark.parametrize("lead", [5.0, 20.0])
def test_tilted_bullnose_does_not_cut_below_its_lowest_point(lead):
    """书 F.22.3 问题 1：BL8R1（Ø8、圆角 1）前倾 β，刀具最低点放在 z = 0，沿 X 走 1 mm。
    改前前倾 5° 有 4302 根 Z 射线被切到 z = 0 以下、最深 0.216 mm（20°：0.273）。真刀具切不到 z < 0"""
    R, rc = 4.0, 1.0
    b = math.radians(lead)
    w = np.array([math.sin(b), 0.0, math.cos(b)])
    # 最低点在圆角上：圆角圆心环高 rc、半径 R − rc；环的最低点 z = rc·cosβ − (R − rc)·sinβ，再往下 rc
    lowest = rc * math.cos(b) - (R - rc) * math.sin(b) - rc
    tip = np.array([0.0, 0.0, -lowest])
    st = D.Dexel.box([-7.0, -6.0, -2.0], [7.0, 6.0, 0.0], 0.05, pad=0.5)
    st.cut(D.Tool.from_spec({"kind": "bullnose", "d": 2 * R, "corner_r": rc, "L": 20.0}), tip, tip + [1.0, 0, 0], w=w)
    E = st.E[2][:, :, 0]
    inside = (np.abs(st.c[0])[:, None] < 7.0) & (np.abs(st.c[1])[None, :] < 6.0)
    assert not np.isnan(E[inside]).any()
    deepest = float(max(0.0, -E[inside].min()))
    record((f"前倾 {lead:g}° 牛鼻刀切到最低点以下", f"bull nose at {lead:g}° lead: cut below lowest point"),
           deepest, 0.0, tol=1e-6, rel=False, unit="mm", formula="刀具最低点放在 z = 0 / lowest point at z = 0")
    assert deepest < 1e-6
