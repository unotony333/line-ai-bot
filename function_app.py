"""Azure Functions entry point (Python v2 programming model).

  POST /api/callback  LINE webhook: verify signature -> enqueue -> 200 at once
  queue line-events   worker: loading animation -> AI -> reply
  GET  /api/health    quick check that the app is up and which mode it runs in

Note: no `from __future__ import annotations` here — the Functions worker
inspects these type hints at load time and needs real types, not strings.
"""

import json
import logging
import typing

import azure.functions as func

from bot.config import Settings
from bot.line_api import LineClient
from bot.store import NullStore, make_store
from bot.webhook import extract_jobs, verify_signature
from bot.worker import process_job

QUEUE_NAME = "line-events"
STORAGE_SETTING = "AzureWebJobsStorage"

# The Azure SDK logs every HTTP request at INFO; keep the console readable.
logging.getLogger("azure").setLevel(logging.WARNING)

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

# --- lazily created, reused across invocations on the same instance -----

_settings: Settings | None = None
_line: LineClient | None = None
_store = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings.from_env()
        for warning in _settings.warnings():
            logging.warning("CONFIG: %s", warning)
        logging.info(
            "LINE bot ready: dry_run=%s ai=%s history_turns=%s allowlist=%d users",
            _settings.dry_run, _settings.ai_provider, _settings.history_turns,
            len(_settings.allowed_user_ids),
        )
    return _settings


def get_line() -> LineClient:
    global _line
    if _line is None:
        s = get_settings()
        _line = LineClient(s.channel_access_token, dry_run=s.dry_run)
    return _line


def get_store():
    global _store
    if _store is None or isinstance(_store, NullStore):
        # Retry each time while storage is unavailable (e.g. Azurite started late).
        _store = make_store(get_settings().storage_connection)
    return _store


# --- functions -------------------------------------------------------------


@app.route(route="callback", methods=["POST"])
@app.queue_output(arg_name="out", queue_name=QUEUE_NAME, connection=STORAGE_SETTING)
def line_callback(req: func.HttpRequest, out: func.Out[typing.List[str]]) -> func.HttpResponse:
    settings = get_settings()
    body = req.get_body()
    signature = req.headers.get("x-line-signature")

    if not settings.channel_secret:
        logging.error("LINE_CHANNEL_SECRET is not set")
        return func.HttpResponse("server not configured", status_code=500)
    if not verify_signature(settings.channel_secret, body, signature):
        logging.warning("rejected request with invalid signature")
        return func.HttpResponse("invalid signature", status_code=401)

    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except ValueError:
        return func.HttpResponse("bad request", status_code=400)

    jobs = extract_jobs(payload)
    if jobs:
        out.set([json.dumps(job, ensure_ascii=False) for job in jobs])
        logging.info("queued %d job(s): %s", len(jobs), [j["eventId"] for j in jobs])
    # LINE's "Verify" button sends an empty events list; it just needs a 200.
    return func.HttpResponse("OK", status_code=200)


@app.queue_trigger(arg_name="msg", queue_name=QUEUE_NAME, connection=STORAGE_SETTING)
def line_worker(msg: func.QueueMessage) -> None:
    try:
        job = json.loads(msg.get_body().decode("utf-8"))
    except ValueError:
        logging.error("dropping malformed queue message id=%s", msg.id)
        return
    process_job(job, get_settings(), get_store(), get_line())


@app.route(route="health", methods=["GET"])
def health(req: func.HttpRequest) -> func.HttpResponse:
    s = get_settings()
    info = {
        "status": "ok",
        "dryRun": s.dry_run,
        "aiProvider": s.ai_provider,
        "historyTurns": s.history_turns,
        "configWarnings": s.warnings(),
    }
    return func.HttpResponse(
        json.dumps(info, ensure_ascii=False), mimetype="application/json", status_code=200
    )
