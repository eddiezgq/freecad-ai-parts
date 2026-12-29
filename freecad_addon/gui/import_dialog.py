"""导入规格书对话框（M9 第三步）：为场景中的一个零件选 PDF / Excel，AI 抽取、代码核对，逐项勾选后写入企业库。

抽取在后台线程中进行（不卡界面）；确认表与写入在 core/spec_import.py（纯函数 + 企业库规则）。
"""

from __future__ import annotations

import html
import threading
from pathlib import Path

from PySide import QtCore, QtWidgets

from assist.i18n import lang
from assist.i18n import tr as T
from freecad_addon.core import fill, library_choice, new_part, spec_import


def default_client():
    """真实 LLM 客户端，走模型网关（ADR-0099 41.5）：首选那一家出错时自动换另一家（国内只配 DeepSeek 也能用）；
    密钥只从环境变量或本地 .env 读取。"""
    from assist.llm import GatewayClient

    return GatewayClient()


class ImportDialog(QtWidgets.QDialog):
    extracted = QtCore.Signal(object)  # 后台抽取完成：抽取结果或错误文字

    def __init__(self, library, component_id: str | None, client_factory=default_client, parent=None,
                 category: str | None = None):
        super().__init__(parent)
        self.new = component_id is None  # 新建零件向导（NewPartDialog）
        self.setWindowTitle(T("新建零件（存入企业库）" if self.new else "导入规格书（写入企业库）"))
        self.resize(980, 640)
        self.library, self.component_id, self.client_factory = library, component_id, client_factory
        self.enterprise = getattr(library, "top", None)
        self.comp = {"category": category, "ports": [], "params": {}} if self.new else library.get(component_id)
        self.extraction: dict | None = None
        self.rows: list[spec_import.Row] = []
        self.written: list[str] = []
        self.busy = False

        lay = QtWidgets.QVBoxLayout(self)
        if not self.new:
            lay.addWidget(QtWidgets.QLabel(f"<b>{html.escape(self.comp.get('vendor', ''))} "
                                           f"{html.escape(self.comp.get('model', ''))}</b>"
                                           f"<br><span style='color:#666'>{component_id}</span>"))
        form = self.form = QtWidgets.QFormLayout()
        pick = QtWidgets.QHBoxLayout()
        self.file = QtWidgets.QLineEdit()
        self.file.setPlaceholderText(T("厂商规格书 PDF，或选型表 Excel（.xlsx）"))
        browse = QtWidgets.QPushButton(T("选择文件…"))
        pick.addWidget(self.file, 1)
        pick.addWidget(browse)
        self.target_model = QtWidgets.QLineEdit()
        self.target_model.setPlaceholderText(T("一份样本列了多个型号时填要导入的型号，否则留空"))
        self.pages = QtWidgets.QLineEdit()
        self.pages.setPlaceholderText(T("只看这些页，如 3,4 或 60-90（留空为全部）"))
        self.actor = QtWidgets.QLineEdit(library_choice.read_settings().get("actor", ""))
        self.actor.setPlaceholderText(T("确认人姓名"))
        form.addRow(T("规格书"), pick)
        form.addRow(T("目标型号"), self.target_model)
        form.addRow(T("页码"), self.pages)
        form.addRow(T("确认人"), self.actor)
        lay.addLayout(form)
        self.extract_button = QtWidgets.QPushButton(T("AI 抽取并核对"))
        lay.addWidget(self.extract_button)
        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([T(h) for h in ("写入", "字段", "抽取值（标准单位）", "现有值", "规格书原文", "页")])
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        lay.addWidget(self.table, 1)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Cancel)
        self.save_button = buttons.addButton(T("写入企业库"), QtWidgets.QDialogButtonBox.AcceptRole)
        self.save_button.setEnabled(False)
        buttons.accepted.connect(lambda *_: self.save())
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        browse.clicked.connect(lambda *_: self._browse())
        self.extract_button.clicked.connect(lambda *_: self.extract())
        self.extracted.connect(self._extracted, QtCore.Qt.QueuedConnection)
        if self.enterprise is None:
            self.status.setText(T("还没有企业库：请先在菜单“AI Parts → 企业库”中选择企业库文件夹，重启 FreeCAD 后再导入。"))
            self.extract_button.setEnabled(False)

    def _browse(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, T("选择规格书"), "", T("规格书 (*.pdf *.xlsx *.xlsm)"))
        if path:
            self.file.setText(path)

    def _pages(self) -> list[int] | None:
        return spec_import.parse_pages(self.pages.text())

    # ------------------------------------------------------------ 抽取（后台）

    def extract(self) -> bool:
        if self.busy or self.enterprise is None:
            return False
        path, actor = self.file.text().strip(), self.actor.text().strip()
        if not path or not Path(path).is_file():
            self.status.setText(T("请先选择规格书文件"))
            return False
        if not actor:
            self.status.setText(T("请先填确认人"))
            return False
        try:
            pages = self._pages()
            client = self.client_factory()
        except ValueError as exc:
            self.status.setText(T(str(exc)))
            return False
        except Exception as exc:  # noqa: BLE001 — 没有密钥等，显示给用户
            self.status.setText(T(f"AI 不可用：{exc}"))
            return False
        self.busy = True
        self.extract_button.setEnabled(False)
        self.save_button.setEnabled(False)
        self.status.setText(T("AI 正在读规格书，代码逐项核对原文……"))
        target = self.target_model.text()

        def work() -> None:
            try:
                out = spec_import.run(self.enterprise, self.comp, path, actor, client, target_model=target, pages=pages)
            except Exception as exc:  # noqa: BLE001 — 传回界面线程显示
                out = f"没有抽取：{exc}"
            self.extracted.emit(out)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _extracted(self, out) -> None:
        self.busy = False
        self.extract_button.setEnabled(True)
        if isinstance(out, str):
            self.status.setText(T(out))
            return
        self.extraction = out
        self.rows = spec_import.rows(out, None if self.new else self.comp)
        self._fill_table()
        notes = [] if self.new else [spec_import.identity_note(out, self.comp)]
        self._after_extract(out)
        if out.get("rejected"):
            notes.append(f"另有 {len(out['rejected'])} 项与原文对不上，已由代码拒绝，不会写入")
        if out.get("extractor", {}).get("simulated"):
            notes.append("（模拟响应，仅供测试）")
        self.note.setText(("；" if lang() == "zh" else "; ").join(T(n) for n in notes if n))      # 逐条翻，连起来整句对不上表
        n = sum(r.default_checked for r in self.rows)
        self.status.setText(T(f"核对通过 {len(self.rows)} 项，默认勾选 {n} 项（与现有值不同、无须特别核对）。"
                            "请逐项对照原文，确认后写入企业库。"))
        self.save_button.setEnabled(any(r.writable for r in self.rows))

    def _fill_table(self) -> None:
        self.table.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            box = QtWidgets.QTableWidgetItem("")
            flags = QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled if r.writable else QtCore.Qt.NoItemFlags
            box.setFlags(flags)
            box.setCheckState(QtCore.Qt.Checked if r.default_checked else QtCore.Qt.Unchecked)
            self.table.setItem(i, 0, box)
            label = " · ".join(T(x) for x in r.label.split(" · ")) + ((f"（{r.unit}）" if lang() == "zh" else f" ({T(r.unit)})") if r.unit else "")
            cells = [label, r.value, r.current or T("（缺）"), r.printed, str(r.page)]   # 值、原文照录
            tips = list(r.attention) + ([r.why_not] if r.why_not else [])
            for j, text in enumerate(cells, start=1):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable)
                item.setToolTip(T("\n".join([f"原文：{r.quote}"] + list(r.issues) + ([r.why_not] if r.why_not else []))))
                if tips and j == 1:
                    item.setText("⚠ " + text)
                self.table.setItem(i, j, item)
        self.table.resizeColumnsToContents()

    def _after_extract(self, out: dict) -> None:
        """新建零件向导用：抽取后预填厂商与型号。"""

    def chosen(self) -> list[str]:
        return [r.target for i, r in enumerate(self.rows)
                if r.writable and self.table.item(i, 0).checkState() == QtCore.Qt.Checked]

    def set_checked(self, target: str, on: bool) -> None:
        i = next(i for i, r in enumerate(self.rows) if r.target == target)
        self.table.item(i, 0).setCheckState(QtCore.Qt.Checked if on else QtCore.Qt.Unchecked)

    # ------------------------------------------------------------ 写入

    def save(self) -> bool:
        if self.extraction is None or self.enterprise is None:
            return False
        chosen = self.chosen()
        if not chosen:
            self.status.setText(T("没有勾选任何一项"))
            return False
        actor = self.actor.text().strip()
        try:
            base = getattr(self.library, "base", self.library)
            self.written = spec_import.apply(self.enterprise, self.component_id, self.extraction, chosen, actor,
                                             base.get)
        except Exception as exc:  # noqa: BLE001 — 显示给用户
            self.status.setText(T(f"没有写入：{exc}"))
            return False
        library_choice.write_setting("actor", actor)
        self.accept()
        return True


