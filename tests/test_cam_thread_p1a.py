"""M49 P1 包 A：螺纹（书 8 章①②④⑦⑧、12 章⑤）——牙深收刀尖圆弧并落到公差带中间、内锥方向、多头起刀空间、
内螺纹最小孔径分牙型、最小切深与 G76 的 Δd 取整、螺纹铣刀心半径。"""

from __future__ import annotations

import json
import math

import pytest

from analysis import cam
from analysis.cam import machines
from analysis.cam import paths as P
from analysis.cam import sim as S
from analysis.cam import threads as TH
from analysis.cam import tools as TL
from tests.verification import record

LATHE = machines.get("EX-LATHE")
LIB_PATH = TL.BUILTIN / "tungaloy.json"
BY_ID = {t["id"]: t for t in json.loads(LIB_PATH.read_text(encoding="utf-8"))["tools"]}
H15 = math.sqrt(3) / 2 * 1.5
D2_24 = 24 - 0.75 * H15                                                  # M24×1.5 基本中径 23.026


def _threads(p):
    return [m for m in S.parse(p["gcode"], LATHE)["moves"] if m["t"] == "thread"]


def test_iso965_against_published_table():
    """ISO 965-1：M24×1.5 6g es −32 μm、Td2 150 μm；6H TD2 200 μm；M10×1.5 6H 以公开表 180 μm 为准（公式圆整 170）"""
    assert TH.iso965(24, 1.5, "6g") == {"es": -0.032, "Td2": 0.15}
    assert TH.iso965(24, 1.5, "6H") == {"EI": 0.0, "TD2": 0.2}
    assert TH.iso965(10, 1.5, "6H")["TD2"] == 0.18
    with pytest.raises(P.CamError, match="看不懂"):
        TH.iso965(24, 1.5, "g")
    with pytest.raises(P.CamError, match="外螺纹用小写"):
        TH.cut_depth(24, 1.5, nose_r=0.19, cls="6H")


def test_cut_depth_lands_pitch_diameter_mid_band():
    """书 8 章①：切深 = 尖顶点深（外 7H/8、内 3H/4）− e（60° 时 e = r）+ 落到公差带中间。
    M24×1.5 配 16ER15ISO（r 0.19）中径 = 6g 带中值 22.919；内螺纹配 16IR15ISO（r 0.11）= 6H 带中值 23.126"""
    r_e = BY_ID["TG-16ER15ISO"]["insert"]["nose_radius_mm"]
    ext = TH.cut_depth(24, 1.5, nose_r=r_e)
    d2 = D2_24 - 2 * (ext["depth"] - (0.875 * H15 - r_e))                # 多切 δ（半径）→ 中径小 2δ
    mid = D2_24 - 0.032 - 0.150 / 2
    record(("外螺纹中径（M24×1.5，16ER15ISO r0.19，6g 带中值）", "external pitch diameter (M24×1.5, r0.19, 6g mid)"), d2, mid,
           tol=1e-6, rel=False, unit="mm", formula="切深 = 7H/8 − r + (|es| + Td2/2)/2")
    assert d2 == pytest.approx(mid, abs=1e-9) and ext["cls"] == "6g"
    r_i = BY_ID["TG-16IR15ISO"]["insert"]["nose_radius_mm"]
    inn = TH.cut_depth(24, 1.5, internal=True, nose_r=r_i)
    D2 = D2_24 + 2 * (inn["depth"] - (0.75 * H15 - r_i))
    record(("内螺纹中径（M24×1.5，16IR15ISO r0.11，6H 带中值）", "internal pitch diameter (M24×1.5, r0.11, 6H mid)"), D2,
           D2_24 + 0.1, tol=1e-6, rel=False, unit="mm", formula="切深 = 3H/4 − r + (EI + TD2/2)/2")
    assert D2 == pytest.approx(D2_24 + 0.1, abs=1e-9)
    # R 系列（55°）配标准牙底圆弧 0.137329P：切深就是标准牙高 0.640327P；不给刀尖圆弧 → 标准牙深、basis standard
    assert TH.cut_depth(20.955, 1.814, form="r", nose_r=0.137329 * 1.814)["depth"] == pytest.approx(0.640327 * 1.814, abs=1e-5)
    assert TH.cut_depth(24, 1.5) == {"depth": P.ISO_D3 * 1.5 / 2, "basis": "standard"}


