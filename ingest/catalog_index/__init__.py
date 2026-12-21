"""厂商目录系列总表的查询（ADR-0260 S7）：某一类元件库缺口，目录里有哪些系列能补、库里录了没有、原页看过没有。

只读 data/catalog_index/*.json 和元件库文件，不判能不能用：系列要录进元件库、对照原页核过，再由拼装和校核判。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "catalog_index"
LIBRARY = ROOT / "data" / "library" / "fixture_element"
VENDOR_ZH = {"norelem": "诺瑞勒"}
MOUNT_ZH = {"thread_hole": "能拧进孔系底板", "t_slot": "装 T 形槽", "needs_adapter": "上孔系底板要转接", "press_fit": "压入式",
            "on_other_element": "装在别的元件上", "unknown": "没有固定孔，直接放"}
PARAM_ZH = {"envelope": "外形", "press_face_height": "推压面高度", "press_face_width": "推压面宽", "stroke": "行程",
            "release_position": "松开位置", "clamping_force": "夹紧力", "tightening_torque": "拧紧力矩", "height_range": "可调高度范围",
            "load_capacity": "承载", "thread_size": "螺纹规格", "mounting_hole": "安装孔"}
# 缺口类 → 看哪些元件种类、单点哪些系列、排除哪些系列（同种类但不顶用）。没列的缺口类目录里没有对应的
GAPS: dict[str, dict] = {
    "侧推件不能用": {"kinds": {"side_clamp", "wedge_clamp"}},
    "压板太高，螺钉、螺柱不够长": {"series": {"07020", "07030", "07640", "04200", "04204"}},
    "库存压板够不着": {"kinds": {"clamp_strap"}, "series": {"04204", "04378"}},
    "支承高度叠不出来": {"kinds": {"support_block", "rest_pad", "adjustable_support"}, "series": {"02035"}, "not": {"04204"}},
    "支承放不到螺孔正下方": {"series": {"02390", "02360", "02380"}},
}
ORDER = ["thread_hole", "on_other_element", "needs_adapter", "press_fit", "unknown", "t_slot"]


def load() -> list[dict]:
    """全部总表的条目，带上 vendor"""
    out = []
    for f in sorted(DATA.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        out += [{"vendor": d["vendor"], "document": d["document"], **e} for e in d["entries"]]
    return out


def in_library() -> dict[str, int]:
    """元件库里已录的系列（型号前五位）→ 几种规格"""
    out: dict[str, int] = {}
    for f in LIBRARY.glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        m = re.match(r"(\d{5})(?=-|$)", d.get("model", ""))
        if m and "norelem" in d["id"]:
            out[m[1]] = out.get(m[1], 0) + 1
    return out


def for_gap(gap: str, entries: list[dict] | None = None, lib: dict[str, int] | None = None) -> dict:
    """能补这类缺口的系列：翻过原页的逐条列（能直接上孔系底板、参数标得全的在前），同种类没翻过原页的只报系列号"""
    g = GAPS.get(gap)
    if not g:
        return {"candidates": [], "not_checked": []}
    entries = load() if entries is None else entries
    lib = in_library() if lib is None else lib
    seen, rest = [], set()
    for e in entries:
        s = e["series"]
        if s[:5] in g.get("not", ()) or not (e["element_kind"] in g.get("kinds", ()) or s in g.get("series", ())):
            continue
        d = e.get("detail")
        if d:
            seen.append({"vendor": e["vendor"], "series": s, "page": d["checked_page"], "element_kind": e["element_kind"], "name_zh": e["name_zh"],
                         "in_library": lib.get(s[:5], 0), "mounting": d["mounting"], "missing": d["missing"], "note_zh": d.get("note_zh", "")})
        else:
            rest.add(s)
    seen.sort(key=lambda c: (ORDER.index(c["mounting"]), len(c["missing"]), c["series"]))
    return {"candidates": seen, "not_checked": sorted(rest - {c["series"] for c in seen})}


def describe(c: dict) -> str:
    """一条候选写成一句话（给补件选项、报告用）"""
    miss = "、".join(PARAM_ZH[m] for m in c["missing"])
    return (f"{VENDOR_ZH.get(c['vendor'], c['vendor'])}目录系列 {c['series']}（{c['name_zh']}，第 {c['page']} 页）：{MOUNT_ZH[c['mounting']]}；"
            + (f"拼装要的参数没标：{miss}；" if miss else "拼装要的参数都标了；") + c["note_zh"])
