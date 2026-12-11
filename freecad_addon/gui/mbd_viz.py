"""多体动力学结果在三维视图里的显示（问渠 CAD 0.7.1，对标 Adams 后处理 3.2 相机、3.3 力矢量）：

- ForceArrows：每个运动副作用在 body_j 上的约束反力画成箭头，随动画走（位置跟着运动副中心，长短按力的大小、全程最大力定比例）；
  约束反力矩画成紫色双头箭头（右手定则：四指绕的方向就是力矩转向，长短按全程最大力矩定比例；对标 Adams 3.3，细则-0.7.6 第九节第 2 项）；
- CameraFollow：相机跟着某个零件的质心平移（视角方向不变），像 Adams 的“跟随”。

只读结果、只动三维视图里的显示节点，不改零件和模型。"""

from __future__ import annotations

import math

import FreeCAD as App
import FreeCADGui as Gui


def _view():
    gd = Gui.ActiveDocument
    return gd.ActiveView if gd is not None else None


def joint_point(model, data, jid, k):
    """运动副中心在第 k 帧的位置（地面系 mm）：随 body_j 走（body_j 是地面时随 body_i，两个都是地面就不动）"""
    j = next(x for x in model["joints"] if x["id"] == jid)
    p0 = App.Vector(*j["point_mm"])
    cm0 = {b["id"]: App.Vector(*b["cm_mm"]) for b in model["bodies"]}
    for bid in (j.get("body_j"), j.get("body_i")):
        if bid and bid != "ground" and bid in data.get("bodies", {}):
            bd = data["bodies"][bid]
            r = App.Vector(*bd["cm_mm"][k])
            e0, e1, e2, e3 = bd["euler_parameters"][k]
            return r + App.Rotation(e1, e2, e3, e0).multVec(p0 - cm0[bid])
    return p0


def model_size_mm(model) -> float:
    """机构的大致尺度：各构件质心、运动副中心的包围盒对角线（至少 10 mm）"""
    pts = [b["cm_mm"] for b in model["bodies"]] + [j["point_mm"] for j in model["joints"] if "point_mm" in j]
    if len(pts) < 2:
        return 100.0
    span = [max(p[i] for p in pts) - min(p[i] for p in pts) for i in range(3)]
    return max(10.0, math.sqrt(sum(s * s for s in span)))


def moment_arrow(p, m, scale):
    """反力矩的双头箭头：从运动副中心 p 沿力矩方向画，长度 = |m| × scale；返回 (起点, 终点, 两个箭头尖的位置, 方向)。
    力矩为零时返回 None"""
    m = App.Vector(*m)
    L = m.Length * scale
    if L < 1e-9:
        return None
    d = App.Vector(m)
    d.normalize()
    q = p + d * L
    h = max(0.15 * L, 1e-3)
    return p, q, (q - d * (h / 2), q - d * (1.5 * h)), d


