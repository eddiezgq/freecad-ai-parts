"""切削功率与主轴扭矩检查（ADR-0059；M49 P1 包 C，书 4 章 F.4.3）：Kienzle 公式，单位切削力表 analysis/common/kienzle.yaml（每行带出处）。
搬自数字工厂 cae/cam_power.py。材料由使用者在表里选一行（不按牌号自动近似）；没选时功率为待确认。

  车削（主偏角 κr，h = f·sin κr，b = a_p / sin κr）：F_c = k_c1.1 · a_p · f^(1−m_c) · sin(κr)^(−m_c)，P_c = F_c · v_c / 60 000（kW）
  铣削：平均切屑厚度 h_m = 2·f_z·a_e / (D·φ)，φ = arccos(1 − 2a_e/D)（切入角，a_e ≤ D；a_e = D 时就是 2f_z/π），
        k_c = k_c1.1 · h_m^(−m_c)，P_c = a_p · a_e · v_f · k_c / (60·10⁶)（kW）
  钻孔（顶角 σ，κ = σ/2）：h = f/2 · sin κ，k_c = k_c1.1 · h^(−m_c)，P_c = f · D · k_c · v_c / 240 000（kW）
  切槽、切断：直角切削，按车削式取 a_p = 刃宽、κr = 90°
主电机：P_c / η ≤ 额定功率；扭矩 M_c = F_c · d / 2000（车削，d 是这道工序切到的最大直径）或 P_c · 9549 / n（铣削、钻孔），
M_c / η ≤ 主轴最大扭矩（机床文件 spindle.torque_n_m）。超过 80% 提醒。
没有效率：η ≤ 1，所以 P_c（M_c）已超过额定就判错误；没超过时判待确认，并给出够用要的最低效率。
"""

from __future__ import annotations

import math
from functools import cache
from pathlib import Path

import yaml

TABLE = Path(__file__).resolve().parent.parent / "common" / "kienzle.yaml"
NM_PER_KW_RPM = 60000.0 / (2 * math.pi)       # M[N·m] = P[kW] · 9549.3 / n[r/min]


@cache
def _table() -> dict:
    return yaml.safe_load(TABLE.read_text(encoding="utf-8"))


def rows() -> list[dict]:
    """表中各行：key、材料、中文名、kc1.1、mc、出处。"""
    t = _table()
    src = {s["key"]: s["title"] for s in t["sources"]}
    return [{"key": r["key"], "material": r["material"], "material_cn": r.get("material_cn", ""), "kc11_mpa": r["kc11_MPa"],
             "mc": r["mc"], "iso_group": r.get("iso_group", ""), "e_mpa": r.get("E_MPa"), "fp_fc": r.get("fp_fc"),
             "source": "；".join(src[k] for k in str(r["src"]).split("+") if k in src)} for r in t["rows"]]


def row(key: str) -> dict | None:
    return next((r for r in rows() if r["key"] == key), None)


def turning_force_n(kc11, mc, ap, f, kr_deg=90.0):
    """车削主切削力 F_c（N）：b = a_p / sin κr，h = f · sin κr（书 (4.3.3)）"""
    s = math.sin(math.radians(kr_deg))
    return kc11 * ap * f ** (1 - mc) * s ** (-mc)


def turning_kw(kc11, mc, ap, f, vc, kr_deg=90.0):
    return turning_force_n(kc11, mc, ap, f, kr_deg) * vc / 60000.0


def mean_chip_mm(fz, ae, d):
    """铣削平均切屑厚度 h_m = 2·f_z·a_e / (D·φ)，φ = arccos(1 − 2a_e/D)（书 (4.4.3)；a_e 截到 D，连续，a_e = D 时 2f_z/π）"""
    u = min(max(ae / d, 1e-12), 1.0)
    return 2 * fz * u / math.acos(1 - 2 * u)


def milling_kw(kc11, mc, fz, ap, ae, d, vf):
    ae = min(ae, d)
    hm = mean_chip_mm(fz, ae, d)
    return ap * ae * vf * kc11 * max(hm, 1e-3) ** (-mc) / 60e6


