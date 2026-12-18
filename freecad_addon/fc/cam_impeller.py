"""叶轮流道五轴加工：从 FreeCAD 的面取几何（ADR-0261，对标清单 C10）。

- `hub_frame(hub)`：轮毂面（平面、圆锥、圆柱、球、圆环、回转面）→ 叶轮轴（`analysis.cam.impeller.Frame`）。
- `wall_grid(face, hub, nf, ns)`：叶片面 → 网格 P[i, j]、法向 N[i, j]（i 沿流向、j 从轮毂到叶尖；法向是实体面的外法向，朝流道）。
  叶片面被轮毂、叶尖修剪过：每个流向站位沿展向参数找面内的那一段（取样 + 两头二分）。
- `hub_project(hub, P)`：点投到轮毂面上 → (点, 外法向, 在不在面内)。
- `face_signatures(shape, fr)`：零件各面的（半径, 转角, 轴向, 面积），给叶片数自动判断用。
长度 mm；需要 FreeCAD。
"""

from __future__ import annotations

import numpy as np

from analysis.cam import impeller as IMP


def _v(p):
    return np.array([p.x, p.y, p.z], float)


def hub_frame(hub) -> IMP.Frame:
    import Part

    s = hub.Surface
    if isinstance(s, Part.Plane):
        circ = [e.Curve for e in hub.Edges if isinstance(getattr(e, "Curve", None), Part.Circle)]
        if not circ:
            raise IMP.ImpellerError("轮毂面是平面，但面上没有圆边，定不出叶轮轴（点回转的轮毂面）")
        c = max(circ, key=lambda x: x.Radius)
        return IMP.Frame.make(_v(c.Center), _v(c.Axis))
    if isinstance(s, (Part.Cone, Part.Cylinder)):
        return IMP.Frame.make(_v(s.Center), _v(s.Axis))
    if isinstance(s, Part.Sphere):
        raise IMP.ImpellerError("轮毂面是球面，回转轴定不唯一（点圆锥、回转面这类轮毂）")
    if isinstance(s, Part.Toroid):
        return IMP.Frame.make(_v(s.Center), _v(s.Axis))
    if isinstance(s, Part.SurfaceOfRevolution):
        return IMP.Frame.make(_v(s.Location), _v(s.Direction))
    raise IMP.ImpellerError(f"轮毂面要是回转面（平面、圆锥、圆柱、圆环、回转面），这个是 {type(s).__name__}")


def _hub_dist(hub, p) -> float:
    import Part

    return float(hub.distToShape(Part.Vertex(*p))[0])


def wall_grid(face, hub, nf: int = 41, ns: int = 11, probe: int = 41, iters: int = 14):
    """叶片面 → (P nf'×ns×3, N 同形状)；展向是两头离轮毂远近差得多的那个参数方向"""
    u0, u1, v0, v1 = face.ParameterRange
    mid = lambda u, v: _v(face.valueAt(u, v))
    um, vm = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
    dv = abs(_hub_dist(hub, mid(um, v0)) - _hub_dist(hub, mid(um, v1)))
    du = abs(_hub_dist(hub, mid(u0, vm)) - _hub_dist(hub, mid(u1, vm)))
    span_v = dv >= du
    flow = (u0, u1) if span_v else (v0, v1)
    span = (v0, v1) if span_v else (u0, u1)
    uv = (lambda a, b: (a, b)) if span_v else (lambda a, b: (b, a))
    inside = lambda a, b: face.isInside(face.valueAt(*uv(a, b)), 1e-6, True)
    # 展向哪头是叶根：在面中间的站位上比两头离轮毂的远近
    a_m = 0.5 * (flow[0] + flow[1])
    ss = np.linspace(*span, probe)
    ins = [s for s in ss if inside(a_m, s)]
    if len(ins) < 2:
        ins = [span[0], span[1]]
    root_low = _hub_dist(hub, mid(*uv(a_m, ins[0]))) <= _hub_dist(hub, mid(*uv(a_m, ins[-1])))
    P, N, L = [], [], []
    for a in np.linspace(*flow, nf):
        flags = [inside(a, s) for s in ss]
        best, cur = None, None
        for k, fl in enumerate(flags):
            if fl:
                cur = (cur[0], k) if cur else (k, k)
                if best is None or cur[1] - cur[0] > best[1] - best[0]:
                    best = cur
            else:
                cur = None
        if best is None or best[1] == best[0]:
            continue
        lo, hi = ss[best[0]], ss[best[1]]
        if best[0] > 0:
            b0, b1 = ss[best[0] - 1], lo
            for _ in range(iters):
                m = 0.5 * (b0 + b1)
                b0, b1 = (b0, m) if inside(a, m) else (m, b1)
            lo = b1
        if best[1] < probe - 1:
            b0, b1 = hi, ss[best[1] + 1]
            for _ in range(iters):
                m = 0.5 * (b0 + b1)
                b0, b1 = (m, b1) if inside(a, m) else (b0, m)
            hi = b0
        sv = np.linspace(lo, hi, ns) if root_low else np.linspace(hi, lo, ns)
        row = [face.valueAt(*uv(a, s)) for s in sv]
        nrm = [face.normalAt(*uv(a, s)) for s in sv]
        P.append([_v(p) for p in row])
        N.append([_v(n) for n in nrm])
        L.append(sum((row[k + 1] - row[k]).Length for k in range(ns - 1)))
    if len(P) < 3:
        raise IMP.ImpellerError("叶片面上取不出网格（面太小，或者点的不是叶片面）")
    P, N, L = np.array(P), np.array(N), np.array(L)
    keep = L >= 0.3 * L.max()                     # 前缘、后缘倒圆处展向很短的站位不要
    return P[keep], N[keep]


def hub_project(hub, P):
    """点 → 轮毂面上最近点、外法向、在不在面内"""
    import FreeCAD as App

    s = hub.Surface
    Q, Nn, ok = [], [], []
    for p in np.atleast_2d(P):
        u, v = s.parameter(App.Vector(*map(float, p)))
        q = s.value(u, v)
        Q.append(_v(q))
        Nn.append(_v(hub.normalAt(u, v)))
        ok.append(bool(hub.isInside(q, 1e-4, True)))
    return np.array(Q), np.array(Nn), np.array(ok)


def face_signatures(shape, fr: IMP.Frame) -> list[tuple[float, float, float, float]]:
    out = []
    for f in shape.Faces:
        c = _v(f.CenterOfMass)
        r, th, za = IMP.to_cyl(c[None], fr)
        out.append((float(r[0]), float(th[0]), float(za[0]), float(f.Area)))
    return out
