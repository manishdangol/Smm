"""Build the 21 Week 1 reel projects from reels.json.

Narration: VoiceStudio local API. Music: deterministic synthesized bed.
Every visible element is a function of timeline time; no network at render.
"""
import json
import math
import shutil
import subprocess
from array import array
from pathlib import Path

ROOT = Path(__file__).parent
RATE = 24000
API = "http://127.0.0.1:3900/v1/audio/speech"
TEMPOS = (0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 1.00, 1.05, 1.10, 1.15, 1.20)

PALETTES = {
    "reset":   ("#e8edf5", "#c8d1df", "#253245", "#c7ff72"),
    "dinner":  ("#fff0d6", "#eed3a9", "#9d5737", "#ffc066"),
    "meeting": ("#e5f0ee", "#bfd9d3", "#2b5d55", "#8ef0c8"),
    "night":   ("#1d2138", "#343a5c", "#070b1c", "#b9a7ff"),
    "chat":    ("#e8f6e9", "#c3e5c6", "#2e6b3e", "#b6f07a"),
    "internet": ("#fdeaf1", "#f3c6d8", "#8a3a5c", "#ffb3d1"),
    "weekend": ("#fff5cf", "#f0dda1", "#8a6a24", "#ffd166"),
}


def check_duration(duration, slug):
    if not 9 <= duration <= 12:
        raise ValueError(f"{slug} duration {duration:.2f} outside 9-12 s")
    return duration


def render_card(codes):
    out = []
    for code in codes:
        kind, _, text = code.partition(":")
        if kind == "typing":
            out.append('<div class="reply">● ● ● &nbsp; typing</div>')
        elif kind == "small":
            out.append(f'<div class="small">{text}</div>')
        elif kind == "field":
            out.append(f'<div class="field">{text}</div>')
        elif kind == "error":
            out.append(f'<div class="error">{text}</div>')
        elif kind == "btn":
            out.append(f'<div class="btn">{text}</div>')
        elif kind == "bubble":
            out.append(f'<div class="bubble">{text}</div>')
        else:
            out.append(f'<div class="reply">{text}</div>')
    return "".join(out)


def ensure_api():
    """VoiceStudio sometimes exits after a few generations; bring it back."""
    import time
    import urllib.request
    health = "http://127.0.0.1:3900/health"
    exe = Path.home() / "AppData/Local/Programs/VoiceStudio/VoiceStudio.exe"
    for attempt in range(6):
        try:
            urllib.request.urlopen(health, timeout=3)
            return
        except Exception:
            subprocess.Popen([str(exe)], creationflags=subprocess.DETACHED_PROCESS,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(15)
    raise RuntimeError("VoiceStudio API did not come back")


def tts(text, path, pitch):
    import time
    import urllib.request
    if not path.exists() or path.stat().st_size < 1000:
        body = json.dumps({"model": "omnivoice", "voice": "alloy", "response_format": "wav", "input": text}).encode("utf8")
        for attempt in range(4):
            try:
                req = urllib.request.Request(API, data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=180) as response:
                    path.write_bytes(response.read())
                break
            except Exception:
                ensure_api()
                time.sleep(2)
        else:
            raise RuntimeError(f"TTS failed after retries: {text[:40]}")
    af = "silenceremove=start_periods=1:start_threshold=-47dB:start_silence=0.06," \
         "areverse,silenceremove=start_periods=1:start_threshold=-47dB:start_silence=0.10,areverse"
    if pitch:
        af += ",rubberband=pitch=0.9438743126816935"
    af += ",loudnorm=I=-17:TP=-2:LRA=9,aresample=" + str(RATE)
    data = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-i", str(path), "-af", af,
                                    "-ar", str(RATE), "-ac", "1", "-f", "s16le", "-"])
    return array("h", data)


def tempo_track(part, tempo):
    data = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "1",
                                    "-i", "pipe:0", "-af", f"atempo={tempo}", "-f", "s16le", "pipe:1"],
                                   input=part.tobytes())
    return array("h", data)


def score(duration, palette, roots):
    audio = array("h", [0]) * round(duration * RATE)
    beat = 0.30
    for i in range(len(audio)):
        t = i / RATE
        step = int(t / beat)
        age = t - step * beat
        midi = roots[step % 4] + [12, 19, 16, 24, 12, 16, 19, 14][step % 8]
        freq = 440 * 2 ** ((midi - 69) / 12)
        phase = 2 * math.pi * freq * age
        pluck = (math.sin(phase) + .22 * math.sin(phase * 2)) * math.exp(-age * 13) * min(1, age * 160)
        audio[i] = int(pluck * 950 * min(1, t * 7, (duration - t) * 3))
    return audio


