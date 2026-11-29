"""龙门（直角坐标）取放机器人的整机：节拍 → 多体动力学 → 直线模组与抓手选件（ADR-0115 44.5.5 第一步）。不调用 AI。

输入：构型循环采用的方案（robot-concept/1，全部是移动关节、轴线沿坐标轴的龙门）与核对过的取放条件（单片质量、节拍、精度）。
做什么：
  1 节拍：方案 tasks 里的直线动作（cartesian_move）首尾相连成一圈；每段的起点、终点按龙门的线性运动学解出各轴位置，
    各轴在同一时间段里走梯形速度曲线（加速、减速各占 ACCEL，与初筛 assist/robot_cell.py 同一算法），段后停留 dwell_s。
    直角坐标龙门里末端走直线 ⇔ 各轴同步走梯形曲线，没有近似。
  2 多体动力学（analysis.mbd，MuJoCo，多段路径驱动）跑一整个节拍：各轴推力（稳定峰值，去掉理想梯形曲线加速度突变处的软约束过冲）、
    速度、加速度，以及每个滑台面中心受的力与力矩（反力，对滑台随动的参考点取矩）。
  3 选件：每个轴按 engine.linear_module（行程、速度、加速度、推力 × 安全系数、滑台载荷比较系数）在方案写的驱动方式里取最轻的；
    抓手按 engine.gripper（保持力 ≥ 单片 ×（g + 节拍里末端最大加速度）× 2），取方案写的类型里保持力判通过的最轻（没有质量的取保持力最小）。
    选中的模组质量回代到第 2 步重算，到选型不再变（最多 MAX_ROUNDS 轮）。
  4 重复定位精度：各轴重复定位精度最坏相加（直角坐标：各轴误差直接叠到末端），与需求比；横梁变形、振动另算（有限元那一步）。
质量的放法（三维装配之前，照案例 A 的约定，三维装配后按真实质量与位置复核）：
  每个轴的滑台面中心（费斯托目录第 15 页：力与力矩的参考点是导轨中心与滑台纵向中心的交点）取在方案里该关节的原点；
  滑台的运动质量、下一轴模组的固定部分（本体质量 − 滑台质量）集中在该点；杆件按截面 × 长度 × 密度、质心在杆件两端中点；
  抓手（厂商给了质量的）与工件集中在工具点。
滑台的坐标（换算载荷用）：运动方向 = 关节轴线；水平轴的滑台面朝上（法向 +z），竖直轴的滑台面朝 +y；侧向 = 法向 × 运动方向。
  力：侧向 Fy、法向 Fz；力矩：绕运动方向 Mx（滚转）、绕侧向 My（俯仰）、绕法向 Mz（偏摆）。各项取节拍里绝对值的最大，
  不同时刻的最大值放在一起算载荷比较系数，偏保守。
成本：零件库没有价格数据，判不了。
末端转动（案例 B2，ADR-0115 44.5.6.2）：链上最后一个关节可以是轴线竖直的转动关节（C 轴），工具点要在它的轴线上（位置与转角无关）。
  节拍里按“取放条件的最大转角”转：一圈里水平走得最远的两段，前一段（去放料点）从 0 转到最大转角，后一段（回取料位）转回 0，
  与平移同时、同一梯形曲线。C 轴构件上放：转动头杆件、工件（按裁片长宽当薄板算转动惯量）、抓手（有质量时）；
  转动模组本体集中在 Z 构件上的关节原点。转动模组按 engine.smart_actuator 选（同案例 A，只选有机械接口数据的一体化关节模组）。
"""

from __future__ import annotations

import copy
import json
import math
import sys
from collections.abc import Mapping
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
FORMAT = "gantry-build/1"
MAX_ROUNDS = 5
ACCEL = 0.25                    # 同 assist.robot_cell.ACCEL
SAFETY = 1.2                    # 直线模组的安全系数（同案例 A 的 BASE_REQ）
GRIPPER_SF = 2.0                # ADR-0115 44.5.4
SAMPLE_HZ = 1000
TOL_MM = 1.0
DRIVE_TYPES = {"belt_linear": {"belt"}, "ballscrew": {"ballscrew"}}
EE_TYPES = {"vacuum": "suction_cup", "suction": "suction_cup", "needle": "needle", "gripper": "finger"}
G = 9.80665
ASSUMPTIONS = [
    f"直线模组安全系数 {SAFETY:g}（推力与滑台载荷都乘），抓手保持力安全系数 {GRIPPER_SF:g}（ADR-0115 44.5.4）",
    ("各轴的滑台面中心取在方案里该关节的原点；滑台运动质量、下一轴模组的固定部分集中在该点；杆件质量按截面、长度与材料密度，"
     "质心在两端中点；抓手与工件集中在工具点——三维装配后按真实质量与偏置复核"),
    "水平轴滑台面朝上、竖直轴滑台面朝 +y；各项载荷取节拍里绝对值的最大，放在一起算载荷比较系数（偏保守）",
    ("推力取多体动力学的稳定峰值：理想梯形速度曲线的加加速度无限大，软约束在加速度突变处有约 13% 的数值过冲，"
     "突变后 8 个约束时间常数内的点不计（原始峰值并列在结果里）；电机、联轴器的转动惯量没有计入（库里没有电机）"),
    "节拍只算动作与停留时间；停稳（振动衰减）的时间要看横梁的一阶频率（有限元那一步）",
]


X_SUPPORTS = ("one_side", "both_sides")
PAIR_NOTE = ("X 两边各一根同型号模组（都带电机、电子同步）：X 关节处的总反力按简支分给两边——推力、侧向力、法向力各一半，"
             "滚转力矩变成两边法向力 ±M/距离、偏摆力矩变成两边推力 ±M/距离、俯仰力矩两边各一半；两滑台中心距 = Y 模组长"
             "（ADR-0115 44.5.7）。反力从 X 关节原点搬到两滑台中点时按各分量绝对值的最大相加（偏保守）")


class BuildError(ValueError):
    pass


def _library():
    from kb.library import JsonLibrary

    return JsonLibrary(ROOT / "data" / "library")


