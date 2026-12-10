# T09.3 用户反馈与个性化偏好验收

## 模型与筛选

训练直接用 1024 维 GTE-Large 向量，采用 L2 正则的逻辑回归。默认 `C=0.05`、`V=0.8`、`S=5`，最多抽取 5,000 篇从未评价的不同论文。取消后的论文再次可推荐，已互动的记录继续用于排除随机负采样。训练需要至少两条有向量的显式评价、其中至少一条点赞，以及至少一个负例。 [原论文 §§3.1.1 与 6.4](https://arxiv.org/html/2504.08385v1)

设点赞、点踩、随机负例分别有 `nP`、`nN`、`nR` 篇，`nT = nP + nN + nR`，`D = V*nN + (1-V)*nR`。每篇权重分别为 `nT/nP`、`nT*S*V/D` 和 `nT*S*(1-V)/D`。原论文式（1）中的 `S` 与随后列出的样本权重存在出入。本实现按样本权重公式及附录对 `S` 的定义，负例总权重为正例的五倍。

模型和反馈按用户写入 SQLite。模型保存系数、截距、训练参数和向量表示版本，支持在独立进程直接读取。改票或取消会清除旧模型，重新运行 `train` 后生效。训练结束时会核对反馈在训练期间有无变化。`recommend` 输出逻辑回归的 sigmoid 值 `p` 和 `200p−100` 的分数。接入预筛选时，用 `S*p/(1-p+S*p)` 去除训练样本权重引入的先验赔率，得到内容相关性分量。没有模型或精确匹配的向量时使用原有内容分量。作者历史和机构贡献沿用原权重。

## 2026-12-10 留出实验

复用 T09.2 的 121 篇真实 arXiv 论文及向量。声明的模拟偏好是机器人控制或评估所用的动作条件世界模型。3 篇点赞和 4 篇点踩用于训练，另有 104 篇随机负例。4 篇点赞和 6 篇点踩在训练和负采样前整篇留出，其中包含机器人控制、视觉语言动作模型和数字孪生等难区分负例。模拟评价仅写入实验生成的临时数据库，正式数据未写入。 [冻结标签与判断理由](labels.json) · [向量语料](../t09-2-embeddings/README.md)

| 指标 | 实测 |
| --- | ---: |
| 留出 ROC AUC | 0.625 |
| nDCG@5 | 0.637 |
| Top 4 查准率 | 2/4，随机期望为 40% |
| 本地训练及持久化 | 0.046 秒 |
| 从 SQLite 加载并给 10 篇排序 | 0.001 秒 |
| 复跑脚本总耗时及峰值内存 | 0.90 秒，128.4 MiB |

测量在 Intel Core i7-13700HX 上用单线程 BLAS 完成，scikit-learn 1.10.0，复用已有向量。排序样本如下。

| 排名 | arXiv | 论文 | 留出评价 | 偏好分 |
| ---: | --- | --- | --- | ---: |
| 1 | `2612.11841` | StateWAM: Persistent World State for World Action Models | 👍 | −53.10 |
| 2 | `2612.11911` | Watching the Demo, or Ignoring It? Demonstration-Faithful In-Context Imitation for World Action Models | 👍 | −56.43 |
| 3 | `2612.12116` | WrenchVLA: Learning Direct Wrench Control from Motion Demonstrations | 👎 | −59.20 |
| 10 | `2612.11790` | Scaling Quadruped World Models | 👍 | −64.34 |

数字受加权训练先验影响，适合在同一个用户的同一模型中比较先后。该实验检验一份模拟偏好的排序行为，仍需更多用户与论文日期来评估泛化。

在独立归档中回放 691 篇前沿候选的 `--plan-only`。无评价与只有一条评价的完整筛选输出一致，两者都生成 30 篇前沿、20 篇历史的计划。训练后，121 篇有向量的前沿候选使用偏好分，其余沿用关键词分。独立 CLI 验证了改票、重训和取消，正式 SQLite 的 SHA-256 在验证前后相同。39 项测试通过，验收未调用 DSF。

```bash
python3 -m pip install -r requirements-preferences.txt
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH=. python3 experiments/t09-3-preferences/evaluate.py \
  data/t09-2-embeddings-validation/analysis.sqlite3
python3 -m unittest discover -s tests
```
