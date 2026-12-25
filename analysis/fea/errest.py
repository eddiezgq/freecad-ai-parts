"""后验误差估计与按误差定单元尺寸（细则-F14 决定 4，ADR-0308）。

Zienkiewicz–Zhu（1987，Int. J. Numer. Meth. Engng 24:337–357）：把各单元积分点的应力外推到角点、按单元体积加权平均成连续的应力场，
它与单元自己的应力之差当作误差，换成应变能范数。纯函数：不联网、不读文件（读 .dat 的只有 read_gauss_stress）。
"""

from __future__ import annotations

import math

import numpy as np

_A, _B = 0.1381966011250105, 0.5854101966249685
GAUSS_BARY = np.array([[_B, _A, _A, _A], [_A, _B, _A, _A], [_A, _A, _B, _A], [_A, _A, _A, _B]])   # C3D10 的 4 个积分点（CalculiX 次序）
_EXTRAP = np.linalg.inv(GAUSS_BARY)
RATE = 2.5                    # 单元误差 ∝ h^RATE（二次四面体；理论 3.5，取小一些：一次不加密过头也不至于不够，细则-F14 预研）
SHRINK_MAX, GROW_MAX = 3.0, 1.5      # 一轮里单元尺寸最多缩到 1/3、放大到 1.5 倍
FLOOR_RATIO = 10.0            # 最小单元 = 初始尺寸 / 10；到了这里误差还大的地方当作奇异点或另行提示，不再加密


def read_gauss_stress(path: str, eid0: int, n: int) -> np.ndarray | None:
    """*EL PRINT 的积分点应力（最后一次输出）→ (n, 4, 6)：xx, yy, zz, xy, xz, yz；不全就返回 None"""
    out = np.full((n, 4, 6), np.nan)
    on = False
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if "stresses (elem" in line:
                on = True
                continue
            if not on:
                continue
            q = line.split()
            if not q:
                continue
            try:
                e, g = int(q[0]) - eid0 - 1, int(q[1]) - 1
                v = [float(x) for x in q[2:8]]
            except (ValueError, IndexError):
                on = False
                continue
            if 0 <= e < n and 0 <= g < 4 and len(v) == 6:
                out[e, g] = v
    return None if np.isnan(out).any() else out


def _energy(S: np.ndarray, young: float, nu: float) -> np.ndarray:
    """应力 (..., 6) → 2 × 应变能密度 σ:C⁻¹:σ"""
    tr = S[..., :3].sum(-1)
    return ((1 + nu) * ((S[..., :3] ** 2).sum(-1) + 2 * (S[..., 3:] ** 2).sum(-1)) - nu * tr ** 2) / young


def estimate(tets: np.ndarray, pos: dict, gauss: np.ndarray, young: float, nu: float) -> dict:
    """一个实体的误差：每个单元的误差能 e2、形心、尺寸（平均棱长）、体积；total2 = 恢复后的总能量"""
    ids, inv = np.unique(tets[:, :4], return_inverse=True)
    inv = inv.reshape(-1, 4)
    X = np.array([pos[int(n)] for n in ids], float)[inv]
    vol = np.abs(np.einsum("ij,ij->i", np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0]), X[:, 3] - X[:, 0])) / 6
    corner = np.einsum("ij,ejk->eik", _EXTRAP, gauss)
    acc, w = np.zeros((len(ids), 6)), np.zeros(len(ids))
    for k in range(4):
        np.add.at(acc, inv[:, k], corner[:, k] * vol[:, None])
        np.add.at(w, inv[:, k], vol)
    smooth = acc / w[:, None]
    rec = np.einsum("ij,ejk->eik", GAUSS_BARY, smooth[inv])
    e2 = np.maximum(_energy(rec - gauss, young, nu), 0.0).mean(1) * vol
    edges = [np.linalg.norm(X[:, a] - X[:, b], axis=1) for a in range(4) for b in range(a)]
    # 每个角点的误差：周围单元按体积平均的误差能密度，开方后对全体平均能量密度取比（画图用）
    en = np.zeros(len(ids))
    for k in range(4):
        np.add.at(en, inv[:, k], e2)
    return {"e2": e2, "total2": float((np.maximum(_energy(rec, young, nu), 0.0).mean(1) * vol).sum()), "center": X.mean(1),
            "size": np.mean(edges, axis=0), "volume": vol, "node_ids": ids, "node_density": en / w}


def summary(parts: list[dict], skip: list[np.ndarray] | None = None) -> dict:
    """总相对误差 η = √(Σe² / Σ能量)；skip 给出要排除的单元（到了尺寸下限的地方）时另给排除后的"""
    e2 = sum(float(p["e2"].sum()) for p in parts)
    tot = sum(p["total2"] for p in parts)
    if tot <= 0:
        return {"error_ratio": None}
    out = {"error_ratio": round(math.sqrt(e2 / tot), 6)}
    if skip is not None:
        out["error_ratio_elsewhere"] = round(math.sqrt(sum(float(p["e2"][~s].sum()) for p, s in zip(parts, skip)) / tot), 6)
    return out


def next_sizes(parts: list[dict], target: float, h0: list[float]) -> tuple[list[tuple[np.ndarray, np.ndarray]], int]:
    """各实体下一轮的尺寸场 (形心, 尺寸) 与预计单元数：把误差均摊到每个单元"""
    n = sum(len(p["e2"]) for p in parts)
    tot = sum(p["total2"] for p in parts)
    allow = target * math.sqrt(tot / n)
    out, count = [], 0.0
    for p, h in zip(parts, h0):
        xi = np.maximum(np.sqrt(p["e2"]) / allow, 1e-6)
        s = np.clip(p["size"] * xi ** (-1 / RATE), p["size"] / SHRINK_MAX, p["size"] * GROW_MAX)
        s = np.clip(s, h / FLOOR_RATIO, h)
        out.append((p["center"], s))
        count += float((p["volume"] / (0.12 * s ** 3)).sum())        # 棱长 s 的正四面体体积 0.118 s³
    return out, int(count)


def at_floor(parts: list[dict], target: float, h0: list[float]) -> list[np.ndarray]:
    """尺寸已经到下限、误差仍超过均摊值的单元（奇异点附近，或该处要的网格比下限还细）；总误差本来就达到目标时没有"""
    if sum(float(p["e2"].sum()) for p in parts) <= target ** 2 * sum(p["total2"] for p in parts):
        return [np.zeros(len(p["e2"]), bool) for p in parts]
    n = sum(len(p["e2"]) for p in parts)
    allow2 = target ** 2 * sum(p["total2"] for p in parts) / n
    return [(p["size"] <= 1.6 * h / FLOOR_RATIO) & (p["e2"] > allow2) for p, h in zip(parts, h0)]