def _pv(comp: Mapping | None, k: str):
    v = ((comp or {}).get("params") or {}).get(k)
    return v.get("value") if isinstance(v, dict) else None


# ---------------------------------------------------------------- 运动学与节拍
def axes(concept: Mapping) -> list[dict]:
    """龙门的各轴（基座到末端的顺序）：{"joint", "axis"（世界坐标单位向量）, "dir"（0/1/2）, "lo", "hi", "transmission"}。
    不是全部移动关节、或轴线不沿坐标轴（零位时）时报错——这一步只做直角坐标龙门"""
    from analysis.robot import kinematics as K

    m = K.build(concept)
    T = K.fk(m)
    out = []
    w = wrist(concept)
    for j in K.chain(m):
        if w and j.id == w["joint"]:
            continue
        if j.type != "prismatic":
            raise BuildError(f"关节 {j.id} 是{j.type}关节：这一步只做全部是移动关节的龙门（转动关节走 assist.robot_build）")
        a = T[j.parent][:3, :3] @ j.axis
        k = int(np.argmax(np.abs(a)))
        if abs(abs(a[k]) - 1.0) > 1e-9:
            raise BuildError(f"关节 {j.id} 的轴线 {a.round(4).tolist()} 不沿坐标轴：不是直角坐标龙门")
        out.append({"joint": j.id, "axis": np.sign(a[k]) * np.eye(3)[k], "dir": k, "lo": j.lo, "hi": j.hi,
                    "transmission": j.raw.get("transmission")})
    if len({a["dir"] for a in out}) != len(out):
        raise BuildError("有两个轴沿同一方向：这一步只做每个方向一个轴的龙门")
    return out


def wrist(concept: Mapping) -> dict | None:
    """末端的 C 轴：链上最后一个关节是轴线竖直的转动关节、工具点在轴线上时返回 {"joint", "link", "lo", "hi", "origin_mm"}；
    最后一个关节不是转动关节时 None；是转动关节但轴线不竖直、或工具点不在轴线上时报错"""
    from analysis.robot import kinematics as K

    m = K.build(concept)
    ch = K.chain(m)
    if not ch or ch[-1].type != "revolute":
        return None
    j = ch[-1]
    T = K.fk(m)
    a = T[j.parent][:3, :3] @ j.axis
    if abs(abs(a[2]) / np.linalg.norm(a) - 1.0) > 1e-9:
        raise BuildError(f"关节 {j.id} 是转动关节、轴线 {a.round(4).tolist()} 不竖直：末端只做绕竖直轴转的 C 轴")
    pj = (T[j.parent] @ np.append(j.origin, 1.0))[:3]
    tp = K.tool_point(m)
    if math.hypot(tp[0] - pj[0], tp[1] - pj[1]) > TOL_MM:
        raise BuildError(f"工具点不在 {j.id} 的轴线上（水平偏 {math.hypot(tp[0] - pj[0], tp[1] - pj[1]):.1f} mm）：转动时取放点会跟着转")
    return {"joint": j.id, "link": j.child, "lo": j.lo, "hi": j.hi, "origin_mm": j.origin.tolist()}


def joint_values(concept: Mapping, p_mm) -> dict[str, float]:
    """末端到 p_mm 时各轴的位置（mm）。龙门是线性的：工具点 = 零位工具点 + Σ q × 轴线；够不着（另两个方向差 > 1 mm）或超行程报错"""
    from analysis.robot import kinematics as K

    m = K.build(concept)
    ax = axes(concept)
    d = np.asarray(p_mm, float) - K.tool_point(m)
    q = {a["joint"]: float(d @ a["axis"]) for a in ax}
    rest = d - sum(q[a["joint"]] * a["axis"] for a in ax)
    if np.linalg.norm(rest) > TOL_MM:
        raise BuildError(f"末端到不了 {list(p_mm)}：没有轴的方向差 {np.round(rest, 1).tolist()} mm")
    for a in ax:
        v = q[a["joint"]]
        if (a["lo"] is not None and v < a["lo"] - 1e-6) or (a["hi"] is not None and v > a["hi"] + 1e-6):
            raise BuildError(f"末端到 {list(p_mm)} 时 {a['joint']} = {v:g} mm，超出行程 [{a['lo']:g}, {a['hi']:g}]")
    return q


def trapezoid(length: float, move_s: float, accel: float = ACCEL) -> tuple[float, float]:
    """同 assist.robot_cell.trapezoid：(最高速度, 加速度)，单位随 length（mm → mm/s、mm/s²）"""
    ta = accel * move_s
    v = length / (move_s - ta)
    return v, v / ta


