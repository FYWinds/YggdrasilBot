<div align="center">

# YggdrasilBot

**An LLM agent that lives in QQ group chats, and remembers them.**

It answers when asked, checks its facts with real tools, reads what people post,<br/>
remembers each group, and does actual work in a sandboxed Linux workspace.

[![CI](https://github.com/FYWinds/YggdrasilBot/actions/workflows/ci.yaml/badge.svg)](https://github.com/FYWinds/YggdrasilBot/actions/workflows/ci.yaml)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![NoneBot2](https://img.shields.io/badge/NoneBot2-Milky%20%2B%20OneBot%20v11-ea5252)
![Kubernetes](https://img.shields.io/badge/runs%20on-Kubernetes-326CE5?logo=kubernetes&logoColor=white)
[![License](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)

[**Features**](#features) &nbsp;&nbsp;&nbsp; [**Architecture**](#architecture) &nbsp;&nbsp;&nbsp; [**Quick start**](#quick-start) &nbsp;&nbsp;&nbsp; [**Deployment**](deploy/README.md) &nbsp;&nbsp;&nbsp; [**Development**](#development)

</div>

## Sponsors

**[NearToken](https://neartoken.cc)** sponsors YggdrasilBot. It is a unified AI API gateway: one OpenAI-compatible
API key for the models of many providers.

## Features

<table>
<tr>
<td width="50%" valign="top">

### Conversation

- **Answers when addressed**: by @mention, reply, name, or your own trigger rules. It never answers other bots.
- **Checks first**: searches the web and the group's history, then replies with sections and cited sources.
- **Keeps the thread**: reply to an answer and it goes on from there, with everything it had looked up.
- **TL;DR**: reply `tldr` to a message, link, file or forwarded chat log.
- **Link cards**: `xgg <link>` turns a social media post into a picture, translated into Chinese.
- **Easy to stop**: recall your question to cancel it, or ask the bot to recall its answer.

</td>
<td width="50%" valign="top">

### Reading

- **Links**: site adapters for GitHub, Bilibili, YouTube, Hacker News and many more, then a real Chrome for pages that
  need one.
- **X**: full posts with their conversation, and search through Grok.
- **Files**: PDF (scanned ones too), Office documents, text and code.
- **Images**: seen by vision models, animated stickers included.
- **Forwarded chat logs**: expanded, however deeply nested.

</td>
</tr>
<tr>
<td width="50%" valign="top">

### Memory

- **Topics, daily digests, glossary and member profiles**, written from the chat and curated in the background.
- **Hybrid search**: BM25 with Chinese word segmentation plus embeddings.
- **Picture search**: find a picture by what it shows, or by a similar one.
- **Stickers**: collected, tagged, and now and then sent where one fits (off by default).
- **Privacy**: members opt out with `不要记我`, or delete what is stored with `忘记我`.

</td>
<td width="50%" valign="top">

### Work

- **Workspaces**: persistent Linux sandboxes (gVisor) with a shell, IPython and a headless browser.
- **Background jobs** report back to the group when they finish.
- **Scripts can use the bot's tools**: one script can batch dozens of searches, or count through the chat history.
- **Publishing**: put a service from a workspace on a public link.
- **Rendering**: Markdown, math, code, Mermaid and HTML as sharp images, and image generation.

</td>
</tr>
<tr>
<td width="50%" valign="top">

### Control

- **Dashboard** for models, triggers, prompts, memory, jobs and every past run. Changes apply at once and are audited.
- **Settings per group**: persona, tools and limits.
- **Operations by chat**: superusers run the bot with `ops <指令>` in plain language.
- **Any model**: OpenAI- and Anthropic-compatible providers, one route per task, with fallbacks.

</td>
<td width="50%" valign="top">

### Safety

- **Limits**: request rate and concurrency, and a daily token budget per group.
- **Input filter**: refuse requests that match a regular expression.
- **Moderation** (optional): a guard model holds suspicious replies for review.
- **Isolation**: SSRF-guarded fetching, untrusted content fenced in prompts, permissions decided in code.
- **Observability**: OpenTelemetry traces, metrics and logs.

</td>
</tr>
</table>

<details>
<summary><b>All agent tools</b></summary>

| Group | Tools |
|---|---|
| Web | `web_search`, `read_url`, `search_x`, `read_x` |
| Attachments | `view_image`, `read_file`, `expand_forward` |
| Group history | `search_history`, `get_messages_around`, `recent_chat`, `search_images`, `lookup_glossary`, `get_profile` |
| Pictures | `render_markdown`, `render_mermaid`, `render_html`, `generate_image` |
| Workspaces | `open_workspace`, `sh`, `py`, `sandbox_put`, `reset_workspace` |
| Background jobs | `background`, `jobs`, `cancel_job` |
| Actions | `recall_message`, `record_feedback` |
| QQ group (on demand) | `member_info`, `group_info`, `get_avatar`, `group_files`, `upload_file`, `nudge`, `bot_status` |
| Memory (on demand) | `list_topics`, `edit_topic`, `set_topic_status`, `save_term`, `delete_term`, `list_facts`, `save_fact`, `set_fact_status`, `edit_profile`, `clear_profile`, `set_recording` |

</details>

## Architecture

```mermaid
flowchart LR
  qq([QQ]) <--> endpoint["<b>QQ endpoint</b><br/>Yogurt or SnowLuma"]
  endpoint <--> bot
  admin([Admin]) -- SSO proxy --> bot

  subgraph cluster[Kubernetes namespace]
    bot["<b>bot</b><br/>agents, dashboard, API"]
    scheduler["<b>scheduler</b><br/>cron"]
    worker["<b>worker</b><br/>memory pipelines"]
    store[("PostgreSQL<br/>Redis")]
    services["<b>services</b><br/>render, browser,<br/>embeddings, moderation"]
    sandbox["<b>workspaces</b><br/>gVisor pods"]
  end

  scheduler --> worker
  bot & worker --> store
  bot & worker --> services
  bot <--> sandbox
  bot & worker --> llm["LLM providers"]
```

The bot owns the only QQ connection: [Yogurt](https://acidify.ntqqrev.org/docs/yogurt/start) (Milky, recommended) or
[SnowLuma](https://github.com/SnowLuma/SnowLuma) (OneBot v11). Heavy work runs in the worker. Bot, worker, scheduler
and migration share one image.

## Quick start

For local development you need [uv](https://docs.astral.sh/uv/), Node 22+, Docker and a QQ endpoint logged in to the
bot's account.

```sh
# Postgres with pg_search + pgvector, and Redis
docker run -d --name ygg-pg -p 5432:5432 \
  -e POSTGRES_USER=ygg -e POSTGRES_PASSWORD=ygg -e POSTGRES_DB=ygg paradedb/paradedb:0.26.0-pg18
docker run -d --name ygg-redis -p 6379:6379 redis:8

cp .env.example .env    # then set YGG_SECRET_KEY and YGG_SUPERUSERS
uv sync
uv run alembic upgrade head
(cd web && npm ci && npm run build)

# each in its own terminal
uv run python -m yggdrasil
uv run taskiq worker yggdrasil.app.worker.broker:broker yggdrasil.app.worker.tasks
uv run taskiq scheduler yggdrasil.app.worker.broker:scheduler yggdrasil.app.worker.tasks
```

Then open the dashboard at http://127.0.0.1:8192/ (no login with the values in `.env.example`):

1. **设置 → QQ 连接**: Yogurt's address `http://127.0.0.1:3000` and its access token.
2. **Providers**: an LLM provider and an embedding provider.
3. **Models**: a model for each task route, and an embedding space.
4. **Groups**: enable a group, then @mention the bot there.

<details>
<summary><b>Set up Yogurt (Milky, recommended)</b></summary>

Install it with `npm install -g @acidify/yogurt` and run `yogurt` once in an empty directory. Stop it and edit the
`config.json` it wrote:

| Key | Value |
|---|---|
| `protocol.uin` | the bot's QQ number |
| `protocol.os` | `Linux` |
| `protocol.version` | a fixed Linux QQ build such as `46494` (current builds reject `fetched`) |
| `protocol.signApiUrl`, `protocol.pcLagrangeSignToken` | a PC signing API (Lagrange V2 style). Yogurt ships none; bring your own |
| `milky.http.accessToken` | a random token |
| `milky.reportSelfMessage` | `false`: the bot records its own messages |

Start `yogurt` again and scan the QR code with the bot account's phone. The session is kept for later starts.

</details>

<details>
<summary><b>Use SnowLuma instead (OneBot v11)</b></summary>

Point its reverse WebSocket client at `ws://127.0.0.1:8192/onebot/v11/ws`, with `ONEBOT_ACCESS_TOKEN` from `.env` as
the access token, array message format, and self messages off. Skip step 1 above.

</details>

<details>
<summary><b>Optional services and the dashboard's dev server</b></summary>

```sh
# render_* tools; then set YGG_RENDER_URL=http://127.0.0.1:8580
docker build -t ygg-render render
docker run -d --name ygg-render -p 8580:8080 --tmpfs /tmp --shm-size 1g ygg-render

# read_url's real Chrome; then set YGG_BROWSER_URL=http://127.0.0.1:8680
docker build -t ygg-browser -f browser/Dockerfile .
docker run -d --name ygg-browser -p 8680:8080 --tmpfs /tmp --shm-size 1g ygg-browser

# the dashboard with hot reload (proxies /api to port 8192)
cd web && npm run dev

# the dashboard API alone, without a QQ connection
uv run uvicorn yggdrasil.app.admin.standalone:app --port 8192
```

</details>

## Deployment

Production runs on Kubernetes. The [deployment guide](deploy/README.md) walks through a complete install with the
manifests in [`deploy/example/`](deploy/example).

## Development

```sh
uv run ruff format --check . && uv run ruff check . && uv run basedpyright
uv run alembic upgrade head && YGG_TEST_DB=1 uv run pytest -q    # deletes rows: use a disposable database
(cd web && npx tsc -b --noEmit)
(cd render && npx tsc --noEmit -p .)

# after changing the admin API: regenerate the dashboard client
uv run python -m yggdrasil.app.admin.dump_openapi > web/openapi.json && (cd web && npm run gen)
```

Without `YGG_TEST_DB=1` the database tests are skipped. The tests of the sandbox image need a sandboxd container
(`sandbox/Dockerfile`, target `sandboxd-test`) and `YGG_TEST_SANDBOXD_REST`, `_GRPC` and `_TOKEN`.

<details>
<summary><b>Repository layout</b></summary>

```
yggdrasil/      a layer imports only from those above it (tests/test_architecture.py)
  core/           config, logging, database, settings, prompt templates
  qq/             QQ protocols: Milky and OneBot v11
  llm/            model routes, streaming, balances
  tools/          web reading and search, documents, the browser service
  sandbox/        workspaces
  domain/         what the bot knows and keeps: chat, memory, stickers, pictures, jobs, settings
  runs/           one request from admission to answer: limits, agents, tools, ops
  app/            ways in: bot, dashboard API, worker, command line
  devtools/       synthetic seed data
migration/      Alembic migrations
web/            dashboard (React)
render/         render service (Node + Chromium)
browser/        browser service image
sandbox/        workspace image
deploy/         deployment guide and example manifests
```

</details>

<details>
<summary><b>Releases</b></summary>

Each image has its own git tag; one commit may carry several.

| Tag | Image |
|---|---|
| `vX.Y.Z` | `yggdrasil-bot` (bot, worker, scheduler, migration) |
| `sandbox-vX.Y.Z` | `yggdrasil-sandbox` |
| `render-vX.Y.Z` | `yggdrasil-render` |
| `browser-vX.Y.Z` | `yggdrasil-browser` |

</details>

## Built with

Thanks to everyone who writes and maintains these projects.

| Area | Projects |
|---|---|
| QQ | [Yogurt](https://github.com/LagrangeDev/acidify), [SnowLuma](https://github.com/SnowLuma/SnowLuma), [NoneBot2](https://github.com/nonebot/nonebot2) |
| Agents | [pydantic-ai](https://github.com/pydantic/pydantic-ai) |
| Storage and jobs | [PostgreSQL](https://www.postgresql.org), [ParadeDB](https://github.com/paradedb/paradedb), [pgvector](https://github.com/pgvector/pgvector), [SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy), [Alembic](https://github.com/sqlalchemy/alembic), [Redis](https://github.com/redis/redis), [taskiq](https://github.com/taskiq-python/taskiq) |
| Local models | [llama.cpp](https://github.com/ggml-org/llama.cpp), [Qwen3-Embedding](https://github.com/QwenLM/Qwen3-Embedding), [Qwen3Guard](https://github.com/QwenLM/Qwen3Guard) |
| Web and documents | [curl_cffi](https://github.com/lexiforest/curl_cffi), [trafilatura](https://github.com/adbar/trafilatura), [patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright), [nodriver](https://github.com/ultrafunkamsterdam/nodriver), [markitdown](https://github.com/microsoft/markitdown), [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) |
| Rendering | [Playwright](https://github.com/microsoft/playwright), [markdown-it](https://github.com/markdown-it/markdown-it), [Shiki](https://github.com/shikijs/shiki), [KaTeX](https://github.com/KaTeX/KaTeX), [Mermaid](https://github.com/mermaid-js/mermaid), [DOMPurify](https://github.com/cure53/DOMPurify) |
| Workspaces | [agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox), [gVisor](https://github.com/google/gvisor) |
| Dashboard | [React](https://github.com/facebook/react), [Vite](https://github.com/vitejs/vite), [shadcn/ui](https://github.com/shadcn-ui/ui), [TanStack Query](https://github.com/TanStack/query), [TanStack Router](https://github.com/TanStack/router), [Hey API](https://github.com/hey-api/hey-api) |
| Tooling | [uv](https://github.com/astral-sh/uv), [ruff](https://github.com/astral-sh/ruff), [basedpyright](https://github.com/DetachHead/basedpyright), [loguru](https://github.com/Delgan/loguru) |

## License

[GNU Affero General Public License v3.0 or later](LICENSE). If you run a modified version as a network service, you
must offer its users the corresponding source.
