"""零件属性的检查与主惯量（问渠 CAD 0.7.4，对标 Adams 1.2）——不需要 FreeCAD 的部分"""

import numpy as np
import pytest

from freecad_addon.fc import mbd_massprops as MP


def test_principal_of_a_rotated_box():
    a, b, c, m = 0.1, 0.2, 0.3, 2.0                                   # 长方体 m(b²+c²)/12 …
    I0 = np.diag([m * (b * b + c * c) / 12, m * (a * a + c * c) / 12, m * (a * a + b * b) / 12])
    th = 0.4
    R = np.array([[np.cos(th), -np.sin(th), 0], [np.sin(th), np.cos(th), 0], [0, 0, 1]])
    w, axes = MP.principal(R @ I0 @ R.T)
    assert w == pytest.approx(sorted(np.diag(I0)), rel=1e-12)
    assert abs(np.dot(axes[0], R[:, 2])) == pytest.approx(1.0) or abs(np.dot(axes[2], R[:, 0])) == pytest.approx(1.0)


def test_check_rejects_impossible_bodies():
    assert MP.check(1.0, np.diag([1.0, 2.0, 2.5])) == []
    assert MP.check(0.0, np.diag([1.0, 1.0, 1.0])) == ["质量要大于 0"]
    assert "对称" in MP.check(1.0, [[1, 0.1, 0], [0, 1, 0], [0, 0, 1]])[0]
    assert "正定" in MP.check(1.0, np.diag([1.0, -1.0, 1.0]))[0]
    assert "三角不等式" in MP.check(1.0, np.diag([1.0, 1.0, 3.0]))[0]       # 1 + 1 < 3：不存在这样的刚体