def cycle(concept: Mapping, rotation_deg: float | None = None) -> dict:
    """一个节拍：{"initial", "drives"（analysis.mbd 的多段路径）, "segments", "total_s", "axes": {关节: 最高速度、加速度、走过的范围},
    "tool": {最高速度、最大加速度}}；有 C 轴时多一项 "wrist"（转角 °、最高转速 rpm、角加速度 °/s²，模块说明里的转法）"""
    moves = [t for t in concept.get("tasks") or [] if t.get("type") == "cartesian_move"]
    if not moves or len(moves) != len(concept.get("tasks") or []):
        raise BuildError("节拍要全部用直线动作（cartesian_move）写")
    for k, mv in enumerate(moves):
        nxt = moves[(k + 1) % len(moves)]
        if math.dist(mv["to_mm"], nxt["from_mm"]) > TOL_MM:
            raise BuildError(f"直线动作没有首尾相连：第 {k + 1} 段的终点不是下一段的起点")
    ax = axes(concept)
    q0 = joint_values(concept, moves[0]["from_mm"])
    t, cur = 0.0, dict(q0)
    segs, paths = [], {a["joint"]: [] for a in ax}
    vmax = {a["joint"]: 0.0 for a in ax}
    amax = dict(vmax)
    seen = {a["joint"]: [cur[a["joint"]]] for a in ax}
    tool_v = tool_a = 0.0
    for mv in moves:
        T = float(mv["move_s"])
        if T <= 0:
            raise BuildError(f"动作 {mv['name']} 的用时要大于 0")
        q1 = joint_values(concept, mv["to_mm"])
        L = math.dist(mv["from_mm"], mv["to_mm"])
        v, a = trapezoid(L, T)
        tool_v, tool_a = max(tool_v, v), max(tool_a, a)
        for jid, segs_j in paths.items():
            dq = q1[jid] - cur[jid]
            if abs(dq) > 1e-9:
                segs_j.append({"to": round(q1[jid], 6), "t0_s": round(t, 6), "t1_s": round(t + T, 6), "accel_ratio": ACCEL})
                vj, aj = trapezoid(abs(dq), T)
                vmax[jid], amax[jid] = max(vmax[jid], vj), max(amax[jid], aj)
            seen[jid].append(q1[jid])
        dw = float(mv.get("dwell_s") or 0.0)
        segs.append({"name": mv["name"], "t0_s": round(t, 6), "t1_s": round(t + T, 6), "dwell_s": dw,
                     "from_mm": list(mv["from_mm"]), "to_mm": list(mv["to_mm"]), "length_mm": round(L, 3),
                     "speed_m_s": round(v / 1000, 4), "accel_m_s2": round(a / 1000, 4),
                     "joints_to_mm": {k: round(x, 3) for k, x in q1.items()}})
        t += T + dw
        cur = q1
    drives = [{"joint": jid, "kind": "path", "segments": sg} if sg else {"joint": jid, "kind": "hold"} for jid, sg in paths.items()]
    q0 = dict(q0)
    w = wrist(concept)
    wr = None
    if w is not None:
        q0[w["joint"]] = 0.0
        rot = float(rotation_deg or 0.0)
        if rot and ((w["hi"] is not None and rot > w["hi"] + 1e-9) or (w["lo"] is not None and w["lo"] > 1e-9)):
            raise BuildError(f"{w['joint']} 转 {rot:g}° 超出行程 [{w['lo']:g}, {w['hi']:g}]°")
        horiz = sorted(range(len(segs)), key=lambda k: -math.hypot(segs[k]["to_mm"][0] - segs[k]["from_mm"][0],
                                                                  segs[k]["to_mm"][1] - segs[k]["from_mm"][1]))[:2]
        go, back = sorted(horiz)
        wsegs = []
        if rot:
            for k, to in ((go, rot), (back, 0.0)):
                wsegs.append({"to": to, "t0_s": segs[k]["t0_s"], "t1_s": segs[k]["t1_s"], "accel_ratio": ACCEL})
                segs[k]["wrist_to_deg"] = to
        drives.append({"joint": w["joint"], "kind": "path", "segments": wsegs} if wsegs else {"joint": w["joint"], "kind": "hold"})
        T = segs[go]["t1_s"] - segs[go]["t0_s"]
        vw, aw = trapezoid(rot, T) if rot else (0.0, 0.0)
        wr = {"joint": w["joint"], "rotation_deg": rot, "speed_rpm": round(vw / 6, 4), "accel_deg_s2": round(aw, 3),
              "move_s": round(T, 6), "segments": [segs[go]["name"], segs[back]["name"]]}
    out = {"initial": {k: round(v, 6) for k, v in q0.items()}, "drives": drives, "segments": segs, "total_s": round(t, 6),
            "axes": {jid: {"speed_m_s": round(vmax[jid] / 1000, 4), "accel_m_s2": round(amax[jid] / 1000, 4),
                           "travel_mm": [round(min(seen[jid]), 3), round(max(seen[jid]), 3)]} for jid in paths},
            "tool": {"speed_m_s": round(tool_v / 1000, 4), "accel_m_s2": round(tool_a / 1000, 4)}}
    if wr is not None:
        out["wrist"] = wr
    return out


# ---------------------------------------------------------------- 多体动力学模型
def K_build(concept: Mapping):
    from analysis.robot import kinematics as K

    return K.build(concept)


def frame(a: Mapping) -> dict[str, np.ndarray]:
    """滑台的坐标（世界坐标单位向量）：运动方向、法向（水平轴朝上，竖直轴朝 +y）、侧向 = 法向 × 运动方向"""
    e1 = np.asarray(a["axis"], float)
    n = np.array([0.0, 0.0, 1.0]) if a["dir"] != 2 else np.array([0.0, 1.0, 0.0])
    return {"motion": e1, "normal": n, "lateral": np.cross(n, e1)}


def masses(concept: Mapping, picks: Mapping[str, Mapping], gripper_kg: float | None, part_kg: float,
           part_size_mm: tuple[float, float] | None = None, pair: str | None = None) -> dict:
    """各轴运动部分上的集中质量 {关节: [(名称, kg, 位置 mm（该轴构件坐标）[, 薄板长宽 mm])]}——模块说明里的放法；缺的质量不计、写进 missing。
    有 C 轴时多一个 C 轴构件：工件按薄板（裁片长宽）算转动惯量，其余集中"""
    from analysis.robot import kinematics as K
    from analysis.robot import mjcf as RM

    m = K.build(concept)
    ax = axes(concept)
    w = wrist(concept)
    lm, probs = RM.link_masses(concept)
    out, missing = {}, list(probs)
    for i, a in enumerate(ax):
        j = next(x for x in m.joints if x.id == a["joint"])
        rows = []
        pk = picks.get(a["joint"]) or {}
        if pk.get("carriage_kg") is not None:
            if a["joint"] == pair:                       # 双侧支撑：两个 X 滑台一起动（位置先放在关节原点，三维装配后按真实位置）
                rows.append((f"{pk['model']} 滑台 × 2", 2 * pk["carriage_kg"], [0.0, 0.0, 0.0]))
            else:
                rows.append((f"{pk['model']} 滑台", pk["carriage_kg"], [0.0, 0.0, 0.0]))
        elif pk:
            missing.append(f"{pk['model']} 的滑台质量厂商没给")
        if i + 1 < len(ax):
            nk = picks.get(ax[i + 1]["joint"]) or {}
            if nk.get("body_kg") is not None:
                nj = next(x for x in m.joints if x.id == ax[i + 1]["joint"])
                rows.append((f"{nk['model']} 本体（不含滑台）", nk["body_kg"], nj.origin.tolist()))
        if w is not None and i + 1 == len(ax):
            wk = picks.get(w["joint"]) or {}
            if wk.get("mass_kg") is not None:
                rows.append((f"{wk['model']} 转动模组", wk["mass_kg"], w["origin_mm"]))
            elif wk:
                missing.append(f"{wk.get('model')} 的质量厂商没给")
        if j.child in lm:
            mid = (np.zeros(3) + RM._segment(m, j.child)) / 2
            rows.append((f"杆件 {j.child}", lm[j.child], mid.tolist()))
        if j.child == m.tool_link:
            rows.append(("工件（单片）", part_kg, m.tool_offset.tolist()))
            if gripper_kg is not None:
                rows.append(("抓手", gripper_kg, m.tool_offset.tolist()))
        out[a["joint"]] = rows
    if w is not None:
        rows = []
        if w["link"] in lm:
            rows.append((f"杆件 {w['link']}", lm[w["link"]], ((np.zeros(3) + RM._segment(m, w["link"])) / 2).tolist()))
        rows.append(("工件（单片）", part_kg, m.tool_offset.tolist(), *([tuple(part_size_mm)] if part_size_mm else [])))
        if gripper_kg is not None:
            rows.append(("抓手", gripper_kg, m.tool_offset.tolist()))
        if not part_size_mm:
            missing.append("裁片尺寸没给：工件按集中质量算，C 轴转动惯量偏小")
        out[w["joint"]] = rows
    if gripper_kg is None:
        missing.append("抓手质量厂商没给（未计入运动质量）")
    return {"bodies": out, "missing": missing}


