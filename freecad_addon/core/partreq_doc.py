"""“加工要求”面板的数据与操作（ADR-0164 第 13.1 节第 1–4 条）：界面无关，不用 FreeCAD、不用 Qt，可单独测试。

人点选面 → 程序把面的几何读出来写成几何条件（`selector_from_face`）→ 人起名、选类型、填数 → 存成
`part-requirements/1`。程序只做两件事：按 schema 查写法，按 `engine.partreq.check` 查对；不替人定任何要求。
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from engine.partreq.check import Report, check
from engine.partreq.faces import ModelFace, selector_from_face
from kb.validation import errors as schema_errors

SCHEMA = "part-requirements.schema.json"

# 按公差紧松给面上色（ADR 13.1 第 2 条）：只是显示分档，不是工程判断；分档界线写在这里，人看得见
TIGHT_BANDS = ((0.01, "≤0.01", (0.85, 0.10, 0.10)), (0.03, "≤0.03", (0.95, 0.45, 0.05)),
               (0.1, "≤0.1", (0.95, 0.80, 0.10)), (float("inf"), ">0.1", (0.30, 0.65, 0.30)))
STATUS_COLORS = {"pass": (0.20, 0.65, 0.30), "warn": (0.95, 0.75, 0.10), "unknown": (0.55, 0.55, 0.60),
                 "fail": (0.85, 0.12, 0.12)}
NO_REQ = (0.78, 0.78, 0.80)


class ReqDoc:
    def __init__(self, data: Mapping | None = None, faces: Sequence[Mapping] | None = None, sha256: str | None = None):
        self.data: dict = copy.deepcopy(dict(data)) if data else {
            "format": "part-requirements/1", "part": {"name": ""}, "units": "mm", "features": [], "characteristics": []}
        self.faces: list[dict] = [dict(f) for f in faces or []]
        self.sha256 = sha256

    # ------------------------------------------------------------ 建立
    @staticmethod
    def new(name: str, faces: Sequence[Mapping], sha256: str, model_source: str = "") -> ReqDoc:
        d = ReqDoc(faces=faces, sha256=sha256)
        d.data["part"] = {"name": name, "step_sha256": sha256, **({"model_source": model_source} if model_source else {})}
        return d

    @staticmethod
    def load(path: str | Path, faces: Sequence[Mapping] | None = None, sha256: str | None = None) -> ReqDoc:
        return ReqDoc(json.loads(Path(path).read_text(encoding="utf-8")), faces, sha256)

    def save(self, path: str | Path) -> list[str]:
        """写文件；写法不对（schema 报错）照样写出，但返回错误，由面板显示。"""
        Path(path).write_text(json.dumps(self.data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return self.schema_errors()

    # ------------------------------------------------------------ 编号
    def _next(self, key: str, prefix: str, field: str = "id") -> str:
        used = {x[field] for x in self.data.get(key, [])}
        i = 1
        while f"{prefix}{i}" in used:
            i += 1
        return f"{prefix}{i}"

    def next_balloon(self) -> int:
        return max((c["balloon"] for c in self.data["characteristics"]), default=0) + 1

    # ------------------------------------------------------------ 加
    def add_feature(self, name: str, kind: str, face_indices: Iterable[int], fid: str | None = None) -> str:
        """点选的面 → 特征。几何条件按读到的几何写；同时记下读到的尺寸（`measured`），以后模型变了好对比。"""
        idx = list(face_indices)
        if not idx:
            raise ValueError("先在模型上点选面")
        mf = [ModelFace.from_dict(self.faces[i]) for i in idx]
        fid = fid or self._next("features", "F")
        if fid in {f["id"] for f in self.data["features"]}:
            raise ValueError(f"特征号 {fid} 已有")
        measured = {}
        cyl = [f for f in mf if f.surface == "cylinder"]
        if cyl and len({round(f.radius_mm, 6) for f in cyl}) == 1:
            measured["diameter_mm"] = round(2 * cyl[0].radius_mm, 6)
        self.data["features"].append({"id": fid, "name": name, "kind": kind, "faces": [selector_from_face(f) for f in mf],
                                      **({"measured": measured} if measured else {})})
        return fid

    def add_datum(self, label: str, features: Sequence[str] = (), external: Mapping | None = None) -> None:
        d: dict = {"label": label}
        if external:
            d["external"] = dict(external)
        elif len(features) == 1:
            d["feature"] = features[0]
        else:
            d["features"] = list(features)
        self.data.setdefault("datums", []).append(d)

    def add_datum_system(self, refs: Sequence[str], sid: str | None = None) -> str:
        sid = sid or "DS-" + "".join(r.replace("(", "").replace(")", "") for r in refs)
        for s in self.data.get("datum_systems", []):
            if s["refs"] == list(refs):
                return s["id"]
        self.data.setdefault("datum_systems", []).append({"id": sid, "refs": list(refs)})
        return sid

    def add_characteristic(self, ctype: str, features: Sequence[str] = (), source: Mapping | None = None, **fields) -> str:
        if not source:
            raise ValueError("每条要求都要写出处（图纸、设计文件、标准或谁定的）")
        cid = fields.pop("id", None) or self._next("characteristics", "C")
        c = {"id": cid, "balloon": fields.pop("balloon", None) or self.next_balloon(), "type": ctype}
        if features:
            c["features"] = list(features)
        c.update(fields)
        c["source"] = dict(source)
        self.data["characteristics"].append(c)
        return cid

    def add_view(self, name: str, show: Sequence[str], camera: Mapping | None = None) -> str:
        vid = self._next("views", "V")
        self.data.setdefault("views", []).append({"id": vid, "name": name, "show": list(show), **({"camera": dict(camera)} if camera else {})})
        return vid

    def add_question(self, text: str, ask: str, characteristics: Sequence[str] = (), sources: Sequence[str] = ()) -> str:
        qid = self._next("open_questions", "Q")
        q = {"id": qid, "text": text, "ask": ask}
        if characteristics:
            q["characteristics"] = list(characteristics)
        if sources:
            q["sources"] = list(sources)
        self.data.setdefault("open_questions", []).append(q)
        return qid

    def remove_characteristic(self, cid: str) -> None:
        self.data["characteristics"] = [c for c in self.data["characteristics"] if c["id"] != cid]
        for v in self.data.get("views", []):
            v["show"] = [x for x in v["show"] if x != cid]

    # ------------------------------------------------------------ 查
    def schema_errors(self) -> list[str]:
        return schema_errors(SCHEMA, self.data)

    def check(self) -> tuple[list[str], Report | None]:
        """先按 schema 查写法；写法对了再查对（给了模型的面就连指面一起查）。写法不对时不做第二步，免得报一堆连带的错。"""
        errs = self.schema_errors()
        if errs:
            return errs, None
        faces = [ModelFace.from_dict(f) for f in self.faces] if self.faces else None
        return [], check(self.data, faces, self.sha256)

    # ------------------------------------------------------------ 显示用
    def characteristic(self, cid: str) -> dict:
        return next(c for c in self.data["characteristics"] if c["id"] == cid)

    def feature_faces(self, report: Report | None) -> dict[str, list[int]]:
        """特征号 → 模型面序号（以核对结果为准）。"""
        return dict(report.faces) if report else {}

    def face_colors(self, report: Report | None, mode: str = "tightness", show: Iterable[str] | None = None) -> dict[int, tuple]:
        """每个面的颜色：按公差紧松（只看尺寸偏差带宽和形位公差值），或按核对结果。没有要求的面不在结果里。"""
        ff = self.feature_faces(report)
        pick = set(show) if show is not None else None
        best: dict[int, tuple[float, tuple]] = {}
        for c in self.data["characteristics"]:
            if pick is not None and c["id"] not in pick:
                continue
            if mode == "status":
                st = report.by_characteristic.get(c["id"], "unknown") if report else "unknown"
                rank, color = ["pass", "warn", "unknown", "fail"].index(st), STATUS_COLORS[st]
                key = -rank
            else:
                t = _tolerance_width(c)
                if t is None:
                    continue
                color = next(col for lim, _, col in TIGHT_BANDS if t <= lim)
                key = t
            for fid in c.get("features", []):
                for i in ff.get(fid, []):
                    if i not in best or key < best[i][0]:
                        best[i] = (key, color)
        return {i: col for i, (_, col) in best.items()}


def _tolerance_width(c: Mapping) -> float | None:
    if c["type"] == "geometric":
        return float(c["tolerance_mm"])
    if c["type"] == "size":
        return float(c["upper_mm"] - c["lower_mm"])
    if c["type"] == "fit":
        from ingest import iso286
        dev = iso286.deviations(c["fit"], c["nominal_mm"])
        return None if dev is None else (dev[0] - dev[1]) / 1000
    return None


SYMBOL_NAMES = {"straightness": "直线度", "flatness": "平面度", "circularity": "圆度", "cylindricity": "圆柱度",
                "profile_line": "线轮廓度", "profile_surface": "面轮廓度", "parallelism": "平行度", "perpendicularity": "垂直度",
                "angularity": "倾斜度", "position": "位置度", "coaxiality": "同轴度", "concentricity": "同心度",
                "symmetry": "对称度", "circular_runout": "圆跳动", "total_runout": "全跳动"}


def _dir_text(v: Sequence[float]) -> str:
    """方向向量的短写：坐标轴方向写 x、−y 等，其余写成向量（ADR-0202）。"""
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    for i, name in enumerate("xyz"):
        if abs(abs(v[i]) / n - 1) < 1e-9:
            return ("−" if v[i] < 0 else "") + name
    return "(" + ", ".join(f"{x:g}" for x in v) + ")"


def describe(c: Mapping, systems: Mapping[str, Sequence[str]] | None = None) -> str:
    """一条要求的一行文字（面板表格用）。"""
    systems = systems or {}
    t = c["type"]
    pre = {"diameter": "Ø", "radius": "R"}.get(c.get("size_kind", ""), "")
    if t == "fit":
        return f"{pre}{c['nominal_mm']:g} {c['fit']}" + (" Ⓔ" if c.get("envelope") else "")
    if t == "size":
        return f"{pre}{c['nominal_mm']:g} {c['upper_mm']:+g}/{c['lower_mm']:+g}" + (" Ⓔ" if c.get("envelope") else "")
    if t == "geometric":
        zone = {"diameter": "Ø", "sphere": "SØ"}.get(c.get("zone", ""), "")
        per = f"/{c['per_length_mm']:g}" if c.get("per_length_mm") else ""
        refs = "|".join(systems.get(c.get("datum_system", ""), []))
        s = f"{SYMBOL_NAMES[c['symbol']]} {zone}{c['tolerance_mm']:g}{per}" + (f" | {refs}" if refs else "")
        if "refinement" in c:
            s += f"；下格 {c['refinement']['tolerance_mm']:g}"
        if "zone_direction" in c:
            s += f"（{_dir_text(c['zone_direction'])} 向宽度带）"
        return s
    if t == "roughness":
        return f"粗糙度 Ra {c['ra_um']:g} µm" if "ra_um" in c else f"粗糙度 Rz {c['rz_um']:g} µm"
    if t == "allowance":
        return f"毛坯余量 RMAG {c['rmag']}" if "rmag" in c else f"毛坯余量 {c['allowance_mm']:g} mm"
    if t == "casting_tolerance":
        return f"铸件公差 DCTG {c['dctg']}" if "dctg" in c else f"铸件公差 {c['tolerance_mm']:g} mm"
    if t == "general_tolerance":
        return f"未注公差 {c['standard']}"
    return c.get("text", "")
