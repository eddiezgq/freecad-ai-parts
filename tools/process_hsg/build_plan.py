"""B1c 第 1 步：机壳三份工艺规程（问渠 G5.2 + G8.0）转成本仓库的工序数据 `process-plan/1`（ADR-0191），并带模型核对。

    PYTHONPATH=$FC/usr/lib $FC/usr/bin/python tools/process_hsg/build_plan.py <STEP 目录> <问渠仓库目录>

输入：问渠 `factory/digital/std/HSG-LS-{U,L,P}_process.yaml`（工序、工步、检验、孔径表）、`tools/wqls/g5_precision.py`（夹具销位、
辅助支承位置、在机测量与找正的误差项）；B1a 的三份零件要求 `examples/partreq/wqls_hsg_{u,l,p}.json`；问渠 STEP（不进仓库）。
输出：`examples/process/wqls_hsg_plan.json` 与带模型核对的记录 `wqls_hsg_plan_check.json`。

转换规则（ADR-0164 第 13.2.2 节 B1c 实现记录）：
- 工序、工步内容照问渠原文；定位、夹紧照问渠 `locate`、`clamp`、`content` 写成定位方式和特征；问渠没写的不补，列待定项；
- 特征：零件要求里有的就引用（未到最终状态的孔引用最终特征，工序尺寸写这一道做到多大）；零件要求里没有的面写辅助特征，
  在模型上按几何找，找不到或不唯一就停；
- 工序尺寸：孔径照问渠孔径表与工步原文；“余量 a → b”的工步，公称按问渠自己的数推得（出处里写明怎么推），不写公差（= 不知道）；
- 特性号：问渠特性号经 B1a 零件要求出处里的“特性 X”映射到本仓库 id；移到工序数据的（上件 C4、C5、C6，下件 C9 粗镗部分）检验指到工序尺寸；
- 检验频次：每件 → 全检；首件；首件、每 N 件；每 N 件；每炉。读不懂就停，不猜。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.partreq.faces import ModelFace, selector_from_face
from engine.process.check import check, content_sha256
from tools.partreq_media.build_housing_f import _method, holes, one, planes

WQ = "?"
WQDIR: Path | None = None
PARTS = {"u": "U", "l": "L", "p": "P"}
REQ = {k: ROOT / "examples" / "partreq" / f"wqls_hsg_{k}.json" for k in PARTS}
_Y: dict = {}


def Y(k: str) -> dict:
    if k not in _Y:
        import yaml

        _Y[k] = yaml.safe_load((WQDIR / f"factory/digital/std/HSG-LS-{PARTS[k]}_process.yaml").read_text(encoding="utf-8"))
    return _Y[k]


def op_y(k: str, seq: int) -> dict:
    return next(o for o in Y(k)["operations"] if o["seq"] == seq)


def step_y(k: str, seq: int, n: int) -> dict:
    return next(s for s in op_y(k, seq).get("steps", []) if s["step"] == n)


def S(k: str, seq: int | None = None, step: int | None = None, what: str = "", note: str = "") -> dict:
    ref = f"问渠 {WQ} factory/digital/std/HSG-LS-{PARTS[k]}_process.yaml"
    if seq is not None:
        ref += f" 工序 {seq}"
    if step is not None:
        ref += f" 工步 {step}"
    if what:
        ref += f" {what}"
    s = {"kind": "design_doc", "ref": ref}
    if note:
        s["note"] = note
    return s


def SP(func: str, note: str = "") -> dict:
    s = {"kind": "design_doc", "ref": f"问渠 {WQ} tools/wqls/g5_precision.py {func}"}
    if note:
        s["note"] = note
    return s


def p70_pin(n: int) -> dict:
    """合件夹具 FX-HSG-P-70 的两个涨销（工序 2030、3070、3080 共用）：问渠 fixture_pair 写“间隙按 0.003–0.004 计”，X1 给圆柱涨销、X2 给削边涨销。"""
    x = (0.003, 0.004)[n - 1]
    return {"diametral_clearance_mm": {"min": 0.0, "max": x},
            "note": ("液压圆柱涨销" if n == 1 else "液压削边涨销") + f"；问渠按间隙算（X{n} = {x}），原注“产品样本量级”，没附样本",
            "source": SP("fixture_pair", f"locating.X{n}")}


# ---------------------------------------------------------------- 特性号映射（经 B1a 零件要求的出处）
_MAP: dict = {}


def chars(k: str, *wq: str, types: tuple | None = None) -> list[str]:
    """问渠特性号 → 本仓库零件要求里引用它的特性（u:C3 这样的引用）；types 给了只取这几类（fit、size、geometric、roughness、note）"""
    if k not in _MAP:
        m: dict[str, list[str]] = {}
        for c in json.loads(REQ[k].read_text(encoding="utf-8"))["characteristics"]:
            hit = re.search(r"特性 ([^：]+)", c["source"]["ref"])
            if hit and "问渠" in c["source"]["ref"]:
                for x in hit.group(1).split("、"):
                    m.setdefault(x.strip(), []).append(f"{k}:{c['id']}")
        _MAP[k] = m
    out = []
    for w in wq:
        if w not in _MAP[k]:
            raise SystemExit(f"{PARTS[k]} 特性 {w} 在零件要求里没有对应（移到工序数据的要指工序尺寸）")
        out += [r for r in _MAP[k][w] if r not in out and (types is None or _TYPE[k][r] in types)]
    return out


_TYPE = {k: {f"{k}:{c['id']}": c["type"] for c in json.loads(p.read_text(encoding="utf-8"))["characteristics"]} for k, p in REQ.items()}
_FEAT = {f"{k}:{c['id']}": c.get("features", []) for k, p in REQ.items() for c in json.loads(p.read_text(encoding="utf-8"))["characteristics"]}


def face_no(ref: str, axis: str, lo: float, hi: float) -> str:
    """多孔特征里形心坐标落在 [lo, hi] 的那个面，写成 “p:feed#n”（按工步原文的坐标区间选，不手写面号）"""
    k, fid = ref.split(":")
    feat = next(f for f in json.loads(REQ[k].read_text(encoding="utf-8"))["features"] if f["id"] == fid)
    hit = [n for n, f in enumerate(feat["faces"], 1) if lo <= f["center"]["xyz".index(axis)] <= hi]
    if len(hit) != 1:
        raise SystemExit(f"{ref} 在 {axis} {lo}…{hi} 里找到 {len(hit)} 个面")
    return f"{ref}#{hit[0]}"
NO_RA = ("fit", "size", "geometric", "note")     # 问渠检验项没单列粗糙度：塞规、千分尺、三坐标不算查了 Ra


# ---------------------------------------------------------------- 量具、检验频次
def gauge(k: str, gid: str | None) -> list[dict]:
    if not gid:
        return []
    g = next((x for x in Y(k)["gauges"] if x["id"] == gid), None)
    return [{"id": g["id"], "name": g["name"]}] if g else [{"name": gid}]


def sampling(freq: str) -> dict:
    if freq == "每件":
        return {"all": True}
    if freq == "首件":
        return {"first_article": True}
    if freq == "每炉":
        return {"n": 1, "per": 1, "unit": "furnace_load"}
    m = re.fullmatch(r"(首件、)?每 (\d+) 件", freq)
    if m:
        out = {"n": 1, "per": int(m.group(2)), "unit": "piece"}
        if m.group(1):
            out["first_article"] = True
        return out
    raise SystemExit(f"检验频次“{freq}”读不懂")


