"""铺层壳、各向异性实体、失效判据、壳的大变形（细则-F15 PR ②③，ADR-0313）。不联网、不调用 LLM。

参考值（全部在本文件里另写一遍，不调用被测的 composite 模块）：
- 各向异性方块偏轴拉伸：1/Ex = c⁴/E1 + (1/G12 − 2ν12/E1)s²c² + s⁴/E2（Jones《Mechanics of Composite Materials》式 2.97）；
- 方板受压：含一阶剪切变形的 Navier 级数解（剪切修正系数 5/6）；
- ±45° 拉伸、[0/90] 拉弯耦合：经典层合板理论；
- 四边简支铺层板单向受压屈曲：Nx = (π/a)²·[D11·m² + 2(D12 + 2D66) + D22/m²]（m 取最小）；
- 偏轴单层的失效应力：三个判据的闭式解；
- 扁圆柱壳顶压：Sze、Liu、Lo（2004）"Popular benchmark problems for geometric nonlinear analysis of shells" 表 9a–9c 的第一个载荷极值。
材料常数都是示例，非真实牌号。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import analysis
from analysis.fea import composite as CP
from tests.test_fea_bench import _need_fea, _write
from tests.verification import record

E1, E2, V12, G12, V23 = 135000.0, 10000.0, 0.3, 5000.0, 0.45
G23 = E2 / (2 * (1 + V23))
ST = {"xt_mpa": 1500, "xc_mpa": 1200, "yt_mpa": 50, "yc_mpa": 200, "s12_mpa": 80, "basis": "b_basis"}
UD = {"name": "示例单向带", "e1_mpa": E1, "e2_mpa": E2, "e3_mpa": E2, "nu12": V12, "nu13": V12, "nu23": V23,
      "g12_mpa": G12, "g13_mpa": G12, "g23_mpa": G23, "strength": ST, "source": "示例参数，非真实材料"}


# ---------- 参考解（独立实现） ----------

def _qbar(t):
    c, s = math.cos(math.radians(t)), math.sin(math.radians(t))
    d = 1 - V12 * V12 * E2 / E1
    q11, q22, q12, q66 = E1 / d, E2 / d, V12 * E2 / d, G12
    a = q11 * c ** 4 + 2 * (q12 + 2 * q66) * s * s * c * c + q22 * s ** 4
    b = q11 * s ** 4 + 2 * (q12 + 2 * q66) * s * s * c * c + q22 * c ** 4
    e = (q11 + q22 - 4 * q66) * s * s * c * c + q12 * (s ** 4 + c ** 4)
    f = (q11 - q12 - 2 * q66) * s * c ** 3 + (q12 - q22 + 2 * q66) * s ** 3 * c
    g = (q11 - q12 - 2 * q66) * s ** 3 * c + (q12 - q22 + 2 * q66) * s * c ** 3
    h = (q11 + q22 - 2 * q12 - 2 * q66) * s * s * c * c + q66 * (s ** 4 + c ** 4)
    return np.array([[a, e, f], [e, b, g], [f, g, h]])


def _abd(ang, t):
    z = [(k - len(ang) / 2) * t for k in range(len(ang) + 1)]
    return [sum(_qbar(a) * (z[k + 1] ** p - z[k] ** p) / p for k, a in enumerate(ang)) for p in (1, 2, 3)]


def _navier_fsdt(a, ang, t, q, n=39):
    D = _abd(ang, t)[2]
    a55 = 5 / 6 * sum(t * (G12 if x == 0 else G23) for x in ang)
    a44 = 5 / 6 * sum(t * (G23 if x == 0 else G12) for x in ang)
    w = 0.0
    for i in range(1, n, 2):
        for j in range(1, n, 2):
            al, be = i * math.pi / a, j * math.pi / a
            K = [[a55 * al ** 2 + a44 * be ** 2, a55 * al, a44 * be],
                 [a55 * al, D[0, 0] * al ** 2 + D[2, 2] * be ** 2 + a55, (D[0, 1] + D[2, 2]) * al * be],
                 [a44 * be, (D[0, 1] + D[2, 2]) * al * be, D[2, 2] * al ** 2 + D[1, 1] * be ** 2 + a44]]
            w += np.linalg.solve(K, [16 * q / (math.pi ** 2 * i * j), 0, 0])[0] * math.sin(i * math.pi / 2) * math.sin(j * math.pi / 2)
    return w


# ---------- 模型 ----------

def _layup(ang, t, mat=None, **kw):
    return {"materials": {"ud": mat or UD}, "plies": [{"material": "ud", "thickness_mm": t, "angle_deg": a} for a in ang],
            "zero_direction": {"type": "vector", "direction": [1, 0, 0]}, **kw}


def _plate_edges(p):
    """矩形板四条边的编号：x0、x1、y0、y1"""
    from analysis.fea.geometry import _LOCK, _gmsh, load_step

    with _LOCK:
        g = _gmsh()
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            load_step(g, str(p), tmp, require_solid=False)
            bb = {t: g.model.getBoundingBox(1, t) for _d, t in g.model.getEntities(1)}
    xm, ym = max(b[3] for b in bb.values()), max(b[4] for b in bb.values())
    pick = lambda f: next(t for t, b in bb.items() if f(b))
    return (pick(lambda b: abs(b[3]) < 1e-3), pick(lambda b: abs(b[0] - xm) < 1e-3),
            pick(lambda b: abs(b[4]) < 1e-3), pick(lambda b: abs(b[1] - ym) < 1e-3))


def _dsp(edge, **kw):
    return {"type": "displacement", "body": "p", "edges": [edge], **kw}


def _shell(p, layup, supports, loads, steps, size, el="S8R", conv=False, **body):
    b = {"id": "p", "step_path": str(p), "kind": "shell", "shell_element": el, **({"layup": layup} if layup else {}), **body}
    r = analysis.run("fea", {"format": "fea-study/1", "name": "f15", "bodies": [b], "supports": supports, "loads": loads,
                             "steps": steps, "mesh": {"size_mm": size}, "checks": {"convergence": conv}})
    assert r["status"] == "ok", r["messages"]
    return r["data"]


def _item(s, name):
    return next(i for i in s["trust"]["items"] if i["name"] == name)


# ---------- 纯计算 ----------

@pytest.mark.parametrize("theta", [0, 5, 15, 30, 45, 60, 90])
@pytest.mark.parametrize("sign", [1, -1])
def test_off_axis_failure_against_closed_form(theta, sign):
    """单层偏轴拉压：三个判据的破坏应力对闭式解"""
    c, s = math.cos(math.radians(theta)), math.sin(math.radians(theta))
    s1, s2, t12 = sign * c * c, sign * s * s, -sign * s * c                        # 单位应力在材料坐标里的分量
    r = CP.reserves([s1], [s2], [t12], ST)
    xt, xc, yt, yc, sh = (ST[k] for k in ("xt_mpa", "xc_mpa", "yt_mpa", "yc_mpa", "s12_mpa"))
    X, Y = (xt, yt) if sign > 0 else (xc, yc)
    cand = [X / (c * c), Y / (s * s) if s > 1e-9 else 1e30, sh / (s * c) if s * c > 1e-9 else 1e30]
    assert r["max_stress"][0][0] == pytest.approx(min(cand), rel=1e-9)
    fib = 1 / math.sqrt((c * c / xt) ** 2 + (s * c / sh) ** 2) if sign > 0 else xc / (c * c)
    mat = 1 / math.sqrt((s * s / Y) ** 2 + (s * c / sh) ** 2) if s > 1e-9 else 1e30    # S23 = Yc/2 时一次项为零
    assert r["hashin"][0][0] == pytest.approx(min(fib, mat), rel=1e-9)
    f11, f22, f1, f2 = 1 / (xt * xc), 1 / (yt * yc), 1 / xt - 1 / xc, 1 / yt - 1 / yc
    R = r["tsai_wu"][0][0]
    lhs = f11 * (R * s1) ** 2 + f22 * (R * s2) ** 2 + (R * t12 / sh) ** 2 - math.sqrt(f11 * f22) * R * R * s1 * s2 + R * (f1 * s1 + f2 * s2)
    assert R > 0 and lhs == pytest.approx(1, rel=1e-9)


def test_failure_modes():
    r = CP.reserves([1000, -1000, 1, 1, 0], [1, -1, 40, -150, 0], [1, 1, 5, 5, 70], ST)
    assert list(r["hashin"][1]) == ["fiber_tension", "fiber_compression", "matrix_tension", "matrix_compression", "matrix_tension"]
    assert list(r["max_stress"][1]) == ["fiber_tension", "fiber_compression", "matrix_tension", "matrix_compression", "shear"]
    # 给了 S23：一次项不为零
    s23 = 60.0
    R = CP.reserves([0], [-100], [20], {**ST, "s23_mpa": s23})["hashin"][0][0]
    x = R * -100
    assert (x / (2 * s23)) ** 2 + ((200 / (2 * s23)) ** 2 - 1) * x / 200 + (R * 20 / 80) ** 2 == pytest.approx(1, rel=1e-9)


def test_layup_expand_and_directions():
    lay = _layup([0, 45], 0.1, repeat=2, symmetric=True)
    assert CP.code(CP.expand(lay)) == "[0/45/0/45/45/0/45/0]"
    z = {"type": "cylindrical", "axis": {"origin_mm": [0, 0, 0], "dir": [0, 0, 2]}, "zero": "hoop"}
    n = np.array([[1.0, 0, 0], [0, 1.0, 0]])
    assert CP.ref_directions(z, 5 * n, n) == pytest.approx(np.array([[0, 1, 0], [-1, 0, 0]]))
    with pytest.raises(ValueError, match="几乎垂直于壳面"):
        CP.ref_directions({"type": "vector", "direction": [1, 0, 0]}, 5 * n, n)
    with pytest.raises(ValueError, match="没有定义的材料"):
        CP.expand({**lay, "plies": [{"material": "x", "thickness_mm": 1, "angle_deg": 0}]})


def test_orientation_numbers_fit_in_twenty_characters():
    """CalculiX 每个数只读 20 个字符：6.123e-17 这类写长了会被截断成 0.6"""
    c, s = math.cos(math.pi / 2), math.sin(math.pi / 2)
    line = CP.orientation("O", (c, s, 0), (-s, c, 0)).splitlines()[1]
    assert all(len(x) <= 20 and "e" not in x for x in line.split(","))
    assert [float(x) for x in line.split(",")] == [0, 1, 0, -1, 0, 0]


def test_material_must_be_admissible_and_filled():
    bad = {**UD, "nu12": 4.0}
    with pytest.raises(ValueError, match="nu12 = 4 不成立"):
        CP.check(bad)
    with pytest.raises(ValueError, match="合在一起不成立"):
        CP.check({**UD, "e1_mpa": E2, "nu12": 0.9, "nu13": 0.9, "nu23": 0.9})
    part = {k: v for k, v in UD.items() if k not in ("e3_mpa", "nu13", "nu23", "g13_mpa", "g23_mpa")}
    m, notes = CP.fill(part)
    assert (m["e3_mpa"], m["nu13"], m["nu23"], m["g13_mpa"], m["g23_mpa"]) == (E2, V12, V12, G12, G12)
    assert all(x in notes[0] for x in ("E3 = E2", "G13 = G12", "G23 = G12"))
    with pytest.raises(LookupError, match="缺弹性常数"):
        CP.check(part)


def test_laminate_moduli():
    info = CP.laminate(CP.expand(_layup([45, -45, -45, 45], 0.25)), {"ud": UD})
    A, _B, D = _abd([45, -45, -45, 45], 0.25)
    assert info["ex_mpa"] == pytest.approx(1 / np.linalg.inv(A)[0, 0], rel=1e-6)
    assert info["ex_bending_mpa"] == pytest.approx(12 / np.linalg.inv(D)[0, 0], rel=1e-6)
    assert not info["coupled"] and CP.laminate(CP.expand(_layup([0, 90], 0.5)), {"ud": UD})["coupled"]


@pytest.mark.parametrize(("strength", "reserve", "want"), [
    (ST, 2.0, "pass"), (ST, 0.8, "fail"), ({**ST, "basis": "mean"}, 2.0, "unknown"), ({**ST, "basis": "mean"}, 0.8, "fail"), (None, 2.0, "unknown")])
def test_failure_verdict(strength, reserve, want):
    m = {k: v for k, v in UD.items() if k != "strength"} | ({"strength": strength} if strength else {})
    w = {"ply": 1, "angle_deg": 0, "material": "ud", "value": reserve, "mode": "matrix_tension", "face": "top", "at_mm": [0, 0, 0]}
    assert CP.failure_item({"criterion": "hashin", "rows": [], "worst": {"hashin": w}}, {"ud": m})["verdict"] == want


# ---------- 有限元 ----------

@pytest.mark.parametrize(("t", "el", "size"), [(0.25, "S8R", 8.0), (1.25, "S8R", 8.0), (0.25, "S6", 6.0)])
def test_cross_ply_plate_under_pressure(tmp_path, t, el, size):
    _need_fea()
    a, q, ang = 100.0, 0.01, [0, 90, 90, 0]
    p = _write(tmp_path / "p.step", lambda o: o.addRectangle(0, 0, 0, a, a))
    x0, x1, y0, y1 = _plate_edges(p)
    sup = [_dsp(e, uy_mm=0, uz_mm=0) for e in (x0, x1)] + [_dsp(e, ux_mm=0, uz_mm=0) for e in (y0, y1)]
    d = _shell(p, _layup([0, 90], t, symmetric=True), sup, [{"type": "pressure", "body": "p", "faces": [1], "value_mpa": q}],
               [{"id": "s", "type": "static"}], size, el)
    s, ref = d["steps"][0], _navier_fsdt(a, ang, t, q)
    record((f"铺层方板中点挠度（板厚/边长 {4 * t / a:g}，{el}）", f"laminated plate deflection (t/a {4 * t / a:g}, {el})"), s["u_max_mm"], ref, tol=0.01,
           formula="Navier 级数，含一阶剪切变形")
    assert s["u_max_mm"] == pytest.approx(ref, rel=0.01)
    assert d["laminate"]["code"] == "[0/90/90/0]" and d["laminate"]["thickness_mm"] == pytest.approx(4 * t)
    rows = s["plies"]["rows"]
    assert [r["angle_deg"] for r in rows] == ang
    if t == 0.25:                                                        # 外层沿纤维应力 = Q·κ·z（板中点）
        D = _abd(ang, t)[2]
        kx = ky = 0.0
        for i in range(1, 60, 2):
            for j in range(1, 60, 2):
                al, be = i * math.pi / a, j * math.pi / a
                w = 16 * q / (math.pi ** 2 * i * j) / (D[0, 0] * al ** 4 + 2 * (D[0, 1] + 2 * D[2, 2]) * al ** 2 * be ** 2 + D[1, 1] * be ** 4)
                k = math.sin(i * math.pi / 2) * math.sin(j * math.pi / 2)
                kx, ky = kx + w * al ** 2 * k, ky + w * be ** 2 * k
        s1 = (_qbar(0)[0, 0] * kx + _qbar(0)[0, 1] * ky) * 2 * t
        tol = 0.02 if el == "S8R" else 0.03
        record((f"铺层方板外层沿纤维应力（{el}）", f"outer-ply fibre stress ({el})"), rows[0]["s1_max_mpa"], s1, tol=tol, formula="Q·κ·z")
        assert rows[0]["s1_max_mpa"] == pytest.approx(s1, rel=tol) and rows[3]["s1_min_mpa"] == pytest.approx(-s1, rel=tol)   # 往下压：下层受拉、上层受压


def test_angle_ply_tension_ply_stress(tmp_path, monkeypatch):
    _need_fea()
    ang, t = [45, -45, -45, 45], 0.25
    p = _write(tmp_path / "s.step", lambda o: o.addRectangle(0, 0, 0, 200, 20))
    x0, x1, y0, _y1 = _plate_edges(p)
    sup = [_dsp(x0, ux_mm=0), _dsp(x1, ux_mm=0.2), {"type": "displacement", "body": "p", "faces": [1], "uz_mm": 0}, _dsp(y0, uy_mm=0)]
    # y0 锁住横向、y1 自由：横向均匀收缩，和自由拉伸的应力一样（正负 45° 成对，没有拉剪耦合）
    cap = {}
    real = CP.ply_stress
    monkeypatch.setattr(CP, "ply_stress", lambda *a: cap.setdefault("S", real(*a)))
    _shell(p, _layup(ang, t), sup, [], [{"id": "s", "type": "static"}], 5.0)
    got = np.median(cap["S"][:, 0].reshape(-1, 3), axis=0)                # 中间区域；自由边附近有层间剪切的边缘效应
    A = _abd(ang, t)[0]
    e = np.linalg.inv(A) @ [0.001 / np.linalg.inv(A)[0, 0], 0, 0]
    sx = _qbar(45) @ e
    ref = [(sx[0] + sx[1]) / 2 + sx[2], (sx[0] + sx[1]) / 2 - sx[2], (sx[1] - sx[0]) / 2]
    for v, w, k, nm in zip(got, ref, ("s1", "s2", "t12"), ("沿纤维", "横向", "剪切"), strict=True):
        record((f"±45° 拉伸 {nm}应力", f"±45 tension ply stress {k}"), v, w, tol=0.01, formula="经典层合板理论")
        assert v == pytest.approx(w, rel=0.01)


@pytest.mark.parametrize("large", [False, True])
def test_unsymmetric_coupling(tmp_path, monkeypatch, large):
    _need_fea()
    ang, t, L = [0, 90], 0.5, 100.0
    p = _write(tmp_path / "u.step", lambda o: o.addRectangle(0, 0, 0, L, 10))
    x0, x1, _y0, _y1 = _plate_edges(p)
    f = 0.01 if large else 10.0                                          # 大变形只在载荷很小时与线性解一致
    args = (p, _layup(ang, t), [{"type": "fixed", "body": "p", "edges": [x0]}],
            [{"type": "force", "body": "p", "edges": [x1], "vector_n": [f, 0, 0]}], [{"id": "s", "type": "static", "large_deformation": large}], 2.5)
    d = _shell(*args)
    A, B, D = _abd(ang, t)
    k = np.linalg.inv(np.block([[A, B], [B, D]]))[3, 0] * f / 10
    s = d["steps"][0]
    ref = abs(k) * L ** 2 / 2
    record((f"[0/90] 拉伸带出的挠度（{'大变形' if large else '小变形'}）", f"[0/90] extension-bending deflection ({'large' if large else 'small'})"),
           s["u_max_mm"], ref, tol=0.01, formula="κ·L²/2，κ 取自 ABD 逆阵")
    assert s["u_max_mm"] == pytest.approx(ref, rel=0.01)
    if large:
        assert s["nonlinear"]["completed"] and s["nonlinear"]["history"][-1]["load_fraction"] == 1
        from analysis.fea import structural as SS  # 写出量超限时另跑一遍：结果一样

        monkeypatch.setattr(SS, "FIELD_LINES_MAX", 1)
        again = _shell(*args)["steps"][0]
        assert again["plies"]["rows"] == s["plies"]["rows"] and again["vm_max_mpa"] == s["vm_max_mpa"] and again["nonlinear"]["history"] == s["nonlinear"]["history"]
    assert any("不对称" in x for x in d["laminate"]["notes"])


def test_laminate_buckling(tmp_path):
    _need_fea()
    ang, t, a = [0, 90, 90, 0], 0.25, 100.0
    p = _write(tmp_path / "b.step", lambda o: o.addRectangle(0, 0, 0, a, a))
    x0, x1, y0, y1 = _plate_edges(p)
    sup = [_dsp(x0, ux_mm=0, uz_mm=0), _dsp(x1, uz_mm=0), _dsp(y0, uy_mm=0, uz_mm=0), _dsp(y1, uz_mm=0)]
    d = _shell(p, _layup(ang, t), sup, [{"type": "force", "body": "p", "edges": [x1], "vector_n": [-a, 0, 0]}],
               [{"id": "b", "type": "buckling", "n_modes": 2}, {"id": "s", "type": "static"}], 8.0)
    D = _abd(ang, t)[2]
    ref = min((math.pi / a) ** 2 * (D[0, 0] * m ** 2 + 2 * (D[0, 1] + 2 * D[2, 2]) + D[1, 1] / m ** 2) for m in range(1, 6))
    got = d["steps"][0]["load_factors"][0]
    record(("铺层板单向受压屈曲", "laminated plate buckling"), got, ref, tol=0.02, formula="(π/a)²[D11m² + 2(D12+2D66) + D22/m²]")
    assert got == pytest.approx(ref, rel=0.02) and "_shapes" not in d["steps"][0]


ROOF = [("isotropic", {"thickness_mm": 12.7}, None, 0.7421 * 3000), ("90/0/90", {}, [0, 90, 0], 0.5970 * 3000), ("0/90/0", {}, [90, 0, 90], 0.3618 * 3000)]


@pytest.mark.parametrize(("name", "body", "ang", "ref"), ROOF, ids=[x[0] for x in ROOF])
def test_cylindrical_roof_limit_load(tmp_path, monkeypatch, name, body, ang, ref):
    """四分之一扁圆柱壳，顶点给定位移：第一个载荷极值。文献的角度从直母线量起，本题 0° 沿环向，所以互换"""
    _need_fea()
    R, L, th = 2540.0, 254.0, 0.1

    def geo(o):
        q = [o.addPoint(R * math.sin(a), 0, R * math.cos(a) - R) for a in (0, th)]
        o.extrude([(1, o.addCircleArc(q[0], o.addPoint(0, 0, -R), q[1]))], 0, L, 0)

    p = _write(tmp_path / "r.step", geo)
    import tempfile

    from analysis.common import materials
    from analysis.fea.geometry import _LOCK, _gmsh, load_step

    with _LOCK, tempfile.TemporaryDirectory() as tmp:
        g = _gmsh()
        load_step(g, str(p), tmp, require_solid=False)
        c = {t: g.model.occ.getCenterOfMass(1, t) for _d, t in g.model.getEntities(1)}
        apex = min((t for _d, t in g.model.getEntities(0)), key=lambda t: math.dist(g.model.getValue(0, t, []), (0, 0, 0)))
    top, hinge = min(c, key=lambda t: c[t][0]), max(c, key=lambda t: c[t][0])
    mid = min(c, key=lambda t: c[t][1])
    if ang:
        m = {"name": "示例层", "e1_mpa": 3300, "e2_mpa": 1100, "nu12": 0.25, "g12_mpa": 660, "e3_mpa": 1100, "nu13": 0.25, "nu23": 0.25,
             "g13_mpa": 660, "g23_mpa": 440, "source": "Sze 等 2004"}
        lay = _layup(ang, 12.7 / 3, m)
    else:
        lay = None
        real = materials.get
        monkeypatch.setattr(materials, "get", lambda i: {**real("6061-T6"), "elastic_modulus_mpa": 3102.75, "poisson_ratio": 0.3} if i == "ROOF" else real(i))
        body = {**body, "material": "ROOF"}
    sup = [{"type": "symmetry", "body": "p", "edges": [top]}, {"type": "symmetry", "body": "p", "edges": [mid]},
           _dsp(hinge, ux_mm=0, uy_mm=0, uz_mm=0), {"type": "displacement", "body": "p", "vertices": [apex], "uz_mm": -30}]
    s = _shell(p, lay, sup, [], [{"id": "s", "type": "static", "large_deformation": True}], 32.0, **body)["steps"][0]
    assert s["nonlinear"]["completed"]
    got = 4 * s["nonlinear"]["peak"]["force_n"]
    record((f"扁圆柱壳失稳顶点（{name}）", f"cylindrical roof limit load ({name})"), got, ref, tol=0.02, formula="Sze 等 2004 表 9")
    assert got == pytest.approx(ref, rel=0.02)


@pytest.mark.parametrize("el", ["S8R", "S6"])
def test_ply_stress_follows_large_rotation(tmp_path, monkeypatch, el):
    """悬臂条压弯到自由端转过约 50°：任一截面外层的纤维应力 = 弯矩 / 抗弯截面系数 ± 轴力 / 面积，弯矩、轴力按变形后的位置静力平衡。
    CalculiX 的局部坐标不跟着转，不修正时中段会少报一半"""
    _need_fea()
    L, b, h, F = 100.0, 10.0, 1.0, 30.0
    p = _write(tmp_path / "c.step", lambda o: o.addRectangle(0, 0, 0, L, b))
    x0, x1, _a, _b = _plate_edges(p)
    cap = {}
    real = CP.ply_stress

    def spy(frd, stress, PX, elems, P, zero, plies, U=None):
        cap.update(elems=elems, P=P, U=U, S=real(frd, stress, PX, elems, P, zero, plies, U), raw=real(frd, stress, PX, elems, P, zero, plies))
        return cap["S"]

    monkeypatch.setattr(CP, "ply_stress", spy)
    _shell(p, _layup([0, 0], h / 2), [{"type": "fixed", "body": "p", "edges": [x0]}],
           [{"type": "force", "body": "p", "edges": [x1], "vector_n": [0, 0, F]}], [{"id": "s", "type": "static", "large_deformation": True}], 4.0, el)
    P, U = cap["P"], cap["U"]
    X, Z = np.array([P[n][0] for n in U]), {}
    for n, u in U.items():
        Z.setdefault(round(P[n][0], 6), []).append((P[n][0] + u[0], u[2]))
    xs = np.array(sorted(Z))
    cur = np.array([np.mean(Z[x], axis=0) for x in xs])
    assert cur[-1, 1] > 0.5 * L and X.max() == pytest.approx(L)
    got, ref, raw = [], [], []
    for i, (_e, nd) in enumerate(cap["elems"]):
        c = np.mean([P[n] for n in nd], axis=0)
        if not 40 < c[0] < 60:
            continue
        xc = np.interp(c[0], xs, cur[:, 0])
        d = [np.interp(c[0] + 2, xs, cur[:, k]) - np.interp(c[0] - 2, xs, cur[:, k]) for k in (0, 1)]
        th = math.atan2(d[1], d[0])
        ref.append(F * (cur[-1, 0] - xc) * 6 / (b * h * h) + F * math.sin(th) / (b * h))
        got.append(cap["S"][i, 0, 0, :, 0].mean())
        raw.append(cap["raw"][i, 0, 0, :, 0].mean())
    g, w = float(np.mean(got)), float(np.mean(ref))
    record((f"大转角后的纤维应力（{el}）", f"fibre stress after large rotation ({el})"), g, w, tol=0.02, formula="M/W + N/A，按变形后的位置")
    assert g == pytest.approx(w, rel=0.02) and abs(float(np.mean(raw)) / w - 1) > 0.2


@pytest.mark.parametrize("el", ["S8R", "S6"])
def test_thick_layup_with_many_plies(tmp_path, el):
    """48 层：CalculiX 逐积分点打印时超过约 100 个积分点就崩溃，所以各层应力从结果文件取。同一块板分成 4 层和 48 层，结果应相同"""
    _need_fea()
    p = _write(tmp_path / "m.step", lambda o: o.addRectangle(0, 0, 0, 100, 100))
    x0, x1, y0, y1 = _plate_edges(p)
    sup = [_dsp(e, uy_mm=0, uz_mm=0) for e in (x0, x1)] + [_dsp(e, ux_mm=0, uz_mm=0) for e in (y0, y1)]
    ld = [{"type": "pressure", "body": "p", "faces": [1], "value_mpa": 0.01}]
    few = _shell(p, _layup([0, 90, 90, 0], 0.6), sup, ld, [{"id": "s", "type": "static"}], 20.0, el)["steps"][0]
    many = _shell(p, _layup([a for a in (0, 90, 90, 0) for _ in range(12)], 0.05), sup, ld, [{"id": "s", "type": "static"}], 20.0, el)["steps"][0]
    assert many["u_max_mm"] == pytest.approx(few["u_max_mm"], rel=2e-3) and len(many["plies"]["rows"]) == 48
    assert many["plies"]["rows"][0]["s1_max_mpa"] == pytest.approx(few["plies"]["rows"][0]["s1_max_mpa"], rel=5e-3)
    assert many["plies"]["worst"]["hashin"]["ply"] == 1
