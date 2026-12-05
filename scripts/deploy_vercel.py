"""Deploy a password-protected, read-only FieldScout showcase to Vercel.

    python scripts/deploy_vercel.py --runs 3            # publish run #3 (results, contacts, messages)

Vercel functions are short-lived and have no persistent disk, so the hosted copy only *shows* finished runs;
research and outreach keep running from your computer (`fieldscout run`, `fieldscout outreach`).
No API keys are uploaded: the showcase needs only APP_PASSWORD / VIEW_PASSWORD (created in .env if missing).
Run data is bundled into the deployment, not committed to git. Requires the Vercel CLI (`npm i -g vercel`, `vercel login`).
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BUILD = ROOT / "build" / "vercel"

REQUIREMENTS = """fastapi>=0.110
python-multipart>=0.0.9
pyyaml>=6.0
python-dotenv>=1.0
httpx>=0.27
beautifulsoup4>=4.12
lxml>=5.0
openpyxl>=3.1
rich>=13.0
tzdata>=2024.1
"""

ENTRY = '''"""Vercel entry point: FieldScout web app in read-only showcase mode."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("FIELDSCOUT_HOME", str(ROOT))
os.environ.setdefault("FIELDSCOUT_READONLY", "1")
os.environ.setdefault("FIELDSCOUT_DB", "/tmp/fieldscout.db")
os.environ.setdefault("FIELDSCOUT_EXPORT_DIR", "/tmp/exports")
os.environ.setdefault("FIELDSCOUT_SNAPSHOT_DIR", str(ROOT / "snapshots"))

from fieldscout.web.app import app  # noqa: E402
'''

VERCEL_JSON = {
    "rewrites": [{"source": "/(.*)", "destination": "/api/index"}],
    "functions": {"api/index.py": {"maxDuration": 30, "includeFiles": "{fieldscout,config,snapshots}/**"}},
}


def ensure_passwords() -> dict:
    env_path = ROOT / ".env"
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    out = {}
    for key in ("APP_PASSWORD", "VIEW_PASSWORD"):
        m = re.search(rf"^{key}=(.+)$", text, re.M)
        if m:
            out[key] = m.group(1).strip()
        else:
            out[key] = secrets.token_urlsafe(12)
            text = text.rstrip("\n") + f"\n{key}={out[key]}\n"
            print(f"Generated {key} (saved in .env)")
    env_path.write_text(text, encoding="utf-8")
    return out


def stage(run_ids: list[int]) -> None:
    from fieldscout.snapshot import export_snapshot

    if BUILD.exists():
        shutil.rmtree(BUILD / "fieldscout", ignore_errors=True)
        shutil.rmtree(BUILD / "config", ignore_errors=True)
        shutil.rmtree(BUILD / "snapshots", ignore_errors=True)
    BUILD.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "fieldscout", BUILD / "fieldscout", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "config", BUILD / "config")
    (BUILD / "api").mkdir(exist_ok=True)
    (BUILD / "api" / "index.py").write_text(ENTRY, encoding="utf-8")
    (BUILD / "requirements.txt").write_text(REQUIREMENTS, encoding="utf-8")
    (BUILD / "vercel.json").write_text(json.dumps(VERCEL_JSON, indent=2), encoding="utf-8")
    (BUILD / ".vercelignore").write_text("__pycache__\n*.pyc\n.env\n", encoding="utf-8")
    snaps = BUILD / "snapshots"
    snaps.mkdir(exist_ok=True)
    for rid in run_ids:
        (snaps / f"run{rid:04d}.json").write_text(json.dumps(export_snapshot(rid), ensure_ascii=False), encoding="utf-8")
        print(f"Bundled run #{rid}")


def vercel(*args: str, stdin: str | None = None, check: bool = True) -> str:
    exe = shutil.which("vercel") or shutil.which("vercel.cmd")
    if not exe:
        sys.exit("Vercel CLI not found: npm i -g vercel && vercel login")
    r = subprocess.run([exe, *args], cwd=BUILD, input=stdin, text=True, capture_output=True)
    if check and r.returncode != 0:
        sys.exit(f"vercel {' '.join(args)} failed:\n{r.stdout}\n{r.stderr}")
    return r.stdout + r.stderr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, nargs="+", required=True, help="Run ids to publish")
    ap.add_argument("--project", default="fieldscout")
    args = ap.parse_args()

    pw = ensure_passwords()
    stage(args.runs)
    vercel("link", "--yes", "--project", args.project)
    env = {**pw, "SECURE_COOKIES": "1", "TEST_MODE": "true"}
    for key, value in env.items():
        vercel("env", "rm", key, "production", "--yes", check=False)
        vercel("env", "add", key, "production", stdin=value)
    out = vercel("deploy", "--prod", "--yes")
    urls = re.findall(r"https://[\w.-]+\.vercel\.app", out)
    print(out[-600:])
    print("\nShowcase:", urls[-1] if urls else "(see output above)")
    print("Sign in with VIEW_PASSWORD (read-only) from your .env")


if __name__ == "__main__":
    main()