def drilling_kw(kc11, mc, f, d, vc, tip_deg=None):
    """钻孔：两刃各切 b = D/2 / sin κ、h = f/2 · sin κ（κ = 顶角/2；没给顶角按 κ = 90°），平均切削速度 v_c/2（书 (4.3.5)）"""
    s = math.sin(math.radians(tip_deg / 2)) if tip_deg else 1.0
    return f * d * kc11 * max(f / 2 * s, 1e-3) ** (-mc) * vc / 240000.0


def _kw(k11, mc, kind, x):
    if kind == "drill":
        return drilling_kw(k11, mc, x["f"], x["d"], x["vc"], x.get("tip_deg"))
    if kind == "turn":
        return turning_kw(k11, mc, x["ap"], x["f"], x["vc"], x.get("kr_deg", 90.0))
    return milling_kw(k11, mc, x["fz"], x["ap"], x["ae"], x["d"], x["vf"])


def _torque_nm(k11, mc, kind, x, p):
    """这道工序要的主轴扭矩 N·m；算不出（没给直径 / 转速）→ None"""
    if kind == "turn":
        if not x.get("d"):
            return None
        return turning_force_n(k11, mc, x["ap"], x["f"], x.get("kr_deg", 90.0)) * float(x["d"]) / 2000.0
    rpm = x.get("rpm")
    if not rpm and x.get("vc") and x.get("d"):
        rpm = 1000.0 * x["vc"] / (math.pi * x["d"])
    return p * NM_PER_KW_RPM / float(rpm) if rpm else None


def _level(need, cap, eff, guard=0.0):
    """need：切削要的量（未除效率）；cap：机床额定；eff：效率或 None；guard（ADR-0188）：need 的不确定度上界，同单位。
    → "error" | "unknown" | "warn" | None。给了 guard：(need ± guard)/eff 都超额定才错误，跨线未知，都在线内通过（不再按 80% 提醒）"""
    g = abs(guard or 0.0)
    if eff is None:
        if need - g > cap:
            return "error"
        return "unknown"
    if (need - g) / eff > cap:
        return "error"
    if g:
        return "unknown" if (need + g) / eff > cap else None
    return "warn" if need / eff > 0.8 * cap else None


def _limit_fields(need, cap, eff, guard):
    """检查条目的 limit、value、margin（ADR-0188 第一节）；没写效率时 value 是没除效率的下界"""
    v = need / eff if eff else need
    return {"limit": cap, "value": round(v, 4), "margin": round((cap - v) / cap, 6), **({"guard": abs(guard)} if guard else {})}


def _power_text(lv, name, p, cap, eff, mname):
    if lv == "error" and eff is None:
        return f"{name}：切削功率约 {p:.2f} kW，已超过 {mname} 主电机 {cap:g} kW（与传动效率无关）——减小切深或进给"
    if lv == "error":
        return f"{name}：切削功率约 {p:.2f} kW，按效率 {eff:g} 要 {p / eff:.2f} kW，超过 {mname} 主电机 {cap:g} kW——减小切深或进给"
    return f"{name}：要 {p / eff:.2f} kW，已到主电机 {cap:g} kW 的 {p / eff / cap:.0%}"


def _torque_text(lv, name, m, cap, eff, mname):
    if lv == "error" and eff is None:
        return f"{name}：主轴要 {m:.0f} N·m 扭矩，已超过 {mname} 主轴最大扭矩 {cap:g} N·m（与传动效率无关）——扭矩受限，降 vc 没用，请降 ap 或 f"
    if lv == "error":
        return f"{name}：主轴要 {m:.0f} N·m 扭矩，按效率 {eff:g} 要 {m / eff:.0f} N·m，超过 {mname} 主轴最大扭矩 {cap:g} N·m——扭矩受限，降 vc 没用，请降 ap 或 f"
    return f"{name}：扭矩要 {m / eff:.0f} N·m，已到主轴最大扭矩 {cap:g} N·m 的 {m / eff / cap:.0%}"


