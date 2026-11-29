"""双侧支撑龙门的 X 选件（ADR-0115 44.5.7.2）：X 关节总反力按简支分给两根模组；单边的案例不变。不联网、不调用 LLM。

手算：总反力 Fx 100、Fy 40、Fz 300 N，Mx 60、My 10、Mz 50 N·m，中心距 1000 mm、中点在关节原点（r = 0）：
每根推力 = 总推力/2 + Mz/d = 80/2 + 50/1 = 90 N；法向力 = 300/2 + 60/1 = 210 N；侧向力 20 N；俯仰 5 N·m；滚转、偏摆 0。
中点偏 r = (0, 500, 0) mm：Mx 上界 + |r_y|·|Fz| = 60 + 0.5·300 = 210，Mz 上界 + |r_y|·|Fx| = 50 + 0.5·100 = 100。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from assist import gantry_build as GB

ROOT = Path(__file__).resolve().parents[1]
BR = ROOT / "examples" / "robots" / "sewing-loader-xyz-bridge" / "out"
TOT = {"thrust_n": 80.0, "thrust_peak_raw_n": 90.0, "thrust_rms_n": 40.0, "speed_mm_s": 1.0, "force_lateral_n": 40.0,
       "force_normal_n": 300.0, "moment_roll_nm": 60.0, "moment_pitch_nm": 10.0, "moment_yaw_nm": 50.0}
MX = {"fx": 100.0, "fy": 40.0, "fz": 300.0, "mx": 60.0, "my": 10.0, "mz": 50.0}


def _same(out, saved):
    """选件一样、各轴载荷到 1e-6（多体动力学的浮点结果在不同机器上末几位不同，同 test_gantry_build）"""
    assert saved["format"] == GB.FORMAT and saved["status"] == out["status"]
    assert {j: p["component"] for j, p in saved["picks"].items()} == {j: p["component"] for j, p in out["picks"].items()}
    for j, ld in out["loads"].items():
        for k, v in ld.items():
            if isinstance(v, (int, float)):
                assert saved["loads"][j][k] == pytest.approx(v, rel=1e-6, abs=1e-9), (j, k)
    assert saved["cycle_time"]["total_s"] == pytest.approx(out["cycle_time"]["total_s"])
    assert ("x_support" in saved) == ("x_support" in out)


def test_split_hand_calc():
    s = GB.split_pair(TOT, MX, 1000.0, [0, 0, 0])
    assert s["thrust_n"] == pytest.approx(90) and s["force_normal_n"] == pytest.approx(210)
    assert s["force_lateral_n"] == pytest.approx(20) and s["moment_pitch_nm"] == pytest.approx(5)
    assert s["moment_roll_nm"] == 0 and s["moment_yaw_nm"] == 0 and s["pair"]["qty"] == 2
    o = GB.split_pair(TOT, MX, 1000.0, [0, 500, 0])
    assert o["pair"]["moment_at_mid_nm"] == pytest.approx([210, 10, 100])
    assert o["thrust_n"] == pytest.approx(40 + 100) and o["force_normal_n"] == pytest.approx(150 + 210)


def test_bad_support_rejected():
    with pytest.raises(GB.BuildError, match="x_support"):
        GB.build({"joints": []}, {"part_mass": 0.1}, x_support="three")


def test_bridge_case_saved_result():
    pytest.importorskip("mujoco")
    cr = json.loads((BR / "concept-result.json").read_text(encoding="utf-8"))
    saved = json.loads((BR / "build-result.json").read_text(encoding="utf-8"))
    out = GB.build(cr["chosen"], cr["conditions"], x_support="both_sides")
    _same(out, saved)                                                              # 示例里存的结果就是这样算出来的
    assert saved["status"] == "pass" and saved["x_support"] == "both_sides"
    x = saved["loads"]["j1_x"]
    assert x["moment_roll_nm"] == 0 and x["moment_yaw_nm"] == 0 and x["pair"]["qty"] == 2
    lib = GB._library()
    assert x["pair"]["spacing_mm"] == pytest.approx(GB.y_length(lib, saved["picks"]["j2_y"]))
    row = next(r for r in saved["bom"]["purchased"] if r["joints"] == ["j1_x"])
    assert row["qty"] == 2
    assert saved["motors"]["j1_x"]["note"].startswith("两根各一台")
    assert any("滑台 × 2" in n for n, _ in saved["moving_masses"]["j1_x"])


def test_single_side_cases_unchanged():
    pytest.importorskip("mujoco")
    b2 = ROOT / "examples" / "robots" / "sewing-loader-xyz" / "out"
    cr = json.loads((b2 / "concept-result.json").read_text(encoding="utf-8"))
    out = GB.build(cr["chosen"], cr["conditions"])
    _same(out, json.loads((b2 / "build-result.json").read_text(encoding="utf-8")))
    assert "x_support" not in out
