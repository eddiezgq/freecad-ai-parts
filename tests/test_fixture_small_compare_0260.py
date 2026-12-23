"""ADR-0260 S9：小零件大砖、小砖并排比——谁算小零件、小件档载荷、压板盖住多少（手算对照）、挑选规矩、盘套整条跑通。"""
import json
import math
from pathlib import Path

import pytest

import tools.fixture_m1.auto_plan as AU
from tools.fixture_m1 import run_job as J
from tools.fixture_m1 import small_bricks as SB

ROOT = Path(__file__).resolve().parents[1]
T = AU.load_table()


def _geom(p):
    return json.loads((ROOT / f"examples/fixtures/parts/{p}_geometry.json").read_text(encoding="utf-8"))


def test_which_parts_are_small():
    small = {Path(p).stem.replace("_geometry", "") for p in AU.corpus() if SB.is_small(json.loads((ROOT / p).read_text(encoding="utf-8")), T)}
    assert small == {"wq_takeuplever", "wq_takeuplink", "nist_ftc_11", "wq_bodyts", "wq_gr203"}


def test_small_load_replaces_only_the_tool_and_feeds():
    s = AU.load_table(small=True)
    assert [s["params"][k]["value"] for k in ("d_mm", "teeth", "fz_mm", "ap_mm", "kappa_deg")] == [16, 4, 0.05, 0.5, 90]
    assert s["params"]["ae"] == T["params"]["ae"] and s["safety_factor"] == T["safety_factor"]
    a, b = AU.illustrative("wq_takeuplever", "3-2-1", [0], 13.0), AU.illustrative("wq_takeuplever", "3-2-1", [0], 13.0, True)
    # 手算（C45E：kc1.1 2220、mc 0.14，切宽 13）：每齿 2220 × (ap/sinκ) × (fz·sinκ·sinφ)^0.86；φ 从 90° 起算不到就取最大切厚处
    # 小件档 Ø16 切宽过半，最大切厚 = fz，同时 2 齿；普通档 Ø50 切宽 13，cosφ = 1 − 26/50，同时 1 齿
    assert b[1].cutting.fc_n == pytest.approx(2 * 2220 * 0.5 * 0.05 ** 0.86, rel=1e-3)
    k = math.sin(math.pi / 4)
    assert a[1].cutting.fc_n == pytest.approx(2220 * (2 / k) * (0.15 * k * math.sin(math.acos(1 - 26 / 50))) ** 0.86, rel=1e-3)
    assert a[0].safety_factor == b[0].safety_factor and "tier" in b[2] and "tier" not in a[2]
    assert all(v["tier"] == "示意值" for v in T["small_part"]["params"].values())


def _plate_part(holes=()):
    sq = [[0, 0, 10], [100, 0, 10], [100, 50, 10], [0, 50, 10]]
    return {"bbox_mm": [[0, 0, 0], [100, 50, 10]],
            "faces": [{"surface": "plane", "normal": [0, 0, 1], "outline": sq, "holes": list(holes)},
                      {"surface": "plane", "normal": [1, 0, 0], "outline": [[100, 0, 0], [100, 50, 0], [100, 50, 10], [100, 0, 10]], "holes": []}]}


def _run(boxes, pose=(0, 0.0, 0.0, 0.0)):
    return {"rotation": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
            "assembly": {"status": "ok", "pose": list(pose), "columns": [
                {"press": [0, 0, 0], "parts": [{"solids": boxes}]}, {"press": None, "parts": [{"solids": [[[0, 0, 0], [100, 50, 5]]]}]}]}}


