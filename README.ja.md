<div align="center">

# AthuriumBox

**複数のコンピューターにまたがる AI 支援開発のための、セルフホスト型コックピット。**

Claude Code、Codex、Antigravity、OpenCode の使用量、クォータ、コード活動、マシンの状態を 1 ページに集約します。
完全なプライベートビューは Pangolin の SSO の背後からインターネット経由で到達でき（VPN クライアント専用ではありません）、外部には無害化した公開スナップショットを提供します。

[**公開スナップショットを見る →**](https://status.itms.work)

[English](README.md) · [中文](README.zh.md) · 日本語

![Overview](docs/screenshots/overview.png)

</div>

## 表示する内容

| | データ | ソース |
|---|---|---|
| **AI 使用量** | 日・時間・モデル・プロジェクト別のリクエスト数、トークン、キャッシュヒット、API 換算コスト | 各コンピューターの probe がローカルの Claude Code、Codex、Antigravity、OpenCode のログとセッションデータベースを読み取る |
| **クォータ** | Claude（7 日 / 5 時間）、Codex、Antigravity のウィンドウとサブスクリプションプラン：使用率、リセット時刻、ペース。OpenCode はクォータウィンドウを公開しないため、クォータカードはありません | Claude と Antigravity の statusline サンプル、Codex のログイベント |
| **Agent ランタイム** | マシンごとの CLI バージョン、実行中のプロセス、アクティブなセッション（Claude Code、Codex、Antigravity、OpenCode） | Probe |
| **コード活動** | コントリビューションのヒートマップ、コミットログ、曜日別・時間帯別のリズム | GitHub API、Gitea API、ローカルの `git log` |
| **マシン** | CPU、メモリ、ディスク、稼働時間、オンライン状態、24 時間の履歴 | [Beszel](https://beszel.dev) agent（各ホストで稼働。読み取り専用アカウント経由） |
| **サービス** | コンテナとモニターをサービスごとに統合し、稼働率を表示 | Uptime Kuma、Beszel、読み取り専用の Docker API |

5 つのページ（Overview、Usage、Code、Machines、Services）があり、各パネルは展開できます。表示言語は English、中文、日本語です。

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

スクリーンショットは `scripts/screenshots.sh [base-url]` で撮り直せます（既定は公開スナップショット、英語、1440×900）。各ページを `?t=8`（ページ自身の静止フレーム）で開くので、KPI の数字は最終値のまま、背景アートもアニメーション途中になりません。

## 仕組み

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

- **Probe**（`probe/`）：Python 3.12 の標準ライブラリのみで動作し、各コンピューターで 15 分ごとに実行されます（launchd またはタスクスケジューラ。現在は Linux の開発機 `athr-rp-05`）。ローカルの Claude Code、Codex、Antigravity、OpenCode の履歴と git を読み取り、送信するのは集計値だけです。プロンプト、コマンドライン、絶対パスは含まれません。設定では ingest リソース用のアクセストークンヘッダーを `pangolin_token_file` として指定できます。
- **Hub**（`hub/`）：Coolify のアプリホスト `athr-rp-03` で動く 4 つのコンテナ（hub、publisher、読み取り専用の Docker ソケットプロキシ、newt サイトコネクター）で構成されます。ホストのポートは公開しません。プライベートビューは、`athr-rp-01` の Pangolin（Gerbil）が newt トンネル経由で提供する SSO 保護付きの `hub.<domain>` リソースからのみインターネット経由で到達できます。`ingest.<domain>` は probe 専用の別エンドポイントです。
- **Publisher**（`hub/publish.py`）：定期的に（既定は 1 時間ごと、公開中のインスタンスは最短の 10 分ごと）フィールドのホワイトリストから公開ページを再構築し、push する予定のファイルそのものに対して公開ゲート（`scripts/verify_public.py`）を実行し、内容が変わっていなければスキップします。同じループを 2 つのドライバーが使います。既定の GitHub Pages `gh-pages` ドライバーは親を持たない 1 つのコミットでブランチを置き換えるため、古いスナップショットの履歴は残りません。Cloudflare Pages の Direct Upload ドライバー（`driver = "cloudflare"`、`account_id`、`project`、`api_token_env`）は本番デプロイを作成し、カスタムドメインは Cloudflare のダッシュボードで設定します。
- **ページ**（`web/`）：フレームワークを使わない静的 HTML です。プライベートビューと公開ビューは、データだけが異なる同じページで、データは 1 つのファイルにインライン化されています。

## プライバシーモデル

プライベートビューはマスクせず、独自のログインもありません。インターネットから入る唯一の経路は、Pangolin の SSO で保護された `hub.<domain>` リソースです（VPN クライアント専用のページではなくなりました）。`ingest.<domain>` はマシン用エンドポイントです。SSO 保護はありませんが、すべてのリクエストに Pangolin の Shareable Link トークンと hub のマシンごとの Bearer トークンが必要で、Block ルールが `/`、`/page.json`、`/healthz` を対象にします。プライベート側から外に出るものはすべて、互いに独立した 3 つの層を通ります。

1. **エクスポート**（`hub/export.py`）：公開ページは `schema/public_fields.json` から再構築します。プライベートなページを削って作ることはありません。プライベートなリポジトリ、プロジェクト、サービス、デバイスは、スタイルを適用する前に同じ長さのプレースホルダーに置き換えます。CSS のぼかしをプライバシーの境界として扱うことはありません。コミットタイトルからは、シークレット、メールアドレス、IP、パス、プライベートな名前をすべて取り除きます。
2. **公開ゲート**（`scripts/verify_public.py`）：独自のルールを持つ独立したチェッカーです。出力を実際のプライベートな名前と照合し、アドレス、キー、外部リソースをスキャンします。1 件でも検出すれば公開を拒否し、メッセージには値ではなく通し番号だけを表示します。`tests/redteam/` のレッドチームサンプルは、すべてブロックされなければなりません。
3. **リポジトリの衛生管理**：実データと環境の詳細は、git で無視される `.local/` にのみ置きます。pre-commit hook（`scripts/privacy_scan.py`。クローンごとに [`install-probe.md`](docs/runbooks/install-probe.md) の手順で導入し、自分の用語リストを用意します）は、プライベートな用語を含むコミットを拒否します。`web/` がステージされているときは、公開ゲート自身の照合器で公開されるページのコードも検査し（`scripts/check_web_terms.py`）、公開を止めてしまう変更をコミットの時点で止めます。

## 自分でデプロイする

| 手順 | ガイド |
|---|---|
| Coolify ホスト上の Hub（Pangolin の背後） | [`deploy/README.md`](deploy/README.md)、[`docs/runbooks/deploy-hub.md`](docs/runbooks/deploy-hub.md) |
| Pangolin サイト、newt コネクター、2 つの公開リソース | [`docs/runbooks/install-pangolin-newt.md`](docs/runbooks/install-pangolin-newt.md) |
| Probe とそのスケジュール（現在：`athr-rp-05`） | [`docs/runbooks/install-probe.md`](docs/runbooks/install-probe.md) |
| マシン統計用の Beszel agent | [`docs/runbooks/install-beszel-agent.md`](docs/runbooks/install-beszel-agent.md) |
| 公開スナップショットの設定 | [`docs/public.example.toml`](docs/public.example.toml) |
| Cloudflare Pages への Direct Upload | [`docs/runbooks/publish-cloudflare.md`](docs/runbooks/publish-cloudflare.md) |
| Publisher（ドライバー、token、リポジトリ、ドメイン、間隔） | [`hub/publish.py`](hub/publish.py)（モジュールの docstring）、[`deploy/compose.yaml`](deploy/compose.yaml) |

必要なもの：Python 3.12（標準ライブラリのみ）、デプロイホストの Docker Compose（Coolify）、公開ドメインを持つ Pangolin インスタンス。GitHub、Gitea、Beszel、Uptime Kuma は任意のデータソースで、Cloudflare Pages は任意の公開先です。

```sh
python3 -m probe --config ~/.athrBOX/probe.toml push       # on each computer, after install-probe.md
docker exec athrBOX athrBOX-entrypoint collect all          # on the hub
python3 -m unittest discover -s tests                       # tests, no dependencies
```

## プロジェクト構成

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

## クレジット

[iamcheyan/svc-dashboard](https://github.com/iamcheyan/svc-dashboard) に着想を得ています。1 つのプライベートなダッシュボードと、GitHub Pages 上の無害化した公開スナップショットという発想です。AthuriumBox は複数のコンピューター向けに書き直したもので、fork ではありません。

## ライセンス

[MIT](LICENSE)。背景の作品テンプレート 10-20 は [ascii.rest](https://github.com/bas3line/ascii)（MIT、© 2026 bas3line）を翻案したものです。詳しくは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) を参照してください。
