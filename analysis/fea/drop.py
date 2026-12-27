"""跌落与冲击（细则-F20，ADR-0350）：自由的零件以给定速度撞上不变形的平地面，隐式直接积分。

地面是一块全部节点固定的单元，放在零件最低点；计入大变形、重力，零件有塑性数据时计入塑性。
时长、步长不写时自动定：先按自由振动周期粗算，找出撞击力归零的时刻，再按接触时间细算。
每次都核查能量、冲量、步长、是否离开地面、着地处网格。不联网、不调用 LLM。"""

from __future__ import annotations

import math

import numpy as np

from analysis.fea import direct as DT
from analysis.fea import trust

G_MM_S2 = 9806.65
FACING = 0.05               # 外法向与“朝下”夹角余弦大于它的面，可能碰到地面
PLATE = 1.6                 # 地面边长 = 零件对角线 × 它（滑、转一些也不出边）
OFF = 0.01                  # 撞击力小于最大值的 1 % 算没有接触
GAP = 0.2                   # 离开后至少再算接触时间的这个倍数，力一直是零才算离开
STEPS_PER_CONTACT = 40      # 自动步长：接触时间 / 40
TRIES = 4                   # 没离开就把时长加倍，最多试几次
ENERGY_TOL, IMPULSE_TOL = 0.05, 0.03
MIN_FACES = 6               # 着地处至少有这么多个单元面接触，接触应力才有点可信
FAST_M_S = 50.0
LIMITS = ["跌落：地面不变形（真实地面会变形，撞击力更小，所以偏安全）；只算第一次撞击，翻倒后再碰地的第二次撞击不算；不算断裂、碎裂",
          "材料强度是慢速拉伸的数据：很多钢在高速下会变强，这里没有加成；没有核查网格收敛，尖角、内圆角处的最大应力要加密后再比"]


class DropError(ValueError):
    """跌落算例本身不对"""


def speed(st: dict) -> float:
    """撞击速度 mm/s"""
    return float(st["impact_speed_m_s"]) * 1000 if "impact_speed_m_s" in st else math.sqrt(2 * G_MM_S2 * float(st["drop_height_mm"]))


def unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        raise DropError("朝下的方向不能是零向量")
    return v / n


# ---------- 求解器输入（solve.py 调用） ----------

def _fourth(tets, tris) -> list[int]:
    """每个表面三角形所在四面体的第四个角点"""
    T = np.asarray(tets, np.int64)[:, :4]
    at = {}
    for i in range(4):
        rest = np.sort(np.delete(T, i, axis=1), axis=1)
        at.update(zip(map(tuple, rest.tolist()), T[:, i].tolist(), strict=True))
    return [at[tuple(sorted(int(x) for x in t[:3]))] for t in tris]


def make_floor(Bs: list[dict], conns: list[dict], floor: dict, off: int) -> tuple[dict, int]:
    """地面的八个节点（编号从 off 起）、可能着地的外表面"""
    d = unit(floor["down"])
    X = np.array([p for B in Bs for p in B["P"].values()], float)
    s = X @ d
    diag = float(np.linalg.norm(np.ptp(X, axis=0)))
    a = np.cross(d, [1.0, 0, 0] if abs(d[0]) < 0.9 else [0, 1.0, 0])
    a /= np.linalg.norm(a)
    b = np.cross(d, a)                                     # a × b = d：上表面（−d 一侧）是 C3D8 的 S1
    mid = (X.max(0) + X.min(0)) / 2
    c = mid + d * (s.max() - mid @ d)
    r = PLATE * diag / 2
    pts = [c + r * (i * a + j * b) + k * 0.1 * diag * d for k in (0, 1) for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    used = {(c_[x + "_body"], f) for c_ in conns for x in ("a", "b") for f in c_[x + "_faces"]}
    faces = []
    for k, B in enumerate(Bs):
        tris = np.asarray(B["surf"], np.int64)
        P = np.array([[B["P"][int(n)] for n in t[:3]] for t in tris], float)
        n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1), 1e-30)[:, None]
        inner = _fourth(B["tets"], tris)                   # 面片的节点次序不一定朝外：用所在单元的第四个角点判断
        n *= -np.sign(np.einsum("ij,ij->i", n, np.array([B["P"][int(m)] for m in inner], float) - P[:, 0]))[:, None]
        down = (n @ d > FACING) & ~np.isin(np.asarray(B["face_of"]), [f for b_, f in used if b_ == k])
        if down.any():
            faces.append((k, tris[down]))
    if not faces:
        raise DropError("找不到能着地的面：检查朝下的方向")
    hmin = min(B["h"] for B in Bs)
    emax = max(B["mat"]["elastic_modulus_mpa"] for B in Bs)
    return {"nodes": list(range(off, off + 8)), "points": pts, "faces": faces, "down": d, "level": float(s.max()), "mu": float(floor["mu"]),
            "penalty": 10.0 * emax / hmin}, off + 8


