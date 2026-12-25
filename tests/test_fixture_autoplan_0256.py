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
    # 第四轮：先只拼定位、查压板够不够得着、只压最高的面，压不上不再白搜（第三轮最慢约 90 秒）
    assert r["seconds"]["合计"] < 60
    hold = r["runs"]["test"]["items"]["夹得住"]
    # 压紧拼了，结果照实写；机壳上件改拉紧（ADR-0260 S5 第六步）：查拉紧拼了、只差拉紧力出处，没有一条判不通过
    kw = "拉紧" if "wqls_u" in path else "压紧"
    assert hold["status"] in ("fail", "unknown") and any(kw in f[1] for f in hold["findings"])
    if kw == "拉紧":
        assert hold["status"] == "unknown" and not any(f[0] == "fail" for f in hold["findings"])


def test_half_cylinder_pin_holes_are_merged():
    """CTC-04 的孔导出成两个半圆柱：销孔特征带两块面，拼装器合成一段孔"""
    from engine.fixture import realpins as RP
    g, _rec, b = _plan("examples/fixtures/parts/nist_ctc_04_geometry.json")
    mf = [R.ModelFace.from_dict(f) for f in g["faces"]]
    got, _ = R.feature_faces(b["feats"]["pin1"], mf)
    assert len(got) == 2
    m = RP._merge_cyl([g["faces"][i] for i in got])
    assert m is not None and abs(m["area_mm2"] - sum(g["faces"][i]["area_mm2"] for i in got)) < 1e-9


PRESSED = ["examples/fixtures/m1/wqls_l_geometry.json", "examples/fixtures/parts/nist_ftc_07_geometry.json",
           "examples/fixtures/parts/wq_bodyts_geometry.json"]


@pytest.mark.parametrize("path", PRESSED, ids=lambda p: Path(p).stem)
def test_press_clamps_assembled_on_the_top_face(path):
    """第四轮：压紧面是零件最高的面时外包在那里截平，测试库的压板压得上（2 点）。
    ADR-0260 S2a 起没有工序数据时用示意切削载荷算 F3：夹得住记“示意通过 / 示意不通过”（原来没有载荷，照实判不了）"""
    from tools.fixture_m1 import auto_plan as AU
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    r = AU.one(path, AU.settings(), rp, rc)
    run = r["runs"]["test"]
    straps = sum(n for cid, n in run["assembly"]["bom"].items() if ".cs-" in cid)
    assert straps == 2, run["assembly"]["bom"]
    hold = run["items"]["夹得住"]
    assert any("离底板面" in f[1] and f[0] == "pass" for f in hold["findings"])
    assert hold.get("label") in ("示意通过", "示意不通过")                       # F3 真算了，而且记成示意结论
    assert any(f[1].startswith("F3：") for f in hold["findings"])
    assert any(f[1].startswith("用了示意值") for f in hold["findings"])


def test_press_needs_reported_when_no_strap_reaches():
    """FTC-09 是 3 mm 薄板：压紧点只离底板面 13 mm，测试压板最低压 20 mm——不进压紧搜索，报要多高、伸多远"""
    from tools.fixture_m1 import auto_plan as AU
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    r = AU.one("examples/fixtures/parts/nist_ftc_09_geometry.json", AU.settings(), rp, rc, design=False)
    f = [x[1] for x in r["runs"]["test"]["items"]["夹得住"]["findings"]]
    assert any("离底板面 13.04 mm" in x for x in f) and any("没有一种够得着" in x for x in f)
    assert r["seconds"]["合计"] < 10


def test_designed_strap_closes_the_ftc09_gap():
    """ADR-0260 S5：库存、目录都没有够得着 13 mm 的压板时按自研压板族生成（S16 起先从压板系列里挑，不许用系列时按需求定做）——真件库也拼出定位（支承改成定位板上的垫）和两个压紧点，
    清单里压板写“要做”、后端支承钉单列"""
    from tools.fixture_m1 import auto_plan as AU
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    for series, body in ((True, ".css-m12-"), (False, "csh-m12-110x40x30")):
        with AU.straps(series):
            r = AU.one("examples/fixtures/parts/nist_ftc_09_geometry.json", AU.settings(), rp, rc)
        for k in ("real", "test"):
            v = r["runs"][k]
            assert v["assembly"]["status"] == "ok" and v["system"]["locating"]["status"] == "pass"
            assert sum(1 for x in v["system"]["rows"] if x["role"] == "clamp") == 2
            src = {b["id"]: b["source"] for b in v["bom_lines"]}
            strap = next(i for i in src if body in i)
            assert src[strap] == "要做（自研设计件）"
            pads = any(i.endswith("02040-110") for i in src)                  # 定做的后端搁支承钉；系列的照记下的落法
            assert pads if not series else pads == any(s["landing"] == "pad" for s in v["straps"].values())


def test_same_size_zones_design_one_strap():
    """两个压紧区要的高度、伸出一样：生成同一件，只记一次（清单里后端支承钉不重复加）"""
    from engine.fixture import assemble as A
    from engine.fixture import gap as G
    from engine.fixture import realpart as R
    from engine.fixture import realpins as RPN
    from engine.result import CheckResult
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    plate = next(p for p in rp if p["id"].endswith("01126-21240060"))
    zones = [A.ClampZone(f"压紧 F{k}", ((0, 0), (10, 0), (10, 10)), 13.0, 1, 2.0) for k in (1, 2)]
    needs = [G.PressNeed(z.name, (0.0, 0.0, 13.04), 13.04, 36.69) for z in zones]
    res, st = R.Result("T"), CheckResult("结构")
    made = RPN.design_straps(needs, zones, plate, rc, res, st)
    assert len(made) == 1 and len(res.designed) == 1
    assert sum("按自研压板族生成" in f.message for f in st.findings) == 1
