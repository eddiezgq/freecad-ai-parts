# ADR-0264：问渠CAM 等高精加工改用问渠精确刀位——缓处加层、平面高度加层、平缓处补刀、坡度范围、顺逆铣（对标清单 B4）

- 状态：已接受（2026-12-15；项目负责人 12-15“好，继续”：P0 的 ◐ 项往 ● 推，B3 之后做 B4）
- 日期：2026-12-15
- 补充：ADR-0106 Q3c（曲面等高精铣 = FreeCAD Waterline）、ADR-0168（三维精加工、精确刀位、`waterlines`）、ADR-0188（平坦区）、ADR-0263（平行精加工）

## 背景

对标清单 B4“等高精加工”是 ◐，缺口写的是“FreeCAD Waterline；平缓区铣不到，没有补刀”。对照 Fusion Contour 参考页（出处见文末），主流等高精加工有：
缓处加层（Machine Shallow Areas、Minimum Shallow Stepdown、Maximum Shallow Stepover）、平面检测（Flat Area Detection，平面高度上加一层）、
坡度范围（Slope From / To）、顺铣 / 逆铣（Direction）、最大层深（Maximum Stepdown）。FreeCAD Waterline（OCL）只有固定层深，缓处两层之间沿面距离远大于行距，残料成台阶。

ADR-0168 已有自己的等高（`finish3d.waterlines`，精确刀位、陡缓分区的陡区在用）和平坦区精加工（ADR-0188），只差包成一道工序、补主流参数。

## 决策

1. **新工序“等高精加工”**（`zlevel`，归三维精加工一类；不叫 contour——`contour` 在工艺规划里已是“铣外轮廓”）：用 `finish3d.contour_finish`。
   原来的“曲面等高精铣”（FreeCAD Waterline）保留，已有文件照旧能算。
2. **层深**：缺省 = 行距（行距不填按残留高度 0.005 mm 反算），不超过规则切深（同陡缓分区 ADR-0184）；固定层深可填。
3. **缓处加层**（`AddCuts`，缺省开，对应 Fusion Machine Shallow Areas）：坡度 θ 处相邻两层沿面距离 ≈ 层深 / sin θ，超过行距的结点所在的那段两层中间加半层，
   只留在这些结点（外扩 2 格）上，递归到层深 / 16（`MinStepDown` 可改，对应 Minimum Shallow Stepdown）。
4. **平面高度加层**（对应 Flat Area Detection）：真平面（坡度 < 0.1°、面内接触）的高度不在层上时加一层。
5. **平缓处补刀**（`FlatCuts`，缺省开）：加层到最小层深也不够的坡度（arcsin(最小层深 / 行距)，球头 1/16 时 3.58°）以下的地方和平面，用平坦区精加工（ADR-0188）平行往复补；
   不加层时只补真平面。坡度起点大于 0 时不补。
6. **坡度范围** `SlopeFrom` / `SlopeTo`（与平行精加工共用属性）：环在范围外的地方断开。
7. **顺铣 / 逆铣** `CutDir`：climb（缺省，零件在刀路右手边）、conventional（反过来）。
8. 等高环从上往下，不按最近邻重排；补刀行接在后面按最近邻排。选刀同陡缓分区（最大的球头刀），切削参数按曲面精铣规则。

## 对标验收（ADR-0166 三条）

（结果数据在端到端测试跑完后补）

## 出处

- Fusion Contour Finishing reference：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUIDEA850013-D826-408E-B076-C613834A77F3.htm
- Mastercam 2024 Waterline 缓处部分切削（Allow partial cuts）：https://my.mastercam.com/whats-new-2024/whats-new-2024_partial_cuts_waterline
