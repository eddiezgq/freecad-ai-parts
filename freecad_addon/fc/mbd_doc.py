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
KINDS = ["spring_damper", "force", "point_distance", "contact"]
KIND_LABEL = {"spring_damper": "弹簧", "force": "力", "point_distance": "测量", "contact": "接触"}
FIELDS = {"spring_damper": ("PartI", "PointI", "PartJ", "PointJ", "Stiffness", "Damping", "FreeLength", "Preload"),
          "force": ("PartI", "PointI", "Direction", "Magnitude"),
          "point_distance": ("PartI", "PointI", "PartJ", "PointJ"),
          "contact": ("PartI", "PartJ", "Stiffness", "Exponent", "Damping", "Penetration", "Friction")}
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
        _add(obj, "App::PropertyString", "GravityDirection", "重力方向：-z -y +y -x +x +z none", "-z")
        _add(obj, "App::PropertyFloat", "Gravity", "重力大小 m/s²", 9.80665)
        _add(obj, "App::PropertyString", "Drives", "驱动（JSON 列表：joint、kind、value）", "[]", hidden=True)
        _add(obj, "App::PropertyString", "Couplers", "传动效率（JSON：传动比约束 id → 设置）", "{}", hidden=True)
        # 多次计算结果（问渠 CAD 0.7.4，对标 Adams 3.9）：gzip 的 JSON，随文档存（FCStd 里的一个文件）
        _add(obj, "App::PropertyFileIncluded", "Runs", "历次计算结果（曲线，gzip JSON）", hidden=True)
        # 轨迹线（0.7.4，对标 Adams 3.4）：[{id, part 或 marker, local（零件坐标 mm）}]
        _add(obj, "App::PropertyString", "Traces", "轨迹线（JSON）", "[]", hidden=True)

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
        _add(obj, "App::PropertyFloat", "Exponent", "接触力指数", 2.2)
        _add(obj, "App::PropertyFloat", "Penetration", "接触阻尼加满的穿透深度 mm", 0.1)
        _add(obj, "App::PropertyFloat", "Friction", "接触摩擦系数（0 = 不计）", 0.0)
        # 挂在标记点上（0.7.4，对标 Adams Marker）：有标记点时点 i / j 就是标记点的原点，标记点挪了跟着挪
        _add(obj, "App::PropertyLinkGlobal", "MarkerI", "点 i 挂在哪个标记点上（空 = 用零件 i 和点 i）")
        _add(obj, "App::PropertyLinkGlobal", "MarkerJ", "点 j 挂在哪个标记点上（空 = 用零件 j 和点 j）")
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
                  "contact": (0.90, 0.45, 0.10)}
        try:
            vobj.LineColor = colors.get(vobj.Object.ElementType, (0.3, 0.3, 0.3))
            vobj.PointColor = vobj.LineColor
            vobj.LineWidth = 3.0 if vobj.Object.ElementType != "point_distance" else 1.5
        except Exception:  # noqa: BLE001, S110 — 打开旧文件时属性还没齐，用缺省颜色
            pass

    def getIcon(self):
        self.icon = {"spring_damper": "wq-mbd-spring.svg", "force": "wq-mbd-force.svg",
                     "point_distance": "wq-mbd-measure.svg", "contact": "wq-mbd-contact.svg"}.get(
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
    o.Label = f"{T(KIND_LABEL[e['type']])} {e['id']}"
    o.recompute()
    return o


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
        pi, pj = points(o)
        part_i, part_j = parts(o)
        if o.ElementType == "spring_damper":
            out.append({"id": o.ElementId, "type": "spring_damper", "body_i": body(part_i), "point_i_mm": list(pi),
                        "body_j": body(part_j), "point_j_mm": list(pj), "stiffness_n_per_mm": o.Stiffness,
                        "damping_n_s_per_mm": o.Damping, "free_length_mm": o.FreeLength, "preload_n": o.Preload})
        elif o.ElementType == "force":
            d = App.Vector(o.Direction)
            if d.Length < 1e-12:
                raise ValueError(T("力 {} 的方向是零向量").format(o.ElementId))
            d.normalize()
            try:
                v = float(o.Magnitude)
                comps = [v * d.x, v * d.y, v * d.z]
            except ValueError:
                comps = [0.0 if abs(x) < 1e-15 else f"({o.Magnitude})*({x:.12g})" for x in (d.x, d.y, d.z)]
            out.append({"id": o.ElementId, "type": "force", "body": body(part_i), "point_mm": list(pi), "frame": "ground",
                        "fx_n": comps[0], "fy_n": comps[1], "fz_n": comps[2]})
        elif o.ElementType == "point_distance":
            base = {"body_i": body(part_i), "point_i_mm": list(pi), "body_j": body(part_j), "point_j_mm": list(pj)}
            out.append({"id": o.ElementId, "type": "point_distance", **base})
            out.append({"id": o.ElementId + "_rate", "type": "point_distance_rate", **base})
        elif o.ElementType == "contact":
            out.append(contact_element(o, body))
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
def save_settings(study, drives, analysis, gravity_dir, gravity, couplers=None):
    study.AnalysisType = analysis["type"]
    study.EndTime = float(analysis["end_time_s"])
    study.OutputSteps = int(analysis.get("output_steps", 200))
    study.Integrator = analysis.get("integrator", "auto")
    study.RelTol = float(analysis.get("rtol", 0.0))
    study.AbsTol = float(analysis.get("atol", 0.0))
    study.MaxStep = float(analysis.get("max_step_s", 0.0))
    study.GravityDirection, study.Gravity = gravity_dir, float(gravity)
    study.Drives = json.dumps(drives, ensure_ascii=False)
    if couplers is not None:
        study.Couplers = json.dumps(couplers, ensure_ascii=False)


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


def settings(study) -> dict:
    return {"analysis_type": study.AnalysisType, "end_time_s": study.EndTime, "output_steps": study.OutputSteps,
            "integrator": study.Integrator, "rtol": study.RelTol, "atol": study.AbsTol, "max_step_s": study.MaxStep,
            "gravity_dir": study.GravityDirection, "gravity_m_s2": study.Gravity,
            "drives": _js(study, "Drives", []), "couplers": _js(study, "Couplers", {})}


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
    elif obj.ElementType == "point_distance":
        if (pj - pi).Length > 1e-9:
            edges.append(Part.LineSegment(pi, pj).toShape())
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
