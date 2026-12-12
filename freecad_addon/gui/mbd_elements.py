"""装配体多体动力学面板里加力元和测量的对话框（问渠 CAD 0.7.2，对标 Adams：选点建弹簧、力、测量，函数编辑器）。

对话框只生成 mbd-model/1 的 forces / measures 条目（构件用模型里的 id、点用地面系 mm），不改 FreeCAD 文档。"""

from __future__ import annotations

import itertools
import json
import math

from PySide import QtCore, QtWidgets

from assist.i18n import tr as T

TEMPLATES = [
    ("STEP(time, 0, 0, 0.1, 100)", "斜坡：0 到 0.1 s 从 0 平滑升到 100"),
    ("100*sin(2*pi*time)", "正弦：幅值 100、频率 1 Hz"),
    ("STEP(time, 0.2, 0, 0.25, 100) - STEP(time, 0.5, 0, 0.55, 100)", "脉冲：0.2–0.55 s 之间为 100，两端平滑"),
    ("STEP(time, 0.5, 0, 0.501, 100)", "近似阶跃：0.5 s 处 1 ms 内从 0 升到 100"),
    ("STEP({m}, 0, -200, 5, 0)", "随测量量变：测量值 5 以上为 0，降到 0 时平滑升到 −200（如冲头接触工件）"),
    ("IF(time - 0.5, 100, 100, 0)", "开关（IF）：0.5 s 之前为 100，之后为 0——按第一个式子的正负（负、零、正）取后面三个之一"),
    ("IF({m} - 5, -200, 0, 0)", "开关随测量量（IF）：测量值小于 5 时为 −200，否则为 0"),
]


# 导入的曲线（0.7.6，对标 Adams 1.16）：曲线 id → 样条；面板打开文档、导入曲线时更新，函数编辑器和力的对话框用它检查 SPLINE(名, x)
CURVES: dict = {}


def set_curves(curve_list) -> None:
    from analysis.mbd.dae.expr import ExprError, Spline

    CURVES.clear()
    for c in curve_list or []:
        try:
            CURVES[c["id"]] = Spline(c["x"], c["y"], c.get("method", "cubic"))
        except (ExprError, KeyError, ValueError):
            continue


def _fmt(p):
    return f"({p[0]:.4g}, {p[1]:.4g}, {p[2]:.4g})"


class FunctionEditor(QtWidgets.QDialog):
    """函数编辑器（对标 Adams Function Builder，对标表 1.15）：模板、可用变量、表达式检查、按分析时长画预览"""

    def __init__(self, parent=None, text="", t_end=1.0, variables=(), unit="", initial=None):
        super().__init__(parent)
        self.setWindowTitle(T("函数编辑器"))
        self.variables, self.t_end, self.unit = list(variables), float(t_end), unit
        lay = QtWidgets.QVBoxLayout(self)
        self.edit = QtWidgets.QLineEdit(text)
        self.tpl = QtWidgets.QComboBox()
        self.tpl.addItem(T("选一个模板…"), None)
        for src, label in TEMPLATES:
            if "{m}" in src and not self.variables:
                continue
            self.tpl.addItem(T(label), src.replace("{m}", self.variables[0] if self.variables else ""))
        for cid in CURVES:
            self.tpl.addItem(T("导入的曲线 {}：随时间取值").format(cid), f"SPLINE({cid}, time)")
        info = QtWidgets.QLabel(T("可用：time（s）、") + ("、".join(self.variables) + T("（测量量）、") if self.variables else "")
                                + "sin cos tan exp log sqrt abs sign min max atan2、STEP STEP5 HAVSIN IMPACT IF、pi"
                                + (T("；导入的曲线：{}（写成 SPLINE(名, x)）").format("、".join(CURVES)) if CURVES else ""))
        info.setWordWrap(True)
        self.check = QtWidgets.QLabel("")
        self.check.setWordWrap(True)
        lay.addWidget(self.tpl)
        lay.addWidget(self.edit)
        lay.addWidget(info)
        self.plot = self._canvas()
        if self.plot is not None:
            lay.addWidget(self.plot)
        lay.addWidget(self.check)
        self.v0 = None
        if initial is not None:                                  # 加速度驱动（ADR-0186）：t = 0 的速度
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel(T("初速度（t = 0，°/s 或 mm/s）")))
            self.v0 = QtWidgets.QLineEdit(f"{float(initial):.6g}")
            row.addWidget(self.v0, 1)
            lay.addLayout(row)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.tpl.currentIndexChanged.connect(lambda *_: self._use_template())
        self.edit.textChanged.connect(lambda *_: self.preview())
        self.resize(560, 420)
        self.preview()

    def _canvas(self):
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
            from matplotlib.figure import Figure
        except Exception:  # noqa: BLE001 — 没有 matplotlib 时不画预览
            return None
        self.figure = Figure(figsize=(4, 2), tight_layout=True)
        c = FigureCanvasQTAgg(self.figure)
        c.setMinimumHeight(180)
        return c

    def _use_template(self):
        src = self.tpl.currentData()
        if src:
            self.edit.setText(src)

    def compiled(self):
        from analysis.mbd.dae.expr import Expr

        return Expr(self.edit.text().strip(), self.variables, CURVES)

    def preview(self) -> bool:
        """检查表达式；只含 time 时按 0 … 分析时长画 200 点"""
        src = self.edit.text().strip()
        if not src:
            self.check.setText(T("先写表达式或选模板"))
            return False
        try:
            e = self.compiled()
        except Exception as exc:  # noqa: BLE001 — 表达式错，显示原因
            self.check.setText(T("表达式有错：") + str(exc))
            return False
        if e.uses_vars:
            self.check.setText(T("表达式没错。用到了测量量，值要算的时候才知道，不能预先画曲线"))
            if self.plot is not None:
                self.figure.clear()
                self.plot.draw_idle()
            return True
        ts = [self.t_end * k / 199 for k in range(200)]
        try:
            ys = [e.jet(t)[0] for t in ts]
        except Exception as exc:  # noqa: BLE001
            self.check.setText(T("表达式算不出：") + str(exc))
            return False
        bad = [t for t, y in zip(ts, ys, strict=True) if not math.isfinite(y)]
        self.check.setText(T("表达式没错") + (T("；有些时刻算出来不是有限数") if bad else "") +
                           f"：t = 0 时 {ys[0]:.6g}，t = {self.t_end:g} s 时 {ys[-1]:.6g}")
        if self.plot is not None:
            self.figure.clear()
            ax = self.figure.add_subplot(111)
            ax.plot(ts, ys)
            ax.set_xlabel("t / s")
            ax.set_ylabel(self.unit)
            ax.grid(True, alpha=0.3)
            self.plot.draw_idle()
        return not bad

    def _accept(self):
        if self.v0 is not None:
            try:
                float(self.v0.text())
            except ValueError:
                self.check.setText(T("初速度要是数字"))
                return
        if self.preview():
            self.accept()

    def initial_velocity(self) -> float:
        return float(self.v0.text()) if self.v0 is not None else 0.0

    def text(self) -> str:
        return self.edit.text().strip()


def _num(w, name, lo=None):
    try:
        v = float(w.text())
    except ValueError as exc:
        raise ValueError(f"{name}要是数字") from exc
    if lo is not None and v < lo:
        raise ValueError(f"{name}不能小于 {lo:g}")
    return v


