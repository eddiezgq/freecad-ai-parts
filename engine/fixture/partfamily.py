"""零件族（ADR-0260 第一节，S3）：零件面邻接矩阵 A_p 的图指纹 + 装夹码 → 零件族、相似零件排序。

纯函数：不联网、不调 AI、不读文件。
- **图指纹**：Weisfeiler–Lehman（WL）子树特征（Shervashidze 等 2011）。节点初始标签 = 面的类型（平面、圆柱、圆锥……），
  每一轮把节点标签换成“自己的标签 + 邻居（相交边类型, 邻居标签）的有序列表”的摘要，做 ROUNDS 轮；
  各轮的标签计数（标签前面带轮号 r0:、r1:……）合在一起就是指纹。摘要用 SHA-1 取前 12 位，跨机器、跨进程都一样。
- **相似度**：各轮计数向量分别求余弦、再取平均（归一化的 WL 核），0–1；只看拓扑，与尺寸无关（大小由装夹码的尺寸档管）。
  同一零件按比例放大缩小、只改尺寸不改拓扑的变型，相似度是 1。
- **零件族**：先按装夹码分（大类、首选定位方式相同才可能同族：在本仓库语料上，只看拓扑的最近邻多数与看图判的大类不一致——
  数由 tools/fixture_m1/part_families.py 算出、写进结果——拓扑指纹区分大类的能力弱，大类按装夹码的比例判据，指纹只在一个装夹码键里用）；
  同一键里相似度 ≥ LINK 的连成一族（连通分量）——拓扑几乎一样，同一套方案模板、同一组参数映射可以直接套用。
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from collections.abc import Mapping, Sequence

from engine.fixture.matrices import PartMatrix

ROUNDS = 3        # WL 轮数：看到三层邻居，够分辨孔、台阶、槽这类特征的组合；经验默认值，没有按语料调
LINK = 0.90       # 连成一族的相似度下限：“拓扑几乎一样”的主观上限（同构、尺寸变型是 1）；不是按语料调的——语料里还没有同族的变型件，
                  # 最相近的两个零件只有 0.52（ADR-0260 S3）


def _h(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:12]


def fingerprint(pm: PartMatrix, rounds: int = ROUNDS) -> Counter:
    """A_p → WL 指纹（标签计数）"""
    nb: list[list[tuple[str, int]]] = [[] for _ in range(pm.n)]
    for (a, b), e in pm.adj.items():
        nb[a].append((e["kind"], b))
        nb[b].append((e["kind"], a))
    lab = [f"s:{f['surface']}" for f in pm.faces]
    out = Counter(f"r0:{x}" for x in lab)
    for r in range(rounds):
        lab = [_h(f"{r}|{lab[i]}|" + ",".join(sorted(f"{k}:{lab[j]}" for k, j in nb[i]))) for i in range(pm.n)]
        out.update(f"r{r + 1}:{x}" for x in lab)
    return out


def similarity(a: Mapping[str, int], b: Mapping[str, int]) -> float:
    """两个指纹的相似度：各轮余弦的平均"""
    def split(f):
        out: dict[str, dict[str, int]] = {}
        for k, v in f.items():
            r, _, lab = k.partition(":")
            out.setdefault(r, {})[lab] = v
        return out
    ra, rb = split(a), split(b)
    keys = sorted(set(ra) | set(rb))
    if not keys:
        return 0.0
    tot = 0.0
    for r in keys:
        x, y = ra.get(r, {}), rb.get(r, {})
        dot = sum(v * y.get(k, 0) for k, v in x.items())
        nx = math.sqrt(sum(v * v for v in x.values()))
        ny = math.sqrt(sum(v * v for v in y.values()))
        tot += 0.0 if nx == 0 or ny == 0 else dot / (nx * ny)
    return tot / len(keys)


def _finder(parent: dict[str, str]):
    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    return find


def families(parts: Mapping[str, tuple[Mapping, Mapping[str, int]]], link: float = LINK) -> list[dict]:
    """{零件名: (装夹码结果, 指纹)} → 零件族列表。每族：class、mode、members、
    min_link（族里已连上的边（≥ link）里最小的相似度，不是成员两两的最小值——链式连通时不相邻的两个成员可能低于 link；单个零件为 None）、
    min_pair（成员两两相似度的最小值；单个零件为 None）。按 key、首个成员排序，结果确定"""
    groups: dict[tuple, list[str]] = {}
    for name, (code, _) in parts.items():
        groups.setdefault((code["shape_class"], code.get("preferred")), []).append(name)
    out = []
    for key, names in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        names = sorted(names)
        parent = {n: n for n in names}
        find = _finder(parent)
        edges = {}
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                s = similarity(parts[a][1], parts[b][1])
                if s >= link:
                    parent[find(a)] = find(b)
                    edges[(a, b)] = s
        comp: dict[str, list[str]] = {}
        for n in names:
            comp.setdefault(find(n), []).append(n)
        for members in sorted(comp.values()):
            inner = [s for (a, b), s in edges.items() if a in members and b in members]
            pairs = [similarity(parts[a][1], parts[b][1]) for i, a in enumerate(members) for b in members[i + 1:]]
            out.append({"class": key[0], "mode": key[1], "members": members,
                        "min_link": round(min(inner), 4) if inner else None,
                        "min_pair": round(min(pairs), 4) if pairs else None})
    return out


def groups(codes: Mapping[str, Mapping]) -> list[dict]:
    """零件组（成组技术的“组”）：装夹码大类、首选定位方式都相同的零件——同一个方案族骨架能装。{零件名: 装夹码结果} → 列表"""
    out: dict[tuple, list[str]] = {}
    for name, code in codes.items():
        out.setdefault((code["shape_class"], code.get("preferred")), []).append(name)
    return [{"class": k[0], "mode": k[1], "members": sorted(v)}
            for k, v in sorted(out.items(), key=lambda kv: (kv[0][0], kv[0][1] or ""))]


def nearest(name: str, parts: Mapping[str, tuple[Mapping, Mapping[str, int]]], k: int = 3) -> list[tuple[str, int, float]]:
    """相似零件（找旧方案套用）：先按装夹码接近程度（clampcode.same_family_rank：0 最近），再按指纹相似度从高到低。
    返回 [(零件名, 装夹码档, 相似度)]，不含自己"""
    from engine.fixture.clampcode import same_family_rank
    code, fp = parts[name]
    rows = [(o, same_family_rank(code, c), similarity(fp, f)) for o, (c, f) in parts.items() if o != name]
    rows.sort(key=lambda r: (r[1], -r[2], r[0]))
    return [(o, r, round(s, 4)) for o, r, s in rows[:k]]


def similarity_matrix(names: Sequence[str], fps: Mapping[str, Mapping[str, int]]) -> list[list[float]]:
    return [[round(similarity(fps[a], fps[b]), 4) for b in names] for a in names]
