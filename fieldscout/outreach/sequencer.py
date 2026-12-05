"""Outreach sequencer: schedules the configured steps, sends what is due, stops on reply / opt-out / bounce.

Run `fieldscout followup` once or several times a day (Task Scheduler / cron) — it is idempotent.

SAFETY: while TEST_MODE=true every email goes to TEST_EMAIL and every LinkedIn message goes to
TEST_LINKEDIN_URL. The intended recipient is recorded and shown in the message, but never contacted.
"""
from __future__ import annotations

import random
import time
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from .. import db
from ..config import settings

Log = Callable[[str], None]


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.get("outreach.timezone", "Asia/Kolkata"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts: str | None) -> datetime | None:
    return datetime.fromisoformat(ts) if ts else None


def in_send_window(when: datetime | None = None) -> bool:
    if settings.test_mode and not settings.get("outreach.respect_send_window_in_test_mode", False):
        return True
    local = (when or _now()).astimezone(_tz())
    start, end = settings.get("outreach.send_window_hours", [9, 19])
    return local.weekday() in settings.get("outreach.send_days", [0, 1, 2, 3, 4, 5]) and start <= local.hour < end


def next_window(when: datetime) -> datetime:
    """Move a timestamp forward to the next allowed sending slot."""
    t = when
    for _ in range(24 * 8):
        if in_send_window(t):
            return t
        t = (t.astimezone(_tz()) + timedelta(hours=1)).replace(minute=random.randint(0, 20)).astimezone(timezone.utc)
    return when


def sent_today(channel: str) -> int:
    start = _now().astimezone(_tz()).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    return db.query("SELECT COUNT(*) n FROM messages WHERE channel = ? AND status = 'sent' AND sent_at >= ?",
                    (channel, start.isoformat(timespec="seconds")))[0]["n"]


def start_sequence(company_ids: list[int], log: Log = print) -> int:
    """Schedule every draft step of these businesses relative to now."""
    seq = {(s["channel"], s["kind"]): int(s["day"]) for s in settings.get("outreach.sequence", [])}
    started = 0
    t0 = _now()
    for cid in company_ids:
        c = db.get("companies", cid)
        if not c or c["outreach_status"] in ("in_sequence", "replied", "opted_out", "bounced"):
            continue
        drafts = [m for m in db.messages_for(cid) if m["status"] == "draft"]
        if not drafts:
            log(f"{c['name']}: no drafted messages — skipped")
            continue
        for m in drafts:
            when = next_window(t0 + timedelta(days=seq.get((m["channel"], m["kind"]), 0)))
            db.update("messages", m["id"], {"status": "scheduled", "scheduled_for": when.isoformat(timespec="seconds")})
        db.update("companies", cid, {"outreach_status": "in_sequence", "outreach_started_at": t0.isoformat(timespec="seconds")})
        started += 1
    log(f"Started outreach sequence for {started} business(es)")
    return started


def stop_sequence(company_id: int, status: str, reason: str = "") -> None:
    db.execute("UPDATE messages SET status = 'cancelled', error = ? WHERE company_id = ? AND status = 'scheduled'",
               (reason or status, company_id))
    db.update("companies", company_id, {"outreach_status": status})


def _test_banner(intended: str, company: dict) -> str:
    return f"[FieldScout TEST MODE — this would have gone to {intended or 'no address found'} at {company['name']}]\n\n"


