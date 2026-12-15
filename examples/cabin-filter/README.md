# 汽车空调滤芯整案（M52，ADR-0259）

问渠第一个“市场导向产品设计”整案：特斯拉 Model 3 / Model Y 通用座舱滤芯（OE 1107681-00-A）高端款。

- `build_model.py`：参数化模型，出 STEP：框架（含底边防潮挡水带）、褶包三层（粗效无纺布 0.25、椰壳活性炭 0.73、H13 熔喷 0.30 mm，各一个实体，圆角折痕）、褶包两端热熔胶封边、褶沟里的打褶胶线（每面 3 条）、上游密封条；`{"only": [零件名]}` 只导出一个零件。
  缺省安装尺寸 244 × 143 × 32 mm（MANN-FILTER FP 25 015 目录），35 褶、褶高 30 mm、滤材合计 1.28 mm。
  `python examples/cabin-filter/build_model.py out.step --pleats 35`
- 流体分析：`analysis.run("cfd", {"analysis": "pleat", ...})` 扫褶数；`{"analysis": "duct", ...}` 出整片压降—风量曲线。
  滤材系数 d、f 用 `analysis.cfd.porous.coeffs_from_media` 由滤材数据表换算，仓库里不放任何滤材参数。

尺寸、褶数、挡水带高度都是设计初值：最终尺寸由代工厂测绘原厂件后改参数，挡水带高度由淋水试验定。
市场、定价等商业内容不在本仓库。
