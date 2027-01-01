"""问渠有限元的中英两种语言（ADR-0096 第 3 步）：代码里每句显示给人的中文都有英文；英文模板的字段个数对得上；翻译规则。"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from assist import i18n

ROOT = Path(__file__).resolve().parents[1]
MODULES = sorted([*ROOT.glob("analysis/fea/*.py"), ROOT / "analysis/common/materials.py", ROOT / "assist/fea_report.py", ROOT / "assist/fea_draft.py", ROOT / "assist/fea_draft_checks.py", ROOT / "assist/fea_draft_f11.py", ROOT / "assist/fea_claims.py",
                  ROOT / "freecad_addon/gui/cam_dialog.py", ROOT / "freecad_addon/core/cam_input.py",   # “检查 G 代码”窗口（wenquest-cad 细则-G代码窗口与西门子注释）
                  ROOT / "assist/fea_geom.py", ROOT / "assist/fea_design_draft.py", ROOT / "assist/fea_topo_draft.py", ROOT / "assist/fea_stage_draft.py", ROOT / "freecad_addon/fc/fem_stages.py",
                  ROOT / "assist/fea_fatigue_draft.py", ROOT / "freecad_addon/fc/fem_fatigue.py",   # 细则-F25
                  ROOT / "freecad_addon/fc/fem_geomprep.py", ROOT / "freecad_addon/gui/geomprep_panel.py",   # 几何准备（细则-F12）
                  ROOT / "assist/features.py", ROOT / "assist/joint_model.py", ROOT / "freecad_addon/fc/fem_flow.py", ROOT / "freecad_addon/fc/fem_bridge.py",
                  ROOT / "freecad_addon/fc/fem_results.py", ROOT / "freecad_addon/gui/fem_commands.py",
                  # 分析设置、结果曲线（细则-F2.5 G1–G3）
                  ROOT / "freecad_addon/fc/fem_setup.py", ROOT / "freecad_addon/fc/fem_drop.py", ROOT / "freecad_addon/fc/fem_curves.py", ROOT / "freecad_addon/gui/fem_setup_panel.py", ROOT / "freecad_addon/fc/fem_matl.py", ROOT / "freecad_addon/fc/fem_crack.py", ROOT / "freecad_addon/fc/fem_rotor.py", ROOT / "freecad_addon/fc/fem_remote.py", ROOT / "freecad_addon/fc/fem_anim.py", ROOT / "freecad_addon/fc/fem_design.py", ROOT / "freecad_addon/fc/fem_rebuild.py", ROOT / "freecad_addon/gui/fem_design_panel.py", ROOT / "freecad_addon/gui/fem_fit_dialog.py",
                  *ROOT.glob("analysis/fea/topology/*.py"), ROOT / "freecad_addon/fc/fem_topo.py", ROOT / "freecad_addon/fc/topo_sketch.py", ROOT / "freecad_addon/gui/fem_topo_panel.py",   # 拓扑优化（细则-F21）
                  ROOT / "freecad_addon/gui/fea_panel.py", ROOT / "assist/fea_edition.py",
                  ROOT / "freecad_addon/gui/fea_brand.py", ROOT / "licensing/license.py", ROOT / "licensing/runtime.py",
                  # 问渠多体动力学（ADR-0102 第 2 步）
                  *ROOT.glob("analysis/mbd/dae/*.py"), ROOT / "analysis/mbd/assembly.py", ROOT / "analysis/mbd/mates.py",
                  ROOT / "analysis/mbd/flexsolid.py", ROOT / "analysis/mbd/flexview.py", ROOT / "analysis/mbd/study.py",
                  ROOT / "analysis/mbd/loads.py", ROOT / "assist/mbd_report.py", ROOT / "assist/mbd_mates.py",
                  ROOT / "freecad_addon/core/mbd_study.py", ROOT / "freecad_addon/core/mbd_curves.py", ROOT / "freecad_addon/core/mbd_runs.py", ROOT / "freecad_addon/core/mbd_video.py", *ROOT.glob("freecad_addon/fc/mbd_*.py"),
                  ROOT / "freecad_addon/gui/mbd_assembly_panel.py", ROOT / "assist/mbd_edition.py", ROOT / "assist/mbd_draft.py",
                  ROOT / "freecad_addon/gui/mbd_brand.py", ROOT / "freecad_addon/fc/project_doc.py", ROOT / "freecad_addon/fc/snapshot.py", ROOT / "freecad_addon/gui/mbd_panel.py", ROOT / "analysis/mbd/mechanisms.py", ROOT / "freecad_addon/gui/mbd_elements.py", ROOT / "freecad_addon/gui/mbd_viz.py", ROOT / "freecad_addon/gui/mbd_param_study.py",
                  # 问渠 CAD「AI 设计零件」（ADR-0100 42.4）
                  ROOT / "freecad_addon/core/ai_design.py", ROOT / "freecad_addon/gui/ai_design_panel.py",
                  ROOT / "freecad_addon/fc/ai_design_doc.py", ROOT / "assist/shaft_design.py", ROOT / "assist/shaft_model.py", ROOT / "assist/shaft_tolerance.py",
                  ROOT / "assist/design.py",
                  # AI 设计法兰盘（ADR-0330）
                  ROOT / "assist/part_loop.py", ROOT / "assist/flange_design.py", ROOT / "assist/part_tolerances.py", ROOT / "assist/flange_model.py", ROOT / "engine/bolt_group.py",
                  ROOT / "assist/bracket_design.py", ROOT / "assist/bracket_model.py",
                  ROOT / "assist/housing_design.py", ROOT / "assist/housing_model.py", ROOT / "freecad_addon/fc/ai_housing_doc.py",
                  ROOT / "assist/gearbox_design.py", ROOT / "assist/gearbox_model.py", ROOT / "freecad_addon/fc/ai_gearbox_doc.py",
                  ROOT / "freecad_addon/fc/ai_bracket_doc.py",
                  ROOT / "freecad_addon/fc/ai_part_doc.py",
                  # 机器人库：按尺寸生成结构件（ADR-0142 第 2 步）
                  ROOT / "freecad_addon/core/structural_form.py", ROOT / "freecad_addon/gui/structural_dialog.py",
                  # 孔系组合夹具：元件按尺寸生成、孔系连接（ADR-0164 第 1a 步）
                  ROOT / "freecad_addon/core/fixture_form.py", ROOT / "freecad_addon/gui/fixture_dialog.py",
                  ROOT / "engine/fixture/elements.py", ROOT / "engine/fixture/connect.py",
                  ROOT / "engine/fixture/assemble.py", ROOT / "engine/fixture/dfmf.py", ROOT / "engine/fixture/f8.py", ROOT / "engine/fixture/conditions.py", ROOT / "engine/fixture/f9.py",
                  ROOT / "engine/fixture/plan.py", ROOT / "freecad_addon/core/fixture_plan_model.py",
                  ROOT / "engine/fixture/cam_link.py", ROOT / "freecad_addon/fc/fixture_cam.py",
                  ROOT / "freecad_addon/fc/fixture_deform_view.py",
                  ROOT / "freecad_addon/gui/fixture_panel.py",
                  # 库存台账、夹具记录、相似零件找旧夹具（ADR-0164 第 11 节）
                  ROOT / "engine/fixture/inventory.py", ROOT / "engine/fixture/similar.py", ROOT / "kb/fixture_store.py",
                  # 加工要求三维标注（ADR-0164 第 13.1 节 A1）
                  ROOT / "freecad_addon/gui/partreq_panel.py", ROOT / "freecad_addon/core/partreq_doc.py",
                  # 按工序显示（ADR-0164 第 13.2.2 节 B1c-4b）
                  ROOT / "freecad_addon/gui/process_panel.py", ROOT / "freecad_addon/core/process_view_doc.py",
                  ROOT / "freecad_addon/fc/process_view.py",
                  *ROOT.glob("engine/partreq/*.py"), ROOT / "engine/meshgeom.py",
                  # 通用夹持校核 F1、F2（ADR-0164 第 3a 节）
                  *ROOT.glob("engine/workholding/*.py"),
                  # 机器人库：按端口对接、关节（ADR-0142 第 3 步）
                  ROOT / "freecad_addon/core/attach.py", ROOT / "freecad_addon/gui/joint_panel.py",
                  # 机器人库：模板关节换件（ADR-0142 第 9 节）
                  ROOT / "freecad_addon/core/template_load.py", ROOT / "freecad_addon/gui/template_swap.py",
                  ROOT / "freecad_addon/core/template_combo.py",          # 电机 + 减速器成套（第 11 节）
                  # 问渠 CAD「AI 设计整机」（ADR-0115 44.4）
                  ROOT / "freecad_addon/core/robot_design.py", ROOT / "freecad_addon/gui/robot_design_panel.py",
                  ROOT / "freecad_addon/fc/robot_doc.py",
                  # 开源整机模板转装配体（问渠 CAD 0.7.3 工业演示）
                  ROOT / "freecad_addon/fc/template_assembly.py", ROOT / "freecad_addon/core/template_mbd.py",
                  # 问渠CAM（ADR-0104 产品化第 3 步）
                  *ROOT.glob("analysis/cam/*.py"), ROOT / "assist/cam_process.py", ROOT / "assist/cam_edition.py",
                  ROOT / "freecad_addon/core/cam_study.py", ROOT / "freecad_addon/fc/cam_doc.py", ROOT / "freecad_addon/fc/cam_fc.py",
                  ROOT / "freecad_addon/gui/cam_tree_panels.py", ROOT / "freecad_addon/gui/cam_progress.py", ROOT / "freecad_addon/fc/cam_objects.py",
                  ROOT / "freecad_addon/gui/cam_brand.py", ROOT / "freecad_addon/gui/cam_replay.py",
                  ROOT / "freecad_addon/fc/cam_deviation.py", ROOT / "freecad_addon/gui/cam_library.py", ROOT / "freecad_addon/fc/cam_draw.py",
                  ROOT / "freecad_addon/fc/cam_surface_eval.py", ROOT / "freecad_addon/core/cam_feedback.py",
                  ROOT / "freecad_addon/core/cam_tool_outline.py", ROOT / "freecad_addon/fc/cam_holder_shape.py",   # 刀具 / 刀柄图形化编辑（ADR-0324）
                  # AI Parts 选型、校验、BOM、零件库面板（#679，问渠 CAD 0.3.4）
                  *[ROOT / f"freecad_addon/gui/{n}.py" for n in ("selection_panel", "check_panel", "bom_panel", "browser",
                                                                  "swap_box", "fill_dialog", "import_dialog", "host", "workbench")],
                  *[ROOT / f"freecad_addon/core/{n}.py" for n in ("requirement_form", "selection", "live_check", "bom_view", "browser",
                                                                   "swap", "fill", "library_choice", "new_part", "spec_import", "project", "order_flange")],
                  ROOT / "engine/verdict.py", ROOT / "freecad_addon/fc/order_flange_doc.py",   # 选型结论与订货图（ADR-0319）
                  *[ROOT / f"engine/{n}.py" for n in ("checks_electrical", "checks_interface", "checks_performance", "efficiency", "link",
                                                       "system", "requirement_parse", "smart_actuator", "geometry", "adapters", "explain",
                                                       "result", "custom", "structural", "compose")],
                  ROOT / "kb/completeness.py"])

EXTRA = {"零件的温度场、热应力（本机 CalculiX）；按 FEM 分析的计算结果和载荷谱算疲劳寿命。强度、固有频率请在 FEM 工作台里“一句话起草 / 计算并核查 / 出报告”"}
# 工作台其他命令不属于问渠有限元，只收“热分析 · 疲劳”这一条的说明


def _templates(path: Path) -> list[str]:
    """一个文件里所有含中文的字符串常量与 f-string（f-string 的 {…} 写成 {}；文档字符串不算）"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs, parents, out = set(), {}, []
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body \
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
            docs.add(id(n.body[0].value))
        for c in ast.iter_child_nodes(n):
            parents[id(c)] = n
    for n in ast.walk(tree):
        if id(n) in docs or (isinstance(n, ast.Constant) and isinstance(parents.get(id(n)), ast.JoinedStr)):
            continue
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            s = n.value
        elif isinstance(n, ast.JoinedStr):
            s = "".join(v.value.replace("{", "{{").replace("}", "}}") if isinstance(v, ast.Constant) else "{}" for v in n.values)
        else:
            continue
        if i18n.has_cjk(s):
            out.append(s)
    return out


