"""厂商目录系列总表（ADR-0260 S7）：把对照原页图像逐格录的两张表合成 data/catalog_index/<目录>.json（catalog-index/1）。

来源：诺瑞勒 2022 年产品目录第 1 册的图示索引（data/sources.yaml 的 norelem）。由 Claude 看原页图像逐格录（经张国庆授权，ADR-0040），
独立子代理对照原图逐格复核；没有对 PDF 做自动文字抽取。只登记系列号、页码、元件种类和自己写的中文说明，
不登记尺寸、图片、目录文案；不作零件数据用。

命令：python -m ingest.catalog_index.build
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / "data" / "catalog_index"
VENDOR, DOC = "norelem", "src-norelem-catalogue-2022-b1"
NAME = "norelem_2022_b1"
SCOPE = ("第 1 册 01000–05000、08000 组全部；07000 组只录螺柱、压紧螺钉、螺钉、螺母、T 形槽件、压紧垫圈。"
         "没录：06000 把手手轮、07000 其余、型材、磁铁、第 2 册")
REVIEW = "Claude 对照原页图像逐格录（经张国庆授权，ADR-0040），独立子代理逐格复核（2026-12-21）"
PARAM = {"env": "envelope", "pfh": "press_face_height", "pfw": "press_face_width", "st": "stroke", "rel": "release_position",
         "F": "clamping_force", "M": "tightening_torque", "hr": "height_range", "load": "load_capacity", "th": "thread_size", "hole": "mounting_hole"}


def rows(path: Path, n: int) -> list[list[str]]:
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line and not line.startswith("#"):
            r = line.split("\t")
            if len(r) != n:
                raise ValueError(f"{path.name} 第 {i} 行有 {len(r)} 列，应为 {n} 列")
            out.append(r)
    return out


def checked_source() -> None:
    """来源没登记、条款没核过就不生成（CLAUDE.md）"""
    src = yaml.safe_load((ROOT / "data" / "sources.yaml").read_text(encoding="utf-8"))
    v = next(s for s in src["sources"] if s["id"] == VENDOR)
    if v.get("terms_checked") is not True or DOC not in json.dumps(v, default=str):
        raise ValueError(f"来源 {VENDOR}/{DOC} 没登记或条款没核过")


def build() -> dict:
    checked_source()
    detail = {}
    for s, page, mounting, lab, miss, note in rows(HERE / f"{NAME}_detail.tsv", 6):
        detail[(s, int(page))] = {"checked_page": int(page), "mounting": mounting, "labelled": [PARAM[x] for x in lab.split()],
                                  "missing": [PARAM[x] for x in miss.split()], "note_zh": note}
    entries = []
    for idx, series, pages, kind, name in rows(HERE / f"{NAME}.tsv", 5):
        e = {"series": series, "pages": [int(p) for p in pages.split(",")], "index_page": int(idx), "element_kind": kind, "name_zh": name}
        d = next((detail.pop((series, p)) for p in e["pages"] if (series, p) in detail), None)
        entries.append(e | ({"detail": d} if d else {}))
    if detail:
        raise ValueError(f"明细表里有总表没有的系列、页码：{sorted(detail)}")
    entries.sort(key=lambda e: (e["series"], e["pages"], e["name_zh"]))
    return {"format": "catalog-index/1", "vendor": VENDOR, "document": DOC, "index_pages": sorted({e["index_page"] for e in entries}),
            "scope": SCOPE, "review": REVIEW, "entries": entries}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    d = build()
    head = {k: v for k, v in d.items() if k != "entries"}
    body = ",\n".join("  " + json.dumps(e, ensure_ascii=False) for e in d["entries"])      # 一格一行，方便对照原页审
    text = json.dumps(head, ensure_ascii=False, indent=1)[:-2] + ',\n "entries": [\n' + body + "\n ]\n}\n"
    (OUT / f"{NAME}.json").write_text(text, encoding="utf-8")
    print(len(d["entries"]), "格，", len({e["series"] for e in d["entries"]}), "个系列，翻过原页", sum("detail" in e for e in d["entries"]))


if __name__ == "__main__":
    main()
