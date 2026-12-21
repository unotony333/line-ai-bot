"""Send a fake LINE webhook to the local Function — no LINE account needed.

Usage (from the project folder, with `func start` running):
  python tools/send_test_event.py "你好"
  python tools/send_test_event.py "/myid"
  python tools/send_test_event.py --sticker          # non-text message
  python tools/send_test_event.py --verify           # same as LINE's Verify button
  python tools/send_test_event.py --bad-signature "x" # should be rejected (401)

The signature is computed with LINE_CHANNEL_SECRET from local.settings.json,
exactly the way LINE does it. Uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = "http://localhost:7071/api/callback"
DEFAULT_USER = "U" + "0" * 31 + "1"  # fake userId with LINE's format


def load_secret(settings_path: Path) -> str:
    if not settings_path.exists():
        sys.exit(f"找不到 {settings_path}。請先把 local.settings.sample.json 複製成 local.settings.json。")
    values = json.loads(settings_path.read_text(encoding="utf-8")).get("Values", {})
    secret = values.get("LINE_CHANNEL_SECRET", "")
    if not secret:
        sys.exit("local.settings.json 的 LINE_CHANNEL_SECRET 是空的。")
    return secret


def build_payload(text: str | None, user_id: str, sticker: bool, verify: bool) -> dict:
    if verify:
        return {"destination": "U" + "f" * 32, "events": []}
    now_ms = int(time.time() * 1000)
    message = (
        {"type": "sticker", "id": str(now_ms), "packageId": "446", "stickerId": "1988"}
        if sticker
        else {"type": "text", "id": str(now_ms), "text": text or ""}
    )
    return {
        "destination": "U" + "f" * 32,
        "events": [
            {
                "type": "message",
                "mode": "active",
                "timestamp": now_ms,
                "source": {"type": "user", "userId": user_id},
                "webhookEventId": "01TEST" + secrets.token_hex(10).upper(),
                "deliveryContext": {"isRedelivery": False},
                "replyToken": secrets.token_hex(16),
                "message": message,
            }
        ],
    }


def main() -> None:
    p = argparse.ArgumentParser(description="Send a signed fake LINE webhook event")
    p.add_argument("text", nargs="?", default="你好", help="message text")
    p.add_argument("--url", default=DEFAULT_URL)
    p.add_argument("--user", default=DEFAULT_USER, help="fake LINE userId")
    p.add_argument("--settings", default=str(ROOT / "local.settings.json"))
    p.add_argument("--sticker", action="store_true", help="send a sticker instead of text")
    p.add_argument("--verify", action="store_true", help="send an empty events list")
    p.add_argument("--bad-signature", action="store_true", help="send a wrong signature")
    args = p.parse_args()

    secret = load_secret(Path(args.settings))
    body = json.dumps(
        build_payload(args.text, args.user, args.sticker, args.verify), ensure_ascii=False
    ).encode("utf-8")
    signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    if args.bad_signature:
        signature = "invalid" + signature[7:]

    req = urllib.request.Request(
        args.url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Line-Signature": signature},
    )
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status, text = resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode(errors="replace")
    except urllib.error.URLError as e:
        sys.exit(f"連不到 {args.url}：{e.reason}\n請確認另一個視窗的 `func start` 正在執行。")
    elapsed_ms = (time.time() - started) * 1000
    print(f"HTTP {status} ({elapsed_ms:.0f} ms): {text}")
    if status == 200 and not args.verify:
        print("已送出。AI 的回覆會出現在 `func start` 視窗的 log 裡（[DRY RUN] reply ...）。")


if __name__ == "__main__":
    main()
