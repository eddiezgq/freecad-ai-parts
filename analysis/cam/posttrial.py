"""后处理试出（ADR-0150 第 5 条）：按配置支持的机床类型，在示例机床上出 ADR-0106 F1 全量检查用的标准零件，写出能出 / 不出（原因）。

标准零件：车——粗精车、倒角、切槽、车螺纹（EX-LATHE）；铣——开槽、钻孔（一个直钻、一个啄钻）、攻丝 M10×1.5（EX-VMC）。
测试（tests/test_cam_post_q5.py）和后处理配置窗口用同一份。
"""

from __future__ import annotations

import contextlib
import io

TURN = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60]], "chamfer_mm": 1, "cycles": True,
        "grooves": [{"z": -18, "width": 4, "d": 21}], "threads": [{"z_start": 0, "z_end": -16, "d": 24, "pitch": 1.5}],
        "machine_sim": {"tools": {}}}
MSIM_MILL = {"work_offset_mm": [0, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}, "4": {"tool": "DR8.5", "length_mm": 140},
                                                       "5": {"tool": "TAP-M10", "length_mm": 130}}}


def mill_program() -> dict:
    slot = [{"t": "rapid", "x": 30, "y": 30, "z": 5}, {"t": "feed", "x": 30, "y": 30, "z": -3, "f": 200.0},
            {"t": "feed", "x": 70.12345, "y": 30, "z": -3, "f": 600.126}, {"t": "rapid", "x": 70.12345, "y": 30, "z": 5}]
    holes = [(20, 45), (80, 45)]
    drill = [{"t": "drill", "x": x, "y": y, "z": -20.0, "r": 2.0, "f": 300.0, "q": q, "safe": 5.0} for (x, y), q in zip(holes, (0.0, 6.0), strict=True)]
    tap = [{"t": "tap", "x": x, "y": y, "z": -15.0, "r": 3.0, "pitch": 1.5, "safe": 5.0} for x, y in holes]
    return {"number": 6001, "title": "后处理开关", "ops": [
        {"tool": {"n": 1, "d": 10.0, "kind": "endmill"}, "spindle": {"rpm": 4000}, "safe": 5.0, "title": "开槽", "moves": slot},
        {"tool": {"n": 4, "d": 8.5, "kind": "drill"}, "spindle": {"rpm": 2200}, "safe": 5.0, "title": "钻孔", "moves": drill},
        {"tool": {"n": 5, "d": 10.0, "kind": "tap", "pitch": 1.5}, "spindle": {"rpm": 400}, "safe": 5.0, "title": "攻丝", "moves": tap}]}


def mill_job(post: str, machine: str = "EX-VMC") -> dict:
    return {"mode": "program", "machine": machine, "program": mill_program(), "stock": {"box": [0, 0, 100, 60], "height": 40},
            "machine_sim": MSIM_MILL, "post": post}


def turn_job(post: str, machine: str = "EX-LATHE") -> dict:
    return {**TURN, "machine": machine, "post": post}


def trial(post_id: str) -> list[dict]:
    """[{kind, ok, text, reasons, gcode}]：ok = 正式程序出来了；reasons = 不出的原因（检查清单里的错误原文，或算不下去的原因）"""
    from analysis import cam
    from analysis.cam import postcfg

    cfg = postcfg.configs()[post_id]
    out = []
    for kind in cfg["kinds"]:
        job = turn_job(post_id) if kind == "lathe" else mill_job(post_id)
        name = "车：粗精车、切槽、车螺纹（EX-LATHE）" if kind == "lathe" else "铣：开槽、钻孔、攻丝（EX-VMC）"
        with contextlib.redirect_stdout(io.StringIO()):
            r = cam.run(job)
        if r["status"] != "ok":
            out.append({"kind": kind, "name": name, "ok": False, "reasons": [m for m in r["messages"]][:3], "gcode": ""})
            continue
        ps = r["data"]["programs"]
        ok = all(p.get("release") is not None for p in ps)
        reasons = list(dict.fromkeys(c["text"] for p in ps for c in p["checks"] if c["level"] == "error"))
        out.append({"kind": kind, "name": name, "ok": ok, "reasons": [] if ok else reasons[:5],
                    "gcode": "\n".join(p["release"]["text"] for p in ps if p.get("release"))})
    return out


def trial_text(res: list[dict]) -> str:
    lines = []
    for r in res:
        lines.append(f"{r['name']}：{'能出' if r['ok'] else '不出'}")
        lines += [f"  · {x}" for x in r["reasons"]]
    return "\n".join(lines)
