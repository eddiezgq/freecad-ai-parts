"""组合夹具一路走到数控程序（ADR-0164 第 10 节，第 6 步验收）：箱体 B、板 D 带加工特征，AI 的第一个候选（录制）、测试元件库、
示例机床 EX-VMC：拼装时排除刀具扫掠区，整机仿真不碰、程序放行；反例——拼装时不排除扫掠区，整机仿真拦下来、不出程序。
未知项由测试确认（真用时人逐条看过再确认）。要 FreeCAD；每个零件约一两分钟。"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

pytestmark = pytest.mark.freecad

FC = pytest.importorskip("freecad_addon.fc.fixture_cam")


def _setup(name):
    from assist import fixture_design as D
    from engine.fixture import plan as P

    pl, st, co, se = D.load_stock()
    res = json.loads(max((D.RECORDINGS_DIR / "results").glob("claude-*.json")).read_text(encoding="utf-8"))
    part = D.load_part(D.CASES / f"{name}.json")
    cd = next(x for x in res if x["part"] == part.name)["rounds"][0]["candidates"][0]["candidate"]
    return part, FC.load_job(D.CASES / "cam" / f"{name}.json"), P.candidate_from_tool(cd), pl, st, co, replace(se, clearance_mm=10.0)


@pytest.mark.parametrize("name", ["box-b", "plate-d"])
def test_fixture_to_released_program(name):
    part, job, cand, pl, st, co, se = _setup(name)
    r = FC.run(part, job, cand, pl, st, co, se, ack_unknowns=True)
    ev = r.evaluation
    assert ev.passed and ev.results["F6"].status != "fail"
    assert any("刀具、刀杆、刀柄沿切削走刀扫过的区域" in f.message for f in ev.results["F4"].findings)
    progs = r.cam["data"]["programs"]
    assert progs and all(p.get("release") for p in progs)
    clear = max(f["box_mm"][5] for f in r.fixtures if f["id"] != "plate") + 10.0
    assert all(mv["z"] >= clear - 1e-6 for op in r.program["ops"] for mv in op["moves"] if mv["t"] == "rapid")


def test_without_keepout_the_machine_simulation_stops_it():
    part, job, cand, pl, st, co, se = _setup("box-b")
    r = FC.run(part, job, cand, pl, st, co, se, ack_unknowns=True, use_keepout=False)
    f6 = r.evaluation.results["F6"]
    assert f6.status == "fail" and not r.evaluation.passed
    assert any("碰到夹具" in f.message for f in f6.findings)
    assert not any(p.get("release") for p in r.cam["data"]["programs"])


def test_missing_clearance_gives_no_program():
    part, job, cand, pl, st, co, se = _setup("box-b")
    r = FC.run(part, job, cand, pl, st, co, replace(se, clearance_mm=None))
    assert r.cam is None and r.evaluation.results["F6"].status == "unknown"
