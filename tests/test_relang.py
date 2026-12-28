"""切换界面语言时窗口里的字跟着换（gui/relang.py）：英文能找回中文原文；没翻过的原样。"""

from assist import i18n


def test_english_finds_its_chinese_source(monkeypatch):
    monkeypatch.setenv("FAP_LANG", "en")
    out = i18n.tr("查找方案")
    assert out != "查找方案" and i18n.original(out) == "查找方案"
    assert i18n.original("SGM7J-04A") == "SGM7J-04A"
    monkeypatch.setenv("FAP_LANG", "zh")
    assert i18n.tr("查找方案") == "查找方案"
