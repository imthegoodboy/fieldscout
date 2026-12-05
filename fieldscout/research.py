"""Stage 2 — research each candidate: website, facts, branches, people, contact details.

Everything the LLM extracts must come with an exact quote; quotes and names are re-checked
against the fetched text before they are stored.
"""
from __future__ import annotations

import json
import re
from typing import Callable

from . import db, llm
from .config import settings
from .discover import generic_words
from .fetch import fetch, find_emails, find_phones, pick_pages
from .search import SearchError, domain_of, is_directory, search
from .verify import (business_named_in, looks_like_person, name_in_text, normalise_linkedin, parse_linkedin_title, person_in_text,
                     quote_supported, slug_matches_name, valid_email, email_matches_domain, distinctive_tokens, fold)

Log = Callable[[str], None]
EMPLOYEES_RE = re.compile(r"(\d[\d,]*)\s*(?:-|to|–)\s*(\d[\d,]*)\s+employees|(\d[\d,]*)\+?\s+employees", re.I)


def _search_safe(q: str, log: Log | None = None) -> list[dict]:
    try:
        return search(q)
    except SearchError as e:
        if log:
            log(f"search failed: {q} ({e})")
        return []


def find_website(company: dict, generic: set[str], log: Log | None = None) -> tuple[str, list[dict]]:
    """Look up the official website when discovery did not give one. Returns (url, listing_sources)."""
    results = _search_safe(f'"{company["name"]}" {company["city"]}', log)
    listings, site = [], ""
    toks = distinctive_tokens(company["name"], generic)
    for r in results:
        hay = f"{r['title']} {r['snippet']}"
        if not name_in_text(company["name"], hay, generic):
            continue
        if is_directory(r["url"]):
            listings.append({"url": r["url"], "kind": "listing", "note": r["title"][:120]})
            continue
        dom = fold(domain_of(r["url"])).replace(" ", "")
        if not site and toks and any(t in dom for t in toks if len(t) >= 4):
            site = r["url"].split("?")[0]
    return site, listings[:3]


FACTS_SYSTEM = """You are a careful business researcher. From the website text of ONE business, extract facts.
Every fact needs an exact supporting quote copied from the text (max 25 words). If the text does not say it, use null.
Return JSON:
{
 "same_business": true/false,            # is this website really the business named below?
 "description": "1 sentence: what they do, plainly",
 "hands_on_services": ["physical tasks their workers do, max 6, from the text"],
 "branches": {"count": int|null, "quote": "..."},     # number of branches/outlets/service centres/workshops
 "locations": ["city/area names where they operate, from the text"],
 "in_target_city": {"value": true/false/null, "quote": "..."},
 "team_size": {"value": int|null, "quote": "..."},    # technicians / employees / engineers if stated
 "founded": {"value": "year or null", "quote": "..."},
 "people": [{"name": "Full Name", "title": "role as written", "quote": "exact text mentioning them", "email": "if shown next to them else ''"}]
}
Only include people who WORK AT this business (founder, owner, director, manager, head technician...).
Do NOT include customers, clients, reviewers, testimonial authors, celebrities or people from other companies.
Never guess. Never use outside knowledge."""


def rank_emails(emails: list[str], website: str = "") -> list[str]:
    """Best address to pitch first: the business's own domain, then decision-maker/general inboxes, and
    grievance/support/careers/no-reply addresses last (prefix lists in config/agent.yaml)."""
    pref = [p.lower() for p in settings.get("people.preferred_email_prefixes", [])]
    avoid = [p.lower() for p in settings.get("people.avoid_email_prefixes", [])]

    def key(e: str) -> tuple:
        local = e.split("@")[0].lower()
        base = re.split(r"[._+-]", local)[0]
        own = 0 if website and email_matches_domain(e, website) else 1
        if local in avoid or base in avoid:
            return (2, own, 0, e)
        if local in pref or base in pref:
            return (0, own, pref.index(local if local in pref else base), e)
        return (1, own, 0, e)
    return sorted(dict.fromkeys(emails), key=key)


def is_staff_title(title: str, profile_titles: list[str]) -> bool:
    """A role at the business (from the industry profile + config), not a customer or reviewer."""
    t = fold(title)
    if not t or any(w in t.split() for w in settings.get("people.non_staff_words", [])):
        return False
    words = {w for x in profile_titles + settings.get("people.staff_role_words", []) for w in fold(x).split() if len(w) > 2}
    return any(w in t.split() for w in words)


