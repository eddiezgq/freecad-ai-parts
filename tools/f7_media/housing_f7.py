"""A2 验收：WQ-LS 机壳上件两道示例工序的定位误差（ADR-0164 第 13.2.1 节第 6 条）。纯 Python，不用 FreeCAD。

    python tools/f7_media/housing_f7.py            # 写 examples/f7/wqls_housing_upper_f7.json 和 .md

示例工序只作 A2 验收，B1 定工艺后换成真工序：
- 工序 A（卧式加工中心）：接合面（z = 0）三点支承 + 2×Ø10 H7 一面两销定位，镗两个轴承孔（基准 B）、电机止口、电机法兰面；
- 工序 B（立式加工中心）：同样定位，镗针杆孔上下两段。
几何（面的位置、孔的轴线）取自 `examples/partreq/wqls_housing_upper.json`（问渠仓库 e438b6e 生成的上件 STEP）；公差取自同一文件。
支承点按接合面的真实轮廓（同一 STEP 的第 3 号面：外框 x 284–408、y −58–112，中间有过带孔）选在外框三角，离边约 8 mm。
夹具一侧（支承等高、两销在夹具上的位置）还没设计（B 阶段），按缺数据处理：缺的按 0 算得下限。
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.workholding import locerr as L
from engine.workholding import locjac as J
from engine.workholding.contacts import Contact, diamond_pin, round_pin
from ingest import iso286

PARTREQ = ROOT / "examples" / "partreq" / "wqls_housing_upper.json"
OUT = ROOT / "examples" / "f7"
SUPPORTS = {"s1": (292.0, 100.0, 0.0), "s2": (292.0, -48.0, 0.0), "s3": (400.0, 25.0, 0.0)}
FIXTURE_TODO = "B 阶段夹具设计定"
PIN_OPTIONS = ("g6", "h6")


def _doc() -> dict:
    return json.loads(PARTREQ.read_text(encoding="utf-8"))


def _feature(doc: dict, fid: str) -> dict:
    return next(f for f in doc["features"] if f["id"] == fid)


def _char(doc: dict, cid: str) -> dict:
    return next(c for c in doc["characteristics"] if c["id"] == cid)


def _axis_ends(doc: dict, fid: str) -> list[tuple[float, float, float]]:
    """圆柱特征的轴线两端。FreeCAD 读出的 axis_point 在面的一端（这个 STEP 里逐个核对过），另一端按形心沿轴对称求出
    （面不是整圈时形心偏离轴线，只取它在轴上的投影）。"""
    zs, base, d = [], None, None
    for s in _feature(doc, fid)["faces"]:
        p, a, c = s["axis_point"], s["axis_dir"], s["center"]
        base, d = p, a
        t0 = sum(p[i] * a[i] for i in range(3))
        tc = sum(c[i] * a[i] for i in range(3))
        zs += [t0, 2 * tc - t0]
    lo, hi = min(zs), max(zs)
    foot = [base[i] - sum(base[k] * d[k] for k in range(3)) * d[i] for i in range(3)]
    return [tuple(foot[i] + lo * d[i] for i in range(3)), tuple(foot[i] + hi * d[i] for i in range(3))]


def _pins(doc: dict) -> tuple[tuple, tuple]:
    f = _feature(doc, "pins")["faces"]
    c = [tuple(s["center"]) for s in f]
    return c[0], c[1]        # 第一个作圆柱销孔，第二个作削边销孔


def make_setup(doc: dict, name: str, pin_fit: str) -> J.Setup:
    """一面两销定位的一道工序。pin_fit：圆柱销的公差带（g6 / h6，ISO 286）。"""
    rp_c, dp_c = _pins(doc)
    cs = [Contact.make(k, p, (0, 0, 1), "joint") for k, p in SUPPORTS.items()]
    rp = round_pin("P1", rp_c, (0, 0, 1))
    dp = diamond_pin("P2", dp_c, (0, 0, 1), tuple(a - b for a, b in zip(rp_c, dp_c, strict=True)))
    s = J.Setup(name, cs + rp + dp)
    flat = _char(doc, "C15")
    for k in SUPPORTS:
        # 工件一侧：两道工序支承在零件的同一位置，所以是同一个误差源（同一个零件、同一点的平面度偏差）
        s.add(J.Source(f"工件/接合面@{k}", J.INTERVAL, flat["tolerance_mm"] / 2,
                       f"接合面平面度 {flat['tolerance_mm']:g}（支承点 {k} 处，各点独立取 ±f/2）",
                       f"加工要求 C15：{flat['source'].get('ref', '')}"), {k: 1.0})
        s.add(J.Source(f"{name}/夹具支承{k}", J.INTERVAL, None, f"夹具支承 {k} 的高度", missing=f"支承面等高公差，{FIXTURE_TODO}"),
              {k: 1.0})
    hole = _char(doc, "C17")
    d = hole["nominal_mm"]
    hdev, pdev = iso286.deviations(hole["fit"], d), iso286.deviations(pin_fit, d)
    x1 = L.pin_clearance((d, hdev[0] / 1000, hdev[1] / 1000), (d, pdev[0] / 1000, pdev[1] / 1000))
    s.round_pin([rp[0].name, rp[1].name], x1 / 2, f"圆柱销间隙 Ø{d:g} {hole['fit']}/{pin_fit}，Xmax = {x1:.3f}",
                f"ISO 286-2（孔 {hole['fit']}：加工要求 C17；销 {pin_fit}：示例方案）")
    s.add(J.Source(f"{name}/夹具圆柱销位置", J.DISC, None, "圆柱销在夹具上的位置", missing=f"夹具销位置度，{FIXTURE_TODO}"),
          {rp[0].name: (1.0, 0.0), rp[1].name: (0.0, 1.0)})
    s.add(J.Source(f"{name}/削边销间隙", J.INTERVAL, None, "削边销与孔的间隙（垂直于两销连线）",
                   missing="削边销宽度 b（标准表或样本）和两孔中心距公差 δLK（加工要求里没有）"), {dp[0].name: 1.0})
    s.add(J.Source(f"{name}/夹具削边销位置", J.INTERVAL, None, "削边销在夹具上的位置（垂直于两销连线）",
                   missing=f"夹具两销中心距与位置公差，{FIXTURE_TODO}"), {dp[0].name: 1.0})
    return s


def _free_b(doc: dict) -> list:
    """基准 B（两轴承孔公共轴线）没约束的自由度：沿轴移动、绕轴转动。"""
    a, b = _axis_ends(doc, "bore35")[0], _axis_ends(doc, "bore32")[1]
    d = tuple((b[i] - a[i]) / math.dist(a, b) for i in range(3))
    return [J.translation(d), J.rotation(d, a)]


def _row(cid: str, c: dict, kind: str, ev: J.Evaluation | None, note: str, extra: dict | None = None) -> dict:
    tol = c.get("tolerance_mm")
    out = {"id": cid, "balloon": c["balloon"], "type": c["type"], "symbol": c.get("symbol"), "tolerance_mm": tol,
           "kind": kind, "note": note}
    if ev is None:
        out.update(status="pass", delta_d_mm=0.0, message="与定位无关：" + note)
        return out
    f = L.judge(ev.error_mm, tol, ev.missing, f"C{c['balloon']}", ev.lower_mm)
    out.update(status=f.status, message=f.message, delta_d_mm=ev.error_mm, lower_mm=ev.lower_mm, rss_mm=ev.rss_mm,
               missing=ev.missing, contributions=[[s, round(v, 6)] for s, v in ev.contributions if v > 1e-9])
    out.update(extra or {})
    return out


def analyse(pin_fit: str = "h6") -> dict:
    doc = _doc()
    A, B = make_setup(doc, "A", pin_fit), make_setup(doc, "B", pin_fit)
    srcs = {**A.sources, **B.sources}
    xa, xb = A.machined(), B.machined()
    needle = _axis_ends(doc, "needle")
    rows = []
    reason = {"fit": "尺寸本身由刀具和加工保证，与定位无关", "roughness": "粗糙度与定位无关"}
    other = {"general_tolerance": ("unknown", "未注公差要逐个尺寸找工序基准再算，A2 没算（B1 排工序后算）"),
             "casting_tolerance": ("not_applicable", "毛坯公差，由铸造保证，不是机加工定位的事"),
             "note": ("not_applicable", "说明文字")}
    for c in doc["characteristics"]:
        cid = c["id"]
        if c["type"] in other:
            st, why = other[c["type"]]
            rows.append({"id": cid, "balloon": c["balloon"], "type": c["type"], "symbol": None, "tolerance_mm": None,
                         "kind": "-", "note": why, "status": st, "delta_d_mm": None, "message": why})
            continue
        if c["type"] in reason:
            rows.append(_row(cid, c, "-", None, reason[c["type"]]))
            continue
        sym = c.get("symbol")
        if sym in ("flatness", "circularity", "cylindricity", "straightness"):
            rows.append(_row(cid, c, "-", None, "形状公差不带基准，与定位无关"))
            continue
        if cid == "C3":     # 后轴承孔对基准 B 的同轴度：两孔同在工序 A
            m = J.measure(J.LOCATION_DIAMETER, J.t_add((1, xa), (-1, xa)), _axis_ends(doc, "bore32"), [(0, 1, 0), (0, 0, 1)],
                          free=_free_b(doc))
            rows.append(_row(cid, c, m.kind, J.evaluate(m, srcs), "要素和基准 B 同在工序 A 加工，定位误差为 0"))
        elif cid == "C9":   # 止口对 B：同在工序 A（B 轴转台掉头的分度误差在第 13.5 节精度预算里算）
            m = J.measure(J.LOCATION_DIAMETER, J.t_add((1, xa), (-1, xa)), _axis_ends(doc, "spigot"), [(0, 1, 0), (0, 0, 1)],
                          free=_free_b(doc))
            rows.append(_row(cid, c, m.kind, J.evaluate(m, srcs), "与基准 B 同在工序 A；掉头分度误差归第 13.5 节"))
        elif cid == "C10":  # 电机法兰面对 B 的垂直度：同在工序 A
            fl = _feature(doc, "flange")["faces"][0]["center"]
            pts = [(fl[0], fl[1] - 25, fl[2]), (fl[0], fl[1] + 25, fl[2])]
            m = J.measure(J.ORIENTATION, J.t_add((1, xa), (-1, xa)), pts, [(1, 0, 0)], free=_free_b(doc))
            rows.append(_row(cid, c, m.kind, J.evaluate(m, srcs), "与基准 B 同在工序 A，定位误差为 0"))
        elif cid == "C7":   # 针杆孔对 B 的位置度 Ø：针杆孔在工序 B、基准 B 在工序 A
            m = J.measure(J.LOCATION_DIAMETER, J.t_add((1, xb), (-1, xa)), needle, [(1, 0, 0), (0, 1, 0)], free=_free_b(doc))
            ev = J.evaluate(m, srcs)
            h = _char(doc, "C17")
            hd = iso286.deviations(h["fit"], h["nominal_mm"])
            extra = {"inverse": _inverse_c7(m, srcs, c["tolerance_mm"], (hd[0] - hd[1]) / 1000)}
            rows.append(_row(cid, c, m.kind, ev, "针杆孔在工序 B 加工，基准 B 在工序 A：两道工序的定位误差叠加（ΔB + ΔY）",
                             extra))
        elif cid == "C6":   # 针杆孔对 A（下件底面）的垂直度：本件只算到接合面这一段
            m = J.measure(J.ORIENTATION_DIAMETER, xb, needle, [(1, 0, 0), (0, 1, 0)])
            ev = J.evaluate(m, srcs)
            r = _row(cid, c, m.kind, ev, "基准 A 在下件上：这里只算本件一段（针杆孔对接合面三个支承点定的平面）；"
                                         "装配时上件贴在下件上靠的是整个接合面，和三点支承的差别、下件那一段、两件之间的尺寸链，"
                                         "在第 13.5 节合起来算")
            low = ev.error_mm if ev.error_mm is not None else ev.lower_mm
            # 只是全链的一段（对三点支承定的平面，不是对装配后的基准 A），判不了通过与否：unknown，下界照实写
            r.update(status="unknown", message=f"C{c['balloon']}：基准 A 在下件上，只算了本件一段（对三点支承定的平面）："
                                              f"至少 {low:.4g} mm，已大于公差 {c['tolerance_mm']:g}；"
                                              "装配后的全链在第 13.5 节算，那时再判")
            rows.append(r)
        else:
            rows.append({"id": cid, "balloon": c["balloon"], "type": c["type"], "status": "unknown",
                         "message": "这条要求还没有对应的示例工序", "kind": "-"})
    return {"format": "f7-demo/1", "part": doc["part"]["name"], "pin_fit": pin_fit,
            "setups": {"A": "卧式加工中心：接合面三点 + 一面两销，镗轴承孔（基准 B）、止口、电机法兰面（示例工序）",
                       "B": "立式加工中心：同样定位，镗针杆孔（示例工序）"},
            "supports": SUPPORTS, "pins": dict(zip(("round", "diamond"), _pins(doc), strict=True)),
            "geometry": {"pin_span_mm": math.dist(*_pins(doc)[:2]),
                         "needle_to_pin_mm": math.dist(_pins(doc)[0][:2], needle[0][:2]), "needle_axis": needle},
            "rule": L.RULE, "results": rows, "alternatives": _alternatives(doc, pin_fit)}


def _inverse_c7(m: J.Measure, srcs: dict, tol: float, hole_t: float) -> dict:
    """C7 的反算：夹具一侧、削边销都按理想时还剩多少；要到 T/3，圆柱销间隙最大能给多少；与孔本身的公差比。"""
    def zero(k, v):
        return J.Source(k, v.kind, 0.0, v.what, "按理想（反算用）")

    ideal = {k: (v if v.half_mm is not None else zero(k, v)) for k, v in srcs.items()}
    ev = J.evaluate(m, ideal)
    base, low = ev.error_mm, ev.lower_mm
    pins = [k for k, v in srcs.items() if v.kind == J.DISC and "圆柱销间隙" in v.what]
    alloc = J.allocate(m, ideal, pins, tol * L.FRACTION)
    xmax = None if alloc is None else min(2 * v for v in alloc.values())
    return {"limit_mm": tol * L.FRACTION, "ideal_fixture_mm": base, "ideal_fixture_low_mm": low, "pin_x1max_needed_mm": xmax,
            "hole_tolerance_mm": hole_t,
            "feasible_with_pins": xmax is not None and xmax >= hole_t}


def _alternatives(doc: dict, pin_fit: str) -> list[dict]:
    """改法对比：针杆孔与轴承孔放在同一次装夹（卧式加工中心 B 轴转 90°）时 C7 的定位误差。"""
    A = make_setup(doc, "A", pin_fit)
    xa = A.machined()
    m = J.measure(J.LOCATION_DIAMETER, J.t_add((1, xa), (-1, xa)), _axis_ends(doc, "needle"), [(1, 0, 0), (0, 1, 0)],
                  free=_free_b(doc))
    ev = J.evaluate(m, A.sources)
    return [{"what": "针杆孔与轴承孔同一次装夹加工（卧式加工中心，接合面靠角铁、零件 y 向朝上，B 轴转 90° 镗针杆孔）",
             "c7_delta_d_mm": ev.error_mm,
             "note": "定位误差为 0；剩下 B 轴分度误差，在第 13.5 节精度预算里算；刀具能不能够到、会不会碰角铁，B1 用 F4 核对"}]


def report_md(res: dict, other: dict | None = None) -> str:
    st = {"pass": "通过", "warn": "提醒", "fail": "不通过", "unknown": "判不了", "not_applicable": "不适用"}
    lines = [f"# {res['part']}：A2 定位误差示例（ADR-0164 第 13.2.1 节第 6 条）", "",
             "示例工序（只作 A2 验收，B1 定工艺后换成真工序）：", ""]
    lines += [f"- 工序 {k}：{v}" for k, v in res["setups"].items()]
    lines += ["", f"判据：{res['rule']}。", f"圆柱销按 Ø10 {res['pin_fit']}（另一方案见文末）。", "",
              "| 球标 | 要求 | 定位误差 ΔD（mm） | 公差 | 判定 | 说明 |", "|---|---|---|---|---|---|"]
    for r in res["results"]:
        d = r.get("delta_d_mm")
        dd = f"{d:.4f}" if d is not None else (f"≥ {r['lower_mm']:.4f}" if r.get("lower_mm") is not None else "—")
        if r["kind"] == "-" and d is not None:
            dd = "0（无关）"
        tol = f"{r['tolerance_mm']:g}" if r.get("tolerance_mm") else "—"
        what = r.get("symbol") or r["type"]
        lines.append(f"| {r['balloon']} | {r['id']} {what} | {dd} | {tol} | {st[r['status']]} | {r.get('note', r.get('message', ''))} |")
    c7 = next(r for r in res["results"] if r["id"] == "C7")
    inv = c7["inverse"]
    lines += ["", "## C7 针杆孔位置度 Ø0.05（对 B）", "", c7["message"], "",
              "各误差源单独作用时（mm，从大到小）：", ""]
    lines += [f"- {s}：{v:.4f}" for s, v in c7["contributions"][:8]]
    g = res["geometry"]
    lines += ["", (f"主要原因：两销孔相距只有 {g['pin_span_mm']:.1f} mm，针杆孔离圆柱销孔 {g['needle_to_pin_mm']:.0f} mm，"
                   f"销在孔里的间隙让零件转一点，到针杆孔处放大约 {g['needle_to_pin_mm'] / g['pin_span_mm']:.1f} 倍；"
                   "两道工序各转各的，叠在一起。")]
    lines += ["", (f"- 夹具一侧和削边销都按理想：{inv['ideal_fixture_low_mm']:.4f}–{inv['ideal_fixture_mm']:.4f} mm（下界–上界）；"
               f"要到 T/3 = {inv['limit_mm']:.4f} mm。"),
              f"- 收紧圆柱销的配合：要 Xmax ≤ {inv['pin_x1max_needed_mm']:.4f} mm；Ø10 H7 孔本身的公差就有 "
              f"{inv['hole_tolerance_mm']:.3f} mm，" + ("做得到。" if inv["feasible_with_pins"] else "一面两销用这两个销孔做不到。"),
              ("- 假设两道工序的夹具支承在零件的同一位置（B 阶段设计夹具时照此做）：接合面平面度对 C7 的作用互相抵消（同一零件、同一点）；"
               "对 C6 不抵消，见上表。"), ""]
    lines += ["## 改法", ""]
    lines += [f"- {a['what']}：C7 定位误差 {a['c7_delta_d_mm']:.4f} mm。{a['note']}" for a in res["alternatives"]]
    if other:
        o7 = next(r for r in other["results"] if r["id"] == "C7")
        lines += ["", (f"另一方案（圆柱销 {other['pin_fit']}）：夹具一侧、削边销按理想，C7 定位误差至少 "
                       f"{o7['lower_mm']:.4f} mm。")]
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    res = {p: analyse(p) for p in PIN_OPTIONS}
    (OUT / "wqls_housing_upper_f7.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (OUT / "wqls_housing_upper_f7.md").write_text(report_md(res["h6"], res["g6"]), encoding="utf-8")
    for p, r in res.items():
        for row in r["results"]:
            print(p, row["id"], row["status"], row.get("message", "")[:110])


if __name__ == "__main__":
    main()
