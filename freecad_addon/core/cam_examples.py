"""问渠CAM 例子库（ADR-0248）：找例子目录、读 catalog.json、打开例子。不依赖界面，测试里可直接用。"""

from __future__ import annotations


def examples_dir():
    """例子目录（ADR-0248）：安装目录的 examples（安装包按例子目录原样装），或源码里的 examples/wenquest-cam；找不到返回 None"""
    from pathlib import Path

    here = Path(__file__).resolve()
    for up in here.parents:
        for cand in (up / "examples" / "catalog.json", up / "examples" / "wenquest-cam" / "catalog.json"):
            if cand.is_file():
                return cand.parent
    return None


def examples() -> list[dict]:
    import json

    d = examples_dir()
    if d is None:
        return []
    cat = json.loads((d / "catalog.json").read_text(encoding="utf-8"))
    out = []
    for e in cat.get("examples") or []:
        f = d / e["dir"] / e["file"] if e.get("file") else None
        out.append({**e, "path": str(f) if f is not None and f.is_file() else ""})
    return out


def open_example(path: str):
    """打开例子：.FCStd 直接打开；.step 导入成新文档"""
    import FreeCAD as App

    if path.lower().endswith(".fcstd"):
        return App.openDocument(path)
    import Import

    doc = App.newDocument()
    Import.insert(path, doc.Name)
    return doc
