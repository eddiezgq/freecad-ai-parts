"""M1（ADR-0164 第 14 节）：真实零件上拼组合夹具、工艺可行性五项。不读 STEP、不用 FreeCAD（零件几何是 extract_part.py 存下的 json）。"""

import json
from pathlib import Path

import pytest

from engine.fixture import realpart as R
from engine.result import FAIL, PASS, UNKNOWN, WARN
from engine.workholding.faces import Face
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parents[1]
JOB = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10.json"
REC = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10_result.json"


def rect(L=100.0, W=60.0, hole=None):
    """z = 0 上朝下的矩形面（法向 −z），可带一个矩形内孔"""
    holes = [hole] if hole else []
    return Face.make("R", (0, 0, 0), (0, 0, -1), [(0, 0, 0), (L, 0, 0), (L, W, 0), (0, W, 0)], holes)


def tri_area(p):
    (x1, y1, _), (x2, y2, _), (x3, y3, _) = p
    return abs((x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)) / 2


def test_three_points_span_the_face_inside_margin():
    """离边 5 mm 的可用区是 90 × 50，最大三角形 = 一半 = 2250（网格取点，允许 2% 的网格误差）"""
    f = rect()
    p = R.pick(f, 3, 5.0)
    assert all(5.0 - 1e-6 <= q[0] <= 95.0 + 1e-6 and 5.0 - 1e-6 <= q[1] <= 55.0 + 1e-6 for q in p)
    assert tri_area(p) >= 0.98 * 2250


def test_points_avoid_holes_and_small_faces_give_none():
    f = rect(hole=[(30, 10, 0), (70, 10, 0), (70, 50, 0), (30, 50, 0)])
    for q in R.pick(f, 3, 5.0):
        assert not (25 < q[0] < 75 and 5 < q[1] < 55)            # 离内孔也不小于 5
    assert R.pick(rect(8, 8), 1, 5.0) is None                     # 8 × 8 的面放不下离边 5 的点


def test_two_points_spread_along_given_direction_at_same_height():
    f = Face.make("S", (0, 0, 0), (0, -1, 0), [(0, 0, 0), (200, 0, 0), (200, 0, 50), (0, 0, 50)])
    a, b = R.pick(f, 2, 5.0, along=(1, 0, 0))
    assert abs(a[2] - b[2]) < 1e-6 and abs(a[0] - b[0]) >= 0.98 * 190


def test_one_point_is_farthest_from_edges():
    (q,) = R.pick(rect(100, 60), 1, 5.0)
    assert q[1] == pytest.approx(30, abs=1.0)


@pytest.mark.parametrize("n,areas,want", [(4, [1, 1], [2, 2]), (4, [3, 1], [3, 1]), (1, [1, 1], [1, 0]), (3, [5, 1, 1], [1, 1, 1])])
def test_clamp_points_split_by_area(n, areas, want):
    assert R._split(n, areas) == want


@pytest.fixture(scope="module")
def housing():
    return J.run(JOB)


def test_record_matches_rebuild(housing):
    assert json.loads(REC.read_text(encoding="utf-8")) == json.loads(json.dumps(housing, ensure_ascii=False)), "重跑 run_job.py"


def test_housing_op10_datums_and_points(housing):
    r = housing["runs"]["test"]
    assert r["datums"] == [["L1", "F276"], ["L2", "F277"], ["L3", "F41"]]      # 顶面铸面、前侧面、左端面
    pts = dict(r["points"])
    assert len(pts) == 6 and all(p[2] == 0.0 for k, p in pts.items() if k.startswith("L1"))
    assert pts["L2.1"][2] == pts["L2.2"][2] and pts["L2.1"][1] == pts["L2.2"][1] == -62.0
    assert r["machined"] == sorted(r["machined"]) and "F278" in r["machined"]   # 底面 A


@pytest.fixture(scope="module")
def housing_test_no_adopt():
    return J.run(JOB, adopt=False, only="test", use_conditions=False)["runs"]["test"]


