# ADR-0271：问渠CAM 三维精加工边界控制——加工边界、刀具位置、附加偏置、接触点边界、只铣 / 避开选中面、只在接触零件处走刀（对标清单 B11）

- 状态：已接受（2026-12-16；项目负责人 12-15“好，继续”：P0 的 ◐ 项往 ● 推；B3、B4 的缺口都写着“边界控制没做”，B11 一起补）
- 日期：2026-12-16
- 补充：ADR-0168（三维精加工、精确刀位 `finish3d.drop`）、ADR-0173（毛坯侧面自动判，刀心不出）、ADR-0263（平行精加工）、ADR-0264（等高精加工）

## 背景

对标清单 B11“边界控制”是 ◐，只有“可选面”；B3 平行精加工、B4 等高精加工的缺口也都写着“边界控制、Contact Only 没做”。
对照 Fusion 平行精加工参考页的 Geometry 页（出处见文末），主流三维精加工的边界控制有：

- **Machining Boundary**（加工边界）：None / Bounding box（零件外形框）/ Silhouette（零件俯视的影子）/ Selection（选的封闭曲线）。
- **Tool Containment**（刀具位置）：Inside（整把刀在边界里）/ Center（刀心在边界上）/ Outside（刀刃可以压到边界外）。
- **Additional Offset**（附加偏置）：正值把边界往外推，Inside 时往里推。
- **Contact Point Boundary**（接触点边界）：边界限制刀与零件的接触点，而不是刀心——面的坡度沿边变化时，刀心边界会在边上留料或铣过界。
- **Contact Only**（只在接触零件处走刀）：关掉时刀路一直走到边界、跨过零件上的开口。
- **Surface Manager**（原 Avoid/Machine Surfaces）：选中的面 Machine（只铣）/ Avoid（避开，带避让间隙）/ Ignore / Fixture。

问渠CAM 三维精加工（陡缓分区、等残高、清根、三维残料精加工、平坦区、螺旋、放射、平行、等高九道）现在只有 ADR-0173 的“毛坯侧面那一边刀心不出”，
用户不能画边界、不能只铣某几个面、不能避开某几个面。

## 决策

1. **一道统一的裁剪**（`analysis/cam/boundary.py`，九道三维精加工都走它）：各工序照旧出刀路（刀位点 = 精确刀尖高度），去点（ADR-0247）之前按边界逐点判“留 / 不留”，
   在留与不留之间二分找到分界点（XY 误差 ≤ 公差 / 4），刀路在分界点断开。闭环（等高环）断开后首尾相接的两段并回一段。
   段与段之间判之前先把刀路按 0.5 mm（刀半径小于 1 mm 时按半径的一半）加密，加密点和分界点的高度在相邻两刀位之间线性插值——
   与去点同一个前提（工序出的刀路相邻点连线离真刀位不超过公差，ADR-0247），出完后照旧逐点查过切（ADR-0168），有过切不出程序。
2. **加工边界**（`BoundaryMode`）：
   - `none`（缺省，与原来相同）；
   - `box`：零件 XY 外形框；
   - `silhouette`：零件俯视的影子——“刀心正下方有没有零件”用半径 0.0001 mm 的平底刀做精确刀位判（`drop` 有没有接触）；
   - `curves`：选中的草图（`BoundarySketches`）里的封闭线，按公差离散成多边形，多个、嵌套按奇偶算（套在里面的是洞）。
   多边形用到边界的有符号距离（里正外负）判；影子没有距离，刀在里 / 刀在外用刀刃一圈 24 个点加半径一半处 12 个点判（凹角处误差 ≤ R·(1 − cos 7.5°) ≈ 0.009 R）；
   为了快，先在 0.25 mm 结点上判一遍“有没有零件”，离影子边远于 R + 2 格的刀位直接定，只有边附近的刀位按一圈判（窄于 0.25 mm 的缝看不见）。
3. **刀具位置**（`Containment`）与**附加偏置**（`BoundaryOffset`，同 Fusion 的符号约定）：
   `center` 留“有符号距离 ≥ −偏置”；`inside` 留“≥ 刀半径 + 偏置”；`outside` 留“≥ −刀半径 − 偏置”。刀半径取真刀（不含径向余量）。
