"""细则-F3 第二节第 3–5 条：试算外推选求解器、算前确认、第 2/3 层与附带屈曲同时算（结果与顺序算逐位相同）"""

from __future__ import annotations

import pytest

from analysis.fea import scale
from analysis.fea import solve as S
from tests.test_fea_bench import _need_fea, _write


def _pl(sp, it, linear=True, n_probe=20000):
    runs = {"SPOOLES": {"seconds": sp[0], "peak_mb": sp[1], "ok": True}}
    if it:
        runs[scale.ITER] = {"seconds": it[0], "peak_mb": it[1], "ok": True}
    return {"linear_static": linear, "nonlinear": not linear, "probe": {"nodes": n_probe, "runs": runs}}


def test_extrapolation_matches_calibration():
    """标定（Windows，RJ-201）：5 万节点那次外推 29.3 万节点，耗时、内存都在 ±30 % 内"""
    e = scale.extrapolate({"seconds": 18.2, "peak_mb": 821}, 49723, 293209, "SPOOLES")   # 实测 577 s、7772 MB
    assert e["seconds"] == pytest.approx(576.9, rel=0.3) and e["mb"] == pytest.approx(7772, rel=0.3)
    e = scale.extrapolate({"seconds": 16.3, "peak_mb": 156}, 49723, 293209, scale.ITER)
    assert e["seconds"] == pytest.approx(180.7, rel=0.3) and e["mb"] == pytest.approx(994, rel=0.3)


def test_choose_by_part(monkeypatch):
    monkeypatch.setattr(S, "available_mb", lambda: 14000.0)
    mid = scale.choose(_pl((4.4, 277), (5.6, 93), n_probe=21720), 84198)   # 空心轴 8 万节点：两者差不多 → 直接法（更准）
    assert mid["solver"] == "SPOOLES"
    hollow = scale.choose(_pl((18.2, 821), (16.3, 156), n_probe=49723), 293209)   # 空心轴 29 万节点：迭代法快 3 倍 → 用它
    assert hollow["solver"] == scale.ITER and "试算外推" in hollow["note"]
    plate = scale.choose(_pl((0.8, 50), (14.0, 40)), 120000)         # 薄板：迭代法慢得多 → 直接法
    assert plate["solver"] == "SPOOLES" and plate["note"] == ""
    big = scale.choose(_pl((4.4, 2500), (40.0, 93)), 120000)         # 直接法放不下、迭代法放得下 → 迭代法（即使慢）
    assert big["solver"] == scale.ITER and "放不下" in big["note"]
    nonlin = scale.choose(_pl((4.4, 277), None, linear=False), 120000)
    assert nonlin["solver"] == "SPOOLES"
    assert "增量" in scale.describe({**nonlin, "nodes": 120000}, "静力")


def test_confirm_only_when_long_and_someone_is_there():
    pl = {"seconds": 300.0, "mb": 2048, "nodes": 100000}
    scale.set_confirm(None)
    scale.confirm(pl, "静力")                                      # 没人在旁边（AI、批量）：不问
    asked = []
    scale.set_confirm(lambda p, w: asked.append(w) or False)
    try:
        scale.confirm({**pl, "seconds": 30.0}, "静力")              # 1 分钟以内不问
        assert asked == []
        with pytest.raises(scale.Declined, match="选了不算"):
            scale.confirm(pl, "静力")
        assert asked == ["静力"]
    finally:
        scale.set_confirm(None)
    assert "约 5 分钟" in scale.describe(pl, "静力") and "2.0 GB" in scale.describe(pl, "静力")


