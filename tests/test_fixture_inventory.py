"""组合夹具的库存台账与夹具记录（ADR-0164 第 11 节，第 7 步验收）：拆装一次后库存回到原数（含底板）；数不够装不上；
会变负、断了链、被改过的台账被拒；记录存了改不了，改要出新版本。不联网、不需要 FreeCAD；企业目录用临时目录。"""

from __future__ import annotations

import copy
import json

import pytest

from engine.fixture import inventory as I
from engine.fixture import plan as P
from kb.fixture_store import FixtureStore
from kb.validation import errors as schema_errors
from tests.test_fixture_plan import COMPS, HUMAN, PLATES, SETTINGS, STOCK, part

T0 = "2026-12-03T20:00:00-05:00"


def record(name="box-b", rid="FX-0001"):
    ev = P.evaluate(HUMAN[name], part(name), PLATES, STOCK, COMPS, SETTINGS)
    return I.build_record(rid, part(name), HUMAN[name], SETTINGS, ev, COMPS, PLATES, "李工", T0, revision="A")


def first_lines():
    items = {**STOCK, **{p["id"]: 1 for p in PLATES}}
    return [I.receive([], items, "张工", T0, "首次入库")]


# ---------------------------------------------------------------- 纯函数：台账
def test_mount_and_dismount_restore_every_count_including_the_plate():
    lines = first_lines()
    before = I.replay(lines)
    rec = record()
    m = I.mount(lines, rec, "王工", T0)
    lines.append(m)
    during = I.replay(lines)
    assert all(during.get(k, 0) == before[k] - n for k, n in rec["bom"].items())
    assert rec["assembly"]["plate"] in rec["bom"] and during.get(rec["assembly"]["plate"], 0) == 0
    assert I.state(lines, rec["id"]) == "mounted"
    lines += I.dismount(lines, rec, "王工", T0)
    assert I.replay(lines) == before and I.state(lines, rec["id"]) == "dismounted"
    assert all(not schema_errors("fixture-ledger.schema.json", r) for r in lines)


def test_not_enough_stock_cannot_mount_and_names_what_is_short():
    rec = record()
    short = {k: v for k, v in STOCK.items()}
    k = next(k for k in rec["bom"] if k in short)
    short[k] = rec["bom"][k] - 1
    lines = [I.receive([], {**{a: b for a, b in short.items() if b}, **{p["id"]: 1 for p in PLATES}}, "张工", T0)]
    with pytest.raises(I.InventoryError, match=f"{k} 缺 1 件"):
        I.mount(lines, rec, "王工", T0)


def test_a_mounted_record_cannot_be_mounted_again_and_unmounted_cannot_be_dismounted():
    lines = first_lines()
    rec = record()
    with pytest.raises(I.InventoryError, match="没装着"):
        I.dismount(lines, rec, "王工", T0)
    lines.append(I.mount(lines, rec, "王工", T0))
    with pytest.raises(I.InventoryError, match="已经装着"):
        I.mount(lines, rec, "王工", T0)


def test_damaged_parts_on_dismount_are_scrapped_in_a_second_line():
    lines = first_lines()
    before = I.replay(lines)
    rec = record()
    lines.append(I.mount(lines, rec, "王工", T0))
    k = next(k for k in rec["bom"] if k != rec["assembly"]["plate"])
    new = I.dismount(lines, rec, "王工", T0, damaged={k: 1})
    assert [r["kind"] for r in new] == ["dismount", "scrap"] and new[1]["items"] == {k: -1}
    lines += new
    assert I.replay(lines)[k] == before[k] - 1
    with pytest.raises(I.InventoryError, match="不在这套夹具里"):
        I.dismount(lines[:-2], rec, "王工", T0, damaged={"nope": 1})


def test_a_count_writes_the_difference_and_a_matching_count_writes_nothing():
    lines = first_lines()
    k = next(iter(STOCK))
    c = I.count(lines, {k: STOCK[k] - 1}, "赵工", T0)
    assert c["items"] == {k: -1} and c["counted"] == {k: STOCK[k] - 1}
    lines.append(c)
    assert I.replay(lines)[k] == STOCK[k] - 1
    with pytest.raises(I.InventoryError, match="一致"):
        I.count(lines, {k: STOCK[k] - 1}, "赵工", T0)


def test_scrap_more_than_in_stock_is_refused():
    lines = first_lines()
    k = next(iter(STOCK))
    with pytest.raises(I.InventoryError, match="不够报废"):
        I.scrap(lines, {k: STOCK[k] + 1}, "赵工", T0)


