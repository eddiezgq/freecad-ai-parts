"""ADR-0201 细则 F1-6（谐响应应力峰值）、F1-7（最大应力处的局部网格质量）、F1-8（瞬态热的假冷点）的回归题。

算例取自《有限元》书：第 29 章 ex29_2_wqfea_harmonic.py（隔振机架上的小支架，两自由度）、第 17 章 ex17_2_stress.py
（孔边的扁单元）、第 36 章 ex36_3_wqfea.py（方块一端突加温度，时长 0.005、0.02、2、20 s）。
修复前：谐响应只在位移峰值的频率上算应力，局部模态（1011 Hz）上的应力峰值漏掉；最大应力处有坏单元仍判通过；
瞬态热短时长时最低温度比初温低 9.4 K，没有任何提示。"""
from __future__ import annotations

import math

import gmsh
import numpy as np
import pytest
from scipy.linalg import eigh

import analysis.thermal as th
from analysis.fea import dynamics as D
from analysis.fea import safety
from tests.test_fea_bench import _faces, _need_fea
from tests.verification import record, record_verdict

ZETA = 0.02


def _isolated():
    """机架 10 kg 装在隔振器（40 N/mm）上，0.1 kg 小零件由支架（4000 N/mm、截面 20 mm²）连着；单位 t、N/mm、mm²"""
    m1, k1, m2, k2, area = 0.01, 40.0, 1e-4, 4000.0, 20.0
    K = np.array([[k1 + k2, -k2], [-k2, k2]])
    M = np.diag([m1, m2])
    w2, V = eigh(K, M)                                    # 质量归一化振型
    phi = np.zeros((2, 3, 2))
    sig = np.zeros((2, 6, 2))
    phi[:, 2, :] = V
    for n in (0, 1):
        sig[n, 0, :] = k2 * (V[1] - V[0]) / area
    load = np.zeros((2, 3))
    load[1, 2] = 1.0
    om = np.sqrt(w2)
    return om, {"phi": phi, "sig": sig, "freqs_hz": om / (2 * math.pi), "xyz": np.array([[0.0, 0, 0], [0, 0, 50.0]]), "load": load}


def test_vm_amplitude_matches_single_component_modulus():
    S = np.zeros((3, 6), complex)
    S[:, 0] = [3 + 4j, -2j, 1.0]
    assert D.vm_amplitude(S) == pytest.approx([5.0, 2.0, 1.0])
    S2 = np.zeros((1, 6), complex)                        # 两个分量相位差 90°：逐相位取样的最大值
    S2[0, 0], S2[0, 3] = 100.0, 30j
    t = np.linspace(0, 2 * math.pi, 20001)
    brute = max(math.sqrt((100 * math.cos(x)) ** 2 + 3 * (30 * math.sin(x)) ** 2) for x in t)
    assert D.vm_amplitude(S2)[0] == pytest.approx(brute, rel=1e-6)


def test_harmonic_stress_peak_at_local_mode():
    om, m = _isolated()
    fn = om / (2 * math.pi)
    r = D.harmonic(m, 1.0, 5000.0, 300, ZETA)
    assert r["peak"]["frequency_hz"] == pytest.approx(fn[0], rel=0.02)              # 位移峰在整体模态
    sp = r["stress_peak"]
    assert sp["frequency_hz"] == pytest.approx(fn[1], rel=0.02) and fn[1] == pytest.approx(1011, rel=0.01)
    f = np.unique(np.r_[np.geomspace(1, 5000, 200000), fn])                        # 细扫频的精确最大值
    w = 2 * math.pi * f
    H = (m["phi"][1, 2, :])[:, None] / (om[:, None] ** 2 - w[None, :] ** 2 + 2j * ZETA * om[:, None] * w[None, :])
    exact = float(np.abs(np.einsum("m,mf->f", m["sig"][0, 0, :], H)).max())
    assert sp["vm_amp_max_mpa"] == pytest.approx(exact, rel=0.01)
    assert sp["vm_amp_max_mpa"] > 5 * r["peak"]["vm_amp_max_mpa"]                   # 只看位移峰会低估好几倍
    record(("隔振机架小支架：谐响应应力峰值", "isolated frame bracket: harmonic stress peak"), sp["vm_amp_max_mpa"], exact,
           tol=0.01, unit="MPa", formula="两自由度细扫频（20 万点）应力幅值最大值")


def test_tet_shape_and_local_quality_item():
    reg = np.array([[[0, 0, 0], [1, 0, 0], [0.5, math.sqrt(3) / 2, 0], [0.5, math.sqrt(3) / 6, math.sqrt(2 / 3)]]], float)
    g, d = safety.tet_shape(reg)
    assert g[0] == pytest.approx(1.0) and d[0] == pytest.approx(math.degrees(math.acos(1 / 3)))
    P = {1: np.zeros(3), 2: np.array([1.0, 0, 0]), 3: np.array([0, 1.0, 0]), 4: np.array([1.0, 1.0, 0.02]),   # 扁单元（孔边）
         5: np.array([5.0, 5, 5]), 6: np.array([6.0, 5, 5]), 7: np.array([5.0, 6, 5]), 8: np.array([5.0, 5, 6])}
    tets = np.array([[1, 2, 3, 4], [5, 6, 7, 8]])
    lq = {"最大应力": safety.local_quality(tets, P, [0.5, 0.5, 0], 1.0), "最大位移": safety.local_quality(tets, P, [5.2, 5.2, 5.2], 1.0)}
    assert lq["最大位移"]["gamma_min"] > 0.5
    it = safety.local_quality_item(lq)
    assert it["verdict"] == "unknown" and "最大应力处" in it["text"] and "最大位移处" not in it["text"]
    assert safety.local_quality_item({"最大位移": lq["最大位移"]}) is None
    record_verdict(("孔边扁单元在最大应力处：局部网格质量判未知", "sliver element at the peak stress: local mesh quality unknown"),
                   it["verdict"], "unknown")


def _block(tmp_path):
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")                                   # 新模型：别的测试留下的 Gmsh 会话里可能还有零件
    gmsh.model.occ.addBox(0, 0, 0, 20, 10, 10)
    gmsh.model.occ.synchronize()
    step = str(tmp_path / "blk.step")
    gmsh.write(step)
    gmsh.finalize()
    return step, [f["id"] for f in _faces(step) if abs(f["center"][0]) < 1e-6]


@pytest.mark.parametrize("duration,flag", [(0.005, True), (0.02, True), (2.0, False), (20.0, False)])
def test_transient_thermal_undershoot(tmp_path, duration, flag):
    _need_fea()
    step, f0 = _block(tmp_path)
    r = th.run({"step_path": step, "material": "45-QT", "mesh": {"size_mm": 2.0},
                "thermal": [{"type": "temperature", "faces": f0, "value_c": 100.0}],
                "transient": {"duration_s": duration, "steps": 20, "t0_c": 20.0}})
    assert r["status"] == "ok", r["messages"]
    tr = r["data"]["trust"]
    assert tr["verdict"] == ("unknown" if flag else "pass")
    if flag:
        assert "数值假象" in "".join(r["messages"])
    if duration == 0.005:
        record_verdict(("方块突加温度 0.005 s：报温度下冲", "block, sudden temperature, 0.005 s: undershoot reported"),
                       tr["verdict"], "unknown")
