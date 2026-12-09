# ScholarRadar

ScholarRadar 是面向个人研究者的本地 arXiv 论文推荐与科研思想库项目。它计划用当前登录的 Codex GPT-6 Luna 批读论文，核验值得深入阅读的候选，并持续归纳可以跨领域迁移的机制。

T04 串行批量实验已完成。实测数据、批量建议和后续验收标准见 [项目进度](PROGRESS.md) 与 [T04 实验](experiments/t04/README.md)。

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
