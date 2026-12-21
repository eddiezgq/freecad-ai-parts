"""机床文件的卡盘、标定、刀补字段（ADR-0161 B、C、G 组）的统一读取，和车削夹持力 / 卡盘转速检查（书 31.5.1–31.5.3 式）。

出处规则同 `dynamics.sourced`：真实机床（`example` 不是 true）里没有 `field_sources` 出处的新字段，加载时当它不存在。
读出来是 None 就是“缺了”，调用方报未知，绝不当通过。纯函数：不联网、不读文件。

夹持力（书命题 31.5.1，刚体、库仑摩擦，没有轴向挡块）：
    F_sp ≥ (S_z / μ) · √((F_c·D/d)² + F_f²)        D 切削直径、d 夹持直径、F_c 主切削力、F_f 进给力
离心力（式 31.5.2、31.5.3，外夹）：
    F_cen(n) = (π n / 30)² · Σ m r        起动前要调的夹持力 F_sp0 = S_sp · (F_sp + F_cen(n)) ≤ 卡盘最大夹持力 F_0
安全系数 S_z、S_sp、摩擦系数 μ、进给力与主切削力之比都**没有缺省**：由作业（machine_sim）给，缺了夹持力报未知。
"""

from __future__ import annotations

import itertools
import math

from analysis.cam import dynamics as D

JAW_TYPES = ("hard", "soft")
CHUCK_KEYS = ("max_clamp_force_n", "max_rpm", "jaw_mass_moment_kg_mm")


def _num(v) -> float | None:
    return D._num(v)


# ---------------------------------------------------------------- 机床文件：B 组卡盘
def chuck_data(model: dict, spindle: str = "spindle") -> dict:
    """B1–B4：主轴（spindle）或副主轴（sub_spindle）的卡盘额定值。没写、没出处、不是正数 → None"""
    ch = ((model or {}).get(spindle) or {}).get("chuck") or {}
    out: dict = {}
    for k in CHUCK_KEYS:
        v = _num(ch.get(k))
        out[k] = v if v is not None and D.sourced(model, f"{spindle}.chuck.{k}") else None
    jt = ch.get("jaw_type")
    out["jaw_type"] = jt if jt in JAW_TYPES and D.sourced(model, f"{spindle}.chuck.jaw_type") else None
    return out


# ---------------------------------------------------------------- 作业：B5、B6 与安全系数
def job_chuck(cfg: dict | None) -> dict:
    """作业 machine_sim.chuck 里与夹持力有关的几项（jaw_len / jaw_d 是几何，不在这里）。
    friction_coeff 要在 (0, 1) 且 friction_source 非空才算填了；jaw_mass_moment_kg_mm 是 B6；
    feed_force_ratio（进给力 / 主切削力，≥ 0）与 kappa_deg（主偏角，缺省 90°，同 power.py 的车削公式）是本实现为算 F_f 加的可选项"""
    cfg = cfg or {}
    mu = cfg.get("friction_coeff")
    ok_mu = (isinstance(mu, (int, float)) and not isinstance(mu, bool) and math.isfinite(mu) and 0 < mu < 1
             and str(cfg.get("friction_source") or "").strip() != "")
    ratio = cfg.get("feed_force_ratio")
    ok_ratio = isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and math.isfinite(ratio) and ratio >= 0
    kap = _num(cfg.get("kappa_deg"))
    return {"mu": float(mu) if ok_mu else None, "mu_source": str(cfg.get("friction_source") or "").strip() if ok_mu else None,
            "mr_job": _num(cfg.get("jaw_mass_moment_kg_mm")), "ff_ratio": float(ratio) if ok_ratio else None,
            "kappa_deg": kap if kap is not None and kap <= 180 else 90.0}


def safety_factors(cfg: dict | None) -> dict:
    """夹持力安全系数 S_z（扭矩）、S_sp（离心力）：作业 machine_sim.safety {s_z, s_sp, source}（企业自己定，没有缺省）。
    每个要 ≥ 1，source（出处文字）非空才算填了"""
    cfg = cfg or {}
    src = str(cfg.get("source") or "").strip()

    def one(k):
        v = _num(cfg.get(k))
        return v if v is not None and v >= 1.0 and src else None
    return {"s_z": one("s_z"), "s_sp": one("s_sp"), "source": src or None}


