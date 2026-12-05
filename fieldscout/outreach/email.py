"""Email channel. Default provider: Composio (Gmail). Fallback: plain SMTP + IMAP.

Both providers expose the same small interface used by the sequencer:
  send(to, subject, body) -> {"ok", "thread_id", "message_id", "error"}
  reply(thread_id, to, subject, body) -> same
  check_thread(thread_id, counterpart) -> {"replied", "opted_out", "bounced", "last_reply"}
  sender_address() -> str
"""
from __future__ import annotations

import email as email_lib
import imaplib
import re
import smtplib
import ssl
import time
from email.mime.text import MIMEText
from email.utils import make_msgid, parseaddr
from typing import Any

from ..config import settings


def _find(obj: Any, *keys: str) -> Any:
    """Depth-first search for the first matching key in nested dicts/lists (Composio payloads vary by version)."""
    if isinstance(obj, dict):
        for k in keys:
            if k in obj and obj[k] not in (None, ""):
                return obj[k]
        for v in obj.values():
            r = _find(v, *keys)
            if r not in (None, ""):
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, *keys)
            if r not in (None, ""):
                return r
    return None


def _messages(obj: Any) -> list[dict]:
    if isinstance(obj, dict):
        for k in ("messages", "emails", "items"):
            if isinstance(obj.get(k), list):
                return [m for m in obj[k] if isinstance(m, dict)]
        for v in obj.values():
            r = _messages(v)
            if r:
                return r
    return []


def _opt_out(text: str) -> bool:
    t = (text or "").lower()
    first = re.split(r"\n\s*>|\bon .{5,80} wrote:|-----\s*original message", t)[0][:600]  # ignore quoted original
    return any(re.search(rf"\b{re.escape(k)}\b", first) for k in settings.get("outreach.opt_out_keywords", []))


class ComposioEmail:
    name = "composio"

    def __init__(self) -> None:
        from composio import Composio

        key = settings.env("COMPOSIO_API_KEY")
        if not key:
            raise RuntimeError("COMPOSIO_API_KEY is not set. Add it to .env, then run `fieldscout connect-gmail`.")
        self.c = Composio(api_key=key)
        self.user_id = settings.env("COMPOSIO_USER_ID", "fieldscout-default")
        self.account_id = settings.env("COMPOSIO_GMAIL_ACCOUNT_ID")
        self.tools = settings.get("composio.tools", {})
        self._me: str | None = None

    def _exec(self, tool_key: str, args: dict) -> dict:
        slug = self.tools[tool_key]
        kwargs: dict[str, Any] = {"user_id": self.user_id}
        if self.account_id:
            kwargs["connected_account_id"] = self.account_id
        if settings.get("composio.skip_version_check", True):
            kwargs["dangerously_skip_version_check"] = True
        res = self.c.tools.execute(slug, args, **kwargs)
        res = dict(res) if not isinstance(res, dict) else res
        if not res.get("successful", True) or res.get("error"):
            raise RuntimeError(f"{slug} failed: {res.get('error')}")
        return res.get("data") or {}

    def sender_address(self) -> str:
        if self._me is None:
            try:
                self._me = (_find(self._exec("profile", {}), "emailAddress", "email_address") or "").lower()
            except Exception:
                self._me = (settings.env("SENDER_EMAIL") or "").lower()
        return self._me

    def send(self, to: str, subject: str, body: str) -> dict:
        try:
            data = self._exec("send", {"recipient_email": to, "subject": subject, "body": body, "is_html": False})
            return {"ok": True, "thread_id": _find(data, "threadId", "thread_id"), "message_id": _find(data, "id", "messageId"), "error": None}
        except Exception as e:
            return {"ok": False, "thread_id": None, "message_id": None, "error": str(e)}

    def reply(self, thread_id: str, to: str, subject: str, body: str) -> dict:
        try:
            data = self._exec("reply", {"thread_id": thread_id, "recipient_email": to, "message_body": body, "is_html": False})
            return {"ok": True, "thread_id": _find(data, "threadId", "thread_id") or thread_id,
                    "message_id": _find(data, "id", "messageId"), "error": None}
        except Exception as e:
            return {"ok": False, "thread_id": thread_id, "message_id": None, "error": str(e)}

    def check_thread(self, thread_id: str, counterpart: str = "") -> dict:
        me = self.sender_address()
        out = {"replied": False, "opted_out": False, "bounced": False, "last_reply": ""}
        try:
            data = self._exec("fetch_thread", {"thread_id": thread_id})
        except Exception as e:
            out["error"] = str(e)
            return out
        for m in _messages(data):
            sender = str(_find(m, "sender", "from", "From") or "").lower()
            addr = parseaddr(sender)[1] or sender
            text = str(_find(m, "messageText", "preview", "snippet", "body", "text") or "")
            if "mailer-daemon" in addr or "postmaster" in addr:
                out["bounced"] = True
            elif addr and me and addr != me:
                out["replied"] = True
                out["last_reply"] = text[:500]
                out["opted_out"] = out["opted_out"] or _opt_out(text)
        return out


