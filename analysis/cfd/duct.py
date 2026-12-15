"""风道内流（ADR-0259 第②步）：矩形风道里装一片滤芯（等效多孔块），按几个风量算压降—风量曲线和出风均匀度。

几何：进口段 → 滤芯（端面 = 风道截面，深 depth_mm）→ 出口段；x 是流向，进口定速、出口定压、四壁无滑移。
滤芯按等效多孔块：各层滤材在“滤材面风速”下串联，褶式滤芯滤材面积 = 端面积 × r，换到端面风速的块系数为
  d_eq = Σ(dᵢ·tᵢ) / (H·r)，f_eq = Σ(fᵢ·tᵢ) / (H·r²)（H = 块深）。
这样褶间通道的局部损失不计（第③步逐褶几何再算），结论偏乐观，所以结果里带这条局限。
"""

from __future__ import annotations

import os
import shutil

import numpy as np

from analysis.cfd import foam as F
from analysis.cfd import porous as P
from analysis.cfd import solver as C

NU = C.AIR["mu"] / C.AIR["rho"]


def area_ratio(filt, width_mm, height_mm):
    """滤材面积 / 端面积。给 media_area_ratio 直接用；给 pleats {count, height_mm, across: "width"|"height"} 按每褶两面算。"""
    if filt.get("media_area_ratio") is not None:
        r = float(filt["media_area_ratio"])
    elif filt.get("pleats"):
        pl = filt["pleats"]
        across = width_mm if pl.get("across", "width") == "width" else height_mm
        r = 2.0 * float(pl["count"]) * float(pl["height_mm"]) / across
    else:
        r = 1.0
    if r < 1.0:
        raise ValueError("滤材面积比不能小于 1")
    return r


def equivalent_block(filt, width_mm, height_mm):
    """返回 {"d_1_m2", "f_1_m", "depth_m", "area_ratio"}；滤材层缺 d 就报错（不编参数）。"""
    layers = filt.get("layers") or []
    if not layers:
        raise ValueError("滤芯没有滤材层（filter.layers）")
    H = float(filt["depth_mm"]) / 1000
    r = area_ratio(filt, width_mm, height_mm)
    sd = sf = 0.0
    for lay in layers:
        if lay.get("d_1_m2") is None:
            raise ValueError(f"滤材层 {lay.get('name', '?')} 没有黏性系数 d_1_m2：用 porous.coeffs_from_media 由实测点换算")
        t = float(lay["thickness_mm"]) / 1000
        sd += float(lay["d_1_m2"]) * t
        sf += float(lay.get("f_1_m", 0.0)) * t
    return {"d_1_m2": sd / (H * r), "f_1_m": sf / (H * r * r), "depth_m": H, "area_ratio": r}


def _mesh(case, W, Hh, Lu, D, Ld, ny, nz, nf):
    dx = D / nf
    nu_, nd = max(4, round(Lu / (4 * dx))), max(4, round(Ld / (4 * dx)))
    xs = [0, Lu, Lu + D, Lu + D + Ld]
    v = []
    for x in xs:
        v += [f"({x:.9g} 0 0)", f"({x:.9g} {W:.9g} 0)", f"({x:.9g} {W:.9g} {Hh:.9g})", f"({x:.9g} 0 {Hh:.9g})"]
    blocks, inl, out, walls = [], "", "", []
    for i, (n, g) in enumerate(((nu_, 0.25), (nf, 1), (nd, 4))):
        a, b = 4 * i, 4 * i + 4
        blocks.append(f"hex ({a} {b} {b+1} {a+1} {a+3} {b+3} {b+2} {a+2}) ({n} {ny} {nz}) simpleGrading ({g} 1 1)")
        walls += [f"({a} {b} {b+1} {a+1})", f"({a+3} {a+2} {b+2} {b+3})", f"({a} {a+3} {b+3} {b})", f"({a+1} {b+1} {b+2} {a+2})"]
    inl = "(0 1 2 3)"
    out = "(12 15 14 13)"
    F.write(case, "system/blockMeshDict", "convertToMeters 1;\nvertices (\n" + "\n".join(v) + "\n);\nblocks (\n"
            + "\n".join(blocks) + "\n);\nboundary (\n"
            f"inlet {{ type patch; faces ({inl}); }}\noutlet {{ type patch; faces ({out}); }}\n"
            f"walls {{ type wall; faces ({' '.join(walls)}); }}\n);\n")
    F.run(case, "blockMesh")


def _uniformity(u):
    """面积相等单元上的均匀度指数 γ = 1 − Σ|u − ū| / (2·n·ū)（1 = 完全均匀）"""
    m = u.mean()
    return 1.0 - np.abs(u - m).sum() / (2 * len(u) * m) if m > 0 else 0.0


