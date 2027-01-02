"""有限元算例模型（ADR-0093，schema/fea-study.schema.json）：校验、旧 setup 转换、按算例计算并做可信度核查。

只做确定性的事：校验、换算、调用求解、核查。AI 起草算例在别处（F6），起草的算例 provenance.drafted_by = "ai"，
没有人确认（confirmed_by_human = false）的不算。
"""

from __future__ import annotations

import copy
import itertools
import json
import math
import os
import time
from itertools import pairwise
from pathlib import Path

import numpy as np

from analysis.common import materials
from analysis.fea import composite, geometry, hyper, nlmat, safety, trust
from analysis.fea import contact_diag as CD
from analysis.fea import links as LK
from analysis.fea import remote as RP
from analysis.fea.ccx_selftest import contact_selftest
from analysis.fea.topology import smooth

FORMAT = "fea-study/1"
SUPPORT_TYPES = ("fixed", "cyl_support")


LINKS = ("spring", "bushing", "bearing", "joint")      # 连接单元（ADR-0252，细则-F4 PR ③）：b 可缺省 = 接地


class StudyInvalid(ValueError):
    pass


def validate(study: dict) -> None:
    from kb.validation import errors

    errs = errors("fea-study.schema.json", study)
    if errs:
        raise StudyInvalid("算例不符合格式：" + "；".join(errs[:5]))
    ids = [b["id"] for b in study["bodies"]]
    if len(set(ids)) != len(ids):
        raise StudyInvalid("实体的 id 重复")
    for ms in (study.get("geometry_prep") or {}).get("multi_solid") or []:     # 拆装配拆出的新零件（细则-F12）也能被引用
        if ms["action"] == "split":
            ids += [s["id"] for s in ms.get("solids") or []]
    refs = [x["body"] for x in study["supports"] + study.get("loads", [])]
    for c in study.get("connections") or []:
        if c["type"] in LINKS:
            refs += [c["a"]["body"]] + ([c["b"]["body"]] if c.get("b") else [])
            if c.get("b") and c["a"]["body"] == c["b"]["body"]:
                raise StudyInvalid("连接的两侧要在不同的实体上")
            if c["type"] == "spring" and c.get("preload_n") and not c.get("b"):
                raise StudyInvalid(f"弹簧 {c.get('id') or ''} 接地，没有另一端，预载方向不定：请改成力载荷")
            continue
        if c["type"] == "bolt":                                   # 螺栓连接（细则-F11 决定 1）
            refs += [c["head"]["body"], c["thread"]["body"]]
            if c["head"]["body"] == c["thread"]["body"]:
                raise StudyInvalid(f"螺栓 {c.get('id') or ''} 的头部面和螺纹面要在不同的实体上（被连的两个零件）")
            continue
        refs += [c["body"]] if c["type"] == "bolt_preload" else [c["a"]["body"], c["b"]["body"]]
        if c["type"] != "bolt_preload" and c["a"]["body"] == c["b"]["body"]:
            raise StudyInvalid("连接的两侧要在不同的实体上")
    for r in refs:
        if r not in ids:
            raise StudyInvalid(f"没有实体 {r!r}")
    for b in study["bodies"]:
        pl = b.get("plasticity")
        if pl and pl["model"] == "curve":
            eps = [p["plastic_strain"] for p in pl["points"]]
            if eps[0] != 0 or any(b2 <= a2 for a2, b2 in itertools.pairwise(eps)):
                raise StudyInvalid(f"实体 {b['id']} 的塑性曲线：第一个点的塑性应变要为 0，之后递增")
    kinds = {s["type"] for s in study["steps"]}
    _not_yet_f5(study)
    _validate_f11(study)
    _validate_f14(study)
    _validate_f15(study, kinds)
    _validate_f16(study, kinds)
    _validate_f18(study)
    _validate_f19(study)
    _validate_f20(study)
    _validate_shell_beam(study, kinds)
    if "buckling" in kinds:
        if any(b.get("plasticity") for b in study["bodies"]):
            raise StudyInvalid("线性屈曲不能用弹塑性材料（线性屈曲以线弹性为前提）")
        if any(c["type"] in ("contact", "bolt_preload", "bolt") for c in study.get("connections") or []):
            raise StudyInvalid("线性屈曲不能带接触或螺栓预紧（连接要是固定的）")
        if not study.get("loads"):
            raise StudyInvalid("线性屈曲要有参考载荷")
    _validate_cases(study)
    dyn = [s for s in study["steps"] if s["type"] in ("modal", *DYNAMIC)]
    direct = [s for s in dyn if s["type"] == "transient" and s.get("method") == "direct"]     # 完全法：可带接触、塑性（细则-F13 决定 4）
    if len(dyn) > len(direct):
        if any(b.get("plasticity") for b in study["bodies"]):
            raise StudyInvalid("模态与模态叠加的动力学只用于线性模型：不能用弹塑性材料（瞬态可改用完全法）")
        if any(c["type"] in ("contact", "bolt_preload", "bolt") for c in study.get("connections") or []) \
                and not all(s["type"] == "modal" and s.get("prestress") for s in dyn if s not in direct):
            raise StudyInvalid("模态与模态叠加的动力学只用于线性模型：连接只能是绑定；带接触、螺栓预紧的模型只能做勾了“预应力”的模态"
                               "（先做静力，接触按静力结束时的状态冻结）或完全法瞬态")
    for s in dyn:
        if s["type"] in DYNAMIC:
            if any(x["type"] in ("temperature", "face_temperature", "temperature_field") for x in study.get("loads", [])):
                raise StudyInvalid("动力学的分析步不能带温度载荷")
            if moved_any(study):
                raise StudyInvalid("动力学的分析步不能带非零的强制位移")
        if s["type"] == "harmonic" and s["f_max_hz"] <= s["f_min_hz"]:
            raise StudyInvalid("谐响应的上限频率要大于下限频率")
        if s["type"] in ("harmonic", "transient") and not s.get("initial_velocity") and not [x for x in study.get("loads", []) if x["type"] != "mass"]:
            raise StudyInvalid("谐响应、瞬态要有载荷（载荷值为幅值）")
        if s["type"] == "response_spectrum":
            _validate_spectrum(s)
        if s["type"] == "random":
            fs = [p["frequency_hz"] for p in s["asd"]]
            if any(b <= a for a, b in itertools.pairwise(fs)):
                raise StudyInvalid("功率谱的频率要递增")
            if not any(s["direction"]):
                raise StudyInvalid("随机振动的激励方向不能是零向量")
        if s["type"] == "transient":
            ts = [p["time_s"] for p in s["amplitude"]]
            if any(b <= a for a, b in itertools.pairwise(ts)):
                raise StudyInvalid("载荷随时间的变化：时间要递增")
            if s.get("rayleigh") and s["rayleigh"]["f2_hz"] <= s["rayleigh"]["f1_hz"]:
                raise StudyInvalid("瑞利阻尼的第二个频率要大于第一个")
            if s["end_time_s"] / s["time_step_s"] > 20000:
                raise StudyInvalid("瞬态的输出点超过 20000 个：把输出间隔调大")
    pv = study.get("provenance")
    if pv and pv["drafted_by"] == "ai" and not pv["confirmed_by_human"]:
        raise StudyInvalid("这个算例是 AI 起草的，还没有人确认，不计算")
    moved = moved_any(study)
    bolts = any(c["type"] in ("bolt_preload", "bolt", "contact") for c in study.get("connections") or [])   # 预紧、过盈本身就是载荷
    real = [x for x in study.get("loads", []) if x["type"] != "mass"]       # 附加质量本身不是载荷（要有重力才受力）
    if not real and not moved and not bolts and any(s["type"] == "static" for s in study["steps"]):
        raise StudyInvalid("静力分析还没有加载荷")
    for x in study.get("loads", []):
        if x["type"] == "mass" and any(y["type"] == "centrifugal" and y["body"] == x["body"] for y in study["loads"]):
            raise StudyInvalid("附加质量不能与离心载荷用在同一个实体上（ADR-0093 补充十）")


CASED = ("force", "pressure", "torque", "moment", "gravity", "centrifugal", "remote_load", "bearing_load", "temperature",
         "patch_force", "face_temperature", "temperature_field")


def _validate_cases(study: dict) -> None:
    """工况与组合的引用（ADR-0093 补充十一）"""
    cases = [c["id"] for c in study.get("load_cases") or []]
    if len(set(cases)) != len(cases):
        raise StudyInvalid("工况 id 有重复")
    combos = {c["id"]: c for c in study.get("combinations") or []}
    if len(combos) != len(study.get("combinations") or []):
        raise StudyInvalid("组合 id 有重复")
    for l in study.get("loads", []):
        if l["type"] in CASED:
            if cases and "case" not in l:
                raise StudyInvalid(f"有工况时每个载荷都要写 case：{l['type']} 没写")
            if "case" in l and l["case"] not in cases:
                raise StudyInvalid(f"载荷引用的工况 {l['case']} 不存在")
    for c in combos.values():
        bad = [k for k in c["factors"] if k not in cases]
        if bad:
            raise StudyInvalid(f"组合 {c['id']} 引用的工况不存在：{bad}")
        for l in study.get("loads", []):
            if l["type"] == "centrifugal" and c["factors"].get(l.get("case"), 0) < 0:
                raise StudyInvalid(f"组合 {c['id']}：离心载荷的系数不能为负")
    for st in study["steps"]:
        if st.get("combination") and st["combination"] not in combos:
            raise StudyInvalid(f"分析步 {st['id']} 引用的组合 {st['combination']} 不存在")
        if st.get("stages"):
            _validate_stages(study, st, cases)


def _moves(s: dict) -> bool:
    """位移支承给了不为零的位移或转角"""
    return any(v for k, v in s.items() if k in ("ux_mm", "uy_mm", "uz_mm", "rx_deg", "ry_deg", "rz_deg"))


def _validate_history(study: dict, h: dict) -> None:
    """变幅疲劳（ADR-0384）：应力按系数放大，只在线弹性、载荷与应力成正比时成立"""
    cases = [c["id"] for c in study.get("load_cases") or []]
    used = [h["case"]] if "blocks" in h else [c["case"] for c in h["channels"]]
    bad = [c for c in used if c not in cases]
    if bad or len(set(used)) != len(used):
        raise StudyInvalid(f"载荷历程要乘在 load_cases 里的工况上，每个工况一条：{used}")
    low = {}
    if "blocks" in h:
        for i, b in enumerate(h["blocks"], 1):
            if not b["max"] > b["min"]:
                raise StudyInvalid(f"第 {i} 级载荷的最大值要大于最小值")
            if b["cycles"] < 1:
                raise StudyInvalid(f"第 {i} 级载荷的次数不能小于 1：请把整组载荷块对应的时间取长一些")
        low[h["case"]] = min(b["min"] for b in h["blocks"])
    else:
        if len({len(c["points"]) for c in h["channels"]}) > 1:
            raise StudyInvalid("几条载荷历程的点数要相同（同步叠加）")
        if all(min(c["points"]) == max(c["points"]) for c in h["channels"]):
            raise StudyInvalid("载荷历程没有变化，算不了疲劳")
        low = {c["case"]: min(c["points"]) for c in h["channels"]}
    for l in study.get("loads", []):
        if l["type"] == "centrifugal" and low.get(l.get("case"), 0) < 0:
            raise StudyInvalid("离心载荷的历程系数不能为负")
    why = None
    if any(c["type"] in ("contact", "bolt_preload", "bolt") or c.get("preload_n") for c in study.get("connections") or []):
        why = "有接触或预紧"
    elif any(s.get("large_deformation") for s in study["steps"]):
        why = "打开了大变形"
    elif any(b.get("hyperelastic") or b.get("creep") or b.get("isochronous") for b in study["bodies"]):
        why = "用了橡胶、蠕变或长期模量材料"
    elif any(s["type"] in ("displacement", "remote_displacement") and _moves(s) for s in study.get("supports") or []):
        why = "支承给了不为零的位移"
    if why:
        raise StudyInvalid(f"变幅疲劳按系数放大应力，只适用于应力与载荷成正比的模型；这个算例{why}")


def _validate_stages(study: dict, st: dict, cases: list) -> None:
    """分步加载（ADR-0375）"""
    if not any(c["type"] == "contact" for c in study.get("connections") or []):
        raise StudyInvalid("分步加载只对有接触的模型有意义：没有接触时先后不影响结果，请用工况组合")
    if study.get("fatigue"):
        raise StudyInvalid("疲劳这一版不能和分步加载同用：请用两个工况")
    names = [x["id"] for x in st["stages"]]
    if len(set(names)) != len(names):
        raise StudyInvalid(f"分析步 {st['id']} 的各步 id 有重复")
    for x in st["stages"]:
        bad = [k for k in x["factors"] if k not in cases]
        if bad:
            raise StudyInvalid(f"分步加载 {x['id']} 引用的工况不存在：{bad}")
        for l in study.get("loads", []):
            if l["type"] in ("centrifugal", "bearing_load") and x["factors"].get(l.get("case"), 0) < 0:
                raise StudyInvalid(f"分步加载 {x['id']}：离心载荷、轴承载荷的系数不能为负")


def expand_stages(study: dict) -> list[dict]:
    """有分步加载的静力步 → 每一步一条静力（id 是“分析步-这一步”），带上序号；没有的原样"""
    out = []
    for st in study["steps"]:
        for k, x in enumerate(st.get("stages") or []):
            out.append({"id": f"{st['id']}-{x['id']}", "type": "static", "contact_solver": st.get("contact_solver"),
                        "large_deformation": st.get("large_deformation"), "_stage": (st, k)})
        if not st.get("stages"):
            out.append(st)
    return out


def _stage_inner(study: dict, mats: dict, st: dict, k: int) -> dict:
    """分步加载的第 k 步：各工况乘系数，强制位移乘系数"""
    x = st["stages"][k]
    out = _scaled(study, x["factors"])
    f = float(x.get("displacement_factor", 1))
    for s in out["supports"]:
        if s["type"] == "displacement":
            for d in ("ux_mm", "uy_mm", "uz_mm"):
                if d in s:
                    s[d] = s[d] * f
    return _inner(out, mats)


def apply_combination(study: dict, comb_id: str | None) -> dict:
    """按组合把各工况的载荷乘系数，组合里没有的工况去掉；一起求解（不是把结果相加，非线性也成立）。返回新算例"""
    if not comb_id:
        return study
    return _scaled(study, next(c for c in study["combinations"] if c["id"] == comb_id)["factors"])


def _scaled(study: dict, f: dict) -> dict:
    """各工况的载荷乘系数，没写的工况去掉"""
    out = copy.deepcopy(study)
    loads = []
    for l in out.get("loads", []):
        if l["type"] not in CASED:
            loads.append(l)                                        # 附加质量：重量随重力载荷的系数走
            continue
        k = f.get(l.get("case"))
        if k is None or k == 0:
            continue
        for key in ("vector_n", "force_n", "vector_nm", "acceleration_m_s2"):
            if key in l:
                l[key] = [v * k for v in l[key]]
        for key in ("value_mpa", "value_nm", "delta_t_k"):
            if key in l:
                l[key] = l[key] * k
        if l["type"] == "centrifugal":
            l["speed_rpm"] = l["speed_rpm"] * math.sqrt(k)        # 离心力与转速平方成正比
        loads.append(l)
    out["loads"] = loads
    return out


SLID = 0.98            # 压着的地方有这么多在滑，算整面滑动


def stage_slip(steps: list[dict]) -> list[dict]:
    """分步加载：每个带摩擦的接触对在哪一步开始有地方滑、在哪一步整面滑动（细则-F24 决定 4）"""
    out = {}
    for s in steps:
        if not s.get("stage"):
            continue
        for k, p in enumerate((s.get("contact") or {}).get("pairs") or [], 1):
            if "slide_fraction" not in p:
                continue
            name = p.get("id") or str(k)                     # 界面里建的接触没有编号：用序号，不然几对混成一对
            row = out.setdefault((s["stage"]["step"], name), {"step": s["stage"]["step"], "pair": name, "first_partial": None, "first_full": None, "stages": []})
            shut = p["stick_fraction"] + p["slide_fraction"]
            share = p["slide_fraction"] / shut if shut > 0 else None
            row["stages"].append({"stage": s["stage"]["id"], "name": s["stage"]["name"], "slide_share": None if share is None else round(share, 4),
                                  "open_fraction": p["open_fraction"], "max_slip_mm": p["max_slip_mm"], "normal_force_n": p["normal_force_n"]})
            if share is not None and share > 0.01 and row["first_partial"] is None:
                row["first_partial"] = s["stage"]["id"]
            if share is not None and share >= SLID and row["first_full"] is None:
                row["first_full"] = s["stage"]["id"]
    return list(out.values())


def envelope(steps: list[dict]) -> dict | None:
    """多个组合的静力结果取包络：最大应力、最大位移、最小安全系数各由哪个组合控制；表面网格相同时逐点取最大"""
    st = [s for s in steps if s["type"] == "static" and s.get("combination")]
    if len(st) < 2:
        return None
    vm = max(st, key=lambda s: s.get("vm_max_mpa") or 0)
    um = max(st, key=lambda s: s.get("u_max_mm") or 0)
    out = {"combinations": [s["combination"] for s in st],
           "vm_max_mpa": vm.get("vm_max_mpa"), "vm_governing": vm["combination"],
           "u_max_mm": um.get("u_max_mm"), "u_governing": um["combination"]}
    sfs = [s for s in st if s.get("safety_factor") is not None]
    if len(sfs) == len(st):
        sm = min(sfs, key=lambda s: s["safety_factor"])
        out.update(safety_factor=sm["safety_factor"], safety_governing=sm["combination"])
    else:
        out["safety_factor"] = None
        out["safety_withheld"] = "有组合的可信度核查没有通过，包络不给安全系数"
        bad = [str(x["combination"]) for x in st if x.get("safety_factor") is None]
        if bad:                                   # A11：说清是哪几个组合、该怎么改
            out["safety_withheld"] += "；没过的组合：{}——按这些组合各自的改法改好后重算".format("、".join(bad))
    surf = [s.get("surface") or {} for s in st]
    if all(x.get("positions") == surf[0].get("positions") and x.get("vm") for x in surf):
        n = len(surf[0]["vm"])
        out["surface_vm_envelope"] = [max(x["vm"][i] for x in surf) for i in range(n)]
    return out


