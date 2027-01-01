"""分步加载在界面里的那一半（细则-F24 PR ③）：表里的行 ⇄ 算例的 stages、给 AI 起草用的模型说明、算完后“在哪一步开始滑”的说法。

计算在 analysis/fea；这里不判断结果好坏。系数是每一步结束时的总量，不是增量。
"""

from __future__ import annotations

import math
import re

from assist.i18n import tr as T

LOADS = {"force": "力", "pressure": "压力", "torque": "扭矩", "moment": "力矩", "gravity": "重力", "centrifugal": "离心", "bearing_load": "轴承载荷"}
AXES = (("ux_mm", "x"), ("uy_mm", "y"), ("uz_mm", "z"))


class StageError(ValueError):
    pass


def factors_text(f: dict) -> str:
    return ", ".join(f"{k}={v:g}" for k, v in f.items())


def parse_factors(text: str) -> dict:
    out = {}
    for pair in [x.strip() for x in re.split(r"[,，;；]", text) if x.strip()]:
        try:
            k, v = pair.replace("＝", "=").split("=")
            v = float(v)
        except ValueError:
            raise StageError(f"这一步的系数“{pair}”要写成 工况=系数") from None
        if not math.isfinite(v):
            raise StageError(f"这一步的系数“{pair}”要写成 工况=系数")
        if k.strip() in out:
            raise StageError(f"工况 {k.strip()} 在同一步里写了两次")
        out[k.strip()] = v
    return out


def rows(steps: list[dict]) -> list[dict]:
    """算例里的 stages → 表里的行：{step, id, name, factors, move}"""
    return [{"step": s["id"], "id": x["id"], "name": x.get("name") or "", "factors": factors_text(x["factors"]),
             "move": f"{x['displacement_factor']:g}" if "displacement_factor" in x else ""} for s in steps for x in s.get("stages") or []]


def to_steps(steps: list[dict], table: list[dict], cases: list[str]) -> list[dict]:
    """表里的行写进各静力步；空行跳过。写错的报 StageError"""
    out = [{k: v for k, v in s.items() if k != "stages"} for s in steps]
    static = [s["id"] for s in out if s["type"] == "static"]
    for n, r in enumerate([r for r in table if any(str(r.get(k) or "").strip() for k in ("id", "name", "factors", "move"))], 1):
        sid = (r.get("step") or "").strip() or (static[0] if len(static) == 1 else "")
        if sid not in static:
            raise StageError(f"分步加载第 {n} 行的分析步“{sid}”不是已有的静力步")
        st = next(s for s in out if s["id"] == sid)
        if st.get("combination"):
            raise StageError(f"分析步 {sid} 同时写了组合和分步加载：只留一样（分步加载里直接写各工况的系数）")
        f = parse_factors(r.get("factors") or "")
        if bad := [k for k in f if k not in cases]:
            raise StageError(f"分步加载第 {n} 行用到了没有的工况：{'、'.join(bad)}")
        x = {"id": (r.get("id") or "").strip() or f"p{len(st.get('stages') or []) + 1}", "factors": f}
        if not re.fullmatch(r"[A-Za-z0-9_]+", x["id"]):
            raise StageError(f"分步加载第 {n} 行的编号“{x['id']}”只能用字母、数字和下划线")
        if (r.get("name") or "").strip():
            x["name"] = r["name"].strip()
        if (r.get("move") or "").strip():
            try:
                x["displacement_factor"] = float(r["move"])
            except ValueError:
                raise StageError(f"分步加载第 {n} 行的强制位移系数“{r['move']}”不是数") from None
        st.setdefault("stages", []).append(x)
    return out


# ---------------------------------------------------------------- 给 AI 起草用的说明

def _vector(it: dict, areas) -> list | None:
    """一个载荷的合力（N）；算不出来（重力、离心等）给 None。areas(载荷) → 各面的 [面积×外法向]"""
    for k in ("vector_n", "force_n"):
        if isinstance(it.get(k), list):
            return it[k]
    if it.get("type") == "pressure" and isinstance(it.get("value_mpa"), (int, float)):
        a = areas()
        return None if a is None else [-it["value_mpa"] * sum(v[k] for v in a) for k in range(3)]
    return None


def _face_vectors(o):
    """压力作用面的 面积 × 外法向（曲面按三角形加总）"""
    out = []
    for obj, subs in getattr(o, "References", None) or []:
        for sub in subs if isinstance(subs, (list, tuple)) else [subs]:
            f = obj.getSubObject(sub)
            if f is None or f.ShapeType != "Face":
                return None
            pts, tris = f.tessellate(0.1)
            tot = None
            for a, b, c in tris:
                n = (pts[b] - pts[a]).cross(pts[c] - pts[a]) * 0.5
                tot = n if tot is None else tot + n
            if tot is None:
                return None
            u0, u1, v0, v1 = f.ParameterRange                 # 三角形的绕向不保证朝外：用面中心的外法向定正负
            mid = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
            if tot.Length > 1e-9 * f.Area and tot.dot(mid) < 0:
                tot = tot * -1
            out.append([tot.x, tot.y, tot.z])
    return out or None


