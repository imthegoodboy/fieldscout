"""LLM access (Mistral). JSON-mode helpers, rate limiting, retries and cost tracking."""
from __future__ import annotations

import contextvars
import json
import re
import threading
import time
from typing import Any

from . import db
from .config import settings

current_run: contextvars.ContextVar[int | None] = contextvars.ContextVar("current_run", default=None)


class LLMError(RuntimeError):
    pass


def _client():
    try:  # mistralai >= 2.x
        from mistralai.client import Mistral  # type: ignore
    except ImportError:  # mistralai 1.x
        from mistralai import Mistral  # type: ignore
    key = settings.env("MISTRAL_API_KEY")
    if not key:
        raise LLMError("MISTRAL_API_KEY is not set. Add it to .env (see .env.example).")
    return Mistral(api_key=key, timeout_ms=int(settings.get("llm.timeout_seconds", 90)) * 1000)


class _RateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        rps = float(settings.get("llm.max_requests_per_second", 1.0)) or 1.0
        with self._lock:
            t = time.monotonic()
            if t < self._next:
                time.sleep(self._next - t)
            self._next = max(t, self._next) + 1.0 / rps


_limiter = _RateLimiter()
_client_lock = threading.Lock()
_client_singleton = None


def client():
    global _client_singleton
    with _client_lock:
        if _client_singleton is None:
            _client_singleton = _client()
        return _client_singleton


def reset_client() -> None:
    global _client_singleton
    with _client_lock:
        _client_singleton = None


def _price(model: str, tin: int, tout: int) -> float:
    prices = settings.get("llm.prices_per_million_tokens", {}) or {}
    p = prices.get(model) or {}
    return (tin * float(p.get("input", 0)) + tout * float(p.get("output", 0))) / 1_000_000


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for ch in content:
        t = getattr(ch, "text", None) or (ch.get("text") if isinstance(ch, dict) else None)
        if t:
            parts.append(t)
    return "".join(parts)


def _is_retryable(e: Exception) -> bool:
    s = str(e).lower()
    code = getattr(e, "status_code", None)
    return code in {429, 500, 502, 503, 504} or any(w in s for w in ("rate limit", "429", "timeout", "temporarily", "overloaded", "connection"))


def chat(messages: list[dict], *, model: str | None = None, json_mode: bool = False, temperature: float | None = None,
         max_tokens: int | None = None, kind: str = "chat") -> str:
    model = model or settings.env("MISTRAL_MODEL") or settings.get("llm.model", "mistral-medium-latest")
    temperature = settings.get("llm.temperature", 0.2) if temperature is None else temperature
    retries = int(settings.get("llm.max_retries", 5))
    kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature}
    if max_tokens:
        kwargs["max_tokens"] = max_tokens
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    last: Exception | None = None
    for attempt in range(retries + 1):
        _limiter.wait()
        try:
            resp = client().chat.complete(**kwargs)
            text = _content_text(resp.choices[0].message.content)
            u = getattr(resp, "usage", None)
            tin, tout = (getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0) if u else (0, 0)
            db.record_usage(current_run.get(), kind, model, tin, tout, _price(model, tin, tout))
            return text
        except LLMError:
            raise
        except Exception as e:  # network / API errors
            last = e
            if attempt >= retries or not _is_retryable(e):
                break
            time.sleep(min(60, 2 ** attempt * 2))
    raise LLMError(f"Mistral call failed: {last}")


def parse_json(text: str) -> Any:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = text.find(opener), text.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(text[i:j + 1])
            except json.JSONDecodeError:
                continue
    raise LLMError(f"Model did not return valid JSON: {text[:300]}")


def ask_json(system: str, user: str, *, fast: bool = False, kind: str = "json", temperature: float | None = None,
             max_tokens: int | None = None) -> Any:
    model = settings.get("llm.fast_model" if fast else "llm.model")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    text = chat(messages, model=model, json_mode=True, kind=kind, temperature=temperature, max_tokens=max_tokens)
    try:
        return parse_json(text)
    except LLMError:
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": "That was not valid JSON. Reply again with ONLY the JSON object."}]
        return parse_json(chat(messages, model=model, json_mode=True, kind=kind))


def web_search(query: str, max_results: int = 8) -> list[dict]:
    """Mistral's built-in web_search tool. Only URLs returned as tool references are kept (no invented links)."""
    model = settings.get("llm.fast_model", "mistral-small-latest")
    _limiter.wait()
    resp = client().beta.conversations.start(
        model=model,
        inputs=f"Search the web for: {query}\nList the most relevant results (businesses' own websites preferred) with one line each.",
        tools=[{"type": "web_search"}],
        store=False,
    )
    results: list[dict] = []
    seen: set[str] = set()
    text_parts: list[str] = []
    for out in getattr(resp, "outputs", []) or []:
        content = getattr(out, "content", None)
        if not isinstance(content, list):
            if isinstance(content, str):
                text_parts.append(content)
            continue
        for ch in content:
            url = getattr(ch, "url", None)
            if url and url not in seen:
                seen.add(url)
                results.append({"title": getattr(ch, "title", "") or "", "url": url,
                                "snippet": getattr(ch, "description", "") or "", "provider": "mistral_web"})
            t = getattr(ch, "text", None)
            if t:
                text_parts.append(t)
    u = getattr(resp, "usage", None)
    if u:
        tin, tout = getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0
        db.record_usage(current_run.get(), "web_search", model, tin, tout, _price(model, tin, tout))
    summary = " ".join(text_parts)
    for r in results:  # attach the model's sentence that cites the result, as a snippet
        if not r["snippet"] and r["title"]:
            r["snippet"] = summary[:300]
    return results[:max_results]
