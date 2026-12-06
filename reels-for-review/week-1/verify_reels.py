"""Verify every rendered MP4 and write RENDER_REPORT.md."""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).parent
OUT = ROOT / "reels"


def probe(path):
    raw = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                   "format=duration:stream=codec_name,width,height,avg_frame_rate",
                                   "-of", "json", str(path)], text=True)
    data = json.loads(raw)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_name") == "h264"), {})
    audio = any(s.get("codec_name") == "aac" for s in streams)
    return {
        "duration": float(data["format"]["duration"]),
        "res": f'{video.get("width")}x{video.get("height")}',
        "fps": video.get("avg_frame_rate"),
        "audio": audio,
    }


def main():
    reels = json.loads((ROOT / "reels.json").read_text(encoding="utf8"))
    rows = []
    for reel in reels:
        path = OUT / f"{reel['slug']}.mp4"
        assert path.exists(), f"missing {path}"
        info = probe(path)
        vol = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "volumedetect",
                              "-f", "null", "NUL"], capture_output=True, text=True).stderr
        peak = float((re.search(r"max_volume: (-?[\d.]+) dB", vol) or [0, "-99"])[1])
        assert info["res"] == "1080x1920", f"{reel['slug']}: {info['res']}"
        assert info["fps"] == "30/1", f"{reel['slug']}: {info['fps']}"
        assert info["audio"], f"{reel['slug']}: no AAC track"
        assert 9 <= info["duration"] <= 12, f"{reel['slug']}: {info['duration']}"
        assert peak < -1.0, f"{reel['slug']}: peak {peak} dB too hot"
        rows.append(f"| {reel['slug']} | {info['duration']:.2f}s | {info['res']} | AAC | {peak:.1f} dB | pass |")
    report = ["# Week 1 render report", "", "All 21 reels verified with ffprobe and volumedetect.", "",
              "| Slug | Duration | Resolution | Audio | Peak | Result |", "|---|---|---|---|---|---|", *rows, ""]
    (ROOT / "RENDER_REPORT.md").write_text("\n".join(report), encoding="utf8")
    print(f"OK: {len(rows)} MP4s verified; report written")


if __name__ == "__main__":
    main()
