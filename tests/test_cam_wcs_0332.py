"""ADR-0332：铣削作业设工件坐标——纯计算标准题（方向矩阵、原点、说明文字、原点核对）"""

import numpy as np
import pytest

from analysis.cam import wcs
from tests.verification import record, record_verdict


def test_face_up_rotation():
    R = wcs.rotation("face", z=[0, -1, 0])
    assert np.allclose(R @ [0, -1, 0], [0, 0, 1], atol=1e-12)
    assert abs(np.linalg.det(R) - 1) < 1e-12
    assert np.allclose(R @ R.T, np.eye(3), atol=1e-12)
    R2 = wcs.rotation("face", z=[0, -1, 0], x=[0, 0, 1])           # 选边定 X
    assert np.allclose(R2 @ [0, 0, 1], [1, 0, 0], atol=1e-12)
    record(("选的面朝上：法向 (0, −1, 0) 转到 +Z 的偏差", "face up: deviation of normal (0, −1, 0) from +Z"),
           float(np.linalg.norm(R @ [0, -1, 0] - [0, 0, 1])), 0.0, tol=1e-12, rel=False)


def test_rot_z_and_model():
    assert np.allclose(wcs.rotation("model"), np.eye(3))
    R = wcs.rotation("model", rot_z=90)
    assert np.allclose(R @ [0, 1, 0], [1, 0, 0])                  # 转 90° 后新 X 轴是原来的 Y 轴
    assert np.allclose(R @ [1, 0, 0], [0, -1, 0])
    assert abs(np.linalg.det(R) - 1) < 1e-12
    with pytest.raises(wcs.WcsError):
        wcs.rotation("model", rot_z=45)
    with pytest.raises(wcs.WcsError):
        wcs.rotation("face", z=[0, 0, 1], x=[0, 0, 2])            # 边与法向平行
    with pytest.raises(wcs.WcsError):
        wcs.rotation("face")


def test_origin_points():
    box = [10, 20, 110, 80]
    got = {m: wcs.origin_xy(m, box) for m in ("lf", "rf", "lb", "rb", "center")}
    assert got == {"lf": (10, 20), "rf": (110, 20), "lb": (10, 80), "rb": (110, 80), "center": (60, 50)}
    assert wcs.origin_xy("model") == (0.0, 0.0)
    assert wcs.origin_xy("point", point=(3.5, -2, 9)) == (3.5, -2.0)
    with pytest.raises(wcs.WcsError):
        wcs.origin_xy("point")
    M = wcs.matrix4(np.eye(3), (10, 20))
    assert np.allclose(M @ [10, 20, 5, 1], [0, 0, 5, 1])          # Z 不平移
    record_verdict(("毛坯框 [10, 20, 110, 80] 的角点、中心与手算一致", "stock box corners and centre match hand values"),
                   "pass" if got["lf"] == (10, 20) and got["rb"] == (110, 80) and got["center"] == (60, 50) else "fail", "pass")


def test_check_and_describe():
    assert wcs.check_origin("lf", [0, 0, 100, 60]) is None
    assert wcs.check_origin("lf", [1e-9, 0, 100, 60]) is None
    msg = wcs.check_origin("lf", [-5, -5, 105, 65])
    assert msg and "设定的位置" in msg and "重新设定" in msg
    assert wcs.check_origin("point", [-5, -5, 105, 65]) is None
    assert wcs.check_origin("center", [-50, -30, 50, 30]) is None
    assert wcs.describe(None) is None
    assert wcs.describe({"orient": "model", "rot_z": 0, "origin": "model"}) is None
    assert wcs.describe({"orient": "face", "rot_z": 90, "origin": "lf"}) == "工件坐标：选的面朝上；绕 Z 转 90°；X0Y0 在毛坯左前角；Z0 在零件顶面"
    assert wcs.describe({"orient": "model", "rot_z": 0, "origin": "center"}) == "工件坐标：X0Y0 在毛坯中心；Z0 在零件顶面"