def _column_study(tmp_path):
    """细长受压柱：有明显压应力 → 附带屈曲；收敛核查 3 层"""
    from analysis.fea.geometry import faces

    step = _write(tmp_path / "col.step", lambda o: o.addBox(0, 0, 0, 12, 12, 160))
    fs = faces(step)[0]
    z0 = next(f["id"] for f in fs if abs(f["center"][2]) < 1e-6)
    z1 = next(f["id"] for f in fs if abs(f["center"][2] - 160) < 1e-6)
    return {"format": "fea-study/1", "name": "col", "bodies": [{"id": "b", "step_path": step, "material": "45-QT"}],
            "supports": [{"type": "fixed", "body": "b", "faces": [z0]}],
            "loads": [{"type": "force", "body": "b", "faces": [z1], "vector_n": [0, 0, -2000]}],
            "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 4}}


def test_parallel_levels_and_buckling_bitwise_same_as_sequential(tmp_path, monkeypatch):
    _need_fea()
    import os

    from analysis.fea import run_study

    study = _column_study(tmp_path)
    out = {}
    for cpus in (1, 4):                                  # 1 核：顺序算；4 核：第 2/3 层与屈曲同时算
        monkeypatch.setattr(os, "cpu_count", lambda c=cpus: c)
        r = run_study(study)
        assert r["status"] == "ok", r["messages"]
        out[cpus] = r["data"]
    a, b = out[1]["steps"][0], out[4]["steps"][0]
    for k in ("u_max_mm", "vm_max_mpa", "elements"):
        assert a[k] == b[k], k
    ia = {i["name"]: (i["verdict"], i["text"]) for i in a["trust"]["items"]}
    ib = {i["name"]: (i["verdict"], i["text"]) for i in b["trust"]["items"]}
    assert ia == ib and "屈曲" in ia
    assert a["trust"]["levels"] == b["trust"]["levels"]


def test_iterative_over_budget_falls_back_to_direct(tmp_path, monkeypatch):
    """细则-F3 第二节第 4 条：迭代法超过预算还没收敛（细长梁，方程病态）——停下改直接法重算并写明，不给未收敛的结果"""
    _need_fea()
    from analysis.fea import run_study
    from analysis.fea.geometry import faces

    step = _write(tmp_path / "slender.step", lambda o: o.addBox(0, 0, 0, 1000, 4, 4))
    fs = faces(step)[0]
    x0 = next(f["id"] for f in fs if abs(f["center"][0]) < 1e-6)
    x1 = next(f["id"] for f in fs if abs(f["center"][0] - 1000) < 1e-6)
    study = {"format": "fea-study/1", "name": "slender", "bodies": [{"id": "b", "step_path": step, "material": "45-QT"}],
             "supports": [{"type": "fixed", "body": "b", "faces": [x0]}],
             "loads": [{"type": "force", "body": "b", "faces": [x1], "vector_n": [0, 0, -0.01]}],
             "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 2}, "checks": {"convergence": False}}
    monkeypatch.setenv("FAP_CCX_SOLVER", scale.ITER)
    monkeypatch.setenv("FAP_ITER_BUDGET_S", "1")
    r = run_study(study)
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    assert s["solver"] == "SPOOLES" and "还没收敛" in s["solver_note"] and "直接法" in s["solver_note"]
    monkeypatch.delenv("FAP_CCX_SOLVER")
    monkeypatch.delenv("FAP_ITER_BUDGET_S")
    ref = run_study(study)["data"]["steps"][0]
    assert s["u_max_mm"] == ref["u_max_mm"]                   # 重算的就是直接法的结果


def test_iterative_result_with_bad_balance_is_resolved_direct(monkeypatch):
    """迭代法结果反力平衡误差超过 1e-3（停得太早；厚壁圆筒只限切向时 CHOLESKY 力误差 5.5 %）：改直接法重算并写明"""
    calls = []

    def once(bodies, setup, ccx, workdir=None):
        calls.append(setup.get("solver"))
        if setup.get("solver") == "SPOOLES":
            return ({"solver": "SPOOLES", "solver_note": setup.get("solver_note"), "nodes": 50000,
                     "balance": {"available": True, "force_error_ratio": 1e-8, "moment_error_ratio": 1e-8}}, {}, None)
        return ({"solver": scale.ITER, "nodes": 50000,
                 "balance": {"available": True, "force_error_ratio": 0.0545, "moment_error_ratio": 1e-4}}, {}, None)

    monkeypatch.setattr(S, "_solve_bodies_once", once)
    monkeypatch.setattr(S, "available_mb", lambda: 14000.0)
    st, _, _ = S.solve_bodies([], {"solver": scale.ITER}, "ccx")
    assert calls == [scale.ITER, "SPOOLES"] and st["solver"] == "SPOOLES" and "反力平衡误差 0.054" in st["solver_note"]
    calls.clear()
    monkeypatch.setattr(S, "available_mb", lambda: 100.0)          # 直接法放不下：照原样交回，由核查判不通过
    st, _, _ = S.solve_bodies([], {"solver": scale.ITER}, "ccx")
    assert calls == [scale.ITER] and st["solver"] == scale.ITER
