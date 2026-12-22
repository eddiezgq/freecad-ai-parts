"""三维开粗的刀路可重复（#1291）：Adaptive2d 用 C 的 rand() 取试探角、自己从不设种子，同一进程里连着算两次刀路就不同。
每层计算前定种子之后，同样的输入出同样的刀路，跟前面算过什么无关。需要 FreeCAD。"""

import ctypes
import sys

import pytest

pytestmark = pytest.mark.freecad


def _sq(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def test_adaptive_level_repeats_whatever_ran_before():
    """φ6 刀只铣一个角上的残料（会用到试探角的情形）：中间把 rand() 往前推不同的次数，四次结果逐点相同"""
    from freecad_addon.fc.cam_rough3d import _seed_c_rand, adaptive_level

    assert _seed_c_rand()
    lib = ctypes.CDLL("ucrtbase") if sys.platform == "win32" else ctypes.CDLL(None)
    out = []
    for n in (0, 1, 7, 1000):
        for _ in range(n):
            lib.rand()
        res = adaptive_level([_sq(3, 3, 57, 37)], [_sq(3, 3, 8, 8)], 6.0, 20)
        out.append(repr([(tuple(r["HelixCenterPoint"]), tuple(r["StartPoint"]), r["AdaptivePaths"]) for r in res]))
    assert len(out[0]) > 200 and out[1:] == out[:1] * 3
