"""库浏览器窗口（ADR-0048 第 3 条）：在 FreeCAD 界面中筛选、看详情、放入布局，与对话面板共用场景。"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from kb.library import JsonLibrary

ROOT = Path(__file__).resolve().parent.parent
REAL = JsonLibrary(ROOT / "data" / "library")


@pytest.fixture(scope="module")
def gui():
    import FreeCAD  # noqa: F401
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from PySide import QtWidgets

    return QtWidgets.QApplication.instance()


def _pump_until(app, cond, timeout=120):
    deadline = time.time() + timeout
    while not cond() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert cond(), "超时"


@pytest.mark.freecad
def test_browse_filter_detail_and_place(gui):
    import FreeCAD

    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.host import ToolsHost

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    dock = LibraryBrowser(host=host)
    try:
        assert dock.node_key() == "components" and len(dock._rows) == len(
            [c for c in REAL.all() if c["category"] != "fixture_element"])   # 打开时选中“零部件”，列出机器人库全部
        assert dock.select_node("reducer") and dock.current_category == "reducer"
        dock.text.setText("csf 25")
        assert [r.model for r in dock._rows] == ["CSF-25-100-2UH"]
        dock.table.selectRow(0)
        html = dock.detail.toHtml()
        assert "CSF-25-100-2UH" in html and "src-hd-csg-csf-gear-units" in html and "曲线 24 点" in html
        assert dock.place_selected() == "reducer"
        _pump_until(gui, lambda: "已放入" in dock.status.text() or "没有放入" in dock.status.text())
        assert "已放入 reducer" in dock.status.text()
        doc = FreeCAD.getDocument("FapLayout")
        assert any(o.Name.startswith("reducer") for o in doc.Objects)
        # 第二次放入同品类时自动编号；AI 经同一宿主放入的实例也计入
        box = []  # 界面线程不能直接调工具（会与主线程执行器互等），AI 也是在后台线程调用
        host.call_in_background("place_component", {"instance": "motor", "component_id":
                                "servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"}, box.append, source="ai")
        _pump_until(gui, lambda: box)
        assert not box[0].is_error and dock.instances == {"reducer", "motor"}
        assert dock.place_selected() == "reducer2"
        _pump_until(gui, lambda: "reducer2" in dock.status.text() and "正在" not in dock.status.text())
    finally:
        dock.close()
        host.tools.close()


@pytest.mark.freecad
def test_document_groups_instances_with_port_markers_on_their_frames(gui):
    import FreeCAD

    from freecad_addon.core.scene import Scene
    from freecad_addon.fc import snapshot

    s = Scene()
    s.place("motor", REAL.get("servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"))
    s.place("reducer", REAL.get("reducer.harmonic-drive-llc.csf-25-100-2uh"))
    s.connect("motor.shaft", "reducer.input_bore")
    doc = snapshot.build_document(s)
    group = doc.getObject("reducer_group")
    names = {o.Name for o in group.Group}
    assert {"reducer", "reducer__input_bore", "reducer__output_flange", "reducer__motor_flange"} <= names
    part = doc.getObject("reducer")
    assert part.FapComponent == "reducer.harmonic-drive-llc.csf-25-100-2uh" and part.FapCategory == "reducer"
    mk = doc.getObject("reducer__output_flange")
    assert mk.Label == "reducer.output_flange" and mk.FapPortType == "mechanical.flange"
    assert doc.getObject("motor__shaft").FapConnected == "是" and mk.FapConnected == "否"
    # 标记圆盘中心在端口坐标系原点
    _, origin, _ = s.port_world("reducer.output_flange")
    c = mk.Shape.Solids[0].CenterOfMass  # 圆盘
    assert (c.x, c.y) == pytest.approx(tuple(origin[:2]), abs=1e-6) and abs(c.z - origin[2]) < 1.0
    FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_manual_assembly_connect_and_live_check(gui):
    """ADR-0048 第 5 条：人选两个接口标记连接，校验窗口自动校验并着色；与 AI 用同一场景与工具。"""
    import FreeCAD
    import FreeCADGui

    from freecad_addon.core import live_check
    from freecad_addon.gui.check_panel import CheckPanel, PortConnector
    from freecad_addon.gui.host import ToolsHost

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    panel, conn = CheckPanel(host=host), PortConnector(host)
    try:
        assert panel.result["mode"] == "empty"
        box = []
        for n, (inst, cid) in enumerate((("motor", "servo_motor.yaskawa-electric-corporation.sgm7j-02a"),
                                         ("reducer", "reducer.harmonic-drive-llc.csf-25-100-2uh")), start=1):
            host.call_in_background("place_component", {"instance": inst, "component_id": cid}, box.append)
            _pump_until(gui, lambda n=n: len(box) == n)
        _pump_until(gui, lambda: len(panel.layout_state["instances"]) == 2 and panel.result["mode"] == "interface")
        FreeCADGui.Selection.clearSelection()
        assert conn.connect_selected() is False and "选两个接口标记" in conn.last  # 没选就提示
        doc = FreeCAD.getDocument("FapLayout")
        FreeCADGui.Selection.addSelection(doc.getObject("motor__shaft"))
        FreeCADGui.Selection.addSelection(doc.getObject("reducer__input_bore"))
        assert conn.selected_refs() == ["motor.shaft", "reducer.input_bore"]
        assert conn.connect_selected() is True
        _pump_until(gui, lambda: conn.last.startswith("已连接") or conn.last.startswith("没有连接"))
        assert conn.last == "已连接 motor.shaft ↔ reducer.input_bore"
        _pump_until(gui, lambda: panel.layout_state["connections"])
        r = panel.result
        assert r["mode"] == "interface" and r["overall"] == "fail"  # 光轴配键槽孔
        assert r["ports"]["motor.shaft"] == "fail"
        gdoc = FreeCADGui.getDocument("FapLayout")
        assert tuple(gdoc.getObject("motor__shaft").ShapeColor[:3]) == pytest.approx(live_check.STATUS_COLORS["fail"], abs=0.01)
        assert "C2 圆柱配合：不通过" in panel.report.toPlainText()
        # 填需求后按需求校验全部 11 项
        panel.inputs["output_torque_cont_nm"].setText("25")
        panel.inputs["output_speed_rpm"].setText("30")
        assert panel.apply_form() and panel.result["mode"] == "full"
    finally:
        panel.close()
        host.tools.close()


@pytest.mark.freecad
def test_project_is_saved_in_fcstd_and_restored(gui, tmp_path):
    """ADR-0049 第 1、2 条：布局文档就地更新；方案记录随 .FCStd 保存；打开后恢复方案，场景一致。"""
    import FreeCAD

    from freecad_addon.core import project
    from freecad_addon.fc import project_doc, snapshot
    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.host import ToolsHost

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    panel = CheckPanel(host=host)
    try:
        box = []
        for n, (name, args) in enumerate((
                ("place_component", {"instance": "motor",
                                     "component_id": "servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"}),
                ("place_component", {"instance": "reducer", "component_id": "reducer.harmonic-drive-llc.csf-25-100-2uh",
                                     "position_mm": [0, 0, 200]}),
                ("connect_ports", {"a": "motor.shaft", "b": "reducer.input_bore"})), start=1):
            host.call_in_background(name, args, box.append)
            _pump_until(gui, lambda n=n: len(box) == n)
        _pump_until(gui, lambda: panel.layout_state["connections"])
        doc = FreeCAD.getDocument(snapshot._target["name"])
        user_box = doc.addObject("Part::Box", "UserBox")  # 用户自己的对象：就地更新时保留
        host.call_in_background("place_component", {"instance": "drive", "component_id":
                                "drive.yaskawa-america-inc.sgd7s-1r6a", "position_mm": [150, 0, 0]}, box.append)
        _pump_until(gui, lambda: len(box) == 4 and len(panel.layout_state["instances"]) == 3)
        assert doc.getObject("UserBox") is user_box
        panel.set_requirement({"output_torque_cont_nm": 25, "output_speed_rpm": 30})
        rec = project.loads(project_doc.read(doc))
        assert rec["requirement"]["output_speed_rpm"] == 30 and len(rec["layout"]["instances"]) == 3
        before = panel.layout_state
        path = str(tmp_path / "joint.FCStd")
        doc.saveAs(path)
        FreeCAD.closeDocument(doc.Name)
        # 场景被清空后，打开文件恢复
        for k, inst in enumerate(("motor", "reducer", "drive"), start=len(box) + 1):
            host.call_in_background("place_component", {"instance": inst, "remove": True}, box.append)
            _pump_until(gui, lambda k=k: len(box) == k)
        opened = FreeCAD.openDocument(path)
        FreeCAD.setActiveDocument(opened.Name)
        notes = []
        assert panel.restore(notes.append) is None
        _pump_until(gui, lambda: notes)
        _pump_until(gui, lambda: len(panel.layout_state["instances"]) == 3)
        assert notes == [[]] and not project.diff(before, panel.layout_state)["changed"]
        assert snapshot._target["name"] == opened.Name and opened.getObject("motor").FapCategory == "servo_motor"
        assert panel.requirement["output_speed_rpm"] == 30
        FreeCAD.closeDocument(opened.Name)
    finally:
        snapshot.set_target(snapshot.DOC_NAME)
        panel.close()
        host.tools.close()


@pytest.mark.freecad
def test_dragging_a_part_writes_back_to_the_scene(gui):
    """ADR-0049 第 3 条：用户移动零件后场景随之改变，已连接的刚性组一起动；同步造成的改动不回写。"""
    import FreeCAD

    from freecad_addon.fc import snapshot
    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.host import ToolsHost

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    panel = CheckPanel(host=host)
    try:
        box = []
        for n, (name, args) in enumerate((
                ("place_component", {"instance": "motor",
                                     "component_id": "servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"}),
                ("place_component", {"instance": "reducer", "component_id": "reducer.harmonic-drive-llc.csf-25-100-2uh",
                                     "position_mm": [0, 0, 200]}),
                ("connect_ports", {"a": "motor.shaft", "b": "reducer.input_bore"}),
                ("place_component", {"instance": "drive", "component_id": "drive.yaskawa-america-inc.sgd7s-1r6a",
                                     "position_mm": [150, 0, 0]})), start=1):
            host.call_in_background(name, args, box.append)
            _pump_until(gui, lambda n=n: len(box) == n)
        _pump_until(gui, lambda: len(panel.layout_state["instances"]) == 3)
        gui.processEvents()
        assert panel.drag is not None and not panel.drag.pending  # 同步造成的改动没有排队
        pos = {i["instance"]: i["position_mm"] for i in panel.layout_state["instances"]}
        doc = FreeCAD.getDocument(snapshot._target["name"])
        # 用户把电机挪到 x=50：减速器与它是一个刚性组，一起挪；驱动器不动
        pl = doc.getObject("motor").Placement
        pl.Base = FreeCAD.Vector(50, 0, 0)
        doc.getObject("motor").Placement = pl
        assert "motor" in panel.drag.pending
        _pump_until(gui, lambda: {i["instance"]: i["position_mm"] for i in panel.layout_state["instances"]}["motor"]
                    == pytest.approx([50, 0, 0]))
        new = {i["instance"]: i["position_mm"] for i in panel.layout_state["instances"]}
        assert new["reducer"] == pytest.approx([pos["reducer"][0] + 50, pos["reducer"][1], pos["reducer"][2]])
        assert new["drive"] == pytest.approx(pos["drive"])
        # 拖动接口标记不回写
        mk = doc.getObject("drive__mount")
        mpl = mk.Placement
        mpl.Base = FreeCAD.Vector(999, 0, 0)
        mk.Placement = mpl
        assert not panel.drag.pending
    finally:
        panel.close()
        host.tools.close()


@pytest.mark.freecad
def test_ai_changes_become_a_proposal_to_accept_or_reject(gui):
    """ADR-0049 第 4 条：AI 一轮改动后列为提案；拒绝恢复原状，接受保留；未处理时手动改动视为接受。"""
    import sys

    sys.path.insert(0, str(ROOT / "tests"))
    from test_chat_panel import ScriptedLLM, reply, use

    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.panel import ChatPanel

    M = "servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"
    R = "reducer.harmonic-drive-llc.csf-25-100-2uh"

    def script():
        return [reply(use(1, "place_component", {"instance": "motor", "component_id": M}),
                      use(2, "place_component", {"instance": "reducer", "component_id": R,
                                                 "position_mm": [0, 0, 200]})),
                reply(use(3, "connect_ports", {"a": "motor.shaft", "b": "reducer.input_bore"})),
                reply({"type": "text", "text": "电机与减速器已对接。"}, stop="end_turn")]

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    checks = CheckPanel(host=host)
    chat = ChatPanel(llm_factory=lambda: ScriptedLLM(script() + script() + [
        reply(use(4, "place_component", {"instance": "drive", "component_id": "drive.yaskawa-america-inc.sgd7s-1r6a",
                                         "position_mm": [150, 0, 0]})),
        reply({"type": "text", "text": "加了驱动器。"}, stop="end_turn")]), host=host)
    try:
        assert chat.review.isChecked()
        # 第一轮：拒绝 → 恢复为空
        assert chat.send("装配电机与减速器")
        _pump_until(gui, lambda: not chat.busy and host.pending is not None)
        _pump_until(gui, lambda: not checks.proposal_box.isHidden() and not checks.reject_button.isHidden())
        text = checks.proposal_text.text()
        assert "增加：motor、reducer" in text and "新连接：motor.shaft ↔ reducer.input_bore" in text
        assert "电机与减速器已对接" in text
        notes = []
        assert checks.reject(notes.append)
        _pump_until(gui, lambda: notes)
        assert notes == [[]] and host.pending is None and host.layout["instances"] == []
        _pump_until(gui, lambda: "已恢复原状" in checks.proposal_text.text())
        # 第二轮：接受 → 保留
        assert chat.send("再装一次")
        _pump_until(gui, lambda: not chat.busy and host.pending is not None)
        checks.accept_button.click()
        assert host.pending is None and len(host.layout["instances"]) == 2
        # 第三轮：提案未处理时手动改动视为接受
        assert chat.send("加一个驱动器")
        _pump_until(gui, lambda: not chat.busy and host.pending is not None)
        box = []
        host.call_in_background("place_component", {"instance": "drive", "position_mm": [180, 0, 0]}, box.append)
        _pump_until(gui, lambda: box)
        assert host.pending is None and len(host.layout["instances"]) == 3
    finally:
        chat.close()
        checks.close()
        host.tools.close()


@pytest.mark.freecad
def test_selection_panel_finds_and_places_a_candidate(gui):
    """ADR-0051 第 1 条：不经对话，在选型面板填需求、查找、放入布局；校验窗口按全部 11 项校验。"""
    import json

    from freecad_addon.core import selection
    from freecad_addon.core.system_layout import mechanical_connections
    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.selection_panel import SelectionPanel

    req = json.loads((ROOT / "examples" / "joint-real-requirement.json").read_text(encoding="utf-8"))
    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    checks, panel = CheckPanel(host=host), SelectionPanel(host=host)
    try:
        assert panel.find() is False and "至少要填" in panel.status.text()  # 空表单
        panel.set_requirement(req)
        assert panel.find() is True
        _pump_until(gui, lambda: panel.find_button.isEnabled())
        assert panel.rows and panel.table.rowCount() == len(panel.rows)
        row = panel.selected()
        assert row is not None and row.rank == 1
        assert "SGM7J-02A" in selection.cells(row)[2]
        _pump_until(gui, lambda: checks.requirement is not None)  # 查找时的需求同步到校验窗口
        # 先放一个无关零件，放入方案时应被清掉
        box = []
        host.call_in_background("place_component", {"instance": "stray", "component_id":
                                                    "reducer.harmonic-drive-llc.csf-14-50-2uh"}, box.append)
        _pump_until(gui, lambda: box)
        assert panel.place_selected(confirm=False) is True
        _pump_until(gui, lambda: panel.find_button.isEnabled())
        assert panel.status.text().startswith("已放入布局"), panel.status.text()
        lay = host.layout
        assert sorted(i["instance"] for i in lay["instances"]) == sorted(c["instance"] for c in row.system["components"])
        ordered, _ = mechanical_connections(row.system, REAL.get)
        assert {(c["a"], c["b"]) for c in lay["connections"]} == {(c["a"], c["b"]) for c in ordered}
        boxes = {i["instance"]: i["bbox_mm"] for i in lay["instances"]}
        cats = {c["instance"]: REAL.get(c["component"])["category"] for c in row.system["components"]}
        drive = next(n for n, c in cats.items() if c == "drive")
        others = max(b["max_mm"][0] for n, b in boxes.items() if n != drive)
        assert boxes[drive]["min_mm"][0] == pytest.approx(others + selection.GAP_MM, abs=1e-6)
        _pump_until(gui, lambda: len(checks.layout_state["instances"]) == len(lay["instances"]))
        r = checks.recheck()
        assert r["mode"] == "full" and r["overall"] == "unknown"  # 只有 C3（可配置法兰）待确认
        assert not [c for c in r["checks"] if c["status"] == "fail"]
    finally:
        panel.close()
        checks.close()
        host.tools.close()


@pytest.mark.freecad
def test_bom_panel_follows_the_scene_and_exports(gui, tmp_path):
    """ADR-0051 第 2 条：BOM 面板随场景刷新；导出的 CSV 与 export_system 一致。"""
    from freecad_addon.core.live_check import system_from_layout
    from freecad_addon.gui.bom_panel import BomPanel
    from freecad_addon.gui.host import ToolsHost
    from mcp_server import tools

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    dock = BomPanel(host=host)
    try:
        assert dock.result["rows"] == [] and not dock.csv_button.isEnabled()
        assert dock.export("csv", str(tmp_path / "x.csv")) is None and "还没有零件" in dock.status.text()
        box = []
        for n, (inst, cid) in enumerate((("motor", "servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"),
                                         ("reducer", "reducer.harmonic-drive-llc.csf-25-100-2uh"),
                                         ("drive", "drive.yaskawa-america-inc.sgd7s-1r6a")), start=1):
            host.call_in_background("place_component", {"instance": inst, "component_id": cid}, box.append)
            _pump_until(gui, lambda n=n: len(box) == n)
        _pump_until(gui, lambda: dock.table.rowCount() == 3)
        assert dock.csv_button.isEnabled() and dock.total.text().startswith("共 3 种、3 件")
        assert dock.custom.isHidden()  # 还没连接，没有定制要求
        host.call_in_background("connect_ports", {"a": "motor.mount_flange", "b": "reducer.motor_flange"},
                                box.append)
        _pump_until(gui, lambda: not dock.custom.isHidden())
        assert "须按" in dock.custom.toPlainText() and "第 65 页" in dock.custom.toPlainText()
        path = dock.export("csv", str(tmp_path / "bom.csv"))
        system, _ = system_from_layout(dock.layout_state, REAL.get)
        want = tools.export_system(REAL, system, format="bom_csv")["content"]
        assert Path(path).read_text(encoding="utf-8") == want
        host.call_in_background("place_component", {"instance": "drive", "remove": True}, box.append)
        _pump_until(gui, lambda: dock.table.rowCount() == 2)
        assert not dock.custom.isHidden()
    finally:
        dock.close()
        host.tools.close()


@pytest.mark.freecad
def test_swap_suggestion_fixes_a_failed_shaft_fit(gui):
    """ADR-0052：光轴电机配键槽孔减速器 C2 不通过；换件建议给出带键电机，换上后 C2 通过。"""
    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.host import ToolsHost

    plain = "servo_motor.yaskawa-electric-corporation.sgm7j-02a"
    keyed = "servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"
    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    panel = CheckPanel(host=host)
    try:
        box = []
        steps = [("place_component", {"instance": "motor", "component_id": plain}),
                 ("place_component", {"instance": "reducer", "component_id": "reducer.harmonic-drive-llc.csf-25-100-2uh"}),
                 ("connect_ports", {"a": "motor.mount_flange", "b": "reducer.motor_flange"}),
                 ("connect_ports", {"a": "motor.shaft", "b": "reducer.input_bore"})]
        for n, (name, args) in enumerate(steps, start=1):
            host.call_in_background(name, args, box.append)
            _pump_until(gui, lambda n=n: len(box) == n)
        _pump_until(gui, lambda: len(panel.layout_state["connections"]) == 2)
        r = panel.recheck()
        assert {c["check"]: c["status"] for c in r["checks"]}["C2"] == "fail"
        sb = panel.swap
        assert sb.instance.currentText() == "motor"  # 默认选结论最差的
        assert sb.find() is True
        _pump_until(gui, lambda: not sb.busy)
        assert sb.suggestions and sb.suggestions[0]["component_id"] == keyed
        assert "C2 圆柱配合：不通过 → 通过" in sb.detail.text()
        assert sb.swap_selected() is True
        _pump_until(gui, lambda: not sb.busy)
        assert sb.status.text().startswith("已换上"), sb.status.text()
        _pump_until(gui, lambda: any(i["component"] == keyed for i in panel.layout_state["instances"])
                    and len(panel.layout_state["connections"]) == 2)
        r = panel.recheck()
        assert {c["check"]: c["status"] for c in r["checks"]}["C2"] == "pass"
    finally:
        panel.close()
        host.tools.close()


@pytest.mark.freecad
def test_sentence_is_parsed_into_the_form_without_searching(gui):
    """ADR-0054：一句话需求经解析（录制回放）只填表单，不自动查找；缺密钥时提示可直接填表。"""
    import json

    from engine import requirement_parse as rp
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.selection_panel import SelectionPanel
    from ingest.llm_extract import RecordedClient

    joint2 = json.loads((ROOT / "examples" / "joint2-requirement.json").read_text(encoding="utf-8"))
    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    panel = SelectionPanel(host=host, client_factory=lambda: RecordedClient(rp.RECORDINGS_DIR))
    try:
        panel.sentence.setPlainText(joint2["statement"])
        assert panel.parse() is True
        _pump_until(gui, lambda: not panel.parsing)
        assert panel.parse_note.text().startswith("解析完成"), panel.parse_note.text()
        req, err = panel.requirement()
        assert err is None and req == {k: v for k, v in joint2.items() if k != "id"}
        assert panel.rows == [] and panel.table.rowCount() == 0  # 没有自动查找
        panel.clear()
        assert panel.extra == {} and panel.inputs["output_torque_cont_nm"].text() == ""

        def no_key():
            raise RuntimeError("未设置 ANTHROPIC_API_KEY")

        panel._client_factory = no_key
        panel.sentence.setPlainText("随便一句")
        assert panel.parse() is False and "可以直接在下表填数" in panel.parse_note.text()
    finally:
        panel.close()
        host.tools.close()


@pytest.mark.freecad
def test_enterprise_component_is_marked_in_browser_and_bom(gui, tmp_path):
    """ADR-0055：企业库叠加在公共库上，企业补过的组件在浏览器与 BOM 中标为企业库。"""
    from freecad_addon.gui.bom_panel import BomPanel
    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.host import ToolsHost
    from kb.enterprise import EnterpriseLibrary
    from kb.library import LayeredLibrary

    ent = EnterpriseLibrary(tmp_path / "ent", create=True)
    spec = tmp_path / "spec.pdf"
    spec.write_bytes(b"%PDF fake")
    doc = ent.register_document(spec, "供应商规格书", "张工")["id"]
    cid = "reducer.harmonic-drive-llc.csf-25-100-2uh"
    ent.set_value(cid, "params/backlash_arcmin", {"value": 1, "method": "manual", "confidence": 1, "reviewed": True,
                                                  "source": {"doc": doc, "page": 2, "note": "原文“1 arcmin”；录入人：张工"}},
                  "张工", REAL.get)
    lib = LayeredLibrary(ent, REAL)
    host = ToolsHost(lambda: lib, note="企业库（测试）")
    browser, bom = LibraryBrowser(host=host), BomPanel(host=host)
    try:
        browser.text.setText("csf 25-100")
        rows = [r.id for r in browser._rows]
        browser.table.selectRow(rows.index(cid))
        assert "来自企业库" in browser.detail.toHtml()
        box = []
        host.call_in_background("place_component", {"instance": "reducer", "component_id": cid}, box.append)
        _pump_until(gui, lambda: bom.table.rowCount() == 1)
        assert bom.table.item(0, len(bom_view_headers()) - 1).text() == "企业"
    finally:
        browser.close()
        bom.close()
        host.tools.close()


def bom_view_headers():
    from freecad_addon.core import bom_view

    return bom_view.HEADERS


@pytest.mark.freecad
def test_fill_dialog_writes_enterprise_value_and_rechecks(gui, tmp_path):
    """M9 第二步：校验窗口“补数据”为减速器补电机法兰分度圆，写入企业库并重新校验；缺依据时不写。"""
    from freecad_addon.core import library_choice
    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.host import ToolsHost
    from kb.enterprise import EnterpriseLibrary
    from kb.library import LayeredLibrary

    ent = EnterpriseLibrary(tmp_path / "ent", create=True)
    lib = LayeredLibrary(ent, REAL)
    host = ToolsHost(lambda: lib, note="企业库（测试）")
    panel = CheckPanel(host=host)
    old_settings = library_choice.SETTINGS
    library_choice.SETTINGS = tmp_path / "settings.json"  # 不写用户目录
    try:
        box = []
        steps = [("place_component", {"instance": "motor", "component_id":
                                      "servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"}),
                 ("place_component", {"instance": "reducer", "component_id": "reducer.harmonic-drive-llc.csf-25-100-2uh"}),
                 ("connect_ports", {"a": "motor.mount_flange", "b": "reducer.motor_flange"})]
        for n, (name, args) in enumerate(steps, start=1):
            host.call_in_background(name, args, box.append)
            _pump_until(gui, lambda n=n: len(box) == n)
        _pump_until(gui, lambda: len(panel.layout_state["connections"]) == 1)
        panel.recheck()
        sb = panel.swap
        sb.instance.setCurrentText("reducer")
        dlg = sb.fill_dialog()
        # 待确认所涉端口（电机法兰，以及尚未连接的输入孔）的字段排在前面
        assert dlg.row().target.split("/")[:2] in (["ports", "motor_flange"], ["ports", "input_bore"])
        targets = [r.target for r in dlg.rows]
        assert targets.index("ports/motor_flange/pcd_mm") < targets.index("params/backlash_arcmin")
        dlg.field.setCurrentIndex(dlg.field.findData("ports/motor_flange/pcd_mm"))
        dlg.value.setText("70")
        assert dlg.save() is False and "资料、页码、原文与录入人" in dlg.status.text()  # 缺依据不写
        assert ent.get("reducer.harmonic-drive-llc.csf-25-100-2uh") is None
        spec = tmp_path / "order.pdf"
        spec.write_bytes(b"%PDF order")
        dlg.actor.setText("张工")
        doc = dlg.register(str(spec), "HD 订货确认单")
        assert doc and dlg.doc.currentData() == doc
        dlg.page.setValue(1)
        dlg.quote.setText("PCD 70")
        assert dlg.save() is True
        comp = lib.get("reducer.harmonic-drive-llc.csf-25-100-2uh")
        assert comp["ports"][1]["spec"]["pcd_mm"]["value"] == 70.0 and lib.origin(comp["id"]) == "enterprise"
        assert library_choice.read_settings(tmp_path / "settings.json")["actor"] == "张工"
        r = panel.recheck()
        c3 = next(c for c in r["checks"] if c["check"] == "C3")
        assert "缺少分度圆直径" not in [f["message"] for f in c3.get("findings", [])]
    finally:
        library_choice.SETTINGS = old_settings
        panel.close()
        host.tools.close()


@pytest.mark.freecad
def test_import_dialog_extracts_confirms_and_writes(gui, tmp_path):
    """M9 第三步：校验窗口“导入规格书”——Excel 选型表 → 模拟 AI 抽取 → 代码核对 → 取消一项 → 写入企业库并重新校验。"""
    import copy

    from openpyxl import Workbook

    from freecad_addon.core import library_choice
    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.host import ToolsHost
    from ingest.llm_simulate import SimulatedClient, simulated_response
    from ingest.synthetic import datasheets, row_label
    from kb.enterprise import EnterpriseLibrary
    from kb.library import LayeredLibrary

    rid = "reducer.harmonic-drive-llc.csf-25-100-2uh"
    sheet = next(s for s in datasheets(0, ["reducer"]) if s.answer["layout"] == "two_col")
    answer = copy.deepcopy(sheet.answer)
    answer["component"]["model"] = REAL.get(rid)["model"]  # 让模拟响应报这个零件的型号
    a = answer
    wb = Workbook()
    wb.remove(wb.active)
    for page in sorted({e["page"] for e in a["fields"]}):
        ws = wb.create_sheet(f"P{page}")
        ws.append([f"Harmonic Drive {a['component']['model']}"])
        for e in a["fields"]:
            if e["page"] == page:
                ws.append([row_label(e, a["lang"], a["layout"]), e["text"]])
    xlsx = tmp_path / "selection.xlsx"
    wb.save(xlsx)

    ent = EnterpriseLibrary(tmp_path / "ent", create=True)
    lib = LayeredLibrary(ent, REAL)
    host = ToolsHost(lambda: lib, note="企业库（测试）")
    panel = CheckPanel(host=host)
    old_settings = library_choice.SETTINGS
    library_choice.SETTINGS = tmp_path / "settings.json"
    try:
        box = []
        host.call_in_background("place_component", {"instance": "reducer", "component_id": rid}, box.append)
        _pump_until(gui, lambda: len(box) == 1)
        _pump_until(gui, lambda: panel.layout_state.get("instances"))
        panel.recheck()
        sb = panel.swap
        sb.instance.setCurrentText("reducer")
        dlg = sb.import_dialog(lambda: SimulatedClient(simulated_response(answer)))
        assert dlg.extract() is False and "规格书文件" in dlg.status.text()
        dlg.file.setText(str(xlsx))
        dlg.actor.setText("张工")
        assert dlg.extract() is True
        _pump_until(gui, lambda: not dlg.busy)
        assert dlg.rows and dlg.save_button.isEnabled(), dlg.status.text()
        chosen = dlg.chosen()
        assert "params/rated_torque_nm" in chosen and all(t.startswith(("params/", "ports/")) for t in chosen)
        dlg.set_checked("params/rated_torque_nm", False)
        assert "params/rated_torque_nm" not in dlg.chosen()
        assert dlg.save() is True
        comp = lib.get(rid)
        assert lib.origin(rid) == "enterprise"
        written = set(dlg.written)
        assert written and "params/rated_torque_nm" not in written
        tgt = min(t for t in written if t.startswith("params/"))
        pv = comp["params"][tgt.split("/")[1]]
        assert pv["method"] == "extracted" and pv["reviewed"] and "确认人：张工" in pv["source"]["note"]
        assert comp["params"]["rated_torque_nm"] == REAL.get(rid)["params"]["rated_torque_nm"]  # 未勾选的不变
        assert panel.recheck() is not None
    finally:
        library_choice.SETTINGS = old_settings
        panel.close()
        host.tools.close()


@pytest.mark.freecad
def test_new_part_wizard_creates_selectable_part(gui, tmp_path):
    """M9 第四步：新建零件向导——Excel 规格书 → 模拟 AI 抽取 → 补录一项 → 生成零件存入企业库 → 放入布局、出 BOM。"""
    from openpyxl import Workbook

    from engine.export import bom_rows
    from freecad_addon.core import library_choice
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.import_dialog import NewPartDialog
    from ingest.llm_simulate import SimulatedClient, simulated_response
    from ingest.synthetic import datasheets, row_label
    from kb.enterprise import EnterpriseLibrary
    from kb.library import LayeredLibrary

    sheet = next(s for s in datasheets(0, ["reducer"]) if s.answer["layout"] == "two_col")
    a = sheet.answer
    wb = Workbook()
    wb.remove(wb.active)
    for page in sorted({e["page"] for e in a["fields"]}):
        ws = wb.create_sheet(f"P{page}")
        ws.append([a["title"]])
        for e in a["fields"]:
            if e["page"] == page:
                ws.append([row_label(e, a["lang"], a["layout"]), e["text"]])
    xlsx = tmp_path / "new.xlsx"
    wb.save(xlsx)

    ent = EnterpriseLibrary(tmp_path / "ent", create=True)
    lib = LayeredLibrary(ent, REAL)
    host = ToolsHost(lambda: lib, note="企业库（测试）")
    old_settings = library_choice.SETTINGS
    library_choice.SETTINGS = tmp_path / "settings.json"
    try:
        dlg = NewPartDialog(lib, lambda: SimulatedClient(simulated_response(a)))
        dlg.category.setCurrentIndex(dlg.category.findData("reducer"))
        assert dlg.add_manual() is False and "先导入规格书" in dlg.status.text()
        dlg.file.setText(str(xlsx))
        dlg.actor.setText("张工")
        assert dlg.extract() is True
        _pump_until(gui, lambda: not dlg.busy)
        assert dlg.rows and all(r.writable for r in dlg.rows), dlg.status.text()
        assert dlg.vendor.text() and dlg.model.text()  # 由规格书预填
        for r in dlg.rows:
            dlg.set_checked(r.target, True)
        # 补录一项 AI 没抽到的值（须写页码与原文）
        got = {r.target for r in dlg.rows}
        extra = next(r for r in dlg.m_rows if r.target.startswith("params/") and r.kind == "number"
                     and not r.enum and r.target not in got)
        dlg.m_field.setCurrentIndex(dlg.m_field.findData(extra.target))
        dlg.m_value.setText("1.5")
        assert dlg.add_manual() is False  # 缺页码、原文
        dlg.m_page.setValue(1)
        dlg.m_quote.setText("printed 1.5")
        assert dlg.add_manual() is True and extra.target in dlg.manual
        assert dlg.save() is True, dlg.status.text()
        cid = dlg.saved["id"]
        assert lib.origin(cid) == "enterprise" and cid in {c["id"] for c in lib.all("reducer")}
        assert lib.get(cid)["params"][extra.target.split("/")[1]]["value"] == 1.5
        box = []
        host.call_in_background("place_component", {"instance": "reducer", "component_id": cid}, box.append)
        _pump_until(gui, lambda: len(box) == 1)
        system = {"id": "s", "components": [{"instance": "reducer", "component": cid}], "connections": []}
        assert bom_rows(system, lib.get)[0]["component_id"] == cid
    finally:
        library_choice.SETTINGS = old_settings
        host.tools.close()


@pytest.mark.freecad
def test_analysis_list_dialog(gui, monkeypatch):
    """ADR-0056：分析模块一览列出各模块的可用状态。"""
    import types

    import analysis
    from analysis.common import result
    from freecad_addon.gui.analysis_list import AnalysisListDialog

    fake = types.ModuleType("fake")
    fake.MODULE = {"id": "demo", "name": "演示模块", "python": ["no_such_pkg_xyz"], "install": "pip install demo"}
    fake.run = lambda setup: result.make("demo", "1", setup, {})
    monkeypatch.setattr(analysis, "MODULE_PATHS", ("x",))
    monkeypatch.setattr(analysis, "_load", lambda p: fake)
    dlg = AnalysisListDialog()
    assert dlg.table.rowCount() == 1
    assert dlg.table.item(0, 0).text() == "演示模块" and "no_such_pkg_xyz" in dlg.table.item(0, 1).text()
    assert dlg.table.item(0, 2).text() == "pip install demo"


@pytest.mark.freecad
def test_mbd_panel_computes_and_sends_to_selection(gui):
    """M10 第二步：多体动力学窗口——填机械臂、计算、看关节力矩表，送去选型窗口。"""
    pytest.importorskip("mujoco")
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.mbd_panel import MbdPanel
    from freecad_addon.gui.selection_panel import SelectionPanel

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    sel = SelectionPanel(host=host)
    panel = MbdPanel(selection=lambda: sel, host=host)
    try:
        assert panel.compute() is False and "请填写" in panel.status.text()  # 质量不估：没填不算
        for key, text in {"base_height_mm": "160", "l1_mm": "300", "m1_kg": "3", "l2_mm": "250", "m2_kg": "1.2",
                          "elbow_kg": "1", "payload_kg": "1.5", "j1_deg": "90", "j2_deg": "30", "move_s": "1.2",
                          "duration_s": "1.5"}.items():
            panel.inputs[key].setText(text)
        assert panel.compute() is True
        _pump_until(gui, lambda: not panel.busy)
        assert panel.result and panel.result["status"] == "ok", panel.status.text()
        assert panel.table.rowCount() == 3 and panel.joint.currentText() == "j2"  # 最吃力的关节
        assert panel.send_to_selection() is True
        req, err = sel.requirement()
        assert err is None and req["output_torque_peak_nm"] > req["output_torque_cont_nm"] > 0
        assert req["load_inertia_kgm2"] > 0  # 表单外一并带入
        assert "多体动力学" in sel.parse_note.text()
        # 机构
        panel.model.setCurrentIndex(panel.model.findData("C-LNK-4BAR"))
        assert panel.compute() is True
        _pump_until(gui, lambda: not panel.busy)
        assert panel.table.rowCount() == 1 and panel.joint.currentText() == "crank"
    finally:
        panel.close()
        sel.close()
        host.tools.close()


@pytest.mark.freecad
def test_mbd_panel_runs_a_pick_and_place_cycle(gui):
    """ADR-0340：起始姿态 → 目标 → 停 → 返回 → 停。小臂关节的扭矩、转速、受力等于 joint_loads 直接算的；停顿时的扭矩等于手算"""
    pytest.importorskip("mujoco")
    import math

    import numpy as np

    from analysis.shaft import joint_loads as J
    from freecad_addon.gui.mbd_panel import MbdPanel

    panel = MbdPanel(host=object())
    try:
        for key, text in {"l1_mm": "425", "m1_kg": "8.393", "l2_mm": "392.25", "m2_kg": "2.275", "payload_kg": "6.626", "j2_start_deg": "20",
                          "j3_start_deg": "-34", "j2_deg": "54", "j3_deg": "-75", "move_s": "1", "dwell_s": "0.5"}.items():
            panel.inputs[key].setText(text)
        panel.there_and_back.setChecked(True)
        assert not panel.inputs["duration_s"].isEnabled() and panel.setup()["duration_s"] == 3.0
        assert panel.compute() is True
        _pump_until(gui, lambda: not panel.busy)
        assert panel.result and panel.result["status"] == "ok", panel.status.text()
        row = next(r for r in range(3) if panel.table.item(r, 0).text() == "j3")
        shown = [float(panel.table.item(row, c).text().split()[0]) for c in (1, 2, 3, 5)]
        arm = {"base_height_mm": 0.0, "links": [{"length_mm": 425, "mass_kg": 8.393}, {"length_mm": 392.25, "mass_kg": 2.275}], "payload_kg": 6.626}
        a, b = (J._move(arm, p, q, 1.0, 0.5, 200.0) for p, q in (({"j2": 20, "j3": -34}, {"j2": 54, "j3": -75}), ({"j2": 54, "j3": -75}, {"j2": 20, "j3": -34})))
        both = {k: np.concatenate([a[k], b[k]]) for k in ("drive.j3", "qd.j3", "rf.link2.abs")}
        want = [np.abs(both["drive.j3"]).max(), np.sqrt((both["drive.j3"] ** 2).mean()), np.abs(both["qd.j3"]).max() * 30 / math.pi, both["rf.link2.abs"].max()]
        assert shown == pytest.approx(want, rel=0.01)
        s = panel.result["data"]["series"]
        for t, angle in ((1.25, 54 - 75), (2.75, 20 - 34)):                      # 停着：小臂自重在中点、负载在末端
            k = min(range(len(s["t_s"])), key=lambda i: abs(s["t_s"][i] - t))
            hand = 9.81 * (2.275 * 0.39225 / 2 + 6.626 * 0.39225) * math.cos(math.radians(angle))
            assert abs(s["j3"]["drive"][k]) == pytest.approx(hand, rel=2e-3)
        req = panel.requirement() if panel.joint.currentText() == "j3" else (panel.joint.setCurrentText("j3"), panel.requirement())[1]
        assert req["output_torque_cont_nm"] == pytest.approx(want[1], rel=0.01)
        panel.inputs["dwell_s"].setText("-1")
        assert panel.compute() is False and "负数" in panel.status.text()
    finally:
        panel.close()


@pytest.mark.freecad
def test_fatigue_panel_uses_fem_result(gui, tmp_path):
    """M10 第三步的疲劳，ADR-0096 第 1 步改：强度在 FEM 工作台里算（Ø35 轴、一端固定、另一端扭矩 350 N·m），
    疲劳的参考应力取自这次“计算并核查”的结果（可信度通过）；窗口里不再有强度、固有频率。"""
    pytest.importorskip("gmsh")
    import FreeCAD

    from analysis.common.solvers import find_ccx
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_flow as F
    from freecad_addon.gui.fea_panel import FeaPanel
    from tests.test_fc_fem_flow import _shaft_study

    if find_ccx() is None:
        pytest.skip("没有 CalculiX")
    doc = FreeCAD.newDocument("FeaTest")
    try:
        doc.saveAs(str(tmp_path / "fat.FCStd"))
        an = B.study_to_fem(doc, _shaft_study(tmp_path), base_dir=tmp_path)
        panel = FeaPanel(mbd_result=lambda: {"data": {"series": {"j2": {"drive": [0, 100, 350, 200, 0]}}}},
                         fem_analysis=lambda: an)
        assert panel.windowTitle() == "热分析 · 疲劳"
        assert panel.kind.findData("static") == -1 and panel.kind.findData("modal") == -1   # 强度、固有频率已退役
        panel.surface.setText("0.92")
        panel.size.setText("0.85")
        assert panel.compute_fatigue() is False and "计算并核查" in panel.fatigue_label.text()   # 还没算
        study, wd = F.prepare_run(an)
        res = F.compute(study, wd)
        assert res["status"] == "ok", res.get("messages")
        F.finish_run(an, res, wd)
        assert panel.load_ref()["stress_ref_mpa"] == pytest.approx(72.0, rel=0.05)   # √3 · 16T / πd³
        assert panel.fatigue_ref["load_ref"] == 350
        panel.surface.setText("")
        assert panel.compute_fatigue() is False and "β" in panel.fatigue_label.text()  # 不给缺省值
        panel.surface.setText("0.92")
        panel.series_kind.setCurrentIndex(panel.series_kind.findData("mbd"))
        panel.mbd_joint.setText("j2")
        assert panel.compute_fatigue() is True and panel.fatigue["data"]["cycles_per_block"] >= 1
        assert "参考应力" in panel.fatigue_label.text() and "45-QT" in panel.fatigue_label.text()
        panel.close()
    finally:
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_fea_panel_thermal(gui):
    """M10 第四步：有限元窗口的温度场——一端定温、另一端发热，热平衡与公式一致，按温度着色。"""
    pytest.importorskip("gmsh")
    import FreeCAD
    import Part

    from analysis.common.solvers import find_ccx
    from freecad_addon.gui.fea_panel import FeaPanel

    if find_ccx() is None:
        pytest.skip("没有 CalculiX")
    doc = FreeCAD.newDocument("ThermTest")
    try:
        obj = doc.addObject("Part::Feature", "Wall")
        obj.Shape = Part.makeBox(100, 20, 20)
        doc.recompute()
        panel = FeaPanel()
        assert panel.set_part(obj)
        end0 = next(f"Face{i + 1}" for i, f in enumerate(obj.Shape.Faces) if abs(f.CenterOfMass.x) < 1e-6)
        end1 = next(f"Face{i + 1}" for i, f in enumerate(obj.Shape.Faces) if abs(f.CenterOfMass.x - 100) < 1e-6)
        panel.kind.setCurrentIndex(panel.kind.findData("thermal"))
        panel.material.setCurrentIndex(panel.material.findData("45-QT"))
        assert panel.add_load("temperature", panel.face_ids([end0]), "20")
        assert panel.add_load("heat_flux", panel.face_ids([end1]), "10")
        assert panel.add_load("convection", panel.face_ids([end1]), "abc") is False  # 对流写 h, 环境温度
        panel.mesh.setText("5")
        assert panel.compute() is True
        _pump_until(gui, lambda: not panel.busy, timeout=300)
        assert panel.result and panel.result["status"] == "ok", panel.status.text()
        assert panel.result["data"]["t_max_c"] == pytest.approx(70.2, rel=0.01)
        assert "℃" in panel.summary.text() and panel.node is not None
        panel.close()
    finally:
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_optimize_dialog_makes_shaft(gui):
    """M10 第四步：设计优化对话框——两段直径寻优，满足安全系数，生成最优的轴到 FreeCAD。"""
    pytest.importorskip("optuna")
    import FreeCAD

    from analysis.common.solvers import find_ccx
    from freecad_addon.gui.optimize_dialog import OptimizeDialog, parse_groups, parse_segments

    if find_ccx() is None:
        pytest.skip("没有 CalculiX")
    assert parse_segments("30x40, 35×12") == [[30, 40], [35, 12]] and parse_groups("0+4, 2") == [[0, 4], [2]]
    dlg = OptimizeDialog()
    assert dlg.start() is False  # 没填不算
    dlg.segments.setText("30x40, 40x60, 30x30")
    dlg.torque.setText("350")
    dlg.groups.setText("0+2")
    dlg.low.setText("26")
    dlg.high.setText("33")
    dlg.material.setCurrentIndex(dlg.material.findData("45-QT"))
    dlg.trials.setValue(6)
    assert dlg.start() is True
    _pump_until(gui, lambda: not dlg.busy, timeout=600)
    assert dlg.result and dlg.result["status"] == "ok", dlg.status.text()
    assert dlg.table.rowCount() >= 2 and dlg.make_button.isEnabled()
    doc = FreeCAD.newDocument("OptTest")
    try:
        obj = dlg.make_shaft()
        assert obj is not None and obj.Shape.isValid() and abs(obj.Shape.BoundBox.ZLength - 130) < 1e-6
    finally:
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_topo_dialog_makes_plate(gui):
    """M11 第一步：拓扑优化对话框——悬臂算例 → 密度图 → 板件生成到 FreeCAD，体积与轮廓面积 × 板厚一致。"""
    import FreeCAD

    from freecad_addon.gui.topo_dialog import TopoDialog

    dlg = TopoDialog()
    dlg.preset.setCurrentIndex(dlg.preset.findData("cantilever"))
    assert (dlg.nelx.value(), dlg.nely.value()) == (64, 32)
    dlg.nelx.setValue(32)
    dlg.nely.setValue(16)
    dlg.length.setText("64")
    dlg.thickness.setText("abc")
    assert dlg.start() is False
    dlg.thickness.setText("4")
    assert dlg.start() is True
    _pump_until(gui, lambda: not dlg.busy, timeout=120)
    assert dlg.result and dlg.result["status"] == "ok", dlg.status.text()
    assert dlg.image.pixmap() is not None and dlg.make_button.isEnabled()
    doc = FreeCAD.newDocument("TopoTest")
    try:
        obj = dlg.make_plate()
        assert obj is not None and obj.Shape.isValid()
        assert abs(obj.Shape.Volume - dlg.result["data"]["volume_mm3"]) < 1e-3 * dlg.result["data"]["volume_mm3"]
        assert abs(obj.Shape.BoundBox.ZLength - 4) < 1e-9
    finally:
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_cam_dialog(gui, tmp_path):
    """M11 第二步：数控编程对话框——车削生成两个程序并保存；铣削特征；打开程序文件检查。"""
    from freecad_addon.gui.cam_dialog import CamDialog

    dlg = CamDialog()
    assert dlg.turn_machine.count() >= 1 and dlg.mill_machine.count() >= 1 and dlg.kienzle.count() > 10
    dlg.tabs.setCurrentIndex(0)
    dlg.segments.setText("一段")
    assert dlg.start() is False
    dlg.segments.setText("30x40, 40x60, 30x30")
    dlg.kienzle.setCurrentIndex(dlg.kienzle.findData("C45E"))
    assert dlg.start() is True
    _pump_until(gui, lambda: not dlg.busy, timeout=120)
    # ADR-0161 A6：示例车床没写最大切削进给；P1 包 C：也没写主轴最大扭矩 → 结论待确认，且只有这两条
    assert dlg.result and dlg.result["data"]["verdict"] == "unknown", dlg.status.text()
    assert all([c["text"] for c in p["checks"]] == ["机床文件没有最大切削进给：进给只与 示例数控车床（虚构） 的快移速度比过，切削进给上限没查",
                                                    "主轴扭矩待确认：示例数控车床（虚构） 的机床文件没写主轴最大扭矩"]
               for p in dlg.result["data"]["programs"]), dlg.status.text()
    assert "O1001" in dlg.gcode.toPlainText() and dlg.save_button.isEnabled()
    saved = dlg.save(str(tmp_path))
    assert [Path(p).name for p in saved] == ["O1001.nc", "O1002.nc"]
    dlg.tabs.setCurrentIndex(1)
    dlg.box.setText("0 0 60 40")
    dlg.features.setPlainText("型腔 10 10 50 30 0 3")
    assert dlg.start() is True
    _pump_until(gui, lambda: not dlg.busy, timeout=120)
    assert dlg.result["data"]["verdict"] == "warn"  # 尖角型腔转角留料
    assert dlg.open_file(saved[0]) and dlg.tabs.currentIndex() == 2
    dlg.check_machine.setCurrentIndex(dlg.check_machine.findData("EX-LATHE"))
    assert dlg.start() is True
    _pump_until(gui, lambda: not dlg.busy, timeout=120)
    assert dlg.result["data"]["mode"] == "check" and dlg.result["data"]["total_time_s"] > 0
    assert not dlg.save_button.isEnabled()


@pytest.mark.freecad
def test_cfd_dialog(gui):
    """M11 第三步：流体分析窗口——没装 OpenFOAM 时说明安装方法；装了时方块进虚拟风洞，按散热系数着色。"""
    pytest.importorskip("gmsh")
    import FreeCAD
    import Part

    import analysis
    from freecad_addon.gui.cfd_dialog import CfdDialog

    dlg = CfdDialog()
    st = next(m for m in analysis.modules() if m["id"] == "cfd")
    if not st["available"]:
        assert not dlg.run_button.isEnabled() and "OpenFOAM" in dlg.status.text() and dlg.compute() is False
        return
    doc = FreeCAD.newDocument("CfdTest")
    try:
        obj = doc.addObject("Part::Feature", "Block")
        obj.Shape = Part.makeBox(100, 40, 20)
        doc.recompute()
        assert dlg.compute() is False  # 没选零件
        assert dlg.set_part(obj) and len(dlg.faces) == 6
        dlg.velocity.setText("2")
        dlg.heat.setChecked(True)
        dlg.wall_t.setText("60")
        dlg.cells.setValue(20000)
        dlg.level.setValue(1)
        dlg.iterations.setValue(300)
        assert dlg.compute() is True
        _pump_until(gui, lambda: not dlg.busy, timeout=600)
        assert dlg.result and dlg.result["status"] == "ok", dlg.status.text()
        assert dlg.result["data"]["heat_w"] > 0 and dlg.table.rowCount() == 6
        vals = dlg.face_values("h_w_m2k")
        assert len(vals) == 6 and all(v is not None for v in vals)
        assert len(obj.ViewObject.DiffuseColor) == 6
    finally:
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_twin_panel(gui, tmp_path):
    """M10 第五步：数字孪生窗口——布局中的减速器 + 运行记录 CSV → 已用寿命、剩余、假如；缺参数时待确认。"""
    import copy

    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.twin_panel import TwinPanel
    from kb.library import LayeredLibrary

    rid = "reducer.harmonic-drive-llc.csf-25-100-2uh"

    class Top:  # 测试数据：在 CSF-25 上加额定寿命等（不进零件库）
        def __init__(self):
            c = copy.deepcopy(REAL.get(rid))
            src = {"doc": "src-ent-test", "page": 1, "note": "测试数据"}
            c["params"]["rated_life_h"] = {"value": 7000, "condition": "L10", "source": src, "method": "manual",
                                           "confidence": 1, "reviewed": True}
            c["params"]["rated_input_speed_rpm"] = {"value": 2000, "source": src, "method": "manual", "confidence": 1,
                                                    "reviewed": True}
            self.c = c

        def get(self, cid):
            return self.c if cid == rid else None

        def all(self, category=None):
            return [self.c] if category in (None, "reducer") else []

    class Bare(Top):  # 缺参数的情形：去掉额定寿命（零件库里的 CSF-25 已按样本补齐，11-15，ADR-0094），保留“待确认”这条路的测试
        def __init__(self):
            super().__init__()
            for k in ("rated_life_h", "rated_input_speed_rpm"):
                self.c["params"].pop(k, None)

    csv = tmp_path / "run.csv"
    csv.write_text("instance,hours,output_torque_avg_nm,output_torque_max_nm,output_speed_rpm\n"
                   + "reducer,16,30,60,15\n" * 30, encoding="utf-8")
    for lib, expect in ((LayeredLibrary(Top(), REAL), "正常"), (REAL, "正常"), (Bare(), "待确认")):
        host = ToolsHost(lambda lib=lib: lib, note="测试")
        panel = TwinPanel(host=host)
        try:
            assert panel.compute() is False and "没有减速器" in panel.status.text()
            box = []
            host.call_in_background("place_component", {"instance": "reducer", "component_id": rid}, box.append)
            _pump_until(gui, lambda box=box: len(box) == 1)
            assert panel.load_csv(str(csv)) and len(panel.records) == 30
            panel.load_factor.setText("0.8")
            assert panel.compute() is True
            assert panel.table.rowCount() == 1 and panel.table.item(0, 2).text() == expect
            if expect == "正常":
                p = panel.result["data"]["parts"][0]
                assert p["used_ratio"] > 0 and panel.result["data"]["whatif"]["parts"][0]["remaining_h"] > p["remaining_h"]
            else:
                assert "补数据" in panel.status.text()
        finally:
            panel.close()
            host.tools.close()


@pytest.mark.freecad
def test_publish_dialog_to_factory(gui, tmp_path):
    """M10 第 6c 项：发布到工厂——当前布局 → 本机假工厂（用工厂的 cad_link 检查内容）→ 第 1 版。"""
    import importlib.util
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from freecad_addon.core import library_choice
    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.publish_dialog import PublishDialog

    spec = importlib.util.spec_from_file_location("cad_link", ROOT / "factory" / "digital" / "hub" / "cad_link.py")
    cad = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cad)
    got = []

    class Hub(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/api/login":
                out = {"token": "tok"}
            elif self.path == "/api/files":
                out = {"url": "/api/files/s", "sha256": "s", "size": len(raw)}
            else:
                body = json.loads(raw)
                cad.validate(body)
                got.append(body)
                out = {"code": body["code"], "revision": len(got), "name": body["name"]}
            b = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    srv = HTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = ToolsHost(lambda: REAL, note="测试")
    panel = CheckPanel(host=host)
    old = library_choice.SETTINGS
    library_choice.SETTINGS = tmp_path / "settings.json"
    try:
        dlg = PublishDialog(host, panel)
        dlg.name.setText("第 2 关节")
        dlg.author.setText("张工")
        assert dlg.publish() is False and "没有零件" in dlg.status.text()
        box = []
        for n, (inst, cid) in enumerate((("motor", "servo_motor.yaskawa-electric-corporation.sgm7j-02a-6"),
                                         ("reducer", "reducer.harmonic-drive-llc.csf-25-100-2uh")), start=1):
            host.call_in_background("place_component", {"instance": inst, "component_id": cid}, box.append)
            _pump_until(gui, lambda n=n: len(box) == n)
        dlg.url.setText(f"http://127.0.0.1:{srv.server_port}")
        assert dlg.publish() is True
        _pump_until(gui, lambda: not dlg.busy)
        assert dlg.result == {"code": dlg.code.text(), "revision": 1, "name": "第 2 关节"}, dlg.status.text()
        body = got[0]
        assert len(body["bom"]) == 2 and body["files"] and body["files"][0]["name"] == "layout.step"
        assert library_choice.read_settings(tmp_path / "settings.json")["factory_url"].startswith("http://127.0.0.1")
    finally:
        library_choice.SETTINGS = old
        srv.shutdown()
        panel.close()
        host.tools.close()


@pytest.mark.freecad
def test_fea_ui_in_english(gui, tmp_path, monkeypatch):
    """问渠有限元的界面（ADR-0096 第 3 步）：FreeCAD 设成英文（这里用 FAP_LANG）时，三个按钮、热分析 · 疲劳窗口、提示都是英文"""
    import FreeCAD

    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.gui import fem_commands as C
    from freecad_addon.gui.fea_panel import FeaPanel
    from tests.test_fc_fem_flow import _shaft_study

    monkeypatch.setenv("FAP_LANG", "en")
    assert C.FemDraftCommand().GetResources()["MenuText"] == "Draft from one sentence (AI)"
    assert C.FemRunCommand().GetResources()["MenuText"] == "Compute and check (parts library)"
    assert C.FemReportCommand().GetResources()["MenuText"] == "Report (parts library)"
    doc = FreeCAD.newDocument("FeaEn")
    try:
        doc.saveAs(str(tmp_path / "en.FCStd"))
        an = B.study_to_fem(doc, _shaft_study(tmp_path), base_dir=tmp_path)
        assert an.Label == "FEA: shaft"
        panel = FeaPanel(fem_analysis=lambda: an)
        assert panel.windowTitle() == "Thermal · fatigue"
        assert panel.compute_fatigue() is False
        assert panel.fatigue_label.text() == 'No results yet: click "Compute and check" first'
        panel.close()
    finally:
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_completeness_in_browser(gui, tmp_path):
    """选中组件时详情里列缺的数据；“完整度报告…”导出 Excel（ADR-0099 41.3）"""
    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.host import ToolsHost

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    dock = LibraryBrowser(host=host)
    try:
        assert dock.select_node("reducer")
        dock.text.setText("csf 14 100")
        dock.table.selectRow(0)
        html = dock.detail.toHtml()
        assert "缺的数据" in html and "C3" in html and "外形尺寸图" in html
        out = dock.export_report(str(tmp_path / "r.xlsx"))
        assert Path(out).is_file() and "完整度报告" in dock.status.text()
    finally:
        dock.close()


@pytest.mark.freecad
def test_generate_structural_part_from_the_tree(gui):
    """ADR-0142 第 2 步：结构件节点显示“按尺寸生成”；对话框按执行器填好，生成的 U 型支架放进文档，实体带孔"""
    import FreeCAD
    from PySide import QtGui

    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.structural_dialog import StructuralDialog

    xm = "smart_actuator.robotis.xm540-w270"
    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    dock = LibraryBrowser(host=host)
    try:
        assert not dock.generate_button.isVisible() or dock.generator_kind() is None
        assert dock.select_node("st_u_bracket") and dock.generator_kind() == "u_bracket"
        assert not dock.generate_button.isHidden()
        item = dock.tree.currentItem()
        assert "按尺寸生成" in item.text(0) and "按尺寸生成" in item.parent().text(0)   # 上级“连杆、支架、法兰”也不算“还没有”
        top = item.parent().parent()                                                    # “结构件”：还有空的转接件、紧固件
        assert "还没有" not in top.text(0) and top.foreground(0).color() != dock.tree.palette().color(
            QtGui.QPalette.Disabled, QtGui.QPalette.Text)
        assert top.isExpanded() and item.parent().isExpanded()                          # 默认展开，不用找
        lay = dock.widget().widget().layout()                                                    # 按钮在详情上面，底部控制台挡不住
        assert lay.indexOf(dock.detail) == lay.count() - 1 and lay.indexOf(dock.table) < lay.indexOf(dock.status)
        dlg = StructuralDialog("u_bracket", REAL.all())
        dlg.actuator.setCurrentIndex(dlg.actuator.findData(xm))
        assert not dlg.dims["inner_width_mm"].isEnabled() and dlg.dims["inner_width_mm"].text() == "49"
        assert dlg.groups["side_a"].isHidden() and not dlg.copied.isHidden() and "output_flange" in dlg.copied.text()
        dlg.actuator.setCurrentIndex(0)                                                 # 换回自己填：内距还原
        assert dlg.dims["inner_width_mm"].text() == "50" and not dlg.groups["side_a"].isHidden()
        dlg.actuator.setCurrentIndex(dlg.actuator.findData(xm))
        dlg.groups["base"].set_value("mate", mate=f"{xm}.mount_bottom")
        args = dlg.build_args()
        assert args["for_actuator"] == xm and "side_a" not in args["holes"]
        assert dock.generate(args) == "bracket"
        _pump_until(gui, lambda: "已生成" in dock.status.text() or "没有生成" in dock.status.text())
        assert "已生成并放入 bracket" in dock.status.text(), dock.status.text()
        doc = FreeCAD.getDocument("FapLayout")
        obj = next(o for o in doc.Objects if getattr(o, "FapInstance", None) == "bracket"       # 零件本身（组、接口标记不算）
                   and getattr(o, "FapComponent", None))
        assert obj.Shape.BoundBox.XLength == pytest.approx(55.0, abs=1e-6)            # 内距 49 + 2 × 板厚 3
        cid = next(i["component"] for i in host.layout["instances"] if i["instance"] == "bracket")
        assert host.lookup(cid)["params"]["inner_width_mm"]["value"] == 49.0           # 存方案时找得到生成件
        # 尺寸不合格：给出原因，不生成
        bad = dict(args, dimensions=dict(args["dimensions"], width_mm=20))
        dock.generate(bad)
        _pump_until(gui, lambda: "没有生成" in dock.status.text())
        assert "离板边不到 3 mm" in dock.status.text()
    finally:
        dock.close()
        dock.deleteLater()


@pytest.mark.freecad
def test_attach_to_selected_port_and_turn_joint(gui):
    """ADR-0142 第 3 步：选中接口标记 → “接到选中的接口”；生成的 U 型支架接上后惰轮侧自动连上；
    “关节”窗口拖滑块，3D 视图里零件跟着转；拖到接口标记上松手同样接上"""
    import FreeCAD
    import FreeCADGui
    from PySide import QtCore, QtGui

    from freecad_addon.gui import view_drop
    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.joint_panel import JointPanel

    xm = "smart_actuator.robotis.xm540-w270"
    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    dock, joints = LibraryBrowser(host=host), JointPanel(host=host)
    try:
        dock.drop(xm, None)                                                              # 拖到空白处：只放进文档
        _pump_until(gui, lambda: "已放入" in dock.status.text() or "没有放入" in dock.status.text())
        assert "已放入 j1" in dock.status.text(), dock.status.text()
        assert dock.attach_selected() is False and "选一个零件" in dock.status.text()     # 没选零件、没选接口
        dock.text.setText("xm540-w270")
        dock.select_node("components")
        dock.table.selectRow(0)
        assert dock.selected().id == xm
        # 按尺寸生成支架时 3D 视图里选着 j1.output_flange：生成后直接接上，惰轮那侧自动连上
        args = {"kind": "u_bracket", "dimensions": {"height_mm": 55, "width_mm": 32, "thickness_mm": 3},
                "holes": {"base": {"mate": f"{xm}.mount_bottom"}}, "material": "aluminum_alloy", "for_actuator": xm}
        assert dock.generate(args, "j1.output_flange") == "bracket"
        _pump_until(gui, lambda: "已生成" in dock.status.text() or "没有生成" in dock.status.text())
        assert "接在 j1.output_flange" in dock.status.text(), dock.status.text()
        conns = {frozenset((c["a"], c["b"])) for c in host.layout["connections"]}
        assert frozenset(("j1.idler_flange", "bracket.side_b")) in conns
        # 选中接口标记 → “接到选中的接口”
        doc = FreeCAD.getDocument("FapLayout")
        mark = next(o for o in doc.Objects if getattr(o, "FapPort", None) == "base" and o.FapInstance == "bracket")
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(mark)
        assert dock.selected_port() == "bracket.base"
        assert dock.attach_selected() is True
        _pump_until(gui, lambda: "已放入" in dock.status.text() or "没有放入" in dock.status.text())
        assert "已放入 j2，接在 bracket.base" in dock.status.text() and "mount_bottom" in dock.status.text()
        # “关节”窗口：j1 出现（舵盘接了支架）；转 j1，支架和 j2 跟着转，3D 视图里的位置跟着变
        _pump_until(gui, lambda: "j1" in joints.rows)
        def j2_at():                    # 同步时 3D 视图里的对象会重建，每次重新找
            d = FreeCAD.getDocument("FapLayout")
            o = next(o for o in d.Objects if getattr(o, "FapInstance", None) == "j2" and not getattr(o, "FapPort", None)
                     and hasattr(o, "Shape"))
            return FreeCAD.Vector(o.Shape.BoundBox.Center)                          # 位姿做在形状里

        before = j2_at()
        joints.set_joint("j1", 90.0)
        _pump_until(gui, lambda: "已把 j1 转到 90°" in joints.status.text() or "没有" in joints.status.text())
        assert "已把 j1 转到 90°" in joints.status.text(), joints.status.text()
        _pump_until(gui, lambda: (j2_at() - before).Length > 1.0)
        assert joints.rows["j1"].spin.value() == 90.0
        joints.zero_all()
        _pump_until(gui, lambda: (j2_at() - before).Length < 1e-6)
        assert joints.ground.currentData() == "j1"                                       # 默认基座：第一个放进来的
        # 拖到接口标记上松手：同样接上（直接调拖放过滤器，模拟松手）
        filters = dock.drop_filters
        assert filters, dock.drop_error                                                  # 布局文档的 3D 视图装上了拖放
        dock.drop(xm, "j2.output_flange")
        _pump_until(gui, lambda: "接在 j2.output_flange" in dock.status.text() or "没有放入" in dock.status.text())
        assert "已放入 j3，接在 j2.output_flange" in dock.status.text(), dock.status.text()
        md = view_drop.mime(xm)
        ev = QtGui.QDropEvent(QtCore.QPointF(2, 2), QtCore.Qt.CopyAction, md, QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
        for f in filters:
            assert f.eventFilter(f.parent(), ev) is True                                  # 落在空白处：只放进文档
        _pump_until(gui, lambda: "已放入 j4" in dock.status.text() or "没有放入" in dock.status.text())
        assert "已放入 j4（显示在 FapLayout 文档中）" in dock.status.text(), dock.status.text()
        # 接错了就删：在 3D 视图里点一下零件（或它的接口标记），“删除选中的零件”，连接一起断开
        doc = FreeCAD.getDocument("FapLayout")
        FreeCADGui.Selection.clearSelection()
        FreeCADGui.Selection.addSelection(next(o for o in doc.Objects if getattr(o, "FapInstance", None) == "j3"
                                               and getattr(o, "FapPort", None) == "mount_bottom"))
        assert dock.selected_instance() == "j3"
        n = sum(1 for c in host.layout["connections"] if c["a"].startswith("j3.") or c["b"].startswith("j3."))
        assert n >= 1
        assert dock.remove_selected() is True
        _pump_until(gui, lambda: "已删除" in dock.status.text() or "没有放入" in dock.status.text())
        assert f"已删除 j3，断开 {n} 处连接" in dock.status.text(), dock.status.text()
        assert "j3" not in {i["instance"] for i in host.layout["instances"]}
        assert not any("j3." in c["a"] or "j3." in c["b"] for c in host.layout["connections"])
    finally:
        for d in (dock, joints):
            d.close()
            d.deleteLater()
        if "FapLayout" in FreeCAD.listDocuments():
            FreeCAD.closeDocument("FapLayout")


@pytest.mark.freecad
def test_robot_templates_browse_download_and_turn(gui, tmp_path):
    """ADR-0142 第 8 节：树上整机模板按类型、厂商分；详情写来源、许可证；“下载并放入”（假的取文件函数，不联网），
    “关节”窗口出现模板关节，拖滑块连杆跟着转；URDF 模型只能浏览"""
    pytest.importorskip("mujoco")
    import FreeCAD

    from freecad_addon.fc import template_doc
    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.joint_panel import JointPanel
    from tests.test_templates import TWO_LINK

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    dock, joints = LibraryBrowser(host=host), JointPanel(host=host)
    doc = FreeCAD.newDocument("TplGui")
    try:
        assert dock.select_node("arm_cobot/Universal Robots")
        assert dock.table.rowCount() == 2 and "2 台整机模板" in dock.status.text()
        dock.table.selectRow([dock.table.item(i, 1).text() for i in range(2)].index("Universal Robots UR5e 机械臂"))
        t = dock.selected_template()
        assert t["id"] == "tpl_b_arm_ur5e"
        assert "BSD-3-Clause" in dock.detail.toPlainText() and t["source"]["commit"] in dock.detail.toPlainText()
        assert dock.place_button.text() == "下载并放入" and dock.place_button.isEnabled()
        assert not dock.attach_button.isEnabled()
        # URDF 模型：只能浏览
        assert dock.select_node("quadruped/Unitree Robotics")
        rows = [dock.table.item(i, 1).text() for i in range(dock.table.rowCount())]
        dock.table.selectRow(next(i for i, r in enumerate(rows) if "Aliengo" in r))
        assert not dock.place_button.isEnabled() and "URDF" in dock.detail.toPlainText()
        # 下载并放入：假的取文件函数
        fake = {**t, "name_en": "Two link", "name": "两连杆",
                "source": {**t["source"], "model_path": "two_link/two.xml"}}
        got = []

        def fetch(url):
            got.append(url)
            if url.endswith("two_link/two.xml"):
                return TWO_LINK.encode()
            raise OSError("404")

        assert dock.place_template(fake, confirm=False, fetch=fetch, root=tmp_path)
        _pump_until(gui, lambda: "已放入" in dock.status.text() or "没有放入" in dock.status.text())
        assert "已放入 两连杆（2 个关节" in dock.status.text(), dock.status.text()
        assert all(t["source"]["commit"] in u for u in got)
        # “关节”窗口：模板关节
        assert not joints.tpl_box.isHidden() and set(joints.tpl_rows) == {"j1", "j2"}
        assert joints.tpl_rows["j1"].slider.minimum() == -90 and joints.tpl_rows["j1"].slider.maximum() == 90
        key, _ = joints.current_template()
        link2 = template_doc.links(FreeCAD.getDocument(key[0]), key[1])["link2"]
        joints.set_template_joint("j2", 0.0)
        joints.set_template_joint("j1", 90.0)
        assert tuple(link2.Placement.Base) == pytest.approx((0.0, 200.0, 20.0), abs=1e-6)
        assert "已把模板关节 j1 转到 90.0°" in joints.status.text()
        joints.template_rest()
        assert joints.tpl_rows["j1"].spin.value() == pytest.approx(28.6, abs=0.1)
    finally:
        for d in (dock, joints):
            d.close()
            d.deleteLater()
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_template_joint_swap_verdict_follows_the_actuator(gui, tmp_path):
    """ADR-0142 第 9 节：模板关节“换件”，结论跟着换上的模组变；转关节后按新姿态重判；换回原样"""
    pytest.importorskip("mujoco")
    import FreeCAD

    from freecad_addon.core.template_model import TemplateModel
    from freecad_addon.fc import template_doc
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.joint_panel import JointPanel
    from freecad_addon.gui.template_swap import SwapDialog, actuators
    from tests.test_template_load import ARM2, SHOULDER

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    joints = JointPanel(host=host)
    p = tmp_path / "arm2.xml"
    p.write_text(ARM2, encoding="utf-8")
    model = TemplateModel(p)
    doc = FreeCAD.newDocument("TplSwapGui")
    try:
        g = template_doc.place(model, "Arm2", doc)
        joints.refresh_templates((doc.Name, g))
        assert set(joints.tpl_swap_buttons) == {"shoulder", "elbow"}
        joints.set_template_joint("shoulder", 0.0)
        # 对话框：列出库里全部关节模组，当场判
        dlg = SwapDialog(model, "shoulder", REAL.all())
        assert dlg.table.rowCount() == len(actuators(REAL.all())) >= 30
        assert f"{SHOULDER:.3g}" in dlg.need_label.text()
        dlg.select("smart_actuator.robotis.xm430-w350")
        assert "S1 不通过" in dlg.detail.text() and "开源模型" in dlg.detail.text()
        verdicts = {dlg.comps[i]["id"]: dlg.table.item(i, 3).text() for i in range(dlg.table.rowCount())}
        assert verdicts["smart_actuator.robotis.xm430-w350"] == "不通过"
        assert verdicts["smart_actuator.robotis.xm540-w270"] == "待确认"
        dlg.deleteLater()
        # 换上：堵转 4.1 N·m < 5.2 × 1.2 → 不通过
        r = joints.swap_joint("shoulder", "smart_actuator.robotis.xm430-w350")
        assert r["overall"] == "fail" and "换成 XM430-W350：不通过" in joints.tpl_verdicts["shoulder"].text()
        assert "3D 里不放" in joints.status.text()                   # 库里没登记 XM430 输出端口位置：不编
        assert not [x for x in doc.Objects if getattr(x, "FapJoint", None)]
        assert not joints.tpl_verdicts["shoulder"].isHidden()
        # 换成 XM540-W270：峰值通过，连续额定厂商没给 → 待确认
        r = joints.swap_joint("shoulder", "smart_actuator.robotis.xm540-w270")
        assert r["overall"] == "unknown" and next(c for c in r["checks"] if c["check"] == "S1")["status"] == "pass"
        assert "待确认" in joints.tpl_verdicts["shoulder"].text()
        assert template_doc.swaps(doc, g) == {"shoulder": "smart_actuator.robotis.xm540-w270"}
        assert len([x for x in doc.Objects if getattr(x, "FapJoint", None)]) == 1    # XM540 有输出端口位置：放进 3D
        # 末端负载 3 kg：峰值 5.2 + 9.81 × 3 × 0.45 ≈ 18.4 N·m，乘 1.2 超过 10.6 → 不通过
        r = joints.swap_joint("shoulder", "smart_actuator.robotis.xm540-w270", payload_kg=3.0)
        assert r["overall"] == "fail"
        # 转关节：连续需求按新姿态重判
        before = template_doc.record(doc, g, "shoulder")["result"]["need"]["cont_nm"]
        joints.set_template_joint("shoulder", -90.0)
        after = template_doc.record(doc, g, "shoulder")["result"]["need"]["cont_nm"]
        assert before > after
        assert joints.unswap_joint("shoulder") and joints.tpl_verdicts["shoulder"].isHidden()
        assert "已换回原样" in joints.status.text()
    finally:
        joints.close()
        joints.deleteLater()
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_template_joint_takes_a_motor_reducer_set(gui, tmp_path):
    """ADR-0142 第 11 节：换件窗口第二页推荐电机 + 减速器组合（没有一项不通过的，最多 10 组），也能自己挑；
    换上后关节窗口这一行显示两个型号和结论，3D 里放一体的外壳；转关节重判；再开窗口停在第二页、选着这一组"""
    pytest.importorskip("mujoco")
    import FreeCAD

    from freecad_addon.core import template_combo as C
    from freecad_addon.core.template_model import TemplateModel
    from freecad_addon.fc import template_doc
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.joint_panel import JointPanel
    from freecad_addon.gui.template_swap import SwapDialog
    from tests.test_template_load import ARM2

    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    joints = JointPanel(host=host)
    p = tmp_path / "arm2.xml"
    p.write_text(ARM2, encoding="utf-8")
    model = TemplateModel(p)
    doc = FreeCAD.newDocument("TplSetGui")
    try:
        g = template_doc.place(model, "Arm2", doc)
        joints.refresh_templates((doc.Name, g))
        joints.set_template_joint("shoulder", 0.0)
        dlg = SwapDialog(model, "shoulder", REAL.all())
        assert dlg.tabs.count() == 2 and dlg.tabs.tabText(1) == "电机 + 减速器"
        dlg.tabs.setCurrentIndex(1)
        tried = len(C.motors(REAL.all())) * len(C.reducers(REAL.all()))
        assert f"共试了 {tried} 组" in dlg.set_hint.text()
        assert 0 < dlg.set_table.rowCount() <= C.TOP
        assert all(dlg.set_table.item(i, 3).text() != "不通过" for i in range(dlg.set_table.rowCount()))
        dlg.set_table.selectRow(0)
        assert dlg.apply_button.isEnabled()
        assert "C1 " in dlg.detail.text() and "C11 " in dlg.detail.text() and "驱动器" in dlg.detail.text()
        first = dlg.sets[0]
        # 自己挑：额定扭矩小的电机配 50 比的减速器，不通过也列出来、看得到为什么
        dlg.pick("servo_motor.yaskawa-electric-corporation.sgm7j-01a", "reducer.harmonic-drive-llc.csf-17-50-2uh")
        last = dlg.set_table.rowCount() - 1
        assert dlg.set_table.item(last, 0).text().startswith("自己挑")
        assert dlg.selected_set() is dlg.sets[last] and "C4" in dlg.detail.text()
        dlg.deleteLater()
        # 换上推荐的第一组
        r = joints.swap_set("shoulder", first["system"], speed_rpm=None)
        assert r["overall"] == first["overall"] and r["overall"] != "pass"           # 没填转速：C7 待确认
        assert next(c for c in r["checks"] if c["check"] == "C7")["status"] == "unknown"
        text = joints.tpl_verdicts["shoulder"].text()
        assert "SGM7J" in text and "CSF" in text and "+" in text
        rec = template_doc.record(doc, g, "shoulder")
        assert rec["set"] and template_doc.swaps(doc, g)["shoulder"] == f"{first['parts']['motor']}+{first['parts']['reducer']}"
        assert len([x for x in doc.Objects if getattr(x, "FapJoint", None)]) == 1
        before = rec["result"]["need"]["cont_nm"]
        joints.set_template_joint("shoulder", -90.0)
        assert template_doc.record(doc, g, "shoulder")["result"]["need"]["cont_nm"] < before
        # 再开窗口：停在第二页、选着这一组
        dlg = SwapDialog(model, "shoulder", REAL.all(), rec["component"], current_set=rec["set"]["system"])
        assert dlg.tabs.currentIndex() == 1 and dlg.selected_set()["parts"]["motor"] == first["parts"]["motor"]
        assert dlg.restore_button.isEnabled()
        dlg.deleteLater()
        assert joints.unswap_joint("shoulder") and not [x for x in doc.Objects if getattr(x, "FapJoint", None)]
    finally:
        joints.close()
        joints.deleteLater()
        FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_reopened_template_shows_in_the_joint_panel_and_rejudges(gui, tmp_path):
    """ADR-0142 第 10 节：存盘、关闭、打开后关节窗口照常列出模板、换件结论重算；零件库里没有的零件 → 待确认；
    缓存没有时显示“重新下载”，点了用假的取文件函数下完接上"""
    pytest.importorskip("mujoco")
    import json

    import FreeCAD

    from freecad_addon.core import template_fetch
    from freecad_addon.core.template_model import TemplateModel
    from freecad_addon.fc import template_doc
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.joint_panel import JointPanel
    from tests.test_fc_templates import _fake_template
    from tests.test_template_load import ARM2

    t, fetch = _fake_template(ARM2)
    cache = tmp_path / "cache"
    host = ToolsHost(lambda: REAL, note="组件库：真实厂商组件（测试）")
    joints = JointPanel(host=host)
    doc = FreeCAD.newDocument("TplReopen")
    path = str(tmp_path / "reopen.FCStd")
    try:
        g = template_doc.place(TemplateModel(template_fetch.download(t, fetch=fetch, root=cache)), "Arm2", doc, template_id=t["id"])
        joints.refresh_templates((doc.Name, g))
        joints.set_template_joint("shoulder", 0.0)
        joints.swap_joint("shoulder", "smart_actuator.robotis.xm540-w270")
        joints.swap_joint("elbow", "smart_actuator.robotis.xm430-w350")
        text = joints.tpl_verdicts["shoulder"].text()
        doc.getObject(g).FapSwaps = json.dumps({**json.loads(doc.getObject(g).FapSwaps),
                                                "elbow": {"component": "smart_actuator.robotis.gone", "settings": {}}})
        doc.saveAs(path)
        FreeCAD.closeDocument(doc.Name)
        joints.refresh_templates()
        assert joints.tpl_box.isHidden()
        doc = FreeCAD.openDocument(path)
        assert template_doc.restore(doc, catalog={t["id"]: t}.get, root=cache) == [g]
        joints.refresh_templates((doc.Name, g))
        assert joints.tpl_rows["shoulder"].spin.value() == pytest.approx(0.0)
        assert joints.tpl_verdicts["shoulder"].text() == text                       # 结论重算，与存盘前一样
        assert "换成 smart_actuator.robotis.gone：待确认" in joints.tpl_verdicts["elbow"].text()
        assert "零件库里没有这个零件" in joints.tpl_verdicts["elbow"].toolTip()
        assert joints.tpl_stale.isHidden() and joints.tpl_download.isHidden()
        # 缓存没有：显示“重新下载”，点了才下
        FreeCAD.closeDocument(doc.Name)
        doc = FreeCAD.openDocument(path)
        template_doc.restore(doc, catalog={t["id"]: t}.get, root=tmp_path / "empty")
        joints.refresh_templates((doc.Name, g))
        assert not joints.tpl_download.isHidden() and "不在本机" in joints.tpl_stale.text() and not joints.tpl_rows
        assert not joints.tpl_rest.isEnabled()
        assert joints.redownload(fetch=fetch, root=tmp_path / "again")
        _pump_until(gui, lambda: "已下载" in joints.status.text() or "没有下载成" in joints.status.text())
        assert "模型文件已下载" in joints.status.text(), joints.status.text()
        assert set(joints.tpl_rows) == {"shoulder", "elbow"} and joints.tpl_download.isHidden()
        assert joints.tpl_verdicts["shoulder"].text() == text
    finally:
        joints.close()
        joints.deleteLater()
        if doc.Name in FreeCAD.listDocuments():
            FreeCAD.closeDocument(doc.Name)


@pytest.mark.freecad
def test_fixture_tree_marks_catalog_only_leaves(gui):
    """夹具元件库（ADR-0177）：只能从目录入库的种类（钻套、T 形螺栓等）不标“按尺寸生成”；能生成的（基础板）照旧标。"""
    from PySide import QtCore

    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.host import ToolsHost

    dock = LibraryBrowser(host=ToolsHost(lambda: REAL, note="测试"))
    try:
        dock.library_choice.setCurrentIndex(dock.library_choice.findData("fixture"))
        labels = {}

        def walk(item):
            labels[item.data(0, QtCore.Qt.UserRole)] = item.text(0)
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(dock.tree.topLevelItemCount()):
            walk(dock.tree.topLevelItem(i))
        assert "按尺寸生成" not in labels["fx_bushing_press_fit"] and "(54)" in labels["fx_bushing_press_fit"]
        assert "按尺寸生成" not in labels["fx_t_slot_bolt"] and "按尺寸生成" not in labels["fx_vise"]
        assert "按尺寸生成" in labels["fx_base_plate"] and "按尺寸生成" in labels["fx_support_block"]
    finally:
        dock.close()


@pytest.mark.freecad
def test_docks_do_not_push_the_main_window_off_the_screen(gui):
    """停靠窗叠着开时，主窗口的最小高度是它们加起来：每个都要能缩小、里面滚动（细则-对标SW-33 甲3：主窗口被撑到比屏幕高）"""
    from freecad_addon.gui.bom_panel import BomPanel
    from freecad_addon.gui.browser import LibraryBrowser
    from freecad_addon.gui.check_panel import CheckPanel
    from freecad_addon.gui.fea_panel import FeaPanel
    from freecad_addon.gui.fixture_panel import FixturePanel
    from freecad_addon.gui.host import ToolsHost
    from freecad_addon.gui.joint_panel import JointPanel
    from freecad_addon.gui.mbd_panel import MbdPanel
    from freecad_addon.gui.selection_panel import SelectionPanel

    host = ToolsHost(lambda: REAL, note="测试库")
    docks = [c(host=host) for c in (LibraryBrowser, SelectionPanel, CheckPanel, BomPanel, JointPanel, MbdPanel)] + [FeaPanel(), FixturePanel()]
    try:
        tall = {type(d).__name__: d.minimumSizeHint().height() for d in docks if d.minimumSizeHint().height() > 220}
        assert not tall, tall
    finally:
        for d in docks:
            d.close()
        host.tools.close()
