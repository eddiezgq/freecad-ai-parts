"""相似零件找旧夹具（ADR-0164 第 11 节，第 7 步验收）：5 个测试零件各存一份记录，各做一个变体（箱体 A、B、C 与板 D 改一边
尺寸 5%，板 E 左右镜像；另加板 E 前后镜像），变体找旧夹具排第一的是原零件的记录，复用后重新校核通过。确定性、不用大模型。
不联网、不需要 FreeCAD。"""

from __future__ import annotations

import pytest

from engine.fixture import inventory as I
from engine.fixture import plan as P
from engine.fixture import similar as S
from engine.fixture.assemble import Box
from engine.workholding.faces import Face
from freecad_addon.core.fixture_plan_model import PlanModel
from tests.test_fixture_plan import COMPS, HUMAN, PLATES, SETTINGS, STOCK, part

T0 = "2026-12-03T20:00:00-05:00"


def scaled(pt: P.PartDef, axis: int, f: float) -> P.PartDef:
    def sv(v, k):
        return v * f if k == axis else v

    def sp(q):
        return tuple(sv(v, k) for k, v in enumerate(q))

    return P.PartDef(pt.name + "′", [Box(sp(b.lo), sp(b.hi)) for b in pt.boxes],
                     [Face.make(fc.id, sp(fc.origin), fc.normal, [sp(q) for q in fc.outline]) for fc in pt.faces],
                     pt.machined, pt.mass_kg)


def mirrored(pt: P.PartDef, axis: int) -> P.PartDef:
    """沿 x（axis 0，左右）或 y（axis 1，前后）镜像；面编号照旧（所以“left”到了另一边，外法向跟着反）"""
    L = max(b.hi[axis] for b in pt.boxes)

    def mv(q):
        return tuple(L - v if k == axis else v for k, v in enumerate(q))

    boxes = [Box(tuple(min(mv(b.lo)[k], mv(b.hi)[k]) for k in range(3)), tuple(max(mv(b.lo)[k], mv(b.hi)[k]) for k in range(3)))
             for b in pt.boxes]
    faces = [Face.make(fc.id, mv(fc.origin), tuple(-v if k == axis else v for k, v in enumerate(fc.normal)),
                       [mv(q) for q in reversed(fc.outline)]) for fc in pt.faces]
    return P.PartDef(pt.name + "（镜像）", boxes, faces, pt.machined, pt.mass_kg)


VARIANTS = {
    "box-a": lambda: scaled(part("box-a"), 0, 1.05),
    "box-b": lambda: scaled(part("box-b"), 0, 1.05),
    "box-c": lambda: scaled(part("box-c"), 1, 1.05),
    "plate-d": lambda: scaled(part("plate-d"), 2, 1.05),
    "plate-e": lambda: mirrored(part("plate-e"), 0),
}


@pytest.fixture(scope="module")
def records():
    out = {}
    for k, name in enumerate(HUMAN, 1):
        ev = P.evaluate(HUMAN[name], part(name), PLATES, STOCK, COMPS, SETTINGS)
        out[name] = I.build_record(f"FX-{k:04d}", part(name), HUMAN[name], SETTINGS, ev, COMPS, PLATES, "李工", T0)
    return out


@pytest.mark.parametrize("name", list(VARIANTS))
def test_variant_finds_its_own_old_fixture_first_and_it_passes_again(name, records):
    v = VARIANTS[name]()
    got = S.rank(v, list(records.values()))
    assert got[0].record_id == records[name]["id"], [(m.part_name, m.score) for m in got]
    ru = S.reuse(records[name], v, PLATES, STOCK, COMPS, SETTINGS)
    assert ru.usable and ru.kind in (S.KIND_SAME, S.KIND_MOVED), (ru.kind, ru.notes)
    assert ru.evaluation.passed and all(ru.evaluation.table()[k] == "pass" for k in ("结构", "F1", "F2", "F5"))
    assert set(ru.evaluation.assembly.bom) <= set(records[name]["bom"])       # 只用了旧那套元件


def test_front_back_mirror_needs_the_mirrored_mapping(records):
    v = mirrored(part("plate-e"), 1)                     # 台阶到了另一边：原样换过去点会落空
    assert S.rank(v, list(records.values()))[0].record_id == records["plate-e"]["id"]
    ru = S.reuse(records["plate-e"], v, PLATES, STOCK, COMPS, SETTINGS)
    assert ru.usable and ru.mirror[1] and ru.changed


def test_identical_part_reuses_unchanged(records):
    ru = S.reuse(records["box-c"], part("box-c"), PLATES, STOCK, COMPS, SETTINGS)
    assert ru.kind == S.KIND_SAME and not ru.changed


def test_mirror_and_scale_invariance_of_the_score():
    a = S.describe(part("plate-e"))
    assert S.distance(a, S.describe(mirrored(part("plate-e"), 0))) == pytest.approx(0)
    assert S.distance(a, S.describe(scaled(part("plate-e"), 0, 1.05))) > 0
    assert S.union_volume(part("plate-e").boxes) == pytest.approx(250 * 150 * 15 - 250 * 50 * 7.3)


def test_features_change_the_order():
    p = part("box-b")
    f1 = [{"type": "hole", "d": 8.5}, {"type": "hole", "d": 8.5}]
    f2 = [{"type": "pocket"}, {"type": "hole", "d": 8.5}]
    same = S.describe(p, f1)
    assert S.distance(same, S.describe(p, f1)) == 0 < S.distance(same, S.describe(p, f2))


