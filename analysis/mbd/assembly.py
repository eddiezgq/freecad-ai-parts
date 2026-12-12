"""装配体（中性描述）→ 多体模型 mbd-model/1（ADR-0097 D5a，补充九）。

中性描述由 freecad_addon/fc/mbd_assembly.py 在 FreeCAD 里收集，这里只做确定性的换算和检查，不碰 FreeCAD：

    {"name": 装配体名,
     "parts": [{"id": FreeCAD 对象名, "label": 显示名, "grounded": bool, "mass_kg": 可选覆盖,
                "solids": [{"label", "volume_mm3", "cm_mm": [3], "inertia_unit_mm5": 3×3（单位密度、对质心、地面轴的惯性张量），
                            "material": 材料名或 None, "density_kg_m3": 数或 None}]}],
     "joints": [{"id", "label", "type": FreeCAD JointType, "part1", "part2",
                 "frame1": {"origin_mm": [3], "z": [3], "x": [3]}, "frame2": {...},
                 "distance_mm", "distance2_mm": 齿轮、皮带的两个半径，丝杠的导程（只有这几种关节有）}]}

规则：不估密度（没材料就报错）；不支持的运动副报错而不是丢掉。
"""

from __future__ import annotations

import math
import re

import numpy as np

GRAVITY_MM_S2 = [0.0, 0.0, -9810.0]
DEFAULT_MATERIALS = {"Default", "", None}
JOINT_MAP = {"Fixed": "fixed", "Revolute": "revolute", "Cylindrical": "cylindrical", "Slider": "translational",
             "Ball": "spherical"}
# 传动关节（0.7.1 细则 V-1）：齿轮、皮带 → 传动比约束；丝杠 → 螺旋副。FreeCAD 界面里“齿轮”就是反向转、“皮带”同向转
# （JointObject.reverseRotToggled），两个半径存在关节的 Distance、Distance2
TRANSMISSIONS = {"Gears": -1.0, "Belt": 1.0}
UNSUPPORTED_HINT = {
    "Distance": "距离约束不是运动副，请改成运动副",
    "Parallel": "平行约束不是运动副，请改成运动副",
    "Perpendicular": "垂直约束不是运动副，请改成运动副",
    "Angle": "角度约束不是运动副，请改成运动副",
}
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{0,63}$")


class AssemblyError(ValueError):
    """装配体不能变成模型：problems 是给使用者看的逐条原因"""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("；".join(self.problems))


def _id(raw: str, used: set) -> str:
    s = re.sub(r"[^A-Za-z0-9_\-]", "_", raw or "")
    if not s or not s[0].isalpha():
        s = "p_" + s
    s = s[:60]
    base, k = s, 2
    while s in used or s == "ground":
        s = f"{base[:56]}_{k}"
        k += 1
    used.add(s)
    return s


def mass_properties(part: dict) -> tuple[float, np.ndarray, np.ndarray, list[str]]:
    """(质量 kg, 质心 mm, 对质心的惯性张量 kg·m²（地面轴）, 问题列表)"""
    problems = []
    given = part.get("mass_props")
    if given:                                     # 来源给定的质量属性（模板的 MJCF <inertial>，0.7.3）
        return float(given["mass_kg"]), np.asarray(given["cm_mm"], float), np.asarray(given["inertia_kg_m2"], float), []
    ms, cms, Is = [], [], []
    for s in part.get("solids", []):
        rho = s.get("density_kg_m3")
        if s.get("material") in DEFAULT_MATERIALS or rho is None or rho <= 0:
            problems.append(f"零件“{part.get('label') or part['id']}”的“{s.get('label', '')}”没有设材料（或是 Default），"
                            "不能算质量和惯量：请在 FreeCAD 里给它指定材料")
            continue
        V = float(s["volume_mm3"])
        if V <= 0:
            problems.append(f"零件“{part.get('label') or part['id']}”的“{s.get('label', '')}”体积为 0（不是实体？）")
            continue
        ms.append(rho * V * 1e-9)
        cms.append(np.asarray(s["cm_mm"], float))
        Is.append(rho * np.asarray(s["inertia_unit_mm5"], float) * 1e-15)
    if problems or not ms:
        if not problems:
            problems.append(f"零件“{part.get('label') or part['id']}”没有实体，不能算质量")
        return 0.0, np.zeros(3), np.zeros((3, 3)), problems
    m = float(sum(ms))
    c = sum(mi * ci for mi, ci in zip(ms, cms, strict=True)) / m
    I = np.zeros((3, 3))
    for mi, ci, Ii in zip(ms, cms, Is, strict=True):
        d = (ci - c) * 1e-3
        I += Ii + mi * ((d @ d) * np.eye(3) - np.outer(d, d))       # 平行轴定理
    over = part.get("mass_kg")
    if over is not None:
        if over <= 0:
            return 0.0, c, I, [f"零件“{part.get('label') or part['id']}”的质量覆盖要大于 0"]
        I *= over / m                     # 按质量比例缩放惯量（形状不变、密度均匀改变）
        m = float(over)
    return m, c, I, []


