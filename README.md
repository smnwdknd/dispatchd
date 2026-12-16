<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.svg">
    <img src="docs/logo-light.svg" alt="Dispatchd" width="420">
  </picture>
</p>

<h3 align="center">A shared project state for teams that work with Claude</h3>

<p align="center">
  Every Claude session reports what is done, open and decided.<br>
  Dispatchd writes it into Markdown roadmaps in your own Git repository.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-E8B923?labelColor=1A1916" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-E8B923?labelColor=1A1916" alt="Python 3.12 or newer">
  <img src="https://img.shields.io/badge/protocol-MCP-E8B923?labelColor=1A1916" alt="Model Context Protocol">
  <img src="https://img.shields.io/badge/self--hosted-Docker-E8B923?labelColor=1A1916" alt="Self-hosted with Docker">
</p>

<p align="center">
  <a href="#try-it-locally">Try it locally</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#run-it-on-a-server">Run it on a server</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

<p align="center">
  <a href="docs/dispatchd-intro.mp4"><img src="docs/dispatchd-intro.gif" alt="Intro: AI sessions work alone, Dispatchd connects them, one person's decision reaches a colleague's session" width="880"></a>
  <br><sub><a href="docs/dispatchd-intro.mp4">Watch with sound (23 s)</a>. The narration is a synthetic voice.</sub>
</p>

## The problem

Each person on your team works with their own Claude. Your session does not know what your colleague's session decided an hour ago. So people write status updates, maintain lists and hold meetings to keep everyone on the same page.

Dispatchd closes that gap. Sessions report while you work, and the next session of a colleague starts with what is new.

> **Status: early.** Dispatchd speaks English and German. Reports from other teams are very welcome.

## How it works

```mermaid
flowchart LR
  A["Your Claude session"] -- "done, open, decided" --> D{{"Dispatchd"}}
  B["Your colleague's session"] -- "reports" --> D
  D -- "writes Markdown" --> R[("Your Git repository")]
  R --> W["Web dashboard"]
  D -- "what is new for you" --> A
  D -- "what is new for you" --> B
```

1. **You work as usual.** The Claude Code plugin greets each session with news for you.
2. **Claude reports.** If a session has been silent for a while (20 minutes by default), the plugin asks for a short report.
3. **Dispatchd writes it down.** Fixed rules put the report into the project's roadmap and commit it. No language model is involved in this step.
4. **Your team knows.** The next session of each person sees what concerns them.

## What it does

- **One entry point for agents.** Sessions talk to Dispatchd over MCP, through the bundled Claude Code plugin or a claude.ai connector.
- **Git is the source of truth.** Roadmaps are plain Markdown in a repository you own. The server writes them with fixed rules, without a language model.
- **Nobody gets work assigned silently.** "Alex could do this" becomes a proposal. It turns into a task only after that person accepts.
- **A guard against leaks.** Text that looks like a key, token or password is refused before it is stored.
- **A web dashboard** for projects, tasks, proposals and administration.
- **Sign-in with one-time links and OAuth.** Every device can be revoked on its own.

## The dashboard

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/my-work-dark.png">
  <img src="docs/my-work-light.png" alt="Dashboard page My work: two proposals wait for an answer, overdue tasks are highlighted">
</picture>

| Projects | Team |
|---|---|
| <img src="docs/projects-dark.png" alt="Project list with progress for each shared project"> | <img src="docs/team-dark.png" alt="Team page with open tasks and current projects for each person"> |

All names and projects in the pictures are invented.

## Try it locally

You need Python 3.12 or newer and Git.

```bash
git clone https://github.com/smnwdknd/dispatchd.git
cd dispatchd/server
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.txt

export DISPATCHD_DEV=1
export DISPATCHD_LANG=en
export DISPATCHD_BASE_URL=http://127.0.0.1:8790
export DISPATCHD_DATA=./data
export DISPATCHD_REPO_REMOTE="$PWD/data/demo-origin.git"

.venv/bin/python -m dispatchd demo-repo
.venv/bin/python -m dispatchd add-person --kz CD --name "Clara Dahl" --admin
.venv/bin/python -m dispatchd check
.venv/bin/python -m dispatchd invite --kz CD
.venv/bin/python -m dispatchd serve
```

`invite` prints a one-time link. Open it in a browser while the server is running.

## Run it on a server

You need a Linux host with Docker Compose, a domain and a reverse proxy that terminates TLS. The installer can add the site to an existing Caddy.

```bash
sudo sh deploy/install.sh --domain dispatchd.example.com --demo --caddy
```

Use `--repo git@github.com:your-org/your-projects.git` instead of `--demo` for real work. The options are listed at the top of [`deploy/install.sh`](deploy/install.sh).

`python -m dispatchd connect-info` prints the values an organization owner enters in claude.ai.

## Repository layout of your projects

```text
team.md
projekte/CD/my-project/roadmap.md        one person
projekte/AB-CD/shared-project/roadmap.md several people, codes in alphabetical order
```

Each person has a short code such as `CD`. A roadmap is plain Markdown:

```markdown
---
project: Customer portal
members: [AB, CD]
status: active
created: 2026-12-16
---

# Customer portal

## Goal
Customers see their orders without calling us.

## Status
2026-12-16: The beta runs with two customers.

## Open
- [ ] Fix the login on phones (@AB, by CD, via Claude, due 2026-12-24, 2026-12-16) ^t-a1b2c

## Decisions
- 2026-12-16: We keep SQLite. One server is enough for now.
```

The folder `projekte/`, the template folder `_vorlage` and the audience values of `ai-act` (`intern`, `kunde`, `oeffentlich`, `offen`) keep their German names in both languages.

## Configuration

| Variable | Meaning | Default |
|---|---|---|
| `DISPATCHD_BASE_URL` | Public address of the instance, required | – |
| `DISPATCHD_LANG` | `en` or `de`: language of the interface, notices and roadmaps | `de`, new installs with `install.sh`: `en` |
| `DISPATCHD_DATA` | Folder for database, key and working copy | `./data` |
| `DISPATCHD_REPO_REMOTE` | Git address of your projects | – |
| `DISPATCHD_BRAND_NAME` | Name shown in the interface | `Dispatchd` |
| `DISPATCHD_PRESENCE` | `private` or `team`: who sees when someone is active | `private` |
| `DISPATCHD_REPORT_INTERVAL_MIN` | Minutes before a session is asked for a report | `20` |
| `DISPATCHD_GUARD_PARAMS` | Also refuse process values such as temperatures | off |
| `DISPATCHD_TRUST_PROXY` | Set to `1` behind your own reverse proxy | off |

All settings are in [`server/dispatchd/config.py`](server/dispatchd/config.py).

## Tests

```bash
cd server
.venv/bin/pip install pytest pytest-asyncio httpx
.venv/bin/python -m pytest -q
```

## What it does not do

- It does not decide anything for you and does not assign work without a yes.
- It is not a password vault. The guard refuses known patterns, it cannot catch everything.
- It does not see sessions that are not connected or that you mark as private.

## Contributing and security

Good places to start: more languages, a guide for other MCP clients, and tests of the installer on more Linux distributions.

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

MIT, see [LICENSE](LICENSE). The bundled fonts are under the SIL Open Font License, see [`server/dispatchd/static/fonts`](server/dispatchd/static/fonts).

Dispatchd is an independent project and is not affiliated with Anthropic. Claude is a trademark of Anthropic.
