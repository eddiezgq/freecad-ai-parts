"""三维标注的显示（ADR-0164 第 13.1 节第 2 条）。只能在带界面的 FreeCAD 中导入。

- 公差框格、尺寸、粗糙度、基准符号、球标按 `core/gdt_layout.py` 的版面画在“标注面”上（ISO 16792 的做法：标注属于一个
  平面，从别的方向看会变斜）；标注面、位置写在要求的 `display` 里，没写的按特征位置自动摆，人可以改；
- 引线从框格连到特征的面；
- 面按公差紧松或按核对结果上色；只显示当前视图里的要求；
- 模型缺陷的面另用品红色标出（严格检查的结果）。

只动三维视图里的显示节点和零件的面颜色，不改零件。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import FreeCAD as App

from freecad_addon.core import gdt_layout as GL
from freecad_addon.core.partreq_doc import NO_REQ, ReqDoc

DEFECT = (0.85, 0.15, 0.85)
INK = (0.05, 0.15, 0.45)
DATUM_INK = (0.0, 0.35, 0.15)
FAIL_INK = (0.75, 0.05, 0.05)
OPEN_INK = (0.45, 0.15, 0.60)     # 待人定（unknown）的要求用紫色写


def _v(x) -> App.Vector:
    return App.Vector(*[float(t) for t in x])


def _unit(v: App.Vector) -> App.Vector:
    n = v.Length
    return v * (1.0 / n) if n > 0 else App.Vector(0, 0, 1)


def _feature_point_and_out(faces: Sequence[Mapping], idx: Sequence[int], center: App.Vector) -> tuple[App.Vector, App.Vector]:
    """特征的引线落点（各面形心的平均）和“朝外”方向（平面取外法向；圆柱取垂直于轴、背离零件中心的方向）。"""
    pts = [_v(faces[i]["center"]) for i in idx]
    p = sum(pts, App.Vector()) * (1.0 / len(pts))
    f = faces[idx[0]]
    if f["surface"] == "plane":
        return p, _unit(_v(f["normal"]))
    if f["surface"] in ("cylinder", "cone"):
        a = _unit(_v(f["axis_dir"]))
        d = p - center
        d = d - a * d.dot(a)
        if d.Length < 1e-6:
            d = App.Vector(0, -1, 0) - a * a.y * -1
        return p, _unit(d)
    return p, _unit(p - center)


def default_plane(out: App.Vector) -> tuple[App.Vector, App.Vector]:
    """没写标注面时：取包含“朝外”方向、尽量正对前方（−Y）的竖直面；返回 (面内 x 方向, 面内 y 方向)。"""
    up = App.Vector(0, 0, 1)
    n = App.Vector(0, -1, 0)
    if abs(out.dot(n)) > 0.9:          # 朝前、朝后的面：标注面取水平面里朝前看
        n = App.Vector(0, 0, 1)
        up = App.Vector(0, 1, 0) if out.y > 0 else App.Vector(0, -1, 0)
        x = _unit(up.cross(n))
        return x, up
    x = _unit(up.cross(n))             # 从前往后看（视线 +Y）：x 向右、z 向上
    return x, up


class Annotations:
    """一份加工要求在三维视图里的全部标注。`update` 时整体重建。"""

    def __init__(self, view, obj, faces: Sequence[Mapping]):
        from pivy import coin

        self.coin = coin
        self.view, self.obj, self.faces = view, obj, list(faces)
        self.face_root = coin.SoAnnotation()     # 上色的面片：画在最上层（孔在零件里面也看得见）
        self.view.getSceneGraph().addChild(self.face_root)
        self.root = coin.SoAnnotation()          # 标注：画在最上层，不被实体挡住
        self.view.getSceneGraph().addChild(self.root)
        self._mesh: dict[int, tuple] = {}
        self.deflection = max(0.05, obj.Shape.BoundBox.DiagonalLength / 2000)
        bb = obj.Shape.BoundBox
        self.center = bb.Center
        self.h = max(2.0, bb.DiagonalLength / 70)   # 字高（mm）
        self.shade: list[float] = []                 # 软件渲染（无光照）时按面法向给明暗；有光照时留空
        self.alpha = 0.0                             # 零件的透明度（0 不透明）：孔在零件里面时调高

    def use_shading(self, light=(-0.4, -0.6, 0.7)) -> None:
        L = _unit(_v(light))
        out = []
        for f in self.obj.Shape.Faces:
            try:
                u0, u1, v0, v1 = f.ParameterRange
                n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
            except Exception:  # noqa: BLE001  个别面取不到法向，按中等亮度
                out.append(0.75)
                continue
            out.append(0.45 + 0.55 * max(0.0, n.dot(L)))
        self.shade = out
        vo = self.obj.ViewObject                     # 零件本身按面给一次明暗（只设一次：见 color_faces 的说明）
        if hasattr(vo, "ShapeAppearance"):
            mats = []
            for k in out:
                m = App.Material()                   # FreeCAD 1.0 的 Material 颜色要给 0–255 的整数（给浮点会读错）
                m.DiffuseColor = tuple(round(x * k * 255) for x in NO_REQ)
                m.AmbientColor = tuple(round(x * k * 127) for x in NO_REQ)
                m.SpecularColor = (0, 0, 0)
                m.Shininess = 0.0
                mats.append(m)
            vo.ShapeAppearance = mats

    def remove(self) -> None:
        self.view.getSceneGraph().removeChild(self.root)
        self.view.getSceneGraph().removeChild(self.face_root)

    # ------------------------------------------------------------ 画
    def _group(self, origin: App.Vector, xdir: App.Vector, ydir: App.Vector, scale: float, color) -> object:
        c = self.coin
        sep = c.SoSeparator()
        m = c.SoMaterial()
        m.diffuseColor.setValue(*color)
        m.emissiveColor.setValue(*color)
        sep.addChild(m)
        st = c.SoDrawStyle()
        st.lineWidth = 2
        sep.addChild(st)
        tr = c.SoMatrixTransform()
        z = _unit(xdir.cross(ydir))
        tr.matrix.setValue(xdir.x * scale, xdir.y * scale, xdir.z * scale, 0,
                           ydir.x * scale, ydir.y * scale, ydir.z * scale, 0,
                           z.x * scale, z.y * scale, z.z * scale, 0,
                           origin.x, origin.y, origin.z, 1)
        sep.addChild(tr)
        return sep

    def _layout(self, sep, lay: GL.Layout) -> None:
        c = self.coin
        if lay.lines:
            co = c.SoCoordinate3()
            pts = []
            for a, b in lay.lines:
                pts += [(a[0], a[1], 0.0), (b[0], b[1], 0.0)]
            co.point.setValues(0, len(pts), pts)
            ls = c.SoLineSet()
            ls.numVertices.setValues(0, len(lay.lines), [2] * len(lay.lines))
            sep.addChild(co)
            sep.addChild(ls)
        font = c.SoFont()
        font.name = "DejaVu Sans Mono"
        font.size = 1.0
        sep.addChild(font)
        for x, y, s in lay.texts:
            t = c.SoSeparator()
            tt = c.SoTranslation()
            tt.translation.setValue(x, y, 0)
            t.addChild(tt)
            tx = c.SoAsciiText()
            tx.string = s
            t.addChild(tx)
            sep.addChild(t)

    def _leader(self, a: App.Vector, b: App.Vector, color) -> None:
        c = self.coin
        sep = c.SoSeparator()
        m = c.SoMaterial()
        m.diffuseColor.setValue(*color)
        m.emissiveColor.setValue(*color)
        sep.addChild(m)
        co = c.SoCoordinate3()
        co.point.setValues(0, 2, [(a.x, a.y, a.z), (b.x, b.y, b.z)])
        sep.addChild(co)
        sep.addChild(c.SoLineSet())
        dot = c.SoSeparator()
        tr = c.SoTranslation()
        tr.translation.setValue(b.x, b.y, b.z)
        dot.addChild(tr)
        sp = c.SoSphere()
        sp.radius = self.h * 0.25
        dot.addChild(sp)
        sep.addChild(dot)
        self.root.addChild(sep)

    def placement(self, c: Mapping, idx: Sequence[int], k: int) -> tuple[App.Vector, App.Vector, App.Vector, App.Vector]:
        """(引线落点, 框格左下角, 面内 x, 面内 y)。写了 display 的按写的来。"""
        if idx:
            p, out = _feature_point_and_out(self.faces, idx, self.center)
        else:  # 整件通用的要求：放在零件包围盒左上方
            bb = self.obj.Shape.BoundBox
            p, out = App.Vector(bb.XMin, bb.YMin, bb.ZMax), App.Vector(-0.5, 0, 0.8)
        d = c.get("display", {})
        if "plane_normal" in d:
            n = _unit(_v(d["plane_normal"]))
            ref = App.Vector(0, 0, 1) if abs(n.z) < 0.9 else App.Vector(0, 1, 0)
            x = _unit(ref.cross(n))
            y = _unit(n.cross(x))
        else:
            x, y = default_plane(out)
        if "anchor" in d:
            anchor = _v(d["anchor"])
        else:
            o = out - (x.cross(y)) * out.dot(x.cross(y))       # 朝外方向投到标注面里
            o = _unit(o) if o.Length > 1e-6 else y
            # 同一特征上的几条要求往上叠着放（k 是这条在同一特征上的序号），框格高 2 行字，间隔半行
            anchor = p + o * (self.h * 9) + y * (self.h * (GL.H * 2 + 0.8) * k)
        return p, anchor, x, y

    def update(self, doc: ReqDoc, report, show: Sequence[str] | None, mode: str = "tightness",
               defects: Sequence[int] = (), datums: bool = True) -> None:
        self.root.removeAllChildren()
        ff = doc.feature_faces(report)
        systems = {s["id"]: s["refs"] for s in doc.data.get("datum_systems", [])}
        chars = [c for c in doc.data["characteristics"] if show is None or c["id"] in show]
        stack: dict[str, int] = {}
        for c in chars:
            idx = [i for fid in c.get("features", []) for i in ff.get(fid, [])]
            key = (c.get("features") or ["*part"])[0]
            k = stack.get(key, 0)
            stack[key] = k + 1
            if c.get("features") and not idx:
                continue                                   # 指不到面：只在面板里报
            st = report.by_characteristic.get(c["id"], "unknown") if report else "unknown"
            ink = FAIL_INK if st == "fail" else OPEN_INK if st == "unknown" else INK
            p, anchor, x, y = self.placement(c, idx, k)
            lay = GL.characteristic(c, systems)
            g = self._group(anchor, x, y, self.h, ink)
            self._layout(g, lay)
            bal = GL.balloon(c["balloon"])
            bg = self.coin.SoSeparator()
            bt = self.coin.SoTranslation()
            bt.translation.setValue(-1.6 - bal.width / 2, lay.height / 2, 0)
            bg.addChild(bt)
            self._layout(bg, bal)
            g.addChild(bg)
            self.root.addChild(g)
            start = anchor + y * (self.h * min(lay.height, GL.H) / 2)
            for fid in c.get("features", []):          # 一条要求指几个特征，就各拉一条引线
                fi = ff.get(fid, [])
                if fi:
                    self._leader(start, _feature_point_and_out(self.faces, fi, self.center)[0], ink)
        if datums:
            used = {r for c in chars for s in [c.get("datum_system")] if s for ref in systems.get(s, [])
                    for r in ref.split("(")[0].split("-")}
            for dtm in doc.data.get("datums", []):
                if dtm["label"] not in used or "external" in dtm:
                    continue
                fids = [dtm["feature"]] if "feature" in dtm else dtm.get("features", [])
                for fid in fids:
                    idx = ff.get(fid, [])
                    if not idx:
                        continue
                    p, out = _feature_point_and_out(self.faces, idx, self.center)
                    x, y = default_plane(out)
                    o = out - (x.cross(y)) * out.dot(x.cross(y))
                    o = _unit(o) if o.Length > 1e-6 else y
                    # 基准三角贴在面上：版面的 y 轴转到“朝外”方向
                    yy = o
                    xx = _unit(yy.cross(x.cross(y)))
                    g = self._group(p + o * (self.h * 0.2), xx * -1 if xx.dot(x) < 0 else xx, yy, self.h, DATUM_INK)
                    self._layout(g, GL.datum_symbol(dtm["label"]))
                    self.root.addChild(g)
        self.color_faces(doc, report, show, mode, defects)

    def _face_mesh(self, i: int):
        if i not in self._mesh:
            pts, tris = self.obj.Shape.Faces[i].tessellate(self.deflection)
            self._mesh[i] = ([(p.x, p.y, p.z) for p in pts], [list(t) for t in tris])
        return self._mesh[i]

    def color_faces(self, doc: ReqDoc, report, show, mode: str, defects: Sequence[int]) -> None:
        """有要求的面、模型缺陷的面画成单独的彩色面片叠在零件上（零件本身统一半透明，孔在里面也看得见）。

        不改零件的按面材质：FreeCAD 1.0 里半透明零件的按面材质第二次赋值不刷新显示（机壳上实测），叠面片更可靠。
        """
        c = self.coin
        self.face_root.removeAllChildren()
        cols = doc.face_colors(report, mode, show)
        for i in set(defects):
            cols[i] = DEFECT
        for i, col in sorted(cols.items()):
            k = self.shade[i] if self.shade else 1.0
            pts, tris = self._face_mesh(i)
            if not tris:
                continue
            sep = c.SoSeparator()
            m = c.SoMaterial()
            m.diffuseColor.setValue(col[0] * k, col[1] * k, col[2] * k)
            m.emissiveColor.setValue(col[0] * k * 0.6, col[1] * k * 0.6, col[2] * k * 0.6)
            sep.addChild(m)
            co = c.SoCoordinate3()
            co.point.setValues(0, len(pts), pts)
            sep.addChild(co)
            fs = c.SoIndexedFaceSet()
            idx = []
            for t in tris:
                idx += [t[0], t[1], t[2], -1]
            fs.coordIndex.setValues(0, len(idx), idx)
            sep.addChild(fs)
            self.face_root.addChild(sep)
        vo = self.obj.ViewObject
        if vo.Transparency != round(self.alpha * 100):
            vo.Transparency = round(self.alpha * 100)


def set_camera(view, cam: Mapping) -> None:
    """按视图里存的相机摆好（位置、视线方向、上方向）。"""
    from pivy import coin

    c = view.getCameraNode()
    pos, d, up = _v(cam["position"]), _unit(_v(cam["direction"])), _unit(_v(cam["up"]))
    c.position.setValue(pos.x, pos.y, pos.z)
    z = d * -1
    x = _unit(up.cross(z))
    y = z.cross(x)
    m = coin.SbMatrix(x.x, x.y, x.z, 0, y.x, y.y, y.z, 0, z.x, z.y, z.z, 0, 0, 0, 0, 1)
    c.orientation.setValue(coin.SbRotation(m))


def camera_dict(view) -> dict:
    """当前相机 → 视图里存的格式。"""
    from pivy import coin

    c = view.getCameraNode()
    p = c.position.getValue()
    rot = c.orientation.getValue()
    d = rot.multVec(coin.SbVec3f(0, 0, -1))
    u = rot.multVec(coin.SbVec3f(0, 1, 0))
    return {"position": [round(float(p[i]), 4) for i in range(3)], "direction": [round(float(d[i]), 6) for i in range(3)],
            "up": [round(float(u[i]), 6) for i in range(3)]}
