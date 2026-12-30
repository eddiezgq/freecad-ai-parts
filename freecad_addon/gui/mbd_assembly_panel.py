"""装配体多体动力学窗口（ADR-0097 D5c，补充十二；D8b 补充二十二）：STEP 导入与运动副草稿确认、驱动与分析设置、
柔性零件、计算、核查结论、曲线、动画（柔性零件画变形与应力云图）、计算报告。

流程逻辑在 freecad_addon/core/mbd_study.py；这里只管界面。计算在后台线程，不卡界面。
"""

from __future__ import annotations

import json
import math
import threading
import time

import FreeCAD as App
from PySide import QtCore, QtWidgets

from analysis.mbd import mates as MT
from assist.i18n import tr as T
from assist.i18n import tr_block
from freecad_addon.core import mbd_runs as MR
from freecad_addon.core import mbd_study as ST
from freecad_addon.gui.flow_layout import FlowLayout

INTEGRATORS = (("auto", "自动（按模型挑，刚时自动换 Radau）"), ("DOP853", "DOP853 显式"), ("Radau", "Radau 隐式（刚系统）"),
               ("BDF", "BDF 隐式变阶（刚系统）"), ("HHT", "HHT 隐式（柔性体、梁）"))


class _TrLabel(QtWidgets.QLabel):
    """显示前按界面语言翻的标签（状态栏、核查结论；ADR-0102 第 2 步）"""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setText(text)

    def setText(self, text):
        super().setText(tr_block(text))          # 多条消息用换行拼起来：逐行翻（整段对不上表会退成逐词替换，中英夹杂）


_CURRENT = []


def current():
    """开着的装配体动力学面板（模型树里双击改力元时取测量量名单用）"""
    return _CURRENT[-1] if _CURRENT else None


def _cjk_font():
    """曲线图例、坐标轴里的中文：matplotlib 缺省字体没有汉字（显示成方框）。挑一个系统里有的中文字体放在前面"""
    try:
        from matplotlib import font_manager, rcParams
    except Exception:  # noqa: BLE001 — 没有 matplotlib 时不画图
        return
    have = {f.name for f in font_manager.fontManager.ttflist}
    prefer = ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "WenQuanYi Micro Hei",
              "WenQuanYi Zen Hei", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK JP", "Noto Sans CJK TC")
    name = next((n for n in prefer if n in have), None) or next(
        (n for n in sorted(have) if any(k in n for k in ("CJK", "Hei", "Han Sans", "YaHei", "Ming"))), None)
    if name:
        rcParams["font.sans-serif"] = [name, *[f for f in rcParams["font.sans-serif"] if f != name]]
        rcParams["axes.unicode_minus"] = False


def _PassWheelCanvas(base):
    """曲线图不用滚轮缩放：滚轮交给外层滚动区（0.7.5：鼠标停在图上滚不动面板）"""

    class Canvas(base):
        def wheelEvent(self, event):
            event.ignore()

    return Canvas


def _narrow_cell_combo(c, chars=12):
    """0.7.6 录屏查出：表格里的下拉框按最长选项（加速度函数、负载的长说明）撑宽，把右边几列挤出面板。
    收起时只占 chars 个字宽（长说明截断），展开的列表按最长选项全文显示"""
    c.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
    c.setMinimumContentsLength(chars)
    fm = c.fontMetrics()
    c.view().setMinimumWidth(max(fm.horizontalAdvance(c.itemText(i)) for i in range(c.count())) + 32
                             if c.count() else 0)
    c.view().setTextElideMode(QtCore.Qt.ElideNone)


def _narrow(root):
    """0.7.5：长下拉项（英文“Auto (chosen from the model; …)”）不撑宽面板；表单的标签太长就把输入框放到下一行"""
    for c in root.findChildren(QtWidgets.QComboBox):
        c.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        c.setMinimumContentsLength(8)
        c.setMinimumWidth(c.fontMetrics().horizontalAdvance("M" * 10))   # 有的样式下最小提示仍按最长项算：直接给最小宽度
    for f in root.findChildren(QtWidgets.QFormLayout):
        f.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)


def _localize(root):
    """窗口建好以后把固定文字按界面语言翻一遍：标题、按钮、勾选框、分组、标签、提示、表头、下拉项（数据不变）"""
    if hasattr(root, "windowTitle"):
        root.setWindowTitle(T(root.windowTitle()))
    for w in root.findChildren(QtWidgets.QWidget):
        if isinstance(w, QtWidgets.QGroupBox):
            w.setTitle(T(w.title()))
        elif isinstance(w, (QtWidgets.QPushButton, QtWidgets.QCheckBox)) or isinstance(w, QtWidgets.QLabel) and not isinstance(w, _TrLabel):
            w.setText(T(w.text()))
        elif isinstance(w, QtWidgets.QTableWidget):
            w.setHorizontalHeaderLabels([T(w.horizontalHeaderItem(c).text()) for c in range(w.columnCount())
                                         if w.horizontalHeaderItem(c) is not None])
        elif isinstance(w, QtWidgets.QComboBox):
            for k in range(w.count()):
                w.setItemText(k, T(w.itemText(k)))
        if isinstance(w, QtWidgets.QLineEdit) and w.placeholderText():     # 0.7.5：输入框的灰色提示原来没翻
            w.setPlaceholderText(T(w.placeholderText()))
        if w.toolTip():
            w.setToolTip(T(w.toolTip()))


def draw_curves(figure, t, cv, names, runs, compared, k):
    """画曲线（面板和曲线窗口共用）：同单位一张图、不同单位上下分开；勾选的历次结果叠画虚线；竖线在第 k 帧。返回竖线"""
    cur_n = runs[-1]["n"] if runs else None
    others = [r for r in compared if r["n"] != cur_n]
    names = [n for n in names if n in cv]
    units = []
    for n in names:
        if cv[n][0] not in units:
            units.append(cv[n][0])
    figure.clear()
    cursors = []
    if not units:
        return cursors
    axes = figure.subplots(len(units), 1, sharex=True, squeeze=False)[:, 0]
    for ax, u in zip(axes, units, strict=True):
        mine = [n for n in names if cv[n][0] == u]
        for n in mine:
            lab = T(n) if not others else T("{} · {}").format(T(runs[-1]["name"]), T(n))
            ax.plot(t, cv[n][1], label=lab)
            for r in others:                            # 历次结果叠画（虚线），对标 Adams 3.9
                if n in r["curves"]:
                    ax.plot(r["times_s"], r["curves"][n][1], ls="--", label=T("{} · {}").format(T(r["name"]), T(n)))
        ax.set_ylabel(u)
        ax.grid(True, alpha=0.3)
        ax.ticklabel_format(axis="y", useOffset=False)   # 常值曲线不要“1e-11+1.666”这种偏移刻度
        ys = [y for n in mine for y in cv[n][1] if math.isfinite(y)]
        if ys:
            lo, hi = min(ys), max(ys)
            mid = 0.5 * (lo + hi)
            if hi - lo <= 1e-6 * max(abs(mid), 1e-12) and not others:    # 几乎是常数：上下留 2 %，刻度读得出数
                pad = max(0.02 * abs(mid), 1e-9)
                ax.set_ylim(mid - pad, mid + pad)
        if len(mine) > 1 or others:
            ax.legend(fontsize=7, loc="best")
        if len(t):
            cursors.append(ax.axvline(t[min(k, len(t) - 1)], color="#c0392b", lw=1))
    axes[-1].set_xlabel("t / s")
    return cursors


class CurveWindow(QtWidgets.QWidget):
    """另开的曲线窗口（0.7.6 第十一节④，对标 Adams 3.7 的多窗口）：自己勾曲线，画法同面板，竖线跟动画走；
    关掉就从文档里去掉，开着的随文档保存、重开还原"""

    def __init__(self, panel, curves, n):
        super().__init__(None, QtCore.Qt.Window)
        self.panel = panel
        self.setWindowTitle(T("问渠动力学曲线 {}").format(n))
        lay = QtWidgets.QVBoxLayout(self)
        self.list = QtWidgets.QListWidget()
        self.list.setMaximumHeight(110)
        lay.addWidget(self.list)
        self.figure, self.canvas = None, None
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure

            _cjk_font()
            self.figure = Figure(figsize=(5, 3), tight_layout=True)
            self.canvas = FigureCanvasQTAgg(self.figure)
            lay.addWidget(self.canvas, 1)
        except Exception as exc:  # noqa: BLE001 — 没有 matplotlib 时只有列表
            App.Console.PrintLog(f"问渠动力学：曲线窗口不能画图：{exc}\n")
        self.cursors = []
        self.refresh(curves)
        self.list.itemChanged.connect(lambda *_: self._changed())
        self.resize(560, 420)

    def curves(self) -> list[str]:
        return [self.list.item(i).data(QtCore.Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == QtCore.Qt.Checked]

    def refresh(self, check=None):
        """结果换了：重列曲线（保留勾选），重画"""
        check = set(self.curves() if check is None else check)
        self.list.blockSignals(True)
        self.list.clear()
        for name in self.panel.all_curves():
            it = QtWidgets.QListWidgetItem(T(name))
            it.setData(QtCore.Qt.UserRole, name)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if name in check else QtCore.Qt.Unchecked)
            self.list.addItem(it)
        self.list.blockSignals(False)
        self.draw()

    def _changed(self):
        self.draw()
        self.panel._save_pages()

    def draw(self):
        if self.figure is None:
            return
        p = self.panel
        k = p.slider.value() if p.animator is not None else 0
        self.cursors = draw_curves(self.figure, p.times(), p.all_curves(), self.curves(), p.runs, p.compared_runs(), k)
        self.canvas.draw_idle()

    def move_cursor(self, t):
        for c in self.cursors:
            c.set_xdata([t, t])
        if self.cursors and self.canvas is not None:
            self.canvas.draw_idle()

    def closeEvent(self, ev):
        self.panel._window_closed(self)
        super().closeEvent(ev)


