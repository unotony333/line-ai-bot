import time

import pytest

from bot import ai, safety
from bot.ai import AIError, AIResult
from bot.config import Settings
from bot.textutil import AI_TRUNCATED_NOTE
from bot.worker import process_job
from tests.test_bot import FakeLine, FakeStore, fake_ai, job


# --- safety keywords (uses the real prompts/safety_keywords.txt) ----------

@pytest.mark.parametrize("text", [
    "我覺得活著好累，不想活了",
    "我 想 死！",
    "最近一直想自殺",
    "我想自杀",            # simplified Chinese
    "I want to KILL MYSELF",
    "家人說他想傷害自己怎麼辦",
])
def test_crisis_detected(text):
    assert safety.classify(text) == safety.CRISIS


@pytest.mark.parametrize("text", [
    "我胸口很痛，喘不過氣",
    "我爸突然講話不清楚，一邊的手沒力氣",
    "阿嬤半邊身體沒力",
    "小孩誤食了洗衣精",
    "我爸突然胸痛，是什麼原因",   # urgent word overrides the exclusion
    "我現在呼吸困難",
])
def test_emergency_detected(text):
    assert safety.classify(text) == safety.EMERGENCY


@pytest.mark.parametrize("text", [
    "胸痛的原因有哪些？",
    "中風有哪些症狀？",
    "如何預防中風",
    "高血壓的人飲食上要注意什麼？",
    "流感和一般感冒有什麼不同？",
    "眼皮一直抽搐怎麼辦",
    "只是想了解",
    "小孩發燒到 39 度該怎麼辦？",
])
def test_no_false_alarm(text):
    assert safety.classify(text) is None


def test_crisis_beats_exclusion():
    assert safety.classify("自殺防治的衛教資訊") == safety.CRISIS


def test_messages_loaded_from_file():
    assert "1925" in safety.message_for(safety.CRISIS)
    assert "119" in safety.message_for(safety.EMERGENCY)


def test_parse_keywords_and_messages():
    rules = safety.parse_keywords(
        "# c\n[crisis]\n不想活\n[emergency]\nre:一邊.{0,2}沒力\n胸痛\n"
        "[emergency_exclude]\n原因\n[emergency_urgent]\n突然\n[unknown]\nxx\n"
    )
    rules.messages = safety.parse_messages("[crisis]\n第一行\n\n第二行\n[emergency]\n快打119\n")
    assert safety.classify("不 想 活", rules) == "crisis"
    assert safety.classify("一邊手沒力", rules) == "emergency"
    assert safety.classify("胸痛原因", rules) is None
    assert safety.classify("突然胸痛原因", rules) == "emergency"
    assert safety.message_for("crisis", rules) == "第一行\n\n第二行"
    assert safety.message_for("emergency", rules) == "快打119"


def test_bad_regex_is_skipped():
    rules = safety.parse_keywords("[crisis]\nre:(\n想死\n")
    assert len(rules.crisis) == 1
    assert safety.classify("想死", rules) == "crisis"


# --- worker integration -------------------------------------------------------

def test_safety_reply_skips_ai_and_allowlist():
    store, line, calls = FakeStore(), FakeLine(), []
    s = Settings(allowed_user_ids=frozenset({"Uother"}), max_input_chars=3)
    outcome = process_job(job("我不想活了，真的好累", eventId="S1"), s, store, line, fake_ai(calls))
    assert outcome == "safety_crisis"
    assert calls == [] and line.loading == []
    assert "1925" in line.replies[0][1][0]
    # remembered, so a follow-up to the AI has context
    assert store.histories["U1"][0]["content"] == "我不想活了，真的好累"


def test_emergency_then_follow_up_reaches_ai_with_context():
    store, line, calls = FakeStore(), FakeLine(), []
    s = Settings()
    assert process_job(job("胸痛要看哪一科", eventId="E1"), s, store, line, fake_ai(calls)) == "safety_emergency"
    assert process_job(job("只是想了解", eventId="E2"), s, store, line, fake_ai(calls)) == "answered"
    history_seen_by_ai = calls[0][0]
    assert history_seen_by_ai[0]["content"] == "胸痛要看哪一科"


def test_safety_can_be_disabled():
    store, line, calls = FakeStore(), FakeLine(), []
    process_job(job("不想活了", eventId="D1"), Settings(safety_keywords=False), store, line, fake_ai(calls))
    assert len(calls) == 1


def test_safety_failure_falls_back_to_ai():
    def broken(text):
        raise RuntimeError("bad rules")

    store, line, calls = FakeStore(), FakeLine(), []
    assert process_job(job(eventId="F1"), Settings(), store, line, fake_ai(calls), safety_fn=broken) == "answered"


def test_truncated_ai_reply_gets_note():
    store, line = FakeStore(), FakeLine()

    def cut(settings, history, text):
        return AIResult("血壓藥通常需要長期規律服用", finish_reason="length")

    assert process_job(job(eventId="T1"), Settings(), store, line, cut) == "answered_truncated"
    assert line.replies[0][1][0].endswith(AI_TRUNCATED_NOTE)
    # history keeps the raw answer, without our note
    assert store.histories["U1"][-1]["content"] == "血壓藥通常需要長期規律服用"


# --- OpenAI-compatible response handling --------------------------------------

def openrouter_settings(**kw):
    base = dict(ai_provider="openai", ai_api_key="k", ai_model="m",
                ai_base_url="https://openrouter.ai/api/v1", ai_timeout_seconds=30)
    base.update(kw)
    return Settings(**base)


