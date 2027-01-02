"""问渠CAM 加工树的任务面板与命令（ADR-0106 Q1）。逻辑在 freecad_addon/fc/cam_objects.py；这里只管输入、显示与命令。

- 双击作业：机床、数控系统、材料、刀具库、夹具、刀长、螺纹；规则 / AI 起草；计算并检查（检查清单按颜色）；保存程序与工艺卡。
- 双击工序：几何（铣：用视图里选中的面 / 清空自动找；车：本工序对应的轮廓、槽、螺纹、内孔）、刀具（只列能用的）、
  切削参数（旁边写刀具样本范围，超出变红）；“应用”重算刀路，“确定”核对后记为已确认（超出范围不能确认）。
- 右键工序：编辑、重算刀路、确认、上移、下移。
"""

from __future__ import annotations

import json

import FreeCAD
import FreeCADGui

from assist.i18n import lang
from assist.i18n import tr as T
from assist.i18n import tr_name as N
from freecad_addon.fc import cam_objects as CO
from freecad_addon.gui import cam_progress

COLORS = {"error": "#c62828", "warn": "#b26a00", "unknown": "#6b6b6b", "pass": "#2e7d32"}
TOOL_KINDS = {"rough": ("turn",), "finish": ("turn",), "groove": ("groove",), "thread": ("thread_turn",), "bore": ("bore",),
              "drill": ("drill",), "pocket": ("flat_endmill", "bull_endmill"), "profile": ("flat_endmill", "bull_endmill"),
              "live_face": ("flat_endmill",), "live_keyway": ("flat_endmill",), "live_flat": ("flat_endmill",),
              "live_incl_hole": ("drill", "flat_endmill"),
              "swarf5": ("flat_endmill",), "surface5": ("ball_endmill",), "curve5": ("ball_endmill",),
              "impeller5": ("ball_endmill",),
              "engrave": ("chamfer_mill", "flat_endmill", "ball_endmill"), "probe": ("probe",),
              "spot": ("center_drill",), "ream": ("reamer",), "fine_bore": ("bore",),      # 点钻、铰孔、精镗孔（ADR-0288）
              "back_bore": ("bore",),                                                   # 背镗（ADR-0293）
              "tap": ("tap",), "thread_mill": ("thread_mill",), "thread_ext": ("thread_mill",),
              "chain": ("flat_endmill", "bull_endmill")}                               # 按链铣轮廓（ADR-0300）   # 攻丝、铣内 / 外螺纹（ADR-0294）
_END = ("flat_endmill", "bull_endmill")
_ANY_END = ("flat_endmill", "bull_endmill", "ball_endmill")
TOOL_KINDS.update({"face": ("face_mill", *_END), "adaptive": _END, "rest": _END, "helix": _END, "cbore": _END,   # ADR-0303：原来没登记，
                   "csink": ("chamfer_mill", "center_drill"), "chamfer": ("chamfer_mill",),                        # 刀具下拉框空、应用把刀清掉
                   "rough3d": _ANY_END, "rest3d": _ANY_END, "surface": _ANY_END, "waterline": _ANY_END,
                   **{k: _ANY_END for k in CO.FINISH3D_KINDS}})
_LAST = None                  # 最近打开的面板（测试用）


def _busy(title, fn, *a, **kw):
    """带进度框、可取消地跑一个长计算（ADR-0235）"""
    return cam_progress.run(FreeCADGui.getMainWindow(), title, fn, *a, **kw)



def _en() -> bool:
    """英文界面：推送质量服务器的摘要和随首件发出的说明用英文（ADR-0265）"""
    from assist.i18n import lang

    return lang() == "en"


def _line(what: str, state: str) -> str:
    return f"{what}: {state}" if _en() else f"{what}：{state}"


def _close():
    FreeCADGui.Control.closeDialog()


def _active_view():
    doc = FreeCADGui.ActiveDocument
    view = getattr(doc, "ActiveView", None) if doc is not None else None
    return view if view is not None and hasattr(view, "addEventCallbackPivy") else None


class ViewDraw:
    """在三维视图里点点画边界 / 避让区（ADR-0351）：左键加点（点在零件上取那一点的 XY、靠近顶点吸到顶点，点在空处取视线落到毛坯顶面的点），
    多边形点回第一个点 / 右键 / 回车结束，矩形、圆点够两个点自动结束；Backspace 撤一点，Esc 取消。画的线实时显示在视图里"""

    def __init__(self, view, panel, role, kind, z, verts):
        self.view, self.panel, self.role, self.kind, self.z, self.verts = view, panel, role, kind, float(z), verts
        self.pts = []
        self._cbs = []
        self._sep = None
        self._coords = None
        self.tol = 1.0
        if verts:
            xs, ys = [v[0] for v in verts], [v[1] for v in verts]
            self.tol = max(0.5, 0.01 * ((max(xs) - min(xs)) ** 2 + (max(ys) - min(ys)) ** 2) ** 0.5)

    def start(self):
        from pivy import coin

        for typ, fn in ((coin.SoMouseButtonEvent, self._on_mouse), (coin.SoKeyboardEvent, self._on_key)):
            t = typ.getClassTypeId()
            self._cbs.append((t, self.view.addEventCallbackPivy(t, fn)))
        self._sep = coin.SoSeparator()
        m = coin.SoBaseColor()
        m.rgb = (1.0, 0.45, 0.0)
        st = coin.SoDrawStyle()
        st.lineWidth = 3
        st.pointSize = 7
        self._coords = coin.SoCoordinate3()
        self._lines = coin.SoLineSet()
        self._dots = coin.SoPointSet()
        for n in (m, st, self._coords, self._lines, self._dots):
            self._sep.addChild(n)
        self.view.getSceneGraph().addChild(self._sep)
        self._refresh()

    def stop(self):
        for t, cb in self._cbs:
            try:
                self.view.removeEventCallbackPivy(t, cb)
            except Exception as exc:  # noqa: BLE001  视图已经关了
                FreeCAD.Console.PrintLog(f"问渠CAM 画边界：{exc}\n")
        self._cbs = []
        if self._sep is not None:
            try:
                self.view.getSceneGraph().removeChild(self._sep)
            except Exception as exc:  # noqa: BLE001
                FreeCAD.Console.PrintLog(f"问渠CAM 画边界：{exc}\n")
            self._sep = None

    def _refresh(self):
        if self._coords is None:
            return
        pts = [(x, y, self.z) for x, y in self.pts]
        if self.kind == "polygon" and len(pts) >= 3:
            pts.append(pts[0])
        self._coords.point.setNum(len(pts))
        if pts:
            self._coords.point.setValues(0, len(pts), pts)
        if len(pts) >= 2:
            self._lines.numVertices.setValues(0, 1, [len(pts)])
        else:
            self._lines.numVertices.setNum(0)

    def ray_point(self, pos):
        """屏幕位置 → 视线落到毛坯顶面的 XY"""
        from freecad_addon.fc import cam_draw as DR

        p = self.view.getPoint(int(pos[0]), int(pos[1]))
        cam = self.view.getCameraNode()
        if cam is not None and cam.getTypeId().getName() == "PerspectiveCamera":
            c = cam.position.getValue()
            d = (p[0] - c[0], p[1] - c[1], p[2] - c[2])
        else:
            v = self.view.getViewDirection()
            d = (v[0], v[1], v[2])
        return DR.ray_plane((p[0], p[1], p[2]), d, self.z)

    def _on_mouse(self, cb):
        from pivy import coin

        ev = cb.getEvent()
        if coin.SoMouseButtonEvent.isButtonPressEvent(ev, coin.SoMouseButtonEvent.BUTTON2):
            cb.setHandled()
            self.finish()
            return
        if not coin.SoMouseButtonEvent.isButtonPressEvent(ev, coin.SoMouseButtonEvent.BUTTON1):
            return
        cb.setHandled()
        pp = cb.getPickedPoint()
        if pp is not None:
            q = pp.getPoint()
            q = (float(q[0]), float(q[1]))
        else:
            q = self.ray_point(ev.getPosition().getValue())
        if q is None:
            self.panel.status.setText(T("视线和毛坯顶面平行，点不到：转到俯视或斜着看再点"))
            return
        self.add(q)

    def _on_key(self, cb):
        from pivy import coin

        ev = cb.getEvent()
        if not coin.SoKeyboardEvent.isKeyPressEvent(ev, ev.getKey()):
            return
        k = ev.getKey()
        if k in (coin.SoKeyboardEvent.RETURN, coin.SoKeyboardEvent.PAD_ENTER):
            cb.setHandled()
            self.finish()
        elif k == coin.SoKeyboardEvent.ESCAPE:
            cb.setHandled()
            self.cancel()
        elif k == coin.SoKeyboardEvent.BACKSPACE:
            cb.setHandled()
            self.undo()

    def add(self, q):
        """加一个点（模型 XY；靠近零件顶点吸上）。多边形点回第一个点、矩形 / 圆够两个点就结束"""
        from freecad_addon.fc import cam_draw as DR

        q, _snapped = DR.snap_xy(q, self.verts, self.tol)
        if self.kind == "polygon" and len(self.pts) >= 3 and abs(q[0] - self.pts[0][0]) + abs(q[1] - self.pts[0][1]) <= self.tol:
            return self.finish()
        self.pts.append(q)
        self._refresh()
        if self.kind in ("rect", "circle") and len(self.pts) == 2:
            return self.finish()
        return None

    def undo(self):
        if self.pts:
            self.pts.pop()
            self._refresh()

    def cancel(self):
        self.stop()
        self.panel._drawer = None
        self.panel.status.setText(T("取消了画边界"))

    def finish(self):
        """结束：交给面板生成草图；点不对就提示、不结束（可以接着点或撤）"""
        from freecad_addon.fc import cam_draw as DR

        try:
            sk = self.panel.drawn(self.role, self.kind, list(self.pts))
        except DR.DrawError as exc:
            self.panel.status.setText(T(str(exc)))
            if self.kind in ("rect", "circle"):
                self.pts = []
                self._refresh()
            return None
        self.stop()
        self.panel._drawer = None
        return sk


def edit(obj):
    global _LAST
    if CO.is_op(obj):
        _LAST = OpPanel(obj)
    elif CO.is_job(obj):
        _LAST = JobPanel(obj)
    else:
        return None
    if FreeCADGui.Control.activeDialog():
        _close()
    FreeCADGui.Control.showDialog(_LAST)
    return _LAST


