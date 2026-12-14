<div align="center">

# AthuriumBox

**面向多台电脑 AI 辅助开发的自托管驾驶舱。**

Claude Code、Codex、Antigravity 和 OpenCode 的用量、额度、代码活动和机器健康状况汇总在一个页面里：
完整的私有视图由 Pangolin SSO 保护、可通过公网访问（不再局限于 VPN），另有一份脱敏的公开快照，任何人都能查看。

[**公开快照在线查看 →**](https://status.itms.work)

[English](README.md) · 中文 · [日本語](README.ja.md)

![Overview](docs/screenshots/overview.png)

</div>

## 展示内容

| | 数据 | 来源 |
|---|---|---|
| **AI 用量** | 按天、小时、模型和项目统计请求数、token、缓存命中和等价 API 费用 | 每台电脑上的 probe 读取本地 Claude Code、Codex、Antigravity 和 OpenCode 的日志与会话数据库 |
| **额度** | Claude（7 天 / 5 小时）、Codex 与 Antigravity 窗口及订阅套餐：已用百分比、重置时间、消耗节奏。OpenCode 不提供额度窗口，因此没有额度卡片 | Claude 与 Antigravity statusline 采样、Codex 日志事件 |
| **Agent 运行时** | 各机器上的 CLI 版本、运行中的进程、活跃会话（Claude Code、Codex、Antigravity、OpenCode） | Probe |
| **代码活动** | 贡献热力图、提交记录、按星期和按小时的节奏 | GitHub API、Gitea API、本地 `git log` |
| **机器** | CPU、内存、磁盘、运行时间、在线状态、24 小时历史 | [Beszel](https://beszel.dev) agent（每台主机都运行，通过只读账号读取） |
| **服务** | 容器与监控项按服务合并，附带可用率 | Uptime Kuma、Beszel、只读 Docker API |

共五个页面（Overview、Usage、Code、Machines、Services），每个面板都可展开，支持 English、中文和日本語。

<table>
<tr>
<td><img src="docs/screenshots/usage.png" alt="Usage"></td>
<td><img src="docs/screenshots/code.png" alt="Code"></td>
</tr>
<tr>
<td><img src="docs/screenshots/machines.png" alt="Machines"></td>
<td><img src="docs/screenshots/services.png" alt="Services"></td>
</tr>
</table>

截图用 `scripts/screenshots.sh [base-url]` 重拍（默认公开快照；英文，1440×900）。每页带 `?t=8` 加载，即页面自带的静止帧：KPI 数字直接是最终值，背景图不在动画中途。

## 工作原理

```
 each computer                        athr-rp-03 (Coolify, no published ports)
┌───────────────┐  HTTPS via Pangolin ┌────────────────────────────────────────────┐
│ probe         │ ──────────────────► │ hub: /ingest → SQLite                       │
│ aggregates    │  link + hub token   │      collectors: GitHub · Gitea · Beszel ·  │
│ only, no text │                     │      Uptime Kuma · Docker                   │
└───────────────┘                     │      private view ◄── Pangolin SSO          │
                                      │ publisher: export → redact → gate → push    │
                                      │ newt site connector · docker-socket-proxy   │
                                      └────────────────────────────────────────────┘
                                                          │ one-commit force push
                                         GitHub Pages or Cloudflare Pages (public snapshot)
```

- **Probe**（`probe/`）：仅使用 Python 3.12 标准库，在每台电脑上每 15 分钟运行一次（launchd 或 Task Scheduler；目前是 Linux 开发机 `athr-rp-05`）。读取本地的 Claude Code、Codex、Antigravity、OpenCode 历史和 git，只发送聚合数字：不含提示词、命令行和绝对路径。配置里可以用 `pangolin_token_file` 指定 ingest 资源的访问令牌头。
- **Hub**（`hub/`）：整个栈是 Coolify 应用主机 `athr-rp-03` 上的四个容器：hub、publisher、只读 Docker 套接字代理和 newt 站点连接器。不发布任何主机端口。私有视图只能通过 `athr-rp-01` 上的 Pangolin（含 Gerbil）经 newt 隧道提供的、受 SSO 保护的 `hub.<domain>` 资源从公网访问；`ingest.<domain>` 是供 probe 使用的独立端点。
- **Publisher**（`hub/publish.py`）：定时（默认每小时；线上实例用最短的 10 分钟）按字段白名单重新生成公开页面，对即将推送的文件运行发布门禁（`scripts/verify_public.py`），内容未变就跳过。同一个循环有两个驱动：默认的 GitHub Pages `gh-pages` 驱动用一个没有父提交的单一提交替换分支，因此不保留旧快照的历史；Cloudflare Pages Direct Upload 驱动（`driver = "cloudflare"`、`account_id`、`project`、`api_token_env`）则创建一次生产部署，自定义域名在 Cloudflare 控制台设置。
- **页面**（`web/`）：不依赖框架的静态 HTML。私有和公开视图是同一个页面，只是数据不同，数据内联在一个文件中。

## 隐私模型

私有视图不做脱敏，也没有单独的登录：从公网进入的唯一路径是 Pangolin 上受 SSO 保护的 `hub.<domain>` 资源，因此它不再是只能通过 VPN 访问的页面。`ingest.<domain>` 是机器端点：它没有 SSO 保护，但每个请求都需要 Pangolin 的 Shareable Link 令牌和 hub 的每机器 Bearer 令牌，Block 规则覆盖 `/`、`/page.json`、`/healthz`。所有离开私有侧的内容都要经过三层相互独立的防护：

1. **导出**（`hub/export.py`）：公开页面依据 `schema/public_fields.json` 重新生成，绝不是从私有页面裁剪而来。私有仓库、项目、服务和设备在应用任何样式之前，就已替换为等长的占位符；CSS 模糊从不被视为隐私边界。提交标题会去掉密钥、邮箱地址、IP、路径和所有私有名称。
2. **发布门禁**（`scripts/verify_public.py`）：一个使用独立规则的检查器，先把输出与真实的私有名称比对，再扫描地址、密钥和外部资源。任何命中都会拒绝发布；其提示只显示序号，不显示具体值。`tests/redteam/` 中的红队样本必须全部被拦截。
3. **仓库卫生**：真实数据和环境细节只存放在被 git 忽略的 `.local/` 中；pre-commit hook（`scripts/privacy_scan.py`，每个克隆按 [`install-probe.md`](docs/runbooks/install-probe.md) 单独安装，并配上你自己的私有词表）会拒绝包含私有词汇的提交；暂存区含 `web/` 时，它还会用门禁自己的匹配器检查要发布的页面代码（`scripts/check_web_terms.py`），会让发布停下的改动在提交时就被拦下。

## 部署你自己的实例

| 步骤 | 指南 |
|---|---|
| 在 Coolify 主机上部署 Hub，置于 Pangolin 之后 | [`deploy/README.md`](deploy/README.md)、[`docs/runbooks/deploy-hub.md`](docs/runbooks/deploy-hub.md) |
| Pangolin 站点、newt 连接器和两个公开资源 | [`docs/runbooks/install-pangolin-newt.md`](docs/runbooks/install-pangolin-newt.md) |
| Probe 及其定时任务（目前：`athr-rp-05`） | [`docs/runbooks/install-probe.md`](docs/runbooks/install-probe.md) |
| 用于机器指标的 Beszel agent | [`docs/runbooks/install-beszel-agent.md`](docs/runbooks/install-beszel-agent.md) |
| 公开快照设置 | [`docs/public.example.toml`](docs/public.example.toml) |
| Cloudflare Pages Direct Upload | [`docs/runbooks/publish-cloudflare.md`](docs/runbooks/publish-cloudflare.md) |
| 发布器（驱动、token、仓库、域名、频率） | [`hub/publish.py`](hub/publish.py)（模块文档字符串）、[`deploy/compose.yaml`](deploy/compose.yaml) |

环境要求：Python 3.12（仅标准库）、部署主机上的 Docker Compose（Coolify），以及一个带公开域名的 Pangolin 实例。GitHub、Gitea、Beszel 和 Uptime Kuma 是可选的数据源；Cloudflare Pages 是可选的发布目标。

```sh
python3 -m probe --config ~/.athrBOX/probe.toml push       # on each computer, after install-probe.md
docker exec athrBOX athrBOX-entrypoint collect all          # on the hub
python3 -m unittest discover -s tests                       # tests, no dependencies
```

## 项目结构

```
probe/     per-machine collector (logs, quotas, git, runtimes)
hub/       ingest, collectors, page builder, exporter, publisher
web/       the page (HTML, CSS, JS; zh / ja / en)
schema/    data contract and the public field allowlist
scripts/   publish gate, privacy scan, screenshots
deploy/    Dockerfile, compose, deploy guide
docs/      runbooks, screenshots, project plan and design notes
tests/     unit tests and red-team samples
```

## 致谢

灵感来自 [iamcheyan/svc-dashboard](https://github.com/iamcheyan/svc-dashboard)：一个私有仪表盘，加一份发布在 GitHub Pages 上的脱敏公开快照。AthuriumBox 是面向多台电脑的重写版本，不是 fork。

## 许可证

[MIT](LICENSE)。背景画作模板 10-20 改编自 [ascii.rest](https://github.com/bas3line/ascii)（MIT，© 2026 bas3line），详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
