# T04 批量实验

使用有 ChatGPT 登录的 Codex CLI，显式选择 GPT-6 Luna（`gpt-6-luna`）和 `low` 推理。串行从 T03 的 `run_batch` 入口运行。各档使用独立 SQLite 文件。请求中的提示、逐篇 Schema、参考证据和超时在各档一致。

## 复跑

在仓库根目录中运行以下命令。工作目录应可写且此前未用于相同实验。通过当前环境的标准代理变量配置网络。

```bash
python3 -m experiments.t04.restore_corpus /tmp/t04-papers.json
python3 -m experiments.t04.run /tmp/t04-papers.json /tmp/t04-run --core-only
```

[`manifest.json`](manifest.json) 冻结 100 篇的顺序、版本、标题、学科和规范化摘要指纹。语料取 arXiv 2026 年 11 月的五个类别月名单，依固定分层顺序交织。各类取主分类与类别相符、网页与字段可读取且未重复的文章。算法抽样组保留四个预先指定的机制对照位置，五组各有 20 个位置。核心对照用前 50 篇。用 `--probe-100` 可保留核心对照并追加 100 篇的单次容量探测。若两项参数均省略，原三档也补齐到同样的 100 篇。两篇附经 T02 核对的方法摘述，其余论文只提交标题与摘要。对照参考在所有调用中固定。

[`rubric.md`](rubric.md) 载有盲评规则与原文核对要点，[`sample.json`](sample.json) 固定论文位置。评分人先生成逐篇随机代号的评审材料。评分完成前，保管人另存映射。可用 `--papers` 对已完成的子集分步制备。

```bash
python3 -m experiments.t04.blind experiments/t04/sample.json /tmp/t04-run \
  /tmp/t04-blind.json /tmp/t04-reveal-key.json --sizes 10 25 50
```

[调用记录](calls.json) 保存每次请求、完成数、失败原因、用量、耗时和限额。[逐篇结果](results.jsonl) 保留实际结构化输出。逐篇输出中的可定位引文以来源字段、Unicode 字符偏移、长度、字符串指纹保存，可以用复原后的输入切片回查。无法逐字定位的引文保留 Luna 输出的原句。