# ---------------------------------------------------------------- 作业
class JobPanel:
    def __init__(self, job):
        from PySide import QtWidgets

        from analysis.cam import machines, postproc, power

        self.job = job
        self.result = None
        self.draft_doc = None
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("问渠CAM 作业"))
        lay = QtWidgets.QVBoxLayout(self.form)
        f = QtWidgets.QFormLayout()
        self.machine = QtWidgets.QComboBox()
        kind = "lathe" if job.Kind == "turn" else "mill"
        kinds = ("lathe", "mill_turn") if job.Kind == "turn" else ("mill",)      # 3+2 五轴、车铣中心也能选（ADR-0106 C2a、C2b）
        for m in machines.all_machines():
            if m["kind"] in kinds:
                self.machine.addItem(N(m["name"]), m["id"])
        self.machine.setCurrentIndex(max(self.machine.findData(job.Machine), 0))
        f.addRow(T("机床"), self.machine)
        self.post = QtWidgets.QComboBox()
        posts = postproc.posts()                   # 内置 + 用户后处理配置（ADR-0109）
        from assist import cam_edition

        pro = cam_edition.pro_allowed()
        for c in postproc.available(kind):           # 免费版：FANUC 以外的标“专业版”，选了算的时候会写明要授权
            tag = "" if pro or c in cam_edition.FREE_POSTS else T("（专业版）")
            self.post.addItem(N(posts[c]["name"]) + ("" if posts[c]["verified"] else T("（未经实机验证）")) + tag, c)
        from analysis.cam import postcfg

        bad = postcfg.problems()
        if bad:                                     # 不合格的用户配置：不列进来，提示写明哪个文件、哪一项
            self.post.setToolTip(T("这些后处理配置没列进来：") + "\n" + "\n".join(bad))
        self.post.setCurrentIndex(max(self.post.findData(job.Post), 0))
        f.addRow(T("数控系统"), self.post)
        self.kienzle = QtWidgets.QComboBox()
        for r in power.rows():
            name = (r["material_cn"] if lang() == "zh" else "") or T(r["material"])
            self.kienzle.addItem(T("{} · {}（ISO {}）").format(r["key"], name, r["iso_group"] or "—"), r["key"])
        self.kienzle.setCurrentIndex(max(self.kienzle.findData(job.Kienzle), 0))
        f.addRow(T("工件材料"), self.kienzle)
        self.library = QtWidgets.QComboBox()            # 示例库 + 用户刀具库（刀具库窗口建的）；也可以直接填别处的文件路径
        self.library.setEditable(True)
        from freecad_addon.gui import cam_library

        for name, path in cam_library.library_choices():
            self.library.addItem(name, path)
        i = self.library.findData(job.ToolLibrary)
        if i >= 0:
            self.library.setCurrentIndex(i)
        else:
            self.library.setEditText(job.ToolLibrary)
        self.library.setToolTip(T("刀具库：示例刀具库（虚构）或“刀具库…”窗口里建的；也可以填刀具库文件的路径"))
        f.addRow(T("刀具库"), self.library)
        self.fixture = QtWidgets.QLineEdit(job.Fixture)
        self.fixture.setPlaceholderText(T("卡爪：夹持长度, 外径 mm") if job.Kind == "turn" else T("平口钳：夹持高度 mm（空 = 不画钳口）"))
        f.addRow(T("夹具"), self.fixture)
        self.threads = QtWidgets.QPlainTextEdit()
        self.threads.setMaximumHeight(48)
        self.lengths = QtWidgets.QLineEdit()
        self.offset = QtWidgets.QDoubleSpinBox()
        if job.Kind == "turn":
            th = CO._js(job, "PartData", {}).get("threads") or []
            self.threads.setPlainText("\n".join(CO.thread_text(t) for t in th))
            self.threads.setPlaceholderText(T("每行：Z 起, Z 止, 大径, 螺距[, 内][, 1:16][, 2 头][, R | NPT]（起刀处要在端面或退刀槽）"))
            f.addRow(T("螺纹"), self.threads)
            self.parting = QtWidgets.QDoubleSpinBox()
            self.parting.setRange(0, 10)
            self.parting.setDecimals(1)
            self.parting.setValue(float((CO._js(job, "PartData", {}).get("parting") or {}).get("tool_w", 0.0)))
            self.parting.setToolTip(T("棒料上车完切下来：切断刀宽 mm；0 = 不切断（毛坯是单件料）"))
            f.addRow(T("切断刀宽 mm（0 = 不切断）"), self.parting)
            self.cycles = QtWidgets.QCheckBox(T("正式程序用固定循环（G71 / G70 / G76）"))
            self.cycles.setToolTip(T("FANUC、广数：粗精车、车螺纹写成循环，程序短；仿真按同样的展开规则走。西门子照样出直线段"))
            self.cycles.setChecked(bool(getattr(job, "Cycles", False)))
            f.addRow("", self.cycles)
            self.tailstock = QtWidgets.QCheckBox(T("用尾座顶尖顶住右端"))     # 平缝机卡点 ⑨（ADR-0322）
            self.tailstock.setToolTip(T("细长轴用尾座：悬伸不再按悬臂提示让刀；右端端面、中心孔要在顶上之前车好，"
                                        "检查清单会提醒右端留出顶尖的位置"))
            self.tailstock.setChecked(bool(getattr(job, "Tailstock", False)))
            f.addRow("", self.tailstock)
        else:
            self.lengths.setText(", ".join(f"{k}={v:g}" for k, v in CO._js(job, "ToolLengths", {}).items()))
            self.lengths.setPlaceholderText(T("铣刀刀长：刀具 id=长度, …，如 EM10=120, DR8.5=140"))
            f.addRow(T("刀长 mm"), self.lengths)
            self.offset.setRange(-1000, 2000)
            self.offset.setValue(job.WorkOffsetZ)
            f.addRow(T("工件顶面离工作台 mm"), self.offset)
            self.stock_model = QtWidgets.QComboBox()      # 毛坯模型（ADR-0286）
            self.stock_model.addItem(T("（无：按包围盒 + 余量）"), "")
            cur = getattr(getattr(job, "StockModel", None), "Name", "")
            part = getattr(job.Model, "Name", "")
            for o in job.Document.Objects:
                sh = getattr(o, "Shape", None)
                if o.Name == part or CO.is_job(o) or CO.is_setup(o) or CO.is_op(o) or sh is None or sh.isNull() or not sh.Solids:
                    continue
                self.stock_model.addItem(f"{o.Label} ({o.Name})", o.Name)
            self.stock_model.setCurrentIndex(max(self.stock_model.findData(cur), 0))
            self.stock_model.setToolTip(T("铸锻件、上一道工序的工件、圆棒等实体当毛坯；选了下面三项余量不用，整机仿真按模型顶面算（ADR-0286）"))
            f.addRow(T("毛坯模型"), self.stock_model)
            self.stock_top = QtWidgets.QDoubleSpinBox()
            self.stock_top.setRange(0, 50)
            self.stock_top.setDecimals(2)
            self.stock_top.setValue(float(getattr(job, "StockTop", 0.0)))
            self.stock_top.setToolTip(T("毛坯顶面高出零件顶面多少；大于 0 时规则起草第一道是面铣"))
            f.addRow(T("面铣余量 mm（0 = 不面铣）"), self.stock_top)
            self.stock_side, self.stock_bottom = QtWidgets.QDoubleSpinBox(), QtWidgets.QDoubleSpinBox()
            for w, prop in ((self.stock_side, "StockSide"), (self.stock_bottom, "StockBottom")):
                w.setRange(0, 200)
                w.setDecimals(2)
                w.setValue(float(getattr(job, prop, 0.0)))
            self.stock_side.setToolTip(T("毛坯比零件包围盒 X、Y 每边大多少；大于 0 时外轮廓按余量自动分几圈铣掉，规则起草加外轮廓（ADR-0284）"))
            self.stock_bottom.setToolTip(T("毛坯底面低于零件底面多少（翻面装夹再铣）；整机仿真、平口钳按它算"))
            f.addRow(T("毛坯四周余量 mm"), self.stock_side)
            f.addRow(T("毛坯底面余量 mm"), self.stock_bottom)

            def _gray(_i=0):
                on = not self.stock_model.currentData()
                for w in (self.stock_top, self.stock_side, self.stock_bottom):
                    w.setEnabled(on)
            self.stock_model.currentIndexChanged.connect(_gray)
            _gray()
            # 工件坐标（ADR-0332，对标清单 H9）：选面朝上、绕 Z 转、原点放毛坯角点 / 中心 / 选的点
            w = CO._js(job, "PartData", {}).get("wcs") or {}
            self.wcs_orient, self.wcs_rot, self.wcs_origin = QtWidgets.QComboBox(), QtWidgets.QComboBox(), QtWidgets.QComboBox()
            for text, key in ((T("模型坐标"), "model"), (T("选的平面朝上（可再选一条直线边定 X）"), "face")):
                self.wcs_orient.addItem(text, key)
            for a in (0, 90, 180, 270):
                self.wcs_rot.addItem(f"{a}°", a)
            for text, key in ((T("模型原点"), "model"), (T("毛坯左前角"), "lf"), (T("毛坯右前角"), "rf"), (T("毛坯左后角"), "lb"),
                              (T("毛坯右后角"), "rb"), (T("毛坯中心"), "center"), (T("选的点（顶点或圆边圆心）"), "point")):
                self.wcs_origin.addItem(text, key)
            self.wcs_orient.setCurrentIndex(max(self.wcs_orient.findData(w.get("orient", "model")), 0))
            self.wcs_rot.setCurrentIndex(max(self.wcs_rot.findData(round(float(w.get("rot_z", 0)))), 0))
            self.wcs_origin.setCurrentIndex(max(self.wcs_origin.findData(w.get("origin", "model")), 0))
            self.wcs_btn = QtWidgets.QPushButton(T("按当前选择设定工件坐标"))
            self.wcs_btn.setToolTip(T("先在三维视图里选好：平面定朝上（Z），直线边定 X，顶点或圆边定原点；Z0 在零件顶面。"
                                      "零件按设定摆成“（工件坐标）”副本，原零件隐藏、不动（ADR-0332）"))
            self.wcs_btn.clicked.connect(self.do_wcs)
            row = QtWidgets.QHBoxLayout()
            for wdg in (self.wcs_orient, self.wcs_rot, self.wcs_origin):
                row.addWidget(wdg)
            f.addRow(T("工件坐标"), row)
            self.flip_btn = QtWidgets.QPushButton(T("建翻面作业"))       # ADR-0333
            self.flip_btn.setToolTip(T("建第二个作业铣底面：同一零件底面朝上，毛坯 = 零件 + 零件底面以下的料（底面余量或毛坯模型），"
                                       "机床、系统、刀具库照抄，工序要另起草（ADR-0333）"))
            self.flip_btn.clicked.connect(self.do_flip)
            self.flip_res = QtWidgets.QCheckBox(T("翻面毛坯用加工结果"))      # ADR-0336
            self.flip_res.setToolTip(T("勾上：先按本作业的回放切一遍，翻面毛坯取真实的加工结果（没铣到的料都在）；"
                                       "不勾：按“零件底面以上已铣完”推算（ADR-0333）"))
            self.flip_res.setChecked(any(CO.ops(s) for s in CO.setups(job)))
            self.next_btn = QtWidgets.QPushButton(T("建下一作业（毛坯 = 加工结果）"))   # ADR-0336
            self.next_btn.setToolTip(T("同一零件、同一工件坐标（原点不动）再建一个作业，毛坯取本作业的加工结果；"
                                       "用于粗精分机床、换夹具接着铣（ADR-0336）"))
            self.next_btn.clicked.connect(self.do_next)
            brow = QtWidgets.QHBoxLayout()
            brow.addWidget(self.wcs_btn)
            brow.addWidget(self.flip_btn)
            brow.addWidget(self.flip_res)
            brow.addWidget(self.next_btn)
            f.addRow("", brow)
        lay.addLayout(f)
        self.rule = QtWidgets.QPushButton(T("规则起草"))
        self.rule.clicked.connect(lambda: self.do_draft(False))
        self.ai = QtWidgets.QPushButton(T("AI 起草"))
        self.ai.clicked.connect(lambda: self.do_draft(True))
        self.calc = QtWidgets.QPushButton(T("计算并检查"))
        self.calc.clicked.connect(self.do_calculate)
        self.save = QtWidgets.QPushButton(T("保存程序与工艺卡…"))
        self.save.clicked.connect(self.save_dialog)
        self.replay = QtWidgets.QPushButton(T("回放…"))
        self.replay.setToolTip(T("按程序回放：刀具怎么走、在哪一行撞；程序窗口与刀路联动；算完看色差"))
        self.replay.clicked.connect(self.open_replay)
        self.diff = QtWidgets.QPushButton(T("程序对比…"))
        self.diff.setToolTip(T("两版程序差在哪：刀具、转速、进给、哪几行刀路不同、时间差（顺序号、注释、写法不同不算差别）"))
        self.diff.clicked.connect(self.compare_dialog)
        self.push = QtWidgets.QPushButton(T("推送质量服务器…"))
        self.push.setToolTip(T("把放行的程序发到问渠质量：质量人员批准后才算受控版本，上机前可在质量平台核对（ADR-0265）"))
        self.push.clicked.connect(self.push_dialog)
        self.offset_btn = QtWidgets.QPushButton(T("刀补提议…"))   # 不叫 offset：铣削作业的 self.offset 是“工件顶面离工作台”
        self.offset_btn.setToolTip(T("按质量服务器的实测值起草刀补提议，六条检查一起发给质量人员批准；问渠 CAM 不写机床（ADR-0265 65c）"))
        self.offset_btn.clicked.connect(self.offset_dialog)
        self.applied = QtWidgets.QPushButton(T("已批准刀补…"))
        self.applied.setToolTip(T("质量批准了、还没上机床的刀补；在机床上改完后在这里回报加工记录号"))
        self.applied.clicked.connect(self.applied_dialog)
        self.probe_in = QtWidgets.QPushButton(T("读入测头结果…"))
        self.probe_in.setToolTip(T("读入机床打印出来的测头测量结果（雷尼绍打印宏），按程序里写的气泡号发给质量确认（ADR-0265 65d）"))
        self.probe_in.clicked.connect(self.probe_dialog)
        # 按钮分三行（平缝机卡点 ⑩：十个排一行，任务栏 1000 像素宽挤不下）：编程 / 程序 / 质量（ADR-0322）
        grid = QtWidgets.QGridLayout()
        for r, btns in enumerate(((self.rule, self.ai, self.calc, self.replay), (self.diff, self.save),
                                  (self.push, self.offset_btn, self.applied, self.probe_in))):
            for c, b in enumerate(btns):
                b.setMinimumWidth(0)
                grid.addWidget(b, r, c)
        self.button_grid = grid
        lay.addLayout(grid)
        self.summary = QtWidgets.QLabel("")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.checks = QtWidgets.QListWidget()
        self.checks.setMinimumHeight(160)
        lay.addWidget(self.checks)
        self.ack = QtWidgets.QPushButton(T("确认勾选的未知项并重算"))      # P0-3：未知项逐条勾选确认，写进程序头
        self.ack.setToolTip(T("未知项是没有数据、没查的地方：逐条看过、确认可以接受后勾选；全部确认才能保存正式程序"))
        self.ack.clicked.connect(self.do_acknowledge)
        lay.addWidget(self.ack)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.show_result()

    def apply(self):
        with CO.undoable(self.job.Document, "修改作业设置"):      # 一次“应用”是一个撤销步骤（ADR-0234）
            self._apply()

    def _apply(self):
        j = self.job
        j.Machine, j.Post, j.Kienzle = self.machine.currentData(), self.post.currentData(), self.kienzle.currentData()
        i = self.library.findText(self.library.currentText())
        j.ToolLibrary = self.library.itemData(i) if i >= 0 else self.library.currentText().strip()
        j.Fixture = self.fixture.text().strip()
        if j.Kind == "turn":
            d = CO._js(j, "PartData", {})
            d["threads"] = CO.parse_threads(self.threads.toPlainText())
            if self.parting.value() > 0:
                d["parting"] = {"tool_w": self.parting.value()}
            else:
                d.pop("parting", None)
            j.PartData = json.dumps(d, ensure_ascii=False)
            if not hasattr(j, "Cycles"):
                j.Proxy.setup(j)
            j.Cycles = self.cycles.isChecked()
            j.Tailstock = self.tailstock.isChecked()
            CO.sync_machine(j)                    # 双主轴、两个刀架：装夹名、背面刀号（ADR-0106 C4d）
        else:
            lengths = {}
            for piece in self.lengths.text().replace("，", ",").split(","):
                if "=" in piece:
                    k, v = piece.split("=", 1)
                    lengths[k.strip()] = float(v)
            j.ToolLengths = json.dumps(lengths)
            j.WorkOffsetZ = self.offset.value()
            if not hasattr(j, "StockModel"):         # Q3a、ADR-0284、0286 以前存的文档
                j.Proxy.setup(j)
            name = self.stock_model.currentData() or ""
            j.StockModel = j.Document.getObject(name) if name else None
            j.StockTop = self.stock_top.value()
            j.StockSide = self.stock_side.value()
            j.StockBottom = self.stock_bottom.value()

    def do_wcs(self):
        """按面板的方向、绕 Z 转、原点和三维视图里的选择设工件坐标（ADR-0332）"""
        picks = [(sel.Object, sub) for sel in FreeCADGui.Selection.getSelectionEx() for sub in sel.SubElementNames]
        try:
            self.apply()
            spec = CO.set_wcs(self.job, self.wcs_orient.currentData(), self.wcs_rot.currentData(), self.wcs_origin.currentData(), picks)
            from analysis.cam import wcs

            self.status.setText(T(wcs.describe(spec) or "工件坐标：模型坐标、模型原点（还原成原零件）"))
        except CO.CamObjError as exc:
            self.status.setText(T(str(exc)))

    def do_flip(self):
        """从这个铣削作业建翻面作业（ADR-0333）"""
        try:
            self.apply()
            if self.flip_res.isChecked():
                nj, note = _busy("按加工结果建翻面作业", CO.flip_job, self.job, True)
            else:
                nj, note = CO.flip_job(self.job)
            self.status.setText(T("已建翻面作业：{}").format(nj.Label) + ("；" + T(note) if note else "")
                                + T("。在加工树里双击它，规则起草第一道就是面铣掉底面余量"))
        except (CO.CamObjError, cam_progress.Cancelled) as exc:
            self.status.setText(T(str(exc)))

    def do_next(self):
        """毛坯取本作业的加工结果，建下一作业（ADR-0336）"""
        try:
            self.apply()
            nj = _busy("按加工结果建下一作业", CO.next_job, self.job)
            self.status.setText(T("已建下一作业：{}").format(nj.Label) + T("。毛坯是本作业的加工结果，在加工树里双击它起草工序"))
        except (CO.CamObjError, cam_progress.Cancelled) as exc:
            self.status.setText(T(str(exc)))

    def do_draft(self, use_ai: bool):
        try:
            self.apply()
            client = None
            if use_ai:
                from freecad_addon.fc import fem_flow

                if self.job.Kind != "turn":
                    raise CO.CamObjError("铣削件的 AI 起草还没有（C1 先做车削件），请用规则起草")
                client = fem_flow.llm_client()
            self.draft_doc = _busy("AI 起草工序", CO.draft, self.job, client)
            n = sum(len(CO.ops(s)) for s in CO.setups(self.job))
            notes = self.draft_doc.get("notes") or []
            self.status.setText(T("起草了 {} 道工序（草稿）：在模型树里双击逐个确认").format(n)
                                + ("\n" + "\n".join(T(x) for x in notes) if notes else ""))
        except Exception as exc:  # noqa: BLE001 — 显示给用户
            self.status.setText(T(str(exc)))

    def do_calculate(self):
        try:
            self.apply()
            self.result = _busy("计算并检查", CO.calculate, self.job)
            self.job.Document.recompute()
            self.show_result()
            pend = len(CO._js(self.job, "Result", {}).get("unconfirmed") or [])
            self.status.setText(T("算完；可以保存程序") if json.loads(self.job.Programs or "{}") else
                                T("程序已算好，还有 {} 项未知没确认，不能保存：在上面逐条勾选、确认").format(pend) if pend else
                                T("没有正式程序：看上面的检查项"))
        except Exception as exc:  # noqa: BLE001
            self.status.setText(T(str(exc)))

    def show_result(self):
        from PySide import QtCore, QtGui, QtWidgets

        res = CO._js(self.job, "Result", {})
        self.summary.setText("\n".join(T(x) for x in res.get("summary") or []))
        self.checks.clear()
        pend = {u["id"] for u in res.get("unconfirmed") or []}
        for c in res.get("checks") or []:
            uid = CO.unknown_id(c["text"]) if c["level"] == "unknown" else None
            it = QtWidgets.QListWidgetItem((f"{uid} " if uid else "") + T(c["text"]))
            it.setForeground(QtGui.QColor(COLORS.get(c["level"], "#000000")))
            if uid in pend:
                it.setData(QtCore.Qt.UserRole, uid)
                it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
                it.setCheckState(QtCore.Qt.Unchecked)
            self.checks.addItem(it)
        self.ack.setEnabled(bool(pend))
        self.save.setEnabled(bool(json.loads(self.job.Programs or "{}")))
        self.push.setEnabled(self.result is not None and bool(json.loads(self.job.Programs or "{}")))
        self.replay.setEnabled(bool(json.loads(getattr(self.job, "Replay", "") or "[]")))

    def do_acknowledge(self):
        """勾选了的未知项记进作业（编号），重算：全部确认了才出能保存的正式程序（P0-3）"""
        from PySide import QtCore

        ticked = [self.checks.item(i).data(QtCore.Qt.UserRole) for i in range(self.checks.count())
                  if self.checks.item(i).data(QtCore.Qt.UserRole) and self.checks.item(i).checkState() == QtCore.Qt.Checked]
        if not ticked:
            self.status.setText(T("没有勾选未知项：逐条看过后勾选再点"))
            return
        old = json.loads(getattr(self.job, "AckUnknowns", "") or "[]")
        CO.acknowledge_unknowns(self.job, list(old) + ticked)
        self.do_calculate()

    def open_replay(self):
        from freecad_addon.gui import cam_replay

        cam_replay.install_observer()
        return cam_replay.open_for(self.job)

    def save_to(self, folder, *, card: bool = True, lang: str = "zh"):
        from pathlib import Path

        from freecad_addon.core import cam_study as S

        progs = json.loads(self.job.Programs or "{}")
        if not progs:
            raise CO.CamObjError("没有可以保存的正式程序（工序还有草稿、整机仿真没通过，或没算）")
        out = Path(folder)
        out.mkdir(parents=True, exist_ok=True)
        files = []
        for name, text in progs.items():
            (out / name).write_text(text, encoding="utf-8")
            files.append(out / name)
        if card and self.result is not None:
            files += [f for f in S.save(self.result, out, draft_doc=CO.card_doc(self.job), lang=lang) if f.suffix != ".nc"]
        return files

    def quality_messages(self):
        """每个程序的放行报文与缺项（ADR-0265 65a）：[(第几个, 报文或 None, 缺项)]"""
        from analysis.cam import quality_link as Q

        if self.result is None:
            raise CO.CamObjError("先“计算并检查”，出了正式程序再推送")
        n = len((self.result.get("data") or {}).get("programs") or [])
        return [(k, *Q.program(self.result, k)) for k in range(n)]

    def quality_table(self):
        """工序表与特性对应报文与缺项（ADR-0265 65b）：(报文或 None, 缺项)"""
        from analysis.cam import quality_link as Q

        if self.result is None:
            raise CO.CamObjError("先“计算并检查”，出了正式程序再推送")
        plan, chars, errs = CO.quality_plan(self.job, self.result)
        doc, miss = Q.operations(self.result, plan, chars)
        return (None, errs + miss) if errs else (doc, miss)

    def push_to_quality(self, *, opener=None) -> list[str]:
        """把能发的程序发到质量服务器，程序都发了再发工序表；返回每项一行结果（发了 / 没发及原因）。日志写在文档旁。"""
        from pathlib import Path

        from analysis.cam import quality_link as Q
        from freecad_addon.core import quality_client as C

        doc_file = getattr(self.job.Document, "FileName", "") or ""
        log = Path(doc_file).with_name(Path(doc_file).stem + f".{self.job.Name}.cam-quality.jsonl") if doc_file else None
        out, all_sent, sent = [], True, []
        for k, msg, miss in self.quality_messages():
            if msg is None:
                all_sent = False
                out.append(T("第 {n} 个程序没发：").format(n=k + 1) + "；".join(T(m) for m in miss))
                continue
            ans = C.send_program(msg, log=log, opener=opener)
            sent.append(msg)
            state = T("已有同一版本，没有重复加") if ans.get("duplicate") else T("已发，等质量人员批准")
            out.append(_line(Q.summary(msg, _en()), state))
        table, miss = self.quality_table()
        if table is None or not all_sent:
            why = miss if table is None else [T("程序没全发出去，工序表不发")]
            out.append(T("工序表没发：") + "；".join(T(m) for m in why))
            return out
        ans = C.send_operations(table, log=log, opener=opener)
        state = T("和上次一样，没有重复加") if ans.get("duplicate") else T("已发")
        out.append(_line(Q.ops_summary(table, _en()), state))
        return out + self.send_first_pieces(table, sent, log=log, opener=opener)

    def first_piece_changes(self, table, progs):
        """和上次发出时比，哪些工序换了刀、程序或夹具（ADR-0265 65c）：(变更 [(工序号, 种类, 说明)], 这次的状态)"""
        import json

        from analysis.cam import quality_link as Q

        now = Q.snapshot(table, progs, CO.tool_ids(self.job), self.job.Fixture)
        try:
            before = json.loads(getattr(self.job, "QualitySent", "") or "{}")
        except ValueError:
            before = {}
        return Q.changes(before, now, _en()), now

    def send_first_pieces(self, table, progs, *, log=None, opener=None) -> list[str]:
        """换刀、换程序、换夹具的工序开首件：质量放行首件前不收这道工序的合格品。全部发出去才记下这次的状态。"""
        import json

        from analysis.cam import quality_link as Q
        from freecad_addon.core import quality_client as C

        changes, now = self.first_piece_changes(table, progs)
        machine = table["operations"][0]["machine"] if table["operations"] else ""
        out = []
        for no, kind, detail in changes:
            doc, miss = Q.first_piece(table["item_code"], no, machine, kind, detail)
            if doc is None:
                out.append(T("首件没开：") + "；".join(T(m) for m in miss))
                return out
            ans = C.send_first_piece(doc, log=log, opener=opener)
            state = T("已开着，没有重复开") if ans.get("duplicate") else T("已开，质量放行首件前不收合格品")
            out.append(T("工序 {no} 首件（{detail}）：").format(no=no, detail=T(detail)) + state)
        self.job.QualitySent = json.dumps(now, ensure_ascii=False, sort_keys=True)
        return out

    def push_dialog(self):
        from PySide import QtWidgets

        from analysis.cam import quality_link as Q
        from freecad_addon.core import quality_client as C

        try:
            rows = self.quality_messages()
            table, tmiss = self.quality_table()
        except CO.CamObjError as exc:
            self.status.setText(T(str(exc)))
            return None
        ready = [Q.summary(m, _en()) for _, m, _ in rows if m is not None]
        blocked = [T("第 {n} 个程序：").format(n=k + 1) + "；".join(T(x) for x in miss) for k, m, miss in rows if m is None]
        if table is not None and not blocked:
            ready.append(Q.ops_summary(table, _en()))
            changes, _ = self.first_piece_changes(table, [m for _, m, _ in rows])
            ready += [T("工序 {no} 要开首件：").format(no=no) + T(detail) for no, _, detail in changes]
        else:
            blocked.append(T("工序表：") + "；".join(T(x) for x in (tmiss or [T("程序没全发出去，工序表不发")])))
        if not ready:
            QtWidgets.QMessageBox.information(self.form, T("推送质量服务器"), "\n".join(blocked))
            return None
        url, _ = C.server()
        text = T("发到 {url}：").format(url=url or T("（没填质量服务器）")) + "\n" + "\n".join(ready)
        if blocked:
            text += "\n\n" + T("这些不发：") + "\n" + "\n".join(blocked)
        if QtWidgets.QMessageBox.question(self.form, T("推送质量服务器"), text) != QtWidgets.QMessageBox.Yes:
            return None
        try:
            lines = self.push_to_quality()
        except C.QualityError as exc:
            QtWidgets.QMessageBox.warning(self.form, T("推送质量服务器"), T(str(exc)))
            return None
        self.status.setText("\n".join(lines))
        return lines

    def offset_proposal(self, k: int, tool_no: int, register: str, axis: str, meas_mode: str, delta_mm: float, by: str, *,
                        characteristic: str = "", reason: str = "", feature: str | None = None, side: str | None = None):
        """刀补提议报文与缺项（ADR-0265 65c）：依据 = 这台机床、这个程序、这把刀最近的加工记录；六条检查原样带上。"""
        from analysis.cam import quality_link as Q

        if self.result is None:
            raise CO.CamObjError("先“计算并检查”，出了正式程序再推送")
        ctx = CO.offset_context(self.job, self.result, k, tool_no, register, axis, meas_mode, feature, side)
        prop = {"register": register, "axis": axis, "delta_mm": delta_mm, "basis": ctx.pop("basis_ids"), "by": by}
        plan, _, _ = CO.quality_plan(self.job, self.result)
        operation = plan[k]["operation"] if k < len(plan) else ""
        return Q.offset(prop, ctx, item_code=(self.result.get("setup") or {}).get("item") or self.job.Item,
                        operation=operation, characteristic=characteristic, reason=reason)

    def _log_path(self):
        from pathlib import Path

        doc_file = getattr(self.job.Document, "FileName", "") or ""
        return Path(doc_file).with_name(Path(doc_file).stem + f".{self.job.Name}.cam-quality.jsonl") if doc_file else None

    def offset_dialog(self):
        from PySide import QtWidgets

        from analysis.cam import govern as G
        from analysis.cam import quality_link as Q
        from freecad_addon.core import quality_client as C

        if self.result is None:
            self.status.setText(T("先“计算并检查”，出了正式程序再推送"))
            return None
        progs = (self.result.get("data") or {}).get("programs") or []
        dlg = QtWidgets.QDialog(self.form)
        dlg.setWindowTitle(T("刀补提议"))
        form = QtWidgets.QFormLayout(dlg)
        prog = QtWidgets.QComboBox()
        for i, p in enumerate(progs):
            prog.addItem(f"{i + 1}. {T(p.get('title', ''))}", i)
        tno = QtWidgets.QSpinBox()
        tno.setRange(1, 999)
        reg = QtWidgets.QLineEdit()
        reg.setPlaceholderText(T("寄存器，如 T0101、D15、H15"))
        axis = QtWidgets.QComboBox()
        axis.addItems(["X", "Z"] if self.job.Kind == "turn" else ["R", "Z"])
        mmode = QtWidgets.QComboBox()
        mmode.addItem(T("测得值是直径"), "diameter")
        mmode.addItem(T("测得值是半径或单边"), "radius")
        fside = QtWidgets.QComboBox()                 # ADR-0282：半径补偿的方向看特征是外还是内
        fside.addItem(T("没选（方向判不了）"), None)
        fside.addItem(T("外轮廓 / 外圆"), "outer")
        fside.addItem(T("内孔 / 型腔"), "inner")
        char = QtWidgets.QLineEdit()
        char.setPlaceholderText(T("图纸特性的气泡号"))
        delta = QtWidgets.QDoubleSpinBox()
        delta.setDecimals(4)
        delta.setRange(-99.0, 99.0)
        delta.setSingleStep(0.001)
        reason = QtWidgets.QLineEdit()
        note = QtWidgets.QLabel("")
        note.setWordWrap(True)
        drafted = {"by": "person", "value": None}
        draft = QtWidgets.QPushButton(T("取实测值，按规则起草"))

        def do_draft():
            try:
                vals = C.measurements(self.result.get("setup", {}).get("item") or self.job.Item, char.text().strip())
            except C.QualityError as exc:
                note.setText(T(str(exc)))
                return
            mode = CO.offset_context(self.job, self.result, prog.currentData(), tno.value(), reg.text().strip(),
                                     axis.currentText(), mmode.currentData())["registers"][reg.text().strip()]["mode"]
            sign, why = G.direction(reg.text().strip(), axis.currentText(), fside.currentData())
            if sign is None:
                note.setText(T(why))
                return
            d, why = Q.rule_delta(vals.get("values") or [], reg_mode=mode, meas_mode=mmode.currentData(), sign=sign)
            note.setText(T(why))
            if d is not None:
                delta.setValue(d)
                drafted.update(by="rule", value=d)
                reason.setText(T(why))

        draft.clicked.connect(do_draft)
        for label, w in ((T("正式程序"), prog), (T("刀号 T"), tno), (T("寄存器"), reg), (T("补偿轴"), axis), (T("测量"), mmode), (T("特征在外还是在内"), fside),
                         (T("特性"), char), ("", draft), (T("改动 mm"), delta), (T("理由"), reason), ("", note)):
            form.addRow(label, w)
        box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        form.addRow(box)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return None
        by = "rule" if drafted["value"] is not None and abs(delta.value() - drafted["value"]) < 1e-9 else "person"
        try:
            doc, miss = self.offset_proposal(prog.currentData(), tno.value(), reg.text().strip(), axis.currentText(),
                                             mmode.currentData(), delta.value(), by, characteristic=char.text().strip(),
                                             reason=reason.text().strip(), side=fside.currentData())
        except CO.CamObjError as exc:
            self.status.setText(T(str(exc)))
            return None
        if doc is None:
            QtWidgets.QMessageBox.information(self.form, T("刀补提议"), T("不发：") + "\n" + "\n".join(T(m) for m in miss))
            return None
        word = {"pass": T("通过"), "fail": T("没过"), "unknown": T("未知")}
        text = (f"{doc['machine']} {doc['tool']} {doc['register']} {doc['axis']} {doc['delta_mm']:+.4f} mm\n"
                + "\n".join(f"{c['no']}. {word[c['result']]}：{T(c['text'])}" for c in doc["checks"])
                + "\n\n" + T("没过的质量人员批不了；未知的要批准人写理由。发出去吗？"))
        if QtWidgets.QMessageBox.question(self.form, T("刀补提议"), text) != QtWidgets.QMessageBox.Yes:
            return None
        try:
            ans = C.send_offset(doc, log=self._log_path())
        except C.QualityError as exc:
            QtWidgets.QMessageBox.warning(self.form, T("刀补提议"), T(str(exc)))
            return None
        self.status.setText(T("刀补提议已发（第 {id} 号），等质量人员批准").format(id=ans.get("id")))
        return ans

    def applied_dialog(self):
        from PySide import QtWidgets

        from freecad_addon.core import quality_client as C

        try:
            rows = C.approved_offsets(self.job.Machine)
        except C.QualityError as exc:
            QtWidgets.QMessageBox.warning(self.form, T("已批准刀补"), T(str(exc)))
            return None
        if not rows:
            QtWidgets.QMessageBox.information(self.form, T("已批准刀补"), T("这台机床没有批准了、待上机床的刀补"))
            return None
        names = [f"{r['id']}: {r['tool']} {r['register']} {r['axis']} {r['delta_mm']:+.4f} mm（{r.get('decided_by', '')}）" for r in rows]
        pick, ok = QtWidgets.QInputDialog.getItem(self.form, T("已批准刀补"), T("在机床上改好的是哪一条"), names, 0, False)
        if not ok:
            return None
        rec, ok = QtWidgets.QInputDialog.getText(self.form, T("已批准刀补"), T("改完写下的加工记录号（cam-record）"))
        if not ok or not rec.strip():
            return None
        try:
            ans = C.offset_applied(rows[names.index(pick)]["id"], rec.strip(), log=self._log_path())
        except C.QualityError as exc:
            QtWidgets.QMessageBox.warning(self.form, T("已批准刀补"), T(str(exc)))
            return None
        self.status.setText(T("已回报：第 {id} 号刀补上了机床，加工记录 {rec}").format(id=ans.get("id"), rec=rec.strip()))
        return ans

    def probe_docs(self, text: str, *, lot_no: str = "") -> list[tuple]:
        """打印输出 → 每件的测头结果报文：[(报文或 None, 缺项, 提示)]。用哪个程序：正式程序里有要打印的测量项的那个
        （只有一个时直接用；不止一个时按打印的特征对得上的那个，都对得上就不猜，报缺项）。"""
        from analysis.cam import quality_link as Q

        if self.result is None:
            raise CO.CamObjError("先“计算并检查”，出了正式程序再推送")
        comps = Q.parse_printout(text)
        if not comps:
            return [(None, ["文件里没有雷尼绍打印宏的输出（“COMPONENT NO … FEATURE NO …”）"], [])]
        progs = (self.result.get("data") or {}).get("programs") or []
        ks = [k for k, p in enumerate(progs) if Q.print_plan((p.get("release") or {}).get("text"))]
        plan, _, _ = CO.quality_plan(self.job, self.result)
        out = []
        for c in comps:
            fit = [k for k in ks if set(c["features"]) <= {x["feature"] for x in Q.print_plan(progs[k]["release"]["text"])}]
            if len(fit) != 1:
                why = "没有哪个程序要打印这些特征" if not fit else "不止一个程序对得上，分不清是哪个程序打的"
                out.append((None, [T("件号 {c}：").format(c=c["component"]) + T(why)], []))
                continue
            k = fit[0]
            op = plan[k]["operation"] if k < len(plan) else ""
            out.append(Q.probe_results(self.result, k, c, operation=op, lot_no=lot_no))
        return out

    def probe_dialog(self):
        from pathlib import Path

        from PySide import QtWidgets

        from analysis.cam import quality_link as Q
        from freecad_addon.core import quality_client as C

        fn, _ = QtWidgets.QFileDialog.getOpenFileName(self.form, T("测头结果文件"), "", T("文本 (*.txt *.prn *.lst *.out);;所有文件 (*)"))
        if not fn:
            return None
        lot, ok = QtWidgets.QInputDialog.getText(self.form, T("读入测头结果"), T("批号（可不填）"))
        if not ok:
            return None
        try:
            rows = self.probe_docs(Path(fn).read_text(encoding="utf-8", errors="replace"), lot_no=lot.strip())
        except (CO.CamObjError, OSError) as exc:
            self.status.setText(T(str(exc)))
            return None
        ready = [d for d, _, _ in rows if d is not None]
        text = "\n".join(Q.probe_summary(d, _en()) for d in ready)
        notes = [T(n) for _, _, ns in rows for n in ns] + [T(m) for d, ms, _ in rows if d is None for m in ms]
        if notes:
            text += "\n\n" + "\n".join(notes)
        if not ready:
            QtWidgets.QMessageBox.information(self.form, T("读入测头结果"), text)
            return None
        if QtWidgets.QMessageBox.question(self.form, T("读入测头结果"), text + "\n\n" + T("发给质量确认吗？")) != QtWidgets.QMessageBox.Yes:
            return None
        lines = []
        for d in ready:
            try:
                ans = C.send_probe_results(d, log=self._log_path())
            except C.QualityError as exc:
                lines.append(T(str(exc)))
                break
            lines.append(_line(Q.probe_summary(d, _en()), T("已发（第 {id} 号），等质量人员确认").format(id=ans.get("id"))))
        self.status.setText("\n".join(lines))
        return lines

    def compare_files(self, path_a, path_b) -> str:
        """两版程序（按本作业的机床读）→ 对比报告（Markdown，界面语言）"""
        from pathlib import Path

        from analysis.cam import machines, progdiff
        from assist import i18n

        self.apply()
        mach = machines.get(self.job.Machine)
        res = progdiff.compare(Path(path_a).read_text(encoding="utf-8"), Path(path_b).read_text(encoding="utf-8"), mach)
        self.diff_result = res
        return progdiff.report(res, "en" if i18n.lang() == "en" else "zh")

    def compare_dialog(self):
        from PySide import QtWidgets

        a, _ = QtWidgets.QFileDialog.getOpenFileName(self.form, T("旧版程序"), "", T("数控程序 (*.nc *.txt *.h *.mpf *.tap);;所有文件 (*)"))
        if not a:
            return None
        b, _ = QtWidgets.QFileDialog.getOpenFileName(self.form, T("新版程序"), "", T("数控程序 (*.nc *.txt *.h *.mpf *.tap);;所有文件 (*)"))
        if not b:
            return None
        try:
            text = self.compare_files(a, b)
        except Exception as exc:  # noqa: BLE001
            self.status.setText(T("程序对比没做成：{}").format(T(str(exc))))
            return None
        return show_report(self.form, T("程序对比"), text)

    def save_dialog(self):
        from PySide import QtWidgets

        folder = QtWidgets.QFileDialog.getExistingDirectory(self.form, T("保存到哪个文件夹"))
        if not folder:
            return
        try:
            files = self.save_to(folder)
            self.status.setText(T("已保存 {} 个文件到 {}").format(len(files), folder))
        except Exception as exc:  # noqa: BLE001
            self.status.setText(T(str(exc)))

    def accept(self):
        try:
            self.apply()
        except Exception as exc:  # noqa: BLE001
            self.status.setText(T(str(exc)))
            return False
        self.job.Document.recompute()
        _close()
        return True

    def reject(self):
        _close()
        return True

    def getStandardButtons(self):
        from PySide import QtWidgets

        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel


