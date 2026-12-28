"""ADR-0260 S23：压板会不会把零件压坏。纯计算、流程不需要求解器；带 ccx 的一道标准题和梁公式对照。"""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from engine.fixture import crush as CR
from engine.fixture import reuse as RU
from tests.test_fixture_intake_0260 import _valid, box, load  # noqa: F401
from tools.fixture_m1 import crush as KR
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import sheet as SH

ROOT = Path(__file__).resolve().parents[1]
SCHEME = json.loads((ROOT / "schema/fixture-scheme-record.schema.json").read_text(encoding="utf-8"))["properties"]["result"]["properties"]["crush"]
FEM = {"status": "pass", "by": "fem", "material": "Q235", "assumed": True, "yield_mpa": 235.0, "allow_mpa": 156.7, "stress_mpa": 200.0, "meshes": [{"size_mm": 5.0, "stress_mpa": 200.0}],
       "torque_low": 0.5, "torque_high": 0.7835, "yield_need_mpa": 150.0, "where_mm": [0.0, 0.0, 0.0], "seconds": 1.0}
BAD = FEM | {"status": "fail", "torque_low": 0.9, "yield_need_mpa": 270.0}


def _c(name, role, p, n, **kw):
    return {"name": name, "role": role, "point_mm": p, "normal": n, **kw}


STACK = [_c("s1", "support", [0, 0, 0], [0, 0, 1]), _c("s2", "support", [80, 0, 0], [0, 0, 1]), _c("side", "locate", [-50, 0, 10], [1, 0, 0]),
         _c("c1", "clamp", [0, 0, 20], [0, 0, -1], element="e"), _c("c2", "clamp", [80, 0, 20], [0, 0, -1], element="e")]


def test_upper_force_is_the_dry_to_oiled_spread():
    """上限按摩擦下端：和族里的 strap_force_max 同一个算法，约是下限的两倍多"""
    s = {"body": "css-m16-175x60x40", "heel": 20, "b": 95, "a": 45.0, "torque": 156.0}
    hi, lo = CR.press_max(s), 27236.0                       # 下限是方案记录里写的
    assert 2.0 * lo < hi < 2.6 * lo
    assert CR.press_max(s | {"torque": 78.0}) == pytest.approx(hi / 2)      # 和力矩成正比：窗口的算法靠这一条


def test_force_without_data_is_unknown_not_zero():
    assert CR.forces(STACK, {})[1] and CR.forces([STACK[0]], {})[1]


def test_window_takes_the_worst_of_both_ends():
    lo, hi = CR.window(stress=313.4, allow=156.7, s_star=7.8624, required=3.9312)
    assert (lo, hi) == (0.5, 0.5)
    assert CR.window(100.0, 156.7, 5.0, 3.9312)[1] == 1.0       # 不许超过额定力矩
    lo, hi = CR.window(1000.0, 156.7, 4.0, 3.9312)
    assert lo > hi and lo * 4.0 >= 3.9312 and hi * 1000.0 <= 156.7


def _slab(x0, x1, y0, y1):
    """直线和竖直的长方柱（x0–x1 × y0–y1）相交的一段"""
    def chords(p, d):
        lo, hi = -1e9, 1e9
        for q, a, b in ((0, x0, x1), (1, y0, y1)):
            if abs(d[q]) < 1e-12:
                if not a <= p[q] <= b:
                    return []
                continue
            t = sorted(((a - p[q]) / d[q], (b - p[q]) / d[q]))
            lo, hi = max(lo, t[0]), min(hi, t[1])
        return [(lo, hi)] if lo < hi else []
    return chords


def test_straight_down_needs_a_support_and_solid_under_every_clamp():
    yes, no, big = (lambda a, b: True), (lambda a, b: False), _slab(-500, 500, -500, 500)
    go = lambda cs, solid: CR.straight(cs, [31400.0, 31400.0], solid, big)
    assert go(STACK, yes) and go(STACK, no) is None
    assert go([*STACK[:-1], STACK[-1] | {"point_mm": [83, 0, 20]}], yes) is None and CR.straight(STACK[:3], [], yes, big) is None


