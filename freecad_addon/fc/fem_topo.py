"""拓扑优化在界面里的那一半（细则-F21 PR 3）：面板里填的 → fea-topology/1、起后台计算、结果的说法、把新实体连同算例放进新文档。

计算在 analysis/fea/topology；这里不判断结果好坏，只把程序核查的结论说出来。
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np

from assist.i18n import tr as T

VERDICTS = {"pass": "通过", "fail": "不通过", "unknown": "未知"}
MAKING = {                                                  # 怎么加工：说法、manufacturing 里的写法
    "": ("不限（3D 打印）", {}),
    **{f"one{d}": (f"单面加工：刀具从 {d} 一侧进来，没有倒扣", {"access": [d]}) for d in ("+x", "-x", "+y", "-y", "+z", "-z")},
    **{f"two{a}": (f"两面加工或两半模：沿 {a} 方向，没有倒扣", {"access": [f"+{a}", f"-{a}"]}) for a in "xyz"},
    **{f"even{a}": (f"等截面：沿 {a} 方向处处一样（板件切割、型材）", {"uniform_along": a}) for a in "xyz"},
}
CELLS = 60_000                                              # 建议的最小壁厚：格子数大约这么多
SECONDS_PER_CELL = 3e-5 * 330                              # 优化一个用料比：每格每步的时间 × 大约的步数（两核机器实测）


class TopoError(ValueError):
    pass


def suggest_size(bbox) -> float:
    """建议的最小壁厚：格子数约 6 万时每个壁厚跨 4 格，取整到 0.5 mm"""
    from analysis.fea.topology.model import CELLS_PER_MIN

    L = [bbox[k + 3] - bbox[k] for k in range(3)]
    return max(0.5, math.ceil(2 * CELLS_PER_MIN * (math.prod(L) / CELLS) ** (1 / 3)) / 2)


def plan(bbox, min_size: float, ratios: int) -> dict:
    """算之前告诉人：格子多大、多少格、优化大约几分钟。壁厚太小时原样抛出 TopologyInvalid 里的建议"""
    from analysis.fea.topology import model

    try:
        n, size, _o = model.grid(bbox, min_size)
    except model.TopologyInvalid as e:
        raise TopoError(str(e)) from e
    cells = math.prod(n)
    return {"cells": cells, "cell_mm": max(size), "minutes": max(1, round(cells * SECONDS_PER_CELL * ratios / 60))}


def _numbers(text: str, what: str) -> list[float]:
    out = []
    for t in re.split(r"[,，、;；\s]+", text.strip()):
        if t:
            try:
                out.append(float(t.rstrip("%％")))
            except ValueError:
                raise TopoError(f"{what}不是数：{t}") from None
    return out


def ratios_of(text: str) -> list[float]:
    """“35” “50, 35, 25” “35 %” → 比例。按百分数填"""
    v = _numbers(text.replace(" %", "%"), "留下的材料")
    if not v:
        raise TopoError("先填留下多少材料，例如 35；想比较几个方案就写 50, 35, 25")
    if len(v) > 4:
        raise TopoError("一次最多比较 4 个用料比")
    bad = [x for x in v if not 5 <= x <= 95]
    if bad:
        raise TopoError(f"留下的材料按百分数填，在 5 到 95 之间：{bad[0]:g}")
    return sorted({round(x / 100, 4) for x in v}, reverse=True)


def weights_of(text: str, cases: list[str]) -> dict:
    """“工况=权重”，逗号隔开"""
    out = {}
    for t in re.split(r"[,，;；\n]+", text):
        if not t.strip():
            continue
        k, _s, v = t.replace("＝", "=").partition("=")
        if k.strip() not in cases:
            raise TopoError(f"算例里没有工况 {k.strip()}")
        got = _numbers(v, f"{k.strip()} 的权重")
        if len(got) != 1 or got[0] < 0:
            raise TopoError(f"{k.strip()} 的权重要是一个不小于 0 的数")
        out[k.strip()] = got[0]
    return out


def build(study: dict, cfg: dict) -> dict:
    """面板里填的 → fea-topology/1。cfg：{ratios, min_size, depth, faces, weights（都是文字，faces 是面号）, symmetry: [x|y|z], making, source}"""
    from analysis.fea import study as S
    from analysis.fea.topology import model
    from analysis.fea.topology import study as TS

    size = _numbers(cfg.get("min_size") or "", "最小壁厚")
    if len(size) != 1 or size[0] <= 0:
        raise TopoError("最小壁厚要填一个大于 0 的数（mm）")
    d: dict = {"format": "fea-topology/1", "name": study.get("name") or "topology", "study": study, "volume_ratios": ratios_of(cfg.get("ratios") or ""),
               "min_size_mm": size[0], "source": cfg.get("source") or "手工"}
    keep: dict = {}
    if cfg.get("faces"):
        keep["faces"] = sorted(set(cfg["faces"]))
    depth = _numbers(cfg.get("depth") or "", "保留厚度")
    if depth:
        if len(depth) != 1 or depth[0] <= 0:
            raise TopoError("保留厚度要是一个大于 0 的数（mm）")
        keep["depth_mm"] = depth[0]
    if keep:
        d["keep"] = keep
    w = weights_of(cfg.get("weights") or "", [c["id"] for c in study.get("load_cases") or []])
    if w:
        d["case_weights"] = w
    m = dict(MAKING[cfg.get("making") or ""][1])
    if cfg.get("symmetry"):
        m["symmetry"] = [{"normal": a} for a in cfg["symmetry"]]
    if m:
        d["manufacturing"] = m
    try:
        TS.validate(d)
    except (model.TopologyInvalid, S.StudyInvalid) as e:
        raise TopoError(str(e)) from e
    return d


def draft(statement: str, bbox, study: dict, client) -> dict:
    """一句话 → 面板里要填的（后台线程）：AI 提议、程序核对。不算"""
    from assist import fea_topo_draft as X

    if not statement.strip():
        raise TopoError("先写一句话：减重多少、怎么加工")
    part = {"size": [round(bbox[k + 3] - bbox[k], 3) for k in range(3)], "cases": [c["id"] for c in study.get("load_cases") or []]}
    return X.draft(statement, part, client, model=getattr(client, "model", None) or X.DEFAULT_MODEL)


def draft_lines(r: dict) -> list[str]:
    """起草后给人看的话：追问在前，再是没采用的、要留意的"""
    out = [T(f"追问：{T(q)}") for q in r["questions"]]
    out += [T(f"未采用：{T(x['what'])}——{T(x['reason'])}") for x in r["rejected"]]
    out += [T(n) for n in r["notes"]]
    return [*out, T("已填到下面，请核对，没问题再点“开始算”")]


def compute(spec: dict, wd: Path, on_shape=None) -> dict:
    """真算（后台线程里调）。on_shape(第几个用料比, 步, 级, 总级数, 点, 三角形)：隔几步给一次当前形状。结果写进 wd"""
    from analysis.fea import run_topology, solve
    from analysis.fea.topology import solid
    from assist import fea_edition

    fea_edition.gate(feature="拓扑优化")
    wd = Path(wd)
    (wd / "result.json").unlink(missing_ok=True)
    (wd / "topology.json").write_text(json.dumps(spec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    box = None

    def watch(k, step, level, levels, _energy, rho):
        nonlocal box
        if solve.CANCEL.is_set():
            return False
        if on_shape and (step % 5 == 1):
            if box is None:
                box = _box(spec)
            if (rho >= 0.5).any():
                v = np.pad(rho, 1)                          # 外面补一层空格子，表面才封得上
                p, t = solid.surface(v, 0.5)
                on_shape(k, step, level, levels, (p - 0.5) * box[0] + box[1], t)
        return True

    with solve.interactive():
        r = run_topology(spec, wd, watch)
    (wd / "result.json").write_text(json.dumps(r, ensure_ascii=False) + "\n", encoding="utf-8")
    if r["status"] == "ok":
        for d in r["data"]["designs"]:
            if d.get("verify_dir"):                         # 出报告时用：新实体的算例旁边放一份它是怎么来的
                (Path(d["verify_dir"]) / "topology.json").write_text(
                    json.dumps({"spec": spec, "data": {**r["data"], "designs": [d]}, "limitations": r["limitations"]}, ensure_ascii=False) + "\n", encoding="utf-8")
    return r


def _box(spec: dict):
    """格子边长和原点（预览用）"""
    from analysis.fea import geometry
    from analysis.fea.topology import model

    _f, info = geometry.faces(spec["study"]["bodies"][0]["step_path"])
    _n, size, origin = model.grid(info["bbox_mm"], spec["min_size_mm"], spec.get("cell_mm"))
    return np.array(size), np.array(origin)


# ---------------------------------------------------------------- 结果的说法

HEAD = ["留下", "重量 kg", "比原来软", "最大应力 MPa", "最大位移 mm", "安全系数", "最薄处 mm", "结论"]


def line(d: dict) -> list[str]:
    """对比表的一行"""
    def f(x, s="{:.4g}"):
        return "—" if x is None else s.format(x)
    v = d.get("verify") or {}
    soft = d.get("softer_than_original")
    ok = d["trust"]["verdict"] == "pass"
    return [f"{d['volume_ratio'] * 100:g} %", f(d.get("mass_kg")), f"{max(soft.values()):.2f} ×" if soft else "—", f(v.get("vm_max_mpa")), f(v.get("u_max_mm")),
            f(v.get("safety_factor") if ok else None, "{:.2f}"), f(d.get("thinnest_mm")), T(VERDICTS[d["trust"]["verdict"]])]


def failing(d: dict) -> list[str]:
    """没过的核查：原因和改法"""
    from analysis.fea.trust import say

    return [T(say(i)) for i in d["trust"]["items"] if i["verdict"] != "pass"]


def summary(r: dict) -> str:
    """算完后的几句话"""
    if r["status"] != "ok":
        return "\n".join(T(m) for m in r["messages"])
    data = r["data"]
    out = [T(f"原零件 {data['original']['mass_kg']:.4g} kg。保留区占 {data['keep_ratio'] * 100:.0f} %。")]
    for d in data["designs"]:
        name = f"{d['volume_ratio'] * 100:g} %"
        if d["trust"]["verdict"] == "pass":
            out.append(T(f"留 {name}：核查全过，{d['mass_kg']:.4g} kg，减重 {(1 - d['mass_kg'] / data['original']['mass_kg']) * 100:.0f} %"))
        else:
            out.append(T(f"留 {name}：{VERDICTS[d['trust']['verdict']]}"))
            out += ["　" + x for x in failing(d)]
        if d.get("step_path") and d.get("above_bound_ratio") is not None:
            out.append(T(_bound(d)))
    return "\n".join(out)


def _bound(d: dict) -> str:
    """离理论下限还差多少"""
    return f"　比理论上最硬的形状（允许半密度材料，做不出来）软 {d['above_bound_ratio'] * 100:.0f} %"


def usable(r: dict | None) -> list[dict]:
    """能放进文档的：做出了实体的方案"""
    return [d for d in ((r or {}).get("data") or {}).get("designs") or [] if d.get("step_path")]


# ---------------------------------------------------------------- 放进文档（要 FreeCAD）

def face_numbers(analysis, study: dict) -> dict[int, int]:
    """FreeCAD 面序号 → STEP 面号（面板里“加上选中的面”用）"""
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_design as G

    part = G.part_of(analysis)
    if part is None:
        raise TopoError("拓扑优化时分析里只能有一个零件")
    return {v: k for k, v in B.face_map(part.Shape, B.face_table(study["bodies"][0]["step_path"])).items()}


def place(design: dict):
    """新实体、它的算例和复核结果放进一个新文档，返回（文档, 分析）。没复核成的只放实体，分析为 None"""
    import FreeCAD
    import Part

    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_flow as F

    doc = FreeCAD.newDocument(f"Optimized_{round(design['volume_ratio'] * 100):02d}")
    doc.Label = T(f"优化后（留 {design['volume_ratio'] * 100:g} %）")
    vd = design.get("verify_dir")
    if not vd:
        o = doc.addObject("Part::Feature", "Optimized")
        o.Shape = Part.read(design["step_path"])
        doc.recompute()
        return doc, None
    vd = Path(vd)
    study = json.loads((vd / "study.json").read_text(encoding="utf-8"))
    result = json.loads((vd / "result.json").read_text(encoding="utf-8"))
    an = B.study_to_fem(doc, study)
    if result.get("status") == "ok":
        F.finish_run(an, result, vd)
        _show_stress(doc)
        _again_later(doc.Name)
    return doc, an


def stress_field(v) -> str | None:
    """后处理对象里 von Mises 应力那一项叫什么（各版 FreeCAD 大小写不同）；没有就 None"""
    return next((n for n in v.getEnumerationsOfProperty("Field") or [] if "mises" in n.casefold()), None)


def _again_later(name: str) -> None:
    """FreeCAD 1.1 在界面空下来以后又把误差分布显示出来，盖住应力云图（12-28 服务器验收发现，1.0 没有）：等它做完再藏一次"""
    import FreeCAD
    from PySide import QtCore

    def go():
        if name in FreeCAD.listDocuments():
            _show_stress(FreeCAD.getDocument(name))
    for ms in (0, 300):
        QtCore.QTimer.singleShot(ms, go)


def _show_stress(doc) -> None:
    """直接看到应力云图：只留应力那一条后处理显示（误差分布等先藏起来），小平面实体的棱线太密、会盖住云图，也先藏起来"""
    main = None
    for o in doc.Objects:
        v = getattr(o, "ViewObject", None)
        if v is None:
            continue
        if o.TypeId == "Fem::FemPostPipeline":
            name = stress_field(v) if main is None else None
            if name:
                main = o
                v.Visibility = True
                v.DisplayMode = "Surface"
                v.Field = name
            else:
                v.Visibility = False
        elif "FapBody" in o.PropertiesList:
            v.DisplayMode = "Shaded"
            v.Visibility = False
        elif o.TypeId.startswith("Fem::FemMesh"):
            v.Visibility = False
