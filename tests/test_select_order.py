"""从末端到根部的选型顺序（问渠 CAD 0.6 细则第 8 项，《多体动力学》书第 41 章线索第 70 条）。

验证题用书第 41 章的解析模型（mini-mbd/ch41_select/selection.py 的写法）：伸直的三关节臂，关节 k 单独转 90°，
解析逆动力学；模组样本表是书里设定的，不是任何厂商的数据。
"""

from __future__ import annotations

import math

import numpy as np

from assist import select_order as S

G, SF, RATIO_MAX = 9.81, 1.2, 10.0
ANGLE, T_MOVE, ACC = math.pi / 2, 1.0, 0.25
HUB_KG_PER_MM, HUB_S = 0.006, 0.06
# 书里设定的样本表：名称、峰值 N·m、连续 N·m、质量 kg、外径 mm、折算到输出侧的转子惯量 kg·m²
CATALOG = [("M14", 20.0, 9.0, 0.7, 70.0, 0.05), ("M17", 40.0, 18.0, 1.0, 79.0, 0.10),
           ("M20", 70.0, 30.0, 1.6, 90.0, 0.20), ("M25", 110.0, 50.0, 2.6, 107.0, 0.40),
           ("M32", 220.0, 100.0, 4.3, 138.0, 0.90), ("M40", 400.0, 180.0, 7.5, 170.0, 2.00)]
X, LINKS = (0.0, 0.425, 0.817, 0.917), (3.0, 1.8, 0.7)


def _profile(n=400):
    t = np.linspace(0, T_MOVE, n)
    ta = ACC * T_MOVE
    w = ANGLE / (T_MOVE - ta)
    a = w / ta
    th = np.where(t < ta, 0.5 * a * t ** 2, np.where(t < T_MOVE - ta, 0.5 * a * ta ** 2 + w * (t - ta),
                  ANGLE - 0.5 * a * (T_MOVE - t) ** 2))
    return th, np.where(t < ta, a, np.where(t < T_MOVE - ta, 0.0, -a))


TH, AL = _profile()


def joint_load(payload, picks, k):
    xk, s1, inertia = X[k], 0.0, 0.0
    items = [(m, X[i], True, X[i + 1] - X[i]) for i, m in enumerate(LINKS)]
    for i, p in enumerate(picks):
        if p is None:
            continue
        _, _, _, mm, od, _ = CATALOG[p]
        if i > 0:
            items.append((mm, X[i], False, 0.0))
        items.append((HUB_KG_PER_MM * od, X[i] + HUB_S, False, 0.0))
    items.append((payload, X[-1], False, 0.0))
    for m, x0, rod, length in items:
        if rod:
            a, b = max(x0, xk), x0 + length
            if b <= xk:
                continue
            mm = m * (b - a) / length
            s1 += mm * ((a + b) / 2 - xk)
            inertia += mm * ((b - xk) ** 3 - (a - xk) ** 3) / (3 * (b - a)) if b > a else 0.0
        elif x0 > xk:
            s1 += m * (x0 - xk)
            inertia += m * (x0 - xk) ** 2
    tau = G * s1 * np.cos(TH) + inertia * AL
    return float(np.abs(tau).max()), float(np.sqrt(np.mean(tau ** 2))), inertia


def feasible(p, load):
    _, pk, ct, _, _, jr = CATALOG[p]
    return pk >= SF * load[0] and ct >= SF * load[1] and load[2] / jr <= RATIO_MAX


def jacobi(payload, start=None, max_rounds=20):
    picks = list(start) if start else [None] * 3
    for r in range(1, max_rounds + 1):
        new = []
        for k in range(3):
            ok = [p for p in range(len(CATALOG)) if feasible(p, joint_load(payload, picks, k))]
            new.append(min(ok, key=lambda p: CATALOG[p][3]) if ok else None)
        if None in new:
            return None, r
        if new == picks:
            return new, r
        picks = new
    return None, max_rounds


def sequential(payload, start=None):
    """用 assist.select_order：质量表按关节记“选中的型号”，每个关节带上自己的壳体由轻到重试候选"""
    by_mass = {CATALOG[p][3]: p for p in range(len(CATALOG))}

    def picks_of(masses):
        return [by_mass.get(masses.get(k)) if masses.get(k) else None for k in range(3)]

    def requirement(masses, k):
        return picks_of(masses)

    def choose(k, picks):
        for p in sorted(range(len(CATALOG)), key=lambda q: CATALOG[q][3]):
            trial = list(picks)
            trial[k] = p
            if feasible(p, joint_load(payload, trial, k)):
                return p, CATALOG[p][3]
        return None, None

    start_masses = {k: CATALOG[p][3] for k, p in enumerate(start)} if start else None
    return S.sequential([2, 1, 0], requirement, choose, start=start_masses)


PAYLOADS = [0.5 * i for i in range(25)]          # 0–12 kg


def test_sequential_matches_jacobi_in_two_passes():
    worst_jacobi = 0
    for m in PAYLOADS:
        jp, jr = jacobi(m)
        res = S_ = sequential(m)
        assert S_["status"] == ("pass" if jp else "fail"), m
        if jp:
            assert [res["picks"][k] for k in range(3)] == jp, m
            assert len(res["passes"]) <= 2, m                           # 一遍选完 + 一遍确认
            worst_jacobi = max(worst_jacobi, jr)
    assert worst_jacobi >= 3                                            # 原来的同时选要多轮（书：最多 4 轮）


def test_warm_start_from_heaviest_gives_the_cold_answer():
    """书：Jacobi 从“全部最重”出发，0–12 kg 里多种负载第一轮就报供不了，其实有解。顺序法从末端选起，远端的载荷与近端质量无关，
    最重的起点被逐个换掉，结论与从零出发一致"""
    heaviest = [len(CATALOG) - 1] * 3
    jacobi_false_fail = 0
    for m in PAYLOADS:
        cold, warm = sequential(m), sequential(m, start=heaviest)
        assert warm["status"] == cold["status"], m
        if cold["status"] == "pass":
            assert warm["picks"] == cold["picks"], m
            jacobi_false_fail += jacobi(m, start=heaviest)[0] is None
    assert jacobi_false_fail > 0


def test_warm_start_failure_is_rechecked_from_zero():
    """热启动选不出时先从零质量再确认，不直接报 fail"""
    def requirement(masses, k):
        return sum(masses.values())

    def choose(k, load):
        return ("light", 1.0) if load < 5 else (None, None)

    res = S.sequential(["tip", "root"], requirement, choose, start={"tip": 9.0, "root": 9.0})
    assert res["status"] == "pass" and res["restarted"] and res["warm_start_failure"] == "tip"
    assert res["picks"] == {"tip": "light", "root": "light"}


def test_distal_first_orders_groups_by_their_tip_joint():
    groups = {"big": ["j1", "j2"], "mid": ["j3"], "wrist": ["j4", "j5", "j6"]}
    assert S.distal_first(groups, ["j1", "j2", "j3", "j4", "j5", "j6"]) == ["wrist", "mid", "big"]


def test_fail_reports_the_joint_and_stops():
    res = S.sequential(["a", "b"], lambda masses, k: k, lambda k, req: (None, None) if k == "b" else ("x", 1.0))
    assert res["status"] == "fail" and res["failed"] == "b" and res["picks"] == {"a": "x"} and not res["restarted"]
