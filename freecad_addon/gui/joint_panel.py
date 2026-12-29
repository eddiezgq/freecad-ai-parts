"""“关节”窗口（ADR-0142 第 7 节三、四）：每个关节一个滑块和数字框，松开才转；全部回零；指定基座；
选中一个已连接的接口标记“转 90°”。都经工具宿主调用 set_joint、set_ground、turn_connection，与 AI 走同一套工具。

下面一段“模板关节”（ADR-0142 第 8 节五）：放进文档的开源整机模板，每个转动、移动关节一行，范围按模型的关节限位，
没有限位的按 ±180° / ±500 mm；“回到初始姿态”。位置由 MuJoCo 算，直接在界面线程里改（不经工具宿主）。
转动关节每行有“换件”（第 9 节）：换成库里的关节模组，行下面显示型号和结论；转关节后按新姿态重新判。
打开存过的文档（第 10 节）：模板接回后照常列出；本机没有模型缓存的显示“重新下载”，点了才联网。
"""

from __future__ import annotations

import math

from PySide import QtCore, QtWidgets

from assist.i18n import tr as T
from freecad_addon.gui.host import ToolsHost, get_host

RANGE_DEG = 180


RANGE_MM = 500


class JointRow(QtWidgets.QWidget):
    """一个关节：名字、滑块（缺省 −180°…180°）、数字框"""

    def __init__(self, joint: str, title: str, angle: float, apply, parent=None,
                 lo: float = -RANGE_DEG, hi: float = RANGE_DEG, suffix: str = "°"):
        super().__init__(parent)
        self.joint = joint
        self._apply = apply
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QtWidgets.QLabel(title)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setRange(math.floor(lo), math.ceil(hi))
        self.spin = QtWidgets.QDoubleSpinBox()
        self.spin.setRange(lo, hi)
        self.spin.setDecimals(1)
        self.spin.setSuffix(suffix)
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
    downloaded = QtCore.Signal(object)  # 重新下载模板完成（第 10 节）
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
        # 模板关节（ADR-0142 第 8 节五）
        self.tpl_box = QtWidgets.QGroupBox(T("模板关节"))
        tl = QtWidgets.QVBoxLayout(self.tpl_box)
        self.tpl = QtWidgets.QComboBox()
        self.tpl.setToolTip(T("放进文档的开源整机模板；关节范围按模型的限位"))
        self.tpl_list = QtWidgets.QVBoxLayout()
        self.tpl_rest = QtWidgets.QPushButton(T("回到初始姿态"))
        self.tpl_rest.setToolTip(T("模型带的初始姿态（关键帧，一般是 home）；没有就全零"))
        self.tpl_asm = QtWidgets.QPushButton(T("转成装配体（做动力学）"))
        self.tpl_asm.setToolTip(T("按现在的姿态建 FreeCAD 装配体：每个连杆一个零件、每个关节一个运动副，"
                                  "质量、质心、惯量按模型文件（MJCF）给的，夹爪两指联动；之后在“装配体多体动力学”里加负载、接触、计算"))
        self.tpl_rows: dict[str, JointRow] = {}
        self.tpl_boxes: dict[str, QtWidgets.QWidget] = {}
        self.tpl_swap_buttons: dict[str, QtWidgets.QPushButton] = {}
        self.tpl_verdicts: dict[str, QtWidgets.QLabel] = {}
        self.tpl_stale = QtWidgets.QLabel("")
        self.tpl_stale.setWordWrap(True)
        self.tpl_stale.setVisible(False)
        self.tpl_download = QtWidgets.QPushButton(T("重新下载"))
        self.tpl_download.setToolTip(T("按固定提交从原仓库下载这台模板的模型文件到本机缓存，下完接着用"))
        self.tpl_download.setVisible(False)
        tl.addWidget(self.tpl)
        tl.addWidget(self.tpl_stale)
        tl.addWidget(self.tpl_download)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QtWidgets.QWidget()
        inner.setLayout(self.tpl_list)
        scroll.setWidget(inner)
        tl.addWidget(scroll, 1)
        tl.addWidget(self.tpl_rest)
        tl.addWidget(self.tpl_asm)
        self.tpl_box.setVisible(False)
        lay.addWidget(self.hint)
        lay.addLayout(self.list)
        lay.addWidget(self.zero_button)
        lay.addLayout(ground)
        lay.addWidget(self.turn_button)
        lay.addWidget(self.status)
        lay.addWidget(self.tpl_box, 1)
        lay.addStretch(0)
        outer = QtWidgets.QScrollArea()            # 模板关节多（WidowX 8 个）时窗口不能超出屏幕：整体可滚动（0.7.3 录屏查出）
        outer.setWidgetResizable(True)
        outer.setWidget(body)
        self.setWidget(outer)
        self.zero_button.clicked.connect(lambda *_: self.zero_all())
        self.turn_button.clicked.connect(lambda *_: self.turn_selected())
        self.ground.activated.connect(lambda *_: self.set_ground(self.ground.currentData()))
        self.done.connect(self._done, QtCore.Qt.QueuedConnection)
        self.scene.connect(self.refresh, QtCore.Qt.QueuedConnection)
        self.host.listeners.append(self._on_tool)
        self.tpl.currentIndexChanged.connect(lambda *_: self._tpl_rows())
        self.tpl_rest.clicked.connect(lambda *_: self.template_rest())
        self.tpl_asm.clicked.connect(lambda *_: self.template_to_assembly())
        self.tpl_download.clicked.connect(lambda *_: self.redownload())
        self.downloaded.connect(self._downloaded, QtCore.Qt.QueuedConnection)
        from freecad_addon.fc import template_doc

        template_doc.LISTENERS.append(self.templates_changed)
        self.refresh()
        self.refresh_templates()

    # ------------------------------------------------------------ 显示

    def _on_tool(self, name: str, info: dict) -> None:
        if isinstance((info.get("result") or {}).get("layout"), dict):
            self.scene.emit()

    def relang(self) -> None:
        self._show_verdicts()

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
                self.rows[name] = JointRow(name, T(f"{name}（{T(models.get(name, ''))}）"), float(angle), self.set_joint)
                self.list.addWidget(self.rows[name])
        self.zero_button.setEnabled(bool(joints))
        self.ground.blockSignals(True)
        self.ground.clear()
        for name in sorted(models):
            self.ground.addItem(T(f"{name}（{T(models[name])}）"), name)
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

    # ------------------------------------------------------------ 模板关节（ADR-0142 第 8 节五）

    def templates_changed(self) -> None:
        self.refresh_templates()

    def refresh_templates(self, select: tuple[str, str] | None = None) -> None:
        import FreeCAD

        from freecad_addon.fc import template_doc

        keep = select or self.tpl.currentData()
        alive = template_doc.placed() + template_doc.stale()
        self.tpl.blockSignals(True)
        self.tpl.clear()
        for d, g in alive:
            self.tpl.addItem(FreeCAD.getDocument(d).getObject(g).Label, (d, g))
        idx = self.tpl.findData(keep) if keep else -1
        self.tpl.setCurrentIndex(idx if idx >= 0 else self.tpl.count() - 1)
        self.tpl.blockSignals(False)
        self.tpl_box.setVisible(bool(alive))
        self._tpl_rows()

    def current_template(self):
        key = self.tpl.currentData()
        if not key:
            return None, None
        from freecad_addon.fc import template_doc

        return key, template_doc.PLACED.get(tuple(key))

    def _tpl_rows(self) -> None:
        for box in self.tpl_boxes.values():
            self.tpl_list.removeWidget(box)
            box.hide()                       # 删除要等事件循环；先藏起来，免得旧行和新行叠在一起
            box.deleteLater()
        self.tpl_rows, self.tpl_boxes, self.tpl_swap_buttons, self.tpl_verdicts = {}, {}, {}, {}
        key, model = self.current_template()
        self._show_stale(key)
        self.tpl_rest.setEnabled(model is not None)
        if model is None:
            return
        angles = model.angles()
        for j in model.joints:
            span = RANGE_DEG if j.kind == "hinge" else RANGE_MM
            lo, hi = (j.lower, j.upper) if j.lower is not None else (-span, span)
            row = JointRow(j.name, j.name, angles[j.name], self.set_template_joint, lo=lo, hi=hi, suffix=j.unit)
            box = QtWidgets.QWidget()
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(0)
            line = QtWidgets.QHBoxLayout()
            line.addWidget(row, 1)
            if j.kind == "hinge":
                b = QtWidgets.QPushButton(T("换件"))
                b.setToolTip(T("换成库里的关节模组，当场按这个关节的重力力矩校验"))
                b.clicked.connect(lambda *_, n=j.name: self.open_swap(n))
                line.addWidget(b)
                self.tpl_swap_buttons[j.name] = b
                v = QtWidgets.QLabel("")
                v.setWordWrap(True)
                v.setVisible(False)
                self.tpl_verdicts[j.name] = v
            bl.addLayout(line)
            if j.name in self.tpl_verdicts:
                bl.addWidget(self.tpl_verdicts[j.name])
            self.tpl_rows[j.name] = row
            self.tpl_boxes[j.name] = box
            self.tpl_list.addWidget(box)
        from freecad_addon.fc import template_doc

        if any(r.get("result") is None for r in template_doc.SWAPS.get(tuple(key), {}).values()):
            self._judge_swaps()              # 刚打开的文档：换件结论重算（第 10 节）
        else:
            self._show_verdicts()

    def _show_stale(self, key) -> None:
        """恢复不了的模板：说明原因；缓存没有的给“重新下载”（第 10 节）"""
        from freecad_addon.fc import template_doc

        st = template_doc.STALE.get(tuple(key)) if key else None
        self.tpl_stale.setVisible(st is not None)
        self.tpl_download.setVisible(st is not None and st["reason"] == "no_cache")
        if st is None:
            return
        self.tpl_stale.setText(T("这台模板的模型文件不在本机，转关节、换件要先重新下载；外形不受影响")
                               if st["reason"] == "no_cache" else
                               T(f"这台模板（{st['id']}）已不在模板库里，只保留外形，不能转关节、换件"))

    def redownload(self, **kw) -> bool:
        """后台下载这台模板的模型（kw 传给 template_fetch.download，测试用假的取文件函数），完了接上"""
        import threading

        from freecad_addon.fc import template_doc

        key = self.tpl.currentData()
        st = template_doc.STALE.get(tuple(key)) if key else None
        if st is None or st["template"] is None:
            return False
        self.tpl_download.setEnabled(False)
        self.status.setText(T("正在下载模板的模型文件 …"))

        def work():
            from freecad_addon.core import template_fetch
            from freecad_addon.core.template_model import TemplateModel

            try:
                self.downloaded.emit((key, TemplateModel(template_fetch.download(st["template"], **kw))))
            except Exception as exc:  # noqa: BLE001 —— 网络、模型读不了：写在状态行
                self.downloaded.emit((key, exc))

        threading.Thread(target=work, daemon=True).start()
        return True

    def _downloaded(self, item) -> None:
        import FreeCAD

        from freecad_addon.fc import template_doc

        key, model = item
        self.tpl_download.setEnabled(True)
        if isinstance(model, Exception):
            self.status.setText(T(f"没有下载成：{model}"))
            return
        doc = FreeCAD.getDocument(key[0])
        template_doc._attach(doc, doc.getObject(key[1]), model)
        self.refresh_templates(select=tuple(key))
        self.status.setText(T("模型文件已下载，模板可以接着用"))

    # ------------------------------------------------------------ 换件（ADR-0142 第 9 节）

    def open_swap(self, joint: str) -> None:
        import FreeCAD

        from freecad_addon.fc import template_doc
        from freecad_addon.gui.template_swap import SwapDialog

        key, model = self.current_template()
        if model is None:
            return
        rec = template_doc.record(FreeCAD.getDocument(key[0]), key[1], joint)
        dlg = SwapDialog(model, joint, self.host.library().all(), rec["component"] if rec else None, self,
                         current_set=rec["set"]["system"] if rec and rec.get("set") else None)
        if rec:
            st = rec["settings"]
            dlg.payload.setValue(st.get("payload_kg", 0.0))
            dlg.sf.setValue(st.get("safety_factor", 1.2))
            dlg.speed.setValue(st.get("speed_rpm") or 0.0)
            dlg.recompute(need=True)
        if not dlg.exec_():
            return
        if dlg.restore:
            self.unswap_joint(joint)
        elif dlg.chosen_set:
            self.swap_set(joint, dlg.chosen_set["system"], dlg.payload.value(), dlg.sf.value(),
                          dlg.speed.value() or None)
        elif dlg.chosen:
            self.swap_joint(joint, dlg.chosen, dlg.payload.value(), dlg.sf.value(), dlg.speed.value() or None)

    def swap_joint(self, joint: str, component_id: str, payload_kg: float = 0.0, safety_factor: float = 1.2,
                   speed_rpm: float | None = None) -> dict | None:
        """换上并判；返回校验结果（engine/smart_actuator.check 的格式加需求说明）"""
        import FreeCAD

        from freecad_addon.fc import template_doc

        key, model = self.current_template()
        comp = self.host.lookup(component_id)
        if model is None or comp is None:
            return None
        settings = {"payload_kg": payload_kg, "safety_factor": safety_factor, "speed_rpm": speed_rpm}
        shown = template_doc.swap(FreeCAD.getDocument(key[0]), key[1], joint, comp, settings)
        self._judge_swaps()
        name = comp.get("model", comp["id"])
        self.status.setText(T(f"已把模板关节 {joint} 换成 {name}") if shown else
                            T(f"已把模板关节 {joint} 换成 {name}（库里没有它输出端口的位置，3D 里不放，只做校验）"))
        return template_doc.record(FreeCAD.getDocument(key[0]), key[1], joint)["result"]

    def swap_set(self, joint: str, system: dict, payload_kg: float = 0.0, safety_factor: float = 1.2,
                 speed_rpm: float | None = None) -> dict | None:
        """换上“伺服电机 + 减速器”成套（ADR-0142 第 11 节）并判；返回 template_combo 的结论"""
        import FreeCAD

        from freecad_addon.core import template_combo as C
        from freecad_addon.fc import template_doc

        key, model = self.current_template()
        if model is None:
            return None
        comps, missing = C.regenerate(system, self.host.lookup)
        if missing:
            self.status.setText(T(f"零件库里没有这个零件（{'、'.join(missing)}），换不上"))
            return None
        settings = {"payload_kg": payload_kg, "safety_factor": safety_factor, "speed_rpm": speed_rpm}
        doc = FreeCAD.getDocument(key[0])
        shown = template_doc.swap_combo(doc, key[1], joint, system, comps.get, settings)
        self._judge_swaps()
        rec = template_doc.record(doc, key[1], joint)
        name = rec["result"]["model"]
        self.status.setText(T(f"已把模板关节 {joint} 换成 {name}") if shown else
                            T(f"已把模板关节 {joint} 换成 {name}（库里没有它输出端口的位置，3D 里不放，只做校验）"))
        return rec["result"]

    def unswap_joint(self, joint: str) -> bool:
        import FreeCAD

        from freecad_addon.fc import template_doc

        key, model = self.current_template()
        if model is None:
            return False
        done = template_doc.unswap(FreeCAD.getDocument(key[0]), key[1], joint)
        if done:
            self.status.setText(T(f"模板关节 {joint} 已换回原样"))
        self._show_verdicts()
        return done

    def _judge_swaps(self) -> None:
        """换上的关节按当前姿态重新判（连续需求跟姿态变）"""
        import FreeCAD

        from freecad_addon.core import template_load as L
        from freecad_addon.fc import template_doc

        key, model = self.current_template()
        if model is None:
            return
        doc = FreeCAD.getDocument(key[0])
        for joint in template_doc.swaps(doc, key[1]):
            rec = template_doc.record(doc, key[1], joint)
            st = rec["settings"]
            if rec.get("set"):                # 电机 + 减速器成套（第 11 节）：零件找不到的 judge_saved 给待确认
                from freecad_addon.core import template_combo as C

                n = L.need(model, joint, st.get("payload_kg", 0.0))
                rec["result"] = C.judge_saved(n, rec["set"]["system"], self.host.lookup, st.get("safety_factor", 1.2),
                                              st.get("speed_rpm"))
                continue
            comp = self.host.lookup(rec["component"])
            if comp is None:                 # 零件库里已经没有：待确认，不判通过（第 10 节）
                rec["result"] = {"overall": "unknown", "checks": [], "model": rec["component"],
                                 "note": f"零件库里没有这个零件（{rec['component']}），结论待确认"}
                continue
            st = rec["settings"]
            n = L.need(model, joint, st.get("payload_kg", 0.0))
            rec["result"] = L.judge(n, comp, st.get("safety_factor", 1.2), st.get("speed_rpm"))
            rec["result"]["model"] = comp.get("model", comp["id"])
        self._show_verdicts()

    def _show_verdicts(self) -> None:
        from freecad_addon.fc import template_doc
        from freecad_addon.gui.template_swap import COLOR, STATUS_TEXT, detail_text

        key, _ = self.current_template()
        recs = {} if key is None else template_doc.SWAPS.get(tuple(key), {})
        for joint, label in self.tpl_verdicts.items():
            rec = recs.get(joint)
            r = rec and rec.get("result")
            label.setVisible(bool(r))
            if r:
                st = r["overall"]
                label.setText(f"<span style='color:{COLOR.get(st, '#000')}'>■</span> "
                              + T(f"换成 {r['model']}：{T(STATUS_TEXT[st])}"))
                label.setToolTip(detail_text(r))

    def set_template_joint(self, joint: str, value: float) -> None:
        import FreeCAD

        from freecad_addon.fc import template_doc

        key, model = self.current_template()
        if model is None:
            return
        angles = template_doc.set_joints(FreeCAD.getDocument(key[0]), key[1], {joint: value})
        self.tpl_rows[joint].show_angle(angles[joint])
        self._judge_swaps()
        unit = next(j.unit for j in model.joints if j.name == joint)
        self.status.setText(T(f"已把模板关节 {joint} 转到 {angles[joint]:.1f}{unit}"))

    def template_rest(self) -> None:
        import FreeCAD

        from freecad_addon.fc import template_doc

        key, model = self.current_template()
        if model is None:
            return
        angles = template_doc.reset(FreeCAD.getDocument(key[0]), key[1])
        for name, row in self.tpl_rows.items():
            row.show_angle(angles[name])
        self._judge_swaps()
        self.status.setText(T("模板回到初始姿态"))

    def template_to_assembly(self):
        """当前模板 → 装配体（问渠 CAD 0.7.3 工业演示）；返回装配体对象，失败返回 None 并在状态栏说明"""
        import FreeCAD

        from freecad_addon.fc import template_assembly

        key, model = self.current_template()
        if model is None:
            return None
        try:
            asm = template_assembly.to_assembly(FreeCAD.getDocument(key[0]), key[1])
        except Exception as exc:  # noqa: BLE001 — 交给状态栏
            self.status.setText(T(f"没有转成装配体：{exc}"))
            return None
        n = sum(1 for o in asm.Group if o.TypeId == "Part::Feature")
        self.status.setText(T(f"已转成装配体“{asm.Label}”（{n} 个零件）：在“装配体多体动力学”里点“用当前文档”就能算"))
        return asm

    def closeEvent(self, event) -> None:
        if self._on_tool in self.host.listeners:
            self.host.listeners.remove(self._on_tool)
        from freecad_addon.fc import template_doc

        if self.templates_changed in template_doc.LISTENERS:
            template_doc.LISTENERS.remove(self.templates_changed)
        super().closeEvent(event)
