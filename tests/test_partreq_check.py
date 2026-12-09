"""engine/partreq：加工要求的核对（ADR-0164 第 13.1 节）——程序只查对，不替人定。"""

import copy
import json
from pathlib import Path

import pytest

from engine.partreq.check import check
from engine.partreq.faces import ModelFace, find, selector_from_face

FIX = Path(__file__).parent / "fixtures" / "part-requirements" / "valid"
SHA = "1" * 64


def doc(name="common_and_external_datums"):
    return copy.deepcopy(json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))["instance"])


def model_faces(d):
    """按几何条件造出“模型”的面（正好一一对上），再加几个干扰面。"""
    out = []
    for f in d["features"]:
        for s in f["faces"]:
            kw = {"index": len(out), "surface": s["surface"], "center": tuple(s["center"]), "area_mm2": 100.0}
            if s["surface"] == "plane":
                kw.update(normal=tuple(s["normal"]), point=tuple(s["point"]))
            elif s["surface"] == "cylinder":
                kw.update(axis_point=tuple(s["axis_point"]), axis_dir=tuple(s["axis_dir"]), radius_mm=s["radius_mm"])
            out.append(ModelFace(**kw))
    # 干扰：同一轴线上另一段孔（形心不同）、同一平面上另一块面
    out.append(ModelFace(len(out), "cylinder", (60, 0, 200), 80.0, axis_point=(0, 0, 200), axis_dir=(-1, 0, 0), radius_mm=17.5))
    out.append(ModelFace(len(out), "plane", (90, 40, 10), 50.0, normal=(0, 0, 1), point=(90, 40, 10)))
    return out


def res(report, name):
    return next(r for r in report.results if r.check == name)


def test_clean_document_with_model():
    d = doc()
    r = check(d, model_faces(d), SHA)
    assert res(r, "partreq_face_match").status == "pass"
    assert res(r, "partreq_size_vs_model").status == "pass"
    assert res(r, "partreq_fit_codes").status == "pass"
    assert res(r, "partreq_model_fingerprint").status == "pass"
    # 基准 A 在下件上：用到它的特性提示尺寸链
    assert res(r, "partreq_external_datums").status == "warn"
    assert r.by_characteristic == {"h1": "pass", "h2": "pass", "h3": "pass", "h4": "warn", "h5": "pass", "h6": "pass", "h7": "pass"}
    assert r.status == "warn"
    assert r.faces["bore35"] == [0]


def test_without_model_is_unknown_not_pass():
    r = check(doc())
    assert r.status == "unknown"
    assert r.by_characteristic["h1"] == "unknown" and r.by_characteristic["h7"] == "pass"  # 整件通用要求不指面


def test_face_missing_and_ambiguous():
    d = doc()
    faces = model_faces(d)
    d["features"][0]["faces"][0]["center"] = [999, 0, 200]           # 找不到
    faces.append(ModelFace(len(faces), "plane", (30, 0, 10), 10.0, normal=(0, 0, 1), point=(0, 0, 10)))  # 与针板面形心重合
    r = check(d, faces, SHA)
    msgs = [f.message for f in res(r, "partreq_face_match").findings if f.status == "fail"]
    assert any("找不到" in m and "bore35" in m for m in msgs)
    assert any("指到 2 个面" in m and "plate" in m for m in msgs)
    # 指不到面的特征：用它的特性、以它为基准的特性都 fail
    assert r.by_characteristic["h1"] == "fail" and r.by_characteristic["h3"] == "fail" and r.by_characteristic["h5"] == "fail"
    assert r.by_characteristic["h6"] == "fail"


def test_area_separates_coincident_faces():
    d = doc()
    faces = model_faces(d)
    faces.append(ModelFace(len(faces), "plane", (30, 0, 10), 10.0, normal=(0, 0, 1), point=(0, 0, 10)))
    d["features"][3]["faces"][0]["area_mm2"] = 100.0
    assert res(check(d, faces, SHA), "partreq_face_match").status == "pass"


