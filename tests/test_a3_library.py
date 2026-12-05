"""A3 PR ②（ADR-0177）：零点与 T 形槽的连接核对、位置精度换 F7 误差源（精度链）、生成的元件带层、F3 只认夹紧力、数据搬到新写法。"""

import json
import math
from pathlib import Path

import pytest

from engine.fixture import connect as K
from engine.fixture import elements as E
from engine.fixture.assemble import elem_info
from engine.link import check_link
from engine.result import FAIL, PASS, UNKNOWN
from engine.workholding import locacc as A
from engine.workholding import locjac as J
from engine.workholding.contacts import Contact, diamond_pin, round_pin
from tools import migrate_fixture_v2 as M

ROOT = Path(__file__).resolve().parents[1]


def pv(v, cond=None):
    d = {"value": v, "source": {"formula": "测试"}, "method": "computed", "confidence": 1.0, "reviewed": False}
    if cond:
        d["condition"] = cond
    return d


def zp(role, pos, system="S1", stud="P1"):
    spec = {"role": pv(role), "positions_mm": pos}
    if system:
        spec["system_name"] = pv(system)
    if stud:
        spec["pull_stud_type"] = pv(stud)
    return {"id": f"zp_{role}", "type": "mechanical.zero_point", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [0, 0, 0], "axis": [0, 0, 1]}, "spec": spec}


def ts(role, **kw):
    spec = {"role": pv(role), "slot_width_mm": pv(kw.pop("w", 18.0))}
    for k, v in kw.items():
        spec[k] = v if k == "positions_mm" else pv(v)
    return {"id": f"ts_{role}", "type": "mechanical.t_slot", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [0, 0, 0], "axis": [0, 0, 1]}, "spec": spec}


# ---------------------------------------------------------------- 零点
def test_zero_point_connection():
    chuck = zp("chuck", [[0, 0], [200, 0], [0, 200], [200, 200]])
    assert K.check_zero_point(chuck, zp("pallet", [[0, 0], [200, 0]])).status == PASS
    assert K.check_zero_point(zp("pallet", [[0, 0], [0, 200]]), chuck).status == PASS            # 顺序不限
    assert K.check_zero_point(chuck, zp("pallet", [[0, 0], [150, 0]])).status == FAIL             # 拉钉对不上
    assert K.check_zero_point(chuck, zp("pallet", [[0, 0]], system="S2")).status == FAIL          # 系统不同
    assert K.check_zero_point(chuck, zp("pallet", [[0, 0]], stud=None)).status == UNKNOWN         # 缺拉钉型号
    assert K.check_zero_point(chuck, zp("chuck", [[0, 0]])).status == FAIL                        # 两个都是卡盘
    assert K.check_zero_point(zp("chuck", [[0, 0]]), zp("pallet", [[0, 0], [200, 0]])).status == FAIL   # 拉钉比卡盘多
    assert K.check_zero_point(chuck, zp("pallet", [[0, 0]], system=" s1 ")).status == PASS       # 大小写、空格不论


