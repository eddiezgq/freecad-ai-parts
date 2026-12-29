"""有限元 F4（细则-F4）：接触诊断——求解器版本、初始间隙、开 / 粘 / 滑状态、穿透、作用—反作用、稳定弹簧。不联网、不调用 LLM。

参考值与出处：
- 初始间隙：压块离平板 g，强制压下 d < g 时不接触（接触力 0，变形后间隙 g − d）；d > g 时接触（几何）。
- 粘着 / 滑动：库仑摩擦，切向力 < μN 时整面粘着，强制滑动时整面滑动、滑移量 = 强制位移。
- 作用—反作用：牛顿第三定律；2.22 的数据取自 docs/wenquest-fea/调查-CalculiX-2.22-接触.md（同一输入两侧 1548.6 N 与 499.2 N）。
"""

from __future__ import annotations

import numpy as np
import pytest

import analysis
from analysis.fea import contact_diag as CD
from analysis.fea import study as S
from analysis.fea import trust
from tests.test_fea_bench import _faces, _need_fea, _plane, _write

STEEL = "45-QT"


# ---------- 纯计算（不调用求解器） ----------

def test_solver_selftest_item():
    bad = {"ok": False, "fixed_z_n": 1548.6, "indenter_z_n": -499.2, "mismatch": 0.6776}
    it = CD.ccx_item(bad, True)
    assert it["name"] == "求解器接触自检"
    assert it["verdict"] == trust.FAIL and "1549" in it["text"]
    assert CD.ccx_item({"ok": True, "fixed_z_n": 1013.2, "indenter_z_n": -1013.2, "mismatch": 0.0}, True)["verdict"] == trust.PASS
    assert CD.ccx_item({"ok": None, "note": "超时"}, True)["verdict"] == trust.UNKNOWN    # 没做成：不给“通过”
    assert CD.ccx_item(bad, False) is None                                                # 没有接触就不提


def test_solver_selftest_runs_on_this_ccx():
    """本机 / CI / 服务器上的 CalculiX 过接触自检（坏的编译在这里就红：服务器实测 FreeCAD 0.21.2、1.0.2 的 Windows 包）"""
    from analysis.common.solvers import find_ccx
    from analysis.fea.ccx_selftest import contact_selftest
    ccx = find_ccx()
    if not ccx:
        pytest.skip("没有 CalculiX")
    r = contact_selftest(ccx)
    assert r["ok"] is True, r


def _square(z=0.0, flip=False):
    X = {1: np.array([0, 0, z]), 2: np.array([10, 0, z]), 3: np.array([10, 10, z]), 4: np.array([0, 10, z])}
    tris = np.array([[1, 2, 3], [1, 3, 4]]) if not flip else np.array([[1, 3, 2], [1, 4, 3]])
    return X, tris


def test_signed_gap_follows_master_outward_normal():
    X, tris = _square()                                   # 法线 +z
    g = CD.signed_gaps(np.array([[5, 5, 0.3], [5, 5, -0.2], [12, 5, 0.0]]), tris, X)
    assert g == pytest.approx([0.3, -0.2, 2.0])
    X, tris = _square(flip=True)                          # 法线 −z：同一点的符号反过来
    assert CD.signed_gaps(np.array([[5, 5, 0.3]]), tris, X) == pytest.approx([-0.3])


def test_initial_gap_and_notes():
    Xm, tm = _square()
    Xs = {11: np.array([1, 1, 0.1]), 12: np.array([9, 1, 0.1]), 13: np.array([5, 9, 0.1])}
    ini = CD.initial_gap(np.array([[11, 12, 13]]), tm, {**Xm, **Xs}, local_h=1.0)
    assert ini["min_gap_mm"] == pytest.approx(0.1) and ini["closed_fraction"] == 0 and ini["max_penetration_mm"] == 0
    notes = CD.initial_notes("c1", ini, 1.0, False)
    assert len(notes) == 1 and "没有一处贴着" in notes[0]
    deep = {"min_gap_mm": -2.0, "max_gap_mm": -1.5, "max_penetration_mm": 2.0, "touching_fraction": 0, "closed_fraction": 1}
    assert "过盈配合吗" in CD.initial_notes("c1", deep, 1.0, False)[0]
    assert CD.initial_notes("c1", deep, 1.0, True) == []   # 有意的过盈不提


