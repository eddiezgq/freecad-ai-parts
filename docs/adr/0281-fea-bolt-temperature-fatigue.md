# ADR-0281：有限元加螺栓连接、按面温度与温度场、材料温度表、疲劳设置、截面合力探针

- 状态：已接受（2026-12-18，Eddie 确认细则-F11）
- 日期：2026-12-18

## 背景

《对标-ANSYS》5.3 螺栓预紧、9.3 反力 / 截面合力 / 螺栓力、5.4 温度载荷、7.11 疲劳是**半**，4.2 温度相关性能是**无**（细则-F11 第一节）：

- 螺栓只能建成实体再加预紧截面（`bolt_preload`），机器人关节的壳体、法兰一般不建螺栓；没有拧紧力矩换算、松脱和螺栓强度判断。
- 温度载荷只有整个实体均匀温升（`temperature`）；电机端面发热这种“这几个面多少度”的情况给不出，也不能把单独算好的热分析结果带进来。
- 材料全是室温值，`service_temp_max_c` 以上直接判 unknown。
- `analysis/fatigue` 的应力寿命要人手抄危险点应力，没接有限元；没有应变寿命要的循环性能参数。
- 探针只认点，没有截面合力。

## 决策

`schema/fea-study.schema.json`：

| 位置 | 字段 | 含义 |
| --- | --- | --- |
| `connections[]` | `type: bolt` | 螺栓连接，不建螺栓实体：`head`、`thread` 两组面（`side`），`nominal_diameter_mm`、`material`（取弹性模量）必填；`stress_area_mm2` 或 `pitch_mm` 至少一个（只给螺距时按 As = π/4·(d − 0.9382·P)² 算）；`clamp_length_mm` 不写取两组面形心沿孔轴的距离；`property_class`（4.6 … 12.9）可选，保证应力取登记过来源的数据；预紧二选一：`preload_n`，或 `tightening_torque_nm` + `torque_coefficient`（K，**不给缺省**） |
| `loads[]` | `type: face_temperature` | 按面给温度：`body`、`faces`、`temperature_c`；其余节点由稳态热传导插值 |
| `loads[]` | `type: temperature_field` | 从热分析结果带温度场：`body`、`source`（结果文件，相对算例）、可选 `step`、`time_s`（不写 = 最后时刻） |
| 顶层 | `reference_temperature_c` | 无应力温度，缺省 20 ℃ |
| `probes[]` | `section` | 截面合力探针（`side`）：报合力与对面形心的合力矩；与 `point_mm` 二选一 |
| 顶层 | `fatigue` | `loading`（`fully_reversed` / `pulsating` / `alternate_cases`）、`cycles_required`、`surface_factor`、`size_factor` 必填（**系数不给缺省**）；`step`（前两种）或 `cases`（两个工况，第三种）；`method`（`stress_life` 缺省 / `strain_life`）、`notch_support`（缺省真）、`miner`（`haibach` 缺省 / `original`） |

`schema/material.schema.json`：

| 字段 | 含义 |
| --- | --- |
| `temperature_table` | 温度相关性能：至少两行，每行 `temperature_c` 加至少一项（`elastic_modulus_mpa`、`yield_strength_mpa`、`ultimate_strength_mpa`、`thermal_expansion_per_k`）；只写有出处的点；超出表的温度区间判 unknown，不外推 |
| `cyclic` | 应变寿命的六个循环性能参数（σ′f、b、ε′f、c、K′、n′），须一起给、有出处 |

缺省不变：不写这些字段，算例和材料与以前完全一样。已有的 `bolt_preload`（建了螺栓实体时的预紧截面）、`temperature`（均匀温升）照旧。

## 理由

- **螺栓用弹簧 + 预紧，不建实体**：沿用 ADR-0252 的弹簧连接（分布耦合，不把面变硬），刚度 EA/L 有解析式，能和 Shigley 的螺栓分担系数直接对照；建了螺栓实体的模型继续用预紧截面。
- **扭矩系数、表面系数、尺寸系数都不给缺省**：K 随润滑、表面处理在 0.1～0.3 之间变，猜一个预紧力会差一倍；表面、尺寸系数对寿命的影响是数量级的。仓库规矩“不得编造参数值”——schema 里直接设成必填（疲劳），或必须二选一给全（螺栓），起草时缺了就追问。
- **温度表只写有出处的点、不外推**：与 ADR-0201（超出适用温度判 unknown）同一条路，把“unknown”的边界从一个温度上限推到一张表的两端。
- **截面合力放进 probes**：与点探针同一处，结果文件里同一个列表，报告、界面不用另开一处。

## 后果

- 实现分四个 PR（细则-F11 第四节 ②–⑤）：螺栓、温度、疲劳、AI 起草与界面。实现 PR 不改 schema。
- **过渡期**：schema 先合、实现后合；实现第一个 PR（螺栓）同时让写了 `face_temperature`、`temperature_field`、`fatigue`、`cyclic` / `temperature_table` 用途的算例明确报“还没实现”，不悄悄忽略，再逐个放开（与 ADR-0267 同样做法）。
- 材料库要补温度表与循环性能参数，每个数先登记出处。
- AI 起草提示词升版本（fea-draft/6），Claude、DeepSeek 两家重录。