def mjcf(concept: Mapping, bodies: Mapping[str, list], origins: Mapping[str, list] | None = None) -> str:
    """MJCF（米、千克）：每个轴一个构件，原点在该关节（= 滑台面中心），沿轴线滑动；质量为集中质量（小球几何）。
    origins：{关节: 构件原点在上一构件坐标系里的位置 mm}，三维装配后按真实的滑台面中心给（assist.gantry_cad）；不给时用方案的关节原点"""
    from analysis.robot import kinematics as K

    m = K.build(concept)
    ax = axes(concept)
    if (concept.get("base") or {}).get("mount") not in (None, "table", "floor"):
        raise BuildError("龙门只做装在台面或地面上的（基座坐标系 = 世界坐标系）")

    def f(v):
        return " ".join(f"{float(x):.6g}" for x in v)

    def geoms(jid, rows):
        out = []
        for k, (_name, kg, pos, *plate) in enumerate(rows):
            if kg and kg > 0 and plate:                          # 薄板（裁片）：box，厚 1 mm
                half = f"{plate[0][0] / 2000:.6g} {plate[0][1] / 2000:.6g} 0.0005"
                out.append(f'<geom name="{jid}_m{k}" type="box" size="{half}" pos="{f(np.asarray(pos) / 1000)}" mass="{kg:.6g}" '
                           'contype="0" conaffinity="0"/>')
            elif kg and kg > 0:
                out.append(f'<geom name="{jid}_m{k}" type="sphere" size="0.005" pos="{f(np.asarray(pos) / 1000)}" mass="{kg:.6g}" '
                           'contype="0" conaffinity="0"/>')
        if not out:
            out.append('<geom type="sphere" size="0.001" mass="1e-6" contype="0" conaffinity="0"/>')
        return "".join(out)

    xml = ""
    w = wrist(concept)
    if w is not None:
        j = next(x for x in m.joints if x.id == w["joint"])
        o = np.asarray((origins or {}).get(w["joint"], j.origin), float)
        xml = (f'<body name="{j.child}" pos="{f(o / 1000)}"><joint name="{j.id}" type="hinge" axis="{f(j.axis)}"/>'
               f'{geoms(w["joint"], bodies[w["joint"]])}</body>')
    for a in reversed(ax):
        j = next(x for x in m.joints if x.id == a["joint"])
        o = np.asarray((origins or {}).get(a["joint"], j.origin), float)
        xml = (f'<body name="{j.child}" pos="{f(o / 1000)}"><joint name="{j.id}" type="slide" axis="{f(j.axis)}"/>'
               f'{geoms(a["joint"], bodies[a["joint"]])}{xml}</body>')
    return f'<mujoco model="{concept.get("name", "gantry")}"><worldbody>{xml}</worldbody></mujoco>'


def dynamics(concept: Mapping, bodies: Mapping, cyc: Mapping, origins: Mapping | None = None) -> dict:
    import analysis
    from analysis.robot import kinematics as K

    m = K.build(concept)
    links = [next(x for x in m.joints if x.id == a["joint"]).child for a in axes(concept)]
    r = analysis.run("mbd", {"force_solver": "soft", "model": {"kind": "mjcf", "xml": mjcf(concept, bodies, origins)}, "duration_s": cyc["total_s"] + 0.1,
                             "sample_hz": SAMPLE_HZ, "initial": cyc["initial"], "drives": cyc["drives"], "reactions": links})
    if r.get("status") != "ok":
        raise BuildError("多体动力学没算成：" + "；".join(r.get("messages") or []))
    return r


