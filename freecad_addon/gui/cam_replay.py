"""问渠CAM 回放条与程序窗口（ADR-0106 Q2 第 5、6 步）。

视图下方停靠一个窗口：左边是程序（当前行高亮，点一行跳到那一段），右边是回放控制——播放 / 暂停、单步前后、速度、
时间轴（检查清单里带行号的问题在时间轴上标红，点一下跳过去）、事件列表。视图里画：刀具（铣刀圆柱 / 车刀刀尖小球）、
当前这一段（红线）、在制毛坯（铣：三向 dexel 重建的三维实体，ADR-0315；车：回转面）。算完以后还能切到“色差”：在制毛坯（铣：三维实体，ADR-0316）按与零件的偏差上色（过切红、
合格绿、残留蓝），旁边一条色标。点视图里工序的刀路，程序窗口跳到最近的那一行。
勾“整机”（ADR-0152）：整台机床跟着程序动——机床部件、夹具、在制毛坯与零件、刀具（刃、杆、柄）按整机仿真逆解的各轴位置画，
画的就是查碰撞的那一套；下面一行轴读数（近行程头黄、超程红），这一段撞到的部件标红。
"""

from __future__ import annotations

import json

import FreeCAD
import FreeCADGui
import numpy as np

from assist.i18n import tr as T
from assist.i18n import tr_name as N
from freecad_addon.fc import cam_objects as CO
from freecad_addon.gui.cam_dialog import shown_gcode

_DOCK = None
SPEEDS = (1, 5, 20, 100)


def _coin():
    from pivy import coin

    return coin


DEPTH_TOP = (0.68, 0.71, 0.76)      # 毛坯顶面（ADR-0187）
DEPTH_DEEP = (0.10, 0.32, 0.68)     # 最深处

class Timeline:
    """时间轴：一条横条，红色竖线是事件，蓝色三角是当前时间；点哪里跳到哪里"""

    def __init__(self, owner):
        from PySide import QtCore, QtGui, QtWidgets

        outer = self

        class W(QtWidgets.QWidget):
            def paintEvent(self, _e):
                p = QtGui.QPainter(self)
                w, h = self.width(), self.height()
                p.fillRect(4, h // 2 - 3, w - 8, 6, QtGui.QColor("#cfd8dc"))
                dur = max(owner.rp.duration, 1e-9) if owner.rp else 1.0
                if owner.rp:
                    for e in owner.rp.events:
                        x = 4 + (w - 8) * owner.rp.frames[e["i"]]["t0"] / dur
                        p.setPen(QtGui.QPen(QtGui.QColor("#c62828" if e["level"] == "error" else "#ef6c00"), 2))
                        p.drawLine(int(x), 2, int(x), h - 2)
                x = 4 + (w - 8) * owner.t / dur
                p.setBrush(QtGui.QColor("#1565c0"))
                p.setPen(QtCore.Qt.NoPen)
                p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(int(x) - 6, 0), QtCore.QPoint(int(x) + 6, 0), QtCore.QPoint(int(x), 10)]))
                p.end()

            def mousePressEvent(self, e):
                outer._click(e.pos().x())

            def mouseMoveEvent(self, e):
                outer._click(e.pos().x())

        self.owner = owner
        self.w = W()
        self.w.setMinimumHeight(22)

    def _click(self, x):
        if not self.owner.rp:
            return
        w = max(self.w.width() - 8, 1)
        self.owner.seek(max(0.0, min(1.0, (x - 4) / w)) * self.owner.rp.duration)


