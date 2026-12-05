"""程序输出圆弧（ADR-0180）：折线拟合成圆弧、FreeCAD 真圆弧照写、各家族写法回读与仿真一致、舍入后起终点半径差、发格 / NUM 拒绝。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis import cam
from analysis.cam import arcfit, post, postcfg, posttrial, sim
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)


def _poly(cx, cy, R, a0, a1, n, z=-1.0, f=500.0):
    return [{"t": "feed", "x": cx + R * math.cos(a0 + (a1 - a0) * k / n), "y": cy + R * math.sin(a0 + (a1 - a0) * k / n), "z": z, "f": f}
            for k in range(1, n + 1)]


def _n_for(R, sweep, sag=0.001):
    return max(4, math.ceil(abs(sweep) / (2 * math.acos(1 - sag / R))))


@pytest.mark.parametrize("R", [5.0, 50.0, 500.0])
@pytest.mark.parametrize("deg", [10, 170, 180, -120, 360])
def test_fit_recovers_known_circles(R, deg):
    """已知圆的折线（弦高 0.001）拟合回原圆：每段圆弧的圆心、半径与原圆差 ≤ 允差；原折线每点到所在圆弧的距离 ≤ 允差；360° 拆成两段以上"""
    sw = math.radians(deg)
    mv = [{"t": "rapid", "x": 20 + R, "y": 10.0, "z": -1.0}] + _poly(20, 10, R, 0, sw, _n_for(R, sw))
    out = arcfit.fit(mv)
    arcs = [m for m in out if m["t"] == "arc"]
    assert arcs and len(out) <= max(3, len(mv) / 3)
    for a in arcs:
        assert math.hypot(a["cx"] - 20, a["cy"] - 10) <= arcfit.FIT_TOL_MM * 5
        assert a["cw"] == (deg < 0)
    assert len(arcs) >= (2 if abs(deg) > 180 else 1)
    pts = np.array([(m["x"], m["y"]) for m in mv])
    assert np.abs(np.hypot(pts[:, 0] - 20, pts[:, 1] - 10) - R).max() < 1e-9


def test_lines_corners_and_s_shapes_stay_lines():
    """直线、拐角、S 形（两段反向圆弧接在一起）不拟合成跨拐点的圆弧"""
    line = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 0.0}] + [{"t": "feed", "x": float(k), "y": 0.0, "z": 0.0, "f": 1.0} for k in range(1, 30)]
    assert arcfit.fit(line) == line
    corner = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 0.0}] + [{"t": "feed", "x": float(k), "y": 0.0, "z": 0.0, "f": 1.0} for k in range(1, 6)] \
        + [{"t": "feed", "x": 5.0, "y": float(k), "z": 0.0, "f": 1.0} for k in range(1, 6)]
    assert all(m["t"] != "arc" for m in arcfit.fit(corner))
    s = [{"t": "rapid", "x": 10.0, "y": 0.0, "z": 0.0}] + _poly(0, 0, 10, 0, math.pi / 2, 40, z=0.0) + _poly(0, 20, 10, -math.pi / 2, -math.pi, 40, z=0.0)
    out = arcfit.fit(s)
    arcs = [m for m in out if m["t"] == "arc"]
    assert len(arcs) >= 2 and {a["cw"] for a in arcs} == {False, True}


def test_fit_keeps_tolerance_against_original_points():
    """随机扰动 ±0.0008 的圆（模拟三维精加工的折线）：拟合出的每段圆弧，覆盖的原折线每点到圆弧的距离 ≤ 允差"""
    rng = np.random.default_rng(3)
    mv = [{"t": "rapid", "x": 30.0, "y": 0.0, "z": -2.0}]
    for m in _poly(0, 0, 30, 0, math.pi, 400, z=-2.0):
        m["x"] += rng.uniform(-8e-4, 8e-4)
        m["y"] += rng.uniform(-8e-4, 8e-4)
        mv.append(m)
    out = arcfit.fit(mv)
    pos, k = (mv[0]["x"], mv[0]["y"]), 1
    for m in out[1:]:
        if m["t"] == "arc":
            while k < len(mv) and (mv[k]["x"], mv[k]["y"]) != (m["x"], m["y"]):
                d = abs(math.hypot(mv[k]["x"] - m["cx"], mv[k]["y"] - m["cy"]) - math.hypot(pos[0] - m["cx"], pos[1] - m["cy"]))
                assert d <= 2 * arcfit.FIT_TOL_MM
                k += 1
        else:
            k += 1
        pos = (m["x"], m["y"])


def test_freecad_exact_arc_written_as_true_arc():
    """FreeCAD 的 G2 整圆（标了 arc）：按真圆心写，拆成两段 180°，分点在真圆上"""
    from types import SimpleNamespace as C

    from freecad_addon.fc.cam_fc import commands_to_moves

    cmds = [C(Name="G0", Parameters={"X": 30.0, "Y": 10.0, "Z": 15.0}), C(Name="G1", Parameters={"Z": 8.0, "F": 5.0}),
            C(Name="G2", Parameters={"X": 30.0, "Y": 10.0, "Z": 8.0, "I": -10.0, "J": 0.0, "F": 5.0})]
    mv = commands_to_moves(cmds, 10.0)
    out = arcfit.fit(mv)
    arcs = [m for m in out if m["t"] == "arc"]
    assert len(arcs) == 2 and all(a["cw"] and (a["cx"], a["cy"]) == (20.0, 10.0) for a in arcs)
    assert math.hypot(arcs[0]["x"] - 20, arcs[0]["y"] - 10) == pytest.approx(10.0, abs=1e-12)


def test_ij_from_written_start_keeps_radius_error_small():
    """I J 相对写出来的起点：舍入后起点、终点到写出圆心的半径差 ≤ √2 · 0.0005 · 2"""
    rng = np.random.default_rng(1)
    for _ in range(500):
        cx, cy, R = rng.uniform(-100, 100), rng.uniform(-100, 100), rng.uniform(0.5, 300)
        a0, a1 = rng.uniform(0, 6.28), rng.uniform(0, 6.28)
        s = (cx + R * math.cos(a0), cy + R * math.sin(a0))
        e = {"x": cx + R * math.cos(a1), "y": cy + R * math.sin(a1), "cx": cx, "cy": cy}
        i, j = arcfit.ij(e, s, post.num)
        xs, ys = float(post.num(s[0])), float(post.num(s[1]))
        xe, ye = float(post.num(e["x"])), float(post.num(e["y"]))
        c = (xs + float(i), ys + float(j))
        assert abs(math.hypot(xs - c[0], ys - c[1]) - math.hypot(xe - c[0], ye - c[1])) <= 2 * math.sqrt(2) * 0.0005 + 1e-9


def _arc_prog():
    p = posttrial.mill_program()
    circ = [{"t": "rapid", "x": 70.0, "y": 30.0, "z": 5.0}, {"t": "feed", "x": 70.0, "y": 30.0, "z": -2.0, "f": 200.0}] \
        + _poly(50, 30, 20, 0, 2 * math.pi, _n_for(20, 2 * math.pi), z=-2.0, f=600.0) + [{"t": "rapid", "x": 70.0, "y": 30.0, "z": 5.0}]
    p["ops"] = [{**p["ops"][0], "title": "圆槽", "moves": circ}]
    return p


def _run(post_id):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": _arc_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": posttrial.MSIM_MILL, "post": post_id})
    return r["data"]["programs"][0]


@pytest.mark.parametrize(("family", "word"), [("fanuc", "G03 X"), ("siemens", "G3 X"), ("heidenhain", "CC X")])
def test_release_with_arcs_reads_back(posts_dir, family, word):  # noqa: F811
    """打开 arcs：正式程序写圆弧（逆时针：FANUC G03 / 西门子 G3 / 海德汉 CC + C DR+），回读与仿真一致才出程序；程序比不开 arcs 短很多"""
    posts_dir(f"{family[:3]}-arc", family=family, kinds=("mill",), arcs={"enabled": True})
    posts_dir(f"{family[:3]}-noarc", family=family, kinds=("mill",), arcs={"enabled": False})
    on, off = _run(f"{family[:3]}-arc"), _run(f"{family[:3]}-noarc")
    for p in (on, off):
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert word in on["release"]["text"] and word not in off["release"]["text"]
    assert len(on["release"]["text"].splitlines()) < len(off["release"]["text"].splitlines()) - 100
    assert not [c for c in on["checks"] if "圆" in c["text"] and c["level"] in ("error", "warn")]


@pytest.mark.parametrize("fam", ["fagor", "num"])
def test_fagor_num_arcs_refused(fam):
    with pytest.raises(postcfg.PostConfigError, match="圆弧写法还没做"):
        postcfg.check({"format": "cam-post/1", "id": "x", "name": "x", "family": fam, "kinds": ["mill"], "source": "测试",
                       "arcs": {"enabled": True}})


def test_sim_arc_split_by_sag():
    """仿真读 R500 的 90° 圆弧：拆成的直线段弦高 ≤ 0.001 mm（以前固定 3°，弦高 0.17 mm）"""
    mach = cam.machines.get("EX-VMC")
    g = "%\nO1\nG21 G17 G90 G94\nT1 M06\nG54\nS3000 M03\nG00 X500. Y0. Z5.\nG01 Z-1. F300.\nG03 X0. Y500. I-500. J0.\nG00 Z5.\nM30\n%\n"
    ms = [m for m in sim.parse(g, mach)["moves"] if m.get("arc")]
    worst = max(500 - math.hypot((m["a"][0] + m["b"][0]) / 2, (m["a"][1] + m["b"][1]) / 2) for m in ms)
    assert worst <= 0.001 + 1e-9


def test_merge_collinear_points():
    """同一行上按固定间距取的共线点合并成一段；拐角、回头、偏离 > 允差的点保留"""
    mv = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 0.0}] + [{"t": "feed", "x": k * 0.5, "y": 0.0, "z": 0.0, "f": 1.0} for k in range(1, 41)] \
        + [{"t": "feed", "x": 20.0, "y": k * 0.5, "z": -k * 0.05, "f": 1.0} for k in range(1, 11)]
    out = arcfit.merge_lines(mv)
    assert [(m["x"], m["y"], m["z"]) for m in out[1:]] == [(20.0, 0.0, 0.0), (20.0, 5.0, -0.5)]
    bump = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 0.0}, {"t": "feed", "x": 1.0, "y": 0.003, "z": 0.0, "f": 1.0},
            {"t": "feed", "x": 2.0, "y": 0.0, "z": 0.0, "f": 1.0}]
    assert len(arcfit.merge_lines(bump)) == 3                                        # 偏 0.003 > 0.002：不合并
    back = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 0.0}, {"t": "feed", "x": 2.0, "y": 0.0, "z": 0.0, "f": 1.0},
            {"t": "feed", "x": 1.0, "y": 0.0, "z": 0.0, "f": 1.0}]
    assert len(arcfit.merge_lines(back)) == 3                                        # 回头：不合并
    feeds = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 0.0}, {"t": "feed", "x": 1.0, "y": 0.0, "z": 0.0, "f": 1.0},
             {"t": "feed", "x": 2.0, "y": 0.0, "z": 0.0, "f": 2.0}]
    assert len(arcfit.merge_lines(feeds)) == 3                                       # 进给不同：不合并
