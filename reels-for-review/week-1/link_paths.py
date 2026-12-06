"""Replace pending MP4 placeholders in CALENDAR.md with real draft paths."""
import json
from pathlib import Path

ROOT = Path(__file__).parent
reels = json.loads((ROOT / "reels.json").read_text(encoding="utf8"))
path = ROOT / "CALENDAR.md"
text = path.read_text(encoding="utf8")
for reel in reels:
    marker = f'`{reel["slug"]}`'
    i = text.index(marker)
    j = text.index("MP4: pending render", i)
    text = text[:j] + f'MP4: reels/{reel["slug"]}.mp4 (draft)' + text[j + len("MP4: pending render"):]
path.write_text(text, encoding="utf8")
print("linked 21 draft MP4 paths into CALENDAR.md")
