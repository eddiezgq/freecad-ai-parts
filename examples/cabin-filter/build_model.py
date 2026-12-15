"""汽车空调滤芯参数化模型（ADR-0259 第④步，M52）：框架（含底边防潮挡水带）+ 褶包（粗效无纺布、椰壳活性炭、H13 熔喷
三层各一个实体）+ 褶包两端热熔胶封边 + 褶沟里的打褶胶线 + 上游密封条，出 STEP。

尺寸单位 mm。缺省尺寸是特斯拉 Model 3 / Model Y 座舱滤芯（OE 1107681-00-A）的安装尺寸
244 × 143 × 32（MANN-FILTER FP 25 015 目录，2026-12-15 查）；最终尺寸由代工厂测绘后改参数。
褶数缺省 35：ADR-0259 第③步用公开滤材数据扫褶数（三层总厚 1.28 mm，12-15 重算），20→35 褶压降单调下降，35 褶 250 m³/h 时约 261 Pa。
滤材厚度：粗效 PP 纺粘 0.25（三井化学 PS-104，20 g/m²）、椰壳炭层 0.73（Ahlstrom SafeCabin 80 HC）、H13 驻极熔喷 0.30（概念值）。

坐标：x 沿 244 宽（褶在 x 方向排列）、y 沿 143 高（褶的折线方向）、z 沿气流（z = 0 是上游面）。
防潮挡水带：装车后在下的那条边（y = 0）框壁加厚成实心挡水带，褶包整体抬高，让滤材离开积水区；
不往安装外形外伸（外伸会装不进原车滤芯槽）。挡水带高度是概念值，由淋水试验定，挡水带表面另做疏水处理。

用法：python examples/cabin-filter/build_model.py [输出.step] [--pleats N]
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

DEFAULT = {
    "width_mm": 244.0, "height_mm": 143.0, "depth_mm": 32.0,
    "frame_wall_mm": 2.0,
    "pleats": 35, "pleat_height_mm": 30.0, "media_thickness_mm": 1.28,
    "prefilter_thickness_mm": 0.25, "carbon_thickness_mm": 0.73, "end_glue_mm": 1.5,
    "bead_rows": 3, "bead_width_mm": 1.5,
    "seal_width_mm": 5.0, "seal_height_mm": 2.0,
    "bottom_band_mm": 6.0,
}


def build(out_step, p=None):
    """生成 STEP；返回 {"volumes": {部件: 个数}, "media_area_m2", "area_ratio", "params"}"""
    from analysis.fea.geometry import _LOCK, _gmsh  # 与有限元、流体共用一个 gmsh 会话（全局状态）

    p = {**DEFAULT, **(p or {})}
    W, H, D, t = p["width_mm"], p["height_mm"], p["depth_mm"], p["frame_wall_mm"]
    n, hp, T = int(p["pleats"]), p["pleat_height_mm"], p["media_thickness_mm"]
    bb = p["bottom_band_mm"]
    if bb < t:
        raise ValueError("挡水带不能比框壁薄")
    wi, hi = W - 2 * t, H - t - bb
    pitch = wi / n
    if pitch / 2 <= 1.5 * T:
        raise ValueError("褶太密：半褶距要大于滤材厚度的 1.5 倍")
    sh = p["seal_height_mm"]
    Df = D - sh                                                    # 框架高 = 总厚 − 密封条（密封条在上游面，总厚仍是 D）
    if hp > Df:
        raise ValueError("褶高不能大于框架高度（总厚减密封条）")
    with _LOCK:
        gmsh = _gmsh()
        gmsh.clear()
        try:
            return _build(gmsh, p, out_step, W, H, D, t, n, hp, T, wi, hi, pitch, sh, Df, bb)
        finally:
            gmsh.clear()


def _build(gmsh, p, out_step, W, H, D, t, n, hp, T, wi, hi, pitch, sh, Df, bb):
    occ = gmsh.model.occ
    gmsh.model.add("cabin_filter")
    outer = occ.addBox(0, 0, sh, W, H, Df)
    inner = occ.addBox(t, bb, -1, wi, hi, D + 2)
    frame, _ = occ.cut([(3, outer)], [(3, inner)])
    z0 = sh + (Df - hp) / 2
    flank_len = math.hypot(pitch / 2, hp)
    Tp, Tc, gl = p["prefilter_thickness_mm"], p["carbon_thickness_mm"], p["end_glue_mm"]
    if not (0 < Tp and 0 < Tc and Tp + Tc < T):
        raise ValueError("粗效层、炭层厚度要大于 0，两者之和小于滤材总厚（余下是 H13 层）")
    if not 0 < gl < hi / 4:
        raise ValueError("端部封边胶厚度不合理")

    from shapely.geometry import LineString

    zv, zp = z0 + T / 2, z0 + hp - T / 2                         # 褶的中线：谷在迎风侧、峰在背风侧，滤材外缘正好是褶高 hp
    pts = [(t - pitch / 2, zp)]
    for i in range(n + 1):
        pts.append((t + i * pitch, zv))
        if i < n:
            pts.append((t + i * pitch + pitch / 2, zp))
    pts.append((t + n * pitch + pitch / 2, zp))
    mid = LineString(pts)

    def layer(d_lo, d_hi):
        """中线法向偏置 [d_lo, d_hi] 之间的一层滤材（负 = 迎风侧），折角为圆角（实物折痕是圆的），沿 y 拉伸后裁到框内"""
        c1 = list(mid.offset_curve(d_lo, quad_segs=4, join_style="round").coords)
        c2 = list(mid.offset_curve(d_hi, quad_segs=4, join_style="round").coords)
        ring = c1 + c2[::-1]
        tags = [occ.addPoint(x, bb, z) for x, z in ring]
        lines = [occ.addLine(tags[k], tags[(k + 1) % len(tags)]) for k in range(len(tags))]
        surf = occ.addPlaneSurface([occ.addCurveLoop(lines)])
        occ.translate([(2, surf)], 0, gl, 0)
        ext = occ.extrude([(2, surf)], 0, hi - 2 * gl, 0)       # 两端留给封边胶
        vol = [e for e in ext if e[0] == 3]
        clip = occ.addBox(t, bb, sh, wi, hi, Df)                 # 裁到框内，不与框壁干涉
        out, _ = occ.intersect(vol, [(3, clip)])
        return out
    pre = layer(-T / 2, -T / 2 + Tp)                             # 迎风面：粗效无纺布
    carbon = layer(-T / 2 + Tp, -T / 2 + Tp + Tc)                # 中间：椰壳颗粒活性炭
    hepa = layer(-T / 2 + Tp + Tc, T / 2)                        # 背风面：H13 驻极熔喷
    beads = []                                                    # 打褶胶线：每面 bead_rows 条热熔胶线，打褶后在褶沟里粘成隔条，保持褶距
    nb, bw = int(p["bead_rows"]), p["bead_width_mm"]
    if nb:
        from shapely.geometry import box as sbox

        gaps = sbox(t, z0 + 0.05, t + wi, z0 + hp - 0.05).difference(mid.buffer(T / 2, quad_segs=4))
        polys = [g for g in getattr(gaps, "geoms", [gaps]) if g.area > 0.2]
        for k in range(1, nb + 1):
            yk = bb + hi * k / (nb + 1) - bw / 2
            for g in polys:
                ring = list(g.exterior.coords)[:-1]
                tags = [occ.addPoint(x, yk, z) for x, z in ring]
                lines = [occ.addLine(tags[j], tags[(j + 1) % len(tags)]) for j in range(len(tags))]
                surf = occ.addPlaneSurface([occ.addCurveLoop(lines)])
                beads += [e for e in occ.extrude([(2, surf)], 0, bw, 0) if e[0] == 3]
    zg0 = sh + (Df - hp) / 2
    glue = [(3, occ.addBox(t, bb, zg0, wi, gl, hp)), (3, occ.addBox(t, bb + hi - gl, zg0, wi, gl, hp))]   # 褶包两端热熔胶封边
    seal_parts = []
    sw = p["seal_width_mm"]
    so = occ.addBox(0, 0, 0, W, H, sh)
    si = occ.addBox(sw, sw, -1, W - 2 * sw, H - 2 * sw, sh + 2)
    seal, _ = occ.cut([(3, so)], [(3, si)])
    seal_parts += seal
    occ.synchronize()
    groups = {"frame": frame, "prefilter_layer": pre, "carbon_layer": carbon, "hepa_layer": hepa, "end_glue": glue,
              "glue_beads": beads, "seal": seal_parts}
    if p.get("only"):                                             # 只导出某个零件（出零件 STEP / 渲染用）
        keep = {e for name in p["only"] for e in groups[name]}
        gmsh.model.occ.remove([e for ents in groups.values() for e in ents if e not in keep], recursive=True)
        gmsh.model.occ.synchronize()
        groups = {k: v for k, v in groups.items() if k in p["only"]}
    for name, ents in groups.items():
        g = gmsh.model.addPhysicalGroup(3, [e[1] for e in ents])
        gmsh.model.setPhysicalName(3, g, name)
    Path(out_step).parent.mkdir(parents=True, exist_ok=True)
    gmsh.write(str(out_step))
    area = 2 * n * flank_len * hi / 1e6
    return {"volumes": {k: len(v) for k, v in groups.items()}, "media_area_m2": area,
            "area_ratio": area / (wi * hi / 1e6), "pitch_mm": pitch, "params": p}


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    args = sys.argv[1:]
    params = {}
    if "--pleats" in args:
        i = args.index("--pleats")
        params["pleats"] = int(args[i + 1])
        del args[i:i + 2]
    out = args[0] if args else str(Path(__file__).with_name("cabin_filter.step"))
    print(json.dumps(build(out, params), ensure_ascii=False, indent=2))
