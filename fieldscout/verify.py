"""Deterministic (non-LLM) verification. The LLM may only *select* facts; these checks decide if they are real.

Rule of thumb enforced everywhere: a company or person name is accepted only if it literally appears
in a page or search result we fetched. Anything that cannot be traced to a source is dropped.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from urllib.parse import urlparse

LEGAL_SUFFIXES = {
    "pvt", "private", "ltd", "limited", "llp", "inc", "co", "company", "corp", "corporation", "opc",
    "india", "the", "and", "of", "&", "services", "service", "solutions", "solution", "enterprises", "group",
}
STOP = {"the", "and", "of", "in", "at", "for", "a", "an", "&", "-", "by", "to", "near", "me"}
# Words that mark a team/department/role rather than a human name.
NON_PERSON = {"customer", "care", "support", "team", "sales", "service", "services", "admin", "office", "desk", "help",
              "helpdesk", "contact", "enquiry", "enquiries", "department", "hr", "marketing", "accounts", "info", "manager",
              "head", "founder", "director", "ceo", "owner", "store", "branch", "centre", "center", "technician", "staff",
              "linkedin", "india", "private", "limited", "pvt", "ltd", "company", "group", "solutions", "repair", "repairs"}


def fold(text: str) -> str:
    """Lowercase, strip accents/punctuation, collapse whitespace."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def norm_name(name: str) -> str:
    toks = [t for t in fold(name).split() if t not in LEGAL_SUFFIXES]
    return " ".join(toks) or fold(name)


def distinctive_tokens(name: str, generic: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Tokens that identify this business (drops legal suffixes and industry words like 'repair')."""
    toks = [t for t in fold(name).split() if t not in LEGAL_SUFFIXES and t not in STOP and t not in generic and len(t) > 1]
    return toks


def name_in_text(name: str, text: str, generic: set[str] | frozenset[str] = frozenset()) -> bool:
    """Business name appears in text: full normalised name, or all its distinctive tokens."""
    ft = f" {fold(text)} "
    nn = norm_name(name)
    if nn and f" {nn} " in ft:
        return True
    toks = distinctive_tokens(name, generic)
    if not toks:
        return f" {fold(name)} " in ft
    if len(toks) == 1 and len(toks[0]) < 4:
        return False  # too short to be meaningful on its own
    return all(f" {t} " in ft or (len(t) >= 5 and t in ft) for t in toks)


def person_in_text(person: str, text: str) -> bool:
    fp, ft = fold(person), f" {fold(text)} "
    return bool(fp) and len(fp.split()) >= 2 and f" {fp} " in ft


# Template/demo names that appear on unfinished websites.
PLACEHOLDER_NAMES = {"john doe", "jane doe", "lorem ipsum", "your name", "full name",
                     "first last", "test user", "admin user", "demo user", "sample name"}


def looks_like_person(name: str) -> bool:
    folded = " ".join(t for t in fold(name).split() if t not in {"mr", "mrs", "ms", "dr", "er"})
    if folded in PLACEHOLDER_NAMES:
        return False
    parts = (name or "").replace(".", " ").split()
    if not 2 <= len(parts) <= 5:
        return False
    if any(ch.isdigit() for ch in name) or "@" in name:
        return False
    if any(p.lower() in NON_PERSON for p in parts):
        return False
    alpha = [p for p in parts if p.isalpha()]
    return len(alpha) >= 2


def linkedin_profile_slug(url: str) -> str | None:
    try:
        p = urlparse(url)
    except ValueError:
        return None
    if "linkedin.com" not in p.netloc:
        return None
    m = re.match(r"^/in/([^/?#]+)", p.path)
    return m.group(1) if m else None


def normalise_linkedin(url: str) -> str | None:
    slug = linkedin_profile_slug(url)
    return f"https://www.linkedin.com/in/{slug}/" if slug else None


def slug_matches_name(name: str, url: str) -> bool:
    """LinkedIn vanity slug contains the first or last name (catches mismatched search titles)."""
    slug = linkedin_profile_slug(url)
    if not slug:
        return False
    s = fold(slug).replace(" ", "")
    toks = [t for t in fold(name).split() if len(t) >= 3]
    return any(t in s for t in toks)


def parse_linkedin_title(title: str) -> dict:
    """'Rahul Sharma - Founder - Acme Repairs | LinkedIn' -> {name, headline}.
    Search engines sometimes glue several results together; keep only the first one."""
    t = re.split(r"\s*[|·]\s*LinkedIn", title or "", maxsplit=1)[0]
    t = re.split(r"\.\.\.|…", t, maxsplit=1)[0]
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", t) if p.strip()]
    if not parts:
        return {"name": "", "headline": ""}
    headline = re.split(r"\s+\|\s+", " - ".join(parts[1:]), maxsplit=1)[0]
    return {"name": parts[0], "headline": headline}


@lru_cache(maxsize=2048)
def email_domain_accepts_mail(email: str) -> bool:
    domain = email.rsplit("@", 1)[-1].lower()
    try:
        import dns.resolver

        return len(dns.resolver.resolve(domain, "MX", lifetime=8)) > 0
    except Exception:
        return False


def valid_email(email: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email or ""))


def quote_supported(quote: str, text: str, min_ratio: float = 0.8) -> bool:
    """An 'evidence' quote returned by the LLM must really be in the source text."""
    q, t = fold(quote), fold(text)
    if not q:
        return False
    if q in t:
        return True
    words = q.split()
    if len(words) < 4:
        return False
    hits = sum(1 for w in words if f" {w} " in f" {t} ")
    return hits / len(words) >= min_ratio


def email_matches_domain(email: str, website: str) -> bool:
    from .search import domain_of

    d = domain_of(website)
    e = email.lower()
    return bool(d) and (e.endswith("@" + d) or e.endswith("." + d))


def business_named_in(name: str, text: str, generic: set[str] | frozenset[str] = frozenset()) -> bool:
    """Strict version for third-party text (e.g. a LinkedIn headline): the full business name must appear,
    unless the name has two or more distinctive words and all of them appear. Stops 'Service Clone' matching
    someone who works at a different company called 'Clone'."""
    ft = f" {fold(text)} "
    if f" {fold(name)} " in ft:
        return True
    nn = norm_name(name)
    if len(nn.split()) >= 2 and f" {nn} " in ft:  # e.g. "Acme Repairs Pvt Ltd" -> "acme repairs"
        return True
    toks = distinctive_tokens(name, generic)
    return len(toks) >= 2 and all(f" {t} " in ft for t in toks)
