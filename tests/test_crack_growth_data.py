"""裂纹扩展数据库（ADR-0324）：换算、出处、对原报告数据点、门槛值、可信范围。"""

from pathlib import Path

import pytest
import yaml

from analysis.common import crack_growth as G
from analysis.common.materials import MissingData

KSI_SQRT_IN = 6.894757293 * 0.0254 ** 0.5     # → MPa·√m
# DOT/FAA/AR-05/15 样条数据表里的点（表号、应力比、ΔK ksi√in、da/dN in/次），在稳定扩展区中部
POINTS = [("2014-T6-TL", 0.05, 9.1953, 6.0e-6), ("2014-T6-TL", 0.5, 6.0382, 3.2e-6), ("7050-T7451-LT", 0.1, 10.6903, 3.2e-6),
          ("7050-T7451-LT", 0.4, 5.3145, 1.0e-6), ("7075-T651-LT", 0.33, 8.5283, 1.0e-5), ("7075-T651-LT", 0.75, 6.9182, 1.0e-5),
          ("2024-T351-LT", 0.8, 7.6194, 1.0e-5)]


def test_every_entry_is_registered_and_converted_from_the_printed_constants():
    docs = {d["version"].split("，")[0] for s in yaml.safe_load(Path("data/sources.yaml").read_text(encoding="utf-8"))["sources"]
            if s["id"] in ("fhwa-rd-78-68", "faa-ar-05-15") and s["terms_checked"] for d in s["documents"]}
    es = G.all_entries()
    assert len(es) == 15
    for e in es:
        p = e["printed"]
        assert p["units"] == "in_ksi_sqrt_in" and p["n"] == e["n"]
        assert e["c"] == pytest.approx(p["c"] * 25.4 / KSI_SQRT_IN ** p["n"], rel=1e-3), e["id"]
        assert any(e["sources"][0].startswith(d) for d in docs), e["id"]
        assert e["basis"] == ("upper_bound" if e["family"] == "steel" else "best_fit")


@pytest.mark.parametrize("mid,r,dk,rate", POINTS)
def test_rate_matches_points_tabulated_in_the_same_report(mid, r, dk, rate):
    """拟合线对数据点：散布内（±50 %）。单位或 R 的写法错了会差好几倍"""
    assert G.rate_mm_per_cycle(G.get(mid), dk * KSI_SQRT_IN, r) / 25.4 == pytest.approx(rate, rel=0.5)


def test_steel_equations_agree_with_the_printed_form():
    e = G.get("steel-ferrite-pearlite")
    for dk in (10.0, 30.0):
        assert G.rate_mm_per_cycle(e, dk * KSI_SQRT_IN, 0.3) == pytest.approx(3.6e-10 * dk ** 3 * 25.4, rel=1e-3)
    assert G.threshold(e, 0.0) == pytest.approx(5.5 * KSI_SQRT_IN, rel=1e-3)
    assert G.threshold(e, 0.5) == pytest.approx(6.4 * (1 - 0.85 * 0.5) * KSI_SQRT_IN, rel=1e-3)


def test_mean_stress_raises_the_rate_and_negative_ratio_is_refused():
    e = G.get("7075-T651-LT")
    assert G.rate_mm_per_cycle(e, 10, 0.5) > 1.5 * G.rate_mm_per_cycle(e, 10, 0)
    with pytest.raises(ValueError):
        G.rate_mm_per_cycle(e, 10, -1)


def test_trusted_range_stops_before_the_formula_goes_unsafe():
    """7075-T651、R = 0.1：ΔK 45 ksi√in 时报告的数据是 1.28e-2 in/次，公式只有它的几十分之一，必须在范围之外"""
    e = G.get("7075-T651-LT")
    dk = 44.978 * KSI_SQRT_IN
    assert G.rate_mm_per_cycle(e, dk, 0.1) / 25.4 < 0.1 * 1.2814e-2
    lo, hi = G.trusted_range(e, 0.1)
    assert lo < 10 < hi < dk
    assert G.trusted_range(e, 0.2)[1] <= hi            # 两个应力比之间取公共部分
    assert G.trusted_range(e, 0.95) is None and G.trusted_range(G.get("steel-martensitic"), 0) is None


def test_missing_entry_and_missing_threshold():
    with pytest.raises(MissingData):
        G.get("6061-T6")
    assert G.threshold(G.get("7075-T651-LT"), 0) is None
