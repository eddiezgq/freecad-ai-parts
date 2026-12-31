"""三维拓扑优化（细则-F21，ADR-0355）：优化器对公开值、对有限差分、对梁理论；映射、变回实体、核查；拒算。"""

from __future__ import annotations

import copy
import math

import numpy as np
import pytest

from analysis.common.solvers import find_ccx
from analysis.fea.topology import core, form, model, smooth, solid
from analysis.fea.topology import study as T
from tests.test_fea_bench import _need_fea, _write

# 三维 Michell 悬臂（高 2、宽 1、厚 1/4，底边固定，顶边中间五分之一受横向力）：Φ = c·E·f·L / (2F²)，96×48×12 格的公开值
# 来源：SimScale 验证题“Topology Optimization”所引文献值（细则-F21 第四节）
PHI = {0.50: 55.14, 0.15: 51.38}


def _box(n, face_fixed=0):
    J, K = np.meshgrid(np.arange(n[1] + 1), np.arange(n[2] + 1), indexing="ij")
    fixed = np.zeros(3 * int(np.prod([v + 1 for v in n])), bool)
    root = core.node_id(n, face_fixed, J, K).ravel()
    for d in range(3):
        fixed[3 * root + d] = True
    return fixed, J, K


def _michell(m):
    n = (2 * m, m, m // 4)
    fixed, J, K = _box(n)
    w = np.zeros((m + 1, n[2] + 1))
    for j in range(m):
        a, b = max(j, 0.4 * m), min(j + 1, 0.6 * m)
        if b <= a + 1e-9:
            continue
        t, L = (a + b) / 2 - j, b - a
        for k in range(n[2]):
            for jj, ww in ((j, 1 - t), (j + 1, t)):
                w[jj, k] += ww * L / 2
                w[jj, k + 1] += ww * L / 2
    f = np.zeros(len(fixed))
    f[3 * core.node_id(n, n[0], J, K).ravel() + 1] = (w / w.sum()).ravel()
    keep = np.zeros(n, bool)
    keep[-1, int(0.4 * m + 1e-9):int(np.ceil(0.6 * m - 1e-9))] = True
    return core.Problem(n, (1, 1, 1), np.ones(n, bool), keep, fixed, [(1.0, f)], 1.2)


# ---------------------------------------------------------------- 优化器

def test_element_has_six_rigid_modes_and_is_symmetric():
    K = core.hex_stiffness((1.0, 2.0, 0.5), 0.3)
    w = np.linalg.eigvalsh(K)
    assert np.allclose(K, K.T) and (np.abs(w[:6]) < 1e-12).all() and w[6] > 1e-3


def test_beam_deflection_matches_theory():
    """200×20×20 悬臂端部受力：δ = FL³/(3EI) + 1.2FL/(GA)，长方体格子（三向边长不同）"""
    n, size = (80, 16, 16), (2.5, 1.25, 1.25)
    fixed, J, K = _box(n)
    f = np.zeros(len(fixed))
    tip = core.node_id(n, n[0], J, K).ravel()
    w = np.outer(*(np.where((np.arange(17) % 16) == 0, 0.5, 1.0),) * 2).ravel()
    f[3 * tip + 2] = -100 * w / w.sum()
    s = core.Solver(n, size, 0.3, fixed)
    s.set(np.full(n, 210000.0))
    u, _k, e = s.solve(f, tol=1e-8)
    I, A, G = 20 ** 4 / 12, 400.0, 210000 / 2.6
    assert e <= 1e-8
    assert -u[3 * tip + 2].mean() == pytest.approx(100 * 200 ** 3 / (3 * 210000 * I) + 1.2 * 100 * 200 / (G * A), rel=0.03)


def test_solver_matches_a_direct_solution():
    """多重网格共轭梯度对直接法：材料强弱相差一百万倍、有斜方向约束"""
    import scipy.sparse as sp
    import scipy.sparse.linalg as sl

    n = (8, 4, 4)
    fixed, _J, _K = _box(n)
    rng = np.random.default_rng(1)
    E = np.where(rng.random(n) < 0.3, 1e-6, 1.0)
    d = np.array([0.0, math.sqrt(0.5), math.sqrt(0.5)])
    skew = [(int(core.node_id(n, 8, 2, k)), d) for k in range(5)]
    f = rng.random(len(fixed)) * ~fixed
    s = core.Solver(n, (1, 1, 1), 0.3, fixed, skew)
    s.set(E)
    u, _k, _e = s.solve(f, tol=1e-10, most=3000)
    L = s.L[0]
    K = sp.csc_matrix(((E.ravel()[:, None, None] * s.ke).ravel(), (np.repeat(L.ed, 24, 1).ravel(), np.tile(L.ed, (1, 24)).ravel())))
    C = sp.lil_matrix((len(skew), len(f)))
    for i, (node, v) in enumerate(skew):
        C[i, 3 * node:3 * node + 3] = v
    ff = np.flatnonzero(~fixed)
    KKT = sp.bmat([[K[ff][:, ff], C.tocsc()[:, ff].T], [C.tocsc()[:, ff], None]]).tocsc()
    ref = sl.spsolve(KKT, np.r_[f[ff], np.zeros(len(skew))])[:len(ff)]
    assert float(f[ff] @ u[ff]) == pytest.approx(float(f[ff] @ ref), rel=1e-5)
    assert max(abs(float(u[3 * i:3 * i + 3] @ v)) for i, v in skew) < 1e-9 * np.abs(u).max()


def test_slope_matches_finite_difference():
    p = _michell(8)
    rng = np.random.default_rng(0)
    x = np.where(p.keep, 1.0, 0.3 + 0.4 * rng.random(p.n))
    beta, pen = 4, 3.0

    def c(x):
        return p.energy(p.density(x, beta), pen, 1e-10)[0]
    _c, dc, _e, _r = p.energy(p.density(x, beta), pen, 1e-10)
    g = p.filter.back(dc * core.project_slope(p.filter.forward(x), beta) * p.design)
    for at in ((3, 4, 1), (10, 2, 0), (15, 1, 1)):
        h = np.zeros(p.n)
        h[at] = 1e-4
        assert g[at] == pytest.approx((c(x + h) - c(x - h)) / 2e-4, rel=0.01)


@pytest.mark.parametrize("ratio", sorted(PHI))
def test_michell_cantilever_matches_published_values(ratio):
    p = _michell(48)
    r = p.optimize(ratio)
    k = ratio * 48 / 2
    assert r["energy"] * k == pytest.approx(PHI[ratio], rel=0.05)
    assert r["bound"] * k < PHI[ratio] and r["grey"] < 0.05 and r["ratio"] == pytest.approx(ratio, abs=2e-3)


def test_too_little_material_is_refused():
    p = _michell(8)
    with pytest.raises(ValueError, match="保留区"):
        p.optimize(float(p.keep.sum() / p.active.sum()) * 0.9)


# ---------------------------------------------------------------- 映射、实体

def _bracket(path):
    """毛坯支架 60×30×40：左端面固定，右端 φ12 轴孔受力"""
    return _write(path, lambda o: o.cut([(3, o.addBox(0, 0, 0, 60, 30, 40))], [(3, o.addCylinder(50, -1, 20, 0, 32, 0, 6))]))


def _spec(step, **kw):
    from analysis.fea import geometry

    F, _ = geometry.faces(step)
    bore = [f["id"] for f in F if f["kind"] == "cylinder"]
    left = [f["id"] for f in F if f["kind"] == "plane" and abs(f["center"][0]) < 1e-6]
    study = {"format": "fea-study/1", "name": "支架", "bodies": [{"id": "b", "step_path": str(step), "material": "6061-T6"}],
             "supports": [{"type": "fixed", "body": "b", "faces": left}],
             "load_cases": [{"id": "down", "kind": "operating"}, {"id": "side", "kind": "operating"}],
             "loads": [{"type": "bearing_load", "body": "b", "faces": bore, "force_n": [0, 0, -1500], "axis": {"origin_mm": [50, 0, 20], "dir": [0, 1, 0]}, "case": "down"},
                       {"type": "force", "body": "b", "faces": bore, "vector_n": [0, 300, 0], "case": "side"}],
             "steps": [{"id": "s", "type": "static"}]}
    return {"format": "fea-topology/1", "name": "支架减重", "study": study, "volume_ratios": [0.4], "min_size_mm": 6, **kw}


def _built(step, spec):
    inner, mat = T._inner(spec["study"])
    return model.build(spec["study"], inner, spec, find_ccx()), inner, mat


def test_grid_model_has_the_same_load_volume_and_stiffness(tmp_path):
    """格子上的合力、合力矩与给定的相等；体积、应变能对正式有限元"""
    _need_fea()
    s = _spec(_bracket(tmp_path / "b.step"))
    M, inner, mat = _built(None, s)
    assert M["active"].sum() * np.prod(M["size"]) == pytest.approx(M["volume_mm3"], rel=0.02)
    want = {"down": ([0, 0, -1500], [-1500 * 15, 1500 * 50, 0]), "side": ([0, 300, 0], [-300 * 20, 0, 300 * 50])}
    for c in M["cases"]:
        f = c["f"].reshape(-1, 3)
        F, m = want[c["id"]]
        assert np.allclose(f.sum(0), F, atol=0.5) and np.allclose(np.cross(M["nodes"], f).sum(0), m, atol=30)
    p = core.Problem(M["n"], M["size"], M["active"], M["keep"], M["fixed"], [(1.0, c["f"]) for c in M["cases"]], 6.0, mat["poisson_ratio"], M["skew"])
    got = p.energy(M["active"].astype(float), 1.0, 1e-6)[2]
    ref = T._by_case(s["study"], inner, find_ccx(), 3.0)
    for c, e in zip(M["cases"], got):
        assert e / mat["elastic_modulus_mpa"] == pytest.approx(ref[c["id"]], rel=0.05)


def test_fill_measures_partial_cells():
    """半格的方块、斜面：比例按体积算"""
    q = np.array([[0, 0, 0], [3, 0, 0], [0, 3, 0], [0, 0, 3]], float)               # 四面体，体积 4.5
    t = q[np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])]
    assert model.fill(t, (3, 3, 3), (1, 1, 1), np.zeros(3), 8).sum() == pytest.approx(4.5, rel=0.02)