def inspections(k: str, seq: int, plan: list) -> list[dict]:
    """问渠这道工序的检验项逐条转换；plan 与问渠检验项一一对应：("chars", [问渠特性号]) / ("chars_t", ([问渠特性号], 类型))
    / ("dims", [工序尺寸号]) / ("item", [特征]) / 组合。"chars" 不带粗糙度（问渠没单列 Ra 的检验，零件要求里 Ra 由粗糙度仪首件检）"""
    items = op_y(k, seq).get("inspect") or []
    if len(items) != len(plan):
        raise SystemExit(f"{PARTS[k]} 工序 {seq} 有 {len(items)} 条检验，转换表写了 {len(plan)} 条")
    out = []
    for n, (it, how) in enumerate(zip(items, plan, strict=True), 1):
        g = gauge(k, it["gauge"])
        e: dict = {"method": _method(g[0]["name"]), "gauges": g, "sampling": sampling(it["freq"]),
                   "source": S(k, seq, what=f"检验第 {n} 条：{it['char']}（{it['gauge']}，{it['freq']}）")}
        for kind, val in how:
            if kind == "chars":
                e.setdefault("characteristics", []).extend(chars(k, *val, types=NO_RA))
            elif kind == "chars_t":
                e.setdefault("characteristics", []).extend(chars(k, *val[0], types=val[1]))
            elif kind == "dims":
                e.setdefault("dims", []).extend(val)
            elif kind == "item":
                it2 = {"text": it["char"]}
                if val:
                    it2["features"] = val
                e.setdefault("items", []).append(it2)
        out.append(e)
    return out


# ---------------------------------------------------------------- 工步、工序尺寸
def dim(i, feats, kind, state, nominal, tol=None, src=None, frm=None, axis=None, allow=None, note=None) -> dict:
    d = {"id": i, "features": feats, "kind": kind, "state": state, "nominal_mm": nominal}
    if frm:
        d["from"] = frm
    if axis:
        d["axis"] = axis
    if tol:
        d["upper_mm"], d["lower_mm"] = tol
    if allow:
        d["planned_allowance"] = allow
    if note:
        d["note"] = note
    d["source"] = src
    return d


def allow(v, per, src) -> dict:
    return {"value_mm": v, "per": per, "source": src}


def step(k, seq, n, datums, produces=(), realizes=(), dims=(), orient=None, optional=None, note=None) -> dict:
    y = step_y(k, seq, n)
    s: dict = {"id": f"W{n}", "content": y["content"], "datums": list(datums)}
    if orient is not None:
        s["orientation"] = orient
    if y.get("tool"):
        s["tool"] = y["tool"]
    if y.get("gauge"):
        s["gauges"] = gauge(k, y["gauge"])
    if produces:
        s["produces"] = [{"feature": f, "state": st} for f, st in produces]
    if realizes:
        s["realizes"] = list(realizes)
    if dims:
        s["process_dims"] = list(dims)
    if optional:
        s["optional"] = optional
    if note:
        s["note"] = note
    s["source"] = S(k, seq, n)
    return s


def B(angle, k, seq, n=None) -> dict:
    return {"kind": "rotary_axis", "axis": "B", "angle_deg": angle, "source": S(k, seq, n, "原文的转台角度")}


def loc(i, method, feats, dof, src, state=None, **kw) -> dict:
    d = {"id": i, "method": method, "features": feats, "dof": dof}
    if state:
        d["surface_state"] = state
    d.update(kw)
    d["source"] = src
    return d


def clamp(method, src, at=None, points=None, note=None, changes=None) -> dict:
    c: dict = {"method": method}
    if at:
        c["at"] = at
    if points:
        c["points_mm"] = points
    if changes:
        c["changes"] = changes
    if note:
        c["note"] = note
    c["source"] = src
    return c


def op(k, seq, kind, setups=None, insp=None, content=True, note=None, wp=None) -> dict:
    y = op_y(k, seq)
    o: dict = {"seq": int(f"{ {'u': 1, 'l': 2, 'p': 3}[k]}{seq:03d}"), "workpiece": wp or k, "name": y["operation"], "kind": kind,
               "workstation": y["workstation"]}
    if y.get("fixture"):
        o["fixture"] = y["fixture"]
    if content or kind in ("heat_treatment", "assembly"):
        o["content"] = y["content"]
    if setups:
        last: dict[str, str] = {}
        for su in setups:
            for st in su["steps"]:
                for r in st.get("realizes", []):
                    last[r] = st["id"]
        for su in setups:        # “做完即应满足”：一条特性只挂在最后一个做到它的工步上
            for st in su["steps"]:
                if "realizes" in st:
                    keep = list(dict.fromkeys(r for r in st["realizes"] if last[r] == st["id"]))
                    if keep:
                        st["realizes"] = keep
                    else:
                        del st["realizes"]
        o["setups"] = setups
    if insp:
        o["inspect"] = insp
    o["note"] = (f"问渠 HSG-LS-{PARTS[k]} 工序 {seq}" + (f"；{note}" if note else ""))
    o["source"] = S(k, seq)
    return o


