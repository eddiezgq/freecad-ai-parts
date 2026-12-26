"""改尺寸后重建零件（细则-F17 决定 1–4，ADR-0338）。在无界面 FreeCAD 进程里运行（worker 的 rebuild_* 方法），只在副本上改。

FreeCAD 有两个会让结果悄悄出错的地方，这里都查：
- 上游特征重算失败时，下游特征可能仍显示正常，形状却是旧的 → 依赖链上每个特征都要重算成功；
- 改动移动了圆角所在的角点时，圆角引用的边会丢 → 按“这条边夹在哪两个面之间”找回，唯一才用。
"""

from __future__ import annotations

import math
import shutil
from collections import Counter
from pathlib import Path

LENGTH = ("App::PropertyLength", "App::PropertyDistance", "App::PropertyQuantityConstraint")
ANGLE = ("App::PropertyAngle",)
DATUM = {"Distance": "mm", "DistanceX": "mm", "DistanceY": "mm", "Radius": "mm", "Diameter": "mm", "Angle": "deg"}
SKIP_PROPS = {"Offset", "TaperAngle2", "Length2", "Refine", "AddSubShape"}
DRESSUP = ("PartDesign::Fillet", "PartDesign::Chamfer")
VOLUME_TOL = 1e-9


class RebuildError(ValueError):
    """文件或对象本身用不了（不是某个方案做不出来）"""


def _chain(obj) -> list:
    """obj 依赖的全部对象，上游在前，含自己；基准面、原点不算"""
    out, seen = [], set()

    def walk(o):
        if o.Name in seen:
            return
        seen.add(o.Name)
        for p in o.OutList:
            walk(p)
        if not o.TypeId.startswith("App::Origin") and o.TypeId not in ("App::Line", "App::Plane", "App::Point"):
            out.append(o)

    walk(obj)
    return out


def _driven(o) -> set[str]:
    """由表达式算出来的属性：改了也会被算回去，不列"""
    return {p.lstrip(".") for p, _ in getattr(o, "ExpressionEngine", None) or []}


def _cells(sheet) -> list[tuple[str, float, str]]:
    out = []
    for cell in sheet.getNonEmptyCells() if hasattr(sheet, "getNonEmptyCells") else sheet.getUsedCells():
        name = sheet.getAlias(cell)
        if not name or str(sheet.getContents(cell)).startswith("="):
            continue
        v = sheet.get(cell)
        if isinstance(v, (bool, str)):
            continue
        unit = str(getattr(getattr(v, "Unit", None), "Type", "") or "")
        if unit in ("", "Length", "Angle"):
            out.append((name, float(getattr(v, "Value", v)), {"": "1", "Length": "mm", "Angle": "deg"}[unit]))
    return out


def dimensions(obj) -> list[dict]:
    """能改的尺寸：[{cad, label, value, unit}]。草图里没起名的尺寸不列"""
    out = []
    for o in _chain(obj):
        drv = _driven(o)
        if o.TypeId == "Spreadsheet::Sheet":
            out += [{"cad": f"{o.Name}.{n}", "label": f"{o.Label} · {n}", "value": v, "unit": u} for n, v, u in _cells(o)]
            continue
        if o.TypeId.startswith("Sketcher::"):
            for c in o.Constraints:
                if c.Name and c.Type in DATUM and c.Driving and c.IsActive and f"Constraints.{c.Name}" not in drv:
                    v = math.degrees(c.Value) if c.Type == "Angle" else c.Value
                    out.append({"cad": f"{o.Name}.Constraints.{c.Name}", "label": f"{o.Label} · {c.Name}", "value": v,
                                "unit": DATUM[c.Type]})
            continue
        for p in o.PropertiesList:
            t = o.getTypeIdOfProperty(p)
            unit = "mm" if t in LENGTH else "deg" if t in ANGLE else \
                "1" if p == "Occurrences" and t.startswith("App::PropertyInteger") else None
            if unit is None or p in drv or p in SKIP_PROPS or o.getEditorMode(p) or "ReadOnly" in o.getPropertyStatus(p):
                continue
            v = getattr(o, p)
            out.append({"cad": f"{o.Name}.{p}", "label": f"{o.Label} · {p}", "value": float(getattr(v, "Value", v)), "unit": unit})
    return out