# ---------------------------------------------------------------- T 形槽
def test_t_slot_connection():
    table = ts("slot", slot_pitch_mm=100.0, slot_count=5, slot_length_mm=800.0)
    bolt = lambda pos, **kw: ts("bolt", positions_mm=pos, thread="M16", **kw)
    assert K.check_t_slot(table, bolt([[0, 0], [0, 200]])).status == PASS
    assert K.check_t_slot(table, bolt([[0, 0], [150, 0]])).status == PASS                # 不转时沿一条槽
    assert K.check_t_slot(table, bolt([[0, 0], [0, 150]])).status == PASS                # 转 90° 沿槽
    odd = K.check_t_slot(table, bolt([[0, 0], [130, 150]]))
    assert odd.status == UNKNOWN and "斜放" in odd.message                               # 直角对不上；斜放可能行，不判不通过
    long_ = K.check_t_slot(table, bolt([[0, 0], [5000, 0]]))
    assert long_.status == FAIL and "槽长" in long_.message                               # 沿槽跨度超过槽长
    near = K.check_t_slot(ts("slot", slot_pitch_mm=1000.0, slot_count=3, slot_length_mm=800.0), bolt([[0, 0], [0, 1000.5]]))
    assert near.status != PASS                                                            # 偏 0.5 mm 不能算在槽上（容差按 mm）
    assert K.check_t_slot(table, ts("bolt", w=22.0, positions_mm=[[0, 0]], thread="M20")).status == FAIL      # 槽宽不同
    assert K.check_t_slot(ts("slot", slot_count=5, slot_length_mm=800.0), bolt([[0, 0]])).status == UNKNOWN   # 缺槽距
    assert K.check_t_slot(ts("slot", slot_pitch_mm=100.0, slot_count=5), bolt([[0, 0]])).status == UNKNOWN    # 缺槽长
    assert K.check_t_slot(ts("slot", slot_pitch_mm=0.0, slot_count=5, slot_length_mm=800.0), bolt([[0, 0]])).status == FAIL
    few = K.check_t_slot(ts("slot", slot_pitch_mm=100.0, slot_count=2, slot_length_mm=800.0), bolt([[0, 0], [0, 200], [300, 300]]))
    assert few.status != PASS


def test_zero_point_duplicates():
    chuck = zp("chuck", [[0, 0], [200, 0]])
    assert K.check_zero_point(chuck, zp("pallet", [[0, 0], [0, 0]])).status == FAIL


def test_link_uses_new_checks():
    def comp(cid, port):
        return {"id": cid, "category": "fixture_element", "params": {}, "ports": [port]}

    ok = check_link(comp("a", zp("chuck", [[0, 0]])), "zp_chuck", comp("b", zp("pallet", [[0, 0]])), "zp_pallet")
    assert ok["status"] == PASS and any("零点接口" in f["message"] for f in ok["findings"])
    bad = check_link(comp("a", zp("chuck", [[0, 0]])), "zp_chuck", comp("b", zp("pallet", [[0, 0]], system="X")), "zp_pallet")
    assert bad["status"] == FAIL


# ---------------------------------------------------------------- 位置精度 → F7
def test_repeatability_radius_by_basis():
    assert A.repeatability_radius({"repeatability_mm": pv(0.004), "repeatability_basis": pv("radial")})[0] == 0.004
    assert A.repeatability_radius({"repeatability_mm": pv(0.004), "repeatability_basis": pv("full_range")})[0] == 0.002
    assert A.repeatability_radius({"repeatability_mm": pv(0.004), "repeatability_basis": pv("per_axis")})[0] == pytest.approx(
        0.004 * math.sqrt(2))
    r, note = A.repeatability_radius({"repeatability_mm": pv(0.004)})                 # 没写写法：最不利
    assert r == pytest.approx(0.004 * math.sqrt(2)) and "最不利" in note
    assert A.repeatability_radius({})[0] is None


