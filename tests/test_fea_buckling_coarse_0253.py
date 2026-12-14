"""ADR-0253：附带屈曲核查放不下直接法时，整体放大网格（≤ 2 倍）重算；粗网格判据从严（≥ 3.3 才通过）。

标准题取《有限元》书第 31 章 ex31_4_wqfea.py 的悬臂柱（10 × 10 × 200 mm、45-QT，底面固定、顶面轴向压力，
P_cr = π²EI/(4L²)），与 test_fea_safety_floor_buckling 相同；这里把“可用内存”压小，迫使屈曲走粗网格。"""
from __future__ import annotations

import math

import pytest

import analysis
from analysis.fea import safety, solve, study
from tests.test_fea_bench import _need_fea
from tests.test_fea_safety_floor_buckling import _E, B, L, _box, _items
from tests.verification import record_verdict

MESH = 2.5


def _column_study(tmp_path, ratio):
    step, fl = _box(tmp_path, B, B, L, f"colc{ratio}")
    f0 = [f["id"] for f in fl if abs(f["center"][2]) < 1e-6]
    f1 = [f["id"] for f in fl if abs(f["center"][2] - L) < 1e-6]
    pcr = math.pi ** 2 * _E() * B ** 4 / 12 / (4 * L * L)
    return {"format": "fea-study/1", "name": "c", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
            "supports": [{"type": "fixed", "body": "b1", "faces": f0}],
            "loads": [{"type": "force", "body": "b1", "faces": f1, "vector_n": [0, 0, -ratio * pcr]}],
            "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": MESH}, "checks": {"convergence": False}}


def _fake_memory(monkeypatch, avail_mb):
    """只让屈曲（不能用迭代法的一步）看到小内存；静力照常用直接法"""
    orig = solve.pick_solver
    monkeypatch.setattr(solve, "pick_solver", lambda n, it_ok, avail=None: orig(n, it_ok, 1e9 if it_ok else avail_mb))
    monkeypatch.setattr(solve, "available_mb", lambda: avail_mb)


def _avail_for_scale(n_fine: int, s: float) -> float:
    """可用内存取多少，_coarse_scale 才会给出约 s 倍"""
    a, b = solve.MEM_SPOOLES
    n_t = n_fine / (s / 1.02) ** 3
    return a * (n_t / 1e4) ** b / (solve.MEM_DIRECT_SHARE * study.COARSE_MARGIN)


def _count(tmp_path, st):
    """屈曲用的就是静力第 1 层网格：先正常算一次拿节点数"""
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]["nodes"], r


def test_coarse_scale_formula():
    n = 320365
    s = study._coarse_scale(n, 13729)
    n_t = n / (s / 1.02) ** 3
    assert solve.estimate_mb("SPOOLES", int(n_t)) == pytest.approx(solve.MEM_DIRECT_SHARE * study.COARSE_MARGIN * 13729, rel=1e-3)
    assert 1.1 < s < 1.3                                  # 16 GB 服务器上 j2 U 形支架约 1.2 倍
    assert 1.3 < study._coarse_scale(n, 7500) < 1.6       # 本机 7.5 GB 约 1.4 倍
    assert study._coarse_scale(n, None) is None
    assert study._coarse_scale(1000, 1e6) == pytest.approx(1.02)     # 放得下：不放大（只有余量系数）


def test_coarse_judgement_is_stricter():
    c = {"scale": 1.5, "nodes": 1234}
    assert safety.buckling_item([3.1])["verdict"] == "pass"
    it = safety.buckling_item([3.1], coarse=c)
    assert it["verdict"] == "unknown" and it.get("fix") and "1.5 倍" in it["text"] and it["buckling_mesh_scale"] == 1.5
    it = safety.buckling_item([3.4], coarse=c)
    assert it["verdict"] == "pass" and "≥ 3.3" in it["text"] and "1234 个节点" in it["text"]
    assert safety.buckling_item([2.0], coarse=c)["verdict"] == "unknown"
    assert safety.buckling_item([0.5], coarse=c)["verdict"] == "fail"
    assert safety.buckling_item([3.4])["text"].endswith("≥ 3")          # 不走粗网格时文字与原来相同


def test_column_buckling_on_coarse_mesh_matches_euler(tmp_path, monkeypatch):
    _need_fea()
    st = _column_study(tmp_path, 0.2)                     # λ 解析 = 5
    n_fine, r0 = _count(tmp_path, st)
    lam_fine = _items(r0)["屈曲"]["buckling_factor"]
    _fake_memory(monkeypatch, _avail_for_scale(n_fine, 1.5))
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    it = _items(r)["屈曲"]
    assert it["buckling_mesh_scale"] == pytest.approx(1.5, rel=0.1)
    assert it["verdict"] == "pass" and "放大" in it["text"]
    assert it["buckling_factor"] == pytest.approx(5.0, rel=0.05)
    assert it["buckling_factor"] >= lam_fine * 0.99      # 粗网格偏刚：系数不比细网格小
    record_verdict(("悬臂柱 0.2 P_cr、内存不够：粗网格屈曲系数对欧拉解 < 5 %，判通过",
                    "cantilever column at 0.2 P_cr, short of memory: coarse-mesh buckling within 5 % of Euler, pass"),
                   it["verdict"], "pass")


def test_column_too_big_even_at_twice_stays_unknown(tmp_path, monkeypatch):
    _need_fea()
    st = _column_study(tmp_path, 0.2)
    n_fine, _r0 = _count(tmp_path, st)
    _fake_memory(monkeypatch, _avail_for_scale(n_fine, 3.0))
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    it = _items(r)["屈曲"]
    assert it["verdict"] == "unknown" and "放大到 2 倍也放不下" in it["text"] and it.get("fix")
