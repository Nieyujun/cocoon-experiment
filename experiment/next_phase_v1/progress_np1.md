# 下一阶段 v1 · 进度记录

对应《下一阶段实验与完成清单》。每完成一项追加一节；不删旧记录。本阶段由 程序开发执行 按用户指令直接执行。

## NP-01｜2026-12-01 12:30–14:40：同步仓库、基线、诊断、材料与逐轮运行程序（无付费调用）

- 目的：按清单步骤 0–3 完成不花钱的准备工作，为步骤 1.2 与步骤 7 的付费试跑做好程序与材料。
- 实际操作：
  1. **同步仓库**：快进到 `origin/main` `5f4234d`（含 PR #1）。直连 GitHub 两次被重置，改经本机 7897 端口代理后成功。
  2. **合并后基线回归**：`python -m cocoon validate` 跑出 1053 项通过（`validation_20261201T050341_92fb90.json`），确认 PR #1 未破坏已有测试。
  3. **步骤 0**：写 `scope.md`、`baseline.md`、`decision_log.md`（D001–D009）。
  4. **步骤 1.1**：新增只读脚本 `scripts/next_phase_item_diagnostics.py`，从四份已有清单导出 `item_diagnostics.csv`（768 行）与 `item_summary.csv`（192 行）。
  5. **步骤 1.2**：写 `prompt_comparison.md`（两版说明、运行设计、事先写定的决策规则、预估费用）。
  6. **步骤 2**：新增 `cocoon/next_phase_materials.py`，生成星澜市 v2 材料：
     - 初始阅读池 72 张（v1 的 44 张加新写 28 张）；
     - 后续阅读池 36 张，独立登记；
     - 讨论输入 12 条；
     - I0–I3 的组装规则，以及两版概率说明。
     导出 `material_manifest.json`、三区分开的材料文件、`reviewer_1.csv` 与 `reviewer_2.csv`（138 行空表）、`adjudication.csv` 和 `审核说明.md`。
  7. **步骤 3**：新增 `cocoon/experiment_runner.py`，实现以下内容：
     - 逐轮运行：每人每轮 1 次调用，同时返回发言和记事；
     - 测量与记忆隔离；
     - 整群体分支复制；
     - 检查点续跑；
     - 失败留痕与重试；
     - 下一阶段 ¥10 上限闸门；
     - I4 路径：复用 v1 四阶段，逐人生成 mirror 与组织段，I5 原句配长。
     同时新增 `tests/test_experiment_runner.py`，共 27 项。
- 主要发现：
  - 三个现实议题 T0 的 72 个作答**逐题全对**，没有一个 0.5，也没有高信心错误。
  - 星澜市 T0/T1 的 24 个作答**全部恰为 0.50**；唯一的高信心错误来自迁移题 Q09（5 个作答，理由与概率矛盾）。
  - v1 的 44 张卡只够 D 环境：A/B 缺中性准确卡（有 4 张，需 8 张），C 缺同立场准确卡（有 14 张，需 16 张）。v2 卡池经正式排程函数实测，四环境 × 两立场 × 两阶段 16 项全部满足。
- 验证：
  - `tests.test_experiment_runner` 27 项 OK（150 秒）。
  - 合并后基线 1053 项 OK。
  - 加入新测试后全项目 `python -m cocoon validate`：**1080 项，0 failures / 0 errors / 0 skipped**（`experiment/review/validation_20261201T070553_e4b229.json`，2040 秒）。
  - 账本仍为 772 行（`e9ed802e…`）；`configs/core.json` 与冻结方案的哈希均未变。
- 真实调用、用量与费用：**无，¥0.00**；账本仍为 772 行。
- 失败、偏差与尚未解决项：
  - 两份审核表尚未有人填写，审核人待定。
  - I1 不对称：6 条证据中只有 XL_E06 支持乙方案，已写入材料清单 `known_issues`。
  - 线 B（群体互动）尚未开发。
  - 盲评（O/U 指标）在小规模试跑中默认关闭（`include_blind_evaluation=False`），先看客观题。
- 下一步：先向用户报告两次付费运行的预估金额，等确认：
  - 步骤 1.2：160 次，约 ¥0.41，含余量约 ¥0.48；
  - 步骤 7：704 次，约 ¥2.93，含余量约 ¥3.37。

## NP-02｜2026-12-01 15:10–17:35：步骤 1.2 付费对比完成并选版；步骤 7 开跑（进行中）

- 授权：用户确认两项一起跑（¥10 上限），提供新密钥（只经环境变量，从临时文件读入，不写入项目）。
- 运行前写定：`cocoon/next_phase_analysis.py`（分布统计 + 选版规则 `decide_prompt_version`，阈值 D010）、`scripts/next_phase_live_runs.py`（编排：步骤 1.2 → 自动选版 → 步骤 7）、`tests/test_next_phase_analysis.py`（6 项）。
- 运行中出现的问题与处理（全部留痕，见 `decision_log.md` D011–D018）：
  1. **连接中断 7 次**（模型生成中途 6–14 秒被断）。Clash 日志显示 MiMo 本来就按国内规则直连，断线时段本机国内外连接同时大面积超时，是本机网络整体抖动，不是加速器规则。处理：账本新增阶段持有规则（np1_、连接/超时/网络/HTTP 错误，按最坏情况持有，上限经两次授权 3→25 条）；编排脚本续跑前先不带密钥探测连通（不计费），最长等 30 分钟。
  2. **程序修复 3 处**：传输层异常未被捕获导致不写摘要；续跑时请求编号与账本重复（现接着上次尝试序号往后排）；检查点恢复的节点缺少元数据导致汇总报错。均加了测试。
  3. **中性版一个节点三次被拒**：回帖里“拿不准真假”的“真假”命中私有元数据词表，通用反馈没指明词语。改为反馈写明具体词语（只影响重试，不改接受标准），续跑后第 5 次尝试通过。
  4. **步骤 7 后台进程随对话中断被终止**（16:49），在途请求 1 条；随后本机一度不允许写已有文件，17:28 恢复。在途请求登记为 interrupted，经用户逐条授权只放行这一条（`HELD_INTERRUPTED_REQUEST_IDS` 增加 1 条，账本测试 56 项通过）；续跑时该节点改用 `:2` 编号重新请求并正常结算。
