"""报告解释的逐句核对（ADR-0212 F9-5、F9-6）：AI 写的句子与结果文件对照，判真假、标“已核对 / 须核对”。

移植自《有限元》书 `mini-fem/ch49_claims/claims.py`（第 49 章原型），并补上问渠有限元报告要用的几处：
英文报告的叫法、安全系数原因按事实里的原文比、复述核查说明也算复述、逐句标记（F9-6）。

每句的发现是 (结论, 类别, 说明)，结论是 "ok"（程序核对为真）、"bad"（与结果文件不符，整段退回）、
"human"（事实清单里没有，交给人核对）。

- K1 关系：同一句里的占位符被说成“随加密增大 / 减小”“很接近”“高于 / 低于”——按数值判；
- K2 核查结论：一个分句点名整体、某分析步或某项核查并说“通过 / 没通过 / 未知”——与结果文件比；
- K3 绑定：占位符前最近的量名（应力、位移、频率、转速、强度）要在这个事实的说明里；
- K4 安全系数：说不给安全系数并说原因时，原因要是事实里的原因；
- K5 无依据：位置、标准编号、外推（不会共振、寿命、疲劳）、推测、原因——事实清单里没有，交给人核对；
- K0 复述：不含占位符、与事实里某条局限或核查说明有一段相同文字的句子，算复述事实。

结构化断言（`assert_claim`）：AI 不写关系句，交 {"rel", "keys", "than"?}，程序判真才按模板写成句子。纯函数，不联网、不调用 LLM。
"""

from __future__ import annotations

import re
from itertools import pairwise

PLACE = re.compile(r"\{\{\s*([A-Za-z0-9_.\-]+)\s*\}\}")
TOL_CLOSE = 0.05            # “很接近”：相对差 ≤ 5 %（与网格收敛核查的门槛同值）
UP = re.compile(r"增大|增加|升高|变大|上升|越.{0,4}越大|\brose\b|\bgrew\b|\bgrows?\b|\bincreas|\brising\b", re.IGNORECASE)
DOWN = re.compile(r"减小|减少|降低|变小|下降|越.{0,4}越小|\bfell\b|\bdecreas|\bdropp", re.IGNORECASE)
CLOSE = re.compile(r"相差很小|差别很小|很接近|非常接近|相距很近|相近|基本一致|几乎不变|几乎不随|基本不变|\bagree\b|\bclose to each other\b"
                   r"|\bvery close\b|\bnearly equal\b|\bessentially the same\b|\bnearly unchanged\b|\bbarely change", re.IGNORECASE)
GT = re.compile(r"高于|大于|超过|超出|\bexceeds?\b|\babove\b|\bhigher than\b|\bgreater than\b", re.IGNORECASE)
LT = re.compile(r"低于|小于|不到|\bbelow\b|\blower than\b|\bless than\b", re.IGNORECASE)
NEG = re.compile(r"不|未|没有|无|\bnot\b|\bno\b|n't", re.IGNORECASE)
QTY = [("应力", r"应力|\bstress"), ("位移", r"位移|\bdisplacement"), ("转速", r"转速|\brpm\b|\bspeed"),
       ("频率", r"频率|\bfrequenc"), ("强度", r"强度|\bstrength"), ("安全系数", r"安全系数|\bsafety factor")]
ITEMS = [("反力平衡", r"反力平衡|reaction balance"), ("网格质量", r"网格质量|mesh quality"),
         ("网格收敛（最大应力）", r"(应力|stress)[^，,；;。]*?(收敛|converg)|(收敛|converg)[^，,；;。]*?(应力|stress)"),
         ("网格收敛（最大位移）", r"(位移|displacement)[^，,；;。]*?(收敛|converg)|(收敛|converg)[^，,；;。]*?(位移|displacement)")]
