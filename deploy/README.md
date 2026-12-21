# ScholarRadar 本机部署

FastAPI 启动后每 30 秒用 Python 标准库检查日任务。网站、内置调度和独立 CLI 使用同一归档与执行入口。Linux 的 systemd 安装脚本默认管理 Web 服务。前端构建产物与 FastAPI 由同一服务提供，自动流水线使用同一份本地 SQLite 和归档。Web 服务面向单个本地研究者，默认只监听回环地址。 [本机站点](http://127.0.0.1:8765/)

## 本地开发（macOS 和 Linux）

从仓库根目录运行以下命令。需要 Python 3.12 或更新版本、Node.js 22.12 或更新版本、npm 和 uv。macOS 上需要 PDF 精读时可使用 Homebrew 的 `poppler`，Ubuntu 使用 `poppler-utils`。也可在 PATH 中使用已有的 `pdftotext`。

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-web.txt -r requirements-embeddings.txt
npm --prefix frontend ci
npm --prefix frontend run build
SCHOLARRADAR_ROOT="$PWD/data/dev/archive" HF_HUB_CACHE="$PWD/models/huggingface" \
  .venv/bin/python -m uvicorn scholarradar.web:app --host 127.0.0.1 --port 8765
```

打开 [ScholarRadar](http://127.0.0.1:8765/) 或访问 `/api/health` 检查服务。测试命令为 `.venv/bin/python -m unittest discover -s tests -q`。从 GitHub 新检出的仓库没有个人归档。需要接续历史记录时，将旧归档目录通过私有渠道复制到本机，再把 `SCHOLARRADAR_ROOT` 指向副本，SQLite 文件和发布日目录需一起迁移。

执行新论文的粗读、精读或归纳时，需要 PATH 上的 Codex CLI 以及访问 `127.0.0.1:7863` 的 WorkBuddy2API。启动 Web 或运行 `scholarradar.automation` 前，将网关的 `WB2API_KEY` 从本机私有配置载入环境。日任务仍使用串行批次、独立会话和 DSF `low`。

## 安装

在未来持续使用的仓库目录安装依赖。需有 Python 3.12 或更新版本、Node.js 22.12 或更新版本（也可用 Node.js 24）、npm、uv、Codex CLI 和 Poppler 的 `pdftotext`。Ubuntu 可通过 `poppler-utils` 包安装 `pdftotext`。

```bash
uv venv .venv
uv pip install --python .venv/bin/python --torch-backend cpu \
  -r requirements-web.txt -r requirements-embeddings.txt
npm --prefix frontend ci
npm --prefix frontend run build
```

通过当前用户的 `~/.config/environment.d/90-scholarradar.conf` 配置 `WB2API_KEY`。已有配置时直接复用。文件使用每行一个 `NAME=VALUE` 的格式，权限设为 `0600`。WorkBuddy2API 需在自动运行时可访问 `127.0.0.1:7863`。设置可选的 `OPENALEX_API_KEY` 可提高元数据访问配额。

arXiv RSS 和 Atom 默认直连，连接超时 5 秒，读取超时 30 秒。可在上述环境文件中设置 `SCHOLARRADAR_ARXIV_PROXY=主机:端口` 指定 HTTP 代理，仅建连失败时通过代理重试一次。修改后重启 Web 服务。

默认复用仓库下的 `data/archive` 和 `models/huggingface`。首次编码会下载约 640 MiB 的 GTE-Large 模型文件。如果需要独立持久化目录，请在同一配置文件设置 `SCHOLARRADAR_ROOT` 和 `HF_HUB_CACHE` 为绝对路径。模型文件已备齐时，可设置 `SCHOLARRADAR_EMBEDDINGS_OFFLINE=1`。在更改 `SCHOLARRADAR_ROOT` 前先保留旧归档，应用数据和设置会从新路径加载。

```bash
.venv/bin/python deploy/install.py
curl --fail --silent http://127.0.0.1:8765/api/health
```

安装脚本验证并启动 Web 用户服务。打开站点「筛选设置」，启用自动运行并选择运行模式。新归档的开关默认关闭，默认时间是北京时间周一至周五 13:20。工作站和 Web 服务须在运行中，工作日启动后补做当天已到期的计划，周末不自动采集，手动更新随时可用。同一归档的执行锁和槽位记录防止多个 Web worker 重复触发。工作日上游公告尚未就绪（包括日期已更新但各学科公告均为空）时，依次等待 5、15、30、60、60 分钟重试，最迟到当天结束。已完成推荐的批次不再重试。网络错误和 HTTP 429、503 当天退避重试，最长间隔 60 分钟。更早的批次可以用已保存的快照按日补跑。

全自动模式依次采集、推荐、粗读、精读、归纳和生成日报，默认预算为 30 篇前沿、20 篇历史和 2 篇精读。人工选读模式的定时任务只采集和推荐。推荐页可按论文版本批量粗读、精读、归纳、收藏、跳过和赞踩。跳过只影响选读。arXiv ID、arXiv 链接、DOI 和本地 PDF 可直接加入选读清单，人工阅读独立于自动配额。

精读时可勾选纳入思想归纳，再从推荐页对所选结果启动归纳，或在「自动化流水线」按发布日期归纳该批次所有已勾选结果。人工模式下，未指定日期的归纳处理全部已勾选结果。日报读取现有结果，不调用 DSF。重复运行复用已落盘的粗读、精读和归纳结果。

## 独立日任务与调度

在仓库根目录使用仓库虚拟环境中的 Python。把 `WB2API_KEY`、可选的 `OPENALEX_API_KEY`、`HF_HUB_CACHE` 和 `SCHOLARRADAR_ROOT` 载入环境，并在 PATH 上提供 `codex` 和 `pdftotext`。使用与网站相同的归档目录和网关。

```text
Linux / macOS: .venv/bin/python -m scholarradar.automation
Windows:       .venv\Scripts\python.exe -m scholarradar.automation
```

CLI 和站点共用日任务执行入口。CLI 的 `--stage` 可选 `collect`、`recommend`、`rough`、`deep`、`report`、`synthesize` 或默认 `auto`。`--date YYYY-MM-DD` 指定归档批次，`--resume` 恢复上次未完成的操作。退出码 `0` 包含完成、无公告或同一归档已有运行，`1` 表示部分完成，`2` 表示失败。stdout 的 JSON 包含状态和用量。

从旧部署切换时先用隔离归档验证内置调度，再停用旧 timer 并启用站点的自动运行。如需回退，关闭站点自动运行，再用 `deploy/install.py --systemd-timer` 恢复原系统调度。

```bash
systemctl --user disable --now scholarradar-daily.timer
```

## 运行与维护

```bash
systemctl --user status scholarradar-web.service
curl --fail --silent http://127.0.0.1:8765/api/schedule
journalctl --user -u scholarradar-web.service -f
```

可以在站点「流水线」手动触发和查看进展。需要续跑指定发布批次时，从仓库目录执行以下命令。

```bash
set -a
. "${XDG_CONFIG_HOME:-$HOME/.config}/environment.d/90-scholarradar.conf"
set +a
export HF_HUB_CACHE="${HF_HUB_CACHE:-$PWD/models/huggingface}"
.venv/bin/python -m scholarradar.automation --date YYYY-MM-DD
```

发布更新后，重新执行依赖安装、前端构建和 `deploy/install.py`。调整配置文件后，运行 `systemctl --user restart scholarradar-web.service`，下次启动的日任务会读取新配置。

停止 Web 服务会停止其内置调度。归档、设置和模型可直接用于下一次部署。

```bash
systemctl --user disable --now scholarradar-web.service
```

## 科研思想图谱切换

对旧归档先在独立目录准备并验收：

```bash
python -m scholarradar.knowledge_migration prepare --root data/archive --stage data/migrations/t22-stage
```

`prepare` 备份旧知识库、保留精读和假设，并复用已有读缓存。可用 `--evidence` 补充经本地 PDF 指纹与页码核验的引句，用 `--vocabulary` 提供本批已复核的中英文规范名。两个选项均接收 JSON 文件。必要时用新的隔离目录对照迁移结果。

暂停使用旧版代码的站点和写入任务后，以相同的 `--root` 和 `--stage` 执行 `activate`，再启动新版服务。命令会检查源库自备份以来是否变化，并原子替换数据库。回退时暂停新版服务，执行 `rollback`，再启动与旧库配套的版本。回滚同时在暂存目录保留切换后 V2 的独立恢复副本。

周一和每月 1 日按设置中的北京时间排队，沿用日任务的锁和调度轮询。流水线按钮或 CLI 的 `--stage knowledge_weekly`、`--stage knowledge_monthly` 可手动运行。没有新输入时无需调用模型。