def cards(fl: dict, Bs: list[dict], eid: int, element_faces, nset) -> tuple[str, int]:
    """地面单元、接触面、接触性质。element_faces、nset 由 solve.py 传入"""
    eid += 1
    out = [f"*ELEMENT, TYPE=C3D8, ELSET=EFLOOR\n{eid}," + ",".join(map(str, fl["nodes"])) + "\n",
           "*NSET, NSET=FLOOR\n" + "".join(f"{n}\n" for n in fl["nodes"]),
           "*MATERIAL, NAME=MFLOOR\n*ELASTIC\n200000,0.3\n*DENSITY\n7.8e-9\n*SOLID SECTION, ELSET=EFLOOR, MATERIAL=MFLOOR\n",
           "*SURFACE, NAME=SFALL, TYPE=ELEMENT\n"]
    for k, tris in fl["faces"]:
        out += [f"{e},S{f}\n" for e, f in element_faces(Bs[k]["ccx"], Bs[k]["eid0"], tris)]
    out.append(f"*SURFACE, NAME=SFLOOR, TYPE=ELEMENT\n{eid},S1\n*CONTACT PAIR, INTERACTION=IFLOOR, TYPE=SURFACE TO SURFACE\nSFALL,SFLOOR\n"
               f"*SURFACE INTERACTION, NAME=IFLOOR\n*SURFACE BEHAVIOR, PRESSURE-OVERCLOSURE=LINEAR\n{fl['penalty']:.9g}\n")
    if fl["mu"]:
        out.append(f"*FRICTION\n{fl['mu']:.9g},{fl['penalty'] / 100:.9g}\n")
    return "".join(out), eid


def nodal_mass(Bs: list[dict]) -> dict[int, float]:
    """各节点分到的质量 ∫ρN dV（直边二阶四面体：角点 −V/20、边中点 V/5）+ 附加质量：总动量 Σm·v 是精确的"""
    out: dict[int, float] = {}
    for B in Bs:
        T = np.asarray(B["tets"], np.int64)
        X = np.array([[B["P"][int(n)] for n in e[:4]] for e in T], float)
        V = np.abs(np.einsum("ij,ij->i", X[:, 1] - X[:, 0], np.cross(X[:, 2] - X[:, 0], X[:, 3] - X[:, 0]))) / 6 * B["mat"]["density_kg_m3"] * 1e-12
        for j in range(10):
            f = V * (-0.05 if j < 4 else 0.2)
            for n, m in zip(T[:, j], f, strict=True):
                out[int(n)] = out.get(int(n), 0.0) + float(m)
        for n, m in B.get("masses", {}).items():
            out[int(n)] = out.get(int(n), 0.0) + float(m)
    return out


def read_dat(path: str) -> dict:
    """.dat 里每个增量的地面合力、总内能（含塑性耗散）、总动能"""
    F, E, K = [], [], []
    want = None
    with open(path, errors="replace") as lines:
        for line in lines:
            low = line.strip().lower()
            if not low:
                continue
            if low.startswith("total force") and " floor " in low:
                want = (F, float(low.split()[-1]))
            elif low.startswith("total internal energy"):
                want = (E, float(low.split()[-1]))
            elif low.startswith("total kinetic energy"):
                want = (K, float(low.split()[-1]))
            elif want:
                want[0].append([want[1], *(float(x) for x in low.split()[:3])])
                want = None
    return {"force": np.array(F).reshape(-1, 4), "internal": np.array(E).reshape(-1, 2), "kinetic": np.array(K).reshape(-1, 2)}


# ---------- 读出来的曲线 → 结论 ----------

def contact_time(t: np.ndarray, f: np.ndarray, t_end: float) -> tuple[float, bool]:
    """（最后一次撞击力大于最大值 1 % 的时刻, 之后力是不是一直为零、而且又算了接触时间的 20 %）"""
    if not len(f) or f.max() <= 0:
        return 0.0, False
    last = float(t[np.nonzero(f > OFF * f.max())[0][-1]])
    return last, t_end - last >= GAP * last * (1 - 1e-6)


