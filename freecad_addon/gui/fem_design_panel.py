"""“设计方案”任务面板（细则-F17 PR ④）：勾选要改的尺寸、载荷，列方案逐个算，或填目标与限制自动找；对比表边算边出。

逻辑在 `freecad_addon/fc/fem_design.py`；这里只管控件、后台线程与进度。
"""

from __future__ import annotations

import json
import os
import queue
import threading

import FreeCAD
import FreeCADGui
from PySide import QtCore, QtWidgets

from assist.i18n import tr as T
from freecad_addon.fc import fem_design as G
from freecad_addon.fc import fem_flow as F
from freecad_addon.gui.fem_setup_panel import _combo, _editable_flag, _label, _table, _text

_LAST = None          # 最近打开的面板（验收宏用）
ASK_OVER_S = 300      # 估计超过这么久先问（细则决定 10）


class DesignPanel:
    def __init__(self, analysis):
        self.an = analysis
        self.study, _wd = F.prepare_run(analysis)
        self.items = G.quantities(analysis, self.study)
        self.names = G.var_names(self.items)
        self.design, self.result, self.running = None, None, False
        self.source, self.drafted = None, None               # 起草用的原话、起草结果
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("设计方案（改尺寸比较）"))
        lay = QtWidgets.QVBoxLayout(self.form)
        self.say = QtWidgets.QPlainTextEdit()
        self.say.setPlaceholderText(T("可以先用一句话说要求，AI 替你填下面的表。例：底板厚和竖板厚在 4 到 12 mm 之间改，变形不超过 1 mm，找最轻的"))
        self.say.setMaximumHeight(58)
        lay.addWidget(self.say)
        self.ai = QtWidgets.QPushButton(T("起草（AI 填表，程序核对，你确认）"))
        self.ai.setObjectName("fapDesignDraft")
        self.ai.clicked.connect(lambda: self._guard(self.draft))
        lay.addWidget(self.ai)
        self.ai_info = QtWidgets.QLabel("")
        self.ai_info.setWordWrap(True)
        self.ai_info.setVisible(False)
        lay.addWidget(self.ai_info)
        lay.addWidget(_label("① 勾选要改的量，填范围。尺寸在模型的副本上改，原文件不动；草图里没起名的尺寸不列"))
        self.vars = _table(["改", "名称", "说明", "现值", "下限", "上限", "步长（可空）"])
        for n, q in zip(self.names, self.items, strict=True):
            r = self.vars.rowCount()
            self.vars.insertRow(r)
            box = QtWidgets.QTableWidgetItem()
            box.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
            box.setCheckState(QtCore.Qt.Unchecked)
            self.vars.setItem(r, 0, box)
            lo, hi = sorted((0.7 * q["value"], 1.3 * q["value"]))
            unit = "" if q["unit"] == "1" else f" {q['unit']}"
            for c, t in enumerate((n, q["label"], f"{q['value']:.5g}{unit}", f"{lo:.4g}", f"{hi:.4g}", ""), 1):
                it = QtWidgets.QTableWidgetItem(t)
                if c <= 3:
                    it.setFlags(it.flags() & ~_editable_flag())
                self.vars.setItem(r, c, it)
        self.vars.setMaximumHeight(230)
        self.vars.resizeColumnsToContents()
        lay.addWidget(self.vars)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel(T("比较材料")))
        self.mats = QtWidgets.QLineEdit()
        self.mats.setPlaceholderText(T("可空；材料编号用逗号隔开，如 6061-T6, 7075-T6"))
        row.addWidget(self.mats)
        lay.addLayout(row)

        lay.addWidget(_label("② 怎么找"))
        self.method = _combo([("table", T("我列方案，逐个算")), ("search", T("给目标和限制，自动找"))], "table")
        self.method.currentIndexChanged.connect(lambda _i: self._mode())
        lay.addWidget(self.method)
        self.box_table = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(self.box_table)
        v.setContentsMargins(0, 0, 0, 0)
        self.points = QtWidgets.QPlainTextEdit()
        self.points.setPlaceholderText(T("一行一个方案，例如：\n加厚：a=10，b=8\na=12"))
        self.points.setMaximumHeight(110)
        v.addWidget(self.points)
        row = QtWidgets.QHBoxLayout()
        self.even_n = QtWidgets.QSpinBox()
        self.even_n.setRange(2, 50)
        self.even_n.setValue(5)
        row.addWidget(self.even_n)
        b = QtWidgets.QPushButton(T("只勾了一个量：按范围均分成这么多个方案"))
        b.clicked.connect(lambda: self._guard(self._even))
        row.addWidget(b)
        v.addLayout(row)
        lay.addWidget(self.box_table)
        self.box_search = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(self.box_search)
        f.setContentsMargins(0, 0, 0, 0)
        self.goal = _combo([(k, T(x[0])) for k, x in G.GOALS.items()], "mass")
        f.addRow(T("目标"), self.goal)
        self.max_solves = QtWidgets.QLineEdit()
        self.max_solves.setPlaceholderText(T("空 = 要改的量 × 10，至少 14"))
        f.addRow(T("最多真算几个"), self.max_solves)
        lay.addWidget(self.box_search)
        lay.addWidget(_label("③ 限制（列方案时可以不填；填了就标出哪些满足）"))
        box = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(box)
        f.setContentsMargins(0, 0, 0, 0)
        self.limits = {}
        for k, x in G.LIMITS.items():
            self.limits[k] = QtWidgets.QLineEdit()
            f.addRow(T(x[0]), self.limits[k])
        lay.addWidget(box)

        row = QtWidgets.QHBoxLayout()
        self.go = QtWidgets.QPushButton(T("开始算"))
        self.go.setObjectName("fapDesignRun")
        self.go.clicked.connect(lambda: self._guard(self.start))
        row.addWidget(self.go)
        self.stop = QtWidgets.QPushButton(T("停止"))
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.cancel)
        row.addWidget(self.stop)
        self.curves = QtWidgets.QPushButton(T("看曲线"))
        self.curves.setEnabled(False)
        self.curves.clicked.connect(lambda: self._guard(self.show_curves))
        row.addWidget(self.curves)
        lay.addLayout(row)
        self.state = _label("算过的方案会存着：中途停了，再点“开始算”就接着算")
        lay.addWidget(self.state)
        self.table = _table([""])
        self.table.setMaximumHeight(320)
        self.table.setMinimumHeight(200)
        lay.addWidget(self.table)
        self.text = QtWidgets.QLabel("")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        lay.addWidget(self.text)
        lay.addStretch(1)
        self.q: queue.Queue = queue.Queue()
        self.timer = QtCore.QTimer(self.form)
        self.timer.timeout.connect(self._poll)
        self._mode()
        self._load()

    # ---- 填写
    def _guard(self, fn) -> None:
        try:
            fn()
        except (G.DesignError, F.FlowError) as e:
            self._error(str(e))

    def _error(self, text: str) -> None:
        self.state.setText(T(text))
        self.state.setStyleSheet("color: #b3261e")

    def _say(self, text: str) -> None:
        self.state.setText(text)
        self.state.setStyleSheet("")

    def _mode(self) -> None:
        search = self.method.currentData() == "search"
        self.box_search.setVisible(search)
        self.box_table.setVisible(not search)

    def _number(self, text: str, what: str) -> float:
        try:
            return float(text)
        except ValueError:
            raise G.DesignError(f"{what}不是数：{text or '（空）'}") from None

    def picked(self) -> list[dict]:
        out = []
        for r, (n, q) in enumerate(zip(self.names, self.items, strict=True)):
            if self.vars.item(r, 0).checkState() != QtCore.Qt.Checked:
                continue
            x = {**q, "name": n, "low": self._number(_text(self.vars, r, 4), f"{n} 的下限"),
                 "high": self._number(_text(self.vars, r, 5), f"{n} 的上限")}
            if _text(self.vars, r, 6):
                x["step"] = self._number(_text(self.vars, r, 6), f"{n} 的步长")
            out.append(x)
        return out

    def config(self) -> dict:
        mats = [m.strip() for m in self.mats.text().replace("，", ",").replace("、", ",").split(",") if m.strip()]
        cfg = {"variables": self.picked(), "materials": mats, "method": self.method.currentData(), "source": self.source}
        cfg["limits"] = {k: self._number(w.text(), T(G.LIMITS[k][0])) for k, w in self.limits.items() if w.text().strip()}
        if cfg["method"] == "table":
            return {**cfg, "points": self.points.toPlainText()}
        cfg["goal"] = self.goal.currentData()
        if self.max_solves.text().strip():
            cfg["max_solves"] = self._number(self.max_solves.text(), T("最多真算几个"))
        return cfg

    def _even(self) -> None:
        vs = self.picked()
        if len(vs) != 1:
            raise G.DesignError("要正好勾一个量才能均分")
        self.points.setPlainText(G.even_points(vs[0]["name"], vs[0]["low"], vs[0]["high"], self.even_n.value()))

    # ---- 一句话起草
    def draft(self) -> None:
        from freecad_addon.gui.fem_commands import _in_background

        text = self.say.toPlainText()
        if not text.strip():
            raise G.DesignError("先写一句话：想改什么、有什么要求")
        F._pro(feature="AI 一句话起草")
        try:
            client = F.llm_client()
        except Exception as e:
            raise G.DesignError(f"没有起草：{e}") from e
        self.ai.setEnabled(False)
        self.ai_info.setVisible(True)
        self.ai_info.setText(T("正在请 AI 起草、程序核对……"))

        def done(r):
            self.ai.setEnabled(True)
            if isinstance(r, Exception):
                self.ai_info.setText(T(f"没有起草：{r}"))
                return
            self.fill(r["config"])
            self.source = text.strip()
            head = [T("【AI 回复来自录制回放（FAP_LLM_REPLAY），不是这次真实调用】")] if os.environ.get("FAP_LLM_REPLAY") else []
            self.ai_info.setText("\n".join(head + G.draft_lines(r)))
            self.drafted = r

        _in_background(lambda: G.draft(text, self.items, self.names, self.study, client), done)

    def fill(self, c: dict) -> None:
        """把起草的结果填进各栏（先清掉原来勾的、填的）；人还可以改"""
        got = {v["name"]: v for v in c["variables"]}
        for r, n in enumerate(self.names):
            v = got.get(n)
            self.vars.item(r, 0).setCheckState(QtCore.Qt.Checked if v else QtCore.Qt.Unchecked)
            if v:
                self.vars.item(r, 4).setText(f"{v['low']:.6g}")
                self.vars.item(r, 5).setText(f"{v['high']:.6g}")
                self.vars.item(r, 6).setText(f"{v['step']:.6g}" if v.get("step") else "")
        self.mats.setText(", ".join(c["materials"]))
        self.method.setCurrentIndex(self.method.findData(c["method"]))
        self.points.setPlainText(G.points_text(c["points"]) if c.get("points") else
                                 "\n".join(f"material={m}" for m in c["materials"]) if c["method"] == "table" else "")
        if c.get("goal"):
            self.goal.setCurrentIndex(self.goal.findData(c["goal"]))
        for k, w in self.limits.items():
            w.setText(f"{c['limits'][k]:.6g}" if k in c["limits"] else "")

    # ---- 计算
    def start(self) -> None:
        from analysis.fea import solve
        from freecad_addon.fc.client import running_freecad_command

        if self.running:
            return
        self.design = d = G.build(self.an, self.config())
        home = FreeCAD.getHomePath()
        wd = G.work_dir(self.an)
        self._head()
        self.text.setText("")
        solve.CANCEL.clear()
        self.answered, self.answer = threading.Event(), False
        self.running, self.n_done = True, 0
        self.go.setEnabled(False)
        self.stop.setEnabled(True)
        self.curves.setEnabled(False)
        self._say(T("正在打开模型的副本……") if d.get("geometry") else T("正在算……"))

        def on_point(p):
            self.q.put(("point", {k: v for k, v in p.items() if k not in ("study", "result")}))
            if solve.CANCEL.is_set():
                raise solve.Cancelled("已停止")

        def on_estimate(sec) -> bool:                                # 计算线程里：交给界面线程问
            if sec <= ASK_OVER_S:
                return True
            self.q.put(("ask", sec))
            while not self.answered.wait(0.2):
                if solve.CANCEL.is_set():
                    return False
            return self.answer

        def work():
            try:
                self.q.put(("done", G.compute(d, wd, lambda: running_freecad_command(home), on_point, on_estimate)))
            except Exception as e:  # noqa: BLE001 — 交给界面显示
                self.q.put(("error", e))

        threading.Thread(target=work, name="fap-design", daemon=True).start()
        self.timer.start(200)

    def cancel(self) -> None:
        from analysis.fea import solve

        solve.CANCEL.set()
        self.stop.setEnabled(False)
        self._say(T("正在停止……"))

    def _poll(self) -> None:
        while not self.q.empty():
            kind, x = self.q.get()
            if kind == "point":
                self.n_done += 1
                self._row(x)
                self._say(T(f"已算 {self.n_done} 个方案"))
            elif kind == "ask":
                r = QtWidgets.QMessageBox.question(self.form, T("算前估计"), T(f"按第一个方案的用时，最多还要约 {x / 60:.0f} 分钟。算吗？"))
                self.answer = r == QtWidgets.QMessageBox.Yes
                self.answered.set()
            else:
                self._end(kind, x)

    def _end(self, kind: str, x) -> None:
        from analysis.fea import solve
        from analysis.fea.design import Stopped

        self.timer.stop()
        self.running = False
        self.go.setEnabled(True)
        self.stop.setEnabled(False)
        solve.CANCEL.clear()
        if kind == "done":
            self.result = x
            self._say(T(f"算完了，共 {len(x['points'])} 个"))
            self.text.setText("\n".join([G.summary(self.design, x)] + ([T("哪个量最管用：")] if G.effect_lines(x, self.design) else [])
                                        + G.effect_lines(x, self.design)))
            self.curves.setEnabled(bool(G.charts(self.design, x)))
        elif isinstance(x, (solve.Cancelled, Stopped)):
            self._say(T(f"停了。算过的 {self.n_done} 个存着，再点“开始算”就接着算"))
        else:
            self._error(f"没有算完：{x}")

    # ---- 显示
    def _head(self) -> None:
        h = G.header(self.design)
        self.table.setRowCount(0)
        self.table.setColumnCount(len(h))
        self.table.setHorizontalHeaderLabels(h)

    def _row(self, p: dict) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, t in enumerate(G.line(self.design, p)):
            it = QtWidgets.QTableWidgetItem(t)
            it.setFlags(it.flags() & ~_editable_flag())
            it.setToolTip(t)
            self.table.setItem(r, c, it)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(2, min(self.table.columnWidth(2), 190))      # 做不出来的原因可能很长：悬停看全
        self.table.scrollToBottom()

    def _load(self) -> None:
        """上次的结果还在就显示出来（算例没变过才算数）"""
        wd = G.work_dir(self.an)
        if not (wd / "result.json").is_file() or not (wd / "design.json").is_file():
            return
        d = json.loads((wd / "design.json").read_text(encoding="utf-8"))
        if d["study"] != self.study:
            self._say(T("算例改过，上次的方案比较不再显示"))
            return
        self.design = d
        r = json.loads((wd / "result.json").read_text(encoding="utf-8"))
        self._head()
        for p in r["points"]:
            self._row(p)
        self._end("done", r)

    def show_curves(self) -> str:
        from freecad_addon.fc import fem_curves
        from freecad_addon.gui.fea_panel import show_png

        png = fem_curves.draw(G.charts(self.design, self.result), G.work_dir(self.an) / "curves.png")
        show_png(png, T("设计方案的曲线"), FreeCADGui.getMainWindow())
        return str(png)

    def accept(self):
        if self.running:
            self._error("还在算：先点“停止”")
            return False
        FreeCADGui.Control.closeDialog()
        return True

    reject = accept

    def getStandardButtons(self):
        from freecad_addon.gui.fem_commands import _close_button

        return _close_button()


def show(analysis) -> DesignPanel:
    global _LAST
    _LAST = DesignPanel(analysis)
    FreeCADGui.Control.showDialog(_LAST)
    return _LAST
