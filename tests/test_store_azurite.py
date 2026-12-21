"""Runs only when Azurite is listening on 127.0.0.1:10002 (Table service)."""

import socket
import uuid

import pytest


def _azurite_running() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 10002), timeout=0.5):
            return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _azurite_running(), reason="Azurite not running")


def test_table_store_roundtrip():
    from bot.store import TableStore

    store = TableStore("UseDevelopmentStorage=true")
    user = "Utest" + uuid.uuid4().hex
    event = "01T" + uuid.uuid4().hex

    assert store.mark_processed(event) is True
    assert store.mark_processed(event) is False

    assert store.get_history(user, ttl_hours=24) == []
    history = [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "嗨！"}]
    store.save_history(user, history)
    assert store.get_history(user, ttl_hours=24) == history

    store.clear_history(user)
    assert store.get_history(user, ttl_hours=24) == []