def number_in_quote(value, quote: str) -> bool:
    """A count the model reports must literally appear in its supporting quote."""
    if value in (None, ""):
        return False
    return bool(re.search(rf"(?<!\d){re.escape(str(value))}(?!\d)", quote or ""))


def read_website(company: dict, city: str, generic: set[str], log: Log | None = None,
                 profile_titles: list[str] | None = None) -> dict:
    profile_titles = profile_titles or []
    url = company["website"]
    home = fetch(url)
    if not home or not home.get("text") or home.get("status", 500) >= 400:
        return {"live": False}
    max_pages = int(settings.get("enrich.max_pages_per_site", 6))
    pages = [home]
    for u in pick_pages(home.get("html", ""), home["final_url"], max_pages - 1):
        p = fetch(u)
        if p and p.get("text"):
            pages.append(p)
    per_page = int(settings.get("enrich.max_chars_per_page", 6000))
    corpus = "\n\n".join(f"### PAGE {p['final_url']}\n{p['text'][:per_page]}" for p in pages)
    full_text = " ".join(p["text"] for p in pages)
    emails, phones = [], []
    for p in pages:
        emails += [e for e in find_emails(p["text"], p.get("html", "")) if e not in emails]
        phones += [x for x in find_phones(p["text"]) if x not in phones]
    user = f"Business: {company['name']}\nTarget city: {city}\nWebsite: {url}\n\n{corpus[:22000]}"
    try:
        facts = llm.ask_json(FACTS_SYSTEM, user, fast=True, kind="research_site")
    except llm.LLMError as e:
        if log:
            log(f"LLM extraction failed for {company['name']}: {e}")
        facts = {}
    # --- deterministic checks on everything the model claimed ---
    def ok(q: dict | None) -> bool:
        return bool(q) and bool(q.get("quote")) and quote_supported(q["quote"], full_text)

    branches = facts.get("branches") or {}
    team = facts.get("team_size") or {}
    in_city = facts.get("in_target_city") or {}
    people = []
    for p in facts.get("people") or []:
        name = (p.get("name") or "").strip()
        if not is_staff_title(p.get("title") or "", profile_titles):
            continue  # testimonials / customers / unrelated people
        if looks_like_person(name) and person_in_text(name, full_text):
            em = (p.get("email") or "").strip().lower()
            people.append({"name": name, "title": (p.get("title") or "").strip()[:80],
                           "email": em if valid_email(em) and em in full_text.lower() else "",
                           "source_url": next((pg["final_url"] for pg in pages if person_in_text(name, pg["text"])), url),
                           "evidence": (p.get("quote") or "")[:200]})
    return {
        "live": True,
        "final_url": home["final_url"],
        "title": home.get("title", ""),
        "name_on_site": name_in_text(company["name"], f"{home.get('title','')} {full_text[:20000]}", generic),
        "same_business": bool(facts.get("same_business", True)),
        "description": facts.get("description") or "",
        "hands_on_services": [s for s in (facts.get("hands_on_services") or []) if isinstance(s, str)][:6],
        "branches": branches.get("count") if ok(branches) and number_in_quote(branches.get("count"), branches.get("quote")) else None,
        "branches_quote": branches.get("quote") if ok(branches) else "",
        "locations": [x for x in (facts.get("locations") or []) if isinstance(x, str) and fold(x) in fold(full_text)][:15],
        "in_city": in_city.get("value") if ok(in_city) else None,
        "in_city_quote": in_city.get("quote") if ok(in_city) else "",
        "team_size": team.get("value") if ok(team) and number_in_quote(team.get("value"), team.get("quote")) else None,
        "team_quote": team.get("quote") if ok(team) else "",
        "people": people,
        "emails": emails[:6],
        "phones": phones[:4],
        "pages": [p["final_url"] for p in pages],
    }


