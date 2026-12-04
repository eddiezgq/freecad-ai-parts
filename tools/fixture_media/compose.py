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


def captions(out: Path, title: str, video: str = "fixture_box_a.mp4") -> None:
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
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "22", str(out / video)],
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


POWERED_LEGEND = [((80, 82, 88), "孔系底板"), ((51, 115, 204), "支承块 / 垫块"), ((217, 115, 26), "挡块 / 定位板"),
                  ((26, 166, 89), "液压支撑"), ((217, 51, 26), "液压转角缸（缸体、活塞杆、压臂）"),
                  ((128, 191, 255), "压臂转开、抬起的扫掠区"), ((242, 217, 77), "零件（半透明）"),
                  ((0, 204, 0), "定位点"), ((230, 0, 230), "压紧点"), ((0, 102, 255), "液压支撑点")]
STATUS = {"pass": ("通过", (20, 140, 60)), "fail": ("不通过", (200, 30, 30)), "unknown": ("判不了", (200, 140, 0)),
          "warn": ("注意", (200, 140, 0))}


def _crop(im):
    box = ImageChops.difference(im, Image.new("RGB", im.size, (255, 255, 255))).getbbox()
    return im.crop((max(0, box[0] - 30), max(0, box[1] - 30), min(im.width, box[2] + 30), min(im.height, box[3] + 30)))


def powered(out: Path) -> None:
    """液压装夹的总览图（等轴测 + 俯视带扫掠区 + 图例）和校核卡（各项结论、气液压逐件、拼装说明）"""
    summ = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    big, small = font(30), font(22)
    W, H = 900, 640
    sheet = Image.new("RGB", (W * 2 + 520, H + 90), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    ws = " + 液压支撑" if any(t.startswith("液压支撑：") for t in summ["steps"]) else ""
    d.text((20, 20), f"{summ['part']}用液压转角缸{ws}装夹（{summ['pieces']} 件，含底板）；{summ.get('source', '')}",
           font=big, fill=(20, 20, 20))
    for k, (f, t) in enumerate((("powered_iso.png", "等轴测"), ("powered_top.png", "俯视：淡蓝为压臂扫掠区"))):
        im = _crop(Image.open(out / f).convert("RGB"))
        im.thumbnail((W - 20, H - 50))
        sheet.paste(im, (k * W + (W - im.width) // 2, 130))
        d.text((k * W + 20, 85), t, font=small, fill=(90, 90, 90))
    x = 2 * W + 10
    d.text((x, 85), "图例", font=big, fill=(20, 20, 20))
    for i, (c, t) in enumerate(POWERED_LEGEND):
        d.rectangle([x, 140 + i * 48, x + 30, 170 + i * 48], fill=c)
        d.text((x + 45, 140 + i * 48), t, font=small, fill=(20, 20, 20))
    sheet.save(out / "powered_overview.png")

    lines: list[tuple[str, tuple, object]] = [("程序校核结论", (20, 20, 20), big)]
    for k, st in summ["table"].items():
        word, col = STATUS.get(st, (st, (90, 90, 90)))
        lines.append((f"{k}：{word}", col, small))
    lines.append((f"气液压（逐件，按 {summ['pressure']:g} MPa 在数表里插值，表外不外推）", (20, 20, 20), big))
    for st, msg in summ["findings"].get("气液压", []):
        lines.append(("· " + msg, STATUS.get(st, ("", (90, 90, 90)))[1], small))
    lines.append(("拼装说明", (20, 20, 20), big))
    for s in summ["steps"]:
        lines.append(("· " + s, (40, 40, 40), small))
    wrapped = []
    for t, c, f in lines:
        while len(t) > 80:
            wrapped.append((t[:80], c, f))
            t = "  " + t[80:]
        wrapped.append((t, c, f))
    card = Image.new("RGB", (1900, 60 + 40 * len(wrapped)), (255, 255, 255))
    d = ImageDraw.Draw(card)
    for i, (t, c, f) in enumerate(wrapped):
        d.text((30, 30 + 40 * i), t, font=f, fill=c)
    card.save(out / "powered_checks.png")


def cam(out: Path) -> None:
    """第 6 步：等轴测 + 俯视（刀路）+ 校核与程序开头"""
    summ = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    big, small, mono = font(30), font(22), font(19)
    W, H = 900, 640
    sheet = Image.new("RGB", (W * 2 + 760, H + 90), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    d.text((20, 20), f"{summ['part']}：组合夹具 → 问渠CAM → 程序（{summ['source']}；示例机床 EX-VMC）", font=big, fill=(20, 20, 20))
    for k, (f, t) in enumerate((("cam_iso.png", "夹具（交给整机仿真的包络）+ 零件 + 刀路（紫）"), ("cam_top.png", "俯视"))):
        im = _crop(Image.open(out / f).convert("RGB"))
        im.thumbnail((W - 20, H - 50))
        sheet.paste(im, (k * W + (W - im.width) // 2, 130))
        d.text((k * W + 20, 85), t, font=small, fill=(90, 90, 90))
    x, y = 2 * W + 10, 85
    for key in ("F1", "F2", "F4", "F5", "F6"):
        st = summ["table"].get(key)
        if st is None:
            continue
        word, col = STATUS.get(st, (st, (90, 90, 90)))
        d.text((x, y), f"{key}：{word}", font=small, fill=col)
        y += 32
    for key in ("F4", "F6"):
        for s_, m in summ["findings"].get(key, []):
            if s_ in ("pass", "fail") or "刀柄" in m:
                line = f"· {key} {m}"
                while line:
                    d.text((x, y), line[:34], font=mono, fill=STATUS.get(s_, ("", (90, 90, 90)))[1])
                    line, y = ("  " + line[34:]) if len(line) > 34 else "", y + 26
    y += 10
    for p in summ["programs"][:1]:
        d.text((x, y), f"程序 O{p['number']}（{'已放行' if p['released'] else '没放行'}）开头：", font=small, fill=(20, 20, 20))
        y += 32
        for ln in p["head"][:12]:
            d.text((x, y), ln[:40], font=mono, fill=(60, 60, 60))
            y += 24
    sheet.save(out / "cam_overview.png")


if __name__ == "__main__":
    if "--cam" in sys.argv:
        out = Path(sys.argv[1])
        summ = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        captions(out, f"问渠 CAD · 组合夹具接问渠CAM：{summ['part']}（ADR-0164 第 6 步）", "fixture_cam.mp4")
        cam(out)
        print(f"视频 {out / 'fixture_cam.mp4'}、总览 {out / 'cam_overview.png'}")
        sys.exit(0)
    if "--powered" in sys.argv:
        out = Path(sys.argv[1])
        summ = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        ws = "与液压支撑" if any(t.startswith("液压支撑：") for t in summ["steps"]) else ""
        captions(out, f"问渠 CAD · AI 组合夹具：液压转角缸{ws}（ADR-0164 第 5b 步）", "hydraulic_fixture.mp4")
        powered(out)
        print(f"视频 {out / 'hydraulic_fixture.mp4'}、总览 {out / 'powered_overview.png'}、校核卡 {out / 'powered_checks.png'}")
        sys.exit(0)
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "fixture_media")
    title = sys.argv[2] if len(sys.argv) > 2 else "问渠 CAD · AI 组合夹具（ADR-0164）"
    captions(out, title)
    overview(out, "AI 为 5 个测试零件提的第一个装夹方案与程序校核结果")
    print(f"视频 {out / 'fixture_box_a.mp4'}、总览 {out / 'overview.png'}")
