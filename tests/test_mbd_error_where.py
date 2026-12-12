"""出错时在模型上指出（wenquest-cad 细则-0.7.6 第十节 2.6，对标 Adams 2.6）：求解器的错误带上涉及的运动副和时刻，
中途失败时可以照常给出已算好的部分，结果里 problems 列出出错时刻、死点。

标准题：
- 驱动比自由度多（锁死）：错误的 where.joints 就是“最可能卡住”的那几个运动副；
- 滑块驱动的曲柄滑块：死点在 t = 0.25、0.75 s……（手算：曲柄与连杆共线时），problems 每个死点一条，时刻对；
- 非 Grashof 四杆驱动超出范围：在极限位置停下，problems 一条错误，时刻 = 极限位置时刻，涉及驱动所在的运动副；
- 摩擦自锁（μ = 2.0）：缺省照旧抛 SolveError（带运动副和时刻、带已算部分）；partial_on_error 时照常出结果，
  “算完了要求的时间”判不通过，problems 指出运动副“B”和出错时刻。
"""

from __future__ import annotations

import pytest

from analysis.mbd.dae import solve as S
from analysis.mbd.dae.run import run_model
from tests import test_mbd_assembly_failure as AF
from tests import test_mbd_dead_point as DP
from tests import test_mbd_friction_iteration as FI
from tests.test_mbd_dae import model
from tests.test_mbd_verify import DRIVE, KIN, _all_rev, _bodies


def test_locked_mechanism_error_names_the_joints():
    drives = DRIVE + [{"id": "m2", "joint": "D", "dof": "rotation", "speed": 30}]
    with pytest.raises(S.SolveError) as e:
        run_model(model(_bodies(), _all_rev(), drives, analysis_=KIN))
    assert "锁死" in str(e.value)
    assert e.value.where["joints"] and set(e.value.where["joints"]) <= {"A", "B", "C", "D"}
    assert all(f"“{j}”" in str(e.value) or j in str(e.value) for j in e.value.where["joints"])


def test_dead_points_are_listed_with_times():
    d, _ = run_model(DP._slider_crank())
    pr = d["problems"]
    assert [p["level"] for p in pr] == ["warning"] * len(pr) and len(pr) >= 2
    assert [round(p["t_s"], 6) for p in pr[:2]] == [0.25, 0.75]
    assert all(p["joints"] for p in pr)


def test_limit_position_is_an_error_with_time_and_joints():
    d, _ = run_model(AF._nongrashof())
    err = [p for p in d["problems"] if p["level"] == "error"]
    assert len(err) == 1
    done = next(v for v in d["verification"] if v["key"] == "completed")
    assert err[0]["t_s"] == pytest.approx(done["value"])
    drive_joint = AF._nongrashof()["motions"][0]["joint"]
    assert drive_joint in err[0]["joints"]


def test_friction_lock_raises_by_default_and_gives_partial_results_on_request():
    with pytest.raises(S.SolveError, match="可能自锁") as e:
        run_model(FI._model(2.0))
    assert e.value.where["joints"] == ["B"] and e.value.where["t_s"] > 0 and e.value.partial is not None
    d, msgs = run_model(FI._model(2.0), partial_on_error=True)
    done = next(v for v in d["verification"] if v["key"] == "completed")
    assert done["status"] == "fail" and done["value"] < 0.025
    p = d["problems"][0]
    assert p["level"] == "error" and p["joints"] == ["B"] and p["t_s"] == pytest.approx(e.value.where["t_s"])
    assert d["times_s"][-1] <= p["t_s"] + 1e-12
    assert any("可能自锁" in m for m in msgs)