# ---------------------------------------------------------------- 公式
def cutting_force_n(kc11_mpa: float, mc: float, ap_mm: float, f_mm: float, kappa_deg: float = 90.0) -> float:
    """车削主切削力 F_c = k_c1.1 · (a_p / sin κ) · (f · sin κ)^(1−m_c)（N；书第 4 章。κ = 90° 时同 power.turning_kw）"""
    k = math.radians(kappa_deg)
    return kc11_mpa * (ap_mm / math.sin(k)) * (f_mm * math.sin(k)) ** (1.0 - mc)


def grip_required_n(fc_n: float, d_cut: float, d_grip: float, mu: float, s_z: float, ff_n: float = 0.0) -> float:
    """式 (31.5.1)：夹得住需要的总夹持力（各爪径向力之和）N"""
    return s_z * math.hypot(fc_n * d_cut / d_grip, ff_n) / mu


def centrifugal_n(mr_kg_mm: float, n_rpm: float) -> float:
    """式 (31.5.2)：全部卡爪的离心力 N；mr 是 Σ m·r（kg·mm）"""
    return mr_kg_mm * 1e-3 * (math.pi * n_rpm / 30.0) ** 2


def n_allow_rpm(f0_n: float, mr_kg_mm: float, f_need_n: float) -> float:
    """动态夹持力不低于 f_need 的最高转速 rpm（外夹）；f_need ≥ F_0 时为 0"""
    if f_need_n >= f0_n:
        return 0.0
    return 30.0 / math.pi * math.sqrt((f0_n - f_need_n) / (mr_kg_mm * 1e-3))


def grip_diameter(prof, jaw_len: float, end: str) -> float:
    """卡爪夹的那一段的最小直径。prof：[(t, d)]，t 从左端 0 起；end = "left" 夹 [0, jaw_len]，"right" 夹 [total − jaw_len, total]。
    段内取最小（偏保守：直径越小越难夹住）"""
    pts = [(float(t), float(d)) for t, d in prof]
    total = pts[-1][0]
    lo, hi = (0.0, min(jaw_len, total)) if end == "left" else (max(total - jaw_len, 0.0), total)

    def at(x):
        for (t0, d0), (t1, d1) in itertools.pairwise(pts):
            if t0 - 1e-9 <= x <= t1 + 1e-9:
                return d0 if t1 - t0 < 1e-12 else d0 + (d1 - d0) * (x - t0) / (t1 - t0)
        return pts[0][1] if x <= pts[0][0] else pts[-1][1]
    ds = [at(lo), at(hi)] + [d for t, d in pts if lo + 1e-9 < t < hi - 1e-9]
    return min(ds)