class ForceArrows:
    """运动副反力箭头（红色），长度 = 力 / 全程最大力 × 机构尺度的 40 %；反力矩（紫色双头箭头）同样按全程最大力矩定比例"""

    TORQUE_COLOR = (0.55, 0.15, 0.75)

    def __init__(self, model, data, color=(0.85, 0.1, 0.1)):
        from pivy import coin

        self.model, self.data = model, data
        self.ids = [jid for jid in data.get("joints", {}) if any(j["id"] == jid for j in model["joints"])]
        fmax = 0.0
        for jid in self.ids:
            for f in data["joints"][jid]["force_n"]:
                fmax = max(fmax, math.sqrt(sum(x * x for x in f)))
        self.meshes = data.get("gear_meshes") or {}
        for g in self.meshes.values():
            fmax = max([fmax, *g["tangential_n"]])
        self.fmax = fmax
        self.scale = 0.4 * model_size_mm(model) / fmax if fmax > 0 else 0.0
        self.root = coin.SoAnnotation()                 # 画在最上层：箭头常在轴、齿轮里面，不然被实体挡住
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*color)
        mat.emissiveColor.setValue(*color)
        style = coin.SoDrawStyle()
        style.lineWidth = 3
        self.root.addChild(mat)
        self.root.addChild(style)
        self.arrows = {}
        keys = list(self.ids) + [("mesh", cid, side) for cid in self.meshes for side in ("a", "b")]
        for jid in keys:
            sep = coin.SoSeparator()
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, 2, [[0, 0, 0], [0, 0, 0]])
            line = coin.SoLineSet()
            line.numVertices.setValue(2)
            tip = coin.SoSeparator()
            tr = coin.SoTransform()
            cone = coin.SoCone()
            tip.addChild(tr)
            tip.addChild(cone)
            sep.addChild(coords)
            sep.addChild(line)
            sep.addChild(tip)
            self.root.addChild(sep)
            self.arrows[jid] = (coords, tr, cone, sep)
        tmax = 0.0
        for jid in self.ids:
            for t in self.data["joints"][jid].get("torque_n_m") or []:
                tmax = max(tmax, math.sqrt(sum(x * x for x in t)))
        self.tmax = tmax
        self.tscale = 0.4 * model_size_mm(model) / tmax if tmax > 0 else 0.0
        self.tarrows = {}
        if tmax > 0:
            tsep = coin.SoSeparator()
            tmat = coin.SoMaterial()
            tmat.diffuseColor.setValue(*self.TORQUE_COLOR)
            tmat.emissiveColor.setValue(*self.TORQUE_COLOR)
            tsep.addChild(tmat)
            for jid in self.ids:
                if not self.data["joints"][jid].get("torque_n_m"):
                    continue
                sep = coin.SoSeparator()
                coords = coin.SoCoordinate3()
                coords.point.setValues(0, 2, [[0, 0, 0], [0, 0, 0]])
                line = coin.SoLineSet()
                line.numVertices.setValue(2)
                sep.addChild(coords)
                sep.addChild(line)
                tips = []
                for _ in range(2):                          # 双头：两个圆锥叠在末端
                    tip = coin.SoSeparator()
                    tr = coin.SoTransform()
                    cone = coin.SoCone()
                    tip.addChild(tr)
                    tip.addChild(cone)
                    sep.addChild(tip)
                    tips.append((tr, cone))
                tsep.addChild(sep)
                self.tarrows[jid] = (coords, tips)
            self.root.addChild(tsep)
        self.last_moments = {}
        self.view = _view()
        if self.view is not None:
            self.view.getSceneGraph().addChild(self.root)

    def _apply_moments(self, k):
        from pivy import coin

        self.last_moments = {}
        for jid, (coords, tips) in self.tarrows.items():
            p = joint_point(self.model, self.data, jid, k)
            a = moment_arrow(p, self.data["joints"][jid]["torque_n_m"][k], self.tscale)
            if a is None:
                coords.point.setValues(0, 2, [[p.x, p.y, p.z], [p.x, p.y, p.z]])
                for _tr, cone in tips:
                    cone.height = 0.0
                    cone.bottomRadius = 0.0
                continue
            p0, q, centers, d = a
            self.last_moments[jid] = (p0, q)
            coords.point.setValues(0, 2, [[p0.x, p0.y, p0.z], [q.x, q.y, q.z]])
            h = max(0.15 * (q - p0).Length, 1e-3)
            rot = App.Rotation(App.Vector(0, 1, 0), d)
            for (tr, cone), c in zip(tips, centers, strict=True):
                cone.height = h
                cone.bottomRadius = 0.35 * h
                tr.translation.setValue(c.x, c.y, c.z)
                tr.rotation.setValue(coin.SbVec3f(*rot.Axis), rot.Angle)

    def apply(self, k):
        from pivy import coin

        self._apply_moments(k)
        for jid, (coords, tr, cone, _sep) in self.arrows.items():
            if isinstance(jid, tuple):                       # 齿轮啮合力：画在啮合点（定轴轮系点不动；行星轮系每帧一个点，ADR-0208）
                g = self.meshes[jid[1]]
                f = App.Vector(*g[f"force_on_{jid[2]}_n"][k])
                p = App.Vector(*(g[f"point_{jid[2]}_mm"][k] if g.get("moving") else g[f"point_{jid[2]}_mm"]))
            else:
                f = App.Vector(*self.data["joints"][jid]["force_n"][k])
                p = joint_point(self.model, self.data, jid, k)
            L = f.Length * self.scale
            if L < 1e-9:
                coords.point.setValues(0, 2, [[p.x, p.y, p.z], [p.x, p.y, p.z]])
                cone.height = 0.0
                cone.bottomRadius = 0.0
                continue
            d = App.Vector(f)
            d.normalize()
            q = p + d * L
            coords.point.setValues(0, 2, [[p.x, p.y, p.z], [q.x, q.y, q.z]])
            h = max(0.15 * L, 1e-3)
            cone.height = h
            cone.bottomRadius = 0.35 * h
            rot = App.Rotation(App.Vector(0, 1, 0), d)                 # 圆锥沿自己的 Y 轴
            tip = q - d * (h / 2)
            tr.translation.setValue(tip.x, tip.y, tip.z)
            tr.rotation.setValue(coin.SbVec3f(*rot.Axis), rot.Angle)

    def remove(self):
        if self.view is not None:
            import contextlib

            with contextlib.suppress(Exception):          # 视图已经关了
                self.view.getSceneGraph().removeChild(self.root)
        self.view = None


class CameraFollow:
    """相机跟着构件 bid 的质心平移（方向、缩放不变）"""

    def __init__(self, data, bid):
        self.data, self.bid = data, bid
        self.last = None
        view = _view()
        self.cam = view.getCameraNode() if view is not None else None

    def apply(self, k):
        if self.cam is None or self.bid not in self.data.get("bodies", {}):
            return
        c = self.data["bodies"][self.bid]["cm_mm"][k]
        if self.last is not None:
            p = self.cam.position.getValue()
            self.cam.position.setValue(p[0] + c[0] - self.last[0], p[1] + c[1] - self.last[1], p[2] + c[2] - self.last[2])
        self.last = c


