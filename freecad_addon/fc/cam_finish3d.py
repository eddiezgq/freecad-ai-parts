"""问渠CAM 三维精加工四件套（ADR-0168，对标清单 B5–B8）：FreeCAD 里把零件三角化，交给 analysis.cam.finish3d 出刀路，
再拼成中间格式动作：陡缓分区（steep_shallow）、等残高（scallop）、清根（pencil）、三维残料精加工（rest_finish）、
平坦区（flat，ADR-0188）、螺旋（spiral）、放射（radial，ADR-0231）。

程序坐标：XY 与零件相同，Z0 在零件顶面（同 cam_fc）。刀轴竖直（三轴）。
"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam import boundary as BD
from analysis.cam import finish3d as F3

KINDS = ("steep_shallow", "scallop", "pencil", "rest_finish", "flat", "spiral", "radial", "parallel", "zlevel", "project", "flowline", "blend")
TITLES = {"steep_shallow": "陡缓分区精加工", "scallop": "等残高精加工", "pencil": "清根", "rest_finish": "三维残料精加工",
          "flat": "平坦区精加工", "spiral": "螺旋精加工", "radial": "放射精加工", "parallel": "平行精加工",
          "zlevel": "等高精加工", "project": "投影精加工", "flowline": "流线精加工", "blend": "混合精加工"}
# 三维残料精加工的参考刀：前面这些工序里最后一把（ADR-0168 第 2 节 6）
FINISH_KINDS = ("steep_shallow", "scallop", "pencil", "rest_finish", "flat", "spiral", "radial", "parallel", "zlevel", "project", "flowline", "blend", "surface",
                "waterline")


class Finish3dError(ValueError):
    pass


def stock_sides(shape, min_area: float = 1.0) -> tuple:
    """零件外形框四边（x 小、x 大、y 小、y 大）上有没有竖直平面——有，这一边的零件侧面就是毛坯侧面（毛坯取零件包围盒），
    三维精加工刀心不出这一边（ADR-0173）"""
    bb = shape.BoundBox
    out = [False] * 4
    for f in shape.Faces:
        if type(f.Surface).__name__ != "Plane" or f.Area < min_area:
            continue
        b = f.BoundBox
        n = f.normalAt(*f.ParameterRange[::2])
        if abs(n.z) > 1e-6:
            continue
        if b.XLength < 1e-6 and n.x < 0 and abs(b.XMin - bb.XMin) < 1e-6:
            out[0] = True
        elif b.XLength < 1e-6 and n.x > 0 and abs(b.XMax - bb.XMax) < 1e-6:
            out[1] = True
        elif b.YLength < 1e-6 and n.y < 0 and abs(b.YMin - bb.YMin) < 1e-6:
            out[2] = True
        elif b.YLength < 1e-6 and n.y > 0 and abs(b.YMax - bb.YMax) < 1e-6:
            out[3] = True
    return tuple(out)


def face_triangles(shape, top: float, deflection: float, names) -> tuple:
    """整件三角网格按面逐个取（先整件三角化，各面沿用同一套三角形，面与面之间不留缝）→ (整件, 选中面)（ADR-0268）"""
    import numpy as np

    shape.tessellate(deflection)
    want = set(names)
    bad = [n for n in want if not n.startswith("Face") or not n[4:].isdigit() or not 1 <= int(n[4:]) <= len(shape.Faces)]
    if bad:
        raise Finish3dError(f"选中的面不在零件上：{'、'.join(sorted(bad))}")
    allt, sel = [], []
    for i, f in enumerate(shape.Faces, 1):
        pts, facets = f.tessellate(deflection)
        if not facets:
            continue
        P = np.array([[p.x, p.y, p.z - top] for p in pts], float)[np.array(facets, int)]
        allt.append(P)
        if f"Face{i}" in want:
            sel.append(P)
    if not sel:
        raise Finish3dError("选中的面三角化后是空的")
    return np.concatenate(allt), np.concatenate(sel)


def _ss_order(res: dict, spec: dict) -> list:
    """陡缓分区 / 三维残料精加工的刀路顺序（ADR-0269 决策 3、4）：陡区按层（最近邻）或按墙；先陡后缓（缺省）或先缓后陡；
    缓处按最近邻排（残料区里碎段多，ADR-0169）"""
    st, sh = res["steep"], res["shallow"]
    lv = res.get("steep_level") or [0] * len(st)
    gp = res.get("steep_group") or [0] * len(st)
    mode = str(spec.get("steep_order", "level"))
    if spec.get("steep_first", True):
        raw = F3.steep_order(st, lv, gp, mode)
        return raw + F3.order_paths(sh, start=raw[-1][-1] if raw else None)
    raw = F3.order_paths(sh)
    return raw + F3.steep_order(st, lv, gp, mode, start=raw[-1][-1] if raw else None)


def flow_curves(shape, names, so: float, along: str = "u") -> list:
    """流线（ADR-0364）：选中面的参数线（along = u 沿 u 走、v 固定一条条排；v 反过来）→ XY 折线表，往复（每个面里隔一条反向）。
    排线按三维行距（ADR-0369）：下一条与上一条在 33 个取样位置上的最大三维距离 = 行距（参数不均匀的面也不超行距）；
    只留在面的修剪范围里的点（isPartOfDomain），断开处分段"""
    import itertools

    def length(pts):
        return sum((p - q).Length for p, q in itertools.pairwise(pts))

    out = []
    nf = len(shape.Faces)
    for n in names:
        if not (str(n).startswith("Face") and str(n)[4:].isdigit() and 1 <= int(str(n)[4:]) <= nf):
            continue                                       # 面名对不上：跳过，后面按“取不出流线”报
        f = shape.Faces[int(str(n)[4:]) - 1]
        u0, u1, v0, v1 = f.ParameterRange
        if along == "v":
            u0, u1, v0, v1 = v0, v1, u0, u1

        def at(a, b, f=f):
            return f.valueAt(a, b) if along == "u" else f.valueAt(b, a)

        def inside(a, b, f=f):
            return f.isPartOfDomain(a, b) if along == "u" else f.isPartOfDomain(b, a)

        stations = [u0 + (u1 - u0) * k / 32 for k in range(33)]

        def pts_at(b, stations=stations, at=at, inside=inside):
            out_p = []
            for a in stations:
                if inside(a, b):
                    p = at(a, b)
                    out_p.append((p.x, p.y, p.z))
                else:
                    out_p.append((math.nan, math.nan, math.nan))
            return out_p

        params = F3.step_params(pts_at, v0, v1, so)
        alen = max(length([at(u0 + (u1 - u0) * k / 64, v) for k in range(65)]) for v in (v0, 0.5 * (v0 + v1), v1))
        ns = min(4000, max(16, math.ceil(alen / 0.2)))
        for i, b in enumerate(params):
            runs, run = [], []
            for k in range(ns + 1):
                a = u0 + (u1 - u0) * k / ns
                if inside(a, b):
                    p = at(a, b)
                    run.append([float(p.x), float(p.y)])
                else:
                    if len(run) >= 2:
                        runs.append(run)
                    run = []
            if len(run) >= 2:
                runs.append(run)
            out += [r[::-1] for r in runs[::-1]] if i % 2 else runs
    return out


def moves(shape, spec: dict, *, top: float, stock_hi_z: float, prev_ops=()) -> tuple[list[dict], dict]:
    """三维精加工 → (动作表, 摘要)。出刀路后逐点查过切，有就报错不出程序。

    prev_ops：前面已出的工序 [(类型, rough3d 刀具 spec)]，三维残料精加工从里面取参考刀（最后一把精加工刀）。
    spec 里可选：tolerance_mm（公差，缺省 0.01）、cusp_mm（残留高度，缺省 0.005）、step_over_mm（行距，填了就不按残留高度算）、
    step_down_fixed_mm（固定层深）、threshold_deg（分界角，缺省 45）、overlap_mm（重叠距离，缺省 = 行距）、
    wall_clearance_mm（离陡壁距离）、angle_deg（平行角度；"slope" = 沿缓区等高线方向，ADR-0188）、flat_deg（陡缓分区：坡度小于它的
    让给平坦区工序；平坦区工序：只铣坡度小于它的地方，缺省 0.1° 即真平面，ADR-0188）、bitangency_deg（双切角，缺省 20）、pencil_offsets（清根偏置次数）、
    pencil_overthick_mm（清根加厚）、pencil_order（shortest / inside_out / outside_in）、pencil_dir（any / climb / conventional / both）、
    pencil_updown（both / down / up）——清根（ADR-0271）、pencil_unlimited、pencil_slope_from_deg / pencil_slope_to_deg——清根不限偏置、坡度范围（ADR-0360）、updown（both / down / up）、depth_passes、depth_step_mm——平行精加工只下坡 / 多层（ADR-0358）、z_order（level / area）——等高精加工按岛排序（ADR-0359）、project_curves（XY 折线表）、project_depth_mm——投影精加工（ADR-0363）、flow_faces（面名表）、flow_dir（u / v）——流线精加工（ADR-0364）、blend_curves（两条 XY 折线）、blend_mode（along / across）——混合精加工（ADR-0370）、rest_ref（指定参考刀 {d, corner_r}）、rest_pattern（steep_shallow / along /
    across）——三维残料精加工（ADR-0272；顺角、横角也用 bitangency_deg）、
    center_xy / r_in_mm / r_out_mm / inward（螺旋、放射的中心、内外半径、螺旋由外向里，ADR-0231）、
    rest_thickness_mm（残料厚度阈值，缺省 5 × 公差）、ref_tool（参考刀，cam-tool/1）、allow_side / allow_floor（余量，缺省 0）、safe_mm、
    boundary（加工边界，ADR-0268：mode none / box / silhouette / curves、polys 封闭线 [[x, y], …]、contain center / inside / outside、
    offset_mm、contact_point、avoid_polys、surf_faces ["FaceN"] + surf_mode touch / avoid、avoid_clear_mm、contact_only）、
    shallow_type（parallel / scallop）、continuous（陡区连续螺旋；缓区走等残高时缓区也接，ADR-0368）、steep_first（缺省 True）、steep_order（level / region）——陡缓分区、三维残料精加工（ADR-0269）、
    scallop_order（outside_in / inside_out / shortest）、scallop_dir（any / climb / conventional / both）、scallop_passes（0 = 不限）、scallop_spiral（连续螺旋，ADR-0367）、
    smooth_mm（偏置倒圆）、junction（交汇处补刀）——等残高（ADR-0270；后两项陡缓分区的缓区等残高也用）、
    floor_z（最低到哪里，程序坐标；平口钳装夹时是钳口顶面 + 间隙）、contain（auto / inside / outside：刀心出不出零件外形，
    auto = 哪一边零件侧面就是毛坯侧面（竖直平面贴在外形框上），那一边刀心不出——毛坯面不用精加工，ADR-0173）。"""
    from . import cam_rough3d

    kind = spec["type"]
    t = spec["tool"]
    try:
        ts = cam_rough3d.tool_spec(t)
    except cam_rough3d.Rough3dError as e:
        raise Finish3dError(str(e).replace("三维开粗", "三维精加工")) from e
    tol = float(spec.get("tolerance_mm", 0.01))
    radial = float(spec.get("allow_side", 0.0))
    axial = float(spec.get("allow_floor", radial))
    c = F3.Cutter.from_spec(ts, radial=radial)
    bspec = spec.get("boundary") or {}
    sm = str(bspec.get("surf_mode") or "none")
    touch = avoid = None
    if bspec.get("surf_faces") and sm in ("touch", "avoid"):     # 只铣 / 避开选中面（ADR-0268）：整件与选中面用同一批三角形
        tri, tri_sel = face_triangles(shape, top, max(tol / 2, 0.002), bspec["surf_faces"])
        touch, avoid = (F3.Mesh(tri_sel), None) if sm == "touch" else (None, F3.Mesh(tri_sel))
    else:
        tri = cam_rough3d.triangles(shape, top, max(tol / 2, 0.002))
    mesh = F3.Mesh(tri)
    lo, hi = mesh.bounds()
    floor = float(lo[2])
    if spec.get("floor_z") is not None:               # 底面不低于钳口顶面 + 间隙（ADR-0173：原来陡壁刀路沿零件外侧走到零件底面，撞钳口）
        floor = max(floor, float(spec["floor_z"]))
    sides = stock_sides(shape) if spec.get("contain", "auto") == "auto" else (
        (True,) * 4 if spec["contain"] == "inside" else (False,) * 4)
    region = F3.side_region(lo, hi, sides) if any(sides) else None
    title = spec.get("title", TITLES[kind])
    so = spec.get("step_over_mm")
    if so is None and c.rc <= 0 and kind != "flat":       # 平坦区工序按倾角算行距，平底刀也算得出（ADR-0188）
        so = 0.5 * float(t["diameter_mm"])           # 平底刀没有残留高度可算：缺省半个刀径
    so = None if so is None else float(so)
    cusp = float(spec.get("cusp_mm", 0.005))
    ss_kw = {"cusp": cusp, "stepover": so, "stepdown": spec.get("step_down_fixed_mm"), "stepdown_max": spec.get("step_down_max_mm"),
             "threshold_deg": float(spec.get("threshold_deg", 45.0)), "overlap": spec.get("overlap_mm"),
             "wall_clearance": float(spec.get("wall_clearance_mm", 0.0)), "angle_deg": spec.get("angle_deg"),
             "flat_deg": spec.get("flat_deg"), "shallow_type": str(spec.get("shallow_type", "parallel")),
             "continuous": bool(spec.get("continuous")), "smooth": float(spec.get("smooth_mm", 0.0)),
             "junction": bool(spec.get("junction"))}
    info: dict = {}
    note = ""                                          # 程序注释加的说明（ADR-0358）
    layers = (1, 0.0)                                  # 多层（层数, 层深），只对平行精加工（ADR-0358）
    try:
        if kind == "steep_shallow":
            res = F3.steep_shallow(mesh, c, lo[:2], hi[:2], tol=tol, floor=floor, contain=region, **ss_kw)
            raw = _ss_order(res, spec)
            so_ = res["stepover"]
            info = {"levels": len(res["levels"]), "steep": len(res["steep"]), "shallow": len(res["shallow"])}
            if res.get("shallow_spirals"):            # 缓区等残高连续螺旋（ADR-0368）
                info["shallow_spirals"] = res["shallow_spirals"]
                note += f"，缓区连续螺旋 {res['shallow_spirals']} 条"
        elif kind == "flat":                          # 平坦区（ADR-0188，书 15 章⑤）：圆鼻刀，行距按区域里实际最陡的面算
            res = F3.flat_finish(mesh, c, lo[:2], hi[:2], max_deg=float(spec.get("flat_deg") or 0.1), tol=tol, cusp=cusp, stepover=so,
                                 overlap=spec.get("overlap_mm"), angle_deg=spec.get("angle_deg"), floor=floor, contain=region)
            raw = F3.order_paths(res["paths"])
            so_ = res["stepover"]
            info = {"passes": len(raw), "slope_max_deg": round(res["slope_max_deg"], 2)}
        elif kind in ("spiral", "radial"):          # 螺旋、放射（ADR-0231）：中心缺省零件 XY 范围中点，外半径缺省盖住整个范围
            so_ = so if so is not None else (F3.cusp_stepover(c, cusp) or 0.5 * c.R)
            keep = None
            if region is not None:
                g = F3.NodeGrid.cover(lo[:2], hi[:2], 0.5, c.R + 0.5)
                rm = region(g)
                keep = lambda P: F3.lookup(rm, g, P)
            kw = {"stepover": so_, "center": spec.get("center_xy"), "r_in": float(spec.get("r_in_mm") or 0.0),
                  "r_out": None if spec.get("r_out_mm") is None else float(spec["r_out_mm"]), "tol": tol, "floor": floor, "keep": keep}
            raw = (F3.spiral(mesh, c, lo[:2], hi[:2], inward=bool(spec.get("inward")), **kw) if kind == "spiral"
                   else F3.radial(mesh, c, lo[:2], hi[:2], **kw))
            info = {"passes": len(raw)}
        elif kind == "parallel":                      # 平行精加工（ADR-0263）：问渠自己的精确刀位，角度、坡度范围、方向、交叉行
            so_ = so if so is not None else (F3.cusp_stepover(c, cusp) or 0.5 * c.R)
            keep = None
            if region is not None:
                g = F3.NodeGrid.cover(lo[:2], hi[:2], 0.5, c.R + 0.5)
                rm = region(g)
                keep = lambda P: F3.lookup(rm, g, P)
            raw = F3.parallel_finish(mesh, c, lo, hi, stepover=so_, angle_deg=spec.get("angle_deg"), tol=tol, floor=floor, keep=keep,
                                     slope_from=float(spec.get("slope_from_deg", 0.0)), slope_to=float(spec.get("slope_to_deg", 90.0)),
                                     direction=str(spec.get("direction", "both")), cross=bool(spec.get("cross")),
                                     updown=str(spec.get("updown", "both")))
            if spec.get("direction", "both") == "both" and spec.get("cross") and spec.get("updown", "both") == "both":
                raw = F3.order_paths(raw)             # 往复加交叉行：按最近邻排；单向、只下坡 / 只上坡不排（最近邻会把行反过来）
            info = {"passes": len(raw)}
            if spec.get("updown", "both") != "both":
                info["updown"] = spec["updown"]
                note += "，只下坡" if spec["updown"] == "down" else "，只上坡"
            layers = (int(spec.get("depth_passes", 1) or 1), float(spec.get("depth_step_mm", 0.0) or 0.0))
            if layers[0] > 1:                         # 多层（ADR-0358）：边界裁完、去完点再抬（裁边会重新落刀）
                if layers[0] > 50 or not layers[1] > 0.0:
                    raise Finish3dError(f"{title}：多层要 2–50 层、层深 > 0 mm（现在 {layers[0]} 层、层深 {layers[1]:g} mm）")
                info["depth_passes"] = layers[0]
                note += f"，分 {layers[0]} 层（层深 {layers[1]:g} mm）"
        elif kind == "project":                      # 投影精加工（ADR-0363）：草图曲线沿刀轴放到零件上
            curves = spec.get("project_curves") or []
            if not curves:
                raise Finish3dError(f"{title}：没有选曲线（选草图，开口、封闭的线都行）")
            raw = F3.project_curves(mesh, c, curves, tol, floor=floor)
            so_ = 0.0
            info = {"curves": len(raw)}
            pdepth = float(spec.get("project_depth_mm", 0.0) or 0.0)
            if pdepth < 0:
                raise Finish3dError(f"{title}：刻入深度不能是负数（要离开表面用轴向余量）")
            if pdepth > 0:
                info["depth"] = pdepth
                note += f"，刻入 {pdepth:g} mm"
        elif kind == "flowline":                     # 流线精加工（ADR-0364）：沿选中面的参数线走，行距按三维距离
            names = spec.get("flow_faces") or []
            if not names:
                raise Finish3dError(f"{title}：没有选面（选要顺着它的流向走的零件面）")
            so_ = so if so is not None else (F3.cusp_stepover(c, cusp) or 0.5 * c.R)
            along = str(spec.get("flow_dir", "u"))
            if along not in ("u", "v"):
                raise Finish3dError(f"{title}：流线方向只能是 u / v，不是 {along}")
            curves = flow_curves(shape, names, so_, along)
            if not curves:
                raise Finish3dError(f"{title}：选的面上取不出流线")
            raw = F3.project_curves(mesh, c, curves, tol, floor=floor)
            info = {"passes": len(raw), "faces": len(names)}
            note += f"，{len(names)} 个面、沿 {along} 向"
        elif kind == "blend":                        # 混合精加工（ADR-0370）：两条引导线之间渐变（沿）或横跨，行距按三维距离
            guides = spec.get("blend_curves") or []
            if len(guides) != 2:
                raise Finish3dError(f"{title}：要两条引导线（选两个草图，每个一条线），现在 {len(guides)} 条")
            so_ = so if so is not None else (F3.cusp_stepover(c, cusp) or 0.5 * c.R)
            bmode = str(spec.get("blend_mode", "along"))
            G = np.vstack([np.asarray(g, float).reshape(-1, 2) for g in guides])   # 排线量三维距离用的刀尖高度：先在网格上算一次精确刀位、插值
            gs = max(0.5, so_ / 4)
            gx = np.arange(G[:, 0].min() - gs, G[:, 0].max() + 2 * gs, gs)
            gy = np.arange(G[:, 1].min() - gs, G[:, 1].max() + 2 * gs, gs)
            GX, GY = np.meshgrid(gx, gy)
            GZ = F3.drop(mesh, c, np.column_stack([GX.ravel(), GY.ravel()]))["z"].reshape(GX.shape)
            GZ = np.where(np.isfinite(GZ), GZ, np.nan)

            def zgrid(P, gx=gx, gy=gy, GZ=GZ, gs=gs):
                fx = np.clip((P[:, 0] - gx[0]) / gs, 0, len(gx) - 1.000001)
                fy = np.clip((P[:, 1] - gy[0]) / gs, 0, len(gy) - 1.000001)
                i, j = fx.astype(int), fy.astype(int)
                u, v = fx - i, fy - j
                return ((1 - u) * (1 - v) * GZ[j, i] + u * (1 - v) * GZ[j, i + 1]
                        + (1 - u) * v * GZ[j + 1, i] + u * v * GZ[j + 1, i + 1])

            try:
                curves = F3.blend_curves(guides[0], guides[1], so_, mode=bmode, zfun=zgrid)
            except ValueError as e:
                raise Finish3dError(f"{title}：{e}") from e
            raw = F3.project_curves(mesh, c, curves, tol, floor=floor)
            info = {"passes": len(raw), "mode": bmode}
            note += "，沿引导线渐变" if bmode == "along" else "，横跨两条引导线"
        elif kind == "zlevel":                       # 等高精加工（ADR-0264）：问渠自己的等高，坡度范围、缓处加层、平缓处补刀、顺逆铣
            dz = spec.get("step_down_fixed_mm")
            if dz is None and spec.get("step_down_max_mm"):   # 层深不超过规则切深（刀具样本，同陡缓分区 ADR-0184）
                so_c = so if so is not None else F3.cusp_stepover(c, cusp)
                dz = min(float(so_c), float(spec["step_down_max_mm"])) if so_c else float(spec["step_down_max_mm"])
            res = F3.contour_finish(mesh, c, lo[:2], hi[:2], tol=tol, cusp=cusp, stepover=so, stepdown=dz,
                                    floor=floor, slope_from=float(spec.get("slope_from_deg", 0.0)),
                                    slope_to=float(spec.get("slope_to_deg", 90.0)), add_cuts=bool(spec.get("add_cuts", True)),
                                    flats=bool(spec.get("flats", True)), direction=str(spec.get("cut_dir", "climb")), contain=region,
                                    min_stepdown=spec.get("min_stepdown_mm"))
            raw = list(res["paths"])                  # 等高从上往下，不重排（重排会把下层挪到上层前面）
            zord = str(spec.get("z_order", "level"))
            if zord not in ("level", "area"):
                raise Finish3dError(f"{title}：顺序只能是 level（按层）/ area（按岛），不是 {zord}")
            n_area = 0
            if zord == "area" and raw:                # 按岛排序（ADR-0359）：一个岛从上铣到底再换下一个
                link = 2.0 * float(res["stepover"]) + float(res["stepdown"]) / math.tan(math.radians(15.0))
                raw, n_area = F3.area_order(raw, res["z"], link)
                note += f"，按岛排序，{n_area} 个岛"
            if res["flat"]:
                raw += F3.order_paths(res["flat"], start=raw[-1][-1] if raw else None)
            so_ = res["stepover"]
            info = {"levels": len(res["levels"]), "added": len(res["added"]), "flat": len(res["flat"]), "areas": n_area,
                    "flat_deg": round(res["flat_deg"], 2)}
        elif kind == "scallop":
            res = F3.scallop(mesh, c, lo[:2], hi[:2], tol=tol, cusp=cusp, stepover=so, floor=floor,   # 对标参数（ADR-0270）
                             order=str(spec.get("scallop_order", "outside_in")), direction=str(spec.get("scallop_dir", "any")),
                             max_levels=int(spec.get("scallop_passes", 0)), slope_from=float(spec.get("slope_from_deg", 0.0)),
                             slope_to=float(spec.get("slope_to_deg", 90.0)), smooth=float(spec.get("smooth_mm", 0.0)),
                             junction=bool(spec.get("junction")), spiral=bool(spec.get("scallop_spiral")))
            raw = list(res["paths"])
            so_ = res["stepover"]
            info = {"passes": len(raw)}
            if res.get("spirals"):                    # 连续螺旋（ADR-0367）
                info["spirals"] = res["spirals"]
                note += f"，连续螺旋 {res['spirals']} 条"
        elif kind == "pencil":
            so_ = so if so is not None else (F3.cusp_stepover(c, cusp) or 0.5 * c.R)
            p_ord, p_dir, p_ud = (str(spec.get("pencil_order", "shortest")), str(spec.get("pencil_dir", "any")),
                                  str(spec.get("pencil_updown", "both")))
            plain = p_ord == "shortest" and p_dir == "any" and p_ud == "both"     # 缺省 = 原来的做法（最近邻、可反走）
            p_unl = bool(spec.get("pencil_unlimited"))
            p_sf, p_st = float(spec.get("pencil_slope_from_deg", 0.0)), float(spec.get("pencil_slope_to_deg", 90.0))
            raw = F3.pencil(mesh, c, lo[:2], hi[:2], tol=tol, bitangency_deg=float(spec.get("bitangency_deg", 20.0)),
                            n_offsets=int(spec.get("pencil_offsets", 0)), stepover=so_, floor=floor, region=region,
                            overthickness=float(spec.get("pencil_overthick_mm", 0.0)),   # 对标参数（ADR-0271）
                            order=None if plain else p_ord, direction=p_dir, updown=p_ud,
                            unlimited=p_unl, slope_from=p_sf, slope_to=p_st)           # ADR-0360
            if plain:
                raw = F3.order_paths(raw)
            info = {"lines": len(raw)}
            if p_unl:
                note += "，不限偏置"
            if p_sf > 0.0 or p_st < 90.0:
                note += f"，坡度 {p_sf:g}°–{p_st:g}°"
        elif kind == "rest_finish":
            if spec.get("rest_ref"):                   # 指定参考刀（ADR-0272 第 1 条）：直径 + 刀尖圆角
                rr = spec["rest_ref"]
                d_ref, cr = float(rr["d"]), float(rr.get("corner_r", 0.0))
                if d_ref <= 0 or not 0 <= cr <= d_ref / 2:
                    raise Finish3dError(f"参考刀尺寸不对：直径 {d_ref}、刀尖圆角 {cr}")
                ref = F3.Cutter(d_ref / 2 + radial, cr + radial)
                if ref.R < c.R - 1e-9 or (abs(ref.R - c.R) <= 1e-9 and ref.rc <= c.rc + 1e-9):
                    raise Finish3dError(f"参考刀（Ø{d_ref:g}，圆角 {cr:g}）要比本刀大，否则没有残料可铣")
            elif spec.get("ref_tool"):
                ref = F3.Cutter.from_spec(cam_rough3d.tool_spec(spec["ref_tool"]), radial=radial)
            else:
                prev = [s for k, s in prev_ops if k in FINISH_KINDS]
                if not prev:
                    raise Finish3dError("三维残料精加工前面要有精加工工序（它按前面那把精加工刀算残料），或者填参考刀")
                ref = F3.Cutter.from_spec(prev[-1], radial=radial)
            pat = str(spec.get("rest_pattern", "steep_shallow"))      # 刀路样式（ADR-0272 第 3 条）
            res = F3.rest_finish(mesh, ref, c, lo[:2], hi[:2], tol=tol, floor=floor,
                                 thickness=spec.get("rest_thickness_mm"), pattern=pat,
                                 bitangency_deg=float(spec.get("bitangency_deg", 20.0)), **ss_kw)
            raw = _ss_order(res, spec) if pat == "steep_shallow" else list(res["paths"])
            so_ = res["stepover"]
            info = {"rest_cells": int(res["rest_mask"].sum()), "steep": len(res["steep"]), "shallow": len(res["shallow"])}
        else:
            raise Finish3dError(f"没有这种三维精加工：{kind}")
    except Finish3dError:
        raise
    except ValueError as e:
        raise Finish3dError(str(e)) from e
    if not raw:
        raise Finish3dError(f"{title}没有刀路（零件上没有要铣的地方）")
    try:
        bnd = BD.from_spec(bspec, R=float(ts["d"]) / 2, lo=lo, hi=hi, c=c, touch=touch, avoid=avoid)
    except ValueError as e:
        raise Finish3dError(f"{title}：{e}") from e
    if bnd.active:                                     # 边界控制（ADR-0268）：去点之前裁，分界点二分到公差 / 4
        raw = BD.clip(mesh, c, raw, bnd, tol=tol, floor=floor)
        if not raw:
            raise Finish3dError(f"{title}在加工边界里没有刀路（看看边界、刀具位置、选中面）")
        info["boundary"] = bspec.get("mode", "none")
    raw = F3.thin_paths(raw, tol)                      # 按公差去掉多余的点（ADR-0247）：离真刀位仍不超过 tol，点数少一个数量级
    if layers[0] > 1:                                  # 多层（ADR-0358）：最终刀路往上抬，按层从上往下
        raw = F3.depth_layers(raw, layers[0], layers[1])
    off = axial                                        # 放大的刀（加径向余量）刀尖比真刀尖低 radial；真刀尖按轴向余量抬：刀位 + axial
    safe = float(stock_hi_z) + float(spec.get("safe_mm", 5.0))
    f = float(spec["feed_mm_min"])
    fp = float(spec.get("plunge_mm_min", f / 3))
    proj = kind == "project"                           # 投影：曲线之间一律抬刀、直上直下（刻入深度不能带到曲线外面，ADR-0363）
    mv = F3.path_moves(mesh, c, raw, safe=safe - off, f=f, f_plunge=fp, link_max=0.0 if proj else 2 * so_, lead_r=0.0 if proj else so_,
                       floor=floor, comment=f"{title} {len(raw)} 条曲线{note}" if proj else f"{title} 行距 {so_:.3f}{note}",
                       feed_plane=float(stock_hi_z) + 1.0 - off,     # 前道工序留的料零件网格看不见：快移只到毛坯顶面以上 1 mm
                       stay_down=0.0 if proj else 4 * c.R, tol=tol,   # 4 倍刀半径以内的刀路之间沿表面走过去，不抬刀（ADR-0169）
                       link_ok=(lambda q: bnd.links_ok(mesh, c, q, floor)) if bnd.guards_links else None)   # 连刀躲避让区（ADR-0268）
    bad = F3.moves_check(mesh, c, mv, tol, floor=floor)
    if bad:
        raise Finish3dError(f"{title}刀路自查有过切，不出程序：" + "；".join(bad))
    if proj and info.get("depth"):                     # 刻入深度（ADR-0363）：自查完只把曲线上的切削点往下放，下刀终点跟着深，抬刀、快移不动
        on = {(round(float(p[0]), 9), round(float(p[1]), 9), round(float(p[2]), 9)) for P in raw for p in P}
        for m in mv:
            if m.get("t") == "feed" and (round(float(m["x"]), 9), round(float(m["y"]), 9), round(float(m["z"]), 9)) in on:
                m["z"] = float(m["z"]) - info["depth"]
    for m in mv:
        if "z" in m:
            m["z"] = float(m["z"]) + off
    info["stepover"] = so_
    return mv, info

