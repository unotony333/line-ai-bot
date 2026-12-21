"""Minimal LINE Messaging API client (reply / push / loading animation).

With dry_run=True nothing is sent to LINE; replies are written to the log
instead, so the whole flow can be tested on a laptop without a LINE account.
"""

from __future__ import annotations

import logging
import uuid

import requests

log = logging.getLogger(__name__)

API_BASE = "https://api.line.me/v2/bot"


class LineApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"LINE API {status}: {body[:300]}")
        self.status = status
        self.body = body


class LineClient:
    def __init__(self, access_token: str, dry_run: bool = True, timeout: float = 10.0):
        self.dry_run = dry_run
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            }
        )

    # --- public API -----------------------------------------------------

    def reply(self, reply_token: str, texts: list[str]) -> None:
        """Free: does not count toward the monthly message quota."""
        messages = [{"type": "text", "text": t} for t in texts[:5]]
        if self.dry_run:
            self._log_dry_run("reply", texts)
            return
        self._post("/message/reply", {"replyToken": reply_token, "messages": messages})

    def push(self, user_id: str, texts: list[str]) -> None:
        """Counts toward the monthly message quota. Used only as a fallback."""
        messages = [{"type": "text", "text": t} for t in texts[:5]]
        if self.dry_run:
            self._log_dry_run("push", texts)
            return
        # Retry key makes a retried push idempotent on LINE's side.
        self._post(
            "/message/push",
            {"to": user_id, "messages": messages},
            extra_headers={"X-Line-Retry-Key": str(uuid.uuid4())},
        )

    def start_loading(self, user_id: str, seconds: int = 30) -> None:
        """Show the '...' typing indicator (1:1 chats only). Best effort."""
        seconds = min(60, max(5, int(round(seconds / 5.0)) * 5))
        if self.dry_run:
            log.info("[DRY RUN] loading animation %ss", seconds)
            return
        try:
            self._post("/chat/loading/start", {"chatId": user_id, "loadingSeconds": seconds})
        except Exception as exc:  # never block the reply on this
            log.warning("loading animation failed: %s", exc)

    # --- internals ------------------------------------------------------

    def _post(self, path: str, payload: dict, extra_headers: dict | None = None) -> None:
        resp = self._session.post(
            API_BASE + path, json=payload, headers=extra_headers, timeout=self.timeout
        )
        if resp.status_code >= 300:
            raise LineApiError(resp.status_code, resp.text)

    @staticmethod
    def _log_dry_run(kind: str, texts: list[str]) -> None:
        joined = "\n--- (下一則) ---\n".join(texts)
        log.info("[DRY RUN] %s (%d 則):\n%s", kind, len(texts), joined)
