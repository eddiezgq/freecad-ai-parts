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

    def run(law, goal=None, full=1.0, least=0.0, own=(3.0,), move=lambda _r: 0.1, verdict="pass", wall=lambda _r: 6.0):
        now = {}

        class P:
            keep = np.zeros((4, 4, 4), bool)
            active = np.ones((4, 4, 4), bool)

            def density(self, x, _b):
                return x
        monkeypatch.setattr(fea, "run_study", lambda s, *_a: _result(own) if s == {"own": 1} else _result(law(now["r"]), move(now["r"])))
        monkeypatch.setattr(T.stress, "optimize", lambda _P, _s, _l, ratio, *_a, **_k: now.update(r=max(ratio, least)) or {"ratio": max(ratio, least), "bound": 1.0})
        monkeypatch.setattr(T.stress, "rim", lambda *_a: None)
        monkeypatch.setattr(T, "new_study", lambda *_a: {"new": 1})
        monkeypatch.setattr(T, "_match_faces", lambda *_a: {})

        def build(_M, r, ratio, *_a, **_k):
            now.setdefault("bounds", []).append(r["bound"])
            if law(ratio) is None:
                return {}, [trust.item("连通", trust.FAIL, "没有连成一块")], None, False
            t = wall(ratio)
            return {"step_path": "x", "volume_mm3": 1000 * ratio, "thinnest_mm": t}, [trust.item("最小壁厚", trust.PASS if t >= 4.8 else trust.UNKNOWN, f"{t}")], None, True

        def finish(_M, r, ratio, *_a, **k):
            assert k["deliver"] is False
            (tmp_path / "result.json").write_text(json.dumps(_result([v * full for v in law(ratio)], move(ratio))), encoding="utf-8")
            return {"verify_dir": str(tmp_path), "verify": {"vm_max_mpa": 1}, "trust": {"items": [trust.item("复核", verdict, "—")], "verdict": verdict}}
        monkeypatch.setattr(T, "_build", build)
        monkeypatch.setattr(T, "_finish", finish)
        M = {"active": P.active, "keep": P.keep, "size": (1, 1, 1), "faces": {}, "keep_faces": []}
        run.bounds = now.setdefault("bounds", [])
        return T._lightest(M, P(), {"min_size_mm": 6, "goal": {"type": "lightest", "safety_factor": 2.0, **(goal or {})}}, {"own": 1}, "ccx", tmp_path, {}, 7e4, 0.33, 2700, None)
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
    assert set(go.bounds) == {None}                                  # 下限是按要的用料算的，不和 52 % 的比


def test_bound_is_compared_at_the_same_material(go):
    go(lambda r: (4 * r,))
    assert set(go.bounds) == {1.0}


def test_stopped_early_keeps_what_already_passed(go, monkeypatch):
    """第二次试的时候点了停止：第一次达标的留着，写明没做完整核查；一个都没达标就照旧算停了"""
    from analysis.fea.topology import core

    real, n = T._look_quick, []

    def stop_second(*a):
        n.append(1)
        if len(n) == 2:
            raise core.Cancelled("已停止")
        return real(*a)
    monkeypatch.setattr(T, "_look_quick", stop_second)
    g, [d] = go(lambda r: (4.2 * r,))
    assert g["state"] == "stopped" and d["trust"]["verdict"] == "unknown" and "只做过一层网格" in _items(d)["复核"][1] and "verify" not in d and d["step_path"]
    n.clear()
    with pytest.raises(core.Cancelled):
        go(lambda r: (3.1 * r,))


def test_shape_with_a_wall_too_thin_is_not_delivered(go):
    """够结实但壁太薄（服务器 7.13.8：留 48 %、安全系数够，外缘的壁 4.3 mm，要求 6）：不交出去，往上加料，给壁够厚的那个"""
    g, [d] = go(lambda r: (4.2 * r,), wall=lambda r: 10 * r)      # 48 % 就够结实，壁要 48 % 以上才够
    assert d["trust"]["verdict"] == "pass" and g["state"] == "found"
    g, [d] = go(lambda r: (6 * r,), own=(9.0,), wall=lambda r: 9 * r)       # 34 % 就够结实，壁要 53.4 %
    thin = [t for t in g["tries"] if t["margin"] is None]
    assert thin and all("不到最小壁厚" in t["why"] for t in thin)
    assert d["trust"]["verdict"] == "pass" and 0.533 <= T.lightest.best(g["tries"])["ratio"] <= 0.57


STUDY = {"format": "fea-study/1", "name": "a", "bodies": [{"id": "b", "step_path": "b.step", "material": "6061-T6"}], "supports": [{"type": "fixed", "body": "b", "faces": [1]}],
         "loads": [{"type": "force", "body": "b", "faces": [2], "vector_n": [0, 0, -100]}], "steps": [{"id": "s", "type": "static"}]}


def test_panel_builds_the_goal():
    from freecad_addon.fc import fem_topo as G

    cfg = {"goal": "lightest", "safety": "2", "move": "", "ratios": "35", "min_size": "6"}
    s = G.build(STUDY, cfg)
    assert s["goal"] == {"type": "lightest", "safety_factor": 2} and "volume_ratios" not in s
    assert G.build(STUDY, {**cfg, "move": "0.5"})["goal"]["displacement_max_mm"] == 0.5
    assert G.build(STUDY, {**cfg, "goal": ""})["volume_ratios"] == [0.35]
    for bad, why in (({"safety": ""}, "安全系数要填"), ({"safety": "0.5"}, "安全系数要填"), ({"move": "0"}, "最大位移要是")):
        with pytest.raises(G.TopoError, match=why):
            G.build(STUDY, {**cfg, **bad})
    e = G.edited_spec(s, {"volume_ratio": 0.51}, [{"at_mm": [1, 2, 3], "amount_mm": 2.0, "radius_mm": 9.0}])
    assert e["volume_ratios"] == [0.51] and "goal" not in e          # 选定以后加厚减薄：已经有用料比了


def test_summary_lists_every_try():
    from freecad_addon.fc import fem_topo as G

    g = {"safety_factor": 2, "original": {"safety_factor": 2.04}, "text": "留 48.0 % 的就不达标了",
         "tries": [{"ratio": .6, "margin": 1.2, "safety_factor": 2.47, "u_max_mm": .5, "why": None}, {"ratio": .48, "margin": .99, "safety_factor": 1.99, "u_max_mm": .6, "why": None}, {"ratio": .4, "margin": None, "why": "没有连成一块"}]}
    t = G.goal_lines(g)
    assert "2.04" in t[0] and "2.47" in t[1] and "，达标" in t[1] and "不够" in t[2] and "没有连成一块" in t[3] and t[-1] == g["text"] and G.goal_lines(None) == []