def to_model(asm: dict, *, gravity_mm_s2=None, analysis=None, meshes: list | None = None) -> tuple[dict, list[str]]:
    """中性描述 → (mbd-model/1, 消息)。有问题抛 AssemblyError（列出全部问题，不只第一个）。
    给了 meshes（列表）时，把齿轮、皮带的啮合几何追加进去，算完用 mesh_forces 求啮合力、补进轴承反力"""
    problems, messages = [], []
    used: set = set()
    pid = {}
    bodies = []
    grounded = set()
    for p in asm.get("parts", []):
        if p.get("grounded"):
            grounded.add(p["id"])
            pid[p["id"]] = "ground"
            continue
        m, c, I, pr = mass_properties(p)
        problems += pr
        bid = _id(p["id"], used)
        pid[p["id"]] = bid
        if pr:
            continue
        bodies.append({"id": bid, "name": p.get("label") or p["id"], "mass_kg": m, "cm_mm": [float(x) for x in c],
                       "inertia_kg_m2": {"ixx": float(I[0, 0]), "iyy": float(I[1, 1]), "izz": float(I[2, 2]),
                                         "ixy": float(I[0, 1]), "ixz": float(I[0, 2]), "iyz": float(I[1, 2])},
                       # “FreeCAD 对象名”打头：mbd_pick.body_of 按它找构件；来源给定质量属性的接在后面
                       "source": f"FreeCAD {p['id']}" + (f"，{p['mass_props']['source']}" if p.get("mass_props", {}).get("source") else "")
                       + (f"，质量按使用者填写 {p['mass_kg']} kg" if p.get("mass_kg") else "")})
    if not grounded:
        problems.append("装配体里没有固定零件（Grounded）：请把机架设为固定")
    joints = []
    jused: set = set()
    gears = []
    for j in asm.get("joints", []):
        name = j.get("label") or j["id"]
        typ = j.get("type")
        if typ in TRANSMISSIONS or typ == "RackPinion":
            gears.append(j)
            continue
        if typ == "Screw":
            screw = _screw(j, pid, jused, problems)
            if screw:
                joints.append(screw)
            continue
        if typ not in JOINT_MAP:
            problems.append(f"运动副“{name}”（{typ}）不能用于动力学：" + UNSUPPORTED_HINT.get(typ, "不认识的类型"))
            continue
        a, b = j.get("part1"), j.get("part2")
        if a not in pid or b not in pid:
            problems.append(f"运动副“{name}”连的零件不在装配体里（{a}、{b}）")
            continue
        bi, bj = pid[a], pid[b]
        if bi == "ground" and bj == "ground":
            messages.append(f"运动副“{name}”两边都是固定零件，已略过")
            continue
        f1, f2 = j["frame1"], j["frame2"]
        o1, o2 = np.asarray(f1["origin_mm"], float), np.asarray(f2["origin_mm"], float)
        z1, z2 = _unit(f1["z"]), _unit(f2["z"])
        # 装配求解后两个运动副坐标系应当重合（点重合，Z 轴共线）；不重合说明装配没解好，按它建模会装不上
        gap = o2 - o1
        if typ in ("Slider", "Cylindrical"):
            gap = gap - (gap @ z1) * z1          # 沿轴可以错开，只看偏离轴线的距离
        if np.linalg.norm(gap) > 1e-3:
            problems.append(f"运动副“{name}”两侧坐标系相距 {np.linalg.norm(gap):.4g} mm：请先在 FreeCAD 里求解装配")
            continue
        if abs(abs(z1 @ z2) - 1) > 1e-6:
            problems.append(f"运动副“{name}”两侧 Z 轴不共线：请先在 FreeCAD 里求解装配")
            continue
        jt = {"id": _id(j["id"], jused), "type": JOINT_MAP[typ], "body_i": bi, "body_j": bj,
              "point_mm": [float(x) for x in o1]}
        if typ in ("Revolute", "Cylindrical", "Slider"):
            jt["axis"] = [float(x) for x in z1]
        jt["_part1"], jt["_part2"], jt["_fc"] = a, b, j["id"]
        joints.append(jt)
    couplers = [c for c in ((_rack_pinion(g, joints, jused, problems, messages) if g["type"] == "RackPinion"
                             else _coupler(g, joints, jused, problems, messages, meshes, pid)) for g in gears) if c]
    jid = {jt["_fc"]: jt["id"] for jt in joints if "_fc" in jt}
    for c in asm.get("couplers", []):              # 来源给定的关节联动（模板等式约束，0.7.3）
        if c["joint_i"] in jid and c["joint_j"] in jid:
            couplers.append({"id": _id(c["id"], jused), "joint_i": jid[c["joint_i"]], "joint_j": jid[c["joint_j"]],
                             "ratio": float(c["ratio"])})
        else:
            problems.append(f"关节联动 {c['id']} 连的运动副不在装配体里（停用了？）")
    for jt in joints:
        jt.pop("_part1", None)
        jt.pop("_part2", None)
        jt.pop("_fc", None)
    if problems:
        raise AssemblyError(problems)
    if gravity_mm_s2 is None:
        gravity_mm_s2 = GRAVITY_MM_S2
        messages.append("重力取 −Z 方向 9810 mm/s²（FreeCAD 装配体里没有重力方向，若机构不是 Z 向上请改）")
    model = {"format": "mbd-model/1", "name": asm.get("name") or "FreeCAD 装配体", "gravity_mm_s2": list(gravity_mm_s2),
             "bodies": bodies, "joints": joints, **({"couplers": couplers} if couplers else {}),
             "analysis": analysis or {"type": "dynamic", "end_time_s": 1.0},
             "source": "FreeCAD Assembly 工作台装配体（ADR-0097 D5a）：质量、惯量由实体与材料密度精确积分"}
    return model, messages


