"""“换件”对话框（ADR-0142 第 9 节）：模板的一个转动关节换成库里的一体化关节模组。

上面填末端负载、安全系数、转速；中间是这个关节的力矩需求（MuJoCo 按模型质量算）；
下面列库里的关节模组，每个当场显示结论；选中一个看 S1–S4 的需要、能力和理由，点“换上”。
判定用 engine/smart_actuator.check，与选型同一套。
"""

from __future__ import annotations

from PySide import QtCore, QtWidgets

from assist.i18n import tr as T
from assist.i18n import tr_block
from engine.values import nominal
from freecad_addon.core import template_load as L

STATUS_TEXT = {"pass": "通过", "warn": "注意", "unknown": "待确认", "fail": "不通过", "not_applicable": "不适用"}
COLOR = {"pass": "#1b7f3a", "fail": "#b3261e", "unknown": "#6d6d6d", "warn": "#9a6700"}
COLUMNS = ("型号", "堵转力矩 N·m", "质量 kg", "结论")


def actuators(components) -> list[dict]:
    """库里的一体化关节模组，按堵转力矩从小到大（没有数据的排后面）"""
    out = [c for c in components if c.get("category") == "smart_actuator"]
    return sorted(out, key=lambda c: (nominal(c["params"].get("stall_torque_nm")) is None,
                                      nominal(c["params"].get("stall_torque_nm")) or 0.0, c["id"]))


def detail_text(r: dict) -> str:
    """S1–S4 每项一行：结论、需要与能力、理由；最后写需求从哪来"""
    lines = []
    for c in r["checks"]:
        lines.append(f"{c['check']} {T(STATUS_TEXT.get(c['status'], c['status']))}：{tr_block(c.get('message', ''))}")
    lines.append(tr_block(r["note"]))
    return "\n".join(lines)


class SwapDialog(QtWidgets.QDialog):
    def __init__(self, model, joint: str, components, current: str | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(T(f"换件：{joint}"))
        self.model, self.joint = model, joint
        self.comps = actuators(components)
        self.results: list[dict] = []
        self.chosen: str | None = None           # 点了“换上”的零件 id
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
        self.table = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels([T(c) for c in COLUMNS])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 1)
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
        self.resize(640, 560)
        self.payload.editingFinished.connect(lambda: self.recompute(need=True))
        self.sf.editingFinished.connect(lambda: self.recompute())
        self.speed.editingFinished.connect(lambda: self.recompute())
        self.table.itemSelectionChanged.connect(lambda: self.show_detail())
        self.apply_button.clicked.connect(lambda *_: self.apply())
        self.restore_button.clicked.connect(lambda *_: self.do_restore())
        close.clicked.connect(lambda *_: self.reject())
        self.need = None
        self.recompute(need=True)
        if current is not None:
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
            for k, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                if k == 3:
                    from PySide import QtGui

                    item.setForeground(QtGui.QBrush(QtGui.QColor(COLOR.get(r["overall"], "#000000"))))
                self.table.setItem(i, k, item)
        self.table.resizeColumnsToContents()
        if keep:
            self.select(keep)
        self.show_detail()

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
        cid = self.selected()
        self.apply_button.setEnabled(cid is not None)
        self.detail.setText(detail_text(self.result_of(cid)) if cid else T("选一个关节模组看校验细项"))

    # ------------------------------------------------------------ 按钮

    def apply(self) -> None:
        self.chosen = self.selected()
        if self.chosen:
            self.accept()

    def do_restore(self) -> None:
        self.restore = True
        self.accept()
