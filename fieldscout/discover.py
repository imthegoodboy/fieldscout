"""Stage 1 — discovery: turn (industry profile, city) into a deduplicated pool of candidate businesses.

Sources: web search (free DuckDuckGo by default), "top N" listicle pages, and OpenStreetMap.
The LLM only labels search results and copies names out of them; every name is then checked
against the result text it came from (verify.name_in_text) before it is kept.
"""
from __future__ import annotations

import itertools
import json
import re
from collections import defaultdict
from typing import Callable

from . import db, llm, osm
from .config import settings
from .fetch import fetch
from .search import SearchError, domain_of, is_directory, search
from .verify import distinctive_tokens, fold, name_in_text, norm_name

Log = Callable[[str], None]

CHAIN_RE = re.compile(r"(\d{1,4})\+?\s*(?:branches|outlets|stores|centres|centers|service centres|service centers|locations|workshops|franchises|labs|clinics)", re.I)


def generic_words(profile: dict) -> set[str]:
    """Industry words that do not identify a specific business (e.g. 'repair', 'mobile')."""
    words: set[str] = set()
    for st in profile.get("subtypes", []):
        for phrase in [st.get("name", ""), *st.get("keywords", [])]:
            words |= set(fold(phrase).split())
    words |= set(fold(profile.get("name", "")).split())
    return {w for w in words if len(w) > 2}


def build_queries(profile: dict, areas: list[str], budget: int) -> list[dict]:
    """Spread the query budget over sub-types (by weight), areas and templates."""
    subtypes = sorted(profile.get("subtypes", []), key=lambda s: -float(s.get("weight", 0.5)))
    templates = profile.get("search_queries") or ["{kw} {area}"]
    total_w = sum(float(s.get("weight", 0.5)) for s in subtypes) or 1
    queries: list[dict] = []
    for st in subtypes:
        share = max(1, round(budget * float(st.get("weight", 0.5)) / total_w))
        combos = itertools.product(range(len(templates)), st.get("keywords", []) or [st["name"]], areas)
        # interleave so we don't spend the whole share on one area/template
        combos = sorted(combos, key=lambda c: (c[0] + list(areas).index(c[2]), c[0]))
        seen = set()
        for ti, kw, area in combos:
            q = templates[ti].format(kw=kw, area=area)
            if q in seen:
                continue
            seen.add(q)
            queries.append({"q": q, "subtype": st["name"], "area": area})
            if len([x for x in queries if x["subtype"] == st["name"]]) >= share:
                break
    return queries[:budget]


EXTRACT_SYSTEM = """You label web search results for a business-development researcher.
For EACH numbered result decide its kind:
- "business_site": the URL is the official website of ONE specific business (not a directory/marketplace/news/blog).
- "listing": a directory or marketplace page (Justdial, IndiaMART, Sulekha...) or a maps/listing page.
- "article": a blog/news/"top 10" article that names several businesses.
- "irrelevant": anything else.
Then list the specific businesses that the TITLE or SNIPPET names, that plausibly belong to the target industry and city.
RULES: copy each business name EXACTLY as written in the title/snippet. Never add a business that is not written there.
Do not list brands' corporate HQs, generic phrases ("mobile repair shop"), or people.
Return JSON: {"results": [{"i": <number>, "kind": "...", "businesses": [{"name": "...", "subtype": "<one of the given sub-types or ''>"}]}]}"""


def _label_results(results: list[dict], profile: dict, city: str) -> list[dict]:
    lines = []
    for i, r in enumerate(results):
        lines.append(f"[{i}] URL: {r['url']}\nTITLE: {r.get('title','')}\nSNIPPET: {r.get('snippet','')[:300]}")
    subtypes = [s["name"] for s in profile.get("subtypes", [])]
    user = (f"Target industry: {profile['name']}\nSub-types: {json.dumps(subtypes)}\nCity: {city}\n\n" + "\n\n".join(lines))
    data = llm.ask_json(EXTRACT_SYSTEM, user, fast=True, kind="discover_label")
    return data.get("results", []) if isinstance(data, dict) else []


ARTICLE_SYSTEM = """You extract businesses named in an article/web page for a business-development researcher.
List only specific, named businesses in the target industry and city that the page text explicitly mentions.
Copy each name EXACTLY as written in the text. If the page gives the business's own website, include it; otherwise "".
If the text says how many branches/outlets it has, copy that phrase into "evidence".
Return JSON: {"businesses": [{"name": "...", "website": "...", "subtype": "...", "evidence": "<short exact phrase from the text>"}]}"""


