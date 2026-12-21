"""Make AI output fit LINE: plain text, <=5000 chars per bubble, <=5 bubbles."""

from __future__ import annotations

import re

# LINE text messages allow 5000 characters; stay well below to leave room
# for characters LINE counts as two (e.g. some emoji).
CHUNK_LIMIT = 4500
MAX_MESSAGES = 5
TRUNCATION_NOTE = "…（內容過長，已截斷）"
# Appended when the AI itself stopped mid-answer (hit its token limit).
AI_TRUNCATED_NOTE = "…\n\n（回覆被截斷了。可以回覆「繼續」看後面的內容，或把問題問得更具體一些。）"

_FENCE = re.compile(r"```[^\n]*\n?")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_BOLD = re.compile(r"(\*\*|__)(.+?)\1", re.DOTALL)
_ITALIC_STAR = re.compile(r"(?<![\*\w])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\*\w])")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_BULLET = re.compile(r"^(\s*)[\*\-+]\s+", re.MULTILINE)
_HR = re.compile(r"^\s*([-*_]\s*){3,}$", re.MULTILINE)
_BLANKS = re.compile(r"\n{3,}")


def to_plain_text(text: str) -> str:
    """Safety net in case the model ignores 'no Markdown' in the prompt."""
    t = text.replace("\r\n", "\n")
    t = _FENCE.sub("", t)
    t = _HEADING.sub("", t)
    t = _BOLD.sub(r"\2", t)
    t = _ITALIC_STAR.sub(r"\1", t)
    t = _INLINE_CODE.sub(r"\1", t)
    t = _LINK.sub(r"\1 \2", t)
    t = _HR.sub("", t)
    t = _BULLET.sub(r"\1・", t)
    t = _BLANKS.sub("\n\n", t)
    return t.strip()


def split_for_line(text: str, limit: int = CHUNK_LIMIT, max_messages: int = MAX_MESSAGES) -> list[str]:
    """Split on paragraph / line boundaries where possible."""
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()

    if len(chunks) > max_messages:
        chunks = chunks[:max_messages]
        last = chunks[-1]
        room = limit - len(TRUNCATION_NOTE)
        chunks[-1] = last[:room].rstrip() + TRUNCATION_NOTE
    return chunks