BOTH_CONV = re.compile(r"两项(?:网格)?收敛|\bboth mesh-convergence\b|\bboth (?:mesh )?convergence\b", re.IGNORECASE)
OVERALL = re.compile(r"整体可信度|总体可信度|\boverall credibility\b|\boverall\b", re.IGNORECASE)
V_FAIL = re.compile(r"不通过|\bfail(ed|s)?\b", re.IGNORECASE)
V_NOTPASS = re.compile(r"未通过|没有通过|没通过|未能通过|did not pass|didn't pass|not passed|has not passed|have not passed", re.IGNORECASE)
V_UNKNOWN = re.compile(r"未知|\bunknown\b", re.IGNORECASE)
V_PASS = re.compile(r"通过|\bpassed\b|\bpass(es)?\b", re.IGNORECASE)
SF = re.compile(r"安全系数|safety factor", re.IGNORECASE)
SF_NOT = re.compile(r"不给|未给|没有给|不给出|未给出|没有算|不算|not given|no safety factor|is not provided|not reported|withheld", re.IGNORECASE)
CAUSE = re.compile(r"原因|因为|由于|(?<![原因])因(?!此|而|素|数)|\breason\b|\bbecause\b|\bsince\b|\bdue to\b|\bas a result of\b|\bcaused by\b", re.IGNORECASE)
WHERE = re.compile(r"出现在|位于|集中在|发生在|处于|\blocated at\b|\boccurs? at\b|\boccurs? in\b|\bis at the\b|\blies at\b", re.IGNORECASE)
ASK = re.compile(r"核对|定位|确认|检查|查明|\blocate\b|\bcheck\b|\bconfirm\b|\breview\b|\bverify\b", re.IGNORECASE)
STANDARD = re.compile(r"\b(GB|GB/T|JB|ISO|ASME|EN|DIN|JIS|ASTM|API|AWS|FKM|VDI)\s?[0-9]|标准|规范|\bcode requirement|\bstandard\b", re.IGNORECASE)
EXTRAP = re.compile(r"不会(?:发生|出现|产生)?|不致|必然|一定会|将会|寿命|疲劳|共振|失效|断裂|破坏|\bwill not\b|\bwon't\b|\bnever\b"
                    r"|\bfatigue\b|\bresonan|\bservice life\b|\bfailure\b|\bfracture\b", re.IGNORECASE)
GUESS = re.compile(r"疑似|可能|估计|推测|似乎|大概|多半|\bsuggests?\b|\bmay\b|\bmight\b|\blikely\b|\bprobably\b|\bappears? to\b|\bpossibl", re.IGNORECASE)


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？!?])|(?<=\.)\s+(?=[^\s\d])", text or "")
    return [p.strip() for p in parts if p and p.strip()]


def clauses(s: str) -> list[str]:
    return [c for c in re.split(r"[，,；;]", s) if c.strip()]


# ---------------------------------------------------------------- 事实摘要


def summary(result: dict) -> dict:
    """从结果文件整理核对要用的事实：{facts, overall, steps, items, sf_withheld, limits, texts}"""
    from assist import fea_report as R

    d = result.get("data") or {}
    items, steps, withheld, texts = [], {}, {}, []
    for st in d.get("steps") or []:
        tr = st.get("trust") or {}
        if tr.get("verdict"):
            steps[str(st.get("id"))] = tr["verdict"]
        for it in tr.get("items") or []:
            items.append({"step": st.get("id"), "name": it.get("name", ""), "verdict": it.get("verdict")})
            if it.get("text"):
                texts.append(it["text"])
        if st.get("safety_factor") is None and st.get("safety_factor_withheld"):
            withheld[str(st.get("id"))] = st["safety_factor_withheld"]
    return {"facts": R.facts(result), "overall": d.get("trust_verdict") or "unknown", "steps": steps, "items": items,
            "sf_withheld": withheld, "limits": list(result.get("limitations") or []), "texts": texts}


# ---------------------------------------------------------------- K1–K5


