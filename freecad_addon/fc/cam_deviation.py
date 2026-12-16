"""色差图（ADR-0106 Q2 第 6 步）：加工完的在制毛坯与零件模型比。

铣：零件形体三角化（FreeCAD tessellate），换到程序坐标（Z0 在零件顶面），按回放的同一套 dexel 网格算成射线区间，
    与加工后的毛坯比（analysis.cam.dexel.compare：毛坯表面点在零件里为过切，在外为残留，距离先按到零件表面采样点的最近距离（只会偏大）；
    过切点与最大残留再按到零件三角网格的精确距离重算）；
    画面按 Z 向射线：每格“毛坯顶面 − 零件顶面”上色（零件这一格没有材料时整根都是残留）。
车：零件模型读出的轮廓（作业的零件数据）就是比对目标，按半径网格比（analysis.cam.replay.lathe_deviation）。
"""

from __future__ import annotations

import numpy as np

from analysis.cam import dexel as DX
from analysis.cam import replay as R
from analysis.cam import resolution_unknown
from freecad_addon.fc import cam_objects as CO

TOL = 0.02          # 色差图的公差带（mm）：在 ±TOL 内画绿
TESS = 0.005        # 零件三角化的弦高（mm）：要比 TOL 小得多，曲面三角化的弦高不会被当成过切（ADR-0106 Q3b）


def model_triangles(shape, z_shift: float, tol: float = TESS) -> np.ndarray:
    """FreeCAD 形体 → 三角形 (n, 3, 3)，z 减去 z_shift（换到程序坐标）"""
    pts, faces = shape.tessellate(tol)
    P = np.array([[p.x, p.y, p.z - z_shift] for p in pts], float)
    F = np.array(faces, int)
    return P[F] if len(F) else np.zeros((0, 3, 3))


KINDS = {"endmill": "endmill", "ballend": "ballend", "chamfer": "chamfer", "bullnose": "bullnose", "taper": "taper", "barrel": "barrel"}


def engrave_part(part, engrave) -> None:
    """零件 dexel 按刻字 / 刻线工序的刀路刻掉（ADR-0241：刻进零件是有意的，不算过切）。engrave：程序结果里的 [{"tool", "moves"}]"""
    for e in engrave or []:
        t = e["tool"]
        sp = {"kind": KINDS.get(t.get("kind", "endmill"), "endmill"), "d": float(t["d"])}
        for k in ("tip_d", "angle", "half_angle", "corner_r", "L", "form", "seg_r", "taper"):
            if t.get(k) is not None:
                sp[k] = t[k]
        tool = DX.Tool.from_spec(sp)
        prev = None
        for x, y, z, feed in e["moves"]:
            p = (float(x), float(y), float(z))
            if feed and prev is not None and p != prev:
                part.cut(tool, prev, p)
            prev = p


def part_dexel(rp: R.Replay, shape, z_top: float, engrave=None):
    """零件模型 → 与回放毛坯同一网格的 dexel（程序坐标）→ (dexel, 三角形)；剖切比对（ADR-0240）、色差共用。
    engrave：刻字 / 刻线工序的刀路，零件先按它刻掉（ADR-0241）"""
    final = rp.final_stock()
    part = DX.Dexel(final.lo, final.hi, final.h)
    tris = model_triangles(shape, z_top)
    for k in range(3):
        part._set_from_triangles(k, tris)
    engrave_part(part, engrave)
    return part, tris


def mill_deviation(rp: R.Replay, shape, z_top: float, tol: float = TOL, engrave=None) -> dict:
    final = rp.final_stock()                                       # 只要最后的毛坯：一次减去全部扫掠（ADR-0247）
    part, tris = part_dexel(rp, shape, z_top, engrave)
    c = DX.compare(final, part, tol, tris=None if engrave else tris)   # 刻过字的零件和模型网格不一样：距离按刻后零件的表面点算
    # 画面：Z 向每格的顶面差
    top_s = np.fmax.reduce(np.nan_to_num(final.E[2], nan=-np.inf), -1)
    top_p = np.fmax.reduce(np.nan_to_num(part.E[2], nan=-np.inf), -1)
    bot_s = np.fmin.reduce(np.nan_to_num(final.S[2], nan=np.inf), -1)
    with np.errstate(invalid="ignore"):                          # 没有材料的格：inf − inf，画面里也不画
        cell_dev = np.where(np.isfinite(top_p), top_s - top_p, top_s - bot_s)
    stride = max(1, int(max(final.n[0], final.n[1]) // 160))
    v, t, cells = R.height_mesh(final, stride=stride, cells=True)
    dev = cell_dev[cells[:, 0], cells[:, 1]] if len(cells) else np.zeros(0)
    return {"over_max": c["over_max"], "under_max": c["under_max"], "over": c["over"], "at": c["at"], "tol": tol,
            "h": final.h, "mesh": (v, t, dev)}


def for_job(job, rp: R.Replay, side: str, engrave=None):
    """回放窗口的色差：铣用零件模型；车用零件数据里的轮廓。没有模型时返回 None"""
    if rp.lathe:
        return R.lathe_deviation(rp, tol=TOL)
    if job.Model is None:
        return None
    z_top = CO.to_model(job, side, 0.0, 0.0, 0.0)[2]
    return mill_deviation(rp, job.Model.Shape, z_top, engrave=engrave)


def checks_for(job, rp: R.Replay, side: str, engrave=None) -> list[dict]:
    """计算并检查时加进检查清单的三维比对结论（铣）：过切 = 错误；残留只报最大值（提示）"""
    if rp.lathe or job.Model is None or not rp.frames:
        return []
    res = for_job(job, rp, side, engrave)
    out = []
    if res["over"]:
        x, y, z = res["at"]
        out.append({"line": None, "level": "error",
                    "text": f"三维比对：切进零件模型最多 {res['over_max']:.3f} mm（X{x:.2f} Y{y:.2f} Z{z:.2f} 附近；网格 {res['h']:.2f} mm，误差半格）"})
    out += resolution_unknown(res["h"], TOL, "三维比对的 dexel ")        # ADR-0188：网格与公差挂钩（书 25 章⑥）
    if res["under_max"] > TOL:
        out.append({"line": None, "level": "warn",
                    "text": f"三维比对：比零件模型多留最多 {res['under_max']:.3f} mm（网格 {res['h']:.2f} mm；量的是加工面到零件表面的最近距离，"
                            "尖的内转角处沿角平分线的最厚处比这个大；看色差图哪里没铣到）"})
    return out