def _en() -> dict:
    return json.loads((ROOT / "assist/i18n/en.json").read_text(encoding="utf-8"))


def test_every_displayed_chinese_text_has_english():
    en = _en()
    skip = set(json.loads((ROOT / "assist/i18n/skip.json").read_text(encoding="utf-8"))["skip"])
    missing = sorted({f"{p.relative_to(ROOT)}: {s!r}" for p in MODULES for s in _templates(p) if s not in en and s not in skip})
    assert not missing, "这些中文没有英文（加进 assist/i18n/en.json）：\n" + "\n".join(missing)


def test_english_templates_have_the_same_fields():
    for zh, en in _en().items():
        a, b = i18n._parse(zh)[1], i18n._parse(en)[1]
        assert len(a) == len(b), (zh, en)
        assert not i18n.has_cjk(en), (zh, en)
        assert {x for x in b if x} <= {x for x in a if x}, (zh, en)


def test_no_stale_entries():
    used = {s for p in MODULES for s in _templates(p)} | EXTRA
    stale = [k for k in _en() if k not in used]
    assert not stale, "对照表里有代码中已经没有的条目（删掉）：" + "；".join(stale)


@pytest.mark.parametrize("zh,en", [
    ("网格误差估计 2.1 %（≤ 5 %）", "Estimated mesh error 2.1 % (≤ 5 %)"),
    ("可信度核查没有通过（结论：不通过），不给安全系数", "The trust check did not pass (verdict: fail); no safety factor is given"),
    ("安全系数 2.5（按屈服强度 355 MPa）。", "Safety factor 2.5 (based on yield strength 355 MPa)."),
    ("所取 6 阶在激励方向的有效质量占 92 %，超过 5 %：加阶数",
     "The 6 modes included carry 92 % of the effective mass in the excitation direction, more than 5 %: include more modes"),
    ("外载与支承反力相抵；没有网格质量数据", "External loads are balanced by the support reactions; no mesh quality data"),
])
def test_translation_rules(zh, en):
    assert i18n.t(zh) == en
    assert i18n.t(zh, "zh") == zh


def test_user_text_is_kept():
    """用户写的话（原话引用、零件名）对不上表就原样保留"""
    assert i18n.t("肩部 Ø138 减速器座固定") == "肩部 Ø138 减速器座固定"
    assert i18n.t("Shoulder seat fixed") == "Shoulder seat fixed"


def test_language_setting(monkeypatch):
    monkeypatch.setenv("FAP_LANG", "en")
    assert i18n.lang() == "en" and i18n.tr("网格质量") == "Mesh quality"
    monkeypatch.setenv("FAP_LANG", "zh")
    assert i18n.tr("网格质量") == "网格质量"