def _unit(v):
    a = np.asarray(v, float)
    n = np.linalg.norm(a)
    if n < 1e-12:
        raise AssemblyError(["运动副坐标系的 Z 轴是零向量"])
    return a / n


def _support(part, axis, joints, problems, name):
    """part 绕 axis 转动靠的那个转动 / 圆柱副，以及 part 相对机架的转角 = sigma × 该副的转角（part 经固定副连着的零件也算）"""
    cluster, stack = {part}, [part]
    while stack:                                   # 经固定副连在一起的零件当一个刚体
        p = stack.pop()
        for jt in joints:
            if jt["type"] == "fixed" and p in (jt["_part1"], jt["_part2"]):
                q = jt["_part2"] if jt["_part1"] == p else jt["_part1"]
                if q not in cluster:
                    cluster.add(q)
                    stack.append(q)
    hits = [jt for jt in joints if jt["type"] in ("revolute", "cylindrical")
            and (jt["_part1"] in cluster) != (jt["_part2"] in cluster)
            and abs(abs(np.dot(jt["axis"], axis)) - 1) < 1e-6]
    if len(hits) != 1:
        problems.append(f"传动“{name}”：零件 {part} 要正好有一个与齿轮轴平行的转动副支承（现在 {len(hits)} 个）")
        return None, 0
    jt = hits[0]
    sign = 1.0 if jt["_part2"] in cluster else -1.0          # 运动副转角 = body_j 相对 body_i
    return jt, sign * float(np.sign(np.dot(jt["axis"], axis)))


def _rep(part, joints, pid):
    """零件所在刚体组的代表：组里有固定零件就是 ground，否则取组里最小的构件 id"""
    cl = _cluster(part, joints)
    ids = {pid.get(p) for p in cl} - {None}
    return "ground" if "ground" in ids else min(ids)


def _coupler(g, joints, jused, problems, messages, meshes=None, pid=None):
    """齿轮、皮带关节 → 传动比约束：θ_B = k·(r_A / r_B)·θ_A（绕同一参考轴），k = −1 齿轮、+1 皮带（内齿圈与行星轮同向转，用“皮带”）。
    转角都相对两个齿轮轴共同所在的零件 f 量：f 是机架或同一根转臂时，就是两个运动副的坐标；
    行星轮系（ADR-0208）里 f 是行星架，太阳轮 / 内齿圈的转角要扣掉行星架转角，传动比约束多一项行星架副；
    固定在机架上的齿轮（内齿圈）没有运动副，转角是 0"""
    name = g.get("label") or g["id"]
    r1, r2 = g.get("distance_mm"), g.get("distance2_mm")
    if not r1 or not r2 or r1 <= 0 or r2 <= 0:
        problems.append(f"传动“{name}”：两个半径要大于 0（FreeCAD 关节的“半径 1、半径 2”）")
        return None
    z1, z2 = _unit(g["frame1"]["z"]), _unit(g["frame2"]["z"])
    if abs(abs(z1 @ z2) - 1) > 1e-6:
        problems.append(f"传动“{name}”：两个齿轮轴不平行（锥齿轮、交错轴还不支持）")
        return None
    pid = pid or {}
    pa, pb = g.get("part1"), g.get("part2")
    fixed_a = bool(pid) and _rep(pa, joints, pid) == "ground"
    fixed_b = bool(pid) and _rep(pb, joints, pid) == "ground"
    if fixed_a and fixed_b:
        problems.append(f"传动“{name}”：两个齿轮都固定在机架上，转不起来")
        return None
    ja, sa = (None, 0.0) if fixed_a else _support(pa, z1, joints, problems, name)
    jb, sb = (None, 0.0) if fixed_b else _support(pb, z1, joints, problems, name)
    if (ja is None and not fixed_a) or (jb is None and not fixed_b):
        return None
    if ja is not None and ja is jb:
        problems.append(f"传动“{name}”：两个齿轮挂在同一个转动副上")
        return None
    k = TRANSMISSIONS[g["type"]] * r1 / r2
    cid = _id(g["id"], jused)
    kind = "齿轮" if g["type"] == "Gears" else "皮带"
    ca, cb = np.asarray(g["frame1"]["origin_mm"], float), np.asarray(g["frame2"]["origin_mm"], float)
    common = ja is not None and jb is not None and {ja["body_i"], ja["body_j"]} & {jb["body_i"], jb["body_j"]}
    if common:                                               # 两根轴在同一个零件上：两个运动副的转角直接联动
        messages.append(f"{kind}“{name}”换成传动比约束 {cid}：半径 {r1:g} / {r2:g} mm，{ja['id']} → {jb['id']}，"
                        f"传动比 {k * sa * sb:.6g}（{'反向' if k < 0 else '同向'}）；效率在窗口的传动表里填，不填就是无损")
        if meshes is not None and (g["type"] == "Gears" or _internal(ca, cb, z1, r1, r2)):
            meshes.append({"coupler": cid, "name": name, "joint_a": ja["id"], "joint_b": jb["id"], "sigma_a": sa, "sigma_b": sb,
                           "ratio": k * sa * sb, "r_a_mm": float(r1), "r_b_mm": float(r2), "center_a_mm": ca.tolist(),
                           "center_b_mm": cb.tolist(), "axis": z1.tolist(), "internal": _internal(ca, cb, z1, r1, r2),
                           "fixed_axes": _on_ground(ja) and _on_ground(jb)})
        return {"id": cid, "joint_i": ja["id"], "joint_j": jb["id"], "ratio": k * sa * sb}
    return _planetary(g, name, kind, cid, k, (pa, ja, sa), (pb, jb, sb), (ca, cb), z1, joints, pid, problems, messages, meshes)


