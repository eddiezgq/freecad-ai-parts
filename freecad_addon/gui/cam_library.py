"""问渠CAM 刀具库窗口、机床窗口（ADR-0106 Q4a）。

- 刀具库：选库（示例库只读 + 用户文件夹里的库）；左边刀具表（按种类筛、按 id / 名称搜），右边分页编辑 cam-tool/1 的字段；
  新建（按种类给空模板）、复制、删除、导入 FreeCAD 刀具表（.fctl）；保存前核对（analysis.cam.tools.save），不合格不存、写明哪一项。
  空的格子不写进文件（不写 0）。
- 后处理配置（ADR-0150）：内置只读；“复制为我的配置”后改常用项，保存前核对（analysis.cam.postcfg.save_post），可用标准零件试出。
- 机床：列出示例与用户机床，看参数，在三维视图里画部件外形（各轴在 0 位）；“复制为我的机床”后改名称、来源、行程、快移、转速、功率、
  换刀时间，保存前核对（analysis.cam.machines.save_model）。
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import ClassVar

import FreeCAD
import FreeCADGui
from PySide import QtCore, QtWidgets

from analysis.cam import machines as M
from analysis.cam import postcfg as PC
from analysis.cam import tools as TL
from assist.i18n import lang, original
from assist.i18n import tr as T
from assist.i18n import tr_name as N
from freecad_addon.core import cam_tool_outline as O

KIND_CN = {"flat_endmill": "平底立铣刀", "ball_endmill": "球头刀", "bull_endmill": "牛鼻刀", "taper_endmill": "锥度立铣刀", "barrel_endmill": "圆弧段刀具（桶形刀）", "drill": "钻头", "center_drill": "中心钻",
           "chamfer_mill": "倒角刀", "face_mill": "面铣刀", "tap": "丝锥", "reamer": "铰刀", "thread_mill": "螺纹铣刀",
           "turn": "车刀", "groove": "切槽刀", "thread_turn": "螺纹车刀", "bore": "镗刀", "probe": "测头（直径 = 测针球直径）"}
# 基本页：(字段, 中文名, 小数位)；空 = 不写
BASIC = (("diameter_mm", "直径 mm", 3), ("corner_radius_mm", "圆角半径 mm", 3), ("flutes", "刃数", 0), ("flute_length_mm", "刃长 mm", 2),
         ("overall_length_mm", "总长 mm", 2), ("stickout_mm", "伸出长 mm", 2), ("shank_diameter_mm", "柄径 mm", 3),
         ("tip_angle_deg", "刀尖角 / 锥角 °", 2), ("tip_diameter_mm", "刀尖直径 mm", 3), ("pitch_mm", "螺距 mm", 4),
         ("thread_angle_deg", "牙型角 °", 2), ("taper_half_angle_deg", "半锥角 °（锥度立铣刀）", 3),
         ("segment_radius_mm", "大圆弧半径 mm（桶形刀）", 3), ("barrel_taper_deg", "锥角 °（锥形桶）", 3))
BARREL_FORMS = (("", "（不是桶形刀）"), ("tapered", "锥形桶"), ("tangent", "切线形"), ("lens", "透镜形"))   # ADR-0259
INSERT = (("nose_radius_mm", "刀尖圆弧 rε mm", 3), ("width_mm", "刃宽 mm", 3))
CUT_COLS = (("iso_group", "材料组"), ("vc_m_min.min", "vc 下限"), ("vc_m_min.max", "vc 上限"), ("fz_mm.min", "fz 下限"), ("fz_mm.max", "fz 上限"),
            ("f_mm_rev.min", "f 下限"), ("f_mm_rev.max", "f 上限"), ("ap_max_mm", "ap 上限"), ("ae_max_mm", "ae 上限"))


def _mw():
    return FreeCADGui.getMainWindow()


def _num(text: str):
    t = text.strip().replace("，", ".")
    if not t:
        return None
    v = float(t)
    return int(v) if v.is_integer() and "." not in t else v


def _fmt(v) -> str:
    return "" if v is None else f"{v:g}"


class ToolPreview(QtWidgets.QWidget):
    """刀具与刀柄的半剖面图（ADR-0324）：刀尖在下，刃部、刀杆、刀柄三色，标直径、刃长、伸出长；
    刀柄外形的每个点画成小方块，点中选中表格那一行，按住拖动改那个点（按 0.1 mm 取整）"""

    COLORS: ClassVar[dict] = {"cutter": (214, 170, 60), "shank": (168, 172, 180), "holder": (96, 112, 138)}
    HIT = 8

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.ol = None
        self.sel = -1
        self._drag = -1
        self.setMinimumSize(260, 380)

    def set_outline(self, ol, sel=-1):
        self.ol, self.sel = ol, sel
        self.update()

    def handles(self) -> list[tuple[float, float]]:
        h = (self.ol or {}).get("holder") or []
        return list(h[1:-1])

    def _xf(self):
        """(比例, 中线 x, 刀尖 y)：整个外形装进窗口，左右对称"""
        pts = [p for k in ("cutter", "shank", "holder") for p in (self.ol or {}).get(k) or []]
        rmax = max([abs(r) for r, _z in pts] + [1.0])
        zmax = max([z for _r, z in pts] + [1.0])
        m = 46
        s = min((self.width() - 2 * m) / (2 * rmax), (self.height() - 2 * m) / zmax)
        return s, self.width() / 2, self.height() - m

    def to_px(self, r, z):
        s, cx, by = self._xf()
        return cx + r * s, by - z * s

    def to_rz(self, x, y):
        s, cx, by = self._xf()
        return (x - cx) / s, (by - y) / s

    def paintEvent(self, _ev):
        from PySide import QtGui

        qp = QtGui.QPainter(self)
        qp.setRenderHint(QtGui.QPainter.Antialiasing)
        qp.fillRect(self.rect(), QtGui.QColor(250, 250, 252))
        if not self.ol:
            return
        for k in ("holder", "shank", "cutter"):
            pl = self.ol.get(k) or []
            if len(pl) < 2:
                continue
            ring = [self.to_px(r, z) for r, z in pl] + [self.to_px(-r, z) for r, z in reversed(pl)]
            c = QtGui.QColor(*self.COLORS[k])
            qp.setBrush(c)
            qp.setPen(QtGui.QPen(c.darker(150), 1.2))
            qp.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in ring]))
        _s, cx, _by = self._xf()
        qp.setPen(QtGui.QPen(QtGui.QColor(120, 120, 120), 1, QtCore.Qt.DashDotLine))
        qp.drawLine(QtCore.QPointF(cx, 8), QtCore.QPointF(cx, self.height() - 8))
        self._dims(qp)
        for i, (r, z) in enumerate(self.handles()):
            x, y = self.to_px(r, z)
            qp.setPen(QtGui.QPen(QtGui.QColor(20, 20, 20), 1))
            qp.setBrush(QtGui.QColor(255, 200, 0) if i == self.sel else QtGui.QColor(255, 255, 255))
            qp.drawRect(QtCore.QRectF(x - 4, y - 4, 8, 8))
        qp.end()

    def _dims(self, qp):
        from PySide import QtGui

        d = self.ol.get("dims") or {}
        qp.setPen(QtGui.QPen(QtGui.QColor(30, 60, 160), 1))
        fm = qp.fontMetrics()
        if d.get("diameter_mm"):
            r = d["diameter_mm"] / 2
            (x0, y), (x1, _) = self.to_px(-r, 0), self.to_px(r, 0)
            y += 18
            qp.drawLine(QtCore.QPointF(x0, y), QtCore.QPointF(x1, y))
            txt = f"Ø{d['diameter_mm']:g}"
            qp.drawText(QtCore.QPointF((x0 + x1) / 2 - fm.horizontalAdvance(txt) / 2, y + 14), txt)
        x = self.width() - 40
        for k, off in (("flute_length_mm", 0), ("stickout_mm", 30)):
            if d.get(k):
                _, y0 = self.to_px(0, 0)
                _, y1 = self.to_px(0, d[k])
                qp.drawLine(QtCore.QPointF(x - off, y0), QtCore.QPointF(x - off, y1))
                qp.drawLine(QtCore.QPointF(x - off - 4, y1), QtCore.QPointF(x - off + 4, y1))
                txt = f"{d[k]:g}"
                qp.drawText(QtCore.QPointF(x - off - fm.horizontalAdvance(txt) / 2, y1 - 5), txt)   # 数字写在尺寸线上端

    def _hit(self, pos) -> int:
        best, bi = self.HIT, -1
        for i, (r, z) in enumerate(self.handles()):
            x, y = self.to_px(r, z)
            dd = max(abs(x - pos.x()), abs(y - pos.y()))
            if dd <= best:
                best, bi = dd, i
        return bi

    def mousePressEvent(self, ev):
        i = self._hit(ev.pos())
        if i >= 0:
            self._drag = i
            self.owner.select_profile_row(i)

    def mouseMoveEvent(self, ev):
        if self._drag >= 0:
            r, z = self.to_rz(ev.pos().x(), ev.pos().y())
            self.owner.move_profile_point(self._drag, abs(r), z)

    def mouseReleaseEvent(self, _ev):
        self._drag = -1


class ToolLibraryDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent or _mw())
        self.setWindowTitle(T("刀具库"))
        self.resize(1100, 640)
        self.lib, self.path, self.readonly, self.cur = None, None, True, None
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        self.libs = QtWidgets.QComboBox()
        self.libs.currentIndexChanged.connect(self._open_lib)
        top.addWidget(QtWidgets.QLabel(T("刀具库")))
        top.addWidget(self.libs, 1)
        for text, fn in ((T("新建刀具库…"), self.new_lib), (T("另存为…"), self.save_as), (T("导入 FreeCAD 刀具表…"), self.import_fctl)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(lambda _=False, f=fn: f())            # clicked 带的 False 不能当名字传进去（ADR-0309）
            top.addWidget(b)
        lay.addLayout(top)
        split = QtWidgets.QSplitter()
        left = QtWidgets.QWidget()
        ll = QtWidgets.QVBoxLayout(left)
        fl = QtWidgets.QHBoxLayout()
        self.kind_filter = QtWidgets.QComboBox()
        self.kind_filter.addItem(T("全部种类"), "")
        for k in TL.TOOL_KINDS:
            self.kind_filter.addItem(T(KIND_CN[k]), k)
        self.kind_filter.currentIndexChanged.connect(self._fill_table)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText(T("按 id、名称搜"))
        self.search.textChanged.connect(self._fill_table)
        fl.addWidget(self.kind_filter)
        fl.addWidget(self.search, 1)
        ll.addLayout(fl)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([T("刀号"), "id", T("种类"), T("直径 / 刀片"), T("名称"), T("来源")])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._select)
        ll.addWidget(self.table, 1)
        bl = QtWidgets.QHBoxLayout()
        self.new_kind = QtWidgets.QComboBox()
        for k in TL.TOOL_KINDS:
            self.new_kind.addItem(T(KIND_CN[k]), k)
        self.btn_new = QtWidgets.QPushButton(T("新建刀具"))
        self.btn_new.clicked.connect(lambda _=False: self.new_tool())
        self.btn_copy = QtWidgets.QPushButton(T("复制"))
        self.btn_copy.clicked.connect(lambda _=False: self.copy_tool())
        self.btn_del = QtWidgets.QPushButton(T("删除"))
        self.btn_del.clicked.connect(lambda _=False: self.delete_tool())
        for w in (self.new_kind, self.btn_new, self.btn_copy, self.btn_del):
            bl.addWidget(w)
        ll.addLayout(bl)
        split.addWidget(left)
        self.tabs = QtWidgets.QTabWidget()
        self._build_form()
        split.addWidget(self.tabs)
        split.setSizes([480, 620])
        lay.addWidget(split, 1)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        bot = QtWidgets.QHBoxLayout()
        bot.addStretch(1)
        self.btn_save = QtWidgets.QPushButton(T("保存刀具库"))
        self.btn_save.clicked.connect(lambda _=False: self.save())
        close = QtWidgets.QPushButton(T("关闭"))
        close.clicked.connect(self.accept)
        bot.addWidget(self.btn_save)
        bot.addWidget(close)
        lay.addLayout(bot)
        self._reload_libs()

    # ---- 表单
    def _build_form(self):
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.f_id, self.f_name, self.f_number = QtWidgets.QLineEdit(), QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
        self.f_kind = QtWidgets.QComboBox()
        for k in TL.TOOL_KINDS:
            self.f_kind.addItem(T(KIND_CN[k]), k)
        f.addRow("id", self.f_id)
        f.addRow(T("刀号"), self.f_number)
        f.addRow(T("名称"), self.f_name)
        f.addRow(T("种类"), self.f_kind)
        self.f_basic = {}
        for key, cn, _nd in BASIC:
            e = QtWidgets.QLineEdit()
            e.setPlaceholderText(T("空 = 不写"))
            f.addRow(T(cn), e)
            self.f_basic[key] = e
        self.f_form = QtWidgets.QComboBox()           # 圆弧段刀具形状（ADR-0259）
        for k, cn in BARREL_FORMS:
            self.f_form.addItem(T(cn), k)
        f.addRow(T("桶形刀形状"), self.f_form)
        self.tabs.addTab(w, T("基本"))
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.f_insert = {}
        for key, cn, _nd in INSERT:
            e = QtWidgets.QLineEdit()
            f.addRow(T(cn), e)
            self.f_insert[key] = e
        self.f_iso5608 = QtWidgets.QLineEdit()
        self.f_iso5608.setPlaceholderText("PCLNR 2525 M 12")
        self.f_f = QtWidgets.QLineEdit()
        f.addRow(T("车刀刀杆 ISO 5608 代号"), self.f_iso5608)
        f.addRow(T("刀尖偏距 f mm（厂家样本）"), self.f_f)
        self.tabs.addTab(w, T("刀片与刀杆"))
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        self.cut = QtWidgets.QTableWidget(0, len(CUT_COLS))
        self.cut.setHorizontalHeaderLabels([T(c) for _k, c in CUT_COLS])
        v.addWidget(QtWidgets.QLabel(T("每个材料组（ISO P / M / K / N / S / H）一行，按刀具样本填；空的格子不写")))
        v.addWidget(self.cut, 1)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QPushButton(T("加一行"))
        add.clicked.connect(lambda: self.cut.insertRow(self.cut.rowCount()))
        rm = QtWidgets.QPushButton(T("删所选行"))
        rm.clicked.connect(lambda: [self.cut.removeRow(r) for r in sorted({i.row() for i in self.cut.selectedIndexes()}, reverse=True)])
        row.addWidget(add)
        row.addWidget(rm)
        row.addStretch(1)
        v.addLayout(row)
        self.tabs.addTab(w, T("切削参数"))
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        self.f_src_kind = QtWidgets.QComboBox()
        for k, cn in (("catalog", "厂家样本"), ("enterprise", "企业自己的刀具表"), ("measured", "实测"), ("example", "虚构示例")):
            self.f_src_kind.addItem(T(cn), k)
        self.f_src_ref, self.f_src_page = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
        self.f_src_ref.setPlaceholderText(T("样本名称、版本，或企业刀具表编号"))
        f.addRow(T("来源"), self.f_src_kind)
        f.addRow(T("出处"), self.f_src_ref)
        f.addRow(T("页码"), self.f_src_page)
        self.tabs.addTab(w, T("来源"))
        self._build_shape_tab()
        for e in [*self.f_basic.values(), self.f_id]:
            e.textChanged.connect(self._refresh_preview)
        for c in (self.f_kind, self.f_form):
            c.currentIndexChanged.connect(self._refresh_preview)

    def _build_shape_tab(self):
        """外形与刀柄（ADR-0324）：左边半剖面图，右边刀柄外形的点表"""
        w = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(w)
        self.preview = ToolPreview(self)
        h.addWidget(self.preview, 3)
        right = QtWidgets.QVBoxLayout()
        f = QtWidgets.QFormLayout()
        self.f_hid, self.f_hname = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
        self.f_hid.setPlaceholderText("BT40-ER32-070")
        f.addRow(T("刀柄 id"), self.f_hid)
        f.addRow(T("刀柄名称"), self.f_hname)
        right.addLayout(f)
        right.addWidget(QtWidgets.QLabel(T("刀柄外形：从夹刀端往上，每行一个点（半径，离刀尖的距离）")))
        self.prof = QtWidgets.QTableWidget(0, 2)
        self.prof.setHorizontalHeaderLabels([T("半径 mm"), T("离刀尖 mm")])
        self.prof.itemChanged.connect(self._refresh_preview)
        self.prof.itemSelectionChanged.connect(self._refresh_preview)
        right.addWidget(self.prof, 1)
        row = QtWidgets.QHBoxLayout()
        b_add = QtWidgets.QPushButton(T("加一点"))
        b_add.clicked.connect(lambda _=False: self.add_profile_point())
        b_rm = QtWidgets.QPushButton(T("删所选点"))
        b_rm.clicked.connect(lambda _=False: self.remove_profile_points())
        for b in (b_add, b_rm):
            row.addWidget(b)
        right.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.b_from_model = QtWidgets.QPushButton(T("从三维模型取…"))
        self.b_from_model.setToolTip(T("先在 FreeCAD 里选中刀柄模型（Z 轴是刀轴、夹刀端在下面；厂家的 STEP 导进来就行），"
                                       "按过刀轴的剖面取外包络；夹刀端放在伸出长处"))
        self.b_from_model.clicked.connect(lambda _=False: self.profile_from_selection())
        self.f_hflip = QtWidgets.QCheckBox(T("模型夹刀端朝上"))
        row.addWidget(self.b_from_model)
        row.addWidget(self.f_hflip)
        right.addLayout(row)
        self.shape_note = QtWidgets.QLabel("")
        self.shape_note.setWordWrap(True)
        right.addWidget(self.shape_note)
        h.addLayout(right, 2)
        self.tabs.insertTab(1, w, T("外形与刀柄"))

    # ---- 外形与刀柄（ADR-0324）
    def _prof_rows(self) -> list[list[float]]:
        out = []
        for r in range(self.prof.rowCount()):
            a, b = self.prof.item(r, 0), self.prof.item(r, 1)
            ra, zb = _num(a.text()) if a else None, _num(b.text()) if b else None
            if ra is None and zb is None:
                continue
            if ra is None or zb is None:
                raise ValueError(T("刀柄外形第 {} 行少一个数").format(r + 1))
            out.append([ra, zb])
        return out

    def _set_prof(self, pts):
        self._filling = True
        try:
            self.prof.setRowCount(len(pts))
            for i, (r, z) in enumerate(pts):
                self.prof.setItem(i, 0, QtWidgets.QTableWidgetItem(_fmt(r)))
                self.prof.setItem(i, 1, QtWidgets.QTableWidgetItem(_fmt(z)))
        finally:
            self._filling = False
        self._refresh_preview()

    def _refresh_preview(self, *_a):
        if getattr(self, "_filling", False) or not hasattr(self, "preview"):
            return
        try:
            t = self.form_tool()
        except ValueError as exc:
            self.shape_note.setText(T("有数填得不对：{}").format(exc))
            return
        self.preview.set_outline(O.outline(t), self.prof.currentRow())
        msgs = O.check_profile(t) + O.outline(t)["notes"]
        self.shape_note.setText("\n".join(T(m) for m in msgs))

    def select_profile_row(self, i):
        self.prof.selectRow(i)

    def move_profile_point(self, i, r, z):
        """拖动刀柄外形的第 i 个点：按 0.1 mm 取整；离刀尖的距离夹在前后两点之间（不改顺序）"""
        pts = self._prof_rows()
        if not 0 <= i < len(pts):
            return
        lo = pts[i - 1][1] if i > 0 else 0.0
        hi = pts[i + 1][1] if i + 1 < len(pts) else math.inf
        pts[i] = [round(max(r, 0.0), 1), round(min(max(z, lo), hi), 1)]
        self._set_prof(pts)
        self.prof.selectRow(i)

    def add_profile_point(self):
        """在所选点后面加一点（没选就加在最后）：与所选点同半径、往上 10 mm"""
        pts = self._prof_rows()
        i = self.prof.currentRow()
        i = len(pts) - 1 if i < 0 or i >= len(pts) else i
        if not pts:
            stick = _num(self.f_basic["stickout_mm"].text()) or 0.0
            sd = _num(self.f_basic["shank_diameter_mm"].text()) or _num(self.f_basic["diameter_mm"].text()) or 10.0
            pts = [[sd, stick]]
            i = 0
        else:
            nz = pts[i][1] + 10.0 if i + 1 >= len(pts) else (pts[i][1] + pts[i + 1][1]) / 2
            pts.insert(i + 1, [pts[i][0], nz])
            i += 1
        self._set_prof(pts)
        self.prof.selectRow(i)

    def remove_profile_points(self):
        rows = sorted({x.row() for x in self.prof.selectedIndexes()}, reverse=True)
        pts = self._prof_rows()
        for r in rows:
            if r < len(pts):
                pts.pop(r)
        self._set_prof(pts)

    def profile_from_selection(self, shape=None) -> bool:
        """选中的模型 → 刀柄外形（ADR-0324）"""
        from freecad_addon.fc import cam_holder_shape as HS

        if shape is None:
            sel = FreeCADGui.Selection.getSelection()
            if not sel or not hasattr(sel[0], "Shape"):
                self.shape_note.setText(T("先在 FreeCAD 里选中刀柄模型"))
                return False
            shape = sel[0].Shape
        stick = _num(self.f_basic["stickout_mm"].text()) or 0.0
        try:
            pts = HS.profile_from_shape(shape, stick, self.f_hflip.isChecked())
        except HS.HolderShapeError as exc:
            self.shape_note.setText(T(str(exc)))
            return False
        self._set_prof(pts)
        return True

    def _show(self, t: dict | None):
        self.cur = t
        t = t or {}
        self.f_id.setText(t.get("id", ""))
        self.f_name.setText(N(t.get("name", "")))
        self.f_number.setText(_fmt(t.get("number")))
        self.f_kind.setCurrentIndex(max(self.f_kind.findData(t.get("kind", "flat_endmill")), 0))
        for key, e in self.f_basic.items():
            e.setText(_fmt(t.get(key)))
        self.f_form.setCurrentIndex(max(self.f_form.findData(t.get("barrel_form", "")), 0))
        ins = t.get("insert") or {}
        for key, e in self.f_insert.items():
            e.setText(_fmt(ins.get(key)))
        self._filling = True
        h = t.get("holder") or {}
        self.f_iso5608.setText(h.get("iso5608", ""))
        self.f_f.setText(_fmt(h.get("f_mm")))
        self.f_hid.setText(h.get("id", ""))
        self.f_hname.setText(N(h.get("name", "")))
        rows = t.get("cutting") or []
        self.cut.setRowCount(len(rows))
        for r, c in enumerate(rows):
            for col, (key, _cn) in enumerate(CUT_COLS):
                a, _, b = key.partition(".")
                v = c.get(a)
                v = (v or {}).get(b) if b else v
                self.cut.setItem(r, col, QtWidgets.QTableWidgetItem(v if isinstance(v, str) else _fmt(v)))
        src = t.get("source") or {}
        self.f_src_kind.setCurrentIndex(max(self.f_src_kind.findData(src.get("kind", "enterprise")), 0))
        self.f_src_ref.setText(src.get("ref", ""))
        self.f_src_page.setText(str(src.get("page", "")))
        for w in (self.tabs,):
            w.setEnabled(bool(self.cur) and not self.readonly)
        self._filling = False
        self._set_prof(h.get("profile_mm") or [])

    def form_tool(self) -> dict:
        """表单 → 一把刀（空的不写）；表单里没有的字段（刀柄外形等）沿用原来的"""
        t = copy.deepcopy(self.cur or {})
        t["id"] = self.f_id.text().strip()
        t["kind"] = self.f_kind.currentData()
        for key, val in (("name", original(self.f_name.text().strip())), ("number", _num(self.f_number.text()))):
            if val in (None, ""):
                t.pop(key, None)
            else:
                t[key] = val
        for key, e in self.f_basic.items():
            v = _num(e.text())
            if v is None:
                t.pop(key, None)
            else:
                t[key] = v
        if self.f_form.currentData():
            t["barrel_form"] = self.f_form.currentData()
        else:
            t.pop("barrel_form", None)
        ins = dict(t.get("insert") or {})
        for k, e in self.f_insert.items():
            v = _num(e.text())
            if v is None:
                ins.pop(k, None)
            else:
                ins[k] = v
        if ins or t["kind"] in TL.TURNING:
            t["insert"] = ins
        else:
            t.pop("insert", None)
        h = dict(t.get("holder") or {})
        prof = self._prof_rows() if hasattr(self, "prof") else h.get("profile_mm")
        for key, val in (("iso5608", self.f_iso5608.text().strip()), ("f_mm", _num(self.f_f.text())),
                         ("id", self.f_hid.text().strip()), ("name", original(self.f_hname.text().strip())),
                         ("profile_mm", prof if prof and len(prof) >= 2 else None)):
            if val in (None, ""):
                h.pop(key, None)
            else:
                h[key] = val
        if h:
            t["holder"] = h
        else:
            t.pop("holder", None)
        rows = []
        for r in range(self.cut.rowCount()):
            c: dict = {}
            for col, (key, _cn) in enumerate(CUT_COLS):
                it = self.cut.item(r, col)
                txt = it.text().strip() if it else ""
                if not txt:
                    continue
                a, _, b = key.partition(".")
                if not b:
                    c[a] = txt if a == "iso_group" else _num(txt)
                else:
                    c.setdefault(a, {})[b] = _num(txt)
            if c:
                rows.append(c)
        if rows:
            t["cutting"] = rows
        else:
            t.pop("cutting", None)
        src = {"kind": self.f_src_kind.currentData(), "ref": self.f_src_ref.text().strip()}
        if self.f_src_page.text().strip():
            p = self.f_src_page.text().strip()
            src["page"] = int(p) if p.isdigit() else p
        t["source"] = src
        return t

    # ---- 库与表
    def _reload_libs(self, select: str | None = None):
        self.libs.blockSignals(True)
        self.libs.clear()
        for x in TL.libraries():
            self.libs.addItem(N(x["name"]) + (T("（只读）") if x["readonly"] else "") + (T("（读不了）") if x["error"] else ""), x["path"])
        self.libs.blockSignals(False)
        i = self.libs.findData(select) if select else 0
        self.libs.setCurrentIndex(max(i, 0))
        self._open_lib()

    def _open_lib(self):
        path = self.libs.currentData()
        self.path = path
        self.readonly = TL.readonly(path)
        try:
            self.lib = TL.load(path)
            self.status.setText((T("示例刀具库是虚构的、只读：要改先“另存为”") if Path(path).resolve() == TL.EXAMPLE.resolve()
                                 else T("厂商样本刀具库只读：要改先“另存为”")) if self.readonly else "")
        except TL.ToolError as exc:
            self.lib = {"format": TL.FORMAT, "name": Path(path).stem, "tools": []}
            self.status.setText(T(str(exc)))
        for b in (self.btn_new, self.btn_copy, self.btn_del, self.btn_save):
            b.setEnabled(not self.readonly)
        self._fill_table()
        self._show(None)

    def _fill_table(self):
        if self.lib is None:
            return
        kind, q = self.kind_filter.currentData(), self.search.text().strip().lower()
        rows = [t for t in self.lib["tools"] if (not kind or t["kind"] == kind)
                and (not q or q in t["id"].lower() or q in t.get("name", "").lower() or q in N(t.get("name", "")).lower())]
        self.table.setRowCount(len(rows))
        for r, t in enumerate(rows):
            size = _fmt(t.get("diameter_mm")) or (t.get("holder") or {}).get("iso5608", "") or \
                (f"rε{_fmt((t.get('insert') or {}).get('nose_radius_mm'))}" if t.get("insert") else "")
            src = t.get("source") or {}
            vals = [_fmt(t.get("number")), t["id"], T(KIND_CN.get(t["kind"], t["kind"])), size, N(t.get("name", "")),
                    f"{src.get('ref', '')}" + (f" p.{src['page']}" if src.get("page") else "")]
            for c, v in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(v)
                it.setData(QtCore.Qt.UserRole, t["id"])
                self.table.setItem(r, c, it)

    def _select(self):
        items = self.table.selectedItems()
        if not items:
            return
        if self.cur is not None and not self.readonly:
            self._commit()
        tid = items[0].data(QtCore.Qt.UserRole)
        self._show(next((t for t in self.lib["tools"] if t["id"] == tid), None))

    def _commit(self):
        """把表单写回当前刀具（在库里替换）"""
        if self.cur is None:
            return
        new = self.form_tool()
        for i, t in enumerate(self.lib["tools"]):
            if t is self.cur or t["id"] == self.cur.get("id"):
                self.lib["tools"][i] = new
                self.cur = new
                return

    def _next(self):
        nums = [t.get("number", 0) for t in self.lib["tools"]]
        ids = {t["id"] for t in self.lib["tools"]}
        return max(nums, default=0) + 1, ids

    def new_tool(self, kind: str | None = None):
        self._commit()
        n, ids = self._next()
        kind = kind or self.new_kind.currentData()
        tid = next(f"{kind.upper()}-{k}" for k in range(1, 10000) if f"{kind.upper()}-{k}" not in ids)
        t = TL.template(kind, tid, n)
        self.lib["tools"].append(t)
        self._fill_table()
        self._show(t)
        return t

    def copy_tool(self):
        if self.cur is None:
            return None
        self._commit()
        n, ids = self._next()
        t = copy.deepcopy(self.cur)
        t["id"] = next(f"{t['id']}-{k}" for k in range(2, 10000) if f"{t['id']}-{k}" not in ids)
        t["number"] = n
        self.lib["tools"].append(t)
        self._fill_table()
        self._show(t)
        return t

    def delete_tool(self):
        if self.cur is None:
            return
        self.lib["tools"] = [t for t in self.lib["tools"] if t["id"] != self.cur.get("id")]
        self.cur = None
        self._fill_table()
        self._show(None)

    def save(self, path: str | None = None) -> bool:
        if self.readonly and not path:
            self.status.setText(T("示例刀具库是只读的：另存为自己的刀具库"))
            return False
        self._commit()
        try:
            p = TL.save(self.lib, path or self.path)
        except TL.ToolError as exc:
            self.status.setText(T(str(exc)))
            return False
        self.status.setText(T("已保存：{}").format(p))
        self._reload_libs(str(p))
        return True

    def save_as(self, name: str | None = None) -> bool:
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, T("另存为"), T("刀具库名称"))
            if not ok or not name.strip():
                return False
        self._commit()
        self.lib = {**copy.deepcopy(self.lib), "name": name.strip()}
        self.lib.pop("example", None)
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name.strip()) or "tools"
        self.readonly = False
        return self.save(str(TL.user_dir() / f"{safe}.json"))

    def new_lib(self, name: str | None = None) -> bool:
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, T("新建刀具库"), T("刀具库名称"))
            if not ok or not name.strip():
                return False
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name.strip()) or "tools"
        self.lib = {"format": TL.FORMAT, "name": name.strip(), "tools": []}      # 空库先不存（至少要有一把刀），加了刀再保存
        self.path, self.readonly = str(TL.user_dir() / f"{safe}.json"), False
        for b in (self.btn_new, self.btn_copy, self.btn_del, self.btn_save):
            b.setEnabled(True)
        self._fill_table()
        self._show(None)
        self.status.setText(T("新刀具库“{}”：加了刀再保存").format(name.strip()))
        return True

    def import_fctl(self, path: str | None = None) -> int:
        if self.readonly:
            self.status.setText(T("示例刀具库是只读的：先另存为自己的刀具库再导入"))
            return 0
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("FreeCAD 刀具表"), "", "FreeCAD tool table (*.fctl *.fctb)")
            if not path:
                return 0
        lib2, skipped = TL.from_freecad(path)
        n, ids = self._next()
        added = 0
        for t in lib2["tools"]:
            if t["id"] in ids:
                continue
            t["number"] = n + added
            self.lib["tools"].append(t)
            added += 1
        self._fill_table()
        self.status.setText(T("导入 {} 把刀；跳过：{}").format(added, "、".join(skipped) or T("无")))
        return added


# ---------------------------------------------------------------- 机床
MACHINE_EDIT = (("spindle.max_rpm", "最高转速 r/min"), ("spindle.power_kw", "主电机功率 kW"), ("spindle.efficiency", "传动效率"),
                ("tool_change_s", "换刀时间 s"))


def machine_text(m: dict) -> str:
    """机床参数的文字说明（窗口里看）"""
    sp = m.get("spindle") or {}
    lines = [N(m["name"]) + (f"（{m['id']}）" if lang() == "zh" else f" ({m['id']})") + (T("——虚构示例") if m.get("example") else ""),
             T("种类：{}；数控系统：{} {}").format({"lathe": T("数控车床"), "mill": T("加工中心"), "mill_turn": T("车铣中心")}[m["kind"]],
                                              (m.get("controller") or {}).get("family", "—"), (m.get("controller") or {}).get("model", "")),
             T("主轴：最高 {} r/min，功率 {} kW").format(_fmt(sp.get("max_rpm")) or "—", _fmt(sp.get("power_kw")) or "—"),
             T("换刀时间：{} s").format(_fmt(m.get("tool_change_s")) or "—")]
    if m["kind"] in ("mill", "mill_turn"):
        gp = (m.get("tool") or {}).get("gauge_point_mm")
        lines.append(T("主轴端面基准点：{}").format(" / ".join(_fmt(c) for c in gp) if gp else T("厂商没公开")))
    if m["kind"] in ("lathe", "mill_turn"):
        hm = m.get("lathe_home_mm") or [None, None]
        lines.append(T("换刀点：X{}（直径）Z{}").format(_fmt(hm[0]) or "—", _fmt(hm[1]) or "—"))
    for a in m.get("axes") or []:
        unit = "°" if a["type"] == "rotary" else "mm"
        lines.append(T("{} 轴（{}，{}）：{} ~ {} {}，快移 {}").format(
            a["id"], T("直线轴") if a["type"] == "linear" else T("回转轴"), {"tool": T("带刀具动"), "workpiece": T("带工件动")}.get(a.get("carrier"), T("带哪一侧动厂商没公开")),
            _fmt(a.get("min")) or "—", _fmt(a.get("max")) or "—", unit, _fmt(a.get("rapid")) or "—"))
        if a["type"] == "rotary":
            pt = a.get("point_mm")
            lines.append(T("    回转中心：{}").format(" / ".join(_fmt(c) for c in pt) if pt else
                                                   T("厂家没公开——按本机数控系统里的出厂实测值填（哈斯 UMC：设置 255、256、257）")))
    lines.append(T("来源：{}").format(m.get("source", "—")))
    return "\n".join(lines)


def draw_machine(m: dict, doc=None) -> list:
    """在三维视图里画出机床部件的外形（各轴在 0 位）：盒、圆柱、网格；返回画出的对象"""
    import Mesh
    import Part

    doc = doc or FreeCAD.ActiveDocument or FreeCAD.newDocument("Machine")
    V = FreeCAD.Vector
    out = []
    for c in m.get("components") or []:
        name = f"M_{m['id']}_{c['id']}".replace("-", "_")
        if "box_mm" in c:
            x0, y0, z0, x1, y1, z1 = c["box_mm"]
            o = doc.addObject("Part::Feature", name)
            o.Shape = Part.makeBox(x1 - x0, y1 - y0, z1 - z0, V(x0, y0, z0))
        elif "cylinder_mm" in c:
            cy = c["cylinder_mm"]
            p0, p1 = V(*cy["p0"]), V(*cy["p1"])
            o = doc.addObject("Part::Feature", name)
            o.Shape = Part.makeCylinder(cy["r"], (p1 - p0).Length, p0, p1 - p0)
        elif "mesh" in c:
            p = Path(m.get("_dir") or ".") / c["mesh"]
            if not p.is_file():
                continue
            o = doc.addObject("Mesh::Feature", name)
            o.Mesh = Mesh.Mesh(str(p))
        else:
            continue
        o.Label = c.get("name", c["id"])
        out.append(o)
    doc.recompute()
    return out


class MachineDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent or _mw())
        self.setWindowTitle(T("机床"))
        self.resize(900, 560)
        self.cur = None
        lay = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QVBoxLayout()
        self.list = QtWidgets.QListWidget()
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list, 1)
        for text, fn in ((T("在视图里画出来"), self.draw), (T("复制为我的机床…"), self.copy)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(lambda _=False, f=fn: f())            # clicked 带的 False 不能当名字传进去（ADR-0309）
            left.addWidget(b)
        lay.addLayout(left, 1)
        right = QtWidgets.QVBoxLayout()
        self.info = QtWidgets.QPlainTextEdit()
        self.info.setReadOnly(True)
        self.info.setMinimumHeight(220)                  # 说明和试出结果要看得全（2026-11-30 走查：原来只露四行）
        right.addWidget(self.info, 3)
        self.form_box = QtWidgets.QGroupBox(T("改参数（只有自己的机床能改）"))
        self.form = QtWidgets.QFormLayout(self.form_box)
        scroll = QtWidgets.QScrollArea()                  # 五轴机床要填的格子多（ADR-0153 回转中心），放进滚动区
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.form_box)
        right.addWidget(scroll, 2)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        self.btn_save = QtWidgets.QPushButton(T("保存"))
        self.btn_save.clicked.connect(lambda _=False: self.save())
        close = QtWidgets.QPushButton(T("关闭"))
        close.clicked.connect(self.accept)
        row.addWidget(self.btn_save)
        row.addWidget(close)
        right.addLayout(row)
        lay.addLayout(right, 2)
        self.fields: dict = {}
        self._reload()

    def _reload(self, select: str | None = None):
        self.models = M.models()
        self.list.blockSignals(True)
        self.list.clear()
        for m in self.models:
            self.list.addItem(N(m["name"]) + (T("（示例）") if m.get("example") else ""))
        self.list.blockSignals(False)
        i = next((k for k, m in enumerate(self.models) if m["id"] == select), 0)
        self.list.setCurrentRow(i)
        self._select(i)

    def _select(self, i: int):
        if i < 0 or i >= len(self.models):
            return
        self.cur = copy.deepcopy(self.models[i])
        self.info.setPlainText(machine_text(self.cur))
        while self.form.rowCount():
            self.form.removeRow(0)
        self.fields = {}
        mine = not self.cur.get("example")
        if mine:
            self._add("name", T("名称"), N(self.cur.get("name", "")))
            self._add("source", T("来源（厂家资料页码 / 谁哪天测的）"), self.cur.get("source", ""))
            for key, cn in MACHINE_EDIT:
                a, _, b = key.partition(".")
                v = (self.cur.get(a) or {}).get(b) if b else self.cur.get(a)
                self._add(key, T(cn), _fmt(v))
            if self.cur["kind"] in ("lathe", "mill_turn"):      # 换刀点（规格页一般不写，按实机填，ADR-0106 E2）
                hm = self.cur.get("lathe_home_mm") or [None, None]
                self._add("home.x", T("换刀点 X（直径）mm"), _fmt(hm[0]))
                self._add("home.z", T("换刀点 Z mm"), _fmt(hm[1]))
            for ax in self.cur.get("axes") or []:
                for k in ("rapid",) if ax.get("continuous") else ("min", "max", "rapid"):     # 连续回转的轴没有行程
                    self._add(f"axis.{ax['id']}.{k}", f"{ax['id']} " + {"min": T("行程下限"), "max": T("行程上限"), "rapid": T("快移")}[k],
                              _fmt(ax.get(k)))
                if ax["type"] == "rotary":                   # 回转中心（ADR-0153：厂家不公开，按数控系统里的值填；沿轴向那一格可空）
                    pt = ax.get("point_mm") or [None, None, None]
                    for k, c in enumerate("XYZ"):
                        self._add(f"center.{ax['id']}.{k}", T("{} 轴回转中心 {} mm").format(ax["id"], c), _fmt(pt[k]))
        self.form_box.setEnabled(mine)
        self.btn_save.setEnabled(mine)
        self.status.setText("" if mine else T("示例机床是虚构的：要改先“复制为我的机床”"))

    def _add(self, key, label, value):
        e = QtWidgets.QLineEdit(value)
        self.form.addRow(label, e)
        self.fields[key] = e

    def form_model(self) -> dict:
        m = copy.deepcopy(self.cur)
        for key, e in self.fields.items():
            txt = e.text().strip()
            if key in ("name", "source"):
                if txt:
                    m[key] = original(txt)         # 没改过的内置英文名还原成数据里的名字
                continue
            if key in ("home.x", "home.z") or key.startswith("center."):     # 换刀点、回转中心在下面单独写回
                continue
            if key.startswith("axis."):
                _, aid, k = key.split(".")
                ax = next(a for a in m["axes"] if a["id"] == aid)
                v = _num(txt)
                if v is None:
                    ax.pop(k, None)
                else:
                    ax[k] = float(v)
                continue
            a, _, b = key.partition(".")
            v = _num(txt)
            if b:
                d = m.setdefault(a, {})
                if v is None:
                    d.pop(b, None)
                else:
                    d[b] = float(v)
            elif v is None:
                m.pop(a, None)
            else:
                m[a] = float(v)
        M.fill_centers(m, {k: _num(e.text().strip()) for k, e in self.fields.items() if k.startswith("center.")})
        if "home.x" in self.fields:
            hx, hz = _num(self.fields["home.x"].text().strip()), _num(self.fields["home.z"].text().strip())
            if hx is None or hz is None:
                m.pop("lathe_home_mm", None)
            else:
                m["lathe_home_mm"] = [float(hx), float(hz)]
        return m

    def save(self) -> bool:
        try:
            p = M.save_model(self.form_model())
        except M.MachineError as exc:
            self.status.setText(T(str(exc)))
            return False
        self.status.setText(T("已保存：{}").format(p))
        self._reload(self.cur["id"])
        return True

    def copy(self, new_id: str | None = None, name: str | None = None) -> bool:
        if self.cur is None:
            return False
        if new_id is None:
            new_id, ok = QtWidgets.QInputDialog.getText(self, T("复制为我的机床"), T("机床编号（字母、数字、- _）"))
            if not ok or not new_id.strip():
                return False
            name, ok = QtWidgets.QInputDialog.getText(self, T("复制为我的机床"), T("机床名称"))
            if not ok:
                return False
        try:
            p = M.save_model(M.copy_model(self.cur["id"], new_id.strip(), (name or new_id).strip()))
        except M.MachineError as exc:
            self.status.setText(T(str(exc)))
            return False
        self._reload(new_id.strip())
        self.status.setText(T("已复制到 {}：按实机改好行程、转速后保存").format(p))
        return True

    def draw(self):
        if self.cur is not None:
            draw_machine(self.cur)
            FreeCADGui.SendMsgToActiveView("ViewFit")


class PostDialog(QtWidgets.QDialog):
    """后处理配置窗口（ADR-0150）：内置只读，“复制为我的配置”后改常用项；写法差别、车铣、双主轴、多通道只显示，改配置文件"""

    def __init__(self, parent=None):
        super().__init__(parent or _mw())
        self.setWindowTitle(T("后处理配置"))
        self.resize(980, 640)
        self.cur, self.ids = None, []
        lay = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QVBoxLayout()
        self.list = QtWidgets.QListWidget()
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list, 1)
        self.bad = QtWidgets.QLabel("")
        self.bad.setWordWrap(True)
        left.addWidget(self.bad)
        for text, fn in ((T("复制为我的配置…"), self.copy), (T("删除我的配置"), self.delete),
                         (T("用标准零件试一下"), self.trial), (T("打开配置文件夹"), self.open_dir)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(lambda _=False, f=fn: f())
            left.addWidget(b)
        lay.addLayout(left, 1)
        right = QtWidgets.QVBoxLayout()
        self.info = QtWidgets.QPlainTextEdit()
        self.info.setReadOnly(True)
        self.info.setMinimumHeight(220)                  # 说明和试出结果要看得全（2026-11-30 走查：原来只露四行）
        right.addWidget(self.info, 3)
        self.form_box = QtWidgets.QGroupBox(T("常用项（只有自己的配置能改；空的格子用家族缺省）"))
        self.form = QtWidgets.QFormLayout(self.form_box)
        self.w = {}
        for key, label in (("name", "名称"), ("source", "来源（机床说明书哪一册哪一页）"), ("program.number_digits", "程序号位数"),
                           ("sequence.start", "顺序号起始"), ("sequence.step", "顺序号步长"), ("decimals.coord", "坐标小数位"),
                           ("decimals.feed", "进给小数位")):
            self.w[key] = QtWidgets.QLineEdit()
            self.form.addRow(T(label), self.w[key])
        for key, label, items in (("program.end", "程序结束", ("M30", "M02")), ("comments", "注释", ("ascii", "utf8", "none")),
                                  ("coolant", "冷却", ("flood", "mist", "off"))):
            self.w[key] = QtWidgets.QComboBox()
            self.w[key].addItems(list(items))
            self.form.addRow(T(label), self.w[key])
        for key, label in (("program.percent", "程序前后写 %"), ("sequence.enabled", "写顺序号 N"), ("tool_change.optional_stop", "工序之间写 M01 选择停"),
                           ("cycles.drill", "钻孔用固定循环"), ("cycles.turn", "车削用固定循环"), ("subprograms", "每道工序写成子程序")):
            self.w[key] = QtWidgets.QCheckBox(T(label))
            self.form.addRow("", self.w[key])
        for key, label in (("tool_change.before", "换刀前动作（每行一条）"), ("tool_change.after", "换刀后动作（每行一条）")):
            self.w[key] = QtWidgets.QPlainTextEdit()
            self.w[key].setMaximumHeight(60)
            self.form.addRow(T(label), self.w[key])
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.form_box)
        right.addWidget(scroll, 4)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        self.btn_save = QtWidgets.QPushButton(T("保存"))
        self.btn_save.clicked.connect(lambda _=False: self.save())
        close = QtWidgets.QPushButton(T("关闭"))
        close.clicked.connect(self.accept)
        row.addWidget(self.btn_save)
        row.addWidget(close)
        right.addLayout(row)
        lay.addLayout(right, 2)
        self._reload()

    def _reload(self, select: str | None = None):
        self.cfgs = PC.configs()
        self.ids = list(self.cfgs)
        self.list.blockSignals(True)
        self.list.clear()
        for k in self.ids:
            c = self.cfgs[k]
            self.list.addItem(N(c["name"]) + (T("（内置）") if c.get("_builtin") else ""))
        self.list.blockSignals(False)
        bad = PC.problems()
        self.bad.setText((T("这些配置文件不合格，没列进来：") + "\n" + "\n".join(bad)) if bad else "")
        i = self.ids.index(select) if select in self.ids else 0
        self.list.setCurrentRow(i)
        self._select(i)

    def _select(self, i: int):
        if i < 0 or i >= len(self.ids):
            return
        self.cur = copy.deepcopy(self.cfgs[self.ids[i]])
        self.info.setPlainText(T(PC.summary(self.cur)) + ("" if self.cur.get("_builtin") else "\n" + T("文件：{}").format(self.cur.get("_path", ""))))
        r = PC.resolved(self.cur)
        for key, w in self.w.items():
            a, _, b = key.partition(".")
            v = (self.cur.get(a) or {}).get(b) if b else self.cur.get(a)
            dv = (r.get(a) or {}).get(b) if b else r.get(a)
            if isinstance(w, QtWidgets.QCheckBox):
                w.setChecked(bool(dv))
            elif isinstance(w, QtWidgets.QComboBox):
                w.setCurrentIndex(max(0, w.findText(str(dv))))
            elif isinstance(w, QtWidgets.QPlainTextEdit):
                w.setPlainText("\n".join(dv or []))
            else:
                w.setText("" if v is None else str(v))
        mine = not self.cur.get("_builtin")
        self.form_box.setEnabled(mine)
        self.btn_save.setEnabled(mine)
        self.status.setText("" if mine else T("内置配置只读：要改先“复制为我的配置”"))

    def form_cfg(self) -> dict:
        c = {k: v for k, v in copy.deepcopy(self.cur).items() if not k.startswith("_")}
        for key, w in self.w.items():
            a, _, b = key.partition(".")
            if isinstance(w, QtWidgets.QCheckBox):
                v = w.isChecked()
            elif isinstance(w, QtWidgets.QComboBox):
                v = w.currentText()
            elif isinstance(w, QtWidgets.QPlainTextEdit):
                v = [ln.strip() for ln in w.toPlainText().splitlines() if ln.strip()]
            else:
                t = w.text().strip()
                v = t if key in ("name", "source") else (int(_num(t)) if _num(t) is not None else None)
            if b:
                d = c.setdefault(a, {})
                if v is None:
                    d.pop(b, None)
                else:
                    d[b] = v
                if not d:
                    c.pop(a)
            elif v is None or v == "":
                if key not in ("name", "source"):             # 名称、来源是必填的：空着就保留原来的
                    c.pop(a, None)
            else:
                c[a] = v
        return c

    def save(self) -> bool:
        try:
            c = self.form_cfg()
            p = PC.save_post(c)
        except (PC.PostConfigError, ValueError) as exc:
            self.status.setText(T(str(exc)))
            return False
        self._reload(c["id"])
        self.status.setText(T("已保存：{}").format(p))
        return True

    def copy(self, new_id: str | None = None, name: str | None = None) -> bool:
        if self.cur is None:
            return False
        if new_id is None:
            new_id, ok = QtWidgets.QInputDialog.getText(self, T("复制为我的配置"), T("配置编号（字母、数字、. - _）"))
            if not ok or not new_id.strip():
                return False
            name, ok = QtWidgets.QInputDialog.getText(self, T("复制为我的配置"), T("配置名称（作业面板“数控系统”里显示）"))
            if not ok:
                return False
        try:
            p = PC.save_post(PC.copy_post(self.cur["id"], new_id.strip(), (name or new_id).strip()))
        except PC.PostConfigError as exc:
            self.status.setText(T(str(exc)))
            return False
        self._reload(new_id.strip())
        self.status.setText(T("已复制到 {}：按机床说明书改好后保存，再用标准零件试一下").format(p))
        return True

    def delete(self) -> bool:
        if self.cur is None or self.cur.get("_builtin"):
            self.status.setText(T("内置配置删不了"))
            return False
        try:
            PC.delete_post(self.cur["id"])
        except PC.PostConfigError as exc:
            self.status.setText(T(str(exc)))
            return False
        self._reload()
        return True

    def trial(self) -> str:
        if self.cur is None:
            return ""
        from analysis.cam import posttrial

        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            txt = posttrial.trial_text(posttrial.trial(self.cur["id"]))
        except Exception as exc:  # noqa: BLE001 —— 试出算不下去也要写明，不让窗口崩
            txt = T("试出失败：{}").format(exc)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self.info.setPlainText(T(PC.summary(self.cur)) + "\n\n" + T("用标准零件试出（已保存的配置）：") + "\n" + T(txt))
        return txt

    def open_dir(self):
        from PySide import QtGui

        d = PC.user_dir()
        d.mkdir(parents=True, exist_ok=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(d)))


class PostCommand:
    def GetResources(self):
        return {"MenuText": T("后处理配置…"), "ToolTip": T("看后处理配置；复制为自己的配置后改程序号、顺序号、换刀前后动作、冷却、固定循环、子程序；保存前核对，可用标准零件试出")}

    def Activated(self):
        PostDialog().exec_()

    def IsActive(self):
        return True


class ToolLibraryCommand:
    def GetResources(self):
        return {"MenuText": T("刀具库…"), "ToolTip": T("看、改刀具库：新建、复制、删除刀具，导入 FreeCAD 刀具表；保存前按刀具库格式核对")}

    def Activated(self):
        ToolLibraryDialog().exec_()

    def IsActive(self):
        return True


class MachineCommand:
    def GetResources(self):
        return {"MenuText": T("机床…"), "ToolTip": T("看机床参数、画机床外形；复制为自己的机床后改行程、转速")}

    def Activated(self):
        MachineDialog().exec_()

    def IsActive(self):
        return True


def register() -> None:
    FreeCADGui.addCommand("FAP_CamTools", ToolLibraryCommand())
    FreeCADGui.addCommand("FAP_CamMachines", MachineCommand())
    FreeCADGui.addCommand("FAP_CamPosts", PostCommand())


def library_choices() -> list[tuple[str, str]]:
    """作业面板“刀具库”下拉的选项：(显示名, 路径)；示例库的路径记为空（与以前一样）"""
    out = []
    for x in TL.libraries():
        out.append((N(x["name"]) + (T("（只读）") if x["readonly"] else ""), "" if x["readonly"] else x["path"]))
    return out