def describe(cases: list[dict], items: list[dict], supports: list[dict], bolts: bool) -> dict:
    """AI 看到的模型：每个工况有哪些载荷、合力多大。items = [{case, type, vector}]"""

    out = []
    for c in cases:
        mine = [x for x in items if x.get("case") == c["id"]]
        total = None
        if mine and all(x["vector"] is not None for x in mine):
            v = [sum(x["vector"][k] for x in mine) for k in range(3)]
            total = math.sqrt(sum(a * a for a in v))
            if total < 1e-6 * sum(math.sqrt(sum(a * a for a in x["vector"])) for x in mine):
                total = None                                  # 两头对着压，合力为零：不能拿力换系数
        what = "、".join(dict.fromkeys(LOADS.get(x["type"], x["type"]) for x in mine)) or "没有载荷"
        if total:
            what += f"，合力 {total:.5g} N，方向 ({', '.join(f'{round(a / total, 3) + 0.0:g}' for a in v)})"
        out.append({"id": c["id"], "name": c.get("name") or "", "what": what, "force_n": total})
    moves = ["、".join(f"沿 {a} {s[k]:g} mm" for k, a in AXES if s.get(k)) for s in supports if s.get("type") == "displacement"]
    return {"cases": out, "displacement": "；".join(m for m in moves if m) or None, "bolts": bolts}


def model_of(analysis, cfg: dict) -> dict:
    """面板里现在填的工况（还没点应用也算）+ 分析里的载荷对象"""
    from freecad_addon.fc import fem_bridge as B
    from freecad_addon.fc import fem_setup as S

    case = {x["name"]: x.get("case") for x in cfg["loads"]}
    items = []
    for o in S._load_objects(analysis):
        it, t = B._jget(o, "FapItem") or {}, B._fem_type(o)
        if t in ("force", "pressure"):                        # 人在属性里改过的以 FEM 对象为准
            it = {"type": t, **({"value_mpa": B._q(o.Pressure, "MPa") * (-1 if o.Reversed else 1)} if t == "pressure" else {})}
            if t == "force":
                d = o.DirectionVector
                k = B._q(o.Force, "N") / d.Length * (-1 if o.Reversed else 1) if d.Length else 0
                it["vector_n"] = [k * d.x, k * d.y, k * d.z]
        items.append({"case": case.get(o.Name), "type": it.get("type") or t or "force", "vector": _vector(it, lambda o=o: _face_vectors(o))})
    sup = []
    for o in analysis.Group:
        if B._fem_type(o) == "displacement":
            sup.append({"type": "displacement", **{k: B._q(getattr(o, f"{a}Displacement"), "mm") for k, a in AXES if not getattr(o, f"{a}Free")}})
    return describe(cfg["load_cases"], items, sup, any(lk["kind"] == "bolt" for lk in cfg.get("links") or []))


def draft(statement: str, model: dict, client) -> dict:
    from assist import fea_stage_draft as X

    return X.draft(statement, model, client, model=getattr(client, "model", None) or X.DEFAULT_MODEL)


def draft_lines(r: dict) -> list[str]:
    out = [T(f"追问：{T(q)}") for q in r["questions"]]
    out += [T(f"未采用：{T(x['what'])}——{T(x['reason'])}") for x in r["rejected"]]
    out += [T(n) for n in r["notes"]]
    return [*out, T("已填到分步加载表里，请核对，没问题再点“应用”") if r["stages"] else T("表没有改动：把话补全再起草一次，或直接在表里填")]


# ---------------------------------------------------------------- 算完后的说法

def slip_lines(data: dict) -> list[str]:
    """每个带摩擦的接触对：哪一步开始有地方滑、哪一步整面滑动"""
    out = []
    for r in data.get("stage_slip") or []:
        name = {x["stage"]: x["name"] for x in r["stages"]}
        who = T(f"接触 {r['pair']}")
        if r["first_full"]:
            say = T(f"到“{name[r['first_full']]}”这一步整面滑动")
            if r["first_partial"] and r["first_partial"] != r["first_full"]:
                say = T(f"“{name[r['first_partial']]}”这一步开始有地方滑") + T("，") + say
        elif r["first_partial"]:
            say = T(f"“{name[r['first_partial']]}”这一步开始有地方滑") + T("，") + T("没有整面滑动")
        else:
            say = T("每一步都没有滑")
        out.append(who + T("：") + say)
    return out