def _internal(ca, cb, z, r1, r2) -> bool:
    """内啮合：中心距 = 两半径之差（内齿圈套着行星轮）"""
    d = cb - ca - ((cb - ca) @ z) * z
    return abs(np.linalg.norm(d) - abs(r1 - r2)) < 1e-3 * max(r1, r2) and abs(r1 - r2) > 1e-9


def _parent_body(side, joints, pid):
    """齿轮运动副另一侧的构件 id（机架 ground）"""
    jt = side["joint"]
    if jt is None:
        return "ground"
    cl = _cluster(side["part"], joints)
    return jt["body_i"] if jt["_part2"] in cl else jt["body_j"]


def _planetary(g, name, kind, cid, k, A, B, centers, z, joints, pid, problems, messages, meshes):
    """行星轮系（ADR-0208）：两根轴不在同一个零件上。啮合条件相对行星架 f 写：θ_B − θ_f = k·(θ_A − θ_f)，
    θ_X = σ_X·q_X + θ_(X 的支承零件)，θ_机架 = 0，θ_f = σ_C·q_C（C 是行星架对机架的转动副）"""
    if not pid:
        problems.append(f"传动“{name}”：两个齿轮的轴不在同一个零件上（行星轮系），要装配体的零件表才能找行星架")
        return None
    sides = []
    for part, jt, sg in (A, B):
        if jt is None:
            sides.append({"part": part, "joint": None, "sigma": 0.0, "parent": "ground"})
            continue
        cl = _cluster(part, joints)
        other = jt["_part1"] if jt["_part2"] in cl else jt["_part2"]
        sides.append({"part": part, "joint": jt, "sigma": sg, "parent": _rep(other, joints, pid)})
    moving = {s["parent"] for s in sides} - {"ground"}
    if len(moving) != 1:
        problems.append(f"传动“{name}”：两个齿轮的轴装在两个不同的转动零件上，这种轮系还不支持（行星轮系要一个齿轮轴在机架上或固定在机架上）")
        return None
    f = moving.pop()
    carr = [jt for jt in joints if jt["type"] in ("revolute", "cylindrical") and abs(abs(np.dot(jt["axis"], z)) - 1) < 1e-6
            and {_rep(jt["_part1"], joints, pid), _rep(jt["_part2"], joints, pid)} == {f, "ground"}]
    if len(carr) != 1:
        problems.append(f"传动“{name}”：行星架（{f}）要正好有一个与齿轮轴平行、连机架的转动副（现在 {len(carr)} 个）")
        return None
    jc = carr[0]
    sc = (1.0 if _rep(jc["_part2"], joints, pid) == f else -1.0) * float(np.sign(np.dot(jc["axis"], z)))
    o, h = np.asarray(jc["point_mm"], float), _unit(jc["axis"])
    for s, c in zip(sides, centers, strict=True):          # 轴在机架上的那个齿轮（太阳轮、内齿圈）要和行星架同轴
        if s["parent"] == "ground":
            off = c - o - ((c - o) @ h) * h
            if np.linalg.norm(off) > 1e-3 * max(g["distance_mm"], g["distance2_mm"]):
                problems.append(f"传动“{name}”：零件 {s['part']} 的轴和行星架的转动副 {jc['id']} 不同轴（差 {np.linalg.norm(off):.4g} mm）")
                return None
    # Σ coef·q = 0：(θ_B − θ_f) − k·(θ_A − θ_f)
    coef = {}

    def add(jid, v):
        coef[jid] = coef.get(jid, 0.0) + v

    for s, w in zip(sides, (-k, 1.0), strict=True):
        if s["joint"] is not None:
            add(s["joint"]["id"], w * s["sigma"])
        if s["parent"] != f:
            add(jc["id"], -w * sc)                           # 支承在机架上：θ_X − θ_f 里剩下 −θ_f
    jj = sides[1]["joint"] or sides[0]["joint"]
    cj = coef.pop(jj["id"])
    rest = {jid: -v / cj for jid, v in coef.items() if abs(v) > 1e-12}
    terms = list(rest.items())
    out = {"id": cid, "joint_i": terms[0][0], "joint_j": jj["id"], "ratio": terms[0][1]}
    if len(terms) > 1:
        out["joint_k"], out["ratio_k"] = terms[1]
    txt = "，".join(f"{v:.6g}×{jid}" for jid, v in terms)
    messages.append(f"{kind}“{name}”是行星轮系（行星架 {f}，转动副 {jc['id']}），换成传动比约束 {cid}：半径 {g['distance_mm']:g} / "
                    f"{g['distance2_mm']:g} mm，{jj['id']} = {txt}（转角都相对行星架算，ADR-0208）；行星轮系不能填效率")
    ca, cb = centers
    internal = _internal(ca, cb, z, g["distance_mm"], g["distance2_mm"])
    if meshes is not None and (g["type"] == "Gears" or internal):
        meshes.append({"coupler": cid, "name": name, "moving": True, "internal": internal,
                       "joint_a": sides[0]["joint"]["id"] if sides[0]["joint"] else None,
                       "joint_b": sides[1]["joint"]["id"] if sides[1]["joint"] else None,
                       "body_a": pid.get(sides[0]["part"]) if sides[0]["joint"] else "ground",
                       "body_b": pid.get(sides[1]["part"]) if sides[1]["joint"] else "ground",
                       "sigma_a": sides[0]["sigma"], "sigma_b": sides[1]["sigma"], "j_side": "b" if sides[1]["joint"] else "a",
                       "parent_a": _parent_body(sides[0], joints, pid), "parent_b": _parent_body(sides[1], joints, pid),
                       "r_a_mm": float(g["distance_mm"]), "r_b_mm": float(g["distance2_mm"]), "center_a_mm": ca.tolist(),
                       "center_b_mm": cb.tolist(), "axis": z.tolist(), "fixed_axes": False, "carrier_joints": [jc["id"]]})
    return out


