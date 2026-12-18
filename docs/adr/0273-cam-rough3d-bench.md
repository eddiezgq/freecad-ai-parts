# ADR-0273：问渠CAM 三维开粗对标补全（二）——加工边界、按区域排序、下刀与连接参数、拐角降速、参数面板（对标清单 B1）

- 状态：已接受（2026-12-18；项目负责人 12-15“好，继续”、12-18“好”：P0 的 ◐ 项往 ● 推；B5–B8 之后回到 B1）
- 日期：2026-12-18
- 补充：ADR-0167（三维开粗 / 残料开粗：每层求刀能到的区域 + Adaptive2d 恒负荷清料）、ADR-0262（细分层只铣台阶、刀杆刀柄避让）、
  ADR-0266（残料来源参考刀）、ADR-0268（三维精加工加工边界，本 ADR 让三维开粗用同一套边界属性）

## 背景

对标清单 B1“三维开粗”是 ◐，备注写着“缓坡加层、拐角降速、连接页、预钻孔下刀没做”，B11 写着“三维开粗没有边界”。
对照 Fusion 3D Adaptive Clearing 参考页（出处见文末），主流的参数分五页，问渠缺的是：

- **Geometry**：Machining Boundary（Bounding box / Silhouette / Selection / None）、Tool Containment（inside / center / outside）、
  Additional Offset。问渠三维开粗没有加工边界，只能整件开。
- **Passes**：Order by Depth / **Order by Area**（一个型腔铣到底再换下一个，省来回跑）；Feed Optimization（拐角降速：
  Maximum Directional Change、Reduced Feed Distance、Reduced Feedrate）。问渠只能按层，进给全程一个值。
- **Linking**：Maximum Stay-Down Distance、Lift Height、Ramp Type（Helix / Plunge / Predrill）、Ramping Angle、Helical Ramp Diameter、
  Ramp Clearance Height。问渠内核写死：不抬刀距离 3 倍刀径、抬刀 0.5 mm、螺旋角 2°、螺旋直径自动、从上一层上方 0.5 mm 起螺旋，
  工序上一个都改不了。

## 决策

1. **加工边界**：三维开粗、三维残料开粗用三维精加工的边界属性（ADR-0268）：`BoundaryMode`（none / box 零件外形框 / silhouette 零件影子 /
   curves 选中草图的封闭线）、`Containment`（center / inside / outside）、`BoundaryOffset`、`AvoidSketches` + `AvoidClear`（避让区域）。
   做法：在开粗的 XY 网格上（格宽 = 公差 / √2）按每格刀心到边界的有符号距离判“刀心能不能放在这格”，门槛与 ADR-0268 相同
   （刀心在边界上 −偏置、刀在里 R + 偏置、刀在外 −R − 偏置）；零件影子用“格子上有零件”的距离变换求有符号距离；避让区域整把刀不进
   （到避让区域边界的距离 ≥ R + 避让间隙）。每层“刀尖能到的格子”再与它取交，后面分区域、Adaptive2d 清料照旧。
   接触点边界、只铣 / 避开选中面、只在接触零件处走刀对开粗没有意义（主流的三维开粗也没有），设了就报错说明。
   跨未清区域的连接回安全高度（ADR-0167），安全高度上从避让区域上方经过——避让区域只管切削，与 Fusion Avoid 相同，写进说明。
2. **排序** `RoughOrder`：`depth`（缺省，按层，原样）/ `area`（按区域）。按区域：每层把要铣的格子分成连通块，每块接到上一项里与它重叠最多的块
   底下，成一棵树，先序遍历——上面整块铣完，往下分成几个型腔时一个型腔铣到底再去下一个。细分层排在它下面那个主层之后（ADR-0262）的关系
   在树里不变（细分层接在那个主层的块下面）。每块单独交给 Adaptive2d。
3. **下刀与连接**：
   - `RampType`：`helix`（缺省，螺旋下刀，原样）/ `plunge`（在 Adaptive2d 给的起点直插，用下刀进给）。预钻孔下刀不做。
   - `RampAngle`（度，缺省 2，原样）、`RampDia`（螺旋最大直径 mm，0 = 自动，原样；交给 Adaptive2d 的 helixRampDiameter）、
     `RampClear`（从上一层上方多高开始螺旋，mm，缺省 0.5，原样）。
   - `StayDown`（不抬刀最大距离 mm，0 = 缺省 3 倍刀径，原样；交给 Adaptive2d 的 keepToolDownDistRatio = 距离 ÷ 刀径）、
     `LiftHeight`（已清区域里换位抬多高 mm，缺省 0.5，原样；途中碰零件照旧改回安全高度，ADR-0182）。
