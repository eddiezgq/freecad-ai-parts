# ADR-0177：夹具元件库第 2 版的数据格式（装在哪一层、位置精度、带条件的能力、八大类新种类、零点与 T 形槽端口）

- 状态：已接受
- 日期：2026-12-04
- 关联：ADR-0164 第 12 节（总体方案第 2 版）、第 12 节九（A3 分方案，Eddie 2026-12-04“按建议”）；ADR-0040（公开目录数据）；ADR-0055（企业私有库）

## 背景

ADR-0164 第 12 节把元件库定为按功能分八大类，每个元件带“装在哪一层”，各层有位置精度和使用条件；F7 定位误差（A2，已合并）
要从元件读出位置精度，F8（A4）要从元件读出带条件的能力。现有 `fixture_element` 品类只有孔系组合夹具一层的种类，
压紧件只有一个“夹紧力”数，没有位置精度，也没有零点、T 形槽这两种连接。

## 决策

只改格式（`schema/`），不动数据和代码（按仓库规矩，格式单独成 PR）。

1. **写法：按名字的特性，不是自由列表。** 位置精度和能力都写成 `params` 里有固定名字的参数（每个是 param-value：一个数、
   一个带公差的数，或一张表，加工况 `condition` 和出处）。名字在所有种类之间通用（例如零点卡盘、虎钳、托盘都用
   `repeatability_mm`），新种类进来一般不用改格式；只有出现新的“量”才加名字。
   - 这和德国标准 DIN 4000-190/191/192（夹具、夹紧元件、定位元件的特性表）的思路一致：按类定一组有名字的特性。
     标准正文要付费，没有拿到，名字是我们自己定的，不照抄它的条目。
   - 原分方案写的是“通用的‘数或表 + 条件’写法”。考虑过在组件顶层加 `accuracy`、`capabilities` 两个列表：那要改
     所有品类共用的 `component.schema.json`、知识库表结构（加列、迁移）、入库把关和完整性检查；而按名字的参数这些都不用动，
     完整性检查、复核、入库、搜索照旧可用。两者表达的东西一样（每条都是数或表 + 条件 + 出处），所以改用后者。
2. **装在哪一层** `layer`：machine_interface（机床接口）、zero_point（零点）、base（基础）、holding（夹持）、contact（接触）。
   只用来算精度链（F7），分类仍按八大类。
3. **位置精度**（都是 mm）：
   - **对接精度写在端口里**（它说的就是这两侧之间）：零点端口的 `repeatability_mm`（再加 `repeatability_basis`、
     `repeatability_z_mm`、`repeatability_angle_arcmin`、多卡盘之间的 `position_tolerance_mm`）；孔系端口、T 形槽端口的
     `pitch_tolerance_mm`（孔距、槽距公差，± 的半值）。
   - 元件本身的：`repeatability_mm`（虎钳、可换钻套）及同样的写法说明；`flatness_mm`、`parallelism_mm`、`perpendicularity_mm`
     （全值；`condition` 以“面=<端口 id>；基准=<端口 id>”开头写是哪个面、对哪个面；几个面不同时写最差的并注明；
     按每多长计时各自另给 `flatness_reference_length_mm` 等）；`coaxiality_mm`（钻套内外圆、定位衬套）；`position_tolerance_mm`（Ø 带直径）。
   - 重复定位精度只写单值、不小于 0。写法 `repeatability_basis`：radial（偏离均值的径向最大值）→ F7 圆盘半径 = 值；
     per_axis（每个轴向各 ±）→ 面内半径最大到 √2 倍，半径 = √2·值；full_range（全范围）→ 半径 = 值/2。
     厂商没写清时照最不利的 per_axis 算。
   - 尺寸本身的公差照旧写在尺寸参数里（param-value 的“名义值 + 上下偏差”），例如 `height_mm`、`pin_diameter_mm`。