def test_size_mismatch_with_model():
    d = doc()
    d["characteristics"][0]["nominal_mm"] = 36                      # 模型孔是 Ø35
    r = check(d, model_faces(d), SHA)
    f = [x for x in res(r, "partreq_size_vs_model").findings if x.status == "fail"]
    assert len(f) == 1 and "对不上" in f[0].message and f[0].measured == pytest.approx(35)
    assert r.by_characteristic["h1"] == "fail"


def test_model_inside_tolerance_is_accepted():
    d = doc()
    faces = [f if f.index != 0 else ModelFace(0, "cylinder", f.center, f.area_mm2, axis_point=f.axis_point,
                                              axis_dir=f.axis_dir, radius_mm=17.506) for f in model_faces(d)]
    d["features"][0]["faces"][0]["radius_mm"] = 17.506
    assert res(check(d, faces, SHA), "partreq_size_vs_model").status == "pass"  # Ø35.012 在 H7 的 0~+0.025 里


def test_fit_not_in_table_is_unknown_and_conflict_is_fail():
    d = doc()
    d["characteristics"][0]["fit"] = "G7"                           # 程序表里没收（F7 在 A3 PR③ 收进了 ISO 286 表）
    d["characteristics"][1]["upper_mm"], d["characteristics"][1]["lower_mm"] = 0.03, 0.0  # Ø32 H7 是 +0.025/0
    r = check(d)
    st = {f.message.split("：")[0]: f.status for f in res(r, "partreq_fit_codes").findings}
    assert st["特性 h1（球标 1）Ø35 G7"] == "unknown"
    assert st["特性 h2（球标 2）Ø32 H7"] == "fail"
    d["characteristics"][0]["fit"] = "F7"                           # 收进表以后能查到，不再是“不知道”
    st = {f.message.split("：")[0]: f.status for f in res(check(d), "partreq_fit_codes").findings}
    assert st["特性 h1（球标 1）Ø35 F7"] == "pass"


def test_ids_refs_values():
    d = doc()
    d["characteristics"][1]["balloon"] = 1
    d["datums"][1]["features"] = ["bore35", "nope"]
    d["datum_systems"].append({"id": "DS-X", "refs": ["A", "C"]})
    d["characteristics"][3]["datum_system"] = "DS-NONE"
    d["characteristics"].append({"id": "s1", "balloon": 9, "type": "size", "features": ["plate"], "nominal_mm": 10,
                                 "upper_mm": -0.1, "lower_mm": 0.1, "size_kind": "distance", "source": {"kind": "person", "ref": "x"},
                                 "inspection": {"method": "caliper", "sampling": {"kind": "sample", "n": 5, "per": 2}}})
    d["views"] = [{"id": "V1", "name": "v", "show": ["h1", "zz"]}]
    r = check(d)
    assert "球标重复：1" in [f.message for f in res(r, "partreq_ids").findings]
    refs = " ".join(f.message for f in res(r, "partreq_references").findings)
    for s in ("特征 nope 不存在", "基准 C 没有定义", "DS-NONE 不存在", "特性 zz 不存在"):
        assert s in refs
    vals = " ".join(f.message for f in res(r, "partreq_values").findings)
    assert "上偏差 -0.1 小于下偏差 0.1" in vals and "抽检 5 件多于批量 2 件" in vals
    assert r.by_characteristic["s1"] == "fail" and r.by_characteristic["h4"] == "fail"


def test_open_question_marks_unknown():
    d = doc()
    d["open_questions"] = [{"id": "Q1", "text": "电机止口 Ø80 还是 Ø52", "characteristics": ["h1"], "ask": "Eddie"}]
    r = check(d, model_faces(d), SHA)
    assert r.by_characteristic["h1"] == "unknown" and res(r, "partreq_open_questions").status == "unknown"