def test_housing_op10_assembles_on_real_plate_but_cannot_clamp(housing_test_no_adopt):
    """问渠写“压板压在底边法兰上”：工件倒放后法兰上面朝下，从上往下压不到。ADR-0215 起按规则找夹紧点：先改压朝上的面
    （F80、F73 只有 275 mm²，放不下两个压紧点），测试库没有能侧压的件，退到只拼定位——夹得住不通过，写明每一步卡在哪里。
    ADR-0218 S6 起默认采用补件决策、S7 起默认用工况数据；这里两样都关掉，断言原库自己的结果照旧"""
    r = housing_test_no_adopt
    assert r["assembly"]["status"] == "ok" and "norelem" in r["assembly"]["plate"]
    it = r["items"]
    assert it["装得上"]["status"] == PASS
    # 压紧没拼：库里的压紧件够不够判不了（不能因为没拼就说够）
    assert it["库里的件够不够拼"]["status"] == UNKNOWN
    assert any(s == PASS and "拼得出来" in m for s, m in it["库里的件够不够拼"]["findings"])
    hold = it["夹得住"]["findings"]
    assert [s for s, m in hold if "F108" in m and "不朝上" in m] == [FAIL]        # 按规则改了也没拼上夹紧：写的部位用不了照旧不通过
    assert any(s == WARN and "F80" in m and "F73" in m and "按规则改压" in m for s, m in hold)
    assert any(s == FAIL and "按规则找的夹紧点都拼不出" in m and "压紧 F80" in m for s, m in hold)   # 反例：找不到就逐点说清
    assert any(s == FAIL and "没有压紧件" in m for s, m in hold)
    assert it["刀够得着不碰"]["status"] == UNKNOWN
    assert any(s == PASS and "3 个禁区" in m for s, m in it["刀够得着不碰"]["findings"])
    assert r["verdict"] == FAIL


def test_real_library_assembles_with_adjustable_stops(housing):
    """M1b 第 2 批（ADR-0207）＋ ADR-0210：公开库只有真实件（底板、支承钉 02040、可调挡块 03083）。
    第 2 批时侧面点随便取（离零件底面 53.9 mm），压在底板上的挡块顶丝孔最高 50 mm，够不到；
    面向成组夹具的设计把侧面点取在元件顶得到的高度上（支承钉让零件底面离底板 10 mm，侧面点离零件底面 22 mm，
    正好是 M12 挡块离底板 32 mm 的顶丝孔），并与底面点同在孔距 50 的网格上——只用真实件拼得出。
    ADR-0215 起再按规则侧压：库里没有往下压的件，三个可调挡块从对面把零件推向定位挡块，共 10 件，换大一号底板"""
    r = housing["runs"]["real"]
    lib = r["items"]["库里的件够不够拼"]["findings"]
    assert not any("底面支承" in m or "侧面挡块" in m for _, m in lib)
    a = r["assembly"]
    assert a["status"] == "ok" and not a.get("stuck")
    bom = {k.rsplit(".", 1)[1]: n for k, n in a["bom"].items()}
    assert bom == {"01126-21240080": 1, "02040-110": 3, "03083-12050": 6}
    pts = dict(r["points"])
    assert all(abs(pts[k][2] + 22.0) < 1e-6 for k in ("L2.1", "L2.2", "L3.1"))
    assert any("离零件底面 22 mm" in m for _, m in r["items"]["面向成组夹具的设计"]["findings"])


@pytest.fixture(scope="module")
def housing_real_no_conditions():
    return J.run(JOB, only="real", use_conditions=False)["runs"]["real"]