def _fake(n=(16, 8, 8)):
    """不用求解器的假模型：一个 16×8×8 的方块，两端保留"""
    keep = np.zeros(n, bool)
    keep[:2], keep[-2:] = True, True
    return {"active": np.ones(n, bool), "keep": keep, "n": n, "size": (1.0, 1.0, 1.0), "origin": np.zeros(3), "fraction": np.ones(n), "bbox": [0, 0, 0, *n]}


def test_a_broken_link_is_noticed():
    M = _fake()
    rho = np.zeros(M["n"])
    rho[:, 2:6, 2:6] = 1
    rho[M["keep"]] = 1
    assert solid.largest_piece(M, rho)[1]["keep_connected"]
    rho[8] = 0
    assert not solid.largest_piece(M, rho)[1]["keep_connected"]


def test_an_island_is_removed():
    M = _fake()
    rho = np.zeros(M["n"])
    rho[:, 3:5, 3:5] = 1
    rho[M["keep"]] = 1
    rho[7:9, 0, 0] = 1
    out, info = solid.largest_piece(M, rho)
    assert info["pieces"] == 2 and info["keep_connected"] and out[7, 0, 0] == 0 and out[7, 3, 3] == 1


def _slab(a, b):
    a, b = np.array(a, float), np.array(b, float)
    p = a + np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]]) * (b - a)
    return p, np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])


