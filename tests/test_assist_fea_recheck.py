"""ADR-0212 F9-7：复算按“关键量 + 容差”判一致；改版记录记关键量、容差与求解器，报告注明。

线索 #38(2)：结果指纹按 6 位有效数字算，只证明“同一次计算”——直接法与迭代法差 1e-5 量级，指纹就变了。
"""

from __future__ import annotations

import copy
import json

import pytest

from assist import fea_report as R
from tests.test_assist_fea_report import _build, _docx_text


def _entry(tmp_path, name="ls101-shaft-modal"):
    _s, r, got = _build(name, tmp_path)
    rec = json.loads(got["record"].read_text(encoding="utf-8"))
    return rec["history"][-1], r, got


def _scale(result, key, f):
    r = copy.deepcopy(result)
    ptr = R.facts(r)[key]["pointer"]
    parts = ptr.split("/")[1:]
    cur = r
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur[p]
    last = int(parts[-1]) if isinstance(cur, list) else parts[-1]
    cur[last] = cur[last] * f
    return r


def test_record_keeps_key_values_tolerance_and_solver(tmp_path):
    e, r, _got = _entry(tmp_path)
    assert e["tolerance_rel"] == R.RECHECK_REL_TOL == 1e-3
    assert set(e["key_values"]) == {"s1.vm_max_mpa", "s1.u_max_mm", "m1.f1_hz", "m1.f2_hz", "m1.f3_hz", "m1.f4_hz"}
    assert e["key_values"]["s1.vm_max_mpa"] == r["data"]["steps"][0]["vm_max_mpa"]
    assert e["solver"] == "未记录"                                   # 这份旧结果没有记求解器：照实写，不猜


def test_small_difference_is_consistent_large_is_not(tmp_path):
    e, r, _got = _entry(tmp_path)
    same = R.recheck(e, r)
    assert same["verdict"] == "pass" and same["fingerprint_same"]
    near = R.recheck(e, _scale(r, "s1.vm_max_mpa", 1 + 2e-5))           # 迭代法与直接法的差这么大：指纹变，判一致
    assert near["verdict"] == "pass" and not near["fingerprint_same"]
    far = R.recheck(e, _scale(r, "m1.f2_hz", 1.01))
    assert far["verdict"] == "fail"
    bad = [x for x in far["items"] if x["verdict"] == "fail"]
    assert [x["key"] for x in bad] == ["m1.f2_hz"] and bad[0]["rel_diff"] == pytest.approx(0.01 / 1.01)
    assert R.recheck(e, _scale(r, "m1.f2_hz", 1.01), tol=0.02)["verdict"] == "pass"


def test_missing_data_is_unknown_not_consistent(tmp_path):
    e, r, _got = _entry(tmp_path)
    gone = copy.deepcopy(r)
    gone["data"]["steps"] = gone["data"]["steps"][:1]                    # 复算结果缺了模态步
    assert R.recheck(e, gone)["verdict"] == "unknown"
    assert R.recheck({"revision": "A"}, r)["verdict"] == "unknown"       # 旧记录没记关键量


def test_report_states_solver_tolerance_and_key_values(tmp_path):
    _s, r, got = _build("ls101-shaft-modal", tmp_path)
    t = _docx_text(got["docx"])
    assert "复算判据" in t and "下表关键量相对差都不超过 0.001 判为一致" in t and "线性方程求解器" in t
    assert "关键量（复算按容差比）" in t and f"{R.fmt(r['data']['steps'][1]['freqs'][0]['hz'])} Hz" in t
    _s, r, got = _build("ls101-shaft-modal", tmp_path / "en", lang="en")
    t = _docx_text(got["docx"])
    assert "Recheck criterion" in t and "differs by no more than 0.001" in t


def test_cli_recheck_with_existing_result(tmp_path, capsys):
    _e, r, got = _entry(tmp_path)
    rp = tmp_path / "again.json"
    rp.write_text(json.dumps(_scale(r, "s1.u_max_mm", 1 + 1e-5)), encoding="utf-8")
    study = R.FIXTURES / "ls101-shaft-modal.study.json"
    from assist import fea

    assert fea.main(["recheck", str(study), "--record", str(got["record"]), "--result", str(rp)]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "pass"
    rp.write_text(json.dumps(_scale(r, "s1.u_max_mm", 1.05)), encoding="utf-8")
    assert fea.main(["recheck", str(study), "--record", str(got["record"]), "--result", str(rp)]) == 1


def test_direct_and_iterative_solver_recheck_consistent(tmp_path, monkeypatch):
    """同一算例用 SPOOLES 出报告，再用 ITERATIVE SCALING 复算：判一致；关键量差 10 % 判不一致"""
    from tests.test_fea_bench import _need_fea
    from tests.test_fea_check_accuracy_defaults import _plane, _write

    _need_fea()
    import analysis

    step, fl = _write(tmp_path, "blk", lambda o: o.addBox(0, 0, 0, 60, 20, 20))
    study = {"format": "fea-study/1", "name": "recheck", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
             "supports": [{"type": "fixed", "body": "b1", "faces": _plane(fl, 0, 0.0)}],
             "loads": [{"type": "force", "body": "b1", "faces": _plane(fl, 0, 60.0), "vector_n": [0, 0, -2000.0]}],
             "steps": [{"id": "s1", "type": "static"}], "checks": {"convergence": False}}
    monkeypatch.setenv("FAP_CCX_SOLVER", "SPOOLES")
    a = analysis.run("fea", copy.deepcopy(study))
    monkeypatch.setenv("FAP_CCX_SOLVER", "ITERATIVE SCALING")
    b = analysis.run("fea", copy.deepcopy(study))
    assert a["status"] == b["status"] == "ok"
    entry = {"key_values": R.key_values(a), "tolerance_rel": R.RECHECK_REL_TOL, "solver": R.solver_names(a),
             "result_fingerprint": R.fingerprint(a["data"])}
    assert entry["solver"] == "SPOOLES" and R.solver_names(b) == "ITERATIVE SCALING"
    got = R.recheck(entry, b)
    assert got["verdict"] == "pass", got
    assert got["solver_then"] == "SPOOLES" and got["solver_now"] == "ITERATIVE SCALING"
    assert max(x["rel_diff"] for x in got["items"]) < 1e-4
    assert R.recheck(entry, _scale(b, "s1.vm_max_mpa", 1.1))["verdict"] == "fail"
