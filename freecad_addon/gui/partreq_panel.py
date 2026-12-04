"""“加工要求”面板（ADR-0164 第 13.1 节 A1）：在三维模型上标公差、基准、粗糙度和检验要求，不画二维图。

打开零件（STEP）→ 在模型上点选面 → “选中的面 → 新特征”（程序读出面的几何，人起名）→ 设基准 → 加要求（类型、数值、出处）→
核对（格式 + 程序查对，红黄绿）→ 按视图切换标注 → 存成 part-requirements/1。程序只查对，不替人定任何要求。
数据与操作在 core/partreq_doc.py，三维显示在 fc/partreq_view.py。
"""

from __future__ import annotations

from pathlib import Path

from PySide import QtCore, QtWidgets

from assist.i18n import tr as T
from freecad_addon.core.partreq_doc import ReqDoc

KINDS = [("plane", "平面"), ("hole", "孔"), ("boss", "凸台、外圆"), ("slot", "槽"), ("pattern", "孔组"), ("other", "其他")]
TYPES = [("fit", "配合（公差带代号）"), ("size", "尺寸（上下偏差）"), ("geometric", "形位公差"), ("roughness", "粗糙度"),
         ("allowance", "毛坯余量"), ("casting_tolerance", "铸件公差"), ("note", "注释")]
SYMBOLS = [("straightness", "直线度"), ("flatness", "平面度"), ("circularity", "圆度"), ("cylindricity", "圆柱度"),
           ("profile_line", "线轮廓度"), ("profile_surface", "面轮廓度"), ("parallelism", "平行度"),
           ("perpendicularity", "垂直度"), ("angularity", "倾斜度"), ("position", "位置度"), ("coaxiality", "同轴度"),
           ("concentricity", "同心度"), ("symmetry", "对称度"), ("circular_runout", "圆跳动"), ("total_runout", "全跳动")]
SOURCES = [("drawing", "图纸"), ("design_doc", "设计文件"), ("standard", "标准"), ("person", "人定")]
STATUS = {"pass": "通过", "warn": "提醒", "unknown": "待定 / 判不了", "fail": "不通过", "not_applicable": "不适用"}
COLORS = {"pass": (210, 240, 215), "warn": (255, 240, 200), "unknown": (230, 225, 240), "fail": (250, 210, 210)}