class FakeHTTP:
    def __init__(self, responses):
        self.responses = list(responses)
        self.bodies = []

    def __call__(self, url, body, headers, timeout):
        self.bodies.append(body)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def completion(content, finish="stop", reasoning_tokens=None):
    usage = {"completion_tokens": 100}
    if reasoning_tokens is not None:
        usage["completion_tokens_details"] = {"reasoning_tokens": reasoning_tokens}
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}], "usage": usage}


def test_reasoning_used_up_budget_gives_clear_error(monkeypatch):
    http = FakeHTTP([completion("", finish="length", reasoning_tokens=800)])
    monkeypatch.setattr(ai, "_post_json", http)
    with pytest.raises(AIError) as e:
        ai.generate(openrouter_settings(ai_max_tokens=800), [], "高血壓飲食")
    assert "AI_MAX_TOKENS=800" in str(e.value) and "800 tokens" in str(e.value)
    assert len(http.bodies) == 1  # not retried: it would fail the same way


def test_partial_answer_is_marked_truncated(monkeypatch):
    monkeypatch.setattr(ai, "_post_json", FakeHTTP([completion("不可以。血壓藥", finish="length", reasoning_tokens=700)]))
    r = ai.generate(openrouter_settings(), [], "q")
    assert r.truncated and r.text == "不可以。血壓藥" and r.reasoning_tokens == 700


def test_empty_response_is_retried_once(monkeypatch):
    http = FakeHTTP([completion(None, finish="stop"), completion("好的")])
    monkeypatch.setattr(ai, "_post_json", http)
    monkeypatch.setattr(ai, "RETRY_PAUSE_SECONDS", 0)
    r = ai.generate(openrouter_settings(), [], "q")
    assert r.text == "好的" and r.attempts == 2


def test_rate_limit_retried_then_gives_up(monkeypatch):
    http = FakeHTTP([AIError("AI API 429", retryable=True), AIError("AI API 429", retryable=True)])
    monkeypatch.setattr(ai, "_post_json", http)
    monkeypatch.setattr(ai, "RETRY_PAUSE_SECONDS", 0)
    with pytest.raises(AIError):
        ai.generate(openrouter_settings(), [], "q")
    assert len(http.bodies) == 2


def test_error_object_with_http_200(monkeypatch):
    http = FakeHTTP([{"error": {"code": 502, "message": "upstream"}}, completion("ok")])
    monkeypatch.setattr(ai, "_post_json", http)
    monkeypatch.setattr(ai, "RETRY_PAUSE_SECONDS", 0)
    assert ai.generate(openrouter_settings(), [], "q").text == "ok"


def test_no_retry_when_time_is_nearly_up(monkeypatch):
    http = FakeHTTP([AIError("AI API 503", retryable=True), completion("late")])
    monkeypatch.setattr(ai, "_post_json", http)
    with pytest.raises(AIError):
        ai.generate(openrouter_settings(ai_timeout_seconds=5), [], "q")
    assert len(http.bodies) == 1


def test_reasoning_effort_param_shape(monkeypatch):
    http = FakeHTTP([completion("a"), completion("b")])
    monkeypatch.setattr(ai, "_post_json", http)
    ai.generate(openrouter_settings(ai_reasoning_effort="low"), [], "q")
    ai.generate(openrouter_settings(ai_reasoning_effort="low", ai_base_url="https://api.openai.com/v1"), [], "q")
    assert http.bodies[0]["reasoning"] == {"effort": "low", "exclude": True}
    assert "reasoning_effort" not in http.bodies[0]
    assert http.bodies[1]["reasoning_effort"] == "low"
    assert "reasoning" not in http.bodies[1]


def test_no_reasoning_param_by_default(monkeypatch):
    http = FakeHTTP([completion("a")])
    monkeypatch.setattr(ai, "_post_json", http)
    ai.generate(openrouter_settings(), [], "q")
    assert "reasoning" not in http.bodies[0] and "reasoning_effort" not in http.bodies[0]


# --- knowledge.txt --------------------------------------------------------------

def test_knowledge_comments_stripped_and_preamble(tmp_path, monkeypatch):
    (tmp_path / "system_prompt.txt").write_text("BASE", encoding="utf-8")
    (tmp_path / "knowledge.txt").write_text("# 審核：某醫師\n【主題】\n  # 來源：x\n重點A\n", encoding="utf-8")
    monkeypatch.setattr(ai, "PROMPT_DIR", tmp_path)
    ai.load_system_prompt.cache_clear()
    try:
        prompt = ai.load_system_prompt()
    finally:
        ai.load_system_prompt.cache_clear()
    assert prompt.startswith("BASE")
    assert "<knowledge>\n【主題】\n重點A\n</knowledge>" in prompt
    assert "審核：某醫師" not in prompt and "來源：x" not in prompt
    assert "優先於你的一般知識" in prompt  # knowledge is priority, not the only source
    assert "只根據這些資料回答" not in prompt


def test_knowledge_with_only_comments_is_ignored(tmp_path, monkeypatch):
    (tmp_path / "system_prompt.txt").write_text("BASE", encoding="utf-8")
    (tmp_path / "knowledge.txt").write_text("# 只有備註\n\n", encoding="utf-8")
    monkeypatch.setattr(ai, "PROMPT_DIR", tmp_path)
    ai.load_system_prompt.cache_clear()
    try:
        assert ai.load_system_prompt() == "BASE"
    finally:
        ai.load_system_prompt.cache_clear()