def _cluster(part, joints):
    """经固定副连在一起的零件（当一个刚体）"""
    cluster, stack = {part}, [part]
    while stack:
        p = stack.pop()
        for jt in joints:
            if jt["type"] == "fixed" and p in (jt["_part1"], jt["_part2"]):
                q = jt["_part2"] if jt["_part1"] == p else jt["_part1"]
                if q not in cluster:
                    cluster.add(q)
                    stack.append(q)
    return cluster


def _supports(part, joints, types):
    cl = _cluster(part, joints)
    return [jt for jt in joints if jt["type"] in types and (jt["_part1"] in cl) != (jt["_part2"] in cl)], cl


def _rack_pinion(g, joints, jused, problems, messages):
    """齿轮齿条（0.7.6 第十节 ①，对标 Adams 1.6）→ 传动比约束：小齿轮的转动副（°）→ 齿条的移动副（mm）。
    方向按纯滚动的运动学定：齿条节线上的点速度 = ω × n（n 从小齿轮中心垂直指向齿条节线，|n| = 节圆半径），
    不依赖 FreeCAD 关节两侧谁先选；节圆半径取关节的 Distance（没填就取几何距离）。
    ratio（mm/°）= s_r·s_p·r·((a × n̂)·d)·π/180：a 小齿轮转动副轴、d 齿条移动副轴，s_p、s_r 是零件在运动副 j 侧时 +1"""
    name = g.get("label") or g["id"]
    roles = {}
    for key in ("part1", "part2"):
        part = g.get(key)
        rev, cl = _supports(part, joints, ("revolute", "cylindrical"))
        sld, _ = _supports(part, joints, ("translational",))
        if len(rev) == 1 and not sld:
            roles["pinion"] = (part, rev[0], cl, key)
        elif len(sld) == 1 and not rev:
            roles["rack"] = (part, sld[0], cl, key)
    if set(roles) != {"pinion", "rack"}:
        problems.append(f"齿轮齿条“{name}”：要一个零件只有一个转动副支承（小齿轮）、另一个只有一个移动副支承（齿条）")
        return None
    _p, jp, clp, _kp = roles["pinion"]
    _r, jr, clr, kr = roles["rack"]
    a, d = _unit(jp["axis"]), _unit(jr["axis"])
    if abs(a @ d) > 1e-6:
        problems.append(f"齿轮齿条“{name}”：齿条移动方向要垂直于小齿轮轴")
        return None
    C = np.asarray(jp["point_mm"], float)
    P = np.asarray(g["frame1" if kr == "part1" else "frame2"]["origin_mm"], float)    # 齿条一侧的关节坐标系原点：节线上一点
    n = P - C
    n = n - (n @ a) * a - (n @ d) * d
    geo = float(np.linalg.norm(n))
    if geo < 1e-9:
        problems.append(f"齿轮齿条“{name}”：齿条节线穿过小齿轮中心（齿条一侧的关节坐标系要放在齿条的节线上）")
        return None
    r = float(g.get("distance_mm") or 0.0) or geo
    roll = float(np.cross(a, n / geo) @ d)
    sp = 1.0 if jp["_part2"] in clp else -1.0
    sr = 1.0 if jr["_part2"] in clr else -1.0
    ratio = sr * sp * r * roll * math.pi / 180.0
    cid = _id(g["id"], jused)
    msg = (f"齿轮齿条“{name}”换成传动比约束 {cid}：{jp['id']}（°）→ {jr['id']}（mm），节圆半径 {r:g} mm，"
           f"每转 1° 齿条走 {ratio:.6g} mm（方向按纯滚动定）")
    if abs(geo - r) > 1e-3 * r:
        msg += f"；注意：齿条节线离小齿轮中心 {geo:.4g} mm，与关节的节圆半径 {r:g} mm 不一样，按节圆半径算"
    messages.append(msg)
    return {"id": cid, "joint_i": jp["id"], "joint_j": jr["id"], "ratio": ratio}


def _screw(j, pid, jused, problems):
    name = j.get("label") or j["id"]
    a, b = j.get("part1"), j.get("part2")
    lead = j.get("distance_mm")
    if a not in pid or b not in pid:
        problems.append(f"丝杠“{name}”连的零件不在装配体里（{a}、{b}）")
        return None
    if not lead:
        problems.append(f"丝杠“{name}”：导程是 0（FreeCAD 关节的“节距”）")
        return None
    o1 = np.asarray(j["frame1"]["origin_mm"], float)
    return {"id": _id(j["id"], jused), "type": "screw", "body_i": pid[a], "body_j": pid[b], "point_mm": [float(x) for x in o1],
            "axis": [float(x) for x in _unit(j["frame1"]["z"])], "lead_mm": float(lead)}


