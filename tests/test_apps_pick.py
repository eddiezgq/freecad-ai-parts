"""选型取法统一（《多体动力学》书第 40 章线索第 67、68、74 条，问渠 CAD 0.5 细则 A5-18、A5-20、A5-21）。不联网。"""
from types import SimpleNamespace

from examples.apps import common as C
from examples.apps.cobot_arm import _no_pick_reason


def _cand(name, overall, mass, checks=()):
    return SimpleNamespace(system={"name": name, "components": []}, report={"overall": overall, "checks": list(checks)}, mass=mass)


def _mass(system):
    return system["m"] if "m" in system else None


def test_pass_before_warn_and_lightest_within():
    cs = [_cand("warn-light", "warn", 1.0), _cand("pass-heavy", "pass", 3.2), _cand("pass-light", "pass", 1.88)]
    for c in cs:
        c.system["m"] = c.mass
    best, rule = C.pick(cs, mass=_mass)
    assert best.system["name"] == "pass-light" and "全部校验通过的候选里取外购件最轻的" in rule


def test_warn_only_states_fallback_and_measure():
    c6 = {"check": "C6", "status": "warn", "message": "电机峰值扭矩经减速后 307.7 N·m > 减速器瞬间允许最大 284 N·m",
          "findings": [{"measured": 307.7, "limit": 284.0}]}
    cs = [_cand("a", "warn", 2.0, [c6]), _cand("b", "warn", 1.5, [c6])]
    for c in cs:
        c.system["m"] = c.mass
    best, rule = C.pick(cs, mass=_mass)
    assert best.system["name"] == "b" and "没有全部校验通过的候选" in rule and "C6" in rule


def test_zero_candidates_reason_names_the_gap():
    req = {"output_torque_peak_nm": 1e5, "output_torque_cont_nm": 1e4, "output_speed_rpm": 10.0, "safety_factor": 1.2}
    txt = _no_pick_reason("j2", (req, None, 0))
    assert "零件库里没有能满足的组合" in txt and "差" in txt and "带质量数据" not in txt
    assert "缺电机或减速器的样本质量" in _no_pick_reason("j2", (req, None, 5))
