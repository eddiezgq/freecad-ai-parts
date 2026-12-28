"""ADR-0260 S5 剩下的四个卡点：按真实形状让出压紧面上方、自研压板压紧点对孔网、定位板给压紧件让位、3-2-1 接自研压板"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.fixture import assemble as A
from engine.fixture import realpart as R
from engine.fixture import realpins as RPN

ROOT = Path(__file__).resolve().parents[1]
AUTO = ROOT / "examples" / "fixtures" / "auto"


def _plane(i, z, xy, up=True):
    pts = [[x, y, z] for x, y in xy]
    return {"index": i, "surface": "plane", "normal": [0.0, 0.0, 1.0 if up else -1.0], "point": pts[0],
            "center": [sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts), z], "area_mm2": 1.0,
            "outline": pts}


def _step_geom():
    """台阶块：x 0–100 的底板高 10（顶面 F0），x 60–100 上再立一块到 50（顶面 F1）；外包两块，单元多出 5"""
    faces = [_plane(0, 10.0, [(0, 0), (60, 0), (60, 40), (0, 40)]),
             _plane(1, 50.0, [(60, 0), (100, 0), (100, 40), (60, 40)])]
    d = {"faces": faces, "edges": [], "bbox_mm": [[0, 0, 0], [100, 40, 50]], "step_sha256": "",
         "cover": {"cell_mm": 5.0, "pad_mm": 0.0, "boxes": [[[0, 0, 0], [100, 40, 15]], [[55, 0, 10], [100, 40, 55]]]}}
    return R.Geometry.from_dict(d, "台阶块")


def test_open_above_clips_only_where_no_face_rises():
    g = _step_geom()
    cut, why = R.open_above(g, lambda v: tuple(float(x) for x in v), g.boxes, 10.0)
    assert why is None
    # 底层外包（高到 15）在 x 0–60 截到 10；x 60–100 上面有 F1 高过 10，照旧到 15；上面那块不动
    low = [b for b in cut if b.lo[2] == 0.0]
    assert any(b.lo[0] == 0.0 and b.hi[0] == 60.0 and b.hi[2] == 10.0 for b in low)
    assert any(b.lo[0] == 60.0 and b.hi[0] == 100.0 and b.hi[2] == 15.0 for b in low)
    assert any(b.lo == (55.0, 0.0, 10.0) and b.hi == (100.0, 40.0, 55.0) for b in cut)


def test_open_above_reports_faces_without_extent():
    g = _step_geom()
    g.faces.append({"index": 2, "surface": "other", "center": [10, 10, 12], "area_mm2": 1.0})
    cut, why = R.open_above(g, lambda v: tuple(float(x) for x in v), g.boxes, 10.0)
    assert why is not None and "F2" in why and cut == list(g.boxes)


def test_cylinder_extent_uses_axis_span_of_its_edges():
    g = _step_geom()
    g.faces.append({"index": 2, "surface": "cylinder", "center": [20, 20, 5], "area_mm2": 10.0,
                    "axis_point": [0.0, 20.0, 4.0], "axis_dir": [1.0, 0.0, 0.0], "radius_mm": 3.0})
    g.edges.append({"faces": [0, 2], "kind": "smooth", "length_mm": 20.0, "mid": [30.0, 20.0, 7.0]})
    lo, hi = R.face_extent(g, 2)
    assert lo[0] == pytest.approx(20.0) and hi[0] == pytest.approx(40.0)
    assert hi[2] == pytest.approx(7.0) and lo[1] == pytest.approx(17.0)


def test_snap_normal_tail():
    assert R._snap((-0.0, 8.3e-17, 1.0)) == (0.0, 0.0, 1.0)
    assert R._snap((0.6, 0.8, 0.0)) == (0.6, 0.8, 0.0)


def test_plate_minus_notch_and_connectivity():
    rects = RPN._minus((0, 0), (100, 50), [((40, -5), (60, 20))])
    area = sum((r[1][0] - r[0][0]) * (r[1][1] - r[0][1]) for r in rects)
    assert area == pytest.approx(100 * 50 - 20 * 20)
    assert RPN._connected(rects)
    cut_through = RPN._minus((0, 0), (100, 50), [((40, -5), (60, 55))])
    assert not RPN._connected(cut_through)


def test_strap_arm_envelope_stops_at_the_nose():
    """自研压板压紧点在鼻端端面：压臂不再往前多算半个宽；压紧点离了中线时，压臂照鼻端中点算"""
    top = type("T", (), {})()
    top.elem = type("E", (), {"mount": (0.0, 0.0), "W": 40.0, "H": 30.0, "land": None})()
    top.origin, top.rot = (0.0, 0.0, 0.0), 0
    _, arm = A._clamp_envelope(top, (50.0, 0.0, 20.0), True)
    assert arm.hi[0] == pytest.approx(50.0) and arm.lo[1] == pytest.approx(-20.0)
    _, arm = A._clamp_envelope(top, (50.0, 8.0, 20.0), True, (50.0, 0.0))
    assert arm.hi[0] == pytest.approx(50.0) and arm.hi[1] == pytest.approx(20.0)
    _, old = A._clamp_envelope(top, (50.0, 0.0, 20.0))
    assert old.hi[0] == pytest.approx(70.0)


def test_strap_heel_can_start_further_back():
    from engine.fixture import family as F
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    plate = next(p for p in rp if p["id"].endswith("01126-21240060"))
    one = F.clamp_strap(14.0, 20.0, plate, rc)
    two = F.clamp_strap(14.0, 20.0, plate, rc, k_min=2)
    assert one.comp is not None and two.comp is not None
    b1 = -one.comp["ports"][0]["spec"]["positions_mm"][1][0]
    b2 = -two.comp["ports"][0]["spec"]["positions_mm"][1][0]
    assert b1 == pytest.approx(50.0) and b2 == pytest.approx(100.0)


@pytest.mark.parametrize("part", ["nist_ctc_03", "nist_ftc_06", "wq_takeuplever", "nist_ftc_08"])
def test_s5_cases_pressed_on_the_real_library(part):
    """记录（auto_plan 重跑后）：四个卡点在真件库装得上、压上、定位秩 6，定位板不碰压紧件"""
    r = json.loads((ROOT / "tests/fixtures/before_s24/auto" / f"{part}_auto.json").read_text(encoding="utf-8"))      # 这四件 S24 都换了方案（另有测试），这里核的是 S5 的搭法
    v = r["runs"]["real"]
    assert v["assembly"]["status"] == "ok"
    assert v["items"]["装得上"]["status"] in ("pass", "warn")
    assert v["system"]["locating"]["status"] == "pass" and v["system"]["locating"]["rank"] == 6
    assert sum(1 for x in v["system"]["rows"] if x["role"] == "clamp") >= 2
    msgs = [m for _, m in v["items"]["夹得住"]["findings"]]
    assert not any("碰压紧" in m for m in msgs)
    # ADR-0260 S2a 起 F3 按示意切削载荷算（Eddie 2026-12-17 同意改这条）：F3 的结论记成示意结论；
    # F3 以外的夹紧发现仍不许不通过，并且 F3 必须真算过、用的示意值必须列出来
    hold = v["items"]["夹得住"]
    assert not any(s == "fail" and not m.startswith("F3") for s, m in hold["findings"])
    assert hold.get("label") in ("示意通过", "示意不通过")
    assert any(m.startswith("F3：") for _, m in hold["findings"])
    assert any(m.startswith("用了示意值") for _, m in hold["findings"])


def test_pin_plate_notch_gives_way_to_a_clamp_column():
    """定位板给压紧件柱开通透让位缺口：板分几块、仍连成一片，缺口里的底板孔不算；缺口切到销就不开"""
    from tools.fixture_m1 import run_job as J
    rp, _ = J.real_library()
    plate = next(p for p in rp if p["id"].endswith("01126-21240060"))
    a = A.Assembly("ok", plate=plate["id"])
    pp = {"margin_mm": 15, "gap_mm": 2, "engage_mm": 5}
    pins = [(-100.0, -60.0), (100.0, 60.0)]
    comp, env, _ = RPN.pin_plate(a, [plate], pins, 10.0, 6.0, pp)
    assert comp is not None and len(env) == 3
    cut = [((-30.0, -10.0), (30.0, 90.0))]                      # 从板的一边切进去的缺口
    comp2, env2, why2 = RPN.pin_plate(a, [plate], pins, 10.0, 6.0, pp, notches=cut)
    assert comp2 is not None and len(env2) > 3 and "让位缺口" in why2
    assert comp2["params"]["notches_xy_mm"]["value"]
    assert len(comp2["params"]["mount_holes"]["value"]) < len(comp["params"]["mount_holes"]["value"])
    assert not any(A._overlap(b, A.Box((-30, -10, 0), (30, 90, 8))) for b in env2[:-2])
    bad, _, why3 = RPN.pin_plate(a, [plate], pins, 10.0, 6.0, pp, notches=[((-110.0, -70.0), (-90.0, -50.0))])
    assert bad is None and "销" in why3


def test_open_above_warns_when_a_curved_face_extent_is_approximate():
    """审查意见：平面、圆柱面以外的曲面范围按边线估（鼓出边线的量没算），落在被截的外包上方时要记一条近似说明"""
    g = _step_geom()
    g.faces.append({"index": 2, "surface": "sphere", "center": [20, 20, 3], "area_mm2": 10.0})
    g.edges.append({"faces": [0, 2], "kind": "concave", "length_mm": 2.0, "mid": [20.0, 20.0, 3.0]})
    notes: list[str] = []
    _, why = R.open_above(g, lambda v: tuple(float(x) for x in v), g.boxes, 10.0, notes)
    assert why is None and len(notes) == 1 and "F2" in notes[0] and "近似" in notes[0]
    plain: list[str] = []
    R.open_above(_step_geom(), lambda v: tuple(float(x) for x in v), _step_geom().boxes, 10.0, plain)
    assert plain == []


def test_off_center_strap_press_is_flagged_in_f5():
    """审查意见：自研压板压紧点离了板宽中线，弯曲、夹紧力仍按中线算，F5 里要写一条 WARN"""
    col = A.Column("Z1", (0, 0), 0, [], frozenset(), press=(1.0, 2.0, 3.0))
    col.off_center_mm = 4.0
    a = A.Assembly(status="ok", plate="P", columns=[col], bom={"P": 1})
    fs = A.off_center_findings(a)
    assert len(fs) == 1 and fs[0].status == "warn" and "4 mm" in fs[0].message and "扭转" in fs[0].message
    col.off_center_mm = 0.0
    assert A.off_center_findings(a) == []


def test_upper_housing_pulls_on_its_mounting_holes():
    """S5 第六步：机壳上件压紧面在零件中段（不在最外侧），改拉紧和销孔同组的另两个安装孔"""
    from engine.fixture import autoplan as AP
    from engine.fixture import clampcode as C
    from engine.fixture import topology as T

    g = json.loads((ROOT / "examples/fixtures/m1/wqls_u_geometry.json").read_text(encoding="utf-8"))
    rec = T.recognize(g)
    b = AP.build(g, rec, C.code(g, rec))
    assert b["ok"] and b["mode"] == "plane+2holes"
    assert b["candidate"]["holes"] == ["hole50", "hole57"]
    assert b["setup"]["clamping"][0]["at"] == ["pull1", "pull2"]
    assert "press" not in b["feats"]
    assert any("按图纸核" in w for w in b["why"])                       # 螺纹看不出来，照实写


def test_lower_housing_still_presses_its_top_face():
    """压紧面在零件最外侧的照旧压上面（规则只改压不进去的）"""
    from engine.fixture import autoplan as AP
    from engine.fixture import clampcode as C
    from engine.fixture import topology as T

    g = json.loads((ROOT / "examples/fixtures/m1/wqls_l_geometry.json").read_text(encoding="utf-8"))
    rec = T.recognize(g)
    b = AP.build(g, rec, C.code(g, rec))
    assert b["setup"]["clamping"][0]["at"] == ["press"]


@pytest.mark.parametrize("lib", ["real", "test"])
def test_upper_housing_assembles_with_pull_clamping(lib):
    """记录（auto_plan 重跑后）：两套库都装得上，三个支承点（两个在拉紧孔、补一个），定位秩 6，夹得住只差拉紧力出处"""
    r = json.loads((AUTO / "wqls_u_auto.json").read_text(encoding="utf-8"))
    v = r["runs"][lib]
    assert v["assembly"]["status"] == "ok"
    assert v["items"]["装得上"]["status"] in ("pass", "warn")
    assert len(v["points"]) == 3
    assert v["system"]["locating"]["status"] == "pass" and v["system"]["locating"]["rank"] == 6
    hold = v["items"]["夹得住"]
    assert hold["status"] == "unknown"
    assert any("拉紧件的夹紧力没给" in m for _, m in hold["findings"])
    assert not any(s == "fail" for s, _ in hold["findings"])
