"""问渠CAM 三维开粗、残料开粗（ADR-0167，对标清单 B1、B2）：FreeCAD 里把零件三角化，交给 analysis.cam.rough3d 分层，
每层用 FreeCAD Adaptive 的清料核心（libarea Adaptive2d，恒定切削负荷）出二维刀路，再拼成中间格式动作。

程序坐标：XY 与零件相同，Z0 在零件顶面（同 cam_fc）。刀轴竖直（三轴）。
"""

from __future__ import annotations

import itertools

import numpy as np

from analysis.cam import rough3d as R3

KINDS = ("rough3d", "rest3d")


class Rough3dError(ValueError):
    pass


def tool_spec(t: dict) -> dict:
    """cam-tool/1 刀具 → rough3d 的刀具外形 spec"""
    d = float(t["diameter_mm"])
    k = t["kind"]
    if k == "ball_endmill":
        return {"kind": "ballend", "d": d}
    if k == "bull_endmill":
        return {"kind": "bullnose", "d": d, "corner_r": float(t["corner_radius_mm"])}
    if k in ("flat_endmill", "face_mill"):
        return {"kind": "endmill", "d": d}
    raise Rough3dError(f"三维开粗要用平底、牛鼻或球头铣刀，{t.get('name', t.get('id'))} 是 {k}")


def ref_tool(spec: dict) -> dict | None:
    """残料来源 = 参考刀（ADR-0266）：spec["rest_ref"] = {"d": 直径, "corner_r": 刀尖圆角} → rough3d 刀具外形；来源是前面工序时 None"""
    ref = spec.get("rest_ref")
    if not ref:
        return None
    d = float(ref["d"])
    rc = min(max(float(ref.get("corner_r") or 0.0), 0.0), d / 2)
    if rc <= 1e-9:
        return {"kind": "endmill", "d": d}
    if rc >= d / 2 - 1e-9:
        return {"kind": "ballend", "d": d}
    return {"kind": "bullnose", "d": d, "corner_r": rc}


HOLDER_CLEAR_MM = 1.0    # 刀杆、刀柄离零件的间隙（Fusion 的 Shaft / Holder Clearance，ADR-0262）


def holder_parts(t: dict) -> list[tuple[float, float, float]]:
    """刀具 → 刀杆、刀柄的圆柱段 [(离刀尖的起高, 半径, 间隙)]（ADR-0262）。刃长以上是刀杆（没写刃长按 2 倍直径；比刀刃粗才查），
    伸出长以上是刀柄外形（各段按大端半径）；没写伸出长就不查刀杆以上，没写刀柄外形就不查刀柄"""
    d = float(t["diameter_mm"])
    out = []
    flute = float(t.get("flute_length_mm") or 2 * d)
    stick = t.get("stickout_mm")
    shank_r = float(t.get("shank_diameter_mm") or d) / 2
    if stick and float(stick) > flute and shank_r > d / 2 + 1e-9:
        # 刀杆不比刀刃粗就不查：刀位图本来就把刀刃当成往上无限长的圆柱，刀杆在它里面；
        # 加 1 mm 间隙去查只会让刀贴不了比刃长还深的直壁（ADR-0258 侧面方腔，原来能铣到的墙根少铣 0.3 mm）
        out.append((flute, shank_r, HOLDER_CLEAR_MM))
    prof = (t.get("holder") or {}).get("profile_mm") or []
    for (r0, z0), (r1, z1) in itertools.pairwise(prof):
        if z1 > z0:
            out.append((float(z0), float(max(r0, r1)), HOLDER_CLEAR_MM))
    return out


def R3_spec(prog_op: dict) -> dict:
    """已出的工序（中间格式，tool 是 cam_fc.sim_tool 的结果）→ 算残料用的刀具外形（钻头、丝锥等按直径的平底算）"""
    st = prog_op["tool"]
    k = {"ballend": "ballend", "bullnose": "bullnose"}.get(st.get("kind"), "endmill")
    out = {"kind": k, "d": float(st["d"])}
    if k == "bullnose":
        out["corner_r"] = float(st["corner_r"])
    return out