def check(key: str | None, machine: dict, items: list[tuple[str, str, dict]], skipped: list[str] | None = None) -> tuple[list[dict], dict]:
    """items：[(名称, "turn" | "mill" | "drill", 参数)]。车削项带 d（这道工序切到的最大直径）才查扭矩，可带 kr_deg；
    铣削项带 rpm（或 vc、d）才查扭矩；钻孔可带 tip_deg。各项可带 guard_kw、guard_nm（ADR-0188：切削功率、扭矩的不确定度上界，
    来自优化器的认证等），给了就按三值判定，不按 80% 提醒。skipped：算不了功率的工序名（列为待确认）。
    返回 (检查条目, 明细)；没选材料行时只给“待确认”。"""
    r = row(key) if key else None
    if r is None:
        return ([{"line": None, "level": "unknown", "text": "切削功率待确认：没有选 Kienzle 表中的材料行"}],
                {"items": [], "status": "unknown"})
    if "power_kw" not in machine:
        return ([{"line": None, "level": "unknown", "text": f"切削功率待确认：{machine['name']} 的机床文件没有写主电机功率"}],
                {"items": [], "status": "unknown"})
    k11, mc = float(r["kc11_mpa"]), float(r["mc"])
    eff, pmax, tmax = machine.get("eff"), float(machine["power_kw"]), machine.get("torque_nm")
    out, detail = [], []
    no_torque, eff_need = [], []
    for name, kind, x in items:
        p = _kw(k11, mc, kind, x)
        m = _torque_nm(k11, mc, kind, x, p)
        detail.append({"name": name, "cut_kw": round(p, 4), **({"need_kw": round(p / eff, 4)} if eff else {}),
                       **({"torque_nm": round(m, 2)} if m is not None else {}),
                       **({"kr_deg": x["kr_deg"]} if kind == "turn" and "kr_deg" in x else {}),
                       **({"tip_deg": x["tip_deg"]} if kind == "drill" and x.get("tip_deg") else {})})
        gp, gm = float(x.get("guard_kw") or 0.0), float(x.get("guard_nm") or 0.0)
        lv = _level(p, pmax, eff, gp)
        if lv == "unknown" and (eff is None or not gp):
            eff_need.append(p / pmax)
        elif lv == "unknown":
            out.append({"line": None, "level": "unknown", **_limit_fields(p, pmax, eff, gp),
                        "text": f"{name}：要 {p / eff:.2f} ± {gp / eff:.2f} kW，跨在主电机 {pmax:g} kW 上，没下结论（ADR-0188）"})
        elif lv:
            out.append({"line": None, "level": lv, **_limit_fields(p, pmax, eff, gp), "text": _power_text(lv, name, p, pmax, eff, machine["name"])})
        if tmax is None or m is None:
            no_torque.append(name)
            continue
        lv = _level(m, float(tmax), eff, gm)
        if lv == "unknown" and (eff is None or not gm):
            eff_need.append(m / float(tmax))
        elif lv == "unknown":
            out.append({"line": None, "level": "unknown", **_limit_fields(m, float(tmax), eff, gm),
                        "text": f"{name}：扭矩要 {m / eff:.0f} ± {gm / eff:.0f} N·m，跨在主轴最大扭矩 {float(tmax):g} N·m 上，没下结论（ADR-0188）"})
        elif lv:
            out.append({"line": None, "level": lv, **_limit_fields(m, float(tmax), eff, gm),
                        "text": _torque_text(lv, name, m, float(tmax), eff, machine["name"])})
    if eff_need:                                   # 没写效率、也没超额定：给出够用要的最低效率（书 F.4.3 第 2 条）
        out.append({"line": None, "level": "unknown",
                    "text": f"切削功率待确认：{machine['name']} 的机床文件没写传动效率；这些工序要效率不低于 {max(eff_need):.0%} 才够，请按实机填"})
    if no_torque and tmax is None:
        out.append({"line": None, "level": "unknown", "text": f"主轴扭矩待确认：{machine['name']} 的机床文件没写主轴最大扭矩"})
    elif no_torque:
        out += [{"line": None, "level": "unknown", "text": f"{nm}：没有切削直径或转速，主轴扭矩没查"} for nm in no_torque]
    for nm in skipped or []:
        out.append({"line": None, "level": "unknown", "text": f"{nm}：切削功率与扭矩没算"})
    st = "unknown" if any(c["level"] == "unknown" for c in out) else "ok"
    return out, {"items": detail, "status": st, "row": r["key"], "material": r["material"], "kc11_mpa": k11, "mc": mc,
                 "source": r["source"], "machine_kw": pmax, **({"eff": eff} if eff is not None else {}),
                 **({"machine_torque_nm": float(tmax)} if tmax is not None else {}), **({"skipped": list(skipped)} if skipped else {})}
