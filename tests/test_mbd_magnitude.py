"""《多体动力学》书第 37 章线索第 57 条（问渠 CAD 0.5 细则 A1-5）：量级与几何关口。

验证题：平面双摆的四种错误各给出一条警告、量级核查判“不判”：重力按 m/s² 填；质心按 m 填而运动副点仍为 mm；
中间铰点多一个 0；构件惯量按 kg·mm² 填（×1e6）。写对的模型核查通过、没有警告。"""
import copy
import re

import pytest

from analysis.mbd.dae.run import run_model
from assist.i18n import t_block

BASE = {"format": "mbd-model/1", "name": "双摆", "gravity_mm_s2": [0, -9810, 0],
        "bodies": [{"id": "b1", "mass_kg": 1.0, "cm_mm": [250, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 0.02, "izz": 0.02}},
                   {"id": "b2", "mass_kg": 1.0, "cm_mm": [750, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 0.02, "izz": 0.02}}],
        "joints": [{"id": "j1", "type": "revolute", "body_i": "ground", "body_j": "b1", "point_mm": [0, 0, 0], "axis": [0, 0, 1]},
                   {"id": "j2", "type": "revolute", "body_i": "b1", "body_j": "b2", "point_mm": [500, 0, 0], "axis": [0, 0, 1]}],
        "requests": [],
        "analysis": {"type": "dynamic", "end_time_s": 0.01, "output_steps": 2}}


def _bad(kind):
    m = copy.deepcopy(BASE)
    if kind == "gravity":
        m["gravity_mm_s2"] = [0, -9.81, 0]
    elif kind == "cm_in_m":
        for b in m["bodies"]:
            b["cm_mm"] = [x / 1000 for x in b["cm_mm"]]
    elif kind == "extra_zero":
        m["joints"].append({"id": "j3", "type": "revolute", "body_i": "b2", "body_j": "b3", "point_mm": [10000, 0, 0],
                            "axis": [0, 0, 1]})
        m["bodies"].append({"id": "b3", "mass_kg": 1.0, "cm_mm": [1250, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 0.02, "izz": 0.02}})
    elif kind == "inertia_mm":
        m["bodies"][1]["inertia_kg_m2"] = {k: v * 1e6 for k, v in m["bodies"][1]["inertia_kg_m2"].items()}
    return m


def _mag(data):
    return next(v for v in data["verification"] if v["key"] == "magnitude")


def test_clean_model_passes():
    data, _ = run_model(copy.deepcopy(BASE))
    assert _mag(data)["status"] == "pass"


@pytest.mark.parametrize("kind,start", [("gravity", "重力模长"), ("cm_in_m", "质心坐标的范围"),
                                        ("extra_zero", "运动副 j3 的点"), ("inertia_mm", "构件 b2 的回转半径")])
def test_each_mistake_warns(kind, start):
    try:
        data, msgs = run_model(_bad(kind))
    except Exception as exc:  # noqa: BLE001  模型本身装不上时报错也算拦住了；这里要的是能算完的四种
        pytest.fail(f"{kind}: {exc}")
    assert [m for m in msgs if m.startswith(start)], msgs
    assert _mag(data)["status"] == "unknown"
    assert not re.search(r"[一-鿿]", t_block("\n".join(msgs), "en"))


def _cardan(uj_point):
    """ADR-0188：万向节传动轴（两根 Ø20 × 90 mm 钢轴，夹角 30°），两个轴承恰好在两根轴的质心上（距离 0），
    万向副在两轴交点、离两轴质心 55 mm——0.7.6 录屏里的模型"""
    import math

    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    inert = {"ixx": 1.1e-5, "iyy": 1.6e-4, "izz": 1.6e-4}
    return {"format": "mbd-model/1", "name": "万向节", "gravity_mm_s2": [0, 0, -9810],
            "bodies": [{"id": "s1", "mass_kg": 0.222, "cm_mm": [-55, 0, 0], "inertia_kg_m2": inert},
                       {"id": "s2", "mass_kg": 0.222, "cm_mm": [55 * c, 55 * s, 0], "inertia_kg_m2": inert}],
            "joints": [{"id": "b1", "type": "revolute", "body_i": "ground", "body_j": "s1", "point_mm": [-55, 0, 0], "axis": [1, 0, 0]},
                       {"id": "b2", "type": "revolute", "body_i": "ground", "body_j": "s2", "point_mm": [55 * c, 55 * s, 0],
                        "axis": [c, s, 0]},
                       {"id": "u", "type": "universal", "body_i": "s1", "body_j": "s2", "point_mm": uj_point,
                        "axis_i": [0, 1, 0], "axis_j": [0, 0, 1]}],
            "requests": [],
            "analysis": {"type": "dynamic", "end_time_s": 0.01, "output_steps": 2}}


def test_joints_on_centres_of_mass_do_not_trip_the_distance_check():
    """ADR-0188：两个运动副在质心上、中位数为 0，原来按 1 mm 比、离质心 55 mm 的万向副被报“多写一个 0”；按机构跨度比不再误报"""
    data, msgs = run_model(_cardan([0, 0, 0]))
    assert not [m for m in msgs if m.startswith("运动副 u 的点")], msgs
    assert _mag(data)["status"] == "pass"


def test_extra_zero_still_caught_when_median_is_zero():
    """同一模型（两个轴承在轴质心上、中位数为 0）把万向副点多写一个 0：离两轴质心都超过整台机构跨度，照样报。
    写错的点装不上、算不了，这里直接查建模时的量级关口"""
    from analysis.mbd.dae.run import _magnitude_check

    ok = _cardan([0, 0, 0])
    assert not _magnitude_check(ok)
    bad = _cardan([0, 0, 550])
    hit = [x for x in _magnitude_check(bad) if x.startswith("运动副 u 的点")]
    assert hit and "超过整台机构的跨度" in hit[0], hit
    assert not re.search(r"[一-鿿]", t_block(hit[0], "en"))
