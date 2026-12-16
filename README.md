# ScholarRadar

ScholarRadar 帮助个人研究者从前沿和历史论文中积累可复用的数学与算法思想，并为组合优化和求解器研究提出可检验的假设。网站提供日报、历史归档、论文检索、知识库、科研灵感、个性化推荐、筛选设置和流水线控制。

## 启动 V1.0

按[本机部署说明](deploy/README.md)安装依赖、构建前端并启动用户服务。生产环境由 FastAPI 同时提供网站和 API。本机默认访问 [ScholarRadar](http://127.0.0.1:8765/)，工作区中的 `data/archive` 会保留已有归档与模型缓存。界面使用 React 19、TypeScript、Vite 8、HeroUI v3、Tailwind v4 与 Gravity UI 图标。

在 MacBook 或 Ubuntu 上做本地开发，可按[开发机启动步骤](deploy/README.md#本地开发macos-和-linux)以前台进程运行 Web，使用独立归档进行调试。

可以在「流水线」触发当前 arXiv 发布批次，也可以用 `python -m scholarradar.automation --date YYYY-MM-DD` 续跑已有检查点。默认工作日上海时间 10:20 由 Web 内置调度执行同一工作流。筛选设置写入归档根目录，只影响尚未冻结的发布批次。

## 研究方向与长期偏好

默认启用 [LLM Serving](scholarradar/priority.json)。在 Web 服务和 CLI 的环境中设置 `SCHOLARRADAR_PROFILE=aad` 后重启可切回 [AAD](scholarradar/aad.json)，移除该变量或设为 `llm-serving` 恢复默认。修改方向后，推荐页显示该方向最近一批选题。新批次按当前方向筛选，已冻结日期保留原始配置和日报。对旧批次独立重排时，可将同结构的粗读快照存入 `YYYY-MM-DD/<profile>/rough.json`，推荐页会优先读取对应方向的副本。

| 方向 | 训练数据和模型的 user_id | 本地自定义配置 | 历史检索缓存 |
|---|---|---|---|
| LLM Serving | `llm-serving` | `settings-llm-serving.json` | `historical-llm-serving.sqlite3` |
| AAD | `local` | `settings.json` | `historical.sqlite3` |

论文库、向量、全文、阅读结果和思想库共享。旧 Scholar Inbox 导入数据保留在 `local`。手动调用 preferences 或 inbox_recommender 时用 `--user` 指定对应用户。前沿候选有本方向模型分时，方向分按主题 70% 和校准后的模型分 30% 融合。缺少模型或相应版本向量时使用主题分。反馈影响后续筛选。

[长期科研审美](scholarradar/aesthetics.json) 由粗读、精读、思想归纳和定期整理共用。粗读依据机制、可复用性及复杂度收益权衡评价设计。仅有机制与逐字引句的论文参与审美加减分，证据不足时保持中性。每组在入选后重排，不增减探索席位。摘要收益按作者声称展示。精读要求效果引句和实验条件，归纳时将效果关联到具体证据。引句核验不代表独立复现实验。

论文检索使用 SQLite FTS5，索引标题、作者、机构、编号、摘要和粗读结果。点赞和点踩会保留在本地，并在有足够样本时重训逻辑回归。日任务有可用模型时会在筛选前补齐候选向量。冷启动依照关键词、机构和作者的筛选分。

粗读默认覆盖最多 50 篇。精读默认选 2 篇，从版本化 arXiv PDF 或受支持的开放仓储提取正文，保存逐字引句、页码和 PDF 指纹。新增候选思想与已有知识中的相关条目联合归纳，记录适用条件、复杂度、局限、别名和引用。科研灵感附上实验设计、基线、指标与证伪条件。可在流水线查看恢复状态、会话数和 Token 用量。日常运行的预算目标为 20 Credit 以内，作业按原有流程运行，实际费用以 WorkBuddy2API 请求日志为准。

个性化推荐计划见 [路线图](ROADMAP.md)。真实日刊与模型实测见 [项目进度](PROGRESS.md)、[T09 低成本粗读验证](experiments/t09/README.md) 和 [T08 串行多篇验证](experiments/t08/README.md)。

## Scholar Inbox 偏好迁移与 Digest 对照

用 Playwright CLI 首次手动登录 Scholar Inbox 后，可以直接导出已有的赞踩和推荐设置，用它们训练本地的 GTE-Large、256 维 PCA 和加权逻辑回归模型。已读和收藏用于排除随机负样本。按一到多个 arXiv 公告日重放历史 Digest，可比较采集覆盖率、Top-K 重合率和共同论文排序，并追查逐篇分差。浏览器配置、登录状态、反馈、模型和详细对照都保存在本机。 [安装与复跑步骤](experiments/inbox-alignment/README.md)

默认采集 10 个完整 RSS 档案，涵盖计算机科学、数学、电气工程与系统科学、统计、经济、定量生物、定量金融、天体物理、物理学和量子物理。可用 `scholarradar.daily --all-archives` 抓取全部 arXiv 档案，或在对应方向的自定义配置中自定义 `daily_categories`。同一篇论文的档案交叉列表按 arXiv ID 合并。

## 本地论文向量与相似检索

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements-embeddings.txt
python3 -m scholarradar.embeddings index data/archive/2026-12-09/metadata.json
python3 -m scholarradar.embeddings similar 2612.11742 --limit 5
```

`index` 接收日刊或归档的 `papers` 列表，也可直接读论文 JSON 数组。每篇需要 `paper_id`、`version`、`title` 和 `abstract`。默认用 CPU 每批编码 8 篇，可用 `--device cuda:0` 和 `--batch-size` 调整。首次加载从 Hugging Face 下载固定版本的 GTE-Large，有权重缓存后可加 `--offline`。安装 CPU 版 PyTorch 可使用 [官方 CPU 索引](https://download.pytorch.org/whl/cpu)。

向量保存在归档的 `analysis.sqlite3`，也可在子命令前用 `--database` 指定其他 SQLite 文件。每批单独提交，重复输入复用同版本同内容的向量，新版本保留独立记录，同版内容修订时重算。`similar` 查询已缓存的论文，可用 `--version` 指定查询版本，候选取每篇论文的最新缓存版本。两条命令均返回 JSON。

## 论文评价与个性化排序

安装训练依赖后，可用自己的论文 ID 替换下例的两个 ID。

```bash
python3 -m pip install -r requirements-preferences.txt
python3 -m scholarradar.preferences rate 2612.11741 like
python3 -m scholarradar.preferences rate 2612.11787 dislike
python3 -m scholarradar.preferences train
python3 -m scholarradar.preferences recommend --limit 10
```

`rate` 再次提交可改票，使用 `cancel` 可取消。真实变更会使旧模型失效，再运行 `train` 即用当前评价重训。默认用户为 `local`，可在子命令前加 `--user` 和 `--database`。至少需要两条已有向量的有效评价，其中至少一条点赞，且训练集需要显式或抽样负例。`recommend` 默认排出当前未评价的缓存论文，也可传入一组论文 ID。评分和筛选可直接读取 SQLite 中的模型参数，训练时才需要 scikit-learn。

执行 `prefilter` 或生成新的日任务计划时，有模型和匹配当前版本、内容的向量才使用偏好分。其余候选继续使用关键词筛选。日常可先对 `daily.json` 运行 `embeddings index`，再用同一个快照运行 `prefilter` 或 `pipeline run --daily-file`。日任务沿用首次生成的筛选检查点，历史候选发现仍走原有四路。 [验收与模型说明](experiments/t09-3-preferences/README.md)

## 完整日任务与归档

`run` 串联 arXiv RSS 采集、Atom 和 OpenAlex 元数据补全、前沿及历史候选筛选、DSF 粗读与 Markdown 日报。按 RSS 的 arXiv 发布日归档，首次提交时间单独保留。默认预算每日 50 篇，前沿最多 30 篇，历史最多 20 篇。粗读沿用 DSF `low` 和 Codex，批次使用独立会话并串行执行。网关配置见下文。

```bash
python3 -m scholarradar.pipeline run
python3 -m scholarradar.pipeline run --date 2026-12-09
python3 -m scholarradar.pipeline show 2026-12-09 --markdown
python3 -m scholarradar.pipeline history
python3 -m scholarradar.pipeline history --paper-id 2612.13129v1
```

新日期从当前 RSS 批次采集。较早日期可用 `run --date YYYY-MM-DD --daily-file daily.json` 导入保存的 `scholarradar.daily` JSON，也可用 `--rss-dir` 重放对应的 XML。指定日期必须与输入的发布日一致。`--openalex` 可导入保存的补全结果。`--config` 在首次保存该日采集结果时生效，`--batch-size` 和 `--timeout` 可在续跑时调整。

默认目录 `data/archive/` 可通过子命令前的 `--root` 指定。每个发布日保存 `report.md`、全量候选及逐篇状态 `day.json`，以及采集、元数据和排序检查点。根目录的 `analysis.sqlite3` 按论文版本、输入与分析配置复用逐篇结果。指定同一日期即可续跑，已完成日期重跑直接复用归档。前沿粗读仍有待处理项时退出码为 1，输入、采集或存储错误为 2。`show` 默认返回 JSON。

日报按粗读重排顺序精选最多五篇。当前规则要求常规入选或命中跨领域机制词，并有粗读给出的机制描述及通过校验的逐字引句。达标数可以为零。归档保留当时生成的 Markdown，以及全量候选、探索入选和未完成状态。

## 历史候选与引用追溯

历史候选从经典原始文献、领域影响力、双向引用追溯及跨领域机制检索四路发现，默认配额为 6、6、4、4。可在每日配置的 `historical.quotas` 中设置 `classic`、`impact`、`citation` 和 `transfer`，各路有空缺时保留空位。可另设 `historical.classic_dois`（DOI 到入选理由的映射）、`impact_searches`（检索词数组）和 `transfer_searches`（每个检索词对应机制短语 `terms` 及 OpenAlex 来源领域 `fields`）。LLM Serving 种子与检索词在 [默认配置](scholarradar/priority.json)，AAD 缺省种子和通用评分在 [historical.py](scholarradar/historical.py)。

候选可来自期刊、会议和预印本。领域影响力采用 OpenAlex 按子领域、年代和文献类型归一化的引用百分位，辅以相关性、机制线索、原创性措辞和有上限的累计引用项。每条追溯记录保存种子 OpenAlex ID 和引用方向。先从已有精选或已读论文扩展，冷启动可用经典文献。候选和翻页位置按方向保存在归档根目录，有摘要才进入粗读队列。通过 OpenAlex ID、DOI、可识别的 arXiv ID 和规范化题名排除已完成粗读的文献。

```bash
python3 -m scholarradar.pipeline discover-history --date 2026-12-10
python3 -m scholarradar.pipeline discover-history --cache-only
python3 -m scholarradar.pipeline run --date 2026-12-10 --plan-only
python3 -m scholarradar.pipeline history --paper-id doi:10.1287/opre.21.2.498
```

`discover-history` 更新候选池并输出未读候选。日任务也会刷新候选池，`--history-cache-only` 仅使用已存候选。`--plan-only` 保存该日选题检查点并输出前沿与历史配额，全程零 Codex 调用。开始粗读前会再次排除其他日已读的论文，开始后沿用检查点续跑。OpenAlex 刷新失败且配额未满时，可重试或用缓存选题。免密钥使用 OpenAlex 普通分页，设置 `OPENALEX_API_KEY` 后使用游标分页。 [OpenAlex 分页](https://help.openalex.org/api/paging/)

## arXiv 日刊

按配置的主分类读取 arXiv RSS 最新发布批次，要求各分刊日期一致，逐个计数首发、交叉列出和替换。输出中 `papers` 包含首次发布的候选论文，保留 RSS 批次日期、主分类和 v1。加 `--atom` 可补首次提交时间与 Atom 能提供的作者机构署名。用 `--date YYYY-MM-DD` 可指定预期的 arXiv 日刊日期，源已轮换时命令会报告日期不符。用 `--rss-dir` 和 `--atom-dir` 可重放已保存的 XML。

```bash
python3 -m scholarradar.daily --atom > daily.json
python3 -m scholarradar.prefilter daily.json --seed "$(jq -r .publication_date daily.json)" > ranked.json
```

## 本地预筛选

输入日刊 JSON、保存的 arXiv Atom XML 或候选 JSON 数组。JSON 每篇需有 `paper_id`、`version`、`title`、`abstract`，可加 `primary_category`、`categories` 和 `authors`。每名作者可有 `name` 与字符串数组 `affiliations`。已从相同版本正文核对的论文级机构可通过 `verified_institutions` 提供，每项包含 `name`，可选 `ror`。同一 arXiv ID 保留最高版本。

```bash
python3 -m scholarradar.prefilter candidates.json --seed 2026-12-09 > ranked.json
```

如需用公开 OpenAlex 数据补全，可传 `--fetch-openalex openalex.json` 保存新快照。复跑用 `--metadata openalex.json`。单次查询包含最多 40 个 DOI 或作者 ID。免密钥请求受 OpenAlex 限额约束，有免费 API 密钥时可通过 `OPENALEX_API_KEY` 提供。缓存缺项仍可评分。 [OpenAlex 鉴权](https://help.openalex.org/api/authentication/)

每日粗读预算默认 50 篇，分配给前沿论文 30 篇、历史论文 20 篇。`prefilter` 执行前沿预筛，`--budget` 可调整本次前沿配额。完整日任务另外筛选历史论文。入选量可低于配额。LLM Serving 的研究相关性、机构和作者履历分别占 85%、10%、5%。P0 覆盖推理服务、PD 分离、异构 GPU 和调度，P1 覆盖 KV 缓存、多卡推理、算子与服务质量，P2 覆盖推测解码、量化稀疏和性能预测。主题名以 P0、P1 或 P2 加空格开头。可复制并编辑 [默认优先级配置](scholarradar/priority.json)，通过 `--config` 指定副本。

跨领域探索占比默认 20%。机制词为方向门槛下的候选提供探索入口，按主分类轮换。若候选不足，实际探索席位和入选量可以低于预算。有两个以上探索席位时，`exploration_audit` 可用其中一个席位抽查两套词表均未命中的候选。只剩探索候选时可保留一条合格线索。

输出的 `papers` 保存分项分数和入选原因。展开 `batches` 后交给分析入口，分析入口按批量配置重新划分待分析论文。

```bash
jq '[.batches[] | .[]]' ranked.json > papers.json
```

## 批次调用

本机需要 Codex CLI 和提供 Responses API 的 WorkBuddy2API 网关。每批启动一次新的 `codex exec --ephemeral`，通过 `http://127.0.0.1:7863/v1/responses` 请求 `cn:deepseek-v4.1-flash`。传给该调用的认证凭据来自 `WB2API_KEY`。下例假设密钥已保存在所示的本机私有文件，也可从已设置该环境变量的终端运行。 [WorkBuddy2API 的 Codex 接入文档](https://github.com/yreidev/workbuddy2api-panel#codex)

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

`run` 按输入顺序分批串行处理，默认每批 10 篇，可用 `--batch-size` 调整到 1–50 篇。默认向 DSF 请求 `low` 推理，每篇输出一句核心贡献、一个有据可查的机制、至多一个局限和一条逐字引句。证据不足时保留空值。每次返回后，逐篇校验结构、论文 ID 和默认 Schema 中的原文引句，把有效结果写入 SQLite。主批结束后，失败或遗漏的论文逐篇补跑一次，每次使用新会话。遇到限流、模型错配、缺少凭据或 Codex 无法启动时暂停。续跑复用同版本、内容、任务、Schema 和推理配置的结果，旧配置的记录可用 `history` 查询。

标准输出包含逐篇结果、调用编号、待处理论文和覆盖率。`attempts` 显示本次的会话编号、用量、耗时和校验状态，`history` 可查看 SQLite 中的历史调用。补跑后全部完成时退出码为 0，仍有待处理论文时为 1，输入或本地存储错误时为 2。默认数据库为 `data/batches.sqlite3`，可用 `--database` 指定。

Python 入口为 `scholarradar.batch.run_batch`，批量参数为 `batch_size`。用 `--task-file` 与 `--schema-file` 指定可信的任务和逐篇 Schema。自定义 Schema 的根为对象，定义需内联。`--timeout` 按会话计时，默认 600 秒。测试命令为 `python3 -m unittest discover -s tests -v`。

### 科研思想周期表

知识库的默认页按机制分组显示短名称和关联论文数。四个视图共享思想 ID：周期表、按领域和上下位浏览的知识树、可缩放拖动的局部关系图、问题检索。思想详情显示基础定义和应用条件，论文应用保留论文版本和原文页码。问题检索分别展示已有证据与待验证的迁移思路。

每日归纳从已核验的精读结果吸收应用。周归纳整理同义概念、分类和关系，月归纳寻找共同机制与跨领域假设。三个阶段共用 DSF 串行执行、SQLite 缓存和续跑。 [迁移与真实论文验收](experiments/t22/report.zh-CN.md)