def test_real_library_side_clamps_face_the_locators(housing_real_no_conditions):
    """ADR-0215：侧压点 C2.1、C2.2、C3.1 正对定位点 L2.1、L2.2、L3.1（沿推力方向在零件另一侧），同一高度、同一孔排线上；
    夹得住不再不通过（夹紧力元件没给，F3 判不了），报告里写明是对工艺的修改建议。
    ADR-0218 S7 起默认用工况数据算出结论；这里关掉工况数据，断言没有数据时照旧判不了"""
    r = housing_real_no_conditions
    cols = {c["target"]: c for c in r["assembly"]["columns"]}
    for c_, l_, k in (("C2.1", "L2.1", 0), ("C2.2", "L2.2", 0), ("C3.1", "L3.1", 1)):
        assert cols[c_]["press"] is not None and cols[c_].get("contact") is None
        assert cols[c_]["press"][k] == pytest.approx(cols[l_]["contact"][k])
        assert cols[c_]["press"][2] == pytest.approx(cols[l_]["contact"][2])
    hold = r["items"]["夹得住"]
    assert hold["status"] == UNKNOWN
    assert [s for s, m in hold["findings"] if "F108" in m and "不朝上" in m] == [WARN]   # 拼上了夹紧：写的部位用不了降为提醒
    assert any(s == WARN and "按规则改侧压" in m and "修改建议" in m for s, m in hold["findings"])
    assert any("推向对面挡块" in t for t in r["assembly"]["steps"])
    assert r["verdict"] == UNKNOWN


def test_side_clamp_force_points_into_part():
    """侧压柱的力方向水平、指向零件（F3 用它，不再一律按往下压）；推力方向与对应定位点的法向相反"""
    _, geom, setup, feats, rj = J.load(JOB)
    plates, comps = J.real_library()
    res = R.run(geom, setup, feats, rj, plates, {k: J.REAL_STOCK for k in comps}, comps)
    cols = {c.target: c for c in res.assembly.columns}
    normal = {n: d for n, _, d in res.assembly.contacts}
    for c_, l_ in (("C2.1", "L2.1"), ("C2.2", "L2.2"), ("C3.1", "L3.1")):
        d = cols[c_].press_dir
        assert d[2] == 0 and sum(abs(v) for v in d) == pytest.approx(1.0)
        assert tuple(-v for v in d) == pytest.approx(normal[l_])


def test_side_clamps_report_why_when_opposite_face_is_machined():
    """反例：定位面对面只有要加工的面 → 找不到侧压点，写明哪个基准面的对面不行"""
    F = R.Face.make
    bottom = F("B", (50, 25, 0), (0, 0, -1), [(0, 0, 0), (100, 0, 0), (100, 50, 0), (0, 50, 0)])
    front = F("S2", (50, 0, 20), (0, -1, 0), [(0, 0, 0), (100, 0, 0), (100, 0, 40), (0, 0, 40)])
    right = F("S3", (100, 25, 20), (1, 0, 0), [(100, 0, 0), (100, 50, 0), (100, 50, 40), (100, 0, 40)])
    back = F("S2o", (50, 50, 20), (0, 1, 0), [(0, 50, 0), (100, 50, 0), (100, 50, 40), (0, 50, 40)], machined=True)
    left = F("S3o", (0, 25, 20), (-1, 0, 0), [(0, 0, 0), (0, 50, 0), (0, 50, 40), (0, 0, 40)])
    pts = [R.P.CandPoint("L2.1", "S2", (20.0, 0.0, 20.0)), R.P.CandPoint("L2.2", "S2", (80.0, 0.0, 20.0)),
           R.P.CandPoint("L3.1", "S3", (100.0, 25.0, 20.0))]
    ext = ((0.0, 0.0, 0.0), (100.0, 50.0, 40.0))
    got, why = R._side_clamps([bottom, front, right], pts, [bottom, front, right, back, left], ext, 3.0)
    assert got == [] and "S2 的对面" in why
    got, why = R._side_clamps([bottom, front, right], pts, [bottom, front, right, R.replace(back, machined=False), left],
                              ext, 3.0, pitch=10.0, heights=[(20.0, 20.0)])
    assert why == "" and [p.name for p in got] == ["C2.1", "C2.2", "C3.1"]
    assert [p.point for p in got] == [(20.0, 50.0, 20.0), (80.0, 50.0, 20.0), (0.0, 25.0, 20.0)]
    assert [p.normal for p in got] == [(0.0, -1.0, 0.0), (0.0, -1.0, 0.0), (1.0, 0.0, 0.0)]


