"""设计研究在界面里的那一半（细则-F17 PR ④）：从当前分析列出能改的量、把面板里填的写成 fea-design/1、起后台计算、出对比表和曲线。

计算在 analysis/fea/design.py，重建在 fem_rebuild.py（另一个 FreeCAD 进程，只动副本）。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from analysis.fea import design as D
from assist import i18n
from assist.i18n import tr as T

GOALS = {                                                   # 目标：说法、指标、方向
    "mass": ("重量最轻", "mass", "minimize"),
    "stress": ("最大应力最小", "stress_max", "minimize"),
    "disp": ("最大位移最小", "displacement_max", "minimize"),
    "freq": ("一阶频率最高", "frequency", "maximize"),
}
LIMITS = {                                                  # 限制：说法、指标、上限还是下限
    "safety": ("安全系数不低于", "safety_factor", "min"),
    "stress": ("最大应力不超过（MPa）", "stress_max", "max"),
    "disp": ("最大位移不超过（mm）", "displacement_max", "max"),
    "freq": ("一阶频率不低于（Hz）", "frequency", "min"),
    "buckling": ("屈曲系数不低于", "buckling_factor", "min"),
    "mass": ("重量不超过（kg）", "mass", "max"),
}
IDS = {"mass": "mass", "stress_max": "stress", "safety_factor": "safety", "displacement_max": "disp", "frequency": "freq", "buckling_factor": "buckling"}
NAMES = {"mass": "重量", "stress": "最大应力", "safety": "安全系数", "disp": "最大位移", "freq": "一阶频率", "buckling": "屈曲系数"}
ROLES = {"start": "起步", "explore": "试探", "pick": "推荐", "table": "方案", "final": "完整核查"}
VERDICTS = {"pass": "通过", "fail": "不通过", "unknown": "未知"}
LOAD_NAMES = {"force": "力", "pressure": "压力", "torque": "扭矩", "moment": "力矩", "bearing_load": "轴承载荷"}
LOAD_KEYS = {"force": ("vector_n", "N"), "pressure": ("value_mpa", "MPa"), "torque": ("value_nm", "N·m"), "moment": ("vector_nm", "N·m"),
             "bearing_load": ("force_n", "N")}


class DesignError(ValueError):
    pass


def part_of(analysis):
    """分析里唯一的零件；几个零件时不能改尺寸，返回 None"""
    from freecad_addon.fc import fem_bridge as B

    parts = [o for o in analysis.Document.Objects if "FapBody" in o.PropertiesList and B._jget(o, "FapBody")]
    return parts[0] if len(parts) == 1 else None


def quantities(analysis, study: dict) -> list[dict]:
    """能改的量：零件的尺寸（在当前模型上读）、载荷大小、壳厚。[{cad 或 path, label, value, unit}]"""
    from freecad_addon.fc import fem_rebuild

    out = []
    part = part_of(analysis)
    if part is not None:
        out += [d for d in fem_rebuild.dimensions(part) if d["value"]]
    for i, ld in enumerate(study.get("loads") or []):
        key, unit = LOAD_KEYS.get(ld["type"], (None, None))
        if key is None:
            continue
        name = T(LOAD_NAMES[ld["type"]]) + f" {i + 1}"
        v = ld[key]
        if isinstance(v, list):
            out += [{"path": f"/loads/{i}/{key}/{j}", "label": f"{name} · {'xyz'[j]}", "value": float(x), "unit": unit}
                    for j, x in enumerate(v) if abs(x) > 1e-9 * max(map(abs, v))]
        else:
            out.append({"path": f"/loads/{i}/{key}", "label": name, "value": float(v), "unit": unit})
    for i, b in enumerate(study["bodies"]):
        if b.get("thickness_mm"):
            out.append({"path": f"/bodies/{i}/thickness_mm", "label": T("壳厚") + f" {b['id']}", "value": float(b["thickness_mm"]), "unit": "mm"})
    return out


def var_names(items: list[dict]) -> list[str]:
    """变量名：尺寸有合适的英文名就用它，否则 x1、x2…（方案表里要打字，短一点好）"""
    out: list[str] = []
    for n, q in enumerate(items, 1):
        s = (q.get("cad") or "").split(".")[-1]
        s = s if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}", s) else f"x{n}"
        out.append(s if s not in out else f"x{n}")
    return out


def parse_points(text: str, names: list[str], materials: list[str]) -> list[dict]:
    """方案表：一行一个，“加厚：a=10，b=8，材料=7075-T6”；冒号前是名字，可不写"""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^([^=:：]+)[:：](.*)$", line)
        p: dict = {"name": m.group(1).strip()} if m else {}
        vals = {}
        for part in re.split(r"[,，;；]", m.group(2) if m else line):
            if not part.strip():
                continue
            k, eq, v = (x.strip() for x in part.partition("="))
            if not eq:
                raise DesignError(f"方案第 {n} 行看不懂：{part.strip()}（写成 名称=数值）")
            if k in ("材料", "material"):
                if v not in materials:
                    raise DesignError(f"方案第 {n} 行：材料 {v} 不在要比较的材料里")
                p["material"] = v
                continue
            if k not in names:
                raise DesignError(f"方案第 {n} 行：没有选中叫 {k} 的尺寸（选中的有：{'、'.join(names) or '—'}）")
            try:
                vals[k] = float(v)
            except ValueError:
                raise DesignError(f"方案第 {n} 行：{k} 的值 {v} 不是数") from None
        if vals:
            p["values"] = vals
        out.append(p)
    if not out:
        raise DesignError("还没有写方案：一行一个，例如 a=10，b=8")
    return out


def even_points(name: str, low: float, high: float, n: int) -> str:
    """一个变量按范围均分成 n 个方案"""
    return "\n".join(f"{name}={low + (high - low) * i / (n - 1):.6g}" for i in range(n))


def metrics_of(study: dict) -> list[dict]:
    """算例的分析步能给出的指标；同类分析步有几个时取第一个"""
    first: dict = {}
    for s in study["steps"]:
        first.setdefault(s["type"], s["id"])
    beam = any(b.get("kind") == "beam" for b in study["bodies"])
    out = [] if beam else [{"id": "mass", "kind": "mass"}]
    if "static" in first:
        out += [{"id": IDS[k], "kind": k, "step": first["static"]} for k in ("stress_max", "safety_factor", "displacement_max")]
    if "modal" in first:
        out.append({"id": "freq", "kind": "frequency", "step": first["modal"], "mode": 1})
    if "buckling" in first:
        out.append({"id": "buckling", "kind": "buckling_factor", "step": first["buckling"]})
    return out


def work_dir(analysis) -> Path:
    from freecad_addon.fc import fem_flow as F  # 要 FreeCAD，用到才导入

    d = F.work_dir(analysis) / "design"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _model_copy(part, wd: Path) -> str:
    """当前模型存一份副本给后台用。内容没变就用原来那份——文件指纹不变，算过的方案才能接着用"""
    from freecad_addon.fc import fem_rebuild

    h = hashlib.sha256(json.dumps(sorted((d["cad"], d["value"]) for d in fem_rebuild.dimensions(part))).encode())
    for o in fem_rebuild._chain(part):
        h.update(f"{o.Name}|{o.TypeId}|{fem_rebuild._driven(o) and o.ExpressionEngine}|".encode())
        sh = getattr(o, "Shape", None)
        if sh is not None and not sh.isNull():
            b = sh.BoundBox
            h.update(f"{sh.Area:.6g} {sh.Volume:.6g} {b.XMin:.5g} {b.XMax:.5g} {b.YMin:.5g} {b.YMax:.5g} {b.ZMin:.5g} {b.ZMax:.5g}".encode())
    path = wd / f"model_{h.hexdigest()[:12]}.FCStd"
    if not path.is_file():
        part.Document.saveCopy(str(path))
    return str(path)


def build(analysis, cfg: dict) -> dict:
    """面板里填的 → fea-design/1。cfg：{variables: [{cad/path, label, unit, low, high, step?, name}], method, points（文字）,
    materials: [id], goal, limits: {键: 数}, max_solves?}"""
    from freecad_addon.fc import fem_flow as F  # 要 FreeCAD，用到才导入

    study, _wd = F.prepare_run(analysis)
    vs = [{k: v for k, v in x.items() if k in ("name", "label", "cad", "path", "unit", "low", "high", "step") and v is not None}
          for x in cfg["variables"]]
    mats = cfg.get("materials") or []
    if not vs and len(mats) < 2:
        raise DesignError("先勾选至少一个要改的量，或写两种以上要比较的材料")
    d: dict = {"format": "fea-design/1", "name": study.get("name") or "design", "study": study, "variables": vs, "method": cfg["method"],
               "metrics": metrics_of(study), "source": cfg.get("source") or "手工"}
    have = {m["id"] for m in d["metrics"]}
    if any(v.get("cad") for v in vs):
        part = part_of(analysis)
        if part is None:
            raise DesignError("改尺寸时分析里只能有一个零件")
        d["geometry"] = [{"body": study["bodies"][0]["id"], "document": _model_copy(part, work_dir(analysis)), "object": part.Name}]
    if len(mats) >= 2:
        d["materials"] = {"body": study["bodies"][0]["id"], "ids": mats}
    elif mats:
        raise DesignError("要比较的材料至少写两种；只用现在的材料就留空")
    lim = []
    for k, x in (cfg.get("limits") or {}).items():
        name, kind, side = LIMITS[k]
        if IDS[kind] not in have:
            raise DesignError(f"限制“{name}”用不了：算例里没有对应的分析步")
        lim.append({"metric": IDS[kind], side: float(x)})
    if lim:
        d["constraints"] = lim
    if cfg["method"] == "table":
        d["points"] = parse_points(cfg.get("points") or "", [v["name"] for v in vs], mats)
    else:
        name, kind, sense = GOALS[cfg["goal"]]
        if IDS[kind] not in have:
            raise DesignError(f"目标“{name}”用不了：算例里没有对应的分析步")
        if not lim:
            raise DesignError("自动找至少要有一条限制：没有限制时，最轻的就是最薄的")
        d["objective"] = {"metric": IDS[kind], "sense": sense}
        if cfg.get("max_solves"):
            d["search"] = {"max_solves": int(cfg["max_solves"])}
    try:
        D.validate(d)
    except D.DesignInvalid as e:
        raise DesignError(str(e)) from e
    return d


def kinds_of(study: dict) -> list[str]:
    """算例能给出的结果（起草时告诉 AI；界面里目标、限制的键）"""
    return [m["id"] for m in metrics_of(study)]


def draft(statement: str, items: list[dict], names: list[str], study: dict, client) -> dict:
    """一句话 → 面板里要填的（后台线程）：AI 提议、程序核对。不算"""
    from assist import fea_design_draft as X

    if not statement.strip():
        raise DesignError("先写一句话：想改什么、有什么要求")
    return X.draft(statement, [{**q, "name": n} for n, q in zip(names, items, strict=True)], kinds_of(study), client,
                   model=getattr(client, "model", None) or X.DEFAULT_MODEL)


def points_text(points: list[dict]) -> str:
    """方案（变量名 → 值）写成面板里的文字"""
    return "\n".join(_comma().join(f"{k}={x:.6g}" for k, x in p.items()) for p in points)


def draft_lines(r: dict) -> list[str]:
    """起草后给人看的话：追问在前，再是没采用的、要留意的"""
    out = [T(f"追问：{T(q)}") for q in r["questions"]]
    out += [T(f"未采用：{T(NAMES.get(x['what'], x['what']))}——{T(x['reason'])}") for x in r["rejected"]]
    out += [T(n) for n in r["notes"]]
    return [*out, T("已填到下面，请核对，没问题再点“开始算”")]


def compute(design: dict, wd: Path, command, on_point=None, on_estimate=None) -> dict:
    """真算（后台线程里调）。command：启动 FreeCAD 后台进程的命令，不改 CAD 尺寸时不用"""
    from analysis.fea import run_study, solve
    from assist import fea_edition
    from freecad_addon.fc import fem_flow as F  # 要 FreeCAD，用到才导入
    from freecad_addon.fc.client import HeadlessWorker

    F._pro(design["study"])
    cap = fea_edition.element_cap()

    def one(study):
        if cap and not (study.get("mesh") or {}).get("max_elements"):
            study = {**study, "mesh": {**(study.get("mesh") or {}), "max_elements": cap}}
        return run_study(study)

    (wd / "design.json").write_text(json.dumps(design, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    w = HeadlessWorker(timeout_s=300, command=command) if design.get("geometry") else None
    try:
        with solve.interactive():
            ev = D.Evaluator(design, wd, w.call if w else None, one)
            r = D.run(design, ev, journal=wd / "points.jsonl", on_point=on_point, on_estimate=on_estimate)
    finally:
        if w:
            w.close()
    (wd / "result.json").write_text(json.dumps(r, ensure_ascii=False) + "\n", encoding="utf-8")
    return r


# ---------------------------------------------------------------- 表和曲线

def _comma() -> str:
    return ", " if i18n.lang() == "en" else "，"


def _name(design: dict, mid: str) -> str:
    return T(NAMES[IDS[next(m["kind"] for m in design["metrics"] if m["id"] == mid)]])


def header(design: dict) -> list[str]:
    """对比表的表头"""
    out = [T("序号"), T("来历"), T("结论")]
    out += [f"{v.get('label') or v['name']}" + (f" ({v['unit']})" if v["unit"] != "1" else "") for v in design["variables"]]
    if design.get("materials"):
        out.append(T("材料"))
    units = {m["id"]: D.UNITS[m["kind"]] for m in design["metrics"]}
    out += [_name(design, m["id"]) + (f" ({units[m['id']]})" if units[m["id"]] else "") for m in design["metrics"]]
    return [*out, T("应力所在面")]


def verdict_text(design: dict, p: dict) -> str:
    """对比表的“结论”一栏：做不出来的写原因"""
    if not p["ok"]:
        return T(p["reason"])
    if p["role"] == "final":
        return T("完整核查") + T("：") + T(VERDICTS[p["verdict"]]) + ("" if p["feasible"] else T("，但超限"))
    if not design.get("constraints"):
        return T("算出")
    return T("满足限制") if p["feasible"] else T(f"超限 {p['violation'] * 100:.1f} %")


def line(design: dict, p: dict) -> list[str]:
    """对比表的一行。表里的数都是真算的"""
    row = [str(p["n"]), p.get("name") or T(ROLES[p["role"]]), verdict_text(design, p)]
    row += [f"{p['values'][v['name']]:.5g}" for v in design["variables"]]
    if design.get("materials"):
        row.append(p.get("material") or next(b["material"] for b in design["study"]["bodies"] if b["id"] == design["materials"]["body"]))
    if not p["ok"]:
        return [*row, *["—"] * len(design["metrics"]), "—"]
    f = next(iter((p.get("stress_face") or {}).values()), None)
    return [*row, *[f"{p['metrics'][m['id']]:.4g}" for m in design["metrics"]], str(f) if f is not None else "—"]


def summary(design: dict, r: dict) -> str:
    """一段话的结论（面板下方）"""
    out = []
    b = r.get("best")
    if b:
        vals = _comma().join(f"{v.get('label') or v['name']} = {b['values'][v['name']]:.4g}" for v in design["variables"])
        nums = _comma().join(f"{_name(design, k)} {x:.4g} {r['units'][k]}".strip() for k, x in b["metrics"].items())
        out.append(T("入选方案：") + vals + (_comma() + b["material"] if b.get("material") else ""))
        out.append(T("真算结果：") + nums)
        out.append(T("完整核查") + T("：") + T(VERDICTS[b["verdict"]]))
    elif design["method"] == "search":
        out.append(T("没有入选的方案"))
    out += [T(s["stopped"]) for s in r.get("searches") or [] if s.get("stopped")]
    out += [T(m) for m in r["messages"]]
    return "\n".join(out)


def charts(design: dict, r: dict) -> list[dict]:
    """曲线：方案表只改一个量时，结果随它的变化（真算）；自动找时，每个量单独变化的影响（推测）和各量的影响大小"""
    names = {v["name"]: v for v in design["variables"]}
    units = r["units"]
    out = []

    def lab(v):
        return f"{v.get('label') or v['name']}" + (f" {v['unit']}" if v["unit"] != "1" else "")

    if design["method"] == "table":
        moved = [v for v in names if len({p["values"][v] for p in r["points"]}) > 1]
        ok = [p for p in r["points"] if p["ok"]]
        if len(moved) == 1 and len(ok) > 1 and len({p.get("material") for p in ok}) == 1:
            v = names[moved[0]]
            ok.sort(key=lambda p: p["values"][moved[0]])
            for m in design["metrics"]:
                out.append({"title": T(f"{_name(design, m['id'])}随{v.get('label') or v['name']}的变化（真算）"), "x_label": lab(v),
                            "y_label": f"{_name(design, m['id'])} {units[m['id']]}".strip(), "x": [p["values"][moved[0]] for p in ok],
                            "y": [p["metrics"][m["id"]] for p in ok], "markers": True, "log_y": False, "mark": None})
        return out
    for s in r.get("searches") or []:
        for m, e in (s.get("effects") or {}).items():
            for k, q in e.items():
                v = names[k]
                pts = [p for p in r["points"] if p["ok"] and p.get("material") == s.get("material")]
                out.append({"title": T(f"{_name(design, m)}随{v.get('label') or v['name']}的变化（推测，其余取入选方案；影响占 {q['total'] * 100:.0f} %）")
                            + (f" · {s['material']}" if s.get("material") else ""),
                            "x_label": lab(v), "y_label": f"{_name(design, m)} {units[m]}".strip(), "x": q["curve"]["x"], "y": q["curve"]["y"],
                            "log_y": False, "mark": None, "dots_label": T("真算过的方案"), "dots": ([p["values"][k] for p in pts], [p["metrics"][m] for p in pts])})
    return out


def effect_lines(r: dict, design: dict) -> list[str]:
    """哪个量最管用：按影响大小排，一项结果一行"""
    names = {v["name"]: v.get("label") or v["name"] for v in design["variables"]}
    out = []
    for s in r.get("searches") or []:
        for m, e in (s.get("effects") or {}).items():
            order = sorted(e.items(), key=lambda x: -x[1]["total"])
            out.append((f"{s['material']} · " if s.get("material") else "") + _name(design, m) + T("：") +
                       _comma().join(f"{names[k]} {q['total'] * 100:.0f} %" for k, q in order))
    return out