def summarize(raw: dict, d: np.ndarray, v0: float, mass_t: float, t_end: float) -> dict:
    """raw：read_dat 的结果 + com（t, 位移 3, 速度 3）+ mass_ke（附加质量的动能）"""
    t, F = raw["force"][:, 0], raw["force"][:, 1:] @ d            # 地面受的力反过来就是零件受的；取沿“朝下”方向的大小
    f = np.abs(F)
    tc, left = contact_time(t, f, t_end)
    te = float(raw["com"][-1, 0])
    tt, ff = np.append(0.0, t), np.append(0.0, f)
    J = float(np.trapezoid(ff[tt <= te * (1 + 1e-9)], tt[tt <= te * (1 + 1e-9)]))
    v_end = float(raw["com"][-1, 4:] @ d)
    want = mass_t * (v0 - v_end + G_MM_S2 * te)
    ke0 = 0.5 * mass_t * v0 * v0
    at = lambda a: float(np.interp(te, a[:, 0], a[:, 1])) if len(a) else 0.0
    ie, ke = at(raw["internal"]), at(raw["kinetic"]) + float(raw["mass_ke"])
    fall = mass_t * G_MM_S2 * float(raw["com"][-1, 1:4] @ d)
    i = int(np.argmax(f)) if len(f) else 0
    return {"force_curve": {"times_s": [round(float(x), 9) for x in tt], "force_n": [round(float(x), 6) for x in ff]},
            "force_max_n": round(float(f.max()) if len(f) else 0.0, 6), "force_max_time_s": round(float(t[i]) if len(f) else 0.0, 9),
            "contact_time_s": round(tc, 9), "left_floor": bool(left), "deceleration_max_g": round(float(f.max()) / mass_t / G_MM_S2, 4) if len(f) else 0.0,
            "rebound_ratio": round(-v_end / v0, 6), "impulse_ns": round(J, 9), "momentum_change_ns": round(want, 9),
            "impulse_error_ratio": round(abs(J - want) / max(abs(want), 1e-30), 6),
            "energy": {"impact_j": round(ke0 / 1000, 9), "internal_j": round(ie / 1000, 9), "kinetic_j": round(ke / 1000, 9), "gravity_work_j": round(fall / 1000, 9),
                       "difference_ratio": round((ie + ke - fall - ke0) / ke0, 6)}}


def items_of(res: dict, mu: float, auto: bool) -> list[dict]:
    """能量、冲量、离开地面、着地处网格"""
    e, out = res["energy"]["difference_ratio"], []
    out.append(trust.item("能量守恒", trust.PASS if abs(e) <= ENERGY_TOL else trust.UNKNOWN,
                          f"撞后的动能加内能（含塑性耗散）比撞前{'多' if e > 0 else '少'} {abs(e):.1%}（要 ≤ {ENERGY_TOL:.0%}）"
                          + ("" if abs(e) <= ENERGY_TOL or e > 0 or not mu else "；其中有一部分是与地面的摩擦耗掉的，分不出来"),
                          "减小步长上限；有摩擦时把摩擦系数设为 0 再算一次作对照", difference_ratio=e))
    j = res["impulse_error_ratio"]
    out.append(trust.item("冲量核对", trust.PASS if j <= IMPULSE_TOL else trust.UNKNOWN,
                          f"撞击力对时间的积分与动量变化差 {j:.1%}（要 ≤ {IMPULSE_TOL:.0%}）", "减小步长上限", difference_ratio=j))
    if res["force_max_n"] <= 0:
        out.append(trust.item("离开地面", trust.UNKNOWN, "整个过程没有撞击力：零件没有碰到地面", "检查朝下的方向"))
    else:
        more = max(2 * res["end_time_s"], 1.3 * res["contact_time_s"])
        out.append(trust.item("离开地面", trust.PASS if res["left_floor"] else trust.UNKNOWN,
                              f"接触 {res['contact_time_s'] * 1000:.4g} ms 后离开地面" if res["left_floor"] else
                              f"算到 {res['end_time_s'] * 1000:.4g} ms 还没有离开地面：后面有没有更大的力和应力不知道",
                              f"把计算时长改成 {more:.3g} s 以上" + ("" if auto else "，或者不填，由程序定")))
    n = res["contact_faces_max"]
    out.append(trust.item("着地处网格", trust.PASS if n >= MIN_FACES else trust.UNKNOWN,
                          f"着地处最多有 {n} 个单元面接触" + ("" if n >= MIN_FACES else f"（要 ≥ {MIN_FACES}）：着地处的应力和撞击力不可信"),
                          "在着地的角、棱、曲面上加密网格；真实零件有倒圆的，把倒圆画出来", contact_faces=n))
    return out