def _chain(angle=None):
    """三层：零点托盘（重复定位 0.005 径向）→ 孔系基础板（孔距 ±0.01）→ 两个定位销（圆柱销 Ø10 H7/g6 间隙 0.029）定位工件。"""
    cs = [Contact.make("s1", (-20, -30, 0), (0, 0, 1)), Contact.make("s2", (-20, 30, 0), (0, 0, 1)),
          Contact.make("s3", (220, 0, 0), (0, 0, 1))]
    rp = round_pin("P1", (0, 0, 5), (0, 0, 1))
    dp = diamond_pin("P2", (200, 0, 5), (0, 0, 1), (-200, 0, 0))
    s = J.Setup("S", cs + rp + dp)
    zspec = {"repeatability_mm": pv(0.005, "样例"), "repeatability_basis": pv("radial"), "repeatability_z_mm": pv(0.002, "样例"),
             "positions_mm": [[0, 0], [200, 0]], "position_tolerance_mm": pv(0.01, "样例")}
    if angle is not None:
        zspec["repeatability_angle_arcmin"] = pv(angle, "样例")
    A.add_layer_repeatability(s, "零点", zspec, center=(100, 0, 0))
    grid = {"pitch_tolerance_mm": pv(0.01, "样例")}
    A.add_hole_pitch(s, "P1 孔", grid, [rp[0].name, rp[1].name])
    A.add_hole_pitch(s, "P2 孔", grid, [dp[0].name], dirs=((0.0, 1.0, 0.0),))
    s.round_pin([rp[0].name, rp[1].name], 0.029 / 2, "圆柱销间隙", "测试")
    s.add(J.Source("S/P2", J.INTERVAL, 0.0, "削边销间隙（理想）", "测试"), {dp[0].name: 1.0})
    return s


def test_chain_missing_angle_is_unknown():
    s = _chain()
    m = J.measure(J.LOCATION, s.torsor(), [(0, 0, 0)], [(0, 1, 0)])
    ev = J.evaluate(m, s.sources)
    assert ev.error_mm is None and any("角度重复定位精度" in x for x in ev.missing)


def test_chain_hand_calculation():
    """圆柱销处一点、y 向：零点面内 2·0.005 + 圆柱销孔孔距 2·0.01 + 圆柱销间隙 0.029 + 零点转角 2·α·100（点离转动中心 100）；
    削边销孔的孔距只让零件绕圆柱销转，对圆柱销处这一点没有影响；法向重复定位不影响面内。"""
    a = 0.5                                       # 角分
    s = _chain(a)
    m = J.measure(J.LOCATION, s.torsor(), [(0, 0, 0)], [(0, 1, 0)])
    ev = J.evaluate(m, s.sources)
    alpha = math.radians(a / 60)
    # 再加卡盘间位置度 Ø0.01 → 面内圆盘半径 0.005 → 2·0.005；倾斜绕 x、y 轴转，对 z = 0 这一点的 y 向没有影响
    assert ev.error_mm == pytest.approx(2 * 0.005 + 2 * 0.005 + 2 * 0.01 + 0.029 + 2 * alpha * 100, rel=1e-9)
    names = dict(ev.contributions)
    assert names["S/零点/面内"] == pytest.approx(0.01) and names.get("S/零点/法向", 0) == pytest.approx(0, abs=1e-12)
    assert "S/P1 孔/孔距y" in names and "S/P2 孔/孔距y" in names           # 名字按方向，不按序号
    # 削边销处一点：零件绕削边销转，圆柱销孔的孔距和销间隙都不起作用；剩下零点面内、卡盘位置度、削边销孔 y 向孔距、零点转角
    m2 = J.measure(J.LOCATION, s.torsor(), [(200, 0, 0)], [(0, 1, 0)])
    assert J.evaluate(m2, s.sources).error_mm == pytest.approx(0.01 + 0.01 + 0.02 + 2 * alpha * 100, rel=1e-9)