def check_replies(log: Log = print, provider=None) -> dict:
    """Stop sequences for businesses that replied, opted out or bounced (email threads)."""
    stats = {"checked": 0, "replied": 0, "opted_out": 0, "bounced": 0}
    rows = db.query("""SELECT m.company_id, m.thread_id, m.sent_to FROM messages m JOIN companies c ON c.id = m.company_id
                       WHERE c.outreach_status = 'in_sequence' AND m.channel = 'email' AND m.kind = 'opening'
                       AND m.status = 'sent' AND m.thread_id IS NOT NULL""")
    if not rows:
        return stats
    if provider is None:
        from .email import get_email_provider
        provider = get_email_provider()
    for r in rows:
        res = provider.check_thread(r["thread_id"], r["sent_to"])
        stats["checked"] += 1
        c = db.get("companies", r["company_id"])
        if res.get("bounced"):
            stop_sequence(r["company_id"], "bounced", "email bounced")
            stats["bounced"] += 1
            db.log_event(c["run_id"], f"{c['name']}: email bounced — sequence stopped", "outreach", company_id=c["id"])
        elif res.get("opted_out"):
            stop_sequence(r["company_id"], "opted_out", "asked not to be contacted")
            stats["opted_out"] += 1
            db.log_event(c["run_id"], f"{c['name']}: opted out — sequence stopped", "outreach", company_id=c["id"])
        elif res.get("replied") and settings.get("outreach.stop_on_reply", True):
            stop_sequence(r["company_id"], "replied", "replied")
            stats["replied"] += 1
            db.log_event(c["run_id"], f"{c['name']}: replied! — follow-ups stopped. \"{res.get('last_reply','')[:120]}\"", "outreach",
                         company_id=c["id"])
    log(f"Reply check: {stats}")
    return stats


def _send_email(m: dict, company: dict, provider) -> dict:
    intended = m["intended_to"] or ""
    to = settings.env("TEST_EMAIL") if settings.test_mode else intended
    if not to:
        return {"ok": False, "skip": True, "error": "no email address for this business"}
    body = (_test_banner(intended, company) + m["body"]) if settings.test_mode else m["body"]
    subject = m["subject"] or company["name"]
    opening = next((x for x in db.messages_for(company["id"]) if x["channel"] == "email" and x["kind"] == "opening"
                    and x["status"] == "sent" and x["thread_id"]), None)
    if opening and m["kind"] != "opening":
        res = provider.reply(opening["thread_id"], to, subject, body)
    else:
        res = provider.send(to, subject, body)
    res["sent_to"] = to
    return res


def _send_linkedin(m: dict, company: dict, li) -> dict:
    intended = m["intended_to"] or ""
    target = settings.env("TEST_LINKEDIN_URL") if settings.test_mode else intended
    if not target:
        return {"ok": False, "skip": True, "error": "no verified LinkedIn profile for this business"}
    text = m["body"]
    if settings.test_mode:
        tag = f"[TEST for {company['name']}] "
        text = tag + text
    if m["kind"] == "connection_note":
        r = li.send(target, text, note=text)
    else:
        state = li.connection_state(target)
        if state != "connected":
            return {"ok": False, "postpone": True, "error": f"not connected yet ({state})"}
        r = li.send_message(target, text)
    d = r.to_dict() if hasattr(r, "to_dict") else dict(r)
    ok = d.get("ok") or d.get("status") in ("sent", "already_pending")
    return {"ok": bool(ok), "sent_to": target, "error": None if ok else d.get("detail") or d.get("status"),
            "evidence": d.get("screenshot"), "status": d.get("status")}


