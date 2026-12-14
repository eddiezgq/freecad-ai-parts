"""装配体多体动力学的流程与窗口（ADR-0097 D5c 验收）。需要 FreeCAD；窗口测试要显示环境（CI 用 xvfb）。

验收件同 D5b：平缝机挑线机构 STEP。流程：导入 → 规则草稿 → 确认建装配 → 驱动上轴 → 运动学 → 核查通过、曲线齐全；
动画第 k 帧把零件摆到结果位姿（挑线杆上 M 点的位置与结果一致到 1e-6 mm），复位回到原位；窗口里同样走一遍，并能算模态。
"""

from __future__ import annotations

import os
import time

import numpy as np
import pytest

pytestmark = pytest.mark.freecad

STEEL = "06ae5c92-de7b-46c9-984d-4dd87964bc5c"


@pytest.fixture
def step(tmp_path):
    import FreeCAD as App
    import Import

    from tests.test_fc_mbd_mates import build_parts

    src = App.newDocument("takeup_src2")
    objs = build_parts(src)
    path = tmp_path / "takeup.step"
    Import.export(objs, str(path))
    App.closeDocument(src.Name)
    return path


def _steel(objs):
    import Materials

    mat = Materials.MaterialManager().getMaterial(STEEL)
    for o in objs:
        o.ShapeMaterial = mat


def test_study_flow_and_animation(step):
    import FreeCAD as App

    from analysis.mbd.assembly import AssemblyError
    from freecad_addon.core import mbd_study as ST
    from tests.test_fc_mbd_mates import geometry

    doc = App.newDocument("study")
    try:
        objs, _, found, draft = ST.draft_from_step(str(step), doc)
        asm = ST.build(doc, objs, found, draft["accept"], draft["ground"])
        with pytest.raises(AssemblyError, match="材料"):          # STEP 不带材料：不估，报出来
            ST.make_model(asm, [], {"type": "kinematic"})
        _steel(objs)
        doc.recompute()
        lab = {o.Name: o.Label for o in objs}
        model0, _ = ST.make_model(asm, [], {"type": "kinematic"})
        drive = next(j["id"] for j in model0["joints"] if j["body_i"] == "ground"
                     and lab.get(j["body_j"]) == "上轴挑线曲柄")
        model, _ = ST.make_model(asm, [{"joint": drive, "kind": "speed", "value": 600}],
                                 {"type": "kinematic", "end_time_s": 0.1, "output_steps": 20})
        lever = next(o for o in objs if o.Label == "挑线杆")
        M = geometry()[2]
        model["requests"] = [{"id": "M", "type": "point", "body": lever.Name, "point_mm": M.tolist()}]
        data, _ = ST.run(model)
        assert all(v["status"] == "pass" for v in data["verification"] if v["key"] == "constraint_residual")
        names = ST.curves(data)
        assert any(n.startswith("驱动 drive_") for n in names) and any("反力大小" in n for n in names)
        assert ST.verdict(data)[0].startswith("约束残差")
        an = ST.Animator(model, data, doc)
        assert set(an.objs) == {b["id"] for b in model["bodies"]}
        orig = App.Placement(lever.Placement)
        for k in (0, 7, 20):
            an.apply(k)
            pos = lever.Placement.multVec(orig.inverse().multVec(App.Vector(*M)))
            assert np.allclose([pos.x, pos.y, pos.z], data["requests"]["M"]["pos_mm"][k], atol=1e-6)
        an.restore()
        assert lever.Placement.isSame(orig, 1e-12)
    finally:
        App.closeDocument(doc.Name)


@pytest.fixture(scope="module")
def gui():
    import FreeCAD  # noqa: F401
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    import importlib
    import sys

    # 同一进程里前面的测试在没有界面时导入过 Assembly 的 Python 模块（它们按导入时有没有界面决定加载哪些部分）；
    # 真实使用时界面总是先起来，这里重新加载以模拟真实情况
    for name in ("UtilsAssembly", "JointObject"):
        if name in sys.modules:
            importlib.reload(sys.modules[name])
    from PySide import QtWidgets

    return QtWidgets.QApplication.instance()


def _pump(app, cond, timeout=120):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.005)
    assert cond(), "超时"


def test_panel_imports_confirms_runs_and_animates(gui, step, tmp_path):
    import FreeCAD as App
    from PySide import QtCore

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("panel")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_step(str(step), doc) is True
        assert panel.cands.rowCount() == 4 and panel.ground.currentText() == "机壳"
        assert all(panel.cands.item(i, 0).checkState() == QtCore.Qt.Checked for i in range(4))
        assert panel.confirm() is False and "材料" in panel.status.text()      # 还没材料：说清楚为什么不能算
        _steel(panel.objs)
        doc.recompute()
        assert panel.refresh_model() is True and panel.run_btn.isEnabled()
        lab = {o.Name: o.Label for o in panel.objs}
        drive = next(j["id"] for j in panel.model["joints"] if j["body_i"] == "ground" and lab.get(j["body_j"]) == "上轴挑线曲柄")
        assert panel.set_drive(drive, "speed", 600)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.1")
        panel.steps.setText("20")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        assert "积分器" not in panel.status.text()                            # 运动学不用积分器，不给建议（ADR-0098 E3）
        panel.integ.setCurrentIndex(panel.integ.findData("HHT"))
        assert panel.settings()[1]["integrator"] == "HHT"
        panel.integ.setCurrentIndex(panel.integ.findData("auto"))
        assert "integrator" not in panel.settings()[1]
        # 0.7.3 第 2.3 行求解器设置（对标 Adams）：积分器含 Radau、BDF；误差、最大步长空着 = 缺省（不写进 analysis）
        assert {panel.integ.itemData(i) for i in range(panel.integ.count())} == {"auto", "DOP853", "Radau", "BDF", "HHT"}
        assert not {"rtol", "atol", "max_step_s"} & set(panel.settings()[1])
        panel.integ.setCurrentIndex(panel.integ.findData("Radau"))
        panel.rtol.setText("1e-9")
        panel.max_step.setText("0.001")
        an = panel.settings()[1]
        assert an["integrator"] == "Radau" and an["rtol"] == 1e-9 and an["max_step_s"] == 1e-3 and "atol" not in an
        for w, bad, why in ((panel.rtol, "abc", "相对误差要是数字"), (panel.rtol, "0.5", "不超过"), (panel.max_step, "0", "最大步长要大于 0")):
            old = w.text()
            w.setText(bad)
            with pytest.raises(ValueError, match=why):
                panel.settings()
            w.setText(old)
        for w in (panel.rtol, panel.max_step):
            w.setText("")
        # 0.7.6 第十一节②：HHT 的 α（对标 Adams HHT 的 ALPHA）——只在选 HHT 时可填、写进 analysis，范围 −1/3 ~ 0
        assert not panel.alpha.isEnabled()
        panel.integ.setCurrentIndex(panel.integ.findData("HHT"))
        assert panel.alpha.isEnabled() and "hht_alpha" not in panel.settings()[1]
        panel.alpha.setText("-0.3")
        assert panel.settings()[1]["hht_alpha"] == -0.3
        for bad, why in (("x", "要是数字"), ("0.1", "−1/3 到 0"), ("-0.4", "−1/3 到 0")):
            panel.alpha.setText(bad)
            with pytest.raises(ValueError, match=why):
                panel.settings()
        panel.alpha.setText("-0.3")
        panel.integ.setCurrentIndex(panel.integ.findData("Radau"))
        assert not panel.alpha.isEnabled() and "hht_alpha" not in panel.settings()[1]
        panel.alpha.setText("")
        panel.integ.setCurrentIndex(panel.integ.findData("auto"))
        assert "通过" in panel.verdict.text() and panel.curve.count() > 5 and panel.slider.isEnabled()
        lever = next(o for o in panel.objs if o.Label == "挑线杆")
        orig = App.Placement(lever.Placement)
        panel.slider.setValue(10)
        assert not lever.Placement.isSame(orig, 1e-9) and panel.time.text().startswith("t = 0.05")
        panel.restore()
        assert lever.Placement.isSame(orig, 1e-12)
        # D8b：柔性零件表列出全部零件、默认刚性；报告写出来（不用 AI）
        assert panel.flexparts.rowCount() == len(panel.model["bodies"]) and panel.flex_settings() == {}
        assert panel.set_flex(lever.Name, "45-QT") and panel.flex_settings() == {lever.Name: {"material": "45-QT"}}
        assert panel.set_flex(lever.Name, "45-QT", "nonlinear_beam")                 # ADR-0101 F3
        assert panel.flex_settings() == {lever.Name: {"material": "45-QT", "kind": "nonlinear_beam"}}
        assert panel.set_flex(lever.Name, None) and panel.flex_settings() == {}
        # ADR-0250 补充：阻尼比一栏——空着不写（按 0），填数传给实体柔性体；大变形梁填了、不是数、超范围都报错
        assert panel.flexparts.columnCount() == 3
        assert panel.set_flex(lever.Name, "45-QT", damping_ratio="0.02")
        assert panel.flex_settings() == {lever.Name: {"material": "45-QT", "damping_ratio": 0.02}}
        for bad in ("abc", "1.5", "-0.1"):
            panel.set_flex(lever.Name, "45-QT", damping_ratio=bad)
            with pytest.raises(ValueError, match="阻尼比"):
                panel.flex_settings()
        panel.set_flex(lever.Name, "45-QT", "nonlinear_beam", damping_ratio="0.02")
        with pytest.raises(ValueError, match="大变形梁"):
            panel.flex_settings()
        assert panel.set_flex(lever.Name, None) and panel.flex_settings() == {}
        got = panel.write_report(tmp_path / "rep", use_ai=False)
        assert got is not None and got["docx"].is_file() and (tmp_path / "rep" / "result.json").is_file()
        assert "草稿" in panel.status.text()
        # 模态：不驱动，先静平衡再线性化（单自由度：一阶）
        panel.set_drive(drive, "none", "")
        panel.kind.setCurrentIndex(panel.kind.findData("static_then_linear"))
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.modes.isVisible() or panel.modes.rowCount() >= 1, panel.status.text()
        # 动力学（不驱动，自由摆）、积分器自动：普通机构建议 DOP853，状态栏写明理由（ADR-0098 E3）
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.end.setText("0.02")
        panel.steps.setText("4")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert "积分器 DOP853：" in panel.status.text(), panel.status.text()
        assert panel.modes.rowCount() >= 1
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_panel_follows_english_ui(gui, monkeypatch):
    """ADR-0102 第 2 步：界面语言是英文时，窗口的固定文字、表头、下拉项、状态栏都是英文"""
    from assist import i18n
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    monkeypatch.setenv("FAP_LANG", "en")
    panel = MbdAssemblyPanel()
    try:
        assert panel.windowTitle() == "Assembly multibody dynamics"
        assert panel.run_btn.text() == "Compute" and panel.report_btn.text() == "Write report…"
        assert [panel.drives.horizontalHeaderItem(c).text() for c in range(3)] == ["Joints", "Drive", "Value"]
        assert panel.integ.itemText(1) == "DOP853 explicit" and panel.integ.itemData(1) == "DOP853"
        assert not i18n.has_cjk(panel.status.text())
        panel.status.setText("算完。")
        assert panel.status.text() == "Done."
    finally:
        panel.close()
        panel.deleteLater()


