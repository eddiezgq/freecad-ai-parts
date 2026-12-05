"""机床运动学（ADR-0104 C1 / C2；机床模型见 ADR-0105）。

约定（ADR-0105）：
- 轴按 carrier 分两条链：带刀具一侧、带工件一侧；每条链按“从机床底座往外”的顺序。
- 轴的 `direction`、`point_mm` 都是所有轴零位时、在机床坐标里的值；`direction` 是正向指令时被带动部件的实际运动方向。
- 于是每条链的位姿 = 各轴运动依次相乘（指数积公式）：G = M(q1)·M(q2)·…，直线轴是平移 q·d，回转轴是绕过 point、方向 d 的
  右手转 q 度。车床直径编程的 X 轴，位移 = 指令值 / 2。
- 工件坐标 = 所有轴零位时的机床坐标（随工件一侧的轴一起动）。工件零点偏置（G54 等）由调用方另加。
- 刀具：零位时刀轴方向 `tool.direction`（刀尖指向主轴）、主轴端面基准点 `tool.gauge_point_mm`；刀长 L 时刀尖 = 基准点 − L·方向。
  车床没有 `tool` 时，刀尖取机床原点（刀补由调用方处理）。

正解：`forward(machine, q, tool_length)` → 工件坐标里的刀尖点和刀轴方向。
逆解：`inverse(machine, tip, axis, tool_length, prefer=…)` → 各轴位置。回转轴（0–2 个）先按刀轴方向解（两个回转轴最多两组解，
按行程和离 `prefer` 最近选），直线轴再按刀尖点解（刀尖对直线轴是仿射的，按列求解）。刀轴方向正好落在回转轴上（奇异点）时，
那根轴取 `prefer` 里的值（没有就取 0），保持连续。
"""

from __future__ import annotations

import math
from contextlib import contextmanager
from itertools import product

import numpy as np

from analysis.cam import fixture as _FX

EPS = 1e-12


class KinematicsError(ValueError):
    pass


def _unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v)
    if n < EPS:
        raise KinematicsError("方向向量长度为 0")
    return v / n


def rot(axis, deg: float) -> np.ndarray:
    """绕单位向量 axis 右手转 deg 度的 3×3 旋转矩阵（罗德里格斯公式）"""
    k = _unit(axis)
    t = math.radians(deg)
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(t) * K + (1 - math.cos(t)) * (K @ K)


_DIR: dict = {}


def _axis_dir(v) -> np.ndarray:
    """轴方向的单位向量：同一个方向只算一次（ADR-0175，结果与 _unit 相同；返回只读数组）"""
    try:
        key = tuple(float(x) for x in v)
    except TypeError:
        return _unit(v)
    d = _DIR.get(key)
    if d is None:
        d = _unit(v)
        d.setflags(write=False)
        if len(_DIR) > 1024:
            _DIR.clear()
        _DIR[key] = d
    return d


def _motion(ax: dict, q: float) -> np.ndarray:
    """一个轴走到指令值 q 时的 4×4 齐次变换（机床坐标、零位定义）"""
    T = np.eye(4)
    d = _axis_dir(ax["direction"])
    if ax["type"] == "linear":
        T[:3, 3] = d * (q / 2.0 if ax.get("diameter_mode") else q)
    else:
        R = rot(d, q + float(ax.get("zero_offset_deg") or 0.0))      # ADR-0161 C1：实际转角 = 指令 + 零点修正（chains 只在实测标定时留着它）
        p = np.asarray(ax["point_mm"], dtype=float)
        T[:3, :3] = R
        T[:3, 3] = p - R @ p
    return T


