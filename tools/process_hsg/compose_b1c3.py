"""B1c-3 汇报图与短视频：四部分总览、下件高度跟踪图（待定项 Q8）、上件接合面与前轴承孔余量、覆盖与基准原则。读 examples/process/wqls_hsg_chain.json。

    python -m tools.process_hsg.compose_b1c3 <输出目录>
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
REC = ROOT / "examples" / "process" / "wqls_hsg_chain.json"
TITLE = "B1c-3 机壳余量、工序尺寸链、覆盖、基准原则"
COL = {"pass": (40, 130, 70), "unknown": (120, 60, 150), "fail": (190, 40, 40), "warn": (200, 110, 20),
       "not_applicable": (150, 150, 150)}
ST = {"pass": "通过", "unknown": "判不了", "fail": "不通过", "warn": "提醒", "not_applicable": "不适用"}
SEC = [("allowance", "余量（每一刀一行）"), ("design", "图纸距离尺寸"), ("coverage", "覆盖（做出、检验）"), ("datum", "基准原则")]
BLUE, ORANGE = (40, 90, 170), (200, 110, 20)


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


def _rows(rec, sec):
    return rec["sections"][sec]


def overview(rec):
    c = rec["counts"]
    a = c["allowance"]
    im, d = frame([f"余量 {sum(a.values())} 行：尺寸上为正 {a.get('pass', 0)}；判不了 {a.get('unknown', 0)}，多是缺毛坯尺寸或孔径、缺工序尺寸公差、挂着待定项",
                   "未注公差、铸件公差 4 条哪儿都没有检验 → 不通过；粗糙度 12 条规程里没检验 → 提醒"])
    x0, y0, bw = 560, 120, 1240
    n_max = max(sum(v.values()) for v in c.values())
    for i, (s, txt) in enumerate(SEC):
        y = y0 + 110 * i
        d.text((40, y + 10), txt, font=font(30), fill=INK)
        x = x0
        for st in ("pass", "warn", "fail", "unknown", "not_applicable"):
            n = c.get(s, {}).get(st, 0)
            if not n:
                continue
            w = max(bw * n / n_max, 150)
            d.rectangle([x, y, x + w, y + 60], fill=COL[st])
            d.text((x + 10, y + 14), f"{n} {ST[st]}", font=font(26), fill="white")
            x += w
    d.text((40, 600), "“通过”只表示尺寸上余量为正：所需最小余量（教材式 57.1.3：Rz、缺陷层、空间偏差、装夹误差）机壳没有数据，没查",
           font=font(26), fill=GREY)
    return im


def height_chart(rec):
    """下件底面 / 顶面的跟踪图（问渠《机械制造技术》53.7 节的画法：竖线是面，横线是工序尺寸）"""
    al = {r["item"]: r for r in _rows(rec, "allowance")}
    t20 = al["l:top 平面：第 0 次 → 第 1 次"]
    t50 = al["l:top 平面：第 1 次 → 第 2 次"]
    b50 = al["l:bottom 平面：第 2 次 → 第 3 次"]
    im, d = frame([(f"工序 20 顶面按 62.5 做，推得切掉 {t20['data']['z_nominal_mm']:.1f}（规程写 3.5）；工序 50 顶面只剩 "
                    f"{t50['data']['z_nominal_mm']:.1f}（规程写 0.5）"),
                   "这就是交问渠的待定项 Q8：是 62.8，还是顶面只留 0.2——定了再判"])
    rows = [("工序 10 工步 2 底面半精铣", "l10_2", 66.3, "底 ← 顶(铸)"), ("工序 20 工步 1 顶面粗铣", "l20_1", 62.5, "顶 ← 底"),
            ("工序 50 工步 1 底面精铣", "l50_1", 62.2, "底 ← 顶"), ("工序 50 工步 2 顶面精铣", "l50_2", 62.0, "顶 ← 底")]
    # 面的位置（以工序 10 后的底面为 0，向上为正）
    bottom = [0.0, 0.0, 0.3, 0.3]
    top = [66.3, 62.5, 62.5, 62.3]
    for i, (txt, dim, v, _) in enumerate(rows):
        y = 150 + 95 * i
        d.text((40, y - 14), txt, font=font(26), fill=INK)
        b, t = bottom[i], top[i]
        xa, xb = 560 + b * 17, 560 + t * 17
        d.line([560, y, 1760, y], fill=(225, 225, 225), width=1)
        d.ellipse([xa - 8, y - 8, xa + 8, y + 8], fill=BLUE)
        d.ellipse([xb - 8, y - 8, xb + 8, y + 8], fill=BLUE)
        d.line([xa, y, xb, y], fill=BLUE, width=4)
        d.text(((xa + xb) / 2 - 60, y - 40), f"{dim}  {v:g}", font=font(24), fill=BLUE)
        d.text((xb + 20, y - 14), f"底 {b:.1f} / 顶 {t:.1f}", font=font(24), fill=GREY)
    d.text((560, 560), f"顶面：铸态 66.3+? → 62.5（切 {t20['data']['z_nominal_mm']:.1f}）→ 62.3（切 {t50['data']['z_nominal_mm']:.1f}）",
           font=font(28), fill=ORANGE)
    d.text((560, 610), f"底面：工序 50 精铣切 {b50['data']['z_nominal_mm']:.1f}（规程 0.3，对上）；"
           "工序 10、50 的 62.2 等没写公差，最小余量只能给下限", font=font(28), fill=INK)
    return im


def upper(rec):
    al = {r["item"]: r for r in _rows(rec, "allowance")}
    j2 = al["u:joint 平面：第 1 次 → 第 2 次"]
    semi = al["p:b40 直径：工序尺寸 u20_4 → 工序尺寸 p70_2"]
    fin = al["p:b40 直径：工序尺寸 p70_2 → 零件要求 p:C3"]
    im, d = frame(["上件接合面：半精铣 200.5 ± 0.5 只留 0.5——按极值法把 ± 0.5 全算进来最小为 0；± 0.5 多半是两刀共有的定心误差，交问渠确认含义",
                   "精铣从轴承孔量 200 ± 0.1，可轴承孔在工序 20 重新粗镗过、没写它到接合面的尺寸：连不上，判不了"])
    d.text((40, 110), "上件接合面 C（从前后轴承孔量起）", font=font(30), fill=INK)
    for i, (t, c) in enumerate([("工序 10 粗铣 201（没写公差）", GREY), ("工序 10 半精铣 200.5 ± 0.5", ORANGE),
                                ("工序 50 精铣 200 ± 0.1（从工序 20 粗镗后的孔量）", BLUE)]):
        d.text((60, 170 + 50 * i), t, font=font(26), fill=c)
    d.text((60, 330), f"半精铣这一刀：名义 {j2['data']['z_nominal_mm']:.1f}，已知各环（按独立）最小 {j2['data']['z_min_known_mm']:.1f}",
           font=font(26), fill=COL["unknown"])
    d.text((1000, 110), "前轴承孔 Ø40 H7 直径余量", font=font(30), fill=INK)
    x0, s = 1000, 520
    bars = [("粗镗 Ø39 +0.1/0（上件工序 20）", 39.0, 39.1), ("半精镗 Ø39.7 +0.039/0（合件工序 70）", 39.7, 39.739),
            ("精镗 Ø40 H7（0/+0.025）", 40.0, 40.025)]
    for i, (t, lo, hi) in enumerate(bars):
        y = 180 + 90 * i
        d.text((x0, y - 34), t, font=font(24), fill=INK)
        d.rectangle([x0 + (lo - 38.9) * s, y, x0 + (hi - 38.9) * s, y + 30], fill=BLUE)
    d.text((x0, 460), f"半精镗 2Z = {semi['data']['z2_min_mm']:.3f}–{semi['data']['z2_max_mm']:.3f}；"
           f"精镗 2Z = {fin['data']['z2_min_mm']:.3f}–{fin['data']['z2_max_mm']:.3f}", font=font(26), fill=INK)
    d.text((x0, 510), "尺寸上为正；挂待定项 Q1、Q2（孔径表旧数、标签）、Q7，暂判不了", font=font(26), fill=COL["unknown"])
    d.text((x0, 560), "铸出孔径没给（Q7），第一刀判不了", font=font(26), fill=GREY)
    return im


def coverage_datum(rec):
    cov = [r for r in _rows(rec, "coverage") if r["status"] != "pass"]
    dat = [r for r in _rows(rec, "datum") if r["status"] == "warn"]
    im, d = frame(["基准原则只提醒、不改问渠的工艺；覆盖里缺的检验交问渠补进工艺规程",
                   "下一步 B1c-4：与问渠精度分析逐项对照、工序表、缺数据清单、FreeCAD 按工序显示"])
    d.text((40, 100), "覆盖", font=font(32), fill=INK)
    fails = [r["item"] for r in cov if r["status"] == "fail"]
    warns = [r["item"] for r in cov if r["status"] == "warn"]
    d.text((60, 160), f"不通过 {len(fails)} 条：{'、'.join(fails)}——未注公差、铸件公差，规程和零件要求都没写怎么检",
           font=font(26), fill=COL["fail"])
    d.text((60, 210), f"提醒 {len(warns)} 条：粗糙度，规程里没有检验项，只有零件要求写了首件粗糙度仪（Eddie 12-04）",
           font=font(26), fill=COL["warn"])
    d.text((40, 300), "基准原则（问渠《机械制造技术》56.4、56.5 节）", font=font(32), fill=INK)
    for i, r in enumerate(dat):
        d.text((60, 360 + 60 * i), f"{r['item']}：{r['message'][:70]}", font=font(24), fill=COL["warn"])
    d.text((60, 360 + 60 * len(dat)), "基准重合：工步做出的要求、距离类工序尺寸都在定位基准或同一次装夹上 → 通过", font=font(24),
           fill=COL["pass"])
    return im


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rec = json.loads(REC.read_text(encoding="utf-8"))
    frames = [(overview(rec), 9), (height_chart(rec), 10), (upper(rec), 10), (coverage_datum(rec), 9)]
    for i, (im, _) in enumerate(frames, 1):
        im.save(out / f"b1c3_{i}.png")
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
                    "-pix_fmt", "yuv420p", "-crf", "23", str(out / "b1c3_chain.mp4")], check=True)
    print(n / FPS)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
