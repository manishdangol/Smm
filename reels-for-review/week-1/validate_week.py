"""Validate that the Week 1 calendar and its machine-readable reel table agree."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent
LIVE = [
    "New password can't be the same as your old password.",
    "Anything works.",
    "Per my last email.",
    "Later is a graveyard of open tabs.",
    '"Quick sync" is never quick.',
    "Seen 2:14 PM.",
]


def check():
    calendar = (ROOT / "CALENDAR.md").read_text(encoding="utf8")
    reels = json.loads((ROOT / "reels.json").read_text(encoding="utf8"))
    posts = re.findall(r"^### Post \d+:", calendar, re.M)
    assert len(posts) == 21, f"expected 21 posts, got {len(posts)}"
    assert len(reels) == 21, f"expected 21 reels, got {len(reels)}"
    slugs = [r["slug"] for r in reels]
    assert len(set(slugs)) == 21, "duplicate reel slug"
    assert all(len(r["beats"]) == 3 for r in reels), "each reel needs 3 beats"
    for reel in reels:
        for beat in reel["beats"]:
            for key in ("voice", "card", "punch"):
                value = beat[key]
                assert value, f"{reel['slug']}: empty {key}"
                values = value if isinstance(value, list) else [value]
                for item in values:
                    if not item.startswith("<"):
                        assert item in calendar, f"{reel['slug']}: {key} '{item}' missing from calendar"
    for live in LIVE:
        assert calendar.count(live) <= 1, f"live copy repeated: {live}"
    print("OK: 21 posts, 21 reels, 63 beats, unique, calendar matches reels.json")


if __name__ == "__main__":
    check()
