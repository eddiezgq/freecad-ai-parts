"""循环性能数据（细则-F25 PR ②）：拟合可重算、收录规矩、对 NACA 缺口板试验的预测。不联网、不调用 LLM。

- 光滑试件：NASA TN D-1574 表 III；缺口板：NACA TN 3866 表 V（4130 调质板，平均应力 0，断裂寿命）。
- NACA 板的材料不是 NASA 那一炉（抗拉强度约 1260 与 1427 MPa），所以这是跨炉料的预测，不是回代。
"""

from __future__ import annotations

import math

import pytest

from analysis.common import cyclic_fit as C
from analysis.common import materials as M
from analysis.fea import fatigue_history as FH

SMOOTH = {t["name"]: t for t in C.data()["smooth"]}


@pytest.mark.parametrize("name", list(SMOOTH))
def test_rows_are_consistent(name):
    """抄录自查：弹性应变 = 应力 / E（报告四位小数，容差 2.5e-4）"""
    t = SMOOTH[name]
    for s, n, ee, ep, _f in t["rows"]:
        assert abs(s / t["modulus_ksi"] - ee) <= 2.5e-4 and n > 0 and ep >= 0, (name, s)


@pytest.mark.parametrize("name", [n for n, t in SMOOTH.items() if t["material"]])
def test_library_equals_refit(name):
    """材料库里的参数就是由原始点拟合出来的，且合乎收录规矩（≥ 8 点、≥ 3 个数量级、3 倍以内）"""
    f, m = C.fit(SMOOTH[name]), M.get(SMOOTH[name]["material"])
    assert f["accepted"], f
    assert m["cyclic"] == pytest.approx(f["cyclic"], rel=1e-3)
    assert (m["cyclic_basis"]["points"], m["cyclic_basis"]["max_life_error_ratio"]) == (f["points"], pytest.approx(f["max_life_error_ratio"], abs=0.011))


def test_2014_is_rejected():
    assert not C.fit(SMOOTH["2014-T6"])["accepted"] and SMOOTH["2014-T6"]["material"] is None


def _ratios(kt):
    """每级应力：预测寿命 ÷ 试验寿命的几何平均"""
    p = FH.params(M.get("AISI4130-hard"))
    k = C.data()["ksi_to_mpa"]
    rows = next(x for x in C.data()["notched"] if x["kt"] == kt)["rows"]
    return {s: float(1 / FH.strain_damage(FH.Path([1.0, -1.0]), kt * s * k, p)[0]) / math.exp(sum(map(math.log, n)) / len(n)) for s, n in rows}


def test_naca_kt2_within_factor_three():
    r = _ratios(2.0)
    assert len(r) == 8 and all(1 / 3 <= v <= 3 for v in r.values()), r


def test_naca_kt4_is_not_unsafe():
    """尖缺口：不偏危险超过 2 倍。18 ksi 那一级（只有 1 根试件，88.1 万次）是 2.16 倍，2027-01-01 Eddie 批准照实列、不因它弃用 4130"""
    r = _ratios(4.0)
    known = r.pop(18)
    assert known == pytest.approx(2.16, abs=0.05)
    assert len(r) == 10 and all(v <= 2 for v in r.values()), r


def test_test_heats_stay_out_of_drafting():
    ids = {m["id"] for m in M.draft_materials()}
    assert "AISI4130-hard" not in ids and {"6061-T6", "Q345"} <= ids and len(ids) == 30
    assert M.get("6061-T6")["cyclic_basis"]["kind"] == "published"