@pytest.fixture
def mbd_free(monkeypatch, tmp_path):
    """问渠多体动力学版（验收用的测试版）、本机还没有授权文件（ADR-0102 第 4 步）"""
    from assist import fea_edition
    from licensing import runtime
    from tests.test_mbd_edition import _edition_file

    ed = _edition_file(tmp_path / "edition.json", True)
    monkeypatch.delenv("FAP_EDITION", raising=False)
    monkeypatch.setattr(fea_edition, "EDITION_FILE", ed)
    monkeypatch.setattr(runtime, "EDITION_FILE", ed)
    monkeypatch.setenv("FAP_LICENSE_FILE", str(tmp_path / "installed" / "license.json"))
    monkeypatch.delenv("FAP_LICENSE_TEST_KEY", raising=False)
    return tmp_path


def test_free_edition_panel_refuses_pro_features(gui, step, mbd_free, monkeypatch):
    """免费版：AI 挑运动副、柔性零件、线性化、正式报告拒绝并说明；规则草稿 + 刚体运动学照算；导入授权后都能用"""
    import FreeCAD as App

    from assist import mbd_edition
    from assist.mbd_mates import FakeClient
    from freecad_addon.core import mbd_study as ST
    from freecad_addon.gui import mbd_brand
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel
    from tests.test_fea_edition import _license

    doc = App.newDocument("free")
    with pytest.raises(mbd_edition.NeedsPro, match="AI 帮着挑运动副"):
        ST.draft_from_step(str(step), doc, FakeClient({}))
    panel = MbdAssemblyPanel(client_factory=lambda: FakeClient({}))
    try:
        panel.use_ai.setChecked(True)
        assert panel.load_step(str(step), doc) is False and "专业版的功能：AI 帮着挑运动副" in panel.status.text()
        panel.use_ai.setChecked(False)
        assert panel.load_step(str(step), doc) is True                      # 规则草稿是免费的
        _steel(panel.objs)
        assert panel.confirm() is True
        lab = {o.Name: o.Label for o in panel.objs}
        drive = next(j["id"] for j in panel.model["joints"] if j["body_i"] == "ground" and lab.get(j["body_j"]) == "上轴挑线曲柄")
        panel.set_drive(drive, "speed", 600)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.1")
        panel.steps.setText("20")
        lever = next(o for o in panel.objs if o.Label == "挑线杆")
        panel.set_flex(lever.Name, "45-QT")
        assert panel.compute() is False and "柔性体" in panel.status.text()
        panel.set_flex(lever.Name, None)
        panel.kind.setCurrentIndex(panel.kind.findData("static_then_linear"))
        assert panel.compute() is False and "线性化与模态" in panel.status.text()
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None and "通过" in panel.verdict.text(), panel.status.text()
        assert panel.write_report(mbd_free / "rep", use_ai=False) is None and "正式报告" in panel.status.text()
        assert not (mbd_free / "rep").exists()
        assert "免费版" in mbd_brand.tier_text()
        lic, key = _license(mbd_free, [mbd_edition.PRO])
        monkeypatch.setenv("FAP_LICENSE_TEST_KEY", key)
        from freecad_addon.gui import fea_brand

        assert fea_brand.LicenseDialog(None, mbd_brand.Product).import_file(str(lic))
        assert mbd_edition.pro_allowed() and mbd_brand.tier_text().startswith("专业版：CI 验收")
        got = panel.write_report(mbd_free / "rep", use_ai=False)
        assert got is not None and got["docx"].is_file()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_mbd_workbench_menu(gui, mbd_free, monkeypatch):
    """问渠多体动力学版的界面：自己的工作台，菜单里有装配体多体动力学、授权、设置、关于；没有零件库工作台的命令"""
    import FreeCADGui

    from freecad_addon.gui import mbd_brand

    monkeypatch.setattr(mbd_brand, "_start_here", lambda: None)          # 不改本机 FreeCAD 的启动工作台
    mbd_brand.register()
    try:
        assert mbd_brand.WORKBENCH in FreeCADGui.listWorkbenches()
        FreeCADGui.activateWorkbench(mbd_brand.WORKBENCH)
        end = time.time() + 1.0
        _pump(gui, lambda: time.time() > end, 5)                       # 菜单标题在激活后的下一轮事件里改成当前语言
        menus = {a.text(): [x.text() for x in a.menu().actions()] for a in FreeCADGui.getMainWindow().menuBar().actions() if a.menu()}
        got = set(menus.get("问渠多体动力学") or [])
        assert {"装配体多体动力学", "授权…", "设置 AI 密钥…", "关于问渠多体动力学"} <= got, menus
        assert "问渠多体动力学" in mbd_brand.about_text() and "免费版" in mbd_brand.about_text()
    finally:
        FreeCADGui.activateWorkbench("NoneWorkbench")


def test_panel_opens_model_file(gui, mbd_free, monkeypatch):
    """ADR-0102 第 5 步：“打开模型文件…”——窗口的分析设置照文件填好；免费版拒绝线性化；专业版算出模态表、能出报告"""
    from pathlib import Path

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel
    from tests.test_fea_edition import _license

    ex = Path(__file__).resolve().parents[1] / "examples/wenquest-mbd/03-pushrod-buckling"
    panel = MbdAssemblyPanel()
    try:
        bad = mbd_free / "bad.json"
        bad.write_text('{"format": "fea-study/1"}', encoding="utf-8")
        assert panel.load_model_file(bad) is False and "mbd-model/1" in panel.status.text()
        assert panel.load_model_file(ex / "pushrod-push60.json") is True
        assert panel.kind.currentData() == "static_then_linear" and panel.run_btn.isEnabled()
        assert panel.compute() is False and "线性化与模态" in panel.status.text()          # 免费版
        from assist import mbd_edition

        lic, key = _license(mbd_free, [mbd_edition.PRO])
        monkeypatch.setenv("FAP_LICENSE_FILE", str(lic))
        monkeypatch.setenv("FAP_LICENSE_TEST_KEY", key)
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None and panel.modes.rowCount() >= 1, panel.status.text()
        assert float(panel.modes.item(0, 1).text()) == pytest.approx(25.53, rel=1e-3)
        assert panel.animator is None and not panel.slider.isEnabled()
        got = panel.write_report(mbd_free / "rep", use_ai=False)
        assert got is not None and got["docx"].is_file()
    finally:
        panel.close()


def test_panel_one_sentence_draft(gui):
    """问渠 CAD 0.7 第 5 项（《多体动力学》书第 43 章线索第 77 条）：一句话起草 → 依据、推导、追问 → 确认 → 模型放进窗口能算"""
    from assist import mbd_draft as MD
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel
    from tests.test_mbd_draft import KINDS, ST, TPL, ref

    good = {"template": TPL["F"], "params": ref("F"), "questions": []}
    panel = MbdAssemblyPanel(client_factory=lambda: MD.FakeClient(good))
    try:
        assert panel.start_draft(ST["F"]) is True
        _pump(gui, lambda: not panel.busy)
        assert panel.draft_ok.isEnabled() and "3000/50 = 60" in panel.status.text()
        assert panel.confirm_draft("") is False and "确认人" in panel.status.text()
        assert panel.confirm_draft("张工") is True
        assert panel.model_file["name"] == "铰链四杆" and panel.run_btn.isEnabled()
        assert panel.kind.currentData() == "kinematic" and panel.draft_provenance["drafted_by"] == "ai"
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        bad = {"template": TPL["F"], "params": KINDS["K13"](ref("F"), "F"), "questions": []}     # 重力方向说反了
        panel.client_factory = lambda: MD.FakeClient(bad)
        assert panel.start_draft(ST["F"]) is True
        _pump(gui, lambda: not panel.busy)
        assert not panel.draft_ok.isEnabled() and "重力方向" in panel.status.text()
    finally:
        panel.close()


def test_panel_without_ai_key_says_where_to_enter_it(gui):
    """0.7 帮助录屏（2026-12-02）：问渠 CAD 没填密钥时点“用一句话起草…”，取客户端抛 GatewayError，界面没任何反应；
    提示里说的“设置 AI 密钥…”菜单在问渠 CAD 的 AI Parts 里也没有（那里叫“首次设置”）"""
    from assist.i18n import has_cjk, t_block
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel
    from llm_gateway import GatewayError

    def no_key():
        raise GatewayError("没有可用的 AI 模型")

    panel = MbdAssemblyPanel(client_factory=no_key)
    try:
        assert panel.start_draft("曲柄滑块：曲柄长 30 mm") is False
        assert not panel.busy and "首次设置" in panel.status.text() and "设置 AI 密钥" in panel.status.text()
        assert not has_cjk(t_block(panel.status.text(), "en")), t_block(panel.status.text(), "en")
    finally:
        panel.close()


