"""M49 P1 包 J（小错，第一批）：示例刀具库的 Kienzle 行名（书 4 章⑦）、G68.2 欧拉角小角精度（17 章⑤）、
“缺省教学示意值”误报（32 章⑧、33 章⑤）、只给 profile 的内孔（7 章⑥）。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

from analysis import cam
from analysis.cam import power, tilt
from analysis.cam import tools as TL

ROOT = Path(__file__).resolve().parents[1]


def test_every_kienzle_key_in_tool_libraries_exists():
    """书 4 章⑦：刀具库里写的 kienzle 都要在 kienzle.yaml 里查得到（示例库原来写 C45，表里只有 C45E）"""
    libs = [ROOT / "analysis/cam/tools_example.json", *sorted((ROOT / "tests/fixtures/cam-tool/valid").glob("*.json"))]
    seen = 0
    for p in libs:
        for t in json.loads(p.read_text(encoding="utf-8")).get("tools", []):
            for c in t.get("cutting") or []:
                if c.get("kienzle"):
                    seen += 1
                    assert power.row(c["kienzle"]) is not None, (p.name, t["id"], c["kienzle"])
    assert seen and TL.load()


@pytest.mark.parametrize("j_deg", [1e-6, 1e-3, 30.0])
def test_euler_zxz_small_angle_round_trip(j_deg):
    """书 17 章⑤：J 用 atan2 求，J = 1e-6° 时往返也到舍入级（arccos 时约 1e-8）"""
    i, k = math.radians(25.0), math.radians(-40.0)
    j = math.radians(j_deg)

    def rz(a):
        return np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])

    def rx(a):
        return np.array([[1, 0, 0], [0, math.cos(a), -math.sin(a)], [0, math.sin(a), math.cos(a)]])

    R = rz(i) @ rx(j) @ rz(k)
    _i, jj, _k = tilt.euler_zxz(R)
    assert jj == pytest.approx(j_deg, rel=1e-6)                     # arccos 时 J = 1e-6° 读成 0


def test_default_cut_message_only_when_defaults_used():
    """书 32 章⑧、33 章⑤：铣削参数写在各特征的 cut 里时不再报“缺省教学示意值”"""
    feats = [{"type": "pocket", "rect": [20, 15, 60, 45], "corner_r": 6, "depth": 5,
              "cut": {"vc": 120.0, "fz": 0.05, "z": 4, "ap_d": 0.5, "stepover": 0.4}}]
    r = cam.run({"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 80, 60]}, "features": feats})
    assert not any("教学示意值" in m for m in r["messages"])
    r = cam.run({"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 80, 60]}, "features": [{k: v for k, v in feats[0].items() if k != "cut"}]})
    assert any("教学示意值" in m for m in r["messages"])


def test_bore_given_only_as_profile():
    """书 7 章⑥：内孔只给 profile（带锥面、倒角）不给 segments，不再抛 KeyError"""
    setup = {"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60]], "chamfer_mm": 1,
             "bore": {"profile": [[0, 16], [-20, 16], [-20, 12], [-35, 12]], "drill_d": 10},
             "machine_sim": {"tools": {str(i): {"tool": "TR-CNMG"} for i in range(1, 7)}}}
    r = cam.run(setup)
    assert r["status"] == "ok", r["messages"]


def test_w_insert_angles():
    """书 5 章⑥：W 形（三边形 80°）刀片配 L 形刀杆（95°）：副偏角 180 − 95 − 80 = 5°（原来缺 W，配不到角度）"""
    from analysis.cam import holders as H

    assert H.turn_angles("PWLNR2525M08", "WNMG080408") == pytest.approx((95.0, 5.0))
