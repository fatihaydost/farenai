<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg" />
  <img alt="FarenAI" src="docs/brand/logo-light.svg" height="64" />
</picture>

**Watch any web page. Hear about it only when it changes.**

[![CI](https://github.com/fatihaydost/farenai/actions/workflows/ci.yml/badge.svg)](https://github.com/fatihaydost/farenai/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-1D4B43.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-1D4B43.svg)
![Runs locally](https://img.shields.io/badge/runs-locally-1D4B43.svg)

**English** · [Türkçe](README.tr.md) · [Website](https://fatihaydost.github.io/farenai/)

</div>

FarenAI turns web pages into live tables and tells you when something on them actually changes. You give it a URL and say what to watch. An AI agent studies the page once and writes a small extractor for it. From then on the checks run on your machine, inside an offline Docker sandbox, without calling an AI model: they cost $0. When a record is added, changed or removed, you get a short briefing that says what moved and links to it. When the site redesigns and the extractor breaks, FarenAI notices, repairs the extractor itself and shows you the diff.

<p align="center">
  <img src="docs/media/farenai-demo-en.gif" alt="FarenAI in 26 seconds: add a page, the agent reads it, approve once, get a briefing when it changes, and watch it repair itself after a redesign" width="800" />
</p>

## How it works

1. **Add a page.** Paste a URL and describe what to track, or start from an example (scholarships, prices and stock, product catalogs, official announcements).
2. **An agent reads it.** The Explorer agent looks at the page, writes a Python extractor, tests it in a sandbox with no network and shows you sample records.
3. **You approve once.** Approving locks the fields and the record key. Two independent checks then verify the extractor against the live page, after which routine checks make no AI calls.
4. **Changes become briefings.** When records change, the Analyst writes a short summary with links. Unchanged checks stay silent. Put related pages in a **group** to get one briefing for all of them.
5. **Breakage heals itself.** If the page layout changes, a Health Canary tells a real redesign apart from an empty or legitimately shorter page. The model reads the new page once and lists its records, and an algorithm derives the extraction rules from that list. If no rules fit, the model writes code instead. Either goes live only if it returns exactly the records the model read; otherwise you decide. For PDF, JSON and paged sources, a fix is checked against the known records that the page still shows. The last good records stay visible while the fix is verified.

## Features

- **Static pages, JavaScript apps and PDFs.** FarenAI picks the lightest way to read a page: plain HTTP, a sandboxed PDF parser, or an isolated headless browser for pages rendered by JavaScript.
- **$0 steady state.** Routine checks run a deterministic extractor. AI is used to learn a page, to summarize real changes and to repair breakage, and only free OpenRouter models are allowed unless you opt in to paid ones.
- **Briefings you can tune.** Mark items as relevant or not, then turn that feedback into mute and boost rules that filter changes before any AI call.
- **Agent X-Ray.** See every run, the token usage, each extractor version, the line-by-line diff of a repair, and roll back with one click.
- **Notifications.** Web alerts in the app, and optional Telegram messages with feedback buttons.
- **Tools with approval.** Connect MCP servers. Tools start disabled, and any action the Analyst proposes waits in a queue until you approve it.
- **Turkish and English.** The interface, the briefings and the agents' notes follow the language you pick in Settings.
- **Local and private.** The API listens only on your machine, secrets are encrypted at rest, and outbound requests to private or internal addresses are blocked.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/en/01-today.png" alt="Today page with three updates in a group and all sources healthy" /></td>
    <td width="50%"><img src="docs/screenshots/en/05-source.png" alt="A watched source: its records on the left, and a radar that marks one new and two changed records" /></td>
  </tr>
  <tr>
    <td><sub><b>Today.</b> What changed since midnight, by group.</sub></td>
    <td><sub><b>Source.</b> Records on the left; the radar marks what is new or changed.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/en/06-group.png" alt="A group page with one AI summary for its sources and a map of them" /></td>
    <td><img src="docs/screenshots/en/04-schema.png" alt="The approval screen lists the fields to watch and how often the page is checked" /></td>
  </tr>
  <tr>
    <td><sub><b>Group.</b> Related sources with one summary for what changed.</sub></td>
    <td><sub><b>Approval.</b> The fields to watch and how often. Click a field's tag to stop tracking changes to it.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/en/08-self-healed.png" alt="The X-Ray history of a source whose extractor was repaired after a redesign" /></td>
    <td><img src="docs/screenshots/en/09-xray-diff.png" alt="X-Ray shows the extractor versions and the diff of the automatic repair" /></td>
  </tr>
  <tr>
    <td><sub><b>Self-healing.</b> The site was redesigned, the extractor repaired itself and is being verified again.</sub></td>
    <td><sub><b>X-Ray.</b> Extractor versions, the repair diff and one-click rollback.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/en/07-alerts.png" alt="An open alert with links to the changed records" /></td>
    <td><img src="docs/screenshots/en/11-settings.png" alt="Settings: AI providers and which model does which job" /></td>
  </tr>
  <tr>
    <td><sub><b>Alerts.</b> Every summary in one inbox, with links to the changed records.</sub></td>
    <td><sub><b>Settings.</b> AI providers, and which model does which job.</sub></td>
  </tr>
</table>

<details>
<summary>More: light mode and phone</summary>
<br />
<img src="docs/screenshots/en/05-source-light.png" alt="Source page in light mode" width="100%" />
<p align="center"><img src="docs/screenshots/en/10-mobile.png" alt="Source page on a phone" width="320" /></p>
</details>

## Getting started

### Prerequisites

- Python 3.12 or newer and [uv](https://docs.astral.sh/uv/)
- Node.js 20 or newer and npm
- Docker, running (extractors and PDF parsing run in containers)
- An [OpenRouter](https://openrouter.ai/) API key for the AI agents. Free models are used by default.

### 1. Install

```bash
git clone https://github.com/fatihaydost/farenai.git
cd farenai
uv sync
uv run faren sandbox build      # the offline extractor sandbox
uv run faren browser build      # optional: needed only for JavaScript-rendered pages (~1 GB)
```

### 2. Add your API key

```bash
mkdir -p ~/.config/faren
echo "OPENROUTER_API_KEY=sk-or-v1-..." > ~/.config/faren/.env
chmod 600 ~/.config/faren/.env
```

You can also export `OPENROUTER_API_KEY` in your shell, or point `FAREN_SECRETS_PATH` at another file.

### 3. Run

Start the server in one terminal and the web app in another:

```bash
uv run faren                 # API on http://127.0.0.1:8000, with the scheduler
```

```bash
cd frontend
npm install
npm run dev                  # web app on http://127.0.0.1:5173
```

Open http://127.0.0.1:5173 and click **Add source**.

> [!TIP]
> Want to try it without touching real websites? `uv run faren demo` starts the API together with a small local test site (http://127.0.0.1:8765/announcements) whose layout you can change on demand. Use it to watch a real change and a self-repair happen within a minute. The demo prints the commands for switching the test site between versions.

### Run it on a server

Checks stop when your computer is off. To keep them running, install FarenAI on a Linux server with Docker:

```bash
git clone https://github.com/fatihaydost/farenai.git
farenai/deploy/install.sh
```

It asks for a password in the browser and keeps its own rootless Docker engine, separate from the server's. See [docs/self-hosting.md](docs/self-hosting.md).

## Using FarenAI

**Add a source.** Click **Add source**, enter a name and the page URL, and optionally describe what to track, for example "new scholarship calls with deadline and amount". Pick an example to fill the description for common cases. Leave the reading method on automatic unless the page needs a browser.

**Approve the preview.** After a few seconds FarenAI shows the records it found and the fields it will lock. Fields that change on almost every visit, such as ranks, scores, votes or view counts, should not raise alerts: click their **Tracked** tag to switch tracking off before you approve. If the preview is wrong, use **Retry with feedback** and say what to fix. Choose how often the page is checked, once an hour by default, and approve. The first check runs right away.

**Let it verify.** The source starts in *Verifying 0/2*. Each check compares the extractor with an independent reading of the page. Once two different record sets agree, the source switches to **Auto ($0)**. Change the interval or switch off **Automatic checks** in the source's **Checks** tab, or press **Check now** at any time. A page that suddenly comes back empty does not remove your records: FarenAI believes it only after three empty checks over at least an hour. A source that needs your attention sends an alert and is still retried, at most once an hour.

**Read briefings.** When records change, a change summary appears on the source page and in **Alerts**. Rate items with 👍 or 👎. Create a group to collect several sources under one briefing and one schedule.

**Tune the noise.** In **Settings → Notifications** add mute rules (for example "Sponsored"), boost rules, or click **Distill from feedback** to turn your ratings into rules. Mute rules drop matching changes before any AI call.

**When a site changes.** You do not need to do anything. The source shows *Repairing*, then *Verifying*, and returns to Auto once the repaired extractor is confirmed. Open **X-Ray** on the source to see what changed in the extractor, test an edit in the sandbox, or roll back to an earlier version.

**Remove a source.** At the bottom of the source page, **Delete source** removes it with its records, history and versions after a confirmation.

**Telegram (optional).** Add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` to `~/.config/faren/.env`, restart the server, then enable alerts and send a test message in **Settings → Notifications**.

## Configuration

FarenAI reads settings from environment variables or from `~/.config/faren/.env`.

| Variable | Purpose | Default |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | Key for the AI agents | not set: AI features are off |
| `FAREN_SECRETS_PATH` | Alternative secrets file | `~/.config/faren/.env` |
| `FAREN_DB_PATH` | SQLite database location | `~/.local/share/faren/faren.db` |
| `FAREN_ALLOW_PAID_MODELS` | Set to `1` to allow paid models | free models only |
| `FAREN_GLOBAL_DAILY_TOKEN_BUDGET` | Daily token cap across all agents | `1000000` |
| `FAREN_MASTER_KEY_PATH` | Key that encrypts stored secrets | `~/.config/faren/master.key` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram notifications | not set |

Models, fallback order and token usage are managed in **Settings → Models**. Login headers or cookies for protected pages go to **Settings → Secrets**, encrypted and bound to the domains you allow.

> [!NOTE]
> If you use `--db-path` or `FAREN_DB_PATH`, build the images for that data directory too: `uv run faren --db-path <path> sandbox build` (and `browser build`). Each data directory keeps its own pinned image IDs.

## Security

- Generated extractors and PDF parsers run as a non-root user in a read-only container with no network, no capabilities and memory, CPU and process limits.
- JavaScript pages render in a separate browser container whose only way out is a proxy on the host that allows ports 80 and 443 to public addresses.
- Every outbound request resolves DNS first and refuses private, loopback, link-local and cloud-metadata addresses.
- The API binds to `127.0.0.1` only and checks the `Host` and `Origin` headers.
- Page text is passed to the models as untrusted data, links in briefings come only from extracted records, and secrets are scrubbed from logs, snapshots and prompts.
- The Analyst cannot run tools on its own. MCP tools start disabled and every proposed action waits for your approval.

## Development

```bash
uv run ruff check backend && uv run mypy backend
uv run pytest -m "not docker and not llm_live"     # fast suite
uv run pytest -m docker                            # real Docker sandbox and browser tests
cd frontend && npm run typecheck && npm test && npm run build
```

The backend is a FastAPI app with SQLite (`backend/faren`), the web app is React and TypeScript built with Vite (`frontend`). FarenAI is released under the [MIT license](LICENSE).
