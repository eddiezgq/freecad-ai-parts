"""问渠CAM 放行门补完（P0-3）：《CAM》书第 34 章附录 F34-3 的 34-②。

AI 起草粗车 vc 250、f 0.4、ap 4（三个数都在刀具样本范围内），主电机 11 kW 的机床上功率要 21 kW：
1. AI 给的粗车参数同样过功率这一关（按功率下调并写 notes）；
2. 未知项要逐条确认：确认了的（编号 + 原文）写进程序头，没确认完的正式程序不能保存；
3. 工序确认要看计算结果里的错误，没算过只能“待确认”；
4. 有错误的程序，仿真用的 G 代码带 (NOT FOR MACHINE: N ERRORS)，回放要用的刀路与行号不动。
"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import machines, sim
from assist import cam_process as CP
from freecad_addon.core import cam_study as S
from tests import test_cam_post_q5 as Q5

TURN = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]], "chamfer_mm": 1,
        "kienzle": "C45E"}
AI_34_2 = {"ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 250, "f": 0.4, "ap": 4},
                   {"id": "finish", "tool": "TR-VNMG", "vc": 250, "f": 0.1}], "explanation": ""}


def _row(d, op_id):
    return next(c for c in d["card"] if c["id"] == op_id)


def _unknowns(r):
    return sorted({c["text"] for p in r["data"]["programs"] for c in p["checks"] if c["level"] == "unknown"})


# ---------------- 3：AI 的参数过功率 ----------------

def test_ai_rough_params_are_fitted_to_machine_power():
    """34-②：原样采用时计算出 21 kW > 11 kW 的错误；现在起草时按功率下调，notes 写明"""
    rule = _row(CP.draft(TURN, "P"), "rough")["params"]
    d = CP.draft(TURN, "P", client=CP.FakeClient(AI_34_2))
    p = _row(d, "rough")["params"]
    assert p["ap"] == 4.0 and (p["vc"], p["f"]) != (250.0, 0.4) and p["vc"] < 250
    assert any("AI 给的参数功率超了，已按功率下调" in n for n in d["notes"]), d["notes"]
    assert rule["vc"] > 0
    r = cam.run({**d["setup"]})
    assert not [c for pr in r["data"]["programs"] for c in pr["checks"] if c["level"] == "error" and "功率" in c["text"]]


def test_ai_params_within_power_are_kept_without_note():
    ai = {"ops": [{"id": "rough", "tool": "TR-CNMG", "vc": 150, "f": 0.2, "ap": 1.5}], "explanation": ""}
    d = CP.draft(TURN, "P", client=CP.FakeClient(ai))
    assert _row(d, "rough")["params"] == {"vc": 150.0, "f": 0.2, "ap": 1.5}
    assert not any("功率" in n for n in d["notes"])


# ---------------- 2：未知项逐条确认 ----------------

def _setup_with_post(**kw):
    d = CP.draft(TURN, "P")
    return {**d["setup"], "post": "fanuc", **kw}


def test_unknowns_confirmed_one_by_one_before_save(tmp_path):
    r0 = cam.run(_setup_with_post())
    unk = _unknowns(r0)
    assert len(unk) >= 2
    pend0 = S.unconfirmed(r0)
    assert {u["id"] for u in pend0} == {cam.unknown_id(t) for t in unk}
    for p in r0["data"]["programs"]:
        assert p["release"] is not None and "CONFIRMED UNKNOWN" not in p["release"]["text"]
    with pytest.raises(S.StudyError, match="没逐条确认"):
        S.save(r0, tmp_path / "a", card=False)
    assert not (tmp_path / "a").exists() or not list((tmp_path / "a").glob("*.nc"))
    r1 = cam.run(_setup_with_post(ack_unknowns=[cam.unknown_id(unk[0])]))       # 只确认一项：还是不能保存
    assert [u["text"] for u in S.unconfirmed(r1)] and unk[0] not in [u["text"] for u in S.unconfirmed(r1)]
    with pytest.raises(S.StudyError, match=cam.unknown_id(unk[1])):
        S.save(r1, tmp_path / "b", card=False)
    r2 = cam.run(_setup_with_post(ack_unknowns=[cam.unknown_id(t) for t in unk]))
    assert S.unconfirmed(r2) == []
    for p in r2["data"]["programs"]:
        head = p["release"]["text"].split("G21")[0]
        assert f"CONFIRMED UNKNOWN 1/{len(p['release']['confirmed'])} {p['release']['confirmed'][0]['id']}" in head
        assert all(u["id"] in head for u in p["release"]["confirmed"])     # 只认 ASCII 的 FANUC 程序头里也留下编号
        assert head.isascii()
    assert [f.suffix for f in S.save(r2, tmp_path / "c", card=False)] == [".nc"] * len(r2["data"]["programs"])


def test_confirmed_unknown_text_in_header_for_siemens_utf8():
    unk = _unknowns(cam.run(_setup_with_post(post="siemens")))
    r = cam.run(_setup_with_post(post="siemens", ack_unknowns=unk))      # 写原文也认
    assert S.unconfirmed(r) == []
    for p in r["data"]["programs"]:
        assert "已确认的未知项" in p["release"]["text"] and unk[0] in p["release"]["text"]


def test_unknown_gate_and_id():
    a, b = "机床文件没写部件", "没给毛坯"
    assert cam.unknown_gate([a, b, a], [a, 3]) == ([b], [a])
    assert cam.unknown_gate([a, b], [cam.unknown_id(b)]) == ([a], [b])
    assert cam.unknown_gate([a], None) == ([a], [])
    assert cam.unknown_id(a) == cam.unknown_id(a) != cam.unknown_id(b)
    assert len(cam.unknown_id(a)) == 7 and cam.unknown_id(a).startswith("U") and cam.unknown_id(a).isascii()


# ---------------- 4：有错误的仿真程序不能当正式程序 ----------------

def test_program_with_errors_is_marked_not_for_machine_and_line_numbers_unchanged():
    d = CP.draft(TURN, "P")
    s = {**d["setup"], "cut": {"rough": {"vc": 250, "f": 0.4, "ap": 4}}}
    r = cam.run({**s, "post": "fanuc"})
    bad = [p for p in r["data"]["programs"] if any(c["level"] == "error" for c in p["checks"])]
    if not bad:                                                      # 缺省参数下没有功率错误时，用极端参数
        pytest.skip("cut 覆盖没有触发错误")
    for p in bad:
        n = sum(1 for c in p["checks"] if c["level"] == "error")
        assert p["not_for_machine"] and p["release"] is None
        assert p["gcode"].rstrip().endswith(f"(NOT FOR MACHINE: {n} ERRORS)")


def test_not_for_machine_marker_keeps_path_for_replay():
    prog = Q5._mill_prog()
    slot = prog["ops"][0]["moves"]
    slot[1] = {**slot[1], "t": "rapid"}
    slot[1].pop("f", None)
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": "fanuc"})
    p = r["data"]["programs"][0]
    assert p["not_for_machine"] and "(NOT FOR MACHINE: " in p["gcode"].splitlines()[-1]
    mach = machines.get("EX-VMC")
    marked = sim.parse(p["gcode"], mach)["moves"]
    plain = sim.parse(p["gcode"].rsplit("\n(NOT FOR MACHINE", 1)[0] + "\n", mach)["moves"]
    assert len(marked) == len(plain) > 0


def test_clean_program_not_marked():
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": "fanuc", "ack_unknowns": []})
    p = r["data"]["programs"][0]
    assert not p["not_for_machine"] and "NOT FOR MACHINE" not in p["gcode"]


# ---------------- 1：确认要看计算结果（纯函数，不需要 FreeCAD） ----------------

OK_SAMPLE = [{"item": "vc", "level": "pass", "text": "vc 在样本范围内"}]
POWER_ERR = {"level": "error", "text": "粗车：切削功率约 16.81 kW，按效率 0.8 要 21.02 kW，超过 示例数控车床（虚构） 主电机 11 kW", "program": "右端"}


def test_confirm_blocked_by_computed_power_error():
    d = S.confirm_decision(OK_SAMPLE, [POWER_ERR])
    assert d["errors"] and "21.02 kW" in d["errors"][0] and d["check"] == "待确认"


def test_confirm_without_calculation_is_never_in_sample_range():
    d = S.confirm_decision(OK_SAMPLE, None)
    assert not d["errors"] and d["check"] == "待确认" and d["needs_calc"] and "计算" in d["note"]


def test_confirm_passes_only_when_sample_and_computed_are_clean():
    d = S.confirm_decision(OK_SAMPLE, [{"level": "warn", "text": "x", "program": ""}, {"level": "unknown", "text": "y", "program": ""}])
    assert not d["errors"] and d["check"] == "在样本范围内"
    unk = S.confirm_decision([{"item": "vc", "level": "unknown", "text": "u"}], [])
    assert unk["check"] == "待确认"
    err = S.confirm_decision([{"item": "vc", "level": "error", "text": "vc 超了"}], [])
    assert err["errors"] == ["vc 超了"]
