"""开源整机模板（ADR-0142 第 8 节）：索引、树、导入程序、下载（假的取文件函数，不联网）、模型（MuJoCo）。"""

from __future__ import annotations

import collections
import json
import math

import pytest
import yaml

from freecad_addon.core import template_fetch as F
from ingest import import_templates as IT
from kb import taxonomy, templates
from kb.library import JsonLibrary

LIB = JsonLibrary(templates.ROOT / "data" / "library")


def test_index_loads_and_every_template_has_pinned_source_and_licence():
    doc = templates.load()
    ts = doc["templates"]
    assert len(ts) == 121
    assert len({t["id"] for t in ts}) == 121
    for t in ts:
        s = t["source"]
        assert len(s["commit"]) == 40 and s["license"] in IT.LICENSES and s["repo"].startswith("https://github.com/")
        assert s["catalog_entry"] in IT.TABLE
    # 每类数量与问渠零件库对得上（ADR-0142 第 8 节一）
    by_cat = collections.Counter(t["source"]["catalog_entry"].split("-")[1] for t in ts)
    assert by_cat == {"ARM": 50, "HUM": 22, "LEG": 20, "MAN": 14, "EEF": 12, "MOB": 1, "UAV": 2}
    assert collections.Counter(t["source"]["origin"] for t in ts) == {"menagerie": 67, "robot_descriptions": 54}
    # 验收里点名的三台都能放进文档（Menagerie）
    for tid in ("tpl_b_arm_ur5e", "tpl_b_arm_fr3", "tpl_b_leg_go2"):
        assert templates.placeable(templates.by_id(ts, tid))


def test_unregistered_source_is_refused(tmp_path):
    from kb.sources import SourceRegistry

    doc = templates.load()
    assert templates.check(doc, SourceRegistry.from_dict({"sources": []}))      # 没登记来源：报问题
    assert templates.check(doc) == []


def test_every_template_hangs_on_exactly_one_tree_leaf():
    tree = taxonomy.load()
    ts = templates.templates()
    out = taxonomy.outline(tree, [c for c in LIB.all() if c["category"] != "fixture_element"], ts)
    node = taxonomy.find(out, "templates")
    assert sorted(node.ids) == sorted(t["id"] for t in ts)
    leaves = taxonomy.template_leaves(tree)
    assert {leaf["template_type"] for leaf in leaves} == set(templates.TYPE_NAMES)   # 每个类型都有位置
    cobots = taxonomy.find(out, "arm_cobot")
    assert cobots.category == "robot_template"
    assert "tpl_b_arm_ur5e" in taxonomy.find(out, "arm_cobot/Universal Robots").ids   # 叶节点下按厂商分
    assert taxonomy.find(out, "hands").ids and taxonomy.find(out, "quadruped").ids
    # 零件那边不受影响：未归类仍为 0
    assert taxonomy.find(out, taxonomy.UNCLASSIFIED) is None


def test_two_leaves_with_one_template_type_is_a_tree_error():
    tree = taxonomy.load()
    tree["nodes"].append({"id": "more_cobots", "name": "x", "name_en": "x", "template_type": "arm_cobot"})
    assert any("arm_cobot" in p for p in taxonomy.check(tree))


# ---------------------------------------------------------------- 导入程序

def _entry(cat_dir, eid, origin="menagerie", commit="a" * 40, license_="MIT", engine=None, path=None, cat=None):
    d = cat_dir / eid
    d.mkdir(parents=True)
    src = {"origin": origin, "repo": "https://github.com/x/y", "commit": commit, "license": license_,
           "attribution": "x", "path": path or "m/"}
    e = {"id": eid, "category": cat or eid.split("-")[1], "name": {"zh": "某机器人", "en": "Some robot"},
         "model": {"engine": engine or "menagerie:m/m.xml"}, "source": src}
    (d / "entry.yaml").write_text(yaml.safe_dump(e, allow_unicode=True), encoding="utf-8")


