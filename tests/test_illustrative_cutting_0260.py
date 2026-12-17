"""ADR-0260 S2a：示意切削载荷表。核对表里引用的行在别的表里查得到、等级写对、示意值都带来历。"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "schema" / "rules"
T = json.loads((RULES / "illustrative-cutting.json").read_text(encoding="utf-8"))
KIENZLE = {r["key"]: r for r in yaml.safe_load((ROOT / "analysis/common/kienzle.yaml").read_text(encoding="utf-8"))["rows"]}
SF = json.loads((RULES / "clamp-safety-factors.json").read_text(encoding="utf-8"))


def test_materials_are_kienzle_rows():
    mats = [T["material"]["default"], *T["material"]["parts"].values()]
    for m in mats:
        assert m["kienzle"] in KIENZLE, m
    assert T["material"]["default"]["tier"] == "示意值"          # 材料没给时用的缺省是示意值，不冒充出处


def test_safety_factor_options_exist():
    opts = {e["factor"]: {o["id"] for o in e["options"]} for e in SF["entries"]}
    v = T["safety_factor"]["value"]
    for k in ("K0", "K1", "K3", "K4", "K5", "K6"):
        assert v[k] in opts[k], k
    assert v["K2"]["row"] in {r["id"] for r in SF["k2_table"]}


def test_k2_material_matches_kienzle_group_and_resolves():
    """每种材料的 K2 档和它的 Kienzle 行同类（K 组铸铁，P、M 组钢），并且能在表 3-2 里选出唯一一档"""
    from engine.workholding.clamp_factors import _k2
    row = T["safety_factor"]["value"]["K2"]["row"]
    for m in [T["material"]["default"], *T["material"]["parts"].values()]:
        grp = KIENZLE[m["kienzle"]]["iso_group"]
        assert m["k2"]["material"] == ("cast_iron" if grp == "K" else "steel"), m
        _k2({"row": row, **m["k2"]})                              # 钢有两档时没写条件会报错


def test_teaching_defaults_are_marked_illustrative():
    p = T["params"]
    for k in ("d_mm", "teeth", "fz_mm", "ap_mm", "kappa_deg", "radial_ratio", "axial_ratio"):
        assert p[k]["tier"] == "示意值" and p[k]["source"], k
    assert p["ae"]["value"] == "d" and p["ae"]["tier"] == "理论计算"
    assert float(p["teeth"]["value"]).is_integer()
    assert p["radial_ratio"]["value"] < 1 and p["axial_ratio"]["value"] < 1


def test_load_face_is_not_a_machined_face_and_verdict_is_labelled():
    assert T["operation"]["machined"] is False
    assert T["verdict"]["label"] == "示意通过" and "示意" in T["verdict"]["text"]
    assert T["verdict"]["fail_label"] == "示意不通过"


def test_safety_factor_choice_is_illustrative_without_process_data():
    """没有工序数据时安全系数各档是假定的，记示意值（会列在结论旁边）"""
    assert T["safety_factor"]["tier"] == "示意值"
