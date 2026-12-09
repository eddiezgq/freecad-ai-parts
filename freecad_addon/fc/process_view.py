"""按工序显示（ADR-0164 第 13.2.2 节 B1c-4b）：一次装夹的定位面、夹紧部位、辅助支承、做出的面、测点与测出的轴线。

要显示什么由 `core/process_view_doc.display` 算；这里只把它画进三维视图（叠彩色面片、小球、线和短标签），不改零件。
面按几何条件（`engine.partreq.faces.find`）在当前打开的模型上找；找不到或不唯一的面不画，记进 `unresolved`。
只能在带界面的 FreeCAD 中导入。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import FreeCAD as App

from engine.partreq.faces import ModelFace, find
from freecad_addon.core.process_view_doc import ROLE_COLOR, ROLE_ORDER, ROLE_TEXT
from freecad_addon.fc import partreq_view as PV

TEXT_INK = (0.05, 0.08, 0.25)


class ProcessView(PV.Annotations):
    """一次装夹的显示。`show(disp)` 时整体重建。"""

    def __init__(self, view, obj, faces: Sequence[Mapping]):
        super().__init__(view, obj, faces)
        self.model_faces = [ModelFace.from_dict(f) for f in faces]
        self.resolved: dict[str, list[int]] = {}
        self.unresolved: list[str] = []
        self.font_px = 26                       # 标签字号（像素）
        self.painted: set[str] = set()          # 实际上了色的角色（几个角色同一个面时只算显示的那个）
        self.overlaps: list[str] = []           # 按面序号判出的“同一个面几个角色”
        self.n_arrows = 0

    def resolve(self, mark: Mapping) -> list[int]:
        idx = []
        for k, sel in enumerate(mark["selectors"]):
            m = find(sel, self.model_faces)
            if len(m) == 1:
                idx.append(m[0].index)
            else:
                self.unresolved.append(f"{mark['tag']} {mark['ref']} 第 {k + 1} 个面：在这个模型上找到 {len(m)} 个面（应正好 1 个）")
        return idx

    def show(self, disp: Mapping) -> None:
        self.root.removeAllChildren()
        self.face_root.removeAllChildren()
        self.resolved, self.unresolved, self.overlaps = {}, [], []
        owner: dict[int, Mapping] = {}
        labels: dict[tuple, list[int]] = {}      # (标签, 特征) → 面：每个特征各出一个标签（两个孔不合成一个落在中间）
        arrows: list[tuple] = []
        for m in sorted(disp["marks"], key=lambda m: ROLE_ORDER.index(m["role"])):
            idx = self.resolve(m)
            self.resolved[f"{m['role']} {m['ref']}"] = idx
            for i in idx:
                o = owner.get(i)
                if o is None:
                    owner[i] = m
                elif o["role"] != m["role"]:     # 按找到的面序号判：同一个面几个角色，按前面的显示
                    t = f"{m['tag']} {m['ref']}（{ROLE_TEXT[m['role']]}）与 {o['tag']} {o['ref']}（{ROLE_TEXT[o['role']]}）有同一个面，按后者显示"
                    if t not in self.overlaps:
                        self.overlaps.append(t)
            if m["role"] != "made" and idx:      # 做出的面多，只上色不写标签（图例说明绿色）
                labels.setdefault((m["tag"], m["ref"]), []).extend(idx)
            if m.get("direction") and idx:
                p, _ = PV._feature_point_and_out(self.faces, idx, self.center)
                arrows.append((p, App.Vector(*m["direction"])))
        self.painted = {m["role"] for m in owner.values()}
        self._paint({i: ROLE_COLOR[m["role"]] for i, m in owner.items()})
        same: dict[tuple, list[str]] = {}        # 几个标签指同一组面（如涨套既定位又夹紧）：合成一个，免得叠在一起
        for (tag, _), idx in labels.items():
            key = tuple(sorted(set(idx)))
            if tag not in same.setdefault(key, []):
                same[key].append(tag)
        for idx, tags in same.items():
            p, out = PV._feature_point_and_out(self.faces, list(idx), self.center)
            self._tag(p, out, "/".join(tags), ROLE_COLOR[owner[idx[0]]["role"]])
        for pt in disp["points"]:
            p = App.Vector(*pt["xyz"])
            self._ball(p, ROLE_COLOR[pt["role"]], 0.7 if pt["role"] in ("aux", "clamp_pt") else 0.45)
            self._tag(p, PV._unit(p - self.center), pt["tag"], ROLE_COLOR[pt["role"]], dist=4)
            if pt.get("direction"):
                arrows.append((p, App.Vector(*pt["direction"])))
        for p, d in arrows:
            self._arrow(p, d, ROLE_COLOR["arrow"])
        self.n_arrows = len(arrows)
        for ax in disp["axes"]:
            a, b = (App.Vector(*x) for x in ax["through"])
            self._axis(a, b, ROLE_COLOR["probe_axis"])
        vo = self.obj.ViewObject
        if vo.Transparency != round(self.alpha * 100):
            vo.Transparency = round(self.alpha * 100)

    # ------------------------------------------------------------ 画
    def _paint(self, cols: Mapping[int, tuple]) -> None:
        c = self.coin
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
            ix = []
            for t in tris:
                ix += [t[0], t[1], t[2], -1]
            fs.coordIndex.setValues(0, len(ix), ix)
            sep.addChild(fs)
            self.face_root.addChild(sep)

    def _ball(self, p: App.Vector, color, r: float) -> None:
        c = self.coin
        sep = c.SoSeparator()
        m = c.SoMaterial()
        m.diffuseColor.setValue(*color)
        m.emissiveColor.setValue(*color)
        sep.addChild(m)
        tr = c.SoTranslation()
        tr.translation.setValue(p.x, p.y, p.z)
        sep.addChild(tr)
        sp = c.SoSphere()
        sp.radius = self.h * r
        sep.addChild(sp)
        self.root.addChild(sep)

    def _tag(self, p: App.Vector, out: App.Vector, text: str, color, dist: float = 6) -> None:
        """短标签：屏幕对齐的文字（SoText2，从哪个方向看都不反、字号固定），引线连到落点。只用 ASCII（三维文字字体没有中文）。"""
        x, y = PV.default_plane(out)
        o = out - (x.cross(y)) * out.dot(x.cross(y))
        o = PV._unit(o) if o.Length > 1e-6 else y
        anchor = p + o * (self.h * dist)
        c = self.coin
        sep = c.SoSeparator()
        m = c.SoMaterial()                      # 字用深色（彩色字压在同色面上看不清），引线用角色颜色
        m.diffuseColor.setValue(*TEXT_INK)
        m.emissiveColor.setValue(*TEXT_INK)
        sep.addChild(m)
        tr = c.SoTranslation()
        tr.translation.setValue(anchor.x, anchor.y, anchor.z)
        sep.addChild(tr)
        font = c.SoFont()
        font.name = "DejaVu Sans:Bold"
        font.size = self.font_px
        sep.addChild(font)
        t = c.SoText2()
        t.string = text
        sep.addChild(t)
        self.root.addChild(sep)
        self._leader(anchor, p, color)

    def _arrow(self, p: App.Vector, d: App.Vector, color) -> None:
        """方向箭头：箭尖落在 p，沿 d 指向 p（夹紧、支承力的方向）。"""
        d = PV._unit(d)
        L = self.h * 6
        tail = p - d * L
        c = self.coin
        sep = c.SoSeparator()
        m = c.SoMaterial()
        m.diffuseColor.setValue(*color)
        m.emissiveColor.setValue(*color)
        sep.addChild(m)
        st = c.SoDrawStyle()
        st.lineWidth = 4
        sep.addChild(st)
        co = c.SoCoordinate3()
        co.point.setValues(0, 2, [(tail.x, tail.y, tail.z), (p.x, p.y, p.z)])
        sep.addChild(co)
        sep.addChild(c.SoLineSet())
        cone = c.SoSeparator()                   # 箭头：圆锥（默认沿 +y），转到 d
        tr = c.SoTransform()
        tip = p - d * (self.h * 0.8)
        tr.translation.setValue(tip.x, tip.y, tip.z)
        tr.rotation.setValue(c.SbRotation(c.SbVec3f(0, 1, 0), c.SbVec3f(d.x, d.y, d.z)))
        cone.addChild(tr)
        cn = c.SoCone()
        cn.bottomRadius = self.h * 0.6
        cn.height = self.h * 1.6
        cone.addChild(cn)
        sep.addChild(cone)
        self.root.addChild(sep)

    def _axis(self, a: App.Vector, b: App.Vector, color) -> None:
        """过 a、b 的直线，两头画到零件包围盒外一点（外推轴线）。"""
        d = PV._unit(b - a)
        bb = self.obj.Shape.BoundBox
        ts = [(App.Vector(x, y, z) - a).dot(d) for x in (bb.XMin, bb.XMax) for y in (bb.YMin, bb.YMax)
              for z in (bb.ZMin, bb.ZMax)]
        p0, p1 = a + d * (min(ts) - self.h * 2), a + d * (max(ts) + self.h * 2)
        c = self.coin
        sep = c.SoSeparator()
        m = c.SoMaterial()
        m.diffuseColor.setValue(*color)
        m.emissiveColor.setValue(*color)
        sep.addChild(m)
        st = c.SoDrawStyle()
        st.lineWidth = 3
        st.linePattern = 0xF0F0                      # 虚线
        sep.addChild(st)
        co = c.SoCoordinate3()
        co.point.setValues(0, 2, [(p0.x, p0.y, p0.z), (p1.x, p1.y, p1.z)])
        sep.addChild(co)
        sep.addChild(c.SoLineSet())
        self.root.addChild(sep)