def _face_name(shape, i: int) -> str:
    return shape.getElementMappedName(f"Face{i}")


def _between(shape, edge) -> tuple:
    """边两侧的面的名字（面的名字在改尺寸后是稳的，边的不一定）"""
    return tuple(sorted(_face_name(shape, i) for i, f in enumerate(shape.Faces, 1) if any(edge.isSame(e) for e in f.Edges)))


def _sub(shape, sub: str):
    try:
        return shape.getElement(sub)
    except Exception:  # noqa: BLE001 — 引用的边 / 面已经不在了（FreeCAD 抛的类型不固定）
        return None


def _refs(feat) -> Counter | None:
    """圆角 / 倒角引用了哪些边、面（用稳的名字表示）；有认不出的返回 None"""
    base, subs = feat.Base
    out = Counter()
    for s in subs:
        s = s.split(".")[-1]
        g = _sub(base.Shape, s)
        if s.startswith("?") or g is None or g.isNull():
            return None
        out[("Face", _face_name(base.Shape, int(s[4:]))) if s.startswith("Face") else ("Edge", _between(base.Shape, g))] += 1
    return out


def _find(feat, want: Counter) -> list[str] | None:
    """在现在的形状上找回这些边 / 面；数目对不上（没有，或分不清）返回 None"""
    sh = feat.Base[0].Shape
    have: dict = {}
    for i, e in enumerate(sh.Edges, 1):
        have.setdefault(("Edge", _between(sh, e)), []).append(f"Edge{i}")
    for i in range(1, len(sh.Faces) + 1):
        have.setdefault(("Face", _face_name(sh, i)), []).append(f"Face{i}")
    out = []
    for k, n in want.items():
        if len(have.get(k, [])) != n:
            return None
        out += have[k]
    return out


