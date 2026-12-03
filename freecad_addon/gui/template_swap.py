"""“换件”对话框（ADR-0142 第 9、11 节）：模板的一个转动关节换成库里的一体化关节模组，或“伺服电机 + 减速器”成套。

上面填末端负载、安全系数、转速（两页共用）；中间是这个关节的力矩需求（MuJoCo 按模型质量算）；
“关节模组”页列库里的关节模组，每个当场显示结论（engine/smart_actuator.check）；
“电机 + 减速器”页列推荐的组合（engine/compose，最多 10 组，没有一项不通过的），也能自己挑电机、减速器当场判
（engine/validate 11 项）。选中一行看细项，点“换上”。
"""

from __future__ import annotations

from PySide import QtCore, QtWidgets

from assist.i18n import tr as T
from assist.i18n import tr_block
from engine.values import nominal
from freecad_addon.core import template_combo as C
from freecad_addon.core import template_load as L

STATUS_TEXT = {"pass": "通过", "warn": "注意", "unknown": "待确认", "fail": "不通过", "not_applicable": "不适用"}
COLOR = {"pass": "#1b7f3a", "fail": "#b3261e", "unknown": "#6d6d6d", "warn": "#9a6700"}
COLUMNS = ("型号", "堵转力矩 N·m", "质量 kg", "结论")
SET_COLUMNS = ("电机 + 减速器", "驱动器", "质量 kg", "结论")


def actuators(components) -> list[dict]:
    """库里的一体化关节模组，按堵转力矩从小到大（没有数据的排后面）"""
    out = [c for c in components if c.get("category") == "smart_actuator"]
    return sorted(out, key=lambda c: (nominal(c["params"].get("stall_torque_nm")) is None,
                                      nominal(c["params"].get("stall_torque_nm")) or 0.0, c["id"]))


def detail_text(r: dict) -> str:
    """每项一行（S1–S4 或 C1–C11）：结论、需要与能力、理由；最后写需求从哪来"""
    lines = []
    for c in r["checks"]:
        lines.append(f"{c['check']} {T(STATUS_TEXT.get(c['status'], c['status']))}：{tr_block(c.get('message', ''))}")
    lines.append(tr_block(r["note"]))
    return "\n".join(lines)


def _table(columns) -> QtWidgets.QTableWidget:
    t = QtWidgets.QTableWidget(0, len(columns))
    t.setHorizontalHeaderLabels([T(c) for c in columns])
    t.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    t.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
    t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setStretchLastSection(True)
    return t


def _fill_row(table, i: int, cells, status: str) -> None:
    from PySide import QtGui

    for k, text in enumerate(cells):
        item = QtWidgets.QTableWidgetItem(text)
        if k == len(cells) - 1:
            item.setForeground(QtGui.QBrush(QtGui.QColor(COLOR.get(status, "#000000"))))
        table.setItem(i, k, item)


