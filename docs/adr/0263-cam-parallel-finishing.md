# ADR-0263：问渠CAM 平行精加工改用问渠自己的精确刀位——角度、坡度范围、单向 / 往复、交叉行（对标清单 B3）

- 状态：已接受（2026-12-15；项目负责人 12-15“好，继续”：P0 的 ◐ 项往 ● 推，B1 之后做 B3）
- 日期：2026-12-15
- 补充：ADR-0106 Q3c（曲面平行精铣 = FreeCAD Surface）、ADR-0168（三维精加工、精确刀位 drop）、ADR-0169（提速）

## 背景

对标清单 B3“平行精加工”是 ◐，缺口写的是“FreeCAD Surface（OCL），计算要几分钟（主流秒级）”。对照 Fusion Parallel 参考页（出处见文末），
主流平行精加工还有：任意行的方向（Pass Direction）、坡度范围（Slope From / To，只铣某个坡度区间的面）、单向 / 往复（One Way / Other Way / Both Ways）、
交叉行（Add Perpendicular Passes）。现在的“曲面平行精铣”是 FreeCAD 3D Surface 包 OCL，这几项都没有，碗形型腔一道要 161 s。

ADR-0168 已经有自己的精确刀位（`finish3d.drop`，按三角网格算刀尖最低高度，陡缓分区、等残高都在用）和 `finish3d.parallel`（陡缓分区的缓区就是它），
只差包成一道工序、补上主流的参数。

## 决策

1. **新工序“平行精加工”**（`parallel`，归三维精加工一类，FINISH3D_KINDS）：用 `finish3d.parallel_finish`，刀位按公差沿行加密、逐点查过切（同其它三维精加工）。
   原来的“曲面平行精铣”（FreeCAD Surface）保留，已有文件照旧能算。
2. **参数**（工序属性，面板“平行精加工”页）：
   - 行的方向 `PassAngle`（度，从 +X 量起；小于 0 = 沿零件长边，缺省）；
   - 坡度范围 `SlopeFrom` / `SlopeTo`（度，缺省 0 ~ 90）：每个刀位按接触点处零件面的坡度判，范围外的地方把行断开；起始坡度大于 0 时刀下没有零件的地方也不走；
   - 走刀方向 `PassDir`：both 往复（缺省）、one_way 都沿行的方向、other_way 都反过来；单向时不按最近邻重排（重排会把行反过来，顺铣变逆铣）；
   - 交叉行 `CrossPass`：再加一组转 90° 的行；
   - 行距、余量、公差、离钳口高度同其它三维精加工（行距不填按残留高度 0.005 mm 反算）。
3. **选刀**同陡缓分区（按零件内凹圆角选最大的球头刀，ADR-0173），切削参数按曲面精铣规则。

## 对标验收（ADR-0166 三条）

- **行为对照**（Fusion Parallel 参数）：

  | Fusion 参数 | 问渠CAM | 说明 |
  |---|---|---|
  | Pass Direction | 有 | |
  | Stepover（缺省 95 % × (刀径 − 圆角)） | 有；不填按残留高度 0.005 mm 反算 | 球头刀按残留高度更合理，缺省不同，写明 |
  | Direction：One Way / Other Way / Both Ways | 有 | |
  | Slope From / To | 有 | |
  | Add Perpendicular Passes | 有 | |
  | Tolerance、Stock to Leave | 有 | 负余量（电极）没有 |
  | Machining Boundary、Tool Containment | 毛坯侧面自动判（ADR-0173 contain）；自画边界属 B11 | |
  | Contact Point Boundary、Contact Only | 没有 | B11 一起做 |
  | Machine Steep Areas、Minimum Steep Stepover | 没有单独开关，陡缓分区工序（B5）做这件事 | |
  | Multiple Depths、Up / Down Milling、Simple Ordering | 没有 | |
  | Rest Machining | 三维残料精加工（B8）做 | |
  | Smoothing、Feed Optimization | 圆弧拟合（ADR-0180）、按去除量优化进给（ADR-0232） | 拐角降速没有 |

- **结果对照**（拿不到主流软件的实际输出，用 FreeCAD Surface / OCL 作对照：同一零件、同一刀、同一行距）：碗形型腔 + 锥台（ADR-0167 的零件），球头 Ø6、行距 0.6、沿 X：

  | | FreeCAD Surface（OCL） | 本 ADR |
  |---|---|---|
  | 算刀路 | 161 s | 5.6 s（1/29） |
  | 程序段数 | 14 356 | 9 570 |
  | 切削时间（2000 mm/min） | 7.3 min | 7.1 min |
  | 材料去除仿真高度图逐格差 | — | 平均 0.001 mm，99 % 的格子差不超过 0.036 mm |

  测试固定：算刀路时间不到 OCL 的 1/5、高度图平均差不到 0.01 mm（验证目录 CAM-434）；坡度范围对照解析解 (ρ + R)·sin θ（CAM-433）。
- **界面对照**：Fusion“选刀 → 设方向、行距 → 确定”三步；我们“加工序（自动选刀）→ 需要时在‘平行精加工’页改方向、坡度、单向”同样三步以内。

B3 仍是 ◐：边界控制、Contact Only、多层、上下坡分开、拐角降速没做；结果对照用的是 FreeCAD Surface 而不是主流软件同件输出。

## 出处

- Fusion Parallel Finishing reference：https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUID17CC1F90-A2A5-4CC3-80EB-B7972E327E0F.htm
