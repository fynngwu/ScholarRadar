# ScholarRadar 项目进度

**2026-12-09 · T01 完成**

采用本地单用户路线。先把 arXiv 发布批次、SQLite 和语义初筛跑通，再用受预算约束的本地 LLM 复评摘要，核验最有希望的论文。T01 交付调研和可执行计划。

## Scholar Inbox

Scholar Inbox 的 ACL 2025 系统论文公开了可独立实现的排序思路。它把论文标题和摘要编码成向量，再用每位用户的赞踩训练独立的逻辑回归，根据预测相关性给日刊或周刊的论文排序。官方发布了交互数据和读取脚本。本次查阅论文、产品资料及项目团队的公开 GitHub 仓库，未找到 Scholar Inbox 的服务、训练或论文评测源码。 [ACL 2025 论文](https://aclanthology.org/2025.acl-demo.30/) · [官方数据仓库](https://github.com/avg-dev/scholar_inbox_datasets) · [实验室公开仓库](https://github.com/orgs/autonomousvision/repositories?q=scholar)

### 表征与排序

- **论文表征**来自 `标题 [SEP] 摘要`。GTE-Large 生成 1024 维向量，作者为降低运行时间和内存开销，用 PCA 将向量压缩到 256 维。系统用 NGT 存储论文向量，支持近邻检索。论文还提到用 S2ORC 补全元数据、作者和引文，用 t-SNE 做 Scholar Maps。个性化逻辑回归的输入是论文文本向量。 [ACL 论文 §3.1、§3.3、§4.1](https://aclanthology.org/2025.acl-demo.30.pdf#page=5)
- **个人模型**采用逻辑回归。训练时给用户的点赞、点踩，以及随机抽取的 5,000 篇该用户未交互的论文分别赋权，优化加权二元交叉熵。`C` 控制逆正则化强度，`V` 调整显式踩评相对随机伪负例的重要性，`S` 调整负例总权重。附录在 256 维 GTE-Large 上采用 `C=0.1, V=0.8, S=5.0` 作为消融基准。论文将模型输出线性缩放到 `[-100,100]` 供界面展示。 [ACL 论文 §3.1.1](https://aclanthology.org/2025.acl-demo.30.pdf#page=3) · [ACL 论文附录 A.3](https://aclanthology.org/2025.acl-demo.30.pdf#page=10)
- **论文式 (1) 与同节展开式不一致**。式 (1) 写的是 `n_P*w_P = S*(n_N*w_N+n_R*w_R)`，按同节列出的权重代入，得到 `n_N*w_N+n_R*w_R = S*n_P*w_P`。展开式与附录里「增大 `S` 会加强负例影响」的实验描述一致。若复现，可采用展开式，注明这一推断，并核验每组权重总和。 [ACL 论文 §3.1.1](https://aclanthology.org/2025.acl-demo.30.pdf#page=3) · [ACL 论文附录 A.3.3](https://aclanthology.org/2025.acl-demo.30.pdf#page=11)

### 冷启动与反馈

- 2025 版**冷启动**先由用户选相关论文，可从本人或相关作者的成果、标题检索及 Scholar Maps 选种子。初步训练后，分层抽取靠近及高于决策边界的论文请用户赞、踩或跳过。每次提交评分后重训，再挑下一批。论文交代了采样方向，对分桶、配额和精确抽样规则没有交代。2026 年 V2 的作者公告另有研究主题和 Google Scholar 档案两种初始化入口。 [ACL 论文 §3.1.2](https://aclanthology.org/2025.acl-demo.30.pdf#page=4) · [团队产品博客](https://sites.google.com/view/avg-blog/scholar-inbox/) · [Andreas Geiger 的 V2 公告](https://www.linkedin.com/posts/andreas-geiger-658b24269_exciting-news-we-just-released-scholar-activity-7435247188516982784-3FNW)
- 用户通过**日刊中的拇指按钮**反馈论文与研究兴趣是否相关。团队对早期产品的说明称，结束冷启动迭代训练后改为每天重训一次，因此普通日刊里的新投票不会立即改变结果。官方 CSV 另外收录阅读、收藏、分享等隐式交互，论文的训练方案未把这些事件列为正负标签。 [ACL 论文 §3.1、§3.4](https://aclanthology.org/2025.acl-demo.30.pdf#page=5) · [团队产品博客](https://sites.google.com/view/avg-blog/scholar-inbox/) · [官方数据说明](https://github.com/avg-dev/scholar_inbox_datasets#recommendations)
- 表 2 中，GTE-Large 256 维在显式赞踩评估上的 balanced accuracy / AUC 为 `78.31 / 86.75`，高于 TF-IDF 10k 的 `75.74 / 84.41`。TF-IDF 10k 在对正样本做留一法、使用随机负例时的 nDCG 为 `88.67`，高于 GTE-Large 的 `85.83`，这个比较依赖随机负例，作者也观察到其中可能含用户本会喜欢的论文。1,233 人调查最常见的批评是 2025 版缺少显式拆分和切换多个研究兴趣。 [ACL 论文 §4.1–4.2、表 2](https://aclanthology.org/2025.acl-demo.30.pdf#page=5)

### 官方数据和代码范围

| 文件 | 官方 README 规模 | 字段与用途 |
| --- | --- | --- |
| `rated_papers.csv` | 约 77.4 万条显式反馈，论文摘要以约 80 万条概述 | `arxiv_id, user_id, rating, time`。匿名用户对论文的显式赞踩，可供个性化推荐离线实验。 |
| `implicit_interactions.csv` | 约 55.6 万条隐式交互 | `arxiv_id, user_id, time`。包括阅读、收藏和分享等，公开字段没有动作类型。 |
| `abstract_sentences.csv` | 2,538 条摘要句子标注 | `arxiv_id, abstract, start_idx, end_idx, label`。用于摘要高亮，标签为 `problem`、`task`、`idea`、`result`。 |

数据仓库中唯一的 Python 文件 `load_dataset.py` 通过 pandas 读 CSV 和打印样例及数据尺寸。仓库未附论文向量、PCA 参数、用户分类器、评测划分或脚本。交互表提供 ArXiv ID，离线实验需要关联论文元数据才能复现文本特征。仓库许可文件为 CC BY-NC-ND 4.0。 [ACL 论文摘要](https://aclanthology.org/2025.acl-demo.30/) · [数据说明](https://github.com/avg-dev/scholar_inbox_datasets) · [数据目录](https://github.com/avg-dev/scholar_inbox_datasets/tree/main/data) · [读取脚本](https://github.com/avg-dev/scholar_inbox_datasets/blob/main/load_dataset.py) · [许可文件](https://github.com/avg-dev/scholar_inbox_datasets/blob/main/LICENSE)

## 开源项目实查与复用决定

下表记录截至 2026-12-09 查到的默认分支末次提交。运行成本根据已核对的代码路径估计，尚未部署这些项目。

| 候选 | 源码、维护与许可 | 运行成本及复用结论 |
| --- | --- | --- |
| PaperFlow | MIT，2026-08-22。桌面 Web、SQLite、评分、反馈、兴趣漂移、精读和本地 Ollama 已进入源码。反馈与精读分别经多处工作流与用户画像逻辑，完整精读模块超过 5,000 行，本地嵌入与 PDF/OCR 有额外依赖。 | 本地配置可实现零 API 费用，但 CPU 上的吞吐和证据定位尚未测量。保留为功能和反馈设计参考。ScholarRadar 的本地单用户主线采用现成的轻量组件，保留自己对版本、证据定位和每日预算的控制。 [许可证](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/LICENSE) · [默认分支提交](https://github.com/OpenRaiser/PaperFlow/commit/4a835e737490785b3ce51025c85b630cd224318c) · [反馈](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/agents/feedback-agent/main.py) · [精读](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/agents/reading-agent/main.py) · [模型接口](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/paperflow/providers/llm.py) · [依赖](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/pyproject.toml) |
| Arxiv Sanity Lite | MIT，2022-02-14。定时脚本用 arXiv API 写入 SQLite。以标签论文为正例、其余为背景，训练平衡加权的 LinearSVC，特征来自标题和摘要的 TF-IDF。依赖固定在 Flask 2.0.2、numpy 1.21.4、scikit-learn 1.0.1 等历史版本。 | 纯 CPU、零 API 费，可用于低成本基线。用新版 scikit-learn 复现 TF-IDF 检索思路。LLM、显式负反馈与证据链由 ScholarRadar 实现。 [许可证](https://github.com/karpathy/arxiv-sanity-lite/blob/d7a303b410b0246fbd19087e37f1885f7ca8a9dc/LICENSE) · [默认分支提交](https://github.com/karpathy/arxiv-sanity-lite/commit/d7a303b410b0246fbd19087e37f1885f7ca8a9dc) · [初筛](https://github.com/karpathy/arxiv-sanity-lite/blob/d7a303b410b0246fbd19087e37f1885f7ca8a9dc/serve.py#L120-L157) · [特征](https://github.com/karpathy/arxiv-sanity-lite/blob/d7a303b410b0246fbd19087e37f1885f7ca8a9dc/compute.py) · [依赖](https://github.com/karpathy/arxiv-sanity-lite/blob/d7a303b410b0246fbd19087e37f1885f7ca8a9dc/requirements.txt) |
| AutoLLM/ArxivDigest | MIT，2023-07-13。把兴趣和多篇摘要打包交给 OpenAI 兼容度评分，定时邮件脚本依赖 OpenAI key，可选 SendGrid。 | LLM 开销随纳入评分的论文数增长。适合作为静态兴趣摘要重排的参照，其主流程缺少基于持久化反馈的学习和全文核验。 [许可证](https://github.com/AutoLLM/ArxivDigest/blob/0eadab73b5f89e211dbcdb7daa0d4eed824aa7e6/LICENSE) · [默认分支提交](https://github.com/AutoLLM/ArxivDigest/commit/0eadab73b5f89e211dbcdb7daa0d4eed824aa7e6) · [评分](https://github.com/AutoLLM/ArxivDigest/blob/0eadab73b5f89e211dbcdb7daa0d4eed824aa7e6/src/relevancy.py) · [定时流程](https://github.com/AutoLLM/ArxivDigest/blob/0eadab73b5f89e211dbcdb7daa0d4eed824aa7e6/src/action.py) |
| gregreen/arxiv_recommender | 2026-08-29。FastAPI、SQLite、定时任务、结构化总结及基于收藏的逻辑回归。已查默认分支目录树和 GitHub 许可字段，未找到明确的开源许可。 | 按上游配置，每篇先调用模型阅读 LaTeX，再调用向量模型，共两次远程请求。将它作为“先全文再召回”的成本对照，代码复用需明确授权。 [默认分支与目录](https://github.com/gregreen/arxiv_recommender/tree/e29abc09d1ae792eded5b5f12db51ad5250e787f) · [推荐代码](https://github.com/gregreen/arxiv_recommender/blob/e29abc09d1ae792eded5b5f12db51ad5250e787f/arxiv_lib/recommend.py) · [推理路径](https://github.com/gregreen/arxiv_recommender/blob/e29abc09d1ae792eded5b5f12db51ad5250e787f/README.md#how-it-works) |

**决定**　建立独立的薄应用。复用 FastEmbed、scikit-learn、SQLite、Poppler 和 llama.cpp 等成熟组件。优先用 PaperFlow 的本地部署、反馈闭环和精读流程做参照，用 Arxiv Sanity Lite 的 TF-IDF 思路做可解释基线。目前无第三方代码复制。后续引入具体源码时记录上游版本和许可。

## 本地开发环境

| 检查 | 实测 |
| --- | --- |
| 系统与计算 | Ubuntu 24.04.4 LTS，x86-64，Intel i7-13700HX，16 核 / 24 线程，AVX2。PCI 枚举发现 Intel UHD，当前执行环境未暴露 GPU 设备，按 CPU 设计。 |
| 资源 | 15 GiB 内存、检查时约 2.6 GiB 可用，交换空间约 14 GiB 在用，工作区所在分区约 135 GiB 可用。模型峰值和实际吞吐需重新测量。 |
| 工具 | 系统 Python 3.12.3、uv 0.13.7、Git 2.43.0、Poppler 24.02.0 可用。uv 默认缓存目录只读，改用临时可写缓存并指定系统 Python 后离线启动成功。SQLite 3.45.1 的 WAL 与版本 UPSERT 已用临时库验证。未检测到 Ollama 或 llama.cpp 可执行文件。 |
| 网络与调度 | 当前执行环境内 shell 对 `arxiv.org`、`export.arxiv.org`、`rss.arxiv.org` 的 DNS 解析失败。公开文档与 GitHub 源码另行查阅，实时采集待 T02 复测。检测到 cron 和 systemctl，本会话的 user bus 查询未成功，自动运行需要在目标 Ubuntu 用户会话中验证。 |
| Git | 外层工作区的 `.git` 是空的只读挂载，`ScholarRadar/` 内已初始化独立的本地 `main` 仓库。 |

## 技术路线

**采集与存储。** Python 3.12、uv、标准库 SQLite、HTTPX 和 XML 解析。用 arXiv RSS 识别发布批次及首次发布、交叉列出、修订。初始类别建议 `math.OC`、`cs.DS`、`cs.AI`、`cs.LG`、`cs.DC`、`cs.PF`、`cs.AR`、`cs.ET`，保持可配置。用无版本 ID 去重，保留各版本、分类及来源。 Atom 批量补精选论文的首次提交日期和可能存在的单位字段。来源中分开记下 RSS 发布日期、Atom 首次提交日期和本地入库时间。缺跑时先用 Atom 的重叠窗口补未见论文并标记来源，发布批次回补的准确率在 T02–T05 验证。串行请求、间隔至少 3 秒。启动建议为北京时间 14:00。重复发布、节假日和空日保留真实运行状态。 [RSS 规范](https://info.arxiv.org/help/rss_specifications.html) · [Atom 元数据](https://info.arxiv.org/help/api/user-manual.html) · [限流条款](https://info.arxiv.org/help/api/tou.html) · [发布时刻](https://info.arxiv.org/help/availability.html) · [类别](https://arxiv.org/category_taxonomy)

**低成本初筛。** 冷启动用可修改的英文兴趣描述向量，中文界面保留原始表述。初始重点是 TSP、CVRP、LKH、EAX、GPU 与异构搜索、AAD、LLM 算法发现、局部搜索和启发式。PCB 布局布线、高性能计算、数据结构、程序优化和数学优化作为次级兴趣。优先测试 FastEmbed 的 CPU ONNX 模型 BAAI/bge-small-en-v1.5，用标题和摘要嵌入并缓存。NumPy 按日计算相似度。记录最佳匹配兴趣及分数。初始预算允许 24 篇进摘要重排，其中最多 4 篇用于相邻领域探索，候选来自不同分类及题材，仍按迁移价值和证据质量筛选。 [FastEmbed 模型规格](https://qdrant.github.io/fastembed/examples/Supported_Models/) · [模型许可与训练说明](https://huggingface.co/BAAI/bge-small-en-v1.5)

**摘要评估。** Pydantic 校验结构化输出。评分维度为思想迁移 30%、科研相关 25%、创新性 20%、实验证据 15%、复现 10%，综合分 0–100，保存每项依据、权重与评分版本。摘要中自报的提升标记为作者声称，缺证据的维度保留为空。展示分按已给出的维度贡献求和，同时显示证据覆盖度。先试以 llama.cpp 提供本地兼容接口，用 Qwen3-4B Q4_K_M、非思考模式及单路推理，硬件余量或结果达不到验收时对比缩小批次和更小模型。模型接口可替换，云端接口默认禁用。 [llama.cpp 接口](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md#post-v1chatcompletions-openai-compatible-chat-completions-api) · [Qwen3-4B 权重](https://huggingface.co/Qwen/Qwen3-4B-GGUF/tree/main)

**全文核验和精选。** 默认每天核验最多 5 篇。从指定版本的 PDF 用 Poppler 取分页文字，全覆盖分块后逐段提取证据并汇总。结果卡保存 PDF 页码、表号或章节、可回查的片段，并标明主要结论检查范围。逐项检查基线强度、可复现实验设置、数据集、计算预算、泛化和作者披露的限制。对文字缺失、表格难以解析或预算内只覆盖部分内容的论文，显示实际覆盖与缺失项。仅证据达标的论文进入精选，合格不足 3 篇时展示实际数量。单位优先用 Atom，其次用论文署名页能核对的机构，缺失时显示未知。卡片输出题目、作者、机构、首次提交日期、arXiv 链接、分数、动机、核心贡献、实验证据与可信度、阅读理由，以及对具体研究的可迁移启发。 [arXiv 元数据字段](https://info.arxiv.org/help/api/user-manual.html)

**反馈学习。** 用 SQLite 记录评分、收藏、不感兴趣、文字评价和曝光。起步用兴趣向量与显式反馈的正负原型，数据足够后将 L2 逻辑回归作为挑战者，按时间切分比较后再启用。收藏是弱正信号，未操作的曝光保留为无标签。当前用户对时效、新颖性或证据的文字评价由本地模型生成可追溯的兴趣描述或权重调整建议，可查看、接受、撤销。评分权重支持手动编辑。自动学习权重需要足够标注并通过时间留出验证。用反馈时间与可调衰减追踪偏好变化，保留模型、权重和画像版本。

**本地运行。** Flask + Jinja + 原生 CSS 提供单用户 Web UI，绑定回环。页面重点是今日精选、所有候选及分数、历史、反馈、更新与状态，采用独立视觉设计。CLI 与界面按钮共用同一每日任务，数据库记录执行状态、文献版本、分析缓存和推荐快照。互斥、可重试、幂等写入，失败后保留最近一次成功结果。部署优先测试 `systemd --user` timer 的持久补跑，备选 cron 调同一 CLI。首版以启动入口和可验证运行记录为验收。 [systemd timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html)

## 预算与效果验收

| 项目 | 初始预算或验收方式 |
| --- | --- |
| 外部模型费用 | 本地默认 0 元 API 费。输入、输出令牌与每次调用都计数，日上限后保存进度。任何付费服务的额度和数据传输在启用前单独确认。 |
| 一次性下载与磁盘 | FastEmbed 模型约 67 MB，Qwen3-4B Q4_K_M 约 2.5 GB。模型、运行库和缓存预留 5–8 GB。按 300 篇/批次、22 批次/月估算，384 维 float32 向量约 10 MB/月。若每天 5 篇 PDF、平均 1–5 MB，则另增约 0.11–0.55 GB/月。数据库、证据及日志另计，PDF 缓存先按 30 天上限估算。 [FastEmbed 模型规格](https://qdrant.github.io/fastembed/examples/Supported_Models/) · [GGUF 大小](https://huggingface.co/Qwen/Qwen3-4B-GGUF/tree/main) |
| 令牌与时长 | 预算参考为 24 篇摘要各 1,200 输入 / 300 输出，5 篇全文各 3 个分块加一次汇总，共约 9.1 万输入、1.55 万输出令牌/批次（按每个分块 3,500 / 350、汇总 2,000 / 600 估算）。假设 CPU 输入 50–200 t/s、输出 8–25 t/s，规划约 20–70 分钟/批次。以上是估算，实测记录采集、嵌入、吞吐、进程常驻内存峰值和交换压力。单路推理暂按额外 3–5 GiB 可用内存规划。 |
| 电量 | 假设批处理期间机器额外功耗 40–100 W，22 批次/月约 0.3–2.6 kWh/月，不含待机，电费以本地电价相乘。功耗和耗时均待验证。 |
| 推荐质量 | 从 3 个以上真实发布日取样，冻结候选池和标签时间。盲评 TF-IDF、语义初筛、加摘要复评，以及加全文核验的前五并集，比较 Precision@5、nDCG@5，记录实用的跨领域命中和遗漏。评估时再随机抽查未进入前五并集的候选，寻找共同遗漏。挑选默认管线时，要求相对低成本基线的日均 nDCG@5 提升，并检查 Precision@5 及证据审计结果。另抽查至少 10 条全文结论，逐条核对出处、数据集、基线和预算。任何编造或错引都先排除出精选。反馈学习用时间留出，报告样本覆盖和逐日指标，积累足够样本后再扩大部署。 |

## 开发任务与验收

每项以约 15 分钟的可验证交付为单位。依赖列给出最先需要的产物。现场网络、模型下载、人工标注或后台评测的等待时间单列。完成后更新本表并独立提交，T01 为本次初始提交。当前仅完成 T01。

| 任务 | 依赖 | 目标与可验证成果 |
| --- | --- | --- |
| T01 调研与建库 | — | 核验推荐机制、开源项目、本地环境、技术路线和成本，提交本进度文档及仓库入口。 |
| T02 真实源取样 | T01 | 只读探测一个 RSS 分类与一个 Atom 批量请求，保存可复现命令、响应字段和实际发布批次。DNS 仍受限时保留明确失败状态及可重放样本来源。 |
| T03 采集解析 | T02 | 解析一个真实 RSS 样本和一个 Atom 样本，测试缺字段、交叉分类、修订以及现代与旧式 ID。 |
| T04 元数据持久化 | T03 | CLI 将样本写入 SQLite。同一批次重跑、交叉列出、乱序旧版本均只产生一个论文身份，首次提交及版本可查询。 |
| T05 发布日与补跑 | T04 | 用两批带重叠条目的样本判定当天新增、修订及空日。模拟中断后可回补未见 ID，并明确显示补录来源。 |
| T06 偏好基线 | T04 | 将初始兴趣、权重保存到可编辑配置。在同一批次用新版 scikit-learn 产出可复现的 TF-IDF Top 5。 |
| T07 CPU 嵌入 | T06 | 用真实标题和摘要向量化，重复运行命中缓存。记录 384 维断言、耗时和峰值内存。 |
| T08 语义初筛与探索 | T07 | 输出至多 24 个候选，展示分数和匹配兴趣。测试探索名额、去重、候选不足和已拒绝论文。 |
| T09 模型性能取样 | T07 | 对固定长度提示实测本地模型的内存、输入/输出吞吐和 JSON 输出。保存 1 篇真实摘要的结果及所用版本。 |
| T10 摘要重排 | T08、T09 | 用固定摘要样本产生五维分数、出处和不确定项。对无效 JSON、超预算、模型不可用验证可降级浏览。 |
| T11 PDF 分页提取 | T04 | 下载或导入版本固定的真实 PDF，逐页提取，检查页码可回查。测试坏文件、缺页或不可读。 |
| T12 全文证据和精选 | T10、T11 | 核对一篇真实论文的贡献、结果和局限，保存证据定位和覆盖状态。用完整/部分核验样本检查入围、机构与最终卡片字段。 |
| T13 推荐快照 | T12 | 写入日期、版本、分数、权重和推荐快照。测试重复运行、失败及改权重后既有历史可重放。 |
| T14 阅读页面 | T13 | 浏览器检查今日精选、其他候选及历史三条路径。点开一条真实全文证据，跳到原文页。 |
| T15 反馈记录 | T14 | 通过 UI 提交 1–5 分、收藏、不感兴趣和文字评价。重启后可查询，修改和撤销有记录。 |
| T16 反馈驱动排序 | T08、T15 | 在时间有序的反馈样本中验证正负反馈改变候选次序，记录启用逻辑回归的证据条件及少样本退回行为。 |
| T17 文本反馈与权重 | T10、T15 | 用一条关于公平预算的评价生成可接受或撤销的画像/权重建议。验证历史结果绑定旧权重。 |
| T18 手动更新与状态 | T13、T14 | 界面按钮与 CLI 调同一任务。模拟双击、请求失败和恢复，验证互斥、重试与状态可见。 |
| T19 Ubuntu 每日运行 | T18 | 验证用户级 timer 或 cron 调用 CLI，记录下一次运行、历史状态和停机后的补跑行为。 |
| T20 效果回放 | T12、T16 | 生成 3 个真实发布日的盲评清单与四组指标，包含遗漏、证据核对和探索命中。人工标注与推理可跨时段完成。 |

## 尚未解决的问题

- T02 验证目标 Ubuntu 会话里的 DNS、实时 RSS/Atom 获取、缺跑补录和 PDF 可达性。沙箱连接结果只代表本次执行环境。
- T07、T09 实测 CPU 嵌入、模型吞吐和 RAM 上限。当前可用内存低于 4B 路线预留，测试较小模型和更小批次，并检查证据抽取质量。
- T11、T12 检查 arXiv PDF 中双栏、稀疏表格、附录和机构解析的覆盖率。精读需要审核出处与数字，尤其是强基线和预算对比。
- T16、T20 需要真实的个人正负反馈和阅读判断，才能判断学习与探索是否改善排序。
