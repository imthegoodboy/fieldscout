"""Settings: YAML config (behaviour) + .env (secrets). Nothing industry-specific is hard-coded."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values, load_dotenv

ROOT = Path(os.environ.get("FIELDSCOUT_HOME", Path(__file__).resolve().parent.parent))
CONFIG_DIR = Path(os.environ.get("FIELDSCOUT_CONFIG", ROOT / "config"))
INDUSTRY_DIR = CONFIG_DIR / "industries"

load_dotenv(ROOT / ".env", override=False)
_env_file_seen: dict = dict(dotenv_values(ROOT / ".env")) if (ROOT / ".env").exists() else {}


def load_yaml(path: Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _truthy(v: str | None, default: bool = False) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on", "y"}


@dataclass
class Settings:
    root: Path = ROOT
    config_dir: Path = CONFIG_DIR
    _cache: dict = field(default_factory=dict)

    # ---- YAML files -------------------------------------------------
    def _yaml(self, name: str) -> dict:
        if name not in self._cache:
            p = self.config_dir / name
            self._cache[name] = load_yaml(p) if p.exists() else {}
        return self._cache[name]

    @property
    def agent(self) -> dict:
        return self._yaml("agent.yaml")

    @property
    def org(self) -> dict:
        return self._yaml("org.yaml")

    @property
    def cities(self) -> dict:
        return self._yaml("cities.yaml")

    @property
    def linkedin(self) -> dict:
        return self._yaml("linkedin.yaml")

    def get(self, dotted: str, default: Any = None) -> Any:
        """settings.get('outreach.daily_limits.email', 40) -> value from agent.yaml"""
        node: Any = self.agent
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def reload(self) -> None:
        """Re-read YAML and apply values that were *edited* in .env since last read.
        Variables set by the real environment (hosting platform, tests) are never clobbered."""
        global _env_file_seen
        self._cache.clear()
        path = self.root / ".env"
        current = dict(dotenv_values(path)) if path.exists() else {}
        for k, v in current.items():
            if v is not None and _env_file_seen.get(k) != v:
                os.environ[k] = v
        _env_file_seen = current

    # ---- environment ------------------------------------------------
    @staticmethod
    def env(key: str, default: str | None = None) -> str | None:
        v = os.environ.get(key)
        return v if v not in (None, "") else default

    @property
    def test_mode(self) -> bool:
        return _truthy(self.env("TEST_MODE"), default=True)

    def path(self, rel: str | Path) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else self.root / p

    @property
    def db_path(self) -> Path:
        p = self.path(self.env("FIELDSCOUT_DB") or self.get("storage.database", "data/fieldscout.db"))
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def readonly(self) -> bool:
        """Hosted showcase mode: browse results, change nothing (e.g. on serverless hosts)."""
        return _truthy(self.env("FIELDSCOUT_READONLY"))

    @property
    def export_dir(self) -> Path:
        return self.path(self.env("FIELDSCOUT_EXPORT_DIR") or self.get("export.directory", "exports"))

    @property
    def sender(self) -> dict:
        return {
            "name": self.env("SENDER_NAME", ""),
            "title": self.env("SENDER_TITLE", "Partnerships"),
            "email": self.env("SENDER_EMAIL", ""),
            "phone": self.env("SENDER_PHONE", ""),
            "organisation": self.org.get("organisation", ""),
            "website": self.org.get("website", ""),
        }

    def health(self) -> dict:
        """What is configured, without revealing any secret."""
        sa = self.path(self.env("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service-account.json"))
        return {
            "llm": bool(self.env("MISTRAL_API_KEY")),
            "composio": bool(self.env("COMPOSIO_API_KEY")),
            "smtp": bool(self.env("SMTP_USER") and self.env("SMTP_PASSWORD")),
            "email_provider": self.env("EMAIL_PROVIDER", "composio"),
            "google_sheets": sa.exists() or bool(self.env("COMPOSIO_SHEETS_ACCOUNT_ID")),
            "serper": bool(self.env("SERPER_API_KEY")),
            "linkedin_session": (self.path(self.linkedin.get("profile_dir", "data/linkedin_browser"))).exists(),
            "test_mode": self.test_mode,
            "test_email": bool(self.env("TEST_EMAIL")),
            "test_linkedin": bool(self.env("TEST_LINKEDIN_URL")),
            "sender_name": bool(self.env("SENDER_NAME")),
        }


settings = Settings()


# ---- industry profiles ------------------------------------------------
def list_industries() -> list[dict]:
    out = []
    for p in sorted(INDUSTRY_DIR.glob("*.yaml")):
        try:
            d = load_yaml(p)
            out.append({"slug": d.get("slug", p.stem), "name": d.get("name", p.stem), "file": p.name,
                        "subtypes": [s.get("name") for s in d.get("subtypes", [])]})
        except Exception:  # a broken file must not break the app
            continue
    return out


def find_industry(query: str) -> dict | None:
    """Match an industry by slug, name or alias (case-insensitive, fuzzy on words)."""
    q = slugify(query)
    for p in sorted(INDUSTRY_DIR.glob("*.yaml")):
        d = load_yaml(p)
        keys = {slugify(d.get("slug", p.stem)), slugify(d.get("name", ""))}
        keys |= {slugify(a) for a in d.get("aliases", [])}
        if q in keys:
            return d
    for p in sorted(INDUSTRY_DIR.glob("*.yaml")):  # loose: all query words appear in the name
        d = load_yaml(p)
        words = set(q.split("_")) - {"and", "the"}
        if words and words <= set(slugify(d.get("name", "")).split("_")):
            return d
    return None


def save_industry(profile: dict) -> Path:
    INDUSTRY_DIR.mkdir(parents=True, exist_ok=True)
    slug = profile.get("slug") or slugify(profile["name"])
    profile["slug"] = slug
    path = INDUSTRY_DIR / f"{slug}.yaml"
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(profile, fh, sort_keys=False, allow_unicode=True, width=100)
    return path


def resolve_city(query: str) -> dict:
    """Return {'name', 'areas', 'country'} for a city, using presets when available."""
    q = query.strip().lower()
    for name, d in (settings.cities or {}).items():
        if q == name.lower() or q in [a.lower() for a in d.get("aliases", [])]:
            areas = [a if isinstance(a, dict) else {"name": a} for a in d.get("areas", [name])]
            return {"name": name, "areas": [a["name"] for a in areas],
                    "geocode": {a["name"]: a.get("geocode", a["name"]) for a in areas},
                    "country": d.get("country", ""), "country_code": d.get("country_code", "")}
    title = query.strip()
    return {"name": title, "areas": [title], "geocode": {title: title}, "country": settings.get("discovery.default_country", ""),
            "country_code": settings.get("discovery.default_country_code", "")}
