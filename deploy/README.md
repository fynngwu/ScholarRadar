# ScholarRadar 本机部署

运行环境为启用 systemd 用户服务的 Linux 主机。Web 默认访问地址为 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。前端构建产物与 FastAPI 由同一服务提供，自动流水线使用同一份本地 SQLite 和归档。这个部署面向单个本地研究者，服务只绑定回环地址。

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

默认复用仓库下的 `data/archive` 和 `models/huggingface`。首次编码会下载约 640 MiB 的 GTE-Large 模型文件。如果需要独立持久化目录，请在同一配置文件设置 `SCHOLARRADAR_ROOT` 和 `HF_HUB_CACHE` 为绝对路径。模型文件已备齐时，可设置 `SCHOLARRADAR_EMBEDDINGS_OFFLINE=1`。在更改 `SCHOLARRADAR_ROOT` 前先保留旧归档，应用数据和设置会从新路径加载。

```bash
.venv/bin/python deploy/install.py
curl --fail --silent http://127.0.0.1:8765/api/health
systemctl --user list-timers --all scholarradar-daily.timer
```

安装脚本生成当前用户的三个 unit、验证语法、启动 Web 并检查健康端点，然后启用定时器。定时器在上海时间周一至周五 10:20 拉取最新 arXiv 发布批次，系统恢复运行后会补触发错过的时间点。已检查点化的发布批次可复用。使用 `loginctl show-user "$USER" -p Linger` 查看用户管理器是否会在退出登录后继续运行。WorkBuddy2API 也必须在同一时段可用。

## 运行与维护

```bash
systemctl --user start --no-block scholarradar-daily.service
systemctl --user status scholarradar-web.service scholarradar-daily.timer
journalctl --user -u scholarradar-daily.service -n 100 --no-pager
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

停用定时任务和 Web 服务时可执行以下命令。归档、设置和模型都可以直接用于下一次部署。

```bash
systemctl --user disable --now scholarradar-daily.timer scholarradar-web.service
```
