"""FieldScout web app (FastAPI). Run with `fieldscout web`."""
from __future__ import annotations

import hashlib
import hmac
import threading
from pathlib import Path

from fastapi import Body, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .. import db
from ..config import list_industries, settings
from ..pipeline import STAGES, create_run, export_run, request_stop, run_stats, start_in_background

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="FieldScout", docs_url="/api/docs")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


_snapshots_lock = threading.Lock()
_snapshots_checked = False


def ensure_snapshots() -> None:
    """Showcase deployments ship finished runs as JSON snapshots; load them into an empty database once.
    Done lazily on the first request because serverless hosts may skip ASGI startup events."""
    global _snapshots_checked
    if _snapshots_checked:
        return
    with _snapshots_lock:
        if _snapshots_checked:
            return
        folder = settings.path(settings.env("FIELDSCOUT_SNAPSHOT_DIR") or "snapshots")
        if folder.exists() and not db.query("SELECT id FROM runs LIMIT 1"):
            import json

            from ..snapshot import import_snapshot

            for f in sorted(folder.glob("*.json")):
                import_snapshot(json.loads(f.read_text(encoding="utf-8")))
        _snapshots_checked = True
_jobs_lock = threading.Lock()
_jobs: dict[str, dict] = {}


# ------------------------------------------------------------------ access control
# Local use: no passwords set -> open. Hosted use: APP_PASSWORD = full access, VIEW_PASSWORD = read-only.
COOKIE = "fieldscout_session"


def _secret() -> bytes:
    base = (settings.env("APP_PASSWORD") or "") + "|" + (settings.env("VIEW_PASSWORD") or "")
    return hashlib.sha256(("fieldscout:" + base).encode()).digest()


def _token(role: str) -> str:
    return role + "." + hmac.new(_secret(), role.encode(), hashlib.sha256).hexdigest()


def _role(request: Request) -> str | None:
    if not settings.env("APP_PASSWORD") and not settings.env("VIEW_PASSWORD"):
        return "admin"
    tok = request.cookies.get(COOKIE, "")
    for role in ("admin", "viewer"):
        if hmac.compare_digest(tok, _token(role)):
            return role
    return None


@app.middleware("http")
async def access_control(request: Request, call_next):
    path = request.url.path
    if path.startswith("/static") or path in ("/login", "/healthz", "/about", "/api/public/summary"):
        if path == "/api/public/summary":
            ensure_snapshots()
        return await call_next(request)
    ensure_snapshots()
    role = _role(request)
    if role is None:
        if path.startswith("/api"):
            return JSONResponse({"detail": "Sign in first."}, status_code=401)
        return RedirectResponse("/about" if path == "/" else "/login")
    if settings.readonly and request.method not in ("GET", "HEAD"):
        return JSONResponse({"detail": "This hosted copy is a read-only showcase. Runs and outreach are done by the "
                                       "FieldScout agent on the operator's computer."}, status_code=403)
    if role == "viewer" and request.method not in ("GET", "HEAD"):
        return JSONResponse({"detail": "This is a read-only login. Sign in with the admin password to make changes."}, status_code=403)
    request.state.role = role
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse)
def login_page(error: str = "") -> str:
    html = (STATIC / "login.html").read_text(encoding="utf-8")
    return html.replace("{{error}}", "Wrong password. Try again." if error else "")


@app.post("/login")
def login(password: str = Form(...)):
    for role, key in (("admin", "APP_PASSWORD"), ("viewer", "VIEW_PASSWORD")):
        expected = settings.env(key)
        if expected and hmac.compare_digest(password.encode(), expected.encode()):
            resp = RedirectResponse("/", status_code=303)
            resp.set_cookie(COOKIE, _token(role), httponly=True, samesite="lax", max_age=14 * 86400,
                            secure=bool(settings.env("SECURE_COOKIES")))
            return resp
    return RedirectResponse("/login?error=1", status_code=303)


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login" if (settings.env("APP_PASSWORD") or settings.env("VIEW_PASSWORD")) else "/")
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/about", response_class=HTMLResponse)
def about() -> str:
    """Public landing page (no data beyond aggregate numbers)."""
    return (STATIC / "landing.html").read_text(encoding="utf-8")


def _wall_minutes(run: dict) -> float | None:
    """Start-to-finish wall-clock time of a run (includes any pauses/resumes)."""
    from datetime import datetime

    try:
        return round((datetime.fromisoformat(run["finished_at"]) - datetime.fromisoformat(run["started_at"])).total_seconds() / 60, 1)
    except (TypeError, ValueError, KeyError):
        return None


