# Scholar Inbox Digest 对齐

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

对齐可直接读取已归档的 `source.json` 和 `metadata.json` 冻结配置、候选与排序。也可传入 `scholarradar.daily` 输出作关键词基线回放。用 `--other-day` 引入其他 arXiv 发布日的首发证据，或用 `--arxiv-metadata` 引入按精确 ID 核过的 Atom 元数据。命令用去除版本号的 arXiv ID 匹配，保留原版本号和版本差异。仅有会议条目且查不到 arXiv ID 时，逐篇标为待识别。

采集覆盖率的分母是 Digest 中有可识别 ID 的去重论文。推荐重合率同时报告 Scholar Inbox 侧、ScholarRadar 入选侧和已采集子集的分母。Spearman 和 Kendall 只比较双方共有论文的相对顺序，逐篇数据另保留两边的绝对名次与入选理由。结果在 `data/scholar-inbox/comparisons/`。

## 真实数据验收

用实际登录的 Playwright CLI 和独立无头 Chromium 验证会话持久化、跨日访问与多页拼接。按站点返回的 arXiv ID 逐篇对齐本地真实候选，先区分会议来源、跨日发布与主分类覆盖，再判断方向门槛、配额和排序。实测的个人推荐及详细结果保存在开发机。 [项目进度](../../PROGRESS.md)
