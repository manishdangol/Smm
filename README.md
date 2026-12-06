# Facebook AI Page Manager

A local Windows tool that keeps a new Facebook page active with three posts a day
about AI news, free AI tools, and free-tier how-tos, and replies to most comments
every 15–20 minutes. It uses Playwright browser automation with a persistent local
profile — **not** the Facebook Graph API. The agent acts strictly as the Page.
The page does not exist yet; the owner creates and verifies it once, manually.

## Safety notes

- **`DRY_RUN=true` by default.** Drafts and decisions are recorded, but nothing is
  published or submitted. Flip to `false` only after reviewing dry-run output.
- **First-run setup is manual.** The owner logs in, creates the page if needed,
  and confirms admin access in a headed browser. The agent never automates page
  creation, account recovery, CAPTCHA, or checkpoint bypass.
- **Browser automation is account-sensitive.** Use the dedicated local profile in
  `data/browser-profile/`, keep Chrome/Playwright updated, and do not leave the
  headed setup browser unattended. If Facebook shows a login challenge, 2FA,
  CAPTCHA, checkpoint, session expiry, page-missing, or admin problem, the job
  stops and raises an attention item. Never paste credentials into source or
  `.env`; log in yourself in the browser window.
- **No paid-tool access.** No paid hands-on claims or paid-only walkthroughs.
  Paid plans may be mentioned only from verifiable official public information
  with a "check current pricing/features" note.
- **Replies are guarded.** Spam/noise is skipped; abuse, sensitive topics, DM
  requests, and low-confidence cases are flagged with no public reply. No arguing,
  no DMs, no invented facts.
- **Failures are visible.** Logins/checkpoints/session expiry/page issues write a
  `needs_attention` record (`data/needs_attention.json`), log locally, and attempt
  a Windows desktop notification. A cross-process lock prevents overlapping jobs;
  locked runs wait briefly then skip. Missed post slots are skipped, never batched.
- **Secrets stay local.** Keys and page URL live in `.env`, which is gitignored;
  `.env.example` is committed. The browser profile stays in `data/browser-profile/`.

## Exact Windows setup

Run every command from `C:\Users\Manish Dangol\SMM` in PowerShell.

### 1. Create the venv and install dependencies

```powershell
cd C:\Users\Manish Dangol\SMM
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m playwright install chromium
```

`python -m venv .venv` works too if `py -3.12` is not on PATH. Python 3.12+ is
required. `playwright install chromium` downloads the browser used by the
persistent profile; `smm doctor` reports whether it is present.

### 2. Configure `.env`

```powershell
Copy-Item .env.example .env
notepad .env
```

Set at least `OPENAI_API_KEY` and `FACEBOOK_PAGE_URL` (the real page URL you will
create). Keep `DRY_RUN=true`. The copied template loads as-is: `NEWS_FEEDS` is
commented out so the curated defaults apply. To override it, use a JSON list, e.g.
`NEWS_FEEDS=["https://openai.com/news/rss.xml"]`. The timezone is an explicit
`Asia/Kathmandu` default and is never guessed at runtime. `POST_TIMES` and
`COMMENT_SCAN_MINUTES` come from settings; `smm install-schedule` converts
configured post times from `TIMEZONE` to the host PC's local time before
registering Windows tasks.

### 3. Initialize state and do the manual page setup

```powershell
.venv\Scripts\smm.exe init-db
.venv\Scripts\smm.exe setup-login
```

`setup-login` opens a **headed** Chromium window using `data/browser-profile/`.
In that window: log in to Facebook (complete any 2FA/checkpoint yourself), create
the page if it does not exist yet, and confirm you have admin access. Close the
browser or press Enter in the terminal to save the session. The agent never
creates the page or automates a challenge.

### 4. Check health and run dry-run jobs

```powershell
.venv\Scripts\smm.exe doctor
.venv\Scripts\smm.exe run-post
.venv\Scripts\smm.exe run-comments
```

`doctor` checks `.env`, the SQLite schema, the browser profile, Playwright
Chromium, and the dry-run flag. A non-zero exit means a prerequisite is missing.
Both job commands print a status and counts; exit code `1` means an error or a
needs-attention stop, while a locked skip exits `0`.

Inspect what happened:

```powershell
Get-ChildItem logs
Get-Content data\needs_attention.json
.venv\Scripts\python -c "import sqlite3; c=sqlite3.connect('data/smm.sqlite'); print(c.execute('SELECT status, COUNT(*) FROM posts GROUP BY status').fetchall()); print(c.execute('SELECT status, COUNT(*) FROM comments GROUP BY status').fetchall())"
```

Dry-run posts must have `status=dry_run` with no `published_url`; dry-run replies
must have no `replied_at`. Nothing is public yet.

### Dry-run verification checklist

Run every check with `DRY_RUN=true` (the default). The automated checks need no
real Facebook page: browser locators, RSS fetches, and the LLM client are faked,
while the jobs, SQLite state, lock, attention handling, and publish/reply flows
are real.

- [ ] `smm init-db` creates SQLite: `data/smm.sqlite` exists with `posts`,
      `comments`, `runs`, and `attention` tables.
- [ ] `smm setup-login` opens a **headed** browser at the configured page URL;
      the owner logs in, creates the page if needed, confirms admin access, and
      closes the browser to save the profile.
- [ ] `smm run-post` logs the draft and returns `status=ok` with
      `dry_run_posts=1`. The new `posts` row has `status=dry_run`, `dry_run=1`,
      an empty `published_url`, and a NULL `published_at`.
