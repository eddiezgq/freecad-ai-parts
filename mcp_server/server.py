"""FreeCAD AI Parts 的 MCP 服务端入口。

M4a 实现不依赖 FreeCAD 的工具（ADR-0003“先外后内”）；M4b 加入 FreeCAD 组的 4 个工具（ADR-0032）：
场景由服务端持有，干涉检查与截图经 FreeCAD worker 完成（FAP_FREECAD=headless）。
组件库按 kb.library.default_library() 配置：FAP_LIBRARY（JSON 目录）或 DATABASE_URL（知识库）。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from functools import wraps
from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.utilities.types import Image
from pydantic import Field

from kb.library import Library, WithGenerated, default_library
from mcp_server import __version__, rest, tools
from mcp_server.layout import Backend, LayoutSession, default_backend

# V1 计划的 10 个工具
PLANNED_TOOLS: list[str] = [
    "search_components",
    "get_component",
    "find_compatible",
    "compose_chain",
    "verify_system",
    "place_component",
    "connect_ports",
    "check_interference",
    "snapshot",
    "export_system",
]


def _guard(fn: Callable) -> Callable:
    """把入参错误转成 MCP 的工具错误（客户端能看到原因）。"""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except tools.ToolInputError as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


def create_server(library_factory: Callable[[], Library] = default_library,
                  backend_factory: Callable[[], Backend | None] = default_backend) -> FastMCP:
    """创建 MCP 服务端；组件库在第一次用到时才连接，FreeCAD 后端在第一次干涉检查或截图时才启动。"""
    mcp = FastMCP("freecad-ai-parts", instructions=(
        "机电零件选型与校验工具。组件是“端口 + 参数 + 包络”的黑箱；凡影响能不能用的判断都由确定性校验完成。"
        "参数一律用标准单位（mm、N·m、rpm、kg、kg·m²、W、V、A 有效值）。"))
    state: dict[str, Any] = {}

    def lib() -> Library:
        if "lib" not in state:
            state["lib"] = WithGenerated(library_factory())  # 求解时生成的转接件在本会话中可按 id 找到（ADR-0041）
        return state["lib"]

    def info() -> dict:
        return {"name": "freecad-ai-parts", "version": __version__, "stage": "M4b", "planned_tools": PLANNED_TOOLS}

    @mcp.tool
    def server_info() -> dict:
        """返回服务端名称、版本、当前阶段和计划中的工具清单。"""
        return info()

    session = LayoutSession(lib, backend_factory)
    state["layout"] = session
    rest.register(mcp, lib, info, session)

    @mcp.prompt
    def joint_selection(statement: Annotated[str, Field(description="用户的一句话需求")]) -> str:
        """关节模组选型的工作流程提示：把一句话需求转成结构化需求，调用工具，交付校验过的方案。"""
        return (
            f"用户需求：{statement}\n\n"
            "请按以下步骤完成关节模组选型：\n"
            "1. 把需求转成 schema/requirement.schema.json 的结构化需求，一律用标准单位"
            "（扭矩 N·m、转速 rpm、惯量 kg·m²、长度 mm、电压 V）。输出连续扭矩与输出转速是必填项；"
            "缺少这两项或含义不清时先问用户，不要猜。用户没说安全系数时用 1.2。\n"
            "2. 调用 compose_chain 得到候选方案；没有方案时，说明是哪类约束无法满足，并建议放宽哪一项。\n"
            "3. 向用户展示前几个方案：组成、整体结论、告警与待确认项，以及工具返回的说明。"
            "能不能用以工具的校验结果为准，不要自行改判。\n"
            "4. 用户选定后，可用 verify_system 复核，用 export_system 导出 BOM。"
        )

    @mcp.prompt
    def joint_layout(system: Annotated[str, Field(description="选定方案的系统 JSON（compose_chain 返回的 system）")]) -> str:
        """FreeCAD 布局的工作流程提示：按端口摆放选定方案，检查并消除干涉，截图自查，按布局复核与导出。"""
        return (
            f"选定的方案：\n{system}\n\n"
            "请在 FreeCAD 中完成布局（M4b 验收：独立完成布局并消除干涉）：\n"
            "1. 对方案中的每个实例调用 place_component（实例名、组件 id），先都放在原点。\n"
            "2. 按方案的 connections 调用 connect_ports，只连机械端口（法兰、安装面、轴、孔）；电气与信号连接跳过。"
            "先连法兰、安装面，再连轴与孔；a 写基准端，b 写被移动端。返回 note 时（如插入深度未知）如实告诉用户。\n"
            "3. 调用 check_interference。有干涉时，看 interferences 中每一对的 connected、same_group："
            "不在同一刚性组的（如驱动器），用 place_component 把它移到不重叠的位置。"
            "参考布局结果中各实例的 bbox_mm（世界包围盒），沿 x 方向留出约 20 mm 间隙。"
            "移动时保持原有转角。同组内的干涉说明方案本身有问题（如轴伸过长），不要硬挪，报告给用户，并建议换候选方案。\n"
            "4. 重复第 3 步，直到没有干涉。pass_through 中列出的零件需要有供轴穿过的孔，请提醒用户核对。\n"
            "5. 调用 snapshot（iso）看一眼摆放是否合理。\n"
            "6. 调用 verify_system 与 export_system 时带上 use_layout=true：C11 会按布局判定包络长度；可导出 urdf。"
            "能不能用以工具结果为准。"
        )

    @mcp.tool
    @_guard
    def search_components(
        category: Annotated[str | None, Field(description="品类：servo_motor / reducer / drive / bearing / adapter")] = None,
        vendor: Annotated[str | None, Field(description="厂商名称（不分大小写）")] = None,
        text: Annotated[str | None, Field(description="关键词，须全部出现在 id、厂商、型号、系列中")] = None,
        params: Annotated[dict | None, Field(description="参数范围筛选 {参数名: {min, max}}，标准单位；须同时指定品类")] = None,
        limit: Annotated[int, Field(description="最多返回几个", ge=1, le=tools.SEARCH_LIMIT_MAX)] = 50,
    ) -> dict:
        """按品类、厂商、关键词与参数范围筛选组件，返回摘要（含关键参数）。"""
        return tools.search_components(lib(), category=category, vendor=vendor, text=text, params=params,
                                       limit=limit)

    @mcp.tool
    @_guard
    def get_component(component_id: Annotated[str, Field(description="组件 id")]) -> dict:
        """返回组件的完整参数、端口与包络（参数值含来源、置信度与复核状态）。"""
        return tools.get_component(lib(), component_id)

    @mcp.tool
    @_guard
    def find_compatible(
        component_id: Annotated[str, Field(description="组件 id")],
        port_id: Annotated[str, Field(description="该组件的端口 id，如 shaft、mount_flange、encoder")],
        category: Annotated[str | None, Field(description="只在该品类中找")] = None,
        include_unknown: Annotated[bool, Field(description="是否包含数据缺失、待确认的连接")] = True,
        via_adapters: Annotated[bool, Field(description="直连不通时是否找转接件")] = True,
        limit: Annotated[int, Field(ge=1, le=tools.SEARCH_LIMIT_MAX)] = 50,
    ) -> dict:
        """找能连到某个端口的组件及端口，附单连接校验结果；需经转接件的注明 via。"""
        return tools.find_compatible(lib(), component_id, port_id, category=category,
                                     include_unknown=include_unknown, via_adapters=via_adapters, limit=limit)

    @mcp.tool
    @_guard
    def compose_chain(
        requirement: Annotated[dict, Field(description="需求（schema/requirement.schema.json）：输出连续扭矩 N·m、"
                                                       "峰值扭矩、输出转速 rpm、安全系数、负载惯量 kg·m²、外径上限 mm、"
                                                       "供电、总线等，标准单位")],
        top_n: Annotated[int, Field(ge=1, le=20)] = 5,
        include_unknown: Annotated[bool, Field(description="是否包含数据缺失、待确认的方案")] = False,
        lang: Annotated[str, Field(description="说明语言：zh 或 en")] = "zh",
        generate_adapters: Annotated[bool | None, Field(
            description="库中没有合适的轴套或转接板时按端口尺寸生成（ADR-0041）；不填时组件库没有转接件就生成")] = None,
        allow_missing_drive: Annotated[bool, Field(
            description="电机和减速器够用、只是库里没有带得动的驱动器时也给出，写明要什么样的驱动器（需同时 include_unknown）")] = False,
    ) -> dict:
        """按需求组合电机、减速器、驱动器（必要时加转接件），全部校验后排序返回候选方案与说明。"""
        out = tools.compose_chain(lib(), requirement, top_n=top_n, include_unknown=include_unknown, lang=lang,
                                  generate_adapters=generate_adapters, allow_missing_drive=allow_missing_drive)
        session.remember_requirement(requirement)          # 之后校验、导出时不丢条件（ADR-0099 41.0）
        return out

    @mcp.tool
    @_guard
    def verify_system(
        system: Annotated[dict, Field(description="系统（schema/system.schema.json）：需求、组件实例、端口连接，可带 layout")],
        lang: Annotated[str, Field(description="说明语言：zh 或 en")] = "zh",
        use_layout: Annotated[bool, Field(description="为 true 时用当前布局场景中的位姿作为系统的 layout（C11 计算包络长度）")]
        = False,
    ) -> dict:
        """对一个系统做全部 11 项校验，返回逐项结果、整体结论与说明。"""
        system, note = session.complete_requirement(session.with_layout(system, use_layout))
        return tools.with_requirement_note(tools.verify_system(lib(), system, lang=lang), note, lang)

    @mcp.tool
    @_guard
    def export_system(
        system: Annotated[dict, Field(description="系统（schema/system.schema.json），可带 layout")],
        format: Annotated[str, Field(description="bom_csv / bom_json / system_json / urdf（urdf 须带 layout）")] = "bom_csv",
        use_layout: Annotated[bool, Field(description="为 true 时用当前布局场景中的位姿作为系统的 layout")] = False,
    ) -> dict:
        """导出方案的 BOM（含原厂模型链接与数据来源）、系统 JSON（含校验报告、组件数据与布局）或 URDF。"""
        system, note = session.complete_requirement(session.with_layout(system, use_layout))
        return tools.with_requirement_note(tools.export_system(lib(), system, format=format), note)

    @mcp.tool
    @_guard
    def suggest_replacements(
        instance: Annotated[str, Field(description="要换的实例名，如 motor")],
        requirement: Annotated[dict | None, Field(description="需求（同 compose_chain）；不给时只按接口校验")] = None,
        top_n: Annotated[int, Field(ge=1, le=20)] = 5,
    ) -> dict:
        """换件建议（ADR-0052）：把当前布局中的一个实例换成同品类的其他组件、连接不变，按装配校验的同一规则整体重算，
        返回不为不通过的候选（排好序）与结论变化。换件用 place_component（先 remove，再原位姿放入）与 connect_ports。"""
        return tools.suggest_replacements(lib(), session.state(), instance, requirement=requirement, top_n=top_n)

    @mcp.tool
    @_guard
    def list_analyses() -> dict:
        """本机可用的分析模块（ADR-0056）：多体动力学、有限元、疲劳、热分析、设计优化、数字孪生等；
        每个给出是否可用、缺什么、怎么装。"""
        return tools.list_analyses()

    @mcp.tool
    @_guard
    def run_analysis(
        module: Annotated[str, Field(description="模块 id，取自 list_analyses")],
        setup: Annotated[dict, Field(description="该模块的设置（见模块说明）；数字孪生可给 system（实例 → 组件 id）")],
    ) -> dict:
        """在本机运行一个分析模块，返回结果（设置、数据、与手算的核对、局限）。分析结果是计算，不写入零件参数。"""
        return tools.run_analysis(module, setup, lib())

    @mcp.tool
    @_guard
    def fea_draft(
        statement: Annotated[str, Field(description="工程师的一句话：零件、材料、支承、载荷、要算什么")],
        step_paths: Annotated[list[str], Field(description="零件 STEP 文件路径（本机）")],
        proposal: Annotated[dict | None, Field(description="按第一次调用返回的规则与格式写的提议；不给则只返回特征清单与规则")] = None,
    ) -> dict:
        """AI 起草有限元算例（ADR-0093 补充十一）：先不带 proposal 调用，拿到零件特征清单与规则；按规则提议后再调用，
        程序逐项核对（引用、数值与单位、面的类型、方向、材料），返回算例草稿（未确认，不能算）、未采用的提议与追问。"""
        return tools.fea_draft(statement, step_paths, proposal)

    @mcp.tool
    @_guard
    def fea_report(
        study: Annotated[dict, Field(description="已由工程师确认的算例（fea-study/1）")],
        out_path: Annotated[str, Field(description="Word 报告的输出路径（.docx）")],
        result: Annotated[dict | None, Field(description="已算好的结果（须是这份算例算的）；不给就先算")] = None,
        number: Annotated[str | None, Field(description="报告编号（质量体系分配）")] = None,
        revision: Annotated[str, Field(description="版次")] = "草稿",
        reason: Annotated[str, Field(description="本版出稿 / 改版原因")] = "首次出稿",
        explanation: Annotated[dict | None, Field(description="解释与建议 {paragraphs, suggestions}，数值只用占位符")] = None,
    ) -> dict:
        """有限元报告：Word（有 LibreOffice 时另出 PDF），带审核清单、可追溯信息、出处账；报告里每个数字都由程序从文件填。
        不给 explanation 时返回 explain_request（事实清单与规则），可据此写解释再调用；不合规的段落退回。"""
        return tools.fea_report(study, out_path, result, number, revision, reason, explanation)

    @mcp.tool
    @_guard
    def fea_question(
        study: Annotated[dict, Field(description="算出这份结果的算例（fea-study/1）")],
        result: Annotated[dict, Field(description="用户有疑问的那份结果")],
        question: Annotated[str, Field(description="用户的原话：对结果的疑问或报错")],
        kind: Annotated[str, Field(description="question（问对不对）或 error（报错）")] = "question",
        out_dir: Annotated[str | None, Field(description="待审目录；不给用 FAP_FEA_REGRESSION_DIR 或当前目录下 fea-regression/pending")] = None,
    ) -> dict:
        """用户对有限元结果有疑问或报错时调用（ADR-0212 F9-9）：把算例、原话和当时的结果指纹写成回归题草稿放进待审目录。
        草稿不进测试；工程师核对后用 python -m assist.fea regress-confirm 确认，才成为回归题。"""
        return tools.fea_question(study, result, question, kind, out_dir)

    @mcp.tool
    @_guard
    def generate_fixture_element(
        kind: Annotated[str, Field(description="元件种类：base_plate、base_angle、base_cube、support_block、spacer、"
                                               "adjustable_support、locating_pin_round、locating_pin_diamond、locating_plate、"
                                               "v_block、stop、clamp_strap、side_clamp、toggle_clamp、connection_plate；"
                                               "气动、液压：hydraulic_swing_clamp、hydraulic_block_cylinder、"
                                               "pneumatic_swing_clamp、pneumatic_cylinder、hydraulic_work_support")],
        dimensions: Annotated[dict, Field(description="mm：length_mm（x 向长）、width_mm（y 向宽）、height_mm（安装面到工作面）")],
        system: Annotated[dict, Field(description="孔系，按你的元件目录填，程序不猜：pitch_x_mm、pitch_y_mm（孔距）、"
                                                  "locating_bore_diameter_mm（定位孔径），可选 thread（如 M12）、locating_fit（如 H7）、"
                                                  "system_name、source（来历说明）")],
        material: Annotated[str, Field(description="steel（钢）、cast_iron（铸铁）或 aluminum_alloy（铝合金）")] = "steel",
        options: Annotated[dict | None, Field(description="种类专属：定位销 pin_diameter_mm（菱形销再给 pin_land_width_mm）；"
                                                          "V 形块 v_angle_deg、v_width_mm；可调支承 height_range_mm [最小, 最大]；"
                                                          "压紧件可给 clamp_reach_mm、clamp_height_range_mm [最小, 最大]、clamping_force_n（须同时给 "
                                                          "clamping_force_condition 工况原文）；max_load_n；方箱 faces（top/front/back/left/right）；"
                                                          "气动、液压元件可给 operating_pressure_range_mpa [最小, 最大]、"
                                                          "clamping_force_table（每行 [压力 MPa, 臂长 mm, 夹紧力 N]，块式缸、直压缸臂长 0）、"
                                                          "clamp_stroke_mm；转角缸 swing_angle_deg、swing_direction（cw/ccw）、"
                                                          "arm_length_range_mm [最短, 最长]；液压支撑 height_range_mm、"
                                                          "support_load_table（每行 [压力 MPa, 承载力 N]）；外形照厂商样本：swing_stroke_mm、"
                                                          "body_height_mm、body_diameter_mm、flange_thickness_mm、rod_diameter_mm、"
                                                          "arm_width_mm、arm_thickness_mm、contact_bolt_diameter_mm、"
                                                          "contact_bolt_length_mm、plunger_diameter_mm")] = None,
    ) -> dict:
        """按尺寸生成孔系组合夹具元件（ADR-0164），登记到本会话；之后用 place_component 放进布局，
        用 connect_ports 把元件的 mount 接到孔网（grid_top 等）的孔位上。尺寸、孔系不合格时返回原因，不猜。"""
        return tools.generate_fixture_element(lib(), kind, dimensions, system, material=material, options=options)

    @mcp.tool
    @_guard
    def fixture_stock(
        enterprise_dir: Annotated[str, Field(description="企业目录（库存台账 fixtures/ledger.jsonl、夹具记录 fixtures/records/）")],
    ) -> dict:
        """组合夹具现有库存（台账逐行相加，在用的已扣掉）与各夹具记录的状态（已放行 / 在用 / 已拆）。台账被改过时报错（ADR-0164 第 11 节）"""
        return tools.fixture_stock(enterprise_dir)

    @mcp.tool
    @_guard
    def fixture_receive(
        enterprise_dir: Annotated[str, Field(description="企业目录")],
        items: Annotated[dict, Field(description="{元件 id: 正整数件数}（底板也算）")],
        operator: Annotated[str, Field(description="操作人（人写，不代填）")],
        note: Annotated[str, Field(description="说明")] = "",
    ) -> dict:
        """组合夹具元件入库：台账追加一行（只追加、哈希成链）"""
        return tools.fixture_receive(enterprise_dir, items, operator, note)

    @mcp.tool
    @_guard
    def fixture_mount(
        enterprise_dir: Annotated[str, Field(description="企业目录")],
        record_id: Annotated[str, Field(description="夹具记录号")],
        operator: Annotated[str, Field(description="操作人")],
    ) -> dict:
        """装上一套夹具：按记录的元件清单（含底板）扣库存；不够就不写，报缺哪几件"""
        return tools.fixture_mount(enterprise_dir, record_id, operator)

    @mcp.tool
    @_guard
    def fixture_dismount(
        enterprise_dir: Annotated[str, Field(description="企业目录")],
        record_id: Annotated[str, Field(description="夹具记录号（在用的）")],
        operator: Annotated[str, Field(description="操作人")],
        damaged: Annotated[dict | None, Field(description="拆下时坏了的件 {元件 id: 件数}，另写一行报废")] = None,
    ) -> dict:
        """拆下一套夹具：按清单还库存"""
        return tools.fixture_dismount(enterprise_dir, record_id, operator, damaged)

    @mcp.tool
    @_guard
    def fixture_save_record(
        enterprise_dir: Annotated[str, Field(description="企业目录")],
        element_file: Annotated[str, Field(description="元件库文件（格式同 examples/fixtures/stock.json；件数以台账为准）")],
        part: Annotated[dict, Field(description="零件（格式同 examples/fixtures/*.json）")],
        candidate: Annotated[dict, Field(description="候选：datums [3 个面]、points [{name, face, point}]、clamp_face、clamp_count")],
        released_by: Annotated[str, Field(description="放行人")],
        revision: Annotated[str, Field(description="零件版本")] = "",
        supersedes: Annotated[str | None, Field(description="改旧记录时写旧记录号：存成它的新版本（版本号加 1）")] = None,
    ) -> dict:
        """按台账的库存校核候选；全部通过才存成夹具记录（存了就冻结，改动出新版本），没通过返回原因"""
        return tools.fixture_save_record(enterprise_dir, element_file, part, candidate, released_by, revision, supersedes)

    @mcp.tool
    @_guard
    def fixture_find_old(
        enterprise_dir: Annotated[str, Field(description="企业目录")],
        element_file: Annotated[str, Field(description="元件库文件（格式同 examples/fixtures/stock.json）")],
        part: Annotated[dict, Field(description="新零件（格式同 examples/fixtures/*.json）")],
        top: Annotated[int, Field(description="列前几个")] = 5,
        reuse_first: Annotated[bool, Field(description="把排第一的旧夹具按新零件全套校核，报能不能复用")] = True,
    ) -> dict:
        """相似零件找旧夹具：按形状相近排（确定性，不用大模型）；能不能用由重新校核定（原样复用 / 同一套元件挪位 / 要换元件 / 不能复用）"""
        return tools.fixture_find_old(enterprise_dir, element_file, part, top, reuse_first)

    @mcp.tool
    @_guard
    def generate_structural(
        kind: Annotated[str, Field(description="link（连杆）/ u_bracket（U 型支架）/ flange_plate（法兰盘）")],
        dimensions: Annotated[dict, Field(description="mm：连杆 length_mm（两端孔心距）、width_mm、thickness_mm；"
                                                      "U 型支架 inner_width_mm（按执行器生成时省略）、height_mm（底面到侧板孔心）、width_mm、thickness_mm；"
                                                      "法兰盘 diameter_mm、thickness_mm")],
        holes: Annotated[dict | None, Field(description="每个端口的孔组：连杆 end_a、end_b；U 型支架 side_a、side_b、base"
                                                        "（按执行器生成时只给 base）；法兰盘 face_a、face_b。每组写 "
                                                        "{pcd_mm, count, diameter_mm 或 thread, offset_deg, center_hole_mm}（分度圆；"
                                                        "center_hole_mm 中心孔径，可不给）、"
                                                        "{pitch_x_mm, pitch_y_mm, diameter_mm 或 thread}（矩形 4 孔）"
                                                        "或 {mate: \"组件id.端口id\"}（照对面端口开孔；对面有凸台时自动开中心孔）")] = None,
        material: Annotated[str, Field(description="aluminum_alloy（铝合金）或 steel（钢）")] = "aluminum_alloy",
        for_actuator: Annotated[str | None, Field(description="U 型支架：按这个执行器的输出与惰轮法兰定内距和两侧孔组")] = None,
        end_b_opposite: Annotated[bool, Field(description="连杆：end_b 孔组在对面")] = False,
    ) -> dict:
        """按尺寸生成结构件（ADR-0142 第 2 步），登记到本会话，之后用 place_component 按返回的 id 放进布局。
        尺寸不合格（孔离板边不到 3 mm、两组孔相碰等）或对面端口缺数据时返回原因，不猜尺寸。"""
        return tools.generate_structural(lib(), kind, dimensions, holes, material=material,
                                         for_actuator=for_actuator, end_b_opposite=end_b_opposite)

    @mcp.tool
    @_guard
    def restore_generated(
        component: Annotated[dict, Field(description="方案记录里存的生成件（转接件或结构件）")],
    ) -> dict:
        """打开文档时把方案里的生成件重新登记到本会话，之后才能按 id 放回布局。"""
        return tools.restore_generated(lib(), component)

    @mcp.tool
    @_guard
    def place_component(
        instance: Annotated[str, Field(description="实例名，如 motor、reducer、drive（小写字母开头）")],
        component_id: Annotated[str | None, Field(description="组件 id；新实例必填，移动已有实例时可省略")] = None,
        position_mm: Annotated[list[float] | None, Field(description="实例原点的世界坐标 [x, y, z]，mm；缺省原点")] = None,
        rotation_axis: Annotated[list[float] | None, Field(description="旋转轴 [x, y, z]；缺省 z 轴")] = None,
        rotation_deg: Annotated[float, Field(description="绕旋转轴的转角，度")] = 0.0,
        remove: Annotated[bool, Field(description="为 true 时从场景删除该实例及其配合")] = False,
    ) -> dict:
        """在布局场景中放置组件（包络）或移动已有实例；已配合的实例连同其刚性组一起移动。返回当前布局。"""
        return session.place(instance, component_id, position_mm, rotation_axis, rotation_deg, remove)

    @mcp.tool
    @_guard
    def connect_ports(
        a: Annotated[str, Field(description="基准端口，写成 实例.端口，如 motor.mount_flange；其所在组不动")],
        b: Annotated[str, Field(description="被移动的端口，如 reducer.motor_flange；其所在刚性组整体移动")],
        roll_deg: Annotated[float, Field(description="绕配合轴的转角，度")] = 0.0,
        offset_mm: Annotated[float, Field(description="仅圆柱配合：沿轴向平移被移动件，mm")] = 0.0,
        keep_pose: Annotated[bool, Field(description="两端口已经对上时只登记、不挪（重新打开方案时用）")] = False,
        cell: Annotated[list[int] | None, Field(description="仅孔系连接（夹具元件）：元件第一个安装位置落在孔网的第 [i, j] 个孔"
                                                            "（从 0 数）；不给时取第一个空着的位置；roll_deg 只能 0/90/180/270")] = None,
    ) -> dict:
        """按端口坐标系对齐两个机械端口：法兰、安装面原点重合；轴与孔同轴（插入深度按数据，未知时提示）。
        两个结构件面贴面（轴向相反）。夹具元件贴到孔网上的孔位（ADR-0164），一个孔网可以装多个元件、不共用孔。
        两端已在同一刚性组时只核对对齐。电气、信号端口不参与布局。"""
        return session.connect(a, b, roll_deg, offset_mm, keep_pose, cell)

    @mcp.tool
    @_guard
    def attach_component(
        component_id: Annotated[str, Field(description="要放进来的组件 id（库里的，或 generate_structural 生成的）")],
        to: Annotated[str, Field(description="场景里一个空着的机械端口，写成 实例.端口，如 j1.output_flange；它不动")],
        port: Annotated[str | None, Field(description="新零件上用哪个端口；不给时按类型、单个连接判定、数据顺序挑")] = None,
        instance: Annotated[str | None, Field(description="实例名；不给时自动取（执行器 j1、j2…，支架 bracket…）")] = None,
    ) -> dict:
        """把零件放进布局并按端口接到 to 上（ADR-0142 第 7 节）：不用给坐标。返回用了哪个端口和理由、
        其他能接的端口；新零件别的端口正好对上别处空端口的一并连上（如 U 型支架的惰轮那侧）。"""
        return session.attach(component_id, to, port, instance)

    @mcp.tool
    @_guard
    def set_joint(
        instance: Annotated[str, Field(description="关节执行器实例，如 j2")],
        angle_deg: Annotated[float, Field(description="关节角，度；从接上时算起，正方向按输出法兰轴向右手定则")],
        move: Annotated[bool, Field(description="false 时只登记角度、不挪（重新打开方案时用）")] = True,
    ) -> dict:
        """转关节：把接在执行器输出（和惰轮）舵盘上的那一侧绕输出轴转到给定角度；基座在那一侧时反过来转执行器这一侧。
        两侧被别的零件连成一体时不转并说明。"""
        return session.set_joint(instance, angle_deg, move)

    @mcp.tool
    @_guard
    def set_ground(
        instance: Annotated[str, Field(description="当基座的实例：转关节、转连接时它不动")],
    ) -> dict:
        """指定基座；默认是第一个放进来的零件。"""
        return session.set_ground(instance)

    @mcp.tool
    @_guard
    def turn_connection(
        a: Annotated[str, Field(description="已连接的一对端口之一，写成 实例.端口；转轴取它的轴向")],
        b: Annotated[str, Field(description="另一个端口")],
        angle_deg: Annotated[float, Field(description="转角，度（右手定则）")],
    ) -> dict:
        """绕这一对端口的轴，把不含基座的那一侧整体转一个角度（如安装面孔位横竖颠倒时转 90°）。
        孔的转角对不对不判，转完请看图核对。"""
        return session.turn(a, b, angle_deg)

    @mcp.tool
    @_guard
    def check_interference(
        threshold_mm3: Annotated[float, Field(description="重叠体积阈值，mm³；不大于它的不报", ge=0)] = 1.0,
    ) -> dict:
        """在 FreeCAD 中检查当前布局的干涉：返回干涉对、重叠体积、包围盒和是否有配合关系；
        轴穿过同组零件（如转接板）的部分单独列在 pass_through，需确认该零件有通孔。"""
        return session.interference(threshold_mm3)

    @mcp.tool
    @_guard
    def snapshot(
        view: Annotated[str, Field(description="视角：iso / front / rear / left / right / top / bottom")] = "iso",
        width: Annotated[int, Field(ge=64, le=4096)] = 800,
        height: Annotated[int, Field(ge=64, le=4096)] = 600,
    ) -> list:
        """在 FreeCAD 中渲染当前布局的截图（按品类着色），供自查摆放是否合理。"""
        result = session.snapshot(view, width, height)
        data = base64.b64decode(result["png_base64"])
        meta = {k: v for k, v in result.items() if k != "png_base64"}
        return [Image(data=data, format="png"), json.dumps({**meta, "layout": session.state()}, ensure_ascii=False)]

    return mcp


mcp = create_server()


def main(argv: list[str] | None = None) -> None:
    """默认以 stdio 运行，供 MCP 客户端启动；--http 时同时提供 MCP（/mcp）与 REST（/api）。"""
    import argparse

    parser = argparse.ArgumentParser(prog="freecad-ai-parts-mcp", description="FreeCAD AI Parts MCP / REST 服务")
    parser.add_argument("--http", action="store_true", help="以 HTTP 方式运行（MCP 在 /mcp，REST 在 /api）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    if args.http:
        mcp.run(transport="http", host=args.host, port=args.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
