"""装配体多体动力学的文档对象（问渠 CAD 0.7.2，对标 Adams 模型树 1.19）：弹簧、力、测量、接触和仿真设置存进 FCStd。

    问渠动力学：<装配体>          WqMbdStudy（组）：分析设置、重力、驱动、传动效率
      ├─ 弹簧 spring1             WqMbdElement：两个零件 + 零件上的点（零件坐标），刚度、阻尼、自由长度、预载
      ├─ 力 force1                作用点（零件坐标），方向（地面系），大小（数或函数）
      ├─ 测量 dist1               两点距离（自动带距离变化率 dist1_rate）
      └─ 接触 contact1            两个零件的实体对实体接触（Impact）

点存成零件坐标：零件挪了位置，点跟着零件走。零件链接为空 = 机架（地面），点就是地面坐标。
求解用的 mbd-model/1 条目由 to_elements() 现算；构件 id 按装配体成员名对（mbd_pick.body_of）。
需要 FreeCAD，不需要界面（界面部分只在 ViewObject 存在时挂上）。"""

from __future__ import annotations

import itertools
import json
import math

import FreeCAD as App
import Part

from assist.i18n import tr as T

GROUP = "问渠动力学"
STUDY, ELEMENT = "WqMbdStudy", "WqMbdElement"
KINDS = ["spring_damper", "force", "point_distance", "contact", "joint", "torque", "rotational_spring_damper", "bushing", "field", "beam", "controller",
         "motor", "bearing", "belt", "chain", "cable"]
# Machinery（ADR-0230，细则-0.7.6 第十四节）：只连运动副、没有几何的力元——整条模型条目（除 id、type）存 Params
PARAM_ONLY = ("motor", "belt", "chain")
BEARING_GEOM = ("id", "type", "body_i", "body_j", "point_mm", "axis")
KIND_LABEL = {"spring_damper": "弹簧", "force": "力", "point_distance": "测量", "contact": "接触", "joint": "运动副",
              "torque": "力矩", "rotational_spring_damper": "扭簧", "bushing": "衬套",
              "field": "场力", "beam": "梁", "controller": "控制器", "motor": "电机", "bearing": "轴承", "belt": "皮带", "chain": "链", "cable": "绳索"}
# 0.7.6（对标 Adams 1.4、1.5）：界面里加的运动副——FreeCAD 装配体没有的几种；模型文件里早就有（0.6）
# ADR-0195（0.7.6 第六节）：方向一致 orientation——不要轴；ADR-0198（第八节）：恒速副 constant_velocity——两根轴是两根传动轴
JOINT_TYPES = ["universal", "constant_velocity", "planar", "point_on_plane", "point_on_line", "parallel_axes", "perpendicular_axes",
               "orientation"]
JOINT_LABEL = {"universal": "万向副", "planar": "平面副", "point_on_plane": "点在面上", "point_on_line": "点在线上",
               "parallel_axes": "轴平行", "perpendicular_axes": "轴垂直", "orientation": "方向一致", "constant_velocity": "恒速副"}
TWO_AXES = ("universal", "perpendicular_axes", "constant_velocity")   # 这三种要 axis_i、axis_j；方向一致不要轴；其余要 axis
NO_AXIS = ("orientation",)
FIELDS = {"spring_damper": ("PartI", "PointI", "PartJ", "PointJ", "Stiffness", "Damping", "FreeLength", "Preload"),
          "force": ("PartI", "PointI", "Direction", "Magnitude", "BodyFixed", "RefPart"),
          "torque": ("PartI", "PointI", "Direction", "Magnitude", "BodyFixed", "RefPart"),
          "rotational_spring_damper": ("PartI", "PointI", "PartJ", "AxisI", "RotStiffness", "RotDamping", "FreeAngle", "RotPreload"),
          "bushing": ("PartI", "PointI", "PartJ", "BushK", "BushC", "BushKr", "BushCr", "BushF0", "BushT0"),
          "field": ("PartI", "PointI", "PartJ", "Params"),
          "beam": ("PartI", "PointI", "PartJ", "PointJ", "AxisI", "Params"),
          "controller": ("Params",),
          "motor": ("Params",),
          "belt": ("Params",),
          "chain": ("Params",),
          "cable": ("Params",),
          "bearing": ("PartI", "PointI", "PartJ", "AxisI", "Params"),
          "point_distance": ("PartI", "PointI", "PartJ", "PointJ"),
          "contact": ("PartI", "PartJ", "Stiffness", "Exponent", "Damping", "Penetration", "Friction"),
          "joint": ("JointType", "PartI", "PointI", "PartJ", "AxisI", "AxisJ")}
ALL_FIELDS = sorted({f for v in FIELDS.values() for f in v})


def _add(obj, typ, name, doc, value=None, hidden=False):
    if not hasattr(obj, name):
        obj.addProperty(typ, name, T(GROUP), T(doc))     # 分组名、说明按界面语言（0.7.4：英文界面原来显示中文分组名）
        if value is not None:
            setattr(obj, name, value)
        if hidden:
            obj.setEditorMode(name, 2)


def _js(obj, name, default):
    try:
        v = json.loads(getattr(obj, name) or "null")
    except ValueError:
        return default
    return default if v is None else v


