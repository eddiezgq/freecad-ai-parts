"""“组合夹具”面板（ADR-0164 第 5a 节）：打开零件 → AI 出候选（或人手填）→ 看定位点表、改点 → 重新校核，看 F1、F2、F5（以及 F3）
红黄绿。接企业目录后（ADR-0164 第 11 节）：存为记录、装上、拆下（库存台账跟着记）、找旧夹具、看库存。
数据与操作在 core/fixture_plan_model.py。
"""

from __future__ import annotations

from pathlib import Path

from PySide import QtCore, QtGui, QtWidgets

from assist.i18n import tr as T
from freecad_addon.core.fixture_plan_model import PlanModel
from freecad_addon.gui.vscroll import VScroll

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
        row2 = QtWidgets.QHBoxLayout()
        self.store_button = QtWidgets.QPushButton(T("企业目录…"))
        self.save_button = QtWidgets.QPushButton(T("存为记录"))
        self.mount_button = QtWidgets.QPushButton(T("装上"))
        self.dismount_button = QtWidgets.QPushButton(T("拆下"))
        self.find_button = QtWidgets.QPushButton(T("找旧夹具"))
        self.stock_button = QtWidgets.QPushButton(T("库存"))
        for b in (self.store_button, self.save_button, self.mount_button, self.dismount_button, self.find_button,
                  self.stock_button):
            row2.addWidget(b)
        lay.addLayout(row2)
        row3 = QtWidgets.QHBoxLayout()
        row3.addWidget(QtWidgets.QLabel(T("操作人")))
        self.operator = QtWidgets.QLineEdit()
        row3.addWidget(self.operator, 1)
        lay.addLayout(row3)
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
        self.setWidget(VScroll(body))
        self._filling = False
        self.open_button.clicked.connect(lambda *_: self.open_part())
        self.ai_button.clicked.connect(lambda *_: self.run_ai())
        self.check_button.clicked.connect(lambda *_: self.recheck())
        self.store_button.clicked.connect(lambda *_: self.attach_store())
        self.save_button.clicked.connect(lambda *_: self.save_record())
        self.mount_button.clicked.connect(lambda *_: self.mount())
        self.dismount_button.clicked.connect(lambda *_: self.dismount())
        self.find_button.clicked.connect(lambda *_: self.find_old())
        self.stock_button.clicked.connect(lambda *_: self.show_stock())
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

    # ---------------------------------------------------------------- 企业目录：记录、台账、找旧夹具
    def _who(self) -> str | None:
        who = self.operator.text().strip()
        if not who:
            self.status.setText(T("先填操作人"))
        return who or None

    def _guard(self, fn) -> bool:
        try:
            fn()
            return True
        except (ValueError, TypeError, IndexError, KeyError, OSError) as exc:     # InventoryError 是 ValueError
            self.status.setText(T(str(exc)))
            return False
        finally:
            self.refresh()

    def _pick(self, title: str, items: list[str]) -> int | None:
        if not items:
            self.status.setText(T("没有可选的记录"))
            return None
        text, ok = QtWidgets.QInputDialog.getItem(self, title, title, items, 0, False)
        return items.index(text) if ok else None

    def attach_store(self, path: str | None = None) -> None:
        if path is None:
            path = QtWidgets.QFileDialog.getExistingDirectory(self, T("企业目录"))
            if not path:
                return
        if self._guard(lambda: self.model.attach(Path(path), self.operator.text().strip() or None)):
            self.status.setText(T(f"已接企业目录：拼装用的件数改按库存台账（{len(self.model.records())} 份夹具记录）"))

    def save_record(self, supersedes: str | None = None, ask: bool = True) -> None:
        """存为记录；改旧记录时选它（存成新版本），留空是新记录"""
        who = self._who()
        if not who:
            return
        if ask and supersedes is None:
            try:
                rows = [r for r in self.model.records() if not r[2].startswith("已被")]
            except ValueError as exc:
                self.status.setText(T(str(exc)))
                return
            items = [T("新记录")] + [T(f"{r[0]}：{r[1]}（{r[2]}）") for r in rows]
            text, ok = QtWidgets.QInputDialog.getItem(self, T("存为记录"), T("改的是哪份旧记录（选“新记录”就是新的一份）"),
                                                      items, 0, False)
            if not ok:
                return
            k = items.index(text)
            supersedes = rows[k - 1][0] if k > 0 else None
        if self._guard(lambda: setattr(self, "_last", self.model.save_record(who, supersedes=supersedes))):
            self.status.setText(T(f"已存为夹具记录 {self._last}（存了就冻结，要改出新版本）"))

    def _record_choice(self, title: str, state: str | None, pick: int | None) -> str | None:
        try:
            rows = [r for r in self.model.records() if state is None or r[2] == state]
        except ValueError as exc:
            self.status.setText(T(str(exc)))
            return None
        k = pick if pick is not None else self._pick(T(title), [T(f"{r[0]}：{r[1]}（{r[2]}）") for r in rows])
        return rows[k][0] if k is not None and 0 <= k < len(rows) else None

    def mount(self, pick: int | None = None) -> None:
        who = self._who()
        rid = who and self._record_choice("装哪套夹具", None, pick)
        if rid and self._guard(lambda: self.model.mount(rid, who)):
            self.status.setText(T(f"夹具 {rid} 已装上，库存已扣"))

    def dismount(self, pick: int | None = None) -> None:
        who = self._who()
        rid = who and self._record_choice("拆哪套夹具", "在用", pick)
        if rid and self._guard(lambda: self.model.dismount(rid, who)):
            self.status.setText(T(f"夹具 {rid} 已拆下，元件已还库"))

    def find_old(self, pick: int | None = None) -> None:
        if not self._guard(lambda: self.model.find_old()):
            return
        ms = self.model.matches
        k = pick if pick is not None else self._pick(
            T("用哪套旧夹具"), [T(f"{m.record_id}：{m.part_name}，相近度分数 {m.score:.3g}，在用") if m.note
                              else T(f"{m.record_id}：{m.part_name}，相近度分数 {m.score:.3g}") for m in ms])
        if k is None or not 0 <= k < len(ms):
            return
        if self._guard(lambda: self.model.use_old(ms[k].record_id)):
            ru = self.model.reuse
            parts = [T(f"旧夹具 {ru.record_id}：{ru.kind}")]
            if self.model.reuse.verdict == "unknown":
                parts.append(T("缺数据，判不了；补齐后再校核"))
            if ru.changed:
                parts.append(T("变了：") + "；".join(T(c) for c in ru.changed[:4]))
            if ru.notes and not ru.usable:
                parts += [T(n) for n in ru.notes[:3]]
            self.status.setText("；".join(parts))
            self.refresh()

    def show_stock(self) -> None:
        try:
            rows = self.model.inventory_rows()
            recs = self.model.records()
        except ValueError as exc:
            self.status.setText(T(str(exc)))
            return
        text = "\n".join([*(f"{k}：{n}" for k, n in rows), "", *(f"{a}：{b}（{c}）" for a, b, c in recs)])
        self.stock_text = text
        if not getattr(self, "quiet", False):
            QtWidgets.QMessageBox.information(self, T("库存"), T(text))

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
        has = m.store is not None
        for b in (self.save_button, self.mount_button, self.dismount_button, self.stock_button):
            b.setEnabled(has)
        self.find_button.setEnabled(has and m.part is not None)
        self.save_button.setEnabled(has and m.evaluation is not None and m.evaluation.passed)
        self._filling = False
