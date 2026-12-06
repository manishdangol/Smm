"""Render CALENDAR.md and reels.json from week_data.py (single source of truth)."""
import json
from pathlib import Path

from week_data import POSTS, REELS

ROOT = Path(__file__).parent
THEMES = {r["day"]: r["theme"] for r in REELS}
DATES = {1: "Dec 6", 2: "Dec 7", 3: "Dec 8", 4: "Dec 9", 5: "Dec 10", 6: "Dec 11", 7: "Dec 12"}

lines = [
    "# Rant & Relate — Week 1 content calendar",
    "",
    "Draft only. Nothing in this document is published or scheduled.",
    "21 text posts and 21 reels, three of each per day, Dec 6–12, 2026.",
    "",
]
for day in range(1, 8):
    lines += [f"## Day {day} — {THEMES[day]} ({DATES[day]})", ""]
    for i in range(3):
        n = (day - 1) * 3 + i + 1
        lines += [f"### Post {n}:", "", POSTS[n - 1], ""]
    for i in range(3):
        reel = REELS[(day - 1) * 3 + i]
        lines += [f"### Reel {i + 1}: `{reel['slug']}`", "", f"Title: {reel['title']}", "", "MP4: pending render", ""]
        for b, beat in enumerate(reel["beats"], 1):
            lines += [
                f"Beat {b} voice: {beat['voice']}",
                "",
                f"Beat {b} card: " + " | ".join(beat["card"]),
                "",
                f"Beat {b} punch: {beat['punch']}",
                "",
            ]
(ROOT / "CALENDAR.md").write_text("\n".join(lines), encoding="utf8")
(ROOT / "reels.json").write_text(json.dumps(REELS, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
print(f"rendered {len(POSTS)} posts and {len(REELS)} reels")