# ---------- 自动时长与步长 ----------

def first_period(inner: dict, ccx: str) -> float:
    """自由振动的第一个弹性周期 s：给零件加极软的地基，去掉六个刚体频率。接触按粘住算（只用来估时间）"""
    from analysis.fea import geometry, solve

    lv = {**inner, "bodies": [dict(b, plastic=None) for b in inner["bodies"]], "connections": [dict(c, type="bonded") for c in inner.get("connections") or []]}
    b0 = lv["bodies"][0]
    rows = geometry.faces(b0["step_path"])[0]
    area = sum(float(f.get("area_mm2") or 0) for f in rows) or 1.0
    rho = float(b0["material"]["density_kg_m3"]) * 1e-12
    vol = area ** 1.5 / 15                                       # 立方体正好；薄板、长杆偏大，整体频率到十几 Hz，仍低于下面的 30 Hz
    k = rho * vol * (2 * math.pi * 3.0) ** 2 / area              # 整体约 3 Hz
    b0["loads"] = [*b0["loads"], {"type": "elastic_support", "faces": [f["id"] for f in rows], "stiffness_n_per_mm3": k}]
    m = solve.solve_bodies(lv["bodies"], dict(lv, frequency=10, prestress=False, accel_dirs=(), mass_total=False), ccx)[0]
    f = [float(x) for x in m["freqs_hz"] if float(x) > 30.0]
    if not f:
        raise DropError("估不出计算时长：零件太软或没有连成一体。请自己填计算时长、输出间隔和步长上限")
    return 1.0 / f[0]


