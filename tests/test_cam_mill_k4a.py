"""M49 P1 包 K4a：铣削刀路（书 10 章④、11 章③、36 章④、15 章①）——顺逆铣按仿真逐刀位核对；型腔环切行距封顶 0.70D；
逐环接触角；曲面精铣行距 / 等高步距按坡度取。"""

from __future__ import annotations

import math

import pytest

from analysis import cam
from analysis.cam import paths as P
from analysis.cam import sim
from freecad_addon.fc import cam_doc
from tests.verification import record, record_verdict


def _contour(reverse=False):
    mv = P.mill_contour((0, 0, 60, 40), 5, 5, 10, 5, 600)
    if reverse:                                   # 同一圈反着走：逆铣
        feeds = [m for m in mv if m["t"] == "feed"]
        rev = [dict(m) for m in reversed(feeds)]
        mv = [mv[0], {"t": "rapid", "x": rev[0]["x"], "y": rev[0]["y"], "z": 5}, *rev, {"t": "rapid", "x": rev[-1]["x"], "y": rev[-1]["y"], "z": 5}]
    return mv


def _prog_run(mv, spindle_ccw=False, **op):
    prog = {"number": 1, "title": "t", "ops": [{"tool": {"n": 1, "d": 10.0, "kind": "endmill", "name": "EM10", "flutes": 4},
                                               "spindle": {"rpm": 3000, **({"dir": "ccw"} if spindle_ccw else {})}, "safe": 5.0,
                                               "moves": mv, "title": "外轮廓", **op}]}
    r = cam.run({"mode": "program", "machine": "EX-VMC", "kienzle": "C45E", "program": prog, "stock": {"box": [-5, -5, 65, 45], "height": 20}})
    return r["data"]["programs"][0]


def test_climb_and_conventional_measured():
    """书 10 章④：外轮廓顺时针绕工件（主轴正转）是顺铣；同一圈反着走是逆铣——声明顺铣就报提示"""
    p = _prog_run(_contour(), cut_mode="climb")
    assert not [c for c in p["checks"] if "逆铣" in c["text"]]
    q = _prog_run(_contour(reverse=True), cut_mode="climb")
    w = [c["text"] for c in q["checks"] if "逆铣" in c["text"]]
    assert len(w) == 1 and w[0].startswith("外轮廓：设定顺铣，仿真里 100 % 的刀位是逆铣"), w
    record_verdict(("声明顺铣但刀路逆铣：报出", "declared climb but toolpath is conventional: reported"), "warn", "warn")
    assert not [c for c in _prog_run(_contour(reverse=True), cut_mode="conventional")["checks"] if "顺铣" in c["text"]]


def test_pocket_stepover_capped_no_islands(monkeypatch):
    """书 11 章③：直角转角的环切，相邻两环相距 s，对角线中点离两边刀心 s·√2/2——s 大于 0.707D 留残岛。
    行距 0.9D：原来（不封顶）残留；封顶 0.70D 不留，并提示"""
    smax = math.sqrt(2) / 2
    record(("型腔环切不留残岛的最大行距", "largest ring stepover without islands"), smax, 0.7071, tol=1e-4, unit="D",
           formula="s·√2/2 ≤ R → s ≤ D/√2")
    st = {"mode": "mill", "machine": "EX-VMC", "kienzle": "C45E", "stock": {"box": [0, 0, 60, 40]},
          "features": [{"type": "pocket", "rect": [5, 5, 55, 35], "corner_r": 0, "depth": 5, "cut": {"stepover": 0.9}}]}
    monkeypatch.setattr(P, "POCKET_STEP_MAX", 1.0)
    old = cam.run(st)["data"]["programs"][0]["sim"]["under_cells"]
    monkeypatch.setattr(P, "POCKET_STEP_MAX", 0.70)
    p = cam.run(st)["data"]["programs"][0]
    ref = cam.run({**st, "features": [{**st["features"][0], "cut": {"stepover": 0.5}}]})["data"]["programs"][0]["sim"]["under_cells"]
    assert p["sim"]["under_cells"] == ref < old                  # 封顶后只剩四个直角（R5 刀够不到）的料，和行距 0.5 一样
    assert any(c["text"].startswith("铣型腔（第 1 项）：行距 0.9 倍刀径大于 0.70") for c in p["checks"])