class _Form(QtWidgets.QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(T(title))
        self.lay = QtWidgets.QVBoxLayout(self)
        self.form = QtWidgets.QFormLayout()
        self.lay.addLayout(self.form)
        self.err = QtWidgets.QLabel("")
        self.err.setWordWrap(True)
        self.lay.addWidget(self.err)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        self.lay.addWidget(bb)
        self.result_element = None

    def row(self, label, w):
        self.form.addRow(T(label), w)
        return w

    def _ok(self):
        try:
            self.result_element = self.build()
        except ValueError as exc:
            self.err.setText(T(str(exc)))
            return
        self.accept()


class SpringDialog(_Form):
    """弹簧阻尼（对标表 1.11）：两点、刚度、阻尼、自由长度（缺省 = 现在两点距离）、预载"""

    def __init__(self, parent, eid, a, b, values=None):
        super().__init__(parent, "加弹簧阻尼" if values is None else "改弹簧阻尼")
        self.eid, self.a, self.b = eid, a, b
        L = math.dist(a["point_mm"], b["point_mm"])
        self.row("端点 i", QtWidgets.QLabel(f"{a['name']} {_fmt(a['point_mm'])} mm"))
        self.row("端点 j", QtWidgets.QLabel(f"{b['name']} {_fmt(b['point_mm'])} mm"))
        self.row("现在长度", QtWidgets.QLabel(f"{L:.6g} mm"))
        self.k = self.row("刚度 N/mm", QtWidgets.QLineEdit("10"))
        self.c = self.row("阻尼 N·s/mm", QtWidgets.QLineEdit("0"))
        self.L0 = self.row("自由长度 mm", QtWidgets.QLineEdit(f"{L:.6g}"))
        self.F0 = self.row("预载 N", QtWidgets.QLineEdit("0"))
        for w, k in ((self.k, "stiffness_n_per_mm"), (self.c, "damping_n_s_per_mm"), (self.L0, "free_length_mm"), (self.F0, "preload_n")):
            if values and k in values:
                w.setText(f"{values[k]:.6g}")

    def build(self):
        return {"id": self.eid, "type": "spring_damper", "body_i": self.a["body"], "point_i_mm": self.a["point_mm"],
                "body_j": self.b["body"], "point_j_mm": self.b["point_mm"],
                "stiffness_n_per_mm": _num(self.k, "刚度", 0.0), "damping_n_s_per_mm": _num(self.c, "阻尼", 0.0),
                "free_length_mm": _num(self.L0, "自由长度", 0.0), "preload_n": _num(self.F0, "预载")}


class ForceDialog(_Form):
    """力 / 力矩（对标表 1.10）：作用点、方向（选中的边或 x/y/z）、大小（数或函数，函数编辑器）；
    方向在地面系里不变，或随零件转（0.7.6，模型文件 frame = body）。kind = "torque" 时是力矩：方向是转轴（右手定则）"""

    def __init__(self, parent, eid, at, direction=None, t_end=1.0, variables=(), magnitude=None, kind="force",
                 body_fixed=False, parts=(), ref_part=None):
        torque = kind == "torque"
        super().__init__(parent, ("加力矩" if magnitude is None else "改力矩") if torque else ("加力" if magnitude is None else "改力"))
        self.eid, self.at, self.t_end, self.variables, self.kind = eid, at, t_end, list(variables), kind
        self.row("零件" if torque else "作用点", QtWidgets.QLabel(f"{at['name']} {_fmt(at['point_mm'])} mm"))
        d = direction or [0.0, 0.0, -1.0]
        box = QtWidgets.QHBoxLayout()
        self.dx, self.dy, self.dz = (QtWidgets.QLineEdit(f"{v:.6g}") for v in d)
        for w in (self.dx, self.dy, self.dz):
            box.addWidget(w)
        wrap = QtWidgets.QWidget()
        wrap.setLayout(box)
        self.row("转轴方向 x y z（右手定则）" if torque else "方向 x y z（地面系）", wrap)
        # 方向跟着谁转（ADR-0204，对标 Adams 力的参考坐标系）：地面 / 受力零件（frame: body）/ 别的零件（ref_body）
        self.follow = QtWidgets.QComboBox()
        self.follow.addItem(T("地面（方向不变）"), "ground")
        self.follow.addItem(T("受力零件（跟着它转）"), "body")
        for name, label in parts:
            if name != at.get("part"):
                self.follow.addItem(T("零件 {}（跟着它转）").format(label), name)
        k = self.follow.findData(ref_part) if ref_part else self.follow.findData("body" if body_fixed else "ground")
        self.follow.setCurrentIndex(max(0, k))
        self.follow.setToolTip(T("力的方向跟着谁转：上面填的是装配好时的方向；选别的零件时，方向跟着那个零件转"
                                 "（例：转盘上滑块受的径向力跟着转盘转）"))
        self.row("方向跟着谁转", self.follow)
        mrow = QtWidgets.QHBoxLayout()
        self.mag = QtWidgets.QLineEdit(("10" if torque else "100") if magnitude is None else str(magnitude))
        fbtn = QtWidgets.QPushButton(T("函数…"))
        fbtn.clicked.connect(lambda *_: self.edit_function())
        mrow.addWidget(self.mag, 1)
        mrow.addWidget(fbtn)
        wrap2 = QtWidgets.QWidget()
        wrap2.setLayout(mrow)
        self.row("大小 N·m（数或函数）" if torque else "大小 N（数或函数）", wrap2)

    def edit_function(self):
        dlg = FunctionEditor(self, self.mag.text(), self.t_end, self.variables, "N·m" if self.kind == "torque" else "N")
        if dlg.exec():
            self.mag.setText(dlg.text())

    def build(self):
        d = [_num(w, "方向") for w in (self.dx, self.dy, self.dz)]
        n = math.sqrt(sum(x * x for x in d))
        if n < 1e-12:
            raise ValueError("方向不能是零向量")
        d = [x / n for x in d]
        src = self.mag.text().strip()
        try:
            v = float(src)
            comps = [v * x for x in d]
        except ValueError:
            from analysis.mbd.dae.expr import Expr

            try:
                Expr(src, self.variables, CURVES)
            except Exception as exc:
                raise ValueError(f"大小的表达式有错：{exc}") from exc
            comps = [0.0 if abs(x) < 1e-15 else f"({src})*({x:.12g})" for x in d]
        f = self.follow.currentData()
        frame = "body" if f == "body" else "ground"
        ref = {} if f in ("ground", "body") else {"ref_part": f}
        if self.kind == "torque":
            return {"id": self.eid, "type": "torque", "body": self.at["body"], "point_mm": self.at["point_mm"], "frame": frame,
                    "tx_n_m": comps[0], "ty_n_m": comps[1], "tz_n_m": comps[2], **ref}
        return {"id": self.eid, "type": "force", "body": self.at["body"], "point_mm": self.at["point_mm"], "frame": frame,
                "fx_n": comps[0], "fy_n": comps[1], "fz_n": comps[2], **ref}


class ContactDialog(_Form):
    """接触（对标表 1.13，Adams Impact）：两个零件、刚度、力指数、最大阻尼、阻尼加满的穿透深度、摩擦系数。
    缺省值取 Adams 的缺省（刚度 1e5 N/mm、指数 2.2、阻尼 10 N·s/mm、穿透 0.1 mm）"""

    def __init__(self, parent, eid, part_i, part_j, values=None):
        super().__init__(parent, "加接触" if values is None else "改接触")
        self.eid, self.pi, self.pj = eid, part_i, part_j
        self.row("零件 i", QtWidgets.QLabel(part_i.Label if part_i is not None else T("机架")))
        self.row("零件 j", QtWidgets.QLabel(part_j.Label if part_j is not None else T("机架")))
        v = values or {}
        self.k = self.row("刚度 N/mm^指数", QtWidgets.QLineEdit(f"{v.get('stiffness_n_per_mm', 1e5):.6g}"))
        self.e = self.row("力指数", QtWidgets.QLineEdit(f"{v.get('exponent', 2.2):.6g}"))
        self.c = self.row("最大阻尼 N·s/mm", QtWidgets.QLineEdit(f"{v.get('damping_n_s_per_mm', 10):.6g}"))
        self.d = self.row("阻尼加满的穿透深度 mm", QtWidgets.QLineEdit(f"{v.get('penetration_mm', 0.1):.6g}"))
        self.mu = self.row("摩擦系数（0 = 不计）", QtWidgets.QLineEdit(f"{v.get('friction', 0):.6g}"))

    def build(self):
        k, e = _num(self.k, "刚度", 0.0), _num(self.e, "力指数", 1.0)
        if k <= 0:
            raise ValueError("刚度要大于 0")
        d = _num(self.d, "穿透深度", 0.0)
        if d <= 0:
            raise ValueError("穿透深度要大于 0")
        return {"id": self.eid, "type": "contact", "part_i": self.pi, "part_j": self.pj, "stiffness_n_per_mm": k,
                "exponent": e, "damping_n_s_per_mm": _num(self.c, "阻尼", 0.0), "penetration_mm": d,
                "friction": _num(self.mu, "摩擦系数", 0.0)}


BUSHING_ROWS = (("stiffness_n_per_mm", "平移刚度 N/mm（x y z）", "平移刚度", 1000.0),
                ("damping_n_s_per_mm", "平移阻尼 N·s/mm（x y z）", "平移阻尼", 0.0),
                ("rot_stiffness_n_m_per_deg", "转动刚度 N·m/°（x y z）", "转动刚度", 10.0),
                ("rot_damping_n_m_s_per_deg", "转动阻尼 N·m·s/°（x y z）", "转动阻尼", 0.0),
                ("preload_n", "预载力 N（x y z）", "预载力", 0.0), ("preload_n_m", "预载力矩 N·m（x y z）", "预载力矩", 0.0))


class BushingDialog(_Form):
    """衬套（问渠 CAD 0.7.6，对标 Adams 1.12 Bushing）：零件 j（选的点所在零件）通过一点和零件 i（缺省机架）相连，
    六个方向的刚度、阻尼、预载，分量沿装配好时的地面坐标轴（模型文件 bushing，schema 已有）"""

    def __init__(self, parent, eid, at, bodies, values=None):
        super().__init__(parent, "加衬套" if values is None else "改衬套")
        self.eid, self.at = eid, at
        v = values or {}
        self.row("位置（零件 j）", QtWidgets.QLabel(f"{at['name']} {_fmt(at['point_mm'])} mm"))
        self.other = QtWidgets.QComboBox()
        self.other.addItem(T("机架"), "ground")
        for bid, label in bodies:
            if bid != at["body"]:
                self.other.addItem(label, bid)
        k = self.other.findData(v.get("body_i", "ground"))
        self.other.setCurrentIndex(max(0, k))
        self.other.setEnabled(values is None)
        self.row("连到零件 i", self.other)
        self.edits = {}
        for key, label, _name, d in BUSHING_ROWS:
            box = QtWidgets.QHBoxLayout()
            ws = [QtWidgets.QLineEdit(f"{x:.6g}") for x in v.get(key, [d, d, d])]
            for w in ws:
                w.setMaximumWidth(75)                                   # 三格并排，英文标签长也不超 600 px
                box.addWidget(w)
            box.setContentsMargins(0, 0, 0, 0)
            wrap = QtWidgets.QWidget()
            wrap.setLayout(box)
            self.row(label, wrap)
            self.edits[key] = ws
        hint = QtWidgets.QLabel(T("分量沿装配好时的地面坐标轴；力 = −刚度 × 位移 − 阻尼 × 速度 + 预载，转动按小转角。"
                                  "三个方向可以不同（如发动机悬置）"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)

    def build(self):
        out = {"id": self.eid, "type": "bushing", "body_i": self.other.currentData(), "body_j": self.at["body"],
               "point_mm": list(self.at["point_mm"])}
        for key, _label, name, _d in BUSHING_ROWS:
            lo = None if key.startswith("preload") else 0.0
            out[key] = [_num(w, name, lo) for w in self.edits[key]]
        if not any(out["stiffness_n_per_mm"]) and not any(out["rot_stiffness_n_m_per_deg"]):
            raise ValueError("刚度不能全是 0")
        return out


FIELD_DOFS = ("x", "y", "z", "θx", "θy", "θz")


def _matrix_table(m):
    t = QtWidgets.QTableWidget(6, 6)
    t.setHorizontalHeaderLabels(list(FIELD_DOFS))
    t.setVerticalHeaderLabels(["Fx", "Fy", "Fz", "Tx", "Ty", "Tz"])
    for r in range(6):
        t.setColumnWidth(r, 70)
        for c in range(6):
            t.setItem(r, c, QtWidgets.QTableWidgetItem(f"{float(m[r][c]):.6g}"))
    t.setMinimumHeight(215)
    t.setMinimumWidth(500)
    return t


def _read_matrix(t, name):
    out = []
    for r in range(6):
        row = []
        for c in range(6):
            it = t.item(r, c)
            try:
                row.append(float(it.text() if it is not None else 0))
            except ValueError as exc:
                raise ValueError(f"{name}第 {r + 1} 行第 {c + 1} 列要是数字") from exc
        out.append(row)
    return out


def _six(values, name):
    box = QtWidgets.QHBoxLayout()
    ws = [QtWidgets.QLineEdit(f"{float(x):.6g}") for x in values]
    for w in ws:
        w.setMaximumWidth(62)
        box.addWidget(w)
    box.setContentsMargins(0, 0, 0, 0)
    wrap = QtWidgets.QWidget()
    wrap.setLayout(box)
    return wrap, ws


class FieldDialog(_Form):
    """场力（ADR-0221，对标 Adams 1.12 FIELD）：零件 j（选的点所在零件）通过一点和零件 i（缺省机架）相连，
    6×6 刚度、阻尼矩阵（方向之间可以耦合），预载、零力位置；衬套是只填对角的特例"""

    def __init__(self, parent, eid, at, bodies, values=None):
        super().__init__(parent, "加场力" if values is None else "改场力")
        self.form.setRowWrapPolicy(QtWidgets.QFormLayout.WrapAllRows)         # 标签在上一行：六格一排 + 英文长标签也不超 640 px
        self.eid, self.at = eid, at
        v = values or {}
        self.row("位置（零件 j）", QtWidgets.QLabel(f"{at['name']} {_fmt(at['point_mm'])} mm"))
        self.other = QtWidgets.QComboBox()
        self.other.addItem(T("机架"), "ground")
        for bid, label in bodies:
            if bid != at["body"]:
                self.other.addItem(label, bid)
        self.other.setCurrentIndex(max(0, self.other.findData(v.get("body_i", "ground"))))
        self.other.setEnabled(values is None)
        self.row("连到零件 i", self.other)
        k0 = v.get("stiffness_matrix") or [[(1000.0 if r < 3 else 10.0) if r == c else 0.0 for c in range(6)] for r in range(6)]
        c0 = v.get("damping_matrix") or [[0.0] * 6 for _ in range(6)]
        tabs = QtWidgets.QTabWidget()
        self.K, self.C = _matrix_table(k0), _matrix_table(c0)
        tabs.addTab(self.K, T("刚度矩阵"))
        tabs.addTab(self.C, T("阻尼矩阵"))
        self.form.addRow(tabs)
        units = QtWidgets.QLabel(T("刚度：前三列 N/mm（力）、N·m/mm（力矩）；后三列 N/°、N·m/°。阻尼同上再乘 s。"
                                   "第 r 行第 c 列 = 第 c 个位移变一个单位时第 r 个力的变化"))
        units.setWordWrap(True)
        units.setMaximumWidth(500)
        self.form.addRow(units)
        w, self.pre = _six(v.get("preload") or [0] * 6, "预载")
        self.row("预载 Fx Fy Fz（N）Tx Ty Tz（N·m）", w)
        w, self.ref = _six(v.get("reference") or [0] * 6, "零力位置")
        self.row("零力位置 x y z（mm）θx θy θz（°）", w)
        hint = QtWidgets.QLabel(T("分量沿装配好时的地面坐标轴；力 = −K（位移 − 零力位置）− C × 速度 + 预载，转动按小转角。"
                                  "刚度矩阵一般对称（不对称时力会做功，结果里会提示）"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(500)
        self.form.addRow(hint)

    def build(self):
        K = _read_matrix(self.K, "刚度矩阵")
        if not any(any(r) for r in K):
            raise ValueError("刚度矩阵不能全是 0")
        out = {"id": self.eid, "type": "field", "body_i": self.other.currentData(), "body_j": self.at["body"],
               "point_mm": list(self.at["point_mm"]), "stiffness_matrix": K}
        C = _read_matrix(self.C, "阻尼矩阵")
        if any(any(r) for r in C):
            out["damping_matrix"] = C
        pre = [_num(w, "预载") for w in self.pre]
        ref = [_num(w, "零力位置") for w in self.ref]
        if any(pre):
            out["preload"] = pre
        if any(ref):
            out["reference"] = ref
        return out


# 材料（E、G，MPa）：缺省钢；截面：矩形 b × h（b 沿截面 y 轴、h 沿 z 轴）、实心圆、圆管
BEAM_MATERIALS = (("钢", 210000.0, 80769.0), ("铝合金", 70000.0, 26300.0), ("自己填", None, None))
BEAM_SECTIONS = (("rect", "矩形 b × h"), ("circle", "实心圆 d"), ("tube", "圆管 d × 壁厚 t"))


def beam_section(kind, b=0.0, h=0.0, d=0.0, t=0.0):
    """截面 → 面积 mm²、惯性矩 Iyy（绕 y，z 向弯曲）、Izz（绕 z，y 向弯曲）、扭转常数 J（mm⁴）。
    矩形的扭转常数用 Roark 近似 J = a·c³·(1/3 − 0.21·c/a·(1 − c⁴/(12a⁴)))，a ≥ c（误差 < 0.5 %）"""
    if kind == "rect":
        if b <= 0 or h <= 0:
            raise ValueError("矩形截面的 b、h 要大于 0")
        a, c = max(b, h), min(b, h)
        J = a * c ** 3 * (1 / 3 - 0.21 * c / a * (1 - c ** 4 / (12 * a ** 4)))
        return {"area_mm2": b * h, "iyy_mm4": b * h ** 3 / 12, "izz_mm4": h * b ** 3 / 12, "ixx_mm4": J}
    if kind == "circle":
        if d <= 0:
            raise ValueError("圆截面的直径要大于 0")
        i = math.pi * d ** 4 / 64
        return {"area_mm2": math.pi * d * d / 4, "iyy_mm4": i, "izz_mm4": i, "ixx_mm4": 2 * i}
    if kind == "tube":
        di = d - 2 * t
        if d <= 0 or t <= 0 or di < 0:
            raise ValueError("圆管的外径、壁厚要大于 0，壁厚不超过外径的一半")
        i = math.pi * (d ** 4 - di ** 4) / 64
        return {"area_mm2": math.pi * (d * d - di * di) / 4, "iyy_mm4": i, "izz_mm4": i, "ixx_mm4": 2 * i}
    raise ValueError(f"不认识的截面 {kind}")


def default_y_axis(a, b):
    """梁轴 a→b，截面 y 轴缺省取与梁轴垂直、尽量靠近地面 z 的方向（竖直的梁取 x）"""
    ax = [b[k] - a[k] for k in range(3)]
    n = math.sqrt(sum(x * x for x in ax)) or 1.0
    ax = [x / n for x in ax]
    ref = [0.0, 0.0, 1.0] if abs(ax[2]) < 0.9 else [1.0, 0.0, 0.0]
    dot = sum(ref[k] * ax[k] for k in range(3))
    y = [ref[k] - dot * ax[k] for k in range(3)]
    m = math.sqrt(sum(x * x for x in y))
    return [x / m for x in y]


class BeamDialog(_Form):
    """梁（对标 Adams 1.12 BEAM；模型文件 beam 早就有，ADR-0221 进界面）：两端点（各在一个零件或机架上）、材料、截面
    （矩形 / 实心圆 / 圆管，程序算面积、惯性矩、扭转常数）、截面 y 轴方向、阻尼比"""

    def __init__(self, parent, eid, a, b, values=None):
        super().__init__(parent, "加梁" if values is None else "改梁")
        self.eid, self.a, self.b = eid, a, b
        v = values or {}
        sec = v.get("section") or {"kind": "rect", "b": 20.0, "h": 20.0}
        self.row("端点 i", QtWidgets.QLabel(f"{a['name']} {_fmt(a['point_mm'])} mm"))
        self.row("端点 j", QtWidgets.QLabel(f"{b['name']} {_fmt(b['point_mm'])} mm"))
        self.row("长度", QtWidgets.QLabel(f"{math.dist(a['point_mm'], b['point_mm']):.6g} mm"))
        self.mat = self.row("材料", QtWidgets.QComboBox())
        for name, E, G in BEAM_MATERIALS:
            self.mat.addItem(T(name), (E, G))
        self.E = self.row("弹性模量 E（MPa）", QtWidgets.QLineEdit(f"{v.get('youngs_modulus_mpa', 210000.0):.6g}"))
        self.G = self.row("剪切模量 G（MPa）", QtWidgets.QLineEdit(f"{v.get('shear_modulus_mpa', 80769.0):.6g}"))
        hit = next((k for k, (_n, E, _G) in enumerate(BEAM_MATERIALS) if E == v.get("youngs_modulus_mpa", 210000.0)), 2)
        self.mat.setCurrentIndex(hit)
        self.mat.currentIndexChanged.connect(self._material)
        self.sec = self.row("截面", QtWidgets.QComboBox())
        for k, label in BEAM_SECTIONS:
            self.sec.addItem(T(label), k)
        self.sec.setCurrentIndex(max(0, self.sec.findData(sec["kind"])))
        self.dims = {}
        for key, label in (("b", "b（沿截面 y 轴）mm"), ("h", "h（沿截面 z 轴）mm"), ("d", "外径 d mm"), ("t", "壁厚 t mm")):
            self.dims[key] = self.row(label, QtWidgets.QLineEdit(f"{float(sec.get(key, 20.0 if key != 't' else 2.0)):.6g}"))
        y = v.get("y_axis") or default_y_axis(a["point_mm"], b["point_mm"])
        w, self.y = _six(list(y), "y 轴")
        self.row("截面 y 轴方向（地面系）", w)
        self.zeta = self.row("阻尼比（刚度比例阻尼，0 = 不计）", QtWidgets.QLineEdit(f"{v.get('damping_ratio', 0.0):.6g}"))
        self.info = QtWidgets.QLabel("")
        self.info.setWordWrap(True)
        self.info.setMaximumWidth(460)
        self.form.addRow(self.info)
        self.sec.currentIndexChanged.connect(self._update)
        for w in self.dims.values():
            w.textChanged.connect(self._update)
        self._update()

    def _material(self, *_):
        E, G = self.mat.currentData() or (None, None)
        if E is not None:
            self.E.setText(f"{E:.6g}")
            self.G.setText(f"{G:.6g}")

    def _section(self):
        kind = self.sec.currentData()
        dims = {k: _num(w, k, 0.0) for k, w in self.dims.items() if (k in ("b", "h")) == (kind == "rect")
                and (k != "t" or kind == "tube")}
        return kind, dims

    def _update(self, *_):
        kind = self.sec.currentData()
        for k, w in self.dims.items():
            show = (k in ("b", "h")) if kind == "rect" else (k == "d" or (k == "t" and kind == "tube"))
            w.setVisible(show)
            lab = self.form.labelForField(w)
            if lab is not None:
                lab.setVisible(show)
        try:
            kind, dims = self._section()
            p = beam_section(kind, **dims)
            self.info.setText(T("面积 {:.6g} mm²，Iyy {:.6g} mm⁴，Izz {:.6g} mm⁴，扭转常数 J {:.6g} mm⁴").format(
                p["area_mm2"], p["iyy_mm4"], p["izz_mm4"], p["ixx_mm4"]))
        except ValueError as exc:
            self.info.setText(T(str(exc)))

    def build(self):
        E, G = _num(self.E, "弹性模量", 0.0), _num(self.G, "剪切模量", 0.0)
        if E <= 0 or G <= 0:
            raise ValueError("弹性模量、剪切模量要大于 0")
        if math.dist(self.a["point_mm"], self.b["point_mm"]) < 1e-9:
            raise ValueError("梁两端重合")
        kind, dims = self._section()
        y = [_num(w, "y 轴") for w in self.y]
        ax = [self.b["point_mm"][k] - self.a["point_mm"][k] for k in range(3)]
        cr = [ax[1] * y[2] - ax[2] * y[1], ax[2] * y[0] - ax[0] * y[2], ax[0] * y[1] - ax[1] * y[0]]
        if math.sqrt(sum(x * x for x in cr)) < 1e-9 * max(1.0, math.sqrt(sum(x * x for x in ax))):
            raise ValueError("截面 y 轴不能与梁轴平行")
        out = {"id": self.eid, "type": "beam", "body_i": self.a["body"], "point_i_mm": list(self.a["point_mm"]),
               "body_j": self.b["body"], "point_j_mm": list(self.b["point_mm"]), "y_axis": y,
               "youngs_modulus_mpa": E, "shear_modulus_mpa": G, **beam_section(kind, **dims),
               "section": {"kind": kind, **dims}}
        z = _num(self.zeta, "阻尼比", 0.0)
        if z > 0:
            out["damping_ratio"] = z
        return out


def _matrix_text(m):
    import json

    return json.dumps(m) if m is not None else ""


def _parse_matrix(text, name, rows=None, cols=None, allow_empty=False):
    """“[[1, 0], [0, 1]]”或“1 0; 0 1”→ 列表的列表"""
    import json

    t = text.strip()
    if not t:
        if allow_empty:
            return None
        raise ValueError(f"{name}要填")
    try:
        m = json.loads(t) if t.startswith("[") else [[float(x) for x in r.replace(",", " ").split()] for r in t.split(";") if r.strip()]
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{name}写法不对（例：[[0, 1], [-4, -0.4]] 或 0 1; -4 -0.4）") from exc
    if isinstance(m, (int, float)):
        m = [[float(m)]]
    if not m or any(not isinstance(r, list) or len(r) != len(m[0]) for r in m):
        raise ValueError(f"{name}每行个数要一样")
    if (rows is not None and len(m) != rows) or (cols is not None and len(m[0]) != cols):
        raise ValueError(f"{name}要 {rows} × {cols}")
    return [[float(x) for x in r] for r in m]


CONTROL_TYPES = (("pid", "PID（位置或速度闭环）"), ("state_space", "状态空间（ẋ = Ax + Bu，y = Cx + Du）"), ("fmu", "FMU（外部控制器，FMI 联合仿真）"))


class ControllerDialog(_Form):
    """控制器（细则-0.7.6 第十三节 7，对标 Adams Controls）：读测量量、驱动执行器（沿运动副轴的力矩或力）。
    PID：选运动副和控制位置还是速度，设定值可写 time 的表达式；状态空间：选输入测量量、输出运动副，填 A、B、C、D；
    FMU：选文件、采样周期、输入输出对应。求解器早有（schema D7），这里只是界面。result_element = {"type": "controller", ...}"""

    def __init__(self, parent, eid, joints, measures, values=None):
        super().__init__(parent, "加控制器" if values is None else "改控制器")
        self.eid = eid
        self.joints = [(j, t) for j, t in joints if t in ("revolute", "translational", "cylindrical")]
        self.measures = list(measures)
        c0 = (values or {}).get("controller") or {}
        self.kind = self.row("控制器", QtWidgets.QComboBox())
        for k, label in CONTROL_TYPES:
            self.kind.addItem(T(label), k)
        self.stack = QtWidgets.QStackedWidget()
        self.form.addRow(self.stack)
        self._pid_page(c0 if c0.get("type") == "pid" else {}, values)
        self._ss_page(c0 if c0.get("type") == "state_space" else {}, values)
        self._fmu_page(c0 if c0.get("type") == "fmu" else {}, values)
        self.kind.currentIndexChanged.connect(lambda k: self.stack.setCurrentIndex(k))
        self.kind.setCurrentIndex(max(0, self.kind.findData(c0.get("type", "pid"))))
        self.stack.setCurrentIndex(self.kind.currentIndex())
        hint = QtWidgets.QLabel(T("执行器的力矩单位 N·m（转动副）、力 N（移动副），沿运动副轴、右手定则；角度测量单位 °、°/s，位移 mm、mm/s。"
                                  "例：PID 控制转角，kp 的单位是 N·m/°"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(480)
        self.form.addRow(hint)

    @staticmethod
    def _form(page):
        f = QtWidgets.QFormLayout(page)
        f.setContentsMargins(0, 0, 0, 0)
        return f

    def _joint_combo(self, current=None):
        cb = QtWidgets.QComboBox()
        for j, t in self.joints:
            cb.addItem(T("{}（{}）").format(j, T({"revolute": "转动副", "translational": "移动副", "cylindrical": "圆柱副"}[t])), j)
        if current:
            cb.setCurrentIndex(max(0, cb.findData(current)))
        return cb

    def _pid_page(self, c, values):
        page = QtWidgets.QWidget()
        f = self._form(page)
        acts = (values or {}).get("actuators") or []
        self.p_joint = self._joint_combo(acts[0]["joint"] if acts else None)
        f.addRow(T("运动副"), self.p_joint)
        self.p_mode = QtWidgets.QComboBox()
        self.p_mode.addItem(T("位置（转角 ° 或位移 mm）"), "pos")
        self.p_mode.addItem(T("速度（°/s 或 mm/s）"), "vel")
        if c.get("sensor", "").startswith(("speed_", "vel_")):
            self.p_mode.setCurrentIndex(1)
        f.addRow(T("控制"), self.p_mode)
        self.p_sp = QtWidgets.QLineEdit(c.get("setpoint", "30"))
        f.addRow(T("设定值（可写 time 的表达式）"), self.p_sp)
        self.p_k = {}
        for k, label, dv in (("kp", "kp", "1"), ("ki", "ki", "0"), ("kd", "kd", "0")):
            self.p_k[k] = QtWidgets.QLineEdit(f"{c[k]:.6g}" if k in c else dv)
            f.addRow(label, self.p_k[k])
        self.p_lo = QtWidgets.QLineEdit(f"{c['output_min']:.6g}" if "output_min" in c else "")
        self.p_hi = QtWidgets.QLineEdit(f"{c['output_max']:.6g}" if "output_max" in c else "")
        f.addRow(T("输出下限（可空）"), self.p_lo)
        f.addRow(T("输出上限（可空）"), self.p_hi)
        self.stack.addWidget(page)

    def _checks(self, items, on):
        lw = QtWidgets.QListWidget()
        lw.setMaximumHeight(110)
        for it in items:
            w = QtWidgets.QListWidgetItem(it)
            w.setFlags(w.flags() | QtCore.Qt.ItemIsUserCheckable)
            w.setCheckState(QtCore.Qt.Checked if it in on else QtCore.Qt.Unchecked)
            lw.addItem(w)
        return lw

    @staticmethod
    def _checked(lw):
        return [lw.item(i).text() for i in range(lw.count()) if lw.item(i).checkState() == QtCore.Qt.Checked]

    def _ss_page(self, c, values):
        page = QtWidgets.QWidget()
        f = self._form(page)
        acts = {a["id"]: a["joint"] for a in (values or {}).get("actuators") or []}
        self.s_in = self._checks(self.measures, [x.get("measure") for x in c.get("inputs", [])])
        self.s_out = self._checks([j for j, _t in self.joints], [acts.get(a) for a in c.get("outputs", [])])
        f.addRow(T("输入（测量量）"), self.s_in)
        f.addRow(T("输出（运动副执行器）"), self.s_out)
        self.s_m = {}
        for k in ("A", "B", "C", "D"):
            self.s_m[k] = QtWidgets.QLineEdit(_matrix_text(c.get(k)))
            self.s_m[k].setPlaceholderText(T("例：[[0, 1], [-4, -0.4]]；A、B、C 可空（纯增益只填 D）") if k == "A" else "")
            f.addRow(k, self.s_m[k])
        self.stack.addWidget(page)

    def _fmu_page(self, c, values):
        page = QtWidgets.QWidget()
        f = self._form(page)
        acts = {a["id"]: a["joint"] for a in (values or {}).get("actuators") or []}
        box = QtWidgets.QHBoxLayout()
        self.f_path = QtWidgets.QLineEdit(c.get("path", ""))
        pick = QtWidgets.QPushButton(T("选文件…"))
        pick.clicked.connect(lambda *_: self._pick_fmu())
        box.addWidget(self.f_path)
        box.addWidget(pick)
        w = QtWidgets.QWidget()
        w.setLayout(box)
        box.setContentsMargins(0, 0, 0, 0)
        f.addRow(T("FMU 文件"), w)
        self.f_dt = QtWidgets.QLineEdit(f"{c.get('sample_time_s', 0.001):.6g}")
        f.addRow(T("采样周期 s"), self.f_dt)
        import json

        self.f_struct = QtWidgets.QLineEdit(json.dumps(c["structural_parameters"]) if c.get("structural_parameters") else "")
        self.f_struct.setPlaceholderText('{"n": 1}')
        self.f_par = QtWidgets.QLineEdit(json.dumps(c["parameters"]) if c.get("parameters") else "")
        self.f_par.setPlaceholderText('{"k": 2.5, "A": [0.0]}')
        f.addRow(T("结构参数（JSON，可空）"), self.f_struct)
        f.addRow(T("参数（JSON，可空）"), self.f_par)
        self.f_in = QtWidgets.QTableWidget(0, 2)
        self.f_in.setHorizontalHeaderLabels([T("FMU 输入变量"), T("测量量")])
        self.f_out = QtWidgets.QTableWidget(0, 2)
        self.f_out.setHorizontalHeaderLabels([T("FMU 输出变量"), T("运动副")])
        for t in (self.f_in, self.f_out):
            t.setMaximumHeight(110)
        def vname(x):
            return f"{x['variable']}[{x['index']}]" if "index" in x else x["variable"]

        for x in c.get("inputs", []):
            self._add_io(self.f_in, vname(x), x.get("measure") or x.get("expression"))
        for x in c.get("outputs", []):
            self._add_io(self.f_out, vname(x), acts.get(x["actuator"]))
        f.addRow(T("输入"), self.f_in)
        f.addRow(T("输出"), self.f_out)
        btns = QtWidgets.QHBoxLayout()
        a1, a2 = QtWidgets.QPushButton(T("加输入")), QtWidgets.QPushButton(T("加输出"))
        a1.clicked.connect(lambda *_: self._add_io(self.f_in, "", None))
        a2.clicked.connect(lambda *_: self._add_io(self.f_out, "", None))
        btns.addWidget(a1)
        btns.addWidget(a2)
        bw = QtWidgets.QWidget()
        bw.setLayout(btns)
        btns.setContentsMargins(0, 0, 0, 0)
        f.addRow(bw)
        self.stack.addWidget(page)

    def _add_io(self, table, var, sel):
        r = table.rowCount()
        table.insertRow(r)
        table.setItem(r, 0, QtWidgets.QTableWidgetItem(var))
        cb = QtWidgets.QComboBox()
        for x in (self.measures if table is self.f_in else [j for j, _t in self.joints]):
            cb.addItem(x, x)
        if table is self.f_in:                            # 输入也可以直接写 time 的表达式（如设定值 30）
            cb.setEditable(True)
            cb.setToolTip(T("选测量量，或直接写 time 的表达式（如设定值 30）"))
        if sel:
            k = cb.findData(sel)
            if k >= 0:
                cb.setCurrentIndex(k)
            else:
                cb.setEditText(sel)
        table.setCellWidget(r, 1, cb)

    def _pick_fmu(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("选 FMU 文件"), "", "FMU (*.fmu)")
        if path:
            self.f_path.setText(path)

    def _act(self, j, k=0):
        return {"id": f"act_{self.eid}_{k}"[:64] if k else f"act_{self.eid}"[:64], "type": "actuator", "joint": j}

    def build(self):
        kind = self.kind.currentData()
        jt = dict(self.joints)
        if kind == "pid":
            j = self.p_joint.currentData()
            if not j:
                raise ValueError("没有能加执行器的运动副（要转动、移动或圆柱副）")
            rot = jt[j] != "translational"
            pos = self.p_mode.currentData() == "pos"
            sensor = (("angle_" if rot else "disp_") if pos else ("speed_" if rot else "vel_")) + j
            act = self._act(j)
            if jt[j] == "cylindrical":
                act["dof"] = "rotation"
            c = {"id": self.eid, "type": "pid", "sensor": sensor[:64], "setpoint": self.p_sp.text().strip() or "0",
                 "actuator": act["id"], "kp": _num(self.p_k["kp"], "kp")}
            for k in ("ki", "kd"):
                v = _num(self.p_k[k], k, 0.0)
                if v:
                    c[k] = v
            if pos and c.get("kd"):                       # 位置环的微分用转速测量（不对误差差分），同 Adams 的速度反馈
                c["rate_sensor"] = (("speed_" if rot else "vel_") + j)[:64]
            for w, k in ((self.p_lo, "output_min"), (self.p_hi, "output_max")):
                if w.text().strip():
                    c[k] = _num(w, k)
            if "output_min" in c and "output_max" in c and c["output_min"] >= c["output_max"]:
                raise ValueError("输出下限要小于上限")
            return {"id": self.eid, "type": "controller", "controller": c, "actuators": [act]}
        if kind == "state_space":
            ins, outs = self._checked(self.s_in), self._checked(self.s_out)
            if not ins or not outs:
                raise ValueError("状态空间要至少选一个输入、一个输出")
            D = _parse_matrix(self.s_m["D"].text(), "D", len(outs), len(ins))
            A = _parse_matrix(self.s_m["A"].text(), "A", allow_empty=True)
            c = {"id": self.eid, "type": "state_space", "inputs": [{"measure": m} for m in ins], "D": D}
            if A is not None:
                n = len(A)
                if len(A[0]) != n:
                    raise ValueError("A 要是方阵")
                c["A"] = A
                c["B"] = _parse_matrix(self.s_m["B"].text(), "B", n, len(ins))
                c["C"] = _parse_matrix(self.s_m["C"].text(), "C", len(outs), n)
            acts = [self._act(j, k) for k, j in enumerate(outs)]
            c["outputs"] = [a["id"] for a in acts]
            return {"id": self.eid, "type": "controller", "controller": c, "actuators": acts}
        path = self.f_path.text().strip()
        if not path:
            raise ValueError("选 FMU 文件")
        dt = _num(self.f_dt, "采样周期", 0.0)
        if dt <= 0:
            raise ValueError("采样周期要大于 0")
        ins = [(self.f_in.item(r, 0).text().strip(), self.f_in.cellWidget(r, 1).currentText().strip()) for r in range(self.f_in.rowCount())]
        outs = [(self.f_out.item(r, 0).text().strip(), self.f_out.cellWidget(r, 1).currentData()) for r in range(self.f_out.rowCount())]
        if not outs or any(not v or not x for v, x in ins + outs):
            raise ValueError("FMU 的输入、输出要填变量名并选对应的测量量 / 运动副，至少一个输出")
        import json
        import re

        def var(v):
            """“u[1]”→ 数组变量 u 的第 1 个元素（FMI 3 数组）"""
            m = re.fullmatch(r"\s*([A-Za-z_][\w.]*)\s*\[\s*(\d+)\s*\]\s*", v)
            return {"variable": m.group(1), "index": int(m.group(2))} if m else {"variable": v}

        acts = [self._act(j, k) for k, (_v, j) in enumerate(outs)]
        c = {"id": self.eid, "type": "fmu", "path": path, "sample_time_s": dt,
             "inputs": [{**var(v), **({"measure": m} if m in self.measures else {"expression": m})} for v, m in ins],
             "outputs": [{**var(v), "actuator": a["id"]} for (v, _j), a in zip(outs, acts, strict=True)]}
        for w, k in ((self.f_struct, "structural_parameters"), (self.f_par, "parameters")):
            if w.text().strip():
                try:
                    val = json.loads(w.text())
                except ValueError as exc:
                    raise ValueError("参数要写成 JSON，例：{\"k\": 2.5}") from exc
                if not isinstance(val, dict):
                    raise ValueError("参数要写成 JSON，例：{\"k\": 2.5}")
                c[k] = val
        return {"id": self.eid, "type": "controller", "controller": c, "actuators": acts}


class TorsionDialog(_Form):
    """扭簧（问渠 CAD 0.7.6，对标 Adams 1.11 Torsion Spring）：挂在一个转动副上（两零件、轴、中心都取这个运动副），
    刚度 N·m/°、阻尼 N·m·s/°、自由角 °、预载 N·m。力矩 = −k·(θ − θ₀) − c·ω + 预载，θ 是零件 j 相对 i 绕轴的转角
    （模型文件 rotational_spring_damper，schema 已有）"""

    def __init__(self, parent, eid, joints, values=None):
        super().__init__(parent, "加扭簧" if values is None else "改扭簧")
        self.eid, self.joints = eid, list(joints)
        v = values or {}
        self.joint = QtWidgets.QComboBox()
        for j in self.joints:
            self.joint.addItem(T("{}（{} ↔ {}）").format(j["id"], j["body_i"], j["body_j"]), j["id"])
        self.joint.setEnabled(values is None and len(self.joints) > 1)
        self.row("挂在转动副上", self.joint)
        self.k = self.row("刚度 N·m/°", QtWidgets.QLineEdit(f"{v.get('stiffness_n_m_per_deg', 0.1):.6g}"))
        self.c = self.row("阻尼 N·m·s/°", QtWidgets.QLineEdit(f"{v.get('damping_n_m_s_per_deg', 0):.6g}"))
        self.a0 = self.row("自由角 °", QtWidgets.QLineEdit(f"{v.get('free_angle_deg', 0):.6g}"))
        self.pre = self.row("预载 N·m", QtWidgets.QLineEdit(f"{v.get('preload_n_m', 0):.6g}"))
        hint = QtWidgets.QLabel(T("力矩 = −刚度 ×（转角 − 自由角）− 阻尼 × 角速度 + 预载；转角是零件 j 相对 i 绕运动副轴转过的角，"
                                  "装配好时为 0，右手定则为正"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)

    def build(self):
        if not self.joints:
            raise ValueError("装配体里没有转动副：扭簧要挂在转动副上")
        j = self.joints[max(0, self.joint.currentIndex())]
        k = _num(self.k, "刚度", 0.0)
        if k <= 0:
            raise ValueError("刚度要大于 0")
        return {"id": self.eid, "type": "rotational_spring_damper", "body_i": j["body_i"], "body_j": j["body_j"],
                "axis": list(j["axis"]), "point_mm": list(j["point_mm"]), "stiffness_n_m_per_deg": k,
                "damping_n_m_s_per_deg": _num(self.c, "阻尼", 0.0), "free_angle_deg": _num(self.a0, "自由角"),
                "preload_n_m": _num(self.pre, "预载")}


class FrictionDialog(_Form):
    """运动副摩擦（问渠 CAD 0.7.6，对标 Adams 1.7 Joint Friction）：静 / 动摩擦系数、销半径（转动副）、销长度或导轨长度、
    预载、静摩擦过渡速度、过渡结束速度、摩擦律。缺省取 Adams 的缺省（μs 0.5、μd 0.3、过渡速度 0.1、过渡结束 = 1.5 倍）。
    结果写成模型文件 joints[].friction（schema 已有，D2 / ADR-0135 / ADR-0145）；result_element = None 且 removed 为真表示不计摩擦"""

    def __init__(self, parent, jid, jtype, values=None):
        super().__init__(parent, "运动副摩擦")
        self.jid, self.jtype, self.removed = jid, jtype, False
        rot = jtype == "revolute"
        v = values or {}
        self.row("运动副", QtWidgets.QLabel(T("{}（{}）").format(jid, T("转动副") if rot else T("移动副"))))
        self.ms = self.row("静摩擦系数 μs", QtWidgets.QLineEdit(f"{v.get('mu_static', 0.5):.6g}"))
        self.md = self.row("动摩擦系数 μd", QtWidgets.QLineEdit(f"{v.get('mu_dynamic', 0.3):.6g}"))
        self.R = self.row("销半径 mm（摩擦力臂）", QtWidgets.QLineEdit(f"{v['pin_radius_mm']:.6g}" if "pin_radius_mm" in v else "")) \
            if rot else None
        key = "pin_length_mm" if rot else "guide_length_mm"
        self.lkey = key
        self.L = self.row("销长度 mm（可空）" if rot else "导轨接触长度 mm（可空）",
                          QtWidgets.QLineEdit(f"{v[key]:.6g}" if key in v else ""))
        self.pre = self.row("预载 N", QtWidgets.QLineEdit(f"{v.get('preload_n', 0):.6g}"))
        u = "°/s" if rot else "mm/s"
        self.vs = self.row(f"静摩擦过渡速度 {u}", QtWidgets.QLineEdit(f"{v.get('stiction_speed', 0.1):.6g}"))
        self.vt = self.row(f"过渡结束速度 {u}", QtWidgets.QLineEdit(f"{v.get('transition_speed', 0.15):.6g}"))
        self.law = QtWidgets.QComboBox()
        self.law.addItem(T("光滑过渡（缺省）"), "regularized")
        self.law.addItem(T("粘滑：能真正静止"), "stick_slip")
        self.law.setCurrentIndex(max(0, self.law.findData(v.get("law", "regularized"))))
        self.row("摩擦律", self.law)
        hint = QtWidgets.QLabel(T("摩擦力 = μ ×（反力 + 预载）；转动副的摩擦力矩 = 摩擦力 × 销半径。给了销长度（导轨长度）时，"
                                  "垂直于轴的反力矩也换成两端的接触力。缺省值同 Adams。"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)
        off = QtWidgets.QPushButton(T("不计摩擦"))
        off.clicked.connect(lambda *_: self._remove())
        self.lay.insertWidget(self.lay.count() - 1, off)

    def _remove(self):
        self.removed, self.result_element = True, None
        self.accept()

    def build(self):
        fr = {"mu_static": _num(self.ms, "静摩擦系数", 0.0), "mu_dynamic": _num(self.md, "动摩擦系数", 0.0)}
        if fr["mu_dynamic"] > fr["mu_static"]:
            raise ValueError("动摩擦系数不能大于静摩擦系数")
        vs, vt = _num(self.vs, "静摩擦过渡速度", 0.0), _num(self.vt, "过渡结束速度", 0.0)
        if vs <= 0:
            raise ValueError("静摩擦过渡速度要大于 0")
        if vt <= vs:
            raise ValueError("过渡结束速度要大于静摩擦过渡速度")
        fr |= {"stiction_speed": vs, "transition_speed": vt}
        if self.R is not None:
            if not self.R.text().strip():
                raise ValueError("转动副要填销半径（摩擦力臂）")
            R = _num(self.R, "销半径", 0.0)
            if R <= 0:
                raise ValueError("销半径要大于 0")
            fr["pin_radius_mm"] = R
        if self.L.text().strip():
            L = _num(self.L, "长度", 0.0)
            if L <= 0:
                raise ValueError("长度要大于 0（不用就空着）")
            fr[self.lkey] = L
        pre = _num(self.pre, "预载", 0.0)
        if pre:
            fr["preload_n"] = pre
        if self.law.currentData() == "stick_slip":
            fr["law"] = "stick_slip"
        return fr


class MaterialDialog(_Form):
    """导入的零件没有材料（细则-0.7.6 第十三节 2，对标 Adams 1.1）：逐个零件选材料，或一键全设同一种；自填密度也行。
    result_element = [(对象, 材料名或 None, 密度或 None)]"""

    def __init__(self, parent, objs):
        from freecad_addon.fc import mbd_assembly as MA

        super().__init__(parent, "给零件选材料")
        self.objs = list(objs)
        hint = QtWidgets.QLabel(T("这些零件没有材料，算不出质量和惯量。选一种材料（质量、质心、惯量按实体精确积分），"
                                  "或选“自填密度”填 kg/m³。"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)
        self.all = QtWidgets.QComboBox()
        self.all.addItem(T("（逐个选）"), None)
        self.combos, self.dens = [], []
        for name, lib in MA.MATERIAL_CHOICES:
            self.all.addItem(T(name), lib)
        self.all.addItem(T("自填密度"), "custom")
        self.row("全部设成", self.all)
        for o in self.objs:
            cb = QtWidgets.QComboBox()
            for name, lib in MA.MATERIAL_CHOICES:
                cb.addItem(T(name), lib)
            cb.addItem(T("自填密度"), "custom")
            d = QtWidgets.QLineEdit("7850")
            d.setMaximumWidth(80)
            d.setEnabled(False)
            cb.currentIndexChanged.connect(lambda *_, cb=cb, d=d: d.setEnabled(cb.currentData() == "custom"))
            box = QtWidgets.QHBoxLayout()
            box.addWidget(cb)
            box.addWidget(d)
            box.addWidget(QtWidgets.QLabel("kg/m³"))
            box.setContentsMargins(0, 0, 0, 0)
            w = QtWidgets.QWidget()
            w.setLayout(box)
            self.form.addRow(QtWidgets.QLabel(o.Label), w)
            self.combos.append(cb)
            self.dens.append(d)
        self.all.currentIndexChanged.connect(self._all)

    def _all(self, *_):
        k = self.all.currentIndex()
        if k > 0:
            for cb in self.combos:
                cb.setCurrentIndex(k - 1)

    def build(self):
        out = []
        for o, cb, d in zip(self.objs, self.combos, self.dens, strict=True):
            if cb.currentData() == "custom":
                rho = _num(d, "密度", 0.0)
                if rho <= 0:
                    raise ValueError("密度要大于 0")
                out.append((o, None, rho))
            else:
                out.append((o, cb.currentData(), None))
        return out


class ClearanceDialog(_Form):
    """转动副间隙（细则-0.7.6 第十三节 1，对标 Adams 1.8 Joint Clearance）：销与孔之间的径向间隙、接触刚度、力指数、阻尼。
    间隙用完以后径向力 F = k·δ^e + 阻尼，两轴仍平行、轴向不动（模型文件 joints[].clearance，schema D2 早有）。
    与摩擦二选一（间隙副的摩擦放在接触里）；result_element = {"clearance": …}，removed 为真表示去掉间隙"""

    def __init__(self, parent, jid, values=None, has_friction=False):
        super().__init__(parent, "运动副间隙")
        self.jid, self.removed = jid, False
        v = values or {}
        self.row("运动副", QtWidgets.QLabel(T("{}（{}）").format(jid, T("转动副"))))
        self.c = self.row("径向间隙 mm（孔半径 − 销半径）", QtWidgets.QLineEdit(f"{v.get('radial_mm', 0.05):.6g}"))
        self.k = self.row("接触刚度 N/mm", QtWidgets.QLineEdit(f"{v.get('stiffness_n_per_mm', 1.0e5):.6g}"))
        self.e = self.row("力指数（1 = 线性；点接触 1.5）", QtWidgets.QLineEdit(f"{v.get('exponent', 1.0):.6g}"))
        self.cd = self.row("阻尼 N·s/mm", QtWidgets.QLineEdit(f"{v.get('damping_n_s_per_mm', 0.0):.6g}"))
        self.dp = self.row("阻尼升满的压入深度 mm", QtWidgets.QLineEdit(f"{v.get('penetration_mm', 0.01):.6g}"))
        text = T("销在孔里可以晃动：间隙用完才有接触力 F = 刚度 × 压入^指数 + 阻尼；两轴仍平行，轴向不动。"
                 "静止时销偏到一边：偏心 = 间隙 +（载荷 / 刚度）^(1/指数)。")
        if has_friction:
            text += T("这个运动副原来设了摩擦，加间隙后摩擦去掉（二选一）。")
        hint = QtWidgets.QLabel(text)
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)
        off = QtWidgets.QPushButton(T("不计间隙"))
        off.clicked.connect(lambda *_: self._remove())
        self.lay.insertWidget(self.lay.count() - 1, off)

    def _remove(self):
        self.removed, self.result_element = True, None
        self.accept()

    def build(self):
        c, k, e = _num(self.c, "径向间隙", 0.0), _num(self.k, "接触刚度", 0.0), _num(self.e, "力指数", 1.0)
        if c <= 0:
            raise ValueError("径向间隙要大于 0")
        if k <= 0:
            raise ValueError("接触刚度要大于 0")
        if e <= 0:
            raise ValueError("力指数要大于 0")
        out = {"radial_mm": c, "stiffness_n_per_mm": k}
        if e != 1.0:
            out["exponent"] = e
        cd, dp = _num(self.cd, "阻尼", 0.0), _num(self.dp, "压入深度", 0.01)
        if cd < 0:
            raise ValueError("阻尼不能小于 0")
        if dp <= 0:
            raise ValueError("压入深度要大于 0")
        if cd:
            out["damping_n_s_per_mm"] = cd
        if dp != 0.01:
            out["penetration_mm"] = dp
        return {"clearance": out}


class GearMeshDialog(_Form):
    """齿轮啮合刚度（细则-0.7.6 第十四节 1，对标 Adams Machinery 齿轮啮合刚度）：把传动表里一对齿轮的传动比约束换成弹性啮合力
    （模型文件 forces[].gear_mesh，求解器 D3 / ADR-0138 早有）：模数、常值或时变（单 / 双齿交替）刚度、阻尼、侧隙；
    “按 ISO 6336 估算”按齿宽填刚度并写明出处。result_element = {"mesh": …}，removed 为真表示改回刚性传动比"""

    def __init__(self, parent, cid, r_a_mm, r_b_mm, alpha_deg=20.0, values=None):
        super().__init__(parent, "齿轮啮合刚度")
        self.cid, self.ra, self.rb, self.alpha, self.removed = cid, float(r_a_mm), float(r_b_mm), float(alpha_deg), False
        v = values or {}
        self.row("传动", QtWidgets.QLabel(T("{}（节圆半径 {:g} / {:g} mm）").format(cid, self.ra, self.rb)))
        self.m = self.row("模数 mm", QtWidgets.QLineEdit(f"{v.get('module_mm', 2.0):.6g}"))
        self.teeth = self.row("齿数", QtWidgets.QLabel(""))
        self.law = self.row("刚度", QtWidgets.QComboBox())
        self.law.addItem(T("常值（平均啮合刚度）"), "constant")
        self.law.addItem(T("时变（单对齿刚度，单 / 双齿交替）"), "time_varying")
        self.law.setCurrentIndex(max(0, self.law.findData(v.get("law", "constant"))))
        self.k = self.row("刚度 N/mm（沿啮合线）", QtWidgets.QLineEdit(f"{v.get('stiffness_n_per_mm', 4.0e5):.6g}"))
        self.b = self.row("齿宽 mm（估算用）", QtWidgets.QLineEdit(f"{v.get('face_width_mm', 20.0):.6g}"))
        est = QtWidgets.QPushButton(T("按 ISO 6336 估算"))
        est.clicked.connect(lambda *_: self._estimate())
        self.form.addRow("", est)
        self.cd = self.row("阻尼 N·s/mm", QtWidgets.QLineEdit(f"{v.get('damping_n_s_per_mm', 0.0):.6g}"))
        self.bl = self.row("侧隙 mm（沿啮合线）", QtWidgets.QLineEdit(f"{v.get('backlash_mm', 0.0):.6g}"))
        self.src = v.get("source", "")
        hint = QtWidgets.QLabel(T("刚性传动比换成沿啮合线的弹性啮合力：能算出轮齿变形、传动误差、啮合冲击和侧隙敲击；"
                                  "时变刚度会按齿数 × 转速激起啮合频率的振动。节圆半径要是模数一半的整数倍。"
                                  "ISO 6336 估算取 c′ = 14 N/(mm·μm)，有有限元或实测值就填那个。"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)
        off = QtWidgets.QPushButton(T("改回刚性传动比"))
        off.clicked.connect(lambda *_: self._remove())
        self.lay.insertWidget(self.lay.count() - 1, off)
        self.m.textChanged.connect(lambda *_: self._teeth())
        self._teeth()

    def _z(self):
        from analysis.mbd.assembly import gear_teeth

        m = _num(self.m, "模数", 0.0)
        if m <= 0:
            raise ValueError("模数要大于 0")
        za, zb = gear_teeth(self.ra, m), gear_teeth(self.rb, m)
        if za is None or zb is None:
            raise ValueError(T("节圆半径 {:g} / {:g} mm 不是模数一半的整数倍（齿数要是整数）").format(self.ra, self.rb))
        return m, za, zb

    def _teeth(self):
        try:
            _m, za, zb = self._z()
            self.teeth.setText(f"{za} / {zb}")
        except ValueError as exc:
            self.teeth.setText(T(str(exc)))

    def _estimate(self):
        from analysis.mbd.assembly import gear_mesh_estimate

        try:
            m, za, zb = self._z()
            est = gear_mesh_estimate(m, _num(self.b, "齿宽", 0.0), za, zb, self.alpha)
        except ValueError as exc:
            self.err.setText(T(str(exc)))
            return
        tv = self.law.currentData() == "time_varying"
        self.k.setText(f"{est['single_tooth_n_per_mm' if tv else 'mesh_n_per_mm']:.6g}")
        self.src = est["source"]
        self.err.setText(T(est["source"]))

    def _remove(self):
        self.removed, self.result_element = True, None
        self.accept()

    def build(self):
        m, _za, _zb = self._z()
        k = _num(self.k, "刚度", 0.0)
        if k <= 0:
            raise ValueError("刚度要大于 0")
        cd, bl = _num(self.cd, "阻尼", 0.0), _num(self.bl, "侧隙", 0.0)
        out = {"module_mm": m, "law": self.law.currentData(), "stiffness_n_per_mm": k,
               "face_width_mm": _num(self.b, "齿宽", 0.0)}
        if cd:
            out["damping_n_s_per_mm"] = cd
        if bl:
            out["backlash_mm"] = bl
        if self.src:
            out["source"] = self.src
        return {"mesh": out}


def mesh_text(mesh) -> str:
    """传动表“啮合”一列的简述"""
    if not mesh:
        return T("刚性")
    tag = T("时变") if mesh.get("law") == "time_varying" else T("常值")
    return T("{} k {:g} N/mm").format(tag, mesh["stiffness_n_per_mm"])


def library_items(category: str) -> list[dict]:
    """零件库里某一类的组件 [{"id", "label", "values"}]（values：参数名 → 数值，只取有值的）；打不开零件库返回空表"""
    try:
        from freecad_addon.gui.panel import panel_library

        comps = panel_library().all(category)
    except Exception:  # noqa: BLE001 — 零件库打不开时对话框照样能手填
        return []
    out = []
    for c in comps:
        vals = {k: v["value"] for k, v in (c.get("params") or {}).items() if isinstance(v, dict) and "value" in v}
        out.append({"id": c["id"], "label": f"{c.get('vendor', '')} {c.get('model', c['id'])}".strip(), "values": vals})
    return out


class MotorDialog(_Form):
    """电机（ADR-0230，细则-0.7.6 第十四节 5，对标 Adams Machinery 电机）：转动副上按转矩—转速特性出力矩。
    特性三选一：直流（堵转转矩、空载转速）、伺服包络（峰值转矩、最高转速，可从零件库选真实伺服电机）、自填转矩—转速点；
    可经减速比、效率接到运动副；没有控制器时按油门出力，控制器可把它当执行器给命令（按特性削顶）"""

    LAWS = (("dc", "直流电机（堵转转矩、空载转速）"), ("envelope", "伺服电机（峰值转矩、最高转速）"), ("curve", "转矩—转速曲线（自填点）"))

    def __init__(self, parent, eid, joints, values=None, motors=None):
        super().__init__(parent, "加电机" if values is None else "改电机")
        self.eid = eid
        v = values or {}
        self.joint = self.row("运动副（转动副）", QtWidgets.QComboBox())
        for jid, jt in joints:
            if jt == "revolute":
                self.joint.addItem(jid, jid)
        if v.get("joint"):
            self.joint.setCurrentIndex(max(0, self.joint.findData(v["joint"])))
        self.motors = motors if motors is not None else library_items("servo_motor")
        self.part = self.row("零件库", QtWidgets.QComboBox())
        self.part.addItem(T("（不用零件库，自己填）"), None)
        for m in self.motors:
            vals = m["values"]
            if "peak_torque_nm" in vals and "max_speed_rpm" in vals:
                self.part.addItem(T("{}（峰值 {:g} N·m，最高 {:g} rpm）").format(m["label"], vals["peak_torque_nm"],
                                                                         vals["max_speed_rpm"]), m["id"])
        self.law = self.row("特性", QtWidgets.QComboBox())
        for k, label in self.LAWS:
            self.law.addItem(T(label), k)
        self.law.setCurrentIndex(max(0, self.law.findData(v.get("law", "dc"))))
        self.ts = self.row("堵转转矩 N·m（电机轴）", QtWidgets.QLineEdit(f"{v.get('stall_torque_n_m', 0.5):.6g}"))
        self.n0 = self.row("空载转速 rpm（电机轴）", QtWidgets.QLineEdit(f"{v.get('no_load_speed_rpm', 3000):.6g}"))
        self.tp = self.row("峰值转矩 N·m（电机轴）", QtWidgets.QLineEdit(f"{v.get('peak_torque_n_m', 1.0):.6g}"))
        self.nmax = self.row("最高转速 rpm（电机轴）", QtWidgets.QLineEdit(f"{v.get('max_speed_rpm', 6000):.6g}"))
        pts = v.get("curve_points") or [[0, 1.0], [3000, 1.0], [6000, 0.3]]
        self.curve = self.row("转矩—转速点（rpm N·m；分号隔开）", QtWidgets.QLineEdit("; ".join(f"{a:g} {b:g}" for a, b in pts)))
        self.ratio = self.row("减速比（电机转速 / 运动副转速）", QtWidgets.QLineEdit(f"{v.get('ratio', 1.0):.6g}"))
        self.eff = self.row("减速器效率（0–1）", QtWidgets.QLineEdit(f"{v.get('efficiency', 1.0):.6g}"))
        self.thr = self.row("油门（−1 到 1，没有控制器时用）", QtWidgets.QLineEdit(f"{v.get('throttle', 1.0):.6g}"))
        self.part_id = v.get("part")
        if self.part_id:
            self.part.setCurrentIndex(max(0, self.part.findData(self.part_id)))
        hint = QtWidgets.QLabel(T("电机按转矩—转速特性出力：直流电机 T = 堵转转矩 ×（油门 − 转速 / 空载转速）；伺服电机在最高转速以内最多出峰值转矩"
                                  "（零件库没有额定到最高转速之间的下降段，不编）；运动副上的力矩 = 减速比 × 效率 × 电机转矩。"
                                  "控制器可以把电机当执行器，命令超过特性时削顶。"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)
        self.part.currentIndexChanged.connect(lambda *_: self._from_part())
        self.law.currentIndexChanged.connect(lambda *_: self._show())
        self._show()

    def _from_part(self):
        pid = self.part.currentData()
        self.part_id = pid
        m = next((x for x in self.motors if x["id"] == pid), None)
        if m is None:
            return
        self.law.setCurrentIndex(self.law.findData("envelope"))
        self.tp.setText(f"{m['values']['peak_torque_nm']:g}")
        self.nmax.setText(f"{m['values']['max_speed_rpm']:g}")

    def _show(self):
        law = self.law.currentData()
        for w, laws in ((self.ts, ("dc",)), (self.n0, ("dc",)), (self.tp, ("envelope",)), (self.nmax, ("envelope",)),
                        (self.curve, ("curve",))):
            w.setVisible(law in laws)
            lab = self.form.labelForField(w)
            if lab is not None:
                lab.setVisible(law in laws)

    def build(self):
        jid = self.joint.currentData()
        if not jid:
            raise ValueError("装配体里没有转动副，电机没处装")
        law = self.law.currentData()
        e = {"id": self.eid, "type": "motor", "joint": jid, "law": law}
        if law == "dc":
            e["stall_torque_n_m"], e["no_load_speed_rpm"] = _num(self.ts, "堵转转矩"), _num(self.n0, "空载转速")
            if e["stall_torque_n_m"] <= 0 or e["no_load_speed_rpm"] <= 0:
                raise ValueError("堵转转矩、空载转速要大于 0")
        elif law == "envelope":
            e["peak_torque_n_m"], e["max_speed_rpm"] = _num(self.tp, "峰值转矩"), _num(self.nmax, "最高转速")
            if e["peak_torque_n_m"] <= 0 or e["max_speed_rpm"] <= 0:
                raise ValueError("峰值转矩、最高转速要大于 0")
        else:
            try:
                pts = [[float(x) for x in seg.split()] for seg in self.curve.text().replace("，", ";").split(";") if seg.strip()]
            except ValueError as exc:
                raise ValueError("转矩—转速点要写成“转速 转矩; 转速 转矩; …”") from exc
            if len(pts) < 2 or any(len(p) != 2 for p in pts):
                raise ValueError("转矩—转速点至少两个，每个写“转速 转矩”")
            if pts[0][0] != 0 or any(b[0] <= a[0] for a, b in itertools.pairwise(pts)) or any(p[1] < 0 for p in pts):
                raise ValueError("转矩—转速点要从 0 rpm 开始、转速递增、转矩不小于 0")
            e["curve_points"] = pts
        ratio, eff, thr = _num(self.ratio, "减速比"), _num(self.eff, "效率"), _num(self.thr, "油门")
        if ratio <= 0:
            raise ValueError("减速比要大于 0")
        if not 0 < eff <= 1:
            raise ValueError("效率要在 0 到 1 之间（写小数）")
        if not -1 <= thr <= 1:
            raise ValueError("油门要在 −1 到 1 之间")
        for k, val, dflt in (("ratio", ratio, 1.0), ("efficiency", eff, 1.0), ("throttle", thr, 1.0)):
            if val != dflt:
                e[k] = val
        if self.part_id and law == "envelope":
            e["part"] = self.part_id
        return e


class BearingDialog(_Form):
    """滚动轴承（ADR-0230，细则-0.7.6 第十四节 4，对标 Adams Machinery 轴承）。两种装法：
    ① 装在转动副上：不加柔度，按这个转动副的反力和转速算 ISO 281 寿命；
    ② 弹性支承：选的点是轴承中心、点所在零件是轴，另选轴承座（缺省机架）和轴线；径向 F = k·δⁿ（球轴承赫兹 n = 1.5）、
    轴向线性刚度、倾覆刚度，绕轴线自由。C、C0 可从零件库选真实轴承"""

    KINDS_B = (("deep_groove", "深沟球轴承"), ("angular_contact", "角接触球轴承"), ("cylindrical_roller", "圆柱滚子轴承"),
               ("tapered_roller", "圆锥滚子轴承"))

    def __init__(self, parent, eid, joints, at=None, bodies=(), values=None, items=None):
        super().__init__(parent, "加轴承" if values is None else "改轴承")
        self.eid, self.at = eid, at
        v = values or {}
        self.mode = self.row("装法", QtWidgets.QComboBox())
        self.mode.addItem(T("装在转动副上（只按反力算寿命）"), "joint")
        if at is not None or "body_j" in v:
            self.mode.addItem(T("弹性支承（选的点是轴承中心）"), "elastic")
        self.mode.setCurrentIndex(max(0, self.mode.findData("elastic" if "body_j" in v else "joint")))
        self.joint = self.row("运动副（转动副）", QtWidgets.QComboBox())
        for jid, jt in joints:
            if jt == "revolute":
                self.joint.addItem(jid, jid)
        if v.get("joint"):
            self.joint.setCurrentIndex(max(0, self.joint.findData(v["joint"])))
        where = at or ({"name": v.get("body_j", ""), "point_mm": v.get("point_mm", [0, 0, 0])} if "body_j" in v else None)
        self.where = self.row("轴承中心（轴）", QtWidgets.QLabel(f"{where['name']} {_fmt(where['point_mm'])} mm" if where else ""))
        self.house = self.row("轴承座", QtWidgets.QComboBox())
        self.house.addItem(T("机架"), "ground")
        for bid, label in bodies:
            if at is None or bid != at["body"]:
                self.house.addItem(label, bid)
        self.house.setCurrentIndex(max(0, self.house.findData(v.get("body_i", "ground"))))
        self.axis = self.row("轴线（x, y, z）", QtWidgets.QLineEdit(", ".join(f"{x:g}" for x in v.get("axis", [0, 0, 1]))))
        self.items = items if items is not None else library_items("bearing")
        self.part = self.row("零件库", QtWidgets.QComboBox())
        self.part.addItem(T("（不用零件库，自己填）"), None)
        for it in self.items:
            vals = it["values"]
            if "dynamic_load_rating_n" in vals:
                self.part.addItem(T("{}（C {:g} N）").format(it["label"], vals["dynamic_load_rating_n"]), it["id"])
        self.kind = self.row("类型", QtWidgets.QComboBox())
        for k, label in self.KINDS_B:
            self.kind.addItem(T(label), k)
        self.kind.setCurrentIndex(max(0, self.kind.findData(v.get("bearing_kind", "deep_groove"))))
        self.C = self.row("基本额定动载荷 C（N）", QtWidgets.QLineEdit(f"{v['dynamic_load_rating_n']:g}" if "dynamic_load_rating_n" in v else ""))
        self.C0 = self.row("基本额定静载荷 C0（N，可空）", QtWidgets.QLineEdit(f"{v['static_load_rating_n']:g}" if "static_load_rating_n" in v else ""))
        self.f0 = self.row("系数 f0（深沟球有轴向力时用，可空）", QtWidgets.QLineEdit(f"{v['f0']:g}" if "f0" in v else ""))
        self.kr = self.row("径向刚度系数 k（N/mmⁿ）", QtWidgets.QLineEdit(f"{v.get('radial_stiffness_n_per_mm', 3.0e4):.6g}"))
        self.n = self.row("径向载荷—变形指数 n（1 线性，球 1.5）", QtWidgets.QLineEdit(f"{v.get('radial_exponent', 1.5):.6g}"))
        self.ka = self.row("轴向刚度 N/mm", QtWidgets.QLineEdit(f"{v.get('axial_stiffness_n_per_mm', 1.0e4):.6g}"))
        self.kt = self.row("倾覆刚度 N·m/°（单个轴承支一根轴时要填）", QtWidgets.QLineEdit(f"{v.get('tilt_stiffness_n_m_per_deg', 0.0):.6g}"))
        self.cd = self.row("阻尼 N·s/mm", QtWidgets.QLineEdit(f"{v.get('damping_n_s_per_mm', 0.0):.6g}"))
        self.part_id = v.get("part")
        if self.part_id:
            self.part.setCurrentIndex(max(0, self.part.findData(self.part_id)))
        hint = QtWidgets.QLabel(T("寿命按 ISO 281：L10 = (C/P)ᵖ × 10⁶ 转（球轴承 p = 3，滚子 10/3），变载荷按转数加权取当量载荷。"
                                  "有轴向力时深沟球轴承要 C0 和 f0 查 e、X、Y，缺了寿命不判，不估。"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)
        self.part.currentIndexChanged.connect(lambda *_: self._from_part())
        self.mode.currentIndexChanged.connect(lambda *_: self._show())
        self._show()

    def _from_part(self):
        pid = self.part.currentData()
        self.part_id = pid
        it = next((x for x in self.items if x["id"] == pid), None)
        if it is None:
            return
        vals = it["values"]
        self.C.setText(f"{vals['dynamic_load_rating_n']:g}")
        self.C0.setText(f"{vals['static_load_rating_n']:g}" if "static_load_rating_n" in vals else "")
        if vals.get("bearing_kind") in dict(self.KINDS_B):
            self.kind.setCurrentIndex(self.kind.findData(vals["bearing_kind"]))

    def _show(self):
        el = self.mode.currentData() == "elastic"
        for w, on in ((self.joint, not el), (self.where, el), (self.house, el), (self.axis, el), (self.kr, el), (self.n, el),
                      (self.ka, el), (self.kt, el), (self.cd, el)):
            w.setVisible(on)
            lab = self.form.labelForField(w)
            if lab is not None:
                lab.setVisible(on)

    def build(self):
        C = _num(self.C, "基本额定动载荷 C")
        if C <= 0:
            raise ValueError("基本额定动载荷 C 要大于 0")
        e = {"id": self.eid, "type": "bearing", "bearing_kind": self.kind.currentData(), "dynamic_load_rating_n": C}
        for w, key, name in ((self.C0, "static_load_rating_n", "C0"), (self.f0, "f0", "f0")):
            if w.text().strip():
                val = _num(w, name)
                if val <= 0:
                    raise ValueError(f"{name} 要大于 0")
                e[key] = val
        if self.part_id:
            e["part"] = self.part_id
        if self.mode.currentData() == "joint":
            if not self.joint.currentData():
                raise ValueError("装配体里没有转动副，轴承没处装")
            e["joint"] = self.joint.currentData()
            return e
        at = self.at
        e |= {"body_i": self.house.currentData(), "body_j": at["body"], "point_mm": list(at["point_mm"]),
              "axis": _vec(self.axis.text(), "轴线")}
        kr, n, ka = _num(self.kr, "径向刚度"), _num(self.n, "指数"), _num(self.ka, "轴向刚度")
        if kr <= 0 or ka <= 0:
            raise ValueError("径向、轴向刚度要大于 0")
        if not 1 <= n <= 2:
            raise ValueError("径向载荷—变形指数要在 1 到 2 之间")
        e |= {"radial_stiffness_n_per_mm": kr, "axial_stiffness_n_per_mm": ka}
        if n != 1.0:
            e["radial_exponent"] = n
        kt, cd = _num(self.kt, "倾覆刚度", 0.0), _num(self.cd, "阻尼", 0.0)
        if kt:
            e["tilt_stiffness_n_m_per_deg"] = kt
        if cd:
            e["damping_n_s_per_mm"] = cd
        return e


class BeltDialog(_Form):
    """皮带（ADR-0230，细则-0.7.6 第十四节 2，对标 Adams Machinery 带传动）：两个带轮各装在一个转动副上（同一个支承、轴平行），
    紧边、松边只受拉（初拉力 F0、每段刚度），有效拉力差到欧拉公式极限 2F0(e^{μθ}−1)/(e^{μθ}+1) 就打滑；可选交叉带"""

    def __init__(self, parent, eid, joints, values=None):
        super().__init__(parent, "加皮带" if values is None else "改皮带")
        self.eid = eid
        v = values or {}
        self.ji = self.row("主动轮的转动副", QtWidgets.QComboBox())
        self.jj = self.row("从动轮的转动副", QtWidgets.QComboBox())
        rev = [jid for jid, jt in joints if jt == "revolute"]
        for w in (self.ji, self.jj):
            for jid in rev:
                w.addItem(jid, jid)
        if len(rev) > 1:
            self.jj.setCurrentIndex(1)
        for w, key in ((self.ji, "joint_i"), (self.jj, "joint_j")):
            if v.get(key):
                w.setCurrentIndex(max(0, w.findData(v[key])))
        self.ri = self.row("主动轮半径 mm", QtWidgets.QLineEdit(f"{v.get('radius_i_mm', 50):.6g}"))
        self.rj = self.row("从动轮半径 mm", QtWidgets.QLineEdit(f"{v.get('radius_j_mm', 50):.6g}"))
        self.k = self.row("每段带刚度 N/mm", QtWidgets.QLineEdit(f"{v.get('span_stiffness_n_per_mm', 500):.6g}"))
        self.f0 = self.row("初拉力 F0（N）", QtWidgets.QLineEdit(f"{v.get('preload_n', 200):.6g}"))
        self.mu = self.row("摩擦系数 μ（V 带填当量值）", QtWidgets.QLineEdit(f"{v.get('friction_coefficient', 0.3):.6g}"))
        self.cd = self.row("阻尼 N·s/mm", QtWidgets.QLineEdit(f"{v.get('damping_n_s_per_mm', 0.1):.6g}"))
        self.crossed = QtWidgets.QCheckBox(T("交叉带（两轮反向转）"))
        self.crossed.setChecked(bool(v.get("crossed")))
        self.form.addRow("", self.crossed)
        hint = QtWidgets.QLabel(T("集中参数带传动：轮缘相对位移拉长紧边、放松松边（都只受拉），有效拉力差超过欧拉公式的打滑极限就打滑；"
                                  "两轴互相拉近的力算进轴承反力。装配体里已有 FreeCAD 皮带关节的两个轮不要再加皮带（会重复）。"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)

    def build(self):
        ji, jj = self.ji.currentData(), self.jj.currentData()
        if not ji or not jj:
            raise ValueError("装配体里要有两个转动副（两个带轮）")
        if ji == jj:
            raise ValueError("主动轮、从动轮要是两个不同的转动副")
        ri, rj, k = _num(self.ri, "主动轮半径"), _num(self.rj, "从动轮半径"), _num(self.k, "带刚度")
        f0, mu, cd = _num(self.f0, "初拉力"), _num(self.mu, "摩擦系数"), _num(self.cd, "阻尼", 0.0)
        if min(ri, rj, k, mu) <= 0:
            raise ValueError("半径、刚度、摩擦系数要大于 0")
        if f0 < 0:
            raise ValueError("初拉力不能小于 0")
        e = {"id": self.eid, "type": "belt", "joint_i": ji, "joint_j": jj, "radius_i_mm": ri, "radius_j_mm": rj,
             "span_stiffness_n_per_mm": k, "preload_n": f0, "friction_coefficient": mu}
        if cd:
            e["damping_n_s_per_mm"] = cd
        if self.crossed.isChecked():
            e["crossed"] = True
        return e


class ChainDialog(_Form):
    """滚子链（ADR-0230，细则-0.7.6 第十四节 3，对标 Adams Machinery 链传动）：两个链轮各装在一个转动副上，
    链轮当正多边形（多边形效应：链速按 ωR·cos φ 波动），紧边、松边只受拉"""

    def __init__(self, parent, eid, joints, values=None):
        super().__init__(parent, "加链" if values is None else "改链")
        self.eid = eid
        v = values or {}
        self.ji = self.row("主动链轮的转动副", QtWidgets.QComboBox())
        self.jj = self.row("从动链轮的转动副", QtWidgets.QComboBox())
        rev = [jid for jid, jt in joints if jt == "revolute"]
        for w in (self.ji, self.jj):
            for jid in rev:
                w.addItem(jid, jid)
        if len(rev) > 1:
            self.jj.setCurrentIndex(1)
        for w, key in ((self.ji, "joint_i"), (self.jj, "joint_j")):
            if v.get(key):
                w.setCurrentIndex(max(0, w.findData(v[key])))
        self.zi = self.row("主动链轮齿数", QtWidgets.QLineEdit(f"{v.get('teeth_i', 11)}"))
        self.zj = self.row("从动链轮齿数", QtWidgets.QLineEdit(f"{v.get('teeth_j', 22)}"))
        self.p = self.row("节距 mm（08A 为 12.7）", QtWidgets.QLineEdit(f"{v.get('pitch_mm', 12.7):.6g}"))
        self.k = self.row("每段链刚度 N/mm", QtWidgets.QLineEdit(f"{v.get('span_stiffness_n_per_mm', 2.0e4):.6g}"))
        self.f0 = self.row("初拉力 N（可 0）", QtWidgets.QLineEdit(f"{v.get('preload_n', 0.0):.6g}"))
        self.cd = self.row("阻尼 N·s/mm", QtWidgets.QLineEdit(f"{v.get('damping_n_s_per_mm', 1.0):.6g}"))
        self.radii = self.row("节圆半径", QtWidgets.QLabel(""))
        hint = QtWidgets.QLabel(T("链轮按正多边形啮合：节圆半径 R = p / (2 sin(π/z))，主动轮匀速时链速按 ωR·cos φ 周期波动，"
                                  "波动幅度 1 − cos(π/z)（多边形效应）；两段链只受拉、不打滑。"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)
        for w in (self.zi, self.zj, self.p):
            w.textChanged.connect(lambda *_: self._radii())
        self._radii()

    def _z(self, w, name):
        try:
            z = int(w.text())
        except ValueError as exc:
            raise ValueError(f"{name}要是整数") from exc
        if z < 6:
            raise ValueError(f"{name}至少 6 齿")
        return z

    def _radii(self):
        try:
            zi, zj, p = self._z(self.zi, "主动链轮齿数"), self._z(self.zj, "从动链轮齿数"), _num(self.p, "节距", 0.0)
            self.radii.setText(T("{:.4f} / {:.4f} mm").format(p / (2 * math.sin(math.pi / zi)), p / (2 * math.sin(math.pi / zj))))
        except ValueError as exc:
            self.radii.setText(T(str(exc)))

    def build(self):
        ji, jj = self.ji.currentData(), self.jj.currentData()
        if not ji or not jj:
            raise ValueError("装配体里要有两个转动副（两个链轮）")
        if ji == jj:
            raise ValueError("主动、从动链轮要是两个不同的转动副")
        zi, zj = self._z(self.zi, "主动链轮齿数"), self._z(self.zj, "从动链轮齿数")
        p, k, f0, cd = _num(self.p, "节距"), _num(self.k, "链刚度"), _num(self.f0, "初拉力", 0.0), _num(self.cd, "阻尼", 0.0)
        if p <= 0 or k <= 0:
            raise ValueError("节距、刚度要大于 0")
        e = {"id": self.eid, "type": "chain", "joint_i": ji, "joint_j": jj, "teeth_i": zi, "teeth_j": zj, "pitch_mm": p,
             "span_stiffness_n_per_mm": k}
        if f0:
            e["preload_n"] = f0
        if cd:
            e["damping_n_s_per_mm"] = cd
        return e


class CableDialog(_Form):
    """绳索（ADR-0230，细则-0.7.6 第十四节 6，对标 Adams Machinery 绳索与滑轮）：按选点的先后经过各点（第一、最后一点是两端，
    中间是滑轮，当无摩擦的点）；只受拉、可松弛，T = EA·(L − L0)/L0 + 阻尼"""

    def __init__(self, parent, eid, points, values=None):
        super().__init__(parent, "加绳索" if values is None else "改绳索")
        self.eid, self.points = eid, points
        v = values or {}
        lst = QtWidgets.QLabel("\n".join(f"{k + 1}. {p['name']} {_fmt(p['point_mm'])} mm" for k, p in enumerate(points)))
        self.row("经过的点（按顺序）", lst)
        L = sum(math.dist(a["point_mm"], b["point_mm"]) for a, b in itertools.pairwise(points))
        self.row("现在总长", QtWidgets.QLabel(f"{L:.6g} mm"))
        self.ea = self.row("抗拉刚度 EA（N）", QtWidgets.QLineEdit(f"{v.get('axial_stiffness_n', 2.0e5):.6g}"))
        self.l0 = self.row("自由长度 mm（空 = 现在总长）", QtWidgets.QLineEdit(f"{v['free_length_mm']:.6g}" if "free_length_mm" in v else ""))
        self.cd = self.row("阻尼 N·s/mm", QtWidgets.QLineEdit(f"{v.get('damping_n_s_per_mm', 0.0):.6g}"))
        hint = QtWidgets.QLabel(T("绳从第一个点经过中间各点到最后一个点；中间的点当滑轮（无摩擦、不计半径），每个点受两边绳的合力。"
                                  "拉力 = EA ×（总长 − 自由长度）/ 自由长度，绳松了拉力为零。"))
        hint.setWordWrap(True)
        hint.setMaximumWidth(460)
        self.form.addRow(hint)

    def build(self):
        if len(self.points) < 2:
            raise ValueError("绳索至少要两个点")
        ea, cd = _num(self.ea, "抗拉刚度"), _num(self.cd, "阻尼", 0.0)
        if ea <= 0:
            raise ValueError("抗拉刚度要大于 0")
        e = {"id": self.eid, "type": "cable", "points": [{"body": p["body"], "point_mm": list(p["point_mm"])} for p in self.points],
             "axial_stiffness_n": ea}
        if self.l0.text().strip():
            l0 = _num(self.l0, "自由长度")
            if l0 <= 0:
                raise ValueError("自由长度要大于 0")
            e["free_length_mm"] = l0
        if cd:
            e["damping_n_s_per_mm"] = cd
        return e


def friction_text(fr) -> str:
    """驱动表“摩擦 / 间隙”一列的简述"""
    if not fr:
        return ""
    if "clearance" in fr:
        c = fr["clearance"]
        return T("间隙 {:g} mm, k {:g} N/mm").format(c["radial_mm"], c["stiffness_n_per_mm"])
    s = "μ {:g} / {:g}".format(fr["mu_static"], fr["mu_dynamic"])
    if "pin_radius_mm" in fr:
        s += ", R {:g} mm".format(fr["pin_radius_mm"])
    if fr.get("law") == "stick_slip":
        s += ", " + T("粘滑")
    return s


def assembly_parts(assembly) -> list:
    """装配体里的零件 [(对象名, 标签)]——力的“方向跟着谁转”下拉框用（与面板认零件同一判据：在装配体的 InList 里）"""
    if assembly is None:
        return []
    return [(o.Name, o.Label) for o in assembly.Document.Objects
            if hasattr(o, "Shape") and any(p is assembly for p in o.InList)]


def _follow_txt(e) -> str:
    if e.get("ref_body"):
        return T("，方向跟着 {} 转").format(e["ref_body"])
    return T("，随零件转") if e.get("frame") == "body" else ""


def describe(e) -> tuple[str, str]:
    """元素 → (类型, 说明)，放进面板的力元与测量表"""
    if e["type"] == "spring_damper":
        return T("弹簧阻尼"), (f"{e['body_i']} ↔ {e['body_j']}，k = {e['stiffness_n_per_mm']:g} N/mm，c = {e.get('damping_n_s_per_mm', 0):g}，"
                               f"L₀ = {e.get('free_length_mm', 0):g} mm，预载 {e.get('preload_n', 0):g} N")
    if e["type"] == "force":
        return T("力"), (T("{} {}：Fx = {}，Fy = {}，Fz = {} N").format(e["body"], _fmt(e["point_mm"]), e["fx_n"], e["fy_n"], e["fz_n"])
                         + _follow_txt(e))
    if e["type"] == "bushing":
        k = e.get("stiffness_n_per_mm", [0, 0, 0])
        kr = e.get("rot_stiffness_n_m_per_deg", [0, 0, 0])
        return T("衬套"), T("{} ↔ {} {}，k = {:g} / {:g} / {:g} N/mm，kr = {:g} / {:g} / {:g} N·m/°").format(
            e["body_i"], e["body_j"], _fmt(e["point_mm"]), *k, *kr)
    if e["type"] == "controller":
        c = e["controller"]
        outs = "、".join(a["joint"] for a in e["actuators"])
        if c["type"] == "pid":
            return T("控制器"), T("PID：{} → 运动副 {}，kp {:g}，ki {:g}，kd {:g}，设定 {}").format(
                c["sensor"], outs, c["kp"], c.get("ki", 0), c.get("kd", 0), c["setpoint"])
        if c["type"] == "state_space":
            return T("控制器"), T("状态空间：{} 个状态，输入 {} → 运动副 {}").format(
                len(c.get("A") or []), "、".join(x.get("measure", "?") for x in c["inputs"]), outs)
        return T("控制器"), T("FMU {}，采样 {:g} s → 运动副 {}").format(c["path"], c["sample_time_s"], outs)
    if e["type"] == "cable":
        L = sum(math.dist(a["point_mm"], b["point_mm"]) for a, b in itertools.pairwise(e["points"]))
        return T("绳索"), T("经过 {} 个点，现在总长 {:.4g} mm，EA {:g} N").format(len(e["points"]), L, e["axial_stiffness_n"])
    if e["type"] == "chain":
        return T("链"), T("{} → {}，{} / {} 齿，节距 {:g} mm，k {:g} N/mm").format(
            e["joint_i"], e["joint_j"], e["teeth_i"], e["teeth_j"], e["pitch_mm"], e["span_stiffness_n_per_mm"])
    if e["type"] == "belt":
        return T("皮带"), T("{} → {}，半径 {:g} / {:g} mm，k {:g} N/mm，F0 {:g} N，μ {:g}").format(
            e["joint_i"], e["joint_j"], e["radius_i_mm"], e["radius_j_mm"], e["span_stiffness_n_per_mm"], e["preload_n"],
            e["friction_coefficient"]) + (T("，交叉") if e.get("crossed") else "")
    if e["type"] == "bearing":
        lab = dict(BearingDialog.KINDS_B).get(e["bearing_kind"], e["bearing_kind"])
        if "joint" in e:
            return T("轴承"), T("运动副 {}，{}，C = {:g} N（只算寿命）").format(e["joint"], T(lab), e["dynamic_load_rating_n"])
        return T("轴承"), T("{} ↔ {} {}，{}，C = {:g} N，k = {:g}，n = {:g}").format(
            e["body_i"], e["body_j"], _fmt(e["point_mm"]), T(lab), e["dynamic_load_rating_n"], e["radial_stiffness_n_per_mm"],
            e.get("radial_exponent", 1.0))
    if e["type"] == "motor":
        ratio = T("，减速比 {:g}，效率 {:g}").format(e.get("ratio", 1.0), e.get("efficiency", 1.0)) if e.get("ratio", 1.0) != 1.0 else ""
        if e["law"] == "dc":
            return T("电机"), T("运动副 {}，直流：堵转 {:g} N·m，空载 {:g} rpm").format(e["joint"], e["stall_torque_n_m"],
                                                                         e["no_load_speed_rpm"]) + ratio
        if e["law"] == "envelope":
            return T("电机"), T("运动副 {}，伺服：峰值 {:g} N·m，最高 {:g} rpm").format(e["joint"], e["peak_torque_n_m"],
                                                                         e["max_speed_rpm"]) + ratio
        return T("电机"), T("运动副 {}，转矩—转速曲线 {} 点").format(e["joint"], len(e["curve_points"])) + ratio
    if e["type"] == "field":
        k = e.get("stiffness_matrix") or [[0] * 6] * 6
        off = sum(1 for r in range(6) for c in range(6) if r != c and k[r][c])
        return T("场力"), T("{} ↔ {} {}，对角 {:g} / {:g} / {:g} N/mm，{:g} / {:g} / {:g} N·m/°，耦合项 {} 个").format(
            e["body_i"], e["body_j"], _fmt(e["point_mm"]), *(k[r][r] for r in range(6)), off)
    if e["type"] == "beam":
        L = math.dist(e["point_i_mm"], e["point_j_mm"])
        return T("梁"), T("{} ↔ {}，长 {:g} mm，E = {:g} MPa，A = {:g} mm²，Iyy = {:g}，Izz = {:g} mm⁴").format(
            e["body_i"], e["body_j"], L, e["youngs_modulus_mpa"], e["area_mm2"], e["iyy_mm4"], e["izz_mm4"])
    if e["type"] == "rotational_spring_damper":
        return T("扭簧"), T("{} ↔ {}，k = {:g} N·m/°，c = {:g}，θ₀ = {:g}°，预载 {:g} N·m").format(
            e["body_i"], e["body_j"], e["stiffness_n_m_per_deg"], e.get("damping_n_m_s_per_deg", 0), e.get("free_angle_deg", 0),
            e.get("preload_n_m", 0))
    if e["type"] == "torque":
        return T("力矩"), (T("{}：Tx = {}，Ty = {}，Tz = {} N·m").format(e["body"], e["tx_n_m"], e["ty_n_m"], e["tz_n_m"])
                          + _follow_txt(e))
    if e["type"] == "contact":
        c = e["contact"]
        return T("接触"), (f"{e['geometries'][0]['body']} ↔ {e['geometries'][1]['body']}，k = {c['stiffness_n_per_mm']:g}，"
                           f"e = {c.get('exponent', 1.5):g}，c = {c.get('damping_n_s_per_mm', 0):g}，d = {c.get('penetration_mm', 0.01):g} mm")
    if e["type"] == "point_distance":
        return T("测量：点距离"), f"{e['body_i']} {_fmt(e['point_i_mm'])} ↔ {e['body_j']} {_fmt(e['point_j_mm'])}"
    if e["type"] == "point_distance_rate":
        return T("测量：距离变化率"), f"{e['body_i']} ↔ {e['body_j']}"
    if e["type"] == "joint":
        from freecad_addon.fc import mbd_doc as MD

        j = e["joint"]
        axes = (T("，{} {}，{} {}").format(T("轴 i"), _fmt(j["axis_i"]), T("轴 j"), _fmt(j["axis_j"])) if "axis_i" in j
                else T("，{} {}").format(T("轴方向"), _fmt(j["axis"])) if "axis" in j else "")     # 方向一致不要轴
        return T(MD.JOINT_LABEL[j["type"]]), T("{} ↔ {}，{} {} mm{}").format(j["body_i"], j["body_j"], T("中心"),
                                                                           _fmt(j["point_mm"]), axes)
    return e["type"], ""


def _variables(obj):
    """函数里能用的测量量：开着的动力学面板有模型就用它的（含运动副测量），否则只列文档里的点距离测量"""
    from freecad_addon.fc import mbd_doc as MD

    study = next((p for p in obj.InList if MD.is_study(p)), None)
    names = [o.ElementId for o in MD.elements(study) if o.ElementType == "point_distance"] if study is not None else []
    try:
        from freecad_addon.gui import mbd_assembly_panel as P

        panel = P.current()
        if panel is not None and panel.model is not None:
            return panel._measure_ids()
    except Exception:  # noqa: BLE001, S110 — 没有面板时用文档里的
        pass
    return names + [n + "_rate" for n in names]


def controller_choices(vals=None):
    """控制器对话框的候选：打开着的面板的模型里的运动副（id, 类型）和测量量；没有面板时用控制器里记着的"""
    from freecad_addon.core import mbd_study as ST
    from freecad_addon.gui import mbd_assembly_panel as MP

    panel = next((p for p in reversed(MP._CURRENT) if getattr(p, "model", None)), None)
    if panel is not None:
        model = panel.model
        joints = [(j["id"], j["type"]) for j in model["joints"]]
        joints += [(e["joint"]["id"], e["joint"]["type"]) for e in panel.elements if e["type"] == "joint"]
        measures = [m["id"] for m in ST.joint_measures({"joints": [{"id": j, "type": t} for j, t in joints]})]
        measures += [e["id"] for e in panel.elements if e["type"] in ("point_distance", "point_distance_rate")]
        return joints, measures
    acts = (vals or {}).get("actuators") or []
    return [(a["joint"], "revolute") for a in acts], []


def edit_object(obj) -> bool:
    """模型树里双击力元 → 改参数的对话框（对标 Adams 双击修改）；改完写回文档对象"""
    import FreeCAD as App
    import FreeCADGui as Gui

    from freecad_addon.fc import mbd_doc as MD

    if obj.ElementType == "cable":                        # 绳索（ADR-0230）：点不改（要换点删掉重加），改刚度、自由长度、阻尼
        prm = MD._js(obj, "Params", {})
        pts = []
        for pt in prm.get("points", []):
            part = obj.Document.getObject(pt["part"]) if pt.get("part") else None
            g = MD._global(part, App.Vector(*pt["local"]))
            pts.append({"name": part.Label if part is not None else T("机架"), "body": "", "point_mm": [g.x, g.y, g.z]})
        dlg = CableDialog(Gui.getMainWindow(), obj.ElementId, pts, prm)
        if not dlg.exec() or not dlg.result_element:
            return True
        obj.Document.openTransaction(T("改绳索"))
        r = dlg.result_element
        obj.Params = json.dumps({**{k: v for k, v in r.items() if k not in ("id", "type", "points")}, "points": prm["points"]},
                                ensure_ascii=False)
        obj.Document.commitTransaction()
        obj.recompute()
        return True
    if obj.ElementType == "bearing":                      # 轴承（ADR-0230）
        prm = MD._js(obj, "Params", {})
        joints, _m = controller_choices()
        if prm.get("joint") and all(j != prm["joint"] for j, _t in joints):
            joints = [*joints, (prm["joint"], "revolute")]
        vals = dict(prm)
        if "joint" not in prm:
            c = MD._global(obj.PartI, obj.PointI)
            a = MD._global_dir(obj.PartI, obj.AxisI)
            vals |= {"body_i": "ground" if obj.PartI is None else obj.PartI.Label,
                     "body_j": obj.PartJ.Label if obj.PartJ is not None else "", "point_mm": [c.x, c.y, c.z], "axis": [a.x, a.y, a.z]}
        dlg = BearingDialog(Gui.getMainWindow(), obj.ElementId, joints, None, (), vals)
        dlg.house.setEnabled(False)
        if not dlg.exec() or not dlg.result_element:
            return True
        obj.Document.openTransaction(T("改轴承"))
        r = dlg.result_element
        if "joint" in prm:
            obj.Params = json.dumps({k: v for k, v in r.items() if k not in ("id", "type")}, ensure_ascii=False)
        else:
            obj.AxisI = MD._local_dir(obj.PartI, r["axis"])
            obj.Params = json.dumps({k: v for k, v in r.items() if k not in MD.BEARING_GEOM}, ensure_ascii=False)
        obj.Document.commitTransaction()
        obj.recompute()
        return True
    if obj.ElementType in MD.PARAM_ONLY:                 # 电机等（ADR-0230）：没有几何，整条在 Params 里
        vals = {"id": obj.ElementId, "type": obj.ElementType, **MD._js(obj, "Params", {})}
        joints, _m = controller_choices()
        if vals.get("joint") and all(j != vals["joint"] for j, _t in joints):
            joints = [*joints, (vals["joint"], "revolute")]
        cls = {"belt": BeltDialog, "chain": ChainDialog}.get(obj.ElementType, MotorDialog)
        dlg = cls(Gui.getMainWindow(), obj.ElementId, joints, vals)
        if not dlg.exec() or not dlg.result_element:
            return True
        obj.Document.openTransaction({"belt": T("改皮带"), "chain": T("改链")}.get(obj.ElementType, T("改电机")))
        obj.Params = json.dumps({k: v for k, v in dlg.result_element.items() if k not in ("id", "type")}, ensure_ascii=False)
        obj.Document.commitTransaction()
        obj.recompute()
        return True
    pi, pj = MD.points(obj)
    def end(p):
        return {"name": p.Label if p is not None else T("机架"), "body": "", "point_mm": None}
    a, b = end(obj.PartI), end(obj.PartJ)
    a["point_mm"], b["point_mm"] = list(pi), list(pj)
    parent = Gui.getMainWindow()
    study = next((p for p in obj.InList if MD.is_study(p)), None)
    t_end = study.EndTime if study is not None else 1.0
    if obj.ElementType == "spring_damper":
        dlg = SpringDialog(parent, obj.ElementId, a, b, {"stiffness_n_per_mm": obj.Stiffness, "damping_n_s_per_mm": obj.Damping,
                                                           "free_length_mm": obj.FreeLength, "preload_n": obj.Preload})
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        obj.Document.openTransaction(T("改弹簧"))
        obj.Stiffness, obj.Damping = e["stiffness_n_per_mm"], e["damping_n_s_per_mm"]
        obj.FreeLength, obj.Preload = e["free_length_mm"], e["preload_n"]
    elif obj.ElementType in ("force", "torque"):
        d = obj.Direction
        a["part"] = obj.PartI.Name if obj.PartI is not None else None
        ref = getattr(obj, "RefPart", None)
        dlg = ForceDialog(parent, obj.ElementId, a, [d.x, d.y, d.z], t_end, _variables(obj), obj.Magnitude, obj.ElementType,
                          getattr(obj, "BodyFixed", False), assembly_parts(study.Assembly if study is not None else None),
                          ref.Name if ref is not None else None)
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        keys = ("tx_n_m", "ty_n_m", "tz_n_m") if obj.ElementType == "torque" else ("fx_n", "fy_n", "fz_n")
        mag, direction = MD._split_force([e[k] for k in keys])
        obj.Document.openTransaction(T("改力矩") if obj.ElementType == "torque" else T("改力"))
        obj.Direction, obj.Magnitude = App.Vector(*direction), mag
        obj.BodyFixed = e["frame"] == "body"
        if hasattr(obj, "RefPart"):
            obj.RefPart = obj.Document.getObject(e["ref_part"]) if e.get("ref_part") else None
    elif obj.ElementType == "bushing":
        vals = {key: list(getattr(obj, prop)) for prop, key in MD.BUSHING_KEYS}
        at = {"name": b["name"], "body": "", "point_mm": list(pi)}
        vals["body_i"] = "i" if obj.PartI is not None else "ground"
        dlg = BushingDialog(parent, obj.ElementId, at, [("i", a["name"])] if obj.PartI is not None else [], vals)
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        obj.Document.openTransaction(T("改衬套"))
        for prop, key in MD.BUSHING_KEYS:
            setattr(obj, prop, App.Vector(*e[key]))
    elif obj.ElementType == "field":
        vals = dict(MD._js(obj, "Params", {}))
        vals["body_i"] = "i" if obj.PartI is not None else "ground"
        at = {"name": b["name"], "body": "", "point_mm": list(pi)}
        dlg = FieldDialog(parent, obj.ElementId, at, [("i", a["name"])] if obj.PartI is not None else [], vals)
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        obj.Document.openTransaction(T("改场力"))
        obj.Params = json.dumps({k: e[k] for k in MD.FIELD_KEYS if k in e})
    elif obj.ElementType == "controller":
        vals = MD._js(obj, "Params", {})
        joints, measures = controller_choices(vals)
        dlg = ControllerDialog(parent, obj.ElementId, joints, measures, vals)
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        obj.Document.openTransaction(T("改控制器"))
        obj.Params = json.dumps({"controller": e["controller"], "actuators": e["actuators"]}, ensure_ascii=False)
    elif obj.ElementType == "beam":
        y = MD._global_dir(obj.PartI, obj.AxisI)
        vals = {**MD._js(obj, "Params", {}), "y_axis": [y.x, y.y, y.z]}
        dlg = BeamDialog(parent, obj.ElementId, a, b, vals)
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        obj.Document.openTransaction(T("改梁"))
        obj.AxisI = MD._local_dir(obj.PartI, e["y_axis"])
        obj.Params = json.dumps({k: v for k, v in e.items() if k not in MD.BEAM_GEOM})
    elif obj.ElementType == "rotational_spring_damper":
        here = {"id": obj.ElementId, "body_i": a["name"], "body_j": b["name"], "axis": [0, 0, 1], "point_mm": [0, 0, 0]}
        dlg = TorsionDialog(parent, obj.ElementId, [here], {"stiffness_n_m_per_deg": obj.RotStiffness,
                                                            "damping_n_m_s_per_deg": obj.RotDamping,
                                                            "free_angle_deg": obj.FreeAngle, "preload_n_m": obj.RotPreload})
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        obj.Document.openTransaction(T("改扭簧"))
        obj.RotStiffness, obj.RotDamping = e["stiffness_n_m_per_deg"], e["damping_n_m_s_per_deg"]
        obj.FreeAngle, obj.RotPreload = e["free_angle_deg"], e["preload_n_m"]
    elif obj.ElementType == "contact":
        dlg = ContactDialog(parent, obj.ElementId, obj.PartI, obj.PartJ, {"stiffness_n_per_mm": obj.Stiffness, "exponent": obj.Exponent,
                                                                          "damping_n_s_per_mm": obj.Damping,
                                                                          "penetration_mm": obj.Penetration, "friction": obj.Friction})
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        obj.Document.openTransaction(T("改接触"))
        obj.Stiffness, obj.Exponent, obj.Damping = e["stiffness_n_per_mm"], e["exponent"], e["damping_n_s_per_mm"]
        obj.Penetration, obj.Friction = e["penetration_mm"], e["friction"]
    elif obj.ElementType == "joint":
        c, ai, aj = MD.joint_axes(obj)
        pre = {"joint_type": obj.JointType, "part_i": obj.PartI.Name if obj.PartI else None,
               "part_j": obj.PartJ.Name if obj.PartJ else None, "point_mm": list(c), "axis_i": list(ai),
               "axis_j": list(aj) if aj is not None else None}
        study_parts = _assembly_parts(study.Assembly) if study is not None else []
        dlg = JointDialog(parent, obj.ElementId, study_parts, pre, editing=True)
        if not dlg.exec() or not dlg.result_element:
            return True
        e = dlg.result_element
        obj.Document.openTransaction(T("改运动副"))
        obj.PointI = MD._local(obj.PartI, e["point_mm"])
        if obj.JointType not in MD.NO_AXIS:
            obj.AxisI = MD._local_dir(obj.PartI, e.get("axis_i") or e["axis"])
        if "axis_j" in e:
            obj.AxisJ = MD._local_dir(obj.PartJ, e["axis_j"])
    else:
        QtWidgets.QMessageBox.information(parent, T("测量"), T("测量没有参数可改；要换点就删掉重加。不参加计算可以去掉“Active”勾。"))
        return True
    obj.Document.commitTransaction()
    obj.recompute()
    return True


def _vec(text, name):
    parts = [p for p in text.replace("，", ",").replace(",", " ").split() if p]
    if len(parts) != 3:
        raise ValueError(f"{name}要三个数（x y z）")
    try:
        return [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"{name}要三个数（x y z）") from exc


class MarkerDialog(_Form):
    """标记点（对标 Adams 1.3 Marker）：零件、原点、z 轴方向（地面系，装配位置）；选中的顶点 / 面 / 边预先填好"""

    def __init__(self, parent, mid, parts, part=None, origin=None, z=None, editing=False):
        super().__init__(parent, "改标记点" if editing else "加标记点")
        self.mid = self.row("名字", QtWidgets.QLineEdit(mid))
        self.mid.setReadOnly(editing)
        self.part = self.row("在哪个零件上", QtWidgets.QComboBox())
        self.part.addItem(T("机架（地面）"), None)
        for name, label in parts:
            self.part.addItem(label, name)
        if part is not None:
            i = self.part.findData(part)
            if i >= 0:
                self.part.setCurrentIndex(i)
        self.origin = self.row("原点 x y z（mm）", QtWidgets.QLineEdit(" ".join(f"{v:.6g}" for v in (origin or (0, 0, 0)))))
        self.z = self.row("z 轴方向 x y z", QtWidgets.QLineEdit(" ".join(f"{v:.6g}" for v in (z or (0, 0, 1)))))
        info = QtWidgets.QLabel(T("坐标是地面系、装配位置；标记点存成零件坐标，零件动它跟着动。"
                                  "选面放在面中心、z 沿法向；选圆边放在圆心、z 沿轴；选顶点放在那一点。"))
        info.setWordWrap(True)                              # 0.7.5：不换行时英文说明把对话框撑成整屏宽
        self.lay.insertWidget(1, info)
        self.setMaximumWidth(560)

    def build(self):
        z = _vec(self.z.text(), "z 轴方向")
        if math.hypot(*z) < 1e-12:
            raise ValueError("z 轴方向不能是零向量")
        mid = self.mid.text().strip()
        if not mid or not mid[0].isalpha() or not all(c.isalnum() or c in "_-" for c in mid):
            raise ValueError("名字要字母开头，只用字母、数字、_ -")
        return {"id": mid, "part": self.part.currentData(), "origin_mm": _vec(self.origin.text(), "原点"), "z": z}


_JOINT_HINTS = {"universal": "万向副：零件 i、j 各有一根十字轴，两根轴垂直、交在中心点；约束三个移动和一个转动，留下绕两根轴的两个转动",
                "planar": "平面副：零件 j 贴着零件 i 上的一个平面滑动、绕法向转；轴 i 填平面法向",
                "point_on_plane": "点在面上：零件 j 上的中心点始终在零件 i 上过中心点、法向为轴 i 的平面里（只有法向反力）",
                "point_on_line": "点在线上：零件 j 上的中心点始终在零件 i 上过中心点、方向为轴 i 的直线上",
                "parallel_axes": "轴平行：零件 j 上的轴 i 方向始终和零件 i 上的平行（约束两个转动）",
                "perpendicular_axes": "轴垂直：零件 i 上的轴 i 和零件 j 上的轴 j 始终垂直（约束一个转动）",
                "orientation": "方向一致：零件 j 始终和零件 i 方向相同（约束三个转动，三个移动放开）；只要选两个零件，中心点只用来画符号",
                "constant_velocity": "恒速副（等速万向节）：零件 i 的轴 i 和零件 j 的轴 j 是两根传动轴，交在中心点；不论两轴夹角多大，"
                                     "两根轴转速始终相同（万向副只有两轴共线时才等速）；两轴夹角要小于 90°"}


class JointDialog(_Form):
    """加 / 改运动副（0.7.6，对标 Adams 1.4 Joint、1.5 Joint Primitives）：万向、恒速（ADR-0198）、平面和五种基本副（含方向一致，ADR-0195）。
    两个零件、中心点、轴都是地面系、装配位置；在三维里先选的面 / 圆边 / 直边 / 顶点预先填好"""

    def __init__(self, parent, eid, parts, pre=None, editing=False):
        from freecad_addon.fc import mbd_doc as MD

        super().__init__(parent, "改运动副" if editing else "加运动副")
        pre = pre or {}
        self.eid = self.row("名字", QtWidgets.QLineEdit(eid))
        self.eid.setReadOnly(editing)
        self.kind = self.row("类型", QtWidgets.QComboBox())
        for k in MD.JOINT_TYPES:
            self.kind.addItem(T(MD.JOINT_LABEL[k]), k)
        if pre.get("joint_type") in MD.JOINT_TYPES:
            self.kind.setCurrentIndex(MD.JOINT_TYPES.index(pre["joint_type"]))
        self.kind.setEnabled(not editing)
        self.part_i = self.row("零件 i", QtWidgets.QComboBox())
        self.part_j = self.row("零件 j", QtWidgets.QComboBox())
        for box, key in ((self.part_i, "part_i"), (self.part_j, "part_j")):
            box.addItem(T("机架（地面）"), None)
            for name, label in parts:
                box.addItem(label, name)
            k = box.findData(pre.get(key))
            if k >= 0:
                box.setCurrentIndex(k)
            box.setEnabled(not editing)
        vec = lambda v, d: " ".join(f"{x:.6g}" for x in (v if v is not None else d))
        self.point = self.row("中心点 x y z（mm）", QtWidgets.QLineEdit(vec(pre.get("point_mm"), (0, 0, 0))))
        self.axis_i = self.row("轴 i x y z", QtWidgets.QLineEdit(vec(pre.get("axis_i"), (0, 0, 1))))
        self.axis_j = self.row("轴 j x y z", QtWidgets.QLineEdit(vec(pre.get("axis_j"), (1, 0, 0))))
        self.hint = QtWidgets.QLabel()
        self.hint.setWordWrap(True)
        self.lay.insertWidget(1, self.hint)
        self.kind.currentIndexChanged.connect(lambda *_: self._kind_changed())
        self._kind_changed()
        self.setMaximumWidth(560)

    def _kind_changed(self):
        from freecad_addon.fc import mbd_doc as MD

        k = self.kind.currentData()
        two = k in MD.TWO_AXES
        self.axis_j.setEnabled(two)
        self.axis_i.setEnabled(k not in MD.NO_AXIS)
        self.form.labelForField(self.axis_i).setText(T("轴 i x y z") if two else T("轴 x y z"))
        self.hint.setText(T(_JOINT_HINTS[k]) + T("。坐标是地面系、装配位置；先在三维里选面 / 圆边 / 直边，中心和轴会自动填好。"))

    def build(self):
        from freecad_addon.fc import mbd_doc as MD

        eid = self.eid.text().strip()
        if not eid or not eid[0].isalpha() or not all(c.isalnum() or c in "_-" for c in eid):
            raise ValueError("名字要字母开头，只用字母、数字、_ -")
        k = self.kind.currentData()
        pi, pj = self.part_i.currentData(), self.part_j.currentData()
        if pi == pj:
            raise ValueError("零件 i 和零件 j 要不同" if pi else "运动副两边不能都是机架")
        e = {"id": eid, "type": "joint", "joint_type": k, "part_i": pi, "part_j": pj,
             "point_mm": _vec(self.point.text(), "中心点")}
        if k in MD.NO_AXIS:                                  # 方向一致（ADR-0195）不要轴
            return e
        ai = _vec(self.axis_i.text(), "轴 i")
        if math.hypot(*ai) < 1e-12:
            raise ValueError("轴的方向不能是零向量")
        if k in MD.TWO_AXES:
            aj = _vec(self.axis_j.text(), "轴 j")
            if math.hypot(*aj) < 1e-12:
                raise ValueError("轴的方向不能是零向量")
            cos = sum(a * b for a, b in zip(ai, aj, strict=True)) / (math.hypot(*ai) * math.hypot(*aj))
            if k == "constant_velocity":                     # ADR-0198：两根传动轴，夹角小于 90°
                if cos < 1e-6:
                    raise ValueError(T("恒速副两根轴的夹角要小于 90°（现在 {:.4g}°）").format(
                        math.degrees(math.acos(max(-1, min(1, cos))))))
            elif abs(cos) > 1e-6:
                raise ValueError(T("轴 i 和轴 j 要垂直（现在夹角 {:.4g}°）").format(math.degrees(math.acos(max(-1, min(1, cos))))))
            e["axis_i"], e["axis_j"] = ai, aj
        else:
            e["axis"] = ai
        return e


def edit_marker(obj) -> bool:
    """模型树里双击标记点 → 改零件、原点、方向"""
    import FreeCAD as App
    import FreeCADGui as Gui

    from freecad_addon.fc import mbd_markers as MM

    g = MM.global_placement(obj)
    z = g.Rotation.multVec(App.Vector(0, 0, 1))
    study = next((p for p in obj.InList if getattr(getattr(p, "Proxy", None), "Type", "") == "WqMbdStudy"), None)
    parts = _assembly_parts(study.Assembly) if study is not None else []
    dlg = MarkerDialog(Gui.getMainWindow(), obj.MarkerId, parts, obj.Part.Name if obj.Part else None, list(g.Base), [z.x, z.y, z.z],
                       editing=True)
    if not dlg.exec() or not dlg.result_element:
        return True
    r = dlg.result_element
    part = obj.Document.getObject(r["part"]) if r["part"] else None
    obj.Document.openTransaction(T("改标记点"))
    gp = App.Placement(App.Vector(*r["origin_mm"]), MM.frame(r["z"]))
    obj.Part = part
    obj.Local = (part.getGlobalPlacement() if part else App.Placement()).inverse().multiply(gp)
    obj.Document.commitTransaction()
    obj.recompute()
    obj.Document.recompute()
    return True


def _assembly_parts(assembly):
    """装配体顶层的零件 → [(对象名, 显示名)]（标记点能放的地方）"""
    from freecad_addon.fc.mbd_assembly import _members

    out = []
    for o in _members(assembly):
        is_part = o.isDerivedFrom("Part::Feature") or o.TypeId in ("App::Link", "App::Part", "PartDesign::Body")
        if is_part and any(p is assembly for p in o.InList):
            out.append((o.Name, o.Label))
    return out


class PartPropsDialog(QtWidgets.QDialog):
    """零件属性（对标 Adams 1.2 Modify Body / Mass Properties）：质量、质心、对质心的惯性张量（地面系、装配位置），
    来源、主惯量；可以改（存成“用户填写”），可以恢复原来的（模板值或按材料算）"""

    def __init__(self, parent, label, cur, material=None):
        from freecad_addon.fc import mbd_massprops as MP

        super().__init__(parent)
        self.setWindowTitle(T("零件属性：{}").format(label))
        self.result_action, self.values = None, None
        lay = QtWidgets.QVBoxLayout(self)
        src = QtWidgets.QLabel(T("现在用的：{}").format(T(cur.get("source") or "")))
        src.setWordWrap(True)
        lay.addWidget(src)
        if cur.get("problems"):
            p = QtWidgets.QLabel("\n".join(T(x) for x in cur["problems"]))
            p.setWordWrap(True)
            lay.addWidget(p)
        if material and cur.get("kind") != "material" and not material.get("problems"):
            lay.addWidget(QtWidgets.QLabel(T("按材料算是 {} kg").format(f"{material['mass_kg']:.6g}")))
        form = QtWidgets.QFormLayout()
        lay.addLayout(form)
        self.mass = QtWidgets.QLineEdit(f"{cur['mass_kg']:.9g}")
        form.addRow(T("质量 kg"), self.mass)
        # 数值噪声（1e-16 mm、1e-22 kg·m² 这类）显示成 0，不然看着像有值（0.7.4 录屏查出）
        self.cm = QtWidgets.QLineEdit(" ".join(f"{(0.0 if abs(v) < 1e-9 else v):.9g}" for v in cur["cm_mm"]))
        form.addRow(T("质心 x y z（mm，地面系）"), self.cm)
        I = [list(r) for r in cur["inertia_kg_m2"]]
        top = max(abs(I[k][k]) for k in range(3)) or 1.0
        I = [[0.0 if abs(x) < 1e-12 * top else x for x in r] for r in I]
        self.inertia = {}
        for name, (r, c) in (("Ixx", (0, 0)), ("Iyy", (1, 1)), ("Izz", (2, 2)), ("Ixy", (0, 1)), ("Ixz", (0, 2)), ("Iyz", (1, 2))):
            w = QtWidgets.QLineEdit(f"{I[r][c]:.9g}")
            form.addRow(T("{}（kg·m²，对质心）").format(name), w)
            self.inertia[(r, c)] = w
            w.textChanged.connect(lambda *_: self._principal())
        self.princ = QtWidgets.QLabel("")
        self.princ.setWordWrap(True)
        lay.addWidget(self.princ)
        lay.addWidget(QtWidgets.QLabel(T("坐标都是地面系、装配位置；存进零件时换成零件坐标，零件挪了也对。")))
        self.err = QtWidgets.QLabel("")
        self.err.setWordWrap(True)
        lay.addWidget(self.err)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self.reset_btn = bb.addButton(T("恢复原来的"), QtWidgets.QDialogButtonBox.ResetRole)
        self.reset_btn.setEnabled(cur.get("kind") == "user")
        self.reset_btn.setToolTip(T("模板转来的零件回到模板值；其他零件回到按材料算"))
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        self.reset_btn.clicked.connect(self._reset)
        lay.addWidget(bb)
        self._MP = MP
        self._principal()

    def _tensor(self):
        I = [[0.0] * 3 for _ in range(3)]
        for (r, c), w in self.inertia.items():
            v = _num(w, "惯量")
            I[r][c] = I[c][r] = v
        return I

    def _principal(self):
        try:
            w, _v = self._MP.principal(self._tensor())
        except Exception:  # noqa: BLE001 — 正在输入（不是数、不是有限值）
            self.princ.setText("")
            return
        self.princ.setText(T("主惯量 {}、{}、{} kg·m²").format(*(f"{x:.6g}" for x in w)))

    def _ok(self):
        try:
            mass = _num(self.mass, "质量")
            cm = _vec(self.cm.text(), "质心")
            I = self._tensor()
            probs = self._MP.check(mass, I)
            if probs:
                raise ValueError("；".join(probs))
        except ValueError as exc:
            self.err.setText(T(str(exc)))
            return
        self.result_action, self.values = "set", {"mass_kg": mass, "cm_mm": cm, "inertia_kg_m2": I}
        self.accept()

    def _reset(self):
        self.result_action = "reset"
        self.accept()


class VideoDialog(_Form):
    """导出动画（对标 Adams 3.11）：帧率、分辨率、播放速度；可以只导出 PNG 图片序列"""

    def __init__(self, parent, t_end, speed, view_size):
        super().__init__(parent, "导出动画")
        self.t_end, self.view_size = t_end, view_size
        self.fps = self.row("帧率", QtWidgets.QComboBox())
        for v in (24, 30, 60):
            self.fps.addItem(f"{v} fps", v)
        self.fps.setCurrentIndex(1)
        self.size = self.row("分辨率", QtWidgets.QComboBox())
        self.size.addItem(T("和三维视图一样（{}×{}）").format(*view_size), tuple(view_size))
        for wh in ((1280, 720), (1920, 1080), (3840, 2160)):
            self.size.addItem(f"{wh[0]}×{wh[1]}", wh)
        self.speed = self.row("速度（1× 是真实时间）", QtWidgets.QComboBox())
        for v in (0.01, 0.1, 0.25, 0.5, 1.0, 2.0):
            self.speed.addItem(f"{v:g}×", v)
        i = self.speed.findData(speed)
        self.speed.setCurrentIndex(i if i >= 0 else self.speed.findData(1.0))
        self.png = self.row("只导出 PNG 图片序列", QtWidgets.QCheckBox())
        self.info = QtWidgets.QLabel("")
        self.lay.insertWidget(1, self.info)
        for w in (self.fps, self.speed):
            w.currentIndexChanged.connect(lambda *_: self._info())
        self._info()

    def _info(self):
        sec = self.t_end / self.speed.currentData()
        self.info.setText(T("视频长 {} s，约 {} 帧").format(f"{sec:.3g}", round(sec * self.fps.currentData()) + 1))

    def build(self):
        return {"fps": self.fps.currentData(), "size": self.size.currentData(), "speed": self.speed.currentData(),
                "png_only": self.png.isChecked()}