@pytest.mark.parametrize("w", [4.0, 6.0, 9.0])
def test_thickness_of_a_known_web(w):
    """已知厚度的腹板：直角边不算薄处；误差不到半格"""
    M = {"active": np.ones((40, 20, 20), bool), "n": (40, 20, 20), "size": (1.5, 1.5, 1.5), "origin": np.zeros(3)}
    assert solid.thickness(M, *_slab((0, 9 - w / 2, 0), (60, 9 + w / 2, 30))) == pytest.approx(w, abs=0.75)


def test_kept_wall_is_not_measured_as_thin():
    """保留区多厚由人定：安装孔周围只留 4 mm 不该让“最小壁厚 10 mm”判未知（12-28 界面验收时发现，修之前红）"""
    M = {"active": np.ones((40, 20, 20), bool), "n": (40, 20, 20), "size": (1.5, 1.5, 1.5), "origin": np.zeros(3), "keep": np.zeros((40, 20, 20), bool)}
    shape = _slab((0, 7, 0), (60, 11, 30))
    assert solid.thickness(M, *shape) == pytest.approx(4, abs=0.75)
    M["keep"][:, 4:8] = True
    assert solid.thickness(M, *shape) == math.inf


def test_thin_members_are_dropped_and_thick_ones_kept():
    M = _fake((32, 20, 20))
    rho = np.zeros(M["n"])
    rho[:, 2:12, 5:15] = 1                                        # 10 格厚
    rho[:, 16:18, 5:15] = 1                                       # 2 格薄
    rho[M["keep"]] = 1
    out, gone = solid.drop_thin(M, rho, 6.0)
    assert out[16, 7, 10] == 1 and out[16, 16:18, 10].max() == 0 and out[M["keep"]].min() == 1 and 0.1 < gone < 0.25