def test_superseded_records_are_not_listed_and_mounted_ones_say_so(records):
    old = records["box-b"]
    ev = P.evaluate(HUMAN["box-b"], part("box-b"), PLATES, STOCK, COMPS, SETTINGS)
    new = I.new_version(old, "FX-0099", part=part("box-b"), cand=HUMAN["box-b"], settings=SETTINGS, ev=ev, comps=COMPS,
                        plates=PLATES, released_by="李工", time=T0)
    got = S.rank(part("box-b"), [*records.values(), new], mounted=["FX-0099"])
    ids = [m.record_id for m in got]
    assert "FX-0099" in ids and old["id"] not in ids and got[0].note == "在用"


def test_reuse_with_a_missing_face_is_refused(records):
    p = part("box-b")
    no_y = P.PartDef(p.name, p.boxes, [f for f in p.faces if abs(f.normal[1]) < 0.5], p.machined, p.mass_kg)
    ru = S.reuse(records["box-b"], no_y, PLATES, STOCK, COMPS, SETTINGS)     # 前、后面都没给：镜像也对不上
    assert ru.kind == S.KIND_NONE and not ru.usable and any("找不到" in n for n in ru.notes)


def test_short_stock_falls_back_to_other_elements_or_says_it_cannot(records):
    rec = records["box-b"]
    k = next(k for k in rec["bom"] if k in COMPS)
    less = {**STOCK, k: rec["bom"][k] - 1}
    ru = S.reuse(rec, scaled(part("box-b"), 0, 1.05), PLATES, less, COMPS, SETTINGS)
    assert "只用旧夹具那套元件拼不出" in " ".join(ru.notes)
    assert ru.kind in (S.KIND_CHANGED, S.KIND_MOVED, S.KIND_NONE)
    if ru.usable:
        assert ru.evaluation.assembly.bom.get(k, 0) <= less[k]


# ---------------------------------------------------------------- 工作台的数据层：接企业目录、存、装、拆、找旧夹具
def test_workbench_flow_with_the_enterprise_folder(tmp_path):
    from assist import fixture_design as D

    m = PlanModel.from_case(D.CASES / "box-b.json")
    with pytest.raises(ValueError, match="操作人"):
        m.attach(tmp_path)
    m.attach(tmp_path, "张工")
    before = dict(m.inventory_rows())
    m.set_candidates([HUMAN["box-b"]])
    with pytest.raises(ValueError, match="先校核"):
        m.save_record("李工")
    assert m.check().passed
    rid = m.save_record("李工", revision="A")
    assert m.records() == [(rid, "箱体 B", "已放行")]
    m.mount(rid, "王工")
    assert m.records()[0][2] == "在用" and dict(m.inventory_rows()) != before
    plate = m.store.record(rid)["assembly"]["plate"]
    assert all(p["id"] != plate for p in m.plates)            # 底板装出去了，拼装不能再用

    v = PlanModel.from_case(D.CASES / "box-b.json")
    v.part = scaled(v.part, 0, 1.05)
    v.attach(tmp_path)
    got = v.find_old()
    assert got[0].record_id == rid and got[0].note == "在用"
    ru = v.use_old(rid)                                       # 旧夹具还装着：它占着的件不算可用
    assert ru.kind in (S.KIND_CHANGED, S.KIND_MOVED, S.KIND_NONE)

    m.dismount(rid, "王工")
    assert dict(m.inventory_rows()) == before and m.records()[0][2] == "已拆"
    v.attach(tmp_path)
    ru = v.use_old(rid)
    assert ru.usable and v.candidate is ru.candidate and v.evaluation.passed
    rid2 = v.save_record("李工", revision="A")
    assert rid2 == "FX-0002"



# ---------------------------------------------------------------- 独立审查查出的情形
def test_missing_data_gives_cannot_tell_not_cannot_reuse(records):
    from dataclasses import replace

    ru = S.reuse(records["box-b"], part("box-b"), PLATES, STOCK, COMPS, replace(SETTINGS, clamp_margin_mm=None))
    assert ru.kind == S.KIND_UNKNOWN and ru.verdict == "unknown" and not ru.usable


def test_when_both_rounds_fail_the_reason_is_from_the_whole_stock_round(records):
    rec = records["box-b"]
    empty = {k: 0 for k in STOCK}
    ru = S.reuse(rec, part("box-b"), PLATES, empty, COMPS, SETTINGS)
    assert ru.kind == S.KIND_NONE and ru.stock == empty and ru.evaluation is not None


def test_a_changed_element_library_is_noted(records):
    import copy

    comps = copy.deepcopy(COMPS)
    k = next(k for k in records["box-c"]["bom"] if k in comps)
    comps[k]["params"]["height_mm"]["value"] += 0.0                 # 值不变、指纹不变
    assert not any("元件库改过" in n for n in S.reuse(records["box-c"], part("box-c"), PLATES, STOCK, comps, SETTINGS).notes)
    comps[k]["name"] = comps[k].get("name", "") + "（改过）"
    assert any("元件库改过" in n for n in S.reuse(records["box-c"], part("box-c"), PLATES, STOCK, comps, SETTINGS).notes)


def test_bad_hole_diameter_is_refused():
    with pytest.raises(ValueError, match="孔径"):
        S.describe(part("box-b"), [{"type": "hole", "d": 0}])


def test_using_an_old_fixture_twice_does_not_stack_candidates(tmp_path):
    from assist import fixture_design as D

    m = PlanModel.from_case(D.CASES / "box-c.json")
    m.attach(tmp_path, "张工")
    m.set_candidates([HUMAN["box-c"]])
    m.check()
    rid = m.save_record("李工")
    m.use_old(rid)
    m.use_old(rid)
    assert len(m.candidates) == 2