def test_open_question_downgrades_known_size_conflict():
    d = doc()
    d["characteristics"][0]["nominal_mm"] = 80                      # 像电机止口：表上写 Ø80，模型是别的
    d["open_questions"] = [{"id": "Q1", "text": "止口 Ø80 还是 Ø52", "characteristics": ["h1"], "ask": "Eddie"}]
    r = check(d, model_faces(d), SHA)
    f = next(x for x in res(r, "partreq_size_vs_model").findings if "h1" in x.message)
    assert f.status == "unknown" and "待定项 Q1" in f.message
    assert r.by_characteristic["h1"] == "unknown"
    d["open_questions"] = []
    assert check(d, model_faces(d), SHA).by_characteristic["h1"] == "fail"


def test_fingerprint_changed_is_warn():
    d = doc()
    assert res(check(d, model_faces(d), "2" * 64), "partreq_model_fingerprint").status == "warn"


def test_selector_roundtrip_and_axis_sign():
    f = ModelFace(4, "cylinder", (1, 2, 3), 12.0, axis_point=(0, 2, 3), axis_dir=(1, 0, 0), radius_mm=5)
    sel = selector_from_face(f)
    assert find(sel, [f]) == [f]
    sel["axis_dir"] = [-1, 0, 0]                                     # 轴线方向正负不论
    sel["axis_point"] = [50, 2, 3]                                   # 轴线上任一点
    assert find(sel, [f]) == [f]
    sel["radius_mm"] = 5.01
    assert find(sel, [f]) == []
    p = ModelFace(0, "plane", (0, 0, 0), 1.0, normal=(0, 0, 1), point=(0, 0, 0))
    s2 = selector_from_face(p)
    s2["normal"] = [0, 0, -1]                                       # 平面外法向要同向
    assert find(s2, [p]) == []


def test_diameter_on_non_cylinder_is_unknown_not_pass():
    """STEP 里圆柱常存成 B 样条：直径比不了，判 unknown，不能当作对上了。"""
    d = doc()
    faces = [f if f.index != 0 else ModelFace(0, "other", f.center, f.area_mm2) for f in model_faces(d)]
    d["features"][0]["faces"][0] = {"surface": "other", "center": list(faces[0].center)}
    r = check(d, faces, SHA)
    assert r.by_characteristic["h1"] == "unknown"
    assert any("不是圆柱面" in f.message for f in res(r, "partreq_size_vs_model").findings)


def test_hole_fit_on_outer_cylinder_fails():
    d = doc()
    faces = [f if f.index != 0 else ModelFace(0, "cylinder", f.center, f.area_mm2, axis_point=f.axis_point,
                                              axis_dir=f.axis_dir, radius_mm=f.radius_mm, inner=False) for f in model_faces(d)]
    r = check(d, faces, SHA)
    assert r.by_characteristic["h1"] == "fail"
    assert any("外圆柱" in f.message for f in res(r, "partreq_size_vs_model").findings)


def test_shared_face_warn_and_duplicate_face_fail():
    d = doc()
    faces = model_faces(d)
    d["features"].append(copy.deepcopy(d["features"][3]) | {"id": "plate2", "name": "复制的"})
    d["features"][2]["faces"].append(copy.deepcopy(d["features"][2]["faces"][0]))
    r = check(d, faces, SHA)
    msgs = {f.status: f.message for f in res(r, "partreq_face_match").findings if f.status != "pass"}
    assert "plate、plate2" in msgs["warn"] and "同一个模型面写了两次" in msgs["fail"]


def test_refinement_datum_counts_for_external_and_failures():
    d = doc()
    d["characteristics"][4]["refinement"] = {"tolerance_mm": 0.02, "datum_system": "DS-A"}  # h5 下格用外部基准 A
    r = check(d, model_faces(d), SHA)
    assert r.by_characteristic["h5"] == "warn"


