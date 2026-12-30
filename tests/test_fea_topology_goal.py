"""按安全系数找最轻：整条流程怎么走、怎么说（细则-F23）。优化、做实体、有限元都用假的，只看判断"""

from __future__ import annotations

import json

import numpy as np
import pytest

from analysis.fea import trust
from analysis.fea.topology import study as T


def _result(safe, move=0.1, sy=276.0):
    return {"status": "ok", "messages": [], "data": {"steps": [{"type": "static", "vm_max_mpa": sy / s, "strength_mpa": sy, "u_max_mm": move} for s in safe]}}


@pytest.fixture
def go(monkeypatch, tmp_path):
    """law(用料) → 各静力步的安全系数；None 是断开；full：完整核查时应力高多少"""
    from analysis import fea

    def run(law, goal=None, full=1.0, least=0.0, own=(3.0,), move=lambda _r: 0.1, verdict="pass"):
        now = {}

        class P:
            keep = np.zeros((4, 4, 4), bool)
            active = np.ones((4, 4, 4), bool)

            def density(self, x, _b):
                return x
        monkeypatch.setattr(fea, "run_study", lambda s, *_a: _result(own) if s == {"own": 1} else _result(law(now["r"]), move(now["r"])))
        monkeypatch.setattr(T.stress, "optimize", lambda _P, _s, _l, ratio, *_a, **_k: now.update(r=max(ratio, least)) or {"ratio": max(ratio, least)})
        monkeypatch.setattr(T.stress, "rim", lambda *_a: None)
        monkeypatch.setattr(T, "new_study", lambda *_a: {"new": 1})
        monkeypatch.setattr(T, "_match_faces", lambda *_a: {})

        def build(_M, _r, ratio, *_a, **_k):
            if law(ratio) is None:
                return {}, [trust.item("连通", trust.FAIL, "没有连成一块")], None, False
            return {"step_path": "x", "volume_mm3": 1000 * ratio}, [], None, True

        def finish(_M, r, ratio, *_a, **k):
            assert k["deliver"] is False
            (tmp_path / "result.json").write_text(json.dumps(_result([v * full for v in law(ratio)], move(ratio))), encoding="utf-8")
            return {"verify_dir": str(tmp_path), "verify": {"vm_max_mpa": 1}, "trust": {"items": [trust.item("复核", verdict, "—")], "verdict": verdict}}
        monkeypatch.setattr(T, "_build", build)
        monkeypatch.setattr(T, "_finish", finish)
        M = {"active": P.active, "keep": P.keep, "size": (1, 1, 1), "faces": {}, "keep_faces": []}
        return T._lightest(M, P(), {"min_size_mm": 2, "goal": {"type": "lightest", "safety_factor": 2.0, **(goal or {})}}, {"own": 1}, "ccx", tmp_path, {}, 7e4, 0.33, 2700, None)
    return run


def _items(d):
    return {i["name"]: (i["verdict"], i["text"]) for i in d["trust"]["items"]}


def test_worst_case_decides(go):
    """标准题 4：两个工况，看差的那个"""
    g, [d] = go(lambda r: (9 * r, 4.2 * r))
    assert g["state"] == "found" and d["trust"]["verdict"] == "pass"
    best = min(t["ratio"] for t in g["tries"] if t["margin"] >= 1)
    assert 0.476 <= best <= 0.51 and _items(d)["安全系数"][1].startswith(f"{4.2 * best:.2f}")


def test_part_too_weak_to_start_with(go):
    g, ds = go(lambda r: (1.5 * r,), own=(1.5,))
    assert ds == [] and g["state"] == "original" and g["tries"] == [] and "只有 1.50，不到要求的 2" in g["text"]


def test_movement_limit_counts_too(go):
    g, ds = go(lambda r: (9 * r,), goal={"displacement_max_mm": 0.05})
    assert ds == [] and "最大位移就有 0.1 mm，超过要求的 0.05 mm" in g["text"]
    g, [d] = go(lambda r: (30 * r,), goal={"displacement_max_mm": 0.25}, move=lambda r: 0.1 / r)
    assert g["state"] == "found" and 0.4 <= min(t["ratio"] for t in g["tries"] if t["margin"] >= 1) <= 0.435 and _items(d)["最大位移"][0] == "pass"


def test_strength_is_not_the_limit(go):
    g, [d] = go(lambda r: (80 * r,), own=(80.0,))
    assert g["state"] == "floor" and len(g["tries"]) == 1 and "强度不是瓶颈" in _items(d)["够不够轻"][1] and d["trust"]["verdict"] == "pass"


def test_full_check_overrules_the_quick_one(go):
    """快算说够、细算说不够：不能给出去，往上再试；给出的那个细算也够"""
    g, ds = go(lambda r: (4.2 * r,), full=0.97)
    for d in ds:
        assert float(_items(d)["安全系数"][1].split("（")[0]) >= 2
    assert ds or g["state"] == "none"
    assert any(t["why"] == "完整核查时应力更高" for t in g["tries"]) or ds


def test_unverified_result_is_not_called_ok(go):
    _g, [d] = go(lambda r: (4.2 * r,), verdict="unknown")
    assert _items(d)["安全系数"][0] == "unknown" and d["trust"]["verdict"] == "unknown"


def test_nothing_reaches_it(go):
    g, ds = go(lambda _r: None)
    assert ds == [] and g["state"] == "none" and all(t["why"] == "没有连成一块" for t in g["tries"])


def test_walls_cannot_get_any_thinner(go):
    """壁厚要求下最轻只能做到 52 %：给的就是 52 %，说清楚不是没找准"""
    g, [d] = go(lambda r: (9 * r,), least=0.52, own=(9.0,))
    assert g["state"] == "floor" and [t["ratio"] for t in g["tries"]] == [0.52] and "把最小壁厚调小再算" in _items(d)["够不够轻"][1]
