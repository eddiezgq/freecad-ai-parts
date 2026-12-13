"""整机仿真（ADR-0104 第 2、4 节；C1：两轴车床、三轴加工中心）。

在现有的切削仿真（`sim.simulate_mill` / `simulate_turn`，材料去除）之外，按机床模型（cam-machine/1）把整台机床动起来查：
1. 刀具（刃部）、刀杆、刀柄 ↔ 夹具、工作台等机床部件；
2. 主轴头等刀具一侧的部件 ↔ 工件一侧的部件、夹具、毛坯外形；
3. 刀杆、刀柄 ↔ 剩下的材料（铣：高度图；刃部切材料是正常的，不算）；
4. 轴位置由运动学逆解（`kinematics.inverse`）算，达不到或超程都报。
5. 工件一侧的部件、夹具、毛坯外形 ↔ 床身（不动的）部件，只在工件一侧的轴走动时查（附录 F.26.3 第 5 条）。
查不了的（刀长没给、刀柄外形没写、网格文件读不到、机床文件缺哪类部件）报“未知”，不当“通过”。
一段走刀中间的姿态按机床各轴的走法（RTCP：回转轴按角度线性插补、刀尖直线；其他：各轴线性插补）用正解算，
两次检查之间按相对速度上界做保守推进，详见 run 前面的说明（附录 F.26.3 第 1–3 条）。

设置 `machine_sim`：
  work_offset_mm: [x, y, z]     工件零点（G54）在工件一侧零位坐标里的位置
  fixtures: [{id, name, box_mm | cylinder_mm}]   夹具、压板、卡爪，工件坐标（程序坐标）
  tool_library: 刀具库文件路径（缺省用仓库的示例库）
  tools: {刀号: {"tool": 刀具库里的 id, "length_mm": 刀长（主轴端面基准点到刀尖）}}
  clearance_mm: 安全间隙（缺省 1；刀柄对剩下的材料也用它）
  step_mm: 至少每隔这么远查一次（缺省 5）；中间按保守推进加密
结果：{"status": pass | error | unknown, "checks": [...], "fingerprint": 16 位, "samples": 采样数（回放 trace 的点数）, "evals": 查过的姿态数（含保守推进加密的）}
指纹按机床、程序、刀具、毛坯、夹具、本模块版本算，写进程序头（ADR-0104 安全底线第 2 条）。
"""

from __future__ import annotations

import hashlib
import json
import math
from itertools import pairwise
from pathlib import Path

import numpy as np

from analysis.cam import collide as CL
from analysis.cam import holders as HD
from analysis.cam import kinematics as K
from analysis.cam import tools as TL
from analysis.common import progress as _PG

VERSION = "q2.1"                       # ADR-0106 Q2：车刀刀杆、网格部件（附录 F.26.3 的修正没改版本号：例子样张的指纹要用 FreeCAD 重算）

# 安全间隙（附录 F.26.3 第 6 条）：刀具、刀杆、刀柄、主轴头与夹具、机床部件、毛坯外形，以及刀柄与剩下的材料，都用这一个数
# （设置里的 clearance_mm，缺省 1 mm）。刀杆（刃部以上、柄径那一段）对剩料仍按 SHANK_TOL_MM：刀杆是刀具本身，
# 切到接近刃长时刀杆底面离材料不到 1 mm 是正常切削，不是碰撞。
DEFAULT_CLEARANCE_MM = 1.0
SHANK_TOL_MM = 0.05


class SimSetupError(ValueError):
    pass