def _vals(keys, facts):
    return [facts[k]["value"] for k in keys if k in facts]


def _series(keys):
    """同一组网格收敛的各层（键形如 s1.conv2.level0）"""
    g: dict[str, list] = {}
    for k in keys:
        m = re.match(r"(.+\.conv\d+)\.level(\d+)$", k)
        if m:
            g.setdefault(m.group(1), []).append((int(m.group(2)), k))
    return {s: [k for _, k in sorted(v)] for s, v in g.items() if len(v) >= 2}


def _spread(v):
    top = max(abs(x) for x in v)
    return (max(v) - min(v)) / top if top else 0.0


def k1_relation(s: str, facts: dict) -> list[tuple]:
    out, keys = [], [k for k in PLACE.findall(s) if k in facts]
    ser = _series(keys)
    up, down, close = UP.search(s), DOWN.search(s), CLOSE.search(s)
    for ks in ser.values():
        v = _vals(ks, facts)
        if up and not NEG.search(s[:up.start()][-6:]):
            ok = all(b > a for a, b in pairwise(v))
            out.append(("ok" if ok else "bad", "关系", f"说各层“增大”：{' → '.join(f'{x:.4g}' for x in v)}"))
        elif down and not NEG.search(s[:down.start()][-6:]):
            ok = all(b < a for a, b in pairwise(v))
            out.append(("ok" if ok else "bad", "关系", f"说各层“减小”：{' → '.join(f'{x:.4g}' for x in v)}"))
    if close and len(keys) >= 2:
        for ks in list(ser.values()) or [keys]:
            sp = _spread(_vals(ks, facts))
            out.append(("ok" if sp <= TOL_CLOSE else "bad", "关系", f"说“很接近”：相对差 {sp:.2%}（门槛 {TOL_CLOSE:.0%}）"))
    for c in clauses(s):
        ks = [k for k in PLACE.findall(c) if k in facts]
        if len(ks) != 2:
            continue
        a, b = (facts[k]["value"] for k in ks)
        mid = c[c.index("{{" + ks[0]):c.rindex("{{" + ks[1])]
        if GT.search(mid) and not NEG.search(mid):
            out.append(("ok" if a > b else "bad", "关系", f"说 {ks[0]} 高于 {ks[1]}：{a:.4g} 对 {b:.4g}"))
        elif LT.search(mid) and not NEG.search(mid):
            out.append(("ok" if a < b else "bad", "关系", f"说 {ks[0]} 低于 {ks[1]}：{a:.4g} 对 {b:.4g}"))
    if not ser and len(keys) < 2 and (close or ((up or down) and re.search(r"加密|refine", s, re.IGNORECASE))
                                      or (GT.search(s) or LT.search(s)) and len(keys) == 1):
        out.append(("human", "关系", "说了数值之间的关系，但句子里没有可比的占位符"))
    return out


def _verdict_said(c: str):
    if V_FAIL.search(c):
        return {"fail"}
    if V_NOTPASS.search(c):
        return {"fail", "unknown"}
    if V_UNKNOWN.search(c):
        return {"unknown"}
    if V_PASS.search(c):
        return {"pass"}
    return None


_IF = re.compile(r"若|如果|一旦|假如|是否|能否|之前|之后|以后|(?:通过|完成)[后前]|\bafter\b|\bif\b|\bunless\b|\bwhether\b|\bbefore\b|\buntil\b|\bonce\b", re.IGNORECASE)