- [ ] `smm run-comments` logs classifications and drafted replies, returns
      `status=ok` with `dry_run_replies=1`. Replied rows have `status=dry_run`,
      `dry_run=1`, and NULL `replied_at`; flagged comments stay `status=flagged`
      with no reply text and no submit action.
- [ ] Simulated locked run skips cleanly. Hold the real lock on a separate
      handle while starting a job:

      ```powershell
      .venv\Scripts\python -c "from smm.config import load_settings; from smm.lock import acquire_job_lock; from smm.jobs.post_job import run_post_job; s=load_settings(); s.lock_timeout_seconds=0.2; h=acquire_job_lock(s.lock_path); print('status=' + run_post_job(s).status.value); h.release()"
      ```

      Expect `status=skipped_locked`, exit code 0, no browser launch, and no new
      `runs` row. `run-comments` behaves the same way.
- [ ] Simulated login/checkpoint stop writes attention. Point the page URL at a
      checkpoint URL for one command, then restore it:

      ```powershell
      $env:FACEBOOK_PAGE_URL = "https://www.facebook.com/checkpoint/"
      .venv\Scripts\smm.exe run-post
      Remove-Item Env:\FACEBOOK_PAGE_URL
      ```

      Expect `status=needs_attention` (exit code 1), an `attention` row, a new
      item in `data/needs_attention.json`, a local log entry, a Windows toast
      attempt, and zero post/reply rows.

Reproduce the automated equivalent:

```powershell
.venv\Scripts\python -m pytest tests/test_integration_dry_run.py -v
.venv\Scripts\python -m pytest -v
.venv\Scripts\python -m ruff check src tests
```

The integration tests assert that neither dry-run flow looks up or clicks any
selector in `PUBLIC_ACTION_SELECTORS` (the publish/reply submit controls), that
reruns never duplicate a post or reply, and that the checkpoint/lock paths leave
no partial public action. `DRY_RUN` is never flipped to false by these checks.

### 5. Enable live mode only after reviewing dry-run output

Edit `.env` and set:

```dotenv
DRY_RUN=false
```

Run `smm doctor` again and confirm it reports `LIVE MODE`. Only then install the
schedule.

### 6. Install scheduled tasks

```powershell
.venv\Scripts\smm.exe install-schedule --times 09:00,13:00,19:00 --comment-interval 20
```

Equivalent direct invocation:

```powershell
.\scripts\install_tasks.ps1 -Times 09:00,13:00,19:00 -CommentInterval 20
```

Both register four tasks in Windows Task Scheduler:

| Task name | Schedule |
| --- | --- |
| `SMM-Post-1` | Daily at configured post slot 1 |
| `SMM-Post-2` | Daily at configured post slot 2 |
| `SMM-Post-3` | Daily at configured post slot 3 |
| `SMM-Comments` | Every configured comment interval |

`POST_TIMES` and `COMMENT_SCAN_MINUTES` default from `.env` settings. Post times
are interpreted in `TIMEZONE` and converted to host local time by
`smm install-schedule` before being passed to Task Scheduler. The comment
interval accepts 15–20 minutes; times are three `HH:MM` slots. Tasks run with
working directory `C:\Users\Manish Dangol\SMM` and call
`.venv\Scripts\python -m smm run-post` / `run-comments`. `StartWhenAvailable` is
false, so missed slots are skipped instead of replayed as a catch-up burst. The
cross-process lock means an overlapping run waits briefly and then skips.

### 7. Uninstall scheduled tasks

```powershell
.\scripts\uninstall_tasks.ps1
```

This removes the four `SMM-*` tasks. Use `-TaskPrefix` on install/uninstall if you
registered tasks under a custom prefix.

## Optional CapCut MCP integration

CapCut editing is an **optional integration**, separate from the Facebook jobs
and their Windows schedules. It uses the upstream CapCut MCP server with the
VectCutAPI backend.

Prerequisites:

- Node.js and npm
- Python 3.12+
- FFmpeg (required by VectCutAPI)
- Git

From the project root, run setup once:

```powershell
.\scripts\setup_capcut.ps1
```

This clones the upstream projects into ignored `tools/` directories, installs
their dependencies, and builds the MCP server. It does not start either
service or create a CapCut draft.

In a separate PowerShell window, start the backend:

```powershell
.\scripts\start_vectcutapi.ps1
```

The backend listens on `http://localhost:9001` by default. Check the local
installation from another window:

```powershell
.\scripts\check_capcut.ps1
```

OpenCode reads the project-level `opencode.json` configuration and connects to
the local `capcut` MCP server over stdio. After setup, save the configuration
or run `/reload` in OpenCode; no service restart is needed for configuration
changes. The configured `CAPCUT_API_URL` can be changed by passing `-ApiUrl`
to the setup, startup, and health-check scripts and by updating
`opencode.json` for the OpenCode session.

If the health check reports a missing build or virtual environment, rerun
`setup_capcut.ps1`. If it reports an unreachable backend, keep
`start_vectcutapi.ps1` running and verify that port `9001` is available.

## CLI reference

| Command | Purpose |
| --- | --- |
| `smm init-db` | Create/verify the SQLite schema |
| `smm setup-login` | Headed manual login, page creation, and admin check |
| `smm run-post` | One guarded post run (dry-run unless `DRY_RUN=false`) |
| `smm run-comments` | One guarded comment scan/reply run |
| `smm doctor` | Check `.env`, DB, profile, Playwright, and dry-run status |
| `smm install-schedule --times 09:00,13:00,19:00 --comment-interval 20` | Register Windows tasks |

Every command also works as `.venv\Scripts\python -m smm <command>`.

## Development

```powershell
.venv\Scripts\python -m pytest -v
.venv\Scripts\python -m ruff check src tests
```
