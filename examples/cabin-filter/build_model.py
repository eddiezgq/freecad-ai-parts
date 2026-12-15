"""汽车空调滤芯参数化模型（ADR-0259 第④步，M52）：框架 + 褶包 + 上游密封条 + 底边防潮挡水带，出 STEP。

尺寸单位 mm。缺省尺寸是特斯拉 Model 3 / Model Y 座舱滤芯（OE 1107681-00-A）的安装尺寸
244 × 143 × 32（MANN-FILTER FP 25 015 目录，2026-12-15 查）；最终尺寸由代工厂测绘后改参数。
褶数缺省 35：ADR-0259 第③步用公开滤材数据扫褶数，35 褶接近滤材厚度允许的上限、压降最低。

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
    "pleats": 35, "pleat_height_mm": 30.0, "media_thickness_mm": 1.03,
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
    ang = math.atan2(hp, pitch / 2)
    flanks = []
    for i in range(n):
        x0 = t + i * pitch
        for xa, za, rot in ((x0, z0, -ang), (x0 + pitch / 2, z0 + hp, ang)):   # 上升侧、下降侧
            b = occ.addBox(0, 0, -T / 2, flank_len + T, hi, T)
            occ.rotate([(3, b)], 0, 0, 0, 0, 1, 0, rot)
            occ.translate([(3, b)], xa, bb, za)
            flanks.append((3, b))
    pack, _ = occ.fuse(flanks[:1], flanks[1:])
    clip = occ.addBox(t, bb, sh, wi, hi, Df)                     # 褶包裁到框内，不与框壁干涉
    pack, _ = occ.intersect(pack, [(3, clip)])
    seal_parts = []
    sw = p["seal_width_mm"]
    so = occ.addBox(0, 0, 0, W, H, sh)
    si = occ.addBox(sw, sw, -1, W - 2 * sw, H - 2 * sw, sh + 2)
    seal, _ = occ.cut([(3, so)], [(3, si)])
    seal_parts += seal
    occ.synchronize()
    groups = {"frame": frame, "pleat_pack": pack, "seal": seal_parts}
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
