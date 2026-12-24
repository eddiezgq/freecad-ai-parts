"""ADR-0260 S14：压板鼻端凸台——压紧点取凸台中心，凸台整个落在压紧面上，夹得住按凸台范围从严判。"""
from types import SimpleNamespace

import pytest

from engine.fixture import assemble as A
from engine.workholding.clamping import (
    Clamp,
    Friction,
    Load,
    LoadCase,
    Support,
    check_clamping,
    check_clamping_spans,
)
from engine.workholding.contacts import Contact


def _tipping():
    """三个支承 x = 0、100（y = 0）和 (50, 80)，一块压板 1000 N 压在 (50, 10)；载荷在 (50, −20) 往下压 100 N，绕 y = 0 那条边翻"""
    f0 = Friction(0.1, "测试")
    sup = [Support(Contact.make(n, p, (0, 0, 1)), f0) for n, p in (("a", (0, 0, 0)), ("b", (100, 0, 0)), ("c", (50, 80, 0)))]
    cl = [Clamp(Contact.make("压板", (50, 10, 20), (0, 0, -1)), 1000.0, f0, "测试")]
    return sup, cl, [LoadCase("下压", [Load("切削", (0.0, 0.0, -100.0), (50.0, -20.0, 20.0))])]


def test_span_takes_the_worst_end():
    """手算：绕 y = 0 翻，压板摩擦 0.1 × 1000 N 在高 20 处也抵一份，倍数 = (1000 × y + 100 × 20) / (100 × 20)。
    中心 y = 10 → 6 倍；凸台半长 5，后沿 y = 5 → 3.5 倍"""
    sup, cl, cases = _tipping()
    assert check_clamping(sup, cl, cases).s_star == pytest.approx(6.0, rel=1e-3)
    r = check_clamping_spans(sup, cl, [(0.0, 5.0, 0.0)], cases)
    assert r.s_star == pytest.approx(3.5, rel=1e-3) and any("后沿" in f.message and "从严" in f.message for f in r.result.findings)
    assert check_clamping_spans(sup, cl, [None], cases).s_star == pytest.approx(6.0, rel=1e-3)
    gone = check_clamping_spans(sup, cl, [(0.0, 15.0, 0.0)], cases)                  # 后沿跑到支承外面：平衡不了，判不通过
    assert gone.s_star is None and gone.result.status == "fail"


def test_span_picks_ends_independently():
    """两块压板对着放：最差的不是都取前沿，而是一块前沿一块后沿（都往 y 小的一边挪）"""
    sup, cl, cases = _tipping()
    two = [Clamp(Contact.make(n, (x, 10, 20), (0, 0, -1)), 500.0, cl[0].friction, "测试") for n, x in (("p", 30), ("q", 70))]
    r = check_clamping_spans(sup, two, [(0.0, 5.0, 0.0), (0.0, -5.0, 0.0)], cases)
    assert r.s_star == pytest.approx(3.5, rel=1e-3)
    assert any("p 后沿、q 前沿" in f.message for f in r.result.findings)


def _ok(q, poly, holes=(), within=(), u=(1.0, 0.0)):
    s = SimpleNamespace(_in_zone=lambda p, w, m: A._inside_poly(p, w) and A._edge_dist(p, w) >= m - 1e-9)
    return A._Search._land_ok(s, q, u, (10.0, 20.0), poly, within, holes)


def test_land_must_sit_on_the_face():
    face = [(0, 0), (60, 0), (60, 40), (0, 40)]
    assert _ok((20, 20), face) and _ok((5, 10), face)                                # 贴着边可以
    assert not _ok((4, 20), face) and not _ok((20, 9), face)                         # 前后、横向出界都不行
    assert _ok((20, 5), face, u=(0.0, 1.0)) and not _ok((9, 20), face, u=(0.0, 1.0))
    hole = [(22, 18), (26, 18), (26, 22), (22, 22)]
    assert not _ok((20, 20), face, [hole]) and _ok((40, 20), face, [hole])
    notch = [(0, 0), (60, 0), (60, 40), (22, 40), (22, 25), (18, 25), (18, 40), (0, 40)]      # 四角都在里面、中间有槽
    assert not _ok((20, 20), notch)
    tri = [(0, 0), (60, 0), (60, 40), (0, 40)]
    assert _ok((20, 20), face, within=tri) and not _ok((5.5, 20), face, within=tri)  # 后沿离支承范围的边要 1 mm


