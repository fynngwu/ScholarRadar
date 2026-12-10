# T09.2 Scholar Inbox 论文向量验收

## 论文复现范围

Scholar Inbox 把标题和摘要用 `[SEP]` 拼接，以 GTE-Large 编码，并用余弦相似度支持近邻检索。推荐使用每用户加权逻辑回归，将样本分为点赞、点踩和随机未互动负例。主实验将向量用 PCA 压到 256 维。冷启动的主动学习分层抽取决策边界附近和边界上方的候选，收集反馈后重训。公开数据集提供评分与交互的 arXiv ID，可用于后续推荐评估。 [原论文 §§3.1、3.3、4.1](https://arxiv.org/html/2504.08385v1) · [公开数据](https://github.com/avg-dev/scholar_inbox_datasets)

本次使用 `thenlper/gte-large` 的 `4bef63f39fcc5e2d6b0aae83089f307af4970164` 版本，按模型卡做掩码均值池化、512 token 截断和 L2 归一化。保留 1024 维，使用 SQLite 全量余弦扫描。下载的 safetensors 文件 SHA-256 与官方指针 `4b13b8593311201737b0acaa24f33c39e2d07953e5ba13fc6ff0c6242d13e1b5` 一致。 [模型卡](https://huggingface.co/thenlper/gte-large) · [固定版本权重](https://huggingface.co/thenlper/gte-large/blob/4bef63f39fcc5e2d6b0aae83089f307af4970164/model.safetensors)

## 2026-12-10 实测

使用 2026-12-09 arXiv 归档中的 `cs.AI`、`cs.CL`、`cs.RO`、`math.CO`、`math.OC`，各取按 ID 排序的前 24 篇有效论文，再从 `cs.AI` 追加第 25 篇 `2612.12159`。SQLite 使用现有 `analysis.sqlite3` 的副本。测试后原有 `batch_calls` 1 条和 `paper_results` 30 条逐行相同，向量表有 121 条，每条 4096 字节。

环境为 Intel Core i7-13700HX、8 个推理线程、PyTorch 2.8.0 CPU、Transformers 4.57.6，批量大小为 8。耗时是独立进程的墙钟时间，含运行时和模型加载，权重下载另计。内存为 `/usr/bin/time` 的进程峰值 RSS。

| 操作 | 新编码 | 缓存命中 | 耗时 | 峰值 RSS |
| --- | ---: | ---: | ---: | ---: |
| 首轮 120 篇，15 批 | 120 | 0 | 120.19 秒 | 2.16 GiB |
| 新进程重跑 120 篇 | 0 | 120 | 0.03 秒 | 18.8 MiB |
| 追加第 121 篇 | 1 | 120 | 5.59 秒 | 2.16 GiB |

追加后再次重跑命中 121/121，零次模型编码。在 121 篇上逐篇检索 Top 5，605 个邻居中有 447 个与查询的 arXiv 主分类一致（73.9%）。同语料均匀随机抽取的期望同类率为 19.3%。121 次查询累计 0.83 秒。主分类是一项粗粒度代理指标，跨分类的近邻也可能相关。

| 查询 | 近邻 | 余弦相似度 | 摘要核对 |
| --- | --- | ---: | --- |
| Awomo-0.5 Technical Report (`2612.11741`) | RoT-WAM (`2612.11791`) | 0.9092 | 都联合建模未来视觉观测与机器人动作。 |
| Awomo-0.5 Technical Report (`2612.11741`) | StateWAM (`2612.11841`) | 0.9040 | 都用世界动作模型服务机器人控制，StateWAM 侧重跨决策保持世界状态。 |
| Trustworthy LLMs for Healthcare (`2612.11759`) | Where Decisions End and Generation Begins (`2612.11744`) | 0.8703 | 主分类不同，均涉及医疗语言模型或智能体的决策可靠性。 |
| APPv2 (`2612.11789`) | HybridSR (`2612.12051`) | 0.8095 | 排名第一的候选做符号回归，查询做船舶水动力联合算子学习，应用主题偏离。 |

结果来自单日、五分类的样本。扩大语料、人工相关性标注和个性化排行留待后续验收。

## 复跑

从原归档按上文分层规则准备 `initial.json` 和 `incremental.json`，再用 `sqlite3.Connection.backup` 复制归档数据库到验收目录。装好 [向量编码依赖](../../requirements-embeddings.txt)，按以下顺序执行。验收用的是本地权重缓存，可在 `index` 后加 `--offline`。

```bash
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8
/usr/bin/time -f 'wall=%e peak_RSS_KiB=%M' python3 -m scholarradar.embeddings --database bench.sqlite3 index initial.json
/usr/bin/time -f 'wall=%e peak_RSS_KiB=%M' python3 -m scholarradar.embeddings --database bench.sqlite3 index initial.json
/usr/bin/time -f 'wall=%e peak_RSS_KiB=%M' python3 -m scholarradar.embeddings --database bench.sqlite3 index incremental.json
python3 -m scholarradar.embeddings --database bench.sqlite3 similar 2612.11741 --limit 5
python3 -m unittest discover -s tests
```
