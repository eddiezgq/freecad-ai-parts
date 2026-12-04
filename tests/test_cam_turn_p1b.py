"""M49 P1 包 B：车削余量与 G71（书 6 章①③④⑤、7 章①②③，附带 7 章④）——留余量按 G71 的平移、
二型轮廓的凹槽分层且不出一型 G71、G71 粗精车刀刀尖圆弧不同时提示、G71 不多走一层空刀、
轴肩根部带圆角不扎刀、凹处容不下刀尖圆弧时提示且不过切、外凸拐角不切进顶点。"""

from __future__ import annotations

import itertools
import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import paths as P
from tests.verification import record

L_TURN = 180.0


def _arc(cz, cr, R, a0, a1, n=12):
    """圆弧点 [(z, d)]：圆心 (cz, 半径 cr)、半径 R，角度从 a0 到 a1（度，0 = +Z、90 = 半径变大一侧）"""
    return [(cz + R * math.cos(math.radians(a0 + (a1 - a0) * k / n)), 2 * (cr + R * math.sin(math.radians(a0 + (a1 - a0) * k / n))))
            for k in range(n + 1)]


def _part_b():
    """书 6 章件 B：Ø30 → 往下 30° → Ø22 → R3 → 60° → Ø32（凹槽深 4）；本次装夹的轮廓 [(z, d)]"""
    pts = [(0.0, 30.0), (-10.0, 30.0)]
    z = -10.0 - 4 / math.tan(math.radians(30))
    pts += [(z, 22.0), (z - 6, 22.0)]
    z -= 6 + 5 / math.tan(math.radians(60))
    pts += [(z, 32.0), (z - 10, 32.0)]
    return pts


def _fillet_shaft():
    """书 7 章外圆试件：Ø30 → 轴肩根部 R2 → 端面 → 外缘 R3 → Ø40"""
    prof = [(0.0, 30.0)] + _arc(-18, 17, 2, -90, -180)
    prof += [(-20.0, 34.0)] + _arc(-23, 17, 3, 0, 90)[1:] + [(-40.0, 40.0)]
    return P.simplify(prof)


