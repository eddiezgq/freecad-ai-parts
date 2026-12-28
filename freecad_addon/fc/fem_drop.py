"""跌落与冲击在界面里的写法（细则-F20，ADR-0350）：分析步参数的核对、起步速度里零件名与编号互换、算完的几句话、曲线、动画帧。不依赖界面，能单测。"""

from __future__ import annotations

from pathlib import Path

from assist.i18n import tr as T


def step_params(params: dict) -> dict:
    """参数栏 → drop 分析步"""
    from freecad_addon.fc.fem_setup import SetupError

    miss = [t for k, t in (("down", "朝下方向"), ("friction", "摩擦系数")) if k not in params]
    if miss:
        raise SetupError(f"跌落要写{'、'.join(miss)}（朝下方向决定以什么姿态着地，如 0, 0, -1；地面光滑就写摩擦系数=0）")
    if ("drop_height_mm" in params) == ("impact_speed_m_s" in params):
        raise SetupError("跌落高度和撞击速度写一样，也只写一样")
    return {"type": "drop", **params}


def parse_velocity(text: str) -> list[dict]:
    """“锤头: 0, 0, -0.5 / 梁: 0, 0, 1” → [{body, velocity_m_s}]（body 先放零件名，写进算例时换成编号）"""
    out = []
    for part in [x for x in text.replace("，", ",").replace("：", ":").split("/") if x.strip()]:
        name, sep, vec = part.rpartition(":")
        v = [float(x) for x in vec.split(",") if x.strip()]
        if not sep or not name.strip() or len(v) != 3:
            raise ValueError
        out.append({"body": name.strip(), "velocity_m_s": v})
    if not out:
        raise ValueError
    return out


def format_velocity(rows: list[dict]) -> str:
    return " / ".join(f"{r['body']}: " + ", ".join(f"{float(x):g}" for x in r["velocity_m_s"]) for r in rows)


def _swap(steps: list[dict], to: dict[str, str], strict: bool) -> list[dict]:
    from freecad_addon.fc.fem_setup import SetupError

    for s in steps:
        for r in s.get("initial_velocity") or []:
            if r["body"] in to:
                r["body"] = to[r["body"]]
            elif strict and r["body"] not in to.values():
                raise SetupError(f"起步速度写的零件“{r['body']}”找不到（有：{'、'.join(sorted(set(to)))}）")
    return steps


def names_for_panel(steps: list[dict], parts: list[tuple[str, str, str]]) -> list[dict]:
    """parts：[(编号, 对象名, 标签)]。编号 → 标签"""
    return _swap(steps, {bid: label for bid, _n, label in parts}, False)


def ids_for_study(steps: list[dict], parts: list[tuple[str, str, str]]) -> list[dict]:
    """标签或对象名 → 编号"""
    return _swap(steps, {**{n: bid for bid, n, _l in parts}, **{label: bid for bid, _n, label in parts}}, True)


def lines(st: dict) -> list[str]:
    """算完先说：最大撞击力、最大减速度、接触多久；没过的核查说原因与改法"""
    from analysis.fea.trust import say

    out = [T(f"最大撞击力 {st['force_max_n']:.4g} N，相当于 {st['deceleration_max_g']:.4g} 倍重力加速度；接触 {st['contact_time_s'] * 1000:.4g} ms"),
           T(f"最大应力 {st['vm_max_mpa']:.4g} MPa；弹起速度是撞击速度的 {st['rebound_ratio']:.0%}")]
    if st.get("peeq_max"):
        out.append(T(f"留下的塑性应变最大 {st['peeq_max']:.3g}"))
    return out + [f"{T(i['name'])}{T('：')}{T(say(i))}" for i in (st.get("trust") or {}).get("items") or [] if i["verdict"] != "pass"]


def charts(st: dict) -> list[dict]:
    sid, fc = st["id"], st["force_curve"]
    one = lambda title, y_label, x, y: {"step": sid, "title": title, "x_label": T("时间 s"), "y_label": y_label, "x": x, "y": y, "log_y": False, "mark": None}
    return [one(T(f"分析步 {sid}：撞击力—时间"), T("力 N"), fc["times_s"], fc["force_n"]),
            one(T(f"分析步 {sid}：全模型最大 von Mises 应力—时间"), T("应力 MPa"), st["times_s"], st["vm_max_curve_mpa"])]


def motion(st: dict, wd: Path) -> dict | None:
    """按真实时间放的动画：各输出时刻表面的位移（solver/<分析步>/motion.npz）"""
    import numpy as np

    p = Path(wd) / "solver" / str(st["id"]) / "motion.npz"
    sf = st.get("surface") or {}
    if not p.is_file() or not sf.get("triangles"):
        return None
    z = np.load(p)
    X, U = np.asarray(sf["positions"], float), np.asarray(z["u"], float)
    if U.ndim != 3 or U.shape[1] != len(X) or not np.abs(U).max() > 0:
        return None
    return {"step": st["id"], "name": T(f"分析步 {st['id']}：撞击过程（{float(z['t'][-1]) * 1000:.3g} ms）"), "kind": "motion", "positions": X,
            "triangles": np.asarray(sf["triangles"], int), "u": U[int(np.argmax(np.linalg.norm(U, axis=2).max(axis=1)))], "frames": U, "times": z["t"]}