def _extract_from_article(page_text: str, profile: dict, city: str) -> list[dict]:
    subtypes = [s["name"] for s in profile.get("subtypes", [])]
    user = f"Target industry: {profile['name']}\nSub-types: {json.dumps(subtypes)}\nCity: {city}\n\nPAGE TEXT:\n{page_text[:9000]}"
    data = llm.ask_json(ARTICLE_SYSTEM, user, fast=True, kind="discover_article")
    return data.get("businesses", []) if isinstance(data, dict) else []


class Pool:
    """Candidate pool with merge-by-name/domain."""

    def __init__(self, generic: set[str]):
        self.items: dict[str, dict] = {}
        self.by_domain: dict[str, str] = {}
        self.generic = generic

    def add(self, name: str, *, website: str = "", subtype: str = "", source: dict, signal: dict | None = None,
            maps_url: str = "", address: str = "", phone: str = "", email: str = "") -> None:
        name = re.sub(r"\s+", " ", name).strip(" -|,.")
        if len(name) < 3 or len(name) > 90:
            return
        key = norm_name(name)
        if not key or key in self.generic or not distinctive_tokens(name, self.generic):
            return  # generic phrases like "mobile repair shop" are not businesses
        dom = domain_of(website) if website and not is_directory(website) else ""
        if dom and dom in self.by_domain:
            key = self.by_domain[dom]
        item = self.items.get(key)
        if item is None:
            item = self.items[key] = {"name": name, "norm_name": key, "website": "", "domain": "", "subtypes": defaultdict(int),
                                      "sources": [], "snippets": [], "maps_url": "", "address": "", "phones": [], "emails": [],
                                      "osm_count": 0, "mentions": 0, "chain_hint": 0}
        if dom and not item["domain"]:
            item["domain"], item["website"] = dom, f"https://{dom}" if not website.startswith("http") else website.split("?")[0]
            self.by_domain[dom] = key
        if subtype:
            item["subtypes"][subtype] += 1
        if source and source.get("url") not in {s["url"] for s in item["sources"]}:
            item["sources"].append(source)
        item["mentions"] += 1
        if signal:
            snip = signal.get("snippet", "")
            if snip:
                item["snippets"].append(snip[:300])
                m = CHAIN_RE.search(snip)
                if m:
                    item["chain_hint"] = max(item["chain_hint"], int(m.group(1)))
            if signal.get("osm"):
                item["osm_count"] += 1
        for field, val in (("maps_url", maps_url), ("address", address)):
            if val and not item[field]:
                item[field] = val
        if phone and phone not in item["phones"]:
            item["phones"].append(phone)
        if email and email not in item["emails"]:
            item["emails"].append(email)


def pre_score(item: dict, profile: dict) -> float:
    weights = {s["name"]: float(s.get("weight", 0.5)) for s in profile.get("subtypes", [])}
    st = max(item["subtypes"], key=item["subtypes"].get) if item["subtypes"] else ""
    w = weights.get(st, 0.5)
    s = 40 * w
    s += 15 if item["domain"] else 0
    s += min(20, 4 * item["chain_hint"] ** 0.5) if item["chain_hint"] else 0
    s += min(10, 3 * (item["osm_count"] - 1)) if item["osm_count"] > 1 else 0
    s += min(15, 3 * item["mentions"])
    return round(s, 1)


