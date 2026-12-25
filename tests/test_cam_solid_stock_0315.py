"""回放的在制毛坯画成三维实体（ADR-0315，对标清单 F1）：三向 dexel 重建封闭表面，侧面孔、倒扣任何角度都看得到。"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam import dexel as DX
from analysis.cam import machines as M
from analysis.cam import replay as R
from tests.verification import record, record_verdict


def _closed(T) -> bool:
    """每条边正好两个三角形，且两次方向相反（封闭、朝向一致）"""
    e = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    key = np.sort(e, 1)
    _, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    if not (cnt == 2).all():
        return False
    fwd = (e[:, 0] < e[:, 1]).astype(int)
    s = np.zeros(len(cnt), int)
    np.add.at(s, inv.ravel(), fwd)
    return bool((s == 1).all())


def _volume(V, T) -> float:
    tri = V[T]
    return float(np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() / 6.0)


def _block():
    """60×40×30 的块：竖直铣一个 R5 深 10 的孔（中心 X20 Y20），再沿 X 从侧面铣一个 R5 深 15 的孔（Y20 Z10）"""
    dx = DX.Dexel.box((0, 0, 0), (60, 40, 30), 0.5, pad=6)
    tool = DX.Tool.from_spec({"kind": "endmill", "d": 10.0, "L": 40})
    dx.cut(tool, (20, 20, 20), (20, 20, 20.0001))
    dx.cut(tool, (65, 20, 10), (45, 20, 10), w=(1, 0, 0))
    exact = 60 * 40 * 30 - math.pi * 25 * 10 - math.pi * 25 * 15
    return dx, exact


def test_solid_mesh_block_with_side_hole():
    dx, exact = _block()
    V, T = R.solid_mesh(dx)
    assert len(T) and T.max() < len(V)
    assert _closed(T)
    vol = _volume(V, T)
    assert vol > 0                                               # 法向朝外
    assert abs(vol - exact) / exact < 0.001
    r_side = np.hypot(V[:, 1] - 20, V[:, 2] - 10)
    side = (V[:, 0] > 46) & (V[:, 0] < 59) & (r_side < 7)
    r_top = np.hypot(V[:, 0] - 20, V[:, 1] - 20)
    top = (V[:, 2] > 21) & (V[:, 2] < 29) & (r_top < 7)
    assert side.sum() > 100 and top.sum() > 100
    err = max(float(np.abs(r_side[side] - 5).max()), float(np.abs(r_top[top] - 5).max()))
    assert err <= 0.02
    # 原来的高度场：侧孔上一个点都没有
    hv, _ht = R.height_mesh(dx)
    rh = np.hypot(hv[:, 1] - 20, hv[:, 2] - 10)
    assert not ((hv[:, 0] > 46) & (hv[:, 0] < 59) & (rh < 6)).any()
    record(("三向 dexel 重建实体：块上竖孔、侧孔，体积与解析值", "tri-dexel solid: block with vertical and side holes, volume vs analytic"),
           vol, exact, tol=0.001, unit="mm³", formula="60·40·30 − π·5²·10 − π·5²·15")
    record(("三向 dexel 重建实体：两孔孔壁到孔轴的距离（h = 0.5）", "tri-dexel solid: hole wall radius (h = 0.5)"),
           5.0 + err, 5.0, tol=0.02, rel=False, unit="mm", formula="孔半径 5")


def test_solid_mesh_stride_and_empty():
    dx, exact = _block()
    V, T = R.solid_mesh(dx, stride=2)
    assert _closed(T)
    assert abs(_volume(V, T) - exact) / exact < 0.005
    empty = DX.Dexel((0, 0, 0), (10, 10, 10), 1.0)
    v0, t0 = R.solid_mesh(empty)
    assert v0.shape == (0, 3) and t0.shape == (0, 3)
    assert R.solid_stride(dx) == 1
    big = DX.Dexel((0, 0, 0), (200, 150, 60), 0.5)
    assert R.solid_stride(big) == 2 and np.prod(np.ceil(big.n / 2)) <= R.SOLID_NODES


def test_umc_three_plus_two_side_hole_replay(tmp_path, monkeypatch):
    """哈斯 UMC-750 上 B90 从侧面铣孔（3+2）：回放最后的毛坯重建出侧孔孔壁；高度场在侧孔里没有点"""
    from tests.test_cam_umc import _mine, _run

    mid = _mine(tmp_path, monkeypatch)
    ax = [1.0, 0.0, 0.0]
    mv = [{"t": "rapid", "x": 0.0, "y": 0.0, "z": 40.0, "axis": ax}, {"t": "rapid", "x": 110.0, "y": 0.0, "z": 40.0, "axis": ax},
          {"t": "rapid", "x": 110.0, "y": 0.0, "z": -15.0, "axis": ax}, {"t": "rapid", "x": 95.0, "y": 0.0, "z": -15.0, "axis": ax},
          {"t": "feed", "x": 70.0, "y": 0.0, "z": -15.0, "axis": ax, "f": 200.0},
          {"t": "rapid", "x": 110.0, "y": 0.0, "z": -15.0, "axis": ax}]
    prog = {"number": 7103, "title": "侧孔", "ops": [{"tool": {"n": 1, "d": 10, "kind": "endmill"}, "spindle": {"rpm": 3000},
                                                       "safe": 10.0, "title": "侧面铣孔", "simul5": True, "moves": mv}]}
    p = _run(mid, prog)
    rp = R.Replay(p["gcode"], M.get(mid), p["replay_in"], p["checks"])
    st = rp.stock_after(len(rp.frames))
    assert _closed(R.solid_mesh(st, stride=R.solid_stride(st))[1])          # 界面用的隔格网格也封闭
    V, T = R.solid_mesh(st)
    assert _closed(T)
    r = np.hypot(V[:, 1], V[:, 2] + 15)
    wall = (V[:, 0] > 72) & (V[:, 0] < 88) & (r < 7)
    assert wall.sum() > 100
    err = float(np.abs(r[wall] - 5).max())
    assert err < 0.05
    hv, _ht = R.height_mesh(st)
    rh = np.hypot(hv[:, 1], hv[:, 2] + 15)
    hidden = not ((hv[:, 0] > 72) & (hv[:, 0] < 88) & (rh < 6)).any()
    assert hidden
    record_verdict(("回放 3+2 侧面铣孔：实体画面画出侧孔、高度场画不出", "replay 3+2 side hole: solid view shows it, height field does not"),
                   bool(wall.sum() > 100 and err < 0.05 and hidden), True)
