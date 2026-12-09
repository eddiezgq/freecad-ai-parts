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
                             else _coupler(g, joints, jused, problems, messages, meshes)) for g in gears) if c]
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


def _coupler(g, joints, jused, problems, messages, meshes=None):
    """齿轮、皮带关节 → 传动比约束：θ_B = k·(r_A / r_B)·θ_A（绕同一参考轴），k = −1 齿轮、+1 皮带"""
    name = g.get("label") or g["id"]
    r1, r2 = g.get("distance_mm"), g.get("distance2_mm")
    if not r1 or not r2 or r1 <= 0 or r2 <= 0:
        problems.append(f"传动“{name}”：两个半径要大于 0（FreeCAD 关节的“半径 1、半径 2”）")
        return None
    z1, z2 = _unit(g["frame1"]["z"]), _unit(g["frame2"]["z"])
    if abs(abs(z1 @ z2) - 1) > 1e-6:
        problems.append(f"传动“{name}”：两个齿轮轴不平行（锥齿轮、交错轴还不支持）")
        return None
    ja, sa = _support(g.get("part1"), z1, joints, problems, name)
    jb, sb = _support(g.get("part2"), z1, joints, problems, name)
    if ja is None or jb is None:
        return None
    if ja is jb:
        problems.append(f"传动“{name}”：两个齿轮挂在同一个转动副上")
        return None
    k = TRANSMISSIONS[g["type"]] * r1 / r2
    cid = _id(g["id"], jused)
    kind = "齿轮" if g["type"] == "Gears" else "皮带"
    messages.append(f"{kind}“{name}”换成传动比约束 {cid}：半径 {r1:g} / {r2:g} mm，{ja['id']} → {jb['id']}，"
                    f"传动比 {k * sa * sb:.6g}（{'反向' if k < 0 else '同向'}）；效率在窗口的传动表里填，不填就是无损")
    if meshes is not None and g["type"] == "Gears":          # 皮带没有啮合点（带拉力另算），只给齿轮记啮合几何
        ca, cb = np.asarray(g["frame1"]["origin_mm"], float), np.asarray(g["frame2"]["origin_mm"], float)
        meshes.append({"coupler": cid, "name": name, "joint_a": ja["id"], "joint_b": jb["id"], "sigma_a": sa, "sigma_b": sb,
                       "ratio": k * sa * sb, "r_a_mm": float(r1), "r_b_mm": float(r2), "center_a_mm": ca.tolist(),
                       "center_b_mm": cb.tolist(), "axis": z1.tolist(),
                       "fixed_axes": _on_ground(ja) and _on_ground(jb)})
    return {"id": cid, "joint_i": ja["id"], "joint_j": jb["id"], "ratio": k * sa * sb}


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