def test_negative_broken_or_edited_ledgers_are_rejected():
    lines = first_lines()
    rec = record()
    lines.append(I.mount(lines, rec, "王工", T0))
    k = next(k for k in rec["bom"] if k != rec["assembly"]["plate"])
    neg = I.seal({"format": I.LEDGER_FORMAT, "seq": 3, "time": T0, "operator": "王工", "kind": "scrap",
                  "items": {k: -999}}, lines[-1]["hash"])
    with pytest.raises(I.InventoryError, match="不能为负"):
        I.replay([*lines, neg])
    edited = copy.deepcopy(lines)
    edited[0]["items"][k] += 5                                  # 改了第一行的数
    with pytest.raises(I.InventoryError, match="被改过"):
        I.replay(edited)
    with pytest.raises(I.InventoryError, match="序号"):
        I.replay(lines[1:])                                     # 删掉第一行
    resealed = [I.seal({**lines[0], "items": {**lines[0]["items"], k: 99}}, None), lines[1]]
    with pytest.raises(I.InventoryError, match="接不上"):       # 改了重新封第一行，第二行接不上
        I.replay(resealed)


def test_operator_and_sign_are_required():
    with pytest.raises(I.InventoryError, match="操作人"):
        I.receive([], {"x": 1}, " ", T0)
    with pytest.raises(I.InventoryError, match="正整数"):
        I.receive([], {"x": 0}, "张工", T0)
    bad = I.seal({"format": I.LEDGER_FORMAT, "seq": 1, "time": T0, "operator": "张工", "kind": "receive", "items": {"x": -1}},
                 None)
    with pytest.raises(I.InventoryError, match="正负不对"):
        I.replay([bad])


# ---------------------------------------------------------------- 纯函数：记录
def test_only_a_passing_scheme_can_be_released():
    bad = P.edit(HUMAN["box-b"], {"A1": ("bottom", (1, 15, 0))})
    ev = P.evaluate(bad, part("box-b"), PLATES, STOCK, COMPS, SETTINGS)
    with pytest.raises(I.InventoryError, match="只有校核通过"):
        I.build_record("FX-0009", part("box-b"), bad, SETTINGS, ev, COMPS, PLATES, "李工", T0)


def test_record_is_schema_valid_frozen_and_carries_fingerprints():
    rec = record()
    assert not schema_errors("fixture-record.schema.json", rec)
    I.check_record(rec)
    assert rec["part"]["sha256"] == I.shape_sha(rec["part"]) and len(rec["components_sha256"]) == 64
    assert all(v["status"] == "pass" for k, v in rec["checks"].items() if k in ("结构", "F1", "F2", "F5"))
    assert rec["assembly"]["steps"] and "slide_mm" in rec["settings"]
    edited = copy.deepcopy(rec)
    edited["bom"][next(iter(edited["bom"]))] += 1
    with pytest.raises(I.InventoryError, match="被改过"):
        I.check_record(edited)
    with pytest.raises(I.InventoryError, match="被改过"):
        I.mount(first_lines(), edited, "王工", T0)


def test_new_version_points_to_the_old_one():
    old = record()
    ev = P.evaluate(HUMAN["box-b"], part("box-b"), PLATES, STOCK, COMPS, SETTINGS)
    new = I.new_version(old, "FX-0002", part=part("box-b"), cand=HUMAN["box-b"], settings=SETTINGS, ev=ev, comps=COMPS,
                        plates=PLATES, released_by="李工", time=T0)
    assert new["version"] == 2 and new["supersedes"] == "FX-0001" and not schema_errors("fixture-record.schema.json", new)


def test_part_and_candidate_round_trip():
    rec = record()
    p2, c2 = I.part_from(rec["part"]), I.candidate_from(rec["candidate"])
    ev = P.evaluate(c2, p2, PLATES, STOCK, COMPS, SETTINGS)
    assert ev.passed and I.assembly_dict(ev.assembly)["columns"] == rec["assembly"]["columns"]


# ---------------------------------------------------------------- 企业目录
def test_store_files_append_only_and_refuse_overwriting_a_record(tmp_path):
    st = FixtureStore(tmp_path)
    st.receive({**STOCK, **{p["id"]: 1 for p in PLATES}}, "张工")
    rec = record()
    st.save(rec)
    with pytest.raises(I.InventoryError, match="已经存在"):
        st.save(rec)
    before = st.stock()
    st.mount(rec["id"], "王工")
    assert st.state(rec["id"]) == "mounted" and st.stock() != before
    st.dismount(rec["id"], "王工")
    assert st.stock() == before and st.state(rec["id"]) == "dismounted"
    assert len(st.lines()) == 3 and st.next_id() == "FX-0002"
    p = st.records_dir / "FX-0001.json"                         # 有人在文件里改了记录
    d = json.loads(p.read_text(encoding="utf-8"))
    d["released_by"] = "别人"
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(I.InventoryError, match="被改过"):
        st.record("FX-0001")
    raw = st.ledger_path.read_text(encoding="utf-8").splitlines()   # 有人删了台账中间一行
    st.ledger_path.write_text("\n".join([raw[0], raw[2]]) + "\n", encoding="utf-8")
    with pytest.raises(I.InventoryError):
        st.stock()


def test_store_rejects_unsafe_record_ids_and_missing_supersedes(tmp_path):
    st = FixtureStore(tmp_path)
    with pytest.raises(I.InventoryError, match="记录号"):
        st.record("../x")
    rec = record()
    v2 = I.sealed({**rec, "id": "FX-0002", "version": 2, "supersedes": "FX-0001"})
    with pytest.raises(I.InventoryError, match="不存在"):
        st.save(v2)
