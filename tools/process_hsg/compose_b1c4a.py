"""B1c-4a 汇报图与短视频：问渠精度预算与本仓库定位误差逐项对照、工序表、缺数据清单。读 examples/process/ 下 B1c-4a 的记录。

    python -m tools.process_hsg.compose_b1c4a <输出目录>
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw

from tools.a4_media.compose_a4 import FPS, GREY, HH, INK, NAVY, W
from tools.fixture_media.compose import font
from tools.process_hsg.build_b1c4 import METHOD_TEXT, STATUS_TEXT

ROOT = Path(__file__).resolve().parents[2]
EX = ROOT / "examples" / "process"
TITLE = "B1c-4a 机壳：与问渠精度预算逐项对照、工序表、缺数据清单"
C_LOC, C_EXC, C_MAC, C_OURS = (40, 90, 170), (150, 150, 150), (200, 110, 20), (120, 60, 150)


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


def budgets(cmp):
    im, d = frame(["问渠 11 项预算：条长 = 问渠合计（系统误差相加 + 随机误差平方和），按各类全宽的比例分段；本仓库只算定位误差（蓝）",
                   "紫线：本仓库定位误差（极值法，判不了的画下限）；在机测量两项问渠平方和与本仓库概率法相同，判定本仓库用极值法"])
    rows = [r for r in cmp["rows"] if r["budget"]]
    x0, bw, y0 = 820, 1000, 96
    for i, r in enumerate(rows):
        y = y0 + 66 * i
        T = r["wq"]["T_mm"]
        d.text((30, y + 4), f"{r['char']} {r['budget']}", font=font(21), fill=INK)
        d.rectangle([x0, y, x0 + bw, y + 40], outline=GREY, width=1)
        total = r["wq"]["total_mm"]
        lin = sum(it["range_mm"] for it in r["wq"]["items"]) or 1.0
        x = x0
        for cls, col in (("locating", C_LOC), ("mixed", C_EXC), ("excluded", C_EXC), ("machine", C_MAC)):
            v = sum(it["range_mm"] for it in r["wq"]["items"] if it["class"] == cls)
            w = bw * total / T * v / lin
            if w > 0:
                d.rectangle([x, y + 4, x + w, y + 36], fill=col)
                x += w
        d.text((x + 8, y + 8), f"{r['wq']['share']:.0%}", font=font(20), fill=INK)
        o = r.get("ours", {})
        mark = o.get("delta_mm") or o.get("lower_mm")
        if mark:
            xm = x0 + bw * mark / T
            d.line([xm, y - 4, xm, y + 44], fill=C_OURS, width=5)
        d.text((x0 + bw + 8, y + 8), f"T {T:g}", font=font(20), fill=GREY)
    yl = y0 + 66 * len(rows) + 6
    for i, (t, c) in enumerate((("定位（两边都算）", C_LOC), ("对定、夹紧变形、混合项（F7 不算）", C_EXC), ("机床、刀具、热漂移、切削力（B4）", C_MAC),
                                ("本仓库极值法 / 下限", C_OURS))):
        d.rectangle([x0 - 560 + 380 * i, yl, x0 - 560 + 380 * i + 24, yl + 24], fill=c)
        d.text((x0 - 560 + 380 * i + 32, yl - 2), t, font=font(20), fill=INK)
    return im


def sheet(sh):
    im, d = frame(["工序表：每道工序、每次装夹一行，取 B1c-1–3 的记录，不重算（全文在 examples/process/wqls_hsg_sheet.md）",
                   "“粗”是铸面定位：上件机臂顶面在工序 10、50 两次作定位（B1c-3 提醒）"])
    d.text((30, 80), "工序 装夹", font=font(22), fill=GREY)
    d.text((180, 80), "定位（方式 要素）", font=font(22), fill=GREY)
    d.text((1560, 80), "做出要求的定位误差判定", font=font(22), fill=GREY)
    y = 124
    for r in sh["rows"]:
        if "setup" not in r:
            continue
        loc = "；".join(f"{METHOD_TEXT.get(x['method'], x['method'])} {'、'.join(f.split(':')[1] for f in x['features'])}"
                       f"{'（粗）' if x['rough'] else ''}" for x in r["locating"])
        st = Counter(x["status"] for x in r["realizes"] if x["class"] not in ("unrelated", "text"))
        s = "  ".join(f"{STATUS_TEXT[k]} {v}" for k, v in st.items()) or "—"
        d.text((30, y), f"{r['op']} {r['setup']}", font=font(22), fill=INK)
        d.text((180, y), loc, font=font(22), fill=C_LOC if "粗" not in loc else C_MAC)
        d.text((1560, y), s, font=font(22), fill=GREY)
        y += 46
    return im


def missing(ms):
    im, d = frame(["缺数据清单把 B1a、B1c-1–3 合成一张，同一件事只出一条，按“找谁”分组",
                   "交问渠的都写进本仓库 STATUS 的跨仓库需求，由负责人窗口协调；“不算缺数据”的是文字已完整的螺纹孔、装配说明"])
    groups = Counter(x["group_text"] for x in ms["items"])
    y = 110
    for g, n in groups.most_common():
        d.text((40, y), f"{g}：{n} 条", font=font(30), fill=INK)
        y += 50
        for x in [x for x in ms["items"] if x["group_text"] == g][:5]:
            feats = f"（{len(x['features'])} 处）" if x.get("features") else ""
            d.text((80, y), f"· {x['what'][:66]}{feats}", font=font(22), fill=GREY)
            y += 36
        y += 14
    return im


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    cmp = json.loads((EX / "wqls_hsg_compare.json").read_text(encoding="utf-8"))
    sh = json.loads((EX / "wqls_hsg_sheet.json").read_text(encoding="utf-8"))
    ms = json.loads((EX / "wqls_hsg_missing.json").read_text(encoding="utf-8"))
    frames = [(budgets(cmp), 12), (sheet(sh), 9), (missing(ms), 9)]
    for i, (im, _) in enumerate(frames, 1):
        im.save(out / f"b1c4a_{i}.png")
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
                    "-pix_fmt", "yuv420p", "-crf", "23", str(out / "b1c4a.mp4")], check=True)
    print(n / FPS)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