class Session:
    """一个零件的重建：打开副本，记下原始状态，逐个方案重建"""

    def __init__(self, document: str, obj_name: str, work_dir: str):
        import FreeCAD as App

        src = Path(document)
        if not src.is_file():
            raise RebuildError(f"找不到 FreeCAD 文件：{document}")
        self.work = Path(work_dir)
        self.work.mkdir(parents=True, exist_ok=True)
        copy = self.work / "rebuild_copy.FCStd"
        shutil.copyfile(src, copy)
        self.doc = App.openDocument(str(copy), True)
        self.obj = self.doc.getObject(obj_name)
        if self.obj is None:
            self.close()
            raise RebuildError(f"文件里没有对象 {obj_name}")
        self.dims = {d["cad"]: d for d in dimensions(self.obj)}
        self.doc.recompute()
        bad = self._bad()
        if bad:
            self.close()
            raise RebuildError(f"原始模型本身就重算不成功，先在 FreeCAD 里修好：{bad}")
        self.wants = {f.Name: _refs(f) for f in _chain(self.obj) if f.TypeId in DRESSUP}
        sh = self._shape()
        self.volume, self.n_solids = sh.Volume, len(sh.Solids)
        self.names = [(_face_name(sh, i), f.CenterOfMass) for i, f in enumerate(sh.Faces, 1)]
        if self.n_solids != 1 or self.volume <= 0:
            self.close()
            raise RebuildError(f"被分析的对象要正好是一个实体，现在有 {self.n_solids} 个")

    def _shape(self):
        import Part

        return Part.getShape(self.obj)

    def close(self) -> None:
        import FreeCAD as App

        App.closeDocument(self.doc.Name)

    def _bad(self) -> str:
        """依赖链上第一个没重算成功的特征；都好则空串"""
        for o in _chain(self.obj):
            if "Invalid" in o.State or "Error" in o.State or "Touched" in o.State:
                return f"{o.Label}：{o.getStatusString()}"
        return ""

    def _set(self, cad: str, value: float) -> None:
        import FreeCAD as App

        d = self.dims.get(cad)
        if d is None:
            raise RebuildError(f"没有可以改的尺寸 {cad}（没起名、只读，或由表达式算出来的不能改）")
        name, *rest = cad.split(".")
        o = self.doc.getObject(name)
        q = App.Units.Quantity(f"{value!r} {d['unit']}" if d["unit"] != "1" else repr(value))
        if o.TypeId == "Spreadsheet::Sheet":
            o.set(o.getCellFromAlias(rest[0]), f"{value!r} {d['unit']}" if d["unit"] != "1" else repr(value))
        elif rest[0] == "Constraints":
            o.setDatum(rest[1], q)
        else:
            setattr(o, rest[0], round(value) if d["unit"] == "1" else q)

    def _fix_refs(self) -> tuple[list[str], str]:
        """重算；圆角、倒角引用的边变了就找回。返回（找回过的特征, 失败原因）"""
        fixed = []
        self.doc.recompute()
        for f in _chain(self.obj):                                 # 上游在前：先修上游，下游的形状才对
            want = self.wants.get(f.Name)
            if want is None or _refs(f) == want:
                continue
            subs = _find(f, want)
            if subs is None:
                return fixed, f"{f.Label}：引用的边在新形状上找不到，或者分不清是哪一条"
            f.Base = (f.Base[0], subs)
            fixed.append(f.Label)
            self.doc.recompute()
        return fixed, ""

    def rebuild(self, values: dict[str, float], step_path: str) -> dict:
        """按尺寸（FreeCAD 路径 → 值）重建并导出 STEP；没写的取原值。做不出来返回 {ok: False, reason}"""
        want = {**{k: d["value"] for k, d in self.dims.items()}, **values}
        try:
            for k, v in want.items():
                if k in values or k in self._last:
                    self._set(k, v)
        except RebuildError:
            raise
        except Exception as e:  # noqa: BLE001 — 草图求解失败等，FreeCAD 抛的类型不固定
            self._last = set(self.dims)                            # 可能只改了一半：下个方案把所有尺寸重设一遍
            return {"ok": False, "reason": f"尺寸改不成这个值：{e}"}
        self._last = set(values)
        fixed, why = self._fix_refs()
        why = why or self._bad()
        now = {d["cad"]: d["value"] for d in dimensions(self.obj)}
        off = [k for k, v in want.items() if abs(now.get(k, math.inf) - v) > 1e-6 * max(1.0, abs(v))]
        if not why and off:
            why = f"尺寸没有改成要的值：{'、'.join(off)}"
        sh = self._shape()
        if not why and (not sh.isValid() or len(sh.Solids) != 1 or sh.Volume <= 0):
            why = f"重建后不是一个有效的实体（{len(sh.Solids)} 个实体）"
        if why:
            return {"ok": False, "reason": why, "repaired": fixed}
        sh.exportStep(step_path)
        now_names: dict = {}
        for i, f in enumerate(sh.Faces, 1):
            now_names.setdefault(_face_name(sh, i), []).append(f.CenterOfMass)
        return {"ok": True, "step": step_path, "volume_mm3": sh.Volume, "repaired": fixed, "n_faces": len(sh.Faces),
                "faces_changed": len(sh.Faces) != len(self.names),
                "named_faces": [{"base_mm": list(c), "now_mm": list(now_names[n][0]) if n and len(now_names.get(n, [])) == 1 else None}
                                for n, c in self.names]}

    _last: set = frozenset()

    def check_base(self) -> str:
        """换回原始尺寸，体积要和一开始一样；不一样返回原因"""
        r = self.rebuild({}, str(self.work / "base_check.step"))
        if not r["ok"]:
            return f"换回原始尺寸后重建失败：{r['reason']}"
        d = abs(r["volume_mm3"] / self.volume - 1)
        return "" if d <= VOLUME_TOL else f"换回原始尺寸后体积变了 {d:.2e}：这个模型来回改不可靠"


_SESSIONS: dict[str, Session] = {}


def handle(method: str, p: dict) -> dict:
    """worker 入口：rebuild_open / rebuild_point / rebuild_check / rebuild_close"""
    if method == "rebuild_open":
        old = _SESSIONS.pop("s", None)
        if old:
            old.close()
        s = _SESSIONS["s"] = Session(p["document"], p["object"], p["work_dir"])
        return {"dimensions": list(s.dims.values()), "volume_mm3": s.volume}
    s = _SESSIONS.get("s")
    if s is None:
        raise RebuildError("还没有打开模型")
    if method == "rebuild_point":
        return s.rebuild({k: float(v) for k, v in p["values"].items()}, p["step_path"])
    if method == "rebuild_check":
        return {"reason": s.check_base()}
    if method == "rebuild_close":
        _SESSIONS.pop("s").close()
        return {}
    raise RebuildError(f"未知方法 {method}")
