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


GOALS = {"": "按用料比，做到最硬", "lightest": "按安全系数，找最轻"}


def _aim(cfg: dict) -> dict:
    """要什么：给用料比，或者给安全系数（可以加最大位移）"""
    if cfg.get("goal") != "lightest":
        return {"volume_ratios": ratios_of(cfg.get("ratios") or "")}
    sf = _numbers(cfg.get("safety") or "", "安全系数")
    if len(sf) != 1 or not 1 <= sf[0] <= 100:
        raise TopoError("安全系数要填一个 1 到 100 之间的数，例如 2")
    goal = {"type": "lightest", "safety_factor": sf[0]}
    top = _numbers(cfg.get("move") or "", "最大位移")
    if top:
        if len(top) != 1 or top[0] <= 0:
            raise TopoError("最大位移要是一个大于 0 的数（mm），不限制就空着")
        goal["displacement_max_mm"] = top[0]
    return {"goal": goal}


def build(study: dict, cfg: dict) -> dict:
    """面板里填的 → fea-topology/1。cfg：{goal（空或 lightest）, safety, move, ratios, min_size, depth, faces, weights（都是文字，faces 是面号）, symmetry: [x|y|z], making, source}"""
    from analysis.fea import study as S
    from analysis.fea.topology import model
    from analysis.fea.topology import study as TS

    size = _numbers(cfg.get("min_size") or "", "最小壁厚")
    if len(size) != 1 or size[0] <= 0:
        raise TopoError("最小壁厚要填一个大于 0 的数（mm）")
    d: dict = {"format": "fea-topology/1", "name": study.get("name") or "topology", "study": study, **_aim(cfg),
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
            if d.get("verify_dir"):
                _origin(spec, r, d)
    return r


def edited_spec(spec: dict, design: dict, edits: list[dict]) -> dict:
    """原来的优化要求 + 改动。面板里填的数在这里核对"""
    from analysis.fea.topology import model
    from analysis.fea.topology import study as TS

    if not edits:
        raise TopoError("还没有改动：先在三维视图里点一处，再点“加上选中的点”")
    s = {**{k: v for k, v in spec.items() if k != "goal"}, "volume_ratios": [design["volume_ratio"]], "edits": edits}
    try:
        TS.validate(s)
    except (model.TopologyInvalid, ValueError) as e:
        raise TopoError(str(e)) from e
    return s


def can_edit(d: dict | None) -> bool:
    c = (d or {}).get("cad") or {}
    return c.get("kind") == "surface" and bool(c.get("adopted"))


def edit_of(point, amount: str, radius: str) -> dict:
    a, r = _numbers(amount, "加厚的量"), _numbers(radius, "影响范围")
    if len(a) != 1 or a[0] == 0:
        raise TopoError("加厚填正数、减薄填负数（mm）")
    if len(r) != 1 or r[0] <= 0:
        raise TopoError("影响范围要是一个大于 0 的数（mm）")
    return {"at_mm": [round(float(v), 3) for v in point], "amount_mm": a[0], "radius_mm": r[0]}


def change(spec: dict, r: dict, design: dict, wd: Path, verify: bool) -> dict:
    """后台线程里调：verify=False 只出新形状，True 对改过的形状重新做有限元。返回并进新方案的整份结果，写进 wd"""
    from analysis.fea import run_topology_edit, solve
    from assist import fea_edition

    fea_edition.gate(feature="拓扑优化")
    with solve.interactive():
        got = run_topology_edit(spec, design, wd, r["data"]["original"] if verify else None)
    if got["status"] != "ok":
        raise TopoError("；".join(got["messages"]))
    new = got["data"]
    kept = [d for d in r["data"]["designs"] if not (d.get("edits") and d["volume_ratio"] == new["volume_ratio"])]
    at = next(i for i, d in enumerate(kept) if d["volume_ratio"] == new["volume_ratio"]) + 1
    out = {**r, "data": {**r["data"], "designs": [*kept[:at], new, *kept[at:]]}}
    (Path(wd) / "result.json").write_text(json.dumps(out, ensure_ascii=False) + "\n", encoding="utf-8")
    if new.get("verify_dir"):
        _origin(spec, out, new)
    return out


def _origin(spec: dict, r: dict, d: dict) -> None:
    """出报告时用：新实体的算例旁边放一份它是怎么来的"""
    (Path(d["verify_dir"]) / "topology.json").write_text(
        json.dumps({"spec": spec, "data": {**r["data"], "designs": [d]}, "limitations": r["limitations"]}, ensure_ascii=False) + "\n", encoding="utf-8")


def _box(spec: dict):
    """格子边长和原点（预览用）"""
    from analysis.fea import geometry
    from analysis.fea.topology import model

    _f, info = geometry.faces(spec["study"]["bodies"][0]["step_path"])
    _n, size, origin = model.grid(info["bbox_mm"], spec["min_size_mm"], spec.get("cell_mm"))
    return np.array(size), np.array(origin)


# ---------------------------------------------------------------- 结果的说法

HEAD = ["留下", "模型", "重量 kg", "比原来软", "最大应力 MPa", "最大位移 mm", "安全系数", "最薄处 mm", "结论"]
MODELS = {"sketch": "草图，可改尺寸", "surface": "光滑曲面", "facet": "小平面"}


def model_of(d: dict) -> str:
    c = d.get("cad") or {}
    return c["kind"] if c.get("adopted") else "facet"


def name_of(d: dict) -> str:
    """方案叫什么：留多少，改过几处"""
    return f"{d['volume_ratio'] * 100:g} %" + (T(f"，改 {len(d['edits'])} 处") if d.get("edits") else "")


def line(d: dict) -> list[str]:
    """对比表的一行"""
    def f(x, s="{:.4g}"):
        return "—" if x is None else s.format(x)
    v = d.get("verify") or {}
    soft = d.get("softer_than_original")
    ok = d["trust"]["verdict"] == "pass"
    return [name_of(d), T(MODELS[model_of(d)]) if d.get("step_path") else "—", f(d.get("mass_kg")), f"{max(soft.values()):.2f} ×" if soft else "—", f(v.get("vm_max_mpa")), f(v.get("u_max_mm")),
            f(v.get("safety_factor") if ok else None, "{:.2f}"), f(d.get("thinnest_mm")), T(VERDICTS[d["trust"]["verdict"]] if v or not d.get("edits") else "改过，待复核")]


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
    out += goal_lines(data.get("goal"))
    for d in data["designs"]:
        name = name_of(d)
        if d["trust"]["verdict"] == "pass":
            out.append(T(f"留 {name}：核查全过，{d['mass_kg']:.4g} kg，减重 {(1 - d['mass_kg'] / data['original']['mass_kg']) * 100:.0f} %"))
        else:
            out.append(T(f"留 {name}：{VERDICTS[d['trust']['verdict']]}"))
            out += ["　" + x for x in failing(d)]
        why = [x for x in ((d.get("cad") or {}).get("sketch_reason"), (d.get("cad") or {}).get("reason")) if x]
        out += ["　" + T(x) for x in why]
        if d.get("step_path") and d.get("above_bound_ratio") is not None:
            out.append(T(_bound(d)))
    return "\n".join(out)


def goal_lines(g: dict | None) -> list[str]:
    """按安全系数找最轻：原零件多少、每次试的结果、找准了没有"""
    if not g:
        return []
    want = T(f"安全系数不低于 {g['safety_factor']:g}") + (T(f"，最大位移不超过 {g['displacement_max_mm']:g} mm") if g.get("displacement_max_mm") else "")
    out = [T(f"要求：{want}。原零件自己的安全系数是 {g['original']['safety_factor']:.2f}")]
    for k, t in enumerate(g["tries"], 1):
        if t["margin"] is None:
            out.append(T(f"　第 {k} 次，留 {t['ratio'] * 100:.0f} %：没做成（{T(t['why'] or '')}）"))
        else:
            out.append(T(f"　第 {k} 次，留 {t['ratio'] * 100:.0f} %：安全系数 {t['safety_factor']:.2f}，最大位移 {t['u_max_mm']:.3g} mm，{T('达标' if t['margin'] >= 1 else '不够')}"))
    return [*out, T(g["text"])] if g.get("text") else out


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
    doc.Label = T(f"优化后（留 {name_of(design)}）")
    body = _sketch_body(doc, design)
    vd = design.get("verify_dir")
    if not vd:
        if body is None:
            o = doc.addObject("Part::Feature", "Optimized")
            o.Shape = Part.read(design["step_path"])
        doc.recompute()
        return doc, None
    vd = Path(vd)
    study = json.loads((vd / "study.json").read_text(encoding="utf-8"))
    result = json.loads((vd / "result.json").read_text(encoding="utf-8"))
    an = B.study_to_fem(doc, study, parts={study["bodies"][0]["id"]: body} if body else None)
    if body is not None:
        B._prop(body, FOLLOW, _size(body.Shape))
        _watch(doc.Name)
    if result.get("status") == "ok":
        F.finish_run(an, result, vd)
        _show_stress(doc)
        _again_later(doc.Name)
    return doc, an


FOLLOW = "FapTopologySketch"                               # 草图建成的零件：上次复核时的形状指纹


def _size(shape) -> str:
    """形状的指纹：体积、表面积、重心、惯量。只比体积、表面积看不出孔挪了地方"""
    if not shape.Solids:
        return "0"
    s = shape.Solids[0]
    c, m = s.CenterOfMass, s.MatrixOfInertia
    near = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-6
    return " ".join([f"{shape.Volume:.6g}", f"{shape.Area:.6g}", *(f"{round(v / near) * near:.6g}" for v in c), *(f"{v:.5g}" for v in (m.A11, m.A22, m.A33))])


def _sketch_body(doc, design: dict):
    """等截面的方案：用草图加拉伸建零件。建不成（原因写进报告视图）返回 None，照旧读 STEP"""
    import FreeCAD

    from freecad_addon.fc import topo_sketch as K

    if model_of(design) != "sketch":
        return None
    have = {o.Name for o in doc.Objects}
    try:
        body, _told = K.build(doc, design["cad"]["sketch"])
        if abs(body.Shape.Volume / design["volume_mm3"] - 1) > 1e-4:
            raise K.SketchError("草图拉伸出来的体积和复核的实体不一样")
    except K.SketchError as e:
        for n in [o.Name for o in reversed(doc.Objects) if o.Name not in have]:
            if doc.getObject(n):
                doc.removeObject(n)
        FreeCAD.Console.PrintWarning(T(f"没有放成草图，改放实体：{e}") + "\n")
        return None
    body.Label = T("优化后的零件（双击草图改尺寸）")
    return body


def changed(analysis) -> list:
    """草图建成的零件里，复核以后又改过尺寸的"""
    return [o for o in analysis.Document.Objects if FOLLOW in o.PropertiesList and getattr(o, FOLLOW) != _size(o.Shape)]


def _same_place(a: dict, b: dict, resized: bool = False) -> bool:
    """两个面在不在同一个平面、同一个圆柱上。resized：圆柱只看轴线，不看半径"""
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] == "plane":
        n, m = np.array(a["normal"]), np.array(b["normal"])
        return bool(abs(abs(n @ m) - 1) < 1e-6 and abs((np.array(a["center"]) - b["center"]) @ n) < 1e-3)
    if a["kind"] == "cylinder":
        n, m = np.array(a["axis"]), np.array(b["axis"])
        d = np.array(b["axis_origin"]) - a["axis_origin"]
        return bool((resized or abs(a["radius_mm"] - b["radius_mm"]) < 1e-3) and abs(abs(n @ m) - 1) < 1e-6 and np.linalg.norm(d - (d @ n) * n) < 1e-3)
    return False


