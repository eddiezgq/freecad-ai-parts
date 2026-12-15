"""问渠CAM 走心机（ADR-0257，对标清单 D12）：送料段（切断刀当挡块、主夹头松开、主轴箱后退、夹紧）、主轴箱行程、导套回退。
示例机床 EX-SWISS（虚构）：有导套、主轴箱行程 200 mm、刀尖到导套 1 mm。手算核对送料位置、行程、退回导套的长度。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from analysis import cam
from analysis.cam import postproc
from tests.test_cam_twin_c4b import PART as PART_TS
from tests.test_cam_twin_c4b import TWIN
from tests.verification import record_verdict

# Ø8×10、Ø6×12（右往左写），Ø10 棒料，C0.5，切断刀宽 2：零件长 22，端面余量 1
PART = {"mode": "turn", "machine": "EX-SWISS", "segments": [[8, 10], [6, 12]], "chamfer_mm": 0.5, "stock_d_mm": 10,
        "parting": {"tool_w": 2},
        "machine_sim": {"tools": {"1": {"tool": "TR-CNMG"}, "2": {"tool": "TR-VNMG"}, "8": {"tool": "GR3"}}}}
SWISS = {"collet_open": ["M207"], "collet_close": ["M206"]}
MACHINES = Path(cam.__file__).parent / "machines"


def _post(tmp_path, monkeypatch, family="fanuc", swiss=None, extra=None):
    d = tmp_path / "posts"
    d.mkdir(exist_ok=True)
    cfg = {"format": "cam-post/1", "id": "sw", "name": "swiss test", "family": family, "kinds": ["lathe"], "source": "测试",
           **({"swiss": SWISS if swiss is None else swiss} if swiss is not False else {}), **(extra or {})}
    (d / "sw.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))


def _machine(tmp_path, monkeypatch, base, **swiss):
    d = tmp_path / "machines"
    d.mkdir(exist_ok=True)
    m = json.loads((MACHINES / f"{base}.json").read_text(encoding="utf-8"))
    m["swiss"] = {**m.get("swiss", {}), **swiss}
    (d / f"{base}.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("FAP_MACHINES", str(d))


def _run(setup):
    r = cam.run(setup)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"]


def _lvl(p, level):
    return [c["text"] for c in p["checks"] if c["level"] == level]


def _feed_block(text):
    a = text.index("SWISS BAR FEED")
    b = text.index("SWISS BAR FEED END")
    return [re.sub(r"^N\d+\s+", "", ln) for ln in text[a:b].split("\n")[1:-1]]


@pytest.mark.parametrize("family", ["fanuc", "siemens"])
def test_bar_feed_block_by_hand(tmp_path, monkeypatch, family):
    """送料段手算：切断位置 Z = −22（零件长），挡块 X = Ø10 / 2 = 5，主轴箱后退到 Z = 端面余量 1 + 刀宽 2 = 3，退刀 X = 10 + 2 × 2 = 14；
    在切断之后、程序末之前；主夹头代码照配置；回读（剥掉送料段）与仿真刀路一致"""
    _post(tmp_path, monkeypatch, family)
    p = _run({**PART, "post": "sw"})[0]
    assert p["release"] is not None, _lvl(p, "error")
    t = p["release"]["text"]
    g0 = "G0" if family == "siemens" else "G00"
    assert _feed_block(t) == [f"{g0} X14.0 Z-22.0", f"{g0} X5.0", "M207", f"{g0} Z3.0", "M206", f"{g0} X14.0"], _feed_block(t)
    part_at = t.index("T8 D1" if family == "siemens" else "T0808")
    assert part_at < t.index("SWISS BAR FEED") < t.index("M30")
    assert "SWISS" not in p["gcode"]                      # 仿真程序里没有送料段
    assert any("每件用料 = 零件 22 + 切断刀宽 2 + 端面余量 1 mm" in w for w in _lvl(p, "warn"))
    record_verdict((f"走心机：{family} 送料段位置与手算一致、回读一致", f"Swiss: {family} bar feed block matches hand calculation, read-back matches"),
                   "pass", "pass")


def test_stop_x_override_and_bad_value(tmp_path, monkeypatch):
    _post(tmp_path, monkeypatch)
    p = _run({**PART, "post": "sw", "swiss": {"stop_x_mm": 3}})[0]
    assert "G00 X3.0" in _feed_block(p["release"]["text"])
    r = cam.run({**PART, "swiss": {"stop_x_mm": 12}})
    assert r["status"] != "ok" and any("stop_x_mm" in m for m in r["messages"])


def test_guide_bushing_reentry_by_hand():
    """导套回退手算：粗车沿留余量的轮廓走到 Ø9.0、Z−22.2（左端 Ø8 + 余量，车过零件左端进切断区，Ø9 < 毛坯 Ø10），X 退出后快移回 Z2.0（安全距离）：
    退进导套 = 2.0 − 刀尖到导套 1 − (−22.2) = 23.2 mm；只报提示，不报错误"""
    p = _run(PART)[0]
    g = p["gcode"]
    assert "X9.0 Z-12.63\nZ-22.2\nX14.0\nG00 Z2.0" in g[g.index("T0101"):g.index("T0202")]
    w = [x for x in _lvl(p, "warn") if x.startswith("导套：T1")]
    assert len(w) == 1 and "最多 23.20 mm" in w[0], _lvl(p, "warn")
    assert not any("导套" in e for e in _lvl(p, "error"))
    record_verdict(("走心机：车过的外圆退回导套的长度与手算一致", "Swiss: turned-diameter re-entry into guide bushing matches hand calculation"),
                   "warn", "warn")


def test_no_guide_bushing_no_reentry_warning(tmp_path, monkeypatch):
    _machine(tmp_path, monkeypatch, "EX-SWISS", guide_bushing=False)
    p = _run(PART)[0]
    assert not any(x.startswith("导套：") for x in _lvl(p, "warn"))


def test_stroke_too_short_blocks_program(tmp_path, monkeypatch):
    """行程手算：刀相对工件的 Z 终点最低是粗车的 Z−22.2（见上一题），最高是送料终点 Z3（端面余量 1 + 刀宽 2）→ 主轴箱要走 25.2 mm；
    行程改成 20 mm → 报错误、不出程序"""
    _post(tmp_path, monkeypatch)
    _machine(tmp_path, monkeypatch, "EX-SWISS", z_stroke_mm=20.0)
    p = _run({**PART, "post": "sw"})[0]
    e = [x for x in _lvl(p, "error") if x.startswith("走心机主轴箱行程不够")]
    assert len(e) == 1 and "Z-22.200 ~ Z3.000" in e[0] and "要走 25.200 mm" in e[0], _lvl(p, "error")
    assert p["release"] is None
    record_verdict(("走心机：主轴箱行程不够报错误、不出程序", "Swiss: headstock stroke too short is an error, no program"), "error", "error")


def test_missing_collet_lines_named(tmp_path, monkeypatch):
    _post(tmp_path, monkeypatch, swiss={"collet_open": ["M207"]})
    p = _run({**PART, "post": "sw"})[0]
    assert p["release"] is None and any("swiss 没写 collet_close" in e for e in _lvl(p, "error")), _lvl(p, "error")
    _post(tmp_path, monkeypatch, swiss=False)
    p = _run({**PART, "post": "sw"})[0]
    assert p["release"] is None and any("swiss 没写 collet_open、collet_close" in e for e in _lvl(p, "error"))


def test_needs_parting():
    r = cam.run({k: v for k, v in PART.items() if k != "parting"})
    assert r["status"] != "ok" and any("要切断" in m for m in r["messages"]), r["messages"]


def test_collet_codes_pass_code_table(tmp_path, monkeypatch):
    """手册代码表（ADR-0125）里没有机床厂的夹头 M 代码：配置 swiss 里写的照认，程序照出"""
    base = json.loads((MACHINES.parent / "posts" / "mitsubishi-m800-lathe.json").read_text(encoding="utf-8"))
    codes = base["dialect"]["codes"]
    assert "207" not in [str(x).lstrip("0") for x in codes["m"]]
    _post(tmp_path, monkeypatch, base["family"], extra={k: v for k, v in base.items() if k not in ("format", "id", "name", "family", "kinds", "source")})
    p = _run({**PART, "post": "sw"})[0]
    assert p["release"] is not None and "M207" in p["release"]["text"], _lvl(p, "error")


def test_other_family_refused(tmp_path, monkeypatch):
    _post(tmp_path, monkeypatch, "fagor")
    p = _run({**PART, "post": "sw"})[0]
    assert p["release"] is None and any("送料段只做了" in e for e in _lvl(p, "error")), _lvl(p, "error")


def test_twin_swiss_feed_after_sub_retract(tmp_path, monkeypatch):
    """双主轴走心机（EX-MT-TS 加 swiss）：送料段在副主轴退回、停同步之后、切到副主轴之前；回读一致"""
    _machine(tmp_path, monkeypatch, "EX-MT-TS", guide_bushing=True, z_stroke_mm=400.0, gb_gap_mm=1.0)
    _post(tmp_path, monkeypatch, extra={"twin": TWIN})
    p = _run({**PART_TS, "post": "sw"})
    assert p[0]["release"] is not None, _lvl(p[0], "error")
    t = p[0]["release"]["text"]
    assert t.index("M211") < t.index("SWISS BAR FEED") < t.index("G14"), t
    assert _feed_block(t)[1:5] == ["G00 X25.0", "M207", "G00 Z4.0", "M206"]   # 挡块 Ø50 / 2；后退到端面余量 1 + 刀宽 3
    record_verdict(("走心机：双主轴送料段在副主轴退回之后", "Swiss: twin-spindle bar feed after sub-spindle retract"), "pass", "pass")


def test_strip_swiss_only_marked_block():
    text = "G00 X1.0\n(SWISS BAR FEED)\nG00 X5.0\nM207\n(SWISS BAR FEED END)\nM30"
    assert postproc.strip_swiss(text) == "G00 X1.0\nM30"


def test_example_machine_listed():
    from analysis.cam import machines as M
    assert M.model("EX-SWISS")["swiss"] == {"guide_bushing": True, "z_stroke_mm": 200.0, "gb_gap_mm": 1.0}


def test_channels_swiss_feed_before_wait(tmp_path, monkeypatch):
    """两个刀架的走心机（EX-MT-TT 加 swiss）：送料段在通道 1 副主轴退回之后、第二个等待点之前；通道 2 没有送料段；回读一致"""
    from tests.test_cam_channels_c4c import CH
    _machine(tmp_path, monkeypatch, "EX-MT-TT", guide_bushing=True, z_stroke_mm=400.0, gb_gap_mm=1.0)
    _post(tmp_path, monkeypatch, extra={"twin": TWIN, "channels": CH["fanuc"]})
    p = _run({**PART_TS, "machine": "EX-MT-TT", "post": "sw"})
    assert p[0]["release"] is not None and p[1]["release"] is not None, _lvl(p[0], "error")
    t1, t2 = p[0]["release"]["text"], p[1]["release"]["text"]
    assert t1.index("M211") < t1.index("SWISS BAR FEED") < t1.index("M101"), t1
    assert "SWISS" not in t2