def test_no_skin_is_left_after_rounding():
    """两块之间连着一层密度刚好在分界值上下的薄皮：抹匀后要么够厚、要么没有（留着会让最大应力随网格一直涨）"""
    M = _fake((32, 20, 20))
    rho = np.zeros(M["n"])
    rho[:, 2:9, 2:18] = 1
    rho[:, 13:19, 2:18] = 1
    rho[12:20, 9:13, 2:18] = 0.52
    rho[M["keep"]] = 1
    v, pad = solid._extend(M, rho)
    held = np.pad(~M["active"] | M["keep"], pad, constant_values=True) & (v >= 0.5)
    share = float((v >= 0.5).mean())
    w = solid._tidy(v, held, M["size"], 1.2, 5.0, share)
    on = w >= np.quantile(w, 1 - share)
    left = on & ~solid._rolls(on, 5.0, M["size"]) & ~held
    assert left.sum() <= 1e-3 * on.sum()


def test_concave_edges_from_the_surface_mesh_match_the_old_way(tmp_path, monkeypatch):
    """面多时改用表面三角形判凹棱：结果与逐面问几何内核相同"""
    from analysis.fea import geometry

    p = _write(tmp_path / "s.step", lambda o: o.cut([(3, o.addBox(0, 0, 0, 60, 40, 20))], [(3, o.addBox(20, 10, 10, 20, 20, 20)), (3, o.addCylinder(50, 20, -1, 0, 0, 30, 5))]))
    old = geometry.concave_edges(p)
    monkeypatch.setattr(geometry, "MANY_FACES", 0)
    assert geometry.concave_edges(p) == old and len(old) == 8


def test_filter_equals_direct_convolution():
    from scipy.ndimage import convolve

    rng = np.random.default_rng(0)
    a, size = rng.random((14, 9, 11)) > 0.2, (1.0, 1.1, 0.9)
    x, f = rng.random(a.shape), core.Filter(a, 3.3, size)
    g = np.meshgrid(*(np.arange(-4, 5) * s for s in size), indexing="ij")
    h = np.maximum(0, 3.3 - np.sqrt(sum(q * q for q in g)))
    want = convolve(x * a, h, mode="constant") / np.maximum(convolve(a * 1.0, h, mode="constant"), 1e-12) * a
    assert np.allclose(f.forward(x), want, atol=1e-12)


def test_surface_is_closed_and_points_outward():
    """球：每条棱正好两个面片，体积为正、接近理论值"""
    g = np.stack(np.meshgrid(*(np.arange(24),) * 3, indexing="ij"), -1) - 11.5
    v = 1 / (1 + np.exp(2 * (np.linalg.norm(g, axis=-1) - 8)))
    p, t = solid.surface(v, 0.5)
    e = np.sort(np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), 1)
    assert (np.unique(e, axis=0, return_counts=True)[1] == 2).all()
    assert solid.volume_of(solid.smooth(p, t), t) == pytest.approx(4 / 3 * math.pi * 8 ** 3, rel=0.03)


