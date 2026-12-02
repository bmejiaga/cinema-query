from __future__ import annotations
from __future__ import annotations
"""Flask web server: serves the chat page and one JSON endpoint that runs the agent.

Credentials (ANTHROPIC_API_KEY, DATABASE_URL) are read from environment variables on the
server only; they are never sent to the browser.
"""
import logging
import os

import anthropic
from dotenv import load_dotenv
from flask import Flask, jsonify, request

load_dotenv()

from agent import DEFAULT_MODEL, friendly_api_error, run_agent  # noqa: E402
from db import DatabaseUnavailable, connect  # noqa: E402

MAX_MESSAGE_CHARS = 1000
MAX_HISTORY_MESSAGES = 12
log = logging.getLogger("cinema")


def clean_history(raw) -> list[dict]:
    """Keep only well-formed text turns, newest MAX_HISTORY_MESSAGES, starting with a user turn."""
    turns = []
    if isinstance(raw, list):
        for item in raw:
            if (
                isinstance(item, dict)
                and item.get("role") in ("user", "assistant")
                and isinstance(item.get("content"), str)
                and item["content"].strip()
            ):
                turns.append({"role": item["role"], "content": item["content"][:4000]})
    turns = turns[-MAX_HISTORY_MESSAGES:]
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    return turns


def create_app(client=None) -> Flask:
    """Build the app. Tests pass a stand-in `client`; normally it is created from ANTHROPIC_API_KEY."""
    app = Flask(__name__, static_folder="static", static_url_path="/static")
    state = {"client": client}

    def get_client():
        if state["client"] is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise RuntimeError("missing-key")
            state["client"] = anthropic.Anthropic(max_retries=2, timeout=60.0)
        return state["client"]

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/health")
    def health():
        db_ok, db_error = True, None
        try:
            with connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM title")
                cur.fetchone()
        except DatabaseUnavailable as exc:
            db_ok, db_error = False, str(exc)
        except Exception as exc:  # e.g. tables missing or no permission
            db_ok, db_error = False, f"Database check failed: {exc}".splitlines()[0]
        return jsonify(
            database=db_ok,
            database_error=db_error,
            claude_key=bool(state["client"] or os.environ.get("ANTHROPIC_API_KEY")),
            model=os.environ.get("CLAUDE_MODEL") or DEFAULT_MODEL,
        )

    @app.post("/api/chat")
    def chat():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Send a JSON body with a 'message' field."), 400
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            return jsonify(error="Please type a question first."), 400
        if len(message) > MAX_MESSAGE_CHARS:
            return jsonify(error=f"Please keep questions under {MAX_MESSAGE_CHARS} characters."), 400

        try:
            result = run_agent(get_client(), message.strip(), clean_history(body.get("history")))
            return jsonify(result)
        except RuntimeError as exc:
            if str(exc) == "missing-key":
                return jsonify(error="ANTHROPIC_API_KEY is not set. Add it to your .env file and restart the server."), 503
            raise
        except DatabaseUnavailable as exc:
            return jsonify(error=str(exc)), 503
        except anthropic.APIError as exc:
            msg, status = friendly_api_error(exc)
            log.warning("Claude API error: %s", exc)
            return jsonify(error=msg), status
        except Exception:
            log.exception("Unexpected error while answering")
            return jsonify(error="Something went wrong on the server. Check the terminal for details."), 500

    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    port = int(os.environ.get("PORT", "8000"))
    print(f"Cinema Query running at http://127.0.0.1:{port}  (Ctrl+C to stop)")
    create_app().run(host="127.0.0.1", port=port, debug=False)
