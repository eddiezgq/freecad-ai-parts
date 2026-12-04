"""M49 P1 包 K3：车刀几何（书 5 章①②、9 章①②、24 章①、8 章③⑤）——粗车刀往中心车端面查主偏角；H 形刀杆 107.5°；
切槽刀宽、刀片圆角按刀具库，排刀按平直段、槽底两角 R rε；B 轴主偏角符号按机床运动链；检查程序查螺纹乱扣；锥螺纹出正式程序回归。"""

from __future__ import annotations

import copy
import itertools
import math

import pytest

from analysis import cam
from analysis.cam import holders as H
from analysis.cam import machines, millturn, sim
from analysis.cam import paths as P
from tests.verification import record, record_verdict


def test_holder_style_h_is_107_5_and_i_not_iso():
    """ISO 5608：H 形 107.5°（原来写 100°）；I 不是 ISO 5608 的字母，查不到 → 未知（不再按 76.5° 判）"""
    k, k2 = H.turn_angles("PTHNR 2525 M 16", "TNMG160408")
    assert (k, k2) == (107.5, 12.5)
    assert "I" not in H.KAPPA_DEG and H.turn_angles("PTINR 2525 M 16", "TNMG160408") is None


def _face_checks(monkeypatch, code, ins, face=True):
    monkeypatch.setattr(cam, "_lib_tools", lambda _s: {1: {"holder": {"iso5608": code}, "insert": {"iso": ins}}})
    sc = {"tgt": [(0.0, 30.0), (-40.0, 30.0)]}
    return cam.insert_angle_checks({}, sc, face=face)


def test_rough_tool_facing_needs_kappa_90(monkeypatch):
    """书 5 章①：75° 的 PSBNR 当粗车刀往中心车端面，主切削刃在刀尖后面切进端面 15°——报错误；95° 的 PCLNR 不报；不车端面不查"""
    err = [c["text"] for c in _face_checks(monkeypatch, "PSBNR 2525 M 12", "SNMG120408") if c["level"] == "error"]
    assert len(err) == 1 and "主偏角 75° 小于 90°" in err[0] and "切进端面 15°" in err[0]
    record_verdict(("75° 刀杆往中心车端面必须报出", "a 75° holder facing toward the centre is reported"), "fail", "fail")
    assert not _face_checks(monkeypatch, "PCLNR 2525 M 12", "CNMG120408")
    assert not _face_checks(monkeypatch, "PSBNR 2525 M 12", "SNMG120408", face=False)
    unk = _face_checks(monkeypatch, "XYZ", "CNMG120408")
    assert any(c["level"] == "unknown" and "往中心车端面会不会切进端面没查" in c["text"] for c in unk)


def test_b_axis_kappa_sign_follows_kinematics():
    """书 24 章①：β 正 = 主偏角变大。示例 B 轴车铣中心 B 绕 −Y：机床 B 与 β 同号；把 B 轴方向改成 +Y，符号反过来（原来写死同号）"""
    m = machines.get("EX-MT-B")["model"]
    assert millturn.b_kappa_sign(m) == 1.0
    flip = copy.deepcopy(m)
    next(a for a in flip["axes"] if a["id"] == "B")["direction"] = [0, 1, 0]
    assert millturn.b_kappa_sign(flip) == -1.0
    record_verdict(("B 绕 +Y 的机床主偏角符号反过来", "B about +Y flips the cutting-edge-angle sign"), "pass", "pass")


LT = {"mode": "turn", "machine": "EX-LATHE", "kienzle": "C45E", "segments": [[30, 40], [40, 60], [24, 30]], "chamfer_mm": 1,
      "grooves": [{"z": -27, "width": 10.4, "d": 20}]}


def test_groove_spacing_uses_flat_width_and_corner_radius(monkeypatch):
    """书 9 章①：刀宽 4、刀片圆角 R0.8 切 10.4 宽的槽。按刃宽 80 % 排（原来）两刀之间留脊 0.107 mm；按平直段 2.4 的 80 % 排不留；
    槽底两角车出来是 R0.8（提示，不判残留）"""
    w, rc, span = 4.0, 0.8, 10.4 - 4.0
    n_old = math.ceil(span / (0.8 * w) - 1e-9) + 1
    gap = span / (n_old - 1) - (w - 2 * rc)                          # 两刀平直段之间的空当
    ridge = rc - math.sqrt(rc * rc - (gap / 2) ** 2) if gap > 0 else 0.0
    record(("切槽按刃宽 80 % 排刀两刀之间的脊高", "ridge between grooving plunges spaced at 80 % of the width"), ridge, 0.107, tol=1e-3,
           unit="mm", formula="h = rε − √(rε² − (gap/2)²), gap = step − (w − 2rε)")
    assert ridge == pytest.approx(0.107, abs=1e-3)
    mv = P.turn_groove(-27, 20, 10.4, 30, 0.05, w, corner_r=rc)
    zs = [m["z"] for m in mv if m["t"] == "feed"]
    assert max(a - b for a, b in itertools.pairwise(zs)) <= 0.8 * (w - 2 * rc) + 1e-9
    monkeypatch.setattr(cam, "_lib_tools", lambda _s: {3: {"insert": {"width_mm": w, "nose_radius_mm": rc}}})
    p = cam.run(LT)["data"]["programs"][0]
    texts = [c["text"] for c in p["checks"]]
    assert not [t for t in texts if t.startswith("残留")], texts
    assert "槽底两角车出来是 R0.8 的圆角（切槽刀片圆角）；图纸要清角就换圆角小的刀片" in texts


