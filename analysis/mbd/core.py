"""MuJoCo 多体动力学核心（搬自问渠数字工厂第 12 轮，ADR-0056）。内部用 SI 单位（m、rad、N、N·m）；
对外的设置与结果单位由 analysis/mbd/__init__.py 换算。

内部设置：
  duration_s: 仿真时长（≤ 60）
  gravity: true / false
  initial: {关节名: 初值（rad 或 m）}           没给的用模型的 home 关键帧，再没有就 0
  drives: [                                    驱动（一个关节一个）
    {"joint": "crank", "kind": "speed", "value": 6.283},                         匀速（rad/s 或 m/s）
    {"joint": "j1", "kind": "move", "to": 1.2, "t0": 0, "t1": 2, "accel": 0.25},  梯形速度点到点（加减速各占 25%）
    {"joint": "x", "kind": "path", "segments": [{"to", "t0", "t1", "accel"}, …]},   多段点到点（段与段之间停在上一段终点）
    {"joint": "j2", "kind": "sine", "amp": 0.3, "freq": 0.5},                    正弦（围绕初值）
    {"joint": "j3", "kind": "hold"},                                             保持初值
    {"joint": "j4", "kind": "torque", "value": 2.0},                             给定力矩 / 力（N·m 或 N）
  ]
  payloads: [{"body": "wrist_3_link", "mass": 3.0, "pos": [0, 0.1, 0]}]       末端负载（质点，挂在构件上）
  forces: [{"body": "slider", "force": [-200, 0, 0], "pos": [0, 0, 0]}]          外力（世界坐标，作用点在构件上，恒定）
  friction: {关节名: {"damping": N·m·s/rad, "frictionloss": N·m}}
  armature: {关节名: kg·m²}                                                     驱动侧惯量 (J_m + J_in)·i²（ADR-0134）
  points: [{"body": "coupler", "pos": [0.06, 0, 0], "name": "P"}]                要记录轨迹的点
  sample_hz: 记录频率（≤ 5000，且时长 × 频率 ≤ 20000 点；峰值、均方根按记录点算，高速机构要记得密）

给定运动的驱动用单关节等式约束实现（每一步更新目标值），约束力就是所需的驱动力矩（与 ADAMS 的“运动副驱动”同义）。
关节反力：每个构件从父构件受到的力和力矩（世界坐标，力矩对关节中心），由 MuJoCo 的 cfrc_int 换算。
"""
import math

import numpy as np

MAX_DURATION_S = 60.0
MAX_SAMPLE_HZ = 5000          # 高速机构（如 5000 rpm 的缝纫机主轴）每转要几十个点，200 Hz 会混叠（ADR-0062）
MAX_SAMPLES = 20000           # 记录点数上限：时长 × 记录频率
ANIM_HZ = 50


class SetupError(ValueError):
    pass


# ---------------------------------------------------------------- 载入
def load_spec(path=None, xml=None, assets=None, urdf=False):
    import mujoco
    if path:
        return mujoco.MjSpec.from_file(str(path))
    if xml is None:
        raise SetupError("没有模型")
    return mujoco.MjSpec.from_string(xml, assets=assets or {})


def _visual_group(spec_model):
    """可视几何所在的组：Menagerie 习惯是 2（3 是碰撞）；没有分组就全部"""
    groups = {int(g) for g in spec_model.geom_group}
    return 2 if 2 in groups else None


def info(model):
    """模型清单：构件、关节、点（网页设置用）"""
    import mujoco
    bodies = []
    for b in range(1, model.nbody):
        bodies.append({"name": mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, b) or f"body{b}",
                       "parent": mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, int(model.body_parentid[b])) or "world",
                       "mass_kg": round(float(model.body_mass[b]), 4)})
    joints = []
    for j in range(model.njnt):
        t = int(model.jnt_type[j])
        if t not in (2, 3):                     # 只列转动、移动关节（自由关节、球关节不驱动）
            continue
        rng = model.jnt_range[j] if model.jnt_limited[j] else None
        joints.append({"name": mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, j) or f"joint{j}",
                       "type": "hinge" if t == 3 else "slide",
                       "body": mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, int(model.jnt_bodyid[j])),
                       "range": [round(float(x), 5) for x in rng] if rng is not None else None,
                       "unit": "rad" if t == 3 else "m"})
    sites = [mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_SITE, s) for s in range(model.nsite)]
    home = None
    for k in range(model.nkey):
        if (mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_KEY, k) or "") == "home":
            home = {jn["name"]: float(model.key_qpos[k][model.jnt_qposadr[_jid(model, jn["name"])]]) for jn in joints}
    # 线索第 60 条：关键帧（名为 home 的，没有就取唯一的一个）里的初速度 qvel 原来不读
    kk = next((k for k in range(model.nkey) if (mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_KEY, k) or "") == "home"),
              0 if model.nkey == 1 else None)
    home_qd = None
    if kk is not None:
        home_qd = {jn["name"]: float(model.key_qvel[kk][model.jnt_dofadr[_jid(model, jn["name"])]]) for jn in joints}
        home_qd = {k: v for k, v in home_qd.items() if v != 0.0} or None
        if home is None and model.nkey == 1:
            home = {jn["name"]: float(model.key_qpos[kk][model.jnt_qposadr[_jid(model, jn["name"])]]) for jn in joints}
    return {"bodies": bodies, "joints": joints, "sites": [s for s in sites if s], "home": home, "home_qd": home_qd,
            "total_mass_kg": round(float(sum(model.body_mass[1:])), 4), "equalities": int(model.neq)}


