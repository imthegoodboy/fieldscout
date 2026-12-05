"""Move a finished run between installs (e.g. from your laptop to the hosted app) without its caches."""
from __future__ import annotations

from . import db

FORMAT = "fieldscout-run/1"


def export_snapshot(run_id: int) -> dict:
    run = db.get("runs", run_id)
    if not run:
        raise ValueError(f"run {run_id} not found")
    companies = db.companies_for_run(run_id)
    ids = [c["id"] for c in companies]
    contacts, messages, events = [], [], db.query("SELECT * FROM events WHERE run_id = ? ORDER BY id", (run_id,))
    for cid in ids:
        contacts += db.contacts_for(cid)
        messages += db.messages_for(cid)
    usage = db.query("SELECT * FROM usage WHERE run_id = ?", (run_id,))
    return {"format": FORMAT, "run": run, "companies": companies, "contacts": contacts, "messages": messages,
            "events": events, "usage": usage}


def import_snapshot(snap: dict) -> int:
    if snap.get("format") != FORMAT:
        raise ValueError("Not a FieldScout run snapshot")
    run = {k: v for k, v in snap["run"].items() if k != "id"}
    new_run = db.insert("runs", run)
    cmap: dict[int, int] = {}
    for c in snap["companies"]:
        old = c["id"]
        cmap[old] = db.insert("companies", {**{k: v for k, v in c.items() if k != "id"}, "run_id": new_run})
    kmap: dict[int, int] = {}
    for k in snap["contacts"]:
        kmap[k["id"]] = db.insert("contacts", {**{x: v for x, v in k.items() if x != "id"}, "company_id": cmap[k["company_id"]]})
    for m in snap["messages"]:
        db.insert("messages", {**{x: v for x, v in m.items() if x != "id"}, "company_id": cmap[m["company_id"]],
                               "contact_id": kmap.get(m.get("contact_id")) if m.get("contact_id") else None})
    for e in snap.get("events", []):
        db.insert("events", {**{x: v for x, v in e.items() if x != "id"}, "run_id": new_run,
                             "company_id": cmap.get(e.get("company_id")) if e.get("company_id") else None})
    for u in snap.get("usage", []):
        db.insert("usage", {**{x: v for x, v in u.items() if x != "id"}, "run_id": new_run})
    return new_run