def discover(run_id: int, profile: dict, city: dict, target: int, log: Log, should_stop: Callable[[], bool] = lambda: False) -> int:
    generic = generic_words(profile)
    pool = Pool(generic)
    areas = city["areas"]
    budget = int(settings.get("discovery.max_search_queries", 60))
    queries = build_queries(profile, areas, budget)
    log(f"Planned {len(queries)} web searches across {len(areas)} area(s) and {len(profile.get('subtypes', []))} sub-types")

    articles: list[dict] = []
    batch: list[dict] = []

    def flush() -> None:
        if not batch:
            return
        try:
            labels = _label_results(batch, profile, city["name"])
        except llm.LLMError as e:
            log(f"LLM labelling failed for a batch: {e}")
            batch.clear()
            return
        for lab in labels:
            try:
                r = batch[int(lab.get("i"))]
            except (TypeError, ValueError, IndexError):
                continue
            kind = lab.get("kind", "")
            hay = f"{r.get('title','')} {r.get('snippet','')}"
            if kind == "article" and not is_directory(r["url"]):
                articles.append(r)
            for b in lab.get("businesses", []) or []:
                name = (b.get("name") or "").strip()
                if not name or not name_in_text(name, hay, generic):
                    continue  # the LLM can only copy names that are really in the result
                website = r["url"] if kind == "business_site" and not is_directory(r["url"]) else ""
                pool.add(name, website=website, subtype=b.get("subtype") or r["_subtype"],
                         source={"url": r["url"], "kind": "search:" + kind, "note": r.get("title", "")[:120]},
                         signal={"snippet": r.get("snippet", "")})
        batch.clear()

    for i, q in enumerate(queries):
        if should_stop():
            break
        try:
            results = search(q["q"])
        except SearchError as e:
            log(f"Search failed for '{q['q']}': {e}")
            continue
        for r in results:
            r["_subtype"] = q["subtype"]
            batch.append(r)
            if len(batch) >= 12:
                flush()
        if (i + 1) % 10 == 0:
            log(f"Searched {i + 1}/{len(queries)} queries, {len(pool.items)} businesses so far")
    flush()

    # "Top 10 ..." articles name many local businesses — read a few of them.
    if settings.get("discovery.read_listicle_pages", True) and not should_stop():
        seen_dom: set[str] = set()
        picked = []
        for a in articles:
            d = domain_of(a["url"])
            if d not in seen_dom:
                seen_dom.add(d)
                picked.append(a)
        picked = picked[: int(settings.get("discovery.max_listicle_pages", 12))]
        log(f"Reading {len(picked)} list articles for named businesses")
        for a in picked:
            if should_stop():
                break
            page = fetch(a["url"])
            if not page or not page.get("text"):
                continue
            try:
                found = _extract_from_article(page["text"], profile, city["name"])
            except llm.LLMError:
                continue
            for b in found:
                name = (b.get("name") or "").strip()
                if not name or not name_in_text(name, page["text"], generic):
                    continue
                site = (b.get("website") or "").strip()
                if site and (is_directory(site) or domain_of(site) not in page.get("html", "")):
                    site = ""  # only accept websites actually linked/mentioned on the page
                pool.add(name, website=site, subtype=b.get("subtype", ""),
                         source={"url": a["url"], "kind": "article", "note": (b.get("evidence") or "")[:160]},
                         signal={"snippet": b.get("evidence", "")})

    # OpenStreetMap — real mapped places; repeated names across the city reveal chains.
    if settings.get("discovery.use_openstreetmap", True) and not should_stop():
        tags_by_sub = {s["name"]: s.get("osm_tags", []) for s in profile.get("subtypes", []) if s.get("osm_tags")}
        limit = int(settings.get("discovery.osm_max_results_per_area", 120))
        for area in areas:
            geo_q = (city.get("geocode") or {}).get(area, area)
            g = osm.geocode(geo_q, "" if "," in geo_q else city.get("country", ""), city.get("country_code", ""))
            if not g:
                log(f"Could not geocode {area} on OpenStreetMap")
                continue
            n_before = len(pool.items)
            all_tags = sorted({t for tags in tags_by_sub.values() for t in tags})
            for el in osm.query_tags(all_tags, g["bbox"], limit):  # one query per area, mapped back to sub-types
                if not el["name"]:
                    continue
                sub = next((s_ for s_, tags in tags_by_sub.items() if any(osm.matches(el["tags"], t) for t in tags)), "")
                pool.add(el["name"], website=el["website"], subtype=sub, maps_url=el["maps_url"],  # name, not brand: dealers of one OEM are separate businesses
                         address=el["address"] or area, phone=el["phone"], email=el["email"],
                         source={"url": el["osm_url"], "kind": "openstreetmap", "note": el["address"] or area},
                         signal={"osm": True})
            log(f"OpenStreetMap {area}: +{len(pool.items) - n_before} businesses")

    items = list(pool.items.values())
    for it in items:
        it["pre_score"] = pre_score(it, profile)
    items.sort(key=lambda x: -x["pre_score"])
    keep = items[: max(target * int(settings.get("discovery.pool_multiplier", 3)), target)]
    for it in keep:
        st = max(it["subtypes"], key=it["subtypes"].get) if it["subtypes"] else ""
        db.insert("companies", {
            "run_id": run_id, "name": it["name"], "norm_name": it["norm_name"], "domain": it["domain"],
            "website": it["website"], "maps_url": it["maps_url"], "sub_type": st, "city": city["name"],
            "address": it["address"], "phones": it["phones"], "emails": it["emails"], "sources": it["sources"],
            "signals": {"snippets": it["snippets"][:6], "osm_count": it["osm_count"], "mentions": it["mentions"],
                        "chain_hint": it["chain_hint"]},
            "pre_score": it["pre_score"], "status": "candidate",
        })
    log(f"Discovery done: {len(items)} unique businesses found, kept top {len(keep)} for research")
    return len(keep)
