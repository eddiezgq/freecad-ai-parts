"""组合夹具接问渠CAM（ADR-0164 第 10 节，第 6 步）：刀具扫掠区 → 拼装搜索的禁区；拼好的夹具 → 问渠CAM 的夹具与工件零点；
快移、安全高度按夹具抬高。纯函数：不联网、不调用 AI、不读数据库、不依赖 FreeCAD。

坐标：
- 程序坐标：毛坯顶面为 Z0，XY 与交给问渠CAM 的零件实体相同（零件按装夹方向摆好、包络最低角在原点，同 plan._transform）；
- 零件坐标：plan._transform 之后的零件坐标（与拼装搜索的零件长方体相同），z = 程序 z + 零件顶面高；
- 底板坐标：拼装搜索的坐标（底板顶面中心为原点）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from engine.fixture.assemble import Assembly, Box, _pose_point

UP = 1e5                      # 刀柄、主轴都在刀尖上方：禁区往上一直到这个高度（mm）
NO_MOTION = ("comment",)      # 不动刀的条目（工序说明等）


@dataclass(frozen=True)
class ToolShape:
    """刀具外形：沿刀轴、从刀尖量的若干段 (z0, z1, 半径)，与 analysis.cam.machine_sim.tool_parts 相同；
    holder_known：刀柄外形写了没有（没写时禁区只按刀径，报 unknown）"""

    number: int
    name: str
    parts: tuple[tuple[float, float, float], ...]
    holder_known: bool
    notes: tuple[str, ...] = ()                   # 刀具外形缺的（照问渠CAM 原话），F4 报 unknown


def _groups(moves: Sequence[Mapping]) -> list[list[tuple[float, float, float]]]:
    """两次快移之间的切削走刀为一组（含切削开始前刀所在的点）；固定循环一个孔一组"""
    out, cur, last = [], None, None
    for mv in moves:
        t = mv.get("t")
        if t in NO_MOTION:
            continue
        if not all(k in mv for k in ("x", "y", "z")):
            raise ValueError(f"走刀缺坐标，算不了扫掠区：{dict(mv)}")
        p = (float(mv["x"]), float(mv["y"]), float(mv["z"]))
        if not all(math.isfinite(v) for v in p):
            raise ValueError("走刀坐标不是有限数")
        if t == "rapid":
            cur = None
        elif t == "feed":
            if cur is None:
                cur = [last] if last is not None else []
                out.append(cur)
            cur.append(p)
        else:                                   # 固定循环（钻、攻丝等）：孔底到 R 平面自成一组；别的切削也当切削算（偏保守）
            g = [p] + ([(p[0], p[1], float(mv["r"]))] if mv.get("r") is not None else [])
            out.append(g)
            cur = None
        last = p
    return out


def keepout(program: Mapping, tools: Mapping[int, ToolShape], top_z: float) -> tuple[list[Box], list[str]]:
    """程序（cam_fc.program 的中间格式）→ 禁区长方体（零件坐标）与说明。每组切削走刀、刀具的每一段各一个长方体：
    四周按该段半径放宽，高度从刀尖最低处 + 段底到刀尖最高处 + 段顶；最上面一段（刀柄或没写刀柄时的刃部）一直往上到 UP"""
    boxes: list[Box] = []
    notes: list[str] = []
    for op in program.get("ops") or []:
        n = int((op.get("tool") or {}).get("n", 0))
        ts = tools.get(n)
        if ts is None or not ts.parts:
            raise ValueError(f"T{n} 没有刀具外形，算不了扫掠区")
        if not ts.holder_known:
            notes.append(f"T{n}（{ts.name}）没写刀柄外形：扫掠区只按刃部、刀杆算，刀柄碰夹具没查")
        notes += list(ts.notes)
        top_part = max(ts.parts, key=lambda q: q[1])
        for g in _groups(op.get("moves") or []):
            xs, ys, zs = [p[0] for p in g], [p[1] for p in g], [p[2] for p in g]
            for z0, z1, r in ts.parts:
                hi = UP if (z0, z1, r) == top_part else max(zs) + z1 + top_z
                boxes.append(Box((min(xs) - r, min(ys) - r, min(zs) + z0 + top_z), (max(xs) + r, max(ys) + r, hi)))
    return boxes, list(dict.fromkeys(notes))


def program_origin(a: Assembly, top_z: float) -> tuple[float, float, float]:
    """程序原点在底板坐标里的位置：零件包络最低角（零件坐标原点）摆好后、抬到零件顶面。
    交给问渠CAM 的零件实体按零件的位姿摆好（转角也转好），再平移 −原点，程序的 XY 就与底板、机床的轴同向"""
    if a.status != "ok" or a.pose is None:
        raise ValueError("夹具没拼出来，交不了问渠CAM")
    rot, tx, ty, z0 = a.pose
    lo = _pose_point((0.0, 0.0, top_z), rot, (tx, ty, z0))
    return lo


def fixtures(a: Assembly, origin: Sequence[float], plate_h: float, plate_box: Box | None = None) -> tuple[list[dict], list[float]]:
    """拼好的夹具 → 问渠CAM 的夹具（程序坐标的 box_mm）与工件零点 work_offset_mm。
    元件取实体包络（转角缸装卸时的转开扫掠区不算，加工时压臂停在压紧位置）；底板给了就也算一件。
    工件零点：底板放在工作台中心、底板底面贴工作台 → 程序原点在工作台坐标（台面中心、台面为 Z0）里的位置"""
    o = tuple(float(v) for v in origin)

    def to_prog(b: Box) -> list[float]:
        return [round(b.lo[0] - o[0], 6), round(b.lo[1] - o[1], 6), round(b.lo[2] - o[2], 6),
                round(b.hi[0] - o[0], 6), round(b.hi[1] - o[1], 6), round(b.hi[2] - o[2], 6)]
    out = []
    if plate_box is not None:
        out.append({"id": "plate", "name": "孔系底板", "box_mm": to_prog(plate_box)})
    k = 0
    for c in a.columns:
        for p in c.parts:
            for b in p.solid():
                k += 1
                out.append({"id": f"fx{k}", "name": f"{c.target} 的{_kind_text(p.elem.kind)}", "box_mm": to_prog(b)})
    return out, [round(o[0], 6), round(o[1], 6), round(plate_h + o[2], 6)]


def _kind_text(kind: str) -> str:
    from engine.fixture.elements import KIND_TEXT

    return KIND_TEXT.get(kind, kind)


def clearance_z(fx: Sequence[Mapping], margin_mm: float | None) -> float | None:
    """快移、安全高度（程序坐标）：夹具最高点 + 余量；余量没给返回 None（调用者报 unknown、不出程序）"""
    if margin_mm is None:
        return None
    if not (math.isfinite(margin_mm) and margin_mm >= 0):
        raise ValueError("安全高度余量要为不小于 0 的有限数")
    top = max((f["box_mm"][5] for f in fx), default=0.0)
    return max(top, 0.0) + float(margin_mm)


def lift_rapids(moves: list[dict], clear: float) -> list[dict]:
    """快移改成在安全高度 clear（程序坐标）以上横移：要横移时先竖直抬到 clear，横移到位，原来的目标比 clear 低就再竖直
    快移下去（保住型腔里的螺旋、斜线下刀点）。切削走刀不动；固定循环的安全高度（safe）抬到 clear"""
    out: list[dict] = []
    pos = None
    for mv in moves:
        if mv.get("t") in NO_MOTION:
            out.append(mv)
            continue
        if mv.get("t") == "rapid" and pos is None and mv["z"] < clear:   # 第一段快移：先在安全高度到位再下
            out.append({**mv, "z": clear})
        if mv.get("t") == "rapid" and pos is not None and (abs(mv["x"] - pos[0]) > 1e-9 or abs(mv["y"] - pos[1]) > 1e-9):
            if pos[2] < clear:
                out.append({**mv, "x": pos[0], "y": pos[1], "z": clear})
            out.append({**mv, "z": max(mv["z"], clear)})
            if mv["z"] < clear:
                out.append(dict(mv))
        else:
            out.append({**mv, "safe": max(float(mv["safe"]), clear)} if "safe" in mv else mv)
        if all(k in mv for k in ("x", "y", "z")):
            pos = (float(mv["x"]), float(mv["y"]), float(mv["z"]))
            if "safe" in mv:
                pos = (pos[0], pos[1], max(float(mv["safe"]), clear))
    return out


def overlap6(box_mm: Sequence[float], b: Box) -> bool:
    """程序坐标的 [x0, y0, z0, x1, y1, z1] 与长方体是否重叠（体积）"""
    lo, hi = box_mm[:3], box_mm[3:]
    return all(lo[k] < b.hi[k] - 1e-6 and b.lo[k] < hi[k] - 1e-6 for k in range(3))
