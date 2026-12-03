"""“组合夹具”面板（ADR-0164 第 5a 节）：打开零件 → AI 出候选（或人手填）→ 看定位点表、改点 → 重新校核，看 F1、F2、F5（以及 F3）
红黄绿。数据与操作在 core/fixture_plan_model.py；三维显示和手动换元件在第 6 步做。
"""

from __future__ import annotations

from pathlib import Path

from PySide import QtCore, QtGui, QtWidgets

from assist.i18n import tr as T
from freecad_addon.core.fixture_plan_model import PlanModel

HEAD = ["点名", "面", "x", "y", "z"]


class FixturePanel(QtWidgets.QDockWidget):
    def __init__(self, parent: QtWidgets.QWidget | None = None, model: PlanModel | None = None):
        super().__init__(T("组合夹具"), parent)
        self.setObjectName("FapFixturePanel")
        self.model = model or PlanModel()
        body = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(body)
        row = QtWidgets.QHBoxLayout()
        self.open_button = QtWidgets.QPushButton(T("打开零件…"))
        self.ai_button = QtWidgets.QPushButton(T("AI 出候选"))
        self.check_button = QtWidgets.QPushButton(T("重新校核"))
        for b in (self.open_button, self.ai_button, self.check_button):
            row.addWidget(b)
        lay.addLayout(row)
        self.part_label = QtWidgets.QLabel("")
        lay.addWidget(self.part_label)
        self.choice = QtWidgets.QComboBox()
        lay.addWidget(self.choice)
        self.points = QtWidgets.QTableWidget(0, len(HEAD))
        self.points.setHorizontalHeaderLabels([T(h) for h in HEAD])
        self.points.verticalHeader().setVisible(False)
        lay.addWidget(self.points, 1)
        self.checks = QtWidgets.QTableWidget(0, 3)
        self.checks.setHorizontalHeaderLabels([T("项目"), T("结论"), T("说明")])
        self.checks.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.checks.verticalHeader().setVisible(False)
        self.checks.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.checks, 1)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.setWidget(body)
        self._filling = False
        self.open_button.clicked.connect(lambda *_: self.open_part())
        self.ai_button.clicked.connect(lambda *_: self.run_ai())
        self.check_button.clicked.connect(lambda *_: self.recheck())
        self.choice.currentIndexChanged.connect(self._choose)
        self.points.itemChanged.connect(self._edited)
        self.refresh()

    # ---------------------------------------------------------------- 操作
    def open_part(self, path: str | None = None) -> None:
        if path is None:
            from assist import fixture_design as D

            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("打开零件"), str(D.CASES), "JSON (*.json)")
            if not path:
                return
        self.model = PlanModel.from_case(Path(path))
        self.refresh()

    def run_ai(self, client=None) -> None:
        if self.model.part is None:
            self.status.setText(T("先打开零件"))
            return
        try:
            if client is None:
                from assist.llm import GatewayClient

                client = GatewayClient()
            self.model.run_ai(client, getattr(client, "model", None))
            self.status.setText(T("；".join(self.model.ai_log)))
        except Exception as exc:  # noqa: BLE001  网关出错（网络、密钥、模型没按要求回答）时面板照常可用，人可以手填
            self.status.setText(T(f"AI 没出成候选：{exc}"))
        self.refresh()

    def recheck(self) -> None:
        try:
            from engine.fixture.plan import verdict

            v = verdict(self.model.check())
            self.status.setText(T({"pass": "校核完：全部通过", "fail": "校核完：有不通过的项",
                                   "unknown": "校核完：没有不通过的项，但有判不了的项（缺数据，标黄），不算通过"}[v]))
        except (ValueError, TypeError, IndexError) as exc:
            self.status.setText(T(str(exc)))
        self.refresh()

    def _choose(self, k: int) -> None:
        if self._filling or k < 0:
            return
        self.model.choose(k)
        self.refresh()

    def _edited(self, item) -> None:
        if self._filling:
            return
        r = item.row()
        cells = [self.points.item(r, c).text() if self.points.item(r, c) else "" for c in range(len(HEAD))]
        try:
            self.model.set_point(cells[0], cells[1], cells[2:5])
            self.status.setText(T("改了定位点，请重新校核"))
        except ValueError as exc:
            self.status.setText(T(str(exc)))
        self.refresh()

    # ---------------------------------------------------------------- 显示
    def refresh(self) -> None:
        self._filling = True
        m = self.model
        self.part_label.setText(T(f"零件：{m.part.name}；要加工的面：{'、'.join(m.part.machined) or '无'}") if m.part
                                else T("还没打开零件"))
        self.choice.clear()
        for k, c in enumerate(m.candidates):
            self.choice.addItem(T(f"候选 {k + 1}：{c.name or ''}（基准 {'、'.join(c.datums)}；压 {c.clamp_face} × {c.clamp_count}）"))
        if m.candidates:
            self.choice.setCurrentIndex(m.current)
        rows = m.rows()
        self.points.setRowCount(len(rows))
        for r, vals in enumerate(rows):
            for c, v in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(v)
                if c == 0:
                    it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
                self.points.setItem(r, c, it)
        crow = m.check_rows()
        self.checks.setRowCount(len(crow))
        for r, (name, verdict, msg, color) in enumerate(crow):
            for c, v in enumerate((T(name), T(verdict), T(msg))):
                it = QtWidgets.QTableWidgetItem(v)
                if c == 1:
                    it.setForeground(QtGui.QBrush(QtGui.QColor(color)))
                self.checks.setItem(r, c, it)
        self.ai_button.setEnabled(m.part is not None)
        self.check_button.setEnabled(m.candidate is not None)
        self._filling = False
