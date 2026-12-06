# Rant & Relate Week 1 Draft Batch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce 21 text-post drafts and 21 rendered reel drafts (3 of each per day, Dec 6–12) for Rant & Relate, with nothing published.

**Architecture:** Write the complete calendar copy first as the source of truth. A single data-driven Python builder reads that same reel table, generates VoiceStudio narration and a music bed for each beat, emits one HyperFrames composition per reel, and renders all 21 to MP4. The existing two approved reels supply the template, palette, and motion.

**Tech Stack:** Python 3.11 (`wave`, `array`, `subprocess`, `ffmpeg`), VoiceStudio local API at `http://127.0.0.1:3900/v1/audio/speech` (`omnivoice`), HyperFrames CLI (`node <skills>/hyperframes/scripts/plugin-cli.mjs`), GSAP 3.13, ffprobe.

**Spec:** `docs/superpowers/specs/2026-12-06-rant-relate-week-1-design.md`

## Global Constraints

- All assets stay under `reels-for-review/week-1/`; nothing is published or scheduled.
- Reels: 1080×1920, 30 fps, 9–12 s, three beats, on-screen text inside the 80% title-safe area.
- Narration: VoiceStudio `omnivoice`, one WAV per beat; mix with a low-level music bed; narration clearly audible.
- Existing live posts and reels are not repeated; no voice cloning; no new aspect ratio or visual style.
- Every reel has a stable slug used as both filename and calendar key.

## Review Focus

- **Duplicate content:** a slug or caption appearing twice in the calendar or matching a live post — validate uniqueness against the live post list before rendering.
- **Silent or clipped audio:** a rendered MP4 with no AAC track or heavily clipped peaks — ffprobe + `volumedetect` on every file.
- **Off-screen text:** long punchlines wrapping past the safe area — `hyperframes check` on every composition plus sampled snapshots.
- **Caption/script mismatch:** the voice saying different words than the on-screen text — compare calendar copy to the generated script data in the builder.
- **Runtime drift:** a reel shorter than 9 s or longer than 12 s after TTS length changes — assert duration in the builder and re-check with ffprobe.

---

### Task 1: Write the week's calendar as source of truth

**Files:**
- Create: `reels-for-review/week-1/CALENDAR.md`
- Create: `reels-for-review/week-1/reels.json` (machine-readable mirror of the reel half of the calendar)

**Interfaces:**
- Produces: 21 post captions in `CALENDAR.md` and 21 reel entries in `reels.json` with keys `slug`, `day`, `theme`, and `beats[3]` where each beat has `voice`, `ui`, `punch`. The builder in Task 2 consumes `reels.json` only; the calendar and JSON must agree exactly.

- [ ] **Step 1: Write all 42 items into `CALENDAR.md`**

Use the 7-day theme table in the spec. For each day write 3 post captions (1–3 sentences, no engagement bait, existing hashtag set) and 3 reel entries with three beats each (voice line, UI copy, on-screen punch). No item may repeat an already-live post or reel. Copy the reel entries verbatim into `reels.json`.

- [ ] **Step 2: Verify counts, uniqueness, and calendar/JSON agreement**

Run a local script that parses `CALENDAR.md` and `reels.json` and asserts: exactly 21 posts, 21 reels, 63 beats, all 21 slugs unique, every JSON beat string present verbatim in the calendar, no caption equal to a live caption from the Content Library. Expected output: `OK: 21 posts, 21 reels, 63 beats, unique, calendar matches reels.json`.

- [ ] **Step 3: Commit**

`git add reels-for-review/week-1/CALENDAR.md && git commit -m "docs: draft week 1 calendar for Rant & Relate"`

### Task 2: Data-driven reel builder

**Files:**
- Create: `reels-for-review/week-1/build_week.py`
- Create: `reels-for-review/week-1/gsap.min.js` (copy of the existing vendor file)