def test_pinched_edges_are_filled():
    """两块只靠一条棱相连：取出来的表面仍然每条棱两个面片"""
    v = np.zeros((10, 10, 10))
    v[2:5, 2:5, 2:8] = 1
    v[5:8, 5:8, 2:8] = 1
    _p, t = solid.surface(v, 0.5)
    e = np.sort(np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), 1)
    assert (np.unique(e, axis=0, return_counts=True)[1] == 2).all()


def test_a_wrong_volume_never_becomes_a_part(tmp_path, monkeypatch):
    """预研里拼出过两倍体积的实体：体积对不上就不给"""
    _need_fea()
    s = _spec(_bracket(tmp_path / "b.step"))
    M, _i, _m = _built(None, s)
    rho = M["keep"] | (M["active"] & (np.arange(M["n"][1])[None, :, None] < M["n"][1] // 2))
    want = float((rho * M["fraction"]).sum() * np.prod(M["size"]))
    p, t, _iso, _v, _f = solid.shape(M, rho.astype(float), want)
    got = solid.write_step(M, p, t, tmp_path / "o.step")
    assert got["solids"] == 1 and got["volume_mm3"] == pytest.approx(want, rel=0.03)
    with pytest.raises(solid.SolidFailed):
        solid.write_step({**M, "step_path": M["step_path"]}, p + 1000, t, tmp_path / "far.step")           # 完全不相交


def _ball(tmp_path, r=10.0, step=2.5):
    """小平面拼成的球，旁边带光滑面"""
    from analysis.fea.geometry import _LOCK, _gmsh

    n = 14
    g = np.stack(np.meshgrid(*((np.arange(n) - (n - 1) / 2) * step,) * 3, indexing="ij"), -1)
    v = 0.5 - 0.05 * (np.linalg.norm(g, axis=-1) - r)
    base = np.full(3, -(n - 1) / 2 * step)
    f = smooth.Field(v, base, np.full(3, step), 0.5)
    p, t = solid.surface(v, 0.5)
    p = f.pull(p * step + base)
    out = tmp_path / "ball.step"
    with _LOCK:
        gmsh = _gmsh()
        gmsh.clear()
        gmsh.model.add("ball")
        occ = gmsh.model.occ
        P, L = [occ.addPoint(*map(float, q)) for q in p], {}

        def edge(a, b):
            k = (min(a, b), max(a, b))
            L.setdefault(k, None)
            L[k] = L[k] or occ.addLine(P[k[0]], P[k[1]])
            return L[k] if a < b else -L[k]
        occ.addVolume([occ.addSurfaceLoop([occ.addPlaneSurface([occ.addCurveLoop([edge(a, b), edge(b, c), edge(c, a)])]) for a, b, c in t.tolist()])])
        occ.synchronize()
        gmsh.write(str(out))
    smooth.save(out, f)
    return out, f, r


def test_nodes_land_on_the_smooth_surface(tmp_path):
    """小平面拼的球：挪过之后表面节点都在球面上，没有翻转单元，体积回到球的体积"""
    from analysis.fea import solve
    from analysis.fea.geometry import _LOCK, _gmsh, load_step

    out, _f, r = _ball(tmp_path)
    with _LOCK:
        gmsh = _gmsh()
        load_step(gmsh, str(out), str(tmp_path))
        _n, _x, tets = solve.mesh(gmsh, 2.0, (), 10 ** 6)
        ids, x, tets, info = smooth.move(gmsh, smooth.load(out), tets)
        q = solve.quality(gmsh)
        skin = np.unique(np.concatenate([np.asarray(e) for _, s in gmsh.model.getEntities(2) for e in gmsh.model.mesh.getElements(2, s)[2]])).astype(int)
        at = {int(i): k for k, i in enumerate(ids)}
        n_tri = sum(len(e) for _, s in gmsh.model.getEntities(2) for e in gmsh.model.mesh.getElements(2, s)[1])
    d = np.abs(np.linalg.norm(x[[at[i] for i in skin]], axis=1) - r)
    assert info["moved"] > 100 and np.quantile(d, 0.98) < 0.05 and q["inverted"] == 0
    X = x[np.vectorize(at.get)(np.asarray(tets)[:, :4].astype(int))]
    vol = np.einsum("ij,ij->i", X[:, 1] - X[:, 0], np.cross(X[:, 2] - X[:, 0], X[:, 3] - X[:, 0])).sum() / 6
    assert vol == pytest.approx(4 / 3 * math.pi * r ** 3, rel=0.03)
    # 删掉压扁的单元之后，表面仍然封闭：每个面要么两边都有单元，要么在表面上
    sides = np.sort(np.concatenate([np.asarray(tets)[:, list(c)] for c in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))]), 1)
    assert (np.unique(sides, axis=0, return_counts=True)[1] == 1).sum() == n_tri


