"""ADR-0222 B 节：夹具记录里照存安全系数的选档（choice、各档值和页码、乘积）和“摩擦系数按手册选”的标记。只改格式，不改代码"""

from __future__ import annotations

import copy

from kb.validation import errors as schema_errors
from tests.test_fixture_inventory import record

CHOICE = {"K0": "base", "K1": "rough", "K2": {"row": "peripheral_mill_fc", "material": "steel", "condition": "含碳量小于 0.3%"},
          "K3": "interrupted", "K4": "manual", "K5": "handle_convenient", "K6": "contact_definite"}
TIERS = [{"factor": "K0", "choice": "base", "label": "基本安全系数：基本", "value": 1.5, "page": 69},
         {"factor": "K1", "choice": "rough", "label": "加工性质：粗加工", "value": 1.2, "page": 69},
         {"factor": "K2", "choice": "peripheral_mill_fc/steel/含碳量小于 0.3%", "label": "圆周铣削（粗、精） Fc，钢", "value": 1.8,
          "page": 70},
         {"factor": "K3", "choice": "interrupted", "label": "切削特点：断续切削", "value": 1.2, "page": 69},
         {"factor": "K4", "choice": "manual", "label": "夹紧力的稳定性：手动夹紧", "value": 1.3, "page": 69},
         {"factor": "K5", "choice": "handle_convenient", "label": "手动夹紧时的手柄位置：操作方便", "value": 1.0, "page": 69},
         {"factor": "K6", "choice": "contact_definite", "label": "仅有力矩使工件回转时工件与支承面接触的情况：接触点确定", "value": 1.0,
          "page": 69}]
SAFETY = {"choice": CHOICE, "tiers": TIERS, "k": 1.5 * 1.2 * 1.8 * 1.2 * 1.3, "source": "测试", "draft": True}


def _with(**settings) -> dict:
    rec = copy.deepcopy(record())
    rec["settings"].update(settings)
    return rec


def test_safety_factor_and_friction_rule_are_valid_settings():
    rec = _with(safety_factor=SAFETY)
    rec["settings"].pop("friction", None)
    rec["settings"]["friction_by_rule"] = True
    assert not schema_errors("fixture-record.schema.json", rec)


def test_friction_and_friction_by_rule_are_exclusive():
    rec = _with(friction={"mu": 0.1, "source": "测试"}, friction_by_rule=True)
    assert schema_errors("fixture-record.schema.json", rec)


def test_friction_by_rule_is_only_true():
    rec = _with(friction_by_rule=False)
    rec["settings"].pop("friction", None)
    assert schema_errors("fixture-record.schema.json", rec)


def test_safety_factor_needs_all_seven_tiers_and_choices():
    s = copy.deepcopy(SAFETY)
    s["tiers"] = s["tiers"][:6]
    assert schema_errors("fixture-record.schema.json", _with(safety_factor=s))
    s = copy.deepcopy(SAFETY)
    del s["choice"]["K3"]
    assert schema_errors("fixture-record.schema.json", _with(safety_factor=s))
    s = copy.deepcopy(SAFETY)
    s["choice"]["K2"] = {"row": "peripheral_mill_fc", "material": "brass"}
    assert schema_errors("fixture-record.schema.json", _with(safety_factor=s))


def test_safety_factor_k_and_values_not_below_one():
    s = copy.deepcopy(SAFETY)
    s["k"] = 0.9
    assert schema_errors("fixture-record.schema.json", _with(safety_factor=s))
    s = copy.deepcopy(SAFETY)
    s["tiers"][0]["value"] = 0.5
    assert schema_errors("fixture-record.schema.json", _with(safety_factor=s))
