"""问渠CAM 五轴残料开粗（ADR-0258，对标清单 C7）：斜放毛坯的料顶、跨方向工序之后的料顶（只多不少）、按残料自动定向。
手算基准：长方体在倾斜坐标里的料顶（解析）；从 +X 铣掉一层后的台阶；侧面方腔只有 +X 铣得到。"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from analysis.cam import rest5x as X
from analysis.cam import rough3d as R3
from analysis.cam import tilt
from tests.verification import record, record_verdict

LO, HI = (0.0, 0.0, -20.0), (40.0, 30.0, 0.0)


def _box_top(xp, yp, R, o, lo=LO, hi=HI):
    """解析：程序坐标 (x', y') 这根竖线穿过长方体的最高 z'（穿不过为 -inf）"""
    a = o + R[:, 0] * xp + R[:, 1] * yp
    b = R[:, 2]
    zlo, zhi = -math.inf, math.inf
    for k in range(3):
        if abs(b[k]) < 1e-12:
            if not lo[k] <= a[k] <= hi[k]:
                return -math.inf
            continue
        t0, t1 = (lo[k] - a[k]) / b[k], (hi[k] - a[k]) / b[k]
        zlo, zhi = max(zlo, min(t0, t1)), min(zhi, max(t0, t1))
    return zhi if zhi >= zlo else -math.inf


def test_tilted_stock_top_matches_box():
    """长方体毛坯放进绕 Y 倾斜 30° 的平面坐标：每格料顶不低于解析料顶、最多高出 2 个射线间距加坡度带来的量"""
    s, c = math.sin(math.radians(30)), math.cos(math.radians(30))
    fr = {"origin": [20.0, 15.0, 0.0], "z": [s, 0.0, c]}
    R, o = tilt.matrix(fr), np.asarray(fr["origin"])
    fn = X.stock_top(LO, HI, R, o)
    g = R3.Grid.cover((-15, -10), (15, 10), 0.35)
    T = fn(g)
    xs, ys = g.centers()
    err, n = [], 0
    for i in range(0, g.nx, 7):
        for j in range(0, g.ny, 7):
            ex = _box_top(xs[i], ys[j], R, o)
            if not math.isfinite(ex):
                continue
            n += 1
            assert T[i, j] >= ex - 1e-9, (xs[i], ys[j], T[i, j], ex)
            err.append(T[i, j] - ex)
    slope = math.tan(math.radians(30))
    worst = max(err)
    assert n > 100 and worst <= X.DEXEL_H * (2 + 2 * math.sqrt(2) * slope) + 1e-9
    record_verdict(("斜放毛坯料顶：处处不低于解析料顶、多出不超过 2 个射线间距加坡度量",
                    "Tilted stock top: never below the analytic top, excess within 2 ray spacings plus slope"), "pass", "pass")


def _raster(z, half=40.0, step=4.0):
    """面上来回走刀（程序坐标），刀尖高 z"""
    mv, y, k = [], -half, 0
    mv.append({"t": "rapid", "x": -half, "y": y, "z": 10.0})
    while y <= half + 1e-9:
        xa, xb = (-half, half) if k % 2 == 0 else (half, -half)
        mv += [{"t": "feed", "x": xa, "y": y, "z": z}, {"t": "feed", "x": xb, "y": y, "z": z}]
        y += step
        k += 1
    return mv