def test_cover_by_hand():
    # 100 × 50 的板，压板盖 x −20…20、y 10…40：20 × 30 / 5000 = 12%；支承柱（没有压紧点）不算
    assert SB.clamp_cover(_run([[[-20, 10, 10], [20, 40, 30]]]), _plate_part()) == pytest.approx(0.12, abs=0.005)
    # 两块重叠的只算一次
    assert SB.clamp_cover(_run([[[-20, 10, 10], [20, 40, 30]], [[-5, 10, 10], [20, 40, 30]]]), _plate_part()) == pytest.approx(0.12, abs=0.005)
    # 中间 40 × 20 的孔不算零件：600 / (5000 − 800)
    h = [[30, 15, 10], [70, 15, 10], [70, 35, 10], [30, 35, 10]]
    assert SB.clamp_cover(_run([[[-20, 10, 10], [20, 40, 30]]]), _plate_part([h])) == pytest.approx(600 / 4200, abs=0.005)
    # 零件转 90°、平移后：零件占 x −50…0、y 0…100
    assert SB.clamp_cover(_run([[[-60, 0, 10], [10, 25, 30]]], (90, 0.0, 0.0, 0.0)), _plate_part()) == pytest.approx(0.25, abs=0.005)
    assert SB.clamp_cover({"rotation": None}, _plate_part()) is None


def _s(**k):
    return {"assembled": True, "other_fails": 0, "label": "示意通过", "s": 10.0, "cover": 0.5, "clamps": 2} | k


def test_choice_rules():
    assert SB.better(_s(), _s(s=5.0, cover=0.3))[0]                                   # 都过关：盖得少的
    assert not SB.better(_s(cover=0.3), _s(s=50.0, cover=0.4))[0]
    assert not SB.better(_s(), _s(cover=0.495))[0]                                    # 差不多：留大砖
    assert not SB.better(_s(), _s(label="示意不通过", s=3.0, cover=0.1))[0]           # 没过关的盖得再少也不用
    assert SB.better(_s(label="示意不通过", s=1.0), _s())[0]
    assert SB.better(_s(label="示意不通过", s=1.0), _s(label="示意不通过", s=1.2))[0]
    assert not SB.better(_s(label="示意不通过", s=1.0), _s(label="示意不通过", s=1.02))[0]
    assert not SB.better(_s(), _s(other_fails=1, cover=0.1))[0]
    none = SB.summary(None, {})
    assert not SB.better(none, none)[0] and SB.better(none, _s())[0] and not SB.better(_s(), none)[0]
    assert not SB.better(_s(cover=None), _s(cover=0.1))[0]                            # 量不出就不换


def test_disc_end_to_end():
    rp, rc = J.real_library()
    cfg = AU.settings()
    cfg = {**cfg, "libraries": {"real": cfg["libraries"]["real"]}}
    r = AU.one("examples/fixtures/parts/nist_ftc_11_geometry.json", cfg, rp, rc, more=True)
    k = r["runs"]["real"]["kits"]
    assert set(k["table"]) == set(SB.KITS) and all(set(v) == set(SB.LOADS) for v in k["table"].values())
    assert all(v["assembled"] and 0 <= v["cover"] <= 1 for t in k["table"].values() for v in t.values())
    assert k["table"]["小砖"]["小件档"]["s"] > k["table"]["小砖"]["普通档"]["s"]
    assert k["used"] == ("小砖" if SB.better(k["table"]["大砖"]["小件档"], k["table"]["小砖"]["小件档"])[0] else "大砖")
    assert "小件档" in r["runs"]["real"]["notes"][-1] and "普通档" in r["runs"]["real"]["notes"][-1]


def test_a_failed_hold_is_not_called_unknown():
    run = _run([[[-20, 10, 10], [20, 40, 30]]]) | {"items": {"夹得住": {"status": "fail", "findings": [["fail", "压板弯曲不行"]]}}}
    x = SB.summary(run, _plate_part())
    assert x["label"] == "不通过" and x["other_fails"] == 1 and not SB.passed(x)


def test_base_plate_goes_into_the_list():
    rp, _ = J.real_library()
    base = SB.base_plate(rp)
    assert base["model"] == "01126-21240060"
    ad = SB.adapters(base)
    run = {"assembly": {"plate": ad[0]["id"], "steps": ["底板 x 放平。"]}, "bom_lines": [{"id": ad[0]["id"], "count": 1, "source": "底板（库存没登记件数）"}]}
    SB.add_base(run, base)
    assert [b["id"] for b in run["bom_lines"]] == [ad[0]["id"], base["id"], "ISO4762-M12x25-8.8", "PIN-D12"] and "自研" in run["bom_lines"][0]["source"]
    assert "M12×25" in run["assembly"]["steps"][0]
