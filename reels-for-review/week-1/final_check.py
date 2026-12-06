"""Cross-check the calendar against rendered files and record the final state."""
import json
from pathlib import Path

ROOT = Path(__file__).parent
calendar = (ROOT / "CALENDAR.md").read_text(encoding="utf8")
reels = json.loads((ROOT / "reels.json").read_text(encoding="utf8"))
mp4s = {p.stem for p in (ROOT / "reels").glob("*.mp4")}
slugs = {r["slug"] for r in reels}
assert mp4s == slugs, f"mismatch: missing={slugs - mp4s}, orphan={mp4s - slugs}"
for r in reels:
    needle = f'`{r["slug"]}`'
    assert calendar.index(needle) < calendar.index("MP4: ", calendar.index(needle)), f"{r['slug']}: no MP4 path"
print(f"OK: {len(slugs)} reels, {len(mp4s)} MP4s, no orphans, all paths recorded")
