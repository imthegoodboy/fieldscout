"""Stage 3 — qualify, verify and rank.

LLM judges fit from the collected evidence (sub-scores + worker estimate + recordable tasks).
The final score is a transparent weighted formula from config/agent.yaml, mixing those judgements
with deterministic contactability and evidence scores.
"""
from __future__ import annotations

import json
from typing import Callable

from . import db, llm
from .config import settings

Log = Callable[[str], None]

QUALIFY_SYSTEM = """You qualify businesses for {org}. {one_liner}
We want businesses that will host a 1-2 day paid visit where workers wear a small head/wrist camera while doing their normal job.
What makes a good fit:
{good_fit}
Industry notes: {fit_notes}
Do not target: {exclude}
How to estimate hands-on workers: {workers_heuristic}

Judge ONLY from the evidence given. Do not use outside knowledge about the business. If evidence is thin, say so and score lower.
Return JSON:
{{
 "relevant": true/false,                 # false if it is not a real {industry} business doing hands-on work in {city}
 "disqualify_reason": "" ,               # short reason when relevant=false
 "sub_type": "short sub-type label, e.g. 'mobile repair chain', 'two-wheeler service centre'",
 "n_sites": int,                         # best estimate of sites/branches in total (1 if single)
 "sites_note": "where they are, e.g. '6 outlets across Delhi & Noida (website)'",
 "workers_estimate": int,                # approx. hands-on workers across all sites
 "workers_method": "how you estimated it, e.g. '6 outlets x ~5 technicians (heuristic)' or '120 technicians (website)'",
 "tasks": ["2-3 concrete hands-on tasks we could record at THIS business"],
 "scores": {{                            # each 0.0 - 1.0
   "hands_on_skill": 0.0,                # how skilled & hands-on the recordable work is
   "scale": 0.0,                         # recordable volume: workers x sites (1.0 = 100+ workers or 10+ sites)
   "decision_speed": 0.0                 # 1.0 owner-run / founder reachable; 0.2 large corporate with approvals
 }},
 "why": "one short sentence on why this business is (or is not) a strong target"
}}"""


def _evidence(company: dict, contacts: list[dict]) -> dict:
    s = company.get("signals") or {}
    return {
        "name": company["name"], "website": company.get("website") or "", "address": company.get("address") or "",
        "discovery_sub_type": company.get("sub_type") or "",
        "website_live": s.get("site_live"), "website_description": s.get("site_description"),
        "hands_on_services_on_site": s.get("hands_on_services"),
        "branches_on_site": s.get("branches"), "branches_quote": s.get("branches_quote"),
        "locations_on_site": s.get("locations"), "in_city_quote": s.get("in_city_quote"),
        "team_size_on_site": s.get("team_size"), "team_quote": s.get("team_quote"),
        "linkedin_company_employees": (s.get("linkedin_company") or {}).get("employees"),
        "linkedin_company_snippet": (s.get("linkedin_company") or {}).get("snippet"),
        "search_snippets": (s.get("snippets") or [])[:4],
        "branch_count_hint_from_search": s.get("chain_hint"),
        "openstreetmap_sites_with_this_name": s.get("osm_count"),
        "people": [{"name": c["name"], "title": c.get("title"), "verified": bool(c.get("verified"))} for c in contacts][:6],
    }


def contactability(company: dict, contacts: list[dict]) -> float:
    primary = next((c for c in contacts if c["role"] == "primary"), None)
    s = 0.0
    if primary:
        s += 0.4 if primary.get("verified") else 0.2
        s += 0.2 if primary.get("linkedin_url") else 0
        s += 0.1 if primary.get("email") else 0
    s += 0.2 if company.get("emails") else 0
    s += 0.1 if company.get("phones") else 0
    return min(1.0, s)


def evidence_score(company: dict) -> tuple[float, dict]:
    s = company.get("signals") or {}
    srcs = company.get("sources") or []
    kinds = {x.get("kind", "").split(":")[0] for x in srcs}
    checks = {
        "website_live": bool(s.get("site_live")),
        "name_on_website": bool(s.get("name_on_site")),
        "in_city_confirmed": bool(s.get("in_city")) or bool(company.get("address")) or "openstreetmap" in kinds,
        "independent_sources": len({x.get("url") for x in srcs}),
        "on_openstreetmap": "openstreetmap" in kinds,
        "linkedin_company_page": "linkedin_company" in kinds,
    }
    score = 0.35 * checks["website_live"] + 0.2 * checks["name_on_website"] + 0.2 * checks["in_city_confirmed"] \
        + 0.15 * min(1, checks["independent_sources"] / 3) + 0.1 * (checks["on_openstreetmap"] or checks["linkedin_company_page"])
    return round(score, 3), checks


def company_verified(company: dict, checks: dict) -> tuple[bool, str]:
    """A business is 'verified real' if its own website is live and names it, or it is a mapped place / listing
    with at least two independent sources."""
    if checks["website_live"] and checks["name_on_website"] and (company.get("signals") or {}).get("same_business", True):
        return True, "website live and shows the business name"
    if checks["on_openstreetmap"] and checks["independent_sources"] >= 1:
        return True, "mapped on OpenStreetMap" + (" + other sources" if checks["independent_sources"] > 1 else "")
    if checks["independent_sources"] >= 2 and checks["linkedin_company_page"]:
        return True, "LinkedIn company page + search listings"
    return False, "could not confirm from an independent source"


