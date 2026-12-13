"""细则-F6a：材料库扩充——类别与强度依据、出处、塑料泊松比取法、结果说明、下拉排序（ADR-0246）"""

import pytest

from analysis.common import materials as M

NEW = ["2024-T351", "5052-H32", "6063-T6", "Ti-6Al-4V", "PA66-dry", "PA66-cond", "PA66-GF30-dry", "PA66-GF30-cond", "PC",
       "HT250", "HT300", "QT450-10", "QT600-3", "42CrMo-QT", "316L", "PEEK", "A356-T6", "ABS", "PA6-dry", "PA6-cond"]
E_RANGE = {"steel": (190e3, 220e3), "stainless": (185e3, 205e3), "cast_iron": (80e3, 180e3), "aluminum": (65e3, 75e3),
           "titanium": (100e3, 125e3), "polymer": (500, 15e3)}


def test_every_material_has_family_basis_and_sources():
    for m in M.all_materials():
        assert m.get("family") in dict(M.FAMILIES), m["id"]
        assert m.get("basis") in ("standard_min", "typical"), m["id"]
        assert m["sources"] and all(s.strip() for s in m["sources"]), m["id"]


@pytest.mark.parametrize("mid", NEW)
def test_new_materials_are_physically_plausible(mid):
    m = M.get(mid)
    lo, hi = E_RANGE[m["family"]]
    assert lo <= m["elastic_modulus_mpa"] <= hi
    s, _kind = M.strength_mpa(m)
    assert 0 < s < (1500 if m["family"] != "polymer" else 300)
    if m.get("ultimate_strength_mpa") and m.get("yield_strength_mpa"):
        assert m["ultimate_strength_mpa"] >= m["yield_strength_mpa"]


def test_polymer_poisson_follows_the_dupont_bands():
    """塑料泊松比按 DuPont 设计手册第 21 页分档（细则-F6a 第二节第 4 条）"""
    for m in M.all_materials():
        if m["family"] != "polymer":
            continue
        e = m["elastic_modulus_mpa"]
        want = 0.35 if e > 2500 else 0.40 if e >= 500 else 0.45
        assert m["poisson_ratio"] == want, m["id"]
        assert any("DuPont" in s for s in m["sources"]), m["id"]


def test_glass_filled_nylon_is_brittle_and_has_no_isotropic_expansion():
    for mid in ("PA66-GF30-dry", "PA66-GF30-cond"):
        m = M.get(mid)
        assert m["brittle"] and M.strength_mpa(m)[1] == "抗拉强度"
        assert "thermal_expansion_per_k" not in m            # 各向异性，不收（note 写明）
    assert M.get("PA66-cond")["elastic_modulus_mpa"] < M.get("PA66-dry")["elastic_modulus_mpa"]


def test_notes_name_basis_sources_and_polymer_hint():
    n = M.notes([M.get("45-QT"), M.get("PA66-dry"), M.get("45-QT")])
    assert len([x for x in n if x.startswith("材料 ")]) == 2
    assert any("最小保证值" in x for x in n) and any("典型值" in x for x in n)
    assert n[-1] == M.POLYMER_NOTE and "泊松比" in n[-1]
    assert M.POLYMER_NOTE not in M.notes([M.get("6061-T6")])


def test_choices_grouped_by_family():
    ch = M.choices()
    fams = [M.get(mid)["family"] for mid, _ in ch]
    order = [f for f, _ in M.FAMILIES]
    assert [order.index(f) for f in fams] == sorted(order.index(f) for f in fams)
    label = dict(ch)["PA66-GF30-cond"]
    assert label.startswith("工程塑料 · ") and label.endswith("（典型值）")


@pytest.mark.parametrize("mid", ["PA66-dry", "PA66-GF30-cond", "Ti-6Al-4V", "HT250", "ABS"])
def test_cantilever_with_new_material(tmp_path, mid):
    """新材料能直接算：悬臂端部挠度对 PL³/3EI（剪切变形另计，5 %），安全系数 = 强度 / 最大应力，说明里有出处（塑料另有提示）"""
    from tests.test_fea_bench import _faces, _need_fea, _plane, _write

    _need_fea()
    import analysis

    L, b, h, P = 200.0, 10.0, 10.0, 20.0
    step = _write(tmp_path / "c.step", lambda o: o.addBox(0, 0, 0, L, b, h))
    f = _faces(step)
    st = {"format": "fea-study/1", "name": "f6a", "bodies": [{"id": "b", "step_path": step, "material": mid}],
          "supports": [{"type": "fixed", "body": "b", "faces": [_plane(f, 0, 0)]}],
          "loads": [{"type": "force", "body": "b", "faces": [_plane(f, 0, L)], "vector_n": [0, 0, -P]}],
          "steps": [{"id": "s", "type": "static"}], "mesh": {"size_mm": 4.0}, "checks": {"convergence": False},
          "probes": [{"id": "tip", "point_mm": [L, b / 2, h / 2]}]}
    r = analysis.run("fea", st)
    assert r["status"] == "ok", r["messages"]
    s = r["data"]["steps"][0]
    m = M.get(mid)
    e = m["elastic_modulus_mpa"]
    i = b * h ** 3 / 12
    assert -s["probes"][0]["u_mm"][2] == pytest.approx(P * L ** 3 / (3 * e * i), rel=0.05)
    assert s["strength_mpa"] == M.strength_mpa(m)[0]        # 收敛核查关掉时安全系数不给（判未知），强度依据照样写出
    notes = s["trust"]["notes"]
    assert any(n.startswith(f"材料 {m['name']}") for n in notes)
    assert (M.POLYMER_NOTE in notes) == (m["family"] == "polymer")