def moved_any(study: dict) -> bool:
    return any(x["type"] in ("displacement", "remote_displacement") and any(x.get(k) for k in RP.DOFS) for x in study["supports"])


def _axis(a: dict) -> dict:
    return {"origin": list(a["origin_mm"]), "dir": list(a["dir"])}


def internal_loads(study: dict) -> list[dict]:
    """算例的支承与载荷 → 求解器内部的写法（solve.py：mm、N、N·mm、mm/s²；支承和载荷混在一个表里）"""
    out = []
    for x in study["supports"] + study.get("loads", []):
        t = x["type"]
        d = {"type": t}
        if "faces" in x:
            d["faces"] = list(x["faces"])
        if "edges" in x:
            d["edges"] = list(x["edges"])
        if t == "cyl_support":
            d["axis"] = _axis(x["axis"])
            d["dofs"] = list(x.get("dofs") or ["radial"])
            if "band_mm" in x:
                d["band_mm"] = x["band_mm"]
        elif t == "displacement":
            d.update({k: float(x[k]) for k in ("ux_mm", "uy_mm", "uz_mm") if k in x})
        elif t == "remote_displacement":                   # 细则-F19
            d.update({k: x[k] for k in ("point_mm", "behavior", *RP.DOFS) if k in x})
        elif t == "elastic_support":
            d["stiffness_n_per_mm3"] = float(x["stiffness_n_per_mm3"])
        elif t == "force":
            d["vector_n"] = list(x["vector_n"])
        elif t == "pressure":
            d["value_mpa"] = float(x["value_mpa"])
        elif t == "torque":
            d["value_nmm"] = float(x["value_nm"]) * 1000
            d["axis"] = _axis(x["axis"])
        elif t == "moment":
            d["vector_nmm"] = [float(v) * 1000 for v in x["vector_nm"]]
        elif t == "gravity":
            d["acceleration_mm_s2"] = [float(v) * 1000 for v in x["acceleration_m_s2"]]
        elif t == "mass":
            d["mass_t"] = float(x["mass_kg"]) / 1000
            if "point_mm" in x:                            # 细则-F19：质心位置、转动惯量（kg·m² → t·mm²）、连接方式
                d.update(point_mm=list(x["point_mm"]), behavior=x.get("behavior", "deformable"))
                if "inertia_kg_m2" in x:
                    d["inertia_tmm2"] = [float(x["inertia_kg_m2"][k]) * 1e3 for k in ("ixx", "iyy", "izz")]
        elif t == "centrifugal":
            d["speed_rpm"] = float(x["speed_rpm"])
            d["axis"] = _axis(x["axis"])
        elif t == "remote_load":
            d["point_mm"] = list(x["point_mm"])
            if "behavior" in x:
                d["behavior"] = x["behavior"]
            if "force_n" in x:
                d["vector_n"] = list(x["force_n"])
            if "vector_nm" in x:
                d["vector_nmm"] = [float(v) * 1000 for v in x["vector_nm"]]
        elif t == "bearing_load":
            d["vector_n"] = list(x["force_n"])
            d["axis"] = _axis(x["axis"])
        elif t == "temperature":
            d["delta_t_k"] = float(x["delta_t_k"])
        elif t == "face_temperature":                      # 细则-F11 决定 4
            d["temperature_c"] = float(x["temperature_c"])
        elif t == "temperature_field":
            d.update({k: x[k] for k in ("source", "step", "time_s") if k in x})
        elif t == "point_spring":                         # ADR-0184
            d.update({k: x[k] for k in ("name", "point_mm", "direction", "radius_mm", "normal_stiffness_n_per_mm",
                                        "tangential_stiffness_n_per_mm", "preload_n", "compression_only") if k in x})
        elif t == "patch_force":
            d.update({k: x[k] for k in ("name", "point_mm", "radius_mm", "vector_n") if k in x})
        out.append(d)
    return out


def from_setup(setup: dict) -> dict:
    """旧写法（step_path + material + loads 混写）→ 算例模型。旧写法缺省不做网格收敛（ADR-0093 补充）"""
    sup, lds = [], []
    for ld in setup.get("loads") or []:
        x = {"type": ld["type"], "body": "b1", "faces": list(ld.get("faces") or [])}
        if "axis" in ld:
            x["axis"] = {"origin_mm": list(ld["axis"]["origin"]), "dir": list(ld["axis"]["dir"])}
        for k in ("dofs", "band_mm", "vector_n", "value_mpa", "value_nm"):
            if k in ld:
                x[k] = ld[k]
        if ld["type"] == "moment" and "vector_nmm" in ld:
            x["vector_nm"] = [v / 1000 for v in ld["vector_nmm"]]
        (sup if ld["type"] in SUPPORT_TYPES else lds).append(x)
    kind = setup.get("analysis", "static")
    step = {"id": "s1", "type": kind}
    if kind == "modal":
        step["n_modes"] = int(setup.get("n_modes", 6))
    st = {"format": FORMAT, "name": "legacy", "bodies": [{"id": "b1", "step_path": setup["step_path"],
                                                           "material": setup.get("material", "")}],
          "supports": sup, "loads": lds, "steps": [step], "checks": {"convergence": False}}
    if setup.get("mesh"):
        st["mesh"] = {k: v for k, v in setup["mesh"].items() if k in ("size_mm", "element", "hex_type")}
    return st


def _plastic(body: dict, mat: dict) -> list | None:
    """塑性 → 求解器的 (真应力, 塑性应变) 表；理想弹塑性用材料库的屈服强度（没有就报缺数据，不估）"""
    if mat.get("long_term"):                                       # 长期模量法的等时曲线（细则-F14 决定 3）
        return mat["long_term_curve"]
    pl = body.get("plasticity")
    if not pl:
        return None
    if pl["model"] == "perfectly_plastic":
        materials.require(mat, ["yield_strength_mpa"], "弹塑性")
        return [(float(mat["yield_strength_mpa"]), 0.0)]
    return [(float(p["true_stress_mpa"]), float(p["plastic_strain"])) for p in pl["points"]]


def _has_bolts(inner: dict) -> bool:
    """有螺栓预紧（实体截面或螺栓连接）：两步求解、非线性，不附带屈曲 / 模态核查"""
    return bool(inner.get("bolts")) or any(lk["type"] == "bolt" for lk in inner.get("links") or [])


def _bolt_inner(c: dict, ids: list) -> dict:
    """螺栓连接 → 求解器的连接单元：预紧力、应力截面积、螺栓材料的弹性常数（缺数据报缺，不估）"""
    from analysis.fea import bolts as BT
    m = materials.get(c["material"])
    materials.require(m, ["elastic_modulus_mpa", "poisson_ratio"], "螺栓连接")
    bl = {"preload_n": BT.preload_n(c), "stress_area_mm2": BT.stress_area_mm2(c), "e_mpa": float(m["elastic_modulus_mpa"]),
          "nu": float(m["poisson_ratio"]), "nominal_diameter_mm": float(c["nominal_diameter_mm"]), "material": c["material"]}
    for k in ("clamp_length_mm", "property_class", "tightening_torque_nm", "torque_coefficient", "pitch_mm"):
        if c.get(k) is not None:
            bl[k] = c[k]
    return {"type": "bolt", "id": c.get("id"), "a_body": ids.index(c["head"]["body"]), "a_faces": list(c["head"]["faces"]),
            "b_body": ids.index(c["thread"]["body"]), "b_faces": list(c["thread"]["faces"]), "_bolt": bl}


def _linear_inner(study: dict, sp: dict, ids: list) -> dict:
    """应力线性化的线：实体换成下标；没给轴向、起点在圆柱面上时取它的轴线（分环向、轴向用）"""
    out = {**sp, "body": ids.index(sp["body"])}
    if sp.get("axis") is None and sp.get("face"):
        path = study["bodies"][out["body"]]["step_path"]
        f = next((x for x in geometry.faces(path)[0] if x["id"] == sp["face"]), None) if Path(path).is_file() else None
        if f and f["kind"] == "cylinder" and f.get("axis"):
            out["axis"] = f["axis"]
    return out


def _inner(study: dict, mats: dict) -> dict:
    """算例 → 求解器的输入：每个实体各自的支承与载荷、连接（实体用下标）、螺栓预紧"""
    m = study.get("mesh") or {}
    ids = [b["id"] for b in study["bodies"]]
    loads = internal_loads(study)
    owner = [x["body"] for x in study["supports"] + study.get("loads", [])]
    bodies = []
    for b in study["bodies"]:
        bodies.append({"id": b["id"], "step_path": b["step_path"], "material": mats[b["id"]], "plastic": _plastic(b, mats[b["id"]]),
                       **({"creep": b["creep"]} if b.get("creep") else {}),
                       "loads": [ld for ld, o in zip(loads, owner) if o == b["id"]],
                       "refine_faces": list(m.get("refine_faces") or []) if len(ids) == 1 else []})
    conns, bolts, links = [], [], []
    for c in study.get("connections") or []:
        if c["type"] in LINKS:
            lk = {k: v for k, v in c.items() if k not in ("a", "b")}
            lk.update(a_body=ids.index(c["a"]["body"]), a_faces=list(c["a"]["faces"]),
                      b_body=ids.index(c["b"]["body"]) if c.get("b") else None, b_faces=list(c["b"]["faces"]) if c.get("b") else [])
            links.append(lk)
        elif c["type"] == "bolt":                                 # 螺栓连接 → 连接单元（细则-F11 决定 1）：a = 头部面，b = 螺纹面
            links.append(_bolt_inner(c, ids))
        elif c["type"] == "bolt_preload":
            bolts.append({"id": c.get("id"), "body": ids.index(c["body"]), "point_mm": list(c["point_mm"]),
                          "axis_dir": list(c["axis_dir"]), "force_n": float(c["force_n"])})
        else:
            conns.append({"type": c["type"], "id": c.get("id"), "a_body": ids.index(c["a"]["body"]), "a_faces": list(c["a"]["faces"]),
                          "b_body": ids.index(c["b"]["body"]), "b_faces": list(c["b"]["faces"]),
                          "mu": float(c.get("friction_coefficient") or 0), "tolerance_mm": c.get("tolerance_mm")})
    inner = {"bodies": bodies, "connections": conns, "bolts": bolts, "links": links, "mesh": {"size_mm": m.get("size_mm"),
                                                                                       **{k: m[k] for k in ("element", "hex_type", "adaptive", "curvature_elements") if k in m}},
             # 单个实体时模态分析仍用旧的单体接口
             "material": bodies[0]["material"], "loads": bodies[0]["loads"]}
    if study.get("reference_temperature_c") is not None:     # 无应力温度（细则-F11 决定 4）
        inner["reference_temperature_c"] = float(study["reference_temperature_c"])
    if m.get("refine_faces") and len(ids) == 1:
        inner["refine_faces"] = list(m["refine_faces"])
    if m.get("max_elements"):
        inner["max_elements"] = m["max_elements"]
    if study.get("time_limit_s"):
        inner["time_limit_s"] = study["time_limit_s"]
    if study.get("probes"):                  # 截面合力探针的实体换成下标（细则-F11 决定 3）
        inner["probes"] = [{**pr, "section": {"body": ids.index(pr["section"]["body"]), "faces": list(pr["section"]["faces"])}}
                           if pr.get("section") else {**pr, "linearize": _linear_inner(study, pr["linearize"], ids)} if pr.get("linearize")
                           else pr for pr in study["probes"]]
    return inner


AUX_REFINE_LIMIT_S = 300      # 附加的接触区加密重算的封顶时间（F3 以前的总时限）


def _cores() -> int:
    """可用于同时算的核数；环境变量 FAP_FEA_SERIAL=1 时按 1（顺序算：验收里拿它当对照，证明同时算结果逐位相同）"""
    return 1 if os.environ.get("FAP_FEA_SERIAL") == "1" else (os.cpu_count() or 1)


def _plan_levels(pl: dict, lvs: list, ccx: str, base: dict | None = None) -> tuple[list, dict]:
    """收敛核查的加密层：先只划网格数节点，外推各层耗时、内存。有试算（大模型）按试算外推并给各层选求解器；
    没有试算的按第 1 层正式求解的实测（base：节点数、求解耗时、内存峰值）外推、求解器不变（弹塑性等非线性的
    每层载荷增量数差不多，按同一比例外推）。返回 (各层算例, 合计估计 {seconds, mb, nodes, nonlinear})；都没有时估计为空（不问）"""
    from analysis.fea import scale, solve

    ref = pl if pl.get("probe") else None
    if ref is None and base and base.get("solve_seconds") and base.get("nodes") \
            and base["solve_seconds"] * 6.25 * len(lvs) >= scale.LEVELS_ASK_SECONDS:
        # 加密层节点数一般不到第 1 层的 2.5 倍（耗时 ≤ 6.25 倍）：第 1 层算得快的，加密层合计到不了要问的时间，不必先划网格估
        sv = base.get("solver") or "SPOOLES"
        ref = {"linear_static": False, "nonlinear": bool(base.get("nonlinear")),
               "probe": {"nodes": base["nodes"], "runs": {"SPOOLES" if sv.startswith("SPOOLES") else sv:
                                                          {"seconds": base["solve_seconds"], "peak_mb": base.get("solve_peak_mb"),
                                                           "ok": True}}}}
    if ref is None:
        return lvs, {}
    out, tot, mbs, ns = [], 0.0, [], []
    for lv in lvs:
        solve.stage("网格收敛核查：划分加密网格")
        n = solve.solve_bodies(lv["bodies"], {**lv, "dry": True}, ccx)["nodes"]
        e = scale.choose(dict(ref), n)
        tot += e.get("seconds") or 0.0
        mbs.append(e.get("mb") or 0)
        ns.append(n)
        out.append({**lv, **scale.solver_setup(e)} if ref is pl else lv)
    return out, {"seconds": round(tot, 1), "mb": max(mbs) if mbs else None, "nodes": max(ns) if ns else 0,
                 "nonlinear": pl.get("nonlinear"), "each_mb": mbs}


def _solve_levels(lvs: list, est: dict, ccx: str, levels: int):
    """细则-F3 第二节第 5 条：第 2、3 层互不依赖，内存够（各层估计之和不超过可用的七成）、有两个以上核就同时算
    （各一个单线程求解进程，结果与顺序算逐位相同）；否则按顺序。按层的顺序交回 (结果, 表面结果)"""
    from concurrent.futures import ThreadPoolExecutor

    from analysis.fea import solve

    def one(k, lv):
        solve.stage(f"网格收敛核查：第 {k + 2}/{levels} 层（在最大应力处加密）")
        st_k, surf_k, aux_k = solve.solve_bodies(lv["bodies"], lv, ccx)
        aux_k.pop("error_parts", None)
        st_k["_aux"] = aux_k                       # 疲劳用最细一层的应力张量（细则-F11），出结果前取走
        return st_k, surf_k

    avail = solve.available_mb()
    need = sum(est.get("each_mb") or [])
    parallel = len(lvs) > 1 and _cores() >= 2 and (avail is None or need <= solve.MEM_SHARE * avail)
    if not parallel:
        return [one(k, lv) for k, lv in enumerate(lvs)]
    with ThreadPoolExecutor(max_workers=len(lvs)) as ex:
        futs = [ex.submit(solve.run_in_thread_like_me(one), k, lv) for k, lv in enumerate(lvs)]
        try:
            return [f.result() for f in futs]
        except BaseException:
            solve.CANCEL.set()          # 一层出错（或停止）：另一层也停下，不留半截
            for f in futs:
                f.exception()
            solve.CANCEL.clear()
            raise


def _early_buckling(inner: dict, ccx: str, stats0: dict, pl: dict, est: dict):
    """细则-F3 第二节第 5 条：附带屈曲核查只依赖第 1 层的网格与载荷，和收敛核查的加密层互不依赖——第 1 层已有明显压应力时，
    和加密层同时算（另一个单线程求解进程）。用不用由外层按最终结果的压应力判断定（与原来顺序算完全相同）；
    内存不够（屈曲按直接法估计加各加密层之和超过可用的七成）或只有一个核时不提前"""
    from concurrent.futures import ThreadPoolExecutor

    from analysis.fea import safety, solve

    if inner.get("nlgeom") or any(b.get("plastic") for b in inner["bodies"]) or not safety.compressive(stats0):
        return None
    if _cores() < 2:
        return None
    avail = solve.available_mb()
    need = ((pl.get("estimates") or {}).get("SPOOLES") or {}).get("mb") or 0
    need += sum(est.get("each_mb") or [])
    if avail is not None and need > solve.MEM_SHARE * avail:
        return None
    ex = ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(solve.run_in_thread_like_me(_buckling_check), inner, ccx, stats0)
    ex.shutdown(wait=False)
    return fut