def fit_view(objs=()):
    """对准机构：等轴测，缩放到运动零件（给了 objs 时；不含固定的箱体、机架），没给就适合整个窗口"""
    v = _view()
    if v is None:
        return
    v.viewIsometric()
    objs = [o for o in objs if o is not None]
    if not objs:
        v.fitAll()
        return
    Gui.Selection.clearSelection()
    for o in objs:
        Gui.Selection.addSelection(o)
    Gui.SendMsgToActiveView("ViewSelection")
    Gui.Selection.clearSelection()


def stress_color(x):
    """0 → 蓝、0.5 → 绿、1 → 红（同有限元云图的冷暖色）"""
    x = min(1.0, max(0.0, float(x)))
    if x < 0.5:
        return (0.0, 2 * x, 1 - 2 * x)
    return (2 * x - 1, 2 - 2 * x, 0.0)


def body_point(model, data, bid, p0, k):
    """构件 bid 上 t = 0 时在 p0（地面系 mm）的点，第 k 帧在哪（机架上的点不动）"""
    p0 = App.Vector(*p0)
    if bid == "ground" or bid not in data.get("bodies", {}):
        return p0
    cm0 = next(App.Vector(*b["cm_mm"]) for b in model["bodies"] if b["id"] == bid)
    bd = data["bodies"][bid]
    e0, e1, e2, e3 = bd["euler_parameters"][k]
    return App.Vector(*bd["cm_mm"][k]) + App.Rotation(e1, e2, e3, e0).multVec(p0 - cm0)