def _on_ground(jt) -> bool:
    return "ground" in (jt["body_i"], jt["body_j"])


PRESSURE_ANGLE_DEG = 20.0          # 标准压力角（GB/T 1356、ISO 53）；FreeCAD 齿轮关节里没有压力角，在面板传动表里填


ISO6336_C_PRIME = 14.0             # N/(mm·μm)：ISO 6336-1 单对齿刚度 c′ 的典型值（钢制实心直齿轮，c′th·C_M·C_R·C_B ≈ 17.5·0.8）


def standard_contact_ratio(module_mm: float, z1: int, z2: int, alpha_deg: float = PRESSURE_ANGLE_DEG) -> float:
    """标准齿高（齿顶高 = 模数，ISO 53 基本齿条）外啮合直齿轮的端面重合度 ε（与求解器 gear_mesh 不给 contact_ratio 时同一公式）"""
    m, a = float(module_mm), math.radians(alpha_deg)
    r1, r2 = m * z1 / 2, m * z2 / 2
    rb1, rb2 = r1 * math.cos(a), r2 * math.cos(a)
    L = math.sqrt((r1 + m) ** 2 - rb1 ** 2) + math.sqrt((r2 + m) ** 2 - rb2 ** 2) - (r1 + r2) * math.sin(a)
    return L / (math.pi * m * math.cos(a))


def gear_mesh_estimate(module_mm: float, face_width_mm: float, z1: int, z2: int, alpha_deg: float = PRESSURE_ANGLE_DEG) -> dict:
    """ISO 6336-1 估算啮合刚度（细则-0.7.6 第十四节 1，对标 Adams Machinery 齿轮）：单对齿 k₁ = c′·b，
    平均啮合刚度 k = c′(0.75ε + 0.25)·b（c′ 取典型值 14 N/(mm·μm)）。只是估算，界面上写明出处；有有限元或实测值就填那个"""
    if module_mm <= 0 or face_width_mm <= 0:
        raise ValueError("模数、齿宽要大于 0")
    eps = standard_contact_ratio(module_mm, z1, z2, alpha_deg)
    k1 = ISO6336_C_PRIME * 1000.0 * face_width_mm                  # N/μm → N/mm
    return {"single_tooth_n_per_mm": k1, "mesh_n_per_mm": k1 * (0.75 * eps + 0.25), "contact_ratio": eps,
            "source": f"ISO 6336-1 估算：c′ = {ISO6336_C_PRIME:g} N/(mm·μm)，齿宽 {face_width_mm:g} mm，重合度 {eps:.4f}"}


def gear_teeth(radius_mm: float, module_mm: float) -> int | None:
    """节圆半径 = 模数 × 齿数 / 2；不是整数齿返回 None"""
    z = 2.0 * radius_mm / module_mm
    return round(z) if abs(z - round(z)) < 1e-6 * max(1.0, z) else None


def apply_gear_meshes(model: dict, meshes: list, settings: dict, pressure_angles: dict | None = None) -> list[str]:
    """面板传动表里设了“啮合刚度”的齿轮（细则-0.7.6 第十四节 1，对标 Adams Machinery 齿轮啮合刚度）：传动比约束换成弹性啮合力
    gear_mesh（D3 / ADR-0138，求解器早有），id 不变。settings = {传动 id: {"mesh": {...}, "efficiency": …}}。
    返回问题清单（空 = 都换好了）：只有定轴外啮合直齿轮能换；节圆半径要是模数一半的整数倍；啮合刚度与效率二选一"""
    problems = []
    pressure_angles = pressure_angles or {}
    cps = model.get("couplers") or []
    info = {m["coupler"]: m for m in meshes}
    keep, forces = [], []
    for c in cps:
        st = (settings or {}).get(c["id"]) or {}
        mesh = st.get("mesh")
        if not mesh:
            keep.append(c)
            continue
        m = info.get(c["id"])
        if m is None or m.get("moving") or m.get("internal"):
            problems.append(f"传动 {c['id']}：只有轴线固定的外啮合齿轮能设啮合刚度（皮带、内齿圈、行星轮系不行）")
            keep.append(c)
            continue
        if "efficiency" in st:
            problems.append(f"传动 {c['id']}：设了啮合刚度就不能再填效率（弹性啮合力没有效率，二选一）")
            keep.append(c)
            continue
        mod = float(mesh["module_mm"])
        za, zb = gear_teeth(m["r_a_mm"], mod), gear_teeth(m["r_b_mm"], mod)
        if za is None or zb is None:
            problems.append(f"传动 {c['id']}：节圆半径 {m['r_a_mm']:g} / {m['r_b_mm']:g} mm 不是模数 {mod:g} mm 一半的整数倍（齿数要是整数）")
            keep.append(c)
            continue
        if min(za, zb) < 5:
            problems.append(f"传动 {c['id']}：齿数 {za} / {zb} 太少（至少 5 齿）")
            keep.append(c)
            continue
        f = {"id": c["id"], "type": "gear_mesh", "joint_i": m["joint_a"], "joint_j": m["joint_b"], "module_mm": mod,
             "teeth_i": za, "teeth_j": zb, "pressure_angle_deg": float(pressure_angles.get(c["id"], PRESSURE_ANGLE_DEG))}
        if mesh.get("law") == "time_varying":
            f["single_tooth_stiffness_n_per_mm"] = float(mesh["stiffness_n_per_mm"])
        else:
            f["mesh_stiffness_n_per_mm"] = float(mesh["stiffness_n_per_mm"])
        for k in ("damping_n_s_per_mm", "backlash_mm"):
            if mesh.get(k):
                f[k] = float(mesh[k])
        f["source"] = (f"问渠 CAD 齿轮传动“{m['name']}”；{mesh['source']}" if mesh.get("source")
                       else f"问渠 CAD 齿轮传动“{m['name']}”")
        forces.append(f)
    if forces:
        if keep:
            model["couplers"] = keep
        else:
            model.pop("couplers", None)
        model.setdefault("forces", []).extend(forces)
        gone = {f["id"] for f in forces}
        meshes[:] = [m for m in meshes if m["coupler"] not in gone]
    return problems


