"""机器人库第 3 步验收（ADR-0142 第 7 节）：只用 attach_component 拼的 4 轴桌面臂，在 FreeCAD 里造出来没有干涉；
转几个关节以后也没有（支架侧板让开了舵机输出凸台）。"""

from __future__ import annotations

import pytest

from tests.test_robot_attach import build_arm

pytestmark = pytest.mark.freecad


@pytest.mark.parametrize("angles", [{}, {"j1": 60, "j2": 30, "j3": -45, "j4": 90}])
def test_arm_has_no_interference(angles):
    from freecad_addon.fc.interference import check

    s, _, _ = build_arm()
    for j, deg in angles.items():
        s.set_joint(j, deg)
    r = check(s.scene)
    assert r["ok"], r["interferences"]
    assert len(r["instances"]) == 9
