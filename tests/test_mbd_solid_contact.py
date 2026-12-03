"""实体对实体接触（ADR-0169，对标 Adams 1.13）的标准题。不联网、不调用 LLM。

参考值（手算）：
- 方块平放在实体底板上，只能竖直移动：四个底角各压进 δ，Σ k·δ^e = m·g → δ = (m·g / (4k))^(1/e)
- 方块放在不凸的 L 形实体的台阶上（凹角那边没有材料）：同上——凸包法会把凹角当成实体，算出来就错
- 方块从高 h 落到实体底板上（恢复系数 e_r）：反弹速度 = e_r·√(2gh)
- Hertz：实心球落到实体底板上，最大压入 (5mv²/4k)^(2/5)（与 test_mbd_dae_d3 的平面同一题）
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.mbd.dae import contact as C
from analysis.mbd.dae import run as R

G = 9.81
BOX_F = [[0, 2, 1], [1, 2, 3], [4, 5, 6], [5, 7, 6], [0, 1, 4], [1, 5, 4], [2, 6, 3], [3, 6, 7], [0, 4, 2], [2, 4, 6],
         [1, 3, 5], [3, 7, 5]]


def box_mesh(x0, y0, z0, x1, y1, z1):
    v = [[x, y, z] for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
    return v, [list(f) for f in BOX_F]


def extrude(poly, z0, z1):
    """平面多边形（逆时针，可不凸）沿 z 拉伸成闭合三角网格；顶、底面用耳切法三角化"""
    n = len(poly)
    v = [[x, y, z0] for x, y in poly] + [[x, y, z1] for x, y in poly]
    idx, tris = list(range(n)), []
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    while len(idx) > 3:
        for k in range(len(idx)):
            i, j, l = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
            if cross(poly[i], poly[j], poly[l]) <= 0:
                continue
            if any(m not in (i, j, l) and cross(poly[i], poly[j], poly[m]) >= 0 and cross(poly[j], poly[l], poly[m]) >= 0
                   and cross(poly[l], poly[i], poly[m]) >= 0 for m in idx):
                continue
            tris.append((i, j, l))
            idx.pop(k)
            break
    tris.append(tuple(idx))
    f = [[c + n, b + n, a + n][::-1] for a, b, c in tris]          # 顶面朝上（逆时针）
    f += [[a, c, b] for a, b, c in tris]                            # 底面朝下
    for i in range(n):
        j = (i + 1) % n
        f += [[i, j, j + n], [i, j + n, i + n]]
    return v, f


def model(bodies, joints, geometries, contacts, analysis, gravity=(0, 0, -9810)):
    return {"format": "mbd-model/1", "name": "solid", "bodies": bodies, "joints": joints, "forces": [], "motions": [],
            "geometries": geometries, "contacts": contacts, "analysis": analysis, "gravity_mm_s2": list(gravity)}


def cube_on(base_geo, m=1.0, k=1000.0, e=1.0, z0=0.0, xy=(0.0, 0.0), damping=2.0, rest=None, height=0.0,
            analysis=None, v0=None, gravity=(0, 0, -9810)):
    """20 mm 方块（底面在 z0 + height），只能沿 Z 移动；base_geo 是机架上的实体"""
    x, y = xy
    zc = z0 + height + 10
    cube_v, cube_f = box_mesh(x - 10, y - 10, z0 + height, x + 10, y + 10, z0 + height + 20)
    c = {"id": "c", "geometry_i": "base", "geometry_j": "cube", "stiffness_n_per_mm": k, "exponent": e,
         "damping_n_s_per_mm": damping, "penetration_mm": 0.01}
    if rest is not None:
        c["restitution"] = rest
    body = {"id": "cube", "mass_kg": m, "cm_mm": [x, y, zc], "inertia_kg_m2": {"ixx": 1e-4, "iyy": 1e-4, "izz": 1e-4}}
    if v0 is not None:
        body["v0_mm_s"] = [0, 0, v0]
    return model([body],
                 [{"id": "slide", "type": "translational", "body_i": "ground", "body_j": "cube", "point_mm": [x, y, zc],
                   "axis": [0, 0, 1]}],
                 [base_geo, {"id": "cube", "type": "solid", "body": "cube", "vertices_mm": cube_v, "faces": cube_f}],
                 [c], analysis or {"type": "static"}, gravity)


def test_cube_resting_on_a_solid_plate_carries_mg_on_four_corners():
    v, f = box_mesh(-50, -50, -20, 50, 50, 0)
    m, k = 1.0, 1000.0
    data, _ = R.run_model(cube_on({"id": "base", "type": "solid", "body": "ground", "vertices_mm": v, "faces": f}, m=m, k=k))
    dz = data["bodies"]["cube"]["cm_mm"][-1][2] - 10
    assert -dz == pytest.approx(m * G / (4 * k), rel=1e-6)           # e = 1：δ = mg/(4k)
    assert sum(data["contacts"]["c"]["normal_force_n"][-1:]) == pytest.approx(m * G, rel=1e-6)


def test_cube_on_the_step_of_a_non_convex_l_solid():
    """L 形（不凸）：台阶面 z = 0，凹角上方是空的；方块放在台阶上，只碰台阶面，不该被“凹角”顶住"""
    poly = [(-60, -40), (60, -40), (60, 40), (20, 40), (20, 0), (-60, 0)]   # 平面图是 L（逆时针）
    v, f = extrude(poly, -20, 0)
    m, k = 1.0, 1000.0
    base = {"id": "base", "type": "solid", "body": "ground", "vertices_mm": v, "faces": f}
    data, _ = R.run_model(cube_on(base, m=m, k=k, xy=(-30, -20)))
    dz = data["bodies"]["cube"]["cm_mm"][-1][2] - 10
    assert -dz == pytest.approx(m * G / (4 * k), rel=1e-6)
    # 方块放进 L 的凹角（x < 20、y > 0 那块空着，底面低于台阶面 5 mm）：包围盒重叠但没碰到材料，不受力；凸包法会把那里当实体
    data, _ = R.run_model(cube_on(base, m=m, k=k, xy=(-20, 20), height=-5.0,
                                  analysis={"type": "dynamic", "end_time_s": 0.01, "output_steps": 10}))
    assert max(data["contacts"]["c"]["normal_force_n"]) == 0.0


def test_cube_hitting_a_solid_plate_rebounds_with_the_coefficient_of_restitution():
    """方块以 v 平着撞实体底板（四个角同时着地，不计重力——重力在接触的约 0.3 ms 里还会减掉 g·t）：反弹速度 = e_r·v"""
    v, f = box_mesh(-50, -50, -20, 50, 50, 0)
    v_in = math.sqrt(2 * G * 5.0 / 1000) * 1000                      # 从 5 mm 高落下时的速度
    for er in (0.6, 0.9):
        md = cube_on({"id": "base", "type": "solid", "body": "ground", "vertices_mm": v, "faces": f}, m=1.0, k=1e5, e=1.5,
                     rest=er, height=0.5, v0=-v_in, gravity=(0, 0, 0),
                     analysis={"type": "dynamic", "end_time_s": 0.006, "output_steps": 600, "rtol": 1e-10, "atol": 1e-13})
        data, _ = R.run_model(md)
        vz = np.array([x[2] for x in data["bodies"]["cube"]["v_mm_s"]])
        assert vz[-1] == pytest.approx(er * v_in, rel=2e-3)


def test_solid_must_be_closed_and_outward():
    v, f = box_mesh(0, 0, 0, 10, 10, 10)
    with pytest.raises(C.ContactError, match="不闭合"):
        C.Solid("s", -1, np.array(v), f[:-1])
    with pytest.raises(C.ContactError, match="朝外"):
        C.Solid("s", -1, np.array(v), [t[::-1] for t in f])
    s = C.Solid("s", -1, np.array(v) / 1000, f, spacing=0.004)
    assert len(s.s) == 8 + 12 * 2 + 6 * 3                             # 12 条棱（10 mm）各 2 点，6 条面对角线（14.1 mm）各 3 点


def test_winding_number_inside_outside():
    v, f = extrude([(-60, -40), (60, -40), (60, 40), (20, 40), (20, 0), (-60, 0)], -20, 0)
    v, f = np.array(v, float), np.array(f)
    w = C._winding(np.array([[0, -20, -10], [40, 20, -10], [40, 20, 5], [-50, 20, -10]], float), v, f)
    assert w == pytest.approx([1, 1, 0, 0], abs=1e-9)


def test_hertz_ball_on_a_solid_plate():
    """球（R 10 mm、0.1 kg）以 1 m/s 撞实体底板：最大压入 (5mv²/4k)^(2/5)，无阻尼回弹速度 = 来时速度（Johnson §11.4）"""
    v, f = box_mesh(-50, -50, -20, 50, 50, 0)
    m, Rr, vin, k = 0.1, 10.0, 1000.0, 1e5
    md = model([{"id": "ball", "mass_kg": m, "cm_mm": [0, 0, Rr + 0.5], "v0_mm_s": [0, 0, -vin],
                 "inertia_kg_m2": {"ixx": 4e-6, "iyy": 4e-6, "izz": 4e-6}}], [],
               [{"id": "base", "type": "solid", "body": "ground", "vertices_mm": v, "faces": f},
                {"id": "s", "type": "sphere", "body": "ball", "center_mm": [0, 0, Rr + 0.5], "radius_mm": Rr}],
               [{"id": "c", "geometry_i": "base", "geometry_j": "s", "stiffness_n_per_mm": k, "exponent": 1.5,
                 "damping_n_s_per_mm": 0.0, "penetration_mm": 1e-3}],
               {"type": "dynamic", "end_time_s": 0.0016, "output_steps": 4000, "rtol": 1e-10, "atol": 1e-13}, gravity=(0, 0, 0))
    data, _ = R.run_model(md)
    z = np.array([p[2] for p in data["bodies"]["ball"]["cm_mm"]])
    dmax = (5 * m * (vin / 1000) ** 2 / (4 * k * 1000 ** 1.5)) ** 0.4
    assert (Rr - z.min()) / 1000 == pytest.approx(dmax, rel=1e-3)
    assert data["bodies"]["ball"]["v_mm_s"][-1][2] == pytest.approx(vin, rel=1e-6)
