"""AI 起草 F11 部分（细则-F11 决定 7，fea-draft/6）：螺栓连接、按面温度、疲劳设置的核对。纯函数，不调用模型。

规矩与其余起草相同：每个数要在原话里逐字出现、紧跟单位；原话没给的必要数（扭矩系数 K、表面系数、尺寸系数）只追问，不补。
- 螺栓：规格“M8”只用来查粗牙应力截面积（Bossard F.004 表，analysis/common/bolt_classes.yaml），不估螺距；
  螺纹一侧每个孔（特征）一颗螺栓，原话说了颗数要对得上；拧紧力矩要配扭矩系数 K；螺栓材料只用来取钢的弹性常数：
  按 ISO 898-1，8.8 级为调质中碳钢、10.9 / 12.9 级为调质合金钢，取材料库的 45-QT / 42CrMo-QT；没说性能等级 → 追问。
- 按面温度：单位只认 ℃（°C），K 不收（易与温差混）。
- 疲劳：载荷怎么变按原话的词（正反转 / 往复 → 对称循环；启停 / 从零到 → 脉动）；循环次数直接给，或“每天 N 次、要 Y 年”
  按每年 365 天算；表面系数、尺寸系数必须原话给出。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from analysis.fea.bolts import CLASS_MATERIAL

CLASSES = ("4.6", "4.8", "5.6", "5.8", "6.8", "8.8", "9.8", "10.9", "12.9")
REVERSED_WORDS = ("正反转", "往复", "正负交替", "交变", "对称循环", "来回", "fully reversed", "reversed", "reciprocat", "back and forth")
PULSATING_WORDS = ("启停", "从零", "从 0", "脉动", "零到", "pulsating", "zero to", "start-stop", "on-off")
DAYS_PER_YEAR = 365


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").casefold()


def _num_in(quote: str, value: float):
    """value 在 quote 里作为一个完整的数出现：返回其后的文字（找单位），否则 None"""
    q = _nfkc(quote)
    for m in re.finditer(r"(?<![\d.])[+\-]?\d+(?:\.\d+)?(?![\d.])", q):
        if abs(float(m.group()) - float(value)) <= 1e-9 * max(1.0, abs(float(value))):
            return q[m.end():]
    return None


def _count(v: Any, statement: str, in_statement) -> tuple[float | None, str | None]:
    """无量纲的数（颗数、系数、次数）：引用在原话里、数在引用里。次数允许“万 / 亿 / million”紧跟"""
    if not isinstance(v, dict) or not isinstance(v.get("value"), (int, float)) or isinstance(v.get("value"), bool):
        return None, "没有数值"
    if not in_statement(v.get("quote"), statement):
        return None, f"数值的引用“{v.get('quote')}”不在原话里"
    rest = _num_in(v["quote"], v["value"])
    if rest is None:
        return None, f"数值 {v['value']} 不在引用“{v['quote']}”里（不采用编造或换算过的数）"
    mult = 1.0
    r = rest.lstrip()
    if r.startswith("万"):
        mult = 1e4
    elif r.startswith("亿"):
        mult = 1e8
    elif r.startswith("million"):
        mult = 1e6
    return float(v["value"]) * mult, None


def bolt(it: dict, k: int, by_part: dict, bid: dict, statement: str, in_statement, value_with_unit, feat_line) -> tuple[list, dict | None, list]:
    """一项 bolt → (连接列表, 依据, 追问)。不通过时连接列表为空，追问说明缺什么"""
    from analysis.fea import bolts as BT
    q = it["quote"]
    asks: list[str] = []
    kb, fa, fb = it.get("part_b"), it.get("features") or [], it.get("features_b") or []
    if kb not in by_part or kb == k or not fa or not fb or any(f not in by_part[k]["ids"] for f in fa) \
            or any(f not in by_part[kb]["ids"] for f in fb):
        return [], None, [f"“{q}”：螺栓头压在哪个零件的哪个面上、拧进哪个零件的哪几个螺纹孔？"]
    size = it.get("size") or {}
    m = re.search(r"\bm\s*(\d+)\b", _nfkc(size.get("quote") or ""))
    if not in_statement(size.get("quote"), statement) or not m or (size.get("value") is not None and int(m.group(1)) != size.get("value")):
        return [], None, [f"“{q}”的螺栓是什么规格（M6、M8……）？"]
    spec = f"M{m.group(1)}"
    area = BT.coarse_stress_area(spec)
    if area is None:
        return [], None, [f"螺栓规格 {spec} 的应力截面积查不到（表里是 M3–M24 粗牙），请给出应力截面积（mm²）"]
    # 螺纹一侧：每个孔一颗螺栓；选了孔组（hole_pattern）的按组里每个孔面各一颗
    holes = []
    for f in fb:
        x = by_part[kb]["ids"][f]
        if x.get("type") == "hole_pattern":
            holes += [(f, [face]) for face in x.get("faces") or []]
        elif x.get("type") in ("bore", "end_face", "shoulder"):
            holes.append((f, sorted(x.get("faces") or [])))
        else:
            return [], None, [f"“{q}”的螺纹一侧要选螺纹孔（孔 / 孔组）：{f} 不是孔"]
    n_feat = len(holes)
    if it.get("count"):
        n, why = _count(it["count"], statement, in_statement)
        if why or n != n_feat:
            return [], None, [f"“{q}”说的螺栓颗数与选的螺纹孔数（{n_feat} 个）对不上：这几颗螺栓分别拧在哪几个孔里？"]
    cls = str(it.get("property_class") or "")
    if cls not in CLASSES or not in_statement(it.get("property_class_quote"), statement) or cls not in _nfkc(it.get("property_class_quote") or ""):
        return [], None, [f"“{q}”的螺栓性能等级是多少（8.8、10.9、12.9）？"]
    rec_base: dict[str, Any] = {"nominal_diameter_mm": float(m.group(1)), "stress_area_mm2": area, "property_class": cls}
    if cls not in CLASS_MATERIAL:
        return [], None, [f"{cls} 级螺栓用什么钢（材料库牌号）？"]
    rec_base["material"] = CLASS_MATERIAL[cls]
    notes = [f"{spec} 粗牙应力截面积 {area:g} mm²（Bossard F.004 表）",
             f"螺栓材料只取钢的弹性常数：{cls} 级按 ISO 898-1 为调质{'中碳钢' if cls == '8.8' else '合金钢'}，取 {CLASS_MATERIAL[cls]}"]
    if it.get("magnitude"):
        f0, why = value_with_unit(it["magnitude"], statement, "force_n")
        if why:
            return [], None, [f"“{q}”的预紧力是多少（带单位）？"]
        rec_base["preload_n"] = f0
    elif it.get("torque"):
        t, why = value_with_unit(it["torque"], statement, "torque_nm")
        if why:
            return [], None, [f"“{q}”的拧紧力矩是多少（带单位）？"]
        kk, why = _count(it.get("torque_coefficient"), statement, in_statement)
        if why or kk is None or not 0 < kk < 1:
            return [], None, [f"“{q}”给了拧紧力矩：换算预紧力要扭矩系数 K（F = T /(K·d)，与润滑、表面处理有关），K 是多少？"]
        rec_base.update(tightening_torque_nm=t, torque_coefficient=kk)
    else:
        return [], None, [f"“{q}”的预紧力（或拧紧力矩和扭矩系数 K）是多少？"]
    head_faces, why = _head_faces(fa, by_part[k]["ids"], [by_part[kb]["ids"][f] for f in fb], by_part[kb]["ids"])
    if why:
        return [], None, [f"“{q}”：{why}"]
    if any(by_part[k]["ids"][x].get("type") in ("bore", "hole_pattern") for x in fa):
        notes.append("螺栓头压着的面按光孔开口的那个端面取（离螺纹一侧远的一端）")
    conns = []
    for j, (_f, faces) in enumerate(holes, 1):
        conns.append({"type": "bolt", "id": f"bolt{j}" if n_feat > 1 else "bolt", "head": {"body": bid[k], "faces": head_faces},
                      "thread": {"body": bid[kb], "faces": faces}, **rec_base})
    basis = {"source": "statement", "quote": q[:200], "note": "；".join(notes),
             "features": [feat_line(f, by_part[k]["ids"][f]) for f in fa] + [feat_line(f, by_part[kb]["ids"][f]) for f in fb]}
    return conns, basis, asks


def _bores(feats: list[dict], table: dict) -> list[dict]:
    """孔组展开成组里各个孔（同零件的 bore 特征）"""
    out = []
    for x in feats:
        if x.get("type") == "hole_pattern":
            out += [b for b in table.values() if b.get("type") == "bore" and set(b.get("faces") or []) & set(x.get("faces") or [])]
        elif x.get("type") == "bore":
            out.append(x)
    return out


def _head_faces(fa: list[str], table: dict, thread_feats: list[dict], thread_table: dict) -> tuple[list[int], str | None]:
    """螺栓头一侧的面。选的是端面就用它；选的是光孔（或孔组）时，取光孔开口、离螺纹一侧远的那个端面——
    孔轴要沿 ±x/±y/±z，且头部零件朝那边的端面只有一个，否则追问（不猜）"""
    feats = [table[f] for f in fa]
    holes = [x for x in feats if x.get("type") in ("bore", "hole_pattern")]
    if not holes:
        return sorted({f for x in feats for f in x.get("faces") or []}), None
    if len(holes) != len(feats):
        return [], "螺栓头压着的面要么选端面，要么选光孔，不要混着选"
    hb, tb = _bores(holes, table), _bores(thread_feats, thread_table)
    if not hb or not tb or any("axis" not in b or "axis_origin" not in b for b in hb + tb):
        return [], "螺栓头压在哪个端面上？（选盖板上螺栓头那一侧的端面）"
    ax = [abs(v) for v in hb[0]["axis"]]
    i = max(range(3), key=lambda j: ax[j])
    if ax[i] < 0.999:
        return [], "光孔的轴不沿 x、y、z 轴：螺栓头压在哪个端面上？"
    dz = sum(b["axis_origin"][i] for b in hb) / len(hb) - sum(b["axis_origin"][i] for b in tb) / len(tb)
    if abs(dz) < 1e-6:
        return [], "螺栓头压在哪个端面上？（光孔和螺纹孔在同一高度，分不出头部在哪一端）"
    side = "+" if dz > 0 else "-"
    ends = [x for x in table.values() if x.get("type") == "end_face" and x.get("axis") == "xyz"[i] and x.get("side") == side]
    if len(ends) != 1:
        return [], f"螺栓头压在哪个端面上？（头部零件朝 {side}{'xyz'[i]} 的端面有 {len(ends)} 个）"
    return sorted(ends[0]["faces"]), None


def face_temperature(it: dict, statement: str, in_statement) -> tuple[float | None, str | None]:
    """按面温度的数值：在引用里、紧跟 ℃ / °C（K 不收）"""
    v = it.get("temperature")
    if not isinstance(v, dict) or not isinstance(v.get("value"), (int, float)):
        return None, "没有数值"
    if not in_statement(v.get("quote"), statement):
        return None, f"数值的引用“{v.get('quote')}”不在原话里"
    rest = _num_in(v["quote"], v["value"])
    if rest is None:
        return None, f"数值 {v['value']} 不在引用“{v['quote']}”里"
    r = rest.lstrip()
    if not r.startswith(("°c", "度", "摄氏")):
        return None, "温度要写明 ℃（°C）"
    return float(v["value"]), None


def fatigue(ft: Any, statement: str, in_statement) -> tuple[dict | None, list[str], str]:
    """疲劳设置 → (fatigue 字段, 追问, 依据说明)。缺必要数时 fatigue 为 None"""
    if not isinstance(ft, dict):
        return None, [], ""
    asks, notes = [], []
    lq = ft.get("loading_quote") or ""
    lw = ft.get("loading")
    ok_q = in_statement(lq, statement)
    words = {"fully_reversed": REVERSED_WORDS, "pulsating": PULSATING_WORDS}.get(lw, ())
    if not ok_q or not any(_nfkc(w) in _nfkc(lq) for w in words):
        asks.append("疲劳载荷怎么变：正负交替（正反转、往复），还是从零到最大（启停）？")
    cyc = None
    if ft.get("cycles"):
        cyc, why = _count(ft["cycles"], statement, in_statement)
        if why:
            asks.append("要求的循环次数是多少？")
    elif ft.get("per_day") and ft.get("years"):
        a, w1 = _count(ft["per_day"], statement, in_statement)
        y, w2 = _count(ft["years"], statement, in_statement)
        if w1 or w2:
            asks.append("要求的循环次数是多少（或每天多少次、要用几年）？")
        else:
            cyc = a * DAYS_PER_YEAR * y
            notes.append(f"循环次数 = 每天 {a:g} 次 × {DAYS_PER_YEAR} 天 × {y:g} 年 = {cyc:.4g} 次")
    else:
        asks.append("要求的循环次数是多少（或每天多少次、要用几年）？")
    fac = {}
    for key, name, hint in (("surface_factor", "表面系数", "按表面加工方式和材料强度查，如磨削、精车"),
                            ("size_factor", "尺寸系数", "按危险截面尺寸查")):
        v, why = _count(ft.get(key), statement, in_statement)
        if why or v is None or not 0 < v <= 1:
            asks.append(f"疲劳的{name}是多少（0～1，{hint}）？")
        else:
            fac[key] = v
    if asks:
        return None, asks, ""
    out = {"loading": lw, "cycles_required": cyc, "surface_factor": fac["surface_factor"], "size_factor": fac["size_factor"]}
    return out, [], "；".join([f"载荷怎么变按原话“{lq[:60]}”"] + notes)
