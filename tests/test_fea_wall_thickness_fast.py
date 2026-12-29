"""量局部壁厚：点多时每个面只问一次朝向（ADR-0335 第四节），结果和逐点问的一样；两块之间的空隙不算壁厚"""

import pytest

from analysis.fea import solve as S


@pytest.fixture
def gm():
    pytest.importorskip("gmsh")
    from analysis.fea.geometry import _gmsh

    g = _gmsh()
    g.clear()
    g.option.restoreDefaults()                               # 别的测试留下的网格选项会影响这里（正式计算在 load_step 里也这样重置）
    g.option.setNumber("General.Terminal", 0)
    yield g
    g.clear()


def _measure(g, h, limit, monkeypatch):
    monkeypatch.setattr(S, "WALL_ASK_EACH", limit)
    return sorted((tuple(p), t) for p, t in S._wall_thickness(g, h))


@pytest.mark.parametrize("gap", [None, 1.0], ids=["box", "two plates with a gap"])
def test_asking_once_per_face_gives_the_same_walls(gm, monkeypatch, gap):
    occ, h = gm.model.occ, 12.0
    if gap is None:                                          # 60×40×40 的空箱，壁厚 2
        occ.cut([(3, occ.addBox(0, 0, 0, 60, 40, 40))], [(3, occ.addBox(2, 2, 2, 56, 36, 36))])
    else:                                                    # 两块 2 mm 的板，中间空 1 mm
        occ.addBox(0, 0, 0, 60, 40, 2)
        occ.addBox(0, 0, 2 + gap, 60, 40, 2)
    occ.synchronize()
    gm.option.setNumber("Mesh.MeshSizeMax", h)
    gm.model.mesh.generate(2)
    slow, fast = _measure(gm, h, 10 ** 9, monkeypatch), _measure(gm, h, 0, monkeypatch)
    assert slow and slow == fast
    assert all(t == pytest.approx(2.0) for _, t in slow)
