"""M49 P1 包 K4b：五轴（书 19 章⑤、22 章③）——回转轴行程不够时自动退刀、快移里转回；避碰距离带符号、查刃部、刀柄锥段不丢。"""

from __future__ import annotations

import copy
import itertools

import numpy as np
import pytest

from analysis.cam import fiveaxis as FA
from analysis.cam import machines
from tests.verification import record, record_verdict


def _limited_ac():
    m = copy.deepcopy(machines.get("EX-5AX-AC")["model"])
    c = next(a for a in m["axes"] if a["id"] == "C")
    c.update(continuous=False, min=-200.0, max=200.0)
    return m


def _helix_path():
    """刀轴倾 30°、方位角从 0° 转到 480°（绕 1⅓ 圈），C 行程只有 ±200°"""
    th = np.radians(np.linspace(0, 480, 241))
    axes = np.stack([np.sin(np.radians(30)) * np.cos(th), np.sin(np.radians(30)) * np.sin(th), np.full_like(th, np.cos(np.radians(30)))], 1)
    tips = np.stack([40 * np.cos(th), 40 * np.sin(th), np.zeros_like(th)], 1)
    return tips, axes


def _feed_steps(m, mv):
    mvs = [x for x in mv if x["t"] in ("rapid", "feed")]
    rots = FA.rotary_path(m, [x["axis"] for x in mvs], breaks=[i for i, x in enumerate(mvs) if x["t"] == "rapid"])
    return [max(abs(b[k] - a[k]) for k in b) for i, (a, b) in enumerate(itertools.pairwise(rots))
            if mvs[i]["t"] == "feed" and mvs[i + 1]["t"] == "feed"], mvs


def test_rewind_inserted_when_travel_runs_out():
    """书 19 章⑤：C 行程 ±200°、刀轴绕 1⅓ 圈——原来进给里 C 一步甩 178°；现在自动切一处，沿刀轴退刀、快移里转回、再下刀，
    进给里每步不超过 2°（刀位间隔 2°）"""
    m = _limited_ac()
    tips, axes = _helix_path()
    before, _ = _feed_steps(m, FA.link_moves([(tips, axes)], 500.0))
    segs, cuts = FA.rewind_splits(m, [(tips, axes)])
    after, mvs = _feed_steps(m, FA.link_moves(segs, 500.0))
    record(("行程不够时进给里回转轴最大一步（自动退刀后）", "largest rotary step in feed after automatic rewind"), max(after), 2.0, tol=1e-6,
           unit="°", formula="C travel ±200°, axis azimuth 0→480° in 2° steps")
    assert max(before) > 170.0 and cuts == 1 and max(after) == pytest.approx(2.0, abs=1e-6)
    assert [f for _t, _a, f in segs] == [False, True]
    assert sum(1 for x in mvs if x["t"] == "rapid") == 4                    # 起点、退刀、转回后到位、收尾
    record_verdict(("回转轴行程不够自动退刀转回", "automatic retract and rewind when rotary travel runs out"), "pass", "pass")


def test_rewind_not_needed_on_continuous_axis():
    """连续轴不切：原刀路照旧"""
    m = machines.get("EX-5AX-AC")["model"]
    tips, axes = _helix_path()
    segs, cuts = FA.rewind_splits(m, [(tips, axes)])
    assert cuts == 0 and len(segs) == 1


def _cube(c=0.0, h=10.0):
    v = np.array([[x, y, z] for x in (c - h, c + h) for y in (c - h, c + h) for z in (c - h, c + h)], float)
    f = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    return v[np.array(f)]


def test_signed_distance_catches_shank_buried_in_part():
    """书 22 章③：Ø2 刀杆整段埋在 20 mm 方块里——不带符号的距离到表面 ≥ 5 mm，算出来“离零件还剩 3 mm”（碰了看不出）；
    带符号（里面为负）：方块中心离表面 10 mm 记 −10，余量 −10 − 1 − 1 = −12 mm"""
    from analysis.cam import dexel as DX

    T = _cube()
    assert FA.winding_inside([[0, 0, 0], [0, 0, 9.9]], T).tolist() == [True, True]
    assert FA.winding_inside([[0, 0, 10.1], [30, 0, 0]], T).tolist() == [False, False]

    def unsigned(P):
        return DX.point_triangle_distance(np.atleast_2d(P), T)

    def signed(P):
        P = np.atleast_2d(P)
        d = DX.point_triangle_distance(P, T)
        return np.where(FA.winding_inside(P, T), -d, d)
    parts = [(-5.0, 5.0, 1.0)]
    c, a = np.zeros(3), np.array([0.0, 0.0, 1.0])
    assert FA.shank_clear(c, a, parts, unsigned, 1.0) == pytest.approx(3.0)
    got = FA.shank_clear(c, a, parts, signed, 1.0)
    record(("埋在零件里的刀杆离零件余量（带符号）", "clearance of a shank buried in the part (signed)"), got, -12.0, tol=1e-9, unit="mm",
           formula="min(signed distance) − r − clearance = −10 − 1 − 1")
    assert got == pytest.approx(-12.0)


@pytest.mark.freecad
def test_tool_parts_include_flute_and_holder_cone():
    """书 22 章③：刀具部件里有刃部（球心以上半个 R 到刃长，允许贴着、切进超过网格弦高算碰）；刀柄锥段切成 ≤ 2 mm 小段按大端半径，不再丢"""
    from freecad_addon.fc import cam_objects as CO

    t = {"diameter_mm": 10.0, "flute_length_mm": 20.0, "stickout_mm": 40.0,
         "holder": {"profile_mm": [[8.0, 40.0], [8.0, 50.0], [16.0, 60.0], [20.0, 80.0]]}}
    parts, note = CO._tool_parts(t, 5.0)
    assert note == ""
    assert parts[0] == (2.5, 15.0, 5.0, -CO.PART_TESS)
    cone = [p for p in parts if 45.0 - 1e-9 <= p[0] and p[1] <= 55.0 + 1e-9]
    assert len(cone) == 5 and cone[-1][2] == pytest.approx(16.0) and cone[0][2] == pytest.approx(9.6)
