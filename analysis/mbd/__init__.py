"""运动学 · 多体动力学（ADR-0056，M10 第二步）：机构与机械臂在给定运动下各关节需要的力矩、转速、功率。

设置（对外单位：长度 mm、角度 °、时间 s、质量 kg、力 N、力矩 N·m、转速 rpm）：
  model:
    {"kind": "mechanism", "id": "C-LNK-SLIDER", "params": {...}}   常用机构（参数为米，见 mechanisms.DEFAULTS）
    {"kind": "arm", "base_height_mm", "links": [{"length_mm", "mass_kg"}], "joint_masses_kg": [...], "payload_kg"}
    {"kind": "mjcf", "xml": "<mujoco>…</mujoco>"}                   自带模型（SI 单位）
  duration_s（≤ 60）、gravity（缺省 true）、sample_hz（≤ 5000，记录点数 ≤ 20000；高速机构每转要几十个点）
  initial: {关节: 初值}（转动关节 °，移动关节 mm）
  drives: [{"joint", "kind": "move", "to", "t0_s", "t1_s", "accel_ratio"}    点到点（梯形速度，加减速各占 accel_ratio）
           {"joint", "kind": "speed", "value"}（转动 rpm，移动 mm/s）、{"joint", "kind": "sine", "amp", "freq_hz"}、
           {"joint", "kind": "hold"}、{"joint", "kind": "torque", "value"}（N·m 或 N）、
           {"joint", "kind": "path", "segments": [{"to", "t0_s", "t1_s", "accel_ratio"}, …]}  多段点到点（取—放节拍，ADR-0115 44.5.5）]
  payloads: [{"body", "mass_kg", "pos_mm"}]、forces: [{"body", "force_n": [x, y, z], "pos_mm"}]
  force_solver: "inverse"（缺省，全给定运动的开链用精确逆动力学）或 "soft"（照旧取软约束的力，录制回放用）
  armature: {关节: kg·m²}  驱动侧惯量 (J_m + J_in)·i²，折算到关节上（ADR-0134）
  transmission: 传动件摩擦（常用机构的丝杠、蜗杆、齿轮系、减速器、带，ADR-0136）：
    丝杠 {"friction_coefficient", "thread_angle_deg", "pitch_diameter_mm"}、蜗杆 {"friction_coefficient", "pressure_angle_deg"}、
    齿轮系 / 减速器 / 带 {"efficiency"}（每对啮合）；摩擦力矩随传动力变，正驱、反驱效率不同，反驱效率 ≤ 0 时自锁
  duty_cycle: {"period_s", "t0_s"（缺省 0）}  工作周期（问渠 CAD 0.6 细则第 5 项，线索第 20 条）：各段运动、停留用 path 驱动写出，
    均方根、平均功率、正负功按 [t0, t0 + period] 这一个周期算，选型需求的连续扭矩取周期均方根；周期要落在仿真时长内
  reactions: [构件名]  要输出关节反力的构件（父构件作用在它上的力与力矩，世界坐标，力矩对它的关节中心）

结果 data：
  drives: 每个驱动的峰值、均方根（N·m 或 N）、给了 duty_cycle 时的 cycle {t0_s, t1_s, period_s, rms, power_mean_w,
          work_positive_j, work_negative_j（负功：负载倒拖电机、可回馈的能量）}、稳定峰值 peak_settled（去掉加速度突变后 settle_window_s 内的软约束过冲）、最高转速（rpm 或 mm/s）、峰值与平均功率（W）、最大等效惯量（kg·m²）
  series: 时间与各驱动关节的位置、速度、驱动力矩（按 sample_hz 记录）
  static: 机械臂初始姿态的重力矩（几何算法，与动力学求解独立，用于核对）
  reactions: {构件: {"force_n": {x, y, z}, "moment_nm": {x, y, z}（按 series 的时间点）, "max_abs": {fx…mz}（全部计算点）, "max_abs_settled"（同 peak_settled）}}
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping

from analysis.common import result

MODULE = {
    "id": "mbd", "name": "运动学 · 多体动力学", "version": "1",
    "description": "机构与机械臂在给定运动下的关节力矩、转速、功率；结果可直接生成选型需求",
    "python": ["mujoco", "numpy"], "solvers": [], "install": '安装：pip install -e ".[mbd]"（FreeCAD 中用 FreeCAD 自带的 Python 安装）',
}
COUPLING_DEV_MM = 1.0      # 传动比约束（丝杠等移动输出）允许的最大偏差
COUPLING_DEV_DEG = 1.0     # 转动输出（齿轮、蜗轮、带轮）允许的最大偏差
LIMITATIONS = ["刚体动力学：构件不变形，关节无间隙", "给定运动的驱动按理想伺服（跟踪误差见 tracking_error）",
               "机械臂模型为参数化串联臂：杆为均布质量，关节模组为集中质量；质量由使用者给出"]
RPM = 60 / (2 * math.pi)


class SetupError(ValueError):
    pass


def _spec(model: Mapping):
    from analysis.mbd import arm, core, mechanisms

    kind = model.get("kind") if isinstance(model, Mapping) else None
    if kind == "mechanism":
        mid = model.get("id")
        try:
            return core.load_spec(xml=mechanisms.mjcf(mid, model.get("params"))), mid
        except ValueError as exc:
            raise SetupError(str(exc)) from exc
    if kind == "arm":
        try:
            return core.load_spec(xml=arm.mjcf(model)), None
        except arm.ArmError as exc:
            raise SetupError(str(exc)) from exc
    if kind == "mjcf":
        if not isinstance(model.get("xml"), str) or "<mujoco" not in model["xml"]:
            raise SetupError("mjcf 模型须给 xml 文字")
        return core.load_spec(xml=model["xml"]), None
    raise SetupError("model.kind 须为 mechanism、arm 或 mjcf")


def _slide_joints(spec) -> set[str]:
    import mujoco

    return {j.name for j in spec.joints if j.type == mujoco.mjtJoint.mjJNT_SLIDE}


def _internal(setup: Mapping, slides: set[str]) -> dict:
    """对外单位 → 内部 SI。"""
    def ang(j, v):
        return float(v) / 1000 if j in slides else math.radians(float(v))

    def vel(j, v):  # rpm 或 mm/s
        return float(v) / 1000 if j in slides else float(v) / RPM

    s: dict = {"duration_s": float(setup.get("duration_s", 2)), "gravity": bool(setup.get("gravity", True)),
               "sample_hz": float(setup.get("sample_hz", 100))}
    s["initial"] = {j: ang(j, v) for j, v in (setup.get("initial") or {}).items()}
    drives = []
    for d in setup.get("drives") or []:
        j, k = d.get("joint"), d.get("kind")
        if k == "move":
            drives.append({"joint": j, "kind": "move", "to": ang(j, d["to"]), "t0": float(d.get("t0_s", 0)),
                           "t1": float(d["t1_s"]), "accel": float(d.get("accel_ratio", 0.25))})
        elif k == "speed":
            drives.append({"joint": j, "kind": "speed", "value": vel(j, d["value"])})
        elif k == "sine":
            drives.append({"joint": j, "kind": "sine", "amp": ang(j, d["amp"]), "freq": float(d["freq_hz"])})
        elif k == "path":
            drives.append({"joint": j, "kind": "path", "segments": [
                {"to": ang(j, g["to"]), "t0": float(g["t0_s"]), "t1": float(g["t1_s"]), "accel": float(g.get("accel_ratio", 0.25))}
                for g in d.get("segments") or []]})
        elif k in ("hold", "torque"):
            drives.append({"joint": j, "kind": k, **({"value": float(d["value"])} if k == "torque" else {})})
        elif k == "table":
            drives.append({"joint": j, "kind": "table", "t": [float(x) for x in d["t_s"]], "q": [ang(j, v) for v in d["q"]]})
        else:
            raise SetupError(f"不认识的驱动方式：{k!r}")
    s["drives"] = drives
    s["payloads"] = [{"body": p["body"], "mass": float(p["mass_kg"]), "pos": [x / 1000 for x in p.get("pos_mm") or [0, 0, 0]]}
                     for p in setup.get("payloads") or []]
    s["forces"] = [{"body": f["body"], "force": [float(x) for x in f["force_n"]],
                    "pos": [x / 1000 for x in f.get("pos_mm") or [0, 0, 0]]} for f in setup.get("forces") or []]
    if setup.get("friction"):
        s["friction"] = dict(setup["friction"])
    if setup.get("armature"):
        s["armature"] = {j: float(v) for j, v in setup["armature"].items()}
    if setup.get("transmission"):
        s["transmission"] = dict(setup["transmission"])
    if setup.get("duty_cycle"):
        dc = setup["duty_cycle"]
        t0, period = float(dc.get("t0_s", 0)), float(dc["period_s"])
        if period <= 0 or t0 < 0:
            raise SetupError("duty_cycle 的周期要大于 0、起点不能为负")
        if t0 + period > s["duration_s"] + 1e-9:
            raise SetupError(f"工作周期 {t0:g}–{t0 + period:g} s 超出仿真时长 {s['duration_s']:g} s")
        s["cycle"] = (t0, t0 + period)
    if setup.get("timestep_s"):
        # 线索第 25 条（问渠 CAD 0.5 细则 A2-10）：原来对外不接受步长，做不了步长核查
        s["dt"] = float(setup["timestep_s"])
    return s


def _downsample(xs, n=600):
    step = max(1, len(xs) // n)
    return [float(x) for x in xs[::step]]


def needs(setup: Mapping) -> list[str]:
    """新写法（ADR-0097：setup = {"model": mbd-model/1 模型}）只要 numpy、scipy；旧写法要 mujoco"""
    if _is_model(setup):
        return ["numpy", "scipy"]
    return MODULE["python"]


def _is_model(setup) -> bool:
    m = setup.get("model") if isinstance(setup, Mapping) else None
    return isinstance(m, Mapping) and m.get("format") == "mbd-model/1"


def _run_model(setup: Mapping) -> dict:
    """ADR-0097：模型（schema/mbd-model.schema.json）→ 自写的精确求解器（analysis/mbd/dae）"""
    import scipy

    from analysis.mbd.dae import model as dmodel
    from analysis.mbd.dae import run as drun
    from analysis.mbd.dae import solve as dsolve

    t0 = time.time()
    try:
        data, messages = drun.run_model(setup["model"])
    except (dmodel.ModelError, dsolve.SolveError) as exc:
        return result.failed("mbd", MODULE["version"], setup, f"模型或计算有误：{exc}")
    lim = ["刚体：构件不变形（柔性体在 ADR-0097 D6）；梁、衬套是构件之间的线性弹性连接",
           "运动副摩擦、接触摩擦用速度光滑过渡的库仑模型，静平衡不计摩擦",
           "接触几何只支持 ADR-0097 补充五列出的配对；网格只能是凸体；齿轮只有直齿外啮合",
           "删掉的冗余约束方向上，运动副反力不唯一（与 ADAMS 相同），这些运动副的反力标为不完整"]
    return result.make("mbd", MODULE["version"], setup, data, limitations=lim, messages=messages,
                       solver={"name": "问渠多体求解器（绝对坐标 + 坐标分块，ADR-0097 D1；scipy 积分器）",
                               "version": scipy.__version__}, elapsed_s=time.time() - t0)


def _cartesian(setup: dict) -> tuple[dict, dict | None]:
    """ADR-0148：DH / POE 臂的末端直线驱动 {"kind": "cartesian_line", "to": {...}, "t0_s", "t1_s", "damping"?}
    → 各关节的轨迹表（阻尼最小二乘逐步解出）；返回改写后的设置与路径摘要"""
    import numpy as np

    from analysis.mbd import arm, arm_dh

    model = setup.get("model") or {}
    lines = [d for d in setup.get("drives") or [] if d.get("kind") == "cartesian_line"]
    if not lines:
        return setup, None
    if model.get("kind") != "arm" or not ("dh" in model or "poe" in model):
        raise SetupError("末端直线 cartesian_line 只用于按 DH / POE 描述的臂")
    if len(lines) > 1:
        raise SetupError("一次只能有一段末端直线")
    d = lines[0]
    names = arm.joint_names(model)
    init = setup.get("initial") or {}
    q0 = np.radians([float(init.get(j, 0.0)) for j in names])
    t0, t1 = float(d.get("t0_s", 0.0)), float(d["t1_s"])
    tr = arm_dh.track_line(model, q0, d.get("to") or {}, t1 - t0, damping=float(d.get("damping", 0.1)))
    drives = [x for x in setup.get("drives") or [] if x.get("kind") != "cartesian_line" and x.get("joint") not in names]
    for k, j in enumerate(names):
        drives.append({"joint": j, "kind": "table", "t_s": (tr["t_s"] + t0).tolist(), "q": np.degrees(tr["q_rad"][:, k]).tolist()})
    summary = {k: tr[k] for k in ("qd_max_rad_s", "qd_max_joint", "tool_error_max_mm", "distance_mm", "rotation_deg", "sigma_min", "damping")}
    return dict(setup, drives=drives), summary


def _arm_kinematics(model, series, names) -> tuple[dict, list[str]]:
    """ADR-0148：沿运动的工具点雅可比最小奇异值、可操作度与奇异提示"""
    import numpy as np

    from analysis.mbd import arm_dh

    ts = series.get("t_s") or []
    worst = None
    manip = []
    for k, t in enumerate(ts):
        q = np.radians([series[j]["q"][k] for j in names])
        s = arm_dh.singularity(model, q)
        manip.append(s["manipulability"])
        if worst is None or s["sigma_rel"] < worst[1]["sigma_rel"]:
            worst = (t, s, q)
    if worst is None:
        return {}, []
    t, s, q = worst
    out = {"sigma_min": s["sigma_min"], "sigma_rel_min": s["sigma_rel"], "at_s": float(t),
           "manipulability_min": min(m for m in manip if m is not None) if any(m is not None for m in manip) else None,
           "pose_deg": {j: float(np.degrees(x)) for j, x in zip(names, q, strict=True)}, "kind": s["kind"]}
    msgs = []
    if s["kind"]:
        msgs.append(f"运动中接近奇异：t ≈ {t:.3g} s，工具点雅可比最小奇异值只有最大值的 {s['sigma_rel']:.2g}（{s['kind']}）。"
                    "这附近关节速度会很大，末端走直线时请用阻尼最小二乘（cartesian_line 的 damping）或绕开这个姿态")
    return out, msgs


def run(setup: dict) -> dict:
    if _is_model(setup):
        return _run_model(setup)
    from analysis.mbd import core, mechanisms

    t0 = time.time()
    cart = None
    try:
        setup, cart = _cartesian(setup)
        spec, mid = _spec(setup.get("model") or {})
        slides = _slide_joints(spec)
        internal = _internal(setup, slides)
        mj_note = None
        if (setup.get("model") or {}).get("kind") == "mjcf":
            internal["model_gravity"] = True
            mj_note = _mjcf_note(spec, setup)
        # 线索第 19 条：全给定运动的开链用精确逆动力学（core 缺省不开，joint_loads 照旧）；force_solver = "soft" 时照旧用软约束的值
        internal["exact_inverse"] = setup.get("force_solver", "inverse") != "soft"
        loop_tau = None
        if mid is not None:
            given = (setup.get("model") or {}).get("params")
            internal = mechanisms.prepare_setup(mid, given, internal)
            if mid in mechanisms.LOOP_MIDS:
                # 线索第 23 条：闭环软约束的 τ 按驱动转速选，闭合点拉开不超过最短构件的 0.1 %
                loop_tau, h = mechanisms.loop_tau(mid, given, _drive_speed_max(internal, mechanisms.DRIVER[mid]))
                spec = core.load_spec(xml=mechanisms.mjcf(mid, given, loop_tau_s=loop_tau, timestep_s=h))
                internal["dt"] = min(float(internal.get("dt") or h), h)
        spec0 = spec.copy() if setup.get("step_check") else None      # simulate 会往 spec 里加约束，对照要用干净的
        summ, ch, _anim = core.simulate(spec, internal)
        dae, dae_ratio = None, None
        if mid is not None:
            go, dae_ratio = mechanisms.dae_route(mid, internal, summ["timestep_s"], _drive_speed_max(internal, mechanisms.DRIVER[mid]))
            if go and not setup.get("reactions"):
                dae = _dae_drive(mid, (setup.get("model") or {}).get("params"), internal, ch)
    except (SetupError, core.SetupError, KeyError, TypeError, ValueError) as exc:
        return result.failed("mbd", MODULE["version"], setup, f"设置有误：{exc}")
    drives, series = [], {"t_s": _downsample(ch["t"])}
    for d in summ["drives"]:
        j, slide = d["joint"], d["joint"] in slides
        drives.append({
            "joint": j, "kind": d["kind"], "unit_force": "N" if slide else "N·m",
            "peak": d["peak"], "rms": d["rms"], "peak_settled": d["peak_settled"],
            "speed_max": d["speed_max"] * (1000 if slide else RPM), "unit_speed": "mm/s" if slide else "rpm",
            **({"speed_max_raw": d["speed_max_raw"] * (1000 if slide else RPM)} if "speed_max_raw" in d else {}),
            "power_peak_w": d["power_peak"], "power_mean_w": d["power_mean"], "inertia_max_kgm2": d["inertia_max"],
            **({"peak_at_s": d["peak_at_s"]} if "peak_at_s" in d else {}),
            **({"cycle": d["cycle"]} if "cycle" in d else {})})
        k = 1000 if slide else 180 / math.pi
        series[j] = {"q": _downsample(ch["q." + j] * k), "speed": _downsample(ch["qd." + j] * (1000 if slide else RPM)),
                     "drive": _downsample(ch["drive." + j])}
        if slide:
            series[j]["accel"] = _downsample(ch["qdd." + j] * 1000)
    if dae is not None:
        # 线索第 71 条：一转时间只有给定运动约束时间常数的几十倍时，MuJoCo 的软约束跟不上（平缝机 5000 rpm 峰值 +49 %、
        # 恒速一转平均功率 367 W），主动件的力矩、功率改用 DAE 内核的精确值，MuJoCo 只出动画和其余关节的运动
        drv = mechanisms.DRIVER[mid]
        d0 = next(x for x in drives if x["joint"] == drv)
        d0.update(dae["stats"])
        series[drv].update(dae["series"])
        series["t_s"] = dae["series_t"]
    data = {"drives": drives, "series": series, "tracking_error": summ["tracking_error_max"],
            "tracking_error_note": "只是给定运动关节的离散跟踪误差（rad）：不含闭环软约束的拉开量，也不说明驱动力矩准不准",
            "timestep_s": summ["timestep_s"], "settle_window_s": summ["settle_window_s"]}
    if setup.get("step_check"):
        data["step_check"] = _step_check(spec0, internal, summ)
    reactions, keep = {}, core.settled_mask(ch["t"], internal.get("drives") or [], summ["timestep_s"])
    for b in setup.get("reactions") or []:
        if f"rf.{b}.x" not in ch:
            return result.failed("mbd", MODULE["version"], setup, f"设置有误：模型里没有构件“{b}”，输出不了反力")
        reactions[b] = {"force_n": {a: _downsample(ch[f"rf.{b}.{a}"]) for a in "xyz"},
                        "moment_nm": {a: _downsample(ch[f"rm.{b}.{a}"]) for a in "xyz"},
                        "max_abs": {**{f"f{a}": float(abs(ch[f"rf.{b}.{a}"]).max()) for a in "xyz"},
                                    **{f"m{a}": float(abs(ch[f"rm.{b}.{a}"]).max()) for a in "xyz"}},
                        "max_abs_settled": {**{f"f{a}": float(abs(ch[f"rf.{b}.{a}"][keep]).max()) for a in "xyz"},
                                            **{f"m{a}": float(abs(ch[f"rm.{b}.{a}"][keep]).max()) for a in "xyz"}}
                        if keep.any() else None}
    if reactions:
        data["reactions"] = reactions
    # 传动比耦合的实际偏差（问渠 CAD 0.3.6 细则 C2）：从动 − k × 主动，全程最大值；超限就不给结果——约束没守住时力矩看着对、位置是错的
    over = []
    if mid is not None:
        devs = []
        for out, inp, k in mechanisms.ratio_couplings(mid, mechanisms.params(mid, (setup.get("model") or {}).get("params"))):
            v = float(abs(ch["q." + out] - k * ch["q." + inp]).max())
            slide = out in slides
            val, unit, lim = (v * 1000, "mm", COUPLING_DEV_MM) if slide else (math.degrees(v), "°", COUPLING_DEV_DEG)
            devs.append({"follower": out, "driver": inp, "ratio": k, "max_dev": round(val, 6), "unit": unit, "limit": lim})
            if val > lim:
                over.append(f"{out} 与 {inp} 的传动比约束最大偏差 {val:.3g} {unit}，超过 {lim:g} {unit}")
        if devs:
            data["coupling_max_dev"] = devs
    messages, lims = [], list(LIMITATIONS)
    if mid is not None and mechanisms.ratio_couplings(mid, mechanisms.params(mid, (setup.get("model") or {}).get("params"))):
        rf = internal.get("ratio_friction")
        if rf:
            # ADR-0136（线索第 36 条）：正驱、反驱效率与是否自锁
            data["transmission"] = [{"driver": r["inp"], "follower": r["out"], "efficiency_forward": round(r["eta_f"], 6),
                                     "efficiency_back": round(r["eta_b"], 6), "self_locking": r["eta_b"] <= 0,
                                     **({"lead_angle_deg": round(math.degrees(r["lead_angle"]), 6),
                                         "friction_angle_deg": round(math.degrees(r["friction_angle"]), 6)}
                                        if r["lead_angle"] is not None else {})} for r in rf]
            lims.append("传动件摩擦按斜面模型（螺旋）或每对啮合的常值效率（齿轮、带）算，摩擦力矩与传动力成正比，"
                        "放在主动轴上；不计搅油、密封等与载荷无关的损失")
        else:
            messages.append("传动件按无损可逆算（效率 1、负载能反驱）：没给 transmission（丝杠、蜗杆给摩擦系数和牙型角 / 压力角，"
                            "齿轮、带给每对啮合效率），驱动力矩偏小、断电后会被负载倒拖")
    if mid in mechanisms.LOOP_MIDS:
        given = (setup.get("model") or {}).get("params")
        names = [j for j in ("crank", "coupler", "rocker", "rod", "slider") if "q." + j in ch]
        gap = mechanisms.loop_gap(mid, given, {j: ch["q." + j] for j in names})
        k = int(gap.argmax())
        lim_mm = mechanisms.LOOP_GAP_REL * min(mechanisms._links(mid, mechanisms.params(mid, given))) * 1000
        data["loop"] = {"max_gap_mm": round(float(gap[k]) * 1000, 6), "t_s": round(float(ch["t"][k]), 6),
                        "limit_mm": lim_mm, "tau_s": loop_tau}
        lims.append("闭环（连杆与摇杆 / 滑块的连接）是软约束：闭合点会拉开约 τ² × 闭合点向心加速度，"
                    f"τ 按驱动转速自动选（本次 {loop_tau * 1000:.3g} ms），实际最大拉开见 data.loop")
        if gap[k] * 1000 > lim_mm:
            messages.append("闭环拉开 {:.3g} mm（t = {:.3g} s），超过最短构件的 0.1 %（{:.3g} mm）："
                            "驱动力矩和铰链反力的误差可能超过 1 %；可加密时间步，或改用 DAE 内核（model 格式）".format(
                                gap[k] * 1000, ch["t"][k], lim_mm))
    if summ.get("exact_inverse"):
        data["force_solver"] = {"name": "inverse", "grid_s": summ["exact_inverse"]["grid_s"], "sample_hz": internal["sample_hz"]}
        lims.append("各关节都是给定运动的开链：驱动力矩、功率按给定轨迹的精确逆动力学算（网格 {:.3g} ms，加速度跳变点两侧都取），"
                    "与记录频率无关；峰值时刻见 peak_at_s".format(summ["exact_inverse"]["grid_s"] * 1000))
    if dae is not None:
        data["force_solver"] = {"driver": mechanisms.DRIVER[mid], "name": "DAE", "rev_over_tau": round(dae_ratio, 3)}
        lims.append("主动件的驱动力矩、功率由 DAE 内核按给定运动精确算出（一转时间只有给定运动约束时间常数的 "
                    f"{dae_ratio:.3g} 倍，MuJoCo 软约束跟不上）；动画和其余关节的运动仍来自 MuJoCo")
    else:
        messages += _loop_checks(mid, internal, data, setup)
    sc = data.get("step_check")
    if sc:
        messages.append("步长减半对照：步长 {:.3g} ms → {:.3g} ms，驱动峰值、均方根最大变化 {:.2%}（{}）".format(
            sc["timestep_s"] * 1000, sc["half_timestep_s"] * 1000, sc["max_rel_change"],
            "步长够细" if sc["status"] == "pass" else f"超过 {STEP_CHECK_REL:.0%}，请减小 timestep_s 再算"))


    if mid == "C-RAT-RATCHET":
        ri = _ratchet_impacts((setup.get("model") or {}).get("params"), internal, ch, summ)
        if ri:
            data["ratchet_impacts"] = ri
            messages.append("棘轮每次啮合是速度跳变（碰撞）：棘轮的耦合力矩峰值 {:.3g} N·m 由给定运动约束的时间常数（约 {:.3g} ms）决定，"
                            "不是真实的撞击力，不可信；每次啮合的冲量 J·Δω ≈ {:.4g} N·m·s（可用）。"
                            "要撞击力请改用接触模型（DAE 内核的 contacts）".format(
                                ri["peak_n_m"], ri["tau_s"] * 1000, ri["impulse_n_m_s"]))
    if mj_note:
        messages.append(mj_note)
    if mid in mechanisms.LOOP_MIDS and not setup.get("payloads"):
        # 线索第 72 条：单自由度闭环机构的等效惯量按 J(θ) = 2T/θ̇² 一转统计（原来取锁住其他关节的对角元，平缝机偏大 4.8 倍）
        ji = mechanisms.loop_inertia(mid, (setup.get("model") or {}).get("params"))
        d0 = next((x for x in drives if x["joint"] == mechanisms.DRIVER[mid]), None)
        if ji and d0 is not None:
            d0.update(inertia_max_kgm2=ji["max"], inertia_min_kgm2=ji["min"], inertia_mean_kgm2=ji["mean"],
                      inertia_def="J(θ) = 2T/θ̇²：整个机构折算到主动件的等效惯量，一转统计")
            lims.append("闭环机构的等效惯量按 J(θ) = Σm|∂r/∂θ|² + I(∂φ/∂θ)² 在一转上统计（最大、最小、平均）；"
                        "飞轮、电机惯量匹配一般用平均值")
    elif drives:
        lims.append("等效惯量 inertia_max_kgm2 取运动中质量矩阵的对角元（其他关节锁住时绕本关节的惯量）的最大值")
    if mid in mechanisms.LOOP_MIDS:
        data["energy_balance"] = eb = _energy_balance(ch, summ, setup)
        if eb["status"] == "fail":
            messages.append("能量平衡差 {:.1%}（输入功 {:.4g} J，机械能增加 {:.4g} J；超过 {:.0%}）：闭环软约束和积分耗散了能量，"
                            "转角、速度、力矩待确认；可加密时间步，或改用 DAE 内核（model 格式）".format(
                                eb["rel_error"], eb["work_in_j"], eb["energy_gain_j"], ENERGY_REL))
    if dae is None and dae_ratio is not None and dae_ratio < mechanisms.DAE_RATIO:
        messages.append(f"一转时间只有给定运动约束时间常数的 {dae_ratio:.3g} 倍（小于 {mechanisms.DAE_RATIO:g}），MuJoCo 软约束跟不上，驱动力矩可能偏差"
                        "超过 1 %；这次因为有附加负载、外力、摩擦、反力输出或非匀速驱动没有改用 DAE 内核，"
                        "要精确值请用 model 格式（DAE 内核）")
    model = setup.get("model") or {}
    if model.get("kind") == "arm" and ("dh" in model or "poe" in model):
        from analysis.mbd import arm

        kin, kmsgs = _arm_kinematics(model, series, arm.joint_names(model))
        data["kinematics"] = kin
        messages += kmsgs
        if cart:
            data["cartesian_line"] = cart
            messages.append(f"末端直线 {cart['distance_mm']:.4g} mm、转 {cart['rotation_deg']:.3g}°（阻尼最小二乘 λ = {cart['damping']:g}）："
                            f"关节速度峰值 {cart['qd_max_rad_s']:.3g} rad/s（{cart['qd_max_joint']}），末端位置偏差最大 {cart['tool_error_max_mm']:.3g} mm")
    if mid == "C-CAM-DISC":
        messages += _cam_check(setup, internal, ch, data)
    if mid == "C-BLT-BELT":
        # 线索第 38 条：带传动按主动轮力矩峰值核打滑、给出轴上拉力；没给初拉力、摩擦系数判 unknown
        bc = mechanisms.belt_check((setup.get("model") or {}).get("params"), float(abs(ch["drive.pulley1"]).max()))
        data["belt"] = {k: (round(v, 6) if isinstance(v, float) else v) for k, v in bc.items()}
        if bc["status"] == "fail":
            messages.append("带会打滑：主动轮力矩峰值 {:.3g} N·m 超过打滑极限 {:.3g} N·m（初拉力、摩擦系数、包角 {:.1f}° 决定），"
                            "传动比 1:{:.3g} 的结果不成立；加大初拉力或包角".format(
                                float(abs(ch["drive.pulley1"]).max()), bc["torque_limit_driver_nm"], bc["wrap_small_deg"],
                                mechanisms.ratio("C-BLT-BELT", (setup.get("model") or {}).get("params"))))
        elif bc["status"] == "unknown":
            messages.append("带传动按刚性传动比算，打滑没有核查：没给初拉力 initial_tension_n、摩擦系数 mu")
    if over:
        return result.failed("mbd", MODULE["version"], setup,
                             "传动比约束没守住，结果不可信：" + "；".join(over) + "。可减小负载、加密时间步，或改用 DAE 内核（model 格式）")
    try:
        import mujoco
        import numpy as np

        model, _ = core.build(_spec(setup.get("model") or {})[0], {**internal, "drives": []})
        d0 = mujoco.MjData(model)
        core._initial(model, d0, internal, [])
        data["static"] = {"gravity_torque_nm": {j: -v for j, v in core.gravity_torques(model, np.array(d0.qpos)).items()}}
    except Exception as exc:  # noqa: BLE001 — 核对附加项，失败不影响主结果
        data["static_error"] = str(exc)[:200]
    import mujoco

    return result.make("mbd", MODULE["version"], setup, data, limitations=lims, messages=messages,
                       solver={"name": "MuJoCo", "version": mujoco.__version__}, elapsed_s=time.time() - t0)


ENERGY_REL = 0.03         # 闭环机构能量平衡（输入功 − 机械能增加）允许的相对误差（线索第 8 条）
ENERGY_ABS_J = 1e-4       # 能量变化本身很小（静止、慢速）时按绝对差判


def _energy_balance(ch, summ, setup):
    """输入功（各驱动力 × 速度的积分）与机械能（动能 + 重力势能）增加之差，相对两者较大者。外力、摩擦阻尼不计入时
    判 unknown（缺这一项不能判 pass）"""
    import numpy as np

    if setup.get("forces") or setup.get("friction"):
        return {"status": "unknown", "rel_error": None, "work_in_j": None, "energy_gain_j": None,
                "note": "有外力或摩擦阻尼，能量平衡没有核"}
    t = ch["t"]
    p = sum((ch["drive." + d["joint"]] * ch["qd." + d["joint"]] for d in summ["drives"]), np.zeros_like(t))
    w = np.concatenate([[0.0], np.cumsum((p[1:] + p[:-1]) / 2 * np.diff(t))])
    de = ch["energy"] - ch["energy"][0]
    scale = max(float(np.max(np.abs(w))), float(np.max(np.abs(de))))
    err = float(np.max(np.abs(w - de)))
    rel = err / scale if scale > 0 else 0.0
    return {"status": "pass" if rel <= ENERGY_REL or err <= ENERGY_ABS_J else "fail", "rel_error": round(rel, 6), "limit": ENERGY_REL,
            "work_in_j": round(float(w[-1]), 9), "energy_gain_j": round(float(de[-1]), 9)}


STEP_CHECK_REL = 0.01     # 步长减半后驱动峰值、均方根变化超过它：步长不够细


def _step_check(spec, internal, summ):
    """步长减半对照（线索第 25 条，问渠 CAD 0.5 细则 A2-10）：同一设置用一半步长再算一次，比各驱动的峰值、均方根"""
    from analysis.mbd import core

    h = float(summ["timestep_s"])
    s2, _, _ = core.simulate(spec, {**internal, "dt": h / 2})
    rows = []
    for a, b in zip(summ["drives"], s2["drives"], strict=True):
        for k in ("peak", "rms"):
            x, y = float(a[k]), float(b[k])
            rel = abs(x - y) / max(abs(y), 1e-12)
            rows.append({"joint": a["joint"], "quantity": k, "value": x, "half_step_value": y, "rel_change": rel})
    worst = max((r["rel_change"] for r in rows), default=0.0)
    return {"timestep_s": h, "half_timestep_s": h / 2, "items": rows, "max_rel_change": worst,
            "status": "pass" if worst <= STEP_CHECK_REL else "fail"}


def _ratchet_impacts(params, internal, ch, summ):
    """《多体动力学》书线索第 40 条（问渠 CAD 0.5 细则 A3-13）：棘爪推到棘齿的那一刻棘轮转速从 0 跳到 ψ′(θ)·ω（碰撞），
    MuJoCo 的给定运动约束把它摊在约束时间常数里，耦合力矩峰值（0.269 N·m）在 0.2 / 0.1 / 0.05 ms 步长下几乎不变，
    不是撞击力；冲量与 J·Δω 只差几个百分点。报峰值不可信，冲量按 J·Δω 给出（可用）"""
    import numpy as np

    from analysis.mbd import core, mechanisms

    d = next((x for x in internal.get("drives") or [] if x["joint"] == "crank" and x["kind"] == "speed"), None)
    if d is None or not d["value"] or "drive.wheel" not in ch:
        return None
    p = {**mechanisms.DEFAULTS["C-RAT-RATCHET"], **(params or {})}
    sw, pitch = math.radians(p["swing_deg"]), 2 * math.pi / int(p["teeth"])
    idle = sw - pitch
    if not 0 < idle < sw:
        return None
    f_e = math.acos(1 - 2 * idle / sw)                  # 啮合时的曲柄转角（一转里）
    w = abs(float(d["value"]))
    tau = core.tau_of(float(summ["timestep_s"]))
    if "inertia.wheel" not in ch:
        return None
    J = float(np.median(np.asarray(ch["inertia.wheel"])))
    dw = sw / 2 * math.sin(f_e) * w                     # 啮合瞬间棘轮转速的跳变 ψ′(θ_e)·ω
    turns = float(ch["t"][-1]) * w / (2 * math.pi)
    n = int(turns) + (1 if turns - int(turns) > f_e / (2 * math.pi) else 0)
    peak = float(np.max(np.abs(np.asarray(ch["drive.wheel"]))))
    peak = max(peak, next((float(x["peak"]) for x in summ.get("drives") or [] if x["joint"] == "wheel"), 0.0))
    return {"engagements": n, "impulse_n_m_s": J * dw, "speed_jump_rad_s": dw, "inertia_kg_m2": J, "peak_n_m": peak,
            "tau_s": tau, "engage_crank_deg": math.degrees(f_e), "note": "峰值由约束时间常数决定、不可信；冲量 = J·Δω 可用"}


def _mjcf_note(spec, setup):
    """kind: mjcf（《多体动力学》书线索第 60 条，问渠 CAD 0.5 细则 A4-14）：原来一律把重力改写成 (0, 0, −9.81)、不读关键帧速度，
    书里转换的双摆（重力沿 −y、关键帧给 j1 初速度）在问渠里不动。现在保留模型自己的重力、读入关键帧速度，并说明"""
    g = [float(x) for x in spec.option.gravity]
    parts = []
    if not setup.get("gravity", True):
        parts.append("按设置关掉了重力（gravity = false）")
    else:
        parts.append("用模型自己的重力 ({:.4g}, {:.4g}, {:.4g}) m/s²".format(*g))
    keys = list(spec.keys)
    if keys:
        parts.append("读入关键帧的初始位置和初速度")
    return "MJCF 模型：" + "，".join(parts)


TRACK_DEG = 1.0           # 给定运动的跟踪误差超过它要提示（线索第 71 条）
CYCLE_MEAN_REL = 0.02     # 恒速一转平均力矩超过峰值的这个比例：数值耗散（纯惯性、重力的机构应为 0）


def _loop_checks(mid, internal, data, setup):
    """MuJoCo 路线的两项核对（线索第 71 条）：给定运动的跟踪误差；闭环机构恒速时最后一整转的平均力矩
    （没有外力、摩擦时，惯性力和重力一转做功为 0，平均力矩不为 0 就是软约束和积分耗散的能量）"""
    from analysis.mbd import mechanisms

    out = []
    te = math.degrees(float(data.get("tracking_error") or 0.0))
    if te > TRACK_DEG:
        out.append(f"给定运动的最大跟踪误差 {te:.3g}°（超过 {TRACK_DEG:g}°）：MuJoCo 的给定运动是软约束，驱动力矩会有偏差，"
                   "可加密时间步，或改用 DAE 内核（model 格式）")
    if mid not in mechanisms.LOOP_MIDS or setup.get("forces") or setup.get("friction"):
        return out
    drv = mechanisms.DRIVER[mid]
    d = next((x for x in internal.get("drives") or [] if x["joint"] == drv), None)
    if d is None or d["kind"] != "speed" or len(internal.get("drives") or []) != 1:
        return out
    try:
        sw = energy_swing({"data": data}, drv)
    except SetupError:
        return out
    peak = next(x for x in data["drives"] if x["joint"] == drv)["peak_settled"] or 0.0
    if peak and abs(sw["mean_torque_nm"]) > CYCLE_MEAN_REL * peak:
        out.append("恒速时最后一整转的平均驱动力矩 {:.3g} N·m（峰值的 {:.0%}）：没有外力和摩擦时应为 0，这是软约束和积分耗散的"
                   "能量，驱动力矩待确认；可加密时间步，或改用 DAE 内核（model 格式）".format(
                       sw["mean_torque_nm"], abs(sw["mean_torque_nm"]) / peak))
    return out


def _dae_drive(mid, given, internal, ch):
    """闭环机构主动件的力矩、功率用 DAE 内核算（运动学分析），统计口径同 core.simulate"""
    import numpy as np

    from analysis.mbd import mechanisms
    from analysis.mbd.dae import model as dmodel
    from analysis.mbd.dae import run as drun
    from analysis.mbd.dae import solve as dsolve

    m = mechanisms.dae_model(mid, given, internal)
    try:
        out, _msgs = drun.run_model(m)
    except (dmodel.ModelError, dsolve.SolveError) as exc:
        raise ValueError(f"高速闭环机构改用 DAE 内核算力矩时出错：{exc}") from exc
    t = np.asarray(out["times_s"], float)
    tau = np.asarray(out["motions"]["drive"]["effort"], float)
    d = next(x for x in internal["drives"] if x["joint"] == mechanisms.DRIVER[mid])
    qd = (np.full_like(t, d["value"]) if d["kind"] == "speed"
          else d["amp"] * 2 * math.pi * d["freq"] * np.cos(2 * math.pi * d["freq"] * t))
    p = tau * qd
    stats = {"peak": float(np.max(np.abs(tau))), "rms": float(np.sqrt(np.mean(tau ** 2))), "peak_settled": float(np.max(np.abs(tau))),
             "speed_max": float(np.max(np.abs(qd))) * RPM, "power_peak_w": float(np.max(np.abs(p))), "power_mean_w": float(np.mean(p))}
    q0 = float((internal.get("initial") or {}).get(mechanisms.DRIVER[mid], 0.0))
    q = q0 + (d["value"] * t if d["kind"] == "speed" else d["amp"] * np.sin(2 * math.pi * d["freq"] * t))
    return {"stats": stats, "series_t": _downsample(t),
            "series": {"q": _downsample(np.degrees(q)), "speed": _downsample(qd * RPM), "drive": _downsample(tau)}}


def _drive_speed_max(internal, driver):
    """主动件的最大转速（rad/s 或 m/s）估计：匀速取给定值，正弦取幅值 × 2πf，点到点取平均速度的两倍"""
    w = 0.0
    for d in internal.get("drives") or []:
        if d["joint"] != driver:
            continue
        if d["kind"] == "speed":
            w = max(w, abs(d["value"]))
        elif d["kind"] == "sine":
            w = max(w, abs(d["amp"]) * 2 * math.pi * d["freq"])
        elif d["kind"] == "move":
            q0 = float((internal.get("initial") or {}).get(driver, 0.0))
            w = max(w, 2 * abs(d["to"] - q0) / max(d["t1"] - d["t0"], 1e-9))
        elif d["kind"] == "path":
            q0 = float((internal.get("initial") or {}).get(driver, 0.0))
            for g in d["segments"]:
                w = max(w, 2 * abs(g["to"] - q0) / max(g["t1"] - g["t0"], 1e-9))
                q0 = g["to"]
    return w


def _cam_check(setup, internal, ch, data) -> list[str]:
    """ADR-0147（线索第 39 条）：盘形凸轮的跳动转速与接触力为负（从动件脱离）的提示"""
    import mujoco
    import numpy as np

    from analysis.mbd import mechanisms

    given = (setup.get("model") or {}).get("params")
    p = mechanisms.params("C-CAM-DISC", given)
    cm = mechanisms.cam_law(p)
    mdl = mujoco.MjModel.from_xml_string(mechanisms.mjcf("C-CAM-DISC", given))
    b = mujoco.mj_name2id(mdl, mujoco.mjtObj.mjOBJ_BODY, "follower")
    m = float(mdl.body_subtreemass[b])
    k, f0 = float(p.get("follower_spring_n_per_m", 0.0)), float(p.get("follower_preload_n", 0.0))
    g = 9.81 if internal.get("gravity", True) else 0.0
    wj = cm.jump_speed(m, k, f0, g)
    law = p.get("cam_law", "harmonic")
    out = []
    force = np.asarray(ch["drive.follower"], float)
    neg = force < 0
    data["cam"] = {"law": law, "follower_mass_kg": round(m, 6), "jump_speed_rad_s": round(wj, 4) if math.isfinite(wj) else None,
                   "jump_speed_rpm": round(wj * RPM, 2) if math.isfinite(wj) else None,
                   "contact_force_min_n": float(force.min()), "contact_negative_fraction": float(neg.mean())}
    hold = "弹簧" + ("与重力" if g else "") if k > 0 else ("只靠重力" if g else "没有弹簧也没有重力")
    if neg.any():
        out.append(f"凸轮与从动件之间的接触力有 {neg.mean():.0%} 的时间为负（最小 {force.min():.3g} N）：实际会脱离、落回时冲击。"
                   f"{hold}保持接触时跳动转速 {wj:.4g} rad/s（{wj * RPM:.4g} rpm）；需要从动件弹簧（follower_spring_n_per_m、"
                   "follower_preload_n）或形封闭")
    else:
        out.append(f"凸轮跳动转速 {wj:.4g} rad/s（{wj * RPM:.4g} rpm，{hold}保持接触）；超过它从动件会脱离轮廓")
    if law == "harmonic":
        out.append("凸轮用简谐规律（零件库缺省，与库里的 CAD 轮廓一致）：升、回程与停歇的分界处加速度跳变（冲击）。"
                   "高速时改用 cam_law = cycloidal 或 polynomial_345（CAD 轮廓要随之重生成）")
    return out


def requirement(res: Mapping, joint: str, *, base: Mapping | None = None) -> dict:
    """动力学结果中一个转动关节 → 选型需求（requirement.schema.json）：连续扭矩取均方根、峰值取峰值、转速取最高转速、
    负载惯量取运动中的最大等效惯量。安全系数、供电、环境等沿用 base。"""
    d = next((x for x in res.get("data", {}).get("drives", []) if x["joint"] == joint), None)
    if d is None:
        raise SetupError(f"结果中没有关节 {joint} 的驱动")
    if d["unit_force"] != "N·m":
        raise SetupError(f"{joint} 是移动关节，不能生成旋转关节的选型需求")
    req = dict(base or {})
    # 线索第 9 条：峰值取剔除加速度突变（含匀速驱动的起步）后软约束过冲的稳定峰值；转速同样剔除（speed_max 已剔除）
    peak = d["peak_settled"] if d.get("peak_settled") is not None else d["peak"]
    win = (res.get("data") or {}).get("settle_window_s")
    cyc = d.get("cycle")
    rms = cyc["rms"] if cyc else d["rms"]
    req.update({"output_torque_cont_nm": round(rms, 3), "output_torque_peak_nm": round(peak, 3),
                "output_speed_rpm": round(d["speed_max"], 3), "load_inertia_kgm2": round(d["inertia_max_kgm2"], 6)})
    note = f"（峰值、转速剔除加速度突变后 {win * 1000:.3g} ms 内的软约束过冲）" if win and peak < d["peak"] else ""
    # 线索第 20 条（问渠 CAD 0.5 细则 A6-24）：均方根的时间窗就是仿真时长（同一运动 1.4 → 3.0 s，j2 均方根 66.3 → 51.6 N·m），
    # 原来需求说明不写。0.6 细则第 5 项：给了工作周期时按周期算，并写出周期内的平均功率与负功
    if cyc:
        wtxt = (f"；均方根按工作周期 {cyc['t0_s']:.4g}–{cyc['t1_s']:.4g} s（周期 {cyc['period_s']:.4g} s）计，"
                f"周期内平均功率 {cyc['power_mean_w']:.3g} W、负功 {cyc['work_negative_j']:.3g} J")
    else:
        ts = ((res.get("data") or {}).get("series") or {}).get("t_s") or []
        dur = float(ts[-1] - ts[0]) if len(ts) > 1 else (res.get("setup") or {}).get("duration_s")
        wtxt = (f"；均方根按 0–{dur:.3g} s（整段仿真时长）计，不是按工作周期——时长不同、停留时间不同均方根都会变"
                "（要按工作周期算，设置里给 duty_cycle）" if dur else "")
    req.setdefault("statement", f"动力学结果：关节 {joint} 峰值 {peak:.1f} N·m、均方根 {rms:.1f} N·m、"
                                f"最高 {d['speed_max']:.1f} rpm{note}{wtxt}")
    return req


def tool_requirement(res: Mapping, joint: str, *, force_n: float = 0.0, speed_mm_s: float = 0.0,
                     base: Mapping | None = None) -> dict:
    """ADR-0148 第 4 条：DH / POE 臂由末端力、末端速度换算关节需求（最不利方向、沿运动取包络），与动力学需求逐项取大"""
    import numpy as np

    from analysis.mbd import arm, arm_dh

    model = (res.get("setup") or {}).get("model") or {}
    if not ("dh" in model or "poe" in model):
        raise SetupError("末端需求换算只用于按 DH / POE 描述的臂")
    names = arm.joint_names(model)
    s = (res.get("data") or {}).get("series") or {}
    qs = [np.radians([s[j]["q"][k] for j in names]) for k in range(len(s.get("t_s") or []))]
    env = arm_dh.tool_envelope(model, qs, force_n, speed_mm_s)[joint]
    req = requirement(res, joint, base=base)
    tau_dyn, rpm_dyn = req["output_torque_peak_nm"], req["output_speed_rpm"]
    req["output_torque_peak_nm"] = round(tau_dyn + env[0], 3)
    req["output_torque_cont_nm"] = round(req["output_torque_cont_nm"] + env[0], 3)
    req["output_speed_rpm"] = round(max(rpm_dyn, env[1]), 3)
    req["statement"] += (f"；末端力 {force_n:g} N（最不利方向）折算到 {joint} {env[0]:.3g} N·m，已加到峰值与连续扭矩上"
                         + (f"；末端速度 {speed_mm_s:g} mm/s 要 {joint} {env[1]:.3g} rpm" if speed_mm_s else ""))
    return req


def energy_swing(res: Mapping, joint: str) -> dict:
    """转动驱动关节一转内的最大盈亏功（《机械原理》飞轮设计，ADR-0062）。

    由记录的转角与驱动力矩积分 W(θ) = ∫T dθ，去掉平均力矩做的功后取最大值减最小值。取最后一整转；记录要足够密
    （每转几十个点，见 sample_hz）。返回 {delta_e_j, mean_torque_nm, points_per_rev}；不满一转时抛 SetupError。
    """
    import numpy as np

    s = res.get("data", {}).get("series", {}).get(joint)
    if not s:
        raise SetupError(f"结果中没有关节 {joint} 的记录")
    q = np.radians(np.asarray(s["q"], float))
    tau = np.asarray(s["drive"], float)
    if len(q) < 3 or abs(q[-1] - q[0]) < 2 * np.pi:
        raise SetupError("记录不满一整转，算不了盈亏功")
    sign = 1.0 if q[-1] > q[0] else -1.0
    i0 = int(np.searchsorted(sign * q, sign * q[-1] - 2 * np.pi))       # 最后一整转的起点
    qq, tt = q[i0:], tau[i0:]
    if len(qq) < 24:
        raise SetupError(f"一转只记录了 {len(qq)} 个点，太稀：把 sample_hz 调高（每转至少 24 个点）")
    w = np.concatenate([[0.0], np.cumsum((tt[1:] + tt[:-1]) / 2 * np.diff(qq))])
    mean = w[-1] / (qq[-1] - qq[0])
    dev = w - mean * (qq - qq[0])
    return {"delta_e_j": float(dev.max() - dev.min()), "mean_torque_nm": float(mean), "points_per_rev": len(qq)}
