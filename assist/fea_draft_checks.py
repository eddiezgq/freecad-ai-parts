"""AI 起草算例的补充核对（ADR-0212 F9-2）：合规但可能选错的提议，只产生追问，不拒绝。

`assist.fea_draft.verify` 逐项看“引用在不在原话里、数在不在引用里、特征类型合不合这一项”，看不出四类错：
同类的近邻特征选错、数值或方向的引用张冠李戴、原话里的一项根本没起草、说了“两处”却只选了一处。

C1 引用与特征对照：引用里写了 Ø 直径、“x/y/z = 值”的坐标、“-z 面”的朝向、“端面 / 轴段 / 孔 / 台阶”的种类，所选特征要对得上；
C2 引用就近：数值、方向、阶数的引用要落在这一项自己的引用里，不能借别的句子；
C3 条款覆盖：原话里每一个说支承、载荷、分析要求的分句，都要有一项（采用的或被拒后变成追问的）引用到它；
C4 个数对照：引用里说了“两处、四条边、两根”，同一引用的各项所选特征（或面、边、顶点）的个数要对得上；
C5 径向力：引用说径向力、选的是轴段或孔，却起草成均布力的，追问是否按轴承载荷加。

C1–C3 移植自《有限元方法与 AI》第 48 章原型 `mini-fem/ch48_draft/extra_checks.py`；C4 是该章 48.8.2 节提出的补充。
都是启发式：宁可多问一句，也不替人改。纯函数，不联网、不调用 LLM。

feats：{"F3": {"type", "diameter_mm"?, "bbox": [x0, y0, z0, x1, y1, z1]?, "axis"?, "side"?, "n": 面/边/顶点个数}}
"""
from __future__ import annotations

import re
import unicodedata

import numpy as np

TOL = 0.05                                     # 坐标、直径的容差（mm）：特征清单本身保留到 0.1 mm 以内
KIND_WORDS = {"end_face": ("端面", "end face"), "shoulder": ("台阶", "轴肩", "shoulder"),
              "shaft_segment": ("轴段", "花键段", "轴承位", "shaft segment", "journal"), "bore": ("孔", "bore", "hole")}
# 不用单字“支”：书第 48.8.3 节，“L 形支架”的“支”被当成了支承
ACTION_WORDS = ("固定", "简支", "铰支", "支承", "支撑", "支座", "限制", "力", "扭矩", "压力", "载荷", "频率", "模态", "重力", "自重",
                "fix", "support", "constrain", "load", "force", "torque", "moment", "pressure", "frequenc", "gravity")