def test_chain_tilt_for_high_features():
    """高处的要素受托盘倾斜影响：倾角 2z/s（z = 0.002，s = 200）× 高 100，y 向变动 2·(0.002·2/200)·100；
    只有一个卡盘时倾斜没有数据，高处要素判缺数据（不判通过）。"""
    s = _chain(0.5)
    m = J.measure(J.LOCATION, s.torsor(), [(100, 0, 100)], [(0, 1, 0)])
    names = dict(J.evaluate(m, s.sources).contributions)
    assert names["S/零点/倾斜1"] == pytest.approx(2 * (2 * 0.002 / 200) * 100, rel=1e-9)
    one = {"repeatability_mm": pv(0.005, "样例"), "repeatability_basis": pv("radial"), "repeatability_z_mm": pv(0.002, "样例"),
           "repeatability_angle_arcmin": pv(0.5, "样例"), "positions_mm": [[0, 0]]}
    cs = [Contact.make("s1", (-20, -30, 0), (0, 0, 1)), Contact.make("s2", (-20, 30, 0), (0, 0, 1)),
          Contact.make("s3", (220, 0, 0), (0, 0, 1))]
    s1 = J.Setup("T", cs + round_pin("P1", (0, 0, 5), (0, 0, 1)) + diamond_pin("P2", (200, 0, 5), (0, 0, 1), (-200, 0, 0)))
    A.add_layer_repeatability(s1, "零点", one, center=(100, 0, 0))
    ev = J.evaluate(J.measure(J.LOCATION, s1.torsor(), [(100, 0, 100)], [(0, 1, 0)]), s1.sources)
    assert ev.error_mm is None and any("倾斜" in x for x in ev.missing)
    # 低处要素不受倾斜影响：缺倾斜也算得出
    assert J.evaluate(J.measure(J.LOCATION, s1.torsor(), [(0, 0, 0)], [(0, 1, 0)]), s1.sources).error_mm is not None


def test_value_without_source_is_missing():
    cs = [Contact.make("s1", (-20, -30, 0), (0, 0, 1)), Contact.make("s2", (-20, 30, 0), (0, 0, 1)),
          Contact.make("s3", (220, 0, 0), (0, 0, 1))]
    rp = round_pin("P1", (0, 0, 5), (0, 0, 1))
    s = J.Setup("U", cs + rp + diamond_pin("P2", (200, 0, 5), (0, 0, 1), (-200, 0, 0)))
    src = A.add_hole_pitch(s, "孔", {"pitch_tolerance_mm": {"value": 0.01}}, [k.name for k in rp])
    assert all(x.half_mm is None and "出处" in x.missing for x in src)


# ---------------------------------------------------------------- 生成、F3、搬数据
def test_generated_elements_carry_layer_and_holding_force_is_not_clamping_force():
    hs = E.HoleSystem(50, 50, 12, "M12")
    plate = E.element("base_plate", system=hs, length_mm=200, width_mm=200, height_mm=30)
    assert plate["params"]["layer"]["value"] == "base"
    pin = E.element("locating_pin_round", system=hs, length_mm=20, width_mm=20, height_mm=30, pin_diameter_mm=12)
    assert pin["params"]["layer"]["value"] == "contact"
    assert set(E.KINDS) == set(E.LAYER)                   # 每个能生成的种类都有层，没有默认值
    tog = E.element("toggle_clamp", system=hs, length_mm=60, width_mm=40, height_mm=50)
    assert tog["params"]["layer"]["value"] == "holding"
    tog["params"]["holding_force_n"] = pv(2000.0, "样例：压杆最近处")
    assert elem_info(tog).force is None                 # 只有保持力：F3 拿不到夹紧力（判 unknown），不拿保持力顶替


def test_migration_tool(tmp_path):
    comp = {"category": "fixture_element", "params": {"element_kind": pv("vise"), "clamping_force_n": pv(20000.0)}}
    changed, notes = M.migrate(comp)
    assert changed and comp["params"]["layer"]["value"] == "base" and any("clamping_force_n" in n for n in notes)   # 虎钳按安装接口所在层
    assert M.migrate(comp)[0] is False                  # 再跑一次不改
    odd = {"category": "fixture_element", "params": {"element_kind": pv("magnetic_chuck")}}
    assert M.migrate(odd) == (False, ["种类 'magnetic_chuck' 不在层表里，layer 要人定"])
    assert M.migrate({"category": "fixture_element", "params": {"element_kind": pv("washer")}}) == (False, [])   # 通用紧固件不分层
    for f in (ROOT / "data" / "library" / "fixture_element").glob("*.json"):
        assert "layer" in json.loads(f.read_text(encoding="utf-8"))["params"]