def k2_verdict(s: str, summ: dict) -> list[tuple]:
    out = []
    for c in clauses(s):
        said = _verdict_said(c)
        if said is None or _IF.search(c):
            continue
        targets = []
        if OVERALL.search(c) and re.search(r"可信度|credibility|check|核查|结论|result", c, re.IGNORECASE):
            targets.append(("整体", summ["overall"]))
        named = []
        if BOTH_CONV.search(c):
            named += [(it["name"], it["verdict"]) for it in summ["items"] if it["name"].startswith("网格收敛")]
        else:
            for name, pat in ITEMS:
                if re.search(pat, c, re.IGNORECASE):
                    named += [(it["name"], it["verdict"]) for it in summ["items"] if it["name"] == name]
        targets += named
        if not named and not OVERALL.search(c):            # 点名了某项核查就只比那一项；没点名才比分析步的结论
            for sid, v in summ["steps"].items():
                if re.search(rf"(分析步|step)\s*{re.escape(sid)}(?![A-Za-z0-9_])", c, re.IGNORECASE):
                    targets.append((f"分析步 {sid}", v))
        for name, actual in targets:
            out.append(("ok" if actual in said else "bad", "核查结论", f"说“{name}”{'/'.join(sorted(said))}，结果文件是 {actual}"))
    return out


def k3_binding(s: str, facts: dict) -> list[tuple]:
    out = []
    for c in re.split(r"[，,；;。]", s):
        for m in PLACE.finditer(c):
            k = m.group(1)
            if k not in facts:
                continue
            before = re.sub(r"（[^（）]*）|\([^()]*\)", "", PLACE.sub("", c[:m.start()]))   # 已闭合的括号里的量名管不到括号后面（12-13 录制）
            last, pos = None, -1
            for zh, pat in QTY:
                for mm in re.finditer(pat, before, re.IGNORECASE):
                    if mm.start() >= pos:
                        last, pos = zh, mm.start()
            if last:
                ok = last in facts[k]["desc"]
                out.append(("ok" if ok else "bad", "绑定", f"“{last}”后面写的是 {{{{{k}}}}}（{facts[k]['desc']}）"))
    return out


def k4_safety(s: str, summ: dict) -> list[tuple]:
    if not (SF.search(s) and SF_NOT.search(s)) or not summ["sf_withheld"]:
        return []
    m = CAUSE.search(s)
    if not m:
        return []
    said = s[m.end():] if s[m.end():].strip(" ，,。.：:") else s[:m.start()]
    reasons = " ".join(summ["sf_withheld"].values())
    keys = [w for w in ("可信度", "核查") if w in reasons]
    ok = bool(keys) and re.search("|".join(keys) + r"|credibility|checks?\b", said, re.IGNORECASE)
    return [("ok" if ok else "bad", "安全系数", "不给安全系数的原因" + ("与事实一致" if ok else f"不是事实里的原因（{reasons}）"))]


def k5_ungrounded(s: str) -> list[tuple]:
    out = []
    bare = PLACE.sub("", s)
    if WHERE.search(bare) and not ASK.search(bare):
        out.append(("human", "位置", "说了位置，事实清单里没有位置"))
    if STANDARD.search(bare):
        out.append(("human", "标准", "引用了标准或规范，事实清单里没有"))
    if EXTRAP.search(bare) and not ASK.search(bare):
        out.append(("human", "外推", "说了结果以外的推断（共振、疲劳、失效……）"))
    if GUESS.search(bare):
        out.append(("human", "推测", "推测，结果文件里没有"))
    return out