# ---------------------------------------------------------------- 上件
def upper_ops() -> list[dict]:
    k = "u"
    bores = ["p:b40", "p:b32"]
    derive = "公称按问渠自己的数推得：最终 200（特性 C4，对上轴两孔中心）+ 这一步留的量"
    u10 = op(k, 10, "machining", [{
        "id": "S1",
        "locating": [loc("L1", "expanding_mandrel", bores, 4, S(k, 10, what="locate 第 1 条（mandrel，前后轴承孔铸孔）"), "as_cast",
                         note="两端锥面涨套涨在前、后轴承孔的铸孔里（引用最终特征，铸态）"),
                     loc("L2", "adjustable_support", ["u:arm_top"], 1, S(k, 10, what="locate 第 2 条（support，机臂顶面）"), "as_cast")],
        "clamping": [clamp("两端锥面涨套（液压）", S(k, 10, what="clamp、clamping"), at=bores)],
        "steps": [
            step(k, 10, 1, ["L1", "L2"], [("u:joint", "rough")], dims=[dim(
                "u10_1", ["u:joint"], "distance", "rough", 201.0, frm=bores, allow=allow(2.0, "side", S(k, 10, 1, "“余量 3 → 1.0”")),
                src=S(k, 10, 1, note=derive + " 1.0（工步 2 后 200.5 + 0.5）；from 是前后轴承孔的铸孔中心"))]),
            step(k, 10, 2, ["L1", "L2"], [("u:joint", "semi_finish")], dims=[dim(
                "u10_2", ["u:joint"], "distance", "semi_finish", 200.5, (0.5, -0.5), frm=bores,
                allow=allow(0.5, "side", S(k, 10, 2, "“留精铣余量 0.5”（从 1.0 到 0.5）")),
                note="from 是前后轴承孔的铸孔中心", src=S(k, 10, what="检验第 4 条“200.5 ± 0.5”"))]),
            step(k, 10, 3, ["L1", "L2"]),
            step(k, 10, 4, ["L1", "L2"], [("u:proc9", "rough")], dims=[
                dim("u10_3", ["u:proc9#1"], "diameter", "rough", 8.5, (0.1, 0.0), S(k, 10, what="孔径表“工艺孔”第 1 行")),
                dim("u10_4", ["u:proc9#2"], "diameter", "rough", 8.5, (0.1, 0.0), S(k, 10, what="孔径表“工艺孔”第 1 行")),
                dim("u10_5", ["u:proc9#1"], "depth", "rough", 12, frm=["u:joint"], src=S(k, 10, 4)),
                dim("u10_6", ["u:proc9#2"], "depth", "rough", 12, frm=["u:joint"], src=S(k, 10, 4)),
                dim("u10_7", ["u:proc9#1"], "position", "rough", 315.8, axis="x", src=S(k, 10, 4)),
                dim("u10_8", ["u:proc9#1"], "position", "rough", 7.0, axis="y", src=S(k, 10, 4)),
                dim("u10_9", ["u:proc9#2"], "position", "rough", 380.2, axis="x", src=S(k, 10, 4)),
                dim("u10_10", ["u:proc9#2"], "position", "rough", 66.0, axis="y", src=S(k, 10, 4))]),
            step(k, 10, 5, ["L1", "L2"], [("u:proc9", "finish")], dims=[
                dim("u10_11", ["u:proc9#1"], "diameter", "semi_finish", 8.85, (0.022, 0.0), S(k, 10, what="孔径表“工艺孔”第 2 行")),
                dim("u10_12", ["u:proc9#2"], "diameter", "semi_finish", 8.85, (0.022, 0.0), S(k, 10, what="孔径表“工艺孔”第 2 行")),
                dim("u10_13", ["u:proc9#1"], "diameter", "finish", 9.0, (0.015, 0.0), S(k, 10, what="孔径表“工艺孔”第 3 行；特性 C6")),
                dim("u10_14", ["u:proc9#2"], "diameter", "finish", 9.0, (0.015, 0.0), S(k, 10, what="孔径表“工艺孔”第 3 行；特性 C6"))]),
            step(k, 10, 6, ["L1", "L2"], [("u:m10", "rough")], dims=[
                dim(f"u10_{15 + i}", [f"u:m10#{i + 1}"], "depth", "rough", 22, frm=["u:joint"], src=S(k, 10, 6)) for i in range(4)]),
            step(k, 10, 7, ["L1", "L2"], [("u:m10", "finish")], realizes=chars(k, "C7")),
        ]}], inspections(k, 10, [[("item", ["u:joint"])], [("dims", ["u10_13", "u10_14"])], [("chars", ["C7"])], [("dims", ["u10_2"])]]))

    u20 = op(k, 20, "machining", [{
        "id": "S1",
        "locating": [loc("L1", "plane", ["u:joint"], 3, S(k, 20, what="locate 第 1 条（plane，接合面 C）"), "machined"),
                     loc("L2", "round_pin", ["u:proc9#1"], 2, S(k, 20, what="locate 第 2 条（pin，工艺孔 1）"),
                         note="哪个孔是“工艺孔 1”照问渠 g5_precision.py PINS[0] = (315.8, 7.0)"),
                     loc("L3", "diamond_pin", ["u:proc9#2"], 1, S(k, 20, what="locate 第 3 条（pin_diamond，工艺孔 2）"))],
        "clamping": [clamp("4 个液压拉缸，拉杆拧进立柱脚 4 个 M10 螺孔，拉紧在正下方的 4 个支承钉上", S(k, 20, what="clamp、clamping"), at=["u:m10"])],
        "aux_supports": [clamp("液压浮动辅助支承（拉紧后伸出、锁紧，只撑不定位；弹簧推力 ≤ 10 N）", SP("fixture_upper aux.supports"),
                               points=[[-25, 52, 46], [25, 52, 46], [-20, 70, 190], [-20, -28, 258]],
                               note="机头底面 2 点（往上撑）、后侧面 1 点（往前撑）、顶面 1 点（往下撑）")],
        "steps": [
            step(k, 20, 1, ["L1", "L2", "L3"], [("p:shaft20", "rough")], orient=B(180, k, 20, 1), dims=[
                dim("u20_1", ["p:shaft20"], "diameter", "rough", 18.0, (0.2, 0.0), S(k, 20, what="孔径表“轴过孔（粗）”"))],
                note="原文“深 40”没写从哪里量（这时电机座端面还没铣），不录成工序尺寸"),
            step(k, 20, 2, ["L1", "L2", "L3"], [("p:flange", "rough")], orient=B(180, k, 20, 2), note="原文“余量 3 → 0.5”（单边）"),
            step(k, 20, 3, ["L1", "L2", "L3"], [("p:spigot", "rough")], orient=B(180, k, 20, 3), dims=[
                dim("u20_3", ["p:spigot"], "diameter", "rough", 53.0, (0.0, -0.1), S(k, 20, 3))]),
            step(k, 20, 4, ["L1", "L2", "L3"], [("p:panel", "rough")], orient=B(0, k, 20, 4), note="原文“余量 3 → 0.5”（单边）"),
            step(k, 20, 5, ["L1", "L2", "L3"], [("p:b40", "rough"), ("p:b32", "rough"), ("p:b35", "rough")], orient=B(0, k, 20, 5), dims=[
                dim("u20_4", ["p:b40"], "diameter", "rough", 39.0, (0.1, 0.0), S(k, 20, 5)),
                dim("u20_5", ["p:b32"], "diameter", "rough", 31.0, (0.1, 0.0), S(k, 20, 5)),
                dim("u20_6", ["p:b35"], "diameter", "rough", 34.0, (0.1, 0.0), S(k, what="特性 C5“Ø39.0、Ø34.0、Ø31.0（+0.1/0）”"))]),
            step(k, 20, 6, ["L1", "L2", "L3"], [("u:needle_up", "rough"), ("u:needle_lo", "rough")], dims=[
                dim("u20_7", ["u:needle_up"], "diameter", "rough", 9.5, (0.1, 0.0), S(k, 20, what="孔径表“针杆上导套孔（G8.0）”第 1 行")),
                dim("u20_8", ["u:needle_lo"], "diameter", "rough", 11.5, (0.1, 0.0), S(k, 20, what="孔径表“针杆下导套孔”第 1 行"))]),
            step(k, 20, 7, ["L1", "L2", "L3"]),
            step(k, 20, 8, ["L1", "L2", "L3"], [("u:presser", "rough")], dims=[
                dim("u20_9", ["u:presser#1"], "diameter", "rough", 11.5, (0.1, 0.0), S(k, 20, what="孔径表“压脚杆孔”第 1 行")),
                dim("u20_10", ["u:presser#2"], "diameter", "rough", 11.5, (0.1, 0.0), S(k, 20, what="孔径表“压脚杆孔”第 1 行")),
                dim("u20_11", ["u:presser#1"], "position", "rough", -16, axis="x", src=S(k, 20, 8)),
                dim("u20_12", ["u:presser#1"], "position", "rough", 6, axis="y", src=S(k, 20, 8))]),
        ]}], inspections(k, 20, [[("dims", ["u20_4", "u20_5", "u20_6"])], [("dims", ["u20_3"])]]))

    u40 = op(k, 40, "heat_treatment", insp=inspections(k, 40, [[("item", [])]]))

    u50 = op(k, 50, "machining", [{
        "id": "S1",
        "locating": [loc("L1", "expanding_mandrel", bores, 4, S(k, 50, what="locate 第 1 条（mandrel，两轴承孔粗镗后）"), "machined"),
                     loc("L2", "adjustable_support", ["u:arm_top"], 1, S(k, 50, what="locate 第 2 条（support，机臂顶面）"), "as_cast")],
        "clamping": [clamp("两端液压涨芯轴", S(k, 50, what="clamping"), at=bores)],
        "steps": [
            step(k, 50, 1, ["L1", "L2"], [("u:joint", "finish")], chars(k, "C1"), dims=[
                dim("u50_1", ["u:joint"], "distance", "finish", 200, (0.1, -0.1), frm=bores, allow=allow(0.5, "side", S(k, 50, 1)),
                    note="from 是工序 20 粗镗后的孔中心；工序 20 定孔心高度靠接合面 C 和两销，原文没给那一道的孔心高度",
                    src=S(k, 50, what="检验第 4 条；特性 C4"))]),
            step(k, 50, 2, ["L1", "L2"], [("u:needle_up", "finish")], [r for r in chars(k, "C2", types=("fit",)) if _FEAT[r] == ["needle_up"]], dims=[
                dim("u50_2", ["u:needle_up"], "diameter", "semi_finish", 9.85, (0.022, 0.0), S(k, 50, what="孔径表“针杆上导套孔（G8.0）”第 2 行"))]),
            step(k, 50, 3, ["L1", "L2"], [("u:needle_lo", "finish")], [r for r in chars(k, "C2", "C3") if _FEAT[r] != ["needle_up"]], dims=[
                dim("u50_3", ["u:needle_lo"], "diameter", "semi_finish", 11.85, (0.027, 0.0), S(k, 50, what="孔径表“针杆下导套孔”第 2 行"))]),
            step(k, 50, 4, ["L1", "L2"], [("u:presser", "semi_finish")], dims=[
                dim(f"u50_{4 + i}", [f"u:presser#{i + 1}"], "diameter", "semi_finish", 11.85, (0.027, 0.0),
                    S(k, 50, what="孔径表“压脚杆孔”第 2 行")) for i in range(2)]),
            step(k, 50, 5, ["L1", "L2"], [("u:presser", "finish")], chars(k, "C9", "C10")),
        ]}], inspections(k, 50, [[("chars_t", (["C1"], ("geometric",)))], [("chars_t", (["C2"], ("fit",)))], [("chars", ["C3"])], [("dims", ["u50_1"])]]))

    u60 = op(k, 60, "inspection", insp=inspections(k, 60, [
        [("chars", ["C1"])], [("chars", ["C2"])], [("chars", ["C3"])], [("dims", ["u50_1"])], [("dims", ["u20_4", "u20_5", "u20_6"])],
        [("dims", ["u10_13", "u10_14"])], [("chars", ["C7"])], [("chars", ["C8"])], [("chars", ["C9"])], [("chars", ["C10"])]]),
        note="三坐标测量夹具（一面两销：接合面 C、两工艺孔）")
    return [u10, u20, u40, u50, u60]


