"""变型件（ADR-0260 S15）：由七个案例零件生成，用来验“旧方案搬到相似零件上”。**不是真实产品**，来源说明里写明由谁生成、怎么变的。

    python -m tools.fixture_m1.variants <STEP 目录> <变型 STEP 输出目录>

每个零件三种：整体放大 1.1 倍、缩小到 0.9 倍、沿长方向拉长约 15%（最长的不行试次长的）。拉长 = 在截面不变的一段切开、按切口截面补一段：
这一段里每个面都要顺着拉长方向是直的（平面的法向、圆柱的轴线分别与拉长方向垂直、平行），找不到就不做，写明原因。
只写几何文件（examples/fixtures/variants/）；生成的 STEP 不进仓库。
"""

from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

CASES = {"wqls_l": "examples/fixtures/m1/wqls_l_geometry.json",
         **{p: f"examples/fixtures/parts/{p}_geometry.json" for p in
            ("nist_ftc_09", "nist_ctc_03", "nist_ftc_06", "nist_ftc_11", "wq_lowershaft", "wq_takeuplever")}}
OUT = ROOT / "examples/fixtures/variants"
SCALES = {"up": 1.1, "down": 0.9}
STRETCH = 0.15                      # 拉长的比例（占最长边）
MIN_SPAN_MM = 0.5                   # 截面不变的一段至少这么长才切
KINDS = {"up": "整体放大 1.1 倍", "down": "整体缩小到 0.9 倍", "long": "沿长方向拉长约 15%"}


def _bbox(shape) -> tuple[tuple[float, ...], tuple[float, ...]]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, b, False, False)
    v = b.Get()
    return tuple(v[:3]), tuple(v[3:])


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return g.Mass()


def _solids(shape) -> list:
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    ex, out = TopExp_Explorer(shape, TopAbs_SOLID), []
    while ex.More():
        out.append(ex.Current())
        ex.Next()
    return out


