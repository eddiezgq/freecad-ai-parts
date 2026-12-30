"""有限元强度与固有频率（ADR-0056，M10 第三步）：零件 STEP → Gmsh 二阶四面体 → CalculiX。

设置（单位：mm、N、MPa、N·m）：
  analysis: "static"（缺省）| "modal" | "faces"（只列面清单）
  step_path: 零件 STEP 文件（FreeCAD 中由所选零件导出）
  material: 材料库 id（analysis/common/materials.yaml）
  loads: [{"type": "fixed", "faces": [..]},
          {"type": "cyl_support", "faces": [..], "axis": {"origin": [..], "dir": [..]}, "dofs": ["radial", "axial", "tangential"],
           "band_mm": 1},
          {"type": "force", "faces": [..], "vector_n": [x, y, z]},
          {"type": "pressure", "faces": [..], "value_mpa": p},
          {"type": "torque", "faces": [..], "value_nm": T, "axis": {...}}]
  mesh: {"size_mm": h}；n_modes（模态，缺省 6）；max_elements；time_limit_s

新写法（ADR-0093）：直接传算例模型（schema/fea-study.schema.json，format = "fea-study/1"），结果 data = {study, steps: [...],
  trust_verdict}；静力步带 trust（反力平衡、网格质量、网格收敛与奇异点，结论 pass / fail / unknown）、levels（各层网格的结果），
  只有 trust 通过才给 safety_factor（否则为 null，并在 safety_factor_withheld 写原因）。F2 起另有 probes（探针）、
  support_reactions（各支承的反力）；支承加强制位移、对称面、弹性支承，载荷加重力、离心、远端载荷、轴承载荷、温度变化。下面是旧写法：

结果 data：
  static：最大 Von Mises 应力（不计约束面 1.5 个网格尺寸以内）及位置与所在面、全部节点中的峰值、最大位移、安全系数
          （按屈服强度；脆性材料按抗拉强度）、网格、表面结果（节点坐标、三角形、应力、位移，供显示）
  modal：前几阶固有频率（Hz、rpm）、第一阶振型
  faces：面清单（编号、类型、面积、中心、法向或轴线）；edges：边清单（编号、类型、长度、中心）
"""

from __future__ import annotations

import copy
import time
from pathlib import Path

from analysis.common import materials, result
from analysis.common.solvers import ccx_version, find_ccx

MODULE = {
    "id": "fea", "name": "有限元强度 · 固有频率", "version": "2",
    "description": "零件的应力、变形、安全系数与固有频率（Gmsh + CalculiX，本机计算）",
    "python": ["gmsh", "numpy", "scipy"], "solvers": ["ccx"],
    "install": '安装：pip install -e ".[fea]"；CalculiX 用 FreeCAD 自带的，或设置环境变量 FAP_CCX',
}
LIMITS_STATIC = ["线弹性、小变形；不计接触、残余应力与表面硬化", "约束面、加载面附近的应力来自理想化的边界条件，评估最大应力时已避开",
                 "尖角处的应力随网格加密而增大（理论奇异点），不宜直接作为设计依据"]
LIMITS_BUCKLING = ["线性屈曲：线弹性、小变形下的特征值；对初始缺陷敏感，薄壁件实际屈曲载荷可能远低于线性值，设计时要另加安全系数或做带缺陷的非线性分析",
                   "屈曲系数乘的是算例里的全部载荷（参考载荷）"]
LIMITS_DYNAMIC = ["模态叠加：线性模型、小振幅；各阶阻尼比相同，由用户给出", "支承按理想约束（随机振动的基础激励加在全部支承上，各支承同相位）",
                  "随机振动按平稳、零均值、高斯过程；3σ 值约有 0.27 % 的时间被超过"]
LIMITS_MODAL = ["只计零件本身的质量与刚度，装在上面的附加质量不计", "支承按理想约束，实际轴承刚度会使频率偏低"]


