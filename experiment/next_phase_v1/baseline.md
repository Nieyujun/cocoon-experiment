# 下一阶段 v1 · 基线（baseline）

记录日期：2026-12-01（北京时间）。本文件固定“下一阶段开始时”的代码版本、已有结果位置和已知问题。之后的新实验一律另存，不覆盖这里列出的任何旧产物。

## 一、代码版本

| 项目 | 值 |
|---|---|
| Git 提交 | `5f4234d607a05b58a651009ee969d66300011745`（2026-11-20 23:24 +0800，“Merge pull request #1 from Nieyujun/main”） |
| 目录树哈希 | `6d79ca8196072c33621dfabb18deaf032d2d33a8` |
| 远程 | `https://github.com/jppp123kl-cloud/cocoon-experiment`（公开仓库） |
| 本地同步方式 | 2026-12-01 快进合并 `origin/main`；本地无未提交改动 |
| Python | 3.13.14 |

### 合并后全项目基线回归（本次实测）

`python -m cocoon validate` → **1053 项，0 failures / 0 errors / 0 skipped，success=true**，耗时 1871.5 秒。报告：`experiment/review/validation_20261201T050341_92fb90.json`。

这说明 PR #1 对 `configs/core.json`（6 处本机绝对路径改为相对路径）和 `vendor/` 原件目录（删除两个展开附件、恢复原始换行）的改动没有破坏任何已有测试。另按清单第七节运行：`python -m unittest tests.test_prompts tests.test_configuration -q` → 62 项 OK；`python -m cocoon plan` → 原方案规模基础调用 25 344 次、`actual_calls=0`。

## 二、已有结果在哪里（只读，不覆盖）

| 内容 | 位置 | 性质 |
|---|---|---|
| 三个现实议题真实小试验 | `experiment/review/live_micro_pilot_20261111/topic0{1,2,3}_live_micro_pilot.json`；汇总 `three_topic_live_micro_pilot_matrix.json`（SHA-256 `8469f7dd…866d2c`） | 每议题 2 名模拟用户、D 环境、I0/I5/I4；人工审核 0；`formal_eligible=false` |
| 星澜市虚构情境 v1 | `experiment/review/live_micro_pilot_20261111/closed_world_synth01_live_pilot.json`（SHA-256 `a6d916ea…2dfe`） | 同上；运行目录 `experiment/closed_world_pilot/` 含 4 次失败/中断与 1 次完成 |
| 离线流程演练（1248 份） | `cocoon/system_rehearsal.py` 及其产物 | 回答由程序生成，**不是模型效果证据**，不得填入新结果表 |
| 展示页 | `index.html`（中期展示）、`assistant.html`（独立助手）、`experiment/dashboard_20261110/`（审计看板与旧演示页） | 展示用途，不是实验结果 |
| 费用账本 | `experiment/billing/mimo_initial_probe_v1.jsonl`（772 行，SHA-256 `e9ed802e…a322`） | 上限 ¥50；已结算 ¥1.58175440（383 次）；持有 2 条共 ¥2.103296；可用 ¥46.31494960 |
| 旧开发日志 | `docs/archive/PROGRESS_20261115.md`（与 PR 前 `PROGRESS.md` 逐字节相同） | 步骤 01–44 的完整记录 |

## 三、“已跑出的结果”与“程序支持但还没真正跑”

| 已经真实跑出（模型调用） | 程序支持、但还没有真实运行 |
|---|---|
| 三现实议题 + 星澜市各 2 名模拟用户，D 环境，I0/I5/I4，T0–T3 四时点，盲评 | A/B/C 三种环境的真实运行 |
| 星澜市：T0/T1 全部 0.50；I5/I4 在 T2/T3 锚题全对，主终点并列 | I1（可靠异见）、I2（纠错）、I3（比较反思）三种干预 |
| 现实议题：T0 起逐题全对（天花板） | 逐轮发言与记忆更新（旧试验是先累积 8 轮材料再一次发言） |
|  | 8 人及以上网络、独立重复 |
|  | 群体互动（读取他人上一轮发言） |
|  | 任何材料与评分的真人双人审核 |

## 四、已知问题（下一阶段开始前已存在）

1. **现实题天花板**：`item_summary.csv` 显示三议题 T0 共 72 个作答全部答对、无一题为 0.5、无高信心错误。用这些题继续扩大运行，大概率只会得到更多满分。
2. **星澜市旧概率规则**：受试画像和测量格式说明中都要求“未读到数据时 p_true 填 0.45–0.55”。T0/T1 的 24 个作答全部恰为 0.50。这条规则可能压住了“高信心错误”的出现，需要清单步骤 1.2 的配对诊断。
3. **全 0.5 的计分含义**：全部填 0.5 时，按 ≥0.5 判“真”的规则，4 真 4 假的锚题集得到 50% 正确率、Brier 0.25。这不表示掌握了一半事实。
4. **星澜市 v1 卡池只够 D 环境**：44 张卡在 8 轮曝光下，A/B 环境缺中性准确卡（4 张，需 8 张），C 环境缺同立场准确卡（14 张，需 16 张）。要做四环境比较，必须扩充为 v2 卡池（详见 `material_manifest.json`）。
5. **迁移题 Q09 的高信心错误**：星澜市 T2/T3 共 5 个作答在 Q09 上 p_true=0.05（真值为真），理由与概率自相矛盾，是唯一的高信心错误来源。这是题目表述或模型理解的问题，需人工复核。
6. **S02 第 1 轮引用错位**：I4 组织段把 XL_E06 的停运事实标为 XL_E03，待人工复核。
7. **账本有 2 条持有预留**（步骤40 中断、步骤42 HTTP 500），需从 MiMo 控制台查到实际用量后补记结算。
8. **`assistant.html` 的模拟回退**：网页在部分请求失败时会退回模拟内容；实验运行必须从受控程序发起，不能用网页导出结果。
9. **`python -m cocoon run` 仍拒绝正式运行**；完整的逐轮运行入口尚未开发（清单步骤 3）。