def test_missing_fingerprint_is_warn_and_multiple_pending():
    d = doc()
    del d["part"]["step_sha256"]
    d["characteristics"][0]["nominal_mm"] = 80
    d["open_questions"] = [{"id": "Q1", "text": "a", "characteristics": ["h1"], "ask": "Eddie"},
                           {"id": "Q2", "text": "b", "characteristics": ["h1"], "ask": "Eddie"}]
    r = check(d, model_faces(d), SHA)
    assert res(r, "partreq_model_fingerprint").status == "warn"
    assert any("Q1、Q2" in f.message for f in res(r, "partreq_size_vs_model").findings)



def zfind(report, cid):
    return [f.status for f in res(report, "partreq_zone_direction").findings if f"特性 {cid}（" in f.message]


def test_zone_direction_perpendicular_to_axis_passes():
    """ADR-0199：轴线的宽度带方向垂直于轴线 → 这一项通过。"""
    d = doc("position_width_direction")
    r = check(d, model_faces(d), SHA)
    z = res(r, "partreq_zone_direction")
    assert z.status == "pass" and len(z.findings) == 3
    assert all(r.by_characteristic[c] == "pass" for c in ("C10", "C11", "C12"))


def test_zone_direction_along_axis_fails():
    d = doc("position_width_direction")
    next(c for c in d["characteristics"] if c["id"] == "C10")["zone_direction"] = [0, 0.6, 0.8]   # 有沿轴线（z）的分量
    r = check(d, model_faces(d), SHA)
    assert res(r, "partreq_zone_direction").status == "fail"
    assert r.by_characteristic["C10"] == "fail" and r.by_characteristic["C11"] == "pass"


def test_axis_width_zone_without_direction_is_unknown():
    d = doc("position_width_direction")
    c11 = next(c for c in d["characteristics"] if c["id"] == "C11")
    del c11["zone_direction"]
    r = check(d, model_faces(d), SHA)
    assert res(r, "partreq_zone_direction").status == "unknown" and zfind(r, "C11") == ["unknown"]
    assert r.by_characteristic["C11"] == "unknown"
    c11["zone"] = "diameter"                       # Ø 带的轴线位置度不用写方向
    r = check(d, model_faces(d), SHA)
    assert zfind(r, "C11") == [] and r.by_characteristic["C11"] == "pass"


def test_zone_direction_on_plane_must_follow_normal_and_tiny_vector_fails():
    d = doc("position_width_direction")
    d["characteristics"].append({"id": "C20", "balloon": 20, "type": "geometric", "features": ["F-top"], "symbol": "parallelism",
                                 "tolerance_mm": 0.05, "zone_direction": [1, 0, 0], "datum_system": "DS-A",
                                 "source": {"kind": "design_doc", "ref": "测试"}})
    d["characteristics"].append({"id": "C21", "balloon": 21, "type": "geometric", "features": ["F-bore"], "symbol": "position",
                                 "tolerance_mm": 0.2, "zone_direction": [1e-14, 0, 0], "datum_system": "DS-A",
                                 "source": {"kind": "design_doc", "ref": "测试"}})
    r = check(d)
    assert zfind(r, "C20") == ["fail"]               # 平面的宽度带沿法向（z），写成 x 不对
    assert zfind(r, "C21") == ["fail"] and r.by_characteristic["C21"] == "fail"   # 近似零向量：schema 只拒收全 0
    d["characteristics"][-2]["zone_direction"] = [0, 0, -2]
    assert zfind(check(d), "C20") == ["pass"]


def test_zone_direction_on_mixed_feature_is_not_recorded_as_pass():
    """被测要素既有轴线又有平面：方向没核对，不给这条特性记通过（只写一条 not_applicable）"""
    d = doc("position_width_direction")
    d["characteristics"].append({"id": "C22", "balloon": 22, "type": "geometric", "features": ["F-bore", "F-top"],
                                 "symbol": "position", "tolerance_mm": 0.2, "zone_direction": [1, 0, 0], "datum_system": "DS-A",
                                 "source": {"kind": "design_doc", "ref": "测试"}})
    r = check(d)
    assert zfind(r, "C22") == ["not_applicable"]