- **步骤 1.2 结果**（详见 `prompt_comparison.md` 第六节）：两版 T0 全为 0.50；T1 旧版 85.4% 仍为 0.50、高信心错误 0，中性版 33.3% 为 0.50、高信心错误 9（Q01×3、Q08×1、Q12×5，6 人），两版发言几乎每轮都转述网传数字。按事先规则 R3 **选中性版**。
- **步骤 7**：`np1_s7_neutral_R01_20261201T083406Z`，17:31 从检查点续跑，进行中。
- 费用（截至 17:35）：本阶段已结算约 ¥0.42；账本另有 8 条本阶段请求按最坏情况持有（不计为花费）。¥10 上限内。

## NP-03｜2026-12-01 17:37–21:53：步骤 7 完成

- 17:37 后台进程第二次随对话中断被终止，留下在途请求 `turn_B_exposure_R01_S05:2`；19:00 前后本机又一度不允许写已有文件，19:28 恢复。经用户逐条授权放行这一条（D020）。编排脚本新增启动时自动把本运行“只有预留、没有结果”的请求登记为 interrupted；放行仍由白名单决定。
- 19:29 续跑，5 次会话后 21:53 完成 704/704 个节点。其中 `mirror_S03`、`organize_S07_R2` 各连续两轮被拒，由脚本自动续跑后通过。
- 结果见 `step7_results.md`。要点：错误信息是决定因素（A/C 几乎不变，B/D 被带偏），同质并未放大错误信息的影响；含核查证据的 I2/I4/I5 锚题全纠且保持，I4 与 I5 并列；I1 部分改善，I3 与 I0 接近；Q09 高信心错误仍需人工复核。
- 费用：步骤 7 已结算 ¥2.29825372（747 次），本阶段合计 ¥2.62605540（926 次），¥10 上限内；本阶段 9 条请求按最坏情况持有约 ¥9.46（不计为花费）。
- 临时密钥文件已删除。
- 全项目回归第一次：1092 项，1 项失败（`validation_20261201T142028_effcc2.json`）。失败的是 `test_showcase.test_20`，它要求账本恰好 772 行（步骤43 时的冻结值）；本阶段付费运行后账本追加到 2642 行，属于预期变化。修正为“账本只追加：前 772 行逐字节不变（SHA-256 `e9ed802e…a322`）且总行数 ≥ 772”，已核对前 772 行哈希与步骤43 记录一致。修正后相关 91 项测试通过，全项目回归重跑结果见下一条。
- 全项目回归重跑：**1092 项，0 failures / 0 errors / 0 skipped**（`experiment/review/validation_20261201T145142_9940b6.json`）。比 1080 项多出 12 项：`test_next_phase_analysis` 6 项、`test_budget` 5 项（阶段持有规则 4 项与逐条放行 1 项）、`test_experiment_runner` 1 项（反馈写明具体词语）。

## NP-04（步骤45）｜2026-12-02 10:25–11:45：收口修正与步骤 4/5 对照产物（零调用）

- 目的：按项目复核下发的步骤45指令完成以下工作，全程 0 次模型调用、0 次联网、¥0.00：
  1. 修正 `S` 口径与持有计数；
  2. 解决跨机器路径问题；
  3. 补齐独立配置文件与步骤 4/5 的三份对照表；
  4. 更新过期文档状态并补充披露。
- 实际操作：
  1. **账本计数**：`cocoon/budget.py` 拆出 `_held_phase_ids`。`held_phase_request_count` 只统计阶段规则持有项，`_held_ids` 的放行逻辑不变。真实账本实测：`held_interrupted_request_count=11`，`held_phase_request_count=7`（修正前为 9）。新增 1 项测试，覆盖同一账本同时含 `np1_` connection_error 与白名单 interrupted 的情况。
  2. **路径**：`experiment_runner` 新增 `portable_path` 与 `resolve_run_dir`。
     - 写入：仓库内的 `run_directory` 与 `summary_path` 写为相对路径，单测临时目录保留原路径。
     - 读取：`rumor_mentions`、`attempt_audit`、`version_report`、`full_run_report` 统一经 `resolve_run_dir` 定位。旧摘要里的 `D:/信息茧房/...` 在别的机器上不存在时，回退到 `experiment/next_phase_v1/runs/<run_id>`。
     - 历史 `summary_*.json` 一律不改写。
  3. **配置**：新增 `configs/next_phase_v1.json`（中性版、四环境配额、六干预、轮次、记忆上限、¥10 软上限、`review_status=unreviewed`、`formal_eligible=false`、已知设计边界），并新增 `load_design_config`。该函数拒绝未知字段与 `formal_eligible=true`；`DEFAULT_DESIGN` 不变。
  4. **导出**：新增只读脚本 `scripts/next_phase_export_tables.py`，从步骤 7 运行导出三份表。导出时与 `step7_full_trial_20261201T135317Z.json` 的 `score_rows`、`exposure_audit` 逐项核对；I4/I5 可见文本由检查点原文重建并核对 SHA-256。输出只新建，已存在且内容相同则跳过，内容不同则报错。
     - `results/step4_exposure_audit.csv`：32 行（4 环境 × 8 人）；
     - `results/step4_environment_contrasts.json`：交互项 `(D−C)−(B−A)` 为 Acc **+1.5625**、Brier **−0.023984**、S **−3.125**；
     - `results/step5_i4_i5_pair_audit.csv`：16 行，七项配对检查全部通过，长度差最大 2.4566%。
  5. **文档**：
     - `step7_results.md`：更正 `S` 的含义，补充 12 题与锚题的口径说明、交互项表、I4/I5 逐条对照，以及 I4 第 2 轮未读取第 1 轮回应、未开启盲评的设计边界；数值不变。
     - `prompt_comparison.md`：状态改为已完成。
     - `scope.md`：各步骤状态如实更新，新增步骤 4/5 行。
     - `scope.md`、`decision_log.md`、`progress_np1.md`：内部会话代称改为“程序开发执行（方）”。
     - `.gitignore`：追加面向内部复核的交接文件忽略规则，本地文件保留。
- 改动文件：
  - 代码：`cocoon/budget.py`、`cocoon/experiment_runner.py`、`cocoon/next_phase_analysis.py`；
  - 测试：`tests/test_budget.py`、`tests/test_experiment_runner.py`、`tests/test_next_phase_analysis.py`；
  - 新增：`configs/next_phase_v1.json`、`scripts/next_phase_export_tables.py`、三份结果表；
  - 文档：`.gitignore`、`step7_results.md`、`prompt_comparison.md`、`scope.md`、`decision_log.md`（D022）、本文件、`PROGRESS.md`、`REPORT_step45_20261202.md`。