class ElementShow:
    """界面里加的弹簧画成螺旋线（随两端点伸缩），外加力画成蓝色箭头（大小按计算出的力）——对标 Adams 力元图形"""

    COILS, PTS = 8, 160

    def __init__(self, model, data, ui_joints=(), ui_points=None):
        from pivy import coin

        self.model, self.data = model, data
        fe = data.get("force_elements") or {}
        self.springs = [f for f in model.get("forces", []) if f["type"] == "spring_damper"]
        self.forces = [f for f in model.get("forces", []) if f["type"] == "force" and f["id"] in fe]
        size = model_size_mm(model)
        self.radius = 0.025 * size
        fmax = max([1e-12] + [math.sqrt(sum(x * x for x in v)) for f in self.forces for v in fe[f["id"]]["force_n"]])
        self.fscale = 0.3 * size / fmax
        self.root = coin.SoAnnotation()
        self.items = []
        for f in self.springs:
            sep, coords = self._line(coin, (0.1, 0.55, 0.1), self.PTS)
            self.items.append(("spring", f, coords, None, None))
            self.root.addChild(sep)
        for f in self.forces:
            sep, coords = self._line(coin, (0.1, 0.3, 0.9), 2)
            tip = coin.SoSeparator()
            tr, cone = coin.SoTransform(), coin.SoCone()
            tip.addChild(tr)
            tip.addChild(cone)
            sep.addChild(tip)
            self.items.append(("force", f, coords, tr, cone))
            self.root.addChild(sep)
        # 界面里加的运动副（0.7.6）：符号的 i 侧跟零件 i 走、j 侧跟零件 j 走
        from freecad_addon.fc import mbd_doc as MD

        self.joints = []
        for j in model.get("joints", []):
            if j["id"] not in ui_joints:
                continue
            for side, pts in MD.joint_symbol(j["type"], j["point_mm"], j.get("axis_i") or j.get("axis") or [0, 0, 1], j.get("axis_j"),
                                             0.05 * size):
                sep, coords = self._line(coin, (0.55, 0.2, 0.75), len(pts))
                self.joints.append((j["body_" + side], [list(p) for p in pts], coords))
                self.root.addChild(sep)
        # 衬套（0.7.6，对标 Adams 1.12）：橙色小圆柱，跟着零件 j 走
        self.bushings = []
        for f in model.get("forces", []):
            if f["type"] not in ("bushing", "field"):
                continue
            for pts in MD.bushing_symbol(f["point_mm"], 0.03 * size):
                sep, coords = self._line(coin, (0.8, 0.55, 0.1), len(pts))
                self.bushings.append((f["body_j"] if f["body_j"] != "ground" else f["body_i"], [list(p) for p in pts], coords))
                self.root.addChild(sep)
        # 梁（ADR-0221）：沿长度 11 个点的折线，两端各跟自己的零件走；有截面尺寸时按应力上色（蓝 0 → 红 全程最大，对标 Adams 3.6）
        self.beams = []
        br = data.get("beams") or {}
        self.beam_max = max([1e-12] + [br[f["id"]]["max_stress_mpa"] for f in model.get("forces", [])
                                       if f["type"] == "beam" and "max_stress_mpa" in br.get(f["id"], {})])
        for f in model.get("forces", []):
            if f["type"] != "beam":
                continue
            res = br.get(f["id"]) or {}
            n = len(res.get("stations") or [0.0, 1.0])
            sep, coords = self._line(coin, (0.25, 0.45, 0.65), n)
            mat = None
            if "stress_mpa" in res:
                mat = sep.getChild(0)
                bind = coin.SoMaterialBinding()
                bind.value = coin.SoMaterialBinding.PER_VERTEX
                sep.insertChild(bind, 1)
                sep.getChild(2).lineWidth = 5.0
            self.beams.append((f, res, coords, mat))
            self.root.addChild(sep)
        # 扭簧（0.7.6，对标 Adams 1.11）：绿色盘簧画在运动副中心，内端随零件 i、外端随零件 j，按相对转角绕紧 / 放松
        self.rsprings = []
        for f in model.get("forces", []):
            if f["type"] != "rotational_spring_damper" or f["id"] not in (ui_points or {}):
                continue
            c0, a0 = ui_points[f["id"]], f["axis"]
            sep, coords = self._line(coin, (0.1, 0.55, 0.1), MD.SPIRAL_PTS)
            self.rsprings.append((f, c0, self._rel_angles(f, c0, a0), coords))
            self.root.addChild(sep)
        # 力矩（0.7.6，对标 Adams 1.10）：绕力矩方向的蓝色弧形箭头，画在零件质心，张角按大小
        self.torques = []
        for f in model.get("forces", []):
            if f["type"] != "torque" or f["id"] not in fe:
                continue
            tv = fe[f["id"]]["torque_n_m"]
            tmax = max([0.0] + [math.sqrt(sum(x * x for x in v)) for v in tv])
            sep, coords = self._line(coin, (0.1, 0.3, 0.9), MD.FRICTION_PTS)
            self.torques.append((f, tv, tmax, coords))
            self.root.addChild(sep)
        # 运动副摩擦（0.7.6，对标 Adams 1.7）：转动副画橙色弧形箭头（张角按摩擦力矩大小、转向按正负），移动副画直箭头
        self.size = size
        self.frics = []
        for j in model.get("joints", []):
            fv = ((data.get("joints") or {}).get(j["id"]) or {}).get("friction")
            if not fv or j["type"] not in ("revolute", "translational") or "axis" not in j:
                continue
            vmax = max(abs(x) for x in fv["values"]) if fv["values"] else 0.0
            sep, coords = self._line(coin, (0.95, 0.5, 0.05), MD.FRICTION_PTS)
            self.frics.append((j, fv["values"], vmax, coords))
            self.root.addChild(sep)
        # 实体接触（ADR-0170）：受力的接触点画红点，接触力画红箭头（指向被推的零件），旁边标总力
        cs = {cid: c for cid, c in (data.get("contacts") or {}).items() if c.get("contact_points")}
        cmax = max([1e-12] + [p[3] for c in cs.values() for fr in c["contact_points"] for p in fr])
        self.cscale = 0.25 * size / cmax
        self.contacts = []
        for cid, c in cs.items():
            sep = coin.SoSeparator()
            mat = coin.SoMaterial()
            mat.diffuseColor.setValue(0.9, 0.1, 0.1)
            mat.emissiveColor.setValue(0.9, 0.1, 0.1)
            style = coin.SoDrawStyle()
            style.lineWidth, style.pointSize = 3.0, 9.0
            pc, ps = coin.SoCoordinate3(), coin.SoPointSet()
            lc, ls = coin.SoCoordinate3(), coin.SoLineSet()
            pts_sep, lines_sep = coin.SoSeparator(), coin.SoSeparator()
            pts_sep.addChild(pc)
            pts_sep.addChild(ps)
            lines_sep.addChild(lc)
            lines_sep.addChild(ls)
            label_sep, label_tr, label = coin.SoSeparator(), coin.SoTranslation(), coin.SoText2()
            label_sep.addChild(label_tr)
            label_sep.addChild(label)
            for x in (mat, style, pts_sep, lines_sep, label_sep):
                sep.addChild(x)
            self.root.addChild(sep)
            self.contacts.append((cid, c, pc, ps, lc, ls, label_tr, label))
        self.view = _view()
        if self.view is not None:
            self.view.getSceneGraph().addChild(self.root)

    def _frame_dirs(self, f, c0, a0, k):
        """第 k 帧：中心、轴（随零件 i）、零件 i 与 j 上的参考方向（都是地面系）"""
        a = App.Vector(*a0)
        a.normalize()
        u0 = a.cross(App.Vector(0, 0, 1) if abs(a.z) < 0.9 else App.Vector(1, 0, 0))
        u0.normalize()
        p0 = App.Vector(*c0)

        def turn(bid, d):
            return body_point(self.model, self.data, bid, list(p0 + d), k) - body_point(self.model, self.data, bid, list(p0), k)

        hold = f["body_i"] if f["body_i"] != "ground" else f["body_j"]
        c = body_point(self.model, self.data, hold, list(p0), k)
        return c, turn(f["body_i"], a), turn(f["body_i"], u0), turn(f["body_j"], u0)

    def _rel_angles(self, f, c0, a0):
        out, prev = [], 0.0
        for k in range(len(self.data.get("times_s") or [0])):
            _c, a, ui, uj = self._frame_dirs(f, c0, a0, k)
            phi = math.atan2(a.dot(ui.cross(uj)), ui.dot(uj))
            phi += 2 * math.pi * round((prev - phi) / (2 * math.pi))       # 连续（转过半圈不跳）
            out.append(phi)
            prev = phi
        return out

    def _apply_rsprings(self, k):
        from freecad_addon.fc import mbd_doc as MD

        for f, c0, phis, coords in self.rsprings:
            c, a, ui, _uj = self._frame_dirs(f, c0, f["axis"], k)
            pts = MD.torsion_spiral([c.x, c.y, c.z], [a.x, a.y, a.z], 0.05 * self.size, phis[k] if k < len(phis) else 0.0,
                                    [ui.x, ui.y, ui.z])
            coords.point.setValues(0, len(pts), [[p.x, p.y, p.z] for p in pts])

    def _apply_torques(self, k):
        from freecad_addon.fc import mbd_doc as MD

        for f, tv, tmax, coords in self.torques:
            b = self.data["bodies"].get(f["body"])
            if b is None:
                continue
            c = b["cm_mm"][k]
            t = tv[k] if k < len(tv) else [0.0, 0.0, 0.0]
            n = math.sqrt(sum(x * x for x in t))
            axis = [x / n for x in t] if n > 1e-12 else [0.0, 0.0, 1.0]
            pts = MD.friction_arrow("revolute", c, axis, n, tmax, 0.08 * self.size)
            coords.point.setValues(0, len(pts), [[p.x, p.y, p.z] for p in pts])

    def _apply_frictions(self, k):
        from freecad_addon.fc import mbd_doc as MD

        for j, vals, vmax, coords in self.frics:
            bid = j["body_j"] if j.get("body_j") not in (None, "ground") else j.get("body_i", "ground")
            c = body_point(self.model, self.data, bid, j["point_mm"], k)
            e = body_point(self.model, self.data, bid, [x + y for x, y in zip(j["point_mm"], j["axis"], strict=True)], k) - c
            v = vals[k] if k < len(vals) else 0.0
            r = max(0.06 * self.size, 1.5 * (j.get("friction") or {}).get("pin_radius_mm", 0.0), 5.0)   # 套在销外面
            pts = MD.friction_arrow(j["type"], [c.x, c.y, c.z], [e.x, e.y, e.z], v, vmax, r)
            coords.point.setValues(0, len(pts), [[p.x, p.y, p.z] for p in pts])

    def _apply_contacts(self, k):
        for cid, c, pc, ps, lc, ls, label_tr, label in self.contacts:
            fr = c["contact_points"][k] if k < len(c["contact_points"]) else []
            if not fr:
                ps.numPoints = 0
                ls.numVertices.setValue(0)
                label.string.setValue("")
                continue
            pts = [[p[0], p[1], p[2]] for p in fr]
            pc.point.setValues(0, len(pts), pts)
            ps.numPoints = len(pts)
            seg = []
            for p in fr:
                F = App.Vector(p[4], p[5], p[6])
                L = F.Length * self.cscale
                if L < 1e-9:
                    seg += [[p[0], p[1], p[2]]] * 10
                    continue
                d = App.Vector(F)
                d.normalize()
                P = App.Vector(p[0], p[1], p[2])
                q = P - d * L                                                   # 箭头从外面指向接触点（力推在零件 j 上）
                t = App.Vector(1, 0, 0) if abs(d.x) < 0.9 else App.Vector(0, 1, 0)
                side = d.cross(t)
                side.normalize()
                side2 = d.cross(side)                                          # 四条箭头线：从哪个方向看都看得见
                h = P - d * (0.2 * L)
                seg += [[q.x, q.y, q.z], [P.x, P.y, P.z]]
                for u in (side, side * -1, side2, side2 * -1):
                    a = h + u * (0.08 * L)
                    seg += [[a.x, a.y, a.z], [P.x, P.y, P.z]]
            lc.point.setValues(0, len(seg), seg)
            n = len(seg) // 2
            ls.numVertices.setValues(0, n, [2] * n)
            ls.numVertices.setNum(n)
            cx = sum(p[0] for p in fr) / len(fr)
            cy = sum(p[1] for p in fr) / len(fr)
            cz = sum(p[2] for p in fr) / len(fr)
            label_tr.translation.setValue(cx, cy, cz)
            label.string.setValue(f"  {cid}  {c['normal_force_n'][k]:.1f} N")

    @staticmethod
    def _line(coin, color, n):
        sep = coin.SoSeparator()
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*color)
        mat.emissiveColor.setValue(*color)
        style = coin.SoDrawStyle()
        style.lineWidth = 2.5
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, n, [[0, 0, 0]] * n)
        line = coin.SoLineSet()
        line.numVertices.setValue(n)
        for x in (mat, style, coords, line):
            sep.addChild(x)
        return sep, coords

    def apply(self, k):
        from pivy import coin

        self._apply_contacts(k)
        self._apply_frictions(k)
        self._apply_torques(k)
        self._apply_rsprings(k)
        for bid, pts, coords in self.joints + self.bushings:
            q = [body_point(self.model, self.data, bid, p, k) for p in pts]
            coords.point.setValues(0, len(q), [[v.x, v.y, v.z] for v in q])
        for f, res, coords, mat in self.beams:
            a = body_point(self.model, self.data, f["body_i"], f["point_i_mm"], k)
            b = body_point(self.model, self.data, f["body_j"], f["point_j_mm"], k)
            st = res.get("stations") or [0.0, 1.0]
            coords.point.setValues(0, len(st), [[a.x + s * (b.x - a.x), a.y + s * (b.y - a.y), a.z + s * (b.z - a.z)] for s in st])
            if mat is not None:
                cols = [stress_color(v / self.beam_max) for v in res["stress_mpa"][k]]
                mat.diffuseColor.setValues(0, len(cols), cols)
                mat.emissiveColor.setValues(0, len(cols), cols)
        for kind, f, coords, tr, cone in self.items:
            if kind == "spring":
                a = body_point(self.model, self.data, f["body_i"], f["point_i_mm"], k)
                b = body_point(self.model, self.data, f["body_j"], f["point_j_mm"], k)
                axis = b - a
                L = axis.Length
                if L < 1e-9:
                    continue
                d = App.Vector(axis)
                d.normalize()
                u = d.cross(App.Vector(0, 0, 1) if abs(d.z) < 0.9 else App.Vector(1, 0, 0))
                u.normalize()
                v = d.cross(u)
                pts = []
                for i in range(self.PTS):
                    s = i / (self.PTS - 1)
                    r = 0.0 if s < 0.06 or s > 0.94 else self.radius            # 两端各留一小段直线（挂钩）
                    ang = 2 * math.pi * self.COILS * s
                    p = a + d * (L * s) + u * (r * math.cos(ang)) + v * (r * math.sin(ang))
                    pts.append([p.x, p.y, p.z])
                coords.point.setValues(0, self.PTS, pts)
            else:
                F = App.Vector(*self.data["force_elements"][f["id"]]["force_n"][k])
                p = body_point(self.model, self.data, f["body"], f["point_mm"], k)
                Ln = F.Length * self.fscale
                if Ln < 1e-9:
                    coords.point.setValues(0, 2, [[p.x, p.y, p.z]] * 2)
                    cone.height = 0.0
                    cone.bottomRadius = 0.0
                    continue
                d = App.Vector(F)
                d.normalize()
                q = p - d * Ln                                                  # 箭头指向作用点（推在零件上）
                coords.point.setValues(0, 2, [[q.x, q.y, q.z], [p.x, p.y, p.z]])
                h = max(0.15 * Ln, 1e-3)
                cone.height = h
                cone.bottomRadius = 0.35 * h
                rot = App.Rotation(App.Vector(0, 1, 0), d)
                c = p - d * (h / 2)
                tr.translation.setValue(c.x, c.y, c.z)
                tr.rotation.setValue(coin.SbVec3f(*rot.Axis), rot.Angle)

    def remove(self):
        if self.view is not None:
            import contextlib

            with contextlib.suppress(Exception):
                self.view.getSceneGraph().removeChild(self.root)
        self.view = None