def test_smooth_surface_belongs_to_one_step_file_only(tmp_path):
    """STEP 换了一份，旁边的光滑面就不认"""
    out, _f, _r = _ball(tmp_path)
    assert smooth.load(out) is not None
    out.write_text(out.read_text() + "\n")
    assert smooth.load(out) is None


# ---------------------------------------------------------------- 拒算

@pytest.mark.parametrize("change,why", [
    (lambda s: s["study"]["loads"].append({"type": "gravity", "body": "b", "acceleration_m_s2": [0, 0, -9.81], "case": "down"}), "随"),
    (lambda s: s["study"]["bodies"][0].update(plasticity={"model": "perfectly_plastic"}), "塑性"),
    (lambda s: s["study"].update(steps=[{"id": "m", "type": "modal"}]), "静力"),
    (lambda s: s.update(min_size_mm=-1), "格式"),
])
def test_unsupported_requests_are_refused(tmp_path, change, why):
    _need_fea()
    s = copy.deepcopy(_spec(_bracket(tmp_path / "b.step")))
    change(s)
    with pytest.raises((model.TopologyInvalid, ValueError), match=why):
        T.validate(s)


def test_impossibly_fine_grid_is_refused():
    with pytest.raises(model.TopologyInvalid, match="最小壁厚"):
        model.grid([0, 0, 0, 500, 500, 500], 2.0)


def test_whole_flow_gives_a_part_but_no_strength_verdict_without_verification(tmp_path):
    """从算例到实体走一遍（少迭代几步，不复核）：给出 STEP、光滑面、各项核查；没复核就判未知"""
    _need_fea()
    from analysis import fea

    r = fea.run_topology(_spec(_bracket(tmp_path / "b.step"), verify=False, max_iterations=130, volume_ratios=[0.5]), tmp_path / "out")
    assert r["status"] == "ok", r["messages"]
    d = r["data"]["designs"][0]
    names = {i["name"]: i["verdict"] for i in d["trust"]["items"]}
    assert names["格子模型"] == "pass" and names["连通"] == "pass" and names["体积"] == "pass" and names["复核"] == "unknown"
    assert d["trust"]["verdict"] != "pass" and d["volume_mm3"] == pytest.approx(0.5 * r["data"]["original"]["volume_mm3"], rel=0.03)
    assert smooth.load(d["step_path"]) is not None


# ---------------------------------------------------------------- 制造约束

