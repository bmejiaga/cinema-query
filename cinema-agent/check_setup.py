from __future__ import annotations
from __future__ import annotations
"""Run this before the demo:  python check_setup.py
Checks the database, the three tools, and (if a key is set) a live Claude call."""
import os
import sys

from dotenv import load_dotenv

load_dotenv()

import tools  # noqa: E402
from db import DatabaseUnavailable, connect  # noqa: E402

failed = False


def report(ok, label, detail=""):
    global failed
    failed = failed or not ok
    print(("PASS  " if ok else "FAIL  ") + label + (f"  ({detail})" if detail else ""))


try:
    with connect() as conn, conn.cursor() as cur:
        counts = {}
        for t in ("title", "genre", "title_genre", "people", "credits"):
            cur.execute(f"SELECT count(*) FROM {t}")
            counts[t] = cur.fetchone()[0]
    report(True, "Database connection (read-only user)", ", ".join(f"{k}={v}" for k, v in counts.items()))
    report(all(v > 0 for v in counts.values()), "All 5 tables have data")
except DatabaseUnavailable as e:
    report(False, "Database connection", str(e))
except Exception as e:
    report(False, "Database tables", str(e))

if not failed:
    r = tools.run_tool("get_database_schema", {})
    report(r["ok"], "Tool get_database_schema", f"{len(r['data']['tables'])} tables" if r["ok"] else r["error"])
    r = tools.run_tool("search_metadata", {"keywords": "Nolan"})
    report(r["ok"], "Tool search_metadata", "ok" if r["ok"] else r["error"])
    r = tools.run_tool("execute_sql", {"query": "SELECT count(*) AS n FROM title"})
    report(r["ok"], "Tool execute_sql (SELECT)", f"n={r['data']['rows'][0][0]}" if r["ok"] else r["error"])
    r = tools.run_tool("execute_sql", {"query": "DELETE FROM title"})
    report(not r["ok"], "Tool execute_sql refuses DELETE")

key = os.environ.get("ANTHROPIC_API_KEY")
if not key:
    report(False, "ANTHROPIC_API_KEY is set", "add it to .env")
else:
    try:
        import anthropic
        from agent import DEFAULT_MODEL, run_agent

        model = os.environ.get("CLAUDE_MODEL", DEFAULT_MODEL)
        out = run_agent(anthropic.Anthropic(), "How many titles are in the database?", model=model)
        used = [s["tool"] for s in out["steps"]]
        report(bool(used), f"Live Claude call ({model}) used tools", ", ".join(used))
        print("      Answer:", out["answer"][:200])
    except Exception as e:
        report(False, "Live Claude call", f"{type(e).__name__}: {e}")

print("\nAll good - start the app with: python server.py" if not failed else "\nFix the FAIL lines above, then run this again.")
sys.exit(1 if failed else 0)