4. **拐角降速** `FeedOpt`（缺省关）+ `FeedOptAngle`（方向变化超过多少度算拐角，缺省 10°）、`FeedOptDist`（拐角前多远开始降，缺省 2 mm）、
   `FeedOptPct`（降到切削进给的百分之几，缺省 50）。判拐角：每个切削点前后各取一段不短于 `max(刀径 / 4, 0.2 mm)` 的弦，两弦方向夹角
   超过门槛就是拐角候选（Adaptive2d 的路径点很密，只看相邻两段会漏掉圆滑的急弯）；弦长以内连着的几个候选点算同一个拐角，取转得最急的那点；拐角之前沿路径 `FeedOptDist` 以内的切削动作进给降到
   设定值（终点在这段里的动作整段降，偏保守），拐过以后恢复。只降切削进给，下刀进给不动。
5. **参数面板**：三维开粗、三维残料开粗加一页“三维开粗”：排序、下刀方式、螺旋角、螺旋直径、螺旋起始高度、不抬刀距离、抬刀高度、拐角降速
   四项；加工边界页对这两道工序也显示（接触点、选中面、只在接触处走刀三项灰掉）。新属性旧文档打开时补上，缺省值 = 原来的行为，复制工序带着走。
6. **不做**：Machine Shallow Areas（缓坡加层：问渠已有细分层 + 平面识别，ADR-0173 / ADR-0262，缓坡不再另加）、预钻孔下刀与 Entry Positions、
   Ramp Taper Angle、Maximum Ramp Stepdown、Slot Clearing、Minimum Cutting Radius、Direction（Adaptive2d 没有这个开关）、
   Feed Optimization 的 Reduced Feed Radius 与 Only Inner Corners、与主流同件并排。

## 对标验收（ADR-0166 三条）

- **行为对照**（Fusion 3D Adaptive Clearing reference）：

  | Fusion 参数 | 问渠CAM | 说明 |
  |---|---|---|
  | Machining Boundary（Bounding box / Silhouette / Selection / None）、Tool Containment、Additional Offset | 有 | 与三维精加工同一套属性 |
  | Avoid / Rest Machining、Ignore Stock Less Than | 有 | 避让区域本 ADR；残料 ADR-0266 |
  | Order by Depth / Order by Area | 有（`RoughOrder`） | |
  | Fine Stepdown、Flat Area Detection | 原来就有 | ADR-0173、ADR-0262 |
  | Machine Shallow Areas | 无 | 细分层 + 平面识别代替 |
  | Feed Optimization（Maximum Directional Change、Reduced Feed Distance、Reduced Feedrate） | 有（`FeedOpt…`） | Reduced Feed Radius、Only Inner Corners 无 |
  | Maximum Stay-Down Distance、Lift Height | 有（`StayDown`、`LiftHeight`） | |
  | Ramp Type Helix / Plunge | 有（`RampType`） | Predrill 无 |
  | Ramping Angle、Helical Ramp Diameter、Ramp Clearance Height | 有（`RampAngle`、`RampDia`、`RampClear`） | |

- **结果对照**（拿不到主流软件的实际输出，用解析解对照），标准题见 `tests/test_cam_rough3d_bench_0273.py`：
  1. 边界：100 × 80 平板上两个 20 × 20 深 10 的方坑，草图边界框住左坑（x 0–50），刀心在边界上：所有切削点 x ≤ 50 + 格宽；刀在里：
     刀心离边界 ≥ R − 格宽；避让区域框住右坑：切削点离避让区域边界 ≥ R − 格宽、右坑不铣。
  2. 按区域：同一零件按区域排序时，切削 Z 序列先在一个坑里递减到坑底，再到另一个坑（坑之间不来回）；按层时两个坑每层交替。
     两种排序铣掉的格子相同（仿真高度图差 ≤ 公差）。
  3. 下刀：直插时每个区域第一刀是竖直下刀（XY 不变）；螺旋起始高度 = 上一层 + `RampClear`；`StayDown`、`RampDia` 传到 Adaptive2d。
  4. 拐角降速：正方形路径（边长 20）四个 90° 拐角，拐角前 2 mm 内的动作进给 = 50 %，其余 = 100 %；半径 50 的大圆弧不降。
  5. 缺省不变：不设新属性时刀路与原来逐点相同。
- **界面对照**：Fusion 分 Geometry / Passes / Linking 三页放这些参数；问渠放在“三维开粗”“加工边界”两页（用时与刀路见下）。

## 用时

ADR-0262 的碗形型腔 + 锥台（100 × 80 × 30），φ10 平底刀、层深 3、细分 0.5、公差 0.2，整道工序（含逐点查过切）：

| 设置 | 用时 | 动作数 |
|---|---|---|
| 缺省（按层、螺旋） | 69.7 s | 10479 |
| 按区域 | 84.4 s | 10528 |
| 加工边界只框左半边 | 36.8 s | 8280 |
| 直插 + 不抬刀 60 mm | 74.3 s | 10179 |
| 拐角降速（10°、2 mm、50 %） | 70.1 s | 10513（1587 段降速） |

按区域多花的时间在每块单独调一次 Adaptive2d。

## 出处

- Autodesk Fusion：3D Adaptive Roughing reference（help.autodesk.com/cloudhelp/ENU/Fusion-CAM/files/GUID09E44604-DAD8-47D6-ADC6-C100869DE724.htm）
