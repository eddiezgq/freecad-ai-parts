"""安装包要带开源整机模板索引（0.7.3 WidowX 250 录屏时查出：装好的问渠 CAD 里 kb.templates.load() 找不到 data/templates/robots.json）"""

import json

from freecad_addon import bundle


def test_bundle_carries_the_template_index(tmp_path):
    bundle.build(tmp_path / "b")
    p = tmp_path / "b" / "data" / "templates" / "robots.json"
    assert p.is_file()
    assert any(t["id"] == "tpl_b_arm_wx250s" for t in json.loads(p.read_text(encoding="utf-8"))["templates"])
