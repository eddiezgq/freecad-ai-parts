"""M1 汇报图与短视频：真实零件上自动拼组合夹具、工艺可行性五项（ADR-0164 第 14 节）。

    python -m tools.fixture_m1.compose_m1 <render_m1.py 输出目录> <输出目录>

数都从记录读（examples/fixtures/m1/wqls_l_op10_result.json）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from tools.a4_media.compose_a4 import FPS, GREY, HH, INK, NAVY, WORD, W
from tools.fixture_media.compose import font
from tools.process_hsg.compose_b1c4b import fit, wrap

ROOT = Path(__file__).resolve().parents[2]
REC = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10_result.json"
TITLE = "M1 组合夹具最小闭环：问渠机壳下件工序 10，在真实零件上自动拼夹具、查工艺可行"
COL = {"pass": (40, 140, 70), "unknown": (130, 80, 170), "fail": (190, 40, 40), "warn": (200, 130, 0)}
KIND = {"base_plate": "基础板", "support_block": "支承块", "spacer": "垫块", "stop": "挡块", "locating_plate": "定位板",
        "clamp_strap": "压板", "adjustable_support": "可调支承"}


def head(d, sub=""):
    d.rectangle([0, 0, W, 64], fill=NAVY)
    d.text((24, 12), TITLE + (f" —— {sub}" if sub else ""), font=font(28), fill="white")


def para(d, lines, y, f, width=1820, x=40, gap=44, fill=INK):
    for t in lines:
        for ln in wrap(d, t, f, width):
            d.text((x, y), ln, font=f, fill=fill)
            y += gap
        y += 8
    return y


def intro(rec):
    im = Image.new("RGB", (W, HH), (248, 248, 248))
    d = ImageDraw.Draw(im)
    head(d)
    r = rec["runs"]["test"]
    lines = [("输入：问渠机壳下件的 STEP（42a09ee）、零件要求、工序数据里工序 10 的装夹（人定：顶面铸面三点、前侧面两点、左端面一点；"
              "压板压底边法兰；铣底面 A、钻铰两个工艺孔）。"),
             (f"程序：按定位特征在模型上找面（{'、'.join(f'{a} = {b}' for a, b in r['datums'])}），按 3-2-1 在真实面上取 6 个点"
             "（三点围成的面积最大、两点水平拉开、一点离边最远）；工件倒放后，从诺瑞勒孔系基础板（真实件）起拼元件柱，"
             "零件干涉按 STEP 剖分出的“只多不少”外包长方体查；加工面上方（外扩刀具半径）不许有元件。"),
             "输出：装配体、元件清单、拼装说明，和工艺可行性五项：装得上、夹得住、刀够得着不碰、变形可接受、库里的件够不够拼。",
             ("两种元件库各拼一次：① 只用公开库里的真实件——诺瑞勒只有基础板、定位销、T 形螺栓、钻套，没有支承、挡块、压板，拼不出，"
             "程序写明缺什么；② 真实基础板 ＋ 测试元件（尺寸只用于测试，不是厂商数据）——看拼装和校核走得通。")]
    para(d, lines, 100, font(30), gap=46)
    return im


def shot_frame(src):
    im = Image.new("RGB", (W, HH), (255, 255, 255))
    d = ImageDraw.Draw(im)
    head(d, "拼出来的样子（测试元件）")
    rec = json.loads(REC.read_text(encoding="utf-8"))
    a = rec["runs"]["test"]["assembly"]
    pic = fit(Image.open(src / "m1_iso.png"), 1300, 900)
    im.paste(pic, (20, 90))
    y = 110
    f = font(26)
    d.text((1360, y), "元件清单", font=font(28), fill=INK)
    y += 46
    for cid, n in a["bom"].items():
        kind = next((p["kind"] for c in a["columns"] for p in c["parts"] if p["id"] == cid), "base_plate")
        name = KIND.get(kind, kind)
        tag = "诺瑞勒 " + cid.rsplit(".", 1)[-1] if "norelem" in cid else "测试件 " + cid.rsplit(".", 1)[-1].split("-")[1]
        d.text((1360, y), f"{name} × {n}", font=f, fill=INK)
        d.text((1560, y), tag, font=font(20), fill=GREY)
        y += 40
    y += 20
    para(d, ["零件半透明；绿点：6 个定位点（底下三个支承在垫块上，侧面三个靠挡块、定位板）。",
             "底面 A 转到最上面，加工面上方没有元件。", "没有压板：写的压紧部位用不了（下一张）。"], y, font(24), width=520, x=1360, gap=34)
    return im


def clamp_frame(rec):
    """示意剖面：工件倒放，法兰上面朝下"""
    im = Image.new("RGB", (W, HH), (255, 255, 255))
    d = ImageDraw.Draw(im)
    head(d, "为什么夹不住")
    x0, x1, yb = 160, 1060, 760
    d.rectangle([60, yb + 30, 1160, yb + 90], fill=(150, 152, 158))           # 基础板
    d.text((70, yb + 95), "基础板", font=font(24), fill=GREY)
    for sx in (250, 900):
        d.rectangle([sx - 30, yb - 10, sx + 30, yb + 30], fill=(80, 140, 220))  # 垫块
    d.rectangle([x0, yb - 40, x1, yb - 10], fill=(225, 200, 120))               # 顶板（原来的顶面）朝下
    d.text((x0 + 20, yb - 38), "原来的顶面（铸面）朝下，放在三个支承上", font=font(22), fill=INK)
    for xa, xb in ((x0, x0 + 30), (x1 - 30, x1)):
        d.rectangle([xa, yb - 360, xb, yb - 40], fill=(225, 200, 120))          # 侧壁
    d.rectangle([x0 - 30, yb - 360, x0 + 30, yb - 330], fill=(225, 200, 120))   # 法兰
    d.rectangle([x1 - 30, yb - 360, x1 + 30, yb - 330], fill=(225, 200, 120))
    d.line([x0 - 30, yb - 360, x0 + 30, yb - 360], fill=(40, 80, 220), width=6)
    d.line([x1 - 30, yb - 360, x1 + 30, yb - 360], fill=(40, 80, 220), width=6)
    d.text((x0 + 60, yb - 400), "底面 A（这次要铣，朝上；面铣刀 Ø100 从上面来）", font=font(24), fill=(40, 80, 220))
    d.line([x0 - 30, yb - 330, x0, yb - 330], fill=(220, 30, 30), width=6)
    d.line([x1, yb - 330, x1 + 30, yb - 330], fill=(220, 30, 30), width=6)
    d.text((x1 + 40, yb - 340), "法兰上面：转完朝下", font=font(24), fill=(220, 30, 30))
    r = rec["runs"]["test"]
    hold = r["items"]["夹得住"]["findings"]
    alt = next((m for s, m in hold if s == "warn"), "")
    lines = [("问渠工序 10 写“手动压板 4 点压在底边法兰上”。工件倒放（顶面朝下）以后，法兰上面朝下：从上往下的压板压不到它，"
              "压了也是把零件推离定位面。朝上的大面只有这次要铣的底面 A（压板会挡刀）。"),
             ("程序判“夹得住：不通过”，并列出转完以后朝上、不加工、上方没有零件挡着、放得下压紧点的面："
              + alt.split("：", 1)[-1] + "——是后侧两处小平面，只能压两点、离定位支承又远，要人定。"),
             "改法要人定：侧压（推向前侧面、左端面的挡块）——这需要元件库有侧压件（M3）；或者改工序 10 的定位方式。程序不替人改工艺。"]
    para(d, lines, 90, font(27), width=1840, gap=40)
    return im


def table_frame(rec):
    im = Image.new("RGB", (W, HH), (248, 248, 248))
    d = ImageDraw.Draw(im)
    head(d, "工艺可行性五项")
    xs = [40, 380, 760]
    f = font(26)
    d.text((xs[0], 100), "项", font=f, fill=GREY)
    d.text((xs[1], 100), "只用真实件", font=f, fill=GREY)
    d.text((xs[2], 100), "真实基础板 ＋ 测试元件：说明", font=f, fill=GREY)
    y = 150
    real, test = rec["runs"]["real"]["items"], rec["runs"]["test"]["items"]
    for k in test:
        d.text((xs[0], y), k, font=font(28), fill=INK)
        for x, it in ((xs[1], real[k]), (xs[2], test[k])):
            d.text((x, y), WORD.get(it["status"], it["status"]), font=font(28), fill=COL.get(it["status"], INK))
        msgs = [m for s, m in test[k]["findings"] if s != "pass"] or [m for s, m in test[k]["findings"]][:1]
        yy = y + 42
        for m in msgs[:3]:
            for ln in wrap(d, "· " + m, font(21), 1100):
                d.text((xs[2] + 20, yy), ln, font=font(21), fill=GREY)
                yy += 28
        y = max(y + 60, yy + 16)
    lack = [m for s, m in real["库里的件够不够拼"]["findings"] if "元件库里没有" in m]
    para(d, ["只用真实件：" + (lack[0] if lack else "")], y + 10, font(24), gap=34)
    return im


def main(src: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rec = json.loads(REC.read_text(encoding="utf-8"))
    frames = [(intro(rec), 12), (shot_frame(src), 9), (clamp_frame(rec), 14), (table_frame(rec), 14)]
    for i, (im, _) in enumerate(frames):
        im.save(out / f"m1_{i:02d}.png")
    seq = out / "seq"
    seq.mkdir(exist_ok=True)
    for f in seq.glob("*.png"):
        f.unlink()
    n = 0
    for im, sec in frames[:2]:
        for _ in range(int(FPS * sec)):
            im.save(seq / f"s{n:05d}.png")
            n += 1
    cap = "转一圈：诺瑞勒孔系基础板 ＋ 测试元件；绿点是定位点；零件是问渠 STEP"
    for fp in sorted((src / "frames").glob("f*.png")):
        im = Image.new("RGB", (W, HH), (255, 255, 255))
        d = ImageDraw.Draw(im)
        head(d)
        pic = fit(Image.open(fp), 1800, 1000)
        im.paste(pic, ((W - pic.width) // 2, 90))
        d.text((40, HH - 60), cap, font=font(28), fill=INK)
        for _ in range(3):
            im.save(seq / f"s{n:05d}.png")
            n += 1
    for im, sec in frames[2:]:
        for _ in range(int(FPS * sec)):
            im.save(seq / f"s{n:05d}.png")
            n += 1
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(seq / "s%05d.png"), "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-crf", "23", str(out / "m1.mp4")], check=True)
    print(n / FPS)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
