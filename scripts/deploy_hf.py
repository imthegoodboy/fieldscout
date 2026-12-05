"""Deploy FieldScout to a Hugging Face Docker Space.

    python scripts/deploy_hf.py                     # -> https://huggingface.co/spaces/<you>/fieldscout
    python scripts/deploy_hf.py --space you/name    # custom Space id

Uploads only the app code (never .env, data, exports or secrets files), stores the keys from your .env as
encrypted Space secrets, and creates APP_PASSWORD / VIEW_PASSWORD in .env if they are missing.
Requires `pip install huggingface_hub` and `hf auth login`.
"""
from __future__ import annotations

import argparse
import re
import secrets
import sys
from pathlib import Path

from dotenv import dotenv_values
from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parent.parent
SECRET_KEYS = [
    "MISTRAL_API_KEY", "MISTRAL_MODEL", "COMPOSIO_API_KEY", "COMPOSIO_BASE_URL", "COMPOSIO_USER_ID",
    "COMPOSIO_GMAIL_ACCOUNT_ID", "COMPOSIO_SHEETS_ACCOUNT_ID", "EMAIL_PROVIDER", "SMTP_HOST", "SMTP_PORT", "SMTP_USER",
    "SMTP_PASSWORD", "IMAP_HOST", "SENDER_NAME", "SENDER_TITLE", "SENDER_EMAIL", "SENDER_PHONE", "TEST_MODE",
    "TEST_EMAIL", "TEST_LINKEDIN_URL", "GOOGLE_SHEET_ID", "SERPER_API_KEY", "APP_PASSWORD", "VIEW_PASSWORD",
]
UPLOAD = ["fieldscout/**", "config/**", "pyproject.toml", "LICENSE", "Dockerfile", ".dockerignore"]


def ensure_passwords(env_path: Path) -> dict:
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    for key in ("APP_PASSWORD", "VIEW_PASSWORD"):
        if not re.search(rf"^{key}=.+$", text, re.M):
            value = secrets.token_urlsafe(12)
            text = re.sub(rf"^{key}=.*$\n?", "", text, flags=re.M).rstrip("\n") + f"\n{key}={value}\n"
            print(f"Generated {key} (saved in .env)")
    env_path.write_text(text, encoding="utf-8")
    return dotenv_values(env_path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--space", help="Space id, default <your-hf-user>/fieldscout")
    ap.add_argument("--private", action="store_true", help="Create the Space as private")
    args = ap.parse_args()

    api = HfApi()
    user = api.whoami()["name"]
    space = args.space or f"{user}/fieldscout"
    env = ensure_passwords(ROOT / ".env")
    if not env.get("MISTRAL_API_KEY"):
        sys.exit("MISTRAL_API_KEY missing in .env")

    api.create_repo(space, repo_type="space", space_sdk="docker", private=args.private, exist_ok=True)
    for key in SECRET_KEYS:
        if env.get(key):
            api.add_space_secret(space, key, env[key])
    api.add_space_variable(space, "SECURE_COOKIES", "1")
    api.upload_folder(repo_id=space, repo_type="space", folder_path=str(ROOT), allow_patterns=UPLOAD,
                      ignore_patterns=["**/__pycache__/**", "**/*.pyc"], commit_message="Deploy FieldScout")
    api.upload_file(repo_id=space, repo_type="space", path_or_fileobj=str(ROOT / "deploy" / "hf_space_README.md"),
                    path_in_repo="README.md", commit_message="Space card")
    host = space.replace("/", "-").replace("_", "-").lower()
    print(f"\nSpace: https://huggingface.co/spaces/{space}\nApp:   https://{host}.hf.space")
    print("Sign in with APP_PASSWORD (full) or VIEW_PASSWORD (read-only) from your .env")


if __name__ == "__main__":
    main()