def _jid(model, name):
    import mujoco
    j = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_JOINT, name)
    if j < 0:
        raise SetupError(f"模型里没有关节“{name}”")
    return j


def _bid(model, name):
    import mujoco
    b = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, name)
    if b < 0:
        raise SetupError(f"模型里没有构件“{name}”")
    return b


# ---------------------------------------------------------------- 驱动曲线
def profile(d, q0):
    """返回 f(t) → (q, qd)；给定运动的驱动用"""
    k = d["kind"]
    if k == "hold":
        return lambda t: (q0, 0.0)
    if k == "speed":
        w = float(d["value"])
        return lambda t: (q0 + w * t, w)
    if k == "sine":
        a, f = float(d.get("amp", 0)), float(d.get("freq", 1))
        w = 2 * math.pi * f
        return lambda t: (q0 + a * math.sin(w * t), a * w * math.cos(w * t))
    if k == "table":
        # ADR-0148：末端直线路径解出的关节轨迹（时间—角度表，三次样条；表外保持端值）
        from scipy.interpolate import CubicSpline

        ts, qs = np.asarray(d["t"], float), np.asarray(d["q"], float)
        if len(ts) < 2 or np.any(np.diff(ts) <= 0):
            raise SetupError("关节“{}”的轨迹表时间要递增、至少 2 个点".format(d["joint"]))
        sp = CubicSpline(ts, qs, bc_type="clamped")

        def ft(t):
            if t <= ts[0]:
                return float(qs[0]), 0.0
            if t >= ts[-1]:
                return float(qs[-1]), 0.0
            return float(sp(t)), float(sp(t, 1))
        return ft
    if k == "path":
        segs = list(d.get("segments") or [])
        if not segs:
            raise SetupError("关节“{}”的多段路径没有段".format(d["joint"]))
        fs, qs, prev = [], q0, -math.inf
        for sg in segs:
            if float(sg["t0"]) < prev - 1e-12:
                raise SetupError("关节“{}”的多段路径时间重叠：每段的开始要不早于上一段的结束".format(d["joint"]))
            fs.append((float(sg["t0"]), float(sg["t1"]), profile({"joint": d["joint"], "kind": "move", **sg}, qs)))
            qs, prev = float(sg["to"]), float(sg["t1"])

        def fp(t):
            out = (q0, 0.0)
            for t0, _t1, f in fs:
                if t < t0:
                    break
                out = f(t)
            return out
        return fp
    if k == "move":
        q1 = float(d["to"])
        t0, t1 = float(d.get("t0", 0)), float(d["t1"])
        ra = min(max(float(d.get("accel", 0.25)), 0.01), 0.5)
        T = t1 - t0
        if T <= 0:
            raise SetupError("关节“{}”的运动时间要大于 0".format(d["joint"]))
        ta = ra * T
        vmax = (q1 - q0) / (T - ta)                       # 梯形：加速 ta、匀速 T−2ta、减速 ta
        acc = vmax / ta

        def f(t):
            s = t - t0
            if s <= 0:
                return q0, 0.0
            if s >= T:
                return q1, 0.0
            if s < ta:
                return q0 + 0.5 * acc * s * s, acc * s
            if s < T - ta:
                return q0 + 0.5 * acc * ta * ta + vmax * (s - ta), vmax
            r = T - s
            return q1 - 0.5 * acc * r * r, acc * r
        return f
    raise SetupError(f"不认识的驱动方式“{k}”")