def test_run_uses_insert_radius_or_reports_unknown():
    """整机流程：配了刀片 → 最后一刀直径 24 − 2·切深；没配 → 标准牙底 d3，检查清单报未知"""
    st = {"mode": "turn", "machine": "EX-LATHE", "segments": [[40, 60], [24, 30]], "chamfer_mm": 1,
          "threads": [{"z_start": 0, "z_end": -26, "d": 24, "pitch": 1.5}]}
    r0 = cam.run(st)
    p0 = r0["data"]["programs"][0]
    assert min(m["b"][0] for m in _threads(p0)) == pytest.approx(24 - P.ISO_D3 * 1.5, abs=2e-3)
    assert any(c["level"] == "unknown" and "刀尖圆弧不知道" in c["text"] for c in p0["checks"])
    st1 = {**st, "machine_sim": {"tool_library": str(LIB_PATH), "tools": {"4": {"tool": "TG-16ER15ISO"}}}}
    p1 = cam.run(st1)["data"]["programs"][0]
    want = 24 - 2 * TH.cut_depth(24, 1.5, nose_r=0.19)["depth"]
    assert min(m["b"][0] for m in _threads(p1)) == pytest.approx(want, abs=2e-3)
    assert not any("刀尖圆弧不知道" in c["text"] for c in p1["checks"])


def test_internal_taper_gets_smaller_inward():
    """书 8 章②：Rc1/2 内锥螺纹（锥度照样写 1:16）孔口大、往里变小——每一刀终点直径 = 起点直径 − (z 起 − z 止)/16"""
    d, pch = 20.955, 1.814
    minor = d - 2 * 0.640327 * pch
    st = {"mode": "turn", "machine": "EX-LATHE", "segments": [[40, 60], [40, 30]], "bore": {"segments": [[minor - 0.8, 16]], "drill_d": 14},
          "threads": [{"z_start": 0, "z_end": -12, "d": d, "pitch": pch, "internal": True, "taper": 1 / 16, "form": "r"}]}
    r = cam.run(st)
    assert r["status"] == "ok", r["messages"]
    th = _threads(r["data"]["programs"][0])
    worst = max(abs(m["b"][0] - m["a"][0] + (m["a"][2] - m["b"][2]) / 16) for m in th)
    record(("内锥螺纹 Rc 每刀直径往里变小（与 1:16 之差，最大）", "internal taper Rc: diameter shrinks inward (max dev. from 1:16)"),
           worst, 0.0, tol=1e-3, rel=False, unit="mm", formula="Δd = −ΔL / 16")
    assert worst < 1e-3


def test_multistart_needs_room_for_every_start():
    """书 8 章④：退刀槽 Z−20 ~ Z−26，M30×1.5 从 Z−26 起：单头够；双头要 引入 6 + 1 × 1.5 = 7.5，报“退刀槽右边要到 Z−18.5”；槽右边到 Z−18 就不报"""
    def build(starts, gz, w):
        st = {"mode": "turn", "machine": "EX-LATHE", "segments": [[40, 22], [30, 28], [40, 20]], "grooves": [{"z": gz, "width": w, "d": 27}],
              "threads": [{"z_start": -26, "z_end": -48, "d": 30, "pitch": 1.5, "starts": starts}]}
        ctx = cam.turn_context(st, LATHE)
        sc = next(s for s in ctx["sides"] if s["threads"])
        return cam.turn_build_op(ctx, sc, {"kind": "thread", "i": 0}, cam.turn_default_cut(st, sc, {"kind": "thread", "i": 0}))

    build(1, -20, 6)
    with pytest.raises(cam.SetupError, match="退刀槽右边要到 Z-18.5"):
        build(2, -20, 6)
    build(2, -18, 8)


