"""Unit tests for :mod:`fieldscout.outreach.linkedin`.

These tests never launch a browser: they cover URL normalisation, note
truncation, result serialisation, config wiring and the "never raise" contract
of the send methods.
"""

from __future__ import annotations

import pytest

from fieldscout.config import settings
from fieldscout.outreach.linkedin import (
    LinkedInClient,
    LinkedInResult,
    normalise_profile_url,
    normalize_profile_url,
    truncate_note,
)


class TestNormaliseProfileUrl:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("https://www.linkedin.com/in/jane-doe/", "https://www.linkedin.com/in/jane-doe/"),
            ("https://www.linkedin.com/in/jane-doe", "https://www.linkedin.com/in/jane-doe/"),
            (
                "https://www.linkedin.com/in/jane-doe/?trk=public_profile#about",
                "https://www.linkedin.com/in/jane-doe/",
            ),
            ("http://linkedin.com/in/jane-doe?trk=x", "https://www.linkedin.com/in/jane-doe/"),
            ("in.linkedin.com/in/jane-doe", "https://www.linkedin.com/in/jane-doe/"),
            (
                "https://in.linkedin.com/in/jane-doe/details/experience/",
                "https://www.linkedin.com/in/jane-doe/",
            ),
            ("  www.linkedin.com/in/JaneDoe42/  ", "https://www.linkedin.com/in/JaneDoe42/"),
            ("https://www.linkedin.com/in/jane%20doe/", "https://www.linkedin.com/in/jane%20doe/"),
            ("JaneDoe42", "https://www.linkedin.com/in/JaneDoe42/"),
            ("JaneDoe42?trk=people-guest", "https://www.linkedin.com/in/JaneDoe42/"),
        ],
    )
    def test_normalises_to_canonical_profile_url(self, raw: str, expected: str) -> None:
        assert normalise_profile_url(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "https://www.linkedin.com/company/acme-repairs/",
            "https://www.linkedin.com/school/some-university/",
            "https://www.linkedin.com/in/",
            "https://www.linkedin.com/feed/?trk=homepage-basic_sign-in-header",
            "jane doe with spaces",
        ],
    )
    def test_rejects_values_that_are_not_profiles(self, raw: str) -> None:
        with pytest.raises(ValueError):
            normalise_profile_url(raw)

    def test_american_spelling_is_an_alias(self) -> None:
        assert normalize_profile_url is normalise_profile_url


class TestTruncateNote:
    def test_short_note_is_unchanged(self) -> None:
        note = "Hi Priya, loved your workshop tour."
        assert truncate_note(note, 300) == note

    def test_whitespace_is_collapsed(self) -> None:
        assert truncate_note("hello\n\n   world\t!", 100) == "hello world !"

    def test_long_note_is_cut_on_a_word_boundary(self) -> None:
        out = truncate_note("alpha beta gamma delta", 12)
        assert out == "alpha beta\u2026"
        assert len(out) <= 12

    def test_result_never_exceeds_the_limit(self) -> None:
        for limit in (2, 5, 10, 40, 300):
            out = truncate_note("word " * 200, limit)
            assert len(out) <= limit

    def test_single_long_word_is_hard_cut(self) -> None:
        out = truncate_note("x" * 500, 20)
        assert len(out) == 20
        assert out.endswith("\u2026")

    def test_zero_limit_gives_empty_string(self) -> None:
        assert truncate_note("anything at all", 0) == ""

    def test_none_note_is_empty(self) -> None:
        assert truncate_note(None, 300) == ""  # type: ignore[arg-type]

    def test_default_limit_comes_from_config(self) -> None:
        configured = int(settings.linkedin["connection_note_max_chars"])
        assert len(truncate_note("y" * (configured + 500))) <= configured


class TestLinkedInResult:
    def test_to_dict_has_the_documented_keys(self) -> None:
        result = LinkedInResult(
            ok=True,
            action="message",
            status="sent",
            profile_url="https://www.linkedin.com/in/jane-doe/",
            detail="message sent (18 chars)",
            screenshot="data/linkedin_shots/20250101-120000_message_jane-doe.png",
        )
        assert result.to_dict() == {
            "ok": True,
            "action": "message",
            "status": "sent",
            "profile_url": "https://www.linkedin.com/in/jane-doe/",
            "detail": "message sent (18 chars)",
            "screenshot": "data/linkedin_shots/20250101-120000_message_jane-doe.png",
        }

    def test_defaults_for_detail_and_screenshot(self) -> None:
        result = LinkedInResult(
            ok=False,
            action="connection_request",
            status="failed",
            profile_url="https://www.linkedin.com/in/x/",
        )
        assert result.detail == ""
        assert result.screenshot is None
        assert result.to_dict()["screenshot"] is None

    def test_to_dict_returns_a_fresh_mapping(self) -> None:
        result = LinkedInResult(ok=True, action="status", status="connected", profile_url="u")
        first = result.to_dict()
        first["detail"] = "mutated"
        assert result.to_dict()["detail"] == ""


class TestLinkedInClientConfiguration:
    def test_cfg_defaults_to_settings_linkedin(self) -> None:
        client = LinkedInClient()
        assert client.cfg["profile_dir"] == settings.linkedin["profile_dir"]
        assert client.page is None and client.context is None

    def test_headless_flag_comes_from_config_then_argument(self) -> None:
        assert LinkedInClient({"headless": True}).headless is True
        assert LinkedInClient({"headless": False}).headless is False
        assert LinkedInClient({"headless": True}, headless=False).headless is False

    def test_action_delay_is_read_from_config(self) -> None:
        assert LinkedInClient({"action_delay_seconds": [2.0, 5.0]})._delay_bounds() == (2.0, 5.0)
        assert LinkedInClient({"action_delay_seconds": [5.0, 1.0]})._delay_bounds() == (1.0, 5.0)

    def test_missing_selector_raises_a_named_error(self) -> None:
        with pytest.raises(KeyError, match="selectors.message_box"):
            LinkedInClient({})._selector("message_box")


class TestSendMethodsNeverRaise:
    """Without an open browser the send methods must still return a result."""

    profile = "https://www.linkedin.com/in/someone/"

    def test_send_message_reports_failure(self) -> None:
        result = LinkedInClient().send_message(self.profile, "hello")
        assert result.ok is False
        assert result.status == "failed"
        assert result.action == "message"
        assert "RuntimeError" in result.detail

    def test_send_connection_request_reports_failure(self) -> None:
        result = LinkedInClient().send_connection_request(self.profile, "hello there")
        assert result.ok is False
        assert result.status == "failed"
        assert result.action == "connection_request"

    def test_send_reports_failure(self) -> None:
        result = LinkedInClient().send(self.profile, "hello")
        assert result.ok is False
        assert result.status == "failed"

    def test_connection_state_is_unknown_without_a_session(self) -> None:
        assert LinkedInClient().connection_state(self.profile) == "unknown"

    def test_empty_message_text_fails_before_touching_the_browser(self) -> None:
        result = LinkedInClient().send_message(self.profile, "   ")
        assert result.ok is False
        assert result.status == "failed"
        assert "empty message text" in result.detail

    def test_invalid_profile_url_fails_cleanly(self) -> None:
        result = LinkedInClient().send("https://www.linkedin.com/company/acme/", "hello")
        assert result.ok is False
        assert result.status == "failed"
        assert "ValueError" in result.detail
        assert result.profile_url == "https://www.linkedin.com/company/acme/"