def linkedin_company_size(company: dict, generic: set[str], log: Log | None = None) -> dict:
    results = _search_safe(f'site:linkedin.com/company "{company["name"]}"', log)
    for r in results:
        if "linkedin.com/company" not in r["url"]:
            continue
        hay = f"{r['title']} {r['snippet']}"
        if not name_in_text(company["name"], hay, generic):
            continue
        m = EMPLOYEES_RE.search(hay)
        size = None
        if m:
            nums = [int(x.replace(",", "")) for x in m.groups() if x]
            size = nums
        return {"url": r["url"].split("?")[0], "employees": size, "snippet": r["snippet"][:200]}
    return {}


def linkedin_people(company: dict, profile: dict, generic: set[str], log: Log | None = None) -> list[dict]:
    """Find decision-makers via search results that point at linkedin.com/in/ profiles."""
    titles = profile.get("decision_maker_titles") or ["Founder", "Owner", "Director"]
    top, mid = titles[:6], titles[6:9]
    queries = [f'site:linkedin.com/in "{company["name"]}" {" OR ".join(top)}']
    if mid:
        queries.append(f'site:linkedin.com/in "{company["name"]}" {company["city"]} {" OR ".join(mid[:3])}')
    queries = queries[: int(settings.get("people.max_linkedin_queries_per_company", 2))]
    found: dict[str, dict] = {}
    for q in queries:
        for r in _search_safe(q, log):
            url = normalise_linkedin(r["url"])
            if not url or url in found:
                continue
            parsed = parse_linkedin_title(r["title"])
            name = re.sub(r"\s*\(.*?\)", "", parsed["name"]).strip()
            if not looks_like_person(name):
                continue
            hay = f"{r['title']} {r['snippet']}"
            if not name_in_text(company["name"], hay, generic):
                continue  # profile must mention this business
            found[url] = {"name": name, "title": parsed["headline"][:100], "linkedin_url": url, "source_url": url,
                          "evidence": hay[:400], "slug_ok": slug_matches_name(name, url)}
    return confirm_linkedin_people(company, list(found.values()), log)


CONFIRM_SYSTEM = """You check LinkedIn search results. Search engines often glue text from different people together, so be strict.
For each candidate decide from ITS OWN text only whether it clearly says this person works (or worked) at the named business,
and copy the exact words (max 20) from that text that show it — the words must include the business name.
Return JSON: {"people": [{"id": <id>, "works_there": true/false, "current": true/false, "role": "role at this business or ''",
"quote": "exact words from the text"}]}"""


def confirm_linkedin_people(company: dict, cands: list[dict], log: Log | None = None) -> list[dict]:
    """Keep only people whose own search result ties them to this business (LLM picks, code re-checks the quote)."""
    if not cands:
        return []
    listing = [{"id": i, "name": c["name"], "text": c["evidence"]} for i, c in enumerate(cands)]
    try:
        d = llm.ask_json(CONFIRM_SYSTEM, f"Business: {company['name']} ({company['city']})\nCandidates: {json.dumps(listing, ensure_ascii=False)}",
                         fast=True, kind="confirm_person")
        verdicts = {int(v["id"]): v for v in d.get("people", []) if isinstance(v, dict) and str(v.get("id", "")).isdigit()}
    except (llm.LLMError, ValueError, TypeError) as e:
        if log:
            log(f"Could not confirm LinkedIn people for {company['name']}: {e}")
        return []
    generic = set()
    out = []
    for i, c in enumerate(cands):
        v = verdicts.get(i) or {}
        quote = (v.get("quote") or "").strip()
        if not v.get("works_there") or not quote_supported(quote, c["evidence"]) or not business_named_in(company["name"], quote):
            continue
        verified = bool(c["slug_ok"] and v.get("current", True))
        note = ("LinkedIn result says they work here" + ("" if v.get("current", True) else " (possibly past role)")
                + ("; profile URL matches name" if c["slug_ok"] else "; custom profile URL — check the profile by hand"))
        out.append({"name": c["name"], "title": (v.get("role") or c["title"])[:100], "linkedin_url": c["linkedin_url"],
                    "source_url": c["source_url"], "evidence": quote, "verified": verified, "verification_note": note})
    return out


CHOOSE_SYSTEM = """Pick who to contact at a business to ask permission for a 1-2 day paid filming visit of their workers.
The best contact can say yes quickly: owner/founder/MD for small and mid businesses, or operations/service/workshop head
for larger ones. Choose ONLY from the candidate ids given. Prefer verified candidates. Use null if nobody fits.
Return JSON: {"primary": <id or null>, "backup": <id or null>, "reason": "short"}"""