def test_ring_engagement_warns_when_corner_cut_exceeds_step():
    """书 36 章④：工序设定行距 2 mm，仿真里有段切宽 5 mm（超过 1.5 倍）→ 提示写最大值与位置；行距设 4 mm 不报"""
    mv = [{"t": "rapid", "x": -6, "y": 20, "z": 5}, {"t": "feed", "x": -6, "y": 20, "z": -3, "f": 200},
          {"t": "feed", "x": 66, "y": 20, "z": -3, "f": 600}, {"t": "rapid", "x": 66, "y": 20, "z": 5},
          {"t": "rapid", "x": -6, "y": 25, "z": 5}, {"t": "feed", "x": -6, "y": 25, "z": -3, "f": 200},
          {"t": "feed", "x": 66, "y": 25, "z": -3, "f": 600}, {"t": "rapid", "x": 66, "y": 25, "z": 5}]
    p = _prog_run(mv, ae_step=2.0)
    w = [c["text"] for c in p["checks"] if "行距 2.00 mm" in c["text"]]
    assert len(w) == 1 and "切宽超过 1.5 倍，最大 5.0" in w[0], w
    assert not [c for c in _prog_run(mv, ae_step=4.0)["checks"] if "切宽超过 1.5 倍" in c["text"]]


class _V:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z

    def __sub__(self, o):
        return _V(self.x - o.x, self.y - o.y, self.z - o.z)

    def cross(self, o):
        return _V(self.y * o.z - self.z * o.y, self.z * o.x - self.x * o.z, self.x * o.y - self.y * o.x)

    @property
    def Length(self):
        return math.sqrt(self.x ** 2 + self.y ** 2 + self.z ** 2)


class _Shape:
    """一块 60° 斜面 + 一块 20° 斜面（朝上）"""

    def tessellate(self, _tol):
        t60, t20 = math.tan(math.radians(60)), math.tan(math.radians(20))
        v = [_V(0, 0, 0), _V(10, 0, 10 * t60), _V(0, 10, 0), _V(20, 0, 0), _V(30, 0, 10 * t20), _V(20, 10, 0)]
        return v, [(0, 1, 2), (3, 4, 5)]


def test_surface_steps_follow_slope():
    """书 15 章①：目标残留 0.01 mm 按曲面法向。平行精铣行距 s0·cos θ、等高步距 s0·sin θ：
    只平行（最陡 60°）→ s0·cos 60°；只等高（最缓 20° < 45°）→ s0·sin 45° 并说明缓面；两种都有 → 45° 分区"""
    r = 3.0
    s0 = cam_doc.scallop_step(r)
    lo, hi = cam_doc.surface_slopes(_Shape())
    assert lo == pytest.approx(20.0, abs=1e-6) and hi == pytest.approx(60.0, abs=1e-6)
    s, _dz, n = cam_doc.surface_steps(_Shape(), r, True, False)
    assert s == pytest.approx(s0 * 0.5, rel=1e-9) and not n
    # 原来按平面式取 s0：60° 坡上的法向残高 = r − √(r² − (s0/cos60/2)²)
    h_old = r - math.sqrt(r * r - (s0 / math.cos(math.radians(60)) / 2) ** 2)
    record(("60° 坡按平面行距的法向残高", "normal scallop on a 60° slope with the flat-surface stepover"), h_old, 0.0402, tol=5e-4,
           unit="mm", formula="h = r − √(r² − (s0/cos θ/2)²)")
    _s, dz, n = cam_doc.surface_steps(_Shape(), r, False, True)
    assert dz == pytest.approx(s0 * math.sin(math.radians(45)), rel=1e-9) and n and "最缓的面 20°" in n[0]
    s, dz, n = cam_doc.surface_steps(_Shape(), r, True, True)
    assert s == pytest.approx(s0 * math.cos(math.radians(45)), rel=1e-9) and dz == pytest.approx(s0 * math.sin(math.radians(45)), rel=1e-9)
    assert sim is not None