def test_groove_tool_width_checked_against_library(monkeypatch):
    """书 9 章②：设定刀宽 4、刀具库 T3 刀片宽 3 → 错误；没设定刀宽就用刀片宽；都没有 → 按槽宽一刀，未知"""
    monkeypatch.setattr(cam, "_lib_tools", lambda _s: {3: {"insert": {"width_mm": 3.0}}})
    st = {**LT, "grooves": [{"z": -27, "width": 4, "d": 20, "tool_w": 4}]}
    err = [c["text"] for p in cam.run(st)["data"]["programs"] for c in p["checks"] if c["level"] == "error"]
    assert any("设定的刀宽 4 与 T3 刀片宽 3 不符" in t for t in err), err
    st = {**LT, "grooves": [{"z": -27, "width": 4, "d": 20}]}
    p = cam.run(st)["data"]["programs"][0]
    assert "刀宽 3" in p["gcode"] and not [c for c in p["checks"] if "刀宽" in c["text"] and c["level"] != "ok"]
    monkeypatch.setattr(cam, "_lib_tools", lambda _s: {})
    p = cam.run(st)["data"]["programs"][0]
    assert any(c["level"] == "unknown" and c["text"].startswith("切槽 宽 4：刀宽没写") for c in p["checks"])


def test_check_mode_reports_thread_phase():
    """书 8 章⑤：检查程序里三刀 G32 车 M24×1.5，第三刀起点 Z5.7（差 0.7，不是导程的整数倍）→ 未知（多头就对、单头乱扣）；
    导程改了 → 错误；起点差整倍导程不报"""
    def g(z3, f3):
        return (f"O1\nG97 S500 M3\nG0 X30 Z5\nG32 X23 Z-20 F1.5\nG0 X30\nZ5\nG32 X22.5 Z-20 F1.5\nG0 X30\n"
                f"Z{z3}\nG32 X22 Z-20 F{f3}\nG0 X30\nM30\n")
    def checks(text):
        return sim.thread_phase_checks(sim.parse(text, machines.get("EX-LATHE")))
    c = checks(g(5.7, 1.5))
    assert len(c) == 1 and c[0]["level"] == "unknown" and "差 0.700 mm" in c[0]["text"]
    c = checks(g(5, 2.0))
    assert len(c) == 1 and c[0]["level"] == "error" and "会乱扣" in c[0]["text"]
    assert not checks(g(8, 1.5))
    r = cam.run({"mode": "check", "machine": "EX-LATHE", "gcode": g(5.7, 1.5)})
    assert any("不是导程 1.5 的整数倍" in c["text"] for c in r["data"]["programs"][0]["checks"])


@pytest.mark.parametrize("form,taper", [("iso", 0.0), ("r", 1 / 16), ("npt", 1 / 16)])
@pytest.mark.parametrize("post", ["fanuc", "siemens", "gsk"])
def test_taper_thread_release_for_all_posts(form, taper, post):
    """书 8 章③ 回归：三种牙型 × 三家后处理都出正式程序（G76 的 R 在生成刀路时已按 0.001 舍入，回读与仿真刀路一致）"""
    from assist import cam_process as CP
    from tests.test_cam_card import TURN

    st = copy.deepcopy(CP.draft(TURN, "P")["setup"])
    st["post"] = post
    st["threads"] = [{"z_start": 0, "z_end": -12, "d": 30, "pitch": 1.5, **({"taper": taper, "form": form} if taper else {})}]
    ps = cam.run(st)["data"]["programs"]
    assert all(p["release"] is not None for p in ps), [c["text"] for p in ps for c in p["checks"] if c["level"] == "error"]


def test_b_axis_faces_at_its_own_b_angle():
    """书 5 章① + C4a：EX-MT-B 上 PCLNR（κ 95°）为车下坡转 B −13°（κ 82°），车端面那几步另转到 β = −5°（κ 90°）再车，不切进端面；
    正式程序里两个 B 都有"""
    from tests.test_cam_baxis_c4a import _turn

    p = _turn("EX-MT-B", "TR-CNMG", "fanuc")
    assert p["turn_b_deg"] == {"1": -13.0, "2": -13.0} and p["turn_b_face_deg"] == {"1": -5.0}
    assert not [c for c in p["checks"] if "往中心车端面" in c["text"]]
    assert "G00 B-5.0" in p["release"]["text"] and "G00 B-13.0" in p["release"]["text"]
