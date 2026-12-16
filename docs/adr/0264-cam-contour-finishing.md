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

- **行为对照**（Fusion Contour 参数）：

  | Fusion 参数 | 问渠CAM | 说明 |
  |---|---|---|
  | Maximum Stepdown | 有；缺省 = 行距，不超过规则切深 | |
  | Machine Shallow Areas / Minimum Shallow Stepdown / Maximum Shallow Stepover | 有（`AddCuts` / `MinStepDown` / 行距） | 加层只留在需要的地方 |
  | Flat Area Detection | 有（平面高度加层） | 另加平缓处平行补刀（Fusion 要另开一道平行或平坦区工序） |
  | Slope From / To | 有 | |
  | Direction：Climb / Conventional | 有 | |
  | Tolerance、Stock to Leave | 有 | |
  | Order by Depth / Bottom-Up / by Islands | 只有从上往下按层 | |
  | Machining Boundary、Tool Containment | 毛坯侧面自动判（ADR-0173）；自画边界属 B11 | |
  | Contact Point Boundary、Contact Only | 没有 | B11 一起做 |
  | Rest Machining | 三维残料精加工（B8）做 | |
  | Minimum Cutting Radius、Fillets、Thin Wall、Repeat Finishing Pass、Multi-Axis Tilting | 没有 | |
  | Smoothing、Feed Optimization | 圆弧拟合（ADR-0180）、按去除量优化进给（ADR-0232） | 拐角降速没有 |

- **结果对照**（拿不到主流软件的实际输出，用 FreeCAD Waterline / OCL 作对照：同一零件、同一刀、同一层深）：碗形型腔 + 锥台（ADR-0167 的零件），球头 Ø6、行距 / 层深 0.6；
  残留以行距 0.15、交叉的平行精加工仿真高度图为基准（仿真格 0.4 mm，去掉外圈 8 格）：

  | | FreeCAD Waterline（OCL） | 本 ADR 关掉加层、补刀 | 本 ADR 缺省 |
  |---|---|---|---|
  | 算刀路 | 1 703 s | 22 s | 57 s（1/30） |
  | 切削路程（2000 mm/min） | 4 975 mm（2.5 min） | 4 656 mm | 19 119 mm（9.6 min） |
  | 残留平均 / 99 % 分位 / 最大 | 0.024 / 0.275 / 4.0 mm | 0.026 / 0.600 / 4.0 mm | 0.004 / 0.117 / 0.157 mm |
  | 残留超过 0.05 mm 的格子 | 12.4 % | 8.7 % | 2.0 % |
  | 比基准多切 | 0.002 mm | 0.006 mm | 0.007 mm（仿真离散误差） |

  FreeCAD Waterline 碗底、平面上留 4 mm 不铣（最大残留 4.0），本 ADR 加层 + 补刀后都铣到；路程长是因为缓处真的铣了。
  测试固定：半球上相邻两层沿面距离不超过行距（解析解，CAM-435）；碗形零件上缺省 99 % 分位 < 0.15 mm、不多切、关掉加层补刀后是它的 3 倍以上（CAM-436）。
  FreeCAD Waterline 一道要 28 分钟，不放进测试，对照数一次性测、记在本表。
- **界面对照**：Fusion“选刀 → 设层深、缓处加层 → 确定”三步；我们“加工序（自动选刀）→ 需要时在‘等高精加工’页改坡度、顺逆铣、加层”同样三步以内。

B4 仍是 ◐：边界控制、Contact Only、按岛 / 自下而上排序、最小切削半径、薄壁没做；结果对照用的是 FreeCAD Waterline 而不是主流软件同件输出。

## 出处

- Fusion Contour Finishing reference：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUIDEA850013-D826-408E-B076-C613834A77F3.htm
- Mastercam 2024 Waterline 缓处部分切削（Allow partial cuts）：https://my.mastercam.com/whats-new-2024/whats-new-2024_partial_cuts_waterline
