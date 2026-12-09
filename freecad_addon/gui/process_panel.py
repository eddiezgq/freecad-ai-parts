"""“按工序显示”面板（ADR-0164 第 13.2.2 节 B1c-4b）：选一道工序、一次装夹，在三维模型上显示定位面、夹紧部位、
辅助支承、这一步做出的面、在机测量的测点和测出的轴线；下面列工序表那一行。只读工序数据与零件要求，不改模型。

打开工序数据（process-plan/1）→ 打开零件 STEP（合件的工序要按组成件先后选几个 STEP，程序在内存里拼）→ 选装夹。
要显示什么在 core/process_view_doc.py，三维显示在 fc/process_view.py。
"""

from __future__ import annotations

from PySide import QtCore, QtWidgets

from assist.i18n import tr as T
from assist.i18n import tr_block
from freecad_addon.core import process_view_doc as D


class ProcessPanel(QtWidgets.QDockWidget):
    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(T("按工序显示"), parent)
        self.setObjectName("FapProcessPanel")
        self.plan = None
        self.reqs: dict = {}
        self.rows: list = []
        self.steps: dict[str, str] = {}          # 工件 → STEP 路径
        self.pv = None
        self.doc_name = None
        self.model_key = None
        body = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(body)
        row = QtWidgets.QHBoxLayout()
        self.open_plan_button = QtWidgets.QPushButton(T("打开工序数据…"))
        self.open_step_button = QtWidgets.QPushButton(T("指定零件 STEP…"))
        row.addWidget(self.open_plan_button)
        row.addWidget(self.open_step_button)
        lay.addLayout(row)
        self.choice = QtWidgets.QComboBox()
        lay.addWidget(self.choice)
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setReadOnly(True)
        lay.addWidget(self.text, 1)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.setWidget(body)
        self.open_plan_button.clicked.connect(lambda *_: self.open_plan())
        self.open_step_button.clicked.connect(lambda *_: self.pick_step())
        self.choice.currentIndexChanged.connect(lambda *_: self.refresh())

    def open_plan(self, path: str | None = None) -> None:
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("打开工序数据"), "", "JSON (*.json)")
            if not path:
                return
        self.plan, self.reqs, self.rows, notes = D.load_bundle(path)
        self.steps, self.model_key = {}, None     # 换了工序数据：上一份指定的 STEP 不沿用
        self._drop_model()
        self.choice.blockSignals(True)
        self.choice.clear()
        for s in D.setups(self.plan):
            self.choice.addItem(f"{s['op']} {s['setup']} · {D.WP_TEXT.get(s['workpiece'], s['workpiece'])} · {s['name']}",
                                (s["op"], s["setup"]))
        self.choice.blockSignals(False)
        self.status.setText(tr_block("\n".join(notes)))
        self.refresh()

    def pick_step(self, wid: str | None = None, path: str | None = None) -> None:
        if self.plan is None:
            return
        if wid is None:
            parts = [w["id"] for w in self.plan.get("workpieces", []) if not w.get("parts")]
            wid, ok = QtWidgets.QInputDialog.getItem(self, T("哪个零件"), T("零件"), parts, 0, False)
            if not ok:
                return
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("零件 STEP"), "", "STEP (*.step *.stp)")
            if not path:
                return
        self.steps[wid] = path
        self.model_key = None
        self.refresh()

    def _drop_model(self) -> None:
        """关掉上一次打开的模型文档（人已手动关掉的跳过）。"""
        import FreeCAD as App

        if self.pv is not None and self.doc_name in App.listDocuments():
            self.pv.remove()
            App.closeDocument(self.doc_name)
        self.pv, self.doc_name, self.model_key = None, None, None

    def _model(self, models: list[str]):
        """打开（或沿用）这道工序要的模型；缺 STEP 返回 None。"""
        import FreeCAD as App
        import FreeCADGui as Gui

        from freecad_addon.fc import partreq_model as M
        from freecad_addon.fc.process_view import ProcessView

        missing = [m for m in models if m not in self.steps]
        if missing:
            return None, missing
        key = "+".join(self.steps[m] for m in models)
        if key != self.model_key or self.pv is None or self.doc_name not in App.listDocuments():
            self._drop_model()
            paths = [self.steps[m] for m in models]
            shape = M.load_assembly(paths)[0] if len(paths) > 1 else M.load_step(paths[0])
            doc = App.newDocument("Process")
            obj = doc.addObject("Part::Feature", "Workpiece")
            obj.Shape = shape
            doc.recompute()
            view = Gui.getDocument(doc.Name).ActiveView
            self.pv = ProcessView(view, obj, M.read_faces(shape))
            self.pv.alpha = 0.6
            view.fitAll()
            self.doc_name, self.model_key = doc.Name, key
        return self.pv, []

    def refresh(self) -> None:
        if self.plan is None or self.choice.currentIndex() < 0:
            return
        seq, sid = self.choice.currentData()
        disp = D.display(self.plan, self.reqs, seq, sid, self.rows)
        lines = list(disp["header"])
        pv, missing = self._model(disp["models"])
        if pv is None:
            lines.append("")
            lines.append("要显示三维，先指定零件 STEP：" + "、".join(missing))
        else:
            pv.show(disp)
        roles = [r for r in D.ROLE_ORDER if (r in pv.painted if pv else any(m["role"] == r for m in disp["marks"]))]
        roles += [r for r in ("clamp_pt", "aux", "probe") if any(p["role"] == r for p in disp["points"])]
        roles += ["probe_axis"] if disp["axes"] else []
        roles += ["arrow"] if pv and pv.n_arrows else []
        lines += ["", "图例：" + "；".join(D.ROLE_TEXT[r] for r in roles)]
        notes = disp["gaps"] + disp["notes"] + (pv.overlaps + pv.unresolved if pv else [])
        if notes:
            lines += ["", "显示不了 / 说明："] + [f"- {n}" for n in notes]
        self.text.setPlainText(tr_block("\n".join(lines)))


class ProcessViewCommand:
    """按工序显示（ADR-0164 第 13.2.2 节 B1c-4b）。"""

    def GetResources(self):
        return {"MenuText": T("按工序显示"), "ToolTip": T("选一道工序、一次装夹，显示定位面、夹紧部位、辅助支承和这一步做出的面")}

    def Activated(self):
        from freecad_addon.gui import workbench as W

        dock = W._state.get("process_view")
        if dock is None:
            dock = ProcessPanel(parent=W._main_window())
            W._main_window().addDockWidget(QtCore.Qt.RightDockWidgetArea, dock)
            W._state["process_view"] = dock
        dock.show()
        dock.raise_()

    def IsActive(self):
        return True
