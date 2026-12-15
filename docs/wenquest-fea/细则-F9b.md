# 问渠有限元 细则 F9b：国内备案模型（DeepSeek）的起草与解释评测（待 Eddie 确认）

日期：2026-12-15（路线 12-11 Eddie“按建议”：F2.5 → F3 → F6a → F4 → **F9b** → F5 → 其余；F4 已收尾，PR ④ #1243 等 CI）

## 一、目标

《对标-ANSYS》A1“一句话起草算例”现状为“有”，但只评了 Claude：47 个样例、32 个零件、123 项，录制 0 错，错误率单侧 95 % 上界 2.4 %（留出 13 例 34 项 0 错，上界 8.4 %，细则-F9 第七节）。备注写着“国内备案模型未评”。

按合规规矩，国内部署只能用已备案的模型（DeepSeek）。本轮用**同一套样例、同一个提示词、同一套打分和门槛**评 DeepSeek，把这句备注换成数字；报告解释（A2–A3 的“AI 写解释、程序填数”）同样评一遍。

## 二、决定

1. **不另起炉灶**：评测代码、样例、标注答案、零件库快照、提示词（fea-draft/3）都用现成的；`fea-draft-eval.yml` 已支持 `provider=deepseek`（经模型网关 `llm_gateway`，模型 `deepseek-chat`），只差密钥。
2. **门槛与 Claude 相同**：全部 123 项、留出 34 项的错误率单侧 95 % 上界都 ≤ 10 %；没有漏项、数错、方向错；该追问的都追问了。报告解释：段落不写数（数由程序填）、注入的错数被识别、退回的段落数照报。
3. **先如实测，不先迁就**：第一次录制的结果原样记进第七节，不管过没过。没过时：
   - 按错误分类（选错面、数错、方向错、该问没问、格式不对），判断是提示词写得不够清楚（对两家都该改），还是 DeepSeek 特有的问题；
   - 提示词只按“对两家都更清楚”的方向改，改完 Claude 也重录，两家都要过；不为 DeepSeek 单写一份提示词（以后维护两份会走样）——除非改完仍过不了，那时把证据摆出来请 Eddie 定；
   - 看着错误改过提示词，就另写一批留出样例（改完之后、再录之前写成），上界单独报，同 F9。
4. **产品里写明是谁起草的**：算例的 `provenance` 已记模型名；国内版缺省用 DeepSeek，报告“AI 起草说明”一节写模型名与这次评测的上界。
5. **费用**：一次全量录制约 50 次模型调用（起草 47、解释 6 左右），DeepSeek 费用在几元人民币量级；改提示词后两家各重录一次。

## 三、要 Eddie 做的一件事：配 DeepSeek 密钥

11-17 试过一次（run 44089356246），停在“demo 环境中没有 DEEPSEEK_API_KEY”。密钥只能由你在 GitHub 网页上加，我拿不到也不该拿：

1. 打开 https://platform.deepseek.com ，登录，左侧“API keys”→“创建 API key”，复制（只显示一次）。
2. 打开 https://github.com/eddiezgq/freecad-ai-parts/settings/environments ，点 **demo**。
3. 在“Environment secrets”里点“Add environment secret”，Name 填 `DEEPSEEK_API_KEY`，Value 粘贴刚才的密钥，保存。
4. 在对话里告诉我“加好了”。

密钥只在 GitHub 的运行环境里用，不经过对话、不进仓库。

## 四、交付物

1. DeepSeek 的起草、解释录制（`tests/recordings/fea_draft/`、`fea_report/`，按请求哈希存，和 Claude 的并存）：`test_recorded_llm_meets_usability_threshold[deepseek]`、`test_recorded_explanations_pass[deepseek-*]` 从“跳过”变成真跑。
2. 评测摘要进第七节：错误率、上界、逐类错误、和 Claude 的对照表。
3. 对标表 A1 备注改成两家的数字；A2 / A3 若有差别同样记。
4. 若改了提示词：fea-draft/4、两家重录、新留出样例。

## 五、施工顺序与验收

1. Eddie 配好密钥。
2. 跑 `fea-draft-eval.yml`（provider=deepseek，part=all），录制推到新分支，开 PR。
3. 本机用录制回放跑两道测试，摘要写进第七节；过了就把对标表 A1 备注改成数字。
4. 没过：按决定 3 分析、改、重录，结果都记下来。
5. 收尾：ruff、pytest，STATUS。

## 六、不在本轮

- 其他国内模型（通义、文心、Kimi 等）：等国内版要上线时再定用哪家。
- 本地部署的开源模型：不在开发阶段。

## 七、施工记录

（施工后填）

## 八、验收结果

（施工后填）
