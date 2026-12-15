"""褶式滤芯逐褶几何（ADR-0259 第③步）：二维矩形褶单元，滤材按真实厚度的多孔带，扫褶数找最优。

单元（流向 x，褶的排列方向 y，y = 0 与 y = p 为对称面，一个周期 2p 含两片褶侧）：
  进口段 → 进风通道 y ∈ [0, p/2]（下游端被褶尖封住）、出风通道 y ∈ [p/2, p]（上游端被褶尖封住）→ 出口段；
  滤材 = 褶侧 y = p/2（x ∈ [Lu, Lu + h]）+ 下游褶尖 x = Lu + h（y ∈ [0, p/2]）+ 上游褶尖 x = Lu（y ∈ [p/2, p]）。
滤材面积比 r = (h + p − 2T)/p（滤材中线长 / 半周期）；褶数 n 与端面宽 W：p = W / (2n)。
滤材合成一层多孔带：厚 T = 各层总厚，D = Σdᵢtᵢ/T，I = Σfᵢtᵢ/T（Darcy-Forchheimer，带内单元数见 cell）。
褶少：滤材面积小、穿过滤材的风速高；褶多：通道窄、通道摩擦大——压降对褶数有最低点，这就是要找的设计点。
"""

from __future__ import annotations

import os
import shutil

from analysis.cfd import foam as F
from analysis.cfd import solver as C

NU = C.AIR["mu"] / C.AIR["rho"]


def media(layers):
    """各层合成一个跳跃面：{"D", "I", "T_m"}；缺 d 报错（不编参数）"""
    if not layers:
        raise ValueError("没有滤材层")
    T = sd = sf = 0.0
    for lay in layers:
        if lay.get("d_1_m2") is None:
            raise ValueError(f"滤材层 {lay.get('name', '?')} 没有黏性系数 d_1_m2")
        t = float(lay["thickness_mm"]) / 1000
        T += t
        sd += float(lay["d_1_m2"]) * t
        sf += float(lay.get("f_1_m", 0.0)) * t
    return {"D": sd / T, "I": sf / T, "T_m": T}


def media_dp(md, u_media):
    """滤材本身在滤材面风速下的压降（Pa）"""
    return (C.AIR["mu"] * md["D"] * u_media + 0.5 * C.AIR["rho"] * md["I"] * u_media ** 2) * md["T_m"]