# ---------------------------------------------------------------- 工序
IMP_MODES = (("hub", "轮毂精加工"), ("blade", "叶片精加工（两侧叶片面）"), ("rough", "流道开粗"))   # 叶轮流道（ADR-0261）
REST_SOURCES = (("ops", "前面的工序"), ("ref", "参考刀"))   # 三维残料开粗的残料来源（ADR-0266）
REST2D_SOURCES = (("ops", "前面的工序（FreeCAD 算法）"), ("stock", "在制毛坯"), ("ref", "参考刀"))   # 残料清角（ADR-0275）
REST_PATTERNS = (("steep_shallow", "陡缓分区"), ("along", "顺角"), ("across", "横角"))   # 三维残料精加工刀路样式（ADR-0272）
PASS_DIRS = (("both", "往复"), ("one_way", "单向（顺铣）"), ("other_way", "单向反过来（逆铣）"))   # 平行精加工（ADR-0263）
CUT_DIRS = (("climb", "顺铣"), ("conventional", "逆铣"))   # 等高精加工（ADR-0264）
BOUNDARY_MODES = (("none", "不加"), ("box", "零件外形框"), ("silhouette", "零件影子（俯视）"), ("curves", "选中的草图"))   # 加工边界（ADR-0268）
CONTAINS = (("center", "刀心在边界上"), ("inside", "整把刀在边界里"), ("outside", "刀刃可压到边界外"))
SURF_MODES = (("none", "不用"), ("touch", "只铣选中面"), ("avoid", "避开选中面"))
AVOID_LINKS = (("lift", "抬刀越过"), ("around", "绕过去（切削深度）"))   # 2.5 轴碰到避让区（ADR-0345）
DRAW_KINDS = (("polygon", "多边形"), ("rect", "矩形（两个对角）"), ("circle", "圆（圆心、圆上一点）"))   # 在视图里直接画（ADR-0351）
DRAW_HINTS = {"polygon": "在视图里左键点各个角（靠近零件顶点会吸上），点回第一个点、右键或回车结束；Backspace 撤一点，Esc 取消",
              "rect": "在视图里左键点矩形的两个对角（靠近零件顶点会吸上）；Esc 取消",
              "circle": "在视图里左键先点圆心、再点圆上一点（靠近零件顶点会吸上）；Esc 取消"}
STEP_MODES = (("cusp", "按坡度恒残高"), ("fixed", "固定层深"))   # 陡缓分区（ADR-0269）
SHALLOW_TYPES = (("parallel", "平行"), ("scallop", "等残高"))
SCALLOP_ORDERS = (("outside_in", "从外往里"), ("inside_out", "从里往外"), ("shortest", "最短路程"))
SCALLOP_DIRS = (("any", "不限"), ("climb", "顺铣"), ("conventional", "逆铣"), ("both", "往复"))
PENCIL_ORDERS = (("shortest", "最短路程"), ("inside_out", "从中线往外"), ("outside_in", "从外往中线"))
PENCIL_UPDOWN = (("both", "都切"), ("down", "只往下切"), ("up", "只往上切"))
Z_ORDERS = (("level", "按层（每层各岛都铣一圈）"), ("area", "按岛（一个岛从上铣到底再换下一个）"))   # 等高精加工（ADR-0359）
PASS_UPDOWN = (("both", "都切"), ("down", "只下坡（往下切）"), ("up", "只上坡（往上切）"))   # 平行精加工（ADR-0358）
ROUGH_ORDERS = (("depth", "按层"), ("area", "按区域"))                     # 三维开粗排序（ADR-0273）
RAMP_TYPES = (("helix", "螺旋下刀"), ("plunge", "直插"), ("predrill", "预钻孔（下刀点先钻孔再直插）"))                    # 三维开粗下刀方式（ADR-0273）
LINK_ENTRIES = (("plunge", "直插"), ("helix", "螺旋（放不下改斜线）"), ("ramp", "沿路径斜线"), ("predrill", "预钻孔（下刀点先钻孔再直插）"))   # 2.5 轴下刀方式（ADR-0274）
LINK_RETRACTS = (("full", "回安全高度"), ("minimum", "最小抬刀"))
BORE_RETRACTS = (("orient", "主轴定向、刀尖偏移后快退（G76）"), ("stop", "主轴停后快退（G86）"), ("feed", "进给退出（G85）"))   # 精镗退刀（ADR-0288）
FACE_PATTERNS = (("keep", "沿用原来（之字形 + 沿边一圈）"), ("zigzag", "之字形"), ("oneway", "单向"), ("spiral", "回字形（从外往里）"), ("spiral_out", "回字形（从里往外）"))   # 面铣走刀方式（ADR-0285、0287）              # 2.5 轴抬刀方式（ADR-0274）
STEEP_ORDERS = (("level", "按层"), ("region", "一面墙铣到底再换下一面"))
AXIS_MODES = (("", "按曲面法向 + 前倾 / 侧倾"), ("toward_point", "指向点"), ("away_point", "背离点"),
              ("toward_line", "指向线"), ("away_line", "背离线"), ("fixed", "固定方向"), ("interp", "关键刀位插值"))
AXIS_HINTS = {"": "", "toward_point": "[x, y, z]", "away_point": "[x, y, z]",
              "toward_line": "[[x, y, z], [dx, dy, dz]]（线上一点、方向）", "away_line": "[[x, y, z], [dx, dy, dz]]（线上一点、方向）",
              "fixed": "[dx, dy, dz]", "interp": "[[[x, y, z], [ax, ay, az]], …]（至少 2 个：点、刀轴）"}