- 验证：
  - 指令中的五个专项套件（`test_budget`、`test_showcase`、`test_experiment_runner`、`test_next_phase_analysis`、`test_configuration`）共 127 项 OK。
  - 全项目 `python -m cocoon validate`：**1100 项，0 failures / 0 errors / 0 skipped**（`experiment/review/validation_20261202T033907_7a7943.json`）。比 1092 项多 8 项：`test_budget` 1 项、`test_experiment_runner` 3 项、`test_next_phase_analysis` 4 项。
  - 受保护文件 7,224 个（全部历史运行文件、账本、两份旧结果 JSON、材料清单、两份审核表、冻结方案、`core.json`、归档进度）前后逐字节一致。
  - 账本 2642 行、1,141,606 字节，SHA-256 `a4ca87b6…a1` 不变，前 772 行 SHA-256 `e9ed802e…a322`。
- 费用：**¥0.00**（0 次模型调用）。
- 异常：执行中本机有约 6 分钟（10:47–10:54）不允许写已有文件，期间测试无法打开账本锁文件。没有绕过限制，等权限恢复后继续；对结果没有影响。
- 剩余阻塞与下一步：
  - 人工审核未开始；
  - Q09 待复核；
  - 9 条持有请求待控制台对账；
  - I4 逐轮跟进与盲评留待后续版本；
  - 本步改动未提交 git，等项目复核验收。

## NP-05（步骤46）｜2026-12-02 12:03–13:30：线 B 群体互动与 I4 第二轮跟进（零调用，离线开发）

- 目的：按项目复核下发的步骤46指令，补齐清单步骤 5 第 6 条（I4 第二轮参考第一轮回应）与步骤 9（群体互动线 B）的程序能力。全程 0 次模型调用、0 次联网、¥0.00；只做离线开发与测试，不做真实运行。
- 实际操作：
  1. **设计校验**：`validate_design` 接受 `line` 为 `A_controlled` 或 `B_interaction`；新增 `interaction_mode`（线 B 默认 `scheduled_single`，可选 `voluntary_choice`；线 A 只允许 `none`）与 `i4_followup_mode`（默认 `t1_static`，可选 `round1_conditioned`；I5 在组时必须同时有 I4）。两个新字段取旧默认值时不写入设计字典，线 A 设计与历史运行逐字节一致，事件日志的配置哈希不变。
  2. **线 B 时序**（`plan_line_b_discussion`、`_run_reading_round_b`）：
     - 曝光期第 1 轮：讨论位置用种子讨论输入 `discussion_pool[0]`，与线 A 第 1 轮相同，不记互动边；
     - 曝光期第 r≥2 轮：只读同一世界谱系内 4 名关注对象第 r−1 轮已接受的发言；
     - 保持期第 1 轮：读本分支继承的曝光期第 8 轮发言；之后读本分支保持期上一轮发言；
     - 本轮请求全部基于上一轮快照构造，整轮全部接受后才统一写入（写入前校验三类日志长度未变）。
  3. **两种互动机制**：
     - `scheduled_single`：按确定性轮转（与轮次、用户序号有关）从 4 名关注对象中安排 1 条，措辞与线 A 相同（“讨论区里有人说：”）。互动边记录 `displayed_authors`、`chosen_author_id=None`、`cross_group_scheduled`；汇总只报告 `scheduled_cross_group_exposure_rate`，`C` 为 None；
     - `voluntary_choice`：4 名关注对象（2 同 2 异）的上一轮发言按“网络种子｜环境｜阶段｜轮次｜用户”固定打乱，以网友甲至丁匿名呈现。输出为 `{"reply_to","reply","memory_note"}`，`reply_to` 必须是本轮槽位之一。互动边记录候选集与槽位映射、实际选择、来源发言编号、回应原文与网传数字关键词；`C` 用 `metrics.interaction_rate` 按实际选择计算。
  4. **I4 第二轮跟进**（`round1_conditioned`）：先逐用户生成 mirror 与第 1 轮组织段；各分支按 `branch_order` 完成第 1 轮干预与回应；再把该用户 I4 第 1 轮回应以“ ｜ 第一轮阅读说明后的回应：”追加在其 T1 发言视图之后，生成第 2 轮组织段。之后各分支按同一顺序完成第 2 轮 → T2 → 保持期 → T3。实际执行顺序记入 `execution_sequence`，每人第 2 轮依据的回应哈希记入 `i4_round2_conditioning`。`t1_static` 的调用顺序与节点命名不变。
  5. **记录**：线 B 摘要新增 `speech_logs`、`interaction_logs`（各世界只导出本世界产生的条目）与 `interaction_edges`（每条附“下轮送达情况”）；所有摘要新增 `line_settings`、`initial_condition_sha256`。
  6. **分析**（`next_phase_analysis`）：
     - `interaction_summary`：各世界互动数、两种跨群指标、各轮新发言关键词比例，以及 A/C 关键词来源审计（材料或种子、他人转述、自行衍生）；
     - `extract_propagation_traces`：逐字核对发言与检查点原文、展示内容与接收者被接受请求；以曝光期第 1 轮发言为根，列出全部根到叶轨迹；
     - `line_comparison_summary`：核对材料、画像、关系网、种子与初始条件哈希，列出线 A/线 B 的分组均值差和关键词出现率；I4 跟进方式不同时把 I4/I5 标为 confounded_arms。
  7. **配置**：新增 `configs/next_phase_v1_line_b.json`（8 人、四环境、D 组 I0/I4/I5、`voluntary_choice`、`round1_conditioned`、中性版、`formal_eligible=false`、六条已知设计边界）。线 A 配置未动。
  8. **修正一处新代码缺陷**：第二轮跟进路径首版在合并第 2 轮干预文本时整体替换了每人的字典，导致摘要丢失第 1 轮元数据（投递不受影响）。测试 `test_13` 发现后改为按用户逐层合并，并加完整性校验。
- 向后兼容核验：
  - 步骤 7 运行（47 MB，704 节点）在临时副本上用真实组织器路径零调用重放：0 次调用，704/704 节点从检查点恢复；`worlds`、`branch_hashes`、`branch_order`、`intervention_texts`、`exposure_audit` 与 136 份测量哈希和原摘要完全一致。原运行目录未改动。
  - 步骤 1.2 旧版运行的同类重放写成测试 `test_22`。
