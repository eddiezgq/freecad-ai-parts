"""问渠CAM 大模型基准（ADR-0247，对标清单 H13）：生成起伏曲面件，跑“新建作业 → 加工序 → 计算并检查”，记各环节时间、内存、刀路点数。

用 FreeCAD 自带的 Python 跑（要 FreeCAD 模块）：
    PYTHONPATH=<FreeCAD>/usr/lib:. <FreeCAD>/usr/bin/python tools/bench_cam_large.py --n 150 --op scallop

--n：曲面每 200 mm 分几格（面数 ≈ 2 × n × 0.75n + 侧面），150 → 34 650 面；--op：三维精加工类型（scallop / parallel 等，见 MILL_KINDS）。
零件：200 × 150 mm，顶面 z = 30 + 4·sin(x/13)·cos(y/9)，底面 z = 0；网格转实体（FreeCAD makeShapeFromMesh）。
"""

from __future__ import annotations

import argparse
import json
import resource
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def terrain_solid(n: int):
    import Mesh
    import numpy as np
    import Part

    L, W = 200.0, 150.0
    nx, ny = n, int(n * W / L)
    xs, ys = np.linspace(0, L, nx + 1), np.linspace(0, W, ny + 1)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    Z = 30 + 4 * np.sin(X / 13) * np.cos(Y / 9)

    def v(i, j, z=None):
        return (float(X[i, j]), float(Y[i, j]), float(Z[i, j] if z is None else z))

    f = []
    for i in range(nx):
        for j in range(ny):
            a, b, c, d = v(i, j), v(i + 1, j), v(i + 1, j + 1), v(i, j + 1)
            f += [(a, b, c), (a, c, d)]
    for i in range(nx):
        f += [(v(i, 0, 0), v(i + 1, 0, 0), v(i + 1, 0)), (v(i, 0, 0), v(i + 1, 0), v(i, 0))]
        f += [(v(i + 1, ny, 0), v(i, ny, 0), v(i, ny)), (v(i + 1, ny, 0), v(i, ny), v(i + 1, ny))]
    for j in range(ny):
        f += [(v(0, j + 1, 0), v(0, j, 0), v(0, j)), (v(0, j + 1, 0), v(0, j), v(0, j + 1))]
        f += [(v(nx, j, 0), v(nx, j + 1, 0), v(nx, j + 1)), (v(nx, j, 0), v(nx, j + 1), v(nx, j))]
    f += [((0, 0, 0), (L, W, 0), (L, 0, 0)), ((0, 0, 0), (0, W, 0), (L, W, 0))]
    sh = Part.Shape()
    sh.makeShapeFromMesh(Mesh.Mesh(f).Topology, 0.05, True)
    return Part.makeSolid(Part.makeShell(sh.Faces))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=150)
    ap.add_argument("--op", default="scallop")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    out: dict = {"n": a.n, "op": a.op}
    t = time.time()
    solid = terrain_solid(a.n)
    out["faces"], out["model_s"] = len(solid.Faces), round(time.time() - t, 1)
    doc = App.newDocument("bench")
    p = doc.addObject("Part::Feature", "Terrain")
    p.Shape = solid
    doc.recompute()
    t = time.time()
    job = CO.new_job(doc, p, "mill", machine="EX-VMC", post="fanuc")
    out["new_job_s"] = round(time.time() - t, 1)
    t = time.time()
    op = CO.add_op(CO.setups(job)[0], a.op)
    out["add_op_s"], out["points"] = round(time.time() - t, 1), len(json.loads(op.Moves))
    t = time.time()
    r = CO.calculate(job)
    out["calculate_s"] = round(time.time() - t, 1)
    out["errors"] = [c["text"] for pg in r["data"].get("programs", []) for c in pg["checks"] if c["level"] == "error"]
    out["max_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