# ---------------------------------------------------------------- 下件
def lower_ops() -> list[dict]:
    k = "l"
    pins_note = "问渠只写“两工艺孔”，没写哪种销；按一面两销的通常写法记圆柱销 + 削边销（待定项 Q4），没有元件参数，定位误差判不了"
    std = [loc("L1", "plane", ["l:bottom"], 3, S(k, 20, what="datum“底面 A、两工艺孔（精基准）”"), "machined"),
           loc("L2", "round_pin", ["l:proc#1"], 2, S(k, 20, what="datum"), note=pins_note),
           loc("L3", "diamond_pin", ["l:proc#2"], 1, S(k, 20, what="datum"), note=pins_note)]
    chain = "高度链公称按问渠自己的数推得：最终 62（特性 C3）+ 顶面还留的量 + 底面还留的量（顶面“4 → 0.5”、底面“3 → 0.8 → 0.3”）"
    l10 = op(k, 10, "machining", [{
        "id": "S1",
        "locating": [loc("L1", "point_supports", ["l:top"], 3, S(k, 10, what="locate 第 1 条（机座顶面铸面三点）"), "as_cast"),
                     loc("L2", "point_supports", ["l:front"], 2, S(k, 10, what="locate 第 2 条（前侧面两点）"), "as_cast"),
                     loc("L3", "point_supports", ["l:left"], 1, S(k, 10, what="locate 第 3 条（左端面一点）"), "as_cast")],
        "clamping": [clamp("手动压板 4 点压在底边法兰上", S(k, 10, what="clamping"), at=["l:flange"])],
        "steps": [
            step(k, 10, 1, ["L1", "L2", "L3"], [("l:bottom", "rough")], dims=[dim(
                "l10_1", ["l:bottom"], "distance", "rough", 66.8, frm=["l:top"], allow=allow(2.2, "side", S(k, 10, 1, "“3 → 0.8”")),
                src=S(k, 10, 1, note=chain + "：62 + 4 + 0.8"))]),
            step(k, 10, 2, ["L1", "L2", "L3"], [("l:bottom", "semi_finish")], dims=[dim(
                "l10_2", ["l:bottom"], "distance", "semi_finish", 66.3, frm=["l:top"], allow=allow(0.5, "side", S(k, 10, 2, "“留 0.3”（从 0.8 到 0.3）")),
                src=S(k, 10, 2, note=chain + "：62 + 4 + 0.3"))]),
            step(k, 10, 3, ["L1", "L2", "L3"], [("l:proc", "finish")], chars(k, "C6"), dims=[
                *[dim(f"l10_{3 + i}", [f"l:proc#{i + 1}"], "diameter", "rough", 9.5, (0.1, 0.0), S(k, 10, what="孔径表“工艺孔”第 1 行")) for i in range(2)],
                *[dim(f"l10_{5 + i}", [f"l:proc#{i + 1}"], "diameter", "semi_finish", 9.85, (0.022, 0.0), S(k, 10, what="孔径表“工艺孔”第 2 行"))
                  for i in range(2)],
                dim("l10_7", ["l:proc#2"], "distance", "finish", 507.9, (0.02, -0.02), frm=["l:proc#1"], src=S(k, 10, 3, note="与模型 507.856 对不上，见零件要求的待定项"))]),
        ]}], inspections(k, 10, [[("item", ["l:bottom"])], [("chars", ["C6"])]]))

    l20 = op(k, 20, "machining", [{
        "id": "S1", "locating": std,
        "clamping": [clamp("液压 4 点", S(k, 20, what="clamping"))],
        "steps": [
            step(k, 20, 1, ["L1", "L2", "L3"], [("l:top", "rough")], dims=[dim(
                "l20_1", ["l:top"], "distance", "rough", 62.5, (0.1, -0.1), frm=["l:bottom"], allow=allow(3.5, "side", S(k, 20, 1, "“4 → 0.5”")),
                src=S(k, 20, what="检验第 1 条“顶面到 A 62.5 ± 0.1”"))]),
            step(k, 20, 2, ["L1", "L2", "L3"], realizes=chars(k, "C7")),
        ]}], inspections(k, 20, [[("dims", ["l20_1"])]]))

    l30 = op(k, 30, "machining", [{
        "id": "S1",
        "locating": [loc("L1", "plane", ["l:bottom"], 3, S(k, 30, what="locate 第 1 条"), "machined"),
                     loc("L2", "expanding_pin", ["l:proc#1"], 2, S(k, 30, what="locate 第 2 条（圆柱涨销）"), element=p70_pin(1),
                         note="哪个孔装圆柱涨销照问渠 g5_precision.py LOWER_PINS[0] = (−94.4, −30)"),
                     loc("L3", "diamond_expanding_pin", ["l:proc#2"], 1, S(k, 30, what="locate 第 3 条（削边涨销）"), element=p70_pin(2))],
        "clamping": [clamp("4 个液压回转压板压在机座顶面四角（正对支承钉）", S(k, 30, what="clamping"), at=["l:top"])],
        "steps": [
            step(k, 30, 1, ["L1", "L2", "L3"], [("l:wall20", "finish")], chars(k, "C9"), orient=B(0, k, 30, 1)),
            step(k, 30, 2, ["L1", "L2", "L3"], [("p:hook", "rough")], orient=B(0, k, 30, 2), dims=[
                dim("l30_1", ["p:hook"], "diameter", "rough", 13.0, (0.1, 0.0), S(k, 30, 2))]),
            step(k, 30, 3, ["L1", "L2", "L3"], [("p:low", "rough")], orient=B(180, k, 30, 3), dims=[
                dim(f"l30_{2 + i}", [f"p:low#{i + 1}"], "diameter", "rough", 31.0, (0.1, 0.0), S(k, 30, 3)) for i in range(2)]),
        ]}], inspections(k, 30, [[("dims", ["l30_1", "l30_2", "l30_3"])]]))

    l40 = op(k, 40, "heat_treatment", insp=inspections(k, 40, [[("item", [])]]))

    l50 = op(k, 50, "machining", [
        {"id": "S1", "note": "先翻面：以顶面粗铣面定位（原文“翻面，顶面粗铣面定位”；面内怎么定没写，待定项 Q6）",
         "locating": [loc("L1", "plane", ["l:top"], 3, S(k, 50, 1), "machined")],
         "clamping": [clamp("液压 4 点", S(k, 50, what="clamping"))],
         "steps": [step(k, 50, 1, ["L1"], [("l:bottom", "finish")], chars(k, "C1"), dims=[dim(
             "l50_1", ["l:bottom"], "distance", "finish", 62.2, frm=["l:top"], allow=allow(0.3, "side", S(k, 50, 1)),
             src=S(k, 50, 1, note="公称按问渠的数推得：工序 20 后 62.5 − 底面切掉 0.3"))])]},
        {"id": "S2", "note": "回到一面两销",
         "locating": [dict(x, source=S(k, 50, what="datum“底面 A、两工艺孔”")) for x in std],
         "clamping": [clamp("液压 4 点", S(k, 50, what="clamping"))],
         "steps": [
             step(k, 50, 2, ["L1", "L2", "L3"], [("l:top", "finish")], chars(k, "C2", "C3"), dims=[dim(
                 "l50_2", ["l:top"], "distance", "finish", 62, (0.05, -0.05), frm=["l:bottom"], allow=allow(0.5, "side", S(k, 50, 2)),
                 src=S(k, 50, 2, "特性 C3"))]),
             step(k, 50, 3, ["L1", "L2", "L3"], [("l:nps", "finish"), ("l:slide", "finish")], chars(k, "C4", "C5")),
             step(k, 50, 4, ["L1", "L2", "L3"], realizes=chars(k, "C8", types=("note",))),
             step(k, 50, 5, ["L1", "L2", "L3"], [("l:hinge", "finish")], chars(k, "C8", types=("fit",)),
                  orient={"kind": "fixture_plate", "angle_deg": 90, "note": "附加角度板", "source": S(k, 50, what="content“夹具侧转 90°（附加角度板）”")}),
         ]}], inspections(k, 50, [[("chars_t", (["C3"], ("size",)))], [("chars_t", (["C2"], ("geometric",)))], [("chars_t", (["C4"], ("size",)))],
                             [("chars_t", (["C8"], ("note",)))]]))

    l60 = op(k, 60, "inspection", insp=inspections(k, 60, [
        [("chars", [f"C{i}"])] for i in range(1, 9)] + [[("dims", ["l30_1", "l30_2", "l30_3"]), ("chars", ["C9"])], [("chars", ["C10"])]]),
        note="三坐标测量夹具；A–工艺孔坐标系")
    return [l10, l20, l30, l40, l50, l60]


