"""后处理配置窗口的后台（ADR-0150）：复制内置配置去掉验证记录、坏配置拒存、不许用内置编号、存后出现在后处理列表并能出程序、试出、删除。"""

from __future__ import annotations

import json

import pytest

from analysis import cam
from analysis.cam import postcfg, postproc, posttrial


@pytest.fixture()
def posts(tmp_path, monkeypatch):
    monkeypatch.setenv("FAP_POSTS", str(tmp_path / "posts"))
    return tmp_path / "posts"


def test_copy_drops_verification_and_keeps_dialect(posts):
    c = postcfg.copy_post("mitsubishi-m800-mill", "shop-m80", "车间三菱 M80")
    assert c["id"] == "shop-m80" and c["name"] == "车间三菱 M80"
    assert "verified" not in c and "checks" not in c
    assert c["source"].startswith("由 mitsubishi-m800-mill 复制")
    assert c["dialect"]["tap"] == postcfg.configs()["mitsubishi-m800-mill"]["dialect"]["tap"]   # 带出处的写法照抄
    assert not any(k.startswith("_") for k in c)


def test_save_lists_and_releases(posts):
    c = postcfg.copy_post("fanuc", "shop-fanuc", "车间 FANUC")
    c["sequence"] = {"enabled": True, "start": 10, "step": 10}
    c["tool_change"] = {"before": ["G91 G28 Z0", "G90"], "after": [], "optional_stop": True}
    p = postcfg.save_post(c)
    assert p == posts / "shop-fanuc.json"
    assert json.loads(p.read_text(encoding="utf-8"))["sequence"]["enabled"] is True
    assert "shop-fanuc" in postproc.posts()
    res = posttrial.trial("shop-fanuc")
    assert [r["ok"] for r in res] == [True, True], posttrial.trial_text(res)
    mill = next(r for r in res if r["kind"] == "mill")
    assert "N10 " in mill["gcode"] and "M01" in mill["gcode"]
    r = cam.run(posttrial.mill_job("shop-fanuc"))
    assert r["data"]["programs"][0]["release"]["post"] == "车间 FANUC"


def test_bad_config_refused_and_not_written(posts):
    c = postcfg.copy_post("fagor-8065", "shop-fagor", "车间发格")
    c["cycles"] = {"drill": False, "turn": True}             # 发格的固定循环另有一套，还没做（ADR-0126；子程序已做，ADR-0194）
    with pytest.raises(postcfg.PostConfigError, match="固定循环"):
        postcfg.save_post(c)
    c = postcfg.copy_post("fanuc", "shop-x", "x")
    c["tool_change"] = {"before": ["m09 (注释)"]}             # 小写、括号：schema 不收
    with pytest.raises(postcfg.PostConfigError, match="tool_change"):
        postcfg.save_post(c)
    assert not posts.exists() or not list(posts.glob("*.json"))


def test_builtin_id_refused(posts):
    c = postcfg.copy_post("fanuc", "fanuc", "盖掉内置")
    with pytest.raises(postcfg.PostConfigError, match="内置"):
        postcfg.save_post(c)


def test_trial_names_refusal_reason(posts):
    """车间配置删掉攻丝写法与 G84（手册代码表里没有）：试出不出、点名 G84（内置配置 12-09 起都能出攻丝，样本改用车间配置）"""
    c = postcfg.copy_post("knd-fi-mill", "shop-knd-notap", "车间凯恩帝（不攻丝）")
    del c["dialect"]["tap"]
    c["dialect"]["codes"]["g"] = [g for g in c["dialect"]["codes"]["g"] if g != "84"]
    postcfg.save_post(c)
    res = posttrial.trial("shop-knd-notap")
    assert res[0]["ok"] is False and any("G84" in x for x in res[0]["reasons"])
    assert "不出" in posttrial.trial_text(res)


def test_delete_only_own(posts):
    postcfg.save_post(postcfg.copy_post("hnc", "shop-hnc", "车间华中"))
    with pytest.raises(postcfg.PostConfigError):
        postcfg.delete_post("hnc")
    postcfg.delete_post("shop-hnc")
    assert "shop-hnc" not in postcfg.configs()


def test_summary_names_sources_and_missing_sections(posts):
    s = postcfg.summary(postcfg.configs()["mitsubishi-m800-mill"])
    assert "tap：" in s and "IB-1501621" in s
    assert "实机验证：没有" in s and "车铣程序行：没写" in s
