"""多体动力学结果在三维视图里的显示（问渠 CAD 0.7.1，对标 Adams 后处理 3.2 相机、3.3 力矢量）：

- ForceArrows：每个运动副作用在 body_j 上的约束反力画成箭头，随动画走（位置跟着运动副中心，长短按力的大小、全程最大力定比例）；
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


class ForceArrows:
    """运动副反力箭头（红色），长度 = 力 / 全程最大力 × 机构尺度的 40 %"""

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
        self.view = _view()
        if self.view is not None:
            self.view.getSceneGraph().addChild(self.root)

    def apply(self, k):
        from pivy import coin

        for jid, (coords, tr, cone, _sep) in self.arrows.items():
            if isinstance(jid, tuple):                       # 齿轮啮合力：画在啮合点（定轴轮系，点不动）
                g = self.meshes[jid[1]]
                f = App.Vector(*g[f"force_on_{jid[2]}_n"][k])
                p = App.Vector(*g[f"point_{jid[2]}_mm"])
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
