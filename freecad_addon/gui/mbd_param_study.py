"""参数研究窗口（问渠 CAD 0.7.6 第十二节①，对标 Adams Insight 4.1 设计变量与扫描、4.2 试验设计、4.3 优化）。

后台用 analysis/mbd/study.py（mbd-study/1，ADR-0097 补充十九）：每次评估都是一次真实的多体计算。
窗口只做三件事：从当前模型里点选设计变量（生成 JSON 指针）、从上次结果里点选指标的时间序列、显示评估结果表和图。
设置和最后一次结果随文档保存（研究对象的 ParamStudy 属性）。
"""

from __future__ import annotations

import copy
import json
import math
import queue
import threading

import FreeCAD as App
from PySide import QtCore, QtWidgets

from assist.i18n import tr as T

GROUPS = {"bodies": "零件", "forces": "力元", "motions": "驱动", "contacts": "接触", "couplers": "传动", "joints": "运动副",
          "measures": "测量"}
SKIP = {"id", "name", "source"}
KINDS = [("max", "最大"), ("min", "最小"), ("peak_abs", "绝对值最大"), ("rms", "均方根"), ("mean", "平均"), ("final", "末值"),
         ("frequency", "固有频率（线性化）")]
METHODS = [("grid", "扫描（每个变量等分取值）"), ("latin_hypercube", "试验设计（拉丁超立方）"), ("optimize", "优化")]
ALGOS = [("slsqp", "SLSQP（光滑问题，快）"), ("nelder_mead", "Nelder–Mead（不要求光滑）")]
FREQ = "__frequency__"


def candidates(model) -> list[tuple[str, str]]:
    """模型里能当设计变量的数（标签, JSON 指针）：零件质量、力元刚度阻尼预载、驱动转速、接触参数、传动比……；
    位置、方向这类三元组按分量列（如“弹簧 k0 · point_i_mm[2]”）"""
    out = []
    for key, label in GROUPS.items():
        for i, item in enumerate(model.get(key) or []):
            if not isinstance(item, dict):
                continue
            name = item.get("id", str(i))
            _walk(item, f"/{key}/{i}", f"{T(label)} {name}", out, 0)
    return out


def _walk(obj, path, label, out, depth):
    for k, v in obj.items():
        if k in SKIP:
            continue
        p, lab = f"{path}/{k}", f"{label} · {k}"
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            out.append((lab, p))
        elif isinstance(v, list) and v and len(v) <= 6 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
            out.extend((f"{lab}[{j}]", f"{p}/{j}") for j in range(len(v)))
        elif isinstance(v, dict) and depth < 2:
            _walk(v, p, lab, out, depth + 1)


CAD_TYPES = ("App::PropertyLength", "App::PropertyDistance", "App::PropertyAngle")


def cad_candidates(objs) -> list[tuple[str, str]]:
    """装配体里零件的尺寸（长度、距离、角度属性）和位置（Placement.Base 的 x、y、z），ADR-0216：路径 /cad:对象名/属性"""
    out = []
    for o in objs:
        for prop in o.PropertiesList:
            try:
                typ = o.getTypeIdOfProperty(prop)
                if typ not in CAD_TYPES or o.getEditorMode(prop) or "ReadOnly" in o.getPropertyStatus(prop):
                    continue
            except Exception:  # noqa: BLE001, S112 — 读不了的属性跳过
                continue
            out.append((T("CAD 零件 {} · 尺寸 {}").format(o.Label, prop), f"/cad:{o.Name}/{prop}"))
        for ax in "xyz":
            out.append((T("CAD 零件 {} · 位置 {}").format(o.Label, ax), f"/cad:{o.Name}/Placement/Base/{ax}"))
    return out


def cad_get(doc, path):
    name, *rest = path[len("/cad:"):].split("/")
    o = doc.getObject(name)
    if o is None:
        raise ValueError(T("文档里没有对象 {}").format(name))
    if rest[0] == "Placement":
        return float(getattr(o.Placement.Base, rest[2]))
    v = getattr(o, rest[0])
    return float(getattr(v, "Value", v))


