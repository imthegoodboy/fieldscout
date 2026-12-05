"""LinkedIn outreach by driving the user's own logged-in browser (Playwright sync API).

LinkedIn has no public messaging API, so FieldScout automates a real Chromium
profile: the session persists in ``profile_dir`` and later (headless) runs reuse
it. Every selector, accessible-name pattern, timeout and path lives in
``config/linkedin.yaml`` (``settings.linkedin``) - nothing LinkedIn-specific is
hard-coded here, because LinkedIn changes its UI often.

Typical use::

    from fieldscout.outreach.linkedin import LinkedInClient

    with LinkedInClient(headless=False) as li:
        if not li.is_logged_in():
            li.login_interactive()          # one-time, the session is saved
        print(li.send("https://www.linkedin.com/in/jane-doe/", "Hello Jane ...").to_dict())

``send_message``, ``send_connection_request`` and ``send`` never raise: they
return a :class:`LinkedInResult` so a batch job can log a failure and move on.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from playwright.sync_api import (
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from fieldscout.config import settings

__all__ = [
    "LinkedInClient",
    "LinkedInResult",
    "normalise_profile_url",
    "normalize_profile_url",
    "truncate_note",
]

# Canonical form of a personal profile URL (explicitly required by the API).
_PROFILE_BASE = "https://www.linkedin.com/in/"
_PROFILE_PATH_RE = re.compile(r"linkedin\.com/in/([^/?#]+)", re.I)
_SLUG_RE = re.compile(r"^[A-Za-z0-9%._-]+$")
_LOGIN_URL_RE = re.compile(r"/(login|authwall|checkpoint)\b", re.I)
# Safety cap: only the first few matching controls are inspected.
_MAX_MATCHES = 8
# Fallbacks used only when an optional key is absent from config/linkedin.yaml.
_TYPING_DELAY_MS: tuple[float, float] = (40.0, 120.0)
_NOTE_MAX_FALLBACK = 300
_LOGIN_POLL_MS = 2000

_MISSING: Any = object()


def normalise_profile_url(url: str) -> str:
    """Return ``https://www.linkedin.com/in/<slug>/`` for any profile URL or vanity name.

    Strips query strings, fragments, sub-domains (``in.linkedin.com``) and the
    trailing path segments LinkedIn adds for tabs (``/details/experience``).
    A bare vanity name (``jane-doe-42a1b``) is accepted too.

    Raises:
        ValueError: when the value is empty or is not a personal profile URL
            (a company or school page, for example).
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("empty LinkedIn profile URL")

    match = _PROFILE_PATH_RE.search(raw)
    if match:
        slug = match.group(1)
    elif "linkedin.com" in raw.lower() or "/" in raw:
        raise ValueError(f"not a LinkedIn personal profile URL: {url!r}")
    else:
        slug = re.split(r"[?#]", raw, maxsplit=1)[0]

    slug = slug.strip().strip("._,")
    if not slug or not _SLUG_RE.match(slug):
        raise ValueError(f"not a valid LinkedIn profile slug: {url!r}")
    return f"{_PROFILE_BASE}{slug}/"


# American spelling alias, so either import style works.
normalize_profile_url = normalise_profile_url


def truncate_note(note: str, max_chars: int | None = None) -> str:
    """Collapse whitespace and shorten a connection note to ``max_chars`` characters.

    Cuts on a word boundary when possible and appends an ellipsis; the result is
    never longer than the limit. ``max_chars`` defaults to
    ``connection_note_max_chars`` from ``config/linkedin.yaml``.
    """
    if max_chars is None:
        max_chars = settings.linkedin.get("connection_note_max_chars", _NOTE_MAX_FALLBACK)
    limit = int(max_chars)
    text = " ".join((note or "").split())
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,.;:-") + "\u2026"