# ---------------------------------------------------------------- 合件
G51 = "方案 III 是 G5.1 的记录（g5_precision.py 开头写方案 I、III 留作 G5.1 记录），是否仍是现行数据见待定项 Q9"


def pair_ops() -> list[dict]:
    k = "p"
    pins_note = "问渠只写“两工艺孔”，没写哪种销；按一面两销的通常写法记圆柱销 + 削边销（待定项 Q4），没有元件参数，定位误差判不了"
    p60 = op(k, 60, "assembly", [{
        "id": "S1",
        "locating": [
            loc("L1", "plane", ["l:bottom"], 3, S(k, 60, what="datum“下件底面 A、两工艺孔”"), "machined"),
            loc("L2", "round_pin", ["l:proc#1"], 2, S(k, 60, what="datum"), note=pins_note),
            loc("L3", "diamond_pin", ["l:proc#2"], 1, S(k, 60, what="datum"), note=pins_note),
            loc("L4", "aligned", ["p:needle_lo", "p:needle_up"], 2, S(k, 60, what="datum“上件针杆孔（找正）”；content"),
                establishes="axis", directions=["x", "y"],
                element={"nominal_diameter_mm": 12, "fit": "h5", "note": "找正检棒 Ø12 h5 × 260 插进针杆孔，下端插进针板孔基准检具的 Ø12 H6 衬套"
                         "（G8.0 后上针杆孔是 Ø10 H7，检棒与之怎么配见待定项 Q9）", "source": S(k, 60, what="content；量具 G14")},
                error_sources=[
                    {"name": "找正检棒在针杆孔里的间隙（单边）", "half_width_mm": 0.013, "kind": "random", "source": SP("scheme_III", G51 + "；(0.018 + 0.008) / 2，按 Ø12 h5 检棒在 Ø12 H7 孔里算")},
                    {"name": "下件上检具的基准（针板孔定位面）制造误差", "half_width_mm": 0.010, "kind": "random", "source": SP("scheme_III", G51)},
                    {"name": "调整分辨率（顶丝微调）", "half_width_mm": 0.005, "kind": "random", "source": SP("scheme_III", G51)},
                    {"name": "配铰、打锥销的拉动", "half_width_mm": 0.005, "kind": "random", "source": SP("scheme_III", G51)}],
                note="上件相对下件的位置由找正决定；问渠 g5_precision.py scheme_III 的四项")],
        "clamping": [clamp("合箱台 3 点压板压下件底边法兰", S(k, 60, what="clamping"), at=["l:flange"])],
        "steps": [step(k, 60, 1, ["L1", "L2", "L3"]), step(k, 60, 2, ["L1", "L2", "L3", "L4"], realizes=chars(k, "P17")),
                  step(k, 60, 3, ["L1", "L2", "L3", "L4"])]}],
        inspections(k, 60, [[("chars", ["P17"])], [("chars", ["P18"])]]))

    seven = ["L1", "L2", "L3"]
    probed = ["L1", "L2", "L3", "L4"]
    inf = "按 content ②“旋梭轴孔、上轴两孔的 y 坐标取这条轴线外推”：只有这几孔（和由旋梭轴孔定位置的下轴孔）用测出的轴线，别的孔是否也用原文没写（待定项 Q10）"
    rear, front = face_no("p:feed", "x", 296, 311), face_no("p:feed", "x", 33, 47)     # 工步 15“后孔（x 296…311）”、17“前孔（x 33…47）”
    p70 = op(k, 70, "machining", [{
        "id": "S1", "orientation": B(0, k, 70),
        "locating": [
            loc("L1", "plane", ["l:bottom"], 3, S(k, 70, what="locate 第 1 条"), "machined",
                note="底面 A 放在 4 个支承钉上（问渠 g5_precision.py fixture_pair）"),
            loc("L2", "expanding_pin", ["l:proc#1"], 2, S(k, 70, what="locate 第 2 条（圆柱涨销）"), element=p70_pin(1),
                note="哪个孔装圆柱涨销照问渠 g5_precision.py LOWER_PINS[0] = (−94.4, −30)"),
            loc("L3", "diamond_expanding_pin", ["l:proc#2"], 1, S(k, 70, what="locate 第 3 条（削边涨销）"), element=p70_pin(2)),
            loc("L4", "probed", ["p:needle_lo", "p:needle_up"], 1, S(k, 70, 4), establishes="axis", directions=["y"],
                measurements=[{"feature": "p:needle_lo", "points_mm": [[0, 0, 30]], "note": "下塞规，测 3 点定圆心；写的是圆心名义位置"},
                              {"feature": "p:needle_up", "points_mm": [[0, 0, 190]], "note": "上塞规，测 3 点定圆心；写的是圆心名义位置"}],
                error_sources=[
                    {"name": "下塞规在针杆孔里的定心（液压涨紧，零间隙）", "half_width_mm": 0.002, "kind": "random", "applies_to": "p:needle_lo",
                     "source": S(k, 70, what="accuracy P1 第 1 项“各 ±0.002”")},
                    {"name": "上塞规在针杆孔里的定心（液压涨紧，零间隙）", "half_width_mm": 0.002, "kind": "random", "applies_to": "p:needle_up",
                     "source": S(k, 70, what="accuracy P1 第 1 项“各 ±0.002”")},
                    {"name": "测头定下塞规圆心（3 点，单点重复性 1 μm，含测针偏置标定）", "half_width_mm": 0.0015, "kind": "random", "applies_to": "p:needle_lo",
                     "source": S(k, 70, what="accuracy P1 第 2 项“每个塞规 3 点定圆心 ±0.0015”")},
                    {"name": "测头定上塞规圆心", "half_width_mm": 0.0015, "kind": "random", "applies_to": "p:needle_up",
                     "source": S(k, 70, what="accuracy P1 第 2 项")}],
                note="测出针杆轴线写进工件坐标系；旋梭轴孔、上轴两孔的 y 取这条轴线外推到 z −21.5、z 200 处的值（工序 content ②），所以只作用在 y")],
        "clamping": [clamp("4 个液压回转压板压在机座顶面四角，正对 4 个支承钉", S(k, 70, what="clamping"), at=["l:top"],
                           changes=[{"steps": ["W8", "W9", "W13", "W14"], "ratio": 0.4, "source": S(k, 70, what="clamping“精镗时油压降到 40%”；工步 8、13")}])],
        "steps": [
            step(k, 70, 1, seven, [("l:pin9", "rough")]),
            step(k, 70, 2, seven, [("u:proc9", "finish"), ("l:pin9", "finish")]),
            step(k, 70, 3, seven, realizes=chars(k, "P18", "P19")),
            step(k, 70, 4, seven),
            step(k, 70, 5, seven, [("p:panel", "finish")], [r for r in chars(k, "P21") if r in ("p:C29", "p:C30")]),
            step(k, 70, 6, probed, [("p:hook", "semi_finish")], note=inf, dims=[dim("p70_1", ["p:hook"], "diameter", "semi_finish", 13.7, (0.027, 0.0), S(k, 70, 6))]),
            step(k, 70, 7, probed, [("p:hook", "finish")], chars(k, "P9", "P10", "P1")),
            step(k, 70, 8, probed, [("p:b40", "semi_finish"), ("p:b32", "semi_finish"), ("p:b35", "semi_finish")], dims=[
                dim("p70_2", ["p:b40"], "diameter", "semi_finish", 39.7, (0.039, 0.0), S(k, 70, 8, note="公差原文写在 Ø34.7 后面，三孔共用（见待定项 Q2）")),
                dim("p70_3", ["p:b32"], "diameter", "semi_finish", 31.7, (0.039, 0.0), S(k, 70, 8)),
                dim("p70_4", ["p:b35"], "diameter", "semi_finish", 34.7, (0.039, 0.0), S(k, 70, 8))]),
            step(k, 70, 9, probed, [("p:b40", "finish"), ("p:b32", "finish"), ("p:b35", "finish")], chars(k, "P3", "P3m", "P4", "P5", "P5m", "P6", "P2")),
            step(k, 70, 10, seven, [("p:shaft20", "finish")], [r for r in chars(k, "P21") if r == "p:C28"], orient=B(180, k, 70, 10)),
            step(k, 70, 11, seven, [("p:flange", "finish")], chars(k, "P16") + ["p:C23"], orient=B(180, k, 70, 11)),
            step(k, 70, 12, seven, [("p:spigot", "finish")], chars(k, "P14", "P15"), orient=B(180, k, 70, 12)),
            step(k, 70, 13, probed, [("p:low", "semi_finish")], orient=B(180, k, 70, 13), dims=[
                dim(f"p70_{5 + i}", [f"p:low#{i + 1}"], "diameter", "semi_finish", 31.7, (0.039, 0.0), S(k, 70, 13)) for i in range(2)]),
            step(k, 70, 14, probed, [("p:low", "finish")], chars(k, "P7", "P8", "P11", "P12", "P13"), orient=B(180, k, 70, 14)),
            step(k, 70, 15, seven, [(rear, "finish")], orient=B(180, k, 70, 15), dims=[
                dim("p70_7", [rear], "diameter", "semi_finish", 13.7, (0.027, 0.0), S(k, what="孔径表“送布摆轴孔”第 1 行"))]),
            step(k, 70, 16, seven, [("p:reg", "finish")], chars(k, "P26"), orient=B(180, k, 70, 16), dims=[
                dim("p70_8", ["p:reg"], "diameter", "semi_finish", 9.7, (0.036, 0.0), S(k, what="孔径表“调节器轴孔”第 1 行"))]),
            step(k, 70, 17, seven, [(front, "finish")], chars(k, "P22", "P23"), orient=B(0, k, 70, 17), dims=[
                dim("p70_9", [front], "diameter", "semi_finish", 13.7, (0.027, 0.0), S(k, what="孔径表“送布摆轴孔”第 1 行"))]),
            step(k, 70, 18, seven, [("p:lift_r", "finish")], orient=B(0, k, 70, 18)),
            step(k, 70, 19, seven, [("p:lift_f", "finish")], chars(k, "P24", "P25", "P27"), orient=B(0, k, 70, 19), dims=[
                dim("p70_10", ["p:lift_f"], "diameter", "semi_finish", 15.7, (0.027, 0.0), S(k, what="孔径表“抬牙摆轴前孔”第 1 行"))]),
        ]}], inspections(k, 70, [
            [("chars", ["P3", "P3m", "P4"])], [("chars", ["P7"])], [("chars", ["P9"])], [("chars", ["P14"])], [("chars", ["P22", "P24"])],
            [("chars", ["P26"])], [("chars", ["P18"])], [("item", ["p:needle_lo", "p:needle_up"]), ("chars", ["P5", "P8", "P11"])]]))

    p80 = op(k, 80, "machining", [{
        "id": "S1",
        "note": "原文“同工序 70 的夹具”：没写是不是不卸件接着工序 70（待定项 Q5）；这里按重新装夹写。原文工步 12“卸下后清洗，压 4 个碗形堵盖”不在装夹上，见工序说明",
        "locating": [
            loc("L1", "plane", ["l:bottom"], 3, S(k, 80, what="datum“下件底面 A、两工艺孔（一面两销）”"), "machined"),
            loc("L2", "expanding_pin", ["l:proc#1"], 2, S(k, 80, what="clamping“同工序 70”"), element=p70_pin(1),
                note="同工序 70 的夹具（圆柱涨销）"),
            loc("L3", "diamond_expanding_pin", ["l:proc#2"], 1, S(k, 80, what="clamping“同工序 70”"), element=p70_pin(2))],
        "clamping": [clamp("同工序 70：4 个液压回转压板压在机座顶面四角", S(k, 80, what="clamping"), at=["l:top"])],
        "steps": [
            step(k, 80, 1, seven), step(k, 80, 2, seven, realizes=chars(k, "P20")), step(k, 80, 3, seven, realizes=chars(k, "P20")),
            step(k, 80, 4, seven, realizes=chars(k, "P28"), orient=B(270, k, 80, 4)),
            step(k, 80, 5, seven, realizes=chars(k, "P28"), orient=B(90, k, 80, 5)),
            step(k, 80, 6, seven, realizes=chars(k, "P29")),
            step(k, 80, 7, seven), step(k, 80, 8, seven, realizes=chars(k, "P28")),
            step(k, 80, 9, seven, optional={"condition": "只给带 T 或 E 的机器做（程序里按选项跳段）", "source": S(k, 80, 9)}),
            step(k, 80, 10, seven, orient=B(0, k, 80, 10)), step(k, 80, 11, seven),
        ]}], inspections(k, 80, [[("chars", ["P20", "P29"])], [("chars", ["P28"])]]),
        note="工步 12（卸下后）：" + step_y(k, 80, 12)["content"])

    finals = [c["char"] for c in op_y(k, 90)["inspect"]]
    p90 = op(k, 90, "inspection", insp=inspections(k, 90, [[("chars", [c])] for c in finals]), note="三坐标测量夹具（一面两销，与精加工同一基准）")
    return [p60, p70, p80, p90]


