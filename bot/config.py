"""Settings read from environment variables (local.settings.json locally,
App Settings on Azure)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

PLACEHOLDER_SECRET = "dev-secret-change-me"
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high")


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    # LINE
    channel_secret: str = ""
    channel_access_token: str = ""
    dry_run: bool = True

    # AI
    ai_provider: str = "echo"          # echo | anthropic | openai
    ai_api_key: str = ""
    ai_model: str = ""
    ai_base_url: str = ""
    ai_max_tokens: int = 800
    ai_token_param: str = "max_completion_tokens"  # openai-compatible only
    ai_reasoning_effort: str = ""      # openai-compatible only: none|minimal|low|medium|high
    ai_timeout_seconds: int = 40
    ai_retries: int = 1

    # Safety
    safety_keywords: bool = True

    # Behaviour
    history_turns: int = 6             # 0 = single-turn, nothing stored
    history_ttl_hours: int = 24
    max_input_chars: int = 1000
    allowed_user_ids: frozenset[str] = field(default_factory=frozenset)
    loading_seconds: int = 30
    push_fallback: bool = False

    # Storage (falls back to the Functions storage account)
    storage_connection: str = ""

    @staticmethod
    def from_env() -> "Settings":
        allowed = frozenset(
            u.strip() for u in _str("ALLOWED_USER_IDS").split(",") if u.strip()
        )
        return Settings(
            channel_secret=_str("LINE_CHANNEL_SECRET"),
            channel_access_token=_str("LINE_CHANNEL_ACCESS_TOKEN"),
            dry_run=_bool("LINE_DRY_RUN", True),
            ai_provider=_str("AI_PROVIDER", "echo").lower() or "echo",
            ai_api_key=_str("AI_API_KEY"),
            ai_model=_str("AI_MODEL"),
            ai_base_url=_str("AI_BASE_URL"),
            ai_max_tokens=_int("AI_MAX_TOKENS", 800),
            ai_token_param=_str("AI_TOKEN_PARAM", "max_completion_tokens"),
            ai_reasoning_effort=_str("AI_REASONING_EFFORT").lower(),
            ai_timeout_seconds=_int("AI_TIMEOUT_SECONDS", 40),
            ai_retries=max(0, _int("AI_RETRIES", 1)),
            safety_keywords=_bool("SAFETY_KEYWORDS", True),
            history_turns=max(0, _int("HISTORY_TURNS", 6)),
            history_ttl_hours=max(1, _int("HISTORY_TTL_HOURS", 24)),
            max_input_chars=max(1, _int("MAX_INPUT_CHARS", 1000)),
            allowed_user_ids=allowed,
            loading_seconds=_int("LOADING_SECONDS", 30),
            push_fallback=_bool("PUSH_FALLBACK", False),
            storage_connection=_str("STATE_STORAGE_CONNECTION")
            or _str("AzureWebJobsStorage"),
        )

    def warnings(self) -> list[str]:
        """Human-readable configuration problems, logged at startup."""
        out: list[str] = []
        if not self.channel_secret:
            out.append("LINE_CHANNEL_SECRET 未設定，所有 webhook 請求都會被拒絕。")
        if not self.dry_run:
            if self.channel_secret == PLACEHOLDER_SECRET:
                out.append("已關閉 LINE_DRY_RUN，但 LINE_CHANNEL_SECRET 仍是範例值，請填入真正的 Channel secret。")
            if not self.channel_access_token:
                out.append("已關閉 LINE_DRY_RUN，但 LINE_CHANNEL_ACCESS_TOKEN 未設定，無法回覆訊息。")
        if self.ai_provider in ("anthropic", "openai") and not self.ai_api_key:
            out.append(f"AI_PROVIDER={self.ai_provider}，但 AI_API_KEY 未設定。")
        if self.ai_provider == "openai" and not self.ai_model:
            out.append("AI_PROVIDER=openai 時必須設定 AI_MODEL。")
        if self.ai_provider not in ("echo", "anthropic", "openai"):
            out.append(f"不支援的 AI_PROVIDER：{self.ai_provider}（可用 echo / anthropic / openai）。")
        if self.ai_reasoning_effort and self.ai_reasoning_effort not in REASONING_EFFORTS:
            out.append(
                f"AI_REASONING_EFFORT={self.ai_reasoning_effort} 不是常見值（可用 {' / '.join(REASONING_EFFORTS)}）。"
            )
        if self.ai_timeout_seconds > 50:
            out.append("AI_TIMEOUT_SECONDS 超過 50 秒，LINE 的 reply token 約 1 分鐘就失效，回覆可能送不出去。")
        if not self.safety_keywords:
            out.append("SAFETY_KEYWORDS 已關閉，緊急關鍵字不會回固定訊息。")
        if self.history_turns > 0 and not self.storage_connection:
            out.append("找不到儲存體連線字串，對話記憶與事件去重將停用。")
        return out
