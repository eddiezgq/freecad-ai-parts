"""“按尺寸生成”结构件的对话框（ADR-0142 第 2 步）：填尺寸、每个端口的孔组（分度圆、矩形或照对接端口），
U 型支架可以直接选一个执行器。表单整理在 core/structural_form.py（纯函数），生成经工具宿主调用 generate_structural。
"""

from __future__ import annotations

from PySide import QtWidgets

from assist.i18n import tr as T
from engine import structural as S
from freecad_addon.core import structural_form as F


class HoleGroup(QtWidgets.QGroupBox):
    """一个端口的孔组"""

    def __init__(self, label: str, mates: list[F.Mate], parent=None):
        super().__init__(T(label), parent)
        lay = QtWidgets.QFormLayout(self)
        self.pattern = QtWidgets.QComboBox()
        for key, text in F.PATTERNS:
            self.pattern.addItem(T(text), key)
        self.fields: dict[str, QtWidgets.QLineEdit] = {}
        self.rows: dict[str, list[str]] = {"circle": ["pcd", "count", "hole", "offset", "center"],
                                            "rect": ["pitch_x", "pitch_y", "hole"], "mate": []}
        lay.addRow(T("孔位"), self.pattern)
        for key, text, hint in (("pcd", "分度圆（mm）", "22"), ("count", "孔数", "8"),
                                ("pitch_x", "孔距 x（mm）", "20"), ("pitch_y", "孔距 y（mm）", "16"),
                                ("hole", "孔径（mm）或螺纹", "2.9 或 M3"), ("offset", "第一个孔的角度（度）", "0"),
                                ("center", "中心孔径（mm）", "可不填")):
            w = QtWidgets.QLineEdit()
            w.setPlaceholderText(T(hint))
            self.fields[key] = w
            lay.addRow(T(text), w)
        self.mate = QtWidgets.QComboBox()
        self.mate.addItem(T("选一个对接端口…"), None)
        for m in mates:
            self.mate.addItem(T(m.label), m.ref)
        lay.addRow(T("对接端口"), self.mate)
        self._layout = lay
        self.pattern.currentIndexChanged.connect(lambda *_: self._show())
        self._show()

    def _show(self) -> None:
        pat = self.pattern.currentData()
        for key, w in self.fields.items():
            on = key in self.rows[pat]
            w.setVisible(on)
            self._layout.labelForField(w).setVisible(on)
        self.mate.setVisible(pat == "mate")
        self._layout.labelForField(self.mate).setVisible(pat == "mate")

    def value(self) -> tuple[str, dict]:
        vals = {k: w.text() for k, w in self.fields.items()}
        vals["mate"] = self.mate.currentData()
        return self.pattern.currentData(), vals

    def set_value(self, pattern: str, **fields) -> None:
        self.pattern.setCurrentIndex(self.pattern.findData(pattern))
        for k, v in fields.items():
            if k == "mate":
                self.mate.setCurrentIndex(self.mate.findData(v))
            else:
                self.fields[k].setText(str(v))


class StructuralDialog(QtWidgets.QDialog):
    def __init__(self, kind: str, components: list[dict], parent=None):
        super().__init__(parent)
        self.kind = kind
        self._components = {c["id"]: c for c in components}
        self.setWindowTitle(T({"link": "生成连杆", "u_bracket": "生成 U 型支架", "flange_plate": "生成法兰盘"}[kind]))
        lay = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.dims: dict[str, QtWidgets.QLineEdit] = {}
        self.actuator = None
        if kind == "u_bracket":
            self.actuator = QtWidgets.QComboBox()
            self.actuator.addItem(T("不按执行器（自己填内距和两侧孔组）"), None)
            for cid, model in F.actuators(components):
                self.actuator.addItem(model, cid)
            self.actuator.setToolTip(T("选一个执行器：内距取它输出与惰轮法兰面的距离，两侧孔组照抄这两个法兰"))
            form.addRow(T("按执行器"), self.actuator)
        for key, label, default in F.DIMENSIONS[kind]:
            w = QtWidgets.QLineEdit(f"{default:g}")
            self.dims[key] = w
            form.addRow(T(label), w)
        self.material = QtWidgets.QComboBox()
        for key, text in F.MATERIALS:
            self.material.addItem(T(text), key)
        form.addRow(T("材料"), self.material)
        self.opposite = None
        if kind == "link":
            self.opposite = QtWidgets.QCheckBox(T("另一端孔组在对面"))
            form.addRow("", self.opposite)
        lay.addLayout(form)
        mates = F.mates(components)
        self.copied = QtWidgets.QLabel("")                  # 按执行器生成时：两侧孔组照抄哪两个法兰
        self.copied.setWordWrap(True)
        self.copied.setVisible(False)
        lay.addWidget(self.copied)
        self.groups: dict[str, HoleGroup] = {}
        for pid, label in F.PORTS[kind]:
            g = HoleGroup(label, mates)
            self.groups[pid] = g
            lay.addWidget(g)
        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #b00020")
        lay.addWidget(self.error)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.Ok).setText(T("生成并放进文档"))
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        if self.actuator is not None:
            self.actuator.currentIndexChanged.connect(lambda *_: self._actuator_changed())
        self.args: dict | None = None
        self._own_inner: str | None = None                  # 选执行器前人填的内距，换回“不按执行器”时还原

    def _actuator_changed(self) -> None:
        cid = self.actuator.currentData()
        own = cid is None
        inner = self.dims["inner_width_mm"]
        inner.setEnabled(own)
        for pid in ("side_a", "side_b"):
            self.groups[pid].setVisible(own)
        self.copied.setVisible(not own)
        if own:
            if self._own_inner is not None:
                inner.setText(self._own_inner)
                self._own_inner = None
            return
        a, b, dist = S.coaxial_flanges(self._components[cid])
        if self._own_inner is None:
            self._own_inner = inner.text()
        inner.setText(f"{dist:g}")
        model = self._components[cid].get("model", cid)
        self.copied.setText(T(f"两侧孔组照抄 {model} 的 {a['id']}、{b['id']}；内距取两个法兰面的距离 {dist:g} mm"))

    def build_args(self) -> dict:
        """表单 → generate_structural 入参；填得不对时抛 FormError"""
        return F.tool_args(self.kind, {k: w.text() for k, w in self.dims.items()},
                           {pid: g.value() for pid, g in self.groups.items()},
                           material=self.material.currentData(),
                           for_actuator=self.actuator.currentData() if self.actuator is not None else None,
                           end_b_opposite=bool(self.opposite and self.opposite.isChecked()))

    def _accept(self) -> None:
        try:
            self.args = self.build_args()
        except F.FormError as exc:
            self.error.setText(T(str(exc)))
            return
        self.accept()
