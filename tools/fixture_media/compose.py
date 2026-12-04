"""阶段汇报的成品（ADR-0164）：给 render.py 出的帧加中文标题和字幕、编成 MP4，并拼 5 个零件的总览图（带图例）。
要 Pillow、ffmpeg 和中文字体（Noto Sans CJK）。

    python3 tools/fixture_media/compose.py <输出目录> [标题]
    python3 tools/fixture_media/compose.py <输出目录> --records      # 第 7 步：台账、记录、找旧夹具（render_records.py 的帧）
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


def _card(lines, size=(1280, 800)) -> Image.Image:
    """白底卡片：lines 是 (文字, 字号, 颜色)"""
    im = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(im)
    y = 90
    for t, sz, col in lines:
        if isinstance(t, (list, tuple)):                # 表格一行：按固定的列位置画（中文字宽和空格不一样，不能用空格对齐）
            for x, cell in zip((40, 560, 700, 840), t, strict=False):
                d.text((x, y), str(cell), font=font(sz), fill=col)
        else:
            d.text((40, y), t, font=font(sz), fill=col)
        y += int(sz * 1.45)
    return im


def _names(text: str, ids: dict) -> str:
    for k, v in ids.items():
        text = text.replace(k, v)
    return text


def records(out: Path) -> None:
    """第 7 步：旧夹具转一圈 → 库存台账（装、拆）→ 找旧夹具与复用 → 复用后的夹具转一圈 → 接问渠CAM 刀路 → 程序"""
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    title = "问渠 CAD · 组合夹具：库存台账、夹具记录、相似零件找旧夹具（ADR-0164 第 7 步）"
    big, mid, small = font(30), 26, 22
    dark, grey, green, red, purple = (20, 20, 20), (90, 90, 90), (20, 140, 60), (200, 30, 30), (150, 40, 170)
    rec, st = s["record"], s["stock"]
    ids = s.get("names", {})
    seq = []                                                         # (图, 字幕)

    def hold(im, cap, n):
        seq.extend([(im, cap)] * n)

    def frames(a, b, cap):
        for i in range(a, b):
            seq.append((Image.open(out / "frames" / f"f{i:04d}.png").convert("RGB"), cap))

    hold(_card([("这一步做了什么", 34, dark), ("", 12, dark),
                ("1. 库存台账：每次元件进出写一行，只追加、哈希成链；现有库存 = 逐行相加", mid, dark),
                ("2. 夹具记录：校核通过的方案才能存；存了就冻结（改一个数就对不上），改动出新版本", mid, dark),
                ("3. 相似零件找旧夹具：按形状打分排序（不用大模型），找回来一律按新零件全套重新校核", mid, dark),
                ("", 12, dark), (f"元件库：{s['source']}", small, grey),
                ("零件：箱体 B（测试零件）与它的变体箱体 B′（长边加 5%，型腔和孔跟着挪）", small, grey)]),
         "第 7 步：库存、夹具记录、相似零件找旧夹具", 40)
    frames(*s["seg_old"], f"箱体 B 的夹具接问渠CAM 出了程序，存为夹具记录 {rec['id']}（零件外形指纹 {rec['part_sha']}…）")
    rows = [("装上、拆下一次，库存回到原数（含底板）", 32, dark), ("", 10, dark),
            (("元件", "装之前", "装上后", "拆下后"), mid, grey)]
    for (nm, a), (_, b), (_, c) in zip(st["before"], st["mounted"], st["after"], strict=True):
        rows.append(((nm, a, b, c), mid, dark if a == c else red))
    rows += [("", 10, dark), ("台账（每行带上一行的哈希；改任何一行，后面都接不上）：", small, grey)]
    for q in s["ledger"]:
        rows.append((f"第 {q[0]} 行  {q[1]}  操作人 {q[2]}  {q[3] or '':<8} 件数合计 {q[4]:+d}   hash {q[5]}…  上一行 {q[6]}…",
                     small, dark))
    rows.append((f"夹具记录 {rec['id']} 的状态由台账推出：装上后“在用”，拆下后“已拆”", small, green))
    hold(_card(rows), f"库存台账：装上扣、拆下还；{rec['id']} 装上时底板和元件都不能给别的夹具用", 60)
    ru = s["reuse"]
    lines = [("箱体 B′ 找旧夹具（按形状相近排序，分数小的更相近）", 32, dark), ("", 10, dark)]
    for rid, pname, score, note in s["rank"]:
        lines.append((f"{rid}  {pname}  相近度分数 {score:g}{'  在用' if note else ''}", mid, dark))
    lines += [("", 10, dark), (f"按箱体 B′ 全套重新校核：{ru['kind']}", 30, green if ru["usable"] else red),
              ("（只用旧夹具那套元件拼得出；接问渠CAM 按刀具扫掠区再拼后，和旧夹具比变了的柱子：）", small, grey)]
    for c in ru.get("changed_final", ru["changed"]):
        lines.append(("  " + _names(c, ids), small, purple if c.startswith("新") else grey))
    hold(_card(lines), "相似零件找旧夹具：排第一的是箱体 B 的记录，换到新零件上重新校核通过", 60)
    v = s["variant"]
    frames(*s["seg_new"], f"复用后的夹具（紫色是挪过的柱子）：F1、F2、F5 {'全部通过' if v['passed'] else '没通过'}")
    frames(*s["seg_cam"], "接问渠CAM：刀具沿程序走一遍，整机仿真不碰夹具")
    lines = [(f"箱体 B′ 的程序已放行，存为夹具记录 {v.get('record', '—')}", 32, dark), ("", 10, dark)]
    for p in v["programs"]:
        lines.append((f"程序 {p['name']}", small, grey))
        lines.append((f"SHA-256 {p['sha256'][:32]}…（存进夹具记录）", small, grey))
    lines.append(("", 10, dark))
    for ln in v.get("head", [])[:12]:
        lines.append((ln[:90], 20, (60, 60, 60)))
    hold(_card(lines), "一路走到程序：找回旧夹具 → 复用 → 校核 → 问渠CAM → 放行", 48)
    (out / "cap").mkdir(exist_ok=True)
    for i, (im, cap) in enumerate(seq):
        im = im.copy()
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, im.width, 60], fill=(30, 40, 60))
        d.text((20, 12), title, font=big if len(title) < 40 else font(26), fill=(255, 255, 255))
        d.rectangle([0, im.height - 64, im.width, im.height], fill=(245, 245, 245))
        d.text((20, im.height - 52), cap, font=font(28), fill=(20, 20, 20))
        im.save(out / "cap" / f"f{i:04d}.png")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", "12", "-i", str(out / "cap" / "f%04d.png"),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "22", str(out / "fixture_records.mp4")], check=True)
    for k, i in (("stock", 40 + s["seg_old"][1] - s["seg_old"][0] + 5), ("reuse", 40 + s["seg_old"][1] + 65),
                 ("variant", 40 + s["seg_old"][1] + 120 + 18)):
        Image.open(out / "cap" / f"f{min(i, len(seq) - 1):04d}.png").save(out / f"records_{k}.png")


if __name__ == "__main__":
    if "--records" in sys.argv:
        out = Path(sys.argv[1])
        records(out)
        print(f"视频 {out / 'fixture_records.mp4'}，截图 records_*.png")
        sys.exit(0)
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