def test_envelope_reaches_past_the_press_point():
    e = A.Elem.__new__(A.Elem)
    base = {"mount": (0.0, 0.0), "W": 40.0, "H": 30.0, "nose": (20.0, 15.0), "land": (10.0, 20.0)}
    for k, v in base.items():
        object.__setattr__(e, k, v)
    top = SimpleNamespace(elem=e, origin=(0.0, 0.0, 0.0), rot=0)
    post, body, nose = A._clamp_envelope(top, (50.0, 0.0, 12.0), True)
    assert nose.hi[0] == pytest.approx(55.0) and nose.lo[0] == pytest.approx(40.0) and body.hi[0] == pytest.approx(40.0)
    assert post.hi[2] == nose.hi[2] == pytest.approx(43.0)                           # 12 + 凸台 1 + 板厚 30


def test_fast_zone_test_equals_the_plain_one():
    """加速的判定与逐条算的定义逐点相同（带缺口的轮廓、几种余量，落在网格和边上的点都有）"""
    poly = [(0, 0), (60, 0), (60, 40), (35, 40), (35, 18), (21, 25), (21, 40), (0, 40)]
    for m in (0.0, 1.0, 5.0, 7.5):
        ok = A._zone_test(poly, m)
        for i in range(-4, 130):
            for j in range(-4, 90):
                p = (i / 2, j / 2)
                assert ok(*p) == (A._inside_poly(p, poly) and A._edge_dist(p, poly) >= m - 1e-9), (p, m)


def _res(s, aux):
    """假的拼装结果：F3 倍数 s（要 3 倍）、几个辅助支承"""
    from engine.result import CheckResult, Finding
    f3 = CheckResult("F3")
    st = "pass" if s is not None and s >= 3 else "fail"
    f3.findings.append(Finding(st, f"夹得住：载荷还能放大到 {s} 倍（要求不小于 3 倍）", measured=s, limit=3.0))
    f3.findings += [Finding("warn", f"压点 P{k} 在支承点围成的范围外：正下方自动加辅助支承往上顶") for k in range(aux)]
    return SimpleNamespace(checks={"F3": f3}, items={"夹得住": f3}, notes=[], run_kw={}, assembly=SimpleNamespace(status="ok"))


@pytest.mark.parametrize("inside,edge,want", [
    ((4.0, 0), None, "inside"),                          # 过关、不靠辅助支承：不再试靠边的
    ((4.0, 2), (6.0, 0), "edge"), ((4.0, 2), (6.0, 2), "inside"), ((1.0, 0), (6.0, 1), "edge"), ((4.0, 2), (2.0, 0), "inside")])
def test_edge_pads_wins_only_without_aux(monkeypatch, inside, edge, want):
    from tools.fixture_m1 import auto_plan as X
    monkeypatch.setattr(X, "_s_star", lambda r: r.checks["F3"].findings[0].measured)
    monkeypatch.setattr(X, "_f3_pass", lambda r: r.checks["F3"].findings[0].status == "pass")
    monkeypatch.setattr(X, "drilled_clamps", lambda res, rounds, go, base: res)
    a = _res(*inside)
    calls = []

    def go(**kw):
        calls.append(kw)
        assert edge is not None and kw["pads_inside"] is False
        return _res(*edge)
    got, _ = X.edge_pads(a, [(2, inside[0], "")], go, {})
    assert (got is a) == (want == "inside") and bool(calls) == (edge is not None)
    assert not calls or "支承两种放法都拼了" in got.notes[-1]
