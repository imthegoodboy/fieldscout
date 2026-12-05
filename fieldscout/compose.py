"""Stage 4 — write the outreach sequence (opening email, LinkedIn note, follow-ups) for each business."""
from __future__ import annotations

import json
import re
from typing import Callable

from . import db, llm
from .config import settings

Log = Callable[[str], None]

COMPOSE_SYSTEM = """You write short, plain, personal outreach for {org}. {one_liner}
The ask: {ask}
Benefits to them: {benefits}
Call to action: {cta}
Sender: {sender_name}, {sender_title}, {org} ({website})
Rules:
{rules}
Write in {language}. Use ONLY facts from the research notes. Never invent numbers, clients, awards or names.
Return JSON with exactly these keys:
{{
 "email_subject": "max 8 words, specific to them, no clickbait",
 "email_opening": "the first email body (greeting ... signature ... opt-out line)",
 "linkedin_note": "LinkedIn connection note, max {note_max} characters, no signature",
 "email_followup": "short follow-up email body sent ~3 days later if no reply (2-3 lines + signature)",
 "linkedin_followup": "short LinkedIn message sent after they accept / ~6 days later (max 400 characters)",
 "email_final": "last polite email (~10 days later): close the loop, leave the door open (2 lines + signature)"
}}"""

PLACEHOLDER_RE = re.compile(r"\[[^\]]{2,40}\]|\{[^}]{2,40}\}|<[^>]{2,40}>")


def _first_name(name: str | None) -> str:
    if not name:
        return ""
    parts = [p for p in name.replace(".", " ").split() if p.lower() not in {"dr", "mr", "mrs", "ms", "er", "ca"}]
    return parts[0] if parts else ""


def _check(msgs: dict, company: dict) -> list[str]:
    problems = []
    note_max = int(settings.linkedin.get("connection_note_max_chars", 300))
    for k in ("email_subject", "email_opening", "linkedin_note", "email_followup", "linkedin_followup", "email_final"):
        if not (msgs.get(k) or "").strip():
            problems.append(f"{k} missing")
        elif PLACEHOLDER_RE.search(msgs[k]):
            problems.append(f"{k} has a placeholder")
    if len(msgs.get("linkedin_note", "")) > note_max:
        problems.append(f"linkedin_note longer than {note_max} chars")
    if len((msgs.get("email_opening") or "").split()) > 160:
        problems.append("email_opening too long")
    return problems


def compose_for(company: dict, log: Log) -> dict | None:
    org, sender = settings.org, settings.sender
    contacts = db.contacts_for(company["id"])
    primary = next((c for c in contacts if c["role"] == "primary"), None)
    note_max = int(settings.linkedin.get("connection_note_max_chars", 300)) - 20
    system = COMPOSE_SYSTEM.format(
        org=org.get("organisation", ""), one_liner=org.get("one_liner", "").strip(),
        ask=(org.get("ask", {}).get("what") or "").strip(), benefits="; ".join(org.get("ask", {}).get("benefits", [])),
        cta=org.get("ask", {}).get("call_to_action", "a short call"),
        sender_name=sender["name"] or "the team", sender_title=sender["title"], website=org.get("website", ""),
        rules="\n".join(f"- {r}" for r in org.get("message_rules", [])), language=org.get("language", "English"),
        note_max=note_max)
    notes = {
        "business": company["name"], "type": company.get("sub_type"), "city": company.get("city"),
        "sites": company.get("sites_note"), "what_they_do": company.get("description"),
        "hands_on_tasks_we_would_record": company.get("tasks"),
        "contact_first_name": _first_name(primary["name"]) if primary else "",
        "contact_title": primary.get("title") if primary else "",
        "sender_phone": sender["phone"], "sender_email": sender["email"],
    }
    msgs: dict = {}
    problems: list[str] = []
    for attempt in range(2):
        user = "Research notes:\n" + json.dumps(notes, ensure_ascii=False)
        if attempt and problems:
            user += "\n\nFix these problems from your previous draft: " + "; ".join(problems)
        try:
            msgs = llm.ask_json(system, user, kind="compose", temperature=0.4)
        except llm.LLMError as e:
            log(f"Message writing failed for {company['name']}: {e}")
            return None
        problems = _check(msgs, company)
        if not problems:
            break
    if len(msgs.get("linkedin_note", "")) > note_max + 20:
        msgs["linkedin_note"] = msgs["linkedin_note"][: note_max + 17].rsplit(" ", 1)[0] + "..."
    save_sequence(company, primary, msgs)
    return msgs


def save_sequence(company: dict, primary: dict | None, msgs: dict) -> None:
    """Store drafts for every step of the configured sequence (replaces unsent drafts)."""
    db.execute("DELETE FROM messages WHERE company_id = ? AND status IN ('draft','scheduled')", (company["id"],))
    body_for = {("email", "opening"): msgs.get("email_opening"), ("linkedin", "connection_note"): msgs.get("linkedin_note"),
                ("email", "followup"): msgs.get("email_followup"), ("linkedin", "followup_dm"): msgs.get("linkedin_followup"),
                ("email", "final"): msgs.get("email_final")}
    subj = msgs.get("email_subject", "")
    company_email = (company.get("emails") or [""])[0]
    for step in settings.get("outreach.sequence", []):
        ch, kind = step["channel"], step["kind"]
        body = body_for.get((ch, kind))
        if not body:
            continue
        if ch == "email":
            intended = (primary or {}).get("email") or company_email
        else:
            intended = (primary or {}).get("linkedin_url") or ""
        db.insert("messages", {"company_id": company["id"], "contact_id": primary["id"] if primary else None,
                               "channel": ch, "step": int(step["step"]), "kind": kind,
                               "subject": (subj if kind == "opening" else f"Re: {subj}") if ch == "email" else None,
                               "body": body.strip(), "status": "draft", "intended_to": intended})


def opening_text(company_id: int) -> str:
    """'Opening email / DM' column: subject + email, then the LinkedIn note."""
    msgs = db.messages_for(company_id)
    em = next((m for m in msgs if m["channel"] == "email" and m["kind"] == "opening"), None)
    li = next((m for m in msgs if m["channel"] == "linkedin" and m["kind"] == "connection_note"), None)
    out = []
    if em:
        out.append(f"EMAIL — Subject: {em['subject']}\n{em['body']}")
    if li:
        out.append(f"LINKEDIN — {li['body']}")
    return "\n\n".join(out)