class OpPanel:
    def __init__(self, op):
        from PySide import QtWidgets


        self.op = op
        self.job = CO.job_of(op)
        self.lib = CO._lib(self.job)
        turn = self.job.Kind == "turn" and op.OpKind not in CO.LIVE_KINDS     # 动力刀工序（ADR-0106 C2b）按铣刀：每齿进给
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("工序：{}").format(op.Label))
        lay = QtWidgets.QVBoxLayout(self.form)
        head = QtWidgets.QLabel(T("{}（{}）").format(T(op.Label), T(op.Status)))
        lay.addWidget(head)
        self.tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.tabs)
        # 几何
        g = QtWidgets.QWidget()
        gl = QtWidgets.QVBoxLayout(g)
        self.geo = QtWidgets.QLabel("")
        self.geo.setWordWrap(True)
        gl.addWidget(self.geo)
        if not turn:
            row = QtWidgets.QHBoxLayout()
            self.pick = QtWidgets.QPushButton(T("用视图里选中的面"))
            self.pick.clicked.connect(self.use_selection)
            self.auto = QtWidgets.QPushButton(T("清空（自动找）"))
            self.auto.clicked.connect(self.clear_geometry)
            row.addWidget(self.pick)
            row.addWidget(self.auto)
            gl.addLayout(row)
        gl.addStretch(1)
        self.tabs.addTab(g, T("几何"))
        # 刀具
        t = QtWidgets.QWidget()
        tf = QtWidgets.QFormLayout(t)
        self.tool = QtWidgets.QComboBox()
        for x in self.lib["tools"]:
            if x["kind"] in TOOL_KINDS.get(op.OpKind, ()) or x["id"] == op.ToolId:   # 当前刀总在下拉框里（ADR-0303：免得应用时把刀清掉）
                self.tool.addItem(f"{x['id']} · {N(x.get('name', x['kind']))}", x["id"])
        self.tool.setCurrentIndex(max(self.tool.findData(op.ToolId), 0))
        self.tool.currentIndexChanged.connect(self.refresh)
        tf.addRow(T("刀具"), self.tool)
        self.tno = QtWidgets.QSpinBox()
        self.tno.setRange(1, 99)
        self.tno.setValue(op.ToolNumber)
        tf.addRow(T("刀号 T"), self.tno)
        if turn and abs(float(getattr(op, "BAngle", 0.0) or 0.0)) > 1e-9:      # B 轴车削（ADR-0106 C4d）
            tf.addRow(T("B 轴"), QtWidgets.QLabel(T("转 {}°（自动挑的，让副偏角车得到下坡）").format(f"{op.BAngle:g}")))
        self.tool_info = QtWidgets.QLabel("")
        self.tool_info.setWordWrap(True)
        tf.addRow("", self.tool_info)
        self.tabs.addTab(t, T("刀具"))
        # 切削参数
        c = QtWidgets.QWidget()
        cf = QtWidgets.QFormLayout(c)

        def spin(v, lo, hi, dec):
            s = QtWidgets.QDoubleSpinBox()
            s.setRange(lo, hi)
            s.setDecimals(dec)
            s.setValue(v)
            s.valueChanged.connect(self.refresh)
            return s
        self.vc = spin(op.Vc, 0, 2000, 1)
        cf.addRow(T("切削速度 vc m/min"), self.vc)
        self.feed = spin(op.Feed, 0, 50, 4)
        feed_label = T("每转进给 f mm/r") if (turn or op.OpKind == "drill") else T("每齿进给 fz mm")
        if op.OpKind != "thread":
            cf.addRow(feed_label, self.feed)
        self.ap = spin(op.Ap, 0, 100, 3)
        if op.OpKind in ("rough", "bore", "pocket", "profile", "engrave", "chain"):
            cf.addRow(T("切深 ap mm") if turn else T("每层切深 mm"), self.ap)
        self.stepover = spin(op.StepOver, 0, 1, 3)
        if op.OpKind == "pocket":
            cf.addRow(T("行距（占刀径）"), self.stepover)
        self.range = QtWidgets.QLabel("")
        self.range.setWordWrap(True)
        cf.addRow("", self.range)
        self._cut_page = c                                 # 测头不加这一页，也要留着引用（不然页上的控件被 Qt 删掉）
        if op.OpKind != "probe":                          # 测头不切削（ADR-0245）
            self.tabs.addTab(c, T("切削参数"))
        # 余量与分层、高度与进退刀（0 = 缺省值）
        self.allow_r = spin(getattr(op, "AllowRadial", 0.0), 0, 10, 3)
        self.allow_z = spin(getattr(op, "AllowAxial", 0.0), 0, 10, 3)
        self.clear = spin(getattr(op, "Clearance", 0.0), 0, 100, 2)
        self.retract = spin(getattr(op, "Retract", 0.0), 0, 20, 2)
        if turn and op.OpKind in ("rough", "bore"):
            a = QtWidgets.QWidget()
            af = QtWidgets.QFormLayout(a)
            af.addRow(T("径向余量 mm（0 = 缺省）"), self.allow_r)
            if op.OpKind == "rough":
                af.addRow(T("轴向余量 mm（0 = 缺省）"), self.allow_z)
            af.addRow("", QtWidgets.QLabel(T("每层切深在“切削参数”页；精车按设计轮廓、不留余量")))
            self.tabs.addTab(a, T("余量与分层"))
        self.wear = QtWidgets.QCheckBox(T("磨损模式刀尖圆弧补偿（外圆 G42、内孔 G41 开，G40 关；机床刀补号的刀尖 R 几何填 0、只放磨损）")
                                        if turn else T("磨损模式刀补（G41 / G42 开、G40 关；机床 D 号几何半径填 0、只放磨损）"))
        self.wear.setChecked(bool(getattr(op, "WearComp", False)))
        if turn and op.OpKind in ("rough", "finish", "groove", "bore"):
            h = QtWidgets.QWidget()
            hf = QtWidgets.QFormLayout(h)
            hf.addRow(T("安全距离 mm（0 = 缺省 2）"), self.clear)
            if op.OpKind in ("rough", "bore"):
                hf.addRow(T("退刀量 mm（0 = 缺省 0.5）"), self.retract)
            if op.OpKind in ("finish", "bore"):           # 精车外圆、镗孔（ADR-0227）
                hf.addRow("", self.wear)
            self.tabs.addTab(h, T("高度与进退刀"))
        if not turn and op.OpKind in CO.MILL_ALLOW_KINDS:      # 铣：侧壁 / 底面余量（ADR-0106 Q3b）
            a = QtWidgets.QWidget()
            af = QtWidgets.QFormLayout(a)
            af.addRow(T("侧壁余量 mm（0 = 不留）"), self.allow_r)
            af.addRow(T("底面余量 mm（0 = 不留）"), self.allow_z)
            af.addRow("", QtWidgets.QLabel(T("每层切深在“切削参数”页；留了余量要再加一道精铣")))
            self.tabs.addTab(a, T("余量与分层"))
        if not turn and op.OpKind in CO.MILL_FC_KINDS:
            h = QtWidgets.QWidget()
            hf = QtWidgets.QFormLayout(h)
            hf.addRow(T("安全高度：毛坯顶面以上 mm（0 = FreeCAD 缺省）"), self.clear)
            hf.addRow(T("快移高度：毛坯顶面以上 mm（0 = FreeCAD 缺省）"), self.retract)
            if op.OpKind == "profile":                   # 外轮廓（ADR-0225）
                hf.addRow("", self.wear)
            self.tabs.addTab(h, T("高度与进退刀"))
        if op.OpKind == "engrave":                         # 刻字 / 刻线（ADR-0241）
            self._engrave_tab(spin)
        if op.OpKind == "probe":                           # 测头测量（ADR-0245）
            self._probe_tab(spin)
        if op.OpKind == "chain":                           # 按链铣轮廓（ADR-0300）
            self._chain_tab()
        if op.OpKind in ("surface5", "curve5"):           # 五轴刀轴控制（ADR-0188、ADR-0244）
            self._axis_tab(spin)
        if op.OpKind == "impeller5":                      # 叶轮流道（ADR-0261）
            self._impeller_tab(spin)
        if op.OpKind == "parallel":                       # 平行精加工（ADR-0263）
            self._parallel_tab(spin)
        if op.OpKind == "zlevel":                         # 等高精加工（ADR-0264）
            self._zlevel_tab(spin)
        if op.OpKind == "project":                        # 投影精加工（ADR-0363）
            self._project_tab(spin)
        if op.OpKind == "flowline":                       # 流线精加工（ADR-0364）
            self._flow_tab()
        if op.OpKind == "blend":                          # 混合精加工（ADR-0370）
            self._blend_tab()
        if op.OpKind in ("rest3d", "rest_finish", "rest"):   # 残料来源（ADR-0266、ADR-0275）；三维残料精加工另加检测下限、刀路样式（ADR-0272）
            self._rest_tab(spin)
        if op.OpKind in ("steep_shallow", "rest_finish"):  # 陡缓分区参数（ADR-0269）
            self._steep_tab(spin)
        if op.OpKind == "scallop":                        # 等残高参数（ADR-0270）
            self._scallop_tab(spin)
        if op.OpKind == "pencil":                         # 清根参数（ADR-0271）
            self._pencil_tab(spin)
        if op.OpKind in CO.ROUGH3D_KINDS:                 # 三维开粗排序、下刀与连接、拐角降速（ADR-0273）
            self._rough_tab(spin)
        if op.OpKind in CO.LINK_KINDS:                    # 2.5 轴工序的刀路连接（ADR-0274）
            self._link_tab(spin)
        if op.OpKind == "fine_bore":                      # 精镗退刀（ADR-0288）
            self._bore_tab(spin)
        if op.OpKind == "back_bore":                      # 背镗（ADR-0293）
            self._back_tab(spin)
        if op.OpKind in ("tap", "thread_mill", "thread_ext"):   # 螺纹旋向（ADR-0294）
            self._thread_tab()
        if op.OpKind in CO.FINISH3D_KINDS + CO.ROUGH3D_KINDS + CO.REGION2D_KINDS:   # 加工边界（ADR-0268；三维开粗 ADR-0273；2.5 轴 ADR-0342）
            self._boundary_tab(spin)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        row = QtWidgets.QHBoxLayout()
        self.apply_btn = QtWidgets.QPushButton(T("应用（重算刀路）"))
        self.apply_btn.clicked.connect(self.apply)
        row.addWidget(self.apply_btn)
        row.addStretch(1)
        lay.addLayout(row)
        self.refresh()

    def _geometry_text(self):
        op, job = self.op, self.job
        if op.OpKind in CO.LIVE_KINDS:
            ft = CO._js(op, "HoleData", {}).get("feature") or {}
            return T("本工序：{}").format(", ".join(f"{a}={v:g}" for a, v in ft.items() if isinstance(v, (int, float))))
        if job.Kind == "turn":
            d = CO._js(job, "PartData", {})
            k = op.OpKind
            if k in CO.FEATURE_KINDS:
                x = d.get({"groove": "grooves", "thread": "threads", "face_groove": "face_grooves"}[k])[op.FeatureIndex]
                return T("本工序：{}").format(", ".join(f"{a}={v:g}" for a, v in x.items() if isinstance(v, (int, float))))
            if k in ("drill", "bore"):
                return T("内孔：{}").format(", ".join(f"Ø{a:g}×{b:g}" for a, b in d.get("bore") or []))
            return T("外圆各段：{}").format(", ".join(f"Ø{a:g}×{b:g}" for a, b in d.get("segments") or []))
        subs = [s for (_o, ss) in op.Geometry for s in ss] if op.Geometry else []
        if op.OpKind == "engrave":
            return T("沿这些边刻：{}").format(", ".join(subs)) if subs else T("没有点选边：只刻“刻字”页里的文字")
        if op.OpKind == "chain":
            return T("沿这些边接成的链铣：{}").format(", ".join(subs)) if subs else T("没有点选边：先在视图里点选零件上的边，再点“用视图里选中的面”")
        if op.OpKind == "probe":
            return T("测这些面：{}").format(", ".join(subs)) if subs else T("没有点选面：先在视图里点选要测的面，再点“用视图里选中的面”")
        return T("选中的面：{}").format(", ".join(subs)) if subs else T("没有点选：自动找（型腔底面 / 直径相同的孔）")

    def refresh(self, *_):
        from analysis.cam import tools as TL
        from freecad_addon.core import cam_study as S

        self.geo.setText(self._geometry_text())
        tid = self.tool.currentData()
        if not tid:
            self.tool_info.setText(T("刀具库里没有这道工序能用的刀"))
            return
        t = TL.get(self.lib, tid)
        ins = t.get("insert") or {}
        bits = [f"Ø{t['diameter_mm']:g}" if "diameter_mm" in t else "", ins.get("iso", ""),
                f"r{ins['nose_radius_mm']:g}" if "nose_radius_mm" in ins else "",
                T("刃长 {}").format(f"{t['flute_length_mm']:g}") if "flute_length_mm" in t else ""]
        self.tool_info.setText(" · ".join(b for b in bits if b) + "\n" + T(t["source"]["ref"]))
        if self.op.OpKind == "probe":                      # 测头不切削：不核切削参数（ADR-0245）
            self.ok = True
            return
        try:
            iso = S.iso_group(self.job.Kienzle)
        except S.StudyError as exc:
            self.range.setText(T(str(exc)))
            return
        turn = self.job.Kind == "turn" and self.op.OpKind not in CO.LIVE_KINDS
        kw = {"vc": self.vc.value()}
        if self.op.OpKind != "thread":
            kw["f" if (turn or self.op.OpKind == "drill") else "fz"] = self.feed.value()
        if self.op.OpKind in CO.AP_KINDS:                                 # 切深为 0 也核（判错误）
            kw["ap"] = self.ap.value()
        res = TL.check_cutting(t, iso, operation=TL.operation_for(self.op.OpKind), **kw)   # 按工况核（ADR-0162 T1）
        lines = [f"<span style='color:{COLORS.get(r['level'], '#000')}'>{T(r['text'])}</span>" for r in res]
        self.range.setText("<br>".join(lines))
        self.ok = TL.verdict(res) != "error"

    def use_selection(self):
        sel = FreeCADGui.Selection.getSelectionEx()
        subs = [(s.Object, list(s.SubElementNames)) for s in sel if s.Object == self.job.Model and s.SubElementNames]
        if not subs:
            self.status.setText(T("先在视图里点选零件上的面"))
            return
        self.op.Geometry = subs
        self.refresh()

    def clear_geometry(self):
        self.op.Geometry = []
        self.refresh()

    def _engrave_tab(self, spin):
        from PySide import QtWidgets

        e = {**CO.ENGRAVE_DEFAULT, **CO._js(self.op, "Engrave", {})}
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.eng_mode = QtWidgets.QComboBox()
        self.eng_mode.addItem(T("沿线刻（刻深不变）"), "trace")
        self.eng_mode.addItem(T("V 刻（走中轴线，刻深随笔画宽变，要 V 形刀）"), "vcarve")
        self.eng_mode.setCurrentIndex(max(self.eng_mode.findData(e.get("mode", "trace")), 0))
        f.addRow(T("方式"), self.eng_mode)
        self.eng_depth = spin(float(e.get("depth", 0.2)), 0.001, 20, 3)
        f.addRow(T("刻深 mm（V 刻：最大刻深）"), self.eng_depth)
        self.eng_text = QtWidgets.QLineEdit(str(e.get("text", "")))
        f.addRow(T("文字（空 = 只刻选中的边）"), self.eng_text)
        self.eng_font = QtWidgets.QLineEdit(str(e.get("font", "")))
        self.eng_font.setPlaceholderText(T("空 = FreeCAD 自带的 osifont（没有中文）"))
        f.addRow(T("字体文件"), self.eng_font)
        self.eng_size = spin(float(e.get("size", 5.0)), 0.1, 500, 2)
        f.addRow(T("字高 mm"), self.eng_size)
        self.eng_x = spin(float(e.get("x", 0.0)), -1e4, 1e4, 3)
        self.eng_y = spin(float(e.get("y", 0.0)), -1e4, 1e4, 3)
        self.eng_angle = spin(float(e.get("angle", 0.0)), -360, 360, 2)
        self.eng_z = spin(float(e.get("z", 0.0)), -1e3, 1e3, 3)
        f.addRow(T("文字左下角 X（程序坐标）"), self.eng_x)
        f.addRow(T("文字左下角 Y（程序坐标）"), self.eng_y)
        f.addRow(T("文字转角 °"), self.eng_angle)
        f.addRow(T("刻在 Z（程序坐标，0 = 零件顶面）"), self.eng_z)
        self.eng_wrap = spin(float(getattr(self.op, "WrapRadius", 0.0) or 0.0), 0.0, 1e4, 3)   # 缠绕刻字（ADR-0378）
        f.addRow(T("缠绕到圆柱面：半径 mm（0 = 平面；X 沿 A 轴、Y 是弧长）"), self.eng_wrap)
        b = QtWidgets.QPushButton(T("从选中的圆柱面取（半径、A 轴线位置）"))
        b.clicked.connect(self._wrap_from_selection)
        f.addRow("", b)
        self.tabs.addTab(w, T("刻字"))

    def _wrap_from_selection(self):
        """缠绕刻字：视图里选零件的圆柱面（轴线平行 X）→ 填半径、作业 A 轴线位置（ADR-0378）"""
        from PySide import QtWidgets

        faces = [n for x in FreeCADGui.Selection.getSelectionEx() if x.Object == self.job.Model
                 for n in x.SubElementNames if n.startswith("Face")]
        if len(faces) != 1:
            QtWidgets.QMessageBox.information(None, T("缠绕刻字"), T("先在视图里点选零件上一个圆柱面（轴线平行 X）"))
            return
        try:
            CO.wrap_from_face(self.op, faces[0])
        except CO.CamObjError as exc:
            QtWidgets.QMessageBox.warning(None, T("缠绕刻字"), T(str(exc)))
            return
        self.eng_wrap.setValue(float(self.op.WrapRadius))

    CHAIN_SIDES = (("auto", "自动（走没有墙的一边）"), ("left", "左边（沿第一条选的边的方向）"), ("right", "右边（沿第一条选的边的方向）"),
                   ("outside", "外边（封闭的链）"), ("inside", "里边（封闭的链）"), ("on", "刀心在链上"))

    CHAIN_DIRS = (("climb", "顺铣"), ("conventional", "逆铣"))

    CHAIN_MODES = (("auto", "点一条自动接（遇分叉停）"), ("window", "只用选中的边（窗口框选）"),
                   ("3d", "三维链（刀尖沿边的高度走）"))

    CHAIN_WIN_HOW = (("in", "框内"), ("in_cross", "框内 + 相交"), ("cross", "相交"), ("out_cross", "框外 + 相交"), ("out", "框外"))  # ADR-0353

    def _chain_draw(self, kind):
        """在视图里画窗口（ADR-0353，借 ADR-0351 的画法）：画完写进“窗口”框，不生成草图"""
        from freecad_addon.fc import cam_draw as DR

        if getattr(self, "_drawer", None) is not None:
            self._drawer.stop()
            self._drawer = None
        view = _active_view()
        if view is None:
            self.status.setText(T("没有三维视图，直接在“窗口”框里写坐标"))
            return
        self._drawer = ViewDraw(view, self, "chainwin", kind, DR.plane_z(self.job), DR.model_vertices(self.job))
        self._drawer.start()
        self.status.setText(T(DRAW_HINTS[kind]))

    def _chain_pick_start(self):
        """起点取视图里选中的零件顶点（ADR-0339）；点在边上就取点中的位置 X… Y…（ADR-0346）"""
        import FreeCADGui
        from PySide import QtWidgets

        sel = [x for x in FreeCADGui.Selection.getSelectionEx() if x.Object == self.job.Model]
        vs = [n for x in sel for n in x.SubElementNames if n.startswith("Vertex")]
        if vs:
            self.chain_start.setText(vs[0])
            return
        pts = [p for x in sel for n, p in zip(x.SubElementNames, x.PickedPoints or [], strict=False) if n.startswith("Edge")]
        if not pts:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在视图里点选零件上的一个顶点，或在链的边上点一下要切入的位置"))
            return
        self.chain_start.setText(f"X{pts[0].x:.3f} Y{pts[0].y:.3f}")

    def _chain_box(self):
        """启动 FreeCAD 的框选子元素（Shift+E；ADR-0346）"""
        import FreeCADGui

        FreeCADGui.runCommand("Std_BoxElementSelection")

    def _chain_use_sel(self):
        """用视图里现在选中的边替换本工序的边；混有面、顶点、竖边就改成窗口框选（ADR-0346）"""
        import FreeCADGui
        from PySide import QtWidgets

        names = [n for x in FreeCADGui.Selection.getSelectionEx() if x.Object == self.job.Model for n in x.SubElementNames]
        try:
            edges, mode = CO.chain_pick(self.job.Model.Shape, names)
        except CO.CamObjError as e:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T(str(e)))
            return
        self.op.Geometry = [(self.job.Model, edges)]
        if mode != "auto":
            self.chain_mode.setCurrentIndex(max(self.chain_mode.findData(mode), 0))
        self.status.setText(T("用了 {} 条边，点“应用”重算").format(len(edges)))

    def _chain_tab(self):
        from PySide import QtWidgets

        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.chain_side = QtWidgets.QComboBox()
        for k, txt in self.CHAIN_SIDES:
            self.chain_side.addItem(T(txt), k)
        self.chain_side.setCurrentIndex(max(self.chain_side.findData((getattr(self.op, "ChainSide", "") or "auto").strip()), 0))
        f.addRow(T("刀在链的哪一侧"), self.chain_side)
        self.chain_mode = QtWidgets.QComboBox()                # 怎么接链（ADR-0346）
        for k, txt in self.CHAIN_MODES:
            self.chain_mode.addItem(T(txt), k)
        self.chain_mode.setCurrentIndex(max(self.chain_mode.findData((getattr(self.op, "ChainMode", "") or "auto").strip()), 0))
        mrow = QtWidgets.QHBoxLayout()
        mrow.addWidget(self.chain_mode, 1)
        self.chain_boxsel = QtWidgets.QPushButton(T("框选（Shift+E）"))
        self.chain_boxsel.clicked.connect(self._chain_box)
        mrow.addWidget(self.chain_boxsel)
        self.chain_usesel = QtWidgets.QPushButton(T("用选中的边"))
        self.chain_usesel.clicked.connect(self._chain_use_sel)
        mrow.addWidget(self.chain_usesel)
        f.addRow(T("怎么接链"), mrow)
        self.chain_win = QtWidgets.QLineEdit((getattr(self.op, "ChainWindow", "") or "").strip())   # 窗口（ADR-0353）
        self.chain_win.setPlaceholderText(T("空 = 用选中的边；X Y; X Y; X Y…（2 个点 = 矩形对角）"))
        self.chain_win_how = QtWidgets.QComboBox()
        for k, txt in self.CHAIN_WIN_HOW:
            self.chain_win_how.addItem(T(txt), k)
        self.chain_win_how.setCurrentIndex(max(self.chain_win_how.findData((getattr(self.op, "ChainWindowHow", "") or "in").strip()), 0))
        wrow = QtWidgets.QHBoxLayout()
        wrow.addWidget(self.chain_win, 1)
        wrow.addWidget(self.chain_win_how)
        self.chain_win_poly = QtWidgets.QPushButton(T("画多边形"))
        self.chain_win_poly.clicked.connect(lambda: self._chain_draw("polygon"))
        wrow.addWidget(self.chain_win_poly)
        self.chain_win_rect = QtWidgets.QPushButton(T("画矩形"))
        self.chain_win_rect.clicked.connect(lambda: self._chain_draw("rect"))
        wrow.addWidget(self.chain_win_rect)
        self.chain_win_clear = QtWidgets.QPushButton(T("清除"))
        self.chain_win_clear.clicked.connect(lambda: self.chain_win.setText(""))
        wrow.addWidget(self.chain_win_clear)
        f.addRow(T("窗口"), wrow)
        self.chain_zr = QtWidgets.QLineEdit((getattr(self.op, "ChainZRange", "") or "").strip())   # 高度范围（ADR-0356）
        self.chain_zr.setPlaceholderText(T("空 = 不筛；低 高（零件坐标 mm）"))
        f.addRow(T("高度范围"), self.chain_zr)
        self.chain_depth = QtWidgets.QDoubleSpinBox()          # 三维链下压深度（ADR-0347）
        self.chain_depth.setRange(0.0, 50.0)
        self.chain_depth.setDecimals(3)
        self.chain_depth.setSuffix(" mm")
        self.chain_depth.setValue(float(getattr(self.op, "ChainDepth", 0.0) or 0.0))
        f.addRow(T("下压深度（三维链）"), self.chain_depth)
        self.chain_step3d = QtWidgets.QDoubleSpinBox()         # 三维链每层下压（ADR-0352）
        self.chain_step3d.setRange(0.0, 50.0)
        self.chain_step3d.setDecimals(3)
        self.chain_step3d.setSuffix(" mm")
        self.chain_step3d.setValue(float(getattr(self.op, "ChainStep3d", 0.0) or 0.0))
        f.addRow(T("每层下压（三维链，0 = 一层）"), self.chain_step3d)
        self.chain_lead = QtWidgets.QCheckBox(T("切入切出圆弧（碰零件自动缩小，还碰就直插）"))
        self.chain_lead.setChecked(bool(getattr(self.op, "ChainLead", True)))
        f.addRow("", self.chain_lead)
        self.chain_lead_r = QtWidgets.QDoubleSpinBox()
        self.chain_lead_r.setRange(0.0, 100.0)
        self.chain_lead_r.setDecimals(2)
        self.chain_lead_r.setSuffix(" mm")
        self.chain_lead_r.setSpecialValueText(T("刀具半径"))
        self.chain_lead_r.setValue(float(getattr(self.op, "ChainLeadR", 0.0) or 0.0))
        f.addRow(T("圆弧半径"), self.chain_lead_r)
        self.chain_ramp = QtWidgets.QCheckBox(T("斜线下刀（封闭链沿轮廓螺旋、开放链来回之字）"))
        self.chain_ramp.setChecked(bool(getattr(self.op, "ChainRamp", False)))
        f.addRow("", self.chain_ramp)
        self.chain_ramp_deg = QtWidgets.QDoubleSpinBox()
        self.chain_ramp_deg.setRange(0.1, 30.0)
        self.chain_ramp_deg.setDecimals(1)
        self.chain_ramp_deg.setSuffix(" °")
        self.chain_ramp_deg.setValue(float(getattr(self.op, "ChainRampDeg", 2.0) or 2.0))
        f.addRow(T("最大斜下角"), self.chain_ramp_deg)
        self.chain_dir = QtWidgets.QComboBox()                 # 走刀方向、起点（ADR-0339）
        for k, txt in self.CHAIN_DIRS:
            self.chain_dir.addItem(T(txt), k)
        self.chain_dir.setCurrentIndex(max(self.chain_dir.findData((getattr(self.op, "ChainDir", "") or "climb").strip()), 0))
        f.addRow(T("走刀方向"), self.chain_dir)
        self.chain_start = QtWidgets.QLineEdit((getattr(self.op, "ChainStart", "") or "").strip())
        self.chain_start.setPlaceholderText(T("自动"))
        srow = QtWidgets.QHBoxLayout()
        srow.addWidget(self.chain_start, 1)
        self.chain_pick = QtWidgets.QPushButton(T("取选中的点"))
        self.chain_pick.clicked.connect(self._chain_pick_start)
        srow.addWidget(self.chain_pick)
        self.chain_clear = QtWidgets.QPushButton(T("清除"))
        self.chain_clear.clicked.connect(lambda: self.chain_start.setText(""))
        srow.addWidget(self.chain_clear)
        f.addRow(T("起点"), srow)
        f.addRow("", QtWidgets.QLabel(T("选一条边会沿相连的水平边自动接成链（遇分叉停）；窗口框选只用框里的水平边、不往外接（面、竖边自动丢掉）；写了窗口就按判法挑零件上的水平边（框内 / 框内 + 相交 / 相交 / 框外 + 相交 / 框外，同一轮廓只留最低的）、选中的边不用；写了高度范围只用整条落在范围里的边（先筛再挑最低的，用来挑中间那一层）；"
                                        "三维链刀尖沿选中边的高度走一层（斜边、空间曲线，倒角去毛刺写下压深度；也可写窗口挑不竖直的边）；从毛坯顶面切到链的高度。起点：顶点或边上点中的位置，封闭链从离它最近处切入，开放链从离它近的那头起（方向跟着变）")))
        self.tabs.addTab(w, T("链"))

    def engrave_settings(self) -> dict:
        e = {"mode": self.eng_mode.currentData(), "depth": self.eng_depth.value(), "size": self.eng_size.value(),
             "x": self.eng_x.value(), "y": self.eng_y.value(), "angle": self.eng_angle.value(), "z": self.eng_z.value()}
        if self.eng_text.text().strip():
            e["text"] = self.eng_text.text()
        if self.eng_font.text().strip():
            e["font"] = self.eng_font.text().strip()
        return e

    def _probe_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.pr_what = QtWidgets.QLabel(self._probe_text())
        self.pr_what.setWordWrap(True)
        f.addRow(T("测什么"), self.pr_what)
        self.pr_action = QtWidgets.QComboBox()
        self.pr_action.addItem(T("设定工件零点（测到的偏差写进本工位的 G54–G59）"), "set_wcs")
        self.pr_action.addItem(T("只测量（超差按机床上宏程序的设定报警）"), "inspect")
        self.pr_action.setCurrentIndex(max(self.pr_action.findData((getattr(op, "ProbeAction", "") or "set_wcs").strip()), 0))
        f.addRow(T("测完做什么"), self.pr_action)
        self.pr_tol = spin(float(getattr(op, "ProbeTol", 0.0) or 0.0), 0, 10, 3)
        f.addRow(T("尺寸公差 mm（只测量时必填）"), self.pr_tol)
        self.pr_feed = spin(float(getattr(op, "ProbeFeed", 0.0) or CO.PROBE_FEED), 1, 20000, 0)
        f.addRow(T("保护定位进给 mm/min"), self.pr_feed)
        self.pr_chars = QtWidgets.QLineEdit(getattr(op, "ProbeChars", "") or "")
        self.pr_chars.setPlaceholderText(T("如 3, 7A（按测量项顺序；写了的结果打印出来回传质量）"))
        f.addRow(T("气泡号（只测量时）"), self.pr_chars)
        f.addRow("", QtWidgets.QLabel(T("测量进给在宏程序 / 测量循环里，按测头标定值走")))
        self.tabs.addTab(w, T("测量"))

    def _probe_text(self) -> str:
        names = {"bore": "孔", "boss": "外圆", "pocket": "槽", "web": "凸台", "surface": "单面"}
        out = []
        for it in (CO._js(self.op, "ProbeData", {}) or {}).get("items") or []:
            k = it.get("kind")
            if k in ("bore", "boss"):
                out.append(T("{} Ø{}，中心 X{} Y{}").format(T(names[k]), f"{it['d']:g}", f"{it['x']:.3f}", f"{it['y']:.3f}"))
            elif k in ("pocket", "web"):
                out.append(T("{} 宽 {}（沿 {}），中心 X{} Y{}").format(T(names[k]), f"{it['w']:g}", it["axis"].upper(), f"{it['x']:.3f}", f"{it['y']:.3f}"))
            elif k == "surface":
                a = it["axis"]
                out.append(T("{} {}{}").format(T(names[k]), a.upper(), f"{it[a]:.3f}"))
        return "；".join(out) or T("还没有测量项：点选面后应用")

    def probe_settings(self) -> dict:
        act = self.pr_action.currentData() or "set_wcs"
        if act == "inspect" and self.pr_tol.value() <= 0:
            raise CO.CamObjError(T("只测量要填尺寸公差（mm，大于 0）"))
        return {"ProbeAction": act, "ProbeTol": self.pr_tol.value(), "ProbeFeed": self.pr_feed.value(),
                "ProbeChars": self.pr_chars.text().strip()}

    def _axis_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.ax_mode = QtWidgets.QComboBox()
        for k, label in AXIS_MODES:
            self.ax_mode.addItem(T(label), k)
        self.ax_mode.setCurrentIndex(max(self.ax_mode.findData((getattr(op, "AxisMode", "") or "").strip()), 0))
        f.addRow(T("刀轴方式"), self.ax_mode)
        self.ax_ref = QtWidgets.QLineEdit(getattr(op, "AxisRef", "") or "")
        f.addRow(T("参考（工件坐标，Z0 在零件顶面）"), self.ax_ref)
        self.ax_lead = spin(float(op.Lead or 0.0), -89, 89, 2)
        self.ax_tilt = spin(float(op.Tilt or 0.0), -89, 89, 2)
        f.addRow(T("前倾角 °"), self.ax_lead)
        f.addRow(T("侧倾角 °"), self.ax_tilt)
        self.ax_leaddir = QtWidgets.QComboBox()
        for k, label in (("", "跟走刀方向"), ("x", "往 +X 倒（之字形）"), ("y", "往 +Y 倒（之字形）")):
            self.ax_leaddir.addItem(T(label), k)
        self.ax_leaddir.setCurrentIndex(max(self.ax_leaddir.findData((op.LeadDir or "").strip().lower()), 0))
        f.addRow(T("前倾方向"), self.ax_leaddir)
        self.ax_tmin = spin(float(getattr(op, "TiltMin", 0.0) or 0.0), 0, 180, 2)
        self.ax_tmax = spin(float(getattr(op, "TiltMax", 0.0) or 0.0), 0, 180, 2)
        self.ax_nmax = spin(float(getattr(op, "NormalMax", 0.0) or 0.0), 0, 180, 2)
        f.addRow(T("刀轴与 +Z 夹角下限 °（0 = 不限）"), self.ax_tmin)
        f.addRow(T("刀轴与 +Z 夹角上限 °（0 = 不限）"), self.ax_tmax)
        f.addRow(T("刀轴与曲面法向最大夹角 °（0 = 不限）"), self.ax_nmax)
        self.ax_pole = spin(float(op.PoleMin or 0.0), 0, 30, 2)
        f.addRow(T("离回转轴至少 °（让开奇异点，0 = 不让）"), self.ax_pole)
        self.ax_avoid = QtWidgets.QCheckBox(T("刀杆、刀柄碰零件时自动加大倾角"))
        self.ax_avoid.setChecked(bool(op.AvoidCollision))
        f.addRow("", self.ax_avoid)
        self.ax_hint = QtWidgets.QLabel("")
        self.ax_hint.setWordWrap(True)
        f.addRow("", self.ax_hint)
        self.ax_mode.currentIndexChanged.connect(self._axis_mode_changed)
        self._axis_mode_changed()
        self.tabs.addTab(w, T("刀轴"))

    def _impeller_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.imp_mode = QtWidgets.QComboBox()
        for k, label in IMP_MODES:
            self.imp_mode.addItem(T(label), k)
        self.imp_mode.setCurrentIndex(max(self.imp_mode.findData((getattr(op, "ImpMode", "") or "hub").strip()), 0))
        f.addRow(T("加工方式"), self.imp_mode)
        self.imp_n = QtWidgets.QSpinBox()
        self.imp_n.setRange(0, 200)
        self.imp_n.setValue(int(getattr(op, "BladeCount", 0) or 0))
        f.addRow(T("叶片数（0 = 自动找）"), self.imp_n)
        self.imp_all = QtWidgets.QCheckBox(T("所有流道都加工"))
        self.imp_all.setChecked(bool(getattr(op, "ImpAll", True)))
        f.addRow("", self.imp_all)
        self.imp_allow = spin(float(getattr(op, "Allowance5", 0.0) or 0.0), 0, 10, 3)
        f.addRow(T("轮毂、叶片余量 mm"), self.imp_allow)
        self.imp_ap = spin(float(getattr(op, "StepDown5", 0.0) or 0.0), 0, 50, 3)
        f.addRow(T("开粗每层高度 mm（0 = 刀具半径）"), self.imp_ap)
        self.imp_lean = spin(float(op.Tilt or 0.0), 0, 45, 2)
        f.addRow(T("叶片精加工刀轴往外倒 °"), self.imp_lean)
        self.imp_pole = spin(float(op.PoleMin or 0.0), 0, 30, 2)
        f.addRow(T("离回转轴至少 °（让开奇异点，0 = 不让）"), self.imp_pole)
        hint = QtWidgets.QLabel(T("点的面依次是：轮毂面、流道一侧的叶片面、另一侧的叶片面；刀轴在两侧叶片的展向之间插值"))
        hint.setWordWrap(True)
        f.addRow("", hint)
        self.tabs.addTab(w, T("叶轮流道"))

    def impeller_settings(self) -> dict:
        return {"ImpMode": self.imp_mode.currentData() or "hub", "BladeCount": self.imp_n.value(), "ImpAll": self.imp_all.isChecked(),
                "Allowance5": self.imp_allow.value(), "StepDown5": self.imp_ap.value(), "Tilt": self.imp_lean.value(),
                "PoleMin": self.imp_pole.value()}

    def _parallel_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.par_auto = QtWidgets.QCheckBox(T("行的方向沿零件长边"))
        self.par_auto.setChecked(float(getattr(op, "PassAngle", -1.0)) < 0)
        f.addRow("", self.par_auto)
        self.par_angle = spin(max(0.0, float(getattr(op, "PassAngle", -1.0))), 0, 180, 2)
        f.addRow(T("行的方向 °（从 +X 量起）"), self.par_angle)
        self.par_from = spin(float(getattr(op, "SlopeFrom", 0.0)), 0, 90, 2)
        self.par_to = spin(float(getattr(op, "SlopeTo", 90.0)), 0, 90, 2)
        f.addRow(T("只铣坡度从 °"), self.par_from)
        f.addRow(T("到 °"), self.par_to)
        self.par_dir = QtWidgets.QComboBox()
        for k, label in PASS_DIRS:
            self.par_dir.addItem(T(label), k)
        self.par_dir.setCurrentIndex(max(self.par_dir.findData((getattr(op, "PassDir", "") or "both").strip()), 0))
        f.addRow(T("走刀方向"), self.par_dir)
        self.par_cross = QtWidgets.QCheckBox(T("再加一组转 90° 的行"))
        self.par_cross.setChecked(bool(getattr(op, "CrossPass", False)))
        f.addRow("", self.par_cross)
        self.par_ud = QtWidgets.QComboBox()                # 只下坡 / 只上坡（ADR-0358）
        for k, label in PASS_UPDOWN:
            self.par_ud.addItem(T(label), k)
        self.par_ud.setCurrentIndex(max(self.par_ud.findData((getattr(op, "PassUpDown", "") or "both").strip()), 0))
        f.addRow(T("上下坡"), self.par_ud)
        self.par_layers = QtWidgets.QSpinBox()             # 多层（ADR-0358）
        self.par_layers.setRange(1, 50)
        self.par_layers.setValue(max(1, int(getattr(op, "DepthPasses", 1) or 1)))
        f.addRow(T("多层：分几层铣到底（1 = 一层）"), self.par_layers)
        self.par_lstep = spin(float(getattr(op, "DepthStep", 0.0)), 0, 50, 3)
        f.addRow(T("多层层深 mm"), self.par_lstep)
        self.tabs.addTab(w, T("平行精加工"))

    def _zlevel_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.zl_from = spin(float(getattr(op, "SlopeFrom", 0.0)), 0, 90, 2)
        self.zl_to = spin(float(getattr(op, "SlopeTo", 90.0)), 0, 90, 2)
        f.addRow(T("只铣坡度从 °"), self.zl_from)
        f.addRow(T("到 °"), self.zl_to)
        self.zl_add = QtWidgets.QCheckBox(T("缓处加层（两层沿面距离超过行距的地方）"))
        self.zl_add.setChecked(bool(getattr(op, "AddCuts", True)))
        f.addRow("", self.zl_add)
        self.zl_min = spin(float(getattr(op, "MinStepDown", 0.0)), 0, 10, 3)
        f.addRow(T("加层最小层深 mm（0 = 层深的 1/16）"), self.zl_min)
        self.zl_flat = QtWidgets.QCheckBox(T("平缓处、平面用平行往复补刀"))
        self.zl_flat.setChecked(bool(getattr(op, "FlatCuts", True)))
        f.addRow("", self.zl_flat)
        self.zl_dir = QtWidgets.QComboBox()
        for k, label in CUT_DIRS:
            self.zl_dir.addItem(T(label), k)
        self.zl_dir.setCurrentIndex(max(self.zl_dir.findData((getattr(op, "CutDir", "") or "climb").strip()), 0))
        f.addRow(T("走刀方向"), self.zl_dir)
        self.zl_order = QtWidgets.QComboBox()              # 按层 / 按岛（ADR-0359）
        for k, label in Z_ORDERS:
            self.zl_order.addItem(T(label), k)
        self.zl_order.setCurrentIndex(max(self.zl_order.findData((getattr(op, "ZOrder", "") or "level").strip()), 0))
        f.addRow(T("顺序"), self.zl_order)
        self.tabs.addTab(w, T("等高精加工"))

    def _project_tab(self, spin):
        """投影精加工（ADR-0363）：选草图（开口、封闭的线都行）、刻入深度"""
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.pj_sk = list(getattr(op, "ProjectSketches", None) or [])
        self.pj_sk_lab = QtWidgets.QLabel(T("{} 个").format(len(self.pj_sk)))
        b = QtWidgets.QPushButton(T("用选中的草图"))
        b.clicked.connect(self._pick_project)
        f.addRow(b, self.pj_sk_lab)
        self.pj_ops = list(getattr(op, "ProjectOps", None) or [])     # 二维刀路投影（ADR-0371）
        self.pj_ops_lab = QtWidgets.QLabel(T("{} 个").format(len(self.pj_ops)))
        b2 = QtWidgets.QPushButton(T("用选中的前面工序（投影它的刀路）"))
        b2.clicked.connect(self._pick_project_ops)
        f.addRow(b2, self.pj_ops_lab)
        self.pj_depth = spin(float(getattr(op, "ProjectDepth", 0.0) or 0.0), 0, 20, 3)
        f.addRow(T("刻入深度 mm（0 = 贴着表面）"), self.pj_depth)
        self.tabs.addTab(w, T("投影精加工"))

    def _flow_tab(self):
        """流线精加工（ADR-0364）：沿面的哪个参数方向走"""
        from PySide import QtWidgets

        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.fl_dir = QtWidgets.QComboBox()
        for k, label in (("u", "沿 u 向（v 向排行）"), ("v", "沿 v 向（u 向排行）")):
            self.fl_dir.addItem(T(label), k)
        self.fl_dir.setCurrentIndex(max(self.fl_dir.findData((getattr(self.op, "FlowDir", "") or "u").strip()), 0))
        f.addRow(T("流线方向"), self.fl_dir)
        n = sum(1 for (_o, subs) in (self.op.Geometry or []) for sub in subs if str(sub).startswith("Face"))
        f.addRow(T("选中的面"), QtWidgets.QLabel(T("{} 个").format(n)))
        self.tabs.addTab(w, T("流线精加工"))

    def _blend_tab(self):
        """混合精加工（ADR-0370）：两条引导线（两个草图）、沿引导线渐变 / 横跨"""
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.pj_sk = list(getattr(op, "ProjectSketches", None) or [])
        self.pj_sk_lab = QtWidgets.QLabel(T("{} 个").format(len(self.pj_sk)))
        b = QtWidgets.QPushButton(T("用选中的两个草图"))
        b.clicked.connect(self._pick_project)
        f.addRow(b, self.pj_sk_lab)
        self.bl_mode = QtWidgets.QComboBox()
        for k, label in (("along", "沿引导线（从第一条渐变到第二条）"), ("across", "横跨（从第一条走到第二条）")):
            self.bl_mode.addItem(T(label), k)
        self.bl_mode.setCurrentIndex(max(self.bl_mode.findData((getattr(op, "BlendMode", "") or "along").strip()), 0))
        f.addRow(T("混合方式"), self.bl_mode)
        self.tabs.addTab(w, T("混合精加工"))

    def blend_settings(self) -> dict:
        if len(self.pj_sk) != 2:
            raise CO.CamObjError(T("混合精加工要选两个草图（两条引导线）"))
        return {"ProjectSketches": self.pj_sk, "BlendMode": self.bl_mode.currentData() or "along"}

    def _pick_project(self):
        import FreeCADGui

        self.pj_sk = [o for o in FreeCADGui.Selection.getSelection()
                      if getattr(o, "Shape", None) is not None and not o.Shape.isNull() and o.Shape.Edges]
        self.pj_sk_lab.setText(T("{} 个").format(len(self.pj_sk)))
        if not self.pj_sk:
            self.status.setText(T("先在三维视图或树里选草图（开口、封闭的线都行）"))

    def _pick_project_ops(self):
        import FreeCADGui

        self.pj_ops = [o for o in FreeCADGui.Selection.getSelection() if hasattr(o, "OpKind") and o is not self.op]
        self.pj_ops_lab.setText(T("{} 个").format(len(self.pj_ops)))
        if not self.pj_ops:
            self.status.setText(T("先在加工树里选本装夹里排在前面的工序"))

    def project_settings(self) -> dict:
        if not self.pj_sk and not self.pj_ops:
            raise CO.CamObjError(T("投影精加工要选草图（里面要有线）或前面的工序"))
        return {"ProjectSketches": self.pj_sk, "ProjectOps": self.pj_ops, "ProjectDepth": self.pj_depth.value()}

    def zlevel_settings(self) -> dict:
        if self.zl_from.value() >= self.zl_to.value():
            raise CO.CamObjError(T("坡度范围的起要小于止"))
        return {"SlopeFrom": self.zl_from.value(), "SlopeTo": self.zl_to.value(), "AddCuts": self.zl_add.isChecked(),
                "FlatCuts": self.zl_flat.isChecked(), "CutDir": self.zl_dir.currentData() or "climb", "MinStepDown": self.zl_min.value(),
                "ZOrder": self.zl_order.currentData() or "level"}

    def parallel_settings(self) -> dict:
        if self.par_from.value() >= self.par_to.value():
            raise CO.CamObjError(T("坡度范围的起要小于止"))
        if self.par_layers.value() > 1 and self.par_lstep.value() <= 0:
            raise CO.CamObjError(T("多层要写层深（> 0 mm）"))
        return {"PassAngle": -1.0 if self.par_auto.isChecked() else self.par_angle.value(), "SlopeFrom": self.par_from.value(),
                "SlopeTo": self.par_to.value(), "PassDir": self.par_dir.currentData() or "both", "CrossPass": self.par_cross.isChecked(),
                "PassUpDown": self.par_ud.currentData() or "both", "DepthPasses": self.par_layers.value(), "DepthStep": self.par_lstep.value()}

    def _steep_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)

        def combo(items, cur):
            cb = QtWidgets.QComboBox()
            for k, label in items:
                cb.addItem(T(label), k)
            cb.setCurrentIndex(max(cb.findData((cur or "").strip()), 0))
            return cb

        self.ss_thr = spin(float(getattr(op, "Threshold", 45.0)), 0, 90, 2)
        f.addRow(T("分界角 °（坡度不小于它的算陡区）"), self.ss_thr)
        self.ss_ov = spin(float(getattr(op, "OverlapDist", 0.0) or 0.0), 0, 50, 3)
        f.addRow(T("重叠距离 mm（0 = 行距）"), self.ss_ov)
        self.ss_mode = combo(STEP_MODES, getattr(op, "StepDownMode", "cusp"))
        f.addRow(T("陡区层深"), self.ss_mode)
        self.ss_fix = spin(float(getattr(op, "StepDownFix", 0.0) or 0.0), 0, 50, 3)
        f.addRow(T("固定层深 mm"), self.ss_fix)
        self.ss_type = combo(SHALLOW_TYPES, getattr(op, "ShallowType", "parallel"))
        f.addRow(T("缓区刀路"), self.ss_type)
        self.ss_wall = spin(float(getattr(op, "WallClear", 0.0) or 0.0), 0, 50, 3)
        f.addRow(T("缓区离陡壁 mm（平行时）"), self.ss_wall)
        self.ss_cont = QtWidgets.QCheckBox(T("连续螺旋：陡区相邻两层接成螺旋；缓区走等残高时缓区的圈也接（少抬刀）"))
        self.ss_cont.setChecked(bool(getattr(op, "Continuous", False)))
        f.addRow("", self.ss_cont)
        self.ss_first = QtWidgets.QCheckBox(T("先铣陡区再铣缓区"))
        self.ss_first.setChecked(bool(getattr(op, "SteepFirst", True)))
        f.addRow("", self.ss_first)
        self.ss_order = combo(STEEP_ORDERS, getattr(op, "SteepOrder", "level"))
        f.addRow(T("陡区顺序"), self.ss_order)
        self.ss_smooth = spin(float(getattr(op, "SmoothDist", 0.0) or 0.0), 0, 10, 3)      # 缓区等残高（ADR-0270 第 7 条）
        f.addRow(T("偏置倒圆 mm（缓区等残高时；0 = 不倒）"), self.ss_smooth)
        self.ss_junc = QtWidgets.QCheckBox(T("交汇处补刀（缓区等残高时）"))
        self.ss_junc.setChecked(bool(getattr(op, "ScallopJunction", False)))
        f.addRow("", self.ss_junc)

        def sync(*_a):
            self.ss_fix.setEnabled(self.ss_mode.currentData() == "fixed")
            self.ss_wall.setEnabled(self.ss_type.currentData() == "parallel")
            self.ss_smooth.setEnabled(self.ss_type.currentData() == "scallop")
            self.ss_junc.setEnabled(self.ss_type.currentData() == "scallop")

        self.ss_mode.currentIndexChanged.connect(sync)
        self.ss_type.currentIndexChanged.connect(sync)
        sync()
        self.tabs.addTab(w, T("陡缓分区"))

    def steep_settings(self) -> dict:
        if self.ss_mode.currentData() == "fixed" and self.ss_fix.value() <= 0:
            raise CO.CamObjError(T("陡区层深选了固定层深，但层深没填"))
        return {"Threshold": self.ss_thr.value(), "OverlapDist": self.ss_ov.value(), "StepDownMode": self.ss_mode.currentData() or "cusp",
                "StepDownFix": self.ss_fix.value(), "ShallowType": self.ss_type.currentData() or "parallel",
                "WallClear": self.ss_wall.value(), "Continuous": self.ss_cont.isChecked(), "SteepFirst": self.ss_first.isChecked(),
                "SteepOrder": self.ss_order.currentData() or "level", "SmoothDist": self.ss_smooth.value(),
                "ScallopJunction": self.ss_junc.isChecked()}

    def _scallop_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)

        def combo(items, cur):
            cb = QtWidgets.QComboBox()
            for k, label in items:
                cb.addItem(T(label), k)
            cb.setCurrentIndex(max(cb.findData((cur or "").strip()), 0))
            return cb

        self.sc_order = combo(SCALLOP_ORDERS, getattr(op, "ScallopOrder", "outside_in"))
        f.addRow(T("里外顺序"), self.sc_order)
        self.sc_dir = combo(SCALLOP_DIRS, getattr(op, "ScallopDir", "any"))
        f.addRow(T("走刀方向"), self.sc_dir)
        self.sc_passes = QtWidgets.QSpinBox()
        self.sc_passes.setRange(0, 1000)
        self.sc_passes.setValue(int(getattr(op, "ScallopPasses", 0) or 0))
        f.addRow(T("只沿边界走几圈（0 = 不限）"), self.sc_passes)
        self.sc_from = spin(float(getattr(op, "SlopeFrom", 0.0)), 0, 90, 2)
        self.sc_to = spin(float(getattr(op, "SlopeTo", 90.0)), 0, 90, 2)
        f.addRow(T("只铣坡度从 °"), self.sc_from)
        f.addRow(T("到 °"), self.sc_to)
        self.sc_smooth = spin(float(getattr(op, "SmoothDist", 0.0) or 0.0), 0, 10, 3)
        f.addRow(T("偏置倒圆 mm（0 = 不倒）"), self.sc_smooth)
        self.sc_junc = QtWidgets.QCheckBox(T("交汇处补刀"))
        self.sc_junc.setChecked(bool(getattr(op, "ScallopJunction", False)))
        f.addRow("", self.sc_junc)
        self.sc_passes.valueChanged.connect(lambda v: self.sc_junc.setEnabled(v == 0))
        self.sc_junc.setEnabled(self.sc_passes.value() == 0)
        self.sc_spiral = QtWidgets.QCheckBox(T("连续螺旋（相邻两圈接成一条，不再一圈圈换行）"))   # ADR-0367
        self.sc_spiral.setChecked(bool(getattr(op, "ScallopSpiral", False)))
        f.addRow("", self.sc_spiral)
        self.tabs.addTab(w, T("等残高"))

    def scallop_settings(self) -> dict:
        if self.sc_from.value() >= self.sc_to.value():
            raise CO.CamObjError(T("坡度范围的起要小于止"))
        return {"ScallopOrder": self.sc_order.currentData() or "outside_in", "ScallopDir": self.sc_dir.currentData() or "any",
                "ScallopPasses": self.sc_passes.value(), "SlopeFrom": self.sc_from.value(), "SlopeTo": self.sc_to.value(),
                "SmoothDist": self.sc_smooth.value(), "ScallopJunction": self.sc_junc.isChecked(), "ScallopSpiral": self.sc_spiral.isChecked()}

    def _pencil_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)

        def combo(items, cur):
            cb = QtWidgets.QComboBox()
            for k, label in items:
                cb.addItem(T(label), k)
            cb.setCurrentIndex(max(cb.findData((cur or "").strip()), 0))
            return cb

        self.pc_angle = spin(float(getattr(op, "PencilAngle", 20.0)), 1, 89, 1)
        f.addRow(T("双切角 °"), self.pc_angle)
        self.pc_ot = spin(float(getattr(op, "PencilOverthick", 0.0) or 0.0), 0, 50, 3)
        f.addRow(T("加厚 mm（找比刀尖圆角大的内圆角）"), self.pc_ot)
        self.pc_n = QtWidgets.QSpinBox()
        self.pc_n.setRange(0, 100)
        self.pc_n.setValue(int(getattr(op, "PencilOffsets", 0) or 0))
        f.addRow(T("两侧各偏置几条（间距 = 行距）"), self.pc_n)
        self.pc_order = combo(PENCIL_ORDERS, getattr(op, "PencilOrder", "shortest"))
        f.addRow(T("里外顺序"), self.pc_order)
        self.pc_dir = combo(SCALLOP_DIRS, getattr(op, "PencilDir", "any"))
        f.addRow(T("走刀方向"), self.pc_dir)
        self.pc_ud = combo(PENCIL_UPDOWN, getattr(op, "PencilUpDown", "both"))
        f.addRow(T("只下坡/只上坡"), self.pc_ud)
        self.pc_unl = QtWidgets.QCheckBox(T("不限偏置：偏到加厚刀留下的残料区外为止（要写加厚）"))   # ADR-0360
        self.pc_unl.setChecked(bool(getattr(op, "PencilUnlimited", False)))
        f.addRow("", self.pc_unl)
        self.pc_sf = spin(float(getattr(op, "PencilSlopeFrom", 0.0)), 0, 90, 1)
        f.addRow(T("坡度范围 起 °（清根线倾角，0° 水平）"), self.pc_sf)
        self.pc_st = spin(float(getattr(op, "PencilSlopeTo", 90.0)), 0, 90, 1)
        f.addRow(T("坡度范围 止 °（90° 竖直）"), self.pc_st)
        self.tabs.addTab(w, T("清根"))

    def pencil_settings(self) -> dict:
        return {"PencilAngle": self.pc_angle.value(), "PencilOverthick": self.pc_ot.value(), "PencilOffsets": self.pc_n.value(),
                "PencilOrder": self.pc_order.currentData() or "shortest", "PencilDir": self.pc_dir.currentData() or "any",
                "PencilUpDown": self.pc_ud.currentData() or "both", "PencilUnlimited": self.pc_unl.isChecked(),
                "PencilSlopeFrom": self.pc_sf.value(), "PencilSlopeTo": self.pc_st.value()}

    def _link_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)

        def combo(items, cur):
            cb = QtWidgets.QComboBox()
            for k, label in items:
                cb.addItem(T(label), k)
            cb.setCurrentIndex(max(cb.findData((cur or "").strip()), 0))
            return cb

        self.lk_entry = combo(LINK_ENTRIES, getattr(op, "LinkEntry", "plunge"))
        f.addRow(T("下刀方式"), self.lk_entry)
        self._predrill_rows(f, spin)
        self.lk_ang = spin(float(getattr(op, "LinkRampAngle", 2.0)), 0.1, 89, 2)
        f.addRow(T("螺旋 / 斜线角 °"), self.lk_ang)
        self.lk_dia = spin(float(getattr(op, "LinkHelixDia", 0.0) or 0.0), 0, 500, 3)
        f.addRow(T("螺旋直径 mm（0 = 自动）"), self.lk_dia)
        self.lk_fh = QtWidgets.QCheckBox(T("进给高度：快速下到已铣料面上方再进给"))
        self.lk_fh.setChecked(bool(getattr(op, "LinkFeedHeight", False)))
        f.addRow("", self.lk_fh)
        self.lk_clear = spin(float(getattr(op, "LinkClear", 1.0)), 0, 100, 3)
        f.addRow(T("料面上方安全距离 mm"), self.lk_clear)
        self.lk_stay = spin(float(getattr(op, "LinkStayDown", 0.0) or 0.0), 0, 10000, 2)
        f.addRow(T("不抬刀最大距离 mm（0 = 都抬刀）"), self.lk_stay)
        self.lk_smooth = spin(float(getattr(op, "LinkSmoothR", 0.0) or 0.0), 0, 100, 3)
        f.addRow(T("拐角圆滑半径 mm（0 = 不圆滑）"), self.lk_smooth)
        self.lk_ret = combo(LINK_RETRACTS, getattr(op, "LinkRetract", "full"))
        f.addRow(T("抬刀方式"), self.lk_ret)
        self.lk_lead = spin(float(getattr(op, "LinkLeadR", 0.0) or 0.0), 0, 500, 3)
        if op.OpKind == "profile":
            f.addRow(T("切入切出圆弧半径 mm（0 = 刀具半径）"), self.lk_lead)
        self.lk_open = QtWidgets.QCheckBox(T("开放边铣出零件（外侧没有料的边往外扩一个刀半径）"))
        self.lk_open.setChecked(bool(getattr(op, "OpenEdges", True)))
        if op.OpKind in ("pocket", "rest"):
            f.addRow("", self.lk_open)
        self.lk_fw = spin(float(getattr(op, "FinishWall", 0.0) or 0.0), 0, 10, 3)
        self.lk_ff = spin(float(getattr(op, "FinishFloor", 0.0) or 0.0), 0, 10, 3)
        if op.OpKind == "pocket":
            f.addRow(T("侧壁精修量 mm（与底面精修量都 > 0 时分开精修）"), self.lk_fw)
            f.addRow(T("底面精修量 mm（与侧壁精修量都 > 0 时分开精修）"), self.lk_ff)
        self.lk_fn = QtWidgets.QSpinBox()                 # 精修多刀、光刀、进给、侧壁层深（ADR-0304）
        self.lk_fn.setRange(1, 20)
        self.lk_fn.setValue(max(1, int(getattr(op, "FinishPasses", 1) or 1)))
        self.lk_fsp = QtWidgets.QCheckBox(T("光刀（侧壁精修最后一刀再走一遍）"))
        self.lk_fsp.setChecked(bool(getattr(op, "FinishSpring", False)))
        self.lk_ffd = spin(float(getattr(op, "FinishFeed", 0.0) or 0.0), 0, 100000, 1)
        self.lk_fsd = spin(float(getattr(op, "FinishWallStepDown", 0.0) or 0.0), 0, 1000, 3)
        if op.OpKind == "pocket":
            f.addRow(T("侧壁精修刀数"), self.lk_fn)
            f.addRow("", self.lk_fsp)
            f.addRow(T("精修进给 mm/min（0 = 同开粗）"), self.lk_ffd)
            f.addRow(T("侧壁精修每层切深 mm（0 = 整个深度一刀）"), self.lk_fsd)
        self.fc_pat = combo(FACE_PATTERNS, getattr(op, "FacePattern", "keep"))
        self.fc_ang = spin(float(getattr(op, "FaceAngle", 0.0) or 0.0), -180, 180, 2)
        self.fc_fs = spin(float(getattr(op, "FaceFinishStep", 0.0) or 0.0), 0, 10, 3)
        self.fc_ff = spin(float(getattr(op, "FaceFinishFeed", 0.0) or 0.0), 0, 100000, 1)
        self.fc_cr = spin(float(getattr(op, "FaceCornerR", 0.0) or 0.0), 0, 1000, 2)
        if op.OpKind == "face":                   # 面铣走刀方式、最后一刀精铣（ADR-0285）
            f.addRow(T("走刀方式"), self.fc_pat)
            f.addRow(T("走刀角度 °（0 = 沿 X）"), self.fc_ang)
            f.addRow(T("精铣吃刀量 mm（0 = 不单独精铣）"), self.fc_fs)
            f.addRow(T("精铣进给 mm/min（0 = 同粗铣）"), self.fc_ff)
            f.addRow(T("回字形转角半径 mm（0 = 尖角，超过不留料的上限自动取上限）"), self.fc_cr)

        def changed(*_):
            e = self.lk_entry.currentData() or "plunge"
            self.lk_ang.setEnabled(e in ("helix", "ramp"))
            self.lk_dia.setEnabled(e == "helix")
            for wd in (self.lk_drill, self.lk_dn, self.lk_dx, self.lk_dq):
                wd.setEnabled(e == "predrill")

        self.lk_entry.currentIndexChanged.connect(changed)
        changed()
        self.tabs.addTab(w, T("连接"))

    def _bore_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.br_ret = QtWidgets.QComboBox()
        for k, label in BORE_RETRACTS:
            self.br_ret.addItem(T(label), k)
        self.br_ret.setCurrentIndex(max(self.br_ret.findData((getattr(op, "BoreRetract", "") or "orient").strip()), 0))
        f.addRow(T("退刀方式"), self.br_ret)
        self.br_shift = spin(float(getattr(op, "BoreShift", 0.1) or 0.0), 0, 5, 3)
        f.addRow(T("孔底刀尖偏移 mm（G76）"), self.br_shift)
        self.br_dwell = spin(float(getattr(op, "BoreDwell", 0.0) or 0.0), 0, 60, 2)
        f.addRow(T("孔底暂停 s（进给退出，G89）"), self.br_dwell)

        def changed(*_):
            self.br_shift.setEnabled((self.br_ret.currentData() or "orient") == "orient")
            self.br_dwell.setEnabled((self.br_ret.currentData() or "orient") == "feed")

        self.br_ret.currentIndexChanged.connect(changed)
        changed()
        self.tabs.addTab(w, T("精镗"))

    def _back_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.bb_off = spin(float(getattr(op, "BackOffset", 0.0) or 0.0), 0, 50, 3)
        f.addRow(T("镗杆偏心距 mm（刀具样本）"), self.bb_off)
        self.bb_edge = spin(float(getattr(op, "BackEdge", 0.0) or 0.0), 0, 200, 3)
        f.addRow(T("刀刃高度 mm（刀杆底到主切削刃）"), self.bb_edge)
        self.bb_dwell = spin(float(getattr(op, "BackDwell", 0.0) or 0.0), 0, 60, 2)
        f.addRow(T("沉孔顶暂停 s"), self.bb_dwell)
        note = QtWidgets.QLabel(T("偏心距、刀刃高度看刀具样本填，没填不出刀路；工件下面要空出刀刃高度 + 2 mm，首件单段确认偏移方向"))
        note.setWordWrap(True)
        f.addRow(note)
        self.tabs.addTab(w, T("背镗"))

    def _thread_tab(self):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.th_hand = QtWidgets.QComboBox()
        for k, lab in (("right", "右旋"), ("left", "左旋")):
            self.th_hand.addItem(T(lab), k)
        self.th_hand.setCurrentIndex(max(self.th_hand.findData(str(getattr(op, "ThreadHand", "") or "right")), 0))
        f.addRow(T("旋向"), self.th_hand)
        note = QtWidgets.QLabel(T("模型上一般不画螺纹，旋向要人定；左旋攻丝出 G74（西门子负螺距、海德汉 Q239 负），大隈、发格、NUM 不出"))
        note.setWordWrap(True)
        f.addRow(note)
        self.th_starts = None
        if op.OpKind in ("thread_mill", "thread_ext") and hasattr(op, "ThreadStarts"):     # 多头螺纹（ADR-0310）
            self.th_starts = QtWidgets.QSpinBox()
            self.th_starts.setRange(1, 99)
            self.th_starts.setValue(max(int(getattr(op, "ThreadStarts", 1) or 1), 1))
            f.addRow(T("头数"), self.th_starts)
            note3 = QtWidgets.QLabel(T("多头螺纹导程 = 头数 × 螺距；单齿刀每头走一遍（绕轴转 360° / 头数），多齿刀一圈升一个导程切完所有头"))
            note3.setWordWrap(True)
            f.addRow(note3)
        self.th_form = None
        if op.OpKind in ("thread_mill", "thread_ext") and hasattr(op, "ThreadForm"):      # 牙型与锥度（ADR-0311）
            self.th_form = QtWidgets.QComboBox()
            for k, lab in (("iso", "普通 60°（ISO）"), ("npt", "NPT 锥管 60°，锥度 1:16"), ("r", "55° 锥管 R / Rc，锥度 1:16"), ("g", "55° 圆柱管 G / Rp")):
                self.th_form.addItem(T(lab), k)
            self.th_form.setCurrentIndex(max(self.th_form.findData(str(getattr(op, "ThreadForm", "") or "iso")), 0))
            f.addRow(T("牙型"), self.th_form)
            note4 = QtWidgets.QLabel(T("锥螺纹的直径按螺纹顶（孔口 / 螺柱端面）处大径，只用单齿刀，刀心半径随 Z 变、写直线段；刀齿要按牙型角磨"))
            note4.setWordWrap(True)
            f.addRow(note4)
        self.th_peck = None
        if op.OpKind == "tap":                       # 啄式攻丝（ADR-0295）
            self.th_peck = QtWidgets.QDoubleSpinBox()
            self.th_peck.setRange(0.0, 500.0)
            self.th_peck.setDecimals(2)
            self.th_peck.setSuffix(" mm")
            self.th_peck.setValue(float(getattr(op, "TapPeck", 0.0) or 0.0))
            f.addRow(T("啄式每次攻进"), self.th_peck)
            self.th_brk = QtWidgets.QDoubleSpinBox()          # 断屑式（ADR-0306）
            self.th_brk.setRange(0.0, 50.0)
            self.th_brk.setDecimals(2)
            self.th_brk.setSuffix(" mm")
            self.th_brk.setValue(float(getattr(op, "TapPeckRetract", 0.0) or 0.0))
            f.addRow(T("断屑退刀"), self.th_brk)
            note2 = QtWidgets.QLabel(T("0 = 一次攻到底；大于 0 时每攻进这么深反转退回 R 平面排屑（FANUC G84 Q、西门子 G331 / G332 逐刀、海德汉 209），"
                                       "其他数控系统不出；断屑退刀大于 0 时每刀只反转退这么多、最后一刀退回 R（FANUC 要设参数 5200#5 PCP = 0、5213，哈斯不出）"))
            note2.setWordWrap(True)
            f.addRow(note2)
        self.tabs.addTab(w, T("螺纹"))

    def thread_settings(self) -> dict:
        out = {"ThreadHand": self.th_hand.currentData() or "right"}
        if self.th_starts is not None:
            out["ThreadStarts"] = self.th_starts.value()
        if self.th_form is not None:
            out["ThreadForm"] = self.th_form.currentData() or "iso"
        if self.th_peck is not None:
            out["TapPeck"] = self.th_peck.value()
            out["TapPeckRetract"] = self.th_brk.value()
        return out

    def back_settings(self) -> dict:
        return {"BackOffset": self.bb_off.value(), "BackEdge": self.bb_edge.value(), "BackDwell": self.bb_dwell.value()}

    def bore_settings(self) -> dict:
        return {"BoreRetract": self.br_ret.currentData() or "orient", "BoreShift": self.br_shift.value(),
                "BoreDwell": self.br_dwell.value() if (self.br_ret.currentData() or "orient") == "feed" else 0.0}

    def _predrill_rows(self, f, spin):
        """预钻孔的钻头、刀号、加深、啄钻控件（ADR-0297；三维开粗 ADR-0298 共用）"""
        from PySide import QtWidgets

        op = self.op
        d_op = 0.0                                # 预钻孔钻头（ADR-0297）：刀具库里不大于本工序铣刀的钻头
        try:
            d_op = float(next(x for x in self.lib["tools"] if x["id"] == op.ToolId)["diameter_mm"])
        except (StopIteration, KeyError, TypeError, ValueError):
            pass
        self.lk_drill = QtWidgets.QComboBox()
        self.lk_drill.addItem(T("（没选）"), "")
        for x in self.lib["tools"]:
            if x.get("kind") == "drill" and (not d_op or float(x["diameter_mm"]) <= d_op + 1e-9):
                self.lk_drill.addItem("{}  Ø{:g}".format(x["id"], float(x["diameter_mm"])), x["id"])
        self.lk_drill.setCurrentIndex(max(self.lk_drill.findData((getattr(op, "LinkPredrillTool", "") or "").strip()), 0))
        f.addRow(T("预钻孔钻头（不大于铣刀）"), self.lk_drill)
        self.lk_dn = QtWidgets.QSpinBox()
        self.lk_dn.setRange(0, 9999)
        self.lk_dn.setValue(int(getattr(op, "LinkPredrillNumber", 0) or 0))
        f.addRow(T("预钻孔刀号 T（0 = 自动）"), self.lk_dn)
        self.lk_dx = spin(float(getattr(op, "LinkPredrillExtra", 0.0) or 0.0), 0, 100, 3)
        f.addRow(T("预钻孔加深 mm（0 = 钻尖到下刀深度）"), self.lk_dx)
        self.lk_dq = spin(float(getattr(op, "LinkPredrillPeck", 0.0) or 0.0), 0, 100, 3)
        f.addRow(T("预钻孔啄钻每次进刀 mm（0 = 一次钻到底）"), self.lk_dq)

    def predrill_settings(self) -> dict:
        return {"LinkPredrillTool": self.lk_drill.currentData() or "", "LinkPredrillNumber": self.lk_dn.value(),
                "LinkPredrillExtra": self.lk_dx.value(), "LinkPredrillPeck": self.lk_dq.value()}

    def link_settings(self) -> dict:
        return {"LinkEntry": self.lk_entry.currentData() or "plunge", **self.predrill_settings(),
                "LinkRampAngle": self.lk_ang.value(),
                "LinkHelixDia": self.lk_dia.value(), "LinkFeedHeight": self.lk_fh.isChecked(), "LinkClear": self.lk_clear.value(),
                "LinkStayDown": self.lk_stay.value(), "LinkSmoothR": self.lk_smooth.value(), "LinkRetract": self.lk_ret.currentData() or "full",
                "LinkLeadR": self.lk_lead.value(), "OpenEdges": self.lk_open.isChecked(),
                "FinishWall": self.lk_fw.value(), "FinishFloor": self.lk_ff.value(),
                "FinishPasses": self.lk_fn.value(), "FinishSpring": self.lk_fsp.isChecked(),
                "FinishFeed": self.lk_ffd.value(), "FinishWallStepDown": self.lk_fsd.value(),
                "FacePattern": self.fc_pat.currentData() or "keep", "FaceAngle": self.fc_ang.value(),
                "FaceFinishStep": self.fc_fs.value(), "FaceFinishFeed": self.fc_ff.value(),
                "FaceCornerR": self.fc_cr.value()}

    def _rough_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)

        def combo(items, cur):
            cb = QtWidgets.QComboBox()
            for k, label in items:
                cb.addItem(T(label), k)
            cb.setCurrentIndex(max(cb.findData((cur or "").strip()), 0))
            return cb

        self.rg_order = combo(ROUGH_ORDERS, getattr(op, "RoughOrder", "depth"))
        f.addRow(T("排序"), self.rg_order)
        self.rg_ramp = combo(RAMP_TYPES, getattr(op, "RampType", "helix"))
        f.addRow(T("下刀方式"), self.rg_ramp)
        self._predrill_rows(f, spin)
        self.rg_ang = spin(float(getattr(op, "RampAngle", 2.0)), 0.1, 89, 2)
        f.addRow(T("螺旋角 °"), self.rg_ang)
        self.rg_dia = spin(float(getattr(op, "RampDia", 0.0) or 0.0), 0, 500, 3)
        f.addRow(T("螺旋最大直径 mm（0 = 自动）"), self.rg_dia)
        self.rg_clear = spin(float(getattr(op, "RampClear", 0.5)), 0, 100, 3)
        f.addRow(T("从上一层上方多高开始下刀 mm"), self.rg_clear)
        self.rg_stay = spin(float(getattr(op, "StayDown", 0.0) or 0.0), 0, 10000, 2)
        f.addRow(T("不抬刀最大距离 mm（0 = 3 倍刀径）"), self.rg_stay)
        self.rg_lift = spin(float(getattr(op, "LiftHeight", 0.5)), 0, 100, 3)
        f.addRow(T("换位抬刀高度 mm"), self.rg_lift)
        self.rg_fo = QtWidgets.QCheckBox(T("拐角降速"))
        self.rg_fo.setChecked(bool(getattr(op, "FeedOpt", False)))
        f.addRow("", self.rg_fo)
        self.rg_fo_ang = spin(float(getattr(op, "FeedOptAngle", 10.0)), 0.1, 179, 1)
        f.addRow(T("方向变化超过多少度算拐角"), self.rg_fo_ang)
        self.rg_fo_dist = spin(float(getattr(op, "FeedOptDist", 2.0)), 0, 1000, 2)
        f.addRow(T("拐角前多远开始降 mm"), self.rg_fo_dist)
        self.rg_fo_pct = spin(float(getattr(op, "FeedOptPct", 50.0)), 1, 100, 0)
        f.addRow(T("降到切削进给的 %"), self.rg_fo_pct)

        def changed(*_):
            helix = (self.rg_ramp.currentData() or "helix") == "helix"
            for wdg in (self.rg_ang, self.rg_dia):
                wdg.setEnabled(helix)
            for wdg in (self.lk_drill, self.lk_dn, self.lk_dx, self.lk_dq):
                wdg.setEnabled((self.rg_ramp.currentData() or "helix") == "predrill")
            for wdg in (self.rg_fo_ang, self.rg_fo_dist, self.rg_fo_pct):
                wdg.setEnabled(self.rg_fo.isChecked())

        self.rg_ramp.currentIndexChanged.connect(changed)
        self.rg_fo.toggled.connect(changed)
        changed()
        self.tabs.addTab(w, T("三维开粗"))

    def rough_settings(self) -> dict:
        return {"RoughOrder": self.rg_order.currentData() or "depth", "RampType": self.rg_ramp.currentData() or "helix",
                "RampAngle": self.rg_ang.value(), "RampDia": self.rg_dia.value(), "RampClear": self.rg_clear.value(),
                "StayDown": self.rg_stay.value(), "LiftHeight": self.rg_lift.value(), "FeedOpt": self.rg_fo.isChecked(),
                "FeedOptAngle": self.rg_fo_ang.value(), "FeedOptDist": self.rg_fo_dist.value(), "FeedOptPct": self.rg_fo_pct.value(),
                **self.predrill_settings()}

    def _rest_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.rest_src = QtWidgets.QComboBox()
        for k, label in (REST2D_SOURCES if op.OpKind == "rest" else REST_SOURCES):
            self.rest_src.addItem(T(label), k)
        self.rest_src.setCurrentIndex(max(self.rest_src.findData((getattr(op, "RestSource", "") or "ops").strip()), 0))
        f.addRow(T("残料来源"), self.rest_src)
        self.rest_d = spin(float(getattr(op, "RefDiameter", 0.0) or 0.0), 0, 200, 3)
        self.rest_rc = spin(float(getattr(op, "RefCornerR", 0.0) or 0.0), 0, 100, 3)
        f.addRow(T("参考刀直径 mm"), self.rest_d)
        f.addRow(T("参考刀刀尖圆角 mm（0 = 平底）"), self.rest_rc)
        fin = op.OpKind == "rest_finish"
        if fin:                                           # 三维残料精加工（ADR-0272）
            hint = QtWidgets.QLabel(T("参考刀：按这把刀精加工后还剩、本刀能铣掉的地方算残料（要比本刀大）；前面的工序 = 本装夹排在前面的最后一把精加工刀"))
        elif op.OpKind == "rest":                         # 残料清角（ADR-0275）
            hint = QtWidgets.QLabel(T("前面的工序：FreeCAD 只看本装夹里 FreeCAD 出刀路的工序（型腔、面铣、外轮廓等）；在制毛坯：本装夹和前面装夹所有铣削工序（含三维开粗、钻孔）铣过后剩的料；参考刀：按这把刀把型腔铣到位后剩的料（要比本刀大）"))
        else:
            hint = QtWidgets.QLabel(T("参考刀：按这把刀同余量把零件开粗到位算残料，不看前面的工序（零件在别处开过粗时用）；开粗的层间台阶不算残料"))
        hint.setWordWrap(True)
        f.addRow(hint)
        if fin:
            self.rest_th = spin(float(getattr(op, "RestThickness", 0.0) or 0.0), 0, 10, 3)
            f.addRow(T("检测下限 mm（0 = 5 倍公差）"), self.rest_th)
            self.rest_pat = QtWidgets.QComboBox()
            for k, label in REST_PATTERNS:
                self.rest_pat.addItem(T(label), k)
            self.rest_pat.setCurrentIndex(max(self.rest_pat.findData((getattr(op, "RestPattern", "") or "steep_shallow").strip()), 0))
            f.addRow(T("刀路样式"), self.rest_pat)
            self.rest_ang = spin(float(getattr(op, "PencilAngle", 20.0)), 1, 89, 1)
            f.addRow(T("双切角 °（顺角、横角用）"), self.rest_ang)
            self.rest_pat.currentIndexChanged.connect(lambda *_: self.rest_ang.setEnabled(self.rest_pat.currentData() != "steep_shallow"))
            self.rest_ang.setEnabled(self.rest_pat.currentData() != "steep_shallow")
        self.rest_src.currentIndexChanged.connect(self._rest_src_changed)
        self._rest_src_changed()
        self.tabs.addTab(w, T("残料") if fin else T("残料来源"))

    def _rest_src_changed(self, *_):
        ref = (self.rest_src.currentData() or "ops") == "ref"
        self.rest_d.setEnabled(ref)
        self.rest_rc.setEnabled(ref)

    def rest_settings(self) -> dict:
        k = self.rest_src.currentData() or "ops"
        if k == "ref":
            if self.rest_d.value() <= 0:
                raise CO.CamObjError(T("残料来源是参考刀，要填参考刀直径"))
            if self.rest_rc.value() > self.rest_d.value() / 2:
                raise CO.CamObjError(T("参考刀圆角不能大于半径"))
        out = {"RestSource": k, "RefDiameter": self.rest_d.value(), "RefCornerR": self.rest_rc.value()}
        if self.op.OpKind == "rest_finish":               # ADR-0272
            out.update({"RestThickness": self.rest_th.value(), "RestPattern": self.rest_pat.currentData() or "steep_shallow",
                        "PencilAngle": self.rest_ang.value()})
        return out

    def _boundary_tab(self, spin):
        from PySide import QtWidgets

        op = self.op
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)

        def combo(items, cur):
            cb = QtWidgets.QComboBox()
            for k, label in items:
                cb.addItem(T(label), k)
            cb.setCurrentIndex(max(cb.findData((cur or "").strip()), 0))
            return cb

        self.bd_mode = combo(BOUNDARY_MODES, getattr(op, "BoundaryMode", "none"))
        if op.OpKind in CO.REGION2D_KINDS:              # 2.5 轴工序没有零件影子（ADR-0342）
            k = self.bd_mode.findData("silhouette")
            if k >= 0:
                if self.bd_mode.currentIndex() == k:
                    self.bd_mode.setCurrentIndex(0)
                self.bd_mode.removeItem(k)
        f.addRow(T("加工边界"), self.bd_mode)
        self.bd_sk = list(getattr(op, "BoundarySketches", None) or [])
        self.bd_av = list(getattr(op, "AvoidSketches", None) or [])
        self.bd_faces = list(getattr(op, "SurfFaces", None) or [])
        self.bd_sk_lab = QtWidgets.QLabel("")
        b1 = QtWidgets.QPushButton(T("用选中的草图做边界"))
        b1.clicked.connect(lambda: self._pick_sketches("bd_sk"))
        f.addRow(b1, self.bd_sk_lab)
        self.bd_contain = combo(CONTAINS, getattr(op, "Containment", "center"))
        f.addRow(T("刀具位置"), self.bd_contain)
        self.bd_off = spin(float(getattr(op, "BoundaryOffset", 0.0) or 0.0), -100, 100, 3)
        f.addRow(T("附加偏置 mm（正 = 往外，刀在里时往里）"), self.bd_off)
        self.bd_cp = QtWidgets.QCheckBox(T("按刀与零件的接触点判边界（不按刀心）"))
        self.bd_cp.setChecked(bool(getattr(op, "ContactPoint", False)))
        f.addRow("", self.bd_cp)
        self.bd_av_lab = QtWidgets.QLabel("")
        b2 = QtWidgets.QPushButton(T("用选中的草图做避让区域"))
        b2.clicked.connect(lambda: self._pick_sketches("bd_av"))
        f.addRow(b2, self.bd_av_lab)
        self.bd_draw_kind = combo(DRAW_KINDS, "polygon")       # 在视图里直接画（ADR-0351）
        f.addRow(T("直接画"), self.bd_draw_kind)
        self.bd_draw_pts = QtWidgets.QLineEdit()
        self.bd_draw_pts.setPlaceholderText(T("不填就在视图里点；或输入 X Y; X Y; …（圆可写 X Y R）"))
        f.addRow(T("坐标"), self.bd_draw_pts)
        row = QtWidgets.QHBoxLayout()
        self.bd_draw_b = QtWidgets.QPushButton(T("画加工边界"))
        self.bd_draw_b.clicked.connect(lambda: self._draw("boundary"))
        self.bd_draw_a = QtWidgets.QPushButton(T("画避让区"))
        self.bd_draw_a.clicked.connect(lambda: self._draw("avoid"))
        row.addWidget(self.bd_draw_b)
        row.addWidget(self.bd_draw_a)
        f.addRow("", row)
        self._drawer = None
        self._drawn_objs = []
        self.bd_surf = combo(SURF_MODES, getattr(op, "SurfMode", "none"))
        f.addRow(T("选中面"), self.bd_surf)
        self.bd_faces_lab = QtWidgets.QLabel("")
        b3 = QtWidgets.QPushButton(T("用选中的面"))
        b3.clicked.connect(self._pick_surf_faces)
        f.addRow(b3, self.bd_faces_lab)
        self.bd_clear = spin(float(getattr(op, "AvoidClear", 0.0) or 0.0), 0, 50, 3)
        f.addRow(T("避让间隙 mm"), self.bd_clear)
        self.bd_link = combo(AVOID_LINKS, getattr(op, "AvoidLink", "lift") or "lift")
        if op.OpKind in CO.REGION2D_KINDS:                # 只有 2.5 轴工序用（ADR-0345）
            f.addRow(T("碰到避让区"), self.bd_link)
        self.bd_co = QtWidgets.QCheckBox(T("只在刀接触零件的地方走刀"))
        self.bd_co.setChecked(bool(getattr(op, "ContactOnly", False)))
        f.addRow("", self.bd_co)
        self.bd_mode.currentIndexChanged.connect(self._boundary_changed)
        self.bd_cp.toggled.connect(self._boundary_changed)
        self._boundary_changed()
        if op.OpKind == "chain":                          # 按链铣轮廓：“链”页留在最后（ADR-0300 的面板顺序）
            self.tabs.insertTab(self.tabs.count() - 1, w, T("加工边界"))
        else:
            self.tabs.addTab(w, T("加工边界"))

    def _boundary_changed(self, *_):
        mode = self.bd_mode.currentData() or "none"
        rough = self.op.OpKind in CO.ROUGH3D_KINDS + CO.REGION2D_KINDS   # 三维开粗、2.5 轴没有接触点边界、选中面、只在接触处走刀（ADR-0273 / 0342）
        if rough:
            self.bd_cp.setChecked(False)
            self.bd_co.setChecked(False)
            self.bd_surf.setCurrentIndex(max(self.bd_surf.findData("none"), 0))
        self.bd_contain.setEnabled(mode != "none" and not self.bd_cp.isChecked())
        self.bd_off.setEnabled(mode != "none")
        self.bd_cp.setEnabled(mode != "none" and not rough)
        for wdg in (self.bd_surf, self.bd_co):
            wdg.setEnabled(not rough)
        self.bd_sk_lab.setText(T("{} 个").format(len(self.bd_sk)))
        self.bd_av_lab.setText(T("{} 个").format(len(self.bd_av)))
        self.bd_faces_lab.setText(T("{} 个面").format(sum(len(ss) if isinstance(ss, (list, tuple)) else 1 for _o, ss in self.bd_faces)))

    def _pick_sketches(self, attr):
        import FreeCADGui

        objs = [o for o in FreeCADGui.Selection.getSelection()
                if getattr(o, "Shape", None) is not None and not o.Shape.isNull() and any(w.isClosed() for w in o.Shape.Wires)]
        setattr(self, attr, objs)
        self._boundary_changed()
        if not objs:
            self.status.setText(T("先在三维视图或树里选含封闭线的草图（选空就是清掉）"))

    # ---- 在视图里直接画边界 / 避让区（ADR-0351）
    def _draw(self, role):
        from freecad_addon.fc import cam_draw as DR

        self._stop_draw()
        kind = self.bd_draw_kind.currentData() or "polygon"
        text = self.bd_draw_pts.text().strip()
        if text:
            try:
                self.drawn(role, kind, DR.parse_points(text))
            except DR.DrawError as exc:
                self.status.setText(T(str(exc)))
            return
        view = _active_view()
        if view is None:
            self.status.setText(T("没有三维视图，先输入坐标再点"))
            return
        self._drawer = ViewDraw(view, self, role, kind, DR.plane_z(self.job), DR.model_vertices(self.job))
        self._drawer.start()
        self.status.setText(T(DRAW_HINTS[kind]))

    def drawn(self, role, kind, pts):
        """画好（或输入）的点 → 草图，加进本面板的边界 / 避让区列表（点“确定 / 应用”才写进工序）；返回草图"""
        from freecad_addon.fc import cam_draw as DR

        shape = DR.shape_of(kind, pts)
        if role == "chainwin":                    # 按链铣轮廓的窗口（ADR-0353）：只写坐标
            self.chain_win.setText("; ".join(f"{x:.3f} {y:.3f}" for x, y in shape["pts"]))
            self.status.setText(T("窗口画好了，点“应用”重算"))
            return None
        doc = self.op.Document
        label = T("{} 加工边界").format(self.op.Label) if role == "boundary" else T("{} 避让区").format(self.op.Label)
        sk = DR.make_sketch(doc, shape, DR.plane_z(self.job), label, self.job)
        self._drawn_objs.append(sk)
        if role == "boundary":
            self.bd_sk = list(self.bd_sk) + [sk]
            self.bd_mode.setCurrentIndex(max(self.bd_mode.findData("curves"), 0))
        else:
            self.bd_av = list(self.bd_av) + [sk]
        self._boundary_changed()
        self.status.setText(T("画好了：{}（是草图，双击可以再改）").format(sk.Label))
        return sk

    def _stop_draw(self):
        if self._drawer is not None:
            self._drawer.stop()
            self._drawer = None

    def _drop_drawn(self, keep=()):
        """面板关掉时：本次画的草图没用上的（或取消了）删掉"""
        self._stop_draw()
        keep_names = {o.Name for o in keep}
        for sk in self._drawn_objs:
            try:
                if sk.Name not in keep_names:
                    sk.Document.removeObject(sk.Name)
            except Exception as exc:  # noqa: BLE001  已经被用户删了
                FreeCAD.Console.PrintLog(f"问渠CAM 画边界：{exc}\n")
        self._drawn_objs = []

    def _pick_surf_faces(self):
        import FreeCADGui

        subs = [n for x in FreeCADGui.Selection.getSelectionEx() if x.Object == self.job.Model
                for n in x.SubElementNames if n.startswith("Face")]
        self.bd_faces = [(self.job.Model, subs)] if subs else []
        self._boundary_changed()
        if not subs:
            self.status.setText(T("先在零件上点选面（选空就是清掉）"))

    def boundary_settings(self) -> dict:
        mode = self.bd_mode.currentData() or "none"
        if mode == "curves" and not self.bd_sk:
            raise CO.CamObjError(T("加工边界选了草图，要先选草图再点“用选中的草图做边界”"))
        sm = self.bd_surf.currentData() or "none"
        if sm != "none" and not self.bd_faces:
            raise CO.CamObjError(T("选中面设成了只铣 / 避开，要先点选面再点“用选中的面”"))
        return {"BoundaryMode": mode, "BoundarySketches": self.bd_sk, "Containment": self.bd_contain.currentData() or "center",
                "BoundaryOffset": self.bd_off.value(), "ContactPoint": self.bd_cp.isChecked(), "AvoidSketches": self.bd_av,
                "SurfFaces": self.bd_faces, "SurfMode": sm, "AvoidClear": self.bd_clear.value(), "ContactOnly": self.bd_co.isChecked(),
                "AvoidLink": self.bd_link.currentData() or "lift"}

    def _axis_mode_changed(self, *_):
        k = self.ax_mode.currentData() or ""
        self.ax_ref.setEnabled(bool(k))
        self.ax_ref.setPlaceholderText(T(AXIS_HINTS.get(k, "")))
        for x in (self.ax_lead, self.ax_tilt, self.ax_leaddir):
            x.setEnabled(not k)
        self.ax_hint.setText(T("用了刀轴方式就不按前倾、侧倾；倾角限定在方式之后套用，与法向夹角冲突时以 +Z 夹角范围为准") if k
                             else T("刀轴 = 曲面法向先前倾、再侧倾；倾角限定在之后套用"))

    def axis_settings(self) -> dict:
        k = self.ax_mode.currentData() or ""
        ref = self.ax_ref.text().strip() if k else ""
        if k:
            try:
                json.loads(ref or "null")
            except ValueError as exc:
                raise CO.CamObjError(T("刀轴参考不是合法的 JSON：{}").format(exc)) from exc
            if not ref:
                raise CO.CamObjError(T("刀轴方式“{}”要填参考：{}").format(T(dict(AXIS_MODES)[k]), T(AXIS_HINTS[k])))
        return {"AxisMode": k, "AxisRef": ref, "Lead": self.ax_lead.value(), "Tilt": self.ax_tilt.value(),
                "LeadDir": self.ax_leaddir.currentData() or "", "TiltMin": self.ax_tmin.value(), "TiltMax": self.ax_tmax.value(),
                "NormalMax": self.ax_nmax.value(), "PoleMin": self.ax_pole.value(), "AvoidCollision": self.ax_avoid.isChecked()}

    def _write(self):
        op = self.op
        if op.OpKind in ("surface5", "curve5"):
            a = self.axis_settings()
            if not hasattr(op, "TiltMax"):                # 旧文档：补上新属性
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "impeller5":
            a = self.impeller_settings()
            if not hasattr(op, "ImpMode"):                # 旧文档：补上新属性
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "parallel":
            a = self.parallel_settings()
            if not hasattr(op, "PassUpDown"):             # 旧文档：补上新属性（ADR-0263、ADR-0358）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "flowline":
            if not hasattr(op, "FlowDir"):                # 旧文档：补上新属性（ADR-0364）
                op.Proxy.setup(op)
            op.FlowDir = self.fl_dir.currentData() or "u"
        if op.OpKind == "blend":
            a = self.blend_settings()
            if not hasattr(op, "BlendMode"):              # 旧文档：补上新属性（ADR-0370）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "project":
            a = self.project_settings()
            if not hasattr(op, "ProjectOps"):             # 旧文档：补上新属性（ADR-0363、ADR-0371）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "zlevel":
            a = self.zlevel_settings()
            if not hasattr(op, "ZOrder"):                 # 旧文档：补上新属性（ADR-0264、ADR-0359）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind in ("rest3d", "rest_finish", "rest"):
            a = self.rest_settings()
            if not hasattr(op, "RestPattern"):            # 旧文档：补上新属性（ADR-0266、ADR-0272）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind in ("steep_shallow", "rest_finish"):
            a = self.steep_settings()
            if not hasattr(op, "ScallopJunction"):        # 旧文档：补上新属性（ADR-0269、ADR-0270）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "scallop":
            a = self.scallop_settings()
            if not hasattr(op, "ScallopSpiral"):          # 旧文档：补上新属性（ADR-0270、ADR-0367）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "pencil":
            a = self.pencil_settings()
            if not hasattr(op, "PencilUnlimited"):        # 旧文档：补上新属性（ADR-0271、ADR-0360）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind in CO.ROUGH3D_KINDS:
            a = self.rough_settings()
            if not hasattr(op, "LinkPredrillPeck"):       # 旧文档：补上新属性（ADR-0273、0298）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind in CO.LINK_KINDS:
            a = self.link_settings()
            if not hasattr(op, "FinishWallStepDown"):     # 旧文档：补上新属性（ADR-0274、0277、0283、0285、0303、0304）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind in ("tap", "thread_mill", "thread_ext"):
            a = self.thread_settings()
            if not hasattr(op, "TapPeckRetract"):         # 旧文档：补上新属性（ADR-0294、0295、0306）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "back_bore":
            a = self.back_settings()
            if not hasattr(op, "BackDwell"):              # 旧文档：补上新属性（ADR-0293）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "fine_bore":
            a = self.bore_settings()
            if not hasattr(op, "BoreDwell"):              # 旧文档：补上新属性（ADR-0288、0289）
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind in CO.FINISH3D_KINDS + CO.ROUGH3D_KINDS + CO.REGION2D_KINDS:
            a = self.boundary_settings()
            if not hasattr(op, "BoundaryMode"):           # 旧文档：补上新属性
                op.Proxy.setup(op)
            for k, v in a.items():
                setattr(op, k, v)
        if op.OpKind == "probe":
            p = self.probe_settings()
            if not hasattr(op, "ProbeAction"):
                op.Proxy.setup(op)
            for k, v in p.items():
                setattr(op, k, v)
        if op.OpKind == "chain":
            if not hasattr(op, "ChainRampDeg"):
                op.Proxy.setup(op)
            op.ChainSide = self.chain_side.currentData()
            op.ChainLead = self.chain_lead.isChecked()
            op.ChainLeadR = self.chain_lead_r.value()
            op.ChainRamp = self.chain_ramp.isChecked()
            op.ChainRampDeg = self.chain_ramp_deg.value()
            if not hasattr(op, "ChainStart"):
                op.Proxy.setup(op)
            op.ChainDir = self.chain_dir.currentData()
            op.ChainStart = self.chain_start.text().strip()
            if not hasattr(op, "ChainMode"):
                op.Proxy.setup(op)
            op.ChainMode = self.chain_mode.currentData()
            if not hasattr(op, "ChainDepth"):
                op.Proxy.setup(op)
            op.ChainDepth = self.chain_depth.value()
            if not hasattr(op, "ChainStep3d"):
                op.Proxy.setup(op)
            op.ChainStep3d = self.chain_step3d.value()
            if not hasattr(op, "ChainWindow"):
                op.Proxy.setup(op)
            op.ChainWindow = self.chain_win.text().strip()        # 窗口 + 判法（ADR-0353）
            op.ChainWindowHow = self.chain_win_how.currentData()
            if op.ChainWindow and op.ChainMode == "auto":
                op.ChainMode = "window"
            if not hasattr(op, "ChainZRange"):
                op.Proxy.setup(op)
            op.ChainZRange = self.chain_zr.text().strip()         # 高度范围（ADR-0356）
        if op.OpKind == "engrave":
            if not hasattr(op, "Engrave"):
                op.Proxy.setup(op)
            op.Engrave = json.dumps(self.engrave_settings(), ensure_ascii=False)
            if hasattr(op, "WrapRadius"):
                op.WrapRadius = self.eng_wrap.value()
        op.ToolId, op.ToolNumber = self.tool.currentData() or "", self.tno.value()
        op.Vc, op.Feed, op.Ap, op.StepOver = self.vc.value(), self.feed.value(), self.ap.value(), self.stepover.value()
        if not hasattr(op, "AllowRadial"):        # Q1、Q2 存的文档
            op.Proxy.setup(op)
        op.AllowRadial, op.AllowAxial = self.allow_r.value(), self.allow_z.value()
        op.Clearance, op.Retract = self.clear.value(), self.retract.value()
        if op.OpKind in ("profile", "finish", "bore"):
            if not hasattr(op, "WearComp"):           # 旧文档：补上新属性
                op.Proxy.setup(op)
            op.WearComp = self.wear.isChecked()
        if op.Status == "已确认":
            op.Status = "草稿"                      # 改了就要重新确认

    def apply(self):
        try:
            def work():
                with CO.undoable(self.op.Document, "修改工序"):  # 改参数 + 重算刀路是一个撤销步骤；重算失败、取消参数一起撤回（ADR-0234）
                    self._write()
                    CO.regenerate(self.op)
            _busy("重算刀路", work)
            self.status.setText(T("刀路已重算"))
            return True
        except Exception as exc:  # noqa: BLE001
            self.status.setText(T(str(exc)))
            return False

    def accept(self):
        if not self.apply():
            return False
        try:
            CO.confirm(self.op)
        except CO.CamObjError as exc:
            self.status.setText(T(str(exc)))
            return False
        self._drop_unused()
        self.op.Document.recompute()
        _close()
        return True

    def reject(self):
        self._drop_unused()
        _close()
        return True

    def _drop_unused(self):
        if getattr(self, "_drawn_objs", None) is not None:
            self._drop_drawn(keep=list(getattr(self.op, "BoundarySketches", None) or []) + list(getattr(self.op, "AvoidSketches", None) or []))

    def getStandardButtons(self):
        from PySide import QtWidgets

        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel


