"""End-to-end orchestration: industry + city -> discovered -> researched -> qualified -> ranked -> messages -> export.

Each stage persists to SQLite, so a run can be resumed (`fieldscout resume <run_id>`) after a crash or stop.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from . import db, llm
from .compose import compose_for, opening_text
from .config import find_industry, resolve_city, save_industry, settings, slugify
from .discover import discover
from .qualify import qualify_company, rank_and_explain
from .research import research_company

STAGES = ["profile", "discover", "research", "qualify", "rank", "compose", "export", "done"]
_stop_flags: dict[int, threading.Event] = {}


class RunStopped(Exception):
    pass


# ---------------------------------------------------------------- industry profiles
PROFILE_SYSTEM = """You design an industry targeting profile for a business-development agent in {country}.
The client films skilled hands-on work (worker's point of view) during paid 1-2 day visits. Good targets: skilled hands-on
work with tools, real workers, many workers or many branches, an owner/manager who decides fast. Bad: desk work, simple
picking/packing, trainees, slow corporate approvals.
Return JSON with keys exactly:
{{"name": str, "slug": str, "aliases": [str], "description": str,
 "subtypes": [{{"name": str, "weight": 0..1, "keywords": [3-4 phrases people type into Google], "osm_tags": ["key=value" real OpenStreetMap tags or empty], "tasks": [3 concrete hands-on tasks]}}],  # 5-9 subtypes
 "search_queries": ["{{kw}} {{area}}", "{{kw}} {{area}} branches", "best {{kw}} in {{area}}", "{{kw}} company {{area}} founder"],
 "decision_maker_titles": [8-13 titles, most decisive first],
 "exclude_if": [4-6 short rules], "workers_heuristic": str, "fit_notes": str}}"""


def get_or_create_profile(industry: str, log: Callable[[str], None] = print, country: str = "India") -> dict:
    prof = find_industry(industry)
    if prof:
        return prof
    log(f"No profile for '{industry}' yet — drafting one with the LLM (saved to config/industries for review)")
    prof = llm.ask_json(PROFILE_SYSTEM.format(country=country), f"Industry: {industry}", kind="profile")
    prof.setdefault("name", industry)
    prof["slug"] = slugify(prof.get("slug") or industry)
    prof.setdefault("aliases", []).append(industry.lower())
    path = save_industry(prof)
    log(f"Saved new industry profile → {path.name}")
    return prof


# ---------------------------------------------------------------- run lifecycle
def create_run(industry: str, city: str, target: int) -> int:
    return db.insert("runs", {"industry": industry, "city": city, "target": target, "status": "queued", "stage": "queued", "progress": 0})


def request_stop(run_id: int) -> None:
    _stop_flags.setdefault(run_id, threading.Event()).set()


def _set(run_id: int, **kw) -> None:
    db.update("runs", run_id, kw)


def execute(run_id: int, *, export_sheets: bool | None = None, echo: Callable[[str], None] | None = None) -> dict:
    """Run (or resume) every stage for a run id. Safe to call in a background thread."""
    run = db.get("runs", run_id)
    if not run:
        raise ValueError(f"run {run_id} not found")
    stop = _stop_flags.setdefault(run_id, threading.Event())
    token = llm.current_run.set(run_id)
    t_start = time.time()

    def log(msg: str, stage: str = "", level: str = "info") -> None:
        db.log_event(run_id, msg, stage or (db.get("runs", run_id) or {}).get("stage", ""), level)
        if echo:
            try:
                echo(msg)
            except Exception:  # a console that can't print a character must never fail the run
                pass

    def check_stop() -> None:
        if stop.is_set():
            raise RunStopped()

    try:
        _set(run_id, status="running", started_at=run.get("started_at") or db.now(), error=None)
        target = int(run["target"])
        # 1. profile + city
        _set(run_id, stage="profile", progress=0.02)
        profile = get_or_create_profile(run["industry"], lambda m: log(m, "profile"))
        city = resolve_city(run["city"])
        _set(run_id, industry_slug=profile["slug"])
        log(f"Industry: {profile['name']}, City: {city['name']} ({', '.join(city['areas'])}) , Target: {target}", "profile")

        # 2. discover (skip if already done)
        existing = db.companies_for_run(run_id)
        if not existing:
            _set(run_id, stage="discover", progress=0.05)
            discover(run_id, profile, city, target, lambda m: log(m, "discover"), stop.is_set)
            check_stop()

        # 3. research (parallel)
        _set(run_id, stage="research", progress=0.3)
        cands = db.query("SELECT * FROM companies WHERE run_id = ? AND status = 'candidate' ORDER BY pre_score DESC", (run_id,))
        max_n = int(settings.get("enrich.max_companies", 110))
        done_n = len(db.query("SELECT id FROM companies WHERE run_id = ? AND status != 'candidate'", (run_id,)))
        cands = cands[: max(0, max_n - done_n)]
        log(f"Researching {len(cands)} businesses (website, branches, people, contacts)", "research")
        workers = int(settings.get("enrich.parallel_workers", 3))
        finished = 0

        def _research(c: dict) -> None:
            if stop.is_set():
                return
            tok = llm.current_run.set(run_id)
            try:
                research_company(c, profile, lambda m: log(m, "research"))
            except Exception as e:  # keep going on a single failure
                db.update("companies", c["id"], {"status": "dropped", "drop_reason": f"research error: {e}"[:300]})
                log(f"Research failed for {c['name']}: {e}", "research", "warn")
            finally:
                llm.current_run.reset(tok)

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(_research, c): c for c in cands}
            for f in as_completed(futs):
                finished += 1
                c = futs[f]
                if finished % 5 == 0 or finished == len(cands):
                    log(f"Researched {finished}/{len(cands)}, latest: {c['name']}", "research")
                _set(run_id, progress=round(0.3 + 0.35 * finished / max(1, len(cands)), 3))
        check_stop()

        # 4. qualify + verify
        _set(run_id, stage="qualify", progress=0.65)
        enriched = db.query("SELECT * FROM companies WHERE run_id = ? AND status = 'enriched'", (run_id,))
        log(f"Qualifying and verifying {len(enriched)} businesses", "qualify")
        for i, c in enumerate(enriched, 1):
            check_stop()
            qualify_company(c, profile, lambda m: log(m, "qualify"))
            if i % 10 == 0 or i == len(enriched):
                log(f"Qualified {i}/{len(enriched)}", "qualify")
                _set(run_id, progress=round(0.65 + 0.15 * i / max(1, len(enriched)), 3))

        # 5. rank
        _set(run_id, stage="rank", progress=0.8)
        ranked = rank_and_explain(run_id, target, lambda m: log(m, "rank"))
        counts = {r["status"]: r["n"] for r in db.query("SELECT status, COUNT(*) n FROM companies WHERE run_id = ? GROUP BY status", (run_id,))}
        log(f"Ranked {len(ranked)} businesses, status counts: {counts}", "rank")
        if len(ranked) < target:
            log(f"Only {len(ranked)} verified businesses met the bar (target {target}). Raise discovery.max_search_queries "
                f"or enrich.max_companies in config/agent.yaml for a bigger pool.", "rank", "warn")

        # 6. compose
        _set(run_id, stage="compose", progress=0.85)
        settings.reload()  # pick up sender details edited in .env while the run was going
        for i, c in enumerate(ranked, 1):
            check_stop()
            if not any(m for m in db.messages_for(c["id"]) if m["status"] != "draft"):
                compose_for(c, lambda m: log(m, "compose"))
            if i % 10 == 0 or i == len(ranked):
                log(f"Wrote outreach for {i}/{len(ranked)}", "compose")
                _set(run_id, progress=round(0.85 + 0.1 * i / max(1, len(ranked)), 3))

        # 7. export
        _set(run_id, stage="export", progress=0.96)
        sheets = export_sheets if export_sheets is not None else bool(settings.health().get("google_sheets"))
        exp = export_run(run_id, sheets=sheets)
        log(f"Exported: {exp.get('xlsx')}" + (f", Google Sheet: {exp['sheet_url']}" if exp.get("sheet_url") else "")
            + (f", Sheet error: {exp['sheet_error']}" if exp.get("sheet_error") else ""), "export")

        stats = run_stats(run_id)
        stats["duration_minutes"] = round((time.time() - t_start) / 60, 1)
        stats["export"] = exp
        _set(run_id, status="done", stage="done", progress=1.0, finished_at=db.now(), stats=stats)
        log(f"Run complete in {stats['duration_minutes']} min, LLM cost ~ ${stats['usage']['cost_usd']}", "done")
        return stats
    except RunStopped:
        _set(run_id, status="stopped", finished_at=db.now())
        log("Run stopped by user (resume any time)", level="warn")
        return run_stats(run_id)
    except Exception as e:
        _set(run_id, status="failed", error=str(e)[:1000], finished_at=db.now())
        log(f"Run failed: {e}", level="error")
        raise
    finally:
        llm.current_run.reset(token)
        _stop_flags.pop(run_id, None)


def refresh_contacts(run_id: int, log: Callable[[str], None] = print) -> dict:
    """Retry decision-maker search for ranked businesses without a main contact, then re-score, re-rank and
    rewrite messages whose greeting changed. Useful after a run that hit search-engine rate limits."""
    from .qualify import contactability, first_channel
    from .research import retry_contacts

    run = db.get("runs", run_id)
    profile = get_or_create_profile(run["industry"], log)
    token = llm.current_run.set(run_id)
    weights = settings.get("scoring.weights", {})
    th = settings.get("scoring.priority_thresholds", {"high": 70, "medium": 50})
    stats = {"checked": 0, "found": 0}
    from .research import can_decide

    def needs_retry(c: dict) -> bool:
        p = next((k for k in db.contacts_for(c["id"]) if k["role"] == "primary"), None)
        return p is None or can_decide(p.get("title") or "", profile) is False

    pool = db.companies_for_run(run_id, statuses=["ranked", "qualified"])
    todo = [c for c in pool if needs_retry(c)]
    before = {c["id"]: next((k["name"] for k in db.contacts_for(c["id"]) if k["role"] == "primary"), None) for c in todo}
    log(f"Retrying decision-maker search for {len(todo)} of {len(pool)} businesses")

    def _one(c: dict) -> None:
        tok = llm.current_run.set(run_id)
        try:
            retry_contacts(c, profile, log)
        except Exception as e:
            log(f"{c['name']}: retry failed ({e})")
        finally:
            llm.current_run.reset(tok)

    try:
        with ThreadPoolExecutor(max_workers=int(settings.get("enrich.parallel_workers", 5))) as ex:
            list(ex.map(_one, todo))
        for c in pool:  # re-score everyone (contactability may have changed)
            stats["checked"] += 1
            contacts = db.contacts_for(c["id"])
            after = next((k["name"] for k in contacts if k["role"] == "primary"), None)
            parts = dict(c.get("scores") or {})
            parts["contactability"] = contactability(c, contacts)
            total = round(100 * sum(float(weights.get(k, 0)) * min(1.0, max(0.0, v)) for k, v in parts.items()), 1)
            prio = "High" if total >= th.get("high", 70) else "Medium" if total >= th.get("medium", 50) else "Low"
            db.update("companies", c["id"], {"scores": parts, "score": total, "priority": prio,
                                             "first_channel": first_channel(c, contacts)})
            if c["id"] in before and after != before[c["id"]]:
                if after and not before[c["id"]]:
                    stats["found"] += 1
                log(f"{c['name']}: contact {before[c['id']] or 'none'} -> {after or 'none'}")
                if c["status"] == "ranked" and c.get("outreach_status") == "not_started":
                    compose_for(db.get("companies", c["id"]), log)
        rank_and_explain(run_id, int(run["target"]), log)
        for c in db.companies_for_run(run_id, statuses=["ranked"]):  # newly ranked rows need messages too
            if not db.messages_for(c["id"]):
                compose_for(c, log)
    finally:
        llm.current_run.reset(token)
    log(f"Contacts refreshed: {stats}")
    return stats


def start_in_background(run_id: int) -> threading.Thread:
    def _go():
        try:
            execute(run_id)
        except Exception:
            pass  # already recorded on the run
    t = threading.Thread(target=_go, name=f"run-{run_id}", daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------- reporting
def run_stats(run_id: int) -> dict:
    by_status = {r["status"]: r["n"] for r in db.query("SELECT status, COUNT(*) n FROM companies WHERE run_id = ? GROUP BY status", (run_id,))}
    ranked = db.companies_for_run(run_id, statuses=["ranked"])
    prio = {p: sum(1 for c in ranked if c.get("priority") == p) for p in ("High", "Medium", "Low")}
    with_contact = sum(1 for c in ranked if any(x["role"] == "primary" for x in db.contacts_for(c["id"])))
    verified_contact = sum(1 for c in ranked if any(x["role"] == "primary" and x["verified"] for x in db.contacts_for(c["id"])))
    return {"companies_looked_at": sum(by_status.values()), "by_status": by_status, "ranked": len(ranked), "priority": prio,
            "with_named_contact": with_contact, "with_verified_contact": verified_contact, "usage": db.usage_for_run(run_id)}


def _fmt_contact(c: dict | None) -> str:
    if not c:
        return ""
    from .research import can_decide

    s = c["name"] + (f" — {c['title']}" if c.get("title") else "")
    if can_decide(c.get("title") or "", {}) is None:
        s += " (role not stated in source)"
    if not c.get("verified"):
        s += " (unverified)"
    return s


def build_rows(run_id: int) -> list[dict]:
    rows = []
    for c in db.companies_for_run(run_id, statuses=["ranked"]):
        contacts = db.contacts_for(c["id"])
        p = next((x for x in contacts if x["role"] == "primary"), None)
        b = next((x for x in contacts if x["role"] == "backup"), None)
        srcs = c.get("sources") or []
        src_lines = []
        if p and p.get("source_url"):
            src_lines.append(f"Contact: {p['source_url']}")
        for s in srcs[:4]:
            src_lines.append(f"{s.get('kind','').split(':')[0].replace('_',' ').title()}: {s['url']}")
        sites = c.get("sites_note") or (f"{c['n_sites']} site(s)" if c.get("n_sites") else "")
        v = c.get("verification") or {}
        vtext = "; ".join(x for x in [
            "Company: " + ("verified — " if v.get("company_verified") else "UNVERIFIED — ") + v.get("note", ""),
            ("Contact: " + (p.get("verification_note") or "")) if p else "Contact: none found (left blank rather than guessed)",
        ] if x)
        rows.append({
            "Rank": c["rank"],
            "Company name + website": {"text": c["name"], "url": c.get("website") or c.get("maps_url") or (srcs[0]["url"] if srcs else "")},
            "Type of business": c.get("sub_type") or "",
            "City and number of sites": f"{c.get('city','')} — {sites}".strip(" —"),
            "Approx. hands-on workers": f"~{c['workers_est']} ({c.get('workers_method','')})" if c.get("workers_est") else c.get("workers_method", ""),
            "Hands-on work we could record": "; ".join(c.get("tasks") or []),
            "Why this company": c.get("why") or "",
            "Person to contact": _fmt_contact(p),
            "Backup contact": _fmt_contact(b),
            "Source": "\n".join(src_lines),
            "First channel": c.get("first_channel") or "",
            "Opening email / DM": opening_text(c["id"]),
            "Priority": c.get("priority") or "",
            "Checked by you": "Yes" if c.get("checked_by_human") else "No",
            "Edited by hand": c.get("edited_by_hand") or "No",
            "Score": c.get("score"),
            "Contact email": (p or {}).get("email") or "; ".join((c.get("emails") or [])[:2]),
            "Contact phone": "; ".join((c.get("phones") or [])[:2]),
            "Contact LinkedIn": (p or {}).get("linkedin_url") or "",
            "Agent verification": vtext,
        })
    return rows


def export_run(run_id: int, sheets: bool = False) -> dict:
    from .export import export_all

    run = db.get("runs", run_id)
    rows = build_rows(run_id)
    stats = run_stats(run_id)
    title = settings.get("export.sheet_title", "FieldScout - {industry} - {city}").format(industry=run["industry"], city=run["city"])
    summary = {"Industry": run["industry"], "City": run["city"], "Run id": run_id, "Rows": len(rows),
               "Businesses looked at": stats["companies_looked_at"], "With named contact": stats["with_named_contact"],
               "With verified contact": stats["with_verified_contact"], "High / Medium / Low":
               f"{stats['priority']['High']} / {stats['priority']['Medium']} / {stats['priority']['Low']}",
               "LLM calls": stats["usage"]["calls"], "LLM cost (USD)": stats["usage"]["cost_usd"],
               "Generated": db.now(), "Tool": "FieldScout (github.com/imthegoodboy/fieldscout)"}
    base = f"run{run_id}_{slugify(run['industry'])}_{slugify(run['city'])}"
    return export_all(rows, base, title, summary=summary, sheets=sheets)