def scaled(shape, k: float):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Pnt, gp_Trsf
    t = gp_Trsf()
    t.SetScale(gp_Pnt(0, 0, 0), k)
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def _straight(face, axis: int) -> bool:
    """这个面顺着坐标轴 axis 是直的（沿轴平移截面不变）"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_SurfaceType as ST
    s = BRepAdaptor_Surface(face)
    comp = lambda d: abs((d.X(), d.Y(), d.Z())[axis])
    if s.GetType() == ST.GeomAbs_Plane:
        return comp(s.Plane().Axis().Direction()) < 1e-7
    if s.GetType() == ST.GeomAbs_Cylinder:
        return comp(s.Cylinder().Axis().Direction()) > 1 - 1e-9
    return False


def constant_spans(shape, axis: int) -> list[tuple[float, float]]:
    """沿坐标轴截面不变的各段（从长到短）：把不直的面占的范围、直的面的两端都去掉，剩下的开区间。
    段里只剩直的面，两个直的面相交的棱也必然顺着轴走，不用另查"""
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    lo, hi = (b[axis] for b in _bbox(shape))
    bad, cuts = [], {lo, hi}
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        f = TopoDS.Face_s(ex.Current())
        a, b = (v[axis] for v in _bbox(f))
        cuts |= {a, b}
        if not _straight(f, axis):
            bad.append((a, b))
        ex.Next()
    cs = sorted(cuts)
    got = [(a, b) for a, b in itertools.pairwise(cs)
           if b - a >= MIN_SPAN_MM and not any(x < b - 1e-4 and y > a + 1e-4 for x, y in bad)]
    return sorted(got, key=lambda s: s[0] - s[1])


def stretched(shape, ratio: float = STRETCH):
    """沿长方向拉长 → (新实体, 说明)；做不了 → (None, 原因)。最长的方向不行试次长的（不短于最长的一半），一段切不成换下一段"""
    lo, hi = _bbox(shape)
    dims = [hi[k] - lo[k] for k in range(3)]
    axes = [k for k in sorted(range(3), key=lambda k: -dims[k]) if dims[k] >= max(dims) / 2]
    why = f"沿 {'、'.join('xyz'[k] for k in axes)} 方向没有截面不变、长 {MIN_SPAN_MM:g} mm 以上的一段，拉不了"
    for k in axes:
        for a, b in constant_spans(shape, k):
            new, why = _stretch_at(shape, lo, hi, k, (a + b) / 2, ratio)
            if new is not None:
                return new, why
    return None, why


def _stretch_at(shape, lo, hi, axis: int, c: float, ratio: float):
    """在 axis = c 切开、按切口截面补一段。按体积核对：两半加起来等于原来，多出来的 = 切口面积 × 拉长量"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Fuse
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Trsf, gp_Vec
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    add = float(round((hi[axis] - lo[axis]) * ratio))
    if add < 1:
        return None, "零件太小，拉长 15% 不到 1 mm"

    def slab(a: float, b: float):
        p, q = [v - 10 for v in lo], [v + 10 for v in hi]
        p[axis], q[axis] = a, b
        return BRepPrimAPI_MakeBox(gp_Pnt(*p), gp_Pnt(*q)).Shape()
    left = BRepAlgoAPI_Common(shape, slab(lo[axis] - 10, c)).Shape()
    right = BRepAlgoAPI_Common(shape, slab(c, hi[axis] + 10)).Shape()
    if abs(_volume(left) + _volume(right) - _volume(shape)) > 1e-4 * _volume(shape):
        return None, f"在 {'xyz'[axis]} = {c:.4g} 切不开（两半的体积加起来不等于原来）"
    d = [0.0, 0.0, 0.0]
    d[axis] = add
    t = gp_Trsf()
    t.SetTranslation(gp_Vec(*d))
    pieces = [left]
    end = BRepBuilderAPI_Transform(right, t, True).Shape()
    ex, area = TopExp_Explorer(left, TopAbs_FACE), 0.0
    while ex.More():
        f = TopoDS.Face_s(ex.Current())
        a, b = (v[axis] for v in _bbox(f))
        if abs(a - c) < 1e-5 and abs(b - c) < 1e-5:           # 切口上的面，往前拉一段
            pr = BRepPrimAPI_MakePrism(f, gp_Vec(*d)).Shape()
            area += _volume(pr) / add
            pieces.append(pr)
        ex.Next()
    pieces.append(end)                                        # 先左半、补的一段，再右半：每次合并的两块都挨着
    out = None
    for s in [s for x in pieces for s in _solids(x)]:         # 只拿里面的实体合并：拿复合体合并时 OCCT 有时给出空结果
        out = s if out is None else BRepAlgoAPI_Fuse(out, s).Shape()
    u = ShapeUpgrade_UnifySameDomain(out, True, True, False)
    u.Build()
    out = u.Shape()
    solids = _solids(out)
    want = _volume(shape) + area * add
    if len(solids) != 1 or not BRepCheck_Analyzer(out).IsValid() or abs(_volume(out) - want) > 1e-4 * want:
        return None, f"切开补一段后的实体不对（{len(solids)} 个实体，体积 {_volume(out):.0f}、应为 {want:.0f} mm³）"
    return solids[0], f"在 {'xyz'[axis]} = {c:.4g} 切开，补 {add:g} mm（原长 {hi[axis] - lo[axis]:.4g} mm）"


def write_step(shape, path: Path) -> None:
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))


def main(steps: str, out_steps: str) -> int:
    from tools.fixture_m1 import extract_part_occ as X
    Path(out_steps).mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    index = []
    for part, gpath in CASES.items():
        g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
        src = Path(steps) / g["step"]
        if X.sha256_file(str(src)) != g["step_sha256"]:
            raise SystemExit(f"{src} 与 {gpath} 记的指纹对不上")
        shape = X.load_step(str(src))
        for kind in ("up", "down", "long"):
            name = f"{part}-{kind}"
            if kind == "long":
                new, how = stretched(shape)
            else:
                new, how = scaled(shape, SCALES[kind]), KINDS[kind]
            row = {"id": name, "from": part, "kind": kind, "change": KINDS[kind], "how": how}
            if new is None:
                index.append({**row, "ok": False})
                print(name, "做不了：", how, flush=True)
                continue
            sp = Path(out_steps) / f"{name}.step"
            write_step(new, sp)
            geo = X.extract(str(sp), f"变型件，不是真实产品：由 {part}（{g['step']}，SHA-256 {g['step_sha256'][:8]}…）{how}，只用来验方法（ADR-0260 S15）")
            (OUT / f"{name}_geometry.json").write_text(json.dumps(geo, ensure_ascii=False) + "\n", encoding="utf-8")
            index.append({**row, "ok": True, "geometry": f"examples/fixtures/variants/{name}_geometry.json", "faces": len(geo["faces"]),
                          "faces_from": len(g["faces"])})
            print(name, how, len(g["faces"]), "→", len(geo["faces"]), "面", geo["bbox_mm"], flush=True)
    (OUT / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
