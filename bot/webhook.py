"""Webhook side: verify LINE's signature and turn events into queue jobs.

This runs inside the HTTP trigger, which must answer LINE quickly,
so nothing here calls the network.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from typing import Any

log = logging.getLogger(__name__)


def verify_signature(channel_secret: str, body: bytes, signature: str | None) -> bool:
    """X-Line-Signature = Base64(HMAC-SHA256(channel_secret, raw_body))."""
    if not channel_secret or not signature:
        return False
    mac = hmac.new(channel_secret.encode("utf-8"), body, hashlib.sha256).digest()
    expected = base64.b64encode(mac).decode("ascii")
    return hmac.compare_digest(expected, signature.strip())


def extract_jobs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep only message events from 1:1 chats that we can reply to.

    Group/room chats, follows, unfollows, postbacks, etc. are skipped in the MVP.
    """
    jobs: list[dict[str, Any]] = []
    for event in payload.get("events") or []:
        event_type = event.get("type")
        source = event.get("source") or {}
        if event_type != "message":
            log.info("skip event type=%s", event_type)
            continue
        if source.get("type") != "user":
            log.info("skip message from source type=%s (MVP handles 1:1 only)", source.get("type"))
            continue
        reply_token = event.get("replyToken")
        user_id = source.get("userId")
        if not reply_token or not user_id:
            continue

        message = event.get("message") or {}
        delivery = event.get("deliveryContext") or {}
        jobs.append(
            {
                "eventId": event.get("webhookEventId") or message.get("id"),
                "replyToken": reply_token,
                "userId": user_id,
                "timestamp": event.get("timestamp"),
                "messageType": message.get("type"),
                "text": message.get("text") if message.get("type") == "text" else None,
                "isRedelivery": bool(delivery.get("isRedelivery", False)),
            }
        )
    return jobs