def test_import_builds_index_from_catalog_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(IT, "TABLE", {"B-ARM-UR5E": ("arm_cobot", "Universal Robots"),
                                      "B-LEG-X": ("quadruped", "Somebody")})
    monkeypatch.setattr(IT, "TAG_COMMITS", {("https://github.com/x/y", "v1.0"): "b" * 40})
    _entry(tmp_path, "B-ARM-UR5E")
    _entry(tmp_path, "B-LEG-X", origin="robot_descriptions", commit="v1.0", engine="urdf:a/b.urdf", path="a/b.urdf")
    _entry(tmp_path, "B-SEN-D435I")                                               # 传感器：不收
    _entry(tmp_path, "B-ARM-ROSI", origin="ros_industrial")                       # 别的来源：不收
    index = {"items": [{"id": "B-ARM-UR5E", "kind": "robot", "dof": 6}, {"id": "B-LEG-X", "kind": "robot", "dof": 12}]}
    doc = IT.build(tmp_path, index, "c" * 40)
    ts = {t["source"]["catalog_entry"]: t for t in doc["templates"]}
    assert set(ts) == {"B-ARM-UR5E", "B-LEG-X"}
    assert ts["B-ARM-UR5E"]["source"]["model_path"] == "m/m.xml" and ts["B-ARM-UR5E"]["dof"] == 6
    assert ts["B-LEG-X"]["source"]["commit"] == "b" * 40 and ts["B-LEG-X"]["source"]["model_path"] == "a/b.urdf"
    from kb.validation import errors

    assert errors("robot-template.schema.json", doc) == []


def test_import_refuses_unknown_type_licence_or_unpinned(tmp_path, monkeypatch):
    monkeypatch.setattr(IT, "TABLE", {"B-ARM-A": ("arm_cobot", "V")})
    _entry(tmp_path, "B-ARM-A", license_="GPL-3.0")
    with pytest.raises(IT.ImportError_, match="许可证"):
        IT.build(tmp_path, {"items": [{"id": "B-ARM-A", "kind": "robot", "dof": 6}]}, "c" * 40)
    monkeypatch.setattr(IT, "TABLE", {})
    with pytest.raises(IT.ImportError_, match="对照表"):
        IT.build(tmp_path, {"items": [{"id": "B-ARM-A", "kind": "robot", "dof": 6}]}, "c" * 40)
    monkeypatch.setattr(IT, "TABLE", {"B-ARM-A": ("arm_cobot", "V")})
    with pytest.raises(IT.ImportError_, match="不是提交号"):
        IT._commit({"repo": "https://github.com/x/y", "commit": "main"})


# ---------------------------------------------------------------- 下载（不联网）

MJCF = b"""<mujoco><compiler meshdir="assets" texturedir="tex"/>
<include file="parts.xml"/>
<asset><mesh file="base.stl"/><texture name="t" type="2d" file="wood.png"/></asset>
<worldbody/></mujoco>"""
PARTS = b"""<mujoco><asset><mesh name="arm" file="arm.obj"/></asset></mujoco>"""
TPL = {"id": "tpl_x", "source": {"origin": "menagerie", "repo": "https://github.com/acme/menagerie", "commit": "d" * 40,
                                 "model_path": "acme_arm/arm.xml", "license": "MIT"}}


def _fake(files):
    calls = []

    def fetch(url):
        calls.append(url)
        path = url.split("d" * 40 + "/", 1)[1]
        if path not in files:
            raise OSError("404")
        return files[path]
    return fetch, calls


