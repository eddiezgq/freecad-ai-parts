"""ADR-0336：加工结果传给下一作业——纯计算标准题（程序坐标变回原零件坐标、“同上一作业”的说明、加工结果未知项）"""

import numpy as np

from analysis import cam
from analysis.cam import wcs
from tests.verification import record, record_verdict


def test_to_model_inverts_matrix4():
    R = wcs.rotation("face", z=[0.3, -0.8, 0.52], x=None, rot_z=90)
    M = wcs.matrix4(R, (12.5, -7.25))
    rng = np.random.default_rng(336)
    P = rng.uniform(-50, 50, (20, 3))
    z_top = 17.5
    prog = P @ M[:3, :3].T + M[:3, 3] - [0.0, 0.0, z_top]          # 原零件 → 程序坐标
    back = wcs.to_model(prog, M, z_top)
    err = float(np.abs(back - P).max())
    assert err < 1e-9
    assert np.allclose(wcs.to_model(prog, None, z_top), prog + [0.0, 0.0, z_top])
    record(("程序坐标变回原零件坐标的往返误差", "program → model coordinates round-trip error"), err, 0.0, tol=1e-9, rel=False, unit="mm")


def test_prev_origin_text_and_notes():
    spec = {"orient": "face", "rot_z": 0, "origin": "prev", "matrix": np.eye(4).tolist()}
    assert wcs.describe(spec) == "工件坐标：选的面朝上；X0Y0 同上一作业；Z0 在零件顶面"
    assert wcs.describe({"orient": "model", "rot_z": 0, "origin": "prev"}) == "工件坐标：X0Y0 同上一作业；Z0 在零件顶面"
    assert wcs.check_origin("prev", [0, 0, 10, 10]) is None         # 原点照抄：改毛坯不核对
    n = cam.flip_notes({"stock_from": {"job": "作业 A", "h": 0.42}, "flip_of": "作业 A"})
    assert len(n) == 1 and n[0]["level"] == "unknown" and "0.42 mm" in n[0]["text"] and "已把零件底面以上" not in n[0]["text"]
    assert "已把零件底面以上" in cam.flip_notes({"flip_of": "作业 A"})[0]["text"]
    record_verdict(("毛坯取加工结果：未知项写明格距，替换翻面推算那条", "stock from result: unknown item states grid, replaces the flip assumption"),
                   "pass", "pass")
