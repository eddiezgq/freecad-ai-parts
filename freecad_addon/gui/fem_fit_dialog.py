"""“由试验数据拟合”窗口（细则-F14 PR ⑥，4.4、4.5）：粘贴试验数据 → 拟合 → 看误差和稳定范围 → 选一个写回零件表。
逻辑在 `freecad_addon/fc/fem_matl.py`；这里只管界面。"""

from __future__ import annotations

from PySide import QtWidgets

from assist.i18n import tr as T
from freecad_addon.fc import fem_matl as M
from freecad_addon.fc import fem_setup as S

_LAST = None          # 最近打开的窗口（验收宏用）


def _lab(text: str) -> QtWidgets.QLabel:
    lab = QtWidgets.QLabel(T(text))
    lab.setWordWrap(True)
    return lab


class FitDialog(QtWidgets.QDialog):
    """kind：hyperelastic / creep。确定后 `result_text`、`result_data` 给调用方"""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self.kind, self.rows, self.data = kind, [], None
        self.result_text = self.result_data = None
        self.setWindowTitle(T("由试验数据拟合：橡胶") if kind == "hyperelastic" else T("由试验数据拟合：蠕变"))
        self.resize(820, 640)
        lay = QtWidgets.QVBoxLayout(self)
        self.boxes = {}
        top = QtWidgets.QHBoxLayout()
        if kind == "hyperelastic":
            lay.addWidget(_lab("从表格里复制两列粘贴进来：伸长比、名义应力 MPa（受压时伸长比小于 1、应力为负）。至少一种受力方式；"
                               "只有单轴数据时，双轴受力、受压的结果没有依据"))
            for mode, name in M.MODES.items():
                col = QtWidgets.QVBoxLayout()
                col.addWidget(_lab(name))
                e = QtWidgets.QPlainTextEdit()
                e.setObjectName(f"fapFit_{mode}")
                self.boxes[mode] = e
                col.addWidget(e)
                top.addLayout(col)
            lay.addLayout(top)
            self.as_strain = QtWidgets.QCheckBox(T("第一列是应变（伸长比 − 1）"))
            lay.addWidget(self.as_strain)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(_lab("材料名称："))
            self.name = QtWidgets.QLineEdit()
            row.addWidget(self.name)
            lay.addLayout(row)
            heads = ["模型", "平均误差", "各受力方式误差", "稳定范围", "推荐"]
        else:
            lay.addWidget(_lab("从表格里复制三列粘贴进来：应力 MPa、时间 h、蠕变应变（不含加载瞬间的弹性应变）。至少两个不同的应力"))
            e = QtWidgets.QPlainTextEdit()
            e.setObjectName("fapFit_creep")
            self.boxes["creep"] = e
            lay.addWidget(e)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(_lab("试验温度 ℃："))
            self.temp = QtWidgets.QLineEdit()
            row.addWidget(self.temp)
            lay.addLayout(row)
            heads = ["蠕变律", "平均误差", "A（MPa、h）", "n", "m"]
        self.btn = QtWidgets.QPushButton(T("拟合"))
        self.btn.clicked.connect(self.fit)
        lay.addWidget(self.btn)
        self.table = QtWidgets.QTableWidget(0, len(heads))
        self.table.setHorizontalHeaderLabels([T(h) for h in heads])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        lay.addWidget(self.table)
        self.info = QtWidgets.QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        row = QtWidgets.QHBoxLayout()
        self.use = QtWidgets.QPushButton(T("用选中的这一行"))
        self.use.clicked.connect(self.take)
        row.addWidget(self.use)
        b = QtWidgets.QPushButton(T("取消"))
        b.clicked.connect(self.reject)
        row.addWidget(b)
        lay.addLayout(row)

    def _put(self, cells: list[list[str]]) -> None:
        self.table.setRowCount(0)
        for r, row in enumerate(cells):
            self.table.insertRow(r)
            for c, x in enumerate(row):
                it = QtWidgets.QTableWidgetItem(x)
                it.setToolTip(x)
                self.table.setItem(r, c, it)
        self.table.resizeColumnsToContents()

    def fit(self) -> bool:
        try:
            if self.kind == "hyperelastic":
                self.data = M.rubber_data({k: e.toPlainText() for k, e in self.boxes.items()}, self.as_strain.isChecked())
                r = M.fit_rubber(self.data)
                self.rows, rec = r["models"], r["recommended"]
                self._put([[M.HYPER[x["model"]] + (f" N={x['terms']}" if x.get("terms") else ""), f"{x['error']:.2%}",
                            T("；").join(f"{T(M.MODES[m].split(' ')[0])} {e:.2%}" for m, e in x["errors"].items()), T(M.stable_text(x)),
                            T("推荐") if i == rec else "" if x["stable_in_data"] else T("试验范围内失稳，不要用")] for i, x in enumerate(self.rows)])
                if rec is not None:
                    self.table.selectRow(rec)
                self.info.setText("" if rec is not None else T("几种模型在试验范围内都失稳：检查数据，或补一种受力方式"))
            else:
                self.data = M.creep_curves(self.boxes["creep"].toPlainText())
                self.rows, why = [], []
                for law in M.LAWS:
                    try:
                        self.rows.append(M.fit_creep(self.data, law))
                    except S.SetupError as e:
                        why.append(str(e))
                if not self.rows:
                    raise S.SetupError("；".join(why))
                self._put([[T(M.LAWS[x["law"]]), f"{x['error']:.2%}", f"{x['a']:.4g}", f"{x['n']:.4g}", f"{x['m']:.4g}" if "m" in x else "—"] for x in self.rows])
                self.table.selectRow(min(range(len(self.rows)), key=lambda i: self.rows[i]["error"]))
                self.info.setText(T("；".join(why)))
            return True
        except S.SetupError as e:
            self.info.setText(T(f"没有拟合：{e}"))
            return False

    def take(self) -> None:
        i = self.table.currentRow()
        if not 0 <= i < len(self.rows):
            self.info.setText(T("先拟合，再在表里选一行"))
            return
        if self.kind == "hyperelastic":
            name = self.name.text().strip()
            if not name:
                self.info.setText(T("先写材料名称"))
                return
            self.result_text, self.result_data = M.rubber_spec(name, self.rows[i], self.data)
        else:
            try:
                t = float(self.temp.text())
            except ValueError:
                self.info.setText(T("先写试验温度（℃）"))
                return
            self.result_text, self.result_data = M.creep_spec(self.rows[i], t), self.data
        self.accept()


def open_dialog(kind: str, parent, done) -> FitDialog:
    """非模态打开；点“用选中的这一行”后调用 done(参数文字, 试验数据)"""
    global _LAST
    _LAST = FitDialog(kind, parent)
    _LAST.accepted.connect(lambda d=_LAST: done(d.result_text, d.result_data))
    _LAST.show()
    return _LAST
