"""ADR-0188（书 17 章③）：3+2 预转程序、装夹方向建议、四斜面例子。示例机床 EX-5AX-AC（虚构）。"""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

import numpy as np
import pytest

from analysis import cam
from analysis.cam import machines, sim
from analysis.cam import tilt as TT
from tests.verification import record, record_verdict

EX = Path(__file__).resolve().parents[1] / "examples" / "wenquest-cam" / "04-four-faces-32" / "build.py"


def _ex():
    spec = importlib.util.spec_from_file_location("wq_ex4", EX)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _feeds(text, nonrtcp=None):
    m = machines.get("EX-5AX-AC")
    if nonrtcp:
        m = {**m, "nonrtcp": nonrtcp}
    return np.array([x["b"] for x in sim.parse(text, m)["moves"] if x["t"] == "feed"])


def test_pre_rotated_program_matches_g68():
    """四斜面块：倾斜面指令（G68.2）与预转程序（tilt_output = machine）都出程序；预转程序不写 G68.2、先转回转轴再写机床各轴位置，
    回读的切削刀路与 G68.2 程序逐段一致（< 0.001 mm，机床坐标按 3 位小数写）；去料与三角柱减四角棱锥的体积差 < 0.5%"""
    B = _ex()
    pa = cam.run(B.setup("plane"))["data"]["programs"][0]
    pb = cam.run(B.setup("machine"))["data"]["programs"][0]
    assert pa["release"] is not None and pb["release"] is not None, [c["text"] for c in pb["checks"] if c["level"] == "error"]
    ta, tb = pa["release"]["text"], pb["release"]["text"]
    assert "G68.2" in ta and "G68.2" not in tb and "NON-RTCP" in tb
    a, b = _feeds(ta), _feeds(tb, {1: {"L": 120.0, "off": [0.0, 0.0, 100.0]}})
    assert a.shape == b.shape and len(a) == 48
    dev = float(np.abs(a - b).max())
    record(("预转程序与 G68.2 程序切削刀路差", "pre-rotated vs G68.2 cutting path difference"), dev, 0.0, tol=1e-3, unit="mm",
           formula="逐段终点")
    assert dev < 1e-3
    exact = B.removed_exact()
    assert pb["sim"]["removed_mm3"] == pytest.approx(exact, rel=5e-3)
    lines = tb.split("\n")
    i_rot = next(k for k, ln in enumerate(lines) if ln.startswith("G00 A"))
    assert lines[i_rot + 1].startswith("G00 X") and "Z" not in lines[i_rot + 1] and lines[i_rot + 2].startswith("Z")   # 先 XY、再下 Z
    record_verdict(("3+2 预转程序与倾斜面程序等价", "3+2 pre-rotated program equals the tilted-plane program"), "pass", "pass")


def test_pre_rotated_refuses_cycles_and_bad_option():
    """预转程序只收直线走刀：倾斜面上的钻孔循环报设置错误（换倾斜面指令）；tilt_output 写错也报"""
    B = _ex()
    st = B.setup("machine")
    st["program"]["ops"][0]["moves"].append({"t": "drill", "x": 0, "y": -5, "z": -3, "r": 2, "f": 100})
    r = cam.run(st)
    assert r["status"] == "failed" and "tilt_output = plane" in r["messages"][0]
    r = cam.run({**B.setup("plane"), "tilt_output": "rtcp"})
    assert r["status"] == "failed" and "tilt_output" in r["messages"][0]


def test_orientation_suggestion():
    """装夹方向建议：四个 30° 斜面朝上放，摆轴最多转 30°（排第一）；只有一个朝 +X 的侧面要加工时，建议把零件 +X 面朝上（摆轴 0°）；
    程序结果里带前三种"""
    m = machines.get("EX-5AX-AC")["model"]
    s, c = math.sin(math.radians(30)), math.cos(math.radians(30))
    best = TT.orientations(m, [[s, 0, c], [-s, 0, c], [0, s, c], [0, -s, c]])
    assert best[0]["up"] == "+Z" and best[0]["unreachable"] == 0 and best[0]["tilt_max_deg"] == pytest.approx(30.0)
    side = TT.orientations(m, [[1, 0, 0]])
    assert side[0]["up"] == "+X" and side[0]["tilt_max_deg"] == pytest.approx(0.0, abs=1e-9)
    p = cam.run(_ex().setup("plane"))["data"]["programs"][0]
    assert len(p["orientations"]) == 3 and p["orientations"][0]["tilt_max_deg"] == pytest.approx(30.0)