def _internal_loads(loads: list) -> list:
    out = copy.deepcopy(loads)
    for ld in out:
        if ld.get("type") == "torque":
            if "value_nm" not in ld:
                raise ValueError("扭矩须写 value_nm（N·m）")
            ld["value_nmm"] = float(ld.pop("value_nm")) * 1000
    return out


def _lists(d: dict) -> dict:
    return {k: (v.tolist() if hasattr(v, "tolist") else v) for k, v in d.items()}


def run(setup: dict) -> dict:
    if setup.get("format") == "fea-study/1":
        return run_study(setup)
    if setup.get("format") == "fea-topology/1":
        return run_topology(setup)
    from analysis.fea import geometry, modal, solve, trust

    t0 = time.time()
    kind = setup.get("analysis", "static")
    if kind == "geom_survey":                       # 几何体检单（细则-F12）：{"analysis": "geom_survey", "study": 算例}
        from analysis.fea import geomsurvey

        st = setup.get("study") or {}
        try:
            for b in st.get("bodies") or []:
                if not Path(b["step_path"]).is_file():
                    return result.failed("fea", MODULE["version"], setup, f"找不到零件 STEP 文件：{b['step_path']!r}")
            return result.make("fea", MODULE["version"], setup, geomsurvey.survey(st), elapsed_s=time.time() - t0)
        except (ValueError, RuntimeError, KeyError) as exc:
            return result.failed("fea", MODULE["version"], setup, f"没有做完几何体检：{exc}")
    step = setup.get("step_path")
    if not isinstance(step, str) or not Path(step).is_file():
        return result.failed("fea", MODULE["version"], setup, f"找不到零件 STEP 文件：{step!r}")
    ccx = find_ccx()
    try:
        if kind == "faces":
            faces, solid = geometry.faces(step)
            edges = solid.pop("edge_list", [])
            return result.make("fea", MODULE["version"], setup, {"faces": faces, "edges": edges, "solid": solid},
                               elapsed_s=time.time() - t0)
        mat = materials.get(setup.get("material", ""))
        materials.require(mat, ["elastic_modulus_mpa", "poisson_ratio", "density_kg_m3"], "有限元")
        inner = {**setup, "material": mat, "loads": _internal_loads(setup.get("loads") or [])}
        if kind == "static":
            stats, surface, _ = solve.solve(step, inner, ccx)
            items = [trust.balance(stats["balance"]), trust.mesh_quality(stats["mesh_quality"]),
                     trust.item("网格收敛", trust.UNKNOWN, "旧写法不做网格收敛核查；用算例模型（fea-study/1）计算可得收敛结论",
                                "用算例模型（fea-study/1）计算")]
            data = {**stats, "surface": _lists(surface), "trust": {"verdict": trust.verdict(items), "items": items}}
            if "safety_factor" in stats:
                data["safety_factor_note"] = "安全系数未经网格收敛核查（旧写法）"
            limits = LIMITS_STATIC
        elif kind == "modal":
            stats, surface = modal.solve(step, inner, ccx, n_modes=int(setup.get("n_modes", 6)))
            data = {**stats, "surface": _lists(surface)}
            limits = LIMITS_MODAL
        else:
            return result.failed("fea", MODULE["version"], setup, f"analysis 须为 static、modal 或 faces：{kind!r}")
    except (materials.MissingData, ValueError, RuntimeError, KeyError) as exc:
        return result.failed("fea", MODULE["version"], setup, f"没有算出：{exc}")
    return result.make("fea", MODULE["version"], setup, data, limitations=limits,
                       solver={"name": "CalculiX", "version": ccx_version(ccx) or "未知"}, elapsed_s=time.time() - t0)