def run_due(log: Log = print, company_ids: list[int] | None = None, channels: list[str] | None = None,
            limit: int | None = None, ignore_schedule: bool = False) -> dict:
    """Send every scheduled message that is due (or all scheduled steps of the given step-1 when ignore_schedule)."""
    stats = {"sent": 0, "failed": 0, "skipped": 0, "postponed": 0}
    if not in_send_window() and not ignore_schedule:
        log("Outside the configured send window — nothing sent")
        return stats
    now = _now().isoformat(timespec="seconds")
    sql = "SELECT m.* FROM messages m JOIN companies c ON c.id = m.company_id WHERE m.status = 'scheduled' AND c.outreach_status = 'in_sequence'"
    params: list = []
    if not ignore_schedule:
        sql += " AND m.scheduled_for <= ?"
        params.append(now)
    else:
        sql += " AND m.step = 1"
    if company_ids:
        sql += f" AND m.company_id IN ({','.join('?' * len(company_ids))})"
        params += company_ids
    if channels:
        sql += f" AND m.channel IN ({','.join('?' * len(channels))})"
        params += channels
    sql += " ORDER BY m.scheduled_for, m.step, m.channel"
    due = db.query(sql, params)
    if limit:
        due = due[:limit]
    if not due:
        log("No messages due")
        return stats
    limits = settings.get("outreach.daily_limits", {"email": 40, "linkedin": 15})
    gaps = settings.get("outreach.min_gap_seconds", {"email": 40, "linkedin": 90})
    jitter = float(settings.get("outreach.jitter_seconds", 30))
    email_provider, li = None, None
    last_sent: dict[str, float] = {}
    try:
        for m in due:
            ch = m["channel"]
            company = db.get("companies", m["company_id"])
            if sent_today(ch) >= int(limits.get(ch, 9999)):
                log(f"Daily {ch} limit reached ({limits.get(ch)}) — remaining messages wait for tomorrow")
                continue
            wait = last_sent.get(ch, 0) + float(gaps.get(ch, 30)) + random.uniform(0, jitter) - time.monotonic()
            if ch in last_sent and wait > 0:
                time.sleep(wait)
            try:
                if ch == "email":
                    if email_provider is None:
                        from .email import get_email_provider
                        email_provider = get_email_provider()
                    res = _send_email(m, company, email_provider)
                else:
                    if li is None:
                        from .linkedin import LinkedInClient
                        li = LinkedInClient().__enter__()
                        if not li.is_logged_in():
                            raise RuntimeError("LinkedIn session not logged in — run `fieldscout linkedin-login` first")
                    res = _send_linkedin(m, company, li)
            except Exception as e:  # one bad send must not stop the batch
                res = {"ok": False, "error": str(e)}
            if res.get("ok"):
                db.update("messages", m["id"], {"status": "sent", "sent_at": _now().isoformat(timespec="seconds"),
                                                "sent_to": res.get("sent_to"), "test_mode": 1 if settings.test_mode else 0,
                                                "thread_id": res.get("thread_id"), "external_id": res.get("message_id"),
                                                "evidence": res.get("evidence"), "error": None})
                stats["sent"] += 1
                last_sent[ch] = time.monotonic()
                db.log_event(company["run_id"], f"Sent {ch} ({m['kind']}) for {company['name']} → {res.get('sent_to')}"
                             + (" [TEST MODE]" if settings.test_mode else ""), "outreach", company_id=company["id"])
                log(f"✓ {ch} {m['kind']} → {company['name']} ({res.get('sent_to')})")
            elif res.get("postpone"):
                created = _parse(m["created_at"]) or _now()
                if _now() - created > timedelta(days=21):
                    db.update("messages", m["id"], {"status": "skipped", "error": res.get("error")})
                    stats["skipped"] += 1
                else:
                    db.update("messages", m["id"], {"scheduled_for": next_window(_now() + timedelta(days=1)).isoformat(timespec="seconds"),
                                                    "error": res.get("error")})
                    stats["postponed"] += 1
            elif res.get("skip"):
                db.update("messages", m["id"], {"status": "skipped", "error": res.get("error")})
                stats["skipped"] += 1
                log(f"– {ch} {m['kind']} for {company['name']} skipped: {res.get('error')}")
            else:
                db.update("messages", m["id"], {"status": "failed", "error": str(res.get("error"))[:500]})
                stats["failed"] += 1
                db.log_event(company["run_id"], f"Failed {ch} for {company['name']}: {res.get('error')}", "outreach", "error", company["id"])
                log(f"✗ {ch} {m['kind']} → {company['name']}: {res.get('error')}")
    finally:
        if li is not None:
            li.__exit__(None, None, None)
    _finish_done()
    return stats


def _finish_done() -> None:
    for r in db.query("""SELECT c.id FROM companies c WHERE c.outreach_status = 'in_sequence' AND NOT EXISTS
                         (SELECT 1 FROM messages m WHERE m.company_id = c.id AND m.status = 'scheduled')"""):
        db.update("companies", r["id"], {"outreach_status": "finished"})


def tick(log: Log = print) -> dict:
    """One follow-up cycle: check replies, then send whatever is due."""
    out = {"replies": {}, "sends": {}}
    try:
        out["replies"] = check_replies(log)
    except Exception as e:
        log(f"Reply check failed: {e}")
        out["replies"] = {"error": str(e)}
    out["sends"] = run_due(log)
    return out
