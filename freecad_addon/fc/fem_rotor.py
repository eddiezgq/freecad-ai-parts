"""转子表（细则-F18，ADR-0344）：面板一行 ↔ 转子分析步里的 attachments[]、bearings[]、unbalance[]。不依赖界面，能单测。

面在三维视图里选；轴承那一行选的面要和“连接”表里那个轴承的轴颈面相同，靠它认是哪个轴承。刚度、惯量、出处没有缺省值。"""

from __future__ import annotations

import copy

from freecad_addon.fc import fem_setup as S

KINDS = {"attachment": "装在轴上的盘、齿轮（没有画出来的）", "bearing": "轴承：两个方向的刚度、阻尼", "unbalance": "不平衡量"}
PARAMS = {
    "attachment": (("label", "名称", "str"), ("mass_kg", "质量 kg", "float"), ("polar_inertia_kg_m2", "绕转轴的惯量 kg·m²", "float"),
                   ("diametral_inertia_kg_m2", "绕横向轴的惯量 kg·m²", "float"), ("offset_mm", "质心偏移 mm", "float")),
    "bearing": (("k_xx_n_per_mm", "kxx N/mm", "float"), ("k_yy_n_per_mm", "kyy N/mm", "float"), ("k_xy_n_per_mm", "kxy N/mm", "float"),
                ("k_yx_n_per_mm", "kyx N/mm", "float"), ("c_xx_n_s_per_mm", "cxx N·s/mm", "float"), ("c_yy_n_s_per_mm", "cyy N·s/mm", "float"),
                ("c_xy_n_s_per_mm", "cxy N·s/mm", "float"), ("c_yx_n_s_per_mm", "cyx N·s/mm", "float"), ("basis", "出处", "str")),
    "unbalance": (("unbalance_g_mm", "不平衡量 g·mm", "float"), ("angle_deg", "相位 °", "float"), ("basis", "出处", "str")),
}
_KEY = {"attachment": "attachments", "bearing": "bearings", "unbalance": "unbalance"}
_NEED = {"attachment": ("mass_kg",), "bearing": ("basis",), "unbalance": ("unbalance_g_mm",)}


def params_of(kind: str, text: str) -> dict:
    v = S.parse_params(kind, text, PARAMS, KINDS)
    miss = [label for k, label, _t in PARAMS[kind] if k in _NEED[kind] and not v.get(k)]
    if miss:
        raise S.SetupError(f"转子表“{KINDS[kind]}”还要填：{'、'.join(miss)}")
    if kind == "bearing" and ("k_xx_n_per_mm" in v) != ("k_yy_n_per_mm" in v):
        raise S.SetupError("轴承的 kxx、kyy 要一起写")
    return v


def params_text(kind: str, p: dict | None) -> str:
    return S.format_params(p or {}, PARAMS, kind)


def step_params(params: dict) -> dict:
    """分析步那一栏的参数 → rotor 分析步（不含转子表）"""
    p = dict(params)
    miss = [t for k, t in (("axis_origin", "轴线上一点 mm"), ("axis_dir", "轴线方向"), ("max_speed_rpm", "最高转速 转/分")) if k not in p]
    if miss:
        raise S.SetupError(f"转子分析要写{'、'.join(miss)}")
    return {"type": "rotor", "axis": {"origin_mm": p.pop("axis_origin"), "dir": p.pop("axis_dir")}, **p}


def flat(step: dict) -> dict:
    """rotor 分析步 → 参数栏用的平铺键"""
    ax = step.get("axis") or {}
    return {**step, **({"axis_origin": ax["origin_mm"], "axis_dir": ax["dir"]} if ax else {})}


def now(analysis, rest: dict) -> list[dict]:
    """算例里的转子分析步 → 面板行"""
    st = next((s for s in rest.get("steps") or [] if s.get("type") == "rotor"), None)
    if not st or not any(st.get(k) for k in _KEY.values()):
        return []
    by = {bid: (name, fm) for name, (bid, fm) in S._face_maps(analysis).items()}

    def side(x):
        name, fm = by[x["body"]]
        return {"part": name, "faces": [f"Face{fm[int(f)]}" for f in x["faces"]]}
    brg = {it.get("id"): it for _o, it in S._link_objects(analysis) if it["type"] == "bearing"}
    rows = []
    for kind, key in _KEY.items():
        for x in st.get(key) or []:
            at = brg[x["connection"]]["a"] if kind == "bearing" else x
            rows.append({"kind": kind, "side": side(at), "params": {k: v for k, v in copy.deepcopy(x).items() if k not in ("body", "faces", "connection")}})
    return rows


def check(rows: list[dict], steps: list[dict]) -> None:
    n = sum(s.get("type") == "rotor" for s in steps)
    if n > 1:
        raise S.SetupError("一个算例只写一个转子分析步")
    if rows and not n:
        raise S.SetupError("转子表里有内容，但没有“转子动力学”分析步：加上这个分析步，或清空转子表")
    for j, r in enumerate(rows, 1):
        if r.get("kind") not in KINDS:
            raise S.SetupError(f"转子表第 {j} 行的类型 {r.get('kind')} 不认")
        if not (r.get("side") or {}).get("faces"):
            raise S.SetupError(f"转子表第 {j} 行还没选面：在三维视图里选面，再点“取选中的面 → 转子表”")


def name_bearings(links: list[dict]) -> list[dict]:
    """转子分析要按编号引用轴承：没有编号的轴承连接补一个"""
    out = [dict(x) for x in links]
    used = {x.get("id") for x in out}
    for x in out:
        if x["kind"] == "bearing" and not x.get("id"):
            i = 1
            while f"brg{i}" in used:
                i += 1
            x["id"] = f"brg{i}"
            used.add(x["id"])
    return out


def to_steps(analysis, rows: list[dict], steps: list[dict], links: list[dict]) -> list[dict]:
    """面板行并进转子分析步"""
    steps = copy.deepcopy(steps)
    st = next((s for s in steps if s["type"] == "rotor"), None)
    if st is None:
        return steps
    maps = S._face_maps(analysis)
    for key in _KEY.values():
        st.pop(key, None)
    for r in rows:
        sd = r["side"]
        if sd["part"] not in maps:
            raise S.SetupError(f"零件 {sd['part']} 不在这个分析里（先在“零件”表选材料、点应用）")
        bid, fm = maps[sd["part"]]
        rev = {v: k for k, v in fm.items()}
        if r["kind"] == "bearing":
            hit = [x for x in links if x["kind"] == "bearing" and (x.get("a") or {}).get("part") == sd["part"]
                   and set(x["a"]["faces"]) == set(sd["faces"])]
            if len(hit) != 1:
                raise S.SetupError("转子表的轴承行：选的面要和“连接”表里那个轴承的轴颈面相同（先在“连接”表加上轴承）")
            at = {"connection": hit[0]["id"]}
        else:
            try:
                at = {"body": bid, "faces": [rev[int(f.removeprefix("Face"))] for f in sd["faces"]]}
            except (KeyError, ValueError):
                raise S.SetupError(f"转子表引用了 {sd['part']} 上没有的面：{'、'.join(sd['faces'])}") from None
        st.setdefault(_KEY[r["kind"]], []).append({**at, **copy.deepcopy(r["params"])})
    return steps
