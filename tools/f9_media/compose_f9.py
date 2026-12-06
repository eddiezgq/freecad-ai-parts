"""A4b 汇报视频与图：render_f9 出的 FreeCAD 画面 + 受力、结果、总结三张卡，约 50 秒。

    python tools/f9_media/lshs_f9.py                                  # 先算
    （FreeCAD 里）tools/f9_media/render_f9.py <目录>                    # 再出画面
    python -m tools.f9_media.compose_f9 <目录>                         # 合成 a4b_f9.mp4 和各张卡
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from tools.a4_media.compose_a4 import COL, FPS, GREY, HH, INK, NAVY, WORD, W
from tools.f9_media import lshs_f9 as H
from tools.fixture_media.compose import font

TITLE = "A4b 夹具刚度与零件变形（F9）：散热器 LS-HS"


def legend(d: ImageDraw.ImageDraw, vmax: float, label: str, x: int = W - 560, y: int = 90) -> None:
    """色标：−vmax 蓝 … 0 灰 … +vmax 红（与 FreeCAD 里着色同一套颜色），单位 mm"""
    from freecad_addon.core.deform_colors import diverging

    n = 400
    cols = diverging([-vmax + 2 * vmax * k / (n - 1) for k in range(n)], vmax)
    for k, c in enumerate(cols):
        d.line([x + k, y + 40, x + k, y + 70], fill=tuple(int(255 * v) for v in c))
    d.rectangle([x, y + 40, x + n, y + 70], outline=(120, 120, 120))
    d.text((x, y), label, font=font(26), fill=INK)
    for v, xx in ((-vmax, x), (0.0, x + n // 2), (vmax, x + n)):
        t = f"{v:+.3f}" if v else "0"
        d.text((xx - d.textlength(t, font=font(24)) / 2, y + 76), t, font=font(24), fill=INK)


def card(im: Image.Image, lines: list[str], key: tuple[float, str] | None = None) -> Image.Image:
    base = Image.new("RGB", (W, HH), (245, 245, 245))
    im = im.convert("RGB")
    s = min(W / im.width, (HH - 64 - 20 - 48 * len(lines)) / im.height)
    im = im.resize((int(im.width * s), int(im.height * s)))
    base.paste(im, ((W - im.width) // 2, 64))
    d = ImageDraw.Draw(base)
    d.rectangle([0, 0, W, 64], fill=NAVY)
    d.text((24, 12), TITLE, font=font(32), fill=(255, 255, 255))
    h = 20 + 48 * len(lines)
    d.rectangle([0, HH - h, W, HH], fill=NAVY)
    for i, t in enumerate(lines):
        d.text((24, HH - h + 10 + 48 * i), t, font=font(32), fill=(255, 255, 255))
    if key:
        legend(d, *key)
    return base


def table(head: str, cols: list[str], rows: list[list[str]], widths: list[int], status: list[str] | None = None) -> Image.Image:
    im = Image.new("RGB", (sum(widths) + 120, 170 + 76 * len(rows)), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.text((60, 36), head, font=font(40), fill=INK)
    x0 = 60
    for c, w in zip(cols, widths, strict=True):
        d.text((x0, 110), c, font=font(30), fill=GREY)
        x0 += w
    d.line([60, 152, sum(widths) + 60, 152], fill=(200, 200, 200), width=2)
    for i, row in enumerate(rows):
        y = 168 + 76 * i
        x0 = 60
        for j, (c, w) in enumerate(zip(row, widths, strict=True)):
            if status and j == len(row) - 1:
                st = status[i]
                d.rounded_rectangle([x0, y - 4, x0 + 150, y + 48], 10, fill=COL[st])
                t = WORD[st]
                d.text((x0 + 75 - d.textlength(t, font=font(30)) / 2, y + 4), t, font=font(30), fill=(255, 255, 255))
            else:
                d.text((x0, y + 4), c, font=font(30), fill=INK)
            x0 += w
    return im


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "f9media")
    doc = json.loads((H.OUT / "ls_hs_f9.json").read_text(encoding="utf-8"))
    r = doc["result"]
    last = r["levels"][-1]
    pts_c = last["clamp"]["points"]
    pts_f = last["full"]["points"]
    rows = []
    for n in ("A1", "A2", "A3", "B1", "B2", "C1"):
        c, f = pts_c[n], pts_f[n]
        tc = (sum(x * x for x in c["tangential_n"]) ** 0.5)
        rows.append([n, f"{c['normal_n']:.0f}", f"{tc:.0f}", f"{f['normal_n']:.0f}",
                     "在滑" if n in (last["full"].get("sliding") or []) else "粘着"])
    forces = table(f"各定位点受力（N，网格 {last['mesh_size_mm']:g} mm）：只夹紧 / 夹紧 + 切削",
                   ["点", "只夹紧 法向", "只夹紧 切向", "加切削 法向", "加切削后"], rows, [160, 320, 320, 320, 260])
    forces.save(out / "f9_forces.png")
    rows, st = [], []
    for m in r["machined"]:
        f = m["findings"][0]
        rows.append([m["name"].split("（")[0], f"{m['tol_mm']}", " / ".join(f"{x:.4f}" for x in m["levels_cutting_mm"]) if m.get("cut_applies", True) else "—（另一道工步）",
                     " / ".join(f"{x:.4f}" for x in m["levels_springback_mm"]), ""])
        st.append(f["status"])
    res = table("加工面变形（mm；网格 " + " / ".join(f"{h:g}" for h in doc["mesh_sizes_mm"]) + " mm 三层）",
                ["加工面", "公差", "让刀（三层）", "回弹（三层）", "判定"], rows, [260, 160, 560, 560, 220], st)
    res.save(out / "f9_results.png")
    summary = Image.new("RGB", (1800, 900), (255, 255, 255))
    d = ImageDraw.Draw(summary)
    items = [("PR① 格式", "ADR-0184：点弹簧支承、片上的力、元件刚度参数"),
             ("PR② 引擎", "零件当刚体的弹性接触分力：只推不拉、摩擦、预载、刚度范围逐角点"),
             ("PR③ 有限元", "CalculiX 点弹簧 + 接触迭代：静定 F/3 误差 < 0.1 %、离开、预载对照手算"),
             ("PR④ 变形", "让刀、回弹进 F7 精度预算；三层网格收敛才定案；FreeCAD 里着色显示"),
             ("判定", "全在确定性代码里；定位误差没给就按缺数据判，不猜")]
    for i, (a, b) in enumerate(items):
        d.text((90, 110 + 140 * i), a, font=font(44), fill=INK)
        d.text((420, 116 + 140 * i), b, font=font(34), fill=GREY)
    summary.save(out / "f9_summary.png")

    meta = json.loads((out / "shots.json").read_text(encoding="utf-8"))
    side = next(m for m in r["machined"] if m["name"] == H.MACHINED[0]["name"])
    seq = out / "seq"
    seq.mkdir(exist_ok=True)
    for f in seq.glob("*.png"):
        f.unlink()
    n = 0

    def hold(im: Image.Image, sec: float) -> None:
        nonlocal n
        for _ in range(int(FPS * sec)):
            im.save(seq / f"s{n:05d}.png")
            n += 1

    ov = card(Image.open(out / "f9_overview.png"), [
        "散热器 6061-T6，底板 6 mm、8 片筋 2 mm 厚 30 mm 高；3-2-1 定位（黄锥）、四个压板各 1500 N、两个侧推各 500 N",
        f"侧铣第 3 片筋，切削力 (0, −50, −30) N（红箭头）；颜色 = 切削引起的沿筋侧面法向位移，形状放大 {meta['scale_cut']:.0f} 倍"],
        key=(meta["vmax_cut_mm"], "切削引起的位移（沿 −y，mm）"))
    ov.save(out / "card_f9_overview.png")
    hold(ov, 6)
    cap = ["转一圈看：筋被切削力推弯，根部连着底板不动；定位点、压板处底板几乎不动"]
    for k in range(meta["frames"]):
        card(Image.open(out / "frames" / f"o{k:04d}.png"), cap, (meta["vmax_cut_mm"], "切削引起的位移（沿 −y，mm）")).save(
            seq / f"s{n:05d}.png")
        n += 1
    front = card(Image.open(out / "f9_cut_front.png"), [
        f"让刀：切削力下筋侧面沿法向最大退让 {abs(side['cutting_mm']):.4f} mm（最细网格），筋厚就差这么多",
        "手算：全长 120 mm 均分受力的悬臂 0.082 mm；集中力只由约 60 mm 宽的一段承担，约大一倍"],
        key=(meta["vmax_cut_mm"], "切削引起的位移（沿 −y，mm）"))
    front.save(out / "card_f9_cut_front.png")
    hold(front, 7)
    cl = card(Image.open(out / "f9_clamp.png"), ["只夹紧时零件的变形（放大显示）：加工时被切平的面，松开后回弹成这个形状的反面",
                                                 "回弹 = 夹紧下加工面形状误差（扣掉最小二乘平面后的极差）"],
              key=(meta["vmax_clamp_mm"], "只夹紧的竖直位移（mm）"))
    cl.save(out / "card_f9_clamp.png")
    hold(cl, 7)
    hold(card(forces, ["侧面定位点靠侧推压住；压紧时零件下沉，侧面点会顺着侧面滑一点（摩擦系数 0.15）",
                       "摩擦按回映法 + Anderson 加速迭代；反力平衡每步都核（千分之一）"]), 8)
    hold(card(res, ["筋侧面：让刀 + 回弹 0.17 mm，定位误差没给也已超 0.05 → 不通过；筋顶面回弹三层越加密越大、没收敛 → 只作估计、判不了",
                    "判法：≤ 公差/3 通过、≤ 公差 提醒、> 公差 不通过；缺的数不猜，按 0 算已超才判不通过"]), 9)
    hold(card(summary, ["数值是示例（示例工序、示例切削力和公差），判定全在确定性代码里"]), 7)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(seq / "s%05d.png"),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23", str(out / "a4b_f9.mp4")], check=True)
    print("frames", n, "seconds", n / FPS)


if __name__ == "__main__":
    main()