# ---------------------------------------------------------------- 命令
def _selected(test):
    return [o for o in FreeCADGui.Selection.getSelection() if test(o)]


class NewJobCommand:
    def __init__(self, kind):
        self.kind = kind

    def GetResources(self):
        if self.kind == "turn":
            return {"MenuText": T("新建车削作业"), "ToolTip": T("选中回转体零件，建作业：读出外圆、槽、内孔，建两次装夹；轴线不沿 Z 时自动建一个摆正的副本来编程")}
        return {"MenuText": T("新建铣削作业"), "ToolTip": T("选中零件，建作业：零件包围盒当毛坯，一次装夹")}

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        from PySide import QtWidgets

        sel = [o for o in FreeCADGui.Selection.getSelection() if hasattr(o, "Shape") and not CO.is_op(o)]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在模型树或三维视图里选中一个零件"))
            return
        try:
            job = CO.new_job(FreeCAD.ActiveDocument, sel[0], self.kind)
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        edit(job)


class TiltSetupCommand:
    """3+2 倾斜面（ADR-0106 C2a）：在三维视图里点零件上的一个平面 → 铣削作业加一个倾斜面装夹，以后在这个装夹里加工序"""

    def GetResources(self):
        return {"MenuText": T("新建倾斜面装夹"),
                "ToolTip": T("点零件上的一个平面或一个孔的内壁：建一个倾斜面装夹（3+2 定位），这个装夹里的工序在这个平面上 / 沿这个孔的方向加工")}

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def run(self, obj, sub):
        """选中的 obj（零件）、sub（FaceN）→ 新装夹；找不到作业或面不对时抛 CamObjError"""
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind == "mill"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建铣削作业，再点它上面的平面")
        return CO.new_tilt_setup(jobs[0], sub)

    def Activated(self):
        from PySide import QtWidgets

        sel = [(s.Object, n) for s in FreeCADGui.Selection.getSelectionEx() for n in s.SubElementNames if n.startswith("Face")]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在三维视图里点零件上的一个平面"))
            return
        try:
            s = self.run(*sel[0])
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(s)