def triangles(shape, top: float, deflection: float) -> np.ndarray:
    """零件三角网格（程序坐标：z 减去零件顶面）"""
    pts, facets = shape.tessellate(deflection)
    P = np.array([[p.x, p.y, p.z - top] for p in pts], float)
    F = np.array(facets, int)
    if not len(F):
        raise Rough3dError("零件三角化失败（没有面）")
    return P[F]


def _seed_c_rand(seed: int = 1) -> bool:
    """给 C 运行库的 rand() 定种子（#1291）。Adaptive2d 找进刀角时用 rand() 取试探角、自己从不设种子，
    同一进程里连着算两次，同样的输入就出不同的刀路。FreeCAD 与本进程共用同一份 C 运行库；取不到时返回 False，照旧能算"""
    import ctypes
    import sys

    try:
        lib = ctypes.CDLL("ucrtbase") if sys.platform == "win32" else ctypes.CDLL(None)
        lib.srand(ctypes.c_uint(seed))
    except (OSError, AttributeError):
        return False
    return True


STAY_RATIO = 3.0       # 不抬刀最大距离 = 3 倍刀径（Adaptive2d keepToolDownDistRatio，ADR-0167 起的做法）


def _v26() -> bool:
    import FreeCAD

    return int(FreeCAD.Version()[0]) >= 26


def adaptive_level(region, stock, d: float, step_over_pct: float, tol: float = 0.1, *, helix_d: float = 0.0,
                   stay_ratio: float = STAY_RATIO, cleared=None) -> list[dict]:
    """一层：区域多边形（刀扫过的范围）+ 有料的多边形 → Adaptive2d 结果（ClearingInside，不留余量——余量已在区域里）。
    helix_d：螺旋下刀最大直径（0 = Adaptive2d 自动）；stay_ratio：不抬刀最大距离 ÷ 刀径（ADR-0273）。
    cleared：区域里已经没有料的地方（26.3 用）。26.3 的 Adaptive2d 把料多边形以外都当成可以走的空气，残料清角时那里可能是型腔的墙，
    刀会从墙里进来；所以关掉“走到料外”，改成明确告诉它哪里已经铣空"""
    import area

    v26 = hasattr(area.Adaptive2d(), "helixRampTargetDiameter")

    def make(shrink: bool = False):
        a = area.Adaptive2d()
        a.stepOverFactor = 0.01 * float(step_over_pct)
        a.toolDiameter = d
        if v26:                           # 26.3 改名；0（自动）时 1.1 取 0.75 倍刀径，26.3 取 1 倍，以为铣掉的一圈更大，直插下刀后快移会撞上
            a.helixRampTargetDiameter = float(helix_d) or 0.75 * float(d)
            a.helixRampMinDiameter = 0.0 if shrink else a.helixRampTargetDiameter
        else:
            a.helixRampDiameter = float(helix_d)
        a.keepToolDownDistRatio = float(stay_ratio)
        a.stockToLeave = 0.0
        a.tolerance = tol
        a.forceInsideOut = v26 and cleared is not None
        a.finishingProfile = False        # 侧壁精修不在开粗里做（区域边界是格子台阶，修了也不准）
        a.opType = area.AdaptiveOperationType.ClearingInside
        return a

    path2d = [[[float(x), float(y)] for x, y in p] + [[float(p[0][0]), float(p[0][1])]] for p in region]
    stock2d = [[[float(x), float(y)] for x, y in p] + [[float(p[0][0]), float(p[0][1])]] for p in stock]
    _seed_c_rand()                               # 每层都从同一个种子起：同样的输入出同样的刀路，跟前面算过什么无关
    if v26:                                      # 26.3：多一个参数“已经铣过的地方”
        done = [[[float(x), float(y)] for x, y in p] + [[float(p[0][0]), float(p[0][1])]] for p in cleared or []]
        res = make().Execute(stock2d, path2d, done, lambda _paths: False)
        if any(r.StartPointNotFound for r in res):   # 窄处放不下这么大的螺旋：才让它缩小。要换新对象：旧的把上一次的结果也留着，同一片会铣两遍
            _seed_c_rand()
            res = make(shrink=True).Execute(stock2d, path2d, done, lambda _paths: False)
    else:
        res = make().Execute(stock2d, path2d, lambda _paths: False)
    return [{"HelixCenterPoint": r.HelixCenterPoint, "StartPoint": r.StartPoint, "AdaptivePaths": r.AdaptivePaths} for r in res
            if not getattr(r, "StartPointNotFound", False)]      # 26.3：找不到下刀点的区域也返回，坐标是 (0, 0)，不能走