def chains(machine: dict) -> tuple[list[dict], list[dict]]:
    """(刀具一侧, 工件一侧)，各按底座往外的顺序（即文件里的顺序）。没写 carrier 的直线轴（只有直线轴的机床，ADR-0140）direction 是刀具相对工件的方向，
    按刀具一侧算结果与真实结构相同"""
    axes = machine["axes"]
    if any("zero_offset_deg" in a for a in axes):         # C1：只有 calibration.kind = measured（且有出处）时修正才生效，否则按名义值
        off = _FX.zero_offsets(machine)
        axes = [{**a, "zero_offset_deg": off[a["id"]]} if a["id"] in off else {k: v for k, v in a.items() if k != "zero_offset_deg"}
                for a in axes]
    return [a for a in axes if a.get("carrier", "tool") == "tool"], [a for a in axes if a.get("carrier") == "workpiece"]   # 没写 carrier 的直线轴按刀具一侧（ADR-0140）


def axis_ids(machine: dict) -> list[str]:
    return [a["id"] for a in machine["axes"]]


def _chain(axes: list[dict], q: dict) -> np.ndarray:
    T = np.eye(4)
    for a in axes:
        T = T @ _motion(a, float(q.get(a["id"], 0.0)))
    return T


def _tool0(machine: dict, tool_length: float) -> tuple[np.ndarray, np.ndarray]:
    t = machine.get("tool")
    if not t:
        return np.zeros(3), np.array([0.0, 0.0, 1.0])
    d = _unit(t["direction"])
    return np.asarray(t["gauge_point_mm"], dtype=float) - tool_length * d, d


def relative(machine: dict, q: dict) -> np.ndarray:
    """刀具一侧相对工件一侧的 4×4 变换：工件坐标 = relative · 零位刀具坐标"""
    tool, work = chains(machine)
    return np.linalg.inv(_chain(work, q)) @ _chain(tool, q)


