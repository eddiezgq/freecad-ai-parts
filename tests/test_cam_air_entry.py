"""残料区域从空处下刀（rough3d.air_entries）：有空处就不在料上螺旋；没有空处、隔着墙、太远照旧螺旋"""

from __future__ import annotations

import math
from itertools import pairwise

import numpy as np

from analysis.cam import rough3d as R3

G = R3.Grid(0.0, 0.0, 0.1, 400, 200)                   # 40 × 20 mm
R = 3.0


def _region(cx=20.0, cy=10.0, r=1.5):
    return {"HelixCenterPoint": (cx, cy), "StartPoint": (cx + r, cy), "AdaptivePaths": []}


def _case(stock_from=18.0):
    X = (np.arange(G.nx) + 0.5)[:, None] * G.h * np.ones((1, G.ny))
    return np.ones((G.nx, G.ny), bool), X > stock_from


def test_enters_from_the_open_side():
    reach, stock = _case()
    reg = _region()
    R3.air_entries([reg], reach, stock, G, R)
    x, _, xe, _ = reg["AirEntry"]
    assert x + R < 18.0 and xe + R < 18.0 + G.h and x <= xe <= 20.0         # 下刀点和切削进给横移的一段，刀底下都没有料
    mv = R3.level_moves([reg], -2.0, 0.0, safe=5.0, f=800.0, f_plunge=300.0)
    down = [(a, b) for a, b in pairwise(mv) if b["t"] == "feed" and b["z"] < a["z"]]
    assert len(down) == 1 and down[0][1]["x"] + R < 18.0                    # 只在空处下一次刀
    slow = [m for m in mv if m.get("f") == 300.0]
    assert slow and all(m["z"] == -2.0 for m in slow)
    assert max(math.hypot(m["x"] - 20, m["y"] - 10) for m in slow[1:]) <= 1.5 + 1e-9     # 进料后走满一圈
    assert (mv[-2]["x"], mv[-2]["y"]) == reg["StartPoint"]


def test_keeps_the_helix_when_there_is_no_way_in():
    reach, stock = _case()
    full = np.ones_like(stock)
    walled = reach.copy()
    walled[150:155] = False                                                  # 空处和料之间隔着刀心不能到的墙
    for rc, st, reg in ((reach, full, _region()), (walled, stock, _region()), (reach, stock, _region(cx=38.0))):
        R3.air_entries([reg], rc, st, G, R)
        assert "AirEntry" not in reg
    plunge = _region(r=0.0)                                                  # 本来就不螺旋的不改
    R3.air_entries([plunge], reach, stock, G, R)
    assert "AirEntry" not in plunge