def test_panel_curve_math_and_csv_export(gui, step, tmp_path):
    """0.7.4（对标 Adams 3.10、3.11）：右键曲线微分 / 积分 / 低通 / FFT，运算结果是新曲线；导出 CSV"""
    import csv

    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("curves")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_step(str(step), doc) is True
        _steel(panel.objs)
        doc.recompute()
        assert panel.confirm() is True and panel.refresh_model() is True
        lab = {o.Name: o.Label for o in panel.objs}
        drive = next(j["id"] for j in panel.model["joints"] if j["body_i"] == "ground" and lab.get(j["body_j"]) == "上轴挑线曲柄")
        assert panel.set_drive(drive, "speed", 600)                         # 10 r/s
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.5")
        panel.steps.setText("500")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.csv_btn.isEnabled()
        cv = panel.all_curves()
        name = max((n for n in cv if "质心" in n), key=lambda n: max(cv[n][1]) - min(cv[n][1]))     # 动得最多的质心坐标
        n0 = panel.curve_more.count()
        d = panel.derive(name, "derivative")
        assert d == f"{name} → 微分（mm/s）" and max(cv[name][1]) - min(cv[name][1]) > 1 and panel.curve_more.count() == n0 + 1 and d in panel.chosen_curves()
        dd = panel.derive(d, "integral")
        assert dd.endswith("→ 积分（mm）")
        t, x = panel.data["times_s"], panel.all_curves()[name][1]
        back = [v + x[0] for v in panel.all_curves()[dd][1]]
        assert max(abs(a - b) for a, b in zip(back, x, strict=True)) < 1e-2 * (max(x) - min(x))
        assert panel.show_fft(name) == pytest.approx(10.0, abs=2.1)       # 曲柄 10 r/s：主频 10 Hz（分辨率 2 Hz）
        assert panel.derive(name, "lowpass", 5000.0) is None and "截止频率要低于" in panel.status.text()
        assert panel.derive(name, "lowpass", 30.0).endswith("低通 30 Hz")
        panel.curve.setCurrentIndex(panel.curve.findData(name))          # 导出的是正在画的：下拉框选的 + 勾选的
        assert panel.export_csv(tmp_path / "c.csv")
        rows = list(csv.reader((tmp_path / "c.csv").read_text(encoding="utf-8-sig").splitlines()))
        assert rows[0][0] == "t (s)" and name in rows[0] and d in rows[0] and len(rows) == len(t) + 1
        assert panel.drop_derived(d) and d not in panel.all_curves() and panel.curve_more.count() == n0 + 2
        assert panel.export_csv(tmp_path / "all.csv", names=list(panel.all_curves())) and \
            len(next(csv.reader((tmp_path / "all.csv").read_text(encoding="utf-8-sig").splitlines()))) == len(panel.all_curves()) + 1
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_panel_keeps_runs_compares_and_saves_them(gui, step, tmp_path):
    """0.7.4（对标 Adams 3.9）：每次计算存一份结果，勾选叠画；存进文档，重开还在、不算就能看曲线"""
    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("runs")
    panel = MbdAssemblyPanel()
    path = tmp_path / "runs.FCStd"
    try:
        assert panel.load_step(str(step), doc) is True
        _steel(panel.objs)
        doc.recompute()
        assert panel.confirm() is True and panel.refresh_model() is True
        lab = {o.Name: o.Label for o in panel.objs}
        drive = next(j["id"] for j in panel.model["joints"] if j["body_i"] == "ground" and lab.get(j["body_j"]) == "上轴挑线曲柄")
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.1")
        panel.steps.setText("50")
        for rpm in (600, 900):
            assert panel.set_drive(drive, "speed", rpm)
            assert panel.compute() is True
            _pump(gui, lambda: not panel.busy)
            assert panel.data is not None, panel.status.text()
        assert [r["n"] for r in panel.runs] == [1, 2] and panel.runs_list.count() == 2
        assert any("speed 600 → speed 900" in c for c in panel.runs[1]["changes"])
        assert panel.runs_list.item(0).text().startswith("第 2 次")              # 最新的在上
        name = max((n for n in panel.all_curves() if "质心" in n), key=lambda n: max(panel.all_curves()[n][1]) - min(panel.all_curves()[n][1]))
        panel.curve.setCurrentIndex(panel.curve.findData(name))
        panel.compare_runs([1])
        lines = [ln for ax in panel.figure.axes for ln in ax.get_lines() if ln.get_linestyle() == "--"]
        assert len(lines) == 1 and lines[0].get_label() == f"第 1 次 · {name}"
        assert list(lines[0].get_ydata()) == panel.runs[0]["curves"][name][1]
        assert panel.rename_run(1, "600 转") and panel.runs[0]["name"] == "600 转"
        doc.saveAs(str(path))
        App.closeDocument(doc.Name)
        panel.close()
        doc = App.openDocument(str(path))
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert [r["name"] for r in panel.runs] == ["600 转", "第 2 次"] and panel.data is None
        assert name in panel.all_curves() and panel.csv_btn.isEnabled()        # 不重算就能看、能导出上次的曲线
        assert panel.drop_run(1) and [r["n"] for r in panel.runs] == [2] and panel.runs_list.count() == 1
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_markers_follow_parts_and_carry_measures(gui, step, tmp_path):
    """0.7.4（对标 Adams 1.3 Marker）：零件上的标记点跟着零件动；测量挂在标记点上，标记点挪了测量跟着挪；存盘重开还在"""
    import math

    import FreeCAD as App

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_markers as MM
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("markers")
    panel = MbdAssemblyPanel()
    path = tmp_path / "markers.FCStd"
    try:
        assert panel.load_step(str(step), doc) is True
        _steel(panel.objs)
        doc.recompute()
        assert panel.confirm() is True and panel.refresh_model() is True
        lab = {o.Name: o.Label for o in panel.objs}
        lever = next(o for o in panel.objs if o.Label == "挑线杆")
        drive = next(j["id"] for j in panel.model["joints"] if j["body_i"] == "ground" and lab.get(j["body_j"]) == "上轴挑线曲柄")
        c = lever.Shape.BoundBox.Center
        m = panel.add_marker_at("M1", lever.Name, [c.x, c.y, c.z], [1, 0, 0])
        assert MM.is_marker(m) and m.Label == "标记点 M1" and MM.origin(m).isEqual(c, 1e-9)
        assert MM.global_placement(m).Rotation.multVec(App.Vector(0, 0, 1)).isEqual(App.Vector(1, 0, 0), 1e-12)
        assert any(panel.elems.item(i, 0).text() == "M1" for i in range(panel.elems.rowCount()))
        with pytest.raises(ValueError, match="已经有叫 M1"):
            panel.add_marker_at("M1", lever.Name, [0, 0, 0])
        body = next(b["id"] for b in panel.model["bodies"] if b.get("source", "").startswith(f"FreeCAD {lever.Name}"))
        g = [c.x, c.y, c.z + 100]
        assert panel.add_element({"id": "dm", "type": "point_distance", "body_i": body, "point_i_mm": [c.x, c.y, c.z],
                                  "body_j": "ground", "point_j_mm": g, "marker_i": m.Name})
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "dm")
        assert el.MarkerI is m
        assert panel.set_drive(drive, "speed", 600)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.1")
        panel.steps.setText("20")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        dist = panel.data["measures"]["dm"]["values"]
        for k in (0, 7, 20):
            panel.slider.setValue(k)
            gui.processEvents()
            o = MM.origin(m)
            assert m.Placement.Base.isEqual(o, 1e-9)                       # 标记点跟着零件摆
            assert math.dist([o.x, o.y, o.z], g) == pytest.approx(dist[k], abs=1e-6)
        assert max(dist) - min(dist) > 1.0                                  # 挑线杆真的动了
        panel.restore()
        assert MM.origin(m).isEqual(c, 1e-9)
        m.Local = App.Placement(m.Local.Base + App.Vector(5, 0, 0), m.Local.Rotation)     # 挪标记点：测量的点跟着挪
        doc.recompute()
        assert MD.points(el)[0].isEqual(MM.origin(m), 1e-9) and not MD.points(el)[0].isEqual(c, 1e-6)
        doc.saveAs(str(path))
        App.closeDocument(doc.Name)
        doc = App.openDocument(str(path))
        st = next(o for o in doc.Objects if MD.is_study(o))
        m2 = MM.by_id(st, "M1")
        el2 = next(o for o in MD.elements(st) if o.ElementId == "dm")
        assert m2 is not None and el2.MarkerI is m2 and m2.Part.Label == "挑线杆"
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_traces_and_strobe(gui, step, tmp_path):
    """0.7.4（对标 Adams 3.4 轨迹线、3.5 频闪图）：轨迹线的每一帧就是那一点当时的位置；频闪画指定帧数，关掉就删"""
    import FreeCAD as App

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_markers as MM
    from freecad_addon.gui import mbd_viz
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    assert mbd_viz.strobe_frames(101, count=5) == [0, 25, 50, 75, 100]
    assert mbd_viz.strobe_frames(3, count=8) == [0, 1, 2]
    assert mbd_viz.strobe_frames(5, every_s=0.2, times=[0, 0.1, 0.2, 0.3, 0.4]) == [0, 2, 4]
    doc = App.newDocument("traces")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_step(str(step), doc) is True
        _steel(panel.objs)
        doc.recompute()
        assert panel.confirm() is True and panel.refresh_model() is True
        lab = {o.Name: o.Label for o in panel.objs}
        lever = next(o for o in panel.objs if o.Label == "挑线杆")
        drive = next(j["id"] for j in panel.model["joints"] if j["body_i"] == "ground" and lab.get(j["body_j"]) == "上轴挑线曲柄")
        v = lever.Shape.Vertexes[0].Point
        m = panel.add_marker_at("tip", lever.Name, [v.x, v.y, v.z + 3])
        t1 = panel.add_trace(lever.Name, [v.x, v.y, v.z])
        t2 = panel.add_trace(marker=m.Name)
        assert (t1, t2) == ("trace1", "trace2") and len(MD.traces(panel.study)) == 2
        assert panel.set_drive(drive, "speed", 600)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.1")
        panel.steps.setText("40")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None and panel.trace_show is not None, panel.status.text()
        (_a, p1, dot1), (_b, p2, _d2) = panel.trace_show.items
        assert len(p1) == 41 and max(p1[:, 2]) - min(p1[:, 2]) > 1.0
        for k in (0, 13, 40):
            panel.slider.setValue(k)
            gui.processEvents()
            pv = lever.Placement.multVec(panel.animator.orig[next(b for b, o in panel.animator.objs.items() if o is lever)]
                                         .inverse().multVec(v))
            assert list(pv) == pytest.approx(list(p1[k]), abs=1e-6)               # 轨迹线这一帧就是那个顶点当时的位置
            assert list(MM.origin(m)) == pytest.approx(list(p2[k]), abs=1e-6)     # 标记点的轨迹
            assert list(dot1.point.getValues()[0].getValue()) == pytest.approx(list(p1[k]), abs=1e-4)
        n_moving = len(panel.animator.objs)
        assert panel.show_strobe(True) == 8
        grp = next(o for o in doc.Objects if o.Name.startswith("WqMbdStrobe"))
        assert len(grp.Group) == 8 * n_moving
        trans = [c.ViewObject.Transparency for c in grp.Group[::n_moving]]
        assert trans == sorted(trans, reverse=True) and trans[0] == 85 and trans[-1] == 30   # 越早越淡
        assert panel.show_strobe(False) == 0 and not any(o.Name.startswith(("WqMbdStrobe", "Strobe")) for o in doc.Objects)
        panel.clear_traces()
        assert panel.trace_show is None and MD.traces(panel.study) == []
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_part_properties_view_edit_and_reset(gui, step):
    """0.7.4（对标 Adams 1.2）：按材料算的值和 FreeCAD 的体积、质心、惯性矩阵一致；改质量后支座反力的变化 = Δm·g；恢复"""
    import FreeCAD as App
    import numpy as np

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("props")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_step(str(step), doc) is True
        _steel(panel.objs)
        doc.recompute()
        assert panel.confirm() is True and panel.refresh_model() is True
        lever = next(o for o in panel.objs if o.Label == "挑线杆")
        cur = panel.part_properties(lever.Name)
        import re

        rho = float(re.search(r"（([0-9.]+) kg/m³）", cur["source"]).group(1))      # 材料库里钢的密度
        assert 7000 < rho < 8100
        shp = lever.Shape
        assert cur["kind"] == "material" and cur["source"].startswith("按材料算")
        assert cur["mass_kg"] == pytest.approx(rho * shp.Volume * 1e-9, rel=1e-6)
        assert cur["cm_mm"] == pytest.approx(list(shp.CenterOfMass), abs=1e-6)
        I_fc = np.array(shp.MatrixOfInertia.A).reshape(4, 4)[:3, :3] * rho * 1e-15
        assert np.allclose(cur["inertia_kg_m2"], I_fc, rtol=1e-6, atol=1e-15)
        lab = {o.Name: o.Label for o in panel.objs}
        drive = next(j["id"] for j in panel.model["joints"] if j["body_i"] == "ground" and lab.get(j["body_j"]) == "上轴挑线曲柄")
        assert panel.set_drive(drive, "speed", 0)                     # 锁住：反力只有重力
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.01")
        panel.steps.setText("2")

        def ground_fz():
            assert panel.compute() is True
            _pump(gui, lambda: not panel.busy)
            assert panel.data is not None, panel.status.text()
            js = [j for j in panel.model["joints"] if "ground" in (j["body_i"], j["body_j"])]
            return sum(panel.data["joints"][j["id"]]["force_n"][0][2] for j in js)

        f0 = ground_fz()
        m0 = cur["mass_kg"]
        panel.set_part_properties(lever.Name, 3 * m0, cur["cm_mm"], (3 * np.asarray(cur["inertia_kg_m2"])).tolist())
        new = panel.part_properties(lever.Name)
        assert new["kind"] == "user" and new["mass_kg"] == pytest.approx(3 * m0) and new["cm_mm"] == pytest.approx(cur["cm_mm"], abs=1e-9)
        body = next(b for b in panel.model["bodies"] if b.get("source", "").startswith(f"FreeCAD {lever.Name}"))
        assert body["mass_kg"] == pytest.approx(3 * m0) and "用户填写" in body["source"]
        f1 = ground_fz()
        g = 9.80665
        assert abs(abs(f1 - f0) - 2 * m0 * g) < 1e-6 * max(1.0, abs(f0))     # 多出来的重量 2·m0·g 全由机架承受
        with pytest.raises(ValueError, match="三角不等式"):
            panel.set_part_properties(lever.Name, m0, cur["cm_mm"], np.diag([1e-6, 1e-6, 3e-6]).tolist())
        assert panel.reset_part_properties(lever.Name) == "material"
        back = panel.part_properties(lever.Name)
        assert back["kind"] == "material" and back["mass_kg"] == pytest.approx(m0) and not hasattr(lever, "FapMassKg")
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_export_animation_video_and_png(gui, step, tmp_path):
    """0.7.4（对标 Adams 3.11）：当前视角逐帧截图 → MP4（帧数 = 时长 / 速度 × 帧率 + 1）；或只出 PNG 图片序列"""
    import shutil
    import subprocess

    import FreeCAD as App

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("video")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_step(str(step), doc) is True
        _steel(panel.objs)
        doc.recompute()
        assert panel.confirm() is True and panel.refresh_model() is True
        lab = {o.Name: o.Label for o in panel.objs}
        drive = next(j["id"] for j in panel.model["joints"] if j["body_i"] == "ground" and lab.get(j["body_j"]) == "上轴挑线曲柄")
        assert panel.set_drive(drive, "speed", 600)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("0.1")
        panel.steps.setText("100")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.video_btn.isEnabled()
        got = panel.export_video(tmp_path / "png.mp4", fps=10, speed=0.1, size=(320, 240), png_only=True)
        pngs = sorted((tmp_path / "png").glob("f_*.png"))
        assert got["encoder"] is None and len(pngs) == got["frames"] == 11
        assert pngs[0].read_bytes() != pngs[5].read_bytes()                     # 机构真的在动
        if shutil.which("ffmpeg") and shutil.which("ffprobe"):
            out = tmp_path / "a.mp4"
            got = panel.export_video(out, fps=30, speed=0.1, size=(321, 241))
            assert got["encoder"] in ("libx264", "mpeg4") and out.is_file()
            r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                                "-show_entries", "stream=nb_read_frames,width,height", "-of", "csv=p=0", str(out)],
                               capture_output=True, text=True, check=True).stdout.strip()
            assert r.split(",") == ["322", "242", "31"]
            assert not list(tmp_path.glob("wq_video_*"))
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_property_group_and_tooltips_follow_english_ui(monkeypatch):
    """0.7.4：英文界面新建的分析设置、力元、标记点，属性栏分组名和说明是英文（原来是中文“问渠动力学”）"""
    import FreeCAD as App

    from assist.i18n import has_cjk
    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_markers as MM

    monkeypatch.setenv("FAP_LANG", "en")
    doc = App.newDocument("en_groups")
    try:
        st = doc.addObject("App::DocumentObjectGroupPython", "S")
        MD.StudyProxy(st)
        el = doc.addObject("Part::FeaturePython", "E")
        MD.ElementProxy(el)
        mk = doc.addObject("Part::FeaturePython", "M")
        MM.MarkerProxy(mk)
        for o, props in ((st, ("EndTime", "Integrator", "Runs", "Traces")), (el, ("Stiffness", "MarkerI")), (mk, ("Part", "Local"))):
            for p in props:
                assert o.getGroupOfProperty(p) == "WenQuest Dynamics", (o.Name, p)
                assert not has_cjk(o.getDocumentationOfProperty(p)), (o.Name, p, o.getDocumentationOfProperty(p))
    finally:
        App.closeDocument(doc.Name)