class LiveMover:
    """计算中实时显示（对标 Adams 2.2，问渠 CAD 0.7.3）：求解器交来的当前位形 q（每个构件 7 个数：质心 m、欧拉参数）
    直接摆到 FreeCAD 零件上，弹簧跟着画；算完复位，由回放接手"""

    def __init__(self, model, doc, traces=()):
        from freecad_addon.core import mbd_study as ST

        self.model = model
        self.traces = LiveTrace(model, traces) if traces else None
        self.ids = [b["id"] for b in model["bodies"]]
        objs = ST.body_objects(model, doc)
        self.cm0 = {b["id"]: App.Vector(*b["cm_mm"]) for b in model["bodies"] if "cm_mm" in b}
        self.objs = {k: o for k, o in objs.items() if k in self.cm0 and not model["bodies"][self.ids.index(k)].get("flex")}
        self.orig = {bid: App.Placement(o.Placement) for bid, o in self.objs.items()}
        self.frame = {"bodies": {bid: {"cm_mm": [list(self.cm0[bid])], "euler_parameters": [[1.0, 0.0, 0.0, 0.0]]}
                                 for bid in self.ids if bid in self.cm0}, "force_elements": {}, "contacts": {}}
        self.springs = None
        cids = [c["id"] for c in model.get("contacts", []) if "id" in c]
        for cid in cids:                                   # 接触点边算边画（0.7.6 第十一节⑤）：先占位，算出来再填
            self.frame["contacts"][cid] = {"contact_points": [[]], "normal_force_n": [0.0]}
        if any(f["type"] == "spring_damper" for f in model.get("forces", [])) or cids:
            self.springs = ElementShow(model, self.frame)

    def set_contacts(self, latest, fmax):
        """计算中途交来的各接触最新一帧的接触点（[x, y, z, |F|, Fx, Fy, Fz]…），按到目前的最大力定箭头比例"""
        if self.springs is None:
            return
        for cid, pts in latest.items():
            if cid in self.frame["contacts"]:
                self.frame["contacts"][cid]["contact_points"][0] = pts
                self.frame["contacts"][cid]["normal_force_n"][0] = float(sum(p[3] for p in pts))
        if fmax > 0:
            self.springs.cscale = 0.25 * model_size_mm(self.model) / fmax

    def apply(self, q):
        if len(q) < 7 * len(self.ids):
            return
        for k, bid in enumerate(self.ids):
            if bid not in self.cm0:
                continue
            r = [1000.0 * float(x) for x in q[7 * k:7 * k + 3]]
            e = [float(x) for x in q[7 * k + 3:7 * k + 7]]
            self.frame["bodies"][bid]["cm_mm"][0] = r
            self.frame["bodies"][bid]["euler_parameters"][0] = e
            o = self.objs.get(bid)
            if o is not None:
                T = App.Placement(App.Vector(*r), App.Rotation(e[1], e[2], e[3], e[0]))
                o.Placement = T.multiply(App.Placement(-self.cm0[bid], App.Rotation())).multiply(self.orig[bid])
        if self.springs is not None:
            self.springs.apply(0)
        if self.traces is not None:
            self.traces.apply(q)

    def restore(self):
        import contextlib

        for bid, o in self.objs.items():
            with contextlib.suppress(ReferenceError):
                o.Placement = self.orig[bid]
        if self.springs is not None:
            self.springs.remove()
            self.springs = None
        if self.traces is not None:
            self.traces.remove()
            self.traces = None