def test_column_formula_centred_and_eccentric():
    """方柱 20 × 20：中心受压 σ = F/A；压点偏开形心 e，σ = F/A·(1 + 6e/b)"""
    c, s = _c("c", "clamp", [0, 0, 20], [0, 0, -1]), _c("s", "support", [0, 0, 0], [0, 0, 1])
    k = CR.table()["params"]["column_factor"]["value"]
    f = 40000.0
    assert CR.column(c, s, f, _slab(-7, 7, -7, 7)) == pytest.approx(k * f / 196, rel=0.06)
    # 板厚沿扫描线、沿垂直方向各来一次：结果和怎么摆无关
    for wall in (_slab(-3, 7, -12, 12), _slab(-12, 12, -3, 7)):
        assert CR.column(c, s, f, wall) == pytest.approx(k * f / 240 * (1 + 6 * 2 / 10), rel=0.08)
    assert CR.column(c, s, f, _slab(50, 60, 50, 60)) == math.inf


def test_side_stops_are_left_out_and_vees_kept():
    v = [_c("v1", "locate", [0, -5, 0], [0, 0.7071, 0.7071]), _c("v2", "locate", [0, 5, 0], [0, -0.7071, 0.7071])]
    assert [c["name"] for c in CR.bearing([*STACK, *v])] == ["s1", "s2", "v1", "v2"]


def _bar(L=200.0, B=40.0, H=20.0):
    """平板条，支承在两头，压在中间"""
    q = lambda z, up: [[0, 0, z], [L, 0, z], [L, B, z], [0, B, z]][:: 1 if up else -1]
    return {"bbox_mm": [[0, 0, 0], [L, B, H]], "faces": [{"index": 0, "surface": "plane", "normal": [0, 0, -1], "outline": q(0.0, False)}, {"index": 1, "surface": "plane", "normal": [0, 0, 1], "outline": q(H, True)}]}


def test_study_refuses_points_off_the_part():
    g = _bar()
    st, why = CR.study("x", STACK, [1.0, 1.0], g, "x.step", "Q235", 5.0)
    assert why is None and [len(st[k]) for k in ("supports", "loads")] == [2, 2] and st["loads"][0]["faces"] == [2] and st["supports"][0]["faces"] == [1]
    assert CR.study("x", [*STACK[:-1], STACK[-1] | {"point_mm": [80, 0, 40]}], [1.0, 1.0], g, "x.step", "Q235", 5.0)[1]
    assert CR.study("x", STACK[2:], [1.0, 1.0], g, "x.step", "Q235", 5.0)[1] == "没有承压板力的支承点"


@pytest.mark.parametrize("r", [FEM, BAD, {"status": "pass", "by": "geometry", "material": "Q235", "assumed": True, "seconds": 0.1}, {"status": "unknown", "by": "fem", "why": "没收敛"}])
def test_results_fit_the_schema(r):
    assert not list(Draft202012Validator(SCHEME).iter_errors(r)) and KR.say(r)
    if r["by"] == "fem" and "stress_mpa" in r:
        assert list(Draft202012Validator(SCHEME).iter_errors({k: v for k, v in r.items() if k != "torque_low"}))


def test_back_of_a_thin_wall_is_looked_at_but_not_local_dents():
    """薄板背面正对压点处是真的弯曲：离压点 2 mm 也要看（独立审查查出）"""
    from analysis.fea import fixture_crush as FE
    s = {"positions": [[0, 0, 2], [3, 0, 2], [0, 3, 2], [0, 0, 0], [3, 0, 0], [0, 3, 0]], "vm": [900.0, 5.0, 5.0, 420.0, 6.0, 6.0], "triangles": [[0, 1, 2], [3, 4, 5]], "face_of_triangle": [2, 1]}
    c = {"point_mm": [0, 0, 2], "vector_n": [0, 0, -5.0]}
    assert FE.peak(s, [c | {"faces": [2]}], 10.0) == (420.0, [0.0, 0.0, 0.0])
    assert FE.peak(s, [c | {"faces": [1, 2]}], 10.0) is None
    side = {**s, "positions": [*s["positions"][:3], [0, 0, 0], [3, 0, 0], [3, 0, 2]]}     # 挨着棱边的侧面：局部压痕，不看
    assert FE.peak(side, [c | {"faces": [2]}], 10.0) is None


