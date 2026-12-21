import base64
import hashlib
import hmac
import time

import pytest

from bot.config import Settings
from bot.line_api import LineApiError
from bot.textutil import CHUNK_LIMIT, TRUNCATION_NOTE, split_for_line, to_plain_text
from bot.webhook import extract_jobs, verify_signature
from bot import worker
from bot.worker import process_job


# --- webhook ---------------------------------------------------------------

def sign(secret: str, body: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def test_signature_valid_and_invalid():
    body = '{"events":[]}'.encode()
    assert verify_signature("s3cret", body, sign("s3cret", body))
    assert not verify_signature("s3cret", body, sign("other", body))
    assert not verify_signature("s3cret", body + b" ", sign("s3cret", body))
    assert not verify_signature("s3cret", body, None)
    assert not verify_signature("", body, sign("", body))


def _event(**overrides):
    ev = {
        "type": "message",
        "timestamp": 1_700_000_000_000,
        "source": {"type": "user", "userId": "Uabc"},
        "webhookEventId": "01EVT",
        "replyToken": "rt",
        "deliveryContext": {"isRedelivery": False},
        "message": {"type": "text", "id": "1", "text": "hi"},
    }
    ev.update(overrides)
    return ev


def test_extract_jobs_filters_events():
    payload = {
        "events": [
            _event(),
            _event(source={"type": "group", "groupId": "G1", "userId": "Uabc"}),
            _event(type="follow"),
            _event(webhookEventId="01STK", message={"type": "sticker", "id": "2"}),
            _event(replyToken=None),
        ]
    }
    jobs = extract_jobs(payload)
    assert [j["eventId"] for j in jobs] == ["01EVT", "01STK"]
    assert jobs[0]["text"] == "hi" and jobs[0]["userId"] == "Uabc"
    assert jobs[1]["messageType"] == "sticker" and jobs[1]["text"] is None


def test_extract_jobs_empty_verify_payload():
    assert extract_jobs({"destination": "U1", "events": []}) == []
    assert extract_jobs({}) == []


# --- text --------------------------------------------------------------------

def test_markdown_is_stripped():
    md = "# 標題\n\n**重點** 與 *斜體* 和 `code`\n\n- 第一點\n* 第二點\n\n---\n[官網](https://example.com)"
    out = to_plain_text(md)
    for token in ("#", "**", "`", "---"):
        assert token not in out
    assert "重點" in out and "斜體" in out and "code" in out
    assert "・第一點" in out and "・第二點" in out
    assert "官網 https://example.com" in out


def test_split_short_and_long():
    assert split_for_line("短訊息") == ["短訊息"]
    assert split_for_line("   ") == []
    para = "字" * 3000
    chunks = split_for_line(f"{para}\n\n{para}")
    assert len(chunks) == 2 and all(len(c) <= CHUNK_LIMIT for c in chunks)


def test_split_truncates_beyond_five_messages():
    chunks = split_for_line("字" * (CHUNK_LIMIT * 7))
    assert len(chunks) == 5
    assert chunks[-1].endswith(TRUNCATION_NOTE)
    assert all(len(c) <= CHUNK_LIMIT for c in chunks)


# --- worker ------------------------------------------------------------------

class FakeStore:
    def __init__(self):
        self.seen = set()
        self.histories = {}

    def mark_processed(self, event_id):
        if event_id in self.seen:
            return False
        self.seen.add(event_id)
        return True

    def get_history(self, user_id, ttl_hours):
        return list(self.histories.get(user_id, []))

    def save_history(self, user_id, history):
        self.histories[user_id] = list(history)

    def clear_history(self, user_id):
        self.histories.pop(user_id, None)


class FakeLine:
    def __init__(self, fail_reply=False):
        self.replies, self.pushes, self.loading = [], [], []
        self.fail_reply = fail_reply

    def reply(self, token, texts):
        if self.fail_reply:
            raise LineApiError(400, '{"message":"Invalid reply token"}')
        self.replies.append((token, texts))

    def push(self, user_id, texts):
        self.pushes.append((user_id, texts))

    def start_loading(self, user_id, seconds):
        self.loading.append(user_id)


def job(text="你好", **kw):
    j = {
        "eventId": kw.pop("eventId", "E1"),
        "replyToken": "RT",
        "userId": "U1",
        "timestamp": int(time.time() * 1000),
        "messageType": "text",
        "text": text,
    }
    j.update(kw)
    return j


def fake_ai(calls):
    def _ai(settings, history, text):
        calls.append((list(history), text))
        return f"**答覆**：{text}"
    return _ai


def test_answer_flow_with_memory():
    store, line, calls = FakeStore(), FakeLine(), []
    s = Settings(history_turns=2)
    assert process_job(job("第一題", eventId="A"), s, store, line, fake_ai(calls)) == "answered"
    assert process_job(job("第二題", eventId="B"), s, store, line, fake_ai(calls)) == "answered"

    assert line.loading == ["U1", "U1"]
    assert line.replies[0] == ("RT", ["答覆：第一題"])  # markdown removed
    # second call saw the first exchange as history
    assert calls[1][0] == [
        {"role": "user", "content": "第一題"},
        {"role": "assistant", "content": "**答覆**：第一題"},
    ]
    assert len(store.histories["U1"]) == 4


def test_history_is_capped():
    store, line = FakeStore(), FakeLine()
    s = Settings(history_turns=1)
    for i in range(3):
        process_job(job(f"q{i}", eventId=f"E{i}"), s, store, line, fake_ai([]))
    assert [m["content"] for m in store.histories["U1"]] == ["q2", "**答覆**：q2"]


def test_single_turn_mode_stores_nothing():
    store, line = FakeStore(), FakeLine()
    process_job(job(), Settings(history_turns=0), store, line, fake_ai([]))
    assert store.histories == {}


def test_duplicate_event_is_skipped():
    store, line, calls = FakeStore(), FakeLine(), []
    s = Settings()
    process_job(job(eventId="DUP"), s, store, line, fake_ai(calls))
    assert process_job(job(eventId="DUP"), s, store, line, fake_ai(calls)) == "duplicate"
    assert len(calls) == 1 and len(line.replies) == 1


def test_non_text_and_commands_skip_ai():
    store, line, calls = FakeStore(), FakeLine(), []
    s = Settings()
    assert process_job(job(None, eventId="1", messageType="sticker"), s, store, line, fake_ai(calls)) == "non_text"
    assert process_job(job("/myid", eventId="2"), s, store, line, fake_ai(calls)) == "myid"
    assert "U1" in line.replies[-1][1][0]
    store.histories["U1"] = [{"role": "user", "content": "x"}]
    assert process_job(job("重新開始", eventId="3"), s, store, line, fake_ai(calls)) == "reset"
    assert "U1" not in store.histories
    assert calls == [] and line.loading == []


def test_allowlist_and_length_limit():
    store, line, calls = FakeStore(), FakeLine(), []
    s = Settings(allowed_user_ids=frozenset({"Uother"}), max_input_chars=5)
    assert process_job(job("hi", eventId="1"), s, store, line, fake_ai(calls)) == "not_allowed"
    # /myid still works so testers can find their id for the allowlist
    assert process_job(job("/myid", eventId="2"), s, store, line, fake_ai(calls)) == "myid"
    s2 = Settings(max_input_chars=5)
    assert process_job(job("123456", eventId="3"), s2, store, line, fake_ai(calls)) == "too_long"
    assert calls == []


def test_ai_error_sends_apology():
    store, line = FakeStore(), FakeLine()

    def broken(settings, history, text):
        raise RuntimeError("boom")

    assert process_job(job(), Settings(), store, line, broken) == "ai_error"
    assert line.replies[0][1] == [worker.MSG_AI_ERROR]
    assert store.histories == {}


@pytest.mark.parametrize("fallback,expected_pushes", [(False, 0), (True, 1)])
def test_reply_failure_push_fallback(fallback, expected_pushes):
    store, line = FakeStore(), FakeLine(fail_reply=True)
    process_job(job(), Settings(push_fallback=fallback), store, line, fake_ai([]))
    assert len(line.pushes) == expected_pushes


def test_store_failure_does_not_block_reply():
    class BrokenStore(FakeStore):
        def mark_processed(self, event_id):
            raise ConnectionError("storage down")

        def get_history(self, user_id, ttl_hours):
            raise ConnectionError("storage down")

        def save_history(self, user_id, history):
            raise ConnectionError("storage down")

    line = FakeLine()
    assert process_job(job(), Settings(), BrokenStore(), line, fake_ai([])) == "answered"
    assert len(line.replies) == 1


# --- config ------------------------------------------------------------------

def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("LINE_DRY_RUN", "false")
    monkeypatch.setenv("AI_PROVIDER", "Anthropic")
    monkeypatch.setenv("HISTORY_TURNS", "-3")
    monkeypatch.setenv("ALLOWED_USER_IDS", " U1, U2 ,,")
    monkeypatch.setenv("AzureWebJobsStorage", "UseDevelopmentStorage=true")
    monkeypatch.delenv("STATE_STORAGE_CONNECTION", raising=False)
    s = Settings.from_env()
    assert s.dry_run is False
    assert s.ai_provider == "anthropic"
    assert s.history_turns == 0
    assert s.allowed_user_ids == frozenset({"U1", "U2"})
    assert s.storage_connection == "UseDevelopmentStorage=true"
    assert any("AI_API_KEY" in w for w in s.warnings())
