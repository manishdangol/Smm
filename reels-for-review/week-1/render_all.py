"""Lint and render every Week 1 reel project."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).parent
CLI = Path.home() / ".config/opencode/skills/hyperframes/scripts/plugin-cli.mjs"
OUT = ROOT / "reels"
OUT.mkdir(exist_ok=True)


def run(args):
    return subprocess.run(args, capture_output=True, text=True)


def main():
    report = []
    projects = sorted((ROOT / "projects").glob("*"))
    for project in projects:
        if not (project / "index.html").exists():
            continue
        slug = project.name
        checked = run(["node", str(CLI), "check", str(project), "--json"])
        ok = '"ok": true' in checked.stdout or '"ok":true' in checked.stdout
        rendered = run(["node", str(CLI), "render", str(project), "-o", str(OUT / f"{slug}.mp4"),
                        "--workers", "2", "--quality", "standard", "--quiet"])
        report.append({"slug": slug, "check_ok": ok, "render_rc": rendered.returncode,
                       "size": (OUT / f"{slug}.mp4").stat().st_size if (OUT / f"{slug}.mp4").exists() else 0})
        print(f"{slug}: check={ok} render={rendered.returncode}", flush=True)
    (ROOT / "render_status.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    assert len(report) == 21, f"expected 21 projects, got {len(report)}"
    assert all(r["render_rc"] == 0 and r["size"] > 0 for r in report), "render failure in report"


if __name__ == "__main__":
    main()
