"""B1c-2 汇报图与短视频：逐道定位误差分类总览、合件工序 70 在机测量外推、底面 A 作基准的下限。读 examples/process/wqls_hsg_f7.json。

    python -m tools.process_hsg.compose_b1c2 <输出目录>
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from tools.a4_media.compose_a4 import FPS, GREY, HH, INK, NAVY, W
from tools.fixture_media.compose import font

ROOT = Path(__file__).resolve().parents[2]
REC = ROOT / "examples" / "process" / "wqls_hsg_f7.json"
TITLE = "B1c-2 机壳逐道定位误差：按做出要求的那一步、按它用的基准算"
COL = {"pass": (40, 130, 70), "unknown": (120, 60, 150), "fail": (190, 40, 40), "warn": (200, 110, 20),
       "not_applicable": (150, 150, 150)}
ST = {"pass": "通过", "unknown": "判不了", "fail": "不通过", "warn": "提醒", "not_applicable": "不适用"}
CLS = [("same_setup", "同一次装夹（定位误差 0）"), ("measured", "在机测量（测头测出针杆轴线）"), ("coincident", "基准重合（底面 A 放在支承上）"),
       ("chain", "基准不重合（交 B1c-3）"), ("unrelated", "与定位无关（粗糙度、配合、形状）"), ("text", "只有文字说明")]


def frame(lines):
    im = Image.new("RGB", (W, HH), (248, 248, 248))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 64], fill=NAVY)
    d.text((24, 12), TITLE, font=font(32), fill="white")
    h = 20 + 48 * len(lines)
    d.rectangle([0, HH - h, W, HH], fill=NAVY)
    for i, t in enumerate(lines):
        d.text((24, HH - h + 10 + 48 * i), t, font=font(30), fill="white")
    return im, d


def overview(rec):
    rows = rec["rows"]
    im, d = frame(["68 条要求逐条分类：同一次装夹 17 条定位误差 0；在机测量 2 条算出 23%、16%（工序 70 有待定项 Q10，暂判不了）",
                   "底面 A 作基准的 5 条缺支承数据判不了；说明类 11 条只有文字，列进缺数据清单"])
    x0, y0, bw = 620, 110, 1180
    n_max = max(sum(1 for r in rows if r["class"] == c) for c, _ in CLS)
    for i, (c, txt) in enumerate(CLS):
        y = y0 + 92 * i
        d.text((40, y + 8), txt, font=font(28), fill=INK)
        x = x0
        for st in ("pass", "warn", "fail", "unknown", "not_applicable"):
            n = sum(1 for r in rows if r["class"] == c and r["status"] == st)
            if not n:
                continue
            w = max(bw * n / n_max, 170)
            d.rectangle([x, y, x + w, y + 56], fill=COL[st])
            d.text((x + 10, y + 12), f"{n} {ST[st]}", font=font(26), fill="white")
            x += w
        if x == x0:
            d.text((x0 + 10, y + 12), "0", font=font(26), fill=GREY)
    return im


def probe(rec):
    by = {r["char"]: r for r in rec["rows"]}
    c1, c2 = by["p:C1"], by["p:C2"]
    im, d = frame(["针杆轴线由两个塞规测点（z 30、z 190）定；旋梭轴孔在 z −21.5、上轴孔在 z 200，误差外推放大 1.64、1.13 倍",
                   f"针杆孔对旋梭轴孔 Ø{c1['delta_mm']:.4f}（{c1['ratio']:.0%}），对上轴孔 Ø{c2['delta_mm']:.4f}（{c2['ratio']:.0%}）；公差 Ø0.05"])
    zx = lambda z: 980 - (z + 40) * 3.3
    ax = 520
    d.line([ax, zx(-40), ax, zx(220)], fill=GREY, width=3)
    for z in (-21.5, 0, 30, 100, 190, 200):
        d.line([ax - 8, zx(z), ax + 8, zx(z)], fill=GREY, width=2)
        d.text((ax - 120, zx(z) - 14 + (-14 if z == 200 else 14 if z == 190 else 0)), f"z {z:g}", font=font(24), fill=GREY)
    d.line([ax, zx(30), ax, zx(190)], fill=(40, 90, 170), width=8)
    d.line([ax, zx(-21.5), ax, zx(30)], fill=(200, 110, 20), width=5)
    d.line([ax, zx(190), ax, zx(200)], fill=(200, 110, 20), width=5)
    for z, t in ((30, "下塞规测点"), (190, "上塞规测点")):
        d.ellipse([ax - 14, zx(z) - 14, ax + 14, zx(z) + 14], fill=(40, 90, 170))
        d.text((ax + 30, zx(z) - 16 + (26 if z > 100 else 0)), t + "：定心 ±0.002、测头 ±0.0015", font=font(26), fill=(40, 90, 170))
    for z, t in ((-21.5, f"旋梭轴孔：系数 1.32 + 0.32 = 1.64 → Ø{c1['delta_mm']:.4f}"),
                 (200, f"上轴两孔：系数 0.06 + 1.06 = 1.13 → Ø{c2['delta_mm']:.4f}")):
        d.rectangle([ax - 12, zx(z) - 12, ax + 12, zx(z) + 12], outline=(200, 110, 20), width=4)
        d.text((ax + 30, zx(z) - 16 - (34 if z > 100 else 0)), t, font=font(26), fill=(200, 110, 20))
    d.text((1180, 150), "只算 y 方向（测出的轴线只定 y）", font=font(26), fill=INK)
    d.text((1180, 200), "极值法：各项半宽 × |系数| 相加", font=font(26), fill=INK)
    d.text((1180, 250), "机床、镗杆、热漂移、夹紧变形不是定位误差", font=font(26), fill=INK)
    d.text((1180, 300), "问渠用平方和开方（1.36 / 1.06），B1c-4 对照", font=font(26), fill=GREY)
    return im


def plane(rec):
    by = {r["char"]: r for r in rec["rows"]}
    im, d = frame(["底面 A 放在支承钉上：各支承各自 ±（A 的平面度 0.05 / 2 + 等高 / 2），支承位置、等高问渠没给 → 判不了",
                   "光 A 的平面度一项，三条高度尺寸至少占掉一半公差，超过 1/3，不会判通过（问渠同一项按 0.02 估）"])
    items = [("l:C6", "下件 顶面到 A 62 ± 0.05"), ("p:C9", "合件 上轴中心高 262 ± 0.05"), ("p:C15", "合件 旋梭轴孔高 40.5 ± 0.05")]
    x0, bw = 700, 1000
    for i, (k, t) in enumerate(items):
        r = by[k]
        y = 130 + 120 * i
        d.text((40, y + 10), t, font=font(28), fill=INK)
        T = r["tol_mm"]
        d.rectangle([x0, y, x0 + bw, y + 56], outline=GREY, width=2)
        d.rectangle([x0, y, x0 + bw * r["lower_mm"] / T, y + 56], fill=COL["unknown"])
        d.text((x0 + 12, y + 12), f"至少 {r['lower_mm']:.3f}（{r['lower_mm'] / T:.0%}）", font=font(26), fill="white")
        xt = x0 + bw / 3
        d.line([xt, y - 8, xt, y + 64], fill=(200, 110, 20), width=4)
    d.text((x0 + bw / 3 - 60, 500), "T/3 通过线", font=font(24), fill=(200, 110, 20))
    d.text((40, 560), "下件 C4、C9（对 A 平行度 0.03）：要支承间距和面的范围，判不了", font=font(26), fill=INK)
    d.text((40, 610), "交问渠：FX-HSG-L-20、FX-HSG-P-70 支承钉位置与等高；下件工序 20、50 与合件工序 60 用哪种销（Q4）", font=font(26), fill=INK)
    d.text((40, 660), "说明类合件 C24（合箱找正 Ø0.1）按问渠四项约占 66%，建议改成结构化位置度，交 Eddie 定", font=font(26), fill=INK)
    return im


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rec = json.loads(REC.read_text(encoding="utf-8"))
    frames = [(overview(rec), 9), (probe(rec), 10), (plane(rec), 10)]
    for i, (im, _) in enumerate(frames, 1):
        im.save(out / f"b1c2_{i}.png")
    seq = out / "seq"
    seq.mkdir(exist_ok=True)
    for f in seq.glob("*.png"):
        f.unlink()
    n = 0
    for im, sec in frames:
        for _ in range(int(FPS * sec)):
            im.save(seq / f"s{n:05d}.png")
            n += 1
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(seq / "s%05d.png"), "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-crf", "23", str(out / "b1c2_f7.mp4")], check=True)
    print(n / FPS)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