4. **带条件的能力**（必须写 `condition`）：
   - 力：`clamping_force_n`（已有）、`holding_force_n` 保持力（快速夹钳、断压后自锁单元）、`pull_in_force_n` 拉紧力、
     `retention_force_n` 锁紧后的保持力、`max_lateral_force_n` 侧向力上限、`max_load_n`（已有）。
   - 力矩：`max_torque_nm`、`max_moment_nm`（倾覆力矩）、`max_tightening_torque_nm`（紧固件、夹紧螺钉的许用拧紧力矩）。
   - 表：`clamping_force_table`（已有：[压力 MPa, 臂长 mm, 夹紧力 N]）、`clamping_force_torque_table`
     [拧紧力矩 N·m, 夹紧力 N]（虎钳、夹紧螺钉、压板）、`pull_in_force_table` [压力 MPa, 拉紧力 N]。
   - 使用范围：`operating_pressure_range_mpa`（已有）、`tightening_torque_range_nm`。
   - 新加的这些（含 `tightening_torque_range_nm`）在格式上必须写 `condition`；表的列数格式上固定（两列表两列，`clamping_force_table` 三列）。
     已有的 `clamping_force_n`、`max_load_n` 不强制，免得旧数据作废，PR ② 补齐。
   - 零点卡盘锁紧后的力一律写 `retention_force_n`（厂商叫 holding force、Haltekraft 的也写这里）；`holding_force_n` 只给快速夹钳、
     偏心轮和断压后自锁的夹紧单元。
   - 规矩（F8 照此判，A4 实现）：表内插值、不外推；条件对不上判 `unknown`；保持力与夹紧力是两种量，互不顶替。
5. **八大类的新种类**（`element_kind` 加值；已有的值一个不删）：
   - 基础件：t_slot_plate、tombstone、rail、zero_point_pallet
   - 支承件：angle_support、riser_5axis
   - 定位件：locating_disc、locating_key、mandrel、center、locating_bush
   - 导向件：drill_bushing_press_fit、drill_bushing_renewable、drill_bushing_slip、bushing_liner、jig_plate、boring_support
   - 紧固件：t_slot_bolt、t_slot_nut、socket_screw、washer、locating_screw、pull_stud
   - 压紧件：hook_clamp、eccentric_clamp、wedge_clamp、clamping_screw、low_profile_clamp
   - 组合件：vise、zero_point_chuck、indexing_unit、multi_clamp_block
   - 其他件：adapter、adjusting_element
6. **新种类的参数**：钻套 `bushing_bore_diameter_mm`、`bushing_bore_fit`、`bushing_outer_diameter_mm`、`bushing_outer_fit`、
   `bushing_length_mm`、带肩钻套 `bushing_head_diameter_mm`、`bushing_head_thickness_mm`、可换快换钻套的锁紧件 `bushing_lock`；
   紧固件 `thread`（公制 M12、M12x1.5，也认 ×；英制 1/2-13 UNC、#10-32 UNF）、`strength_class`（8.8 等、A2-70 等、Grade 8 等）、
   `t_slot_width_mm`；偏心轮、楔块 `rise_angle_deg`、`wedge_angle_deg`、`eccentricity_mm`；虎钳 `jaw_width_mm`、`jaw_height_mm`、
   `jaw_opening_range_mm`；零点 `zero_point_system`、`pull_stud_type`。`layer` 跨两层的元件（虎钳、零点托盘）按安装接口所在层写。
7. **两种新端口**：
   - `mechanical.zero_point`：零点接口。role = chuck（卡盘一侧）或 pallet（托盘、拉钉一侧）；系统名、拉钉型号、个数与间距。
     两侧能连接要求系统名、拉钉型号相同，托盘拉钉位置落在卡盘位置上（代码核对，PR ②起）。
   - `mechanical.t_slot`：T 形槽连接。role = slot（带槽的面）或 bolt（用 T 形螺栓、螺母装上去的一面）；槽宽（带公差带）、
     槽距（> 0）、槽数、槽的可用长度、螺纹、槽距公差，ISO 299 的槽底宽 b、槽底高 c、槽总深 h。
   - 孔距、槽距公差指“任意两孔（槽）之间不超过 ±值”；厂商只给相邻孔距公差、没说不累积时不填数（写在 condition 里），F7 判缺数据。
   - 角度重复定位精度写 ± 半值；重复定位精度的转动中心取厂商测量时的参考点（一般是基准拉钉或托盘中心）。
   - 两种新端口的连接核对在 PR ② 做；在那之前接口检查（`engine/checks_interface.py` C1）只看类型就会判通过，所以 PR ② 先把这两种
     端口的对接判成 `unknown`、再加核对，PR ③ 才入库数据。

8. **分类树改八大类**（`data/taxonomy/fixture.json`）：原有叶节点编号全部保留；原“连接件”并入其他件（连接板），液压、气动缸
   并入组合件；“企业自制件”不另成类，按功能归类。新加的叶节点先不做当场生成器，只能从目录入库（表单与浏览器按
   `fixture_form.CATALOG_ONLY` 处理，前一个 PR 已合）。

## 理由