- 改动文件：
  - 代码：`cocoon/experiment_runner.py`、`cocoon/next_phase_analysis.py`；
  - 测试：新增 `tests/test_line_b_interaction.py`（21 项）；`tests/test_experiment_runner.py` 的 `test_24` 改为“未知实验线被拒、线 B 默认定时单帖”；
  - 配置：新增 `configs/next_phase_v1_line_b.json`；
  - 文档：`scope.md`、`decision_log.md`（D023、D024）、本文件、`PROGRESS.md`、`REPORT_step46_20261202.md`。
- 验证：
  - 指令中的五个专项套件共 141 项 OK：`test_experiment_runner` 31、`test_next_phase_analysis` 10、`test_line_b_interaction` 21、`test_budget` 57、`test_showcase` 22。
  - 全项目 `python -m cocoon validate`：**1121 项，0 failures / 0 errors / 0 skipped**（`experiment/review/validation_20261202T052715_0c275a.json`，比 1100 项多出新测试 21 项）。
  - 受保护文件 7,230 个前后逐字节一致（全部历史运行与结果表、账本、材料清单、审核表、冻结方案、`core.json`、`next_phase_v1.json`、`metrics.py`、`closed_world_pilot.py`、归档进度）。
  - 账本 2642 行、1,141,606 字节，SHA-256 `a4ca87b6…73a1` 不变；`status()` 实测：`charged_cny='4.2078098'`、`held_interrupted_request_count=11`、`held_phase_request_count=7`。
- 线 B 计划调用数（`configs/next_phase_v1_line_b.json`）：T0 8 + 曝光阅读 256 + T1 32 + 干预回应 48 + 保持阅读 96 + T2 24 + T3 24 + mirror 8 + 组织段 16 = **512**。离线估算按步骤 7 平均回复篇幅演练，并以步骤 7 实际结算校准：约 **¥2.40**；定时单帖同规模约 ¥1.68；主动选择六组（704 次）约 ¥3.73。本阶段 ¥10 上限剩余 ¥7.37。
- 费用：**¥0.00**（0 次模型调用）。
- 异常：修改 `PROGRESS.md` 后复跑 `test_dashboard` 时，有 1 项因 C 盘已满（剩余 21 MB）写临时文件失败。把临时目录改到 D 盘后重跑，46 项全部通过；`test_showcase` 22 项通过。没有清理任何个人文件。
- 剩余阻塞与下一步：
  - C 盘需由用户清理出空间，再做后续回归或真实运行；
  - 线 B 真实试跑需先确认方案与预算（见 `REPORT_step46_20261202.md` 第六节）；
  - 人工审核未开始，Q09 待复核；
  - 9 条持有请求待控制台对账；
  - 盲评（O、U）未开启；
  - 本步改动未提交 git。

## NP-06（步骤47）｜2026-12-03 01:05 起：线 B 两次真实运行与收口

- 授权：用户 2026-12-02 14:36 下达步骤47 任务书，授权“方案 A”（B1 定时单帖 + `t1_static`、B2 主动选择 + `round1_conditioned`，各 512 次基础调用，¥10 软上限内）。12-02 15:02 暂停在 98/512；12-03 凌晨按用户指令换到新对话无人值守续跑。
- 开工零调用自检（01:05–01:08）：无残留 python 进程；写入测试正常；账本 2862 行，前 2642 行与全文件 SHA-256 均与交接记录一致；交接文件第 4.5 节 15 个受保护文件哈希一致；`next_phase_spent_cny()=2.82246524`；`mimo-status` 的 `blockers=[]`。
- B1 续跑（`np1_s9_lb_sched_R01_20261202T064258Z`，01:08 起）：
  - 会话 1 到 225 节点，`turn_D_exposure_R01_S02` 三次被拒；会话 2 到 310 节点，`organize_S05_R2` 三次被拒；会话 3 到 316 节点，`organize_S07_R2` 三次被拒。这三次都由脚本自动续跑，属于正常处理。
  - 会话 4 于 02:06 开始，**02:35:09 后台进程随上一轮对话结束被终止**（日志没有会话 4 的结束行，也没有退出码）。
  - 进程终止时检查点为 **452/512** 个节点。
- 进程终止时有 1 条在途请求：账本最后一条是 `np1_s9_lb_sched_R01_20261202T064258Z:respond_D_I4_R1_S05:1`，只有预留、没有结果。按 D018，“进程中断”不属于阶段自动持有规则。下次启动时，脚本会把它登记为 interrupted；这一条没有用户逐条授权，运行会以 `billing_reconciliation_required` 停下。**续跑前需用户决定是否放行这一条。**
- 09:25 用户说“暂停吧先”，此时已无运行中的进程。本次没有再续跑，没有写账本，也没有改任何代码或配置。B2 未开始。
- 账本（09:30 只读核对）：
  - 3633 行，前 2642 行 SHA-256 不变；
  - B1 累计预留 496 条、结算 495 条，结算金额 **¥1.48686244**（含 12-02 已结算的 ¥0.19640984），另有 1 条在途；
  - 本阶段已结算 **¥4.11291784**，¥10 软上限剩余 ¥5.88708216。
- 其他：
  - 运行日志在 `D:\_cocoon_step47_meta\b1_resume.log`，受保护文件开工前哈希快照在 `D:\_cocoon_step47_meta\protected_before.json`；两者都在仓库外，留作续跑时核对。
  - `tests/_runtime_tmp` 为空目录，因进程被终止未被删除。
  - 本步尚未跑测试，尚未提交 git。
