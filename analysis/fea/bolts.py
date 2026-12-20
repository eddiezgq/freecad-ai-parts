"""螺栓连接（细则-F11 决定 1–2，ADR-0281）：不建螺栓实体，两组面之间一根沿孔轴的“螺栓”。纯计算，不调用求解器。

- 预紧力：直接给 F0；或拧紧力矩 T + 扭矩系数 K，F0 = T /(K·d)（K 不给缺省，schema 已要求两者同给）。
- 应力截面积：不给时 As = π/4·(d − 0.9382·P)²（ISO 898-1 的定义式）。
- 刚度：轴向 kb = E·As / Lc；横向、弯曲、扭转按直径 ds = √(4As/π) 的圆杆（12EI/L³、EI/L、GJ/L），只为让螺栓在
  这些方向不是机构——侧向力在真实接头里主要靠被连件之间的摩擦传，螺栓的剪力不作强度判据。
- 预紧的做法：轴向弹簧的另一端不接地，接一个“调节节点”。第一步在调节节点上加 −F0，弹簧拉力恰好是 F0（与被连件的刚度无关）；
  第二步把调节节点锁在当时的位置、去掉这个力，再加外载——相当于把螺母拧到位后不再转（ANSYS Bolt Pretension 的“lock”）。
- 结果：预紧力、工作力（第二步的螺栓拉力）、增量、剩余夹紧力（被连件之间接触的法向合力，按离哪根螺栓轴最近分给各螺栓）。
- 松脱：剩余夹紧力 ≤ 预紧力的 0.1 % → 不通过。被连件之间是绑定（分不开）→ 判不了，未知。
- 强度：σ = 工作力 / As；给了拧紧力矩时叠加扭转剪应力 τ = 16T /(π·ds³)——不知道螺纹摩擦占拧紧力矩的多少，把整个拧紧力矩都算进
  螺纹段（偏保守）；等效应力 √(σ² + 3τ²) / 保证应力 = 利用率。直接给预紧力时不知道拧紧扭矩，扭转没法算：轴向已超 → 不通过，
  否则未知。保证应力取登记过来源的表（common/bolt_classes.yaml），查不到 → 未知。
"""

from __future__ import annotations

import math
from functools import cache
from pathlib import Path

import yaml

PATH = Path(__file__).resolve().parent.parent / "common" / "bolt_classes.yaml"
LOOSE_REL = 1e-3          # 剩余夹紧力 ≤ 预紧力的 0.1 % 算松脱（罚函数接触分开后压力就是 0，留一点舍入余量）


def preload_n(c: dict) -> float:
    """预紧力（N）：直接给的，或 T /(K·d)。T 是 N·m，d 是 mm"""
    if c.get("preload_n"):
        return float(c["preload_n"])
    return float(c["tightening_torque_nm"]) * 1000.0 / (float(c["torque_coefficient"]) * float(c["nominal_diameter_mm"]))


def stress_area_mm2(c: dict) -> float:
    if c.get("stress_area_mm2"):
        return float(c["stress_area_mm2"])
    d, p = float(c["nominal_diameter_mm"]), float(c["pitch_mm"])
    if d - 0.9382 * p <= 0:
        raise ValueError(f"螺栓 {c.get('id') or ''}：螺距 {p} mm 对直径 {d} mm 来说太大，算不出应力截面积")
    return math.pi / 4.0 * (d - 0.9382 * p) ** 2


def stiffness(e_mpa: float, nu: float, as_mm2: float, lc_mm: float) -> tuple[list, list]:
    """局部坐标（z = 孔轴）下的平移、转动刚度：轴向 EA/L，其余按圆杆"""
    ds = math.sqrt(4.0 * as_mm2 / math.pi)
    i = math.pi * ds ** 4 / 64.0
    g = e_mpa / (2.0 * (1.0 + nu))
    kl = 12.0 * e_mpa * i / lc_mm ** 3
    kr = e_mpa * i / lc_mm
    return [kl, kl, e_mpa * as_mm2 / lc_mm], [kr, kr, g * 2.0 * i / lc_mm]


@cache
def _classes() -> tuple:
    raw = yaml.safe_load(PATH.read_text(encoding="utf-8"))
    srcs = raw["sources"]
    return tuple({**c, "source": srcs[c["src"]]} for c in raw["classes"])


# 弹性常数用的钢（细则-F11 PR ⑤）：ISO 898-1 的材料类别——8.8 为调质中碳钢，10.9 / 12.9 为调质合金钢，取材料库牌号
CLASS_MATERIAL = {"8.8": "45-QT", "10.9": "42CrMo-QT", "12.9": "42CrMo-QT"}


def coarse_stress_area(size: str) -> float | None:
    """粗牙螺纹规格（"M8"）的公称应力截面积 mm²；表里没有 → None"""
    raw = yaml.safe_load(PATH.read_text(encoding="utf-8"))
    v = (raw.get("coarse_stress_areas") or {}).get(size.upper())
    return None if v is None else float(v)


