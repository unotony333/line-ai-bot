"""State in Azure Table Storage (Azurite locally): conversation memory and
webhook event de-duplication. Uses the same storage account as Functions,
so the MVP needs no extra Azure resource."""

from __future__ import annotations

import json
import logging
import time

log = logging.getLogger(__name__)

HISTORY_TABLE = "ConversationHistory"
EVENTS_TABLE = "ProcessedEvents"
MAX_STORED_CHARS_PER_MESSAGE = 2000
MAX_HISTORY_JSON_CHARS = 30000  # Table string properties cap at 64 KiB


class NullStore:
    """Used when no storage is configured: no memory, no de-duplication."""

    def mark_processed(self, event_id: str) -> bool:
        return True

    def get_history(self, user_id: str, ttl_hours: int) -> list[dict]:
        return []

    def save_history(self, user_id: str, history: list[dict]) -> None:
        pass

    def clear_history(self, user_id: str) -> None:
        pass


class TableStore:
    def __init__(self, connection_string: str):
        # Imported here so unit tests don't need the Azure SDK installed.
        from azure.data.tables import TableServiceClient

        service = TableServiceClient.from_connection_string(connection_string)
        self._history = service.create_table_if_not_exists(HISTORY_TABLE)
        self._events = service.create_table_if_not_exists(EVENTS_TABLE)

    def mark_processed(self, event_id: str) -> bool:
        """True if this is the first time we see the event."""
        from azure.core.exceptions import ResourceExistsError

        try:
            self._events.create_entity(
                {"PartitionKey": "evt", "RowKey": _safe_key(event_id), "SeenAt": time.time()}
            )
            return True
        except ResourceExistsError:
            return False

    def get_history(self, user_id: str, ttl_hours: int) -> list[dict]:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            entity = self._history.get_entity(partition_key=_safe_key(user_id), row_key="history")
        except ResourceNotFoundError:
            return []
        updated = float(entity.get("UpdatedAt") or 0)
        if time.time() - updated > ttl_hours * 3600:
            return []  # expired; next save overwrites it
        try:
            history = json.loads(entity.get("Messages") or "[]")
        except ValueError:
            return []
        return [m for m in history if m.get("role") in ("user", "assistant") and m.get("content")]

    def save_history(self, user_id: str, history: list[dict]) -> None:
        from azure.data.tables import UpdateMode

        trimmed = [
            {"role": m["role"], "content": str(m["content"])[:MAX_STORED_CHARS_PER_MESSAGE]}
            for m in history
        ]
        payload = json.dumps(trimmed, ensure_ascii=False)
        while len(payload) > MAX_HISTORY_JSON_CHARS and len(trimmed) > 2:
            trimmed = trimmed[2:]  # drop the oldest user+assistant pair
            payload = json.dumps(trimmed, ensure_ascii=False)
        self._history.upsert_entity(
            {
                "PartitionKey": _safe_key(user_id),
                "RowKey": "history",
                "Messages": payload,
                "UpdatedAt": time.time(),
            },
            mode=UpdateMode.REPLACE,
        )

    def clear_history(self, user_id: str) -> None:
        self._history.delete_entity(partition_key=_safe_key(user_id), row_key="history")


def _safe_key(value: str) -> str:
    # PartitionKey / RowKey cannot contain / \ # ? or control characters.
    return "".join(ch for ch in str(value) if ch not in "/\\#?" and ord(ch) >= 32)[:500]


def make_store(connection_string: str):
    if not connection_string:
        return NullStore()
    try:
        return TableStore(connection_string)
    except Exception as exc:
        log.error("Table Storage unavailable (%s); running without memory/de-dup", exc)
        return NullStore()
