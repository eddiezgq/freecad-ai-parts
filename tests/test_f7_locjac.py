"""F7 雅可比法（ADR-0164 第 13.2.1 节）：标准情况与教材公式算出同一个数；按真实接触几何逐件模拟核对；反算；缺数据。"""

import itertools
import math
import random

import pytest

from engine.workholding import locerr as L
from engine.workholding import locjac as J
from engine.workholding.contacts import Contact, diamond_pin, round_pin

C = Contact.make
SRC = "测试"


def _plane_setup(name="S"):
    """长方体 3-2-1：底面三点、侧面（y = 0）两点、端面（x = 0）一点。"""
    cs = [C("b1", (10, 10, 0), (0, 0, 1)), C("b2", (90, 10, 0), (0, 0, 1)), C("b3", (50, 70, 0), (0, 0, 1)),
          C("s1", (20, 0, 20), (0, 1, 0)), C("s2", (80, 0, 20), (0, 1, 0)), C("e1", (0, 30, 20), (1, 0, 0))]
    return J.Setup(name, cs)


def test_plane_support_height_and_datum_mismatch():
    """平面定位：底面三个支承各 ±h，支承三角形内一点的高度变动 = 2h；例 2-4 的 ΔB（顶面为设计基准，S = 40 ± 0.14）= 0.28。"""
    s = _plane_setup()
    for b in ("b1", "b2", "b3"):
        s.locator(b, 0.01, "支承高度", SRC)
    rel = s.machined()
    m = J.measure(J.LOCATION, rel, [(50, 30, 40)], [(0, 0, 1)])
    assert J.evaluate(m, s.sources).error_mm == pytest.approx(0.02, rel=1e-9)
    # 例 2-4：支承理想，尺寸 A 从顶面量到加工面：A = z顶 − z加工；z顶 由 S 决定
    s2 = _plane_setup("T")
    sv = J.Source("S", J.INTERVAL, 0.14, "高度 S = 40 ± 0.14", "《机床夹具设计与应用实例》例 2-4")
    srcs = {**s2.sources, "S": sv}
    m = J.measure(J.LOCATION, s2.machined(), [(50, 30, 30)], [(0, 0, 1)], direct=[[{"S": (1.0,)}]])
    assert J.evaluate(m, srcs).error_mm == pytest.approx(L.datum_mismatch([L.Link("S", 40, 0.14, -0.14)]))


def _vblock(alpha, td, r=20.0):
    h = math.radians(alpha) / 2
    zc = r / math.sin(h)
    nl, nr = (0.0, math.cos(h), math.sin(h)), (0.0, -math.cos(h), math.sin(h))
    cs = []
    for x in (20.0, 80.0):
        for tag, n in (("L", nl), ("R", nr)):
            p = (x, -r * n[1], zc - r * n[2])
            cs.append(C(f"{tag}{int(x)}", p, n))
    cs += [C("end", (0, 0, zc), (1, 0, 0)), C("key", (50, 15, zc), (0, 0, 1))]
    s = J.Setup("V", cs)
    s.cylinder_size([k.name for k in cs[:4]], td / 2, "外圆直径", SRC)
    return s, zc


@pytest.mark.parametrize("alpha", [60, 90, 120])
def test_v_block_same_as_formula(alpha):
    td = 0.039
    s, zc = _vblock(alpha, td)
    x = s.torsor()        # 零件（工序基准）的移动：定位误差看工序基准本身，不取负
    for meas, k in (("center", 0.0), ("top", 0.5), ("bottom", -0.5)):
        m = J.measure(J.LOCATION, x, [(50, 0, zc)], [(0, 0, 1)], direct=[[{"V/直径": (k,)}]])
        assert J.evaluate(m, s.sources).error_mm == pytest.approx(L.v_block(td, alpha, meas), rel=1e-9), meas