class StudyProxy:
    Type = STUDY

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        _add(obj, "App::PropertyLinkGlobal", "Assembly", "这套设置属于哪个装配体")
        _add(obj, "App::PropertyString", "AnalysisType", "分析类型：kinematic dynamic static static_then_dynamic linear static_then_linear",
             "dynamic")
        _add(obj, "App::PropertyFloat", "EndTime", "分析时长 s", 1.0)
        _add(obj, "App::PropertyInteger", "OutputSteps", "输出点数", 200)
        _add(obj, "App::PropertyString", "Integrator", "积分器（auto = 自动挑）", "auto")
        # 求解器设置（问渠 CAD 0.7.3 第 2.3 行，对标 Adams 的 INTEGRATOR）：0 = 用缺省
        _add(obj, "App::PropertyFloat", "RelTol", "相对误差 rtol（0 = 缺省）", 0.0)
        _add(obj, "App::PropertyFloat", "AbsTol", "绝对误差 atol（0 = 缺省）", 0.0)
        _add(obj, "App::PropertyFloat", "MaxStep", "最大步长 s（0 = 不限，ADR-0171）", 0.0)
        _add(obj, "App::PropertyString", "HhtAlpha", "HHT 的 α（−1/3 ~ 0；空 = 缺省 −0.1，ADR-0098）", "")
        _add(obj, "App::PropertyString", "GravityDirection", "重力方向：-z -y +y -x +x +z none", "-z")
        _add(obj, "App::PropertyFloat", "Gravity", "重力大小 m/s²", 9.80665)
        _add(obj, "App::PropertyString", "Drives", "驱动（JSON 列表：joint、kind、value）", "[]", hidden=True)
        _add(obj, "App::PropertyString", "Couplers", "传动效率（JSON：传动比约束 id → 设置）", "{}", hidden=True)
        # 运动副摩擦（0.7.6，对标 Adams 1.7）：{运动副 id: 模型文件 joints[].friction}
        _add(obj, "App::PropertyString", "Frictions", "运动副摩擦（JSON：运动副 id → 摩擦设置）", "{}", hidden=True)
        # 多次计算结果（问渠 CAD 0.7.4，对标 Adams 3.9）：gzip 的 JSON，随文档存（FCStd 里的一个文件）
        _add(obj, "App::PropertyFileIncluded", "Runs", "历次计算结果（曲线，gzip JSON）", hidden=True)
        # 轨迹线（0.7.4，对标 Adams 3.4）：[{id, part 或 marker, local（零件坐标 mm）}]
        _add(obj, "App::PropertyString", "Traces", "轨迹线（JSON）", "[]", hidden=True)
        # 导入的曲线（0.7.6，对标 Adams 1.16 样条 / 数据表）：mbd-model/1 的 splines 条目，函数里写 SPLINE(id, x)
        _add(obj, "App::PropertyString", "Curves", "导入的曲线（JSON：mbd-model/1 的 splines）", "[]", hidden=True)
        _add(obj, "App::PropertyString", "CurvePages", "曲线页和曲线窗口（JSON：pages、windows，对标 Adams 3.7）", "{}", hidden=True)

    def onDocumentRestored(self, obj):
        self.setup(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ElementProxy:
    Type = ELEMENT

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def setup(self, obj):
        _add(obj, "App::PropertyString", "ElementId", "id（函数里引用测量量用这个名字）")
        _add(obj, "App::PropertyEnumeration", "ElementType", "类型")
        if not obj.getEnumerationsOfProperty("ElementType"):
            obj.ElementType = KINDS
        _add(obj, "App::PropertyBool", "Active", "参加计算（不勾 = 停用，留在模型里）", True)
        _add(obj, "App::PropertyLinkGlobal", "PartI", "零件 i（空 = 机架）")
        _add(obj, "App::PropertyVector", "PointI", "点 i（零件 i 的坐标，mm；零件为空时是地面坐标）")
        _add(obj, "App::PropertyLinkGlobal", "PartJ", "零件 j（空 = 机架）")
        _add(obj, "App::PropertyVector", "PointJ", "点 j（零件 j 的坐标，mm）")
        _add(obj, "App::PropertyFloat", "Stiffness", "弹簧刚度 N/mm；接触刚度 N/mm^指数", 0.0)
        _add(obj, "App::PropertyFloat", "Damping", "弹簧阻尼 N·s/mm；接触最大阻尼 N·s/mm", 0.0)
        _add(obj, "App::PropertyFloat", "FreeLength", "弹簧自由长度 mm", 0.0)
        _add(obj, "App::PropertyFloat", "Preload", "弹簧预载 N", 0.0)
        _add(obj, "App::PropertyVector", "Direction", "力的方向（地面系，单位向量）", App.Vector(0, 0, -1))
        _add(obj, "App::PropertyString", "Magnitude", "力的大小 N：数或函数（STEP、sin…，可用 time 和测量量）", "0")
        # 0.7.6（对标 Adams 1.10）：力 / 力矩的方向随零件转（模型文件 frame = body）；力矩的大小 N·m、方向是转轴
        _add(obj, "App::PropertyBool", "BodyFixed", "方向随零件转（不勾 = 地面系里方向不变）", False)
        # ADR-0204（对标 Adams 力的参考坐标系）：方向跟着这个零件转（空 = 按 BodyFixed）
        _add(obj, "App::PropertyLinkGlobal", "RefPart", "力的方向跟着这个零件转（空 = 按“方向随零件转”）")
        # 扭簧（0.7.6，对标 Adams 1.11）：绕轴（AxisI，零件 i 坐标）、中心 PointI 只用来画盘簧
        _add(obj, "App::PropertyFloat", "RotStiffness", "扭簧刚度 N·m/°", 0.0)
        _add(obj, "App::PropertyFloat", "RotDamping", "扭转阻尼 N·m·s/°", 0.0)
        _add(obj, "App::PropertyFloat", "FreeAngle", "自由角 °（零件 j 相对 i 转到这个角时扭簧不出力）", 0.0)
        _add(obj, "App::PropertyFloat", "RotPreload", "预载力矩 N·m", 0.0)
        # 衬套（0.7.6，对标 Adams 1.12）：两零件在一点（PointI）之间六个方向的弹簧阻尼，分量沿地面坐标轴（装配好时）
        _add(obj, "App::PropertyVector", "BushK", "衬套平移刚度 x y z，N/mm", App.Vector(0, 0, 0))
        _add(obj, "App::PropertyVector", "BushC", "衬套平移阻尼 x y z，N·s/mm", App.Vector(0, 0, 0))
        _add(obj, "App::PropertyVector", "BushKr", "衬套转动刚度 x y z，N·m/°", App.Vector(0, 0, 0))
        _add(obj, "App::PropertyVector", "BushCr", "衬套转动阻尼 x y z，N·m·s/°", App.Vector(0, 0, 0))
        _add(obj, "App::PropertyVector", "BushF0", "衬套预载力 x y z，N", App.Vector(0, 0, 0))
        _add(obj, "App::PropertyVector", "BushT0", "衬套预载力矩 x y z，N·m", App.Vector(0, 0, 0))
        # 场力、梁（ADR-0221，对标 Adams 1.12 FIELD、BEAM）：矩阵、材料、截面存成 JSON
        _add(obj, "App::PropertyString", "Params", "场力的矩阵、梁的材料和截面（JSON）", "{}", hidden=True)
        _add(obj, "App::PropertyFloat", "Exponent", "接触力指数", 2.2)
        _add(obj, "App::PropertyFloat", "Penetration", "接触阻尼加满的穿透深度 mm", 0.1)
        _add(obj, "App::PropertyFloat", "Friction", "接触摩擦系数（0 = 不计）", 0.0)
        # 挂在标记点上（0.7.4，对标 Adams Marker）：有标记点时点 i / j 就是标记点的原点，标记点挪了跟着挪
        _add(obj, "App::PropertyLinkGlobal", "MarkerI", "点 i 挂在哪个标记点上（空 = 用零件 i 和点 i）")
        _add(obj, "App::PropertyLinkGlobal", "MarkerJ", "点 j 挂在哪个标记点上（空 = 用零件 j 和点 j）")
        # 运动副（0.7.6）：中心点用 PointI（零件 i 坐标）；轴存成各自零件坐标里的方向
        _add(obj, "App::PropertyEnumeration", "JointType", "运动副类型")
        if not obj.getEnumerationsOfProperty("JointType"):
            obj.JointType = JOINT_TYPES
        _add(obj, "App::PropertyVector", "AxisI", "轴（零件 i 坐标）：平面副、点在面上是法向；点在线上是直线方向；"
             "轴平行是轴向；万向副、轴垂直是零件 i 上的那根轴", App.Vector(0, 0, 1))
        _add(obj, "App::PropertyVector", "AxisJ", "万向副、轴垂直：零件 j 上的那根轴（零件 j 坐标，和轴 i 垂直）",
             App.Vector(1, 0, 0))
        obj.setEditorMode("ElementType", 1)
        self.show_fields(obj)

    @staticmethod
    def show_fields(obj):
        """属性栏只显示这一类用得到的参数（对标 Adams：弹簧对话框没有力的方向）"""
        keep = FIELDS.get(obj.ElementType, ())
        for f in ALL_FIELDS:
            if hasattr(obj, f):
                obj.setEditorMode(f, 0 if f in keep else 2)

    def onChanged(self, obj, prop):
        if prop == "ElementType" and hasattr(obj, "Friction"):
            self.show_fields(obj)

    def onDocumentRestored(self, obj):
        self.setup(obj)

    def execute(self, obj):
        obj.Shape = element_shape(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class _VP:
    icon = "wq-mbd.svg"

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        from pathlib import Path

        p = Path(__file__).resolve().parents[1] / "gui" / "icons" / self.icon
        return str(p) if p.is_file() else ""

    def dumps(self):
        return None

    def loads(self, state):
        return None


class StudyVP(_VP):
    def claimChildren(self):
        return list(getattr(self.Object, "Group", []) or [])

    def doubleClicked(self, vobj):
        try:
            import FreeCADGui as Gui

            Gui.runCommand("FAP_MbdAssembly")
        except Exception:  # noqa: BLE001 — 没注册命令（测试里）就什么也不做
            return False
        return True


class ElementVP(_VP):
    def attach(self, vobj):
        super().attach(vobj)
        colors = {"spring_damper": (0.10, 0.65, 0.25), "force": (0.15, 0.35, 0.95), "point_distance": (0.55, 0.55, 0.55),
                  "contact": (0.90, 0.45, 0.10), "joint": (0.55, 0.20, 0.75), "torque": (0.15, 0.35, 0.95),
                  "rotational_spring_damper": (0.10, 0.65, 0.25), "bushing": (0.80, 0.55, 0.10),
                  "field": (0.80, 0.30, 0.10), "beam": (0.25, 0.45, 0.65)}
        try:
            vobj.LineColor = colors.get(vobj.Object.ElementType, (0.3, 0.3, 0.3))
            vobj.PointColor = vobj.LineColor
            vobj.LineWidth = 3.0 if vobj.Object.ElementType != "point_distance" else 1.5
        except Exception:  # noqa: BLE001, S110 — 打开旧文件时属性还没齐，用缺省颜色
            pass

    def getIcon(self):
        self.icon = {"spring_damper": "wq-mbd-spring.svg", "force": "wq-mbd-force.svg",
                     "point_distance": "wq-mbd-measure.svg", "contact": "wq-mbd-contact.svg",
                     "joint": "wq-mbd-joint.svg", "torque": "wq-mbd-torque.svg",
                     "rotational_spring_damper": "wq-mbd-torsion.svg", "bushing": "wq-mbd-bushing.svg",
                     "field": "wq-mbd-bushing.svg", "beam": "wq-mbd-spring.svg"}.get(
            getattr(self.Object, "ElementType", ""), "wq-mbd.svg")
        return super().getIcon()

    def doubleClicked(self, vobj):
        from freecad_addon.gui import mbd_elements as ME

        return ME.edit_object(vobj.Object)


def _attach(obj, vp):
    if getattr(obj, "ViewObject", None) is not None:
        vp(obj.ViewObject)


def is_study(o) -> bool:
    return getattr(getattr(o, "Proxy", None), "Type", "") == STUDY


def is_element(o) -> bool:
    return getattr(getattr(o, "Proxy", None), "Type", "") == ELEMENT


# ---------------------------------------------------------------- 找、建
def find_study(assembly):
    if assembly is None:
        return None
    return next((o for o in assembly.Document.Objects if is_study(o) and o.Assembly == assembly), None)


def get_study(assembly, create=True):
    s = find_study(assembly)
    if s is None and create:
        s = assembly.Document.addObject("App::DocumentObjectGroupPython", STUDY)
        StudyProxy(s)
        _attach(s, StudyVP)
        s.Assembly = assembly
        s.Label = T("问渠动力学：{}").format(assembly.Label)        # 名字按界面语言起（存进文档后就是用户数据）
    return s


def elements(study) -> list:
    return [o for o in (study.Group if study is not None else []) if is_element(o)]


def _global(part, local):
    return part.getGlobalPlacement().multVec(local) if part is not None else App.Vector(local)


def _local(part, point):
    p = App.Vector(*point)
    return part.getGlobalPlacement().inverse().multVec(p) if part is not None else p


def _local_dir(part, d):
    v = App.Vector(*d)
    if v.Length < 1e-12:
        raise ValueError(T("轴的方向不能是零向量"))
    v.normalize()
    return part.getGlobalPlacement().Rotation.inverted().multVec(v) if part is not None else v


def _global_dir(part, d):
    v = App.Vector(d)
    return part.getGlobalPlacement().Rotation.multVec(v) if part is not None else v


def joint_axes(obj):
    """运动副元素 → (中心点, 轴 i, 轴 j) 地面坐标（零件现在的位置）；不用的轴给 None"""
    center = _global(obj.PartI, obj.PointI)
    ai = _global_dir(obj.PartI, obj.AxisI)
    aj = _global_dir(obj.PartJ, obj.AxisJ) if obj.JointType in TWO_AXES else None
    return center, ai, aj


def joint_symbol(jtype, p, ai, aj, s):
    """运动副的三维符号（对标 Adams 的运动副图标）→ [(哪一侧 "i"/"j", 折线点列)]，地面坐标。
    s：符号大小 mm。i 侧画在零件 i 上、j 侧画在零件 j 上，动画时各自跟着零件走"""
    p = App.Vector(*p)
    ai = App.Vector(*ai)
    ai.normalize()

    def perp(a):
        u = a.cross(App.Vector(0, 0, 1) if abs(a.z) < 0.9 else App.Vector(1, 0, 0))
        u.normalize()
        return u, a.cross(u)

    def square(c, n, r):
        u, v = perp(n)
        return [c + u * r + v * r, c - u * r + v * r, c - u * r - v * r, c + u * r - v * r, c + u * r + v * r]

    def cross(c, n, r):
        u, v = perp(n)
        return [[c - u * r, c + u * r], [c - v * r, c + v * r]]

    if jtype == "universal":                              # 十字轴：i 侧一根、j 侧一根，再各带一个小叉
        aj = App.Vector(*aj)
        aj.normalize()
        return [("i", [p - ai * s, p + ai * s]), ("j", [p - aj * s, p + aj * s]),
                ("i", square(p, ai.cross(aj), 0.25 * s)), ("j", square(p, ai.cross(aj), 0.25 * s))]
    if jtype == "planar":                                 # 两块平板贴合：i 侧大方框，j 侧小方框 + 法向短线
        return [("i", square(p, ai, s)), ("j", square(p + ai * (0.05 * s), ai, 0.6 * s)),
                ("j", [p, p + ai * (0.6 * s)])]
    if jtype == "point_on_plane":                         # 面（i 侧方框）+ 点（j 侧小叉）
        return [("i", square(p, ai, s))] + [("j", seg) for seg in cross(p, ai, 0.3 * s)]
    if jtype == "point_on_line":                          # 直线（i 侧）+ 点（j 侧小叉）
        return [("i", [p - ai * (1.5 * s), p + ai * (1.5 * s)])] + [("j", seg) for seg in cross(p, ai, 0.3 * s)]
    if jtype == "parallel_axes":                          # 两根平行线：i、j 各一根
        u, _ = perp(ai)
        return [("i", [p - ai * s, p + ai * s]), ("j", [p + u * (0.3 * s) - ai * s, p + u * (0.3 * s) + ai * s])]
    if jtype == "orientation":                            # 两组坐标轴（i 侧长、j 侧短），始终同向（ADR-0195）
        ex, ey, ez = App.Vector(1, 0, 0), App.Vector(0, 1, 0), App.Vector(0, 0, 1)
        q = p + (ex + ey + ez) * (0.15 * s)
        return [("i", [p, p + e * s]) for e in (ex, ey, ez)] + [("j", [q, q + e * (0.6 * s)]) for e in (ex, ey, ez)]
    if jtype == "constant_velocity":                      # 两根传动轴（i 侧向后、j 侧向前）交在一个球上（ADR-0198）
        aj = App.Vector(*aj)
        aj.normalize()
        r = 0.25 * s
        ring = lambda u, v: [p + (u * math.cos(t) + v * math.sin(t)) * r for t in (k * math.pi / 8 for k in range(17))]
        u, v = perp(ai)
        return [("i", [p - ai * r, p - ai * (1.5 * s)]), ("j", [p + aj * r, p + aj * (1.5 * s)]),
                ("i", ring(u, v)), ("j", ring(u, ai)), ("j", ring(v, ai))]
    if jtype == "perpendicular_axes":
        aj = App.Vector(*aj)
        aj.normalize()
        return [("i", [p - ai * s, p + ai * s]), ("j", [p - aj * s, p + aj * s])]
    return []


BUSHING_KEYS = (("BushK", "stiffness_n_per_mm"), ("BushC", "damping_n_s_per_mm"), ("BushKr", "rot_stiffness_n_m_per_deg"),
                ("BushCr", "rot_damping_n_m_s_per_deg"), ("BushF0", "preload_n"), ("BushT0", "preload_n_m"))
BUSHING_CIRCLE = 24
FIELD_KEYS = ("stiffness_matrix", "damping_matrix", "preload", "reference")
BEAM_GEOM = ("id", "type", "body_i", "body_j", "point_i_mm", "point_j_mm", "y_axis")
# 模型文件 beam 的字段（schema）；截面尺寸 section 只用来求应力（ADR-0221）
BEAM_MODEL_KEYS = ("youngs_modulus_mpa", "shear_modulus_mpa", "area_mm2", "ixx_mm4", "iyy_mm4", "izz_mm4", "damping_ratio",
                   "shear_area_ratio_y", "shear_area_ratio_z", "section", "source")


def bushing_symbol(p, s):
    """衬套的三维符号（0.7.6，对标 Adams 衬套图标）：轴沿 z、半径 s、高 1.6s 的小圆柱线框 → [折线点列]（上下两圈 + 四根母线）"""
    p = App.Vector(*p)
    h = 0.8 * s

    def ring(z):
        return [p + App.Vector(s * math.cos(2 * math.pi * k / BUSHING_CIRCLE), s * math.sin(2 * math.pi * k / BUSHING_CIRCLE), z)
                for k in range(BUSHING_CIRCLE + 1)]

    lines = [[p + App.Vector(s * math.cos(a), s * math.sin(a), -h), p + App.Vector(s * math.cos(a), s * math.sin(a), h)]
             for a in (0, math.pi / 2, math.pi, 1.5 * math.pi)]
    return [ring(-h), ring(h)] + lines


SPIRAL_PTS, SPIRAL_TURNS = 120, 3.0


def torsion_spiral(c, axis, s, phi=0.0, ref=None):
    """扭簧的盘簧（0.7.6，对标 Adams 1.11 的扭簧图形）→ 平面螺线点列（SPIRAL_PTS 个，地面坐标）：垂直于轴、
    半径从 0.25s 到 s，内端沿 ref（零件 i 上的参考方向）；phi（rad）是零件 j 相对 i 的转角：外端跟着转，
    正转（右手定则）圈数加多、绕紧，反转放松"""
    c = App.Vector(*c)
    a = App.Vector(*axis)
    a.normalize()
    if ref is None:
        u = a.cross(App.Vector(0, 0, 1) if abs(a.z) < 0.9 else App.Vector(1, 0, 0))
    else:
        u = App.Vector(*ref)
        u = u - a * u.dot(a)
    u.normalize()
    v = a.cross(u)
    total = 2 * math.pi * SPIRAL_TURNS + phi
    out = []
    for k in range(SPIRAL_PTS):
        t = k / (SPIRAL_PTS - 1)
        r = s * (0.25 + 0.75 * t)
        th = total * t
        out.append(c + u * (r * math.cos(th)) + v * (r * math.sin(th)))
    return out


FRICTION_ARC_PTS = 40                                     # 弧线点数；箭头再加 4 点，共 FRICTION_PTS
FRICTION_PTS = FRICTION_ARC_PTS + 4


def friction_arrow(jtype, c, axis, value, vmax, s):
    """运动副摩擦的三维箭头（0.7.6，对标 Adams 1.7）→ 折线点列（固定 FRICTION_PTS 个点，地面坐标）。
    转动副：绕轴的弧形箭头，半径 s，张角 = 300° × |摩擦力矩| / 全程最大，转向按右手定则跟摩擦力矩的正负；
    移动副：沿轴的直箭头，长 2s × |摩擦力| / 全程最大。摩擦为 0 时所有点收在中心（看不见）"""
    c = App.Vector(*c)
    a = App.Vector(*axis)
    a.normalize()
    frac = min(1.0, abs(value) / vmax) if vmax > 0 else 0.0
    if frac < 1e-6:
        return [c] * FRICTION_PTS
    sg = 1.0 if value > 0 else -1.0
    u = a.cross(App.Vector(0, 0, 1) if abs(a.z) < 0.9 else App.Vector(1, 0, 0))
    u.normalize()
    v = a.cross(u)
    if jtype == "revolute":
        sweep = math.radians(300.0) * frac
        pts = [c + u * (s * math.cos(sg * sweep * k / (FRICTION_ARC_PTS - 1)))
               + v * (s * math.sin(sg * sweep * k / (FRICTION_ARC_PTS - 1))) for k in range(FRICTION_ARC_PTS)]
        tip = pts[-1]
        th = sg * sweep
        d = (u * -math.sin(th) + v * math.cos(th)) * sg               # 弧在末端的切向（转向）
        r = c + u * (s * math.cos(th)) + v * (s * math.sin(th)) - c    # 径向
        r.normalize()
        h = 0.3 * s
        return pts + [tip - d * h + r * (0.5 * h), tip, tip - d * h - r * (0.5 * h), tip]
    d = a * sg
    L = 2.0 * s * frac
    tail = c + u * (0.3 * s)
    pts = [tail + d * (L * k / (FRICTION_ARC_PTS - 1)) for k in range(FRICTION_ARC_PTS)]
    tip, h = pts[-1], max(0.25 * L, 0.1 * s)
    return pts + [tip - d * h + u * (0.4 * h), tip, tip - d * h - u * (0.4 * h), tip]


def _end(obj, side):
    """元素的一端 → (零件, 地面坐标的点)；挂在标记点上就用标记点的零件和原点"""
    from freecad_addon.fc import mbd_markers as MM

    m = getattr(obj, "Marker" + side, None)
    if m is not None:
        return m.Part, MM.origin(m)
    part = getattr(obj, "Part" + side)
    return part, _global(part, getattr(obj, "Point" + side))


def points(obj):
    """元素 → (点 i, 点 j) 地面坐标（零件现在的位置）"""
    return _end(obj, "I")[1], _end(obj, "J")[1]


def parts(obj):
    return _end(obj, "I")[0], _end(obj, "J")[0]


def _part(assembly, body, model):
    """模型构件 id → 装配体里的零件对象（ground → None）"""
    if body in (None, "ground"):
        return None
    for b in model["bodies"]:
        if b["id"] == body:
            name = b.get("source", "").split("，")[0].removeprefix("FreeCAD ").strip()
            o = assembly.Document.getObject(name)
            if o is not None:
                return o
    raise ValueError(f"模型里没有构件 {body}")


def add_element(study, e: dict, model: dict):
    """mbd-model 条目（对话框、录屏、测试给的，构件用模型 id、点用地面坐标）→ 文档对象"""
    asm = study.Assembly
    if e["type"] == "point_distance_rate":
        return None                                       # 跟着同名的 point_distance 自动出
    if any(o.ElementId == e["id"] for o in elements(study)):
        raise ValueError(f"已经有叫 {e['id']} 的力元或测量")
    doc = study.Document
    o = doc.addObject("Part::FeaturePython", ELEMENT)
    ElementProxy(o)
    o.ElementId, o.ElementType = e["id"], e["type"]
    if e["type"] == "force":
        o.PartI = _part(asm, e["body"], model)
        o.PointI = _local(o.PartI, e["point_mm"])
        if e.get("marker_i"):
            o.MarkerI = doc.getObject(e["marker_i"])
        comps = [e.get(k, 0.0) for k in ("fx_n", "fy_n", "fz_n")]
        mag, d = _split_force(comps)
        o.Direction, o.Magnitude = App.Vector(*d), mag
        o.BodyFixed = e.get("frame") == "body"
        o.RefPart = _ref_part(asm, e, model)
    elif e["type"] == "torque":                          # 0.7.6：力矩（point_mm 只用来画符号，模型文件里没有）
        o.PartI = _part(asm, e["body"], model)
        o.PointI = _local(o.PartI, e.get("point_mm") or next(b["cm_mm"] for b in model["bodies"] if b["id"] == e["body"]))
        comps = [e.get(k, 0.0) for k in ("tx_n_m", "ty_n_m", "tz_n_m")]
        mag, d = _split_force(comps)
        o.Direction, o.Magnitude = App.Vector(*d), mag
        o.BodyFixed = e.get("frame") == "body"
        o.RefPart = _ref_part(asm, e, model)
    elif e["type"] == "bushing":                         # 衬套（0.7.6）：构件用模型 id，点用地面系
        o.PartI, o.PartJ = _part(asm, e["body_i"], model), _part(asm, e["body_j"], model)
        if o.PartI is None and o.PartJ is None:
            raise ValueError(T("衬套两边不能都是机架"))
        o.PointI = _local(o.PartI, e["point_mm"])
        for prop, key in BUSHING_KEYS:
            setattr(o, prop, App.Vector(*e.get(key, [0.0, 0.0, 0.0])))
    elif e["type"] == "field":                           # 场力（ADR-0221）：同衬套，一个点；矩阵等存 Params
        o.PartI, o.PartJ = _part(asm, e["body_i"], model), _part(asm, e["body_j"], model)
        if o.PartI is None and o.PartJ is None:
            raise ValueError(T("场力两边不能都是机架"))
        o.PointI = _local(o.PartI, e["point_mm"])
        o.Params = json.dumps({k: e[k] for k in FIELD_KEYS if k in e})
    elif e["type"] == "beam":                            # 梁（ADR-0221 界面）：两端点、截面 y 轴（零件 i 坐标）、材料截面存 Params
        o.PartI, o.PartJ = _part(asm, e["body_i"], model), _part(asm, e["body_j"], model)
        if o.PartI is None and o.PartJ is None:
            raise ValueError(T("梁两端不能都是机架"))
        o.PointI, o.PointJ = _local(o.PartI, e["point_i_mm"]), _local(o.PartJ, e["point_j_mm"])
        o.AxisI = _local_dir(o.PartI, e["y_axis"])
        o.Params = json.dumps({k: v for k, v in e.items() if k not in BEAM_GEOM})
    elif e["type"] == "bearing" and "joint" not in e:     # 弹性轴承（ADR-0230）：轴承座 i、轴 j、中心点和轴线（i 坐标），其余存 Params
        o.PartI, o.PartJ = _part(asm, e["body_i"], model), _part(asm, e["body_j"], model)
        if o.PartJ is None:
            raise ValueError(T("轴承的轴不能是机架"))
        o.PointI = _local(o.PartI, e["point_mm"])
        o.AxisI = _local_dir(o.PartI, e["axis"])
        o.Params = json.dumps({k: v for k, v in e.items() if k not in BEARING_GEOM}, ensure_ascii=False)
    elif e["type"] == "cable":                           # 绳索（ADR-0230）：各点存成所在零件的局部坐标
        pts = []
        for pt in e["points"]:
            part = _part(asm, pt["body"], model)
            v = _local(part, pt["point_mm"])
            pts.append({"part": part.Name if part is not None else None, "local": [v.x, v.y, v.z]})
        o.Params = json.dumps({**{k: v for k, v in e.items() if k not in ("id", "type", "points")}, "points": pts}, ensure_ascii=False)
    elif e["type"] in PARAM_ONLY or e["type"] == "bearing":     # 电机、装在转动副上的轴承（ADR-0230）：整条存 Params
        o.Params = json.dumps({k: v for k, v in e.items() if k not in ("id", "type")}, ensure_ascii=False)
    elif e["type"] == "controller":                      # 控制器（细则-0.7.6 第十三节 7，对标 Adams Controls）：控制器 + 执行器存 Params
        o.Params = json.dumps({"controller": e["controller"], "actuators": e["actuators"]}, ensure_ascii=False)
    elif e["type"] == "rotational_spring_damper":      # 扭簧（0.7.6）：构件用模型 id；point_mm 只用来画盘簧
        o.PartI, o.PartJ = _part(asm, e["body_i"], model), _part(asm, e["body_j"], model)
        if o.PartI is None and o.PartJ is None:
            raise ValueError(T("扭簧两边不能都是机架"))
        o.PointI = _local(o.PartI, e.get("point_mm") or [0.0, 0.0, 0.0])
        o.AxisI = _local_dir(o.PartI, e["axis"])
        o.RotStiffness = float(e["stiffness_n_m_per_deg"])
        o.RotDamping = float(e.get("damping_n_m_s_per_deg", 0.0))
        o.FreeAngle = float(e.get("free_angle_deg", 0.0))
        o.RotPreload = float(e.get("preload_n_m", 0.0))
    elif e["type"] == "joint":                           # 运动副对话框给零件对象名和地面系的点、轴（0.7.6）
        if e["joint_type"] not in JOINT_TYPES:
            raise ValueError(T("不认识的运动副类型 {}").format(e["joint_type"]))
        o.PartI = doc.getObject(e["part_i"]) if e.get("part_i") else None
        o.PartJ = doc.getObject(e["part_j"]) if e.get("part_j") else None
        if o.PartI is None and o.PartJ is None:
            raise ValueError(T("运动副两边不能都是机架"))
        o.JointType = e["joint_type"]
        o.PointI = _local(o.PartI, e["point_mm"])
        o.AxisI = _local_dir(o.PartI, e["axis_i"] if e["joint_type"] in TWO_AXES else e.get("axis") or [0.0, 0.0, 1.0])
        if e["joint_type"] in TWO_AXES:
            o.AxisJ = _local_dir(o.PartJ, e["axis_j"])
    elif e["type"] == "contact":
        o.PartI, o.PartJ = e["part_i"], e["part_j"]          # 接触对话框直接给零件对象（机架零件也行）
        o.Stiffness, o.Exponent = e["stiffness_n_per_mm"], e.get("exponent", 2.2)
        o.Damping, o.Penetration = e.get("damping_n_s_per_mm", 0.0), e.get("penetration_mm", 0.1)
        o.Friction = e.get("friction", 0.0)
    else:
        o.PartI, o.PartJ = _part(asm, e["body_i"], model), _part(asm, e["body_j"], model)
        o.PointI, o.PointJ = _local(o.PartI, e["point_i_mm"]), _local(o.PartJ, e["point_j_mm"])
        for side in ("i", "j"):                              # 挂在标记点上（0.7.4）
            if e.get(f"marker_{side}"):
                setattr(o, "Marker" + side.upper(), doc.getObject(e[f"marker_{side}"]))
        if e["type"] == "spring_damper":
            o.Stiffness, o.Damping = e["stiffness_n_per_mm"], e.get("damping_n_s_per_mm", 0.0)
            o.FreeLength, o.Preload = e.get("free_length_mm", 0.0), e.get("preload_n", 0.0)
    study.addObject(o)
    _attach(o, ElementVP)
    o.Label = f"{T(JOINT_LABEL[e['joint_type']] if e['type'] == 'joint' else KIND_LABEL[e['type']])} {e['id']}"
    o.recompute()
    return o


def _ref_part(asm, e, model):
    """力的参考零件：界面给的是 FreeCAD 对象名（ref_part），模型文件给的是构件 id（ref_body）；都没有就空"""
    if e.get("ref_part"):
        return asm.Document.getObject(e["ref_part"])
    if e.get("ref_body") and e["ref_body"] != "ground":
        return _part(asm, e["ref_body"], model)
    return None


def _split_force(comps):
    """三个分量（数或 "(expr)*(c)"）→ (大小, 单位方向)"""
    nums = [c for c in comps if not isinstance(c, str)]
    if len(nums) == 3:
        n = math.sqrt(sum(c * c for c in comps))
        return (f"{n:.12g}", [c / n for c in comps]) if n > 0 else ("0", [0.0, 0.0, -1.0])
    expr, d = None, []
    for c in comps:
        if isinstance(c, str):
            a, b = c.rsplit(")*(", 1)
            expr = a[1:]
            d.append(float(b[:-1]))
        else:
            d.append(float(c))
    return expr, d


def to_elements(study, model: dict, grounded: set) -> list[dict]:
    """文档对象 → mbd-model/1 的 forces / measures 条目（只取“参加计算”的）"""
    from freecad_addon.fc import mbd_pick as MP

    def body(part):
        return "ground" if part is None else MP.body_of(model, part.Name, grounded)

    out = []
    for o in elements(study):
        if not o.Active:
            continue
        if o.ElementType == "controller":
            prm = _js(o, "Params", {})
            out.append({"id": o.ElementId, "type": "controller", "controller": prm["controller"], "actuators": prm["actuators"]})
            continue
        if o.ElementType in PARAM_ONLY or (o.ElementType == "bearing" and "joint" in _js(o, "Params", {})):
            out.append({"id": o.ElementId, "type": o.ElementType, **_js(o, "Params", {})})
            continue
        pi, pj = points(o)
        part_i, part_j = parts(o)
        if o.ElementType == "spring_damper":
            out.append({"id": o.ElementId, "type": "spring_damper", "body_i": body(part_i), "point_i_mm": list(pi),
                        "body_j": body(part_j), "point_j_mm": list(pj), "stiffness_n_per_mm": o.Stiffness,
                        "damping_n_s_per_mm": o.Damping, "free_length_mm": o.FreeLength, "preload_n": o.Preload})
        elif o.ElementType in ("force", "torque"):
            d = App.Vector(o.Direction)
            if d.Length < 1e-12:
                raise ValueError(T("力 {} 的方向是零向量").format(o.ElementId))
            d.normalize()
            try:
                v = float(o.Magnitude)
                comps = [v * d.x, v * d.y, v * d.z]
            except ValueError:
                comps = [0.0 if abs(x) < 1e-15 else f"({o.Magnitude})*({x:.12g})" for x in (d.x, d.y, d.z)]
            # 构件坐标系在 t = 0 与地面系同向（schema），所以随零件转时分量照样写装配好时的地面方向
            frame = "body" if getattr(o, "BodyFixed", False) else "ground"
            rp = getattr(o, "RefPart", None)
            ref = {"ref_body": body(rp)} if rp is not None else {}      # ADR-0204：方向跟着别的零件转
            if ref:
                frame = "ground"
            if o.ElementType == "force":
                out.append({"id": o.ElementId, "type": "force", "body": body(part_i), "point_mm": list(pi), "frame": frame,
                            "fx_n": comps[0], "fy_n": comps[1], "fz_n": comps[2], **ref})
            else:
                out.append({"id": o.ElementId, "type": "torque", "body": body(part_i), "frame": frame,
                            "tx_n_m": comps[0], "ty_n_m": comps[1], "tz_n_m": comps[2], **ref})
        elif o.ElementType == "point_distance":
            base = {"body_i": body(part_i), "point_i_mm": list(pi), "body_j": body(part_j), "point_j_mm": list(pj)}
            out.append({"id": o.ElementId, "type": "point_distance", **base})
            out.append({"id": o.ElementId + "_rate", "type": "point_distance_rate", **base})
        elif o.ElementType == "contact":
            out.append(contact_element(o, body))
        elif o.ElementType == "bushing":
            b = {"id": o.ElementId, "type": "bushing", "body_i": body(part_i), "body_j": body(part_j), "point_mm": list(pi)}
            for prop, key in BUSHING_KEYS:
                v = getattr(o, prop)
                if v.Length > 0 or key.startswith(("stiffness", "rot_stiffness")):
                    b[key] = [v.x, v.y, v.z]
            out.append(b)
        elif o.ElementType == "cable":
            prm = _js(o, "Params", {})
            pts = []
            for pt in prm.get("points", []):
                part = o.Document.getObject(pt["part"]) if pt.get("part") else None
                g = _global(part, App.Vector(*pt["local"]))
                pts.append({"body": body(part), "point_mm": [g.x, g.y, g.z]})
            out.append({"id": o.ElementId, "type": "cable", **{k: v for k, v in prm.items() if k != "points"}, "points": pts})
        elif o.ElementType == "bearing":
            a = _global_dir(o.PartI, o.AxisI)
            out.append({"id": o.ElementId, "type": "bearing", "body_i": body(part_i), "body_j": body(part_j), "point_mm": list(pi),
                        "axis": [a.x, a.y, a.z], **{k: v for k, v in _js(o, "Params", {}).items() if k not in BEARING_GEOM}})
        elif o.ElementType == "field":
            out.append({"id": o.ElementId, "type": "field", "body_i": body(part_i), "body_j": body(part_j), "point_mm": list(pi),
                        **{k: v for k, v in _js(o, "Params", {}).items() if k in FIELD_KEYS}})
        elif o.ElementType == "beam":
            y = _global_dir(o.PartI, o.AxisI)
            prm = {k: v for k, v in _js(o, "Params", {}).items() if k not in BEAM_GEOM}
            out.append({"id": o.ElementId, "type": "beam", "body_i": body(part_i), "point_i_mm": list(pi), "body_j": body(part_j),
                        "point_j_mm": list(pj), "y_axis": [y.x, y.y, y.z],
                        **{k: v for k, v in prm.items() if k in BEAM_MODEL_KEYS}})
        elif o.ElementType == "rotational_spring_damper":
            a = _global_dir(o.PartI, o.AxisI)
            out.append({"id": o.ElementId, "type": "rotational_spring_damper", "body_i": body(part_i), "body_j": body(part_j),
                        "axis": [a.x, a.y, a.z], "stiffness_n_m_per_deg": o.RotStiffness,
                        "damping_n_m_s_per_deg": o.RotDamping, "free_angle_deg": o.FreeAngle, "preload_n_m": o.RotPreload})
        elif o.ElementType == "joint":
            c, ai, aj = joint_axes(o)
            j = {"id": o.ElementId, "type": o.JointType, "body_i": body(o.PartI), "body_j": body(o.PartJ),
                 "point_mm": [c.x, c.y, c.z]}
            if o.JointType in TWO_AXES:
                j["axis_i"], j["axis_j"] = [ai.x, ai.y, ai.z], [aj.x, aj.y, aj.z]
            elif o.JointType not in NO_AXIS:
                j["axis"] = [ai.x, ai.y, ai.z]
            out.append({"id": o.ElementId, "type": "joint", "body_i": j["body_i"], "body_j": j["body_j"], "joint": j})
    return out


# ---------------------------------------------------------------- 接触（ADR-0170）
def solid_mesh(part, deflection=None):
    """零件的实体 → 闭合三角网格（地面坐标 mm，装配位置）：顶点按 1e-6 mm 合并，法向朝外"""
    import numpy as np

    shape = part.Shape.copy()
    shape.Placement = part.getGlobalPlacement()
    if not shape.Solids:
        raise ValueError(T("“{}”不是实体，不能建接触").format(part.Label))
    bb = shape.BoundBox
    tol = deflection or max(0.02, min(0.5, 0.002 * max(bb.XLength, bb.YLength, bb.ZLength)))
    pts, tris = shape.tessellate(tol)
    key, verts, remap = {}, [], []
    for p in pts:
        k = (round(p.x, 6), round(p.y, 6), round(p.z, 6))
        if k not in key:
            key[k] = len(verts)
            verts.append([p.x, p.y, p.z])
        remap.append(key[k])
    faces = [[remap[a], remap[b], remap[c]] for a, b, c in tris if len({remap[a], remap[b], remap[c]}) == 3]
    v, f = np.asarray(verts), np.asarray(faces)
    vol = float(np.einsum("ij,ij->i", v[f[:, 0]], np.cross(v[f[:, 1]], v[f[:, 2]])).sum()) / 6.0
    if vol < 0:
        faces = [[a, c, b] for a, b, c in faces]
    return verts, faces


def contact_element(o, body) -> dict:
    """接触对象 → 一个 type = contact 的条目：两个零件各三角化成 solid 几何 + 接触对（mbd_study.make_model 拆开放进模型）"""
    geos = []
    for k, part in (("i", o.PartI), ("j", o.PartJ)):
        if part is None:
            raise ValueError(T("接触 {} 的两个零件都要选").format(o.ElementId))
        v, f = solid_mesh(part)
        geos.append({"id": f"{o.ElementId}_{k}"[:64], "type": "solid", "body": body(part), "vertices_mm": v, "faces": f,
                     "source": f"FreeCAD {part.Name}"})
    if geos[0]["body"] == geos[1]["body"]:
        raise ValueError(T("接触 {} 的两个零件在同一个构件上（都是机架，或焊在一起）").format(o.ElementId))
    c = {"id": o.ElementId, "geometry_i": geos[0]["id"], "geometry_j": geos[1]["id"], "stiffness_n_per_mm": o.Stiffness,
         "exponent": o.Exponent, "damping_n_s_per_mm": o.Damping, "penetration_mm": o.Penetration}
    if o.Friction > 0:
        c["friction"] = {"mu_static": o.Friction, "mu_dynamic": o.Friction, "stiction_speed_mm_s": 1.0,
                         "transition_speed_mm_s": 10.0}
    return {"id": o.ElementId, "type": "contact", "geometries": geos, "contact": c}


# ---------------------------------------------------------------- 设置
def save_settings(study, drives, analysis, gravity_dir, gravity, couplers=None, frictions=None):
    study.AnalysisType = analysis["type"]
    study.EndTime = float(analysis["end_time_s"])
    study.OutputSteps = int(analysis.get("output_steps", 200))
    study.Integrator = analysis.get("integrator", "auto")
    study.RelTol = float(analysis.get("rtol", 0.0))
    study.AbsTol = float(analysis.get("atol", 0.0))
    study.MaxStep = float(analysis.get("max_step_s", 0.0))
    if hasattr(study, "HhtAlpha"):
        study.HhtAlpha = f"{analysis['hht_alpha']:g}" if "hht_alpha" in analysis else ""
    study.GravityDirection, study.Gravity = gravity_dir, float(gravity)
    study.Drives = json.dumps(drives, ensure_ascii=False)
    if "stages" in analysis or hasattr(study, "Stages"):
        if not hasattr(study, "Stages"):
            _add(study, "App::PropertyString", "Stages", "多段仿真脚本的步骤（JSON，ADR-0220）", "[]", hidden=True)
        study.Stages = json.dumps(analysis.get("stages") or [], ensure_ascii=False)
    if couplers is not None:
        study.Couplers = json.dumps(couplers, ensure_ascii=False)
    if frictions is not None:
        study.Frictions = json.dumps(frictions, ensure_ascii=False)


def traces(study) -> list:
    return _js(study, "Traces", []) if study is not None else []


def save_traces(study, items: list):
    study.Traces = json.dumps(items, ensure_ascii=False)


def save_runs(study, runs: list):
    """历次结果存进文档（写临时文件再交给 FileIncluded，FreeCAD 存盘时打进 FCStd）"""
    import os
    import tempfile

    from freecad_addon.core import mbd_runs as MR

    fd, path = tempfile.mkstemp(prefix="mbd_runs_", suffix=".json.gz")
    with os.fdopen(fd, "wb") as f:
        f.write(MR.dumps(runs))
    study.Runs = path
    try:
        os.remove(path)                       # FreeCAD 已经拷进文档的临时目录
    except OSError:
        pass


def load_runs(study) -> list:
    from freecad_addon.core import mbd_runs as MR

    path = getattr(study, "Runs", "")
    if not path:
        return []
    try:
        with open(path, "rb") as f:
            return MR.loads(f.read())
    except OSError:
        return []


# ---------------------------------------------------------------- 导入的曲线（对标 Adams 1.16）
CURVE_METHODS = ("cubic", "akima", "linear")


class CurveError(ValueError):
    pass


def read_curve_csv(path) -> tuple[list, list, list]:
    """读两列数表（CSV / 制表符 / 分号 / 空格分隔，UTF-8 或带 BOM）：开头不是数的行当表头跳过，空行跳过；
    返回 (x, y, 表头)。x 要严格递增、至少 2 个点，不对就报错并说是第几行"""
    import re
    from pathlib import Path

    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise CurveError(T("曲线文件不是 UTF-8 或 GBK 编码"))
    xs, ys, head = [], [], []
    for n, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cells = [c for c in re.split(r"[,;\t ]+", line) if c]
        try:
            vals = [float(c) for c in cells[:2]]
        except ValueError:
            if xs:
                raise CurveError(T("曲线文件第 {} 行不是两个数：{}").format(n, line[:60])) from None
            head = cells[:2]
            continue
        if len(vals) < 2:
            raise CurveError(T("曲线文件第 {} 行只有一个数：{}").format(n, line[:60]))
        if xs and vals[0] <= xs[-1]:
            raise CurveError(T("曲线文件第 {} 行：x = {:g} 没有比上一行大（x 要严格递增）").format(n, vals[0]))
        xs.append(vals[0])
        ys.append(vals[1])
    if len(xs) < 2:
        raise CurveError(T("曲线文件里至少要有 2 个点"))
    return xs, ys, head


def curves(study) -> list:
    return _js(study, "Curves", []) if study is not None else []


def set_curve(study, cid, x, y, method="cubic", source="") -> dict:
    """加一条曲线（同名就替换）；cid 要能当函数里的名字（字母开头，字母、数字、下划线）"""
    import re

    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", cid or ""):
        raise CurveError(T("曲线名要字母开头，只用字母、数字、下划线：{}").format(cid))
    if method not in CURVE_METHODS:
        raise CurveError(T("插值方法要是 cubic、akima、linear 之一"))
    c = {"id": cid, "x": [float(v) for v in x], "y": [float(v) for v in y], "method": method}
    if source:
        c["source"] = str(source)[:500]
    cs = [o for o in curves(study) if o["id"] != cid] + [c]
    study.Curves = json.dumps(cs, ensure_ascii=False)
    return c


def remove_curve(study, cid) -> bool:
    cs = curves(study)
    keep = [o for o in cs if o["id"] != cid]
    study.Curves = json.dumps(keep, ensure_ascii=False)
    return len(keep) != len(cs)


def curve_pages(study):
    """曲线页 [{name, curves}] 和开着的曲线窗口 [[曲线名…]]（0.7.6 第十一节④）；旧文档没有这一项 → ([], [])"""
    if study is None or not hasattr(study, "CurvePages"):
        return [], []
    d = _js(study, "CurvePages", {}) or {}
    pages = [{"name": str(p.get("name") or ""), "curves": [str(c) for c in p.get("curves", [])]}
             for p in d.get("pages", []) if isinstance(p, dict)]
    wins = [[str(c) for c in w] for w in d.get("windows", []) if isinstance(w, list)]
    return pages, wins


def save_curve_pages(study, pages, windows) -> None:
    if not hasattr(study, "CurvePages"):
        _add(study, "App::PropertyString", "CurvePages", "曲线页和曲线窗口（JSON：pages、windows，对标 Adams 3.7）", "{}", hidden=True)
    study.CurvePages = json.dumps({"pages": pages, "windows": windows}, ensure_ascii=False)


def settings(study) -> dict:
    return {"analysis_type": study.AnalysisType, "end_time_s": study.EndTime, "output_steps": study.OutputSteps,
            "integrator": study.Integrator, "rtol": study.RelTol, "atol": study.AbsTol, "max_step_s": study.MaxStep,
            "hht_alpha": float(study.HhtAlpha) if getattr(study, "HhtAlpha", "") else None,
            "gravity_dir": study.GravityDirection, "gravity_m_s2": study.Gravity,
            "drives": _js(study, "Drives", []), "couplers": _js(study, "Couplers", {}),
            "frictions": _js(study, "Frictions", {}), "stages": _js(study, "Stages", []) if hasattr(study, "Stages") else []}


# ---------------------------------------------------------------- 图形（静止时在视图里的样子）
def coil(p, q, coils=8, n=160):
    """p → q 的螺旋线点列（mm）；半径取长度的 8%（3–15 mm）"""
    p, q = App.Vector(p), App.Vector(q)
    a = q - p
    L = a.Length
    if L < 1e-9:
        return [p, q]
    u = App.Vector(a).normalize()
    t = App.Vector(1, 0, 0) if abs(u.x) < 0.9 else App.Vector(0, 1, 0)
    e1 = u.cross(t).normalize()
    e2 = u.cross(e1)
    r = min(15.0, max(3.0, 0.08 * L))
    lead = 0.12 * L
    pts = [p, p + u * lead]
    for k in range(n + 1):
        s, th = k / n, 2 * math.pi * coils * k / n
        pts.append(p + u * (lead + s * (L - 2 * lead)) + e1 * (r * math.cos(th)) + e2 * (r * math.sin(th)))
    pts += [q - u * lead, q]
    return pts


def arrow(p, d, length):
    """箭头：从 p − d·L 指向 p（力作用在 p 上）"""
    p, d = App.Vector(p), App.Vector(d)
    if d.Length < 1e-12:
        return []
    d.normalize()
    q = p - d * length
    t = App.Vector(1, 0, 0) if abs(d.x) < 0.9 else App.Vector(0, 1, 0)
    side = d.cross(t).normalize() * (0.12 * length)
    head = p - d * (0.25 * length)
    return [[q, p], [p, head + side], [p, head - side]]


def element_shape(obj):
    if obj.ElementType == "controller" or obj.ElementType in PARAM_ONLY:     # 控制器、电机没有几何（在模型树和力元表里）
        return Part.Shape()
    if obj.ElementType == "cable":                        # 绳索：按经过的点画折线
        try:
            pts = []
            for pt in _js(obj, "Params", {}).get("points", []):
                part = obj.Document.getObject(pt["part"]) if pt.get("part") else None
                pts.append(_global(part, App.Vector(*pt["local"])))
            return Part.Compound([Part.LineSegment(a, b).toShape() for a, b in itertools.pairwise(pts) if (b - a).Length > 1e-9])
        except Exception:  # noqa: BLE001 — 打开文件时链接还没恢复
            return Part.Shape()
    if obj.ElementType == "bearing":                      # 轴承：装在转动副上的没有几何；弹性的画内外两个圈
        if "joint" in _js(obj, "Params", {}):
            return Part.Shape()
        try:
            c = _global(obj.PartI, obj.PointI)
            a = _global_dir(obj.PartI, obj.AxisI)
            return Part.Compound([Part.Circle(c, a, r).toShape() for r in (8.0, 12.0)])
        except Exception:  # noqa: BLE001 — 打开文件时链接还没恢复
            return Part.Shape()
    try:
        pi, pj = points(obj)
    except Exception:  # noqa: BLE001 — 打开文件时链接还没恢复
        return Part.Shape()
    edges = []
    if obj.ElementType == "spring_damper":
        pts = coil(pi, pj)
        edges = [Part.LineSegment(a, b).toShape() for a, b in itertools.pairwise(pts) if (b - a).Length > 1e-9]
    elif obj.ElementType == "force":
        size = _model_size(obj)
        for a, b in arrow(pi, obj.Direction, 0.15 * size):
            if (b - a).Length > 1e-9:
                edges.append(Part.LineSegment(a, b).toShape())
    elif obj.ElementType == "beam":                       # 两端点连线
        if (pj - pi).Length > 1e-9:
            edges.append(Part.LineSegment(pi, pj).toShape())
    elif obj.ElementType in ("bushing", "field"):         # 小圆柱（轴沿 z）
        pts_list = bushing_symbol(pi, 0.03 * _model_size(obj))
        for pts in pts_list:
            edges += [Part.LineSegment(a, b).toShape() for a, b in itertools.pairwise(pts) if (b - a).Length > 1e-9]
        return Part.Compound(edges + [Part.Vertex(pi)]) if edges else Part.Shape()
    elif obj.ElementType == "rotational_spring_damper":   # 盘簧（平面螺线）
        c = _global(obj.PartI, obj.PointI)
        pts = torsion_spiral(c, _global_dir(obj.PartI, obj.AxisI), 0.05 * _model_size(obj))
        edges = [Part.LineSegment(a, b).toShape() for a, b in itertools.pairwise(pts) if (b - a).Length > 1e-9]
        return Part.Compound(edges + [Part.Vertex(c)]) if edges else Part.Shape()
    elif obj.ElementType == "torque":                     # 绕方向转的弧形箭头（右手定则）
        pts = friction_arrow("revolute", pi, obj.Direction, 1.0, 1.0, 0.06 * _model_size(obj))
        edges = [Part.LineSegment(a, b).toShape() for a, b in itertools.pairwise(pts) if (b - a).Length > 1e-9]
        return Part.Compound(edges + [Part.Vertex(pi)]) if edges else Part.Shape()
    elif obj.ElementType == "point_distance":
        if (pj - pi).Length > 1e-9:
            edges.append(Part.LineSegment(pi, pj).toShape())
    elif obj.ElementType == "joint":
        c, ai, aj = joint_axes(obj)
        for _side, pts in joint_symbol(obj.JointType, c, ai, aj, 0.05 * _model_size(obj)):
            edges += [Part.LineSegment(a, b).toShape() for a, b in itertools.pairwise(pts) if (b - a).Length > 1e-9]
        return Part.Compound(edges + [Part.Vertex(c)]) if edges else Part.Shape()
    if not edges:
        return Part.Shape()
    return Part.Compound(edges + [Part.Vertex(pi)] + ([Part.Vertex(pj)] if obj.ElementType != "force" else []))


def _model_size(obj):
    try:
        study = next(p for p in obj.InList if is_study(p))
        bb = study.Assembly.Shape.BoundBox if hasattr(study.Assembly, "Shape") else None
        if bb is not None and bb.isValid():
            return max(bb.XLength, bb.YLength, bb.ZLength)
    except Exception:  # noqa: BLE001, S110 — 找不到装配体包围盒就用缺省尺寸
        pass
    return 300.0
