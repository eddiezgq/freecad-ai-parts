"""“按尺寸生成”夹具元件的对话框（ADR-0164 第 1a 步）：填孔系、尺寸、种类专属参数和材料。
表单整理在 core/fixture_form.py（纯函数），生成经工具宿主调用 generate_fixture_element。
"""

from __future__ import annotations

from PySide import QtWidgets

from assist.i18n import tr as T
from engine.fixture import elements as E
from freecad_addon.core import fixture_form as F


class FixtureDialog(QtWidgets.QDialog):
    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.args: dict | None = None
        self.setWindowTitle(T(f"按尺寸生成：{E.KIND_TEXT[kind]}"))
        lay = QtWidgets.QVBoxLayout(self)

        box = QtWidgets.QGroupBox(T("孔系（按你的元件目录填，程序不猜）"))
        form = QtWidgets.QFormLayout(box)
        self.system: dict[str, QtWidgets.QLineEdit] = {}
        for key, label, need in F.SYSTEM:
            w = QtWidgets.QLineEdit(F.MEMORY.system.get(key, ""))
            w.setPlaceholderText(T("必填" if need else "可不填"))
            self.system[key] = w
            form.addRow(T(label), w)
        lay.addWidget(box)

        box = QtWidgets.QGroupBox(T("尺寸"))
        form = QtWidgets.QFormLayout(box)
        self.dims: dict[str, QtWidgets.QLineEdit] = {}
        for key, label, init in F.DIMENSIONS[kind]:
            w = QtWidgets.QLineEdit(f"{init:g}")
            self.dims[key] = w
            form.addRow(T(label), w)
        self.options: dict[str, QtWidgets.QLineEdit] = {}
        for key, label, need in F.OPTIONS.get(kind, []):
            w = QtWidgets.QLineEdit()
            w.setPlaceholderText(T("必填" if need else "可不填"))
            self.options[key] = w
            form.addRow(T(label), w)
        self.faces: dict[str, QtWidgets.QCheckBox] = {}
        if kind == "base_cube":
            for key, label in F.CUBE_FACES:
                c = QtWidgets.QCheckBox(T(label))
                c.setChecked(key == "top")
                self.faces[key] = c
                form.addRow(T("带孔网的面") if key == "top" else "", c)
        self.material = QtWidgets.QComboBox()
        for key, label in F.MATERIALS:
            self.material.addItem(T(label), key)
        if kind == "base_plate":
            self.material.setCurrentIndex(self.material.findData("cast_iron"))
        form.addRow(T("材料"), self.material)
        lay.addWidget(box)

        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #b00")
        lay.addWidget(self.error)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def build_args(self) -> dict:
        """表单 → generate_fixture_element 入参；填得不对时抛 FormError"""
        return F.tool_args(self.kind, {k: w.text() for k, w in self.dims.items()},
                           {k: w.text() for k, w in self.system.items()}, self.material.currentData(),
                           {k: w.text() for k, w in self.options.items()},
                           [k for k, c in self.faces.items() if c.isChecked()] or None)

    def _ok(self) -> None:
        try:
            self.args = self.build_args()
        except F.FormError as exc:
            self.error.setText(T(str(exc)))
            return
        self.accept()
