"""问渠CAM 输入校验（P0-1）：AI 回答与人填的数先查是不是有限的正数，坏的退回规则值并写明；
刀路生成器步距不对报结构化错误，不死循环、不耗尽内存；`cam.run` 任何坏输入都给 status = failed。

对应《CAM》书的问题：第 34 章①③⑤、第 35 章②③、第 37 章②、第 32 章⑤（切深下限只挡 ≤ 0，ap_min_mm 要 ADR）。
"""

from __future__ import annotations

import copy
import math
import time
from types import SimpleNamespace

import pytest

from analysis import cam
from analysis.cam import paths as P
from analysis.cam import tools as TL
from assist import cam_process as CP

TURN = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]], "chamfer_mm": 1,
        "kienzle": "C45E"}
MILL = {"mode": "mill", "machine": "EX-VMC", "kienzle": "C45E", "stock": {"box": [0, 0, 100, 60], "height": 40},
        "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8}]}
LIB = TL.load()
BAD = [float("nan"), float("inf"), 0, -2, "abc", True]


def _turn_ai(**rough):
    return {"ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 200, "f": 0.3, "ap": 2.0, **rough},
                    {"id": "finish", "tool": "TR-VNMG", "vc": 250, "f": 0.1}], "explanation": ""}


def _row(d, op_id):
    return next(c for c in d["card"] if c["id"] == op_id)


# ---------------- 第 34 章①、第 35 章②：AI 回答的数 ----------------

@pytest.mark.parametrize("key", ["vc", "f", "ap"])
@pytest.mark.parametrize("bad", BAD)
def test_bad_number_from_ai_falls_back_to_rule_value_with_note(key, bad):
    """W6/W8/W9/W12/W19/W20：NaN、无穷、0、负数、字符串、布尔不采用，用规则值，notes 写明"""
    rule = _row(CP.draft(TURN, "P"), "rough")["params"]
    d = CP.draft(TURN, "P", client=CP.FakeClient(_turn_ai(**{key: bad})))
    p = _row(d, "rough")["params"]
    assert p[key] == rule[key] and all(math.isfinite(v) and v > 0 for v in p.values())
    assert any(f"AI 给的 {key}={bad!r} 不采用" in n and "不是大于 0 的有限数" in n for n in d["notes"]), d["notes"]


@pytest.mark.parametrize("bad", [float("nan"), 0, -0.5, "wide"])
def test_bad_stepover_from_ai_falls_back(bad):
    ai = {"ops": [{"id": "f1", "tool": "EM10", "vc": 120, "fz": 0.05, "ap": 6, "stepover": bad}], "explanation": ""}
    d = CP.draft(MILL, "P", client=CP.FakeClient(ai))
    assert _row(d, "f1")["params"]["stepover"] == pytest.approx(0.25)
    assert any(f"stepover={bad!r} 不采用" in n for n in d["notes"]), d["notes"]


@pytest.mark.parametrize("ti", [None, "oops", {"ops": "none", "explanation": ""}, {"ops": [1, {"tool": "x"}]}])
def test_malformed_answer_falls_back_to_rule_draft(ti):
    """结构不对（不是对象、ops 不是数组、项不是带 id 的对象）：不抛异常，按规则起草并写明"""
    class Raw(CP.FakeClient):
        def complete(self, request):
            return {"id": "fake", "tool_input": ti, "simulated": True}

    d = CP.draft(TURN, "P", client=Raw({}))
    assert _row(d, "rough")["params"] == _row(CP.draft(TURN, "P"), "rough")["params"]
    assert any("格式不对" in n for n in d["notes"]), d["notes"]


def test_check_cutting_rejects_nonfinite_and_nonpositive():
    """_range_item：NaN 两边比较都为假，以前判“在样本范围内”；ap 只有上限，0 与负数以前也判通过（第 32 章⑤ 只挡 ≤ 0）"""
    t = TL.get(LIB, "TR-CNMG")
    for kw in ({"vc": float("nan")}, {"vc": float("inf")}, {"f": float("nan")}, {"ap": 0.0}, {"ap": -2.0},
               {"ap": float("nan")}, {"ae": 0.0}):
        assert TL.verdict(TL.check_cutting(t, "P", **kw)) == "error", kw
    assert TL.verdict(TL.check_cutting(t, "S", ap=0.0)) == "error"          # 没有这个材料组：坏数照样判错误
    ok = TL.check_cutting(t, "P", ap=1.0)
    assert TL.verdict([i for i in ok if i["item"] != "切深下限"]) == "pass"
    assert [i["level"] for i in ok if i["item"] == "切深下限"] == ["unknown"]     # ADR-0162 T3：没给 ap_min_mm → 下限未知


# ---------------- 第 34 章⑤：同一道工序回答两次 ----------------

def test_duplicate_answer_keeps_first_and_notes_it():
    ai = _turn_ai(vc=200)
    ai["ops"].append({"id": "rough", "tool": "TR-CNMG", "vc": 150, "f": 0.3, "ap": 2.0})
    d = CP.draft(TURN, "P", client=CP.FakeClient(ai))
    assert _row(d, "rough")["params"]["vc"] == 200.0
    assert any("工序 rough 出现了不止一次" in n for n in d["notes"]), d["notes"]


