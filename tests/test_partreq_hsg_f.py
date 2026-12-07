"""B1a：机壳 F 版上件、下件、合件的加工要求（ADR-0164 第 13.2.2 节）。不读 STEP、不用 FreeCAD：只查写法、引用、出处和判定。

指面核对（每个特征正好指到一个面）在生成时做过（tools/partreq_media/build_housing_f.py 用 STEP 跑 check）；这里查留在仓库里的结果。
"""

import json
from pathlib import Path

import pytest

from engine.partreq.check import check
from freecad_addon.core.partreq_doc import ReqDoc

EX = Path(__file__).resolve().parents[1] / "examples" / "partreq"
FILES = {"u": "wqls_hsg_u.json", "l": "wqls_hsg_l.json", "p": "wqls_hsg_p.json"}


def _doc(k):
    return json.loads((EX / FILES[k]).read_text(encoding="utf-8"))


def _expected_unknown(d):
    pending = {c for q in d.get("open_questions", []) for c in q.get("characteristics", [])}
    h11 = {c["id"] for c in d["characteristics"] if c.get("fit") == "H11"}   # ISO 286 表只收 3–80 mm 常用公差带，H11 查不到（不猜）
    return pending | h11


@pytest.mark.parametrize("k", FILES)
def test_without_model_only_face_checks_and_open_items_are_unknown(k):
    d = _doc(k)
    assert ReqDoc(d).schema_errors() == []
    rep = check(d)
    unknown = {cid for cid, st in rep.by_characteristic.items() if st == "unknown"}
    with_faces = {c["id"] for c in d["characteristics"] if c.get("features")}
    assert unknown == _expected_unknown(d) | with_faces           # 没给模型：指面的都判不了
    assert set(rep.by_characteristic.values()) <= {"pass", "unknown"}


@pytest.mark.parametrize("k", FILES)
def test_with_model_record_only_open_items_are_unknown(k):
    """生成时带模型核对的结果（STEP 不进仓库）：除待定项和查不到的 H11，全部通过"""
    rec = json.loads((EX / "wqls_hsg_check.json").read_text(encoding="utf-8"))[FILES[k]]
    d = _doc(k)
    assert rec["model_sha256"] == d["part"]["step_sha256"]
    assert {c for c, st in rec["by_characteristic"].items() if st == "unknown"} == _expected_unknown(d)
    assert {st for c, st in rec["by_characteristic"].items() if c not in _expected_unknown(d)} == {"pass"}
    assert set(rec["by_characteristic"]) == {c["id"] for c in d["characteristics"]}


@pytest.mark.parametrize("k", FILES)
def test_every_item_names_its_source(k):
    for c in _doc(k)["characteristics"]:
        ref = c["source"]["ref"]
        assert ("问渠" in ref and "42a09ee" in ref) or "Eddie" in ref, c["id"]


def test_upper_shaft_is_the_f_version_three_bores():
    d = _doc("p")
    fits = {c["source"]["ref"].split("特性 ")[1].split("：")[0]: (c["nominal_mm"], c["fit"]) for c in d["characteristics"]
            if c["type"] == "fit" and "特性 P" in c["source"]["ref"]}
    assert fits["P3"] == (40, "H7") and fits["P3m"] == (35, "H7") and fits["P4"] == (32, "H7")
    b = next(x for x in d["datums"] if x["label"] == "B")
    assert b["features"] == ["b40", "b32"]                       # 公共轴线 B 由前、后两孔建立，中间孔对 B 评同轴度


def test_needle_bore_two_diameters_one_common_axis():
    d = _doc("u")
    fits = sorted((c["nominal_mm"], c["features"][0]) for c in d["characteristics"] if c["type"] == "fit" and "针杆" in
                  next(f["name"] for f in d["features"] if f["id"] == c["features"][0]))
    assert fits == [(10, "needle_up"), (12, "needle_lo")]
    n = next(x for x in d["datums"] if x["label"] == "N")
    assert n["features"] == ["needle_lo", "needle_up"]


def test_intermediate_process_sizes_are_not_part_requirements():
    """粗镗尺寸（上件 C4、C5，下件 C9）是工序尺寸，放工序数据（B1b），不进零件要求"""
    for k, ids in (("u", ("C4", "C5")), ("l", ("C9",))):
        refs = [c["source"]["ref"] for c in _doc(k)["characteristics"]]
        for cid in ids:
            assert not any(r.endswith(f"特性 {cid}") or f"特性 {cid}：" in r for r in refs)


def test_pin_hole_distance_mismatch_is_open():
    d = _doc("l")
    q = [q for q in d["open_questions"] if "507.856" in q["text"]]
    assert q and q[0]["characteristics"]
