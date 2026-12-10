"""ADR-0212 F9-9 ①：已由人确认的有限元回归题（tests/regression/fea/<编号>/case.json），每次重算与预期比。

待审草稿不在这个目录，不会被收进来。状态 open 的是报了还没修的错：按已知未修（xfail，strict）跑，修好后报“意外通过”，
由人把状态改成 closed。
"""

from __future__ import annotations

import json

import pytest

from assist import fea_feedback as FB

CASES = FB.confirmed_cases()


@pytest.mark.parametrize("path", CASES, ids=[p.parent.name for p in CASES])
def test_confirmed_regression_case(path, request):
    from tests.test_fea_bench import _need_fea

    case = json.loads(path.read_text(encoding="utf-8"))
    assert case["confirmed_by"] and case["public_ok"], "回归题须由人确认、确认可公开"
    if case["status"] == "open":
        request.applymarker(pytest.mark.xfail(strict=True, reason=f"已知未修：{case['question']}"))
    _need_fea()
    got = FB.replay(path)
    assert got["verdict"] == "pass", got


def test_regression_dir_holds_only_confirmed_cases():
    for p in FB.CONFIRMED.rglob("*.json"):
        assert p.name == "case.json", f"回归题目录里只放已确认的 case.json：{p}"
