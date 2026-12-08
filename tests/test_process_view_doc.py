"""按工序显示的数据（ADR-0164 第 13.2.2 节 B1c-4b）：机壳每次装夹显示什么，全部取自工序数据、零件要求和工序表，不编。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from freecad_addon.core import process_view_doc as D

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"


@pytest.fixture(scope="module")
def hsg():
    plan, reqs, rows, notes = D.load_bundle(EX / "process" / "wqls_hsg_plan.json")
    assert notes == []
    return plan, reqs, rows


def _all(hsg):
    plan, reqs, rows = hsg
    return {(s["op"], s["setup"]): D.display(plan, reqs, s["op"], s["setup"], rows) for s in D.setups(plan)}


def test_every_setup_listed_and_matches_sheet(hsg):
    plan, _, rows = hsg
    got = [(s["op"], s["setup"]) for s in D.setups(plan)]
    assert got == [(r["op"], r["setup"]) for r in rows if r.get("setup")]
    assert len(got) == 11


def test_every_referenced_feature_has_geometry(hsg):
    for key, d in _all(hsg).items():
        assert all(m["selectors"] for m in d["marks"]), key
        assert not [g for g in d["gaps"] if "几何条件" in g], key


def test_roles_follow_plan(hsg):
    plan, _, _ = hsg
    disp = _all(hsg)
    for op in plan["operations"]:
        for s in op.get("setups", []):
            d = disp[(op["seq"], s["id"])]
            for loc in s["locating"]:
                want = "rough" if loc.get("surface_state") == "as_cast" else D.METHOD_ROLE[loc["method"]]
                got = {m["role"] for m in d["marks"] if m["tag"] == loc["id"]}
                assert got == {want}, (op["seq"], loc["id"])
            made = {p["feature"] for st in s.get("steps", []) for p in st.get("produces", [])}
            assert {m["ref"] for m in d["marks"] if m["role"] == "made"} == made
            clamp = {r for c in s.get("clamping", []) for r in c.get("at", [])}
            assert {m["ref"] for m in d["marks"] if m["role"] == "clamp"} == clamp


def test_rough_datums_agree_with_sheet(hsg):
    _, _, rows = hsg
    disp = _all(hsg)
    for r in rows:
        if not r.get("setup"):
            continue
        want = {f for x in r["locating"] if x["rough"] for f in x["features"]}
        got = {m["ref"] for m in disp[(r["op"], r["setup"])]["marks"] if m["role"] == "rough"}
        assert got == want, r["op"]
    assert {m["ref"] for m in disp[(1010, "S1")]["marks"] if m["role"] == "rough"} == {"p:b40", "p:b32", "u:arm_top"}
    assert {m["ref"] for m in disp[(1050, "S1")]["marks"] if m["role"] == "rough"} == {"u:arm_top"}   # 粗基准又用了一次


def test_aux_supports_and_probes_are_plan_coordinates(hsg):
    plan, _, _ = hsg
    disp = _all(hsg)
    s1020 = next(s for o in plan["operations"] if o["seq"] == 1020 for s in o["setups"])
    want = [p for a in s1020["aux_supports"] for p in a["points_mm"]]
    aux = [p for p in disp[(1020, "S1")]["points"] if p["role"] == "aux"]
    assert [p["xyz"] for p in aux] == want and [p["tag"] for p in aux] == ["S1", "S2", "S3", "S4"]
    d = disp[(3070, "S1")]
    assert [p["xyz"] for p in d["points"] if p["role"] == "probe"] == [[0, 0, 30], [0, 0, 190]]
    assert d["axes"] == [{"role": "probe_axis", "tag": "L4", "through": [[0, 0, 30], [0, 0, 190]], "directions": ["y"],
                          "from": "测点"}]
    a = disp[(3060, "S1")]["axes"]        # 找正没有测点：画针杆孔轴线（零件要求里的几何）
    assert len(a) == 1 and a[0]["from"].startswith("p:needle_lo")
    (x0, y0, _), (x1, y1, _) = a[0]["through"]
    assert (x0, y0) == (x1, y1) == (0.0, 0.0)
    assert sum(len(x["points"]) for x in disp.values()) == 6


def test_gaps_are_reported_not_guessed(hsg):
    disp = _all(hsg)
    noat = sorted(k for k, d in disp.items() if any("没写夹在哪里" in g for g in d["gaps"]))
    assert noat == [(2020, "S1"), (2050, "S1"), (2050, "S2")]
    assert all(any(g.startswith("夹紧方向") for g in d["gaps"]) for d in disp.values())
    ov = disp[(1010, "S1")]["overlaps"]
    assert len(ov) == 2 and all("夹紧部位" in x and "粗基准" in x for x in ov)


def test_header_from_sheet_row(hsg):
    disp = _all(hsg)
    h = disp[(1020, "S1")]["header"]
    assert h[0] == "工序 1020 · 装夹 S1 · 上件 · 镗轴承孔 Bearing-bore boring"
    assert h[1].startswith("设备：卧式加工中心 HMC-01；夹具：专用夹具 FX-HSG-U-20")
    assert "辅助支承：4 点" in h
    assert any(x.startswith("工序尺寸：带公差 9 条，没写公差 2 条") for x in h)
    h = disp[(1010, "S1")]["header"]
    assert any("（粗基准）" in x for x in h if x.startswith("定位："))
    h = disp[(3070, "S1")]["header"]
    req = next(x for x in h if x.startswith("做出的要求："))
    assert "判不了（定位误差下限占 23%） C1" in req and "判不了（定位误差下限占 16%） C2" in req


def _mini():
    f = lambda c: {"surface": "plane", "center": c, "area_mm2": 1.0, "normal": [0, 0, 1], "point": c}
    plan = {"workpieces": [{"id": "a"}], "aux_features": [{"id": "x", "workpiece": "a", "faces": [f([0, 0, 0]), f([1, 0, 0])]}],
            "operations": [{"seq": 10, "workpiece": "a", "name": "铣", "setups": [{
                "id": "S1",
                "locating": [{"id": "L1", "method": "plane", "features": ["a:x#2"], "surface_state": "machined"},
                             {"id": "L2", "method": "magnet", "features": ["a:x#1"]}],
                "clamping": [{"method": "压板", "at": ["a:nope"]}],
                "steps": [{"id": "W1", "produces": [{"feature": "a:x", "state": "finish"}]}]}]}]}
    return plan, {"a": {"features": []}}


def test_selection_priority_and_missing_geometry():
    plan, reqs = _mini()
    d = D.display(plan, reqs, 10, "S1")
    loc = next(m for m in d["marks"] if m["tag"] == "L1")
    assert loc["selectors"] == [plan["aux_features"][0]["faces"][1]]          # #2 只取第二个面
    assert any("magnet" in g for g in d["gaps"])                              # 不认识的定位方式不显示、要报
    assert any("a:nope" in g and "几何条件" in g for g in d["gaps"])
    assert d["overlaps"] == ["a:x（这一步做出的面）与 a:x#2（定位平面）有同一个面，按后者显示"]
    assert d["header"][1] == "工序表里没有这一行"
    with pytest.raises(KeyError):
        D.display(plan, reqs, 10, "S9")


def test_load_bundle_flags_changed_requirements(tmp_path):
    for sub in ("process", "partreq"):
        (tmp_path / "examples" / sub).mkdir(parents=True)
    shutil.copy(EX / "process" / "wqls_hsg_plan.json", tmp_path / "examples" / "process")
    for k in "ulp":
        shutil.copy(EX / "partreq" / f"wqls_hsg_{k}.json", tmp_path / "examples" / "partreq")
    p = tmp_path / "examples" / "partreq" / "wqls_hsg_l.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["features"][0]["name"] += "（改）"
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    _, reqs, rows, notes = D.load_bundle(tmp_path / "examples" / "process" / "wqls_hsg_plan.json")
    assert set(reqs) == {"u", "l", "p"} and rows == []                         # 没拷工序表：不读
    assert len(notes) == 1 and notes[0].startswith("l：")
    (tmp_path / "examples" / "partreq" / "wqls_hsg_u.json").unlink()
    notes = D.load_bundle(tmp_path / "examples" / "process" / "wqls_hsg_plan.json")[3]
    assert any(n.startswith("u：找不到零件要求") for n in notes)