def split_pair(tot: Mapping, mx: Mapping, d_mm: float, r_mm) -> dict:
    """双侧支撑的 X：每根模组（取受力大的一边）的载荷。tot 是 X 关节处总的（axis_loads 一项），mx 是反力各分量绝对值的最大（N、N·m，
    在 X 关节原点），r_mm 是两滑台中点相对 X 关节原点的位置，d_mm 两滑台中心距（沿 y）。见 PAIR_NOTE"""
    F = np.array([mx["fx"], mx["fy"], mx["fz"]], float)
    M = np.array([mx["mx"], mx["my"], mx["mz"]], float)
    r = np.abs(np.asarray(r_mm, float)) / 1000
    Mm = M + np.array([r[1] * F[2] + r[2] * F[1], r[0] * F[2] + r[2] * F[0], r[0] * F[1] + r[1] * F[0]])   # |r × F| 各分量的上界
    d = d_mm / 1000
    return {**tot, "thrust_n": round(tot["thrust_n"] / 2 + Mm[2] / d, 4), "thrust_peak_raw_n": round(tot["thrust_peak_raw_n"] / 2 + Mm[2] / d, 4),
            "thrust_rms_n": round(tot["thrust_rms_n"] / 2, 4), "force_lateral_n": round(F[1] / 2, 4),
            "force_normal_n": round(F[2] / 2 + Mm[0] / d, 4), "moment_roll_nm": 0.0, "moment_pitch_nm": round(Mm[1] / 2, 4),
            "moment_yaw_nm": 0.0,
            "pair": {"qty": 2, "spacing_mm": round(d_mm, 3), "mid_offset_mm": [round(float(x), 3) for x in r_mm],
                     "total": {k: tot[k] for k in ("thrust_n", "force_lateral_n", "force_normal_n", "moment_roll_nm", "moment_pitch_nm",
                                                   "moment_yaw_nm")},
                     "moment_at_mid_nm": [round(float(x), 4) for x in Mm], "note": PAIR_NOTE}}


def axis_loads(concept: Mapping, res: Mapping) -> dict[str, dict]:
    """每个轴：推力（稳定峰值与原始峰值）、速度、滑台载荷（换到滑台坐标，绝对值最大）"""
    from analysis.robot import kinematics as K

    m = K.build(concept)
    d = res["data"]
    dr = {x["joint"]: x for x in d["drives"]}
    out = {}
    for a in axes(concept):
        jid = a["joint"]
        child = next(x for x in m.joints if x.id == jid).child
        mx = d["reactions"][child]["max_abs_settled"]
        fr = frame(a)
        F = np.array([mx["fx"], mx["fy"], mx["fz"]])
        M = np.array([mx["mx"], mx["my"], mx["mz"]])

        def comp(v, e):
            return float(abs(np.asarray(e)) @ v)                # 轴线沿坐标轴：取对应分量

        x = dr.get(jid) or {}
        out[jid] = {"thrust_n": round(x.get("peak_settled") or 0.0, 4), "thrust_peak_raw_n": round(x.get("peak") or 0.0, 4),
                    "thrust_rms_n": round(x.get("rms") or 0.0, 4), "speed_mm_s": round(x.get("speed_max") or 0.0, 3),
                    "force_lateral_n": round(comp(F, fr["lateral"]), 4), "force_normal_n": round(comp(F, fr["normal"]), 4),
                    "moment_roll_nm": round(comp(M, fr["motion"]), 4), "moment_pitch_nm": round(comp(M, fr["lateral"]), 4),
                    "moment_yaw_nm": round(comp(M, fr["normal"]), 4)}
    return out


def reaction_max(concept: Mapping, res: Mapping, jid: str) -> dict:
    """该轴构件在关节原点处反力各分量绝对值的最大（稳定段）"""
    child = next(x for x in K_build(concept).joints if x.id == jid).child
    return dict(res["data"]["reactions"][child]["max_abs_settled"])


# ---------------------------------------------------------------- 选件
def requirement(a: Mapping, cyc: Mapping, ld: Mapping) -> dict:
    lo, hi = a["lo"], a["hi"]
    req = {"stroke_mm": None if lo is None or hi is None else float(hi - lo), "speed_m_s": cyc["axes"][a["joint"]]["speed_m_s"],
           "accel_m_s2": cyc["axes"][a["joint"]]["accel_m_s2"], "safety_factor": SAFETY,
           **{k: ld[k] for k in ("thrust_n", "force_lateral_n", "force_normal_n", "moment_roll_nm", "moment_pitch_nm",
                                 "moment_yaw_nm")}}
    return req


def pick_axis(lib, a: Mapping, req: Mapping) -> dict:
    """一个轴：方案写的驱动方式里没有“不通过”的最轻的；返回 {"component", "model", "check", "mass_kg", "carriage_kg", "body_kg",
    "candidates", "rejected"}，选不出时 component 为 None"""
    from engine import linear_module as LM

    comps = list(lib.all())
    types = DRIVE_TYPES.get(a["transmission"] or "")
    cands = LM.candidates(req, comps, top=40, drive_types=types)
    rej = [r for r in LM.rejected(req, comps)
           if not types or _pv(lib.get(r["component"]), "drive_type") in types]
    ok = [c for c in cands if c["mass_kg"] is not None]
    out = {"drive_types": sorted(types) if types else None, "candidates": [{"component": c["component"], "overall": c["overall"],
                                                                           "mass_kg": c["mass_kg"]} for c in cands],
           "rejected": [{"component": r["component"], "why": [f"{x['check']} {x.get('message', '')}" for x in r["checks"]
                                                              if x["status"] == "fail"]} for r in rej]}
    if not ok:
        return dict(out, component=None, model=None, check=None, mass_kg=None, carriage_kg=None, body_kg=None)
    best = ok[0]
    comp = lib.get(best["component"])
    car = _pv(comp, "carriage_mass_kg")
    return dict(out, component=best["component"], model=comp.get("model"), check=best, mass_kg=round(best["mass_kg"], 4),
                carriage_kg=car, body_kg=None if car is None else round(best["mass_kg"] - car, 4))


def wrist_requirement(res: Mapping, jid: str) -> dict:
    from analysis import mbd

    return mbd.requirement(res, jid, base={"safety_factor": SAFETY})


def pick_wrist(lib, req: Mapping, res: Mapping, jid: str) -> dict:
    """C 轴：有机械接口数据的一体化关节模组里没有“不通过”的最轻的（同案例 A，assist.robot_build.pick_smart）；
    返回 {"component", "model", "check", "mass_kg", "candidates", "shortfall"}，选不出时 component 为 None"""
    from assist import robot_build as RB

    pts = RB.operating_points(res, [jid])
    best, n = RB.pick_smart(lib, req, pts)
    if best is None:
        return {"component": None, "model": None, "check": None, "mass_kg": None, "candidates": n,
                "shortfall": RB.smart_shortfall(lib, req, pts)}
    comp = lib.get(best["component"])
    return {"component": best["component"], "model": comp.get("model"), "check": best, "mass_kg": round(best["mass_kg"], 4),
            "candidates": n, "shortfall": None}