def _two_pin_setup(length, r1, h2, name="S"):
    cs = [C("s1", (-20, -30, 0), (0, 0, 1)), C("s2", (-20, 30, 0), (0, 0, 1)), C("s3", (length + 20, 0, 0), (0, 0, 1))]
    rp = round_pin("P1", (0, 0, 5), (0, 0, 1))
    dp = diamond_pin("P2", (length, 0, 5), (0, 0, 1), (-length, 0, 0))
    s = J.Setup(name, cs + rp + dp)
    s.round_pin([rp[0].name, rp[1].name], r1, "圆柱销间隙", SRC)
    s.add(J.Source(f"{name}/P2", J.INTERVAL, h2, "削边销间隙", SRC), {dp[0].name: 1.0})
    return s


def test_two_pins_same_as_formula():
    hole, pin = (10, 0.015, 0), (10, -0.005, -0.014)
    x1, x2, length = L.pin_clearance(hole, pin), 0.03, 220.0
    s = _two_pin_setup(length, x1 / 2, x2 / 2)
    t = s.torsor()
    for x in (0.0, 80.0, 150.0, 220.0, 300.0, -50.0):
        perp = J.evaluate(J.measure(J.LOCATION, t, [(x, 0, 0)], [(0, 1, 0)]), s.sources).error_mm
        along = J.evaluate(J.measure(J.LOCATION, t, [(x, 0, 0)], [(1, 0, 0)]), s.sources).error_mm
        ref = L.two_pins_point(x, length, x1, x2)
        assert perp == pytest.approx(ref["perp"], rel=1e-9)
        assert along == pytest.approx(ref["along"], rel=1e-9)
    # 转角：半范围 (X1 + X2)/(2L)；教材用 arctan，与线性化相差 x²/3 量级
    rot = max(abs(m[5][0]) * s.sources[k].half_mm if len(m[5]) == 1 else math.hypot(*m[5]) * s.sources[k].half_mm
              for k, m in t.items())
    tot = sum(abs(m[5][0]) * s.sources[k].half_mm if len(m[5]) == 1 else math.hypot(*m[5]) * s.sources[k].half_mm
              for k, m in t.items())
    assert rot > 0
    assert math.degrees(tot) == pytest.approx(L.two_pins(length, hole, pin, x2)["rot_deg"], rel=1e-6)


def test_two_pins_exact_geometry_simulation():
    """逐件模拟：孔径、销径在公差带内随机，孔心偏向随机（圆柱销任意方向、削边销只在垂直方向），按两孔心的真实连线求转角。"""
    rng = random.Random(7)
    length = 220.0
    h1, p1 = (10, 0.015, 0), (10, -0.005, -0.014)
    h2, p2 = (10, 0.015, 0), (10, -0.030, -0.039)          # 削边销：间隙方向只在垂直于连线
    angles = []
    for _ in range(20000):
        d1 = rng.uniform(h1[0] + h1[2], h1[0] + h1[1]) - rng.uniform(p1[0] + p1[2], p1[0] + p1[1])
        d2 = rng.uniform(h2[0] + h2[2], h2[0] + h2[1]) - rng.uniform(p2[0] + p2[2], p2[0] + p2[1])
        th = rng.uniform(0, 2 * math.pi)
        c1 = (d1 / 2 * math.cos(th), d1 / 2 * math.sin(th))
        c2y = rng.uniform(-1, 1) * d2 / 2
        angles.append(math.atan2(c2y - c1[1], length - c1[0]))
    x1, x2 = L.pin_clearance(h1, p1), L.pin_clearance(h2, p2)
    s = _two_pin_setup(length, x1 / 2, x2 / 2)
    t = s.torsor()
    jac = 2 * sum(math.hypot(*m[5]) * s.sources[k].half_mm if len(m[5]) == 2 else abs(m[5][0]) * s.sources[k].half_mm
                  for k, m in t.items())
    span = max(angles) - min(angles)
    assert span <= jac * (1 + 1e-6)
    assert span >= 0.6 * jac      # 一批零件随机抽，碰不到全部极限；极限组合的精确核对见 test_two_setup_chain_against_rigid_geometry