def _setup(prof, tool1="TR-CNMG", tool2="TR-CNMG", stock=44, **extra):
    """本次装夹轮廓 [(z, d)] → cam.run 的车削作业（profile 按从左端量的 t）"""
    L = -prof[-1][0]
    tl = [[round(L + z, 6), d] for z, d in reversed(prof)]
    st = {"mode": "turn", "machine": "EX-LATHE", "profile": tl, "stock_d_mm": stock,
          "machine_sim": {"tools": {"1": {"tool": tool1, "length_mm": L_TURN}, "2": {"tool": tool2, "length_mm": L_TURN}},
                          "work_offset_mm": [0, 0, 90]}, **extra}
    r = cam.run(st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


def _sweep(moves, r_eps, zs, stock_d):
    """车刀刀尖圆弧（假想刀尖 + (rε, rε) 为圆心）沿进给段扫过：每段最多切多深（半径）、最后的毛坯半径、快移有没有切到料"""
    mat = np.full(len(zs), stock_d / 2)
    worst, rapid_hit, prev = 0.0, 0.0, None
    for m in moves:
        if m["t"] not in ("rapid", "feed"):
            continue
        p = (m["z"], m["x"] / 2)
        if prev is not None:
            ca, cb = (prev[0] + r_eps, prev[1] + r_eps), (p[0] + r_eps, p[1] + r_eps)
            new = mat.copy()
            for t in np.linspace(0, 1, max(2, int(math.hypot(cb[0] - ca[0], cb[1] - ca[1]) / 0.005) + 1)):
                cz, cr = ca[0] + (cb[0] - ca[0]) * t, ca[1] + (cb[1] - ca[1]) * t
                dz = zs - cz
                k = np.abs(dz) <= r_eps
                new[k] = np.minimum(new[k], np.maximum(cr - np.sqrt(r_eps * r_eps - dz[k] ** 2), 0.0))
            cut = float((mat - new).max())
            if m["t"] == "rapid":
                rapid_hit = max(rapid_hit, cut)
            else:
                worst, mat = max(worst, cut), new
        prev = p
    return worst, mat, rapid_hit


def test_allowance_is_g71_translation():
    """6 章③：留余量 = G71 的 (W, U) 平移、右端裁到 Z0。85° 陡锥上的法向余量 W·sin α + U/2·cos α，展开与 G71 两种模式一样"""
    a = math.radians(85)
    prof = [(0.0, 20.0), (-10.0, 20.0), (-10 - 5 / math.tan(a), 30.0), (-30.0, 30.0)]
    tgt = P.with_allowance(prof, 0.3, 0.1)
    assert tgt[0] == (0.0, 20.6) and tgt[1:] == [(z + 0.1, d + 0.6) for z, d in prof[1:]]
    blocks = [(prof[0][1], 2.0)] + [(d, z) for z, d in prof]
    g71 = [(z + 0.1, x + 0.6) for x, z in blocks][1:]                          # G71 的偏移轮廓（去掉 ns 段）
    assert g71[1:] == tgt[1:]
    (z1, r1), (z2, r2) = (prof[1][0], prof[1][1] / 2), (prof[2][0], prof[2][1] / 2)
    nz, nr = -(r2 - r1), (z2 - z1)
    L = math.hypot(nz, nr)
    normal = abs((tgt[1][0] - z1) * nz + (tgt[1][1] / 2 - r1) * nr) / L        # 留余量的锥面离零件锥面的法向距离
    want = 0.1 * math.sin(a) + 0.3 * math.cos(a)
    record(("85° 陡锥留余量的法向距离 W·sin α + U/2·cos α", "Normal allowance on an 85° cone W·sin α + U/2·cos α"), normal, want, tol=1e-9, rel=False, unit="mm",
           formula="书定理 6.4.1：平移的法向余量")
    assert normal == pytest.approx(want, abs=1e-9) and normal > 0.1          # 原来逐点移只有 0.026（书表 6.4.1：0.044 量级）


def test_profile_type_and_type2_layers_respect_ap():
    """6 章①：件 B 是二型；展开的分层凹槽里也一层一层下，每段最多切 ap，不切进留余量的轮廓，快移不碰料"""
    b = _part_b()
    assert P.profile_type(b) == 2 and P.profile_type([(0, 20), (-5, 20), (-5, 30), (-9, 30)]) == 1
    assert P.pocket_z(b) == pytest.approx(-10.0)
    ap, rn = 2.5, 0.8
    mv = P.turn_rough(b, 34.0, ap, 0.25, 0.5, 0.1, nose_r=rn)
    assert "二型轮廓" in mv[0]["text"]
    zs = np.linspace(0.5, b[-1][0] - 0.5, 6000)
    worst, mat, rapid_hit = _sweep(mv, rn, zs, 34.0)
    left = mat - np.array([P.d_at(b, z) / 2 for z in zs])
    record(("二型件 B 展开分层每段最大切深 ≤ ap", "Type II part B layered roughing, max cut per move ≤ ap"), worst, ap, tol=1e-3, rel=False, unit="mm",
           formula="书命题 6.5.2")
    assert worst <= ap + 1e-3 and rapid_hit < 1e-3
    assert left.min() > 0.4 and left.max() < 0.8                 # 处处留了余量（径向 0.5、轴向 0.1 的平移），凹槽底也车到了


def test_g71_not_written_for_type2_contour():
    """6 章①：选了固定循环、轮廓有凹槽——不出一型 G71 / G70，粗精车按展开的直线段出，检查清单说明；一型轮廓照出 G71"""
    p = _setup(_part_b(), tool1="TR-VNMG", tool2="TR-VNMG", stock=36, cycles=True, post="fanuc")
    assert "G71" not in p["gcode"] and "G70" not in p["gcode"]
    assert any("不出 G71 / G70 固定循环" in c["text"] for c in p["checks"])
    assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
    one = _setup([(0.0, 30.0), (-15.0, 30.0), (-15.0, 36.0), (-30.0, 36.0)], stock=40, cycles=True, post="fanuc")
    assert "G71" in one["gcode"] and not any("不出 G71" in c["text"] for c in one["checks"])


def test_g71_rough_and_finish_nose_radius_differ_warns():
    """6 章④：G71 粗车沿精车刀补偿后的轮廓走；粗车刀 CNMG R0.8、精车刀 VNMG R0.4 → 提示斜面上多留 (0.8 − 0.4)(√2 − 1)"""
    p = _setup([(0.0, 30.0), (-15.0, 30.0), (-20.0, 36.0), (-30.0, 36.0)], tool1="TR-CNMG", tool2="TR-VNMG", stock=40,
               cycles=True, post="fanuc")
    w = [c["text"] for c in p["checks"] if "G71 粗车按精车刀" in c["text"]]
    assert w and "多留" in w[0] and f"{0.4 * (math.sqrt(2) - 1):.3f}" in w[0], w


def test_g71_has_no_empty_last_layer():
    """6 章⑤：右端倒角 + 刀尖圆弧 R0.4 + W0.1，平移后轮廓起点在 Z0 左边一点；最后一层不再停在轮廓起点上空走"""
    prof = [(0.0, 18.0), (-1.0, 20.0), (-10.0, 20.0), (-15.0, 30.0), (-30.0, 30.0)]
    blocks = [(P.nose_comp(prof, 0.4)[0][1], 2.0)] + [(d, z) for z, d in P.nose_comp(prof, 0.4)]
    mv = P.g71_expand(blocks, 34.0, 2.0, 2.5, 0.5, 1.0, 0.1, 0.3)
    start = blocks[1][1] + 0.1
    stops = [m["z"] for i, m in enumerate(mv[:-1])                      # 每层：进给到 zstop，接着 45° 退刀
             if m["t"] == "feed" and mv[i + 1]["t"] == "feed" and mv[i + 1]["x"] == pytest.approx(m["x"] + 1.0)]
    assert len(stops) == 3 and all(z < start - 1e-3 for z in stops), (start, stops)       # 34 → 29 → 24 → 19，不再有 Ø18.77 那一层


def test_filleted_shoulder_root_does_not_gouge():
    """7 章①：轴肩根部 R2、外缘 R3 的外圆试件，缺省流程（不用固定循环）不扎刀：结论没有错误，仿真没有过切"""
    prof = _fillet_shaft()
    tgt = P.with_allowance(prof, 0.5, 0.1)
    assert all(z1 <= z0 + 1e-12 for (z0, _), (z1, _) in itertools.pairwise(tgt))
    c, _pts, at = P._nose_centers(tgt, 0.8)
    gap, _ = P._poly_gap(c, [(z, d / 2) for z, d in prof])
    record(("轴肩根部 R2：粗车最后一刀圆心到零件 ≥ rε + 轴向余量", "Shoulder root R2: last rough pass center-to-part ≥ rε + axial allowance"), gap, 0.9, tol=0.05,
           rel=False, unit="mm", formula="书附录 F.7.3 第 1 条")
    assert at is None and gap >= 0.8 + 0.1 - 1e-6                    # 圆心到零件 ≥ rε + 余量（R2 > rε，不用包络）
    p = _setup(prof)
    assert not [c["text"] for c in p["checks"] if c["level"] == "error"] and p["sim"]["dev_min_mm"] > -0.01
    with pytest.raises(P.CamError, match="往右回走"):
        P.turn_rough([(0.0, 20.0), (-5.0, 20.0), (-4.0, 26.0), (-10.0, 26.0)], 30.0, 2.0, 0.3)


@pytest.mark.parametrize(("kind", "prof"), [
    ("groove", [(0.0, 32.0), (-10.0, 32.0), (-10.0, 30.0), (-11.2, 30.0), (-11.2, 32.0), (-20.0, 32.0)]),
    ("fillet", P.simplify([(0.0, 30.0), (-10.0, 30.0)] + _arc(-10, 15.5, 0.5, -90, -180, 8)[1:] + [(-10.5, 40.0), (-20.0, 40.0)])),
])
def test_concave_too_small_for_nose_reported_and_not_gouged(kind, prof):
    """7 章②：槽宽 1.2 < 2rε、根部 R0.5 < rε（rε 0.8）——圆心按包络走，离零件不小于 rε；检查清单说车出来是 R0.8"""
    c, pts, at = P._nose_centers(prof, 0.8)
    assert at is not None and P._poly_gap(c, pts)[0] >= 0.8 - 1e-6
    notes = P.nose_fit_notes(prof, 0.8)
    assert notes and "R0.8" in notes[0]
    assert not P.nose_fit_notes(P.simplify([(0.0, 30.0), (-10.0, 30.0)] + _arc(-10, 16, 1.0, -90, -180, 8)[1:] + [(-11.0, 40.0), (-20.0, 40.0)]), 0.8)


def test_convex_corner_vertex_not_cut():
    """7 章③：外凸拐角 10°…90°，外切折线的圆心到顶点 ≥ rε（原内接弦切进 rε(1 − cos 5°)）；20° 不多出一段"""
    worst = math.inf
    for th in (10, 20, 30, 45, 60, 90):
        a = math.radians(th)
        prof = [(0.0, 20.0), (-5 * math.cos(a), 20 + 10 * math.sin(a)), (-15.0, 20 + 10 * math.sin(a))]
        c, pts, _ = P._nose_centers(prof, 0.8)
        cc = np.asarray(c)
        worst = min(worst, float(P._seg_dist(np.asarray([pts[1]]), cc[:-1], cc[1:]).min()))
        if th == 20:
            assert len(c) == 2 + 2 + 2                                # 两段外切折线：起点、2 个折点、s0、s1
    record(("外凸拐角外切折线：圆心到顶点最小距离 = rε", "Convex corner circumscribed polyline: min center-to-vertex distance = rε"), worst, 0.8, tol=1e-9,
           rel=False, unit="mm", formula="书程序 7.4.1")
    assert worst >= 0.8 - 1e-9