4. **接触点边界**（`ContactPoint`）：勾上时用精确刀位的接触点（`drop` 的 cc）代替刀心判边界，刀具位置不看；刀下没有零件（落在最低面上）时仍用刀心。
5. **避让区域**（`AvoidSketches`）：选中草图的封闭线围成的区域，整把刀不进去（留“到避让区域的有符号距离 ≤ −刀半径 − 避让间隙”）。
6. **选中面**（`SurfFaces` + `SurfMode`）：
   - `touch`（只铣选中面，= Fusion 的 Machine / Contact Point Boundary 选面）：留“刀落在选中面上”的刀位；
   - `avoid`（避开选中面，= Fusion 的 Avoid）：去掉“刀碰到选中面”的刀位；避让间隙 `AvoidClear` > 0 时用放大了间隙的刀判。
   判法都用精确刀位：零件网格按面逐个三角化、拼成整件，选中面的三角形单独成一个网格（与整件同一批三角形），
   同一 XY 上选中面网格的刀位高度 ≥ 整件刀位高度 − 1e-6 mm 就是“落在选中面上”；放大间隙 d 的刀在选中面上的刀尖高度 + d ≥ 整件刀位高度就是“离选中面不到 d”。
7. **只在接触零件处走刀**（`ContactOnly`）：去掉刀下没有零件、或只落在最低面（钳口顶面 / 零件底面）上的刀位。
8. **连刀**：有避让区域或避开选中面时，刀路之间贴着零件走过去（直线连、沿表面走，ADR-0169）和圆弧进退刀都要求经过的点都不碰避让区 / 避让面，否则抬刀；
   其余情况与原来相同（主流软件的连刀也可以越出加工边界）。
9. **与 ADR-0173 叠加**：毛坯侧面刀心不出照旧，边界控制在它之后再裁。
10. **界面**：三维精加工的设置页加“加工边界”页：边界（无 / 零件外形框 / 零件影子 / 选中的草图）、刀具位置、附加偏置、接触点边界、
    “用选中的草图做边界 / 避让区域”按钮、选中面（不用 / 只铣选中面 / 避开选中面）+“用选中的面”按钮、避让间隙、只在接触零件处走刀。
    新建工序缺省不加边界（与原来相同）。

## 对标验收（ADR-0166 三条）

- **行为对照**（Fusion 平行 / 等高精加工 Geometry 页）：

  | Fusion | 问渠CAM | 说明 |
  |---|---|---|
  | Machining Boundary：None / Bounding box / Silhouette / Selection | 有 | Selection 用草图的封闭线（多个、可嵌套） |
  | Tool Containment：Inside / Center / Outside | 有 | |
  | Additional Offset | 有 | 符号约定同 Fusion |
  | Contact Point Boundary | 有 | |
  | Contact Only | 有 | |
  | Surface Manager：Machine / Avoid（+ 间隙） | 有（只铣 / 避开选中面 + 避让间隙） | Ignore、Fixture、每组各自余量没有 |
  | Avoid 区域（另一组边界） | 有（避让区域，整刀不进） | |
  | Rest Machining | 三维残料精加工（B8） | |
  | 三维开粗的边界 | 没有 | 本 ADR 只管九道三维精加工 |
  | 在三维里画边界、按面边线自动生成边界 | 没有 | 边界只能用草图 |

- **结果对照**（拿不到主流软件的实际输出，用解析解对照）：标准题见 `tests/test_cam_boundary_0268.py`：
  平板上的平行刀路被方形边界裁断，三种刀具位置 × 正负偏置的端点 = 解析位置 ±公差 / 4（CAM-439）；
  台阶零件“只铣下面那块”的刀位从 x = 台阶 + R 开始，避开上面那块、带间隙 d 时从 x = 台阶 + R + d 开始；
  45° 斜面上球头刀的接触点边界比刀心边界多走 R / √2；影子边界三种刀具位置的端点 = 零件外形 ±R（CAM-440）。
- **用时**（碗形型腔 + 锥台，球头 Ø6 等高精加工、行距 0.6，整道工序含出刀路、裁剪、查过切）：不加边界 32 s；影子、刀在里 39 s；
  草图边界（中间 40 × 40）31 s；只在接触零件处走刀 37 s。
- **实机**：没有机床，未做。

B11 仍是 ◐（三维开粗没有边界，边界只能用草图画）。B3、B4 的“边界控制、Contact Only 没做”由本 ADR 补上。

## 出处

- Autodesk Fusion：Parallel Finishing reference（Geometry 页：Machining Boundary、Tool Containment、Additional Offset、Contact Point Boundary、Contact Only、Surface Manager）
  https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUID17CC1F90-A2A5-4CC3-80EB-B7972E327E0F.htm
- Autodesk Fusion：Avoid/machine surfaces（Surface Manager：Avoid / Machine / Ignore / Fixture）
  https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUIDFCF0C83A-507A-48E3-9F08-15F104B20CBF.htm
- Autodesk Fusion：Limit Tool Contact Points with Boundaries reference
  https://help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUIDA16162AB-95D5-4086-B54D-926B9A9BB429.htm
