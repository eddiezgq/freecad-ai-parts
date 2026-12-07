"""B1a：机壳 F 版上件、下件、合件的加工要求（ADR-0164 第 13.2.2 节）。不读 STEP、不用 FreeCAD：只查写法、引用、出处、覆盖和判定。

指面核对（每个特征正好指到一个面）在生成时做（tools/partreq_media/build_housing_f.py 带 STEP 跑 check），结果连同要求文件的内容指纹
存在 wqls_hsg_check.json：要求文件手改了、没有重新带模型核对，这里就红。
"""

import hashlib
import json
import re
from pathlib import Path

import pytest

from engine.partreq.check import check
from freecad_addon.core.partreq_doc import ReqDoc

EX = Path(__file__).resolve().parents[1] / "examples" / "partreq"
FILES = {"u": "wqls_hsg_u.json", "l": "wqls_hsg_l.json", "p": "wqls_hsg_p.json"}
WQ = "42a09ee"
# 问渠特性表里每一条在本仓库的去向（快照；问渠特性表变了要同时改这里）
CITED = {
    "u": {"C1", "C2", "C3", "C7", "C8", "C9", "C10"},
    "l": {"C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9", "C10"},
    "p": {f"P{i}" for i in range(1, 30)} | {"P3m", "P5m"},
}
TO_PROCESS_DATA = {"u": {"C4", "C5", "C6"}, "l": set(), "p": set()}   # 整条都是工序尺寸（下件 C9 只有粗镗部分移走，过孔照录）


def _doc(k):
    return json.loads((EX / FILES[k]).read_text(encoding="utf-8"))


def _cited(d):
    out = set()
    for c in d["characteristics"]:
        ref = c["source"]["ref"]
        m = re.search(r"特性 ([^：]+)", ref)
        if m and "问渠" in ref:
            out |= {x.strip() for x in m.group(1).split("、")}
    return out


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
def test_with_model_record_matches_file_and_only_open_items_are_unknown(k):
    """生成时带模型核对的结果（STEP 不进仓库）：文件没被改过；除待定项和查不到的 H11，全部通过"""
    rec = json.loads((EX / "wqls_hsg_check.json").read_text(encoding="utf-8"))[FILES[k]]
    d = _doc(k)
    canon = hashlib.sha256(json.dumps(d, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    assert rec["content_sha256"] == canon, "要求文件改过，要重新跑 build_housing_f.py 带模型核对"
    assert rec["model_sha256"] == d["part"]["step_sha256"]
    assert {c for c, st in rec["by_characteristic"].items() if st == "unknown"} == _expected_unknown(d)
    assert {st for c, st in rec["by_characteristic"].items() if c not in _expected_unknown(d)} == {"pass"}
    assert set(rec["by_characteristic"]) == {c["id"] for c in d["characteristics"]}


@pytest.mark.parametrize("k", FILES)
def test_every_wenquest_item_is_cited_or_moved_to_process_data(k):
    d = _doc(k)
    assert _cited(d) == CITED[k]
    assert not (CITED[k] & TO_PROCESS_DATA[k])


@pytest.mark.parametrize("k", FILES)
def test_every_item_names_its_source_and_inspection(k):
    for c in _doc(k)["characteristics"]:
        ref = c["source"]["ref"]
        assert (f"问渠 {WQ}" in ref and "HSG-LS-" in ref) or ref.startswith("Eddie 2026-12-04"), c["id"]
        if c["type"] not in ("general_tolerance", "casting_tolerance"):
            note = c["inspection"].get("note", "")
            assert (f"问渠 {WQ}" in note and "检验" in note) or note.startswith("Eddie 2026-12-04"), c["id"]


def test_intermediate_sizes_are_not_part_requirements():
    """按尺寸判：粗镗尺寸（Ø39 / 34 / 31，下件 Ø31 / 13）和要配铰成锥销孔的 Ø9 工艺孔都不进零件要求"""
    for k in FILES:
        for c in _doc(k)["characteristics"]:
            if c["type"] in ("size", "fit") and c.get("size_kind") == "diameter":
                assert c["nominal_mm"] not in (39, 34, 31, 13, 9), (k, c["id"])
    wall = [c for c in _doc("l")["characteristics"] if "特性 C9" in c["source"]["ref"]]
    assert len(wall) == 1 and "Ø20 过孔" in wall[0]["text"] and wall[0]["features"] == ["wall20"]


def test_upper_shaft_is_the_f_version_three_bores():
    d = _doc("p")
    fits = {re.search(r"特性 (P\w+)", c["source"]["ref"]).group(1): (c["nominal_mm"], c["fit"]) for c in d["characteristics"]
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


def test_common_axis_tolerances_use_combined_zone():
    """被测是两孔公共轴线的（针杆两段、P13 上轴对下轴、P27 摆轴对下轴、压脚杆对针杆）写 CZ；P5、P8、P23、P25 两孔分别对基准评，不写"""
    seen = set()
    for k, cz, sep in (("p", ("P1", "P2", "P13", "P27"), ("P5", "P8", "P23", "P25")), ("u", ("C3", "C10"), ())):
        d = _doc(k)
        nfaces = {f["id"]: len(f["faces"]) for f in d["features"]}
        for c in d["characteristics"]:
            if c["type"] != "geometric" or sum(nfaces[f] for f in c.get("features", [])) < 2:
                continue
            cid = re.search(r"特性 (\w+)", c["source"]["ref"]).group(1)
            if cid in cz:
                assert "CZ" in c.get("modifiers", []), (k, cid)
                seen.add(cid)
            if cid in sep:
                assert "CZ" not in c.get("modifiers", []), (k, cid)
                seen.add(cid)
    assert seen == {"P1", "P2", "P13", "P27", "P5", "P8", "P23", "P25", "C3", "C10"}


def test_unsourced_zone_shapes_are_open():
    """问渠没写公差带形状的轴线平行度（P12、P13、P27、上件 C10）挂待定项，不自己补 Ø"""
    for k, ids in (("p", ("P12", "P13", "P27")), ("u", ("C10",))):
        d = _doc(k)
        pending = {c for q in d["open_questions"] for c in q.get("characteristics", [])}
        hit = 0
        for c in d["characteristics"]:
            m = re.search(r"特性 (\w+)", c["source"]["ref"])
            if c["type"] == "geometric" and m and m.group(1) in ids:
                assert c["id"] in pending and c.get("zone") != "diameter", (k, c["id"])
                hit += 1
        assert hit >= len(ids)


def test_pin_hole_distance_mismatch_is_open():
    d = _doc("l")
    q = [q for q in d["open_questions"] if "507.856" in q["text"]]
    assert q and q[0]["characteristics"]
