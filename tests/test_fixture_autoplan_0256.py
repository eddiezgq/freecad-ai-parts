"""ADR-0256 T3：按装夹码自动写装夹（engine/fixture/autoplan），接现有拼装、校核。只读仓库里的零件几何。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.fixture import autoplan as AP
from engine.fixture import clampcode as C
from engine.fixture import connect
from engine.fixture import realpart as R
from engine.fixture import topology as T

ROOT = Path(__file__).resolve().parents[1]


def _g(p: str) -> dict:
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def _plan(p: str):
    g = _g(p)
    rec = T.recognize(g)
    return g, rec, AP.build(g, rec, C.code(g, rec))


def test_lower_housing_auto_setup_uses_the_process_holes():
    g, _rec, b = _plan("examples/fixtures/m1/wqls_l_geometry.json")
    assert b["ok"] and b["mode"] == "plane+2holes"
    assert [x["method"] for x in b["setup"]["locating"]] == ["plane", "round_pin", "diamond_pin"]
    mf = [R.ModelFace.from_dict(f) for f in g["faces"]]
    req = _g("examples/partreq/wqls_hsg_l.json")
    proc, _ = R.feature_faces(next(f for f in req["features"] if f["id"] == "proc"), mf)
    pins = [R.feature_faces(b["feats"][k], mf)[0][0] for k in ("pin1", "pin2")]
    assert sorted(pins) == sorted(proc)                                  # 自动选的销孔就是工序用的工艺孔


def test_block_gets_three_point_supports():
    *_, b = _plan("examples/fixtures/parts/nist_ftc_06_geometry.json")
    assert b["ok"] and b["mode"] == "3-2-1"
    assert [(x["method"], x["dof"]) for x in b["setup"]["locating"]] == [("point_supports", 3), ("point_supports", 2), ("point_supports", 1)]


def test_mode_the_assembler_cannot_build_is_reported_not_forced():
    *_, b = _plan("examples/fixtures/parts/nist_ftc_11_geometry.json")      # 垫圈：首选孔加端面
    assert not b["ok"] and "还不会拼" in b["why"][0]


def test_negative_quarter_turn_is_normalised():
    """旧缺陷：退转向时传 −90° 出错"""
    assert connect._rot(1.0, 2.0, -90) == connect._rot(1.0, 2.0, 270)


ASSEMBLES = ["examples/fixtures/m1/wqls_l_geometry.json", "examples/fixtures/m1/wqls_u_geometry.json",
             "examples/fixtures/parts/nist_ctc_03_geometry.json", "examples/fixtures/parts/nist_ftc_07_geometry.json",
             "examples/fixtures/parts/nist_ftc_08_geometry.json", "examples/fixtures/parts/nist_ftc_09_geometry.json",
             "examples/fixtures/parts/wq_bodyts_geometry.json"]


@pytest.mark.parametrize("path", ASSEMBLES, ids=lambda p: Path(p).stem)
def test_parts_that_assemble_after_round_two(path):
    """第二轮修好以后一面两销自动写出来、装得上通过的 7 个（以后修好的零件往这里加）"""
    from tools.fixture_m1 import auto_plan as AU
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    r = AU.one(path, AU.settings(), rp, rc)
    assert r["runs"]["test"]["items"]["装得上"]["status"] == "pass", r["runs"]["test"]["items"]["装得上"]["findings"]
    # 第三轮加了压紧：压不上时拼装搜索要把压紧位置都试过才认输，最慢的零件约 90 秒（目标一分钟，下一轮先查够不够得着再搜）
    assert r["seconds"]["合计"] < 180
    hold = r["runs"]["test"]["items"]["夹得住"]
    assert hold["status"] in ("fail", "unknown") and any("压紧" in f[1] for f in hold["findings"])   # 压紧拼了，结果照实写


def test_half_cylinder_pin_holes_are_merged():
    """CTC-04 的孔导出成两个半圆柱：销孔特征带两块面，拼装器合成一段孔"""
    from engine.fixture import realpins as RP
    g, _rec, b = _plan("examples/fixtures/parts/nist_ctc_04_geometry.json")
    mf = [R.ModelFace.from_dict(f) for f in g["faces"]]
    got, _ = R.feature_faces(b["feats"]["pin1"], mf)
    assert len(got) == 2
    m = RP._merge_cyl([g["faces"][i] for i in got])
    assert m is not None and abs(m["area_mm2"] - sum(g["faces"][i]["area_mm2"] for i in got)) < 1e-9
