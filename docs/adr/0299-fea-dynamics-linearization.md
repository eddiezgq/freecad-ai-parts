# ADR-0299：有限元加响应谱、完全法瞬态、应力线性化；预应力模态放开接触与螺栓预紧

- 状态：已接受（2026-12-23，Eddie 确认细则-F13）
- 日期：2026-12-23

## 背景

《对标-ANSYS》7.3（模态含预应力）、7.6（随机振动、响应谱）、7.7（瞬态）为**半**，9.2（应力线性化）为**无**（细则-F13 第一节）：

- 预应力模态已有（`modal.prestress`），但带接触、螺栓预紧的模型一律拒算；
- 没有响应谱；
- 瞬态只有模态叠加，算不了接触、塑性、大变形；
- 没有沿壁厚分薄膜、弯曲、峰值应力的工具。

## 决策

只改 `schema/fea-study.schema.json`：

| 位置 | 改动 |
| --- | --- |
| `steps[]` | 加 `response_spectrum`：`spectrum`（频率—绝对加速度，m/s²）、`damping_ratio`、`directions`（1–3 个，各带倍数 `scale`）、`mode_combination`（各阶怎么合并；不叫 `combination`，那是载荷工况组合：`cqc` 缺省 / `srss`）、`missing_mass`（缺省补）、`zpa_m_s2`、`n_modes` |
| `transient` | 加 `method`：`modal`（缺省，与以前一样）/ `direct`（完全法）。`direct` 必填 `max_increment_s`，可选 `increment_check`（缺省做）、`large_deformation`、`rayleigh`；不许写 `damping_ratio`、`n_modes`。`modal` 仍必填 `damping_ratio`，不许写完全法的字段 |
| `probes[]` | 加 `linearize`：一个面上的点，或两个端点；可选 `axis`、`bending`、`category`、`allowable_mpa` |
| `modal.prestress` | 格式不变，说明里写明勾了才许带接触、螺栓预紧 |

已有算例不用改。

## 规则

1. **谱、阻尼、步长上限、许用应力、应力分类都没有缺省值**：由人按工程依据给；缺了就拒算或判 unknown。
2. **谱的范围之外不外推**：有固有频率落在外面就拒算，说明缺哪一段。
3. **补缺失质量**：缺省做；加速度取 `zpa_m_s2`，没给则取谱的高频端，高频端没走平判 unknown。
4. **完全法一律自动步长**，并把步长上限减半再算一遍：峰值差超过 5 %，或没做这一遍，判 unknown。
5. **预应力模态里接触按静力结束时的状态冻结**；塑性仍拒绝；旋转件不含陀螺效应，报告写明。
6. **应力线性化不替人分类**：没写 `category` 或 `allowable_mpa` 就不判。只用于静力。

## 理由

- **完全法挂在 `transient` 下，不另立分析步**：载荷、时间、输出间隔都一样，ANSYS 也是同一个 Transient Structural 里选 Full 或 Mode Superposition。
- **CQC 作缺省**：相近频率（对称件常见）时 SRSS 会明显算错；频率分得开时两者一样。依据美国核管会 Regulatory Guide 1.92 第 3 版（2012，公开）。
- **固定步长不提供**：预研里弹塑性题用固定步长发散，自动步长与能量解差 ≤ 0.31 %（细则-F13 第三节）。
- **两种阻尼写法不混用**：直接积分没有“各阶阻尼比”，把它悄悄换算成瑞利阻尼会让人以为各阶阻尼都一样。

## 后果

- 实现分 PR ②–⑥（细则-F13 第四节）。本 PR 只改 schema、加样例。
- 不在本 ADR：显式动力学、转子动力学、多点激励、刚性响应分离、规范谱自动生成。
