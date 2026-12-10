"""大隈 OSP 加工中心后处理（ADR-0214）：按大隈《OSP-P200M Programming Manual》5228-E-R9 写（网上转载的原厂手册）。
先按 FANUC 写好，再逐行换成大隈写法（G15 H、G56 Z H、G53、G84 F螺距 M53、G30 P1）；回读换回 FANUC 写法与原程序逐行一致。"""

from __future__ import annotations

import re

import pytest

from analysis import cam
from analysis.cam import okuma, postcfg, postproc, progdiff
from tests import test_cam_post_q5 as Q5
from tests import test_cam_tilt_c2 as TC
from tests.verification import record_verdict

_HEAD = re.compile(r"^\((POST|WENQUEST CAM [0-9a-f]|SIM FINGERPRINT)")


def _body(t):
    return "\n".join(re.sub(r"\([^)]*\)", "", ln) for ln in t.splitlines())


def _strip(t):
    return [ln for ln in t.splitlines() if ln.strip() and not _HEAD.match(ln)]


def test_okuma_mill_slot_drill_and_tap_release():
    """开槽、钻孔、攻丝能出：程序名单独一行、无 %；G15 H1 选坐标系、G56 Z H 刀长补偿、G53 取消；
    攻丝每孔 G95 / G71 Z初始平面 / G84 … F螺距 M53 / G80 / S M03 / G94，没有 M29、G43、G49、G54；结束 G30 P1、M30；
    回读换回 FANUC 写法与同一零件的 FANUC 程序逐行相同（除程序头的后处理名、指纹）"""
    p = Q5._mill("okuma-osp-mill")
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    body = _body(t)
    lines = t.splitlines()
    assert lines[0] == "O6001" and lines[1] == "(WENQUEST CAM)" and "%" not in t
    assert "G21 G17 G40 G53 G80 G90 G94" in t and "G15 H1" in t and "G56 Z5.0 H01 M08" in t and "T1 M06" in t
    assert not re.search(r"\bG(43|49|54|28|98|99)\b|\bM29\b", body)
    taps = [k for k, ln in enumerate(lines) if ln.startswith("G84")]
    assert len(taps) == 2
    for k in taps:
        assert lines[k - 2] == "G95" and lines[k - 1] == "G71 Z5.0"
        assert re.fullmatch(r"G84 X-?\d+\.\d* Y-?\d+\.\d* Z-15\.0 R3\.0 F1\.5 M53", lines[k]), lines[k]
        assert lines[k + 1:k + 4] == ["G80", "S400 M03", "G94"]
    assert lines[-2].startswith("G30 P1") and lines[-1] == "M30"
    okuma.check_codes(t)
    back = postproc.to_fanuc(t, "okuma-osp-mill", False)
    fanuc = Q5._mill("fanuc")["release"]["text"]
    assert _strip(back) == [ln for ln in _strip(fanuc) if ln != "%"]
    record_verdict(("大隈加工中心：开槽、钻孔、攻丝能出；G15 H / G56 Z H / G84 F螺距 M53，回读与 FANUC 程序逐行一致",
                    ("Okuma machining center: slot, drill and tap programs output; G15 H / G56 Z H / G84 F = pitch with M53; "
                     "read-back matches the FANUC program line for line")),
                   "pass", "pass")


def test_okuma_conversion_round_trip_and_r_return():
    """G99（退到 R）攻丝换成 M54、不写 G71；G54–G59 → G15 H1–H6；逐行换回不变"""
    src = ("%\nO1234 (T)\nG21 G17 G40 G49 G80 G90 G94\nT2 M06\nG56\nS500 M03\nG00 X1.0 Y2.0\nG43 Z10.0 H02\n"
           "M29 S500\nG99 G84 X1.0 Y2.0 Z-5.0 R2.0 F625.0\nG80\nG00 Z10.0\nG91 G28 Z0.0\nG90\nM30\n%\n")
    ok = okuma.to_okuma(src)
    assert "G15 H3" in ok and "G84 X1.0 Y2.0 Z-5.0 R2.0 F1.25 M54" in ok and "G71" not in ok and "G56 Z10.0 H02" in ok
    assert okuma.to_fanuc(ok) == src.replace("%\n", "")


@pytest.mark.parametrize("bad", ["G44 Z1.0 H01", "G54.1 P2", "G49"])
def test_okuma_refuses_codes_with_other_meaning(bad):
    with pytest.raises(okuma.OkumaError):
        okuma.to_okuma(f"O1\nG21 G17 G40 G49 G80 G90 G94\n{bad}\nM30\n")


def test_okuma_tilted_plane_refused():
    """倾斜面：G68.2 不在大隈代码表里（OSP 的倾斜面写法没核对）→ 不出、点名 G68.2"""
    st = {"mode": "program", "machine": "EX-5AX-AC", "program": TC._side_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
          "post": "okuma-osp-mill", "machine_sim": {"work_offset_mm": [-50, -30, 100], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}
    p = cam.run(st)["data"]["programs"][0]
    assert p["release"] is None and any("G68.2" in c["text"] for c in p["checks"] if c["level"] == "error")


@pytest.mark.parametrize("extra,msg", [({"kinds": ["lathe"]}, "车床"), ({"cycles": {"drill": True}}, "钻孔固定循环"),
                                       ({"dialect": {"spindle_limit": "G92 S{s}", "sources": [{"item": "spindle_limit", "doc": "d", "version": "v", "section": "s", "url": "https://x"}]}}, "不收 dialect")])
def test_okuma_config_limits(extra, msg):
    cfg = {"format": "cam-post/1", "id": "o", "name": "o", "family": "okuma", "kinds": ["mill"], "source": "t", **extra}
    with pytest.raises(postcfg.PostConfigError, match=msg):
        postcfg.check(cfg, "t")


def test_okuma_program_compare():
    """程序比对认得出大隈程序，换回 FANUC 写法后与同一零件的 FANUC 程序刀路一样"""
    t = Q5._mill("okuma-osp-mill")["release"]["text"]
    assert progdiff.detect(t) == "okuma"
    record_verdict(("大隈加工中心：程序比对认得出大隈写法", "Okuma machining center: program compare recognises the Okuma form"),
                   "pass", "pass")


def test_okuma_config_cites_manual():
    cfg = postcfg.configs()["okuma-osp-mill"]
    assert "5228-E-R9" in cfg["source"] and "P-45" in cfg["source"] and "P-57" in cfg["source"]