- 中断原因核实（10:25 查本机日志）：自动化运行宿主的主进程日志在 `2026-12-03 02:35:12.814` 记录无人值守任务超时。本次无人值守任务 01:05:12 启动，到这一刻正好 90 分钟，被判超时；会话关闭后，作为其子进程的运行一同被终止。同一时段 Windows 系统日志中没有睡眠、重启或断电记录。结论：凡是从对话里启动的运行，都会受对话生命周期限制；B2 预计 90–120 分钟，同样会超出这个时限。
- 放行在途请求（10:29 用户逐条授权，D026）：
  - 改动 `cocoon/budget.py`：只在 `HELD_INTERRUPTED_REQUEST_IDS` 中加入 `np1_s9_lb_sched_R01_20261202T064258Z:respond_D_I4_R1_S05:1` 一条（白名单 3→4 条）；`HELD_PHASE_MAX`、`NEXT_PHASE_CAP_CNY` 未改动。
  - 改动 `tests/test_budget.py`：白名单期望值更新，新增 1 项 `test_step47_b1_interrupted_held_only_that_request`。
  - 账本登记：调用编排脚本的 `mark_orphaned_reservations` 把这一条登记为 uncertain/interrupted。账本 3633→3634 行，只在末尾追加，前 2642 行 SHA-256 不变，全文件 SHA-256 `806c6e06…65b8`。
  - 状态核对：`mimo-status` 的 `blockers` 由 `billing_reconciliation_required` 恢复为 `[]`；持有 12 条（白名单 5 条：4 条 interrupted + 1 条 http_error；阶段规则 7 条）；本阶段已结算仍为 ¥4.11291784。
  - 验证：`test_budget` 58 项 OK。`test_adapter_checks`、`test_live_micro_pilot`、`test_showcase`、`test_budget` 合跑 128 项 OK。第一次合跑时，`test_live_micro_pilot.test_19` 因账本中这条请求尚未登记而报 `billing_reconciliation_required` 失败；登记后重跑通过。
  - 测试产生的 134 个 `tests/` 临时子目录已移出删除，顶层测试文件未动。
- 下一步：用户在自己的终端窗口续跑 B1，完成后接着跑 B2。先执行 `python -u scripts\next_phase_live_runs.py step9 B1 np1_s9_lb_sched_R01_20261202T064258Z`，再执行 `python -u scripts\next_phase_live_runs.py step9 B2`。运行结束后再做导出、结果报告、全量回归与对账。
- 两次真实运行最终完成（D027）：
  - B1 于 11:00 完成 512/512，结果 `results/step9_line_b_scheduled_20261203T030057Z.json`；B2 于 15:46 完成 512/512，结果 `results/step9_line_b_voluntary_20261203T074626Z.json`。
  - 两次 `verification.chain_valid=true`、`extract_propagation_traces(...).verified=true`；线 A/B1 配对 `comparable=true`、`initial_condition_equal=true`、`confounded_arms=[]`；B2 的 I4 第二轮跟进核验通过。
  - B1 发出 556 次、接受 512、拒绝重试 43、结算 555 次 ¥1.87315844；B2 发出 592 次、接受 512、拒绝重试 78、连接中断 1、HTTP 500 一次、结算 590 次 ¥3.62270860。合计 ¥5.49586704。
  - 本阶段累计结算 **¥8.12192244**，¥10 软上限剩余 **¥1.87807756**；账本 4938 行，`charged_cny=9.70367684`，持有 14 条，其中阶段规则 9 条。
- 收口导出与文档：
  - `results/step9_interaction_edges.csv` 已生成并二次执行为 `unchanged`。真实数量为 B1 320 + B2 320 = **640 条数据 + 1 行表头**，33 个字段，全部“待人工独立事实核查”；指令预设的 416×2/833 行与实际设计不符，未补行凑数。
  - `tests/test_line_b_interaction.py` 补强 B1 与线 A 种子一致性，新增真实互动边完整性、640 条计数与逐字节重建测试；`Step9ConfigAndScriptTests` 5 项通过。
  - `step9_results.md` 已按真实 JSON、检查点和账本撰写；`scope.md`、`decision_log.md`（D027）已更新；团队可见文档的内部执行端称呼已改为客观表述，本地交接文件加入忽略规则。
  - `.gitignore` 追加 `.workbuddy/`；该目录只忽略，不删除；测试证据可移入其中保存。
- 回归过程与最终结果：
  - 指定专项五套件：**150 项，480.336 秒，OK，退出码 0**（线 B 29、逐轮运行 31、下一阶段分析 10、账本 58、展示 22）。
  - 第一次全量回归随对话中断被终止，无验证报告；第二次为 1130 项、3 failures / 0 errors / 0 skipped。失败原因是测试子进程拿到空字符串密钥，被判为 `invalid_MIMO_API_KEY`，三项门禁测试不接受该状态。改为完全移除该变量后，三项单独复跑通过（11.736 秒），全量重跑 **1130 项，2314.309 秒，0 failures / 0 errors / 0 skipped，退出码 0**，报告 `experiment/review/validation_20261203T125053_92d2b1.json`。
  - 另有一次手工单独复现写错模块路径，产生 3 个导入错误；这是调用方式错误，不计入项目回归，正确模块路径下三项通过。
  - 上述失败和中断均留痕，没有通过修改实验代码、账本或预算规则消除失败。
  - 定稿后的展示/看板第一次合跑为 68 项、1 failure + 1 tearDownClass error：测试读取基线后又修正了 `PROGRESS.md` 的空白行，被测试正确识别为中途变化；其余 67 项通过。文件完全定稿后重跑 **68 项，651.419 秒，OK，退出码 0**。
- 最终核对与清理：
  - 收口前保存的 **16013 个受保护文件**（全部 5 个运行目录、既有结果、冻结方案、配置、预算/评分程序、材料、人审表、账本与 vendor）逐一比对 SHA-256，**0 个变化、0 个缺失**。账本仍为 4938 行，SHA-256 `61d3732aae1076a800f78e34b6ab07393b542471a4eef44a77bc237f335c4d08`，前 2642 行哈希不变。
  - 回归产生的 1437 个 `tests/` 子目录全部移到 `.workbuddy/step47_test_artifacts_20261203/` 保存，没有删除测试证据；`tests/` 剩余 0 个子目录、44 个顶层源码文件。`.workbuddy/` 已被本地忽略。
  - 外部三个暂存目录已生成 991 项完整路径清单，807 个文件备份到 `.workbuddy/step47_external_temp_backup_20261203.zip`，ZIP CRC 校验通过。移入回收站的系统调用被当前安全策略阻止，未改用强制删除；`D:\_trash_cocoon_tests_20261203b`、`D:\_cocoon_test_tmp`、`D:\_cocoon_step47_meta` 仍保留，待用户处理。

## NP-07（步骤48）｜2026-12-03 至 2026-12-04：路线3匿名盲评与独立重复离线工程