STYLE = """
*{box-sizing:border-box}body{margin:0;font-family:Arial,sans-serif;color:#171e25}
main,.scene{width:1080px;height:1920px;position:absolute;inset:0;overflow:hidden}
.scene{padding:270px 120px 0;background:var(--bg);background-image:radial-gradient(var(--dots) 2px,transparent 2px);background-size:22px 22px}
header{font:bold 25px Consolas,monospace;letter-spacing:3px;display:flex;justify-content:space-between;width:790px;border-bottom:3px solid;padding-bottom:22px}
.eyebrow{font:bold 25px Consolas,monospace;letter-spacing:4px;margin:60px 0 10px;color:#3c5061}
h1{font-size:82px;letter-spacing:-5px;line-height:.96;margin:0 0 45px}
.card{width:790px;border:4px solid var(--ink);background:#fff;border-radius:26px;box-shadow:12px 14px 0 var(--ink);padding:38px 42px}
.small{font:bold 24px Consolas,monospace;letter-spacing:3px;color:#51606e}
.reply,.bubble,.field,.error,.typing{font-size:43px;line-height:1.18;font-weight:650;letter-spacing:-1px;padding:22px 27px;border-radius:15px;margin-top:18px;width:fit-content;max-width:100%}
.reply,.typing{background:#e9ecf1}.bubble{margin-left:auto;background:var(--ink);color:#fff}
.field{border:3px solid #8998a8;background:#f4f7fc;letter-spacing:8px}
.error{background:#ffe3d9;color:#872f1c;border-left:8px solid #f06b41}
.btn{display:inline-block;background:var(--ink);color:#fff;border-radius:28px;padding:15px 27px;font-size:30px;margin-top:22px}
.punch{width:790px;font-weight:800;font-size:62px;letter-spacing:-2.8px;line-height:1.05;margin-top:55px}
.marker{background:var(--mark);padding:0 7px}
.foot{position:absolute;bottom:280px;font:24px Consolas,monospace;letter-spacing:4px}
.night header,.night .eyebrow,.night h1,.night .punch{color:#f2efff}
.night .foot{color:#a9a3d8}
"""


def build_all(entries):
    results = []
    for reel in entries:
        slug = reel["slug"]
        project = ROOT / "projects" / slug
        project.mkdir(parents=True, exist_ok=True)
        raw = []
        for i, beat in enumerate(reel["beats"]):
            p = project / f"raw{i}.wav"
            raw.append(tts(beat["voice"], p, pitch=reel["palette"] in ("reset", "meeting")))
        parts = [tempo_track(p, 0.95) for p in raw]
        voice_total = sum(len(p) / RATE for p in parts)
        duration = math.ceil(max(9.5, voice_total + 1.35) * 30) / 30
        if duration > 12:
            raise ValueError(f"{slug} duration {duration:.2f} outside 9-12 s")
        gap = (duration - voice_total) / 4
        starts = [gap]
        for part in parts[:-1]:
            starts.append(starts[-1] + len(part) / RATE + gap)
        audio = score(duration, reel["palette"], [50, 55, 52, 57])
        for start, part in zip(starts, parts):
            off = round(start * RATE)
            for i, v in enumerate(part):
                audio[off + i] = max(-32767, min(32767, audio[off + i] + v))
        with wave_out(project / "mix.wav", duration) as out:
            out.writeframes(audio.tobytes())
        shutil.copyfile(ROOT / "gsap.min.js", project / "gsap.min.js")
        (project / "index.html").write_text(compose(reel, starts, duration), encoding="utf8")
        check_duration(duration, slug)
        results.append({"slug": slug, "duration": duration, "project_dir": str(project)})
        print(f"{slug}: {duration:.2f}s", flush=True)
    return results


class wave_out:
    def __init__(self, path, duration):
        import wave
        self.w = wave.open(str(path), "wb")
        self.w.setparams((1, 2, RATE, 0, "NONE", ""))

    def __enter__(self):
        return self.w

    def __exit__(self, *_):
        self.w.close()


def compose(reel, starts, duration):
    bg, dots, ink, mark = PALETTES[reel["palette"]]
    beats = [0, *starts[1:], duration]
    scenes = []
    for j, beat in enumerate(reel["beats"]):
        punch = beat["punch"].replace("<mark>", "<span class='marker'>").replace("</mark>", "</span>")
        scenes.append(
            f'<section class="clip scene" id="beat{j}" data-start="{beats[j]:.4f}" '
            f'data-duration="{beats[j + 1] - beats[j]:.4f}" data-track-index="0">'
            '<header><b>RANT &amp; RELATE</b><b>FIELD NOTES</b></header>'
            f'<div class="eyebrow">DAY {reel["day"]} / {reel["theme"].upper()}</div>'
            f'<h1>{reel["title"]}</h1><div class="card">{render_card(beat["card"])}</div>'
            f'<div class="punch">{punch}</div><div class="foot">EVERYDAY INCIDENTS / 0{j + 1}—03</div></section>'
        )
    motion = ["const tl=gsap.timeline({paused:true});"]
    for j in range(3):
        motion.append(f"tl.from('#beat{j} .card',{{y:18,scale:.985,duration:.28,ease:'power2.out'}},{beats[j]});")
        motion.append(f"tl.from('#beat{j} .punch',{{opacity:0,y:12,duration:.28}},{beats[j] + .4});")
    motion.append("window.__timelines=window.__timelines||{};window.__timelines.reel=tl;")
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{STYLE}</style>'
            f'<style>:root{{--bg:{bg};--dots:{dots};--ink:{ink};--mark:{mark}}}</style></head>'
            f'<body><main class="{reel["palette"]}" data-composition-id="reel" data-width="1080" '
            f'data-height="1920" data-duration="{duration}" data-fps="30">{"".join(scenes)}'
            f'<audio id="sound" class="clip" src="mix.wav" data-start="0" data-duration="{duration}" '
            'data-track-index="1"></audio></main>'
            '<script src="gsap.min.js"></script><script>' + "".join(motion) + '</script></body></html>')


if __name__ == "__main__":
    entries = json.loads((ROOT / "reels.json").read_text(encoding="utf8"))
    results = build_all(entries)
    (ROOT / "build_report.json").write_text(json.dumps(results, indent=2), encoding="utf8")
    print(f"built {len(results)} projects")