def test_download_only_the_files_the_model_uses_at_the_pinned_commit(tmp_path):
    files = {"acme_arm/arm.xml": MJCF, "acme_arm/parts.xml": PARTS, "acme_arm/assets/base.stl": b"s",
             "acme_arm/assets/arm.obj": b"o", "acme_arm/tex/wood.png": b"p", "acme_arm/LICENSE": b"MIT",
             "acme_arm/unused.stl": b"x"}
    fetch, calls = _fake(files)
    assert F.cached(TPL, tmp_path) is None
    path = F.download(TPL, fetch, tmp_path)
    assert path.read_bytes() == MJCF and path == F.cached(TPL, tmp_path)
    got = {c.split("d" * 40 + "/", 1)[1] for c in calls}
    assert got == set(files) - {"acme_arm/unused.stl"}                            # 没用到的不下
    assert all(c.startswith("https://raw.githubusercontent.com/acme/menagerie/" + "d" * 40) for c in calls)
    assert (path.parent / "assets" / "arm.obj").read_bytes() == b"o"
    mark = json.loads((path.parent / F.MARK).read_text(encoding="utf-8"))
    assert mark["commit"] == "d" * 40 and mark["license_file"] == "acme_arm/LICENSE"
    calls.clear()
    assert F.download(TPL, fetch, tmp_path) == path and calls == []               # 下过的不再下


def test_download_refuses_urdf_and_files_outside_the_model_folder(tmp_path):
    urdf = {**TPL, "source": {**TPL["source"], "origin": "robot_descriptions"}}
    with pytest.raises(F.FetchError, match="URDF"):
        F.download(urdf, _fake({})[0], tmp_path)
    bad = b'<mujoco><asset><mesh file="../other/x.stl"/></asset></mujoco>'
    with pytest.raises(F.FetchError, match="以外"):
        F.download(TPL, _fake({"acme_arm/arm.xml": bad})[0], tmp_path)
    with pytest.raises(F.FetchError, match="下载 acme_arm/arm.xml 失败"):
        F.download(TPL, _fake({})[0], tmp_path)
    assert F.cached(TPL, tmp_path) is None                                         # 没下完不算下好


# ---------------------------------------------------------------- 模型（MuJoCo 正运动学）

TWO_LINK = """<mujoco><compiler angle="degree"/>
<worldbody>
  <body name="base"><geom type="box" size=".05 .05 .02" rgba="0.2 0.2 0.2 1"/>
    <body name="link1" pos="0 0 0.02">
      <joint name="j1" type="hinge" axis="0 0 1" range="-90 90"/>
      <geom type="capsule" fromto="0 0 0 0.2 0 0" size="0.02"/>
      <body name="link2" pos="0.2 0 0">
        <joint name="j2" type="hinge" axis="0 0 1"/>
        <geom type="cylinder" fromto="0 0 0 0.1 0 0" size="0.015"/>
      </body>
    </body>
  </body>
</worldbody>
<keyframe><key name="home" qpos="0.5 0"/></keyframe>
</mujoco>"""


@pytest.fixture
def two_link(tmp_path):
    pytest.importorskip("mujoco")
    p = tmp_path / "two.xml"
    p.write_text(TWO_LINK, encoding="utf-8")
    from freecad_addon.core.template_model import TemplateModel

    return TemplateModel(p)


def test_model_lists_links_joints_limits_and_rest_pose(two_link):
    m = two_link
    assert [b.name for b in m.bodies] == ["base", "link1", "link2"]
    j1, j2 = m.joints
    assert (j1.name, j1.kind, round(j1.lower), round(j1.upper)) == ("j1", "hinge", -90, 90)
    assert j2.lower is None                                                      # 没写限位
    assert m.angles()["j1"] == pytest.approx(math.degrees(0.5))                  # 初始姿态取关键帧
    assert m.bodies[1].geoms[0].kind == "capsule"


def test_turning_a_joint_moves_the_links_as_mujoco_computes(two_link):
    m = two_link
    m.set({"j1": 0.0, "j2": 0.0})
    p = m.poses()
    assert p[3][0] == pytest.approx((200.0, 0.0, 20.0), abs=1e-6)                # link2 原点：x 200 mm
    m.set({"j1": 90.0})
    p = m.poses()
    assert p[3][0] == pytest.approx((0.0, 200.0, 20.0), abs=1e-6)                # 绕 z 转 90°：到 y 200 mm
    m.set({"j1": 150.0})
    assert m.angles()["j1"] == pytest.approx(90.0)                               # 超限位按限位截
    m.reset()
    assert m.angles()["j1"] == pytest.approx(math.degrees(0.5))
