"""多次计算结果（问渠 CAD 0.7.4，对标 Adams 3.9：每次计算存一个结果集，叠在一张图上比）。

不依赖 FreeCAD。一次结果 = {"n": 第几次, "name": 名字, "when": 时刻, "settings": 当时的设置,
"changes": 和上一次比改了什么（一句一项）, "times_s": [...], "curves": {曲线名: [单位, 数值]}}。
只存曲线（不存零件位姿），存进文档时 gzip 压缩。最多留 KEEP 次，多了丢最早的（界面里写明）。
"""

from __future__ import annotations

import gzip
import json
import time

KEEP = 20


def make_run(runs: list, settings: dict, data: dict, curves: dict, when: float | None = None) -> dict:
    n = max((r["n"] for r in runs), default=0) + 1
    prev = runs[-1]["settings"] if runs else None
    return {"n": n, "name": f"第 {n} 次", "when": when if when is not None else time.time(), "settings": settings,
            "changes": changes(prev, settings) if prev is not None else [],
            "times_s": [float(t) for t in data["times_s"]],
            "curves": {k: [u, [float(x) for x in v]] for k, (u, v) in curves.items()}}


def add(runs: list, run: dict) -> list:
    """加一次，超过 KEEP 次丢最早的"""
    out = [*runs, run]
    return out[-KEEP:]


def _fmt(v):
    if v in (None, "", 0, 0.0):
        return "缺省"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


LABELS = {"analysis_type": "分析类型", "end_time_s": "时长 s", "output_steps": "输出点数", "integrator": "积分器",
          "rtol": "相对误差", "atol": "绝对误差", "max_step_s": "最大步长 s", "gravity_dir": "重力方向",
          "gravity_m_s2": "重力 m/s²"}


def changes(prev: dict, cur: dict) -> list[str]:
    """两次设置的差别，一项一句（给图例和结果列表的提示）"""
    out = []
    for k, label in LABELS.items():
        a, b = prev.get(k), cur.get(k)
        if a != b and not (a in (None, 0, 0.0, "") and b in (None, 0, 0.0, "")):
            out.append(f"{label}：{_fmt(a)} → {_fmt(b)}")
    da = {d["joint"]: d for d in prev.get("drives", [])}
    db = {d["joint"]: d for d in cur.get("drives", [])}
    for j in sorted(set(da) | set(db)):
        a, b = da.get(j), db.get(j)
        if a != b:
            out.append(f"驱动 {j}：{_drive(a)} → {_drive(b)}")
    ea, eb = prev.get("elements", {}), cur.get("elements", {})
    for e in sorted(set(ea) | set(eb)):
        if ea.get(e) != eb.get(e):
            out.append(f"力元 / 接触 {e}：{'新加' if e not in ea else '删了' if e not in eb else '改了'}")
    ca, cb = prev.get("couplers", {}), cur.get("couplers", {})
    if ca != cb:
        out.append("传动效率改了")
    return out


def _drive(d):
    if d is None or d.get("kind") in (None, "none"):
        return "无"
    return f"{d['kind']} {_fmt(d.get('value'))}"


def dumps(runs: list) -> bytes:
    return gzip.compress(json.dumps(runs, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0)


def loads(raw: bytes) -> list:
    if not raw:
        return []
    try:
        v = json.loads(gzip.decompress(raw).decode("utf-8"))
    except (OSError, ValueError):
        return []
    return v if isinstance(v, list) else []


def rename(runs: list, n: int, name: str) -> bool:
    for r in runs:
        if r["n"] == n:
            r["name"] = name.strip() or r["name"]
            return True
    return False


def drop(runs: list, n: int) -> list:
    return [r for r in runs if r["n"] != n]