@app.get("/api/public/summary")
def public_summary() -> dict:
    """Aggregate numbers of the latest finished run, for the landing page. No names or contact details."""
    runs = db.query("SELECT * FROM runs WHERE status = 'done' ORDER BY id DESC LIMIT 1")
    org = settings.org.get("organisation", "")
    if not runs:
        return {"organisation": org, "run": None, "auth": bool(settings.env("APP_PASSWORD") or settings.env("VIEW_PASSWORD"))}
    r = runs[0]
    st = run_stats(r["id"])
    stats = r.get("stats") or {}
    msgs = db.query("""SELECT COUNT(*) n FROM messages m JOIN companies c ON c.id = m.company_id WHERE c.run_id = ?""", (r["id"],))[0]["n"]
    types = db.query("""SELECT sub_type, COUNT(*) n FROM companies WHERE run_id = ? AND status = 'ranked'
                        GROUP BY sub_type ORDER BY n DESC LIMIT 6""", (r["id"],))
    return {
        "organisation": org, "auth": bool(settings.env("APP_PASSWORD") or settings.env("VIEW_PASSWORD")),
        "run": {"industry": r["industry"], "city": r["city"], "target": r["target"],
                "looked_at": st["companies_looked_at"], "researched": sum(v for k, v in st["by_status"].items() if k != "candidate"),
                "rejected": st["by_status"].get("dropped", 0) + st["by_status"].get("disqualified", 0),
                "ranked": st["ranked"], "priority": st["priority"], "with_contact": st["with_named_contact"],
                "with_verified_contact": st["with_verified_contact"], "messages": msgs,
                "minutes": _wall_minutes(r) or stats.get("duration_minutes"), "cost_usd": st["usage"]["cost_usd"],
                "llm_calls": st["usage"]["calls"],
                "types": [{"name": t["sub_type"], "n": t["n"]} for t in types if t["sub_type"]]},
    }


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


# ------------------------------------------------------------------ meta
@app.get("/api/meta")
def meta(request: Request) -> dict:
    settings.reload()
    return {
        "role": "viewer" if settings.readonly else getattr(request.state, "role", "admin"),
        "readonly": settings.readonly,
        "auth": bool(settings.env("APP_PASSWORD") or settings.env("VIEW_PASSWORD")),
        "industries": list_industries(),
        "cities": list((settings.cities or {}).keys()),
        "health": settings.health(),
        "test_mode": settings.test_mode,
        "test_email": settings.env("TEST_EMAIL") or "",
        "test_linkedin": settings.env("TEST_LINKEDIN_URL") or "",
        "default_target": int(settings.get("export.rows", 50)),
        "stages": STAGES,
        "organisation": settings.org.get("organisation", ""),
        "sequence": settings.get("outreach.sequence", []),
    }


# ------------------------------------------------------------------ runs
@app.get("/api/runs")
def list_runs() -> list[dict]:
    return db.query("SELECT id, industry, city, target, status, stage, progress, created_at, finished_at FROM runs ORDER BY id DESC LIMIT 50")


@app.post("/api/runs")
def new_run(payload: dict = Body(...)) -> dict:
    industry = (payload.get("industry") or "").strip()
    city = (payload.get("city") or "").strip()
    if not industry or not city:
        raise HTTPException(400, "Choose an industry and type a city.")
    if not settings.env("MISTRAL_API_KEY"):
        raise HTTPException(400, "MISTRAL_API_KEY is missing. Add it to .env and reload.")
    target = max(5, min(500, int(payload.get("target") or settings.get("export.rows", 50))))
    rid = create_run(industry, city, target)
    start_in_background(rid)
    return {"id": rid}


def _run_or_404(run_id: int) -> dict:
    r = db.get("runs", run_id)
    if not r:
        raise HTTPException(404, f"Run {run_id} not found")
    return r


@app.get("/api/runs/{run_id}")
def get_run(run_id: int) -> dict:
    r = _run_or_404(run_id)
    counts = {x["status"]: x["n"] for x in db.query("SELECT status, COUNT(*) n FROM companies WHERE run_id = ? GROUP BY status", (run_id,))}
    contacts = db.query("""SELECT COUNT(DISTINCT c.id) n FROM contacts k JOIN companies c ON c.id = k.company_id
                           WHERE c.run_id = ? AND k.role = 'primary'""", (run_id,))[0]["n"]
    msgs = db.query("""SELECT m.status, COUNT(*) n FROM messages m JOIN companies c ON c.id = m.company_id
                       WHERE c.run_id = ? GROUP BY m.status""", (run_id,))
    r["counts"] = {
        "found": sum(counts.values()),
        "researched": sum(v for k, v in counts.items() if k != "candidate"),
        "qualified": counts.get("qualified", 0) + counts.get("ranked", 0),
        "dropped": counts.get("dropped", 0) + counts.get("disqualified", 0),
        "ranked": counts.get("ranked", 0),
        "contacts": contacts,
        "messages": {m["status"]: m["n"] for m in msgs},
    }
    r["usage"] = db.usage_for_run(run_id)
    return r