# ---------------------------------------------------------------- 检查
def clamp_checks(model: dict, spindle: str, chuck_cfg: dict | None, safety_cfg: dict | None, cases: list[dict],
                 ops_max_rpm: float | None, kienzle: dict | None, label: str = "") -> tuple[list[dict], dict]:
    """一次装夹的卡盘检查：B2 转速、B1/B3/B5/B6 夹持力。cases：[{name, ap, f, vc, d_cut, d_grip}]（每道有代表性的车削）；
    kienzle：{kc11_mpa, mc} 或 None（没选材料）。返回 (检查条目, 明细)。error 只在确定夹不住 / 超转速时报；缺数据报 unknown，不会通过。"""
    ck = chuck_data(model, spindle)
    jb = job_chuck(chuck_cfg)
    sf = safety_factors(safety_cfg)
    checks: list[dict] = []
    detail: dict = {"label": label, "chuck": ck, "friction_coeff": jb["mu"], "s_z": sf["s_z"], "s_sp": sf["s_sp"], "cases": [], "status": "unknown"}
    pre = f"{label}：" if label else ""

    # B4：软爪的质量矩样本只含标准爪，要另填
    mr = jb["mr_job"] if jb["mr_job"] is not None else ck["jaw_mass_moment_kg_mm"]      # B6 覆盖 B3
    if ck["jaw_type"] == "soft" and jb["mr_job"] is None:
        checks.append({"line": None, "level": "warn",
                       "text": f"{pre}卡盘是软爪：机床文件里的卡爪质量矩只含标准爪，软爪另加的质量要在作业 machine_sim.chuck.jaw_mass_moment_kg_mm 里另填"})

    # B2：卡盘最高转速
    if ck["max_rpm"] is None:
        checks.append({"line": None, "level": "unknown",
                       "text": f"{pre}机床文件没写卡盘最高转速：转速只与主轴最高转速比过，卡盘转速没查"})
    elif ops_max_rpm is not None and ops_max_rpm > ck["max_rpm"] + 1e-9:
        checks.append({"line": None, "level": "error",
                       "text": f"{pre}程序最高转速 {ops_max_rpm:.0f} rpm 超过卡盘最高转速 {ck['max_rpm']:.0f} rpm"})
    detail["ops_max_rpm"] = ops_max_rpm

    # 夹持力：缺的输入一条条列出
    miss = []
    if jb["mu"] is None:
        miss.append("没填摩擦系数（作业 machine_sim.chuck.friction_coeff 和 friction_source）")
    if sf["s_z"] is None or sf["s_sp"] is None:
        miss.append("没填夹持力安全系数 S_z、S_sp（作业 machine_sim.safety：s_z、s_sp、source；企业自己定，没有缺省）")
    if ck["max_clamp_force_n"] is None:
        miss.append("机床文件没写卡盘最大夹持力")
    if kienzle is None:
        miss.append("没选材料（Kienzle 表），切削力没算")
    if miss:
        checks.append({"line": None, "level": "unknown", "text": f"{pre}夹持力没查：" + "；".join(miss)})
        detail["status"] = "unknown"
        return checks, detail

    f0, mu, s_z, s_sp = ck["max_clamp_force_n"], jb["mu"], sf["s_z"], sf["s_sp"]
    unknown_ratio = unknown_mr = False
    bad = False
    for c in cases:
        fc = cutting_force_n(kienzle["kc11_mpa"], kienzle["mc"], c["ap"], c["f"], jb["kappa_deg"])
        ff = fc * (jb["ff_ratio"] or 0.0)
        f_sp = grip_required_n(fc, c["d_cut"], c["d_grip"], mu, s_z, ff)
        n = c.get("n_rpm")
        if n is None and c.get("vc"):
            n = 1000.0 * c["vc"] / (math.pi * c["d_cut"])
        n = min(n, ops_max_rpm) if (n is not None and ops_max_rpm) else n
        f_cen = centrifugal_n(mr, n) if (mr is not None and n is not None) else None
        f_sp0 = s_sp * (f_sp + (f_cen or 0.0))
        row = {"name": c["name"], "fc_n": fc, "ff_n": ff, "d_cut": c["d_cut"], "d_grip": c["d_grip"], "n_rpm": n,
               "f_sp_n": f_sp, "f_cen_n": f_cen, "f_sp0_n": f_sp0, "f0_n": f0}
        detail["cases"].append(row)
        # 没算到的部分（离心力、进给力）只会让需要的夹持力更大：下限已经超了就是确定夹不住
        if f_sp0 > f0 + 1e-9:
            bad = True
            row["verdict"] = "error"
            lack = []
            if f_cen is None:
                lack.append("离心力")
            if jb["ff_ratio"] is None:
                lack.append("进给力")
            more = f"（还没计入{'、'.join(lack)}，实际更大）" if lack else ""
            checks.append({"line": None, "level": "error",
                           "text": f"{pre}{c['name']}夹不住：夹 Ø{c['d_grip']:g}、切 Ø{c['d_cut']:g}，μ = {mu:g}，起动前要夹持力 "
                                   f"{f_sp0 / 1000:.1f} kN{more}，卡盘最大 {f0 / 1000:.1f} kN——改夹大直径段、减小切深或进给、降转速或换大卡盘"})
        else:
            row["verdict"] = "pass"
            unknown_ratio |= jb["ff_ratio"] is None
            unknown_mr |= f_cen is None
    if unknown_ratio and not bad:
        checks.append({"line": None, "level": "unknown",
                       "text": f"{pre}夹持力只算了扭矩部分：进给力与主切削力之比没填（作业 machine_sim.chuck.feed_force_ratio），轴向进给力没计入"})
    if unknown_mr and not bad:
        checks.append({"line": None, "level": "unknown",
                       "text": f"{pre}机床文件没写卡爪质量矩，离心力没算：夹持力没查全"})
    detail["status"] = "error" if bad else ("unknown" if (unknown_ratio or unknown_mr) else "pass")
    return checks, detail


