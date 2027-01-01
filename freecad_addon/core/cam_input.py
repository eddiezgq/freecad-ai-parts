"""数控编程窗口的输入解析（ADR-0059，M11 第二步）：纯函数，便于测试。

铣削特征每行一项（数字用空格或逗号分隔，单位 mm）：
  外轮廓 x0 y0 x1 y1 圆角 深      型腔 x0 y0 x1 y1 圆角 深
外轮廓、型腔一行末尾可加“磨损补偿”（ADR-0223、0228）：程序出 G41 D / G40，机床 D 号只放磨损
  槽 ax ay bx by 宽 深             孔 直径 深 x1 y1 x2 y2 …
槽一行末尾可加“摆线”（ADR-0229）：刀比槽窄、绕圈前进，可再写“步距 1.5”（每圈前进量 mm，缺省 0.1 倍刀径）
孔一行末尾可加（ADR-0174）：全径深 | 钻尖深（孔深口径；不写报未知、按钻尖深出）、顶角 118、通孔（深写 0，钻到毛坯底再破出）、破出 1

英文词也认（英文界面的提示就这样写）：contour / pocket … wear comp，slot … trochoidal step 1.5，
hole … full depth | tip depth、tip angle 118、through、breakthrough 1
"""

from __future__ import annotations

import re

KINDS = {"外轮廓": "contour", "contour": "contour", "型腔": "pocket", "pocket": "pocket", "槽": "slot", "键槽": "slot",
         "slot": "slot", "孔": "holes", "hole": "holes", "holes": "holes"}
# 行末的英文词 → 中文词（长的在前；整词才换，breakthrough 里的 through 不算）
WORDS = {"trochoidal": "摆线", "breakthrough": "破出", "full depth": "全径深", "tip depth": "钻尖深", "tip angle": "顶角", "wear comp": "磨损补偿",
         "through": "通孔", "step": "步距"}
_WORDS = re.compile(r"(?<![\w.])(" + "|".join(w.replace(" ", r"\s+") for w in WORDS) + r")(?![\w.])", re.IGNORECASE)


class InputError(ValueError):
    pass


def _nums(text: str) -> list[float]:
    try:
        return [float(x) for x in re.split(r"[\s,，;；]+", text.strip()) if x]
    except ValueError as exc:
        raise InputError(f"不是数字：{text}") from exc


def parse_features(text: str) -> list[dict]:
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        word, _, rest = line.partition(" ")
        kind = KINDS.get(word.strip().lower())
        rest = _WORDS.sub(lambda m: WORDS[" ".join(m.group(1).lower().split())], rest)
        if kind is None:
            raise InputError(f"第 {n} 行：开头要是 外轮廓、型腔、槽 或 孔")
        wear = False
        if kind in ("contour", "pocket"):              # 外轮廓（ADR-0223）、型腔（ADR-0228）
            rest, k = re.subn(r"(^|\s)磨损补偿(?=\s|$)", " ", rest)
            wear = bool(k)
        troch = {}
        if kind == "slot":                                  # 摆线铣槽（ADR-0229）：“摆线”，可再写“步距 1.5”
            rest, k = re.subn(r"(^|\s)摆线(?=\s|$)", " ", rest)
            if k:
                troch["troch"] = True
                m = re.search(r"(^|\s)步距\s+(\S+)", rest)
                if m:
                    troch["pitch"] = _nums(m.group(2))[0]
                    rest = rest[:m.start()] + " " + rest[m.end():]
            elif re.search(r"(^|\s)步距(?=\s|$)", rest):
                raise InputError(f"第 {n} 行：步距只用于摆线铣槽（行里要写“摆线”）")
        v = _nums(rest) if kind != "holes" else []
        if kind in ("contour", "pocket"):
            if len(v) != 6:
                raise InputError(f"第 {n} 行：{word} 要 6 个数：x0 y0 x1 y1 圆角 深")
            out.append({"type": kind, "rect": v[:4], "corner_r": v[4], "depth": v[5], **({"comp": "wear"} if wear else {})})
        elif kind == "slot":
            if len(v) != 6:
                raise InputError(f"第 {n} 行：槽要 6 个数：ax ay bx by 宽 深")
            out.append({"type": "slot", "a": v[:2], "b": v[2:4], "width": v[4], "depth": v[5], **troch})
        else:
            extra: dict = {}
            toks = re.split(r"[\s,，;；]+", rest.strip())
            nums, k = [], 0
            while k < len(toks):
                w = toks[k]
                if w in ("全径深", "钻尖深"):
                    extra["depth_ref"] = "full" if w == "全径深" else "tip"
                elif w == "通孔":
                    extra["through"] = True
                elif w in ("顶角", "破出"):
                    if k + 1 >= len(toks):
                        raise InputError(f"第 {n} 行：{w} 后面要一个数")
                    extra["tip_angle_deg" if w == "顶角" else "breakthrough_mm"] = _nums(toks[k + 1])[0]
                    k += 1
                elif w:
                    nums.append(w)
                k += 1
            v = _nums(" ".join(nums))
            if len(v) < 4 or len(v) % 2:
                raise InputError(f"第 {n} 行：孔要 直径 深 再加成对的 x y")
            f = {"type": "holes", "d": v[0], "depth": v[1], "points": [v[i:i + 2] for i in range(2, len(v), 2)], **extra}
            if f.get("through"):
                f.pop("depth")
            out.append(f)
    if not out:
        raise InputError("没有特征")
    return out


def parse_box(text: str) -> list[float]:
    v = _nums(text)
    if len(v) != 4 or v[2] <= v[0] or v[3] <= v[1]:
        raise InputError("毛坯要 4 个数：x0 y0 x1 y1（x1 > x0、y1 > y0）")
    return v


def summary(out: dict) -> str:
    """结果一行摘要。"""
    if out.get("status") != "ok":
        return "没有算出：" + "；".join(out.get("messages", []))
    d = out["data"]
    verdict = {"ok": "检查通过", "warn": "有提醒", "unknown": "部分待确认", "error": "有错误"}[d["verdict"]]
    if d["verdict"] in ("warn", "error") and d.get("unknowns"):    # 提醒、错误不盖住没查的项（M49）
        verdict += f"，另有 {d['unknowns']} 项待确认"
    t = d["total_time_s"]
    return f"{verdict}；{len(d['programs'])} 个程序，加工时间约 {t / 60:.1f} min（{t:.0f} s）"
