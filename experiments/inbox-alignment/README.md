# Scholar Inbox 偏好迁移与 Digest 对齐

使用 Playwright CLI 的隔离 Chromium 配置完成首次登录。之后用 Playwright 的无头 Chromium 读取与 Digest 网页相同的只读分页接口。采集保存网站返回的原始顺序、分数、论文编号、来源和日期。网站报告的候选总数涵盖更广的语料，完整采集以推荐分页耗尽为准。

## 首次登录

在仓库根目录安装可选的 Playwright 依赖。使用现有 `playwright-cli`，缺少时可用 `npm install -g @playwright/cli` 安装。

```bash
uv pip install --python .venv/bin/python -r requirements-scholar-inbox.txt
.venv/bin/python -m playwright install chromium
umask 077
mkdir -p data/scholar-inbox/cli
(
  cd data/scholar-inbox/cli
  playwright-cli -s=scholar-radar open https://www.scholar-inbox.com/login --headed --profile="$PWD/../browser-profile"
)
```

在可见窗口手动登录。页面进入 Digest 后，在仓库根目录执行下面的命令。登录状态导出只保留 Scholar Inbox 所属域，随后关闭专用浏览器并清理临时导出。会话失效后可重复这一步。

```bash
umask 077
(
  cd data/scholar-inbox/cli
  playwright-cli -s=scholar-radar state-save session-export.json
  playwright-cli -s=scholar-radar close
)
.venv/bin/python -m scholarradar.scholar_inbox import-session data/scholar-inbox/cli/session-export.json &&
  rm data/scholar-inbox/cli/session-export.json
```

浏览器配置、会话文件、网页快照、推荐结果及逐篇对照均留在 Git 忽略的 `data/scholar-inbox/`。在其他设备上重新登录。

## 采集与对齐

```bash
.venv/bin/python -m scholarradar.scholar_inbox fetch --date 2026-12-10 --previous 2
.venv/bin/python -m scholarradar.inbox_alignment \
  data/scholar-inbox/digests/digest-2026-12-10.json \
  data/archive/2026-12-10/source.json \
  --ranked data/archive/2026-12-10/metadata.json
```

`fetch` 默认读取最新 Digest，也可重复指定 `--date`、通过 `--previous` 沿网站上一期链接回溯，或用 `--date` 与 `--end` 请求连续日期范围。分页请求串行发送，遇到 HTTP 429 或响应日期发生变化会退出。每份 Digest 采集成功后独立写入一个 JSON。文件记录网站报告的推荐数和模型决策边界位置，便于复核这两个口径。

## 直接迁移偏好

```bash
.venv/bin/python -m scholarradar.scholar_inbox profile
.venv/bin/python -m scholarradar.inbox_recommender background \
  --from 2026-11-23 --before 2026-12-03 \
  --output data/scholar-inbox/background/corpus.json
.venv/bin/python -m scholarradar.inbox_recommender migrate \
  --background data/scholar-inbox/background/corpus.json
```

导出的 `profile.json` 包含显式赞踩、论文文本、订阅分类、推荐阈值、分类器诊断，以及已读和收藏的 arXiv ID。导入时本地赞踩及取消操作优先。当前账号的互动接口提供现值，缺少逐条投票时间与注册种子标记。分类器诊断包含样本权重及训练时间，模型系数、截距和服务端 PCA 参数须在本机重建。收藏与已读只用于排除随机负样本。

