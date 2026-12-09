# ScholarRadar 项目进度

**2026-12-09 · T04 串行实验完成**

ScholarRadar 每天产出个性化论文推荐和科研思想增量报告。生成式推理通过已登录的 Codex 使用 GPT-6 Luna，SQLite 保存论文、偏好和可追溯的思想修订。

## 长期核心理念

**Intelligence is compression.**

ScholarRadar 的长期目标是构建一个能够持续压缩、重组和统一科研思想的知识体系。论文摘要是观察材料，知识库应解释为什么不同方法可以共享一个原理，以及这种归纳在哪些条件下成立。

知识库应支持思想的发现、改进、组合、迁移、修正和统一。抽象原本独立的思想时，保留原理的解释能力、适用条件、关键差异、反例和原始证据。未来，AI 可以定期重新审视全库，发现冗余思想并提出合并、拆分和重构建议。每次修改须留下前后版本和证据，支持追溯、复查与撤销。全库重审和重构属于后续能力。

## T03 批次调用模块

可复用入口为 `scholarradar.batch.run_batch`，命令行用法见 [README](README.md#批次调用)。调用锁定 `gpt-6-luna` 和 ChatGPT 登录，可信任务通过 Codex 的 `developer_instructions` 注入，论文和固定参考证据经 stdin JSON 作为不可信数据传入。禁用命令执行、Code Mode 宿主、搜索、浏览器、插件、连接器和子 Agent 等能力，在临时目录运行并采用只读沙箱。若日志出现工具或其他未预期条目，则整次模型输出不进入结果表。禁用 Code Mode 宿主时出现的已知启动通知单独记录。 [Codex 非交互式调用](https://learn.chatgpt.com/docs/non-interactive-mode) · [配置与功能开关](https://learn.chatgpt.com/docs/config-file/config-basic)

调用记录保存请求论文与输入指纹、配置、用量、耗时、覆盖、限额状态和错误代码。只接受当前请求中恰好出现一次、通过逐篇 Schema 的论文结果。默认 Schema 的原文引句还须在对应论文输入中出现。合格条目和结束记录在 SQLite 中一次提交，缺失或无效的论文继续待处理。重跑只发送同任务、版本、内容和参考上下文下尚未完成的条目。多篇比较可显式传入固定参考证据，续跑保留它并用其指纹区分缓存。若进程在提交前中断，下次运行会标记旧尝试，并重试未提交条目。调用结果中的 `not_reported` 表示当次未收到限额信息，订阅剩余额度未作估算。事件未提供返回模型标识时只记录请求模型，遇到可识别的模型错配则拒收。一个数据库串行运行，CLI 的工具开关适配当前 T02 已验证的版本。

验收用 13 个离线用例覆盖逐篇校验、缺失补跑、错配、限额、超时、中断、配置变动、认证和论文数据隔离。用现有 ChatGPT 登录对一条夹带无害指令的合成摘要进行单篇冒烟，最终覆盖 **1/1**，两条引句均核对为原文。调用耗时 **14.395 秒**，输入 **9,569**、缓存输入 **0**、输出 **179** Token。相同输入复跑新增 Codex 调用 **0**。调试中区分了禁用工具宿主的启动通知，另有一次非逐字引句被拒收。冒烟验证覆盖该样例，证据可靠性和陌生论文理解质量仍由 T04 评估。

## T04 实验设计

冻结同一组至少 50 篇真实论文和人工核对的证据，按实际每批 10、25、50 篇划分，确保各档总输入论文一致。方法对照组内的证据保持共同可见，让机制判断可以按相同题目比较。准备跨领域同机制、同领域异机制、可组合及证据不足的案例。固定 Luna、推理档、Prompt、Schema 和超时，先串行；每档用独立状态库，区分模型侧缓存与本地断点复用。用 `--context-file` 冻结跨论文对照证据，重试时沿用。需要时用相同条件再测双路。

| 指标 | 计量方法 |
| --- | --- |
| 吞吐与成本 | 记录总用时、每分钟有效完成篇数、输入/输出/缓存 Token、重试、限额及每篇有效结果的用量。 |
| 论文覆盖 | 以全部请求论文为分母，计量首轮与恢复后有效覆盖率，并列出漏项、重复 ID、错 ID 及 Schema 不合格。 |
| 理解质量 | 盲评研究问题、方法动作、适用条件与主要局限，分别统计正确、部分正确和错误。缺失单列并纳入覆盖。 |
| 思想归纳准确性 | 在共同证据上核对共享机制、不同机制、组合及证据不足，同时记录误合并、漏匹配、关键差异遗失。 |
| 证据可靠性 | 核对引文位置是否真实，以及原文是否支持对应结论。报告错引、无证据断言和误将摘要声明当作已验证结果的比例。 |

公布各档吞吐、成本和质量的差异，再选择默认批量及并发。若大批量出现更多漏项、误归纳或不可靠引用，优先保留质量达标的批量。本轮以串行核心对照为主。

## T04 串行实验结果

2026-12-09，使用 Codex CLI 0.174.0-alpha.17 的现有 ChatGPT 登录，显式请求 GPT-6 Luna、`low` 推理。核心对照在同一顺序的 50 篇论文上比较 10、25、50 篇/批。语料从 arXiv 2026 年 11 月分层取样，涵盖算法、统计方法、天文仪器、计量经济和信号处理五个抽样组。四篇预设机制对照占用算法组四个位置，其他论文按学科交织排布。所有档位固定提示、输出 Schema、参考上下文和 220 秒单次超时，各用独立的本地状态库和调用记录。输入以摘要为主，两篇机制对照另附 T02 已核对的方法摘述。 [版本与指纹](experiments/t04/manifest.json) · [提示与复跑](experiments/t04/README.md)

| 每批篇数 | 调用 | 有效行 / 请求 | 引文逐字可定位 / 有效行 | 秒 | 有效篇/分 | 输入 Token | 其中缓存输入 | 输出 Token | 总 Token/有效篇 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 5 | 50/50 | 49/50 | 185.44 | 16.18 | 64,966 | 18,432 | 7,160 | 1,442.5 |
| 25 | 2 | 50/50 | 47/50 | 138.88 | 21.60 | 34,577 | 0 | 6,656 | 824.7 |
| 50 | 1 | 50/50 | 48/50 | 126.21 | 23.77 | 24,448 | 0 | 6,372 | 616.4 |

有效行通过 T03 逐篇 Schema，引用匹配另行计算。同步处理，首轮无失败、漏行、重复 ID 或重试。CLI 未报告订阅余量。50 篇档相比 10 和 25 篇分别少用 57.3% 和 25.3% 的总 Token。即使将 10 篇档已命中的 18,432 个缓存输入 Token 从比较中扣除，50 篇档的输入加输出仍低 42.6%。缓存是模型侧报告字段，实际订阅额度扣减无法由此换算。

100 篇档用同一语料的前 50 篇加 50 篇同法抽取的论文做单次容量探测。实测 220.16 秒，结构覆盖 0/100。调用触及 220 秒超时，未提交逐篇结果，CLI 也未回报最终 Token 用量。该探测的总输入量与前三档不同，因此仅用于观察容量，三档的同论文串行盲评使用前 50 篇。

### 理解与迁移

评分先冻结九篇样本和标准，再按逐篇随机代号遮蔽档位。用户人工核对了两篇的关键原文要点。其余参考点及全部 27 条输出由 Codex 逐条对照原文评分，评分写入后才揭示批量。表中“完整”均指 2 分。引文对关键动作的支持要求高于逐字命中，小样本仅用于判断本次对照。 [评分标准及来源](experiments/t04/rubric.md) · [评分记录](experiments/t04/blind-scores.tsv) · [解盲映射](experiments/t04/blind-key.json)

| 每批篇数 | 问题完整 | 关键机制完整 | 条件完整 | 引证直接支持 | 对照关系及依据完整 | 跨领域迁移正例检出 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 9/9 | 7/9 | 6/9 | 3/9 | 2/4 | 2/4 |
| 25 | 9/9 | 6/9 | 8/9 | 3/9 | 2/4 | 3/4 |
| 50 | 8/9 | 8/9 | 6/9 | 3/9 | 3/4 | 3/4 |

三档的关键机制评分均无 0。机制部分遗漏依次为 2、3、1 条。全量有六条引证未逐字命中，涉及改写、漏词、大小写或 TeX 标记变化。盲评中还标出 25 篇档一处未被输入支持的机制细化，把 BOHB 的随机采样路径写成特定回退行为。该样本未出现随批量上升而加剧的关键思想或迁移漏检。各档只有一次固定顺序回放，且盲评子集较小，无法据此确定批量本身对质量的影响。

- **成功。** 25 与 50 篇档都保留了 FiDeR 用同设置处理后点源的响应来匹配原观测 PSF，并把操作迁移到显微成像。10 篇档概括了重卷积与点源校准，却漏掉同设置响应的测量，也未把重卷积带到显微方案。三档都保留了预后评分用于选或加权对照、观测结果用于估计效应的分工，并给出外领域应用。 [FiDeR](https://arxiv.org/abs/2611.01657v1) · [预后评分论文](https://arxiv.org/abs/2611.02061v1)
- **漏判。** 统计论文的关键是把稀疏约束放在潜变量的逆谱上。存在空间 nugget 时，边际逆协方差仍可稠密。三档都淡化了这一区分，迁移停留在与原环境数据演示接近的场景，没给出将潜在谱依赖与地点噪声区分的具体外领域方案。四个对照题中，三档还都将 Hyperband 与固定预算最佳臂识别的共同阶段淘汰机制写成了“组合”或“不同”。 [潜在谱图模型](https://arxiv.org/abs/2611.00467v1) · [Hyperband 方法](https://arxiv.org/html/1603.06560v4#S3) · [固定预算最佳臂方法](https://proceedings.mlr.press/v28/karnin13.pdf#page=6)
- **引证失败。** 50 篇档正确写出 irace 的随机变体保留最佳幸存者，也正确判断缺少 Hyperband 等预算实验，但所给引句省掉了原句中指定选取对象的词。这个条目通过结构校验，未通过逐字引证。25 篇档的高斯过程论文把对照结论写进迁移字段，两个指标因此同时失分。 [irace](https://arxiv.org/abs/2203.09227v3) · [贝叶斯优化](https://arxiv.org/abs/1206.2944v2)

### 推荐批量

- **摘要粗读用 50 篇/批。** 每日 500 篇从 10 个串行批开始。按本次调用耗时和 Token 线性外推，粗读约 21 分钟、30.82 万 Token。25 篇档约 23.1 分钟、41.23 万 Token，10 篇档约 30.9 分钟、72.13 万 Token，其中缓存输入约 18.43 万。外推仅包含结构化粗读。
- **方法精读从每批 5–10 篇起步。** 优先处理原文定位失败、机制或适用条件含糊、跨领域候选和各领域抽查样本。保留原方法段和章节位置，核对动作、判定信号、必要条件和有反例意义的局限。T04 的方法摘述只覆盖两篇，精读批量是待验证的起始配置。
- **思想归纳按机制候选组成 3–5 篇的证据组。** 由本地检索形成短候选列表，模型比较操作、条件和边界，保留失配、反例与证据不足。需要人工复核时优先用已定位的方法证据，并写出迁移适用条件和可证伪的检验。T02 已试过五篇证据组，本轮只验证了固定参考题。

并发测试未执行。T05 尚未启动。

## T02 调用实测

安装的 Codex CLI 为 `0.174.0-alpha.17`。官方 App Server 的 `model/list` 返回可见的 `gpt-6-luna`（GPT-6-Luna）及 `gpt-5.6-luna`（GPT-5.6-Luna）。实验显式选择前者并使用 `low` 推理。去除 `OPENAI_API_KEY` 和 `CODEX_API_KEY` 后，`codex login status` 返回 `Logged in using ChatGPT`。配额查询成功，检查时未达到限额。本次没有使用额外付费 API，CLI 的令牌统计无法换算为订阅额度扣减。 [非交互式调用](https://learn.chatgpt.com/docs/non-interactive-mode) · [鉴权](https://learn.chatgpt.com/docs/auth) · [App Server](https://learn.chatgpt.com/docs/app-server#list-models-model-list)

在 Ubuntu 用户会话中用下列命令复跑。若 ChatGPT 直连失败，在该终端的环境中配置与本机一致的 `HTTPS_PROXY` / `HTTP_PROXY`。测试从独立实验目录运行，正文经 stdin 传入。批次记录包含实际 Prompt、Schema、论文版本与规范化摘要的 SHA-256、方法摘述和两轮原始结构化结果。可从记录导出 `schema` 并从来源重新获取摘要。本次以官网 PDF/HTML 方法段的核对摘述作为第二轮输入。 [T02 实验记录](experiments/t02.json)

```bash
env -u OPENAI_API_KEY -u CODEX_API_KEY codex exec \
  --ignore-user-config --ephemeral --sandbox read-only --skip-git-repo-check \
  -m gpt-6-luna -c 'model_provider="openai"' -c 'approval_policy="never"' \
  -c 'model_reasoning_effort="low"' -c 'web_search="disabled"' \
  --json --output-schema schema.json -o result.json - < batch.txt > events.jsonl
```

| 调用 | 数量 | 墙钟耗时 | 输入令牌 | 输出令牌 | CLI 峰值常驻内存 |
| --- | --- | --- | --- | --- | --- |
| 结构化冒烟 | 1 次 | 11.60 秒 | 14,995 | 21 | 166 MiB |
| 摘要对照 | 5 篇 | 56.13 秒 | 16,963 | 2,320 | 174 MiB |
| 加方法证据 | 同 5 篇，另加 3 段 | 64.66 秒 | 17,375 | 2,958 | 172 MiB |

串行执行的三次成功调用均通过本地 JSON Schema 校验，日志未出现模型工具调用。两轮论文实验合计 34,338 输入 / 5,278 输出令牌，约 121 秒，缓存命中均为 0。冒烟测试只有一条短指令仍记录近 15,000 输入令牌，说明批量评估应优先测单次调用开销以及每篇有效吞吐。上述内存是调用端测量。

受限沙箱中 CLI 初始化遇到只读文件系统并在 0.28 秒内退出。经允许在主机运行后，ChatGPT 直连仍在 55 秒超时。仅为实验进程加载 Ubuntu 已配置的代理后成功，实验未修改系统代理或登录配置。

## T02 跨论文思想实验

选取五篇真实论文，第一轮输入完整标题和摘要，第二轮在相同输入上补三段已查原文的方法摘述。每轮独立调用，只传同一分析指令与相应材料。论文涉及随机老虎机的最佳臂识别、机器学习超参数优化，以及 TSP、QAP、SAT 的求解器配置。对四组关系分别核对方法、差异及输出引用。 [A：Sequential Halving](https://proceedings.mlr.press/v28/karnin13.html) · [B：Hyperband](https://arxiv.org/abs/1603.06560v4) · [C：GP 贝叶斯优化](https://arxiv.org/abs/1206.2944v2) · [D：BOHB](https://proceedings.mlr.press/v80/falkner18a.html) · [E：irace 非精英选择](https://arxiv.org/abs/2203.09227v3)

| 对照 | 摘要轮实际输出 | 方法轮实际输出及核对 |
| --- | --- | --- |
| A / B | 证据不足，A 摘要未给排序和淘汰动作。 | 识别出「按阶段结果淘汰候选并集中后续资源」的共同原理。保留 A 的固定随机臂、经验均值、约半数留存，以及 B 的随机采样配置、验证表现、不同资源档及约 `1/η` 留存。模型将共同抽象标为暂定，直接传承未被建立。 [A §4、算法 2](https://proceedings.mlr.press/v28/karnin13.pdf#page=6) · [B §3.1–3.2](https://arxiv.org/html/1603.06560v4#S3) |
| B / C | 同领域、不同机制。 | 保留按验证表现逐轮调配预算与用 GP 后验选择下一次试验的区别，也保留了两者可组合的可能。 [B §3](https://arxiv.org/html/1603.06560v4#S3) · [C 摘要](https://arxiv.org/abs/1206.2944v2) |
| B / D | 识别贝叶斯优化与老虎机方法的组合，未确认 D 具体复用 B 的调度。 | 确认 D 保留 B 的预算安排和逐轮淘汰，并用 TPE 启发的多变量核密度估计引导新配置选择。原输出改标「实质改进」，方法只证实新增组件及继承关系，实际收益仍需比较实验。 [D §4.1 与算法 2](https://proceedings.mlr.press/v80/falkner18a/falkner18a.pdf#page=4) |
| B / E | 区分评估期早停与竞赛结束后的精英选择。 | 仍判不同机制。该标签适用于 E 论文改动的环节，不能概括两个完整算法。irace 原有的统计检验淘汰也属于分阶段筛选，淘汰依据与 Hyperband 的固定保留比例有别。 [B §3](https://arxiv.org/html/1603.06560v4#S3) · [E §3–5](https://arxiv.org/html/2203.09227v3#S3) |

**归纳示例。** 先在相同阶段资源下比较候选，再按指标保留子集，把下一阶段预算集中于存活者。这个原理来自模型的方法轮输出。迁移条件是早期指标对最终目标有一定预测力。可证伪的情形是 TSP 求解器配置在短预算与长预算下的排名反转。可使用相同总预算、同一组初始配置和重复种子对照，比较早期误淘汰率和最终解差。这个迁移设想尚待实验。

**已观察到的失误。** 单选标签使 BOHB 在两轮分别被标作「组合」和「改进」，也掩盖了 irace 与 Hyperband 在某个组件上的相近性。后续将关系绑定到具体机制并允许多条关系，改进幅度另存实验出处。方法轮把「保留最佳者」写成两种 irace 变体的统一前提，但只引用 E 的摘要。事后复查 §5.1 算法 2 才确认熵变体也保留最佳者。§5.2 还给出限制，熵变体在 ACOQAP 上没有取得显著优势，随机变体表现下降。正式入库要逐一绑定变体条件和分实验结果。实验样本为人工挑选的一组近邻问题，第二轮只补方法摘述，广域发现率和独立全文阅读表现仍待检验。 [E §5.1–5.2](https://arxiv.org/html/2203.09227v3#S5.SS1)

## 当前技术路线

**论文采集和批读。** 保留 Python 3.12、uv、SQLite、arXiv RSS/Atom 和版本去重。初始类别为 `math.OC`、`cs.DS`、`cs.AI`、`cs.LG`、`cs.DC`、`cs.PF`、`cs.AR`、`cs.ET`，可配置。Luna 批量评价采集范围内每篇新论文的标题和摘要，保存分数、理由和证据层级。TF-IDF 和本地向量用于批次排序、跨领域采样与思想候选检索。达到运行预算时，把尚未读完的论文持久化为待处理，报告显示覆盖率。值得读或可能带来新知识的候选进入第二轮，读取相关方法段、附录或全文。详评记录实际覆盖。保留可编辑的初始兴趣。重点是 TSP、CVRP、LKH、EAX、异构与并行搜索、AAD、LLM 算法发现、启发式与局部搜索。保留 PCB 布局布线、高性能计算、数据结构、程序优化、数学优化和跨领域迁移。五维基础权重为思想迁移 30%、科研相关 25%、方法创新 20%、实验证据 15%、复现 10%。 [RSS 规范](https://info.arxiv.org/help/rss_specifications.html) · [Atom 元数据](https://info.arxiv.org/help/api/user-manual.html)

**模型和预算。** Python 先以子进程运行官方 Codex CLI，传入批次文本和 JSON Schema。绑定当前 ChatGPT 登录，生产运行前检查认证和额度，单独计量每批篇数、输入、缓存、输出令牌、耗时、进程内存、失败和限额。用已验证的 Luna 标识，重启后重复使用相同任务键与缓存。令牌/调用及并发上限由实测给出，预算用完暂停，恢复后从已保存的未完成批次继续。按 10、25、50 篇比较覆盖率和 Schema 通过率，再测试是否值得从单路提高到双路。保存模板、输入指纹、模型及评分版本。Codex SDK 等需要更细粒度会话能力时再评估。 [Codex 鉴权](https://learn.chatgpt.com/docs/auth) · [非交互式调用](https://learn.chatgpt.com/docs/non-interactive-mode) · [Codex SDK](https://learn.chatgpt.com/docs/codex-sdk)

**思想归纳。** 以方法的操作、决策信号和约束来建立原理。初读提出一个或多个机制。检索已有思想时，把词法和语义召回的候选送给 Luna，按有据可查的机制判为实例、改进、组合、独立思想、修正证据或待核实。摘要结论可形成待核实建议。正式入库前要求方法证据能回查，精确比较关键条件、区分理论与实证范围。允许一篇论文有多个链接，允许同一思想家族有多个机制变体。模型建议不覆盖既有记录。只有证据充分的变更才写入生效版本，模糊、重叠或冲突记录保留为待复核。

**本地思想库设计。** SQLite 保留稳定标识和追加式版本。全文/PDF 在本地文件缓存按 arXiv ID 和版本寻址，正文证据保留版本、页码或章节、片段及摘要来源。先用 SQLite FTS5，待真实回放显示遗漏时再加入本地 Embedding 召回。字段与写入边界如下。

| 记录 | 内容 |
| --- | --- |
| 思想及版本 | 稳定思想 ID，问题、抽象原理、实际机制、可选公式/伪代码、成立条件、限制、反例、迁移假设，保留版本号和修改原因。 |
| 论文及证据 | 论文 ID/版本、链接和来源。证据含页码或章节、可定位片段、核验状态。记录由哪个阶段和哪份原文得到。 |
| 论文与思想的联系 | 多对多。每个联系记录对应的机制变体、具体实现和改进、证据、置信与待核实项。分类覆盖新实例、改进、组合、新原理及修正证据。 |
| 思想间关系 | 带方向的特化、组合、演化等关系，记录证据和生效版本。唯一性的判断在方法证据层完成。 |
| 变更记录 | 追加保存建议、应用或撤销，以及发起批次、理由、前后版本。以单事务写新版本及关系生效状态。合并留被合并 ID 的跳转，拆分生成新 ID 并记录来源，旧版链接和推荐快照可查询。 |

**每日双报告。** 推荐报告精选 3–5 篇，达标不足时显示实际数量。浏览所有候选及评分理由、覆盖阶段和选择依据。精选卡片显示 0–100 分、题名、作者、已核实机构、首次提交日期、arXiv 链接、动机、贡献、实验可信度、阅读理由和迁移启发。将边际信息增益作为独立分项试验，用同一日初读前的知识库版本比较新机制、实质改进、反例和可迁移性。已有思想的新应用仍可能因验证新条件获得加分。同日评分保存知识库版本与理由以便回放。思想报告按实际生效变更展示新思想、归入同一思想的新实例、修正和迁移线索，并显示哪些只是待核实。无实质增量的批次允许空报告。复用 T01 的反馈、运行状态、历史及原文核验设计，先用 CLI 输出验证，再开发本地页面。

## 开发任务与验收

每项按约 15 分钟的工作量切分。网络等待、模型推理、大批次运行和人工标注另计。每项验收后独立提交并更新本表。T01–T04 已完成。

| 任务 | 依赖 | 目标与可验证成果 |
| --- | --- | --- |
| T01 调研与建库 | — | 已提交调研、硬件检查、开源评估和 Git 初始仓库。 |
| T02 Luna 与思想归纳 | T01 | 实测 ChatGPT 登录下的模型清单与结构化 CLI，两轮真实论文证据试验、记录实际开销和失败，修订路线。 |
| T03 批次 CLI 最小封装 | T02 | 已交付 Python 和 CLI 调用、逐篇 Schema 校验、用量与覆盖记录、失败和断点续跑。 |
| T04 吞吐和额度取样 | T03 | 已完成 10/25/50 篇串行和盲评，推荐粗读 50 篇。并发未执行。 |
| T05 实时 arXiv 源 | T02 | 本机取得实际 RSS/Atom，录制最小样本证明版本、分类、首次提交及发布批次的区别。 |
| T06 版本入库与回补 | T05 | 重放重复批次、交叉列出和旧版本，SQLite 中一个论文身份按版本可查，漏跑标记可追溯。 |
| T07 兴趣与基线 | T06 | 保存初始兴趣和五维权重。TF-IDF 产出可复现的基线 Top 5，测试探索样本纳入。 |
| T08 摘要批评估 | T03、T06、T07 | 一批论文逐篇产生评分、理由、机制候选与覆盖状态，断点恢复消除重复或漏行。 |
| T09 方法及全文证据 | T08 | 逐页提取真实 PDF 方法段、实验表或局限，锁定版本和精确出处。失败返回无法核实或证据不足。 |
| T10 思想与证据表 | T09 | 在 SQLite 中创建思想、版本、证据与多对多联系。重放一篇论文对应两个思想的样例。 |
| T11 思想检索与判断 | T10 | 用 FTS5 召回候选，Luna 比较后产生有证据的变更建议。在跨领域同机制和同领域异机制样例均测试。 |
| T12 修订、合并与拆分 | T11 | 样例完成一次修订、合并、拆分和撤销，能查看变更前后并回查旧版论文证据。 |
| T13 论文推荐与边际增益 | T08、T11 | 给一批已有思想和新增证据的论文打分，看到增益依据及可复现排名；合格不足时报告实际数量。 |
| T14 思想增量报告 | T12 | 用同一批次生成变更报告，测试重复输入和无实质变化的空报告。 |
| T15 反馈学习 | T13 | 持久化评分、收藏、不感兴趣与文字评价，验证可编辑画像会改变后续排序，历史分数可重放。 |
| T16 日跑和恢复 | T13、T14 | 实测手动及定时调用、额度耗尽、代理不可达、停机补跑和运行日志。 |
| T17 回放验收 | T15、T16 | 至少 3 个真实发布日比较 TF-IDF、Luna 摘要和证据版排名。人工审查误合并、漏匹配、反例和证据归因。 |
| T18 本地界面 | T17 | 本地 Web 可访问今日精选、全部候选、思想增量、历史和反馈。 |

## 尚未解决的问题

- 当前五篇是有意选出的可人工核验样本，不能据此推断陌生领域效果或每天数百篇的吞吐、订阅预算。下阶段先测真实批量，并对随机样本报告漏判。
- T02 经授权的主机进程可以读取公开的 arXiv 和 PMLR 页面。实时 RSS/Atom 的发布批次、补跑及 PDF 抽取尚未验证。
- 本机 ChatGPT 直连超时，当前验证依赖用户会话的代理。定时进程需验证能读取正确网络配置、保有登录并在额度用尽时暂停。
- 思想关联中的证据和层次粒度仍需通过真实新论文回放验证。优先跟踪误合并、方法条件遗失和有反例但未修订的情况。

## T01 调研

Scholar Inbox 的 ACL 2025 系统论文公开了可独立实现的排序思路。它把论文标题和摘要编码成向量，再用每位用户的赞踩训练独立的逻辑回归，根据预测相关性给日刊或周刊的论文排序。官方发布了交互数据和读取脚本。本次查阅论文、产品资料及项目团队的公开 GitHub 仓库，未找到 Scholar Inbox 的服务、训练或论文评测源码。 [ACL 2025 论文](https://aclanthology.org/2025.acl-demo.30/) · [官方数据仓库](https://github.com/avg-dev/scholar_inbox_datasets) · [实验室公开仓库](https://github.com/orgs/autonomousvision/repositories?q=scholar)

### Scholar Inbox 表征与排序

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

### 开源项目实查与复用决定

下表记录截至 2026-12-09 查到的默认分支末次提交。运行成本根据已核对的代码路径估计，尚未部署这些项目。

| 候选 | 源码、维护与许可 | 运行成本及复用结论 |
| --- | --- | --- |
| PaperFlow | MIT，2026-08-22。桌面 Web、SQLite、评分、反馈、兴趣漂移、精读和本地 Ollama 已进入源码。反馈与精读分别经多处工作流与用户画像逻辑，完整精读模块超过 5,000 行，本地嵌入与 PDF/OCR 有额外依赖。 | 本地配置可实现零 API 费用，但 CPU 上的吞吐和证据定位尚未测量。保留为功能和反馈设计参考。ScholarRadar 的本地单用户主线采用现成的轻量组件，保留自己对版本、证据定位和每日预算的控制。 [许可证](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/LICENSE) · [默认分支提交](https://github.com/OpenRaiser/PaperFlow/commit/4a835e737490785b3ce51025c85b630cd224318c) · [反馈](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/agents/feedback-agent/main.py) · [精读](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/agents/reading-agent/main.py) · [模型接口](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/paperflow/providers/llm.py) · [依赖](https://github.com/OpenRaiser/PaperFlow/blob/4a835e737490785b3ce51025c85b630cd224318c/pyproject.toml) |
| Arxiv Sanity Lite | MIT，2022-02-14。定时脚本用 arXiv API 写入 SQLite。以标签论文为正例、其余为背景，训练平衡加权的 LinearSVC，特征来自标题和摘要的 TF-IDF。依赖固定在 Flask 2.0.2、numpy 1.21.4、scikit-learn 1.0.1 等历史版本。 | 纯 CPU、零 API 费，可用于低成本基线。用新版 scikit-learn 复现 TF-IDF 检索思路。LLM、显式负反馈与证据链由 ScholarRadar 实现。 [许可证](https://github.com/karpathy/arxiv-sanity-lite/blob/d7a303b410b0246fbd19087e37f1885f7ca8a9dc/LICENSE) · [默认分支提交](https://github.com/karpathy/arxiv-sanity-lite/commit/d7a303b410b0246fbd19087e37f1885f7ca8a9dc) · [初筛](https://github.com/karpathy/arxiv-sanity-lite/blob/d7a303b410b0246fbd19087e37f1885f7ca8a9dc/serve.py#L120-L157) · [特征](https://github.com/karpathy/arxiv-sanity-lite/blob/d7a303b410b0246fbd19087e37f1885f7ca8a9dc/compute.py) · [依赖](https://github.com/karpathy/arxiv-sanity-lite/blob/d7a303b410b0246fbd19087e37f1885f7ca8a9dc/requirements.txt) |
| AutoLLM/ArxivDigest | MIT，2023-07-13。把兴趣和多篇摘要打包交给 OpenAI 兼容度评分，定时邮件脚本依赖 OpenAI key，可选 SendGrid。 | LLM 开销随纳入评分的论文数增长。适合作为静态兴趣摘要重排的参照，其主流程缺少基于持久化反馈的学习和全文核验。 [许可证](https://github.com/AutoLLM/ArxivDigest/blob/0eadab73b5f89e211dbcdb7daa0d4eed824aa7e6/LICENSE) · [默认分支提交](https://github.com/AutoLLM/ArxivDigest/commit/0eadab73b5f89e211dbcdb7daa0d4eed824aa7e6) · [评分](https://github.com/AutoLLM/ArxivDigest/blob/0eadab73b5f89e211dbcdb7daa0d4eed824aa7e6/src/relevancy.py) · [定时流程](https://github.com/AutoLLM/ArxivDigest/blob/0eadab73b5f89e211dbcdb7daa0d4eed824aa7e6/src/action.py) |
| gregreen/arxiv_recommender | 2026-08-29。FastAPI、SQLite、定时任务、结构化总结及基于收藏的逻辑回归。已查默认分支目录树和 GitHub 许可字段，未找到明确的开源许可。 | 按上游配置，每篇先调用模型阅读 LaTeX，再调用向量模型，共两次远程请求。将它作为“先全文再召回”的成本对照，代码复用需明确授权。 [默认分支与目录](https://github.com/gregreen/arxiv_recommender/tree/e29abc09d1ae792eded5b5f12db51ad5250e787f) · [推荐代码](https://github.com/gregreen/arxiv_recommender/blob/e29abc09d1ae792eded5b5f12db51ad5250e787f/arxiv_lib/recommend.py) · [推理路径](https://github.com/gregreen/arxiv_recommender/blob/e29abc09d1ae792eded5b5f12db51ad5250e787f/README.md#how-it-works) |

**决定**　建立独立的薄应用。检索和文献处理优先复用 FastEmbed、scikit-learn、SQLite 和 Poppler。优先用 PaperFlow 的本地部署、反馈闭环和精读流程做参照，用 Arxiv Sanity Lite 的 TF-IDF 思路做可解释基线。目前无第三方代码复制。后续引入具体源码时记录上游版本和许可。

### T01 本地环境记录

| 检查 | 实测 |
| --- | --- |
| 系统与计算 | Ubuntu 24.04.4 LTS，x86-64，Intel i7-13700HX，16 核 / 24 线程，AVX2。PCI 枚举发现 Intel UHD，当前执行环境未暴露 GPU 设备，按 CPU 设计。 |
| 资源 | 15 GiB 内存、检查时约 2.6 GiB 可用，交换空间约 14 GiB 在用，工作区所在分区约 135 GiB 可用。模型峰值和实际吞吐需重新测量。 |
| 工具 | 系统 Python 3.12.3、uv 0.13.7、Git 2.43.0、Poppler 24.02.0 可用。uv 默认缓存目录只读，改用临时可写缓存并指定系统 Python 后离线启动成功。SQLite 3.45.1 的 WAL 与版本 UPSERT 已用临时库验证。 |
| 网络与调度 | 当前执行环境内 shell 对 `arxiv.org`、`export.arxiv.org`、`rss.arxiv.org` 的 DNS 解析失败。公开文档与 GitHub 源码另行查阅，实时 RSS/Atom 待 T05 复测。检测到 cron 和 systemctl，本会话的 user bus 查询未成功，自动运行需要在目标 Ubuntu 用户会话中验证。 |
| Git | 外层工作区的 `.git` 是空的只读挂载，`ScholarRadar/` 内已初始化独立的本地 `main` 仓库。 |
