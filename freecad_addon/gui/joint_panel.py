"""“关节”窗口（ADR-0142 第 7 节三、四）：每个关节一个滑块和数字框，松开才转；全部回零；指定基座；
选中一个已连接的接口标记“转 90°”。都经工具宿主调用 set_joint、set_ground、turn_connection，与 AI 走同一套工具。
"""

from __future__ import annotations

from PySide import QtCore, QtWidgets

from assist.i18n import tr as T
from freecad_addon.gui.host import ToolsHost, get_host

RANGE_DEG = 180


class JointRow(QtWidgets.QWidget):
    """一个关节：名字、滑块（−180°…180°）、数字框"""

    def __init__(self, joint: str, title: str, angle: float, apply, parent=None):
        super().__init__(parent)
        self.joint = joint
        self._apply = apply
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QtWidgets.QLabel(title)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setRange(-RANGE_DEG, RANGE_DEG)
        self.spin = QtWidgets.QDoubleSpinBox()
        self.spin.setRange(-RANGE_DEG, RANGE_DEG)
        self.spin.setDecimals(1)
        self.spin.setSuffix("°")
        lay.addWidget(self.label, 2)
        lay.addWidget(self.slider, 5)
        lay.addWidget(self.spin, 1)
        self.show_angle(angle)
        self.slider.valueChanged.connect(lambda v: self.spin.setValue(float(v)) if self.slider.isSliderDown() else None)
        self.slider.sliderReleased.connect(lambda: self._apply(self.joint, float(self.slider.value())))
        self.spin.editingFinished.connect(lambda: self._apply(self.joint, float(self.spin.value())))

    def show_angle(self, angle: float) -> None:
        for w in (self.slider, self.spin):
            w.blockSignals(True)
        self.slider.setValue(round(angle))
        self.spin.setValue(angle)
        for w in (self.slider, self.spin):
            w.blockSignals(False)


class JointPanel(QtWidgets.QDockWidget):
    done = QtCore.Signal(object)       # 后台线程中工具调用完成后，排队回到界面线程
    scene = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget | None = None, host: ToolsHost | None = None):
        super().__init__(T("关节"), parent)
        self.setObjectName("FapJointPanel")
        self.host = host or get_host()
        self.rows: dict[str, JointRow] = {}
        body = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(body)
        self.hint = QtWidgets.QLabel(T("关节执行器的舵盘接上东西后出现在这里。拖滑块、松开才转；角度从接上时算起。"))
        self.hint.setWordWrap(True)
        self.list = QtWidgets.QVBoxLayout()
        self.zero_button = QtWidgets.QPushButton(T("全部回零"))
        ground = QtWidgets.QHBoxLayout()
        self.ground = QtWidgets.QComboBox()
        self.ground.setToolTip(T("转关节、转连接时不动的那一件；默认是第一个放进来的零件"))
        ground.addWidget(QtWidgets.QLabel(T("基座")))
        ground.addWidget(self.ground, 1)
        self.turn_button = QtWidgets.QPushButton(T("转 90°"))
        self.turn_button.setToolTip(T("在 3D 视图里选一个已连接的接口标记：绕这对接口的轴把不含基座的一侧转 90°"
                                      "（安装面孔位横竖颠倒时用）"))
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.hint)
        lay.addLayout(self.list)
        lay.addWidget(self.zero_button)
        lay.addLayout(ground)
        lay.addWidget(self.turn_button)
        lay.addWidget(self.status)
        lay.addStretch(1)
        self.setWidget(body)
        self.zero_button.clicked.connect(lambda *_: self.zero_all())
        self.turn_button.clicked.connect(lambda *_: self.turn_selected())
        self.ground.activated.connect(lambda *_: self.set_ground(self.ground.currentData()))
        self.done.connect(self._done, QtCore.Qt.QueuedConnection)
        self.scene.connect(self.refresh, QtCore.Qt.QueuedConnection)
        self.host.listeners.append(self._on_tool)
        self.refresh()

    # ------------------------------------------------------------ 显示

    def _on_tool(self, name: str, info: dict) -> None:
        if isinstance((info.get("result") or {}).get("layout"), dict):
            self.scene.emit()

    def refresh(self) -> None:
        layout = self.host.layout
        joints = layout.get("joints") or {}
        models = {i["instance"]: (self.host.lookup(i["component"]) or {}).get("model", i["component"])
                  for i in layout.get("instances", [])}
        for name in [n for n in self.rows if n not in joints]:
            row = self.rows.pop(name)
            self.list.removeWidget(row)
            row.deleteLater()
        for name, angle in joints.items():
            if name in self.rows:
                self.rows[name].show_angle(float(angle))
            else:
                self.rows[name] = JointRow(name, f"{name}（{models.get(name, '')}）", float(angle), self.set_joint)
                self.list.addWidget(self.rows[name])
        self.zero_button.setEnabled(bool(joints))
        self.ground.blockSignals(True)
        self.ground.clear()
        for name in sorted(models):
            self.ground.addItem(f"{name}（{models[name]}）", name)
        idx = self.ground.findData(layout.get("ground"))
        self.ground.setCurrentIndex(max(idx, 0))
        self.ground.blockSignals(False)

    # ------------------------------------------------------------ 动作

    def _call(self, tool: str, args: dict, what: str) -> None:
        """what：做什么（已翻译），用在状态行里"""
        self.status.setText(T(f"正在{what} …"))
        self.host.call_in_background(tool, args, lambda out: self.done.emit((what, out)))

    def set_joint(self, joint: str, angle: float) -> None:
        self._call("set_joint", {"instance": joint, "angle_deg": angle}, T(f"把 {joint} 转到 {angle:g}°"))

    def zero_all(self) -> None:
        for name, row in self.rows.items():
            if row.spin.value():
                self.set_joint(name, 0.0)

    def set_ground(self, instance: str | None) -> None:
        if instance:
            self._call("set_ground", {"instance": instance}, T(f"把 {instance} 设为基座"))

    def turn_selected(self, ref: str | None = None) -> bool:
        if ref is None:
            from freecad_addon.gui.check_panel import PortConnector

            refs = PortConnector.selected_refs()
            ref = refs[0] if len(refs) == 1 else None
        partner = next((c["b"] if c["a"] == ref else c["a"] for c in self.host.layout.get("connections", [])
                        if ref in (c["a"], c["b"])), None) if ref else None
        if partner is None:
            self.status.setText(T("请在 3D 视图里选一个已连接的接口标记，再点“转 90°”"))
            return False
        self._call("turn_connection", {"a": ref, "b": partner, "angle_deg": 90.0}, T(f"绕 {ref} 转 90°"))
        return True

    def _done(self, item) -> None:
        what, out = item
        if isinstance(out, Exception) or out.is_error:
            text = str(out) if isinstance(out, Exception) else "；".join(out.texts)
            self.status.setText(T(f"没有{what}：{text}"))
        else:
            self.status.setText(T(f"已{what}"))
        self.refresh()

    def closeEvent(self, event) -> None:
        if self._on_tool in self.host.listeners:
            self.host.listeners.remove(self._on_tool)
        super().closeEvent(event)