def mesh_forces(model: dict, data: dict, meshes: list, pressure_angles: dict | None = None) -> list[str]:
    """齿轮啮合力（0.7.1，对标 Adams 齿轮副：反力作用在啮合点、由轴承承受）。传动比约束只传转矩，这里按节圆半径换成
    啮合点的切向力：作用在 A 上的力矩 = τ_A，F_A = τ_A / r_A 沿 z × u（u 从 A 中心指向 B 中心），F_B = −τ_B / r_B 同方向；
    无损时 F_A = −F_B。0.7.6 第十节（对标 Adams 1.6）：再加径向力 F_r = |F_t|·tan α（α 压力角，pressure_angles 按传动比
    约束 id 给，缺省 20°），把两个齿轮推开：A 上沿 −u、B 上沿 +u（外啮合直齿轮）。轴承反力补上 −F（和它对轴承中心力矩的
    径向部分）。只算轴线固定在机架上的齿轮（定轴轮系）；轴线在动的（行星轮系）不补，返回消息说明"""
    out = []
    pressure_angles = pressure_angles or {}
    joints = {j["id"]: j for j in model["joints"]}
    cps = data.get("couplers") or {}
    data["gear_meshes"] = {}
    for m in meshes:
        cid = m["coupler"]
        if cid not in cps:
            continue
        if m.get("moving"):
            out.append(_moving_mesh(m, cps[cid], joints, data, float(pressure_angles.get(cid, PRESSURE_ANGLE_DEG))))
            continue
        if not m["fixed_axes"]:
            out.append(f"齿轮“{m['name']}”的轴线随别的零件动（行星轮系）：啮合力没有补进轴承反力，反力只含转矩传递；运动结果不受影响")
            continue
        z = np.asarray(m["axis"], float)
        ca, cb = np.asarray(m["center_a_mm"], float), np.asarray(m["center_b_mm"], float)
        d = cb - ca - ((cb - ca) @ z) * z
        u = d / np.linalg.norm(d)
        t = np.cross(z, u)
        pa = ca + m["r_a_mm"] * u                                 # 啮合点（节点），两个齿轮各在自己的端面高度上
        pb = cb - m["r_b_mm"] * u
        gj = cps[cid]["generalized_j"]
        alpha = float(pressure_angles.get(cid, PRESSURE_ANGLE_DEG))
        tan_a = np.tan(np.radians(alpha))
        fa_all, fb_all, ft_all, fr_all = [], [], [], []
        for k, g in enumerate(gj):
            tau_b = m["sigma_b"] * g                              # 作用在齿轮 B 上、绕 z 的转矩
            tau_a = m["sigma_a"] * (-m["ratio"] * g)              # 行 q_b − ratio·q_a：q_a 上的广义力 = −ratio × q_b 上的
            fta = (tau_a / (m["r_a_mm"] * 1e-3)) * t
            ftb = (-tau_b / (m["r_b_mm"] * 1e-3)) * t
            fa = fta - np.linalg.norm(fta) * tan_a * u             # 径向力把两个齿轮推开
            fb = ftb + np.linalg.norm(ftb) * tan_a * u
            fa_all.append(fa.tolist())
            fb_all.append(fb.tolist())
            ft_all.append(float(np.linalg.norm(ftb)))
            fr_all.append(float(np.linalg.norm(ftb) * tan_a))
            for jid, f, p in ((m["joint_a"], fa, pa), (m["joint_b"], fb, pb)):
                jt = joints[jid]
                o = np.asarray(jt["point_mm"], float)
                h = np.asarray(jt["axis"], float)
                mom = np.cross((p - o) * 1e-3, f)
                mom -= (mom @ h) * h                                # 绕轴的部分是传过去的转矩，本来就不在反力里
                jd = data["joints"][jid]
                jd["force_n"][k] = (np.asarray(jd["force_n"][k]) - f).tolist()
                jd["torque_n_m"][k] = (np.asarray(jd["torque_n_m"][k]) - mom).tolist()
        data["gear_meshes"][cid] = {"name": m["name"], "point_a_mm": pa.tolist(), "point_b_mm": pb.tolist(),
                                    "force_on_a_n": fa_all, "force_on_b_n": fb_all, "pressure_angle_deg": alpha,
                                    "tangential_n": ft_all, "radial_n": fr_all}
        out.append(f"齿轮“{m['name']}”的啮合力已算进轴承反力（定轴轮系；切向力 = 主动侧转矩 ÷ 节圆半径，有效率时损耗计在从动侧；"
                   f"径向力 = 切向力 × tan {alpha:g}°，压力角在传动表里改）")
    return out