class SwapDialog(QtWidgets.QDialog):
    def __init__(self, model, joint: str, components, current: str | None = None, parent=None,
                 current_set: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle(T(f"换件：{joint}"))
        self.model, self.joint = model, joint
        self.comps = actuators(components)
        self.all_components = list(components)
        self.by_id = {c["id"]: c for c in self.all_components}
        self.results: list[dict] = []
        self.sets: list[dict] = []               # 第二页的行：推荐的组合，最后一行可能是自己挑的
        self.picked: dict | None = None          # 自己挑的那一组的结论
        self.chosen: str | None = None           # 点了“换上”的零件 id
        self.chosen_set: dict | None = None      # 点了“换上”的电机 + 减速器成套（template_combo 的结论）
        self.restore = False                     # 点了“换回原样”
        lay = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.payload = QtWidgets.QDoubleSpinBox()
        self.payload.setRange(0.0, 100.0)
        self.payload.setDecimals(2)
        self.payload.setSingleStep(0.1)
        self.payload.setSuffix(" kg")
        self.payload.setToolTip(T("加在这条链最远那个连杆的原点上；不填就是 0"))
        self.sf = QtWidgets.QDoubleSpinBox()
        self.sf.setRange(1.0, 5.0)
        self.sf.setSingleStep(0.1)
        self.sf.setValue(1.2)
        self.sf.setToolTip(T("默认 1.2（ADR-0008）"))
        self.speed = QtWidgets.QDoubleSpinBox()
        self.speed.setRange(0.0, 1000.0)
        self.speed.setSuffix(" rpm")
        self.speed.setSpecialValueText(T("不填"))
        self.speed.setToolTip(T("这个关节要的最高转速；不填时转速一项待确认"))
        form.addRow(T("末端负载"), self.payload)
        form.addRow(T("安全系数"), self.sf)
        form.addRow(T("转速"), self.speed)
        lay.addLayout(form)
        self.need_label = QtWidgets.QLabel("")
        self.need_label.setWordWrap(True)
        lay.addWidget(self.need_label)
        self.tabs = QtWidgets.QTabWidget()
        self.table = _table(COLUMNS)
        self.tabs.addTab(self.table, T("关节模组"))
        page = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(page)
        pl.setContentsMargins(0, 4, 0, 0)
        self.set_hint = QtWidgets.QLabel("")
        self.set_hint.setWordWrap(True)
        pl.addWidget(self.set_hint)
        self.set_table = _table(SET_COLUMNS)
        pl.addWidget(self.set_table, 1)
        pick = QtWidgets.QHBoxLayout()
        pick.addWidget(QtWidgets.QLabel(T("自己挑")))
        self.motor_box = QtWidgets.QComboBox()
        self.reducer_box = QtWidgets.QComboBox()
        self.motor_box.addItem(T("电机…"), None)
        self.reducer_box.addItem(T("减速器…"), None)
        for c in C.motors(components):
            self.motor_box.addItem(c.get("model", c["id"]), c["id"])
        for c in C.reducers(components):
            self.reducer_box.addItem(c.get("model", c["id"]), c["id"])
        pick.addWidget(self.motor_box, 1)
        pick.addWidget(QtWidgets.QLabel("+"))
        pick.addWidget(self.reducer_box, 1)
        pl.addLayout(pick)
        self.tabs.addTab(page, T("电机 + 减速器"))
        lay.addWidget(self.tabs, 1)
        self.detail = QtWidgets.QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        lay.addWidget(self.detail)
        buttons = QtWidgets.QHBoxLayout()
        self.apply_button = QtWidgets.QPushButton(T("换上"))
        self.restore_button = QtWidgets.QPushButton(T("换回原样"))
        self.restore_button.setEnabled(current is not None)
        close = QtWidgets.QPushButton(T("关闭"))
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.restore_button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        lay.addLayout(buttons)
        self.resize(760, 700)
        self.payload.editingFinished.connect(lambda: self.recompute(need=True))
        self.sf.editingFinished.connect(lambda: self.recompute())
        self.speed.editingFinished.connect(lambda: self.recompute())
        self.table.itemSelectionChanged.connect(lambda: self.show_detail())
        self.set_table.itemSelectionChanged.connect(lambda: self.show_detail())
        self.tabs.currentChanged.connect(lambda *_: self.show_detail())
        self.motor_box.currentIndexChanged.connect(lambda *_: self.judge_pick())
        self.reducer_box.currentIndexChanged.connect(lambda *_: self.judge_pick())
        self.apply_button.clicked.connect(lambda *_: self.apply())
        self.restore_button.clicked.connect(lambda *_: self.do_restore())
        close.clicked.connect(lambda *_: self.reject())
        self.need = None
        self.recompute(need=True)
        if current_set is not None:              # 原来换的是成套：打开第二页、选上那一组
            parts = {c["instance"]: c["component"] for c in current_set["components"]}
            self.tabs.setCurrentIndex(1)
            if not self.select_set(parts):
                self.pick(parts.get("motor"), parts.get("reducer"))
        elif current is not None:
            self.select(current)

    # ------------------------------------------------------------ 计算

    def recompute(self, need: bool = False) -> None:
        if need or self.need is None:
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                self.need = L.need(self.model, self.joint, self.payload.value())
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            self.need_label.setText(tr_block(L.describe(self.need)))
        speed = self.speed.value() or None
        keep = self.selected()
        self.results = [L.judge(self.need, c, self.sf.value(), speed) for c in self.comps]
        self.table.setRowCount(len(self.comps))
        for i, (c, r) in enumerate(zip(self.comps, self.results, strict=True)):
            stall, mass = nominal(c["params"].get("stall_torque_nm")), nominal(c["params"].get("mass_kg"))
            cells = (c.get("model", c["id"]), "" if stall is None else f"{stall:g}", "" if mass is None else f"{mass:g}",
                     T(STATUS_TEXT[r["overall"]]))
            _fill_row(self.table, i, cells, r["overall"])
        self.table.resizeColumnsToContents()
        if keep:
            self.select(keep)
        keep_set = self.selected_set()
        self.recompute_sets(speed)
        if keep_set is not None:
            self.select_set(keep_set["parts"])
        self.show_detail()

    def recompute_sets(self, speed: float | None) -> None:
        rec, tried = C.recommend(self.need, self.all_components, self.sf.value(), speed)
        self.set_hint.setText(T(f"共试了 {tried} 组电机 × 减速器，列出的是没有一项不通过的（最多 {C.TOP} 组）")
                              if rec else T(f"共试了 {tried} 组电机 × 减速器，没有一组能用；可以在下面自己挑一组看为什么"))
        if self.picked is not None:
            m, r = self.picked["parts"].get("motor"), self.picked["parts"].get("reducer")
            self.picked = C.judge_pair(self.need, self.by_id[m], self.by_id[r], self.all_components, self.sf.value(), speed)
        self.sets = rec + ([self.picked] if self.picked is not None else [])
        self.set_table.setRowCount(len(self.sets))
        for i, r in enumerate(self.sets):
            name = r["model"] if i < len(rec) else T(f"自己挑：{r['model']}")
            drive = r["parts"].get("drive")
            cells = (name, "" if drive is None else self.by_id.get(drive, {}).get("model", drive),
                     T("不知道") if r["mass_kg"] is None else f"{r['mass_kg']:.3g}", T(STATUS_TEXT[r["overall"]]))
            _fill_row(self.set_table, i, cells, r["overall"])
        self.set_table.resizeColumnsToContents()

    def pick(self, motor_id: str | None, reducer_id: str | None) -> None:
        """自己挑（测试与恢复用）：设两个下拉菜单，判后选中这一行"""
        for box, cid in ((self.motor_box, motor_id), (self.reducer_box, reducer_id)):
            i = box.findData(cid)
            box.blockSignals(True)
            box.setCurrentIndex(max(i, 0))
            box.blockSignals(False)
        self.judge_pick()

    def judge_pick(self) -> None:
        m, r = self.motor_box.currentData(), self.reducer_box.currentData()
        if m is None or r is None:
            return
        self.picked = C.judge_pair(self.need, self.by_id[m], self.by_id[r], self.all_components, self.sf.value(),
                                   self.speed.value() or None)
        self.recompute_sets(self.speed.value() or None)
        self.set_table.selectRow(len(self.sets) - 1)
        self.show_detail()

    def selected_set(self) -> dict | None:
        rows = self.set_table.selectionModel().selectedRows() if self.set_table.selectionModel() else []
        return self.sets[rows[0].row()] if rows else None

    def select_set(self, parts: dict) -> bool:
        key = (parts.get("motor"), parts.get("reducer"))
        i = next((k for k, r in enumerate(self.sets) if (r["parts"].get("motor"), r["parts"].get("reducer")) == key), None)
        if i is not None:
            self.set_table.selectRow(i)
        return i is not None

    def selected(self) -> str | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        return self.comps[rows[0].row()]["id"] if rows else None

    def select(self, cid: str) -> None:
        i = next((k for k, c in enumerate(self.comps) if c["id"] == cid), None)
        if i is not None:
            self.table.selectRow(i)

    def result_of(self, cid: str) -> dict | None:
        return next((r for c, r in zip(self.comps, self.results, strict=True) if c["id"] == cid), None)

    def show_detail(self) -> None:
        if self.tabs.currentIndex() == 1:
            r = self.selected_set()
            self.apply_button.setEnabled(r is not None and r["system"] is not None)
            self.detail.setText(detail_text(r) if r else T("选一组看 11 项校验细项"))
            return
        cid = self.selected()
        self.apply_button.setEnabled(cid is not None)
        self.detail.setText(detail_text(self.result_of(cid)) if cid else T("选一个关节模组看校验细项"))

    # ------------------------------------------------------------ 按钮

    def apply(self) -> None:
        if self.tabs.currentIndex() == 1:
            r = self.selected_set()
            if r is not None and r["system"] is not None:
                self.chosen_set = r
                self.accept()
            return
        self.chosen = self.selected()
        if self.chosen:
            self.accept()

    def do_restore(self) -> None:
        self.restore = True
        self.accept()
