# ScholarRadar

ScholarRadar 面向 LLM Serving 研究，保留每日完整 arXiv Digest，用前沿精选跟踪竞争工作，用顶会精选学习算法设计与实验论证。阅读、归纳由研究者决定。

## 启动 V1.0

按[本机部署说明](deploy/README.md)安装依赖、构建前端并启动用户服务。生产环境由 FastAPI 同时提供网站和 API。本机默认访问 [ScholarRadar](http://127.0.0.1:8765/)，工作区中的 `data/archive` 会保留已有归档与模型缓存。界面使用 React 19、TypeScript、Vite 8、HeroUI v3、Tailwind v4 与 Gravity UI 图标。

在 MacBook 或 Ubuntu 上做本地开发，可按[开发机启动步骤](deploy/README.md#本地开发macos-和-linux)以前台进程运行 Web，使用独立归档进行调试。

可以在「每日 Digest」点击「立即更新论文」检查最新 arXiv 公告，也可以用 `python -m scholarradar.automation --date YYYY-MM-DD` 续跑已有检查点。北京时间周一至周五 13:20 自动更新，可在设置中调整时间。首页显示下次自动更新或重试时间。筛选设置写入归档根目录，只影响尚未冻结的发布批次。

## 每日推荐与人工选读

生产调度采用 manual 模式。工作日自动采集和筛选，阅读与知识归纳由用户发起。前沿最多 30 篇，顶会最多 5 篇，设置页只调整上限。六方向比例用于表达兴趣，对应标签允许交叉统计。两池共享问题匹配，跨领域迁移须同时命中决策和约束。作者与机构只作展示。反馈、收藏、旧模型和归档保留。日常推荐不训练模型、不调用 DSF。向量用于本地检索与离线漏推审计。

三会数据保存在归档下的 conferences.sqlite3。每周按需刷新 NeurIPS 2025、ICML / ICLR 2026 官方日程与论文集。只有明确主会录用或发表证据才进入精选。论文集用论坛 ID 或完整标题与有序作者核对。展示形式独立于 Track。来源失败保留旧证据，未匹配不推断拒稿。仅有 arXiv 的记录显示预印本，正式发表状态待核。旧 OpenAlex 引用作为线索。选择具体日期查看原始推荐，首页若使用新版回放会明确标识。

在 Digest 选择论文后可直接粗读或精读。粗读解释动机、贡献和机制。精读用 pdftotext 从论文 PDF 提取带页码的正文，超过 18 万字符优先保留方法与实验页。先展示问题和推演，展开后审查创新、实验与可证伪假设。原文引句按片段编号回填，保留 PDF 指纹。请核对语义、图表与前序工作。已读论文可显式加入思想归纳，保留有证据的失效条件与负结果。

[第一阶段复验与局限](experiments/phase1/report.md)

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

## 归档与恢复

日刊按 arXiv 公告日归档。source.json 冻结原始输入与当期配置，metadata.json 和 historical-selection.json 保存筛选结果。手动发布日报后生成 day.json 和 report.md。生产环境请使用网站的流水线续跑。命令行 pipeline run 和自动模式会触发模型阅读。历史对照与偏好训练工具仅供离线研究。

## arXiv 日刊

按配置的主分类读取 arXiv RSS 最新发布批次，要求各分刊日期一致，逐个计数首发、交叉列出和替换。输出中 `papers` 包含首次发布的候选论文，保留 RSS 批次日期、主分类和 v1。加 `--atom` 可补首次提交时间与 Atom 能提供的作者机构署名。用 `--date YYYY-MM-DD` 可指定预期的 arXiv 日刊日期，源已轮换时命令会报告日期不符。用 `--rss-dir` 和 `--atom-dir` 可重放已保存的 XML。

```bash
python3 -m scholarradar.daily --atom > daily.json
python3 -m scholarradar.prefilter daily.json > ranked.json
```

## 本地预筛选

输入日刊 JSON、保存的 arXiv Atom XML 或候选 JSON 数组。JSON 每篇需有 `paper_id`、`version`、`title`、`abstract`，可加 `primary_category`、`categories` 和 `authors`。每名作者可有 `name` 与字符串数组 `affiliations`。同一 arXiv ID 保留最高版本。可通过 --metadata 复用已保存的 OpenAlex 数据。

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

`run` 按输入顺序分批串行处理，默认每批 10 篇，可用 `--batch-size` 调整到 1–50 篇。默认向 DSF 请求 `low` 推理，每篇输出研究动机、一句核心贡献、一个有据可查的机制、至多一个局限和一条逐字引句。证据不足时保留空值。每次返回后，逐篇校验结构、论文 ID 和默认 Schema 中的原文引句，把有效结果写入 SQLite。主批结束后，失败或遗漏的论文逐篇补跑一次，每次使用新会话。遇到限流、模型错配、缺少凭据或 Codex 无法启动时暂停。续跑复用同版本、内容、任务、Schema 和推理配置的结果，旧配置的记录可用 `history` 查询。

标准输出包含逐篇结果、调用编号、待处理论文和覆盖率。`attempts` 显示本次的会话编号、用量、耗时和校验状态，`history` 可查看 SQLite 中的历史调用。补跑后全部完成时退出码为 0，仍有待处理论文时为 1，输入或本地存储错误时为 2。默认数据库为 `data/batches.sqlite3`，可用 `--database` 指定。

Python 入口为 `scholarradar.batch.run_batch`，批量参数为 `batch_size`。用 `--task-file` 与 `--schema-file` 指定可信的任务和逐篇 Schema。自定义 Schema 的根为对象，定义需内联。`--timeout` 按会话计时，默认 600 秒。测试命令为 `python3 -m unittest discover -s tests -v`。

### 科研思想周期表

知识库的默认页按机制分组显示短名称和关联论文数。四个视图共享思想 ID：周期表、按领域和上下位浏览的知识树、可缩放拖动的局部关系图、问题检索。思想详情显示基础定义和应用条件，论文应用保留论文版本和原文页码。问题检索分别展示已有证据与待验证的迁移思路。

每日归纳从已核验的精读结果吸收应用。周归纳整理同义概念、分类和关系，月归纳寻找共同机制与跨领域假设。三个阶段共用 DSF 串行执行、SQLite 缓存和续跑。 [迁移与真实论文验收](experiments/t22/report.zh-CN.md)