# ---------------------------------------------------------------- 组装
def build(spec, setup):
    """按设置改模型：去掉模型自带的执行器，加驱动、负载、摩擦、重力。返回 (model, 驱动表)"""
    import mujoco
    for a in list(spec.actuators):
        spec.delete(a)
    if not setup.get("gravity", True):
        spec.option.gravity = [0, 0, 0]
    elif not setup.get("model_gravity"):
        spec.option.gravity = [0, 0, -9.81]
    # model_gravity（kind: mjcf，线索第 60 条）：保留用户模型自己的 option gravity，原来一律改写成 (0, 0, −9.81)
    spec.option.integrator = mujoco.mjtIntegrator.mjINT_IMPLICITFAST
    if not setup.get("contact"):
        spec.option.disableflags |= mujoco.mjtDisableBit.mjDSBL_CONTACT       # 机构、机械臂：默认不算碰撞
    for name, fr in (setup.get("friction") or {}).items():
        j = spec.joint(name)
        if j is None:
            raise SetupError(f"模型里没有关节“{name}”")
        if "damping" in fr:
            j.damping = float(fr["damping"])
        if "frictionloss" in fr:
            j.frictionloss = float(fr["frictionloss"])
    for name, v in (setup.get("armature") or {}).items():
        # ADR-0134（线索第 4 条）：驱动侧惯量 (J_m + J_in)·i² 折算到关节上
        j = spec.joint(name)
        if j is None:
            raise SetupError(f"模型里没有关节“{name}”")
        if not float(v) >= 0:
            raise SetupError(f"关节“{name}”的 armature 要 ≥ 0")
        j.armature = float(v)
    for i, p in enumerate(setup.get("payloads") or []):
        b = spec.body(p["body"])
        if b is None:
            raise SetupError("模型里没有构件“{}”".format(p["body"]))
        m = float(p["mass"])
        if not 0 < m <= 1000:
            raise SetupError("负载质量要在 0–1000 kg 之间")
        pb = b.add_body(name=f"wq_payload_{i}", pos=list(p.get("pos") or [0, 0, 0]))
        pb.mass = m
        pb.inertia = [1e-6, 1e-6, 1e-6]
        pb.explicitinertial = True
        pb.add_geom(type=mujoco.mjtGeom.mjGEOM_SPHERE, size=[max(0.01, 0.02 * m ** (1 / 3)), 0, 0], rgba=[0.9, 0.5, 0.1, 1],
                    contype=0, conaffinity=0, group=2, mass=0)
    for i, pt in enumerate(setup.get("points") or []):
        b = spec.body(pt["body"])
        if b is None:
            raise SetupError("模型里没有构件“{}”".format(pt["body"]))
        b.add_site(name=f"wq_pt_{i}", pos=list(pt.get("pos") or [0, 0, 0]))
    drives = []
    seen = set()
    for d in setup.get("drives") or []:
        jn = d["joint"]
        if jn in seen:
            raise SetupError(f"关节“{jn}”有两个驱动")
        seen.add(jn)
        if spec.joint(jn) is None:
            raise SetupError(f"模型里没有关节“{jn}”")
        if d["kind"] == "torque":
            spec.add_actuator(name="wq_m_" + jn, target=jn, trntype=mujoco.mjtTrn.mjTRN_JOINT,
                              gaintype=mujoco.mjtGain.mjGAIN_FIXED, gainprm=[1] + [0] * 9, biastype=mujoco.mjtBias.mjBIAS_NONE)
            drives.append(dict(d, mode="torque"))
        else:
            # 给定运动 = 单关节等式约束 q = a0（每一步更新 a0），与 ADAMS 的“运动副驱动”同理；约束力就是所需驱动力矩
            profile(d, 0.0)                                   # 先检查参数
            e = spec.add_equality()
            e.type = mujoco.mjtEq.mjEQ_JOINT
            e.objtype = mujoco.mjtObj.mjOBJ_JOINT
            e.name = "wq_d_" + jn
            e.name1 = jn
            e.data = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1]
            e.solimp = [0.99, 0.99, 0.001, 0.5, 2]
            drives.append(dict(d, mode="motion"))
    for c in setup.get("couplings") or []:
        # 函数耦合（凸轮、槽轮、棘轮）：用关节比例约束 q_从 = a0 + a1·q_主，每一步按当前位置重新线性化（a1 = df/dq），
        # 由约束求解器隐式处理，稳定；从动件受的约束力即“凸轮 / 拨销 / 棘爪推它的力”
        fj = c["follower"]
        if fj in seen:
            raise SetupError(f"关节“{fj}”由机构带动，不能再加驱动")
        seen.add(fj)
        e = spec.add_equality()
        e.type = mujoco.mjtEq.mjEQ_JOINT
        e.objtype = mujoco.mjtObj.mjOBJ_JOINT
        e.name = "wq_c_" + fj
        e.name1, e.name2 = fj, c["driver"]
        e.data = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1]
        e.solimp = [0.99, 0.99, 0.001, 0.5, 2]
        drives.append({"joint": fj, "kind": "coupled", "mode": "coupled", "coupling": c})
    for key in spec.keys:                    # 关键帧里的执行器控制量按新的执行器个数重置
        key.ctrl = [0.0] * len(spec.actuators)
    spec.option.jacobian = mujoco.mjtJacobian.mjJAC_DENSE        # 机构、机械臂自由度少：稠密雅可比，便于分出每个约束的力
    try:
        model = spec.compile()
    except Exception as e:  # noqa: BLE001
        raise SetupError(f"模型编译失败：{str(e)[:200]}") from None
    return model, drives


