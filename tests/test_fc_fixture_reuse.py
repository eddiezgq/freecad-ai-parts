"""相似零件找旧夹具一路走到程序（ADR-0164 第 11 节，第 7 步验收）：箱体 B 接问渠CAM 出程序、存成夹具记录（含放行程序的指纹）；
箱体 B 的变体（长边加 5%，加工特征跟着挪）找回这份记录、用旧那套元件拼、再接问渠CAM 出程序。要 FreeCAD；约一两分钟。"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

pytestmark = pytest.mark.freecad

FC = pytest.importorskip("freecad_addon.fc.fixture_cam")


def test_similar_part_reuses_the_old_fixture_all_the_way_to_a_program(tmp_path):
    from assist import fixture_design as D
    from engine.fixture import inventory as I
    from engine.fixture import plan as P
    from engine.fixture import similar as S
    from kb.fixture_store import FixtureStore
    from tests.test_fixture_similar import scaled

    pl, st, co, se = D.load_stock()
    se = replace(se, clearance_mm=10.0)
    res = json.loads(max((D.RECORDINGS_DIR / "results").glob("claude-*.json")).read_text(encoding="utf-8"))
    part = D.load_part(D.CASES / "box-b.json")
    cand = P.candidate_from_tool(next(x for x in res if x["part"] == part.name)["rounds"][0]["candidates"][0]["candidate"])
    job = FC.load_job(D.CASES / "cam" / "box-b.json")
    store = FixtureStore(tmp_path)
    store.receive({**st, **{p["id"]: 1 for p in pl}}, "张工")

    r = FC.run(part, job, cand, pl, st, co, se, ack_unknowns=True)
    assert r.evaluation.passed
    progs = FC.released_programs(part.name, r.cam)
    assert progs
    rec = I.build_record(store.next_id(), part, cand, se, r.evaluation, co, pl, "李工", "2026-12-03T20:00:00-05:00",
                         features=job.features, programs=progs)
    store.save(rec)

    v = scaled(part, 0, 1.05)
    feats = []
    for f in job.features:                                    # 加工特征跟着长边挪（x 乘 1.05）
        g = dict(f)
        if f["type"] == "pocket":
            b = list(f["box"])
            g["box"] = [b[0] * 1.05, b[1], b[2], b[3] * 1.05, b[4], b[5]]
        else:
            g["x"] = f["x"] * 1.05
        feats.append(g)
    vjob = replace(job, features=feats)
    found = S.rank(v, store.records(), feats)
    assert found[0].record_id == rec["id"]
    ru = S.reuse(store.record(rec["id"]), v, pl, store.stock(), co, se)
    assert ru.usable and ru.kind in (S.KIND_SAME, S.KIND_MOVED)
    r2 = FC.run(v, vjob, ru.candidate, ru.plates, ru.stock, co, se, ack_unknowns=True)
    assert r2.evaluation.passed and r2.evaluation.results["F6"].status != "fail"
    assert FC.released_programs(v.name, r2.cam)
    assert set(r2.evaluation.assembly.bom) <= set(rec["bom"])
