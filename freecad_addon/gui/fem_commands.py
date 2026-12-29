"""FEM 工作台里加的按钮（ADR-0093 补充十二第 3 步）：一句话起草、计算并核查、出报告；
细则-F2.5 加“分析设置”（不用 AI，手点材料模型、工况、组合、分析步）与“结果曲线”（谐响应、瞬态）。

用 FreeCAD 1.0 的 `addWorkbenchManipulator` 放进 FEM 工作台的“求解”工具栏和菜单（插在“运行求解器”前面），不改 FreeCAD。
逻辑在 `freecad_addon/fc/fem_flow.py`；这里只管输入、后台线程与显示。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import FreeCAD
import FreeCADGui

from assist.i18n import tr as T
from freecad_addon.fc import fem_flow as F

ICONS = Path(__file__).with_name("icons")
ANCHOR = "FEM_SolverRun"          # 插在 FEM 工作台“运行求解器”按钮前面（只有 FEM 工作台有这个按钮）
CMDS = ("FAP_FemDraft", "FAP_FemGeomPrep", "FAP_FemSetup", "FAP_FemRun", "FAP_FemMesh", "FAP_FemShellBeam", "FAP_FemDesign", "FAP_FemTopology", "FAP_FemReport", "FAP_FemCurves", "FAP_FemAnim")
_LAST_PANEL = None                # 最近打开的起草面板（录屏演示、测试用）


def _label(zh: str) -> str:
    """问渠有限元版里没有“零件库”：按钮名去掉“（零件库）”（ADR-0096 第 6 步）"""
    from assist import fea_edition

    return zh.replace("（零件库）", "") if fea_edition.edition() == "fea" else zh


def _mw():
    return FreeCADGui.getMainWindow()


def _analysis():
    """当前分析：选中的分析节点，或文档里本仓库建的那个（多个时取选中的）"""
    sel = [o for o in FreeCADGui.Selection.getSelection() if o.TypeId == "Fem::FemAnalysis"]
    if sel:
        return sel[0]
    doc = FreeCAD.ActiveDocument
    found = [o for o in (doc.Objects if doc else []) if o.TypeId == "Fem::FemAnalysis"]
    return found[-1] if found else None


def _say(title: str, text: str, warn: bool = False) -> None:
    from PySide import QtWidgets

    (QtWidgets.QMessageBox.warning if warn else QtWidgets.QMessageBox.information)(_mw(), T(title), T(text))


def _in_background(work, done) -> None:
    """work() 在后台线程跑；done(结果或异常) 回到界面线程"""
    from PySide import QtCore

    box: dict = {}

    def run():
        try:
            box["out"] = work()
        except Exception as exc:  # noqa: BLE001 — 交给界面显示
            box["out"] = exc

    t = threading.Thread(target=run, name="fap-fem", daemon=True)
    t.start()
    timer = QtCore.QTimer(_mw())

    def poll():
        if not t.is_alive():
            timer.stop()
            done(box.get("out"))

    timer.timeout.connect(poll)
    timer.start(100)


_LAST_PROGRESS = None          # 最近一次的进度小窗（验收宏点它的“停止”）


class RunProgress:
    """计算中的小窗：在算哪一层、已用多久，和“停止”按钮（细则-F3 第二节第 2 条）。停了不留半截结果"""

    def __init__(self, title: str):
        from PySide import QtCore, QtWidgets

        from analysis.fea import solve

        self.solve = solve
        self.t0 = time.monotonic()
        self.text, self.sec = "准备网格……", None
        self.dlg = QtWidgets.QDialog(_mw())
        self.dlg.setWindowTitle(T(title))
        self.dlg.setModal(False)
        lay = QtWidgets.QVBoxLayout(self.dlg)
        self.label = QtWidgets.QLabel(T(self.text))
        self.label.setMinimumWidth(380)
        lay.addWidget(self.label)
        self.stop = QtWidgets.QPushButton(T("停止"))
        self.stop.clicked.connect(self.cancel)
        lay.addWidget(self.stop)
        self.timer = QtCore.QTimer(self.dlg)
        self.timer.timeout.connect(self.refresh)
        solve.set_progress(self.on_progress)
        from analysis.fea import scale

        self.scale = scale
        self.ask, self.answer, self.answered = None, False, threading.Event()
        scale.set_confirm(self.on_confirm)
        self.dlg.show()
        self.timer.start(500)

    def on_confirm(self, pl, what) -> bool:        # 计算线程里调：交给界面线程问，等人回答（细则-F3 第二节第 2 条）
        self.answered.clear()
        self.ask = (pl, what)
        while not self.answered.wait(0.2):
            if self.solve.CANCEL.is_set():
                return False
        return self.answer

    def on_progress(self, text: str, seconds) -> None:      # 计算线程里调：只存下来，界面线程的计时器去显示
        self.text, self.sec = text, seconds

    def refresh(self) -> None:
        if self.ask:
            from PySide import QtWidgets

            pl, what = self.ask
            self.ask = None
            text = self.scale.describe(pl, what, T) + T("。算吗？")
            r = QtWidgets.QMessageBox.question(self.dlg, T("算前估计"), text)
            self.answer = r == QtWidgets.QMessageBox.Yes
            self.answered.set()
        part = T(f"，这次求解已用 {self.sec:.0f} 秒") if self.sec is not None else ""
        self.label.setText(T(self.text) + part + T(f"（共已用 {time.monotonic() - self.t0:.0f} 秒）"))

    def cancel(self) -> None:
        self.solve.CANCEL.set()
        self.stop.setEnabled(False)
        self.text, self.sec = "正在停止……", None

    def close(self) -> None:
        self.timer.stop()
        self.solve.set_progress(None)
        self.scale.set_confirm(None)
        self.answered.set()
        self.dlg.close()


class DraftPanel:
    """任务面板：一句话 → 起草 → 追问与未采用的提议 → 确认"""

    def __init__(self, parts: list, client_factory=F.llm_client):
        from PySide import QtWidgets

        self.parts, self.client_factory, self.analysis = parts, client_factory, None
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("一句话起草算例（AI 起草，程序核对，人确认）"))
        lay = QtWidgets.QVBoxLayout(self.form)
        lay.addWidget(QtWidgets.QLabel(T("零件：") + T("、").join(o.Label for o in parts)))
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setPlaceholderText(T("例：肩关节空心轴，45 钢调质。Ø70 法兰那一端的端面固定，在 Ø42.75 花键段上加峰值扭矩 92.5 N·m。"))
        lay.addWidget(self.text)
        self.go = QtWidgets.QPushButton(T("起草"))
        self.go.clicked.connect(self.draft)
        lay.addWidget(self.go)
        self.info = QtWidgets.QTextBrowser()
        lay.addWidget(self.info)
        self.handled = QtWidgets.QCheckBox(T("追问都已处理（在 FEM 里补好了，或判断不需要）"))
        lay.addWidget(self.handled)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel(T("确认人：")))
        self.by = QtWidgets.QLineEdit()
        row.addWidget(self.by)
        self.ok = QtWidgets.QPushButton(T("确认算例"))
        self.ok.clicked.connect(self.confirm)
        self.ok.setEnabled(False)
        row.addWidget(self.ok)
        lay.addLayout(row)

    def draft(self):
        doc = FreeCAD.ActiveDocument
        statement = self.text.toPlainText()
        try:
            steps = F.draft_steps(doc, statement, self.parts)
            client = self.client_factory()
        except Exception as exc:  # noqa: BLE001 — 显示给人
            self.info.setPlainText(T(f"没有起草：{exc}"))
            return
        self.go.setEnabled(False)
        self.info.setPlainText(T("正在识别零件特征、请 AI 起草、程序核对……"))

        def done(r):
            self.go.setEnabled(True)
            if isinstance(r, Exception):
                self.info.setPlainText(T(f"没有起草：{r}"))
                return
            out = F.place_draft(doc, statement, self.parts, r)
            self.analysis = out["analysis"]
            self.show(out)
            self.ok.setEnabled(True)

        _in_background(lambda: F.draft_study(statement, steps, client), done)

    def show(self, out: dict) -> None:
        lines = []
        if out.get("replay"):
            lines.append("【AI 回复来自录制回放（FAP_LLM_REPLAY），不是这次真实调用】")
        lines.append("已把约束、载荷放进模型树的“分析”节点，在三维视图里核对。")
        for q in out["questions"]:
            lines.append(f"追问：{q}")
        for x in out["rejected"]:
            lines.append(f"未采用：{x['type']}——{x['reason']}")
        for x in out["errors"]:
            lines.append(f"还不能算：{x}")
        self.info.setPlainText("\n".join(T(x) for x in lines))

    def confirm(self):
        try:
            s = F.confirm_analysis(self.analysis, self.by.text(), self.handled.isChecked())
        except Exception as exc:  # noqa: BLE001
            self.info.append(T(f"没有确认：{exc}"))
            return
        self.info.append(T(f"已确认：{s['provenance']['confirmed_by']} {s['provenance']['confirmed_at']}。下一步点“计算并核查”。"))
        self.ok.setEnabled(False)

    def accept(self):
        FreeCADGui.Control.closeDialog()
        return True

    def reject(self):
        FreeCADGui.Control.closeDialog()
        return True

    def getStandardButtons(self):
        from PySide import QtWidgets

        b = QtWidgets.QDialogButtonBox.Close           # PySide6（FreeCAD 1.1）里是枚举，int() 不认，取 .value
        return int(getattr(b, "value", b))


class FemDraftCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_draft.svg"), "MenuText": T("一句话起草（AI）"), "ToolTip": T("选中零件，用一句话说清材料、支承、载荷：AI 起草约束与载荷，程序逐项核对，你确认")}

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        try:
            F._pro(feature="AI 一句话起草")          # 问渠有限元免费版：先说明，不让人白写一句话
        except F.FlowError as exc:
            _say("一句话起草", str(exc), warn=True)
            return
        parts = [o for o in FreeCADGui.Selection.getSelection() if hasattr(o, "Shape") and o.Shape.Solids]
        if not parts:
            _say("一句话起草", "先在三维视图或模型树里选中要算的零件（实体）", warn=True)
            return
        global _LAST_PANEL
        _LAST_PANEL = DraftPanel(parts)
        FreeCADGui.Control.showDialog(_LAST_PANEL)


class FemRunCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_run.svg"), "MenuText": T(_label("计算并核查（零件库）")), "ToolTip": T("按“分析”节点计算，带网格收敛、反力平衡、奇异点核查；结果进 FreeCAD 的后处理")}

    def IsActive(self):
        return _analysis() is not None

    def Activated(self):
        an = _analysis()
        if not F.adopted(an) and not _adopt(an):
            return
        try:
            study, wd = F.prepare_run(an)
        except Exception as exc:  # noqa: BLE001
            _say("计算并核查", f"不能算：{exc}", warn=True)
            return
        FreeCAD.Console.PrintMessage(T("零件库有限元：开始计算（带可信度核查，可能要几分钟）……\n"))

        global _LAST_PROGRESS
        prog = _LAST_PROGRESS = RunProgress("计算并核查")

        def done(res):
            prog.close()
            from analysis.fea import solve

            if isinstance(res, solve.Cancelled):
                FreeCAD.Console.PrintMessage(T("零件库有限元：已停止，没有留下结果。\n"))
                return
            if isinstance(res, Exception) or res.get("status") != "ok":
                why = str(res) if isinstance(res, Exception) else "；".join(res["messages"])
                _say("计算并核查", why if why.startswith("没有算出") else f"没有算出：{why}", warn=True)
                return
            out = F.finish_run(an, res, wd)
            from analysis.common import materials

            used = [{**materials._table()[b["material"]], "long_term": bool(b.get("isochronous"))} for b in study["bodies"] if b.get("material") in materials._table()]
            mat = [n.split("；出处：")[0] for n in materials.notes(used)]     # 强度依据与塑料提示；出处在报告里（细则-F6a）
            from freecad_addon.fc import fem_results

            st0 = next((s for s in res["data"].get("steps") or [] if s.get("mesh_quality")), None)
            mesh = ("\n".join(fem_results.mesh_lines(st0)) + "\n" + T("（点“网格与坏单元”看详情）") + "\n") if st0 else ""
            _say("计算并核查", fem_results.done_text(res, mesh, out["skipped"], mat))

        _in_background(lambda: F.compute(study, wd), done)


def _adopt(an) -> bool:
    """用 FEM 工具手建的分析：先选材料库的材料再接管（FEM 自己的材料卡不用：材料库的数值有出处，报告里列明）"""
    from PySide import QtWidgets

    from analysis.common import materials
    from assist import i18n

    mats = [{"id": mid} for mid, _ in materials.choices(i18n.tr)]   # 按类别排、标保证值 / 典型值（细则-F6a）
    items = [label for _, label in materials.choices(i18n.tr)]
    pick, ok = QtWidgets.QInputDialog.getItem(
        _mw(), T("计算并核查"), T("这个分析是用 FEM 工具手建的。选零件的材料（材料库，数值有出处，报告里列明；"
                                  "FEM 自己的材料卡不用）："), items, 0, False)
    if not ok:
        return False
    try:
        F.adopt(an, mats[items.index(pick)]["id"])
    except Exception as exc:  # noqa: BLE001 — 显示给人
        _say("计算并核查", f"不能接管这个分析：{exc}", warn=True)
        return False
    return True


class FemReportCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_report.svg"), "MenuText": T(_label("出报告（零件库）")), "ToolTip": T("Word / PDF 报告：结论、算例与依据、核查、云图、审核清单、可追溯信息")}

    def IsActive(self):
        an = _analysis()
        return an is not None and "FapWorkDir" in an.PropertiesList

    def Activated(self):
        from PySide import QtWidgets

        from assist import i18n

        try:
            F._pro(feature="正式报告")
        except F.FlowError as exc:
            _say("出报告", str(exc), warn=True)
            return
        an = _analysis()
        title = T("出报告")
        langs = ["中文", "English"]
        pick, ok = QtWidgets.QInputDialog.getItem(_mw(), title, T("报告语言："), langs, 0 if i18n.lang() == "zh" else 1, False)
        if not ok:
            return
        lang = "zh" if pick == langs[0] else "en"
        number, ok = QtWidgets.QInputDialog.getText(_mw(), title, T("报告编号（质量体系分配，可空）："))
        if not ok:
            return
        revision, ok = QtWidgets.QInputDialog.getText(_mw(), title, T("版次："), text="A")
        if not ok:
            return
        reason, ok = QtWidgets.QInputDialog.getText(_mw(), title, T("出稿 / 改版原因："), text=i18n.t("首次出稿", lang))
        if not ok:
            return
        explain = QtWidgets.QMessageBox.question(_mw(), title, T("让 AI 写“解释与建议”吗？（数字由程序填，AI 不判定合格）")) \
            == QtWidgets.QMessageBox.Yes
        try:
            out = F.make_report(an, number=number or None, revision=revision or i18n.t("草稿", lang),
                                reason=reason or i18n.t("首次出稿", lang), lang=lang,
                                explain_client=F.llm_client() if explain else None)
        except Exception as exc:  # noqa: BLE001
            _say("出报告", f"没有出报告：{exc}", warn=True)
            return
        _say("出报告", f"报告：{out['docx']}" + (f"\nPDF：{out['pdf']}" if out["pdf"] else "\n（本机没有 LibreOffice，只出了 Word）"))


class FemSetupCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_setup.svg"), "MenuText": T("分析设置"),
                "ToolTip": T("不用 AI：手选零件的材料与材料模型（弹塑性）、工况与组合、分析步（静力、模态、屈曲、谐响应、瞬态）；多零件也可以")}

    def IsActive(self):
        return _analysis() is not None

    def Activated(self):
        from freecad_addon.gui import fem_setup_panel

        try:
            fem_setup_panel.show(_analysis())
        except Exception as exc:  # noqa: BLE001 — 显示给人
            _say("分析设置", f"打不开：{exc}", warn=True)


class FemDesignCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_design.svg"), "MenuText": T("设计方案"),
                "ToolTip": T("改尺寸、载荷、材料后自动重算：列几个方案逐个比较，或给目标和限制自动找最好的")}

    def IsActive(self):
        return _analysis() is not None

    def Activated(self):
        from freecad_addon.gui import fem_design_panel

        try:
            fem_design_panel.show(_analysis())
        except Exception as exc:  # noqa: BLE001 — 显示给人
            _say("设计方案", f"打不开：{exc}", warn=True)


class FemTopologyCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_topology.svg"), "MenuText": T("拓扑优化"),
                "ToolTip": T("在现在的载荷、约束下找出哪些材料没用，去掉后变回实体，再用完整的有限元复核强度")}

    def IsActive(self):
        return _analysis() is not None

    def Activated(self):
        from freecad_addon.gui import fem_topo_panel

        try:
            fem_topo_panel.show(_analysis())
        except Exception as exc:  # noqa: BLE001 — 显示给人
            _say("拓扑优化", f"打不开：{exc}", warn=True)


class FemCurvesCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_curves.svg"), "MenuText": T("结果曲线"),
                "ToolTip": T("谐响应的位移、应力幅值—频率，瞬态的位移、应力—时间，响应谱各阶加速度，应力线性化沿壁厚的分布（这些结果是曲线，不进 FEM 的后处理）")}

    def IsActive(self):
        an = _analysis()
        return an is not None and "FapWorkDir" in an.PropertiesList

    def Activated(self):
        import json

        from freecad_addon.fc import fem_curves
        from freecad_addon.gui.fea_panel import show_png

        an = _analysis()
        rp = Path(an.FapWorkDir) / "result.json"
        if not rp.is_file():
            _say("结果曲线", "还没有计算结果：先点“计算并核查”", warn=True)
            return
        items = fem_curves.charts(json.loads(rp.read_text(encoding="utf-8")))
        if not items:
            _say("结果曲线", "这次的结果没有曲线：谐响应、响应谱、瞬态（完全法，或加了测点的模态叠加）、应力线性化才有。静力、模态结果在 FEM 的后处理里看")
            return
        png = fem_curves.draw(items, Path(an.FapWorkDir) / "curves.png")
        show_png(png, T("结果曲线"), _mw())


class FemAnimCommand:
    """变形动画（细则-F19，对标表 9.1）"""

    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_anim.svg"), "MenuText": T("变形动画"),
                "ToolTip": T("把静力变形或各阶振型画成会动的图（GIF），自动放大，可以直接放进报告、发给别人")}

    def IsActive(self):
        an = _analysis()
        return an is not None and "FapWorkDir" in an.PropertiesList

    def Activated(self):
        import json

        from PySide import QtWidgets

        from freecad_addon.fc import fem_anim

        an = _analysis()
        wd = Path(an.FapWorkDir)
        rp = wd / "result.json"
        if not rp.is_file():
            _say("变形动画", "还没有计算结果：先点“计算并核查”", warn=True)
            return
        items = fem_anim.shapes(json.loads(rp.read_text(encoding="utf-8")), wd)
        if not items:
            _say("变形动画", "这次的结果没有能动起来的：静力、模态才有")
            return
        k = 0
        if len(items) > 1:
            name, ok = QtWidgets.QInputDialog.getItem(_mw(), T("变形动画"), T("画哪一个："), [x["name"] for x in items], 0, False)
            if not ok:
                return
            k = [x["name"] for x in items].index(name)
        try:
            out = fem_anim.render(items[k], wd / f"anim-{items[k]['step']}-{k + 1}.gif")
        except fem_anim.AnimError as e:
            _say("变形动画", str(e), warn=True)
            return
        show_gif(out["path"], T("变形动画"), _mw())


LAST_ANIM = None                   # 最近打开的动画窗口（测试、验收截图用）


def show_gif(path, title: str, parent=None):
    from PySide import QtGui, QtWidgets

    dlg = QtWidgets.QDialog(parent)
    dlg.setWindowTitle(title)
    lay = QtWidgets.QVBoxLayout(dlg)
    lab = QtWidgets.QLabel()
    mv = QtGui.QMovie(str(path))
    lab.setMovie(mv)
    lay.addWidget(lab)
    lay.addWidget(QtWidgets.QLabel(T("动画已存：") + str(path)))
    dlg._movie = mv
    mv.start()
    dlg.show()
    global LAST_ANIM
    LAST_ANIM = dlg
    return dlg


class MeshPanel:
    """网格与坏单元（细则-F5b 决定 3、4）：网格信息，坏单元 / 局部改直的单元逐个列出；点一行选中那个点、视图转过去"""

    def __init__(self, analysis, result: dict):
        from PySide import QtWidgets

        from freecad_addon.fc import fem_results as FR

        self.an, self.rows = analysis, []
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("网格与坏单元"))
        lay = QtWidgets.QVBoxLayout(self.form)
        steps = [s for s in result.get("data", {}).get("steps") or [] if s.get("mesh_quality")]
        doc = analysis.Document
        for st in steps:
            lab = QtWidgets.QLabel(T(f"分析步 {st['id']}") + "\n" + "\n".join(FR.mesh_lines(st)))
            lab.setWordWrap(True)
            lay.addWidget(lab)
            for i, b in enumerate(FR.bad_list(st), 1):
                self.rows.append((doc.getObject(f"{FR.MARK}_{st['id']}_{i}"), f"{i}. " + FR.bad_line(b)))
        self.list = QtWidgets.QListWidget()
        for _o, text in self.rows:
            self.list.addItem(text)
        if not self.rows:
            self.list.addItem(T("没有坏单元，也没有局部改直的单元"))
        self.list.currentRowChanged.connect(self.go)
        lay.addWidget(self.list)

    def go(self, i: int) -> bool:
        """选中第 i 个标记点并把视图转过去（适应选中）"""
        if not 0 <= i < len(self.rows) or self.rows[i][0] is None:
            return False
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(self.rows[i][0])
        try:
            FreeCADGui.SendMsgToActiveView("ViewSelection")
        except Exception as exc:  # noqa: BLE001 —— 没有三维视图（无界面测试）时只选中
            FreeCAD.Console.PrintLog(f"ViewSelection: {exc}\n")
        return True

    def accept(self):
        FreeCADGui.Control.closeDialog()
        return True

    def reject(self):
        return self.accept()

    def getStandardButtons(self):
        return _close_button()


def _close_button() -> int:
    from PySide import QtWidgets

    b = QtWidgets.QDialogButtonBox.Close              # PySide6（FreeCAD 1.1）里是枚举，int() 不认，取 .value
    return int(getattr(b, "value", b))


SURFACES = (("top", "上表面"), ("mid", "中面"), ("bottom", "下表面"))


class ShellBeamPanel:
    """壳与梁的结果（细则-F5b 决定 1、2）：壳“表面”三选一（上 / 中 / 下的最大 von Mises 与位置）；梁“沿轴线”轴力、剪力、扭矩、
    弯矩随弧长（独立 Timoshenko 复核与 CalculiX 差 > 1 % 时写“未知”，不画）"""

    def __init__(self, analysis, result: dict):
        from PySide import QtGui, QtWidgets

        from freecad_addon.fc import fem_curves as FC

        self.an, self.surface, self.surface_info, self.axis_png, self.axis_note = analysis, {}, {}, {}, {}
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(T("壳与梁结果"))
        lay = QtWidgets.QVBoxLayout(self.form)
        steps = (result.get("data") or {}).get("steps") or []
        any_ = False
        for st in steps:
            sid = st.get("id")
            if st.get("shell_layers"):
                any_ = True
                row = QtWidgets.QHBoxLayout()
                row.addWidget(QtWidgets.QLabel(T(f"分析步 {sid}：表面")))
                box = QtWidgets.QComboBox()
                box.setObjectName(f"fapSurface_{sid}")
                for k, name in SURFACES:
                    box.addItem(T(name), k)
                info = QtWidgets.QLabel("")
                info.setWordWrap(True)
                box.currentIndexChanged.connect(lambda _i, s=st, b=box, lab=info: lab.setText(self._surface_text(s, b.currentData())))
                box.setCurrentIndex(max(0, box.findData(st["shell_layers"].get("max_surface", "top"))))
                info.setText(self._surface_text(st, box.currentData()))
                row.addWidget(box)
                lay.addLayout(row)
                lay.addWidget(info)
                self.surface[sid], self.surface_info[sid] = box, info
            if st.get("beam"):
                any_ = True
                lay.addWidget(QtWidgets.QLabel(T(f"分析步 {sid}：沿轴线（截面内力取自独立 Timoshenko 梁程序）")))
                items, note = FC.axis_charts(st)
                if note or not items:
                    lab = QtWidgets.QLabel(note or T("没有梁的截面内力"))
                    lab.setWordWrap(True)
                    lay.addWidget(lab)
                    self.axis_note[sid] = note
                    continue
                png = FC.draw(items, Path(analysis.FapWorkDir) / f"axis-{sid}.png")
                self.axis_png[sid] = png
                area = QtWidgets.QScrollArea()
                lab = QtWidgets.QLabel()
                pm = QtGui.QPixmap(str(png))
                lab.setPixmap(pm.scaledToWidth(420) if pm.width() > 420 else pm)
                area.setWidget(lab)
                area.setMinimumHeight(360)
                lay.addWidget(area)
                big = QtWidgets.QPushButton(T("看大图"))
                big.clicked.connect(lambda _c=False, p=png: _show_png(p))
                lay.addWidget(big)
        if not any_:
            lay.addWidget(QtWidgets.QLabel(T("这次的结果没有壳或梁")))

    @staticmethod
    def _surface_text(st: dict, which: str) -> str:
        from freecad_addon.fc import fem_curves as FC

        r = FC.shell_surface(st, which)
        if r is None:
            return T("这一层没有读到应力")
        at = ", ".join(f"{float(x):.4g}" for x in r["at_mm"] or [])
        name = T(dict(SURFACES)[r["max_surface"]]) if r.get("max_surface") else "—"
        return T(f"最大 von Mises {r['vm_max_mpa']:.4g} MPa，在 ({at}) mm；三层里最大的在{name}")

    def accept(self):
        FreeCADGui.Control.closeDialog()
        return True

    def reject(self):
        return self.accept()

    def getStandardButtons(self):
        return _close_button()


def _show_png(png):
    from freecad_addon.gui.fea_panel import show_png

    show_png(png, T("沿轴线"), _mw())


class FemShellBeamCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_shellbeam.svg"), "MenuText": T("壳与梁结果"),
                "ToolTip": T("壳：上 / 中 / 下表面的最大应力；梁：轴力、剪力、扭矩、弯矩沿轴线的曲线")}

    def IsActive(self):
        an = _analysis()
        return an is not None and "FapWorkDir" in an.PropertiesList

    def Activated(self):
        import json

        global _LAST_SHELLBEAM_PANEL
        an = _analysis()
        rp = Path(an.FapWorkDir) / "result.json"
        if not rp.is_file():
            _say("壳与梁结果", "还没有计算结果：先点“计算并核查”", warn=True)
            return
        _LAST_SHELLBEAM_PANEL = ShellBeamPanel(an, json.loads(rp.read_text(encoding="utf-8")))
        FreeCADGui.Control.showDialog(_LAST_SHELLBEAM_PANEL)


_LAST_SHELLBEAM_PANEL = None


class FemMeshCommand:
    def GetResources(self):
        return {"Pixmap": str(ICONS / "fem_mesh.svg"), "MenuText": T("网格与坏单元"),
                "ToolTip": T("这次计算的网格：按壁厚放细、没按曲率加密的小特征、局部改直、坏单元在哪（点一行视图转过去）")}

    def IsActive(self):
        an = _analysis()
        return an is not None and "FapWorkDir" in an.PropertiesList

    def Activated(self):
        import json

        global _LAST_MESH_PANEL
        an = _analysis()
        rp = Path(an.FapWorkDir) / "result.json"
        if not rp.is_file():
            _say("网格与坏单元", "还没有计算结果：先点“计算并核查”", warn=True)
            return
        _LAST_MESH_PANEL = MeshPanel(an, json.loads(rp.read_text(encoding="utf-8")))
        FreeCADGui.Control.showDialog(_LAST_MESH_PANEL)


_LAST_MESH_PANEL = None


class FemManipulator:
    """把三个按钮插到 FEM 工作台“运行求解器”前面（工具栏与菜单）；extra 只进菜单（问渠有限元版的热分析 · 疲劳）"""

    def __init__(self, extra: tuple = ()):
        self.extra = tuple(extra)

    def modifyToolBars(self):
        return [{"insert": c, "toolItem": ANCHOR} for c in CMDS]

    def modifyMenuBar(self):
        return [{"insert": c, "menuItem": ANCHOR} for c in (*CMDS, *self.extra)]


def register(extra_menu: tuple = ()) -> None:
    FreeCADGui.addCommand("FAP_FemDraft", FemDraftCommand())
    from freecad_addon.gui.geomprep_panel import FemGeomPrepCommand

    FreeCADGui.addCommand("FAP_FemGeomPrep", FemGeomPrepCommand())          # 几何准备（细则-F12）
    FreeCADGui.addCommand("FAP_FemSetup", FemSetupCommand())
    FreeCADGui.addCommand("FAP_FemRun", FemRunCommand())
    FreeCADGui.addCommand("FAP_FemDesign", FemDesignCommand())              # 设计方案（细则-F17）
    FreeCADGui.addCommand("FAP_FemTopology", FemTopologyCommand())          # 拓扑优化（细则-F21）
    FreeCADGui.addCommand("FAP_FemReport", FemReportCommand())
    FreeCADGui.addCommand("FAP_FemCurves", FemCurvesCommand())
    FreeCADGui.addCommand("FAP_FemAnim", FemAnimCommand())
    FreeCADGui.addCommand("FAP_FemMesh", FemMeshCommand())
    FreeCADGui.addCommand("FAP_FemShellBeam", FemShellBeamCommand())
    if not hasattr(FreeCADGui, "_fap_fem_manipulator"):
        FreeCADGui._fap_fem_manipulator = FemManipulator(extra_menu)
        FreeCADGui.addWorkbenchManipulator(FreeCADGui._fap_fem_manipulator)
