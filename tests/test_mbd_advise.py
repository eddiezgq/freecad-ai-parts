"""积分器建议（ADR-0098 E3）"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

from analysis.mbd.dae import advise
from tests.test_mbd_hht_jac import beam_chain, crank_flex

FIX = Path(__file__).parent / "fixtures" / "mbd-model" / "valid"


def _load(name):
    doc = json.loads((FIX / name).read_text(encoding="utf-8"))
    return doc.get("instance", doc)


def test_plain_mechanism_gets_explicit():
    s = advise.suggest(_load("pendulum.json"))
    assert s["integrator"] == "DOP853" and "不硬" in s["reason"]


def test_flex_and_beams_get_hht_with_tolerances():
    s = advise.suggest(crank_flex(0.01, 10))
    assert s["integrator"] == "HHT" and s["rtol"] == 1e-6 and "柔性构件 rod" in s["reason"]
    s = advise.suggest(beam_chain(5))
    assert s["integrator"] == "HHT" and s["rtol"] == 1e-7 and "梁元件" in s["reason"]
    m = beam_chain(5)
    m["contacts"] = [{"id": "c"}]
    assert advise.suggest(m)["rtol"] == 1e-8


def test_not_dynamic_no_advice_and_apply_respects_user_choice():
    m = _load("pendulum.json")
    m2 = copy.deepcopy(m)
    m2["analysis"] = {"type": "kinematic", "end_time_s": 1}
    assert advise.suggest(m2) == {} and advise.apply(m2) is None
    m3 = beam_chain(5)
    del m3["analysis"]["integrator"]
    why = advise.apply(m3)
    assert m3["analysis"]["integrator"] == "HHT" and m3["analysis"]["rtol"] == 1e-7 and why
    m4 = beam_chain(5)
    m4["analysis"]["integrator"] = "DOP853"
    assert advise.apply(m4) is None and m4["analysis"]["integrator"] == "DOP853"


def test_nonlinear_beam_counts_as_beam():
    from tests.test_mbd_nlbeam import cantilever

    m = cantilever([])
    m["analysis"] = {"type": "dynamic", "end_time_s": 0.01}
    s = advise.suggest(m)
    assert s["integrator"] == "HHT" and s["rtol"] == 1e-7 and "大变形梁" in s["reason"]


# ---- 问渠 CAD 0.5 细则 A2-6、A2-7（《多体动力学》书线索第 3、50 条）


def _spinner(w_deg_s, steps, integrator=None):
    m = {"format": "mbd-model/1", "name": "转子", "gravity_mm_s2": [0, 0, 0],
         "bodies": [{"id": "rotor", "mass_kg": 1.0, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 1e-3, "iyy": 1e-3, "izz": 2e-3},
                     "w0_deg_s": [0, 0, w_deg_s]}],
         "joints": [], "analysis": {"type": "dynamic", "end_time_s": 0.1, "output_steps": steps}}
    if integrator:
        m["analysis"]["integrator"] = integrator
    return m


def test_fast_spin_advice():
    # 200 rad/s、0.1 s、10 个输出点：每个间隔 2 rad
    s = advise.suggest(_spinner(math.degrees(200), 10))
    assert s["integrator"] == "DOP853" and s["rtol"] == 1e-10 and s["fast"]["steps_needed"] == 40
    assert "HHT 对高速转动误差大" in s["reason"]
    assert advise.suggest(_spinner(math.degrees(200), 100)).get("fast") is None


def test_run_model_warns_hht_on_fast_spin():
    from analysis.mbd.dae.run import run_model

    _, msgs = run_model(_spinner(math.degrees(200), 10, "HHT"))
    assert any("高速转动用 HHT 误差大" in m for m in msgs), msgs


def test_run_model_applies_advice_without_integrator():
    # 线索第 50 条：不写积分器时与界面一样按模型选（大变形梁 → HHT），并说明
    from analysis.mbd.dae.run import run_model
    from tests.test_mbd_nlbeam import cantilever

    m = cantilever([])
    m["analysis"] = {"type": "dynamic", "end_time_s": 0.002, "output_steps": 2}
    data, msgs = run_model(m)
    assert data["solver"]["integrator"] == "HHT" and data["solver"]["rtol"] == 1e-7
    assert any(x.startswith("模型没写积分器，按模型选了 HHT") for x in msgs), msgs
    assert "integrator" not in m["analysis"]           # 不改调用方的模型


def test_solid_contact_gets_hht():
    """ADR-0173：有实体接触 → HHT、rtol 1e-8；只有球、平面、曲线、网格接触（d3 例子）仍是 DOP853"""
    from tests.test_mbd_solid_contact import box_mesh, cube_on

    v, f = box_mesh(-50, -50, -20, 50, 50, 0)
    solid = cube_on({"id": "base", "type": "solid", "body": "ground", "vertices_mm": v, "faces": f},
                    analysis={"type": "dynamic", "end_time_s": 0.1})
    s = advise.suggest(solid)
    assert s["integrator"] == "HHT" and s["rtol"] == 1e-8 and "实体接触" in s["reason"]
    d3 = json.loads((Path(__file__).parent / "fixtures/mbd-model/valid/d3_contacts.json").read_text(encoding="utf-8"))
    assert advise.suggest(d3["instance"])["integrator"] == "DOP853"
