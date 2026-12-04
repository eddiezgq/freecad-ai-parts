"""多次计算结果（问渠 CAD 0.7.4，对标 Adams 3.9）"""

from freecad_addon.core import mbd_runs as MR

ST0 = {"analysis_type": "dynamic", "end_time_s": 1.0, "output_steps": 100, "integrator": "auto", "rtol": 0.0,
       "drives": [{"joint": "J1", "kind": "speed", "value": 600.0}], "couplers": {}, "elements": {"s1": "a"}}


def _data(k=1.0):
    return {"times_s": [0.0, 0.5, 1.0]}, {"x（mm）": ("mm", [0.0, k, 2 * k])}


def test_numbering_changes_and_keep_limit():
    runs = []
    d, c = _data()
    runs = MR.add(runs, MR.make_run(runs, ST0, d, c, when=1.0))
    st = {**ST0, "integrator": "HHT", "rtol": 1e-8, "drives": [{"joint": "J1", "kind": "speed", "value": 900.0}],
          "elements": {"s1": "b", "c2": "x"}}
    runs = MR.add(runs, MR.make_run(runs, st, *_data(2.0), when=2.0))
    assert [r["n"] for r in runs] == [1, 2] and runs[1]["name"] == "第 2 次"
    assert runs[0]["changes"] == []
    ch = runs[1]["changes"]
    assert "积分器：auto → HHT" in ch and "相对误差：缺省 → 1e-08" in ch
    assert "驱动 J1：speed 600 → speed 900" in ch
    assert "力元 / 接触 c2：新加" in ch and "力元 / 接触 s1：改了" in ch
    for k in range(MR.KEEP + 5):
        runs = MR.add(runs, MR.make_run(runs, ST0, *_data(), when=3.0 + k))
    assert len(runs) == MR.KEEP and runs[-1]["n"] == MR.KEEP + 7          # 丢最早的，编号不重用


def test_round_trip_rename_drop():
    runs = MR.add([], MR.make_run([], ST0, *_data()))
    raw = MR.dumps(runs)
    assert raw[:2] == b"\x1f\x8b"
    back = MR.loads(raw)
    assert back == runs and back[0]["curves"]["x（mm）"] == ["mm", [0.0, 1.0, 2.0]]
    assert MR.rename(back, 1, "电机 600 转") and back[0]["name"] == "电机 600 转"
    assert not MR.rename(back, 9, "x")
    assert MR.drop(back, 1) == []
    assert MR.loads(b"") == [] and MR.loads(b"not gzip") == []


def test_change_texts_translate():
    from assist.i18n import t

    assert t("积分器：auto → HHT", "en") == "Integrator: auto → HHT"
    assert t("驱动 J1：speed 600 → speed 900", "en") == "Drive J1: speed 600 → speed 900"
    assert t("第 3 次", "en") == "Run 3"