# ---------------------------------------------------------------- 轨迹线、频闪图（问渠 CAD 0.7.4，对标 Adams 3.4、3.5）
TRACE_COLORS = [(0.85, 0.15, 0.55), (0.95, 0.55, 0.05), (0.1, 0.6, 0.65), (0.45, 0.25, 0.8), (0.2, 0.55, 0.15)]


def trace_points(model, data, bid, p0):
    """构件 bid 上 t = 0 时在 p0 的点，全程的位置（地面系 mm，每帧一个）"""
    import numpy as np

    n = len(data["times_s"])
    p0 = np.asarray(p0, dtype=float)
    if bid == "ground" or bid not in data.get("bodies", {}):
        return np.tile(p0, (n, 1))
    cm0 = np.asarray(next(b["cm_mm"] for b in model["bodies"] if b["id"] == bid), dtype=float)
    bd = data["bodies"][bid]
    r = np.asarray(bd["cm_mm"], dtype=float)
    e = np.asarray(bd["euler_parameters"], dtype=float)
    w, v = e[:, :1], e[:, 1:]
    d = p0 - cm0
    t = 2.0 * np.cross(v, d)                                # 四元数转向量：d + w·t + v × t
    return r + d + w * t + np.cross(v, t)


class TraceShow:
    """轨迹线：零件上一点走过的整条路径（细线）+ 当前时刻的亮点，随动画走"""

    def __init__(self, model, data, traces):
        from pivy import coin

        self.root = coin.SoAnnotation()
        self.items = []
        for k, tr in enumerate(traces):
            pts = trace_points(model, data, tr["body"], tr["p0_mm"])
            color = tuple(tr.get("color") or TRACE_COLORS[k % len(TRACE_COLORS)])
            sep = coin.SoSeparator()
            mat = coin.SoMaterial()
            mat.diffuseColor.setValue(*color)
            mat.emissiveColor.setValue(*color)
            style = coin.SoDrawStyle()
            style.lineWidth, style.pointSize = 2.0, 10.0
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(pts), pts.tolist())
            line = coin.SoLineSet()
            line.numVertices.setValue(len(pts))
            dot_sep, dot_c, dot = coin.SoSeparator(), coin.SoCoordinate3(), coin.SoPointSet()
            dot_c.point.setValue(*pts[0])
            dot_sep.addChild(dot_c)
            dot_sep.addChild(dot)
            for x in (mat, style, coords, line, dot_sep):
                sep.addChild(x)
            self.root.addChild(sep)
            self.items.append((tr, pts, dot_c))
        self.view = _view()
        if self.view is not None:
            self.view.getSceneGraph().addChild(self.root)

    def apply(self, k):
        for _tr, pts, dot_c in self.items:
            dot_c.point.setValue(*pts[max(0, min(int(k), len(pts) - 1))])

    def remove(self):
        if self.view is not None:
            import contextlib

            with contextlib.suppress(Exception):
                self.view.getSceneGraph().removeChild(self.root)
        self.view = None


