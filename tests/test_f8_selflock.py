"""F8 自锁校核的标准题（ADR-0164 第 12 节十之 2）：教材的斜楔、圆偏心界限，螺纹升角按标准几何手算对照。"""

from __future__ import annotations

import math

import pytest

from engine.result import FAIL, PASS, UNKNOWN, WARN
from engine.workholding import selflock as S

SRC = "测试：教材取值"


def st(found):
    return [f.status for f in found]


def test_wedge_textbook_limits():
    """两面 μ = 0.1：摩擦角各 5.71°，楔角 ≤ 11.42° 自锁（课件：楔角 10°–14° 以下自锁，常用 6°–8°）"""
    fr = {"mu_1": 0.1, "mu_2": 0.1, "source": SRC}
    assert st(S.wedge("楔块", 8.0, fr)) == [PASS, WARN]
    assert st(S.wedge("楔块", 12.0, fr)) == [FAIL, WARN]
    lim = S.wedge("楔块", 8.0, fr)[0].limit
    assert lim == pytest.approx(2 * math.degrees(math.atan(0.1)), abs=1e-5)
    assert st(S.wedge("楔块", 8.0, {"mu_1": 0.1, "mu_2": 0.0, "source": SRC})) == [FAIL, WARN]   # 一面带滚子
    assert st(S.wedge("楔块", 8.0, {"mu": 0.1, "source": SRC})) == [UNKNOWN]
    assert st(S.wedge("楔块", None, fr)) == [UNKNOWN]


def test_eccentric_textbook_ratio():
    """D/e ≥ 2√(1+μ²)/μ：μ = 0.15 时 13.48（教材取 14），μ = 0.1 时 20.1"""
    f15, f10 = {"mu": 0.15, "source": SRC}, {"mu": 0.1, "source": SRC}
    assert st(S.eccentric("偏心轮", 2.0, 28.0, None, f15))[0] == PASS          # D/e = 14
    # D/e = 13.4 落在 tan 近似的界 2/μ = 13.33 和准确界 13.48 之间：tan 近似会判自锁，准确式判不自锁
    assert 2 / 13.4 < 0.15 and 2 / 13.4 > 0.15 / math.sqrt(1 + 0.15 ** 2)
    assert st(S.eccentric("偏心轮", 1.0, 13.4, None, f15))[0] == FAIL
    assert st(S.eccentric("偏心轮", 1.0, 20.2, None, f10))[0] == PASS
    assert st(S.eccentric("偏心轮", 1.0, 20.0, None, f10))[0] == FAIL
    r = S.eccentric("偏心轮", 2.0, 24.0, None, f10)                           # 视频场景：D/e = 12、μ = 0.1
    assert st(r) == [FAIL, WARN] and "D/e = 12" in r[0].message
    assert st(S.eccentric("偏心轮", None, None, 5.0, f10))[0] == PASS           # 样本给了最大升角
    assert st(S.eccentric("偏心轮", 2.0, None, None, f10)) == [UNKNOWN]
    assert st(S.eccentric("偏心轮", 2.0, 28.0, None, None)) == [UNKNOWN]


def test_thread_geometry():
    t = S.thread("M12")
    assert (t.pitch_mm, t.d2_mm) == (1.75, pytest.approx(10.863, abs=1e-3))      # ISO 724：M12 中径 10.863
    assert S.thread("M12x1.25").d2_mm == pytest.approx(11.188, abs=1e-3)
    assert S.thread("M16×1.5").pitch_mm == 1.5
    u = S.thread("1/2-13 UNC")
    assert u.d2_mm == pytest.approx(0.4500 * 25.4, abs=0.01)                    # ASME B1.1：1/2-13 中径约 0.4500 in
    assert S.thread("#10-32 UNF").d_mm == pytest.approx(0.190 * 25.4)
    assert S.thread("M13") is None and S.thread("Tr20x4") is None


def test_screw_self_lock():
    """M12 粗牙：升角 arctan(1.75/(π·10.863)) = 2.94°；μ = 0.15 当量摩擦角 arctan(0.15/cos30°) = 9.83°，自锁"""
    r = S.screw("夹紧螺钉", "M12", {"mu": 0.15, "source": SRC})
    assert st(r) == [PASS]
    assert r[0].measured == pytest.approx(2.935, abs=1e-3) and r[0].limit == pytest.approx(9.83, abs=1e-2)
    assert st(S.screw("夹紧螺钉", "M12", {"mu": 0.04, "source": SRC})) == [FAIL]   # 摩擦极小（特殊润滑）才不自锁
    assert st(S.screw("夹紧螺钉", "Tr20x4", {"mu": 0.15, "source": SRC})) == [UNKNOWN]
    assert st(S.screw("夹紧螺钉", "M12", {"mu": 0.15})) == [UNKNOWN]               # 出处必填