def proof_stress(cls: str | None, d_mm: float) -> dict | None:
    """性能等级在这个直径下的保证应力：{proof_stress_mpa, source}；没给等级或表里没有 → None"""
    if not cls:
        return None
    for c in _classes():
        if c["class"] != cls:
            continue
        if "d_max_mm" in c and d_mm > c["d_max_mm"]:
            continue
        if "d_min_mm" in c and d_mm <= c["d_min_mm"]:
            continue
        return {"proof_stress_mpa": float(c["proof_stress_mpa"]), "source": c["source"]}
    return None


def strength(b: dict) -> dict:
    """强度核查：{axial_stress_mpa, torsion_stress_mpa?, equivalent_stress_mpa?, proof_stress_mpa?, utilization?, verdict, text}"""
    from analysis.fea import trust
    a = float(b["stress_area_mm2"])
    f = max(float(b["force_n"]), float(b["preload_n"]))                # 外载可能让螺栓卸载，按两步里大的那个核
    sig = f / a
    out = {"axial_stress_mpa": round(sig, 4)}
    ds = math.sqrt(4.0 * a / math.pi)
    tau = None
    if b.get("tightening_torque_nm"):
        tau = 16.0 * float(b["tightening_torque_nm"]) * 1000.0 / (math.pi * ds ** 3)
        out["torsion_stress_mpa"] = round(tau, 4)
    ps = proof_stress(b.get("property_class"), float(b["nominal_diameter_mm"]))
    name = b["id"]
    if ps is None:
        why = "没给性能等级" if not b.get("property_class") else f"性能等级 {b['property_class']}（d = {b['nominal_diameter_mm']:g} mm）的保证应力查不到登记过来源的数"
        return {**out, "verdict": trust.UNKNOWN, "text": f"螺栓 {name}：{why}，强度判不了",
                "fix": "写上性能等级（8.8、10.9、12.9 等）"}
    sp = ps["proof_stress_mpa"]
    out.update(proof_stress_mpa=sp, proof_source=ps["source"])
    if tau is None:
        u = sig / sp
        out["utilization_axial"] = round(u, 4)
        if u > 1:
            return {**out, "verdict": trust.FAIL, "text": f"螺栓 {name}：轴向应力 {sig:.4g} MPa 已超过保证应力 {sp:.4g} MPa（{u:.0%}）",
                    "fix": "加大螺栓规格、提高性能等级或减小预紧力"}
        return {**out, "verdict": trust.UNKNOWN,
                "text": f"螺栓 {name}：轴向应力 {sig:.4g} MPa，为保证应力的 {u:.0%}；直接给的预紧力，不知道拧紧扭矩，螺纹扭转剪应力没算",
                "fix": "改成给拧紧力矩和扭矩系数 K，才能连扭转一起核"}
    eq = math.sqrt(sig ** 2 + 3.0 * tau ** 2)
    u = eq / sp
    out.update(equivalent_stress_mpa=round(eq, 4), utilization=round(u, 4))
    if u > 1:
        return {**out, "verdict": trust.FAIL,
                "text": f"螺栓 {name}：等效应力 {eq:.4g} MPa（轴向 {sig:.4g}、扭转 {tau:.4g}）超过保证应力 {sp:.4g} MPa（{u:.0%}）",
                "fix": "加大螺栓规格、提高性能等级或减小拧紧力矩"}
    return {**out, "verdict": trust.PASS,
            "text": f"螺栓 {name}：等效应力 {eq:.4g} MPa，为保证应力 {sp:.4g} MPa 的 {u:.0%}（拧紧力矩全部按螺纹扭转算，偏保守）"}


def loosening(b: dict) -> dict:
    """松脱核查：剩余夹紧力 ≤ 预紧力的 0.1 % → 不通过；读不到（被连件之间不是接触）→ 未知"""
    from analysis.fea import trust
    name = b["id"]
    rc = b.get("residual_clamp_n")
    if rc is None:
        return {"verdict": trust.UNKNOWN, "text": f"螺栓 {name}：被连件之间不是接触（绑定分不开），剩余夹紧力和松脱判不了",
                "fix": "要判松脱，把被连件之间的连接改成接触"}
    f0 = float(b["preload_n"])
    if rc <= LOOSE_REL * f0:
        return {"verdict": trust.FAIL,
                "text": f"螺栓 {name}：被连件已分开（剩余夹紧力 {rc:.4g} N，预紧力 {f0:.4g} N），螺栓松脱",
                "fix": "加大预紧力、加螺栓或减小外载"}
    return {"verdict": trust.PASS, "text": f"螺栓 {name}：剩余夹紧力 {rc:.4g} N，为预紧力的 {rc / f0:.0%}"}


def items(bolts: list) -> list[dict]:
    """可信度里的两项：螺栓松脱、螺栓强度（每项取最严的一根螺栓）"""
    from analysis.fea import trust
    out = []
    for name, key in (("螺栓松脱", "loosening"), ("螺栓强度", "strength")):
        rs = [b[key] for b in bolts if b.get(key)]
        if not rs:
            continue
        order = {trust.FAIL: 0, trust.UNKNOWN: 1, trust.PASS: 2}
        worst = min(rs, key=lambda r: order[r["verdict"]])
        if worst["verdict"] == trust.PASS:
            text = f"螺栓都通过（共 {len(rs)} 根）；" + worst["text"]
        else:
            text = worst["text"]
        out.append(trust.item(name, worst["verdict"], text, worst.get("fix")))
    return out
