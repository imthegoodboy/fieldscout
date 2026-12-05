"""Web search with pluggable providers, caching and polite rate limiting."""
from __future__ import annotations

import hashlib
import threading
import time
from urllib.parse import urlparse

import httpx

from . import db
from .config import settings

_lock = threading.Lock()
_last_call = {"t": 0.0}
_blocked_until = {"t": 0.0}  # shared cool-down when the free search engines start refusing us


class SearchError(RuntimeError):
    pass


def _throttle() -> None:
    gap = float(settings.get("search.min_interval_seconds", 1.2))
    pause = _blocked_until["t"] - time.monotonic()
    if pause > 0:
        time.sleep(pause)
    with _lock:
        wait = _last_call["t"] + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call["t"] = time.monotonic()


def _ddgs(query: str, n: int) -> list[dict]:
    """Free meta-search. Engines behind ddgs answer intermittently, so rotate backends before giving up."""
    from ddgs import DDGS

    region = settings.get("search.region", "in-en")
    backends = settings.get("search.ddgs_backends", ["auto", "duckduckgo", "brave", "bing"])
    failures = 0
    for backend in backends:
        _throttle()
        try:
            raw = DDGS().text(query, region=region, max_results=n, backend=backend) or []
        except Exception as e:  # "No results found" or rate limit
            if "no results" not in str(e).lower():
                failures += 1
                time.sleep(1.5 * failures)
            continue
        if raw:
            return [{"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", ""), "provider": "ddgs"} for r in raw]
    if failures == len(backends):
        raise SearchError("DuckDuckGo search failed on every backend")
    return []


def _serper(query: str, n: int) -> list[dict]:
    key = settings.env("SERPER_API_KEY")
    if not key:
        raise SearchError("SERPER_API_KEY not set")
    _throttle()
    gl = (settings.get("search.region", "in-en").split("-")[0]) or "in"
    r = httpx.post("https://google.serper.dev/search", headers={"X-API-KEY": key},
                   json={"q": query, "gl": gl, "num": n}, timeout=30)
    r.raise_for_status()
    return [{"title": o.get("title", ""), "url": o.get("link", ""), "snippet": o.get("snippet", ""), "provider": "serper"}
            for o in r.json().get("organic", [])]


def _mistral_web(query: str, n: int) -> list[dict]:
    from .llm import web_search

    return web_search(query, n)


PROVIDERS = {"ddgs": _ddgs, "serper": _serper, "mistral_web": _mistral_web}


def search(query: str, n: int | None = None, providers: list[str] | None = None) -> list[dict]:
    """Return [{title, url, snippet, provider}] — first provider that yields results wins. Cached."""
    n = n or int(settings.get("search.results_per_query", 10))
    providers = providers or settings.get("search.providers", ["ddgs"])
    if "site:" in query and not settings.get("search.paid_fallback_for_site_queries", False):
        providers = [p for p in providers if p != "mistral_web"] or providers
    key = "search:" + hashlib.sha1(f"{query}|{n}|{','.join(providers)}".encode()).hexdigest()
    cached = db.cache_get(key, max_age_days=float(settings.get("search.cache_days", 14)))
    if cached is not None:
        return cached
    errors = []
    for p in providers:
        fn = PROVIDERS.get(p)
        if fn is None:
            continue
        try:
            res = [r for r in fn(query, n) if r.get("url", "").startswith("http")]
        except SearchError as e:
            if p != "ddgs":
                errors.append(f"{p}: {e}")
                continue
            # Engines are rate-limiting us: every worker pauses, then one retry.
            cool = float(settings.get("search.cooldown_seconds", 45))
            with _lock:
                _blocked_until["t"] = max(_blocked_until["t"], time.monotonic() + cool)
            try:
                res = [r for r in fn(query, n) if r.get("url", "").startswith("http")]
            except Exception as e2:
                errors.append(f"{p}: {e2}")
                continue
        except Exception as e:
            errors.append(f"{p}: {e}")
            continue
        if res:
            db.cache_set(key, res)
            return res
    if errors and len(errors) == len([p for p in providers if p in PROVIDERS]):
        raise SearchError("; ".join(errors))
    return []  # not cached: an empty answer is often a transient block


def domain_of(url: str) -> str:
    try:
        host = urlparse(url if "://" in url else "http://" + url).netloc.lower()
    except ValueError:
        return ""
    host = host.split(":")[0]
    return host[4:] if host.startswith("www.") else host


def is_directory(url: str) -> bool:
    d = domain_of(url)
    return any(d == x or d.endswith("." + x) for x in settings.get("discovery.directory_domains", []))
