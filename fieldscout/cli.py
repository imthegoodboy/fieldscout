"""FieldScout command line.  `fieldscout --help`"""
from __future__ import annotations

import json
import sys

import typer
from rich.console import Console
from rich.table import Table

from . import db
from .config import list_industries, settings

app = typer.Typer(add_completion=False, no_args_is_help=True, help="FieldScout — AI business-development agent.")
console = Console()

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


def _echo(msg: str) -> None:
    console.print(f"[dim]›[/dim] {msg}")


# ------------------------------------------------------------------ research
@app.command()
def run(industry: str = typer.Argument(..., help='e.g. "Repair and Servicing" (any industry; unknown ones get an auto-drafted profile)'),
        city: str = typer.Argument(..., help='e.g. "Delhi NCR", "Hyderabad"'),
        target: int = typer.Option(None, "--target", "-n", help="How many ranked businesses to return (default from config)"),
        sheets: bool = typer.Option(None, "--sheets/--no-sheets", help="Also write to Google Sheets (default: if a service account is configured)")):
    """Find, verify, rank and write outreach for businesses in an industry + city."""
    from .pipeline import create_run, execute

    target = target or int(settings.get("export.rows", 50))
    rid = create_run(industry, city, target)
    console.rule(f"[bold]Run #{rid}[/bold] · {industry} · {city} · top {target}")
    stats = execute(rid, export_sheets=sheets, echo=_echo)
    _print_stats(stats)
    console.print(f"\nNext: [bold]fieldscout show {rid}[/bold]  [bold]fieldscout outreach {rid} --top 5[/bold]  [bold]fieldscout web[/bold]")


@app.command()
def resume(run_id: int, sheets: bool = typer.Option(None, "--sheets/--no-sheets")):
    """Continue a stopped or failed run from where it left off."""
    from .pipeline import execute

    _print_stats(execute(run_id, export_sheets=sheets, echo=_echo))


def _print_stats(stats: dict) -> None:
    t = Table(title="Run summary", show_header=False)
    for k, v in stats.items():
        t.add_row(k, json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v))
    console.print(t)


@app.command()
def contacts(run_id: int):
    """Retry finding decision-makers for ranked businesses without one (e.g. after search rate limits)."""
    from .pipeline import refresh_contacts

    console.print(refresh_contacts(run_id, _echo))


@app.command()
def runs():
    """List runs."""
    t = Table("id", "industry", "city", "target", "status", "stage", "created")
    for r in db.query("SELECT * FROM runs ORDER BY id DESC LIMIT 30"):
        t.add_row(str(r["id"]), r["industry"], r["city"], str(r["target"]), r["status"], r["stage"] or "", r["created_at"] or "")
    console.print(t)


@app.command()
def show(run_id: int, limit: int = typer.Option(50, "--limit", "-l")):
    """Show the ranked list for a run."""
    t = Table("#", "company", "type", "sites/workers", "contact", "channel", "prio", "score", show_lines=False)
    for c in db.companies_for_run(run_id, statuses=["ranked"])[:limit]:
        p = next((x for x in db.contacts_for(c["id"]) if x["role"] == "primary"), None)
        t.add_row(str(c["rank"]), c["name"][:34], (c.get("sub_type") or "")[:26],
                  f"{c.get('n_sites') or '?'} / ~{c.get('workers_est') or '?'}",
                  (f"{p['name']} ({(p.get('title') or '')[:18]})" + ("" if p["verified"] else " ?")) if p else "—",
                  c.get("first_channel") or "", c.get("priority") or "", f"{c.get('score') or 0:.0f}")
    console.print(t)


@app.command()
def export(run_id: int, sheets: bool = typer.Option(False, "--sheets", help="Also write the Google Sheet")):
    """Write CSV + XLSX (and optionally Google Sheets) for a run."""
    from .pipeline import export_run

    console.print(export_run(run_id, sheets=sheets))


@app.command()
def industries():
    """List configured industry profiles."""
    for i in list_industries():
        console.print(f"[bold]{i['name']}[/bold] ({i['file']}): {', '.join(i['subtypes'])}")


@app.command()
def profile(industry: str):
    """Show (or draft with the LLM) the targeting profile for an industry."""
    from .pipeline import get_or_create_profile

    console.print_json(json.dumps(get_or_create_profile(industry, _echo), ensure_ascii=False))


# ------------------------------------------------------------------ outreach
@app.command()
def outreach(run_id: int,
             top: int = typer.Option(5, "--top", help="Start the sequence for the top N ranked businesses"),
             priority: str = typer.Option(None, "--priority", help="Only High / Medium / Low"),
             channels: str = typer.Option("email,linkedin", "--channels", help="Comma list: email,linkedin"),
             send_now: bool = typer.Option(True, "--send-now/--schedule-only", help="Send step 1 immediately")):
    """Start the outreach sequence (email + LinkedIn + follow-ups) for top businesses of a run."""
    from .outreach.sequencer import run_due, start_sequence

    _mode_banner()
    rows = db.companies_for_run(run_id, statuses=["ranked"])
    if priority:
        rows = [r for r in rows if (r.get("priority") or "").lower() == priority.lower()]
    ids = [r["id"] for r in rows[:top]]
    start_sequence(ids, _echo)
    if send_now:
        console.print(run_due(_echo, company_ids=ids, channels=[c.strip() for c in channels.split(",") if c.strip()],
                              ignore_schedule=True))


@app.command()
def followup():
    """Check replies and send any follow-ups that are due. Schedule this daily."""
    from .outreach.sequencer import tick

    _mode_banner()
    console.print(tick(_echo))


