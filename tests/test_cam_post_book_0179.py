"""后处理书稿问题（ADR-0179，M49 转来）：锥螺纹 G76 按写出的数展开（书 8-③）、有意偏离写进程序头（书 28-⑥）。"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import sim

BASE = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [24, 60]], "grooves": [{"z": -26, "width": 4, "d": 20}]}
MS = {"tools": {"1": {"tool": "TR-CNMG"}, "2": {"tool": "TR-VNMG"}, "3": {"tool": "GR3"}, "4": {"tool": "TH15"}}}
PITCHES = [25.4 / t for t in (27, 18, 14, 11.5, 11, 8)] + [1.0, 1.5, 2.0]


def _taper(p, post="fanuc"):
    thr = {"z_start": 0.0, "z_end": -13.2, "d": 20.4425, "pitch": p, "taper": 1 / 16}
    return cam.run({**BASE, "post": post, "machine_sim": MS, "threads": [thr], "cycles": True})["data"]["programs"][0]


@pytest.mark.parametrize("p", PITCHES)
def test_taper_g76_released_and_readback_matches(p):
    """1:16 锥螺纹选固定循环，书里 9 种螺距全部出正式程序（以前 G76 的 R 只写 3 位、刀路按未舍入的几何算，回读差过 1e-3 被拦）；
    整机仿真用的刀路与正式程序 G76 展开逐段差 < 1e-3 mm"""
    pr = _taper(p)
    assert pr["release"] is not None, [c["text"] for c in pr["checks"] if c["level"] == "error"]
    lathe = cam.machines.get("EX-LATHE")
    a = [m for m in sim.parse(pr["gcode"], lathe)["moves"] if not m.get("home")]
    b = [m for m in sim.parse(pr["release"]["text"], lathe)["moves"] if not m.get("home")]
    assert len(a) == len(b)
    assert max(max(abs(u - v) for u, v in zip(x["b"], y["b"], strict=True)) for x, y in zip(a, b, strict=True)) < 1e-3
    th = [m for m in b if m["t"] == "thread"]
    assert th and all(abs(m["a"][0] - m["b"][0]) > 0.1 for m in th)          # 锥螺纹：每刀起止直径不同


def test_straight_thread_cycles_still_released():
    thr = {"z_start": 0.0, "z_end": -13.2, "d": 20.4425, "pitch": 1.5}
    pr = cam.run({**BASE, "post": "fanuc", "machine_sim": MS, "threads": [thr], "cycles": True})["data"]["programs"][0]
    assert pr["release"] is not None


def _header(post, prog_fn):
    pr = prog_fn(post)
    assert pr["release"] is not None, [c["text"] for c in pr["checks"] if c["level"] == "error"]
    return pr["release"]["text"]


def _turn(post):
    return cam.run({**BASE, "post": post, "machine_sim": MS})["data"]["programs"][0]


def test_deviation_lines_in_header():
    """发格缺省冷却 off：程序头写“冷却不编程”；广数车削恒线速换恒转速：程序头写明；FANUC 缺省没有偏离行"""
    fagor = _header("fagor-8065", _turn)
    assert "COOLANT NOT PROGRAMMED" in fagor and "M08" not in fagor
    gsk = _header("gsk", _turn)
    assert "CSS REPLACED BY G97" in gsk and "G96" not in gsk
    fanuc = _header("fanuc", _turn)
    assert "DEVIATION" not in fanuc and "G96" in fanuc
