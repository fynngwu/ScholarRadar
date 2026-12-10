# T07 · DeepSeek 4.1 Flash 接入验证

2026-12-10，ScholarRadar 的默认摘要粗读后端切换为 DeepSeek 4.1 Flash。本机 OpenAI Compatible API 的 `/v1/models` 列出 `cn:deepseek-v4.1-flash`，生成接口回报 `deepseek-v4.1-flash`。日常调用从 `WB2API_KEY` 读取密钥，按模型、提示、Schema 和论文内容隔离 SQLite 缓存。 [使用方法](../../README.md)

## 可用性

默认同时发起 **2** 个请求，每个至多 **6** 篇。网关有时忽略请求参数中的 Schema，日常入口也在提示中明确 JSON 格式，回包仍经本地验证。默认 CLI 的一篇冒烟测试通过。在固定 24 篇上，两路首轮通过 23 篇，用时 133.865 秒。原命令从检查点只补读遗漏的 1 篇，11.658 秒后达到 **24/24**。四路加格式约束的一轮通过 24 篇，用时 91.228 秒。考虑到早期四路两轮覆盖波动，日常默认选两路。 [计时与失败记录](concurrency.json) · [接入诊断](diagnostics.json)

## 冻结样本

用 T06 原提示、Schema、顺序和 47 篇 v1 摘要复跑，输入指纹逐篇匹配。首轮通过 46 篇，补读一次后达到 **47/47**。DeepSeek 给出 25 篇推荐，历史 Luna 给出 16 篇，共同推荐 14 篇，推荐集合交并比为 51.9%。DeepSeek 的 47 条引文均可逐字定位。逐篇复核显示，它找到了更多可测试的迁移点，能耗倍数与设备适用范围仍需查原文。 [逐篇结果](comparison.json) · [原文复核](audit.tsv)

最终两次 DeepSeek 调用合计 233.613 秒、16,863 输入 Token、29,102 输出 Token 和 8.28 网关 credit。历史 Luna 两次调用合计 125.809 秒、35,513 输入 Token 和 6,042 输出 Token。计数口径和缓存状态有差异，网关 credit 的货币价格与 Luna 的按次费用均无返回值。 [DeepSeek 调用归档](deepseek.json) · [T06 归档](../t06/luna.json)

## 复跑

从仓库根目录运行，预先导出 `WB2API_KEY`。复用输出目录即可从已有检查点继续。

```bash
mkdir -p data/t07
python3 -m experiments.t06.replay experiments/t06/daily-2026-12-09.json.gz \
  --luna-input data/t07/papers.json > data/t07/screening.json
cmp data/t07/screening.json experiments/t06/results.json
python3 -m experiments.t07.run data/t07/papers.json data/t07/compare --timeout 360
python3 -m experiments.t07.compare data/t07/papers.json data/t07/compare/run.json \
  data/t07/comparison.json

python3 -m experiments.t07.run data/t07/papers.json data/t07/production-2 \
  --schema-prompt --workers 2 --timeout 150
```

逐篇复核表的五位数字依次记录研究问题、贡献、适用条件、引证、迁移，均为同一位审阅者的 0–2 分判断。引证还检查 T06 所要求的 3–10 词。 [评分判据](../t04/rubric.md) · [T06 提示](../t06/task.txt)