class PartReqPanel(QtWidgets.QDockWidget):
    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(T("加工要求（三维标注）"), parent)
        self.setObjectName("FapPartReqPanel")
        self.doc: ReqDoc | None = None
        self.obj = None
        self.ann = None
        self.report = None
        self.step_path: str | None = None
        self.json_path: str | None = None
        self.defects: list[int] = []
        body = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(body)
        row = QtWidgets.QHBoxLayout()
        self.open_step_button = QtWidgets.QPushButton(T("打开零件 STEP…"))
        self.open_req_button = QtWidgets.QPushButton(T("打开要求…"))
        self.save_button = QtWidgets.QPushButton(T("存要求…"))
        self.strict_button = QtWidgets.QPushButton(T("模型严格检查"))
        for b in (self.open_step_button, self.open_req_button, self.save_button, self.strict_button):
            row.addWidget(b)
        lay.addLayout(row)
        self.part_label = QtWidgets.QLabel("")
        self.part_label.setWordWrap(True)
        lay.addWidget(self.part_label)

        # 特征：点选的面 → 特征
        box = QtWidgets.QGroupBox(T("特征（在模型上点选面）"))
        g = QtWidgets.QGridLayout(box)
        self.feat_name = QtWidgets.QLineEdit()
        self.feat_name.setPlaceholderText(T("名字，如：前轴承孔"))
        self.feat_kind = QtWidgets.QComboBox()
        for _, t in KINDS:
            self.feat_kind.addItem(T(t))
        self.feat_button = QtWidgets.QPushButton(T("选中的面 → 新特征"))
        g.addWidget(self.feat_name, 0, 0)
        g.addWidget(self.feat_kind, 0, 1)
        g.addWidget(self.feat_button, 0, 2)
        self.datum_label = QtWidgets.QLineEdit()
        self.datum_label.setPlaceholderText(T("基准字母，如 A"))
        self.datum_feats = QtWidgets.QLineEdit()
        self.datum_feats.setPlaceholderText(T("特征号，几个用逗号（公共基准）"))
        self.datum_button = QtWidgets.QPushButton(T("设基准"))
        g.addWidget(self.datum_label, 1, 0)
        g.addWidget(self.datum_feats, 1, 1)
        g.addWidget(self.datum_button, 1, 2)
        lay.addWidget(box)

        # 要求
        box2 = QtWidgets.QGroupBox(T("加一条要求"))
        f = QtWidgets.QFormLayout(box2)
        self.req_type = QtWidgets.QComboBox()
        for _, t in TYPES:
            self.req_type.addItem(T(t))
        self.req_feats = QtWidgets.QLineEdit()
        self.req_feats.setPlaceholderText(T("特征号，几个用逗号"))
        self.nominal = QtWidgets.QLineEdit()
        self.fit = QtWidgets.QLineEdit()
        self.fit.setPlaceholderText("H7 / g6 / ±0.1 → " + T("上下偏差填在下面"))
        self.upper = QtWidgets.QLineEdit()
        self.lower = QtWidgets.QLineEdit()
        self.symbol = QtWidgets.QComboBox()
        for _, t in SYMBOLS:
            self.symbol.addItem(T(t))
        self.tol = QtWidgets.QLineEdit()
        self.dia_zone = QtWidgets.QCheckBox(T("公差带为圆柱 Ø"))
        self.datums = QtWidgets.QLineEdit()
        self.datums.setPlaceholderText(T("基准，如 A 或 A,B 或 A-B"))
        self.value = QtWidgets.QLineEdit()
        self.value.setPlaceholderText(T("Ra 值（µm）、余量（mm）、DCTG 等级或注释文字"))
        self.src_kind = QtWidgets.QComboBox()
        for _, t in SOURCES:
            self.src_kind.addItem(T(t))
        self.src_ref = QtWidgets.QLineEdit()
        self.src_ref.setPlaceholderText(T("出处：哪份图纸、文件、标准，或谁定的"))
        self.add_button = QtWidgets.QPushButton(T("加上"))
        for label, w in ((T("类型"), self.req_type), (T("特征"), self.req_feats), (T("公称尺寸 mm"), self.nominal),
                         (T("公差带代号"), self.fit), (T("上偏差 mm"), self.upper), (T("下偏差 mm"), self.lower),
                         (T("形位公差"), self.symbol), (T("公差值 mm"), self.tol), ("", self.dia_zone), (T("基准"), self.datums),
                         (T("数值 / 文字"), self.value), (T("出处"), self.src_kind), ("", self.src_ref), ("", self.add_button)):
            f.addRow(label, w)
        lay.addWidget(box2)

        row3 = QtWidgets.QHBoxLayout()
        self.view_choice = QtWidgets.QComboBox()
        self.color_mode = QtWidgets.QComboBox()
        self.color_mode.addItem(T("按公差紧松上色"), "tightness")
        self.color_mode.addItem(T("按核对结果上色"), "status")
        self.check_button = QtWidgets.QPushButton(T("核对"))
        row3.addWidget(QtWidgets.QLabel(T("视图")))
        row3.addWidget(self.view_choice, 1)
        row3.addWidget(self.color_mode)
        row3.addWidget(self.check_button)
        lay.addLayout(row3)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([T("球标"), T("要求"), T("核对"), T("出处")])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 2)
        self.findings = QtWidgets.QListWidget()
        lay.addWidget(self.findings, 2)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.setWidget(body)

        self.open_step_button.clicked.connect(lambda *_: self.open_step())
        self.open_req_button.clicked.connect(lambda *_: self.open_requirements())
        self.save_button.clicked.connect(lambda *_: self.save())
        self.strict_button.clicked.connect(lambda *_: self.strict())
        self.feat_button.clicked.connect(lambda *_: self.add_feature())
        self.datum_button.clicked.connect(lambda *_: self.add_datum())
        self.add_button.clicked.connect(lambda *_: self.add_requirement())
        self.check_button.clicked.connect(lambda *_: self.recheck())
        self.view_choice.currentIndexChanged.connect(lambda *_: self.show_view())
        self.color_mode.currentIndexChanged.connect(lambda *_: self.show_view())

    # ---------------------------------------------------------------- 零件
    def open_step(self, path: str | None = None) -> None:
        import FreeCAD as App
        import FreeCADGui as Gui

        from freecad_addon.fc import partreq_model as M
        from freecad_addon.fc import partreq_view as PV

        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("打开零件 STEP"), "", "STEP (*.step *.stp)")
            if not path:
                return
        shape = M.load_step(path)
        doc = App.ActiveDocument or App.newDocument("PartReq")
        self.obj = doc.addObject("Part::Feature", Path(path).stem.replace("-", "_") or "Part")
        self.obj.Shape = shape
        doc.recompute()
        self.step_path = path
        faces = M.read_faces(shape)
        sha = M.sha256_file(path)
        if self.doc is None:
            self.doc = ReqDoc.new(Path(path).stem, faces, sha)
        self.doc.faces, self.doc.sha256 = faces, sha          # 已打开的要求：指纹不同时核对会提醒“模型变了”
        if not self.doc.data["part"].get("name"):
            self.doc.data["part"]["name"] = Path(path).stem
        self.doc.data["part"].setdefault("step_sha256", sha)
        view = Gui.getDocument(doc.Name).ActiveView
        self.ann = PV.Annotations(view, self.obj, faces)
        view.fitAll()
        self.recheck()

    def open_requirements(self, path: str | None = None) -> None:
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("打开要求"), "", "JSON (*.json)")
            if not path:
                return
        faces = self.doc.faces if self.doc else []
        sha = self.doc.sha256 if self.doc else None
        self.doc = ReqDoc.load(path, faces, sha)
        self.json_path = path
        self.recheck()

    def save(self, path: str | None = None) -> None:
        if self.doc is None:
            return
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, T("存要求"), self.json_path or "", "JSON (*.json)")
            if not path:
                return
        errs = self.doc.save(path)
        self.json_path = path
        self.status.setText(T("已存。") + ("" if not errs else T("写法有错（照样存下了）：") + "；".join(errs[:3])))

    def strict(self, pairs: bool = False) -> None:
        """严格检查：有缺陷的面标品红，逐面列出。面与面的自相交两两复查很慢（机壳约 3 分钟），这里缺省不做。"""
        if self.obj is None:
            self.status.setText(T("先打开零件"))
            return
        from freecad_addon.fc import partreq_model as M

        r = M.strict_check(self.obj.Shape, pairs=pairs)
        self.defects = [f["index"] for f in r["faces"]] + [i for p in r["self_intersections"] for i in p["faces"]]
        self.findings.clear()
        head = T("模型严格检查：没有发现缺陷") if r["ok"] else T("模型严格检查：有缺陷，照实列出、不修（品红色）")
        self.findings.addItem(head + "  " + "；".join(f"{k} {n}" for k, n in r["whole"].items()))
        for fd in r["faces"]:
            self.findings.addItem(f"Face{fd['index'] + 1} ({fd['surface']}) @ {[round(x, 1) for x in fd['center']]}: "
                                  + "、".join(f"{k} ×{n}" for k, n in fd["kinds"].items()))
        self.show_view()

    # ---------------------------------------------------------------- 编辑
    @staticmethod
    def _ids(text: str) -> list[str]:
        return [t.strip() for t in text.replace("，", ",").split(",") if t.strip()]

    def selected_faces(self) -> list[int]:
        import FreeCADGui as Gui

        return [int(n[4:]) - 1 for s in Gui.Selection.getSelectionEx() if s.Object == self.obj
                for n in s.SubElementNames if n.startswith("Face")]

    def add_feature(self, faces: list[int] | None = None) -> None:
        if self.doc is None:
            self.status.setText(T("先打开零件"))
            return
        idx = faces if faces is not None else self.selected_faces()
        name = self.feat_name.text().strip()
        if not name:
            self.status.setText(T("先给特征起名"))
            return
        try:
            fid = self.doc.add_feature(name, KINDS[self.feat_kind.currentIndex()][0], idx)
        except ValueError as exc:
            self.status.setText(T(str(exc)))
            return
        m = self.doc.data["features"][-1].get("measured", {})
        self.status.setText(T("新特征 ") + fid + (f"：Ø{m['diameter_mm']:g}" if "diameter_mm" in m else ""))
        self.req_feats.setText(fid)
        self.recheck()

    def add_datum(self) -> None:
        if self.doc is None:
            return
        lab, feats = self.datum_label.text().strip().upper(), self._ids(self.datum_feats.text())
        if not lab or not feats:
            self.status.setText(T("填基准字母和特征号"))
            return
        self.doc.add_datum(lab, feats)
        self.recheck()

    def _float(self, w: QtWidgets.QLineEdit) -> float | None:
        t = w.text().strip()
        return float(t) if t else None

    def add_requirement(self) -> None:
        """按面板上填的组一条要求；数从人填的来，程序不补任何数。"""
        if self.doc is None:
            return
        ctype = TYPES[self.req_type.currentIndex()][0]
        feats = self._ids(self.req_feats.text())
        src = {"kind": SOURCES[self.src_kind.currentIndex()][0], "ref": self.src_ref.text().strip()}
        if not src["ref"]:
            self.status.setText(T("每条要求都要写出处"))
            return
        try:
            kw: dict = {}
            if ctype in ("fit", "size"):
                kw["nominal_mm"] = self._float(self.nominal)
                kw["size_kind"] = "diameter"
                if ctype == "fit":
                    kw["fit"] = self.fit.text().strip()
                else:
                    kw["upper_mm"], kw["lower_mm"] = self._float(self.upper), self._float(self.lower)
            elif ctype == "geometric":
                kw["symbol"] = SYMBOLS[self.symbol.currentIndex()][0]
                kw["tolerance_mm"] = self._float(self.tol)
                if self.dia_zone.isChecked():
                    kw["zone"] = "diameter"
                refs = self._ids(self.datums.text())
                if refs:
                    kw["datum_system"] = self.doc.add_datum_system(refs)
            elif ctype == "roughness":
                kw["ra_um"] = self._float(self.value)
            elif ctype == "allowance":
                kw["allowance_mm"], kw["basis"] = self._float(self.value), "per_side"
            elif ctype == "casting_tolerance":
                kw["dctg"] = self.value.text().strip()
            else:
                kw["text"] = self.value.text().strip()
            kw = {k: v for k, v in kw.items() if v is not None and v != ""}
            cid = self.doc.add_characteristic(ctype, feats, src, **kw)
        except ValueError as exc:
            self.status.setText(T(str(exc)))
            return
        errs = self.doc.schema_errors()
        if errs:                                   # 写法不对：不收，告诉人哪里不对
            self.doc.remove_characteristic(cid)
            self.status.setText(T("写法不对，没加上：") + "；".join(errs[:3]))
            self.findings.clear()
            for e in errs[:6]:
                it = QtWidgets.QListWidgetItem(T("写法不对，没加上：") + e)
                it.setBackground(_brush("fail"))
                self.findings.addItem(it)
            return
        self.recheck()

    # ---------------------------------------------------------------- 核对、显示
    def recheck(self) -> None:
        if self.doc is None:
            return
        errs, self.report = self.doc.check()
        part = self.doc.data["part"]
        self.part_label.setText(f"{part.get('name', '')}  ·  {len(self.doc.data['features'])} " + T("个特征") + f"  ·  "
                                f"{len(self.doc.data['characteristics'])} " + T("条要求"))
        self.findings.clear()
        if errs:
            self.status.setText(T("写法有错：") + "；".join(errs[:3]))
        else:
            self.status.setText(T("核对完：") + T(STATUS[self.report.status]))
            for r in self.report.results:
                for fd in r.findings:
                    if fd.status != "pass":
                        it = QtWidgets.QListWidgetItem(f"[{T(STATUS[fd.status])}] {fd.message}")
                        it.setBackground(_brush(fd.status))
                        self.findings.addItem(it)
        cur = self.view_choice.currentText()
        self.view_choice.blockSignals(True)
        self.view_choice.clear()
        self.view_choice.addItem(T("全部要求"), None)
        for v in self.doc.data.get("views", []):
            self.view_choice.addItem(v["name"], v["id"])
        i = self.view_choice.findText(cur)
        self.view_choice.setCurrentIndex(max(i, 0))
        self.view_choice.blockSignals(False)
        self.show_view()

    def current_view(self) -> dict | None:
        vid = self.view_choice.currentData()
        return next((v for v in self.doc.data.get("views", []) if v["id"] == vid), None) if self.doc else None

    def show_view(self) -> None:
        if self.doc is None:
            return
        v = self.current_view()
        show = v["show"] if v else None
        self._fill_table(show)
        if self.ann is not None:
            if v and v.get("camera"):
                from freecad_addon.fc import partreq_view as PV

                PV.set_camera(self.ann.view, v["camera"])
            self.ann.update(self.doc, self.report, show, mode=self.color_mode.currentData() or "tightness",
                            defects=self.defects)

    def _fill_table(self, show) -> None:
        from freecad_addon.core.partreq_doc import describe

        chars = [c for c in self.doc.data["characteristics"] if show is None or c["id"] in show]
        systems = {s["id"]: s["refs"] for s in self.doc.data.get("datum_systems", [])}
        self.table.setRowCount(len(chars))
        for r, c in enumerate(chars):
            st = self.report.by_characteristic.get(c["id"], "unknown") if self.report else "unknown"
            text = describe(c, systems)
            names = "、".join(next((f["name"] for f in self.doc.data["features"] if f["id"] == fid), fid)
                             for fid in c.get("features", [])) or T("整件")
            cells = [str(c["balloon"]), f"{names}：{text}", T(STATUS[st]),
                     c["source"]["ref"]]
            for k, val in enumerate(cells):
                it = QtWidgets.QTableWidgetItem(val)
                if k == 2:
                    it.setBackground(_brush(st))
                self.table.setItem(r, k, it)
        self.table.resizeColumnsToContents()


def _brush(status: str):
    from PySide import QtGui

    return QtGui.QBrush(QtGui.QColor(*COLORS.get(status, (255, 255, 255))))


class PartReqCommand:
    """加工要求（ADR-0164 第 13.1 节）：在三维模型上标公差、基准、粗糙度和检验要求，程序查对。"""

    def GetResources(self):
        return {"MenuText": T("加工要求（三维标注）"), "ToolTip": T("在三维模型上标公差、基准、粗糙度、检验要求；程序只查对，不替人定")}

    def Activated(self):
        from freecad_addon.gui import workbench as W

        dock = W._state.get("partreq")
        if dock is None:
            dock = PartReqPanel(parent=W._main_window())
            W._main_window().addDockWidget(QtCore.Qt.RightDockWidgetArea, dock)
            W._state["partreq"] = dock
        dock.show()
        dock.raise_()

    def IsActive(self):
        return True
