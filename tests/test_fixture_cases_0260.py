"""ADR-0260 S6：案例链、覆盖矩阵、补库清单、装配图里按参数画压板的几处（只汇总、只画，不判）"""
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "fixture_m1"))

from tools.fixture_m1 import library_coverage as LC
from tools.fixture_m1 import typical_cases as TC


def test_strap_id_round_trip_and_bolt_axis():
    """装配图从压板 id 读 d、L、W、t、a、z：与族 clamp_strap 生成的 model 一致；螺栓轴线在 L/2 − a − 半个凸台长（端口位置，ADR-0260 S14）"""
    pytest.importorskip("matplotlib")
    import render_case as RC

    from engine.fixture import family as F
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    sm = F.clamp_strap(40.0, 50.0, rp[0], rc)
    assert sm.comp is not None
    m = RC.STRAP_ID.search(sm.comp["id"])
    p = sm.comp["params"]
    assert m and float(m[2]) == p["length_mm"]["value"] and float(m[4]) == p["height_mm"]["value"]
    assert float(m[5]) == p["clamp_reach_mm"]["value"] and abs(float(m[6]) - 40.0) < 1e-6
    xb = sm.comp["ports"][0]["frame"]["origin_mm"][0]
    assert abs(xb - (float(m[2]) / 2 - float(m[5]) - 5.0)) < 0.1
    got = RC.strap(sm.comp["id"], (0.0, 0.0, 0.0), 90, [], 10.0)
    bolt = next(t for k, t in got if k == "bolt")
    cx = (bolt[..., 0].min() + bolt[..., 0].max()) / 2
    cy = (bolt[..., 1].min() + bolt[..., 1].max()) / 2
    assert abs(cx) < 1e-6 and abs(cy - xb) < 1e-6        # 转 90°：轴线落在 +y 的 xb 处


def test_gap_classes_and_multi_cause():
    """缺口归类：每类有正例；一句写了两个原因各记一类；连带的、有限元的不算"""
    msg = {
        "侧推件不能用": "侧压器 x：缺推压面高度范围、推压面宽、可用行程或松开后的位置，没用",
        "支承高度叠不出来": "库里的支承落不到支承点上（L1.1：叠不到 10 mm）",
        "定位点落不到孔网上": "定位销 L2（pin1）要对上一个与主基准面垂直的孔",
        "拉紧件夹紧力没数": "拉紧件的夹紧力没给（工况数据 pull_force）",
    }
    for name, m in msg.items():
        assert any(re.search(rx, m) and n == name for rx, n, _, _ in LC.GAPS), name
    both = "压紧面高 41 mm，没有压紧件的压紧高度够得着；侧压器 04460：缺推压面高度范围"
    assert {n for rx, n, _, _ in LC.GAPS if re.search(rx, both)} >= {"侧推件不能用", "库存压板够不着"}
    for m in ("零件有限元没算", "没有查（前面的步骤没走到）", "F3：夹不住：工况载荷只能承受到 1.1 倍"):
        assert LC.SKIP.search(m)


def test_cases_from_corpus_keep_schematic_label():
    """七个案例：示意结论不当正式通过；要求倍数从结论原文读；补库清单有“侧推件不能用”一类且列出零件"""
    cases = json.loads((ROOT / "examples/fixtures/cases/cases.json").read_text(encoding="utf-8"))["cases"]
    assert [c["part"] for c in cases] == [p for _, p in TC.CASES]
    for _, part in TC.CASES:
        c = json.loads((ROOT / f"examples/fixtures/cases/{part}/case.json").read_text(encoding="utf-8"))
        ck = c["checks"]
        assert ck["夹得住"] != "pass" and ck["夹得住_示意"] is True
        assert ck["夹得住_要求"] and ck["夹得住_要求"] > 1
        assert c["crush"]["status"] == next(x for x in cases if x["part"] == part)["crush"]
    assert [x["part"] for x in cases if x["crush"] == "pass"] == ["nist_ftc_09", "wq_lowershaft"]      # S23：七类里两头都过的只有板和轴
    cov = json.loads((ROOT / "examples/fixtures/auto/library_coverage.json").read_text(encoding="utf-8"))
    side = next(g for g in cov["gaps"] if g["gap"] == "侧推件不能用")
    assert side["parts"] and side["count"] == len(side["parts"])


def test_gaps_list_missing_data_first_and_each_strap_once():
    """缺数据的不许被重复的提醒挤出清单（ADR-0260 S16）"""
    from tools.fixture_m1 import typical_cases as TC
    made = [["warn", f"压紧 F{k}：库存压板够不着，按自研压板族生成 8-abc（要做，{k} 件）"] for k in range(20)]
    got = TC.gaps({"items": {"夹得住": {"findings": [*made, ["unknown", "底面支承钉缺允许载荷：判不了"]]}}})
    assert len(got) == 2 and "支承钉缺允许载荷" in got[0]