# ---------------- 第 35 章③：换了刀，参数与理由不沿用 ----------------

def test_replaced_tool_drops_ai_params_and_reason():
    ai = {"ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 200, "f": 0.3, "ap": 2.0},
                  {"id": "finish", "tool": "EM10", "vc": 250, "f": 0.1, "reason": "EM10 铣刀精车更光"}], "explanation": ""}
    d = CP.draft(TURN, "P", client=CP.FakeClient(ai))
    rule = _row(CP.draft(TURN, "P"), "finish")
    row = _row(d, "finish")
    assert row["tool"] == rule["tool"] and row["params"] == rule["params"] and row["reason"] == ""
    assert any("EM10 不在候选里" in n and "参数和理由也不采用" in n for n in d["notes"])


# ---------------- 刀路生成器与 cam.run ----------------

@pytest.mark.parametrize("ap", [0.0, -2.0, float("nan"), 1e-9])
def test_turn_rough_rejects_bad_step(ap):
    prof = P.design_profile([[30, 40], [40, 60]])
    with pytest.raises(P.CamError):
        P.turn_rough(prof, 45.0, ap, 0.3)


@pytest.mark.parametrize("so", [0.0, -0.5, float("nan"), 1e-7])
def test_mill_pocket_rejects_bad_stepover(so):
    with pytest.raises(P.CamError):
        P.mill_pocket((20, 15, 80, 45), 6, 8, 10, so, 5, 500, 150)


@pytest.mark.parametrize("ap", [0.0, -1.0])
def test_mill_step_down_must_be_positive(ap):
    """以前 ap 为负时 max(1, ceil(负数)) = 1 层，整个深度一刀下去"""
    with pytest.raises(P.CamError):
        P.mill_contour((20, 15, 80, 45), 6, 8, 10, ap, 500)
    with pytest.raises(P.CamError):
        P.mill_slot((10, 10), (40, 10), 10, 4, 10, ap, 300, 300)


def _failed_fast(setup):
    t0 = time.time()
    r = cam.run(setup)
    assert time.time() - t0 < 10
    assert r["status"] == "failed" and r["messages"], r.get("messages")
    return r["messages"][0]


@pytest.mark.parametrize("ap", [0.0, -2.0])
def test_run_turn_with_bad_ap_fails_structured(ap):
    s = copy.deepcopy(TURN)
    s["cut"] = {"rough": {"vc": 200, "f": 0.3, "ap": ap}}
    assert "切深" in _failed_fast(s)


@pytest.mark.parametrize("cut", [{"stepover": 0.0}, {"stepover": -0.5}, {"ap": 0.0}])
def test_run_mill_with_bad_step_fails_structured(cut):
    """第 34 章③ W21：ap = 0 以前被 `or` 当“没给”，按 0.5D 切且不提示；第 35 章②：行距 0 / 负数无限加环"""
    s = copy.deepcopy(MILL)
    s["features"][0]["cut"] = {"vc": 120, "fz": 0.05, "z": 4, **cut}
    _failed_fast(s)


@pytest.mark.parametrize("where", ["rough_vc", "stepover", "fz"])
def test_run_with_nan_fails_structured(where):
    """NaN 以前在 round()（ValueError）、无限加环（MemoryError）或结果校验（ResultInvalid）处崩"""
    nan = float("nan")
    if where == "rough_vc":
        s = {**copy.deepcopy(TURN), "cut": {"rough": {"vc": nan, "f": 0.3, "ap": 2}}}
    else:
        s = copy.deepcopy(MILL)
        s["features"][0]["cut"] = {"vc": 120, "fz": nan if where == "fz" else 0.05, "z": 4, "ap": 5,
                                   "stepover": nan if where == "stepover" else 0.25}
    assert "非有限数" in _failed_fast(s)


def test_run_converts_unexpected_value_error(monkeypatch):
    def boom(setup, mach):
        raise ValueError("bad value")

    monkeypatch.setitem(cam.run.__globals__, "_mill", boom)
    assert "计算失败" in _failed_fast(copy.deepcopy(MILL))


# ---------------- 第 37 章②：工件零点长度不对 ----------------

@pytest.mark.parametrize("off", [[0, 0, 40, 0.15], [0, 0, 40, 0, 0, 0.15], [0, 40], [0, "a", 40]])
def test_work_offset_wrong_length_is_setup_error(off):
    d = CP.draft(MILL, "P")
    s = d["setup"]
    s["machine_sim"]["work_offset_mm"] = off
    msg = _failed_fast(s)
    assert "work_offset_mm" in msg


# ---------------- 界面确认（第 34 章①(e)）：切深 0 也核 ----------------

@pytest.mark.parametrize("ap,level", [(0.0, "error"), (-1.0, "error"), (2.0, "pass")])
def test_ui_check_op_checks_zero_ap(monkeypatch, ap, level):
    from freecad_addon.fc import cam_objects as CO

    job = SimpleNamespace(ToolLibrary="", Kienzle="C45E", Kind="turn")
    monkeypatch.setattr(CO, "job_of", lambda o: job)
    op = SimpleNamespace(ToolId="TR-CNMG", OpKind="rough", Vc=200.0, Feed=0.3, Ap=ap)
    items = {c["item"]: c["level"] for c in CO.check_op(op)}
    assert items.get("切深 ap") == level