def test_adjustable_stops_push_along_hole_rows(housing):
    """真实支承钉 + 真实可调挡块（另有带螺纹顶面的测试支承块可叠高）：第 2 批时前侧面两点相距 468.8 mm、
    不是孔距 50 的整数倍，顶丝只能沿孔排中心线顶，凑不到同一排孔线上，拼不出；
    ADR-0210 起两点相距是孔距的整数倍，与底面点同网格，拼得出；用不着叠高"""
    r = housing["runs"]["adjstop"]
    a = r["assembly"]
    assert a["status"] == "ok" and not a.get("stuck")
    pts = dict(r["points"])
    assert (pts["L2.2"][0] - pts["L2.1"][0]) % 50.0 == 0
    assert all(".norelem-" in k for k in a["bom"])                  # 全是真实件，测试支承块、压板没用上


def test_real_feet_assemble_with_points_on_the_grid(housing):
    """M1b 第 1 批时，支承钉只能拧在孔上、点却随便取，拼不出（ADR-0205 实现记录）。ADR-0210 起定位点按孔距模数取：
    底面三点、侧面点在同一张孔距网格上，底面点对上孔时侧面点也对上——真实支承钉 + 测试挡块拼得出"""
    r = housing["runs"]["feet"]
    assert r["assembly"]["status"] == "ok"
    dfm = r["items"]["面向成组夹具的设计"]
    assert dfm["status"] == PASS and any("同一张网格" in m for _, m in dfm["findings"])


def test_points_sit_on_one_pitch_grid(housing):
    """底面三点、前侧面两点、左端面一点：顺着底板方向的坐标都落在同一张孔距 50 的网格上（同一个偏置）"""
    pts = dict(housing["runs"]["test"]["points"])
    def mod(v):
        return round(v % 50.0, 3) % 50.0
    xs = {mod(p[0]) for k, p in pts.items() if k.startswith(("L1", "L2"))}
    ys = {mod(p[1]) for k, p in pts.items() if k.startswith(("L1", "L3"))}
    assert len(xs) == 1 and len(ys) == 1
    assert pts["L2.2"][0] - pts["L2.1"][0] != 0 and (pts["L2.2"][0] - pts["L2.1"][0]) % 50.0 == 0


def test_library_without_stops_names_them_and_does_not_search():
    """库里没有任何挡块、定位板时：“库里的件够不够拼”不通过并点名侧面挡块，不去搜（不报“没有可用的底板”这种兜底话）"""
    _, geom, setup, feats, rj = J.load(JOB)
    plates, comps = J.real_library()
    comps = {k: c for k, c in comps.items() if c["params"]["element_kind"]["value"] not in ("stop", "locating_plate")}
    res = R.run(geom, setup, feats, rj, plates, {k: 4 for k in comps}, comps)
    lib = res.items["库里的件够不够拼"].findings
    assert any(f.status == FAIL and "侧面挡块" in f.message for f in lib) and res.assembly is None
    assert not any("底板" in f.message for f in lib)


def test_library_without_supports_names_them():
    """库里没有任何支承、支承钉时，“库里的件够不够拼”不通过并点名底面支承（M1b 前公开库测的就是这条）"""
    _, geom, setup, feats, rj = J.load(JOB)
    plates, comps = J.real_library()
    comps = {k: c for k, c in comps.items() if c["params"]["element_kind"]["value"] != "rest_pad"}
    res = R.run(geom, setup, feats, rj, plates, {k: 4 for k in comps}, comps)
    lib = res.items["库里的件够不够拼"].findings
    assert any(f.status == FAIL and "底面支承" in f.message for f in lib) and res.assembly is None


def test_wrong_kind_in_job_library_is_an_error(tmp_path):
    job = json.loads(JOB.read_text(encoding="utf-8"))
    job["libraries"] = {"x": {"text": "x", "stock": "examples/fixtures/stock.json", "test_kinds": ["stopp"]}}
    p = ROOT / "examples" / "fixtures" / "m1" / "_tmp_bad_job.json"
    p.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    try:
        with pytest.raises(ValueError, match="stopp"):
            J.run(p)
    finally:
        p.unlink()