def test_stored_intake_record_follows_the_recheck():
    old = {"verdict": "passed", "scheme": "x", "illustrative": True}
    assert KR.judge(old, FEM) == old | {"crush": FEM}
    r = KR.judge(old, BAD)
    assert r["verdict"] == "crushed" and "scheme" not in r and r["gaps"][0]["kind"] == "part_crushed"
    assert KR.judge(old, {"status": "unknown", "by": "fem", "why": "没收敛"})["verdict"] == "timeout"


# ---------------------------------------------------------------- 接进送件流程
def _intake(box, monkeypatch, results, **kw):  # noqa: F811
    """crush 依次给 results，最后一个一直用"""
    left, seen = list(results), []

    def check(*a):
        seen.append(a[-1])
        return left.pop(0) if len(left) > 1 else left[0]
    monkeypatch.setattr(I, "crusher", lambda step, material: lambda auto, g, cap: check(material))
    return I.intake(box["step"], **box["kw"], **kw), seen


def test_crushing_scheme_is_not_a_pass_and_not_stored_as_one(box, monkeypatch):  # noqa: F811
    monkeypatch.setattr(I, "_scratch", lambda p: I.RP.AU.blank(p) | {"stuck": "没搜到"})
    r, _ = _intake(box, monkeypatch, [BAD])
    _valid(r)
    assert r["verdict"] == "crushed" and r["crush"] == BAD and r["gaps"][0]["kind"] == "part_crushed" and "屈服强度要到 270" in r["gaps"][0]["text"]
    assert "scheme" not in r and r["sources"][0]["outcome"] == "failed" and "会压坏" in r["sources"][0]["stage"]
    s = json.loads((box["store"] / "new_part.json").read_text(encoding="utf-8"))
    assert s["result"]["crush"]["status"] == "fail"


def test_unknown_is_never_called_impossible_or_a_pass(box, monkeypatch):  # noqa: F811
    monkeypatch.setattr(I, "_scratch", lambda p: I.RP.AU.blank(p) | {"stuck": "没搜到"})
    r, _ = _intake(box, monkeypatch, [{"status": "unknown", "by": "fem", "why": "没收敛"}])
    _valid(r)
    assert r["verdict"] == "timeout" and "压不压得坏" in r["gaps"][-1]["text"]


def test_no_answer_does_not_overwrite_a_known_crush(box, monkeypatch):  # noqa: F811
    monkeypatch.setattr(I, "_scratch", lambda p: I.RP.AU.blank(p) | {"stuck": "没搜到"})
    _intake(box, monkeypatch, [BAD])
    _intake(box, monkeypatch, [{"status": "unknown", "by": "fem", "why": "没收敛"}])
    assert json.loads((box["store"] / "new_part.json").read_text(encoding="utf-8"))["result"]["crush"]["status"] == "fail"


def test_pass_carries_the_result_and_the_material(box, monkeypatch):  # noqa: F811
    r, seen = _intake(box, monkeypatch, [FEM], material="45-QT")
    _valid(r)
    assert r["verdict"] == "passed" and r["crush"] == FEM and r["part"]["material"] == "45-QT" and seen == ["45-QT"]
    with pytest.raises(LookupError):
        I.intake(box["step"], **box["kw"], material="木头")


def test_same_part_needs_a_crush_pass_for_the_same_material(box, monkeypatch):  # noqa: F811
    _intake(box, monkeypatch, [FEM])
    r, seen = _intake(box, monkeypatch, [FEM])
    assert r["route"] == "same_part" and r["crush"] == FEM and not seen
    r, seen = _intake(box, monkeypatch, [FEM], material="6061-T6")      # 换了软材料：重查，不照搬
    assert r["route"] != "same_part" and seen


