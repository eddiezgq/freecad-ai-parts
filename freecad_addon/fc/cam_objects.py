"""问渠CAM 的加工树（ADR-0106 Q1）：作业 → 装夹 → 工序，都是 FreeCAD 文档对象，存在 FCStd 里。

- 作业 `WqCamJob`（组）：零件（链接）、加工方式、机床、数控系统、材料行、刀具库、零件数据（车削：各段、倒角、槽、螺纹、内孔；铣削：毛坯）、
  夹具、工件零点高度、刀长；算完的结果（摘要、检查、正式程序）也存在这里。
- 装夹 `WqCamSetup`（组）：车削两个（右端第一次装夹、左端调头装夹），铣削一个。
- 工序 `WqCamOp`（Part::FeaturePython）：工序类型、刀具、切削参数、状态（草稿 / 已确认）、理由；刀路存在隐藏属性 Moves（JSON），
  Shape 是刀路线框（快移、切削各成一组边）。
- 刀路不在文档重算时自动生成（FreeCAD CAM 要另开临时文档，放在重算里不稳；打开文件也不该改动结果）：
  起草、面板里“应用”、右键“重算刀路”时调用 regenerate()；execute() 只按 Moves 画线框。
- 计算并检查：按模型树顺序把工序拼成程序（车削走 analysis.cam 的 turn + ops，铣削走 program 模式），过切削仿真、整机仿真、后处理与回读比对；
  还有草稿工序时照样仿真，但不出正式程序。
"""

from __future__ import annotations

import contextlib
import functools
import itertools
import json
import math
import re
from pathlib import Path

import numpy as np

from assist.i18n import tr as T

GROUP = "WenQuest CAM"        # 属性表分组名只用 ASCII：FreeCAD 属性表按 Latin-1 解码分组名，中文会显示成乱码（如“é—®æ¸ CAM”）
OLD_GROUPS = ("问渠CAM",)      # 旧文档里的分组，打开时挪到 GROUP
STATUS = ["草稿", "已确认"]
TURN_KINDS = {"rough": "粗车外圆", "finish": "精车外圆", "groove": "切槽", "thread": "车螺纹", "drill": "钻孔", "bore": "镗孔",
              "face_groove": "端面槽", "part": "切断"}
MILL_KINDS = {"face": "面铣", "pocket": "铣型腔", "adaptive": "自适应开粗", "rest": "残料清角", "profile": "铣外轮廓", "drill": "钻孔", "cbore": "铣沉孔", "csink": "锪孔口", "tap": "攻丝",
              "chamfer": "倒角", "thread_mill": "铣螺纹", "helix": "螺旋铣孔", "surface": "曲面平行精铣", "waterline": "曲面等高精铣",
              "rough3d": "三维开粗", "rest3d": "三维残料开粗",
              "steep_shallow": "陡缓分区精加工", "scallop": "等残高精加工", "pencil": "清根", "rest_finish": "三维残料精加工",
              "flat": "平坦区精加工", "spiral": "螺旋精加工", "radial": "放射精加工", "parallel": "平行精加工", "zlevel": "等高精加工", "project": "投影精加工", "flowline": "流线精加工", "blend": "混合精加工", "engrave": "刻字 / 刻线",
              "probe": "测头测量", "spot": "点钻", "ream": "铰孔", "fine_bore": "精镗孔", "back_bore": "背镗", "thread_ext": "铣外螺纹",
              "chain": "按链铣轮廓"}
HOLE_KINDS = ("cbore", "csink", "tap", "thread_mill", "helix", "spot", "ream", "fine_bore", "back_bore", "thread_ext")   # 点钻、铰孔、精镗孔 ADR-0288；背镗 ADR-0293；铣外螺纹 ADR-0294
ZLEVEL_PROPS = ("AddCuts", "FlatCuts", "CutDir", "MinStepDown", "ZOrder")   # 等高精加工参数，复制工序时跟着走（ADR-0359）
PROJECT_PROPS = ("ProjectSketches", "ProjectOps", "ProjectDepth", "FlowDir", "BlendMode")   # 投影 / 流线 / 混合精加工参数，复制工序时跟着走（ADR-0363、0364、0370）
PARALLEL_PROPS = ("PassAngle", "PassDir", "CrossPass", "PassUpDown", "DepthPasses", "DepthStep")   # 平行精加工参数，复制工序时跟着走（ADR-0358）
FINISH3D_KINDS = ("steep_shallow", "scallop", "pencil", "rest_finish", "flat", "spiral", "radial", "parallel", "zlevel", "project", "flowline", "blend")   # 平行 ADR-0263、等高 ADR-0264； 三维精加工四件套（ADR-0168）+ 平坦区（ADR-0188）+ 螺旋、放射（ADR-0231）
MILL_ALLOW_KINDS = ("pocket", "adaptive", "rest", "profile", "rough3d", "rest3d", "steep_shallow", "scallop", "pencil", "rest_finish", "flat",
                    "spiral", "radial", "parallel", "zlevel", "project", "flowline", "blend", "chain")    # 铣：可留侧壁 / 底面余量
MILL_FC_KINDS = ("face", "pocket", "adaptive", "rest", "profile", "drill", "surface", "waterline")  # 铣：FreeCAD CAM 出刀路的（安全高度、快移高度可改）     # 按孔特征出刀路（ADR-0106 Q3b）：孔表存在工序的 HoleData 里
TURN_TOOL_N = {"rough": 1, "finish": 2, "groove": 3, "thread": 4, "drill": 5, "bore": 6, "part": 8, "face_groove": 9}
AP_KINDS = ("rough", "bore", "pocket", "profile", "chain")                     # 确认时一定核切深的工序（同工序面板的切深核对）
LIVE_KINDS = {"live_face": "端面铣（动力刀）", "live_keyway": "圆柱面键槽（动力刀）", "live_flat": "圆柱面平底槽（Y 轴）",
              "live_incl_hole": "斜孔（B 轴）"}     # 车铣中心（ADR-0106 C2b 界面）
FIVE_KINDS = {"swarf5": "五轴侧刃铣（直纹面）", "surface5": "五轴曲面精加工（球头刀）", "curve5": "五轴沿曲线",
              "impeller5": "叶轮流道（五轴）", "drill5": "五轴逐孔钻", "deburr5": "五轴去毛刺"}   # 五轴联动（ADR-0106 C3d）；逐孔钻 ADR-0380；去毛刺 ADR-0386


PROBE_FEED = 3000.0          # 测头保护定位进给缺省（雷尼绍 Inspection Plus 手册示例 G65P9810Z10.F3000，ADR-0245）
PROBE_SAFE_ABOVE = 10.0      # 测头工序的安全高度：毛坯顶面以上 10 mm（两倍雷尼绍让刀距离 R，ADR-0245）


# 工作台牙型 → (mill_thread 的 form, 锥度 直径/长度)（ADR-0311）
THREAD_FORM_MAP = {"iso": ("iso", 0.0), "npt": ("npt", 1 / 16), "r": ("r", 1 / 16), "g": ("r", 0.0)}


class CamObjError(ValueError):
    pass


def cam_fc_exact_top(shape) -> float:
    """零件最高点（精确包围盒；B 样条面的 BoundBox 偏大，ADR-0248）"""
    from freecad_addon.fc import cam_fc

    return float(cam_fc.exact_bbox(shape).ZMax)


# ---------------------------------------------------------------- 撤销 / 重做（ADR-0234，对标清单 H6）
_TX_DEPTH: dict[str, int] = {}


@contextlib.contextmanager
def undoable(doc, name: str):
    """把一次改动包成 FreeCAD 文档的一个撤销步骤（编辑菜单“撤销 / 重做 <name>”）。
    嵌套只认最外层；外面已经有打开的事务（FreeCAD 自己的命令、宏）就并进去，不另开；出错撤回这一步的全部改动再抛出"""
    if doc is None:
        yield
        return
    key = doc.Name
    depth = _TX_DEPTH.get(key, 0)
    own = depth == 0 and not getattr(doc, "HasPendingTransaction", False)
    from freecad_addon.fc import tempdoc

    if own:
        doc.openTransaction(T(name))
    _TX_DEPTH[key] = depth + 1
    tempdoc.hold()                                    # 这一步里开的临时文档等这一步结束再关（带界面时关文档会提前提交事务）
    try:
        yield
    except BaseException:
        _TX_DEPTH[key] = depth
        if own:
            doc.abortTransaction()
        tempdoc.release()
        raise
    _TX_DEPTH[key] = depth
    if own:
        doc.commitTransaction()
    tempdoc.release()


def _undo_step(name: str):
    """装饰器：第一个参数是文档（new_job）或文档里的对象，整个函数是一个撤销步骤"""
    def deco(fn):
        @functools.wraps(fn)
        def wrap(first, *a, **kw):
            doc = first if hasattr(first, "openTransaction") else getattr(first, "Document", None)
            with undoable(doc, name):
                return fn(first, *a, **kw)
        return wrap
    return deco


def _add(obj, typ, name, doc, value=None, hidden=False, readonly=False):
    if hasattr(obj, name) and obj.getGroupOfProperty(name) in OLD_GROUPS:   # 旧文档：分组挪到 ASCII 名（属性表不乱码）
        obj.setGroupOfProperty(name, GROUP)
    if not hasattr(obj, name):
        obj.addProperty(typ, name, GROUP, doc)
        if value is not None:
            setattr(obj, name, value)
        if hidden:
            obj.setEditorMode(name, 2)
        elif readonly:
            obj.setEditorMode(name, 1)


def _js(obj, name, default):
    try:
        return json.loads(getattr(obj, name) or "null") or default
    except ValueError:
        return default


# ---------------------------------------------------------------- 对象
class JobProxy:
    Type = "WqCamJob"

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        _add(obj, "App::PropertyLink", "Model", "要加工的零件")
        _add(obj, "App::PropertyEnumeration", "Kind", "加工方式：turn 车削 / mill 铣削")
        if not obj.getEnumerationsOfProperty("Kind"):
            obj.Kind = ["turn", "mill"]
        for n, d in (("Machine", "机床 id"), ("Post", "数控系统（后处理）"), ("Kienzle", "工件材料（Kienzle 表的行）"),
                     ("ToolLibrary", "刀具库文件（空 = 示例刀具库）"), ("Item", "零件名")):
            _add(obj, "App::PropertyString", n, d)
        _add(obj, "App::PropertyString", "PartData", "零件数据（JSON）", hidden=True)
        _add(obj, "App::PropertyString", "Fixture", "夹具：车 = 卡爪夹持长度, 外径；铣 = 平口钳夹持高度", "")
        _add(obj, "App::PropertyFloat", "WorkOffsetZ", "铣：工件顶面离工作台 mm", 40.0)
        _add(obj, "App::PropertyInteger", "Stations", "铣：工位数（工作台上一排虎钳夹同样的零件，每个工位一个工件坐标；1 = 单件，ADR-0206）", 1)
        _add(obj, "App::PropertyInteger", "StationStart", "铣：第一个工位用第几个工件坐标（1 = G54 … 6 = G59）", 1)
        _add(obj, "App::PropertyEnumeration", "StationOrder", "铣：多工位排序——tool 按刀具（一把刀干完所有工位再换刀）/ station 按工位")
        if not obj.getEnumerationsOfProperty("StationOrder"):
            obj.StationOrder = ["tool", "station"]
        _add(obj, "App::PropertyString", "StationPitch", "铣：相邻工位的零点间距“X, Y”mm（整机仿真按它放各工位的夹具和毛坯）", "")
        _add(obj, "App::PropertyFloat", "StockAllow", "车：铸锻件毛坯的均匀余量 mm（0 = 棒料；大于 0 时毛坯按零件外形放大这么多，粗车改仿形车，ADR-0239）", 0.0)
        _add(obj, "App::PropertyFloat", "StockTop", "铣：面铣余量——毛坯顶面高出零件顶面 mm（0 = 毛坯顶面就是零件顶面，不面铣）", 0.0)
        _add(obj, "App::PropertyFloat", "StockSide", "铣：毛坯四周余量——毛坯比零件包围盒 X、Y 每边大 mm（大于 0 时外轮廓按余量自动分圈，ADR-0284）", 0.0)
        _add(obj, "App::PropertyFloat", "StockBottom", "铣：毛坯底面余量——毛坯底面低于零件底面 mm（翻面装夹再铣，ADR-0284）", 0.0)
        _add(obj, "App::PropertyLink", "StockModel", "铣：毛坯模型——铸锻件、上一道工序的工件、圆棒等实体（空 = 零件包围盒加余量；填了余量不用，ADR-0286）", None)
        _add(obj, "App::PropertyLink", "WcsSource", "铣：设工件坐标前的原零件（作业的零件是按工件坐标摆好的副本；空 = 没设过，ADR-0332）", None, hidden=True)
        _add(obj, "App::PropertyLink", "WcsStockSource", "铣：设工件坐标前的原毛坯模型（ADR-0332）", None, hidden=True)
        _add(obj, "App::PropertyString", "ToolLengths", "铣刀刀长 JSON（刀具 id → mm）", "{}")
        _add(obj, "App::PropertyFloat", "FeedOpt", "铣：按去除量优化进给的最大提速倍数（0 = 不优化；按仿真逐段改 F，不超程序里最重处的切屑厚度、去除率，ADR-0232）", 0.0)
        _add(obj, "App::PropertyVector", "IndexCenter", "铣：四轴分度时 A 轴线上一点在工件坐标里的位置 mm（G54 不在 A 轴线上时填；全 0 = 工件零点在 A 轴线上，ADR-0375）")
        _add(obj, "App::PropertyEnumeration", "PathColoring", "刀路线框颜色：type 按类型（快移橙虚线、下刀红、退刀紫、切削蓝、切入切出青绿、孔加工绿）/ tool 按刀号（ADR-0325、ADR-0343）")
        if not obj.getEnumerationsOfProperty("PathColoring"):
            obj.PathColoring = ["type", "tool"]
        _add(obj, "App::PropertyBool", "PathRapids", "刀路线框画快移（关掉看切削更清楚，ADR-0325）", True)
        _add(obj, "App::PropertyInteger", "BatchParts", "刀具寿命：这一批的件数（0 = 不核对寿命；大于 0 时按刀具库写的寿命算一刃做几件、这批要备几刃，ADR-0251）", 0)
        _add(obj, "App::PropertyString", "Result", "计算结果摘要（JSON）", hidden=True)
        _add(obj, "App::PropertyString", "AckUnknowns", "已逐条确认的未知项（JSON：编号 U… 列表，写进正式程序头）", hidden=True)
        _add(obj, "App::PropertyString", "Programs", "正式程序（JSON：文件名 → 文本）", hidden=True)
        _add(obj, "App::PropertyString", "Replay", "回放数据（JSON：每个程序的仿真程序、毛坯、刀具、带行号的检查）", hidden=True)
        _add(obj, "App::PropertyBool", "Cycles", "车削正式程序用固定循环（G71 / G70 / G76；FANUC、广数）", False)
        _add(obj, "App::PropertyBool", "Tailstock", "车：用尾座顶尖顶住右端（细长轴；ADR-0322）", False)
        _add(obj, "App::PropertyString", "TurnMode", "上次同步装夹时的干法（single / twin；ADR-0106 C4d）", "single", hidden=True)
        _add(obj, "App::PropertyString", "QualityOps", "质量：工厂的工序号，每个程序（每次装夹）一个，逗号分隔，按程序顺序（推送质量服务器用，ADR-0265 65b）", "")
        _add(obj, "App::PropertyStringList", "QualityChars", "质量：特性对应，一行一个“气泡号: 特征名, 特征名”——由人指定，不猜（ADR-0265 65b）")
        _add(obj, "App::PropertyString", "QualitySent", "质量：上次发出时每道工序的程序哈希、刀、夹具（JSON；比出换刀、换程序、换夹具就开首件，ADR-0265 65c）",
             "", hidden=True)
        _add(obj, "App::PropertyString", "DraftInfo", "起草者与 AI 记录（JSON：by、source_kind、总说明、AI 记录路径与最后一条哈希；ADR-0163 第 1、3 节）",
             "", hidden=True)

    def onDocumentRestored(self, obj):
        self.setup(obj)
        _ensure_vp(obj, "JobVP")

    def onChanged(self, obj, prop):
        if prop in ("PathColoring", "PathRapids") and getattr(obj, "Group", None) is not None:   # 换显示方式：重画所有工序的线框（ADR-0325）
            for st in setups(obj):
                for op in ops(st):
                    op.Shape = path_shape(op)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class SetupProxy:
    Type = "WqCamSetup"

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        _add(obj, "App::PropertyString", "Side", "车：right 第一次装夹 / left 调头；铣：1、2…")
        _add(obj, "App::PropertyString", "Frame", "3+2 倾斜面（JSON：工件坐标的原点、X、Z 方向；空 = 不倾斜，ADR-0106 C2a）", "", hidden=True)
        _add(obj, "App::PropertyInteger", "Channel", "两个刀架时这次装夹由哪个通道干（1 主主轴、2 副主轴；0 = 单通道，ADR-0106 C4d）", 0, readonly=True)

    def onDocumentRestored(self, obj):
        self.setup(obj)
        _ensure_vp(obj, "SetupVP")

    def dumps(self):
        return None

    def loads(self, state):
        return None


class OpProxy:
    Type = "WqCamOp"

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        _add(obj, "App::PropertyString", "OpKind", "工序类型：车 rough / finish / groove / thread / drill / bore；铣 pocket / profile / drill")
        _add(obj, "App::PropertyInteger", "FeatureIndex", "第几个槽 / 螺纹（零件数据里的序号）", -1)
        _add(obj, "App::PropertyString", "ToolId", "刀具库里的刀具 id")
        _add(obj, "App::PropertyInteger", "ToolNumber", "刀号 T", 1)
        _add(obj, "App::PropertyFloat", "Vc", "切削速度 vc m/min")
        _add(obj, "App::PropertyFloat", "Feed", "进给：车 f mm/r；铣 fz mm/齿")
        _add(obj, "App::PropertyFloat", "Ap", "切深 ap mm（0 = 不适用）")
        _add(obj, "App::PropertyFloat", "StepOver", "铣型腔行距（占刀径的比例）")
        _add(obj, "App::PropertyLinkSubList", "Geometry", "点选的面（铣：型腔底面、孔；空 = 自动找）")
        _add(obj, "App::PropertyEnumeration", "Status", "草稿 / 已确认")
        if not obj.getEnumerationsOfProperty("Status"):
            obj.Status = STATUS
        _add(obj, "App::PropertyString", "Reason", "起草理由")
        _add(obj, "App::PropertyString", "QualityFeatures", "质量：这道工序加工零件上的哪些特征（特征名，逗号分隔；与作业的特性对应用同一套名字，ADR-0265 65b）", "")
        _add(obj, "App::PropertyString", "Check", "参数核对结论")
        _add(obj, "App::PropertyString", "Edits", "刀路编辑（JSON：反向、重排、删段、截取；每次重算刀路后按顺序重新套用，ADR-0236）", "[]", readonly=True)
        _add(obj, "App::PropertyString", "ParamSrc", "起草时每个数与出处（JSON：vc / feed / ap / stepover → [值, rule|teach|ai|learned|human]；ADR-0163 第 2 节）",
             "", hidden=True)
        _add(obj, "App::PropertyString", "Cert", "学习型推荐的认证与在本作业的适用结论（JSON；ADR-0163 第 1 节）", "", hidden=True)
        _add(obj, "App::PropertyString", "ConfirmedBy", "确认人", readonly=True)
        _add(obj, "App::PropertyString", "ConfirmedAt", "确认时间（UTC）", readonly=True)
        # 余量与分层、高度与进退刀（ADR-0106 Q3a；0 = 用缺省值）
        _add(obj, "App::PropertyFloat", "AllowRadial", "粗加工留的径向余量 mm（0 = 缺省：车 0.5、镗 0.3；铣：侧壁余量，0 = 不留）")
        _add(obj, "App::PropertyFloat", "AllowAxial", "粗车留的轴向余量 mm（0 = 缺省 0.1）")
        _add(obj, "App::PropertyFloat", "Clearance", "安全距离 mm：快移到离工件这么远再切（0 = 缺省 2）")
        _add(obj, "App::PropertyFloat", "Retract", "退刀量 mm：每层切完斜着退开（0 = 缺省 0.5）")
        # 高效车削（ADR-0255）：只对车削粗车 rough 有用
        _add(obj, "App::PropertyString", "TurnStrategy", "粗车方式：空 = 常规分层（往 −Z 车）；prime = 全向反向纵车（从轴肩切入、往 +Z 车出，ADR-0255）")
        _add(obj, "App::PropertyFloat", "KappaPrime", "全向反向纵车：刀片朝 +Z 走刀那条刃的主偏角（度，照刀具样本填；选 prime 必填）")
        _add(obj, "App::PropertyFloat", "Hex", "全向反向纵车：最大切屑厚度 hex mm（0 = 不用，进给按 Feed；大于 0 时进给 = hex ÷ sin κ）")
        _add(obj, "App::PropertyFloat", "ApVary", "变切深比例（0 ~ 0.5；0 = 每层同一切深；大于 0 时各层切深轮流取 ap、ap ×（1 − 比例），分散沟槽磨损，ADR-0255）")
        _add(obj, "App::PropertyBool", "WearComp", "磨损模式刀补——外轮廓：圆弧切入前、切出后各加一段直线，G41 / G42 开、G40 关，D 号只放磨损（ADR-0225）；"
             "精车外圆、镗孔：G42 / G41 开、G40 关，刀补号的刀尖 R 只放磨损（ADR-0227）")
        _add(obj, "App::PropertyString", "HoleData", "铣：这道孔工序加工哪些孔（JSON：直径、孔表，程序坐标）", "{}", hidden=True)
        _add(obj, "App::PropertyString", "Engrave", "刻字 / 刻线：刻什么（JSON：text、font、size、x、y、angle、z、depth、mode = trace | vcarve；"
             "点选的边放 Geometry，ADR-0241）", "{}", hidden=True)
        _add(obj, "App::PropertyFloat", "DeburrWidth", "倒角：点选的是边（去毛刺）时倒多宽 mm，在上面那个平面上量（0 = 缺省 0.3，ADR-0382）", 0.0)
        _add(obj, "App::PropertyFloat", "WrapRadius", "刻字缠绕到圆柱面上：圆柱半径 mm（0 = 平面刻字）。文字按展开面摆（X 沿 A 轴、Y 是圆柱面上的弧长），四轴立加 A 轴平行 X；点“从选中的圆柱面取”按选的面填（ADR-0378）", 0.0)
        _add(obj, "App::PropertyString", "Moves", "刀路（JSON，中间格式）", hidden=True)
        _add(obj, "App::PropertyString", "Spindle", "主轴（JSON：rpm 或 css）", hidden=True)
        _add(obj, "App::PropertyString", "Frame", "倾斜面工序的工作平面（JSON，刀路是平面坐标；重算刀路时按装夹的倾斜面定，平面 Z0 在零件沿法向的最高处）",
             "", hidden=True)
        # 五轴联动（ADR-0106 C3d）：只对 swarf5 / surface5 / curve5 有用
        _add(obj, "App::PropertyFloat", "Lead", "五轴：前倾角（度，刀轴往走刀方向或固定方向倒）——先前倾、再侧倾（ADR-0188）")
        _add(obj, "App::PropertyFloat", "Tilt", "五轴：侧倾角（度，往走刀方向左侧倒）——在前倾之后倒（先前倾、再侧倾）")
        _add(obj, "App::PropertyString", "AxisMode", "五轴曲面 / 沿曲线：刀轴策略（空 = 按前倾、侧倾；toward_point / away_point / toward_line / away_line = "
             "刀轴指向点 / 背离点 / 指向线 / 背离线，fixed = 固定方向，interp = 关键刀位插值；ADR-0188、ADR-0244）")
        _add(obj, "App::PropertyString", "AxisRef", "五轴：刀轴策略的参考（JSON，工件坐标）：点 [x, y, z]；线 [[x, y, z], [dx, dy, dz]]；方向 [dx, dy, dz]；"
             "插值 [[[x, y, z], [ax, ay, az]], …]")
        _add(obj, "App::PropertyFloat", "TiltMin", "五轴：刀轴与 +Z 夹角下限（度，0 = 不限，ADR-0244）")
        _add(obj, "App::PropertyFloat", "TiltMax", "五轴：刀轴与 +Z 夹角上限（度，0 = 不限；与法向夹角冲突时以它为准）")
        _add(obj, "App::PropertyFloat", "NormalMax", "五轴：刀轴与曲面法向最大夹角（度，0 = 不限）")
        _add(obj, "App::PropertyString", "LeadDir", "五轴：固定前倾方向（空 = 跟走刀方向；x / y = 往工件 +X / +Y 倒，之字形用）")
        _add(obj, "App::PropertyFloat", "Below", "五轴侧刃铣：刀尖比直纹面底边再往下伸（mm）")
        _add(obj, "App::PropertyFloat", "Depth5", "五轴沿曲线：往面里进给的深度（mm）")
        _add(obj, "App::PropertyFloat", "PoleMin", "五轴：刀轴离回转轴至少几度（让开奇异点；0 = 不让）")
        _add(obj, "App::PropertyBool", "AvoidCollision", "五轴：刀杆、刀柄碰零件时自动加大倾角")
        # 叶轮流道（ADR-0261）：只对 impeller5 有用
        _add(obj, "App::PropertyString", "ImpMode", "叶轮流道：rough = 流道开粗，hub = 轮毂精加工，blade = 叶片精加工（两侧叶片面）", "hub")
        _add(obj, "App::PropertyInteger", "BladeCount", "叶轮流道：叶片数（0 = 按零件的回转对称自动找）", 0)
        _add(obj, "App::PropertyBool", "ImpAll", "叶轮流道：所有流道都加工（不勾只加工点的这一个流道）", True)
        _add(obj, "App::PropertyFloat", "Allowance5", "叶轮流道：轮毂、叶片面留的余量（mm）")
        _add(obj, "App::PropertyFloat", "StepDown5", "叶轮流道开粗：每层离轮毂的高度差（mm，0 = 刀具半径）")
        # 平行精加工（ADR-0263）：只对 parallel 有用
        _add(obj, "App::PropertyFloat", "PassAngle", "平行精加工：行的方向（度，从 +X 量起；小于 0 = 沿零件长边）", -1.0)
        _add(obj, "App::PropertyFloat", "SlopeFrom", "平行 / 等高 / 等残高精加工：只铣坡度从这个角度起的面（度，0 = 水平）", 0.0)
        _add(obj, "App::PropertyFloat", "SlopeTo", "平行 / 等高 / 等残高精加工：只铣坡度到这个角度为止的面（度，90 = 竖直）", 90.0)
        _add(obj, "App::PropertyString", "PassDir", "平行精加工：both = 往复，one_way = 都沿行的方向（顺铣），other_way = 都反过来", "both")
        _add(obj, "App::PropertyBool", "CrossPass", "平行精加工：再加一组转 90° 的行（减小残留）", False)
        _add(obj, "App::PropertyString", "PassUpDown", "平行精加工：上下坡（both = 都切，down = 只下坡，up = 只上坡；ADR-0358）", "both")
        _add(obj, "App::PropertyInteger", "DepthPasses", "平行精加工：多层，分几层铣到底（1 = 一层；上面各层 = 最终刀路抬高 k × 层深；ADR-0358）", 1)
        _add(obj, "App::PropertyFloat", "DepthStep", "平行精加工：多层层深（mm）", 0.0)
        # 等高精加工（ADR-0264）：只对 contour 有用
        _add(obj, "App::PropertyBool", "AddCuts", "等高精加工：缓处两层沿面距离超过行距的地方加层", True)
        _add(obj, "App::PropertyBool", "FlatCuts", "等高精加工：加层也不够的平缓处、平面用平行往复补刀", True)
        _add(obj, "App::PropertyString", "CutDir", "等高精加工：climb = 顺铣，conventional = 逆铣", "climb")
        _add(obj, "App::PropertyFloat", "MinStepDown", "等高精加工：缓处加层最小层深（mm；0 = 层深的 1/16）", 0.0)
        _add(obj, "App::PropertyLinkList", "ProjectSketches", "投影精加工：要投影的曲线（草图，开口、封闭的线都行；ADR-0363）；混合精加工：两条引导线（两个草图，各一条线；ADR-0370）")
        _add(obj, "App::PropertyLinkList", "ProjectOps", "投影精加工：要投影的二维刀路（本装夹里排在前面的工序，取它的连续切削段；ADR-0371）")
        _add(obj, "App::PropertyFloat", "ProjectDepth", "投影精加工：刻入深度（mm，0 = 刀尖贴着表面；> 0 = 沿刀轴刻进去）", 0.0)
        _add(obj, "App::PropertyString", "BlendMode", "混合精加工：along = 沿引导线从第一条渐变到第二条，across = 横跨两条引导线（ADR-0370）", "along")
        _add(obj, "App::PropertyString", "FlowDir", "流线精加工：沿哪个参数方向走（u / v，另一个方向按行距排；ADR-0364）", "u")
        _add(obj, "App::PropertyString", "ZOrder", "等高精加工：顺序（level = 按层，area = 按岛，一个岛从上铣到底再换下一个；ADR-0359）", "level")
        # 陡缓分区（ADR-0269）：只对 steep_shallow、rest_finish 有用；缺省值 = 原来的做法
        _add(obj, "App::PropertyFloat", "Threshold", "陡缓分区：分界角（度，坡度不小于它的地方算陡区）", 45.0)
        _add(obj, "App::PropertyFloat", "OverlapDist", "陡缓分区：陡区、缓区各往外扩的重叠距离（mm，0 = 行距）", 0.0)
        _add(obj, "App::PropertyFloat", "WallClear", "陡缓分区：缓区平行刀路离陡壁的距离（mm）", 0.0)
        _add(obj, "App::PropertyString", "StepDownMode", "陡缓分区：陡区层深（cusp = 按坡度恒残高，fixed = 固定层深）", "cusp")
        _add(obj, "App::PropertyFloat", "StepDownFix", "陡缓分区：固定层深（mm）", 0.0)
        _add(obj, "App::PropertyString", "ShallowType", "陡缓分区：缓区刀路（parallel = 平行，scallop = 等残高）", "parallel")
        _add(obj, "App::PropertyBool", "Continuous", "陡缓分区：连续螺旋——陡区相邻两层接成螺旋；缓区走等残高时缓区的圈也接（少抬刀；ADR-0368）", False)
        _add(obj, "App::PropertyBool", "SteepFirst", "陡缓分区：先铣陡区再铣缓区（不勾 = 先缓后陡）", True)
        _add(obj, "App::PropertyString", "SteepOrder", "陡缓分区：陡区顺序（level = 按层，region = 一面墙铣到底再换下一面）", "level")
        # 等残高（ADR-0270）：前三项只对 scallop 有用，后两项也对陡缓分区、三维残料精加工的缓区等残高有用；缺省值 = 原来的做法
        _add(obj, "App::PropertyString", "ScallopOrder", "等残高：里外顺序（outside_in = 从外往里，inside_out = 从里往外，shortest = 最短路程）", "outside_in")
        _add(obj, "App::PropertyString", "ScallopDir", "等残高：走刀方向（any = 不限，climb = 顺铣，conventional = 逆铣，both = 往复）", "any")
        _add(obj, "App::PropertyInteger", "ScallopPasses", "等残高：只沿边界走几圈（0 = 不限，铺满）", 0)
        _add(obj, "App::PropertyFloat", "SmoothDist", "等残高：偏置倒圆距离（mm，每点离原圈不超过它；0 = 不倒圆）", 0.0)
        _add(obj, "App::PropertyBool", "ScallopSpiral", "等残高：连续螺旋（相邻两圈接成一条螺旋，不再一圈圈下刀换行；不能和往复同用；ADR-0367）", False)
        _add(obj, "App::PropertyBool", "ScallopJunction", "等残高：交汇处补刀（几股偏置碰头处再出一层，残留高度不超过设定值）", False)
        # 清根（ADR-0271）：只对 pencil 有用；缺省值 = 原来的做法
        _add(obj, "App::PropertyFloat", "PencilAngle", "清根：双切角（度，刀两个接触点法向夹角超过它算折痕）", 20.0)
        _add(obj, "App::PropertyFloat", "PencilOverthick", "清根：加厚（mm，找折痕时刀加厚，用来找比刀尖圆角大的内圆角）", 0.0)
        _add(obj, "App::PropertyInteger", "PencilOffsets", "清根：两侧各偏置几条（间距 = 行距）", 0)
        _add(obj, "App::PropertyString", "PencilOrder", "清根：里外顺序（shortest = 最短路程，inside_out = 从中线往外，outside_in = 从外往中线）", "shortest")
        _add(obj, "App::PropertyString", "PencilDir", "清根：走刀方向（any = 不限，climb = 顺铣，conventional = 逆铣，both = 往复）", "any")
        _add(obj, "App::PropertyString", "PencilUpDown", "清根：只下坡/只上坡（both = 都切，down = 只往下切，up = 只往上切）", "both")
        _add(obj, "App::PropertyBool", "PencilUnlimited", "清根：不限偏置，两侧偏到加厚刀留下的残料区外为止（要写加厚；ADR-0360）", False)
        _add(obj, "App::PropertyFloat", "PencilSlopeFrom", "清根：坡度范围起（度，按清根线本身的倾角，0° 水平；ADR-0360）", 0.0)
        _add(obj, "App::PropertyFloat", "PencilSlopeTo", "清根：坡度范围止（度，90° 竖直；ADR-0360）", 90.0)
        # 残料来源（ADR-0266）：对 rest3d、三维残料精加工 rest_finish（ADR-0272）、残料清角 rest（ADR-0275）有用
        _add(obj, "App::PropertyString", "RestSource", "残料按什么算（ops = 前面的工序，ref = 参考刀；残料清角另有 stock = 在制毛坯，ADR-0275）", "ops")
        _add(obj, "App::PropertyFloat", "RefDiameter", "三维残料开粗 / 精加工：参考刀直径（mm，残料来源 = 参考刀时用）")
        _add(obj, "App::PropertyFloat", "RefCornerR", "三维残料开粗 / 精加工：参考刀刀尖圆角（mm，0 = 平底，等于半径 = 球头）")
        # 三维残料精加工（ADR-0272）：只对 rest_finish 有用；缺省值 = 原来的做法
        _add(obj, "App::PropertyFloat", "RestThickness", "三维残料精加工：检测下限（mm，两把刀留下的面差超过它才算残料；0 = 5 倍公差）", 0.0)
        _add(obj, "App::PropertyString", "RestPattern", "三维残料精加工：刀路样式（steep_shallow = 陡缓分区，along = 顺角，across = 横角）", "steep_shallow")
        # 三维开粗、三维残料开粗（ADR-0273）：只对 rough3d / rest3d 有用；缺省值 = 原来的做法
        _add(obj, "App::PropertyString", "RoughOrder", "三维开粗：排序（depth = 按层，area = 按区域，一个型腔铣到底再换下一个）", "depth")
        _add(obj, "App::PropertyString", "RampType", "三维开粗：下刀方式（helix = 螺旋下刀，plunge = 直插，predrill = 先在下刀点钻孔再直插，钻头用 LinkPredrill* 属性）", "helix")
        _add(obj, "App::PropertyFloat", "RampAngle", "三维开粗：螺旋角（度）", 2.0)
        _add(obj, "App::PropertyFloat", "RampDia", "三维开粗：螺旋最大直径（mm，0 = 自动）", 0.0)
        _add(obj, "App::PropertyFloat", "RampClear", "三维开粗：从上一层上方多高开始下刀（mm）", 0.5)
        _add(obj, "App::PropertyFloat", "StayDown", "三维开粗：不抬刀最大距离（mm，0 = 3 倍刀径）", 0.0)
        _add(obj, "App::PropertyFloat", "LiftHeight", "三维开粗：已清区域里换位时抬多高（mm）", 0.5)
        _add(obj, "App::PropertyBool", "FeedOpt", "三维开粗：拐角降速", False)
        _add(obj, "App::PropertyFloat", "FeedOptAngle", "三维开粗：拐角降速——方向变化超过多少度算拐角", 10.0)
        _add(obj, "App::PropertyFloat", "FeedOptDist", "三维开粗：拐角降速——拐角前多远开始降（mm）", 2.0)
        _add(obj, "App::PropertyFloat", "FeedOptPct", "三维开粗：拐角降速——降到切削进给的百分之几", 50.0)
        # 2.5 轴工序的刀路连接（ADR-0274）：只对面铣、型腔、残料清角、外轮廓有用；缺省值 = 原来的做法
        _add(obj, "App::PropertyString", "LinkEntry", "连接：下刀方式（plunge = 直插，helix = 螺旋，放不下改斜线；ramp = 沿路径来回斜线；predrill = 先在下刀点钻孔再直插）", "plunge")
        _add(obj, "App::PropertyString", "LinkPredrillTool", "连接：预钻孔用的钻头（刀具库 id，直径不大于铣刀；ADR-0297）", "")
        _add(obj, "App::PropertyInteger", "LinkPredrillNumber", "连接：预钻孔钻头的刀号 T（0 = 自动：同一把钻头用过的刀号，没有就取下一个空号）", 0)
        _add(obj, "App::PropertyFloat", "LinkPredrillExtra", "连接：预钻孔比最深的下刀点再深多少（mm，0 = 钻尖到下刀深度）", 0.0)
        _add(obj, "App::PropertyFloat", "LinkPredrillPeck", "连接：预钻孔啄钻每次进刀（mm，0 = 一次钻到底 G81）", 0.0)
        _add(obj, "App::PropertyFloat", "LinkRampAngle", "连接：螺旋 / 斜线角（度）", 2.0)
        _add(obj, "App::PropertyFloat", "LinkHelixDia", "连接：螺旋直径（mm，0 = 自动：刀径，放不下试半个刀径）", 0.0)
        _add(obj, "App::PropertyBool", "LinkFeedHeight", "连接：进给高度——快速下到已铣料面上方再进给（不从安全高度一路慢速下刀）", False)
        _add(obj, "App::PropertyFloat", "LinkClear", "连接：料面上方的安全距离（mm，进给高度、最小抬刀用）", 1.0)
        _add(obj, "App::PropertyFloat", "LinkStayDown", "连接：不抬刀最大距离（mm，0 = 都抬刀；只在料已铣掉的地方平移）", 0.0)
        _add(obj, "App::PropertyFloat", "LinkSmoothR", "连接：拐角圆滑半径（mm，0 = 不圆滑；只圆滑不过切、不留料的拐角，ADR-0389）", 0.0)
        _add(obj, "App::PropertyString", "LinkRetract", "连接：抬刀方式（full = 回安全高度，minimum = 只抬到料面上方安全距离）", "full")
        _add(obj, "App::PropertyFloat", "LinkLeadR", "连接：外轮廓切入切出圆弧半径（mm，0 = 刀具半径）", 0.0)
        _add(obj, "App::PropertyBool", "OpenEdges", "型腔、残料清角：开放边（外侧没有高出底面的料）往外扩一个刀半径，铣出零件（ADR-0277）", True)
        _add(obj, "App::PropertyFloat", "FinishWall", "型腔：侧壁精修量 mm（与底面精修量都 > 0 时开粗多留这么多，最后沿壁精修一圈；0 = 不分开精修，ADR-0283）", 0.0)
        _add(obj, "App::PropertyFloat", "FinishFloor", "型腔：底面精修量 mm（与侧壁精修量都 > 0 时开粗多留这么多，最后单铣一层底面；0 = 不分开精修，ADR-0283）", 0.0)
        _add(obj, "App::PropertyInteger", "FinishPasses", "型腔：侧壁精修刀数（侧壁精修量平均分几刀，由外往里，ADR-0304）", 1)
        _add(obj, "App::PropertyBool", "FinishSpring", "型腔：光刀（侧壁精修最后一刀原样再走一遍）", False)
        _add(obj, "App::PropertyFloat", "FinishFeed", "型腔：精修进给 mm/min（底面、侧壁精修的水平进给；0 = 同开粗）", 0.0)
        _add(obj, "App::PropertyFloat", "FinishWallStepDown", "型腔：侧壁精修每层切深 mm（0 = 整个深度一刀）", 0.0)
        _add(obj, "App::PropertyString", "FacePattern", "面铣：走刀方式（keep = 沿用原来的之字形 + 沿边一圈，zigzag = 之字形，oneway = 单向，spiral = 回字形从外往里，spiral_out = 回字形从里往外；ADR-0285、0287、0305）", "keep")
        _add(obj, "App::PropertyFloat", "FaceAngle", "面铣：走刀角度 °（0 = 沿 X；之字形 / 单向才用）", 0.0)
        _add(obj, "App::PropertyFloat", "FaceFinishStep", "面铣：最后一刀精铣吃刀量 mm（0 = 不单独精铣，ADR-0285）", 0.0)
        _add(obj, "App::PropertyFloat", "FaceFinishFeed", "面铣：精铣进给 mm/min（0 = 同粗铣）", 0.0)
        _add(obj, "App::PropertyFloat", "FaceCornerR", "面铣：回字形转角倒圆半径 mm（0 = 尖角；自动不超过不留料的上限，ADR-0303）", 0.0)
        _add(obj, "App::PropertyString", "BoreRetract", "精镗孔：退刀方式（orient = 主轴定向、刀尖偏移后快退 G76，stop = 主轴停后快退 G86，"
             "feed = 进给退出 G85；ADR-0288）", "orient")
        _add(obj, "App::PropertyFloat", "BoreShift", "精镗孔：G76 孔底刀尖偏移量 mm（让刀尖离开孔壁，常用 0.1 左右；方向由机床参数定，ADR-0288）", 0.1)
        _add(obj, "App::PropertyFloat", "BoreDwell", "精镗孔：孔底暂停 s（只配进给退出，> 0 写 G89；ADR-0289）", 0.0)
        _add(obj, "App::PropertyFloat", "BackOffset", "背镗：镗杆偏心距 mm（刀具样本上有；穿孔时主轴定向后朝刀尖反面偏移这么多，0 = 没填，ADR-0293）", 0.0)
        _add(obj, "App::PropertyFloat", "BackEdge", "背镗：刀刃高度 mm（刀杆底到主切削刃，刀具样本上有；0 = 没填）", 0.0)
        _add(obj, "App::PropertyFloat", "BackDwell", "背镗：沉孔顶暂停 s（0 = 不暂停）", 0.0)
        _add(obj, "App::PropertyString", "ThreadHand", "攻丝 / 铣螺纹：旋向 right = 右旋，left = 左旋（模型上不画螺纹，要人定；ADR-0294）", "right")
        _add(obj, "App::PropertyInteger", "ThreadStarts", "铣螺纹：头数（多头螺纹导程 = 头数 × 螺距，模型上不画螺纹，要人定；ADR-0310）", 1)
        _add(obj, "App::PropertyString", "ThreadForm",
             "铣螺纹：牙型 iso = 普通 60°，npt = NPT 锥 1:16，r = 55° 锥 R / Rc 1:16，g = 55° 圆柱 G / Rp（直径按螺纹顶处大径；ADR-0311）", "iso")
        _add(obj, "App::PropertyString", "ChainSide", "按链铣轮廓：刀在链的哪一侧 auto = 自动（走没有墙的一边）/ left / right（沿第一条选的边的方向）/ "
             "outside / inside（封闭链）/ on（刀心在链上），ADR-0300", "auto")
        _add(obj, "App::PropertyBool", "ChainLead", "按链铣轮廓：切入切出圆弧（碰零件自动缩小半径、还碰就直插；ADR-0301）", True)
        _add(obj, "App::PropertyFloat", "ChainLeadR", "按链铣轮廓：切入切出圆弧半径 mm（0 = 刀具半径；ADR-0301）", 0.0)
        _add(obj, "App::PropertyBool", "ChainRamp", "按链铣轮廓：斜线下刀（封闭链沿轮廓螺旋、开放链来回之字；ADR-0302）", False)
        _add(obj, "App::PropertyFloat", "ChainRampDeg", "按链铣轮廓：斜线下刀最大角度 °（0–30；ADR-0302）", 2.0)
        _add(obj, "App::PropertyString", "ChainDir", "按链铣轮廓：走刀方向 climb = 顺铣 / conventional = 逆铣（刀心在链上时 = 链顺序 / 反过来；ADR-0339）", "climb")
        _add(obj, "App::PropertyString", "ChainStart", "按链铣轮廓：起点——零件上的顶点名（如 Vertex7）或坐标 X… Y…（零件坐标 mm，ADR-0346），空 = 自动；只改离它最近的那条链（ADR-0339）", "")
        _add(obj, "App::PropertyString", "ChainWindow", "按链铣轮廓（窗口框选）：窗口多边形 X Y; X Y; X Y…（零件坐标 mm；2 个点 = 矩形对角），空 = 用选中的边（ADR-0353）", "")
        _add(obj, "App::PropertyString", "ChainWindowHow", "按链铣轮廓（窗口框选）：判法 in = 框内 / in_cross = 框内 + 相交 / cross = 相交 / out_cross = 框外 + 相交 / out = 框外（ADR-0353）", "in")
        _add(obj, "App::PropertyString", "ChainZRange", "按链铣轮廓：高度范围“低 高”（零件坐标 mm），只留整条落在范围里的边；空 = 不筛；只对窗口框选、三维链有用（ADR-0356）", "")
        _add(obj, "App::PropertyString", "ChainMode", "按链铣轮廓：怎么接链 auto = 点一条沿相连的边自动接（遇分叉停）/ window = 只用选中的水平边（窗口框选，别的丢掉，不往外接；ADR-0346）/ 3d = 三维链（刀尖沿边的高度走，ADR-0347）", "auto")
        _add(obj, "App::PropertyFloat", "ChainDepth", "按链铣轮廓（三维链）：下压深度 mm——刀尖比边低这么多（倒角刀去毛刺写倒角深度；只在三维链用，ADR-0347）", 0.0)
        _add(obj, "App::PropertyFloat", "ChainStep3d", "按链铣轮廓（三维链）：每层下压 mm——下压深度分几层走（0 = 一层走完；ADR-0352）", 0.0)
        _add(obj, "App::PropertyFloat", "TapPeck", "攻丝：啄式每次攻进深度 mm（每次反转退回 R 平面排屑；0 = 一次攻到底，ADR-0295）", 0.0)
        _add(obj, "App::PropertyFloat", "TapPeckRetract", "攻丝：断屑退刀距离 mm（啄式每刀只反转退这么多，最后一刀退回 R；0 = 每次退回 R 排屑，ADR-0306）", 0.0)
        # 三维精加工的加工边界（ADR-0268）：九道三维精加工；三维开粗、三维残料开粗也用（ADR-0273，接触点、选中面、只在接触处走刀除外）
        _add(obj, "App::PropertyString", "BoundaryMode", "加工边界：none = 不加，box = 零件外形框，silhouette = 零件影子，curves = 选中的草图", "none")
        _add(obj, "App::PropertyLinkList", "BoundarySketches", "加工边界：用这些草图里的封闭线（边界 = 选中的草图时）")
        _add(obj, "App::PropertyString", "Containment", "加工边界：center = 刀心在边界上，inside = 整把刀在边界里，outside = 刀刃可压到边界外", "center")
        _add(obj, "App::PropertyFloat", "BoundaryOffset", "加工边界：附加偏置（mm；正 = 往外推，刀在边界里时往里推）", 0.0)
        _add(obj, "App::PropertyBool", "ContactPoint", "加工边界：按刀与零件的接触点判边界（不按刀心）", False)
        _add(obj, "App::PropertyLinkList", "AvoidSketches", "加工边界：避让区域（这些草图的封闭线围成的地方整把刀不进去）")
        _add(obj, "App::PropertyLinkSubList", "SurfFaces", "加工边界：选中的面")
        _add(obj, "App::PropertyString", "SurfMode", "加工边界：选中面怎么用（none = 不用，touch = 只铣选中面，avoid = 避开选中面）", "none")
        _add(obj, "App::PropertyFloat", "AvoidClear", "加工边界：避让间隙（mm，避让区域、避开的面）", 0.0)
        _add(obj, "App::PropertyString", "AvoidLink", "加工边界：2.5 轴工序碰到避让区 lift = 抬刀越过，around = 在切削深度绕过去（ADR-0345）", "lift")
        _add(obj, "App::PropertyBool", "ContactOnly", "加工边界：只在刀接触零件的地方走刀", False)
        _add(obj, "App::PropertyFloat", "BAngle", "B 轴车削：算出来 B 转的角度（度，自动挑的；0 = 不转，ADR-0106 C4d）", 0.0, readonly=True)
        # 测头测量（ADR-0245）：只对 probe 有用
        _add(obj, "App::PropertyString", "ProbeAction", "测头：测完做什么（set_wcs = 改本工位的工件零点，inspect = 只测量）", "set_wcs")
        _add(obj, "App::PropertyFloat", "ProbeTol", "测头：只测量时的尺寸公差（mm，雷尼绍 H）")
        _add(obj, "App::PropertyFloat", "ProbeFeed", "测头：保护定位进给（mm/min）", PROBE_FEED)
        _add(obj, "App::PropertyString", "ProbeChars", "测头：只测量时各测量项对应的图纸特性气泡号，逗号分隔，按测量项顺序（写了的结果打印出来回传质量，ADR-0265 65d）", "")
        _add(obj, "App::PropertyString", "ProbeData", "测头：测量项（JSON，程序坐标；重算时按点选的面定）", hidden=True)

    def onDocumentRestored(self, obj):
        self.setup(obj)
        _ensure_vp(obj, "OpVP")

    def execute(self, obj):
        obj.Shape = path_shape(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class _VP:
    icon = ""

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        from pathlib import Path

        p = Path(__file__).resolve().parents[1] / "gui" / "icons" / self.icon
        return str(p) if p.is_file() else ""

    def claimChildren(self):
        return list(getattr(self.Object, "Group", []) or [])

    def doubleClicked(self, vobj):
        from freecad_addon.gui import cam_tree_panels

        cam_tree_panels.edit(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


class JobVP(_VP):
    icon = "wq-cam-job.svg"


class SetupVP(_VP):
    icon = "wq-cam-setup.svg"


class OpVP(_VP):
    icon = "wq-cam-op.svg"

    def attach(self, vobj):
        super().attach(vobj)
        self.recolor()

    def updateData(self, obj, prop):
        if prop == "Shape":
            self.recolor()

    def onChanged(self, vobj, prop):
        if prop == "LineWidth" and getattr(self, "_dash_style", None) is not None:
            self._dash_style.lineWidth = float(vobj.LineWidth)

    def redash(self):
        """快移层（ADR-0374）：一个 SoSeparator（基色、屏幕空间虚线 RAPID_PATTERN、快移色），挂在每种显示模式下，
        跟着对象显隐；点 = rapid_geometry"""
        from pivy import coin

        from analysis.cam import path_display as PD

        vo = self.Object.ViewObject
        if getattr(self, "_dash", None) is None:
            sep = coin.SoSeparator()
            sep.setName("WQRapidDash")
            lm = coin.SoLightModel()
            lm.model = coin.SoLightModel.BASE_COLOR
            mat = coin.SoMaterial()
            mat.diffuseColor.setValue(*PD.TYPE_COLORS["rapid"])
            st = coin.SoDrawStyle()
            st.style = coin.SoDrawStyle.LINES
            st.linePattern = RAPID_PATTERN
            st.lineWidth = float(getattr(vo, "LineWidth", 2.0))
            self._dash_coords, self._dash_lines, self._dash_style = coin.SoCoordinate3(), coin.SoLineSet(), st
            for n in (lm, mat, st, self._dash_coords, self._dash_lines):
                sep.addChild(n)
            self._dash = sep
        sw = vo.SwitchNode                            # 显示模式在 attach 之后才建：每次补挂一遍
        for i in range(sw.getNumChildren()):
            if sw.getChild(i).findChild(self._dash) < 0:
                sw.getChild(i).addChild(self._dash)
        lines = rapid_geometry(self.Object)
        pts = [(p.x, p.y, p.z) for a, b in lines for p in (a, b)]
        self._dash_coords.point.setNum(0)
        if pts:
            self._dash_coords.point.setValues(0, len(pts), pts)
        self._dash_lines.numVertices.setNum(0)
        if lines:
            self._dash_lines.numVertices.setValues(0, len(lines), [2] * len(lines))

    def recolor(self):
        """线框逐边上色（ADR-0325）：边数对不上（刚建、刀路还没算）就用一色"""
        try:
            vo = self.Object.ViewObject
            n = len(self.Object.Shape.Edges)
            cols = path_colors(self.Object) if n else []
            if cols and len(cols) == n:
                vo.LineColorArray = [tuple(c) for c in cols]
            self.redash()
        except Exception as exc:  # noqa: BLE001 — 显示失败不影响刀路
            import FreeCAD

            FreeCAD.Console.PrintLog(f"问渠CAM 刀路上色：{exc}\n")

    def claimChildren(self):
        return []

    def getIcon(self):
        draft = getattr(self.Object, "Status", "") == "草稿"
        self.icon = "wq-cam-op-draft.svg" if draft else "wq-cam-op.svg"
        return super().getIcon()


def is_job(o) -> bool:
    return getattr(getattr(o, "Proxy", None), "Type", "") == JobProxy.Type


def is_setup(o) -> bool:
    return getattr(getattr(o, "Proxy", None), "Type", "") == SetupProxy.Type


def is_op(o) -> bool:
    return getattr(getattr(o, "Proxy", None), "Type", "") == OpProxy.Type


def job_of(o):
    for p in o.InList:
        if is_job(p):
            return p
        if is_setup(p):
            return job_of(p)
    return None


def setup_of(op):
    return next((p for p in op.InList if is_setup(p)), None)


def setups(job):
    return [o for o in job.Group if is_setup(o)]


def ops(setup):
    return [o for o in setup.Group if is_op(o)]


# ---------------------------------------------------------------- 新建
def _attach_vp(obj, vp_cls):
    if obj.ViewObject is not None:
        vp_cls(obj.ViewObject)


def _ensure_vp(obj, cls_name: str) -> None:
    """打开文档时补上显示对象（不开界面存的文档——例如随软件带的例子——没有 GuiDocument，界面里双击作业、工序打不开面板）。
    显示对象在文档读完后才建好，所以放到下一轮事件里补；已经有的不动。"""
    import FreeCAD

    if not getattr(FreeCAD, "GuiUp", False):
        return

    def go():
        try:
            vo = obj.ViewObject
        except Exception:  # noqa: BLE001 — 对象已删、文档已关
            return
        if vo is not None and not isinstance(getattr(vo, "Proxy", None), _VP):
            vp = globals()[cls_name](vo)
            vp.attach(vo)                  # 给已有的显示对象换代理时 FreeCAD 不再调 attach
    from PySide import QtCore

    QtCore.QTimer.singleShot(0, go)


@_undo_step("新建加工作业")
def new_job(doc, model, kind: str, *, machine: str | None = None, post: str = "fanuc", kienzle: str = "C45E",
            tool_library: str = "", threads: str = ""):
    """选中的零件 → 作业（车：读回转体轮廓；铣：零件包围盒当毛坯）+ 装夹"""
    from freecad_addon.fc import cam_doc

    ft = None
    if kind == "turn":                            # 先读轮廓，读不出来不建作业（平缝机卡点 ⑤：原来报错后留下空作业）
        try:
            ft = cam_doc.turn_features(model.Shape)
        except cam_doc.CamDocError:
            pl = cam_doc.turn_alignment(model.Shape)
            if pl is None:
                raise
            ft = cam_doc.turn_features(cam_doc.aligned(model.Shape, pl))   # 摆正后还读不出来就照样报错、不建作业
            model = _aligned_copy(doc, model, pl)
    job = doc.addObject("App::DocumentObjectGroupPython", "WqCamJob")
    JobProxy(job)
    _attach_vp(job, JobVP)
    job.Label = T("问渠CAM 作业：{}").format(model.Label)       # 名字按界面语言起（存进文档后就是用户数据）
    job.Model = model
    job.Kind = kind
    job.Machine = machine or ("EX-LATHE" if kind == "turn" else "EX-VMC")
    job.Post, job.Kienzle, job.ToolLibrary, job.Item = post, kienzle, tool_library, model.Label
    shape = model.Shape
    if kind == "turn":
        data = {"segments": ft["segments"], "chamfer_mm": ft["chamfer_mm"], "grooves": ft["grooves"],
                "bore": ft["bore"], "threads": _threads(threads), "z_right": ft["z_right"]}
        for key in ("bore_profile", "profile", "face_grooves"):
            if ft.get(key):
                data[key] = ft[key]
        job.Fixture = "15, 80"
        names = (("right", "右端（第一次装夹）"), ("left", "左端（调头装夹）"))
    else:
        from freecad_addon.fc import cam_fc

        bb = cam_fc.exact_bbox(shape)
        data = {"stock": {"box": [bb.XMin, bb.YMin, bb.XMax, bb.YMax], "top": 0.0, "height": bb.ZLength}, "z_top": bb.ZMax}
        job.Fixture = "10"
        names = (("1", "装夹 1"),)
    job.PartData = json.dumps(data, ensure_ascii=False)
    for side, label in names:
        s = doc.addObject("App::DocumentObjectGroupPython", "WqCamSetup")
        SetupProxy(s)
        _attach_vp(s, SetupVP)
        s.Side, s.Label = side, T(label)
        job.addObject(s)
    doc.recompute()
    return job


def _aligned_copy(doc, model, pl):
    """车削件轴线不沿 Z：建一个摆正的副本当作业的零件（轴线沿 Z、过原点；ADR-0322），原零件隐藏、不动。
    副本是那一刻的形状：原零件改了要重新建作业"""
    from freecad_addon.fc import cam_doc

    cp = doc.addObject("Part::Feature", model.Name + "_Turn")
    cp.Shape = cam_doc.aligned(model.Shape, pl)
    cp.Label = T("{}（车削摆正）").format(model.Label)
    if getattr(model, "ViewObject", None) is not None:
        model.ViewObject.Visibility = False
    return cp


def _wcs_matrix(M):
    """4×4（numpy 或嵌套列表）→ FreeCAD.Matrix"""
    import FreeCAD

    return FreeCAD.Matrix(*[float(v) for row in M for v in row])


def _wcs_pick(job, picks) -> dict:
    """三维视图里选的 [(对象, 子元素名)] → 原零件坐标里的 {"z": 面朝外的法向, "x": 直线边方向, "point": 顶点 / 圆心}（ADR-0332）。
    选的是现在的工件坐标副本时按记下的变换换回原零件坐标"""
    import numpy as np

    src = getattr(job, "WcsSource", None) or job.Model
    out: dict = {}
    for obj, sub in picks:
        inv = None
        if obj is not src and obj is not job.Model:
            raise CamObjError(f"选的 {getattr(obj, 'Label', obj)} 不是本作业的零件")
        if obj is not src:
            M = (_js(job, "PartData", {}).get("wcs") or {}).get("matrix")
            inv = np.linalg.inv(np.asarray(M, float)) if M else np.eye(4)
        el = obj.Shape.getElement(sub)

        def back(v, w=1.0, inv=inv):
            v = np.array([float(v.x), float(v.y), float(v.z), w])
            return [float(x) for x in ((inv @ v)[:3] if inv is not None else v[:3])]
        kind = type(getattr(el, "Surface", None)).__name__ if sub.startswith("Face") else ""
        if sub.startswith("Face"):
            if kind != "Plane":
                raise CamObjError(f"{sub} 不是平面，定不了朝上的面")
            n = el.Surface.Axis * (1 if el.Orientation == "Forward" else -1)
            out["z"] = back(n, 0.0)
        elif sub.startswith("Edge"):
            cn = type(el.Curve).__name__
            if cn in ("Circle", "ArcOfCircle"):
                out["point"] = back(el.Curve.Center)
            elif cn in ("Line", "LineSegment"):
                v = el.Vertexes[-1].Point - el.Vertexes[0].Point
                out["x"] = back(v, 0.0)
            else:
                raise CamObjError(f"{sub} 既不是直线也不是圆：直线边定 X，圆边取圆心当原点")
        elif sub.startswith("Vertex"):
            out["point"] = back(el.Point)
    return out


def _wcs_remove(doc, obj, src) -> None:
    """删掉旧的工件坐标副本（是副本才删），原件显示出来"""
    if obj is not None and src is not None and obj is not src and obj.Name.endswith("_WCS"):
        doc.removeObject(obj.Name)
    if src is not None and getattr(src, "ViewObject", None) is not None:
        src.ViewObject.Visibility = True


def _coord_bound(o) -> bool:
    """工序记着坐标数据（孔表、倒角面、边界草图、刀轴参考点 / 线）：换工件坐标后会错"""
    hd = _js(o, "HoleData", {}) if getattr(o, "HoleData", "") else {}
    return bool(hd.get("holes") or hd.get("faces") or hd.get("feature") or getattr(o, "BoundarySketches", None)
                or getattr(o, "AvoidSketches", None) or (getattr(o, "AxisRef", "") or "").strip())


class _WcsGiven(Exception):
    """set_wcs 给了矩阵：跳过按方向、原点计算"""


@_undo_step("设定工件坐标")
def set_wcs(job, orient: str = "model", rot_z: float = 0.0, origin: str = "model", picks=(), *, z=None, x=None, flip: bool = False,
            matrix=None) -> dict:
    """铣削作业设工件坐标（ADR-0332）：按方向、绕 Z 转、原点把零件（和毛坯模型）刚体变换成“（工件坐标）”副本当作业的零件，原件隐藏、不动。
    picks = 三维视图里选的 [(对象, 子元素名)]：平面定 Z、直线边定 X、顶点 / 圆边定原点。返回写进 PartData 的设定"""
    import numpy as np

    from analysis.cam import wcs
    from freecad_addon.fc import cam_fc

    if job.Kind != "mill":
        raise CamObjError("工件坐标设定只用于铣削作业（车削的工件坐标是轴线 + 右端面，轴线不沿 Z 会自动摆正）")
    if not hasattr(job, "WcsSource"):
        job.Proxy.setup(job)
    picked = [o.Label for s in setups(job) for o in ops(s)
              if any(getattr(o, p, None) for p in ("Geometry", "SurfFaces"))]
    if picked:
        raise CamObjError(f"这些工序点选了面：{'、'.join(picked[:4])}{'…' if len(picked) > 4 else ''}——点选连着现在的零件，"
                          "换了工件坐标就对不上；先删掉点选或重新建工序再设工件坐标")
    stale = [o.Label for s in setups(job) for o in ops(s) if _coord_bound(o)]
    if stale:                                         # 记着原坐标的孔表 / 边界草图 / 刀轴参考：换了坐标就错（ADR-0336 顺带修）
        raise CamObjError(f"这些工序记着按现在坐标算的孔表、边界或刀轴参考：{'、'.join(stale[:4])}{'…' if len(stale) > 4 else ''}——"
                          "先删掉这些工序再设工件坐标（设好后重新起草或添加）")
    doc = job.Document
    src = job.WcsSource or job.Model
    cur_stock = getattr(job, "StockModel", None)
    stock_src = job.WcsStockSource if (cur_stock is not None and job.WcsStockSource is not None
                                       and cur_stock.Name.endswith("_WCS")) else cur_stock
    g = {} if matrix is not None else _wcs_pick(job, picks)
    if z is not None:                                 # 直接给方向（原零件坐标；翻面作业用，ADR-0333）
        g["z"] = [float(v) for v in z]
    if x is not None:
        g["x"] = [float(v) for v in x]
    try:
        if matrix is not None:                        # 矩阵原样照抄（建下一作业，ADR-0336）：原点不跟新毛坯走
            raise _WcsGiven
        R = wcs.rotation(orient, g.get("z"), g.get("x"), rot_z)
        if orient == "face" and "z" not in g:
            raise wcs.WcsError("选的面朝上：要先在三维视图里选一个平面")
        rot = _wcs_matrix(wcs.matrix4(R, (0.0, 0.0)))
        box = None
        if origin in wcs.STOCK_ORIGINS:
            base = (stock_src.Shape if stock_src is not None else src.Shape).copy()
            base.transformShape(rot)
            b = cam_fc.exact_bbox(base)
            side = 0.0 if stock_src is not None else float(getattr(job, "StockSide", 0.0) or 0.0)
            box = [b.XMin - side, b.YMin - side, b.XMax + side, b.YMax + side]
        pt = None
        if origin == "point":
            if "point" not in g:
                raise wcs.WcsError("原点放在选的点：要先在三维视图里选一个顶点或圆边")
            pt = R @ np.asarray(g["point"], float)
        oxy = wcs.origin_xy(origin, box, pt)
        M = wcs.matrix4(R, oxy)
    except _WcsGiven:
        M, origin = np.asarray(matrix, float), "prev"
    except wcs.WcsError as exc:
        raise CamObjError(str(exc)) from exc
    d = _js(job, "PartData", {})
    old_model, old_stock = job.Model, cur_stock
    if np.allclose(M, np.eye(4), atol=1e-12):         # 模型坐标、模型原点：还原成原件
        job.Model, job.WcsSource = src, None
        job.StockModel, job.WcsStockSource = stock_src, None
        _wcs_remove(doc, old_model, src)
        _wcs_remove(doc, old_stock, stock_src)
        d.pop("wcs", None)
        spec = None
    else:
        fm = _wcs_matrix(M)
        cp = old_model if old_model is not src and old_model.Name.endswith("_WCS") else doc.addObject("Part::Feature", src.Name + "_WCS")
        sh = src.Shape.copy()
        sh.transformShape(fm)
        cp.Shape, cp.Label = sh, T("{}（工件坐标）").format(src.Label)
        job.WcsSource, job.Model = src, cp
        if getattr(src, "ViewObject", None) is not None:
            src.ViewObject.Visibility = False
        if stock_src is not None:
            sc = old_stock if old_stock is not stock_src and old_stock.Name.endswith("_WCS") \
                else doc.addObject("Part::Feature", stock_src.Name + "_WCS")
            ss = stock_src.Shape.copy()
            ss.transformShape(fm)
            sc.Shape, sc.Label = ss, T("{}（工件坐标）").format(stock_src.Label)
            job.WcsStockSource, job.StockModel = stock_src, sc
            if getattr(stock_src, "ViewObject", None) is not None:
                stock_src.ViewObject.Visibility = False
        spec = {"orient": orient, "rot_z": float(rot_z) % 360, "origin": origin, "matrix": [[float(v) for v in r] for r in M],
                **({"flip": True} if flip else {})}
        d["wcs"] = spec
    for _ in range(3):
        bb = cam_fc.exact_bbox(job.Model.Shape)
        d["stock"] = {**(d.get("stock") or {}), "box": [bb.XMin, bb.YMin, bb.XMax, bb.YMax], "top": 0.0, "height": bb.ZLength}
        d["z_top"] = bb.ZMax
        job.PartData = json.dumps(d, ensure_ascii=False)
        if spec is None or origin not in wcs.STOCK_ORIGINS:
            break
        rx, ry = wcs.origin_xy(origin, mill_stock(job)["box"])     # 按“计算”时核对用的同一个毛坯框再对一次（毛坯模型的包围盒算法不同）
        if abs(rx) <= 1e-9 and abs(ry) <= 1e-9:
            break
        import FreeCAD

        mv = FreeCAD.Matrix()
        mv.move(FreeCAD.Vector(-rx, -ry, 0))
        for o in [x for x in (job.Model, getattr(job, "StockModel", None)) if x is not None]:
            sh = o.Shape.copy()
            sh.transformShape(mv)
            o.Shape = sh
        spec["matrix"][0][3] -= rx
        spec["matrix"][1][3] -= ry
    _wcs_axes(job)
    doc.recompute()
    for o in [o for st in setups(job) for o in ops(st)]:   # 已有工序按新坐标重算刀路（原来不重算，程序还是旧坐标的刀路；ADR-0336 顺带修）
        try:
            regenerate(o)
        except Exception:  # noqa: BLE001 —— 算不出来的（没选刀、缺人填的数）：清掉旧刀路，“计算”时会提示重算，不留旧坐标的刀路
            o.Moves = "[]"
    return spec or {}


def _wcs_axes(job) -> None:
    """三维视图里画工件坐标的三根轴（红 X、绿 Y、蓝 Z，长度 = 毛坯对角线的 1/5；ADR-0332）；没设过就删掉"""
    import FreeCAD
    import Part

    doc = job.Document
    name = job.Name + "_WCSAxes"
    old = doc.getObject(name)
    spec = _js(job, "PartData", {}).get("wcs")
    if not spec:
        if old is not None:
            doc.removeObject(name)
        return
    st = mill_stock(job) or {}
    x0, y0, x1, y1 = st.get("box") or (0.0, 0.0, 10.0, 10.0)
    L = max(5.0, ((x1 - x0) ** 2 + (y1 - y0) ** 2 + float(st.get("height", 0.0)) ** 2) ** 0.5 / 5)
    z = float(_js(job, "PartData", {}).get("z_top", 0.0))
    o = FreeCAD.Vector(0, 0, z)
    edges = [Part.makeLine(o, o + FreeCAD.Vector(*v) * L) for v in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    ax = old if old is not None else doc.addObject("Part::Feature", name)
    ax.Shape = Part.Compound(edges)
    ax.Label = T("工件坐标 X0Y0Z0")
    vo = getattr(ax, "ViewObject", None)
    if vo is not None:
        vo.LineWidth = 3.0
        try:
            vo.LineColorArray = [(1.0, 0.0, 0.0), (0.0, 0.7, 0.0), (0.0, 0.3, 1.0)]
        except (AttributeError, ValueError):
            pass
    job.addObject(ax) if ax not in job.Group else None


@_undo_step("建翻面作业")
def flip_job(job, from_result: bool = False):
    """铣削作业 → 翻面作业（ADR-0333）：同一原零件底面朝上（本作业的方向绕新 X 转 180°），
    毛坯 = 零件 ∪（本作业的毛坯实体 ∩ 零件底面以下），机床、系统、材料、刀具库、夹具照抄，工序不抄。返回 (新作业, 说明)"""
    import FreeCAD
    import numpy as np
    import Part


    if job.Kind != "mill":
        raise CamObjError("建翻面作业只用于铣削作业")
    if not hasattr(job, "WcsSource"):
        job.Proxy.setup(job)
    doc = job.Document
    src = job.WcsSource or job.Model
    d = _js(job, "PartData", {})
    spec = d.get("wcs") or {}
    M1 = np.asarray(spec.get("matrix") or np.eye(4), float)
    part = job.Model.Shape                            # 本作业的坐标（= M1 · 原零件）
    from freecad_addon.fc import cam_fc

    zb = float(cam_fc.exact_bbox(part).ZMin)
    if from_result:                                   # 翻面毛坯直接取加工结果（ADR-0336），不按“底面以上已铣完”推
        fs, h = _result_feature(job, src, "_Flip", "{}（翻面毛坯）")
        return _flip_finish(job, src, fs, spec, M1, {"job": job.Label, "h": h})
    sm = stock_model(job)
    if sm is not None:
        solid = sm
    else:
        st = mill_stock(job)
        bot = float(getattr(job, "StockBottom", 0.0) or 0.0)
        if not st or bot <= 1e-9:
            raise CamObjError("底面余量是 0、也没有毛坯模型：零件底面以下没有料，不用翻面")
        x0, y0, x1, y1 = st["box"]
        solid = Part.makeBox(x1 - x0, y1 - y0, bot, FreeCAD.Vector(x0, y0, zb - bot))
    b = solid.BoundBox
    if b.ZMin >= zb - 1e-6:
        raise CamObjError("毛坯模型在零件底面以下没有料，不用翻面")
    big = Part.makeBox(b.XLength + 20, b.YLength + 20, zb - b.ZMin + 10, FreeCAD.Vector(b.XMin - 10, b.YMin - 10, b.ZMin - 10))
    below = solid.common(big)
    if below.Volume <= 1e-9:
        raise CamObjError("零件底面以下没有料，不用翻面")
    rest = part.fuse(below).removeSplitter()
    rest.transformShape(_wcs_matrix(np.linalg.inv(M1)))   # 回到原零件坐标，ADR-0332 再按翻面摆好
    fs = doc.addObject("Part::Feature", src.Name + "_Flip")
    fs.Shape = rest
    fs.Label = T("{}（翻面毛坯）").format(src.Label)
    if getattr(fs, "ViewObject", None) is not None:
        fs.ViewObject.Visibility = False
    return _flip_finish(job, src, fs, spec, M1, None)


def _flip_finish(job, src, fs, spec, M1, stock_from):
    """建翻面作业的后半（ADR-0333）：新作业、毛坯模型、翻面工件坐标"""
    import numpy as np

    from analysis.cam import wcs

    nj = _copy_job(job, src)
    nj.Label = T("问渠CAM 作业：{}（翻面）").format(src.Label)
    nj.StockModel = fs
    nd = _js(nj, "PartData", {})
    nd["flip_of"] = job.Label
    if stock_from:
        nd["stock_from"] = stock_from
    nj.PartData = json.dumps(nd, ensure_ascii=False)
    R2 = np.diag([1.0, -1.0, -1.0]) @ M1[:3, :3]      # 本作业的方向绕新 X 转 180°：X 不变，Y、Z 反向
    origin = spec.get("origin", "model")
    note = ""
    if origin not in wcs.STOCK_ORIGINS:
        note = "原点改放毛坯中心（原来的原点翻面后不一定还在）"
        origin = "center"
    set_wcs(nj, "face", 0.0, origin, z=R2[2], x=R2[0], flip=True)
    return nj, note


def result_stock(job):
    """作业的加工结果 → (Part 实体（原零件坐标）, 回放格距 h)（ADR-0336）：计算一遍，唯一的铣削程序按回放切完，
    在制毛坯重建成网格（replay.solid_mesh）→ 简化 → 实体 → 变回原零件坐标"""
    import FreeCAD
    import Mesh

    from analysis.cam import machines, wcs
    from analysis.cam import replay as R

    if job.Kind != "mill":
        raise CamObjError("加工结果传给下一作业只用于铣削作业")
    if not any(ops(s) for s in setups(job)):
        raise CamObjError("这个作业还没有工序，没有加工结果")
    r = calculate(job)
    progs = [p for p in r["data"]["programs"] if (p.get("replay_in") or {}).get("kind") == "mill"]
    if not progs:
        raise CamObjError("这个作业算不出回放数据，没有加工结果（先看计算的检查清单）")
    if len(progs) > 1:
        raise CamObjError("这个作业有几个铣削程序（几个面），各程序的加工结果怎么接还没做：请分成每面一个作业")
    p = progs[0]
    rp = R.Replay(p.get("gcode"), machines.get(job.Machine), replay_input(job, p["replay_in"]))
    fin = rp.final_stock()
    V, F = R.solid_mesh(fin, stride=R.solid_stride(fin))
    d = _js(job, "PartData", {})
    P = wcs.to_model(V, (d.get("wcs") or {}).get("matrix"), float(d.get("z_top", 0.0)))
    me = Mesh.Mesh()
    me.addFacets([[FreeCAD.Vector(*P[i]) for i in tri] for tri in F])
    return _mesh_solid(me), float(fin.h)


def _result_feature(job, src, suffix: str, label: str):
    """加工结果实体放进文档（隐藏），并返回 (对象, 格距 h)"""
    sh, h = result_stock(job)
    fs = job.Document.addObject("Part::Feature", src.Name + suffix)
    fs.Shape = sh
    fs.Label = T(label).format(src.Label)
    if getattr(fs, "ViewObject", None) is not None:
        fs.ViewObject.Visibility = False
    return fs, h


def _copy_job(job, src):
    nj = new_job(job.Document, src, "mill", machine=job.Machine, post=job.Post, kienzle=job.Kienzle, tool_library=job.ToolLibrary)
    for p in ("Fixture", "WorkOffsetZ", "ToolLengths"):
        setattr(nj, p, getattr(job, p))
    return nj


@_undo_step("建下一作业")
def next_job(job):
    """铣削作业 → 下一作业（ADR-0336）：同一原零件、同一工件坐标（矩阵照抄，原点不动），毛坯模型 = 本作业的加工结果；
    机床、系统、材料、刀具库、夹具、刀长照抄，工序不抄。返回新作业"""
    if not hasattr(job, "WcsSource"):
        job.Proxy.setup(job)
    src = job.WcsSource or job.Model
    fs, h = _result_feature(job, src, "_Result", "{}（加工结果）")
    nj = _copy_job(job, src)
    nj.Label = T("问渠CAM 作业：{}（下一作业）").format(src.Label)
    nj.StockModel = fs
    nd = _js(nj, "PartData", {})
    nd["stock_from"] = {"job": job.Label, "h": h}
    nj.PartData = json.dumps(nd, ensure_ascii=False)
    M = (_js(job, "PartData", {}).get("wcs") or {}).get("matrix")
    if M is not None:
        set_wcs(nj, "face", 0.0, "prev", matrix=M)
    return nj


def wcs_check(job) -> None:
    """原点放在毛坯角点、中心的：按现在的毛坯再核一次，毛坯改了、原点不在那儿了就不出程序（ADR-0332）"""
    from analysis.cam import wcs

    spec = _js(job, "PartData", {}).get("wcs") or {}
    if job.Kind != "mill" or spec.get("origin") not in wcs.STOCK_ORIGINS:
        return
    st = mill_stock(job)
    msg = wcs.check_origin(spec["origin"], st["box"] if st else None)
    if msg:
        raise CamObjError(msg)


BACK_N = 10          # 双主轴：背面（副主轴一侧）车刀的缺省刀号 = 右端同类刀号 + 10（ADR-0106 C4d）
SETUP_NAMES = ("右端（第一次装夹）", "右端（主主轴，通道 1）", "左端（调头装夹）", "左端（副主轴背面加工）", "左端（副主轴背面加工，通道 2）")


def machine_mode(job) -> dict:
    """车削作业在这台机床上怎么干：twin = 副主轴接料背面加工（机床有副主轴且切断），channels = 两个刀架各干一个主轴"""
    if job.Kind != "turn":
        return {"twin": False, "channels": False}
    from analysis.cam import machine_model as MM
    from analysis.cam import machines

    raw = machines.model(job.Machine)
    twin = bool(MM.sub_spindle(raw)) and bool((_js(job, "PartData", {}).get("parting") or {}).get("tool_w"))
    return {"twin": twin, "channels": twin and bool(MM.channels(raw))}


@_undo_step("同步机床")
def sync_machine(job) -> dict:
    """机床、切断变了以后同步装夹（ADR-0106 C4d）：装夹名（只改还是缺省名的）、通道号；干法变了时左端车削工序的缺省刀号（双主轴 +10，换回去还原）"""
    m = machine_mode(job)
    if job.Kind != "turn":
        return m
    names = {"right": "右端（主主轴，通道 1）" if m["channels"] else "右端（第一次装夹）",
             "left": "左端（副主轴背面加工，通道 2）" if m["channels"] else "左端（副主轴背面加工）" if m["twin"] else "左端（调头装夹）"}
    known = set(SETUP_NAMES) | {T(x) for x in SETUP_NAMES}
    if not hasattr(job, "TurnMode"):
        job.Proxy.setup(job)
    key = "twin" if m["twin"] else "single"
    changed, job.TurnMode = job.TurnMode != key, key
    for s in setups(job):
        if not hasattr(s, "Channel"):
            s.Proxy.setup(s)
        if s.Side in names and s.Label in known:
            s.Label = T(names[s.Side])
        s.Channel = ({"right": 1, "left": 2}.get(s.Side, 0)) if m["channels"] else 0
        if s.Side != "left" or not changed:          # 刀号只在干法变了时改（用户自己改的刀号不动）
            continue
        for o in ops(s):
            base = TURN_TOOL_N.get(o.OpKind)
            if base is None:
                continue
            if m["twin"] and o.ToolNumber == base:
                o.ToolNumber = base + BACK_N
            elif not m["twin"] and o.ToolNumber == base + BACK_N:
                o.ToolNumber = base
    return m


def _back_tools(job) -> dict:
    """双主轴：左端车削工序的刀号 → back_tools（原刀号 → 朝副主轴的刀号）；与右端同号、同类两个刀号的报错"""
    right = {o.ToolNumber for s in setups(job) if s.Side == "right" for o in ops(s)}
    out: dict = {}
    for s in setups(job):
        if s.Side != "left":
            continue
        for o in ops(s):
            if o.OpKind in LIVE_KINDS:                # 背面动力刀（ADR-0151）：工序里的刀号就是朝副主轴（或径向）的那把，原样用
                out[str(o.ToolNumber)] = o.ToolNumber
                continue
            base = TURN_TOOL_N.get(o.OpKind)
            if base is None:
                continue
            if o.ToolNumber in right:
                raise CamObjError(f"{o.Label}：背面加工用朝副主轴的刀，刀号 T{o.ToolNumber} 与右端的刀重了（例如改成 T{base + BACK_N}）")
            if out.get(str(base), o.ToolNumber) != o.ToolNumber:
                raise CamObjError(f"{o.Label}：同类工序在背面要用同一把刀（T{out[str(base)]}）")
            out[str(base)] = o.ToolNumber
    return out


def _internal_n(job, o) -> int | None:
    """车削工序的内部刀号（analysis 里的固定刀号）：外螺纹 4、内螺纹 7，其余按 TURN_TOOL_N"""
    if o.OpKind == "thread":
        th = (_js(job, "PartData", {}).get("threads") or [])
        return 7 if 0 <= o.FeatureIndex < len(th) and th[o.FeatureIndex].get("internal") else 4
    return TURN_TOOL_N.get(o.OpKind)


def _turn_numbers(job, mode) -> dict:
    """车削工序里改过的刀号 → tool_numbers {内部刀号: 工序刀号}（ADR-0321）。双主轴的背面由 back_tools 管，不在这里。
    同类工序两个刀号、两类工序同一个刀号、与动力刀撞号的，报错不出程序（换错刀上机床会撞）"""
    out: dict = {}
    who: dict = {}
    live = {o.ToolNumber: o for s in setups(job) for o in ops(s) if o.OpKind in LIVE_KINDS}
    for s in setups(job):
        if mode.get("twin") and s.Side == "left":
            continue
        for o in ops(s):
            d = _internal_n(job, o)
            if d is None or o.OpKind in LIVE_KINDS:
                continue
            n = int(o.ToolNumber)
            if out.get(str(d), n) != n:
                raise CamObjError(f"{o.Label}：同类车削工序要用同一个刀号（{who[str(d)].Label} 是 T{out[str(d)]}，这里是 T{n}）")
            other = next((who[k] for k, v in out.items() if v == n and k != str(d)), None)
            if other is not None:
                raise CamObjError(f"{o.Label} 与 {other.Label} 都是 T{n}，但不是同一把刀：改一个刀号")
            if n in live and live[n].ToolId != o.ToolId:
                raise CamObjError(f"{o.Label} 与动力刀工序 {live[n].Label} 都是 T{n}：改一个刀号")
            out[str(d)], who[str(d)] = n, o
    return out if any(int(k) != v for k, v in out.items()) else {}


def _check_program_tools(job, r) -> None:
    """出程序前核对（ADR-0321）：车削程序里换刀的刀号要与这次装夹各工序的刀号完全一致，不一致不出正式程序"""
    from analysis.cam import machines, sim

    mach = machines.get(job.Machine)
    for p in r["data"]["programs"]:
        if not p.get("gcode"):
            continue
        st = next((s for s in setups(job) if s.Side == p.get("side")), None)
        if st is None:
            continue
        want = {int(o.ToolNumber) for o in ops(st)}
        try:
            got = {int(t) for t in sim.parse(p["gcode"], mach)["tools"] if int(t) > 0}
        except Exception as exc:  # noqa: BLE001 — 核对不了也不出程序
            got = None
            p["checks"].append({"line": None, "level": "error", "text": f"程序里的刀号核对不了（{exc}）：不出正式程序"})
            p["release"] = None
            continue
        if got != want:
            p["checks"].append({"line": None, "level": "error",
                                "text": "程序里的刀号 {} 与工序里的刀号 {} 不一致：不出正式程序（上机床会换错刀）".format(
                                    "、".join(f"T{n}" for n in sorted(got)) or "无", "、".join(f"T{n}" for n in sorted(want)))})
            p["release"] = None


def thread_text(t: dict) -> str:
    from assist import i18n

    zh = i18n.lang() == "zh"
    extra = ([("内" if zh else "in")] if t.get("internal") else []) + ([f"1:{1 / t['taper']:g}"] if t.get("taper") else []) + \
        ([f"{t['starts']} " + ("头" if zh else "starts")] if int(t.get("starts") or 1) > 1 else []) + \
        ([t["form"].upper()] if t.get("form") in ("r", "npt") else [])
    return ", ".join([f"{t['z_start']:g}", f"{t['z_end']:g}", f"{t['d']:g}", f"{t['pitch']:g}", *extra])


def parse_threads(text: str) -> list[dict]:
    """螺纹表：每行 Z 起, Z 止, 大径, 螺距，后面可选“内”（内螺纹）、“1:16”（锥度）、“2 头”（多头）、
    “R” / “NPT”（锥管螺纹牙型：ISO 7-1 55°、ASME B1.20.1；不写锥度时按 1:16）"""
    import re

    out = []
    for n, line in enumerate(text.replace("，", ",").splitlines(), 1):
        parts = [p.strip() for p in line.split(",") if p.strip()]
        if not parts:
            continue
        try:
            za, zb, d, pch = (float(x) for x in parts[:4])
        except ValueError as exc:
            raise CamObjError(f"螺纹第 {n} 行要先写 4 个数：Z 起, Z 止, 大径, 螺距") from exc
        t = {"z_start": za, "z_end": zb, "d": d, "pitch": pch}
        for p in parts[4:]:
            if p in ("内", "in", "internal"):
                t["internal"] = True
            elif re.fullmatch(r"1\s*:\s*[\d.]+", p):
                t["taper"] = 1.0 / float(p.split(":")[1])
            elif re.fullmatch(r"\d+\s*(头|starts?)", p):
                t["starts"] = int(re.match(r"\d+", p).group(0))
            elif p.lower() in ("r", "npt"):
                t["form"] = p.lower()
            else:
                raise CamObjError(f"螺纹第 {n} 行的“{p}”看不懂：可写 内、1:16、2 头、R、NPT")
        if t.get("form") and "taper" not in t:
            t["taper"] = 1.0 / 16
        out.append(t)
    return out


def _threads(text: str) -> list:
    return parse_threads(text)


@_undo_step("新建工序")
def new_op(setup, kind: str, *, index: int = -1, tool_id: str = "", tool_n: int = 1, vc=0.0, feed=0.0, ap=0.0, stepover=0.0,
           reason: str = "", status: str = "草稿", src: dict | None = None, cert: dict | None = None):
    """src：起草结果里这道工序每个数的出处（vc / f / fz / ap / stepover → 出处）；没给就不记（工艺卡上这道工序不印出处）"""
    doc = setup.Document
    op = doc.addObject("Part::FeaturePython", "WqCamOp")
    OpProxy(op)
    _attach_vp(op, OpVP)
    op.OpKind, op.FeatureIndex, op.ToolId, op.ToolNumber = kind, int(index), tool_id, int(tool_n)
    op.Vc, op.Feed, op.Ap, op.StepOver = float(vc), float(feed or 0.0), float(ap or 0.0), float(stepover or 0.0)
    op.Reason, op.Status = reason, status
    if src is not None:
        fs = src.get("f") or src.get("fz")
        rec = {"vc": [op.Vc, src.get("vc")], "feed": [op.Feed, fs], "ap": [op.Ap, src.get("ap")], "stepover": [op.StepOver, src.get("stepover")]}
        rec = {k: v for k, v in rec.items() if v[1]}
        if reason and src.get("_reason") == "ai":
            rec["reason"] = [reason, "ai"]                 # AI 写的理由：工艺卡单列“AI 写的，未核对”
        op.ParamSrc = json.dumps(rec, ensure_ascii=False)
    if cert:
        op.Cert = json.dumps(cert, ensure_ascii=False)
    job = job_of(setup) or next(p for p in setup.InList if is_job(p))
    names = {**TURN_KINDS, **LIVE_KINDS} if job.Kind == "turn" else {**MILL_KINDS, **FIVE_KINDS}
    op.Label = T(names.get(kind, kind)) + (f" {index + 1}" if index >= 0 and kind in FEATURE_KINDS else "")
    setup.addObject(op)
    if kind == "rest3d":
        _ref_default(job, setup, op)
    return op


def _ref_default(job, setup, op) -> None:
    """三维残料开粗的参考刀缺省（ADR-0266）：本装夹里排在前面的三维开粗刀的直径、圆角；没有就取本刀直径的 2 倍、平底。
    只是可改的缺省，残料来源仍是“前面的工序”"""
    from analysis.cam import tools as TL

    lib = _lib(job)
    try:
        prev = [o for o in ops(setup) if o is not op and o.OpKind == "rough3d" and o.ToolId]
        if prev:
            t = TL.get(lib, prev[-1].ToolId)
            op.RefDiameter = float(t["diameter_mm"])
            op.RefCornerR = (float(t["diameter_mm"]) / 2 if t.get("kind") == "ball_endmill"
                             else float(t.get("corner_radius_mm") or 0.0))
        elif op.ToolId:
            op.RefDiameter = 2 * float(TL.get(lib, op.ToolId)["diameter_mm"])
    except (KeyError, ValueError):
        pass


# ---------------------------------------------------------------- 车削：零件数据 → analysis.cam 的设置
def turn_setup(job) -> dict:
    d = _js(job, "PartData", {})
    s = {"mode": "turn", "machine": job.Machine, "item": job.Item, "segments": d["segments"], "chamfer_mm": d.get("chamfer_mm", 0.0),
         "cycles": bool(getattr(job, "Cycles", False))}
    if getattr(job, "Tailstock", False):                       # 尾座顶尖（ADR-0322）
        s["tailstock"] = True
    if job.Kienzle:
        s["kienzle"] = job.Kienzle
    if float(getattr(job, "StockAllow", 0.0) or 0.0) > 0:      # 铸锻件毛坯：零件外形均匀放大，粗车改仿形（ADR-0239）
        s["stock_allow_mm"] = float(job.StockAllow)
    if d.get("grooves"):
        s["grooves"] = [dict(g) for g in d["grooves"]]
    if d.get("profile"):
        s["profile"] = d["profile"]
    if d.get("face_grooves"):
        s["face_grooves"] = [dict(g) for g in d["face_grooves"]]
    if d.get("parting"):
        s["parting"] = dict(d["parting"])
    if d.get("threads"):
        s["threads"] = [dict(t) for t in d["threads"]]
    if d.get("bore"):
        s["bore"] = {"segments": d["bore"]}
        if d.get("bore_profile"):
            s["bore"]["profile"] = d["bore_profile"]
        drill = _drill_d(job)
        if drill:
            s["bore"]["drill_d"] = drill
    return s


def _lib(job):
    from analysis.cam import tools as TL

    return TL.load(job.ToolLibrary) if job.ToolLibrary else TL.load()


def _drill_d(job):
    from analysis.cam import tools as TL

    lib = _lib(job)
    for s in setups(job):
        for op in ops(s):
            if op.OpKind == "drill" and op.ToolId:
                return float(TL.get(lib, op.ToolId)["diameter_mm"])
    return None


def _turn_cut(job, op) -> dict:
    from analysis.cam import tools as TL

    k = op.OpKind
    c = {"vc": op.Vc}
    if k != "thread":
        c["f"] = op.Feed
    if k in ("rough", "bore") and op.Ap > 0:
        c["ap"] = op.Ap
    if k == "bore":
        c["f_finish"] = op.Feed
    if k == "groove" and op.ToolId:
        w = (TL.get(_lib(job), op.ToolId).get("insert") or {}).get("width_mm")
        if w:
            c["tool_w"] = float(w)
    if k in ("rough", "finish", "bore") and op.ToolId:
        r = (TL.get(_lib(job), op.ToolId).get("insert") or {}).get("nose_radius_mm")
        if r is not None:
            c["nose_r"] = float(r)
    for prop, key in (("AllowRadial", "allow_r"), ("AllowAxial", "allow_z"), ("Clearance", "clear"), ("Retract", "retract")):
        v = float(getattr(op, prop, 0.0) or 0.0)
        if v > 0:
            c[key] = v
    if k == "rough":                                                 # 高效车削（ADR-0255）
        if (getattr(op, "TurnStrategy", "") or "").strip():
            c["strategy"] = op.TurnStrategy.strip()
        if float(getattr(op, "KappaPrime", 0.0) or 0.0) > 0:
            c["kappa_deg"] = float(op.KappaPrime)
        if float(getattr(op, "Hex", 0.0) or 0.0) > 0:
            c["hex"] = float(op.Hex)
        if float(getattr(op, "ApVary", 0.0) or 0.0) > 0:
            c["ap_vary"] = float(op.ApVary)
    if k in ("finish", "bore") and getattr(op, "WearComp", False):    # 刀尖圆弧磨损模式补偿（ADR-0227）
        c["comp"] = "wear"
    return c


FEATURE_KINDS = ("groove", "thread", "face_groove")      # 带序号（零件数据里第几个）的工序


def _local_index(sc, kind, gi):
    lst, key = {"groove": (sc["grooves"], "gi"), "thread": (sc["threads"], "gi"),
                "face_groove": (sc.get("face_grooves") or [], "fi")}[kind]
    for i, x in enumerate(lst):
        if x.get(key) == gi:
            return i
    return None


def _turn_spec(job, op, side):
    k = op.OpKind
    spec = {"kind": k, "cut": _turn_cut(job, op)}
    if k in FEATURE_KINDS:
        spec["gi"] = op.FeatureIndex
    return spec


def regenerate_turn(op) -> None:
    from analysis import cam
    from analysis.cam import machines

    job = job_of(op)
    setup = turn_setup(job)
    tw = _turn_cut(job, op).get("tool_w")
    if op.OpKind == "groove" and tw:
        setup["grooves"][op.FeatureIndex]["tool_w"] = tw
    mach = machines.get(job.Machine)
    ctx = cam.turn_context(setup, mach)
    side = setup_of(op).Side
    sc = next((x for x in ctx["sides"] if x["side"] == side), None)
    if sc is None:
        raise CamObjError(f"{setup_of(op).Label} 没有要车的轮廓")
    spec = {"kind": op.OpKind}
    if op.OpKind in FEATURE_KINDS:
        i = _local_index(sc, op.OpKind, op.FeatureIndex)
        if i is None:
            raise CamObjError(f"{op.Label} 不在这次装夹里")
        spec["i"] = i
    c = cam._cut(_turn_cut(job, op), cam.turn_default_cut(setup, sc, spec))
    b = cam.turn_build_op(ctx, sc, spec, c)
    op.Moves = json.dumps(b["op"]["moves"])
    op.Spindle = json.dumps(b["op"]["spindle"])


# ---------------------------------------------------------------- 铣削
def _mill_spec(job, op):
    from analysis.cam import machines
    from analysis.cam import tools as TL

    tool = TL.get(_lib(job), op.ToolId)
    if tool["kind"] == "barrel_endmill":           # 圆弧段刀具只用于五轴曲面精加工（ADR-0259 第 6 条）
        raise CamObjError(f"{op.Label}：这道工序不用桶形刀（圆弧段刀具只用于五轴曲面精加工），换别的刀")
    d = float(tool["diameter_mm"])
    rpm = min(1000.0 * op.Vc / (math.pi * d), float(machines.get(job.Machine)["max_rpm"]))
    faces = [sub for (_o, subs) in op.Geometry for sub in subs] if op.Geometry else []
    if op.OpKind in HOLE_KINDS:
        hd = _js(op, "HoleData", {})
        if not hd.get("holes"):
            raise CamObjError(f"{op.Label} 没有要加工的孔")
        spec = {"type": op.OpKind, "tool": tool, "number": op.ToolNumber, "rpm": round(rpm), "d": float(hd["d"]),
                "holes": [tuple(h) for h in hd["holes"]], "title": op.Label, **({"pitch": hd["pitch"]} if "pitch" in hd else {})}
        if op.OpKind in ("thread_mill", "thread_ext"):  # 刀心进给 = 刀刃处进给 × 刀心半径 / 螺纹半径（外螺纹刀心在外，ADR-0294）
            rc = (float(hd["d"]) + d) / 2 if op.OpKind == "thread_ext" else (float(hd["d"]) - d) / 2
            spec["feed_mm_min"] = round(op.Feed * (tool.get("flutes") or 3) * rpm * rc / (float(hd["d"]) / 2), 1)
        if op.OpKind in ("tap", "thread_mill", "thread_ext"):
            hand = (str(getattr(op, "ThreadHand", "") or "right")).strip()
            if hand not in ("right", "left"):
                raise CamObjError(f"{op.Label}：旋向 {hand} 不认识（right 右旋 / left 左旋）")
            if hand == "left":
                spec["hand"] = "L"
        if op.OpKind in ("thread_mill", "thread_ext"):  # 多头（ADR-0310）
            n = int(getattr(op, "ThreadStarts", 1) if hasattr(op, "ThreadStarts") else 1)
            if n < 1:
                raise CamObjError(f"{op.Label}：螺纹头数 {n} 要是正整数（1 = 单头，ADR-0310）")
            if n > 1:
                spec["starts"] = n
            fm = (str(getattr(op, "ThreadForm", "") or "iso")).strip().lower()     # 牙型与锥度（ADR-0311）
            if fm not in THREAD_FORM_MAP:
                raise CamObjError(f"{op.Label}：牙型 {fm} 不认识（iso 普通 / npt NPT 锥 / r 55° 锥 / g 55° 圆柱）")
            form, taper = THREAD_FORM_MAP[fm]
            if form != "iso":
                spec["form"] = form
            if taper:
                spec["taper"] = taper
        if op.OpKind == "tap" and float(getattr(op, "TapPeck", 0.0) or 0.0) != 0:
            if float(op.TapPeck) < 0:
                raise CamObjError(f"{op.Label}：啄式攻丝每次攻进深度 {float(op.TapPeck):g} 不能是负数（0 = 一次攻到底）")
            spec["peck_mm"] = float(op.TapPeck)
            brk = float(getattr(op, "TapPeckRetract", 0.0) or 0.0)
            if brk < 0:
                raise CamObjError(f"{op.Label}：断屑退刀距离 {brk:g} 不能是负数（0 = 每次退回 R 排屑）")
            if brk >= float(op.TapPeck) > 0:
                raise CamObjError(f"{op.Label}：断屑退刀距离 {brk:g} 要小于啄式每次攻进深度 {float(op.TapPeck):g}（ADR-0306）")
            if brk > 0:
                spec["peck_retract_mm"] = brk
        if op.OpKind in ("csink", "spot", "ream", "fine_bore", "back_bore"):       # 每转进给 × 转速（点钻、铰孔、精镗孔 ADR-0288）
            spec["feed_mm_min"] = round(op.Feed * rpm, 1)
        if op.OpKind == "fine_bore":
            ret = (str(getattr(op, "BoreRetract", "") or "orient")).strip()
            if ret not in ("orient", "stop", "feed"):
                raise CamObjError(f"精镗孔退刀方式 {ret} 不认识（orient / stop / feed）")
            spec["retract"] = ret
            spec["shift_mm"] = float(getattr(op, "BoreShift", 0.1) or 0.0)
            if ret == "feed" and float(getattr(op, "BoreDwell", 0.0) or 0.0) > 0:    # 孔底暂停只配进给退出（G89，ADR-0289）
                spec["dwell_s"] = float(op.BoreDwell)
        elif op.OpKind == "back_bore":                # 背镗（ADR-0293）：偏心距、刀刃高度看刀具样本填，0 = 没填（算刀路时拒算）
            spec.update({"thru_d": float(hd["thru_d"]), "depth": float(hd["depth"])})
            for prop, key in (("BackOffset", "offset_mm"), ("BackEdge", "edge_mm")):
                if float(getattr(op, prop, 0.0) or 0.0) > 0:
                    spec[key] = float(getattr(op, prop))
            if float(getattr(op, "BackDwell", 0.0) or 0.0) > 0:
                spec["dwell_s"] = float(op.BackDwell)
        elif op.OpKind in ("cbore", "helix"):
            spec["feed_mm_min"] = round(op.Feed * (tool.get("flutes") or 4) * rpm, 1)
            spec["step_down_mm"] = op.Ap or 2.0
        return spec
    if op.OpKind == "engrave":                     # 刻字 / 刻线（ADR-0241）：点选的边 + 文字
        z = tool.get("flutes") or 2
        eng = _js(op, "Engrave", {}) if hasattr(op, "Engrave") else {}
        return {"type": "engrave", "tool": tool, "number": op.ToolNumber, "rpm": round(rpm), "feed_mm_min": round(op.Feed * z * rpm, 1),
                "plunge_mm_min": round(op.Feed * z * rpm / 3, 1), "step_down_mm": op.Ap or float(eng.get("depth") or 0.2),
                "edges": faces, "engrave": eng, "title": op.Label}
    if op.OpKind == "chamfer":
        hd = _js(op, "HoleData", {})
        z = tool.get("flutes") or 2
        return {"type": "chamfer", "tool": tool, "number": op.ToolNumber, "rpm": round(rpm), "feed_mm_min": round(op.Feed * z * rpm, 1),
                "plunge_mm_min": round(op.Feed * z * rpm / 3, 1), "faces": faces or hd.get("faces") or [], "width": float(hd.get("width", 0.0)),
                "deburr_width": float(getattr(op, "DeburrWidth", 0.0) or 0.0)}
    if op.OpKind == "drill":
        hd = _js(op, "HoleData", {}) if hasattr(op, "HoleData") else {}
        if hd.get("holes"):                       # 问渠按孔表钻（FreeCAD 判为不能钻的孔，ADR-0209）
            return {"type": "drill", "tool": tool, "number": op.ToolNumber, "rpm": round(rpm), "feed_mm_min": round(op.Feed * rpm, 1),
                    "d": float(hd["d"]), "holes": [tuple(h) for h in hd["holes"]], "title": op.Label}
        return {"type": "drill", "tool": tool, "number": op.ToolNumber, "rpm": round(rpm), "feed_mm_min": round(op.Feed * rpm, 1),
                "faces": faces, **_mill_heights(op)}
    z = tool.get("flutes") or 4
    feed = op.Feed * z * rpm
    spec = {"type": op.OpKind, "tool": tool, "number": op.ToolNumber, "rpm": round(rpm), "feed_mm_min": round(feed, 1),
            "plunge_mm_min": round(feed / 3, 1), "step_down_mm": op.Ap or 5.0, "faces": faces}
    if op.OpKind in ("pocket", "adaptive", "rest", "rough3d", "rest3d") and op.StepOver > 0:
        spec["step_over_pct"] = 100 * op.StepOver
    if op.OpKind == "chain":                       # 按链铣轮廓（ADR-0300）：点选的边、刀在哪一侧
        from freecad_addon.fc import cam_chain

        side = (str(getattr(op, "ChainSide", "") or "auto")).strip()
        if side not in cam_chain.SIDES:
            raise CamObjError(f"{op.Label}：刀在链的哪一侧 {side} 不认识（auto / left / right / outside / inside / on）")
        cwin = (str(getattr(op, "ChainWindow", "") or "")).strip()
        cmode0 = (str(getattr(op, "ChainMode", "") or "auto")).strip()
        if not faces and not (cmode0 in ("window", "3d") and cwin):
            raise CamObjError(f"{op.Label}：没有点选边——先在视图里点选零件上的边（或在“链”页画一个窗口）")
        spec.update({"edges": faces, "chain_side": side, "title": op.Label})
        cdir = (str(getattr(op, "ChainDir", "") or "climb")).strip()
        if cdir not in cam_chain.DIRS:
            raise CamObjError(f"{op.Label}：走刀方向 {cdir} 不认识（climb = 顺铣 / conventional = 逆铣）")
        spec["chain_dir"] = cdir
        mode = (str(getattr(op, "ChainMode", "") or "auto")).strip()
        if mode not in cam_chain.MODES:
            raise CamObjError(f"{op.Label}：怎么接链 {mode} 不认识（auto = 点一条自动接 / window = 只用选中的边 / 3d = 三维链）")
        spec["chain_mode"] = mode
        if mode in ("window", "3d") and cwin:      # 窗口 + 判法（ADR-0353；三维链也可用，ADR-0356）
            how = (str(getattr(op, "ChainWindowHow", "") or "in")).strip()
            if how not in cam_chain.WIN_HOW:
                raise CamObjError(f"{op.Label}：窗口判法 {how} 不认识（" + " / ".join(f"{k} = {v}" for k, v in cam_chain.WIN_HOW_ZH.items()) + "）")
            try:
                cam_chain.parse_window(cwin)
            except cam_chain.ChainError as e:
                raise CamObjError(f"{op.Label}：{e}") from e
            spec.update({"chain_window": cwin, "chain_window_how": how})
        czr = (str(getattr(op, "ChainZRange", "") or "")).strip()   # 高度范围（ADR-0356）
        if czr:
            try:
                cam_chain.parse_zrange(czr)
            except cam_chain.ChainError as e:
                raise CamObjError(f"{op.Label}：{e}") from e
            if mode == "auto":
                raise CamObjError(f"{op.Label}：高度范围只对窗口框选、三维链有用——“点一条自动接”下请清空高度范围")
            spec["chain_zrange"] = czr
        cdep = float(getattr(op, "ChainDepth", 0.0) or 0.0)
        if cdep < 0:
            raise CamObjError(f"{op.Label}：下压深度不能是负的")
        if mode == "3d" and cdep:
            spec["chain_depth"] = cdep
        cst3 = float(getattr(op, "ChainStep3d", 0.0) or 0.0)
        if cst3 < 0:
            raise CamObjError(f"{op.Label}：每层下压不能是负的")
        if mode == "3d" and cst3:
            spec["chain_step3d"] = cst3
        cst = (str(getattr(op, "ChainStart", "") or "")).strip()
        try:
            ps = cam_chain.parse_start(cst)
        except cam_chain.ChainError as e:
            raise CamObjError(f"{op.Label}：{e}") from e
        if ps and ps[0] == "vertex":               # 指定起点（ADR-0339）：零件上的顶点
            try:
                vx = job.Model.Shape.getElement(cst)
            except Exception:  # noqa: BLE001 —— 找不到就是 None
                vx = None
            if vx is None or type(vx).__name__ != "Vertex":
                raise CamObjError(f"{op.Label}：起点 {cst} 不是零件上的顶点——在视图里点选零件顶点后点“取选中的点”")
        if ps:                                     # 顶点或坐标 X… Y…（ADR-0346）
            spec["chain_start"] = cst
        lr = float(getattr(op, "ChainLeadR", 0.0) or 0.0)
        if lr < 0:
            raise CamObjError(f"{op.Label}：切入切出圆弧半径不能是负的")
        spec.update({"chain_lead": bool(getattr(op, "ChainLead", True)), "chain_lead_r": lr})
        if getattr(op, "ChainRamp", False):
            rd = float(getattr(op, "ChainRampDeg", 2.0) or 0.0)
            if not 0 < rd <= 30:
                raise CamObjError(f"{op.Label}：斜线下刀角要在 0–30° 之间")
            spec.update({"chain_ramp": True, "chain_ramp_deg": rd})
    if op.OpKind == "profile" and getattr(op, "WearComp", False):   # 磨损模式刀补（ADR-0225）
        spec["comp"] = "wear"
    if op.OpKind in ("surface", "waterline"):      # 曲面：行距 / 等高步距按目标残留高度（工序的 StepOver 存行距占刀径的比例）
        from freecad_addon.fc import cam_doc

        both = any(o.OpKind in ("surface", "waterline") and o.OpKind != op.OpKind for st_ in setups(job) for o in ops(st_))
        s_t, dz_t, _sn = cam_doc.surface_steps(job.Model.Shape, d / 2, op.OpKind == "surface" or both, op.OpKind == "waterline" or both)
        s_ = op.StepOver * d if op.StepOver > 0 else s_t          # 没填行距：按坡度取（书 15 章①）
        spec["step_over_pct"] = 100 * s_ / d
        spec["step_down_mm"] = op.Ap or round(dz_t, 3)
    if op.OpKind in FINISH3D_KINDS and op.StepOver > 0:   # 三维精加工（ADR-0168）：填了行距就按行距，不填按残留高度
        spec["step_over_mm"] = op.StepOver * d
    if op.OpKind == "parallel":                   # 平行精加工（ADR-0263）
        ang = float(getattr(op, "PassAngle", -1.0))
        if ang >= 0:
            spec["angle_deg"] = ang
        spec["slope_from_deg"] = float(getattr(op, "SlopeFrom", 0.0))
        spec["slope_to_deg"] = float(getattr(op, "SlopeTo", 90.0))
        spec["direction"] = (getattr(op, "PassDir", "") or "both").strip()
        spec["cross"] = bool(getattr(op, "CrossPass", False))
        ud = (getattr(op, "PassUpDown", "") or "both").strip()
        if ud != "both":                          # 只下坡 / 只上坡（ADR-0358）；只写和缺省不同的
            spec["updown"] = ud
        if int(getattr(op, "DepthPasses", 1) or 1) > 1:   # 多层（ADR-0358）
            spec["depth_passes"] = int(op.DepthPasses)
            spec["depth_step_mm"] = float(getattr(op, "DepthStep", 0.0))
    if op.OpKind == "flowline":                  # 流线精加工（ADR-0364）
        faces = [sub for (_o, subs) in (op.Geometry or []) for sub in subs if str(sub).startswith("Face")]
        if not faces:
            raise CamObjError(f"{op.Label}：流线精加工要选零件面")
        fd = (getattr(op, "FlowDir", "") or "u").strip()
        if fd not in ("u", "v"):
            raise CamObjError(f"{op.Label}：流线方向只能是 u / v")
        spec["flow_faces"], spec["flow_dir"] = faces, fd
    if op.OpKind == "blend":                     # 混合精加工（ADR-0370）：两个草图各取一条线
        sks = list(getattr(op, "ProjectSketches", None) or [])
        guides = [sketch_curves([o]) for o in sks]
        if len(sks) != 2 or any(len(g) != 1 for g in guides):
            raise CamObjError(f"{op.Label}：混合精加工要选两个草图，每个草图里只有一条线（连着的线算一条）")
        bm = (getattr(op, "BlendMode", "") or "along").strip()
        if bm not in ("along", "across"):
            raise CamObjError(f"{op.Label}：混合方式只能是 along / across")
        spec["blend_curves"], spec["blend_mode"] = [g[0] for g in guides], bm
    if op.OpKind == "project":                   # 投影精加工（ADR-0363）；二维刀路投影（ADR-0371）
        curves = sketch_curves(getattr(op, "ProjectSketches", None)) + toolpath_curves(op, getattr(op, "ProjectOps", None))
        if not curves:
            raise CamObjError(f"{op.Label}：投影精加工要选草图（里面要有线）或前面的工序（要有刀路）")
        dep = float(getattr(op, "ProjectDepth", 0.0) or 0.0)
        if dep < 0:
            raise CamObjError(f"{op.Label}：刻入深度不能是负数")
        spec["project_curves"] = curves
        if dep > 0:
            spec["project_depth_mm"] = dep
    if op.OpKind == "zlevel":                    # 等高精加工（ADR-0264）
        spec["slope_from_deg"] = float(getattr(op, "SlopeFrom", 0.0))
        spec["slope_to_deg"] = float(getattr(op, "SlopeTo", 90.0))
        spec["add_cuts"] = bool(getattr(op, "AddCuts", True))
        spec["flats"] = bool(getattr(op, "FlatCuts", True))
        spec["cut_dir"] = (getattr(op, "CutDir", "") or "climb").strip()
        if float(getattr(op, "MinStepDown", 0.0)) > 0:
            spec["min_stepdown_mm"] = float(op.MinStepDown)
        zo = (getattr(op, "ZOrder", "") or "level").strip()
        if zo != "level":                          # 按岛排序（ADR-0359）；只写和缺省不同的
            spec["z_order"] = zo
    if op.OpKind in ("steep_shallow", "rest_finish"):   # 陡缓分区参数（ADR-0269）
        spec.update(steep_shallow_spec(op))
    if op.OpKind == "scallop":                          # 等残高参数（ADR-0270）
        spec.update(scallop_spec(op))
    if op.OpKind == "pencil":                           # 清根参数（ADR-0271）
        spec.update(pencil_spec(op))
    if op.OpKind in ("steep_shallow", "rest_finish", "zlevel") and float(op.Ap or 0) > 0:
        spec["step_down_max_mm"] = float(op.Ap)   # 等高层深不超过规则切深（刀具样本，ADR-0184）
    if op.OpKind == "steep_shallow" and any(o.OpKind == "flat" for o in ops(setup_of(op))):
        spec["flat_deg"] = FLAT_DEG               # 同一装夹有平坦区工序：平坦处让给它（ADR-0188）
    if op.OpKind in FINISH3D_KINDS:
        b = boundary_spec(op)
        if b:
            spec["boundary"] = b
        fz = _vise_floor(job, setup_of(op))
        if fz is not None:                        # 平口钳装夹：最低只到钳口顶面以上 1 mm（ADR-0173）
            spec["floor_z"] = fz
    if op.OpKind in REGION2D_KINDS:                      # 2.5 轴工序、按链铣轮廓的加工边界和避让区（ADR-0342）
        b = region_spec(op)
        if b:
            spec["region"] = b
    if op.OpKind in ROUGH3D_KINDS:                       # 三维开粗的加工边界、排序、下刀与连接、拐角降速（ADR-0273）
        b = boundary_spec(op)
        if b:
            spec["boundary"] = b
        spec.update(rough3d_spec(op))
        if spec.get("ramp_type") == "predrill":         # 三维开粗预钻孔下刀（ADR-0298）：钻孔参数同 2.5 轴（ADR-0297）
            spec["link"] = {"entry": "predrill", "predrill": predrill_spec(job, op)}
    if op.OpKind == "rest_finish":                      # 三维残料精加工参数（ADR-0272）
        spec.update(rest_finish_spec(op))
    if op.OpKind in LINK_KINDS:                         # 2.5 轴工序的刀路连接（ADR-0274）
        lk = link_spec(op)
        if lk.get("entry") == "predrill":               # 预钻孔下刀（ADR-0297）：钻头、刀号、转速、进给
            lk["predrill"] = predrill_spec(job, op)
        if lk:
            spec["link"] = lk
    if op.OpKind in ("pocket", "rest") and not bool(getattr(op, "OpenEdges", True)):   # 开放边不铣出去（ADR-0277）
        spec["open_edges"] = False
    if op.OpKind == "pocket" and float(getattr(op, "FinishWall", 0.0) or 0.0) > 0 and float(getattr(op, "FinishFloor", 0.0) or 0.0) > 0:
        spec["finish"] = {"wall_mm": float(op.FinishWall), "floor_mm": float(op.FinishFloor)}   # 底面、侧壁分开精修（ADR-0283）
        n = int(getattr(op, "FinishPasses", 1) or 0)                # 多刀、光刀、精修进给、侧壁层深（ADR-0304）：缺省不写
        if n < 1:
            raise CamObjError(f"{op.Label}：侧壁精修刀数要 ≥ 1")
        if n > 1:
            spec["finish"]["passes"] = n
        if bool(getattr(op, "FinishSpring", False)):
            spec["finish"]["spring"] = True
        fd, sd = float(getattr(op, "FinishFeed", 0.0) or 0.0), float(getattr(op, "FinishWallStepDown", 0.0) or 0.0)
        if fd < 0:
            raise CamObjError(f"{op.Label}：精修进给不能小于 0")
        if sd < 0:
            raise CamObjError(f"{op.Label}：侧壁精修每层切深不能小于 0")
        if fd > 0:
            spec["finish"]["feed_mm_min"] = fd
        if sd > 0:
            spec["finish"]["wall_step_down_mm"] = sd
    if op.OpKind == "face":                       # 面铣走刀方式、最后一刀精铣（ADR-0285）：都是缺省时不写，刀路与原来一样
        pat = (str(getattr(op, "FacePattern", "") or "keep")).strip()
        if pat not in ("keep", "zigzag", "oneway", "spiral", "spiral_out"):
            raise CamObjError(f"面铣走刀方式 {pat} 不认识（keep / zigzag / oneway / spiral / spiral_out）")
        if pat != "keep":
            spec["pattern"] = pat
            spec["angle_deg"] = float(getattr(op, "FaceAngle", 0.0) or 0.0)
        cr = float(getattr(op, "FaceCornerR", 0.0) or 0.0)
        if cr < 0:
            raise CamObjError(f"{op.Label}：转角半径不能小于 0")
        if pat in ("spiral", "spiral_out") and cr > 0:      # 回字形转角倒圆（ADR-0303；从里往外 ADR-0305 同样）
            spec["corner_r_mm"] = cr
        for prop, key in (("FaceFinishStep", "finish_step_mm"), ("FaceFinishFeed", "finish_feed_mm_min")):
            if float(getattr(op, prop, 0.0) or 0.0) > 0:
                spec[key] = float(getattr(op, prop))
    if op.OpKind == "rest3d" and (getattr(op, "RestSource", "") or "ops").strip() == "ref":   # 残料来源 = 参考刀（ADR-0266）
        rd = float(getattr(op, "RefDiameter", 0.0) or 0.0)
        if rd <= 0:
            raise CamObjError(f"{op.Label}：残料来源是参考刀，但没填参考刀直径")
        spec["rest_ref"] = {"d": rd, "corner_r": float(getattr(op, "RefCornerR", 0.0) or 0.0)}
    if op.OpKind == "rest":                             # 残料清角的残料来源（ADR-0275）：ops = FreeCAD 原来的做法
        spec.update(rest2d_source(op))
    if op.OpKind == "rough3d":
        # 层与层之间补细分层（Fusion 的 Fine Stepdown），曲面上留下的台阶不超过 0.5 mm，加上 0.3 mm 余量也在球头刀样本切深 1 mm 以内
        # （ADR-0173：原来开粗层深 10 mm，精加工一刀吃 4.6 mm，切深检查报错）。开粗在前、精加工后加，所以不看后面有没有精加工
        spec["fine_step_mm"] = round(min(FINE_STEP_MM, 0.25 * spec["step_down_mm"]), 3)
    return {**spec, **_mill_heights(op)}


STEEP_SHALLOW_PROPS = ("Threshold", "OverlapDist", "WallClear", "StepDownMode", "StepDownFix", "ShallowType", "Continuous",
                       "SteepFirst", "SteepOrder")


def steep_shallow_spec(op) -> dict:
    """陡缓分区、三维残料精加工的参数（ADR-0269）→ cam_finish3d 的 spec 字段；旧文档没有这些属性时取缺省（= 原来的做法）"""
    g = lambda k, d: getattr(op, k, d)
    out = {"threshold_deg": float(g("Threshold", 45.0)), "wall_clearance_mm": float(g("WallClear", 0.0) or 0.0),
           "shallow_type": (g("ShallowType", "") or "parallel").strip(), "continuous": bool(g("Continuous", False)),
           "steep_first": bool(g("SteepFirst", True)), "steep_order": (g("SteepOrder", "") or "level").strip()}
    if not 0.0 <= out["threshold_deg"] <= 90.0:
        raise CamObjError(f"{op.Label}：分界角要在 0–90° 之间")
    if out["shallow_type"] not in ("parallel", "scallop") or out["steep_order"] not in ("level", "region"):
        raise CamObjError(f"{op.Label}：缓区刀路只能是 parallel / scallop，陡区顺序只能是 level / region")
    if float(g("OverlapDist", 0.0) or 0.0) > 0:
        out["overlap_mm"] = float(op.OverlapDist)
    if (g("StepDownMode", "") or "cusp").strip() == "fixed":
        if float(g("StepDownFix", 0.0) or 0.0) <= 0:
            raise CamObjError(f"{op.Label}：陡区层深选了固定层深，但层深没填")
        out["step_down_fixed_mm"] = float(op.StepDownFix)
    if out["shallow_type"] == "scallop":               # 缓区等残高的偏置倒圆、交汇处补刀（ADR-0270 第 7 条）
        out.update(_scallop_smooth(op))
    return out


SCALLOP_PROPS = ("ScallopOrder", "ScallopDir", "ScallopPasses", "SmoothDist", "ScallopJunction", "ScallopSpiral")


def _scallop_smooth(op) -> dict:
    sm = float(getattr(op, "SmoothDist", 0.0) or 0.0)
    if sm < 0:
        raise CamObjError(f"{op.Label}：偏置倒圆距离不能小于 0")
    out = {}
    if sm > 0:
        out["smooth_mm"] = sm
    if bool(getattr(op, "ScallopJunction", False)):
        out["junction"] = True
    return out


def scallop_spec(op) -> dict:
    """等残高的参数（ADR-0270）→ cam_finish3d 的 spec 字段；旧文档没有这些属性时取缺省（= 原来的做法）"""
    g = lambda k, d: getattr(op, k, d)
    out = {"scallop_order": (g("ScallopOrder", "") or "outside_in").strip(), "scallop_dir": (g("ScallopDir", "") or "any").strip(),
           "scallop_passes": int(g("ScallopPasses", 0) or 0),
           "slope_from_deg": float(g("SlopeFrom", 0.0)), "slope_to_deg": float(g("SlopeTo", 90.0))}
    if out["scallop_order"] not in ("outside_in", "inside_out", "shortest"):
        raise CamObjError(f"{op.Label}：等残高里外顺序只能是 outside_in / inside_out / shortest")
    if out["scallop_dir"] not in ("any", "climb", "conventional", "both"):
        raise CamObjError(f"{op.Label}：等残高走刀方向只能是 any / climb / conventional / both")
    if out["scallop_passes"] < 0:
        raise CamObjError(f"{op.Label}：限圈数不能小于 0")
    if bool(g("ScallopSpiral", False)):            # 连续螺旋（ADR-0367）
        if out["scallop_dir"] == "both":
            raise CamObjError(f"{op.Label}：连续螺旋不能往复走（螺旋一直朝一个方向转）")
        out["scallop_spiral"] = True
    if not 0.0 <= out["slope_from_deg"] < out["slope_to_deg"] <= 90.0:
        raise CamObjError(f"{op.Label}：坡度范围要 0° ≤ 起 < 止 ≤ 90°")
    out.update(_scallop_smooth(op))
    return out


PENCIL_PROPS = ("PencilAngle", "PencilOverthick", "PencilOffsets", "PencilOrder", "PencilDir", "PencilUpDown",
                "PencilUnlimited", "PencilSlopeFrom", "PencilSlopeTo")


def pencil_spec(op) -> dict:
    """清根的参数（ADR-0271）→ cam_finish3d 的 spec 字段；只写和缺省不同的（旧文档没有这些属性时 = 原来的做法）"""
    g = lambda k, d: getattr(op, k, d)
    ang = float(g("PencilAngle", 20.0))
    ot = float(g("PencilOverthick", 0.0) or 0.0)
    n = int(g("PencilOffsets", 0) or 0)
    od = (g("PencilOrder", "") or "shortest").strip()
    dr = (g("PencilDir", "") or "any").strip()
    ud = (g("PencilUpDown", "") or "both").strip()
    unl = bool(g("PencilUnlimited", False))
    sf, st = float(g("PencilSlopeFrom", 0.0)), float(g("PencilSlopeTo", 90.0))
    if unl and ot <= 0:
        raise CamObjError(f"{op.Label}：清根不限偏置要写加厚（参考刀比本刀大多少）")
    if not 0.0 <= sf < st <= 90.0:
        raise CamObjError(f"{op.Label}：清根坡度范围要 0° ≤ 起 < 止 ≤ 90°")
    if not 0.0 < ang < 90.0:
        raise CamObjError(f"{op.Label}：双切角要在 0° 到 90° 之间")
    if ot < 0:
        raise CamObjError(f"{op.Label}：清根加厚不能小于 0")
    if n < 0:
        raise CamObjError(f"{op.Label}：清根偏置次数不能小于 0")
    if od not in ("shortest", "inside_out", "outside_in"):
        raise CamObjError(f"{op.Label}：清根里外顺序只能是 shortest / inside_out / outside_in")
    if dr not in ("any", "climb", "conventional", "both"):
        raise CamObjError(f"{op.Label}：清根走刀方向只能是 any / climb / conventional / both")
    if ud not in ("both", "down", "up"):
        raise CamObjError(f"{op.Label}：只下坡/只上坡只能是 both / down / up")
    out = {}
    if ang != 20.0:
        out["bitangency_deg"] = ang
    if ot > 0:
        out["pencil_overthick_mm"] = ot
    if n > 0:
        out["pencil_offsets"] = n
    if od != "shortest":
        out["pencil_order"] = od
    if dr != "any":
        out["pencil_dir"] = dr
    if ud != "both":
        out["pencil_updown"] = ud
    if unl:                                        # 不限偏置、坡度范围（ADR-0360）
        out["pencil_unlimited"] = True
    if sf > 0.0 or st < 90.0:
        out["pencil_slope_from_deg"], out["pencil_slope_to_deg"] = sf, st
    return out


REST_FINISH_PROPS = ("RestSource", "RefDiameter", "RefCornerR", "RestThickness", "RestPattern")
ROUGH3D_PROPS = ("RoughOrder", "RampType", "RampAngle", "RampDia", "RampClear", "StayDown", "LiftHeight", "FeedOpt", "FeedOptAngle",
                 "FeedOptDist", "FeedOptPct")
ROUGH3D_KINDS = ("rough3d", "rest3d")
LINK_PROPS = ("LinkEntry", "LinkPredrillTool", "LinkPredrillNumber", "LinkPredrillExtra", "LinkPredrillPeck", "LinkRampAngle", "LinkHelixDia", "LinkFeedHeight", "LinkClear", "LinkStayDown", "LinkSmoothR", "LinkRetract", "LinkLeadR", "OpenEdges", "FinishWall", "FinishFloor", "FinishPasses", "FinishSpring", "FinishFeed", "FinishWallStepDown",
              "FacePattern", "FaceAngle", "FaceFinishStep", "FaceFinishFeed", "FaceCornerR")
LINK_KINDS = ("face", "pocket", "rest", "profile")


def link_spec(op) -> dict:
    """2.5 轴工序的刀路连接（ADR-0274）→ 工序的 link 字段；只写和缺省不同的（缺省 = 原来的做法，旧文档没有这些属性时也一样）"""
    g = lambda k, d: getattr(op, k, d)
    out: dict = {}
    entry = (g("LinkEntry", "") or "plunge").strip()
    retract = (g("LinkRetract", "") or "full").strip()
    if entry not in ("plunge", "helix", "ramp", "predrill"):
        raise CamObjError(f"{op.Label}：下刀方式只能是 plunge（直插）/ helix（螺旋）/ ramp（斜线）/ predrill（预钻孔）")
    if retract not in ("full", "minimum"):
        raise CamObjError(f"{op.Label}：抬刀方式只能是 full（回安全高度）/ minimum（最小抬刀）")
    if entry != "plunge":
        out["entry"] = entry
    if retract != "full":
        out["retract"] = retract
    ang = float(g("LinkRampAngle", 2.0))
    if not 0 < ang < 90:
        raise CamObjError(f"{op.Label}：螺旋 / 斜线角要在 0–90° 之间")
    if ang != 2.0:
        out["ramp_deg"] = ang
    if g("LinkFeedHeight", False):
        out["feed_height"] = True
    for k, key, d in (("LinkHelixDia", "helix_d_mm", 0.0), ("LinkClear", "clear_mm", 1.0), ("LinkStayDown", "stay_down_mm", 0.0),
                      ("LinkLeadR", "lead_r_mm", 0.0), ("LinkSmoothR", "smooth_r_mm", 0.0)):
        v = float(g(k, d) or 0.0)
        if v < 0:
            raise CamObjError(f"{op.Label}：{k} 不能是负的")
        if v != d:
            out[key] = v
    return out


def predrill_spec(job, op) -> dict:
    """预钻孔下刀的钻孔参数（ADR-0297）：钻头取刀具库，转速、每转进给取刀具样本本材料组钻孔范围的中间值；样本没有就报错，不猜"""
    from analysis.cam import machines
    from analysis.cam import tools as TL
    from freecad_addon.core import cam_study as S

    tid = (getattr(op, "LinkPredrillTool", "") or "").strip()
    if not tid:
        raise CamObjError(f"{op.Label}：下刀方式是预钻孔，请在“连接”页选钻头")
    t = TL.get(_lib(job), tid)
    if t.get("kind") != "drill":
        raise CamObjError(f"{op.Label}：预钻孔要用钻头，{tid} 不是钻头")
    cc = TL.cutting_for(t, S.iso_group(job.Kienzle), TL.operation_for("drill")) or {}
    mid = lambda r: (r["min"] + r["max"]) / 2 if r and r.get("min") is not None and r.get("max") is not None else 0.0
    vc, f = mid(cc.get("vc_m_min")), mid(cc.get("f_mm_rev"))
    if not (vc and f):
        raise CamObjError(f"{op.Label}：钻头 {tid} 的刀具样本没有这个材料组的钻孔参数（vc、每转进给），请先在刀具库里补上")
    dd = float(t["diameter_mm"])
    rpm = min(1000.0 * vc / (math.pi * dd), float(machines.get(job.Machine)["max_rpm"]))
    n = int(getattr(op, "LinkPredrillNumber", 0) or 0)
    if n <= 0:
        same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == tid]
        taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
        taken += [int(getattr(o, "LinkPredrillNumber", 0) or 0) for s_ in setups(job) for o in ops(s_) if o is not op]
        n = same[0] if same else max(taken, default=0) + 1
    return {"tool": t, "number": n, "rpm": round(rpm), "feed_mm_min": round(f * rpm, 1),
            "extra_mm": float(getattr(op, "LinkPredrillExtra", 0.0) or 0.0), "peck_mm": float(getattr(op, "LinkPredrillPeck", 0.0) or 0.0)}


def rough3d_spec(op) -> dict:
    """三维开粗、三维残料开粗的排序、下刀、连接、拐角降速（ADR-0273）→ cam_rough3d 的 spec 字段；只写和缺省不同的（缺省 = 原来的做法）"""
    g = lambda k, d: getattr(op, k, d)
    out: dict = {}
    order = (g("RoughOrder", "") or "depth").strip()
    ramp = (g("RampType", "") or "helix").strip()
    if order not in ("depth", "area"):
        raise CamObjError(f"{op.Label}：排序只能是 depth（按层）/ area（按区域）")
    if ramp not in ("helix", "plunge", "predrill"):
        raise CamObjError(f"{op.Label}：下刀方式只能是 helix（螺旋）/ plunge（直插）/ predrill（预钻孔）")
    if order != "depth":
        out["rough_order"] = order
    if ramp != "helix":
        out["ramp_type"] = ramp
    ang = float(g("RampAngle", 2.0))
    if not 0 < ang < 90:
        raise CamObjError(f"{op.Label}：螺旋角要在 0–90° 之间")
    if ang != 2.0:
        out["helix_deg"] = ang
    for k, key, d in (("RampDia", "helix_d_mm", 0.0), ("RampClear", "ramp_clear_mm", 0.5), ("StayDown", "stay_down_mm", 0.0),
                      ("LiftHeight", "lift_mm", 0.5)):
        v = float(g(k, d) or 0.0)
        if v < 0:
            raise CamObjError(f"{op.Label}：{k} 不能是负的")
        if v != d:
            out[key] = v
    if g("FeedOpt", False):
        a, dist, pct = float(g("FeedOptAngle", 10.0)), float(g("FeedOptDist", 2.0)), float(g("FeedOptPct", 50.0))
        if not 0 < a < 180 or dist < 0 or not 0 < pct <= 100:
            raise CamObjError(f"{op.Label}：拐角降速的角度要在 0–180°、距离不能是负的、百分比在 0–100 之间")
        out["feed_opt"] = {"max_deg": a, "dist_mm": dist, "feed_pct": pct}
    return out


REST2D_SOURCES = ("ops", "stock", "ref")


def rest2d_source(op) -> dict:
    """残料清角的残料来源（ADR-0275）→ spec 字段：ops（缺省，FreeCAD 按本装夹前面 FreeCAD 出刀路的工序算）不写；
    stock = 在制毛坯（本装夹、前面装夹所有铣削工序的刀路）；ref = 参考刀（直径、刀尖圆角）"""
    src = (getattr(op, "RestSource", "") or "ops").strip()
    if src not in REST2D_SOURCES:
        raise CamObjError(f"{op.Label}：残料来源只能是 ops / stock / ref")
    if src == "ops":
        return {}
    out = {"rest_source": src}
    if src == "ref":
        rd = float(getattr(op, "RefDiameter", 0.0) or 0.0)
        cr = float(getattr(op, "RefCornerR", 0.0) or 0.0)
        if rd <= 0:
            raise CamObjError(f"{op.Label}：残料来源是参考刀，但没填参考刀直径")
        if not 0 <= cr <= rd / 2:
            raise CamObjError(f"{op.Label}：参考刀刀尖圆角要在 0 到半径之间")
        out["rest_ref"] = {"d": rd, "corner_r": cr}
    return out


def rest_finish_spec(op) -> dict:
    """三维残料精加工的参数（ADR-0272）→ cam_finish3d 的 spec 字段；只写和缺省不同的（旧文档没有这些属性时 = 原来的做法）"""
    g = lambda k, d: getattr(op, k, d)
    out = {}
    src = (g("RestSource", "") or "ops").strip()
    if src not in ("ops", "ref"):
        raise CamObjError(f"{op.Label}：残料来源只能是 ops / ref")
    if src == "ref":
        rd = float(g("RefDiameter", 0.0) or 0.0)
        cr = float(g("RefCornerR", 0.0) or 0.0)
        if rd <= 0:
            raise CamObjError(f"{op.Label}：残料来源是参考刀，但没填参考刀直径")
        if not 0 <= cr <= rd / 2:
            raise CamObjError(f"{op.Label}：参考刀刀尖圆角要在 0 到半径之间")
        out["rest_ref"] = {"d": rd, "corner_r": cr}
    th = float(g("RestThickness", 0.0) or 0.0)
    if th < 0:
        raise CamObjError(f"{op.Label}：检测下限不能小于 0")
    if th > 0:
        out["rest_thickness_mm"] = th
    pat = (g("RestPattern", "") or "steep_shallow").strip()
    if pat not in ("steep_shallow", "along", "across"):
        raise CamObjError(f"{op.Label}：刀路样式只能是 steep_shallow / along / across")
    if pat != "steep_shallow":
        out["rest_pattern"] = pat
        ang = float(g("PencilAngle", 20.0))
        if not 0.0 < ang < 90.0:
            raise CamObjError(f"{op.Label}：双切角要在 0° 到 90° 之间")
        if ang != 20.0:
            out["bitangency_deg"] = ang
    return out


BOUNDARY_PROPS = ("BoundaryMode", "BoundarySketches", "Containment", "BoundaryOffset", "ContactPoint", "AvoidSketches", "SurfFaces",
                  "SurfMode", "AvoidClear", "ContactOnly", "AvoidLink")


def sketch_polys(objs, deflection: float = 0.01) -> list:
    """草图里的封闭线 → XY 多边形 [[x, y], …]（全局坐标，按弦高离散；开口的线不算，ADR-0268）"""
    out = []
    for o in objs or []:
        sh = getattr(o, "Shape", None)
        if sh is None or sh.isNull():
            continue
        for w in sh.Wires:
            if not w.isClosed():
                continue
            pts = w.discretize(Deflection=deflection)
            if len(pts) >= 4:
                out.append([[float(p.x), float(p.y)] for p in pts])
    return out


def sketch_curves(objs, deflection: float = 0.01) -> list:
    """草图里所有的线（开口、封闭都算）→ XY 折线 [[x, y], …]（全局坐标，按弦高离散；投影精加工用，ADR-0363）。
    连成线的按线走，没连上的散边一条一条算"""
    out = []
    for o in objs or []:
        sh = getattr(o, "Shape", None)
        if sh is None or sh.isNull():
            continue
        used = set()
        for w in sh.Wires:
            pts = w.discretize(Deflection=deflection)
            if len(pts) >= 2:
                out.append([[float(p.x), float(p.y)] for p in pts])
            used.update(e.hashCode() for e in w.Edges)
        for e in sh.Edges:
            if e.hashCode() not in used:
                pts = e.discretize(Deflection=deflection)
                if len(pts) >= 2:
                    out.append([[float(p.x), float(p.y)] for p in pts])
    return out


def toolpath_curves(op, srcs) -> list:
    """二维刀路投影（ADR-0371）：前面工序的刀路 → XY 折线（连续切削段，快移处断开；下刀、切入切出照样算在段里）。
    来源工序要在本工序同一装夹里、排在前面（排在后面的刀路可能是旧的），自己不算"""
    out = []
    srcs = list(srcs or [])
    if not srcs:
        return out
    st = setup_of(op)
    seq = ops(st) if st is not None else []
    for src in srcs:
        if src is op:
            raise CamObjError(f"{op.Label}：不能投影自己的刀路")
        if src not in seq or seq.index(src) > seq.index(op):
            raise CamObjError(f"{op.Label}：要投影的工序“{src.Label}”要在同一装夹里、排在本工序前面")
        mv = json.loads(getattr(src, "Moves", "") or "[]")
        if not mv:
            raise CamObjError(f"{op.Label}：要投影的工序“{src.Label}”还没有刀路（先算它）")
        run: list = []
        for m in mv:
            if m.get("t") == "feed" and "x" in m and "y" in m:
                p = [float(m["x"]), float(m["y"])]
                if not run or abs(p[0] - run[-1][0]) + abs(p[1] - run[-1][1]) > 1e-9:
                    run.append(p)
            elif m.get("t") == "rapid":
                if len(run) >= 2:
                    out.append(run)
                run = [[float(m["x"]), float(m["y"])]] if "x" in m and "y" in m else []
        if len(run) >= 2:
            out.append(run)
    return out


def boundary_spec(op) -> dict:
    """工序的加工边界属性 → spec["boundary"]（ADR-0268）；什么都没设返回 {}"""
    mode = (getattr(op, "BoundaryMode", "") or "none").strip()
    sm = (getattr(op, "SurfMode", "") or "none").strip()
    faces = [sub for (_o, subs) in getattr(op, "SurfFaces", None) or [] for sub in (subs if isinstance(subs, (list, tuple)) else [subs])]
    avoid = sketch_polys(getattr(op, "AvoidSketches", None))
    b: dict = {}
    if mode != "none":
        b.update(mode=mode, contain=(getattr(op, "Containment", "") or "center").strip(),
                 offset_mm=float(getattr(op, "BoundaryOffset", 0.0) or 0.0), contact_point=bool(getattr(op, "ContactPoint", False)))
        if mode == "curves":
            polys = sketch_polys(getattr(op, "BoundarySketches", None))
            if not polys:
                raise CamObjError(f"{op.Label}：加工边界选了草图，但没选草图或草图里没有封闭的线")
            b["polys"] = polys
    if avoid:
        b["avoid_polys"] = avoid
    if sm in ("touch", "avoid"):
        if not faces:
            raise CamObjError(f"{op.Label}：选中面设成了只铣 / 避开，但没选面")
        b.update(surf_mode=sm, surf_faces=faces)
    if b and float(getattr(op, "AvoidClear", 0.0) or 0.0) > 0:
        b["avoid_clear_mm"] = float(op.AvoidClear)
    if getattr(op, "ContactOnly", False):
        b["contact_only"] = True
    return b


REGION2D_KINDS = ("face", "pocket", "adaptive", "rest", "profile", "chain")   # 加工边界和避让区对这几种 2.5 轴工序生效（ADR-0342）


def region_spec(op) -> dict:
    """2.5 轴工序的加工边界、避让区（ADR-0342）：同一套属性，只认零件外形框 / 草图边界和避让区；三维才有意义的设了报错"""
    b = boundary_spec(op)
    if not b:
        return {}
    if b.get("mode") == "silhouette":
        raise CamObjError(f"{op.Label}：2.5 轴工序的加工边界只能用零件外形框或选中的草图（零件影子只给三维曲面工序）")
    if b.get("contact_point") or b.get("surf_mode") or b.get("contact_only"):
        raise CamObjError(f"{op.Label}：2.5 轴工序不能用接触点边界、选中面、只在接触处走刀（只给三维曲面工序）")
    b.pop("contact_point", None)
    link = (getattr(op, "AvoidLink", "") or "lift").strip()
    if link not in ("lift", "around"):
        raise CamObjError(f"{op.Label}：碰到避让区只能 lift（抬刀越过）或 around（绕过去），不认识 {link!r}")
    if link == "around" and b.get("avoid_polys"):
        if op.OpKind in ("adaptive", "rest"):
            raise CamObjError(f"{op.Label}：自适应开粗、残料清角不能绕过避让区（绕行会整刀吃料），请用抬刀越过")
        b["avoid_link"] = "around"
    return b


FINE_STEP_MM = 0.5    # 三维开粗细分层的上限（ADR-0173）
FLAT_DEG = 0.1        # 平坦区的坡度上限（ADR-0188，书 15 章⑤）：只认真平面，平底在缓坡上留台阶、不如球刀


VISE_CLEAR_MM = 1.0   # 三维精加工离钳口顶面的间隙，与整机仿真的缺省间隙相同（machine_sim.DEFAULT_CLEARANCE_MM）


def _vise_floor(job, setup) -> float | None:
    """平口钳装夹（铣、没有倾斜面）时，三维精加工最低到哪里：钳口顶面 + 间隙（程序坐标，钳口与整机仿真用的同一套，cam_study.vise_jaws）"""
    from freecad_addon.core import cam_study as S

    if job.Kind != "mill" or (setup is not None and getattr(setup, "Frame", "")):
        return None
    nums = [float(x) for x in (job.Fixture or "").replace("，", ",").split(",") if x.strip()]
    st = mill_stock(job)
    if not nums or not st:
        return None
    return float(S.vise_jaws(st, nums[0])[0]["box_mm"][5]) + VISE_CLEAR_MM


def _mill_heights(op) -> dict:
    """铣工序的余量与高度（ADR-0106 Q3b）：0 = 不写（FreeCAD 缺省、不留余量）"""
    out = {}
    for prop, key, kinds in (("AllowRadial", "allow_side", MILL_ALLOW_KINDS), ("AllowAxial", "allow_floor", MILL_ALLOW_KINDS),
                             ("Clearance", "safe_h", MILL_FC_KINDS), ("Retract", "clear_h", MILL_FC_KINDS)):
        v = float(getattr(op, prop, 0.0) or 0.0)
        if v > 0 and op.OpKind in kinds:
            out[key] = v
    return out


def _stock_wider(job) -> bool:
    """毛坯在 X、Y 方向比零件大（四周余量 > 0，或毛坯模型包围盒超出零件 0.01 mm 以上；ADR-0284、0286）"""
    sm = stock_model(job)
    if sm is None:
        return float(getattr(job, "StockSide", 0.0) or 0.0) > 0
    from freecad_addon.fc.cam_fc import exact_bbox

    b, p = exact_bbox(sm), exact_bbox(job.Model.Shape)      # 显示过的形体，BoundBox 按显示网格算：Ø80 的圆能差 0.06，车好的毛坯被当成比零件宽
    return max(p.XMin - b.XMin, b.XMax - p.XMax, p.YMin - b.YMin, b.YMax - p.YMax) > 0.01


def _stock_offsets(job) -> dict:
    """毛坯四周、底面余量（ADR-0284）→ cam_fc.program 的参数；都是 0 时不传（与原来完全一样）；毛坯模型传模型（ADR-0286）"""
    sm = stock_model(job)
    if sm is not None:
        return {"stock_shape": sm}
    out = {}
    for prop, key in (("StockSide", "stock_side"), ("StockBottom", "stock_bottom")):
        v = float(getattr(job, prop, 0.0) or 0.0)
        if v > 0:
            out[key] = v
    return out


def regenerate_mill(op) -> None:
    from freecad_addon.fc import cam_fc

    job = job_of(op)
    specs = [_mill_spec(job, op)]
    if op.OpKind in ("rest", "rest3d"):           # 残料清角、三维残料开粗要知道前面工序铣到哪里：把本装夹里排在前面的去料工序一起算
        before = ops(setup_of(op))
        before = before[:before.index(op)]
        specs = [_mill_spec(job, o) for o in before
                 if o.OpKind in ("face", "pocket", "adaptive", "rest", "profile", "rough3d", "rest3d")] + specs
    if op.OpKind == "rest_finish":                # 三维残料精加工：参考刀取本装夹里排在前面的最后一把精加工刀（不用重算前面的工序）
        before = ops(setup_of(op))
        prev = [o for o in before[:before.index(op)] if o.OpKind in (*FINISH3D_KINDS, "surface", "waterline")]
        if prev:
            specs[-1]["ref_tool"] = _mill_spec(job, prev[-1])["tool"]
    fr = _js(setup_of(op), "Frame", None) if setup_of(op) is not None else None
    r5 = (_rest5x_args(job, op, fr) if op.OpKind in ("rough3d", "rest3d")
          or (op.OpKind == "rest" and rest2d_source(op).get("rest_source") == "stock") else {})
    if fr:                                        # 倾斜面（ADR-0106 C2a）：零件转到平面坐标里算刀路，平面 Z0 取零件沿法向的最高处
        shape = plane_shape(job, fr)
        prog, _stock = cam_fc.program(shape, specs, stock_top=plane_stock_top(job, fr), stock_box=plane_stock(job, fr),
                                      **_stock_offsets(job), **r5)
        top = cam_fc.exact_bbox(shape).ZMax
        from analysis.cam import tilt

        origin = tilt.to_work(fr, [0.0, 0.0, top])
        op.Frame = json.dumps({"origin": [float(v) for v in origin], "x": fr.get("x"), "z": fr["z"]})
    else:
        prog, _stock = cam_fc.program(job.Model.Shape, specs, stock_top=stock_top(job),
                                      **_stock_offsets(job), **r5)
        if getattr(op, "Frame", ""):
            op.Frame = ""
    o = prog["ops"][-1]
    op.Moves = json.dumps(o["moves"])
    op.Spindle = json.dumps(o["spindle"])
    hold = next((m["text"] for m in o["moves"] if m.get("t") == "comment" and str(m.get("text", "")).startswith("刀杆刀柄避让")), None)
    if hold and hold not in (op.Reason or ""):                # 三维开粗刀杆、刀柄挡着刀下不去（ADR-0262）
        op.Reason = (op.Reason or "") + "；" + hold
    if op.OpKind == "chamfer":                                # 去毛刺有边段没倒（刀身会切进旁边的立壁，ADR-0392）：写进工序说明，重算时换掉旧的
        part = next((m["text"] for m in o["moves"] if m.get("t") == "comment" and str(m.get("text", "")).startswith(cam_fc.DEBURR_SKIP)), "")
        op.Reason = (op.Reason or "").split("；" + cam_fc.DEBURR_SKIP)[0] + ("；" + part if part else "")


def stock_model(job):
    """作业的毛坯模型（ADR-0286）→ Part.Shape；没填、不是实体为 None。网格对象（导入的 STL 等，ADR-0336）简化后转成实体"""
    o = getattr(job, "StockModel", None)
    if o is not None and getattr(o, "Shape", None) is None and getattr(o, "Mesh", None) is not None:
        return _mesh_stock(o.Mesh)
    sh = getattr(o, "Shape", None) if o is not None else None
    return sh if sh is not None and not sh.isNull() and sh.Volume > 0 else None


MESH_TOL = 0.05                                   # 网格简化误差上限（mm，ADR-0336）
_MESH_CACHE: dict = {}


def _mesh_solid(mesh):
    """封闭三角网格（FreeCAD Mesh.Mesh）→ Part 实体（ADR-0336）：先简化（误差上限 MESH_TOL，平面上的小三角合并），
    再建实体、合并共面。直接从几十万个三角形建实体太慢。不封闭 → CamObjError"""
    import Part

    m = mesh.copy()
    if m.CountFacets > 2000:
        m.decimate(MESH_TOL, 0.99)
    sh = Part.Shape()
    sh.makeShapeFromMesh(m.Topology, MESH_TOL)
    try:
        so = Part.Solid(Part.Shell(sh.Faces)).removeSplitter()
    except Exception as exc:                      # FreeCAD 抛的是 Part.OCCError 等各种异常
        raise CamObjError("毛坯网格不封闭，转不成实体（检查网格有没有破洞）") from exc
    if not so.isValid() or so.Volume <= 0:
        raise CamObjError("毛坯网格不封闭，转不成实体（检查网格有没有破洞）")
    return so


def _mesh_stock(mesh):
    """网格毛坯（STL 等）→ 实体，按网格内容缓存"""
    b = mesh.BoundBox
    key = (mesh.CountPoints, mesh.CountFacets, round(mesh.Area, 6), round(b.XMin, 6), round(b.YMin, 6), round(b.ZMin, 6),
           round(b.XMax, 6), round(b.YMax, 6), round(b.ZMax, 6))
    if key not in _MESH_CACHE:
        if len(_MESH_CACHE) > 8:
            _MESH_CACHE.clear()
        _MESH_CACHE[key] = _mesh_solid(mesh)
    return _MESH_CACHE[key]


def stock_top(job) -> float:
    """毛坯顶面比零件顶面高多少：毛坯模型取模型最高处（ADR-0286），否则面铣余量 StockTop"""
    sm = stock_model(job)
    if sm is not None:
        return max(0.0, float(sm.BoundBox.ZMax) - float(_js(job, "PartData", {}).get("z_top", 0.0)))
    return float(getattr(job, "StockTop", 0.0) or 0.0)


def mill_stock(job) -> dict | None:
    """铣削毛坯（ADR-0284）：零件包围盒四周放大 StockSide、底面低 StockBottom →
    {"box": [x0, y0, x1, y1], "height": 零件顶面以下的高度, …}（不含顶面余量 StockTop，同 PartData）；没有毛坯数据为 None"""
    d = _js(job, "PartData", {})
    st = d.get("stock")
    if not st:
        return None
    sm = stock_model(job)
    if sm is not None:                            # 毛坯模型（ADR-0286）：范围取它的包围盒
        from freecad_addon.fc.cam_fc import exact_bbox

        b = exact_bbox(sm)                        # 显示过的形体 BoundBox 偏小：Ø80 的毛坯工艺卡上写成 79.9962
        return {**st, "box": [float(b.XMin), float(b.YMin), float(b.XMax), float(b.YMax)],
                "height": float(d.get("z_top", 0.0)) - float(b.ZMin)}
    s = float(getattr(job, "StockSide", 0.0) or 0.0)
    b = float(getattr(job, "StockBottom", 0.0) or 0.0)
    x0, y0, x1, y1 = (float(v) for v in st["box"])
    return {**st, "box": [x0 - s, y0 - s, x1 + s, y1 + s], "height": float(st["height"]) + b}


def stock_work(job):
    """作业的毛坯（工件坐标的长方体：四周、底面按余量放大，顶面高出零件 StockTop，同整机仿真的毛坯）→ (lo, hi)；没有毛坯数据为 None"""
    st = mill_stock(job)
    if not st:
        return None
    top = stock_top(job)
    x0, y0, x1, y1 = st["box"]
    return (x0, y0, -float(st["height"])), (x1, y1, top)


def _earlier_ops(job, op) -> list:
    """作业里排在这道工序前面的工序（前面的装夹全部 + 本装夹里排在前面的），按加工树顺序"""
    out = []
    for s in setups(job):
        os_ = ops(s)
        if op in os_:
            return out + os_[:os_.index(op)]
        out += os_
    return out


def _done_ops(job, objs) -> list[dict]:
    """已算出刀路的工序 → rest5x 的前面工序 [{"tool": 仿真用的刀, "moves", "frame"}]（ADR-0258）"""
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    out = []
    lib = _lib(job)
    have = {t["id"] for t in lib["tools"]}
    for o in objs:
        mv = _js(o, "Moves", None)
        if not mv or o.ToolId not in have:       # 没算出刀路、刀具库里没有这把刀：算不了它铣掉的料，只会多留料
            continue
        out.append({"tool": cam_fc.sim_tool(TL.get(lib, o.ToolId), int(o.ToolNumber)), "moves": mv,
                    "frame": _js(o, "Frame", None) if getattr(o, "Frame", "") else None})
    return out


def _rest5x_args(job, op, fr) -> dict:
    """三维开粗、残料开粗（ADR-0258）：倾斜面装夹的平面、工件坐标的毛坯；残料开粗另带前面装夹已算出刀路的工序"""
    sw = stock_work(job)
    out = {"frame": fr, **({"stock_work": sw} if sw else {})}
    if op.OpKind == "rest3d" or (op.OpKind == "rest" and rest2d_source(op).get("rest_source") == "stock"):   # ADR-0275
        mine = set(ops(setup_of(op))) if setup_of(op) is not None else set()
        out["rest_from"] = _done_ops(job, [o for o in _earlier_ops(job, op) if o not in mine])
    return out


def plane_shape(job, fr):
    """零件模型 → 倾斜面的平面坐标（工件坐标 = 模型坐标减去零件顶面高 z_top；平面坐标 = Rᵀ·(工件坐标 − 原点)）"""
    sh = job.Model.Shape.copy()
    sh.transformShape(plane_matrix(job, fr))
    return sh


def thread_marks(job, fr=None) -> list[dict]:
    """作业零件里孔特征标的螺纹（ADR-0312）；倾斜面装夹 fr 时变换到平面坐标。读不出（不是 PartDesign 实体等）→ []"""
    from freecad_addon.fc import cam_doc

    try:
        return cam_doc.hole_thread_marks(job.Model, plane_matrix(job, fr) if fr else None)
    except (AttributeError, ValueError):
        return []


def plane_matrix(job, fr):
    """模型坐标 → 倾斜面平面坐标的变换矩阵（plane_shape 用）"""
    import FreeCAD

    from analysis.cam import tilt

    z_top = _js(job, "PartData", {}).get("z_top", 0.0)
    R = tilt.matrix(fr)
    o = fr["origin"]
    m = FreeCAD.Matrix()
    for i in range(3):
        for j in range(3):
            setattr(m, f"A{i + 1}{j + 1}", float(R[j, i]))
    t = -(R.T @ [o[0], o[1], o[2] + z_top])
    m.A14, m.A24, m.A34 = (float(v) for v in t)
    return m


def plane_stock(job, fr) -> dict:
    """作业的毛坯（工件坐标的长方体，顶面高出零件 StockTop）→ 平面坐标里斜放的长方体：{"extent", "corner", "rotation"}（FreeCAD 模型坐标同平面坐标）"""
    from analysis.cam import tilt

    st = mill_stock(job)
    top = stock_top(job)
    x0, y0, x1, y1 = st["box"]
    corner_w = [x0, y0, top - float(st["height"])]
    R = tilt.matrix(fr)
    corner_p = R.T @ (np.asarray(corner_w, float) - np.asarray(fr["origin"], float))
    return {"extent": [x1 - x0, y1 - y0, float(st["height"]) + top], "corner": [float(v) for v in corner_p],
            "rotation": [[float(v) for v in row] for row in R.T]}


def plane_stock_top(job, fr) -> float:
    """平面坐标里毛坯最高处比零件最高处高多少（倾斜面上要不要面铣、铣多深）"""
    from itertools import product

    sb = plane_stock(job, fr)
    R = np.asarray(sb["rotation"], float)                  # 平面坐标 = corner + R·(长方体局部坐标)，R = 倾斜面旋转的转置
    c = np.asarray(sb["corner"], float)
    zs = [float((c + R @ (np.asarray(e, float) * sb["extent"]))[2]) for e in product((0, 1), repeat=3)]
    return max(0.0, max(zs) - cam_fc_exact_top(plane_shape(job, fr)))


def face_frame(job, sub: str) -> dict:
    """零件上的一个平面 → 倾斜面（工件坐标）：原点在面的形心，Z = 面朝外的法向，X = 工件 X 在面上的投影（法向是 ±X 时取工件 Y）"""
    face = job.Model.Shape.getElement(sub)
    surf = face.Surface
    if not hasattr(surf, "Axis") or type(surf).__name__ != "Plane":
        raise CamObjError(f"{sub} 不是平面，定不了倾斜面")
    n = surf.Axis * (1 if face.Orientation == "Forward" else -1)
    c = face.CenterOfMass
    z_top = _js(job, "PartData", {}).get("z_top", 0.0)
    from analysis.cam import tilt

    fr = {"origin": [c.x, c.y, c.z - z_top], "z": [n.x, n.y, n.z]}
    R = tilt.matrix(fr)
    return {"origin": fr["origin"], "x": [float(v) for v in R[:, 0]], "z": [float(v) for v in R[:, 2]]}


def _machine_model(job):
    from analysis.cam import machines

    return machines.model(job.Machine)


def _hole_of(job, sub: str) -> dict | None:
    """点的面是某个孔的圆柱 / 圆锥面（主孔、沉孔、孔口锥都算）→ 这个孔（cam_doc.all_holes 的一项）；不是孔的面为 None"""
    from freecad_addon.fc import cam_doc

    shape = job.Model.Shape
    f = shape.getElement(sub)
    if type(f.Surface).__name__ not in ("Cylinder", "Cone"):
        return None
    ax = f.Surface.Axis
    c = f.Surface.Center if type(f.Surface).__name__ == "Cylinder" else f.Surface.Apex
    for h in cam_doc.all_holes(shape):
        a = np.asarray(h["axis"], float)
        if abs(abs(float(a @ [ax.x, ax.y, ax.z])) / ax.Length - 1) > 1e-6:
            continue
        m = np.asarray(next(iter(h["mouth"].values()), [0, 0, 0]), float) if h["mouth"] else None
        if m is None:
            continue
        v = np.asarray([c.x, c.y, c.z], float) - m
        if np.linalg.norm(v - a * float(v @ a)) < 1e-3:
            return h
    return None


def hole_frame(job, h: dict, z=None) -> dict:
    """孔 → 倾斜面（工件坐标）：Z = 进刀方向（指向孔外；不给时按 tilt.hole_groups 的规则从开口里挑），原点在孔口中心"""
    from analysis.cam import tilt

    if not h["open"]:
        raise CamObjError(f"孔 Ø{h['d']:g} 两端都不开口，钻不了")
    if z is None:
        mm = _machine_model(job)
        z = tilt.hole_groups([h], reachable=lambda k: tilt.reach(mm, k) is not None)[0]["z"]
    k = tilt.key_text(z)
    z = next((d for d in h["open"] if tilt._key(d) == tilt._key(z)), z)    # 用孔的精确开口方向（归组的键只到 4 位小数）
    o = h["mouth"][k]
    z_top = _js(job, "PartData", {}).get("z_top", 0.0)
    fr = {"origin": [o[0], o[1], o[2] - z_top], "z": [float(v) for v in z]}
    R = tilt.matrix(fr)
    return {"origin": fr["origin"], "x": [float(v) for v in R[:, 0]], "z": [float(v) for v in R[:, 2]]}


def finish_setup(job):
    """五轴收尾工序（五轴联动、锐边去毛刺）放哪个装夹（ADR-0392）：没有倾斜面装夹时就是装夹 1；有的话，这些工序要等各个方向都铣完再做，
    放在最后一组“五轴收尾”里——不倾斜、零件不重新装夹，只是排在所有定向后面。没有这一组就建"""
    ss = setups(job)
    if all(not getattr(x, "Frame", "") for x in ss):
        return ss[0]
    if _is_finish(ss, ss[-1]):
        return ss[-1]
    return _new_mill_setup(job, T("五轴收尾 {}（不重新装夹）").format(len(ss) + 1))


def _is_finish(ss, s) -> bool:
    """五轴收尾组：排在最后、不倾斜，前面有倾斜面装夹"""
    return s == ss[-1] and not getattr(s, "Frame", "") and any(getattr(x, "Frame", "") for x in ss[:-1])


def _new_mill_setup(job, label: str, frame: str = ""):
    doc = job.Document
    s = doc.addObject("App::DocumentObjectGroupPython", "WqCamSetup")
    SetupProxy(s)
    _attach_vp(s, SetupVP)
    s.Side = str(len(setups(job)) + 1)
    s.Label = label
    s.Frame = frame
    job.addObject(s)
    doc.recompute()
    return s


def _add_tilt_setup(job, fr: dict, fmt: str, what: str):
    """fmt：标签格式（"倾斜面 {}（{}）" 或 "孔方向 {}（{}）"，翻译后填装夹号、点的面 / 方向）。已有“五轴收尾”组时插在它前面（ADR-0392）"""
    ss = setups(job)
    last = ss[-1] if _is_finish(ss, ss[-1]) else None
    s = _new_mill_setup(job, T(fmt).format(len(ss) + 1, what), json.dumps(fr))
    if last is not None:
        g = [o for o in job.Group if o != last]
        job.Group = [*g, last]
        job.Document.recompute()
    return s


@_undo_step("新建倾斜面装夹")
def new_tilt_setup(job, sub: str):
    """铣削作业加一个倾斜面装夹（3+2，ADR-0106 C2a）：点的面定工作平面；面朝上（法向 +Z）的不用倾斜。
    点的是孔的圆柱 / 圆锥面（ADR-0209）：工作平面的 Z 取这个孔的进刀方向，原点在孔口"""
    if job.Kind == "turn":
        raise CamObjError("车削作业没有倾斜面")
    h = _hole_of(job, sub)
    fr = hole_frame(job, h) if h is not None else face_frame(job, sub)
    if abs(fr["z"][2] - 1.0) < 1e-9:
        raise CamObjError(f"{sub} 朝上，不用倾斜：直接在装夹 1 里加工序")
    return _add_tilt_setup(job, fr, "孔方向 {}（{}）" if h is not None else "倾斜面 {}（{}）", sub)


HOLE_SETUP_KINDS = ("drill", "cbore", "csink")   # 按孔方向建的装夹里自动加的孔工序；攻丝、铣螺纹照旧要人确认螺纹后自己加（螺纹孔是推测的）


@_undo_step("按孔方向建装夹")
def hole_setups(job) -> dict:
    """按孔方向自动建倾斜面装夹（ADR-0209，对标清单 C2，同 Fusion 孔识别勾“Multi-Axis Machining”：所有平面上的孔）：
    零件上不从顶面（+Z）进刀的孔按进刀方向归组（tilt.hole_groups），机床回转轴够得着的方向各建一个倾斜面装夹
    （已有同方向的装夹就加在那里），装夹里加钻孔、铣沉孔、锪孔口工序，只做归到这个方向的孔（通孔只钻一次）。
    → {"setups": [装夹], "ops": [工序], "notes": [够不着、两端不开口、孔口在斜面上、没刀等], "card": 工艺卡的工序行}"""
    from analysis.cam import tilt
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_doc

    if job.Kind != "mill":
        raise CamObjError("按孔方向建装夹只用于铣削作业")
    mm = _machine_model(job)
    shape = job.Model.Shape
    up = (0.0, 0.0, 1.0)
    holes = [h for h in cam_doc.all_holes(shape) if not any(tilt._key(o) == up for o in h["open"])]
    notes = [f"未知：孔 Ø{h['d']:g}（轴线 {_vec_text(h['axis'])}）两端都不开口，没编程" for h in holes if not h["open"]]
    holes = [h for h in holes if h["open"]]
    rotary = any(a["type"] == "rotary" for a in mm["axes"])
    groups = tilt.hole_groups(holes, reachable=lambda k: tilt.reach(mm, k) is not None)
    made_s, made_o, card = [], [], []
    z_top = _js(job, "PartData", {}).get("z_top", 0.0)
    for g in groups:
        z = g["z"]
        k = tilt.key_text(z)
        what = "、".join(f"Ø{d:g}×{sum(1 for h in g['holes'] if h['d'] == d)}" for d in sorted({h["d"] for h in g["holes"]}))
        if tilt.reach(mm, z) is None:
            why = "这台机床没有回转轴" if not rotary else "回转轴行程够不着"
            notes.append(f"未知：进刀方向 {_vec_text(z)} 的孔 {what}：{why}，要另一次装夹（翻面 / 侧放），没编程")
            continue
        for h in g["holes"]:
            if h["mouth_tilt_deg"].get(k, 0.0) > 0:
                notes.append(f"未知：孔 Ø{h['d']:g}（孔口 {_vec_text(h['mouth'][k])}）孔口在斜面上（斜 {h['mouth_tilt_deg'][k]:g}°），"
                             "钻头起钻会偏：先点钻或铣出孔口平台，要人定")
        s = next((x for x in setups(job) if getattr(x, "Frame", "") and tilt._key(_js(x, "Frame", {})["z"]) == tilt._key(z)), None)
        if s is None:
            fr = hole_frame(job, g["holes"][0], z)
            s = _add_tilt_setup(job, fr, "孔方向 {}（{}）", _vec_text(z))
            made_s.append(s)
        fr = _js(s, "Frame", {})
        try:
            plan = cam_doc.mill_plan(plane_shape(job, fr), _lib(job), S.iso_group(job.Kienzle), max_rpm=_max_rpm(job),
                                     stock_top=plane_stock_top(job, fr), face=False, pocket=False, profile=False, chamfer=False,
                                     drill=True, holes=True, other_holes_note=False, own_drill=True, threads=thread_marks(job, fr))
        except cam_doc.CamDocError as exc:          # 这个方向一道工序也出不了（例如没有合适的钻头）：写进说明，别的方向照做
            notes.append(f"进刀方向 {_vec_text(z)}（{s.Label}）：{exc}")
            continue
        mine_faces = {f for h in g["holes"] for f in h["faces"]}
        mine_xy = [tilt.to_plane(fr, np.asarray(h["mouth"][k], float) - [0, 0, z_top])[:2] for h in g["holes"]]
        notes += [n for n in plan["notes"] if not n.startswith("未知：孔")]
        for spec, row in zip(plan["ops"], plan["card"], strict=True):
            if spec["type"] not in (*HOLE_SETUP_KINDS, "helix"):
                continue
            if spec["type"] == "drill" and not spec.get("holes"):
                faces = sorted(set(spec.get("faces") or _faces_of_d(job, g["holes"], row)) & mine_faces)
                if not faces:
                    continue
                spec = {**spec, "faces": faces}
            else:
                keep = [hh for hh in spec["holes"] if any(math.hypot(hh[0] - p[0], hh[1] - p[1]) < 1e-2 for p in mine_xy)]
                if not keep:
                    continue
                spec = {**spec, "holes": keep}
            if any(o.OpKind == spec["type"] and o.ToolId == row["tool"] and _op_targets(o) == _spec_targets(spec) for o in ops(s)):
                continue                              # 再按一次：装夹里已有同样的工序，不重复加
            same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == row["tool"]]
            taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
            spec = {**spec, "number": same[0] if same else max(taken, default=0) + 1}
            title = f"{row['title']}（{s.Label}）"            # 带装夹名：各方向同直径的钻孔不重名（FreeCAD 会改重名标签末尾的数字）
            if spec.get("holes") and spec["type"] == "drill":
                title = f"{row['title']}（孔口在斜面上，{s.Label}）"
            row = {**row, "title": title}
            op = _mill_op_from_plan(s, spec, row)
            op.Check = "待确认"
            made_o.append(op)
            card.append({**row, "id": f"h{len(card) + 1}"})
    job.Document.recompute()
    return {"setups": made_s, "ops": made_o, "notes": list(dict.fromkeys(notes)), "card": card}


PLANE_SETUP_KINDS = ("face", "pocket", "adaptive")   # 按斜面 / 侧面建的装夹里自动加的工序（ADR-0387）；倒角不在这里
# （斜着看，顶面与斜面的交线会被当成模型倒角；锐边由去毛刺 ADR-0382 / 0386 做）
PLANE_MIN_WIDTH = 5.0    # 平面的“宽”（面积 / 最长边）小于它不当斜面面铣：模型倒角面、窄斜边由倒角 / 去毛刺做


def _plane_groups(job) -> list[dict]:
    """零件上不朝上（法向不是 +Z）的平面按法向归组 → [{"z": 法向, "faces": [面名]}]，按面积大的在前"""
    from analysis.cam import tilt

    shape = job.Model.Shape
    groups: dict = {}
    for i, f in enumerate(shape.Faces):
        if type(f.Surface).__name__ != "Plane":
            continue
        n = f.Surface.Axis * (1 if f.Orientation == "Forward" else -1)
        if n.z > 1 - 1e-6:
            continue
        k = tilt._key((n.x, n.y, n.z))
        g = groups.setdefault(k, {"z": [n.x, n.y, n.z], "faces": [], "area": 0.0})
        g["faces"].append(f"Face{i + 1}")
        g["area"] += f.Area
    return sorted(groups.values(), key=lambda g: -g["area"])


def _is_top_plane(ps, names) -> bool:
    """平面坐标里这几个面在零件最高处（凸的斜面：整个零件在它下面）、够宽（不是倒角面那样的窄条）"""
    from freecad_addon.fc import cam_fc

    top = cam_fc.exact_bbox(ps).ZMax
    for nm in names:
        f = ps.getElement(nm)
        if (abs(f.BoundBox.ZMax - top) < 1e-3 and abs(f.BoundBox.ZMin - top) < 1e-3
                and f.Area / max(e.Length for e in f.Edges) >= PLANE_MIN_WIDTH):
            return True
    return False


def _names_in(text: str, names) -> bool:
    """说明里提到了这些面名中的某一个（Face1 不匹配 Face10）"""
    return any(re.search(rf"\b{re.escape(b)}(?!\d)", text) for b in names)


def _open_floors(ps) -> tuple[list[str], list[str]]:
    """平面坐标里的型腔底（cam_fc.pocket_floors）分成（朝上敞开的，头顶被挡住的）：从底面上一点往 +Z 看，一路到零件最高处都不在实体里
    才是这个方向铣得到的型腔底；被挡住的多半是朝上型腔的侧壁（斜着看像“底”），归别的方向"""
    import FreeCAD as App

    from freecad_addon.fc import cam_fc

    top = cam_fc.exact_bbox(ps).ZMax
    opened, blocked = [], []
    for nm in cam_fc.pocket_floors(ps, top):
        f = ps.getElement(nm)
        c = f.CenterOfMass
        if not f.isInside(c, 1e-6, True):         # 形心不在面上（L 形底面）：取面上离形心最近的点
            c = f.Vertexes[0].Point + (c - f.Vertexes[0].Point) * 0.5
        z0, n = c.z, max(2, int((top - c.z) / 0.5) + 2)
        hit = any(ps.isInside(App.Vector(c.x, c.y, z0 + 0.05 + (top + 1.0 - z0) * k / n), 1e-6, False) for k in range(n + 1))
        (blocked if hit else opened).append(nm)
    return opened, blocked


def _before_holes(setup, op) -> None:
    """把刚加的面铣、型腔工序排到这个装夹的孔工序前面：先铣出平面再钻孔，钻头不从毛坯的斜面上起钻（ADR-0392）"""
    g = list(setup.Group)
    i = next((k for k, o in enumerate(g) if is_op(o) and o.OpKind in (*HOLE_SETUP_KINDS, "helix")), None)
    if i is not None and i < g.index(op):
        g.insert(i, g.pop(g.index(op)))
        setup.Group = g


@_undo_step("按斜面建装夹")
def plane_setups(job) -> dict:
    """按斜面 / 侧面自动定向（ADR-0387，对标清单 C1，同 hyperMILL 3+2 自动定向、Fusion 按面定向）：零件上不朝上的平面按法向归组，
    机床回转轴够得着的方向在那个倾斜面坐标里按顶面的办法起草（cam_doc.mill_plan）：
    - 面铣：只在斜面（法向不水平）、斜面在那个方向的最高处、够宽、毛坯在它上面还有料时（侧面由装夹 1 的外轮廓铣）；
    - 型腔：底面朝这个方向的型腔、台阶、槽（装夹 1 铣不到）。
    有工序要做的方向才建装夹（已有同方向的装夹就加在那里），孔归“按孔方向建装夹”（ADR-0209）。
    → {"setups": [装夹], "ops": [工序], "notes": [够不着、没刀等], "card": 工艺卡的工序行}"""
    from analysis.cam import tilt
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_doc

    if job.Kind != "mill":
        raise CamObjError("按斜面建装夹只用于铣削作业")
    mm = _machine_model(job)
    rotary = any(a["type"] == "rotary" for a in mm["axes"])
    made_s, made_o, card, notes = [], [], [], []
    for g in _plane_groups(job):
        z = g["z"]
        s = next((x for x in setups(job) if getattr(x, "Frame", "") and tilt._key(_js(x, "Frame", {})["z"]) == tilt._key(z)), None)
        fr = _js(s, "Frame", {}) if s is not None else face_frame(job, g["faces"][0])
        ps = plane_shape(job, fr)
        inclined = abs(z[2]) > 1e-6
        want_face = inclined and _is_top_plane(ps, g["faces"]) and plane_stock_top(job, fr) > MESH_TOL
        opened, blocked = _open_floors(ps)
        if not opened and not want_face:
            continue                                  # 这个方向既没有敞开的型腔底、也不用面铣
        try:
            plan = cam_doc.mill_plan(ps, _lib(job), S.iso_group(job.Kienzle), max_rpm=_max_rpm(job),
                                     stock_top=plane_stock_top(job, fr) if want_face else 0.0, face=want_face, pocket=True,
                                     profile=False, chamfer=False, drill=False, holes=False, other_holes_note=False, spot=False,
                                     ream=False)
        except cam_doc.CamDocError as exc:
            msg = "；".join(x for x in str(exc).split("；") if not _names_in(x, blocked))
            if msg and not msg.startswith("没有可以加工的"):   # 这个方向没有型腔、不用面铣：不是问题，不写
                notes.append(f"方向 {_vec_text(z)}：{msg}")
            continue
        todo = []
        for sp, row in zip(plan["ops"], plan["card"], strict=True):
            if sp["type"] not in PLANE_SETUP_KINDS:
                continue
            if sp.get("faces"):                       # 型腔只留朝这个方向敞开的底面
                keep = [f for f in sp["faces"] if f in opened]
                if not keep:
                    continue
                sp = {**sp, "faces": keep}
            todo.append((sp, row))
        plan["notes"] = [n for n in plan["notes"] if not _names_in(n, blocked)]
        if not todo:
            continue
        if tilt.reach(mm, z) is None:
            why = "这台机床没有回转轴" if not rotary else "回转轴行程够不着"
            what = "、".join(dict.fromkeys(T(row["title"]) for _sp, row in todo))
            notes.append(f"未知：方向 {_vec_text(z)} 的{what}：{why}，要另一次装夹（翻面 / 侧放），没编程")
            continue
        if s is None:
            s = _add_tilt_setup(job, fr, "倾斜面 {}（{}）", _vec_text(z))
            made_s.append(s)
        notes += [n for n in plan["notes"] if not n.startswith("未知：孔")]
        for spec, row in todo:
            if any(o.OpKind == spec["type"] and o.ToolId == row["tool"] and _op_targets(o) == _spec_targets(spec) for o in ops(s)):
                continue                              # 再按一次：装夹里已有同样的工序，不重复加
            same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == row["tool"]]
            taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
            spec = {**spec, "number": same[0] if same else max(taken, default=0) + 1}
            row = {**row, "title": f"{row['title']}（{s.Label}）"}
            op = _mill_op_from_plan(s, spec, row)
            op.Check = "待确认"
            _before_holes(s, op)
            made_o.append(op)
            card.append({**row, "id": f"p{len(card) + 1}"})
    job.Document.recompute()
    return {"setups": made_s, "ops": made_o, "notes": list(dict.fromkeys(notes)), "card": card}


REST_SOURCE_KINDS = ("rough3d", "rest3d")


@_undo_step("按残料建装夹")
def rest_setups(job) -> dict:
    """按残料自动定向（ADR-0258，对标清单 C7）：作业里已有的工序走完后，顶面往下铣不到的残料（侧面型腔、倒扣下面）按方向归组，
    机床回转轴够得着的方向各建一个倾斜面装夹（已有同方向的装夹就加在那里），加一道三维残料开粗，刀具与参数取作业里最后一道
    三维开粗 / 残料开粗，状态“待确认”。→ {"setups", "ops", "notes", "dirs": [{"z", "points"}], "total", "left"}"""
    from analysis.cam import rest5x, tilt
    from freecad_addon.fc import cam_rough3d

    if job.Kind != "mill":
        raise CamObjError("按残料建装夹只用于铣削作业")
    all_ops = [o for s in setups(job) for o in ops(s)]
    src = [o for o in all_ops if o.OpKind in REST_SOURCE_KINDS]
    if not src:
        raise CamObjError("先加一道三维开粗（顶面方向），再按残料建装夹：残料开粗的刀具、参数取它的")
    src = src[-1]
    sw = stock_work(job)
    if sw is None:
        raise CamObjError("作业没有毛坯数据，算不了残料")
    lib = _lib(job)
    from analysis.cam import tools as TL

    spec = cam_rough3d.tool_spec(TL.get(lib, src.ToolId))
    allow = float(src.AllowRadial or 0.0) or 0.3
    gap = allow + max(float(src.AllowAxial or 0.0), allow) + rest5x.AUTO_H
    z_top = _js(job, "PartData", {}).get("z_top", 0.0)
    tri = cam_rough3d.triangles(job.Model.Shape, z_top, 0.1)
    P = rest5x.leftover_points(*sw, tri, _done_ops(job, all_ops), gap=gap)
    mm = _machine_model(job)
    have = [tilt._key(_js(s, "Frame", {})["z"]) for s in setups(job) if getattr(s, "Frame", "")]
    r = rest5x.directions(P, tri, spec, allow, reachable=lambda k: tilt.reach(mm, k) is not None,
                          skip=[(0.0, 0.0, 1.0), *have], gap=gap)
    made_s, made_o, notes = [], [], []
    bb = job.Model.Shape.BoundBox
    for d in r["dirs"]:
        z = d["z"]
        s = next((x for x in setups(job) if getattr(x, "Frame", "") and tilt._key(_js(x, "Frame", {})["z"]) == tilt._key(z)), None)
        if s is None:
            R = tilt.matrix({"origin": [0.0, 0.0, 0.0], "z": z})
            fr = {"origin": [bb.Center.x, bb.Center.y, bb.Center.z - z_top], "x": [float(v) for v in R[:, 0]], "z": [float(v) for v in R[:, 2]]}
            s = _add_tilt_setup(job, fr, "残料方向 {}（{}）", _vec_text(z))
            made_s.append(s)
        if any(o.OpKind == "rest3d" and o.ToolId == src.ToolId for o in ops(s)):
            continue                                  # 再按一次：装夹里已有同一把刀的残料开粗，不重复加
        op = new_op(s, "rest3d", tool_id=src.ToolId, tool_n=src.ToolNumber, vc=src.Vc, feed=src.Feed, ap=src.Ap, stepover=src.StepOver,
                    reason=f"按残料自动定向（ADR-0258）：这个方向铣得到 {d['points']} / {r['total']} 个残料点")
        op.AllowRadial, op.AllowAxial = float(src.AllowRadial or 0.0), float(src.AllowAxial or 0.0)
        op.Label = f"{T('三维残料开粗')}（{s.Label}）"
        op.Check = "待确认"
        made_o.append(op)
    if r["left"]:
        notes.append(f"未知：还有 {r['left']} / {r['total']} 个残料点（间距 {rest5x.AUTO_H:g} mm）哪个够得着的方向都铣不到"
                     "（倒扣更深、或机床回转轴够不着）：要换装夹或五轴联动")
    if not r["total"]:
        notes.append("已有工序走完后没有离零件超过余量的残料，不用加方向")
    job.Document.recompute()
    return {"setups": made_s, "ops": made_o, "notes": notes, **r}


def _op_targets(op):
    """工序加工哪些孔：按面点选的面名，或孔表（程序坐标，取 3 位小数）"""
    faces = sorted(sub for (_o, subs) in op.Geometry for sub in subs) if op.Geometry else []
    hd = _js(op, "HoleData", {}) if hasattr(op, "HoleData") else {}
    return faces, sorted(tuple(round(float(v), 3) for v in h) for h in hd.get("holes", []))


def _spec_targets(spec):
    return sorted(spec.get("faces") or []), sorted(tuple(round(float(v), 3) for v in h) for h in spec.get("holes", []))


def _faces_of_d(job, holes, row) -> list[str]:
    """起草没按面点选（同直径能钻的面都是本方向的孔）：按刀径取这一组里直径相同的孔的面"""
    from analysis.cam import tools as TL

    d = float(TL.get(_lib(job), row["tool"]).get("diameter_mm", -1))
    return [f for h in holes if abs(h["d"] - d) < 1e-3 for f in h["faces"]]


def _max_rpm(job) -> float:
    from analysis.cam import machines

    return float(machines.get(job.Machine)["max_rpm"])


def _vec_text(v) -> str:
    return "(" + ", ".join(f"{0.0 if abs(float(x)) < 5e-5 else float(x):.4g}" for x in v) + ")"


def regenerate_probe(op) -> None:
    """测头测量（ADR-0245）：点选的面 → 测量项（ProbeData）；刀路只画测针走过的路（显示用，程序按测量项写测量循环）"""
    from analysis.cam import probe as PR
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    job = job_of(op)
    if job.Kind != "mill":
        raise CamObjError("测头测量只在铣削作业里做（车床测头还没做，ADR-0245 第 7 条）")
    if setup_of(op) is not None and getattr(setup_of(op), "Frame", ""):
        raise CamObjError("倾斜面装夹上的测头测量还没做（ADR-0245 第 7 条）")
    tool = TL.get(_lib(job), op.ToolId)
    if tool.get("kind") != "probe":
        raise CamObjError("测头测量的刀要是测头（刀具库 kind = probe）")
    faces = [sub for (_o, subs) in op.Geometry for sub in subs] if op.Geometry else []
    try:
        items = cam_fc.probe_items(job.Model.Shape, faces, float(tool["diameter_mm"]))
    except cam_fc.CamFcError as exc:
        raise CamObjError(str(exc)) from exc
    act = (getattr(op, "ProbeAction", "") or "set_wcs").strip()
    chars = [c.strip() for c in str(getattr(op, "ProbeChars", "") or "").replace("，", ",").split(",")]
    for i, it in enumerate(items):
        it["action"] = act
        if act == "inspect" and i < len(chars) and chars[i]:
            it["char"] = chars[i]                     # 气泡号由人写，按测量项顺序（ADR-0265 65d）
        it["feed"] = float(getattr(op, "ProbeFeed", 0.0) or PROBE_FEED)
        if act == "inspect":
            it["tol"] = float(getattr(op, "ProbeTol", 0.0) or 0.0)
        try:
            PR.validate(it, float(tool["diameter_mm"]) / 2)
        except PR.ProbeError as exc:
            raise CamObjError(str(exc)) from exc
    safe = stock_top(job) + PROBE_SAFE_ABOVE
    op.ProbeData = json.dumps({"items": items, "safe": safe}, ensure_ascii=False)
    r = float(tool["diameter_mm"]) / 2
    mv, pos = [], None
    for it in items:                                  # 显示用的测针路径：与 sim.parse 展开的一样
        sx, sy, sz = PR.start(it, r)
        mv += [{"t": "rapid", "x": sx, "y": sy, "z": safe}, {"t": "feed", "x": sx, "y": sy, "z": sz, "f": it["feed"]}]
        pos = (sx, sy, sz)
        line = PR.iso_cycle({**it, "wcs": 54}, lambda v: f"{v:.4f}")
        w = {k: float(v) for k, v in re.findall(r"([A-Z])([-+]?\d+(?:\.\d*)?)", line.split(" ", 2)[2])}
        for tgt, _touch in PR.expand(int(line.split()[1][1:]), w, pos, r):
            mv.append({"t": "feed", "x": tgt[0], "y": tgt[1], "z": tgt[2], "f": it["feed"]})
        mv.append({"t": "rapid", "x": sx, "y": sy, "z": safe})
    op.Moves = json.dumps(mv)
    op.Spindle = json.dumps({"rpm": 0})


@_undo_step("重算刀路")
def regenerate(op) -> None:
    if op.OpKind == "probe":
        regenerate_probe(op)
        op.recompute()
        return
    if op.OpKind in LIVE_KINDS:
        regenerate_live(op)
    elif op.OpKind in FIVE_KINDS:
        regenerate_five(op)
    else:
        (regenerate_turn if job_of(op).Kind == "turn" else regenerate_mill)(op)
    eds = _js(op, "Edits", [])
    if eds:                                           # 刀路编辑（ADR-0236）：重算后按顺序重新套用；段号对不上就报错（整步撤回），不猜
        op.Moves = json.dumps(_apply_edits(json.loads(op.Moves or "[]"), eds))
    op.recompute()


def _apply_edits(moves, eds):
    from analysis.cam import pathedit as PE

    try:
        return PE.apply(moves, eds)
    except PE.PathEditError as exc:
        raise CamObjError(str(exc)) from exc


@_undo_step("编辑刀路")
def edit_path(op, edit: dict) -> None:
    """给工序加一条刀路编辑（ADR-0236）：先在当前刀路上试，成了才记进 Edits；工序回到草稿"""
    if op.OpKind in FIVE_KINDS or op.OpKind in LIVE_KINDS or op.OpKind == "probe":
        raise CamObjError("五轴、动力刀、测头工序的刀路编辑还没做")
    mv = _apply_edits(json.loads(op.Moves or "[]"), [edit])
    if not hasattr(op, "Edits"):
        op.Proxy.setup(op)
    op.Edits = json.dumps(_js(op, "Edits", []) + [edit], ensure_ascii=False)
    op.Moves = json.dumps(mv)
    op.Status = "草稿"
    op.recompute()


@_undo_step("清除刀路编辑")
def clear_edits(op) -> None:
    if not _js(op, "Edits", []):
        return
    op.Edits = "[]"
    regenerate(op)
    op.Status = "草稿"


def path_blocks(op) -> int:
    from analysis.cam import pathedit as PE

    return PE.count(json.loads(op.Moves or "[]"))


@_undo_step("拆分工序")
def split_op(op, at: int):
    """在第 at 段前把工序拆成两道：原工序留 1 … at−1 段，后面的放进紧跟着的副本（ADR-0236）"""
    n = path_blocks(op)
    if not 2 <= at <= n:
        raise CamObjError(f"拆分：要在第 2 … {n} 段之间选（现在 {at}）")
    c = copy_op(op)
    edit_path(c, {"op": "keep", "from": at, "to": n})
    edit_path(op, {"op": "keep", "from": 1, "to": at - 1})
    return c


# ---------------------------------------------------------------- 车铣中心的动力刀工序（ADR-0106 C2b 界面）
def _is_mill_turn(job) -> bool:
    from analysis.cam import machines

    return job.Kind == "turn" and machines.get(job.Machine)["kind"] == "mill_turn"


def _design_prof(job):
    from analysis.cam import paths as P

    d = _js(job, "PartData", {})
    return d.get("profile") or P.design_profile(d["segments"], d.get("chamfer_mm", 0.0))   # t 从左端 0 起向右


def _turned_r(job, z_work: float, side: str = "right") -> float:
    """车完的外圆半径（这次装夹的工件坐标 z：右端装夹 Z0 在右端面，调头装夹 Z0 在原来的左端面，都向卡盘为负）"""
    from analysis.cam import paths as P

    prof = _design_prof(job)
    t = z_work + float(prof[-1][0]) if side == "right" else -z_work
    return P.d_at(prof, t) / 2.0


def _to_side(job, side: str):
    """模型坐标 → 这次装夹的工件坐标（右端：z − z_right；调头：绕 Y 轴转 180°，x → −x，z → z_left − z）"""
    zr = float(_js(job, "PartData", {})["z_right"])
    if side == "right":
        return lambda x, y, z: (x, y, z - zr)
    zl = zr - float(_design_prof(job)[-1][0])
    return lambda x, y, z: (-x, y, zl - z)


def _exact_box(face):
    """面的精确包围盒（顶点 + 圆弧在轴向极值处的点；BoundBox 按三角化算，有时偏松）：[xmin, ymin, zmin, xmax, ymax, zmax]"""
    import math as _m

    pts = [v.Point for v in face.Vertexes]
    for e in face.Edges:
        if type(e.Curve).__name__ != "Circle":
            continue
        a0, a1 = e.ParameterRange
        if a1 - a0 >= 2 * _m.pi - 1e-9:
            pts += [e.valueAt(a0 + k * _m.pi / 2) for k in range(4)]
            continue
        k0 = _m.ceil((a0 - 1e-12) / (_m.pi / 2))
        k = k0
        while k * _m.pi / 2 <= a1 + 1e-12:              # 圆弧参数里每过 90° 一个极值点（圆弧在坐标平面里时）
            pts.append(e.valueAt(k * _m.pi / 2))
            k += 1
        pts += [e.valueAt(a0), e.valueAt(a1)]
    xs, ys, zs = [p.x for p in pts], [p.y for p in pts], [p.z for p in pts]
    return [min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)]


def live_feature(job, sub: str, kind: str, side: str = "right") -> dict:
    """点的面 → 动力刀工序的特征（这次装夹的工件坐标：Z0 在朝外的端面，向卡盘为负；调头装夹绕 Y 轴转 180°）。
    端面铣：法向朝外端的平底面（长圆槽或圆角矩形型腔的底）；圆柱面键槽：法向径向的平底面（沿 Z 的长圆）"""
    import math as _m

    from analysis.cam import millturn as MT

    tw = _to_side(job, side)
    end = "右端" if side == "right" else "左端"
    face = job.Model.Shape.getElement(sub)
    if kind == "live_incl_hole":
        return _incl_hole_feature(job, face, sub, tw, side)
    if type(face.Surface).__name__ != "Plane":
        raise CamObjError(f"{sub} 不是平面：点槽底或型腔底")
    n0 = face.normalAt(0, 0)
    n = tw(n0.x, n0.y, n0.z)
    n = (n[0], n[1], n0.z if side == "right" else -n0.z)       # 方向只转不平移
    bx = _exact_box(face)
    corners = [tw(x, y, z) for x in (bx[0], bx[3]) for y in (bx[1], bx[4]) for z in (bx[2], bx[5])]
    x0, y0, z0 = (round(min(c[i] for c in corners), 6) for i in range(3))
    x1, y1 = (round(max(c[i] for c in corners), 6) for i in range(2))
    if kind == "live_face":
        if n[2] < 1 - 1e-6:
            raise CamObjError(f"{sub} 不朝{end}：端面铣点{end}端面上的槽底、型腔底")
        if not all(type(e.Curve).__name__ in ("Line", "LineSegment", "Circle") for e in face.OuterWire.Edges):
            raise CamObjError(f"{sub} 的外形不是直线和圆弧：只做长圆槽、圆角矩形型腔")
        ft = MT.classify_face(face.Area, x0, y0, x1, y1)
        if ft is None or len(face.Wires) > 1:
            raise CamObjError(f"{sub} 认不出是长圆槽还是圆角矩形型腔：别的形状还没做")
        # 槽口在这次装夹朝外的端面（Z0）；落在台阶端面上的还不做
        ft.update({"z0": 0.0, "depth": round(-z0, 6)})
        if ft["depth"] <= 0:
            raise CamObjError(f"{sub} 不在{end}端面以下")
        return ft
    if abs(n[2]) > 1e-6:
        raise CamObjError(f"{sub} 不是沿轴向的平面：圆柱面键槽点键槽底")
    if kind == "live_flat":
        return _flat_feature(job, face, sub, tw, n, side)
    c0 = face.CenterOfMass
    c = tw(c0.x, c0.y, c0.z)
    r_bot = c[0] * n[0] + c[1] * n[1]                     # 槽底到轴线的距离（法向朝外）
    if r_bot <= 0:
        raise CamObjError(f"{sub} 的法向朝里：点键槽底面")
    ang = _m.degrees(_m.atan2(n[1], n[0]))
    ends: dict = {}                                       # 圆弧按圆心归并（一段半圆有时被切成两条边）
    for e in face.Edges:
        if type(e.Curve).__name__ == "Circle":
            k = tw(e.Curve.Center.x, e.Curve.Center.y, e.Curve.Center.z)
            ends.setdefault(tuple(round(v, 6) for v in k), set()).add(round(e.Curve.Radius, 6))
    radii = {r for rs in ends.values() for r in rs}
    if len(ends) != 2 or len(radii) != 1:
        raise CamObjError(f"{sub} 不是两端半圆的键槽底：别的形状还没做")
    w = 2 * radii.pop()                                   # 两端半圆：槽宽 = 直径，圆心定两端
    zb, za = sorted(k[2] for k in ends)
    st = (za - zb) * w + _m.pi * w * w / 4
    if abs(face.Area - st) > 0.01 * face.Area:
        raise CamObjError(f"{sub} 不是两端半圆的键槽底：别的形状还没做")
    r_out = _turned_r(job, (za + zb) / 2, side)
    return {"type": "keyway", "angle": round(ang, 6) + 0.0, "width": round(w, 6), "za": round(za, 6), "zb": round(zb, 6),
            "r_outer": round(r_out, 6), "depth": round(r_out - r_bot, 6)}


def live_side(job, sub: str, kind: str) -> str:
    """点的面该在哪次装夹铣：端面铣看面朝哪端；键槽看它在第一次装夹车到的范围内（右端到最大直径段）还是在调头后车的那一头"""
    from analysis.cam import paths as P

    face = job.Model.Shape.getElement(sub)
    if kind == "live_face":
        return "right" if face.normalAt(0, 0).z > 0 else "left"
    # 键槽、平底槽：按所在的轴段
    zr = float(_js(job, "PartData", {})["z_right"])
    reach = P.setup_profile(_design_prof(job), "right")[1]
    return "right" if face.CenterOfMass.z - zr >= -reach - 1e-9 else "left"


def _flat_feature(job, face, sub, tw, n, side):
    """圆柱面上的平底槽（C 分度 + Y 轴铣）：槽底平面坐标 u = 切向（分度后的机床 Y）、v = Z；外形按圆弧认长圆或圆角矩形"""
    import math as _m

    ang = _m.degrees(_m.atan2(n[1], n[0]))
    tu = (-n[1], n[0])
    c0 = face.CenterOfMass
    c = tw(c0.x, c0.y, c0.z)
    r_bot = c[0] * n[0] + c[1] * n[1]
    if r_bot <= 0:
        raise CamObjError(f"{sub} 的法向朝里：点平底槽的底面")
    uv = lambda p: (round(p[0] * tu[0] + p[1] * tu[1], 6), round(p[2], 6))
    arcs: dict = {}
    for e in face.Edges:
        if type(e.Curve).__name__ == "Circle":
            k = uv(tw(e.Curve.Center.x, e.Curve.Center.y, e.Curve.Center.z))
            arcs.setdefault(k, set()).add(round(e.Curve.Radius, 6))
        elif type(e.Curve).__name__ not in ("Line", "LineSegment"):
            raise CamObjError(f"{sub} 的外形不是直线和圆弧：只做长圆、圆角矩形平底槽")
    radii = {r for rs in arcs.values() for r in rs}
    if len(radii) > 1 or len(face.Wires) > 1:
        raise CamObjError(f"{sub} 认不出是长圆还是圆角矩形平底槽：别的形状还没做")
    if len(arcs) == 2:
        (a, b), r = sorted(arcs), radii.pop()
        shape = {"type": "slot", "a": [a[0], a[1]], "b": [b[0], b[1]], "width": round(2 * r, 6)}
        area = _m.dist(a, b) * 2 * r + _m.pi * r * r
    elif len(arcs) in (0, 4):
        r = radii.pop() if radii else 0.0
        pts = [uv(tw(v.Point.x, v.Point.y, v.Point.z)) for v in face.Vertexes] if not arcs else \
            [(cu + su * r, cv + sv * r) for cu, cv in arcs for su in (-1, 1) for sv in (-1, 1)]
        u0, v0 = min(p[0] for p in pts), min(p[1] for p in pts)
        u1, v1 = max(p[0] for p in pts), max(p[1] for p in pts)
        shape = {"type": "pocket", "rect": [u0, v0, u1, v1], "corner_r": round(r, 6)}
        area = (u1 - u0) * (v1 - v0) - (4 - _m.pi) * r * r
    else:
        raise CamObjError(f"{sub} 认不出是长圆还是圆角矩形平底槽：别的形状还没做")
    if abs(face.Area - area) > 0.01 * face.Area:
        raise CamObjError(f"{sub} 认不出是长圆还是圆角矩形平底槽：别的形状还没做")
    r_out = _turned_r(job, c[2], side)
    return {"type": "flat", "angle": round(ang, 6) + 0.0, "r_outer": round(r_out, 6), "depth": round(r_out - r_bot, 6), "shape": shape}


def _incl_hole_feature(job, face, sub, tw, side) -> dict:
    """斜孔（ADR-0196，书 24 章⑦）：点孔的内圆柱面 → {"type": "incl_hole", "at", "b_deg", "c_deg", "d", "depth"}（这次装夹的工件坐标）。
    孔轴线上两头的边：中心沿轴线往外一点不在零件里的是孔口；孔口、孔底的位置取那一头边上各点在轴线上投影的平均（平面斜切的椭圆，平均就是中心）。
    刀轴 w 从孔底指向孔口；b = asin(w_z)、c = atan2(w_y, w_x)（B 0 径向、90 轴向，同机床约定）"""
    import math as _m

    if type(face.Surface).__name__ != "Cylinder":
        raise CamObjError(f"{sub} 不是圆柱面：斜孔点孔的内圆柱面")
    ax = face.Surface.Axis
    c0 = face.Surface.Center
    r = float(face.Surface.Radius)
    edges = []
    for e in face.Edges:
        if type(e.Curve).__name__ == "Line":
            continue
        if type(e.Curve).__name__ in ("Circle", "Ellipse"):      # 孔底圆、平面斜切的椭圆：中心在轴线上，取精确中心
            ts = [(e.Curve.Center - c0).dot(ax)]
        else:
            pts = e.discretize(Distance=r / 50.0)          # 其他曲线：按弧长等分取点的平均
            if e.isClosed() and len(pts) > 1:
                pts = pts[:-1]
            ts = [(p - c0).dot(ax) for p in pts]
        edges.append((sum(ts) / len(ts), ts))
    if len(edges) < 2:
        raise CamObjError(f"{sub} 认不出孔口和孔底：只做两头都有边的圆柱孔")
    lo_m, hi_m = min(m_ for m_, _ in edges), max(m_ for m_, _ in edges)
    mid = (lo_m + hi_m) / 2
    lo_ts = [t for m_, ts in edges if m_ < mid for t in ts]
    hi_ts = [t for m_, ts in edges if m_ >= mid for t in ts]
    t_lo, t_hi = sum(lo_ts) / len(lo_ts), sum(hi_ts) / len(hi_ts)
    shape = job.Model.Shape
    out_hi = not shape.isInside(c0 + ax * (t_hi + 0.5), 1e-6, True)
    out_lo = not shape.isInside(c0 + ax * (t_lo - 0.5), 1e-6, True)
    if out_hi == out_lo:
        raise CamObjError(f"{sub} 是通孔或认不出孔口：斜孔只做盲孔")
    mouth, bottom, sgn = (t_hi, t_lo, 1.0) if out_hi else (t_lo, t_hi, -1.0)
    m = c0 + ax * mouth
    at = tw(m.x, m.y, m.z)
    a0 = tw(0.0, 0.0, 0.0)
    a1 = tw(ax.x * sgn, ax.y * sgn, ax.z * sgn)
    w = [a1[i] - a0[i] for i in range(3)]
    nw = _m.sqrt(sum(v * v for v in w))
    w = [v / nw for v in w]
    b = _m.degrees(_m.asin(max(-1.0, min(1.0, w[2]))))
    c = _m.degrees(_m.atan2(w[1], w[0])) if abs(w[2]) < 1 - 1e-9 else 0.0
    return {"type": "incl_hole", "at": [round(v, 6) for v in at], "b_deg": round(b, 6), "c_deg": round(c, 6),
            "d": round(2 * r, 6), "depth": round(abs(mouth - bottom), 6)}


def _endmills(job, d_max: float, exact: float | None = None):
    lib = _lib(job)
    em = [t for t in lib["tools"] if t.get("kind") in ("endmill", "flat_endmill") and t.get("diameter_mm")]
    if exact is not None:
        return [t for t in em if abs(float(t["diameter_mm"]) - exact) < 1e-6]
    return sorted([t for t in em if float(t["diameter_mm"]) <= d_max + 1e-9], key=lambda t: -float(t["diameter_mm"]))


@_undo_step("添加动力刀工序")
def add_live_op(setup, kind: str, sub: str):
    """车铣中心的车削作业：右端装夹加一道动力刀工序（点的面定特征；刀从刀具库里按槽宽 / 圆角挑；参数取样本的中间值）"""
    from freecad_addon.core import cam_study as S

    job = job_of(setup) or next(p for p in setup.InList if is_job(p))
    if kind not in LIVE_KINDS:
        raise CamObjError(f"没有这种动力刀工序：{kind}")
    if not _is_mill_turn(job):
        raise CamObjError("动力刀工序要在车铣中心上：作业的机床选车铣中心")
    ft = live_feature(job, sub, kind, setup.Side)
    if ft["type"] == "incl_hole":                         # 斜孔（ADR-0196）：要 B 轴车铣中心；刀按孔径挑钻头，没有就挑同径立铣刀
        from analysis.cam import machine_model as MMD
        from analysis.cam import machines as MC

        if MMD.b_axis(MC.get(job.Machine)["model"]) is None:
            raise CamObjError(f"{job.Machine} 没有 B 轴：斜孔要 B 轴车铣中心（ADR-0196）")
        lib = _lib(job)
        tools = [t for t in lib["tools"] if t.get("kind") == "drill" and abs(float(t.get("diameter_mm") or 0) - ft["d"]) < 1e-6]
        tools = tools or _endmills(job, 0, exact=ft["d"])
        if not tools:
            raise CamObjError(f"刀具库里没有 Ø{ft['d']:g} 的钻头或立铣刀：斜孔按孔径选刀")
    elif ft["type"] == "flat":                              # 平底槽：刀不大于槽宽（长圆）或 2× 圆角（圆角矩形）
        sh = ft["shape"]
        if sh["type"] == "slot":
            lim = sh["width"]
        else:
            w = min(sh["rect"][2] - sh["rect"][0], sh["rect"][3] - sh["rect"][1])
            lim = min(2 * sh["corner_r"], w) if sh["corner_r"] > 0 else w / 2
        tools = _endmills(job, lim)
        if not tools:
            raise CamObjError(f"刀具库里没有不大于 Ø{lim:g} 的立铣刀")
    elif kind == "live_keyway" or ft["type"] == "slot":
        tools = _endmills(job, 0, exact=ft["width"])
        if not tools and ft["type"] == "keyway":
            # 没有刀径 = 槽宽的刀（书 23 章⑤，ADR-0188）：圆柱插补偏 C 两刀槽壁会斜，改成 C 分度 + Y 铣长圆槽，槽壁平行
            tools = _endmills(job, ft["width"] - 1e-6)
            if tools:
                ft = {"type": "flat", "angle": ft["angle"], "r_outer": ft["r_outer"], "depth": ft["depth"],
                      "shape": {"type": "slot", "a": [0.0, ft["za"]], "b": [0.0, ft["zb"]], "width": ft["width"]},
                      "from_keyway": True}
        if not tools:
            raise CamObjError(f"刀具库里没有 Ø{ft['width']:g} 的立铣刀：键槽、端面槽按槽宽选刀，请先在刀具库里加")
    else:
        w = min(ft["rect"][2] - ft["rect"][0], ft["rect"][3] - ft["rect"][1])
        lim = min(2 * ft["corner_r"], w) if ft["corner_r"] > 0 else w / 2
        tools = _endmills(job, lim)
        if not tools:
            raise CamObjError(f"刀具库里没有不大于 Ø{lim:g} 的立铣刀")
    t = tools[0]
    from analysis.cam import tools as TL

    cc = TL.cutting_for(t, S.iso_group(job.Kienzle), TL.operation_for(kind)) or {}
    mid = lambda r: (r.get("min", 0.0) + r.get("max", 0.0)) / 2 if r and r.get("min") is not None and r.get("max") is not None else 0.0
    vc, fz = mid(cc.get("vc_m_min")), mid(cc.get("fz_mm"))
    taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)] + list(TURN_TOOL_N.values())
    same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == t["id"] and o.OpKind in LIVE_KINDS]
    op = new_op(setup, kind, tool_id=t["id"], tool_n=same[0] if same else max(taken) + 1, vc=vc, feed=fz,
                ap=(min(ft["depth"], float(t["diameter_mm"]) / 2) if ft["type"] != "incl_hole"      # 斜孔：每次啄进不超过样本切深（ADR-0196）
                    else min(ft["depth"], float((cc.get("ap_mm") or {}).get("max") or float(t["diameter_mm"]) / 2))),
                reason=("刀具样本没有这个材料组的参数，vc、fz 待填" if not (vc and fz) else
                        ("刀库没有槽宽的刀：用小一号的刀、C 分度 + Y 铣（槽壁平行，书 23 章⑤）；参数取样本范围的中间值"
                         if ft.get("from_keyway") else "槽宽 / 圆角定刀径；参数取样本范围的中间值")))

    op.Geometry = [(job.Model, sub)]
    op.HoleData = json.dumps({"feature": ft}, ensure_ascii=False)
    if vc and fz:
        regenerate(op)
    op.Check = "待确认"
    return op


def live_program_op(job, op) -> dict:
    """动力刀工序 → 车铣程序里的工序（analysis.cam 的 live_ops）"""
    mv = _js(op, "Moves", [])
    if not mv:
        raise CamObjError(f"{op.Label} 还没有刀路：填好 vc、fz 后右键“重算刀路”")
    ft = _js(op, "HoleData", {})["feature"]
    from analysis.cam import tools as TL

    d = float(TL.get(_lib(job), op.ToolId)["diameter_mm"])
    interp = ({"cyl": ft["r_outer"]} if ft["type"] == "keyway" else {"index": ft["angle"]} if ft["type"] == "flat"
              else {"index": ft["c_deg"], "b": ft["b_deg"]} if ft["type"] == "incl_hole" else "polar")
    t = TL.get(_lib(job), op.ToolId)
    tool = {"n": op.ToolNumber, "d": d}
    if t.get("kind") == "drill":
        tool["kind"] = "drill"
        if t.get("tip_angle_deg"):
            tool["tip_angle"] = float(t["tip_angle_deg"])
    return {"tool": tool, "spindle": _js(op, "Spindle", {}), "title": op.Label, "interp": interp, "moves": mv}


def regenerate_live(op) -> None:
    from analysis.cam import millturn as MT
    from analysis.cam import paths as P
    from analysis.cam import tools as TL

    job = job_of(op)
    ft = _js(op, "HoleData", {})["feature"]
    t = TL.get(_lib(job), op.ToolId)
    d = float(t["diameter_mm"])
    z_teeth = int(t.get("flutes") or t.get("teeth") or 0)
    if op.Vc <= 0 or op.Feed <= 0 or z_teeth <= 0:
        raise CamObjError(f"{op.Label}：vc、fz 要大于 0，刀具要写刃数")
    from analysis.cam import machines

    rpm = P.spindle_rpm(op.Vc, d, float(machines.get(job.Machine)["max_rpm"]))
    f = P.mill_feed(op.Feed, z_teeth, rpm)
    ap = op.Ap if op.Ap > 0 else d / 2
    if ft["type"] == "incl_hole":                         # 斜孔（ADR-0196）：每次啄进按 Ap
        mv = MT.inclined_hole_op({**ft, "peck": ap if ap < ft["depth"] else None}, {"n": op.ToolNumber, "d": d}, rpm, f / 2)["moves"]
    elif ft["type"] == "keyway":
        mv = MT.keyway_moves(ft["angle"], ft["r_outer"], ft["depth"], ft["za"], ft["zb"], d, ap, f, f / 2)
    elif ft["type"] == "flat":
        mv = MT.flat_moves(ft, d, ap, f, f / 2, stepover=op.StepOver or 0.5)
    else:
        mv = MT.face_moves(ft, d, ap, f, f / 2, stepover=op.StepOver or 0.5)
    op.Moves = json.dumps(mv)
    op.Spindle = json.dumps({"rpm": round(rpm)})


# ---------------------------------------------------------------- 五轴联动工序（ADR-0106 C3d）
def _five_tool(job, kind: str, need_len: float = 0.0):
    """侧刃铣：刃长够直纹线长的平底刀里最粗的（没有刃长数据的不挑）；曲面精加工、沿曲线：不超过 Ø10 的球头刀里最粗的"""
    lib = _lib(job)
    if kind == "swarf5":
        c = [t for t in lib["tools"] if t.get("kind") in ("endmill", "flat_endmill") and t.get("diameter_mm")
             and float(t.get("flute_length_mm") or 0.0) >= need_len - 1e-9]
        if not c:
            raise CamObjError(f"刀具库里没有刃长不小于 {need_len:.1f} mm 的平底立铣刀（侧刃铣要刃长盖住整条直纹线）")
    elif kind == "impeller5":                     # 叶轮流道（ADR-0261）：球头刀直径不超过流道在轮毂处最窄处的 0.8 倍
        c = [t for t in lib["tools"] if t.get("kind") == "ball_endmill" and t.get("diameter_mm")
             and float(t["diameter_mm"]) <= min(10.0, 0.8 * need_len) + 1e-9]
        if not c:
            raise CamObjError(f"刀具库里没有不超过 Ø{min(10.0, 0.8 * need_len):.1f} 的球头刀（流道在轮毂处最窄 {need_len:.1f} mm）")
    else:
        c = [t for t in lib["tools"] if t.get("kind") == "ball_endmill" and t.get("diameter_mm") and float(t["diameter_mm"]) <= 10 + 1e-9]
        if not c:
            raise CamObjError("刀具库里没有不超过 Ø10 的球头刀")
    return max(c, key=lambda t: (float(t["diameter_mm"]), t["id"]))


def _has_rotary(job) -> bool:
    from analysis.cam import machines

    return bool(machines.get(job.Machine).get("rotary"))


@_undo_step("添加五轴工序")
def add_five_op(setup, kind: str, subs: list[str]):
    """铣削作业的装夹加一道五轴联动工序：subs 是点的面（侧刃铣、曲面精加工）或边（沿曲线）"""
    from analysis.cam import tools as TL
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_5axis as C5

    job = job_of(setup) or next(p for p in setup.InList if is_job(p))
    if kind not in FIVE_KINDS:
        raise CamObjError(f"没有这种五轴工序：{kind}")
    if job.Kind == "turn":
        raise CamObjError("五轴联动工序要在铣削作业里加（机床选五轴加工中心）")
    if not _has_rotary(job):
        raise CamObjError(f"机床 {job.Machine} 没有回转轴，做不了五轴联动：作业的机床选五轴加工中心")
    want = "Edge" if kind == "curve5" else "Face"
    if not subs or any(not s_.startswith(want) for s_ in subs):
        raise CamObjError("五轴沿曲线要点边" if kind == "curve5" else "要点零件上的面")
    shape = job.Model.Shape
    need = 0.0
    if kind == "swarf5":
        for s_ in subs:
            b, t, _n = C5.ruled_rails(shape.getElement(s_), 8)
            need = max(need, float(max(np.linalg.norm(t - b, axis=1))))
    if kind == "impeller5":
        from analysis.cam import impeller as IMP

        try:
            need = _impeller_width(shape, subs)
        except IMP.ImpellerError as e:
            raise CamObjError(str(e)) from e
    t = _five_tool(job, kind, need)
    cc = TL.cutting_for(t, S.iso_group(job.Kienzle)) or {}
    mid = lambda r: (r.get("min", 0.0) + r.get("max", 0.0)) / 2 if r and r.get("min") is not None and r.get("max") is not None else 0.0
    vc, fz = mid(cc.get("vc_m_min")), mid(cc.get("fz_mm"))
    taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
    same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == t["id"]]
    op = new_op(setup, kind, tool_id=t["id"], tool_n=same[0] if same else (max(taken) + 1 if taken else 1), vc=vc, feed=fz,
                stepover=0.1 if kind == "surface5" else 0.0,
                reason=("刀具样本没有这个材料组的参数，vc、fz 待填" if not (vc and fz) else "按面选刀；参数取样本范围的中间值"))
    op.Geometry = [(job.Model, s_) for s_ in subs]
    op.Lead = 10.0 if kind == "surface5" else 0.0
    op.Below = 0.0                                   # 侧刃铣：倾斜的平底刀底面边缘正好到直纹面底边，再往下伸会切进底面
    op.Depth5 = 0.2 if kind == "curve5" else 0.0
    op.PoleMin = 3.0
    op.AvoidCollision = kind == "surface5"
    if kind == "impeller5":                          # 叶片精加工刀轴往外倒 3°（刀杆离开叶片面），其余按 ImpMode 的缺省
        op.Tilt = 3.0
        op.ImpMode = "hub"
        op.StepOver = 0.1
    if vc and fz:
        regenerate(op)
    op.Check = "待确认"
    return op


PART_TESS = 0.2         # 五轴避碰用的零件三角化弦高（mm）；刃部切进零件超过它才算过切


def _tool_parts(t: dict, ball_r: float) -> tuple[list, str]:
    """刀具除刀刃外的部分（离球心 / 刀尖的高度起止、半径）：刀杆（刃长 → 伸出长）、刀柄外形；缺数据的部分不查，返回说明"""
    parts, miss = [], []
    flute = t.get("flute_length_mm")
    stick = t.get("stickout_mm")
    shank_r = float(t.get("shank_diameter_mm") or t["diameter_mm"]) / 2
    R = float(t["diameter_mm"]) / 2
    f_top = float(flute or 2 * float(t["diameter_mm"])) - ball_r
    if f_top > 0.5 * R:                            # 刃部（球心以上半个 R 到刃长）：贴着零件可以，切进去超过零件网格的弦高 0.2 mm 算过切
        parts.append((0.5 * R, f_top, R, -PART_TESS))  # （书 22 章③，原来不查；球心附近是切削接触区，不查）
    if stick:
        parts.append((float(flute or 2 * float(t["diameter_mm"])) - ball_r, float(stick) - ball_r, shank_r))
    else:
        miss.append("stickout")
    prof = (t.get("holder") or {}).get("profile_mm") or []
    for (r0, z0), (r1, z1) in itertools.pairwise(prof):
        if z1 <= z0:
            continue
        if abs(r0 - r1) < 1e-9:
            parts.append((float(z0) - ball_r, float(z1) - ball_r, float(r0)))
        else:                                      # 锥段（原来丢了，书 22 章③）：切成 ≤ 2 mm 的小段，每段按大端半径（偏保守）
            k_ = max(1, math.ceil((z1 - z0) / 2.0))
            for i in range(k_):
                za, zb = z0 + (z1 - z0) * i / k_, z0 + (z1 - z0) * (i + 1) / k_
                ra, rb = r0 + (r1 - r0) * i / k_, r0 + (r1 - r0) * (i + 1) / k_
                parts.append((float(za) - ball_r, float(zb) - ball_r, float(max(ra, rb))))
    if not prof:
        miss.append("holder")
    note = {("stickout", "holder"): "；刀具没写伸出长和刀柄外形，刀杆、刀柄的碰撞没查", ("stickout",): "；刀具没写伸出长，刀杆的碰撞没查",
            ("holder",): "；刀具没写刀柄外形，刀柄的碰撞没查"}.get(tuple(miss), "")
    return parts, note


TARGET_TESS = 0.01      # 与零件比对用的三角化弦高（mm），小于 analysis.cam.TARGET_TOL（M49 P1 包 K1）


def _part_triangles(shape, z_top: float):
    """零件三角化成程序坐标（Z0 在零件顶面）的三角形数组，给程序模式逐格比对过切、残留（书 10 章②、14 章③）"""
    v, fc = shape.tessellate(TARGET_TESS)
    if not fc:
        return []
    V = np.array([[p.x, p.y, p.z - z_top] for p in v])
    return V[np.array(fc)]


def _part_distance(shape, z_top: float):
    """零件（FreeCAD 网格，工件坐标）的距离函数：点 → 到零件表面的距离"""
    from analysis.cam import dexel as DX

    v, fc = shape.tessellate(PART_TESS)
    V = np.array([[p.x, p.y, p.z - z_top] for p in v])
    tris = V[np.array(fc)]

    from analysis.cam import fiveaxis as FA

    def dist(P_):                                  # 带符号：零件里面为负（书 22 章③：刀杆整段钻进零件原来看不出）
        P_ = np.atleast_2d(P_)
        d_ = DX.point_triangle_distance(P_, tris)
        return np.where(FA.winding_inside(P_, tris), -d_, d_)
    return dist


def axis_ref_kwargs(mode: str, ref) -> dict:
    """刀轴策略 AxisRef（JSON 已解析）→ strategy_axes 的参数（ADR-0244）"""
    if mode in ("toward_point", "away_point"):
        return {"point": ref}
    if mode in ("toward_line", "away_line"):
        return {"line": ref}
    if mode == "fixed":
        return {"direction": ref}
    if mode == "interp":
        return {"keys": ref}
    return {}


def _strategy_axes(op, centers):
    """工序的刀轴策略（AxisMode / AxisRef）→ 各刀位刀轴；没设策略返回 None（按前倾、侧倾）"""
    from analysis.cam import fiveaxis as FA

    mode = (getattr(op, "AxisMode", "") or "").strip()
    if not mode:
        return None
    try:
        ref = json.loads(getattr(op, "AxisRef", "") or "null")
    except ValueError as e:
        raise CamObjError(f"{op.Label}：刀轴参考不是合法的 JSON：{e}") from e
    if mode not in FA.STRATEGIES:
        raise CamObjError(f"{op.Label}：不认识的刀轴策略：{mode}")
    try:
        return FA.strategy_axes(centers, mode, **axis_ref_kwargs(mode, ref))
    except (FA.FiveAxisError, TypeError, ValueError, IndexError) as e:
        raise CamObjError(f"{op.Label}：刀轴参考格式不对（{mode}）：{e}") from e


def _limit_axes(op, axes, normals, acc: dict):
    """工序的倾角范围限定（TiltMin / TiltMax / NormalMax，ADR-0244）；统计累加进 acc"""
    from analysis.cam import fiveaxis as FA

    lo, hi, nm = (float(getattr(op, k, 0.0) or 0.0) for k in ("TiltMin", "TiltMax", "NormalMax"))
    if not (lo or hi or nm):
        return np.asarray(axes, float)
    try:
        out, st = FA.limit_axes(axes, normals, lo, hi, nm)
    except FA.FiveAxisError as e:
        raise CamObjError(f"{op.Label}：{e}") from e
    for k, v in st.items():
        acc[k] = acc.get(k, 0) + v
    return out


IMP_TOL = 0.005         # 叶轮流道：刀头离零件比余量少这么多以内不算过切（数值误差）


def _pieces(c, ax, ok, flag=False) -> list:
    """一行刀位按 ok 断开成几段 [(球心, 刀轴, 前后要退刀)]：断开过的段前后都退刀（不能直接连过去，中间可能是叶片）"""
    out, cur = [], []
    split = flag or not bool(np.all(ok))
    for k in range(len(c)):
        if ok[k]:
            cur.append(k)
        else:
            if len(cur) >= 2:
                out.append((c[cur], ax[cur], split))
            cur = []
    if len(cur) >= 2:
        out.append((c[cur], ax[cur], split))
    return out


def _impeller_geom(shape, subs, shift, n_st: int | None = None, step: float = 1.0):
    """叶轮流道的几何：轮毂面、两侧叶片网格（工件坐标，左侧转角小、绕轴正向到右侧），叶轮轴（工件坐标）"""
    from analysis.cam import impeller as IMP
    from freecad_addon.fc import cam_impeller as CI

    if len(subs) != 3 or any(not s_.startswith("Face") for s_ in subs):
        raise IMP.ImpellerError("先点轮毂面，再点流道两侧的两个叶片面（一共 3 个面）")
    hub, wa, wb = (shape.getElement(s_) for s_ in subs)
    fr0 = CI.hub_frame(hub)
    fr = IMP.Frame(fr0.o + shift, fr0.k, fr0.e1, fr0.e2)
    PA, NA = CI.wall_grid(wa, hub)
    PB, NB = CI.wall_grid(wb, hub)
    PA, PB = PA + shift, PB + shift
    mid = lambda W: W[len(W) // 2, 0]
    ta, tb = IMP.to_cyl(mid(PA)[None], fr)[1][0], IMP.to_cyl(mid(PB)[None], fr)[1][0]
    if ((tb - ta + np.pi) % (2 * np.pi) - np.pi) < 0:
        PA, NA, PB, NB = PB, NB, PA, NA
    if n_st is None:
        *_r, m = IMP.match_walls(PA, NA, PB, NB, fr, 2)
        n_st = int(min(400, max(9, np.ceil((m[-1] - m[0]) / step) + 1)))
    PL, NL, PR, NR, _m = IMP.match_walls(PA, NA, PB, NB, fr, n_st)
    # 法向朝流道：左侧叶片的法向应指向右侧叶片
    if float(np.mean(((PR[:, :1] - PL) * NL).sum(-1))) < 0:
        NL = -NL
    if float(np.mean(((PL[:, :1] - PR) * NR).sum(-1))) < 0:
        NR = -NR
    return hub, fr, PL, NL, PR, NR


def _impeller_width(shape, subs) -> float:
    """流道在轮毂处最窄的地方（两侧叶根点的距离，选刀用）"""
    _hub, _fr, PL, _nl, PR, _nr = _impeller_geom(shape, subs, np.zeros(3), n_st=21)
    return float(np.min(np.linalg.norm(PL[:, 0] - PR[:, 0], axis=1)))


def _impeller5(op, t, shape, subs, shift, z_top):
    """叶轮流道（ADR-0261）：→ ([一组一组的刀位段：[(刀尖, 刀轴, 前后要退刀), …], …], 说明, 成批碰撞判据 clear(球心, 刀轴))。
    每组内之字形直接连，组间退刀"""
    from analysis.cam import impeller as IMP
    from freecad_addon.fc import cam_impeller as CI

    d = float(t["diameter_mm"])
    R = d / 2
    if t.get("kind") != "ball_endmill":
        raise CamObjError(f"{op.Label}：叶轮流道现在只用球头刀（锥度球头刀、圆鼻刀还没做）")
    mode = (op.ImpMode or "hub").strip()
    if mode not in ("rough", "hub", "blade"):
        raise CamObjError(f"{op.Label}：叶轮流道的加工方式只有 rough（流道开粗）、hub（轮毂精加工）、blade（叶片精加工），不是 {mode}")
    allow = max(0.0, float(op.Allowance5 or 0.0))
    step = max(0.2, d / 6)
    try:
        hub, fr, PL, NL, PR, NR = _impeller_geom(shape, subs, shift, step=step)
    except IMP.ImpellerError as e:
        raise CamObjError(f"{op.Label}：{e}") from e
    v_, f_ = shape.tessellate(PART_TESS)
    V_ = np.array([[p.x, p.y, p.z - z_top] for p in v_])
    dist = IMP.MeshDist(V_[np.array(f_)])           # KD 树加速的距离（叶轮三角形多、刀位多）
    parts, pnote = _tool_parts(t, R)
    hs, req = [], []                              # 刃部侧面、刀杆、刀柄沿刀轴的取样高度（离球心）与要求的最小距离（同 shank_clear 的间隙）
    for pt in parts:
        z0, z1, r = pt[:3]
        clr = pt[3] if len(pt) > 3 else 0.5
        n_ = max(2, int(np.ceil((z1 - z0) / max(r / 2, 0.5))) + 1)
        hs += list(np.linspace(z0, z1, n_))
        req += [r + clr + 0.02] * n_
    hs, req = np.array(hs), np.array(req)
    note = pnote
    sL, sR = IMP.span_dirs(PL), IMP.span_dirs(PR)
    n_st = len(PL)

    def hub_pose(i, ts):                         # 轮毂上的接触：球心 = 投影点 + (R + 余量)·法向，刀轴在两侧展向间插值
        P0 = IMP.lerp_cyl(np.repeat(PL[i:i + 1, 0], len(ts), 0), np.repeat(PR[i:i + 1, 0], len(ts), 0), ts, fr)
        Q, Nn, ok = CI.hub_project(hub, P0 - shift)
        Q = Q + shift
        up = (sL[i] + sR[i])
        Nn = np.where(((Nn * up).sum(1) < 0)[:, None], -Nn, Nn)
        ax = IMP.axis_between(np.repeat(sL[i:i + 1], len(ts), 0), np.repeat(sR[i:i + 1], len(ts), 0), ts)
        c = Q + (R + allow) * Nn
        return c, ax, ok

    def clear(c, ax):                            # 球头离零件不少于余量；刃部侧面、刀杆、刀柄按 shank_clear 的间隙（放刀区间就按这个收窄）
        c = np.atleast_2d(c)
        ok = dist(c) - R >= allow - IMP_TOL
        if ax is not None and len(hs):
            ax = np.atleast_2d(ax)
            pts = (c[:, None, :] + hs[None, :, None] * ax[:, None, :]).reshape(-1, 3)
            ok &= (dist(pts).reshape(len(c), len(hs)) >= req[None, :]).all(1)
        return ok

    def hub_rows(n_rows_min=2, sover=None):
        rng = []
        for i in range(n_st):
            def ok(ts, i=i):
                c, ax, inside = hub_pose(i, np.asarray(ts, float))
                return inside & clear(c, ax)
            rng.append(IMP.feasible_range(ok))
        good = [i for i in range(n_st) if rng[i] is not None]
        if not good:
            raise CamObjError(f"{op.Label}：球头刀 Ø{d:g} 在这个流道的轮毂上处处会碰叶片，换小一点的刀")
        width = 0.0
        for i in good:
            a, b = rng[i]
            ca, _x, _o = hub_pose(i, np.array([a, b]))
            width = max(width, float(np.linalg.norm(ca[1] - ca[0])))
        so = sover if sover is not None else max(0.05, (op.StepOver or 0.1) * d)
        n_rows = max(n_rows_min, int(np.ceil(width / so)) + 1)
        rows = []
        for k in range(n_rows):
            cs, axs, ok_ = [], [], []
            for i in range(n_st):
                if rng[i] is None:
                    cs.append(np.full(3, np.nan))
                    axs.append(np.full(3, np.nan))
                    ok_.append(False)
                    continue
                a, b = rng[i]
                c, ax, _o = hub_pose(i, np.array([a + (b - a) * k / max(n_rows - 1, 1)]))
                cs.append(c[0])
                axs.append(ax[0])
                ok_.append(True)
            rows += _pieces(np.array(cs), np.array(axs), np.array(ok_))
        return rows, width / max(n_rows - 1, 1), len(good)

    groups = []
    hit = 0
    if mode == "hub":
        rows, s_act, ng = hub_rows()
        groups.append(rows)
        note += (f"；轮毂精加工：流道里 {len(rows)} 行，行距 {s_act:.3f} mm，理论残留高度 {IMP.scallop(R, s_act):.4f} mm"
                 f"（按平面算）；刀轴在两侧叶片的展向之间插值")
        if ng < n_st:
            note += f"；{n_st - ng} 个流向站位刀放不进去（流道太窄），没走刀"
    elif mode == "blade":
        lean_deg = float(op.Tilt or 0.0)
        so = max(0.05, (op.StepOver or 0.1) * d)
        for W, Nw, s_dir in ((PL, NL, sL), (PR, NR, sR)):
            Ls = IMP.span_lengths(W)
            levels = list(np.arange(float(Ls.max()), 0.0, -so))
            rows = []

            def pose(dv, W=W, Nw=Nw, s_dir=s_dir):
                P, n_ = IMP.span_point(W, Nw, dv)
                c = P + (R + allow) * n_
                ax = IMP.lean(s_dir, n_, lean_deg)
                return c, ax

            low = np.full(n_st, np.nan)               # 每个站位刀能下到离叶根多近（球头不碰轮毂）
            for i in range(n_st):
                def ok(ds, i=i, W=W, Nw=Nw, s_dir=s_dir):
                    out = []
                    for dv in np.atleast_1d(ds):
                        P, n_ = IMP.span_point(W[i:i + 1], Nw[i:i + 1], dv)
                        c = P + (R + allow) * n_
                        out.append(bool(np.isfinite(c).all() and clear(c, None)[0]))
                    return np.array(out)
                r_ = IMP.feasible_range(ok, 0.0, float(Ls[i]))
                if r_ is not None:
                    low[i] = r_[0]
            for dv in levels:
                dd = np.where(np.isfinite(low) & (dv >= low), np.minimum(dv, Ls), np.nan)
                rows.append(pose(dd))
            if np.isfinite(low).any():
                rows.append(pose(low))                 # 叶根那一行：每个站位贴着轮毂能下到的最低处
            seg_rows = []
            for c, ax in rows:
                ok_ = np.isfinite(c).all(1)
                fin = ok_.copy()
                ok_[ok_] &= clear(c[ok_], ax[ok_])
                hit += int((fin & ~ok_).sum())
                seg_rows += _pieces(c, ax, ok_)
            if seg_rows:
                groups.append(seg_rows)
        if not groups:
            raise CamObjError(f"{op.Label}：球头刀 Ø{d:g} 在两侧叶片上处处会碰，换小一点的刀")
        note += (f"；叶片精加工：两侧叶片面各从叶尖往下，行距 {so:.3f} mm，理论残留高度 {IMP.scallop(R, so):.4f} mm（按平面算）；"
                 f"刀轴沿叶片展向、往外倒 {lean_deg:g}°；最下面一行贴着轮毂（叶根圆角留给清根）")
    else:                                            # 流道开粗：从叶尖往下一层层，每层在两侧叶片之间来回走
        ap = float(op.StepDown5 or 0.0) or R
        so = max(0.05, (op.StepOver or 0.4) * d)
        LL, LR = IMP.span_lengths(PL), IMP.span_lengths(PR)
        Lmin = np.minimum(LL, LR)
        dv = float(Lmin.max()) - ap
        while dv > 0:
            rng, pts = [], []
            for i in range(n_st):
                if dv > Lmin[i]:
                    rng.append(None)
                    continue
                A, _na = IMP.span_point(PL[i:i + 1], NL[i:i + 1], dv)
                B, _nb = IMP.span_point(PR[i:i + 1], NR[i:i + 1], dv)

                def lay(ts, A=A, B=B, i=i):
                    ts = np.asarray(ts, float)
                    Q = IMP.lerp_cyl(np.repeat(A, len(ts), 0), np.repeat(B, len(ts), 0), ts, fr)
                    ax = IMP.axis_between(np.repeat(sL[i:i + 1], len(ts), 0), np.repeat(sR[i:i + 1], len(ts), 0), ts)
                    return Q + R * ax, ax
                rng.append(IMP.feasible_range(lambda ts, lay=lay: clear(*lay(ts))))
                pts.append((i, lay))
            lays = dict(pts)
            good = [i for i in range(n_st) if rng[i] is not None]
            if good:
                width = max(float(np.linalg.norm(np.diff(lays[i](np.array(rng[i]))[0], axis=0))) for i in good)
                n_rows = max(1, int(np.ceil(width / so)) + 1)
                rows = []
                for k in range(n_rows):
                    cs, axs, ok_ = [], [], []
                    for i in range(n_st):
                        if rng[i] is None:
                            cs.append(np.full(3, np.nan))
                            axs.append(np.full(3, np.nan))
                            ok_.append(False)
                            continue
                        a, b = rng[i]
                        tt = 0.5 * (a + b) if n_rows == 1 else a + (b - a) * k / (n_rows - 1)
                        c, ax = lays[i](np.array([tt]))
                        cs.append(c[0])
                        axs.append(ax[0])
                        ok_.append(True)
                    rows += _pieces(np.array(cs), np.array(axs), np.array(ok_))
                if rows:
                    groups.append(rows)
            dv -= ap
        hub_r, _s, _ng = hub_rows(sover=so)
        groups.append(hub_r)
        note += (f"；流道开粗：从叶尖往下每层 {ap:g} mm、{len(groups) - 1} 层，行距 {so:.2f} mm，最后一层贴着轮毂；"
                 f"轮毂、叶片留余量 {allow:g} mm；叶尖以上的料要先车掉（按车好的叶尖包络开粗）")
    # 刀杆、刀柄（刃长以上）碰零件的刀位去掉，行在那里断开
    out = []
    for g in groups:
        ng_ = []
        for c, ax, fl in g:
            okk = clear(c, ax)                   # 放刀区间是按同一个判据二分出来的，这里兜底（区间内插值的点）
            hit += int((~okk).sum())
            ng_ += _pieces(c, ax, okk, fl)
        if ng_:                                      # 之字形：奇数段反过来走
            out.append([(c, ax, fl) if i % 2 == 0 else (c[::-1], ax[::-1], fl) for i, (c, ax, fl) in enumerate(ng_)])
    if not out:
        raise CamObjError(f"{op.Label}：刀头、刀杆或刀柄处处碰零件，换小一点、伸出长更短、刀柄更细的刀")
    if hit:
        note += f"；每个流道有 {hit} 个刀位刀头、刀杆或刀柄会碰零件，那里没走刀（叶片精加工可加大外倒角）"
    # 刀位：球心 → 刀尖
    groups = [[(c - R * ax, ax, fl) for c, ax, fl in g] for g in out]
    n_bl = int(op.BladeCount or 0)
    if n_bl <= 0:
        sig = None
        try:
            from freecad_addon.fc import cam_impeller as CI2

            fr_m = IMP.Frame(fr.o - shift, fr.k, fr.e1, fr.e2)
            wa = shape.getElement(subs[1])
            c0 = np.array([wa.CenterOfMass.x, wa.CenterOfMass.y, wa.CenterOfMass.z])
            r0, t0, z0 = (float(x[0]) for x in IMP.to_cyl(c0[None], fr_m))
            sig = IMP.blade_count((r0, t0, z0, float(wa.Area)), CI2.face_signatures(shape, fr_m))
        except Exception:                            # noqa: BLE001 —— 认不出就按 1 个流道
            sig = None
        n_bl = sig or 0
        if n_bl:
            note += f"；叶片数按回转对称自动找到 {n_bl} 片"
    if op.ImpAll and n_bl >= 2:
        allg = []
        for k in range(n_bl):
            ang = 2 * np.pi * k / n_bl
            for g in groups:
                allg.append([(IMP.rotate(tp, fr, ang), IMP.rotate(ax, fr, ang, vector=True), fl) for tp, ax, fl in g])
        groups = allg
        note += f"；{n_bl} 个流道都加工（绕叶轮轴每次转 {360 / n_bl:.4g}°）"
    elif op.ImpAll:
        note += "；没找到叶片数（零件不回转对称或叶片数没填），只加工点的这一个流道"
    return groups, note, clear


def _barrel_surface5(op, bar, shape, subs, shift, d, lead_dir, z_top, lim_st):
    """五轴曲面精加工用圆弧段刀具（ADR-0259 第 4 条）：刀轴自动让大圆弧中点接触（或按刀轴策略），刀尖按接触圆弧算；
    锥形桶、切线形去掉刀尖球碰旁边的面的刀位。返回 (segs, 原因栏补充)"""
    from analysis.cam import barrel as BR
    from analysis.cam import fiveaxis as FA
    from freecad_addon.fc import cam_5axis as C5

    face = shape.getElement(subs[0])
    step = max(0.05, (op.StepOver or 0.1) * d)
    if bar.form == "lens":                       # 透镜形精加工平缓的面：俯视平行线；锥形桶、切线形精加工陡壁：等高线（ADR-0259）
        rows = C5.raster_rows(face, step, max(0.2, d / 6))
        if lead_dir is not None:
            rows = FA.zigzag(rows)
    else:
        rows = C5.contour_rows(face, step, max(0.2, d / 6))
    dist = _part_distance(shape, z_top) if bar.form != "lens" else None
    z_floor = float(face.BoundBox.ZMin) + float(shift[2])
    segs, cut, re_min, low, root = [], False, math.inf, 0, False
    for pts, nrm in rows:
        P = np.asarray(pts, float) + shift
        N = np.array([FA._unit(n) for n in nrm])
        dirs = FA._feed_dirs(P)
        ax = _strategy_axes(op, P + bar.rt * N)
        keep = np.ones(len(P), bool)
        if ax is None and bar.form == "lens":
            ax = np.array([BR.axis(bar, n, f_, lead_dir) for n, f_ in zip(N, dirs)])
        elif ax is None:                         # 锥形桶、切线形：刀尖不低于壁底，近壁底接触点沿大圆弧下移（ADR-0259 实现补记）
            ax = np.zeros_like(P)
            for k, (p, n, f_) in enumerate(zip(P, N, dirs)):
                ph = BR.floor_phi(bar, p, n, f_, z_floor)
                keep[k] = ph is not None
                if ph is not None and ph < bar.auto_phi() - 1e-9:
                    low += 1
                ax[k] = BR.axis(bar, n, f_, phi=bar.auto_phi() if ph is None else ph)
        ax = _limit_axes(op, ax, N, lim_st)
        tips = []
        for p, n, w, f_ in zip(P, N, ax, dirs):
            tp = BR.contact_tip(bar, p, n, w)
            if tp is None:
                ang = math.degrees(math.acos(float(np.clip(np.dot(n, w), -1.0, 1.0))))
                raise CamObjError(f"{op.Label}：刀轴与曲面法向夹角 {ang:.1f}° 落在桶形刀刀刃以外"
                                  f"（刃长以内刀刃 0 ~ {math.degrees(bar.cut_hi(bar.arcs[-1])):.1f}°），改刀轴策略或倾角范围")
            tips.append(tp)
            t_ = f_ - float(np.dot(f_, n)) * n
            if np.linalg.norm(t_) > 1e-12:
                re_min = min(re_min, BR.side_radius(bar, n, w, np.cross(n, t_)))
        tips = np.array(tips)
        ok = keep.copy() if dist is None else keep & (np.asarray(dist(tips + bar.rt * ax)) >= bar.rt - 0.005)
        root = root or not keep.all()
        cur: list = []
        for k in range(len(tips) + 1):
            if k < len(tips) and ok[k]:
                cur.append(k)
                continue
            if len(cur) >= 2:
                segs.append((tips[cur], ax[cur]))
            cur = []
        cut = cut or not (ok | ~keep).all()
    if not segs:
        raise CamObjError(f"{op.Label}：桶形刀刀尖球在这个面上处处会切进旁边的面")
    note = (f"；桶形刀 R{bar.Rs:g} 大圆弧接触，行距 {step:.2f} mm 理论残留高度 {BR.scallop(re_min, step):.4f} mm"
            f"（同直径球头刀 {BR.scallop(d / 2, step):.4f} mm；按平面算，曲面弯曲时有出入）")
    if low:
        note += f"；靠近壁底 {low} 个刀位接触点沿大圆弧下移（刀尖不低于壁底）"
    if root:
        note += "；壁根接触点移到大圆弧下端刀尖仍低于壁底，那一段没走刀（留给清根）"
    if cut:
        note += "；刀尖球会切进旁边的面的地方没走刀"
    return segs, note


DRILL5_BREAK = 1.0      # 通孔钻透：钻尖锥全出孔底以后再多走的量 mm（ADR-0380）


@_undo_step("五轴逐孔钻")
def drill5_holes(job) -> dict:
    """五轴逐孔钻（ADR-0380，接 ADR-0379）：零件上所有孔（任意方向，cam_doc.all_holes）按直径各建一道五轴逐孔钻工序，
    放在装夹 1；有倾斜面装夹时放最后的“五轴收尾”组（finish_setup，ADR-0392）。每个孔的进刀方向取机床够得着的开口里最朝上的；孔深从孔口中心量（孔口在斜面上时扣掉孔口边高低差的一半）：
    通孔钻透（+ 钻尖锥高 + DRILL5_BREAK），盲孔钻到孔底。
    钻头按直径在刀具库里找（差 ≤ 0.01 mm）；找不到、够不着、两端不开口的孔写进说明。状态“待确认”。
    → {"ops": [工序], "notes": [说明]}"""
    from analysis.cam import tilt
    from analysis.cam import tools as TL
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_doc

    if job.Kind != "mill":
        raise CamObjError("五轴逐孔钻只用于铣削作业")
    if not _has_rotary(job):
        raise CamObjError(f"机床 {job.Machine} 没有回转轴，做不了五轴逐孔钻：作业的机床选五轴加工中心或四轴立加")
    mm = _machine_model(job)
    z_top = float(_js(job, "PartData", {}).get("z_top", 0.0))
    lib = _lib(job)
    notes, by_d = [], {}
    for h in cam_doc.all_holes(job.Model.Shape):
        if not h["open"]:
            notes.append(f"未知：孔 Ø{h['d']:g}（轴线 {_vec_text(h['axis'])}）两端都不开口，没编程")
            continue
        ok = [o for o in h["open"] if tilt.reach(mm, tilt._key(o)) is not None]
        if not ok:
            notes.append(f"未知：孔 Ø{h['d']:g}（轴线 {_vec_text(h['axis'])}）机床回转轴够不着，没编程")
            continue
        o = max(ok, key=lambda v: v[2])
        k = tilt.key_text(o)
        m = h["mouth"][k]
        tl = float(h["mouth_tilt_deg"].get(k, 0.0))
        dz = float(h["d"]) * math.tan(math.radians(tl))      # 孔口边沿孔轴的高低差：孔口中心在它中间，孔长从孔口边最外处量
        if tl > 0:
            notes.append(f"未知：孔 Ø{h['d']:g}（孔口 {_vec_text(m)}）孔口在斜面上（斜 {tl:g}°），钻头起钻会偏：先点钻或铣出孔口平台，要人定")
        by_d.setdefault(round(h["d"], 3), []).append({"p": [m[0], m[1], m[2] - z_top], "axis": [float(v) for v in o],
                                                      "through": bool(h["through"]), "length": float(h["length"]) - dz / 2})
    made = []
    for d, hs in sorted(by_d.items()):
        t = next((x for x in lib.get("tools", []) if x.get("kind") == "drill" and abs(float(x["diameter_mm"]) - d) <= 0.01), None)
        if t is None:
            notes.append(f"未知：刀具库里没有 Ø{d:g} 的钻头，这 {len(hs)} 个孔没编程")
            continue
        tip = float(t["diameter_mm"]) / 2 / math.tan(math.radians(float(t.get("tip_angle_deg") or 118.0) / 2))
        holes = [{"p": x["p"], "axis": x["axis"], "depth": round(x["length"] + (tip + DRILL5_BREAK if x["through"] else 0.0), 4)} for x in hs]
        cc = TL.cutting_for(t, S.iso_group(job.Kienzle)) or {}
        mid = lambda r: (r.get("min", 0.0) + r.get("max", 0.0)) / 2 if r and r.get("min") is not None and r.get("max") is not None else 0.0
        vc, fr = mid(cc.get("vc_m_min")), mid(cc.get("f_mm_rev"))
        s = finish_setup(job)
        taken = [o_.ToolNumber for s_ in setups(job) for o_ in ops(s_)]
        same = [o_.ToolNumber for s_ in setups(job) for o_ in ops(s_) if o_.ToolId == t["id"]]
        op = new_op(s, "drill5", tool_id=t["id"], tool_n=same[0] if same else max(taken, default=0) + 1, vc=vc, feed=fr,
                    reason=("刀具样本没有这个材料组的参数，vc、f 待填" if not (vc and fr) else "按孔径选钻头；参数取样本范围的中间值"))
        op.HoleData = json.dumps({"d": d, "holes": holes}, ensure_ascii=False)
        op.Label = T("五轴逐孔钻 Ø{}×{}").format(f"{d:g}", len(holes))
        if vc and fr:
            regenerate(op)
        op.Check = "待确认"
        made.append(op)
    job.Document.recompute()
    return {"ops": made, "notes": list(dict.fromkeys(notes))}


def regenerate_drill5(op) -> None:
    """五轴逐孔钻的刀路（ADR-0380）：孔表（HoleData，程序坐标）→ analysis.cam.drill5.moves；安全球按作业毛坯外接球 + 10；
    转速 = 1000·vc / (π·d)（不超机床最高转速），进给 = f（每转）× 转速"""
    from analysis.cam import drill5 as D5
    from analysis.cam import tools as TL

    job = job_of(op)
    t = TL.get(_lib(job), op.ToolId)
    if op.Vc <= 0 or op.Feed <= 0:
        raise CamObjError(f"{op.Label}：vc、每转进给要大于 0")
    d = float(t["diameter_mm"])
    rpm = min(1000.0 * op.Vc / (math.pi * d), _max_rpm(job))
    st = _js(job, "PartData", {}).get("stock") or {}
    if len(st.get("box") or []) != 4 or not st.get("height"):
        raise CamObjError(f"{op.Label}：作业没有毛坯尺寸，定不了安全球")
    c, R = D5.safe_sphere(st["box"], float(st.get("top", 0.0)), float(st["height"]))
    holes = _js(op, "HoleData", {}).get("holes") or []
    try:
        if len(holes) > 2:                            # 孔序（ADR-0383）：按连接用时最近邻 + 2-opt
            from analysis.cam import machines as _M

            mv_ = _M.get(job.Machine)
            v_lin = min((float(v) for k, v in (mv_.get("rapid") or {}).items() if k in ("x", "y", "z")), default=20000.0)
            v_rot = min((float(a["rapid"]) for a in (mv_.get("model") or {}).get("axes", []) if a["type"] == "rotary" and a.get("rapid")),
                        default=9000.0)
            holes = D5.order(holes, c, R, v_lin, v_rot)
        mv = D5.moves(holes, op.Feed * rpm, 2.0, c, R)
    except D5.Drill5Error as exc:
        raise CamObjError(f"{op.Label}：{exc}") from exc
    op.Moves = json.dumps(mv)
    op.Spindle = json.dumps({"rpm": round(rpm)})


def _reach_ok(mm, a) -> bool:
    from analysis.cam import tilt

    return tilt.reach(mm, a) is not None


def _deburr5_tool_fits(t, w) -> bool:
    """倒角刀倒得了 w 宽的对称倒角（五轴去毛刺，ADR-0386）：倒角带最宽 2w（两面几乎反向时），按 2w 核"""
    from analysis.cam import deburr5 as B5

    al = math.radians(float(t["tip_angle_deg"]) / 2)
    return float(t.get("tip_diameter_mm", 0.0)) / 2 / math.sin(al) + B5.EXTRA + 2 * w <= float(t["diameter_mm"]) / 2 / math.sin(al)


DEBURR5_SKIP = "；有边段够不着或刀身会切进零件，没倒，要换小刀、翻面或手工倒"


def regenerate_deburr5(op) -> None:
    """五轴去毛刺的刀路（ADR-0386）：点选的边（Geometry）→ cam_fc.deburr5_chains → analysis.cam.deburr5.moves；
    安全球按作业毛坯外接球 + 10；转速 = 1000·vc / (π·D)（不超机床最高转速），进给 = fz × 刃数 × 转速；刀轴够不着的那一段不倒，写进工序说明（ADR-0392）"""
    from analysis.cam import deburr5 as B5
    from analysis.cam import drill5 as D5
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    job = job_of(op)
    t = TL.get(_lib(job), op.ToolId)
    if t.get("kind") != "chamfer_mill":
        raise CamObjError(f"{op.Label}：五轴去毛刺要用倒角刀")
    if op.Vc <= 0 or op.Feed <= 0:
        raise CamObjError(f"{op.Label}：vc、每齿进给要大于 0")
    names = [n for _o, subs in op.Geometry for n in subs]
    if not names:
        raise CamObjError(f"{op.Label}：没有点选边")
    d = float(t["diameter_mm"])
    rpm = min(1000.0 * op.Vc / (math.pi * d), _max_rpm(job))
    f = op.Feed * float(t.get("flutes") or 2) * rpm
    st = _js(job, "PartData", {}).get("stock") or {}
    if len(st.get("box") or []) != 4 or not st.get("height"):
        raise CamObjError(f"{op.Label}：作业没有毛坯尺寸，定不了安全球")
    c, R = D5.safe_sphere(st["box"], float(st.get("top", 0.0)), float(st["height"]))
    z_top = float(_js(job, "PartData", {}).get("z_top", 0.0))
    w = float(getattr(op, "DeburrWidth", 0.0) or 0.0) or cam_fc.DEBURR_WIDTH
    mm = _machine_model(job)
    skipped: list = []                                # 够不着、刀身会切进零件的点：那一段不倒，写进工序说明（ADR-0392）
    try:
        chains = cam_fc.deburr5_chains(job.Model.Shape, names, z_top)
        floor = float(cam_fc.exact_bbox(job.Model.Shape).ZMin) - z_top   # 零件底面（程序坐标）：刀刃不往下伸过它（碰夹具）
        mv = B5.moves(chains, w, float(t["tip_angle_deg"]) / 2, float(t.get("tip_diameter_mm", 0.0)) / 2, d, f, f / 3, c, R,
                      floor_z=floor, reach=lambda ax: _reach_ok(mm, ax),
                      clear=cam_fc.deburr_body(job.Model.Shape, z_top, t, w).ok, skipped=skipped)
    except (cam_fc.CamFcError, B5.Deburr5Error, D5.Drill5Error) as exc:
        raise CamObjError(f"{op.Label}：{exc}") from exc
    op.Reason = op.Reason.split(DEBURR5_SKIP)[0] + (DEBURR5_SKIP if skipped else "")
    op.Moves = json.dumps(mv)
    op.Spindle = json.dumps({"rpm": round(rpm)})


@_undo_step("五轴去毛刺")
def deburr5_edges(job, width: float = 0.0) -> dict:
    """一键五轴去毛刺（ADR-0386）：三轴够不着的凸锐边（斜面、曲面、侧面、斜交的边，cam_fc.spatial_sharp_edges）全部倒钝，
    建一道“五轴去毛刺”工序，放在 finish_setup 给的装夹里。刀轴够不着的边段写进说明、不倒，其余照倒（ADR-0392）。
    倒角刀取刀具库里倒得了的最小一把；状态“待确认”。→ {"ops": [工序], "notes": [说明]}"""
    from analysis.cam import deburr5 as B5
    from analysis.cam import tools as TL
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_fc

    if job.Kind != "mill":
        raise CamObjError("五轴去毛刺只用于铣削作业")
    if not _has_rotary(job):
        raise CamObjError(f"机床 {job.Machine} 没有回转轴，做不了五轴去毛刺：作业的机床选五轴加工中心")
    w = float(width) or cam_fc.DEBURR_WIDTH
    ok_t = [t for t in _lib(job).get("tools", []) if t.get("kind") == "chamfer_mill" and _deburr5_tool_fits(t, w)]
    if not ok_t:
        raise CamObjError(f"刀具库里没有能倒 {w:g} 宽的倒角刀")
    t = min(ok_t, key=lambda x: float(x["diameter_mm"]))
    shape = job.Model.Shape
    mm = _machine_model(job)
    half, r0, d = float(t["tip_angle_deg"]) / 2, float(t.get("tip_diameter_mm", 0.0)) / 2, float(t["diameter_mm"])
    edges, notes = [], []
    z_top = float(_js(job, "PartData", {}).get("z_top", 0.0))
    body = cam_fc.deburr_body(shape, z_top, t, w)
    for nm in cam_fc.spatial_sharp_edges(shape):       # 逐点看（ADR-0392）：够不着、刀身会切进零件的边段不倒
        skipped: list = []
        try:
            got = [x for ch in cam_fc.deburr5_chains(shape, [nm], z_top)
                   for x in B5.chain_poses(ch, w, half, r0, d, reach=lambda ax: _reach_ok(mm, ax), clear=body.ok, skipped=skipped)]
        except (B5.Deburr5Error, cam_fc.CamFcError) as exc:
            notes.append(f"未知：{nm}：{exc}，没编程")
            continue
        why = "刀身会切进旁边的零件" if any(x[1] == "hit" for x in skipped) else "刀轴朝下或机床回转轴够不着"
        if sum(x is not None for x in got) < 2:
            notes.append(f"未知：{nm} {why}，没编程，要换小刀、翻面或手工倒")
            continue
        if skipped:
            notes.append(f"未知：{nm} 有 {100 * len(skipped) / len(got):.0f}% 的长度没倒：{why}，要换小刀、翻面或手工倒")
        edges.append(nm)
    if not edges:
        raise CamObjError("零件上没有五轴够得着、三轴够不着的锐边" + (f"（{len(notes)} 条够不着）" if notes else ""))
    cc = TL.cutting_for(t, S.iso_group(job.Kienzle)) or {}
    mid = lambda r: (r.get("min", 0.0) + r.get("max", 0.0)) / 2 if r and r.get("min") is not None and r.get("max") is not None else 0.0
    vc, fz = mid(cc.get("vc_m_min")), mid(cc.get("fz_mm"))
    if not fz and mid(cc.get("f_mm_rev")):           # 倒角刀样本多给每转进给：按刃数折成每齿
        fz = mid(cc.get("f_mm_rev")) / float(t.get("flutes") or 2)
    s = finish_setup(job)
    taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
    same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == t["id"]]
    op = new_op(s, "deburr5", tool_id=t["id"], tool_n=same[0] if same else max(taken, default=0) + 1, vc=vc, feed=fz,
                reason=("刀具样本没有这个材料组的参数，vc、fz 待填" if not (vc and fz) else "锐边倒钝；参数取样本范围的中间值"))
    op.Geometry = [(job.Model, edges)]
    op.DeburrWidth = w
    op.Label = T("五轴去毛刺 C{}（{} 条边）").format(f"{w:g}", len(edges))
    if vc and fz:
        regenerate(op)
    op.Check = "待确认"
    job.Document.recompute()
    return {"ops": [op], "notes": list(dict.fromkeys(notes))}


def regenerate_five(op) -> None:
    if op.OpKind == "drill5":
        regenerate_drill5(op)
        return
    if op.OpKind == "deburr5":
        regenerate_deburr5(op)
        return
    from analysis.cam import fiveaxis as FA
    from analysis.cam import machines
    from analysis.cam import paths as P
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_5axis as C5

    job = job_of(op)
    t = TL.get(_lib(job), op.ToolId)
    d = float(t["diameter_mm"])
    R = d / 2
    z_teeth = int(t.get("flutes") or t.get("teeth") or 0)
    if op.Vc <= 0 or op.Feed <= 0 or z_teeth <= 0:
        raise CamObjError(f"{op.Label}：vc、fz 要大于 0，刀具要写刃数")
    mach = machines.get(job.Machine)
    d_rpm, rpm_note = d, ""
    barrel = t.get("kind") == "barrel_endmill"
    if barrel and op.OpKind != "surface5":
        raise CamObjError(f"{op.Label}：这道工序不用桶形刀（圆弧段刀具只用于五轴曲面精加工）")
    if barrel:                                   # 转速按大圆弧接触处的直径定（ADR-0259）
        from analysis.cam import barrel as BR

        try:
            bar = BR.from_tool(t)
        except BR.BarrelError as e:
            raise CamObjError(f"{op.Label}：刀具 {t['id']}：{e}") from e
        sa = bar.segment
        d_rpm = 2 * (sa.a + sa.rho * math.sin(bar.auto_phi()))
        rpm_note = f"；转速按大圆弧接触处直径 Ø{d_rpm:.2f} 定"
    if op.OpKind in ("surface5", "curve5") and str(t.get("kind") or "").startswith("ball"):
        # 球头前倾 / 侧倾时参与切削的最大直径小于名义直径（书 22 章⑤，命题 5.5.2）：转速按有效直径定
        given = op.OpKind == "curve5" and float(op.Depth5 or 0.0) > 0
        ap = float(op.Depth5) if given else P.BALL_AP_DEFAULT
        beta = math.degrees(math.acos(math.cos(math.radians(op.Lead or 0.0)) * math.cos(math.radians(op.Tilt or 0.0))))
        d_rpm = P.ball_eff_d(d, ap, beta)
        rpm_note = (f"；转速按球头有效直径 Ø{d_rpm:.2f} 定（倾角 {beta:.1f}°、切深 {ap:g} mm"
                    f"{'' if given else '，切深没给，按缺省值'}）")
        need = 1000 * op.Vc / (math.pi * d_rpm)
        if need > float(mach["max_rpm"]) + 1e-6:
            rpm_note += (f"；要 {need:.0f} rpm 超过机床最高转速 {float(mach['max_rpm']):.0f}，按最高转速，"
                         f"实际切削速度只有 {math.pi * d_rpm * float(mach['max_rpm']) / 1000:.0f} m/min")
    rpm = P.spindle_rpm(op.Vc, d_rpm, float(mach["max_rpm"]))
    f = P.mill_feed(op.Feed, z_teeth, rpm)
    shape = job.Model.Shape
    z_top = _js(job, "PartData", {}).get("z_top", 0.0)
    shift = np.array([0.0, 0.0, -z_top])                         # 模型坐标 → 工件坐标（Z0 在零件顶面）
    subs = [s_ for _o, ss in op.Geometry for s_ in (ss if isinstance(ss, (list, tuple)) else [ss])]
    lead_dir = {"x": [1.0, 0.0, 0.0], "y": [0.0, 1.0, 0.0]}.get((op.LeadDir or "").strip().lower())
    segs, note = [], rpm_note
    parts, dist = [], None                       # 曲面多轴精加工开了避碰才有（让开奇异点后再查一遍，书 22 章②）
    lim_st: dict = {}                            # 刀轴限定统计（ADR-0244）
    sizes = None                                 # 叶轮流道：各组的段数（组内直接连、组间退刀）
    imp_clear = None                             # 叶轮流道：成批查刀头、刀杆碰不碰（让开奇异点后再查）
    if op.OpKind == "impeller5":
        groups, n2, imp_clear = _impeller5(op, t, shape, subs, shift, z_top)
        note += n2
        segs = [(sg[0], sg[1]) for g in groups for sg in g]
        flags = [bool(sg[2]) for g in groups for sg in g]
        sizes = [len(g) for g in groups]
    elif op.OpKind == "swarf5":
        left = 0.0
        for s_ in subs:
            fc_ = shape.getElement(s_)
            b, tp, nr = C5.ruled_rails(fc_, C5.ruling_count(fc_, R))                 # 条数按弦高 0.01（书 21 章①）
            closed = bool(np.allclose(b[0], b[-1], atol=1e-6) and np.allclose(tp[0], tp[-1], atol=1e-6))   # 封闭面（书 21 章④）
            if t.get("kind") == "taper_endmill":                # 锥度立铣刀（ADR-0188，书 21 章⑤）：母线贴直纹线，刀轴偏半锥角
                ha = float(t["taper_half_angle_deg"])
                tips, axes = FA.swarf_taper(b + shift, tp + shift, R, ha, below=op.Below, normals=nr, closed=closed)
                e = FA.ruling_errors(b + shift, tp + shift, tips, axes, R, ha)
                if float(e.max()) > 0.001:
                    raise CamObjError(f"{op.Label}：锥度刀侧刃铣这个面会啃进 {float(e.max()):.3f} mm（面扭得锥面贴不住），换圆柱刀")
                left = max(left, float(max(0.0, -e.min())))
            else:
                best = FA.swarf_best(b + shift, tp + shift, R, below=op.Below, normals=nr, closed=closed)   # 单点 / 两点逐个取偏差小的（ADR-0188，书 21 章②）
                tips, axes, chk = FA.swarf_clear(b + shift, tp + shift, best["tips"], best["axes"], R)   # 扭曲直纹面：啃进去的刀位推出来（ADR-0106 C3e）
                left = max(left, chk["leftover_mm"])
            segs.append((tips, axes))
        if left >= 0.01:
            note += f"；面是扭曲的直纹面，圆柱侧刃贴不严：刀位已推出不过切，那里最多剩料 {left:.2f} mm（留给后面清根或换球头多轴精加工）"
    elif op.OpKind == "surface5" and barrel:
        segs, n2 = _barrel_surface5(op, bar, shape, subs, shift, d, lead_dir, z_top, lim_st)
        note += n2
        if op.AvoidCollision:
            note += "；桶形刀不自动倒刀轴避碰（会让接触点离开大圆弧），刀杆、刀柄碰撞看整机仿真"
    elif op.OpKind == "surface5":
        face = shape.getElement(subs[0])
        rows = C5.raster_rows(face, max(0.05, (op.StepOver or 0.1) * d), max(0.2, d / 6))
        if lead_dir is not None:
            rows = FA.zigzag(rows)
        parts, note = _tool_parts(t, R) if op.AvoidCollision else ([], "")
        rr = [float(a["rapid"]) for a in mach["model"]["axes"] if a["type"] == "rotary" and a.get("rapid")]
        # 光顺斜率 °/mm（书 22 章④）：刀轴每 mm 转的角度 × 进给 ≤ 回转轴最高速度；刀轴离极轴 30° 以内回转轴要转得更快（1/sin），取一半留余量
        slope = 0.5 * min(rr) / f if rr and f > 0 and len(rr) == sum(a["type"] == "rotary" for a in mach["model"]["axes"]) else None
        dist = _part_distance(shape, z_top)
        cut_rows = []
        for pts, nrm in rows:                        # 球心离零件不到 R（会切进旁边的面，如球冠和平面相接的凹角）的点去掉，行在那里断开
            ctr = pts + shift + R * nrm
            ok = dist(ctr) >= R - 0.005
            cur = []
            for k in range(len(pts)):
                if ok[k]:
                    cur.append(k)
                elif len(cur) >= 2:
                    cut_rows.append((pts[cur], nrm[cur]))
                    cur = []
                else:
                    cur = []
            if len(cur) >= 2:
                cut_rows.append((pts[cur], nrm[cur]))
        if not cut_rows:
            raise CamObjError(f"{op.Label}：球头刀 Ø{d:g} 在这个面上处处会切进旁边的面，换小一点的刀")
        if len(cut_rows) < len(rows) or sum(len(r[0]) for r in cut_rows) < sum(len(r[0]) for r in rows):
            note += "；旁边的面挡着的地方（球头刀会切进去）没走刀"
        rc = R if str(t.get("kind")).startswith("ball") else float(t.get("corner_radius_mm") or 0.0)
        for pts, nrm in cut_rows:
            ctr = pts + shift + rc * np.asarray(nrm, float)
            ax_ = _strategy_axes(op, ctr)                 # 刀轴策略（ADR-0188、ADR-0244）：过点 / 线、固定方向、插值，不按前倾、侧倾
            if ax_ is None and rc >= R - 1e-9:
                _t, ax_ = FA.ball_surface(pts + shift, nrm, R, op.Lead, op.Tilt, lead_dir=lead_dir)
            elif ax_ is None:
                _t, ax_ = FA.torus_surface(pts + shift, nrm, R, rc, op.Lead, op.Tilt, lead_dir=lead_dir)
            ax_ = _limit_axes(op, ax_, nrm, lim_st)         # 倾角范围限定（ADR-0244）
            try:
                if rc < R - 1e-9:                         # 平底、圆鼻刀（ADR-0188）：接触点落在刀底圆角上
                    tips, axes = FA.torus_surface(pts + shift, nrm, R, rc, axes=ax_)
                else:                                     # 球头刀：球心不动
                    tips, axes = ctr - R * ax_, ax_
            except FA.FiveAxisError as e:
                raise CamObjError(f"{op.Label}：{e}") from e
            if parts:
                r = FA.avoid_collision(tips, axes, R, parts, dist, slope_deg_mm=slope)
                err = [x for x in r["issues"] if x["level"] == "error"]
                if err:
                    raise CamObjError(f"{op.Label}：{err[0]['text']}")
                if r["issues"]:
                    note += "；" + r["issues"][0]["text"]
                tips, axes = r["tips"], r["axes"]
            segs.append((tips, axes))
    else:
        for s_ in subs:
            e = shape.getElement(s_)
            import Part

            faces = list(shape.ancestorsOfType(e, Part.Face))
            if not faces:
                raise CamObjError(f"{s_} 不在任何面上")
            fc = max(faces, key=lambda x: x.normalAt(*x.Surface.parameter(e.valueAt(e.FirstParameter))).z)
            pts, nrm = C5.edge_points(e, fc, max(0.2, d / 4))
            tips, axes = FA.curve_follow(pts + shift, nrm, depth=op.Depth5, lead=op.Lead)
            ctr = tips + R * np.asarray(nrm, float)              # 球心（刀轴取法向时）；改刀轴时球心不动（ADR-0244）
            na = _strategy_axes(op, ctr)
            na = _limit_axes(op, axes if na is None else na, nrm, lim_st)
            if not np.allclose(na, axes):
                tips, axes = ctr - R * na, na
            segs.append((tips, axes))
    note += FA.limit_text(lim_st)
    if op.PoleMin > 0 and barrel:
        note += "；桶形刀不让开奇异点（按球心不动改刀轴会让接触点离开大圆弧），看回转轴速度检查"
    if op.PoleMin > 0 and op.OpKind != "swarf5" and not barrel:  # 侧刃铣的刀轴由曲面定，改了形状就变，不让
        pz = FA.pole(mach["model"])
        if pz is not None:
            # 让开角度按进给与极点那根回转轴的最高速度算（书式 (19.6.1)），PoleMin 是下限；机床没写速度只按 PoleMin（M49 P1 包 D）
            pax = next((a for a in mach["model"]["axes"] if a["type"] == "rotary"
                        and abs(abs(float(np.dot(FA._unit(a["direction"]), pz))) - 1.0) < 1e-6), None)
            new, blocked = [], 0
            for tips, axes in segs:
                eps = FA.pole_eps_deg(tips, axes, f, float(pax["rapid"])) if pax is not None and pax.get("rapid") else None
                na, _ = FA.avoid_pole(axes, pz, op.PoleMin, eps)
                nt = FA.ball_reaxis(tips, axes, na, R)                       # 球头刀：球心不动
                if (imp_clear is not None and not bool(np.all(imp_clear(nt + R * na, na)))) or \
                        (parts and any(FA.shank_clear(nt[k] + R * na[k], na[k], parts, dist, 1.0) < 0 for k in range(len(na)))):
                    blocked += 1                                             # 让开后刀杆、刀柄会碰（书 22 章②）：这一段不让，照避碰后的走
                    new.append((tips, axes))
                    continue
                new.append((nt, na))
            segs = new
            if blocked:
                note += f"；有 {blocked} 段刀路让开奇异点后刀杆或刀柄会碰零件，这几段没让（看回转轴速度检查）"
    clear = 5.0 + stock_top(job)          # 退到毛坯顶以上 5 mm 再快移
    if sizes is not None:                        # 叶轮流道：一组（一层 / 一个流道的一面）里之字形直接连，组间退刀
        mv, cuts, k0 = [], 0, 0
        for nseg in sizes:                       # 组内：断开过的段单独退刀，其余之字形直接连
            runs, cur = [], []
            for k in range(k0, k0 + nseg):
                if flags[k]:
                    if cur:
                        runs.append(cur)
                    runs.append([segs[k]])
                    cur = []
                else:
                    cur.append(segs[k])
            if cur:
                runs.append(cur)
            k0 += nseg
            for run in runs:
                gs, c_ = FA.rewind_splits(mach["model"], run)
                cuts += c_
                mv += FA.link_moves(gs, f, link="direct", clear_z=clear)
        if cuts:
            note += f"；回转轴行程不够，{cuts} 处自动退刀、转回后再下刀"
    else:
        segs, cuts = FA.rewind_splits(mach["model"], segs)           # 行程不够处自动退刀、快移里转回（书 19 章⑤）
        if cuts:
            note += f"；回转轴行程不够，{cuts} 处自动退刀、转回后再下刀"
        mv = FA.link_moves(segs, f, link="direct" if (op.OpKind == "surface5" and lead_dir is not None) else "lift", clear_z=clear)
    op.Moves = json.dumps(mv)
    op.Spindle = json.dumps({"rpm": round(rpm)})
    if note:
        op.Reason = (op.Reason or "") + note


# ---------------------------------------------------------------- 刀路线框
def to_model(job, side, x, y, z):
    """程序坐标 → 零件模型坐标。铣：XY 不变，Z0 在零件顶面；车：(x 直径, z) → (半径, 0, z)，
    右端装夹 Z0 在零件右端面，调头装夹 Z0 在原来的左端面、Z 方向反过来。"""
    d = _js(job, "PartData", {})
    if job.Kind != "turn":
        return x, y, z + d.get("z_top", 0.0)
    zr = d.get("z_right", 0.0)
    if side == "left":
        total = float(d["profile"][-1][0]) if d.get("profile") else sum(float(L) for _, L in d.get("segments") or [])
        return x / 2, 0.0, (zr - total) - z
    return x / 2, 0.0, z + zr


def to_model_3d(job, side, x, y, z):
    """车削作业的工件坐标（x, y 是真实坐标，不是直径；车铣的铣削段、dexel 网格用）→ 零件模型坐标；调头装夹绕 Y 轴转回来"""
    d = _js(job, "PartData", {})
    zr = d.get("z_right", 0.0)
    if side == "left":
        total = float(d["profile"][-1][0]) if d.get("profile") else sum(float(L) for _, L in d.get("segments") or [])
        return -x, y, (zr - total) - z
    return x, y, z + zr


def _unframe(fr, x, y, z):
    """倾斜面工序的平面坐标 → 工件坐标"""
    if not fr:
        return x, y, z
    from analysis.cam import tilt

    return tuple(float(v) for v in tilt.to_work(fr, [x, y, z]))


def _path_parts(op):
    """工序线框的几何：(非快移 [(类型, 起点, 终点)], 快移 [(起点, 终点)], 切削起点)，都是模型坐标"""
    import FreeCAD

    from analysis.cam import path_display as PD

    mv = _js(op, "Moves", [])
    job = job_of(op)
    if not mv or job is None:
        return [], [], None
    s = setup_of(op)
    side = getattr(s, "Side", "") if s is not None else ""
    fr = _js(op, "Frame", None) if getattr(op, "Frame", "") else None

    R = wrap_radius(op)
    cw = wrap_center(job)

    def model(p):
        if R > 0:                                     # 缠绕刻字（ADR-0378）：展开面坐标缠到圆柱上（Z 是程序 Z，圆柱顶在 c_z + R）
            r, ph = p[2] - cw[2], p[1] / R
            p = (p[0], cw[1] + r * math.sin(ph), cw[2] + r * math.cos(ph))
        return FreeCAD.Vector(*to_model(job, side, *_unframe(fr, *p)))

    def pieces(a, b):                                 # 缠绕时一段按 3° 拆开（展开面上的直线在圆柱上是螺旋）
        n = max(1, math.ceil(abs(b[1] - a[1]) / R / math.radians(3.0))) if R > 0 else 1
        ps = [tuple(a[i] + (b[i] - a[i]) * k / n for i in range(3)) for k in range(n + 1)]
        return list(itertools.pairwise(ps))

    turn = getattr(job, "Kind", "") == "turn" and op.OpKind not in LIVE_KINDS      # 车削不按方向判（ADR-0354）
    segs = PD.segments(mv, rapids=bool(getattr(job, "PathRapids", True)), turn=turn)
    out, rapids = [], []
    for sg in segs:
        for a, b in pieces(sg["a"], sg["b"]):
            if sg["kind"] == "rapid":                 # 快移不进线框形状，视图里按屏幕空间虚线画（ADR-0374）
                rapids.append((model(a), model(b)))
            else:
                out.append((sg["kind"], model(a), model(b)))
    if op.OpKind in FIVE_KINDS:                       # 五轴联动：每隔几个刀位画一根沿刀轴的短线（看得出刀轴怎么倒，ADR-0106 C3d）
        feeds = [m for m in mv if m.get("t") == "feed" and m.get("axis")]
        for m in feeds[::max(1, len(feeds) // 40)]:
            p = FreeCAD.Vector(*to_model(job, side, m["x"], m["y"], m["z"]))
            out.append(("axis", p, p + FreeCAD.Vector(*m["axis"]) * 8.0))
    st = PD.start_point(segs)
    return out, rapids, (model(st) if st is not None else None)


def path_geometry(op):
    """工序线框的几何与分类（ADR-0325）：[(类型, 起点, 终点)]（模型坐标）+ 切削起点；与线框的边一一对应。
    快移不在里面（ADR-0374：快移是视图里单独一层屏幕空间虚线，见 rapid_geometry）"""
    out, _rapids, st = _path_parts(op)
    return out, st


def rapid_geometry(op) -> list:
    """快移线 [(起点, 终点)]（模型坐标），每段快移一条；作业关了“画快移”就是空的（ADR-0374）"""
    return _path_parts(op)[1]


RAPID_PATTERN = 0xFF00   # 快移虚线：屏幕上 8 像素实、8 像素空，缩放不变（ADR-0374）


START_R = 1.5        # 起点标记小圆的半径 mm


def path_shape(op):
    """刀路线框：每段一条边（顺序与 path_geometry 相同），最后加一个起点小圆（ADR-0325）"""
    import FreeCAD
    import Part

    geo, st = path_geometry(op)
    edges = [Part.LineSegment(a, b).toShape() for _k, a, b in geo]
    if st is not None and edges:
        edges.append(Part.Circle(st, FreeCAD.Vector(0, 0, 1), START_R).toShape())
    return Part.Compound(edges) if edges else Part.Shape()


def path_colors(op) -> list:
    """线框每条边的颜色（ADR-0325）：作业 PathColoring = type 按类型、tool 按刀号；起点小圆绿色"""
    from analysis.cam import path_display as PD

    geo, st = path_geometry(op)
    job = job_of(op)
    mode = getattr(job, "PathColoring", "type") if job is not None else "type"
    cols = PD.colors([k for k, _a, _b in geo], mode, getattr(op, "ToolNumber", 1))
    if st is not None and cols:
        cols.append(PD.START_COLOR)
    return cols


# ---------------------------------------------------------------- 起草
def _curved_note(job, rotary: bool) -> list[str]:
    """起草不编曲面：把朝外鼓的曲面（大圆角、球面、自由曲面；竖直圆柱是外轮廓，不算）写进说明，指给用哪个按钮（ADR-0392）"""
    names = []
    for i, f in enumerate(job.Model.Shape.Faces):
        kind = type(f.Surface).__name__
        if kind in ("Plane", "Cone"):                   # 平面归面铣 / 型腔，圆锥归倒角
            continue
        if kind == "Cylinder" and abs(f.Surface.Axis.z) > 1 - 1e-6:
            continue
        u0, u1, v0, v1 = f.ParameterRange
        u, v = (u0 + u1) / 2, (v0 + v1) / 2
        n = f.normalAt(u, v)                            # 朝外的法向（normalAt 已按面的朝向）
        if n.z < -1e-6 or not _bulges(f, u, v, n):
            continue
        names.append(f"Face{i + 1}")
    if not names:
        return []
    how = "“五轴曲面精加工（球头刀）”或三维曲面工序" if rotary else "三维曲面工序"
    return [f"未知：{'、'.join(names)} 是曲面，起草没编程：点这个面，加{how}"]


def _bulges(f, u: float, v: float, n) -> bool:
    """曲面在 (u, v) 处朝外鼓（凸）：沿面往旁边走，点落到切平面里侧"""
    p = f.valueAt(u, v)
    u0, u1, v0, v1 = f.ParameterRange
    du, dv = (u1 - u0) / 20, (v1 - v0) / 20
    h = [(f.valueAt(u + a * du, v + b * dv) - p).dot(n) for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))]
    return min(h) < -1e-7 and max(h) < 1e-7


@_undo_step("AI 起草工序")
def draft(job, client=None, note: str = "") -> dict:
    """起草：在每个装夹下建草稿工序（已有的工序先删掉）。返回 cam_process 的草稿（工艺卡用）"""
    from assist import cam_edition
    from freecad_addon.core import cam_study as S

    if client is not None:
        cam_edition.gate(feature="ai")
    doc = job.Document
    for s in setups(job):
        for o in ops(s):
            doc.removeObject(o.Name)
    if job.Kind == "turn":
        part = turn_setup(job)
        if part.get("bore"):
            part["bore"] = {k: v for k, v in part["bore"].items() if k in ("segments", "profile")}
        d = S.draft(part, client=client, tool_library=job.ToolLibrary or None, note=note,
                    ai_log=ai_log_path(job) if client is not None else None,
                    records=_records(job) if client is not None else None)
        _draft_info(job, d)
        from analysis import cam
        from analysis.cam import machines

        card = {c["id"]: c for c in d["card"]}
        setup = d["setup"]
        back = BACK_N if sync_machine(job)["twin"] else 0        # 双主轴：背面的刀号 +10（ADR-0106 C4d）
        ctx = cam.turn_context(setup, machines.get(job.Machine))
        for sc in ctx["sides"]:
            s = next(x for x in setups(job) if x.Side == sc["side"])
            for spec in cam.turn_op_specs(sc):
                k = spec["kind"]
                gi = (sc["grooves"][spec["i"]]["gi"] if k == "groove" else sc["threads"][spec["i"]]["gi"] if k == "thread"
                      else sc["face_grooves"][spec["i"]]["fi"] if k == "face_groove" else -1)
                cid = f"{k}{gi + 1}" if k in FEATURE_KINDS else k
                row = card[cid]
                if not row["tool"]:                  # 刀具库里没有端面槽刀（ADR-0162 T5）：起草卡片上是“未知”；不退而用外圆切槽刀，这道工序不建
                    continue
                p = row["params"]
                op = new_op(s, k, index=gi, tool_id=row["tool"], tool_n=TURN_TOOL_N[k] + (back if sc["side"] == "left" else 0),
                            vc=p["vc"], feed=p.get("f", 0.0), ap=p.get("ap", 0.0), reason=row.get("reason", ""),
                            src={**(row.get("src") or {}), **({"_reason": "ai"} if row.get("reason_by") == "ai" else {})},
                            cert=row.get("cert"))
                op.Check = "在样本范围内" if row["status"] == "pass" else "待确认"
                regenerate(op)
        doc.recompute()
        return d
    from analysis.cam import machines
    from freecad_addon.fc import cam_doc

    flags = {"face": stock_top(job) > MESH_TOL, "pocket": True,   # 顶面余量不到 0.05 mm（重建毛坯的误差）不面铣，ADR-0336
             "profile": _stock_wider(job),     # 毛坯四周有余量、毛坯模型比零件宽才铣外轮廓（ADR-0284、0286）
             "drill": True, "holes": True,
             "chamfer": True}
    tilt_ok = any(a["type"] == "rotary" for a in _machine_model(job)["axes"])   # 能转回转轴的机床：侧面、斜孔按孔方向另建装夹（ADR-0209）
    plan = cam_doc.mill_plan(job.Model.Shape, _lib(job), S.iso_group(job.Kienzle), max_rpm=float(machines.get(job.Machine)["max_rpm"]),
                             stock_top=stock_top(job), other_holes_note=not tilt_ok, threads=thread_marks(job), **flags)
    s = setups(job)[0]
    _opened, blocked = _open_floors(job.Model.Shape)   # 头顶被挡住的“型腔底”（侧面型腔朝上的那面壁）从顶面铣不到，不编（ADR-0387）
    keep_rows = []
    for spec, row in zip(plan["ops"], plan["card"], strict=True):
        if spec["type"] in ("pocket", "adaptive", "rest") and spec.get("faces"):
            fs = [f for f in spec["faces"] if f not in blocked]
            if not fs:
                continue
            spec = {**spec, "faces": fs}
        _mill_op_from_plan(s, spec, row)
        keep_rows.append(row)
    notes = [n for n in plan["notes"] if not _names_in(n, blocked)]
    card = keep_rows
    if tilt_ok:
        hs = hole_setups(job)
        notes += hs["notes"]
        card += hs["card"]
        ps_ = plane_setups(job)                      # 斜面面铣、侧面 / 斜面上的型腔（ADR-0387）
        notes += ps_["notes"]
        card += ps_["card"]
    notes += _curved_note(job, tilt_ok)
    doc.recompute()
    d = {"setup": {"mode": "program", "machine": job.Machine, "item": job.Item, "kienzle": job.Kienzle}, "card": card,
         "notes": notes, "by": "规则（没有用 AI）", "source_kind": "rule", "explanation": "", "iso_group": S.iso_group(job.Kienzle),
         "ai": None}
    _draft_info(job, d)
    return d


def ai_log_path(job) -> Path:
    """AI 记录 <作业名>.cam-ai.jsonl：放在 FreeCAD 文件旁边；文档还没保存时放 FAP_CAM_AI_DIR（缺省 ~/.freecad-ai-parts/cam-ai）"""
    import os

    fn = getattr(job.Document, "FileName", "") or ""
    name = re.sub(r"[\\/:*?\"<>|]", "_", job.Label or job.Name)
    if fn:
        return Path(fn).parent / f"{name}.cam-ai.jsonl"
    base = Path(os.environ["FAP_CAM_AI_DIR"]) if os.environ.get("FAP_CAM_AI_DIR") else Path.home() / ".freecad-ai-parts" / "cam-ai"
    return base / f"{re.sub(r'[^0-9A-Za-z_-]', '_', job.Document.Name)}-{name}.cam-ai.jsonl"


def _records(job) -> list:
    """企业这台机床的加工记录（学习型认证的标定指纹在这里复算；ADR-0163 第 1、6 节）"""
    from analysis.cam import record as RC

    try:
        return RC.load(job.Machine)
    except (OSError, ValueError):
        return []


def _draft_info(job, d) -> None:
    if not hasattr(job, "DraftInfo"):
        job.Proxy.setup(job)
    job.DraftInfo = json.dumps({k: d.get(k) for k in ("by", "source_kind", "explanation", "ai")}, ensure_ascii=False)


def _mill_op_from_plan(setup, spec, row, props: dict | None = None):
    p = row["params"]
    ap = spec["step_down_mm"] if spec["type"] in ("waterline", "rest3d") else p.get("ap", 0.0)   # 等高步距按残留高度、三维残料按台阶取，不用规则切深
    src = row.get("src") or {k: ("rule" if row.get("status") == "pass" else "teach") for k in p}
    if spec["type"] in ("waterline", "rest3d") and "ap" in p:
        src = {**src, "ap": "rule"}
    op = new_op(setup, spec["type"], tool_id=row["tool"], tool_n=spec["number"], vc=p["vc"], feed=p.get("fz", p.get("f", 0.0)),
                ap=ap, stepover=p.get("stepover", 0.0), reason=row.get("reason", ""), src=src)
    op.Label = T(row["title"])
    if spec["type"] in HOLE_KINDS or (spec["type"] == "drill" and spec.get("holes")):   # 钻孔带孔表：问渠自己出（ADR-0209）
        op.HoleData = json.dumps({"d": spec["d"], "holes": [list(h) for h in spec["holes"]], **({"pitch": spec["pitch"]} if "pitch" in spec else {}),
                                  **({k: spec[k] for k in ("thru_d", "depth")} if spec["type"] == "back_bore" else {})})
    if spec.get("hand") == "L" and hasattr(op, "ThreadHand"):   # 孔特征标的左旋螺纹（ADR-0312）
        op.ThreadHand = "left"
    if spec["type"] == "chamfer":                  # 倒角：哪些倒角面、多宽
        op.HoleData = json.dumps({"faces": spec["faces"], "width": spec["width"]})
    if spec["type"] in ("pocket", "adaptive", "rest", "drill") and spec.get("faces"):   # 起草按面点选的（各型腔各自选刀、只钻孔表里的孔）
        op.Geometry = [(job_of(setup).Model, f) for f in spec["faces"]]
    op.Check = "在样本范围内" if row["status"] == "pass" else "待确认"
    if spec["type"] == "back_bore":               # 背镗（ADR-0293）：偏心距、刀刃高度要人看刀具样本填，填好再算刀路（不编数）
        op.Check = "待确认"
        return op
    for k, v in (props or {}).items():            # 算刀路前要先有的几何（投影精加工的草图，ADR-0363）
        setattr(op, k, v)
    regenerate(op)
    return op


# ---------------------------------------------------------------- 核对、确认
def check_op(op) -> list[dict]:
    """工序参数按刀具样本范围核对：[{item, level, text}]"""
    from analysis.cam import tools as TL
    from freecad_addon.core import cam_study as S

    job = job_of(op)
    if not op.ToolId:
        return [{"item": "刀具", "level": "error", "text": "没有选刀"}]
    tool = TL.get(_lib(job), op.ToolId)
    if op.OpKind == "probe":                          # 测头不切削：没有切削参数要核（ADR-0245）
        return [] if tool.get("kind") == "probe" else [{"item": "刀具", "level": "error", "text": "测头测量的刀要是测头（kind = probe）"}]
    iso = S.iso_group(job.Kienzle)
    kw = {"vc": op.Vc}
    turn = job.Kind == "turn" and op.OpKind not in LIVE_KINDS          # 动力刀工序按铣刀核对每齿进给（ADR-0106 C2b）
    extra = []
    if op.OpKind != "thread":
        fname = "f" if (turn or op.OpKind in ("drill", "spot", "ream", "fine_bore", "back_bore")) else "fz"
        if op.Feed == 0:                              # 0 是属性缺省“未填”（沉孔、锪孔等按刀具样本另算）：报未知，不判错误
            extra.append({"item": "每转进给 f" if fname == "f" else "每齿进给 fz", "level": "unknown",
                          "text": "进给没填（0），按刀具样本另算，待确认"})
        else:
            kw[fname] = op.Feed
    if op.OpKind in AP_KINDS or op.Ap != 0:          # 用得上切深的工序 0 也要核（0、负数判错误，不让确认，第 34 章①）
        kw["ap"] = op.Ap
    return TL.check_cutting(tool, iso, operation=TL.operation_for(op.OpKind), **kw) + extra   # 按工况核（ADR-0162 T1）


def _computed_checks(job):
    """最近一次计算的检查（Job.Result 里存的）；没算过或读不出来返回 None"""
    try:
        r = json.loads(getattr(job, "Result", "") or "null")
    except ValueError:
        return None
    return r.get("checks") if isinstance(r, dict) and isinstance(r.get("checks"), list) else None


@_undo_step("确认工序")
def confirm(op, by: str | None = None) -> None:
    """确认工序：样本范围核对 + 最近一次计算的检查（功率、扭矩等）一起看；有错误不让确认，没算过只能“待确认”（P0-3）。
    确认人 by 缺省取 FAP_USER，再取登录用户名；与确认时间一起记下，工艺卡“确认”栏印（ADR-0163 第 4 节）"""
    import getpass
    import os
    from datetime import UTC, datetime

    from freecad_addon.core import cam_study as S

    d = S.confirm_decision(check_op(op), _computed_checks(job_of(op)))
    if d["errors"]:
        raise CamObjError("；".join(d["errors"]) + "——改好参数、重新计算后才能确认")
    if not hasattr(op, "ConfirmedBy"):
        op.Proxy.setup(op)
    who = (by or os.environ.get("FAP_USER") or "").strip()
    if not who:
        try:
            who = getpass.getuser()
        except Exception:  # noqa: BLE001 — 取不到就写“没记名”，不编
            who = ""
    op.Check = d["check"]
    op.Status = "已确认"
    op.ConfirmedBy = who or "没记名"
    op.ConfirmedAt = datetime.now(UTC).isoformat(timespec="seconds")


ENGRAVE_DEFAULT = {"depth": 0.2, "size": 5.0, "mode": "trace"}     # 刻字缺省：刻深 0.2、字高 5（铭牌常用），沿线刻


def engrave_tool(lib: dict) -> dict | None:
    """刻字用的刀：V 形刀（倒角刀）取刀尖最小的；没有就取最小的平底刀 / 球头刀"""
    vs = [t for t in lib["tools"] if t["kind"] == "chamfer_mill" and "diameter_mm" in t and "tip_angle_deg" in t]
    if vs:
        return min(vs, key=lambda t: (float(t.get("tip_diameter_mm", 0.0)), float(t["tip_angle_deg"]), float(t["diameter_mm"])))
    es = [t for t in lib["tools"] if t["kind"] in ("flat_endmill", "ball_endmill") and "diameter_mm" in t]
    return min(es, key=lambda t: float(t["diameter_mm"])) if es else None


def _add_engrave(setup, job, engrave: dict | None, edges: list | None):
    from assist import cam_process as CP
    from freecad_addon.core import cam_study as S

    t = engrave_tool(_lib(job))
    if t is None:
        raise CamObjError("刀具库里没有倒角刀（V 形刀），也没有平底刀、球头刀，刻不了字")
    params, status = CP._rule_params({"kind": "chamfer"}, t, S.iso_group(job.Kienzle))
    same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == t["id"]]
    taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
    eng = {**ENGRAVE_DEFAULT, **(engrave or {})}
    op = new_op(setup, "engrave", tool_id=t["id"], tool_n=same[0] if same else max(taken, default=0) + 1, vc=params["vc"],
                feed=params.get("fz", 0.0), ap=float(eng["depth"]), reason="刻字：V 形刀优先（刀尖最小），刻深一刀到底",
                src={k: ("rule" if status == "pass" else "teach") for k in params})
    op.Engrave = json.dumps(eng, ensure_ascii=False)
    if edges:
        op.Geometry = [(job.Model, list(edges))]
    op.Check = "待确认"
    regenerate(op)
    return op


def _add_probe(setup, job, faces: list | None):
    """测头测量（ADR-0245）：刀具库里的测头（kind = probe），刀号用它在刀具库里的号（测头一般占固定刀位），被别的刀占了就另排"""
    ps = [t for t in _lib(job)["tools"] if t["kind"] == "probe"]
    if not ps:
        raise CamObjError("刀具库里没有测头（kind = probe，要写测针球直径 diameter_mm 和刀长 stickout_mm）")
    if not faces:
        raise CamObjError("测头测量：先在视图里点选要测的面（一个孔 / 外圆的圆柱面、槽 / 凸台的两侧面或一个平面）")
    t = ps[0]
    used = {o.ToolNumber: o.ToolId for s_ in setups(job) for o in ops(s_)}
    n = int(t.get("number") or 0)
    if n <= 0 or used.get(n, t["id"]) != t["id"]:
        same = [k for k, v in used.items() if v == t["id"]]
        n = same[0] if same else max(used, default=0) + 1
    op = new_op(setup, "probe", tool_id=t["id"], tool_n=n, reason="测头测量：按点选的面定测什么，测完改本工位的工件零点")
    op.Geometry = [(job.Model, list(faces))]
    op.Check = "待确认"
    regenerate(op)
    return op


def wrap_radius(o) -> float:
    """缠绕刻字的圆柱半径（ADR-0378）；不缠绕 0"""
    return float(getattr(o, "WrapRadius", 0.0) or 0.0) if getattr(o, "OpKind", "") == "engrave" else 0.0


def wrap_center(job) -> tuple:
    """A 轴线上一点的程序坐标（作业 IndexCenter，ADR-0375）"""
    ic = getattr(job, "IndexCenter", None)
    return (float(ic.x), float(ic.y), float(ic.z)) if ic is not None else (0.0, 0.0, 0.0)


def _wrap_spec(job, o) -> dict:
    """缠绕刻字（ADR-0378）：程序里的 wrap 工序（ADR-0376）——刀路 Z 换成离圆柱面的径向距离（圆柱顶在程序 Z = c_z + R）。只收文字"""
    R = wrap_radius(o)
    if R <= 0:
        return {}
    if o.Geometry:
        raise CamObjError(f"{o.Label}：缠绕刻字只收文字（点选的边在圆柱上是空间曲线，用三维链或投影刻入）")
    top = wrap_center(job)[2] + R
    mv = [{**m, "z": float(m["z"]) - top} if "z" in m else m for m in _js(o, "Moves", [])]
    return {"wrap": {"radius_mm": R}, "moves": mv}


def wrap_from_face(op, face: str):
    """缠绕刻字：按点选的圆柱面填半径；A 轴线位置填作业 IndexCenter（程序坐标，Z0 在零件顶面，ADR-0378）"""
    import FreeCAD
    import Part

    job = job_of(op)
    f = job.Model.Shape.getElement(face)
    if not isinstance(f, Part.Face) or not isinstance(f.Surface, Part.Cylinder):
        raise CamObjError(f"{face} 不是圆柱面：缠绕要点选圆柱面")
    ax = f.Surface.Axis
    if abs(abs(ax.x) - 1.0) > 1e-6:
        raise CamObjError(f"{face} 的轴线不平行 X：四轴立加的 A 轴平行 X，零件要按 A 轴摆")
    c = f.Surface.Center
    zt = float(_js(job, "PartData", {}).get("z_top", 0.0))
    op.WrapRadius = float(f.Surface.Radius)
    job.IndexCenter = FreeCAD.Vector(0.0, float(c.y), float(c.z) - zt)
    regenerate(op)
    return op


@_undo_step("锐边去毛刺")
def deburr_sharp_edges(setup, width: float = 0.0):
    """一键去毛刺（ADR-0382）：零件上三轴够得着的锐边（cam_fc.sharp_edges）全部倒钝，建一道倒角工序（点选边的去毛刺）。
    倒角刀取刀具库里锥面够大的第一把（倒 width 宽，0 = 缺省 0.3）；状态“待确认”。没有锐边、没有合适的倒角刀报错"""
    from analysis.cam import tools as TL
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_fc

    job = job_of(setup)
    if job.Kind != "mill":
        raise CamObjError("去毛刺只用于铣削作业")
    w = float(width) or cam_fc.DEBURR_WIDTH
    edges = cam_fc.sharp_edges(job.Model.Shape)
    if not edges:
        raise CamObjError("零件上没有三轴够得着的锐边（上平下直的凸边）")
    ok = []
    for t in _lib(job).get("tools", []):
        if t.get("kind") != "chamfer_mill":
            continue
        half = math.radians(float(t["tip_angle_deg"]) / 2)
        if float(t["diameter_mm"]) / 2 >= float(t.get("tip_diameter_mm", 0.0)) / 2 + w + cam_fc.CHAMFER_EXTRA * math.tan(half):
            ok.append(t)
    if not ok:
        raise CamObjError(f"刀具库里没有能倒 {w:g} 宽的倒角刀")
    t = min(ok, key=lambda x: float(x["diameter_mm"]))
    cc = TL.cutting_for(t, S.iso_group(job.Kienzle)) or {}
    mid = lambda r: (r.get("min", 0.0) + r.get("max", 0.0)) / 2 if r and r.get("min") is not None and r.get("max") is not None else 0.0
    vc, fz = mid(cc.get("vc_m_min")), mid(cc.get("fz_mm"))
    if not fz and mid(cc.get("f_mm_rev")):           # 倒角刀样本多给每转进给：按刃数折成每齿
        fz = mid(cc.get("f_mm_rev")) / float(t.get("flutes") or 2)
    taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
    same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == t["id"]]
    op = new_op(setup, "chamfer", tool_id=t["id"], tool_n=same[0] if same else max(taken, default=0) + 1, vc=vc, feed=fz,
                reason=("刀具样本没有这个材料组的参数，vc、fz 待填" if not (vc and fz) else "锐边倒钝；参数取样本范围的中间值"))
    op.Geometry = [(job.Model, edges)]
    op.DeburrWidth = w
    op.Label = T("锐边去毛刺 C{}（{} 条边）").format(f"{w:g}", len(edges))
    if vc and fz:
        regenerate(op)
    op.Check = "待确认"
    job.Document.recompute()
    return op


def _engrave_like(o) -> bool:
    """刻进零件模型是有意的工序（比对时零件先按它的刀路刻掉，不算过切）：刻字 / 刻线（ADR-0241）、
    刀心在链上的三维链（倒角、去毛刺、刻线，ADR-0347 第 2 条）"""
    if o.OpKind == "engrave":
        return True
    if o.OpKind == "chamfer" and o.Geometry and all(n.startswith("Edge") for _obj, subs in o.Geometry for n in subs):   # 锐边去毛刺（ADR-0382）
        return True
    if o.OpKind == "deburr5":                       # 五轴去毛刺（ADR-0386）
        return True
    if o.OpKind == "project" and float(getattr(o, "ProjectDepth", 0.0) or 0.0) > 0:   # 投影刻入（ADR-0363）
        return True
    return (o.OpKind == "chain" and (str(getattr(o, "ChainMode", "") or "")).strip() == "3d"
            and (str(getattr(o, "ChainSide", "") or "auto")).strip() in ("auto", "on"))


def chain_pick(shape, names: list) -> tuple[list[str], str]:
    """视图里选中的子元素名 → (存进工序的边名, 接链方式)（ADR-0346）：全是水平边 → auto 原样；
    混有面、顶点、竖 / 斜边（框选的特征）→ window，只留边名；一条水平边都没有、但有别的边 → 3d（三维链，ADR-0347）；
    一条边都没有报错"""
    from freecad_addon.fc import cam_chain

    names = [str(n) for n in names]
    keep, drop = cam_chain.window_edges(shape, names)
    if not keep and cam_chain.edges3d(shape, names)[0]:
        return [n for n in names if n.startswith("Edge")], "3d"
    if not keep:
        raise CamObjError("按链铣轮廓：先在视图里点选零件上的边（选一条就会沿相连的边自动接成链；"
                          "Shift+E 框选一片就只用框里的水平边）")
    if not drop:
        return names, "auto"
    return [n for n in names if n.startswith("Edge")], "window"


def _add_chain(setup, job, edges: list | None):
    """按链铣轮廓（ADR-0300）：刀取刀具库里最大的平底刀（没有就最大的圆角刀），参数按外轮廓规则（侧铣工况）；
    选中里混有面、顶点、竖边就按窗口框选只用水平边（ADR-0346）"""
    from assist import cam_process as CP
    from freecad_addon.core import cam_study as S

    if not edges:
        raise CamObjError("按链铣轮廓：先在视图里点选零件上的边（选一条就会沿相连的边自动接成链）")
    edges, mode = chain_pick(job.Model.Shape, list(edges))
    if getattr(setup, "Frame", ""):
        raise CamObjError("倾斜面（3+2）装夹里还不能按链铣轮廓，在三轴装夹里加")
    ts = [t for k in ("flat_endmill", "bull_endmill") for t in _lib(job)["tools"] if t["kind"] == k]
    if not ts:
        raise CamObjError("刀具库里没有平底刀或圆角刀，铣不了轮廓")
    flat = [t for t in ts if t["kind"] == "flat_endmill"]
    t = max(flat or ts, key=lambda t: float(t["diameter_mm"]))
    params, status = CP._rule_params({"kind": "contour"}, t, S.iso_group(job.Kienzle))
    same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == t["id"]]
    taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
    op = new_op(setup, "chain", tool_id=t["id"], tool_n=same[0] if same else max(taken, default=0) + 1, vc=params["vc"],
                feed=params.get("fz", 0.0), ap=params.get("ap", 0.0),
                reason="按链铣轮廓：刀具库里最大的平底刀，参数按外轮廓规则（可在面板里换刀）",
                src={k: ("rule" if status == "pass" else "teach") for k in params})
    op.Geometry = [(job.Model, list(edges))]
    if not hasattr(op, "ChainMode"):
        op.Proxy.setup(op)
    op.ChainMode = mode
    op.Check = "待确认"
    regenerate(op)
    return op


@_undo_step("添加工序")
def add_op(setup, kind: str, engrave: dict | None = None, edges: list | None = None, sketches: list | None = None):
    """新建一道工序（草稿）：刀和参数按规则起草的同一套办法定（能用的刀里取、样本范围的中间值），加在本装夹最后。
    车削的切槽 / 车螺纹取本装夹里还没有工序的第一个槽 / 螺纹。
    刻字 / 刻线（engrave，ADR-0241）：edges 是点选的零件边名，engrave 是文字等设置（见属性 Engrave）。
    投影精加工（ADR-0363）：sketches 是要投影的草图（必须给）。"""
    from analysis.cam import machines
    from freecad_addon.core import cam_study as S

    job = job_of(setup) or next(p for p in setup.InList if is_job(p))
    if kind == "engrave" and job.Kind != "turn":
        return _add_engrave(setup, job, engrave, edges)
    if kind == "probe" and job.Kind != "turn":
        return _add_probe(setup, job, edges)
    if kind == "chain" and job.Kind != "turn":
        return _add_chain(setup, job, edges)
    if kind == "project" and not sketches:
        raise CamObjError("投影精加工要先选草图（开口、封闭的线都行）或前面的工序，再加工序")
    if kind == "blend" and len(sketches or []) != 2:
        raise CamObjError("混合精加工要先选两个草图（两条引导线），再加工序")
    if kind == "flowline" and not [e for e in (edges or []) if str(e).startswith("Face")]:
        raise CamObjError("流线精加工要先在视图里点选零件面，再加工序")
    if job.Kind == "turn":
        if kind not in TURN_KINDS:
            raise CamObjError(f"车削没有这种工序：{kind}")
        from analysis import cam

        part = turn_setup(job)
        if part.get("bore"):
            part["bore"] = {k: v for k, v in part["bore"].items() if k in ("segments", "profile")}
        d = S.draft(part, tool_library=job.ToolLibrary or None)
        ctx = cam.turn_context(d["setup"], machines.get(job.Machine))
        sc = next((x for x in ctx["sides"] if x["side"] == setup.Side), None)
        specs = [s for s in (cam.turn_op_specs(sc) if sc else []) if s["kind"] == kind]
        if not specs:
            raise CamObjError(f"{setup.Label} 上没有能{TURN_KINDS[kind]}的地方")
        used = {o.FeatureIndex for o in ops(setup) if o.OpKind == kind}
        gi = -1
        if kind in FEATURE_KINDS:
            lst, key = {"groove": (sc["grooves"], "gi"), "thread": (sc["threads"], "gi"),
                        "face_groove": (sc.get("face_grooves") or [], "fi")}[kind]
            free = [lst[s["i"]][key] for s in specs if lst[s["i"]][key] not in used]
            gi = free[0] if free else lst[specs[0]["i"]][key]
        row = {c["id"]: c for c in d["card"]}[f"{kind}{gi + 1}" if gi >= 0 else kind]
        if not row["tool"]:
            raise CamObjError("刀具库里没有端面槽刀：端面槽工序要用写了 face_groove（第一刀直径范围）的刀，请先在刀具库里加刀")
        p = row["params"]
        op = new_op(setup, kind, index=gi, tool_id=row["tool"], tool_n=TURN_TOOL_N[kind] + (BACK_N if setup.Side == "left" and machine_mode(job)["twin"] else 0),
                    vc=p["vc"], feed=p.get("f", 0.0),
                    ap=p.get("ap", 0.0), reason=row.get("reason", ""), src=row.get("src"))
        regenerate(op)
    else:
        if kind not in MILL_KINDS:
            raise CamObjError(f"铣削没有这种工序：{kind}")
        from freecad_addon.fc import cam_doc

        flags = {k: k == kind for k in ("face", "pocket", "adaptive", "rest", "profile", "drill", "chamfer", "surface", "waterline",
                                        "rough3d", "rest3d", "steep_shallow", "scallop", "pencil", "rest_finish", "flat", "spiral", "radial",
                                        "parallel", "zlevel", "project", "flowline", "blend")}
        flags["holes"] = kind in HOLE_KINDS and kind not in ("spot", "ream", "fine_bore", "back_bore", "thread_ext")
        flags["spot"], flags["ream"], flags["fine_bore"] = kind == "spot", kind == "ream", kind == "fine_bore"   # ADR-0288
        flags["back_bore"] = kind == "back_bore"           # 背镗（ADR-0293）
        flags["drill"] = kind in ("drill", "helix")         # 螺旋铣孔在钻孔规划里出（没有同径钻头的孔）；原来单加“螺旋铣孔”找不到孔（ADR-0248 例子 11 查出）
        flags["taps"] = kind == "tap"
        flags["thread_mill"] = kind == "thread_mill"
        flags["thread_ext"] = kind == "thread_ext"        # 铣外螺纹（ADR-0294）
        fr = _js(setup, "Frame", None) if getattr(setup, "Frame", "") else None
        shape = plane_shape(job, fr) if fr else job.Model.Shape           # 倾斜面：在平面坐标里找特征（ADR-0106 C2a）
        try:
            plan = cam_doc.mill_plan(shape, _lib(job), S.iso_group(job.Kienzle),
                                     max_rpm=float(machines.get(job.Machine)["max_rpm"]),
                                     stock_top=plane_stock_top(job, fr) if fr else stock_top(job), threads=thread_marks(job, fr), **flags)
        except cam_doc.CamDocError as exc:
            raise CamObjError(str(exc)) from exc
        pairs = [(sp, r) for sp, r in zip(plan["ops"], plan["card"], strict=True) if sp["type"] == kind]
        if not pairs:
            raise CamObjError("；".join(plan["notes"]) or f"零件上没有能{MILL_KINDS[kind]}的几何")
        used = [_js(o, "HoleData", {}) | ({"faces": [sub for (_o, subs) in o.Geometry for sub in subs]}
                                          if kind in ("pocket", "adaptive", "rest", "drill") and o.Geometry else {})
                for o in ops(setup) if o.OpKind == kind]       # 型腔、钻孔按点选的面区分（各型腔各自选刀时有几道）
        free = [pr for pr in pairs if not any(u.get("holes", []) == [list(h) for h in pr[0].get("holes", [])] and u.get("faces") == pr[0].get("faces")
                                              for u in used)] or pairs   # 孔工序：先取还没加的那一组孔
        spec, row = free[0]
        if kind == "rest_finish":                 # 残料精加工逐级（ADR-0173）：本装夹已有几道，就取下一级
            spec, row = pairs[min(sum(1 for o in ops(setup) if o.OpKind == kind), len(pairs) - 1)]
        same = [o.ToolNumber for s_ in setups(job) for o in ops(s_) if o.ToolId == row["tool"]]
        taken = [o.ToolNumber for s_ in setups(job) for o in ops(s_)]
        spec = {**spec, "number": same[0] if same else max(taken, default=0) + 1}   # 刀号：同一把刀沿用，新刀接着往后编
        pre = {"ProjectSketches": list(sketches)} if kind in ("project", "blend") else None
        if kind == "project":                    # 选中的里有工序：当二维刀路投影（ADR-0371）
            pre = {"ProjectSketches": [o for o in sketches if not hasattr(o, "OpKind")],
                   "ProjectOps": [o for o in sketches if hasattr(o, "OpKind")]}
        if kind == "flowline":                   # 流线精加工（ADR-0364）：点选的面
            pre = {"Geometry": [(job.Model, e) for e in edges if str(e).startswith("Face")]}
        op = _mill_op_from_plan(setup, spec, row, pre)
    op.Check = "待确认"
    return op


def ops_in(objs) -> list:
    """选中的作业、装夹、工序 → 其中的工序（按加工树顺序，不重复；ADR-0237 批量操作）"""
    out, seen = [], set()
    for o in objs:
        if is_job(o):
            cand = [x for s in setups(o) for x in ops(s)]
        elif is_setup(o):
            cand = ops(o)
        elif is_op(o):
            cand = [o]
        else:
            cand = []
        for x in cand:
            if x.Name not in seen:
                seen.add(x.Name)
                out.append(x)
    return out


BATCH = {"regen": "批量重算刀路", "confirm": "批量确认工序"}


def batch(objs, action: str) -> list[tuple[str, str]]:
    """对选中范围里的每道工序重算刀路（regen）或确认（confirm），整批是一个撤销步骤（ADR-0237）。
    某道失败不影响其余各道，失败的记下来 → [(工序名, 原因)]；取消（ADR-0235）整批撤回"""
    from analysis.common import progress as PG

    todo = ops_in(objs)
    if action not in BATCH:
        raise CamObjError(f"不认识的批量操作 {action!r}")
    if not todo:
        return []
    fails = []
    fn = regenerate if action == "regen" else confirm
    with undoable(todo[0].Document, BATCH[action]):
        for k, op in enumerate(todo):
            PG.tick(k, len(todo), op.Label)
            try:
                with PG.stage(op.Label, k / len(todo), (k + 1) / len(todo)) if PG.active() else contextlib.nullcontext():
                    fn(op)
            except PG.Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 — 记下来继续批量里的下一道
                fails.append((op.Label, str(exc)))
    return fails


@_undo_step("复制工序")
def copy_op(op):
    """复制一道工序（草稿），放在原工序后面"""
    s = setup_of(op)
    c = new_op(s, op.OpKind, index=op.FeatureIndex, tool_id=op.ToolId, tool_n=op.ToolNumber, vc=op.Vc, feed=op.Feed, ap=op.Ap,
               stepover=op.StepOver, reason=op.Reason)
    c.Geometry = op.Geometry
    for k in (BOUNDARY_PROPS + STEEP_SHALLOW_PROPS + SCALLOP_PROPS + PENCIL_PROPS + REST_FINISH_PROPS + ROUGH3D_PROPS + LINK_PROPS
              + PARALLEL_PROPS + ZLEVEL_PROPS + PROJECT_PROPS + ("SlopeFrom", "SlopeTo")):   # 平行精加工（ADR-0263、ADR-0358）、加工边界（ADR-0268）、陡缓分区（ADR-0269）、等残高 + 坡度范围（ADR-0270）、清根（ADR-0271）、残料精加工（ADR-0272）、三维开粗（ADR-0273）跟着复制
        if hasattr(op, k) and hasattr(c, k):
            setattr(c, k, getattr(op, k))
    if hasattr(op, "HoleData"):
        c.HoleData = op.HoleData
    c.Label = op.Label + T("（副本）")
    c.Moves, c.Spindle, c.Check = op.Moves, op.Spindle, "待确认"
    if hasattr(op, "Edits"):
        c.Edits = op.Edits
    g = list(s.Group)
    g.remove(c)
    g.insert(g.index(op) + 1, c)
    s.Group = g
    c.recompute()
    return c


@_undo_step("移动工序")
def move(op, delta: int) -> None:
    """在本装夹里上移（-1）/ 下移（+1）"""
    s = setup_of(op)
    g = list(s.Group)
    i = g.index(op)
    j = max(0, min(len(g) - 1, i + delta))
    g.insert(j, g.pop(i))
    s.Group = g


# ---------------------------------------------------------------- 计算并检查
def _ms(job, tool_rows) -> dict:
    from freecad_addon.core import cam_study as S

    ms = {"tools": {}}
    if job.ToolLibrary:
        ms["tool_library"] = job.ToolLibrary
    lengths = _js(job, "ToolLengths", {})
    lib = _lib(job) if job.Kind == "turn" else None
    for n, tid in tool_rows:
        e = {"tool": tid}
        if tid in lengths:
            e["length_mm"] = float(lengths[tid])
        if lib is not None:                                   # 外圆车刀没写刀杆：按刀片配一把（ADR-0112）
            from analysis.cam import tools as TL
            from assist import cam_process as CP

            try:
                hd = CP.turn_holder(TL.get(lib, tid))
            except Exception:  # noqa: BLE001
                hd = None
            if hd:
                e["holder"] = hd
        ms["tools"][str(n)] = e
    nums = [float(x) for x in (job.Fixture or "").replace("，", ",").split(",") if x.strip()]
    if job.Kind == "turn" and len(nums) == 2:
        ms["chuck"] = {"jaw_len": nums[0], "jaw_d": nums[1]}    # 每次装夹的夹持长度在计算时按没车的部分取
    if job.Kind == "mill":
        ms["work_offset_mm"] = [0.0, 0.0, float(job.WorkOffsetZ)]
        if nums:
            ms["fixtures"] = S.vise_jaws(mill_stock(job), nums[0],      # 夹持, 垫铁高, 钳体高（ADR-0178）
                                         parallel_h=nums[1] if len(nums) > 1 else None, body_h=nums[2] if len(nums) > 2 else None)
    return ms


def build_setup(job) -> dict:
    """加工树 → analysis.cam.run 的设置（工序按树里的顺序与参数）"""
    all_ops = [(s, o) for s in setups(job) for o in ops(s)]
    if not all_ops:
        raise CamObjError("作业里还没有工序：先起草或新建工序")
    if job.Kind == "turn":
        mode = sync_machine(job)
    tool_rows = sorted({(o.ToolNumber, o.ToolId) for _s, o in all_ops if o.ToolId})
    if job.Kind == "turn":
        setup = turn_setup(job)
        if mode["twin"]:
            setup["back_tools"] = _back_tools(job)
        tn = _turn_numbers(job, mode)
        if tn:
            setup["tool_numbers"] = tn
        setup["ops"] = {s.Side: [_turn_spec(job, o, s.Side) for o in ops(s) if o.OpKind not in LIVE_KINDS] for s in setups(job)}
        live = {s.Side: [live_program_op(job, o) for o in ops(s) if o.OpKind in LIVE_KINDS] for s in setups(job)}
        if any(live.values()):
            setup["live_ops"] = {k: v for k, v in live.items() if v}
        for g in setup.get("grooves") or []:
            gop = next((o for _s, o in all_ops if o.OpKind == "groove" and o.FeatureIndex == setup["grooves"].index(g)), None)
            if gop is not None and _turn_cut(job, gop).get("tool_w"):
                g["tool_w"] = _turn_cut(job, gop)["tool_w"]
        # 每次装夹里的槽 / 螺纹在 _turn 里用本装夹的序号：按 gi 换
        from analysis import cam
        from analysis.cam import machines

        ctx = cam.turn_context(setup, machines.get(job.Machine))
        for sc in ctx["sides"]:
            for spec in setup["ops"].get(sc["side"], []):
                if spec["kind"] in FEATURE_KINDS:
                    spec["i"] = _local_index(sc, spec["kind"], spec.pop("gi"))
    else:
        d = _js(job, "PartData", {})
        prog_ops = []
        for _s, o in all_ops:
            mv = _js(o, "Moves", [])
            if not mv:
                raise CamObjError(f"{o.Label} 还没有刀路：右键“重算刀路”")
            from analysis.cam import tools as TL

            t = TL.get(_lib(job), o.ToolId)
            if o.OpKind == "probe":                   # 测头测量（ADR-0245）：程序按测量项写测量循环，不带走刀
                from freecad_addon.fc import cam_fc

                pd = _js(o, "ProbeData", {})
                prog_ops.append({"tool": cam_fc.sim_tool(t, o.ToolNumber), "spindle": {"rpm": 0}, "moves": [], "title": o.Label,
                                 "safe": float(pd.get("safe", 10.0)), "probe": pd.get("items") or []})
                continue
            from freecad_addon.core import cam_study as _S

            cc = TL.cutting_for(t, _S.iso_group(job.Kienzle), TL.operation_for(o.OpKind)) or {}          # 刀具样本的 ap、ae 上限：仿真逐段核对（ADR-0106 Q3b）
            from freecad_addon.fc import cam_fc

            core = ({"core_d": cam_fc.thread_core_d(o.OpKind, float(t["diameter_mm"]), _js(o, "HoleData", {}))}
                    if o.OpKind in ("thread_mill", "thread_ext") else {})   # 螺纹铣刀按齿根圆柱去料（外螺纹刚好扫到大径，ADR-0294）
            prog_ops.append({**({"ae_set": (o.StepOver or 0.2) * float(t["diameter_mm"])} if o.OpKind == "adaptive" else {}),
                             "tool": {**cam_fc.sim_tool(t, o.ToolNumber), **core,
                                      **({"ap_max": cc["ap_max_mm"]} if "ap_max_mm" in cc else {}),
                                      **({"ae_max": cc["ae_max_mm"]} if "ae_max_mm" in cc else {}),
                                      **({"ref_ae": cc["ref_ae_mm"]} if "ref_ae_mm" in cc else {}),
                                      **({"flute_len": float(t["flute_length_mm"])} if cc and t.get("flute_length_mm") else {})},
                             "spindle": _js(o, "Spindle", {}), "moves": mv, "title": o.Label,
                             "safe": max((x["z"] for x in mv if x.get("t") == "rapid"), default=5.0),
                             **({"frame": _js(o, "Frame", None)} if getattr(o, "Frame", "") else {}),
                             **({"simul5": True} if o.OpKind in FIVE_KINDS else {}),
                             **({"engrave": True} if _engrave_like(o) else {}),
                             **_wrap_spec(job, o)})
        st = stock_top(job)
        ms_ = mill_stock(job)
        stock = {**ms_, "top": st, "height": float(ms_["height"]) + st}
        from analysis.cam import wcs as _wcs

        wt = _wcs.describe(d.get("wcs"))
        if wt:                                        # 程序单、工艺卡的工件零点写上设定（ADR-0332）
            stock["wcs_text"] = wt
        if stock_model(job) is not None:              # 毛坯模型：仿真的初始高度图按它的顶面（ADR-0286）
            stock["top_triangles"] = _part_triangles(stock_model(job), float(d.get("z_top", 0.0)))
        setup = {"mode": "program", "machine": job.Machine, "item": job.Item, "stock": stock,
                 "program": {"number": 6001, "title": f"{job.Item} 铣削", "ops": prog_ops, "generator": "FreeCAD CAM"},
                 "target_triangles": _part_triangles(job.Model.Shape, float(d.get("z_top", 0.0)))}
        if job.Kienzle:
            setup["kienzle"] = job.Kienzle
        if d.get("flip_of"):                          # 翻面作业（ADR-0333）：毛坯按第一次装夹铣完算，逐条确认
            setup["flip_of"] = d["flip_of"]
        if d.get("stock_from"):                       # 毛坯取上一作业的加工结果（ADR-0336）
            setup["stock_from"] = d["stock_from"]
        ic = getattr(job, "IndexCenter", None)
        if ic is not None and ic.Length > 1e-9:          # 四轴分度：A 轴线不过工件零点（ADR-0375）
            setup["index_center_mm"] = [float(ic.x), float(ic.y), float(ic.z)]
        if float(getattr(job, "FeedOpt", 0.0) or 0.0) > 0:       # 按去除量优化进给（ADR-0232）
            setup["feed_opt"] = {"max_increase": max(1.0, float(job.FeedOpt))}
        st = station_setup(job)
        if st:
            setup["stations"] = st
    if int(getattr(job, "BatchParts", 0) or 0) > 0:          # 刀具寿命（ADR-0251）
        setup["tool_life"] = {"parts": int(job.BatchParts)}
    setup["machine_sim"] = _ms(job, tool_rows)
    return setup


def station_setup(job) -> dict | None:
    """作业的多工位属性 → analysis.cam 的 stations（ADR-0206）；单件（1 个工位、G54）→ None"""
    n, start = int(getattr(job, "Stations", 1) or 1), int(getattr(job, "StationStart", 1) or 1)
    if n <= 1 and start <= 1:
        return None
    st = {"count": n, "start": start, "order": getattr(job, "StationOrder", "tool") or "tool"}
    raw = (getattr(job, "StationPitch", "") or "").replace("，", ",")
    if raw.strip():
        try:
            v = [float(x) for x in raw.split(",") if x.strip()]
        except ValueError as exc:
            raise CamObjError(f"工位间距要写“X, Y”两个数：{raw!r}") from exc
        if len(v) != 2:
            raise CamObjError(f"工位间距要写“X, Y”两个数：{raw!r}")
        st["pitch_mm"] = [v[0], v[1], 0.0]
    return st


@_undo_step("计算并检查")
def calculate(job) -> dict:
    """计算并检查。全部工序确认后才出正式程序（给数控系统）；还有草稿时只仿真"""
    from analysis import cam
    from freecad_addon.core import cam_study as S

    wcs_check(job)                                # 毛坯改了、工件坐标原点不在设定的角点上：不出程序（ADR-0332）
    setup = build_setup(job)
    drafts = [o.Label for s in setups(job) for o in ops(s) if o.Status != "已确认"]
    if not drafts:
        setup["post"] = job.Post
        try:                                          # 已逐条确认的未知项（P0-3）：写进程序头；没确认完不能保存
            setup["ack_unknowns"] = [t for t in json.loads(getattr(job, "AckUnknowns", "") or "[]") if isinstance(t, str)]
        except ValueError:
            setup["ack_unknowns"] = []
    r = S.run(setup)
    if job.Kind == "turn":
        _check_program_tools(job, r)
    if drafts:
        for p in r["data"]["programs"]:
            p["checks"].append({"line": None, "level": "warn",
                                "text": f"还有 {len(drafts)} 道工序是草稿（{'、'.join(drafts[:4])}{'…' if len(drafts) > 4 else ''}），确认后才出正式程序"})
    pend = S.unconfirmed(r)
    if pend:                                      # P0-3：未知项没逐条确认完，正式程序不交给“保存”；面板里逐条勾选确认后重算
        for p in r["data"]["programs"]:
            if p.get("release"):
                p["checks"].append({"line": None, "level": "warn",
                                    "text": f"正式程序算出来了，但还有 {len(pend)} 项未知项没逐条确认：在检查列表里逐条勾选、点“确认勾选的未知项并重算”后才能保存"})
    progs = {cam.program_filename(job.Item, p): p["release"]["text"]
             for p in r["data"]["programs"] if p.get("release") and not pend}
    job.Programs = json.dumps(progs, ensure_ascii=False)
    if job.Kind == "turn":                        # B 轴车削：每道车削工序 B 转了多少（ADR-0106 C4d）
        for p in r["data"]["programs"]:
            tb = p.get("turn_b_deg") or {}
            for s in setups(job):
                if s.Side != p.get("side"):
                    continue
                for o in ops(s):
                    if not hasattr(o, "BAngle"):
                        o.Proxy.setup(o)
                    o.BAngle = float(tb.get(str(o.ToolNumber), 0.0)) if o.OpKind not in LIVE_KINDS else 0.0
    if job.Kind == "mill" and job.Model is not None:   # 三维比对：加工完的毛坯与零件模型（ADR-0106 Q2 第 6 步）
        _mill_deviation_checks(job, r, progs)
        job.Programs = json.dumps(progs, ensure_ascii=False)
    if not hasattr(job, "Replay"):                # Q1 存的文档没有这个属性
        job.Proxy.setup(job)
    job.Replay = json.dumps([{"title": p.get("title", ""), "side": p.get("side", ""), "gcode": p.get("gcode"),
                              "replay_in": p.get("replay_in"),
                              "checks": [c for c in p["checks"] if c.get("line") is not None]}
                             for p in r["data"]["programs"] if p.get("replay_in")], ensure_ascii=False)
    job.Result = json.dumps({"summary": S.summary(r), "checks": S.checks(r), "unconfirmed": pend,
                             "fingerprints": [(p.get("machine_sim") or {}).get("fingerprint") for p in r["data"]["programs"]]},
                            ensure_ascii=False)
    return r


def replay_input(job, replay_in: dict) -> dict:
    """回放、三维比对的输入：铣削作业选了毛坯模型时，初始毛坯按模型的三角网格（程序坐标，ADR-0321；原来按包围盒的方料，
    圆棒、铸件比对时把模型外的空气当成多留的料）。网格不存进文档，用时现算"""
    sm = stock_model(job) if job.Kind == "mill" else None
    if sm is None or (replay_in or {}).get("kind") != "mill":
        return replay_in
    tris = _part_triangles(sm, float(_js(job, "PartData", {}).get("z_top", 0.0)))
    return {**replay_in, "stock": {**replay_in["stock"], "triangles": tris}}


def _mill_deviation_checks(job, r, progs):
    """铣削程序按回放的 dexel 切一遍，与零件模型比：过切 → 错误、不出正式程序；多留 → 提示"""
    from analysis import cam
    from analysis.cam import machines
    from analysis.cam import replay as R
    from freecad_addon.fc import cam_deviation as CD

    mach = machines.get(job.Machine)
    for p in r["data"]["programs"]:
        if not p.get("replay_in"):
            continue
        rp = R.Replay(p.get("gcode"), mach, replay_input(job, p["replay_in"]))
        extra = CD.checks_for(job, rp, p.get("side", ""), p.get("engrave"))
        p["checks"] += extra
        if any(c["level"] == "error" for c in extra) and p.get("release"):
            progs.pop(cam.program_filename(job.Item, p), None)
            p["release"] = None
            p["checks"].append({"line": None, "level": "error", "text": "三维比对有过切，程序没有输出（改好再算）"})


def unknown_id(text: str) -> str:
    """未知项编号（与正式程序头里的一致）"""
    from analysis import cam

    return cam.unknown_id(text)


@_undo_step("确认未知项")
def acknowledge_unknowns(job, ids) -> None:
    """人逐条确认未知项（ids 是未知项编号 U…，见 analysis.cam.unknown_id；也认检查原文）；改了参数后检查文字变了编号就变，要重新确认"""
    if not hasattr(job, "AckUnknowns"):
        job.Proxy.setup(job)
    job.AckUnknowns = json.dumps(sorted({t for t in ids if isinstance(t, str)}), ensure_ascii=False)


def _param_src(o, p) -> dict:
    """每个数的出处：起草时记下的值没变就是起草时的出处，变了是人改的（ADR-0163 第 2 节）；起草时没记的不印"""
    rec = _js(o, "ParamSrc", {}) if getattr(o, "ParamSrc", "") else {}
    prop = {"vc": "vc", "f": "feed", "fz": "feed", "ap": "ap", "stepover": "stepover"}
    out = {}
    for k, v in p.items():
        r = rec.get(prop.get(k))
        if r:
            out[k] = r[1] if abs(float(r[0]) - float(v)) <= 1e-9 else "human"
    return out


def confirmed_text(all_ops) -> str:
    """工艺卡“确认”栏：确认人与时间；有没确认的工序写几道"""
    who = {}
    left = 0
    for o in all_ops:
        if o.Status == "已确认" and getattr(o, "ConfirmedBy", ""):
            who[o.ConfirmedBy] = max(who.get(o.ConfirmedBy, ""), getattr(o, "ConfirmedAt", "") or "")
        else:
            left += 1
    parts = [f"{k} {v}".strip() for k, v in sorted(who.items())]
    if left:
        parts.append(f"{left} 道工序未确认（或确认时没记名）")
    return "；".join(parts) or "未确认"


def card_doc(job) -> dict:
    """工艺卡要的草稿结构（assist.cam_card）：工序表按加工树现在的工序、刀具和参数"""
    from freecad_addon.core import cam_study as S

    rows = []
    n = 0
    for s in setups(job):
        for o in ops(s):
            n += 1
            p = {"vc": o.Vc}
            turn = job.Kind == "turn" and o.OpKind not in LIVE_KINDS
            if o.OpKind != "thread":
                p["f" if (turn or o.OpKind == "drill") else "fz"] = o.Feed
            if o.Ap > 0:
                p["ap"] = o.Ap
            if o.OpKind in LIVE_KINDS:
                rid = f"{o.OpKind}{n}"
            elif job.Kind == "turn":
                rid = f"{o.OpKind}{o.FeatureIndex + 1}" if o.OpKind in FEATURE_KINDS else o.OpKind
            else:
                rid = f"f{o.ToolNumber}"
            row = {"id": rid, "title": o.Label, "tool": o.ToolId, "tool_name": "", "params": p,
                   "status": "pass" if o.Check == "在样本范围内" else "unknown", "reason": o.Reason, "src": _param_src(o, p)}
            if (_js(o, "ParamSrc", {}) if getattr(o, "ParamSrc", "") else {}).get("reason", [None])[0] == o.Reason and o.Reason:
                row["reason_by"] = "ai"
            cert = _js(o, "Cert", None) if getattr(o, "Cert", "") else None
            if cert:
                row["cert"] = cert
            rows.append(row)
    info = _js(job, "DraftInfo", {}) if getattr(job, "DraftInfo", "") else {}
    setup = build_setup(job)
    setup.pop("target_triangles", None)            # 零件、毛坯模型的三角网格只给仿真比对用，不进工艺卡（是数组，写不进出处账，平缝机卡点 ⑦）
    if isinstance(setup.get("stock"), dict):
        setup["stock"] = {k: v for k, v in setup["stock"].items() if k != "top_triangles"}
    out = {"setup": setup, "card": rows, "notes": [], "by": info.get("by") or "起草者没记录（旧文档）",
           "source_kind": info.get("source_kind"), "explanation": info.get("explanation") or "", "ai": info.get("ai"),
           "confirmed": confirmed_text([o for s in setups(job) for o in ops(s)]), "iso_group": S.iso_group(job.Kienzle)}
    if job.Kind == "mill" and job.Model is not None:   # 零件图、装夹图里的零件外形（ADR-0106 Q6a）：程序 Z0 在零件顶面
        from freecad_addon.fc import cam_figures_fc as FF

        shape = job.Model.Shape
        out["figures"] = {"part_views": FF.part_views(shape, -cam_fc_exact_top(shape))}
    return out


def quality_plan(job, result: dict) -> tuple[list[dict], dict, list[str]]:
    """加工树 → 质量工序表的组包输入（ADR-0265 65b）：每个程序一道工序，工步 = 树里的工序（刀号、名称、人写的特征），
    特性对应取作业的 QualityChars。返回 (plan, chars, 解析错误)。车：按装夹的端（Side）分程序；铣：所有工序一个程序。"""
    from analysis.cam import quality_link as Q

    progs = (result.get("data") or {}).get("programs") or []
    nos = [x.strip() for x in str(getattr(job, "QualityOps", "") or "").replace("，", ",").split(",")]
    plan = []
    for k, p in enumerate(progs):
        side = p.get("side")
        objs = [o for s in setups(job) if not side or getattr(s, "Side", None) == side for o in ops(s)]
        plan.append({"operation": nos[k] if k < len(nos) else "", "name": p.get("title", ""),
                     "steps": [{"tool": int(o.ToolNumber), "content": o.Label,
                                "features": Q.names(getattr(o, "QualityFeatures", ""))} for o in objs]})
    chars, errs = Q.parse_chars("\n".join(getattr(job, "QualityChars", None) or []))
    return plan, chars, errs


def tool_ids(job) -> dict[str, str]:
    """T号 → 刀具 id（加工树里各工序选的刀；同一个号选了不同的刀时记成“a / b”，换刀照样比得出来）"""
    out: dict[str, list[str]] = {}
    for s in setups(job):
        for o in ops(s):
            out.setdefault(f"T{int(o.ToolNumber)}", [])
            if o.ToolId and o.ToolId not in out[f"T{int(o.ToolNumber)}"]:
                out[f"T{int(o.ToolNumber)}"].append(o.ToolId)
    return {t: " / ".join(v) for t, v in out.items()}


def offset_context(job, result: dict, k: int, tool_no: int, register: str, axis: str, meas_mode: str,
                   feature: str | None = None, side: str | None = None) -> dict:
    """刀补提议的检查上下文（govern.check，ADR-0163 第 6 节）：第 k 个程序、T 号 tool_no。
    依据是企业目录里这台机床的加工记录（cam-record/1）；刃口取这把刀最近一条记录的刃口。
    企业没配的（显著性系数、单步与累计上限、过程标准差、当前累计值）不填：对应几条报未知，由人带理由判。
    程序全文给第 1 条查寄存器用上没有；side（outer / inner）给第 4 条定方向，没选就不填（ADR-0282）。"""
    from analysis.cam import fixture as FX
    from analysis.cam import postproc
    from analysis.cam import record as RC

    rel = (((result.get("data") or {}).get("programs") or [])[k]).get("release") or {}
    tid = tool_ids(job).get(f"T{int(tool_no)}", "")
    recs = _records(job)
    mine = [r for r in recs if RC.get(r, "tool.id") == tid]
    if axis == "X" and job.Kind == "turn":
        mode = FX.lathe_x_wear_of(job.Machine)
    else:
        mode = "radius"                               # 铣刀半径补偿 D、长度补偿 Z、车床 Z：单边量
    return {"records": {r["id"]: r for r in recs}, "program_sha256": postproc.program_sha256(rel.get("text") or ""),
            "tool_id": tid, "machine_id": job.Machine, "edge": RC.get(mine[-1], "tool.edge") if mine else None,
            "registers": {register: {"axis": axis, "mode": mode}}, "meas_mode": meas_mode, "feature": feature,
            "program_text": rel.get("text") or None, **({"feature_side": side} if side in ("outer", "inner") else {}),
            "basis_ids": [r["id"] for r in mine if RC.get(r, "program.sha256") == postproc.program_sha256(rel.get("text") or "")][-10:]}
