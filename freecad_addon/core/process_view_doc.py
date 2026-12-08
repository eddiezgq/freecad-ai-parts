"""按工序显示的数据（ADR-0164 第 13.2.2 节 B1c-4b）：选一道工序、一次装夹，算出要显示什么，不用 FreeCAD。

只读工序数据（process-plan/1）、零件要求（part-requirements/1）和 B1c-4a 的工序表行，不重算、不改模型。
三维显示在 `fc/process_view.py`，面板在 `gui/process_panel.py`。

显示的东西（`display` 的返回）：
- `marks`：要上色的特征，每条一个角色——定位面（按定位方式分 plane / pin / support / mandrel）、粗基准（毛坯面定位）、
  在机测量或找正用的要素、夹紧部位、这一步做出的面；同一个面有几个角色时按 `ROLE_ORDER` 取前面的，并记进 `overlaps`；
- `points`：辅助支承点、在机测量测点（数据里的坐标，原样）；
- `axes`：在机测量测出的轴线（过两测点的直线，画到零件包围盒为止，即“外推轴线”）；
- `header`：这一装夹在工序表里那一行，写成几行中文；
- `gaps`：数据没写、所以没法显示的（夹紧没写部位、夹紧方向数据里都没有、特征没有几何条件）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

# 角色：上色优先级从前往后（同一个面既是定位面又是这一步做出的面时，按定位面显示）
ROLE_ORDER = ("rough", "locate_plane", "locate_pin", "locate_support", "locate_mandrel", "measure", "clamp", "made")

ROLE_TEXT = {"rough": "粗基准（毛坯面定位）", "locate_plane": "定位平面", "locate_pin": "定位销孔",
             "locate_support": "支承定位", "locate_mandrel": "涨套 / 涨芯轴定位", "measure": "在机测量、找正的要素",
             "clamp": "夹紧部位", "made": "这一步做出的面", "aux": "辅助支承点", "probe": "测点", "probe_axis": "测出或找正的轴线"}

# 颜色（0–1）：FreeCAD 显示与汇报图共用
ROLE_COLOR = {
    "rough": (0.95, 0.50, 0.05),            # 粗基准：橙
    "locate_plane": (0.10, 0.35, 0.90),     # 定位平面：蓝
    "locate_pin": (0.00, 0.65, 0.85),       # 定位销孔：青
    "locate_support": (0.40, 0.30, 0.85),   # 支承定位：蓝紫
    "locate_mandrel": (0.00, 0.50, 0.45),   # 涨套、涨芯轴：墨绿
    "measure": (0.85, 0.70, 0.00),          # 在机测量、找正的要素：金黄
    "clamp": (0.85, 0.10, 0.15),            # 夹紧部位：红
    "made": (0.25, 0.75, 0.30),             # 这一步做出的面：绿
    "aux": (0.55, 0.10, 0.65),              # 辅助支承点：紫
    "probe": (0.10, 0.10, 0.10),            # 测点：黑
    "probe_axis": (0.10, 0.10, 0.10),       # 测出或找正的轴线：黑
}

METHOD_ROLE = {"plane": "locate_plane", "round_pin": "locate_pin", "diamond_pin": "locate_pin", "expanding_pin": "locate_pin",
               "diamond_expanding_pin": "locate_pin", "point_supports": "locate_support",
               "adjustable_support": "locate_support", "v_block": "locate_support", "centers": "locate_mandrel",
               "expanding_mandrel": "locate_mandrel", "probed": "measure", "aligned": "measure"}

METHOD_TEXT = {"adjustable_support": "可调支承", "point_supports": "支承钉", "plane": "平面", "expanding_mandrel": "涨套",
               "round_pin": "圆柱销", "diamond_pin": "削边销", "expanding_pin": "涨销", "diamond_expanding_pin": "削边涨销",
               "v_block": "V 形块", "centers": "顶尖", "probed": "在机测量", "aligned": "找正"}

WP_TEXT = {"u": "上件", "l": "下件", "p": "合件"}
STATUS_TEXT = {"pass": "通过", "warn": "提醒", "fail": "不通过", "unknown": "判不了", "not_applicable": "不适用"}
STATE_TEXT = {"rough": "粗", "semi_finish": "半精", "finish": "精"}


def setups(plan: Mapping) -> list[dict]:
    """有装夹的工序，每次装夹一项（热处理、检验没有装夹，不列）。"""
    out = []
    for op in plan.get("operations", []):
        for s in op.get("setups", []):
            out.append({"op": op["seq"], "setup": s["id"], "workpiece": op["workpiece"], "name": op["name"]})
    return out


def models_for(plan: Mapping, wid: str) -> list[str]:
    """显示这道工序要打开的零件模型：零件本身；合件按组成件先后。"""
    wp = {w["id"]: w for w in plan.get("workpieces", [])}.get(wid, {})
    return list(wp.get("parts") or [wid])


def feature_defs(plan: Mapping, reqs: Mapping[str, Mapping]) -> dict[str, dict]:
    """特征引用（如 `u:joint`）→ 特征（零件要求里的，或工序数据的辅助特征）。"""
    out: dict[str, dict] = {}
    for wid, doc in reqs.items():
        for f in doc.get("features", []):
            out[f"{wid}:{f['id']}"] = f
    for a in plan.get("aux_features", []):
        out.setdefault(f"{a['workpiece']}:{a['id']}", a)
    return out


def selectors(ref: str, feats: Mapping[str, Mapping]) -> list[dict]:
    """特征引用指的面的几何条件；`#n` 只取第 n 个面。指不到返回空。"""
    fid, _, n = ref.partition("#")
    f = feats.get(fid)
    if f is None:
        return []
    fs = list(f.get("faces", []))
    if n:
        k = int(n)
        return [fs[k - 1]] if 1 <= k <= len(fs) else []
    return fs


def _name(ref: str, feats: Mapping[str, Mapping]) -> str:
    f = feats.get(ref.partition("#")[0])
    nm = (f or {}).get("name", "")
    n = ref.partition("#")[2]
    return f"{nm}（第 {n} 个）" if nm and n else nm


def _short(ref: str) -> str:
    return ref.split(":", 1)[1]


def _find_setup(plan: Mapping, seq: int, sid: str) -> tuple[dict, dict]:
    for op in plan.get("operations", []):
        if op["seq"] == seq:
            for s in op.get("setups", []):
                if s["id"] == sid:
                    return op, s
    raise KeyError(f"工序数据里没有工序 {seq} 装夹 {sid}")


def header(row: Mapping | None, op: Mapping, s: Mapping) -> list[str]:
    """工序表那一行写成几行中文（工序表没有这一行时只写工序数据里的名称）。"""
    lines = [f"工序 {op['seq']} · 装夹 {s['id']} · {WP_TEXT.get(op['workpiece'], op['workpiece'])} · {op['name']}"]
    if row is None:
        lines.append("工序表里没有这一行")
        return lines
    lines.append(f"设备：{row.get('workstation', '没写')}；夹具：{row.get('fixture', '没写')}")
    loc = "；".join(f"{METHOD_TEXT.get(x['method'], x['method'])} {'、'.join(map(_short, x['features']))}"
                   + ("（粗基准）" if x.get("rough") else "") for x in row.get("locating", []))
    lines.append(f"定位：{loc or '没写'}")
    cl = "；".join(c["method"] + (f"（{'、'.join(map(_short, c['at']))}）" if c.get("at") else "（没写部位）")
                  for c in row.get("clamping", []))
    lines.append(f"夹紧：{cl or '没写'}")
    aux = sum(len(a) for a in row.get("aux_supports", []))
    if aux:
        lines.append(f"辅助支承：{aux} 点")
    if row.get("produces"):
        by: dict[str, list[str]] = {}
        for p in row["produces"]:
            ref, _, st = p.partition("（")
            st = st.rstrip("）")
            lst = by.setdefault(_short(ref), [])
            if st and STATE_TEXT.get(st, st) not in lst:
                lst.append(STATE_TEXT.get(st, st))
        lines.append("做出：" + "、".join(k + (f"（{'→'.join(v)}）" if v else "") for k, v in by.items()))
    nt, nn = len(row.get("toleranced_dims", [])), len(row.get("dims_without_tol", []))
    if nt or nn:
        lines.append(f"工序尺寸：带公差 {nt} 条" + (f"，没写公差 {nn} 条" if nn else ""))
    rz = [r for r in row.get("realizes", []) if r.get("status") != "not_applicable"]
    if rz:
        grp: dict[str, list[str]] = {}          # 同一判定、同一占比的并成一组
        for r in rz:
            key = STATUS_TEXT.get(r["status"], r["status"])
            if r.get("ratio") is not None:
                key += f"（定位误差下限占 {round(r['ratio'] * 100)}%）"
            grp.setdefault(key, []).append(_short(r["char"]))
        lines.append("做出的要求：" + "；".join(f"{k} {'、'.join(v)}" for k, v in grp.items()))
    al = row.get("allowance") or {}
    if al:
        lines.append("余量：" + "，".join(f"{STATUS_TEXT.get(k, k)} {v}" for k, v in sorted(al.items())))
    return lines


def display(plan: Mapping, reqs: Mapping[str, Mapping], seq: int, sid: str,
            sheet_rows: Sequence[Mapping] | None = None) -> dict:
    op, s = _find_setup(plan, seq, sid)
    feats = feature_defs(plan, reqs)
    marks: list[dict] = []
    gaps: list[str] = []

    def mark(role: str, tag: str, ref: str, note: str = "") -> None:
        sel = selectors(ref, feats)
        if not sel:
            gaps.append(f"{tag} {ref}：零件要求和辅助特征里都没有这个特征的几何条件，显示不了")
        marks.append({"role": role, "tag": tag, "ref": ref, "name": _name(ref, feats), "selectors": sel, "note": note})

    points: list[dict] = []
    axes: list[dict] = []
    for loc in s.get("locating", []):
        role = METHOD_ROLE.get(loc["method"])
        if role is None:
            gaps.append(f"{loc['id']}：定位方式 {loc['method']} 本程序没有显示规则")
            continue
        if loc.get("surface_state") == "as_cast" and role != "measure":
            role = "rough"
        for ref in loc["features"]:
            mark(role, loc["id"], ref, METHOD_TEXT.get(loc["method"], loc["method"]))
        pts = []
        for m in loc.get("measurements", []):
            for p in m.get("points_mm", []):
                points.append({"role": "probe", "tag": f"P{len(pts) + 1}", "xyz": list(p), "feature": m["feature"],
                               "note": m.get("note", "")})
                pts.append(list(p))
        if loc.get("establishes") == "axis":
            if len(pts) >= 2:      # 在机测量：过两测点
                axes.append({"role": "probe_axis", "tag": loc["id"], "through": pts[:2],
                             "directions": loc.get("directions", []), "from": "测点"})
            else:                  # 找正：数据没有测点，画被找正要素（圆柱面）的轴线
                cyl = [x for ref in loc["features"] for x in selectors(ref, feats) if x.get("surface") == "cylinder"]
                if cyl and "axis_point" in cyl[0] and "axis_dir" in cyl[0]:
                    p0, d = cyl[0]["axis_point"], cyl[0]["axis_dir"]
                    axes.append({"role": "probe_axis", "tag": loc["id"],
                                 "through": [list(p0), [p0[i] + d[i] for i in range(3)]],
                                 "directions": loc.get("directions", []), "from": f"{loc['features'][0]} 圆柱面轴线"})
    for k, c in enumerate(s.get("clamping", []), 1):
        if not c.get("at"):
            gaps.append(f"夹紧 {k}（{c['method']}）：数据没写夹在哪里，显示不了")
        for ref in c.get("at", []):
            mark("clamp", f"C{k}", ref, c["method"])
    if s.get("clamping"):
        gaps.append("夹紧方向：工序数据没有方向字段，只显示夹紧部位，不画方向")
    n = 0
    for a in s.get("aux_supports", []):
        for p in a.get("points_mm", []):
            n += 1
            points.append({"role": "aux", "tag": f"S{n}", "xyz": list(p), "note": a.get("note", "")})
    made: dict[str, set] = {}
    for st in s.get("steps", []):
        for p in st.get("produces", []):
            made.setdefault(p["feature"], set()).add(p.get("state", ""))
    for ref in sorted(made):
        states = "、".join(STATE_TEXT.get(x, x) for x in sorted(made[ref]) if x)
        mark("made", "M", ref, states)

    # 同一个面几个角色：按 ROLE_ORDER 取前面的；记下来给人看
    owner: dict[tuple, dict] = {}
    overlaps: list[str] = []
    for m in sorted(marks, key=lambda m: ROLE_ORDER.index(m["role"])):
        for sel in m["selectors"]:
            key = (sel.get("surface"), tuple(round(c, 2) for c in sel["center"]))
            o = owner.get(key)
            if o is None:
                owner[key] = m
            elif o["role"] != m["role"]:
                overlaps.append(f"{m['ref']}（{ROLE_TEXT[m['role']]}）与 {o['ref']}（{ROLE_TEXT[o['role']]}）有同一个面，按后者显示")
    row = None
    for r in sheet_rows or []:
        if r.get("op") == seq and r.get("setup") == sid:
            row = r
            break
    return {"op": seq, "setup": sid, "workpiece": op["workpiece"], "models": models_for(plan, op["workpiece"]),
            "marks": marks, "points": points, "axes": axes, "header": header(row, op, s),
            "gaps": gaps, "overlaps": sorted(set(overlaps))}


def load_bundle(plan_path) -> tuple[dict, dict, list, list[str]]:
    """读工序数据和它引用的零件要求（路径相对仓库根，从工序数据所在目录往上找）；同目录有 `*_sheet.json`（B1c-4a 工序表）就一起读。

    返回 (工序数据, 零件要求, 工序表行, 提醒)。零件要求的内容指纹与工序数据里记的不同时写一条提醒（照样显示）。
    """
    import json
    from pathlib import Path

    from engine.process.check import content_sha256

    p = Path(plan_path)
    plan = json.loads(p.read_text(encoding="utf-8"))
    reqs, notes = {}, []
    for w in plan.get("workpieces", []):
        r = w.get("requirements") or {}
        rel = r.get("path")
        if not rel:
            continue
        found = next((d / rel for d in [p.parent, *p.parents] if (d / rel).is_file()), None)
        if found is None:
            notes.append(f"{w['id']}：找不到零件要求 {rel}")
            continue
        doc = json.loads(found.read_text(encoding="utf-8"))
        if r.get("content_sha256") and content_sha256(doc) != r["content_sha256"]:
            notes.append(f"{w['id']}：零件要求 {rel} 的内容与工序数据里记的指纹不同（零件要求改过）")
        reqs[w["id"]] = doc
    rows: list = []
    sheet = p.with_name(p.name.replace("_plan.json", "_sheet.json"))
    if sheet != p and sheet.is_file():
        rows = json.loads(sheet.read_text(encoding="utf-8")).get("rows", [])
    return plan, reqs, rows, notes
