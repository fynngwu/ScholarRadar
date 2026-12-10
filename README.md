# ScholarRadar

ScholarRadar 是面向个人研究者的本地 arXiv 论文推荐与科研思想库项目。摘要粗读由 Codex 驱动 DeepSeek 4.1 Flash（DSF），用于筛出值得深入核验的论文和可迁移机制。

真实日刊与模型实测见 [项目进度](PROGRESS.md)、[T06 筛选验证](experiments/t06/README.md)、[12 月 9 日科研日报](experiments/t06/report-2026-12-09.md) 和 [T07 串行分析验证与实验归档](experiments/t07/README.md)。

## arXiv 日刊

按配置的主分类读取 arXiv RSS 最新发布批次，要求各分刊日期一致，逐个计数首发、交叉列出和替换。输出中 `papers` 包含首次发布的候选论文，保留 RSS 批次日期、主分类和 v1。加 `--atom` 可补首次提交时间与 Atom 能提供的作者机构署名。用 `--date YYYY-MM-DD` 可指定预期的 arXiv 日刊日期，源已轮换时命令会报告日期不符。用 `--rss-dir` 和 `--atom-dir` 可重放已保存的 XML。

```bash
python3 -m scholarradar.daily --atom > daily.json
python3 -m scholarradar.prefilter daily.json --budget 50 --seed "$(jq -r .publication_date daily.json)" > ranked.json
```

## 本地预筛选

输入日刊 JSON、保存的 arXiv Atom XML 或候选 JSON 数组。JSON 每篇需有 `paper_id`、`version`、`title`、`abstract`，可加 `primary_category`、`categories` 和 `authors`。每名作者可有 `name` 与字符串数组 `affiliations`。已从相同版本正文核对的论文级机构可通过 `verified_institutions` 提供，每项包含 `name`，可选 `ror`。同一 arXiv ID 保留最高版本。

```bash
python3 -m scholarradar.prefilter candidates.json --budget 50 --seed 2026-12-09 > ranked.json
```

如需用公开 OpenAlex 数据补全，可传 `--fetch-openalex openalex.json` 保存新快照。复跑用 `--metadata openalex.json`。单次查询包含最多 40 个 DOI 或作者 ID。免密钥请求受 OpenAlex 限额约束，有免费 API 密钥时可通过 `OPENALEX_API_KEY` 提供。缓存缺项仍可评分。 [OpenAlex 鉴权](https://help.openalex.org/api/authentication/)

按需要复制并编辑 [默认优先级配置](scholarradar/priority.json)，通过 `--config` 指定副本。方向、作者履历、机构的默认权重为 55/15/30。机构与履历改变排序，常规名单的门槛由方向分决定。每日粗读预算默认 50 篇，可设到 100 篇。机制词为方向门槛下的候选提供探索入口，按主分类轮换，在有常规候选时实际探索占比最多为配置的 20%。有两个以上探索席位时，`exploration_audit` 可用其中一个席位抽查两套词表均未命中的候选，优先看常规和机制探索均未覆盖的分类。只剩探索候选时可保留一条合格线索。

输出的 `papers` 保存分项分数和入选原因，`batches` 提供分组后的粗读输入。将入选列表展开后交给分析入口，Codex 会逐篇处理。

```bash
jq '[.batches[] | .[]]' ranked.json > papers.json
```

## 批次调用

本机需要 Codex CLI 和提供 Responses API 的 WorkBuddy2API 网关。每篇待分析论文启动一次新的 `codex exec --ephemeral`，通过 `http://127.0.0.1:7863/v1/responses` 请求 `cn:deepseek-v4.1-flash`。传给该调用的认证凭据来自 `WB2API_KEY`。下例假设密钥已保存在所示的本机私有文件，也可从已设置该环境变量的终端运行。 [WorkBuddy2API 的 Codex 接入文档](https://github.com/yreidev/workbuddy2api-panel#codex)

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
set -a
. ~/.config/environment.d/90-scholarradar.conf
set +a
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

`run` 按输入顺序串行处理。每次只给 Codex 一篇论文，校验输出的结构与论文 ID，通过后立即写入 SQLite。默认 Schema 还核对每条引文能否在标题、摘要或方法段逐字定位。在同一数据库中重新提交相同输入即可续跑。缓存键包含论文版本、内容和分析配置。实验时期的 SQLite 记录仍可通过 `history` 查看。

标准输出包含逐篇结果、调用编号、待处理论文和覆盖率。`attempts` 显示本次的会话编号、用量和校验状态。全部完成时退出码为 0，仍有待处理论文时为 1，输入或本地存储错误时为 2。默认数据库为 `data/batches.sqlite3`，可用 `--database` 指定。

Python 入口为 `scholarradar.batch.run_batch`。用 `--task-file` 与 `--schema-file` 指定可信的任务和逐篇 Schema。自定义 Schema 的根为对象，定义需内联。`--timeout` 按篇计时。测试命令为 `python3 -m unittest discover -s tests -v`。
