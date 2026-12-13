"""ADR-0218 S6：采用补件决策、出完整方案（最终夹具按选中的那套重算可行性，元件清单按来源分，方案书）。
不联网、不需要 FreeCAD（零件几何是 extract_part.py 存下的 json）。"""

import json
from pathlib import Path

import pytest

from engine.fixture import realpart as R
from engine.result import FAIL, PASS, WARN
from tools.fixture_m1 import run_job as J

ROOT = Path(__file__).resolve().parents[1]
JOB = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10.json"
REC = ROOT / "examples" / "fixtures" / "m1" / "wqls_l_op10_result.json"
MD = REC.with_suffix(".md")


@pytest.fixture(scope="module")
def rec():
    return json.loads(REC.read_text(encoding="utf-8"))


def src(r):
    return [(b["source"], J._short(b["id"]), b["count"]) for b in r["bom_lines"]]


def test_bom_lines_by_source():
    """库存够 → 现有；不够 → 现有 + 补同型号；生成件 → 要做；底板不在库存里 → 照实写；其余 → 要买"""
    bom = {"a.v.stop": 3, "a.v.pad": 2, "a.v.gen": 3, "a.v.plate": 1, "a.v.buy": 2}
    got = R.bom_lines(bom, {"a.v.stop": 2, "a.v.pad": 5}, {"a.v.gen"}, {"a.v.plate"})
    assert [(r["source"], r["id"], r["count"]) for r in got] == [
        ("库存现有", "a.v.pad", 2), ("库存现有", "a.v.stop", 2), ("补同型号", "a.v.stop", 1),
        ("要买（目录件）", "a.v.buy", 2), ("要做（自研设计件）", "a.v.gen", 3), ("底板（库存没登记件数）", "a.v.plate", 1)]


def test_bom_lines_split_adapter_composite():
    """转接板合成件（ADR-0222 C3）拼装时算一件，清单里拆成要做的板和板上的目录件；目录件按库存再分现有、补同型号"""
    bom = {"x.d.scp-1": 2, "x.d.scp-2": 1, "x.v.st": 2}
    got = R.bom_lines(bom, {"x.v.st": 2, "x.t.cat": 1}, {"x.d.scp-1", "x.d.scp-2"}, set(),
                      {"x.d.scp-1": "x.t.cat", "x.d.scp-2": "x.t.cat"})
    rows = [(r["source"], r["id"], r["count"]) for r in got]
    assert rows == [("库存现有", "x.t.cat", 1), ("库存现有", "x.v.st", 2), ("补同型号", "x.t.cat", 2),
                    ("要做（自研设计件）", "x.d.scp-1", 2), ("要做（自研设计件）", "x.d.scp-2", 1)]
    assert sum(n for s, i, n in rows if i == "x.t.cat") == 3
    assert all("转接板" in r["note"] for r in got if r["id"].startswith("x.d."))


def test_adopted_self_design_is_the_final_fixture(rec):
    """测试件那套（没有侧压件）：补件决策选自研，最终夹具就是用自研侧压器 3 件拼上的那套；
    原库只拼了定位那套留在记录里；写的部位用不了、原库拼不出夹紧这两条不再挡结论。
    S7 起有工况数据，F3 照算：夹得住的“不通过”只来自 F3（夹紧力不够），并给出反算"""
    r = rec["runs"]["test"]
    assert r["adopted"]["route"] == "自研" and r["adopted"]["new_pieces"] == 3
    a = r["assembly"]
    sid = r["adopted"]["comp"]
    assert a["status"] == "ok" and a["bom"][sid] == 3
    presses = [c for c in a["columns"] if c["press"] is not None]
    assert len(presses) == 3 and all(c["parts"][-1]["id"] == sid for c in presses)
    lo = r["located_only"]
    assert lo["status"] == "ok" and sid not in lo["bom"] and sum(lo["bom"].values()) == 7
    hold = r["items"]["夹得住"]
    fails = [m for s, m in hold["findings"] if s == FAIL]
    assert fails and all(m.startswith("F3：") for m in fails)
    assert any(s == WARN and m.startswith("反算：夹紧力要放大到") for s, m in hold["findings"])
    assert any(s == WARN and "按规则找的夹紧点都拼不出" in m and "已采用补件决策" in m for s, m in hold["findings"])
    assert r["verdict"] == FAIL
    assert ("要做（自研设计件）", J._short(sid), 3) in src(r)
    assert sum(b["count"] for b in r["bom_lines"]) == sum(a["bom"].values())
    lib = r["items"]["库里的件够不够拼"]["findings"]
    assert any(s == WARN and "采用补件决策（自研）" in m and "要做（自研设计件） 3 件" in m for s, m in lib)
    assert any(s == PASS and "拼得出来：10 件" in m for s, m in lib)        # F5 按采用后的夹具算