def follow(analysis) -> bool:
    """草图改过尺寸：导出新 STEP，约束、载荷跟到新形状上（同一个平面、同一个孔）。对不上就说哪一个，不猜。没改过返回 False"""
    from analysis.fea import geometry
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_flow as F

    todo = changed(analysis)
    if not todo:
        return False
    rest = B._jget(analysis, "FapStudy")
    for part in todo:
        if len(part.Shape.Solids) != 1 or not part.Shape.isValid():
            raise TopoError("改过尺寸以后零件不是一个完整的实体：把草图改回来再算")
        b = B._jget(part, "FapBody")
        old = {f["id"]: f for f in geometry.faces(b["step_path"])[0]}
        out = F.work_dir(analysis) / "parts"
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"{part.Name}-{len(list(out.glob(part.Name + '-*.step'))) + 1}.step"
        part.Shape.exportStep(str(path))
        table = geometry.faces(str(path))[0]
        fm = B.face_map(part.Shape, B.face_table(str(path)))
        moves = []
        for o in analysis.Group:
            it = B._jget(o, "FapItem")
            if not it or it.get("body") != b["id"] or not it.get("faces"):
                continue
            ids = []
            for f in it["faces"]:
                got = sorted((g for g in table if _same_place(old[f], g)), key=lambda g: math.dist(g["center"], old[f]["center"]))
                if not got:                                         # 孔本身改了大小：这根轴线上改前改后都只有一个圆柱才认
                    got = [g for g in table if _same_place(old[f], g, True)]
                    if len(got) != 1 or sum(_same_place(old[f], g, True) for g in old.values()) != 1:
                        got = []
                if not got:
                    raise TopoError(f"改过尺寸以后，“{o.Label}”原来的面找不到了：在这个约束或载荷里重新选面，或把草图改回来")
                ids.append(got[0]["id"])
            moves.append((o, {**it, "faces": sorted(set(ids))}))
        for o, it in moves:
            o.References = [(part, tuple(f"Face{fm[f]}" for f in it["faces"]))]
            B._prop(o, "FapItem", json.dumps(it, ensure_ascii=False))
        B._prop(part, "FapBody", json.dumps({**b, "step_path": str(path)}, ensure_ascii=False))
        for x in rest["bodies"]:
            if x["id"] == b["id"]:
                x["step_path"] = str(path)
        B._prop(part, FOLLOW, _size(part.Shape))
    B._prop(analysis, "FapStudy", json.dumps(rest, ensure_ascii=False))
    return True