def test_cross_direction_step_by_hand():
    """先从 +X 面（倾斜面）铣掉 5 mm（Ø10 平底，刀尖在 x' = −5）：再回到竖直方向看料顶——x < 35 处料顶 0（不低于真实），
    x > 35 处没有料；只多不少"""
    fr = {"origin": [40.0, 15.0, -10.0], "z": [1.0, 0.0, 0.0]}
    R = tilt.matrix(fr)
    fr = {"origin": fr["origin"], "x": [float(v) for v in R[:, 0]], "z": [1.0, 0.0, 0.0]}
    op = {"tool": {"kind": "endmill", "d": 10.0, "L": 40.0}, "moves": _raster(-5.0), "frame": fr}
    fn = X.stock_top(LO, HI, np.eye(3), np.zeros(3), [op])
    g = R3.Grid.cover((0, 0), (40, 30), 0.5)
    T = fn(g)
    xs, _ys = g.centers()
    keep = xs < 35 - 2 * X.DEXEL_H
    gone = xs > 35 + 2 * X.DEXEL_H
    assert (T[keep, 2:-2] >= 0.0).all() and (T[keep, 2:-2] <= 2 * X.DEXEL_H + 1e-9).all()
    assert np.isneginf(T[gone][:, 2:-2]).all()
    step = float(xs[np.where(np.isneginf(T[:, g.ny // 2]) & (xs > 20))[0][0]])
    record(("跨方向料顶：+X 面铣掉 5 mm 后竖直方向看到的台阶位置", "Cross-direction stock top: step seen from +Z after 5 mm off +X"),
           step, 35.0, tol=2.5 * X.DEXEL_H, rel=False, unit="mm", formula="x = 40 − 5")


def test_segments_ignore_rapids_and_arcs():
    """会切料的段：进给与钻孔（R 平面到孔底）；快速移动、圆弧不算"""
    mv = [{"t": "rapid", "x": 0, "y": 0, "z": 5}, {"t": "feed", "x": 0, "y": 0, "z": -1}, {"t": "arc", "x": 5, "y": 0, "z": -1},
          {"t": "feed", "x": 10, "y": 0, "z": -1}, {"t": "rapid", "x": 10, "y": 0, "z": 5},
          {"t": "drill", "x": 3, "y": 3, "z": -8, "r": 1.0, "safe": 5.0}]
    s = X.segments(mv)
    assert s.tolist() == [[[0, 0, 5], [0, 0, -1]], [[5, 0, -1], [10, 0, -1]], [[3, 3, 1], [3, 3, -8]]]


POCKET = ((25.0, 10.0, -15.0), (40.0, 20.0, -5.0))


def _part_with_side_pocket():
    """40 × 30 × 20 的块（Z −20 ~ 0），+X 面开一个 15 × 10 × 10 的侧面方腔（x 25 ~ 40，y 10 ~ 20，z −15 ~ −5）：用不重叠的长方体拼"""
    boxes = [((0, 0, -20), (25, 30, 0)), ((25, 0, -20), (40, 10, 0)), ((25, 20, -20), (40, 30, 0)),
             ((25, 10, -20), (40, 20, -15)), ((25, 10, -5), (40, 20, 0))]
    return np.concatenate([X.box_triangles(a, b) for a, b in boxes])


def test_auto_direction_side_pocket():
    """侧面方腔：顶面往下铣不到，按残料自动定向只选 +X，几乎全部残料点都铣得到"""
    tri = _part_with_side_pocket()
    P = X.leftover_points(LO, HI, tri, [], gap=0.6)
    (lo, hi) = POCKET
    inside = ((P >= np.array(lo) - 1e-9) & (P <= np.array(hi) + 1e-9)).all(1)
    assert len(P) > 500 and inside.all()
    spec = {"kind": "endmill", "d": 6.0}
    r = X.directions(P, tri, spec, 0.3, reachable=lambda k: k != (0.0, 0.0, -1.0), skip=[(0, 0, 1)], gap=0.6)
    assert [d["z"] for d in r["dirs"]] == [[1.0, 0.0, 0.0]]
    assert r["left"] <= X.COVER_STOP * r["total"]
    assert not X.reachable_mask(P, tri, (0, 0, 1), spec, 0.3).any()
    record_verdict(("按残料自动定向：侧面方腔只选 +X，顶面方向一个点都铣不到", "Auto orientation: side pocket picks +X only, none reachable from top"),
                   "pass", "pass")


def test_auto_direction_unreachable_side():
    """+X 方向机床够不着：不选方向，残料全部留着报出来"""
    tri = _part_with_side_pocket()
    P = X.leftover_points(LO, HI, tri, [], gap=0.6)
    r = X.directions(P, tri, {"kind": "endmill", "d": 6.0}, 0.3, reachable=lambda k: k != (1.0, 0.0, 0.0), gap=0.6)
    assert r["dirs"] == [] and r["left"] == r["total"]


def test_plan_with_stock_top_tilted_box():
    """rough3d.plan 按料顶判有没有料：料顶低于某层的地方这一层不铣"""
    tri = X.box_triangles((0, 0, -10), (20, 20, -5))
    fn = lambda g: np.where(g.centers()[0][:, None] < 10, 0.0, -3.0) * np.ones((1, g.ny))
    pl = R3.plan(tri, (0, 0, -10), (20, 20, 0), {"kind": "endmill", "d": 4.0}, stepdown=1.0, radial=0.3, tol=0.2,
                 flat_detect=False, stock_top=fn)
    zs = [L["z"] for L in pl["levels"]]
    xs, _ = pl["grid"].centers()
    top_lv = pl["levels"][0]
    assert zs[0] < 0 and not top_lv["to_cut"][xs > 12].any()


# ---------------------------------------------------------------- FreeCAD：顶面三维开粗 → 按残料建装夹 → +X 残料开粗 → 出程序
PK = (15.0, 20.0, 14.0)          # 侧面方腔：沿 X 深 15、Y 宽 20、Z 高 14（+X 面开口，x 35 ~ 50，y 10 ~ 30，z 8 ~ 22）
ALLOW, R_T = 0.3, 3.0            # 余量、Ø6 平底刀半径


@pytest.mark.freecad
def test_rest_setups_side_pocket_program():
    """50 × 40 × 30 的块、毛坯高出 2 mm：顶面三维开粗（Ø6）只铣掉顶上一层；按残料建装夹选出 +X（EX-5AX-AC 够得着），
    +X 装夹里三维残料开粗铣方腔；出 G68.2 程序，不过切。手算去除体积：顶层 50 × 40 × (2 − 0.3)；方腔各面留 0.3
    （区域按格子取，墙面最多多留一个余量）、四个竖角留刀具圆角 R²(1 − π/4)"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as P

    doc = App.newDocument("c7rest")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = Part.makeBox(50, 40, 30).cut(Part.makeBox(*PK, App.Vector(35, 10, 8)))
        doc.recompute()
        cmd = P.RestSetupsCommand()
        with pytest.raises(CO.CamObjError, match="先给这个零件建铣削作业"):
            cmd.run(m)
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        job.StockTop = 2.0
        with pytest.raises(CO.CamObjError, match="先加一道三维开粗"):
            cmd.run(m)
        op = CO.new_op(CO.setups(job)[0], "rough3d", tool_id="EM6", tool_n=1, vc=120, feed=0.04, ap=2.0, stepover=0.3)
        CO.regenerate(op)
        r = cmd.run(m)
        assert [json.loads(s.Frame)["z"] for s in r["setups"]] == [[1.0, 0.0, 0.0]] and r["left"] <= X.COVER_STOP * r["total"]
        assert len(r["ops"]) == 1 and r["ops"][0].OpKind == "rest3d" and r["ops"][0].ToolId == "EM6"
        again = CO.rest_setups(job)                    # 再按一次：+X 已有装夹和同一把刀的残料开粗，不重复加
        assert again["setups"] == [] and again["ops"] == [] and len(CO.setups(job)) == 2
        rest = r["ops"][0]
        CO.regenerate(rest)
        mv = json.loads(rest.Moves)
        F = np.array([[x["x"], x["y"], x["z"]] for x in mv if x["t"] == "feed"])
        assert F[:, 2].min() == pytest.approx(-(PK[0] - ALLOW), abs=1e-6)          # 铣到方腔底留 0.3
        assert np.abs(F[:, 0]).max() < PK[1] / 2 and np.abs(F[:, 1]).max() < PK[2] / 2   # 只在方腔里走刀，不去刮顶面留的余量层
        for o in (op, rest):
            CO.confirm(o)
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
        assert p["release"]["text"].count("G68.2") == 1
        assert not any("过切" in c["text"] for c in p["checks"] if c["level"] == "error")
        from analysis.cam import dexel as DX

        dx = DX.Dexel.box((0, 0, -30), (50, 40, 2), 0.25)             # 每道工序去掉多少：工件坐标里按各自刀轴减（0.25 mm 射线）
        got = []
        for o in CO._done_ops(job, [op, rest]):
            Rp, orig = X.frame_of(o["frame"])
            seg = X.segments(o["moves"])
            v0 = dx.volume()
            dx.cut_union(DX.Tool.from_spec(o["tool"]), seg[:, 0] @ Rp.T + orig, seg[:, 1] @ Rp.T + orig, Rp[:, 2])
            got.append(v0 - dx.volume())

        def pocket(a):                                                # 方腔里铣掉的：各面留 a、四个竖角留刀具圆角
            return ((PK[1] - 2 * a) * (PK[2] - 2 * a) - 4 * R_T ** 2 * (1 - math.pi / 4)) * (PK[0] - ALLOW)

        assert got[0] == pytest.approx(50 * 40 * (2.0 - ALLOW), rel=0.03)
        assert pocket(2 * ALLOW) <= got[1] <= pocket(ALLOW) * 1.01      # 墙面按格子取区域，多留不超过一个余量
        record(("五轴残料开粗：+X 方向铣侧面方腔的去除体积", "5-axis rest roughing: removed volume of the side pocket from +X"), got[1], pocket(ALLOW),
               tol=0.08, unit="mm³", formula="((20 − 2a)(14 − 2a) − 4R²(1 − π/4))·(15 − 0.3)，a = 0.3（墙面最多多留 0.3）")
    finally:
        App.closeDocument(doc.Name)


def test_union_cut_in_batches_same_result(monkeypatch):
    """倾斜刀轴的并集减料分批算（内存有上限）与一次算逐射线相同（差在浮点舍入 1e-9 以内）"""
    from analysis.cam import dexel as DX

    rng = np.random.default_rng(3)
    A = rng.uniform([2, 2, -6], [28, 18, -1], (40, 3))
    B = A + rng.uniform(-6, 6, (40, 3)) * [1, 1, 0.2]
    tool = DX.Tool.from_spec({"kind": "bullnose", "d": 6.0, "corner_r": 1.0, "L": 12.0})
    w = (0.3, -0.2, 0.93)
    one = DX.Dexel.box((0, 0, -10), (30, 20, 0), 0.5)
    one.cut_union(tool, A, B, w)
    monkeypatch.setattr(DX, "PLAN_PAIRS", 3000)
    many = DX.Dexel.box((0, 0, -10), (30, 20, 0), 0.5)
    assert len(many.batches(A, B - A, *DX._bbox_many(tool, A, DX._unit(w)), 2, many.h)) > 5
    many.cut_union(tool, A, B, w)
    for k in range(3):
        np.testing.assert_allclose(one.S[k], many.S[k], rtol=0, atol=1e-9)
        np.testing.assert_allclose(one.E[k], many.E[k], rtol=0, atol=1e-9)
