"""问渠CAM 刚性攻丝整段模板（ADR-0143）：配置里 dialect.tap 写一个攻丝孔的整段写法，后处理按孔的原数据填，回读换回 FANUC 的
M29 S / G98 G84 … F（每分）/ G80 再与仿真比。"""

from __future__ import annotations

from analysis import cam
from analysis.cam import postcfg, postproc
from tests import test_cam_post_q5 as Q5
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record_verdict

SRC = [{"item": "tap", "doc": "测试", "version": "测试", "section": "测试"}]


def _run(post):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": post})
    return r["data"]["programs"][0]


def test_unknown_placeholder_in_tap_template_is_rejected(posts_dir):  # noqa: F811
    """模板里写了不认识的占位符（{q}）：配置不列出，problems() 点名 dialect.tap"""
    posts_dir("t-bad", kinds=("mill",), dialect={"tap": ["G84 X{x} Y{y} Z{z} R{r} F{q}"], "sources": SRC})
    assert "t-bad" not in postproc.posts() and any("dialect.tap" in p and "q" in p for p in postcfg.problems())
    record_verdict(("攻丝模板：写了不认识的占位符，配置不列出、点名哪一项", "tap template: an unknown placeholder rejects the config and names the item"),
                   "error", "error")


def test_tap_template_round_trip_keeps_line_numbers(posts_dir):  # noqa: F811
    """自定义模板（一行 G84 带螺距、前后各一行）：程序能出，回读换回 FANUC 三行，F = 螺距 × 转速；带原程序行号回读时，
    G84、G80 各自记回模板里对应的那一行（程序对比用）"""
    tpl = ["G95", "G98 G84 X{x} Y{y} Z{z} R{r} F{p} S{s}", "G80", "G94"]
    posts_dir("t-tap", kinds=("mill",), dialect={"tap": tpl, "sources": SRC})
    p = _run("t-tap")
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    text = p["release"]["text"]
    lines = text.split("\n")
    k = next(i for i, ln in enumerate(lines, 1) if " G84 " in ln)
    back = postproc.to_fanuc(text, "t-tap", False, tags=True).split("\n")
    g84 = next(ln for ln in back if "G98 G84" in ln)
    g80 = next(ln for ln in back if ln.startswith("G80") and "#L" in ln)
    assert "F600" in g84 and g84.endswith(postproc.tag(k)) and g80.endswith(postproc.tag(k + 1))
    assert any(ln.startswith("M29 S400") and ln.endswith(postproc.tag(k - 1)) for ln in back)
    record_verdict(("攻丝模板：整段写法回读换回 FANUC 三行，行号对得上", "tap template: the block reads back as the three FANUC lines with matching line numbers"),
                   "pass", "pass")