- 按名字的特性和工业现行的特性表（DIN 4000）一致，也和本仓库已有的 param-value 写法一致：每个数都带出处、工况、复核状态。
- 能力必须带条件：样本上的力都是某个扭矩、压力、臂长或压杆位置下的值；没有条件的数，F8 无法判断能不能用。
- 保持力与夹紧力分开，是 Carr Lane、DESTACO 的技术资料明确写的区别（保持力是锁住后能顶住的最大力，夹紧力一般更小）。

## 实现记录

- **PR ②（代码与数据）**：
  - 连接核对 `engine/fixture/connect.py` 的 `check_zero_point`、`check_t_slot`，接到单个连接校验（`engine/link.py`）和系统校验 C1：
    角色、系统名、拉钉型号、位置或槽宽、槽距、槽数，缺数据判 `unknown`。
  - 位置精度换 F7 误差源 `engine/workholding/locacc.py`：重复定位精度按写法换圆盘半径，加法向、角度区间，整层一起动
    （`locjac.Setup.rigid`）；孔距公差每孔 x、y 各一个区间。三层精度链（零点 → 孔系基础板 → 定位销）有手算核对。
  - 生成的元件带 `layer`（基础件、连接板 base，定位与支承 contact，压紧件与气液压缸 holding）；F3 只读 `clamping_force_n`，
    只有保持力的快速夹钳 F3 拿不到夹紧力（判 unknown）。
  - 搬数据 `tools/migrate_fixture_v2.py`：公开库 12 块诺瑞勒基础板补了 `layer`；企业私有库在本机跑。
  - PR ② 独立审查查出 4 条真问题，已改：零点精度链漏了托盘倾斜（加两个倾斜区间，倾角 2z/s 由法向重复精度与拉钉最大间距按公式算；
    只有一个卡盘时倾斜判缺数据；多卡盘时卡盘间位置度也算进去）；T 形槽只试直角会误判不通过、沿槽不限长会误判通过、容差量纲不对、
    槽距为 0 会出错（直角都对不上改判 unknown、加槽长、容差按 mm、槽距与槽长要为正）；转动中心取法写明；虎钳、多件夹紧块、
    分度部件按安装接口所在层改为 base，通用螺钉垫圈不分层，生成器每个种类都要有层（不给默认值）。另：拉钉、卡盘位置有重复判不通过，
    孔距误差源按方向起名，没有出处的数当缺数据。

- **PR ③（诺瑞勒第 2 批，2026-12-05）**：诺瑞勒官网改为对脚本返回浏览器验证页，不绕过；数据表由 Eddie 用浏览器下载后发来。
  `ingest/norelem_v2.py` 对照原页图像逐行核对录入 214 个元件：DIN 179 压装钻套 54、DIN 173 L 型可换钻套 52（内孔 3–20 mm 整数）、
  DIN 787 T 形螺栓 80（缺外形的 1 种不收）、DIN 6321 定位销 28（圆柱 14、削边 14；支承钉 A 型不收）。快速夹钳 05120 的数据表
  只给 F 不说是夹紧力还是保持力、安装孔位置没标全，这批不收。`ingest/iso286.py` 补 F 孔、n 轴（只查偏差，不参与反查）。

## 独立审查（2026-12-04，只看结果的审查者）

查出 8 条真问题，已改：重复定位精度当圆盘半径对“每轴 ±”的写法不保守（加写法字段与换算，只许单值、不小于 0，加 z 向和角度）；
三个形位公差共用一个“每多长”（拆成各自的）；保持力与零点锁紧保持力重叠（定规矩）；位置精度不知道在哪个面（对接精度移进端口，
元件上的写“面=<端口 id>”）；螺纹、性能等级的写法挡住英制和不锈钢件（放宽）；表的列数没管（固定）；ADR 与格式对必填工况不一致（改齐）；
新端口在 PR ② 前会被接口检查判通过（写明 PR ② 先判 unknown）。另补钻套肩部与锁紧件、ISO 299 槽形尺寸、虎钳钳口高。

## 影响

- 只加不删：已有数据、代码、测试照旧通过。新加的能力参数在格式上必须写 `condition`；已有的 `clamping_force_n`
  说明里本来就要求注明工况，格式上不强制（免得旧数据作废），PR ② 搬数据时补齐。
- PR ②：分类树改八大类、旧数据搬到新写法、位置精度换 F7 误差源的转换函数、零点与 T 形槽端口的连接核对。
- PR ③：逐家查条款入库。