def _fixed_texts(root):
    """窗口里的固定文字：标题、分组、按钮、标签、输入框灰色提示、提示、表头、下拉项"""
    from PySide import QtWidgets

    out = [root.windowTitle()]
    for w in root.findChildren(QtWidgets.QWidget):
        if isinstance(w, QtWidgets.QGroupBox):
            out.append(w.title())
        elif isinstance(w, (QtWidgets.QPushButton, QtWidgets.QCheckBox, QtWidgets.QLabel)):
            out.append(w.text())
        elif isinstance(w, QtWidgets.QLineEdit):
            out.append(w.placeholderText())
        elif isinstance(w, QtWidgets.QTableWidget):
            out += [w.horizontalHeaderItem(c).text() for c in range(w.columnCount()) if w.horizontalHeaderItem(c)]
        elif isinstance(w, QtWidgets.QComboBox):
            out += [w.itemText(k) for k in range(w.count())]
        out.append(w.toolTip())
    return [t for t in out if t]


def test_english_ui_has_no_chinese_fixed_text(gui, monkeypatch):
    """0.7.5 第 1 条：英文界面下面板和标记点对话框的固定文字（含输入框灰色提示）没有中文"""
    from assist.i18n import has_cjk
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    monkeypatch.setenv("FAP_LANG", "en")
    panel = MbdAssemblyPanel()
    try:
        assert panel.rtol.placeholderText() == "Default (1e-8; HHT 1e-6)"
        assert panel.max_step.placeholderText() == "No limit"
        bad = [t for t in _fixed_texts(panel) if has_cjk(t)]
        assert not bad, bad
        dlg = ME.MarkerDialog(panel, "M1", [("Punch", "Punch")])
        bad = [t for t in _fixed_texts(dlg) if has_cjk(t)]
        assert not bad, bad
        for k in range(8):                                                  # 0.7.6 加运动副对话框，每种类型的说明都查（方向一致 ADR-0195、恒速副 ADR-0198）
            jd = ME.JointDialog(panel, "J1", [("Punch", "Punch")])
            jd.kind.setCurrentIndex(k)
            bad = [t for t in _fixed_texts(jd) if has_cjk(t)]
            assert not bad, (k, bad)
            jd.show()
            assert jd.width() <= 600, jd.width()
            jd.close()
        for kind in ("force", "torque"):                                      # 0.7.6 第 3 步：力 / 力矩对话框
            fd = ME.ForceDialog(panel, "F1", {"name": "Punch", "body": "b", "point_mm": [0, 0, 0]}, kind=kind,
                                parts=[("Crank", "Crank")])                       # ADR-0204：方向跟着别的零件转
            bad = [t for t in _fixed_texts(fd) if has_cjk(t)]
            assert not bad, (kind, bad)
        bd = ME.BushingDialog(panel, "bushing1", {"name": "Punch", "body": "b", "point_mm": [0, 0, 0]}, [("c", "Crank")])
        bad = [t for t in _fixed_texts(bd) if has_cjk(t)]                    # 0.7.6 第 5 步：衬套
        assert not bad, bad
        bd.show()
        assert bd.width() <= 600, bd.width()
        bd.close()
        td = ME.TorsionDialog(panel, "torsion1", [{"id": "Pin", "body_i": "ground", "body_j": "Link", "axis": [0, 1, 0],
                                                   "point_mm": [0, 0, 0]}])                   # 0.7.6 第 4 步：扭簧
        bad = [t for t in _fixed_texts(td) if has_cjk(t)]
        assert not bad, bad
        for jt in ("revolute", "translational"):                              # 0.7.6 第 2 步：运动副摩擦对话框
            fd = ME.FrictionDialog(panel, "J1", jt)
            bad = [t for t in _fixed_texts(fd) if has_cjk(t)]
            assert not bad, (jt, bad)
            fd.show()
            assert fd.width() <= 600, fd.width()
            fd.close()
        dlg.show()
        assert dlg.width() <= 600, dlg.width()
        dlg.close()
    finally:
        panel.close()
        panel.deleteLater()


