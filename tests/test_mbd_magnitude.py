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