# 构件的名称不是支承条件：“简支梁 BM-SS”“固定板”里的词去掉后再看分句说没说支承、载荷
NOUN_COMPOUND = re.compile(r"(简支|铰支|固定|支承|支撑)(梁|板|架)|(simplysupported|fixed|pinned)(beam|plate|frame)")
MIN_COMMON = 6                                  # 分句与引用至少共有这么长的一段，才算引用到
CN_NUM = {"两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "八": 8}
EN_NUM = {"two": 2, "both": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8}
WHERE = ("faces", "edges", "vertices")


def norm(t: str | None) -> str:
    t = unicodedata.normalize("NFKC", t or "").replace("−", "-").replace("–", "-")
    return re.sub(r"\s+", "", t).casefold()


def diameters(q: str) -> list[float]:
    return [float(m) for m in re.findall(r"[Øø⌀]\s*(\d+(?:\.\d+)?)", unicodedata.normalize("NFKC", q or ""))]


def coords(q: str) -> list[tuple[int, float]]:
    t = unicodedata.normalize("NFKC", q or "").replace("−", "-").casefold()
    return [("xyz".index(a), float(v)) for a, v in re.findall(r"(?<![a-z])([xyz])\s*=\s*([+\-]?\d+(?:\.\d+)?)", t)]


def sides(q: str) -> list[tuple[str, str]]:
    """“-z 面”“+x face”：朝向写明的面"""
    t = unicodedata.normalize("NFKC", q or "").replace("−", "-").casefold()
    return re.findall(r"([+\-])\s*([xyz])\s*(?:面|face)", t)


def kinds(q: str) -> set[str]:
    t = norm(q)
    return {k for k, ws in KIND_WORDS.items() if any(norm(w) in t for w in ws)}


def counts(q: str) -> list[int]:
    """“两处、四条边、两根柱脚、both seats”：引用里说的个数（“两个工况”“前 4 阶”不算）"""
    t = unicodedata.normalize("NFKC", q or "").casefold()
    out = [CN_NUM[a] for a in re.findall(r"([两二三四五六八])\s*(?:处|根|条|只|端|个(?!工况|方向|阶))", t)]
    out += [EN_NUM[a] for a in re.findall(r"\b(two|both|three|four|five|six|eight)\b", t)]
    return out


def feature_table(parts: list[dict]) -> dict:
    """给核对用的特征表：实体零件的特征从它的面算包围盒（与特征清单同法），壳、梁的特征自带包围盒"""
    out = {}
    for p in parts:
        faces = {f["id"]: f for f in p["recog"]["faces"]}
        for fid, x in p["ids"].items():
            y = {k: x[k] for k in ("type", "diameter_mm", "axis", "side") if k in x}
            bb = [faces[i]["bbox"] for i in x.get("faces") or [] if i in faces] or ([x["bbox"]] if "bbox" in x else [])
            if bb:
                y["bbox"] = [float(v) for v in np.min([b[:3] for b in bb], axis=0)] + \
                    [float(v) for v in np.max([b[3:] for b in bb], axis=0)]
            y["n"] = sum(len(x.get(w) or ()) for w in WHERE)
            out[fid] = y
    return out


def c1_feature(item: dict, feats: dict, pool: list[str] | None = None) -> list[str]:
    """引用里的直径、坐标、朝向、面的种类与所选特征对照；返回不符的说明。
    pool：同一引用、同一类型的各项合起来选的特征（AI 把“左下节点（x = 0）和右下节点（x = 1000）铰支”拆成两项时，
    坐标对照看合起来的；不给就只看这一项）。pool 为空表（[]）时不做坐标对照（同组的另一项已经做过）"""
    q, out = item.get("quote") or "", []
    if item.get("features_b"):
        return _c1_two_sided(item, feats)
    chosen = [(f, feats[f]) for f in item.get("features") or [] if f in feats]
    near = chosen if pool is None else [(f, feats[f]) for f in pool if f in feats]
    ds = diameters(q)
    for f, x in chosen:
        if ds and "diameter_mm" in x and not any(abs(d - x["diameter_mm"]) <= TOL for d in ds):
            out.append(f"{f} 是 Ø{x['diameter_mm']:g}，引用里说的是 Ø{'/'.join(f'{d:g}' for d in ds)}")
    for ax, v in coords(q):
        hit = [f for f, x in near if "bbox" in x and x["bbox"][ax] - TOL <= v <= x["bbox"][ax + 3] + TOL]
        if near and not hit:
            out.append(f"引用里说 {'xyz'[ax]} = {v:g}，所选特征 {'、'.join(f for f, _ in near)} 都不在那里")
    for s, a in sides(q):
        for f, x in chosen:
            if x.get("type") == "end_face" and (x.get("axis"), x.get("side")) != (a, s):
                out.append(f"引用里说 {s}{a} 面，{f} 朝 {x.get('side')}{x.get('axis')}")
    ks = kinds(q)
    if ks:
        for f, x in chosen:
            if x.get("type") in KIND_WORDS and x["type"] not in ks:
                out.append(f"引用里说的是{'、'.join(KIND_WORDS[k][0] for k in sorted(ks))}，{f} 是{KIND_WORDS[x['type']][0]}")
    return out


def _c1_two_sided(item: dict, feats: dict) -> list[str]:
    """连着两个零件的项（绑定、螺栓，细则-F11）：引用常常同时说两侧（“端盖 -z 面和壳体 +z 面”“螺栓拧在螺纹孔里”），
    两侧的特征合起来对照——说到的朝向、种类，两侧合起来有一个对上就行；直径仍逐个对照"""
    q, out = item.get("quote") or "", []
    chosen = [(f, feats[f]) for f in (item.get("features") or []) + (item.get("features_b") or []) if f in feats]
    ds = diameters(q)
    if ds:
        dia = [(f, x) for f, x in chosen if "diameter_mm" in x]
        if dia and not any(abs(d - x["diameter_mm"]) <= TOL for d in ds for _, x in dia):
            out.append(f"{'、'.join(f for f, _ in dia)} 的直径与引用里说的 Ø{'/'.join(f'{d:g}' for d in ds)} 都不符")
    ends = [(f, x) for f, x in chosen if x.get("type") == "end_face"]
    for s, a in sides(q):
        if ends and not any((x.get("axis"), x.get("side")) == (a, s) for _, x in ends):
            out.append(f"引用里说 {s}{a} 面，所选的 {'、'.join(f for f, _ in ends)} 都不朝那边")
    ks = kinds(q)
    kind = lambda x: "bore" if x.get("type") == "hole_pattern" else x.get("type")  # 孔组也是孔
    typed = [(f, x) for f, x in chosen if kind(x) in KIND_WORDS]
    if ks and typed and not any(kind(x) in ks for _, x in typed):
        out.append(f"引用里说的是{'、'.join(KIND_WORDS[k][0] for k in sorted(ks))}，所选的 {'、'.join(f for f, _ in typed)} 都不是")
    return out


LABEL = {"magnitude": "大小", "n_modes": "阶数"}


def c2_nearby(item: dict) -> list[str]:
    """数值、方向、阶数的引用要在这一项自己的引用里"""
    q, out = norm(item.get("quote")), []
    for key in ("magnitude", "n_modes"):
        v = item.get(key)
        if isinstance(v, dict) and v.get("quote") and norm(v["quote"]) not in q:
            out.append(f"{LABEL[key]}的引用“{v['quote']}”不在这一项的引用里")
    dq = item.get("direction_quote")
    if dq and norm(dq) not in q:
        out.append(f"方向的引用“{dq}”不在这一项的引用里")
    return out


RADIAL_WORDS = ("径向", "radial")
CYLINDER = ("shaft_segment", "bore")


def c5_radial(item: dict, feats: dict) -> list[str]:
    """引用说径向力、选的是圆柱面（轴段、孔），却用了均布力：径向力通常经配合件只压一侧，按轴承载荷加"""
    if item.get("type") != "force" or not any(norm(w) in norm(item.get("quote")) for w in RADIAL_WORDS):
        return []
    cyl = [f for f in item.get("features") or [] if feats.get(f, {}).get("type") in CYLINDER]
    if not cyl:
        return []
    return [(f"引用说的是径向力，所选 {'、'.join(cyl)} 是圆柱面，起草成了均布在整个圆柱面上的力；"
             "经轴承、销、齿轮传来的径向力一般按轴承载荷加（只压一侧）")]


def c4_count(items: list[dict], feats: dict) -> list[tuple[int, str]]:
    """同一引用、同一类型的各项合起来数所选特征；引用里说的个数与特征个数、面（边、顶点）个数都不等时提出"""
    groups: dict[tuple, list[int]] = {}
    for i, it in enumerate(items):
        if it.get("features") and not it.get("features_b"):     # 螺栓颗数与螺纹孔数由起草核对自己比（细则-F11）
            groups.setdefault((it.get("type"), norm(it.get("quote"))), []).append(i)
    out = []
    for idx in groups.values():
        ns = counts(items[idx[0]].get("quote"))
        if not ns:
            continue
        fids = [f for i in idx for f in items[i]["features"] if f in feats]
        geo = sum(feats[f].get("n", 1) for f in fids)
        if not any(n in (len(fids), geo) for n in ns):
            out.append((idx[0], f"引用里说的是 {'/'.join(map(str, ns))} 处，所选特征 {'、'.join(fids)} 共 {len(fids)} 个"))
    return out


def clauses(statement: str) -> list[str]:
    parts = re.split(r"[，。；;：:、]|,(?!\d)|\.(?!\d)", statement)
    return [p.strip() for p in parts if p and p.strip()]


def _common(a: str, b: str) -> int:
    """最长公共子串长度"""
    best, prev = 0, [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def c3_coverage(statement: str, quotes: list[str | None], words=ACTION_WORDS) -> list[str]:
    """说支承、载荷、分析要求的分句，没有被任何一项的引用引到的，列出来"""
    out = []
    for c in clauses(statement):
        n = norm(c)
        if not any(norm(w) in NOUN_COMPOUND.sub("", n) for w in words):
            continue
        if not any(_common(n, norm(q)) >= min(MIN_COMMON, len(n)) for q in quotes if q):
            out.append(c)
    return out


SUB_QUOTES = ("size", "count", "property_class_quote", "torque", "torque_coefficient", "temperature",   # 细则-F11
              "loading_quote", "cycles", "per_day", "years", "surface_factor", "size_factor")


def _sub_quotes(objs: list) -> list[str]:
    """项里各个数自己的引用（螺栓的规格、颗数、力矩、K，温度，疲劳的次数、系数……）也算覆盖了原话"""
    out = []
    for o in objs:
        if not isinstance(o, dict):
            continue
        for k in SUB_QUOTES:
            v = o.get(k)
            q = v.get("quote") if isinstance(v, dict) else v if k.endswith("_quote") else None
            if isinstance(q, str) and q:
                out.append(q)
    return out


def check(tool_input: dict, statement: str, feats: dict, words=ACTION_WORDS) -> list[dict]:
    """返回应当追问的核对结果：[{"check": "C1"…"C5", "item": 序号或 None, "quote", "message", "question"}]"""
    items = [it for it in tool_input.get("items") or [] if isinstance(it, dict)]
    out = []

    def add(code, i, msg):
        q = items[i].get("quote") if i is not None else None
        ask = (f"请核对“{q}”：{msg}。所选的面对吗？" if code in ("C1", "C4") else
               f"请核对“{q}”：{msg}。按轴承载荷加吗？" if code == "C5" else
               f"请核对“{q}”：{msg}。这一项的数和方向是这句话里的吗？" if code == "C2" else
               f"原话“{msg}”没有起草成任何一项：它要求什么（作用在哪、多大）？")
        out.append({"check": code, "item": i, "quote": q, "message": msg, "question": ask[:300]})

    group: dict[tuple, list[int]] = {}
    for i, it in enumerate(items):
        group.setdefault((it.get("type"), norm(it.get("quote"))), []).append(i)
    for i, it in enumerate(items):
        idx = group[(it.get("type"), norm(it.get("quote")))]
        pool = [f for j in idx for f in items[j].get("features") or []] if i == idx[0] else []
        for m in c1_feature(it, feats, pool):
            add("C1", i, m)
        for m in c2_nearby(it):
            add("C2", i, m)
        for m in c5_radial(it, feats):
            add("C5", i, m)
    for i, m in c4_count(items, feats):
        add("C4", i, m)
    quotes = [it.get("quote") for it in items] + [c.get("quote") for c in tool_input.get("load_cases") or [] if isinstance(c, dict)] \
        + [c.get("quote") for c in tool_input.get("combinations") or [] if isinstance(c, dict)] \
        + [b.get(k) for b in tool_input.get("bodies") or [] if isinstance(b, dict) for k in ("material_quote",)] \
        + _sub_quotes(items) + _sub_quotes([tool_input.get("fatigue")])
    for c in c3_coverage(statement, quotes, words):
        add("C3", None, c)
    return out