def test_wheel_over_plot_scrolls_panel(gui):
    """0.7.5 第 5 条：鼠标停在曲线图上滚轮也能滚动面板（图不吃滚轮事件）"""
    from PySide import QtCore, QtGui

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    panel = MbdAssemblyPanel()
    try:
        canvas = panel.plot
        if canvas is None:
            pytest.skip("没有 matplotlib")
        ev = QtGui.QWheelEvent(QtCore.QPointF(5, 5), QtCore.QPointF(5, 5), QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
                               QtCore.Qt.NoButton, QtCore.Qt.NoModifier, QtCore.Qt.NoScrollPhase, False)
        ev.accept()
        canvas.wheelEvent(ev)
        assert not ev.isAccepted()
    finally:
        panel.close()
        panel.deleteLater()


def test_panel_fits_narrow_dock_in_english(gui, monkeypatch):
    """0.7.5 第 3 条：英文界面、停靠栏 400 像素宽时所有按钮完整可见（按钮排自动折行，不截掉、不要横向滚动）"""
    from PySide import QtWidgets

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    monkeypatch.setenv("FAP_LANG", "en")
    panel = MbdAssemblyPanel()
    try:
        panel.resize(400, 900)
        panel.show()
        QtWidgets.QApplication.processEvents()
        scroll = panel.widget()
        inner = scroll.widget()
        assert inner.width() <= scroll.viewport().width() + 1, (inner.width(), scroll.viewport().width())
        for b in inner.findChildren(QtWidgets.QPushButton):
            if b.isVisibleTo(inner):
                right = b.mapTo(inner, b.rect().topRight()).x()
                assert right <= scroll.viewport().width(), (b.text(), right, scroll.viewport().width())
                assert b.width() >= b.sizeHint().width() - 1, (b.text(), b.width(), b.sizeHint().width())
    finally:
        panel.close()
        panel.deleteLater()

def test_marker_axes_drawn_on_top_and_hide_with_marker(gui):
    """0.7.5 第 4 条：标记点三色轴画在零件上面（SoAnnotation，不被实体挡住），长度是模型大小的 10%，隐藏时一起藏"""
    import FreeCAD as App
    from pivy import coin

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_markers as MM

    doc = App.newDocument("marker_top")
    try:
        asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
        box = doc.addObject("Part::Box", "Box")
        box.Length = box.Width = box.Height = 100
        asm.addObject(box)
        doc.recompute()
        s = MD.get_study(asm)
        m = MM.add_marker(s, "M1", box, (50, 50, 50), z=(0, 0, 1))       # 原点在方块正中：三根轴全在实体里面
        gui.processEvents()
        vp = m.ViewObject.Proxy
        sa = coin.SoSearchAction()
        sa.setType(coin.SoAnnotation.getClassTypeId())
        sa.setInterest(coin.SoSearchAction.ALL)
        sa.apply(m.ViewObject.RootNode)
        assert sa.getPaths().getLength() == 1
        L = MM.axis_length(m)
        assert L == pytest.approx(0.10 * MD._model_size(m))
        pts = [tuple(vp.on_top_coords.point[i].getValue()) for i in range(6)]
        assert pts[1] == pytest.approx((L, 0, 0)) and pts[5] == pytest.approx((0, 0, L))
        assert vp.on_top.whichChild.getValue() == 0
        m.ViewObject.Visibility = False
        assert vp.on_top.whichChild.getValue() == -1
        m.ViewObject.Visibility = True
        assert vp.on_top.whichChild.getValue() == 0
    finally:
        App.closeDocument(doc.Name)


def _cardan_doc(name, beta_deg=30.0):
    """万向节传动轴（0.7.6 标准题）：机架 + 两根轴（Ø20，长 90 mm），输入轴沿 x，输出轴和它夹 β；各用 FreeCAD 转动副挂在机架上。
    十字轴中心在原点。返回 (doc, assembly, 输入轴, 输出轴, 输出轴方向)"""
    import math

    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_mates as MMt

    b = math.radians(beta_deg)
    ax2 = App.Vector(math.cos(b), math.sin(b), 0)
    doc = App.newDocument(name)
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(40, 40, 10, App.Vector(-20, -20, -80))
    s1 = doc.addObject("Part::Feature", "ShaftIn")
    s1.Shape = Part.makeCylinder(10, 90, App.Vector(-100, 0, 0), App.Vector(1, 0, 0))
    s2 = doc.addObject("Part::Feature", "ShaftOut")
    s2.Shape = Part.makeCylinder(10, 90, ax2 * 10, ax2)
    _steel([frame, s1, s2])
    doc.recompute()
    asm = MMt.build_assembly(doc, [frame, s1, s2], "Frame", [
        {"part1": "Frame", "part2": "ShaftIn", "type": "revolute", "name": "BearingIn", "axis": [1, 0, 0], "point_mm": [-55, 0, 0]},
        {"part1": "Frame", "part2": "ShaftOut", "type": "revolute", "name": "BearingOut", "axis": list(ax2),
         "point_mm": list(ax2 * 55)}])
    return doc, asm, s1, s2, ax2


def test_ui_universal_joint_cardan_speed_ratio(gui, tmp_path):
    """0.7.6 第 1 步（对标 Adams 1.4 万向副）：界面里加万向副，输入轴匀速，输出轴角速度在 ω·cosβ 和 ω/cosβ 之间波动；
    三维符号跟着零件转；存盘重开还在、双击能改"""
    import math

    import FreeCAD as App
    import numpy as np

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    beta = 30.0
    doc, _asm, _s1, _s2, ax2 = _cardan_doc("cardan", beta)
    panel = MbdAssemblyPanel()
    path = tmp_path / "cardan.FCStd"
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.add_element({"id": "U1", "type": "joint", "joint_type": "universal", "part_i": "ShaftIn",
                                  "part_j": "ShaftOut", "point_mm": [0, 0, 0], "axis_i": [0, 1, 0], "axis_j": [0, 0, 1]})
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "U1")
        assert el.ElementType == "joint" and el.JointType == "universal" and el.Label == "万向副 U1"
        assert not el.Shape.isNull() and len(el.Shape.Edges) >= 4                     # 三维符号
        row = next(i for i in range(panel.elems.rowCount()) if panel.elems.item(i, 0).text() == "U1")
        assert panel.elems.item(row, 1).text() == "万向副"
        bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
        drive = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and "ShaftIn" in bodies.get(j["body_j"], ""))
        assert panel.set_drive(drive, "speed", 60)                                    # 60 rpm = 360°/s
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("1")
        panel.steps.setText("360")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        out = next(b for b in panel.model["bodies"] if "ShaftOut" in b.get("source", ""))["id"]
        w2 = np.array(panel.data["bodies"][out]["w_deg_s"]) @ np.array([ax2.x, ax2.y, ax2.z])
        ratio = np.abs(w2) / 360.0
        b = math.radians(beta)
        assert ratio.max() == pytest.approx(1 / math.cos(b), rel=1e-4)
        assert ratio.min() == pytest.approx(math.cos(b), rel=1e-4)
        assert panel.elem_show is not None and panel.elem_show.joints                # 动画时符号由 ElementShow 跟着零件画
        panel.slider.setValue(90)
        gui.processEvents()
        panel.restore()
        doc.saveAs(str(path))
        App.closeDocument(doc.Name)
        doc = App.openDocument(str(path))
        st = next(o for o in doc.Objects if MD.is_study(o))
        el2 = next(o for o in MD.elements(st) if o.ElementId == "U1")
        c, ai, aj = MD.joint_axes(el2)
        assert el2.JointType == "universal" and c.isEqual(App.Vector(0, 0, 0), 1e-9)
        assert ai.isEqual(App.Vector(0, 1, 0), 1e-9) and aj.isEqual(App.Vector(0, 0, 1), 1e-9)
    finally:
        panel.close()
        App.closeDocument(doc.Name)


@pytest.mark.parametrize(("jtype", "extra", "dofs"), [
    ("planar", {"axis": [0, 0, 1]}, 3), ("point_on_plane", {"axis": [0, 0, 1]}, 5), ("point_on_line", {"axis": [1, 0, 0]}, 4),
    ("parallel_axes", {"axis": [1, 0, 0]}, 4), ("perpendicular_axes", {"axis_i": [1, 0, 0], "axis_j": [0, 1, 0]}, 5),
    ("orientation", {}, 3), ("constant_velocity", {"axis_i": [1, 0, 0], "axis_j": [0.866, 0.5, 0]}, 2)])
