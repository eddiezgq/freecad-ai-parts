"""刀具寿命（ADR-0251，对标清单 E6）：按程序里每把刀的切削进给时间，算一刃能做几件、这一批要备几刃。

- 用量来自节拍（`sim.timing` 的 `time.by_tool`）：切削进给时间、路程、孔数，与三家数控系统“按切削进给计时”口径一致；
- 寿命来自刀具库每把刀的 `life`（企业自己定，没有缺省值）；刀号对刀具库用整机仿真设置的 `machine_sim.tools`；
- 材料组取 `kienzle` 材料行的 `iso_group`；寿命条目先找同一材料组，再找不分材料的；
- 对不上刀、没写寿命、材料组不知道、程序比定寿命时快：报未知，不估（不按泰勒公式换算）；
- 一件的切削时间就超过时间寿命：提醒（一件做不完就到寿命，要在程序中间换刀或换刃）。

纯函数：不读文件、不联网；调用方把刀具库的刀、材料组传进来。
"""

from __future__ import annotations

import math
import numbers

from analysis.cam.tools import TURNING

VC_TOL = 0.01          # 程序切削速度比定寿命时高出不到 1 % 不算“更快”（转速取整、限速带来的差别）


class LifeSetupError(ValueError):
    pass


def options(given) -> dict | None:
    """设置里的 tool_life：不写 → None（不核对）；{} 或 {"parts": 件数}"""
    if given is None:
        return None
    if given is True:
        return {}
    if not isinstance(given, dict):
        raise LifeSetupError(f"tool_life 要是对象（可写 parts 件数）：{given!r}")
    bad = sorted(set(given) - {"parts"})
    if bad:
        raise LifeSetupError(f"tool_life 不认识的项：{'、'.join(bad)}（只有 parts）")
    parts = given.get("parts")
    if parts is not None and (isinstance(parts, bool) or not isinstance(parts, numbers.Integral) or parts < 1):
        raise LifeSetupError(f"tool_life.parts 要是不小于 1 的整数：{parts!r}")
    return dict(given)


def pick(life: list[dict] | None, iso: str | None) -> tuple[dict | None, str | None]:
    """→ (寿命条目, 找不到的原因)。先同一材料组，再不分材料的"""
    if not life:
        return None, "刀具库没写寿命（life）"
    if iso:
        e = next((e for e in life if e.get("iso_group") == iso), None)
        if e:
            return e, None
    e = next((e for e in life if not e.get("iso_group")), None)
    if e:
        return e, None
    have = "、".join(sorted(str(e["iso_group"]) for e in life))
    if not iso:
        return None, f"寿命只按材料组写了（{have}），工件材料组不知道（设置没写 kienzle 材料）"
    return None, f"寿命只写了 {have} 组，没有 {iso} 组（工件材料）的"


def program_vc(tool: dict, use: dict) -> float | None:
    """这把刀在程序里的最高切削速度 m/min：车刀按工件直径（节拍里算好的 vc_work_max_m_min），铣刀、钻头按刀径 × 转速"""
    if tool.get("kind") in TURNING:
        return use.get("vc_work_max_m_min")
    d, n = tool.get("diameter_mm"), use.get("rpm_max")
    if not d or not n:
        return None
    return math.pi * float(d) * float(n) / 1000.0


def per_edge(entry: dict, use_min: float) -> dict:
    """一刃能做几件（时间、次数两个口径取小），以及做完第几件剩余寿命到预警值（预警值是剩余寿命，照西门子 $TC_MOP1 / $TC_MOP3）"""
    out: dict = {}
    n = []
    if "limit_min" in entry and use_min > 0:
        k = math.floor(entry["limit_min"] / use_min + 1e-9)
        out["parts_by_time"] = k
        n.append(k)
        if "warn_min" in entry and k >= 1:
            out["warn_after_part_time"] = max(1, math.ceil((entry["limit_min"] - entry["warn_min"]) / use_min - 1e-9))
    if "limit_count" in entry:
        out["parts_by_count"] = int(entry["limit_count"])
        n.append(int(entry["limit_count"]))
        if "warn_count" in entry:
            out["warn_after_part_count"] = int(entry["limit_count"]) - int(entry["warn_count"])
    if n:
        out["parts_per_edge"] = min(n)
    return out


def check(by_tool: dict, lib: dict, iso: str | None, opts: dict) -> tuple[list[dict], list[dict]]:
    """by_tool：节拍的 time.by_tool {"刀号": 用量}；lib：{刀号: 刀具库的刀}；iso：工件材料组或 None；opts：options() 的结果。
    → (检查条目, 每把刀一行的寿命表)"""
    checks: list[dict] = []
    rows: list[dict] = []
    parts = opts.get("parts")
    for key, use in sorted((by_tool or {}).items(), key=lambda kv: int(kv[0])):
        num = int(key)
        if num == 0:
            continue
        use_min = float(use.get("cut_s") or 0.0) / 60.0
        row = {"tool": num, "use_min": round(use_min, 3)}
        rows.append(row)
        tool = lib.get(num)
        if tool is None:
            row["status"] = "unknown"
            checks.append({"line": None, "level": "unknown",
                           "text": f"T{num}：整机仿真设置里没对应刀具库的刀（machine_sim.tools），寿命没核对"})
            continue
        row["id"] = tool["id"]
        if tool.get("kind") == "probe":
            rows.pop()
            continue
        name = f"T{num} {tool['id']}"
        entry, why = pick(tool.get("life"), iso)
        if entry is None:
            row["status"] = "unknown"
            checks.append({"line": None, "level": "unknown", "text": f"{name}：{why}，寿命没核对"})
            continue
        if entry.get("iso_group"):
            row["iso_group"] = entry["iso_group"]
        if "vc_m_min" in entry:
            vc = program_vc(tool, use)
            if vc is None:
                row["status"] = "unknown"
                checks.append({"line": None, "level": "unknown",
                               "text": f"{name}：寿命是按 vc {entry['vc_m_min']:g} m/min 定的，程序里的切削速度算不出（刀具库没写刀径或程序没给转速），寿命没核对"})
                continue
            row["vc_m_min"] = round(vc, 1)
            if vc > entry["vc_m_min"] * (1 + VC_TOL):
                row["status"] = "unknown"
                checks.append({"line": None, "level": "unknown",
                               "text": f"{name}：程序切削速度 {vc:.0f} m/min 高于定寿命时的 {entry['vc_m_min']:g} m/min，"
                                       "寿命会更短，短多少刀具库里没有（不按泰勒公式估），寿命没核对"})
                continue
        pe = per_edge(entry, use_min)
        row.update(pe)
        if "limit_min" in entry and use_min > entry["limit_min"]:
            row["status"] = "warn"
            checks.append({"line": None, "level": "warn",
                           "text": f"{name}：一件切削 {use_min:.1f} min，超过时间寿命 {entry['limit_min']:g} min——一件做不完就到寿命，"
                                   "要在程序中间换刀或换刃（或分成几个程序）"})
            continue
        k = pe.get("parts_per_edge")
        if not k:
            row["status"] = "ok"
            continue
        row["status"] = "ok"
        text = f"{name}：一件切削 {use_min:.2f} min，一刃能做 {k} 件"
        warn = [w for w in (pe.get("warn_after_part_time"), pe.get("warn_after_part_count")) if w]
        if warn:
            text += f"，做完第 {min(warn)} 件到预警值"
        if parts:
            edges = math.ceil(parts / k)
            row["edges"] = edges
            text += f"；这批 {parts} 件要 {edges} 刃"
        checks.append({"line": None, "level": "info", "text": text})
    return checks, rows
