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
    groups = {KIENZLE[m["kienzle"]]["iso_group"] for m in [T["material"]["default"], *T["material"]["parts"].values()]}
    assert groups <= set(T["safety_factor"]["k2_material"])       # 用到的材料组都有 K2 的材料档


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
