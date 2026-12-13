"""ADR-0218 S12：走刀方向、主轴转向进面铣工况（engine/workholding/cutting.milling_cases、realpins 的 “auto”）。"""

from __future__ import annotations

import math

import pytest

from engine.workholding import cutting as CUT


def _dirs(cases):
    return [c.loads[0].force for c in cases]


def test_without_spindle_and_feed_nothing_changes():
    a, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3)
    b, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle=None, feed=None)
    assert [c.name for c in a] == [c.name for c in b] and _dirs(a) == _dirs(b)
    assert len(a) == CUT.DIRECTIONS * 4


def test_m03_force_follows_tooth_velocity_hand_calc():
    """刀轴（面外法向、指向主轴）+z。M03 从主轴往下看顺时针，角速度 (0, 0, −1)；切削点径矢 (1, 0, 0) 处刀齿速度 = ω × r = (0, −1, 0)。
    工件受力 = −Fc·ŷ + 径向 0.4·Fc·x̂ ± 轴向 0.3·Fc·ẑ（轴向符号由刀的几何定，转向不定它：正反都算）"""
    cs, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle="M03")
    assert len(cs) == CUT.DIRECTIONS * 2                                    # 主切削力方向定了，轴向正反
    at = sorted(c.loads[0].force for c in cs if c.loads[0].point == pytest.approx((25.0, 0.0, 0.0), abs=1e-9))
    assert at == [pytest.approx((400.0, -1000.0, -300.0), abs=1e-6), pytest.approx((400.0, -1000.0, 300.0), abs=1e-6)]
    m4, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle="M04", axial_sign=-1)
    at4 = [c for c in m4 if c.loads[0].point == pytest.approx((25.0, 0.0, 0.0), abs=1e-9)]
    assert len(m4) == CUT.DIRECTIONS and at4[0].loads[0].force == pytest.approx((400.0, 1000.0, -300.0), abs=1e-6)
    with pytest.raises(ValueError, match="轴向力符号"):
        CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, axial_sign=0)


def test_feed_keeps_only_the_front_half():
    for fx, sign in ((1.0, 1), (-1.0, -1)):
        cs, _ = CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle="M03", feed=(fx, 0.0, 0.5), axial_sign=-1)
        assert len(cs) == CUT.DIRECTIONS // 2 + 1                          # 前半圈含两端
        assert all(sign * c.loads[0].point[0] >= -1e-9 for c in cs)         # 切削点都在走刀方向一侧（投到面内）
    with pytest.raises(ValueError, match="M03、M04"):
        CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, spindle="CW")
    with pytest.raises(ValueError, match="沿刀轴"):
        CUT.milling_cases(1000.0, (0, 0, 0), (0, 0, 1), 50.0, 0.4, 0.3, feed=(0.0, 0.0, 1.0))


def test_auto_feed_picks_the_best_direction(part, lib):  # noqa: F811
    """合成方块铣端面：“auto” 选的方向与 8 个方向各单独给向量算出的 s* 里最大的那个一致；不比包络差；提醒里写相邻方向、写“有条件”"""
    from engine.fixture import realpart as R
    from engine.fixture import realpins as RP
    from tests.test_fixture_pins_0218 import go
    mill = R.Cut("mill", ("t:end",), 2000.0, "测试", d_mm=40.0, radial_ratio=0.5, axial_ratio=0.5, name="铣端面")
    cond = lambda c: R.Conditions(cuts=(c,), pull_force=(5000.0, "测试"))
    env = go(part, lib, cond=cond(mill))
    auto = go(part, lib, cond=cond(R.Cut(**{**mill.__dict__, "spindle": "M03", "feed": "auto"})))
    assert len(auto.feed_choice) == 1
    cut, dp, best, worst, side, n_bad = auto.feed_choice[0]
    assert len(side) == 2 and all(v is None or v <= best + 1e-9 for v in side)
    assert cut == "铣端面" and abs(dp[0]) < 1e-9 and math.hypot(*dp) == pytest.approx(1.0)   # 端面法向 +x：走刀在 yz 面内
    assert min(abs(dp[1]), abs(dp[2])) < 1e-9 or abs(abs(dp[1]) - abs(dp[2])) < 1e-9         # 沿面的边或 45° 对角
    g, _ = part
    n = (1.0, 0.0, 0.0)
    u0 = RP._edge_dir(next(f for f in g.faces if f["surface"] == "plane" and f["normal"] == pytest.approx([1, 0, 0])), n)
    v0 = RP.cross(n, u0)
    each = []
    for j in range(RP.FEED_DIRS):
        th = 2 * math.pi * j / RP.FEED_DIRS
        d = tuple(math.cos(th) * u0[k] + math.sin(th) * v0[k] for k in range(3))
        r = go(part, lib, cond=cond(R.Cut(**{**mill.__dict__, "spindle": "M03", "feed": d})))
        each.append(min(r.checks["F3"].per_case.values()))
    assert best == pytest.approx(max(each), rel=1e-9) and worst == pytest.approx(min(each), rel=1e-9) and n_bad == 0
    s_env = min(env.checks["F3"].per_case.values())
    assert min(auto.checks["F3"].per_case.values()) == pytest.approx(best, rel=1e-9) and best >= s_env - 1e-9
    assert all("走刀" in c.name for c in auto.cases) and len({c.name.split(" F")[0] for c in auto.cases}) == 1
    msg = next(f.message for f in auto.checks["F3"].findings if "走刀方向由系统选" in f.message)
    assert "相邻 ±45°" in msg and "有条件" in msg and "不能往复" in msg


def test_feed_must_be_a_vector_or_auto(part, lib):  # noqa: F811
    from engine.fixture import realpart as R
    from tests.test_fixture_pins_0218 import go
    bad = R.Cut("mill", ("t:end",), 2000.0, "测试", d_mm=40.0, radial_ratio=0.5, axial_ratio=0.5, name="铣端面", feed="atuo")
    with pytest.raises(ValueError, match="向量或"):
        go(part, lib, cond=R.Conditions(cuts=(bad,), pull_force=(5000.0, "测试")))
    two = R.Cut("mill", ("t:end", "t:top"), 2000.0, "测试", d_mm=40.0, radial_ratio=0.5, axial_ratio=0.5, name="两面", feed="auto")
    with pytest.raises(ValueError, match="法向相同"):
        go(part, lib, cond=R.Conditions(cuts=(two,), pull_force=(5000.0, "测试")))


from tests.test_fixture_pins_0218 import lib, part  # noqa: F401  (pytest 夹具)
