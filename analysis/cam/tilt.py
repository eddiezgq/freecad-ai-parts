"""倾斜工作平面（3+2 定位，ADR-0104 C2、ADR-0106 C2a）：工作平面 ↔ 旋转矩阵 ↔ 各数控系统的角度写法。

工作平面 frame = {"origin": [x, y, z], "x": [..], "z": [..]}（工件坐标；z = 平面法向 = 刀轴方向，指向刀具一侧；x 与 z 垂直）。
旋转矩阵 R 的三列是平面的 X、Y、Z 轴在工件坐标里的方向：工件坐标 = origin + R · 平面坐标。

角度写法（都是“从工件坐标转到平面坐标”的同一个 R，只是分解方法不同）：
- FANUC G68.2 的欧拉角 I J K：先绕 Z 转 I，再绕新的 X 转 J，再绕新的 Z 转 K（Z-X-Z 内旋）：R = Rz(I)·Rx(J)·Rz(K)。
- 海德汉 PLANE SPATIAL SPA SPB SPC：依次绕机床固定的 A（X）、B（Y）、C（Z）转（外旋）：R = Rz(SPC)·Ry(SPB)·Rx(SPA)。
- 西门子 CYCLE800 逐轴旋转（顺序 X、Y、Z，每次绕已转过的新轴，内旋）：R = Rx(A)·Ry(B)·Rz(C)。
角度单位度；分解在奇异处（第二个角 0 或 180°）取第三个角为 0。
"""

from __future__ import annotations

import math

import numpy as np

EPS = 1e-12


class TiltError(ValueError):
    pass


def _rx(a):
    c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def _ry(a):
    c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def _rz(a):
    c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def matrix(frame: dict) -> np.ndarray:
    """frame → R（列：平面 X、Y、Z）。x 不严格垂直于 z 时投影到平面上；x 与 z 平行报错"""
    z = np.asarray(frame["z"], float)
    nz = np.linalg.norm(z)
    if nz < EPS:
        raise TiltError("工作平面的法向是零向量")
    z = z / nz
    x = np.asarray(frame.get("x") or _default_x(z), float)
    x = x - z * float(x @ z)
    nx = np.linalg.norm(x)
    if nx < 1e-9:
        raise TiltError("工作平面的 X 方向与法向平行")
    x = x / nx
    return np.column_stack([x, np.cross(z, x), z])


def _default_x(z):
    """没给 X 方向：取工件 X 在平面上的投影；法向就是 ±X 时取工件 Y"""
    ex = np.array([1.0, 0.0, 0.0])
    return ex if abs(float(ex @ z)) < 1 - 1e-9 else np.array([0.0, 1.0, 0.0])


def frame_from(R, origin=(0.0, 0.0, 0.0)) -> dict:
    R = np.asarray(R, float)
    return {"origin": [float(v) for v in origin], "x": [float(v) for v in R[:, 0]], "z": [float(v) for v in R[:, 2]]}


def to_work(frame: dict, p) -> np.ndarray:
    """平面坐标 → 工件坐标"""
    return np.asarray(frame["origin"], float) + matrix(frame) @ np.asarray(p, float)


def to_plane(frame: dict, p) -> np.ndarray:
    """工件坐标 → 平面坐标"""
    return matrix(frame).T @ (np.asarray(p, float) - np.asarray(frame["origin"], float))


def _clean(a):
    a = math.degrees(a)
    a = (a + 180.0) % 360.0 - 180.0
    return 0.0 if abs(a) < 1e-10 else (180.0 if abs(a + 180.0) < 1e-10 else a)


# ---------------------------------------------------------------- FANUC G68.2：Z-X-Z 欧拉角
def euler_zxz(R) -> tuple[float, float, float]:
    R = np.asarray(R, float)
    j = math.atan2(math.hypot(R[0, 2], R[1, 2]), R[2, 2])     # atan2：J 很小时不丢精度（书 17 章⑤，arccos 在 J = 1e-6° 时往返差 1e-8）
    if math.sin(j) > 1e-9:
        i = math.atan2(R[0, 2], -R[1, 2])
        k = math.atan2(R[2, 0], R[2, 1])
    else:                                          # J = 0 或 180°：I、K 合成一个角，K 取 0
        k = 0.0
        i = math.atan2(R[1, 0], R[0, 0])           # J = 0：R = Rz(I+K)；J = 180°：R = Rz(I−K)·Rx(180°)，K = 0 时第一列都是 Rz(I)
    return _clean(i), _clean(j), _clean(k)


