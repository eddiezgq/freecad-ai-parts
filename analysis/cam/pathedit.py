"""刀路编辑（ADR-0235，对标清单 H5）：在一道工序的中间格式刀路上反向、重排、删段、截取。

刀路按“段”编辑：一段 = 连续的切削动作（feed、drill、tap 等非快移），连同段前在同一 XY 上的下降快移、段后在同一 XY 上的抬刀快移。
段与段之间改 XY 的快移是“连接”，编辑后按安全高度重排：段尾抬到安全高度 → 快移到下一段起点上方 → 接下一段自己的下降快移。
编辑记在工序上（Edits），每次重算刀路后按顺序重新套用，参数改了编辑不丢；段号对不上时报错，不猜。纯函数。
"""

from __future__ import annotations

import math

OPS = ("reverse", "reorder", "drop", "keep")
XY_TOL = 1e-6


class PathEditError(ValueError):
    pass


def _xy(m):
    return (float(m["x"]), float(m["y"]))


def _same_xy(a, b) -> bool:
    return abs(a[0] - b[0]) <= XY_TOL and abs(a[1] - b[1]) <= XY_TOL


def blocks(moves: list[dict]) -> tuple[list[dict], list[dict]]:
    """→ (开头的注释等非运动动作, 段列表)。段：{"lead": 下降快移, "cut": 切削动作, "tail": 抬刀快移}"""
    head, out = [], []
    i, n = 0, len(moves)
    while i < n and moves[i].get("t") == "comment":
        head.append(moves[i])
        i += 1
    pend: list[dict] = []                    # 还没归属的快移
    cur = None
    for m in moves[i:]:
        t = m.get("t")
        if t == "rapid":
            last = (cur["tail"] or [c for c in cur["cut"] if "z" in c])[-1] if cur is not None else None
            if (cur is not None and not cur["tail_closed"] and _same_xy(_xy(m), _xy(last))
                    and float(m["z"]) >= float(last["z"]) - 1e-9):        # 段后同一 XY 往上的快移是抬刀；一往下就是下一段的下降
                cur["tail"].append(m)
            else:
                if cur is not None:
                    cur["tail_closed"] = True
                pend.append(m)
            continue
        if t == "comment":
            if cur is not None and not cur["tail_closed"] and not cur["tail"]:
                cur["cut"].append(m)
            else:
                pend.append(m)
            continue
        if cur is None or cur["tail"] or cur["tail_closed"]:
            rap = [r for r in pend if r.get("t") == "rapid"]
            p0 = _xy(rap[-1]) if rap else None             # 切削从最后一个快移停下的地方开始（斜线 / 螺旋下刀的第一步就改了 XY）
            lead = []
            for r in reversed(pend):             # 段前同一 XY 的下降快移（从后往前，XY 一变就停）
                if r.get("t") == "rapid" and p0 is not None and _same_xy(_xy(r), p0):
                    lead.insert(0, r)
                else:
                    break
            cur = {"lead": lead, "cut": [m], "tail": [], "tail_closed": False}
            out.append(cur)
            pend = []
        else:
            cur["cut"].append(m)
    for b in out:
        b.pop("tail_closed", None)
    return head, out


def safe_z(moves: list[dict]) -> float:
    zs = [float(m["z"]) for m in moves if m.get("t") == "rapid"]
    if not zs:
        raise PathEditError("刀路里没有快移，找不到安全高度，不能编辑")
    return max(zs)


def _end(b):
    for m in reversed(b["tail"] + [c for c in b["cut"] if "x" in c]):
        return (float(m["x"]), float(m["y"]), float(m["z"]))
    raise PathEditError("段里没有坐标")


def _start(b):
    for m in b["lead"] + [c for c in b["cut"] if "x" in c]:
        return (float(m["x"]), float(m["y"]), float(m["z"]))
    raise PathEditError("段里没有坐标")


def assemble(head: list[dict], bl: list[dict], safe: float) -> list[dict]:
    """段 → 刀路：段间抬到安全高度、平移到下一段起点上方"""
    out = list(head)
    for b in bl:
        x, y, _z = _start(b)
        out.append({"t": "rapid", "x": x, "y": y, "z": safe})
        out += b["lead"] + b["cut"] + b["tail"]
        ex, ey, ez = _end(b)
        if ez < safe - 1e-9:
            out.append({"t": "rapid", "x": ex, "y": ey, "z": safe})
    cleaned = []                                  # 去掉重复的快移（与上一个动作同一点）
    for m in out:
        if (m.get("t") == "rapid" and cleaned and "x" in cleaned[-1]
                and all(abs(float(m[c]) - float(cleaned[-1][c])) <= 1e-9 for c in "xyz")):
            continue
        cleaned.append(m)
    return cleaned