def first_channel(company: dict, contacts: list[dict]) -> str:
    primary = next((c for c in contacts if c["role"] == "primary"), None)
    order = settings.get("outreach.channel_preference", ["linkedin", "email", "phone", "walk-in"])
    have = {
        "linkedin": bool(primary and primary.get("linkedin_url") and primary.get("verified")),
        "email": bool((primary and primary.get("email")) or company.get("emails")),
        "phone": bool(company.get("phones")),
        "walk-in": bool(company.get("address")),
    }
    for ch in order:
        if have.get(ch):
            return {"linkedin": "LinkedIn", "email": "Email", "phone": "Phone / WhatsApp", "walk-in": "Walk-in"}[ch]
    return "Walk-in"


def qualify_company(company: dict, profile: dict, log: Log) -> None:
    org = settings.org
    contacts = db.contacts_for(company["id"])
    system = QUALIFY_SYSTEM.format(
        org=org.get("organisation", "us"), one_liner=org.get("one_liner", "").strip(),
        good_fit="\n".join(f"- {g}" for g in org.get("good_fit", [])), fit_notes=(profile.get("fit_notes") or "").strip(),
        exclude="; ".join(profile.get("exclude_if", [])), workers_heuristic=(profile.get("workers_heuristic") or "").strip(),
        industry=profile["name"], city=company["city"])
    try:
        q = llm.ask_json(system, json.dumps(_evidence(company, contacts), ensure_ascii=False), kind="qualify")
    except llm.LLMError as e:
        log(f"Qualification failed for {company['name']}: {e}")
        return
    ev, checks = evidence_score(company)
    verified, vnote = company_verified(company, checks)
    sc = q.get("scores") or {}
    parts = {
        "hands_on_skill": float(sc.get("hands_on_skill", 0) or 0),
        "scale": float(sc.get("scale", 0) or 0),
        "decision_speed": float(sc.get("decision_speed", 0) or 0),
        "contactability": contactability(company, contacts),
        "evidence": ev,
    }
    weights = settings.get("scoring.weights", {})
    total = round(100 * sum(float(weights.get(k, 0)) * min(1.0, max(0.0, v)) for k, v in parts.items()), 1)
    th = settings.get("scoring.priority_thresholds", {"high": 70, "medium": 50})
    priority = "High" if total >= th.get("high", 70) else "Medium" if total >= th.get("medium", 50) else "Low"
    relevant = bool(q.get("relevant", True))
    status = "qualified" if relevant else "disqualified"
    drop = q.get("disqualify_reason", "") if not relevant else ""
    if relevant and not verified and settings.get("scoring.drop_unverified_companies", True):
        status, drop = "dropped", vnote
    def _int(v):
        try:
            return int(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None
    db.update("companies", company["id"], {
        "sub_type": q.get("sub_type") or company.get("sub_type"),
        "n_sites": _int(q.get("n_sites")), "sites_note": q.get("sites_note", ""),
        "workers_est": _int(q.get("workers_estimate")), "workers_method": q.get("workers_method", ""),
        "tasks": [t for t in (q.get("tasks") or []) if isinstance(t, str)][:3], "why": q.get("why", ""),
        "scores": parts, "score": total, "priority": priority, "first_channel": first_channel(company, contacts),
        "verification": {**checks, "company_verified": verified, "note": vnote}, "verified": 1 if verified else 0,
        "status": status, "drop_reason": drop,
    })


WHY_SYSTEM = """You write the 'Why this company' column of a ranked prospect sheet.
For each business write ONE or TWO short lines saying why it beats the other businesses looked at, using only its facts
(sites, workers, type of hands-on work, who we can reach, how fast they can decide). Plain language, no hype, no new facts.
Return JSON: {"why": [{"id": <id>, "text": "..."}]}"""


def rank_and_explain(run_id: int, target: int, log: Log) -> list[dict]:
    rows = db.query("SELECT * FROM companies WHERE run_id = ? AND status IN ('qualified','ranked') ORDER BY score DESC", (run_id,))
    db.execute("UPDATE companies SET rank = NULL WHERE run_id = ?", (run_id,))
    top = rows[:target]
    for i, c in enumerate(top, start=1):
        db.update("companies", c["id"], {"rank": i, "status": "ranked"})
    pool = {"looked_at": db.query("SELECT COUNT(*) n FROM companies WHERE run_id = ?", (run_id,))[0]["n"],
            "median_score": top[len(top) // 2]["score"] if top else 0}
    for start in range(0, len(top), 20):
        chunk = top[start:start + 20]
        items = []
        for c in chunk:
            contacts = db.contacts_for(c["id"])
            p = next((x for x in contacts if x["role"] == "primary"), None)
            items.append({"id": c["id"], "rank": c["rank"] if c.get("rank") else top.index(c) + 1, "name": c["name"],
                          "type": c.get("sub_type"), "sites": c.get("sites_note") or c.get("n_sites"),
                          "workers": c.get("workers_est"), "tasks": c.get("tasks"), "contact": f"{p['name']} ({p['title']})" if p else None,
                          "score_parts": c.get("scores"), "draft_why": c.get("why")})
        try:
            d = llm.ask_json(WHY_SYSTEM, json.dumps({"pool": pool, "businesses": items}, ensure_ascii=False), kind="explain")
            for w in d.get("why", []):
                if any(w.get("id") == c["id"] for c in chunk) and w.get("text"):
                    db.update("companies", int(w["id"]), {"why": w["text"].strip()})
        except llm.LLMError as e:
            log(f"Could not write comparative 'why' lines: {e}")
    return db.companies_for_run(run_id, statuses=["ranked"])
