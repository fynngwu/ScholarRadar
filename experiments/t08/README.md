# T08 · Codex 多篇串行批处理

2026-12-10（北京时间）使用 Codex CLI `0.174.0-alpha.17`，通过 WorkBuddy2API 的 Responses 接口调用 `cn:deepseek-v4.1-flash`。输入为 T06 冻结的 47 篇摘要和同一份日刊的另外 4 篇，使用默认任务、逐篇 Schema、50 篇批量和 300 秒会话超时。报告中的输入指纹、会话、校验错误和网关用量均可逐次核对。 [验收记录](metrics.json)

## 真实调用

| 会话 | 有效 / 请求 | 耗时（秒） | 输入 Token | 输出 Token | 缓存命中 Token | 网关 Credit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 主批 1 | 49/50 | 248.219 | 22,500 | 32,153 | 4,096 | 10.34 |
| 主批 2 | 1/1 | 40.084 | 6,215 | 1,657 | 5,632 | 0.51 |
| 单篇补跑 | 1/1 | 46.332 | 6,509 | 2,849 | 5,632 | 0.87 |
| 合计 | 51/51 | 334.682 | 35,224 | 36,659 | 15,360（43.6%） | 11.72 |

首轮覆盖 50/51（98.0%）。第一批中 `2612.11733` 的引句无法逐字定位，其余 49 篇已入库。两次主批结束后只补跑该篇，最终覆盖 51/51。SQLite 历史中的三个会话 ID 不同，日志记录的时间区间无重叠。相同输入复跑复用 51 篇结果、新增 0 次调用。另用真实 T07 状态库的副本验证旧结果可复用，1/1 通过且新增 0 次调用。

总耗时包含批次间的本地提交。输入 Token 包含缓存命中，输出 Token 包含网关报告的推理 Token。以请求时段和双向 Token 计数匹配 Codex 与网关日志，三次都是 HTTP 200 的 DSF Responses 请求。Credit 取网关实际记账字段。 [逐次记录](metrics.json)

## 验证边界

27 项离线测试通过，覆盖批量拆分、独立会话、只补跑待处理论文、断点恢复、限流暂停和原文引句校验。T06 冻结配置的离线回放与原归档逐字节一致。

这次只验证一个满批。200 篇日任务的端到端耗时、Credit 波动和较长摘要下的超时率仍需实测。语义理解和迁移质量未做人工抽评。

## 复跑

从仓库根目录运行以下命令，从历史归档重建同一份输入。网关配置见项目 README。SQLite 文件应是空库或专用于此次复跑的库。 [接入说明](../../README.md#批次调用)

```bash
python3 - <<'PY'
from pathlib import Path
import gzip
import json

metrics = json.loads(Path('experiments/t08/metrics.json').read_text())
with gzip.open('experiments/t06/daily-2026-12-09.json.gz', 'rt', encoding='utf-8') as file:
    papers = {paper['paper_id']: paper for paper in json.load(file)['papers']}
selected = []
for entry in metrics['inputs']:
    paper = papers[entry['paper_id']]
    selected.append({**{key: paper[key] for key in ('paper_id', 'title', 'abstract')},
                     'version': str(paper['version'])})
Path('data/t08-papers.json').parent.mkdir(exist_ok=True)
Path('data/t08-papers.json').write_text(json.dumps(selected, ensure_ascii=False), encoding='utf-8')
PY
python3 -m scholarradar.batch run data/t08-papers.json --database data/t08.sqlite3 > data/t08-run.json
python3 -m scholarradar.batch history --database data/t08.sqlite3
```