def _beam(n=(24, 8, 8), manufacturing=None, load=2):
    """悬臂：左端固定，右端面中间一条受 load 方向的力；两端各一格保留"""
    fixed, _J, _K = _box(n)
    f = np.zeros(len(fixed))
    f[3 * core.node_id(n, n[0], np.arange(n[1] + 1), n[2] // 2) + load] = -1 / (n[1] + 1)
    keep = np.zeros(n, bool)
    keep[-1, :, n[2] // 2 - 1:n[2] // 2 + 1] = True
    act = np.ones(n, bool)
    fm = form.Form(manufacturing, act, (1.0, 1.0, 1.0), np.zeros(3), [0, 0, 0, *n])
    return core.Problem(n, (1, 1, 1), act, fm.widen(keep), fixed, [(1.0, f)], 2.0, form=fm)


@pytest.mark.parametrize("m", [{"access": ["+z"]}, {"access": ["-y", "+y"]}, {"symmetry": [{"normal": "y"}]}, {"uniform_along": "y"}])
def test_constrained_slope_matches_finite_difference(m):
    p = _beam((8, 6, 6), m)
    rng = np.random.default_rng(3)
    x = p.tie(np.where(p.keep, 1.0, 0.05 + 0.2 * rng.random(p.n)))
    x[p.keep] = 1.0
    _c, dc, _e, _r = p.energy(p.density(x, 2), 3.0, 1e-10)
    g, _v = p.to_variable(x, 2, dc, np.ones(p.n))
    h = p.tie(rng.random(p.n)) * p.design                          # 沿一个满足约束的方向试
    a, b = (p.energy(p.density(x + s * 1e-4 * h, 2), 3.0, 1e-10)[0] for s in (1, -1))
    assert float((g * h).sum()) == pytest.approx((a - b) / 2e-4, rel=0.01)


@pytest.mark.parametrize("m,limit", [({"access": ["+z"]}, 0.01), ({"access": ["+y", "-y"]}, 0.01), ({"symmetry": [{"normal": "y"}, {"normal": "z"}]}, 1e-6), ({"uniform_along": "y"}, 1e-6)])
def test_optimised_shape_obeys_the_constraint(m, limit):
    """优化后取黑白：没有倒扣、对称、截面一致；同样用料下应变能不比不加约束的小（约束只会让它变差）"""
    p = _beam(manufacturing=m)
    r = p.optimize(0.5, per_level=12)
    on = r["rho"] >= 0.5
    assert max(v for _t, v in p.form.violation(on, p.active, 1)) <= limit
    assert r["ratio"] == pytest.approx(0.5, abs=0.01)
    assert r["energy"] > 0.98 * _beam().optimize(0.5, per_level=12)["energy"]


def test_violations_are_measured():
    """故意做出倒扣、不对称、变截面：量得出来"""
    whole = np.ones((10, 10, 10), bool)

    def fm(m):
        return form.Form(m, whole, (1.0, 1.0, 1.0), np.zeros(3), [0, 0, 0, 10, 10, 10])
    on = whole.copy()
    on[3:7, 3:7, 2:6] = False                                      # 封在里面的空腔
    assert fm({"access": ["+z"]}).violation(on, whole, 1)[0][1] == 1.0 and fm({"access": ["+z", "-z"]}).violation(on, whole, 1)[0][1] == 1.0
    on[3:7, 3:7, 6:] = False                                       # 上面打开就够得着
    assert fm({"access": ["+z"]}).violation(on, whole, 1)[0][1] == 0 and fm({"access": ["-z"]}).violation(on, whole, 1)[0][1] == 1.0
    assert fm({"symmetry": [{"normal": "z"}]}).violation(on, whole, 1)[0][1] == pytest.approx(32 / 872) and fm({"symmetry": [{"normal": "x"}]}).violation(on, whole, 1)[0][1] == 0
    assert fm({"uniform_along": "z"}).violation(on, whole, 1)[0][1] > 0.02


def test_enforcing_removes_undercuts_and_keeps_symmetry():
    M = _fake((12, 12, 12))
    rng = np.random.default_rng(0)
    v, pad = solid._extend(M, rng.random(M["n"]))
    for m in ({"access": ["+z"]}, {"access": ["+x", "-x"]}, {"symmetry": [{"normal": "y"}]}, {"uniform_along": "x"}):
        f = form.Form(m, M["active"], M["size"], M["origin"], M["bbox"])
        on = f.enforce(v, pad)[pad:-pad, pad:-pad, pad:-pad] >= 0.5
        assert max(x for _t, x in f.violation(on, M["active"], 1)) == 0


@pytest.mark.parametrize("m,why", [
    ({"symmetry": [{"normal": "x"}]}, "本身不对称"),
    ({"symmetry": [{"normal": "y", "at_mm": 3.3}]}, "格线"),
    ({"access": ["+z", "+x"]}, "相反"),
])
def test_impossible_constraints_are_refused(m, why):
    act = np.ones((10, 8, 8), bool)
    act[6:, :, 4:] = False
    with pytest.raises(form.FormInvalid, match=why):
        form.Form(m, act, (1.0, 1.0, 1.0), np.zeros(3), [0, 0, 0, 10, 8, 8])


def test_material_the_tool_cannot_reach_counts_as_used():
    """保留区在最上面，只能从上面加工：它下面的料去不掉，用料比太小就拒算"""
    n = (6, 6, 12)
    fixed, _J, _K = _box(n)
    keep = np.zeros(n, bool)
    keep[:, :, -1] = True
    fm = form.Form({"access": ["+z"]}, np.ones(n, bool), (1.0, 1.0, 1.0), np.zeros(3), [0, 0, 0, *n])
    p = core.Problem(n, (1, 1, 1), np.ones(n, bool), keep, fixed, [(1.0, np.ones(len(fixed)))], 2.0, form=fm)
    with pytest.raises(ValueError, match="够不着"):
        p.optimize(0.5)


def test_one_sided_machining_leaves_no_thin_floor():
    """只能从 +y 加工：半密度不能一层层加成实心，贴着远端外壁的薄层也不算实心（过滤时外面按空的算）。
    原来是累加，界面验收时长出一层 1.9 mm 的底板，要求 10 mm（12-28，修之前红）"""
    n = (12, 16, 12)
    fixed, _J, _K = _box(n)
    act = np.ones(n, bool)
    fm = form.Form({"access": ["+y"]}, act, (1.0, 1.0, 1.0), np.zeros(3), [0, 0, 0, *n])
    p = core.Problem(n, (1, 1, 1), act, np.zeros(n, bool), fixed, [(1.0, np.zeros(len(fixed)))], 6.4, form=fm)
    assert p.density(np.full(n, 0.2), 32).max() < 0.5
    for t in (1, 2):
        x = np.zeros(n)
        x[:, :t] = 1
        assert p.density(x, 32).max() < 0.5, t
    x = np.zeros(n)
    x[:, :8] = 1                                                    # 够厚的底板照样是实的，一直到外壁
    assert p.density(x, 32)[:, :6].min() > 0.9


def test_little_surface_is_wasted_outside_the_part():
    """零件外面的小平面求交后全扔掉，却让布尔运算慢到五分钟（12-28）：只留一格（修之前红）"""
    M = _fake((32, 20, 20))
    rho = np.zeros(M["n"])
    rho[:, 5:15, 5:15] = 1
    rho[4:14, :, 5:15] = 1
    rho[M["keep"]] = 1
    p, t, *_ = solid.shape(M, rho, float(rho.sum()) * np.prod(M["size"]), 2.0, 6.0)
    lo, hi = np.array(M["bbox"][:3]), np.array(M["bbox"][3:])
    out = np.maximum(lo - p, p - hi).max(1)[t].min(1) > 0
    assert out.mean() < 0.6 and np.maximum(lo - p, p - hi).max() <= 1.6 * max(M["size"])


def test_little_material_still_starts_from_a_connected_shape():
    """保留区旁边的过渡带就占满用料时，也不从空零件起步：给的料都用上，头几步是连着的，参考下限确实是下限。
    （服务器 7.13.10 抓到：下限大了一万多倍，界面写成“比理论上最硬的软 -100 %”；修之前这里只用了保留区的 8.3 %）"""
    n = (24, 8, 8)
    fixed, _J, _K = _box(n)
    f = np.zeros(len(fixed))
    f[3 * core.node_id(n, n[0], np.arange(n[1] + 1), n[2] // 2) + 2] = -1 / (n[1] + 1)
    keep = np.zeros(n, bool)
    keep[[0, -1]] = True
    p = core.Problem(n, (1, 1, 1), np.ones(n, bool), keep, fixed, [(1.0, f)], 4.0)
    assert p.density(np.where(keep, 1.0, 0.0), 0).mean() > 0.115   # 过渡带已经超过要的用料
    middle = []
    r = p.optimize(0.115, watch=lambda _i, _k, _n, _c, rho: middle.append(rho[8:16].mean()))
    assert r["ratio"] == pytest.approx(0.115, abs=2e-3) and middle[0] > 0.01
    assert r["bound"] < r["energy"]
