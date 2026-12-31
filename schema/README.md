# schema

全项目的共同契约：组件（Component）、端口（Port）、连接规则（Rule）、系统（System）的 JSON Schema（Draft 2020-12），以及端口类型库。表示约定见 [ADR-0010](../docs/adr/0010-schema-representation.md)，字段规格见实施细则第四至六节。

## 目录

| 路径 | 内容 | 状态 |
| --- | --- | --- |
| `common/param-value.schema.json` | 参数值结构（单值 / 范围 / 公差，来源、方式、置信度、复核）及类型化变体 | M1 issue #2 |
| `common/port-base.schema.json` | 端口公共字段（id、type、dir、motion、frame、spec） | M1 issue #2 |
| `port-types/*.schema.json` | 9 种端口类型，各含 `x-connects-to`（第 9 种孔系连接见 [ADR-0164](../docs/adr/0164-ai-modular-fixture-design.md)） | M1 issue #2；M50 |
| `port.schema.json` | 任意端口：按 `type` 分派到对应端口类型 | M1 issue #2 |
| `rules/` | ISO 286 配合表、轴孔形式与紧固方式兼容矩阵、ISO 273 间隙孔表；格式与核对状态见 [ADR-0011](../docs/adr/0011-rule-tables.md) | M1 issue #3，草稿待人工核对 |
| `rules/bearing-fits.json` | 轴承配合推荐表（轴、轴承座公差带）；判定方式见 [ADR-0017](../docs/adr/0017-bearing-fit-judgement.md) | M1 issue #14，草稿待人工核对 |
| `rules/fixture-kind-functions.json`、`rules/fixture-compose-rules.json` | 组合夹具的种类功能表（每个元件种类能不能往上叠、与零件接触的功能面、各能做什么）和组合规则表（端口怎么接、位置怎么取、能转哪些角度、由哪个连接核对判定）；拼装搜索只认这两张表；见 [ADR-0215](../docs/adr/0215-fixture-composition-rules.md) | M50 |
| `rules/fixture-families.json` | 自研夹具元件族：接口、参数怎么取（照底板、照需求、按设计规则、使用时人给）、设计规则（每条带理由）、能力怎么算（公式、输入、出处）；生成的元件状态 `design`、设计值的取值方式 `design`；见 [ADR-0218](../docs/adr/0218-smart-fixture-library.md) 第 3 节 | M50 |
| `component.schema.json` | 组件：基本信息、参数表、端口列表、分段包络；结构见 [ADR-0012](../docs/adr/0012-component-system-requirement.md) | M1 issue #4 |
| `requirement.schema.json` | 需求：与 C4–C11 对应的需求值 | M1 issue #4 |
| `system.schema.json` | 系统：需求、组件实例、端口连接 | M1 issue #4 |
| `extraction.schema.json` | LLM 抽取结果：通过核对的抽取项、被拒提议、缺失关键字段；见 [ADR-0021](../docs/adr/0021-llm-extraction.md) | M2 issue #29 |
| `categories/` | 13 个品类的参数与标准端口（伺服电机、减速器、驱动器、轴承、转接件；自制件、通用外购件、步进电机见 [ADR-0099](../docs/adr/0099-enterprise-library-quick-build.md)；一体化关节模组见 [ADR-0117](../docs/adr/0117-smart-actuators.md)；直线模组、抓手见 [ADR-0129](../docs/adr/0129-linear-modules-and-grippers.md)；结构件（连杆、U 型支架、法兰盘，按尺寸生成）见 [ADR-0142](../docs/adr/0142-robot-library-tree.md) 第 6 节；夹具元件见 [ADR-0164](../docs/adr/0164-ai-modular-fixture-design.md)），由 `component.schema.json` 按 `category` 引用；见 [ADR-0014](../docs/adr/0014-interface-data-in-ports.md) | M1 issue #5；M41；M44；M48；M50 |
| `analysis-result.schema.json` | 分析模块一次计算的结果外壳（设置、数据、核对、局限）；见 [ADR-0056](../docs/adr/0056-local-analysis-modules.md) | M10 |
| `material.schema.json` | 分析模块用的材料性能（标准单位，每条注明出处） ；见 ADR-0056 | M10 |
| `ortho-material.schema.json` | 各向异性材料库（碳纤维单向带等）：弹性常数、平均值与 B 基值两组强度、适用条件、出处；见 ADR-0313 | M51 F15 |
| `crack-growth.schema.json` | 疲劳裂纹扩展数据：扩展速率常数、平均应力指数、门槛值、上限还是平均线、试验覆盖范围、原文常数、出处；见 ADR-0326 | M51 F16 |
| `fea-study.schema.json` | 有限元算例：实体与材料、支承与载荷、分析步、网格、可信度核查、起草来源；见 [ADR-0093](../docs/adr/0093-fea-industrial.md)；分步加载、接触解法见 [ADR-0377](../docs/adr/0377-fea-contact-stages.md) | M37 F1 |
| `fea-design.schema.json` | 有限元设计研究：改哪些尺寸 / 载荷 / 材料、方案表或自动搜索、看哪些结果、目标与限制；见 ADR-0338 | M51 F17 |
| `fea-topology.schema.json` | 三维拓扑优化：有限元算例、用料比或“安全系数够、又最轻”的目标、最小壁厚、保留面、工况权重、制造约束、变成可改的模型与加厚减薄；见 ADR-0355、ADR-0362、ADR-0366 | M51 F21 |
| `mbd-model.schema.json` | 多体动力学模型：构件、运动副、驱动、力元、测量、分析；见 [ADR-0097](../docs/adr/0097-mbd-industrial.md) | M39 D1 |
| `cam-machine.schema.json` | 数控机床模型：轴链、回转中心、行程、数控系统与功能、碰撞部件；后处理与整机仿真共用；见 [ADR-0105](../docs/adr/0105-cam-machine-and-tool-formats.md)；ADR-0161 加十组可选字段（加减速、快移方式、进给上限、伺服、卡盘额定、零点与标定、挑解规则、部件类别、副主轴节拍、刀补约定、逐字段出处），不升版本号；ADR-0289 加 `spindle.orient_angle_deg` / `bore_lift_dir`（精镗主轴定向角、让刀方向，可选） | M43、M49 |
| `robot-concept.schema.json` | 整机方案：还没选件的机器人构型（杆件、关节树、传动、末端、典型动作、要够得着的点）；见 [ADR-0116](../docs/adr/0116-robot-concept-format.md) | M44 |
| `taxonomy.schema.json` | 零件库分类树：节点、叶节点按品类与参数值挂零件、空位；见 [ADR-0142](../docs/adr/0142-robot-library-tree.md) | M48 |
| `cam-tool.schema.json` | 刀具库：刀具几何、刀柄外形、刀片、推荐切削参数与出处；见 ADR-0105。ADR-0162 加可选字段（仍是 `cam-tool/1`）：`cutting[].operation` / `ref_ae_mm` / `ap_min_mm`、`center_cutting`、`face_groove`、`measured`、`wear_tolerance_mm`、`holder.bar_material` / `bar_stiffness_n_per_mm` + `at_overhang_mm`、`field_sources` | M43 / M49 |
| `cam-holder.schema.json` | 车刀刀杆库；见 ADR-0112、0118。ADR-0162 加 `use: face_groove`、镗杆 `bar_material` / `bar_stiffness_n_per_mm` + `at_overhang_mm`、`field_sources`（仍是 `cam-holder/1`） | M43 / M49 |
| `cam-process-response.schema.json` | 问渠CAM 起草回答 `cam-process/2`：来源类型（rule / llm / learned / human）、模型与哈希、每道工序参数与理由、学习型推荐的认证 `cert`（界、α、适用域、指纹）；兼容 `cam-process/1`；见 [ADR-0163](../docs/adr/0163-cam-draft-contract-and-records.md) 第 1、2 节 | M49 |
| `cam-record.schema.json` | 加工记录 `cam-record/1`（企业目录里只追加、哈希成链，不进仓库）：程序哈希、机床与补偿表版本、刀具与刃口、材料、参数、刀补状态、测量（含不确定度、量具校准）、判定与处置、出处、链；`$defs/proposal` 是补偿提议；见 ADR-0163 第 6 节 | M49 |
| `fixture-record.schema.json` | 组合夹具记录 `fixture-record/1`（企业目录里一套一份，不进仓库；存了就冻结，改动出新版本）：零件与外形指纹、候选、人给的设置、拼装结果、元件清单与元件参数指纹、校核结论、放行程序（可多个）；见 [ADR-0164](../docs/adr/0164-ai-modular-fixture-design.md) 第 11 节 | M50 |
| `fixture-scheme-record.schema.json` | 方案记录 `fixture-scheme-record/1`（方案族库里一条）：零件指纹、每个接触落在哪个面和面上的相对位置、元件、校核结论；由程序从自动方案写，没过关的也存，供新零件找最像的旧方案来改；见 [ADR-0260](../docs/adr/0260-three-families-matrices-typical-parts.md) S15 | M50 |
| `catalog-index.schema.json` | 厂商目录系列总表 `catalog-index/1`：系列号、页码、元件种类，翻过原页的另记怎么装、参数标全没有；只作索引，不登记尺寸；见 ADR-0260 S7 | M50 |
| `fixture-ledger.schema.json` | 组合夹具库存台账的一行 `fixture-ledger/1`（企业目录里只追加、哈希成链）：入库、装、拆、报废、盘点；见 ADR-0164 第 11 节 | M50 |
| `part-requirements.schema.json` | 零件加工要求 `part-requirements/1`（人在三维模型上标，程序只核对）：特征（用几何条件指到 STEP 的面）、基准（单个特征、公共基准或在别的零件上）与基准体系、特性（尺寸、配合、ISO 1101 的 15 种形位公差与公差带、修饰符、理论正确尺寸、复合公差，粗糙度、毛坯余量、铸件公差、整件通用公差、注释；每条写出处）、检验要求（量具或方法、全检 / 首件 / 抽检）、视图、待人定的项；连同 STEP 指纹存；见 ADR-0164 第 13.1 节 | M50 |

## 约定

- 文件命名 `<对象>.schema.json`；`$id` 为 `https://github.com/eddiezgq/freecad-ai-parts/schema/<相对路径>`，与路径一致（测试检查）
- 文件之间用相对路径 `$ref`
- 任何修改先写决策记录，再改 schema；schema 改动单独成 PR
- CI 校验每个 schema 本身，并用 `tests/fixtures/` 的合法 / 非法样例检验约束

状态：M1（2026-10-05 至 10-25）定稿为 `0.1.0`。