def test_adopted_catalog_with_adapter_lists_both(rec):
    """目录件加转接板：拼装 11 件；清单里转接板 3 块要做、目录侧压器 3 件要买（合成件拆开），步骤里三根侧压柱"""
    r = rec["runs"]["catalog_side"]
    assert r["adopted"]["route"] == "目录件加转接板"
    rows = src(r)
    assert ("要买（目录件）", "side-clamp-catalog-30x40x20", 3) in rows
    assert sum(n for s, i, n in rows if s == "要做（自研设计件）" and i.startswith("scp-")) == 3
    assert sum(r["assembly"]["bom"].values()) == 11
    assert sum(1 for t in r["assembly"]["steps"] if "侧压器推压面推向零件" in t) == 3
    fails = [m for s, m in r["items"]["夹得住"]["findings"] if s == FAIL]
    assert fails and all(m.startswith("F3：") for m in fails)


def test_no_gap_means_no_adoption(rec):
    """原库自己就夹上的（公开库真实件、带真实可调挡块那套）：不走补件，清单里没有要做、要买的件"""
    for k in ("real", "adjstop"):
        r = rec["runs"][k]
        assert "adopted" not in r and "located_only" not in r
        assert {b["source"] for b in r["bom_lines"]} <= {"库存现有", "补同型号", "底板（库存没登记件数）"}


def test_every_run_ends_with_a_clamped_fixture(rec):
    """跑通的口径：工序 10 每套库都给出一套拼好、含夹紧的最终夹具（结论照校核，不在这里要求）"""
    for k, r in rec["runs"].items():
        a = r["assembly"]
        assert a["status"] == "ok", k
        assert any(c["press"] is not None for c in a["columns"]), k


def test_catalog_side_without_adoption_keeps_located_only():
    """对照：catalog_side 关掉采用，最终夹具仍是原库只拼了定位那套——没有压紧、没有 adopted，清单里没有要买、要做的件"""
    r = J.run(JOB, adopt=False, only="catalog_side")["runs"]["catalog_side"]
    assert "adopted" not in r and "located_only" not in r
    assert not any(c["press"] is not None for c in r["assembly"]["columns"])
    assert {b["source"] for b in r["bom_lines"]} <= {"库存现有", "补同型号", "底板（库存没登记件数）"}
    assert r["gap"]["decision"]["choice"]["route"] == "目录件加转接板"
    assert r["verdict"] == FAIL


def test_adopted_wording(rec):
    """采用后：写的部位用不了那条注明“已采用补件决策”；F5 的件数注明含补的件；方案书该项主要原因先说采用"""
    r = rec["runs"]["test"]
    hold = r["items"]["夹得住"]["findings"]
    assert any(s == WARN and "F108" in m and "已采用补件决策" in m for s, m in hold)
    lib = r["items"]["库里的件够不够拼"]["findings"]
    assert any(s == PASS and "拼得出来" in m and "含要买、要做的件" in m for s, m in lib)
    sec = MD.read_text(encoding="utf-8").split("## test\n", 1)[1].split("\n## ", 1)[0]
    assert "| 库里的件够不够拼 | 提醒 | 采用补件决策（自研）" in sec
    tc = rec["runs"]["test_catalog"]["items"]["库里的件够不够拼"]
    assert tc["status"] == WARN and any("目录件加转接板" in m and "拼不上" in m for _, m in tc["findings"])


def test_solution_book_matches_record(rec):
    """方案书由记录生成，不手改：重新生成与提交的相同；每套库都有结论、清单、步骤、六项、判不了清单"""
    assert MD.read_text(encoding="utf-8") == J.solution_md(rec)
    md = MD.read_text(encoding="utf-8")
    for k in rec["runs"]:
        sec = md.split(f"## {k}\n", 1)[1].split("\n## ", 1)[0]
        for h in ("**结论：", "### 元件清单", "### 拼装步骤", "### 可行性六项", "### 判不了的项缺什么"):
            assert h in sec, (k, h)
    assert "不是库存数据" in md.split("## real\n", 1)[1].split("\n## ", 1)[0]