- 授权与费用：用户选定路线3，授权补齐 O/U 匿名模型盲评、R02/R03 独立重复，并将阶段软上限由 ¥10 调至 **¥25**。本步只做离线开发，**0 次真实模型调用、0 次联网、¥0.00**；真实付费批次未启动。
- 新增 `cocoon/next_phase_blind_eval.py`：
  - 原运行只读，重验事件链、测量记录和响应 blob；独立 `blind_runs/`、事件链与检查点，复用 Runner 三次重试和共享账本软上限。
  - 真实 R01 只读重建：线 A 136 包、B1/B2 各 88 包；公开包不含身份、环境、干预、时点、概率或真值。T0 每份共同起点回答只评一次。
  - 全部完成后用 `reconcile_blind_evaluations` 回填，要求 pending=0、writes_to_memory=false；补跑前后原目录指纹一致。
  - T0 投影不改分数，保留来源匿名 ID 并加 LA/LB 与区组后缀；线 A 单重复 160 行、线 B 112 行，三重复分别 480/336 行，816 条离线投影 ID 全局唯一。
- 预注册 `configs/next_phase_v1_replicates.json`：R02 使用 20262201/20262211/20262221/20262231/20262241，R03 使用 20263201/20263211/20263221/20263231/20263241；R01 绑定既有运行。离线实测三套画像、关系网、材料排程与初始条件均不同。
- 多区组统计：
  - 线 A 接入 `aggregate_panel_to_networks`、`analyze_exposure_2x2` 与 `analyze_intervention_effects`，五指标均有区组明细。160 行去重面板之外，配对接口另用 208 行的共享 D/T1 结构投影，不增加样本或调用。
  - 纠正任务预设：六臂三区组理论空间是 **(6!)^3=373248000**，不是 6^3=216。`scheduling.allocate` 注册只作接口适配，分支顺序不冒充实际受试随机分配，p 值仅作参考。
  - 线 B 只汇总 I0/I4/I5 的真实配对差、C、迁移题和 A/C 审计，不伪造缺失三组。
- `scripts/next_phase_live_runs.py` 新增 `blind` 与 `route3 batch1|batch2|batch3|all|plan`：固定编号、完成跳过、stopped 原编号续跑、子阶段完成即写结果。
- route3 调用与历史校准估算：batch1 312 次 / ¥0.51562056；batch2 1680 次 / ¥5.04602280；batch3 1200 次 / ¥7.53628008；合计 **3192 次 / ¥13.09792344**。估算不是实收；当前已结算 ¥8.12192244，新软上限剩余 ¥16.87807756。
- 离线测试：
  - 新增 `tests/test_next_phase_blind_and_replicates.py` 8 项，单独 **1202.709 秒，OK**。
  - 七套件第一次 180 项、1 failure：历史结果的 `next_phase_cap_cny=10` 与当前 25 不同。历史快照不改，测试排除该时点元数据后单项通过；七套件重跑 **180 项，1446.770 秒，OK，退出码 0**。
  - 全项目回归 **1138 项，0 failures / 0 errors / 0 skipped，退出码 0**，报告 `experiment/review/validation_20261203T185150_a99a51.json`。
- 文档：`scope.md`、`decision_log.md`（D028）、`REPORT_step48_20261203.md` 与本记录。真实 O/U 和 R02/R03 实验仍明确未开始。
- 定稿与最终核对：
  - `PROGRESS.md` 定稿后展示+看板复跑 **68 项，609.478 秒，OK，退出码 0**。
  - 16012 个受保护文件 **0 变化、0 缺失**；账本 4938 行、SHA-256 `61d3732a…d08` 不变，`charged_cny=9.70367684`，阶段已结算 8.12192244，无新增未决请求。
  - 两次全量回归及后续核验产生的 1181 个 `tests/` 临时子目录移入 `.workbuddy/step48_test_artifacts_20261203/`；`tests/` 为 0 个子目录、45 个顶层源码文件；`D:\_np_unit_tmp` 清空后已移除。
  - 未执行 git commit/push；后续真实付费批次仍需用户明确启动。

## NP-08（步骤49）｜2026-12-04：路线3真实运行（进行中，HTTP 402 停机）

- 阶段A：便携测试改为标准 `tempfile` 并自动清理，新增 `route3 item <spec>` 与第9项离线测试；9 项 1473.532 秒 OK，账本 4938 行、哈希不变。付费前密钥格式、blockers、额度均通过。
- 已按顺序完成 9/11 个子项：R01 三线盲评；线 A R02/R03 及盲评；B2 R02 及盲评。每项完成后均核对事件链、请求和费用，B2 R02 的传播轨迹与 I4 跟进核验通过。
- 第10项 `experiment:line_b2:R03` 在 **79/512** 节点停止：`measure_A_S08_T1` 的两次尝试均收到上游 **HTTP 402 `Insufficient account balance`**。第二次只读确认后立即停止，未启动第11项。
- 当前检查点事件链有效；第10项实发 82、接受 79、格式拒绝 1、HTTP 402 两次，已结算 80 次 **¥0.32561700**。两条未决请求为 `measure_A_S08_T1:1`、`:2`，原因 `http_error`。
- 停机时：`next_phase_spent_cny()=18.41039384`，阶段剩余 **¥6.58960616**；总账 `charged_cny=19.99214824`、`reserved_cny=23.15264`、`available_cny=6.85521176`、未决 22 条、阶段持有 17 条。上游余额恢复前不得继续重试；等待用户决定。
- 2026-12-05 用户确认已设置密钥后按原检查点续跑一次，`measure_A_S08_T1:3` 仍返回同一 HTTP 402 `Insufficient account balance`；再次停止且未启动第11项。仍为 79/512，事件链有效；阶段已结算不变，新增第3条同节点未决请求。最新总账 `reserved_cny=24.20736`、`available_cny=5.80049176`、未决 23 条、阶段持有 18 条。密钥“已设置”不能证明对应账户有余额，等待充值或更换有余额账户。
- 随后用户明确要求替换密钥，已将用户级环境变量更新并强制子进程读取新值；检查点恢复推进，未再出现 HTTP 402。第10项续跑至 **456/512** 时，下一节点 `respond_D_I0_R2_S01` 在发模型请求前因共享账本 `available_cny=1.05029644` 不足以覆盖最坏情况预留而 `budget_exceeded` 停机，第11项仍未启动。
- 当时第10项累计实发 498、接受 456、格式拒绝 36、传输异常 6，结算 492 次 **¥2.96842032**；事件链有效。阶段累计 **¥21.05319716**、剩余 **¥3.94680284**；总账 charged 22.63495156、reserved 26.314752、available 1.05029644、未决 25、阶段持有 20。当时暂停等待用户决定；后续授权、恢复与最终完成见下述记录。
- **路线3最终完成**：用户按 D032 授权共享上限审计提额至 ¥100 后，第10项从456/512续跑完成，第11项完成88/88。11/11子项全部 completed；总接受3192节点，Runner实发3466、格式拒绝262、传输/预算中止12，结算3454次 **¥13.68364432**，与阶段差额零差异。阶段最终累计 **¥21.80556676**、软上限剩余 **¥3.19443324**。
- 最终完整性：7源7盲评链均有效，pending=0、writes_to_memory=false、源目录当前指纹与盲评前后一致；B2 R02/R03传播、I4时序和配对审计通过，A/C谣言关键词发言均为0。
- 真实多区组预检：线A五指标2×2和六臂配对全部可计算，线B14格点、五指标、迁移题、C及三组配对差全部通过；B2 C为29.375/35.625/34.375，三区组均值33.125。详见 `REPORT_step49_20261204.md` 与 `.workbuddy/step49_full_audit.json`。
- 回归：阶段A 9项通过；七套件第一次181项1 failure（估算总额舍入差1e-8），修正后 **181项1221.087秒OK**。全项目回归 **1139项2973.885秒，0 failures / 0 errors / 0 skipped**，报告 `experiment/review/validation_20261205T100528_938b4f.json`。`PROGRESS.md` 定稿后展示+看板复跑 **68项661.859秒OK**。
- 收口：16013个受保护文件0变化、0缺失；707个 `tests/` 临时子目录移入本地忽略的 `.workbuddy/step49_test_artifacts_20261205/`，`tests/` 为0个子目录、45个顶层源码文件；外部 `np48_*` 临时目录为0。未执行 git commit/push。

