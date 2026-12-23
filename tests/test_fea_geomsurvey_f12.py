"""几何体检单（细则-F12 决定 7、8，PR ⑥）：列出能处理的地方，勾选后写进算例；装配拆开、绑定后对整块粘合的结果"""

from __future__ import annotations

import pytest

import analysis
from analysis.fea import geomprep
from analysis.fea import geomsurvey as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.test_fea_geomcheck_f12 import _assembly, _plate, _study, _tube


def _kinds(sv):
    return [x["kind"] for x in sv["items"]]


def test_assembly_survey_split_and_bond_matches_glued(tmp_path):
    """装配 STEP（底板、轴承座、轴三块贴合）：体检单列“拆装配”一条、候选连接恰好三条（都要先拆）；
    全勾（绑定）后算：轴顶受侧向力的位移与三块粘成一块（共节点）的结果差 ≤ 3 %
    （绑定是非协调网格的 TIE，随网格加密趋近共节点：h = 4 mm 时差 2.8 %，h = 2.5 mm 时差 1.5 %）"""
    _need_fea()
    p = _assembly(tmp_path)
    st = _study([("asm", p)], [], [], size=4.0)
    sv = S.survey(st)
    asm = [x for x in sv["items"] if x["kind"] == "assembly"]
    cont = [x for x in sv["items"] if x["kind"] == "contact"]
    assert len(asm) == 1 and asm[0]["detail"]["solids"] == 3 and not asm[0]["detail"]["must_split"]
    assert len(cont) == 3 and all(x["needs"] == [asm[0]["id"]] for x in cont)
    assert sorted(x["detail"]["surface"] for x in cont) == ["cylinder", "plane", "plane"]
    new, refused = S.apply(st, sv, {asm[0]["id"]: True, **{x["id"]: "bonded" for x in cont}})
    assert not refused and len(new["connections"]) == 3 and all(c["detected"] for c in new["connections"])
    split, _ = geomprep.split(new, tmp_path / "look")              # 拆开后的面号：找底板底面、轴顶面
    fs = {b["id"]: _faces(b["step_path"]) for b in split["bodies"]}
    base = next(b for b, f in fs.items() if any(abs(x["center"][2]) < 1e-6 and x["kind"] == "plane" for x in f))
    shaft = next(b for b, f in fs.items() if any(abs(x["center"][2] - 80) < 1e-6 and x["kind"] == "plane" for x in f))
    new["supports"] = [{"type": "fixed", "body": base, "faces": [_plane(fs[base], 2, 0)]}]
    new["loads"] = [{"type": "force", "body": shaft, "faces": [_plane(fs[shaft], 2, 80)], "vector_n": [100, 0, 0]}]
    r_split = analysis.run("fea", new)
    assert r_split["status"] == "ok", r_split["messages"]
    fg = _faces(p)                                                 # 不拆：三块粘成一个零件（贴合面共节点）
    glued = _study([("asm", p)], [{"type": "fixed", "body": "asm", "faces": [_plane(fg, 2, 0)]}],
                   [{"type": "force", "body": "asm", "faces": [_plane(fg, 2, 80)], "vector_n": [100, 0, 0]}], size=4.0)
    r_glued = analysis.run("fea", glued)
    assert r_glued["status"] == "ok", r_glued["messages"]
    assert r_split["data"]["steps"][0]["u_max_mm"] == pytest.approx(r_glued["data"]["steps"][0]["u_max_mm"], rel=0.03)


def test_survey_small_features_and_loaded_face_blocked(tmp_path):
    """带孔板远端两个 R0.5 竖棱圆角：列为小特征；其中一个圆角上加了力 → 这一条挡住，勾了也不写进算例"""
    _need_fea()
    p = _plate(tmp_path, "pl", corner_fillets=True)
    f = _faces(p)
    fil = [x["id"] for x in f if x["kind"] == "cylinder" and x.get("radius_mm", 9) < 1]
    st = _study([("b", p)], [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}],
                [{"type": "force", "body": "b", "faces": [fil[0]], "vector_n": [10, 0, 0]}], size=1.5)
    sv = S.survey(st)
    small = {x["detail"]["face"]: x for x in sv["items"] if x["kind"] == "small_feature"}
    assert sorted(small) == sorted(fil) and all(x["detail"]["radius_mm"] == pytest.approx(0.5, abs=1e-3) for x in small.values())
    assert small[fil[0]]["blocked"] and not small[fil[1]]["blocked"]
    new, refused = S.apply(st, sv, {small[fil[0]]["id"]: True, small[fil[1]]["id"]: True})
    assert len(refused) == 1 and "载荷" in refused[0]
    assert new["geometry_prep"]["defeature"] == [{"body": "b", "faces": [fil[1]]}]