class NewPartDialog(ImportDialog):
    """新建零件向导（M9 第四步）：选品类与规格书 → AI 抽取、代码核对 → 勾选 + 人工补录缺项 → 按品类模板组装 → 存企业库。"""

    def __init__(self, library, client_factory=default_client, parent=None, category: str = "reducer"):
        super().__init__(library, None, client_factory, parent, category=category)
        self.manual: dict[str, dict] = {}
        self.saved: dict | None = None
        self.category = QtWidgets.QComboBox()
        for cat in new_part.CATEGORY_NAMES:
            self.category.addItem(T(new_part.CATEGORY_NAMES[cat]), cat)
        self.category.setCurrentIndex(self.category.findData(category))
        self.vendor, self.model = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
        self.vendor.setPlaceholderText(T("厂商（拉丁字母写法，用于零件 id）"))
        self.model.setPlaceholderText(T("完整型号"))
        self.open_ports = QtWidgets.QCheckBox(T("规格书没给规格的端口按配套件定制（如谐波减速器的电机法兰）"))
        self.form.insertRow(0, T("品类"), self.category)
        self.form.addRow(T("厂商"), self.vendor)
        self.form.addRow(T("型号"), self.model)
        self.form.addRow("", self.open_ports)
        # 人工补录：规格书上有、但 AI 没抽到的值（同样要资料、页码、原文）
        box = QtWidgets.QGroupBox(T("补录（规格书上有、AI 没抽到的值）"))
        grid = QtWidgets.QHBoxLayout(box)
        self.m_field, self.m_value, self.m_page, self.m_quote = (QtWidgets.QComboBox(), QtWidgets.QLineEdit(),
                                                                 QtWidgets.QSpinBox(), QtWidgets.QLineEdit())
        self.m_page.setRange(0, 9999)
        self.m_page.setSpecialValueText(T("（页码）"))
        self.m_value.setPlaceholderText(T("值（标准单位）"))
        self.m_quote.setPlaceholderText(T("规格书原文"))
        add = QtWidgets.QPushButton(T("补录"))
        for w, k in ((self.m_field, 3), (self.m_value, 1), (self.m_page, 0), (self.m_quote, 2), (add, 0)):
            grid.addWidget(w, k)
        self.layout().insertWidget(self.layout().indexOf(self.table) + 1, box)
        self.save_button.setText(T("生成零件并存入企业库"))
        self.category.currentIndexChanged.connect(lambda *_: self._category_changed())
        add.clicked.connect(lambda *_: self.add_manual())
        self._category_changed()

    def _category_changed(self) -> None:
        cat = self.category.currentData()
        self.comp = {"category": cat, "ports": [], "params": {}}
        self.m_rows = new_part.field_rows(cat)
        self.m_field.clear()
        for r in self.m_rows:
            name = r.title().replace("缺 · ", "")
            self.m_field.addItem("★" * name.startswith("★") + " · ".join(T(x) for x in name.lstrip("★").split(" · ")), r.target)
        self.extraction, self.rows, self.manual = None, [], {}
        self.table.setRowCount(0)
        self.save_button.setEnabled(False)

    def _after_extract(self, out: dict) -> None:
        if out.get("vendor") and not self.vendor.text().strip():
            self.vendor.setText(out["vendor"])
        if out.get("model") and not self.model.text().strip():
            self.model.setText(out["model"])

    def add_manual(self) -> bool:
        docs = self.enterprise.documents() if self.enterprise is not None else []
        doc = (self.extraction or {}).get("document", {}).get("doc") or (docs[-1]["id"] if docs else None)
        if doc is None:
            self.status.setText(T("请先导入规格书（补录的值也要注明出自哪份资料）"))
            return False
        i = self.m_field.currentIndex()
        if not 0 <= i < len(self.m_rows):
            self.status.setText(T("请选择要补录的字段"))
            return False
        row = self.m_rows[i]
        try:
            pv = fill.build_pv(row, self.m_value.text(), doc=doc, page=self.m_page.value() or None,
                               quote=self.m_quote.text(), actor=self.actor.text())
        except ValueError as exc:
            self.status.setText(T(f"没有补录：{exc}"))
            return False
        self.manual[row.target] = pv
        self.status.setText(T(f"已补录 {row.label}；共补录 {len(self.manual)} 项"))
        self.save_button.setEnabled(True)
        for w in (self.m_value, self.m_quote):
            w.clear()
        return True

    def save(self) -> bool:
        if self.enterprise is None:
            return False
        actor = self.actor.text().strip()
        cat = self.category.currentData()
        base = getattr(self.library, "base", self.library)
        try:
            vals = new_part.values(self.extraction, self.chosen(), self.manual, actor)
            comp, problems, _notes = new_part.draft(cat, self.vendor.text(), self.model.text(), vals,
                                                    open_ports=self.open_ports.isChecked())
            if comp is None:
                self.status.setText(T("还不能生成零件：" + "；".join(problems[:6])))
                return False
            new_part.save(self.enterprise, comp, actor, base.get)
        except Exception as exc:  # noqa: BLE001 — 显示给用户
            self.status.setText(T(f"没有存入：{exc}"))
            return False
        library_choice.write_setting("actor", actor)
        self.saved = comp
        self.accept()
        return True