def pick_gripper(lib, concept: Mapping, cond: Mapping, tool_accel: float) -> dict:
    """抓手：方案写的类型（真空 → 吸盘）里保持力判通过的；并列每种类型的代表供人比较"""
    from engine import gripper as GR

    req = {"part_mass_kg": cond.get("part_mass"), "accel_m_s2": tool_accel, "safety_factor": GRIPPER_SF, "count": 1,
           "material": "布料"}
    cmp_ = GR.compare(req, list(lib.all()))
    want = EE_TYPES.get(((concept.get("end_effector") or {}).get("type") or "").lower())
    chosen = next((r for r in cmp_ if r["type"] == want and r["checks"][0]["status"] == "pass"), None)
    out = {"requirement": req, "required_force_n": GR.required_force(req), "type_wanted": want,
           "compare": [{"component": r["component"], "model": lib.get(r["component"]).get("model"), "type": r["type"],
                        "type_name": GR.TYPE_NAMES.get(r["type"], r["type"]), "overall": r["overall"],
                        "holding_force_n": r.get("holding_force_n"), "mass_kg": r["mass_kg"],
                        "checks": r["checks"]} for r in cmp_]}
    if chosen is None:
        return dict(out, component=None, model=None, mass_kg=None,
                    note=f"方案要的{GR.TYPE_NAMES.get(want, '抓手')}里没有保持力判通过的")
    return dict(out, component=chosen["component"], model=lib.get(chosen["component"]).get("model"), mass_kg=chosen["mass_kg"],
                checks=chosen["checks"], overall=chosen["overall"])


def repeatability(lib, picks: Mapping, target_mm: float | None) -> dict:
    """各轴重复定位精度最坏相加（直角坐标龙门：各轴误差直接叠到末端）"""
    rows, total, missing = [], 0.0, []
    for jid, p in picks.items():
        r = _pv(lib.get(p["component"]), "repeatability_mm") if p.get("component") else None
        if r is None:
            missing.append(jid)
            continue
        rows.append({"joint": jid, "model": p["model"], "repeatability_mm": r})
        total += abs(r)
    out = {"rows": rows, "worst_mm": round(total, 4), "target_mm": target_mm}
    if missing or target_mm is None:
        out["status"] = "unknown"
        out["note"] = ("厂商没给重复定位精度：" + "、".join(missing)) if missing else "需求没给重复定位精度"
    else:
        out["status"] = "pass" if total <= target_mm + 1e-9 else "fail"
        out["note"] = (f"各轴重复定位精度最坏相加 ±{total:g} mm，要求 ±{target_mm:g} mm（只含直线模组本身；"
                       "横梁变形与振动在有限元那一步，抓手放料偏差没有公开数据）")
    return out


def motor_need(lib, a: Mapping, p: Mapping, ld: Mapping, cyc: Mapping) -> dict:
    """电机要的：力矩 = 推力 × 每转行程 / 2π（不含传动效率，厂商没给）、转速 = 最高速度 / 每转行程。库里没有配这类模组的电机，没选"""
    lead = _pv(lib.get(p["component"]), "lead_mm") if p.get("component") else None
    if not lead:
        return {"status": "unknown", "note": "厂商没给每转行程，电机要的力矩、转速算不了"}
    tq = ld["thrust_n"] * SAFETY * lead / 1000 / (2 * math.pi)
    rpm = cyc["axes"][a["joint"]]["speed_m_s"] * 1000 / lead * 60
    return {"status": "unknown", "lead_mm": lead, "torque_nm": round(tq, 4), "speed_rpm": round(rpm, 1),
            "note": f"电机轴上要 {tq:.3g} N·m（推力 × 安全系数 {SAFETY:g} × 每转行程 {lead:g} mm / 2π，传动效率厂商没给、未计）、"
                    f"{rpm:.0f} rpm；零件库里没有配费斯托模组的电机与电机套件，电机没选"}


def y_length(lib, p: Mapping) -> float | None:
    """Y 模组总长 = L1 + 行程（双侧支撑时两 X 滑台中心距）"""
    from assist.gantry_cad import _env

    if not p or not p.get("component"):
        return None
    L1 = _env(lib.get(p["component"])).get("length_mm")
    return None if L1 is None else L1 + p["requirement"]["stroke_mm"]