def from_zxz(i, j, k) -> np.ndarray:
    return _rz(i) @ _rx(j) @ _rz(k)


# ---------------------------------------------------------------- 海德汉 PLANE SPATIAL：外旋 A、B、C
def spatial_abc(R) -> tuple[float, float, float]:
    """R = Rz(C)·Ry(B)·Rx(A) → (A, B, C)"""
    R = np.asarray(R, float)
    b = math.asin(max(-1.0, min(1.0, -R[2, 0])))
    if math.cos(b) > 1e-9:
        a = math.atan2(R[2, 1], R[2, 2])
        c = math.atan2(R[1, 0], R[0, 0])
    else:
        c = 0.0
        a = math.atan2(-R[1, 2], R[1, 1])
    return _clean(a), _clean(b), _clean(c)


def from_spatial(a, b, c) -> np.ndarray:
    return _rz(c) @ _ry(b) @ _rx(a)


# ---------------------------------------------------------------- 西门子 CYCLE800 逐轴 X-Y-Z（内旋）
def axis_xyz(R) -> tuple[float, float, float]:
    """R = Rx(A)·Ry(B)·Rz(C) → (A, B, C)"""
    R = np.asarray(R, float)
    b = math.asin(max(-1.0, min(1.0, R[0, 2])))
    if math.cos(b) > 1e-9:
        a = math.atan2(-R[1, 2], R[2, 2])
        c = math.atan2(-R[0, 1], R[0, 0])
    else:
        c = 0.0
        a = math.atan2(R[2, 1], R[1, 1])
    return _clean(a), _clean(b), _clean(c)


def from_axis_xyz(a, b, c) -> np.ndarray:
    return _rx(a) @ _ry(b) @ _rz(c)


# ---------------------------------------------------------------- 装夹方向建议（ADR-0188，书 17 章③）
_UPS = {"+Z": np.eye(3), "-Z": _rx(180.0), "+X": _ry(-90.0), "-X": _ry(90.0), "+Y": _rx(90.0), "-Y": _rx(-90.0)}   # 六个面朝上（键只是名字，朝向按矩阵算）


def orientations(machine_model: dict, normals, top: int = 3) -> list[dict]:
    """3+2 装夹方向建议：零件按 24 种朝向（哪个面朝上 × 绕 Z 转 0 / 90 / 180 / 270°）放上工作台，
    每种朝向下把各加工方向（倾斜面法向，工件坐标）换到工作台上，按机床运动链逐个解回转轴（行程内、离 0 最近的解）。
    排序：够不着的方向数最少 → 摆轴（非 C 的回转轴）最大转角最小 → 摆角合计最小。返回前 top 种：
    {"up"：零件哪个方向朝上, "turn_deg"：再绕 Z 转多少, "rotation"：零件 → 工作台的 3×3, "unreachable", "tilt_max_deg", "tilt_sum_deg", "angles"}。
    只看回转轴够不够得着、转多少；直线轴行程、夹具碰撞没查（出程序时整机仿真查）"""
    from analysis.cam import kinematics as K

    rots = [a for a in machine_model["axes"] if a["type"] == "rotary"]
    if not rots:
        raise TiltError("机床没有回转轴，装夹方向建议只给 3+2 机床")
    tilt_ids = [a["id"] for a in rots if abs(abs(float(np.asarray(a["direction"], float)[2])) - 1.0) > 1e-9] or [rots[0]["id"]]
    N = [np.asarray(n, float) / np.linalg.norm(n) for n in normals]
    out = []
    for U in _UPS.values():
        for turn in (0.0, 90.0, 180.0, 270.0):
            Q = _rz(turn) @ U.T
            angles, miss = [], 0
            for n in N:
                w = Q @ n
                try:
                    cs = [c for c in K._rotary_solutions(machine_model, w, {}) if not K.in_limits({"axes": rots}, c)]
                except K.KinematicsError:
                    cs = []
                if not cs:
                    miss += 1
                    angles.append(None)
                    continue
                q = min(cs, key=lambda c: sum(abs(v) for v in c.values()))
                angles.append({k: round(float(v), 6) for k, v in q.items()})
            tl = [max(abs(a[t]) for t in tilt_ids if t in a) for a in angles if a]
            col = Q[2]                                   # 零件哪个方向转到了 +Z：Q 的第 3 行
            k = int(np.argmax(np.abs(col)))
            up = ("+" if col[k] > 0 else "-") + "XYZ"[k]
            out.append({"up": up, "turn_deg": turn, "rotation": [[round(float(v), 12) for v in row] for row in Q],
                        "unreachable": miss, "tilt_max_deg": round(max(tl, default=0.0), 6), "tilt_sum_deg": round(sum(tl), 6),
                        "angles": angles})
    out.sort(key=lambda o: (o["unreachable"], o["tilt_max_deg"], o["tilt_sum_deg"]))
    return out[:top]