def can_decide(title: str, profile: dict) -> bool | None:
    """True: role can approve a visit (owner, founder, manager...). False: a stated role that can't (technician,
    engineer...). None: the source states no role at all."""
    t = set(fold(title or "").split())
    decision = {w for x in profile.get("decision_maker_titles", []) + settings.get("people.decision_role_words", [])
                for w in fold(x).split() if len(w) > 1}
    if t & decision:
        return True
    staff = {w for x in settings.get("people.staff_role_words", []) for w in fold(x).split() if len(w) > 1}
    other_roles = {"engineer", "technician", "executive", "intern", "analyst", "developer", "associate", "assistant",
                   "trainee", "student", "consultant", "designer", "accountant", "operator", "agent", "specialist"}
    return False if t & (staff | other_roles) else None


def choose_contacts(company: dict, candidates: list[dict], profile: dict) -> tuple[int | None, int | None]:
    """LLM proposes; rules make sure the main contact can approve a visit (stated decision role first,
    then a verified person whose role the source doesn't state; never someone with a non-deciding role)."""
    if not candidates:
        return None, None
    p, b = _choose_contacts(company, candidates, profile)
    order = [i for i in (p, b) if i is not None] + [i for i in range(len(candidates)) if i not in (p, b)]
    deciders = [i for i in order if can_decide(candidates[i].get("title", ""), profile) is True]
    unknown = [i for i in order if can_decide(candidates[i].get("title", ""), profile) is None and candidates[i].get("verified")]
    ranked = deciders + unknown
    if not ranked:
        return None, (p if p is not None else None)
    primary = ranked[0]
    backup = ranked[1] if len(ranked) > 1 else next((i for i in order if i != primary), None)
    return primary, backup


def _choose_contacts(company: dict, candidates: list[dict], profile: dict) -> tuple[int | None, int | None]:
    if not candidates:
        return None, None
    if len(candidates) == 1:
        return 0, None
    listing = [{"id": i, "name": c["name"], "title": c.get("title", ""), "verified": c.get("verified", False),
                "found_on": "company website" if "linkedin" not in (c.get("source_url") or "") else "LinkedIn"}
               for i, c in enumerate(candidates)]
    user = (f"Business: {company['name']} ({company.get('sub_type','')}, {company['city']})\n"
            f"Preferred titles, most decisive first: {profile.get('decision_maker_titles')}\nCandidates: {json.dumps(listing)}")
    try:
        d = llm.ask_json(CHOOSE_SYSTEM, user, fast=True, kind="choose_contact")
        valid = set(range(len(candidates)))
        p = d.get("primary") if d.get("primary") in valid else None
        b = d.get("backup") if d.get("backup") in valid and d.get("backup") != p else None
        if p is not None:
            return p, b
    except llm.LLMError:
        pass
    # deterministic fallback: title order, verified first
    order = [t.lower() for t in profile.get("decision_maker_titles", [])]

    def rank(i: int) -> tuple:
        t = (candidates[i].get("title") or "").lower()
        pos = next((k for k, x in enumerate(order) if x in t), 99)
        return (not candidates[i].get("verified"), pos)

    idx = sorted(range(len(candidates)), key=rank)
    return idx[0], (idx[1] if len(idx) > 1 else None)