# ---------------------------------------------------------------- 计算
def _initial(model, data, setup, drives):
    import mujoco
    home = info(model)["home"] or {}
    for name, v in list(home.items()) + list((setup.get("initial") or {}).items()):
        data.qpos[model.jnt_qposadr[_jid(model, name)]] = float(v)
    if setup.get("model_gravity"):          # kind: mjcf（线索第 60 条）：关键帧的初速度也读入
        for name, v in (info(model)["home_qd"] or {}).items():
            data.qvel[model.jnt_dofadr[_jid(model, name)]] = float(v)
    mujoco.mj_forward(model, data)


def _ids(model, drives):
    import mujoco
    out = []
    for d in drives:
        j = _jid(model, d["joint"])
        if model.jnt_type[j] not in (2, 3):
            raise SetupError("关节“{}”不是转动或移动关节，不能驱动".format(d["joint"]))
        x = {"d": d, "j": j, "qadr": int(model.jnt_qposadr[j]), "dadr": int(model.jnt_dofadr[j]),
             "qpos0": float(model.qpos0[model.jnt_qposadr[j]])}
        if d["mode"] == "torque":
            x["act"] = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_ACTUATOR, "wq_m_" + d["joint"])
        else:
            x["eq"] = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_EQUALITY, ("wq_d_" if d["mode"] == "motion" else "wq_c_") + d["joint"])
        out.append(x)
    return out


def eq_force(model, data, eid, dof):
    """某个等式约束作用在某个自由度上的力（只算这个约束，不含闭环等其他约束）"""
    import mujoco
    n = data.nefc
    if not n:
        return 0.0
    J = np.asarray(data.efc_J).reshape(-1)[:n * model.nv].reshape(n, model.nv)
    rows = np.nonzero((data.efc_type[:n] == mujoco.mjtConstraint.mjCNSTR_EQUALITY) & (data.efc_id[:n] == eid))[0]
    return float(np.sum(J[rows, dof] * data.efc_force[rows]))


def drive_force(model, data, x):
    if x["d"]["mode"] == "torque":
        return float(data.qfrc_actuator[x["dadr"]])
    return eq_force(model, data, x["eq"], x["dadr"])


