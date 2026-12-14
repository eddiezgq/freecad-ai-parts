"""ADR-0248：问渠CAM 例子库——目录与文件一一对应；快的几个例子按脚本重建、计算无错、出正式程序；“打开例子…”能打开。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples" / "wenquest-cam"


def _catalog():
    return json.loads((EX / "catalog.json").read_text(encoding="utf-8"))["examples"]


def test_catalog_matches_folders():
    cat = _catalog()
    ids = [e["id"] for e in cat]
    assert ids == sorted(ids) and len(ids) == len(set(ids)) and len(ids) >= 12
    for e in cat:
        d = EX / e["dir"]
        assert d.is_dir(), e["dir"]
        assert e["zh"] and e["en"]
        if e["file"]:
            assert (d / e["file"]).is_file(), (e["dir"], e["file"])
        if int(e["id"]) >= 5:                                   # 新例子：零件、作业、教程、结果都在
            stem = Path(e["file"]).stem
            assert (d / f"{stem}.step").is_file() and (d / f"{stem}.FCStd").is_file()
            rd = (d / "README.md").read_text(encoding="utf-8")
            assert "## 步骤 / Steps" in rd and "Example" in rd
            res = json.loads((d / "results.json").read_text(encoding="utf-8"))
            assert res["errors"] == []
            for p in res["programs"]:
                assert (d / p).is_file(), (e["dir"], p)


def _lib():
    sys.path.insert(0, str(EX))
    import build_library as B

    return B


@pytest.mark.freecad
@pytest.mark.parametrize("n", ["05", "09", "11"])
def test_fast_examples_rebuild_and_release(n):
    import FreeCAD as App

    B = _lib()
    doc, job, extra = B.EXAMPLES[n]["build"]()
    try:
        res = B.release(job, extra)
        assert res["programs"]
        assert not B._errors(res["r"])
        posts = {"siemens"} if extra else set()
        assert any("fanuc" in k for k in res["programs"]) and all(any(p in k for k in res["programs"]) for p in posts)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_open_example_opens_job():
    import FreeCAD as App

    from freecad_addon.core import cam_examples as cam_brand
    from freecad_addon.fc import cam_objects as CO

    exs = [e for e in cam_brand.examples() if e["path"].endswith(".FCStd")]
    assert len(exs) >= 8
    doc = cam_brand.open_example(exs[0]["path"])
    try:
        jobs = [o for o in doc.Objects if CO.is_job(o)]
        assert jobs and CO.ops(CO.setups(jobs[0])[0])
    finally:
        App.closeDocument(doc.Name)
