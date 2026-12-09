"""零件加工要求（`part-requirements/1`）的核对（ADR-0164 第 13.1 节）：程序只查对，不替人定。纯函数。

格式本身（字段、写法、形位公差与基准的搭配）由 schema 查；这里查 schema 查不了的：
- 编号不重复：特征号、基准字母、基准体系号、特性号、球标、视图号、待定项号；
- 引用都存在：基准指的特征、基准体系里的字母、特性指的特征和基准体系、视图和待定项里的特性；
- 数值自洽：上偏差不小于下偏差、抽检件数不多于批量、方向向量不为零；
- 宽度带方向（ADR-0202）：被测轴线时垂直于轴线、被测平面时沿法向；轴线的宽度带没写方向判 unknown；
- 配合代号在 ISO 286 表里查得到（`ingest/iso286.py` 只收 3–80 mm 的常用公差带，查不到判 unknown，不猜），另填了上下偏差的要与代号一致；
- 给了模型的面：每个几何条件正好指到一个面；填的尺寸与模型读到的对得上；模型指纹变了要重新核对；
- 待人定的项涉及的特性判 unknown；基准在别的零件上的，提示要经过两件之间的尺寸链（warn）。

每条特性另给一个状态（`by_characteristic`），面板按它给标注上色。pass 只表示“写法、引用、指面都核对过”，
不表示零件合格——零件合不合格要量了才知道。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.partreq.faces import TOL_MM, ModelFace, find
from engine.result import FAIL, NA, PASS, UNKNOWN, WARN, CheckResult, Finding, overall, worst
from ingest import iso286

FIT_TOL_MM = 5e-5  # 比较偏差时的数值容差（ISO 286 表到 1 µm）
_REF = re.compile(r"^([A-Z]{1,2})(?:-([A-Z]{1,2}))?(?:\((M|L)\))?$")


@dataclass
class Report:
    results: list[CheckResult]
    by_characteristic: dict[str, str] = field(default_factory=dict)   # 特性号 → 状态
    faces: dict[str, list[int]] = field(default_factory=dict)         # 特征号 → 对上的模型面序号（给了模型时）

    @property
    def status(self) -> str:
        return overall(self.results)

    def to_dict(self) -> dict:
        return {"status": self.status, "results": [r.to_dict() for r in self.results],
                "by_characteristic": dict(self.by_characteristic), "faces": {k: list(v) for k, v in self.faces.items()}}


class _Marks:
    """收集每条特性的判定。"""

    def __init__(self, chars: Sequence[Mapping]):
        self.s: dict[str, list[str]] = {c["id"]: [] for c in chars}

    def put(self, cid: str, status: str) -> None:
        if cid in self.s:
            self.s[cid].append(status)

    def final(self) -> dict[str, str]:
        out = {}
        for cid, ss in self.s.items():
            st = worst(ss)
            out[cid] = PASS if st == NA else st
        return out


def _dupes(values) -> list:
    return sorted((v for v, n in Counter(values).items() if n > 1), key=str)


def _check_ids(doc: Mapping) -> CheckResult:
    r = CheckResult("partreq_ids")
    groups = [
        ("特征号", [f["id"] for f in doc.get("features", [])]),
        ("基准字母", [d["label"] for d in doc.get("datums", [])]),
        ("基准体系号", [d["id"] for d in doc.get("datum_systems", [])]),
        ("特性号", [c["id"] for c in doc.get("characteristics", [])]),
        ("球标", [c["balloon"] for c in doc.get("characteristics", [])]),
        ("视图号", [v["id"] for v in doc.get("views", [])]),
        ("待定项号", [q["id"] for q in doc.get("open_questions", [])]),
    ]
    for name, vals in groups:
        d = _dupes(vals)
        r.findings.append(Finding(FAIL, f"{name}重复：{'、'.join(map(str, d))}") if d else Finding(PASS, f"{name}不重复（{len(vals)} 个）"))
    return r


def _ref_letters(ref: str) -> list[str]:
    m = _REF.match(ref)
    return [x for x in (m.group(1), m.group(2)) if x] if m else []


def _check_refs(doc: Mapping, marks: _Marks) -> CheckResult:
    r = CheckResult("partreq_references")
    feats = {f["id"] for f in doc.get("features", [])}
    labels = {d["label"] for d in doc.get("datums", [])}
    systems = {d["id"]: d for d in doc.get("datum_systems", [])}
    chars = {c["id"] for c in doc.get("characteristics", [])}
    bad: list[str] = []
    for d in doc.get("datums", []):
        for fid in ([d["feature"]] if "feature" in d else []) + list(d.get("features", [])):
            if fid not in feats:
                bad.append(f"基准 {d['label']} 指的特征 {fid} 不存在")
    for s in doc.get("datum_systems", []):
        seen: list[str] = []
        for ref in s["refs"]:
            for lab in _ref_letters(ref):
                if lab not in labels:
                    bad.append(f"基准体系 {s['id']} 的基准 {lab} 没有定义")
                if lab in seen:
                    bad.append(f"基准体系 {s['id']} 里基准 {lab} 用了两次")
                seen.append(lab)
    for c in doc.get("characteristics", []):
        mine = []
        for fid in c.get("features", []):
            if fid not in feats:
                mine.append(f"特性 {c['id']}（球标 {c['balloon']}）指的特征 {fid} 不存在")
        if "datum_system" in c and c["datum_system"] not in systems:
            mine.append(f"特性 {c['id']}（球标 {c['balloon']}）的基准体系 {c['datum_system']} 不存在")
        ref2 = c.get("refinement", {}).get("datum_system")
        if ref2 is not None and ref2 not in systems:
            mine.append(f"特性 {c['id']}（球标 {c['balloon']}）复合公差下格的基准体系 {ref2} 不存在")
        if "refinement" in c and c["refinement"]["tolerance_mm"] >= c.get("tolerance_mm", math.inf):
            mine.append(f"特性 {c['id']}（球标 {c['balloon']}）复合公差下格的公差要小于上格")
        if mine:
            marks.put(c["id"], FAIL)
        bad += mine
    for v in doc.get("views", []):
        for cid in v["show"]:
            if cid not in chars:
                bad.append(f"视图 {v['id']} 要显示的特性 {cid} 不存在")
    for q in doc.get("open_questions", []):
        for cid in q.get("characteristics", []):
            if cid not in chars:
                bad.append(f"待定项 {q['id']} 涉及的特性 {cid} 不存在")
    r.findings += [Finding(FAIL, m) for m in bad] or [Finding(PASS, "引用的特征、基准、基准体系、特性都存在")]
    return r


def _zero(v) -> bool:
    return v is not None and not (math.isfinite(sum(x * x for x in v)) and sum(x * x for x in v) > 1e-24)


def _check_values(doc: Mapping, marks: _Marks) -> CheckResult:
    r = CheckResult("partreq_values")
    bad: list[str] = []
    for f in doc.get("features", []):
        for i, s in enumerate(f["faces"]):
            for key in ("normal", "axis_dir"):
                if _zero(s.get(key)):
                    bad.append(f"特征 {f['id']} 第 {i + 1} 个面的 {key} 是零向量")
    for v in doc.get("views", []):
        cam = v.get("camera")
        if cam and (_zero(cam["direction"]) or _zero(cam["up"])):
            bad.append(f"视图 {v['id']} 的相机方向是零向量")
    for c in doc.get("characteristics", []):
        mine = []
        tag = f"特性 {c['id']}（球标 {c['balloon']}）"
        if "upper_mm" in c and "lower_mm" in c and c["upper_mm"] < c["lower_mm"]:
            mine.append(f"{tag}上偏差 {c['upper_mm']} 小于下偏差 {c['lower_mm']}")
        smp = c.get("inspection", {}).get("sampling", {})
        if smp.get("kind") == "sample" and smp["n"] > smp["per"]:
            mine.append(f"{tag}抽检 {smp['n']} 件多于批量 {smp['per']} 件")
        if _zero(c.get("basic", {}).get("direction")):
            mine.append(f"{tag}理论正确方向是零向量")
        if _zero(c.get("display", {}).get("plane_normal")):
            mine.append(f"{tag}标注面法向是零向量")
        if mine:
            marks.put(c["id"], FAIL)
        bad += mine
    r.findings += [Finding(FAIL, m) for m in bad] or [Finding(PASS, "偏差、抽检件数、方向向量自洽")]
    return r


WIDTH_DIR_SYMBOLS = {"straightness", "parallelism", "perpendicularity", "angularity", "position", "symmetry"}
DIR_TOL = 1e-6   # 方向判垂直、平行的余量（单位向量点积）


def _unit(v) -> tuple[float, ...]:
    n = math.sqrt(sum(x * x for x in v))
    return tuple(x / n for x in v)


def _check_zone_direction(doc: Mapping, marks: _Marks) -> CheckResult:
    """宽度带方向（ADR-0202）：零向量 fail；被测是轴线时方向要垂直于轴线，被测是平面时要沿法向（直线度除外）；
    被测是轴线、宽度带、没写方向的判 unknown——两平行面朝哪边没写，判不了，不猜。"""
    r = CheckResult("partreq_zone_direction")
    feats = {f["id"]: f for f in doc.get("features", [])}
    for c in doc.get("characteristics", []):
        if c["type"] != "geometric" or c.get("symbol") not in WIDTH_DIR_SYMBOLS or c.get("zone", "width") != "width":
            continue
        tag = f"特性 {c['id']}（球标 {c['balloon']}）"
        faces = [s for fid in c.get("features", []) for s in feats.get(fid, {}).get("faces", [])]
        axes = [s["axis_dir"] for s in faces if s.get("axis_dir") and not _zero(s["axis_dir"])]
        normals = [s["normal"] for s in faces if s.get("normal") and not _zero(s["normal"])]
        is_axis = bool(faces) and len(axes) == len(faces)
        is_plane = bool(faces) and len(normals) == len(faces)
        d = c.get("zone_direction")
        if d is None:
            if is_axis:
                marks.put(c["id"], UNKNOWN)
                r.findings.append(Finding(UNKNOWN, f"{tag}：被测是轴线、公差带是两平行面，没写方向（zone_direction），判 unknown"))
            continue
        if _zero(d):
            marks.put(c["id"], FAIL)
            r.findings.append(Finding(FAIL, f"{tag}：宽度带方向是零向量"))
            continue
        u = _unit(d)
        if is_axis:
            bad = [a for a in axes if abs(sum(x * y for x, y in zip(u, _unit(a), strict=True))) > DIR_TOL]
            st = FAIL if bad else PASS
            msg = (f"{tag}：宽度带方向 {list(d)} 与被测轴线 {list(bad[0])} 不垂直（两平行面之间的距离要在垂直于轴线的方向量）"
                   if bad else f"{tag}：宽度带方向 {list(d)} 垂直于被测轴线")
        elif is_plane and c["symbol"] != "straightness":
            bad = [n for n in normals if abs(sum(x * y for x, y in zip(u, _unit(n), strict=True))) < 1 - DIR_TOL]
            st = FAIL if bad else PASS
            msg = (f"{tag}：被测是平面，宽度带方向 {list(d)} 不沿平面法向 {list(bad[0])}" if bad
                   else f"{tag}：宽度带方向沿被测平面法向")
        else:
            r.findings.append(Finding(NA, f"{tag}：写了宽度带方向 {list(d)}；被测要素不是单纯的轴线或平面，方向没核对（不记通过）"))
            continue
        marks.put(c["id"], st)
        r.findings.append(Finding(st, msg))
    if not r.findings:
        r.reason = "没有要写方向的宽度带"
    return r


def _check_fits(doc: Mapping, marks: _Marks) -> CheckResult:
    r = CheckResult("partreq_fit_codes")
    for c in doc.get("characteristics", []):
        if c["type"] != "fit":
            continue
        tag = f"特性 {c['id']}（球标 {c['balloon']}）Ø{c['nominal_mm']:g} {c['fit']}"
        dev = iso286.deviations(c["fit"], c["nominal_mm"])
        if dev is None:
            st, msg = UNKNOWN, f"{tag}：程序内置的 ISO 286 表只收 3–80 mm 的常用公差带，这一条查不到偏差，判 unknown（不猜）"
        else:
            up, lo = dev[0] / 1000, dev[1] / 1000
            if "upper_mm" in c or "lower_mm" in c:
                ok = abs(c.get("upper_mm", up) - up) <= FIT_TOL_MM and abs(c.get("lower_mm", lo) - lo) <= FIT_TOL_MM
                st = PASS if ok else FAIL
                msg = (f"{tag}：查表 {up:+.3f}/{lo:+.3f}，另填 {c.get('upper_mm', up):+.3f}/{c.get('lower_mm', lo):+.3f}"
                       + ("，一致" if ok else "，不一致"))
            else:
                st, msg = PASS, f"{tag}：查表 {up:+.3f}/{lo:+.3f} mm"
        marks.put(c["id"], st)
        r.findings.append(Finding(st, msg))
    if not r.findings:
        r.reason = "没有配合代号"
    return r


def _check_open(doc: Mapping, marks: _Marks) -> CheckResult:
    r = CheckResult("partreq_open_questions")
    for q in doc.get("open_questions", []):
        for cid in q.get("characteristics", []):
            marks.put(cid, UNKNOWN)
        r.findings.append(Finding(UNKNOWN, f"待定 {q['id']}：{q['text']}（由{q['ask']}定；涉及 {', '.join(q.get('characteristics', [])) or '—'}）"))
    if not r.findings:
        r.reason = "没有待定项"
    return r


def _check_external(doc: Mapping, marks: _Marks) -> CheckResult:
    r = CheckResult("partreq_external_datums")
    ext = {d["label"]: d["external"] for d in doc.get("datums", []) if "external" in d}
    if not ext:
        r.reason = "基准都在本件上"
        return r
    for lab, e in ext.items():
        users = [c["id"] for c in doc.get("characteristics", []) if lab in _char_letters(doc, c)]
        for cid in users:
            marks.put(cid, WARN)
        r.findings.append(Finding(WARN, f"基准 {lab} 在别的零件上（{e['part']} 的 {e['feature']}）：本件上测不到，"
                                        f"要经过两件之间的尺寸链核算；用到它的特性：{', '.join(users) or '—'}"))
    return r


def _expected(c: Mapping, face: ModelFace) -> float | None:
    """尺寸种类换算成模型上可比的量：孔、轴的直径对圆柱面半径 × 2，半径对半径。"""
    if face.surface != "cylinder" or face.radius_mm is None:
        return None
    return {"diameter": 2 * face.radius_mm, "radius": face.radius_mm}.get(c.get("size_kind"))


def _limits(c: Mapping) -> tuple[float, float] | None:
    if c["type"] == "size":
        return c["nominal_mm"] + c["lower_mm"], c["nominal_mm"] + c["upper_mm"]
    dev = iso286.deviations(c["fit"], c["nominal_mm"]) if c["type"] == "fit" else None
    if dev is None:
        return None
    return c["nominal_mm"] + dev[1] / 1000, c["nominal_mm"] + dev[0] / 1000


def _check_model(doc: Mapping, faces: Sequence[ModelFace], model_sha256: str | None, marks: _Marks,
                 hits: dict[str, list[int]]) -> list[CheckResult]:
    rf = CheckResult("partreq_face_match")
    by_feat: dict[str, list[ModelFace]] = {}
    bad_feats: set[str] = set()
    for f in doc.get("features", []):
        got: list[ModelFace] = []
        for i, sel in enumerate(f["faces"]):
            m = find(sel, faces)
            tag = f"特征 {f['id']}（{f['name']}）第 {i + 1} 个面（{sel['surface']}，形心 {[round(x, 3) for x in sel['center']]}）"
            if len(m) == 1:
                got.append(m[0])
                rf.findings.append(Finding(PASS, f"{tag}：对上模型面 Face{m[0].index + 1}"))
            elif not m:
                bad_feats.add(f["id"])
                rf.findings.append(Finding(FAIL, f"{tag}：模型里找不到这个面"))
            else:
                bad_feats.add(f["id"])
                rf.findings.append(Finding(FAIL, f"{tag}：指到 {len(m)} 个面（{', '.join(f'Face{x.index + 1}' for x in m)}），要补条件区分"))
        by_feat[f["id"]] = got
        hits[f["id"]] = [x.index for x in got]
    for c in doc.get("characteristics", []):
        if any(fid in bad_feats for fid in c.get("features", [])):
            marks.put(c["id"], FAIL)
    for d in doc.get("datums", []):
        for fid in ([d["feature"]] if "feature" in d else []) + list(d.get("features", [])):
            if fid in bad_feats:
                for c in doc.get("characteristics", []):
                    if d["label"] in _char_letters(doc, c):
                        marks.put(c["id"], FAIL)
    # 同一个模型面：在一个特征里出现两次是写错了；被几个特征共用要人看一眼（常是复制粘贴忘了改）
    owners: dict[int, list[str]] = {}
    for fid, got in by_feat.items():
        idx = [x.index for x in got]
        if len(set(idx)) < len(idx):
            bad_feats.add(fid)
            rf.findings.append(Finding(FAIL, f"特征 {fid} 里同一个模型面写了两次"))
        for i in set(idx):
            owners.setdefault(i, []).append(fid)
    for i, fids in sorted(owners.items()):
        if len(fids) > 1:
            rf.findings.append(Finding(WARN, f"模型面 Face{i + 1} 同时属于特征 {'、'.join(fids)}：请确认不是复制后忘了改"))

    rs = CheckResult("partreq_size_vs_model")
    pending: dict[str, list[str]] = {}
    for q in doc.get("open_questions", []):
        for cid in q.get("characteristics", []):
            pending.setdefault(cid, []).append(q["id"])
    for c in doc.get("characteristics", []):
        if c["type"] not in ("size", "fit"):
            continue
        tag = f"特性 {c['id']}（球标 {c['balloon']}）"
        if c.get("size_kind") not in ("diameter", "radius"):
            continue  # 宽度、距离要两个面之间量，这一版不比（ADR 13.1 补记）
        mine = [x for fid in c.get("features", []) for x in by_feat.get(fid, [])]
        if not mine:
            continue  # 指不到面，上面已判 fail
        cyl = [x for x in mine if x.surface == "cylinder"]
        if len(cyl) < len(mine):
            # 直径、半径指到的面不是解析圆柱（STEP 里常把圆柱存成 B 样条）：程序比不了，不能当作对上了
            other = [f"Face{x.index + 1}（{x.surface}）" for x in mine if x.surface != "cylinder"]
            marks.put(c["id"], UNKNOWN)
            rs.findings.append(Finding(UNKNOWN, f"{tag}：直径、半径指到的 {'、'.join(other)} 不是圆柱面，程序比不了模型尺寸，判 unknown"))
        hole = None if c["type"] != "fit" else c["fit"][0].isupper()
        for x in cyl:
            if hole is not None and x.inner is not None and x.inner != hole:
                msg = (f"{tag}：{c['fit']} 是{'孔' if hole else '轴'}的公差带，指到的 Face{x.index + 1} 是"
                       f"{'孔（内圆柱）' if x.inner else '外圆柱'}")
                st = UNKNOWN if c["id"] in pending else FAIL
                msg += f"，已列为待定项 {'、'.join(pending[c['id']])}，定下来以前判 unknown" if st == UNKNOWN else "，请人改"
                marks.put(c["id"], st)
                rs.findings.append(Finding(st, msg))
        vals = [v for x in cyl if (v := _expected(c, x)) is not None]
        lim = _limits(c)
        nominal = c["nominal_mm"]
        for v in vals:
            if abs(v - nominal) <= TOL_MM or (lim and lim[0] - TOL_MM <= v <= lim[1] + TOL_MM):
                st, msg = PASS, f"{tag}：模型 {v:.4f} mm，与标注的 {nominal:g} mm 对得上"
            else:
                st, msg = FAIL, f"{tag}：模型 {v:.4f} mm，标注是 {nominal:g} mm" + (f"（允许 {lim[0]:.4f}–{lim[1]:.4f}）" if lim else "") + "，对不上，请人改"
                if c["id"] in pending:  # 已列为待定项的矛盾：定下来以前判 unknown（ADR 13.0“改正前判 unknown”）
                    st, msg = UNKNOWN, msg.replace("，请人改", f"，已列为待定项 {'、'.join(pending[c['id']])}，定下来以前判 unknown")
            marks.put(c["id"], st)
            rs.findings.append(Finding(st, msg, measured=v, limit=nominal, unit="mm"))
    if not rs.findings:
        rs.reason = "没有能和圆柱面比对的直径、半径"

    rh = CheckResult("partreq_model_fingerprint")
    want = doc["part"].get("step_sha256")
    if want is None:
        rh.findings.append(Finding(WARN, "标注里没写模型指纹（step_sha256）：没法确认标注对的是哪一版模型"))
    elif model_sha256 is None:
        rh.reason = "没有给当前模型的指纹"
    elif model_sha256 == want:
        rh.findings.append(Finding(PASS, "模型指纹与标注时一致"))
    else:
        rh.findings.append(Finding(WARN, f"模型变了（标注时 {want[:12]}…，现在 {model_sha256[:12]}…）：面已按几何条件重新找过，请人复核"))
    return [rf, rs, rh]


def _char_letters(doc: Mapping, c: Mapping) -> list[str]:
    """一条特性用到的全部基准字母（上格和复合公差下格）。"""
    return _sys_letters(doc, c.get("datum_system")) + _sys_letters(doc, c.get("refinement", {}).get("datum_system"))


def _sys_letters(doc: Mapping, sid: str | None) -> list[str]:
    for s in doc.get("datum_systems", []):
        if s["id"] == sid:
            return [x for ref in s["refs"] for x in _ref_letters(ref)]
    return []


def check(doc: Mapping, faces: Sequence[ModelFace] | None = None, model_sha256: str | None = None) -> Report:
    """核对一份已通过 schema 的 part-requirements。给了模型的面（`faces`）再核对指面和尺寸。"""
    chars = doc.get("characteristics", [])
    marks = _Marks(chars)
    hits: dict[str, list[int]] = {}
    results = [_check_ids(doc), _check_refs(doc, marks), _check_values(doc, marks), _check_zone_direction(doc, marks), _check_fits(doc, marks),
               _check_open(doc, marks), _check_external(doc, marks)]
    if faces is not None:
        results += _check_model(doc, faces, model_sha256, marks, hits)
    else:
        for c in chars:
            if c.get("features"):
                marks.put(c["id"], UNKNOWN)
        results.append(CheckResult("partreq_face_match", [Finding(UNKNOWN, "没有给模型，指面和尺寸没核对")]))
    return Report(results, marks.final(), hits)