@app.post("/api/runs/{run_id}/stop")
def stop_run(run_id: int) -> dict:
    _run_or_404(run_id)
    request_stop(run_id)
    return {"ok": True}


@app.post("/api/runs/{run_id}/resume")
def resume_run(run_id: int) -> dict:
    r = _run_or_404(run_id)
    if r["status"] == "running":
        raise HTTPException(409, "This run is already running.")
    start_in_background(run_id)
    return {"ok": True}


@app.get("/api/runs/{run_id}/events")
def run_events(run_id: int, after: int = 0) -> list[dict]:
    return db.events_since(run_id, after)


@app.get("/api/runs/{run_id}/companies")
def run_companies(run_id: int, view: str = "ranked") -> list[dict]:
    statuses = {"ranked": ["ranked"], "dropped": ["dropped", "disqualified"], "all": None}.get(view, ["ranked"])
    out = []
    for c in db.companies_for_run(run_id, statuses=statuses):
        contacts = db.contacts_for(c["id"])
        p = next((x for x in contacts if x["role"] == "primary"), None)
        msgs = db.messages_for(c["id"])
        out.append({
            "id": c["id"], "rank": c["rank"], "name": c["name"], "website": c["website"], "maps_url": c["maps_url"],
            "sub_type": c["sub_type"], "city": c["city"], "n_sites": c["n_sites"], "sites_note": c["sites_note"],
            "workers_est": c["workers_est"], "priority": c["priority"], "score": c["score"], "status": c["status"],
            "first_channel": c["first_channel"], "verified": bool(c["verified"]), "drop_reason": c["drop_reason"],
            "checked_by_human": bool(c["checked_by_human"]), "edited_by_hand": c["edited_by_hand"],
            "outreach_status": c["outreach_status"], "pre_score": c["pre_score"],
            "contact": {"name": p["name"], "title": p["title"], "verified": bool(p["verified"]),
                        "linkedin_url": p["linkedin_url"]} if p else None,
            "sent": sum(1 for m in msgs if m["status"] == "sent"),
        })
    return out


@app.post("/api/runs/{run_id}/export")
def export(run_id: int, payload: dict = Body(default={})) -> dict:
    _run_or_404(run_id)
    return export_run(run_id, sheets=bool(payload.get("sheets")))


@app.get("/api/runs/{run_id}/download/{fmt}")
def download(run_id: int, fmt: str):
    if fmt not in ("csv", "xlsx"):
        raise HTTPException(400, "Format must be csv or xlsx")
    res = export_run(run_id, sheets=False)
    path = Path(res[fmt])
    return FileResponse(path, filename=path.name)


# ------------------------------------------------------------------ companies & messages
@app.get("/api/companies/{company_id}")
def company(company_id: int) -> dict:
    c = db.get("companies", company_id)
    if not c:
        raise HTTPException(404, "Business not found")
    c["contacts"] = db.contacts_for(company_id)
    c["messages"] = db.messages_for(company_id)
    return c


@app.patch("/api/companies/{company_id}")
def patch_company(company_id: int, payload: dict = Body(...)) -> dict:
    c = db.get("companies", company_id)
    if not c:
        raise HTTPException(404, "Business not found")
    upd: dict = {}
    if "checked_by_human" in payload:
        upd["checked_by_human"] = 1 if payload["checked_by_human"] else 0
    editable = {"name", "website", "sub_type", "sites_note", "workers_est", "why", "priority"}
    changed = [k for k in editable if k in payload and payload[k] != c.get(k)]
    for k in changed:
        upd[k] = payload[k]
    if changed:
        upd["edited_by_hand"] = _edit_note(c, "changed " + ", ".join(changed))
    db.update("companies", company_id, upd)
    return company(company_id)


def _edit_note(c: dict, what: str) -> str:
    prev = c.get("edited_by_hand") or ""
    prev = "" if prev in ("", "No") else prev.removeprefix("Yes: ")
    parts = [p for p in prev.split("; ") if p] + [what]
    return "Yes: " + "; ".join(dict.fromkeys(parts))