class SMTPEmail:
    name = "smtp"

    def __init__(self) -> None:
        self.host = settings.env("SMTP_HOST", "smtp.gmail.com")
        self.port = int(settings.env("SMTP_PORT", "587") or 587)
        self.user = settings.env("SMTP_USER")
        self.password = settings.env("SMTP_PASSWORD")
        self.imap_host = settings.env("IMAP_HOST", "imap.gmail.com")
        if not (self.user and self.password):
            raise RuntimeError("SMTP_USER / SMTP_PASSWORD not set (use a Gmail App Password).")

    def sender_address(self) -> str:
        return (self.user or "").lower()

    def _send(self, to: str, subject: str, body: str, in_reply_to: str | None = None) -> dict:
        msg = MIMEText(body, "plain", "utf-8")
        sender = settings.sender
        msg["From"] = f"{sender['name']} <{self.user}>" if sender["name"] else self.user
        msg["To"], msg["Subject"] = to, subject
        mid = make_msgid(domain=self.user.split("@")[-1])
        msg["Message-ID"] = mid
        if in_reply_to:
            msg["In-Reply-To"] = msg["References"] = in_reply_to
        try:
            with smtplib.SMTP(self.host, self.port, timeout=30) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(self.user, self.password)
                s.sendmail(self.user, [to], msg.as_string())
            return {"ok": True, "thread_id": in_reply_to or mid, "message_id": mid, "error": None}
        except Exception as e:
            return {"ok": False, "thread_id": in_reply_to, "message_id": None, "error": str(e)}

    def send(self, to: str, subject: str, body: str) -> dict:
        return self._send(to, subject, body)

    def reply(self, thread_id: str, to: str, subject: str, body: str) -> dict:
        return self._send(to, subject if subject.lower().startswith("re:") else f"Re: {subject}", body, in_reply_to=thread_id)

    def check_thread(self, thread_id: str, counterpart: str = "") -> dict:
        out = {"replied": False, "opted_out": False, "bounced": False, "last_reply": ""}
        try:
            with imaplib.IMAP4_SSL(self.imap_host) as im:
                im.login(self.user, self.password)
                im.select("INBOX", readonly=True)
                _, ids = im.search(None, f'(HEADER In-Reply-To "{thread_id}")')
                for i in (ids[0].split() if ids and ids[0] else []):
                    _, data = im.fetch(i, "(RFC822)")
                    m = email_lib.message_from_bytes(data[0][1])
                    frm = parseaddr(m.get("From", ""))[1].lower()
                    body = ""
                    for part in m.walk():
                        if part.get_content_type() == "text/plain":
                            body = part.get_payload(decode=True).decode(errors="ignore")
                            break
                    if "mailer-daemon" in frm:
                        out["bounced"] = True
                    elif frm != self.sender_address():
                        out.update(replied=True, last_reply=body[:500])
                        out["opted_out"] = out["opted_out"] or _opt_out(body)
        except Exception as e:
            out["error"] = str(e)
        return out


def get_email_provider():
    provider = (settings.env("EMAIL_PROVIDER") or "composio").lower()
    return SMTPEmail() if provider == "smtp" else ComposioEmail()


def connect_gmail(timeout_s: int = 300) -> str:
    """Start Composio's Gmail OAuth for COMPOSIO_USER_ID and wait until the user finishes it in the browser."""
    from composio import Composio

    c = Composio(api_key=settings.env("COMPOSIO_API_KEY"))
    user_id = settings.env("COMPOSIO_USER_ID", "fieldscout-default")
    toolkit = settings.get("composio.toolkit", "gmail")
    auth_config_id = c.toolkits._get_auth_config_id(toolkit)  # reuses the project's auth config, or creates a managed one
    if hasattr(c.connected_accounts, "link"):  # Connect Link (current API)
        req = c.connected_accounts.link(user_id=user_id, auth_config_id=auth_config_id, allow_multiple=True)
    else:  # older SDKs
        req = c.toolkits.authorize(user_id=user_id, toolkit=toolkit)
    url = getattr(req, "redirect_url", None) or getattr(req, "redirectUrl", None)
    print(f"\nOpen this link and allow Gmail access:\n  {url}\n")
    try:
        import webbrowser

        webbrowser.open(url)
    except Exception:
        pass
    acct = req.wait_for_connection(timeout=timeout_s)
    time.sleep(1)
    return getattr(acct, "id", "") or ""
