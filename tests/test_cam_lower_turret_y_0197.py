"""ADR-0197：两个刀架的双主轴，背面下刀架的分度 + Y 轴铣——C 再加 180°（同 ADR-0193），Y2 = −(Y2 朝向)·仿真 y。
换算按几何逐点验算；EX-MT-TT 加一根 Y2（朝 +Y、朝 −Y 两种）背面平底槽两条程序都出、回读一致；没有 Y2、Y2 斜装写明不出。"""

from __future__ import annotations

import json
import math

import pytest

from analysis import cam
from analysis.cam import machines as M
from analysis.cam import millturn as MT
from analysis.cam import postproc
from tests.test_cam_channels_c4c import CH, PART
from tests.test_cam_twin_c4b import TWIN
from tests.test_cam_twin_live import BACK_SIM, MILLTURN
from tests.verification import record_verdict


@pytest.mark.parametrize("s", [1, -1])
@pytest.mark.parametrize("dy", [1, -1])
def test_lower_turret_index_y_geometry(s, dy):
    """仿真里（整台机床绕 Z 转 180°、工件不转）工件上一点在 C_仿 时的位置是 p，刀在 (x, y)；真机床上同一点在 C_真 时的位置应是 −p，
    刀在 (−x, −y)，Y2 的指令值 v 按朝向 dy 放回 y_真 = dy·v。副主轴 ISO（s = +1，机床角 = θ + C）、镜像（s = −1，θ − C）"""
    for th, y in ((30.0, 4.0), (200.0, -7.5), (0.0, 0.0), (315.0, 12.0)):
        op = {"interp": {"index": th}, "moves": [{"t": "feed", "x": 20.0, "y": y, "z": -3.0}]}
        (sim_op,) = postproc.sub_live_ops([op], s)                   # 仿真机床上（转过 180°）的副主轴坐标
        (real,) = postproc.lower_live_ops([op], s, 0.0, dy)
        c_sim, c_real = sim_op["interp"]["index"], real["interp"]["index"]
        y_sim, v = sim_op["moves"][0]["y"], real["moves"][0]["y"]
        for rho, phi in ((10.0, 0.0), (7.0, 123.0)):                 # 工件上的点：半径 rho、工件角 phi
            def at(c, phi=phi, rho=rho):
                a = math.radians(phi + c if s == 1 else phi - c)
                return rho * math.cos(a), rho * math.sin(a)
            p_sim, p_real = at(c_sim), at(c_real)
            assert p_real == pytest.approx((-p_sim[0], -p_sim[1]), abs=1e-9)
        assert dy * v == pytest.approx(-y_sim)
        assert real["moves"][0]["x"] == sim_op["moves"][0]["x"]      # X2 是直径，朝 −X，值不变（同 ADR-0193）


def test_lower_turret_index_y_needs_y_axis():
    with pytest.raises(postproc.ReleaseError, match="下刀架没有沿机床 Y 的轴"):
        postproc.lower_live_ops([{"interp": {"index": 30.0}, "moves": [{"t": "feed", "x": 10.0, "y": 1.0, "z": -1.0}]}], 1)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    (d / "tw.json").write_text(json.dumps({"format": "cam-post/1", "id": "tw", "name": "twin", "family": "fanuc", "kinds": ["lathe"],
                                           "source": "测试", "twin": TWIN, "millturn": MILLTURN, "channels": CH["fanuc"]}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path / "machines"))

    def machine(direction):
        m = M.copy_model("EX-MT-TT", "MY-TT", "下刀架带 Y2")
        if direction is not None:
            m["axes"].append({"id": "Y2", "type": "linear", "carrier": "tool", "direction": direction, "min": -50.0, "max": 50.0, "rapid": 10000.0})
            m["channels"][1]["axes"].append("Y2")
        M.save_model(m)
        return "MY-TT"
    return machine


def _slot_volume(r=15.0, r_bot=13.0, w=10.0, L=10.0, c=2.0, n=20000):
    """圆柱面上偏离中心 c 的平底长圆槽（宽 w、圆心距 L，底面离轴 r_bot）去掉的体积：中点法积分"""
    h, s = w / n, 0.0
    for i in range(n):
        u = -w / 2 + (i + 0.5) * h
        dz = math.sqrt(r * r - (c + u) ** 2) - r_bot
        if dz > 0:
            s += dz * (L + 2 * math.sqrt(w * w / 4 - u * u)) * h
    return s


def _back_flat():
    mv = MT.flat_moves({"angle": 90.0, "r_outer": 15.0, "depth": 2.0,
                        "shape": {"type": "slot", "a": [2.0, -8.0], "b": [2.0, -18.0], "width": 10.0}}, 6.0, 2.0, 200.0, 100.0)
    return [{"tool": {"n": 10, "d": 6.0}, "spindle": {"rpm": 3000}, "title": "背面平底槽", "interp": {"index": 90.0}, "moves": mv}]


def _run(machine):
    return cam.run({**PART, "machine": machine, "post": "tw", "back_tools": {**PART["back_tools"], "10": 20},
                    "live_ops": {"left": _back_flat()}, "machine_sim": BACK_SIM})


@pytest.mark.parametrize("dy", [1, -1])
def test_lower_turret_flat_slot_by_y2(env, dy):
    """EX-MT-TT 加 Y2（朝 +Y / −Y）：背面 Ø30 上 90° 方向、偏离中心 2 mm 的宽 10 平底槽，去料与积分值差 < 1%；两条程序都出、回读一致；
    通道 2 程序分度 C90（90 + 180 + 180），槽的 Y 偏置按 Y2 朝向写（朝 +Y 写 Y2.0、朝 −Y 写 Y-2.0）；检查清单提示核对 Y 向"""
    r = _run(env([0, dy, 0]))
    assert r["status"] == "ok", r["messages"]
    right, left = r["data"]["programs"]
    assert left["sim"]["mill_removed_mm3"] == pytest.approx(_slot_volume(), rel=0.01)
    errs = [c["text"] for p in (right, left) for c in p["checks"] if c["level"] == "error"]
    assert not errs, errs
    assert right["release"] is not None and left["release"] is not None
    assert any("ADR-0197" in c["text"] for c in left["checks"])
    t = left["release"]["text"].split("\n")
    i = next(k for k, ln in enumerate(t) if ln == "G19")
    assert t[i - 1] == "G00 C90.0"
    first = next(ln for ln in t[i:] if ln.startswith("G00 X"))
    assert f" Y{2.0 * dy:.1f} " in f" {first} ", first
    if dy == 1:
        zh = "两个刀架：下刀架分度 + Y 轴铣背面平底槽，C 再加 180°、Y 按 Y2 朝向换算，两条程序回读一致，去料与积分值一致"
        en = ("two turrets: lower turret mills a back flat slot by C indexing + Y, C turned another 180 deg and Y by the Y2 direction; "
              "both programs read back, removed volume matches the integral")
        record_verdict((zh, en), "pass", "pass")


def test_lower_turret_without_y2_refused(env):
    """下刀架没有 Y 轴（原样的 EX-MT-TT）：背面分度 + Y 轴铣两条程序都不出，写明；Y2 斜装：作业不算，写明"""
    r = _run(env(None))
    right, left = r["data"]["programs"]
    assert right["release"] is None and left["release"] is None
    assert any("下刀架没有沿机床 Y 的轴" in c["text"] for c in right["checks"])
    r = _run(env([0, 0.8, 0.6]))
    assert r["status"] == "failed" and "斜装" in r["messages"][0]