def test_ui_primitive_joints_export_and_free_dofs(gui, jtype, extra, dofs):
    """0.7.6 第 1 步（对标 Adams 1.5 基本副、1.4 平面副）：界面加的运动副进求解模型，自由度对（零件只受这一个约束）"""
    import FreeCAD as App
    import Part

    from freecad_addon.core import mbd_study as ST
    from freecad_addon.fc import mbd_mates as MMt
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("prim_" + jtype)
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(100, 100, 10, App.Vector(-50, -50, -10))
    blk = doc.addObject("Part::Feature", "Block")
    blk.Shape = Part.makeBox(20, 20, 20, App.Vector(-10, -10, 0))
    _steel([frame, blk])
    doc.recompute()
    MMt.build_assembly(doc, [frame, blk], "Frame", [])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.add_element({"id": "P1", "type": "joint", "joint_type": jtype, "part_i": "Frame", "part_j": "Block",
                                  "point_mm": [0, 0, 0], **extra})
        panel._sync_elements()
        model, _ = ST.make_model(panel.assembly, [], {"type": "dynamic", "end_time_s": 0.1}, elements=panel.elements)
        j = next(x for x in model["joints"] if x["id"] == "P1")
        assert j["type"] == jtype and j["point_mm"] == pytest.approx([0, 0, 0])
        from analysis.mbd.dae.run import run_model

        model["gravity_mm_s2"] = [0, 0, 0]
        model["analysis"] = {"type": "dynamic", "end_time_s": 0.01, "output_steps": 2}
        d, _ = run_model(model)
        v = next(x for x in d["verification"] if x["key"] == "dof")
        assert v["value"] == dofs and v["redundant"] == 0
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_friction_dialog_builds_schema_fields(gui):
    """0.7.6 第 2 步：摩擦对话框生成模型文件 joints[].friction 的字段；填错给原因；“不计摩擦”清掉"""
    from freecad_addon.gui import mbd_elements as ME

    d = ME.FrictionDialog(None, "B", "revolute")
    assert d.ms.text() == "0.5" and d.md.text() == "0.3" and d.vs.text() == "0.1" and d.vt.text() == "0.15"   # Adams 缺省
    d._ok()
    assert d.result_element is None and "销半径" in d.err.text()
    d.R.setText("12")
    d.L.setText("30")
    d.pre.setText("50")
    d.law.setCurrentIndex(d.law.findData("stick_slip"))
    d._ok()
    assert d.result_element == {"mu_static": 0.5, "mu_dynamic": 0.3, "stiction_speed": 0.1, "transition_speed": 0.15,
                                "pin_radius_mm": 12.0, "pin_length_mm": 30.0, "preload_n": 50.0, "law": "stick_slip"}
    t = ME.FrictionDialog(None, "P", "translational", {"mu_static": 0.2, "mu_dynamic": 0.1, "stiction_speed": 1,
                                                       "transition_speed": 2, "guide_length_mm": 40})
    assert t.R is None
    t.md.setText("0.3")
    t._ok()
    assert t.result_element is None and "动摩擦系数不能大于" in t.err.text()
    t.md.setText("0.1")
    t._ok()
    assert t.result_element == {"mu_static": 0.2, "mu_dynamic": 0.1, "stiction_speed": 1.0, "transition_speed": 2.0,
                                "guide_length_mm": 40.0}
    t._remove()
    assert t.removed and t.result_element is None
    assert ME.friction_text({"mu_static": 0.5, "mu_dynamic": 0.3, "pin_radius_mm": 12}) == "μ 0.5 / 0.3, R 12 mm"


def test_ui_joint_friction_torque_curve_and_arc(gui, tmp_path):
    """0.7.6 第 2 步（对标 Adams 1.7 运动副摩擦）：水平轴上的钢盘匀速转，界面里给轴承加摩擦——
    摩擦力矩曲线 = μd·R·mg（手算），驱动力矩与它等值反向；动画里画橙色弧形箭头；存盘重开摩擦设置还在"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_mates as MMt
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("jfric")
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(40, 100, 10, App.Vector(-60, -50, -70))
    disk = doc.addObject("Part::Feature", "Disk")
    disk.Shape = Part.makeCylinder(40, 20, App.Vector(-10, 0, 0), App.Vector(1, 0, 0))    # 质心在轴上
    _steel([frame, disk])
    doc.recompute()
    MMt.build_assembly(doc, [frame, disk], "Frame", [
        {"part1": "Frame", "part2": "Disk", "type": "revolute", "name": "Bearing", "axis": [1, 0, 0], "point_mm": [0, 0, 0]}])
    panel = MbdAssemblyPanel()
    path = tmp_path / "jfric.FCStd"
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        fr = {"mu_static": 0.25, "mu_dynamic": 0.2, "stiction_speed": 0.1, "transition_speed": 0.15, "pin_radius_mm": 10.0}
        assert panel.set_friction(jid, fr)
        row = next(i for i in range(panel.drives.rowCount()) if panel.drives.item(i, 0).text() == jid)
        assert panel.drives.item(row, 3).text() == "μ 0.25 / 0.2, R 10 mm"
        assert panel.set_drive(jid, "speed", 60)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("1")
        panel.steps.setText("90")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        m = next(b["mass_kg"] for b in panel.model["bodies"])
        hand = 0.2 * 0.010 * m * 9.80665                                          # μd·R·mg
        name = f"运动副 {jid} 摩擦力矩（N·m）"
        unit, vals = panel.all_curves()[name]
        assert unit == "N·m"
        assert max(abs(v) for v in vals) == pytest.approx(hand, rel=1e-6)
        assert min(abs(v) for v in vals) == pytest.approx(hand, rel=1e-6)
        eff = next(iter(panel.data["motions"].values()))["effort"]
        assert [-e for e in eff] == pytest.approx(vals, rel=1e-6)
        sh = panel.elem_show
        assert sh is not None and len(sh.frics) == 1                              # 弧形箭头
        panel.slider.setValue(45)
        gui.processEvents()
        pts = sh.frics[0][3].point.getValues()
        c = App.Vector(0, 0, 0)
        rad = [App.Vector(p[0], p[1], p[2]).distanceToPoint(c) for p in pts[:MD.FRICTION_ARC_PTS]]
        assert min(rad) == pytest.approx(15.0, rel=1e-5) and max(rad) == pytest.approx(15.0, rel=1e-5)  # 绕轴、1.5 倍销半径
        assert all(abs(p[0]) < 1e-6 for p in pts[:MD.FRICTION_ARC_PTS])                      # 在垂直于轴（x）的平面里
        panel.restore()
        doc.saveAs(str(path))
        App.closeDocument(doc.Name)
        doc = App.openDocument(str(path))
        panel2 = MbdAssemblyPanel()
        try:
            assert panel2.load_document(doc) is True
            assert panel2.frictions == {jid: fr}
            row = next(i for i in range(panel2.drives.rowCount()) if panel2.drives.item(i, 0).text() == jid)
            assert panel2.drives.item(row, 3).text() == "μ 0.25 / 0.2, R 10 mm"
        finally:
            panel2.close()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def _hinged_doc(name, part_shape, axis):
    """机架 + 一个零件，FreeCAD 转动副挂在原点、轴 axis（0.7.6 力矩、扭簧标准题用）"""
    import FreeCAD as App

    from freecad_addon.fc import mbd_mates as MMt

    doc = App.newDocument(name)
    frame = doc.addObject("Part::Feature", "Frame")
    import Part

    frame.Shape = Part.makeBox(40, 40, 10, App.Vector(-20, -20, 60))
    p = doc.addObject("Part::Feature", "Link")
    p.Shape = part_shape
    _steel([frame, p])
    doc.recompute()
    MMt.build_assembly(doc, [frame, p], "Frame", [
        {"part1": "Frame", "part2": "Link", "type": "revolute", "name": "Pin", "axis": axis, "point_mm": [0, 0, 0]}])
    return doc


def test_ui_torque_pendulum_static_angle(gui):
    """0.7.6 第 3 步（对标 Adams 1.10 力矩）：单摆（钢杆 10×10×200 mm，挂在上端）加恒力矩 T，静平衡角 sinθ = T/(m·g·L)，
    L 是铰到质心 100 mm；取 T = 0.5·m·g·L 应得 30°。力矩在模型树里、存成 torque；三维画弧形箭头"""
    import math

    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _hinged_doc("tq_pend", Part.makeBox(10, 10, 200, App.Vector(-5, -5, -200)), [0, 1, 0])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        body = panel.model["bodies"][0]
        m = body["mass_kg"]
        T = 0.5 * m * 9.80665 * 0.100
        assert panel.add_element({"id": "torque1", "type": "torque", "body": body["id"], "point_mm": [0, 0, -100],
                                  "frame": "ground", "tx_n_m": 0.0, "ty_n_m": T, "tz_n_m": 0.0})
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "torque1")
        assert el.ElementType == "torque" and el.Label.startswith("力矩") and not el.Shape.isNull()
        panel._sync_elements()
        e = next(x for x in panel.elements if x["id"] == "torque1")
        assert e == {"id": "torque1", "type": "torque", "body": body["id"], "frame": "ground",
                     "tx_n_m": 0.0, "ty_n_m": pytest.approx(T, rel=1e-9), "tz_n_m": 0.0}
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        cm = panel.data["bodies"][body["id"]]["cm_mm"][-1]
        theta = math.degrees(math.atan2(abs(cm[0]), -cm[2]))
        assert theta == pytest.approx(30.0, abs=1e-4)
        assert panel.elem_show is not None and len(panel.elem_show.torques) == 1
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_body_fixed_force_work_equals_energy(gui):
    """0.7.6 第 3 步（对标 Adams 1.10 力方向随零件）：钢盘（R 50、厚 10 mm）绕竖轴自由转，轮缘一点加 0.1 N 切向力。
    随零件转：力一直切向，力矩 F·R 不变，动能 = F·R·θ；地面系不变：力矩 F·R·cosθ，动能 = F·R·sinθ（两种都对手算）"""
    import math

    import FreeCAD as App
    import numpy as np
    import Part

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    for frame, work in (("body", lambda th: th), ("ground", math.sin)):
        doc = _hinged_doc("bf_" + frame, Part.makeCylinder(50, 10, App.Vector(0, 0, -5)), [0, 0, 1])
        panel = MbdAssemblyPanel()
        try:
            assert panel.load_document(doc) is True, panel.status.text()
            bid = panel.model["bodies"][0]["id"]
            assert panel.add_element({"id": "F1", "type": "force", "body": bid, "point_mm": [50, 0, 0], "frame": frame,
                                      "fx_n": 0.0, "fy_n": 0.1, "fz_n": 0.0})
            panel._sync_elements()
            assert next(x for x in panel.elements if x["id"] == "F1")["frame"] == frame
            panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
            panel.end.setText("0.8")
            panel.steps.setText("80")
            assert panel.compute() is True
            _pump(gui, lambda p=panel: not p.busy)
            assert panel.data is not None, panel.status.text()
            e = np.array(panel.data["bodies"][bid]["euler_parameters"])
            th = np.unwrap(2 * np.arctan2(e[:, 3], e[:, 0]))
            ke = np.array(panel.data["energy"]["kinetic_j"])
            assert th[-1] > 0.5
            for k in (20, 40, 80):
                assert ke[k] == pytest.approx(0.1 * 0.050 * work(th[k]), rel=1e-4)
        finally:
            panel.close()
            App.closeDocument(doc.Name)


def test_ui_torsion_spring_static_angle(gui):
    """0.7.6 第 4 步（对标 Adams 1.11 扭簧）：水平钢杆（10×10×200 mm）一端铰在机架上，铰上挂扭簧 k = 0.015 N·m/°。
    静平衡 k·θ = m·g·L·cosθ（L = 100 mm 到质心；小角度时 θ ≈ mgL/k），解出约 10°；界面算出的角对上（差 < 1e-4°）。
    模型树里有扭簧、导出 rotational_spring_damper；动画盘簧绕紧的角 = 杆转过的角"""
    import math

    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _hinged_doc("torsion", Part.makeBox(200, 10, 10, App.Vector(0, -5, -5)), [0, 1, 0])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        joints = panel.revolute_joints()
        assert len(joints) == 1
        dlg = ME.TorsionDialog(panel, "torsion1", joints)
        dlg.k.setText("0.015")
        dlg._ok()
        e = dlg.result_element
        assert e["type"] == "rotational_spring_damper" and e["stiffness_n_m_per_deg"] == 0.015
        assert panel.add_element(e)
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "torsion1")
        assert el.ElementType == "rotational_spring_damper" and not el.Shape.isNull()
        panel._sync_elements()
        x = next(v for v in panel.elements if v["id"] == "torsion1")
        assert "point_mm" not in x and x["axis"] == pytest.approx([0, 1, 0]) and x["stiffness_n_m_per_deg"] == 0.015
        m = panel.model["bodies"][0]["mass_kg"]
        k = 0.015 * 180 / math.pi
        mgl = m * 9.80665 * 0.100
        th = mgl / k                                                  # 手算：从 mgL/k 出发迭代 θ = mgL·cosθ / k
        for _ in range(100):
            th = mgl * math.cos(th) / k
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        cm = panel.data["bodies"][panel.model["bodies"][0]["id"]]["cm_mm"][-1]
        got = math.atan2(-cm[2], cm[0])
        assert math.degrees(got) == pytest.approx(math.degrees(th), abs=1e-4)
        assert 9 < math.degrees(th) < 11
        sh = panel.elem_show
        assert sh is not None and len(sh.rsprings) == 1
        assert abs(sh.rsprings[0][2][-1]) == pytest.approx(th, abs=1e-6)          # 盘簧绕紧的角 = 杆转过的角
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_compute_starts_from_assembled_pose_after_static(gui):
    """0.7.6 录屏查出：静平衡算完，零件摆在终态；接着点“计算”（动力学）时要从装配位置起算——
    不然扭簧“装配好时转角为 0”的零点跟着挪到静平衡角，盖板被多推一个角、翻过头。
    翻盖：铝板挂在铰链上，扭簧自由角 −90°（向上翻开），动力学第一帧质心要在装配位置"""
    import FreeCAD as App
    import Part

    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _hinged_doc("lid_restart", Part.makeBox(240, 160, 6, App.Vector(0, -80, -6)), [0, 1, 0])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        bid = panel.model["bodies"][0]["id"]
        dlg = ME.TorsionDialog(panel, "torsion1", panel.revolute_joints())
        dlg.k.setText("0.05")
        dlg.c.setText("0.003")
        dlg.a0.setText("-90")
        dlg._ok()
        assert panel.add_element(dlg.result_element)
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        cm_static = panel.data["bodies"][bid]["cm_mm"][-1]
        assert cm_static[2] > 50                                           # 静平衡：盖板翻开了
        panel.slider.setValue(panel.slider.maximum())                       # 视图里摆着静平衡的终态
        gui.processEvents()
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.end.setText("0.05")
        panel.steps.setText("5")
        assert panel.compute() is True                                      # 不手动复位，直接再算
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        cm0 = panel.data["bodies"][bid]["cm_mm"][0]
        assert cm0 == pytest.approx([120.0, 0.0, -3.0], abs=1e-6)           # 从装配位置（盖板合上）起算
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_bushing_static_deflection_each_direction(gui):
    """0.7.6 第 5 步（对标 Adams 1.12 衬套）：发动机悬置式——钢块（100 mm 立方，7.8 kg）只靠质心处一个衬套连在机架上，
    三个方向刚度不同（2000 / 3000 / 5000 N/mm）。重力分别朝 −x、−y、−z 做静平衡，静变形各自 = m·g/k（差 < 1e-6）"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.fc import mbd_mates as MMt
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = App.newDocument("bushing")
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(200, 200, 10, App.Vector(-100, -100, -80))
    blk = doc.addObject("Part::Feature", "Engine")
    blk.Shape = Part.makeBox(100, 100, 100, App.Vector(-50, -50, -50))
    _steel([frame, blk])
    doc.recompute()
    MMt.build_assembly(doc, [frame, blk], "Frame", [])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        body = panel.model["bodies"][0]
        dlg = ME.BushingDialog(panel, "bushing1", {"name": "Engine", "body": body["id"], "point_mm": [0, 0, 0]},
                               [(body["id"], "Engine")])
        assert dlg.other.currentData() == "ground"
        for w, v in zip(dlg.edits["stiffness_n_per_mm"], (2000, 3000, 5000), strict=True):
            w.setText(str(v))
        for w in dlg.edits["rot_stiffness_n_m_per_deg"]:
            w.setText("50")
        dlg._ok()
        assert panel.add_element(dlg.result_element)
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "bushing1")
        assert el.ElementType == "bushing" and not el.Shape.isNull()
        panel._sync_elements()
        e = next(x for x in panel.elements if x["id"] == "bushing1")
        assert e["body_i"] == "ground" and e["stiffness_n_per_mm"] == [2000, 3000, 5000]
        m = body["mass_kg"]
        assert m == pytest.approx(7.8, rel=1e-6)                                  # 钢 7800 kg/m³
        panel.kind.setCurrentIndex(panel.kind.findData("static"))
        for gdir, axis, k in (("-x", 0, 2000.0), ("-y", 1, 3000.0), ("-z", 2, 5000.0)):
            panel.gravity.setCurrentIndex(panel.gravity.findData(gdir))
            assert panel.compute() is True
            _pump(gui, lambda: not panel.busy)
            assert panel.data is not None, panel.status.text()
            cm = panel.data["bodies"][body["id"]]["cm_mm"][-1]
            assert -cm[axis] == pytest.approx(m * 9.80665 / k, rel=1e-6), gdir
            assert all(abs(cm[a]) < 1e-9 for a in range(3) if a != axis)
            assert panel.elem_show is not None and panel.elem_show.bushings
            panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_velocity_and_acceleration_drives(gui):
    """0.7.6 第 6 步（对标 Adams 1.9，ADR-0186）：驱动表选“速度函数”“加速度函数”（加初速度），
    竖轴钢盘的转角对上积分：ω = 360·t °/s → θ = 180·t²；α = 360 °/s²、初速度 90 °/s → θ = 90·t + 180·t²（差 < 1e-6°）"""
    import FreeCAD as App
    import numpy as np
    import Part

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _hinged_doc("drv_kinds", Part.makeCylinder(50, 10, App.Vector(0, 0, -5)), [0, 0, 1])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = panel.revolute_joints()[0]["id"]
        bid = panel.model["bodies"][0]["id"]
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("1")
        panel.steps.setText("20")
        for kind, value, v0, exact in (("velocity", "360*time", None, lambda t: 180 * t * t),
                                       ("acceleration", "360", 90.0, lambda t: 90 * t + 180 * t * t)):
            assert panel.set_drive(jid, kind, value, v0)
            drives, _ = panel.settings()
            assert drives == [{"joint": jid, "kind": kind, "value": value, **({"v0": v0} if v0 else {})}]
            assert panel.compute() is True
            _pump(gui, lambda: not panel.busy)
            assert panel.data is not None, panel.status.text()
            e = np.array(panel.data["bodies"][bid]["euler_parameters"])
            th = np.degrees(np.unwrap(2 * np.arctan2(e[:, 3], e[:, 0])))
            t = np.array(panel.data["times_s"])
            assert np.max(np.abs(np.abs(th) - exact(t))) < 1e-6, kind
            panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_drive_combo_does_not_push_friction_column_off(gui):
    """0.7.6 录屏查出：驱动表的“驱动”下拉框按最长选项（负载的长说明）撑宽，“摩擦 μ”一列被挤出面板。
    收起时只占十来个字宽，展开的列表仍显示全文、每项鼠标停留显示全文"""
    import Part
    from PySide import QtCore

    from freecad_addon.core import mbd_study as ST
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _hinged_doc("combo_width", Part.makeBox(240, 160, 6), [0, 1, 0])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        combo = panel.drives.cellWidget(0, 1)
        fm = combo.fontMetrics()
        longest = max(fm.horizontalAdvance(combo.itemText(i)) for i in range(combo.count()))
        assert combo.count() == len(ST.DRIVE_KINDS)
        assert combo.sizeHint().width() < longest / 2
        assert panel.drives.columnWidth(1) < longest / 2
        assert combo.view().minimumWidth() >= longest
        assert combo.itemData(combo.count() - 1, QtCore.Qt.ToolTipRole) == combo.itemText(combo.count() - 1)
    finally:
        panel.close()