# ---------------------------------------------------------------- 辅助特征（在模型上按几何找）
def aux_features(fu: list[dict], fl: list[dict]) -> list[dict]:
    def mk(wp, i, name, kind, idx, faces, src):
        by = {f["index"]: f for f in faces}
        return {"id": i, "workpiece": wp, "name": name, "kind": kind,
                "faces": [selector_from_face(ModelFace.from_dict(by[j])) for j in idx], "source": src}

    pins = sorted(holes(fu, 9.0, "z", {}), key=lambda j: next(f["center"][0] for f in fu if f["index"] == j))
    m10 = sorted(holes(fu, 8.5, "z", {}), key=lambda j: tuple(round(c, 1) for c in next(f["center"] for f in fu if f["index"] == j)))
    arm = [f["index"] for f in fu if f["surface"] == "plane" and f["normal"][2] > 0.99 and abs(f["center"][2] - 253.0) < 0.5
           and f["area_mm2"] > 30000]
    lpins = sorted(holes(fl, 9.0, "z", {}), key=lambda j: next(f["center"][0] for f in fl if f["index"] == j))
    return [
        mk("u", "proc9", "工艺孔 2 × Ø9 H7（立柱脚；合箱后配铰成 1:50 锥销孔）", "pattern", one(pins, "上件 Ø9 工艺孔", 2), fu,
           S("u", 10, 4, "（x 315.8 / y 7.0 与 x 380.2 / y 66.0）；特性 C6")),
        mk("u", "m10", "立柱脚 4 × M10 螺孔（底孔 Ø8.5；工序 20 液压拉杆拉紧用、合箱用）", "pattern", one(m10, "上件 M10 底孔", 4), fu,
           S("u", 10, 7)),
        mk("u", "arm_top", "机臂顶面（铸面）", "plane", one(arm, "机臂顶面", 1), fu, S("u", 10, what="locate 第 2 条")),
        mk("l", "pin9", "立柱脚凸台的锥销孔 2 ×（合件工序 70 钻 Ø8.5 与上件工艺孔对通、配铰 1:50；模型上画的是 Ø9）", "pattern", one(lpins, "下件 Ø9 孔", 2), fl,
           S("p", 70, 1)),
        mk("l", "front", "前侧面（铸面）", "plane", one(planes(fl, "y", -62.0, -1, min_area=20000), "下件前侧面", 1), fl,
           S("l", 10, what="locate 第 2 条")),
        mk("l", "left", "左端面（铸面）", "plane", one(planes(fl, "x", -105.0, -1, min_area=5000), "下件左端面", 1), fl,
           S("l", 10, what="locate 第 3 条")),
        mk("l", "flange", "底边法兰上面（压紧面）", "plane", one(planes(fl, "z", -56.0, 1, min_area=4000), "下件底边法兰上面", 2), fl,
           S("l", 10, what="clamping“压在底边法兰上”")),
    ]


