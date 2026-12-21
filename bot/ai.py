"""AI providers behind one function, so switching vendors is a settings change.

Providers:
  echo       No API key needed. Repeats the message; for testing the LINE plumbing.
  anthropic  Anthropic Messages API (api.anthropic.com by default).
  openai     Any OpenAI-compatible Chat Completions endpoint
             (OpenAI by default; set AI_BASE_URL for OpenRouter or other services).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import requests

from .config import Settings

log = logging.getLogger(__name__)

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"
ANTHROPIC_VERSION = "2023-06-01"
RETRY_MIN_REMAINING_SECONDS = 8  # don't retry if less time than this is left
RETRY_PAUSE_SECONDS = 1.0

Message = dict  # {"role": "user" | "assistant", "content": str}


class AIError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class AIResult:
    text: str
    finish_reason: str | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    attempts: int = 1

    @property
    def truncated(self) -> bool:
        return self.finish_reason in ("length", "max_tokens")


@lru_cache(maxsize=1)
def load_system_prompt() -> str:
    """prompts/system_prompt.txt + optional prompts/knowledge.txt.

    Cached per process: restart `func start` after editing the files.
    """
    base = (PROMPT_DIR / "system_prompt.txt").read_text(encoding="utf-8").strip()
    knowledge_file = PROMPT_DIR / "knowledge.txt"
    if knowledge_file.exists():
        knowledge = strip_comments(knowledge_file.read_text(encoding="utf-8"))
        if knowledge:
            base += KNOWLEDGE_PREAMBLE + "<knowledge>\n" + knowledge + "\n</knowledge>"
    return base


# Lines starting with # are notes for staff (source, reviewer, date) and are
# not sent to the AI.
def strip_comments(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#")).strip()


KNOWLEDGE_PREAMBLE = (
    "\n\n以下是診所審核過的參考資料：\n"
    "・問題和這些資料相關時，以資料內容為準，優先於你的一般知識；兩者不同時，依照資料回答。\n"
    "・診所行政資訊（門診時間、電話、地址等）只能依照資料回答；資料沒有時，請使用者洽詢診所櫃檯。\n"
    "・資料沒有涵蓋的衛教主題，依照上面的規則提供一般衛教資訊。\n"
)


def generate(settings: Settings, history: list[Message], user_text: str) -> AIResult:
    """Call the configured provider, retrying once on transient failures
    while staying inside AI_TIMEOUT_SECONDS overall."""
    messages = [*history, {"role": "user", "content": user_text}]
    provider = settings.ai_provider
    if provider == "echo":
        return AIResult(_echo(history, user_text), finish_reason="stop")
    if provider not in ("anthropic", "openai"):
        raise AIError(f"unknown AI_PROVIDER: {provider}")

    deadline = time.monotonic() + settings.ai_timeout_seconds
    attempts = 1 + max(0, settings.ai_retries)
    for attempt in range(1, attempts + 1):
        timeout = max(5.0, deadline - time.monotonic())
        try:
            if provider == "anthropic":
                result = _anthropic(settings, messages, timeout)
            else:
                result = _openai(settings, messages, timeout)
            result.attempts = attempt
            return result
        except AIError as exc:
            remaining = deadline - time.monotonic()
            if attempt < attempts and exc.retryable and remaining > RETRY_MIN_REMAINING_SECONDS:
                log.warning("AI attempt %d failed (%s); retrying", attempt, exc)
                time.sleep(RETRY_PAUSE_SECONDS)
                continue
            raise
    raise AIError("unreachable")  # pragma: no cover


def generate_reply(settings: Settings, history: list[Message], user_text: str) -> str:
    """Text-only convenience wrapper."""
    return generate(settings, history, user_text).text


# --- providers ----------------------------------------------------------


def _echo(history: list[Message], user_text: str) -> str:
    turns = len(history) // 2
    return f"（測試模式）你說：{user_text}\n目前記得的前文：{turns} 輪"


def _anthropic(settings: Settings, messages: list[Message], timeout: float) -> AIResult:
    base = (settings.ai_base_url or "https://api.anthropic.com").rstrip("/")
    body = {
        "model": settings.ai_model or DEFAULT_ANTHROPIC_MODEL,
        "max_tokens": settings.ai_max_tokens,
        "system": load_system_prompt(),
        "messages": messages,
    }
    headers = {
        "x-api-key": settings.ai_api_key,
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }
    data = _post_json(f"{base}/v1/messages", body, headers, timeout)
    parts = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
    text = "".join(parts).strip()
    stop = data.get("stop_reason")
    usage = data.get("usage") or {}
    if not text:
        if stop == "max_tokens":
            raise AIError(
                f"輸出在產生內容前就達到上限（AI_MAX_TOKENS={settings.ai_max_tokens}），請調高 AI_MAX_TOKENS"
            )
        raise AIError(f"empty response from Anthropic (stop_reason={stop})", retryable=True)
    result = AIResult(text, finish_reason=stop, output_tokens=usage.get("output_tokens"))
    if result.truncated:
        log.warning("AI reply truncated at AI_MAX_TOKENS=%s", settings.ai_max_tokens)
    return result


def _openai(settings: Settings, messages: list[Message], timeout: float) -> AIResult:
    if not settings.ai_model:
        raise AIError("AI_MODEL is required for AI_PROVIDER=openai")
    base = (settings.ai_base_url or "https://api.openai.com/v1").rstrip("/")
    body: dict = {
        "model": settings.ai_model,
        "messages": [{"role": "system", "content": load_system_prompt()}, *messages],
    }
    # Newer OpenAI models reject "max_tokens"; some compatible services only
    # accept it. AI_TOKEN_PARAM picks the name; set it empty to send neither.
    if settings.ai_token_param:
        body[settings.ai_token_param] = settings.ai_max_tokens
    # Reasoning models spend part of the token budget "thinking" before they
    # write the answer. Too little budget -> cut-off or empty replies.
    effort = settings.ai_reasoning_effort
    if effort:
        if "openrouter.ai" in base:
            body["reasoning"] = {"effort": effort, "exclude": True}
        else:
            body["reasoning_effort"] = effort
    headers = {
        "Authorization": f"Bearer {settings.ai_api_key}",
        "Content-Type": "application/json",
    }
    data = _post_json(f"{base}/chat/completions", body, headers, timeout)

    # Some gateways (e.g. OpenRouter) return HTTP 200 with an error object.
    if isinstance(data.get("error"), dict):
        err = data["error"]
        code = err.get("code")
        retryable = code in (429, 500, 502, 503, 504) or code is None
        raise AIError(f"AI API error {code}: {str(err.get('message'))[:300]}", retryable=retryable)

    try:
        choice = data["choices"][0]
        text = (choice.get("message", {}).get("content") or "").strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise AIError(f"unexpected response shape: {str(data)[:200]}", retryable=True) from exc

    finish = choice.get("finish_reason")
    usage = data.get("usage") or {}
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    if not text:
        if finish == "length":
            raise AIError(
                f"推理用光了輸出上限，沒有產生回答（AI_MAX_TOKENS={settings.ai_max_tokens}，"
                f"推理 {reasoning if reasoning is not None else '?'} tokens）。"
                "請調高 AI_MAX_TOKENS，或設定 AI_REASONING_EFFORT=low / none"
            )
        raise AIError(f"empty response (finish_reason={finish})", retryable=True)

    result = AIResult(
        text,
        finish_reason=finish,
        output_tokens=usage.get("completion_tokens"),
        reasoning_tokens=reasoning,
    )
    if result.truncated:
        log.warning(
            "AI reply truncated at AI_MAX_TOKENS=%s (reasoning tokens: %s)",
            settings.ai_max_tokens, reasoning,
        )
    return result


def _post_json(url: str, body: dict, headers: dict, timeout: float) -> dict:
    try:
        resp = requests.post(url, json=body, headers=headers, timeout=timeout)
    except requests.Timeout as exc:
        raise AIError(f"AI request timed out after {timeout:.0f}s") from exc
    except requests.RequestException as exc:
        raise AIError(f"AI request failed: {exc}", retryable=True) from exc
    if resp.status_code >= 300:
        retryable = resp.status_code == 429 or resp.status_code >= 500
        # Body may echo the prompt on some errors; keep the log short.
        raise AIError(f"AI API {resp.status_code}: {resp.text[:300]}", retryable=retryable)
    try:
        return resp.json()
    except ValueError as exc:
        raise AIError("AI API returned non-JSON", retryable=True) from exc
