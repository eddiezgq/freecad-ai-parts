"""变幅疲劳在界面里的那一半（细则-F25 PR ④）：载荷块表的行 ⇄ 算例的 history、逐点历程的 CSV 导入、算完后的说法。

计算在 analysis/fea/fatigue_history.py；这里不判断结果好坏。系数乘在工况的载荷上（1 = 按设好的大小），是总量不是增量。
"""

from __future__ import annotations

import csv
import math
from pathlib import Path

from assist.i18n import tr as T

COLS = ("name", "max", "min", "cycles")
METHODS = {"stress_life": "应力寿命（长寿命）", "strain_life": "应变寿命（有局部塑性、次数少）"}
MEANS = {"morrow": "平均应力：Morrow", "swt": "平均应力：SWT"}
MAX_POINTS = 200_000


class HistoryError(ValueError):
    pass


def _num(text: str, what: str) -> float:
    try:
        v = float(str(text).strip().replace(",", ""))
    except ValueError:
        raise HistoryError(f"{what}“{text}”不是数") from None
    if not math.isfinite(v):
        raise HistoryError(f"{what}“{text}”不是数")
    return v


def rows(fat: dict) -> list[dict]:
    """算例里的 blocks → 表里的行（文字）"""
    return [{"name": b.get("name") or "", **{k: f"{b[k]:g}" if k != "cycles" else f"{b[k]:.10g}" for k in ("max", "min", "cycles")}}
            for b in (fat.get("history") or {}).get("blocks") or []]


def to_history(table: list[dict], case: str, channels: dict | None, cases: list[str]) -> dict:
    """表或导入的历程 → history。两样都有、都没有、写错，报 HistoryError"""
    table = [r for r in table if any(str(r.get(k) or "").strip() for k in COLS)]
    if channels and table:
        raise HistoryError("载荷块表和导入的历程只能留一样")
    if channels:
        bad = [c["case"] for c in channels["channels"] if c["case"] not in cases]
        if bad:
            raise HistoryError(f"导入的历程用到了没有的工况：{'、'.join(bad)}")
        return channels
    if not table:
        raise HistoryError("变幅疲劳要填载荷块，或导入历程")
    case = (case or "").strip() or (cases[0] if len(cases) == 1 else "")
    if case not in cases:
        raise HistoryError(f"载荷块要乘在一个已有的工况上（现在写的是“{case}”）：先在上面的工况表里分好工况，并给每个载荷指定工况")
    out = []
    for n, r in enumerate(table, 1):
        b = {k: _num(r.get(k) or "", f"载荷块第 {n} 行的{t}") for k, t in (("max", "最大系数"), ("min", "最小系数"), ("cycles", "次数"))}
        if b["max"] <= b["min"]:
            raise HistoryError(f"载荷块第 {n} 行：最大系数要大于最小系数")
        if b["cycles"] < 1:
            raise HistoryError(f"载荷块第 {n} 行：每遍的次数不能小于 1，把一遍取长一些")
        if (r.get("name") or "").strip():
            b["name"] = r["name"].strip()
        out.append(b)
    return {"case": case, "blocks": out}


def read_csv(path: str | Path, cases: list[str]) -> dict:
    """逐点历程：第一行写工况编号（只有一个工况时可以不写），以下每行一个时刻各工况的系数。逗号、分号或制表符隔开；
    第一列名字是 time、t、时间的不用。缺数、写错报哪一行，不补"""
    p = Path(path)
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise HistoryError("文件不是文本（要 UTF-8 或 GBK 编码的 CSV）")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise HistoryError("文件是空的")
    sep = next((s for s in ("\t", ";", ",") if s in lines[0]), ",")
    table = [[c.strip() for c in r] for r in csv.reader(lines, delimiter=sep)]

    def isnum(c):
        try:
            return math.isfinite(float(c))
        except ValueError:
            return False

    head = None if all(isnum(c) for c in table[0]) else table.pop(0)
    if head is None:
        if len(table[0]) != 1 or len(cases) != 1:
            raise HistoryError("第一行要写工况编号，每列一个")
        head = [cases[0]]
    use = [(i, h) for i, h in enumerate(head) if h.casefold() not in ("time", "t", "时间", "")]
    bad = [h for _i, h in use if h not in cases]
    if bad or not use:
        raise HistoryError(f"第一行的“{'、'.join(bad) or '—'}”不是已有的工况编号（现有：{'、'.join(cases) or '没有'}）")
    if len({h for _i, h in use}) != len(use):
        raise HistoryError("同一个工况写了两列")
    if len(use) > 6:
        raise HistoryError("最多 6 个工况同步叠加")
    if not 3 <= len(table) <= MAX_POINTS:
        raise HistoryError(f"历程要有 3～{MAX_POINTS} 个点，这个文件有 {len(table)} 个")
    pts = [[] for _ in use]
    for n, r in enumerate(table, 2):
        for k, (i, h) in enumerate(use):
            if i >= len(r) or not isnum(r[i]):
                raise HistoryError(f"第 {n} 行工况 {h} 的值“{r[i] if i < len(r) else ''}”不是数")
            pts[k].append(float(r[i]))
    return {"channels": [{"case": h, "points": v} for (_i, h), v in zip(use, pts, strict=True)], "source": p.name[:300]}


def channel_lines(h: dict | None) -> str:
    """导入的历程在面板上的一行说明"""
    if not (h or {}).get("channels"):
        return ""
    c = h["channels"]
    span = "；".join(f"{x['case']} {min(x['points']):g}～{max(x['points']):g}" for x in c)
    return T(f"用导入的历程 {h.get('source') or ''}：{len(c[0]['points'])} 点，系数范围 {span}")


# ---------------------------------------------------------------- 一句话起草

def draft(statement: str, model: dict, client) -> dict:
    from assist import fea_fatigue_draft as X

    return X.draft(statement, model, client, model=getattr(client, "model", None) or X.DEFAULT_MODEL)


def draft_lines(r: dict) -> list[str]:
    out = [T(f"追问：{T(q)}") for q in r["questions"]]
    out += [T(f"未采用：{T(x['what'])}——{T(x['reason'])}") for x in r["rejected"]]
    out += [T(n) for n in r["notes"]]
    return [*out, T("已填到载荷块表里，请核对，没问题再点“应用”；表面系数、尺寸系数还是由人查表填") if r["blocks"]
            else T("表没有改动：把话补全再起草一次，或直接在表里填")]


# ---------------------------------------------------------------- 算完后的说法

def result_lines(fa: dict) -> list[str]:
    """寿命范围、每遍的循环数、提醒（细则-F25 第四节）"""
    out = []
    unit = T("遍") if fa.get("loading") == "history" else T("次")
    life = (fa.get("range") or {}).get("life") or {}
    if life:
        mean = fa["range"]["mean_stress"]
        a, b = life.get(f"neuber_{mean}"), life.get(f"glinka_{mean}")
        out.append(T(f"寿命范围：{_life(a)}～{_life(b)} {unit}（Neuber 偏保守，结论按它；Glinka 能量法较长）"))
    h = fa.get("history") or {}
    if fa.get("loading") == "history" and h:
        out.append(T(f"每遍 {h['cycles_per_repeat']:.6g} 个循环；整个寿命共 {_life(h['life_total_cycles'])} 个循环"))
    return out


def _life(v) -> str:
    return T("无限") if v is None else f"{v:.3g}"
