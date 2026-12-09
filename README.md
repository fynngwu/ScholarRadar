# ScholarRadar

ScholarRadar 是面向个人研究者的本地 arXiv 论文推荐与科研思想库项目。它计划用当前登录的 Codex GPT-6 Luna 批读论文，核验值得深入阅读的候选，并持续归纳可以跨领域迁移的机制。

T05 本地预筛选已完成。批量和排序实测见 [项目进度](PROGRESS.md)、[T04 实验](experiments/t04/README.md) 与 [T05 回放](experiments/t05/README.md)。

## 本地预筛选

输入保存的 arXiv Atom XML 或 JSON 数组。JSON 每篇需有 `paper_id`、`version`、`title`、`abstract`，可加 `primary_category`、`categories` 和 `authors`。每名作者可有 `name` 与字符串数组 `affiliations`。同一 arXiv ID 保留最高版本。

```bash
python3 -m scholarradar.prefilter candidates.json --budget 50 --seed 2026-12-09 > ranked.json
```

如需用公开 OpenAlex 数据补全，可传 `--fetch-openalex openalex.json` 保存新快照。复跑用 `--metadata openalex.json`。单次查询包含最多 40 个 DOI 或作者 ID。免密钥请求受 OpenAlex 限额约束，有免费 API 密钥时可通过 `OPENALEX_API_KEY` 提供。缓存缺项仍可评分。 [OpenAlex 鉴权](https://help.openalex.org/api/authentication/)

按需要复制并编辑 [默认优先级配置](scholarradar/priority.json)，通过 `--config` 指定副本。配置包括兴趣词、主分类、机构名称、别名、可选 ROR 和按主分类生效的优先级。默认每日粗读预算 50 篇，可设 100 篇，探索占预算与候选量较小值的 20%。未达方向门槛的候选可以通过跨分类探索入选。

输出的 `papers` 保存分项分数和入选原因，`batches` 提供每批不超过 50 篇的现有 Luna CLI 输入。入选不足时只输出实际数量。若首批存在，可将其导出后提交给批次模块。

```bash
jq '.batches[0]' ranked.json > papers-01.json
python3 -m scholarradar.batch run papers-01.json
```

## 批次调用

在 Ubuntu 用户会话中使用 Python 3.12 和已通过 ChatGPT 登录的 Codex CLI。安装依赖后，在仓库目录运行下列命令。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m scholarradar.batch run papers.json
.venv/bin/python -m scholarradar.batch history
```

输入是 JSON 数组。每篇提供唯一的 `paper_id`、`version`、`title`、`abstract`，可追加 `method_text`。

```json
[
  {
    "paper_id": "1603.06560",
    "version": "4",
    "title": "Hyperband",
    "abstract": "Replace this field with the sourced abstract."
  }
]
```

`run` 每次向 Luna 提交列表中尚未完成的论文。重新执行相同命令即可续跑。标准输出包括每篇结果、调用编号、缺失论文及覆盖率。全部通过时退出码为 0，批次有错误或缺失时为 1，输入或本地存储错误时为 2。默认数据库为 `data/batches.sqlite3`，可用 `--database` 指定。限额状态显示从调用响应观察到的情况，未返回时为 `not_reported`。

Python 调用入口为 `scholarradar.batch.run_batch`。可信的任务指令与每篇结果 Schema 可以分别通过 `--task-file` 和 `--schema-file` 配置。自定义 Schema 的根为对象，定义需内联。跨论文比较用 `--context-file` 传入固定的参考证据，续跑保留相同上下文。若本机必须通过代理访问 ChatGPT，在启动命令的用户环境中配置代理。测试命令为 `python3 -m unittest discover -s tests -v`。
