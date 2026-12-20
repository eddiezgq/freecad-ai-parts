"""结构分析里的温度场（细则-F11 决定 4，ADR-0281）：按面给温度、从热分析结果带温度场。

- 按面给温度：这些面上的节点保持给定温度，其余节点由一次稳态热传导（均质、无内热源 → 拉普拉斯方程）插值，
  在本实体的结构网格上用 CalculiX 算（二次四面体，与结构同一套网格，不用映射）。
- 从热分析结果带温度场：热分析模块的结果里存了表面网格与表面温度。稳态、没有体发热时，内部温度完全由表面温度决定
  （调和函数），所以把表面温度按三角形线性插值到本实体的表面节点上，再解同一个拉普拉斯方程，就得到内部温度——
  两套网格不同也成立，几何对不上（表面节点离热分析表面超过容差）就报错。瞬态、有体发热的结果内部不是调和的，
  这一版不收（要热分析把内部温度一起存下来，记在细则-F11 第六节）。
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import numpy as np

GMSH2CCX_TET10 = [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]


def laplace(ntags, xyz, tets, fixed: dict, ccx: str, tmp: str, tag: str = "t") -> dict:
    """在四面体网格上解稳态热传导（导热系数 1，无热源），fixed：{节点: ℃}。返回 {节点: ℃}"""
    if not fixed:
        raise ValueError("按面给温度至少要有一个面")
    vals = {round(v, 12) for v in fixed.values()}
    if len(vals) == 1:                                       # 只有一个温度：整个实体就是这个温度
        t = next(iter(fixed.values()))
        return {int(n): float(t) for n in ntags}
    d = os.path.join(tmp, f"lap_{tag}")
    os.makedirs(d, exist_ok=True)
    inp = os.path.join(d, "lap.inp")
    from analysis.fea.solve import SOLVER
    with open(inp, "w") as w:
        w.write("*HEADING\nWenQuest temperature interpolation\n*NODE, NSET=NALL\n")
        w.writelines("{},{:.9g},{:.9g},{:.9g}\n".format(int(t), *p) for t, p in zip(ntags, xyz))
        w.write("*ELEMENT, TYPE=C3D10, ELSET=EALL\n")
        w.writelines("{},{}\n".format(i, ",".join(str(int(e[j])) for j in GMSH2CCX_TET10)) for i, e in enumerate(tets, 1))
        w.write("*MATERIAL, NAME=M\n*CONDUCTIVITY\n1\n*SPECIFIC HEAT\n1\n*DENSITY\n1\n*SOLID SECTION, ELSET=EALL, MATERIAL=M\n")
        # 写明求解器：安装包里的 CalculiX 2.23 缺省用 PaStiX，Windows 服务器上这个小问题会失败（细则-F11 验收 5.4，run 50677722244）
        w.write(f"*STEP\n*HEAT TRANSFER, STEADY STATE, SOLVER={SOLVER}\n1.,1.\n*BOUNDARY\n")
        w.writelines(f"{int(n)},11,11,{float(v):.9g}\n" for n, v in sorted(fixed.items()))
        w.write("*NODE FILE\nNT\n*END STEP\n")
    r = subprocess.run([ccx, "lap"], cwd=d, capture_output=True, text=True, timeout=1800, check=False,
                       env={**os.environ, "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS", "1")})
    frd = os.path.join(d, "lap.frd")
    if r.returncode != 0 or not os.path.exists(frd) or "*ERROR" in r.stdout:
        err = [x for x in (r.stdout + r.stderr).splitlines() if "ERROR" in x]
        raise RuntimeError("温度插值（稳态热传导）没有算出：" + ("；".join(err[-3:]) or (r.stdout + r.stderr)[-300:]))
    from analysis.thermal.solver import read_frd_all
    temps = [b for _t, nm, b in read_frd_all(frd) if nm == "NDTEMP"]
    if not temps:
        raise RuntimeError("温度插值的结果里没有温度")
    out = {int(n): float(v[0]) for n, v in temps[-1].items()}
    out.update({int(n): float(v) for n, v in fixed.items()})
    return out


def load_source(path: str, time_s=None, step=None) -> dict:
    """读热分析结果，返回表面 {positions, triangles, temp}；不收的情形明说"""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"找不到温度场的来源文件：{path}")
    try:
        r = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"温度场的来源文件读不出来（要热分析的结果文件）：{e}") from e
    if r.get("module") != "thermal" or r.get("status") != "ok":
        raise ValueError("温度场的来源要是一次算成了的热分析结果（热分析模块的结果文件）")
    st = r.get("setup") or {}
    if st.get("transient") or time_s is not None:
        raise ValueError("瞬态热分析的温度场这一版还不能带入（内部温度没存）：请用稳态热分析的结果")
    if any(x.get("type") == "heat_body" for x in st.get("thermal") or []):
        raise ValueError("有体发热的热分析结果这一版还不能带入（内部温度不由表面温度决定）：请用没有体发热的稳态结果")
    if step:
        raise ValueError("热分析结果只有一步，不用写 step")
    s = (r.get("data") or {}).get("surface") or {}
    if not s.get("positions") or not s.get("triangles") or not s.get("temp"):
        raise ValueError("热分析结果里没有表面温度")
    return {"positions": np.asarray(s["positions"], float), "triangles": np.asarray(s["triangles"], np.int64),
            "temp": np.asarray(s["temp"], float), "path": str(p)}


def _closest_on_tri(p, a, b, c):
    """点到三角形的最近点（Ericson《Real-Time Collision Detection》5.1.5）→（距离, 重心坐标）"""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = ab @ ap, ac @ ap
    if d1 <= 0 and d2 <= 0:
        return np.linalg.norm(ap), (1.0, 0.0, 0.0)
    bp = p - b
    d3, d4 = ab @ bp, ac @ bp
    if d3 >= 0 and d4 <= d3:
        return np.linalg.norm(bp), (0.0, 1.0, 0.0)
    vc = d1 * d4 - d3 * d2
    if vc <= 0 and d1 >= 0 and d3 <= 0:
        v = d1 / (d1 - d3)
        return np.linalg.norm(p - (a + v * ab)), (1 - v, v, 0.0)
    cp = p - c
    d5, d6 = ab @ cp, ac @ cp
    if d6 >= 0 and d5 <= d6:
        return np.linalg.norm(cp), (0.0, 0.0, 1.0)
    vb = d5 * d2 - d1 * d6
    if vb <= 0 and d2 >= 0 and d6 <= 0:
        w = d2 / (d2 - d6)
        return np.linalg.norm(p - (a + w * ac)), (1 - w, 0.0, w)
    va = d3 * d6 - d5 * d4
    if va <= 0 and (d4 - d3) >= 0 and (d5 - d6) >= 0:
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        return np.linalg.norm(p - (b + w * (c - b))), (0.0, 1 - w, w)
    den = 1.0 / (va + vb + vc)
    v, w = vb * den, vc * den
    return np.linalg.norm(p - (a + ab * v + ac * w)), (1 - v - w, v, w)


def map_surface(src: dict, pts: dict, tol_mm: float) -> dict:
    """热分析的表面温度 → 本实体表面节点（最近的表面三角形上线性插值）。离表面超过 tol_mm 的节点 → 报错（几何对不上）"""
    from scipy.spatial import cKDTree
    X, T, tri = src["positions"], src["temp"], src["triangles"]
    cen = X[tri].mean(axis=1)
    tree = cKDTree(cen)
    k = min(12, len(tri))
    out, worst = {}, 0.0
    for n, p in pts.items():
        p = np.asarray(p, float)
        _, idx = tree.query(p, k=k)
        best = None
        for i in np.atleast_1d(idx):
            a, b, c = X[tri[i]]
            dist, bc = _closest_on_tri(p, a, b, c)
            if best is None or dist < best[0]:
                best = (dist, bc, i)
        dist, bc, i = best
        worst = max(worst, dist)
        out[int(n)] = float(np.dot(bc, T[tri[i]]))
    if worst > tol_mm:
        raise ValueError(f"温度场和这个实体的几何对不上：有表面点离热分析的表面 {worst:.3g} mm（容差 {tol_mm:.3g} mm）。"
                         "热分析要用同一个零件、同一个位置")
    return out