def test_survey_tube_member_thin_wall_symmetry(tmp_path):
    """方管：列出直杆（方管截面 20×20×2）、等厚薄壁（2 mm）、三个对称面和三种四分之一切法；
    有模态步时对称切割挡住；对称切割只能勾一条；拆装配没勾时依赖它的条目不写"""
    _need_fea()
    p = _write(tmp_path / "t.step", lambda o: _tube(o, (0, 0, 0, 400, 20, 20), (-1, 2, 2, 402, 16, 16)))
    st = _study([("b", p)], [], [], size=4.0)
    sv = S.survey(st)
    by = {}
    for x in sv["items"]:
        by.setdefault(x["kind"], []).append(x)
    sec = by["member"][0]["detail"]["section"]
    assert sec["shape"] == "box" and sec["width_mm"] == pytest.approx(20) and sec["wall_mm"] == pytest.approx(2)
    assert by["thin_wall"][0]["detail"]["thickness_mm"] == pytest.approx(2.0, rel=1e-6)
    assert len(by["symmetry"]) == 6 and not any(x["blocked"] for x in by["symmetry"])
    planes = sorted(tuple(x["detail"]["plane"]["normal"]) for x in by["symmetry"] if "plane" in x["detail"])
    assert planes == [(0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)]
    _, refused = S.apply(st, sv, {by["symmetry"][0]["id"]: True, by["symmetry"][1]["id"]: True})
    assert len(refused) == 2 and all("只能选一条" in m for m in refused)
    _, refused = S.apply(st, sv, {"G99": True})
    assert refused == ["G99：体检单里没有这一条"]
    modal = S.survey(_study([("b", p)], [], [], size=4.0, steps=[{"id": "m", "type": "modal"}]))
    assert all(x["blocked"] for x in modal["items"] if x["kind"] == "symmetry")


def test_apply_refuses_item_whose_split_is_not_chosen(tmp_path):
    """候选连接在拆开后的零件上：拆装配那条没勾 → 连接不写，说明要先采纳哪一条"""
    _need_fea()
    p = _assembly(tmp_path)
    st = _study([("asm", p)], [], [], size=4.0)
    sv = S.survey(st)
    c = next(x for x in sv["items"] if x["kind"] == "contact")
    new, refused = S.apply(st, sv, {c["id"]: "contact"})
    assert not new.get("connections") and refused and "要先采纳" in refused[0]


def test_merge_faces_keeps_area_free_refs_and_refuses_pressure(tmp_path):
    """合并碎面：固定面连带端头那条窄面一起选上 → 两面并成一面照用（固定与面积无关，报告写明）；
    顶面上加压力、顶面并进窄条后变大 0.75 %（超过 0.1 %）→ 不合并（压力的合力跟面积走）"""
    _need_fea()
    p = _write(tmp_path / "strip.step", lambda o: o.fragment([(3, o.addBox(0, 0, 0, 50, 20, 10))], [(3, o.addBox(0, 20, 0, 50, 0.15, 10))]))
    f = _faces(p)                                    # 窄条宽 0.15 mm（< 单元尺寸 2 mm 的 1/10）：顶面并进去面积变大 0.75 %
    x0 = [x["id"] for x in f if x["kind"] == "plane" and abs(x["center"][0]) < 1e-6]
    end = [x["id"] for x in f if x["kind"] == "plane" and abs(x["center"][0] - 50) < 1e-6 and x["area_mm2"] > 1]
    st = _study([("b", p)], [{"type": "fixed", "body": "b", "faces": x0}],
                [{"type": "force", "body": "b", "faces": end, "vector_n": [0, 0, -100]}], size=2.0)
    st["geometry_prep"] = {"merge_faces": ["b"]}
    new, notes, _removed = geomprep.heal(st, tmp_path / "h")
    assert len(x0) == 2 and len(new["supports"][0]["faces"]) == 1
    assert any("与面积无关" in n for n in notes), notes
    top = [x["id"] for x in f if x["kind"] == "plane" and abs(x["center"][2] - 10) < 1e-6 and x["area_mm2"] > 1]
    st["loads"] = [{"type": "pressure", "body": "b", "faces": top, "value_mpa": 1.0}]
    with pytest.raises(geomprep.PrepError, match="合并碎面后面积"):
        geomprep.heal(st, tmp_path / "h2")