def cad_set(doc, path, value):
    name, *rest = path[len("/cad:"):].split("/")
    o = doc.getObject(name)
    if o is None:
        raise ValueError(T("文档里没有对象 {}").format(name))
    if rest[0] == "Placement":
        pl = o.Placement
        b = pl.Base
        setattr(b, rest[2], float(value))
        pl.Base = b
        o.Placement = pl
    else:
        setattr(o, rest[0], float(value))


def series_candidates(data) -> list[tuple[str, str]]:
    """结果里的时间序列（标签, 点号路径）：和时刻数一样长的数列；向量序列给大小和各分量"""
    if not data:
        return []
    n = len(data.get("times_s") or [])
    out = []
    for top in ("bodies", "joints", "motions", "measures", "contacts", "actuators", "requests", "energy"):
        sec = data.get(top)
        if isinstance(sec, dict):
            _series_walk(sec, top, n, out, 0)
    return out


def _series_walk(obj, path, n, out, depth):
    for k, v in obj.items():
        if str(k).startswith("_"):
            continue
        p = f"{path}.{k}"
        if isinstance(v, list) and len(v) == n and n:
            if all(isinstance(x, (int, float)) for x in v[:3]):
                out.append((p, p))
            elif isinstance(v[0], list) and v[0] and all(isinstance(x, (int, float)) for x in v[0]) and len(v[0]) <= 6:
                out.append((p + T("（大小）"), p))
                out.extend((f"{p}.{j}", f"{p}.{j}") for j in range(len(v[0])))
        elif isinstance(v, dict) and depth < 2:
            _series_walk(v, p, n, out, depth + 1)


def build_study(model, spec) -> dict:
    """窗口里的设置 → mbd-study/1"""
    st = {"format": "mbd-study/1", "name": spec.get("name") or "study", "model": copy.deepcopy(model),
          "variables": [], "method": spec["method"], "metrics": []}
    for k, v in enumerate(spec["variables"]):
        item = {"name": v.get("name") or f"x{k + 1}", "path": v["path"], "low": float(v["low"]), "high": float(v["high"])}
        if spec["method"] == "grid":
            item["levels"] = int(v.get("levels", 5))
        if v.get("log"):
            item["log"] = True
        st["variables"].append(item)
    for m in spec["metrics"]:
        item = {"id": m["id"], "kind": m["kind"]}
        if m["kind"] == "frequency":
            item["mode"] = int(m.get("mode", 1))
        else:
            item["series"] = m["series"]
        if m.get("from_time_s"):
            item["from_time_s"] = float(m["from_time_s"])
        st["metrics"].append(item)
    if spec["method"] == "latin_hypercube":
        st["samples"] = int(spec.get("samples", 10))
        st["seed"] = int(spec.get("seed", 0))
    if spec["method"] == "optimize":
        st["optimizer"] = {"algorithm": spec.get("algorithm", "slsqp"), "max_evaluations": int(spec.get("max_evaluations", 60))}
    if spec.get("objective"):
        st["objective"] = {"metric": spec["objective"]["metric"], "sense": spec["objective"].get("sense", "minimize")}
    if spec.get("constraints"):
        st["constraints"] = [{k: c[k] for k in ("metric", "min", "max") if c.get(k) is not None} for c in spec["constraints"]]
    return st