def _reverse_block(b: dict) -> dict:
    """一段反着走：切削点倒序，每一小段沿用原来走这一小段的进给；新起点在原来的终点，要下刀时按原来下刀的进给；
    走回原来的下刀点上方（原下降快移的最低点）那一步按进给抬起"""
    if any(m.get("t") not in ("feed", "comment") for m in b["cut"]):
        raise PathEditError("这段里有钻孔、攻丝等固定动作，不能反向")
    if any(m.get("comp") is not None for m in b["cut"]):
        raise PathEditError("磨损模式刀补的工序不能反向（开关刀补的直线段方向是定的）")
    if not b["lead"]:
        raise PathEditError("这段前面没有下降快移，不能反向")
    notes = [m for m in b["cut"] if m.get("t") == "comment"]
    P = [b["lead"][-1]] + [m for m in b["cut"] if m.get("t") == "feed"]
    if len(P) > 1 and float(P[1]["z"]) < float(P[0]["z"]) - 1e-9 and not _same_xy(_xy(P[1]), _xy(P[0])):
        raise PathEditError("这段是斜线 / 螺旋下刀进刀的：反向后要在材料里竖直下刀，不能反向")
    pk = P[-1]
    xk, yk, zk = float(pk["x"]), float(pk["y"]), float(pk["z"])
    lead = [{"t": "rapid", "x": xk, "y": yk, "z": float(r["z"])} for r in b["lead"] if float(r["z"]) > zk + 1e-9]
    cut = list(notes)
    if not lead or abs(float(lead[-1]["z"]) - zk) > 1e-9:
        if lead and float(b["lead"][-1]["z"]) > zk + 1e-9:
            cut.append({"t": "feed", "x": xk, "y": yk, "z": zk, "f": P[1]["f"]})     # 新下刀：按原来下刀那一步的进给
        else:
            lead.append({"t": "rapid", "x": xk, "y": yk, "z": zk})
    for i in range(len(P) - 1, 0, -1):            # 原来 P[i-1] → P[i]（进给 P[i].f），现在 P[i] → P[i-1]
        a = P[i - 1]
        cut.append({"t": "feed", "x": float(a["x"]), "y": float(a["y"]), "z": float(a["z"]), "f": P[i]["f"]})
    x0, y0 = float(P[0]["x"]), float(P[0]["y"])
    if len(cut) >= 2 and cut[-1]["t"] == "feed":                # 最后一步若是原来的竖直下刀倒过来（竖直往上）：沿刚切过的孔快移抬刀
        q = cut[-2] if "x" in cut[-2] else None
        if q is not None and _same_xy(_xy(q), (x0, y0)) and float(cut[-1]["z"]) > float(q["z"]):
            cut[-1] = {"t": "rapid", "x": x0, "y": y0, "z": float(cut[-1]["z"])}
    tail = [{"t": "rapid", "x": x0, "y": y0, "z": float(r["z"])} for r in reversed(b["lead"][:-1])]
    if cut and cut[-1]["t"] == "rapid":
        tail.insert(0, cut.pop())
    return {"lead": lead, "cut": cut, "tail": tail}


def reverse(head, bl):
    return head, [_reverse_block(b) for b in reversed(bl)]


def reorder(head, bl):
    """按最短空走重排：同一层（段里最低 Z 相同，差 1e-6 以内）里从当前位置挑最近的段；层与层的先后不变（先切的层还是先切，不会先切深层）"""
    levels: list[tuple[float, list[dict]]] = []
    for b in bl:
        zmin = min(float(m["z"]) for m in b["cut"] if "z" in m)
        if levels and abs(levels[-1][0] - zmin) <= 1e-6:
            levels[-1][1].append(b)
        else:
            levels.append((zmin, [b]))
    out, pos = [], None
    for _z, group in levels:
        left = list(group)
        while left:
            if pos is None:
                b = left.pop(0)
            else:
                k = min(range(len(left)), key=lambda q: math.dist(pos[:2], _start(left[q])[:2]))
                b = left.pop(k)
            out.append(b)
            pos = _end(b)
    return head, out


def _check_idx(ks, n):
    bad = [k for k in ks if not 1 <= k <= n]
    if bad:
        raise PathEditError(f"刀路编辑：第 {bad[0]} 段不存在（现在共 {n} 段）——刀路重算后段数变了，请清除或改编辑")


def apply(moves: list[dict], edits: list[dict]) -> list[dict]:
    """按顺序套用编辑 → 新刀路。每条编辑：{"op": "reverse" | "reorder"} 或 {"op": "drop", "blocks": [段号, ..]}（1 起）
    或 {"op": "keep", "from": 段号, "to": 段号}（只留这几段，拆分工序用）"""
    if not edits:
        return moves
    safe = safe_z(moves)
    head, bl = blocks(moves)
    if not bl:
        raise PathEditError("刀路里没有切削段，不能编辑")
    for e in edits:
        op = e.get("op")
        if op == "reverse":
            head, bl = reverse(head, bl)
        elif op == "reorder":
            head, bl = reorder(head, bl)
        elif op == "drop":
            ks = sorted({int(k) for k in e.get("blocks") or []})
            _check_idx(ks, len(bl))
            if len(ks) >= len(bl):
                raise PathEditError("刀路编辑：不能把所有段都删掉（要删整道工序就删工序）")
            bl = [b for i, b in enumerate(bl, 1) if i not in ks]
        elif op == "keep":
            a, b_ = int(e["from"]), int(e["to"])
            _check_idx([a, b_], len(bl))
            if a > b_:
                raise PathEditError(f"刀路编辑：截取的起止段 {a} > {b_}")
            bl = bl[a - 1:b_]
        else:
            raise PathEditError(f"刀路编辑：不认识的编辑 {op!r}")
    return assemble(head, bl, safe)


def count(moves: list[dict]) -> int:
    return len(blocks(moves)[1])


def parse_blocks(text: str) -> list[int]:
    """“2, 5-7” → [2, 5, 6, 7]（全角逗号、顿号、波浪线也认）"""
    out = []
    for part in text.replace("，", ",").replace("、", ",").replace("～", "-").replace("~", "-").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
            out += list(range(min(a, b), max(a, b) + 1))
        else:
            out.append(int(part))
    return out