def build(concept: Mapping, cond: Mapping, layout=None, start: Mapping | None = None, x_support: str = "one_side",
          pair_geom=None) -> dict:
    """选件循环。layout(picks) 给定时（三维装配后复核，assist.gantry_cad），每轮的集中质量与构件原点由它按当前选件给出：
    返回 {"bodies", "missing", "origins"}；start 是起始选件（第一步的结果），不给时从“只有杆件与工件”开始。
    x_support="both_sides"：X 两边各一根（ADR-0115 44.5.7）；pair_geom(picks) → (两滑台中心距 mm, 中点相对 X 关节原点 mm)，
    不给时中心距取 Y 模组总长、中点取 Y 关节原点 + Y 行程中点"""
    if x_support not in X_SUPPORTS:
        raise BuildError(f"x_support 只能是 {X_SUPPORTS}")
    lib = _library()
    concept = copy.deepcopy(dict(concept))
    part = cond.get("part_mass")
    if not isinstance(part, (int, float)) or isinstance(part, bool):
        raise BuildError("取放条件里没有单片质量：载荷算不了")
    ax = axes(concept)
    w = wrist(concept)
    rot = cond.get("max_rotation")
    if w is not None and not isinstance(rot, (int, float)):
        raise BuildError("方案有 C 轴，取放条件里没有放料最大转角：C 轴怎么转定不了")
    cyc = cycle(concept, rot if w is not None else None)
    size = ((cond["part_length"], cond["part_width"]) if isinstance(cond.get("part_length"), (int, float))
            and isinstance(cond.get("part_width"), (int, float)) else None)
    grip = pick_gripper(lib, concept, cond, cyc["tool"]["accel_m_s2"])
    picks: dict[str, dict] = {j: dict(p) for j, p in (start or {}).items()}
    pair = None
    if x_support == "both_sides":
        if len(ax) < 2 or ax[0]["dir"] != 0 or ax[1]["dir"] != 1:
            raise BuildError("双侧支撑只做 X–Y（加 Z、C）的龙门：第一轴沿 x、第二轴沿 y")
        pair = ax[0]["joint"]
    rounds = []
    for _ in range(MAX_ROUNDS):
        ms = (masses(concept, picks, grip.get("mass_kg"), float(part), size if w is not None else None, pair) if layout is None
              else layout(picks, grip.get("mass_kg"), float(part)))
        res = dynamics(concept, ms["bodies"], cyc, ms.get("origins"))
        loads = axis_loads(concept, res)
        new = {}
        if w is not None:                              # C 轴先选：它的质量压在 Z 上
            wreq = wrist_requirement(res, w["joint"])
            new[w["joint"]] = dict(pick_wrist(lib, wreq, res, w["joint"]), requirement=wreq)
        for a in reversed(ax):                         # 末端那一轴先选（它的质量压在前面的轴上）
            if a["joint"] == pair:                     # Y 已选好：按 Y 模组长把总反力分给两边
                yj = ax[1]["joint"]
                if pair_geom is not None:
                    d_mm, r_mm = pair_geom(new)
                else:
                    d_mm = y_length(lib, new[yj])
                    yo = next(j for j in K_build(concept).joints if j.id == yj).origin
                    r_mm = [float(yo[0]), float(yo[1]) + (ax[1]["lo"] + ax[1]["hi"]) / 2, float(yo[2])]
                if d_mm is None:
                    raise BuildError(f"{new[yj].get('model')} 的外形长度（L1）没登记：两边 X 滑台的距离定不了")
                loads[pair] = split_pair(loads[pair], reaction_max(concept, res, pair), d_mm, r_mm)
            new[a["joint"]] = dict(pick_axis(lib, a, requirement(a, cyc, loads[a["joint"]])),
                                   requirement=requirement(a, cyc, loads[a["joint"]]))
        new = {j: new[j] for j in [a["joint"] for a in ax] + ([w["joint"]] if w else [])}
        rounds.append({"moving_masses": {j: [[n, round(k, 4)] for n, k, *_ in rows] for j, rows in ms["bodies"].items()},
                       "loads": loads, "picks": {j: p["component"] for j, p in new.items()}})
        stable = rounds[-1]["picks"] == {j: p.get("component") for j, p in picks.items()}
        picks = new
        if any(p["component"] is None for p in picks.values()):
            bad = [j for j, p in picks.items() if p["component"] is None]
            why = "；".join(f"{j}：{picks[j]['shortfall']}" for j in bad if picks[j].get("shortfall"))
            return {"format": FORMAT, "status": "fail", "rounds": rounds, "cycle": cyc, "picks": picks, "gripper": grip,
                    "note": "有轴选不出：" + "、".join(bad) + (f"（{why}）" if why else "")}
        if stable:
            break
    else:
        return {"format": FORMAT, "status": "fail", "rounds": rounds, "cycle": cyc, "picks": picks, "gripper": grip,
                "note": f"{MAX_ROUNDS} 轮后选型仍在变"}
    d = res["data"]
    target = cond.get("repeatability")
    lin = {a["joint"]: picks[a["joint"]] for a in ax}
    rep = repeatability(lib, lin, float(target) if isinstance(target, (int, float)) and not isinstance(target, bool) else None)
    if w is not None:
        rep["note"] += f"；C 轴 {w['joint']} 在工具点的轴线上，转角误差不影响放料位置（裁片转角精度需求没给）"
    lim = cond.get("cycle")
    ct = {"status": "unknown" if lim is None else ("pass" if cyc["total_s"] <= lim + 1e-9 else "fail"),
          "total_s": cyc["total_s"], "limit_s": lim,
          "note": (f"一圈 {len(cyc['segments'])} 段直线动作加停留 {cyc['total_s']:g} s" + (f"，要求 ≤ {lim:g} s" if lim else "")
                   + "；各轴的速度、加速度由所选模组核（L2、L3）；停稳时间另看横梁一阶频率")}
    motors = {a["joint"]: motor_need(lib, a, picks[a["joint"]], loads[a["joint"]], cyc) for a in ax}
    if pair:
        motors[pair]["note"] = "两根各一台：" + motors[pair]["note"]
    open_items = [f"{j}（{p['model']}）：{c['check']} {c.get('message', '')}" for j, p in picks.items()
                  for c in p["check"]["checks"] if c["status"] == "unknown"]
    open_items += [f"抓手（{grip.get('model') or '未选'}）：{c['check']} {c.get('message', '')}" for c in grip.get("checks") or []
                   if c["status"] == "unknown"]
    open_items += [f"质量没计入：{x}" for x in ms["missing"]]
    open_items += [f"电机（{j}）：{x['note']}" for j, x in motors.items()]
    if any(a["dir"] == 2 for a in ax):
        open_items.append("竖直轴断电会下滑：要带抱闸的电机（库里没有电机，未选）")
    status = "pass" if grip.get("component") and rep["status"] != "fail" and ct["status"] != "fail" else "fail"
    wrist_out = None
    if w is not None:
        dw = next(x for x in d["drives"] if x["joint"] == w["joint"])
        wrist_out = {**cyc["wrist"], "torque_peak_nm": round(dw["peak"], 5), "torque_peak_settled_nm": round(dw["peak_settled"], 5),
                     "torque_rms_nm": round(dw["rms"], 5),
                     "speed_max_rpm": round(dw["speed_max"], 3), "inertia_max_kgm2": round(dw["inertia_max_kgm2"], 7),
                     "note": "C 轴力矩只含转动头、工件（薄板）与抓手（有质量时）的惯性；风阻、气管拖拽没计"}
        if (picks[w["joint"]].get("check") or {}).get("overall") == "fail":
            status = "fail"

    def r3(xs):
        return [round(float(x), 3) for x in xs or []]

    keep = {j: {k: r3(s.get(k)) for k in ("q", "speed", "drive", "accel")} for j, s in d["series"].items() if j != "t_s"}
    return {"format": FORMAT, "status": status, "rounds": rounds, "cycle": cyc, "loads": loads, "picks": picks, "gripper": grip,
            "repeatability": rep, "cycle_time": ct, "motors": motors, **({"wrist": wrist_out} if wrist_out else {}),
            "mbd": {"drives": d["drives"], "tracking_error_mm": round(d["tracking_error"] * 1000, 6),
                    "settle_window_s": d["settle_window_s"], "timestep_s": d["timestep_s"],
                    "reactions_max_abs": {b: r["max_abs_settled"] for b, r in d["reactions"].items()},
                    "series": {"t_s": r3(d["series"]["t_s"]), **keep}},
            "moving_masses": rounds[-1]["moving_masses"], "assumptions": ASSUMPTIONS + ([PAIR_NOTE] if pair else []), "open_items": open_items,
            "bom": bom(lib, concept, picks, grip, pair), **({"x_support": x_support} if pair else {}),
            "cost": {"status": "unknown", "note": "零件库没有价格数据；成本要等登记了有价格的公开目录才判得了"}}