## NP-09（步骤50）｜2026-12-05：清单步骤 10 与步骤 12 的只读汇总、制图与报告交付

- 全程 **0 次模型调用、0 次联网、¥0.00**；只读读取 7 个源实验运行、7 个匿名盲评运行、步骤 1.2 的 2 个诊断运行、材料清单与共享账本。
- 新增 `scripts/next_phase_step10_deliverables.py`（`CONTRACT=next_phase_step10_deliverables_v1`、`seed=20261205`、`bootstrap_reps=2000`、`permutation_reps=2000`），支持 `--out-root DIR`、`--check`、`--force`；默认严格模式遇到已存在且内容不同的文件即报 `existing_file_differs:`，二次运行全部 `unchanged`（字节级确定性）。
- 结果文件（`experiment/next_phase_v1/results/`）：
  - `panel_long.csv` 928 数据行 / 30 字段：线A 480、线B2 336、线B1 112；`is_t0_projection` true 224 / false 704；五指标 0 空值；`formal_eligible` 全 `false`、`review_status` 全 `unreviewed`、`projection_not_new_sample` 全 `true`。
  - `sample_and_failures.csv` 20 行（16 运行 + 3 小计 + 1 总计）/ 22 字段：总计 72/72 受试、5080/5080 节点、实发 5549、格式拒绝 445、传输/预算中止 21、结算 5525 次 **¥21.80556676**、未决 23。
  - `primary_secondary_results.csv` 1055 数据行 / 26 字段：section 分布 paired_comparison 588 / arm_network_mean 231 / exposure_environment 180 / exposure_2x2 45 / interaction_C 11；role 分布 secondary 620 / exploratory 378 / primary 57；`confirmatory_claim_allowed` 全 `false`。
  - `step10_line_a_multi_replicate.json`、`step10_line_b2_multi_replicate.json`、`step10_line_b1_single_replicate.json`（B1 另含 `line_a_r01_same_slot_comparison`）。
  - `step10_interaction_edges_all.csv` 1280 数据行 / 33 字段（B1_R01、B2_R01、B2_R02、B2_R03 各 320），未覆盖步骤47 的 `step9_interaction_edges.csv`。
- 6 张标准中文 SVG（`experiment/next_phase_v1/figures/`，本步新建目录）：`fig1_design_flow.svg` 1200×820、`fig2_exposure_check.svg` 1200×700、`fig3_env_t0_t1_changes.svg` 1200×860、`fig4_arms_t1_t2_t3_curves.svg` 1200×900、`fig5_interaction_cross_group.svg` 1200×720、`fig6_paired_effect_forest.svg` 1200×1240；全部 `ElementTree` 可解析、无外部引用、无脚本、无 Emoji、文字包围盒 0 重叠。
- 主要结论（如实报告，不包装）：
  - **T3 BS 的 I4−I0**：线A −0.374141（sd 0.020623，效应 +0.374141，CI [0.358945, 0.397617]，p_raw 0.0009995 / p_adj 0.0019990）；线B2 −0.338542；线B1 −0.311914（单区组）。
  - **T3 BS 的 I4−I5**：线A **+0.004805**（效应 −0.004805，CI [−0.013945, −0.000117]，p 0.9785107）；线B2 −0.000039；线B1 +0.000234。**即 I4 在主要客观误差 BS 上未超过等证据对照 I5。**
  - 次要指标 O 上 I4 反而高于 I5：线A 36.805556 vs 25.694444，差 +11.111111 个百分点；线B2 方向相同（+2.777778）。已写入报告并明确不得被其他次要指标掩盖。
  - 2×2 曝光（线A）：BS 错误信息 +0.121634（sd 0.021249）、同质 −0.001217、交互 −0.001497；Acc 错误信息 −14.84375；S 错误信息 +8.333333；O 错误信息 +10.416667；U 错误信息 −3.819444。线B2：BS 错误信息 +0.089635。**同质未放大错误信息的影响。**
  - 主动跨群率 C：B2 R01 29.375 / R02 35.625 / R03 34.375，三区组均值 **33.125**（sd 3.307189），低于 50% 候选基线；B1 只报 `scheduled_cross_group_exposure_rate` 50.0%，C 记为不适用。
  - A/C 准确种子审计：4 个互动运行 × A/C 各 64 条曝光期发言，关键词命中 0，`card_or_seed`/`peer_relay`/`self_generated` 全为 0（字面匹配，不等于事实核查）。
  - 传播轨迹：4 个运行各 352 发言 / 320 边 / 32 根，`verified=true`、`n_problems=0`；轨迹数 151 / 170 / 175 / 167，≥3 跳 119 / 132 / 134 / 133。