OPEN = [   # (号, 说明, 指到的特征 / 特性 / 工序尺寸, 涉及的工序, 由谁定, 出处)
    ("Q1", ("上件工序 20 的检验写“两轴承孔 Ø34.0、Ø31.0（+0.1/0）”，孔径表写“前轴承孔（粗）铸出 Ø30 → Ø34.0”“后轴承孔（粗）铸出 Ø27 → Ø31.0”，"
            "与同一工序工步 5（F 版：前 Ø39.0、中 Ø34.0、后 Ø31.0）和特性 C5 对不上：检验项是 F 版以前的旧数，孔径表“前轴承孔（粗）”那行"
            "其实是中间轴套孔（与 Q2 同类）；工序数据按工步 5 录"),
     ["u:u20_4", "u:u20_6"], [], "问渠", ["HSG-LS-U 工序 20 工步 5", "HSG-LS-U 工序 20 检验第 1 条", "HSG-LS-U hole_sizes"]),
    ("Q2", "合件孔径表“前轴承孔”写 34.0 → 34.7 → 35.0，那是中间轴套孔的尺寸；前轴承孔按工步 8、9 是 Ø39.7 → Ø40 H7（半精镗公差 +0.039/0 原文写在 Ø34.7 后面）。工序数据按工步录",
     ["p:p70_2", "p:p70_4"], [], "问渠", ["HSG-LS-P hole_sizes“前轴承孔”", "HSG-LS-P 工序 70 工步 8、9"]),
    ("Q3", ("上件工序 20 的定位：规程写“工艺孔 1（圆柱销）、工艺孔 2（削边销）”，精度分析 fixture_upper 写“液压涨销（圆柱涨销＋削边涨销，零间隙）”。"
            "工序数据按规程录；销有间隙、涨销没有，定位误差差别很大，请定一个"), [], [1020], "问渠",
     ["HSG-LS-U 工序 20 locate", "tools/wqls/g5_precision.py fixture_upper"]),
    ("Q4", "下件工序 20、50 与合件工序 60 只写“两工艺孔”，没写用哪种销、什么配合；工序数据记圆柱销 + 削边销，没有元件参数", [], [2020, 2050, 3060], "问渠",
     ["HSG-LS-L 工序 20、50 datum", "HSG-LS-P 工序 60 datum"]),
    ("Q5", ("合件工序 80 写“同工序 70 的夹具”：是不是不卸件、接着工序 70 加工？（工序 80 的装夹时间写 10 min，工序 70 写 50 min，像是不卸件）"
            "不卸件时工序 80 的孔对工序 70 的孔定位误差为 0；工序数据先按重新装夹写"), [], [3080], "问渠", ["HSG-LS-P 工序 80 clamping、setup_min"]),
    ("Q6", "下件工序 50 先“翻面，顶面粗铣面定位”精铣底面 A：面内（x、y、转角）靠什么定没写", [], [2050], "问渠", ["HSG-LS-L 工序 50 工步 1"]),
    ("Q7", ("上件铸出孔径：后轴承孔（铸出 Ø27 ± 0.6）规程孔径表与毛坯文件一致，已录；前轴承孔 Ø40 按毛坯文件单边余量 2.5 应铸出 Ø35，"
            "规程孔径表里没有这一行（“前轴承孔（粗）铸出 Ø30”是中间轴套孔，见 Q1）；前孔、中孔毛坯尺寸先不录，余量判不了"),
     ["p:b40", "p:b35"], [], "问渠", ["HSG-LS-U hole_sizes", "docs/设计/WQ-LS/G5/毛坯_上件.json"]),
    ("Q8", ("下件高度链算不平：底面余量 3 → 0.8 → 0.3、顶面 4 → 0.5，工序 50 再精铣底面 0.3、顶面 0.5 到 62 ± 0.05，那么工序 20 后顶面到 A 应是 "
            "62 + 0.3 + 0.5 = 62.8，规程检验写 62.5 ± 0.1；按 62.5 往下做只能到 61.7。是 62.8，还是顶面只留 0.2？"),
     ["l:l20_1", "l:l50_1", "l:l50_2"], [], "问渠", ["HSG-LS-L 工序 10 工步 1、2", "HSG-LS-L 工序 20 工步 1 与检验", "HSG-LS-L 工序 50 工步 1、2"]),
    ("Q9", ("合件工序 60 找正：误差项照 g5_precision.py scheme_III，那是 G5.1 的记录；找正检棒 G14 写“Ø12 h5 × 260 插进针杆两孔”，"
            "而 G8.0 后上针杆孔是 Ø10 H7（上件规程的检具 G13 已改成 Ø12 / Ø10 阶梯检棒）。G14 怎么改、找正误差按什么算？"),
     [], [3060], "问渠", ["HSG-LS-P gauges G14", "HSG-LS-U gauges G13", "tools/wqls/g5_precision.py scheme_III"]),
    ("Q10", ("合件工序 70 测出的针杆轴线用在哪些工步：原文只说旋梭轴孔、上轴两孔的 y 取这条轴线外推（下轴孔位置由旋梭轴孔定）；"
             "面板口端面、轴过孔、电机法兰端面、止口、送布摆轴孔、调节器孔、抬牙摆轴孔用不用它没写（P27 要求摆轴孔对旋梭轴孔 ± 0.1）。工序数据只给前一组写"),
     [], [3070], "问渠", ["HSG-LS-P 工序 70 content ②", "HSG-LS-P 特性 P27"]),
]