def test_pair_status_area_fractions():
    tris = np.array([[1, 2, 3], [2, 4, 3]])
    areas = {1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0}
    mu, p = 0.3, 10.0
    cont = {1: [-1e-4, 0.2, 0, p, mu * p, 0],            # 滑：τ = μp
            2: [-2e-4, 0.0, 0.01, p, 0.1 * p, 0],        # 粘
            3: [0, 0, 0, 0, 0, 0]}                        # 开（4 没有结果，也算开）
    st = CD.pair_status(tris, {}, cont, mu, areas)
    assert st == {"open_fraction": 0.5, "max_penetration_mm": 2e-4, "max_slip_mm": 0.2,
                  "stick_fraction": 0.25, "slide_fraction": 0.25}
    st0 = CD.pair_status(tris, {}, cont, 0.0, areas)     # 无摩擦：只有开 / 合
    assert st0["closed_fraction"] == 0.5 and "stick_fraction" not in st0


def test_node_fields_for_ui():
    """界面云图用的接触场（PR ④）：只含从面三角形的角点；状态 0 开 / 1 粘（无摩擦为“合”）/ 2 滑；压力、穿透、滑移逐点"""
    X = {n: np.array([float(n), 0, 0]) for n in range(1, 8)}
    mu, p = 0.3, 10.0
    cont = {1: [-1e-4, 0.2, 0, p, mu * p, 0], 2: [-2e-4, 0.0, 0.01, p, 0.1 * p, 0], 3: [0, 0, 0, 0, 0, 0]}
    tri6 = np.array([[1, 2, 3, 5, 6, 7]])                     # 二次三角形：中点 5、6、7 不进云图
    f = CD.node_fields([(tri6, mu)], X, cont)
    assert f["triangles"] == [[0, 1, 2]] and len(f["points_mm"]) == 3
    assert f["status"] == [CD.SLIDE, CD.STICK, CD.OPEN]
    assert f["pressure_mpa"] == [p, p, 0.0] and f["penetration_mm"] == [1e-4, 2e-4, 0.0]
    assert f["slip_mm"][0] == pytest.approx(0.2) and f["frictional"]
    assert CD.node_fields([(tri6, 0.0)], X, cont)["status"] == [CD.STICK, CD.STICK, CD.OPEN]
    assert CD.node_fields([], X, cont) == {}


def test_free_body_force_counts_loaded_support_nodes_once():
    """被约束的节点上 CalculiX 的节点力已含加在这个节点上的载荷：压力和强制位移加在同一个面上时外载只算一遍"""
    ext = {1: [0, 0, -4000.0], 2: [0, 0, -4000.0], 3: [5.0, 0, 0]}
    rf = {1: [1200.0, 0, -4000.0], 2: [1200.0, 0, -4000.0]}          # 节点 1、2 被约束（x、y），z 方向是载荷本身
    f = CD.free_body_force([1, 2, 3], ext, rf, {3: [0, 1.0, 0]})
    assert f == pytest.approx([-2405.0, -1.0, 8000.0])


def test_action_reaction_catches_ccx_222():
    bad = CD.action_reaction(np.array([0, 0, 1548.6]), np.array([0, 0, -499.2]))
    it = CD.action_reaction_item([{"id": "c1", "action_reaction": bad}])
    assert it["verdict"] == trust.FAIL and "c1" in it["text"] and bad["mismatch"] == pytest.approx(1049.4 / 1548.6, rel=1e-4)
    ok = CD.action_reaction(np.array([0, 0, 1030.3]), np.array([0, 0, -1030.3]))
    assert CD.action_reaction_item([{"id": "c1", "action_reaction": ok}])["verdict"] == trust.PASS
    assert CD.action_reaction_item([{"id": "c1"}]) is None        # 两侧另有连接、核不了：不给“通过”


def test_penetration_and_stabilizer_thresholds():
    soft = CD.penetration_item([{"id": "c1", "max_penetration_mm": 0.06, "local_h_mm": 0.5}], raised=True)
    assert soft["verdict"] == trust.UNKNOWN and "10 倍" in soft["text"]
    assert CD.penetration_item([{"id": "c1", "max_penetration_mm": 0.01, "local_h_mm": 0.5}], False)["verdict"] == trust.PASS
    assert CD.stab_item(0.02, ["blk"])["verdict"] == trust.UNKNOWN
    assert CD.stab_item(0.002, ["blk"])["verdict"] == trust.PASS
    assert CD.stab_item(None, []) is None


