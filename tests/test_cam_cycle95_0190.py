"""西门子 CYCLE95 毛坯切削循环（ADR-0190）：切深平均分、刀路不进“零件 + 余量”、精车走补偿后的轮廓、回读只认问渠写的参数。"""

from __future__ import annotations

import numpy as np
import pytest

from analysis.cam import paths as P
from analysis.cam import postproc

CONT = [(0.0, 20.0), (-10.0, 20.0), (-10.0, 30.0), (-25.0, 30.0), (-30.0, 40.0), (-50.0, 40.0)]


def test_depths_split_evenly_like_the_manual():
    """Cycles 手册 11/2006 §4.5：总深 39、MID 5 → 8 刀、每刀 4.875（例子 2 段 36 → 8 × 4.5，3 段 7 → 2 × 3.5）"""
    for total, mid, n, step in ((39, 5, 8, 4.875), (36, 5, 8, 4.5), (7, 5, 2, 3.5)):
        d = P.cycle95_depths(100.0, 100.0 - 2 * total, mid)
        assert len(d) == n and np.allclose(-np.diff([100.0, *d]) / 2, step)


@pytest.mark.parametrize(("rn", "fal"), [(0.0, 0.0), (0.4, 0.3), (0.8, 0.5)])
def test_rough_never_inside_part_plus_allowance(rn, fal):
    """粗车每一段（端点与中点）都不进“补偿后的轮廓 + FAL”（容差 0.001）；最后一层到最小直径；回到循环起点"""
    prof = P.cycle95_profile(CONT, rn, fal)
    mv = P.cycle95_rough(CONT, rn, fal, 50.0, 2.0, 2.0, 0.5, 0.25)
    pos = (50.0, 2.0)
    zl, zr = prof[-1][0], prof[0][0]
    for m in mv:
        for s in np.linspace(0, 1, 9):
            x, z = pos[0] + s * (m["x"] - pos[0]), pos[1] + s * (m["z"] - pos[1])
            if zl <= z <= zr:                              # 竖直台阶处取两侧较小的直径（台阶面上走刀是对的）
                assert x >= min(P.d_at(prof, z + 1e-4), P.d_at(prof, z - 1e-4)) - 1e-3, (m, x, z)
        pos = (m["x"], m["z"])
    assert min(m["x"] for m in mv if m["t"] == "feed") == pytest.approx(min(d for _, d in prof))
    assert (mv[-1]["t"], mv[-1]["x"], mv[-1]["z"]) == ("rapid", 50.0, 2.0)


def test_finish_follows_compensated_contour():
    mv = P.cycle95_finish(CONT, 0.4, 0.3, 50.0, 2.0, 0.1)
    pts = [(m["z"], m["x"]) for m in mv[1:-1]]
    assert pts == [tuple(p) for p in P.nose_comp(CONT, 0.4)]
    assert mv[0]["z"] == pytest.approx(P.nose_comp(CONT, 0.4)[0][0] + 0.3 + 0.4 + 1.0)      # 起点前方：余量 + rε + 1 mm


TEXT = ("G18 G90 G95 DIAMON G40\nG0 X60 Z100\nT1 D1\nG96 S200 LIMS=3000 M3\nG0 X50.0 Z2.0\n{call}\nG0 X60 Z100 M9\nM5\nM30\n"
        "KTR1A:\nG1 X20.0 Z0.0\nX20.0 Z-10.0\nX30.0 Z-10.0\nX30.0 Z-25.0\nX40.0 Z-30.0\nX40.0 Z-50.0\nKTR1E:\n")
GOOD = 'CYCLE95("KTR1A:KTR1E", 2.0, 0, 0, 0.3, 0.25, 0.25, 0.1, 1, 0, 0, 0.5, 1, 2)'


def test_readback_expands_like_the_intermediate():
    back = postproc.to_fanuc(TEXT.format(call=GOOD), "siemens", True, noses={1: 0.4})
    want = P.cycle95_rough(CONT, 0.4, 0.3, 50.0, 2.0, 2.0, 0.5, 0.25)
    lines = back.splitlines()
    k = lines.index("G00 X50.0 Z2.0")
    got = lines[k + 1:k + 1 + len(want)]
    assert len(got) == len(want)
    for ln, m in zip(got, want, strict=True):
        assert ln.startswith("G00" if m["t"] == "rapid" else "G01")
        assert f"X{postproc.num(m['x'])} Z{postproc.num(m['z'])}" in ln
    assert "KTR1A" not in back and "X20.0 Z-10.0" not in back


@pytest.mark.parametrize("bad", [GOOD.replace("0.3, 0.25", "0.3, 0.25").replace(", 0, 0, 0.3", ", 0.2, 0, 0.3"),   # FALZ ≠ 0
                                 GOOD.replace(", 1, 0, 0,", ", 9, 0, 0,"),                                          # VARI 9（完整加工）
                                 GOOD.replace(", 1, 2)", ", 0, 2)"),                                                # _GMODE 0（按 DIAMON）
                                 GOOD.replace("KTR1A:KTR1E", "KTR2A:KTR2E")])                                       # 标号不存在
def test_readback_refuses_foreign_parameters(bad):
    with pytest.raises(postproc.ReleaseError, match="CYCLE95"):
        postproc.to_fanuc(TEXT.format(call=bad), "siemens", True, noses={1: 0.4})


def test_readback_needs_nose_radius():
    with pytest.raises(postproc.ReleaseError, match="刀尖圆弧半径"):
        postproc.to_fanuc(TEXT.format(call=GOOD), "siemens", True)