def _run(model, setup, drives, record=True):
    import mujoco
    data = mujoco.MjData(model)
    _initial(model, data, setup, drives)
    ids = _ids(model, drives)
    dt = float(model.opt.timestep)
    tau_c = max(2 * dt, 1e-3)                           # 约束的时间常数：越小越“硬”，不能小于 2 个步长
    for name, v in (setup.get("initial_qd") or {}).items():     # 机构：闭环各关节的初速度（与主动件一致）
        data.qvel[model.jnt_dofadr[_jid(model, name)]] = float(v)
    for x in ids:
        if x["d"]["mode"] == "torque":
            continue
        model.eq_solref[x["eq"]] = [tau_c, 1]
        x["q0"] = float(data.qpos[x["qadr"]])
        if x["d"]["mode"] == "coupled":
            from analysis.mbd import mechanisms as mech_mjcf
            c = x["d"]["coupling"]
            fn = mech_mjcf.coupling_fn(c["fn"], c["params"])
            dj = _jid(model, c["driver"])
            x["drv"] = (int(model.jnt_qposadr[dj]), int(model.jnt_dofadr[dj]), float(model.qpos0[model.jnt_qposadr[dj]]))
            x["fn"] = fn
            x["dfn"] = lambda q, fn=fn: (fn(q + 1e-6) - fn(q - 1e-6)) / 2e-6
        else:
            x["f"] = profile(x["d"], x["q0"])
            q, qd = x["f"](0.0)
            data.qpos[x["qadr"]] = q
            data.qvel[x["dadr"]] = qd
    for x in ids:                                   # 被带动的从动件：按主动件的初始位置、速度摆好
        if x["d"]["mode"] == "coupled":
            qa, da, _ = x["drv"]
            data.qpos[x["qadr"]] = x["fn"](data.qpos[qa])
            data.qvel[x["dadr"]] = x["dfn"](data.qpos[qa]) * data.qvel[da]
    mujoco.mj_forward(model, data)
    nsteps = round(min(float(setup.get("duration_s", 2)), MAX_DURATION_S) / dt)
    fbody = []
    for fdef in setup.get("forces") or []:
        fbody.append((_bid(model, fdef["body"]), np.asarray(fdef["force"], float), np.asarray(fdef.get("pos") or [0, 0, 0], float)))
    rec = Recorder(model, setup, ids) if record else None
    hz = min(float(setup.get("sample_hz", 100)), MAX_SAMPLE_HZ, MAX_SAMPLES / max(nsteps * dt, 1e-9))
    every = max(1, round(1 / (hz * dt)))
    anim_every = max(1, round(1 / (ANIM_HZ * dt)))
    err = 0.0

    # ADR-0136：传动件摩擦——每一步按上一步的传动约束力定主动轴的 frictionloss（MuJoCo 的摩擦约束，能停住、能自锁）
    rfr = []
    for r in setup.get("ratio_friction") or []:
        import mujoco as _mj
        eid = _mj.mj_name2id(model, _mj.mjtObj.mjOBJ_EQUALITY, r["eq"])
        dof = int(model.jnt_dofadr[_jid(model, r["inp"])])
        rfr.append((eid, dof, float(model.dof_frictionloss[dof]), r))
        # 摩擦约束缺省时间常数 0.02 s 太软：停转后会蠕动、该锁住的锁不住；与给定运动一样取 2 个步长，阻抗 0.99
        model.dof_solref[dof] = [tau_c, 1]
        model.dof_solimp[dof] = [0.99, 0.99, 0.001, 0.5, 2]

    def set_friction():
        for eid, dof, base, r in rfr:
            tc = eq_force(model, data, eid, dof)              # 传动约束作用在主动轴上的力矩（上一步）
            w = float(data.qvel[dof])
            if abs(w) > 1e-6:
                fwd = tc * w < 0                              # 约束阻碍主动轴：主动轴带着负载走（正驱）
            else:
                fwd = float(data.qfrc_actuator[dof]) * tc < 0   # 静止：电机顶着负载为正驱，否则看负载能不能反驱
            t0 = abs(tc)
            f = t0 * (1 / r["eta_f"] - 1) if fwd and r["eta_f"] > 0 else (t0 * (1 - r["eta_b"]) if not fwd else 1e9)
            model.dof_frictionloss[dof] = base + f

    def set_targets(t):
        for x in ids:
            if x["d"]["mode"] == "torque":
                data.ctrl[x["act"]] = float(x["d"]["value"])
            elif x["d"]["mode"] == "coupled":
                # 关节比例约束 y − y0 = a0 + a1·(x − x0)，在下一步的主动件位置 xn 附近线性化：y = f(xn) + f'(xn)·(x − xn)
                qa, da, x0 = x["drv"]
                xn = data.qpos[qa] + data.qvel[da] * dt
                g = x["dfn"](xn)
                model.eq_data[x["eq"], 0] = x["fn"](xn) - g * xn - x["qpos0"] + g * x0
                model.eq_data[x["eq"], 1] = g
            else:
                # 软约束对运动的目标有稳态滞后 b/k·q̇ = 2τ·q̇（阻尼比 1、阻抗恒为 0.99 时），目标值超前补上
                q, qd = x["f"](t + dt)
                model.eq_data[x["eq"], 0] = q + 2 * tau_c * qd - x["qpos0"]

    for k in range(nsteps):
        t = k * dt
        set_targets(t)
        if rfr:
            set_friction()
        data.xfrc_applied[:] = 0
        for b, F, p in fbody:
            pw = data.xpos[b] + data.xmat[b].reshape(3, 3) @ p      # 作用点在构件坐标里：转成对质心的力矩
            data.xfrc_applied[b, :3] = F
            data.xfrc_applied[b, 3:] = np.cross(pw - data.xipos[b], F)
        if rec and k % every == 0:
            rec.sample(data, t, k % anim_every == 0 or k == 0)
        mujoco.mj_step(model, data)
        if not np.all(np.isfinite(data.qpos)):
            raise SetupError(f"计算发散（第 {t:.3f} 秒）：载荷或速度太大，或者初始位置不满足约束")
        for x in ids:
            if x["d"]["mode"] == "motion":
                err = max(err, abs(data.qpos[x["qadr"]] - x["f"](t + dt)[0]))
    if rec:
        set_targets(nsteps * dt)
        rec.sample(data, nsteps * dt, True)
    return rec, err


def cycle_stats(t, tau, vel, window, w=None) -> dict:
    """工作周期 [t0, t1] 内的均方根、平均功率、正负功（问渠 CAD 0.6 细则第 5 项）。w：各点的时间权重（缺省按梯形）"""
    t0, t1 = window
    t, tau, vel = (np.asarray(x, float) for x in (t, tau, vel))
    m = (t >= t0 - 1e-9) & (t <= t1 + 1e-9)
    if m.sum() < 2:
        raise SetupError("工作周期内的记录点太少：把 sample_hz 调高")
    if w is None:
        tm = t[m]
        ww = np.gradient(tm)
    else:
        ww = np.asarray(w, float)[m]
    p = tau[m] * vel[m]
    return {"t0_s": float(t0), "t1_s": float(t1), "period_s": float(t1 - t0),
            "rms": float(np.sqrt(np.sum(ww * tau[m] ** 2) / np.sum(ww))), "power_mean_w": float(np.sum(ww * p) / np.sum(ww)),
            "work_positive_j": float(np.sum(ww * np.maximum(p, 0.0))), "work_negative_j": float(np.sum(ww * np.minimum(p, 0.0)))}


