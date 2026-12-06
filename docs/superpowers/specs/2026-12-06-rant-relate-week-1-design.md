# Rant & Relate — Week 1 content batch (design)

## Intent

Give the page a full week of consistent, on-voice content: 3 text posts and 3 reels per day for 7 days (42 items). Everything is generated as a local draft for review. Nothing is published or scheduled until the owner approves it.

## Goals

- 21 text post drafts, each in the page's established deadpan voice (anonymous rants about work, group chats, overthinking, and internet life).
- 21 reel drafts as 1080×1920 MP4s with local VoiceStudio narration and mixed music.
- A single calendar document listing every item by day, with the exact post caption and reel script.
- Reuse the working pipeline from the two approved reels (`password-reset`, `dinner-plans`) so the look stays consistent.

## Non-goals

- Publishing, scheduling, or any change to the live Facebook page.
- New follower-growth tactics, paid promotion, or hashtag research beyond the page's existing tags.
- A new visual style, new aspect ratio, or voice cloning.

## Constraints

- Reels: 9–12 s, 1080×1920, 30 fps, three beats of UI-style cards with burned-in on-screen text (many viewers watch muted).
- Voice: VoiceStudio local TTS (`omnivoice`), slightly lowered pitch for the work-themed reels; captions and copy stay identical to the on-screen text where practical.
- Music: low-level synthesized bed mixed under narration; voice clearly audible.
- Brand voice: short, specific, exaggerated-but-plausible observations; no advice, no motivational tone, no direct questions demanding engagement.
- Safe zone: all text inside the 80% title-safe area; the page name stays in the reel header.

## Approaches considered

1. **Draft all 42 items locally (chosen)** — no live-page risk, one review step before publishing. Costs a longer generation run (~15–25 min) and a large review pass.
2. **Schedule directly in Business Suite** — fewer review steps, but Facebook's reel scheduling is uncertain and 42 queued items on a page with one follower risks looking automated.
3. **Publish a day at a time** — lowest per-batch risk, but requires daily involvement and does not produce a week's worth of assets up front.

Chosen: 1. Draft first; scheduling/publishing is a separate, later decision.

## Calendar shape

Week runs today plus the next 6 days. Each day has one theme, three post hooks, and three reel concepts. Themes keep the week varied so the feed does not repeat one joke:

| Day | Theme | Post hooks | Reel concepts |
|---|---|---|---|
| 1 (Dec 6) | Work chat | "Per my last email" follow-up; read receipts; "just checking in" | Reply-all; read receipt with no reply; "quick sync" invite |
| 2 (Dec 7) | Group chat | "Anything works" paradox; typing bubbles; the one planner | Group poll nobody votes in; "who's bringing ice"; plan changed at 8 p.m. |
| 3 (Dec 8) | Overthinking | 2 a.m. brain; replaying a message; draft-and-delete | Typing indicator; unsent email; "did I sound weird" |
| 4 (Dec 9) | Tech friction | Password rules; update popups; autocorrect | Password rules; software update at 99%; autocorrect fail |
| 5 (Dec 10) | Meetings | Calendar invite with no agenda; "circling back"; meeting that could be an email | "Quick chat" invite; calendar Tetris; "we'll take this offline" |
| 6 (Dec 11) | Internet life | Lack-of-reply; seven rewrites of "thanks"; social-app notifications | "Seen 2:14 PM"; typing bubbles; notification audit |
| 7 (Dec 12) | Weekend | Rest that feels like a task; "5 more minutes"; Sunday dread | "5 more minutes"; laundry negotiation; Monday countdown |

Exact captions and three-beat reel scripts are written during implementation into the calendar document. Existing live posts and reels are not repeated.

## Build notes

- Extend the existing `build.py` data table with 21 reel entries (script, UI copy, scene palette) rather than authoring 21 compositions by hand.
- Generate VoiceStudio audio per beat, mix with the existing score function, render all reels, and run `hyperframes check` on each project.
- Write the calendar doc first, then generate audio and video in batches, keeping every asset under `reels-for-review/week-1/`.
- Verify: every MP4 opens, has audio, and its caption appears in the calendar; no raw TTS artifacts or off-screen text.

## What is left to the builder

Generate the assets, review the rendered samples, and report the exact file paths. Publishing is explicitly out of scope for this build.
