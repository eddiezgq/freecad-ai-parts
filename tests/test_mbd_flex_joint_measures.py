"""柔性零件上的运动副不再自动加测量量（wenquest-cad 细则-0.7.6 第十五节平缝机整机柔体查出）：
测量量还不能挂在柔性零件上（D6a，ADR-0097 补充十三），原来面板给每个转动副自动加的角度、转速测量量会让任何
“柔性零件 + 转动副”的装配体整个算不了。只去掉自动加的、涉及柔性零件的；用户自己加的不动。不联网、不调用 LLM。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.freecad          # mbd_study 要导入 FreeCAD


def _model():
    from freecad_addon.core import mbd_study as ST

    m = {"bodies": [{"id": "shaft", "flex": {"type": "modal"}}, {"id": "rod", "mass_kg": 1.0}],
         "joints": [{"id": "R1", "type": "revolute", "body_i": "ground", "body_j": "shaft"},
                    {"id": "R2", "type": "revolute", "body_i": "ground", "body_j": "rod"},
                    {"id": "C1", "type": "cylindrical", "body_i": "shaft", "body_j": "rod"}]}
    m["measures"] = ST.joint_measures(m) + [{"id": "mine", "type": "joint_angle", "joint": "R1"}]
    return m


def test_auto_joint_measures_on_flex_bodies_are_dropped():
    from freecad_addon.core import mbd_study as ST

    m = _model()
    gone = ST.drop_flex_joint_measures(m)
    ids = {x["id"] for x in m["measures"]}
    assert set(gone) == {"angle_R1", "speed_R1", "angle_C1", "speed_C1", "disp_C1", "vel_C1"}
    assert {"angle_R2", "speed_R2"} <= ids          # 刚体之间的照旧
    assert "mine" in ids                            # 用户自己加的不动（照旧由求解器报错说明）


def test_no_flex_no_change():
    from freecad_addon.core import mbd_study as ST

    m = _model()
    m["bodies"][0].pop("flex")
    before = list(m["measures"])
    assert ST.drop_flex_joint_measures(m) == [] and m["measures"] == before