def retry_contacts(company: dict, profile: dict, log: Log) -> bool:
    """Search again for decision-makers (e.g. after search engines were rate-limiting). Returns True if a primary was found."""
    generic = generic_words(profile)
    existing = [{"name": k["name"], "title": k["title"], "linkedin_url": k["linkedin_url"], "email": k["email"],
                 "source_url": k["source_url"], "evidence": k["evidence"], "verified": bool(k["verified"]),
                 "verification_note": k["verification_note"]}
                for k in db.contacts_for(company["id"]) if looks_like_person(k["name"])]
    saved = settings.get("people.max_linkedin_queries_per_company", 1)
    settings.agent.setdefault("people", {})["max_linkedin_queries_per_company"] = 2
    try:
        found = linkedin_people(company, profile, generic, log)
    finally:
        settings.agent["people"]["max_linkedin_queries_per_company"] = saved
    for lp in found:
        if not any(fold(lp["name"]) == fold(e["name"]) for e in existing):
            existing.append(lp)
    p_idx, b_idx = choose_contacts(company, existing, profile)
    db.execute("DELETE FROM contacts WHERE company_id = ?", (company["id"],))
    for i, p in enumerate(existing):
        role = "primary" if i == p_idx else "backup" if i == b_idx else "other"
        db.insert("contacts", {"company_id": company["id"], "name": p["name"], "title": p.get("title", ""), "role": role,
                               "linkedin_url": p.get("linkedin_url", ""), "email": p.get("email", ""),
                               "email_kind": "on_website" if p.get("email") else "", "source_url": p.get("source_url", ""),
                               "evidence": p.get("evidence", ""), "verified": 1 if p.get("verified") else 0,
                               "verification_note": p.get("verification_note", "")})
    return p_idx is not None


def research_company(company: dict, profile: dict, log: Log) -> None:
    """Fill a candidate row with website facts, size signals and contacts (status -> enriched)."""
    cid, generic = company["id"], generic_words(profile)
    sources = list(company.get("sources") or [])
    upd: dict = {}
    if not company.get("website"):
        site, listings = find_website(company, generic, log)
        sources += [s for s in listings if s["url"] not in {x["url"] for x in sources}]
        if site:
            company["website"] = site
            upd.update(website=site, domain=domain_of(site))
    site_info: dict = {"live": False}
    if company.get("website"):
        site_info = read_website(company, company["city"], generic, log, profile.get("decision_maker_titles", []))
        if site_info.get("live"):
            sources.append({"url": site_info["final_url"], "kind": "website", "note": site_info.get("title", "")[:120]})
    li_company = linkedin_company_size(company, generic, log)
    if li_company:
        sources.append({"url": li_company["url"], "kind": "linkedin_company", "note": li_company.get("snippet", "")[:160]})

    # contacts
    people = [{**p, "verified": True, "verification_note": "Name appears on the company's own website"}
              for p in site_info.get("people", [])]
    if settings.get("people.search_linkedin", True):
        for lp in linkedin_people(company, profile, generic, log):
            twin = next((p for p in people if fold(p["name"]) == fold(lp["name"])), None)
            if twin:
                twin["linkedin_url"] = lp["linkedin_url"]
                twin["verification_note"] += "; LinkedIn profile found"
            else:
                people.append(lp)
    p_idx, b_idx = choose_contacts({**company, **upd}, people, profile)
    db.execute("DELETE FROM contacts WHERE company_id = ?", (cid,))
    for i, p in enumerate(people):
        role = "primary" if i == p_idx else "backup" if i == b_idx else "other"
        email = p.get("email") or ""
        db.insert("contacts", {"company_id": cid, "name": p["name"], "title": p.get("title", ""), "role": role,
                               "linkedin_url": p.get("linkedin_url", ""), "email": email,
                               "email_kind": "on_website" if email else "",
                               "source_url": p.get("source_url", ""), "evidence": p.get("evidence", ""),
                               "verified": 1 if p.get("verified") else 0, "verification_note": p.get("verification_note", "")})

    emails = rank_emails((company.get("emails") or []) + site_info.get("emails", []), company.get("website") or "")
    phones = list(dict.fromkeys((company.get("phones") or []) + site_info.get("phones", [])))
    signals = dict(company.get("signals") or {})
    signals.update({
        "site_live": site_info.get("live", False), "name_on_site": site_info.get("name_on_site", False),
        "same_business": site_info.get("same_business", True), "site_description": site_info.get("description", ""),
        "hands_on_services": site_info.get("hands_on_services", []), "branches": site_info.get("branches"),
        "branches_quote": site_info.get("branches_quote", ""), "locations": site_info.get("locations", []),
        "in_city": site_info.get("in_city"), "in_city_quote": site_info.get("in_city_quote", ""),
        "team_size": site_info.get("team_size"), "team_quote": site_info.get("team_quote", ""),
        "linkedin_company": li_company, "pages_read": site_info.get("pages", []),
    })
    upd.update(sources=sources, emails=emails[:6], phones=phones[:4], signals=signals,
               description=site_info.get("description", ""), status="enriched")
    db.update("companies", cid, upd)