def test_assembly_status_messages_translate_one_by_one(gui, monkeypatch):
    """0.7.6 本机验查出：英文界面里，读装配体后状态栏的齿轮消息留着半截中文——几条消息拼成一句再翻，
    消息里的“；”把句子拆开，对不上翻译表。逐条先翻再拼"""
    import FreeCAD as App
    import Part

    from assist.i18n import has_cjk
    from freecad_addon.core import mbd_study as ST
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    gear = ("齿轮“G1”换成传动比约束 G1：半径 20 / 40 mm，J1 → J2，传动比 -0.5（反向）；"
            "效率在窗口的传动表里填，不填就是无损")
    make = ST.make_model

    def with_gear(*a, **k):
        model, msgs = make(*a, **k)
        return model, [*msgs, gear, gear]

    monkeypatch.setenv("FAP_LANG", "en")
    doc = _hinged_doc("status_en", Part.makeBox(240, 160, 6), [0, 1, 0])
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True
        monkeypatch.setattr(ST, "make_model", with_gear)
        assert panel.refresh_model() is True
        text = panel.status.text()
        assert not has_cjk(text), text
        assert text.count("enter efficiencies in the Transmissions table") == 2, text
        assert text.endswith("click “Compute”."), text
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_orientation_joint_needs_no_axis(gui):
    """ADR-0195（0.7.6 第六节，对标 Adams 1.5 Orientation）：选“方向一致”时轴的两个输入框灰掉，结果里没有轴；
    三维符号是两组坐标轴（i 侧三根、j 侧三根）"""
    import FreeCAD as App

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui import mbd_elements as ME

    jd = ME.JointDialog(None, "O1", [("Frame", "Frame"), ("Block", "Block")],
                        {"joint_type": "orientation", "part_i": "Frame", "part_j": "Block", "point_mm": [1, 2, 3]})
    try:
        assert jd.kind.currentData() == "orientation"
        assert not jd.axis_i.isEnabled() and not jd.axis_j.isEnabled()
        jd.axis_i.setText("0 0 0")                                    # 轴不用：零向量也不报错
        assert jd.build() == {"id": "O1", "type": "joint", "joint_type": "orientation", "part_i": "Frame",
                              "part_j": "Block", "point_mm": [1.0, 2.0, 3.0]}
    finally:
        jd.close()
    segs = MD.joint_symbol("orientation", (0, 0, 0), (0, 0, 1), None, 10.0)
    assert [s for s, _ in segs] == ["i"] * 3 + ["j"] * 3
    assert all(len(p) == 2 for _, p in segs)
    assert segs[0][1][1].isEqual(App.Vector(10, 0, 0), 1e-9)


