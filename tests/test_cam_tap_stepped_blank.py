"""问渠CAM：毛坯模型底面有台阶时，攻丝核对按那一处的底面算（关节模组全流程第 8 步：法兰外圈底面比凸台端面高 3 mm，
螺孔早就通了，却报“攻丝前底孔没钻到位：Z-11 处还有材料”）。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.cam import sim


def _box(x0, y0, z0, x1, y1, z1):
    p = np.array([[x, y, z] for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)], float)
    q = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return [[p[a], p[b], p[c]] for a, b, c, _d in q] + [[p[a], p[c], p[d]] for a, _b, c, d in q]


def _run(depth_drill, tris):
    drill = {"kind": "drill", "d": 5.0, "tip_angle": 118.0}
    tap = {"kind": "tap", "d": 6.0, "pitch": 1.0}
    mv = lambda t, n, a, b, **k: {"tool": n, "t": t, "a": a, "b": b, "line": n, "f": 100.0, **k}
    parsed = {"moves": [mv("feed", 1, (30.0, 10.0, 2.0), (30.0, 10.0, -depth_drill)),
                        mv("feed", 2, (30.0, 10.0, 2.0), (30.0, 10.0, -11.0), tap=1.0)]}
    stock = {"box": (0.0, 0.0, 40.0, 20.0), "top": 0.0, "height": 12.0, **({"top_triangles": tris} if tris is not None else {})}
    r = sim.simulate_mill(parsed, stock, {1: drill, 2: tap}, h=0.25)
    return [i["text"] for i in r["issues"] if "底孔没钻到位" in i["text"]]


def test_tap_check_uses_the_local_underside_of_the_blank():
    step = np.array(_box(0, 0, -9, 40, 20, 0) + _box(0, 0, -12, 20, 20, -9))      # x > 20 的一半只有 9 厚
    assert _run(10.502, step) == []                              # Ø5 钻透 9 厚：通了，丝锥攻到 −11 没有料
    assert _run(7.0, step)                                       # 真没钻透：照样报
    assert _run(10.502, None)                                    # 12 厚的整块毛坯：没钻透，照样报