class MbdAssemblyPanel(QtWidgets.QDockWidget):
    done = QtCore.Signal(object)
    drafted = QtCore.Signal(object)                   # 一句话起草（问渠 CAD 0.7 第 5 项）的结果

    def __init__(self, parent=None, client_factory=None):
        super().__init__("装配体多体动力学", parent)
        self.setObjectName("FapMbdAssemblyPanel")
        self.client_factory = client_factory          # 返回 LLM 客户端；None 时只用规则草稿
        self.doc = None
        self.assembly = None
        self.objs, self.parts, self.found, self.draft = [], [], None, None
        self.model, self.data, self.animator = None, None, None
        self.model_file, self.model_dir = None, None         # 打开的模型文件（ADR-0102 第 5 步）
        self.pending_draft, self.draft_provenance = None, None   # 一句话起草：待确认的草稿、确认后的出处
        self.busy = False
        self.frictions = {}                               # 运动副摩擦（0.7.6）：运动副 id → joints[].friction
        self.gear_meshes = {}                             # 齿轮啮合刚度（第十四节 1）：传动 id → GearMeshDialog 的 mesh
        self.drive_v0 = {}                                # 加速度驱动的初速度（ADR-0186）：运动副 id → °/s 或 mm/s
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)

        # 1 装配体
        box1 = QtWidgets.QGroupBox("1 装配体")
        l1 = QtWidgets.QVBoxLayout(box1)
        row = FlowLayout()                                  # 0.7.5：按钮排都能折行，窄停靠栏里不截掉
        self.use_doc = QtWidgets.QPushButton("用当前文档的装配体")
        self.import_step = QtWidgets.QPushButton("导入 STEP 并起草运动副…")
        self.open_model = QtWidgets.QPushButton("打开模型文件…")
        self.open_model.setToolTip("mbd-model/1 的 JSON 模型文件：控制器、接触、大变形梁等窗口里没有入口的功能写在模型文件里，打开就能算、出报告")
        self.use_ai = QtWidgets.QCheckBox("用 AI 起草")
        row.addWidget(self.use_doc)
        row.addWidget(self.import_step)
        row.addWidget(self.open_model)
        row.addWidget(self.use_ai)
        self.mat_btn = QtWidgets.QPushButton("给零件选材料…")
        self.mat_btn.setToolTip("导入的零件没有材料时：逐个或一键选钢、铝、铜、塑料，或自填密度；质量、质心、惯量按实体精确积分（对标 Adams 导入 CAD）")
        self.mat_btn.setVisible(False)
        row.addWidget(self.mat_btn)
        l1.addLayout(row)
        row = FlowLayout()
        self.draft_btn = QtWidgets.QPushButton("用一句话起草…")
        self.draft_btn.setToolTip("写一句话（机构、尺寸、质量、转速、方向、算多久），AI 选机构模板、抽参数，程序逐项对原话核对后建模型；"
                                  "现有模板：双摆、铰链四杆、曲柄滑块")
        self.draft_ok = QtWidgets.QPushButton("确认草稿…")
        self.draft_ok.setEnabled(False)
        row.addWidget(self.draft_btn)
        row.addWidget(self.draft_ok)
        l1.addLayout(row)
        self.cands = QtWidgets.QTableWidget(0, 5)
        self.cands.setHorizontalHeaderLabels(["收", "名称", "类型", "零件", "几何证据"])
        self.cands.verticalHeader().setVisible(False)
        l1.addWidget(self.cands)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("机架"))
        self.ground = QtWidgets.QComboBox()
        row.addWidget(self.ground, 1)
        l1.addLayout(row)
        self.build_btn = QtWidgets.QPushButton("确认，建成装配体")
        self.build_btn.setEnabled(False)
        row = FlowLayout()                                  # 0.7.5：按钮另起一行，窄停靠栏里不撑宽
        row.addWidget(self.build_btn)
        l1.addLayout(row)
        lay.addWidget(box1)

        # 2 驱动与分析
        box2 = QtWidgets.QGroupBox("2 驱动与分析")
        l2 = QtWidgets.QVBoxLayout(box2)
        self.drives = QtWidgets.QTableWidget(0, 4)
        self.drives.setHorizontalHeaderLabels(["运动副", "驱动", "值", "摩擦 / 间隙"])
        self.drives.verticalHeader().setVisible(False)
        l2.addWidget(self.drives)
        row = QtWidgets.QHBoxLayout()
        self.drive_fn = QtWidgets.QPushButton("函数…")
        self.drive_fn.setToolTip("给选中行的运动副写位移、速度或加速度函数（函数编辑器：模板、检查、曲线预览；加速度函数还填初速度）")
        row.addWidget(self.drive_fn)
        self.drive_fric = QtWidgets.QPushButton("摩擦…")
        self.drive_fric.setToolTip("给选中行的运动副（转动副、移动副）加摩擦：静 / 动摩擦系数、销半径、预载；"
                                   "算完有摩擦力矩曲线，动画里在运动副上画橙色弧形箭头")
        row.addWidget(self.drive_fric)
        self.drive_clear = QtWidgets.QPushButton("间隙…")
        self.drive_clear.setToolTip("给选中行的转动副加径向间隙：销在孔里能晃，间隙用完才有接触力（刚度、力指数、阻尼）；"
                                    "与摩擦二选一（对标 Adams Joint Clearance）")
        row.addWidget(self.drive_clear)
        row.addStretch(1)
        l2.addLayout(row)
        # 传动（齿轮、皮带）：比值由装配体关节的半径算出，效率在这里填（0.7.1 细则 V-2，对标 Adams 耦合副）
        self.couplers_label = QtWidgets.QLabel("传动（效率不填就是无损；反驱 ≤ 0 是自锁）")
        self.couplers_label.setWordWrap(True)
        self.couplers = QtWidgets.QTableWidget(0, 7)
        self.couplers.setHorizontalHeaderLabels(["传动", "主动 → 从动", "传动比", "正驱效率", "反驱效率", "压力角 °", "啮合"])
        self.couplers.verticalHeader().setVisible(False)
        for x in (self.couplers_label, self.couplers):
            x.setVisible(False)
            l2.addWidget(x)
        # 力元与测量（0.7.2，对标 Adams：选点建弹簧、力、测量；对标表 1.10、1.11、1.17）
        hint = QtWidgets.QLabel("力元与测量（在三维视图里选顶点，再点按钮；每个运动副的角度、速度曲线自动有）")
        hint.setWordWrap(True)
        l2.addWidget(hint)
        self.elems = QtWidgets.QTableWidget(0, 3)
        self.elems.setHorizontalHeaderLabels(["名称", "类型", "说明"])
        self.elems.verticalHeader().setVisible(False)
        self.elems.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.elems.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.elems.setMaximumHeight(130)
        l2.addWidget(self.elems)
        row = QtWidgets.QHBoxLayout()
        self.add_spring = QtWidgets.QPushButton("加弹簧…")
        self.add_spring.setToolTip("先在三维视图里选两个顶点（按住 Ctrl 选第二个），两个点可以在同一个零件和机架上")
        self.add_force = QtWidgets.QPushButton("加力…")
        self.add_force.setToolTip("先选一个顶点（作用点）；再选一条直边就按它定方向")
        self.add_torque = QtWidgets.QPushButton("加力矩…")
        self.add_torque.setToolTip("先选零件上的一个顶点（定加在哪个零件上）；再选一条直边就按它定转轴方向（右手定则）")
        self.add_torsion = QtWidgets.QPushButton("加扭簧…")
        self.add_torsion.setToolTip("扭簧挂在一个转动副上（对标 Adams Torsion Spring）：填刚度、阻尼、自由角、预载；"
                                    "三维里画盘簧，动画时随转角绕紧、放松")
        self.add_bushing = QtWidgets.QPushButton("加衬套…")
        self.add_bushing.setToolTip("先选零件 j 上的一个顶点或标记点（衬套位置）；对话框里选连到哪个零件（缺省机架），"
                                    "填六个方向的刚度、阻尼、预载（对标 Adams Bushing）")
        self.add_field = QtWidgets.QPushButton("加场力…")
        self.add_field.setToolTip("同衬套先选零件 j 上的一个顶点或标记点；对话框里填 6×6 刚度、阻尼矩阵（方向之间可以耦合），"
                                  "预载、零力位置（对标 Adams Field，ADR-0221）")
        self.add_beam = QtWidgets.QPushButton("加梁…")
        self.add_beam.setToolTip("先选两个顶点（按住 Ctrl 选第二个，可以在两个零件上或一端在机架上）：两点之间的弹性梁；"
                                 "选材料和截面（矩形、圆、圆管），程序算面积和惯性矩（对标 Adams Beam）")
        self.add_ctrl = QtWidgets.QPushButton("加控制器…")
        self.add_ctrl.setToolTip("读测量量（运动副转角、转速、位移……）、驱动运动副上的执行器：PID、状态空间或 FMU 外部控制器"
                                 "（对标 Adams Controls）")
        self.add_motor = QtWidgets.QPushButton("加电机…")
        self.add_motor.setToolTip("转动副上装电机：直流电机、伺服电机（可从零件库选真实型号）或自填转矩—转速曲线，"
                                  "可加减速比和效率（对标 Adams Machinery 电机）")
        self.add_bearing = QtWidgets.QPushButton("加轴承…")
        self.add_bearing.setToolTip("滚动轴承：装在转动副上按反力算 ISO 281 寿命，或先选一个顶点做弹性支承（径向赫兹刚度、轴向刚度）；"
                                    "C、C0 可从零件库选真实轴承（对标 Adams Machinery 轴承）")
        self.add_belt = QtWidgets.QPushButton("加皮带…")
        self.add_belt.setToolTip("两个带轮（各装在一个转动副上）之间加皮带：紧边、松边只受拉，超过欧拉公式极限打滑；可选交叉带"
                                 "（对标 Adams Machinery 带传动）")
        self.add_chain = QtWidgets.QPushButton("加链…")
        self.add_chain.setToolTip("两个链轮（各装在一个转动副上）之间加滚子链：按多边形效应算链速波动，两段链只受拉"
                                  "（对标 Adams Machinery 链传动）")
        self.add_cable = QtWidgets.QPushButton("加绳索…")
        self.add_cable.setToolTip("按顺序选两个以上顶点：绳从第一个点经过中间各点（滑轮）到最后一个点，只受拉、可松弛"
                                  "（对标 Adams Machinery 绳索与滑轮）")
        self.add_meas = QtWidgets.QPushButton("加测量…")
        self.add_meas.setToolTip("先选两个顶点：测两点距离和距离变化率，可以在力的函数里当变量用")
        self.add_contact = QtWidgets.QPushButton("加接触…")
        self.add_contact.setToolTip("先在三维视图里点两个零件（零件上任意一处，按住 Ctrl 点第二个）：两个实体之间的接触（对标 Adams Impact）")
        self.add_joint = QtWidgets.QPushButton("加运动副…")
        self.add_joint.setToolTip("FreeCAD 关节里没有的运动副（对标 Adams）：万向、恒速、平面，点在面上、点在线上、轴平行、轴垂直、方向一致。"
                                  "先选零件 i 上的面 / 圆边 / 直边（定中心和轴），再按住 Ctrl 选零件 j 上的")
        self.add_marker = QtWidgets.QPushButton("加标记点…")
        self.add_marker.setToolTip("零件上的点和坐标系（对标 Adams Marker），跟着零件动；弹簧、力、测量、轨迹线可以挂在上面。"
                                   "先选一个顶点、面或圆边（不选就自己填坐标）")
        self.part_props = QtWidgets.QPushButton("零件属性…")
        self.part_props.setToolTip("先在三维视图里点一个零件：看、改它的质量、质心、惯量（对标 Adams 零件属性），三维里画出质心和惯性主轴")
        self.del_elem = QtWidgets.QPushButton("删除")
        self.import_curve_btn = QtWidgets.QPushButton("导入曲线…")
        self.import_curve_btn.setToolTip("读两列数表（CSV，第一列 x、第二列 y，可带表头）存进文档（对标 Adams 样条 / 数据表）；"
                                         "驱动、力的函数里写 SPLINE(名, time) 或 SPLINE(名, 测量量)。同名再导入就替换")
        row = FlowLayout()                                  # 七个按钮放不下就折行（0.7.4 分两排，0.7.5 改成自动折行）
        for x in (self.add_spring, self.add_force, self.add_torque, self.add_torsion, self.add_bushing, self.add_field, self.add_beam, self.add_ctrl, self.add_motor, self.add_bearing, self.add_belt, self.add_chain, self.add_cable, self.add_meas, self.add_contact, self.add_joint, self.add_marker,
                  self.part_props, self.import_curve_btn, self.del_elem):
            row.addWidget(x)
        l2.addLayout(row)
        self.curve_label = QtWidgets.QLabel("")
        self.curve_label.setWordWrap(True)
        l2.addWidget(self.curve_label)
        form = QtWidgets.QFormLayout()
        self.gravity = QtWidgets.QComboBox()
        for k, label in ST.GRAVITY_DIRS:
            self.gravity.addItem(label, k)
        self.g = QtWidgets.QLineEdit("9.80665")
        grow = QtWidgets.QHBoxLayout()
        grow.addWidget(self.gravity, 1)
        grow.addWidget(QtWidgets.QLabel("m/s²"))
        grow.addWidget(self.g)
        gw = QtWidgets.QWidget()
        gw.setLayout(grow)
        self.kind = QtWidgets.QComboBox()
        for k, label in ST.ANALYSES:
            self.kind.addItem(label, k)
        self.end = QtWidgets.QLineEdit("1")
        self.steps = QtWidgets.QLineEdit("100")
        form.addRow("重力", gw)
        form.addRow("分析", self.kind)
        form.addRow("时长 s", self.end)
        form.addRow("输出点数", self.steps)
        l2.addLayout(form)
        # 多段仿真脚本（0.7.6 第十二节③，ADR-0220，对标 Adams 2.4）：分析选“多段仿真脚本”时显示步骤表
        self.stage_box = QtWidgets.QGroupBox("计算步骤（依次算，每步接着上一步的状态）")
        sl = QtWidgets.QVBoxLayout(self.stage_box)
        self.stages = QtWidgets.QTableWidget(0, 6)
        self.stages.setHorizontalHeaderLabels([T("做什么"), T("算到 s"), T("输出点数"), T("这一步前改的参数"), T("新值"),
                                               T("这一步起停用的驱动")])
        self.stages.setMinimumHeight(120)
        sl.addWidget(self.stages)
        srow = QtWidgets.QHBoxLayout()
        self.add_stage_btn = QtWidgets.QPushButton("加一步")
        self.del_stage_btn = QtWidgets.QPushButton("删一步")
        srow.addWidget(self.add_stage_btn)
        srow.addWidget(self.del_stage_btn)
        sl.addLayout(srow)
        self.stage_box.setVisible(False)
        l2.addWidget(self.stage_box)
        self.kind.currentIndexChanged.connect(lambda *_: self.stage_box.setVisible(self.kind.currentData() == "stages"))
        self.add_stage_btn.clicked.connect(lambda *_: self.add_stage())
        self.del_stage_btn.clicked.connect(lambda *_: self.stages.removeRow(
            self.stages.currentRow() if self.stages.currentRow() >= 0 else self.stages.rowCount() - 1))
        # 求解器设置（问渠 CAD 0.7.3 第 2.3 行，对标 Adams 的 Solver Settings：积分器、误差、最大步长；存进文档）
        solver = QtWidgets.QGroupBox("求解器设置")
        sf = QtWidgets.QFormLayout(solver)
        self.integ = QtWidgets.QComboBox()
        for k, label in INTEGRATORS:
            self.integ.addItem(label, k)
        self.integ.setToolTip("自动：按模型挑，算的过程中发现系统刚（衰减很快）会自动换成隐式 Radau。"
                              "一般机构、冲击接触用 DOP853；刚的系统（陡电机特性、大阻尼、硬弹簧）用 Radau 或 BDF；"
                              "柔性体、梁用 HHT（ADR-0098）")
        self.rtol = QtWidgets.QLineEdit()
        self.rtol.setPlaceholderText("缺省（1e-8；HHT 1e-6）")
        self.rtol.setToolTip("相对误差：每一步的误差估计不超过 rtol × |量| + atol。越小越准、越慢；基准题 Andrews 机构 1e-8 时角度差 4.5e-7 rad，1e-10 时 1.7e-9 rad")
        self.atol = QtWidgets.QLineEdit()
        self.atol.setPlaceholderText("缺省（1e-10；HHT 1e-9）")
        self.atol.setToolTip("绝对误差：量接近 0 时起作用（单位是 m、rad、m/s……）")
        self.max_step = QtWidgets.QLineEdit()
        self.max_step.setPlaceholderText("不限")
        self.max_step.setToolTip("最大步长 s（同 Adams HMAX）：短时冲击、接触只在很短距离里出现时，限一下免得一步跨过去（ADR-0171）")
        self.alpha = QtWidgets.QLineEdit()
        self.alpha.setPlaceholderText("缺省 −0.1")
        self.alpha.setToolTip("HHT 的 α（−1/3 ~ 0）：0 不耗散（梯形法，能量守恒），越负越耗掉高频振动；"
                              "对应 Adams HHT 的 ALPHA（ADR-0098）。只在积分器选 HHT 时用")
        self.integ.currentIndexChanged.connect(lambda _i: self.alpha.setEnabled(self.integ.currentData() == "HHT"))
        self.alpha.setEnabled(False)
        sf.addRow("积分器", self.integ)
        sf.addRow("HHT 的 α", self.alpha)
        sf.addRow("相对误差", self.rtol)
        sf.addRow("绝对误差", self.atol)
        sf.addRow("最大步长 s", self.max_step)
        l2.addWidget(solver)
        self.flexparts = QtWidgets.QTableWidget(0, 3)
        self.flexparts.setHorizontalHeaderLabels(["零件", "按柔性体算（选材料）", "阻尼比"])
        self.flexparts.verticalHeader().setVisible(False)
        self.flexparts.setToolTip("选材料：零件用 gmsh + CalculiX 缩减成实体柔性体（小变形，要几十秒），能看应力云图；"
                                  "选“大变形梁：材料”：细长等截面直杆按大变形梁算（大挠度、屈曲、旋转刚化，ADR-0101）。"
                                  "阻尼比：实体柔性体各阶模态的阻尼比（0 ≤ ζ < 1），按实测或手册填；空着按 0——"
                                  "起动、变速激起的弹性振动不衰减，算完会提示（ADR-0250）。大变形梁不用这一栏")
        l2.addWidget(self.flexparts)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("变形放大倍数"))
        self.flex_scale = QtWidgets.QLineEdit("1")
        row.addWidget(self.flex_scale)
        l2.addLayout(row)
        self.run_btn = QtWidgets.QPushButton("计算")
        self.run_btn.setEnabled(False)
        self.check_btn = QtWidgets.QPushButton("检查模型")
        self.check_btn.setToolTip("计算前检查（对标 Adams Model Verify）：自由度、冗余约束、没连到机架的零件、"
                                  "质量和惯量；点列表里的一条，模型树里选中涉及的零件或运动副")
        self.check_btn.setEnabled(False)
        row = FlowLayout()                                  # 计算中：三维里边算边动（对标 Adams 2.2）
        self.pause_btn = QtWidgets.QPushButton("暂停")
        self.pause_btn.setToolTip("计算中暂停 / 继续：机构停在当前时刻，可以转动视图看")
        self.stop_btn = QtWidgets.QPushButton("停止")
        self.stop_btn.setToolTip("停在下一个输出点，已算的部分照常出结果，标“没算完”")
        self.live_label = QtWidgets.QLabel("")
        self.study_btn = QtWidgets.QPushButton("参数研究…")
        self.study_btn.setToolTip("对标 Adams Insight：设计变量扫描、试验设计（拉丁超立方）、优化（SLSQP / Nelder–Mead）；"
                                  "每次评估都是一次真实计算")
        self.study_btn.setEnabled(False)
        for x in (self.check_btn, self.run_btn, self.study_btn, self.pause_btn, self.stop_btn):
            row.addWidget(x)
        l2.addLayout(row)
        self.live_label.setWordWrap(True)
        l2.addWidget(self.live_label)
        self.pause_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        lay.addWidget(box2)

        # 3 结果
        box3 = QtWidgets.QGroupBox("3 结果")
        l3 = QtWidgets.QVBoxLayout(box3)
        self.verdict = _TrLabel("")
        self.verdict.setWordWrap(True)
        l3.addWidget(self.verdict)
        prow = FlowLayout()                                # 1.1 的界面主题按钮更宽，英文窄面板里一行放不下就折行。曲线多页、多窗口（0.7.6 第十一节④，对标 Adams 3.7）
        self.page_bar = QtWidgets.QTabBar()
        self.page_bar.setExpanding(False)
        self.pages, self.page, self.windows = [{"name": T("页 1"), "curves": []}], 0, []
        self.page_bar.addTab(self.pages[0]["name"])
        self.new_page_btn = QtWidgets.QPushButton("新页")
        self.new_page_btn.setToolTip(T("加一页曲线：各页各选要看的曲线，随文档保存"))
        self.new_win_btn = QtWidgets.QPushButton("新窗口")
        self.new_win_btn.setToolTip(T("再开一个曲线窗口，自己选曲线，竖线跟动画走；开着的窗口随文档保存"))
        prow.addWidget(self.page_bar)
        prow.addWidget(self.new_page_btn)
        prow.addWidget(self.new_win_btn)
        l3.addLayout(prow)
        self.curve = QtWidgets.QComboBox()
        l3.addWidget(self.curve)
        self.curve_more = QtWidgets.QListWidget()           # 再叠加几条（勾选），同单位画在一张图，不同单位上下分开（对标 Adams 后处理 3.7）
        self.curve_more.setMaximumHeight(90)
        self.curve_more.setToolTip("勾选要同时看的曲线；同单位的画在一张图里，不同单位上下分开；竖线是动画当前时刻。"
                                   "右键一条曲线：微分、积分、低通滤波、FFT 频谱")
        self.curve_more.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.derived = {}                                   # 曲线运算出来的新曲线：名字 → (单位, 数值)（对标 Adams 3.10）
        l3.addWidget(self.curve_more)
        self.runs_list = QtWidgets.QListWidget()            # 历次结果（对标 Adams 3.9）：勾选的叠画在同一张图上比
        self.runs_list.setMaximumHeight(70)
        self.runs_list.setToolTip(T("历次计算结果：勾选的和本次叠在同一张图上比（虚线）；右键改名、删除。随文档保存，最多留 {} 次").format(MR.KEEP))
        self.runs_list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.runs = []
        l3.addWidget(self.runs_list)
        self.plot = self._make_plot()
        if self.plot is not None:
            self.plot.setMinimumHeight(220)
            l3.addWidget(self.plot, 1)
        self.modes = QtWidgets.QTableWidget(0, 3)
        self.modes.setHorizontalHeaderLabels(["阶", "固有频率 Hz", "阻尼比"])
        self.modes.verticalHeader().setVisible(False)
        self.modes.setVisible(False)
        self.modes.setToolTip(T("点一阶，三维视图里按这一阶的振型来回摆（对标 Adams 振型动画）"))
        self.modes.cellClicked.connect(lambda r, _c: self.play_mode(r))
        l3.addWidget(self.modes)
        mrow = QtWidgets.QHBoxLayout()
        self.mode_amp = QtWidgets.QLineEdit("5")
        self.mode_amp.setToolTip(T("振型动画的幅值：振型最大分量摆到这么多 mm（平移）或 °（转动）"))
        self.mode_stop = QtWidgets.QPushButton("停止振型动画")
        self.mode_stop.clicked.connect(self.stop_mode)
        mrow.addWidget(QtWidgets.QLabel("振型幅值"))
        mrow.addWidget(self.mode_amp)
        mrow.addWidget(self.mode_stop)
        self.mode_box = QtWidgets.QWidget()
        self.mode_box.setLayout(mrow)
        self.mode_box.setVisible(False)
        l3.addWidget(self.mode_box)
        self.mode_timer = QtCore.QTimer(self)
        self.mode_timer.timeout.connect(self._mode_tick)
        self.mode_index, self.mode_phase = None, 0.0
        row = QtWidgets.QHBoxLayout()
        self.first = QtWidgets.QPushButton("|◀")
        self.back = QtWidgets.QPushButton("◀")
        self.play = QtWidgets.QPushButton("播放")
        self.fwd = QtWidgets.QPushButton("▶")
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.time = QtWidgets.QLabel("t = —")
        self.reset = QtWidgets.QPushButton("复位")
        self.first.setToolTip("回到开头")
        self.back.setToolTip("后退一帧")
        self.fwd.setToolTip("前进一帧")
        row.addWidget(self.slider, 1)                       # 0.7.5：滑块和时间单独一行，按钮另起一排（能折行）
        row.addWidget(self.time)
        l3.addLayout(row)
        row = FlowLayout()
        for x in (self.first, self.back, self.play, self.fwd, self.reset):
            row.addWidget(x)
        l3.addLayout(row)
        row = FlowLayout()                                  # 对标 Adams 动画：循环、调速、相机跟随、力矢量
        self.loop = QtWidgets.QCheckBox("循环")
        self.loop.setChecked(True)
        self.speed = QtWidgets.QComboBox()
        for v in (0.01, 0.1, 0.25, 0.5, 1.0, 2.0):
            self.speed.addItem(f"{v:g}×", v)
        self.speed.setToolTip("播放速度：1× 是真实时间；机构转得快时选慢放")
        self.fit = QtWidgets.QPushButton("对准机构")
        self.follow = QtWidgets.QComboBox()
        self.follow.setToolTip("相机跟着这个零件走")
        self.arrows = QtWidgets.QCheckBox("反力箭头")
        self.arrows.setToolTip("每个运动副作用在零件上的约束反力（红色箭头）和反力矩（紫色双头箭头，右手定则），长短按全程最大值定比例")
        for x in (self.loop, QtWidgets.QLabel("播放速度"), self.speed, self.fit, QtWidgets.QLabel("跟随"), self.follow, self.arrows):
            row.addWidget(x)
        l3.addLayout(row)
        row = FlowLayout()                                  # 对标 Adams 3.4 轨迹线、3.5 频闪图（0.7.4）
        self.trace_btn = QtWidgets.QPushButton("加轨迹线")
        self.trace_btn.setToolTip("先在三维视图里选零件上的一个顶点或标记点：画出它走过的路径，边算边长；随文档保存")
        self.trace_clear = QtWidgets.QPushButton("清除轨迹线")
        self.strobe = QtWidgets.QCheckBox("频闪图")
        self.strobe.setToolTip("运动零件在几个时刻的样子叠在三维里，越早越淡；当前帧照常动")
        self.strobe_n = QtWidgets.QSpinBox()
        self.strobe_n.setRange(2, 60)
        self.strobe_n.setValue(8)
        self.strobe_n.setSuffix(T(" 帧"))
        for x in (self.trace_btn, self.trace_clear, self.strobe, self.strobe_n):
            row.addWidget(x)
        l3.addLayout(row)
        row = FlowLayout()
        self.report_btn = QtWidgets.QPushButton("写计算报告…")
        self.report_btn.setEnabled(False)
        self.csv_btn = QtWidgets.QPushButton("导出曲线 CSV…")    # 对标 Adams 3.11：勾选的曲线（没勾就全部），Excel 直接打开
        self.csv_btn.setEnabled(False)
        self.video_btn = QtWidgets.QPushButton("导出动画…")       # 对标 Adams 3.11：MP4（或 PNG 图片序列）
        self.video_btn.setEnabled(False)
        row.addWidget(self.report_btn)
        row.addWidget(self.csv_btn)
        row.addWidget(self.video_btn)
        l3.addLayout(row)
        lay.addWidget(box3)
        self.status = _TrLabel("先选装配体：用当前文档的，或导入 STEP。")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        # 内容多（核查结论、曲线、模态表）时整页滚动，不把上面的设置行挤扁（2026-11-29 本机验证发现分析、积分器、时长几行叠在一起）
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(w)
        self.setWidget(scroll)
        self._set_anim(False)
        _localize(self)
        _narrow(w)

        self.force_show, self.cam_follow, self.cursors = None, None, []
        self.trace_show, self.strobe_show = None, None
        self.elements, self.elem_show, self.study, self._hidden = [], None, None, []
        _CURRENT.append(self)
        self._observer = None
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._tick)
        self.use_doc.clicked.connect(lambda *_: self.load_document())
        self.mat_btn.clicked.connect(lambda *_: self.pick_materials())
        self.import_step.clicked.connect(lambda *_: self._pick_step())
        self.open_model.clicked.connect(lambda *_: self._pick_model())
        self.draft_btn.clicked.connect(lambda *_: self._ask_draft())
        self.draft_ok.clicked.connect(lambda *_: self._ask_confirm_draft())
        self.drafted.connect(self._drafted, QtCore.Qt.QueuedConnection)
        self.build_btn.clicked.connect(lambda *_: self.confirm())
        self.drive_fn.clicked.connect(lambda *_: self._drive_function())
        self.drive_fric.clicked.connect(lambda *_: self._drive_friction())
        self.drive_clear.clicked.connect(lambda *_: self._drive_clearance())
        self.drives.cellDoubleClicked.connect(lambda r, c: self._drive_cell3(r) if c == 3 else None)
        self.add_spring.clicked.connect(lambda *_: self._add_spring())
        self.add_force.clicked.connect(lambda *_: self._add_force())
        self.add_torque.clicked.connect(lambda *_: self._add_force("torque"))
        self.add_torsion.clicked.connect(lambda *_: self._add_torsion())
        self.add_bushing.clicked.connect(lambda *_: self._add_bushing())
        self.add_field.clicked.connect(lambda *_: self._add_field())
        self.add_beam.clicked.connect(lambda *_: self._add_beam())
        self.add_ctrl.clicked.connect(lambda *_: self._add_controller())
        self.add_motor.clicked.connect(lambda *_: self._add_motor())
        self.add_bearing.clicked.connect(lambda *_: self._add_bearing())
        self.add_belt.clicked.connect(lambda *_: self._add_belt())
        self.add_chain.clicked.connect(lambda *_: self._add_chain())
        self.add_cable.clicked.connect(lambda *_: self._add_cable())
        self.add_meas.clicked.connect(lambda *_: self._add_measure())
        self.add_contact.clicked.connect(lambda *_: self._add_contact())
        self.add_marker.clicked.connect(lambda *_: self._add_marker())
        self.add_joint.clicked.connect(lambda *_: self._add_joint())
        self.part_props.clicked.connect(lambda *_: self._part_props())
        self.del_elem.clicked.connect(lambda *_: self._delete_element())
        self.import_curve_btn.clicked.connect(lambda *_: self.import_curve())
        self.run_btn.clicked.connect(lambda *_: self.compute())
        self.check_btn.clicked.connect(lambda *_: self.check_model())
        self.study_btn.clicked.connect(lambda *_: self.open_param_study())
        self.pause_btn.clicked.connect(lambda *_: self.toggle_pause())
        self.stop_btn.clicked.connect(lambda *_: self.request_stop())
        self.live_timer = QtCore.QTimer(self)
        self.live_timer.setInterval(40)
        self.live_timer.timeout.connect(self._live_tick)
        self._live_latest, self._live_mover, self._paused, self._stop = None, None, False, False
        self.curve.currentIndexChanged.connect(lambda *_: self._selection_changed())
        self.curve_more.itemChanged.connect(lambda *_: self._selection_changed())
        self.page_bar.currentChanged.connect(lambda i: self.switch_page(i))
        self.new_page_btn.clicked.connect(lambda *_: self.new_page())
        self.new_win_btn.clicked.connect(lambda *_: self.new_window())
        self.slider.valueChanged.connect(lambda v: self.show_frame(v))
        self.play.clicked.connect(lambda *_: self.toggle_play())
        self.first.clicked.connect(lambda *_: self.slider.setValue(0))
        self.back.clicked.connect(lambda *_: self.slider.setValue(max(0, self.slider.value() - 1)))
        self.fwd.clicked.connect(lambda *_: self.slider.setValue(min(self.slider.maximum(), self.slider.value() + 1)))
        self.speed.setCurrentIndex(self.speed.findData(1.0))
        self.fit.clicked.connect(lambda *_: self._fit())
        self.follow.currentIndexChanged.connect(lambda *_: self._set_follow())
        self.arrows.toggled.connect(lambda on: self.show_arrows(on))
        self.trace_btn.clicked.connect(lambda *_: self._add_trace())
        self.trace_clear.clicked.connect(lambda *_: self.clear_traces())
        self.strobe.toggled.connect(lambda on: self.show_strobe(on))
        self.strobe_n.valueChanged.connect(lambda *_: self.strobe.isChecked() and self.show_strobe(True))
        self.reset.clicked.connect(lambda *_: self.restore())
        self.report_btn.clicked.connect(lambda *_: self._pick_report_dir())
        self.csv_btn.clicked.connect(lambda *_: self._pick_csv())
        self.video_btn.clicked.connect(lambda *_: self._pick_video())
        self.curve_more.customContextMenuRequested.connect(self._curve_menu)
        self.runs_list.itemChanged.connect(lambda *_: self._draw())
        self.runs_list.customContextMenuRequested.connect(self._runs_menu)
        self.done.connect(self._done, QtCore.Qt.QueuedConnection)

    def _make_plot(self):
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure
        except Exception:  # noqa: BLE001 — 没有 matplotlib 时不画图
            return None
        _cjk_font()
        self.figure = Figure(figsize=(4, 2.4), tight_layout=True)
        return _PassWheelCanvas(FigureCanvasQTAgg)(self.figure)

    def _set_anim(self, on):
        for x in (self.first, self.back, self.play, self.fwd, self.slider, self.reset, self.loop, self.speed, self.fit,
                  self.follow, self.arrows, self.strobe, self.strobe_n, self.video_btn):
            x.setEnabled(on)

    # ------------------------------------------------------------ 1 装配体

    def load_document(self, doc=None) -> bool:
        from freecad_addon.fc import mbd_assembly as MA

        doc = doc or App.ActiveDocument
        asm = MA.find_assembly(doc) if doc else None
        if asm is None:
            self.status.setText("当前文档里没有 Assembly 工作台的装配体；可以导入 STEP 让程序起草运动副。")
            return False
        from freecad_addon.fc import mbd_doc as MD

        if asm is not self.assembly:
            self.frictions, self.drive_v0 = {}, {}        # 换了装配体：上一个的运动副摩擦、初速度不带过来
        self.doc, self.assembly, self.model_file = doc, asm, None
        self.study = MD.find_study(asm)                   # 力元、测量、设置存在文档里（0.7.2，对标 Adams 模型树）
        self.cands.setRowCount(0)                         # 上一次导入 STEP 的候选表、机架不再适用
        self.ground.clear()
        self.build_btn.setEnabled(False)
        self._watch(doc)
        ok = self.refresh_model()
        self.sync_tree()
        if ok and self.study is not None:
            self._load_settings()
        self.runs = MD.load_runs(self.study) if self.study is not None else []
        self._fill_runs()
        if self.data is None and self.runs:               # 刚打开的文档：先能看上次存下的曲线（动画要重算）
            self.derived = {}
            self._fill_curves()
            self.csv_btn.setEnabled(True)
        self._restore_pages()
        if self.data is None and self.runs:
            self._draw()
        self._fill_elements()
        self._fill_curve_label()
        return ok

    # ------------------------------------------------ 导入的曲线（对标 Adams 1.16）
    def _fill_curve_label(self):
        from freecad_addon.fc import mbd_doc as MD
        from freecad_addon.gui import mbd_elements as ME

        cs = MD.curves(self.study)
        ME.set_curves(cs)
        self.curve_label.setText(T("导入的曲线：") + "；".join(
            T("{}（{} 个点，x {:g} … {:g}，{}）").format(c["id"], len(c["x"]), c["x"][0], c["x"][-1], c.get("method", "cubic"))
            for c in cs) if cs else "")

    def import_curve(self, path=None, cid=None, method=None) -> bool:
        """读两列数表存进文档（ADR 不需要：mbd-model/1 早有 splines）；不给参数时弹文件框、问名字和插值方法"""
        import re
        from pathlib import Path

        from freecad_addon.fc import mbd_doc as MD

        if self.assembly is None:
            self.status.setText(T("先点“用当前文档的装配体”"))
            return False
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("导入曲线"), "", T("数表 (*.csv *.txt *.tsv)"))
            if not path:
                return False
        try:
            x, y, head = MD.read_curve_csv(path)
        except (OSError, MD.CurveError) as exc:
            self.status.setText(str(exc))
            return False
        if cid is None:
            guess = re.sub(r"[^A-Za-z0-9_]", "_", Path(path).stem)
            guess = guess if re.match(r"[A-Za-z]", guess) else "curve_" + guess
            cid, ok = QtWidgets.QInputDialog.getText(self, T("导入曲线"), T("曲线名（函数里写 SPLINE(名, x)）"), text=guess[:64])
            if not ok:
                return False
            labels = [T("三次样条（光滑，缺省）"), T("Akima（不过冲）"), T("折线（线性插值）")]
            pick, ok = QtWidgets.QInputDialog.getItem(self, T("导入曲线"), T("点与点之间怎么连"), labels, 0, False)
            if not ok:
                return False
            method = MD.CURVE_METHODS[labels.index(pick)]
        from analysis.mbd.dae.expr import ExprError, Spline

        try:
            Spline(x, y, method or "cubic")
        except (ExprError, ValueError) as exc:
            self.status.setText(T("曲线建不起来：") + str(exc))
            return False
        self.study = MD.get_study(self.assembly)
        src = Path(path).name + (f"（{' / '.join(head)}）" if head else "")
        try:
            c = MD.set_curve(self.study, cid.strip(), x, y, method or "cubic", src)
        except MD.CurveError as exc:
            self.status.setText(str(exc))
            return False
        self._fill_curve_label()
        self.status.setText(T("导入曲线 {}：{} 个点，x 从 {:g} 到 {:g}").format(c["id"], len(x), x[0], x[-1]))
        return True

    def _add_curves(self, model):
        from freecad_addon.fc import mbd_doc as MD

        cs = MD.curves(self.study)
        if cs:
            model["splines"] = cs

    def _watch(self, doc):
        """模型树里删、改、停用了力元：面板表格跟着变"""
        if self._observer is None:
            panel = self

            class Obs:
                def _poke(self, obj):
                    from freecad_addon.fc import mbd_doc as MD
                    from freecad_addon.fc import mbd_markers as MM

                    if MD.is_element(obj) or MD.is_study(obj) or MM.is_marker(obj):
                        QtCore.QTimer.singleShot(0, panel._fill_elements)

                def slotDeletedObject(self, obj):
                    self._poke(obj)

                def slotChangedObject(self, obj, prop):
                    if prop in ("Activated", "Suppressed") and getattr(obj, "Document", None) is panel.doc:     # 关节在树里停用 / 启用（0.7.6 第十一节⑥）
                        QtCore.QTimer.singleShot(0, panel._joint_toggled)
                    if prop in ("Label", "Active", "Stiffness", "Damping", "FreeLength", "Preload", "Magnitude",
                                "Direction", "Group", "ElementId", "Friction", "Exponent", "Penetration", "Local", "Part"):
                        self._poke(obj)

            self._observer = Obs()
            App.addDocumentObserver(self._observer)

    def _load_settings(self):
        """文档里存的分析设置、重力、驱动、传动效率 → 面板"""
        from freecad_addon.fc import mbd_doc as MD

        st = MD.settings(self.study)
        for w, v in ((self.kind, st["analysis_type"]), (self.integ, st["integrator"]), (self.gravity, st["gravity_dir"])):
            i = w.findData(v)
            if i >= 0:
                w.setCurrentIndex(i)
        self.end.setText(f"{st['end_time_s']:g}")
        self.steps.setText(str(st["output_steps"]))
        for w, k in ((self.rtol, "rtol"), (self.atol, "atol"), (self.max_step, "max_step_s")):
            w.setText(f"{st[k]:g}" if st.get(k) else "")
        self.alpha.setText(f"{st['hht_alpha']:g}" if st.get("hht_alpha") is not None else "")
        self.g.setText(f"{st['gravity_m_s2']:g}")
        for d in st["drives"]:
            v = d["value"]
            self.set_drive(d["joint"], d["kind"], f"{v:g}" if isinstance(v, float) else v, d.get("v0"))
        if st.get("stages"):
            self._load_stages(st["stages"])
        self.gear_meshes = {}
        for cid, c in st["couplers"].items():
            if "efficiency" in c:
                self.set_efficiency(cid, c["efficiency"], c.get("efficiency_back"))
            if "pressure_angle_deg" in c:
                self.set_pressure_angle(cid, c["pressure_angle_deg"])
            if c.get("mesh"):
                self.set_gear_mesh(cid, c["mesh"])
        self.frictions = {}
        for jid, fr in st.get("frictions", {}).items():
            self.set_friction(jid, fr)

    def _save_settings(self, drives, an):
        from freecad_addon.fc import mbd_doc as MD

        self.study = MD.get_study(self.assembly)
        cps = {cid: dict(v) for cid, v in self.coupler_settings().items()}
        for cid, a in self.pressure_angles().items():              # 压力角只存在文档里（后处理用），不进模型文件
            cps.setdefault(cid, {})["pressure_angle_deg"] = a
        for cid, mesh in self.gear_meshes.items():                  # 啮合刚度（第十四节 1）
            cps.setdefault(cid, {})["mesh"] = dict(mesh)
        MD.save_settings(self.study, drives, an, self.gravity.currentData(), float(self.g.text()), cps, self.frictions)

    def _pick_model(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("打开模型文件"), "", T("模型文件 (*.json)"))
        if path:
            self.load_model_file(path)

    def load_model_file(self, path) -> bool:
        """打开 mbd-model/1 模型文件（ADR-0102 第 5 步）：模型里的构件、运动副、力、控制器原样用；窗口里的分析类型、时长、输出点数、
        积分器照模型文件填好，可以改。模型文件里相对路径（FMU 等）按文件所在目录找。没有 FreeCAD 零件，所以没有动画"""
        import json
        from pathlib import Path

        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.status.setText(f"打不开模型文件：{exc}")
            return False
        model = doc.get("instance", doc) if isinstance(doc, dict) else None
        if not isinstance(model, dict) or model.get("format") != "mbd-model/1":
            self.status.setText("这不是多体动力学模型文件（format 要是 mbd-model/1）")
            return False
        self.draft_provenance = None
        return self._use_model(model, Path(path).parent)

    def _use_model(self, model, base_dir) -> bool:
        """模型文件或确认过的草稿 → 窗口（分析设置照模型填好）"""
        self.restore()
        self.doc, self.assembly, self.animator, self.data = None, None, None, None
        self.runs, self.study = [], None                    # 模型文件：历次结果只留在本窗口（没有文档可存）
        self._fill_runs()
        self.model_file, self.model_dir = model, base_dir
        self.model = model
        an = model.get("analysis") or {}
        self.kind.setCurrentIndex(max(self.kind.findData(an.get("type", "dynamic")), 0))
        self.end.setText(f"{an.get('end_time_s', 1.0):g}")
        self.steps.setText(str(an.get("output_steps", 100)))
        self.integ.setCurrentIndex(max(self.integ.findData(an.get("integrator", "auto")), 0))
        for w, k in ((self.rtol, "rtol"), (self.atol, "atol"), (self.max_step, "max_step_s")):
            w.setText(f"{an[k]:g}" if an.get(k) else "")
        self.alpha.setText(f"{an['hht_alpha']:g}" if an.get("hht_alpha") is not None else "")
        self.cands.setRowCount(0)
        self.drives.setRowCount(0)
        self.flexparts.setRowCount(0)
        self.build_btn.setEnabled(False)
        self._enable_run(True)
        self.report_btn.setEnabled(False)
        self._set_anim(False)
        self.status.setText(f"已打开模型文件 {model.get('name', '')}：{len(model.get('bodies', []))} 个构件、"
                            f"{len(model.get('joints', []))} 个运动副。分析设置可以改，点“计算”。")
        return True

    # ---------------------------------------------------------------- 一句话起草（问渠 CAD 0.7 第 5 项，线索第 77 条）
    NO_KEY = "没有可用的 AI 密钥：问渠 CAD 在“AI Parts → 首次设置”里填，单独安装的问渠多体动力学在“设置 AI 密钥…”里填"

    def _ai_client(self, what: str):
        """取 AI 客户端；没有密钥等取不到时在状态区说明并返回 None（原来异常直接抛出，界面没反应——0.7 帮助录屏发现）"""
        if not self.client_factory:
            self.status.setText(f"{what}要用 AI：{self.NO_KEY}")
            return None
        try:
            client = self.client_factory()
        except Exception:  # noqa: BLE001 — 没有密钥（GatewayError）等都交给界面说明
            client = None
        if client is None:
            self.status.setText(f"{what}要用 AI：{self.NO_KEY}")
        return client

    def _ask_draft(self):
        text, ok = QtWidgets.QInputDialog.getMultiLineText(
            self, T("用一句话起草"), T("机构、尺寸、质量或密度、转速和转向、重力方向、算多久（原话没说的会追问，不猜）："))
        if ok and text.strip():
            self.start_draft(text)

    def start_draft(self, statement: str) -> bool:
        """后台起草；结果经 drafted 信号回到界面线程"""
        from assist import mbd_edition

        if self.busy:
            return False
        if not statement.strip():
            self.status.setText("先写一句话：机构、尺寸、质量、转速、方向、算多久")
            return False
        try:
            mbd_edition.gate(feature="AI 一句话起草")
        except mbd_edition.NeedsPro as exc:
            self.status.setText(str(exc))
            return False
        client = self._ai_client("一句话起草")
        if client is None:
            return False
        self.busy = True
        self.draft_btn.setEnabled(False)
        self.draft_ok.setEnabled(False)
        self.status.setText("AI 正在起草，程序随后逐项对原话核对 …")

        def work():
            from assist import mbd_draft as MD

            try:
                out = MD.draft(statement, client, model=getattr(client, "model", None) or MD.DEFAULT_MODEL)
            except Exception as exc:  # noqa: BLE001 — 交给界面显示
                out = {"error": str(exc)}
            self.drafted.emit(out)

        threading.Thread(target=work, name="fap-mbd-draft", daemon=True).start()
        return True

    def _drafted(self, d):
        from assist import mbd_draft as MD

        self.busy = False
        self.draft_btn.setEnabled(True)
        if d.get("error"):
            self.status.setText(f"起草没成功：{d['error']}")
            return
        self.pending_draft = d
        ok = d.get("model") is not None and all(r["code"] == "C6" for r in d.get("rejected", []))
        self.draft_ok.setEnabled(ok)
        tail = ("核对通过的参数已建成模型，看过依据、推导和追问后点“确认草稿…”。" if ok
                else "有参数没通过原话核对，改一下原话再起草。")
        self.status.setText(MD.summary(d) + "\n" + tail)

    def _ask_confirm_draft(self):
        d = self.pending_draft
        if not d:
            return
        handled = True
        if d.get("questions"):
            handled = QtWidgets.QMessageBox.question(
                self, T("确认草稿"), T("还有追问：") + "\n" + "\n".join(d["questions"]) + "\n" + T("都处理过了（判断不影响模型）？")
            ) == QtWidgets.QMessageBox.Yes
            if not handled:
                return
        by, ok = QtWidgets.QInputDialog.getText(self, T("确认草稿"), T("确认人："))
        if ok:
            self.confirm_draft(by, questions_handled=handled)

    def confirm_draft(self, by: str, *, questions_handled: bool = False) -> bool:
        """工程师确认草稿 → 模型放进窗口（可以改分析设置、计算、出报告）；出处留在 draft_provenance"""
        from assist import mbd_draft as MD

        if not self.pending_draft:
            return False
        try:
            c = MD.confirm(self.pending_draft, by, questions_handled=questions_handled)
        except MD.ConfirmRefused as exc:
            self.status.setText(f"没有确认：{exc}")
            return False
        self._use_model(c["model"], None)
        self.draft_provenance, self.pending_draft = c["provenance"], None
        self.draft_ok.setEnabled(False)
        self.status.setText(f"已按草稿建好模型“{c['model']['name']}”（AI 起草，{c['provenance']['confirmed_by']} 确认）。"
                            "分析设置可以改，点“计算”。")
        return True

    def _pick_step(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("导入 STEP 装配"), "", "STEP (*.step *.stp)")
        if path:
            self.load_step(path)

    def load_step(self, path, doc=None) -> bool:
        from assist import mbd_edition

        self.model_file = None

        if self.use_ai.isChecked() and self.client_factory:
            try:                                          # 免费版：先说明，不导入（ADR-0102 第 4 步）
                mbd_edition.gate(feature="AI 帮着挑运动副")
            except mbd_edition.NeedsPro as exc:
                self.status.setText(str(exc))
                return False
        self.doc = doc or App.newDocument("MbdAssembly")
        client = None
        if self.use_ai.isChecked() and self.client_factory:
            client = self._ai_client("AI 挑运动副")
            if client is None:
                return False
        try:
            self.objs, self.parts, self.found, self.draft = ST.draft_from_step(path, self.doc, client)
            self.runs = []
            self._fill_runs()
        except Exception as exc:  # noqa: BLE001 — AI 或导入出错都显示给人
            self.status.setText(f"导入或起草失败：{exc}")
            return False
        labels = {o.Name: o.Label for o in self.objs}
        accepted = {a["id"]: a for a in self.draft["accept"]}
        self.cands.setRowCount(len(self.found["candidates"]))
        for i, c in enumerate(self.found["candidates"]):
            chk = QtWidgets.QTableWidgetItem()
            chk.setFlags(chk.flags() | QtCore.Qt.ItemIsUserCheckable)
            chk.setCheckState(QtCore.Qt.Checked if c["id"] in accepted else QtCore.Qt.Unchecked)
            chk.setData(QtCore.Qt.UserRole, c["id"])
            self.cands.setItem(i, 0, chk)
            self.cands.setItem(i, 1, QtWidgets.QTableWidgetItem(accepted.get(c["id"], {}).get("name", c["id"])))
            typ = QtWidgets.QComboBox()
            for t in [c["type"], *c["alternatives"]]:
                typ.addItem(t)
            typ.setCurrentText(accepted.get(c["id"], {}).get("type", c["type"]))
            self.cands.setCellWidget(i, 2, typ)
            self.cands.setItem(i, 3, QtWidgets.QTableWidgetItem(f"{labels[c['part1']]} – {labels[c['part2']]}"))
            self.cands.setItem(i, 4, QtWidgets.QTableWidgetItem(c["evidence"]))
        self.cands.resizeColumnsToContents()
        self.ground.clear()
        for o in self.objs:
            self.ground.addItem(o.Label, o.Name)
        if self.draft["ground"]:
            self.ground.setCurrentIndex(self.ground.findData(self.draft["ground"]))
        self.build_btn.setEnabled(True)
        extra = "；".join(self.draft["notes"])
        miss = "、".join(labels[p] for p in self.found["unconnected"])
        mob = MT.mobility(self.parts, self.found)          # 线索第 66 条：候选全用上时的整体自由度、局部自由度
        local = "、".join(labels[p] for p in mob["local"])
        self.status.setText(f"{self.draft['by']}起草了 {len(self.draft['accept'])} 个运动副，请逐条核对后点“确认”。"
                            + (f"没连上的零件：{miss}。" if miss else "")
                            + f"候选全用上时整体约 {mob['dof']} 个自由度（只数约束，冗余另看）。"
                            + (f"局部自由度（只靠一个转动副挂着，绕自身轴转）：{local}。" if local else "")
                            + (f"注意：{extra}" if extra else ""))
        return True

    def accepted(self) -> list[dict]:
        out = []
        for i in range(self.cands.rowCount()):
            it = self.cands.item(i, 0)
            if it.checkState() == QtCore.Qt.Checked:
                out.append({"id": it.data(QtCore.Qt.UserRole), "name": self.cands.item(i, 1).text(),
                            "type": self.cands.cellWidget(i, 2).currentText()})
        return out

    def confirm(self) -> bool:
        try:
            self.assembly = ST.build(self.doc, self.objs, self.found, self.accepted(), self.ground.currentData())
        except ValueError as exc:
            self.status.setText(str(exc))
            return False
        self.build_btn.setEnabled(False)
        return self.refresh_model()

    def _joint_toggled(self):
        if self.assembly is not None and self.model_file is None and not self.busy:
            self.refresh_model()
            self.sync_tree()

    def sync_tree(self) -> bool:
        """模型树“问渠动力学”组里的零件、运动副对上装配体（0.7.6 第十一节⑥，对标 Adams 模型树 1.19）"""
        from freecad_addon.fc import mbd_doc as MD
        from freecad_addon.fc import mbd_tree as MT

        if self.assembly is None:
            return False
        try:
            self.study = MD.get_study(self.assembly)
            parts, joints = MT.assembly_parts_and_joints(self.assembly)
            MT.sync(self.study, parts, joints)
            MT.watch_selection()
        except Exception as exc:  # noqa: BLE001 — 树没对上不耽误计算
            App.Console.PrintWarning(f"问渠动力学：模型树没更新：{exc}\n")
            return False
        return True

    def material_dialog(self):
        """没材料的零件 → 选材料对话框（细则-0.7.6 第十三节 2）；都有材料时返回 None"""
        from freecad_addon.fc import mbd_assembly as MA
        from freecad_addon.gui import mbd_elements as ME

        objs = MA.missing_material(self.assembly) if self.assembly is not None else []
        return ME.MaterialDialog(self, objs) if objs else None

    def apply_materials(self, picks) -> bool:
        """[(对象, 材料名, 密度)] 写进零件，再重读装配体"""
        from freecad_addon.fc import mbd_assembly as MA

        self.doc.openTransaction(T("给零件选材料"))
        try:
            for o, lib, rho in picks:
                MA.assign_material([o], lib, rho)
        finally:
            self.doc.commitTransaction()
        self.doc.recompute()
        return self.load_document(self.doc)

    def pick_materials(self):
        dlg = self.material_dialog()
        if dlg is None:
            self.status.setText("所有零件都有材料")
            return
        if dlg.exec() and dlg.result_element:
            self.apply_materials(dlg.result_element)

    def refresh_model(self) -> bool:
        """装配体 → 模型（检查材料、运动副），列出可加驱动的运动副"""
        from analysis.mbd.assembly import AssemblyError

        try:
            meshes = []
            self.model, msgs = ST.make_model(self.assembly, [], {"type": "dynamic", "end_time_s": 1.0}, meshes=meshes)
            self.mesh_info = {m["coupler"]: m for m in meshes}
        except AssemblyError as exc:
            from freecad_addon.fc import mbd_assembly as MA

            self.model = None
            self._enable_run(False)
            missing = MA.missing_material(self.assembly)
            self.mat_btn.setVisible(bool(missing))
            self.status.setText("还不能计算：\n" + "\n".join(f"· {p}" for p in exc.problems)
                                + (T("\n点“给零件选材料…”一次设好。") if missing else ""))
            return False
        self.mat_btn.setVisible(False)
        joints = [j for j in self.model["joints"] if j["type"] in ("revolute", "translational", "cylindrical")]
        keep = {}                                         # 同一个装配体重新读（改了零件属性等）时，已经设好的驱动留着
        for i in range(self.drives.rowCount() if getattr(self, "_model_asm", None) is self.assembly else 0):
            it, w, v = self.drives.item(i, 0), self.drives.cellWidget(i, 1), self.drives.item(i, 2)
            if it is not None and w is not None and w.currentData() not in (None, "none"):
                keep[it.text()] = (w.currentData(), v.text() if v is not None else "")
        self.drives.setRowCount(len(joints))
        for i, j in enumerate(joints):
            self.drives.setItem(i, 0, QtWidgets.QTableWidgetItem(j["id"]))
            kind = QtWidgets.QComboBox()
            for k, label in ST.DRIVE_KINDS:
                kind.addItem(T(label), k)
                kind.setItemData(kind.count() - 1, T(label), QtCore.Qt.ToolTipRole)
            _narrow_cell_combo(kind)
            self.drives.setCellWidget(i, 1, kind)
            self.drives.setItem(i, 2, QtWidgets.QTableWidgetItem(""))
            self.drives.setItem(i, 3, self._fric_item(j["id"]))
        for jid, (kind, value) in keep.items():
            if any(j["id"] == jid for j in joints):
                self.set_drive(jid, kind, value)
        self._model_asm = self.assembly
        self.drives.resizeColumnsToContents()
        self._fill_couplers()
        self._fill_flexparts()
        self._enable_run(True)
        # 0.7.6 本机验查出：几条消息拼成一整句再翻，含“；”的齿轮消息被“；”拆开、对不上表，英文界面留半截中文。逐条先翻再拼
        self.status.setText(T(f"装配体有 {len(self.model['bodies'])} 个运动零件、{len(self.model['joints'])} 个运动副。")
                            + "".join(" " + T(m) for m in msgs) + T(" 设好驱动和分析后点“计算”。"))
        return True

    # ------------------------------------------------------------ 2 计算

    def set_drive(self, joint_id, kind, value, v0=None):
        for i in range(self.drives.rowCount()):
            if self.drives.item(i, 0).text() == joint_id:
                w = self.drives.cellWidget(i, 1)
                w.setCurrentIndex(w.findData(kind))
                self.drives.item(i, 2).setText(str(value))
                if v0 is not None:
                    self.drive_v0[joint_id] = float(v0)
                return True
        return False

    def settings(self):
        drives = []
        for i in range(self.drives.rowCount()):
            kind = self.drives.cellWidget(i, 1).currentData()
            if kind == "none":
                continue
            val = self.drives.item(i, 2).text().strip()
            if not val:
                raise ValueError(f"运动副 {self.drives.item(i, 0).text()} 的驱动没填值")
            try:
                num = float(val) if kind in ("speed", "load", "initial") else val
            except ValueError as exc:
                if kind != "load":                         # 负载可以写函数（0.7.3：电机特性等，对标 Adams SFORCE）
                    raise ValueError(f"运动副 {self.drives.item(i, 0).text()} 的值要是数字") from exc
                num = val
            jid = self.drives.item(i, 0).text()
            drives.append({"joint": jid, "kind": kind, "value": num,
                           **({"v0": self.drive_v0[jid]} if kind == "acceleration" and self.drive_v0.get(jid) else {})})
        try:
            end, steps = float(self.end.text()), int(self.steps.text())
        except ValueError as exc:
            raise ValueError("时长、输出点数要是数字") from exc
        an = {"type": self.kind.currentData(), "end_time_s": end, "output_steps": steps}
        if an["type"] == "stages":
            an["stages"] = self.stage_list()
            ends = [st["end_time_s"] for st in an["stages"] if "end_time_s" in st]
            if ends:
                an["end_time_s"] = max(ends)
        if self.integ.currentData() != "auto":
            an["integrator"] = self.integ.currentData()
        an.update(self.solver_settings())
        return drives, an

    # ---- 多段仿真脚本（0.7.6 第十二节③，ADR-0220）
    STAGE_TYPES = (("static", "静平衡"), ("kinematic", "运动学（只能第一步）"), ("dynamic", "动力学"))

    def _stage_params(self):
        """“改参数”的候选：同参数研究，模型里的数（弹簧刚度、质量、力……）"""
        from freecad_addon.gui.mbd_param_study import candidates

        try:
            model = self._current_model()[0] if self.kind.currentData() != "stages" else self._model_for_candidates()
        except Exception:  # noqa: BLE001 — 模型建不出来就没有候选
            return []
        return candidates(model) if model else []

    def _model_for_candidates(self):
        """不按“多段脚本”建模型（步骤表还在填），只为列出能改的参数"""
        i = self.kind.currentIndex()
        self.kind.blockSignals(True)
        self.kind.setCurrentIndex(self.kind.findData("dynamic"))
        try:
            return self._current_model()[0]
        finally:
            self.kind.setCurrentIndex(i)
            self.kind.blockSignals(False)

    def add_stage(self, typ="dynamic", end=None, steps=None, path=None, value=None, deactivate=None) -> int:
        r = self.stages.rowCount()
        self.stages.insertRow(r)
        tc = QtWidgets.QComboBox()
        for k, lab in self.STAGE_TYPES:
            tc.addItem(T(lab), k)
        tc.setCurrentIndex(max(0, tc.findData(typ)))
        self.stages.setCellWidget(r, 0, tc)
        self.stages.setItem(r, 1, QtWidgets.QTableWidgetItem("" if end is None else f"{end:g}"))
        self.stages.setItem(r, 2, QtWidgets.QTableWidgetItem("" if steps is None else str(steps)))
        pc = QtWidgets.QComboBox()
        pc.addItem(T("（不改）"), None)
        for lab, p in self._stage_params():
            pc.addItem(lab, p)
        if path:
            i = pc.findData(path)
            if i < 0:
                pc.addItem(path, path)
                i = pc.count() - 1
            pc.setCurrentIndex(i)
        self.stages.setCellWidget(r, 3, pc)
        self.stages.setItem(r, 4, QtWidgets.QTableWidgetItem("" if value is None else f"{value:g}"))
        dc = QtWidgets.QComboBox()
        dc.addItem(T("（不停用）"), None)
        for i in range(self.drives.rowCount()):
            jid = self.drives.item(i, 0).text()
            dc.addItem(T("运动副 {} 的驱动").format(jid), f"drive_{jid}"[:64])
        if deactivate:
            i = dc.findData(deactivate)
            if i < 0:
                dc.addItem(deactivate, deactivate)
                i = dc.count() - 1
            dc.setCurrentIndex(i)
        self.stages.setCellWidget(r, 5, dc)
        return r

    def stage_list(self) -> list:
        """步骤表 → analysis.stages；填错了抛 ValueError"""
        out = []
        for r in range(self.stages.rowCount()):
            typ = self.stages.cellWidget(r, 0).currentData()
            st = {"type": typ}
            txt = (self.stages.item(r, 1).text() if self.stages.item(r, 1) else "").strip()
            if typ != "static":
                try:
                    st["end_time_s"] = float(txt)
                except ValueError as exc:
                    raise ValueError(T("第 {} 步要填算到的时刻（s）").format(r + 1)) from exc
                n = (self.stages.item(r, 2).text() if self.stages.item(r, 2) else "").strip()
                if n:
                    try:
                        st["output_steps"] = int(n)
                    except ValueError as exc:
                        raise ValueError(T("第 {} 步的输出点数要是整数").format(r + 1)) from exc
            path = self.stages.cellWidget(r, 3).currentData()
            if path:
                try:
                    st["set"] = [{"path": path, "value": float(self.stages.item(r, 4).text())}]
                except (ValueError, AttributeError) as exc:
                    raise ValueError(T("第 {} 步改参数要填新值（数字）").format(r + 1)) from exc
            dm = self.stages.cellWidget(r, 5).currentData()
            if dm:
                st["deactivate"] = [dm]
            out.append(st)
        if not out:
            raise ValueError(T("多段仿真脚本至少要一步：在“计算步骤”表里加"))
        return out

    def _load_stages(self, stages):
        self.stages.setRowCount(0)
        for st in stages or []:
            s0 = (st.get("set") or [{}])[0]
            self.add_stage(st["type"], st.get("end_time_s"), st.get("output_steps"), s0.get("path"), s0.get("value"),
                           (st.get("deactivate") or [None])[0])

    def solver_settings(self):
        """求解器设置框 → analysis 里的 rtol、atol、max_step_s、hht_alpha（空 = 缺省，不写）"""
        out = {}
        for w, k, name, hi in ((self.rtol, "rtol", "相对误差", 0.01), (self.atol, "atol", "绝对误差", 0.01),
                               (self.max_step, "max_step_s", "最大步长", None)):
            txt = w.text().strip()
            if not txt:
                continue
            try:
                v = float(txt)
            except ValueError as exc:
                raise ValueError(f"{name}要是数字") from exc
            if not v > 0 or (hi is not None and v > hi):
                raise ValueError(f"{name}要大于 0" + (f"、不超过 {hi:g}" if hi is not None else ""))
            out[k] = v
        txt = self.alpha.text().strip()
        if txt and self.integ.currentData() == "HHT":
            try:
                a = float(txt)
            except ValueError as exc:
                raise ValueError("HHT 的 α 要是数字") from exc
            if not -1 / 3 - 1e-12 <= a <= 0:
                raise ValueError("HHT 的 α 要在 −1/3 到 0 之间")
            out["hht_alpha"] = max(a, -1 / 3)
        return out

    # ------------------------------------------------------------ 力元与测量（0.7.2）

    def gravity_setting(self):
        try:
            g = float(self.g.text())
        except ValueError as exc:
            raise ValueError("重力大小要是数字（m/s²）") from exc
        return ST.gravity_vector(self.gravity.currentData(), g)

    def _sync_elements(self):
        """文档里的力元对象 → 求解用的条目（self.elements）；对象在模型树里，存进文件"""
        from freecad_addon.fc import mbd_doc as MD
        from freecad_addon.fc import mbd_pick as MP

        self.elements = []
        if self.study is None or self.model is None:
            return
        try:
            _ = self.study.Assembly
        except ReferenceError:                            # 文档关了
            self.study = None
            return
        self.elements = MD.to_elements(self.study, self.model, MP.grounded_members(self.assembly))

    def _fill_elements(self):
        from freecad_addon.fc import mbd_doc as MD
        from freecad_addon.gui import mbd_elements as ME

        try:
            objs = MD.elements(self.study) if self.study is not None else []
        except ReferenceError:
            self.study, objs = None, []
        try:
            self._sync_elements()
        except ValueError as exc:
            self.status.setText(str(exc))
        by_id = {e["id"]: e for e in self.elements}
        from freecad_addon.fc import mbd_markers as MM

        try:
            marks = MM.markers(self.study) if self.study is not None else []
        except ReferenceError:
            marks = []
        self.elems.setRowCount(len(objs) + len(marks))
        for i, o in enumerate(objs):
            e = by_id.get(o.ElementId)
            kind, text = ME.describe(e) if e else (T(MD.KIND_LABEL.get(o.ElementType, o.ElementType)), "")
            if not o.Active:
                text = T("（停用）") + text
            for k, v in enumerate([o.ElementId, kind, text]):
                it = QtWidgets.QTableWidgetItem(v)
                it.setData(QtCore.Qt.UserRole, o.Name)
                self.elems.setItem(i, k, it)
        for i, m in enumerate(marks, start=len(objs)):        # 标记点（0.7.4）
            p = MM.origin(m)
            text = T("{}，原点 ({}, {}, {}) mm").format(m.Part.Label if m.Part is not None else T("机架"),
                                                          f"{p.x:.4g}", f"{p.y:.4g}", f"{p.z:.4g}")
            for k, v in enumerate([m.MarkerId, T("标记点"), text]):
                it = QtWidgets.QTableWidgetItem(v)
                it.setData(QtCore.Qt.UserRole, m.Name)
                self.elems.setItem(i, k, it)
        self.elems.resizeColumnsToContents()

    def add_element(self, e) -> bool:
        """加一个力元或测量（界面对话框、录屏和测试都走这里）：建成文档对象，出现在模型树里；id 重复就拒绝"""
        from freecad_addon.fc import mbd_doc as MD

        if self.assembly is None or self.model is None:
            self.status.setText("先点“用当前文档的装配体”")
            return False
        self.study = MD.get_study(self.assembly)
        try:
            self.doc.openTransaction(T("加力元"))
            MD.add_element(self.study, e, self.model)
            self.doc.commitTransaction()
        except ValueError as exc:
            self.doc.abortTransaction()
            self.status.setText(str(exc))
            return False
        self._fill_elements()                             # 只重算新对象（add_element 里），不重算整个文档
        return True

    def _next_id(self, prefix):
        from freecad_addon.fc import mbd_doc as MD
        from freecad_addon.fc import mbd_markers as MM

        used = {o.ElementId for o in MD.elements(self.study)} | {m.MarkerId for m in MM.markers(self.study)} \
            if self.study is not None else set()
        k = 1
        while f"{prefix}{k}" in used:
            k += 1
        return f"{prefix}{k}"

    def _picked(self, need, upto=None):
        """当前选中的顶点或标记点 → [{"name", "body", "point_mm", "marker"}]；另返回选中的直边方向"""
        from freecad_addon.fc import mbd_markers as MM
        from freecad_addon.fc import mbd_pick as MP

        if self.assembly is None or self.model is None:
            raise ValueError("先点“用当前文档的装配体”")
        items = MP.picks(self.assembly)
        grounded = MP.grounded_members(self.assembly)
        out, edge = [], None
        for x in items:
            o = self.doc.getObject(x["member"]) if self.doc is not None else None
            if o is not None and MM.is_marker(o):             # 选中了标记点：点就是它的原点（0.7.4）
                if any(p.get("marker") == o.Name for p in out):
                    continue
                part = o.Part
                out.append({"name": T("标记点 {}").format(o.MarkerId), "marker": o.Name, "point_mm": list(MM.origin(o)),
                            "body": "ground" if part is None else MP.body_of(self.model, part.Name, grounded)})
            elif x["kind"] == "vertex":
                out.append({"name": x["member"], "body": MP.body_of(self.model, x["member"], grounded), "point_mm": x["point_mm"]})
            elif x["kind"] == "edge" and x["dir"] and edge is None:
                edge = x["dir"]
        if len(out) < need:
            raise ValueError(f"要先在三维视图里选 {need} 个顶点或标记点（现在选了 {len(out)} 个）；按住 Ctrl 可以多选")
        return out[:upto or need], edge

    def add_marker_at(self, mid, part_name, origin_mm, z=None):
        """在零件上放标记点（地面系坐标）；返回标记点对象"""
        from freecad_addon.fc import mbd_doc as MD
        from freecad_addon.fc import mbd_markers as MM

        if self.assembly is None:
            raise ValueError("先点“用当前文档的装配体”")
        self.study = MD.get_study(self.assembly)
        part = self.doc.getObject(part_name) if part_name else None
        self.doc.openTransaction(T("加标记点"))
        try:
            m = MM.add_marker(self.study, mid, part, origin_mm, z)
        finally:
            self.doc.commitTransaction()
        self.doc.recompute()
        self._fill_elements()
        return m

    # ---- 零件属性（对标 Adams 1.2）
    def _part_obj(self, name):
        if self.assembly is None:
            raise ValueError("先点“用当前文档的装配体”")
        o = self.doc.getObject(name) if name else None
        if o is None or not any(p is self.assembly for p in o.InList):
            raise ValueError("选的不是装配体里的零件")
        return o

    def part_properties(self, name) -> dict:
        from freecad_addon.fc import mbd_massprops as MP

        return MP.current(self.assembly, self._part_obj(name))

    def set_part_properties(self, name, mass_kg, cm_mm, inertia_kg_m2):
        from freecad_addon.fc import mbd_massprops as MP

        part = self._part_obj(name)
        self.doc.openTransaction(T("改零件属性"))
        try:
            MP.set_user(part, mass_kg, cm_mm, inertia_kg_m2)
        finally:
            self.doc.commitTransaction()
        self.refresh_model()

    def reset_part_properties(self, name) -> str:
        from freecad_addon.fc import mbd_massprops as MP

        part = self._part_obj(name)
        self.doc.openTransaction(T("恢复零件属性"))
        try:
            kind = MP.reset(part)
        finally:
            self.doc.commitTransaction()
        self.refresh_model()
        return kind

    def _part_props(self):
        from freecad_addon.fc import mbd_massprops as MP
        from freecad_addon.fc import mbd_pick as MP2
        from freecad_addon.gui import mbd_elements as ME
        from freecad_addon.gui import mbd_viz

        try:
            if self.assembly is None:
                raise ValueError("先点“用当前文档的装配体”")
            name = next((x["member"] for x in MP2.picks(self.assembly)), None)
            if name is None:
                raise ValueError("先在三维视图里点一个零件")
            part = self._part_obj(name)
            cur = MP.current(self.assembly, part)
            mat = MP.from_material(self.assembly, part) if cur.get("kind") != "material" else None
        except ValueError as exc:
            self.status.setText(T(str(exc)))
            return
        show = None
        if not cur.get("problems"):
            moments, axes = MP.principal(cur["inertia_kg_m2"])
            show = mbd_viz.MassShow(cur["cm_mm"], axes, moments, mbd_viz.model_size_mm(self.model) if self.model else 300.0)
        dlg = ME.PartPropsDialog(self, part.Label, cur, mat)
        try:
            ok = dlg.exec()
        finally:
            if show is not None:
                show.remove()
        if not ok:
            return
        try:
            if dlg.result_action == "set":
                v = dlg.values
                self.set_part_properties(name, v["mass_kg"], v["cm_mm"], v["inertia_kg_m2"])
                self.status.setText(T("{} 的质量属性改成用户填写的值；动力学按它算，报告里写明来源。").format(part.Label))
            elif dlg.result_action == "reset":
                kind = self.reset_part_properties(name)
                self.status.setText(T("{} 的质量属性恢复成{}。").format(part.Label, T("模板值" if kind == "template" else "按材料算")))
        except ValueError as exc:
            self.status.setText(T(str(exc)))

    def _add_marker(self):
        from freecad_addon.fc import mbd_pick as MP
        from freecad_addon.gui import mbd_elements as ME

        if self.assembly is None:
            self.status.setText(T("先点“用当前文档的装配体”"))
            return
        items = [x for x in MP.picks(self.assembly) if x["kind"] in ("vertex", "face", "edge") and x["point_mm"]]
        x = items[0] if items else None
        part = x["member"] if x and self.doc.getObject(x["member"]) is not None else None
        z = (x.get("normal") or x.get("dir")) if x else None
        dlg = ME.MarkerDialog(self, self._next_id("M"), ME._assembly_parts(self.assembly), part,
                              x["point_mm"] if x else None, z)
        if dlg.exec() and dlg.result_element:
            r = dlg.result_element
            try:
                self.add_marker_at(r["id"], r["part"], r["origin_mm"], r["z"])
            except ValueError as exc:
                self.status.setText(T(str(exc)))

    def _measure_ids(self):
        self._sync_elements()
        return [m["id"] for m in ST.joint_measures(self.model or {"joints": []})] + \
               [e["id"] for e in self.elements if e["type"].startswith("point_distance")]

    def _add_spring(self):
        from freecad_addon.gui import mbd_elements as ME

        try:
            (a, b), _ = self._picked(2)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        dlg = ME.SpringDialog(self, self._next_id("spring"), a, b)
        if dlg.exec() and dlg.result_element:
            self.add_element({**dlg.result_element, **({"marker_i": a["marker"]} if a.get("marker") else {}),
                              **({"marker_j": b["marker"]} if b.get("marker") else {})})

    def _add_force(self, kind="force"):
        from freecad_addon.gui import mbd_elements as ME

        try:
            (a,), edge = self._picked(1)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if kind == "torque" and a["body"] == "ground":
            self.status.setText("力矩要加在运动的零件上（选的点在机架上）")
            return
        others = [(o.Name, o.Label) for bid, o in ST.body_objects(self.model, self.doc).items() if bid != a["body"]]
        dlg = ME.ForceDialog(self, self._next_id(kind), a, edge or ([0.0, 0.0, 1.0] if kind == "torque" else None),
                             float(self.end.text() or 1), self._measure_ids(), kind=kind, parts=others)
        if dlg.exec() and dlg.result_element:
            self.add_element({**dlg.result_element, **({"marker_i": a["marker"]} if a.get("marker") else {})})

    def _element_centers(self) -> dict:
        """扭簧画在哪（地面系 mm，装配好时）：模型文件里没有点，取元素对象存的中心"""
        from freecad_addon.fc import mbd_doc as MD

        out = {}
        for o in MD.elements(self.study) if self.study is not None else []:
            if o.ElementType == "rotational_spring_damper":
                c = MD._global(o.PartI, o.PointI)
                out[o.ElementId] = [c.x, c.y, c.z]
        return out

    def revolute_joints(self) -> list[dict]:
        return [j for j in (self.model or {}).get("joints", []) if j["type"] == "revolute"]

    def _add_bushing(self):
        from freecad_addon.gui import mbd_elements as ME

        try:
            (a,), _ = self._picked(1)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if a["body"] == "ground":
            self.status.setText("衬套位置要选在运动的零件上（选的点在机架上）")
            return
        bodies = [(b["id"], b.get("name") or b["id"]) for b in self.model["bodies"]]
        dlg = ME.BushingDialog(self, self._next_id("bushing"), a, bodies)
        if dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_field(self):
        from freecad_addon.gui import mbd_elements as ME

        try:
            (a,), _ = self._picked(1)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if a["body"] == "ground":
            self.status.setText("场力位置要选在运动的零件上（选的点在机架上）")
            return
        bodies = [(b["id"], b.get("name") or b["id"]) for b in self.model["bodies"]]
        dlg = ME.FieldDialog(self, self._next_id("field"), a, bodies)
        if dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_controller(self):
        from freecad_addon.gui import mbd_elements as ME

        if self.model is None:
            self.status.setText("先点“用当前文档的装配体”")
            return
        joints, measures = ME.controller_choices()
        dlg = ME.ControllerDialog(self, self._next_id("controller"), joints, measures)
        if dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def motor_dialog(self, values=None, motors=None):
        """“加电机…”对话框（界面测试、服务器实测直接拿来填）；没有装配体返回 None"""
        from freecad_addon.gui import mbd_elements as ME

        if self.model is None:
            self.status.setText("先点“用当前文档的装配体”")
            return None
        joints, _measures = ME.controller_choices()
        return ME.MotorDialog(self, self._next_id("motor"), joints, values, motors)

    def bearing_dialog(self, at=None, items=None):
        """“加轴承…”对话框；at = 选的顶点（弹性支承的中心，在轴上）"""
        from freecad_addon.gui import mbd_elements as ME

        if self.model is None:
            self.status.setText("先点“用当前文档的装配体”")
            return None
        joints, _measures = ME.controller_choices()
        bodies = [(b["id"], b.get("name") or b["id"]) for b in self.model["bodies"]]
        return ME.BearingDialog(self, self._next_id("bearing"), joints, at, bodies, None, items)

    def _add_bearing(self):
        try:
            (a,), _ = self._picked(1)
            if a["body"] == "ground":
                a = None
        except ValueError:
            a = None
        dlg = self.bearing_dialog(a)
        if dlg is not None and dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def belt_dialog(self):
        """“加皮带…”对话框"""
        from freecad_addon.gui import mbd_elements as ME

        if self.model is None:
            self.status.setText("先点“用当前文档的装配体”")
            return None
        joints, _measures = ME.controller_choices()
        return ME.BeltDialog(self, self._next_id("belt"), joints)

    def chain_dialog(self):
        """“加链…”对话框"""
        from freecad_addon.gui import mbd_elements as ME

        if self.model is None:
            self.status.setText("先点“用当前文档的装配体”")
            return None
        joints, _measures = ME.controller_choices()
        return ME.ChainDialog(self, self._next_id("chain"), joints)

    def cable_dialog(self, points=None):
        """“加绳索…”对话框；points 不给时取三维视图里按顺序选的顶点"""
        from freecad_addon.gui import mbd_elements as ME

        if points is None:
            try:
                points, _ = self._picked(2, upto=20)
            except ValueError as exc:
                self.status.setText(str(exc))
                return None
        return ME.CableDialog(self, self._next_id("cable"), points)

    def _add_cable(self):
        dlg = self.cable_dialog()
        if dlg is not None and dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_chain(self):
        dlg = self.chain_dialog()
        if dlg is not None and dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_belt(self):
        dlg = self.belt_dialog()
        if dlg is not None and dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_motor(self):
        dlg = self.motor_dialog()
        if dlg is not None and dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_beam(self):
        from freecad_addon.gui import mbd_elements as ME

        try:
            (a, b), _ = self._picked(2)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if a["body"] == b["body"]:
            self.status.setText("梁的两端要在不同零件上（或一端在机架上）")
            return
        dlg = ME.BeamDialog(self, self._next_id("beam"), a, b)
        if dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_torsion(self):
        from freecad_addon.gui import mbd_elements as ME

        if self.assembly is None or self.model is None:
            self.status.setText("先点“用当前文档的装配体”")
            return
        joints = self.revolute_joints()
        if not joints:
            self.status.setText("装配体里没有转动副：扭簧要挂在转动副上")
            return
        dlg = ME.TorsionDialog(self, self._next_id("torsion"), joints)
        if dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_measure(self):
        try:
            (a, b), _ = self._picked(2)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        mid = self._next_id("dist")
        base = {"body_i": a["body"], "point_i_mm": a["point_mm"], "body_j": b["body"], "point_j_mm": b["point_mm"],
                **({"marker_i": a["marker"]} if a.get("marker") else {}), **({"marker_j": b["marker"]} if b.get("marker") else {})}
        self.add_element({"id": mid, "type": "point_distance", **base})
        self.add_element({"id": mid + "_rate", "type": "point_distance_rate", **base})

    def _add_contact(self):
        """选中的两个零件 → 接触对话框 → 接触对象（ADR-0170）"""
        from freecad_addon.fc import mbd_pick as MP
        from freecad_addon.gui import mbd_elements as ME

        if self.assembly is None or self.model is None:
            self.status.setText("先点“用当前文档的装配体”")
            return
        members = []
        for x in MP.picks(self.assembly):
            if x["member"] not in members:
                members.append(x["member"])
        parts = [self.doc.getObject(m) for m in members]
        parts = [p for p in parts if p is not None and getattr(p, "Shape", None) is not None and p.Shape.Solids]
        if len(parts) < 2:
            self.status.setText(f"要先在三维视图里点两个零件（按住 Ctrl 点第二个；现在选了 {len(parts)} 个）")
            return
        dlg = ME.ContactDialog(self, self._next_id("contact"), parts[0], parts[1])
        if dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _add_joint(self):
        """选中的面 / 边 / 顶点 → 运动副对话框（0.7.6，对标 Adams 1.4、1.5）。第一个选中的定零件 i、中心和轴 i，
        第二个定零件 j 和轴 j（万向副、轴垂直用）"""
        from freecad_addon.fc import mbd_pick as MP
        from freecad_addon.gui import mbd_elements as ME

        if self.assembly is None or self.model is None:
            self.status.setText(T("先点“用当前文档的装配体”"))
            return
        items = [x for x in MP.picks(self.assembly) if self.doc.getObject(x["member"]) is not None]
        pre = {}
        if items:
            a = items[0]
            pre.update(part_i=a["member"], point_mm=a["point_mm"], axis_i=a.get("normal") or a.get("dir"))
        b = next((x for x in items[1:] if x["member"] != pre.get("part_i")), None)
        if b is not None:
            pre.update(part_j=b["member"], axis_j=b.get("normal") or b.get("dir"))
        dlg = ME.JointDialog(self, self._next_id("J"), ME._assembly_parts(self.assembly), pre)
        if dlg.exec() and dlg.result_element:
            self.add_element(dlg.result_element)

    def _delete_element(self):
        names = {self.elems.item(i.row(), 0).data(QtCore.Qt.UserRole) for i in self.elems.selectedIndexes()}
        if not names or self.doc is None:
            return
        self.doc.openTransaction(T("删除力元"))
        for n in names:
            if self.doc.getObject(n) is not None:
                self.doc.removeObject(n)
        self.doc.commitTransaction()
        self._fill_elements()

    def _drive_function(self):
        from freecad_addon.gui import mbd_elements as ME

        r = self.drives.currentRow()
        if r < 0:
            self.status.setText("先在驱动表里点一行（要写函数的运动副）")
            return
        w = self.drives.cellWidget(r, 1)
        kind = w.currentData() if w.currentData() in ("velocity", "acceleration") else "function"
        jid = self.drives.item(r, 0).text()
        unit = {"function": "° / mm", "velocity": "°/s / mm/s", "acceleration": "°/s² / mm/s²"}[kind]
        dlg = ME.FunctionEditor(self, self.drives.item(r, 2).text(), float(self.end.text() or 1), (), unit,
                                initial=self.drive_v0.get(jid, 0.0) if kind == "acceleration" else None)
        if dlg.exec():
            w.setCurrentIndex(w.findData(kind))
            self.drives.item(r, 2).setText(dlg.text())
            if kind == "acceleration":
                self.drive_v0[jid] = dlg.initial_velocity()

    def _fric_item(self, jid):
        from freecad_addon.gui import mbd_elements as ME

        it = QtWidgets.QTableWidgetItem(ME.friction_text(self.frictions.get(jid)))
        it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
        return it

    def _joint_type(self, jid):
        return next((j["type"] for j in (self.model or {}).get("joints", []) if j["id"] == jid), None)

    def set_friction(self, jid, friction) -> bool:
        """运动副 jid 的摩擦（模型文件 joints[].friction 的写法；None = 不计）；只有转动副、移动副能加。
        写成 {"clearance": …} 是转动副间隙（细则-0.7.6 第十三节 1），与摩擦二选一、存在同一处"""
        if self._joint_type(jid) not in ST.FRICTION_TYPES:
            return False
        if friction and "clearance" in friction and self._joint_type(jid) != "revolute":
            return False
        if friction:
            self.frictions[jid] = dict(friction)
        else:
            self.frictions.pop(jid, None)
        for i in range(self.drives.rowCount()):
            if self.drives.item(i, 0).text() == jid:
                self.drives.setItem(i, 3, self._fric_item(jid))
        return True

    def friction_dialog(self, row):
        from freecad_addon.gui import mbd_elements as ME

        jid = self.drives.item(row, 0).text()
        jtype = self._joint_type(jid)
        if jtype not in ST.FRICTION_TYPES:
            self.status.setText(T("运动副 {} 是圆柱副：摩擦只能加在转动副、移动副上").format(jid))
            return None
        cur = self.frictions.get(jid)
        return ME.FrictionDialog(self, jid, jtype, None if cur and "clearance" in cur else cur)

    def clearance_dialog(self, row):
        from freecad_addon.gui import mbd_elements as ME

        jid = self.drives.item(row, 0).text()
        if self._joint_type(jid) != "revolute":
            self.status.setText(T("运动副 {} 不是转动副：间隙只能加在转动副上").format(jid))
            return None
        cur = self.frictions.get(jid) or {}
        return ME.ClearanceDialog(self, jid, cur.get("clearance"), has_friction=bool(cur) and "clearance" not in cur)

    def _drive_clearance(self, row=None):
        r = self.drives.currentRow() if row is None else row
        if r < 0:
            self.status.setText("先在驱动表里点一行（要加间隙的转动副）")
            return
        dlg = self.clearance_dialog(r)
        if dlg is not None and dlg.exec():
            self.set_friction(dlg.jid, None if dlg.removed else dlg.result_element)

    def _drive_cell3(self, row):
        """双击“摩擦 / 间隙”一列：设了间隙开间隙对话框，否则开摩擦对话框"""
        cur = self.frictions.get(self.drives.item(row, 0).text()) or {}
        (self._drive_clearance if "clearance" in cur else self._drive_friction)(row)

    def _drive_friction(self, row=None):
        r = self.drives.currentRow() if row is None else row
        if r < 0:
            self.status.setText("先在驱动表里点一行（要加摩擦的运动副）")
            return
        dlg = self.friction_dialog(r)
        if dlg is not None and dlg.exec():
            self.set_friction(dlg.jid, None if dlg.removed else dlg.result_element)

    def _fill_couplers(self):
        from freecad_addon.gui import mbd_elements as ME

        cps = (self.model or {}).get("couplers") or []
        for x in (self.couplers_label, self.couplers):
            x.setVisible(bool(cps))
        self.couplers.setRowCount(len(cps))
        for i, c in enumerate(cps):
            path = f"{c['joint_i']} → {c['joint_j']}"
            ratio = f"{c['ratio']:.6g}"
            if c.get("joint_k"):                           # 行星轮系（ADR-0208）：第三项是行星架副
                path = f"{c['joint_i']} + {c['joint_k']} → {c['joint_j']}"
                ratio += f"，{c['ratio_k']:.6g}"
            for k, text in enumerate([c["id"], path, ratio]):
                it = QtWidgets.QTableWidgetItem(text)
                it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
                self.couplers.setItem(i, k, it)
            self.couplers.setItem(i, 3, QtWidgets.QTableWidgetItem(""))
            self.couplers.setItem(i, 4, QtWidgets.QTableWidgetItem(""))
            pa = QtWidgets.QTableWidgetItem("")
            pa.setToolTip(T("齿轮压力角（空 = 20°，标准直齿轮）：啮合径向力 = 切向力 × tan 压力角，算进轴承反力；皮带不用填"))
            self.couplers.setItem(i, 5, pa)
            btn = QtWidgets.QPushButton(ME.mesh_text(self.gear_meshes.get(c["id"])))
            btn.setToolTip(T("齿轮啮合刚度（对标 Adams Machinery）：刚性传动比换成弹性啮合力，可设常值或时变刚度、阻尼、侧隙"))
            btn.clicked.connect(lambda *_, cid=c["id"]: self._mesh_clicked(cid))
            self.couplers.setCellWidget(i, 6, btn)
        self.couplers.resizeColumnsToContents()

    def mesh_dialog(self, cid):
        """传动 cid 的“啮合…”对话框（界面测试和服务器实测直接拿来填）；不是轴线固定的外啮合齿轮返回 None 并在状态栏说明"""
        from freecad_addon.gui import mbd_elements as ME

        m = getattr(self, "mesh_info", {}).get(cid)
        if m is None or m.get("moving") or m.get("internal"):
            self.status.setText(T("传动 {}：只有轴线固定的外啮合齿轮能设啮合刚度（皮带、内齿圈、行星轮系不行）").format(cid))
            return None
        try:
            alpha = self.pressure_angles().get(cid, 20.0)
        except ValueError:
            alpha = 20.0
        return ME.GearMeshDialog(self, cid, m["r_a_mm"], m["r_b_mm"], alpha, self.gear_meshes.get(cid))

    def _mesh_clicked(self, cid):
        dlg = self.mesh_dialog(cid)
        if dlg is not None and dlg.exec():
            self.set_gear_mesh(cid, None if dlg.removed else dlg.result_element["mesh"])

    def set_gear_mesh(self, cid, mesh) -> bool:
        """设（mesh = dict）或去掉（None）传动 cid 的啮合刚度，刷新“啮合”一列"""
        from freecad_addon.gui import mbd_elements as ME

        if mesh:
            self.gear_meshes[cid] = dict(mesh)
        else:
            self.gear_meshes.pop(cid, None)
        for i in range(self.couplers.rowCount()):
            if self.couplers.item(i, 0).text() == cid:
                w = self.couplers.cellWidget(i, 6)
                if w is not None:
                    w.setText(ME.mesh_text(self.gear_meshes.get(cid)))
                return True
        return False

    def _apply_meshes(self, model, meshes):
        """设了啮合刚度的齿轮：传动比约束换成弹性啮合力（第十四节 1）；有问题就报出来不算"""
        if not self.gear_meshes:
            return
        from analysis.mbd.assembly import apply_gear_meshes

        probs = apply_gear_meshes(model, meshes, self._coupler_all(), self.pressure_angles())
        if probs:
            raise ValueError("；".join(T(p) for p in probs))

    def _coupler_all(self) -> dict:
        """传动表的全部设置（效率 + 啮合刚度），给 apply_gear_meshes"""
        out = {cid: dict(v) for cid, v in self.coupler_settings().items()}
        for cid, mesh in self.gear_meshes.items():
            out.setdefault(cid, {})["mesh"] = dict(mesh)
        return out

    def set_pressure_angle(self, cid, deg) -> bool:
        for i in range(self.couplers.rowCount()):
            if self.couplers.item(i, 0).text() == cid:
                self.couplers.item(i, 5).setText("" if deg is None else f"{deg:g}")
                return True
        return False

    def pressure_angles(self) -> dict:
        """{传动 id: 压力角 °}；空着的不写（按 20°）。0.7.6 第十节（对标 Adams 1.6）：齿轮啮合径向力"""
        out = {}
        for i in range(self.couplers.rowCount()):
            it = self.couplers.item(i, 5)
            txt = it.text().strip() if it is not None else ""
            if not txt:
                continue
            cid = self.couplers.item(i, 0).text()
            try:
                a = float(txt)
            except ValueError as exc:
                raise ValueError(T("传动 {} 的压力角要是数字（度）").format(cid)) from exc
            if not 0 <= a < 45:
                raise ValueError(T("传动 {} 的压力角要在 0° 到 45° 之间（标准直齿轮 20°）").format(cid))
            out[cid] = a
        return out

    def set_efficiency(self, cid, forward, back=None) -> bool:
        for i in range(self.couplers.rowCount()):
            if self.couplers.item(i, 0).text() == cid:
                self.couplers.item(i, 3).setText("" if forward is None else f"{forward:g}")
                self.couplers.item(i, 4).setText("" if back is None else f"{back:g}")
                return True
        return False

    def coupler_settings(self) -> dict:
        """{传动 id: {"efficiency": η, "efficiency_back": η_b}}；空着的不写（无损）"""
        out = {}
        for i in range(self.couplers.rowCount()):
            cid = self.couplers.item(i, 0).text()
            f, b = (self.couplers.item(i, c).text().strip() for c in (3, 4))
            if not f and not b:
                continue
            if not f:
                raise ValueError(f"传动 {cid}：只填反驱效率不行，要先填正驱效率")
            try:
                eff = {"efficiency": float(f), **({"efficiency_back": float(b)} if b else {})}
            except ValueError as exc:
                raise ValueError(f"传动 {cid} 的效率要是数字（0–1 的小数）") from exc
            if not 0 < eff["efficiency"] <= 1:
                raise ValueError(f"传动 {cid} 的正驱效率要在 0 到 1 之间（写小数，不写百分数）")
            out[cid] = eff
        return out

    def _fill_flexparts(self):
        from analysis.common import materials

        need = ("elastic_modulus_mpa", "poisson_ratio", "density_kg_m3")
        mats = [m for m in materials.all_materials() if all(k in m for k in need)]
        self.flexparts.setRowCount(len(self.model["bodies"]))
        for i, b in enumerate(self.model["bodies"]):
            self.flexparts.setItem(i, 0, QtWidgets.QTableWidgetItem(b["id"]))
            box = QtWidgets.QComboBox()
            box.addItem(T("刚性"), None)
            for m in mats:
                box.addItem(T(m["name"]), m["id"])
            for m in mats:                                    # ADR-0101 F3：细长等截面直杆可按大变形梁
                box.addItem(T(f"大变形梁：{m['name']}"), "beam:" + m["id"])
            _narrow_cell_combo(box)
            self.flexparts.setCellWidget(i, 1, box)
            zeta = QtWidgets.QLineEdit()
            zeta.setPlaceholderText("0")
            self.flexparts.setCellWidget(i, 2, zeta)
        self.flexparts.resizeColumnsToContents()

    def set_flex(self, body_id, material_id, kind="modal", damping_ratio=None) -> bool:
        """damping_ratio：阻尼比一栏填的字（数或字符串）；None 清空（ADR-0250 补充）"""
        key = ("beam:" + material_id) if kind == "nonlinear_beam" and material_id else material_id
        for i in range(self.flexparts.rowCount()):
            if self.flexparts.item(i, 0).text() == body_id:
                w = self.flexparts.cellWidget(i, 1)
                k = w.findData(key)
                if k < 0:
                    return False
                w.setCurrentIndex(k)
                self.flexparts.cellWidget(i, 2).setText("" if damping_ratio is None else str(damping_ratio))
                return True
        return False

    def flex_settings(self) -> dict:
        """零件 → {"material", "kind"?, "damping_ratio"?}。阻尼比空着不写（按 0）；不是数、超出 [0, 1)、
        或给大变形梁填了就报错（ValueError，计算前显示在状态栏）"""
        out = {}
        for i in range(self.flexparts.rowCount()):
            bid = self.flexparts.item(i, 0).text()
            mid = self.flexparts.cellWidget(i, 1).currentData()
            txt = self.flexparts.cellWidget(i, 2).text().strip() if self.flexparts.cellWidget(i, 2) else ""
            if not mid:
                continue
            if mid.startswith("beam:"):
                if txt:
                    raise ValueError(T("零件 {} 按大变形梁算，不用模态阻尼比：把阻尼比一栏清空").format(bid))
                out[bid] = {"material": mid[5:], "kind": "nonlinear_beam"}
                continue
            out[bid] = {"material": mid}
            if txt:
                try:
                    z = float(txt)
                except ValueError:
                    z = None
                if z is None or not 0.0 <= z < 1.0:
                    raise ValueError(T("零件 {} 的阻尼比“{}”不对：要填 0 到 1 之间的数（不含 1），例如 0.02").format(bid, txt))
                out[bid]["damping_ratio"] = z
        return out

    def _enable_run(self, on: bool) -> None:
        self.run_btn.setEnabled(on)
        self.check_btn.setEnabled(on)
        self.study_btn.setEnabled(on)

    # ---- 参数研究（0.7.6 第十二节①，对标 Adams 4.1、4.2、4.3）
    def open_param_study(self):
        """打开参数研究窗口；文档里存过设置和结果就填回去"""
        from freecad_addon.gui.mbd_param_study import ParamStudyDialog

        dlg = getattr(self, "param_dialog", None)
        if dlg is None:
            dlg = self.param_dialog = ParamStudyDialog(self)
            saved = self.load_param_study()
            if saved and saved.get("spec"):
                dlg.set_spec(saved["spec"])
                if saved.get("result"):
                    dlg._spec = saved["spec"]
                    dlg.show_result(saved["result"])
        else:
            dlg.refresh()
        dlg.show()
        return dlg

    def save_param_study(self, spec, result) -> None:
        from freecad_addon.gui.mbd_param_study import dumps

        if self.study is None and self.assembly is not None:
            from freecad_addon.fc import mbd_doc as MD

            self.study = MD.get_study(self.assembly)
        if self.study is None:
            return
        if not hasattr(self.study, "ParamStudy"):
            self.study.addProperty("App::PropertyString", "ParamStudy", "WenQuest MBD", T("参数研究的设置和最后一次结果（JSON）"))
            self.study.setEditorMode("ParamStudy", 2)
        self.study.ParamStudy = dumps(spec, result)

    def load_param_study(self):
        if self.study is None or not getattr(self.study, "ParamStudy", ""):
            return None
        try:
            return json.loads(self.study.ParamStudy)
        except ValueError:
            return None

    def _current_model(self):
        """按窗口里现在的设置建求解用的模型（与“计算”同一条路）；返回 (model, base_dir, 柔性设置)"""
        import copy

        if self.model_file is not None:
            _drives, an = self.settings()
            model = copy.deepcopy(self.model_file)
            model["analysis"] = {**(model.get("analysis") or {}), **an}
            for k in ("integrator", "rtol", "atol", "max_step_s", "hht_alpha"):      # 窗口里空着 = 用缺省
                if k not in an:
                    model["analysis"].pop(k, None)
            return model, self.model_dir, {}
        drives, an = self.settings()
        flex = self.flex_settings()
        effs = self.coupler_settings()
        self.restore()
        self._sync_elements()
        meshes = []
        model, _ = ST.make_model(self.assembly, drives, an, meshes=meshes, elements=self.elements,
                                 gravity_mm_s2=self.gravity_setting())
        self._apply_meshes(model, meshes)
        for c in model.get("couplers", []):
            c.update(effs.get(c["id"], {}))
        gone = ST.apply_frictions(model, self.frictions)
        if gone:
            raise ValueError(T("这些运动副设了摩擦，但装配体里已经没有了（或不是转动副、移动副）：{}。"
                               "在驱动表里重新设").format("、".join(gone)))
        return model, None, flex

    def check_model(self, show: bool = True) -> dict | None:
        """计算前检查模型（对标 Adams 1.18 Model Verify；wenquest-cad 细则-0.7.6 第九节第 1 项）。
        结果列在对话框里，点一条选中模型树里涉及的零件、运动副；返回检查结果（界面测试和服务器实测用）"""
        from analysis.mbd.assembly import AssemblyError
        from analysis.mbd.dae import verify as VF

        if self.busy or (self.assembly is None and self.model_file is None):
            return None
        try:
            model, base, _flex = self._current_model()
        except (ValueError, AssemblyError) as exc:
            res = {"ok": False, "items": [{"level": "error", "text": str(exc), "bodies": [], "joints": []}]}
            model = None
        else:
            res = VF.check_model(model, base)
        self.check_result = res
        n_err = sum(i["level"] == "error" for i in res["items"])
        n_warn = sum(i["level"] == "warning" for i in res["items"])
        head = (T("检查模型没有发现问题") if not n_err and not n_warn
                else T("检查模型发现 {} 个错误、{} 个警告").format(n_err, n_warn))
        if "dof" in res:
            head += T("；自由度 {}（驱动 {} 个，剩下 {}），冗余约束 {} 条").format(
                res["dof"], res["drives"], res["free_dof"], res["redundant"])
        self.status.setText(head)
        if show:
            self._show_check(head, res, model)
        return res

    def _show_list(self, title, head, items, model):
        """出错、死点列表（0.7.6 第十节 2.6）：点一条——选中运动副、零件，零件临时标红，有时刻就把动画停到那一刻"""
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(title)
        lay = QtWidgets.QVBoxLayout(dlg)
        lab = QtWidgets.QLabel(head)
        lab.setWordWrap(True)
        lay.addWidget(lab)
        lst = QtWidgets.QListWidget()
        lst.setWordWrap(True)
        tag = {"error": T("错误"), "warning": T("警告"), "info": T("信息")}
        for it in items:
            t = f"（t = {it['t_s']:.6g} s）" if it.get("t_s") is not None else ""
            w = QtWidgets.QListWidgetItem(f"[{tag[it['level']]}]{t} {T(it['text'])}")
            w.setData(QtCore.Qt.UserRole, it)
            lst.addItem(w)
        lst.itemClicked.connect(lambda w: self.point_at(model, w.data(QtCore.Qt.UserRole)))
        lay.addWidget(lst)
        btn = QtWidgets.QPushButton(T("关闭"))
        btn.clicked.connect(dlg.close)
        lay.addWidget(btn)
        dlg.finished.connect(lambda *_: self._unmark())
        dlg.resize(600, 360)
        self.problem_dialog = dlg
        dlg.show()

    def point_at(self, model, item) -> dict:
        """在模型上指出一条问题：选中运动副、零件，零件标红（关掉列表恢复颜色），有时刻且有动画就停到最近的一帧。
        返回 {"objects": [...], "frame": 帧号或 None}"""
        self._unmark()
        objs = self.select_refs(model, item) if model is not None else []
        bo = ST.body_objects(model, self.doc) if model is not None and self.doc is not None else {}
        self._marked = []
        for b in item.get("bodies", []):
            o = bo.get(b)
            vo = getattr(o, "ViewObject", None) if o is not None else None
            if vo is not None and hasattr(vo, "ShapeColor"):
                self._marked.append((vo, vo.ShapeColor))
                vo.ShapeColor = (0.85, 0.1, 0.1)
        frame = None
        if item.get("t_s") is not None and self.animator is not None and self.data is not None:
            ts = self.data["times_s"]
            frame = min(range(len(ts)), key=lambda k: abs(ts[k] - item["t_s"]))
            self.slider.setValue(frame)
            self.show_frame(frame)
        return {"objects": objs, "frame": frame}

    def _unmark(self):
        import contextlib

        for vo, c in getattr(self, "_marked", []):
            with contextlib.suppress(Exception):          # 零件已删
                vo.ShapeColor = c
        self._marked = []

    def _show_check(self, head, res, model):
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(T("检查模型"))
        lay = QtWidgets.QVBoxLayout(dlg)
        lab = QtWidgets.QLabel(head)
        lab.setWordWrap(True)
        lay.addWidget(lab)
        lst = QtWidgets.QListWidget()
        lst.setWordWrap(True)
        tag = {"error": T("错误"), "warning": T("警告"), "info": T("信息")}
        for it in res["items"]:
            w = QtWidgets.QListWidgetItem(f"[{tag[it['level']]}] {T(it['text'])}")
            w.setData(QtCore.Qt.UserRole, it)
            lst.addItem(w)
        lst.itemClicked.connect(lambda w: self.select_refs(model, w.data(QtCore.Qt.UserRole)))
        lay.addWidget(lst)
        btn = QtWidgets.QPushButton(T("关闭"))
        btn.clicked.connect(dlg.close)
        lay.addWidget(btn)
        dlg.resize(560, 360)
        self.check_dialog = dlg
        dlg.show()

    def select_refs(self, model, item) -> list:
        """检查结果里的一条 → 模型树里选中涉及的零件、运动副（力元对象按 ElementId，FreeCAD 关节按名字或标签）"""
        import FreeCADGui as Gui

        objs = []
        if model is not None and self.doc is not None:
            bo = ST.body_objects(model, self.doc)
            objs += [bo[b] for b in item.get("bodies", []) if b in bo]
            for jid in item.get("joints", []):
                objs += [o for o in self.doc.Objects
                         if getattr(o, "ElementId", None) == jid or o.Name == jid or o.Label == jid]
        Gui.Selection.clearSelection()
        for o in objs:
            Gui.Selection.addSelection(o)
        return objs

    def compute(self) -> bool:
        if self.busy or (self.assembly is None and self.model_file is None):
            return False
        if self.model_file is not None:
            return self._compute_file()
        from analysis.mbd.assembly import AssemblyError
        from assist import mbd_edition

        try:
            drives, an = self.settings()
            flex = self.flex_settings()
            scale = float(self.flex_scale.text())
            effs = self.coupler_settings()
            angles = self.pressure_angles()
            meshes = []
            # 先把零件放回装配位置再建模型：上次结果还摆着（静平衡的终态、动画停在中间）时，
            # 不然会从那个位形起算，扭簧、衬套“装配好时为零”的零点也跟着挪（0.7.6 录屏查出）
            self.restore()
            self._sync_elements()
            model, _ = ST.make_model(self.assembly, drives, an, meshes=meshes, elements=self.elements,
                                     gravity_mm_s2=self.gravity_setting())
            self._add_curves(model)
            self._apply_meshes(model, meshes)
            moving = sorted(m["coupler"] for m in meshes if m.get("moving") and m["coupler"] in effs)
            if moving:
                raise ValueError(T("行星轮系的传动不能填效率（损耗按相对行星架的啮合功率算，还没做，ADR-0208）：{}").format("、".join(moving)))
            for c in model.get("couplers", []):
                c.update(effs.get(c["id"], {}))
            gone = ST.apply_frictions(model, self.frictions)
            if gone:
                raise ValueError(T("这些运动副设了摩擦，但装配体里已经没有了（或不是转动副、移动副）：{}。"
                                   "在驱动表里重新设").format("、".join(gone)))
            mbd_edition.gate(model, flex_parts=flex)      # 免费版用了专业版功能：先说明，不算（ADR-0102 第 4 步）
        except (ValueError, AssemblyError, mbd_edition.NeedsPro) as exc:
            self.status.setText(str(exc))
            return False
        try:
            self._save_settings(drives, an)               # 设置存进文档（保存文件后再打开还在）；存不进不耽误计算
        except Exception as exc:  # noqa: BLE001
            App.Console.PrintWarning(f"问渠动力学：设置没存进文档：{exc}\n")
        self.restore()
        self.busy = True
        self._enable_run(False)
        self.status.setText("正在缩减柔性零件、计算 …" if flex else "正在计算 …")
        self.scale = scale
        objs = ST.body_objects(model, self.doc)

        self._start_live(model, end=float(an.get("end_time_s", 1.0)))

        def live_cb(t, q):                                # 算线程里：只存最新位形，界面定时器去摆；暂停就在这里等
            self._live_latest = (t, q.copy())
            while self._paused and not self._stop:
                time.sleep(0.05)
            return "stop" if self._stop else None

        def work():
            from analysis.mbd.dae import solve as SV

            try:
                if flex:
                    from freecad_addon.fc import mbd_flex as MF

                    MF.make_flexible(model, objs, flex)
                    ST.drop_flex_joint_measures(model)       # 自动的运动副测量量不挂柔性零件（细则-0.7.6 第十五节）
                from analysis.mbd.dae import advise

                # 柔性零件定下来以后再建议积分器。只取理由、不写进模型：写进去求解器就当成用户指定，
                # 不再自动识别刚性换 Radau（0.7.3；run_model 没写积分器时自己按同一建议挑）
                why = None if model["analysis"].get("integrator") else (advise.suggest(model) or {}).get("reason")
                with SV.live(live_cb, every_s=0.03, on_record=self._live_record):
                    data, msgs = ST.run(model, partial_on_error=True)
                if meshes:                                 # 0.7.1：齿轮啮合力补进轴承反力（对标 Adams 齿轮副）
                    from analysis.mbd.assembly import mesh_forces

                    msgs = list(msgs) + mesh_forces(model, data, meshes, angles)
                integ = model["analysis"].get("integrator") or ((data.get("solver") or {}).get("integrator") if why else None)
                # 算的中途自动换了积分器（“DOP853→Radau”）时开头的建议理由已不适用，换的原因求解器另有一条说明
                note = [f"积分器 {integ}：{why}。"] if why and integ and "→" not in integ else ([f"积分器 {integ}。"] if integ else [])
                out = {"ok": True, "model": model, "data": data, "messages": note + list(msgs)}
            except Exception as exc:  # noqa: BLE001 — 交给界面显示
                out = {"ok": False, "messages": [str(exc)], "where": getattr(exc, "where", None), "model": model}
            self.done.emit(out)

        threading.Thread(target=work, name="fap-mbd-asm", daemon=True).start()
        return True

    def _compute_file(self) -> bool:
        """模型文件：窗口里的分析设置盖到模型的 analysis 上（其他键如 load_steps、modes 保留），后台计算"""
        import copy

        from assist import mbd_edition

        try:
            _drives, an = self.settings()
            model = copy.deepcopy(self.model_file)
            model["analysis"] = {**(model.get("analysis") or {}), **an}
            for k in ("integrator", "rtol", "atol", "max_step_s", "hht_alpha"):      # 窗口里空着 = 用缺省
                if k not in an:
                    model["analysis"].pop(k, None)
            mbd_edition.gate(model)
        except (ValueError, mbd_edition.NeedsPro) as exc:
            self.status.setText(str(exc))
            return False
        self.busy = True
        self._enable_run(False)
        self.status.setText("正在计算 …")
        base = self.model_dir

        def work():
            try:
                from analysis.mbd.dae import advise

                why = None if model["analysis"].get("integrator") else (advise.suggest(model) or {}).get("reason")
                data, msgs = ST.run(model, base, partial_on_error=True)
                integ = model["analysis"].get("integrator") or ((data.get("solver") or {}).get("integrator") if why else None)
                # 算的中途自动换了积分器（“DOP853→Radau”）时开头的建议理由已不适用，换的原因求解器另有一条说明
                note = [f"积分器 {integ}：{why}。"] if why and integ and "→" not in integ else ([f"积分器 {integ}。"] if integ else [])
                out = {"ok": True, "model": model, "data": data, "messages": note + list(msgs)}
            except Exception as exc:  # noqa: BLE001 — 交给界面显示
                out = {"ok": False, "messages": [str(exc)]}
            self.done.emit(out)

        threading.Thread(target=work, name="fap-mbd-file", daemon=True).start()
        return True

    def _start_live(self, model, end):
        from freecad_addon.gui import mbd_viz

        self._live_end, self._live_latest, self._paused, self._stop = end, None, False, False
        self._live_lock = threading.Lock()
        self._live_t, self._live_cv, self._live_i0, self._live_drawn = [], {}, 0, 0
        self._live_contacts, self._live_fmax, self.live_counts, self.live_contact_forces = {}, 0.0, [], []
        try:
            self._live_mover = mbd_viz.LiveMover(model, self.doc, self.resolved_traces(model)) if self.doc is not None else None
        except Exception:  # noqa: BLE001 — 拿不到零件就只显示进度
            self._live_mover = None
        if self._live_mover is not None:
            self._hide_static()                            # 静止的弹簧、力图形先藏起来，不然和跟着动的那份叠在一起
        self.pause_btn.setText(T("暂停"))
        self.pause_btn.setEnabled(True)
        self.stop_btn.setEnabled(True)
        self.live_label.setText(T("开始计算 …"))
        self.live_timer.start()

    def _live_record(self, rec):
        """算线程里（边算边画曲线、接触点，0.7.6 第十一节⑤，对标 Adams 1.17、2.2）：新记下的输出点换成曲线，存进缓冲"""
        from analysis.mbd.dae import run as R

        try:
            part = R.live_series(rec, self._live_i0)
            if part is None:
                return
            self._live_i0 = part["end"]
            cv = ST.curves(part)
        except Exception as exc:  # noqa: BLE001 — 边算边画出错不耽误计算
            App.Console.PrintLog(f"问渠动力学：边算边画跳过一段：{exc}\n")
            return
        with self._live_lock:
            self._live_t.extend(part["times_s"])
            for name, (u, v) in cv.items():
                self._live_cv.setdefault(name, (u, []))[1].extend(v)
            for cid, c in (part.get("contacts") or {}).items():
                pts = c.get("contact_points") or []
                if pts:
                    self._live_contacts[cid] = pts[-1]
                    self._live_fmax = max([self._live_fmax] + [p[3] for fr in pts for p in fr])

    def _live_curves(self):
        """计算中：按当前选的曲线重画已算出的部分"""
        lock = getattr(self, "_live_lock", None)
        if lock is None or self.plot is None:
            return
        with lock:
            n = len(self._live_t)
            if n == self._live_drawn or n == 0:
                return
            names = [x for x in self.chosen_curves() if x in self._live_cv]
            t = list(self._live_t)
            cv = {k: (u, list(v[:n])) for k, (u, v) in self._live_cv.items() if k in names}
            self._live_drawn = n
        if not names:
            return
        self.cursors = draw_curves(self.figure, t, cv, names, [], [], n - 1)
        self.plot.draw_idle()
        self.live_counts.append(n)

    def _live_tick(self):
        got = self._live_latest
        if got is None:
            return
        t, q = got
        if self._live_mover is not None:
            t0 = time.perf_counter()
            lock = getattr(self, "_live_lock", None)
            if lock is not None and self._live_contacts:
                with lock:
                    latest, fmax = dict(self._live_contacts), self._live_fmax
                self._live_mover.set_contacts(latest, fmax)
                self.live_contact_forces.append(sum(p[3] for pts in latest.values() for p in pts))
            self._live_mover.apply(q)
            self._follow_markers()
            # 画一帧的时间占界面线程太多会拖慢计算（两边抢 Python 的 GIL）：间隔取画一帧时间的 4 倍，至少 40 ms
            self.live_timer.setInterval(max(40, int(4000 * (time.perf_counter() - t0))))
        self._live_curves()
        pct = 100.0 * t / self._live_end if self._live_end > 0 else 0.0
        state = T("（已暂停）") if self._paused else ""
        self.live_label.setText(f"t = {t:.4g} s / {self._live_end:g} s ({min(pct, 100):.0f}%){state}")

    def _end_live(self):
        self.live_timer.stop()
        self._live_tick()
        if self._live_mover is not None:
            self._live_mover.restore()                     # 回到初始位置，回放接手
            self._live_mover = None
            self._follow_markers()
        self.pause_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        self._paused = False

    def toggle_pause(self):
        self._paused = not self._paused
        self.pause_btn.setText(T("继续") if self._paused else T("暂停"))
        self._live_tick()
        return self._paused

    def request_stop(self):
        self._stop, self._paused = True, False
        self.live_label.setText(T("正在停下 …"))

    def _done(self, out):
        self.busy = False
        self._end_live()
        self._enable_run(True)
        if not out["ok"]:
            self.status.setText(T("没有算出：") + T("；").join(T(m) for m in out["messages"]))
            w = out.get("where") or {}
            if w.get("joints") or w.get("bodies"):           # 0.7.6 第十节 2.6：在模型上指出是哪几个运动副、零件
                item = {"level": "error", "text": out["messages"][0], **w}
                self.problems = [item]
                self._show_list(T("计算出错"), T("没有算出。点下面一条，模型树里选中涉及的运动副、零件，零件标红："),
                                [item], out.get("model"))
            return
        self.model, self.data = out["model"], out["data"]
        self.verdict.setText("\n".join(ST.verdict(self.data)))
        self.derived = {}
        self._fill_curves()
        self._apply_page()
        self._record_run()
        for w in self.windows:
            w.refresh()
        self.follow.blockSignals(True)
        self.follow.clear()
        self.follow.addItem(T("不跟随"), None)
        for b in self.model.get("bodies", []):
            self.follow.addItem(b.get("name") or b["id"], b["id"])
        self.follow.blockSignals(False)
        lin = self.data.get("linear")
        self.stop_mode()
        self.modes.setVisible(bool(lin))
        self.mode_box.setVisible(bool(lin) and self.doc is not None)
        if lin:
            self.modes.setRowCount(len(lin["modes"]))
            for i, m in enumerate(lin["modes"]):
                for j, text in enumerate([str(i + 1), f"{m['frequency_hz']:.4g}",
                                          "—" if m["damping_ratio"] is None else f"{m['damping_ratio']:.3g}"]):
                    self.modes.setItem(i, j, QtWidgets.QTableWidgetItem(text))
        self.report_btn.setEnabled(True)
        self.csv_btn.setEnabled(True)
        if self.doc is None:                               # 模型文件：没有 FreeCAD 零件，不放动画
            self.animator = None
            self._set_anim(False)
        else:
            self.animator = ST.Animator(self.model, self.data, self.doc, flex_scale=getattr(self, "scale", 1.0))
            self.slider.setRange(0, self.animator.frames - 1)
            ui_joints = {e["id"] for e in self.elements if e["type"] == "joint"}
            if any(f["type"] in ("spring_damper", "force", "torque", "rotational_spring_damper", "bushing", "field", "beam")
                   for f in self.model.get("forces", [])) or ui_joints or \
                    any(c.get("contact_points") for c in (self.data.get("contacts") or {}).values()) or \
                    any(j.get("friction") for j in (self.data.get("joints") or {}).values()):
                from freecad_addon.gui import mbd_viz

                self.elem_show = mbd_viz.ElementShow(self.model, self.data, ui_joints, self._element_centers())  # 弹簧、力、运动副、扭簧
                self.elem_show.apply(0)
                self._hide_static()
            self._set_anim(self.animator.frames > 1)
            self._show_traces()
        self._draw()
        anim = self.animator is not None and self.animator.frames > 1
        stopped = any(v.get("key") == "completed" for v in (self.data.get("verification") or []))
        probs = self.data.get("problems") or []
        failed = any(p["level"] == "error" for p in probs)
        head = ("中途出错，结果只到出错的时刻。" if failed else
                "按“停止”停下了，结果只到停下的时刻。" if stopped else "算完。")
        self.status.setText("\n".join([head, *out["messages"], *(["可以播放动画、换曲线看。"] if anim else [])]))
        self.problems = probs
        if probs:                                          # 0.7.6 第十节 2.6：出错时刻、死点在模型上指出，点一条停到那一刻
            if failed and anim:
                self.slider.setValue(self.animator.frames - 1)
            self._show_list(T("出错与死点"), T("点下面一条：模型树里选中涉及的运动副、零件（零件标红），动画停到那一刻"),
                            probs, self.model)

    # ------------------------------------------------------------ 3 结果

    def all_curves(self) -> dict:
        """求解器给的曲线 + 曲线运算出来的；还没算（刚打开文档）时是文档里存的最近一次结果"""
        if self.data is not None:
            return {**ST.curves(self.data), **self.derived}
        if self.runs:
            return {**{k: (u, v) for k, (u, v) in self.runs[-1]["curves"].items()}, **self.derived}
        return {}

    def times(self):
        if self.data is not None:
            return self.data["times_s"]
        return self.runs[-1]["times_s"] if self.runs else []

    def _fill_curves(self, check=()):
        cur = self.curve.currentData()
        self.curve.blockSignals(True)
        self.curve.clear()
        self.curve_more.blockSignals(True)
        self.curve_more.clear()
        for name in self.all_curves():
            self.curve.addItem(T(name), name)
            it = QtWidgets.QListWidgetItem(T(name))
            it.setData(QtCore.Qt.UserRole, name)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if name in check else QtCore.Qt.Unchecked)
            self.curve_more.addItem(it)
        if cur is not None and self.curve.findData(cur) >= 0:
            self.curve.setCurrentIndex(self.curve.findData(cur))
        self.curve_more.blockSignals(False)
        self.curve.blockSignals(False)

    def _checked(self) -> list[str]:
        return [self.curve_more.item(i).data(QtCore.Qt.UserRole) for i in range(self.curve_more.count())
                if self.curve_more.item(i).checkState() == QtCore.Qt.Checked]

    def derive(self, name, op, cutoff_hz=None) -> str | None:
        """对一条曲线做微分 / 积分 / 低通滤波，新曲线加进列表并勾上，返回新名字；算不了在状态栏说原因"""
        from freecad_addon.core import mbd_curves as MC

        cv = self.all_curves()
        if name not in cv:
            return None
        unit, y = cv[name]
        try:
            new, nu, v = MC.apply(op, name, unit, self.times(), y, cutoff_hz)
        except MC.CurveError as e:
            self.status.setText(T("这条曲线算不了：{}").format(T(str(e))))
            return None
        self.derived[new] = (nu, v)
        self._fill_curves(check={*self._checked(), new})
        self._draw()
        return new

    def drop_derived(self, name) -> bool:
        if name not in self.derived:
            return False
        del self.derived[name]
        self._fill_curves(check=set(self._checked()) - {name})
        self._draw()
        return True

    def show_fft(self, name):
        """FFT 幅值谱，单独一个窗口（横轴频率），标出峰值；返回峰值频率 Hz"""
        from freecad_addon.core import mbd_curves as MC

        unit, y = self.all_curves()[name]
        try:
            f, a, peak = MC.fft(self.times(), y)
        except MC.CurveError as e:
            self.status.setText(T("这条曲线算不了：{}").format(T(str(e))))
            return None
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure
        except Exception:  # noqa: BLE001 — 没有 matplotlib：只报峰值
            self.status.setText(T("{}：峰值频率 {} Hz").format(T(name), f"{peak:.4g}"))
            return peak
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(T("FFT 频谱：{}").format(T(name)))
        lay = QtWidgets.QVBoxLayout(dlg)
        fig = Figure(figsize=(6, 3.2), tight_layout=True)
        ax = fig.subplots()
        ax.plot(f, a)
        ia = max(range(1, len(a)), key=lambda i: a[i]) if len(a) > 1 else 0
        ax.plot([peak], [a[ia]], "o", color="#c0392b")
        ax.annotate(f"{peak:.4g} Hz", (peak, a[ia]), textcoords="offset points", xytext=(6, 4), fontsize=8)
        ax.set_xlabel(T("频率 / Hz"))
        ax.set_ylabel(T("幅值（{}）").format(unit))
        ax.grid(True, alpha=0.3)
        lay.addWidget(FigureCanvasQTAgg(fig))
        dlg.resize(640, 380)
        dlg.show()
        self.fft_dialog = dlg
        self.status.setText(T("{}：峰值频率 {} Hz").format(T(name), f"{peak:.4g}"))
        return peak

    def _curve_menu(self, pos):
        it = self.curve_more.itemAt(pos)
        if it is None or not self.times():
            return
        name = it.data(QtCore.Qt.UserRole)
        m = QtWidgets.QMenu(self)
        acts = {m.addAction(T("微分")): ("derivative", None), m.addAction(T("积分")): ("integral", None),
                m.addAction(T("低通滤波…")): ("lowpass", None), m.addAction(T("FFT 频谱")): ("fft", None)}
        if name in self.derived:
            m.addSeparator()
            acts[m.addAction(T("删除这条运算结果"))] = ("drop", None)
        a = m.exec_(self.curve_more.mapToGlobal(pos))
        if a is None:
            return
        op = acts[a][0]
        if op == "fft":
            self.show_fft(name)
        elif op == "drop":
            self.drop_derived(name)
        elif op == "lowpass":
            fc, ok = QtWidgets.QInputDialog.getDouble(self, T("低通滤波"), T("截止频率（Hz）："), 10.0, 1e-6, 1e9, 4)
            if ok:
                self.derive(name, "lowpass", fc)
        else:
            self.derive(name, op)

    def _pick_video(self):
        import FreeCADGui as Gui

        from freecad_addon.gui import mbd_elements as ME

        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, T("导出动画"), "", "MP4 (*.mp4)")
        if not path:
            return
        view = Gui.getDocument(self.doc.Name).ActiveView
        dlg = ME.VideoDialog(self, self.data["times_s"][-1] - self.data["times_s"][0], self.speed.currentData() or 1.0,
                             tuple(view.getSize()))
        if dlg.exec() and dlg.result_element:
            r = dlg.result_element
            try:
                self.export_video(path, r["fps"], r["speed"], r["size"], r["png_only"])
            except (ValueError, RuntimeError) as exc:
                self.status.setText(T(str(exc)))

    def export_video(self, path, fps=30, speed=None, size=None, png_only=False) -> dict:
        """当前视角逐帧截图 → MP4（找得到 ffmpeg 时）或 PNG 图片序列；返回 {"frames", "encoder", "path"}"""
        import shutil as _sh
        import tempfile
        from pathlib import Path

        import FreeCADGui as Gui

        from freecad_addon.core import mbd_video as MV

        if self.animator is None or self.data is None or self.animator.frames < 2:
            raise ValueError("先算出结果、能播放动画了才能导出")
        if self.timer.isActive():
            self.toggle_play()
        speed = speed or self.speed.currentData() or 1.0
        plan = MV.frame_plan(self.data["times_s"], fps, speed)
        view = Gui.getDocument(self.doc.Name).ActiveView
        w, h = size or tuple(view.getSize())
        out = Path(path)
        ff = None if png_only else MV.find_ffmpeg()
        avail = MV.encoders(ff) if ff else set()
        enc = MV.pick_encoder(avail)
        keep_png = png_only or enc is None
        frames_dir = out.with_suffix("") if keep_png else Path(tempfile.mkdtemp(prefix="wq_video_"))
        frames_dir.mkdir(parents=True, exist_ok=True)
        k0 = self.slider.value()
        app = QtWidgets.QApplication.instance()
        try:
            for i, k in enumerate(plan):
                self.show_frame(k)
                app.processEvents()
                view.saveImage(str(frames_dir / f"f_{i:05d}.png"), int(w), int(h), "Current")
                if i % 20 == 0:
                    self.status.setText(T("正在导出动画：{} / {} 帧").format(i + 1, len(plan)))
                    app.processEvents()
        finally:
            self.slider.setValue(k0)
            self.show_frame(k0)
        if keep_png:
            why = "" if png_only else T("（没找到 ffmpeg，只导出了图片；装问渠 CAD 安装包会带上 ffmpeg）")
            self.status.setText(T("已导出 {} 张图片：{}").format(len(plan), str(frames_dir)) + why)
            return {"frames": len(plan), "encoder": None, "path": str(frames_dir)}
        try:
            enc = MV.encode_any(ff, frames_dir, fps, out, avail)       # 第一个编不出来就换下一个
        finally:
            _sh.rmtree(frames_dir, ignore_errors=True)
        self.status.setText(T("已导出动画（{} 帧，{} fps，编码 {}）：{}").format(len(plan), fps, enc, str(out)))
        return {"frames": len(plan), "encoder": enc, "path": str(out)}

    def _pick_csv(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, T("导出曲线 CSV"), "", "CSV (*.csv)")
        if path:
            self.export_csv(path)

    def export_csv(self, path, names=None) -> list[str]:
        """正在画的曲线（下拉框选的 + 勾选的；都没有就全部）写成 CSV；返回写了哪几条"""
        from freecad_addon.core import mbd_curves as MC

        cv = self.all_curves()
        names = list(names) if names is not None else ([n for n in self.chosen_curves() if n in cv] or list(cv))
        MC.write_csv(path, self.times(), cv, names, T)
        self.status.setText(T("已导出 {} 条曲线：{}").format(len(names), str(path)))
        return names

    def chosen_curves(self) -> list[str]:
        """要画的曲线：下拉框选的那条 + 列表里勾选的（去重、保持顺序）"""
        names = [self.curve.currentData()] if self.curve.currentData() else []
        for i in range(self.curve_more.count()):
            it = self.curve_more.item(i)
            if it.checkState() == QtCore.Qt.Checked and it.data(QtCore.Qt.UserRole) not in names:
                names.append(it.data(QtCore.Qt.UserRole))
        return names

    def _draw(self):
        if self.plot is None or (self.data is None and not self.runs):
            return
        names = self.chosen_curves()
        if not names:
            return
        k = self.slider.value() if self.animator is not None else 0
        self.cursors = draw_curves(self.figure, self.times(), self.all_curves(), names, self.runs, self.compared_runs(), k)
        self.plot.setMinimumHeight(220 * max(1, len(self.figure.axes)))
        self.plot.draw_idle()

    # ---- 曲线多页、多窗口（0.7.6 第十一节④，对标 Adams 3.7）
    def _selection_changed(self):
        """下拉框、勾选变了：记进当前页，存进文档，重画"""
        if not getattr(self, "_paging", False) and self.pages:
            self.pages[self.page]["curves"] = self.chosen_curves()
            self._save_pages()
        self._draw()

    def new_page(self, name=None) -> int:
        """加一页（标签页），各页各选曲线；返回新页序号"""
        self.pages.append({"name": name or T("页 {}").format(len(self.pages) + 1), "curves": []})
        self.page_bar.addTab(self.pages[-1]["name"])
        self.page_bar.setCurrentIndex(len(self.pages) - 1)
        self._save_pages()
        return len(self.pages) - 1

    def switch_page(self, i) -> None:
        if not 0 <= i < len(self.pages):
            return
        self.page = i
        if self.page_bar.currentIndex() != i:
            self.page_bar.blockSignals(True)
            self.page_bar.setCurrentIndex(i)
            self.page_bar.blockSignals(False)
        self._apply_page()
        self._draw()

    def _apply_page(self):
        """当前页存的曲线 → 下拉框（第一条）+ 勾选（其余）；结果里没有的曲线跳过"""
        cv = self.all_curves()
        names = [n for n in self.pages[self.page]["curves"] if n in cv] if self.pages else []
        self._paging = True
        try:
            if names:                                   # 空页（新页、头一次算）：下拉框留着当前那条
                self.curve.blockSignals(True)
                self.curve.setCurrentIndex(self.curve.findData(names[0]))
                self.curve.blockSignals(False)
            self.curve_more.blockSignals(True)
            for i in range(self.curve_more.count()):
                it = self.curve_more.item(i)
                it.setCheckState(QtCore.Qt.Checked if it.data(QtCore.Qt.UserRole) in names[1:] else QtCore.Qt.Unchecked)
            self.curve_more.blockSignals(False)
            if self.pages and not names and self.curve.currentData():
                self.pages[self.page]["curves"] = self.chosen_curves()
        finally:
            self._paging = False

    def new_window(self, curves=None):
        """再开一个曲线窗口（独立的顶层窗口，自己选曲线，竖线跟动画走）"""
        w = CurveWindow(self, list(curves) if curves is not None else self.chosen_curves(), len(self.windows) + 1)
        self.windows.append(w)
        w.show()
        self._save_pages()
        return w

    def _window_closed(self, w):
        if w in self.windows and not getattr(self, "_closing", False):
            self.windows.remove(w)
            self._save_pages()

    def _save_pages(self):
        if self.study is None:
            return
        from freecad_addon.fc import mbd_doc as MD

        try:
            MD.save_curve_pages(self.study, self.pages, [w.curves() for w in self.windows])
        except Exception as exc:  # noqa: BLE001 — 存不进不耽误看曲线
            App.Console.PrintWarning(f"问渠动力学：曲线页没存进文档：{exc}\n")

    def _restore_pages(self):
        """打开文档：读回曲线页和窗口（结果在的时候窗口才开）"""
        from freecad_addon.fc import mbd_doc as MD

        for w in list(self.windows):
            self._closing = True
            w.close()
            self._closing = False
        self.windows = []
        pages, wins = MD.curve_pages(self.study) if self.study is not None else ([], [])
        self.pages = pages or [{"name": T("页 1"), "curves": []}]
        self.page = 0
        self.page_bar.blockSignals(True)
        while self.page_bar.count():
            self.page_bar.removeTab(0)
        for pg in self.pages:
            self.page_bar.addTab(pg["name"])
        self.page_bar.setCurrentIndex(0)
        self.page_bar.blockSignals(False)
        if self.all_curves():
            self._apply_page()
            for c in wins:
                w = CurveWindow(self, c, len(self.windows) + 1)
                self.windows.append(w)
                w.show()

    # ---- 历次结果（对标 Adams 3.9）
    def _run_settings(self) -> dict:
        from freecad_addon.fc import mbd_doc as MD

        st = MD.settings(self.study) if self.study is not None else {
            k: (self.model.get("analysis") or {}).get(k2) for k, k2 in (("analysis_type", "type"), ("end_time_s", "end_time_s"),
                                                                       ("output_steps", "output_steps"), ("integrator", "integrator"))}
        el = {x["id"]: json.dumps(x, sort_keys=True, ensure_ascii=False)
              for x in [*self.model.get("forces", []), *self.model.get("contacts", [])] if "id" in x}
        return {**st, "elements": el}

    def _record_run(self):
        from freecad_addon.core import mbd_runs as MR

        try:
            run = MR.make_run(self.runs, self._run_settings(), self.data, ST.curves(self.data))
        except Exception as exc:  # noqa: BLE001 — 存不进不耽误看结果
            App.Console.PrintWarning(f"问渠动力学：这次结果没记下来：{exc}\n")
            return
        self.runs = MR.add(self.runs, run)
        self._save_runs()
        self._fill_runs()

    def _save_runs(self):
        if self.study is None:
            return
        from freecad_addon.fc import mbd_doc as MD

        try:
            MD.save_runs(self.study, self.runs)
        except Exception as exc:  # noqa: BLE001
            App.Console.PrintWarning(f"问渠动力学：历次结果没存进文档：{exc}\n")

    def _fill_runs(self, check=()):
        import datetime

        self.runs_list.blockSignals(True)
        self.runs_list.clear()
        for r in reversed(self.runs):                       # 最新的在上
            when = datetime.datetime.fromtimestamp(r["when"], datetime.UTC).astimezone().strftime("%m-%d %H:%M")
            it = QtWidgets.QListWidgetItem(f"{T(r['name'])}（{when}）")
            it.setData(QtCore.Qt.UserRole, r["n"])
            it.setToolTip("\n".join(T(c) for c in r["changes"]) or T("和上一次设置一样（或是第一次）"))
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if r["n"] in check else QtCore.Qt.Unchecked)
            self.runs_list.addItem(it)
        self.runs_list.blockSignals(False)

    def compared_runs(self) -> list[dict]:
        ns = {self.runs_list.item(i).data(QtCore.Qt.UserRole) for i in range(self.runs_list.count())
              if self.runs_list.item(i).checkState() == QtCore.Qt.Checked}
        return [r for r in self.runs if r["n"] in ns]

    def compare_runs(self, ns) -> None:
        """勾上这几次（第 n 次），叠画"""
        self._fill_runs(check=set(ns))
        self._draw()

    def rename_run(self, n, name) -> bool:
        from freecad_addon.core import mbd_runs as MR

        keep = {r["n"] for r in self.compared_runs()}
        if not MR.rename(self.runs, n, name):
            return False
        self._save_runs()
        self._fill_runs(check=keep)
        self._draw()
        return True

    def drop_run(self, n) -> bool:
        from freecad_addon.core import mbd_runs as MR

        if not any(r["n"] == n for r in self.runs):
            return False
        keep = {r["n"] for r in self.compared_runs()} - {n}
        self.runs = MR.drop(self.runs, n)
        self._save_runs()
        self._fill_runs(check=keep)
        self._draw()
        return True

    def _runs_menu(self, pos):
        it = self.runs_list.itemAt(pos)
        if it is None:
            return
        n = it.data(QtCore.Qt.UserRole)
        m = QtWidgets.QMenu(self)
        ren, dele = m.addAction(T("改名…")), m.addAction(T("删除这次结果"))
        a = m.exec_(self.runs_list.mapToGlobal(pos))
        if a is ren:
            r = next(r for r in self.runs if r["n"] == n)
            name, ok = QtWidgets.QInputDialog.getText(self, T("改名"), T("这次结果的名字："), text=T(r["name"]))
            if ok:
                self.rename_run(n, name)
        elif a is dele:
            self.drop_run(n)

    def _move_cursor(self, t):
        for w in self.windows:
            w.move_cursor(t)
        for c in self.cursors:
            c.set_xdata([t, t])
        if self.cursors and self.plot is not None:
            self.plot.draw_idle()

    def show_frame(self, k):
        if self.animator is None:
            return None
        t = self.animator.apply(k)
        k = max(0, min(int(k), self.animator.frames - 1))
        if self.force_show is not None:
            self.force_show.apply(k)
        if self.elem_show is not None:
            self.elem_show.apply(k)
        if self.cam_follow is not None:
            self.cam_follow.apply(k)
        if self.trace_show is not None:
            self.trace_show.apply(k)
        self._follow_markers()
        self.time.setText(f"t = {t:.4g} s")
        self._move_cursor(t)
        return t

    # ---- 轨迹线、频闪图（对标 Adams 3.4、3.5）
    def resolved_traces(self, model=None) -> list[dict]:
        """文档里存的轨迹线 → [{"id", "body", "p0_mm"}]（零件在装配位置时算 p0）；对不上的跳过"""
        from freecad_addon.fc import mbd_doc as MD
        from freecad_addon.fc import mbd_markers as MM
        from freecad_addon.fc import mbd_pick as MP

        model = model or self.model
        if self.study is None or model is None or self.doc is None:
            return []
        grounded = MP.grounded_members(self.assembly)
        out = []
        for tr in MD.traces(self.study):
            try:
                if tr.get("marker"):
                    m = self.doc.getObject(tr["marker"])
                    if m is None:
                        continue
                    part, p = m.Part, MM.origin(m)
                else:
                    part = self.doc.getObject(tr["part"]) if tr.get("part") else None
                    p = (part.getGlobalPlacement() if part else App.Placement()).multVec(App.Vector(*tr["local"]))
                body = "ground" if part is None else MP.body_of(model, part.Name, grounded)
            except (ValueError, ReferenceError):
                continue
            out.append({"id": tr["id"], "body": body, "p0_mm": [p.x, p.y, p.z], "color": tr.get("color")})
        return out

    def add_trace(self, part_name=None, point_mm=None, marker=None) -> str:
        """加一条轨迹线：零件上一点（地面系、零件现在的位置）或一个标记点；返回 id"""
        from freecad_addon.fc import mbd_doc as MD

        if self.assembly is None:
            raise ValueError("先点“用当前文档的装配体”")
        self.study = MD.get_study(self.assembly)
        items = MD.traces(self.study)
        k = 1
        while any(t["id"] == f"trace{k}" for t in items):
            k += 1
        tid = f"trace{k}"
        if marker:
            items.append({"id": tid, "marker": marker})
        else:
            part = self.doc.getObject(part_name) if part_name else None
            loc = (part.getGlobalPlacement() if part else App.Placement()).inverse().multVec(App.Vector(*point_mm))
            items.append({"id": tid, "part": part_name, "local": [loc.x, loc.y, loc.z]})
        MD.save_traces(self.study, items)
        self._show_traces()
        return tid

    def _add_trace(self):
        from freecad_addon.fc import mbd_pick as MP

        try:
            (a,), _ = self._picked(1)
        except ValueError as exc:
            self.status.setText(T(str(exc)))
            return
        if a.get("marker"):
            self.add_trace(marker=a["marker"])
        else:
            member = next((x["member"] for x in MP.picks(self.assembly) if x["kind"] == "vertex"), None)
            self.add_trace(member, a["point_mm"])
        self.status.setText(T("加了轨迹线；算完或回放时画出来。"))

    def clear_traces(self):
        from freecad_addon.fc import mbd_doc as MD

        if self.study is not None:
            MD.save_traces(self.study, [])
        if self.trace_show is not None:
            self.trace_show.remove()
            self.trace_show = None

    def _show_traces(self):
        """有结果、有动画时把轨迹线画出来（零件要在装配位置：先放回去再算 p0）"""
        if self.trace_show is not None:
            self.trace_show.remove()
            self.trace_show = None
        if self.animator is None or self.data is None:
            return
        from freecad_addon.gui import mbd_viz

        k = self.slider.value()
        for bid, o in self.animator.objs.items():
            o.Placement = self.animator.orig[bid]
        self._follow_markers()
        trs = self.resolved_traces()
        self.show_frame(k)
        if trs:
            self.trace_show = mbd_viz.TraceShow(self.model, self.data, trs)
            self.trace_show.apply(k)

    def show_strobe(self, on) -> int:
        """频闪图开 / 关；返回画了几帧"""
        from freecad_addon.gui import mbd_viz

        if self.strobe_show is not None:
            self.strobe_show.remove()
            self.strobe_show = None
        if not on or self.animator is None:
            return 0
        frames = mbd_viz.strobe_frames(self.animator.frames, count=self.strobe_n.value())
        self.strobe_show = mbd_viz.StrobeShow(self.animator, self.doc, frames)
        return len(frames)

    def _follow_markers(self):
        """零件动了，标记点跟着摆（只改 Placement）"""
        if self.study is None:
            return
        from freecad_addon.fc import mbd_markers as MM

        try:
            MM.follow_all(self.study)
        except ReferenceError:
            pass

    def toggle_play(self):
        import time

        if self.timer.isActive():
            self.timer.stop()
            self.play.setText(T("播放"))
        else:
            if self.slider.value() >= self.animator.frames - 1:
                self.slider.setValue(0)
            self._t0 = (time.monotonic(), self.data["times_s"][self.slider.value()])
            self.timer.start()
            self.play.setText(T("暂停"))

    def _tick(self):
        """按真实时间 × 速度走（不是每次一帧）：转得快的机构慢放也看得清"""
        import bisect
        import time

        ts = self.data["times_s"]
        w0, s0 = self._t0
        target = s0 + (time.monotonic() - w0) * (self.speed.currentData() or 1.0)
        if target > ts[-1]:
            if self.loop.isChecked():
                self._t0 = (time.monotonic(), ts[0])
                self.slider.setValue(0)
            else:
                self.slider.setValue(len(ts) - 1)
                self.toggle_play()
            return
        k = max(0, bisect.bisect_right(ts, target) - 1)
        if k != self.slider.value():
            self.slider.setValue(k)

    def _fit(self):
        from freecad_addon.gui import mbd_viz

        mbd_viz.fit_view(list(self.animator.objs.values()) if self.animator is not None else ())

    def _set_follow(self):
        from freecad_addon.gui import mbd_viz

        bid = self.follow.currentData()
        self.cam_follow = mbd_viz.CameraFollow(self.data, bid) if bid and self.data else None
        if self.cam_follow is not None:
            self.cam_follow.apply(self.slider.value())

    def show_arrows(self, on) -> bool:
        from freecad_addon.gui import mbd_viz

        if self.force_show is not None:
            self.force_show.remove()
            self.force_show = None
        if on and self.data is not None and self.animator is not None and self.data.get("joints"):
            self.force_show = mbd_viz.ForceArrows(self.model, self.data)
            self.force_show.apply(self.slider.value())
        return self.force_show is not None

    # ------------------------------------------------------------ 振型动画（0.7.6 第十一节③，对标 Adams 2.5）
    def mode_scale(self) -> float:
        try:
            a = float(self.mode_amp.text())
        except ValueError as exc:
            raise ValueError(T("振型幅值要是数字")) from exc
        if not a > 0:
            raise ValueError(T("振型幅值要大于 0"))
        return a

    def play_mode(self, i) -> bool:
        """点线性化结果的第 i 阶：零件在工作点附近按该阶振型来回摆（幅值 × sin），直到点“停止”或换一阶"""
        lin = (self.data or {}).get("linear")
        if not lin or self.animator is None or not 0 <= i < len(lin["modes"]):
            return False
        try:
            self.mode_scale()
        except ValueError as exc:
            self.status.setText(str(exc))
            return False
        if self.timer.isActive():
            self.toggle_play()
        self.mode_index, self.mode_phase = i, 0.0
        m = lin["modes"][i]
        self.status.setText(T("振型动画：第 {} 阶，{:.4g} Hz").format(i + 1, m["frequency_hz"]))
        self.mode_timer.start(40)
        return True

    def show_mode(self, i, phase) -> None:
        """第 i 阶振型摆到相位 phase（rad）的位置：工作点 + 幅值·sin(phase)·振型"""
        m = self.data["linear"]["modes"][i]
        self.animator.apply_mode(m["shape"], self.mode_scale() * math.sin(phase))
        if self.doc is not None:
            self.doc.recompute()

    def _mode_tick(self):
        if self.mode_index is None or self.animator is None:
            self.mode_timer.stop()
            return
        self.mode_phase = (self.mode_phase + 2 * math.pi / 40) % (2 * math.pi)
        try:
            self.show_mode(self.mode_index, self.mode_phase)
        except ValueError as exc:
            self.status.setText(str(exc))
            self.stop_mode()

    def stop_mode(self):
        """停下振型动画，零件回到工作点"""
        if self.mode_timer.isActive():
            self.mode_timer.stop()
        if self.mode_index is not None and self.animator is not None:
            self.animator.apply_mode({}, 0.0)
        self.mode_index = None

    def restore(self):
        self.stop_mode()
        if self.timer.isActive():
            self.toggle_play()
        if self.force_show is not None:
            self.force_show.remove()
            self.force_show = None
            self.arrows.blockSignals(True)
            self.arrows.setChecked(False)
            self.arrows.blockSignals(False)
        self.cam_follow = None
        if self.elem_show is not None:
            self.elem_show.remove()
            self.elem_show = None
        if self.trace_show is not None:
            self.trace_show.remove()
            self.trace_show = None
        if self.strobe_show is not None:
            self.strobe_show.remove()
            self.strobe_show = None
            self.strobe.blockSignals(True)
            self.strobe.setChecked(False)
            self.strobe.blockSignals(False)
        for o in self._hidden:                            # 静止时的弹簧、力图形放回来
            try:
                o.ViewObject.Visibility = True
            except (ReferenceError, AttributeError):
                pass
        self._hidden = []
        if self.animator is not None:
            try:
                self.animator.restore()
                self._follow_markers()
            except ReferenceError:                        # 文档已经关了：零件不在了，不用复位
                self.animator = None
            self.time.setText("t = —")

    def _pick_report_dir(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, T("报告存到哪个文件夹"))
        if d:
            self.write_report(d)

    def write_report(self, out_dir, use_ai=None, lang=None):
        """结果 → 正式报告（Word，有 LibreOffice 时另出 PDF）与出处账、改版记录（ADR-0102 第 1 步）；
        勾了“用 AI 起草”就让 AI 写解释段落（数字仍由程序填，不合规的段落退回）"""
        if self.data is None:
            return None
        from assist import mbd_edition

        try:
            mbd_edition.gate(feature="正式报告")
        except mbd_edition.NeedsPro as exc:
            self.status.setText(str(exc))
            return None
        ai = self.use_ai.isChecked() if use_ai is None else use_ai
        client = None
        if ai and self.client_factory:
            client = self._ai_client("AI 解释")
            if client is None:
                return None
        try:
            got = ST.write_report(self.model, self.data, out_dir, client=client, lang=lang, snapshots=self._snapshots(out_dir))
        except Exception as exc:  # noqa: BLE001 — 交给界面显示
            self.status.setText(f"报告没写成：{exc}")
            return None
        rej = got["explanation"]["rejected"]
        self.status.setText(f"报告写到 {got['pdf'] or got['docx']}（草稿，须工程师审核）"
                            + (f"；AI 有 {len(rej)} 段不合规，已退回" if rej else ""))
        return got

    def _snapshots(self, out_dir):
        """报告里的动画截图（对标 Adams 后处理报告，细则-0.7.6 第十三节 3）：开头、中间、结尾三帧的三维画面；
        没有界面、没有动画时不截"""
        from pathlib import Path

        import FreeCADGui as Gui

        if self.animator is None or self.data is None or self.doc is None:
            return None
        try:
            view = Gui.getDocument(self.doc.Name).ActiveView
        except Exception:  # noqa: BLE001 — 没有三维视图（命令行）就不截
            return None
        n = self.animator.frames
        ks = sorted({0, n // 2, n - 1})
        k0 = self.slider.value()
        app = QtWidgets.QApplication.instance()
        out = []
        d = Path(out_dir) / "snapshots"
        d.mkdir(parents=True, exist_ok=True)
        try:
            for k in ks:
                self.show_frame(k)
                app.processEvents()
                path = d / f"frame_{k:05d}.png"
                view.saveImage(str(path), 800, 600, "Current")
                if path.is_file():
                    out.append((path, k))
        finally:
            self.slider.setValue(k0)
            self.show_frame(k0)
        return out or None

    def _hide_static(self):
        """动画时弹簧、力由 ElementShow 跟着零件画，模型树里静止的图形先藏起来（复位时放回）"""
        from freecad_addon.fc import mbd_doc as MD

        for o in MD.elements(self.study) if self.study is not None else []:
            vo = getattr(o, "ViewObject", None)
            if vo is not None and vo.Visibility and o.ElementType in ("spring_damper", "force", "joint", "torque",
                                                                      "rotational_spring_damper", "bushing", "field", "beam"):
                vo.Visibility = False
                self._hidden.append(o)

    def closeEvent(self, ev):
        self._closing = True                               # 面板关了，窗口跟着关，但文档里记着（重开还原）
        for w in list(self.windows):
            w.close()
        self._closing = False
        self.restore()
        if self._observer is not None:
            App.removeDocumentObserver(self._observer)
            self._observer = None
        if self in _CURRENT:
            _CURRENT.remove(self)
        super().closeEvent(ev)