def test_f2_checks_actual_contacts_after_sliding():
    """搜索会在挪动范围里挪点：F2 要查拼好后的实际接触点；挪动范围也不许把点挪出离边余量"""
    _, geom, setup, feats, rj = J.load(JOB)
    _, stock, comps, _ = J.D.load_stock(ROOT / "examples" / "fixtures" / "stock.json")
    plates, _ = J.real_library()
    res = R.run(geom, setup, feats, rj, plates, stock, comps)
    f2 = res.checks["F2"].findings
    assert len(f2) == 6 and all(f.status == PASS for f in f2)
    rot, tx, ty, tz = res.assembly.pose
    planned = dict(res.points)
    moved = [n for n, q, _ in res.assembly.contacts
             if max(abs(a - b) for a, b in zip((*R.A._rot(q[0] - tx, q[1] - ty, -rot), q[2] - tz), planned[n], strict=True)) > 1e-6]
    assert moved                       # 确实挪过（不然这条测试测不到东西）


def test_keepout_covers_machined_face_plus_tool_radius(housing):
    """底面 A 转完在最上面（z = 62），禁区外扩面铣刀半径 50"""
    ko = housing["runs"]["test"]["keepout"]
    big = max(ko, key=lambda b: (b[1][0] - b[0][0]) * (b[1][1] - b[0][1]))
    assert big[0][2] == pytest.approx(62.0) and big[0][0] == pytest.approx(-50.0)


def test_missing_margin_is_unknown_not_pass():
    _, geom, setup, feats, rj = J.load(JOB)
    rj.edge_margin_mm = None
    _, stock, comps, _ = J.D.load_stock(ROOT / "examples" / "fixtures" / "stock.json")
    plates, _ = J.real_library()
    res = R.run(geom, setup, feats, rj, plates, stock, comps)
    assert res.assembly is None and res.items["装得上"].status == UNKNOWN and R.verdict(res) in (UNKNOWN, FAIL)


def test_pins_go_to_pin_path_and_missing_plate_data_is_unknown():
    """S9 起一面两销走销定位分支（原来这里断言“留给 M1b”、不拼）：用下件工序 10 的作业设置跑上件工序 20，
    认出主基准与两销；作业里没给定位板设计数，装得上必须是判不了，不能判通过"""
    _, geom, _, feats, rj = J.load(JOB)
    plan = json.loads((ROOT / "examples" / "process" / "wqls_hsg_plan.json").read_text(encoding="utf-8"))
    s20 = next(s for o in plan["operations"] if o["seq"] == 2020 for s in o["setups"])
    _, stock, comps, _ = J.D.load_stock(ROOT / "examples" / "fixtures" / "stock.json")
    plates, _ = J.real_library()
    res = R.run(geom, s20, feats, rj, plates, stock, comps)
    msgs = [f.message for f in res.items["装得上"].findings]
    assert any("一面两销" in m and "圆柱销" in m and "菱形销" in m for m in msgs)
    assert any("定位板" in m and "没给" in m for m in msgs)
    assert res.items["装得上"].status == UNKNOWN and R.verdict(res) in (UNKNOWN, FAIL)


def test_side_clamp_tip_still_hits_a_boss_next_to_the_contact():
    """侧压顶丝端头那一段（外包长方体多出的一层）：越过接触平面不超过这一层的外包（面本身，不论分成几块）不算碰，
    越过更多的（旁边的凸台）照样算碰"""
    from collections import Counter

    A = R.A
    tip = A.Box((0.0, -3.0, 27.0), (5.4, 3.0, 33.0))
    col = A.Column("C", (0, 0), 0, [], frozenset(), press=(0.0, 0.0, 30.0), press_dir=(-1.0, 0.0, 0.0), tip=tip)
    wall = A.Box((-5.4, -50.0, 0.0), (5.4, 50.0, 60.0))          # 夹紧点所在的墙（含夹紧点）
    wall2 = A.Box((-5.4, 2.0, 0.0), (5.4, 50.0, 60.0))           # 同一面墙分出来的另一块外包（不含夹紧点，越过面也只有 5.4）
    boss = A.Box((1.0, 2.0, 20.0), (12.0, 20.0, 40.0))            # 紧挨着的凸台（不含夹紧点）
    assert not A._conflict(col, [], [wall], {}, Counter())
    assert not A._conflict(col, [], [wall, wall2], {}, Counter())
    assert A._conflict(col, [], [wall, boss], {}, Counter())
