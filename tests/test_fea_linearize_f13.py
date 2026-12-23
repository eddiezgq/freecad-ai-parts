"""细则-F13 PR ⑤（ADR-0299）：应力线性化。不联网、不调用 LLM。

参考值与出处：
- 内压厚壁圆筒（Lamé 解，Timoshenko《Strength of Materials》第 2 卷）：σθ = pa²(1 + b²/r²)/(b² − a²)，σr = pa²(1 − b²/r²)/(b² − a²)。
  环向薄膜 = p·a/(b − a)（半圆筒平衡，精确）；弯曲按定义对 Lamé 解积分。
- 矩形截面梁纯弯：薄膜 0，弯曲 = 6M/(bh²)。
- 线性化定义：ASME BPVC VIII-2 附录 5-A（公式见 Dowling 等公开教材）。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.fea import linearize as LN
from analysis.fea import study as S
from tests.test_fea_bench import _faces, _need_fea, _plane, _write
from tests.verification import record

STEEL = "45-QT"


def _go(step, sup, loads, probes, size):
    return analysis.run("fea", {"format": "fea-study/1", "name": "f13", "bodies": [{"id": "b", "step_path": step, "material": STEEL}],
                                "supports": sup, "loads": loads, "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": size}, "probes": probes,
                                "checks": {"convergence": False}})


def _ok(r):
    assert r["status"] == "ok", r["messages"]
    return {x["id"]: x for x in r["data"]["steps"][0]["linearized"]}


# ------------------------------------------------------------------ 纯计算


def test_split_polynomials():
    t = 7.0
    x = np.linspace(0, t, LN.N_POINTS)
    s = np.zeros((LN.N_POINTS, 6))
    s[:, 1] = 100 + 30 * (1 - 2 * x / t)                                               # 薄膜 100，弯曲 30（起点为正）
    s[:, 0] = -10 * (1 - x / t)
    m, b = LN.split(s, t)
    assert m[1] == pytest.approx(100) and b[1] == pytest.approx(30) and m[0] == pytest.approx(-5) and b[0] == pytest.approx(-5)
    s[:, 1] += 12 * ((2 * x / t - 1) ** 2 - 1 / 3)                                     # 自平衡的二次项：不进薄膜、弯曲，只进峰值
    m2, b2 = LN.split(s, t)
    assert m2[1] == pytest.approx(100, abs=1e-9) and b2[1] == pytest.approx(30, abs=1e-9)
    assert LN.split(s, t, "in_plane")[1][0] == 0


def test_assessment_rules():
    a = LN.assess
    assert a("general", 100, 90, 140)["verdict"] == "pass" and a("general", 100, 101, 140)["verdict"] == "fail"
    assert a("local", 100, 140, 151)["verdict"] == "fail" and a("secondary", 100, 200, 299)["verdict"] == "pass"
    assert a(None, 100, 1, 1)["verdict"] == "unknown" and a("general", None, 1, 1)["verdict"] == "unknown"


# ------------------------------------------------------------------ 内压厚壁圆筒


@pytest.fixture(scope="module")
def cylinder(tmp_path_factory):
    _need_fea()
    a, b, L, p = 20.0, 30.0, 12.0, 60.0

    def quarter(o):
        ring = o.cut([(3, o.addCylinder(0, 0, 0, 0, 0, L, b))], [(3, o.addCylinder(0, 0, 0, 0, 0, L, a))])[0]
        o.intersect(ring, [(3, o.addBox(0, 0, 0, b, b, L))])
    step = _write(tmp_path_factory.mktemp("cyl") / "cyl.step", quarter)
    f = _faces(step)
    inn = next(x["id"] for x in f if x["kind"] == "cylinder" and abs(x["radius_mm"] - a) < 0.01)
    sup = [{"type": "symmetry", "body": "b", "faces": [_plane(f, i, 0)]} for i in range(3)] + [{"type": "displacement", "body": "b", "faces": [_plane(f, 2, L)], "uz_mm": 0}]
    q = a / math.sqrt(2)
    base = {"body": "b", "face": inn, "point_mm": [q, q, L / 2]}
    out = b / math.sqrt(2)
    r = _ok(_go(step, sup, [{"type": "pressure", "body": "b", "faces": [inn], "value_mpa": p}],
                [{"id": "a", "linearize": {**base, "category": "general", "allowable_mpa": 300}}, {"id": "nos", "linearize": base},
                 {"id": "two", "linearize": {"body": "b", "from_mm": [q, q, L / 2], "to_mm": [out, out, L / 2], "axis": [0, 0, 1]}},
                 {"id": "low", "linearize": {**base, "category": "general", "allowable_mpa": 60}},
                 {"id": "sky", "linearize": {"body": "b", "from_mm": [q, q, L / 2], "to_mm": [2 * out, 2 * out, L / 2]}},
                 {"id": "slant", "linearize": {"body": "b", "from_mm": [q, q, 2], "to_mm": [out, out, 8], "axis": [0, 0, 1]}}], 2.5))
    return r, a, b, p


def test_thick_cylinder_lame(cylinder):
    r, a, b, p = cylinder
    s, t = r["a"], b - a
    assert s["thickness_mm"] == pytest.approx(t, rel=1e-3) and max(s["angle_deg"]) < 2
    x = np.linspace(0, t, 2001)
    k = p * a * a / (b * b - a * a)
    hoop, rad = k * (1 + b * b / (a + x) ** 2), k * (1 - b * b / (a + x) ** 2)
    mem = p * a / t
    ben = float(np.trapezoid(hoop * (t / 2 - x), x)) * 6 / t ** 2
    record(("厚壁圆筒：环向薄膜应力", "thick cylinder: hoop membrane stress"), s["membrane"]["hoop"], mem, tol=0.01, unit="MPa", formula="p·a/(b − a)")
    record(("厚壁圆筒：环向弯曲应力", "thick cylinder: hoop bending stress"), s["bending_start"]["hoop"], ben, tol=0.02, unit="MPa",
           formula="(6/t²)∫σθ(t/2 − x)dx")
    assert s["membrane"]["hoop"] == pytest.approx(mem, rel=0.01)
    assert s["bending_start"]["hoop"] == pytest.approx(ben, rel=0.02)
    assert s["membrane"]["radial"] == pytest.approx(float(np.trapezoid(rad, x)) / t, rel=0.02)
    assert s["total"][0]["hoop"] == pytest.approx(hoop[0], rel=0.02) and s["total"][1]["hoop"] == pytest.approx(hoop[-1], rel=0.02)
    pk = hoop[0] - mem - ben
    assert s["peak"][0]["hoop"] == pytest.approx(pk, abs=0.02 * hoop[0])
    assert s["assessment"]["verdict"] == "pass"


def test_two_points_equal_face_point(cylinder):
    r = cylinder[0]
    assert r["two"]["membrane"]["hoop"] == pytest.approx(r["a"]["membrane"]["hoop"], rel=1e-3)
    assert r["two"]["assessment"]["verdict"] == "unknown"


def test_unknown_and_fail(cylinder):
    r = cylinder[0]
    assert r["nos"]["assessment"]["verdict"] == "unknown" and "S" in r["nos"]["assessment"]["text"]
    assert r["low"]["assessment"]["verdict"] == "fail"
    assert "穿出" in r["sky"]["error"] and r["sky"]["assessment"]["verdict"] == "unknown"
    assert r["slant"]["warnings"]                                                      # 斜着穿：警告


# ------------------------------------------------------------------ 纯弯


def test_pure_bending_beam(tmp_path):
    _need_fea()
    L, b, h, M = 120.0, 8.0, 12.0, 40.0                                                # M：N·m
    step = _write(tmp_path / "beam.step", lambda o: o.addBox(0, 0, 0, L, b, h))
    f = _faces(step)
    top = _plane(f, 2, h)
    r = _ok(_go(step, [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}], [{"type": "moment", "body": "b", "faces": [_plane(f, 0, L)], "vector_nm": [0, M, 0]}],
                [{"id": "mid", "linearize": {"body": "b", "face": top, "point_mm": [L / 2, b / 2, h], "axis": [1, 0, 0]}},
                 {"id": "root", "linearize": {"body": "b", "face": top, "point_mm": [1.0, b / 2, h], "axis": [1, 0, 0], "category": "general", "allowable_mpa": 500}}], 3.0))
    want = 6 * M * 1000 / (b * h * h)
    got = r["mid"]["bending_start"]["axial"]
    record(("纯弯梁：弯曲应力", "pure bending: bending stress"), abs(got), want, tol=0.01, unit="MPa", formula="6M/(bh²)")
    assert abs(got) == pytest.approx(want, rel=0.01)
    assert abs(r["mid"]["membrane"]["axial"]) < 0.01 * want
    assert r["root"]["assessment"]["verdict"] == "unknown" and any("约束面" in x for x in r["root"]["unreliable"])


# ------------------------------------------------------------------ 限制


def test_end_at_sharp_corner_is_unknown(monkeypatch):
    monkeypatch.setattr(S, "_concave_edges", lambda inner: [{"id": 1, "points": [[0, 0, 0], [0, 0, 10]]}])
    row = {"id": "a", "start_mm": [1, 0, 5], "end_mm": [6, 0, 5], "local_h_mm": 1.0, "unreliable": [], "assessment": {"verdict": "pass", "text": ""}}
    far = {**row, "start_mm": [3, 0, 5], "unreliable": []}
    S._linear_corners([row, far], {"bodies": []})
    assert row["assessment"]["verdict"] == "unknown" and "内角" in row["assessment"]["text"]
    assert far["assessment"]["verdict"] == "pass"


def test_only_static_solids():
    base = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b", "step_path": "b.step", "material": STEEL}],
            "supports": [{"type": "fixed", "body": "b", "faces": [1]}], "loads": [{"type": "force", "body": "b", "faces": [2], "vector_n": [0, 0, 1]}],
            "probes": [{"id": "s", "linearize": {"body": "b", "from_mm": [0, 0, 0], "to_mm": [1, 0, 0]}}]}
    S.validate({**base, "steps": [{"id": "s", "type": "static"}]})
    with pytest.raises(S.StudyInvalid, match="只用于静力"):
        S.validate({**base, "steps": [{"id": "m", "type": "modal"}]})
    with pytest.raises(S.StudyInvalid, match="没有实体"):
        S.validate({**base, "steps": [{"id": "s", "type": "static"}], "probes": [{"id": "s", "linearize": {"body": "z", "from_mm": [0, 0, 0], "to_mm": [1, 0, 0]}}]})