class ReplayDock:
    def __init__(self, job):
        from PySide import QtCore, QtWidgets

        self.job = job
        self.items = json.loads(job.Replay or "[]") if hasattr(job, "Replay") else []
        self.rp = None
        self.t = 0.0
        self.speed = 1
        self.frame = -1
        self.mode = "stock"                         # stock / deviation
        self._root = None
        self.mv = None                              # 整机运动回放（ADR-0152）
        self._mroot = None
        self._hidden: list = []
        self._last_mesh = None
        self._view = None
        self._dev_view = None                       # 色差画面的网格与读数（点选、换色标用；ADR-0317）
        self._dev_tol = None                        # 色标公差（mm），默认作业的比对公差
        self._pick_cb = None
        self._mark_sw = None
        self.dock = QtWidgets.QDockWidget(T("回放与程序"))
        self.dock.setObjectName("WqCamReplay")
        body = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(body)
        self.code = QtWidgets.QPlainTextEdit()
        self.code.setReadOnly(True)
        self.code.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        self.code.cursorPositionChanged.connect(self._code_clicked)
        lay.addWidget(self.code, 3)
        right = QtWidgets.QVBoxLayout()
        row = QtWidgets.QHBoxLayout()
        self.prog = QtWidgets.QComboBox()
        self.prog.addItems([T(it["title"]) for it in self.items])
        self.prog.currentIndexChanged.connect(self.load)
        row.addWidget(self.prog, 2)
        self.btn_prev = QtWidgets.QPushButton("⏮")
        self.btn_play = QtWidgets.QPushButton("▶")
        self.btn_next = QtWidgets.QPushButton("⏭")
        for b, tip in ((self.btn_prev, "上一段"), (self.btn_play, "播放 / 暂停"), (self.btn_next, "下一段")):
            b.setToolTip(T(tip))
            b.setFixedWidth(36)
            row.addWidget(b)
        self.btn_prev.clicked.connect(lambda: self.step(-1))
        self.btn_next.clicked.connect(lambda: self.step(1))
        self.btn_play.clicked.connect(self.toggle)
        self.spd = QtWidgets.QComboBox()
        self.spd.addItems([f"{s}×" for s in SPEEDS])
        self.spd.currentIndexChanged.connect(lambda i: setattr(self, "speed", SPEEDS[i]))
        row.addWidget(self.spd)
        self.dev = QtWidgets.QCheckBox(T("色差"))
        self.dev.setToolTip(T("在制毛坯按与零件的偏差上色：过切红、合格绿、残留蓝"))
        self.dev.toggled.connect(self._toggle_dev)
        row.addWidget(self.dev)
        self.mach = QtWidgets.QCheckBox(T("整机画面"))
        self.mach.setToolTip(T("整台机床跟着程序动：工作台怎么转、主轴头怎么走、哪个部件撞了，看得见（画的就是整机仿真查碰撞的那一套）"))
        self.mach.toggled.connect(self._toggle_machine)
        row.addWidget(self.mach)
        right.addLayout(row)
        self.timeline = Timeline(self)
        right.addWidget(self.timeline.w)
        self.time_label = QtWidgets.QLabel()
        right.addWidget(self.time_label)
        self.axes_label = QtWidgets.QLabel()
        self.axes_label.setTextFormat(QtCore.Qt.RichText)
        self.axes_label.setVisible(False)
        right.addWidget(self.axes_label)
        self.legend = QtWidgets.QLabel()
        self.legend.setTextFormat(QtCore.Qt.RichText)
        self.legend.setVisible(False)
        right.addWidget(self.legend)
        # 色标公差、点选读数（ADR-0317）
        self.dev_row = QtWidgets.QWidget()
        drow = QtWidgets.QHBoxLayout(self.dev_row)
        drow.setContentsMargins(0, 0, 0, 0)
        drow.addWidget(QtWidgets.QLabel(T("色标公差")))
        self.dev_tol = QtWidgets.QDoubleSpinBox()
        self.dev_tol.setRange(0.001, 10.0)
        self.dev_tol.setDecimals(3)
        self.dev_tol.setSingleStep(0.005)
        self.dev_tol.setSuffix(" mm")
        self.dev_tol.setToolTip(T("色标分档的基准：公差内绿，1–2 倍、2–5 倍、5 倍以上各一档颜色；只改颜色，不重算偏差"))
        self.dev_tol.valueChanged.connect(self._set_dev_tol)
        drow.addWidget(self.dev_tol)
        drow.addWidget(QtWidgets.QLabel(T("在视图里点毛坯表面读偏差")))
        drow.addStretch(1)
        self.dev_row.setVisible(False)
        right.addWidget(self.dev_row)
        self.pick_label = QtWidgets.QLabel()
        self.pick_label.setVisible(False)
        right.addWidget(self.pick_label)
        # 剖切与测量（ADR-0240）
        srow = QtWidgets.QHBoxLayout()
        self.sec_axis = QtWidgets.QComboBox()
        self.sec_axis.addItems([T("不剖切"), T("X 剖面"), T("Y 剖面"), T("Z 剖面")])
        self.sec_axis.setToolTip(T("用垂直于 X / Y / Z 轴的平面剖开当前的在制毛坯：视图里画出剖面边界，下面写出剖面面积、比零件多留多少、过切多少"))
        self.sec_pos = QtWidgets.QDoubleSpinBox()
        self.sec_pos.setRange(-100000.0, 100000.0)
        self.sec_pos.setDecimals(2)
        self.sec_pos.setSuffix(" mm")
        self.sec_pos.setToolTip(T("剖切平面的位置（程序坐标）"))
        self.px, self.py = QtWidgets.QDoubleSpinBox(), QtWidgets.QDoubleSpinBox()
        for w, t in ((self.px, "X"), (self.py, "Y")):
            w.setRange(-100000.0, 100000.0)
            w.setDecimals(2)
            w.setPrefix(t + " ")
        self.btn_probe = QtWidgets.QPushButton(T("竖直量"))
        self.btn_probe.setToolTip(T("在程序坐标 (X, Y) 处竖直量在制毛坯：有料的高度段、厚度，与零件比还留多少"))
        for w in (self.sec_axis, self.sec_pos, self.px, self.py, self.btn_probe):
            srow.addWidget(w)
        self.sec_axis.currentIndexChanged.connect(lambda _i: self._draw_section())
        self.sec_pos.editingFinished.connect(self._draw_section)
        self.btn_probe.clicked.connect(self._show_probe)
        right.addLayout(srow)
        self.sec_label = QtWidgets.QLabel()
        self.sec_label.setWordWrap(True)
        right.addWidget(self.sec_label)
        self._part_dx = None
        self.events = QtWidgets.QListWidget()
        self.events.itemClicked.connect(self._event_clicked)
        right.addWidget(self.events, 1)
        lay.addLayout(right, 2)
        self.dock.setWidget(body)
        self.timer = QtCore.QTimer()
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self.load(0)

    # ---- 数据
    def load(self, idx):
        from analysis.cam import machines
        from analysis.cam import replay as R

        self.pause()
        if not self.items:
            self.code.setPlainText(T("还没有回放数据：先在作业面板里“计算并检查”"))
            return
        it = self.items[max(0, idx)]
        mach = machines.get(self.job.Machine)
        self.side = it.get("side", "")
        self.rp = R.Replay(it.get("gcode"), mach, CO.replay_input(self.job, it["replay_in"]), it.get("checks"))   # 毛坯模型（ADR-0321）
        self._machine_off()
        self.mv = None
        self._m_in = it["replay_in"].get("machine")
        if not self._m_in:
            self.mach.setEnabled(False)
            self.mach.setToolTip(T("这次计算没有整机仿真的数据：在作业面板里重新“计算并检查”一次"))
        else:
            self.mach.setEnabled(True)
        self.code.setPlainText(shown_gcode({"gcode": self.rp.gcode}))     # 英文界面只换注释，行数不变，高亮照原行号
        self.events.clear()
        for e in self.rp.events:
            self.events.addItem(f"{T('第 {} 行').format(e['line'])}  {T(e['text'])}")
        self._dev_cache = None
        self._dev_view = None
        self._dev_tol = None
        self._part_dx = None
        self.frame = -1
        self.seek(0.0)

    # ---- 控制
    def toggle(self):
        if self.timer.isActive():
            self.pause()
        else:
            if self.rp and self.t >= self.rp.duration:
                self.seek(0.0)
            self.timer.start()
            self.btn_play.setText("⏸")

    def pause(self):
        self.timer.stop()
        self.btn_play.setText("▶")

    def _tick(self):
        if not self.rp:
            return
        t = self.t + 0.05 * self.speed
        if t >= self.rp.duration:
            t = self.rp.duration
            self.pause()
        self.seek(t)

    def step(self, d):
        if not self.rp or not self.rp.frames:
            return
        i = self.rp.frame_at(self.t)
        j = max(0, min(len(self.rp.frames) - 1, i + d))
        self.goto_frame(j, end=d > 0)

    def goto_frame(self, i, end=True):
        """跳到第 i 段（走完 / 刚开始）。按段号跳，不按时间：时间为零的段（换刀、同点）也能停上去"""
        if self.rp:
            f = self.rp.frames[i]
            self.seek(f["t1"] if end else f["t0"], at=(i, 1.0 if end else 0.0))

    def seek(self, t, at=None):
        if not self.rp or not self.rp.frames:
            return
        self.t = max(0.0, min(t, self.rp.duration))
        i, s = at if at is not None else self.rp.at(self.t)
        self.time_label.setText(f"{self.t:6.1f} / {self.rp.duration:.1f} s    "
                                + T("第 {} 段 / 共 {} 段，程序第 {} 行").format(i + 1, len(self.rp.frames), self.rp.frames[i]["line"]))
        self._highlight(self.rp.frames[i]["line"])
        self._draw(i, s)
        self.timeline.w.update()

    # ---- 程序窗口
    def _highlight(self, line):
        from PySide import QtGui, QtWidgets

        self._busy = True
        try:
            block = self.code.document().findBlockByNumber(line - 1)
            sel = QtWidgets.QTextEdit.ExtraSelection()
            sel.format.setBackground(QtGui.QColor("#fff59d"))
            sel.format.setProperty(QtGui.QTextFormat.FullWidthSelection, True)
            cur = QtGui.QTextCursor(block)
            sel.cursor = cur
            self.code.setExtraSelections([sel])
            self.code.setTextCursor(cur)
            self.code.ensureCursorVisible()
            self.current_line = line
        finally:
            self._busy = False

    def _code_clicked(self):
        if getattr(self, "_busy", False) or not self.rp:
            return
        line = self.code.textCursor().blockNumber() + 1
        fr = self.rp.frames_of_line(line)
        if fr:
            self.pause()
            self.goto_frame(fr[0])

    def _event_clicked(self, item):
        e = self.rp.events[self.events.row(item)]
        self.pause()
        self.goto_frame(e["i"])

    def pick(self, p_model):
        """视图里点到刀路上的一点（零件模型坐标）→ 跳到最近的那一段"""
        if not self.rp:
            return None
        q = self._to_prog(p_model)
        i = self.rp.nearest_frame(q, max_dist=5.0)
        if i is not None:
            self.pause()
            self.goto_frame(i)
        return i

    # ---- 坐标
    def _to_model(self, x, y, z):
        """回放的刀尖（铣：工件坐标；车：(半径, 0, z)）→ 零件模型坐标"""
        if self.job.Kind == "turn":
            return CO.to_model(self.job, self.side, 2 * x, 0.0, z)
        return CO.to_model(self.job, self.side, x, y, z)

    def _to_prog(self, p):
        x, y, z = (float(v) for v in p)
        if self.job.Kind == "turn":
            r = (x * x + y * y) ** 0.5
            zm = CO.to_model(self.job, self.side, 0.0, 0.0, 0.0)[2]
            return (r, 0.0, (zm - z) if self.side == "left" else (z - zm))
        zm = CO.to_model(self.job, self.side, 0.0, 0.0, 0.0)[2]
        return (x, y, z - zm)

    # ---- 画
    def _scene(self):
        coin = _coin()
        if self._root is not None:
            return self._root
        view = FreeCADGui.ActiveDocument.ActiveView if FreeCADGui.ActiveDocument else None
        if view is None:
            return None
        self._view = view
        root = coin.SoSeparator()
        root.setName("WqCamReplay")
        # 在制毛坯
        self._stock_sep = coin.SoSeparator()
        self._stock_mat = coin.SoMaterial()
        self._stock_mat.diffuseColor = (0.55, 0.62, 0.70)
        self._stock_bind = coin.SoMaterialBinding()
        self._stock_bind.value = coin.SoMaterialBinding.OVERALL
        self._stock_coords = coin.SoCoordinate3()
        self._stock_faces = coin.SoIndexedFaceSet()
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
        hints.creaseAngle = 0.5
        self._light = coin.SoLightModel()
        self._light.model = coin.SoLightModel.PHONG
        # 斜上方补一盏平行光（ADR-0185）：等轴测只有头灯时，顶面、腔底、侧壁与视线夹角相同、一样亮，铣出的型腔看不出来
        self._sun = coin.SoDirectionalLight()
        self._sun.direction = coin.SbVec3f(0.35, 0.6, -1.0)
        self._sun.intensity = 0.6
        root.addChild(self._sun)
        for n in (hints, self._light, self._stock_mat, self._stock_bind, self._stock_coords, self._stock_faces):
            self._stock_sep.addChild(n)
        root.addChild(self._stock_sep)
        # 当前这一段、刀具（看色差时不画）
        self._moving = coin.SoSwitch()
        self._moving.whichChild = coin.SO_SWITCH_ALL
        root.addChild(self._moving)
        seg = coin.SoSeparator()
        m = coin.SoMaterial()
        m.diffuseColor = (0.9, 0.1, 0.1)
        m.emissiveColor = (0.9, 0.1, 0.1)
        st = coin.SoDrawStyle()
        st.lineWidth = 3
        self._seg_coords = coin.SoCoordinate3()
        self._seg_line = coin.SoLineSet()
        for n in (m, st, self._seg_coords, self._seg_line):
            seg.addChild(n)
        self._moving.addChild(seg)
        # 刀具
        tool = coin.SoSeparator()
        self._tool_xf = coin.SoTransform()
        tm = coin.SoMaterial()
        tm.diffuseColor = (0.95, 0.75, 0.2)
        self._tool_shape_xf = coin.SoTransform()
        self._tool_cyl = coin.SoCylinder()
        for n in (self._tool_xf, tm, self._tool_shape_xf, self._tool_cyl):
            tool.addChild(n)
        self._tool_sw = coin.SoSwitch()               # 整机画面里刀具按刀具库画，这个简图藏起来
        self._tool_sw.whichChild = coin.SO_SWITCH_ALL
        self._tool_sw.addChild(tool)
        self._moving.addChild(self._tool_sw)
        view.getSceneGraph().addChild(root)
        self._root = root
        return root

    def tool_position(self):
        """刀尖在模型坐标里的位置（测试、截图用）"""
        v = self._tool_xf.translation.getValue()
        return (v[0], v[1], v[2])

    def _draw(self, i, s):
        coin = _coin()
        if self._scene() is None:
            return
        conv = ((lambda x, y, z: CO.to_model_3d(self.job, self.side, x, y, z))
                if self.rp.is_mill(i) or (self._mroot is not None and self.job.Kind == "turn") else self._to_model)
        # 整机画面里车削也按 to_model_3d：和工件一侧的换算同一套，刀路红线落在刀具一侧的刀尖上（ADR-0152 第二步）
        tip = conv(*self.rp.tip(i, s))
        f = self.rp.frames[i]
        a = conv(*self.rp.tip(i, 0.0))
        b = conv(*self.rp.tip(i, 1.0))
        self._seg_coords.point.setValues(0, 2, [a, b])
        self._seg_line.numVertices.setValue(2)
        self._tool_xf.translation.setValue(*tip)
        spec = self.rp.tools.get(f["tool"]) or {}
        if self.rp.is_mill(i):                     # 车铣的动力刀：圆柱沿这一小段的刀轴（ADR-0106 C2b）
            mspec = self.rp.mill_tools.get(f["tool"]) or {}
            d = float(mspec.get("d") or 6.0)
            L = 3 * d
            w = np.asarray(f["pieces"][0][2], float)
            if self.side == "left":
                w = np.array([-w[0], w[1], -w[2]])
            self._tool_cyl.radius = d / 2
            self._tool_cyl.height = L
            self._tool_shape_xf.rotation.setValue(coin.SbRotation(coin.SbVec3f(0, 1, 0), coin.SbVec3f(*map(float, w))))
            self._tool_shape_xf.translation.setValue(*map(float, w * L / 2))
        elif self.job.Kind == "turn":
            r = max(float(spec.get("nose_r") or 0.4), 0.4)
            self._tool_cyl.radius = r
            self._tool_cyl.height = 2 * r
            self._tool_shape_xf.rotation.setValue(coin.SbVec3f(1, 0, 0), 0.0)
            self._tool_shape_xf.translation.setValue(r, 0, r)
        else:
            d = float(spec.get("d") or 10.0)
            L = 3 * d
            self._tool_cyl.radius = d / 2
            self._tool_cyl.height = L
            w = np.asarray(self.rp.axis(i, s), float)           # 3+2、五轴联动：圆柱沿刀轴（ADR-0106 C3d）
            self._tool_shape_xf.rotation.setValue(coin.SbRotation(coin.SbVec3f(0, 1, 0), coin.SbVec3f(*map(float, w))))
            self._tool_shape_xf.translation.setValue(*map(float, w * L / 2))
        n = f["i"] + (1 if s >= 1.0 - 1e-9 else 0)
        if n != self.frame:
            self.frame = n
            self._draw_stock(n)
            if self.sec_axis.currentIndex() > 0:
                self._draw_section()
        if self._mroot is not None:
            self._draw_machine(i, s)

    def _draw_stock(self, n):
        from analysis.cam import replay as R

        coin = _coin()
        if self.mode == "deviation" and n == len(self.rp.frames):
            self._draw_deviation()
            return
        self._stock_bind.value = coin.SoMaterialBinding.OVERALL
        self._stock_mat.diffuseColor.setValue(0.55, 0.62, 0.70)
        self._light.model = coin.SoLightModel.PHONG
        st = self.rp.stock_after(n)
        if self.rp.lathe and not isinstance(st, tuple):   # 车铣：铣削段以后是 dexel，重建成三维实体（ADR-0315）
            v, t = R.solid_mesh(st, stride=R.solid_stride(st))
            v = np.array([CO.to_model_3d(self.job, self.side, *p) for p in v]) if len(v) else v
        elif self.rp.lathe:
            z, r, ri = st
            v, t = R.lathe_mesh(z, r, ri, stride=max(1, len(z) // 400))
            v = np.array([self._to_model_lathe(p) for p in v]) if len(v) else v
        else:
            dx = st                                    # 三向 dexel 重建封闭实体：侧面孔、倒扣任何角度都看得到（ADR-0315）
            v, t = R.solid_mesh(dx, stride=R.solid_stride(dx))
            if len(v):
                v = v + np.array(self._to_model(0.0, 0.0, 0.0))
            self._set_mesh(v, t)
            self._depth_colors(v)
            return
        self._set_mesh(v, t)

    def _depth_colors(self, v):
        """铣削毛坯按深度上色（ADR-0187）：顶面浅灰，越往下越蓝，铣出的型腔、台阶一眼看出深浅"""
        coin = _coin()
        if not len(v):
            return
        z = np.asarray(v)[:, 2]
        top, bot = float(z.max()), float(z.min())
        k = np.clip((top - z) / max(top - bot, 1e-9), 0.0, 1.0)[:, None]
        cols = (1 - k) * np.array(DEPTH_TOP) + k * np.array(DEPTH_DEEP)
        self._stock_bind.value = coin.SoMaterialBinding.PER_VERTEX_INDEXED
        self._stock_mat.diffuseColor.setNum(len(cols))
        self._stock_mat.diffuseColor.setValues(0, len(cols), [tuple(map(float, c)) for c in cols])
        self.legend.setText(T("毛坯颜色按深度：顶面浅灰，越深越蓝"))

    def _to_model_lathe(self, p):
        # lathe_mesh 的点是 (r cos, r sin, z)：z 按装夹换到模型
        zm = self._to_model(0.0, 0.0, p[2])[2]
        return (p[0], p[1], zm)

    def _set_mesh(self, v, t):
        self._stock_coords.point.setNum(len(v))
        if len(v):
            self._stock_coords.point.setValues(0, len(v), [tuple(map(float, p)) for p in v])
        idx = np.full((len(t), 4), -1, int)
        idx[:, :3] = t
        self._stock_faces.coordIndex.setNum(idx.size)
        if idx.size:
            self._stock_faces.coordIndex.setValues(0, idx.size, [int(x) for x in idx.ravel()])
        self._last_mesh = (len(v), len(t))

    # ---- 色差
    def _toggle_dev(self, on):
        coin = _coin()
        self.mode = "deviation" if on else "stock"
        self.legend.setVisible(on)
        self.dev_row.setVisible(on)
        if not on:
            self._dev_view = None
        if self._scene() is not None:
            self._moving.whichChild = coin.SO_SWITCH_NONE if on else coin.SO_SWITCH_ALL
            self._pick_on(on)
        if on and self.rp:
            self.seek(self.rp.duration)
        elif self.rp:
            self.frame = -1
            self.seek(self.t)

    # ---- 剖切与测量（ADR-0240）
    def _part(self):
        """零件模型在回放网格上的 dexel（没有模型、车削时 None）"""
        if self._part_dx is None and not self.rp.lathe and getattr(self.job, "Model", None) is not None:
            from freecad_addon.fc import cam_deviation as CD

            z_top = CO.to_model(self.job, self.side, 0.0, 0.0, 0.0)[2]
            self._part_dx = CD.part_dexel(self.rp, self.job.Model.Shape, z_top)[0]
        return self._part_dx

    def section_info(self, axis: str, c: float) -> dict:
        """当前帧在制毛坯的剖面（与零件比对）→ {"sec", "cmp" 或 None, "text"}"""
        from analysis.cam import section as SC

        if self.rp.lathe:
            raise SC.SectionError("车削的剖切还没做（车出来的外形看轮廓即可）")
        dx = self.rp.stock_after(max(0, self.frame))
        part = self._part()
        if part is None:
            sec = SC.section(dx, axis, c)
            return {"sec": sec, "cmp": None, "text": T("{} = {:.2f} 剖面：材料面积 {:.1f} mm²（没有零件模型可比）").format(axis, sec["c"], sec["area_mm2"])}
        cmp_ = SC.compare_section(dx, part, axis, c)
        sec = cmp_["stock"]
        txt = T("{} = {:.2f} 剖面：材料面积 {:.1f} mm²；比零件最多还留 {:.3f} mm，最深过切 {:.3f} mm").format(
            axis, sec["c"], sec["area_mm2"], cmp_["left_max_mm"], cmp_["gouge_max_mm"])
        return {"sec": sec, "cmp": cmp_, "text": txt}

    def probe_info(self, x: float, y: float) -> str:
        from analysis.cam import section as SC

        if self.rp.lathe:
            raise SC.SectionError("车削的竖直测量还没做")
        dx = self.rp.stock_after(max(0, self.frame))
        iv = SC.probe(dx, x, y)
        txt = T("(X {:.2f}, Y {:.2f}) 竖直：").format(x, y) + ("；".join(T("Z {:.3f} … {:.3f}（厚 {:.3f}）").format(a, b, b - a) for a, b in iv)
                                                             if iv else T("没有材料"))
        part = self._part()
        if part is not None:
            left = SC._diff(iv, SC.probe(part, x, y))
            gouge = SC._diff(SC.probe(part, x, y), iv)
            txt += T("；比零件还留 {:.3f} mm，过切 {:.3f} mm").format(sum(b - a for a, b in left), sum(b - a for a, b in gouge))
        return txt

    def _draw_section(self):
        from analysis.cam import section as SC

        coin = _coin()
        root = self._scene()
        if root is None or not self.rp:
            return
        if getattr(self, "_sec_sep", None) is None:
            self._sec_sep = coin.SoSeparator()
            m = coin.SoMaterial()
            m.diffuseColor = (1.0, 0.85, 0.1)
            m.emissiveColor = (1.0, 0.85, 0.1)
            st = coin.SoDrawStyle()
            st.lineWidth = 2
            self._sec_coords = coin.SoCoordinate3()
            self._sec_lines = coin.SoLineSet()
            for n in (m, st, self._sec_coords, self._sec_lines):
                self._sec_sep.addChild(n)
            root.addChild(self._sec_sep)
        k = self.sec_axis.currentIndex()
        if k == 0:
            self._sec_coords.point.setNum(0)
            self._sec_lines.numVertices.setNum(0)
            self.sec_label.setText("")
            return
        axis = "XYZ"[k - 1]
        try:
            info = self.section_info(axis, self.sec_pos.value())
        except SC.SectionError as exc:
            self.sec_label.setText(T(str(exc)))
            return
        sec, cc = info["sec"], info["sec"]["c"]
        pts = []
        for u1, v1, u2, v2 in sec["edges"]:
            for u, v in ((u1, v1), (u2, v2)):
                p = (cc, u, v) if axis == "X" else (u, cc, v) if axis == "Y" else (u, v, cc)
                pts.append(tuple(map(float, self._to_model(*p))))
        self._sec_coords.point.setNum(len(pts))
        if pts:
            self._sec_coords.point.setValues(0, len(pts), pts)
        self._sec_lines.numVertices.setNum(len(pts) // 2)
        if pts:
            self._sec_lines.numVertices.setValues(0, len(pts) // 2, [2] * (len(pts) // 2))
        self.sec_label.setText(info["text"])

    def _show_probe(self):
        from analysis.cam import section as SC

        if not self.rp:
            return
        try:
            self.sec_label.setText(self.probe_info(self.px.value(), self.py.value()))
        except SC.SectionError as exc:
            self.sec_label.setText(T(str(exc)))

    def deviation(self):
        """加工完的毛坯与零件模型的偏差（铣：dexel 比对；车：半径网格比对）。返回 {"over_max", "under_max", "points", "dev"}"""
        if self._dev_cache is not None:
            return self._dev_cache
        from freecad_addon.fc import cam_deviation as CD

        self._dev_cache = CD.for_job(self.job, self.rp, self.side)
        return self._dev_cache

    def _draw_deviation(self):
        coin = _coin()
        res = self.deviation()
        if res is None:
            self.legend.setText(T("这个程序没有零件模型可比（外来刀路或没有模型）"))
            return
        v, t, dev = res["mesh"]
        if len(v):
            v = np.asarray(v) + (np.array(self._to_model(0.0, 0.0, 0.0)) if not self.rp.lathe else 0.0)
            if self.rp.lathe:
                v = np.array([self._to_model_lathe(p) for p in v])
        self._set_mesh(v, t)
        # 颜色里直接带上明暗（固定光源方向），看色差时不用场景灯光：每个面的颜色一定是它偏差的颜色，深浅只表示朝向
        tri = np.asarray(v)[np.asarray(t)] if len(t) else np.zeros((0, 3, 3))
        nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]) if len(tri) else np.zeros((0, 3))
        nrm = nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
        light = np.array([0.35, -0.55, 0.76])
        shade = 0.45 + 0.55 * np.abs(nrm @ light)
        self._dev_view = {"v": np.asarray(v, float), "t": np.asarray(t, int), "dev": np.asarray(dev, float), "shade": shade,
                          "res": res}
        if self._dev_tol is None:
            self._dev_tol = float(res["tol"])
            self.dev_tol.blockSignals(True)
            self.dev_tol.setValue(self._dev_tol)
            self.dev_tol.blockSignals(False)
        self._light.model = coin.SoLightModel.BASE_COLOR
        self._stock_bind.value = coin.SoMaterialBinding.PER_FACE
        self._recolor_dev()

    def _recolor_dev(self):
        """按色标公差重新上色、重写色标（不重算偏差）"""
        dv = self._dev_view
        if dv is None:
            return
        from analysis.cam import replay as R

        tol = self._dev_tol
        cols = [tuple(c) for c in (_dev_colors(dv["dev"], tol) * dv["shade"][:, None]).tolist()]
        self._stock_mat.diffuseColor.setNum(len(cols))
        if cols:
            self._stock_mat.diffuseColor.setValues(0, len(cols), cols)
        res = dv["res"]
        self.legend.setText(_dev_legend_html(tol, R.dev_band_stats(dv["v"], dv["t"], dv["dev"], tol),
                                             res["over_max"], res["under_max"]))

    def _set_dev_tol(self, val):
        self._dev_tol = float(val)
        self._recolor_dev()

    # ---- 点选读偏差（ADR-0317）
    def _pick_on(self, on):
        coin = _coin()
        if self._view is None:
            return
        typ = coin.SoMouseButtonEvent.getClassTypeId()
        if on and self._pick_cb is None:
            self._pick_cb = self._view.addEventCallbackPivy(typ, self._on_click)
        elif not on and self._pick_cb is not None:
            try:
                self._view.removeEventCallbackPivy(typ, self._pick_cb)
            except Exception as exc:  # noqa: BLE001  视图已经关了
                FreeCAD.Console.PrintLog(f"问渠CAM 回放：点选回调 {exc}\n")
            self._pick_cb = None
        if not on and self._mark_sw is not None:
            self._mark_sw.whichChild = coin.SO_SWITCH_NONE
            self.pick_label.setVisible(False)

    def _on_click(self, cb):
        coin = _coin()
        ev = cb.getEvent()
        if not coin.SoMouseButtonEvent.isButtonPressEvent(ev, coin.SoMouseButtonEvent.BUTTON1):
            return
        pp = cb.getPickedPoint()
        if pp is None:
            return
        q = pp.getPoint()
        self.pick_at((float(q[0]), float(q[1]), float(q[2])))

    def pick_at(self, p):
        """在模型坐标点 p 处读色差：取离它最近的毛坯面；点离毛坯面太远（超过网格对角线的 1 %、至少 0.5 mm）返回 None。
        返回 {"dev", "point", "face"}，同时在视图里标一个点、在色标下面写出读数"""
        dv = self._dev_view
        if dv is None or not len(dv["t"]):
            return None
        from analysis.cam import replay as R

        i, dist = R.pick_face(dv["v"], dv["t"], p)
        if i < 0 or dist > self._pick_reach():
            return None
        d = float(dv["dev"][i])
        tol = self._dev_tol
        kind = T("过切") if d < -tol else (T("残留") if d > tol else T("公差内"))
        pt = np.asarray(p, float)
        prog = pt - (np.array(self._to_model(0.0, 0.0, 0.0)) if not self.rp.lathe else 0.0)
        self.pick_label.setText(T("点选：偏差 {:+.4f} mm（{}），位置 X {:.3f} Y {:.3f} Z {:.3f}")
                                .format(d, kind, prog[0], prog[1], prog[2]))
        self.pick_label.setVisible(True)
        self._mark(pt)
        return {"dev": d, "point": tuple(pt), "face": i}

    def _pick_reach(self):
        """点选认作“点在毛坯面上”的最远距离：网格对角线的 1 %，至少 0.5 mm"""
        v = self._dev_view["v"]
        return max(0.5, 0.01 * float(np.linalg.norm(v.max(0) - v.min(0)))) if len(v) else 0.5

    def _mark(self, pt):
        coin = _coin()
        if self._mark_sw is None:
            self._mark_sw = coin.SoSwitch()
            sep = coin.SoSeparator()
            m = coin.SoMaterial()
            m.diffuseColor = (1.0, 0.9, 0.0)
            m.emissiveColor = (1.0, 0.9, 0.0)
            self._mark_xf = coin.SoTranslation()
            self._mark_ball = coin.SoSphere()
            for n in (m, self._mark_xf, self._mark_ball):
                sep.addChild(n)
            self._mark_sw.addChild(sep)
            self._root.addChild(self._mark_sw)
        self._mark_ball.radius = 0.5 * self._pick_reach()
        self._mark_xf.translation = coin.SbVec3f(*map(float, pt))
        self._mark_sw.whichChild = coin.SO_SWITCH_ALL

    # ---- 整机（ADR-0152）
    def machine_view(self):
        """整机运动回放的计算对象（第一次用时按回放里存的机床模型、仿真设置、毛坯逆解一遍）"""
        if self.mv is None and self._m_in:
            from pathlib import Path

            from PySide import QtCore, QtWidgets

            from analysis.cam.machine_view import MachineView

            m = dict(self._m_in["model"])
            if self._m_in.get("dir") and Path(self._m_in["dir"]).is_dir():
                m["_dir"] = self._m_in["dir"]
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                self.mv = MachineView(m, self.rp.parsed, self._m_in["cfg"], self._m_in.get("stock"))
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
        return self.mv

    def _toggle_machine(self, on):
        if on:
            self._machine_on()
        else:
            self._machine_off()
        if self.rp:
            self.frame = -1
            self.seek(self.t)

    def _machine_on(self):
        coin = _coin()
        if self._mroot is not None or self._scene() is None or self.machine_view() is None:
            return
        mv = self.mv
        sg = self._view.getSceneGraph()
        sg.removeChild(self._root)
        mroot = coin.SoSeparator()
        mroot.setName("WqCamMachine")
        self._comp = {}
        for c in mv.components:                     # 机床部件：每个一个位姿
            sep = coin.SoSeparator()
            xf = coin.SoMatrixTransform()
            mat = coin.SoMaterial()
            col = MACHINE_COLORS["static" if c["side"] == "base" else c["side"]]
            mat.diffuseColor = col
            if c["side"] == "base":
                mat.transparency = 0.55
            sep.addChild(xf)
            sep.addChild(mat)
            sep.addChild(_shape_node(c["shape"]))
            mroot.addChild(sep)
            self._comp[c["id"]] = (xf, mat, col, c["name"])
        # 工件一侧：夹具（程序坐标）、在制毛坯与零件（模型坐标 → 程序坐标）
        work = coin.SoSeparator()
        self._work_xf = coin.SoMatrixTransform()
        work.addChild(self._work_xf)
        self._fix = {}
        for fx in mv.fixtures:
            sep = coin.SoSeparator()
            mat = coin.SoMaterial()
            mat.diffuseColor = MACHINE_COLORS["fixture"]
            sep.addChild(mat)
            sep.addChild(_shape_node(fx["shape"]))
            work.addChild(sep)
            self._fix[fx["id"]] = (mat, fx["name"])
        m2p = coin.SoMatrixTransform()                  # 零件模型 → 程序坐标
        m2p.matrix.setValue(_sbm(self._model_to_prog()))
        work.addChild(m2p)
        work.addChild(self._root)
        part = _part_node(self.job)
        if part is not None:
            work.addChild(part)
        mroot.addChild(work)
        # 刀具一侧：刀具各部分（零位、机床坐标）
        tool = coin.SoSeparator()
        self._tool_mxf = coin.SoMatrixTransform()
        self._tool_parts = coin.SoSeparator()
        tool.addChild(self._tool_mxf)
        tool.addChild(self._tool_parts)
        mroot.addChild(tool)
        self._focus = coin.SoGroup()                 # 视角对准工作台和主轴一带（床身、立柱不算，否则零件太小）
        self._focus.ref()
        for cid, (xf, _m, _c, _n) in self._comp.items():
            side = next(c["side"] for c in mv.components if c["id"] == cid)
            if side != "base":
                g = coin.SoSeparator()
                g.addChild(xf)
                g.addChild(_shape_node(next(c["shape"] for c in mv.components if c["id"] == cid)))
                self._focus.addChild(g)
        self._focus.addChild(work)
        self._focus.addChild(tool)
        self._tool_no = None
        self._tool_sw.whichChild = coin.SO_SWITCH_NONE
        sg.addChild(mroot)
        self._mroot = mroot
        self._hidden = [o for o in self.job.Document.Objects if getattr(o, "ViewObject", None) is not None and o.ViewObject.Visibility]
        for o in self._hidden:
            o.ViewObject.Visibility = False
        self.axes_label.setVisible(True)
        self._fit_later = True

    def _model_to_prog(self):
        """零件模型坐标 → 程序（工件）坐标的 4×4。铣：平移（Z0 在零件顶面）；车：按 to_model_3d 求逆（调头装夹是绕 Y 转 180°）"""
        if self.job.Kind != "turn":
            z0 = CO.to_model(self.job, self.side, 0.0, 0.0, 0.0)
            M = np.eye(4)
            M[:3, 3] = [-z0[0], -z0[1], -z0[2]]
            return M
        f = lambda x, y, z: np.array(CO.to_model_3d(self.job, self.side, x, y, z), float)
        o = f(0.0, 0.0, 0.0)
        A = np.eye(4)
        A[:3, 0], A[:3, 1], A[:3, 2], A[:3, 3] = f(1, 0, 0) - o, f(0, 1, 0) - o, f(0, 0, 1) - o, o
        return np.linalg.inv(A)

    def _machine_off(self):
        coin = _coin()
        if self._mroot is None:
            return
        sg = self._view.getSceneGraph()
        sg.removeChild(self._mroot)
        sg.addChild(self._root)
        self._mroot = None
        if getattr(self, "_focus", None) is not None:
            self._focus.unref()
            self._focus = None
        self._tool_sw.whichChild = coin.SO_SWITCH_ALL
        for o in self._hidden:
            try:
                o.ViewObject.Visibility = True
            except Exception as exc:  # noqa: BLE001  对象已经删了
                FreeCAD.Console.PrintLog(f"问渠CAM 回放：还原显示 {exc}\n")
        self._hidden = []
        self.axes_label.setVisible(False)

    def machine_state(self):
        """当前帧的轴读数和标红的部件（测试、截图用）"""
        return getattr(self, "_mstate", None)

    def _draw_machine(self, i, s):
        mv = self.mv
        f = self.rp.frames[i]
        q = mv.q_at(i, s)
        P = mv.poses(q)
        for cid, (xf, _mat, _col, _name) in self._comp.items():
            xf.matrix.setValue(_sbm(P["components"][cid]))
        self._work_xf.matrix.setValue(_sbm(P["work"]))
        self._tool_mxf.matrix.setValue(_sbm(P["tool"]))
        key = (f["tool"], tuple(mv.tool_def(i).get("direction") or ()))   # 换刀、动力刀换朝向时重画
        if key != self._tool_no:
            self._tool_no = key
            self._tool_parts.removeAllChildren()
            for pt in mv.tool_parts(f["tool"], i):
                self._tool_parts.addChild(coin_sep_cyl(pt))
        # 这一段的碰撞错误：撞到的机床部件、夹具标红（按检查文字里的名字）
        errs = [e["text"] for e in self.rp.events if e["i"] == i and e["level"] == "error"]
        red = []
        for _xf, mat, col, name in self._comp.values():
            hit = any(f"的{name}" in t or f"碰到{name}" in t for t in errs)
            mat.diffuseColor = MACHINE_COLORS["hit"] if hit else col
            if hit:
                red.append(name)
        for mat, name in self._fix.values():
            hit = any(f"“{name}”" in t for t in errs)
            mat.diffuseColor = MACHINE_COLORS["hit"] if hit else MACHINE_COLORS["fixture"]
            if hit:
                red.append(name)
        rd = mv.readout(q)
        cols = {"ok": "#263238", "near": "#ef6c00", "over": "#c62828"}
        self.axes_label.setText("&nbsp;&nbsp;".join(
            f"<span style='color:{cols[r['state']]}'><b>{r['id']}</b> {r['value']:.3f}{'°' if r['unit'] == '°' else ''}</span>" for r in rd)
            + (("&nbsp;&nbsp;<span style='color:#c62828'>" + T("撞到：") + "、".join(N(x) for x in red) + "</span>") if red else ""))
        self._mstate = {"q": q, "readout": rd, "red": red}
        if getattr(self, "_fit_later", False):
            self._fit_later = False
            try:
                if mv.lathe:                         # 车床：主轴横着、卡盘在左，从刀塔对面斜上方看，刀塔不挡零件
                    self._view.setCameraOrientation(_lathe_view(), False)
                else:
                    self._view.viewIsometric()
                cam = self._view.getCameraNode()
                vp = self._view.getViewer().getSoRenderManager().getViewportRegion()
                cam.viewAll(self._focus, vp, 1.15)
            except Exception as exc:  # noqa: BLE001
                FreeCAD.Console.PrintLog(f"问渠CAM 回放：视角 {exc}\n")

    def close(self):
        self.pause()
        self._machine_off()
        if self._root is not None:
            self._pick_on(False)
            self._mark_sw = None
            try:
                self._view.getSceneGraph().removeChild(self._root)
            except Exception as exc:  # noqa: BLE001  视图已经关了
                FreeCAD.Console.PrintLog(f"问渠CAM 回放：清理视图 {exc}\n")
            self._root = None
            self._sec_sep = None
        self.dock.close()


MACHINE_COLORS = {"static": (0.55, 0.60, 0.66), "workpiece": (0.30, 0.50, 0.75), "tool": (0.80, 0.80, 0.82),
                  "fixture": (0.45, 0.45, 0.35), "hit": (0.90, 0.10, 0.10), "cutter": (0.95, 0.75, 0.20),
                  "shank": (0.75, 0.75, 0.78), "holder": (0.40, 0.42, 0.48)}


def _sbm(T):
    """4×4（列向量约定）→ coin 的 SbMatrix（行向量约定，所以转置）"""
    coin = _coin()
    return coin.SbMatrix(*[float(x) for x in np.asarray(T, float).T.ravel()])


def _lathe_view():
    """车床的视角（四元数 x, y, z, w）：视线 ≈ +X（从刀塔对面看）稍向下、向右，屏幕上 Z 朝右、Y 朝上"""
    d = np.array([1.0, -0.45, 0.35])
    d /= np.linalg.norm(d)
    right = np.cross(d, [0.0, 1.0, 0.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, d)
    R = np.column_stack([right, up, -d])          # 相机的 x、y、z（相机朝自己的 −z 看）在世界坐标里
    w = np.sqrt(max(1.0 + np.trace(R), 1e-12)) / 2
    return tuple(float(v) for v in ((R[2, 1] - R[1, 2]) / (4 * w), (R[0, 2] - R[2, 0]) / (4 * w), (R[1, 0] - R[0, 1]) / (4 * w), w))


def _cyl_node(p0, p1, r):
    """两端圆心 p0、p1，半径 r 的圆柱（coin 的圆柱沿 Y、中心在原点）"""
    coin = _coin()
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    u = p1 - p0
    L = float(np.linalg.norm(u))
    sep = coin.SoSeparator()
    xf = coin.SoTransform()
    xf.translation.setValue(*map(float, (p0 + p1) / 2))
    if L > 1e-9:
        xf.rotation.setValue(coin.SbRotation(coin.SbVec3f(0, 1, 0), coin.SbVec3f(*map(float, u / L))))
    cyl = coin.SoCylinder()
    cyl.radius = float(r)
    cyl.height = max(L, 1e-3)
    sep.addChild(xf)
    sep.addChild(cyl)
    return sep


def _shape_node(spec):
    """machine_view.shape_spec 的形状 → coin 节点"""
    coin = _coin()
    if spec["type"] == "cylinder":
        return _cyl_node(spec["p0"], spec["p1"], spec["r"])
    sep = coin.SoSeparator()
    if spec["type"] == "box":
        M = np.eye(4)
        M[:3, :3] = np.asarray(spec["R"], float)
        M[:3, 3] = np.asarray(spec["center"], float)
        xf = coin.SoMatrixTransform()
        xf.matrix.setValue(_sbm(M))
        cube = coin.SoCube()
        h = [2 * float(v) for v in spec["half"]]
        cube.width, cube.height, cube.depth = h
        sep.addChild(xf)
        sep.addChild(cube)
        return sep
    tris = np.asarray(spec["tris"], float).reshape(-1, 3)
    co = coin.SoCoordinate3()
    co.point.setValues(0, len(tris), [tuple(map(float, p)) for p in tris])
    fs = coin.SoFaceSet()
    fs.numVertices.setValues(0, len(tris) // 3, [3] * (len(tris) // 3))
    sep.addChild(co)
    sep.addChild(fs)
    return sep


def coin_sep_cyl(pt):
    """刀具的一部分（刃部、刀杆、刀柄的圆柱；车刀刀杆、镗杆的长方体）"""
    coin = _coin()
    sep = coin.SoSeparator()
    mat = coin.SoMaterial()
    mat.diffuseColor = MACHINE_COLORS.get(pt["part"], MACHINE_COLORS["tool"])
    sep.addChild(mat)
    if "box" in pt:
        b = np.asarray(pt["box"], float)
        sep.addChild(_shape_node({"type": "box", "center": ((b[:3] + b[3:]) / 2).tolist(), "half": ((b[3:] - b[:3]) / 2).tolist(),
                                  "R": np.eye(3).tolist()}))
    else:
        sep.addChild(_cyl_node(pt["p0"], pt["p1"], pt["r"]))
    return sep


def _part_node(job):
    """零件模型（模型坐标）的半透明网格，整机画面里跟着工件一起动"""
    coin = _coin()
    m = getattr(job, "Model", None)
    if m is None or not hasattr(m, "Shape") or m.Shape.isNull():
        return None
    v, t = m.Shape.tessellate(0.5)
    if not t:
        return None
    sep = coin.SoSeparator()
    mat = coin.SoMaterial()
    mat.diffuseColor = (0.62, 0.66, 0.72)
    mat.transparency = 0.7
    co = coin.SoCoordinate3()
    co.point.setValues(0, len(v), [(p.x, p.y, p.z) for p in v])
    fs = coin.SoIndexedFaceSet()
    idx = [k for tri in t for k in (*tri, -1)]
    fs.coordIndex.setValues(0, len(idx), idx)
    for n in (mat, co, fs):
        sep.addChild(n)
    return sep


def _dev_colors(dev, tol):
    """偏差 → 颜色 (n,3)：按色标的 7 档分段色（ADR-0317；过切红、公差内绿、残留蓝，越深偏差越大）"""
    from analysis.cam import replay as R

    return np.asarray(R.DEV_BAND_COLORS)[R.dev_band_index(dev, tol)]


def _dev_legend_html(tol, frac, over_max, under_max):
    """色标：每档一个色块 + 数值范围 + 占表面积的比例"""
    from analysis.cam import replay as R

    e = R.dev_band_edges(tol)
    rows = []
    for i, c in enumerate(R.DEV_BAND_COLORS):
        lo, hi = e[i], e[i + 1]
        if i == 3:
            rng = f"±{tol:.3f}"
        elif i == 0:
            rng = f"&lt; {hi:+.3f}"
        elif i == 6:
            rng = f"&gt; {lo:+.3f}"
        else:
            rng = f"{lo:+.3f} … {hi:+.3f}"
        hexc = "#" + "".join(f"{round(255 * x):02x}" for x in c)
        pct = 100.0 * float(frac[i])
        rows.append(f'<td style="background:{hexc}">&nbsp;&nbsp;&nbsp;&nbsp;</td><td>{rng}</td><td align="right">{pct:.1f}%</td>')
    head = T("色差（mm，负 = 过切，正 = 残留；最大过切 {:.3f}，最大残留 {:.3f}；右边是占表面积的比例）").format(over_max, under_max)
    return head + "<table cellspacing='2'>" + "".join(f"<tr>{r}</tr>" for r in rows) + "</table>"


def open_for(job) -> ReplayDock:
    """打开（或换成）这个作业的回放窗口"""
    from PySide import QtCore

    global _DOCK
    if _DOCK is not None:
        _DOCK.close()
    _DOCK = ReplayDock(job)
    FreeCADGui.getMainWindow().addDockWidget(QtCore.Qt.BottomDockWidgetArea, _DOCK.dock)
    _DOCK.dock.show()
    return _DOCK


class _Observer:
    """点视图里工序的刀路：回放窗口开着时跳到最近的那一段"""

    def addSelection(self, doc, obj, sub, pnt):
        if _DOCK is None or not pnt:
            return
        o = FreeCAD.getDocument(doc).getObject(obj) if doc else None
        if o is not None and CO.is_op(o) and CO.job_of(o) is _DOCK.job:
            _DOCK.pick(pnt)


_OBS = None


def install_observer():
    global _OBS
    if _OBS is None:
        _OBS = _Observer()
        FreeCADGui.Selection.addObserver(_OBS)


class ReplayCommand:
    def GetResources(self):
        return {"MenuText": T("回放与程序…"), "ToolTip": T("按程序回放：刀具怎么走、在哪一行撞；程序窗口与刀路联动；算完看色差"), "Accel": "Y, S"}

    def IsActive(self):
        return _selected_job() is not None

    def Activated(self):
        job = _selected_job()
        if job is not None:
            install_observer()
            open_for(job)


def _selected_job():
    for o in FreeCADGui.Selection.getSelection():
        j = o if CO.is_job(o) else CO.job_of(o)
        if j is not None:
            return j
    doc = FreeCAD.ActiveDocument
    jobs = [o for o in doc.Objects if CO.is_job(o)] if doc else []
    return jobs[-1] if len(jobs) == 1 else None
