"""ADR-0176：窄切宽下的切深判法——切深按切下面积相等放宽（ap_max · ae_ref / ae），刃长封顶；刃长没写报未知；
宽切、样本没有切宽数据照原来（M43 窗口 12-04 跨仓库需求：转角里切宽 < 1 mm、竖直切深 1.8–4.9 mm 的一薄条）。"""

from __future__ import annotations

import numpy as np

from analysis import cam
from tests.verification import record, record_verdict


def _mv(ap, ae, line=10):
    return {"t": "feed", "tool": 2, "ap": ap, "ae": ae, "line": line}


def _checks(mvs, **lim):
    return cam.cut_limit_checks({"moves": mvs}, {2: {"name": "EM4", **lim}})


def test_narrow_deep_segment_allowed_by_equal_area():
    """M43 的例子：切宽 0.3 mm、竖直切深 4.9 mm；样本 ap 2 mm、参考切宽 1 mm → 允许 2 × 1 / 0.3 = 6.67 mm，刃长 12 封顶不到：通过"""
    allow = 2.0 * 1.0 / 0.3
    record(("窄切宽放宽后的允许切深（切下面积相等）", "allowed depth of cut at a narrow width (equal cut area)"), allow, 6.667, tol=1e-3,
           unit="mm", formula="ap_allow = ap_max · ae_ref / ae, capped at flute length")
    assert not _checks([_mv(4.9, 0.3), _mv(1.8, 0.8, 11)], ap_max=2.0, ref_ae=1.0, flute_len=12.0)
    record_verdict(("转角窄而深的一薄条不再判切深超", "a narrow deep corner sliver is no longer a depth error"), "pass", "pass")


def test_flute_length_caps_and_wide_cut_still_error():
    """刃长 4 封顶：4.9 超了，报错并写切宽与放宽后的上限；切宽 3（宽于参考切宽）、切深 4.9：照原来报错"""
    c = _checks([_mv(4.9, 0.3)], ap_max=2.0, ref_ae=1.0, flute_len=4.0)
    assert len(c) == 1 and c[0]["level"] == "error" and "切宽 0.30 mm" in c[0]["text"] and "放宽后上限 4.00 mm" in c[0]["text"]
    c = [x for x in _checks([_mv(4.9, 3.0)], ap_max=2.0, ref_ae=1.0, flute_len=12.0) if x["level"] == "error"]
    assert len(c) == 1 and "超出刀具样本的 2 mm" in c[0]["text"]


def test_missing_data_is_not_pass():
    """刃长没写：能放宽的窄段报未知；样本没有任何切宽数据：不放宽，报错；切宽没量出来：不放宽"""
    c = _checks([_mv(4.9, 0.3)], ap_max=2.0, ref_ae=1.0)
    assert len(c) == 1 and c[0]["level"] == "unknown" and "刀具没写刃长" in c[0]["text"]
    assert [x["level"] for x in _checks([_mv(4.9, 0.3)], ap_max=2.0)] == ["error"]
    assert [x["level"] for x in _checks([_mv(4.9, None)], ap_max=2.0, ref_ae=1.0, flute_len=12.0)] == ["error"]
    assert _checks([_mv(4.9, 0.3)], ap_max=2.0, ae_max=1.0, flute_len=12.0) == []      # 没 ref_ae 用 ae_max


def _prog(**lim):
    """Ø10 开粗 20 × 20 方型腔（转角留 R5），Ø4 沿壁一圈清角，深 5"""
    def op(n, d, moves, **kw):
        return {"tool": {"n": n, "d": d, "kind": "endmill", "name": f"EM{d:g}", "flutes": 4, **kw}, "spindle": {"rpm": 4000},
                "safe": 5.0, "moves": moves}
    z = -5
    m1 = [{"t": "rapid", "x": 10, "y": 10, "z": 5}, {"t": "feed", "x": 10, "y": 10, "z": z, "f": 200}]
    for k, y in enumerate(np.arange(10, 30.01, 4)):
        xa, xb = (10, 30) if k % 2 == 0 else (30, 10)
        m1 += [{"t": "feed", "x": xa, "y": float(y), "z": z, "f": 600}, {"t": "feed", "x": xb, "y": float(y), "z": z, "f": 600}]
    m1 += [{"t": "feed", "x": x, "y": y, "z": z, "f": 600} for x, y in ((10, 30), (10, 10), (30, 10), (30, 30))]
    m1 += [{"t": "rapid", "x": 30, "y": 30, "z": 5}]
    loop = [(7, 7), (33, 7), (33, 33), (7, 33), (7, 7)]
    m2 = ([{"t": "rapid", "x": 7, "y": 7, "z": 5}, {"t": "feed", "x": 7, "y": 7, "z": z, "f": 200}]
          + [{"t": "feed", "x": x, "y": y, "z": z, "f": 400} for x, y in loop[1:]] + [{"t": "rapid", "x": 7, "y": 7, "z": 5}])
    return {"number": 1, "title": "t", "ops": [op(1, 10.0, m1), op(2, 4.0, m2, **lim)]}