**Interfaces:**
- Consumes: `reels.json` from Task 1 (`slug`, `beats[3]` with `voice`/`ui`/`punch`). No copy is hardcoded in the builder.
- Produces: for each slug, `reels/<slug>/index.html`, `reels/<slug>/mix.wav`, and `reels/<slug>/gsap.min.js`; function `build_all(entries) -> list[dict]` returning `{"slug", "duration", "project_dir"}`.

- [ ] **Step 1: Write `build_all(entries)` in `build_week.py`**

Reuse the exact TTS call, silence trimming, loudness normalization, score function, HTML template, and GSAP motion from the two approved reels. Generate one VoiceStudio WAV per beat, mix into `mix.wav`, and emit a paused-timeline composition with `class="clip"`, `data-start`, `data-duration`, and `window.__timelines.reel`.

- [ ] **Step 2: Add the duration guard**

Assert `9 <= duration <= 12` for every reel. Expected on failure: `ValueError: <slug> duration <d> outside 9–12 s`.

- [ ] **Step 3: Run the builder and verify output files**

Run: `py -3.11 reels-for-review/week-1/build_week.py`
Expected: 21 project directories, each with `index.html`, `mix.wav`, `gsap.min.js`; printed durations all within 9–12 s.

- [ ] **Step 4: Commit**

`git add reels-for-review/week-1/build_week.py reels-for-review/week-1/gsap.min.js && git commit -m "feat: add week 1 reel builder"`

### Task 3: Render and verify all 21 reels

**Files:**
- Create (generated): `reels-for-review/week-1/reels/<slug>.mp4` × 21
- Create: `reels-for-review/week-1/RENDER_REPORT.md`

**Interfaces:**
- Consumes: project directories from Task 2.
- Produces: 21 MP4s and a report table with slug, duration, resolution, audio status, and lint result.

- [ ] **Step 1: Lint every composition**

Run `hyperframes check --json` on each project dir via the CLI wrapper. Expected: `errorCount: 0` for all 21; save findings to `RENDER_REPORT.md`.

- [ ] **Step 2: Render every reel**

Run `hyperframes render <project> -o reels-for-review/week-1/reels/<slug>.mp4 --workers 2 --quality standard --quiet` for all 21. Expected: 21 files, non-zero size.

- [ ] **Step 3: Verify every MP4**

Run ffprobe on each file asserting H.264, 1080×1920, 30 fps, AAC audio present, 9–12 s duration; run `volumedetect` asserting peak below -1 dBFS. Expected: all pass; write the table to `RENDER_REPORT.md`.

- [ ] **Step 4: Visually sample one reel per day**

Run `hyperframes snapshot` at 1.5 s on seven reels (one per day) and review the seven stills for clipped or off-screen text. Expected: no text outside the safe area.

- [ ] **Step 5: Commit**

`git add reels-for-review/week-1 && git commit -m "feat: render week 1 reel drafts"`

### Task 4: Final handoff check

**Files:**
- Modify: `reels-for-review/week-1/CALENDAR.md` (add file paths next to each reel entry)

**Interfaces:**
- Consumes: all outputs from Tasks 1–3.
- Produces: a calendar where every reel entry names its MP4 path and every post entry is plain copy ready to paste.

- [ ] **Step 1: Cross-check calendar against disk**

Run a script asserting one MP4 exists per calendar reel slug and no MP4 lacks a calendar entry. Expected: `OK: 21 reels, 21 MP4s, no orphans`.

- [ ] **Step 2: Add paths and confirm no publishing occurred**

Append each MP4 path to its calendar entry. Confirm the live page was not touched during this build (no publish/schedule actions). Expected: calendar complete, page unchanged.

- [ ] **Step 3: Commit**

`git add reels-for-review/week-1/CALENDAR.md && git commit -m "docs: link week 1 reel drafts to calendar"`

## Execution Handoff

Plan complete. Recommend **native** execution: the tasks are a single linear pipeline with one shared data table, and the cost of a shipped mistake is a local draft file, not a live post.