class HoleSetupsCommand:
    """任意方向的孔（ADR-0209）：选中零件 → 不从顶面进刀的孔按进刀方向各建一个倾斜面装夹，加钻孔、沉孔、锪孔口工序"""

    def GetResources(self):
        return {"MenuText": T("按孔方向建装夹"),
                "ToolTip": T("侧面、斜面上的孔按进刀方向归组，机床够得着的方向各建一个倾斜面装夹（3+2），加钻孔、沉孔、锪孔口工序")}

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def run(self, obj):
        """选中的零件 → hole_setups 的结果；没有铣削作业时抛 CamObjError"""
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind == "mill"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建铣削作业，再按孔方向建装夹")
        return CO.hole_setups(jobs[0])

    def Activated(self):
        from PySide import QtWidgets

        sel = [o for o in FreeCADGui.Selection.getSelection() if hasattr(o, "Shape") and not CO.is_op(o)]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在模型树或三维视图里选中一个零件"))
            return
        try:
            r = _busy("按孔方向建装夹", self.run, sel[0])
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        msg = T("建了 {} 个装夹、{} 道工序").format(len(r["setups"]), len(r["ops"]))
        if r["notes"]:
            msg += "\n\n" + "\n".join(T(n) for n in r["notes"])
        QtWidgets.QMessageBox.information(None, T("问渠CAM"), msg)