def test_disc_not_square():
    """圆柱销间隙按圆算：斜 45° 方向的变动 = Xmax；按两个方向的区间（方）算会多 √2 倍。"""
    s = _two_pin_setup(200.0, 0.02, 0.0)
    m = J.measure(J.LOCATION, s.torsor(), [(0, 0, 0)], [J.unit_vec(1, 1, 0)])
    assert J.evaluate(m, s.sources).error_mm == pytest.approx(0.04, rel=1e-9)
    sq = _plane_setup("Q")
    cs = [C("b1", (10, 10, 0), (0, 0, 1)), C("b2", (90, 10, 0), (0, 0, 1)), C("b3", (50, 70, 0), (0, 0, 1))]
    rp = round_pin("P1", (0, 0, 5), (0, 0, 1))
    dp = diamond_pin("P2", (200, 0, 5), (0, 0, 1), (-200, 0, 0))
    sq = J.Setup("Q", cs + rp + dp)
    sq.locator(rp[0].name, 0.02, "方", SRC)
    sq.locator(rp[1].name, 0.02, "方", SRC)
    m = J.measure(J.LOCATION, sq.torsor(), [(0, 0, 0)], [J.unit_vec(1, 1, 0)])
    assert J.evaluate(m, sq.sources).error_mm == pytest.approx(0.04 * math.sqrt(2), rel=1e-9)


def test_same_setup_is_zero_and_free_dofs():
    """要素和基准同一次装夹加工：定位误差为 0。基准只有一根轴线时，沿轴移动不算误差。"""
    s = _two_pin_setup(200.0, 0.0145, 0.015)
    rel = J.t_add((1.0, s.machined()), (-1.0, s.machined()))
    m = J.measure(J.LOCATION_DIAMETER, rel, [(100, 50, 10), (100, 50, 60)], [(1, 0, 0), (0, 1, 0)])
    assert J.evaluate(m, s.sources).error_mm == pytest.approx(0, abs=1e-12)
    # 要素对“零件本身”（基准就是定位面、定位孔，不动）：沿 x 移动被基准（x 向轴线）放开
    t = s.machined()
    m_all = J.measure(J.LOCATION, t, [(0, 0, 0)], [(1, 0, 0)])
    m_free = J.measure(J.LOCATION, t, [(0, 0, 0)], [(1, 0, 0)], free=[J.translation((1, 0, 0))])
    assert J.evaluate(m_all, s.sources).error_mm > 0.02
    assert J.evaluate(m_free, s.sources).error_mm == pytest.approx(0, abs=1e-12)


def test_orientation_tilt():
    """垂直度（对定位底面）：底面支承 b1 高 h、其余不动，零件倾斜；孔轴两端（高 0、100）的偏移差 = 倾角 × 100。"""
    s = _plane_setup()
    s.locator("b1", 0.01, "支承高度", SRC)
    m = J.measure(J.ORIENTATION, s.machined(), [(50, 30, 0), (50, 30, 100)], [(1, 0, 0)])
    # b1 = (10, 10)、b2 = (90, 10)、b3 = (50, 70)：b1 抬高 0.01 → 平面 z = a·x + b·y + c，绕 y 的倾角 a = −0.01/80
    assert J.evaluate(m, s.sources).error_mm == pytest.approx(0.01 / 80 * 100, rel=1e-9)
    md = J.measure(J.ORIENTATION_DIAMETER, s.machined(), [(50, 30, 0), (50, 30, 100)], [(1, 0, 0), (0, 1, 0)])
    # 支承面梯度 (a, b)：a = −0.01/80；b3 与 b2 同高 → a·(50 − 90) + b·(70 − 10) = 0 → b = −0.01/120；Ø 带 = 100·√(a² + b²)
    assert J.evaluate(md, s.sources).error_mm == pytest.approx(100 * math.hypot(0.01 / 80, 0.01 / 120), rel=1e-6)


