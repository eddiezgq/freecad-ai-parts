"""B1c-4c 汇报图与短视频：合件 C40（问渠 P27）拆成 6 条宽度带位置度（ADR-0199）。

    python -m tools.process_hsg.compose_b1c4c <render_hsg_f.py 合件输出目录> <输出目录>

数都从仓库的记录读（零件要求、带模型核对的记录、F7、缺数据清单）；方向余弦的小例子数照 tests/test_process_f7.py 的手算。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from engine.partreq.check import check
from freecad_addon.core.gdt_layout import direction_label
from tools.a4_media.compose_a4 import FPS, GREY, HH, INK, NAVY, WORD, W
from tools.fixture_media.compose import font
from tools.process_hsg.compose_b1c4b import fit, wrap

ROOT = Path(__file__).resolve().parents[2]
TITLE = "B1c-4c 合件摆轴孔位置（问渠 P27）：从一句文字变成 6 条可核对的位置度"
NEW = ["C40", "C43", "C44", "C45", "C46", "C47"]
COL = {"pass": (40, 140, 70), "unknown": (130, 80, 170), "fail": (190, 40, 40), "warn": (200, 130, 0)}


def head(d: ImageDraw.ImageDraw, sub: str = "") -> None:
    d.rectangle([0, 0, W, 64], fill=NAVY)
    d.text((24, 12), TITLE + (f" —— {sub}" if sub else ""), font=font(30), fill="white")


def para(d, lines, y, f, width=1800, x=40, gap=46):
    for t in lines:
        for ln in wrap(d, t, f, width):
            d.text((x, y), ln, font=f, fill=INK)
            y += gap
        y += 10
    return y


def intro(req: dict) -> Image.Image:
    im = Image.new("RGB", (W, HH), (248, 248, 248))
    d = ImageDraw.Draw(im)
    head(d)
    q = next(q for q in req["open_questions"] if set(NEW) <= set(q.get("characteristics", [])))
    lines = ["问渠合件特性表 P27：“送布摆轴、抬牙摆轴、调节器轴的位置 —— 对旋梭轴孔 ± 0.1（y、z）”。原来只能记成一句文字（C40），程序判不了。",
             "格式先加一个字段（ADR-0199）：宽度公差带的方向 zone_direction。一个方向一条特性、一个球标；“± 0.1”记成带的全宽 0.2。",
             "C40 拆成 6 条：送布摆轴、抬牙摆轴、调节器轴孔，各 y、z 两向；两孔的按公共轴线评（CZ）；理论位置取问渠模型。",
             "程序新查三件事：方向不能是零向量；被测是轴线时方向要垂直于轴线（被测是平面时沿法向）；轴线的宽度带没写方向，判不了（unknown）。",
             (f"还差问渠一件事（待定项 {q['id']}）：P27 只写了基准 E。只有 E 时零件可以绕 E 转，y、z 两个方向定不下来；问渠工序 90 测量时用"
              "“下件 A + 两工艺孔”建坐标。请问渠确认基准体系，定之前这 6 条判“判不了”。"),
             ("定位误差：按目前只写的基准 E，6 条都在合件工序 70 一次装夹里做出，定位误差 0；但基准体系一变就可能不是同一次装夹，"
              "所以 F7 也先判“判不了”，问渠定了再算。")]
    para(d, lines, 110, font(30))
    return im


def view_frame(src: Path) -> Image.Image:
    im = Image.new("RGB", (W, HH), (255, 255, 255))
    d = ImageDraw.Draw(im)
    head(d, "FreeCAD 里的三维标注")
    shot = fit(Image.open(src / "view4.png"), 1840, 950)
    im.paste(shot, ((W - shot.width) // 2, 80))
    para(d, [("视图“送布、抬牙、调节器”：球标 40、43–47 是新的 6 条位置度。框格（位置度 0.2 | E）右边的小框是方向：箭头 + y 或 z，"
              "意思是两平行面之间的距离沿这个方向量。")], 1060, font(28), gap=40)
    return im


def table_frame(req: dict, rec: dict, f7: dict) -> Image.Image:
    im = Image.new("RGB", (W, HH), (248, 248, 248))
    d = ImageDraw.Draw(im)
    head(d, "6 条逐条")
    rep = check(req)
    zfind = {f.message.split("（")[0].replace("特性 ", ""): f.status
             for r in rep.results if r.check == "partreq_zone_direction" for f in r.findings}
    by = rec["wqls_hsg_p.json"]["by_characteristic"]
    rows7 = {r["char"]: r for r in f7["rows"]}
    feats = {f["id"]: f["name"] for f in req["features"]}
    hdr = ["特性", "球标", "被测要素", "方向", "带宽", "理论位置 (y, z)", "方向核对", "带模型核对", "定位误差（F7）"]
    xs = [40, 170, 270, 820, 930, 1050, 1300, 1490, 1680]
    f, fb = font(26), font(26)
    y = 100
    for x, t in zip(xs, hdr, strict=True):
        d.text((x, y), t, font=fb, fill=GREY)
    y += 50
    for cid in NEW:
        c = next(c for c in req["characteristics"] if c["id"] == cid)
        r7 = rows7[f"p:{cid}"]
        pt = c["basic"]["point_mm"]
        cells = [(cid, INK), (str(c["balloon"]), INK), ("、".join(feats[x].split("（")[0] for x in c["features"])
                                                        + (" CZ" if "CZ" in c.get("modifiers", []) else ""), INK),
                 (direction_label(c["zone_direction"]), INK), (f"{c['tolerance_mm']:g}", INK), (f"({pt[1]:g}, {pt[2]:g})", INK),
                 (WORD[zfind[cid]], COL[zfind[cid]]), (WORD[by[cid]], COL[by[cid]]),
                 (f"{r7['delta_mm']:g}，{WORD[r7['status']]}" if r7["delta_mm"] is not None else WORD[r7["status"]], COL[r7["status"]])]
        for x, (t, col) in zip(xs, cells, strict=True):
            d.text((x, y), t, font=f, fill=col)
        y += 54
    q = next(q for q in req["open_questions"] if set(NEW) <= set(q.get("characteristics", [])))
    old = [cid for cid in ("C17", "C18", "C38", "C39") if zfind.get(cid) == "unknown"]
    para(d, [f"“带模型核对”判不了，是因为待定项 {q['id']}（只写了基准 E，等问渠定基准体系）；方向核对本身都通过。",
             (f"原来就判不了的轴线平行度：合件 {'、'.join(old)}、上件 C11（公差带形状问渠没写）。现在多一个理由——没写方向；"
              "问渠回答“两平行面”时要一并给方向。")], y + 40, font(28), gap=42)
    return im


def calc_frame() -> Image.Image:
    im = Image.new("RGB", (W, HH), (255, 255, 255))
    d = ImageDraw.Draw(im)
    head(d, "方向怎么进定位误差（手算小例子）")
    # 示意：支承平面、法向 n、方向 d
    ox, oy = 360, 760
    d.line([ox - 260, oy, ox + 300, oy], fill=GREY, width=4)
    for sx in (ox - 200, ox + 40, ox + 240):
        d.polygon([(sx - 18, oy), (sx + 18, oy), (sx, oy - 30)], fill=(60, 120, 200))
    d.line([ox, oy - 40, ox, oy - 360], fill=(60, 120, 200), width=5)
    d.polygon([(ox - 12, oy - 350), (ox + 12, oy - 350), (ox, oy - 380)], fill=(60, 120, 200))
    d.text((ox + 14, oy - 390), "支承法向 n", font=font(28), fill=(60, 120, 200))
    d.line([ox, oy - 40, ox + 192, oy - 296], fill=(190, 80, 40), width=5)
    d.polygon([(ox + 180, oy - 300), (ox + 200, oy - 286), (ox + 204, oy - 318)], fill=(190, 80, 40))
    d.text((ox + 210, oy - 330), "宽度带方向 d", font=font(28), fill=(190, 80, 40))
    d.text((ox - 250, oy + 20), "零件落在三个支承上，支承高低引起要素沿 n 偏移", font=font(26), fill=INK)
    lines = ["小例子（tests/test_process_f7.py）：支承 (0,0)、(100,0)、(0,100)，横孔在 (150, 50)。",
             "每个支承 ±(定位面平面度 0.02/2 + 等高 0.004/2) = ±0.012；重心坐标 (−1, 1.5, 0.5)，绝对值和 3。",
             "沿法向的偏移 3 × 0.012 = 0.036（单边）。",
             "d 沿 n（z 或 −z）：ΔD = 2 × 0.036 = 0.072，照常判。",
             ("d 不沿 n：沿法向的部分乘 |cos(d, n)|，只作下限——d = (0, 0.6, 0.8) 下限 0.8 × 0.072 = 0.0576，d 沿 y 下限 0；"
              "支承高低不一时零件会倾斜，离支承面高 h 的孔还在面内横移约 θ·h，本步没有算法，所以判“判不了”，不当 0。"),
             "在机测量：只看写的这一个方向（先投影到垂直于被测轴线的平面）；不在测量建出的方向里，判不了。"]
    para(d, lines, 140, font(30), width=1050, x=820)
    return im


def main(src: Path, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    ex = ROOT / "examples"
    req = json.loads((ex / "partreq" / "wqls_hsg_p.json").read_text(encoding="utf-8"))
    rec = json.loads((ex / "partreq" / "wqls_hsg_check.json").read_text(encoding="utf-8"))
    f7 = json.loads((ex / "process" / "wqls_hsg_f7.json").read_text(encoding="utf-8"))
    frames = [(intro(req), 12), (view_frame(src), 9), (table_frame(req, rec, f7), 12), (calc_frame(), 12)]
    for i, (im, _) in enumerate(frames):
        im.save(out / f"b1c4c_{i:02d}.png")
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
                    "-pix_fmt", "yuv420p", "-crf", "23", str(out / "b1c4c.mp4")], check=True)
    print(n / FPS)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
