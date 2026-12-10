"""问渠CAM E2 真实机床（ADR-0106 E2）：参数只取厂商公开规格页、写出处；规格页没公开的（换刀点、换刀时间等）不编，编程前报出来，
按实机填好后能用。第一台：哈斯 ST-10Y。"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import machine_model as MM
from analysis.cam import machines as M
from tests.verification import record_verdict


def test_haas_st10y_values_and_source():
    """数与规格页一致（行程 X 200、Y ±51、Z 406；快移 12 / 12 / 30.5 m/min；6000 r/min、11.2 kW），出处写在 source；不是示例"""
    m = M.model("HAAS-ST-10Y")
    assert not MM.validate(m) and m["example"] is False
    ax = {a["id"]: a for a in m["axes"]}
    assert (ax["X"]["max"] - ax["X"]["min"]) / 2 == 200 and (ax["Y"]["min"], ax["Y"]["max"]) == (-51, 51)
    assert ax["Z"]["max"] - ax["Z"]["min"] == 406
    assert (ax["X"]["rapid"], ax["Y"]["rapid"], ax["Z"]["rapid"]) == (12000, 12000, 30500)
    assert (m["spindle"]["max_rpm"], m["spindle"]["power_kw"]) == (6000, 11.2)
    assert "haascnc.com" in m["source"] and "没公开" in m["source"]
    assert "lathe_home_mm" not in m and "tool_change_s" not in m
    record_verdict(("真实机床：参数与厂商规格页一致、写明出处", "real machine: values match the maker's spec page, source given"), "pass", "pass")


def test_unpublished_items_named_then_usable(tmp_path, monkeypatch):
    """没填换刀点、换刀时间：编程时报“规格页没公开……”；按实机填好（用户机床目录）后车一根轴能算通"""
    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path / "m"))
    with pytest.raises(M.MachineError, match="没公开换刀点、换刀时间"):
        M.get("HAAS-ST-10Y")
    m = M.model("HAAS-ST-10Y")
    M.save_model({**{k: v for k, v in m.items() if not k.startswith("_")}, "lathe_home_mm": [250.0, 100.0], "tool_change_s": 0.5,
                  "source": m["source"] + "；换刀点、换刀时间：车间实测（测试）"})
    r = cam.run({"mode": "turn", "machine": "HAAS-ST-10Y", "segments": [[30, 30], [40, 20]], "machine_sim": {"tools": {}}})
    assert r["status"] == "ok", r["messages"]
    assert not [c for p in r["data"]["programs"] for c in p["checks"] if c["level"] == "error" and "超出" in c["text"]]
    record_verdict(("真实机床：规格页没公开的数不编，编程前报出来", "real machine: unpublished values are not invented and are reported before programming"),
                   "error", "error")


@pytest.mark.parametrize("mid,vals", [
    ("HAAS-ST-10", {"X": (400, 30500), "Z": (406, 30500), "rpm": 6000, "kw": 11.2}),
    ("HAAS-VF-2", {"X": (762, 25400), "Y": (406, 25400), "Z": (508, 25400), "rpm": 8100, "kw": 22.4}),
    ("HAAS-VF-1", {"X": (508, 25400), "Y": (406, 25400), "Z": (508, 25400), "rpm": 8100, "kw": 22.4}),
    ("HAAS-VF-3", {"X": (1016, 25400), "Y": (508, 25400), "Z": (635, 25400), "rpm": 8100, "kw": 22.4}),
    ("HAAS-VF-4", {"X": (1270, 25400), "Y": (508, 25400), "Z": (635, 25400), "rpm": 8100, "kw": 22.4}),
    ("HAAS-ST-20", {"X": (426, 24000), "Z": (572, 24000), "rpm": 4000, "kw": 14.9}),
    ("HAAS-ST-30", {"X": (478, 24000), "Z": (826, 24000), "rpm": 3400, "kw": 22.4}),
    ("DN-LYNX-2100A", {"X": (410, 30000), "Z": (340, 36000), "rpm": 6000, "kw": 15.0}),
    ("OKUMA-LB3000EXII-L", {"X": (520, 25000), "Z": (565, 30000), "rpm": 5000, "kw": 22.0}),
    ("DMG-CLX-350-V1", {"X": (485, 30000), "Z": (540, 36000), "rpm": 5000, "kw": 16.5}),
    ("DMG-CLX-450-V1", {"X": (542, 30000), "Z": (830, 30000), "rpm": 4000, "kw": 25.5}),
    ("OKUMA-GENOS-L250-T", {"X": (320, 25000), "Z": (330, 30000), "rpm": 3000, "kw": 11.0}),
    ("OKUMA-GENOS-M460-VE", {"X": (762, 40000), "Y": (460, 40000), "Z": (460, 32000), "rpm": 15000, "kw": 22.0}),
    ("OKUMA-GENOS-M560-V", {"X": (1050, 40000), "Y": (560, 40000), "Z": (460, 32000), "rpm": 15000, "kw": 22.0}),
    ("OKUMA-GENOS-M660-V", {"X": (1500, 40000), "Y": (660, 40000), "Z": (660, 32000), "rpm": 15000, "kw": 22.0}),
    ("DN-PUMA-2100", {"X": (520, 30000), "Z": (590, 30000), "rpm": 4500, "kw": 25.0}),
    ("DN-PUMA-2600", {"X": (520, 30000), "Z": (830, 30000), "rpm": 3500, "kw": 30.0}),
    ("DN-PUMA-3100XL", {"X": (586, 30000), "Z": (2190, 30000), "rpm": 2800, "kw": 26.0}),
    ("DN-PUMA-GT3100", {"X": (520, 24000), "Z": (830, 30000), "rpm": 2800, "kw": 35.0})])
def test_haas_values_from_spec_pages(mid, vals):
    """规格页原文（2026-11-24 浏览器读）：ST-10 行程 X 200（直径 400）、Z 406，快移 30.5 m/min，6000 r/min、11.2 kW；
    VF-2 行程 762 / 406 / 508，快移 25.4 m/min，8100 r/min、22.4 kW，换刀（切削到切削）4.5 s"""
    m = M.model(mid)
    assert not MM.validate(m) and m["example"] is False and any(d in m["source"] for d in ("haascnc.com", "dn-solutions.com", "okuma.com", "dmgmori.com"))
    ax = {a["id"]: a for a in m["axes"]}
    for k, (span, rapid) in ((k, v) for k, v in vals.items() if k in ax):
        assert (ax[k]["max"] - ax[k]["min"], ax[k]["rapid"]) == (span, rapid), k
    assert (m["spindle"]["max_rpm"], m["spindle"]["power_kw"]) == (vals["rpm"], vals["kw"])
    gauge = {"HAAS-VF-2": 610 - 254, "HAAS-VF-1": 610 - 254, "HAAS-VF-3": 742 - 317.5, "HAAS-VF-4": 742 - 317.5}   # 主轴端面到工作台最大值 − Z 行程一半
    if mid in gauge:
        assert m["tool_change_s"] == 4.5 and m["tool"]["gauge_point_mm"][2] == gauge[mid]


def test_vf2_mill_program_releases():
    """VF-2 规格页公开了换刀时间，铣床不要换刀点：直接能编程——开槽、钻孔、攻丝出正式程序"""
    from tests import test_cam_post_q5 as Q5

    r = cam.run({"mode": "program", "machine": "HAAS-VF-2", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": "fanuc"})
    p = r["data"]["programs"][0]
    assert r["status"] == "ok" and p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]


@pytest.mark.parametrize("mid,rpm,kw", [("MAZAK-QT-EZ-8", 6000, 15.0), ("MAZAK-QT-EZ-10", 4500, 15.0), ("MAZAK-QT-EZ-12", 4000, 22.0)])
def test_mazak_qt_ez_from_product_page(mid, rpm, kw):
    """马扎克美国官网 QT-Ez 产品页规格表（英制原文）：行程 X 9"、Z 25" 换成 228.6、635 mm；主轴转速、功率照抄；
    产品页没写快移，不编——各轴不带 rapid"""
    m = M.model(mid)
    assert not MM.validate(m) and m["example"] is False and "mazak.com" in m["source"] and "没公开" in m["source"]
    ax = {a["id"]: a for a in m["axes"]}
    assert (ax["X"]["max"] - ax["X"]["min"]) / 2 == pytest.approx(228.6) and ax["Z"]["max"] - ax["Z"]["min"] == pytest.approx(635.0)
    assert "rapid" not in ax["X"] and "rapid" not in ax["Z"]
    assert (m["spindle"]["max_rpm"], m["spindle"]["power_kw"]) == (rpm, kw)
    record_verdict(("真实机床：马扎克 QT-Ez 按官网产品页规格表录入，没公开的快移不编",
                    "real machine: Mazak QT-Ez entered from the official product-page spec table; unpublished rapids not invented"), "pass", "pass")


def test_mazak_missing_rapid_named_then_usable(tmp_path, monkeypatch):
    """只填了换刀点、换刀时间、没填快移：编程前报“没公开快移速度”（之前算用时会出 KeyError）；按实机填上快移后能编程"""
    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path / "m"))
    m = M.model("MAZAK-QT-EZ-10")
    base = {**{k: v for k, v in m.items() if not k.startswith("_")}, "lathe_home_mm": [200.0, 150.0], "tool_change_s": 0.5,
            "source": m["source"] + "；换刀点、换刀时间：车间实测（测试）"}
    M.save_model(base)
    req = {"mode": "turn", "machine": "MAZAK-QT-EZ-10", "segments": [[30, 30], [40, 20]], "machine_sim": {"tools": {}}}
    r = cam.run(req)
    assert r["status"] == "failed" and "没公开快移速度" in r["messages"][0]
    M.save_model({**base, "axes": [{**a, "rapid": 20000.0} for a in base["axes"]], "source": base["source"] + "；快移：车间实测（测试）"})
    assert cam.run(req)["status"] == "ok"
    record_verdict(("真实机床：快移没公开时编程前报出来，不出错", "real machine: unpublished rapid traverse is reported before programming instead of crashing"),
                   "error", "error")


BROTHER = [("BROTHER-S300XD2", 300), ("BROTHER-S500XD2", 500), ("BROTHER-S700XD2", 700)]


@pytest.mark.parametrize("mid,x", BROTHER)
def test_brother_speedio_from_spec_page(mid, x):
    """兄弟官网 S300Xd2 / S500Xd2 / S700Xd2 规格页原文：行程 X 300 / 500 / 700、Y 450、Z 300，主轴端面到工作台 180 ~ 480，
    快移 50 × 50 × 56 m/min，12000 min⁻¹、10.1 kW，切削到切削 1.2 s；规格页没写哪个轴带工作台动——三根轴都不写 carrier（ADR-0140）"""
    m = M.model(mid)
    assert not MM.validate(m) and m["example"] is False and "machinetool.global.brother" in m["source"] and "没公开" in m["source"]
    ax = {a["id"]: a for a in m["axes"]}
    assert [ax[k]["max"] - ax[k]["min"] for k in "XYZ"] == [x, 450, 300]
    assert [ax[k]["rapid"] for k in "XYZ"] == [50000, 50000, 56000]
    assert all("carrier" not in a for a in m["axes"])
    assert (m["spindle"]["max_rpm"], m["spindle"]["power_kw"], m["tool_change_s"]) == (12000, 10.1, 1.2)
    assert m["tool"]["gauge_point_mm"][2] == 480 - 150
    record_verdict(("真实机床：兄弟 SPEEDIO 按官网规格页录入，没公开哪个轴带工作台动就不写",
                    "real machine: Brother SPEEDIO entered from the official spec page; which axis moves the table is left out as unpublished"),
                   "pass", "pass")


def test_brother_mill_program_releases():
    """carrier 不写不算缺数：开槽、钻孔、攻丝直接出正式程序。BT30 小机床 Z 只有 300、主轴端面到工作台最近 180：
    VF-2 那套装夹（工件零点离台面 40、刀长 120 ~ 140）刀够不到工件底下（Z −155，报出来、不出程序）；
    工件垫高到离台面 140（平口钳上）就能出"""
    from tests import test_cam_post_q5 as Q5

    def run(z0):
        r = cam.run({"mode": "program", "machine": "BROTHER-S500XD2", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                     "machine_sim": {**Q5.MSIM_MILL, "work_offset_mm": [0, 0, z0]}, "post": "fanuc"})
        return r, r["data"]["programs"][0]

    r, p = run(40)
    assert p["release"] is None and any("Z" in c["text"] and "超出行程" in c["text"] for c in p["checks"] if c["level"] == "error")
    r, p = run(140)
    assert r["status"] == "ok" and p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]


def test_carrier_unknown_same_tool_path_as_table_moving():
    """只有直线轴时，X、Y 写成工作台带工件（carrier workpiece、direction 取反）与不写 carrier，刀尖在工件坐标里处处相同"""
    import itertools

    from analysis.cam import kinematics as K

    m = M.model("BROTHER-S500XD2")
    table = {**m, "axes": [{**a, "carrier": "workpiece", "direction": [-c for c in a["direction"]]} if a["id"] in "XY"
                           else {**a, "carrier": "tool"} for a in m["axes"]]}
    assert not MM.validate(table)
    for q in itertools.product((-250, 0, 137.5), (-225, 40), (-150, 0, 150)):
        qq = dict(zip("XYZ", q))
        for L in (0.0, 120.0):
            a, b = K.forward(m, qq, L), K.forward(table, qq, L)
            assert a[0] == pytest.approx(b[0]) and a[1] == pytest.approx(b[1])
    record_verdict(("机床模型：三轴机床不写哪个轴带工作台动，刀尖位置与工作台带工件的写法一致",
                    "machine model: a three-axis machine without axis carriers gives the same tool tip as the table-moving description"),
                   "pass", "pass")


def test_carrier_still_required_with_rotary_or_channels():
    """回转轴、五轴的直线轴、多通道机床的轴不写 carrier：schema 报错（ADR-0140 只放宽两轴车床、三轴加工中心）"""
    def drop(m, pick):
        return {**m, "axes": [{k: v for k, v in a.items() if k != "carrier"} if pick(a) else a for a in m["axes"]]}

    five = M.model("EX-5AX-AC")
    assert any("carrier" in e for e in MM.validate(drop(five, lambda a: a["type"] == "rotary")))
    assert any("carrier" in e for e in MM.validate(drop(five, lambda a: a["id"] == "X")))
    tt = M.model("EX-MT-TT")
    assert any("carrier" in e for e in MM.validate(drop(tt, lambda a: a["type"] == "linear")))
    assert not MM.validate(drop(M.model("HAAS-VF-2"), lambda a: True))


def test_component_on_axis_without_carrier_reported():
    """碰撞部件跟着一根没写 carrier 的轴：整机仿真报出来，不猜工作台还是立柱在动"""
    from analysis.cam import machine_sim as MS

    m = {**M.model("BROTHER-S500XD2"), "components": [{"id": "table", "name": "工作台", "attached_to": "Y", "box_mm": [-400, -225, -60, 400, 225, 0]}]}
    assert not MM.validate(m)
    with pytest.raises(MS.SimSetupError, match="没写带哪一侧动"):
        MS.components(m)
    record_verdict(("整机仿真：部件跟着没写带哪一侧动的轴时报出来", "machine simulation: a part attached to an axis without a carrier is reported"),
                   "error", "error")


@pytest.mark.parametrize("mid,vals", [
    ("DN-DNM-4000", ((520, 400, 480), (48000, 48000, 48000), 12000, 18.5, 117.0)),
    ("DN-DNM-4500", ((800, 450, 510), (36000, 36000, 30000), 15000, 18.5, 117.8)),
    ("DN-DNM-6700", ((1300, 670, 625), (36000, 36000, 30000), 8000, 18.5, 117.8))])
def test_dn_dnm_from_product_page(mid, vals):
    """斗山官网 DNM 系列产品页规格表原文：行程、快移、主轴转速 / 功率 / 扭矩照抄；没公开主轴端面到工作台距离、换刀时间、哪个轴带工作台动——都不写"""
    spans, rapids, rpm, kw, tq = vals
    m = M.model(mid)
    assert not MM.validate(m) and m["example"] is False and "dn-solutions.com" in m["source"] and "没公开" in m["source"]
    ax = {a["id"]: a for a in m["axes"]}
    assert tuple(ax[k]["max"] - ax[k]["min"] for k in "XYZ") == spans and tuple(ax[k]["rapid"] for k in "XYZ") == rapids
    assert (m["spindle"]["max_rpm"], m["spindle"]["power_kw"], m["spindle"]["torque_n_m"]) == (rpm, kw, tq)
    assert "gauge_point_mm" not in m["tool"] and "tool_change_s" not in m and all("carrier" not in a for a in m["axes"])
    record_verdict(("真实机床：斗山 DNM 按官网产品页录入，没公开的主轴端面到工作台距离不编",
                    "real machine: DN Solutions DNM entered from the official product page; the unpublished spindle-to-table distance is not invented"),
                   "pass", "pass")


def test_gauge_missing_named_then_usable(tmp_path, monkeypatch):
    """没写主轴端面基准点：编程前报“没公开主轴端面到工作台距离、换刀时间”；只补换刀时间仍报基准点（不走进运动学出错）；
    按实机补上（端面在 Z0 时离台面 400）后开槽、钻孔、攻丝出正式程序"""
    from tests import test_cam_post_q5 as Q5

    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path / "m"))
    req = {"mode": "program", "machine": "DN-DNM-4500", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
           "machine_sim": Q5.MSIM_MILL, "post": "fanuc"}
    with pytest.raises(M.MachineError, match="没公开主轴端面到工作台距离、换刀时间"):
        M.get("DN-DNM-4500")
    m = {k: v for k, v in M.model("DN-DNM-4500").items() if not k.startswith("_")}
    M.save_model({**m, "tool_change_s": 2.0, "source": m["source"] + "；换刀时间：车间实测（测试）"})
    with pytest.raises(M.MachineError, match="没公开主轴端面到工作台距离"):
        M.get("DN-DNM-4500")
    r = cam.run(req)
    assert r["status"] == "failed" and "主轴端面到工作台距离" in r["messages"][0]
    M.save_model({**m, "tool_change_s": 2.0, "tool": {**m["tool"], "gauge_point_mm": [0, 0, 400.0]},
                  "source": m["source"] + "；换刀时间、主轴端面到工作台距离：车间实测（测试）"})
    r = cam.run(req)
    p = r["data"]["programs"][0]
    assert r["status"] == "ok" and p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    record_verdict(("真实机床：主轴端面到工作台距离没公开时编程前报出来，按实机补上后能编程",
                    "real machine: an unpublished spindle-to-table distance is reported before programming and works once filled in"),
                   "error", "error")


def test_gauge_still_required_with_rotary():
    """五轴、车铣复合（有回转轴）不写主轴端面基准点：schema 报错"""
    for mid in ("EX-5AX-AC", "EX-MT-CY"):
        m = M.model(mid)
        assert any("gauge_point_mm" in e for e in MM.validate({**m, "tool": {"direction": m["tool"]["direction"]}})), mid


MAZAK_VC = [   # 马扎克美国公司《VC-Ez Series》样本 08_24 第 30–33 页“Machine Specifications – VC-Ez”表：行程 in、主轴端面到工作台 mm、快移 ipm
    ("MAZAK-VC-EZ-16", (30, 16.14, 20.08), (100, 610), 1417),
    ("MAZAK-VC-EZ-20", (41.34, 20.08, 25), (100, 735), 1654),
    ("MAZAK-VC-EZ-26", (50, 25.98, 25), (100, 735), 1417),
    ("MAZAK-VC-EZ-32", (64.17, 32.08, 30.12), (100, 865), 1259)]


@pytest.mark.parametrize("mid,inch,nose,ipm", MAZAK_VC)
def test_mazak_vc_ez_from_catalog(mid, inch, nose, ipm):
    """行程照官网产品页（英制按 25.4 换毫米）；2026-12-09 按马扎克样本补齐：主轴端面到工作台 min–max（max − min = Z 行程，样本自洽），
    刀具基准点 = (min + max) / 2（Z 零点在行程中间，ADR-0141）；快移 ipm × 25.4；换刀 刀到刀 2.2 s；18.5 kW、95.5 N·m。
    哪个轴带工作台动没公开，仍不写；编程前不再报缺数"""
    m = M.model(mid)
    assert not MM.validate(m) and m["example"] is False and "mazak.com" in m["source"] and "VC-Ez Series" in m["source"]
    ax = {a["id"]: a for a in m["axes"]}
    for k, v in zip("XYZ", inch):
        assert ax[k]["max"] - ax[k]["min"] == pytest.approx(v * 25.4) and "carrier" not in ax[k]
        assert ax[k]["rapid"] == pytest.approx(ipm * 25.4, abs=0.1)
    assert nose[1] - nose[0] == pytest.approx(inch[2] * 25.4, abs=0.1)
    assert m["tool"]["gauge_point_mm"] == [0, 0, pytest.approx(sum(nose) / 2)]
    assert (m["spindle"]["max_rpm"], m["spindle"]["power_kw"], m["spindle"]["torque_n_m"], m["tool_change_s"]) == (12000, 18.5, 95.5, 2.2)
    assert not M._missing(m)
    M.get(mid)
    record_verdict(("真实机床：马扎克 VC-Ez 立加按马扎克样本补齐快移、主轴端面到工作台、换刀时间，能编程",
                    "real machine: Mazak VC-Ez mills completed from the Mazak catalog (rapid, spindle nose to table, tool change), ready to program"),
                   "pass", "pass")


def test_mazak_vc_ez_program_releases():
    """数全：马扎克 VC-Ez 20 用 FANUC 后处理出开槽、钻孔、攻丝的正式程序"""
    from tests import test_cam_post_q5 as Q5

    r = cam.run({"mode": "program", "machine": "MAZAK-VC-EZ-20", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": "fanuc"})
    p = r["data"]["programs"][0]
    assert r["status"] == "ok" and p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]


HAAS_MORE = [   # 哈斯官网规格页原文（2026-11-29 浏览器读）：行程、主轴端面到工作台最大值、快移 ipm、转速、功率、切削到切削换刀时间
    ("HAAS-DT-1", (508, 406, 394), 546, 2400, 10000, 11.2, 2.00),
    ("HAAS-DT-2", (711, 406, 394), 546, 2400, 10000, 11.2, 2.00),
    ("HAAS-DM-1", (508, 406, 394), 546, 2400, 10000, 11.2, 2.00),
    ("HAAS-DM-2", (711, 406, 394), 546, 2400, 10000, 11.2, 2.00),
    ("HAAS-VF-2SS", (762, 406, 508), 610, 1400, 12000, 22.4, 2.40),
    ("HAAS-VF-3SS", (1016, 508, 635), 742, 1400, 12000, 22.4, 2.40),
    ("HAAS-VF-5-40", (1270, 660, 635), 742, 710, 8100, 22.4, 4.50),
    ("HAAS-VF-6-40", (1626, 813, 762), 864, 600, 8100, 22.4, 3.60),
    ("HAAS-VF-7-40", (2134, 813, 762), 864, 600, 8100, 22.4, 3.60),
    ("HAAS-MINIMILL", (406, 356, 381), 483, 800, 8000, 7.5, 5.00)]


@pytest.mark.parametrize("mid,travel,nose_max,ipm,rpm,kw,tc", HAAS_MORE)
def test_haas_more_from_spec_pages(mid, travel, nose_max, ipm, rpm, kw, tc):
    """快移按 ipm × 25.4 换成 mm/min；主轴端面基准点 = 主轴端面到工作台最大值 − Z 行程一半（ADR-0106 E2）；换刀取切削到切削"""
    m = M.model(mid)
    assert not MM.validate(m) and m["example"] is False and "haascnc.com" in m["source"] and not M._missing(m)
    ax = {a["id"]: a for a in m["axes"]}
    assert tuple(ax[k]["max"] - ax[k]["min"] for k in "XYZ") == travel
    assert all(ax[k]["rapid"] == pytest.approx(ipm * 25.4) and "carrier" not in ax[k] for k in "XYZ")
    assert (m["spindle"]["max_rpm"], m["spindle"]["power_kw"], m["tool_change_s"]) == (rpm, kw, tc)
    assert m["tool"]["gauge_point_mm"][2] == pytest.approx(nose_max - travel[2] / 2)
    record_verdict(("真实机床：哈斯钻攻中心、高速、大行程立加按官网规格页录入", "real machine: Haas drill-tap, Super Speed and large VF mills entered from official spec pages"),
                   "pass", "pass")


@pytest.mark.parametrize("mid", ["HAAS-DT-1", "HAAS-VF-6-40", "HAAS-MINIMILL"])
def test_haas_more_mill_program_releases(mid):
    """规格页数全：直接能编程——开槽、钻孔、攻丝出正式程序"""
    from tests import test_cam_post_q5 as Q5

    r = cam.run({"mode": "program", "machine": mid, "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": "fanuc"})
    p = r["data"]["programs"][0]
    assert r["status"] == "ok" and p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    record_verdict(("真实机床：哈斯 DT-1 / VF-6/40 / Mini Mill 开槽、钻孔、攻丝出正式程序", "real machine: Haas DT-1 / VF-6/40 / Mini Mill slot, drill and tap programs released"),
                   "pass", "pass")