def forward(machine: dict, q: dict, tool_length: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """各轴位置 q（{轴号: 指令值}，没写的按 0）→ 工件坐标里的刀尖点（mm）与刀轴方向（单位向量，刀尖指向主轴）"""
    tip0, d0 = _tool0(machine, tool_length)
    T = relative(machine, q)
    return T[:3, :3] @ tip0 + T[:3, 3], T[:3, :3] @ d0


# ---------------- 逆解 ----------------

def _sp1(w, p, q) -> float | None:
    """Paden–Kahan 子问题 1：绕过原点的单位轴 w 转 θ 把 p 转到 q；返回角度（度），p 在轴上时返回 None"""
    w = _unit(w)
    pp = p - w * (w @ p)
    qq = q - w * (w @ q)
    if np.linalg.norm(pp) < 1e-12 or np.linalg.norm(qq) < 1e-12:
        return None
    return math.degrees(math.atan2(w @ np.cross(pp, qq), pp @ qq))


def _sp2(w1, w2, p, q) -> list[tuple[float, float]]:
    """Paden–Kahan 子问题 2：rot(w1,θ1)·rot(w2,θ2)·p = q（单位向量，轴过原点）。返回 [(θ1, θ2) 度]，可能 0、1、2 组。
    奇异（p 或 q 在某根轴上）时那根轴的角度返回 None，由调用方按连续性取值。"""
    w1, w2 = _unit(w1), _unit(w2)
    p, q = _unit(p), _unit(q)
    c12 = w1 @ w2
    if abs(abs(c12) - 1) < 1e-12:
        raise KinematicsError("两根回转轴平行，定不了刀轴方向")
    # 中间向量 c = rot(w2,θ2) p = rot(w1,-θ1) q：c·w2 = p·w2，c·w1 = q·w1，|c| = 1
    a = ((c12 * (w2 @ p)) - (w1 @ q)) / (c12 ** 2 - 1)
    b = ((c12 * (w1 @ q)) - (w2 @ p)) / (c12 ** 2 - 1)
    n = np.cross(w1, w2)
    g2 = (1 - a * a - b * b - 2 * a * b * c12) / (n @ n)
    if g2 < -1e-12:
        return []
    gs = [0.0] if g2 < 1e-24 else [math.sqrt(max(g2, 0.0)), -math.sqrt(max(g2, 0.0))]
    out = []
    for g in gs:
        c = a * w1 + b * w2 + g * n
        t2 = _sp1(w2, p, c)
        t1 = _sp1(w1, c, q)
        if t1 is not None and t2 is not None:
            t1, t2 = _sp2_refine(w1, w2, p, q, t1, t2)
        out.append((t1, t2))
    return out


def _sp2_refine(w1, w2, p, q, t1, t2, steps=2):
    """子问题 2 的解补两步高斯–牛顿（书 F.18.3 第 4 条）：极点附近 g = √g2 求根丢精度（刀轴往返 1e-8 rad），修到舍入级；
    残差没变小就不改"""
    def res(a1, a2):
        return rot(w1, a1)[:3, :3] @ (rot(w2, a2)[:3, :3] @ p) - q

    r = res(t1, t2)
    for _ in range(steps):
        R2p = rot(w2, t2)[:3, :3] @ p
        R1 = rot(w1, t1)[:3, :3]
        J = np.column_stack([np.cross(w1, R1 @ R2p), R1 @ np.cross(w2, R2p)])
        d, *_ = np.linalg.lstsq(J, -r, rcond=None)
        n1, n2 = t1 + math.degrees(d[0]), t2 + math.degrees(d[1])
        r1 = res(n1, n2)
        if np.linalg.norm(r1) >= np.linalg.norm(r):
            break
        t1, t2, r = n1, n2, r1
    return t1, t2


def _wrap(deg: float, ax: dict, near: float | None) -> list[float]:
    """回转角的候选（M49 P1 包 D，书式 (18.4.8)、19 章①）：连续轴取离 near（没有按零位）最近的整圈，k = round((near − θ)/360°)；
    有限行程的轴 k 从 ⌈(min − θ)/360⌉ 到 ⌊(max − θ)/360⌋（行程多大都不漏），多于两个时留离 near 最近的两个（两个方向都能选）"""
    ref = 0.0 if near is None else float(near)
    if ax.get("continuous"):
        return [deg + 360.0 * math.floor((ref - deg) / 360.0 + 0.5)]
    lo, hi = float(ax["min"]), float(ax["max"])
    k0, k1 = math.ceil((lo - 1e-9 - deg) / 360.0), math.floor((hi + 1e-9 - deg) / 360.0)
    inside = [deg + 360.0 * k for k in range(k0, k1 + 1)] if k1 - k0 < 4 else \
        [deg + 360.0 * k for k in range(max(k0, math.floor((ref - deg) / 360.0) - 1), min(k1, math.floor((ref - deg) / 360.0) + 2) + 1)]
    if len(inside) > 2:
        inside = sorted(sorted(inside, key=lambda x: abs(x - ref))[:2])
    # 行程内没有：留下 (-180, 180] 里的那个，让调用方报“超程”而不是“达不到”
    return inside or [(deg + 180.0) % 360.0 - 180.0]


def _rotary_solutions(machine: dict, axis_w: np.ndarray, prefer: dict) -> list[dict]:
    """满足刀轴方向的回转轴角度组（未检查直线轴）；返回的是指令值：解出的实际转角减去零点修正（C1），这样 正解(逆解(…)) 还是原来的点"""
    off = _FX.zero_offsets(machine) if any("zero_offset_deg" in a for a in machine["axes"]) else {}
    if not off:
        return _rotary_solutions0(machine, axis_w, prefer)
    pa = {k: v + off.get(k, 0.0) for k, v in prefer.items()}
    return [{k: v - off.get(k, 0.0) for k, v in s.items()} for s in _rotary_solutions0(machine, axis_w, pa)]


def _rotary_solutions0(machine: dict, axis_w: np.ndarray, prefer: dict) -> list[dict]:
    """满足刀轴方向的回转轴实际转角组（未检查直线轴）"""
    if _CACHE is not None and not any(a["type"] == "rotary" for a in machine["axes"]):   # 没有回转轴：只看刀轴方向能不能达到（ADR-0172 缓存）
        key = ("rot0", id(machine["axes"]), id(machine.get("tool")), tuple(float(x).hex() for x in np.ravel(axis_w)))
        got = _cache_get(key, machine)
        if got is None:
            try:
                _rotary_solutions_raw(machine, axis_w, prefer)
                got = ("ok",)
            except KinematicsError as exc:
                got = ("err", str(exc))
            _cache_put(key, machine, got)
        if got[0] == "err":
            raise KinematicsError(got[1])
        return [{}]
    return _rotary_solutions_raw(machine, axis_w, prefer)


def _rotary_solutions_raw(machine: dict, axis_w: np.ndarray, prefer: dict) -> list[dict]:
    tool, work = chains(machine)
    rots = [a for a in machine["axes"] if a["type"] == "rotary"]
    d0 = _unit((machine.get("tool") or {}).get("direction", [0, 0, 1]))
    v = _unit(axis_w)
    if not rots:
        if np.linalg.norm(np.cross(d0, v)) > 1e-9:
            raise KinematicsError("这台机床没有回转轴，刀轴方向只能是 " + str(d0.tolist()))
        return [{}]
    # 方向只受回转轴影响：v = Rw⁻¹·Rt·d0，Rw、Rt 是两侧回转轴旋转的乘积（按链顺序）
    # 写成 rot(w1,α)·rot(w2,β)·p = q 的形式（α、β 对应的真实轴角带正负号）
    tr = [a for a in tool if a["type"] == "rotary"]
    wr = [a for a in work if a["type"] == "rotary"]
    if len(rots) > 2:
        raise KinematicsError("超过两个回转轴的机床（C4 阶段）还没有逆解")
    if len(rots) == 1:
        ax = rots[0]
        w = _unit(ax["direction"])
        # 刀具一侧：rot(w,θ)·d0 = v；工件一侧：rot(w,-θ)·d0 = v  →  rot(w,θ)·v = d0
        t = _sp1(w, d0, v) if ax["carrier"] == "tool" else _sp1(w, v, d0)
        if t is None:  # 刀轴与回转轴平行（车铣中心端面加工）：方向与 θ 无关，θ 自由
            if abs(abs(w @ d0) - 1) > 1e-9 or np.linalg.norm(np.cross(d0, v)) > 1e-9:
                raise KinematicsError("刀轴方向达不到")
            t = float(prefer.get(ax["id"], 0.0))
        elif abs((w @ d0) - (w @ v)) > 1e-9:
            raise KinematicsError("刀轴方向达不到（与回转轴夹角不对）")
        return [{ax["id"]: x} for x in _wrap(t, ax, prefer.get(ax["id"]))]
    if len(tr) == 2:      # 摆头：v = rot(a1,θ1)·rot(a2,θ2)·d0
        (a1, s1), (a2, s2), p, q = (tr[0], 1), (tr[1], 1), d0, v
    elif len(wr) == 2:    # 摇篮：v = rot(a2,-θ2)·rot(a1,-θ1)·d0 → rot(a1,θ1)·rot(a2,θ2)·v = d0
        (a1, s1), (a2, s2), p, q = (wr[0], 1), (wr[1], 1), v, d0
    else:                 # 一头一台：v = rot(w,-θw)·rot(t,θt)·d0 → rot(t,-θt)·rot(w,θw)·v = d0
        (a1, s1), (a2, s2), p, q = (tr[0], -1), (wr[0], 1), v, d0
    w1, w2 = _unit(a1["direction"]), _unit(a2["direction"])
    out = []
    for t1, t2 in _sp2(w1, w2, p, q):
        filled = t1 is None or t2 is None
        if t2 is None:   # 奇异：p 在 w2 上，θ2 自由，取 prefer 保持连续，再解 θ1
            t2 = s2 * float(prefer.get(a2["id"], 0.0))
            t1 = _sp1(w1, rot(w2, t2) @ p, q)
        if t1 is None:
            t1 = s1 * float(prefer.get(a1["id"], 0.0))
        if filled:       # 极点附近 g2 舍入成 0 被当成极点（书 F.18.3 第 4 条）：从 prefer 出发再修几步，刀轴往返回到舍入级
            t1, t2 = _sp2_refine(w1, w2, _unit(p), _unit(q), t1, t2, steps=4)
        for x1, x2 in product(_wrap(s1 * t1, a1, prefer.get(a1["id"])), _wrap(s2 * t2, a2, prefer.get(a2["id"]))):
            out.append({a1["id"]: x1, a2["id"]: x2})
    return out


_CACHE: dict | None = None      # 整机仿真一次运行里的缓存（ADR-0172）：只在 cached() 里开着，机床文件那时不会改


@contextmanager
def cached():
    """整机仿真一次运行（machine_sim._run）里：同一台机床、同一组回转轴角度、同一刀长的 f(0) 与 J 只算一次；
    无回转轴机床的刀轴方向判断也只做一次。结果与不缓存逐位相同（同一组输入算同一个式子）"""
    global _CACHE
    prev = _CACHE
    _CACHE = {}
    try:
        yield
    finally:
        _CACHE = prev


def _cache_get(key, machine):
    if _CACHE is None:
        return None
    hit = _CACHE.get(key)
    if hit is None or hit[0] is not machine["axes"] or hit[1] is not machine.get("tool") or hit[2] is not machine.get("calibration"):
        return None
    return hit[3]


def _cache_put(key, machine, val):
    if _CACHE is not None:
        if len(_CACHE) > 20000:
            _CACHE.clear()
        _CACHE[key] = (machine["axes"], machine.get("tool"), machine.get("calibration"), val)


def _affine(machine: dict, qr: dict, tool_length: float):
    """回转轴定了以后的 (直线轴, f(0), J, 是否满秩)"""
    key = ("lin", id(machine["axes"]), id(machine.get("tool")), tuple(sorted((k, float(v).hex()) for k, v in qr.items())), float(tool_length).hex())
    got = _cache_get(key, machine)
    if got is not None:
        return got
    lin = [a for a in machine["axes"] if a["type"] == "linear"]
    base = dict(qr)
    for a in lin:
        base[a["id"]] = 0.0
    f0, _ = forward(machine, base, tool_length)
    J = np.zeros((3, len(lin)))
    for i, a in enumerate(lin):
        qq = dict(base)
        qq[a["id"]] = 1.0
        J[:, i] = forward(machine, qq, tool_length)[0] - f0
    full = not (len(lin) > 3 or np.linalg.matrix_rank(J, tol=1e-12) < len(lin))
    val = (lin, f0, J, full)
    _cache_put(key, machine, val)
    return val


def _linear_solve(machine: dict, qr: dict, tip_w, tool_length: float, prefer: dict) -> dict | None:
    """回转轴定了以后，刀尖点对直线轴是仿射的：f(q) = f(0) + J·q，按列求 J 再解；残差 > 1e-9 mm 视为达不到"""
    lin, f0, J, full = _affine(machine, qr, tool_length)
    rhs = np.asarray(tip_w, dtype=float) - f0
    if not full:
        # 冗余（例如车铣中心 X、Y、Z + C）：按 prefer 固定多余的轴不在这里处理，交给调用方
        raise KinematicsError("直线轴冗余或共线，逆解不唯一")
    x, *_ = np.linalg.lstsq(J, rhs, rcond=None)
    if np.linalg.norm(J @ x - rhs) > 1e-9:
        return None
    out = dict(qr)
    for a, v in zip(lin, x):
        out[a["id"]] = float(v)
    return out


def overtravel(machine: dict, q: dict) -> dict:
    """各轴超出行程多少（{轴: 超出量 > 0}，直线轴 mm、回转轴 °）；都在行程内为空"""
    out = {}
    for a in machine["axes"]:
        if a.get("continuous") or a["id"] not in q:
            continue
        v = float(q[a["id"]])
        e = max(float(a["min"]) - v, v - float(a["max"]))
        if e > 1e-9:
            out[a["id"]] = e
    return out


def in_limits(machine: dict, q: dict, tol: float = 1e-9) -> list[str]:
    """超程的轴（中文说明）；空 = 都在行程内"""
    bad = []
    for a in machine["axes"]:
        if a.get("continuous") or a["id"] not in q:
            continue
        v = q[a["id"]]
        if v < float(a["min"]) - tol or v > float(a["max"]) + tol:
            bad.append(f"{a['id']} = {v:.4f} 超出行程 [{float(a['min']):g}, {float(a['max']):g}]")
    return bad


def inverse_all(machine: dict, tip, axis=None, tool_length: float = 0.0, prefer: dict | None = None) -> list[dict]:
    """全部解（回转角已按行程展开），未按行程筛选直线轴"""
    prefer = prefer or {}
    if axis is None:
        axis = _unit((machine.get("tool") or {}).get("direction", [0, 0, 1]))
    sols = []
    for qr in _rotary_solutions(machine, np.asarray(axis, dtype=float), prefer):
        s = _linear_solve(machine, qr, tip, tool_length, prefer)
        if s is not None:
            sols.append(s)
    return sols


def _distance(a: dict, b: dict, machine: dict) -> float:
    d = 0.0
    for ax in machine["axes"]:
        if ax["id"] in b:
            w = 1.0 if ax["type"] == "rotary" else 1e-3   # 回转轴的跳变（度）比直线轴（mm）更要紧
            d += w * abs(a.get(ax["id"], 0.0) - b[ax["id"]])
    return d


def inverse(machine: dict, tip, axis=None, tool_length: float = 0.0, prefer: dict | None = None, rule: dict | None = None) -> dict:
    """刀尖点（工件坐标，mm）+ 刀轴方向 → 各轴位置。几组解里先要都在行程内的，再取离 prefer（上一点）最近的。
    rule（ADR-0161 D1，`dynamics.tilt_rule` 的结果）：数控系统按规则挑一组再查行程——shortest 取离 prefer 最近的一组；
    master_pos / master_neg 取主回转轴角度 ≥ 0 / ≤ 0 的那组（两组都满足或都不满足时取近的）；挑中的那组超程就报超程，不改挑另一组"""
    prefer = prefer or {}
    sols = inverse_all(machine, tip, axis, tool_length, prefer)
    if not prefer:                                    # 没有上一点：以回转轴零位为参照（书 F.18.3 第 5 条），不取解表里的第一个
        prefer = {a["id"]: 0.0 for a in machine["axes"] if a["type"] == "rotary"}
    if not sols:
        raise KinematicsError("这个刀尖点和刀轴方向，机床的轴达不到")
    if rule:
        pool = sols
        m = rule.get("master_axis")
        if rule.get("rule") in ("master_pos", "master_neg") and m:
            sgn = 1.0 if rule["rule"] == "master_pos" else -1.0
            side = [s for s in sols if sgn * s.get(m, 0.0) >= -1e-9]
            pool = side or sols
        pick = min(pool, key=lambda s: _distance(s, prefer, machine))
        bad = in_limits(machine, pick)
        if bad:
            exc = KinematicsError(f"按机床文件的挑解规则（{rule.get('rule')}）取的那组解超程：{'；'.join(bad)}")
            exc.over = overtravel(machine, pick)
            raise exc
        return pick
    ok = [s for s in sols if not in_limits(machine, s)]
    if not ok:
        exc = KinematicsError("有解但超程：" + "；".join(in_limits(machine, sols[0])))
        exc.over = min((overtravel(machine, s) for s in sols), key=lambda o: max(o.values(), default=0.0))
        raise exc
    return min(ok, key=lambda s: _distance(s, prefer, machine))


def feasible_groups(machine: dict, tip, axis=None, tool_length: float = 0.0, prefer: dict | None = None) -> list[dict]:
    """行程内可行的解里回转轴角度（差 360° 的算同一组）互不相同的各组（倾斜面两组解都可行时有两组以上）"""
    out = []
    rot = [a["id"] for a in machine["axes"] if a["type"] == "rotary"]
    for s in inverse_all(machine, tip, axis, tool_length, prefer or {}):
        if in_limits(machine, s):
            continue
        if not any(all(abs((s.get(r, 0.0) - o.get(r, 0.0) + 180.0) % 360.0 - 180.0) < 1e-6 for r in rot) for o in out):
            out.append(s)
    return out
