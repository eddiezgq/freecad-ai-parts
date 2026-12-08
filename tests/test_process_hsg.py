"""B1c 第 1 步：机壳工序数据（问渠三份工艺规程转成 process-plan/1）与引用核对（ADR-0164 第 13.2.2 节）。不读 STEP、不用 FreeCAD。

辅助特征的指面在生成时带模型核对（tools/process_hsg/build_plan.py），结果连同工序数据的内容指纹存在 wqls_hsg_plan_check.json：
工序数据手改了、没有重新带模型核对，这里就红。
"""

import copy
import json
from pathlib import Path

import jsonschema
import pytest

from engine.process.check import check, content_sha256

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples" / "process"
WQ = "42a09ee"


def _plan():
    return json.loads((EX / "wqls_hsg_plan.json").read_text(encoding="utf-8"))


def _reqs():
    return {k: json.loads((ROOT / "examples" / "partreq" / f"wqls_hsg_{k}.json").read_text(encoding="utf-8")) for k in "ulp"}


def _rec():
    return json.loads((EX / "wqls_hsg_plan_check.json").read_text(encoding="utf-8"))


def _statuses(rep):
    return {r.check: r.status for r in rep.results}


def test_plan_passes_schema():
    schema = json.loads((ROOT / "schema" / "process-plan.schema.json").read_text(encoding="utf-8"))
    errors = list(jsonschema.Draft202012Validator(schema).iter_errors(_plan()))
    assert not errors, [e.message for e in errors[:5]]


def test_record_matches_plan_and_models():
    """带模型核对的记录：工序数据没被改过；零件要求、STEP 指纹与 B1a 一致；辅助特征每个面都正好指到一个面"""
    rec, plan = _rec(), _plan()
    assert rec["plan_content_sha256"] == content_sha256(plan), "工序数据改过，要重新跑 build_plan.py 带模型核对"
    assert rec["wenquest"] == WQ
    reqs = _reqs()
    assert rec["model_sha256"]["u"] == reqs["u"]["part"]["step_sha256"]
    assert rec["model_sha256"]["l"] == reqs["l"]["part"]["step_sha256"]
    res = {r["check"]: r["status"] for r in rec["results"]}
    assert res["process_aux_faces"] == "pass"
    assert set(rec["aux_faces"]) == {f"{a['workpiece']}:{a['id']}" for a in plan["aux_features"]}
    assert all(len(v) == len(next(a["faces"] for a in plan["aux_features"] if f"{a['workpiece']}:{a['id']}" == k))
               for k, v in rec["aux_faces"].items())


def test_without_model_everything_resolves_and_only_open_items_are_unknown():
    rep = check(_plan(), _reqs())
    st = _statuses(rep)
    for name in ("process_ids", "process_workpieces", "process_aux_features", "process_references", "process_setups", "process_values"):
        assert st[name] == "pass", (name, [f.message for r in rep.results if r.check == name for f in r.findings])
    assert st["process_open_questions"] == "unknown"
    assert st["process_aux_faces"] == "unknown"                   # 没给模型：辅助特征的指面判不了
    assert rep.by_operation == {int(k): v for k, v in _rec()["by_operation"].items()}


def test_every_wenquest_operation_is_transcribed():
    """问渠三份规程的每道工序、每个工步都在（快照；问渠规程变了要同时改这里）"""
    plan = _plan()
    steps = {o["seq"]: [st["id"] for s in o.get("setups", []) for st in s["steps"]] for o in plan["operations"]}
    assert steps == {
        1010: [f"W{i}" for i in range(1, 8)], 1020: [f"W{i}" for i in range(1, 9)], 1040: [], 1050: [f"W{i}" for i in range(1, 6)], 1060: [],
        2010: ["W1", "W2", "W3"], 2020: ["W1", "W2"], 2030: ["W1", "W2", "W3"], 2040: [], 2050: [f"W{i}" for i in range(1, 6)], 2060: [],
        3060: ["W1", "W2", "W3"], 3070: [f"W{i}" for i in range(1, 20)], 3080: [f"W{i}" for i in range(1, 13)], 3090: [],
    }
    kinds = {o["seq"]: o["kind"] for o in plan["operations"]}
    assert {s for s, k in kinds.items() if k == "heat_treatment"} == {1040, 2040}
    assert {s for s, k in kinds.items() if k == "inspection"} == {1060, 2060, 3090}
    assert kinds[3060] == "assembly"


def test_every_value_cites_wenquest():
    plan = _plan()

    def srcs(x):
        if isinstance(x, dict):
            if "source" in x:
                yield x["source"]["ref"]
            for v in x.values():
                yield from srcs(v)
        elif isinstance(x, list):
            for v in x:
                yield from srcs(v)

    refs = list(srcs(plan["operations"])) + list(srcs(plan["blanks"])) + list(srcs(plan["aux_features"]))
    assert refs and all(f"问渠 {WQ}" in r for r in refs)


