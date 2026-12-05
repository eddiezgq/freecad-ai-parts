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
