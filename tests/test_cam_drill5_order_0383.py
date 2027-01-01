"""ADR-0383：五轴逐孔钻的孔序——按连接用时（安全球上的快移、刀轴转角，取较慢的）最近邻 + 2-opt。
修之前：五轴逐孔钻按给的顺序钻（drill5.order 不存在，红）；修之后绿。"""

from __future__ import annotations

import itertools
import math

import pytest

from analysis import cam
from analysis.cam import drill5 as D5


def _ax(tilt, az):
    t, a = math.radians(tilt), math.radians(az)
    return [math.sin(t) * math.cos(a), math.sin(t) * math.sin(a), math.cos(t)]


# 顶面上 12 个孔：直孔、朝 +Y 倾 30°、朝 −Y 倾 30° 各 4 个，按三种方向交错给出（最差的顺序：每个孔都要转刀轴）
HOLES = []
for i, x in enumerate((-30, -10, 10, 30)):
    HOLES += [{"p": [x, 0, 0], "axis": [0, 0, 1], "depth": 6},
              {"p": [x, 18, 0], "axis": _ax(30, 90), "depth": 6},
              {"p": [x, -18, 0], "axis": _ax(30, -90), "depth": 6}]


def _cost(hs, c, R):
    return sum(D5.link_cost(a, b, c, R, 20000.0, 9000.0) for a, b in itertools.pairwise(hs))


def test_order_unit():
    """排完是原来孔的一个排列；连接用时比交错给出的顺序少一半以上；同方向的孔连成段（方向变换 ≤ 4 次，原来 11 次）"""
    c, R = D5.safe_sphere([-40, -30, 40, 30], 0.0, 40.0)
    o = D5.order(HOLES, c, R)
    assert sorted(map(id, o)) == sorted(map(id, HOLES))
    assert _cost(o, c, R) < 0.5 * _cost(HOLES, c, R)
    changes = sum(1 for a, b in itertools.pairwise(o) if a["axis"] != b["axis"])
    assert changes <= 4
    assert D5.order(HOLES[:2], c, R) == HOLES[:2]


def _setup(order):
    return {"mode": "program", "machine": "EX-5AX-AC", "post": "fanuc",
            "program": {"number": 7402, "title": "孔序", "ops": [{"tool": {"n": 1, "d": 6.8, "kind": "drill", "tip_angle": 118},
                                                                "spindle": {"rpm": 3000}, "safe": 5.0, "title": "逐孔钻",
                                                                "drill5": {"holes": HOLES, "f": 200, "r_clear": 2, "order": order}}]},
            "stock": {"box": [-40, -30, 40, 30], "height": 40, "top": 0},
            "machine_sim": {"work_offset_mm": [0, 0, 130], "tools": {"1": {"tool": "DR6.8", "length_mm": 120}}}}


def _rot_travel(gcode):
    """程序里回转轴 A、C 一共走了多少度（逐行累加 |ΔA| + |ΔC|，模态值沿用上一行）"""
    import re

    cur, tot = {}, 0.0
    for line in gcode.splitlines():
        if line.lstrip().startswith("("):
            continue
        for ax, v in re.findall(r"\b([AC])(-?\d+(?:\.\d*)?)", line):
            v = float(v)
            if ax in cur:
                tot += abs(v - cur[ax])
            cur[ax] = v
    return tot


def test_order_shortens_cycle():
    """EX-5AX-AC：排孔序后回转轴 A、C 总行程少一半以上、快移时间不增加；两份都出正式程序、去料一样"""
    ra, rb = cam.run(_setup(False))["data"], cam.run(_setup(True))["data"]
    a, b = ra["programs"][0], rb["programs"][0]
    assert a["release"] is not None and b["release"] is not None
    assert b["sim"]["removed_mm3"] == pytest.approx(a["sim"]["removed_mm3"], rel=1e-3)
    assert b["time"]["rapid_s"] <= a["time"]["rapid_s"] + 1e-9
    ta, tb = _rot_travel(a["gcode"]), _rot_travel(b["gcode"])
    assert tb < 0.5 * ta, (ta, tb)