def simulate(spec, setup):
    """返回 (汇总, 曲线通道 {名: 数组}, 动画 {bodies, t, pos, quat})"""
    import time as _t
    t0 = _t.time()
    if float(setup.get("duration_s", 2)) <= 0:
        raise SetupError("仿真时长要大于 0")
    if float(setup.get("duration_s", 2)) > MAX_DURATION_S:
        raise SetupError(f"仿真时长最多 {MAX_DURATION_S:.0f} 秒")
    model, drives = build(spec, setup)
    import mujoco
    model.opt.enableflags |= int(mujoco.mjtEnableBit.mjENBL_ENERGY)
    model.opt.timestep = float(setup.get("dt") or (2e-4 if model.nv <= 12 and model.neq else 5e-4))
    rec, err = _run(model, setup, drives)
    ch = rec.channels()
    summ = {"duration_s": float(setup.get("duration_s", 2)), "timestep_s": float(model.opt.timestep),
            "samples": len(ch["t"]), "seconds": round(_t.time() - t0, 2), "tracking_error_max": err,
            "drives": [], "peaks": {}}
    settled = settled_mask(ch["t"], drives, float(model.opt.timestep))
    summ["settle_window_s"] = SETTLE_TAUS * tau_of(float(model.opt.timestep))
    for d in drives:
        j = d["joint"]
        tau, qd = ch["drive." + j], ch["qd." + j]
        p = tau * qd
        summ["drives"].append({"joint": j, "kind": d["kind"], "peak": float(np.max(np.abs(tau))), "rms": float(np.sqrt(np.mean(tau ** 2))),
                               "peak_settled": float(np.max(np.abs(tau[settled]))) if settled.any() else None,
                               # 线索第 9 条：剔除加速度突变后的软约束过冲；force_solver = "soft"（录制回放）时照旧取原始值
                               "speed_max": float(np.max(np.abs(qd[settled]))) if settled.any() and setup.get("exact_inverse")
                               else float(np.max(np.abs(qd))),
                               "speed_max_raw": float(np.max(np.abs(qd))), "power_peak": float(np.max(np.abs(p))),
                               "power_mean": float(np.mean(p)), "inertia_max": float(np.max(ch["inertia." + j]))})
    exact = _exact_inverse(model, drives, setup, ch) if setup.get("exact_inverse") else None
    if exact:
        # 线索第 19 条：全部关节都是给定运动的开链，驱动力矩改用沿给定轨迹的精确逆动力学（mj_inverse，解析的位置、速度、
        # 加速度），不再受软约束在加速度跳变处的过冲影响；记录曲线上的驱动力矩也换成精确值（t = 0 不再是约束建立时的值）
        for dd in summ["drives"]:
            dd.update(exact["stats"][dd["joint"]])
        for j, v in exact["series"].items():
            ch["drive." + j] = v
        summ["exact_inverse"] = {"grid_s": exact["grid_s"]}
    if setup.get("cycle"):
        for dd in summ["drives"]:
            j = dd["joint"]
            dd["cycle"] = (exact["cycle"][j] if exact else
                           cycle_stats(ch["t"], ch["drive." + j], ch["qd." + j], setup["cycle"]))
    for name, v in ch.items():
        if name != "t":
            i = int(np.argmax(np.abs(v)))
            summ["peaks"][name] = {"max_abs": float(abs(v[i])), "at_s": float(ch["t"][i]), "rms": float(np.sqrt(np.mean(v ** 2)))}
    return summ, ch, rec.animation()