class LiveTrace:
    """边算边动时的轨迹线：每收到一个位形就接上一段"""

    MAX = 20000

    def __init__(self, model, traces):
        from pivy import coin

        self.root = coin.SoAnnotation()
        self.cm0 = {b["id"]: b["cm_mm"] for b in model["bodies"] if "cm_mm" in b}
        self.ids = [b["id"] for b in model["bodies"]]
        self.items = []
        for k, tr in enumerate(traces):
            color = tuple(tr.get("color") or TRACE_COLORS[k % len(TRACE_COLORS)])
            sep, coords = ElementShow._line(coin, color, 1)
            line = sep.getChild(sep.getNumChildren() - 1)
            self.root.addChild(sep)
            self.items.append((tr, coords, line, []))
        self.view = _view()
        if self.view is not None:
            self.view.getSceneGraph().addChild(self.root)

    def apply(self, q):
        if len(q) < 7 * len(self.ids):
            return
        for tr, coords, line, pts in self.items:
            bid = tr["body"]
            if bid == "ground" or bid not in self.cm0:
                p = list(tr["p0_mm"])
            else:
                k = self.ids.index(bid)
                r = [1000.0 * float(x) for x in q[7 * k:7 * k + 3]]
                e = [float(x) for x in q[7 * k + 3:7 * k + 7]]
                d = App.Vector(*tr["p0_mm"]) - App.Vector(*self.cm0[bid])
                p = list(App.Vector(*r) + App.Rotation(e[1], e[2], e[3], e[0]).multVec(d))
            if pts and math.dist(pts[-1], p) < 1e-9:
                continue
            pts.append(p)
            if len(pts) > self.MAX:
                del pts[: len(pts) - self.MAX]
            coords.point.setValues(0, len(pts), pts)
            line.numVertices.setValue(len(pts))

    def remove(self):
        if self.view is not None:
            import contextlib

            with contextlib.suppress(Exception):
                self.view.getSceneGraph().removeChild(self.root)
        self.view = None