def _common(a: str, b: str) -> int:
    best, prev = 0, [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


RESTATE = 8                  # 不含占位符的中文句子与某条局限或核查说明至少有这么长的公共子串，算复述事实
RESTATE_EN = 24              # 英文按字母算，要长一些


def restates(s: str, summ: dict) -> bool:
    if PLACE.search(s):
        return False
    from assist import i18n

    src = list(summ.get("limits") or []) + list(summ.get("texts") or [])
    latin = not re.search(r"[一-鿿]", s)
    if latin:
        src = [i18n.t(x, "en") for x in src]
    t = re.sub(r"\s+", "" if not latin else " ", s).lower()
    n = RESTATE_EN if latin else RESTATE
    return any(_common(t, re.sub(r"\s+", "" if not latin else " ", x).lower()) >= n for x in src)


def audit(text: str, summ: dict) -> list[dict]:
    """逐句：{"sentence", "findings", "restates", "mark", "why"}。mark 是 "已核对" 或 "须核对"（F9-6）"""
    rows = []
    for s in sentences(text):
        if restates(s, summ):
            rows.append({"sentence": s, "findings": [], "restates": True, "mark": "已核对", "why": ["复述事实"]})
            continue
        f = k1_relation(s, summ["facts"]) + k2_verdict(s, summ) + k3_binding(s, summ["facts"]) + k4_safety(s, summ) + k5_ungrounded(s)
        human = [x[1] for x in f if x[0] == "human"]
        sf_ok = any(x[0] == "ok" and x[1] == "安全系数" for x in f)
        if CAUSE.search(PLACE.sub("", s)) and not sf_ok:
            human.append("原因")
        checked = any(x[0] == "ok" for x in f) or bool(PLACE.search(s))
        if human:
            mark, why = "须核对", sorted(set(human))
        elif checked:
            mark, why = "已核对", []
        else:
            mark, why = "须核对", ["没有可对照的事实"]
        rows.append({"sentence": s, "findings": f, "restates": False, "mark": mark, "why": why})
    return rows


def bad(rows: list[dict]) -> str | None:
    """逐句发现里第一处与结果文件不符的说明；没有返回 None"""
    for r in rows:
        for v, cat, msg in r["findings"]:
            if v == "bad":
                return f"{cat}与结果文件不符：{msg}"
    return None


# ---------------------------------------------------------------- 结构化断言（F9-5）

RELS = ("increasing", "decreasing", "close", "greater", "less")
RENDER = {"zh": {"increasing": "{a} 随网格加密依次增大", "decreasing": "{a} 随网格加密依次减小",
                 "close": "{a} 各值的相对差在网格收敛核查的门槛以内", "greater": "{a} 高于 {b}", "less": "{a} 低于 {b}"},
          "en": {"increasing": "{a} increase with each mesh refinement", "decreasing": "{a} decrease with each mesh refinement",
                 "close": "{a} differ by less than the mesh-convergence tolerance", "greater": "{a} is higher than {b}",
                 "less": "{a} is lower than {b}"}}


def assert_claim(claim: dict, facts: dict, lang: str = "zh") -> tuple[bool, str]:
    """AI 交 {"rel", "keys", "than"?}；程序判真假，返回 (真?, 用占位符写成的句子或不收的原因)"""
    if not isinstance(claim, dict):
        return False, "断言不是一个对象"
    rel, keys = claim.get("rel"), claim.get("keys") or []
    than = claim.get("than")
    if rel not in RELS or not isinstance(keys, list) or not keys:
        return False, "断言格式不对（rel 或 keys）"
    need = keys + ([than] if rel in ("greater", "less") else [])
    if any(not isinstance(k, str) or k not in facts for k in need):
        return False, "断言引用了事实清单里没有的键"
    v = [facts[k]["value"] for k in keys]
    if rel in ("greater", "less"):
        units = {facts[k]["unit"] for k in need}
        if len(keys) != 1 or len(units) != 1:
            return False, "高于 / 低于只比同一单位的两个量"
        w = facts[than]["value"]
        ok = v[0] > w if rel == "greater" else v[0] < w
    elif len(v) < 2:
        return False, "这类断言至少要两个键"
    elif rel == "increasing":
        ok = all(b > a for a, b in pairwise(v))
    elif rel == "decreasing":
        ok = all(b < a for a, b in pairwise(v))
    else:
        ok = _spread(v) <= TOL_CLOSE
    sep = ", " if lang == "en" else "、"
    text = RENDER["en" if lang == "en" else "zh"][rel].format(a=sep.join("{{" + k + "}}" for k in keys),
                                                             b="{{" + str(than) + "}}")
    return ok, (text if ok else "断言与结果文件不符：" + text)
