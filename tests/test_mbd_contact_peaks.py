"""《多体动力学》书第 21 章线索第 32、33 条（问渠 CAD 0.5 细则 A3-11、A3-12）：接触峰值与碰撞事件、多点冲击。

验证题：钢球 R 10 mm 以 1 m/s 撞钢板（e = 0.8），输出点很稀时峰值力仍与密输出的参考一致（± 0.5 %），
冲量 = (1 + e)·m·v，消息提示峰值在输出点之间；三个球链式相碰报“多点冲击”。"""
import math

import pytest

from analysis.mbd.dae.run import run_model

R = 10.0
K = 1.538e10 * 1e-3 ** 1.5
MB = 7850 * 4 / 3 * math.pi * 0.01 ** 3


def _ball(bid, z, vz=0.0, m=MB):
    i = 0.4 * m * 1e-4
    b = {"id": bid, "mass_kg": m, "cm_mm": [0, 0, z], "inertia_kg_m2": {"ixx": i, "iyy": i, "izz": i}}
    if vz:
        b["v0_mm_s"] = [0, 0, vz]
    return b


def _drop(steps):
    gap = 0.2
    return {"format": "mbd-model/1", "name": "落球", "gravity_mm_s2": [0, 0, 0], "bodies": [_ball("b", R + gap, -1000.0)],
            "geometries": [{"id": "floor", "body": "ground", "type": "plane", "point_mm": [0, 0, 0], "normal": [0, 0, 1]},
                           {"id": "s", "body": "b", "type": "sphere", "center_mm": [0, 0, R + gap], "radius_mm": R}],
            "contacts": [{"id": "c", "geometry_i": "floor", "geometry_j": "s", "stiffness_n_per_mm": K, "exponent": 1.5,
                          "restitution": 0.8}],
            "analysis": {"type": "dynamic", "end_time_s": 0.002, "output_steps": steps, "rtol": 1e-10, "atol": 1e-12}}


def test_peak_between_outputs():
    ref, _ = run_model(_drop(4000))
    coarse, msgs = run_model(_drop(10))
    p_ref = ref["contacts"]["c"]["peak_sampled_n"]
    c = coarse["contacts"]["c"]
    assert c["peak_sampled_n"] < 0.9 * p_ref                     # 稀输出点上看不到峰值
    assert c["peak_n"] == pytest.approx(p_ref, rel=5e-3)
    assert len(c["impacts"]) == 1
    assert c["impacts"][0]["impulse_n_s"] == pytest.approx(1.8 * MB * 1.0, rel=5e-3)
    assert any(m.startswith("接触 c 的峰值力") for m in msgs), msgs


def test_multi_point_impact():
    gap = 0.2
    m = {"format": "mbd-model/1", "name": "三球", "gravity_mm_s2": [0, 0, 0],
         "bodies": [_ball("a", 0.0, 1000.0, 1.0), _ball("b", 2 * R, 0.0, 1.0), _ball("c", 4 * R, 0.0, 1.0)],
         "geometries": [{"id": f"s{x}", "body": x, "type": "sphere", "center_mm": [0, 0, z], "radius_mm": R}
                        for x, z in (("a", 0.0), ("b", 2 * R), ("c", 4 * R))],
         "contacts": [{"id": "c0", "geometry_i": "sa", "geometry_j": "sb", "stiffness_n_per_mm": K, "exponent": 1.5},
                      {"id": "c1", "geometry_i": "sb", "geometry_j": "sc", "stiffness_n_per_mm": K, "exponent": 1.5}],
         "analysis": {"type": "dynamic", "end_time_s": 0.001, "output_steps": 10, "rtol": 1e-9, "atol": 1e-11}}
    m["bodies"][0]["cm_mm"] = [0, 0, -gap]
    m["geometries"][0]["center_mm"] = [0, 0, -gap]
    _, msgs = run_model(m)
    assert any(x.startswith("多点冲击（c0、c1）") for x in msgs), msgs