def test_internal_minor_by_form_and_small_end(tmp_path):
    """书 8 章⑦：内螺纹最小孔径按牙型——Rc1/2 用 d − 2h（h = 0.640327P），锥螺纹取孔里小的一端；ISO 仍是 D − 1.0825P"""
    lib = json.loads(LIB_PATH.read_text(encoding="utf-8"))
    tool = dict(BY_ID["TG-16IR15ISO"], min_bore_mm=18.0)
    lib["tools"] = [tool]
    path = tmp_path / "lib.json"
    path.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    st = {"machine_sim": {"tool_library": str(path), "tools": {"7": {"tool": tool["id"]}}}}
    d, pch = 20.955, 1.814
    small = d - 12 / 16 - 2 * 0.640327 * pch                                # 17.882 < 18：进不去（原来按 D − 1.0825P 算 18.991，放行）
    sc = {"threads": [{"d": d, "pitch": pch, "internal": True, "form": "r", "taper": -1 / 16, "z_start": 0, "z_end": -12}], "bore": None}
    assert any(f"Ø{small:.3f}" in c["text"] for c in cam.inner_tool_checks(st, sc))
    sc["threads"][0]["taper"] = 0.0
    assert not cam.inner_tool_checks(st, sc)                                # 直的 R 内螺纹小径 18.632 ≥ 18
    iso = {"threads": [{"d": 19, "pitch": 1.5, "internal": True}], "bore": None}             # ISO 小径 19 − 1.0825·1.5
    assert any("Ø17.376" in c["text"] for c in cam.inner_tool_checks(st, iso))


@pytest.mark.parametrize("internal", [False, True])
def test_g76_has_same_pass_count_as_g32(internal):
    """书 8 章⑧：G76 的第一刀 Δd 往上取整（原来四舍五入，32 种常用螺距里多种多一刀空刀）——各螺距 G76 与 G32 刀数相同"""
    pitches = [0.35, 0.4, 0.45, 0.5, 0.6, 0.7, 0.75, 0.8, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 3.5]
    for pch in pitches:
        depth = P.thread_depth(pch, internal)
        gp = P.g76_params(depth)
        n76 = len(P.g76_depths(gp["k_um"] / 1000, gp["dd_um"] / 1000, 1, gp["dmin_um"] / 1000))
        assert n76 == len(P.thread_infeeds(depth)), pch


def test_min_infeed_limits_pass_count():
    """书 8 章⑧：P6 外螺纹按 √ 律要上百刀；给最小切深 0.05（刀片样本的值由用户填）后每刀至少 0.05、最后一刀到底，刀数大降；
    G76 的 Q 写 50，回读展开与 G32 刀数一致"""
    depth = P.thread_depth(6.0)
    plain = P.thread_infeeds(depth, spring=0)
    lim = P.thread_infeeds(depth, spring=0, min_step=0.05)
    steps = [b - a for a, b in zip([0.0, *lim], lim, strict=False)]
    assert lim[-1] == pytest.approx(depth) and all(s >= 0.05 - 1e-9 for s in steps[:-1])
    assert len(plain) > 200 and len(lim) < len(plain) / 2
    gp = P.g76_params(depth, min_step=0.05)
    assert gp["dmin_um"] == 50
    assert len(P.g76_depths(gp["k_um"] / 1000, gp["dd_um"] / 1000, 0, 0.05)) == len(lim)


def test_thread_mill_center_radius_compensated():
    """书 12 章⑤：M8×1.25 配 Ø6 单齿螺纹铣刀，刀心不收时中径大 0.0869（占 6H TD2 0.16 的一半以上）；刀心往里收，程序注释写明"""
    cr = TH.mill_center_radius(8.0, 1.25, 6.0)
    record(("螺纹铣中径偏大估计（M8×1.25，Ø6，刀心不收）", "thread milling pitch-diameter growth (M8×1.25, Ø6, uncompensated)"),
           cr["dD2"], 0.0869, tol=0.02, unit="mm", formula="ΔD2 = 2Δ(r2)·cot 30°，Δ 为环形齿沿螺旋线的包络")
    assert cr["dD2"] == pytest.approx(0.0869, rel=0.02) and 0.04 < cr["dr"] < 0.05
    mv = P.mill_thread([(0.0, 0.0, 0.0, -10.0)], 8.0, 1.25, 6.0, 100.0)
    assert any(m["t"] == "comment" and "未计刀具变形" in m["text"] for m in mv)
    assert max(math.hypot(m["x"], m["y"]) for m in mv if m["t"] == "feed") == pytest.approx(cr["rc"], abs=1e-9)
