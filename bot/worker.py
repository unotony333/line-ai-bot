"""Queue side: everything slow happens here (AI call, reply to LINE).

process_job never raises: a failed job is logged and, when possible, the user
gets a short apology instead of silence.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

from . import ai as ai_module
from . import safety
from .ai import AIResult
from .config import Settings
from .line_api import LineApiError, LineClient
from .textutil import AI_TRUNCATED_NOTE, split_for_line, to_plain_text

log = logging.getLogger(__name__)

# Reply tokens are single-use and expire roughly a minute after the event.
REPLY_TOKEN_SAFE_SECONDS = 55

MSG_NON_TEXT = "目前只支援文字訊息喔，請用文字描述你的問題。"
MSG_NOT_ALLOWED = "此服務目前僅開放測試人員使用，謝謝你的耐心。"
MSG_TOO_LONG = "訊息有點長，請精簡到 {limit} 字以內再傳一次。"
MSG_RESET = "已清除對話紀錄，我們重新開始吧。"
MSG_AI_ERROR = "抱歉，系統暫時忙碌中，請稍後再試一次。"
RESET_COMMANDS = {"/reset", "重新開始"}
MYID_COMMAND = "/myid"

AiFn = Callable[[Settings, list, str], "AIResult | str"]
SafetyFn = Callable[[str], "str | None"]


def process_job(
    job: dict[str, Any],
    settings: Settings,
    store,
    line: LineClient,
    ai_fn: AiFn = ai_module.generate,
    now: Callable[[], float] = time.time,
    safety_fn: SafetyFn = safety.classify,
) -> str:
    """Returns a short outcome label (useful for logs and tests)."""
    started = now()
    event_id = job.get("eventId") or ""
    user_id = job.get("userId") or ""
    reply_token = job.get("replyToken") or ""
    event_ts = (job.get("timestamp") or 0) / 1000.0
    queue_delay = started - event_ts if event_ts else None

    # 1) De-duplicate (LINE may redeliver; our queue may retry).
    if event_id:
        try:
            if not store.mark_processed(event_id):
                log.info("duplicate event %s skipped", event_id)
                return "duplicate"
        except Exception as exc:
            log.warning("de-dup check failed (%s); processing anyway", exc)

    def send(texts: list[str], outcome: str) -> str:
        _deliver(line, settings, reply_token, user_id, texts, event_ts, now)
        total = now() - event_ts if event_ts else None
        log.info(
            "done event=%s outcome=%s queue_delay=%s total_since_event=%s",
            event_id, outcome, _fmt(queue_delay), _fmt(total),
        )
        return outcome

    # 2) Cheap checks and commands — no AI call.
    if job.get("messageType") != "text":
        return send([MSG_NON_TEXT], "non_text")

    text = (job.get("text") or "").strip()
    if text.lower() == MYID_COMMAND:
        return send([f"你的 LINE userId：\n{user_id}"], "myid")

    # Safety net runs before the allowlist and length checks on purpose:
    # someone in crisis always gets the hotline message.
    if settings.safety_keywords and text:
        try:
            kind = safety_fn(text)
        except Exception as exc:
            log.error("safety check failed (%s); falling back to AI", exc)
            kind = None
        if kind:
            fixed = safety.message_for(kind)
            log.warning("safety keyword matched: kind=%s event=%s", kind, event_id)
            _remember(store, settings, user_id, text, fixed)
            return send([fixed], f"safety_{kind}")

    if settings.allowed_user_ids and user_id not in settings.allowed_user_ids:
        return send([MSG_NOT_ALLOWED], "not_allowed")

    if text.lower() in RESET_COMMANDS:
        try:
            store.clear_history(user_id)
        except Exception as exc:
            log.info("clear history: %s", exc)
        return send([MSG_RESET], "reset")

    if not text:
        return "empty"
    if len(text) > settings.max_input_chars:
        return send([MSG_TOO_LONG.format(limit=settings.max_input_chars)], "too_long")

    # 3) The slow part.
    line.start_loading(user_id, settings.loading_seconds)

    history: list[dict] = []
    if settings.history_turns > 0:
        try:
            history = store.get_history(user_id, settings.history_ttl_hours)
            history = history[-settings.history_turns * 2:]
        except Exception as exc:
            log.warning("load history failed (%s); continuing single-turn", exc)

    ai_started = now()
    try:
        result = ai_fn(settings, history, text)
    except Exception as exc:
        log.error("AI failed for event %s: %s", event_id, exc)
        return send([MSG_AI_ERROR], "ai_error")
    if isinstance(result, str):
        result = AIResult(result)
    ai_seconds = now() - ai_started
    log.info(
        "AI %s answered in %.2fs (history %d msgs, finish=%s, output=%s tokens, reasoning=%s, attempts=%d)",
        settings.ai_provider, ai_seconds, len(history), result.finish_reason,
        result.output_tokens, result.reasoning_tokens, result.attempts,
    )

    answer = to_plain_text(result.text)
    if result.truncated:
        answer += AI_TRUNCATED_NOTE
    chunks = split_for_line(answer) or [MSG_AI_ERROR]

    _remember(store, settings, user_id, text, result.text)
    return send(chunks, "answered_truncated" if result.truncated else "answered")


def _remember(store, settings: Settings, user_id: str, user_text: str, reply: str) -> None:
    if settings.history_turns <= 0:
        return
    try:
        history = store.get_history(user_id, settings.history_ttl_hours)
        new_history = [*history, {"role": "user", "content": user_text},
                       {"role": "assistant", "content": reply}]
        store.save_history(user_id, new_history[-settings.history_turns * 2:])
    except Exception as exc:
        log.warning("save history failed: %s", exc)


def _deliver(line: LineClient, settings: Settings, reply_token: str, user_id: str,
             texts: list[str], event_ts: float, now: Callable[[], float]) -> None:
    age = now() - event_ts if event_ts else 0
    if age > REPLY_TOKEN_SAFE_SECONDS:
        log.warning("reply token is %.0fs old and has probably expired", age)
    try:
        line.reply(reply_token, texts)
        return
    except LineApiError as exc:
        log.warning("reply failed (%s)", exc)
    except Exception as exc:
        log.error("reply failed unexpectedly: %s", exc)

    if settings.push_fallback and user_id:
        try:
            line.push(user_id, texts)  # counts toward the monthly quota
            log.info("delivered via push fallback")
        except Exception as exc:
            log.error("push fallback failed: %s", exc)
    else:
        log.warning("message not delivered (PUSH_FALLBACK is off)")


def _fmt(seconds: float | None) -> str:
    return "n/a" if seconds is None else f"{seconds:.2f}s"