def withdraw(analysis) -> bool:
    """草图改过、还没重算：旧的应力云图收起来，分析标上“改过，待复核”。改回来或重算以后去掉。返回是不是待复核"""
    mark, on = T("（改过，待复核）"), bool(changed(analysis))
    has = analysis.Label.endswith(mark)
    if on and not has:
        analysis.Label += mark
        for o in analysis.Group:
            if o.TypeId == "Fem::FemPostPipeline" and getattr(o, "ViewObject", None) is not None:
                o.ViewObject.Visibility = False
        for o in changed(analysis):
            if getattr(o, "ViewObject", None) is not None:
                o.ViewObject.Visibility = True
    elif has and not on:
        analysis.Label = analysis.Label[:-len(mark)]
    return on


def _watch(name: str) -> None:
    """每秒看一眼草图改没改（用文档观察器会弄坏 FreeCAD 自己新建对象的过程，见 F21）；文档关了就停"""
    import FreeCAD

    if not FreeCAD.GuiUp:
        return
    from PySide import QtCore

    timer = QtCore.QTimer()

    def go():
        if name not in FreeCAD.listDocuments():
            timer.stop()
            _WATCH.pop(name, None)
            return
        for o in FreeCAD.getDocument(name).Objects:
            if "FapStudy" in o.PropertiesList:
                withdraw(o)
    timer.timeout.connect(go)
    timer.start(1000)
    _WATCH[name] = timer


_WATCH: dict = {}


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