def test_crushing_scheme_is_no_sample_for_others():
    from engine.fixture import clampcode as C
    g = load("examples/fixtures/parts/nist_ftc_11_geometry.json")
    rec = json.loads((ROOT / "tests/fixtures/schemes_before_s23/nist_ftc_11.json").read_text(encoding="utf-8"))
    ok, bad = ({**rec, "result": {**rec["result"], "crush": c}} for c in (FEM, BAD))
    assert RU.rank(C.code(g), g, [ok]) and not RU.rank(C.code(g), g, [bad])
    assert not RU.rank(C.code(g), g, [{**rec, "result": {**rec["result"], "crush": {"status": "unknown", "by": "fem", "why": "x"}}}])


def test_torque_table_rounds_inwards():
    run = {"straps": {"a": {"torque": 65.0}, "b": {"torque": 156.0}}}
    t = SH.torque(run, FEM)
    assert "33–50 N·m" in t and "78–122 N·m" in t and "不要按额定的" in t
    assert "定力矩扳手" in SH.torque(run, FEM | {"torque_low": 0.5, "torque_high": 0.501})
    assert SH.torque(run, FEM | {"torque_high": 1.0}) == "<p>可以拧到额定力矩。</p>" and SH.torque(run, BAD) == ""


# ---------------------------------------------------------------- 标准题
@pytest.mark.skipif(not shutil.which("ccx"), reason="没有 CalculiX")
def test_beam_under_a_central_clamp_matches_the_textbook(tmp_path):
    """两头简支、中间加力的矩形截面梁：跨中弯曲应力 σ = 3FL/(2BH²)。压点附近按规则不看，所以和离中点 x 处的 σ·(1 − 2x/L) 比"""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from analysis.fea import fixture_crush as FE
    L, B, H, F_ = 200.0, 40.0, 20.0, 10000.0
    w = STEPControl_Writer()
    w.Transfer(BRepPrimAPI_MakeBox(L, B, H).Shape(), STEPControl_AsIs)
    step = str(tmp_path / "bar.step")
    w.Write(step)
    from tools.fixture_m1 import extract_part_occ as X
    g = X.extract(step, "x")
    a = 10.0
    cs = [_c(f"s{i}", "support", [x, y, 0], [0, 0, 1]) for i, (x, y) in enumerate((x, y) for x in (a, L - a) for y in (10.0, 30.0))] + [_c("c", "clamp", [L / 2, B / 2, H], [0, 0, -1])]
    r = FE.run(lambda h: CR.study("bar", cs, [F_], g, step, "Q235", h)[0], [8.0, 5.0, 3.5], shutil.which("ccx"), exclude_mm=10.0, agree=0.2, enough=lambda s: False)
    assert "why" not in r, r
    span = L - 2 * a
    mid = 3 * F_ * span / (2 * B * H**2)
    assert 0.9 * mid < r["stress_mpa"] < 1.1 * mid          # 下表面正对压点的地方离接触点 20 mm，算在里面
    assert abs(r["where_mm"][0] - L / 2) < 12 and KR._solid(step)[0]([a, 10, 0], [a, 10, H]) and KR._solid(step)[1]([a, 10, 5], [1, 0, 0]) == [(pytest.approx(-a), pytest.approx(L - a))] and not KR._solid(step)[0]([a, 10, H + 5], [a, 10, H + 9]) and len(r["meshes"]) >= 2


def test_every_passing_scheme_in_the_library_was_checked():
    """S23 验收：库里每个记为夹得住的方案都查过压不压得坏；会压坏、没有结论的送件记录不许写成过关"""
    n = 0
    for p in sorted((ROOT / "examples/fixtures/schemes").glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))["result"]
        if (r.get("hold") or {}).get("status") == "pass":
            assert r.get("crush"), p.stem
            n += r["crush"]["status"] == "pass"
    assert n >= 9
    for p in sorted((ROOT / "examples/fixtures/intake").glob("*/intake.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        assert r["verdict"] != "passed" or r["crush"]["status"] == "pass", p.parent.name
