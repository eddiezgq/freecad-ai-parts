"""积分器建议（ADR-0098 E3）：看模型里有什么，建议用 DOP853 还是 HHT、容差多少。纯规则，不算东西。

规则（依据 ADR-0098 补充一、二的实测）：
- 有柔性构件或梁元件：硬系统，用 HHT。有梁元件时 rtol 1e-7（梁的刚度比例阻尼对速度误差敏感，rtol 1e-5 时力矩差 14%）；
  只有柔性构件时 rtol 1e-6。
- 没有上面这些：用 DOP853（显式高阶，冲击接触、阶跃设定值、输出限幅都处理得好）。
- 有接触、执行器限幅这类不光滑的输入，又必须用 HHT 时：rtol 收紧到 1e-8（补充一：接触样例 rtol 1e-8 时与 DOP853 差 2e-4）。
- 有高速转动构件（初角速度或转动驱动的转速 × 输出间隔 > 1 rad，《多体动力学》书第 3 章线索第 3 条，问渠 CAD 0.5）：
  用 DOP853、rtol 1e-10，并建议加密输出点；HHT（缺省 rtol 1e-6）在 tilt30 上轴向误差 0.36 rad、能量漂移 25 %。
只用于动力学（dynamic、static_then_dynamic）；其他分析不用积分器。
"""

from __future__ import annotations

import math

DYNAMIC = ("dynamic", "static_then_dynamic")
FAST_RAD = 1.0          # 构件角速度 × 输出间隔超过它（rad）：高速转动
FAST_STEP_RAD = 0.5     # 建议的输出点数让每个输出间隔转不到这个角度


def fast_spin(model: dict):
    """模型里给的最大角速度（rad/s：构件初角速度、转动驱动的转速）与它在一个输出间隔里转过的角度；
    超过 FAST_RAD 时返回 {"w_rad_s", "per_step_rad", "steps_needed", "what"}，否则 None"""
    an = model.get("analysis") or {}
    t_end, steps = float(an.get("end_time_s", 1.0)), max(int(an.get("output_steps", 100)), 1)
    best, what = 0.0, ""
    for b in model.get("bodies") or []:
        w = b.get("w0_deg_s")
        if w:
            x = math.radians(math.sqrt(sum(float(c) ** 2 for c in w)))
            if x > best:
                best, what = x, f"构件 {b['id']} 的初角速度"
    for mo in model.get("motions") or []:
        if mo.get("dof") == "rotation" and "speed" in mo:
            x = abs(float(mo["speed"])) * 2 * math.pi / 60
            if x > best:
                best, what = x, f"驱动 {mo['id']} 的转速"
    per = best * t_end / steps
    if per <= FAST_RAD:
        return None
    return {"w_rad_s": best, "per_step_rad": per, "steps_needed": math.ceil(best * t_end / FAST_STEP_RAD), "what": what}


def suggest(model: dict) -> dict:
    """返回 {"integrator", "rtol", "atol", "reason"}；不是动力学分析时返回 {}"""
    an = model.get("analysis") or {}
    if an.get("type") not in DYNAMIC:
        return {}
    flex = [b["id"] for b in model.get("bodies", []) if b.get("flex") and b["flex"].get("type") != "nonlinear_beam"]
    beams = [f["id"] for f in model.get("forces", []) if f.get("type") == "beam"]
    beams += [b["id"] for b in model.get("bodies", []) if (b.get("flex") or {}).get("type") == "nonlinear_beam"]   # ADR-0101
    rough = []
    if model.get("contacts"):
        rough.append("接触")
    for c in model.get("controllers") or []:
        if "output_min" in c or "output_max" in c:
            rough.append("控制器输出限幅")
            break
    fs = fast_spin(model)
    fast_txt = ("{}是 {:.4g} rad/s，每个输出间隔转 {:.3g} rad：高速转动，积分误差和能量漂移会放大，"
                "建议输出点加到 {} 个以上".format(fs["what"], fs["w_rad_s"], fs["per_step_rad"], fs["steps_needed"])) if fs else ""
    solid = {g["id"] for g in model.get("geometries", []) if g.get("type") == "solid"}
    solid_c = [c["id"] for c in model.get("contacts", []) if {c.get("geometry_i"), c.get("geometry_j")} & solid]
    if solid_c and not flex and not beams and not fs:     # ADR-0173：实体接触多点、硬，显式步长被接触卡住
        return {"integrator": "HHT", "rtol": 1e-8, "atol": 1e-10,
                "reason": f"有实体接触 {', '.join(solid_c)}：接触硬、零件轻，"
                          "显式积分器步长被接触卡住，用 HHT 隐式（同 Adams 缺省用隐式 GSTIFF）；接触不光滑，容差 1e-8"}
    belts = [f["id"] for f in model.get("forces", []) if f.get("type") in ("belt", "chain", "cable")]
    if belts and not flex and not beams and not fs:     # ADR-0230：带、链、绳索是只受拉的硬弹簧，显式积分器在粗输出间隔下会接受错步
        return {"integrator": "HHT", "rtol": 1e-8, "atol": 1e-10,
                "reason": f"有皮带、链或绳索 {', '.join(belts[:3])}：只受拉的弹性传动，刚、不光滑，"
                          "用 HHT 隐式积分（同 Adams 缺省用隐式 GSTIFF），容差 1e-8"}
    if not flex and not beams:
        if fs:
            return {"integrator": "DOP853", "rtol": 1e-10, "atol": 1e-12, "fast": fs,
                    "reason": "没有柔性构件和梁元件，用显式积分；" + fast_txt + "，容差收紧到 1e-10（HHT 对高速转动误差大，不要用）"}
        return {"integrator": "DOP853", "rtol": 1e-8, "atol": 1e-10,
                "reason": "没有柔性构件和梁元件，系统不硬，用显式积分（精度高，冲击、限幅都处理得好）"}
    why = []
    if flex:
        why.append(f"柔性构件 {'、'.join(flex[:3])}{' 等' if len(flex) > 3 else ''}")
    if beams:
        why.append(f"{len(beams)} 个梁元件或大变形梁")
    rtol = 1e-7 if beams else 1e-6
    if rough:
        rtol = 1e-8
    reason = f"有{'和'.join(why)}，系统硬，显式积分步长会被压得很小，用 HHT 隐式积分"
    if beams:
        reason += "；梁元件的刚度比例阻尼对速度误差敏感，容差收紧"
    if rough:
        reason += f"；有{'、'.join(rough)}（不光滑），容差再收紧到 1e-8"
    out = {"integrator": "HHT", "rtol": rtol, "atol": rtol * 1e-2, "reason": reason}
    if fs:
        out["fast"] = fs
        out["reason"] += "；另外" + fast_txt + "（HHT 对高速转动误差大）"
    return out


def apply(model: dict) -> str | None:
    """模型没写积分器时按建议填上（原地改），返回理由；写了就不动，返回 None"""
    an = model.get("analysis") or {}
    if an.get("integrator"):
        return None
    s = suggest(model)
    if not s:
        return None
    an["integrator"] = s["integrator"]
    an.setdefault("rtol", s["rtol"])
    an.setdefault("atol", s["atol"])
    return s["reason"]