def fingerprint(machine: dict, gcode: str, cfg: dict, stock: dict | None, tool_specs: dict) -> str:
    data = {k: v for k, v in machine.items() if not k.startswith("_")}       # 机床文件放在哪里不影响指纹
    if data.get("components"):                                               # 部件类别 role（ADR-0161 E1）只是分类，不影响仿真几何：
        data["components"] = [{k: v for k, v in c.items() if k != "role"} for c in data["components"]]   # 不进指纹，已发的示例程序指纹不变
    meshes = {}
    for c in machine.get("components") or []:                                # 网格部件按文件内容算
        if "mesh" in c and machine.get("_dir"):
            f = Path(machine["_dir"]) / c["mesh"]
            meshes[c["mesh"]] = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else None
    if meshes:
        data["_meshes"] = meshes
    blob = json.dumps({"v": VERSION, "machine": data, "gcode": gcode, "cfg": cfg, "stock": stock, "tools": tool_specs},
                      sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


# ---------------- 机床部件、刀具外形 ----------------

def _prefix_pose(machine: dict, attached: str, q: dict) -> np.ndarray:
    """部件跟着 attached 轴动：该轴所在链上从底座到它（含）的变换；base 不动；spindle 跟整条刀具链"""
    T = np.eye(4)
    for a in _chain_of(machine, attached):
        T = T @ K._motion(a, float(q.get(a["id"], 0.0)))
    return T


def _side(machine: dict, attached: str) -> str:
    if attached == "base":
        return "base"
    if attached == "spindle":
        return "tool"
    ax = next((a for a in machine["axes"] if a["id"] == attached), None)
    if ax is None:
        raise SimSetupError(f"部件跟着的轴 {attached!r} 机床里没有")
    if "carrier" not in ax:
        raise SimSetupError(f"轴 {attached} 没写带哪一侧动（厂商没公开，ADR-0140），部件跟着它没法画：按实机在机床文件里写上 carrier")
    return ax["carrier"]


def components(machine: dict) -> tuple[list[dict], list[str]]:
    out, notes = [], []
    for c in machine.get("components") or []:
        s = CL.shape(c, machine.get("_dir"))
        if s is None:
            notes.append(f"部件 {c.get('name', c['id'])} 的网格文件 {c.get('mesh')} 读不到，没查")
            continue
        out.append({"id": c["id"], "name": c.get("name", c["id"]), "attached": c["attached_to"],
                    "side": _side(machine, c["attached_to"]), "shape": s})
    return out, notes


_FP_DROP = ("center_cutting", "face_groove", "measured", "wear_tolerance_mm", "field_sources")
_FP_HOLDER_DROP = ("bar_material", "bar_stiffness_n_per_mm", "at_overhang_mm")


def _fp_tool(tool: dict) -> dict:
    """指纹只算仿真用到的刀具数据：ADR-0162 T4–T10 的属性（能否过中心、端面槽范围、实测、镗杆材料与刚度）不进仿真几何，不进指纹，
    给旧刀具库补这些字段时，已有程序的指纹不变"""
    t = {k: v for k, v in tool.items() if k not in _FP_DROP}
    h = t.get("holder")
    if h and any(k in h for k in _FP_HOLDER_DROP):
        t["holder"] = {k: v for k, v in h.items() if k not in _FP_HOLDER_DROP}
    return t


def tool_parts(tool: dict) -> tuple[list[dict], list[str]]:
    """沿刀轴、从刀尖量的外形：[{part: cutter | shank | holder, z0, z1, r}]；缺数据的部分不画，记一条说明"""
    notes, parts = [], []
    d = tool.get("diameter_mm")
    flute = tool.get("flute_length_mm")
    stick = tool.get("stickout_mm")
    if d is None:
        notes.append(f"刀具 {tool['id']} 没写直径，刀具外形没法查")
        return parts, notes
    cut_len = flute if flute is not None else stick
    if cut_len is None:
        notes.append(f"刀具 {tool['id']} 没写刃长和伸出长，刀杆碰撞没查")
        cut_len = 0.0
    parts.append({"part": "cutter", "z0": 0.0, "z1": float(cut_len), "r": d / 2})
    if stick is not None and flute is not None and stick > flute:
        sd = tool.get("shank_diameter_mm")
        if sd is None:
            notes.append(f"刀具 {tool['id']} 没写柄径，刀杆碰撞没查")
        else:
            parts.append({"part": "shank", "z0": float(flute), "z1": float(stick), "r": sd / 2})
    prof = (tool.get("holder") or {}).get("profile_mm")
    if not prof:
        notes.append(f"刀具 {tool['id']} 没写刀柄外形，刀柄碰撞没查")
    else:
        for (r0, z0), (r1, z1) in pairwise(prof):
            if z1 > z0 + 1e-9:
                parts.append({"part": "holder", "z0": float(z0), "z1": float(z1), "r": float(max(r0, r1))})
    return parts, notes


PART_CN = {"cutter": "刀具刃部", "shank": "刀杆", "holder": "刀柄"}


# ---------------- 主流程 ----------------

def _tool_specs(cfg: dict, parsed: dict) -> tuple[dict, list[dict]]:
    lib_path = cfg.get("tool_library")
    lib = TL.load(lib_path) if lib_path else TL.load()
    specs, checks = {}, []
    given = {int(k): v for k, v in (cfg.get("tools") or {}).items()}
    for t in sorted(set(parsed["tools"]) | {mv["tool"] for mv in parsed["moves"]}):
        if t == 0:
            continue
        g = given.get(t)
        if not g or "tool" not in g:
            checks.append({"line": None, "level": "unknown", "text": f"T{t} 没对应到刀具库里的刀具，刀具、刀柄碰撞没查"})
            continue
        try:
            tool = TL.get(lib, g["tool"])
        except TL.ToolError as exc:
            raise SimSetupError(str(exc)) from exc
        if g.get("length_mm") is None:
            checks.append({"line": None, "level": "unknown", "text": f"T{t}（{tool['id']}）没给刀长，整机位置没法算，碰撞没查"})
            continue
        parts, notes = tool_parts(tool)
        checks += [{"line": None, "level": "unknown", "text": f"T{t}：{n}"} for n in notes]
        specs[t] = {"tool": tool, "L": float(g["length_mm"]), "parts": parts}
    return specs, checks


def polar_c(x, y, c_prev=None):
    """极坐标插补：把工件上的点 (x, y) 转到 +X 一侧要的 C 角（度）；给了上一点的 C 就取离它最近的那一圈（连续化，书 23 章⑥：
    原来每点都取 (−180°, 180°]，过 ±180° 时相邻采样差 346.8°）"""
    c = -math.degrees(math.atan2(y, x))
    if c_prev is not None:
        c += 360.0 * round((float(c_prev) - c) / 360.0)
    return c


def tool_specs(machine: dict, cfg: dict, parsed: dict) -> tuple[dict, list[dict]]:
    """刀号 → {tool, L, parts}，以及查不了的说明（“未知”）"""
    try:
        if machine["kind"] == "mill_turn":       # 车铣：车削段的刀按车刀查，铣削段（动力刀）按铣刀查（ADR-0106 C2b）
            mill = {mv["tool"] for mv in parsed["moves"] if mv.get("mill")}
            part = lambda keep: {"tools": [t for t in parsed["tools"] if keep(t)],
                                 "moves": [mv for mv in parsed["moves"] if keep(mv["tool"])]}
            s1, c1 = _lathe_specs(cfg, part(lambda t: t not in mill), b_head=_b_head(machine))
            s2, c2 = _tool_specs(cfg, part(lambda t: t in mill))
            return {**s1, **s2}, c1 + c2
        return _lathe_specs(cfg, parsed) if machine["kind"] == "lathe" else _tool_specs(cfg, parsed)
    except TL.ToolError as exc:
        raise SimSetupError(str(exc)) from exc


def finish(res: dict, extra: list[dict]) -> dict:
    """把高度图那一步（heightmap_hook）查出的问题并进结果，重定结论"""
    keep = ("line", "level", "text")
    res["checks"] = res["checks"] + [{k: c[k] for k in keep} for c in extra]
    lv = {c["level"] for c in res["checks"]} - {"info"}            # 说明（info）不影响结论
    res["status"] = "error" if "error" in lv else "unknown" if lv else "pass"
    return res


def _samples(a, b, step):
    a, b = np.asarray(a, float), np.asarray(b, float)
    n = max(1, math.ceil(np.linalg.norm(b - a) / step))
    return [a + (b - a) * (i / n) for i in range(n + 1)]


def station_offsets(cfg: dict) -> list[tuple[int, np.ndarray]] | None:
    """多工位（ADR-0206）：station_offsets_mm = {"54": [x, y, z], "55": …} → [(54, 零点), …]；没写 → None"""
    raw = cfg.get("station_offsets_mm")
    if not raw:
        return None
    out = []
    for k, v in sorted(raw.items(), key=lambda kv: int(kv[0])):
        o = work_offset({"work_offset_mm": v})
        out.append((int(k), o))
    return out


def work_offset(cfg: dict) -> np.ndarray:
    """工件零点 work_offset_mm：只收 [x, y, z] 三个有限数；转角（绕 Z、X、Y）还不支持（要 ADR，第 37 章②）"""
    raw = cfg.get("work_offset_mm")
    if raw is None or (isinstance(raw, (list, tuple)) and len(raw) == 0):
        return np.zeros(3)
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        n = len(raw) if isinstance(raw, (list, tuple)) else type(raw).__name__
        raise SimSetupError(f"工件零点 work_offset_mm 只收 [x, y, z] 三个数（给的是 {n}）；"
                            "装夹转角还不支持：请把工件找正后重测零点，或在 CAM 里按转角重算刀路")
    try:
        off = np.asarray([float(v) for v in raw], float)
    except (TypeError, ValueError) as exc:
        raise SimSetupError(f"工件零点 work_offset_mm 要是三个数：{raw!r}") from exc
    if not np.all(np.isfinite(off)):
        raise SimSetupError(f"工件零点 work_offset_mm 要是有限数：{raw!r}")
    return off


# ---------------- 连续碰撞：两次检查之间物体最多挪多远（附录 F.26.3 第 1–3 条） ----------------
#
# 一段走刀上的姿态按机床各轴怎么走来算（不按两头的刀轴插值、再逆解）：
# - 刀尖跟随（RTCP，G43.4）：数控系统按回转轴角度线性插补、刀尖在工件坐标里走直线——这是常见做法，问渠CAM 的
#   rot_a / rot_b 也是这个约定；有的数控系统可选刀轴矢量插补，那样的机床要在机床文件里写明（要 ADR），仿真再跟着改。
#   回转轴给定时刀尖对直线轴是仿射的，直线轴由 kinematics._linear_solve 精确解出。
# - 其他（三轴、3+2、车床、非 RTCP 的五轴小段）：各轴指令值线性插补，姿态 = 正解。
# 两次检查之间：每一对物体的相对运动有速度上界 μ（mm / 单位参数 s），离得够远（距离下界 − 间隙 ≥ μ·Δs）就不用查，
# 这是保守推进（conservative advancement）。离得近时每步最多挪 max(间隙, 0.02) / 2：真碰（距离 0）不会漏，
# 离得比间隙的一半还近也不会漏。原来按 step_mm 的取样点照查（不比以前少查），超过上限报“未知”。

ROT_PIECE_DEG = 1.0          # 刀尖跟随的一段按回转轴每 1° 拆一小块（与非 RTCP 程序的拆法一致）
MAX_EVALS_PER_MOVE = 4000    # 一段走刀最多查这么多个姿态；超了报“未知”，不当通过


def _chain_of(machine: dict, attached: str) -> list[dict]:
    """部件跟着 attached 动时的运动链（底座往外）；base 为空，spindle 为整条刀具链"""
    if attached == "base":
        return []
    tool, work = K.chains(machine)
    if attached == "spindle":
        return tool
    side = tool if any(a["id"] == attached for a in tool) else work
    ids = [a["id"] for a in side]
    if attached not in ids:
        raise SimSetupError(f"部件跟着的轴 {attached!r} 机床里没有")
    return side[: ids.index(attached) + 1]


def _lever_bound(seq: list[dict], q0: dict, q1: dict, c, rho: float) -> float:
    """相对变换 Rel = N1·N2·…·Nr（seq 从外到里）下，零位坐标里球（球心 c、半径 rho）上的点在 s: 0 → 1、各轴指令值线性插补时
    速度的上界（mm / 单位 s）。回转轴 j 贡献 |Δθj|·|y_j − p_j|（y_j = N_{j+1}…N_r(x0)，p_j 过轴的点）；|y_j − p_j| 用三角不等式放大成
    |c − p_j| + rho + 里面各轴最多能把点挪多远（直线轴：指令值绝对值；回转轴：弦长 ≤ min(2, |θ|)·半径）。偏大，不会偏小。"""
    c = np.asarray(c, float)
    mu = extra = 0.0
    for ax in reversed(seq):
        a0, a1 = float(q0.get(ax["id"], 0.0)), float(q1.get(ax["id"], 0.0))
        if ax["type"] == "linear":
            sc = 0.5 if ax.get("diameter_mode") else 1.0
            mu += abs(a1 - a0) * sc
            extra += max(abs(a0), abs(a1)) * sc
        else:
            R = float(np.linalg.norm(c - np.asarray(ax["point_mm"], float))) + rho + extra
            mu += math.radians(abs(a1 - a0)) * R
            extra += min(2.0, math.radians(max(abs(a0), abs(a1)))) * R
    return mu


def _same_q(a: dict | None, b: dict) -> bool:
    if a is None:
        return False
    return all(abs(float(a.get(k, 0.0)) - float(b.get(k, 0.0))) <= 1e-9 for k in set(a) | set(b))


def _solve_rot(mach: dict, rot: dict, tip_w, L: float) -> dict:
    """回转轴角度给定（程序里写的）+ 刀尖点 → 各轴位置；直线轴达不到、超程都抛 KinematicsError"""
    q = K._linear_solve(mach, {k: float(v) for k, v in rot.items()}, tip_w, L, {})
    if q is None:
        raise K.KinematicsError("这个刀尖点和回转轴角度，机床的直线轴达不到")
    bad = K.in_limits(mach, q)
    if bad:
        exc = K.KinematicsError("有解但超程：" + "；".join(bad))
        exc.over = K.overtravel(mach, q)
        raise exc
    return q


def component_gaps(machine: dict) -> list[str]:
    """机床文件里缺哪类部件（附录 F.26.3 第 4 条；ADR-0161 E1）：缺了就是“没查”，报未知，不当“通过”。
    一个部件都没有：一条（P0 第 4 包，不依赖 role）。有部件：按部件类别 role 查——铣床、车铣中心要有主轴头（车铣中心的转塔也算）
    和工作台 / 转台（车铣中心的卡盘也算），车床要有转塔，少哪类报哪类、写明哪一侧没查；部件都没标 role 报“部件没分类别”，
    这时仍按部件跟着哪一侧动（attached_to → 刀具一侧 / 工件一侧 / 床身）分类查一遍；标了一部分的，没标的列出来，已标的按类别查"""
    from analysis.cam import dynamics as D

    raw = machine.get("components") or []
    if not raw:
        return ["机床文件没写部件（主轴头、工作台或转台、床身）：刀具、刀柄碰机床部件，主轴头碰工件、夹具、毛坯都没查"]
    roles = [D.component_role(machine, c) for c in raw]
    notes = []
    if not any(roles):
        notes.append("部件没分类别（机床文件的部件都没写类别 role）：判不了哪类缺了，主轴头、工作台或转台、转塔有没有查不了")
        sides = {_side(machine, c["attached_to"]) for c in raw}
        if "tool" not in sides:
            notes.append("机床文件没写刀具一侧的部件（主轴头、摆头）：主轴头碰工件、夹具、毛坯没查")
        if not sides - {"tool"}:
            notes.append("机床文件没写工件一侧和床身的部件（工作台、转台、床身）：刀具、刀柄碰机床部件没查")
        return notes
    have = {r for r in roles if r}
    loose = [c.get("id") for c, r in zip(raw, roles, strict=True) if not r]
    if loose:
        ids = ", ".join(str(i) for i in loose)
        notes.append(f"部件 {ids} 没分类别：已分类的部件里没有的类别，没分类的部件里可能有，判不了")
    kind = machine.get("kind")
    if kind == "mill_turn":
        if not have & {"spindle_head", "turret"}:
            notes.append("主轴头没查：机床文件没写刀具一侧的部件，也没有类别（role）为 spindle_head 或 turret 的部件：主轴头碰工件、夹具、毛坯没查")
        if not have & {"table", "rotary_table", "chuck"}:
            notes.append("工作台、转台没查：机床文件没有类别（role）为 table、rotary_table 或 chuck 的部件：刀具、刀柄碰机床部件没查")
    elif kind == "mill":
        if "spindle_head" not in have:
            notes.append("主轴头没查：机床文件没写刀具一侧的部件，也没有类别（role）为 spindle_head 的部件：主轴头碰工件、夹具、毛坯没查")
        if not have & {"table", "rotary_table"}:
            notes.append("工作台、转台没查：机床文件没有类别（role）为 table 或 rotary_table 的部件：刀具、刀柄碰机床部件没查")
    elif kind == "lathe" and "turret" not in have:
        notes.append("转塔没查：机床文件没写刀具一侧的部件，也没有类别（role）为 turret 的部件：刀架、刀具碰卡盘、工件没查")
    return notes


def _dogleg_pieces(machine: dict, q0: dict, q1: dict):
    """ADR-0161 A5：各轴按自己的快移速度同时起步、先到先停（命题 27.5.1）时的分段：[{q0, q1, g0, g1}]，g 是占总用时的比例。
    动的轴里有没写快移速度的 → None（走法没法定）；只有一段（各轴用时相同或只有一根轴动）→ 返回一段"""
    rate = {a["id"]: a.get("rapid") for a in machine["axes"]}
    keys = [k for k in q1 if abs(float(q1[k]) - float(q0.get(k, 0.0))) > 1e-9]
    if any(not rate.get(k) for k in keys):
        return None
    t = {k: abs(float(q1[k]) - float(q0.get(k, 0.0))) / float(rate[k]) for k in keys}
    cuts = sorted({round(v, 12) for v in t.values()})
    if not cuts:
        return [{"rtcp": False, "q0": q0, "q1": q1, "g0": 0.0, "g1": 1.0}]
    total = cuts[-1]

    def at(tk):
        out = dict(q0)
        for k in keys:
            d = float(q1[k]) - float(q0.get(k, 0.0))
            out[k] = float(q0.get(k, 0.0)) + (d if tk >= t[k] - 1e-12 else d * tk / t[k])
        return out
    pts = [(0.0, dict(q0))] + [(tk, at(tk)) for tk in cuts]
    pts[-1] = (total, dict(q1))
    return [{"rtcp": False, "q0": pts[i][1], "q1": pts[i + 1][1], "g0": pts[i][0] / total, "g1": pts[i + 1][0] / total}
            for i in range(len(pts) - 1)]


def run(machine: dict, parsed: dict, cfg: dict, stock: dict | None = None, gcode: str = "",
        trace: list | None = None, collisions: bool = True) -> dict:
    """整机仿真。快移方式（ADR-0161 A5，机床文件 motion.rapid_mode）：linear 各轴线性插补；dogleg 各轴各按自己的快移速度走、先到先停；
    没写 / unknown 且程序里有两种走法不同的快移：两种都仿一遍，两种都撞报错误，只有一种撞报“未知：可能撞，取决于快移方式”。
    其余见 _run"""
    from analysis.cam import dynamics as D

    mode = D.rapid_mode(machine)
    stats: dict = {}
    if mode == "dogleg":
        r = _run(machine, parsed, cfg, stock, gcode, trace, collisions, "dogleg", stats)
        r.pop("_keys", None)
        r.pop("_feedkeys", None)
        return r
    a = _run(machine, parsed, cfg, stock, gcode, trace, collisions, "linear", stats)
    if mode == "linear" or not collisions or not stats.get("ambiguous"):
        a.pop("_keys", None)
        a.pop("_feedkeys", None)
        return a
    # 各轴独立走法只改快移：第二遍只查快移段（ADR-0172）。切削段两遍一样，a 里在切削段撞过的，b 里也一定撞——算作两种走法都撞
    b = _run(machine, parsed, cfg, stock, gcode, None, True, "dogleg", {}, rapid_only=True)
    fa = a.pop("_feedkeys")
    b.pop("_feedkeys")
    ka = {k: c for k, c in a.pop("_keys") if k is not None}
    kb = {k: c for k, c in b.pop("_keys") if k is not None}
    kb.update({k: ka[k] for k in fa if k in ka and k not in kb})
    merged = []
    for c in a["checks"]:
        key = next((k for k, v in ka.items() if v is c), None)
        if key is not None and c["level"] == "error" and key not in kb:
            c = {**c, "level": "unknown",
                 "text": f"未知：可能撞，取决于快移方式——{c['text']}（直线插补走法撞，各轴独立走法不撞；机床文件没写快移方式）"}
        merged.append(c)
    have = {c["text"] for c in merged}
    for k, c in kb.items():
        if k not in ka and c["level"] == "error":
            merged.append({**c, "level": "unknown",
                           "text": f"未知：可能撞，取决于快移方式——{c['text']}（各轴独立走法撞，直线插补走法不撞；机床文件没写快移方式）"})
    for c in b["checks"]:
        if c["level"] != "error" and c["text"] not in have:
            merged.append(c)
            have.add(c["text"])
    a["checks"] = merged
    a["status"] = "error" if any(c["level"] == "error" for c in merged) else "unknown" if any(c["level"] != "info" for c in merged) else "pass"
    a["evals"] += b["evals"]
    return a


def _run(machine: dict, parsed: dict, cfg: dict, stock: dict | None = None, gcode: str = "",
         trace: list | None = None, collisions: bool = True, rapid: str = "linear", stats: dict | None = None,
         rapid_only: bool = False) -> dict:
    """见 _run_body；运动学在这一遍里缓存（ADR-0172）"""
    with K.cached():
        return _run_body(machine, parsed, cfg, stock, gcode, trace, collisions, rapid, stats, rapid_only)


def _run_body(machine: dict, parsed: dict, cfg: dict, stock: dict | None = None, gcode: str = "",
              trace: list | None = None, collisions: bool = True, rapid: str = "linear", stats: dict | None = None,
              rapid_only: bool = False) -> dict:
    """parsed 来自 sim.parse；stock 同 sim.simulate_mill 的毛坯，另可给 "height"（毛坯高度，没给就不查主轴头碰毛坯外形）。
    trace：给一个列表时，每个采样点记 (第几段, 段内比例 0–1, 各轴位置)，整机运动回放用（ADR-0152）；不改结论和指纹。
    采样点 = 每 step_mm（五轴另按转角）的那一组姿态，按机床各轴的走法算（与查碰撞同一个函数）；保守推进加密的姿态只查不记。
    collisions=False：只算采样点的姿态、不查碰撞（回放画面用，快），trace 与查碰撞时记的一样。
    rapid_only=True：只查快移段的碰撞（各轴独立走法那一遍，ADR-0172），其余段只算姿态接着往下走"""
    lathe = machine["kind"] in ("lathe", "mill_turn")
    off = off0 = work_offset(cfg)
    soffs = station_offsets(cfg)                       # 多工位（ADR-0206）：每段按它的工件坐标（G54–G59）取零点；夹具、毛坯每个工位一份
    soff_map = dict(soffs) if soffs else {}
    places = soffs or [(None, off0)]
    margin = float(cfg.get("clearance_mm", DEFAULT_CLEARANCE_MM))
    floor = max(margin, 0.02) / 2                      # 离得近时每步最多挪这么多（见上面的说明）
    step = float(cfg.get("step_mm", 5.0))
    from analysis.cam import dynamics as D

    tilt_rule = D.tilt_rule(machine)                  # ADR-0161 D1：倾斜面两组解挑哪组
    tilt_amb = None                                   # 倾斜面两组解都可行、机床文件又没写挑解规则时，仿真挑的那组（报未知用）
    comps, notes = components(machine)
    notes += component_gaps(machine)
    checks = [{"line": None, "level": "unknown", "text": n} for n in notes]
    if not machine.get("components") and machine.get("kind") == "mill" and not machine.get("example"):
        checks.append({"line": None, "level": "info",
                       "text": "这台机床的部件外形厂家没公开：整机画面没画、碰撞没查床身和转台，只查了刀具、刀柄与工件、夹具（ADR-0153）"})
    fixtures = []
    for fx in cfg.get("fixtures") or []:
        s = CL.shape(fx)
        if s is None:
            raise SimSetupError(f"夹具 {fx.get('id')} 要写 box_mm 或 cylinder_mm")
        for code, o in places:
            fixtures.append({"id": fx["id"] if code is None else f"{fx['id']}@G{code}",
                             "name": fx.get("name", fx["id"]) + ("" if code is None else f"（G{code}）"), "shape": s.moved(_translate(o))})
    specs, tchecks = tool_specs(machine, cfg, parsed)
    checks += tchecks
    stock_shape = None
    stock_shapes: list = []
    if stock and not lathe and stock.get("box") and stock.get("height"):
        x0, y0, x1, y1 = stock["box"]
        top = float(stock.get("top", 0.0))
        sb = CL.Box.from_minmax([x0, y0, top - float(stock["height"]), x1, y1, top])
        stock_shapes = [(code, sb.moved(_translate(o))) for code, o in places]
        stock_shape = stock_shapes[0][1]
    seen: dict = {}
    prefer, n, n_evals = {}, 0, 0                     # n：采样点数（回放 trace 的点数）；n_evals：查过的姿态数（含保守推进加密的）

    cur = {"feed": False}                         # 当前这一段是不是快移以外的段（ADR-0172：第二遍只查快移时用）
    feedkeys: set = set()

    def report(key, line, text):
        """同一对东西相碰只报一条（第一处的行号），后面的行数记在 lines 里"""
        if cur["feed"]:
            feedkeys.add(key)
        if key not in seen:
            seen[key] = {"line": line, "level": "error", "text": text, "lines": {line}, "_key": key}
            checks.append(seen[key])
        else:
            seen[key]["lines"].add(line)

    over_max: dict = {}                           # 各轴全程最多超出行程多少（M49 P1 包 G，书 27 章③：原来只报第一个越界采样点）

    def note_over(exc, line):
        for ax, e in (getattr(exc, "over", None) or {}).items():
            if e > over_max.get(ax, (0.0, None))[0]:
                over_max[ax] = (e, line)

    tool_ch, work_ch = K.chains(machine)
    tool_ids, work_ids = [a["id"] for a in tool_ch], [a["id"] for a in work_ch]
    work_rot = {a["id"] for a in work_ch if a["type"] == "rotary"}
    all_rot = {a["id"] for a in machine["axes"] if a["type"] == "rotary"}

    def body(shape, chain, side, name):
        ids = [a["id"] for a in chain]
        full = "tool" if side == "tool" and ids == tool_ids else "work" if side != "tool" and ids == work_ids else None
        c, rho = shape.bound()
        return {"shape": shape, "chain": chain, "key": tuple(ids), "full": full, "c": c, "rho": rho, "name": name}

    mbodies = [(c, body(c["shape"], _chain_of(machine, c["attached"]), c["side"], c["name"])) for c in comps]
    fbodies = [(f, body(f["shape"], work_ch, "workpiece", f["name"])) for f in fixtures]
    sbodies = [(code, body(s, work_ch, "workpiece", "毛坯" if code is None else f"毛坯（G{code}）")) for code, s in stock_shapes]
    base_comps = [(c, b) for c, b in mbodies if c["side"] == "base"]

    def pairs_for(mach_u, sp, tool_no, line):
        """这把刀要查的物体对：(A, B, 报错的键, 报错文字, 只在相对运动时查)"""
        d0 = np.asarray((mach_u.get("tool") or {}).get("direction", [0, 0, 1]), float)
        tip0 = np.asarray((mach_u.get("tool") or {}).get("gauge_point_mm", [0, 0, 0]), float) - sp["L"] * d0
        tch = K.chains(mach_u)[0]
        tb = [(pt, body(CL.Cylinder(tip0 + pt["z0"] * d0, tip0 + max(pt["z1"], pt["z0"] + 1e-6) * d0, pt["r"]), tch, "tool", pt["part"]))
              for pt in sp["parts"]]
        tb += [(bx, body(CL.Box.from_minmax(bx["box"]).moved(_translate(tip0)), tch, "tool", bx["part"])) for bx in sp.get("boxes", [])]
        out, kind = [], "夹具"
        # 1. 刀具各部分 ↔ 夹具、工件一侧和不动的机床部件
        for pt, A in tb:
            cn = PART_CN[pt["part"]]
            for f, B in fbodies:
                out.append((A, B, ("tf", pt["part"], f["id"]),
                            f"{cn}碰到{kind}“{f['name']}”（T{tool_no}，第 {line} 行，间隙 {margin:g} mm 内）", False))
            for c, B in mbodies:
                if c["side"] != "tool":
                    out.append((A, B, ("tc", pt["part"], c["id"]), f"{cn}碰到机床的{c['name']}（T{tool_no}，第 {line} 行）", False))
        # 2. 刀具一侧部件 ↔ 工件一侧部件、夹具、毛坯外形
        for c, A in mbodies:
            if c["side"] != "tool":
                continue
            for c2, B in mbodies:
                if c2["side"] != "tool":
                    out.append((A, B, ("cc", c["id"], c2["id"]), f"机床的{c['name']}碰到{c2['name']}（第 {line} 行）", False))
            for f, B in fbodies:
                out.append((A, B, ("cf", c["id"], f["id"]), f"机床的{c['name']}碰到{kind}“{f['name']}”（第 {line} 行）", False))
            for code, sbody in sbodies:
                out.append((A, sbody, ("cs", c["id"]) + ((code,) if code else ()), f"机床的{c['name']}碰到{sbody['name']}（第 {line} 行）", False))
        # 3. 工件一侧部件、夹具、毛坯 ↔ 床身（不动的）部件（附录 F.26.3 第 5 条）：只在工件一侧的轴动了的时候查
        for b, B in base_comps:
            for c, A in mbodies:
                if c["side"] == "workpiece":
                    out.append((A, B, ("wb", c["id"], b["id"]), f"机床的{c['name']}碰到{b['name']}（第 {line} 行，工件一侧的轴走动时）", True))
            for f, A in fbodies:
                out.append((A, B, ("fb", f["id"], b["id"]), f"夹具“{f['name']}”碰到机床的{b['name']}（第 {line} 行，工件一侧的轴走动时）", True))
            for code, sbody in sbodies:
                out.append((sbody, B, ("sb", b["id"]) + ((code,) if code else ()),
                            f"{sbody['name']}碰到机床的{b['name']}（第 {line} 行，工件一侧的轴走动时）", True))
        return out, tip0

    def shapes_at(q):
        cache: dict = {}

        def get(bd):
            T = cache.get(bd["key"])
            if T is None:
                T = np.eye(4)
                for a in bd["chain"]:
                    T = T @ K._motion(a, float(q.get(a["id"], 0.0)))
                cache[bd["key"]] = T
            return bd["shape"].moved(T)
        return get

    def mu_pair(A, B, pc, tip0):
        seq = list(reversed(B["chain"])) + A["chain"]           # A 在 B 的坐标里：inv(T_B)·T_A
        mu = _lever_bound(seq, pc["q0"], pc["q1"], A["c"], A["rho"])
        if pc["rtcp"]:                                          # RTCP 小块（≤ 1°）里直线轴不是严格线性，差的比例不超过转角（弧度），放大 2 倍兜住
            mu *= 1.0 + 2.0 * pc["omega"]
        if A["full"] == "tool" and B["full"] == "work":         # 刀具 ↔ 工件一侧：μ = |v刀尖| + ω·ℓ（命题 26.7.1），ℓ 从刀尖量
            ell = CL._norm(A["c"] - tip0) + A["rho"]          # 与 np.linalg.norm 逐位相同（ADR-0172）
            v = pc["v_tip"] if pc["rtcp"] else _lever_bound(seq, pc["q0"], pc["q1"], tip0, 0.0)
            mu = min(mu, v + pc["omega"] * ell)
        return mu

    budgets: dict = {}
    last = None                    # (刀号, 上一段末了的各轴位置)：连着走的段，“还能挪多远”接着用
    approach = millturn = False
    base_unchecked = False
    capped: list = []
    bhead = lathe and _b_head(machine)
    live_pre = _live_by_tool(machine, parsed)
    prev_end = None                               # 上一段末了：(工件坐标, 工件坐标系)，换工位时把起点换到新工位的坐标里
    n_mv = len(parsed["moves"])
    for mi, mv in enumerate(parsed["moves"]):
        _PG.tick(mi, n_mv)                        # 进度、中断（ADR-0235）
        w_prev, prev_end = prev_end, (mv.get("b"), mv.get("wcs") or 54)
        if soff_map:
            off = soff_map.get(mv.get("wcs") or 54, off0)
        if mv.get("home"):
            continue
        cur["feed"] = mv.get("t") != "rapid"
        if mv.get("approach"):                   # 倾斜后机床 Z 还在原点的那几段：位置由数控系统的倾斜面功能定，不按工件坐标逆解
            approach = "rtcp" if mv.get("rtcp") else (approach or "tilt")
            continue
        sp = specs.get(mv["tool"])
        if mv.get("mill"):                       # 车铣的铣削段（ADR-0106 C2b、ADR-0110）：按机床文件的动力刀朝向逆解 C 轴
            live = move_tool(machine, mv, live_pre, bhead)   # B 轴车铣中心（ADR-0106 C4a）：铣刀装在 B 轴主轴上，按运动链逆解 B、C
            if sp is None or (live is None and not bhead):
                millturn = True
                continue
            mach_u = {**machine, "tool": live} if live else machine
            pairs, _ = pairs_for(mach_u, sp, mv["tool"], mv["line"])
            # 极坐标 / 圆柱插补：数控系统怎么插补 X、C 由插补功能定，照旧只查取样点（各点逆解）
            pts = [(tip, w) for p0, p1, w in mv["pieces"] for tip in _samples(p0, p1, step)]
            if mv["mill"] == "cyl":              # 圆柱插补：数控系统插补 X、C，径向动力刀在每个取样点都沿半径（不靠 Y 补弦高，没有 Y 轴的下刀架也能逆解，ADR-0193）
                pts = [(tip, _radial(tip, w)) for tip, w in pts]
            coll = collisions and not rapid_only        # 这些都是切削段：只查快移的那一遍不查
            for jj, (tip, w) in enumerate(pts):
                n += 1
                n_evals += coll
                tip = tip + off
                pref = {**prefer}
                if mv["mill"] == "polar":        # 极坐标插补：转 C 把点转到 +X 一侧（Y 不动）；刀轴沿 C 轴是奇异点，C 取这个值
                    pref["C"] = polar_c(tip[0] - off[0], tip[1] - off[1], prefer.get("C"))
                try:
                    q = K.inverse(mach_u, tip, w, sp["L"], prefer=pref)
                except K.KinematicsError as exc:
                    report(("reach",), mv["line"], f"机床走不到：{exc}")
                    note_over(exc, mv["line"])
                    break
                prefer = q
                if trace is not None:
                    trace.append((mi, jj / max(len(pts) - 1, 1), dict(q)))
                if not coll:
                    continue
                get = shapes_at(q)
                for A, B, key, text, moving in pairs:
                    if not moving and CL.hit(get(A), get(B), margin):
                        report(key, mv["line"], text)
            budgets, last = {}, None
            continue
        if sp is None:
            continue
        live = live_pre.get(mv["tool"])
        lt = move_tool(machine, mv, live_pre, bhead)
        mach_u = {**machine, "tool": lt} if lt else machine   # 动力刀在插补前后的定位段：刀还是那把动力刀，朝向照旧
        w = _unit3(live["direction"]) if live else mv.get("axis")
        a_, b_ = np.asarray(mv["a"], float), np.asarray(mv["b"], float)
        if soff_map and w_prev is not None and w_prev[0] is not None and w_prev[1] != (mv.get("wcs") or 54):
            a_ = np.asarray(w_prev[0], float) + soff_map.get(w_prev[1], off0) - off    # 换工位的第一段：起点是上一个工位里停的地方（机床上同一点）
        k_old = max(1, math.ceil(np.linalg.norm(b_ - a_) / step))     # 原来的取样点（每 step_mm 一个）照查
        L = sp["L"]
        try:
            if mv.get("axis_b") is not None and not live:
                if mv.get("rot_a") is None:
                    checks.append({"line": mv["line"], "level": "unknown",
                                   "text": f"第 {mv['line']} 行五轴走刀没有回转轴角度，机床怎么走不知道，整机仿真没查"})
                    budgets, last = {}, None
                    continue
                from analysis.cam import fiveaxis as FA

                k_old = max(k_old, math.ceil(FA.angle_deg(mv["axis"], mv["axis_b"]) / 2.0))
                ra, rb = dict(mv["rot_a"]), dict(mv["rot_b"])
                for kk in set(ra) | set(rb):
                    ra.setdefault(kk, 0.0)
                    rb.setdefault(kk, 0.0)
                ta, tb = a_ + off, b_ + off
                drot = {kk: rb[kk] - ra[kk] for kk in ra}
                if mv.get("nonrtcp"):            # 非 RTCP：程序就是各轴位置，机床各轴线性插补（parse 已按回转轴每 1° 拆段）
                    pieces = [{"rtcp": False, "q0": _solve_rot(mach_u, ra, ta, L), "q1": _solve_rot(mach_u, rb, tb, L), "g0": 0.0, "g1": 1.0}]
                else:                            # RTCP：回转轴按角度线性插补、刀尖走直线
                    npc = max(1, math.ceil(max([abs(v) for v in drot.values()] + [0.0]) / ROT_PIECE_DEG - 1e-9))

                    def rtcp_q(g, ra=ra, drot=drot, ta=ta, tb=tb, mach_u=mach_u, L=L):
                        return _solve_rot(mach_u, {kk: ra[kk] + drot[kk] * g for kk in ra}, ta + (tb - ta) * g, L)
                    qs = [rtcp_q(i / npc) for i in range(npc + 1)]
                    om = sum(math.radians(abs(v)) for v in drot.values()) / npc
                    pieces = [{"rtcp": True, "q0": qs[i], "q1": qs[i + 1], "g0": i / npc, "g1": (i + 1) / npc,
                               "v_tip": float(np.linalg.norm(tb - ta)) / npc, "omega": om,
                               "at": (lambda s, i=i, npc=npc: rtcp_q((i + s) / npc))} for i in range(npc)]
            else:
                tips = [(np.array([p[0] / 2, 0.0, p[2]]) if lathe else p) + off for p in (a_, b_)]
                qe = []
                tilt_mv = not lathe and not live and mv.get("axis") is not None and abs(mv["axis"][2] - 1.0) > 1e-9
                if tilt_mv and tilt_rule is None and tilt_amb is None:
                    grp = K.feasible_groups(mach_u, tips[0], w, L, prefer)
                    if len(grp) > 1:
                        tilt_amb = K.inverse(mach_u, tips[0], w, L, prefer=prefer)
                for tip in tips:
                    pref = prefer
                    if lathe and any(a["id"] == "C" for a in machine["axes"]):
                        pref = {**prefer, "C": 0.0}          # 车削、定位段：程序里 Y = 0，C 停在哪不影响回转体的碰撞，按 C0 算
                        if mv.get("b_deg") is not None:      # B 轴车削（ADR-0106 C4a）：B 按程序里写的角度
                            pref["B"] = float(mv["b_deg"])
                    prefer = K.inverse(mach_u, tip, w, L, prefer=pref, rule=tilt_rule if tilt_mv else None)
                    qe.append(prefer)
                pieces = [{"rtcp": False, "q0": qe[0], "q1": qe[1], "g0": 0.0, "g1": 1.0}]
                if mv["t"] == "rapid" and not mv.get("home") and not live:
                    dl = _dogleg_pieces(machine, qe[0], qe[1])
                    if dl is not None and len(dl) > 1:
                        if stats is not None:
                            stats["ambiguous"] = stats.get("ambiguous", 0) + 1
                        if rapid == "dogleg":
                            pieces = dl
        except K.KinematicsError as exc:
            report(("reach",), mv["line"], f"机床走不到：{exc}")
            note_over(exc, mv["line"])
            if trace is not None and mv.get("axis_b") is None:   # 回放：走得到的前半段照记（逐个采样点逆解，到走不到为止）
                pref = dict(prefer)
                for j in range(k_old + 1):
                    p = a_ + (b_ - a_) * (j / k_old)
                    tip = (np.array([p[0] / 2, 0.0, p[2]]) if lathe else p) + off
                    try:
                        pref = K.inverse(mach_u, tip, w, L, prefer=pref, rule=tilt_rule if tilt_mv else None)
                    except K.KinematicsError:
                        break
                    n += 1
                    trace.append((mi, j / k_old, dict(pref)))
            budgets, last = {}, None
            continue
        for pc in pieces:
            if not pc["rtcp"]:
                q0, q1 = pc["q0"], pc["q1"]
                keys = set(q0) | set(q1)
                pc["omega"] = sum(math.radians(abs(float(q1.get(r, 0.0)) - float(q0.get(r, 0.0)))) for r in all_rot)
                pc["at"] = (lambda s, q0=q0, q1=q1, keys=keys:
                            {kk: float(q0.get(kk, 0.0)) + (float(q1.get(kk, 0.0)) - float(q0.get(kk, 0.0))) * s for kk in keys})
            if any(abs(float(pc["q1"].get(r, 0.0)) - float(pc["q0"].get(r, 0.0))) > 1e-9 for r in work_rot) and not base_comps:
                base_unchecked = True
        if rapid_only and collisions and mv["t"] != "rapid":    # 只查快移的那一遍（ADR-0172）：切削段只接着姿态往下走
            budgets, last = {}, None
            prefer = pieces[-1]["q1"]
            continue
        forced = [j / k_old for j in range(k_old + 1)]

        def grid(pc, forced=forced):
            """这一小块里的采样点：{块内参数 s: 整段比例 g}"""
            span = pc["g1"] - pc["g0"]
            return {min(1.0, max(0.0, (g - pc["g0"]) / span)): g for g in forced if pc["g0"] - 1e-12 <= g <= pc["g1"] + 1e-12}
        traced = -1.0                    # 这一段已记的最后一个采样点（整段比例）：相邻小块交界处的点只记一次
        if not collisions:               # 回放用：只算采样点的姿态（与查碰撞时同一个 at、同一组参数），不做保守推进
            try:
                for pc in pieces:
                    fqg = grid(pc)
                    for sv in sorted(fqg):
                        q = pc["at"](sv)
                        if fqg[sv] > traced + 1e-12:
                            traced = fqg[sv]
                            n += 1
                            if trace is not None:
                                trace.append((mi, traced, dict(q)))
            except K.KinematicsError as exc:
                report(("reach",), mv["line"], f"机床走不到：{exc}")
                note_over(exc, mv["line"])
                continue
            prefer = pieces[-1]["q1"]
            continue
        pairs, tip0 = pairs_for(mach_u, sp, mv["tool"], mv["line"])
        if last is None or last[0] != mv["tool"] or not _same_q(last[1], pieces[0]["q0"]):
            budgets = {}
        done = [False] * len(pairs)
        evals = 0
        try:
            for pc in pieces:
                mus = [mu_pair(A, B, pc, tip0) for A, B, *_ in pairs]
                left = [budgets.get(p[2], -1.0) for p in pairs]
                sref = [0.0] * len(pairs)
                fqg = grid(pc)
                fq = sorted(fqg)

                def nxt(i, mus=mus, left=left, sref=sref, done=done, pairs=pairs):
                    if done[i]:
                        return math.inf
                    if mus[i] <= 0:
                        return 0.0 if left[i] < 0 and not pairs[i][4] else math.inf
                    return 0.0 if left[i] < 0 else sref[i] + left[i] / mus[i]
                fi = 0
                while True:
                    cand = [nxt(i) for i in range(len(pairs))]
                    s_pair = min([c for c in cand if c <= 1.0 + 1e-12], default=math.inf)
                    s_f = fq[fi] if fi < len(fq) else math.inf
                    s = min(s_pair, s_f)
                    if s == math.inf:
                        break
                    s = min(max(s, 0.0), 1.0)
                    is_forced = s_f <= s + 1e-12
                    if is_forced:
                        s = s_f                  # 采样点上的姿态与只算姿态（collisions=False）时逐位相同
                    while fi < len(fq) and fq[fi] <= s + 1e-12:
                        fi += 1
                    q = pc["at"](s)
                    evals += 1
                    if is_forced and fqg[s_f] > traced + 1e-12:
                        traced = fqg[s_f]
                        n += 1
                        if trace is not None:
                            trace.append((mi, traced, dict(q)))
                    n_evals += 1
                    if evals > MAX_EVALS_PER_MOVE:
                        raise OverflowError
                    get = shapes_at(q)
                    for i, (A, B, key, text, moving) in enumerate(pairs):
                        if done[i]:
                            continue
                        if not (cand[i] <= s + 1e-12 or (is_forced and not (moving and mus[i] <= 0))):
                            continue
                        sa, sb = get(A), get(B)
                        lb = CL.lower_distance(sa, sb, margin + mus[i] * (1.0 - s))
                        if lb < margin:
                            if CL.hit(sa, sb, margin):
                                report(key, mv["line"], text)
                                done[i] = True
                                continue
                            lb = margin
                        left[i], sref[i] = max(lb - margin, floor), s
                for i, p in enumerate(pairs):
                    if done[i] or left[i] < 0:
                        budgets[p[2]] = -1.0
                    else:
                        rest = left[i] - mus[i] * (1.0 - sref[i])
                        budgets[p[2]] = rest if rest >= 0 else -1.0
        except K.KinematicsError as exc:
            report(("reach",), mv["line"], f"机床走不到：{exc}")
            note_over(exc, mv["line"])
            budgets, last = {}, None
            continue
        except OverflowError:
            capped.append(mv["line"])
            budgets, last = {}, None
            continue
        for i, p in enumerate(pairs):
            if done[i]:
                budgets[p[2]] = -1.0
        last = (mv["tool"], pieces[-1]["q1"])
        prefer = pieces[-1]["q1"]
    if capped:
        checks.append({"line": capped[0], "level": "unknown",
                       "text": f"第 {capped[0]} 行等 {len(capped)} 段走刀：要查的姿态超过 {MAX_EVALS_PER_MOVE} 个（离机床部件、夹具太近或转得太多），"
                               "整机碰撞没查完"})
    if base_unchecked and machine.get("components") and (fixtures or stock_shape is not None or any(c["side"] == "workpiece" for c in comps)):
        checks.append({"line": None, "level": "unknown",
                       "text": "工件一侧的回转轴转了，机床文件没写床身（不动的）部件：摇篮、转台、夹具、毛坯转起来碰床身没查"})
    if millturn:
        checks.append({"line": None, "level": "unknown",
                       "text": "车铣的铣削段：作业没给这把动力刀的刀具外形，或机床文件没写动力刀朝向，这些段的整机碰撞和超程没查（书 23 章④）"})
    if tilt_amb is not None:
        rot = [a["id"] for a in machine["axes"] if a["type"] == "rotary"]
        grp = ", ".join(f"{r} = {tilt_amb.get(r, 0.0):g}°" for r in rot)
        checks.append({"line": None, "level": "unknown",
                       "text": f"未知：倾斜面回转轴取哪组由数控系统参数定，仿真按 {grp} 这组，首件确认"
                               "（机床文件没写 tilt_solution，另一组解在行程内也可行）"})
    if approach == "tilt":
        checks.append({"line": None, "level": "unknown",
                       "text": "倾斜面：转回转轴后到第一次下刀那几段，刀具在机床 Z 原点，实际走法由数控系统的倾斜面功能定，整机仿真没查；首件单段确认"})
    elif approach == "rtcp":
        checks.append({"line": None, "level": "unknown",
                       "text": "五轴联动：开刀尖跟随后从机床 Z 原点到第一个刀位那一段，实际走法由数控系统定，整机仿真没查；首件单段确认"})
    if over_max and ("reach",) in seen:            # 全程各轴最多超出多少（不是第一个越界采样点的量）
        rot_ids = {a["id"] for a in machine["axes"] if a["type"] == "rotary"}
        for ax, (e, ln) in sorted(over_max.items()):
            seen[("reach",)]["text"] += (f"；{ax} 轴全程最多超程 {e:.3f}°（第 {ln} 行）" if ax in rot_ids
                                         else f"；{ax} 轴全程最多超程 {e:.3f} mm（第 {ln} 行）")
    keys = []
    for c in checks:
        keys.append((c.pop("_key", None), c))
        lines = c.pop("lines", None)
        if lines and len(lines) > 1:
            c["text"] += f"；同样的问题共 {len(lines)} 行"
    status = "error" if any(c["level"] == "error" for c in checks) else "unknown" if any(c["level"] != "info" for c in checks) else "pass"
    tool_fp = {str(k): {"tool": _fp_tool(v["tool"]), "L": v["L"]} for k, v in specs.items()}
    from analysis.cam import fixture as _FX
    return {"status": status, "checks": checks, "samples": n, "evals": n_evals, "calibration": _FX.calibration_info(machine),
            "tool_d": {t: v["tool"].get("diameter_mm") for t, v in specs.items()},
            "tool_lib": {t: {"tool": v["tool"], "holder": v.get("holder"), "stickout_mm": v.get("stickout_mm")} for t, v in specs.items()},
            "fingerprint": fingerprint(machine, gcode, cfg, stock, tool_fp), "_keys": keys, "_feedkeys": feedkeys}


def _radial(tip, w) -> tuple:
    r = math.hypot(float(tip[0]), float(tip[1]))
    return (float(tip[0]) / r, float(tip[1]) / r, 0.0) if r > 1e-9 else tuple(w)


def _unit3(v) -> tuple:
    v = np.asarray(v, float)
    return tuple(v / np.linalg.norm(v))


def _live_by_tool(machine: dict, parsed: dict) -> dict:
    """车铣：每把动力刀第一次插补用的朝向（轴向 / 径向），插补前的定位段也按这个朝向算"""
    lt = machine.get("live_tools") or ({"axial": {"direction": [0, 0, 1]}, "radial": {"direction": [1, 0, 0]}} if _b_head(machine) else {})
    out: dict = {}
    for mv in parsed["moves"]:
        if mv.get("mill") and mv["tool"] not in out:
            o = lt.get("axial" if mv["mill"] == "polar" else "radial")
            if o is not None:
                out[mv["tool"]] = o
    return out


def move_tool(machine: dict, mv: dict, live_pre: dict, bhead: bool) -> dict | None:
    """这一段刀具的朝向与刀长基准（换掉机床文件的 tool）：车铣的铣削段按 live_tools（极坐标插补轴向、圆柱插补径向），
    动力刀在插补前后的定位段照这把动力刀；B 轴车铣中心的刀装在 B 轴主轴上，用机床文件的 tool（返回 None）。
    整机仿真和整机运动回放（ADR-0152）共用这一段"""
    if bhead:
        return None
    if mv.get("mill"):
        return (machine.get("live_tools") or {}).get("axial" if mv["mill"] == "polar" else "radial")
    return live_pre.get(mv["tool"]) or None


def _translate(v) -> np.ndarray:
    T = np.eye(4)
    T[:3, 3] = v
    return T


def _b_head(machine: dict) -> bool:
    from analysis.cam import machine_model as _MM

    return _MM.b_axis(machine) is not None


def _lathe_specs(cfg: dict, parsed: dict, b_head: bool = False) -> tuple[dict, list[dict]]:
    """车刀：刀尖圆弧（刀片 nose_radius）；刀杆按 ISO 5608 代号与刀尖偏距 f 生成长方体（holders.py，ADR-0107），
    没有代号或没有 f 的报“未知”。b_head：车刀装在 B 轴主轴上（ADR-0106 C4a），刀尖离主轴端面 length_mm（转塔刀架的刀按 0）"""
    lib_path = cfg.get("tool_library")
    lib = TL.load(lib_path) if lib_path else TL.load()
    specs, checks = {}, []
    given = {int(k): v for k, v in (cfg.get("tools") or {}).items()}
    for t in sorted({mv["tool"] for mv in parsed["moves"]} - {0}):
        g = given.get(t)
        if not g or "tool" not in g:
            checks.append({"line": None, "level": "unknown", "text": f"T{t} 没对应到刀具库里的刀具，碰撞没查"})
            continue
        tool = TL.get(lib, g["tool"])
        r = float((tool.get("insert") or {}).get("nose_radius_mm", 0.0))
        specs[t] = {"tool": tool, "L": float(g.get("length_mm") or 0.0) if b_head else 0.0,
                    "parts": [{"part": "cutter", "z0": 0.0, "z1": 0.0, "r": max(r, 1e-3)}], "boxes": [],
                    "holder": g.get("holder"), "stickout_mm": g.get("stickout_mm")}     # 镗杆检查用（ADR-0162 T6–T8）
        holder = g.get("holder") or tool.get("holder") or {}   # 起草时配的刀杆（ADR-0112）优先
        if not holder.get("iso5608") and not holder.get("iso6261") and not holder.get("vendor_code"):
            checks.append({"line": None, "level": "unknown", "text": f"T{t}（{tool['id']}）：刀具库里没写刀杆代号（ISO 5608），只查了刀尖"})
            continue
        try:
            bx, notes = HD.boxes(holder)
        except HD.HolderError as exc:
            checks.append({"line": None, "level": "unknown", "text": f"T{t}（{tool['id']}）：{exc}，只查了刀尖"})
            continue
        specs[t]["boxes"] = [{"part": "shank", "box": b} for b in bx]
        checks += [{"line": None, "level": "unknown", "text": f"T{t}（{tool['id']}）：{n}"} for n in notes]
    return specs, checks


def heightmap_hook(specs: dict, checks: list, clearance_mm: float = DEFAULT_CLEARANCE_MM, tol: float = SHANK_TOL_MM):
    """给 sim.simulate_mill 的 on_move：每段走刀切削之前，查刀杆、刀柄底面是否低于圆盘范围内剩下的材料。
    刀柄按安全间隙 clearance_mm（与夹具、机床部件同一个数，附录 F.26.3 第 6 条）：剩料离刀柄底面不到这个数就报；
    刀杆是刀具本身，按 tol（缺省 0.05 mm）只报真压进去的"""
    seen: dict = {}

    def hook(mv, H, xs, ys):
        sp = specs.get(mv["tool"])
        if sp is None:
            return
        for pt in sp["parts"]:
            if pt["part"] == "cutter":
                continue
            r = pt["r"]
            gap = clearance_mm if pt["part"] == "holder" else -tol      # 剩料比底面高出 −gap 以上就报
            for x, y, z in _samples(mv["a"], mv["b"], max(abs(xs[1] - xs[0]) * 2, 0.5)):
                ix = (xs >= x - r) & (xs <= x + r)
                iy = (ys >= y - r) & (ys <= y + r)
                if not ix.any() or not iy.any():
                    continue
                sub = H[np.ix_(ix, iy)]
                msk = ((xs[ix][:, None] - x) ** 2 + (ys[iy][None, :] - y) ** 2) <= r * r
                top = sub[msk].max() if msk.any() else -1e6
                if top > z + pt["z0"] - gap:
                    key = (mv["tool"], pt["part"])
                    dz = top - z - pt["z0"]
                    if key not in seen:
                        seen[key] = {"line": mv["line"], "level": "error", "n": 1, "dz": dz, "part": pt["part"], "tool": mv["tool"]}
                        checks.append(seen[key])
                    elif seen[key]["last"] != mv["line"]:
                        seen[key]["n"] += 1
                    seen[key]["last"] = mv["line"]
                    seen[key]["dz"] = max(seen[key]["dz"], dz)
                    nm, d, ln0, nn = PART_CN[pt["part"]], seen[key]["dz"], seen[key]["line"], seen[key]["n"]
                    if d > 0:
                        seen[key]["text"] = (f"{nm}碰到工件：剩下的材料比{nm}底面最多高 {d:.2f} mm"
                                             f"（T{mv['tool']}，第 {ln0} 行起，共 {nn} 行）——加长伸出或换刀")
                    else:
                        seen[key]["text"] = (f"{nm}碰到工件：{nm}底面离剩下的材料最近只有 {-d:.2f} mm，不到安全间隙 {clearance_mm:g} mm"
                                             f"（T{mv['tool']}，第 {ln0} 行起，共 {nn} 行）——加长伸出或换刀")
                    break

    return hook
