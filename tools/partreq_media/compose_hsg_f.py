"""B1a 汇报视频与图：render_hsg_f 出的三份截图（上件、下件、合件）配字幕，加一张待定项表，约 45 秒。

    python -m tools.partreq_media.compose_hsg_f <截图根目录（含 media_u、media_l、media_p）> <输出目录>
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
EX = ROOT / "examples" / "partreq"
TITLE = "B1a 机壳 F 版加工要求：上件、下件、合件（照问渠工艺规程特性表录入）"


def card(im: Image.Image, lines: list[str]) -> Image.Image:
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
        d.text((24, HH - h + 10 + 48 * i), t, font=font(30), fill=(255, 255, 255))
    return base


def questions() -> Image.Image:
    rows = []
    for k, name in (("u", "上件"), ("l", "下件"), ("p", "合件")):
        d = json.loads((EX / f"wqls_hsg_{k}.json").read_text(encoding="utf-8"))
        for q in d.get("open_questions", []):
            t = q["text"]
            rows.append((name, q["ask"], t[:58] + ("…" if len(t) > 58 else "")))
    im = Image.new("RGB", (1880, 150 + 64 * len(rows)), (255, 255, 255))
    dr = ImageDraw.Draw(im)
    dr.text((50, 30), "待定项（相关的要求判“判不了”，等人定）", font=font(40), fill=INK)
    for i, (a, b, c) in enumerate(rows):
        y = 110 + 64 * i
        dr.text((50, y), a, font=font(28), fill=INK)
        dr.text((150, y), b, font=font(26), fill=GREY)
        dr.text((520, y), c, font=font(26), fill=INK)
    return im


def main() -> None:
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    rec = json.loads((EX / "wqls_hsg_check.json").read_text(encoding="utf-8"))

    def count(f):
        v = list(rec[f]["by_characteristic"].values())
        return f"{len(v)} 条：通过 {v.count('pass')}、判不了 {v.count('unknown')}"

    shots = [
        ("media_u/view2.png", ["上件：针杆导套孔下段 Ø12 H7、上段 Ø10 H7（F 版卷制轴套），对接合面 C 垂直度 Ø0.02/100",
                               f"压脚杆两孔 Ø12 H7、对针杆公共轴线 N 平行度 0.03/100；上件 {count('wqls_hsg_u.json')}"], 6),
        ("media_l/view2.png", ["下件：顶面平面度 0.02、对 A 平行度 0.03，针板座深 2.5 ± 0.03，高 62 ± 0.05",
                               f"两工艺孔 Ø10 H7 中心距：特性表 507.9，模型量出 507.856（取整误差，交问渠核对）；下件 {count('wqls_hsg_l.json')}"], 6),
        ("media_p/view1.png", ["合件：上轴 F 版三孔 Ø40 / Ø35 / Ø32 H7，前后两孔建公共轴线 B，同轴度 Ø0.02、中孔对 B Ø0.03",
                               "上轴中心高 262 ± 0.05（对下件底面 A）、上轴对下轴平行度 0.03/300"], 6),
        ("media_p/view2.png", ["合件：针杆轴线对旋梭轴孔 E、对 B 位置度各 Ø0.05；旋梭轴孔中心高 40.5，齿轮中心距 31.058 ± 0.015",
                               "距离尺寸用模型几何逐个核对：262、40.5、31.058、针杆与 B、E 相交，全部对上"], 6),
        ("media_p/view4.png", ["合件：送布摆轴、抬牙摆轴、调节器轴孔，同轴度与对下轴 D 的平行度",
                               "螺纹孔清单、合箱要求、操纵件小孔写成整件要求（不硬指面），注明问渠特性号"], 5),
        ("media_p/status.png", [f"合件按核对结果上色：{count('wqls_hsg_p.json')}（绿 = 通过，紫 = 待定）",
                                "每条都写出处：问渠工艺规程特性号 + 提交号 42a09ee，或 Eddie 哪天定的"], 6),
    ]
    seq = out / "seq"
    seq.mkdir(exist_ok=True)
    for f in seq.glob("*.png"):
        f.unlink()
    n = 0
    for k, (f, lines, sec) in enumerate(shots):
        c = card(Image.open(src / f), lines)
        c.save(out / f"b1a_{k + 1}.png")
        for _ in range(int(FPS * sec)):
            c.save(seq / f"s{n:05d}.png")
            n += 1
    q = card(questions(), ["粗镗等中间尺寸（上件 C4、C5，下件 C9）是工序尺寸，放进 B1b 的工序数据，不进零件要求"])
    q.save(out / "b1a_questions.png")
    for _ in range(int(FPS * 8)):
        q.save(seq / f"s{n:05d}.png")
        n += 1
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(seq / "s%05d.png"),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23", str(out / "b1a_requirements.mp4")], check=True)
    print("frames", n, "seconds", n / FPS)


if __name__ == "__main__":
    main()