# ---------------------------------------------------------------- C 组：回转轴零点与标定
def zero_offsets(model: dict) -> dict:
    """C1：{回转轴 id: 零点修正 °}。只在 calibration.kind = measured（且有出处）时生效；直线轴上写了也不认。没填的轴不在里面"""
    if (calibration_info(model) or {}).get("kind") != "measured":
        return {}
    out = {}
    for ax in (model or {}).get("axes") or []:
        v = ax.get("zero_offset_deg")
        if (ax.get("type") == "rotary" and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                and D.sourced(model, f"axes.{ax.get('id')}.zero_offset_deg")):
            out[ax["id"]] = float(v)
    return out


def calibration_info(model: dict) -> dict:
    """C2：{kind: nominal | measured, text}。没写、没出处、写 nominal 都按名义值；measured 写“实测（日期、谁）”"""
    cal = (model or {}).get("calibration")
    if isinstance(cal, dict) and cal.get("kind") == "measured" and D.sourced(model, "calibration"):
        date, by = str(cal.get("date") or "").strip() or "日期没写", str(cal.get("by") or "").strip() or "测量人没写"
        return {"kind": "measured", "date": cal.get("date"), "by": cal.get("by"), "method": cal.get("method"),
                "items": cal.get("items"), "text": f"实测（{date}，{by}）"}
    return {"kind": "nominal", "text": "名义值"}


# ---------------------------------------------------------------- G 组：刀补寄存器
def lathe_x_wear(model: dict) -> str | None:
    """G1：车床刀补寄存器 X 向磨耗按 "diameter" 还是 "radius"；没写、没出处 → None（补偿提议对 X 报未知，ADR-0163）"""
    v = ((model or {}).get("offsets") or {}).get("lathe_x_wear")
    return v if v in ("diameter", "radius") and D.sourced(model, "offsets.lathe_x_wear") else None


def lathe_x_wear_of(machine_id: str, env=None) -> str | None:
    """按机床编号读 G1（ADR-0161）：取机床文件本身（machines.model），不取 machines.get 的旧字段视图——
    旧字段视图顶层没有 offsets，读出来永远是“未知”。没有这台机床或文件坏了 → None"""
    from analysis.cam import machines

    try:
        return lathe_x_wear(machines.model(machine_id, env))
    except (OSError, ValueError, KeyError):
        return None


def unsourced_fields(model: dict) -> list[str]:
    """真实机床里写了、但没出处所以不用的 B、C、G 组字段路径（机床窗口标“没写出处，不用”）"""
    out: list[str] = []
    if (model or {}).get("example") is True:
        return out
    for sp in ("spindle", "sub_spindle"):
        for k in ((model or {}).get(sp) or {}).get("chuck") or {}:
            if not D.sourced(model, f"{sp}.chuck.{k}"):
                out.append(f"{sp}.chuck.{k}")
    for ax in (model or {}).get("axes") or []:
        if "zero_offset_deg" in ax and not D.sourced(model, f"axes.{ax.get('id')}.zero_offset_deg"):
            out.append(f"axes.{ax.get('id')}.zero_offset_deg")
    if "calibration" in (model or {}) and not D.sourced(model, "calibration"):
        out.append("calibration")
    for k in ((model or {}).get("offsets") or {}):
        if not D.sourced(model, f"offsets.{k}"):
            out.append(f"offsets.{k}")
    return out
