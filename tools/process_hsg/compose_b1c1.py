"""B1c-1 汇报图与短视频：工艺路线总表、合件工序 70 的工步与基准、待定项。读 examples/process/wqls_hsg_plan.json。

    python -m tools.process_hsg.compose_b1c1 <输出目录>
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
PLAN = ROOT / "examples" / "process" / "wqls_hsg_plan.json"
REC = ROOT / "examples" / "process" / "wqls_hsg_plan_check.json"
TITLE = "B1c-1 机壳工序数据：问渠三份工艺规程逐道录入、引用全部核对"
CN = {"plane": "平面", "point_supports": "点支承", "round_pin": "圆柱销", "diamond_pin": "削边销", "expanding_pin": "涨销",
      "diamond_expanding_pin": "削边涨销", "expanding_mandrel": "涨芯轴", "v_block": "V 形块", "adjustable_support": "可调支承",
      "probed": "在机测量", "aligned": "找正"}
KIND = {"machining": "机加", "heat_treatment": "热处理", "assembly": "装配", "inspection": "检验"}
COL = {"pass": (40, 130, 70), "unknown": (120, 60, 150), "fail": (190, 40, 40)}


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


def _short(t: str, n: int) -> str:
    return t if len(t) <= n else t[: n - 1] + "…"


def route(plan, rec):
    ops = plan["operations"]
    im, d = frame(["15 道工序、66 个工步全部转换；每个工步写明按哪几处定位（绿 = 核对通过，紫 = 有待定项）",
                   "定位面、夹紧面都指到模型上的面：零件要求里没有的 7 个面写成辅助特征，模型核对都正好一个面"])
    cols = (("上件", 1), ("下件", 2), ("合件", 3))
    for c, (name, k) in enumerate(cols):
        x = 30 + 630 * c
        d.text((x, 80), name, font=font(34), fill=NAVY)
        y = 130
        for o in [o for o in ops if o["seq"] // 1000 == k]:
            st = rec["by_operation"][str(o["seq"])]
            d.rounded_rectangle([x, y, x + 600, y + 128], 10, outline=COL[st], width=3, fill="white")
            n = sum(len(s["steps"]) for s in o.get("setups", []))
            d.text((x + 14, y + 8), f"{o['seq'] % 1000}  {_short(o['name'].split(' ')[0], 10)}  {KIND[o['kind']]}" + (f"  {n} 步" if n else ""),
                   font=font(26), fill=INK)
            locs = [loc for s in o.get("setups", []) for loc in s["locating"]]
            txt = "、".join(dict.fromkeys(CN[x["method"]] + ("（铸面）" if x.get("surface_state") == "as_cast" else "") for x in locs)) or "—"
            d.text((x + 14, y + 46), _short("定位：" + txt, 26), font=font(22), fill=GREY)
            d.text((x + 14, y + 82), _short(o.get("workstation", ""), 26), font=font(22), fill=GREY)
            y += 140
    return im


def op70(plan):
    o = next(x for x in plan["operations"] if x["seq"] == 3070)
    s = o["setups"][0]
    im, d = frame(["合件工序 70（一次装夹，B 0° / 180° 转位）：测出的针杆轴线（只定 y）用在旋梭轴孔、上轴三孔、下轴孔（紫色）",
                   "每步写做出哪个孔、做完满足哪几条要求；精镗第 8、9、13、14 步夹紧力降到 40%"])
    d.text((40, 80), "定位：" + "；".join(f"{x['id']} {CN[x['method']]}" for x in s["locating"]), font=font(26), fill=INK)
    y = 124
    for st in s["steps"]:
        ang = st.get("orientation", s["orientation"])["angle_deg"]
        col = (120, 60, 150) if "L4" in st["datums"] else INK
        d.text((40, y), st["id"], font=font(22), fill=INK)
        d.text((100, y), f"B {ang}°", font=font(22), fill=GREY)
        d.text((200, y), " ".join(st["datums"]), font=font(22), fill=col)
        d.text((420, y), _short(st["content"], 46), font=font(22), fill=INK)
        if st.get("realizes"):
            d.text((1500, y), _short("、".join(r.split(":")[1] for r in st["realizes"]), 18), font=font(22), fill=(40, 130, 70))
        y += 41
    return im


def questions(plan):
    im, d = frame(["待定项 10 条都交问渠：原文前后对不上，或没写清楚；相关工序先判“判不了”，不替问渠定"])
    y = 90
    for q in plan["open_questions"]:
        d.text((40, y), q["id"], font=font(28), fill=(120, 60, 150))
        t = q["text"]
        for i in range(0, min(len(t), 140), 70):
            d.text((120, y), t[i:i + 70] + ("…" if i == 70 and len(t) > 140 else ""), font=font(24), fill=INK)
            y += 34
        y += 12
    return im


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    rec = json.loads(REC.read_text(encoding="utf-8"))
    frames = [(route(plan, rec), 9), (op70(plan), 10), (questions(plan), 9)]
    seq = out / "seq"
    seq.mkdir(exist_ok=True)
    for f in seq.glob("*.png"):
        f.unlink()
    n = 0
    for k, (im, sec) in enumerate(frames):
        im.save(out / f"b1c1_{k + 1}.png")
        for _ in range(int(FPS * sec)):
            im.save(seq / f"s{n:05d}.png")
            n += 1
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(seq / "s%05d.png"), "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-crf", "23", str(out / "b1c1_plan.mp4")], check=True)
    print("seconds", n / FPS)


if __name__ == "__main__":
    main()
