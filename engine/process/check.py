"""工序数据（`process-plan/1`，ADR-0191）的引用与写法核对（ADR-0164 第 13.2.2 节 B1c 第 1 步）。纯函数。

格式本身由 schema 查；这里查 schema 查不了的（ADR-0191 第 12 条）：
- 编号不重复：工件、辅助特征（同一工件内）、工序号、工序尺寸（全文件）；工序内的装夹、工步；装夹内的定位；
- 零件要求文件的内容指纹与给的文件一致（算法见 ADR-0191 第 1 条）；
- 引用都存在：特征（零件要求 features 或 aux_features，`#n` 不超出面数）、特性、工序尺寸、合件的组成；
  特征只能是工序所在工件本身、它所属的合件、或（合件工序）它包含的零件上的；
- 辅助特征的 id 不与同一工件零件要求里的特征、特性同名，零件要求自己的特征 id 与特性 id 也不重名；
- 工步“做完即应满足”的特性（`realizes`）：同一特性只挂一次，它指的面在这一步做完时都已精加工（按工序先后；合件与零件上
  同一个面按几何认作同一个面；“先后”按文件里工序排列的顺序，录入时按实际加工顺序排）；定位面写“铸面”的此前没加工过，写“已加工”的此前加工过；在机测量的测点指在它的定位特征上、误差项的 `applies_to` 指在测点特征上；
- 工步的 `datums` 指到本装夹的定位，夹紧力变化指到本工序的工步；
- 数值自洽：偏差上 ≥ 下，间隙下限 ≤ 上限；
- 定位方式与特征几何对得上：销、涨销、涨芯轴、在机测量、找正、V 形块要指圆柱面，平面、点支承、可调支承要指平面；
- 给了模型的面：辅助特征每个几何条件正好指到一个面；
- 待定项涉及的工序（经特征、特性、工序尺寸，或直接写的工序号）判 unknown；缺零件要求文件的引用判 unknown，不判错。

每道工序另给一个状态（`by_operation`）。pass 只表示“写法、引用核对过”，不表示工艺可行——那是 B1c 后面几步（定位误差、尺寸链、覆盖）的事。
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.partreq.faces import ModelFace, find
from engine.result import FAIL, PASS, UNKNOWN, WARN, CheckResult, Finding, overall, worst

CYLINDER_METHODS = {"round_pin", "diamond_pin", "expanding_pin", "diamond_expanding_pin", "expanding_mandrel", "v_block",
                    "probed", "aligned"}
PLANE_METHODS = {"plane", "point_supports", "adjustable_support"}


def content_sha256(doc: Mapping) -> str:
    """零件要求文件的内容指纹（ADR-0191 第 1 条）。"""
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass
class Report:
    results: list[CheckResult]
    by_operation: dict[int, str] = field(default_factory=dict)
    aux_faces: dict[str, list[int]] = field(default_factory=dict)     # “工件:辅助特征” → 对上的模型面序号

    @property
    def status(self) -> str:
        return overall(self.results)

    def to_dict(self) -> dict:
        return {"status": self.status, "results": [r.to_dict() for r in self.results],
                "by_operation": {str(k): v for k, v in self.by_operation.items()},
                "aux_faces": {k: list(v) for k, v in self.aux_faces.items()}}


def _dupes(values) -> list:
    return sorted(k for k, n in Counter(values).items() if n > 1)


class _Ctx:
    """一份工序数据加它引用的零件要求，查引用用。"""

    def __init__(self, plan: Mapping, reqs: Mapping[str, Mapping]):
        self.plan = plan
        self.wps = {w["id"]: w for w in plan.get("workpieces", [])}
        self.reqs = reqs
        self.features: dict[str, dict[str, int]] = {}   # 工件 → 特征 id → 面数
        self.surfaces: dict[str, dict[str, list[str]]] = {}   # 工件 → 特征 id → 各面的面型
        self.chars: dict[str, set[str]] = {}
        for wid in self.wps:
            doc = reqs.get(wid) or {}
            feats = {f["id"]: f for f in doc.get("features", [])}
            for a in plan.get("aux_features", []):
                if a["workpiece"] == wid:
                    feats.setdefault(a["id"], a)
            self.features[wid] = {k: len(f.get("faces", [])) for k, f in feats.items()}
            self.surfaces[wid] = {k: [s.get("surface", "other") for s in f.get("faces", [])] for k, f in feats.items()}
            self.chars[wid] = {c["id"] for c in doc.get("characteristics", [])}
        self.dims = {d["id"] for d in _all_dims(plan)}
        self.sel: dict[str, dict[str, list]] = {}    # 工件 → 特征 id → 各面的几何键（形心取到 0.01 mm）
        for wid in self.wps:
            doc = reqs.get(wid) or {}
            feats = list(doc.get("features", [])) + [a for a in plan.get("aux_features", []) if a["workpiece"] == wid]
            self.sel[wid] = {f["id"]: [(x.get("surface"), tuple(round(c, 2) for c in x["center"])) for x in f.get("faces", [])] for f in feats}

    def keys(self, ref: str) -> set:
        """特征引用指的面（几何键）；合件与零件上的同一个面键相同"""
        wid, rest = ref.split(":", 1)
        fid, _, n = rest.partition("#")
        ks = self.sel.get(wid, {}).get(fid, [])
        return {ks[int(n) - 1]} if n and int(n) <= len(ks) else set(ks)

    def related(self, op_wp: str, ref_wp: str) -> bool:
        if op_wp == ref_wp:
            return True
        a, b = self.wps.get(op_wp, {}), self.wps.get(ref_wp, {})
        return op_wp in b.get("parts", []) or ref_wp in a.get("parts", [])

    def feature(self, ref: str, op_wp: str | None) -> str | None:
        """特征引用对不对；对返回 None，不对返回原因。"""
        wid, rest = ref.split(":", 1)
        fid, _, n = rest.partition("#")
        if wid not in self.wps:
            return f"{ref}：没有工件 {wid}"
        if op_wp is not None and not self.related(op_wp, wid):
            return f"{ref}：工序在 {op_wp} 上，{wid} 既不是它所属的合件也不是它的组成件"
        if fid not in self.features[wid]:
            return f"{ref}：{wid} 的零件要求和辅助特征里都没有特征 {fid}"
        if n and int(n) > self.features[wid][fid]:
            return f"{ref}：特征 {fid} 只有 {self.features[wid][fid]} 个面"
        return None

    def surface_kinds(self, ref: str) -> set[str]:
        wid, rest = ref.split(":", 1)
        fid, _, n = rest.partition("#")
        kinds = self.surfaces.get(wid, {}).get(fid, [])
        return {kinds[int(n) - 1]} if n and int(n) <= len(kinds) else set(kinds)

    def char(self, ref: str, op_wp: str | None) -> str | None:
        wid, cid = ref.split(":", 1)
        if wid not in self.wps:
            return f"{ref}：没有工件 {wid}"
        if op_wp is not None and not self.related(op_wp, wid):
            return f"{ref}：工序在 {op_wp} 上，{wid} 既不是它所属的合件也不是它的组成件"
        if cid not in self.chars[wid]:
            return f"{ref}：{wid} 的零件要求里没有特性 {cid}"
        return None


def _all_dims(plan: Mapping):
    for b in plan.get("blanks", []):
        yield from b["dims"]
    for op in plan.get("operations", []):
        for s in op.get("setups", []):
            for st in s["steps"]:
                yield from st.get("process_dims", [])


def _steps(op: Mapping):
    for s in op.get("setups", []):
        for st in s["steps"]:
            yield s, st


def _op_feature_refs(op: Mapping):
    """一道工序里所有特征引用：(位置说明, 引用)。"""
    for s in op.get("setups", []):
        for loc in s["locating"]:
            for f in loc["features"]:
                yield f"装夹 {s['id']} 定位 {loc['id']}", f
            for m in loc.get("measurements", []):
                yield f"装夹 {s['id']} 定位 {loc['id']} 测点", m["feature"]
            for e in loc.get("error_sources", []):
                if "applies_to" in e:
                    yield f"装夹 {s['id']} 定位 {loc['id']} 误差项", e["applies_to"]
        for c in s.get("clamping", []) + s.get("aux_supports", []):
            for f in c.get("at", []):
                yield f"装夹 {s['id']} 夹紧 / 辅助支承", f
        for st in s["steps"]:
            for p in st.get("produces", []):
                yield f"工步 {st['id']}", p["feature"]
            for d in st.get("process_dims", []):
                for f in d["features"] + d.get("from", []):
                    yield f"工序尺寸 {d['id']}", f
    for i in op.get("inspect", []):
        for it in i.get("items", []):
            for f in it.get("features", []):
                yield "检验项", f


def _check_ids(plan: Mapping) -> CheckResult:
    found = []

    def dup(what, values):
        d = _dupes(values)
        if d:
            found.append(Finding(FAIL, f"{what}重复：{', '.join(map(str, d))}"))

    dup("工件号", [w["id"] for w in plan.get("workpieces", [])])
    dup("辅助特征号", [f"{a['workpiece']}:{a['id']}" for a in plan.get("aux_features", [])])
    dup("工序号", [o["seq"] for o in plan.get("operations", [])])
    dup("工序尺寸号", [d["id"] for d in _all_dims(plan)])
    for op in plan.get("operations", []):
        dup(f"工序 {op['seq']} 的装夹号", [s["id"] for s in op.get("setups", [])])
        dup(f"工序 {op['seq']} 的工步号", [st["id"] for _, st in _steps(op)])
        for s in op.get("setups", []):
            dup(f"工序 {op['seq']} 装夹 {s['id']} 的定位号", [loc["id"] for loc in s["locating"]])
    dup("待定项号", [q["id"] for q in plan.get("open_questions", [])])
    return CheckResult("process_ids", found or [Finding(PASS, "编号都不重复")])


def _check_workpieces(plan: Mapping, ctx: _Ctx) -> CheckResult:
    found = []
    for w in plan.get("workpieces", []):
        doc = ctx.reqs.get(w["id"])
        if doc is None:
            found.append(Finding(UNKNOWN, f"工件 {w['id']}：没有给零件要求文件 {w['requirements']['path']}，引用没法核对"))
            continue
        got = content_sha256(doc)
        if got != w["requirements"]["content_sha256"]:
            found.append(Finding(FAIL, f"工件 {w['id']}：零件要求文件 {w['requirements']['path']} 改过（内容指纹对不上），工序数据要重新对照"))
        for p in w.get("parts", []):
            if p not in ctx.wps:
                found.append(Finding(FAIL, f"合件 {w['id']} 的组成件 {p} 不在工件表里"))
            elif ctx.wps[p]["kind"] != "part":
                found.append(Finding(FAIL, f"合件 {w['id']} 的组成件 {p} 不是零件"))
    return CheckResult("process_workpieces", found or [Finding(PASS, "零件要求文件都对上了")])


def _check_aux(plan: Mapping, ctx: _Ctx) -> CheckResult:
    found = []
    for a in plan.get("aux_features", []):
        wid = a["workpiece"]
        if wid not in ctx.wps:
            found.append(Finding(FAIL, f"辅助特征 {a['id']}：没有工件 {wid}"))
            continue
        doc = ctx.reqs.get(wid) or {}
        if a["id"] in {f["id"] for f in doc.get("features", [])} | ctx.chars[wid]:
            found.append(Finding(FAIL, f"辅助特征 {wid}:{a['id']} 与零件要求里的特征或特性同名"))
    for wid, doc in ctx.reqs.items():
        both = {f["id"] for f in doc.get("features", [])} & {c["id"] for c in doc.get("characteristics", [])}
        if both:
            found.append(Finding(FAIL, f"{wid} 的零件要求里特征与特性同名：{', '.join(sorted(both))}"))
    return CheckResult("process_aux_features", found or [Finding(PASS, "辅助特征不与零件要求同名，特征与特性不重名")])


def _check_refs(plan: Mapping, ctx: _Ctx, marks: dict[int, list[str]]) -> CheckResult:
    found = []
    for op in plan.get("operations", []):
        seq, wp = op["seq"], op["workpiece"]
        if wp not in ctx.wps:
            found.append(Finding(FAIL, f"工序 {seq}：没有工件 {wp}"))
            marks[seq].append(FAIL)
            continue
        used = {r.split(":")[0] for _, r in _op_feature_refs(op)} | {wp}
        used |= {r.split(":")[0] for _, st in _steps(op) for r in st.get("realizes", [])}
        used |= {r.split(":")[0] for i in op.get("inspect", []) for r in i.get("characteristics", [])}
        missing = sorted(w for w in used if w in ctx.wps and w not in ctx.reqs)
        if missing:
            found.append(Finding(UNKNOWN, f"工序 {seq}：没有给 {', '.join(missing)} 的零件要求文件，引用没核对"))
            marks[seq].append(UNKNOWN)
            continue
        bad = [f"{where} {msg}" for where, ref in _op_feature_refs(op) if (msg := ctx.feature(ref, wp))]
        for _, st in _steps(op):
            bad += [f"工步 {st['id']} {m}" for r in st.get("realizes", []) if (m := ctx.char(r, wp))]
        for i in op.get("inspect", []):
            bad += [f"检验 {m}" for r in i.get("characteristics", []) if (m := ctx.char(r, wp))]
            bad += [f"检验：没有工序尺寸 {d}" for d in i.get("dims", []) if d not in ctx.dims]
        for b in bad:
            found.append(Finding(FAIL, f"工序 {seq}：{b}"))
        marks[seq].append(FAIL if bad else PASS)
    for b in plan.get("blanks", []):
        for d in b["dims"]:
            for f in d["features"] + d.get("from", []):
                if f.split(":")[0] in ctx.wps and f.split(":")[0] not in ctx.reqs:
                    found.append(Finding(UNKNOWN, f"毛坯尺寸 {d['id']}：没有给 {f.split(':')[0]} 的零件要求文件"))
                elif msg := ctx.feature(f, b["workpiece"]):
                    found.append(Finding(FAIL, f"毛坯尺寸 {d['id']}：{msg}"))
    for q in plan.get("open_questions", []):
        for r in q.get("refs", []):
            wid, rest = r.split(":", 1)
            fid = rest.partition("#")[0]
            if wid in ctx.wps and wid not in ctx.reqs:
                continue
            if wid not in ctx.wps or (fid not in ctx.features[wid] and fid not in ctx.chars[wid] and fid not in ctx.dims):
                found.append(Finding(FAIL, f"待定项 {q['id']}：{r} 指不到特征、特性或工序尺寸"))
    return CheckResult("process_references", found or [Finding(PASS, "引用都存在")])


def _check_setups(plan: Mapping, ctx: _Ctx, marks: dict[int, list[str]]) -> CheckResult:
    found = []
    for op in plan.get("operations", []):
        seq = op["seq"]
        steps = {st["id"] for _, st in _steps(op)}
        for s in op.get("setups", []):
            locs = {loc["id"]: loc for loc in s["locating"]}
            for st in s["steps"]:
                for d in st["datums"]:
                    if d not in locs:
                        found.append(Finding(FAIL, f"工序 {seq} 工步 {st['id']}：定位 {d} 不在装夹 {s['id']} 里"))
                        marks[seq].append(FAIL)
            for c in s.get("clamping", []) + s.get("aux_supports", []):
                for ch in c.get("changes", []):
                    for x in ch["steps"]:
                        if x not in steps:
                            found.append(Finding(FAIL, f"工序 {seq}：夹紧力变化指的工步 {x} 不存在"))
                            marks[seq].append(FAIL)
            for loc in s["locating"]:
                for f in loc["features"]:
                    kinds = ctx.surface_kinds(f)
                    want = "cylinder" if loc["method"] in CYLINDER_METHODS else "plane" if loc["method"] in PLANE_METHODS else None
                    if want and kinds and kinds != {want}:
                        found.append(Finding(FAIL, f"工序 {seq} 定位 {loc['id']}（{loc['method']}）：{f} 是 {'、'.join(sorted(kinds))}，应为"
                                                   f"{'圆柱面' if want == 'cylinder' else '平面'}"))
                        marks[seq].append(FAIL)
    return CheckResult("process_setups", found or [Finding(PASS, "工步基准、夹紧力变化、定位面型都对得上")])


def _bad_tol(d: Mapping) -> bool:
    return "upper_mm" in d and d["upper_mm"] < d["lower_mm"]


def _check_values(plan: Mapping, marks: dict[int, list[str]]) -> CheckResult:
    found = []
    for d in _all_dims(plan):
        if _bad_tol(d):
            found.append(Finding(FAIL, f"工序尺寸 {d['id']}：上偏差小于下偏差"))
    for op in plan.get("operations", []):
        for s in op.get("setups", []):
            for loc in s["locating"]:
                el = loc.get("element", {})
                cl = el.get("diametral_clearance_mm")
                if cl and cl["min"] > cl["max"]:
                    found.append(Finding(FAIL, f"工序 {op['seq']} 定位 {loc['id']}：间隙下限大于上限"))
                    marks[op["seq"]].append(FAIL)
                if "pin_distance" in el and _bad_tol(el["pin_distance"]):
                    found.append(Finding(FAIL, f"工序 {op['seq']} 定位 {loc['id']}：两销距上偏差小于下偏差"))
                    marks[op["seq"]].append(FAIL)
        for i in op.get("inspect", []):
            for it in i.get("items", []):
                if _bad_tol(it):
                    found.append(Finding(FAIL, f"工序 {op['seq']} 检验项“{it['text']}”：上偏差小于下偏差"))
                    marks[op["seq"]].append(FAIL)
    return CheckResult("process_values", found or [Finding(PASS, "偏差、间隙都自洽")])


def _check_sequence(plan: Mapping, ctx: _Ctx, marks: dict[int, list[str]]) -> CheckResult:
    """按工序先后走一遍：特性挂的工步对不对、定位面铸态 / 已加工写得对不对、测点在不在定位特征上"""
    found = []
    touched: set = set()       # 加工过的面（任何状态）
    finished: set = set()      # 精加工过的面
    realized: dict[str, str] = {}
    chars = {f"{w}:{c['id']}": c for w, doc in ctx.reqs.items() for c in doc.get("characteristics", [])}
    for op in plan.get("operations", []):
        seq = op["seq"]
        if any(r.split(":")[0] not in ctx.reqs for _, r in _op_feature_refs(op)) or op["workpiece"] not in ctx.reqs:
            continue
        for s in op.get("setups", []):
            for loc in s["locating"]:
                for f in loc["features"]:
                    ks = ctx.keys(f)
                    if loc.get("surface_state") == "as_cast" and ks & touched:
                        found.append(Finding(FAIL, f"工序 {seq} 定位 {loc['id']}：{f} 写铸面，但此前已经加工过"))
                        marks[seq].append(FAIL)
                    if loc.get("surface_state") == "machined" and not ks <= touched:
                        found.append(Finding(FAIL, f"工序 {seq} 定位 {loc['id']}：{f} 写已加工，但此前没有工步加工它"))
                        marks[seq].append(FAIL)
                feats = set(loc["features"])
                for m in loc.get("measurements", []):
                    if m["feature"] not in feats:
                        found.append(Finding(FAIL, f"工序 {seq} 定位 {loc['id']}：测点指的 {m['feature']} 不在这条定位的特征里"))
                        marks[seq].append(FAIL)
                measured = {m["feature"] for m in loc.get("measurements", [])}
                for e in loc.get("error_sources", []):
                    if "applies_to" in e and e["applies_to"] not in measured:
                        found.append(Finding(FAIL, f"工序 {seq} 定位 {loc['id']}：误差项“{e['name']}”指的 {e['applies_to']} 不是这条定位的测点特征"))
                        marks[seq].append(FAIL)
            for st in s["steps"]:
                for p in st.get("produces", []):
                    ks = ctx.keys(p["feature"])
                    touched |= ks
                    if p["state"] == "finish":
                        finished |= ks
                for r in st.get("realizes", []):
                    where = f"工序 {seq} 工步 {st['id']}"
                    if r in realized:
                        found.append(Finding(FAIL, f"{where}：特性 {r} 已在 {realized[r]} 挂过"))
                        marks[seq].append(FAIL)
                        continue
                    realized[r] = where
                    c = chars.get(r)
                    if c is None:
                        continue
                    wid = r.split(":")[0]
                    need = set().union(*(ctx.keys(f"{wid}:{f}") for f in c.get("features", []))) if c.get("features") else set()
                    if not need <= finished:
                        found.append(Finding(FAIL, f"{where}：特性 {r} 指的面这时还没精加工完"))
                        marks[seq].append(FAIL)
    return CheckResult("process_sequence", found or [Finding(PASS, "特性挂的工步、定位面状态、测点都对得上")])


def _check_model(plan: Mapping, faces: Mapping[str, Sequence[ModelFace]], hits: dict[str, list[int]]) -> CheckResult:
    found = []
    for a in plan.get("aux_features", []):
        key = f"{a['workpiece']}:{a['id']}"
        fs = faces.get(a["workpiece"])
        if fs is None:
            found.append(Finding(UNKNOWN, f"辅助特征 {key}：没有给 {a['workpiece']} 的模型，指面没核对"))
            continue
        idx = []
        for k, sel in enumerate(a["faces"]):
            m = find(sel, fs)
            if len(m) != 1:
                found.append(Finding(FAIL, f"辅助特征 {key} 第 {k + 1} 个面：几何条件指到 {len(m)} 个面（应正好 1 个）"))
            else:
                idx.append(m[0].index)
        if len(set(idx)) != len(idx):
            found.append(Finding(FAIL, f"辅助特征 {key}：几个几何条件指到同一个面"))
        hits[key] = idx
    if not plan.get("aux_features"):
        return CheckResult("process_aux_faces", [Finding(PASS, "没有辅助特征")])
    return CheckResult("process_aux_faces", found or [Finding(PASS, "辅助特征每个几何条件都正好指到一个面")])


def _check_open(plan: Mapping, ctx: _Ctx, marks: dict[int, list[str]]) -> CheckResult:
    qs = plan.get("open_questions", [])
    if not qs:
        return CheckResult("process_open_questions", [Finding(PASS, "没有待定项")])
    ref_ops: dict[str, set[int]] = {}
    for op in plan.get("operations", []):
        keys = {r for _, r in _op_feature_refs(op)} | {r.partition("#")[0] for _, r in _op_feature_refs(op)}
        for _, st in _steps(op):
            keys |= set(st.get("realizes", []))
            keys |= {f"{op['workpiece']}:{d['id']}" for d in st.get("process_dims", [])}
        for i in op.get("inspect", []):
            keys |= set(i.get("characteristics", [])) | {f"{op['workpiece']}:{d}" for d in i.get("dims", [])}
        for k in keys:
            ref_ops.setdefault(k, set()).add(op["seq"])
    found = []
    for q in qs:
        ops = sorted({s for r in q.get("refs", []) for s in ref_ops.get(r, set()) | ref_ops.get(r.partition("#")[0], set())}
                     | (set(q.get("operations", [])) & set(marks)))
        for s in sorted(set(q.get("operations", [])) - set(marks)):
            found.append(Finding(FAIL, f"待定项 {q['id']}：没有工序 {s}"))
        for s in ops:
            marks[s].append(UNKNOWN)
        found.append(Finding(UNKNOWN if ops else WARN, f"待定项 {q['id']}（{q['ask']} 定）：{q['text']}"
                             + (f"；涉及工序 {', '.join(map(str, ops))}" if ops else "")))
    return CheckResult("process_open_questions", found)


def check(plan: Mapping, reqs: Mapping[str, Mapping], faces: Mapping[str, Sequence[ModelFace]] | None = None) -> Report:
    """核对一份已通过 schema 的工序数据。`reqs`：工件 id → 零件要求（已读成字典）；`faces`：工件 id → 模型面（核对辅助特征指面）。"""
    ctx = _Ctx(plan, reqs)
    marks: dict[int, list[str]] = {op["seq"]: [] for op in plan.get("operations", [])}
    hits: dict[str, list[int]] = {}
    results = [_check_ids(plan), _check_workpieces(plan, ctx), _check_aux(plan, ctx), _check_refs(plan, ctx, marks),
               _check_setups(plan, ctx, marks), _check_values(plan, marks), _check_sequence(plan, ctx, marks), _check_open(plan, ctx, marks)]
    if faces is not None:
        results.append(_check_model(plan, faces, hits))
    elif plan.get("aux_features"):
        results.append(CheckResult("process_aux_faces", [Finding(UNKNOWN, "没有给模型，辅助特征的指面没核对")]))
    by_op = {s: (PASS if worst(v) in ("not_applicable",) else worst(v)) if v else PASS for s, v in marks.items()}
    return Report(results, by_op, hits)
