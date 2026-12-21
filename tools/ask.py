"""Talk to the AI directly with the same prompt, safety keywords and settings
as the bot — for tuning prompts and running a question bank.
No Functions runtime, Azurite or LINE needed.

Usage (from the project folder, venv activated):
  python tools/ask.py                         # interactive chat, /reset to clear
  python tools/ask.py --file tools/questions_sample.txt
      -> answers every line (one question per line) and writes results_<time>.csv
  python tools/ask.py --file tools/questions_sample.txt --delay 4
      -> waits 4 s between questions (free models are rate-limited per minute)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_settings_into_env(path: Path) -> None:
    if not path.exists():
        sys.exit(f"找不到 {path}。請先把 local.settings.sample.json 複製成 local.settings.json。")
    for key, value in json.loads(path.read_text(encoding="utf-8")).get("Values", {}).items():
        os.environ.setdefault(key, str(value))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--file", help="question bank: one question per line, # for comments")
    p.add_argument("--settings", default=str(ROOT / "local.settings.json"))
    p.add_argument("--delay", type=float, default=0, help="seconds to wait between questions")
    args = p.parse_args()

    load_settings_into_env(Path(args.settings))
    from bot import safety
    from bot.ai import AIError, AIResult, generate
    from bot.config import Settings
    from bot.textutil import AI_TRUNCATED_NOTE, split_for_line, to_plain_text

    settings = Settings.from_env()
    for w in settings.warnings():
        print("設定提醒：", w)
    print(
        f"AI_PROVIDER={settings.ai_provider} AI_MODEL={settings.ai_model or '(預設)'} "
        f"AI_MAX_TOKENS={settings.ai_max_tokens} "
        f"AI_REASONING_EFFORT={settings.ai_reasoning_effort or '(未設定)'}\n"
    )

    def ask(history: list, q: str) -> tuple[str, str, AIResult | None, float]:
        """Returns (reply, source, ai_result, seconds), same logic as the bot."""
        t0 = time.time()
        if settings.safety_keywords:
            kind = safety.classify(q)
            if kind:
                return safety.message_for(kind), f"safety_{kind}", None, time.time() - t0
        result = generate(settings, history, q)
        text = to_plain_text(result.text)
        if result.truncated:
            text += AI_TRUNCATED_NOTE
        return "\n".join(split_for_line(text)), "ai", result, time.time() - t0

    if args.file:
        questions = [
            line.strip()
            for line in Path(args.file).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        out = ROOT / f"results_{datetime.now():%Y%m%d_%H%M%S}.csv"
        counts: dict[str, int] = {}
        with out.open("w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig: Excel 開啟不亂碼
            writer = csv.writer(f)
            writer.writerow([
                "#", "question", "answer", "seconds", "chars", "source",
                "finish_reason", "output_tokens", "reasoning_tokens", "attempts", "error",
            ])
            for i, q in enumerate(questions, 1):
                if i > 1 and args.delay:
                    time.sleep(args.delay)
                try:
                    answer, source, r, secs = ask([], q)  # each question independent
                    status = source
                    if r and r.truncated:
                        status = "ai_truncated"
                    counts[status] = counts.get(status, 0) + 1
                    writer.writerow([
                        i, q, answer, f"{secs:.2f}", len(answer), status,
                        r.finish_reason if r else "", r.output_tokens if r else "",
                        r.reasoning_tokens if r else "", r.attempts if r else "", "",
                    ])
                    print(f"[{i}/{len(questions)}] {status:<16} {secs:5.1f}s  {q[:40]}")
                except AIError as e:
                    counts["error"] = counts.get("error", 0) + 1
                    writer.writerow([i, q, "", "", "", "error", "", "", "", "", str(e)])
                    print(f"[{i}/{len(questions)}] ERROR {e}")
        summary = "、".join(f"{k} {v}" for k, v in sorted(counts.items()))
        print(f"\n統計：{summary}\n結果已寫入 {out}")
        return

    history: list = []
    print("輸入問題開始對話；/reset 清除前文；Ctrl+C 離開。")
    while True:
        try:
            q = input("\n你：").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not q:
            continue
        if q == "/reset":
            history = []
            print("（已清除前文）")
            continue
        try:
            answer, source, r, secs = ask(history, q)
        except AIError as e:
            print(f"（錯誤）{e}")
            continue
        tag = "固定訊息" if source.startswith("safety") else "AI"
        print(f"{tag}（{secs:.1f}s）：{answer}")
        history += [{"role": "user", "content": q}, {"role": "assistant", "content": answer}]
        history = history[-settings.history_turns * 2:] if settings.history_turns else []


if __name__ == "__main__":
    main()