@dataclass
class LinkedInResult:
    """Outcome of one LinkedIn action. Failures are reported, never raised.

    ``action`` is one of ``"message"``, ``"connection_request"``, ``"status"``
    or ``"login"``. ``status`` is one of ``"sent"``, ``"already_pending"``,
    ``"already_connected"``, ``"not_connected"``, ``"connected"``, ``"pending"``,
    ``"failed"`` or ``"not_logged_in"``.
    """

    ok: bool
    action: str
    status: str
    profile_url: str
    detail: str = ""
    screenshot: str | None = None  # path of screenshot taken after the action

    def to_dict(self) -> dict:
        """Plain dict, ready for a JSON log line or an export row."""
        return {
            "ok": self.ok,
            "action": self.action,
            "status": self.status,
            "profile_url": self.profile_url,
            "detail": self.detail,
            "screenshot": self.screenshot,
        }


class LinkedInClient:
    """Drive one persistent Chromium profile for LinkedIn actions.

    Args:
        cfg: settings mapping; defaults to ``settings.linkedin`` (config/linkedin.yaml).
        headless: overrides ``headless`` from the config for this instance.

    Use as a context manager; it launches ``chromium.launch_persistent_context``
    on ``user_data_dir=settings.path(cfg['profile_dir'])`` and closes it on exit.
    """

    def __init__(self, cfg: dict | None = None, headless: bool | None = None) -> None:
        self.cfg: dict = dict(cfg if cfg is not None else (settings.linkedin or {}))
        self.headless: bool = (
            bool(self._get("headless", default=False)) if headless is None else bool(headless)
        )
        self._playwright: Any = None
        self.context: Any = None
        self.page: Page | None = None
        self._logged_in_session: bool = False

    # ------------------------------------------------------------------ session
    def __enter__(self) -> "LinkedInClient":
        if self.context is not None:
            return self
        profile_dir = settings.path(str(self._get("profile_dir")))
        profile_dir.mkdir(parents=True, exist_ok=True)

        self._playwright = sync_playwright().start()
        launch_args: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": self.headless,
            "slow_mo": self._slow_mo_ms(),
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        viewport = self._get("viewport", default=None)
        if isinstance(viewport, dict) and viewport:
            launch_args["viewport"] = viewport

        self.context = self._playwright.chromium.launch_persistent_context(**launch_args)
        timeout = self._nav_ms()
        self.context.set_default_timeout(timeout)
        self.context.set_default_navigation_timeout(timeout)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the browser context and stop Playwright. Never raises."""
        try:
            if self.context is not None:
                self.context.close()
        except Exception:
            pass
        finally:
            self.context = None
            self.page = None
            try:
                if self._playwright is not None:
                    self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def is_logged_in(self) -> bool:
        """Open the feed and report whether a LinkedIn session is already active.

        The result is cached once positive for this client instance; a negative
        answer is re-checked on the next call.
        """
        if self._logged_in_session:
            return True
        try:
            page = self._require_page()
            page.goto(self._url("feed"), wait_until="domcontentloaded")
            self._pause(page)
        except Exception:
            return False
        logged_in = self._logged_in_page(page)
        if logged_in:
            self._logged_in_session = True
        return logged_in

    def login_interactive(self, timeout_s: int = 300) -> bool:
        """Open the login page and wait for the user to sign in by hand.

        The user types credentials in the visible browser window; this method only
        polls until LinkedIn shows a logged-in page, then stores the session in
        ``profile_dir`` so later headless runs reuse it. Requires a client created
        with ``headless=False``.
        """
        page = self._require_page()
        page.goto(self._url("login"), wait_until="domcontentloaded")
        poll_ms = int(self._get("login_poll_interval_ms", default=_LOGIN_POLL_MS))
        deadline = time.monotonic() + max(1, int(timeout_s))
        while time.monotonic() < deadline:
            if self._logged_in_page(page):
                self._logged_in_session = True
                return True
            try:
                page.wait_for_timeout(poll_ms)
            except Exception:
                return False
        return False

    # -------------------------------------------------------------------- state
    def connection_state(self, profile_url: str) -> str:
        """Return ``"connected"``, ``"pending"``, ``"not_connected"`` or ``"unknown"``.

        Only the profile top card is inspected, so suggestion lists in the sidebar
        never influence the answer. A logged-out browser reports ``"unknown"`` -
        LinkedIn serves public profile pages with their own Message buttons.
        """
        try:
            url = normalise_profile_url(profile_url)
            if not self.is_logged_in():
                return "unknown"
            page = self._require_page()
            self._open_profile(page, url)
            return self._state_in_top_card(self._top_card(page))
        except Exception:
            return "unknown"

    # ------------------------------------------------------------------ actions
    def send_message(self, profile_url: str, text: str) -> LinkedInResult:
        """Message a 1st-degree connection: click Message in the top card, type, Send.

        Returns a result with ``status`` ``"sent"``, ``"not_connected"``,
        ``"already_pending"``, ``"not_logged_in"`` or ``"failed"``. Never raises.
        """
        result = LinkedInResult(
            ok=False, action="message", status="failed", profile_url=str(profile_url or "")
        )
        try:
            url = normalise_profile_url(profile_url)
            result.profile_url = url
            body = (text or "").strip()
            if not body:
                result.detail = "empty message text"
                return result

            page = self._require_page()
            if not self.is_logged_in():
                result.status = "not_logged_in"
                result.detail = "no LinkedIn session in the browser profile - run login_interactive() once"
                return result

            self._open_profile(page, url)
            top = self._top_card(page)
            state = self._state_in_top_card(top)
            if state == "pending":
                result.status = "already_pending"
                result.detail = "connection request still pending - messaging is not available yet"
                return result
            if state == "not_connected":
                result.status = "not_connected"
                result.detail = "no Message button in the top card - profile is not a 1st-degree connection"
                return result

            message_button = self._find_action(top, "message_button")
            if message_button is None:
                result.detail = "Message button not found in the profile top card"
                result.screenshot = self._screenshot(page, "message", url)
                return result
            message_button.click()
            self._pause(page)

            box = self._wait_for(page, self._selector("message_box"), "message_box")
            box.click()
            self._type(page, body)
            self._pause(page, scale=0.5)

            send_button = self._find_action(self._compose_scope(box, page), "send_message_button")
            if send_button is None:
                send_button = self._find_action(page, "send_message_button")
            if send_button is None:
                result.detail = "Send button not found in the message composer"
                result.screenshot = self._screenshot(page, "message", url)
                return result
            send_button.click()
            self._pause(page)

            result.ok = True
            result.status = "sent"
            result.detail = f"message sent ({len(body)} chars)"
            result.screenshot = self._screenshot(page, "message", url)
            return result
        except Exception as exc:
            return self._failed(result, exc)

    def send_connection_request(self, profile_url: str, note: str) -> LinkedInResult:
        """Send a connection request, optionally with a note (truncated to the limit).

        Clicks Connect (falling back to Connect inside the More menu), then
        "Add a note", fills the note and clicks Send. Returns ``"sent"``,
        ``"already_pending"``, ``"already_connected"``, ``"not_logged_in"`` or
        ``"failed"``. Never raises.
        """
        result = LinkedInResult(
            ok=False, action="connection_request", status="failed", profile_url=str(profile_url or "")
        )
        try:
            url = normalise_profile_url(profile_url)
            result.profile_url = url
            page = self._require_page()
            if not self.is_logged_in():
                result.status = "not_logged_in"
                result.detail = "no LinkedIn session in the browser profile - run login_interactive() once"
                return result

            self._open_profile(page, url)
            top = self._top_card(page)
            state = self._state_in_top_card(top)
            if state == "connected":
                result.status = "already_connected"
                result.detail = "already a 1st-degree connection - send a message instead"
                return result
            if state == "pending":
                result.status = "already_pending"
                result.detail = "connection request already pending"
                result.screenshot = self._screenshot(page, "connection_request", url)
                return result

            connect = self._find_action(top, "connect_button")
            if connect is None:
                more = self._find_action(top, "more_button")
                if more is not None:
                    more.click()
                    self._pause(page)
                    menu = self._dropdown_scope(page)
                    connect = self._find_action(menu or page, "connect_button")
            if connect is None:
                result.detail = "Connect action not found (neither a Connect button nor one under More)"
                result.screenshot = self._screenshot(page, "connection_request", url)
                return result

            connect.click()
            self._pause(page)

            note_text = truncate_note(note or "")
            if note_text:
                add_note = self._find_action(page, "add_note_button")
                if add_note is None:
                    # Send nothing rather than a blank invite the caller thinks is personalised.
                    result.detail = (
                        "'Add a note' control not found - invite not sent "
                        "(personalised note quota may be used up)"
                    )
                    self._dismiss_dialog(page)
                    result.screenshot = self._screenshot(page, "connection_request", url)
                    return result
                add_note.click()
                self._pause(page)
                area = self._wait_for(page, self._selector("note_textarea"), "note_textarea")
                area.click()
                self._type(page, note_text)
                self._pause(page, scale=0.5)

            send_button = self._find_action(page, "send_invite_button")
            if send_button is None:
                result.detail = "Send invitation button not found"
                self._dismiss_dialog(page)
                result.screenshot = self._screenshot(page, "connection_request", url)
                return result
            send_button.click()
            self._pause(page)

            result.ok = True
            result.status = "sent"
            result.detail = (
                f"connection request sent with a {len(note_text)}-char note"
                if note_text
                else "connection request sent without a note"
            )
            result.screenshot = self._screenshot(page, "connection_request", url)
            return result
        except Exception as exc:
            return self._failed(result, exc)

    def send(self, profile_url: str, text: str, note: str | None = None) -> LinkedInResult:
        """Message a connection, otherwise send a connection request with ``note``.

        ``note`` defaults to ``text`` (truncated by ``send_connection_request``).
        Never raises.
        """
        try:
            url = normalise_profile_url(profile_url)
        except Exception as exc:
            return LinkedInResult(
                ok=False,
                action="message",
                status="failed",
                profile_url=str(profile_url or ""),
                detail=f"{type(exc).__name__}: {exc}",
            )

        if self.connection_state(url) == "connected":
            return self.send_message(url, text)
        return self.send_connection_request(url, text if note is None else note)

    # ------------------------------------------------------------------ config
    def _get(self, dotted: str, default: Any = _MISSING) -> Any:
        """Read a dotted key from this client's config, e.g. ``labels.message_button``."""
        node: Any = self.cfg
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                node = None
                break
            node = node[part]
        if node is None or node == "" or (isinstance(node, (list, dict)) and not node):
            if default is _MISSING:
                raise KeyError(f"config/linkedin.yaml: missing '{dotted}'")
            return default
        return node

    def _labels(self, key: str) -> str | None:
        return self._get(f"labels.{key}", default=None)

    def _selector(self, key: str) -> str:
        return str(self._get(f"selectors.{key}"))

    def _url(self, key: str) -> str:
        return str(self._get(f"urls.{key}"))

    def _nav_ms(self) -> int:
        return int(self._get("navigation_timeout_ms", default=30_000))

    def _slow_mo_ms(self) -> int:
        return int(float(self._get("slow_mo_ms", default=0)))

    @staticmethod
    def _pair(raw: Any, default: tuple[float, float]) -> tuple[float, float]:
        """Normalise a ``[low, high]`` config value into a sorted float pair."""
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return (float(raw), float(raw))
        if isinstance(raw, (list, tuple)) and raw:
            try:
                low, high = float(raw[0]), float(raw[-1])
            except (TypeError, ValueError):
                return default
            return (min(low, high), max(low, high))
        return default

    def _delay_bounds(self) -> tuple[float, float]:
        return self._pair(self._get("action_delay_seconds", default=None), (0.0, 0.0))

    def _typing_delay(self) -> tuple[float, float]:
        return self._pair(self._get("typing_delay_ms", default=None), _TYPING_DELAY_MS)

    # ------------------------------------------------------------------- browser
    def _require_page(self) -> Page:
        if self.page is None:
            raise RuntimeError(
                "LinkedInClient is not open - use it as a context manager "
                "('with LinkedInClient() as li:')"
            )
        return self.page

    def _logged_in_page(self, page: Page) -> bool:
        url = page.url or ""
        if _LOGIN_URL_RE.search(url):
            return False
        marker = self._get("selectors.logged_in_marker", default=None)
        if not marker:
            return "linkedin.com" in url
        try:
            return page.locator(str(marker)).first.is_visible()
        except Exception:
            return False

    def _open_profile(self, page: Page, url: str) -> None:
        page.goto(url, wait_until="domcontentloaded")
        self._pause(page)

    def _pause(self, page: Page | None = None, scale: float = 1.0) -> None:
        """Random human-like pause taken from ``action_delay_seconds``."""
        low, high = self._delay_bounds()
        seconds = random.uniform(low, high) * scale
        if seconds <= 0:
            return
        if page is not None:
            page.wait_for_timeout(int(seconds * 1000))
        else:
            time.sleep(seconds)

    def _type(self, page: Page, text: str) -> None:
        """Type like a person, with a random per-character delay."""
        low, high = self._typing_delay()
        page.keyboard.type(text, delay=random.uniform(low, high))

    def _top_card(self, page: Page) -> Locator:
        selector = self._selector("profile_top_card")
        card = page.locator(selector).first
        if card.count() == 0:
            raise LookupError(f"profile top card not found (selectors.profile_top_card={selector!r})")
        return card

    def _find_action(self, scope: Page | Locator, label_key: str) -> Locator | None:
        """First visible control in ``scope`` whose accessible name matches the label."""
        label = self._labels(label_key)
        if not label:
            return None
        pattern = re.compile(label, re.I)
        for role in ("button", "link"):
            try:
                matches = scope.get_by_role(role, name=pattern)
                total = min(matches.count(), _MAX_MATCHES)
            except Exception:
                continue
            for index in range(total):
                candidate = matches.nth(index)
                try:
                    if candidate.is_visible():
                        return candidate
                except Exception:
                    continue
        return None

    def _dropdown_scope(self, page: Page) -> Locator | None:
        """Last visible ``role=menu`` popup (where actions hidden under More land)."""
        try:
            menus = page.get_by_role("menu")
            for index in range(menus.count() - 1, -1, -1):
                candidate = menus.nth(index)
                if candidate.is_visible():
                    return candidate
        except Exception:
            return None
        return None

    def _compose_scope(self, box: Locator, page: Page) -> Page | Locator:
        """Scope for the Send button: the composer form around the message box."""
        try:
            form = box.locator("xpath=ancestor::form[1]")
            if form.count():
                return form
        except Exception:
            pass
        return page

    def _wait_for(self, page: Page, selector: str, name: str) -> Locator:
        locator = page.locator(selector).first
        try:
            locator.wait_for(state="visible", timeout=self._nav_ms())
        except PlaywrightTimeoutError as exc:
            raise TimeoutError(f"{name} did not appear (selector {selector!r})") from exc
        return locator

    def _dismiss_dialog(self, page: Page) -> None:
        """Best-effort close of an open dialog/overlay, so nothing is sent by accident."""
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        close_selector = self._get("selectors.close_conversation", default=None)
        if not close_selector:
            return
        try:
            closer = page.locator(str(close_selector)).first
            if closer.count() and closer.is_visible():
                closer.click()
        except Exception:
            pass

    def _state_in_top_card(self, top: Locator) -> str:
        if self._find_action(top, "connect_button") is not None:
            return "not_connected"
        if self._find_action(top, "pending_button") is not None:
            return "pending"
        if self._find_action(top, "message_button") is not None:
            return "connected"
        if self._find_action(top, "more_button") is not None:
            # Out-of-network profiles hide Connect under More.
            return "not_connected"
        return "unknown"

    # ----------------------------------------------------------------- evidence
    def _screenshot(self, page: Page, action: str, profile_url: str) -> str | None:
        """Save a timestamped screenshot under ``screenshots_dir``; None on failure."""
        try:
            folder = settings.path(str(self._get("screenshots_dir")))
            folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            name = f"{stamp}_{action}_{self._slug_for_filename(profile_url)}.png"
            path = folder / name
            page.screenshot(path=str(path))
            return str(path)
        except Exception:
            return None

    @staticmethod
    def _slug_for_filename(url: str) -> str:
        parts = [part for part in (url or "").split("?")[0].split("/") if part]
        slug = parts[-1] if parts else "page"
        return re.sub(r"[^A-Za-z0-9._-]+", "-", slug)[:60] or "page"

    def _failed(self, result: LinkedInResult, exc: BaseException) -> LinkedInResult:
        """Turn an exception into a failed result, with a screenshot when possible."""
        result.ok = False
        result.status = "failed"
        message = str(exc).strip()
        result.detail = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
        if self.page is not None and result.screenshot is None:
            result.screenshot = self._screenshot(self.page, result.action, result.profile_url)
        return result