def blanks() -> list[dict]:
    """毛坯：只录规程孔径表“铸出”一栏与问渠毛坯文件一致的（下件旋梭轴孔、下轴孔，上件电机止口外圆、轴过孔、后轴承孔）"""
    def cast(i, f, d, tol, k, label):
        return dim(i, [f], "diameter", "as_cast", d, tol, S(k, what=f"孔径表“{label}”铸出一栏"))

    return [
        {"workpiece": "l", "process": "casting", "source": S("l", what="blank；孔径表"),
         "dims": [cast("lb_1", "p:hook", 9.0, (0.6, -0.6), "l", "旋梭轴孔（粗）"),
                  cast("lb_2", "p:low#1", 27.0, (0.6, -0.6), "l", "下轴孔（粗）"), cast("lb_3", "p:low#2", 27.0, (0.6, -0.6), "l", "下轴孔（粗）")]},
        {"workpiece": "u", "process": "casting", "source": S("u", what="blank；孔径表"),
         "dims": [cast("ub_1", "p:spigot", 57.0, (0.6, -0.6), "u", "电机止口（外圆，粗）"), cast("ub_2", "p:shaft20", 16.0, (0.5, -0.5), "u", "轴过孔（粗）"),
                  cast("ub_3", "p:b32", 27.0, (0.6, -0.6), "u", "后轴承孔（粗）")]},
    ]


def build(fu: list[dict], fl: list[dict]) -> dict:
    reqs = {k: json.loads(p.read_text(encoding="utf-8")) for k, p in REQ.items()}
    names = {"u": "机壳上件 HSG-LS-U", "l": "机壳下件 HSG-LS-L", "p": "机壳合件 HSG-LS-P（上件 + 下件，配对）"}
    wps = [{"id": k, "name": names[k], "kind": "assembly" if k == "p" else "part",
            "requirements": {"path": str(REQ[k].relative_to(ROOT)), "content_sha256": content_sha256(reqs[k])}} for k in PARTS]
    wps[2]["parts"] = ["u", "l"]
    plan = {
        "format": "process-plan/1",
        "product": {"name": "WQ-LS 工业平缝机 机壳（上件、下件、合件）", "item": "HSG-LS"},
        "units": "mm",
        "source": {"kind": "design_doc", "ref": f"问渠 {WQ} factory/digital/std/HSG-LS-{{U,L,P}}_process.yaml（GY-HSG-LS-U / L / P 版 A）",
                   "note": "工序号 = 件号（上 1、下 2、合 3）× 1000 + 问渠工序号，例如合件工序 70 写 3070"},
        "workpieces": wps,
        "aux_features": aux_features(fu, fl),
        "blanks": blanks(),
        "operations": upper_ops() + lower_ops() + pair_ops(),
        "open_questions": [{"id": i, "text": t, **({"refs": r} if r else {}), **({"operations": o} if o else {}), "ask": a, "sources": src}
                           for i, t, r, o, a, src in OPEN],
    }
    return plan


if __name__ == "__main__":
    import FreeCAD  # noqa: F401

    from freecad_addon.fc import partreq_model as M

    stepdir, WQDIR = Path(sys.argv[1]), Path(sys.argv[2])
    WQ = subprocess.run(["git", "-C", str(WQDIR), "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    up, lo = str(stepdir / "housing_upper.step"), str(stepdir / "housing_lower.step")
    fu, fl = M.read_faces(M.load_step(up)), M.read_faces(M.load_step(lo))
    pair, _ = M.load_assembly([up, lo])
    fp = M.read_faces(pair)
    plan = build(fu, fl)
    out = ROOT / "examples" / "process"
    out.mkdir(exist_ok=True)
    (out / "wqls_hsg_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    reqs = {k: json.loads(p.read_text(encoding="utf-8")) for k, p in REQ.items()}
    faces = {"u": [ModelFace.from_dict(f) for f in fu], "l": [ModelFace.from_dict(f) for f in fl], "p": [ModelFace.from_dict(f) for f in fp]}
    rep = check(plan, reqs, faces)
    rec = {"note": "带模型（问渠 STEP，不进仓库）核对的结果；测试拿这份对照", "wenquest": WQ,
           "plan_content_sha256": content_sha256(json.loads((out / "wqls_hsg_plan.json").read_text(encoding="utf-8"))),
           "model_sha256": {"u": M.sha256_file(up), "l": M.sha256_file(lo)}, **rep.to_dict()}
    (out / "wqls_hsg_plan_check.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(rep.status, rep.by_operation)
    for r in rep.results:
        print(r.check, r.status, [f.message for f in r.findings if f.status != "pass"][:12])
