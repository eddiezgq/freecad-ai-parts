"""A2 汇报视频：render_f7.py 的环绕帧和静图 + chart_c7.py 的图，加中文标题和字幕，编成 MP4（约 30 秒）。
要 Pillow、ffmpeg 和中文字体（Noto Sans CJK）。

    python3 tools/f7_media/compose_f7.py <输出目录>
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.f7_media import housing_f7 as H
from tools.fixture_media.compose import font

OUT = Path(sys.argv[1])
TITLE = "A2 定位误差（F7）· WQ-LS 机壳上件"
W, HH, FPS = 1920, 1200, 25


def card(im: Image.Image, lines: list[str]) -> Image.Image:
    im = im.convert("RGB").resize((W, HH))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 64], fill=(30, 40, 60))
    d.text((24, 12), TITLE, font=font(32), fill=(255, 255, 255))
    h = 20 + 48 * len(lines)
    d.rectangle([0, HH - h, W, HH], fill=(30, 40, 60))
    for i, t in enumerate(lines):
        d.text((24, HH - h + 10 + 48 * i), t, font=font(32), fill=(255, 255, 255))
    return im


def main() -> None:
    res = H.analyse("h6")
    c7 = next(r for r in res["results"] if r["id"] == "C7")
    g = res["geometry"]
    seq = OUT / "seq"
    seq.mkdir(exist_ok=True)
    n = 0
    orbit = sorted((OUT / "frames").glob("o*.png"))
    cap0 = ["示例工序：接合面三点支承（黄）+ 圆柱销（绿）、削边销（蓝）定位",
            "工序 A 镗轴承孔（基准 B，绿线）；工序 B 镗针杆孔（红线）"]
    for f in orbit:
        card(Image.open(f), cap0).save(seq / f"s{n:05d}.png")
        n += 1
    stills = [
        ("f7_joint.png", [f"两个 Ø10 H7 销孔只相距 {g['pin_span_mm']:.1f} mm，针杆孔离圆柱销孔 {g['needle_to_pin_mm']:.0f} mm（品红）",
                          f"销在孔里的间隙让零件转一点，到针杆孔处放大约 {g['needle_to_pin_mm'] / g['pin_span_mm']:.1f} 倍"]),
        ("f7_side.png", ["针杆孔对基准 B 的位置度 Ø0.05：两道工序各自转一点，叠在一起",
                         "雅可比法：6 个接触 → 零件小位移；圆柱销间隙按圆算，削边销、支承按区间算"]),
        ("c7_chart.png", [f"夹具、削边销都按理想，C7 也至少 {c7['lower_mm']:.3f} mm（h6 销），超过公差 0.05 → 不通过",
                          "改成与轴承孔同一次装夹（卧式加工中心 B 轴转 90°）：定位误差 0，交 B1 定工艺"]),
    ]
    for name, cap in stills:
        im = card(Image.open(OUT / name), cap)
        for _ in range(FPS * 5):
            im.save(seq / f"s{n:05d}.png")
            n += 1
    summary = Image.new("RGB", (W, HH), (255, 255, 255))
    d = ImageDraw.Draw(summary)
    rows = [("两套算法互核", "平面、V 形块、一面两销：雅可比法与教材公式差 < 1e-9"),
            ("与问渠一致", "hub/tolerance.py 同输入同输出（问渠 0e6f288）"),
            ("刚体精确几何", "两道工序一面两销、远处一点：与雅可比法差 < 0.5 %"),
            ("教材例题", "例 2-4 ΔB = 0.28；例 2-8 ΔD = 0.244；例 2-14 ΔD = 0.0052"),
            ("机壳 21 条", "C3、C9、C10 同一次装夹 = 0；C7 不通过；C6 只算一段，13.5 再判")]
    for i, (a, b) in enumerate(rows):
        d.text((120, 200 + 120 * i), a, font=font(44), fill=(30, 40, 60))
        d.text((520, 206 + 120 * i), b, font=font(36), fill=(60, 60, 60))
    im = card(summary, ["每个数有出处；缺的数（夹具一侧、削边销宽度 b）不编，按 0 算得下限"])
    for _ in range(FPS * 6):
        im.save(seq / f"s{n:05d}.png")
        n += 1
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(seq / "s%05d.png"),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23", str(OUT / "f7_a2.mp4")], check=True)
    card(Image.open(OUT / "f7_overview.png"), cap0).save(OUT / "f7_overview_cap.png")
    print("frames", n, "seconds", n / FPS)


if __name__ == "__main__":
    main()
