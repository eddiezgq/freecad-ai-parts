"""固支方板四个厚度：四面体、扫掠六面体、S8R 壳与三维参考解对照（线索第 26 条，细则-F5 第三节）。不联网、不调用 LLM。

题：200 × 200 mm 方板，厚 t = 20、10、4、2 mm，四个侧面固定（壳：四条边固定），顶面 0.1 MPa，材料 45-QT。
三维参考：CalculiX C3D20R 结构化网格（面内 24 × 24、厚度方向 4 层），取中心竖线的平均挠度（同书 ex15_5）。
判据：最大挠度与参考值相差 ≤ 1 %。壳只比薄板（t = 4、2；厚板不是壳的适用范围，t = 20 时 S8R 差约 1.7 %）。
"""

from __future__ import annotations

import os
import subprocess

import numpy as np
import pytest

from tests.test_fea_bench import _faces, _need_fea, _write

A, Q, E, NU = 200.0, 0.1, 210000.0, 0.30


def _ref3d(t, wd, n=24, nz=4) -> float:
    from analysis.common.solvers import find_ccx
    xs, zs = np.linspace(0, A, 2 * n + 1), np.linspace(0, t, 2 * nz + 1)
    idx: dict = {}
    nodes = []

    def nid(i, j, k):
        if (i, j, k) not in idx:
            idx[(i, j, k)] = len(idx) + 1
            nodes.append((idx[(i, j, k)], xs[i], xs[j], zs[k]))
        return idx[(i, j, k)]
    els = []
    for i0 in range(n):
        for j0 in range(n):
            for k0 in range(nz):
                i, j, k = 2 * i0, 2 * j0, 2 * k0
                c = [(i, j, k), (i + 2, j, k), (i + 2, j + 2, k), (i, j + 2, k),
                     (i, j, k + 2), (i + 2, j, k + 2), (i + 2, j + 2, k + 2), (i, j + 2, k + 2)]
                m = [(i + 1, j, k), (i + 2, j + 1, k), (i + 1, j + 2, k), (i, j + 1, k),
                     (i + 1, j, k + 2), (i + 2, j + 1, k + 2), (i + 1, j + 2, k + 2), (i, j + 1, k + 2),
                     (i, j, k + 1), (i + 2, j, k + 1), (i + 2, j + 2, k + 1), (i, j + 2, k + 1)]
                els.append([nid(*p) for p in c + m])
    side = [a for a, x, y, _z in nodes if min(x, A - x, y, A - y) < 1e-9]
    ctr = [a for a, x, y, _z in nodes if abs(x - A / 2) < 1e-9 and abs(y - A / 2) < 1e-9]
    top = [i for i in range(1, len(els) + 1) if (i - 1) % nz == nz - 1]
    with open(os.path.join(wd, "r.inp"), "w") as w:
        w.write("*NODE, NSET=NALL\n" + "".join(f"{a},{x},{y},{z}\n" for a, x, y, z in nodes))
        w.write("*ELEMENT, TYPE=C3D20R, ELSET=E\n" + "".join(
            f"{i}," + ",".join(map(str, e[:15])) + ",\n" + ",".join(map(str, e[15:])) + "\n" for i, e in enumerate(els, 1)))
        w.write("*NSET, NSET=SIDE\n" + "".join(f"{a},\n" for a in side) + "*NSET, NSET=CTR\n" + "".join(f"{a},\n" for a in ctr))
        w.write(f"*MATERIAL, NAME=M\n*ELASTIC\n{E},{NU}\n*SOLID SECTION, ELSET=E, MATERIAL=M\n*BOUNDARY\nSIDE,1,3\n")
        w.write("*STEP\n*STATIC\n*DLOAD\n" + "".join(f"{i},P2,{Q}\n" for i in top) + "*NODE PRINT, NSET=CTR\nU\n*END STEP\n")
    subprocess.run([find_ccx(), "r"], cwd=wd, capture_output=True, check=False)
    uz = []
    with open(os.path.join(wd, "r.dat")) as f:
        for line in f:
            p = line.split()
            if len(p) == 4:
                try:
                    uz.append(float(p[3]))
                except ValueError:
                    pass
    return abs(float(np.mean(uz)))


def _solid(tmp_path, t, mesh=None):
    import analysis
    p = _write(tmp_path / f"plate{t}.step", lambda o: o.addBox(0, 0, 0, A, A, t))
    F = _faces(p)
    sides = [f["id"] for f in F if min(f["center"][0], A - f["center"][0], f["center"][1], A - f["center"][1]) < 1e-6]
    top = [f["id"] for f in F if abs(f["center"][2] - t) < 1e-6]
    st = {"format": "fea-study/1", "name": "plate", "bodies": [{"id": "b", "step_path": p, "material": "45-QT"}],
          "supports": [{"type": "fixed", "body": "b", "faces": sides}],
          "loads": [{"type": "pressure", "body": "b", "faces": top, "value_mpa": Q}], "steps": [{"id": "s", "type": "static"}]}
    if mesh:
        st["mesh"] = mesh
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["steps"][0]


@pytest.mark.parametrize("t", [20.0, 10.0, 4.0, 2.0])
def test_clamped_plate_swept_hex_vs_3d(tmp_path, t):
    _need_fea()
    ref = _ref3d(t, str(tmp_path))
    s = _solid(tmp_path, t, {"element": "hex"})
    assert s["sweep"]["b"]["direction"] in ([0, 0, 1], [0, 0, -1])      # 平板沿厚度扫
    assert s["u_max_mm"] == pytest.approx(ref, rel=0.01)


def test_clamped_thin_plate_tet_vs_3d(tmp_path):
    """书里原题（缺省四面体网格、缺省三层核查）：最薄的一块按壁厚细分后仍在 1 % 以内"""
    _need_fea()
    ref = _ref3d(2.0, str(tmp_path))
    s = _solid(tmp_path, 2.0)
    assert s["u_max_mm"] == pytest.approx(ref, rel=0.01)


@pytest.mark.parametrize("t", [4.0, 2.0])
def test_clamped_thin_plate_s8r_vs_3d(tmp_path, t):
    _need_fea()
    import analysis
    ref = _ref3d(t, str(tmp_path))
    p = _write(tmp_path / "mid.step", lambda o: o.addRectangle(0, 0, 0, A, A))
    E_ = analysis.run("fea", {"analysis": "faces", "step_path": p})["data"]["edges"]
    st = {"format": "fea-study/1", "name": "plate",
          "bodies": [{"id": "b", "step_path": p, "material": "45-QT", "kind": "shell", "thickness_mm": t, "shell_element": "S8R"}],
          "supports": [{"type": "fixed", "body": "b", "edges": [e["id"] for e in E_]}],
          "loads": [{"type": "pressure", "body": "b", "faces": [1], "value_mpa": Q}], "steps": [{"id": "s", "type": "static"}],
          "mesh": {"size_mm": 7.0}}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    assert r["data"]["steps"][0]["u_max_mm"] == pytest.approx(ref, rel=0.01)
