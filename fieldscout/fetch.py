"""Polite web fetching + HTML -> clean text, links, emails and phones."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from . import db
from .config import settings
from .search import domain_of

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36 FieldScout/0.1"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+?91[\s-]?)?(?:0?[6-9]\d{4}[\s-]?\d{5}|0\d{2,4}[\s-]?\d{6,8})")
BAD_EMAIL_PARTS = ("example.", "sentry", "wixpress", "domain.com", "email.com", "yourmail", ".png", ".jpg", ".webp", ".gif", "@2x")


def fetch(url: str, *, use_cache: bool = True) -> dict | None:
    """Return {'url','final_url','status','html','text','title'} or None if unreachable."""
    key = "fetch:" + hashlib.sha1(url.encode()).hexdigest()
    if use_cache:
        cached = db.cache_get(key, max_age_days=float(settings.get("search.cache_days", 14)))
        if cached is not None:
            return cached or None
    timeout = float(settings.get("enrich.http_timeout_seconds", 20))
    try:
        with httpx.Client(follow_redirects=True, timeout=timeout, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"},
                          verify=False) as c:
            r = c.get(url)
        ctype = r.headers.get("content-type", "")
        if r.status_code >= 400 or ("html" not in ctype and "text" not in ctype):
            result: dict = {"url": url, "final_url": str(r.url), "status": r.status_code, "html": "", "text": "", "title": ""}
        else:
            html = r.text[:800_000]
            text, title = html_to_text(html)
            result = {"url": url, "final_url": str(r.url), "status": r.status_code, "html": html, "text": text, "title": title}
    except Exception:
        db.cache_set(key, {})
        return None
    db.cache_set(key, {**result, "html": result["html"][:300_000]})
    return result


def html_to_text(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "lxml")
    title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "form"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text, title


def links(html: str, base_url: str) -> list[tuple[str, str]]:
    """Same-site links as (absolute_url, anchor_text)."""
    soup = BeautifulSoup(html, "lxml")
    base_dom = domain_of(base_url)
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"]).split("#")[0]
        if not href.startswith("http") or domain_of(href) != base_dom or href in seen:
            continue
        seen.add(href)
        out.append((href, a.get_text(" ", strip=True)[:80]))
    return out


def mailto_emails(html: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for a in soup.find_all("a", href=True):
        if a["href"].lower().startswith("mailto:"):
            out.append(a["href"][7:].split("?")[0].strip())
    return out


def find_emails(text: str, html: str = "") -> list[str]:
    found = EMAIL_RE.findall(text) + (mailto_emails(html) if html else [])
    clean = []
    for e in found:
        e = e.strip(".,;:").lower()
        if any(b in e for b in BAD_EMAIL_PARTS) or len(e) > 60:
            continue
        if e not in clean:
            clean.append(e)
    return clean


def find_phones(text: str) -> list[str]:
    out = []
    for p in PHONE_RE.findall(text):
        digits = re.sub(r"\D", "", p)
        if 10 <= len(digits) <= 13 and digits not in [re.sub(r"\D", "", x) for x in out]:
            out.append(p.strip())
    return out[:5]


def pick_pages(home_html: str, home_url: str, max_pages: int) -> list[str]:
    """Choose the most informative internal pages (about / team / contact / branches...)."""
    keywords = settings.get("enrich.page_keywords", [])
    scored = []
    for url, anchor in links(home_html, home_url):
        path = urlparse(url).path.lower()
        hay = f"{path} {anchor.lower()}"
        score = sum(2 if k in path else 1 for k in keywords if k in hay)
        if score and not re.search(r"\.(pdf|jpg|png|zip|docx?)$", path) and path.count("/") <= 4:
            scored.append((score, -len(path), url))
    scored.sort(reverse=True)
    picked: list[str] = []
    for _, _, u in scored:
        if u.rstrip("/") != home_url.rstrip("/") and u not in picked:
            picked.append(u)
        if len(picked) >= max_pages:
            break
    return picked


def normalise_url(url: str) -> str:
    url = url.strip()
    if url and "://" not in url:
        url = "https://" + url
    return url
