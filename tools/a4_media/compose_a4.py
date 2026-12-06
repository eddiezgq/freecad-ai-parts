"""A4a 汇报视频：charts_f8 出的四张图 + 零点卡盘、自锁、总结三张卡，约 45 秒。

    python -m tools.a4_media.charts_f8 <目录>
    python -m tools.a4_media.compose_a4 <目录>
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from engine.workholding import selflock as S
from tools.fixture_media.compose import font

W, HH, FPS = 1920, 1200, 25
NAVY, INK, GREY = (30, 40, 60), (30, 40, 60), (90, 90, 90)
COL = {"pass": (21, 128, 61), "unknown": (180, 83, 9), "fail": (185, 28, 28), "warn": (180, 83, 9)}
WORD = {"pass": "通过", "unknown": "判不了", "fail": "不通过", "warn": "提醒"}
TITLE = "A4a 夹具条件检查与自锁校核（F8）"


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
        d.text((24, HH - h + 10 + 48 * i), t, font=font(32), fill=(255, 255, 255))
    return base


def rows_card(head: str, rows: list[tuple[str, str]], width: int = 1800) -> Image.Image:
    im = Image.new("RGB", (width, 120 + 110 * len(rows)), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.text((60, 40), head, font=font(42), fill=INK)
    for i, (st, msg) in enumerate(rows):
        y = 130 + 110 * i
        d.rounded_rectangle([60, y, 230, y + 64], 12, fill=COL[st])
        w = d.textlength(WORD[st], font=font(32))
        d.text((145 - w / 2, y + 12), WORD[st], font=font(32), fill=(255, 255, 255))
        d.text((260, y + 12), msg[:58], font=font(32), fill=INK)
    return im


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "a4media")
    sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    zp_one = [(st, m.replace("工况“铣削”", "")) for st, m in sm["zero_point"]["one"]]
    zp_two = [(st, m.replace("工况“铣削”", "").replace("（力矩靠卡盘间的力偶抵抗，不按能力之和判）", "")) for st, m in
              sm["zero_point"]["two"]]
    zp = rows_card("零点卡盘：铣削力 (3000, 0, 2000) N 作用在卡盘上方 (100, 0, 150) mm，夹具自重 200 N",
                   zp_one + [(st, "两个卡盘：" + m.split("：", 1)[0] + "，怎么分取决于刚度，交 F9") for st, m in zp_two[:1]])
    zp.save(out / "f8_zero_point.png")
    m12 = S.screw("夹紧螺钉", "M12", {"mu": 0.15, "source": "VDI 2230 摩擦等级 B"})[0]
    w8 = S.wedge("楔块", 8.0, {"mu_1": 0.1, "mu_2": 0.1, "source": "演示"})[0]
    w8r = S.wedge("楔块", 8.0, {"mu_1": 0.1, "mu_2": 0.0, "source": "演示"})[0]
    lock = rows_card("自锁校核：教材公式，摩擦系数人给、写出处", [
        (m12.status, f"M12 粗牙：升角 {m12.measured:.2f}° ≤ 当量摩擦角 {m12.limit:.2f}°（μ 0.15）"),
        (w8.status, f"斜楔 8°：两面 μ 0.1，摩擦角之和 {w8.limit:.2f}°，能自锁"),
        (w8r.status, f"斜楔 8°：一面带滚子 μ 0，摩擦角之和 {w8r.limit:.2f}°，不自锁"),
        ("warn", "偏心轮、斜楔靠摩擦锁住：铣削等振动大的工序提醒松脱风险"),
    ])
    lock.save(out / "f8_selflock.png")
    summary = Image.new("RGB", (1800, 900), (255, 255, 255))
    d = ImageDraw.Draw(summary)
    items = [("PR① 格式", "ADR-0181：工况写成程序能比的 when（压力、力矩、距离、状态）"),
             ("PR② 引擎", "接触力上下界、拧紧力矩查表进 F3、零点卡盘、斜楔 / 偏心 / 螺旋自锁"),
             ("两轮审查", "格式 12 条、引擎 10 条全部改了：不在模型里的限值不再静默跳过"),
             ("判不了的", "力怎么分取决于刚度的，照实判“判不了”，交 A4b（F9 刚度与变形）"),
             ("下一步", "A4b：F9 弹性接触 + 有限元，先出分方案")]
    for i, (a, b) in enumerate(items):
        d.text((90, 110 + 140 * i), a, font=font(44), fill=INK)
        d.text((380, 116 + 140 * i), b, font=font(36), fill=GREY)
    summary.save(out / "f8_summary.png")

    seq = out / "seq"
    seq.mkdir(exist_ok=True)
    for f in seq.glob("*.png"):
        f.unlink()
    shots = [
        (out / "f8_torque.png", ["虎钳按“拧紧力矩 → 夹紧力”表插值：50 N·m 得 24 kN，交 F3 算夹不夹得住",
                                 "70 N·m 超过许用 60 N·m 判不通过，也落在表外，不外推"], 6),
        (out / "f8_bounds.png", ["夹具静不定，刚体分不出每点受多大力：求“保持平衡时这一点力的最小值和最大值”",
                                 "最大不超 → 通过；最小都超 → 不通过；跨过限值 → 判不了，交 F9"], 8),
        (out / "f8_zero_point.png", ["单个零点卡盘按合力、合力矩逐项比厂商给的值",
                                     "多个卡盘只有合力超过能力之和才判不通过；力矩靠卡盘间力偶抵抗，交 F9"], 7),
        (out / "f8_eccentric.png", ["圆偏心最大升角按准确式 sin α = 2e/D：μ 0.15 要 D/e ≥ 13.5，μ 0.1 要 D/e ≥ 20.1",
                                    "D/e = 12 的偏心轮在 μ 0.1 时不自锁"], 7),
        (out / "f8_selflock.png", ["螺纹按 ISO 261 / 724 算升角；斜楔两个面的摩擦系数分别给",
                                   "摩擦系数缺了不猜，判“判不了”"], 7),
        (out / "f8_summary.png", ["数值是演示用（测试库元件、演示切削力），判定全在确定性代码里"], 7),
    ]
    n = 0
    for path, cap, sec in shots:
        im = card(Image.open(path), cap)
        im.save(out / f"card_{path.stem}.png")
        for _ in range(FPS * sec):
            im.save(seq / f"s{n:05d}.png")
            n += 1
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(seq / "s%05d.png"),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23", str(out / "a4a_f8.mp4")], check=True)
    print("frames", n, "seconds", n / FPS)


if __name__ == "__main__":
    main()