def test_sup2_against_vertex_enumeration():
    """二维偏移模的最大值：只有区间源时，最大值在各源取 ±h 的顶点上；方向细分的结果不小于、且极接近它。"""
    rng = random.Random(3)
    for _ in range(20):
        n = 5
        e1 = {f"s{i}": (rng.uniform(-1, 1),) for i in range(n)}
        e2 = {f"s{i}": (rng.uniform(-1, 1),) for i in range(n)}
        halfs = {f"s{i}": rng.uniform(0, 0.05) for i in range(n)}
        best = 0.0
        for signs in itertools.product((-1, 1), repeat=n):
            v1 = sum(sg * halfs[f"s{i}"] * e1[f"s{i}"][0] for i, sg in enumerate(signs))
            v2 = sum(sg * halfs[f"s{i}"] * e2[f"s{i}"][0] for i, sg in enumerate(signs))
            best = max(best, math.hypot(v1, v2))
        got = J._sup2(e1, e2, halfs)
        assert best <= got <= best * (1 + 2e-7)


def test_missing_data_and_inverse():
    cs = [C("s1", (-20, -30, 0), (0, 0, 1)), C("s2", (-20, 30, 0), (0, 0, 1)), C("s3", (220, 0, 0), (0, 0, 1))]
    rp = round_pin("P1", (0, 0, 5), (0, 0, 1))
    dp = diamond_pin("P2", (200, 0, 5), (0, 0, 1), (-200, 0, 0))
    s = J.Setup("S", cs + rp + dp)
    s.round_pin([rp[0].name, rp[1].name], 0.0145, "圆柱销间隙", SRC)
    s.add(J.Source("S/P2", J.INTERVAL, None, "削边销间隙", missing="削边销宽度 b 照标准表或样本"), {dp[0].name: 1.0})
    t = s.torsor()
    m = J.measure(J.LOCATION, t, [(100, 0, 0)], [(0, 1, 0)])
    ev = J.evaluate(m, s.sources)
    assert ev.error_mm is None and "削边销宽度" in ev.missing[0]
    # 沿连线方向削边销不起作用：缺它也算得出
    ev2 = J.evaluate(J.measure(J.LOCATION, t, [(100, 0, 0)], [(1, 0, 0)]), s.sources)
    assert ev2.error_mm == pytest.approx(0.029) and not ev2.missing
    # 反算：要 ΔD ≤ 0.03，削边销半间隙最大 h：0.0145·2·0.5 + h·2·0.5 ≤ 0.03 → h = 0.0155
    assert J.max_half(m, s.sources, "S/P2", 0.03) == pytest.approx(0.0155, rel=1e-9)
    assert J.max_half(m, s.sources, "S/P2", 0.01) is None          # 圆柱销一项就超了
    assert J.max_half(J.measure(J.LOCATION, t, [(100, 0, 0)], [(1, 0, 0)]), s.sources, "S/P2", 0.05) == math.inf
    with pytest.raises(ValueError):
        J.max_half(m, s.sources, "S/P1", 0.05)                     # 其余误差源缺数
    # 一起放：两源各占一半
    s.sources["S/P2"] = J.Source("S/P2", J.INTERVAL, 0.0, "削边销间隙", SRC)
    a = J.allocate(m, s.sources, ["S/P1", "S/P2"], 0.03)
    assert a["S/P1"] == pytest.approx(0.015, rel=1e-6) and a["S/P2"] == pytest.approx(0.015, rel=1e-6)


def test_setup_rejects_bad_layouts():
    cs = [C(f"b{i}", (i * 10, (i % 2) * 10, 0), (0, 0, 1)) for i in range(5)]
    with pytest.raises(ValueError):
        J.Setup("five", cs)
    with pytest.raises(ValueError):
        J.Setup("flat", cs + [C("b9", (5, 5, 0), (0, 0, 1))])      # 全是 z 向：不满秩
    s = _plane_setup()
    s.locator("b1", 0.01, "x", SRC)
    with pytest.raises(ValueError):
        s.locator("b1", 0.01, "x", SRC)                            # 重复
    with pytest.raises(ValueError):
        s.add(J.Source("d", J.DISC, 0.01, "x", SRC), {"b2": 1.0})   # 维数不对
    with pytest.raises(ValueError):
        J.Source("n", J.INTERVAL, None, "x")                        # 缺数据要写缺什么
    with pytest.raises(ValueError):
        J.Source("n", J.INTERVAL, 0.01, "x")                        # 有数据要写出处
    with pytest.raises(ValueError):
        J.measure(J.ORIENTATION, s.machined(), [(0, 0, 0)], [(1, 0, 0)])