def bom(lib, concept: Mapping, picks: Mapping, grip: Mapping, pair: str | None = None) -> dict:
    from analysis.robot import mjcf as RM

    rows = []
    for jid, p in picks.items():
        comp = lib.get(p["component"])
        if comp.get("category") == "smart_actuator":
            rows.append({"component": p["component"], "role": "rotary_actuator", "model": comp.get("model"), "vendor": comp.get("vendor"),
                         "qty": 1, "joints": [jid], "mass_kg_each": p["mass_kg"]})
            continue
        rows.append({"component": p["component"], "role": "linear_module", "model": comp.get("model"), "vendor": comp.get("vendor"),
                     "qty": 2 if jid == pair else 1, "joints": [jid], "stroke_mm": p["requirement"]["stroke_mm"], "mass_kg_each": p["mass_kg"]})
    if grip.get("component"):
        comp = lib.get(grip["component"])
        rows.append({"component": grip["component"], "role": "gripper", "model": comp.get("model"), "vendor": comp.get("vendor"),
                     "qty": 1, "joints": [], "mass_kg_each": grip.get("mass_kg")})
    ms = [None if r["mass_kg_each"] is None else r["mass_kg_each"] * r["qty"] for r in rows]
    lm = RM.link_masses(concept)[0]
    made = [{"link": lk["id"], "shape": lk["shape"], "section": lk.get("section"), "length_mm": lk["length_mm"],
             "material": lk.get("material"), "mass_kg": None if lk["id"] not in lm else round(lm[lk["id"]], 4)}
            for lk in concept["links"]]
    return {"purchased": rows, "purchased_mass_kg": None if any(m is None for m in ms) else round(sum(ms), 4), "made": made,
            "made_mass_kg": round(sum(lm.values()), 4),
            "notes": ["直线模组的电机、电机套件（联轴器、法兰）、横梁与立柱、真空发生器与气路、控制器不在零件库里，未列入",
                      "吸盘个数与排布要按裁片大小与平整度定（这里按 1 个吸盘核保持力，偏保守），布料透气漏气要试"]}


def summary(out: Mapping) -> str:
    lines = [f"结论：{out['status']}；{len(out['rounds'])} 轮" + (f"（{out['note']}）" if out.get("note") else "")]
    c = out["cycle"]
    lines.append(f"节拍 {c['total_s']:g} s；" + "；".join(f"{j} 最高 {a['speed_m_s']:g} m/s、{a['accel_m_s2']:g} m/s²"
                                                     for j, a in c["axes"].items()))
    for k, rd in enumerate(out["rounds"], 1):
        lines.append(f"第 {k} 轮：" + "；".join(f"{j} 推力 {x['thrust_n']:.1f} N（原始峰值 {x['thrust_peak_raw_n']:.1f}）、"
                                              f"Fz {x['force_normal_n']:.1f} N、My {x['moment_pitch_nm']:.2f} N·m"
                                              for j, x in rd["loads"].items()) + " → " + json.dumps(rd["picks"], ensure_ascii=False))
    for j, p in out["picks"].items():
        fv = next((x for x in (p.get("check") or {}).get("checks") or [] if x["check"] == "L5"), None)
        if p.get("component"):
            lines.append(f"{j}：选 {p['model']}（{p['mass_kg']:g} kg）；{(fv or {}).get('message', p['check'].get('overall', ''))}")
        elif p.get("shortfall"):
            lines.append(f"{j}：选不出（{p['shortfall']}）")
    if out.get("wrist"):
        wr = out["wrist"]
        lines.append(f"C 轴 {wr['joint']}：{wr['rotation_deg']:g}° / {wr['move_s']:g} s，最高 {wr['speed_max_rpm']:.1f} rpm、"
                     f"峰值力矩 {wr['torque_peak_nm']:.3g} N·m")
    g = out["gripper"]
    lines.append(f"抓手：{g.get('model') or g.get('note')}（至少 {g['required_force_n']:.3g} N）")
    if out.get("repeatability"):
        lines.append(f"重复定位精度：{out['repeatability']['status']}（{out['repeatability']['note']}）")
    lines += [f"待确认：{x}" for x in out.get("open_items", [])]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m assist.gantry_build",
                                 description="龙门取放机器人：节拍 → 多体动力学 → 直线模组与抓手（ADR-0115 44.5.5）")
    ap.add_argument("concept_result", type=Path, help="assist.robot_design 的结果（JSON）")
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--x-support", choices=X_SUPPORTS, default="one_side", help="X 单边（默认）或两边各一根（ADR-0115 44.5.7）")
    a = ap.parse_args(argv)
    cr = json.loads(a.concept_result.read_text(encoding="utf-8"))
    if cr.get("status") != "pass":
        print("构型循环没有通过，没有可用的方案", file=sys.stderr)
        return 1
    try:
        out = build(cr["chosen"], cr.get("conditions") or {}, x_support=a.x_support)
    except BuildError as ex:
        print(f"算不了：{ex}", file=sys.stderr)
        return 1
    print(summary(out), file=sys.stderr)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0 if out["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
