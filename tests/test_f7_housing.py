"""A2 验收：机壳上件示例工序的定位误差（ADR-0164 第 13.2.1 节第 6 条）。只用仓库里的加工要求文件，不读 STEP。"""

import pytest

from tools.f7_media import housing_f7 as H


@pytest.fixture(scope="module")
def res():
    return {p: H.analyse(p) for p in H.PIN_OPTIONS}


def _r(res, pin, cid):
    return next(r for r in res[pin]["results"] if r["id"] == cid)


def test_axis_ends_and_geometry(res):
    g = res["h6"]["geometry"]
    assert [list(p) for p in g["needle_axis"]] == [[0.0, 0.0, 41.0], [0.0, 0.0, 204.0]]
    assert g["pin_span_mm"] == pytest.approx(75.81, abs=0.01)


def test_same_setup_zero(res):
    for cid in ("C3", "C9", "C10"):
        r = _r(res, "h6", cid)
        assert r["status"] == "pass" and r["delta_d_mm"] == pytest.approx(0, abs=1e-12)


def test_c7_fails_even_with_ideal_fixture(res):
    for pin, low in (("h6", 0.2421), ("g6", 0.2925)):
        r = _r(res, pin, "C7")
        assert r["status"] == "fail" and r["delta_d_mm"] is None
        assert r["lower_mm"] == pytest.approx(low, abs=5e-4)
        inv = r["inverse"]
        assert inv["ideal_fixture_low_mm"] <= inv["ideal_fixture_mm"] <= inv["ideal_fixture_low_mm"] * 1.01
        assert inv["pin_x1max_needed_mm"] < inv["hole_tolerance_mm"] and not inv["feasible_with_pins"]
    # 平面度两道工序同一点、同一个误差源：对 C7 抵消
    assert all("接合面" not in s for s, _ in _r(res, "h6", "C7")["contributions"])


def test_c6_partial_and_alternative(res):
    r = _r(res, "h6", "C6")
    assert r["status"] == "unknown" and "第 13.5 节" in r["message"]
    assert res["h6"]["alternatives"][0]["c7_delta_d_mm"] == pytest.approx(0, abs=1e-12)


def test_unrelated_characteristics_are_zero_with_reason(res):
    """与定位无关的记 0 并写原因；没算的（未注公差）不得判通过；毛坯公差、说明不适用。"""
    st = {r["id"]: r["status"] for r in res["h6"]["results"]}
    assert st["C19"] == "unknown" and st["C20"] == st["C21"] == "not_applicable"
    for r in res["h6"]["results"]:
        if r["kind"] == "-" and r["status"] == "pass":
            assert r["type"] in ("fit", "roughness", "geometric") and r["delta_d_mm"] == 0.0 and r["note"]
