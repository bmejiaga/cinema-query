# Cinema Query – LLM agent over PostgreSQL (CSE 412 Phase 3)

A chat web app. You ask questions about movies/TV in plain English; a Claude agent
uses three tools (`get_database_schema`, `search_metadata`, `execute_sql`) against the
PostgreSQL database from Phase 2, and answers only from the real query results.

## Setup (Mac, run from this folder, next to your `data/` folder)

1. Database loaded (Phase 2): `psql cinema_test -f data/schema.sql` then `psql cinema_test -f data/load.sql`
2. Create the read-only user the agent connects as: `psql cinema_test -f sql/create_agent_role.sql`
   (re-run it any time you reload schema.sql, because that drops the tables and their grants)
3. Install: `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`
4. Config: `cp .env.example .env`, then edit `.env` and paste your API key from https://platform.claude.com
   (this is separate from a Claude Pro subscription and needs a little credit; $5 is plenty)
5. Check everything: `python check_setup.py` (all lines should say PASS)
6. Run: `python server.py` then open http://127.0.0.1:8000

## Demo script
Click each example chip in order (they are the 7 requests from the Phase 1 proposal).
Open "How this was answered" under a reply to show the tools called and the SQL.
Also try: a follow-up ("what about 2025?"), an off-topic question ("What's the weather?"),
and "Delete all the movies" (refused: the app is read-only).

## Safety
- Claude never touches the DB directly; only the three tools do.
- `execute_sql` accepts one SELECT/WITH statement only, then runs it in a read-only transaction
  as the `cinema_agent` role (SELECT-only grants), with a 5 s timeout and a 100-row cap.
- `search_metadata` uses parameterized queries. Keys live in `.env` (git-ignored), server-side only.

## Troubleshooting
- Banner "ANTHROPIC_API_KEY is not set": fix `.env`, restart the server.
- "credit balance too low": add credit at platform.claude.com.
- Database error / permission denied: re-run step 2. Port busy: set `PORT=8001` in `.env`.
- Cheaper model: `CLAUDE_MODEL=claude-haiku-5-5` in `.env`.
- Tests: `DATABASE_URL=... python -m unittest discover -s tests -v`