def run_static(step_path: str, inner: dict, ccx: str, checks: dict) -> tuple[dict, dict, dict]:
    """静力 + 可信度核查。返回 (这一步的结果, 表面结果, 核查)"""
    from analysis.fea import scale, solve

    conv = checks.get("convergence", True)
    levels = int(checks.get("levels", 3))
    r = float(checks.get("refine_ratio", 1.6))
    tol = float(checks.get("tolerance_ratio", 0.05))
    btol = float(checks.get("balance_tolerance_ratio", 1e-3))
    pre_note = None
    conv_declined = None
    buckle_fut = None
    # 细则-F3 第二节第 3、4 条：算前试算外推耗时与内存、选求解器；界面里估计超过 1 分钟先问
    try:
        pl = scale.plan(inner["bodies"], inner, ccx)
    except solve.Cancelled:
        raise
    except Exception as e:  # noqa: BLE001 — 估计本身失败（如试算的粗网格划不出）不挡正式计算：不估、照常算
        pl = {"plan_error": f"{type(e).__name__}: {e}"[:200]}
    try:
        scale.confirm(pl, "静力第 1 层网格" if conv else "静力")
    except scale.Declined as e:
        raise solve.Cancelled(str(e)) from None
    if pl.get("solver"):
        inner = {**inner, **scale.solver_setup(pl)}
    if any(b.get("plastic") for b in inner["bodies"]) and not inner.get("nlgeom"):
        # ADR-0249 F2-6（线索 #62(2)）：弹塑性前先线弹性；最大应力低于屈服就直接给线弹性结果，说“不屈服”
        lin = copy.deepcopy(inner)
        for b in lin["bodies"]:
            b["plastic"] = None
        ls, _ls, _ = solve.solve_bodies(lin["bodies"], lin, ccx)
        ys = min(float(b["plastic"][0][0]) for b in inner["bodies"] if b.get("plastic"))   # 塑性表的第一点 = 初始屈服
        if ls["vm_peak_all_mpa"] < ys:
            inner = lin
            pre_note = None if any(b["material"].get("long_term") for b in inner["bodies"]) else (f"先按线弹性算：全部节点的最大应力 {ls['vm_peak_all_mpa']:.4g} MPa 低于屈服强度 {ys:.4g} MPa，不屈服——"
                        "直接给线弹性结果，没有做弹塑性计算")
    inner = {**inner, "error_estimate": True}             # 线性静力顺带给误差分布（细则-F14 决定 4）；不合条件的求解器自己不算
    adapt = (inner.get("mesh") or {}).get("adaptive")
    ad_items, ad_notes = [], []
    if adapt is not None:                                 # 按误差自动加密，代替三层网格收敛核查
        from analysis.fea import adaptive

        conv = False
        runs, stats, surface, ad_items, ad_notes = adaptive.run(inner, ccx, adapt, tol)
    else:
        solve.stage("静力：第 1 层网格" if conv else "静力")
        stats, surface, aux0 = solve.solve_bodies(inner["bodies"], inner, ccx)
        aux0.pop("error_parts", None)
        stats["_aux"] = aux0
        runs = [stats]
    center = stats["vm_max_at"]
    if conv:
        h0 = stats["mesh_size_mm"]
        s0 = stats["vm_max_local_h_mm"]
        rad = max(2 * h0, 4 * s0)
        stats["vm_at_track_mpa"], stats["track_local_h_mm"] = stats["vm_max_mpa"], s0   # 第 0 层：原网格，只补算加密球内的最大值
        lvs = []
        for k in range(1, levels):
            lv = copy.deepcopy(inner)
            lv["refine"] = {"center_mm": center, "radius_mm": rad, "size_mm": s0 / r ** k}
            lv["exclude_h_mm"] = h0
            lv["track_point_mm"], lv["track_radius_mm"] = center, rad
            lvs.append(lv)
        try:
            lvs, est = _plan_levels(pl, lvs, ccx, runs[0])
            scale.confirm(est, f"网格收敛核查第 2–{levels} 层", scale.LEVELS_ASK_SECONDS)
        except scale.Declined as e:
            conv, conv_declined = False, str(e)
        else:
            buckle_fut = _early_buckling(inner, ccx, stats, pl, est)
            for st_k, surf_k in _solve_levels(lvs, est, ccx, levels):
                runs.append(st_k)
                stats, surface = st_k, surf_k
    items = [trust.balance(stats["balance"], btol), trust.mesh_quality(stats["mesh_quality"])]
    nl = stats.get("nonlinear")
    if nl:
        if nl["completed"]:
            items.append(trust.item("载荷加完", trust.PASS, "全部载荷都加上了", load_fraction_reached=1.0))
        elif nl.get("plasticity") and nl["load_fraction_reached"] >= 0.5:
            # ADR-0249 F2-6（线索 #62(1)）：弹塑性停在 x 倍目标载荷——说清这是塑性极限、极限载荷是多少
            x = nl["load_fraction_reached"]
            items.append(trust.item("载荷加完", trust.FAIL,
                                    f"只加到目标载荷的 {x:.3g} 倍就加不上去了：这是塑性极限（全截面屈服、变形不再受限）——"
                                    f"塑性极限载荷约为目标载荷的 {x:.3g} 倍；要承受目标载荷，加大截面或换屈服强度更高的材料",
                                    "要承受目标载荷，加大截面或换屈服强度更高的材料", load_fraction_reached=x, plastic_limit_ratio=x))
        else:
            items.append(trust.item("载荷加完", trust.FAIL,
                                    "只加到 {:.1%} 的载荷就算不下去了：结构在这一载荷下失去承载（塑性垮塌、失稳）或数值不收敛".format(
                                        nl["load_fraction_reached"]),
                                    "先看停下时的变形图：是垮塌或失稳就加大截面、加支承；变形正常的，减小载荷步长再算",
                                    load_fraction_reached=nl["load_fraction_reached"]))
    notes = list(ad_notes)
    items += ad_items
    if conv:
        vals = [x["vm_at_track_mpa"] for x in runs]
        hs = [x["track_local_h_mm"] for x in runs]
        it_s = trust.convergence(vals, r, tol, "最大应力", hs)
        ce = _concave_edges(inner)
        line_load = any(ld.get("edges") for b in inner["bodies"] for ld in b.get("loads", []))

        def worst():                                             # 加密球内最细一层的最大点（第 1 层单元粗，它的最大点可能离棱一个单元）
            at = runs[-1]["vm_max_at"]
            return at if math.dist(at, center) <= rad else center

        corner = _corner_item(worst(), ce, vals, hs, it_s)       # 细则-F26 决定 2：几何上已经看得出是尖角，不必再算第 4 层
        if it_s["verdict"] == trust.FAIL and len(runs) < 4 and not corner:
            # ADR-0249 F2-1：光滑的应力集中在前三层也可能“越加密越大”（带孔板 61.0 / 62.0 / 63.2），先加第 4 层再判
            lv = copy.deepcopy(inner)
            lv["refine"] = {"center_mm": center, "radius_mm": rad, "size_mm": s0 / r ** len(runs)}
            lv["exclude_h_mm"] = h0
            lv["track_point_mm"], lv["track_radius_mm"] = center, rad
            try:
                (lv,), est4 = _plan_levels(pl, [lv], ccx, runs[0])
                scale.confirm(est4, "网格收敛核查第 4 层", scale.LEVELS_ASK_SECONDS)
                solve.stage("网格收敛核查：加第 4 层再判")
                st_k, surf_k, _ = solve.solve_bodies(lv["bodies"], lv, ccx)
            except (solve.TooBig, RuntimeError) as e:
                it_s = trust.item("网格收敛（最大应力）", trust.UNKNOWN,
                                  f"前三层越加密越大；想加第 4 层再判，没算成（{e}）：不能断定是奇异点还是网格不够细",
                                  "调小网格尺寸让第 4 层算得成，或检查该处是否有尖角、点载荷", values=vals)
            else:
                runs.append(st_k)
                stats, surface = st_k, surf_k
                vals.append(st_k["vm_at_track_mpa"])
                hs.append(st_k["track_local_h_mm"])
                it_s = trust.convergence(vals, r, tol, "最大应力", hs)
                corner = _corner_item(worst(), ce, vals, hs, it_s)
        if corner:
            it_s = corner
        elif it_s["verdict"] == trust.FAIL and not line_load:
            d = geometry.distance_to_edges(worst(), ce)
            far = {"values": vals, "concave_edge_distance_mm": d if math.isfinite(d) else None}
            if trust.looks_singular(vals, hs):
                it_s = trust.item("网格收敛（最大应力）", trust.UNKNOWN,
                                  f"加密 {len(vals)} 层，应力涨得越来越快，像是尖角或点载荷造成的应力奇异，但在几何上没找到：这一点的应力先不要用",
                                  "检查该处是否有很小的尖角、点载荷或支承边，改掉后再算", growth_slopes=trust.growth_slopes(vals, hs), **far)
            else:
                it_s = trust.item("网格收敛（最大应力）", trust.UNKNOWN,
                                  f"加密 {len(vals)} 层仍在长，但附近没有凹棱或线载荷：多半是网格还不够细（不是奇异点），再加密网格",
                                  "再加密网格", **far)
        items.append(it_s)
        far_ce = [e for e in ce if geometry.distance_to_edges(center, [e]) > rad]
        if far_ce:                                        # ADR-0249 F2-2：凹棱是奇异线，会污染别处的收敛（线索 #58）
            notes.append("零件上有 {} 条没倒圆的凹棱不在收敛核查的加密区内（如 {}）：那里的应力理论上无穷大，"
                         "不要读那里的应力；离它近的结果也可能偏".format(len(far_ce), far_ce[0]["points"][len(far_ce[0]["points"]) // 2]))
        items.append(trust.convergence([x["u_max_mm"] for x in runs], r, tol, "最大位移"))
        # 最细一层里别处（没有加密的地方）的应力比核查的那一点还大：那一处没有核查过收敛
        top, at = runs[-1]["vm_max_mpa"], runs[-1]["vm_max_at"]
        if math.dist(at, center) > rad and (other := _other_peak_item(top, at, vals[-1], tol)):
            items.append(other)
    elif adapt is not None:
        pass                                              # 核查项由 adaptive 给
    elif conv_declined:
        items.append(trust.item("网格收敛", trust.UNKNOWN, f"没有做网格收敛核查：{conv_declined}",
                                "有时间时重算并让收敛核查算完"))
    else:
        items.append(trust.item("网格收敛", trust.UNKNOWN, "没有做网格收敛核查（checks.convergence = false）",
                                    "打开网格收敛核查（checks.convergence = true）后重算"))
    if stats.get("contact", {}).get("pairs"):            # ADR-0249 F2-7：集中接触的分辨率，不够时在接触点加密重算一次
        hz = _contact_hertz(inner, stats)
        it_c = safety.contact_resolution_item(hz)
        if it_c and it_c["verdict"] == trust.UNKNOWN:
            balls = [{"center_mm": p["at"], "radius_mm": 3 * p["hertz"]["a_mm"],
                      "size_mm": p["hertz"]["a_mm"] / safety.CONTACT_REFINE_A_OVER_H} for p in hz if p.get("at")]
            lv = copy.deepcopy(inner)
            lv["refine_balls"] = list(lv.get("refine_balls") or []) + balls
            # 这是锦上添花的加密重算（主结果已有）：照 F3 以前的 300 秒封顶，界面里也一样——接触非线性在细网格上可能算几十分钟
            # （12-12 Hertz 球压平面：3.9 万节点 1500 秒），不能因为时限放宽到 1800 秒、界面不设时限就默默多算这么久
            lv["hard_limit_s"] = AUX_REFINE_LIMIT_S
            try:
                st_r, surf_r, _ = solve.solve_bodies(lv["bodies"], lv, ccx)
            except (solve.TooBig, RuntimeError) as e:
                notes.append(f"接触区想加密到接触半径的 1/5 再算，没算成（{e}）")
            else:
                hz_r = _contact_hertz(lv, st_r)
                it_r = safety.contact_resolution_item(hz_r)
                if it_r:
                    stats, surface, it_c = st_r, surf_r, it_r
                    notes.append("接触区按 Hertz 估计的接触半径加密后重算（接触点附近单元 ≤ 接触半径的 1/5），"
                                 "应力、位移、接触压力都取加密后的结果；上面的网格收敛核查是加密前做的")
        if it_c:
            items.append(it_c)
    if stats.get("contact"):                             # 细则-F4：求解器接触自检、作用—反作用、穿透、稳定弹簧
        cs = stats["contact"]
        fast = stats.get("solver") == solve.FAST           # 快解法不用 CalculiX，不必查它的接触
        if fast:
            notes.append("接触用只在接触面上迭代的快解法算（线弹性、小变形；罚刚度、摩擦与 CalculiX 那条路相同）")
        for it in (None if fast else CD.ccx_item(contact_selftest(ccx), True), CD.action_reaction_item(cs.get("pairs") or []),
                   CD.pressure_item(cs.get("pairs") or []),
                   CD.penetration_item(cs.get("pairs") or [], bool(cs.get("penalty_raised"))),
                   CD.stab_item((cs.get("stabilized") or {}).get("share"), (cs.get("stabilized") or {}).get("bodies") or [])):
            if it:
                items.append(it)
        notes += cs.get("notes") or []
        if (cs.get("stabilized") or {}).get("share") is None and cs.get("stabilized"):
            items.append(trust.item("稳定弹簧", trust.UNKNOWN, "加了稳定弹簧，但读不到总载荷，弹簧分走多少力没法判", "检查载荷与支承"))
    it_rp = RP.item(stats.get("remote_points") or [])    # 细则-F19：刚性连接的平衡
    if it_rp:
        items.append(it_rp)
    if stats.get("links"):                               # 细则-F4 PR ③：锁住方向的罚刚度够不够；没给刚度的轴承按理想刚性
        it_l = LK.link_item(stats["links"], float(stats.get("mesh_size_mm") or 0))
        if it_l:
            items.append(it_l)
        notes += LK.notes(inner.get("links") or [])
    cb = [b for b in stats.get("bolts") or [] if b.get("kind") == "connector"]
    if cb:                                               # 细则-F11 决定 2：螺栓松脱、螺栓强度
        from analysis.fea import bolts as BT
        items += BT.items(cb)
        notes.append("螺栓连接按一根沿孔轴的弹簧算（EA/L，不建螺纹）；剩余夹紧力取被连件之间接触的法向合力，"
                     "接触面按离哪根螺栓轴最近分给各螺栓")
    if stats.get("temperatures"):                        # 细则-F11 决定 4、5：温度相关性能
        ti, tn = _temperature_trust(stats["temperatures"], inner)
        items += ti
        notes += tn
    if pre_note:
        notes.insert(0, pre_note)
    tr = {"verdict": trust.verdict(items), "items": items, "notes": notes,
          "checked_at": center if conv else None,
          "levels": [{"mesh_size_mm": x["mesh_size_mm"], "local_h_mm": h_, "elements": x["elements"],
                      "vm_checked_mpa": v_, "vm_max_mpa": x["vm_max_mpa"], "u_max_mm": x["u_max_mm"]}
                     for x, v_, h_ in zip(runs, vals if conv else [x["vm_max_mpa"] for x in runs],
                                          hs if conv else [x["vm_max_local_h_mm"] for x in runs])]}
    if pl.get("seconds") and pl.get("probe"):              # 算前估计与第 1 层实测（细则-F3 验收“估计”）
        stats["estimate"] = {"nodes": pl["nodes"], "solver": pl.get("solver"), "seconds": pl["seconds"], "mb": pl.get("mb"),
                             "probe_nodes": pl["probe"]["nodes"], "per_increment": bool(pl.get("nonlinear")),
                             "actual_seconds": runs[0].get("solve_seconds"),
                             "actual_mb": runs[0].get("solve_peak_mb")}
    if buckle_fut is not None:
        stats["_buckle_future"] = buckle_fut      # 外层按最终结果决定用不用（_buckling_check 的说明）
    for x in runs:                                       # 只留最终结果的应力张量（疲劳用）
        if x is not stats:
            x.pop("_aux", None)
    return stats, surface, tr


def _contact_hertz(inner: dict, stats: dict) -> list[dict]:
    """每个接触对：曲面（球 / 圆柱）压平面时按 Hertz 估接触半径（ADR-0249 F2-7）。对称面每过一个，合力乘 2（四分之一模型 × 4）"""
    out = []
    pairs = stats.get("contact", {}).get("pairs") or []
    conns = [c for c in inner.get("connections") or [] if c["type"] == "contact"]
    for c, pr in zip(conns, pairs):
        sides = []
        for side in ("a", "b"):
            b = inner["bodies"][c[f"{side}_body"]]
            try:
                info = {f["id"]: f for f in geometry.faces(b["step_path"])[0]}
            except Exception:  # noqa: BLE001
                info = {}
            kinds = [info.get(f, {}) for f in c[f"{side}_faces"]]
            sides.append((b, kinds))
        for b, ks in sides:
            for k in ks:
                if k.get("kind") == "sphere" and not k.get("radius_mm"):
                    k["radius_mm"] = geometry.sphere_radius(b["step_path"], k["id"])
        curved = [(b, k) for b, ks in sides for k in ks if k.get("kind") in ("sphere", "cylinder") and k.get("radius_mm")]
        plane = [k for _b, ks in sides for k in ks if k.get("kind") == "plane"]
        if len(curved) != 1 or not plane:
            continue
        body, face = curved[0]
        nsym = sum(1 for ld in body.get("loads", []) if ld["type"] == "symmetry")
        F = abs(pr["normal_force_n"]) * 2 ** min(nsym, 2)
        if F <= 0:
            continue
        other = sides[1][0] if sides[0][0] is body else sides[0][0]
        m1, m2 = body["material"], other["material"]
        length = None
        if face["kind"] == "cylinder":
            bb = np.asarray(face["bbox"], float)
            length = float(abs((bb[3:] - bb[:3]) @ np.asarray(face.get("axis") or [0, 0, 1], float)))
            if not length:
                continue
        hz = safety.hertz(face["kind"], float(face["radius_mm"]), F, float(m1["elastic_modulus_mpa"]), float(m1["poisson_ratio"]),
                          float(m2["elastic_modulus_mpa"]), float(m2["poisson_ratio"]), length)
        ys = [float(m["yield_strength_mpa"]) for m in (m1, m2) if m.get("yield_strength_mpa")]
        out.append({"hertz": hz, "local_h_mm": float(pr["local_h_mm"]), "at": pr.get("max_pressure_at"),
                    "yield_mpa": min(ys) if ys else None})
    return out


def _corner_item(at, ce: list, vals: list, hs: list, it: dict) -> dict | None:
    """最大应力贴着没倒圆的内角、又一层比一层大：应力奇异点，说出是哪条棱（细则-F26 决定 2）。不是这种情形、或已经收敛时返回 None"""
    if it["verdict"] == trust.PASS or any(b <= a for a, b in pairwise(vals)):
        return None
    d, e, q = geometry.nearest_edge(at, ce)
    if e is None or d > 3 * hs[-1]:
        return None
    c = e.get("circle")
    x, y, z = q
    if c:
        cx, cy, cz = c["center_mm"]
        text = (f"加密 {len(vals)} 层仍越加密越大：最大应力离凹棱（没倒圆的内角）{d:.3g} mm，是应力奇异点，这一点的应力不能当设计依据。"
                f"这条凹棱是半径 {c['radius_mm']:.4g} mm 的圆棱，圆心 ({cx:.4g}, {cy:.4g}, {cz:.4g})，最近处 ({x:.4g}, {y:.4g}, {z:.4g})")
    else:
        text = (f"加密 {len(vals)} 层仍越加密越大：最大应力离凹棱（没倒圆的内角）{d:.3g} mm，是应力奇异点，这一点的应力不能当设计依据。"
                f"这条凹棱长 {e['length_mm']:.4g} mm，最近处 ({x:.4g}, {y:.4g}, {z:.4g})")
    return {**it, "verdict": trust.FAIL, "text": text, "fix": "把这条棱倒圆后再算，或只看离开它的应力", "concave_edge_distance_mm": d,
            "concave_edge_at_mm": q}


def _concave_edges(inner: dict) -> list[dict]:
    """各实体 STEP 上的凹棱（ADR-0249）；读不出就当没有（不影响计算）"""
    out = []
    for b in inner["bodies"]:
        if b.get("step_path") and not b.get("kind"):
            try:
                ce = geometry.concave_edges(b["step_path"])
                organic = smooth.load(b["step_path"])
                if organic is not None:                           # 小平面之间的折痕：复核时已经挪成光滑面，不算没倒圆的内角
                    ce = [e for e in ce if np.median(organic.off(np.array(e["points"], float))[0]) > 0.6 * organic.step.max()]
                out += ce
            except Exception:  # noqa: BLE001, S110  读不出凹棱不影响计算
                pass
    return out


def _linear_corners(rows: list, inner: dict) -> None:
    """线的端点离没倒圆的内角不到两倍单元尺寸：那里理论应力无穷大，判定改成未知（细则-F13 决定 5）"""
    from analysis.fea import linearize as LN

    ce = _concave_edges(inner)
    for r in rows:
        if r.get("error") or not ce:
            continue
        near = min(geometry.distance_to_edges(r[k], ce) for k in ("start_mm", "end_mm"))
        if near < LN.END_CLEAR_H * r["local_h_mm"]:
            r["unreliable"].append(f"线的端点离没倒圆的内角只有 {near:.3g} mm：那里理论应力无穷大，线性化的弯曲、峰值没有意义")
            LN.finish(r)


def run_buckling(inner: dict, ccx: str, n_modes: int) -> tuple[dict, dict]:
    """线性屈曲：参考载荷 × 系数 = 屈曲载荷。核查：网格质量；系数 < 1 表示参考载荷下就会失稳（这是结论，不是可信度）"""
    from analysis.fea import solve

    stats, _s, _n = solve.solve_bodies(inner["bodies"], dict(inner, buckle=n_modes), ccx)
    lf = stats["load_factors"]
    stats["buckles_under_reference_load"] = bool(lf and min(lf) < 1)
    items = [trust.mesh_quality(stats["mesh_quality"]),
             trust.item("网格收敛", trust.UNKNOWN, "屈曲系数没有做网格收敛核查",
                        "用两种网格尺寸各算一次屈曲，比较屈曲系数")]
    return stats, {"verdict": trust.verdict(items), "items": items}


def _solid_collapse(study: dict, mats: dict, ccx: str, st: dict, convergence: bool) -> tuple[dict, dict]:
    """实体零件的压溃：屈曲形状和加缺陷后的加载用同一套网格（尺寸写死）"""
    from analysis.fea import collapse, solve

    inner = _inner(study, mats)
    lin = {**inner, "bodies": [{**b, "plastic": None} for b in inner["bodies"]]}

    def buckle(refine):
        s, _a, _b = solve.solve_bodies(lin["bodies"], {**lin, "buckle": 5, "shapes": True, "probe_scale": refine}, ccx)
        return {**s, "shapes": s.pop("_shapes")}

    def nonlinear(shape, amp, top, refine):
        big = _inner({**study, "loads": collapse.scale_loads(study["loads"], top)}, mats)
        r = solve.solve_bodies(big["bodies"], {**big, "nlgeom": True, "rates_only": True, "strength_optional": True, "probe_scale": refine,
                                               "imperfection": {"shape": shape, "amplitude_mm": amp}}, ccx)
        return {"rows": [(t * top, v / top) for t, _u, v in r["rates"]], "u": [u for _t, u, _v in r["rates"]],
                "completed": r["completed"], "seconds": r["seconds"], "nodes": r["nodes"]}

    return collapse.run(st, buckle, nonlinear, convergence=convergence)


def _crack_normal(study: dict, mats: dict, ccx: str, crk: dict) -> dict:
    """没写裂纹面法向：先算没有裂纹的零件，取该处最大主应力的方向（细则-F16 决定 1）"""
    from analysis.fea import solve

    solve.stage("断裂：没有裂纹的零件（定裂纹面方向）")
    inner = _inner({k: v for k, v in study.items() if k != "probes"}, mats)
    st = solve.solve_bodies(inner["bodies"], {**inner, "strength_optional": True, "probes": [{"id": "crack", "point_mm": crk["center_mm"]}]}, ccx)[0]
    s = st["probes"][0]["stress_mpa"]
    w, v = np.linalg.eigh([[s["xx"], s["xy"], s["zx"]], [s["xy"], s["yy"], s["yz"]], [s["zx"], s["yz"], s["zz"]]])
    n = v[:, 2] * (1 if v[int(np.abs(v[:, 2]).argmax()), 2] > 0 else -1)
    return {**crk, "normal": [round(float(x), 9) for x in n], "normal_source": "principal", "nominal_stress_mpa": round(float(w[2]), 4)}


def _run_crack(study: dict, mats: dict, ccx: str, st: dict) -> tuple[dict, dict, dict]:
    """断裂、裂纹扩展分析步（细则-F16）：每次计算只开一条裂纹"""
    from analysis.fea import collapse, fracture, solve
    from analysis.fea import crack as CK

    crk = next(c for c in study["cracks"] if c["id"] == st["crack"])
    body = next(b for b in study["bodies"] if b["id"] == crk["body"])
    mat = mats[body["id"]]
    fm = fracture.material(body, mat)
    if not crk.get("normal"):
        crk = _crack_normal(study, mats, ccx, crk)

    def with_crack(c, inner, **extra):
        bodies = [{**b, "crack": c} if b["id"] == body["id"] else b for b in inner["bodies"]]
        return solve.solve_bodies(bodies, {**inner, "strength_optional": True, **extra}, ccx)

    base = {k: v for k, v in study.items() if k != "probes"}

    def solve_crack(c):
        stats, surface, aux = with_crack(c, _inner(base, mats))
        f = aux["crack"]
        far = [v for n, v in aux["vm"].items() if n in aux["eval_nodes"] and math.dist(aux["nodes"][n], f["frame"]["center"]) > 2 * max(c["depth_mm"], c["half_length_mm"])]
        keep = {k: stats[k] for k in ("nodes", "elements", "mesh_size_mm", "seconds", "u_max_mm", "u_max_at", "mesh_quality", "balance", "solver", "solver_note",
                                      "solver_version", "applied_force_n") if k in stats}
        return {**keep, "vm_away_from_crack_mpa": round(max(far), 4) if far else None}, surface, f["frame"], f["field"]

    def solve_limit(c, limit_s, sy, stats):
        away = stats.get("vm_away_from_crack_mpa")
        if not away:
            return {"factor": None, "note": "裂纹太大，找不到离它足够远的地方定加载范围"}
        top = fracture.LIMIT_TOP * sy / away
        inner = _inner({**base, "loads": collapse.scale_loads(base["loads"], top)}, mats)
        for b in inner["bodies"]:
            if b["id"] == body["id"]:
                b["plastic"] = [(float(sy), 0.0)]
        r = with_crack(c, inner, crack_coarsen=fracture.LIMIT_COARSEN, rates_only=True, stop_after_s=limit_s)
        f = r["fraction"] * top
        return {"factor": round(f, 6) if f > 0 else None, "reached": r["reached"], "loaded_to": round(top, 6),
                "seconds": r["seconds"], "nodes": r["nodes"]}

    try:
        if st["type"] == "fracture":
            res, surface, tr = fracture.run_fracture(st, crk, fm, solve_crack, solve_limit)
        else:
            res, surface, tr = fracture.run_growth(st, crk, fm, solve_crack)
    except CK.CrackError as e:
        raise StudyInvalid(f"裂纹 {crk['id']}：{e}") from None
    if crk.get("nominal_stress_mpa") is not None:
        res["crack"]["nominal_stress_mpa"] = crk["nominal_stress_mpa"]
    return res, surface, tr


def _other_peak_item(top: float, at: list, here: float, tol: float) -> dict | None:
    """加密区外的应力比核查收敛的那一点还大（超出容差）：判未知，不能拿核查过的那一点当最大应力"""
    if top <= here * (1 + tol):
        return None
    return trust.item("最大应力的位置", trust.UNKNOWN,
                      f"别处 {at} 的应力 {top:.4g} MPa 比核查的这一点（{here:.4g} MPa）还大，那一处没有核查收敛：在那里另做核查",
                      "在那里另做核查", other_vm_mpa=top, other_at=at)


def _modal_items(mres: dict, chk: dict) -> list[dict]:
    """模态的可信度：零频个数；预应力模态再查接触贴没贴上、有没有虚部（细则-F13 决定 1）"""
    n_rigid, froz = int(mres.get("rigid_modes") or 0), mres.get("frozen_contact")
    if n_rigid == 0 and mres.get("prestress") and not chk.get("done"):   # 带接触、螺栓时不做算前约束检测：没有零频就说明都固定住了
        items = [trust.item("零频个数", trust.PASS, "没有低于 1 Hz 的频率：各零件都被支承、连接或贴合的接触固定住", rigid_modes=0)]
    else:
        items = [safety.zero_freq_item(n_rigid, chk)]
    if froz:
        off = [c["id"] for c in froz if not c["nodes_in_contact"]]
        items.append(trust.item("接触状态", trust.UNKNOWN,
                                f"静力结束时接触对 {'、'.join(off)} 没有贴上，在模态里不起作用：频率按两件分开算",
                                "检查载荷、预紧力和初始间隙；本来就该分开的可以去掉这对接触") if off else
                     trust.item("接触状态", trust.PASS, "静力结束时每对接触都贴上了，模态按这个状态冻结"))
    bad = [f["mode"] for f in mres["freqs"] if f.get("imag_hz")]
    if bad:
        items.append(trust.item("频率虚部", trust.UNKNOWN,
                                f"第 {'、'.join(map(str, bad))} 阶的特征值有虚部（摩擦引起的自激振动），这几阶不能当普通固有频率用",
                                "把摩擦系数设为 0 再算一次作对照"))
    return items


def _modal_notes(study: dict, mres: dict | None = None) -> list[str]:
    """ADR-0249 F2-4：模态结果写明柱面支承的写法、有没有计入附加质量（线索 #51(2)(3)）"""
    from analysis.fea import solve

    notes = []
    for s in study.get("supports") or []:
        if s["type"] != "cyl_support":
            continue
        band = solve.bearing_band(s)
        notes.append(f"柱面支承（面 {s['faces']}）按轴承写：只限轴承位中间宽 {band:g} mm 的一圈，轴可以在轴承里转一点角度"
                     if band else f"柱面支承（面 {s['faces']}）限住整个面：相当于把轴夹死，频率偏高；当轴承用时写 band_mm: 1（缺省）")
    if not any(ld["type"] == "mass" for ld in study.get("loads") or []):
        notes.append("没有计入附加质量（带轮、齿轮、转子、电机等装在零件上的东西）：有这些时实际频率更低，用 mass 载荷加上")
    if (mres or {}).get("prestress"):
        if any(ld["type"] == "centrifugal" for ld in study.get("loads") or []):
            notes.append("旋转件的频率是跟着零件转的坐标系里的值：计入了离心拉紧和旋转软化，没有计入陀螺效应（科氏力），不能当转子的临界转速用")
        if mres.get("frozen_contact"):
            notes.append("接触按静力结束时的状态冻结：贴着的一直贴着、分开的一直分开，振动中不再开合")
    return notes


def _modal(inner: dict, ccx: str, n: int, prestress: bool, cache: dict, accel_dirs=(), total=False) -> dict:
    from analysis.fea import solve

    key = (n, prestress, *map(tuple, accel_dirs), "mass") if total else (n, prestress)
    if key not in cache:
        cache[key] = solve.solve_bodies(inner["bodies"], dict(inner, frequency=n, prestress=prestress, accel_dirs=accel_dirs, mass_total=total), ccx)[0]
    return cache[key]


def run_modal(inner: dict, ccx: str, st: dict, cache: dict) -> tuple[dict, dict]:
    """预应力模态、多个实体的模态（ADR-0093 F5）"""
    n = int(st.get("n_modes", 6))
    m = _modal(inner, ccx, n, bool(st.get("prestress")), cache)
    out = {"analysis": "modal", "nodes": m["nodes"], "elements": m["elements"], "prestress": m["prestress"],
           "freqs": [{"mode": i + 1, "hz": round(float(hz), 4), "rpm": round(float(hz) * 60, 0)} for i, hz in enumerate(m["freqs_hz"][:n])],
           "rigid_modes": m["rigid_modes"]}
    if m.get("frozen_contact"):
        out["frozen_contact"] = m["frozen_contact"]
    for f, im in zip(out["freqs"], m["imag_hz"], strict=False):
        if abs(im) > 1e-3 * f["hz"]:
            f["imag_hz"] = round(float(im), 4)
    if m.get("eff_mass") is not None and m.get("total_mass") is not None:
        out["effective_mass_fraction"] = {k: round(float(m["eff_mass"][:n, i].sum() / m["total_mass"][i]), 6)
                                          for i, k in enumerate("xyz") if m["total_mass"][i] > 0}
    sf = m["surface"]                                      # 表面上画第一阶振型（最大为 1），同旧的模态输出
    rows = np.searchsorted(m["node_ids"], sf["nodes"])
    U = m["phi"][rows, :, 0]
    U = U / max(float(np.linalg.norm(U, axis=1).max()), 1e-12)
    surface = {"positions": np.round(sf["positions"], 4), "triangles": sf["triangles"], "u": np.round(U, 6),
               "vm": np.round(np.linalg.norm(U, axis=1), 6)}
    return out, surface


DYNAMIC = ("harmonic", "random", "response_spectrum", "transient")
LIMITS_DIRECT = ["完全法瞬态：支承按理想约束，材料性能不随应变率变化；不算断裂、高速侵彻；跌落用“跌落”分析步"]
ZPA_FLAT = 0.05             # 谱最后两点的加速度差在 5 % 以内算走平


def _validate_spectrum(s: dict) -> None:
    fs = [p["frequency_hz"] for p in s["spectrum"]]
    if any(b <= a for a, b in itertools.pairwise(fs)):
        raise StudyInvalid("响应谱的频率要递增")
    ds = [np.asarray(x["direction"], float) for x in s["directions"]]
    if any(not np.linalg.norm(d) for d in ds):
        raise StudyInvalid("响应谱的激励方向不能是零向量")
    ds = [d / np.linalg.norm(d) for d in ds]
    if any(abs(float(a @ b)) > 1e-6 for a, b in itertools.combinations(ds, 2)):
        raise StudyInvalid("响应谱的几个激励方向要两两垂直：各方向分开算、再按平方和开方合并，斜交的方向会重复计入")


def run_spectrum(inner: dict, ccx: str, st: dict, cache: dict) -> tuple[dict, dict]:
    """响应谱（细则-F13 决定 2）+ 核查：网格质量、谱的范围、模态够不够、高频端、相近频率、支承"""
    from analysis.fea import dynamics

    z = float(st["damping_ratio"])
    spec = [(float(p["frequency_hz"]), float(p["accel_m_s2"]) * 1000) for p in st["spectrum"]]       # m/s² → mm/s²
    dirs = [(np.asarray(x["direction"], float) / np.linalg.norm(x["direction"]), float(x.get("scale", 1.0))) for x in st["directions"]]
    fill, method = bool(st.get("missing_mass", True)), st.get("mode_combination", "cqc")
    m = _modal(inner, ccx, int(st.get("n_modes", 30)), False, cache, [tuple(map(float, d)) for d, _s in dirs] if fill else (), total=True)
    f = m["freqs_hz"]
    if m["rigid_modes"]:
        raise StudyInvalid(f"响应谱：支承没有固定住结构（有 {m['rigid_modes']} 个低于 1 Hz 的频率），支承运动带不动它，响应谱没有意义。请补支承")
    if m.get("gamma") is None or m.get("mass_t") is None:
        raise RuntimeError("没有读到参与系数或总质量，不能算响应谱")
    if f[0] < spec[0][0]:
        raise StudyInvalid(f"响应谱从 {spec[0][0]:g} Hz 开始，而一阶固有频率是 {f[0]:.4g} Hz：范围之外不外推，请补上 {f[0]:.4g} Hz 以下的谱值")
    items = [trust.mesh_quality(m["mesh_quality"])]
    flat = abs(spec[-1][1] / spec[-2][1] - 1) <= ZPA_FLAT
    zpa = float(st["zpa_m_s2"]) * 1000 if st.get("zpa_m_s2") else spec[-1][1]
    res = dynamics.response_spectrum(m, spec, dirs, z, method, zpa if fill else None, inner.get("probes") or [])
    fr = min(x["effective_mass_fraction"] or 0 for x in res["directions"])
    # 刚体段从哪个频率开始：谱从高频往回走，第一次离开 ZPA ± 5 % 的那一点
    f_rigid = next((spec[i + 1][0] if i + 1 < len(spec) else spec[-1][0] for i in range(len(spec) - 1, -1, -1)
                    if abs(spec[i][1] / zpa - 1) > ZPA_FLAT), spec[0][0])
    res["rigid_from_hz"] = round(f_rigid, 6)
    if fill:
        ok = float(f[-1]) >= f_rigid or fr >= 0.9
        items.append(trust.item("模态够不够", trust.PASS if ok else trust.UNKNOWN,
                                f"所取 {len(f)} 阶到 {f[-1]:.4g} Hz，有效质量占 {fr:.1%}，其余质量按刚体加速度补上" if ok else
                                f"所取 {len(f)} 阶只到 {f[-1]:.4g} Hz，有效质量占 {fr:.1%}，而谱到 {f_rigid:.4g} Hz 才走平：中间漏掉的阶会放大，"
                                "按刚体补偏小", "加阶数", effective_mass_fraction=fr, highest_mode_hz=float(f[-1])))
        if not st.get("zpa_m_s2"):
            items.append(trust.item("谱的高频端", trust.PASS if flat else trust.UNKNOWN,
                                    f"谱的高频端已走平，补缺失质量用 {zpa / 1000:g} m/s²" if flat else
                                    f"谱到 {spec[-1][0]:g} Hz 还没走平（最后两点差 {abs(spec[-1][1] / spec[-2][1] - 1):.0%}），"
                                    f"补缺失质量用的刚体加速度暂取最后一点 {zpa / 1000:g} m/s²，不可靠",
                                    "给出零周期加速度 zpa_m_s2，或把谱补到走平的频率", zpa_m_s2=zpa / 1000))
    else:
        ok = fr >= 0.9
        items.append(trust.item("模态够不够", trust.PASS if ok else trust.UNKNOWN,
                                f"所取 {len(f)} 阶的有效质量占 {fr:.1%}，没有补缺失质量" + ("" if ok else "：结果偏小"),
                                "打开补缺失质量，或加阶数", effective_mass_fraction=fr))
    if method == "srss":
        near = dynamics.close_pairs(f[:res["n_modes_combined"]], z)
        items.append(trust.item("相近频率", trust.UNKNOWN if near else trust.PASS,
                                f"第 {'、'.join(f'{i}–{j}' for i, j in near[:5])} 阶频率相近，平方和开方（SRSS）没有计入它们之间的耦合" if near else
                                "各阶频率分得开，平方和开方（SRSS）适用", "改用完全二次组合（CQC）"))
    res.update({"nodes": m["nodes"], "elements": m["elements"], "n_modes_used": len(f),
                "mode_freqs_hz": [round(float(x), 4) for x in f], "damping_ratio": z,
                "notes": ["位移是相对支承的；位移、应力都是各阶、各方向按统计规则合并的最大值，没有正负号，不能直接和静力结果按代数相加",
                          "没有分离中频段的刚性响应（Gupta、Lindley-Yow 法）"]})
    return res, {"verdict": trust.verdict(items), "items": items}


def run_direct(inner: dict, ccx: str, st: dict) -> tuple[dict, dict]:
    """完全法瞬态（细则-F13 决定 4）+ 核查：网格质量、算没算完、步长（上限减半再算一遍）、输出间隔、阻尼"""
    from analysis.fea import _lists, solve
    from analysis.fea import direct as DT

    t_end, dt_out, dt_max = float(st["end_time_s"]), float(st["time_step_s"]), float(st["max_increment_s"])
    ray = st.get("rayleigh")
    ab = DT.rayleigh(float(ray["damping_ratio"]), float(ray["f1_hz"]), float(ray["f2_hz"])) if ray else None
    check = bool(st.get("increment_check", True))
    dyn = {"amplitude": [(float(p["time_s"]), float(p["factor"])) for p in st["amplitude"]], "times": DT.output_times(t_end, dt_out),
           "t_end": t_end, "dt_max": min(dt_max, t_end), "rayleigh": ab, "repeat": 3 if check else 1}
    if st.get("initial_velocity"):                         # 细则-F20
        ids = [b["id"] for b in inner["bodies"]]
        dyn["velocity"] = {ids.index(x["body"]): [float(v) * 1000 for v in x["velocity_m_s"]] for x in st["initial_velocity"]}
    base = dict(inner, nlgeom=bool(st.get("large_deformation")))
    solve.stage("完全法瞬态")
    if dyn.get("velocity"):                                # 冲击（细则-F20）：接触先软后硬，软得影响结果就加硬重算
        from analysis.fea import drop

        while True:
            res, surface, _ = solve.solve_bodies(base["bodies"], dict(base, dynamic=dyn), ccx)
            res["contact_softness_ratio"] = drop.softness_between(res["_impact"]["penetration"], res["u_max_mm"])
            up = drop.stiffer(res["contact_softness_ratio"], res["contact_scale"])
            if not up or not res["completed"]:           # 没算完的那一遍，软不软说明不了什么
                break
            dyn["penalty_scale"] = up
    else:
        res, surface, _ = solve.solve_bodies(base["bodies"], dict(base, dynamic=dyn), ccx)
    items = [trust.mesh_quality(res["mesh_quality"])]
    if not res["completed"]:
        items.append(trust.item("算完没有", trust.UNKNOWN,
                                f"中途停下了，只算到 {res['time_reached_s']:.4g} s（共 {t_end:g} s）：后面有没有更大的峰值不知道" if res["stopped"] else
                                f"算到 {res['time_reached_s']:.4g} s（共 {t_end:g} s）就不收敛了：结果只到这一刻",
                                "从头再算完" if res["stopped"] else "减小步长上限；检查接触、塑性是否让结构垮了"))
    if res["zero_increments"]:
        items.append(trust.item("零长度增量", trust.UNKNOWN, f"求解器在输出时刻多走了 {res['zero_increments']} 个长度为 0 的增量（CalculiX 接触重试的缺陷），之后的加速度、接触力可能不对",
                                "把输出间隔或步长上限改一点再算"))
    if res["completed"] and check:
        solve.stage("完全法瞬态：步长减半核查")
        fine = solve.solve_bodies(base["bodies"], dict(base, dynamic=dict(dyn, dt_max=dyn["dt_max"] / 2, repeat=0)), ccx)[0]
        if fine["completed"]:
            du, dv = (abs(fine[k] - res[k]) / max(abs(fine[k]), 1e-30) for k in ("u_max_mm", "vm_max_mpa"))
            ok = max(du, dv) <= DT.CHECK_TOL
            res["increment_check"] = {"max_increment_s": dyn["dt_max"] / 2, "u_max_mm": fine["u_max_mm"], "vm_max_mpa": fine["vm_max_mpa"],
                                      "u_difference_ratio": round(du, 6), "vm_difference_ratio": round(dv, 6), "increments": fine["increments"]}
            items.append(trust.item("步长", trust.PASS if ok else trust.UNKNOWN,
                                    f"步长上限减半再算，最大位移差 {du:.1%}、最大应力差 {dv:.1%}" + ("" if ok else "，超过 5 %：步长还不够细"),
                                    "减小步长上限再算"))
        else:
            items.append(trust.item("步长", trust.UNKNOWN, "步长减半的那一遍没有算完，步长够不够细没有核实", "重新算完，或减小步长上限"))
    elif res["completed"]:
        items.append(trust.item("步长", trust.UNKNOWN, "没有做步长减半核查，步长够不够细没有核实", "打开步长减半核查（increment_check）"))
    raw = res.pop("_impact", None)
    if raw:                                                # 有起步速度（细则-F20）：只在没有别的载荷做功时能核对能量
        from analysis.fea import drop

        loaded = any(x["type"] not in drop.IDLE for b in inner["bodies"] for x in b["loads"])
        if inner.get("keep_dir"):
            drop.save_motion(raw["shots"], inner["keep_dir"])
        items += [x for x in (drop.direct_energy_item(raw, loaded, any(c.get("mu") for c in inner["connections"]), res),) if x]
    pe = res["peak_estimate"]
    miss = max(pe[k] / res[k] - 1 if res[k] else 0.0 for k in ("u_max_mm", "vm_max_mpa"))
    ok = miss <= DT.CHECK_TOL
    items.append(trust.item("输出间隔", trust.PASS if ok else trust.UNKNOWN,
                            f"峰值落在两个输出时刻之间，估计最多漏掉 {miss:.1%}" + ("" if ok else "：输出间隔太大"), "减小输出间隔 time_step_s"))
    notes = ["隐式直接积分，数值阻尼 α = −0.05：周期接近步长的高频振动会被压掉"]
    if ab:
        f1, f2 = float(ray["f1_hz"]), float(ray["f2_hz"])
        res["rayleigh"] = {**ray, "alpha_per_s": round(ab[0], 9), "beta_s": round(ab[1], 12)}
        notes.append(f"瑞利阻尼在 {f1:g} Hz、{f2:g} Hz 上为 {float(ray['damping_ratio']):g}；{f1 / 2:g} Hz 时为 {DT.ratio_at(*ab, f1 / 2):.3g}，"
                     f"{2 * f2:g} Hz 时为 {DT.ratio_at(*ab, 2 * f2):.3g}（两端以外偏大）")
    else:
        notes.append("没有给阻尼：自由振动不会衰减")
    res.update({"method": "direct", "large_deformation": bool(st.get("large_deformation")), "surface": _lists(surface), "notes": notes})
    return res, {"verdict": trust.verdict(items), "items": items}


def run_dynamic(inner: dict, ccx: str, st: dict, cache: dict) -> tuple[dict, dict]:
    """谐响应、随机振动、瞬态（模态叠加）+ 核查：网格质量、模态截断、频率范围"""
    from analysis.fea import dynamics, solve

    if st["type"] == "response_spectrum":
        return run_spectrum(inner, ccx, st, cache)
    if st.get("method") == "direct":
        return run_direct(inner, ccx, st)
    n = int(st.get("n_modes", 30))
    m = _modal(inner, ccx, n, False, cache)
    z = float(st["damping_ratio"])
    probes = inner.get("probes") or []
    items = [trust.mesh_quality(m["mesh_quality"])]
    fmax = None
    if st["type"] == "harmonic":
        res = dynamics.harmonic(m, float(st["f_min_hz"]), float(st["f_max_hz"]), int(st.get("n_points", 200)), z, probes)
        fmax = float(st["f_max_hz"])
    elif st["type"] == "random":
        asd = [(float(p["frequency_hz"]), float(p["asd_m2_s4_per_hz"]) * 1e6) for p in st["asd"]]   # (m/s²)²/Hz → (mm/s²)²/Hz
        res = dynamics.random_vibration(m, st["direction"], asd, z, probes)
        fmax = asd[-1][0]
        fr = res["effective_mass_fraction"]
        if fr is None:
            items.append(trust.item("模态截断", trust.UNKNOWN, "没有读到有效质量", "检查模态结果是否完整，重算模态"))
        else:
            ok = fr >= 0.9
            items.append(trust.item("模态截断", trust.PASS if ok else trust.UNKNOWN,
                                    f"所取 {len(m['freqs_hz'])} 阶在激励方向的有效质量占 {fr:.1%}" + ("" if ok else "，不到 90 %：加阶数"),
                                    "加阶数", effective_mass_fraction=fr))
    else:
        amp = [(float(p["time_s"]), float(p["factor"])) for p in st["amplitude"]]
        dt = float(st["time_step_s"])
        res = dynamics.transient(m, amp, float(st["end_time_s"]), dt, z, probes)
        tmin = res.get("shortest_period_s")
        if tmin and dt > tmin / 10:                       # ADR-0249 F2-5：输出间隔粗，曲线上看不到峰值；报告的峰值已在区间内加密求出
            low = (1 - math.cos(math.pi * min(dt / tmin, 1.0))) / 2
            items.append(trust.item("输出间隔", trust.PASS,
                                    f"输出间隔 {dt:.3g} s 大于所取最高阶周期 {tmin:.3g} s 的 1/10：时间曲线上的峰值最多可能低 {low:.0%}；"
                                    f"报告的最大位移、最大应力已在峰值附近加密 20 倍求出，不受影响。要看清曲线，间隔取 {tmin / 10:.3g} s",
                                    time_step_s=dt, shortest_period_s=tmin, curve_underestimate_max_ratio=low))
    if st["type"] in ("harmonic", "transient"):                    # 0 Hz 时的模态叠加 vs 真正的静力解
        if "static" not in cache:
            cache["static"] = solve.solve_bodies(inner["bodies"], inner, ccx)[0]
        us = float(cache["static"]["u_max_mm"])
        um = float(np.linalg.norm(dynamics.static_from_modes(m), axis=1).max())
        err = abs(um - us) / max(us, 1e-30)
        ok = err <= 0.05
        items.append(trust.item("模态截断", trust.PASS if ok else trust.UNKNOWN,
                                f"0 Hz 时模态叠加的最大位移与静力解差 {err:.1%}" + ("" if ok else "，超过 5 %：加阶数"),
                                "加阶数", static_u_max_mm=us, modal_u_max_mm=um, error_ratio=err))
        # ADR-0201 F1-6：应力单独一项（应力收敛比位移慢，位移截断小不等于应力截断小；刚度很大的零件取多少阶都补不上内部应力）
        vs = float(cache["static"]["vm_peak_all_mpa"])
        vmod = float(dynamics.vm_amplitude(dynamics.static_stress_from_modes(m)).max())
        serr = abs(vmod - vs) / max(vs, 1e-30)
        ok = serr <= 0.05
        items.append(trust.item("模态截断（应力）", trust.PASS if ok else trust.UNKNOWN,
                                (f"0 Hz 时模态叠加的最大应力与静力解差 {serr:.1%}" if ok else
                                 f"0 Hz 时模态叠加的最大应力与静力解差 {serr:.1%}，超过 5 %：应力结果不可信（位移可用）；"
                                 "加阶数，或零件刚度很大时改用静力乘动载系数"),
                                "加阶数，或零件刚度很大时改用静力乘动载系数", static_vm_max_mpa=vs, modal_vm_max_mpa=vmod, stress_error_ratio=serr))
    if fmax is not None:
        top = float(m["freqs_hz"][-1])
        ok = top >= 1.5 * fmax
        items.append(trust.item("频率范围", trust.PASS if ok else trust.UNKNOWN,
                                f"所取最高一阶 {top:.4g} Hz，分析上限 {fmax:.4g} Hz" + ("" if ok else "：不到 1.5 倍，加阶数"),
                                "加阶数", highest_mode_hz=top, f_max_hz=fmax))
    res.update({"nodes": m["nodes"], "elements": m["elements"], "n_modes_used": len(m["freqs_hz"]),
                "mode_freqs_hz": [round(float(x), 4) for x in m["freqs_hz"]], "damping_ratio": z})
    return res, {"verdict": trust.verdict(items), "items": items}


HEX_STEPS = {"static", "modal", "buckling"}


def _validate_f11(study: dict) -> None:
    """ADR-0281 新字段的限制（细则-F11）：温度只用于静力、四面体；疲劳的分析步、工况引用；截面探针只用于静力"""
    lt = [x for x in study.get("loads", []) if x["type"] in ("face_temperature", "temperature_field")]
    if lt and any(s["type"] != "static" for s in study["steps"]):
        raise StudyInvalid("按面温度、温度场这一版只用于静力分析（细则-F11 决定 4）")
    if lt and (study.get("mesh") or {}).get("element") == "hex":
        raise StudyInvalid("六面体网格这一版不能用按面温度、温度场：请改用四面体网格")
    for x in lt:
        same = [y for y in study.get("loads", []) if y.get("body") == x["body"] and y["type"] == "temperature"]
        if same:
            raise StudyInvalid(f"实体 {x['body']} 的均匀温升不能和按面温度、温度场同时用")
    fat = study.get("fatigue")
    if fat:                                           # 细则-F11 决定 6
        statics = [s["id"] for s in study["steps"] if s["type"] == "static"]
        if fat["loading"] == "history":
            _validate_history(study, fat["history"])
        elif fat["loading"] != "alternate_cases":
            if not statics:
                raise StudyInvalid("疲劳要有静力分析步（对称循环、脉动用它的结果）")
            if fat.get("step") and fat["step"] not in statics:
                raise StudyInvalid(f"疲劳引用的静力分析步 {fat['step']} 不存在")
        else:
            cases = [c["id"] for c in study.get("load_cases") or []]
            bad = [c for c in fat["cases"] if c not in cases]
            if bad or fat["cases"][0] == fat["cases"][1]:
                raise StudyInvalid(f"疲劳的两个工况要是 load_cases 里两个不同的工况：{fat['cases']}")
        if any(b.get("plasticity") for b in study["bodies"]):
            raise StudyInvalid("疲劳按线弹性应力算，不能用弹塑性材料（应变寿命用 Neuber 近似处理局部塑性）")
    probes = study.get("probes") or []
    if any(p.get("section") for p in probes) and any(s["type"] != "static" for s in study["steps"]):
        raise StudyInvalid("截面合力探针这一版只用于静力分析")
    lin = [p["linearize"] for p in probes if p.get("linearize")]
    if lin:                                           # 细则-F13 决定 5
        if any(s["type"] != "static" for s in study["steps"]):
            raise StudyInvalid("应力线性化只用于静力分析")
        kind = {b["id"]: b.get("kind", "solid") for b in study["bodies"]}
        for sp in lin:
            if sp["body"] not in kind:
                raise StudyInvalid(f"应力线性化：没有实体 {sp['body']!r}")
            if kind[sp["body"]] != "solid":
                raise StudyInvalid("应力线性化只用于实体（壳、梁的薄膜与弯曲应力直接就有）")
            if sp.get("axis") is not None and not any(sp["axis"]):
                raise StudyInvalid("应力线性化的轴向不能是零向量")
        if (study.get("mesh") or {}).get("element") == "hex":
            raise StudyInvalid("六面体网格这一版不做应力线性化：请先用四面体（不写 element）")


def _validate_nlmat(study: dict) -> None:
    """超弹性、蠕变、长期模量法能和什么一起用（细则-F14 决定 1、3）"""
    kinds = {s["type"] for s in study["steps"]}
    conn = {c["type"] for c in study.get("connections") or []}
    names = {"hyperelastic": "超弹性材料", "creep": "蠕变参数", "isochronous": "长期模量法"}
    used = {k for k in names for b in study["bodies"] if b.get(k)}
    if "creep" in kinds and "creep" not in used:
        raise StudyInvalid("蠕变分析步要至少一个实体有蠕变参数（creep）")
    if "creep" in used and "creep" not in kinds:
        raise StudyInvalid("给了蠕变参数，但没有蠕变分析步：加一个 creep 分析步，或去掉蠕变参数")
    if not used:
        return
    if kinds - {"static", "creep"}:
        raise StudyInvalid(f"{'、'.join(names[k] for k in sorted(used))}这一版只用于静力和蠕变，不能带屈曲、模态、动力学")
    if "creep" in kinds and used & {"hyperelastic", "isochronous"}:
        raise StudyInvalid("蠕变分析步不能和超弹性材料、长期模量法用在同一个算例里")
    if study.get("fatigue"):
        raise StudyInvalid("疲劳按线弹性应力算，不能用超弹性、蠕变、长期模量法")
    if any(x["type"] in ("temperature", "face_temperature", "temperature_field") for x in study.get("loads", [])):
        raise StudyInvalid("超弹性、蠕变、长期模量法这一版不能带温度载荷（材料参数只对应一个温度）")
    ok = {"bonded", "contact"} if "hyperelastic" in used else {"bonded", "contact", "bolt", "bolt_preload"} if "creep" in used else None
    if ok is not None and conn - ok:
        raise StudyInvalid("超弹性材料的模型里连接只能是绑定、接触" if "hyperelastic" in used else "蠕变这一版不能带弹簧、衬套、铰链类连接：只能是绑定、接触、螺栓")
    for b in study["bodies"]:
        if b.get("hyperelastic") and not b["hyperelastic"].get("density_kg_m3") \
                and any(x["type"] in ("gravity", "centrifugal") for x in study.get("loads", [])):
            raise StudyInvalid(f"实体 {b['id']} 的橡胶没有给密度，不能加自重、离心载荷")
    if any(p.get("linearize") for p in study.get("probes") or []):
        raise StudyInvalid("应力线性化只用于线弹性静力")


def _validate_f14(study: dict) -> None:
    """按误差自动加密的限制（细则-F14 决定 4）"""
    _validate_nlmat(study)
    if (study.get("mesh") or {}).get("adaptive") is None:
        return
    if any(s["type"] != "static" or s.get("large_deformation") for s in study["steps"]):
        raise StudyInvalid("按误差自动加密只用于线性静力：请去掉其他分析步与大变形，或去掉自动加密")
    if any(b.get("plasticity") or b.get("hyperelastic") or b.get("isochronous") for b in study["bodies"]):
        raise StudyInvalid("按误差自动加密只用于线弹性材料：请去掉自动加密")
    if any(b.get("kind") in ("shell", "beam") for b in study["bodies"]):
        raise StudyInvalid("按误差自动加密只用于实体，不用于壳、梁")
    if any(c["type"] in ("contact", "bolt", "bolt_preload") for c in study.get("connections") or []):
        raise StudyInvalid("按误差自动加密不能带接触、螺栓：请去掉自动加密，用三层网格收敛核查")


def _validate_f15(study: dict, kinds: set) -> None:
    """各向异性实体、压溃分析的限制（细则-F15 决定 1、3）"""
    loads, conn = study.get("loads") or [], {c["type"] for c in study.get("connections") or []}
    for b in study["bodies"]:
        if b.get("layup"):
            composite.expand(b["layup"])
    if any(b.get("orthotropic") for b in study["bodies"]):
        if kinds - {"static", "modal", "buckling"}:
            raise StudyInvalid("各向异性实体这一版只做静力、模态、线性屈曲")
        if any(s.get("large_deformation") for s in study["steps"]):
            raise StudyInvalid("各向异性实体这一版只做小变形")
        if any(x["type"] in ("temperature", "face_temperature", "temperature_field") for x in loads):
            raise StudyInvalid("各向异性实体这一版不能带温度载荷（没有各方向的线膨胀系数）")
        if (study.get("mesh") or {}).get("adaptive") is not None:
            raise StudyInvalid("按误差自动加密不能用于各向异性材料：请去掉自动加密")
        if study.get("fatigue") or any(p.get("linearize") for p in study.get("probes") or []):
            raise StudyInvalid("疲劳、应力线性化只用于各向同性材料")
    if "collapse" in kinds:
        if conn - {"bonded"}:
            raise StudyInvalid("压溃分析的连接只能是绑定，不能带接触、螺栓、弹簧")
        if not loads:
            raise StudyInvalid("压溃分析要有参考载荷")
        if any(x["type"] in ("temperature", "face_temperature", "temperature_field", "remote_load", "bearing_load", "mass") for x in loads):
            raise StudyInvalid("压溃分析这一版的载荷只能是力、压力、力矩、扭矩、自重、离心")
        if any(x["type"] == "displacement" and any(x.get(k) for k in ("ux_mm", "uy_mm", "uz_mm")) for x in study["supports"]):
            raise StudyInvalid("压溃分析按力加载：不能带不为零的强制位移（要按位移加载，用静力加大变形）")
        if any(b.get(k) for b in study["bodies"] for k in ("hyperelastic", "creep", "isochronous")):
            raise StudyInvalid("压溃分析只用于线弹性、弹塑性和铺层材料")
        if study.get("load_cases"):
            raise StudyInvalid("压溃分析这一版不做工况组合")
        if (study.get("mesh") or {}).get("element") == "hex" or (study.get("mesh") or {}).get("adaptive") is not None:
            raise StudyInvalid("压溃分析用四面体或壳，不能用六面体、按误差自动加密")


CRACKED = ("fracture", "crack_growth")


REMOTE_STEPS = ("static", "modal", "buckling", "harmonic", "random", "response_spectrum", "transient")


def _validate_f20(study: dict) -> None:
    """跌落、起步速度（细则-F20，ADR-0350）"""
    drops = [s for s in study["steps"] if s["type"] == "drop"]
    moving = [s for s in study["steps"] if s.get("initial_velocity")]
    if not drops and not moving:
        return
    what = "跌落" if drops else "起步速度"
    if any(b.get("kind", "solid") != "solid" for b in study["bodies"]):
        raise StudyInvalid(f"{what}这一版只算实体零件，不算壳、梁")
    if any(b.get("hyperelastic") or b.get("layup") or b.get("isochronous") for b in study["bodies"]):
        raise StudyInvalid(f"{what}这一版不收橡胶、铺层和长期模量的材料")
    if (study.get("mesh") or {}).get("element") == "hex":
        raise StudyInvalid(f"{what}这一版只用四面体网格")
    if drops:
        if not any(drops[0]["down"]):
            raise StudyInvalid("跌落的朝下方向不能是零向量")
        bad = sorted({c["type"] for c in study.get("connections") or []} - {"bonded", "contact"})
        if bad:
            raise StudyInvalid("跌落这一版只收绑定和接触，不收螺栓、弹簧、轴承类连接")
        if any(x.get("point_mm") is not None for x in study.get("loads") or [] if x["type"] == "mass"):
            raise StudyInvalid("跌落里的附加质量只能分在面上，不能写质心位置")
        s = drops[0]
        if s.get("end_time_s") and s.get("time_step_s") and s["end_time_s"] / s["time_step_s"] > 20000:
            raise StudyInvalid("跌落的输出点超过 20000 个：把输出间隔调大")
        if s.get("rayleigh") and s["rayleigh"]["f2_hz"] <= s["rayleigh"]["f1_hz"]:
            raise StudyInvalid("瑞利阻尼的第二个频率要大于第一个")
    ids = {b["id"] for b in study["bodies"]}
    for s in moving:
        names = [x["body"] for x in s["initial_velocity"]]
        if set(names) - ids:
            raise StudyInvalid(f"起步速度写了没有的零件：{'、'.join(sorted(set(names) - ids))}")
        if len(set(names)) < len(names):
            raise StudyInvalid("起步速度里同一个零件写了两次")
        if not any(any(x["velocity_m_s"]) for x in s["initial_velocity"]):
            raise StudyInvalid("起步速度全是零")


def _validate_f19(study: dict) -> None:
    """远端点的限制（细则-F19，ADR-0348）"""
    use = [x for x in [*study["supports"], *(study.get("loads") or [])] if RP.is_remote(x)]
    if not use:
        return
    bodies = {b["id"]: b for b in study["bodies"]}
    if any((bodies.get(x["body"]) or {}).get("kind") in ("shell", "beam") for x in use):
        raise StudyInvalid("远端约束、刚性连接、带质心位置的附加质量只能加在实体零件的面上，不能加在壳、梁上")
    bad = sorted({s["type"] for s in study["steps"]} - set(REMOTE_STEPS))
    if bad:
        raise StudyInvalid(f"远端约束、刚性连接、带质心位置的附加质量不能用于这种分析步：{'、'.join(bad)}")
    if any(s.get("large_deformation") or (s["type"] == "transient" and s.get("method") == "direct") for s in study["steps"]) \
            or any(b.get(k) for b in bodies.values() for k in ("plasticity", "hyperelastic")) \
            or any(c["type"] in ("contact", "bolt", "bolt_preload") for c in study.get("connections") or []):
        raise StudyInvalid("远端约束、刚性连接、带质心位置的附加质量这一版只用于线性分析：不能带弹塑性、大变形、蠕变、完全法瞬态、接触和螺栓")
    for x in use:
        if x.get("inertia_kg_m2"):
            why = RP.inertia_error(x["inertia_kg_m2"])
            if why:
                raise StudyInvalid(why)


def _validate_f18(study: dict) -> None:
    """转子动力学的限制（细则-F18）"""
    steps = [s for s in study["steps"] if s["type"] == "rotor"]
    if not steps:
        return
    from analysis.fea import rotor

    bodies = {b["id"]: b for b in study["bodies"]}
    if any(b.get("kind") in ("shell", "beam") for b in bodies.values()):
        raise StudyInvalid("转子分析只用于实体零件，不能用壳、梁")
    if any(b.get(k) for b in bodies.values() for k in ("plasticity", "hyperelastic", "layup", "orthotropic", "isochronous")):
        raise StudyInvalid("转子分析只用于各向同性的线弹性材料")
    if (study.get("mesh") or {}).get("element") == "hex":
        raise StudyInvalid("转子分析用四面体网格，不能用六面体")
    if (study.get("geometry_prep") or {}).get("symmetry_cut"):
        raise StudyInvalid("转子分析要用整根轴，不能做对称切割")
    conns = study.get("connections") or []
    other = sorted({c["type"] for c in conns} - {"tie", "bearing"})
    if other:
        raise StudyInvalid(f"转子分析的连接只能是绑定和轴承，不能有 {'、'.join(other)}")
    brg = [c for c in conns if c["type"] == "bearing"]
    if any(c.get("b") for c in brg):
        raise StudyInvalid("转子分析里整个算例都是转动件：轴承连接只选轴颈面，另一侧接地（不写 b）")
    ids = [c.get("id") for c in brg]
    if len(brg) > 1 and (None in ids or len(set(ids)) != len(ids)):
        raise StudyInvalid("转子分析里每个轴承要有各自的 id")
    for s in steps:
        try:
            z = rotor.frame(s["axis"], s.get("x_dir"))[1][2]
        except rotor.RotorError as e:
            raise StudyInvalid(str(e)) from None
        for c in brg:
            d = np.asarray(c["axis_dir"], float)
            if np.linalg.norm(np.cross(d, z)) > 0.01 * np.linalg.norm(d):
                raise StudyInvalid(f"轴承 {c.get('id') or ''} 的轴线方向与转轴不平行")
        named = [b["connection"] for b in s.get("bearings") or []]
        for b in named:
            if b not in ids:
                raise StudyInvalid(f"转子分析引用的轴承 {b} 不存在")
        if len(set(named)) != len(named):
            raise StudyInvalid("转子分析里同一个轴承写了两遍")
        for x in [*(s.get("attachments") or []), *(s.get("unbalance") or [])]:
            if x["body"] not in bodies:
                raise StudyInvalid(f"没有实体 {x['body']!r}")
        op = s.get("operating_speed_rpm") or []
        if op and max(op) > s["max_speed_rpm"]:
            raise StudyInvalid("最高转速要不低于工作转速")


def _validate_f16(study: dict, kinds: set) -> None:
    """裂纹分析的限制（细则-F16）"""
    cracks = study.get("cracks") or []
    ids = [c["id"] for c in cracks]
    if len(set(ids)) != len(ids):
        raise StudyInvalid("裂纹的 id 重复")
    bodies = {b["id"]: b for b in study["bodies"]}
    for c in cracks:
        if c["body"] not in bodies:
            raise StudyInvalid(f"裂纹 {c['id']}：没有实体 {c['body']!r}")
    if not kinds & set(CRACKED):
        return
    for s in study["steps"]:
        if s["type"] in CRACKED:
            if s["crack"] not in ids:
                raise StudyInvalid(f"分析步 {s['id']}：没有裂纹 {s['crack']!r}")
            b = bodies[next(c["body"] for c in cracks if c["id"] == s["crack"])]
            if s["type"] == "crack_growth" and not (b.get("fracture") or {}).get("growth"):
                raise StudyInvalid(f"分析步 {s['id']}：实体 {b['id']} 没有写裂纹扩展数据（断裂性能里的 growth）")
    if any(b.get("kind") in ("shell", "beam") for b in study["bodies"]):
        raise StudyInvalid("裂纹只能开在实体零件上，不能用壳、梁")
    if any(b.get(k) for b in study["bodies"] for k in ("hyperelastic", "orthotropic", "plasticity", "creep", "isochronous")):
        raise StudyInvalid("裂纹分析只用于各向同性的线弹性材料（塑性由失效评定图考虑）")
    if {c["type"] for c in study.get("connections") or []} - {"bonded"}:
        raise StudyInvalid("裂纹分析的连接只能是绑定，不能带接触、螺栓、弹簧")
    loads = study.get("loads") or []
    if not loads:
        raise StudyInvalid("裂纹分析要有载荷")
    if any(x["type"] in ("temperature", "face_temperature", "temperature_field", "mass") for x in loads):
        raise StudyInvalid("裂纹分析这一版不能带温度载荷、附加质量")
    if any(x["type"] == "displacement" and any(x.get(k) for k in ("ux_mm", "uy_mm", "uz_mm")) for x in study["supports"]):
        raise StudyInvalid("裂纹分析按力加载：不能带不为零的强制位移")
    if study.get("load_cases"):
        raise StudyInvalid("裂纹分析这一版不做工况组合")
    if (study.get("mesh") or {}).get("element") == "hex" or (study.get("mesh") or {}).get("adaptive") is not None:
        raise StudyInvalid("裂纹分析用四面体，不能用六面体、按误差自动加密")
    if (study.get("geometry_prep") or {}).get("symmetry_cut"):
        raise StudyInvalid("裂纹分析不能做对称切割：另外几份上并没有同样的裂纹")


def _not_yet_f5(study: dict) -> None:
    """ADR-0267 的新写法（扫掠六面体、S8R 壳、箱形截面）：格式先合进来了，求解还没接上——明说，不悄悄按老办法算（细则-F5）"""
    if (study.get("mesh") or {}).get("element") == "hex":       # 扫掠六面体（细则-F5 决定 1）：先接线性静力、模态、屈曲
        bad = sorted({s["type"] for s in study["steps"]} - HEX_STEPS)
        if bad:
            raise StudyInvalid(f"六面体网格这一版只接线性静力、模态、屈曲，不接 {'、'.join(bad)}：请先用四面体（不写 element）")
        if any(b.get("kind") in ("shell", "beam") for b in study["bodies"]):
            raise StudyInvalid("六面体网格只用于实体；壳、梁不写 element")
        if any(b.get("plasticity") for b in study["bodies"]) or any(s.get("large_deformation") for s in study["steps"]):
            raise StudyInvalid("六面体网格这一版只接线弹性、小变形：请先用四面体（不写 element）")
        kinds = sorted({c["type"] for c in study.get("connections") or []})
        if kinds:
            raise StudyInvalid(f"六面体网格这一版不接绑定、接触、螺栓、连接单元（{'、'.join(kinds)}）：请先用四面体（不写 element）")

SHELL_BEAM_SUPPORTS = ("fixed", "displacement")
SHELL_BEAM_LOADS = ("force", "pressure", "gravity")


def _validate_shell_beam(study: dict, kinds: set) -> None:
    """壳、梁（ADR-0095）：本版只能单独一个实体、只做静力与模态；壳认面、边，梁认顶点、边；实体单元不认顶点"""
    sb = [b for b in study["bodies"] if b.get("kind") in ("shell", "beam")]
    items = study["supports"] + study.get("loads", [])
    if not sb:
        for x in study["supports"]:
            if x["type"] == "symmetry" and x.get("edges"):
                raise StudyInvalid("实体的对称面写在面上（边只用于壳的对称面）")
        for x in items:
            if x.get("vertices"):
                raise StudyInvalid("实体单元的支承、载荷不能作用在顶点上（顶点只用于梁，ADR-0095）")
            if x["type"] in ("fixed", "force") and x.get("edges"):
                raise StudyInvalid("实体单元的固定、力不能作用在边上（边只用于壳、梁；实体的强制位移可在边上）")
        return
    b = sb[0]
    if len(study["bodies"]) > 1:
        raise StudyInvalid("壳、梁本版只能单独一个实体，不与其他实体混算（ADR-0095）")
    if study.get("connections"):
        raise StudyInvalid("壳、梁本版不带接触、绑定、螺栓")
    if kinds - ({"static", "modal", "buckling", "collapse"} if b["kind"] == "shell" else {"static", "modal"}):
        raise StudyInvalid("壳本版做静力、模态、屈曲、压溃，梁做静力、模态" if b["kind"] == "shell" else "梁本版只做静力与模态")
    if b["kind"] == "beam" and any(s.get("large_deformation") for s in study["steps"]):
        raise StudyInvalid("梁本版只做小变形")
    if study.get("load_cases") or any(s.get("combination") for s in study["steps"]):
        raise StudyInvalid("壳、梁本版不做工况组合")
    for x in study["supports"]:
        if b["kind"] == "shell" and x["type"] == "symmetry":           # 壳的对称面写在边上（ADR-0267）
            if not x.get("edges"):
                raise StudyInvalid("壳的对称面写在边上（壳的边落在对称面里）")
            continue
        if x["type"] not in SHELL_BEAM_SUPPORTS:
            raise StudyInvalid(f"壳、梁的支承本版只有固定（夹紧）与强制位移（壳另有对称面），不认 {x['type']}")
    for x in study.get("loads", []):
        if x["type"] not in SHELL_BEAM_LOADS:
            raise StudyInvalid(f"壳、梁的载荷本版只有力、压力、重力，不认 {x['type']}")
    for x in items:
        if b["kind"] == "shell" and x.get("vertices") and x["type"] != "displacement":     # 强制位移可以在角点上（按点顶压，细则-F15 决定 4）
            raise StudyInvalid("壳的支承、载荷作用在边或面上，不认顶点（只有强制位移可以加在顶点上）")
        if b["kind"] == "beam" and (x.get("faces") or x["type"] == "pressure"):
            raise StudyInvalid("梁没有面：支承、力作用在顶点或边上，不加压力")
    if b["kind"] == "beam" and b["section"]["shape"] == "rect":
        ori = b["section"]["orientation"]
        if not any(abs(v) > 0 for v in ori):
            raise StudyInvalid("矩形截面的局部 1 轴方向不能是零向量")
    if study.get("checks", {}).get("convergence") is not False and study.get("probes"):
        raise StudyInvalid("壳、梁本版不做测点")


SAFETY_SF_MAX = 1e4          # ADR-0201：安全系数大得离谱，多半载荷没加到零件上


def _magnitude_item(stats: dict) -> dict | None:
    sf = stats.get("safety_factor")
    if sf is not None and sf > SAFETY_SF_MAX:
        return trust.item("量级", trust.UNKNOWN,
                          f"安全系数 {sf:.3g} 大得离谱：零件几乎不受力，请检查载荷位置、方向和数值（是否加在支承面上）",
                          "请检查载荷位置、方向和数值（是否加在支承面上）", safety_factor=sf)
    return None


def _buckling_check(base: dict, ccx: str, stats: dict) -> dict | None:
    """ADR-0201 F1-1：线弹性小变形静力里有显著压应力，同载荷附带一次 3 阶线性屈曲。有接触、螺栓时不做（线性屈曲不适用）"""
    if not safety.compressive(stats):
        return None
    if _has_bolts(base) or any(c["type"] == "contact" for c in base.get("connections") or []):
        return trust.item("屈曲", trust.UNKNOWN, "零件有明显压应力；有接触或螺栓预紧，本版不附带屈曲核查：请另做屈曲分析", "请另做屈曲分析")
    lv = {k: v for k, v in base.items() if k not in ("keep_dir", "nlgeom", "probes", "solver", "solver_note", "iter_budget_s")}
    from analysis.fea import solve

    solve.stage("附带屈曲核查")
    try:
        res, _ = run_buckling(lv, ccx, 3)
    except solve.Cancelled:
        raise
    except solve.TooBig as e:               # ADR-0253：静力网格放不下直接法，整体放大网格（≤ 2 倍）重算一次
        return _coarse_buckling(lv, ccx, str(e))
    except Exception as e:  # noqa: BLE001  网格划不出（Gmsh 抛 Exception）、求解失败：如实说没做成
        return safety.buckling_item(None, str(e))
    return safety.buckling_item(res.get("load_factors"))


COARSE_MAX = 2.0           # ADR-0253：粗网格最多放大 2 倍（静力网格板厚两层，放大 2 倍还有一层二阶单元）
COARSE_MARGIN = 0.9        # 直接法估计 ≤ 可用内存九成（pick_solver 的门槛）之外再留一成


def _coarse_scale(n_nodes: int, avail_mb: float | None, scale_now: float = 1.0) -> float | None:
    """按直接法内存公式求网格放大倍数：使估计 ≤ 可用内存 × MEM_DIRECT_SHARE × COARSE_MARGIN；节点数按放大倍数的三次方减少。
    可用内存不知道时返回 None"""
    from analysis.fea import solve

    if not avail_mb:
        return None
    budget = solve.MEM_DIRECT_SHARE * COARSE_MARGIN * avail_mb
    a, b = solve.MEM_SPOOLES
    n_target = 1e4 * (budget / a) ** (1 / b)
    return scale_now * max(n_nodes / n_target, 1.0) ** (1 / 3) * 1.02


def _coarse_buckling(lv: dict, ccx: str, why: str) -> dict:
    """ADR-0253：附带屈曲核查放不下时，整体放大网格（probe_scale，与试算网格同一机制）重算；放大到 2 倍还放不下照旧判待确认。
    粗网格偏刚、屈曲系数偏高，判据从严（safety.buckling_item 的 coarse）"""
    from analysis.fea import solve

    sc = 1.0
    for _ in range(3):
        n = solve.solve_bodies(lv["bodies"], {**lv, "dry": True, "probe_scale": sc}, ccx)["nodes"]
        new = _coarse_scale(n, solve.available_mb(), sc)
        if new is None:
            return safety.buckling_item(None, why)
        if new > COARSE_MAX:
            return safety.buckling_item(None, f"{why}；网格整体放大到 {COARSE_MAX:g} 倍也放不下（约要放大 {new:.2g} 倍）")
        sc = new
        solve.stage(f"附带屈曲核查（网格放大 {sc:.2g} 倍）")
        try:
            res, _ = run_buckling({**lv, "probe_scale": sc}, ccx, 3)
        except solve.Cancelled:
            raise
        except solve.TooBig:
            continue                         # 节点数没按三次方减少（局部加密等）：按实际节点数再放大一次
        except Exception as e:  # noqa: BLE001  同上：如实说没做成
            return safety.buckling_item(None, f"{why}；放大 {sc:.2g} 倍的粗网格也没算成：{e}")
        return safety.buckling_item(res.get("load_factors"), coarse={"scale": round(sc, 3), "nodes": res.get("nodes")})
    return safety.buckling_item(None, f"{why}；网格放大 {sc:.2g} 倍仍放不下")


def _temperature_trust(tinfo: list, inner: dict) -> tuple[list, list]:
    """算后的温度核查：有温度表的实体看温度是否都在表内；没有温度表、温度又不是预先知道的（带入温度场）按适用上限查"""
    from analysis.fea import safety
    mats = {b["id"]: b["material"] for b in inner["bodies"]}
    items, notes = [], []
    for it in tinfo:
        m = mats.get(it["id"]) or {}
        where = f"实体 {it['id']}" if len(mats) > 1 else "零件"
        rng = f"{it['t_min_c']:.4g}–{it['t_max_c']:.4g} ℃"
        if it["table"]:
            bad = list(it.get("out_of_table") or [])
            if it.get("safety_unknown"):
                bad.append(it["safety_unknown"])
            if bad:
                items.append(trust.item("温度相关性能", trust.UNKNOWN, f"{where}温度 {rng}，超出材料温度表：{'；'.join(bad)}",
                                        "换温度表覆盖这个温度的材料，或降低温度", t_min_c=it["t_min_c"], t_max_c=it["t_max_c"]))
            else:
                items.append(trust.item("温度相关性能", trust.PASS,
                                        f"{where}温度 {rng}，弹性模量、强度按各点温度从材料温度表插值（不外推）",
                                        t_min_c=it["t_min_c"], t_max_c=it["t_max_c"]))
            if not materials.table_points(m, "thermal_expansion_per_k"):
                notes.append(f"{where}的线膨胀系数温度表里没有，按室温值（{m.get('thermal_expansion_per_k')}/K）算")
        elif it["source"] == "field":                    # 带入的温度场：算前不知道最高温度，算后按适用上限查
            try:
                items += safety.temperature_items(m, it["t_max_c"], f"实体 {it['id']} 的" if len(mats) > 1 else "")
            except safety.TooHot as e:
                items.append(trust.item("温度范围", trust.FAIL, str(e), "检查温度场"))
    return items, notes


def _temperature_items(study: dict, mats: dict) -> list[dict]:
    """ADR-0201 F1-3：温度载荷的终温（参考 20 ℃ + ΔT）与材料熔点、性能适用上限比较；达到熔点拒绝计算"""
    items = []
    tref = float(study.get("reference_temperature_c", 20.0))
    for b in study["bodies"]:
        where = f"实体 {b['id']} 的" if len(study["bodies"]) > 1 else ""
        ft = [float(ld["temperature_c"]) for ld in study.get("loads", []) if ld["type"] == "face_temperature" and ld["body"] == b["id"]]
        if ft:                                          # 按面温度：最高温度就是给定的最高面温度（最大值原理）
            try:
                its = safety.temperature_items(mats[b["id"]], max(ft), where)
            except safety.TooHot as e:
                raise StudyInvalid(str(e)) from e
            if not mats[b["id"]].get("temperature_table"):
                items += its
            continue
        tl = [ld for ld in study.get("loads", []) if ld["type"] == "temperature" and ld["body"] == b["id"]]
        if not tl:
            continue
        base = sum(float(ld["delta_t_k"]) for ld in tl if not ld.get("case"))     # 不属于工况的温度载荷各工况都有
        cases = {ld["case"] for ld in tl if ld.get("case")}
        dt = max([base] + [base + sum(float(ld["delta_t_k"]) for ld in tl if ld.get("case") == c) for c in cases])
        try:
            its = safety.temperature_items(mats[b["id"]], tref + dt, where)
        except safety.TooHot as e:
            raise StudyInvalid(str(e)) from e
        if not mats[b["id"]].get("temperature_table"):  # 有温度表的按各点温度取性能，算后另查（_temperature_trust）
            items += its
    return items


def _loads_on_fixed(study: dict) -> None:
    """ADR-0201 F1-5：载荷加在全固定的面上没有意义（力直接进了支座），算前拒绝"""
    fixed = {(x["body"], f) for x in study["supports"] if x["type"] == "fixed" for f in x.get("faces") or []}
    for ld in study.get("loads", []):
        if ld["type"] in ("temperature", "gravity", "centrifugal", "face_temperature", "temperature_field"):
            continue
        both = sorted(f for f in ld.get("faces") or [] if (ld["body"], f) in fixed)
        if both:
            raise StudyInvalid(f"载荷 {ld.get('id') or ld['type']} 加在固定面 {both} 上：力会直接进支座、零件不受力。请把载荷加到受力的面上")


def prepare_geometry(study: dict, out_dir: Path | None = None, *, check: bool = True) -> tuple[dict, list[str], list[dict], dict]:
    """几何准备（细则-F12）：按 geometry_prep 依次拆装配、切分、修几何 / 去小特征 / 合并碎面、抽梁、抽中面、对称切割。
    返回 (准备后的算例, 说明, 去掉的特征, 对称切割信息)；做不了抛 StudyInvalid。“几何准备”面板预览也用它：
    check=False 只做几何，不核算例是否写全（那时支承、材料可能还没给）；计算时一律核"""
    import tempfile

    from analysis.fea import geomprep

    recheck = validate if check else (lambda _s: None)
    prep = study.get("geometry_prep") or {}
    if not prep:
        return study, [], [], {}
    out = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="fap-geomprep-"))
    notes, removed, sym = [], [], {}
    try:
        if prep.get("multi_solid"):                    # 一个 STEP 里几块实体拆成几个零件
            study, more = geomprep.split(study, out)
            notes += more
            recheck(study)
        if prep.get("splits"):                         # PR ⑤：按平面切分（面号以切分后的几何为准）
            study, more = geomprep.apply_splits(study, out)
            notes += more
        if prep.get("repair") or prep.get("merge_faces") or prep.get("defeature"):    # PR ③：修几何、去小特征、合并碎面
            study, more, removed = geomprep.heal(study, out)
            notes += more
            recheck(study)
        if prep.get("beams"):                          # PR ④：直杆抽梁
            study, more = geomprep.beams(study, out)
            notes += more
            recheck(study)
        if prep.get("midsurface"):                     # PR ④：等厚薄壁抽中面 → 壳
            study, more = geomprep.midsurface(study, out)
            notes += more
            recheck(study)
        if prep.get("symmetry_cut"):                   # PR ⑤：对称切割（只用于静力）
            study, more, sym = geomprep.symmetry_cut(study, out)
            notes += more
            recheck(study)
    except geomprep.PrepError as e:
        raise StudyInvalid(str(e)) from None
    return study, notes, removed, sym


def run(study: dict, ccx: str, keep_dir: str | None = None) -> tuple[dict, list[str]]:
    """按算例计算。返回 (data, 局限说明)。抛 StudyInvalid / ValueError / RuntimeError / materials.MissingData。
    keep_dir：给了就把每个静力 / 模态步最终那次求解的 job.inp、job.frd 留在 keep_dir/<分析步 id>/（FreeCAD 原生后处理用）"""
    from analysis.fea import (
        LIMITS_BUCKLING,
        LIMITS_DYNAMIC,
        LIMITS_MODAL,
        LIMITS_STATIC,
        _lists,
    )

    validate(study)
    study, prep_notes, removed, sym = prepare_geometry(study, Path(keep_dir) / "geometry_prep" if keep_dir else None)
    body = study["bodies"][0]
    mats = {}
    hexes = (study.get("mesh") or {}).get("element") == "hex"
    for b in study["bodies"]:
        if b.get("hyperelastic"):                                  # 超弹性（细则-F14 决定 1）：参数写在算例里，不查材料库
            mats[b["id"]] = hyper.material(b["hyperelastic"], hexes)
            continue
        if b.get("layup"):                                         # 铺层（细则-F15 决定 2）：材料写在铺层里，structural 自己解
            mats[b["id"]] = {}
            continue
        if b.get("orthotropic"):                                   # 各向异性实体（细则-F15 决定 1）
            mats[b["id"]] = composite.solid_material(b["orthotropic"])
            heavy = any(s["type"] in ("modal", "rotor") for s in study["steps"]) or any(
                x["type"] in ("gravity", "centrifugal") and x["body"] == b["id"] for x in study.get("loads") or [])
            if heavy and not mats[b["id"]]["density_kg_m3"]:
                raise materials.MissingData(f"材料 {mats[b['id']]['name']} 没有给密度，不能做模态、加自重或离心载荷")
            continue
        mats[b["id"]] = materials.get(b["material"])
        materials.require(mats[b["id"]], ["elastic_modulus_mpa", "poisson_ratio", "density_kg_m3"], "有限元")
        if b.get("isochronous"):                                   # 长期模量法（细则-F14 决定 3）
            m_, tab = nlmat.isochronous(mats[b["id"]], b["isochronous"])
            mats[b["id"]] = {**m_, "long_term_curve": tab}
    if study["bodies"][0].get("kind") in ("shell", "beam"):        # 壳、梁（ADR-0095）
        from analysis.fea import structural

        data, lim = structural.run(study, ccx, mats, keep_dir)
        if prep_notes:
            data["geometry"] = {"prepared": prep_notes}
        return data, lim
    _loads_on_fixed(study)
    from analysis.fea import geomcheck

    geo, stop = geomcheck.check_study(study)          # 算前几何体检（细则-F12 决定 1）：重叠、装配体没拆、零件没连上就不算
    if stop:
        raise StudyInvalid("；".join(stop))
    geo["prepared"] = prep_notes
    temp_items = _temperature_items(study, mats)
    inner = _inner(study, mats)
    checks = study.get("checks") or {}
    steps, limits, verdicts, cache = [], [], [], {}
    auxes = {}                                        # 各静力步最终结果的应力张量（疲劳用，细则-F11）
    falling = any(s["type"] == "drop" for s in study["steps"])           # 跌落的零件本来就是自由的
    chk = {"done": True, "allowed_rigid": 6, "free": [], "mechanisms": 0} if falling else safety.rigid_check(inner, ccx)   # 算前约束检测（ADR-0201 F1-5）：载荷推得动零件就拒算
    if not chk.get("done"):
        limits.append(chk["note"])
    for st in expand_stages(study):
        t0 = time.time()
        if st["type"] in DYNAMIC:
            moving = keep_dir and st.get("initial_velocity")
            res, tr = run_dynamic(dict(inner, keep_dir=str(Path(keep_dir) / st["id"])) if moving else inner, ccx, st, cache)
            res = {"id": st["id"], "type": st["type"], **res, "trust": tr}
            verdicts.append(tr["verdict"])
            limits += [x for x in (LIMITS_DIRECT if st.get("method") == "direct" else LIMITS_DYNAMIC) if x not in limits]
        elif st["type"] == "modal":                       # 算例里的模态都走多实体求解（支承类型齐全、可加预应力，ADR-0093 F5）
            mres, surface = run_modal(dict(inner, keep_dir=str(Path(keep_dir) / st["id"])) if keep_dir else inner, ccx, st,
                                      {} if keep_dir else cache)
            ztr = {"items": _modal_items(mres, chk), "notes": _modal_notes(study, mres)}
            ztr["verdict"] = trust.verdict(ztr["items"])
            res = {"id": st["id"], "type": "modal", **mres, "surface": _lists(surface), "trust": ztr}
            verdicts.append(ztr["verdict"])
            limits += [x for x in LIMITS_MODAL if x not in limits]
        elif st["type"] == "buckling":
            res, tr = run_buckling(inner, ccx, int(st.get("n_modes", 3)))
            res = {"id": st["id"], "type": "buckling", **res, "trust": tr}
            verdicts.append(tr["verdict"])
            limits += [x for x in LIMITS_BUCKLING if x not in limits]
        elif st["type"] == "collapse":                     # 带初始缺陷的压溃（细则-F15 决定 3）
            res, tr = _solid_collapse(study, mats, ccx, st, bool(checks.get("convergence", True)))
            tr["items"] += [x for x in (safety.free_motion_item(chk),) if x]
            tr["verdict"] = trust.verdict(tr["items"])
            res = {"id": st["id"], "type": "collapse", **res, "trust": tr}
            verdicts.append(tr["verdict"])
            from analysis.fea import collapse

            limits += [x for x in collapse.LIMITS if x not in limits]
        elif st["type"] in CRACKED:                        # 断裂、裂纹扩展（细则-F16）
            res, surface, tr = _run_crack(study, mats, ccx, st)
            tr["items"] += [x for x in (safety.free_motion_item(chk),) if x]
            tr["verdict"] = trust.verdict(tr["items"])
            res = {"id": st["id"], "type": st["type"], **res, "trust": tr, "surface": _lists(surface)}
            verdicts.append(tr["verdict"])
            from analysis.fea import fracture

            limits += [x for x in fracture.LIMITS + (fracture.LIMITS_GROWTH if st["type"] == "crack_growth" else []) if x not in limits]
        elif st["type"] == "drop":                         # 跌落（细则-F20）
            from analysis.fea import drop

            try:
                res, surface, tr = drop.run(inner, ccx, st, str(Path(keep_dir) / st["id"]) if keep_dir else None)
            except drop.DropError as e:
                raise StudyInvalid(f"跌落分析：{e}") from None
            res = {"id": st["id"], "type": "drop", **res, "trust": tr, "surface": _lists(surface)}
            verdicts.append(tr["verdict"])
            limits += [x for x in drop.LIMITS if x not in limits]
        elif st["type"] == "rotor":                        # 转子动力学（细则-F18）
            from analysis.fea import rotor

            ir = dict(inner, keep_dir=str(Path(keep_dir) / st["id"])) if keep_dir else inner
            try:
                res, surface, tr = rotor.run(ir, study, st, lambda i, n: _modal(i, ccx, n, False, {}), checks)
            except rotor.RotorError as e:
                raise StudyInvalid(f"转子分析：{e}") from None
            res = {"id": st["id"], "type": "rotor", **res, "trust": tr, "surface": _lists(surface)}
            verdicts.append(tr["verdict"])
            limits += [x for x in rotor.LIMITS if x not in limits]
        elif st["type"] == "creep":                        # 逐步蠕变（细则-F14 决定 3）
            ic = dict(inner)
            if keep_dir:
                ic["keep_dir"] = str(Path(keep_dir) / st["id"])
            stats, surface, tr = nlmat.run_creep(ic, ccx, st, checks)
            stats.pop("_aux", None)
            tr["items"] += [x for x in (safety.free_motion_item(chk), _magnitude_item(stats)) if x]
            tr["verdict"] = trust.verdict(tr["items"])
            res = {"id": st["id"], "type": "creep", **stats, "trust": tr, "surface": _lists(surface)}
            verdicts.append(tr["verdict"])
            limits += [x for x in LIMITS_CREEP if x not in limits]
        elif st["type"] == "static":
            base = inner
            staged = st.get("_stage")
            if st.get("combination") or staged:            # 各组合、各步用同一套网格：加密面按全部工况的载荷面定（不随组合变）
                parts = [_stage_inner(study, mats, staged[0], k) for k in range(staged[1] + 1)] if staged \
                    else [_inner(apply_combination(study, st["combination"]), mats)]
                base = parts[-1]
                for bc, bf in ((bc, bf) for x in parts for bc, bf in zip(x["bodies"], inner["bodies"])):
                    loaded = [f for l in bf["loads"] if l["type"] not in ("fixed", "cyl_support", "displacement", "symmetry",
                                                                           "elastic_support", "remote_displacement", "mass") for f in l.get("faces") or []]
                    bc["refine_faces"] = sorted(set(bc.get("refine_faces") or []) | set(loaded))
            inner_s = dict(base, nlgeom=bool(st.get("large_deformation")), contact_solver=st.get("contact_solver"))
            if staged:                                     # 前面各步在同一套网格上重放，粘滑历史带过来（细则-F24 第八节）
                inner_s.update(staged=True, history=[x["bodies"] for x in parts[:-1]], travel_mm=max(
                    (abs(float(s.get(d) or 0) * float(x.get("displacement_factor", 1))) for x in staged[0]["stages"] for s in study["supports"]
                     if s["type"] == "displacement" for d in ("ux_mm", "uy_mm", "uz_mm")), default=0.0))
            else:
                inner_s["travel_mm"] = max((abs(float(s.get(d) or 0)) for s in study["supports"] if s["type"] == "displacement"
                                            for d in ("ux_mm", "uy_mm", "uz_mm")), default=0.0)
            ortho = any(m.get("ortho") for m in mats.values())
            if ortho:                                      # 各向异性实体没有屈服强度：别的实体的安全系数照给
                inner_s["strength_optional"] = True
            if keep_dir:
                inner_s["keep_dir"] = str(Path(keep_dir) / st["id"])
            rubber = any(m.get("hyper") for m in mats.values())
            longterm = [b for b in study["bodies"] if b.get("isochronous")]
            if longterm:
                inner_s["strength_optional"] = True
            stats, surface, tr = nlmat.run_hyper(inner_s, ccx, checks) if rubber else run_static(body["step_path"], inner_s, ccx, checks)
            if longterm:
                _long_term(longterm, stats, tr)
            if rubber or longterm:                         # 橡胶没有屈服强度；长期应力不能拿短时强度比（各实体自己的安全系数照列）
                for k in ("safety_factor", "strength_mpa", "strength_kind", "safety_body"):
                    stats.pop(k, None)
            dft_items = []
            if removed and stats.get("vm_max_at"):        # 细则-F12 决定 3：去掉的特征在最大应力附近 → 应力不能信
                from analysis.fea import geomprep

                near = geomprep.near_removed(removed, stats["vm_max_at"], float(stats.get("mesh_size_mm") or 1.0))
                stats["defeatured_near_max"] = near
                if near:
                    dft_items = [trust.item(
                        "去掉的特征", trust.UNKNOWN,
                        "最大应力处离为划网格去掉的特征不到两倍单元尺寸（零件 {} 的面 {}{}），那里原有的应力集中没算进去，"
                        "应力结论不能信".format(near[0]["body"], near[0]["face"],
                                         f"，原为 R{near[0]['radius_mm']:g} 圆角" if near[0].get("radius_mm")
                                         else "，原为圆角" if near[0].get("kind") in ("torus", "cylinder") else ""),
                        "把这个特征留下（几何准备里不勾它）再算")]
                else:                                  # 去掉的特征都离最大应力处远：照样列一条“通过”，报告里看得到核过
                    dft_items = [trust.item("去掉的特征", trust.PASS,
                                            "为划网格去掉的特征都离最大应力处超过两倍单元尺寸，应力结论不受影响")]
            extra = [x for x in (safety.free_motion_item(chk), _magnitude_item(stats),
                                 safety.local_quality_item(stats.get("local_quality")),
                                 safety.ill_conditioning_item(mats),
                                 safety.stiff_connector_item(study, {k: m["elastic_modulus_mpa"] for k, m in mats.items() if m.get("elastic_modulus_mpa")},
                                                             float(stats.get("bbox_diag_mm") or 0))) if x] + temp_items + dft_items
            if ortho:
                extra.append(composite.solid_item())
            linear = not rubber and not st.get("large_deformation") and not any(b.get("plastic") for b in inner["bodies"])
            fut = stats.pop("_buckle_future", None)
            aux_s = stats.pop("_aux", None)
            if study.get("fatigue"):
                auxes[st["id"]] = aux_s
            if linear:
                if not safety.compressive(stats):
                    bk = None
                elif fut is not None:                # 已和收敛核查的加密层同时算了（结果与这里现算相同）
                    bk = fut.result()
                else:
                    bk = _buckling_check(base, ccx, stats)
                extra += [x for x in (safety.small_deformation_item(stats), bk) if x]
            if extra:
                tr["items"] += extra
                tr["verdict"] = trust.verdict(tr["items"])
            if stats.get("linearized"):
                _linear_corners(stats["linearized"], inner)
            res = {"id": st["id"], "type": "static", **stats, "trust": tr, "surface": _lists(surface)}
            if st.get("combination"):
                res["combination"] = st["combination"]
            if staged:
                x = staged[0]["stages"][staged[1]]
                res["stage"] = {"step": staged[0]["id"], "id": x["id"], "name": x.get("name") or x["id"], "index": staged[1] + 1,
                                "of": len(staged[0]["stages"]), "factors": x["factors"], "displacement_factor": x.get("displacement_factor", 1)}
            plastic = any(b.get("plastic") for b in inner["bodies"]) and not longterm
            if rubber or longterm:
                res["safety_factor_withheld"] = "橡胶没有屈服强度，不给安全系数：看最大伸长比、反力和接触压力" if rubber \
                    else "长期受力不能用短时强度算安全系数：看到寿命时的变形"
            if plastic:                                    # 屈服之后“屈服强度 / 最大应力”没有意义：不给，改看塑性应变
                for k in ("safety_factor", "strength_mpa", "strength_kind", "safety_body"):
                    res.pop(k, None)
                for b in res.get("bodies") or []:
                    b.pop("safety_factor", None)
                res["safety_factor_withheld"] = "弹塑性计算不给“屈服强度 / 最大应力”的安全系数：看最大等效塑性应变和载荷是否加完"
            elif tr["verdict"] != trust.PASS and "safety_factor" in res:
                res["safety_factor"] = None
                res["safety_factor_withheld"] = trust.withheld(tr["items"])
            verdicts.append(tr["verdict"])
            if res.get("solver_note") and res["solver_note"] not in limits:   # 大模型改用迭代法（ADR-0093 补充十二第 5 步）
                limits.append(res["solver_note"])
            first = "{}、{}".format("弹塑性（Mises、各向同性硬化）" if plastic else "超弹性（橡胶）" if rubber
                                   else "长期模量（等时应力—应变曲线，不算卸载与应力松弛）" if longterm
                                   else "线弹性（各向异性）" if ortho else "线弹性",
                                   "大变形" if rubber or st.get("large_deformation") else "小变形")
            if not inner["connections"]:
                first += "；不计接触"
            first += "；不计残余应力与表面硬化"
            limits += [x for x in [first, *LIMITS_STATIC[1:]] if x not in limits]
        else:                                              # 格式里有、这里没接的分析步：明说，不能拿上一步的结果顶上
            raise StudyInvalid(f"还不能计算这种分析步：{st['type']}")
        res["seconds"] = round(time.time() - t0, 1)
        if isinstance(res.get("trust"), dict):        # 材料的强度依据、出处与塑料提示（细则-F6a）：只写进说明，不改核查结论
            res["trust"]["notes"] = list(res["trust"].get("notes") or []) + materials.notes(mats.values())
        steps.append(res)
        if res.get("stopped"):                        # 完全法瞬态中途停下：给已算出的时间段，后面的分析步不再算
            break
    env = envelope(steps)
    fat = None
    if study.get("fatigue"):                          # 细则-F11 决定 6：疲劳接上有限元
        fat = _run_fatigue(study, inner, mats, ccx, steps, auxes, keep_dir)
        verdicts.append(fat["verdict"])
        limits += [x for x in (LIMITS_STRAIN if fat["method"] == "strain_life" else LIMITS_FATIGUE) if x not in limits]
    if sym:                                           # 对称模型的反力写回整件：平行于对称面的分量乘份数，垂直分量为 0
        geo["symmetry"] = sym
        for res in steps:
            for r in res.get("support_reactions") or []:
                if r.get("type") == "symmetry" or r.get("force_n") is None:
                    continue
                f = np.asarray(r["force_n"], float)
                for pl in sym["planes"]:
                    nn = np.asarray(pl["normal"], float)
                    f = f - np.dot(f, nn) * nn
                r["full_model_force_n"] = [round(float(x) * sym["factor"], 6) + 0.0 for x in f]
    for s in steps:                                      # 细则-F19：刚性连接面附近的应力、没填的转动惯量，写明
        if more := RP.notes(study, s["type"]):
            s.setdefault("trust", {}).setdefault("notes", []).extend(more)
    slip = stage_slip(steps)
    data = {"study": study.get("name", ""), "steps": steps, **({"envelope": env} if env else {}), **({"stage_slip": slip} if slip else {}), "geometry": geo,
            **({"fatigue": fat} if fat else {}),
            "trust_verdict": trust.verdict([{"verdict": v} for v in verdicts]) if verdicts else None}
    return data, limits


LIMITS_CREEP = ["蠕变按 Norton 或时间硬化律（各向同性、恒温）；不算蠕变断裂、恢复（卸载后的回弹）和材料老化",
                "载荷瞬间加上后保持不变"]


def _long_term(bodies: list, stats: dict, tr: dict) -> None:
    """长期模量法：核对有没有超出等时曲线，写明用的是哪条曲线"""
    per = {x["id"]: x["vm_max_mpa"] for x in stats.get("bodies") or []}
    for b in bodies:
        iso = b["isochronous"]
        tr["items"] += nlmat.isochronous_items(b, per.get(b["id"], stats["vm_max_mpa"]))
        tr["notes"].append(f"实体 {b['id']} 用受力 {iso['life_h']:g} h、{iso['temperature_c']:g} ℃ 的等时应力—应变曲线，得到的是受力到这个时间的变形；"
                           f"出处：{iso['source']}")
    tr["verdict"] = trust.verdict(tr["items"])


LIMITS_FATIGUE = [("疲劳按线弹性应力逐节点算：比例加载用 von Mises 幅值 + Goodman，主方向变化的用 Findley 临界面法；"
                   "Miner 线性累积，不计加载顺序；缺口支持效应没算（偏保守）")]


def _case_solve(study: dict, inner: dict, mats: dict, case: str, ccx: str) -> dict:
    """单独算一个工况（加上不属于任何工况的载荷），网格与全部载荷一起时相同（加密面取全部载荷面），返回应力张量等"""
    from analysis.fea import solve
    st = copy.deepcopy(study)
    st["loads"] = [x for x in st.get("loads", []) if x["type"] not in CASED or x.get("case") in (None, case)]
    one = _inner(st, mats)
    for bc, bf in zip(one["bodies"], inner["bodies"]):
        loaded = [f for x in bf["loads"] if x["type"] not in ("fixed", "cyl_support", "displacement", "elastic_support", "remote_displacement", "mass")                  for f in x.get("faces") or []]
        bc["refine_faces"] = sorted(set(bc.get("refine_faces") or []) | set(loaded))
    solve.stage(f"疲劳：单独算工况 {case}")
    _st, _surf, aux = solve.solve_bodies(one["bodies"], one, ccx)
    return aux


def _same_as_step(study: dict, names: list, auxes: dict) -> dict | None:
    """整个算例只有这一个工况、静力步没有组合也没有分步：返回这一步的结果；否则 None"""
    if len(study.get("load_cases") or []) != 1 or len(names) != 1:
        return None
    st = next((s for s in study["steps"] if s["type"] == "static" and not s.get("combination") and not s.get("stages")), None)
    return auxes.get(st["id"]) if st else None


STRAIN_NOTE = ("应变寿命是保守的筛查，不是精确预测：在公开试验上，普通强度钢多数在 3 倍以内，高强度钢可能把寿命低估 5～10 倍，尖缺口（应力集中系数约 4）可能低估几十倍；"
               "寿命指出现约 1～2.5 mm 裂纹，不是断裂；按中值曲线算，没有计入可靠度")
LIMITS_STRAIN = [("应变寿命按线弹性应力加 Neuber 近似逐节点算，平均应力取局部回线的；Miner 线性累积；只算主应力方向不变的载荷；"
                  "弯曲时整个截面屈服认不出来，要另看静力核查")]


def _run_fatigue(study: dict, inner: dict, mats: dict, ccx: str, steps: list, auxes: dict, keep_dir: str | None = None) -> dict:
    """疲劳：取静力结果（或两个工况分别的结果）的应力张量，逐节点算寿命；判定：损伤 > 1 不通过，缺数据或静力核查没过 → 未知"""
    from analysis.fea import fatigue_fe as FF
    cfg = study["fatigue"]
    bodies_m = [mats[b["id"]] for b in study["bodies"]]
    statics = [s for s in steps if s["type"] == "static"]
    if cfg["loading"] == "history":
        from analysis.fea import fatigue_history as FH
        names = FH.channels_of(cfg)[0]
        same = _same_as_step(study, names, auxes)          # 只有一个工况时静力步算的就是它，不再算一遍
        ax = [same] if same else [_case_solve(study, inner, mats, c, ccx) for c in names]
        nb, pos, ev, tets = ax[0]["node_body"], ax[0]["nodes"], set.intersection(*(a["eval_nodes"] for a in ax)), ax[0].get("body_tets")
        static_ok = all(s["trust"]["verdict"] == trust.PASS for s in statics) if statics else False
        src = f"工况 {'、'.join(names)} 乘载荷历程"
    elif cfg["loading"] == "alternate_cases":
        a_aux, b_aux = (_case_solve(study, inner, mats, c, ccx) for c in cfg["cases"])
        sa, sb, nb, pos = a_aux["stress"], b_aux["stress"], a_aux["node_body"], a_aux["nodes"]
        ev, tets = a_aux["eval_nodes"] & b_aux["eval_nodes"], a_aux.get("body_tets")
        static_ok = all(s["trust"]["verdict"] == trust.PASS for s in statics) if statics else False
        src = f"工况 {cfg['cases'][0]} ↔ {cfg['cases'][1]}"
    else:
        sid = cfg.get("step") or (statics[0]["id"] if statics else None)
        aux = auxes.get(sid)
        if aux is None:
            raise StudyInvalid(f"疲劳要用的静力分析步 {sid} 没有结果")
        sa, sb, nb, pos = aux["stress"], None, aux["node_body"], aux["nodes"]
        ev, tets = aux["eval_nodes"], aux.get("body_tets")
        st = next(s for s in statics if s["id"] == sid)
        static_ok = st["trust"]["verdict"] == trust.PASS
        src = f"分析步 {sid}"
    t0 = time.time()
    if cfg["loading"] == "history":
        r = FH.compute(cfg, [a["stress"] for a in ax], nb, bodies_m, pos, ev, tets)
    else:
        r = FF.compute(cfg, sa, sb, nb, bodies_m, pos, ev, tets)
    r["seconds"] = round(time.time() - t0, 2)            # 疲劳计算本身，不含应力求解（细则-F25 第三节第 7 条）
    life = r.pop("life_field", None)
    if keep_dir and life:                            # 逐节点寿命不进结果（太大）；留给 FreeCAD 画寿命云图（细则-F11 PR ⑤）
        lid = cfg.get("step") or (statics[0]["id"] if statics else "fatigue")
        Path(keep_dir, lid).mkdir(parents=True, exist_ok=True)
        Path(keep_dir, lid, "fatigue_life.json").write_text(json.dumps({str(k): v for k, v in life.items()}), encoding="utf-8")
    r["source"] = src
    for b in r["bodies"]:
        b["id"] = study["bodies"][b.pop("body")]["id"]
    if r.get("worst"):
        r["worst"]["body"] = study["bodies"][r["worst"]["body"]]["id"]
    w = r.get("worst")
    var = cfg["loading"] == "history"
    far = r.pop("too_long", False)
    if r["method"] == "strain_life":
        r["notes"].append(STRAIN_NOTE)
    if r["unknown"]:
        verdict, text = trust.UNKNOWN, "；".join(r["unknown"])
    elif far:
        verdict, text = trust.UNKNOWN, "最危险点预测超过 1 亿次循环，超出应变寿命曲线有试验数据的范围，结论不给；长寿命请用应力寿命核查"
    elif w and w["damage"] > 1:
        verdict = trust.FAIL
        text = (f"最危险点寿命 {w['life_cycles']:.3g} 遍历程，少于要求的 {r['cycles_required']:.3g} 遍（损伤 {w['damage']:.3g}）" if var else
                f"最危险点寿命 {w['life_cycles']:.3g} 次，少于要求的 {r['cycles_required']:.3g} 次（损伤 {w['damage']:.3g}）")
    elif not static_ok:
        verdict, text = trust.UNKNOWN, "疲劳用的静力结果可信度核查没有通过，疲劳结论不给（寿命数字照列，供参考）"
    elif w:
        verdict = trust.PASS
        life = "无限" if w["life_cycles"] is None else f"{w['life_cycles']:.3g} 遍历程" if var else f"{w['life_cycles']:.3g} 次"
        text = (f"最危险点寿命 {life}，要求 {r['cycles_required']:.3g} 遍（损伤 {w['damage']:.3g}）" if var else
                f"最危险点寿命 {life}，要求 {r['cycles_required']:.3g} 次（损伤 {w['damage']:.3g}）")
    else:
        verdict, text = trust.UNKNOWN, "没有算出寿命"
    r["verdict"], r["text"] = verdict, text
    return r
