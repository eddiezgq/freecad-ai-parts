"""库浏览器（ADR-0048 第 3 条；分类树 ADR-0142）：在 FreeCAD 中按分类树、文字、参数范围搜零件，看参数出处与复核状态，放入布局；
接到 3D 视图里选中的接口上，或拖到接口标记上松手（ADR-0142 第 7 节一，经 attach_component）。

筛选与详情的整理在 core/browser.py、分类树在 kb/taxonomy.py（纯函数）；“放入布局”经共用工具宿主调用 place_component，
与 AI 走同一套工具。

整机模板（ADR-0142 第 8 节）：树上“整机模板”下的节点列开源整机模板；详情写来源、许可证、固定提交；
MuJoCo Menagerie 的模型“下载并放入”：按固定提交下到本机缓存（kb 只存索引），用 MuJoCo 算位置，关节在“关节”窗口里转。
"""

from __future__ import annotations

import html

from PySide import QtCore, QtGui, QtWidgets

from assist.i18n import lang
from assist.i18n import tr as T
from freecad_addon.core import browser as core
from freecad_addon.core import fixture_form, structural_form
from freecad_addon.gui import view_drop
from freecad_addon.gui.fixture_dialog import FixtureDialog
from freecad_addon.gui.host import ToolsHost, _parse, get_host
from freecad_addon.gui.structural_dialog import StructuralDialog
from freecad_addon.gui.vscroll import VScroll
from kb import completeness, taxonomy
from kb import templates as tpl


class _DragTable(QtWidgets.QTableWidget):
    """零件列表：拖出去的是组件 id（view_drop.MIME），拖到 3D 视图上松手"""

    def __init__(self, ids):
        super().__init__(0, 3)
        self._ids = ids
        self.setDragEnabled(True)
        self.setDragDropMode(QtWidgets.QAbstractItemView.DragOnly)

    def startDrag(self, actions) -> None:
        cid = self._ids()
        if not cid:
            return
        drag = QtGui.QDrag(self)
        drag.setMimeData(view_drop.mime(cid))
        drag.exec_(QtCore.Qt.CopyAction)