def cell(case, pitch_m, height_m, u_face, md, band_cells=20, iterations=1500):
    """一个褶单元；返回 {"dp_pa", "area_ratio", "u_media_ms", "dp_media_pa", "Re_channel", "converged", "cells"}

    滤材按真实总厚 T 的多孔带（Darcy-Forchheimer 体积源，隐式，稳）；带内 band_cells 个单元。
    12-15 试过压降跳跃面（porousBafflePressure）：平面题精确，但褶单元里 D ≥ 4e8 时显式跳跃不收敛，所以改用多孔带。
    “收敛”按最后两次输出（相隔 iterations/3 步）的压降差 ≤ 0.5 % 判。"""
    from analysis.cfd import porous as P

    p, h, T = pitch_m, height_m, md["T_m"]
    if h <= 3 * T or p <= 3 * T:
        raise ValueError("褶高、褶距要比滤材厚度大得多")
    Lu = Ld = max(2 * p, 0.004)
    xs = [0.0, Lu, Lu + T, Lu + h - T, Lu + h, Lu + h + Ld]
    ys = [0.0, p / 2 - T / 2, p / 2 + T / 2, p]
    nb = band_cells
    dband = T / nb
    nch = max(12, round((p / 2) / (8 * dband) ** 0.5 / 0.004))
    nch = min(max(nch, 16), 40)
    nmid = max(20, round(h / (p / 2 / nch * 2)))
    nxs = [(max(8, nch // 2), "0.1"), (nb, "1"), (nmid, "1"), (nb, "1"), (max(8, nch // 2), "10")]
    nys = [(nch, "0.1"), (nb, "1"), (nch, "10")]
    vid, verts = {}, []
    for k, z in enumerate((0.0, 0.001)):
        for j, y in enumerate(ys):
            for i, x in enumerate(xs):
                vid[(i, j, k)] = len(verts)
                verts.append(f"({x:.9g} {y:.9g} {z})")
    nxb, nyb = len(xs) - 1, len(ys) - 1
    blocks = []
    for j in range(nyb):
        for i in range(nxb):
            v = [vid[(i, j, 0)], vid[(i + 1, j, 0)], vid[(i + 1, j + 1, 0)], vid[(i, j + 1, 0)],
                 vid[(i, j, 1)], vid[(i + 1, j, 1)], vid[(i + 1, j + 1, 1)], vid[(i, j + 1, 1)]]
            blocks.append("hex (" + " ".join(map(str, v)) + f") ({nxs[i][0]} {nys[j][0]} 1) "
                          f"simpleGrading ({nxs[i][1]} {nys[j][1]} 1)")

    def face(a, b, c, d):
        return "(" + " ".join(str(vid[q]) for q in (a, b, c, d)) + ")"
    inlet = " ".join(face((0, j, 0), (0, j, 1), (0, j + 1, 1), (0, j + 1, 0)) for j in range(nyb))
    outlet = " ".join(face((nxb, j, 0), (nxb, j + 1, 0), (nxb, j + 1, 1), (nxb, j, 1)) for j in range(nyb))
    sym = " ".join(face((i, 0, 0), (i + 1, 0, 0), (i + 1, 0, 1), (i, 0, 1)) for i in range(nxb)) + " " + \
        " ".join(face((i, nyb, 0), (i, nyb, 1), (i + 1, nyb, 1), (i + 1, nyb, 0)) for i in range(nxb))
    fb = " ".join(face((i, j, 0), (i, j + 1, 0), (i + 1, j + 1, 0), (i + 1, j, 0)) + " "
                  + face((i, j, 1), (i + 1, j, 1), (i + 1, j + 1, 1), (i, j + 1, 1)) for i in range(nxb) for j in range(nyb))
    shutil.rmtree(case, ignore_errors=True)
    os.makedirs(case)
    C._common(case, iterations)
    F.write(case, "system/blockMeshDict", "convertToMeters 1;\nvertices (\n" + "\n".join(verts) + "\n);\nblocks (\n"
            + "\n".join(blocks) + "\n);\nboundary (\n"
            f"inlet {{ type patch; faces ({inlet}); }}\noutlet {{ type patch; faces ({outlet}); }}\n"
            f"sym {{ type symmetry; faces ({sym}); }}\nfrontBack {{ type empty; faces ({fb}); }}\n);\n")
    F.run(case, "blockMesh")
    zones = [{"name": "flank", "box": ((Lu + T, p / 2 - T / 2, -1), (Lu + h - T, p / 2 + T / 2, 1))},
             {"name": "tipDown", "box": ((Lu + h - T, -1, -1), (Lu + h, p / 2 + T / 2, 1))},
             {"name": "tipUp", "box": ((Lu, p / 2 - T / 2, -1), (Lu + T, 1, 1))}]
    for z in zones:
        z.update({"d_1_m2": md["D"], "f_1_m": md["I"]})
    P.write_zones(case, zones)
    C.flow_case(case, (u_face, 0, 0), [], "laminar", nu=NU, end=iterations, inlet="inlet", outlet="outlet", symm=("sym",))
    C._common(case, iterations, write_every=iterations // 3)
    fv = os.path.join(case, "system/fvSolution")
    with open(fv) as f:
        txt = f.read()
    with open(fv, "w") as f:      # 褶单元里 SIMPLEC 不稳：改 SIMPLE + 松弛（12-15 试过）；残差停在 1e-3 量级，收敛看压降
        f.write(txt.replace('residualControl { p 2e-4; U 2e-5; "(k|omega)" 1e-4; }', "residualControl { p 1e-6; U 1e-7; }")
                .replace("consistent yes;", "consistent no;").replace("fields { p 1; }", "fields { p 0.3; }")
                .replace("U 0.9;", "U 0.7;"))
    for fld in os.listdir(os.path.join(case, "0")):
        pth = os.path.join(case, "0", fld)
        with open(pth) as f:
            txt = f.read()
        with open(pth, "w") as f:
            f.write(txt.replace("boundaryField {\n", "boundaryField {\n  frontBack { type empty; }\n"))
    log = F.run(case, "simpleFoam", timeout=1800)
    m = F.Mesh(case)
    x = m.C[:, 0]
    first, last = x <= x.min() + 1e-12, x >= x.max() - 1e-12
    times = sorted((d for d in os.listdir(case) if d.isdigit() and d != "0"), key=int)
    hist = []
    for t in times[-2:]:
        pr, _ = F.read_field(case, t, "p", m)
        hist.append((pr[first].mean() - pr[last].mean()) * C.AIR["rho"])
    dp = hist[-1]
    steady = ("SIMPLE solution converged" in (log or "")                # 残差先到收敛标准就提前停、只写一次
              or (len(hist) == 2 and abs(hist[1] - hist[0]) <= 0.005 * abs(hist[1])))
    r = (h + p - 2 * T) / p
    um = u_face / r
    return {"dp_pa": float(dp), "area_ratio": r, "u_media_ms": um, "dp_media_pa": media_dp(md, um),
            "Re_channel": u_face * p / NU, "converged": bool(steady), "cells": m.n_cells}


def scan(setup, workdir):
    """setup：filter {width_mm, height_mm（端面）, depth_mm（褶高）, layers}，flow_m3_h，pleat_counts [n…]"""
    filt = setup.get("filter") or {}
    W, Hc = float(filt["width_mm"]) / 1000, float(filt["height_mm"]) / 1000
    h = float(filt["depth_mm"]) / 1000
    q = float(setup["flow_m3_h"])
    counts = sorted(int(n) for n in setup.get("pleat_counts") or [])
    if not counts or counts[0] < 1:
        raise ValueError("要给褶数 pleat_counts（正整数）")
    md = media(filt.get("layers"))
    u = q / 3600 / (W * Hc)
    pts = []
    skipped = []
    for n in counts:
        p = W / (2 * n)
        if p <= 3 * md["T_m"]:
            skipped.append(n)
            continue
        r = cell(os.path.join(workdir, f"n{n}"), p, h, u, md, band_cells=int((setup.get("mesh") or {}).get("band_cells", 20)))
        pts.append({"pleats": n, "pitch_mm": p * 1000, **r})
        shutil.rmtree(os.path.join(workdir, f"n{n}"), ignore_errors=True)
    if not pts:
        raise ValueError("所有褶数的半周期都不到滤材厚度的 3 倍，褶太密")
    best = min(pts, key=lambda t: t["dp_pa"])
    return {"face_velocity_ms": u, "media": md, "points": pts, "best": {"pleats": best["pleats"], "dp_pa": best["dp_pa"]},
            "best_is_interior": pts[0]["pleats"] < best["pleats"] < pts[-1]["pleats"], "skipped_too_dense": skipped}


def bench_case(workdir):
    """标准题：褶很宽、只有黏性项时，通道损失小，单元压降略高于滤材在 r 倍面积下的压降 Δp_media(U/r)（下限）。
    12-15 实测（带内 20 单元、1500 步）：+2.9 %。系数是题设值。"""
    md = media([{"name": "题设层", "thickness_mm": 0.5, "d_1_m2": 4e9, "f_1_m": 0.0}])
    r = cell(os.path.join(workdir, "wide"), 0.02, 0.03, 0.3, md, band_cells=10, iterations=900)
    return {"name": "宽褶单元压降趋于滤材压降", "value": r["dp_pa"], "theory": r["dp_media_pa"], "unit": "Pa",
            "formula": "Δp → (μ·D·U/r)·T，r = (h + p − 2T)/p", "error": r["dp_pa"] / r["dp_media_pa"] - 1}