def solve(setup, workdir):
    duct = setup.get("duct") or {}
    filt = setup.get("filter") or {}
    W, Hh = float(duct["width_mm"]) / 1000, float(duct["height_mm"]) / 1000
    Lu, Ld = float(duct.get("upstream_mm", 200)) / 1000, float(duct.get("downstream_mm", 300)) / 1000
    flows = [float(q) for q in setup.get("flows_m3_h") or []]
    if len(flows) < 1 or min(flows) <= 0:
        raise ValueError("要给风量 flows_m3_h（m³/h，正数）")
    blk = equivalent_block(filt, W * 1000, Hh * 1000)
    D = blk["depth_m"]
    mesh = setup.get("mesh") or {}
    nf = int(mesh.get("filter_cells", 40))
    if nf < 20:
        raise ValueError("滤芯深度方向至少 20 个单元（ADR-0259 第 4 条）")
    ny, nz = (int(n) for n in mesh.get("cross_cells", (20, 12)))
    case = os.path.join(workdir, "duct")
    shutil.rmtree(case, ignore_errors=True)
    os.makedirs(case)
    C._common(case, 1)
    _mesh(case, W, Hh, Lu, D, Ld, ny, nz, nf)
    P.write_zones(case, [{"name": "filter", "box": ((Lu, -1, -1), (Lu + D, 1, 1)),
                          "d_1_m2": blk["d_1_m2"], "f_1_m": blk["f_1_m"]}])
    m = F.Mesh(case)
    x = m.C[:, 0]
    A = W * Hh
    Dh = 2 * W * Hh / (W + Hh)
    pts = []
    for q in sorted(flows):
        U = q / 3600 / A
        Re = U * Dh / NU
        turb = setup.get("turbulence", "auto")
        lam = turb == "laminar" or (turb == "auto" and Re < 2300)
        for d in os.listdir(case):
            if d not in ("0", "constant", "system") and d.replace(".", "").isdigit():
                shutil.rmtree(os.path.join(case, d))
        C.flow_case(case, (U, 0, 0), [], "laminar" if lam else "kOmegaSST", nu=NU,
                    end=int((setup.get("solver") or {}).get("iterations", 1500)), inlet="inlet", outlet="outlet",
                    walls=("walls",))
        log = C.run_solver(case, "simpleFoam")
        tt = F.latest_time(case)
        p, _ = F.read_field(case, tt, "p", m)
        Uf, _ = F.read_field(case, tt, "U", m)
        dxu = Lu / max(4, round(Lu / (4 * D / nf)))

        def plane(x0, tol):
            return np.abs(x - x0) < tol
        up, dn = plane(Lu - 0.01, dxu), plane(Lu + D + 0.01, dxu * 1.5)
        dp_filter = (p[up].mean() - p[dn].mean()) * C.AIR["rho"]
        dp_total = (p[x < x.min() + 1e-9].mean() - p[x > x.max() - 1e-9].mean()) * C.AIR["rho"]
        gam = _uniformity(Uf[plane(Lu + D + 0.02, dxu * 1.5), 0])
        pts.append({"flow_m3_h": q, "face_velocity_ms": U, "Re": Re, "turbulence": "laminar" if lam else "kOmegaSST",
                    "dp_filter_pa": dp_filter, "dp_total_pa": dp_total, "uniformity_gamma": gam,
                    "dp_block_theory_pa": P.layer_dp(blk["d_1_m2"], blk["f_1_m"], D, U, C.AIR["mu"], C.AIR["rho"]),
                    "converged": "SIMPLE solution converged" in (log or "")})
    Q = np.array([pt["flow_m3_h"] for pt in pts])
    dp = np.array([pt["dp_filter_pa"] for pt in pts])
    fit = None
    if len(pts) >= 2:
        M = np.vstack([Q, Q * Q]).T
        (a, b), *_ = np.linalg.lstsq(M, dp, rcond=None)
        fit = {"a_pa_per_m3h": float(a), "b_pa_per_m3h2": float(b), "formula": "Δp = a·Q + b·Q²（Q 单位 m³/h）"}
    return {"cells": m.n_cells, "block": blk, "points": pts, "fit": fit}


def bench_case(workdir):
    """标准题：均匀进风时，滤芯段压降应等于等效块解析压降（滤芯段壁面摩擦可略）。系数是题设值、不是滤材数据。"""
    setup = {"duct": {"width_mm": 244, "height_mm": 143, "upstream_mm": 150, "downstream_mm": 200},
             "filter": {"depth_mm": 32, "media_area_ratio": 8.0,
                        "layers": [{"name": "题设层", "thickness_mm": 0.5, "d_1_m2": 2e9, "f_1_m": 3e4}]},
             "flows_m3_h": [300], "mesh": {"filter_cells": 40, "cross_cells": (12, 8)}}
    out = solve(setup, workdir)
    pt = out["points"][0]
    return {"name": "风道滤芯等效块压降", "value": pt["dp_filter_pa"], "theory": pt["dp_block_theory_pa"], "unit": "Pa",
            "formula": "Δp = (μ·d_eq·U + ½·ρ·f_eq·U²)·H", "error": pt["dp_filter_pa"] / pt["dp_block_theory_pa"] - 1}
