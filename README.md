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
`Asia/Kathmandu` default and is never guessed at runtime.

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
| `SMM-Post-1` | Daily at 09:00 |
| `SMM-Post-2` | Daily at 13:00 |
| `SMM-Post-3` | Daily at 19:00 |
| `SMM-Comments` | Every 20 minutes |

The comment interval accepts 15–20 minutes; times are three `HH:MM` slots. Tasks
run with working directory `C:\Users\Manish Dangol\SMM` and call
`.venv\Scripts\python -m smm run-post` / `run-comments`. `StartWhenAvailable` is
false, so missed slots are skipped instead of replayed as a catch-up burst. The
cross-process lock means an overlapping run waits briefly and then skips.

### 7. Uninstall scheduled tasks

```powershell
.\scripts\uninstall_tasks.ps1
```

This removes the four `SMM-*` tasks. Use `-TaskPrefix` on install/uninstall if you
registered tasks under a custom prefix.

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
