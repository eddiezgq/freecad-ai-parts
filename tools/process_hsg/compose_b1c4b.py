"""B1c-4b 汇报图与短视频：机壳每道工序、每次装夹在 FreeCAD 里的显示（两个方向的截图）配上工序表那一行和图例。

    python -m tools.process_hsg.compose_b1c4b <render_b1c4b.py 的输出目录> <输出目录>
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from freecad_addon.core.process_view_doc import ROLE_COLOR, ROLE_ORDER, ROLE_TEXT
from tools.a4_media.compose_a4 import FPS, GREY, HH, INK, NAVY, W
from tools.fixture_media.compose import font

TITLE = "B1c-4b 机壳：按工序显示定位、夹紧、辅助支承和这一步做出的面"


def rgb(c) -> tuple:
    return tuple(round(x * 255) for x in c)


def crop(im: Image.Image) -> Image.Image:
    bg = Image.new(im.mode, im.size, (255, 255, 255))
    box = ImageChops.difference(im.convert("RGB"), bg.convert("RGB")).getbbox()
    return im.crop(box) if box else im


def fit(im: Image.Image, w: int, h: int) -> Image.Image:
    im = crop(im)
    k = min(w / im.width, h / im.height)
    return im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)


def wrap(d: ImageDraw.ImageDraw, text: str, f, width: int) -> list[str]:
    out, cur = [], ""
    for ch in text:
        if d.textlength(cur + ch, font=f) > width:
            out.append(cur)
            cur = "  " + ch
        else:
            cur += ch
    return out + [cur] if cur else out


def legend(d: ImageDraw.ImageDraw, x: int, y: int, roles, f) -> int:
    for r in roles:
        col = rgb(ROLE_COLOR[r])
        if r in ("aux", "probe", "clamp_pt"):
            d.ellipse([x, y + 6, x + 22, y + 28], fill=col)
        elif r == "arrow":
            d.line([x, y + 17, x + 26, y + 17], fill=col, width=4)
            d.polygon([(x + 26, y + 9), (x + 38, y + 17), (x + 26, y + 25)], fill=col)
        elif r == "probe_axis":
            for k in range(0, 34, 10):
                d.line([x + k, y + 17, x + k + 6, y + 17], fill=col, width=4)
        else:
            d.rectangle([x, y + 4, x + 34, y + 30], fill=col)
        d.text((x + 46, y), ROLE_TEXT[r], font=f, fill=INK)
        y += 38
    return y


def setup_frame(src: Path, shot: dict) -> Image.Image:
    im = Image.new("RGB", (W, HH), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 64], fill=NAVY)
    d.text((24, 12), TITLE, font=font(30), fill="white")
    f_h, f_t, f_s = font(30), font(24), font(20)
    for k, fi in enumerate(shot["files"]):
        pic = fit(Image.open(src / fi["file"]), 930, 640)
        x0 = 15 + k * 960 + (930 - pic.width) // 2
        im.paste(pic, (x0, 80 + (640 - pic.height) // 2))
        d.text((15 + k * 960 + 8, 80), fi["side"], font=f_t, fill=GREY)
    y = 735
    d.line([0, y - 8, W, y - 8], fill=(220, 220, 220), width=2)
    d.text((24, y), shot["header"][0], font=f_h, fill=NAVY)
    y += 44
    for line in shot["header"][1:]:
        for ln in wrap(d, line, f_t, 1300):
            if y > HH - 40:
                break
            d.text((24, y), ln, font=f_t, fill=INK)
            y += 32
    notes = shot["gaps"] + shot["notes"] + shot["overlaps"] + shot["unresolved"]
    if notes and y < HH - 40:
        y += 4
        for ln in wrap(d, "显示不了 / 说明：" + "；".join(notes), f_s, 1330):
            if y > HH - 30:
                break
            d.text((24, y), ln, font=f_s, fill=GREY)
            y += 26
    roles = [r for r in ROLE_ORDER if r in shot["painted"]]
    roles += [r for r in ("clamp_pt", "aux", "probe") if any(p["role"] == r for p in shot["points"])]
    roles += ["probe_axis"] if shot["axes"] else []
    roles += ["arrow"] if shot["arrows"] else []
    legend(d, 1400, 740, roles, f_t)
    return im


def intro(shots: list[dict]) -> Image.Image:
    im = Image.new("RGB", (W, HH), (248, 248, 248))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 64], fill=NAVY)
    d.text((24, 12), TITLE, font=font(30), fill="white")
    f = font(30)
    n_faces = sum(len(s["faces"]) for s in shots)
    n_find = sum(m["faces"] for s in shots for m in s["marks"])
    n_unres = sum(len(s["unresolved"]) for s in shots)
    noat = [f"{s['op']} {s['setup']}" for s in shots if any("没写部位也没写点" in g for g in s["gaps"])]
    nodir = sum(1 for s in shots for g in s["gaps"] if "没填方向" in g)
    lines = [f"在 FreeCAD 里选一道工序、一次装夹：机壳 {len(shots)} 次装夹，逐个显示。只读工序数据与零件要求，不改模型。",
             f"按几何条件在问渠模型上找面 {n_find} 次（每次装夹去重后合计 {n_faces} 个面），没找到的 {n_unres} 次。",
             "零件半透明，孔在里面也看得见；标签：L 定位、C 夹紧、A 辅助支承部位、S 辅助支承点、P 测点（编号照工序数据）。",
             "做出的面按成品模型的面显示：粗、半精加工时实际位置差着后续余量。",
             f"夹紧、辅助支承的方向：格式里有 direction 字段，机壳数据 {nodir} 处都没填，不画方向"
             + (f"；{'、'.join(noat)} 的夹紧没写部位也没写点，显示不了。" if noat else "。"),
             *[f"工序 {s['op']}：{n}。" for s in shots for n in s["notes"]],
             "每张图两个方向：从定位一侧看、从反面（加工一侧）看。"]
    y = 110
    for t in lines:
        for ln in wrap(d, t, f, 1800):
            d.text((40, y), ln, font=f, fill=INK)
            y += 46
        y += 10
    legend(d, 60, y + 20, list(ROLE_ORDER) + ["clamp_pt", "aux", "probe", "probe_axis", "arrow"], font(26))
    return im


def main(src: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    shots = json.loads((src / "shots.json").read_text(encoding="utf-8"))["shots"]
    frames = [(intro(shots), 10)] + [(setup_frame(src, s), 7) for s in shots]
    for i, (im, _) in enumerate(frames):
        im.save(out / f"b1c4b_{i:02d}.png")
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
                    "-pix_fmt", "yuv420p", "-crf", "23", str(out / "b1c4b.mp4")], check=True)
    print(n / FPS)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