@app.patch("/api/messages/{message_id}")
def patch_message(message_id: int, payload: dict = Body(...)) -> dict:
    m = db.get("messages", message_id)
    if not m:
        raise HTTPException(404, "Message not found")
    if m["status"] == "sent":
        raise HTTPException(409, "This message was already sent.")
    upd = {k: payload[k] for k in ("subject", "body") if k in payload and payload[k] != m.get(k)}
    if upd:
        db.update("messages", message_id, upd)
        c = db.get("companies", m["company_id"])
        db.update("companies", c["id"], {"edited_by_hand": _edit_note(c, f"edited {m['channel']} {m['kind'].replace('_', ' ')}")})
    return db.get("messages", message_id)


# ------------------------------------------------------------------ outreach
def _job(name: str, fn, run_id: int | None) -> dict:
    with _jobs_lock:
        if _jobs.get(name, {}).get("running"):
            raise HTTPException(409, "That outreach job is already running.")
        _jobs[name] = {"running": True}

    def _go():
        try:
            fn(lambda m: db.log_event(run_id, m, "outreach"))
        except Exception as e:
            db.log_event(run_id, f"Outreach error: {e}", "outreach", "error")
        finally:
            with _jobs_lock:
                _jobs[name] = {"running": False}

    threading.Thread(target=_go, daemon=True, name=name).start()
    return {"ok": True, "started": name}


@app.post("/api/companies/{company_id}/outreach")
def company_outreach(company_id: int, payload: dict = Body(default={})) -> dict:
    from ..outreach.sequencer import run_due, start_sequence

    c = db.get("companies", company_id)
    if not c:
        raise HTTPException(404, "Business not found")
    channels = payload.get("channels") or ["email", "linkedin"]

    def fn(log):
        start_sequence([company_id], log)
        run_due(log, company_ids=[company_id], channels=channels, ignore_schedule=True)

    return _job(f"outreach-{company_id}", fn, c["run_id"])


@app.post("/api/runs/{run_id}/outreach")
def run_outreach(run_id: int, payload: dict = Body(default={})) -> dict:
    from ..outreach.sequencer import run_due, start_sequence

    _run_or_404(run_id)
    top = int(payload.get("top") or 5)
    channels = payload.get("channels") or ["email", "linkedin"]
    only = payload.get("priority")
    rows = [r for r in db.companies_for_run(run_id, statuses=["ranked"]) if not only or r.get("priority") == only][:top]
    ids = [r["id"] for r in rows]

    def fn(log):
        start_sequence(ids, log)
        run_due(log, company_ids=ids, channels=channels, ignore_schedule=True)

    return _job(f"outreach-run-{run_id}", fn, run_id)


@app.post("/api/followups")
def followups(payload: dict = Body(default={})) -> dict:
    from ..outreach.sequencer import tick

    return _job("followups", lambda log: tick(log), payload.get("run_id"))


@app.post("/api/companies/{company_id}/mark")
def mark(company_id: int, payload: dict = Body(...)) -> dict:
    from ..outreach.sequencer import stop_sequence

    status = payload.get("status")
    if status not in ("replied", "opted_out", "paused", "bounced"):
        raise HTTPException(400, "status must be replied, opted_out, paused or bounced")
    stop_sequence(company_id, status, "marked by hand")
    return company(company_id)


@app.get("/api/outreach")
def outreach_board(run_id: int) -> list[dict]:
    return db.query("""SELECT m.id, m.company_id, c.name company, c.rank, c.outreach_status, m.channel, m.step, m.kind, m.subject,
                              m.status, m.intended_to, m.sent_to, m.scheduled_for, m.sent_at, m.error, m.test_mode, m.evidence
                       FROM messages m JOIN companies c ON c.id = m.company_id
                       WHERE c.run_id = ? AND (m.status != 'draft' OR c.outreach_status != 'not_started')
                       ORDER BY c.rank, m.step, m.channel""", (run_id,))


@app.get("/api/evidence")
def evidence(path: str):
    """Serve a LinkedIn screenshot taken as proof of sending (only from the screenshots folder)."""
    base = settings.path(settings.linkedin.get("screenshots_dir", "data/linkedin_shots")).resolve()
    p = Path(path).resolve()
    if base not in p.parents or not p.exists():
        raise HTTPException(404, "Screenshot not found")
    return FileResponse(p)


@app.post("/api/import")
def import_run(payload: dict = Body(...)) -> dict:
    """Load a run exported with `fieldscout publish-run` (admin only)."""
    from ..snapshot import import_snapshot

    try:
        return {"id": import_snapshot(payload)}
    except (ValueError, KeyError) as e:
        raise HTTPException(400, f"Could not import: {e}")


@app.get("/api/runs/{run_id}/stats")
def stats(run_id: int) -> dict:
    _run_or_404(run_id)
    return run_stats(run_id)
