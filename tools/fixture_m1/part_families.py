"""零件族（ADR-0260 S3）：20 个零件的面邻接矩阵指纹、相似度矩阵、零件族、相似零件。

    PYTHONPATH=. python3 tools/fixture_m1/part_families.py

写 examples/fixtures/auto/part_families.json。装夹码照 ADR-0256 T2（clampcode.code），指纹照 engine/fixture/partfamily。
"""

from __future__ import annotations

import json
from pathlib import Path

from engine.fixture import clampcode as C
from engine.fixture import matrices as M
from engine.fixture import partfamily as PF
from engine.fixture import topology as T

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "examples" / "fixtures" / "auto" / "part_families.json"


def corpus() -> list[tuple[str, str, str | None]]:
    idx = json.loads((ROOT / "examples/fixtures/parts/index.json").read_text(encoding="utf-8"))
    rows = [(p["id"], p["geometry"], p.get("eyeball_class")) for p in idx["parts"]]
    return rows + [("wqls_l", "examples/fixtures/m1/wqls_l_geometry.json", None),
                   ("wqls_u", "examples/fixtures/m1/wqls_u_geometry.json", None)]


def main() -> None:
    parts, eyeball = {}, {}
    for name, path, eye in corpus():
        g = json.loads((ROOT / path).read_text(encoding="utf-8"))
        cc = C.code(g, T.recognize(g))
        parts[name] = (cc, PF.fingerprint(M.part_matrix(g)))
        eyeball[name] = eye
    names = list(parts)
    fams = PF.families(parts)
    sim = PF.similarity_matrix(names, {n: parts[n][1] for n in names})
    labeled = [i for i, n in enumerate(names) if eyeball[n]]
    hit = 0
    for i in labeled:                                   # 只看拓扑的最近邻（不含自己）是否与看图判的大类一致
        j = max((k for k in range(len(names)) if k != i), key=lambda k: (sim[i][k], -k))
        hit += eyeball[names[j]] == eyeball[names[i]]
    out = {"format": "fixture-part-families/1",
           "topology_nn_vs_eyeball": {"same": hit, "of": len(labeled),
                                      "meaning": "有看图大类的零件里，只看拓扑指纹的最近邻与它的看图大类相同的个数（最近邻没标的算不同）"},
           "note": "ADR-0260 S3：零件族 = 装夹码键（大类、首选定位方式）里面邻接矩阵指纹相似度 ≥ "
                   f"{PF.LINK} 的连通分量；指纹是 WL {PF.ROUNDS} 轮、各轮余弦取平均",
           "parts": [{"part": n, "class": parts[n][0]["shape_class"], "preferred": parts[n][0].get("preferred"),
                      "code": parts[n][0]["family"], "eyeball_class": eyeball[n],
                      "labels": len(parts[n][1]), "nearest": PF.nearest(n, parts)} for n in names],
           "groups": PF.groups({n: parts[n][0] for n in names}),
           "families": fams,
           "names": names,
           "similarity": sim}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(out["groups"]), "组；", len(fams), "个拓扑族，其中多成员", sum(1 for f in fams if len(f["members"]) > 1))


if __name__ == "__main__":
    main()