class Drill5Command(HoleSetupsCommand):
    """五轴逐孔钻（ADR-0380）：选中零件 → 所有孔（任意方向）按直径各建一道五轴逐孔钻工序，一道工序逐孔转刀轴、安全球连接"""

    def GetResources(self):
        return {"MenuText": T("五轴逐孔钻"),
                "ToolTip": T("零件上所有方向的孔按直径各建一道工序：一道工序里逐孔转刀轴钻，孔与孔之间经安全球连接（五轴或四轴机床）")}

    def run(self, obj):
        """选中的零件 → drill5_holes 的结果；没有铣削作业时抛 CamObjError"""
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind == "mill"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建铣削作业（机床选五轴加工中心或四轴立加），再做五轴逐孔钻")
        return CO.drill5_holes(jobs[0])

    def Activated(self):
        from PySide import QtWidgets

        sel = [o for o in FreeCADGui.Selection.getSelection() if hasattr(o, "Shape") and not CO.is_op(o)]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在模型树或三维视图里选中一个零件"))
            return
        try:
            r = _busy("五轴逐孔钻", self.run, sel[0])
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        msg = T("建了 {} 道五轴逐孔钻工序").format(len(r["ops"]))
        if r["notes"]:
            msg += "\n\n" + "\n".join(T(n) for n in r["notes"])
        QtWidgets.QMessageBox.information(None, T("问渠CAM"), msg)