本地模型编码标题、`[SEP]` 和摘要，使用 1024 维 GTE-Large 向量，在独立历史语料上拟合 256 维 PCA，并使用最多 5,000 条随机负样本。256 维模型采用 `C=0.1`，1024 维基线采用 `C=0.05`，两者使用论文的 `V=0.8`、`S=5` 及 §3.1.1 的展开权重。训练后把 PCA 和分类器合成为一个仿射变换，日常评分可复用既有向量缓存。Apple Silicon 可使用 `--device mps --batch-size 16`，并可在迁移和回放中加 `--offline` 复用本机模型缓存。 [Scholar Inbox 论文](https://arxiv.org/html/2504.08385v2#S3.SS1)

默认把模型写入与账号快照同一私有目录的 `preferences.sqlite3`。要用于日任务或网站，将 `--database` 放在 `migrate` 前，指向对应归档的 `analysis.sqlite3`。日任务会读取偏好概率、按本地规则选题，再把选题送入现有 DSF 粗读、精读和思想归纳。新的 DSF 调用需要本机 WorkBuddy2API 网关与凭据。

在归档目录的 `settings.json` 中，机构规则继续使用 `institutions[].priority` 与按 arXiv 分类覆盖的 `fields`。可在 `author_weights` 中配置精确姓名或 OpenAlex 作者 URL，作者 URL 优先。可在 `topic_weights` 中引用 `topics` 中的研究方向。两组值均允许 −1 到 1。方向权重参与相关性门槛和排序，作者、机构权重参与排序。归档保存各项贡献。

## 回补历史公告与重放

arXiv RSS 只提供当前批次。历史回放先保存公开 `arxiv.org/list/ARCHIVE/recent?skip=…&show=2000` 列表页，按 `ARCHIVE-all-recent[-OFFSET].html` 命名。使用 `scholarradar.arxiv_window` 指定 `--listings`、多个 `--archive`、多个 `--day` 和 `--output`，可通过 `--known` 复用已存日刊的 Atom 元数据。回补按公告区块检查分页完整性并按精确 v1 补全。RSS 公告日、Atom 首次投稿时间和 Inbox Digest 日分别保留。

```bash
.venv/bin/python -m scholarradar.inbox_recommender replay \
  data/scholar-inbox/digests/digest-2026-12-09.json \
  --release data/scholar-inbox/wide/daily-2026-12-08.json \
  --release data/scholar-inbox/wide/daily-2026-12-09.json \
  --holdout-release data/scholar-inbox/wide/daily-2026-12-10.json \
  --threshold-from-profile data/scholar-inbox/profile.json \
  --output data/scholar-inbox/comparisons/replay-2026-12-09.json
```

候选独立于 Digest 生成。重放可同时读取相邻公告日，对比关键词、1024 维 GTE 和 PCA 版。在训练和 PCA 中排除回放候选和 Digest 内的 arXiv ID。可重复提供 `--holdout-release` 固定多期评估的排除范围。指标保留 arXiv 推荐覆盖率、全候选 Top-K、阈值入选重合率和共同论文的 Spearman 与 Kendall。会议和其他来源记入原始来源计数。由于反馈时间不可见，历史回放使用当前账号偏好，不能确认每条反馈在历史 Digest 发布时已经存在。

对齐可直接读取已归档的 `source.json` 和 `metadata.json` 冻结配置、候选与排序。也可传入 `scholarradar.daily` 输出作关键词基线回放。用 `--other-day` 引入其他 arXiv 发布日的首发证据，或用 `--arxiv-metadata` 引入按精确 ID 核过的 Atom 元数据。命令用去除版本号的 arXiv ID 匹配，保留原版本号和版本差异。仅有会议条目且查不到 arXiv ID 时，逐篇标为待识别。

采集覆盖率的分母是 Digest 中有可识别 ID 的去重论文。推荐重合率同时报告 Scholar Inbox 侧、ScholarRadar 入选侧和已采集子集的分母。Spearman 和 Kendall 只比较双方共有论文的相对顺序，逐篇数据另保留两边的绝对名次与入选理由。结果在 `data/scholar-inbox/comparisons/`。

## 真实数据验收

用实际登录的 Playwright CLI 和独立无头 Chromium 验证会话持久化、跨日访问与多页拼接。按站点返回的 arXiv ID 逐篇对齐本地真实候选，先区分会议来源、跨日发布与主分类覆盖，再判断方向门槛、配额和排序。个人推荐和逐篇结果已迁入 Ubuntu 的私有数据目录。 [三期真实 Digest 报告](report-2026-12-10.md) · [Ubuntu 交接](../../HANDOFF.md)
