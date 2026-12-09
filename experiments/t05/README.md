# T05 预筛选回放

本轮复用 [T04 的固定版本语料](../t04/manifest.json)。以前 60 篇检查初版权重、词表和探索名额，随后在余下 40 篇单独回放。最终对全量比较 50 篇预算、100 篇预算和关闭 OpenAlex 补全的结果。50 篇档保留了完整分项排序，其他档保留排名顺序及入选明细。

[元数据快照](metadata.json) 保存了 arXiv 精确版本的作者名、由 OpenAlex 查得的论文署名和 ROR、按作者 ID 统计的前五年发表量以及查询摘要。作者名和 ROR 来自公开书目记录。当前机构和作者的发文统计作为历史索引快照处理，其覆盖、关联准确度与学科差异会影响先验。用 [回放结果](results.json) 可核对选中的 arXiv ID、排序、覆盖和批次大小。

在仓库根目录运行。

```bash
python3 -m experiments.t04.restore_corpus /tmp/t05-corpus.json
python3 -m experiments.t05.replay /tmp/t05-corpus.json > /tmp/t05-replay.json
diff -u experiments/t05/results.json /tmp/t05-replay.json
```

复跑只需从公开 arXiv 源复原摘要，并复用已保存的元数据快照。排序本身在本地执行。机构及作者履历只能提高候选的相对优先级，具体方法贡献和证据强度由后续阅读判断。