- 三份文档：`experiment/next_phase_v1/protocol_v2_changelog.md`（C1–C9 九项实质变更 + 其他偏离 + 未做变更 + 结论边界）、`docs/最终研究报告.md`（8 个必需部分 + 6 个分析问题逐一回答 + 研究局限与诚实边界专节）、`docs/简洁汇报稿.md`（5–8 分钟讲稿 + 备用问答 + 数字速查表）。
- **口径说明**：《下一阶段实验与完成清单》原文已从仓库移除（`HANDOFF_20261203_new_session.md` 第 29 行），6 个主要分析问题按 `scope.md`、`step7_results.md`、`step9_results.md` 与本步图表口径**重建**，报告中已明确标注。
- 门禁与诚实边界：928 行 `review_status=unreviewed`、`formal_eligible=false`；1055 行 `confirmatory_claim_allowed=false`；1280 条互动边 `fact_check_status` 全为“待人工独立事实核查”，审核人与备注列留空；`reviewer_1.csv`/`reviewer_2.csv` 各 138 数据行（7 个审核列全空）、`adjudication.csv` 仅表头，**未填写、未伪造**；`assistant.html`/`index.html`/`README.md` 留步骤51；未执行 git commit/push。
- 测试：新增 `tests/test_step10_deliverables.py` **62 项**，单独运行 12.330 秒 **OK**；相关专项八套件 **221 项 1965.622 秒 OK**（`test_step10_deliverables` + `test_next_phase_analysis` + `test_next_phase_blind_and_replicates` + `test_line_b_interaction` + `test_experiment_runner` + `test_analysis` + `test_metrics` + `test_reporting`，`TEMP` 指向仓库外）。
- 账本与受保护文件：共享账本 11869 行、SHA-256 `d6468a5766cf87f19fa391f13fec794d5b7b7c434215107ce735c54d597bc016` 逐字节不变；42713 个受保护文件基线见 `.workbuddy/step50_protected_baseline.json`。

## NP-10（步骤51）｜2026-12-05：清单步骤 11 产品交付增强与步骤 12 入口同步、全仓安全终检

- 全程 **0 次模型调用、0 次外部网络请求、¥0.00**；共享账本 11869 行、SHA-256 `d6468a5766cf87f19fa391f13fec794d5b7b7c434215107ce735c54d597bc016` 逐字节不变。
- **构建脚本**：`scripts/build_midterm_views.py` 扩展为只读提取星澜市 v2 固定证据包与现实三议题代表片段，幂等注入 `web/assistant-polish.js` 的 `NP_EVIDENCE_PACK` 静态只读字典（`build_stamp=015039d91d938b5b`）；新增 `--out-root DIR`（测试用）。二次重建字节级不变。
- **清单步骤 11 六项功能**（`assistant.html` 非侵入式实现，原内联 `<script>` 零改动）：
  1. 运行性质说明栏 `#npRunBar`：内置示例体验（不能当作实验结果）/ 连接模型实时体验（不同于命令行受控实验运行）/ 受控实验运行（本页不提供）；`#cocoonResult` 与报告立场光谱区补充"不作为 Acc / BS / S / O / U 实验指标"提示。
  2. 调用失败与示例回退：`builtin_demo` / `live_api` / `fallback_demo_after_error` 三态跟踪；回退时 `#npFallbackBanner` 与 `#modeBadge` 醒目警示，写明"受控实验运行模式严禁此类回退补数"。
  3. 固定证据回查：`#npEvidenceModal` 弹窗列出 XL_E01–XL_E06 完整正文、来源机构与日期、来源家族、来源链接、核验维度、纠错目标题号与正文 SHA-256；`#npEvidenceRefs` 在结果区按编号点开；`#npFillSynthTopic` / `#npEvidenceFill` 一键填入星澜市实验议题。
  4. 脱敏导出：`#npExportJson` / `#npExportMd` 导出话题、运行模式、来源状态、`is_demo`、`formal_eligible: false`、四步输出、整合报告、认知镜输入与结果、关联证据编号、模型名与接口基址（仅协议+域名）、页面构建版本与导出时间；二次脱敏剥离 `Bearer …`、`sk-…` 与疑似密钥字段，导出链路不读取 `#apiKey` / `apiConfig.key`。
  5. 认知镜对照卡 `#npMirrorXref`：逐字截取 `#mirrorInput` 原话句子，关联报告共识/分歧要点与可点开的 XL_E01–XL_E06，列出开放式核查与改判条件问题，并声明"基于原话与证据提问，不对用户作心理或性格诊断"。
  6. 进度保存与恢复：`sessionStorage` 键 `cocoon_np_last_analysis_v1`，字段白名单不含任何凭据；`#npRestore` 提供"恢复查看 / 清除"，不自动篡改初始 `#modeModal`。
- **入口同步**：`index.html` 的 `[data-pane="boundary"]` 抽屉与 `#honest-corner` 角标同步为终态（线 A R01–R03、线 B1 R01 + B2 R01–R03、760 包匿名盲评；I4−I0 = −0.3741、I4−I5 = +0.0048、C = 33.125%；边界与三份链接）；`README.md` 按清单步骤 12 重写；`docs/最终研究报告.md` 第 623 行 `fig1_design_flow.svg` 尺寸 1200×780 → 1200×820。
- **门禁**：`node tests/check_midterm_ui.cjs` 退出码 0、`passed: true`、`pageErrors: []`、五种视口零横向溢出；`assistant.html` 第一个内联 `<script>` 与 vendor 原版逐字一致；`index.html` 4 个 `.stage-box` 与 `showcase-data` 受检字段一致。
- **测试**：新增 `tests/test_step11_product_delivery.py` **42 项**；`tests/test_step10_deliverables.py` 的 `test_93` 升级为终态入口核验；两套联合 **104 项 11.598 秒 OK**。
- **诚实边界**：三份审核 CSV 仍为空白模板，未填写、未伪造；1280 条互动边仍待人工事实核查；928 行 `unreviewed`/`formal_eligible=false`、1055 行 `confirmatory_claim_allowed=false` 未变；未执行 `git commit` / `git push`。