def test_corner_cleanup_in_program_mode():
    """程序模式：Ø4 清 R5 转角，仿真量出切宽约 1 mm、切深 5 mm；样本 ap 3、参考切宽 2（0.5D）、刃长 12 → 允许约 6 mm：通过；
    样本只有 ap 3：照原来报切深超"""
    def t2(**lim):
        r = cam.run({"mode": "program", "machine": "EX-VMC", "kienzle": "C45E", "program": _prog(**lim), "stock": {"box": [0, 0, 40, 40], "height": 20}})
        return [c for c in r["data"]["programs"][0]["checks"] if c["text"].startswith("T2") and "切深" in c["text"]]
    assert t2(ap_max=3.0, ref_ae=2.0, flute_len=12.0) == []
    c = t2(ap_max=3.0)
    assert len(c) == 1 and c[0]["level"] == "error" and "切深 ap 最大 5.00 mm" in c[0]["text"]


def _fine(prog, step=0.05):
    """把 Ø4 清角那一圈切成 0.05 mm 一小段（像三维精加工的刀路，一段比仿真的格还短，接触角量不出切宽）"""
    m2 = prog["ops"][1]["moves"]
    out, prev = [], None
    for m in m2:
        if m["t"] == "feed" and prev is not None and prev["z"] == m["z"] and (prev["x"], prev["y"]) != (m["x"], m["y"]):
            n = int(np.ceil(np.hypot(m["x"] - prev["x"], m["y"] - prev["y"]) / step))
            out += [{**m, "x": prev["x"] + (m["x"] - prev["x"]) * i / n, "y": prev["y"] + (m["y"] - prev["y"]) * i / n} for i in range(1, n + 1)]
        else:
            out.append(m)
        prev = m
    prog["ops"][1]["moves"] = out
    return prog


def test_cut_area_measured_directly_on_short_segments():
    """ADR-0176 补充：清角切成 0.05 mm 的小段，接触角量不出切宽（原来不放宽、报切深超）。现在按切掉的体积 ÷ 走过的长度量切下截面积：
    截面积按一个刀径长的窗口取（看稳态，拐角尖峰另由接触角检查管）：转角那条料约 2 mm²，不到样本的 3 × 2 = 6 mm²，允许到刃长，通过；
    同一圈当 5 mm 深满槽（先不开粗）约 D × ap = 20 mm²，报错"""
    def t2(prog, **st):
        r = cam.run({"mode": "program", "machine": "EX-VMC", "kienzle": "C45E", "program": prog,
                     "stock": {"box": [0, 0, 40, 40], "height": 20}, **st})
        return [c for c in r["data"]["programs"][0]["checks"] if c["text"].startswith("T2") and "切深" in c["text"]]
    assert t2(_fine(_prog(ap_max=3.0, ref_ae=2.0, flute_len=12.0))) == []
    p = _fine(_prog(ap_max=3.0, ref_ae=2.0, flute_len=12.0))
    p["ops"] = p["ops"][1:]                                   # 不开粗：Ø4 一圈就是满槽
    c = t2(p)
    assert len(c) == 1 and c[0]["level"] == "error" and "切下截面积" in c[0]["text"], c
    area = float(c[0]["text"].split("切下截面积 ")[1].split(" mm²")[0])
    record(("满槽 Ø4 × 5 mm 的切下截面积（仿真直接量）", "cut cross-section of a full Ø4 × 5 mm slot (measured)"), area, 20.0, tol=0.15 * 20.0,
           unit="mm²", formula="A = removed volume / path length = D × ap")
    record_verdict(("切下截面积直接量，短段也能判窄而深", "cut area measured directly, short segments judged too"), "pass", "pass")
