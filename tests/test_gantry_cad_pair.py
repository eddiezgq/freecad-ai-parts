"""双侧支撑龙门的三维装配与门架（ADR-0115 44.5.7.3，assist/gantry_cad 的 x_support="both_sides"）：
X 模组两根在 Y 模组两端正上方、两根横梁加两端横撑、四根立柱，X 参考点在两滑台中点；公式按杠杆把运动部分分给两梁。不联网、不调用 LLM。

手算（公式）：前梁分得 = (运动部分重量 + Z 惯性力) × 杠杆比 + Y 推力 × 力臂 / 两梁距离；
侧移 = F·h³/(4·3EI)（四根悬臂立柱）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from assist import gantry_build as GB
from assist import gantry_cad as C

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples" / "robots" / "sewing-loader-xyz-bridge" / "out"


def _inputs():
    cr = json.loads((EX / "concept-result.json").read_text(encoding="utf-8"))
    br = json.loads((EX / "build-result.json").read_text(encoding="utf-8"))
    return cr, br


def _picks(br):
    lib = GB._library()
    return lib, dict(br["picks"], _gripper={"envelope": C._env(lib.get(br["gripper"]["component"]))})


def test_pair_layout():
    cr, br = _inputs()
    lib, picks = _picks(br)
    one = C.layout(cr["chosen"], cr["conditions"], picks, lib)
    L = C.layout(cr["chosen"], cr["conditions"], picks, lib, "both_sides")
    jx, jy = "j1_x", "j2_y"
    my, mx, mb = L["modules"][jy]["box"], L["modules"][jx]["box"], L["x_module_b"]["box"]
    assert mx[0][1] == pytest.approx(my[0][1]) and mb[1][1] == pytest.approx(my[1][1])          # 外沿与 Y 模组两端齐平
    ya, yb = L["x_rails_y"]
    assert L["x_ref_mm"] == pytest.approx([0, (ya + yb) / 2, one["slide_x_mm"]])                # 参考点在两滑台中点
    assert len(L["columns"]) == 4 and len(L["feet"]) == 4 and len(L["ties"]) == 2
    assert L["beam_b"][0][1] == pytest.approx(yb - 40) and L["ties"][0][0][1] == pytest.approx(ya + 40)
    for k in ("tool0_mm", "refs_mm", "keepouts", "col_x_mm", "span_mm"):
        if k != "refs_mm":
            assert L[k] == one[k], k
    assert {k: v for k, v in L["refs_mm"].items() if k != jx} == {k: v for k, v in one["refs_mm"].items() if k != jx}
    bdir = ROOT / "examples" / "robots" / "sewing-loader" / "out"
    bc = json.loads((bdir / "concept-result.json").read_text(encoding="utf-8"))
    bb = json.loads((bdir / "build-result.json").read_text(encoding="utf-8"))
    _, bp = _picks(bb)
    with pytest.raises(C.CadError, match="双侧支撑只做三轴"):
        C.layout(bc["chosen"], bc["conditions"], bp, lib, "both_sides")


def test_pair_assembly_and_bodies():
    pytest.importorskip("gmsh")
    cr, br = _inputs()
    lib, picks = _picks(br)
    cad = C.assemble(cr["chosen"], cr["conditions"], picks, lib, x_support="both_sides")
    assert cad["status"] == "pass", (cad["interferences"], cad["keepout_hits"])
    names = [p["name"] for p in cad["parts"]]
    assert sum(n.startswith("立柱") for n in names) == 4 and sum(n.startswith("端横撑") for n in names) == 2
    assert sum(p["kind"] == "module" and p["joint"] == "j1_x" for p in cad["parts"]) == 2
    b = C.bodies(cad, br["picks"], 0.1, None)
    L = cad["layout"]
    car = [r for r in b["bodies"]["j1_x"] if "滑台（" in r[0]]
    ya, yb = L["x_rails_y"]
    assert [r[2][1] for r in car] == pytest.approx([ya - L["x_ref_mm"][1], yb - L["x_ref_mm"][1]])
    assert car[0][1] == br["picks"]["j1_x"]["carriage_kg"]
    assert b["origins"]["j1_x"] == pytest.approx(L["x_ref_mm"])


def test_pair_formula_hand_calc():
    pytest.importorskip("gmsh")
    cr, br = _inputs()
    lib, picks = _picks(br)
    cad = C.assemble(cr["chosen"], cr["conditions"], picks, lib, x_support="both_sides")
    L = cad["layout"]
    ya, yb = L["x_rails_y"]
    zc = L["beam_bottom_mm"] + 80
    fl = {"x_module_static_kg": 30.0, "moving_kg": 10.0, "thrust_x_n": 200.0, "thrust_y_n": 20.0, "inertia_z_n": 10.0,
          "cog_all_worst_mm": [0, ya + 0.75 * (yb - ya), 500], "cog_y_worst_mm": [0, yb, zc - 400], "cog_z_worst_mm": [0, yb, 100],
          "tool_worst_mm": [0, yb, 0]}
    f = C.frame_formula(cad, fl)
    E, Ic, hc, span = 68900.0, (100 ** 4 - 88 ** 4) / 12, L["beam_bottom_mm"], L["span_mm"]
    Ib = (80 * 160 ** 3 - 68 * 148 ** 3) / 12
    couple = 20 * 400 / (yb - ya)
    P = (10 * 9.81 + 10) * 0.75 + couple
    beam_kg = next(p["mass_kg"] for p in cad["parts"] if p["name"].startswith("横梁"))
    q = (beam_kg + 15) * 9.81 / span
    sag = 5 * q * span ** 4 / (384 * E * Ib) + P * span ** 3 / (48 * E * Ib)
    assert f["front_share"] == pytest.approx(0.75) and f["couple_n"] == pytest.approx(couple, rel=1e-4)
    assert f["sag_mm"] == pytest.approx(sag, rel=1e-3)
    assert f["sway_mm"] == pytest.approx(200 * hc ** 3 / (4 * 3 * E * Ic), rel=1e-3)
    assert f["tool_frame_mm"] == pytest.approx(f["sag_mm"] + f["sway_mm"] + f["sway_y_mm"], abs=1e-3)
    assert math.isfinite(f["f1_sway_hz"])


def test_pair_tool_interpolates_between_beams():
    """两根横梁跨中各沉 1、3 mm（不转），末端点在两梁之间 3/4 处：位移 = 0.25·1 + 0.75·3 = 2.5 mm"""
    L = {"x_rails_y": [0.0, 1000.0]}
    geo = {"x_mid": 0.0, "pads": [[[0, 0, -2], [0, 0, 0]], [[0, 0, -2], [0, 0, 0]]]}
    d = C.PROBE_OFFSET_MM

    def probes(tag, y0, uz):
        pts = {"pad": [0, y0, -2], "yp": [0, y0 + d, 0], "ym": [0, y0 - d, 0], "xp": [2 * d, y0, 0], "xm": [-2 * d, y0, 0]}
        return [{"id": k + tag, "u_mm": [0.0, 0.0, -uz]} for k in pts]
    out = C._tool_pair(L, {"tool_worst_mm": [0, 750, -500]}, geo, probes("_a", 0, 1.0) + probes("", 1000, 3.0), 0.0)
    assert out["tool_share_front"] == pytest.approx(0.75)
    assert out["u_tool_frame_mm"] == pytest.approx([0, 0, -2.5])
    assert np.allclose(out["rotation_rad"], 0) and np.allclose(out["rotation_rear_rad"], 0)


def test_single_side_layout_unchanged():
    b2 = ROOT / "examples" / "robots" / "sewing-loader-xyz" / "out" / "cad-result.json"
    res = json.loads(b2.read_text(encoding="utf-8"))
    assert "x_support" not in res["cad"]["layout"] and C.fea_fingerprint(res) == res["frame_fea"]["fingerprint"]


def test_saved_result_consistent():
    """保存的双侧支撑结果：装配通过、复核选件收敛；两层网格差别小、力平衡；末端变形 + 重复定位 ≤ ±1 mm（Y 模组自身弯曲没算，判待确认）"""
    res = json.loads((EX / "cad-result.json").read_text(encoding="utf-8"))
    assert res["status"] == "unknown" and res["cad"]["status"] == "pass" and res["reverify"]["status"] == "pass"
    assert res["cad"]["layout"]["x_support"] == "both_sides"
    fe = res["frame_fea"]
    assert fe["mesh_change"]["u_pad"] < 0.05 and fe["mesh_change"]["f1"] < 0.05
    assert abs(fe["result"]["balance"]["force_error_ratio"]) < 1e-3
    assert fe["fingerprint"] == C.fea_fingerprint(res) and fe["limits"] == C.LIMITS_PAIR
    d = res["judge"]["deflection"]
    assert d["status"] == "unknown" and d["total_mm"] <= d["limit_mm"] and "两端支撑" in d["missing"][0]
    assert res["reverify"]["loads"]["j1_x"]["pair"]["qty"] == 2
    assert res["frame_loads"]["thrust_x_n"] == res["reverify"]["loads"]["j1_x"]["pair"]["total"]["thrust_n"]