def test_ui_constant_velocity_joint_dialog_and_symbol(gui):
    """ADR-0198（0.7.6 第八节，对标 Adams 1.4 恒速副）：两根轴都要填；夹角 30° 可以、90° 报错；
    结果带 axis_i、axis_j；三维符号是两段轴（i 侧、j 侧）+ 中间一个球（三个圈）"""
    import FreeCAD as App

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui import mbd_elements as ME

    jd = ME.JointDialog(None, "C1", [("In", "In"), ("Out", "Out")],
                        {"joint_type": "constant_velocity", "part_i": "In", "part_j": "Out", "point_mm": [0, 0, 0],
                         "axis_i": [1, 0, 0], "axis_j": [0.866, 0.5, 0]})
    try:
        assert jd.kind.currentData() == "constant_velocity"
        assert jd.axis_i.isEnabled() and jd.axis_j.isEnabled()
        e = jd.build()
        assert e["axis_i"] == [1.0, 0.0, 0.0] and e["axis_j"] == [0.866, 0.5, 0.0] and "axis" not in e
        jd.axis_j.setText("0 1 0")
        with pytest.raises(ValueError, match="90"):
            jd.build()
    finally:
        jd.close()
    segs = MD.joint_symbol("constant_velocity", (0, 0, 0), (1, 0, 0), (0, 1, 0), 10.0)
    assert [s for s, _ in segs] == ["i", "j", "i", "j", "j"]
    assert segs[0][1][1].isEqual(App.Vector(-15, 0, 0), 1e-9) and segs[1][1][1].isEqual(App.Vector(0, 15, 0), 1e-9)
    assert all(abs(p.Length - 2.5) < 1e-9 for _, ring in segs[2:] for p in ring)



def test_ui_constant_velocity_joint_equal_speeds_and_torque(gui):
    """ADR-0198（0.7.6 第八节验收 2、3）：同万向副那道题的两根钢轴、夹角 30°，界面里加恒速副；输入 60 rpm，
    输出转速每步等于 360 °/s；输出端加 0.5 N·m 负载，输入驱动力矩整圈 0.5 N·m（功率守恒）"""
    import FreeCAD as App
    import numpy as np

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc, _asm, _s1, _s2, ax2 = _cardan_doc("cv", 30.0)
    a2 = [ax2.x, ax2.y, ax2.z]
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.add_element({"id": "CV1", "type": "joint", "joint_type": "constant_velocity", "part_i": "ShaftIn",
                                  "part_j": "ShaftOut", "point_mm": [0, 0, 0], "axis_i": [1, 0, 0], "axis_j": a2})
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "CV1")
        assert el.JointType == "constant_velocity" and el.Label == "恒速副 CV1" and not el.Shape.isNull()
        bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
        out = next(b for b, s in bodies.items() if "ShaftOut" in s)
        assert panel.add_element({"id": "load", "type": "torque", "body": out, "point_mm": [0, 0, 0], "frame": "ground",
                                  "tx_n_m": -0.5 * a2[0], "ty_n_m": -0.5 * a2[1], "tz_n_m": 0.0})
        drive = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and "ShaftIn" in bodies.get(j["body_j"], ""))
        assert panel.set_drive(drive, "speed", 60)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        panel.end.setText("1")
        panel.steps.setText("120")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        w2 = np.array(panel.data["bodies"][out]["w_deg_s"]) @ np.array(a2)
        assert np.max(np.abs(np.abs(w2) - 360.0)) < 1e-6
        eff = np.abs(np.array(next(iter(panel.data["motions"].values()))["effort"]))
        assert np.max(np.abs(eff - 0.5)) < 1e-6
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def test_ui_verify_model_before_solving(gui):
    """计算前“检查模型”（wenquest-cad 细则-0.7.6 第九节第 1 项，对标 Adams 1.18）：两根钢轴各用转动副装在机架上、
    夹角 30°，再用恒速副连起来——手算 Grübler 12 − 5 − 5 − 4 = −2，实际自由度 1 → 冗余 3 条（恒速副里的球铰三行
    与两个转动副重复）；加驱动后剩 0。对话框列出结果，点冗余那条在模型树里选中涉及的对象"""
    import FreeCAD as App
    import FreeCADGui as Gui
    from PySide import QtWidgets

    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc, _asm, _s1, _s2, ax2 = _cardan_doc("verify", 30.0)
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.check_btn.isEnabled()
        r0 = panel.check_model(show=False)
        assert (r0["dof"], r0["drives"], r0["redundant"]) == (2, 0, 0), r0
        assert panel.add_element({"id": "CV1", "type": "joint", "joint_type": "constant_velocity", "part_i": "ShaftIn",
                                  "part_j": "ShaftOut", "point_mm": [0, 0, 0], "axis_i": [1, 0, 0],
                                  "axis_j": [ax2.x, ax2.y, ax2.z]})
        bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
        drive = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute" and "ShaftIn" in bodies.get(j["body_j"], ""))
        assert panel.set_drive(drive, "speed", 60)
        panel.kind.setCurrentIndex(panel.kind.findData("kinematic"))
        r = panel.check_model()
        assert r["ok"] and (r["dof"], r["grubler"], r["redundant"], r["free_dof"]) == (1, -2, 3, 0), r
        assert "自由度 1" in panel.status.text()
        lst = panel.check_dialog.findChild(QtWidgets.QListWidget)
        assert lst.count() == len(r["items"]) >= 2
        warn = next(i for i in r["items"] if i["level"] == "warning")
        objs = panel.select_refs(_model_for(panel), warn)
        assert objs and {o.Name for o in Gui.Selection.getSelection()} == {o.Name for o in objs}
        out = next(b for b, s in bodies.items() if "ShaftOut" in s)
        objs = panel.select_refs(_model_for(panel), {"bodies": [out], "joints": []})
        assert [o.Name for o in objs] == ["ShaftOut"]
        panel.check_dialog.close()
    finally:
        panel.close()
        App.closeDocument(doc.Name)


def _model_for(panel):
    """面板“检查模型”用的同一个模型"""
    return panel._current_model()[0]


def test_ui_reaction_torque_arrows(gui):
    """反力矩箭头（wenquest-cad 细则-0.7.6 第九节第 2 项，对标 Adams 3.3）：1 kg 质点用固定副焊在机架上、离焊点 100 mm，
    重力 −z：手算焊点对零件的反力矩 = −(r × mg) = (0, −0.980665, 0) N·m。紫色双头箭头从焊点沿这个方向画，
    长度 = |T| / 全程最大力矩 × 机构尺度的 40 %；反力箭头（红色）照旧"""
    import FreeCAD as App

    from analysis.mbd.dae import run as R
    from freecad_addon.gui import mbd_viz
    from tests.test_mbd_dae import box, model

    md = model([box("arm", 1.0, (100, 0, 0))],
               [{"id": "W", "type": "fixed", "body_i": "ground", "body_j": "arm", "point_mm": [0, 0, 0]}],
               analysis_={"type": "kinematic", "end_time_s": 0.1, "output_steps": 2}, gravity=[0, 0, -9806.65])
    data, _ = R.run_model(md)
    T = np.array(data["joints"]["W"]["torque_n_m"][0])
    assert np.allclose(T, [0, -0.980665, 0], atol=1e-9), T
    fa = mbd_viz.ForceArrows(md, data)
    try:
        fa.apply(0)
        p, q = fa.last_moments["W"]
        v = q - p
        assert v.Length == pytest.approx(0.4 * mbd_viz.model_size_mm(md), rel=1e-12)
        assert abs(v.normalize().dot(App.Vector(0, -1, 0)) - 1) < 1e-12
        a = mbd_viz.moment_arrow(App.Vector(0, 0, 0), [0, 0, 0], 1.0)
        assert a is None
    finally:
        fa.remove()


def test_ui_force_direction_follows_another_part(gui):
    """ADR-0204（细则-0.7.6 第九节第 5 项）：力的对话框“方向跟着谁转”选另一个零件——元素对象存 RefPart，
    求解用的条目写 ref_body（frame 不再是 body），双击改回“受力零件”后 RefPart 清空、frame 回到 body"""
    import FreeCAD as App

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc, _asm, s1, s2, _ax2 = _cardan_doc("refbody", 30.0)
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        bodies = {b["id"]: b.get("source", "") for b in panel.model["bodies"]}
        b_in = next(b for b, v in bodies.items() if "ShaftIn" in v)
        b_out = next(b for b, v in bodies.items() if "ShaftOut" in v)
        others = ME.assembly_parts(panel.assembly)
        assert ("ShaftIn", s1.Label) in others and ("ShaftOut", s2.Label) in others
        fd = ME.ForceDialog(panel, "F1", {"name": s2.Label, "body": b_out, "part": "ShaftOut", "point_mm": [50, 0, 0]},
                            [0, 0, -1], parts=others)
        assert fd.follow.findData("ShaftOut") < 0                       # 受力零件自己不重复列
        fd.follow.setCurrentIndex(fd.follow.findData("ShaftIn"))
        e = fd.build()
        assert e["ref_part"] == "ShaftIn" and e["frame"] == "ground"
        assert panel.add_element(e), panel.status.text()
        el = next(o for o in MD.elements(panel.study) if o.ElementId == "F1")
        assert el.RefPart is s1
        out = next(x for x in panel.elements if x["id"] == "F1")
        assert out["ref_body"] == b_in and out["frame"] == "ground"
        assert "ShaftIn" in ME.describe(out)[1] or b_in in ME.describe(out)[1]
        el.RefPart, el.BodyFixed = None, True
        panel._sync_elements()
        out = next(x for x in panel.elements if x["id"] == "F1")
        assert "ref_body" not in out and out["frame"] == "body"
    finally:
        panel.close()
        App.closeDocument(doc.Name)