class Deburr5Command(Drill5Command):
    """五轴去毛刺（ADR-0386）：选中零件 → 三轴够不着的凸锐边（斜面、曲面、侧面、斜交的边）全部倒钝，建一道五轴去毛刺工序"""

    def GetResources(self):
        return {"MenuText": T("五轴去毛刺"),
                "ToolTip": T("三轴够不着的锐边（斜面、曲面、侧面上的边，斜交的边）用倒角刀五轴倒钝 C0.3：刀轴逐点转，锥面贴着对称倒角；"
                             "离零件底面太近（刀会碰夹具）的那段不倒")}

    def run(self, obj):
        """选中的零件 → deburr5_edges 的结果；没有铣削作业时抛 CamObjError"""
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind == "mill"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建铣削作业（机床选五轴加工中心），再做五轴去毛刺")
        return CO.deburr5_edges(jobs[0])

    def Activated(self):
        from PySide import QtWidgets

        sel = [o for o in FreeCADGui.Selection.getSelection() if hasattr(o, "Shape") and not CO.is_op(o)]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在模型树或三维视图里选中一个零件"))
            return
        try:
            r = _busy("五轴去毛刺", self.run, sel[0])
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        msg = T("建了工序：{}").format(r["ops"][0].Label)
        if r["notes"]:
            msg += "\n\n" + "\n".join(T(n) for n in r["notes"])
        QtWidgets.QMessageBox.information(None, T("问渠CAM"), msg)


class DeburrCommand(HoleSetupsCommand):
    """锐边去毛刺（ADR-0382）：选中零件 → 三轴够得着的锐边全部倒钝，建一道倒角工序（C0.3，可在工序属性 DeburrWidth 改）"""

    def GetResources(self):
        return {"MenuText": T("锐边去毛刺"),
                "ToolTip": T("零件上三轴够得着的锐边（外轮廓、凸台、孔口、型腔口的上边）全部用倒角刀倒钝 C0.3；只倒几条边就建倒角工序再点选边")}

    def run(self, obj):
        """选中的零件 → deburr_sharp_edges 建的工序；没有铣削作业时抛 CamObjError"""
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind == "mill"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建铣削作业，再去毛刺")
        with CO.undoable(FreeCAD.ActiveDocument, "锐边去毛刺"):   # 建收尾组和加工序是同一步：出错一起撤
            return CO.deburr_sharp_edges(CO.finish_setup(jobs[0]))

    def Activated(self):
        from PySide import QtWidgets

        sel = [o for o in FreeCADGui.Selection.getSelection() if hasattr(o, "Shape") and not CO.is_op(o)]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在模型树或三维视图里选中一个零件"))
            return
        try:
            op = _busy("锐边去毛刺", self.run, sel[0])
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("建了工序：{}").format(op.Label) + _deburr_left(op))


def _deburr_left(op) -> str:
    """去毛刺有边段没倒：提示里加一句（ADR-0392）"""
    from freecad_addon.fc import cam_fc

    left = (op.Reason or "").partition("；" + cam_fc.DEBURR_SKIP)[2]
    return "\n" + T("有边段没倒：刀身会切进旁边的零件，要换小刀或手工倒（见工序说明）") if left else ""


class RestSetupsCommand(HoleSetupsCommand):
    """五轴残料开粗（ADR-0258）：选中零件 → 顶面往下铣不到的残料按方向归组，机床够得着的方向各建一个倾斜面装夹，加三维残料开粗"""

    def GetResources(self):
        return {"MenuText": T("按残料建装夹"),
                "ToolTip": T("已有工序走完后顶面铣不到的残料（侧面型腔、倒扣下面）按方向归组，机床够得着的方向各建一个倾斜面装夹（3+2），"
                             "加三维残料开粗")}

    def run(self, obj):
        """选中的零件 → rest_setups 的结果；没有铣削作业时抛 CamObjError"""
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind == "mill"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建铣削作业，再按残料建装夹")
        return CO.rest_setups(jobs[0])

    def Activated(self):
        from PySide import QtWidgets

        sel = [o for o in FreeCADGui.Selection.getSelection() if hasattr(o, "Shape") and not CO.is_op(o)]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在模型树或三维视图里选中一个零件"))
            return
        try:
            r = _busy(self.GetResources()["MenuText"], self.run, sel[0])
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        msg = T("建了 {} 个装夹、{} 道工序").format(len(r["setups"]), len(r["ops"]))
        if r["notes"]:
            msg += "\n\n" + "\n".join(T(n) for n in r["notes"])
        QtWidgets.QMessageBox.information(None, T("问渠CAM"), msg)


class PlaneSetupsCommand(RestSetupsCommand):
    """按斜面建装夹（ADR-0387）：选中零件 → 斜面面铣、斜面 / 侧面上的型腔按方向各建一个倾斜面装夹（3+2）"""

    def GetResources(self):
        return {"MenuText": T("按斜面建装夹"),
                "ToolTip": T("零件上的斜面、侧面按方向归组，机床够得着的方向各建一个倾斜面装夹（3+2）：斜面面铣、斜面和侧面上的型腔；"
                             "孔用“按孔方向建装夹”")}

    def run(self, obj):
        """选中的零件 → plane_setups 的结果；没有铣削作业时抛 CamObjError"""
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind == "mill"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建铣削作业，再按斜面建装夹")
        return CO.plane_setups(jobs[0])


class LiveOpCommand:
    """车铣中心的动力刀工序（ADR-0106 C2b）：在三维视图里点槽底 / 型腔底 → 车削作业对应的装夹（右端或调头）加一道端面铣或圆柱面键槽"""

    def __init__(self, kind):
        self.kind = kind

    def GetResources(self):
        tip = {"live_face": "点零件端面上的槽底或型腔底：用轴向动力刀、极坐标插补铣（车铣中心）",
               "live_keyway": "点圆柱面上键槽的底面：用径向动力刀、圆柱插补铣（车铣中心）",
               "live_flat": "点圆柱面上平底槽的底面（可宽于刀径）：C 轴分度、径向动力刀 Y 轴铣（车铣中心）",
               "live_incl_hole": "点斜孔的内圆柱面：B 轴转到孔的方向、C 分度后钻孔（B 轴车铣中心，ADR-0196）"}[self.kind]
        return {"MenuText": T(CO.LIVE_KINDS[self.kind]), "ToolTip": T(tip)}

    def IsActive(self):
        s = _target_setup()
        return FreeCAD.ActiveDocument is not None and (s is None or CO.job_of(s).Kind == "turn")

    def run(self, obj, sub):
        """选中的 obj（零件）、sub（FaceN）→ 新工序；找不到作业或面不对时抛 CamObjError"""
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind == "turn"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建车削作业（机床选车铣中心），再点它上面的面")
        side = CO.live_side(jobs[0], sub, self.kind)
        return CO.add_live_op(next(s for s in CO.setups(jobs[0]) if s.Side == side), self.kind, sub)

    def Activated(self):
        from PySide import QtWidgets

        sel = [(s.Object, n) for s in FreeCADGui.Selection.getSelectionEx() for n in s.SubElementNames if n.startswith("Face")]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在三维视图里点槽底或型腔底（一个平面）"))
            return
        try:
            op = _busy("添加工序", self.run, *sel[0])
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        FreeCAD.ActiveDocument.recompute()
        edit(op)


class FiveOpCommand:
    """五轴联动工序（ADR-0106 C3d）：在三维视图里点直纹面 / 曲面 / 边 → 铣削作业（五轴机床）的第一个装夹加一道五轴工序"""

    def __init__(self, kind):
        self.kind = kind

    def GetResources(self):
        tip = {"swarf5": "点一个或几个直纹面（圆锥、斜面、直纹曲面）：平底刀侧刃贴着面，刀轴沿直纹线（五轴联动）",
               "surface5": "点一个曲面：球头刀按曲面法向加前倾、侧倾精加工（五轴联动）",
               "curve5": "点一条或几条边：球头刀沿边走，刀轴取边旁边朝上那个面的法向（五轴联动）",
               "impeller5": "依次点轮毂面、流道两侧的两个叶片面：流道开粗、轮毂精加工、叶片精加工，按叶片数复制到所有流道（五轴联动）"}[self.kind]
        return {"MenuText": T(CO.FIVE_KINDS[self.kind]), "ToolTip": T(tip)}

    def IsActive(self):
        s = _target_setup()
        return FreeCAD.ActiveDocument is not None and (s is None or CO.job_of(s).Kind != "turn")

    def run(self, obj, subs):
        jobs = [j for j in FreeCAD.ActiveDocument.Objects if CO.is_job(j) and j.Model == obj and j.Kind != "turn"]
        if not jobs:
            raise CO.CamObjError("先给这个零件建铣削作业（机床选五轴加工中心），再点它上面的面或边")
        with CO.undoable(FreeCAD.ActiveDocument, "添加工序"):     # 建收尾组和加工序是同一步：出错一起撤
            return CO.add_five_op(CO.finish_setup(jobs[0]), self.kind, list(subs))

    def Activated(self):
        from PySide import QtWidgets

        want = "Edge" if self.kind == "curve5" else "Face"
        sel = [(s.Object, [n for n in s.SubElementNames if n.startswith(want)]) for s in FreeCADGui.Selection.getSelectionEx()]
        sel = [x for x in sel if x[1]]
        if not sel:
            QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在三维视图里点边" if self.kind == "curve5" else "先在三维视图里点面"))
            return
        try:
            op = _busy("添加工序", self.run, *sel[0])
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        FreeCAD.ActiveDocument.recompute()
        edit(op)


OP_ACCEL = {"regen": "Y, R", "confirm": "Y, C", "up": "Y, U", "down": "Y, D"}   # 快捷键（ADR-0237）：Y 开头的两键序列


class OpCommand:
    """对选中的工序：重算刀路 / 确认 / 上移 / 下移。重算、确认可以选装夹或作业，一次处理里面所有工序（ADR-0237）"""

    def __init__(self, action):
        self.action = action

    def GetResources(self):
        text = {"regen": ("重算刀路", "按工序现在的刀具和参数重算刀路（选装夹或作业就重算其中所有工序）"),
                "confirm": ("确认工序", "参数在刀具样本范围内就记为已确认（选装夹或作业就确认其中所有工序）"),
                "up": ("上移", "在本装夹里往前挪一道"), "down": ("下移", "在本装夹里往后挪一道")}[self.action]
        return {"MenuText": T(text[0]), "ToolTip": T(text[1]), "Accel": OP_ACCEL[self.action]}

    def IsActive(self):
        if self.action in ("regen", "confirm"):
            return bool(CO.ops_in(FreeCADGui.Selection.getSelection()))
        return bool(_selected(CO.is_op))

    def Activated(self):
        from PySide import QtWidgets

        try:
            if self.action in ("regen", "confirm"):
                sel = FreeCADGui.Selection.getSelection()
                fails = (_busy("重算刀路", CO.batch, sel, "regen") if self.action == "regen" else CO.batch(sel, "confirm"))
                if fails:
                    QtWidgets.QMessageBox.warning(None, T("问渠CAM"), "\n".join(f"{n}：{T(e)}" for n, e in fails[:12])
                                                  + ("\n…" if len(fails) > 12 else ""))
            else:
                for op in _selected(CO.is_op):
                    CO.move(op, -1 if self.action == "up" else 1)
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        FreeCAD.ActiveDocument.recompute()


class JobActionCommand:
    def __init__(self, action):
        self.action = action

    def GetResources(self):
        text = {"edit": ("作业设置与计算…", "机床、数控系统、材料、夹具；起草、计算并检查、保存程序")}[self.action]
        return {"MenuText": T(text[0]), "ToolTip": T(text[1]), "Accel": "Y, J"}

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None and any(CO.is_job(o) for o in FreeCAD.ActiveDocument.Objects)

    def Activated(self):
        sel = _selected(CO.is_job)
        job = sel[0] if sel else next(o for o in FreeCAD.ActiveDocument.Objects if CO.is_job(o))
        edit(job)


def _target_setup():
    """新工序加到哪个装夹：选中的装夹 / 选中工序所在的装夹 / 选中（或唯一）作业的第一个装夹"""
    for o in FreeCADGui.Selection.getSelection():
        if CO.is_setup(o):
            return o
        if CO.is_op(o):
            return CO.setup_of(o)
        if CO.is_job(o):
            return CO.setups(o)[0]
    doc = FreeCAD.ActiveDocument
    jobs = [o for o in doc.Objects if CO.is_job(o)] if doc else []
    return CO.setups(jobs[-1])[0] if jobs else None


def engrave_input(setup):
    """刻字 / 刻线的输入：视图里选了零件的边 → {"edges": [...]}；没选 → 弹框填文字（缺省放在零件左下角往里 2 mm），取消返回 None"""
    from PySide import QtWidgets

    job = CO.job_of(setup)
    sel = FreeCADGui.Selection.getSelectionEx()
    edges = [n for x in sel if x.Object == job.Model for n in x.SubElementNames if n.startswith("Edge")]
    if edges:
        return {"edges": edges}
    text, ok = QtWidgets.QInputDialog.getText(None, T("刻字"), T("要刻的文字（没选边时刻文字；要沿线刻就先在视图里点选零件上的边）："))
    if not ok or not text.strip():
        return None
    bb = job.Model.Shape.BoundBox
    return {"engrave": {"text": text, "x": bb.XMin + 2.0, "y": bb.YMin + 2.0}}     # 刻在零件顶面（z 缺省 0），位置、字高在工序面板里改


class AddOpCommand:
    def __init__(self, kind, turn):
        self.kind, self.turn = kind, turn

    def GetResources(self):
        name = (CO.TURN_KINDS if self.turn else CO.MILL_KINDS)[self.kind]
        return {"MenuText": T(name), "ToolTip": T("在选中的装夹里加一道工序（草稿）：刀和参数按规则定，改好后确认")}

    def IsActive(self):
        s = _target_setup()
        return s is not None and (CO.job_of(s).Kind == "turn") == self.turn

    def Activated(self):
        from PySide import QtWidgets

        s = _target_setup()
        kw = {}
        if self.kind == "engrave":                    # 刻字 / 刻线（ADR-0241）：选了零件上的边就沿边刻，没选就填文字
            kw = engrave_input(s)
            if kw is None:
                return
        if self.kind == "probe":                      # 测头测量（ADR-0245）：先点选要测的面
            job = CO.job_of(s)
            faces = [n for x in FreeCADGui.Selection.getSelectionEx() if x.Object == job.Model
                     for n in x.SubElementNames if n.startswith("Face")]
            if not faces:
                QtWidgets.QMessageBox.information(None, T("问渠CAM"),
                                                  T("先在视图里点选要测的面：一个孔 / 外圆的圆柱面、槽 / 凸台的两侧面或一个平面"))
                return
            kw = {"edges": faces}
        if self.kind == "chain":                      # 按链铣轮廓（ADR-0300）：先点选边
            job = CO.job_of(s)
            edges = [n for x in FreeCADGui.Selection.getSelectionEx() if x.Object == job.Model
                     for n in x.SubElementNames if n.startswith("Edge")]
            if not edges:
                QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在视图里点选零件上的边（选一条就会沿相连的边自动接成链）"))
                return
            kw = {"edges": [n for x in FreeCADGui.Selection.getSelectionEx() if x.Object == job.Model
                            for n in x.SubElementNames]}         # 框选混着面、顶点也传过去：按窗口框选只留水平边（ADR-0346）
        if self.kind == "flowline":                   # 流线精加工（ADR-0364）：先点选面
            job = CO.job_of(s)
            faces = [n for x in FreeCADGui.Selection.getSelectionEx() if x.Object == job.Model
                     for n in x.SubElementNames if n.startswith("Face")]
            if not faces:
                QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在视图里点选要顺着它走的零件面"))
                return
            kw = {"edges": faces}
        if self.kind == "blend":                      # 混合精加工（ADR-0370）：先选两个草图
            job = CO.job_of(s)
            sks = [o for o in FreeCADGui.Selection.getSelection()
                   if o is not job.Model and getattr(o, "Shape", None) is not None and not o.Shape.isNull() and o.Shape.Edges]
            if len(sks) != 2:
                QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在树里选两个草图（两条引导线，按选的先后算第一、第二条）"))
                return
            kw = {"sketches": sks}
        if self.kind == "project":                    # 投影精加工（ADR-0363）：先选草图
            job = CO.job_of(s)
            sks = [o for o in FreeCADGui.Selection.getSelection()
                   if hasattr(o, "OpKind") or (o is not job.Model and getattr(o, "Shape", None) is not None
                                               and not o.Shape.isNull() and o.Shape.Edges)]   # 工序：投影它的二维刀路（ADR-0371）
            if not sks:
                QtWidgets.QMessageBox.information(None, T("问渠CAM"), T("先在树里选要投影的草图（开口、封闭的线都行）或前面的工序"))
                return
            kw = {"sketches": sks}
        try:
            op = _busy("添加工序", CO.add_op, s, self.kind, **kw)
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
            return
        FreeCAD.ActiveDocument.recompute()
        edit(op)


class AddOpGroup:
    """工具栏上的“新建工序”下拉：车、铣各自的工序类型（只有当前作业那一类可用）"""

    def GetCommands(self):
        return tuple(ADD_OPS)

    def GetDefaultCommand(self):
        return 0

    def GetResources(self):
        return {"MenuText": T("新建工序"), "ToolTip": T("在选中的装夹里加一道工序")}

    def IsActive(self):
        return _target_setup() is not None


class OpEditCommand:
    """复制 / 隐藏或显示刀路"""

    def __init__(self, action):
        self.action = action

    def GetResources(self):
        text = {"copy": ("复制工序", "复制选中的工序，放在它后面（草稿）"),
                "hide": ("隐藏 / 显示刀路", "切换选中工序的刀路线框"),
                "reverse": ("刀路反向", "选中工序的各段倒过来走（顺铣变逆铣，计算时会提示）；斜线、螺旋下刀的段、磨损刀补的段不能反向"),
                "reorder": ("按最短空走重排", "同一层里按最近的下一段重排，减少空走；层与层的先后不变"),
                "drop": ("删除刀路段", "输入段号删掉这些段（如 2, 5-7）"),
                "split": ("拆分工序", "在某一段前把工序拆成两道（后一道放在紧跟着的副本里）"),
                "clear": ("清除刀路编辑", "去掉这道工序的反向、重排、删段、拆分，按参数重算刀路")}[self.action]
        accel = {"copy": "Y, P", "hide": "Y, H", "reverse": "Y, V", "reorder": "Y, O"}.get(self.action)
        return {"MenuText": T(text[0]), "ToolTip": T(text[1]), **({"Accel": accel} if accel else {})}

    def IsActive(self):
        return bool(_selected(CO.is_op))

    def Activated(self):
        from PySide import QtWidgets

        from analysis.cam import pathedit as _PE

        for op in _selected(CO.is_op):
            try:
                if self.action == "copy":
                    CO.copy_op(op)
                elif self.action == "hide":
                    op.ViewObject.Visibility = not op.ViewObject.Visibility
                elif self.action in ("reverse", "reorder"):
                    CO.edit_path(op, {"op": self.action})
                elif self.action == "clear":
                    _busy("重算刀路", CO.clear_edits, op)
                else:
                    n = CO.path_blocks(op)
                    if self.action == "drop":
                        txt, ok = QtWidgets.QInputDialog.getText(None, T("问渠CAM"), T("{}：共 {} 段，输入要删的段号（如 2, 5-7）").format(op.Label, n))
                        if ok and txt.strip():
                            CO.edit_path(op, {"op": "drop", "blocks": _PE.parse_blocks(txt)})
                    else:
                        k, ok = QtWidgets.QInputDialog.getInt(None, T("问渠CAM"), T("{}：共 {} 段，在第几段前拆开").format(op.Label, n),
                                                              2, 2, max(2, n), 1)
                        if ok:
                            CO.split_op(op, k)
            except Exception as exc:  # noqa: BLE001
                QtWidgets.QMessageBox.warning(None, T("问渠CAM"), T(str(exc)))
                return
        FreeCAD.ActiveDocument.recompute()



def _replay_cmd():
    from freecad_addon.gui import cam_replay

    return cam_replay.ReplayCommand()


ADD_OPS = {**{f"FAP_CamAddTurn_{k}": AddOpCommand(k, True) for k in CO.TURN_KINDS},
           **{f"FAP_CamAddMill_{k}": AddOpCommand(k, False) for k in CO.MILL_KINDS}}

COMMANDS = {"FAP_CamNewTurnJob": NewJobCommand("turn"), "FAP_CamNewMillJob": NewJobCommand("mill"),
            "FAP_CamJob": JobActionCommand("edit"), "FAP_CamOpRegen": OpCommand("regen"), "FAP_CamOpConfirm": OpCommand("confirm"),
            "FAP_CamOpUp": OpCommand("up"), "FAP_CamOpDown": OpCommand("down"), "FAP_CamOpCopy": OpEditCommand("copy"),
            "FAP_CamOpHide": OpEditCommand("hide"), **{f"FAP_CamOp_{a}": OpEditCommand(a) for a in ("reverse", "reorder", "drop", "split", "clear")}, **ADD_OPS, "FAP_CamNewOp": AddOpGroup(), "FAP_CamReplay": _replay_cmd(),
            "FAP_CamTiltSetup": TiltSetupCommand(), "FAP_CamHoleSetups": HoleSetupsCommand(),
            "FAP_CamRestSetups": RestSetupsCommand(), "FAP_CamPlaneSetups": PlaneSetupsCommand(),
            **{f"FAP_CamLive_{k}": LiveOpCommand(k) for k in CO.LIVE_KINDS},
            **{f"FAP_CamFive_{k}": FiveOpCommand(k) for k in CO.FIVE_KINDS if k not in ("drill5", "deburr5")},
            "FAP_CamFive_drill5": Drill5Command(), "FAP_CamDeburr": DeburrCommand(), "FAP_CamFive_deburr5": Deburr5Command()}



def register():
    for name, cmd in COMMANDS.items():
        FreeCADGui.addCommand(name, cmd)


def show_report(parent, title, markdown):
    """Markdown 报告窗口：看、存成文件"""
    from PySide import QtWidgets

    dlg = QtWidgets.QDialog(parent)
    dlg.setWindowTitle(title)
    lay = QtWidgets.QVBoxLayout(dlg)
    view = QtWidgets.QTextBrowser()
    view.setMarkdown(markdown)
    lay.addWidget(view)
    row = QtWidgets.QHBoxLayout()
    save = QtWidgets.QPushButton(T("存成文件…"))

    def do_save():
        path, _ = QtWidgets.QFileDialog.getSaveFileName(dlg, T("存成文件"), "program-diff.md", "Markdown (*.md)")
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(markdown)
    save.clicked.connect(do_save)
    close = QtWidgets.QPushButton(T("关闭"))
    close.clicked.connect(dlg.accept)
    row.addStretch(1)
    row.addWidget(save)
    row.addWidget(close)
    lay.addLayout(row)
    dlg.resize(760, 560)
    dlg.show()
    dlg.view = view
    return dlg
