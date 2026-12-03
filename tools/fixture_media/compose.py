"""阶段汇报的成品（ADR-0164）：给 render.py 出的帧加中文标题和字幕、编成 MP4，并拼 5 个零件的总览图（带图例）。
要 Pillow、ffmpeg 和中文字体（Noto Sans CJK）。

    python3 tools/fixture_media/compose.py <输出目录> [标题]
"""

from __future__ import annotations

import glob
import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

FILES = ["box-a", "box-b", "box-c", "plate-d", "plate-e"]
LEGEND = [((80, 82, 88), "孔系底板"), ((51, 115, 204), "支承块 / 垫块"), ((242, 153, 38), "定位板"),
          ((217, 115, 26), "挡块"), ((204, 38, 38), "压板（立柱 + 压臂）"), ((242, 217, 77), "零件（半透明）"),
          ((0, 204, 0), "定位点"), ((230, 0, 230), "压紧点")]


def font(size: int):
    cands = (glob.glob("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
             + glob.glob("/usr/share/fonts/**/*CJK*.tt[cf]", recursive=True))
    if not cands:
        raise SystemExit("没有中文字体（Noto Sans CJK）")
    return ImageFont.truetype(cands[0], size)


def captions(out: Path, title: str) -> None:
    caps = json.loads((out / "captions.json").read_text(encoding="utf-8"))
    big = font(30)
    (out / "cap").mkdir(exist_ok=True)
    for i, c in enumerate(caps):
        im = Image.open(out / "frames" / f"f{i:04d}.png").convert("RGB")
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, im.width, 60], fill=(30, 40, 60))
        d.text((20, 12), title, font=big, fill=(255, 255, 255))
        d.rectangle([0, im.height - 64, im.width, im.height], fill=(245, 245, 245))
        d.text((20, im.height - 52), c, font=big, fill=(20, 20, 20))
        im.save(out / "cap" / f"f{i:04d}.png")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", "12", "-i", str(out / "cap" / "f%04d.png"),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "22", str(out / "fixture_box_a.mp4")],
                   check=True)


def overview(out: Path, heading: str) -> None:
    summ = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    big, small = font(30), font(22)
    W, H = 800, 500
    sheet = Image.new("RGB", (W * 3, H * 2 + 80), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    d.text((20, 20), heading, font=big, fill=(20, 20, 20))
    for k, (f, s) in enumerate(zip(FILES, summ, strict=True)):
        im = Image.open(out / f"{f}.png").convert("RGB")
        box = ImageChops.difference(im, Image.new("RGB", im.size, (255, 255, 255))).getbbox()
        im = im.crop((max(0, box[0] - 30), max(0, box[1] - 30), min(im.width, box[2] + 30),
                      min(im.height, box[3] + 30)))
        im.thumbnail((W - 20, H - 70))
        x, y = (k % 3) * W, 80 + (k // 3) * H
        sheet.paste(im, (x + (W - im.width) // 2, y + 60))
        d.text((x + 20, y + 8), f"{s[0]}：{s[1]}", font=small, fill=(20, 20, 20))
        d.text((x + 20, y + 34), f"{sum(s[3].values())} 件（含底板）；零件离底板 {s[5][3]:g} mm", font=small,
               fill=(90, 90, 90))
    x, y = 2 * W, 80 + H
    d.text((x + 30, y + 20), "图例", font=big, fill=(20, 20, 20))
    for i, (c, t) in enumerate(LEGEND):
        d.rectangle([x + 30, y + 75 + i * 46, x + 60, y + 105 + i * 46], fill=c)
        d.text((x + 75, y + 75 + i * 46), t, font=small, fill=(20, 20, 20))
    sheet.save(out / "overview.png")


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "fixture_media")
    title = sys.argv[2] if len(sys.argv) > 2 else "问渠 CAD · AI 组合夹具（ADR-0164）"
    captions(out, title)
    overview(out, "AI 为 5 个测试零件提的第一个装夹方案与程序校核结果")
    print(f"视频 {out / 'fixture_box_a.mp4'}、总览 {out / 'overview.png'}")