@app.command()
def mark(company_id: int, status: str = typer.Argument(..., help="replied | opted_out | paused | checked")):
    """Manually mark a business (e.g. they replied on WhatsApp) — stops its follow-ups."""
    from .outreach.sequencer import stop_sequence

    if status == "checked":
        db.update("companies", company_id, {"checked_by_human": 1})
    else:
        stop_sequence(company_id, status, "marked by hand")
    console.print(f"Company {company_id} → {status}")


@app.command("test-send")
def test_send(email: bool = typer.Option(True, "--email/--no-email"), linkedin: bool = typer.Option(False, "--linkedin/--no-linkedin")):
    """Send one test email to TEST_EMAIL and/or one LinkedIn message to TEST_LINKEDIN_URL."""
    org = settings.org.get("organisation", "FieldScout")
    if email:
        from .outreach.email import get_email_provider

        to = settings.env("TEST_EMAIL")
        if not to:
            raise typer.BadParameter("Set TEST_EMAIL in .env")
        r = get_email_provider().send(to, f"FieldScout test from {org}", "This is a FieldScout test email. If you can read this, email sending works.")
        console.print({"email": r})
    if linkedin:
        from .outreach.linkedin import LinkedInClient

        url = settings.env("TEST_LINKEDIN_URL")
        if not url:
            raise typer.BadParameter("Set TEST_LINKEDIN_URL in .env")
        with LinkedInClient() as li:
            console.print({"linkedin": li.send(url, "Hi! This is a FieldScout test message.").to_dict()})


@app.command("connect-gmail")
def connect_gmail():
    """Connect your Gmail to Composio (opens a browser for Google sign-in)."""
    from .outreach.email import connect_gmail as _connect

    acct = _connect()
    console.print(f"[green]Connected.[/green] Connected account id: {acct}  (optional: put it in COMPOSIO_GMAIL_ACCOUNT_ID)")


@app.command("connect-sheets")
def connect_sheets():
    """Connect Google Sheets through Composio (no Google Cloud setup needed)."""
    from .sheets_composio import connect_sheets as _connect

    acct = _connect()
    console.print(f"[green]Connected.[/green] Connected account id: {acct}  (optional: put it in COMPOSIO_SHEETS_ACCOUNT_ID)")


@app.command("linkedin-login")
def linkedin_login():
    """Log in to LinkedIn once in the automation browser; the session is reused afterwards."""
    from .outreach.linkedin import LinkedInClient

    with LinkedInClient(headless=False) as li:
        console.print("A browser window opened — log in to LinkedIn there (5 min timeout)…")
        ok = li.login_interactive()
    console.print("[green]Logged in, session saved.[/green]" if ok else "[red]Login not detected.[/red]")


@app.command("publish-run")
def publish_run(run_id: int, to: str = typer.Option(..., "--to", help="Base URL of the hosted app, e.g. https://you-fieldscout.hf.space"),
                password: str = typer.Option(None, "--password", envvar="REMOTE_APP_PASSWORD", help="Admin password of the hosted app")):
    """Copy a finished run (results, contacts, messages; no caches) into a hosted FieldScout."""
    import httpx

    from .snapshot import export_snapshot

    snap = export_snapshot(run_id)
    with httpx.Client(base_url=to.rstrip("/"), timeout=120, follow_redirects=False) as c:
        if password:
            r = c.post("/login", data={"password": password})
            if r.status_code != 303 or "error" in r.headers.get("location", ""):
                raise typer.BadParameter("Login to the hosted app failed — check the password.")
        r = c.post("/api/import", json=snap)
        r.raise_for_status()
    console.print(f"[green]Published[/green] run {run_id} as run #{r.json()['id']} on {to}")


# ------------------------------------------------------------------ ops
@app.command()
def doctor():
    """Check configuration and connectivity."""
    h = settings.health()
    t = Table("check", "status")
    for k, v in h.items():
        t.add_row(k, ("[green]yes[/green]" if v else "[yellow]no[/yellow]") if isinstance(v, bool) else str(v))
    console.print(t)
    if h["llm"]:
        from . import llm

        try:
            llm.chat([{"role": "user", "content": "Reply with OK"}], max_tokens=5, kind="doctor")
            console.print("[green]Mistral API reachable[/green]")
        except Exception as e:
            console.print(f"[red]Mistral error:[/red] {e}")
    from .search import search

    try:
        console.print(f"[green]Web search OK[/green] ({len(search('repair shop Delhi', 3, providers=['ddgs']))} results)")
    except Exception as e:
        console.print(f"[red]Search error:[/red] {e}")
    if h["composio"]:
        try:
            from .outreach.email import ComposioEmail

            console.print(f"[green]Composio Gmail sender:[/green] {ComposioEmail().sender_address() or 'connected account not found — run connect-gmail'}")
        except Exception as e:
            console.print(f"[red]Composio error:[/red] {e}")
    _mode_banner()


def _mode_banner() -> None:
    if settings.test_mode:
        console.print(f"[bold yellow]TEST MODE[/bold yellow] — emails go to {settings.env('TEST_EMAIL') or '(TEST_EMAIL not set)'}, "
                      f"LinkedIn messages go to {settings.env('TEST_LINKEDIN_URL') or '(TEST_LINKEDIN_URL not set)'}. No business is contacted.")
    else:
        console.print("[bold red]LIVE MODE[/bold red] — messages go to the real businesses.")


@app.command()
def web(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = typer.Option(True, "--open/--no-open")):
    """Launch the FieldScout web app."""
    import threading
    import webbrowser

    import uvicorn

    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://{host}:{port}")).start()
    uvicorn.run("fieldscout.web.app:app", host=host, port=port, log_level="warning")


if __name__ == "__main__":
    app()
