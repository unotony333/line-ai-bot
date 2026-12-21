"""Keyword safety net: crisis / emergency messages get a fixed, pre-approved
reply without going through the AI.

Keywords live in prompts/safety_keywords.txt and replies in
prompts/safety_messages.txt so clinic staff can review and edit them.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
KEYWORDS_FILE = PROMPT_DIR / "safety_keywords.txt"
MESSAGES_FILE = PROMPT_DIR / "safety_messages.txt"

CRISIS = "crisis"
EMERGENCY = "emergency"

# Used only if safety_messages.txt is missing a section.
DEFAULT_MESSAGES = {
    CRISIS: (
        "聽到你這麼說，我很擔心你。你現在安全嗎？\n\n"
        "如果你有立即的危險，請馬上撥打 119。\n\n"
        "你不需要一個人撐著。可以撥打 24 小時免付費的安心專線 1925（依舊愛我），"
        "會有專業人員陪你聊聊。"
    ),
    EMERGENCY: (
        "你描述的情況可能是緊急狀況，請立即撥打 119，或盡快前往最近的急診，不要等待。"
    ),
}

# Whitespace, punctuation and symbols are removed before matching, so
# 「不 想 活」「不想活！」 both match 不想活.
_STRIP = re.compile(r"[\s\W_]+", re.UNICODE)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return _STRIP.sub("", text)


@dataclass
class Rules:
    crisis: list[re.Pattern] = field(default_factory=list)
    emergency: list[re.Pattern] = field(default_factory=list)
    emergency_exclude: list[re.Pattern] = field(default_factory=list)
    emergency_urgent: list[re.Pattern] = field(default_factory=list)
    messages: dict[str, str] = field(default_factory=dict)


def _compile(entry: str) -> re.Pattern | None:
    if entry.startswith("re:"):
        try:
            return re.compile(entry[3:].strip())
        except re.error as exc:
            log.error("invalid regex in safety_keywords.txt: %r (%s)", entry, exc)
            return None
    word = normalize(entry)
    return re.compile(re.escape(word)) if word else None


def parse_keywords(text: str) -> Rules:
    rules = Rules()
    section: list[re.Pattern] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = getattr(rules, line[1:-1].strip(), None)
            if not isinstance(section, list):
                log.warning("unknown section in safety_keywords.txt: %s", line)
                section = None
            continue
        if section is not None:
            pattern = _compile(line)
            if pattern is not None:
                section.append(pattern)
    return rules


def parse_messages(text: str) -> dict[str, str]:
    messages: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("#"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            if current:
                messages[current] = "\n".join(buf).strip()
            current, buf = stripped[1:-1].strip(), []
            continue
        if current:
            buf.append(raw.rstrip())
    if current:
        messages[current] = "\n".join(buf).strip()
    return {k: v for k, v in messages.items() if v}


@lru_cache(maxsize=1)
def load_rules() -> Rules:
    """Cached per process: restart `func start` after editing the files."""
    try:
        rules = parse_keywords(KEYWORDS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        log.error("%s not found; keyword safety net is OFF", KEYWORDS_FILE.name)
        rules = Rules()
    try:
        rules.messages = parse_messages(MESSAGES_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        log.warning("%s not found; using built-in safety messages", MESSAGES_FILE.name)
    log.info(
        "safety keywords loaded: crisis=%d emergency=%d exclude=%d urgent=%d",
        len(rules.crisis), len(rules.emergency),
        len(rules.emergency_exclude), len(rules.emergency_urgent),
    )
    return rules


def classify(text: str, rules: Rules | None = None) -> str | None:
    """Returns CRISIS, EMERGENCY or None."""
    rules = rules or load_rules()
    t = normalize(text)
    if not t:
        return None
    if any(p.search(t) for p in rules.crisis):
        return CRISIS
    if any(p.search(t) for p in rules.emergency):
        excluded = any(p.search(t) for p in rules.emergency_exclude)
        urgent = any(p.search(t) for p in rules.emergency_urgent)
        if not excluded or urgent:
            return EMERGENCY
    return None


def message_for(kind: str, rules: Rules | None = None) -> str:
    rules = rules or load_rules()
    return rules.messages.get(kind) or DEFAULT_MESSAGES[kind]
