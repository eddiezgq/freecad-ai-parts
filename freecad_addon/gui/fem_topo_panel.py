"""“拓扑优化”任务面板（细则-F21 PR 3）：留多少、最薄多少、保留哪些面、怎么加工 → 边算边看形状 → 对比表 → 新实体放进新文档接着看云图、出报告。

逻辑在 `freecad_addon/fc/fem_topo.py`；这里只管控件、后台线程、预览与进度。
"""

from __future__ import annotations

import json
import os
import queue
import threading

import FreeCADGui
from PySide import QtCore, QtWidgets

from assist.i18n import tr as T
from freecad_addon.fc import fem_flow as F
from freecad_addon.fc import fem_topo as G
from freecad_addon.gui.fem_setup_panel import _combo, _editable_flag, _label, _table

_LAST = None          # 最近打开的面板（验收宏用）
PREVIEW = "FapTopologyPreview"
SHOWN = "FapTopologyShown"                                # 点选加厚位置时显示的方案


class TopoPanel:
    def __init__(self, analysis):
        from freecad_addon.fc import fem_design as D

        self.an = analysis
        self.study, _wd = F.prepare_run(analysis)
        if len(self.study["bodies"]) != 1:
            raise G.TopoError("拓扑优化时分析里只能有一个零件")
        self.part = D.part_of(analysis)
        bb = self.part.Shape.BoundBox
        self.bbox = [bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax]
        self.spec, self.result, self.running, self.placed = None, None, False, None
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("拓扑优化（去掉多余的材料）"))
        lay = QtWidgets.QVBoxLayout(self.form)
        lay.addWidget(_label("在现在的载荷、约束下，找出哪些地方的材料没用。零件就是范围：程序只去料，不往外长。受力面、约束面自动保留"))
        self.say = QtWidgets.QPlainTextEdit()
        self.say.setPlaceholderText(T("用一句话说，例如：减重一半，只能从上面铣，最薄 8 mm。AI 起草，程序核对"))
        self.say.setMaximumHeight(52)
        lay.addWidget(self.say)
        self.ai = QtWidgets.QPushButton(T("AI 起草"))
        self.ai.setObjectName("fapTopoDraft")
        self.ai.clicked.connect(lambda: self._guard(self.draft))
        lay.addWidget(self.ai)
        self.ai_info = QtWidgets.QLabel("")
        self.ai_info.setWordWrap(True)
        self.ai_info.setVisible(False)
        lay.addWidget(self.ai_info)
        self.source = None                                        # 起草用的原话
        box = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(box)
        f.setContentsMargins(0, 0, 0, 0)
        self.goal = _combo([(k, T(x)) for k, x in G.GOALS.items()], "")
        self.goal.setObjectName("fapTopoGoal")
        f.addRow(T("要什么"), self.goal)
        self.safety = QtWidgets.QLineEdit("2")
        self.safety.setToolTip(T("对屈服的安全系数，每个工况都要达到。程序来回试用料，每次都重新做有限元，给出满足它的最轻形状"))
        self.move = QtWidgets.QLineEdit()
        self.move.setPlaceholderText(T("可空 = 不限制"))
        f.addRow(T("安全系数不低于"), self.safety)
        f.addRow(T("最大位移不超过（mm）"), self.move)
        self.ratios = QtWidgets.QLineEdit("35")
        self.ratios.setToolTip(T("占原零件体积的百分数，含保留区。写几个就各算一次，比较重量和刚度，例如 50, 35, 25"))
        f.addRow(T("留下多少材料（%）"), self.ratios)
        self.size = QtWidgets.QLineEdit(f"{G.suggest_size(self.bbox):g}")
        self.size.setToolTip(T("最薄的壁、最细的杆做到多粗。越小格子越细、越慢"))
        self.size.textChanged.connect(lambda _t: self._plan())
        self.ratios.textChanged.connect(lambda _t: self._plan())
        f.addRow(T("最小壁厚（mm）"), self.size)
        self.depth = QtWidgets.QLineEdit()
        self.depth.setPlaceholderText(T("空 = 与最小壁厚一样"))
        f.addRow(T("保留面往里留多厚（mm）"), self.depth)
        row = QtWidgets.QHBoxLayout()
        self.faces = QtWidgets.QLineEdit()
        self.faces.setPlaceholderText(T("可空；还要保留的面"))
        row.addWidget(self.faces)
        b = QtWidgets.QPushButton(T("加上选中的面"))
        b.clicked.connect(lambda: self._guard(self.add_faces))
        row.addWidget(b)
        f.addRow(T("另外保留"), row)
        self.making = _combo([(k, T(x[0])) for k, x in G.MAKING.items()], "")
        f.addRow(T("怎么加工"), self.making)
        row = QtWidgets.QHBoxLayout()
        self.sym = {}
        for a, t in (("x", "左右（x）"), ("y", "前后（y）"), ("z", "上下（z）")):
            self.sym[a] = QtWidgets.QCheckBox(T(t))
            row.addWidget(self.sym[a])
        f.addRow(T("形状对称"), row)
        self.weights = QtWidgets.QLineEdit()
        cases = [c["id"] for c in self.study.get("load_cases") or []]
        self.weights.setPlaceholderText(T("空 = 各工况一样重要；例如 ") + ", ".join(f"{c}=1" for c in cases))
        if cases:
            f.addRow(T("各工况的权重"), self.weights)
        self._form = f
        self.goal.currentIndexChanged.connect(lambda _i: (self._goal_changed(), self._plan()))
        self.move.textChanged.connect(lambda _t: self._plan())
        self.safety.textChanged.connect(lambda _t: self._plan())
        self._goal_changed()
        lay.addWidget(box)
        self.info = QtWidgets.QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        row = QtWidgets.QHBoxLayout()
        self.go = QtWidgets.QPushButton(T("开始算"))
        self.go.setObjectName("fapTopoRun")
        self.go.clicked.connect(lambda: self._guard(self.start))
        row.addWidget(self.go)
        self.stop = QtWidgets.QPushButton(T("停止"))
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.cancel)
        row.addWidget(self.stop)
        lay.addLayout(row)
        self.state = _label("算的时候三维视图里能看到形状一步步出来。优化完自动变回实体，用原来的载荷重新做有限元")
        lay.addWidget(self.state)
        self.table = _table(G.HEAD)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setMinimumHeight(110)
        self.table.setMaximumHeight(180)
        lay.addWidget(self.table)
        self.put = QtWidgets.QPushButton(T("把选中的方案放进新文档（看云图、出报告）"))
        self.put.setObjectName("fapTopoPlace")
        self.put.setEnabled(False)
        self.put.clicked.connect(lambda: self._guard(self.place))
        lay.addWidget(self.put)
        lay.addWidget(self._edit_box())
        self.table.itemSelectionChanged.connect(self._picked)
        self.text = QtWidgets.QLabel("")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        lay.addWidget(self.text)
        lay.addStretch(1)
        self.q: queue.Queue = queue.Queue()
        self.timer = QtCore.QTimer(self.form)
        self.timer.timeout.connect(self._poll)
        self._plan()
        self._load()

    def _goal_changed(self) -> None:
        light = self.goal.currentData() == "lightest"
        for w, on in ((self.safety, light), (self.move, light), (self.ratios, not light)):
            w.setVisible(on)
            self._form.labelForField(w).setVisible(on)

    # ---- 加厚、减薄（细则-F22）
    def _edit_box(self):
        self.edits: list[dict] = []
        self.box = QtWidgets.QGroupBox(T("接着改这个方案"))
        lay = QtWidgets.QVBoxLayout(self.box)
        self.edit_info = _label("")
        lay.addWidget(self.edit_info)
        self.see = QtWidgets.QPushButton(T("显示选中的方案"))
        self.see.setObjectName("fapTopoSee")
        self.see.clicked.connect(lambda: self._guard(self.show_design))
        lay.addWidget(self.see)
        row = QtWidgets.QHBoxLayout()
        self.amount, self.radius = QtWidgets.QLineEdit("2"), QtWidgets.QLineEdit()
        self.amount.setToolTip(T("正数加厚，负数减薄：点中的那一面沿法向动几毫米，背面不动"))
        self.radius.setToolTip(T("离点中位置多远以内跟着动，到边上平滑减到 0"))
        self.names = []
        for t, w in (("加厚 mm", self.amount), ("影响范围 mm", self.radius)):
            self.names.append(QtWidgets.QLabel(T(t)))
            row.addWidget(self.names[-1])
            row.addWidget(w)
        self.add_pt = QtWidgets.QPushButton(T("加上选中的点"))
        self.add_pt.setObjectName("fapTopoAddPoint")
        self.add_pt.clicked.connect(lambda: self._guard(self.add_points))
        row.addWidget(self.add_pt)
        lay.addLayout(row)
        self.elist = _table(["位置（x, y, z）", "加厚 mm", "影响范围 mm"])
        self.elist.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.elist.setMaximumHeight(110)
        lay.addWidget(self.elist)
        row = QtWidgets.QHBoxLayout()
        self.drop = QtWidgets.QPushButton(T("删掉选中的改动"))
        self.drop.clicked.connect(lambda: self._guard(self.drop_edit))
        row.addWidget(self.drop)
        self.reshape = QtWidgets.QPushButton(T("改形状"))
        self.reshape.setObjectName("fapTopoReshape")
        self.reshape.clicked.connect(lambda: self._guard(lambda: self.change(False)))
        row.addWidget(self.reshape)
        self.again = QtWidgets.QPushButton(T("重新复核"))
        self.again.setObjectName("fapTopoRecheck")
        self.again.clicked.connect(lambda: self._guard(lambda: self.change(True)))
        row.addWidget(self.again)
        lay.addLayout(row)
        self.box.setVisible(False)
        return self.box

    def design(self) -> dict | None:
        if not self.result or self.result.get("status") != "ok":
            return None
        rows = {i.row() for i in self.table.selectedIndexes()} or {0}
        ds = self.result["data"]["designs"]
        return ds[min(rows)] if min(rows) < len(ds) else None

    def _picked(self) -> None:
        """选了哪个方案：光滑曲面的才有加厚减薄；草图的说一声在哪儿改"""
        d = self.design()
        if d is None or not d.get("step_path"):
            self.box.setVisible(False)
            return
        ok, sketch = G.can_edit(d), G.model_of(d) == "sketch"
        self.box.setVisible(ok or sketch)
        for w in (*self.names, self.see, self.amount, self.radius, self.add_pt, self.elist, self.drop, self.reshape, self.again):
            w.setVisible(ok)
        self.edit_info.setText(T("点“显示选中的方案”，在三维视图里点要改的地方，再点“加上选中的点”。原零件的面和保留区不动。改过以后先看形状，再重新复核")
                               if ok else T("这个方案是带尺寸的草图：放进新文档，双击草图改半径、改位置，改拉伸长度就是改厚度；改完点“计算并核查”重新复核"))
        if ok:
            if d.get("edits"):
                self._fill_edits(d["edits"])
            if not self.radius.text():
                from analysis.fea.topology.edit import suggest_radius

                self.radius.setText(f"{suggest_radius(self.spec['min_size_mm']):g}")
            self.again.setEnabled(bool(d.get("edits")) and not self.running)

    def show_design(self) -> None:
        import Part

        d = self.design()
        doc = self.an.Document
        o = doc.getObject(SHOWN) or doc.addObject("Part::Feature", SHOWN)
        o.Label = T(f"方案（{G.name_of(d)}）")
        o.Shape = Part.read(d["step_path"])
        if o.ViewObject is not None:
            o.ViewObject.DisplayMode = "Shaded"
            o.ViewObject.ShapeColor = (0.12, 0.45, 0.78)
        self._ghost(True)
        doc.recompute()

    def add_points(self) -> None:
        got = [p for s in FreeCADGui.Selection.getSelectionEx() if s.Object.Name == SHOWN for p in s.PickedPoints]
        if not got:
            raise G.TopoError("先点“显示选中的方案”，再在蓝色的形状上点一处")
        self.add_edits([(p.x, p.y, p.z) for p in got])

    def add_edits(self, points) -> None:
        self._fill_edits(self._edits() + [G.edit_of(p, self.amount.text(), self.radius.text()) for p in points])

    def _fill_edits(self, edits: list[dict]) -> None:
        self.edits = list(edits)
        self.elist.setRowCount(0)
        for e in self.edits:
            n = self.elist.rowCount()
            self.elist.insertRow(n)
            for c, t in enumerate((", ".join(f"{v:.1f}" for v in e["at_mm"]), f"{e['amount_mm']:g}", f"{e['radius_mm']:g}")):
                it = QtWidgets.QTableWidgetItem(t)
                if c == 0:
                    it.setFlags(it.flags() & ~_editable_flag())
                self.elist.setItem(n, c, it)
        self.elist.resizeColumnsToContents()

    def _edits(self) -> list[dict]:
        """表里现在的改动：数可以直接在表里改"""
        return [G.edit_of(e["at_mm"], self.elist.item(k, 1).text(), self.elist.item(k, 2).text()) for k, e in enumerate(self.edits)]

    def drop_edit(self) -> None:
        rows = {i.row() for i in self.elist.selectedIndexes()}
        if not rows:
            raise G.TopoError("先在表里选中要删的那一条")
        self._fill_edits([e for k, e in enumerate(self._edits()) if k not in rows])

    def change(self, verify: bool) -> None:
        """改形状（从没改过的形状重新做一遍全部改动），或对改过的重新复核"""
        if self.running:
            return
        F._pro(self.study, feature="拓扑优化")
        d, edits = self.design(), self._edits()
        ds = self.result["data"]["designs"]
        src = next(x for x in ds if x["volume_ratio"] == d["volume_ratio"] and not x.get("edits"))
        if verify and d.get("edits") != edits:
            raise G.TopoError("改动变了：先点“改形状”，再复核")
        spec, wd, r = G.edited_spec(self.spec, d, edits), self.work_dir(), self.result
        self._launch(lambda: G.change(spec, r, d if verify else src, wd, verify), "changed",
                     "正在重新做有限元……" if verify else "正在改形状……")

    # ---- 填写
    def _guard(self, fn) -> None:
        try:
            fn()
        except (G.TopoError, F.FlowError) as e:
            self._error(str(e))

    def _error(self, text: str) -> None:
        self.state.setText(T(text))
        self.state.setStyleSheet("color: #b3261e")

    def _say(self, text: str) -> None:
        self.state.setText(text)
        self.state.setStyleSheet("")

    def _plan(self) -> None:
        """格子多大、优化大约多久；填得不对就在这里说"""
        try:
            aim = G._aim(self._aims())
            n = len(aim.get("volume_ratios") or [1])
            size = G._numbers(self.size.text(), "最小壁厚")
            if len(size) != 1 or size[0] <= 0:
                raise G.TopoError("最小壁厚要填一个大于 0 的数（mm）")
            p = G.plan(self.bbox, size[0], n)
            if "goal" in aim:
                self.info.setText(T(f"格子 {p['cell_mm']:.2g} mm，共 {p['cells'] / 1e4:.1f} 万格。最多试 5 次，每次都要重新做有限元：小零件约一小时，大的几小时。随时可以停，已经达标的留着"))
                return
            self.info.setText(T(f"格子 {p['cell_mm']:.2g} mm，共 {p['cells'] / 1e4:.1f} 万格；找形状约 {p['minutes']} 分钟，之后每个方案还要重新做一次有限元，通常更久"))
        except G.TopoError as e:
            self.info.setText(T(str(e)))

    def draft(self) -> None:
        from freecad_addon.gui.fem_commands import _in_background

        text = self.say.toPlainText()
        if not text.strip():
            raise G.TopoError("先写一句话：减重多少、怎么加工")
        F._pro(feature="AI 一句话起草")
        try:
            client = F.llm_client()
        except Exception as e:
            raise G.TopoError(f"没有起草：{e}") from e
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

        _in_background(lambda: G.draft(text, self.bbox, self.study, client), done)

    def fill(self, c: dict) -> None:
        """把起草的结果填进各栏；原话没说的：留多少清空等人填，其余回到默认。另外保留的面不动"""
        light = bool(c.get("safety"))
        self.goal.setCurrentIndex(self.goal.findData("lightest" if light else ""))
        if light:
            self.safety.setText(f"{c['safety']:g}")
        self.move.setText(f"{c['move']:.6g}" if light and c.get("move") else "")
        self.ratios.setText(", ".join(f"{x:g}" for x in c["ratios"]))
        self.size.setText(f"{c.get('min_size') or G.suggest_size(self.bbox):.6g}")
        self.depth.setText(f"{c['depth']:.6g}" if c.get("depth") else "")
        self.making.setCurrentIndex(max(0, self.making.findData(c.get("making") or "")))
        for a, w in self.sym.items():
            w.setChecked(a in c["symmetry"])
        self.weights.setText(", ".join(f"{k}={x:g}" for k, x in c["weights"].items()))

    def add_faces(self) -> None:
        got = [int(n[4:]) for s in FreeCADGui.Selection.getSelectionEx() if s.Object is self.part or s.Object.Shape.isPartner(self.part.Shape)
               for n in s.SubElementNames if n.startswith("Face")]
        if not got:
            raise G.TopoError("先在三维视图里选中零件的面")
        m = G.face_numbers(self.an, self.study)
        have = {int(x) for x in G._numbers(self.faces.text(), "面号")}
        self.faces.setText(", ".join(str(x) for x in sorted(have | {m[i] for i in got})))

    def _aims(self) -> dict:
        return {"goal": self.goal.currentData(), "safety": self.safety.text(), "move": self.move.text(), "ratios": self.ratios.text()}

    def config(self) -> dict:
        return {**self._aims(), "min_size": self.size.text(), "depth": self.depth.text(), "weights": self.weights.text(),
                "faces": [int(x) for x in G._numbers(self.faces.text(), "面号")], "making": self.making.currentData(),
                "symmetry": [a for a, w in self.sym.items() if w.isChecked()]}

    def work_dir(self):
        d = F.work_dir(self.an) / "topology"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ---- 计算
    def start(self) -> None:

        if self.running:
            return
        F._pro(self.study, feature="拓扑优化")
        cfg = self.config()
        if self.source:
            cfg["source"] = self.source
        self.spec = spec = G.build(self.study, cfg)
        wd = self.work_dir()
        self.table.setRowCount(0)
        self.text.setText("")
        self.put.setEnabled(False)
        self.result = None
        self._hide_shown()
        self.box.setVisible(False)
        self._launch(lambda: G.compute(spec, wd, lambda *a: self.q.put(("shape", a))), "done", "正在把零件切成格子……")
        self._ghost(True)

    def _launch(self, fn, end: str, say: str) -> None:
        from analysis.fea import solve

        solve.CANCEL.clear()
        solve.set_progress(lambda text, sec: self.q.put(("progress", (text, sec))))
        self.running = True
        for w in (self.go, self.reshape, self.again, self.put):
            w.setEnabled(False)
        self.stop.setEnabled(True)
        self._say(T(say))

        def work():
            try:
                self.q.put((end, fn()))
            except Exception as e:  # noqa: BLE001 — 交给界面显示
                self.q.put(("error", e))

        threading.Thread(target=work, name="fap-topology", daemon=True).start()
        self.timer.start(200)

    def cancel(self) -> None:
        from analysis.fea import solve

        solve.CANCEL.set()
        self.stop.setEnabled(False)
        self._say(T("正在停止……"))

    def _poll(self) -> None:
        shape, end = None, None
        while not self.q.empty():
            kind, x = self.q.get()
            if kind == "shape":
                shape = x                                        # 攒了几个只画最新的
            elif kind == "progress":
                text, sec = x
                self._say(T(text) + (T(f"，这次求解已用 {sec:.0f} 秒") if sec is not None else ""))
            else:
                end = (kind, x)
        if shape and not end:
            k, step, level, levels, p, t = shape
            self._preview(p, t)
            if "goal" in self.spec:
                self._say(T(f"第 {k + 1} 次试：找形状第 {step} 步，进度 {level + 1}/{levels}"))
            else:
                r = self.spec["volume_ratios"][k]
                self._say(T(f"留 {r * 100:g} %：找形状第 {step} 步，进度 {level + 1}/{levels}"))
        if end:
            self._end(*end)

    def _end(self, kind: str, x) -> None:
        from analysis.fea import solve

        self.timer.stop()
        solve.set_progress(None)
        stopped = solve.CANCEL.is_set()
        solve.CANCEL.clear()
        self.running = False
        self.go.setEnabled(True)
        self.stop.setEnabled(False)
        self.reshape.setEnabled(True)
        if kind == "error":
            self.put.setEnabled(bool(G.usable(self.result)))
            self.again.setEnabled(bool((self.design() or {}).get("edits")))
            if self.an.Document.getObject(SHOWN) is None:
                self._ghost(False)
            if stopped:
                self._say(T("停了，原来的方案还在") if self.result else T("停了，没有留下结果"))
            else:
                self._error(f"没有算完：{x}")
        elif kind == "changed":
            self._changed(x)
        elif x["status"] != "ok":
            self._ghost(False)
            if stopped:
                self._say(T("停了，没有留下结果"))
            else:
                self._error("；".join(x["messages"]))
        else:
            self.show_result(x)

    def _changed(self, r: dict) -> None:
        self.show_result(r)
        k = next(i for i, d in enumerate(r["data"]["designs"]) if d.get("edits") == self._edits())
        self.table.selectRow(k)
        d = r["data"]["designs"][k]
        if self.an.Document.getObject(SHOWN) is not None:
            self.show_design()
        self._say(T("重新复核完了") if d.get("verify") else T("形状改好了，安全系数先撤下。满意就点“重新复核”，用原来的载荷再算一次"))

    def _hide_shown(self) -> None:
        if self.an.Document.getObject(SHOWN):
            self.an.Document.removeObject(SHOWN)

    # ---- 显示
    def show_result(self, r: dict) -> None:
        self.result = r
        self.table.setRowCount(0)
        for d in r["data"]["designs"]:
            n = self.table.rowCount()
            self.table.insertRow(n)
            for c, t in enumerate(G.line(d)):
                it = QtWidgets.QTableWidgetItem(t)
                it.setFlags(it.flags() & ~_editable_flag())
                self.table.setItem(n, c, it)
        self.table.resizeColumnsToContents()
        self.text.setText(G.summary(r))
        ok = G.usable(r)
        self.put.setEnabled(bool(ok))
        if ok:
            self.table.selectRow(r["data"]["designs"].index(ok[0]))
            self._say(T("算完了。方案不会自动替换原零件，放进新文档看"))
        else:
            self._error("没有做出能用的实体，原因见下面")

    def _load(self) -> None:
        """上次的结果还在就显示出来（算例没变过才算数）"""
        wd = self.work_dir()
        if not (wd / "result.json").is_file() or not (wd / "topology.json").is_file():
            return
        spec = json.loads((wd / "topology.json").read_text(encoding="utf-8"))
        r = json.loads((wd / "result.json").read_text(encoding="utf-8"))
        if r["status"] != "ok":
            return
        if spec["study"] != self.study:
            self._say(T("算例改过，上次的优化结果不再显示"))
            return
        self.spec = spec
        self.show_result(r)

    def _preview(self, p, t) -> None:
        import Mesh

        doc = self.an.Document
        o = doc.getObject(PREVIEW) or doc.addObject("Mesh::Feature", PREVIEW)
        o.Label = T("优化中的形状（预览）")
        o.Mesh = Mesh.Mesh((p[t.reshape(-1)]).reshape(-1, 3).tolist())
        if o.ViewObject is not None:
            o.ViewObject.ShapeColor = (0.12, 0.45, 0.78)
        FreeCADGui.updateGui()

    def _ghost(self, on: bool) -> None:
        """算的时候原零件变透明，能看见里面；停了、出错了就恢复"""
        v = self.part.ViewObject
        if v is None:
            return
        if on:
            self._old = getattr(self, "_old", v.Transparency)
            v.Transparency = 80
        else:
            v.Transparency = getattr(self, "_old", 0)
            o = self.an.Document.getObject(PREVIEW)
            if o:
                self.an.Document.removeObject(o.Name)

    def place(self) -> None:
        d = self.design()
        if not d.get("step_path"):
            raise G.TopoError("这个方案没有做出实体，换一个")
        self.accept()
        self.placed = G.place(d)
        FreeCADGui.SendMsgToActiveView("ViewFit")

    def accept(self):
        if self.running:
            self._error("还在算：先点“停止”")
            return False
        self._hide_shown()
        self._ghost(False)
        FreeCADGui.Control.closeDialog()
        return True

    reject = accept

    def getStandardButtons(self):
        from freecad_addon.gui.fem_commands import _close_button

        return _close_button()


def show(analysis) -> TopoPanel:
    global _LAST
    _LAST = TopoPanel(analysis)
    FreeCADGui.Control.showDialog(_LAST)
    return _LAST