def _ternary(f, lo, hi, n=200):
    for _ in range(n):
        a, b = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if f(a) <= f(b):
            hi = b
        else:
            lo = a
    return f((lo + hi) / 2)


def test_free_dof_bounds_against_exact_minimax():
    """自由度（沿 x 移动）由每个零件自己取最好的值：真值 = sup_u min_s max_点 ‖v + s·e_x‖。
    逐个顶点算真值（对 u 是凸的，最大值在顶点上；对 s 是凸的，三分法求最小），核对 下界 ≤ 真值 ≤ 报出的值。"""
    rng = random.Random(11)
    for _ in range(10):
        n = 4
        rows = []
        for _p in range(2):
            rows.append([{f"s{i}": (rng.uniform(-1, 1),) for i in range(n)} for _c in range(2)])
        halfs = {f"s{i}": rng.uniform(0.005, 0.03) for i in range(n)}
        srcs = {k: J.Source(k, J.INTERVAL, h, "x", SRC) for k, h in halfs.items()}
        basis = J._basis(rows, [[[1.0], [0.0]], [[1.0], [0.0]]], 1)
        m = J.Measure(J.LOCATION_DIAMETER, J._project(rows, basis), "", rows, basis)
        exact = 0.0
        for signs in itertools.product((-1, 1), repeat=n):
            v = [[sum(sg * halfs[f"s{i}"] * rows[p][c][f"s{i}"][0] for i, sg in enumerate(signs)) for c in range(2)]
                 for p in range(2)]
            exact = max(exact, _ternary(lambda s, v=v: max(math.hypot(v[p][0] + s, v[p][1]) for p in range(2)), -1, 1))
        exact *= 2
        ev = J.evaluate(m, srcs)
        assert ev.lower_mm <= exact * (1 + 1e-6)
        assert exact <= ev.error_mm * (1 + 1e-6)
        assert ev.lower_mm >= 0.7 * exact


def _two_setup_exact_range(length, r1, h2, q, d):
    """两道工序都用一面两销（圆柱销在原点、削边销在 (L, 0)）：按刚体平面运动精确算，
    第 S 道工序在机床上 q 点加工出的要素在零件上的位置 f = R(θ)⁻¹(q − c1)，θ = asin((c2 − c1y)/L)。返回 f 沿 d 的变动范围。"""
    vals = []
    for k in range(720):
        a = 2 * math.pi * k / 720
        c1 = (r1 * math.cos(a), r1 * math.sin(a))
        for c2 in (-h2, h2):
            th = math.asin((c2 - c1[1]) / length)
            x, y = q[0] - c1[0], q[1] - c1[1]
            f = (math.cos(th) * x + math.sin(th) * y, -math.sin(th) * x + math.cos(th) * y)
            vals.append(f[0] * d[0] + f[1] * d[1])
    return max(vals) - min(vals)


@pytest.mark.parametrize("d", [(0.0, 1.0), (1.0, 0.0), (0.6, 0.8)])
def test_two_setup_chain_against_rigid_geometry(d):
    """像机壳 C7：要素在工序 B、基准在工序 A，两道工序各自的销间隙独立；远处一点（离圆柱销 316 mm、销距 75.8 mm）。
    雅可比法（线性化）与刚体精确几何的变动范围相差 < 0.5 %，且两道工序的量相加。"""
    length, r1, h2 = 75.8, 0.012, 0.006
    q = (-310.0, -60.0)
    sa, sb = _two_pin_setup(length, r1, h2, "A"), _two_pin_setup(length, r1, h2, "B")
    rel = J.t_add((1.0, sb.machined()), (-1.0, sa.machined()))
    m = J.measure(J.LOCATION, rel, [(q[0], q[1], 0.0)], [(d[0], d[1], 0.0)])
    jac = J.evaluate(m, {**sa.sources, **sb.sources}).error_mm
    exact = 2 * _two_setup_exact_range(length, r1, h2, q, d)
    assert jac == pytest.approx(exact, rel=5e-3)
