"""装夹候选的校核与 AI 出候选的流程（ADR-0164 第 5、5a 节）。不联网、不调用真实模型（AI 用写定的回答代替）。
零件、测试元件库在 examples/fixtures/（数值只用于测试，不是厂商数据）。"""

from __future__ import annotations

import pytest

from assist import fixture_design as D
from engine.fixture import plan as P
from engine.result import FAIL, PASS

PLATES, STOCK, COMPS, SETTINGS = D.load_stock()


def part(name):
    return D.load_part(D.CASES / f"{name}.json")


def cand(points, datums=("bottom", "front", "left"), clamp="top", count=2):
    return P.Candidate("人写的", datums, [P.CandPoint(n, f, p) for n, f, p in points], clamp, count)


def std_points(L, W, zs, A3y=None):
    return [("A1", "bottom", (20, 15, 0)), ("A2", "bottom", (L - 20, 15, 0)), ("A3", "bottom", (L / 2, A3y or W - 15, 0)),
            ("B1", "front", (30, 0, zs)), ("B2", "front", (L - 30, 0, zs)), ("C1", "left", (0, W / 2, zs))]


# 人改过后的候选（每个零件一个）：第 5 步验收“人改过后全部通过”
HUMAN = {
    "box-a": cand(std_points(150, 100, 20)),
    "box-b": cand(std_points(200, 120, 20)),
    "box-c": cand(std_points(120, 80, 30)),
    "plate-d": cand(std_points(300, 200, 10)),
    "plate-e": cand([("A1", "bottom", (20, 15, 0)), ("A2", "bottom", (230, 15, 0)), ("A3", "bottom", (125, 85, 0)),
                     ("B1", "front", (40, 0, 8)), ("B2", "front", (210, 0, 8)), ("C1", "left", (0, 50, 4))]),
}


@pytest.mark.parametrize("name", list(HUMAN))
def test_human_candidates_pass_all_checks(name):
    ev = P.evaluate(HUMAN[name], part(name), PLATES, STOCK, COMPS, SETTINGS)
    assert ev.passed, ev.feedback
    assert ev.table()["结构"] == PASS and ev.table()["F1"] == PASS and ev.table()["F2"] == PASS and ev.table()["F5"] == PASS
    assert ev.assembly.status == "ok" and ev.assembly.steps


def test_structure_errors_are_named():
    bad = cand(std_points(150, 100, 20)[:2] + std_points(150, 100, 20)[3:] + [("B3", "front", (75, 0, 40))])
    ev = P.evaluate(bad, part("box-a"), PLATES, STOCK, COMPS, SETTINGS)
    assert not ev.passed and any("bottom 上要 3 个点" in f for f in ev.feedback)
    ev = P.evaluate(cand(std_points(150, 100, 20), clamp="right"), part("box-a"), PLATES, STOCK, COMPS, SETTINGS)
    assert not ev.passed and any("从上往下压" in f for f in ev.feedback)
    ev = P.evaluate(cand(std_points(150, 100, 20), datums=("bottom", "front", "nowhere")), part("box-a"), PLATES, STOCK,
                    COMPS, SETTINGS)
    assert any("没有这些面" in f for f in ev.feedback)


def test_point_on_a_machined_face_or_off_its_face_fails_f2():
    pts = std_points(150, 100, 20)
    pts[3] = ("B1", "front", (30, 0, 20))
    on_machined = cand(pts, datums=("bottom", "back", "left"))      # 后面是要加工的面（箱体 A）
    ev = P.evaluate(P.edit(on_machined, {"B1": ("back", (30, 100, 20)), "B2": ("back", (120, 100, 20))}), part("box-a"),
                    PLATES, STOCK, COMPS, SETTINGS)
    assert not ev.passed and ev.table()["F2"] == FAIL and any("要加工" in f for f in ev.feedback)
    near_edge = P.edit(HUMAN["box-a"], {"A1": ("bottom", (1, 15, 0))})
    ev = P.evaluate(near_edge, part("box-a"), PLATES, STOCK, COMPS, SETTINGS)
    assert ev.table()["F2"] == FAIL and any("小于要求的 3 mm" in f for f in ev.feedback)


