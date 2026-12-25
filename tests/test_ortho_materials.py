"""各向异性材料库（ADR-0313）：报告原值（Msi、ksi）换算后与库里一致。不联网。

原值出处：NCP-RP-2009-028 Rev B、NCP-RP-2010-008 Rev D 的表 4-1～4-11（RTD 列），与各自的表 3-3 互相对过。
"""

import pytest
import yaml

from analysis.common import ortho
from analysis.common.materials import MissingData

MSI, KSI = 6894.757293, 6.894757293
RAW = {
    "8552-IM7": {"e": (22.99, 20.04, 1.30, 1.41, 0.68), "nu": 0.316, "cpt_in": 0.0072,
                 "mean": (324.62, 248.94, 9.29, 41.44, 13.22), "b": ((300.28, 289.28), (222.07, 218.20), (7.59,), (34.07, 36.45), (12.76, 11.47))},
    "8552-AS4": {"e": (18.46, 16.17, 1.34, 1.43, 0.70), "nu": 0.302, "cpt_in": 0.0074,
                 "mean": (271.47, 202.70, 9.27, 38.85, 13.28), "b": ((255.29, 243.64), (183.83, 179.31), (7.51,), (34.07, 34.31), (11.11, 11.66))},
}
S = ("xt_mpa", "xc_mpa", "yt_mpa", "yc_mpa", "s12_mpa")


@pytest.mark.parametrize("mid", RAW)
def test_values_match_the_report(mid):
    m, r = ortho.get(mid), RAW[mid]
    for k, v in zip(("e1_mpa", "e1_compression_mpa", "e2_mpa", "e2_compression_mpa", "g12_mpa"), r["e"], strict=True):
        assert m[k] == pytest.approx(v * MSI, abs=0.6)
    assert m["nu12"] == r["nu"] and m["ply_thickness_mm"] == pytest.approx(r["cpt_in"] * 25.4, abs=1e-4)
    for k, mean, b in zip(S, r["mean"], r["b"], strict=True):
        assert m["strengths"]["mean"][k] == pytest.approx(mean * KSI, abs=0.06)
        assert m["strengths"]["b_basis"][k] == pytest.approx(min(b) * KSI, abs=0.06)       # 两种印法取低
        assert m["strengths"]["b_basis"][k] < m["strengths"]["mean"][k]


def test_missing_constants_are_not_invented():
    for m in ortho.all_materials():
        assert not {"e3_mpa", "nu13", "nu23", "g13_mpa", "g23_mpa", "density_kg_m3"} & set(m)
        assert m["strengths"]["b_basis"]["estimated"] and "NCP-RP" in m["sources"][0]
    with pytest.raises(MissingData, match="没有 X；现有：8552-IM7"):
        ortho.get("X")


def test_source_registered_and_terms_checked():
    from pathlib import Path

    src = yaml.safe_load((Path(__file__).resolve().parent.parent / "data/sources.yaml").read_text(encoding="utf-8"))["sources"]
    s = next(x for x in src if x["id"] == "niar-ncamp")
    assert s["terms_checked"] is True and len(s["documents"]) == 2