def test_final_inspections_cover_every_wenquest_item():
    """三道最终检验（上件、下件工序 60，合件工序 90）：每条特性都查到，移到工序数据的那几条查工序尺寸"""
    plan, reqs = _plan(), _reqs()
    for seq, k in ((1060, "u"), (2060, "l"), (3090, "p")):
        o = next(x for x in plan["operations"] if x["seq"] == seq)
        hit = {c.split(":")[1] for i in o["inspect"] for c in i.get("characteristics", [])}
        wanted = {c["id"] for c in reqs[k]["characteristics"] if c["type"] not in ("general_tolerance", "casting_tolerance")
                  and "问渠" in c["source"]["ref"]}
        assert wanted <= hit, (seq, sorted(wanted - hit))
    u60 = next(x for x in plan["operations"] if x["seq"] == 1060)
    assert {d for i in u60["inspect"] for d in i.get("dims", [])} == {"u50_1", "u20_4", "u20_5", "u20_6", "u10_13", "u10_14"}


def test_probed_and_aligned_datums_are_used_only_after_they_exist():
    """合件工序 70：第 1–4 步按一面两销，第 5 步起加上测出的针杆轴线；合件工序 60：找正后才用找正基准"""
    plan = _plan()
    p70 = next(o for o in plan["operations"] if o["seq"] == 3070)["setups"][0]
    probed = next(x for x in p70["locating"] if x["method"] == "probed")
    assert [m["points_mm"][0][2] for m in probed["measurements"]] == [30, 190]
    assert all("factor" not in e for e in probed["error_sources"])
    for st in p70["steps"]:
        n = int(st["id"][1:])
        assert (probed["id"] in st["datums"]) == (n >= 5), st["id"]
    p60 = next(o for o in plan["operations"] if o["seq"] == 3060)["setups"][0]
    assert [st["datums"][-1] for st in p60["steps"]] == ["L3", "L4", "L4"]


def test_one_setup_keeps_turntable_turns_inside():
    """合件工序 70 在 B 0° 与 B 180° 来回转，仍是一次装夹（ADR-0191 第 6 条）"""
    p70 = next(o for o in _plan()["operations"] if o["seq"] == 3070)
    assert len(p70["setups"]) == 1
    angles = {st.get("orientation", p70["setups"][0]["orientation"])["angle_deg"] for st in p70["setups"][0]["steps"]}
    assert angles == {0, 180}


# ---------------------------------------------------------------- 核对程序：故意改错，要查得出
def _mut(fn):
    plan = _plan()
    fn(plan)
    return _statuses(check(plan, _reqs()))


def _op(plan, seq):
    return next(o for o in plan["operations"] if o["seq"] == seq)


@pytest.mark.parametrize("name,fn,which", [
    ("dup_seq", lambda p: p["operations"].append(copy.deepcopy(_op(p, 1010))), "process_ids"),
    ("dup_dim", lambda p: _op(p, 1020)["setups"][0]["steps"][0]["process_dims"][0].update(id="u10_1"), "process_ids"),
    ("dup_step", lambda p: _op(p, 3070)["setups"][0]["steps"][1].update(id="W1"), "process_ids"),
    ("req_changed", lambda p: p["workpieces"][0]["requirements"].update(content_sha256="0" * 64), "process_workpieces"),
    ("missing_feature", lambda p: _op(p, 1020)["setups"][0]["locating"][0].update(features=["u:nope"]), "process_references"),
    ("index_too_big", lambda p: _op(p, 1020)["setups"][0]["locating"][1].update(features=["u:proc9#3"]), "process_references"),
    ("missing_char", lambda p: _op(p, 1050)["setups"][0]["steps"][0].update(realizes=["u:C99"]), "process_references"),
    ("missing_dim", lambda p: _op(p, 1060)["inspect"][3].update(dims=["u99_1"]), "process_references"),
    ("unrelated_workpiece", lambda p: _op(p, 1020)["setups"][0]["locating"][0].update(features=["l:bottom"]), "process_references"),
    ("aux_name_clash", lambda p: p["aux_features"][0].update(id="joint"), "process_aux_features"),
    ("datum_not_in_setup", lambda p: _op(p, 1010)["setups"][0]["steps"][0].update(datums=["L9"]), "process_setups"),
    ("pin_on_plane", lambda p: _op(p, 1020)["setups"][0]["locating"][1].update(features=["u:joint"]), "process_setups"),
    ("plane_on_hole", lambda p: _op(p, 1020)["setups"][0]["locating"][0].update(features=["u:proc9#1"]), "process_setups"),
    ("clamp_change_bad_step", lambda p: _op(p, 3070)["setups"][0]["clamping"][0]["changes"][0].update(steps=["W99"]), "process_setups"),
    ("upper_below_lower", lambda p: _op(p, 1020)["setups"][0]["steps"][0]["process_dims"][0].update(upper_mm=-0.1, lower_mm=0.1),
     "process_values"),
])
def test_checker_catches(name, fn, which):
    assert _mut(fn)[which] == "fail", name