def _exact_inverse(model, drives, setup, ch):
    """全部自由度都由给定运动驱动、没有闭环 / 耦合 / 外力 / 摩擦 / 碰撞的开链：沿解析轨迹做逆动力学。
    密网格（避开加速度跳变点，跳变点两侧各补一点）上统计峰值、均方根、功率；返回 None 表示不适用"""
    import mujoco

    if not drives or any(d["mode"] != "motion" for d in drives) or setup.get("forces") or setup.get("friction"):
        return None
    if model.nv != len(drives) or model.neq != len(drives) or not model.opt.disableflags & int(mujoco.mjtDisableBit.mjDSBL_CONTACT):
        return None
    data = mujoco.MjData(model)
    _initial(model, data, setup, drives)
    ids = _ids(model, drives)
    if sorted(x["dadr"] for x in ids) != list(range(model.nv)):
        return None
    for x in ids:
        x["f"] = profile(x["d"], float(data.qpos[x["qadr"]]))
    data.eq_active[:] = 0
    dur = float(ch["t"][-1])
    h = max(1e-4, dur / 200000)
    grid = np.arange(h / 2, dur, h)
    br = sorted({b for x in ids for b in switch_times(x["d"]) if 0 <= b <= dur})
    grid = np.unique(np.concatenate([grid, [0.0, dur], [b - 1e-7 for b in br if b > 0], [b + 1e-7 for b in br if b < dur]]))

    def state(t):
        for x in ids:
            q, qd = x["f"](t)
            e = 1e-6
            data.qpos[x["qadr"]], data.qvel[x["dadr"]] = q, qd
            # 加速度：同一侧的差分（跳变点两侧各取一侧）
            data.qacc[x["dadr"]] = (x["f"](t + e)[1] - qd) / e if t + e <= dur else (qd - x["f"](t - e)[1]) / e
        mujoco.mj_inverse(model, data)
        return np.array([data.qfrc_inverse[x["dadr"]] for x in ids]), np.array([data.qvel[x["dadr"]] for x in ids])

    tau = np.empty((len(grid), len(ids)))
    vel = np.empty_like(tau)
    for k, t in enumerate(grid):
        tau[k], vel[k] = state(t)
    stats, series = {}, {}
    w = np.gradient(grid)
    for i, x in enumerate(ids):
        p = tau[:, i] * vel[:, i]
        k = int(np.argmax(np.abs(tau[:, i])))
        stats[x["d"]["joint"]] = {"peak": float(abs(tau[k, i])), "peak_at_s": float(grid[k]), "peak_settled": float(abs(tau[k, i])),
                                  "rms": float(np.sqrt(np.sum(w * tau[:, i] ** 2) / np.sum(w))),
                                  "speed_max": float(np.max(np.abs(vel[:, i]))), "power_peak": float(np.max(np.abs(p))),
                                  "power_mean": float(np.sum(w * p) / np.sum(w))}
    cyc = ({x["d"]["joint"]: cycle_stats(grid, tau[:, i], vel[:, i], setup["cycle"], w) for i, x in enumerate(ids)}
           if setup.get("cycle") else None)
    ts = np.asarray(ch["t"], float)
    st = np.array([state(min(max(t, 0.0), dur))[0] for t in ts])
    for i, x in enumerate(ids):
        series[x["d"]["joint"]] = st[:, i]
    return {"stats": stats, "series": series, "grid_s": h, "cycle": cyc}


SETTLE_TAUS = 8.0              # 加速度突变后跳过几个约束时间常数再取“稳定峰值”


def tau_of(dt: float) -> float:
    """给定运动的约束时间常数（同 _run）"""
    return max(2 * dt, 1e-3)


def switch_times(d) -> list[float]:
    """点到点 / 多段路径驱动的加速度突变时刻（梯形速度：开始、加速完、开始减速、停下）"""
    if d["kind"] in ("speed", "sine"):
        return [0.0]          # 线索第 9 条：匀速 / 正弦驱动在 t = 0 从约束建立起步，起步段同样有软约束过冲
    segs = [d] if d["kind"] == "move" else d.get("segments") or [] if d["kind"] == "path" else []
    out = []
    for g in segs:
        t0, t1 = float(g.get("t0", 0)), float(g["t1"])
        ta = min(max(float(g.get("accel", 0.25)), 0.01), 0.5) * (t1 - t0)
        out += [t0, t0 + ta, t1 - ta, t1]
    return out


def settled_mask(t, drives, dt: float):
    """理想梯形速度曲线的加加速度无限大：软约束在每个加速度突变处有约 13% 的过冲（临界阻尼的 PD 跟踪对加速度阶跃的响应，
    与步长无关），持续几个时间常数。真实伺服的加加速度有限，没有这个尖峰。突变后 SETTLE_TAUS 个时间常数内的点不计入稳定峰值"""
    t = np.asarray(t, float)
    keep = np.ones(len(t), bool)
    w = SETTLE_TAUS * tau_of(dt)
    for d in drives:
        for ts in switch_times(d):
            keep &= ~((t >= ts - dt) & (t <= ts + w))
    return keep


def _full_mass(m, data):
    """稠密质量矩阵（MuJoCo 3.3 前后 mj_fullM 的参数顺序不同）。"""
    import mujoco

    full = np.zeros((m.nv, m.nv))
    try:
        mujoco.mj_fullM(m, data, full)
    except TypeError:
        mujoco.mj_fullM(m, full, data.qM)
    return full


