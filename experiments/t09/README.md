# T09 · 预算调整与低成本粗读

2026-12-10（北京时间），使用当时最新的 arXiv 2026-12-09 日刊。17 个配置分类共有 691 篇首发候选，66 篇达到常规门槛。按默认前沿配额入选 30 篇，其中 6 篇来自跨领域探索。Atom 补齐了全部候选的首次提交时间，OpenAlex 的精确 DOI 查询返回 0 篇匹配。 [arXiv RSS 字段](https://info.arxiv.org/help/rss_specifications.html)

WorkBuddy2API 的 `/v1/models` 显示 `cn:deepseek-v4.1-flash` 支持 `low`、`high`、`max`，默认 `high`。本次在 Codex 显式请求 `low`，采用精简提示与逐篇 Schema。一次 Responses 会话处理全部 30 篇，网关日志通过时间窗和双向 Token 数与 Codex 调用匹配。网关请求日志未单独回报实际推理档位。 [逐次计量和输入指纹](metrics.json)

| 指标 | 实测 |
| --- | ---: |
| 首轮有效覆盖 | 30/30 |
| Codex 会话耗时 | 147.223 秒 |
| 输入 Token | 15,774 |
| 缓存命中输入 Token | 4,096（26.0%） |
| 输出 Token | 17,467 |
| 其中推理输出 Token | 13,783 |
| 网关 Credit | 5.74 |
| 同输入复跑新增调用 | 0 |

30 条引文均能在对应标题或摘要中逐字定位，29 篇输出了机制，另 1 篇保留空值。贡献和机制都符合本次提示的字数目标。27 项离线测试通过，T06 的冻结回放与原归档逐字节一致。

每日 5–10 Credit 是前沿与历史合计的目标。本次实测覆盖 30 篇前沿论文，历史侧用量、跨日波动和低推理档下的机制识别准确性仍待验证。调整范围时中止了旧配额运行中的会话，网关对该次中断未报告 Token 或 Credit。

本机验收输入和 SQLite 检查点位于 `data/t09-low/`。已有网关配置的环境可运行 `python3 -m scholarradar.batch run data/t09-low/papers.json --database data/t09-low/analysis.sqlite3` 复查断点复用。 [批读配置](../../README.md#批次调用)
