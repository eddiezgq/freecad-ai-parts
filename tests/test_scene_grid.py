"""布局场景里的孔系连接（ADR-0164 第 1a 步）：元件贴到孔网上、落在指定孔位和转角；叠放；放不下、孔系不同时拒绝；
存盘再打开照样。不联网、不需要 FreeCAD。数值是测试用的，不是厂商数据。"""

from __future__ import annotations

import pytest

from engine.fixture import elements as E
from freecad_addon.core.geometry import LayoutError
from freecad_addon.core.pose import Pose, quat_axis_angle
from freecad_addon.core.scene import Scene

HS = E.HoleSystem(50.0, 50.0, 12.0, "M12")


def plate():
    return E.element("base_plate", system=HS, length_mm=400, width_mm=400, height_mm=40, material="cast_iron")


def block(h=40.0):
    return E.element("support_block", system=HS, length_mm=100, width_mm=50, height_mm=h)


def near(a, b, tol=1e-6):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def scene_with(*items):
    s = Scene()
    for name, comp, pose in items:
        s.place(name, comp, pose)
    return s


def test_block_lands_on_the_chosen_hole():
    s = scene_with(("plate", plate(), None), ("blk", block(), Pose(translation=(500.0, 0.0, 0.0))))
    r = s.connect("plate.grid_top", "blk.mount", cell=(2, 3))
    assert r["kind"] == "grid" and r["cell"] == [2, 3] and r["moved"] == ["blk"]
    # 孔网第一孔在 (−175, −175, 40)；第 (2, 3) 孔在 (−75, −25, 40)；块的 mount 原点在块坐标 (−25, 0, 0)
    _, origin, axis = s.port_world("blk.mount")
    assert near(origin, (-75.0, -25.0, 40.0)) and near(axis, (0.0, 0.0, -1.0))
    assert near(s.pose("blk").translation, (-50.0, -25.0, 40.0))


def test_roll_turns_the_block_about_the_plate_normal():
    s = scene_with(("plate", plate(), None), ("blk", block(), None))
    s.connect("plate.grid_top", "blk.mount", roll_deg=90, cell=(3, 3))
    # 转 90°：块的长边沿 y；第二个安装位置在第一个的 +y 方向一个孔距
    p = s.pose("blk")
    second = p.apply((25.0, 0.0, 0.0))
    first = p.apply((-25.0, 0.0, 0.0))
    assert near(first, (-25.0, -25.0, 40.0)) and near(second, (-25.0, 25.0, 40.0))


def test_stacking_and_moving_the_grid_side():
    s = scene_with(("plate", plate(), None), ("b1", block(), None), ("b2", block(20.0), None))
    s.connect("plate.grid_top", "b1.mount", cell=(0, 0))
    s.connect("b2.mount", "b1.grid_top", cell=(0, 0))        # b 是孔网一侧：挪 b1 与它连着的 plate
    _, o2, a2 = s.port_world("b2.mount")
    _, og, _ = s.port_world("b1.grid_top")
    _, _, ag = s.port_world("b1.grid_top")
    assert near(o2, og) and near(a2, tuple(-x for x in ag))     # 贴面：位置重合、法向相反
    assert s.group("plate") == {"plate", "b1", "b2"}
    _, op, _ = s.port_world("plate.grid_top")
    _, om, _ = s.port_world("b1.mount")
    assert near(om, op)                                           # b1 仍在孔网第一孔上


def test_refusals():
    s = scene_with(("plate", plate(), None), ("blk", block(), None))
    with pytest.raises(LayoutError, match="转角"):
        s.connect("plate.grid_top", "blk.mount", roll_deg=45)
    with pytest.raises(LayoutError, match="放不下"):
        s.connect("plate.grid_top", "blk.mount", cell=(7, 0))     # 两个位置，第 7 孔后面没有第 8 孔
    other = E.element("support_block", system=E.HoleSystem(50, 50, 16, "M16"), length_mm=100, width_mm=50,
                      height_mm=40)
    s.place("m16", other, None)
    with pytest.raises(LayoutError, match="定位孔直径"):
        s.connect("plate.grid_top", "m16.mount")
    s.place("p2", plate(), None)
    with pytest.raises(LayoutError, match="一个孔网"):
        s.connect("plate.grid_top", "p2.grid_top", cell=(0, 0))


def test_saved_scene_keeps_the_cell_and_reconnects_in_place():
    s = scene_with(("plate", plate(), Pose(quat_axis_angle((0, 0, 1), 30.0), (10.0, 5.0, 0.0))), ("blk", block(), None))
    s.connect("plate.grid_top", "blk.mount", roll_deg=180, cell=(4, 2))
    d = s.to_dict()
    assert d["connections"][0]["cell"] == [4, 2] and d["connections"][0]["roll_deg"] == 180
    s2 = Scene.from_dict(d)
    assert s2.connections[0].cell == (4, 2)
    # 按记录的位置重建：已对上，keep_pose 不挪
    s3 = Scene()
    for item in d["instances"]:
        s3.place(item["instance"], item["component"], Pose.from_dict(item["pose"]))
    r = s3.connect("plate.grid_top", "blk.mount", roll_deg=180, cell=(4, 2), keep_pose=True)
    assert r.get("kept") is True


def test_one_grid_carries_many_elements_without_sharing_holes():
    s = scene_with(("plate", plate(), None), ("b1", block(), None), ("b2", block(), None), ("b3", block(), None))
    s.connect("plate.grid_top", "b1.mount")                   # 第一个空位 (0, 0)：占 (0, 0)、(1, 0)
    r = s.connect("plate.grid_top", "b2.mount")               # 下一个空位
    assert tuple(r["cell"]) not in {(0, 0), (1, 0)}
    assert set(s.holes_used("plate.grid_top")) >= {(0, 0), (1, 0)}
    with pytest.raises(LayoutError, match="已被"):
        s.connect("plate.grid_top", "b3.mount", cell=(1, 0))  # (1, 0) 被 b1 占了


def test_engine_system_accepts_a_shared_grid():
    from engine.system import load_system

    s = scene_with(("plate", plate(), None), ("b1", block(), None), ("b2", block(), None))
    s.connect("plate.grid_top", "b1.mount", cell=(0, 0))
    s.connect("plate.grid_top", "b2.mount", cell=(0, 2))
    comps = {v["component"]["id"]: v["component"] for v in s.instances.values()}
    system = {"id": "t", "requirement": {"output_torque_cont_nm": 1, "output_speed_rpm": 1},
              "components": [{"instance": n, "component": v["component"]["id"]} for n, v in s.instances.items()],
              "connections": [{"a": c.a, "b": c.b} for c in s.connections]}
    load_system(system, comps.get)                              # 孔网接两个元件不报“端口重复连接”