# ---------------------------------------------------------------- 任意方向的孔（ADR-0207，对标清单 C2、A10）
DIR_TOL = 1e-4      # 两个孔方向（单位向量）分量差都不超过它算同一方向


def _key(d) -> tuple[float, float, float]:
    d = np.asarray(d, float)
    d = d / np.linalg.norm(d)
    return tuple(0.0 if abs(v) < DIR_TOL else round(float(v), 4) for v in d)


def key_text(d) -> str:
    """方向的文字键（孔表 mouth、mouth_tilt_deg 按它存），如 0.5,0,0.866"""
    return ",".join(f"{v:g}" for v in _key(d))


def reach(machine_model: dict, z) -> dict | None:
    """刀轴方向 z（工件坐标）能不能由机床回转轴转到：行程内、离 0 最近的一组角度；够不着为 None。
    没有回转轴的机床只能 +Z（返回 {}）"""
    from analysis.cam import kinematics as K

    w = np.asarray(z, float) / np.linalg.norm(z)
    rots = [a for a in machine_model["axes"] if a["type"] == "rotary"]
    if not rots:
        return {} if w[2] > 1 - 1e-9 else None
    try:
        cs = [c for c in K._rotary_solutions(machine_model, w, {}) if not K.in_limits({"axes": rots}, c)]
    except K.KinematicsError:
        return None
    if not cs:
        return None
    return {k: round(float(v), 6) for k, v in min(cs, key=lambda c: sum(abs(v) for v in c.values())).items()}


def hole_groups(holes, reachable=None) -> list[dict]:
    """孔按进刀方向归组（每组一个倾斜面装夹）。holes 每个带 "open"：开口方向的列表（单位向量，工件坐标，指向孔外）。
    - 只一端开口的孔（盲孔）：方向就是开口方向；
    - 两端开口的（通孔）：先看能不能并进已有的方向（盲孔定下的，或前面通孔定下的）；都不能时取机床够得着的那一端
      （reachable(z) 为真；不给就都算够得着；已有的方向够不着时也先换到够得着的一端），两端都够得着取 z 分量大的（刀轴更接近竖直、摆角小），再取分量为正的。
    两端都不开口的孔不归组（另报）。→ [{"z": 方向, "holes": [...]}]，按孔数多到少、再按方向排"""
    ok = reachable or (lambda _z: True)
    groups: dict = {}
    for h in holes:
        if len(h["open"]) == 1:
            groups.setdefault(_key(h["open"][0]), []).append(h)
    for h in holes:
        if len(h["open"]) != 2:
            continue
        ks = [_key(d) for d in h["open"]]
        k = next((k for k in ks if k in groups and ok(k)), None)
        if k is None:
            cand = [k for k in ks if ok(k)] or [k for k in ks if k in groups] or ks
            k = max(cand, key=lambda k: (k[2], k[0], k[1]))
        groups.setdefault(k, []).append(h)
    return [{"z": list(k), "holes": v} for k, v in sorted(groups.items(), key=lambda kv: (-len(kv[1]), [-x for x in kv[0]]))]