def _pose(data, body, k):
    """构件在第 k 帧的位姿：p_世界 = c + R·(p₀ − c₀)（t = 0 时构件坐标系与地面同向）；机架返回 None"""
    if body in (None, "ground"):
        return None
    from analysis.mbd.dae.system import A_of

    b = data["bodies"][body]
    return np.asarray(b["cm_mm"][0], float), np.asarray(b["cm_mm"][k], float), A_of(np.asarray(b["euler_parameters"][k], float))


def _moved(pose, x0):
    if pose is None:
        return np.asarray(x0, float)
    c0, c, R = pose
    return c + R @ (np.asarray(x0, float) - c0)


def _moving_mesh(m, cp, joints, data, alpha) -> str:
    """行星轮系的啮合力（ADR-0208）：传动比约束只传转矩；按 joint_j 一侧齿轮受的啮合转矩 τ 和节圆半径换成啮合点上的
    切向力 + 径向力（压力角 α），两个齿轮大小相等、方向相反（行星轮系不带效率）。啮合点每帧跟着齿轮中心走：
    外啮合在两中心连线上、离各自中心一个节圆半径；内啮合在内齿圈中心 → 行星轮中心的延长线上。
    补进两个齿轮的轴承反力；行星轮轴承受的力再经行星架传到行星架对机架的转动副（绕轴的部分是传过去的转矩，不重复加）"""
    z = np.asarray(m["axis"], float)
    tan_a = np.tan(np.radians(alpha))
    xs = "b" if m["j_side"] == "b" else "a"
    ys = "a" if xs == "b" else "b"
    jdat = data["joints"]
    pa_all, pb_all, fa_all, fb_all, ft_all, fr_all = [], [], [], [], [], []
    for k, g in enumerate(cp["generalized_j"]):
        pose = {s: _pose(data, m[f"body_{s}"], k) for s in "ab"}
        c = {s: _moved(pose[s], m[f"center_{s}_mm"]) for s in "ab"}
        d = c["b"] - c["a"]
        d = d - (d @ z) * z
        u = d / np.linalg.norm(d)                                     # A 中心 → B 中心
        r = {s: m[f"r_{s}_mm"] for s in "ab"}
        if m.get("internal"):                                         # 啮合点在小齿轮外侧、大齿轮（内齿圈）上
            big = "a" if r["a"] > r["b"] else "b"
            e = {s: (u if big == "a" else -u) for s in "ab"}
        else:
            e = {"a": u, "b": -u}
        p = {s: c[s] + r[s] * e[s] for s in "ab"}
        tau = m[f"sigma_{xs}"] * g                                    # joint_j 一侧齿轮受的、绕 z 的啮合转矩
        ft = tau / (r[xs] * 1e-3)
        fx = ft * np.cross(z, e[xs]) - abs(ft) * tan_a * e[xs]
        f = {xs: fx, ys: -fx}
        for s in "ab":
            jid = m[f"joint_{s}"]
            if jid is None:                                           # 固定在机架上的齿轮（内齿圈）：力进机架
                continue
            jt = joints[jid]
            o = _moved(pose[s], jt["point_mm"])
            h = _unit(jt["axis"]) if pose[s] is None else pose[s][2] @ _unit(jt["axis"])
            parent = m[f"parent_{s}"]
            sign = 1.0 if jdat[jid].get("on") == parent else -1.0        # 反力报在齿轮一侧时减去啮合力
            _add_reaction(jdat[jid], k, sign * f[s], (p[s] - o) * 1e-3, h)
            if parent != "ground":                                    # 行星轮轴承的力经行星架传到行星架的转动副
                for cj in m.get("carrier_joints", []):
                    jc = joints[cj]
                    pc = _pose(data, parent, k)
                    oc = _moved(pc, jc["point_mm"])
                    hc = _unit(jc["axis"]) if pc is None else pc[2] @ _unit(jc["axis"])
                    sc = -1.0 if jdat[cj].get("on") == parent else 1.0
                    _add_reaction(jdat[cj], k, sc * f[s], (o - oc) * 1e-3, hc)
        pa_all.append(p["a"].tolist())
        pb_all.append(p["b"].tolist())
        fa_all.append(f["a"].tolist())
        fb_all.append(f["b"].tolist())
        ft_all.append(float(abs(ft)))
        fr_all.append(float(abs(ft) * tan_a))
    data["gear_meshes"][m["coupler"]] = {"name": m["name"], "point_a_mm": pa_all, "point_b_mm": pb_all, "moving": True,
                                         "force_on_a_n": fa_all, "force_on_b_n": fb_all, "pressure_angle_deg": alpha,
                                         "tangential_n": ft_all, "radial_n": fr_all}
    shared = "；几个相同的行星轮按均载平分（刚体模型定不了怎么分，ISO 6336 K_γ = 1）" if cp.get("shared") else ""
    return (f"齿轮“{m['name']}”（行星轮系）的啮合力已算进轴承反力：切向力 = 行星轮一侧啮合转矩 ÷ 节圆半径，"
            f"径向力 = 切向力 × tan {alpha:g}°，行星轮轴承的力经行星架传到行星架的转动副{shared}")


def _add_reaction(jd, k, df, arm_m, h):
    """运动副反力加上 df（N），力矩加 arm × df 去掉绕轴 h 的部分（那部分是传过去的转矩，本来就不在反力里）"""
    mom = np.cross(arm_m, df)
    mom -= (mom @ h) * h
    jd["force_n"][k] = (np.asarray(jd["force_n"][k]) + df).tolist()
    jd["torque_n_m"][k] = (np.asarray(jd["torque_n_m"][k]) + mom).tolist()

