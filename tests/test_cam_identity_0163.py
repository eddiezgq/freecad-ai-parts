"""ADR-0163 实现②：程序身份（规范文本 SHA-256）、问渠CAM 版本、程序号（占位报未知、同号报错、位数）、文件名不互相覆盖。"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import postproc as P
from assist import cam_process as CP
from freecad_addon.core import cam_study as S

TURN = {"mode": "turn", "machine": "EX-LATHE", "item": "支架轴 K1", "segments": [[30, 40], [40, 60], [35, 25], [24, 30]],
        "chamfer_mm": 1, "kienzle": "C45E"}


def _setup(**kw):
    s = CP.draft(TURN, "P")["setup"]
    s["machine_sim"]["fixtures"] = S.lathe_jaws(TURN, jaw_len=15, jaw_d=80)
    return {**s, **kw}


def _progs(r):
    return r["data"]["programs"]


def _released(setup):
    """未知项逐条确认后重算（P0-3），拿到正式程序"""
    r = cam.run(setup)
    ids = [u["id"] for u in S.unconfirmed(r)]
    return cam.run({**setup, "ack_unknowns": ids}) if ids else r


def _texts(p, level):
    return [c["text"] for c in p["checks"] if c["level"] == level]


# ---------------- 身份 ----------------

def test_canonical_hash_ignores_line_endings_and_trailing_blanks():
    t = "%\nO1001\nG0 X10. Z2.\nM30\n%\n"
    assert P.program_sha256(t) == P.program_sha256(t.replace("\n", "\r\n")) == P.program_sha256(t.replace("\n", "  \n") + "\n\n")
    assert P.program_sha256(t) != P.program_sha256(t.replace("X10.", "X10.1"))


def test_fanuc_and_siemens_share_fingerprint_not_identity():
    """书 33-①：同一作业两个数控系统，仿真指纹相同、程序正文不同——身份是文件哈希"""
    s = _setup(program_numbers={"start": 2001, "step": 10})
    fa = _progs(_released({**s, "post": "fanuc"}))[0]["release"]
    si = _progs(_released({**s, "post": "siemens"}))[0]["release"]
    assert fa["fingerprint"] == si["fingerprint"] and fa["sha256"] != si["sha256"]
    assert fa["sha256"] == P.program_sha256(fa["text"]) and len(fa["sha256"]) == 64
    assert fa["cam_version"] == P.cam_version() and fa["cam_version"] in fa["text"]


def test_hand_edited_feed_changes_identity():
    rel = _progs(_released({**_setup(program_numbers=[2001, 2002]), "post": "fanuc"}))[0]["release"]
    import re

    edited = re.sub(r"F0?\.\d+", "F0.123", rel["text"], count=1)
    assert edited != rel["text"] and P.program_sha256(edited) != rel["sha256"]
    assert rel["sha256"] not in rel["text"]                                        # 程序头不写自身哈希


# ---------------- 程序号 ----------------

def test_unassigned_numbers_are_unknown_placeholders():
    r = cam.run({**_setup(), "post": "fanuc"})
    for p, n in zip(_progs(r), (1001, 1002), strict=True):
        assert p["number"] == n and any(f"O{n} 是占位" in t for t in _texts(p, "unknown"))
        assert any(f"O{n} 是占位" in u["text"] for u in p["release"]["unconfirmed"])


def test_company_start_step_numbers_two_setups():
    r = cam.run({**_setup(program_numbers={"start": 2001, "step": 10}), "post": "fanuc"})
    assert [p["number"] for p in _progs(r)] == [2001, 2011]
    assert not any("占位" in t for p in _progs(r) for t in _texts(p, "unknown"))
    assert [p["release"]["number"] for p in _progs(r)] == [2001, 2011]
    assert "O2001" in _progs(r)[0]["release"]["text"] and "O2011" in _progs(r)[1]["release"]["text"]


@pytest.mark.parametrize("pn, frag", [([3001, 3001], "都是 O3001"), ([123456, 2], "超过后处理配置的 4 位"),
                                      ({"start": 0, "step": 1}, "程序号设置不对"), ([2001, "x"], "程序号设置不对")])
def test_bad_or_duplicate_numbers_are_errors_and_block_release(pn, frag):
    r = cam.run({**_setup(program_numbers=pn), "post": "fanuc"})
    bad = [p for p in _progs(r) if any(frag in t for t in _texts(p, "error"))]
    assert bad and all(p["release"] is None for p in bad)


def test_files_with_same_number_do_not_overwrite(tmp_path):
    """书 33-②：两个不同程序同一个号、存进同一目录——文件名带后处理与哈希，不再互相覆盖"""
    s = _setup(program_numbers=[2001, 2002])
    ra = _released({**s, "post": "fanuc"})
    rb = _released({**s, "post": "siemens"})
    fa = S.save(ra, tmp_path, card=False)
    fb = S.save(rb, tmp_path, card=False)
    names = sorted(f.name for f in fa + fb)
    assert len(set(names)) == 4 and len(list(tmp_path.glob("*.nc"))) == 4
    p0 = _progs(ra)[0]
    assert cam.program_filename("支架轴 K1", p0) == f"支架轴_K1_O2001_fanuc_{p0['release']['sha256'][:8]}.nc"


# ---------------- 工艺卡 ----------------

def test_card_prints_identity_version_and_drawing_rev(tmp_path):
    pytest.importorskip("docx")
    from docx import Document

    from assist import cam_card as CC

    d = CP.draft(TURN, "P")
    d["setup"].update(_setup(program_numbers={"start": 2001, "step": 1}, drawing_rev="B"))
    r = _released({**d["setup"], "post": "fanuc"})
    o = CC.build_docx(d, r, tmp_path / "c.docx")
    doc = Document(str(o["docx"]))
    text = "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for row in t.rows for c in row.cells])
    for p in _progs(r):
        h = p["release"]["sha256"]
        assert h[:16] in text and h in text and cam.program_filename("支架轴 K1", p) in text
    assert "问渠CAM 版本" in text and P.cam_version() in text and "零件图版本" in text
    assert "未定（未放行）" in text and "草稿" not in [c.text for t in doc.tables for row in t.rows for c in row.cells]
