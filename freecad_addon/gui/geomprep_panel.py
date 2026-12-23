"""“几何准备”面板（细则-F12 决定 8）：分析设置前一页。列出几何体检单，每条一个勾选框，缺省按 AI 建议勾（没有 AI 按程序缺省）；
点一条在三维视图里选中那个位置；点“应用”写进算例，准备后的几何另放一个对象，原模型不改。"""

from __future__ import annotations

import json
from pathlib import Path

import FreeCAD
import FreeCADGui

from assist.i18n import tr as T

_LAST = None          # 最近打开的面板（验收宏、测试用）


class GeomPrepPanel:
    def __init__(self, analysis, client_factory=None):
        from PySide import QtWidgets

        from freecad_addon.fc import fem_flow as F

        self.an = analysis
        self.client_factory = client_factory or F.llm_client
        self.study, self.sv, self.ai, self.result = None, None, None, None
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("几何准备"))
        lay = QtWidgets.QVBoxLayout(self.form)
        self.status = QtWidgets.QLabel(T("正在做几何体检……"))
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        lay.addWidget(QtWidgets.QLabel(T("想算什么（给 AI 看，可不写）：")))
        self.text = QtWidgets.QLineEdit()
        self.text.setObjectName("fapGeomStatement")
        draft = json.loads(getattr(analysis, "FapDraft", "") or "{}") if "FapDraft" in analysis.PropertiesList else {}
        self.text.setText(draft.get("statement", ""))
        lay.addWidget(self.text)
        row = QtWidgets.QHBoxLayout()
        self.ai_btn = QtWidgets.QPushButton(T("AI 建议"))
        self.ai_btn.setObjectName("fapGeomAI")
        self.ai_btn.clicked.connect(self.ask_ai)
        self.apply_btn = QtWidgets.QPushButton(T("应用"))
        self.apply_btn.setObjectName("fapGeomApply")
        self.apply_btn.clicked.connect(self.apply)
        for b in (self.ai_btn, self.apply_btn):
            b.setEnabled(False)
            row.addWidget(b)
        lay.addLayout(row)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setObjectName("fapGeomItems")
        self.tree.setHeaderLabels([T("采纳"), T("编号"), T("零件"), T("内容"), T("连接方式"), T("理由 / 影响")])
        self.tree.itemClicked.connect(self.pick)
        self.tree.setMinimumHeight(260)
        lay.addWidget(self.tree)
        self.info = QtWidgets.QLabel("")
        self.info.setWordWrap(True)
        self.info.setObjectName("fapGeomInfo")
        lay.addWidget(self.info)
        self.combos = {}
        self.start()

    # ------------------------------------------------------------ 体检
    def work_dir(self) -> Path:
        return Path(getattr(self.an, "FapWorkDir", "") or Path(FreeCAD.getUserAppDataDir()) / "fap_fea" / self.an.Document.Name) / "geometry_prep"

    def start(self):
        from freecad_addon.fc import fem_geomprep as G
        from freecad_addon.gui.fem_commands import _in_background

        try:                                           # 分析设置之前：先接管选中的（或文档里的）实体零件
            sel = [o for o in FreeCADGui.Selection.getSelection() if getattr(o, "Shape", None) is not None]
            cands = sel or [o for o in self.an.Document.Objects if o.TypeId == "Part::Feature" and o.Shape.Solids
                            and getattr(o, "ViewObject", None) is not None and o.ViewObject.Visibility]
            G.adopt(self.an, cands, self.work_dir())
        except Exception as exc:  # noqa: BLE001 — 交给界面显示
            self.status.setText(T(f"几何体检没做完：{exc}"))
            return

        def done(r):
            if isinstance(r, Exception):
                self.status.setText(T(f"几何体检没做完：{r}"))
                return
            self.study, self.sv = r
            from assist import fea_geom

            self.fill(fea_geom.default_choice(self.sv), {})
            n = len(self.sv["items"])
            self.status.setText(T(f"几何体检：{n} 条（布尔容差 {self.sv['tolerance_mm']:.3g} mm）；缺省按程序规则勾，点“AI 建议”按你想算的改")
                                if n else T("几何体检：没有要处理的地方"))
            self.ai_btn.setEnabled(bool(n))
            self.apply_btn.setEnabled(bool(n))
        _in_background(lambda: G.survey(self.an), done)

    def fill(self, chosen: dict, why: dict):
        from PySide import QtCore, QtWidgets

        from freecad_addon.fc import fem_geomprep as G

        self.tree.clear()
        self.combos = {}
        for it in self.sv["items"]:
            w = QtWidgets.QTreeWidgetItem(["", it["id"], it["body"], G.ui_text(it), "", why.get(it["id"], "")])
            w.setData(0, QtCore.Qt.UserRole, it["id"])
            can = it["action"] is not None and not it["blocked"]
            w.setFlags(w.flags() | QtCore.Qt.ItemIsUserCheckable if can else w.flags() & ~QtCore.Qt.ItemIsUserCheckable)
            w.setCheckState(0, QtCore.Qt.Checked if chosen.get(it["id"]) else QtCore.Qt.Unchecked)
            if it["blocked"]:
                w.setText(5, T(it["blocked"]))
            if it.get("needs"):
                w.setToolTip(3, T(f"要先采纳 {'、'.join(it['needs'])}"))
            self.tree.addTopLevelItem(w)
            if it["kind"] in ("contact", "gap") and can:
                box = QtWidgets.QComboBox()
                box.addItem(T("绑定"), "bonded")
                box.addItem(T("接触"), "contact")
                box.setCurrentIndex(1 if chosen.get(it["id"]) == "contact" else 0)
                self.tree.setItemWidget(w, 4, box)
                self.combos[it["id"]] = box
        for c in range(self.tree.columnCount()):
            self.tree.resizeColumnToContents(c)

    def chosen(self) -> dict:
        from PySide import QtCore

        out = {}
        for i in range(self.tree.topLevelItemCount()):
            w = self.tree.topLevelItem(i)
            k = w.data(0, QtCore.Qt.UserRole)
            if w.checkState(0) == QtCore.Qt.Checked:
                out[k] = self.combos[k].currentData() if k in self.combos else True
        return out

    def set_checked(self, chosen: dict) -> None:
        """验收宏、测试用：按给定的勾选改面板"""
        from PySide import QtCore

        for i in range(self.tree.topLevelItemCount()):
            w = self.tree.topLevelItem(i)
            k = w.data(0, QtCore.Qt.UserRole)
            w.setCheckState(0, QtCore.Qt.Checked if chosen.get(k) else QtCore.Qt.Unchecked)
            if k in self.combos and isinstance(chosen.get(k), str):
                self.combos[k].setCurrentIndex(self.combos[k].findData(chosen[k]))

    # ------------------------------------------------------------ AI
    def ask_ai(self):
        from assist import fea_edition, fea_geom
        from assist.i18n import lang
        from freecad_addon.gui.fem_commands import _in_background

        try:
            fea_edition.gate(feature="AI 几何准备建议")
        except fea_edition.NeedsPro as exc:            # 体检、手动勾选免费；AI 建议是专业版功能（同一句话起草）
            self.info.setText(T(str(exc)))
            return
        try:
            client = self.client_factory()
        except Exception as exc:  # noqa: BLE001 — 没配 AI：照程序缺省
            self.info.setText(T(f"没有配置 AI（{exc}）：照程序缺省勾"))
            return
        self.ai_btn.setEnabled(False)
        self.info.setText(T("AI 正在看体检单……"))
        statement = self.text.text()

        def done(r):
            self.ai_btn.setEnabled(True)
            if isinstance(r, Exception):
                self.info.setText(T(f"AI 建议没有拿到：{r}；照程序缺省勾"))
                return
            self.ai = r
            why = {s["item"]: (s["reason"] + ("；" + s["effect"] if s.get("effect") else "")) for s in r["suggestions"]}
            self.fill(r["chosen"], why)
            lines = [T(f"AI 建议（{'回放' if r['simulated'] else r.get('provider') or 'AI'}）：采纳 {len(r['chosen'])} 条")]
            lines += [T(f"未采用 {x['item']}：{x['reason']}") for x in r["rejected"]]
            if r["missed"]:
                lines.append(T(f"AI 没表态：{'、'.join(r['missed'])}（请你定）"))
            self.info.setText("\n".join(lines))
        _in_background(lambda: fea_geom.suggest(statement, self.sv, client, study=self.study,
                                                model=getattr(client, "model", None) or fea_geom.DEFAULT_MODEL, lang=lang()), done)

    # ------------------------------------------------------------ 点一条、应用
    def pick(self, w, _col=0):
        from PySide import QtCore

        from freecad_addon.fc import fem_geomprep as G

        k = w.data(0, QtCore.Qt.UserRole)
        it = next(x for x in self.sv["items"] if x["id"] == k)
        FreeCADGui.Selection.clearSelection()
        for part, subs in G.highlight(self.an, it):
            if subs:
                for s in subs:
                    FreeCADGui.Selection.addSelection(part, s)
            else:
                FreeCADGui.Selection.addSelection(part)
        try:
            FreeCADGui.SendMsgToActiveView("ViewSelection")
        except Exception:  # noqa: BLE001, S110 — 没有三维视图时不缩放
            pass

    def apply(self):
        from freecad_addon.fc import fem_geomprep as G

        try:
            self.result = G.apply(self.an, self.study, self.sv, self.chosen(), self.work_dir(), self.ai)
        except Exception as exc:  # noqa: BLE001 — 交给界面显示
            self.info.setText(T(f"没有应用：{exc}"))
            return
        r = self.result
        lines = [T(f"已写进算例：拆出零件 {len(r['parts'])} 个，候选连接 {r['connections']} 条，准备后的几何 {len(r['prepared'])} 个对象")]
        if r["prepared"]:
            lines.append(T("要看准备后的几何：在模型树里选中它，按空格显示；支承、载荷仍加在原零件上"))
        lines += [T(f"没写进去：{m}") for m in r["refused"]]
        self.info.setText("\n".join(lines))

    def accept(self):
        FreeCADGui.Control.closeDialog()
        return True

    def reject(self):
        return self.accept()

    def getStandardButtons(self):
        from freecad_addon.gui.fem_commands import _close_button

        return _close_button()


class FemGeomPrepCommand:
    def GetResources(self):
        from freecad_addon.gui.fem_commands import ICONS

        return {"Pixmap": str(ICONS / "fem_geomprep.svg"), "MenuText": T("几何准备"),
                "ToolTip": T("算前几何体检：重叠、缝隙、拆装配、贴合面、窄条面、小特征、薄壁、直杆、对称面；AI 建议，勾选后应用")}

    def IsActive(self):
        from freecad_addon.gui.fem_commands import _analysis

        return _analysis() is not None

    def Activated(self):
        global _LAST
        from freecad_addon.gui.fem_commands import _analysis

        _LAST = GeomPrepPanel(_analysis())
        FreeCADGui.Control.showDialog(_LAST)
