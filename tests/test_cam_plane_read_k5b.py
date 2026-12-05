"""M49 P1 包 K5b：倾斜面角度的独立读法（书 17 章④、28 章④、29 章②）。

标准题全部按手册写明的定义手算（不调 tilt.py）：
- 海德汉 PLANE SPATIAL：依次绕机床固定的 X、Y、Z 转 SPA、SPB、SPC。
- 西门子 CYCLE800 逐轴（_MODE 57）：先绕 X 转 A，再绕新的 Y 转 B，再绕新的 Z 转 C。
同一组角度 (90°, 0°, 90°) 两家得到不同的平面——约定换错就看得出来。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from analysis.cam import klartext, plane_read, postproc, tilt
from tests.verification import record, record_verdict

S = math.sqrt(0.5)

HAND = [
    # (写法, 角度, 平面 X, 平面 Z, 手算过程)
    ("spatial", (90, 0, 90), (0, 1, 0), (1, 0, 0),
     "绕固定 X 转 90°：x 不动 (1,0,0)，z → (0,−1,0)；再绕固定 Z 转 90°：x → (0,1,0)，z → (1,0,0)"),
    ("spatial", (0, 45, 0), (S, 0, -S), (S, 0, S),
     "只绕固定 Y 转 45°：x (1,0,0) → (cos45, 0, −sin45)，z (0,0,1) → (sin45, 0, cos45)"),
    ("spatial", (-90, 0, 0), (1, 0, 0), (0, 1, 0), "绕固定 X 转 −90°：z (0,0,1) → (0,1,0)（前侧面朝 +Y）"),
    ("cycle800", (90, 0, 90), (0, 0, 1), (0, -1, 0),
     "绕 X 转 90°：y → (0,0,1)，z → (0,−1,0)；绕新的 Z（即 (0,−1,0)）转 90°：x (1,0,0) → 新 y 的方向 (0,0,1)"),
    ("cycle800", (0, -90, 0), (0, 0, 1), (-1, 0, 0), "绕 Y 转 −90°：x (1,0,0) → (0,0,1)，z (0,0,1) → (−1,0,0)（左侧面）"),
    ("cycle800", (30, 0, 0), (1, 0, 0), (0, -0.5, math.sqrt(3) / 2), "绕 X 转 30°：z (0,0,1) → (0, −sin30, cos30)"),
]


@pytest.mark.parametrize("kind,ang,px,pz,how", HAND)
def test_plane_by_hand(kind, ang, px, pz, how):
    """书 17 章④：按手册定义手算的平面方向，独立读法与 tilt.py 都要对上"""
    fr = plane_read.spatial_frame(*ang) if kind == "spatial" else plane_read.cycle800_axis_frame(*ang)
    R = tilt.from_spatial(*ang) if kind == "spatial" else tilt.from_axis_xyz(*ang)
    assert np.allclose(fr[0], px, atol=1e-12) and np.allclose(fr[2], pz, atol=1e-12), how
    assert np.allclose(R[:, 0], px, atol=1e-12) and np.allclose(R[:, 2], pz, atol=1e-12), how
    record((f"{kind} {ang} 倾斜面法向（手算）", f"{kind} {ang} plane normal (by hand)"),
           float(np.dot(fr[2], pz)), 1.0, tol=1e-12, unit="", formula=how)


def test_same_angles_different_planes():
    """同一组 (90°, 0°, 90°)：海德汉外旋得到法向 +X，西门子内旋得到法向 −Y——两家约定不同，不能互换"""
    assert not np.allclose(plane_read.spatial_frame(90, 0, 90)[2], plane_read.cycle800_axis_frame(90, 0, 90)[2])


def test_wrong_convention_stops_release(monkeypatch):
    """书 29 章②：把后处理与回读共用的约定整套换错（SPATIAL 当内旋、CYCLE800 当外旋）——原来往返照样一致；
    现在独立读法对不上，回读报错、不出程序"""
    monkeypatch.setattr(tilt, "from_spatial", lambda a, b, c: tilt._rx(a) @ tilt._ry(b) @ tilt._rz(c))
    with pytest.raises(klartext.KlartextError, match="两套读法的倾斜面不一致"):
        klartext.to_iso("BEGIN PGM T MM\nPLANE SPATIAL SPA+90 SPB+0 SPC+90 TURN MB MAX FMAX\nEND PGM T MM\n")
    monkeypatch.setattr(tilt, "from_axis_xyz", lambda a, b, c: tilt._rz(c) @ tilt._ry(b) @ tilt._rx(a))
    with pytest.raises(postproc.ReleaseError, match="两套读法的倾斜面不一致"):
        postproc.to_fanuc("%\nO1\nCYCLE800(1,\"\",0,57,0,0,0,90,0,90,0,0,0,-1,0,0)\nM30\n%\n", "siemens", False)
    record_verdict(("倾斜面约定写错时回读拦下", "readback stops a wrong tilt convention"), "fail", "fail")


def _release(post):
    from analysis import cam
    from tests.test_cam_tilt_c2 import _side_prog

    st = {"mode": "program", "machine": "EX-5AX-AC", "program": _side_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
          "post": post, "machine_sim": {"work_offset_mm": [-50, -30, 100], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}
    p = cam.run(st)["data"]["programs"][0]
    return p["gcode"], p["release"]["text"]


@pytest.mark.parametrize("post,old,new,what", [
    ("heidenhain", "L Z+5.0 R0 FMAX M8", "L Z+5.0 R0 FMAX", "海德汉冷却漏了"),
    ("siemens", "G54", "G55", "西门子工件坐标系写错"),
    ("siemens", "M8", "M9", "西门子冷却写反"),
])
def test_readback_states_on_other_controls(post, old, new, what):
    """书 28 章④：西门子、海德汉的回读也比工件坐标系、冷却（原来只有 FANUC 一类比）；海德汉回读把 TOOL CALL 还原成 G43 H、
    预设点还原成 G54。原程序回读一致，改一处就不一致"""
    from analysis import cam
    from analysis.cam import machines

    g, t = _release(post)
    mach = machines.get("EX-5AX-AC")
    back = klartext.to_iso(t) if post == "heidenhain" else postproc.to_fanuc(t, post, False)
    assert cam._same_path(g, back, mach), post
    assert old in t, what
    t2 = t.replace(old, new, 1)
    back2 = klartext.to_iso(t2) if post == "heidenhain" else postproc.to_fanuc(t2, post, False)
    assert not cam._same_path(g, back2, mach), what