class Recorder:
    def __init__(self, model, setup, ids):
        import mujoco
        self.m = model
        self.ids = ids
        self.rows = []
        self.anim_t, self.anim_pos, self.anim_quat = [], [], []
        self.joints = [j for j in range(model.njnt) if model.jnt_type[j] in (2, 3)]
        self.jname = [mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, j) for j in self.joints]
        self.bodies = list(range(1, model.nbody))
        self.bname = [mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, b) or f"body{b}" for b in self.bodies]
        self.sites = [s for s in range(model.nsite) if (mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_SITE, s) or "").startswith("wq_pt_")]
        self.pnames = [(setup.get("points") or [])[int(mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_SITE, s)[6:])].get("name")
                       or f"P{i + 1}" for i, s in enumerate(self.sites)]
        self.names = None

    def sample(self, data, t, anim):
        import mujoco
        m = self.m
        mujoco.mj_forward(m, data)
        mujoco.mj_rnePostConstraint(m, data)
        row = [t]
        for j in self.joints:
            qa, da = m.jnt_qposadr[j], m.jnt_dofadr[j]
            row += [data.qpos[qa], data.qvel[da], data.qacc[da]]
        for x in self.ids:
            row.append(drive_force(m, data, x))
        for b in self.bodies:
            # cfrc_int：父构件作用在本构件上的力，[力矩; 力]，参考点是所在树根的子树质心
            c = data.subtree_com[m.body_rootid[b]]
            tq, f = data.cfrc_int[b, :3], data.cfrc_int[b, 3:]
            j = m.body_jntadr[b]
            # 力矩参考点：关节中心，取构件上随它一起动的点（移动关节的 xanchor 停在零位，不随滑台走）
            p = data.xpos[b] + data.xmat[b].reshape(3, 3) @ m.jnt_pos[j] if j >= 0 else data.xpos[b]
            mo = tq - np.cross(p - c, f)
            row += [f[0], f[1], f[2], np.linalg.norm(f), mo[0], mo[1], mo[2], np.linalg.norm(mo)]
        for s in self.sites:
            row += list(data.site_xpos[s])
        if self.ids:
            full = _full_mass(m, data)
            row += [full[x["dadr"], x["dadr"]] for x in self.ids]
        row.append(float(data.energy[0] + data.energy[1]))     # 机械能（势能含重力、弹簧；线索第 8 条的能量平衡用）
        self.rows.append(row)
        if anim:
            self.anim_t.append(t)
            self.anim_pos.append(np.array(data.xpos[1:], float))
            self.anim_quat.append(np.array(data.xquat[1:], float))

    def channels(self):
        names = ["t"]
        for n in self.jname:
            names += ["q." + n, "qd." + n, "qdd." + n]
        names += ["drive." + x["d"]["joint"] for x in self.ids]
        for n in self.bname:
            names += [f"rf.{n}.{a}" for a in ("x", "y", "z", "abs")] + [f"rm.{n}.{a}" for a in ("x", "y", "z", "abs")]
        for n in self.pnames:
            names += [f"pt.{n}.{a}" for a in ("x", "y", "z")]
        names += ["inertia." + x["d"]["joint"] for x in self.ids]
        names += ["energy"]
        arr = np.array(self.rows, float)
        out = {n: arr[:, i] for i, n in enumerate(names)}
        if len(arr) > 1:                                  # t = 0 那一刻的加速度是约束建立时的值，不是运动的加速度：用下一点代替
            for n, v in out.items():
                if n.startswith("qdd."):
                    v[0] = v[1]
        return out

    def animation(self):
        return {"bodies": self.bname, "t": np.array(self.anim_t, float), "pos": np.array(self.anim_pos, float),
                "quat": np.array(self.anim_quat, float)}


# ---------------------------------------------------------------- 手算对照（测试与报告用）
def gravity_torques(model, qpos, g=9.81):
    """独立于动力学求解的几何算法：每个转动关节的重力矩 τ = Σ_下游构件 (质心 − 关节点) × m·g · 轴向。
    驱动要提供的力矩 = −τ"""
    import mujoco
    data = mujoco.MjData(model)
    data.qpos[:] = qpos
    mujoco.mj_kinematics(model, data)
    mujoco.mj_comPos(model, data)
    out = {}
    for j in range(model.njnt):
        if model.jnt_type[j] != 3:
            continue
        b0 = model.jnt_bodyid[j]
        sub = [b for b in range(model.nbody) if _is_descendant(model, b, b0)]
        p, a = data.xanchor[j], data.xaxis[j]
        tq = sum(np.cross(data.xipos[b] - p, np.array([0, 0, -g]) * model.body_mass[b]) for b in sub)
        out[mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, j)] = float(np.dot(tq, a))
    return out


def _is_descendant(model, b, anc):
    while b > 0:
        if b == anc:
            return True
        b = model.body_parentid[b]
    return anc == 0
