"""三维拓扑优化（细则-F21，ADR-0355，schema/fea-topology.schema.json）

core.py    规则六面体网格上的优化器：找形状（只用 numpy、scipy）
model.py   有限元算例 → 格子：哪些格子是零件、载荷和约束落在哪些格点、哪些格子必须保留
solid.py   密度 → 光顺的实体：与原零件求交，保留区按原几何并回
study.py   整个流程与核查；强度结论只来自对新实体重新做的有限元
不联网、不调用 LLM；结果不写入零件参数。
"""