def run_topology(spec: dict, out_dir=None, watch=None) -> dict:
    """三维拓扑优化（细则-F21，schema/fea-topology.schema.json）。out_dir：新实体 STEP 与复核文件放哪"""
    from analysis.fea import solve
    from analysis.fea import study as S
    from analysis.fea.topology import core, model, solid
    from analysis.fea.topology import study as T

    t0 = time.time()
    try:
        T.validate(spec)
        step = spec["study"]["bodies"][0]["step_path"]
        if not Path(step).is_file():
            return result.failed("fea", MODULE["version"], spec, f"找不到零件 STEP 文件：{step!r}")
        ccx = find_ccx()
        if ccx is None:
            return result.failed("fea", MODULE["version"], spec, "本机没有 CalculiX（ccx）")
        data, limits = T.run(spec, ccx, out_dir, watch)
    except (core.Cancelled, solve.Cancelled) as exc:
        return result.failed("fea", MODULE["version"], spec, f"已停止：{exc}")
    except (model.TopologyInvalid, model.FormInvalid, solid.SolidFailed, S.StudyInvalid, materials.MissingData, ValueError, RuntimeError, KeyError) as exc:
        return result.failed("fea", MODULE["version"], spec, f"没有算出：{exc}")
    return result.make("fea", MODULE["version"], spec, data, limitations=limits, solver={"name": "CalculiX", "version": ccx_version(ccx) or "未知"},
                       elapsed_s=time.time() - t0)


def run_topology_edit(spec: dict, design: dict, out_dir, original: dict | None = None) -> dict:
    """在光滑曲面的方案上加厚、减薄（细则-F22）：按 spec["edits"] 做出新实体。original 给了（结果里的 original）就接着重新做有限元，
    不给就只出形状、不带强度。结果的 data 就是这个方案"""
    from analysis.fea import solve
    from analysis.fea import study as S
    from analysis.fea.topology import core, edit, model, solid

    t0 = time.time()
    ccx = find_ccx()
    if ccx is None:
        return result.failed("fea", MODULE["version"], spec, "本机没有 CalculiX（ccx）")
    try:
        data = edit.shape(spec, design, ccx, out_dir) if original is None else edit.recheck(spec, design, original, ccx, out_dir)
    except (core.Cancelled, solve.Cancelled) as exc:
        return result.failed("fea", MODULE["version"], spec, f"已停止：{exc}")
    except (edit.EditFailed, model.TopologyInvalid, model.FormInvalid, solid.SolidFailed, S.StudyInvalid, materials.MissingData, ValueError, RuntimeError, KeyError) as exc:
        return result.failed("fea", MODULE["version"], spec, f"没有做成：{exc}")
    return result.make("fea", MODULE["version"], spec, data, solver={"name": "CalculiX", "version": ccx_version(ccx) or "未知"}, elapsed_s=time.time() - t0)


def run_study(study: dict, keep_dir: str | None = None) -> dict:
    """按算例模型（ADR-0093，schema/fea-study.schema.json）计算，带可信度核查。
    keep_dir：留下各静力 / 模态步最终那次求解的 CalculiX 文件（keep_dir/<分析步 id>/job.frd），供 FreeCAD 原生后处理读"""
    from analysis.fea import study as S

    t0 = time.time()
    try:
        S.validate(study)
        for b in study["bodies"]:
            if not Path(b["step_path"]).is_file():
                return result.failed("fea", MODULE["version"], study, f"找不到零件 STEP 文件：{b['step_path']!r}")
        ccx = find_ccx()
        if ccx is None:
            return result.failed("fea", MODULE["version"], study, "本机没有 CalculiX（ccx）")
        from analysis.fea import facesig

        try:                                            # ADR-0125：几何改过时按面签名重新认面，认不准就不算
            used, refs = facesig.reconcile(study)
        except facesig.FaceRefError as exc:
            return result.failed("fea", MODULE["version"], study, str(exc))
        data, limits = S.run(used, ccx, keep_dir)
        data["face_references"] = refs
    except (S.StudyInvalid, materials.MissingData, ValueError, RuntimeError, KeyError) as exc:
        return result.failed("fea", MODULE["version"], study, f"没有算出：{exc}")
    return result.make("fea", MODULE["version"], study, data, limitations=limits,
                       solver={"name": "CalculiX", "version": ccx_version(ccx) or "未知"}, elapsed_s=time.time() - t0)