@pytest.mark.parametrize("conn", [
    {"type": "spring", "a": {"body": "b1", "faces": [1]}, "direction": [0, 0, 1], "stiffness_n_per_mm": 10},
    {"type": "joint", "kind": "spherical", "a": {"body": "b1", "faces": [1]}},
])
def test_connection_elements_accepted_after_pr3(conn):
    """PR ② 时这四种连接一律拒收（防止被当成接触对悄悄算错）；PR ③ 实现后接受，接地（不写 b）也可以。求解见 test_fea_links_f4.py"""
    st = {"format": "fea-study/1", "name": "x", "bodies": [{"id": "b1", "step_path": "a.step", "material": STEEL}],
          "supports": [{"type": "fixed", "body": "b1", "faces": [1]}],
          "loads": [{"type": "force", "body": "b1", "faces": [2], "vector_n": [0, 0, -1]}],
          "steps": [{"id": "s1", "type": "static"}], "connections": [conn]}
    S.validate(st)
    assert S._inner(st, {"b1": {}})["links"][0]["b_body"] is None


# ---------- 求解器算例（CalculiX） ----------

def _run(bodies, supports, loads, connections, size, **kw):
    st = {"format": "fea-study/1", "name": "f4c",
          "bodies": [{"id": i, "step_path": p, "material": STEEL} for i, p in bodies],
          "supports": supports, "loads": loads, "connections": connections,
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": size}, "checks": {"convergence": False}}
    st.update(kw)
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


def _verdicts(s):
    return {x["name"]: x["verdict"] for x in s["trust"]["items"]}


def _gap_model(tmp_path, gap, press):
    base = _write(tmp_path / "base.step", lambda o: o.addBox(0, 0, 0, 30, 30, 10))
    blk = _write(tmp_path / "blk.step", lambda o: o.addBox(5, 5, 10 + gap, 20, 20, 10))
    fb, fk = _faces(base), _faces(blk)
    top = 20 + gap
    return _run([("base", base), ("blk", blk)],
                [{"type": "fixed", "body": "base", "faces": [_plane(fb, 2, 0)]},
                 {"type": "displacement", "body": "blk", "faces": [_plane(fk, 2, top)], "ux_mm": 0, "uy_mm": 0, "uz_mm": -press}],
                [], [{"type": "contact", "id": "c1", "a": {"body": "blk", "faces": [_plane(fk, 2, 10 + gap)]},
                      "b": {"body": "base", "faces": [_plane(fb, 2, 10)]}}], 4.0)


def test_gap_not_closed_reports_open(tmp_path):
    _need_fea()
    g, d = 0.1, 0.05
    s = _gap_model(tmp_path, g, d)
    pr = s["contact"]["pairs"][0]
    assert pr["initial"]["min_gap_mm"] == pytest.approx(g, rel=0.01) and pr["initial"]["closed_fraction"] == 0
    assert pr["open_fraction"] == 1.0 and pr["closed_fraction"] == 0.0
    assert abs(pr["normal_force_n"]) < 1e-6 * 1e4
    assert pr["max_gap_mm"] == pytest.approx(g - d, rel=0.02)
    assert any("没有一处贴着" in n for n in s["trust"]["notes"])


def test_gap_closed_when_pressed_past_it(tmp_path):
    _need_fea()
    s = _gap_model(tmp_path, 0.1, 0.15)
    pr = s["contact"]["pairs"][0]
    assert pr["closed_fraction"] >= 0.95 and pr["normal_force_n"] > 0
    v = _verdicts(s)
    assert v["接触穿透"] == "pass" and v["接触力作用—反作用"] == "pass" and v["反力平衡"] == "pass"


def _friction_model(tmp_path, tangential=None, slide_mm=None):
    base = _write(tmp_path / "base.step", lambda o: o.addBox(0, 0, 0, 60, 40, 10))
    blk = _write(tmp_path / "blk.step", lambda o: o.addBox(10, 10, 10, 40, 20, 10))
    fb, fk = _faces(base), _faces(blk)
    mu, p = 0.3, 10.0
    sup = [{"type": "fixed", "body": "base", "faces": [_plane(fb, 2, 0)]}]
    loads = [{"type": "pressure", "body": "blk", "faces": [_plane(fk, 2, 20)], "value_mpa": p}]
    if slide_mm is not None:
        sup.append({"type": "displacement", "body": "blk", "faces": [_plane(fk, 2, 20)], "ux_mm": slide_mm, "uy_mm": 0})
    if tangential is not None:                            # 压块没有支承：只靠接触挂着（自动加稳定弹簧）
        loads.append({"type": "force", "body": "blk", "faces": [_plane(fk, 0, 10)], "vector_n": [tangential * mu * p * 800, 0, 0]})
    return _run([("base", base), ("blk", blk)], sup, loads,
                [{"type": "contact", "id": "c1", "a": {"body": "blk", "faces": [_plane(fk, 2, 10)]},
                  "b": {"body": "base", "faces": [_plane(fb, 2, 10)]}, "friction_coefficient": mu}], 4.0)


def test_sticking_below_mu_n_with_stabilizer(tmp_path):
    _need_fea()
    s = _friction_model(tmp_path, tangential=0.5)
    pr = s["contact"]["pairs"][0]
    assert pr["stick_fraction"] >= 0.95, pr
    stab = s["contact"]["stabilized"]
    assert stab["bodies"] == ["blk"] and stab["share"] < CD.STAB_SHARE_MAX
    assert _verdicts(s)["稳定弹簧"] == "pass"


def test_sliding_reports_slip(tmp_path):
    _need_fea()
    s = _friction_model(tmp_path, slide_mm=0.2)
    pr = s["contact"]["pairs"][0]
    assert pr["slide_fraction"] >= 0.95, pr
    assert pr["max_slip_mm"] == pytest.approx(0.2, rel=0.02)
    assert "stabilized" not in s["contact"]


def test_keep_dir_writes_contact_fields(tmp_path):
    """界面里算（留结果文件）时另写 contact_fields.json：滑动题从面上的节点全是“滑”，滑移 ≈ 给定的 0.2 mm"""
    import json

    from analysis.fea import run_study

    _need_fea()
    base = _write(tmp_path / "base.step", lambda o: o.addBox(0, 0, 0, 60, 40, 10))
    blk = _write(tmp_path / "blk.step", lambda o: o.addBox(10, 10, 10, 40, 20, 10))
    fb, fk = _faces(base), _faces(blk)
    st = {"format": "fea-study/1", "name": "f4c",
          "bodies": [{"id": "base", "step_path": base, "material": STEEL}, {"id": "blk", "step_path": blk, "material": STEEL}],
          "supports": [{"type": "fixed", "body": "base", "faces": [_plane(fb, 2, 0)]},
                       {"type": "displacement", "body": "blk", "faces": [_plane(fk, 2, 20)], "ux_mm": 0.2, "uy_mm": 0}],
          "loads": [{"type": "pressure", "body": "blk", "faces": [_plane(fk, 2, 20)], "value_mpa": 10.0}],
          "connections": [{"type": "contact", "id": "c1", "a": {"body": "blk", "faces": [_plane(fk, 2, 10)]},
                           "b": {"body": "base", "faces": [_plane(fb, 2, 10)]}, "friction_coefficient": 0.3}],
          "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 4.0}, "checks": {"convergence": False}}
    r = run_study(st, keep_dir=str(tmp_path / "keep"))
    assert r["status"] == "ok", r["messages"]
    f = json.loads((tmp_path / "keep" / "s1" / "contact_fields.json").read_text(encoding="utf-8"))
    assert all(abs(p[2] - 10) < 1e-6 for p in f["points_mm"])         # 只有压块底面（从面）
    assert sum(1 for x in f["status"] if x == CD.SLIDE) >= 0.9 * len(f["status"])
    assert max(f["slip_mm"]) == pytest.approx(0.2, rel=0.02)
    assert max(f["pressure_mpa"]) > 0


def test_soft_contact_raises_penalty_once(tmp_path, monkeypatch):
    _need_fea()
    from analysis.fea import solve
    # 故意设软（缺省 10 → 0.25）：压下 1 mm 时罚弹簧与两块串联，本机实测穿透约 0.56 mm（接触处单元约 2.8 mm 的 20 %），
    # 加大 10 倍后约 0.11 mm（4 %）。0.05 时加大后仍有 0.41 mm（15 %），会判未知——那是另一条路径
    monkeypatch.setattr(solve, "PENALTY_FACTOR", 0.25)
    s = _gap_model(tmp_path, 0.0, 1.0)
    cs = s["contact"]
    assert cs["penalty_raised"]["scale"] == pytest.approx(10.0)
    assert cs["penalty_raised"]["first_max_penetration_mm"] > CD.PEN_RATIO_MAX * cs["pairs"][0]["local_h_mm"]
    assert _verdicts(s)["接触穿透"] == "pass"


def test_still_soft_after_raise_is_unknown(tmp_path, monkeypatch):
    _need_fea()
    from analysis.fea import solve
    monkeypatch.setattr(solve, "PENALTY_FACTOR", 0.05)    # 加大 10 倍后穿透仍约 0.41 mm（单元的 15 %）：只加一次，照实判未知
    s = _gap_model(tmp_path, 0.0, 1.0)
    assert s["contact"]["penalty_raised"]["scale"] == pytest.approx(10.0)
    it = next(x for x in s["trust"]["items"] if x["name"] == "接触穿透")
    assert it["verdict"] == "unknown" and "10 倍" in it["text"]
    assert s["safety_factor"] is None