def moves(shape, spec: dict, *, top: float, stock_lo, stock_hi, prev_ops=(), stock_top=None, stock_model=None) -> tuple[list[dict], dict]:
    """三维开粗（spec["type"] == "rough3d"）或残料开粗（"rest3d"，prev_ops = 前面工序 [(rough3d 刀具 spec, 动作表)]）
    → (动作表, 摘要 {"levels", "cells"})。出刀路后逐点查过切，有就报错不出程序。
    stock_top：料顶函数（ADR-0258：倾斜面里斜放的毛坯、别的方向的工序铣过之后的料，analysis.cam.rest5x.top_fn），前面的工序已经算在里面。
    stock_model：毛坯模型的料顶函数（ADR-0337）：按它判每层哪里有料（整块料，不按残料的办法），模型外面是空气"""
    t = spec["tool"]
    ts = tool_spec(t)
    tol = float(spec.get("tolerance_mm", 0.1))
    radial = float(spec.get("stock_to_leave", spec.get("allow_side", 0.3)))       # 面板的侧壁 / 底面余量（没填用 0.3）
    axial = float(spec.get("stock_to_leave_axial", spec.get("allow_floor", radial)))
    tri = triangles(shape, top, min(tol / 2, 0.05))
    rest = spec["type"] == "rest3d"
    ref = ref_tool(spec) if rest else None
    if ref and ref["d"] <= ts["d"] + 1e-9:
        raise Rough3dError(f"残料开粗的参考刀（φ{ref['d']:g}）要比本工序的刀（φ{ts['d']:g}）大，不然没有残料")
    if rest and not ref and not prev_ops and stock_top is None:
        raise Rough3dError("残料开粗前面要有别的铣削工序（它只铣前面工序剩下的料）；零件在别处开过粗的，残料来源选“参考刀”")
    bnd = dict(spec.get("boundary") or {})
    bad_keys = [k for k in ("contact_point", "surf_mode", "contact_only") if bnd.get(k)]
    if bad_keys:                                  # ADR-0273：这三项只对三维精加工有意义
        raise Rough3dError("三维开粗的加工边界不支持按接触点判边界、只铣 / 避开选中面、只在接触零件处走刀（这些只对三维精加工有用）")
    order = str(spec.get("rough_order") or "depth")
    ramp = str(spec.get("ramp_type") or "helix")
    if order not in R3.ORDERS:
        raise Rough3dError(f"没有这种排序：{order}（depth = 按层，area = 按区域）")
    if ramp not in R3.RAMPS:
        raise Rough3dError(f"没有这种下刀方式：{ramp}（helix = 螺旋，plunge = 直插，predrill = 预钻孔）")
    stay = float(spec.get("stay_down_mm") or 0.0)
    helix_d = float(spec.get("helix_d_mm") or 0.0)
    if stay < 0 or helix_d < 0:
        raise Rough3dError("不抬刀距离、螺旋直径不能是负的")
    if helix_d and helix_d <= ts["d"]:
        raise Rough3dError(f"螺旋直径（{helix_d:g}）要比刀径（{ts['d']:g}）大，螺旋才走得出来")
    try:
        pl = R3.plan(tri, stock_lo, stock_hi, ts, stepdown=float(spec["step_down_mm"]), radial=radial, axial=axial, tol=tol,
                     fine=spec.get("fine_step_mm"), flat_detect=bool(spec.get("flat_detect", True)),
                     rest_ops=list(prev_ops) if rest and prev_ops and not ref else None, ignore=spec.get("ignore_mm"),
                     stock_top=stock_top, stock_model=stock_model, parts=holder_parts(t), ref_tool=ref,
                     boundary={k: v for k, v in bnd.items() if k in ("mode", "polys", "contain", "offset_mm", "avoid_polys", "avoid_clear_mm")}
                     or None, order=order)
    except ValueError as e:
        raise Rough3dError(str(e)) from e
    safe = float(stock_hi[2]) + float(spec.get("safe_mm", 5.0))
    f = float(spec["feed_mm_min"])
    fp = float(spec.get("plunge_mm_min", f / 3))
    out: list[dict] = []
    holes: list = []                              # 预钻孔下刀的下刀点（ADR-0298）
    bl = pl.get("blocked") or {}
    if bl.get("cells"):                           # 刀杆、刀柄挡着、刀下不去的地方（ADR-0262）：写进程序注释和工序说明
        out.append({"t": "comment", "text": f"刀杆刀柄避让：约 {bl['area_mm2']:.0f} mm² 刀下不到位，最多少铣 {bl['max_mm']:.2f} mm（换伸出更长的刀或另开工序）"})
    if not pl.get("fine", True):                  # ADR-0291：大件按原来的格子算，墙边余量可能多留
        out.append({"t": "comment", "text": f"零件大，按粗格子算：墙边、竖壁可能比余量多留最多 {R3.coarse_extra(pl['grid']):.2f} mm，精加工前请留意"})
    at = R3.adaptive_tol(pl["grid"], pl.get("fine", True))
    for L in pl["levels"]:
        z_above = float(L.get("above", stock_hi[2]))
        if not L["region"] or not L["stock_poly"]:
            continue
        lv: list[dict] = []
        hl: list = []
        for extra in (0.0, at):                   # ADR-0291：这一层自查有过切（Adaptive2d 按公差越出区域），区域再收一个公差重算
            region = L["region"] if not extra else R3.region_polys(L["reach"], pl["grid"], ts["d"] / 2, L["main"],
                                                                   pl.get("fine", True), extra=extra)
            if not region:
                lv = []
                break
            res = adaptive_level(region, L["stock_poly"], ts["d"], float(spec.get("step_over_pct", 20)), at,
                                 helix_d=helix_d, stay_ratio=stay / ts["d"] if stay > 0 else STAY_RATIO,
                                 cleared=R3.polygons(R3.dilate(L["reach"], pl["grid"], ts["d"] / 2) & ~L["stock"], pl["grid"])
                                 if _v26() else None)
            if stock_top is not None:             # ADR-0258：没料的区域（零件外圈）Adaptive2d 只给一个下刀点，不去那里空下刀
                res = [r for r in res if r["AdaptivePaths"]]
            if _v26() and ramp == "helix":
                R3.air_entries(res, L["reach"], L["left"], pl["grid"], ts["d"] / 2)
            hl = []                               # 重算时只记最后采用那次的下刀点
            lv = R3.level_moves(res, L["z"], z_above, safe=safe, lift=float(spec.get("lift_mm", 0.5)),
                                helix_deg=float(spec.get("helix_deg", 2.0)), f=f, f_plunge=fp,
                                cl=pl.get("cl_link", pl["cl"]), grid=pl["grid"], ramp=ramp, ramp_clear=float(spec.get("ramp_clear_mm", 0.5)), holes=hl) if res else []
            if not R3.check_moves(lv, pl["cl"], pl["grid"]):
                break
        if lv:
            holes += hl
            out += [{"t": "comment", "text": f"三维{'残料' if rest else ''}开粗 Z{L['z']:.3f}"}] + lv
    fo = spec.get("feed_opt")
    if fo:                                        # 拐角降速（ADR-0273）
        pct = float(fo.get("feed_pct", 50.0))
        if not 0 < pct <= 100:
            raise Rough3dError("拐角降速的进给百分比要在 0–100 之间")
        out = R3.corner_feed(out, f, max_deg=float(fo.get("max_deg", 10.0)), dist=float(fo.get("dist_mm", 2.0)),
                             f_red=f * pct / 100.0, chord=max(ts["d"] / 4, 0.2))
    bad = R3.check_moves([m for m in out if m["t"] != "comment"], pl["cl"], pl["grid"])
    if bad:
        raise Rough3dError("三维开粗刀路自查有过切，不出程序：" + "；".join(bad))
    info = {"levels": len(pl["levels"]), "cells": int(pl["cl"].size)}
    if ramp == "predrill":
        info["holes"] = R3.merge_holes(holes, float(stock_hi[2]))
    return out, info