class LibraryBrowser(QtWidgets.QDockWidget):
    placed = QtCore.Signal(object)  # 后台线程中工具调用完成后，排队回到界面线程
    generated = QtCore.Signal(object)  # 结构件生成完成（ADR-0142 第 2 步），同上
    template_ready = QtCore.Signal(object)  # 模板下载、读好（ADR-0142 第 8 节），回到界面线程放进文档

    def __init__(self, parent: QtWidgets.QWidget | None = None, host: ToolsHost | None = None):
        super().__init__(T("AI Parts 零件库"), parent)
        self.setObjectName("FapLibraryBrowser")
        self.host = host or get_host()
        self.instances: set[str] = set()  # 场景中已有的实例名（人或 AI 放入的都算）
        self.drop_error: str | None = None  # 3D 视图装不上拖放时的原因（按钮照样能用）
        self.drop_filters: list = []        # 装在各 3D 视图上的拖放过滤器
        self.host.listeners.append(self._on_scene)

        body = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(body)
        self.header = QtWidgets.QLabel(T(self.host.note))
        self.header.setWordWrap(True)
        self.library_choice = QtWidgets.QComboBox()                          # 哪一棵分类树（ADR-0164）
        self.library_choice.addItem(T("机器人库"), "robot")
        self.library_choice.addItem(T("夹具元件库（孔系组合夹具）"), "fixture")
        self.library_choice.setToolTip(T("机器人零部件与整机模板，或孔系组合夹具的元件（按尺寸生成，接到基础板的孔位上）"))
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setToolTip(T("分类树：点一个分类，下面列出它包含的零件；灰色的分类还没有零件"))
        self.text = QtWidgets.QLineEdit()
        self.text.setPlaceholderText(T("型号或厂商，如 csf 25、sgm7j"))
        self.param = QtWidgets.QComboBox()
        self.lo, self.hi = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
        self.lo.setPlaceholderText(T("最小"))
        self.hi.setPlaceholderText(T("最大"))
        rng = QtWidgets.QHBoxLayout()
        for w in (self.param, self.lo, self.hi):
            rng.addWidget(w)
        self.table = _DragTable(lambda: self.selected().id if self.selected() else None)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.detail = QtWidgets.QTextBrowser()
        self.detail.setOpenExternalLinks(True)
        self.place_button = QtWidgets.QPushButton(T("放入布局"))
        self.attach_button = QtWidgets.QPushButton(T("接到选中的接口"))
        self.attach_button.setToolTip(T("先在 3D 视图里选一个空着的接口标记，再点这里：程序挑配得上的接口接好，不用输坐标；"
                                        "也可以把零件直接拖到接口标记上松手"))
        self.remove_button = QtWidgets.QPushButton(T("删除选中的零件"))
        self.remove_button.setToolTip(T("在 3D 视图里点一下要删的零件（或它的接口标记），再点这里：零件和它的连接一起删掉；接错了就删了重接"))
        self.report_button = QtWidgets.QPushButton(T("完整度报告…"))
        self.generate_button = QtWidgets.QPushButton(T("按尺寸生成…"))
        self.generate_button.setToolTip(T("连杆、U 型支架、法兰盘或夹具元件按你给的尺寸当场生成，带端口，放进文档（ADR-0142 第 2 步、ADR-0164）"))
        self.generate_button.setVisible(False)
        self.report_button.setToolTip(T("全库每个零件缺哪些数据、缺了哪些校验会待确认、先补哪个；导出 Excel（ADR-0099）"))
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.header)
        lay.addWidget(self.library_choice)
        lay.addWidget(self.tree, 3)
        lay.addWidget(self.text)
        lay.addLayout(rng)
        lay.addWidget(self.table, 2)
        buttons = QtWidgets.QHBoxLayout()                                   # 按钮紧跟列表：下方的详情、底部的控制台再高也挡不住
        buttons.addWidget(self.generate_button)
        buttons.addWidget(self.place_button)
        buttons.addWidget(self.attach_button)
        buttons.addWidget(self.remove_button)
        buttons.addWidget(self.report_button)
        lay.addLayout(buttons)
        lay.addWidget(self.status)
        lay.addWidget(self.detail, 3)
        self.setWidget(VScroll(body))

        self.tree.itemSelectionChanged.connect(lambda *_: self._category_changed())
        self.library_choice.currentIndexChanged.connect(lambda *_: self.reload_tree(keep_node=False))
        self.tree.itemDoubleClicked.connect(lambda *_: self.generator_kind() and self.open_generator())   # 双击结构件节点直接出尺寸表
        for w in (self.text, self.lo, self.hi):
            w.textChanged.connect(lambda *_: self.refresh())
        self.param.currentIndexChanged.connect(lambda *_: self.refresh())
        self.table.itemSelectionChanged.connect(self._show_detail)
        self.place_button.clicked.connect(lambda *_: self.place_selected())
        self.attach_button.clicked.connect(lambda *_: self.attach_selected())
        self.report_button.clicked.connect(lambda *_: self.export_report())
        self.remove_button.clicked.connect(lambda *_: self.remove_selected())
        self.placed.connect(self._placed, QtCore.Qt.QueuedConnection)
        self.generate_button.clicked.connect(lambda *_: self.open_generator())
        self.generated.connect(self._generated, QtCore.Qt.QueuedConnection)
        self._rows: list[core.Row] = []
        self._outline: list[taxonomy.Node] = []
        self._templates: list[dict] = []
        self._tpl_rows: list[dict] = []
        self.template_ready.connect(self._template_ready, QtCore.Qt.QueuedConnection)
        self.reload_tree()
        self.install_drop()

    # ------------------------------------------------------------ 分类树

    def reload_tree(self, keep_node: bool = True) -> None:
        """按当前的库重建分类树（企业库换了、导入了新零件后调用）；尽量保持原来选中的节点"""
        keep = self.node_key() if keep_node else None
        which = self.library_choice.currentData() or "robot"
        try:
            self._templates = tpl.templates()
        except (OSError, ValueError) as exc:          # 模板索引坏了不影响零件
            self._templates = []
            self.status.setText(T(f"整机模板读不出来：{exc}"))
        if which == "fixture":
            self._outline = taxonomy.outline(taxonomy.load(fixture_form.TREE),
                                             fixture_form.parts_for("fixture", self.host.library().all()))
        else:
            self._outline = taxonomy.outline(taxonomy.load(), fixture_form.parts_for("robot", self.host.library().all()),
                                             self._templates)
        self.tree.blockSignals(True)
        self.tree.clear()
        en = lang() != "zh"

        def add(parent, node: taxonomy.Node):
            name = node.name_en if en and not node.auto else node.name      # 厂商、系列节点用原名
            if node.ids:
                label = f"{name} ({len(node.ids)})"
                if _generated_here(node):                                 # 有厂商目录里的件，也能按尺寸生成
                    label += T("，也可按尺寸生成")
            elif _generated_here(node):                                    # 结构件不存库，按尺寸当场生成
                label = T(f"{name}（按尺寸生成）")
            elif _has_generated(node):                                     # 下面有按尺寸生成的件：不标“还没有”，不置灰
                label = name
            else:
                label = T(f"{name}（还没有）")
            item = QtWidgets.QTreeWidgetItem(parent, [label])
            item.setData(0, QtCore.Qt.UserRole, node.key)
            if node.note and not en:                                        # 说明是树文件里的中文，英文界面不显示
                item.setToolTip(0, node.note)
            if node.empty and not _has_generated(node):
                item.setForeground(0, QtWidgets.QApplication.palette().brush(QtGui.QPalette.Disabled, QtGui.QPalette.Text))
            for c in node.children:
                add(item, c)
            if node.children and _has_generated(node):                    # 能按尺寸生成的那一支默认展开，一眼看得到
                item.setExpanded(True)
            return item

        for node in self._outline:
            add(self.tree, node).setExpanded(True)
        self.tree.blockSignals(False)
        if not (keep and self.select_node(keep)):
            self.select_node(self._outline[0].key)

    def node_key(self) -> str | None:
        items = self.tree.selectedItems()
        return items[0].data(0, QtCore.Qt.UserRole) if items else None

    def node(self) -> taxonomy.Node | None:
        key = self.node_key()
        return taxonomy.find(self._outline, key) if key else None

    def select_node(self, key: str) -> bool:
        """选中分类树里的一个节点（树节点 id，或“叶节点 id/厂商”）；找不到时返回 False"""
        it = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while it.value():
            item = it.value()
            if item.data(0, QtCore.Qt.UserRole) == key:
                self.tree.setCurrentItem(item)          # 选中变了会经 itemSelectionChanged 刷新列表
                item.setSelected(True)
                self._category_changed()
                return True
            it += 1
        return False

    # ------------------------------------------------------------ 列表

    @property
    def current_category(self) -> str | None:
        node = self.node()
        return node.category if node else None

    def generator_kind(self) -> str | None:
        """选中的是结构件节点时，返回要生成的种类（link / u_bracket / flange_plate）；
        夹具元件节点返回 fixture:<种类>（ADR-0164）"""
        key = self.node_key()
        if not key:
            return None
        leaf = key.split("/", 1)[0]
        if leaf in fixture_form.KINDS:
            return f"fixture:{fixture_form.KINDS[leaf]}"
        return structural_form.KINDS.get(leaf)

    def _category_changed(self) -> None:
        cat = self.current_category
        self.generate_button.setVisible(self.generator_kind() is not None)
        self.param.blockSignals(True)
        self.param.clear()
        self.param.addItem(T("按参数范围（不限）"), None)
        for label, path in core.KEY_FIELDS.get(cat or "", []):
            unit = core.unit_of(path)
            self.param.addItem(f"{T(label)}{f' ({unit})' if unit and lang() != 'zh' else f'（{unit}）' if unit else ''}", path)
        self.param.blockSignals(False)
        self.refresh()

    @staticmethod
    def _num(text: str) -> float | None:
        try:
            return float(text) if text.strip() else None
        except ValueError:
            return None

    def refresh(self) -> None:
        node = self.node()
        cat, path = self.current_category, self.param.currentData()
        if cat == tpl.CATEGORY:
            self._refresh_templates(node)
            return
        self._tpl_rows = []
        lo, hi = self._num(self.lo.text()), self._num(self.hi.text())
        ranges = {path: (lo, hi)} if path and (lo is not None or hi is not None) else None
        self._rows = core.rows(self.host.library().all(), cat, self.text.text(), ranges,
                               only=node.ids if node is not None else None)
        labels = [label for label, _ in core.KEY_FIELDS.get(cat or "", [])]
        heads = ["厂商", "型号"] + (labels if cat else ["品类"])
        self.table.setColumnCount(len(heads))
        self.table.setHorizontalHeaderLabels([T(h) for h in heads])
        self.table.setRowCount(len(self._rows))
        for i, r in enumerate(self._rows):
            cells = [r.vendor, r.model] + ([v for _, v in r.key] if cat else [core.CATEGORIES.get(r.category, "")])
            for j, text in enumerate(cells):
                self.table.setItem(i, j, QtWidgets.QTableWidgetItem(T(text)))
        self.table.resizeColumnsToContents()
        self.status.setText(T(f"{len(self._rows)} 个组件"))
        self._show_detail()

    def selected(self) -> core.Row | None:
        if self._tpl_rows:
            return None
        idx = self.table.currentRow()
        return self._rows[idx] if 0 <= idx < len(self._rows) and self.table.selectedItems() else None

    # ------------------------------------------------------------ 整机模板（ADR-0142 第 8 节）

    def _refresh_templates(self, node) -> None:
        ids = set(node.ids) if node is not None else set()
        text = self.text.text().strip().lower()
        self._rows = []
        self._tpl_rows = [t for t in self._templates if t["id"] in ids
                          and (not text or text in f"{t['vendor']} {t['name_en']} {t['name']}".lower())]
        self._tpl_rows.sort(key=lambda t: (t["vendor"], t["name_en"]))
        heads = ["厂商", "型号", "类型", "自由度", "许可证"]
        self.table.setColumnCount(len(heads))
        self.table.setHorizontalHeaderLabels([T(h) for h in heads])
        self.table.setRowCount(len(self._tpl_rows))
        zh = lang() == "zh"
        for i, t in enumerate(self._tpl_rows):
            kind = tpl.TYPE_NAMES[t["template_type"]][0 if zh else 1]
            for j, text_ in enumerate([t["vendor"], t["name"] if zh else t["name_en"], kind, str(t["dof"]),
                                       t["source"]["license"]]):
                self.table.setItem(i, j, QtWidgets.QTableWidgetItem(text_))
        self.table.resizeColumnsToContents()
        self.status.setText(T(f"{len(self._tpl_rows)} 台整机模板"))
        self._show_detail()

    def selected_template(self) -> dict | None:
        idx = self.table.currentRow()
        ok = 0 <= idx < len(self._tpl_rows) and self.table.selectedItems()
        return self._tpl_rows[idx] if ok else None

    def _template_detail(self, t: dict) -> None:
        esc = html.escape
        s = t["source"]
        zh = lang() == "zh"
        origin = {"menagerie": "MuJoCo Menagerie", "robot_descriptions": "robot_descriptions"}[s["origin"]]
        url = tpl.repo_url(t)
        rows = [("类型", tpl.TYPE_NAMES[t["template_type"]][0 if zh else 1]), ("自由度", f"{t['dof']}（{T('来自开源仿真模型，不是厂商规格书；只供浏览、对比、做起点，不参加判定')}）"),
                ("来源", origin), ("许可证", s["license"]), ("署名", s["attribution"]),
                ("固定提交", s["commit"]), ("模型文件", s["model_path"])]
        body = "".join(f"<tr><td>{esc(T(k))}</td><td>{esc(v)}</td></tr>" for k, v in rows)
        can = tpl.placeable(t)
        how = (T("点“下载并放入”：按固定提交从 GitHub 下这台的模型到本机缓存（不上传），放进文档；关节在“关节”窗口里转。")
               if can else T("这台是 URDF 模型，这一步只能浏览、看来源；放进文档以后再做。"))
        self.detail.setHtml(f"<h3>{esc(t['name'] if zh else t['name_en'])}</h3>"
                            f"<table cellspacing='0' cellpadding='3' border='1'>{body}</table>"
                            f"<p><a href='{esc(url)}'>{esc(url)}</a></p><p>{esc(how)}</p>")
        self.place_button.setText(T("下载并放入"))
        self.place_button.setEnabled(can)
        self.attach_button.setEnabled(False)

    def place_template(self, t: dict, confirm: bool = True, fetch=None, root=None) -> bool:
        """下载（下过的不再下）并读模型，在后台线程里做；读好后回到界面线程放进当前文档"""
        import threading

        from freecad_addon.core import template_fetch

        if not tpl.placeable(t):
            self.status.setText(T("这台是 URDF 模型，这一步只能浏览"))
            return False
        kw = {"root": root} if root is not None else {}
        if confirm and template_fetch.cached(t, **kw) is None:
            s = t["source"]
            ask = T(f"从 GitHub 按固定提交 {s['commit'][:12]} 下载 {t['name_en']} 的模型（许可证 {s['license']}），"
                    f"存到本机缓存，不上传。模型文件有大有小，几兆到几十兆。继续吗？")
            if QtWidgets.QMessageBox.question(self, T("下载并放入"), ask) != QtWidgets.QMessageBox.Yes:
                return False
        self.place_button.setEnabled(False)
        self.status.setText(T(f"正在下载 {t['name_en']} …"))

        def work():
            try:
                from freecad_addon.core.template_model import TemplateModel

                args = {"progress": lambda i, n: None, **kw}
                if fetch is not None:
                    args["fetch"] = fetch
                path = template_fetch.download(t, **args)
                self.template_ready.emit((t, TemplateModel(path)))
            except Exception as exc:  # noqa: BLE001 —— 网络、模型读不了：写在状态行
                self.template_ready.emit((t, exc))

        threading.Thread(target=work, daemon=True).start()
        return True

    def _template_ready(self, item) -> None:
        from freecad_addon.fc import template_doc

        t, model = item
        self.place_button.setEnabled(True)
        if isinstance(model, Exception):
            self.status.setText(T(f"没有放入 {t['name_en']}：{model}"))
            return
        label = t["name"] if lang() == "zh" else t["name_en"]
        group = template_doc.place(model, label, template_id=t["id"])
        self.last_template = group
        self.status.setText(T(f"已放入 {label}（{len(model.joints)} 个关节，在“关节”窗口里转）"))

    # ------------------------------------------------------------ 详情

    def relang(self) -> None:
        self._show_detail()

    def _show_detail(self) -> None:
        if self._tpl_rows or self.current_category == tpl.CATEGORY:
            t = self.selected_template()
            if t is not None:
                self._template_detail(t)
                return
            self.place_button.setText(T("下载并放入"))
            self.place_button.setEnabled(False)
            self.attach_button.setEnabled(False)
            self.detail.setHtml(T("<p style='color:#666'>选一台整机模板查看来源与许可证。</p>"))
            return
        self.place_button.setText(T("放入布局"))
        row = self.selected()
        self.place_button.setEnabled(row is not None)
        self.attach_button.setEnabled(row is not None)
        if row is None:
            self.detail.setHtml(T("<p style='color:#666'>选一个组件查看参数出处与复核状态。</p>"))
            return
        lib = self.host.library()
        where = getattr(lib, "origin", lambda _cid: None)(row.id)
        head = {"enterprise": "<p><b>来自企业库</b>（企业自己补充或新建的数据）</p>",
                "public": "<p style='color:#666'>来自公共库</p>"}.get(where, "")
        comp = lib.get(row.id)
        self.detail.setHtml(T(head) + render_detail(core.detail(comp)) + render_gaps(completeness.component_gaps(comp)))

    # ------------------------------------------------------------ 完整度报告

    def export_report(self, path: str | None = None) -> str | None:
        """全库的完整度报告导出 Excel；path 不给时让人选保存位置"""
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, T("导出完整度报告"), T("零件库完整度.xlsx"), T("Excel (*.xlsx)"))
            if not path:
                return None
        rep = completeness.report(self.host.library().all())
        completeness.to_excel(rep, path)
        self.status.setText(T(f"完整度报告：{rep['count']} 个组件，{rep['complete']} 个数据齐全；已导出 {path}"))
        return path

    # ------------------------------------------------------------ 放入布局

    def _on_scene(self, name: str, info: dict) -> None:
        layout = (info.get("result") or {}).get("layout")
        if layout is not None:  # 人或 AI 放入、删除实例后，按当前布局更新已有实例名
            self.instances = {i["instance"] for i in layout.get("instances", [])}

    def place_selected(self) -> str | None:
        t = self.selected_template() if self._tpl_rows else None
        if t is not None:
            return t["id"] if self.place_template(t) else None
        row = self.selected()
        if row is None:
            return None
        inst = core.instance_name(row.category, self.instances)
        self.place_button.setEnabled(False)
        self.status.setText(T(f"正在放入 {inst} …"))
        self.host.call_in_background("place_component", {"instance": inst, "component_id": row.id},
                                     lambda out: self.placed.emit((inst, out)))
        return inst

    def _placed(self, item) -> None:
        inst, out = item
        self.place_button.setEnabled(self.selected() is not None)
        self.attach_button.setEnabled(self.selected() is not None)
        if isinstance(out, Exception) or out.is_error:
            text = str(out) if isinstance(out, Exception) else "；".join(out.texts)
            self.status.setText(T(f"没有放入 {inst}：{text}"))
        elif inst == "remove":
            r = _parse(out) or {}
            n = len(r.get("dropped_connections", []))
            self.status.setText(T(f"已删除 {r.get('removed')}") + (T(f"，断开 {n} 处连接") if n else ""))
        elif inst == "attach":
            r = _parse(out) or {}
            also = r.get("connected", [])[1:]
            self.status.setText(T(f"已放入 {r.get('instance')}，接在 {r.get('to')}；{T(r.get('reason', ''))}")
                                + (T(f"；顺带接上 {'、'.join(also)}") if also else ""))
        else:
            self.status.setText(T(f"已放入 {inst}（显示在 FapLayout 文档中）"))
        self.install_drop()

    # ------------------------------------------------------------ 按端口对接（ADR-0142 第 7 节一）

    @staticmethod
    def selected_port() -> str | None:
        """3D 视图里选中的那一个接口标记；没选或选了不止一个时 None"""
        try:
            from freecad_addon.gui.check_panel import PortConnector

            refs = PortConnector.selected_refs()
        except ImportError:
            return None
        return refs[0] if len(refs) == 1 else None

    def attach(self, component_id: str, to: str) -> None:
        """把组件接到 to（“实例.端口”）上；结果写在状态行"""
        self.attach_button.setEnabled(False)
        self.status.setText(T(f"正在接到 {to} …"))
        self.host.call_in_background("attach_component", {"component_id": component_id, "to": to},
                                     lambda out: self.placed.emit(("attach", out)))

    def attach_selected(self, to: str | None = None) -> bool:
        row = self.selected()
        to = to or self.selected_port()
        if row is None or to is None:
            self.status.setText(T("先在列表里选一个零件，再在 3D 视图里选一个空着的接口标记"))
            return False
        self.attach(row.id, to)
        return True

    @staticmethod
    def selected_instance() -> str | None:
        """3D 视图里选中的零件（选零件本身或它的接口标记都算）；没选或选了不止一个零件时 None"""
        try:
            import FreeCADGui
        except ImportError:
            return None
        names = {o.FapInstance for o in FreeCADGui.Selection.getSelection() if getattr(o, "FapInstance", None)}
        return names.pop() if len(names) == 1 else None

    def remove_selected(self, instance: str | None = None) -> bool:
        """删除 3D 视图里选中的零件，连同它的连接（place_component 的 remove）"""
        inst = instance or self.selected_instance()
        if inst is None:
            self.status.setText(T("先在 3D 视图里点一下要删的零件"))
            return False
        self.status.setText(T(f"正在删除 {inst} …"))
        self.host.call_in_background("place_component", {"instance": inst, "remove": True},
                                     lambda out: self.placed.emit(("remove", out)))
        return True

    def drop(self, component_id: str, ref: str | None) -> None:
        """从列表拖到 3D 视图上松手：落在接口标记上就接上，别处就只放进文档"""
        if ref:
            self.attach(component_id, ref)
            return
        comp = self.host.lookup(component_id) or {}
        inst = core.instance_name_for(comp, self.instances)
        self.status.setText(T(f"正在放入 {inst} …"))
        self.host.call_in_background("place_component", {"instance": inst, "component_id": component_id},
                                     lambda out: self.placed.emit((inst, out)))

    def install_drop(self) -> None:
        try:
            self.drop_filters = view_drop.install(self.drop)
        except Exception as exc:  # noqa: BLE001 —— 没有 3D 视图（或 FreeCAD 版本取不到）时只是不能拖放，按钮照样能用
            self.drop_error = str(exc)

    # ------------------------------------------------------------ 按尺寸生成结构件（ADR-0142 第 2 步）

    def open_generator(self) -> str | None:
        kind = self.generator_kind()
        if kind is None:
            return None
        if kind.startswith("fixture:"):
            fdlg = FixtureDialog(kind.split(":", 1)[1], self)
            if fdlg.exec() != QtWidgets.QDialog.Accepted or fdlg.args is None:
                return None
            return self.generate(fdlg.args, self.selected_port())
        dlg = StructuralDialog(kind, self.host.library().all(), self)
        if dlg.exec() != QtWidgets.QDialog.Accepted or dlg.args is None:
            return None
        return self.generate(dlg.args, self.selected_port())

    def generate(self, args: dict, to: str | None = None) -> str:
        """生成结构件或夹具元件，再放进布局；to 给了（3D 视图里选着一个接口）就接到它上面。返回要放的实例名"""
        fixture = "system" in args                                           # 夹具元件（ADR-0164）
        inst = core.instance_name(core.FIXTURE_BASE.get(args["kind"], args["kind"]) if fixture else args["kind"],
                                  self.instances)
        self.generate_button.setEnabled(False)
        self.status.setText(T(f"正在生成 {inst} …"))

        def done(out):
            if isinstance(out, Exception) or out.is_error:
                self.generated.emit((inst, out))
                return
            cid = (_parse(out) or {}).get("component", {}).get("id")
            if to:
                self.host.call_in_background("attach_component", {"component_id": cid, "to": to, "instance": inst},
                                             lambda placed: self.generated.emit((inst, placed)))
                return
            self.host.call_in_background("place_component", {"instance": inst, "component_id": cid},
                                         lambda placed: self.generated.emit((inst, placed)))

        self.host.call_in_background("generate_fixture_element" if fixture else "generate_structural", args, done)
        return inst

    def _generated(self, item) -> None:
        inst, out = item
        self.generate_button.setEnabled(True)
        if isinstance(out, Exception) or out.is_error:
            text = str(out) if isinstance(out, Exception) else "；".join(out.texts)
            self.status.setText(T(f"没有生成 {inst}：{text}"))
        else:
            r = _parse(out) or {}
            where = T(f"，接在 {r['to']}") if r.get("to") else ""
            self.status.setText(T(f"已生成并放入 {inst}（显示在 FapLayout 文档中）") + where)
        self.install_drop()

    def closeEvent(self, event) -> None:
        if self._on_scene in self.host.listeners:
            self.host.listeners.remove(self._on_scene)
        super().closeEvent(event)