def run(inner: dict, ccx: str, st: dict, bodies: list[dict]) -> tuple[dict, dict, dict]:
    """返回 (结果, 表面, 可信度)"""
    from analysis.fea import solve

    d, v0, mu = unit(st["down"]), speed(st), float(st["friction"])
    ray = st.get("rayleigh")
    ab = DT.rayleigh(float(ray["damping_ratio"]), float(ray["f1_hz"]), float(ray["f2_hz"])) if ray else None
    check = bool(st.get("increment_check", True))
    g = {"type": "gravity", "acceleration_mm_s2": [float(x) for x in G_MM_S2 * d]}
    base = {**inner, "nlgeom": True, "bodies": [dict(b, loads=[*b["loads"], g]) for b in inner["bodies"]]}

    def go(t_end, dt, out, repeat, what):
        solve.stage(what)
        dyn = {"amplitude": [(0.0, 1.0), (max(1.0, 2 * t_end), 1.0)], "times": DT.output_times(t_end, out), "t_end": t_end, "dt_max": min(dt, t_end),
               "rayleigh": ab, "repeat": repeat, "floor": {"down": [float(x) for x in d], "mu": mu},
               "velocity": {i: [float(x) for x in v0 * d] for i in range(len(base["bodies"]))}}
        r, sf, _ = solve.solve_bodies(base["bodies"], dict(base, dynamic=dyn), ccx)
        raw = r.pop("_impact")
        r.update(summarize(raw, d, v0, raw["mass_t"], r["time_reached_s"]), end_time_s=round(t_end, 9), max_increment_s=dt, time_step_s=out)
        return r, sf

    auto = [k for k in ("end_time_s", "time_step_s", "max_increment_s") if k not in st]
    T1 = first_period(inner, ccx) if auto else None
    t_end = float(st.get("end_time_s") or T1)
    dt = float(st.get("max_increment_s") or min(T1 or t_end, t_end) / STEPS_PER_CONTACT)
    out = float(st.get("time_step_s") or t_end / STEPS_PER_CONTACT)
    res, surface = go(t_end, dt, out, 3 if check else 1, "跌落")
    if auto:
        for _ in range(TRIES - 1):                         # 没离开地面就算长一些
            if "end_time_s" in st or not res["completed"] or res["left_floor"]:
                break
            t_end *= 2
            out = float(st.get("time_step_s") or t_end / STEPS_PER_CONTACT)
            res, surface = go(t_end, dt, out, 3 if check else 1, "跌落：还没有离开地面，延长时间再算")
        tc = res["contact_time_s"]
        if res["completed"] and res["left_floor"] and tc > 0:
            new_dt = float(st.get("max_increment_s") or min(dt, tc / STEPS_PER_CONTACT))
            new_end = float(st.get("end_time_s") or 1.3 * tc)
            if new_dt < 0.7 * dt or new_end < 0.6 * t_end:  # 粗算的步长或输出对实际的接触时间太粗：按接触时间重算
                t_end, dt, out = new_end, new_dt, float(st.get("time_step_s") or new_end / (1.3 * STEPS_PER_CONTACT))
                res, surface = go(t_end, dt, out, 3 if check else 1, "跌落：按接触时间定步长，正式计算")
    items = [trust.mesh_quality(res["mesh_quality"])]
    if not res["completed"]:
        items.append(trust.item("算完没有", trust.UNKNOWN,
                                f"中途停下了，只算到 {res['time_reached_s']:.4g} s（共 {t_end:g} s）：后面有没有更大的峰值不知道" if res["stopped"] else
                                f"算到 {res['time_reached_s']:.4g} s（共 {t_end:g} s）就不收敛了：结果只到这一刻",
                                "从头再算完" if res["stopped"] else "减小步长上限；检查接触、塑性是否让结构垮了"))
    elif check:
        for k in range(2):                                 # 减半一次不够，步长又是程序定的，就拿细的当结果再减半一次
            fine, fs = go(t_end, dt / 2, out, 0, "跌落：步长减半核查")
            if not fine["completed"]:
                items.append(trust.item("步长", trust.UNKNOWN, "步长减半的那一遍没有算完，步长够不够细没有核实", "重新算完，或减小步长上限"))
                break
            df = {x: abs(fine[x] - res[x]) / max(abs(fine[x]), 1e-30) for x in ("force_max_n", "vm_max_mpa")}
            ok = max(df.values()) <= DT.CHECK_TOL
            chk = {"max_increment_s": dt / 2, "force_max_n": fine["force_max_n"], "vm_max_mpa": fine["vm_max_mpa"],
                   "force_difference_ratio": round(df["force_max_n"], 6), "vm_difference_ratio": round(df["vm_max_mpa"], 6), "increments": fine["increments"]}
            if ok or k or "max_increment_s" in st:
                res["increment_check"] = chk
                items.append(trust.item("步长", trust.PASS if ok else trust.UNKNOWN,
                                        f"步长上限减半再算，最大撞击力差 {df['force_max_n']:.1%}、最大应力差 {df['vm_max_mpa']:.1%}"
                                        + ("" if ok else "，超过 5 %：步长还不够细"), "减小步长上限再算"))
                break
            res, surface, dt = fine, fs, dt / 2
    else:
        items.append(trust.item("步长", trust.UNKNOWN, "没有做步长减半核查，步长够不够细没有核实", "打开步长减半核查（increment_check）"))
    items += items_of(res, mu, "end_time_s" in auto)
    ys = [(b["id"], (b.get("material") or {}).get("yield_strength_mpa"), b.get("plastic")) for b in inner["bodies"]]
    elastic = [y for _i, y, p in ys if not p]
    known = [float(y) for y in elastic if y]
    if elastic and known and res["vm_max_mpa"] > min(known):
        items.append(trust.item("超过屈服", trust.UNKNOWN, f"按弹性算，最大应力 {res['vm_max_mpa']:.4g} MPa 已超过屈服强度 {min(known):.4g} MPa：真实零件会留下变形，这个应力和撞击力都偏高",
                                "给零件填塑性数据（弹塑性）再算"))
    notes = ["从碰到地面那一刻开始算；隐式直接积分，数值阻尼 α = −0.05：周期接近步长的高频振动会被压掉"]
    if v0 / 1000 > FAST_M_S:
        notes.append(f"撞击速度 {v0 / 1000:.4g} m/s：这么快时材料会变强、可能碎裂，这里都没有算，结果只作参考")
    if not ab:
        notes.append("没有给阻尼：自由振动不会衰减")
    if auto:
        names = {"end_time_s": "计算时长", "time_step_s": "输出间隔", "max_increment_s": "步长上限"}
        notes.append(f"{'、'.join(names[k] for k in auto)}由程序按撞击的接触时间定")
    res.update({"impact_speed_m_s": round(v0 / 1000, 6), "down": [round(float(x), 9) for x in d], "friction": mu, "notes": notes})
    if "drop_height_mm" in st:
        res["drop_height_mm"] = float(st["drop_height_mm"])
    return res, surface, {"verdict": trust.verdict(items), "items": items}