def test_laying_the_part_on_a_side_face():
    """箱体 B 侧放：第一基准是前面，第二是底面，第三是左面，压后面——程序先把零件转过去再拼"""
    pts = [("A1", "front", (20, 0, 15)), ("A2", "front", (180, 0, 15)), ("A3", "front", (100, 0, 45)),
           ("B1", "bottom", (30, 30, 0)), ("B2", "bottom", (170, 30, 0)), ("C1", "left", (0, 60, 30))]
    ev = P.evaluate(cand(pts, datums=("front", "bottom", "left"), clamp="back"), part("box-b"), PLATES, STOCK, COMPS,
                    SETTINGS)
    assert ev.table()["结构"] == PASS and ev.table()["F1"] == PASS
    assert ev.assembly is not None and ev.table()["F5"] in (PASS, FAIL)        # 拼不拼得出照实报


def test_missing_settings_are_unknown_not_pass():
    s = P.Settings(slide_mm=20, edge_margin_mm=None, clamp_margin_mm=None)
    ev = P.evaluate(HUMAN["box-a"], part("box-a"), PLATES, STOCK, COMPS, s)
    assert ev.table()["F2"] == "unknown" and ev.table()["F5"] == "unknown"
    assert ev.passed                                                           # 没有 fail；unknown 照实标出
    assert any("余量没给" in f for f in ev.feedback)


# ---------- AI 流程（写定的回答代替真实模型）----------

def as_tool(c: P.Candidate) -> dict:
    return {"name": c.name, "datums": list(c.datums), "points": [{"name": p.name, "face": p.face, "point": list(p.point)}
                                                                  for p in c.points],
            "clamp_face": c.clamp_face, "clamp_count": c.clamp_count, "reason": "测试"}


class Scripted:
    def __init__(self, answers):
        self.answers, self.requests = list(answers), []

    def complete(self, req):
        self.requests.append(req)
        return {"tool_input": self.answers.pop(0), "provider": "test", "model": req["model"]}


def test_ai_gets_one_revision_with_the_reasons():
    bad = as_tool(cand(std_points(150, 100, 20), clamp="right"))
    good = as_tool(HUMAN["box-a"])
    client = Scripted([{"candidates": [bad]}, {"candidates": [good]}])
    res = D.design(part("box-a"), client, PLATES, STOCK, COMPS, SETTINGS)
    assert res["first_candidate_passed"] is False and res["passed_after_revision"] is True and len(res["rounds"]) == 2
    assert "从上往下压" in client.requests[1]["user"] and "请改一次" in client.requests[1]["user"]


def test_ai_passing_first_time_stops_after_one_round():
    client = Scripted([{"candidates": [as_tool(HUMAN["box-b"])]}])
    res = D.design(part("box-b"), client, PLATES, STOCK, COMPS, SETTINGS)
    assert res["first_candidate_passed"] and len(res["rounds"]) == 1
    req = client.requests[0]
    assert req["tool"]["name"] == "propose_fixturing" and "要加工的面：right" in req["user"]


def test_malformed_ai_candidate_is_recorded_not_crashing():
    client = Scripted([{"candidates": [{"datums": ["bottom"], "points": "?"}]}, {"candidates": []}])
    res = D.design(part("box-a"), client, PLATES, STOCK, COMPS, SETTINGS)
    assert res["passed_after_revision"] is False
    assert res["rounds"][0]["candidates"][0]["table"] == {"结构": "fail"}


def test_recorded_runs_replay_if_present(tmp_path):
    """真实模型的录制（手动工作流 fixture-ai-eval.yml 产生）存在时：按录下的模型回放 5 个零件，结论与当时记下的一致"""
    import json

    results = sorted((D.RECORDINGS_DIR / "results").glob("*.json")) if D.RECORDINGS_DIR.exists() else []
    if not results:
        pytest.skip("还没有真实模型的录制")
    for f in results:
        saved = json.loads(f.read_text(encoding="utf-8"))
        model = saved[0]["rounds"][0]["model"]
        out = tmp_path / f.name
        D.main(["--all", "--model", model, "-o", str(out)])
        again = json.loads(out.read_text(encoding="utf-8"))
        assert [(r["first_candidate_passed"], r["passed_after_revision"]) for r in again] == \
            [(r["first_candidate_passed"], r["passed_after_revision"]) for r in saved], f.name
