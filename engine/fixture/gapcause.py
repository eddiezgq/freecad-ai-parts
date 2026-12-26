"""做不成时卡在哪（ADR-0260 S17）：把校核、拼装报出来的话归成几类，挑出真正的原因。确定性，纯函数：不联网、不调用 AI、不读写文件。

连带的话（“前面的步骤没走到”“夹具没拼出来，判不了”）、和这次能不能成无关的提醒（没做有限元、没接刀路）不算原因。
归不上类的照原话列出来，不丢、不猜。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

FOLLOWS = re.compile(r"没有[算查]（前面的步骤没走到）|夹具没拼出来，装不装得上判不了|^F\d+ (夹紧平衡)?没算：缺|有限元没算|^F3：安全系数 K =|刀具扫掠区没查|按“加工面上方整段不许有元件”查|"
                     r"刀具通道没查|压紧没拼（夹紧部位用不了或没给）|拼出来的夹具没有压紧件|压紧点离底板面|受力点从严取|^用了示意值|自研压板没生成|^夹具没放出来")
# (正则, 类, 库里要补什么；None：不是补库能解决的)。从上往下，先对上的算
RULES: tuple[tuple[re.Pattern, str, str | None], ...] = tuple((re.compile(a), k, n) for a, k, n in (
    (r"没有合用的螺柱|螺柱伸出底板最长|库里最高的支承", "missing_element", "更长的双头螺柱、更高的支承：压紧点太高，现有的够不着"),
    (r"^端面加圆柱模板：.*(支承点|压紧点)", "no_support_place", None),
    (r"^端面加圆柱模板：.*(V 形块|挡块|定位盘|外圆|孔)", "no_locating", None),
    (r"^端面加圆柱模板：.*压板", "no_clamp_place", None),
    (r"方案族模板：压紧点", "no_clamp_place", "盘套模板再加几种压紧位置：现在只会压在孔轴线两侧的一个半径上"),
    (r"现有拼装器还不会拼|没有一面两销、3-2-1 可用|定位方式.*用不了|盘套模板放不了|按模板放不下：识别结果里没有", "no_locating", "一族新的方案模板：现有的一面两销、3-2-1、V 形块、孔加端面、端面加圆柱都用不上"),
    (r"主基准面不是零件最低的面|这一版不拼", "no_locating", None),
    (r"要对上一个与主基准面垂直的孔|定位销 L\S*.{0,12}要对上", "no_locating", None),
    (r"放不下 \d+ 个落在孔距|支承落不到支承点上|叠不到|放不到螺孔正下方", "no_support_place", "按零件定做的支承或定位板：标准孔距上没有落脚处"),
    (r"侧面没有合用的落脚处", "no_support_place", "按零件定做的侧面挡块，或孔距更密的底板：标准孔距上落不到侧面"),
    (r"能放点的高度离零件底面", "no_support_place", "能顶到这个高度的侧面支承"),
    (r"能够到的元件柱都和零件干涉", "no_support_place", "更矮、更细的支承：现有的都碰零件"),
    (r"没有一种够得着|没有压紧件的压紧高度够得着|库存压板够不着|够不着", "no_clamp_place", "伸得更远或更高的压板"),
    (r"夹紧力没给|缺 拉紧|缺允许载荷|缺推压面|缺压紧高度|数据不全", "missing_data", "带出处的夹紧力、允许载荷或尺寸"),
    (r"压紧点|压紧面|压板.*(放不下|没有位置|摆不下)", "no_clamp_place", None),
))
NOT_FOR = re.compile(r"^端面加圆柱模板：.*没有认出")        # 零件没有这种外圆，模板本来就不适用：不算原因
ENDS = "端面加圆柱模板："                          # ADR-0260 S18：试过这族模板、没放下的原因
ORDER = ("part_file", "part_size", "no_locating", "no_support_place", "no_clamp_place", "missing_element", "missing_data", "hold_short", "other_check", "time_limit")
MAX_TEXT = 260


def classify(msg: str) -> tuple[str, str | None]:
    for rx, kind, need in RULES:
        if rx.search(msg):
            return kind, need
    return "other_check", None


def hold_gap(s: float | None, required: float | None) -> dict | None:
    """夹得住差多少。一块压板都没放上时倍数是 0，那不是差多少的事，由别的原因说"""
    if s is None or required is None or s >= required or s <= 1e-6:
        return None
    return {"kind": "hold_short", "text": f"夹得住只有 {s:.3g} 倍，要求 {required:.3g} 倍，差 {required / s:.3g} 倍"}


def causes(run: Mapping | None, *, said: Iterable[str] = (), s: float | None = None, required: float | None = None, limit: int = 6) -> list[dict]:
    """一套没成的方案 → 原因清单。run：真件库那套的记录；said：别处报的话（自动装夹没写出来的理由）。同一类、同一条建议只留第一条"""
    run = run or {}
    msgs = [f"{k}：{v}" for k, v in ((run.get("assembly") or {}).get("stuck") or {}).items()] + [m for m in said if m]
    msgs += [m for st in ("fail", "unknown") for it in (run.get("items") or {}).values() for x, m in it.get("findings", []) if x == st and not m.startswith("F3：夹")]
    out = [g] if (g := hold_gap(s, required)) else []
    seen = set()
    tried = any("方案族模板：" in m or m.startswith(ENDS) and not NOT_FOR.search(m) for m in msgs)            # 按模板放过、模板说了自己的原因：“拼装器还不会拼”那句是连带的
    for m in msgs:
        if FOLLOWS.search(m) or NOT_FOR.search(m) or tried and "现有拼装器还不会拼" in m:
            continue
        core = re.sub(r"^(方案族模板|按模板放不下)：", "", m)
        if any(core in x for x in seen if isinstance(x, str)):   # 同一句换了个开头，不重复
            continue
        kind, need = classify(m)
        if (kind, need) in seen and kind != "other_check" or m in seen:
            continue
        seen |= {(kind, need), m}
        out.append({"kind": kind, "text": m if len(m) <= MAX_TEXT else m[:MAX_TEXT] + "…", **({"need": need} if need else {})})
    if any(g["kind"] == "missing_element" for g in out):      # 具体缺什么已经说了，笼统的那句不重复
        out = [g for g in out if not g["text"].startswith("库存里的压板（连同")]
    out.sort(key=lambda g: ORDER.index(g["kind"]))
    return out[:limit] or [{"kind": "other_check", "text": "没拼出来，程序没报出原因：要人看"}]


NO_ROUND = "没有孔、没有外圆的零件怎么定位的方案模板（靠侧面几个点）"


def by_shape(gaps: list[dict], geom: Mapping) -> list[dict]:
    """定不了位的零件上一个圆柱面都没有：补“用外圆或孔定位”的模板没用，把话和建议改对，说清它长什么样"""
    fs = geom["faces"]
    if any(f["surface"] == "cylinder" for f in fs):
        return gaps
    flat = [f for f in fs if f["surface"] == "plane"]
    if not flat:
        return gaps
    top = max(flat, key=lambda f: f["area_mm2"])["normal"]
    side = [f for f in flat if abs(sum(a * b for a, b in zip(top, f["normal"], strict=True))) < 0.01]
    say = f"零件上没有圆孔、没有外圆，{len(side)} 个侧面里最大的 {max((f['area_mm2'] for f in side), default=0):.0f} mm²。"
    return [{**g, "text": (say + g["text"])[:MAX_TEXT], "need": NO_ROUND} if g["kind"] == "no_locating" else g for g in gaps]


__all__ = ["ORDER", "by_shape", "causes", "classify", "hold_gap"]