class ParamStudyDialog(QtWidgets.QDialog):
    """参数研究窗口：变量表、指标表、做法、结果"""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.setWindowTitle(T("参数研究（扫描、试验设计、优化）"))
        self.result, self.error, self._thread = None, None, None
        lay = QtWidgets.QVBoxLayout(self)
        self.hint = QtWidgets.QLabel(T("每次评估都是一次真实计算，用面板里现在的模型和分析设置（类型、时长、步数、重力）。"
                                       "设计变量从模型里点选；指标从上次计算结果的曲线里选，所以先在面板里算一次。"))
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)
        lay.addWidget(QtWidgets.QLabel(T("设计变量")))
        self.vars = QtWidgets.QTableWidget(0, 5)
        self.vars.setHorizontalHeaderLabels([T("参数"), T("下限"), T("上限"), T("档数"), T("对数")])
        lay.addWidget(self.vars)
        vb = QtWidgets.QHBoxLayout()
        self.add_var_btn = QtWidgets.QPushButton("加变量")
        self.del_var_btn = QtWidgets.QPushButton("删变量")
        vb.addWidget(self.add_var_btn)
        vb.addWidget(self.del_var_btn)
        lay.addLayout(vb)
        lay.addWidget(QtWidgets.QLabel(T("指标")))
        self.mets = QtWidgets.QTableWidget(0, 4)
        self.mets.setHorizontalHeaderLabels([T("名称"), T("结果曲线"), T("取法"), T("第几阶")])
        lay.addWidget(self.mets)
        mb = QtWidgets.QHBoxLayout()
        self.add_met_btn = QtWidgets.QPushButton("加指标")
        self.del_met_btn = QtWidgets.QPushButton("删指标")
        mb.addWidget(self.add_met_btn)
        mb.addWidget(self.del_met_btn)
        lay.addLayout(mb)
        form = QtWidgets.QFormLayout()
        self.method = QtWidgets.QComboBox()
        for k, lab in METHODS:
            self.method.addItem(T(lab), k)
        self.samples = QtWidgets.QSpinBox()
        self.samples.setRange(2, 300)
        self.samples.setValue(10)
        self.algo = QtWidgets.QComboBox()
        for k, lab in ALGOS:
            self.algo.addItem(T(lab), k)
        self.max_eval = QtWidgets.QSpinBox()
        self.max_eval.setRange(3, 300)
        self.max_eval.setValue(60)
        self.obj_metric = QtWidgets.QComboBox()
        self.obj_sense = QtWidgets.QComboBox()
        self.obj_sense.addItem(T("最小"), "minimize")
        self.obj_sense.addItem(T("最大"), "maximize")
        form.addRow(T("做法"), self.method)
        form.addRow(T("样本数（试验设计）"), self.samples)
        form.addRow(T("优化算法"), self.algo)
        form.addRow(T("最多计算次数（优化）"), self.max_eval)
        orow = QtWidgets.QHBoxLayout()
        orow.addWidget(self.obj_metric, 1)
        orow.addWidget(self.obj_sense)
        form.addRow(T("目标（优化）"), orow)
        lay.addLayout(form)
        lay.addWidget(QtWidgets.QLabel(T("约束（优化；指标在下限、上限之间，空着不限）")))
        self.cons = QtWidgets.QTableWidget(0, 3)
        self.cons.setHorizontalHeaderLabels([T("指标"), T("下限"), T("上限")])
        self.cons.setMaximumHeight(110)
        lay.addWidget(self.cons)
        cb = QtWidgets.QHBoxLayout()
        self.add_con_btn = QtWidgets.QPushButton("加约束")
        self.del_con_btn = QtWidgets.QPushButton("删约束")
        cb.addWidget(self.add_con_btn)
        cb.addWidget(self.del_con_btn)
        lay.addLayout(cb)
        self.run_btn = QtWidgets.QPushButton("开始研究")
        lay.addWidget(self.run_btn)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.table = QtWidgets.QTableWidget(0, 0)
        lay.addWidget(self.table, 1)
        self.figure, self.canvas = None, None
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure

            self.figure = Figure(figsize=(5, 2.6), tight_layout=True)
            self.canvas = FigureCanvasQTAgg(self.figure)
            self.canvas.setMinimumHeight(200)
            lay.addWidget(self.canvas)
        except Exception as exc:  # noqa: BLE001 — 没有 matplotlib 时只有表
            App.Console.PrintLog(f"WenQuest MBD: {exc}\n")
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.add_var_btn.clicked.connect(lambda *_: self.add_variable())
        self.del_var_btn.clicked.connect(lambda *_: self._del_row(self.vars))
        self.add_met_btn.clicked.connect(lambda *_: self.add_metric())
        self.del_met_btn.clicked.connect(lambda *_: (self._del_row(self.mets), self._fill_metric_names()))
        self.add_con_btn.clicked.connect(lambda *_: self.add_constraint())
        self.del_con_btn.clicked.connect(lambda *_: self._del_row(self.cons))
        self.run_btn.clicked.connect(lambda *_: self.start())
        self.method.currentIndexChanged.connect(lambda *_: self._enable())
        self.mets.itemChanged.connect(lambda *_: self._fill_metric_names())
        self._model, self._base, self._cands, self._series = None, None, [], []
        self.refresh()
        self._enable()
        self.resize(760, 860)

    # ---------------------------------------------------------------- 设置
    def refresh(self):
        """读面板里现在的模型（候选变量）和上次结果（候选曲线）"""
        try:
            self._model, self._base, _flex = self.panel._current_model()
        except Exception as exc:  # noqa: BLE001 — 模型建不出来就只能看提示
            self._model, self._base = None, None
            self.status.setText(T("模型建不出来：{}").format(exc))
        self._cands = candidates(self._model) if self._model else []
        if self._model and self.panel.doc is not None and self.panel.model_file is None:
            from freecad_addon.core import mbd_study as ST

            try:
                objs = list(ST.body_objects(self._model, self.panel.doc).values())
                self._cands += cad_candidates(objs)
            except Exception as exc:  # noqa: BLE001 — 列不出 CAD 参数就只用模型里的
                App.Console.PrintLog(f"WenQuest MBD: {exc}\n")
        self._series = series_candidates(self.panel.data)

    def _enable(self):
        m = self.method.currentData()
        self.samples.setEnabled(m == "latin_hypercube")
        for w in (self.algo, self.max_eval, self.obj_metric, self.obj_sense, self.cons, self.add_con_btn, self.del_con_btn):
            w.setEnabled(m == "optimize")

    @staticmethod
    def _del_row(table):
        r = table.currentRow()
        table.removeRow(r if r >= 0 else table.rowCount() - 1)

    def add_variable(self, path=None, low=None, high=None, levels=5, log=False) -> int:
        r = self.vars.rowCount()
        self.vars.insertRow(r)
        cb = QtWidgets.QComboBox()
        for lab, p in self._cands:
            cb.addItem(lab, p)
        if path is not None:
            i = cb.findData(path)
            if i < 0:
                cb.addItem(path, path)
                i = cb.count() - 1
            cb.setCurrentIndex(i)
        self.vars.setCellWidget(r, 0, cb)
        cur = self._value_at(cb.currentData())
        for c, v in ((1, low if low is not None else (0.5 * cur if cur else 0.0)),
                     (2, high if high is not None else (1.5 * cur if cur else 1.0)), (3, levels)):
            self.vars.setItem(r, c, QtWidgets.QTableWidgetItem(f"{v:g}"))
        chk = QtWidgets.QTableWidgetItem("")
        chk.setFlags(chk.flags() | QtCore.Qt.ItemIsUserCheckable)
        chk.setCheckState(QtCore.Qt.Checked if log else QtCore.Qt.Unchecked)
        self.vars.setItem(r, 4, chk)
        return r

    def _value_at(self, path):
        if path and path.startswith("/cad:") and self.panel.doc is not None:
            try:
                return cad_get(self.panel.doc, path)
            except (AttributeError, ValueError, IndexError):
                return None
        if not path or self._model is None:
            return None
        cur = self._model
        try:
            for p in path.strip("/").split("/"):
                cur = cur[int(p)] if isinstance(cur, list) else cur[p]
        except (KeyError, IndexError, ValueError, TypeError):
            return None
        return float(cur) if isinstance(cur, (int, float)) else None

    def add_metric(self, mid=None, series=None, kind="max", mode=1) -> int:
        r = self.mets.rowCount()
        self.mets.blockSignals(True)
        self.mets.insertRow(r)
        self.mets.setItem(r, 0, QtWidgets.QTableWidgetItem(mid or f"m{r + 1}"))
        cb = QtWidgets.QComboBox()
        cb.addItem(T("（线性化的固有频率）"), FREQ)
        for lab, p in self._series:
            cb.addItem(lab, p)
        if series is not None:
            i = cb.findData(series)
            if i < 0:
                cb.addItem(series, series)
                i = cb.count() - 1
            cb.setCurrentIndex(i)
        elif kind != "frequency" and cb.count() > 1:
            cb.setCurrentIndex(1)
        self.mets.setCellWidget(r, 1, cb)
        kc = QtWidgets.QComboBox()
        for k, lab in KINDS:
            kc.addItem(T(lab), k)
        kc.setCurrentIndex(kc.findData(kind))
        self.mets.setCellWidget(r, 2, kc)
        self.mets.setItem(r, 3, QtWidgets.QTableWidgetItem(str(mode)))
        self.mets.blockSignals(False)
        self._fill_metric_names()
        return r

    def add_constraint(self, metric=None, low=None, high=None) -> int:
        r = self.cons.rowCount()
        self.cons.insertRow(r)
        cb = QtWidgets.QComboBox()
        for n in self._metric_ids():
            cb.addItem(n, n)
        if metric:
            cb.setCurrentIndex(max(0, cb.findData(metric)))
        self.cons.setCellWidget(r, 0, cb)
        self.cons.setItem(r, 1, QtWidgets.QTableWidgetItem("" if low is None else f"{low:g}"))
        self.cons.setItem(r, 2, QtWidgets.QTableWidgetItem("" if high is None else f"{high:g}"))
        return r

    def _metric_ids(self):
        return [self.mets.item(r, 0).text().strip() for r in range(self.mets.rowCount()) if self.mets.item(r, 0)]

    def _fill_metric_names(self):
        cur = self.obj_metric.currentData()
        self.obj_metric.blockSignals(True)
        self.obj_metric.clear()
        for n in self._metric_ids():
            self.obj_metric.addItem(n, n)
        if cur:
            self.obj_metric.setCurrentIndex(max(0, self.obj_metric.findData(cur)))
        self.obj_metric.blockSignals(False)

    def spec(self) -> dict:
        """窗口里的设置（存进文档的就是它）；填错了抛 ValueError"""
        def num(table, r, c, what, allow_empty=False):
            it = table.item(r, c)
            txt = it.text().strip() if it else ""
            if not txt and allow_empty:
                return None
            try:
                return float(txt)
            except ValueError as exc:
                raise ValueError(T("第 {} 行的{}要是数字").format(r + 1, T(what))) from exc

        vs = []
        for r in range(self.vars.rowCount()):
            path = self.vars.cellWidget(r, 0).currentData()
            lo, hi = num(self.vars, r, 1, "下限"), num(self.vars, r, 2, "上限")
            if not lo < hi:
                raise ValueError(T("第 {} 个变量：下限要小于上限").format(r + 1))
            lv = int(num(self.vars, r, 3, "档数"))
            vs.append({"name": f"x{r + 1}", "path": path, "low": lo, "high": hi, "levels": max(2, lv),
                       "log": self.vars.item(r, 4).checkState() == QtCore.Qt.Checked})
        ms = []
        for r in range(self.mets.rowCount()):
            mid = self.mets.item(r, 0).text().strip()
            ser = self.mets.cellWidget(r, 1).currentData()
            kind = self.mets.cellWidget(r, 2).currentData()
            if ser == FREQ and kind != "frequency" or kind == "frequency" and ser != FREQ:
                kind, ser = "frequency", FREQ
            m = {"id": mid, "kind": kind, "mode": int(num(self.mets, r, 3, "第几阶") or 1)}
            if kind != "frequency":
                m["series"] = ser
            ms.append(m)
        if not vs:
            raise ValueError(T("至少要一个设计变量"))
        if not ms:
            raise ValueError(T("至少要一个指标"))
        out = {"method": self.method.currentData(), "variables": vs, "metrics": ms, "samples": self.samples.value(),
               "algorithm": self.algo.currentData(), "max_evaluations": self.max_eval.value()}
        if out["method"] == "optimize":
            if not self.obj_metric.currentData():
                raise ValueError(T("优化要选一个目标指标"))
            out["objective"] = {"metric": self.obj_metric.currentData(), "sense": self.obj_sense.currentData()}
            cons = []
            for r in range(self.cons.rowCount()):
                c = {"metric": self.cons.cellWidget(r, 0).currentData(), "min": num(self.cons, r, 1, "下限", True),
                     "max": num(self.cons, r, 2, "上限", True)}
                if c["min"] is None and c["max"] is None:
                    continue
                cons.append(c)
            out["constraints"] = cons
        return out

    def set_spec(self, spec) -> None:
        """文档里存的设置 → 窗口"""
        for t in (self.vars, self.mets, self.cons):
            t.setRowCount(0)
        for v in spec.get("variables", []):
            self.add_variable(v["path"], v["low"], v["high"], v.get("levels", 5), v.get("log", False))
        for m in spec.get("metrics", []):
            self.add_metric(m["id"], m.get("series") if m["kind"] != "frequency" else FREQ, m["kind"], m.get("mode", 1))
        self.method.setCurrentIndex(max(0, self.method.findData(spec.get("method", "grid"))))
        self.samples.setValue(int(spec.get("samples", 10)))
        self.algo.setCurrentIndex(max(0, self.algo.findData(spec.get("algorithm", "slsqp"))))
        self.max_eval.setValue(int(spec.get("max_evaluations", 60)))
        if spec.get("objective"):
            self._fill_metric_names()
            self.obj_metric.setCurrentIndex(max(0, self.obj_metric.findData(spec["objective"]["metric"])))
            self.obj_sense.setCurrentIndex(max(0, self.obj_sense.findData(spec["objective"].get("sense", "minimize"))))
        for c in spec.get("constraints", []):
            self.add_constraint(c["metric"], c.get("min"), c.get("max"))
        self._enable()

    # ---------------------------------------------------------------- 计算
    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return False
        self.refresh()
        if self._model is None:
            return False
        try:
            spec = self.spec()
            study = build_study(self._model, spec)
            from analysis.mbd import study as SD

            SD.check(study)
        except Exception as exc:  # noqa: BLE001 — 设置不对，写在状态栏
            self.status.setText(str(exc))
            return False
        self.panel.save_param_study(spec, None)
        self.result, self.error = None, None
        self.run_btn.setEnabled(False)
        self.status.setText(T("研究中：每次评估都是一次完整计算，请稍候…"))

        def work():
            from analysis.mbd import study as SD

            try:
                self.result = SD.run(study, self._base, self._prepare if self._cad_vars else None)
            except Exception as exc:  # noqa: BLE001 — 研究出错，回界面显示
                self.error = str(exc)

        self._spec = spec
        self._cad_vars = [(v["name"], v["path"]) for v in study["variables"] if v["path"].startswith("/cad:")]
        self._cad_orig = {p: cad_get(self.panel.doc, p) for _n, p in self._cad_vars}
        self._requests = queue.Queue()
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        self.timer.start(50 if self._cad_vars else 200)
        return True

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _prepare(self, x):
        """算线程里调：请界面线程改 CAD、重建模型（FreeCAD 文档只能在界面线程改），等它做完"""
        box = {"x": x, "done": threading.Event()}
        self._requests.put(box)
        box["done"].wait()
        if "error" in box:
            raise ValueError(box["error"])
        return box["model"]

    def _serve(self):
        """界面线程：处理算线程的改 CAD 请求"""
        while True:
            try:
                box = self._requests.get_nowait()
            except queue.Empty:
                return
            try:
                for name, path in self._cad_vars:
                    cad_set(self.panel.doc, path, box["x"][name])
                self.panel.doc.recompute()
                box["model"] = self.panel._current_model()[0]
            except Exception as exc:  # noqa: BLE001 — 改不了就记为这次失败
                box["error"] = str(exc)
            box["done"].set()

    def _restore_cad(self):
        if not getattr(self, "_cad_orig", None):
            return
        for path, v in self._cad_orig.items():
            cad_set(self.panel.doc, path, v)
        self.panel.doc.recompute()
        self._cad_orig = {}
        self.panel.refresh_model()

    def _poll(self):
        if getattr(self, "_requests", None) is not None:
            self._serve()
        if self.busy:
            return
        self.timer.stop()
        self._restore_cad()
        self.run_btn.setEnabled(True)
        if self.error:
            self.status.setText(T("研究没做成：{}").format(self.error))
            return
        self.show_result(self.result)
        self.panel.save_param_study(self._spec, self.result)

    def show_result(self, res) -> None:
        if not res:
            return
        evs = res["evaluations"]
        vnames = list(evs[0]["variables"]) if evs else []
        mids = [m["id"] for m in (self._spec if hasattr(self, "_spec") else self.spec())["metrics"]]
        labels = {f"x{k + 1}": self.vars.cellWidget(k, 0).currentText() for k in range(self.vars.rowCount())}
        heads = ["#"] + [labels.get(n, n) for n in vnames] + mids + [T("可行")]
        self.table.setColumnCount(len(heads))
        self.table.setRowCount(len(evs))
        self.table.setHorizontalHeaderLabels(heads)
        best = res["best"][0] if res.get("best") else None
        for r, e in enumerate(evs):
            row = [str(r + 1)] + [f"{e['variables'][n]:.6g}" for n in vnames]
            row += [(f"{e['metrics'][m]:.6g}" if e["metrics"] else T("失败")) for m in mids]
            row += [T("是") if e["feasible"] else (T("否") if e["metrics"] else e.get("error") or "")]
            for c, txt in enumerate(row):
                it = QtWidgets.QTableWidgetItem(txt)
                if e is best:
                    it.setBackground(QtCore.Qt.yellow)
                self.table.setItem(r, c, it)
        msg = T("做了 {} 次计算，用时 {:.1f} s").format(len(evs), res["elapsed_s"])
        if res.get("n_failed"):
            msg += T("；{} 次失败").format(res["n_failed"])
        if best:
            msg += T("；最好的一次（黄色）：") + "，".join(f"{labels.get(n, n)} = {best['variables'][n]:.6g}" for n in vnames)
        for n in res.get("notes") or []:
            msg += "\n" + T(n) if isinstance(n, str) else ""
        self.status.setText(msg)
        self._plot(res, vnames, mids, labels)

    def _plot(self, res, vnames, mids, labels):
        if self.figure is None or not vnames or not mids:
            return
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        evs = [e for e in res["evaluations"] if e["metrics"]]
        if res["method"] == "optimize":
            ax.plot(range(1, len(evs) + 1), [e["metrics"][mids[0]] for e in evs], "o-", ms=3)
            ax.set_xlabel(T("第几次计算"))
        else:
            xs = [e["variables"][vnames[0]] for e in evs]
            for m in mids:
                pts = sorted(zip(xs, [e["metrics"][m] for e in evs]))
                ax.plot([p[0] for p in pts], [p[1] for p in pts], "o-", ms=3, label=m)
            ax.set_xlabel(labels.get(vnames[0], vnames[0]))
            if len(mids) > 1:
                ax.legend(fontsize=7)
        ax.set_ylabel(mids[0])
        ax.grid(True, alpha=0.3)
        self.canvas.draw_idle()


def dumps(spec, result) -> str:
    """存进文档：设置 + 最后一次结果（只留变量、指标、可行与否）"""
    keep = None
    if result:
        keep = {"method": result["method"], "elapsed_s": result["elapsed_s"], "n_failed": result.get("n_failed", 0),
                "notes": result.get("notes") or [],
                "evaluations": [{"variables": e["variables"], "metrics": e["metrics"], "feasible": e["feasible"],
                                 "error": e.get("error")} for e in result["evaluations"]]}
        ev = keep["evaluations"]
        keep["best"] = [ev[result["evaluations"].index(b)] for b in result.get("best") or []]
    return json.dumps({"spec": spec, "result": keep}, ensure_ascii=False, default=lambda o: None if isinstance(o, float)
                      and not math.isfinite(o) else o)