class StrobeShow:
    """频闪图：运动零件在几个时刻的样子叠在三维里（临时对象，越早越淡），当前帧照常动；清掉就删"""

    GROUP = "WqMbdStrobe"

    def __init__(self, animator, doc, frames):
        import Part

        self.doc, self.objs = doc, []
        grp = doc.addObject("App::DocumentObjectGroup", self.GROUP)
        from assist.i18n import tr as T

        grp.Label = T("频闪图（临时，清除时删掉）")
        self.objs.append(grp)
        n = len(frames)
        for i, k in enumerate(frames):
            for bid, o in animator.objs.items():
                try:
                    shp = Part.getShape(o).copy()
                except Exception:  # noqa: BLE001, S112 — 没有形状的零件不画
                    continue
                if shp.isNull():
                    continue
                shp.Placement = animator.placement(bid, k)
                c = doc.addObject("Part::Feature", "Strobe")
                c.Shape = shp
                c.Label = f"{o.Label} @ {animator.data['times_s'][k]:.4g} s"
                grp.addObject(c)
                vo = getattr(c, "ViewObject", None)
                if vo is not None:
                    try:
                        src = o.ViewObject
                        vo.ShapeColor = src.ShapeColor
                        vo.DisplayMode = "Shaded"
                    except Exception:  # noqa: BLE001, S110 — 拿不到原来的颜色就用缺省
                        pass
                    vo.Transparency = int(85 - 55 * i / max(1, n - 1))          # 越早越淡：85 % → 30 %
                    vo.Selectable = False
                self.objs.append(c)
        doc.recompute()

    def remove(self):
        import contextlib

        for o in reversed(self.objs):
            with contextlib.suppress(Exception):
                self.doc.removeObject(o.Name)
        self.objs = []


def strobe_frames(n_frames, count=None, every_s=None, times=None):
    """频闪取哪几帧：count 帧均匀取（含首尾），或每隔 every_s 秒一帧"""
    if every_s:
        if not times:
            return []
        out, nxt = [], times[0]
        for k, t in enumerate(times):
            if t >= nxt - 1e-12:
                out.append(k)
                nxt = t + every_s
        return out
    count = max(2, int(count or 8))
    if n_frames <= count:
        return list(range(n_frames))
    return sorted({round(i * (n_frames - 1) / (count - 1)) for i in range(count)})


class MassShow:
    """零件属性对话框开着时：质心画一个点，三根主轴画成线（长短按主惯量的相对大小，红 / 绿 / 蓝 = 小 / 中 / 大）"""

    def __init__(self, cm_mm, axes, moments, size_mm):
        from pivy import coin

        self.root = coin.SoAnnotation()
        top = max(moments) if moments and max(moments) > 0 else 1.0
        for ax, mom, color in zip(axes, moments, ((0.85, 0.15, 0.15), (0.15, 0.65, 0.2), (0.15, 0.35, 0.95)), strict=False):
            sep, coords = ElementShow._line(coin, color, 2)
            L = 0.12 * size_mm * (0.4 + 0.6 * mom / top)
            c = App.Vector(*cm_mm)
            a = App.Vector(*ax) * L
            coords.point.setValues(0, 2, [list(c - a), list(c + a)])
            self.root.addChild(sep)
        dot = coin.SoSeparator()
        mat, style, pc, ps = coin.SoMaterial(), coin.SoDrawStyle(), coin.SoCoordinate3(), coin.SoPointSet()
        mat.diffuseColor.setValue(1, 0.8, 0)
        mat.emissiveColor.setValue(1, 0.8, 0)
        style.pointSize = 12.0
        pc.point.setValue(*cm_mm)
        for x in (mat, style, pc, ps):
            dot.addChild(x)
        self.root.addChild(dot)
        self.view = _view()
        if self.view is not None:
            self.view.getSceneGraph().addChild(self.root)

    def remove(self):
        if self.view is not None:
            import contextlib

            with contextlib.suppress(Exception):
                self.view.getSceneGraph().removeChild(self.root)
        self.view = None