def _has_generated(node: taxonomy.Node) -> bool:
    """节点本身或下面某一级有按尺寸生成的结构件（例如“结构件”下还有空着的转接件、紧固件）"""
    return _generated_here(node) or any(_has_generated(c) for c in node.children)


def _generated_here(node: taxonomy.Node) -> bool:
    """结构件、夹具元件节点（及只含这些的上级节点）：零件按尺寸当场生成，不存库，不算“还没有”"""
    if node.category == "structural":
        return True
    if node.category == "fixture_element":       # 只能从目录入库的种类（钻套、紧固件、零点等，ADR-0177）不能按尺寸生成
        return node.key.split("/")[0] not in fixture_form.CATALOG_ONLY
    return bool(node.children) and node.category is None and all(_generated_here(c) for c in node.children)


def render_detail(d: dict) -> str:
    esc = html.escape

    def table(items: list[dict]) -> str:
        if not items:
            return T("<p style='color:#666'>（无）</p>")
        rows = "".join(
            f"<tr><td>{esc(T(i['name']))}</td><td><b>{esc(T(i['value']))}</b></td><td>{esc(T(i['condition']))}</td>"
            f"<td>{esc(T(i['source']))}</td><td>{esc(T(i['review']))}</td></tr>" for i in items)   # 工况：公共库里的中文说明在 en.json 有英文；企业资料原文翻不到的照原样
        return (T("<table cellspacing='0' cellpadding='3' border='1'>"
                  "<tr><th>项</th><th>值</th><th>工况</th><th>来源</th><th>复核</th></tr>") + rows + "</table>")

    sep = "、" if lang() == "zh" else ", "
    parts = [f"<h3>{esc(T(d['title']))}</h3>",
             T(f"<p>{esc(T(d['category']))} · <code>{esc(d['id'])}</code><br>"
               f"来源：{esc(sep.join(d['docs']) or '—')} · 已复核 {esc(d['reviewed'])} · 许可 {esc(d['license'])}</p>"),
             T("<h4>参数</h4>"), table(d["params"]), T("<h4>端口</h4>")]
    for p in d["ports"]:
        extra = "，按配套件定制（厂商不规定）" if p["configurable"] else ""
        parts.append(f"<p><b>{esc(p['id'])}</b> {esc(T(p['kind']))} · {esc(p['type'])} · {esc(p['dir'])}{esc(T(extra))}</p>")
        parts.append(table(p["spec"]))
    return "".join(parts)


def render_gaps(gaps: list[dict]) -> str:
    """选中组件缺的数据：缺什么、缺了哪些校验会待确认、去哪找"""
    esc = html.escape
    if not gaps:
        return T("<h4>缺的数据</h4><p style='color:#666'>校验用到的数据齐全。</p>")

    def checks(g):
        names = ("、" if lang() == "zh" else ", ").join(f"{c} {T(completeness.CHECK_NAMES.get(c, ''))}".strip() for c in g["checks"])
        return names or (T("关键参数，入库复核要") if g["key"] else "—")

    rows = "".join(f"<tr><td>{esc(T(g['field']))}</td><td>{esc(checks(g))}</td><td>{esc(T(g['hint']))}</td></tr>" for g in gaps)
    return (T("<h4>缺的数据</h4><table cellspacing='0' cellpadding='3' border='1'>"
              "<tr><th>字段</th><th>缺了会待确认的校验</th><th>去哪找</th></tr>") + rows + "</table>")
