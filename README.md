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

## Basic setup (placeholders — final CLI steps land with the CLI task)

Run all commands from `C:\Users\Manish Dangol\SMM`:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m playwright install chromium
Copy-Item .env.example .env   # then edit .env (never commit it)
```

Required `.env` values: `OPENAI_API_KEY`, `FACEBOOK_PAGE_URL`. The default timezone
is `Asia/Kathmandu` and is configurable via `TIMEZONE`; it is never guessed at runtime.
The copied template loads as-is: `NEWS_FEEDS` is commented out so the curated defaults
apply. To override it, use a JSON list, e.g.
`NEWS_FEEDS=["https://openai.com/news/rss.xml"]`.

First-run manual step (command arrives with the CLI task):

1. Open a **headed** browser with the persistent profile (`smm setup-login`).
2. Log in to Facebook, create the page if needed, and confirm admin access.
3. Close the browser so the session is saved locally.
4. Keep `DRY_RUN=true` while validating drafts and classifications.

Scheduled tasks (post x3/day, comments every 15–20 minutes) are installed later with
`smm install-schedule`; job commands are `smm run-post` and `smm run-comments`.
Inspect `logs/`, `data/smm.sqlite`, and `data/needs_attention.json` for activity.

## Development

```powershell
.venv\Scripts\python -m pytest -v
.venv\Scripts\python -m ruff check src tests
```
