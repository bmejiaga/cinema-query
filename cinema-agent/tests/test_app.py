from __future__ import annotations
"""Automated tests for Cinema Query.

Run from the project folder (needs the database loaded and DATABASE_URL set):

    python -m unittest discover -s tests -v

What is real: PostgreSQL, the three tools, the SQL safety checks, the agent loop and the Flask routes.
What is a stand-in: the Claude API. `ScriptedClaude` below plays back a fixed sequence of Claude
responses so the loop can be tested without an API key or network. It is test scaffolding only and is
never used by the application itself. Live Claude calls are checked by `python check_setup.py`.
"""
import os
import sys
import unittest
from types import SimpleNamespace

import anthropic
import psycopg2

try:  # the Anthropic SDK's HTTP library is named differently across SDK versions
    import httpx2 as httpx
except ImportError:
    import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import run_agent  # noqa: E402
from db import DatabaseUnavailable, connect  # noqa: E402
from server import clean_history, create_app  # noqa: E402
from sqlguard import UnsafeQuery, validate_select  # noqa: E402
from tools import TOOL_DEFINITIONS, execute_sql, get_database_schema, run_tool, search_metadata  # noqa: E402


# --------------------------------------------------------------------------- stand-in for Claude
def text(t):
    return SimpleNamespace(type="text", text=t)


def tool_use(name, **args):
    return SimpleNamespace(type="tool_use", id=f"toolu_{name}", name=name, input=args)


def reply(*blocks, stop="tool_use"):
    return SimpleNamespace(stop_reason=stop, content=list(blocks))


class ScriptedClaude:
    """Plays back prepared responses; records every request so tests can inspect what the agent sent."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.requests = []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})  # snapshot: the agent keeps appending
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def db_count(sql, *params):
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()[0]


# --------------------------------------------------------------------------- SQL guard
class SqlGuardTests(unittest.TestCase):
    def test_accepts_selects(self):
        for sql in [
            "SELECT 1",
            "select * from title;",
            "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
            "SELECT title FROM title WHERE title = 'Delete Me; DROP TABLE x' -- a comment",
            "SELECT \"title\" AS \"update\" FROM title",
            "SELECT 1 /* nested /* comment */ still comment */",
        ]:
            with self.subTest(sql=sql):
                validate_select(sql)

    def test_rejects_writes_and_tricks(self):
        for sql in [
            "",
            "   ",
            "DELETE FROM title",
            "INSERT INTO genre VALUES (99, 'x')",
            "UPDATE title SET title = 'x'",
            "DROP TABLE title",
            "SELECT 1; DELETE FROM title",
            "SELECT * INTO newtable FROM title",
            "WITH d AS (DELETE FROM title RETURNING *) SELECT * FROM d",
            "SELECT * FROM title FOR UPDATE",
            "SELECT pg_sleep(10)",
            "SELECT pg_read_file('/etc/passwd')",
            "COPY title TO '/tmp/x'",
            "SELECT 1 -- it's\n; DROP TABLE title -- that's",
            "EXPLAIN ANALYZE SELECT 1",
            "SELECT 'unterminated",
        ]:
            with self.subTest(sql=sql):
                with self.assertRaises(UnsafeQuery):
                    validate_select(sql)

    def test_comments_removed_so_wrapping_is_safe(self):
        self.assertNotIn("--", validate_select("SELECT 1 -- trailing note"))


# --------------------------------------------------------------------------- database-level safety
class DatabaseSafetyTests(unittest.TestCase):
    """Even if the SQL guard were bypassed, PostgreSQL itself must refuse writes."""

    def test_connection_is_read_only(self):
        with connect() as conn, conn.cursor() as cur:
            with self.assertRaises(psycopg2.errors.ReadOnlySqlTransaction):
                cur.execute("INSERT INTO genre VALUES (9999, 'Should Not Exist')")

    def test_data_unchanged_after_attempted_writes(self):
        before = db_count("SELECT count(*) FROM title")
        for sql in ["DELETE FROM title", "UPDATE title SET title = 'x'", "DROP TABLE title"]:
            result = run_tool("execute_sql", {"query": sql})
            self.assertFalse(result["ok"])
        self.assertEqual(db_count("SELECT count(*) FROM title"), before)

    def test_unavailable_database_is_reported(self):
        old = os.environ["DATABASE_URL"]
        os.environ["DATABASE_URL"] = old.rsplit(":", 1)[0] + ":1/nope"  # nothing listens on port 1
        try:
            with self.assertRaises(DatabaseUnavailable):
                with connect():
                    pass
        finally:
            os.environ["DATABASE_URL"] = old


# --------------------------------------------------------------------------- tools
class ToolTests(unittest.TestCase):
    def test_schema_lists_all_five_tables_with_real_counts(self):
        s = get_database_schema()
        self.assertEqual(set(s["tables"]), {"title", "genre", "title_genre", "people", "credits"})
        self.assertEqual(s["tables"]["title"]["row_count"], db_count("SELECT count(*) FROM title"))
        self.assertTrue(any("FOREIGN KEY" in c for c in s["tables"]["credits"]["constraints"]))
        self.assertIn("Science Fiction", s["value_hints"]["genre.genre_name"])

    def test_schema_single_table_and_unknown_table(self):
        self.assertEqual(list(get_database_schema("genre")["tables"]), ["genre"])
        self.assertFalse(run_tool("get_database_schema", {"table": "users"})["ok"])

    def test_search_people_titles_genres(self):
        self.assertIn("Christopher Nolan", [p["name"] for p in search_metadata("christopher nolan")["people"]])
        self.assertEqual(search_metadata("inception", "title")["titles"][0]["title"], "Inception")
        self.assertTrue(search_metadata("fiction", "genre")["genres"])

    def test_search_handles_wildcards_and_empty(self):
        self.assertEqual(search_metadata("%")["total_matches"], 0)  # '%' is searched literally
        self.assertFalse(run_tool("search_metadata", {"keywords": "  "})["ok"])

    def test_execute_sql_matches_independent_query(self):
        r = execute_sql("SELECT count(*) AS n FROM title WHERE media_type = 'tv'")
        self.assertEqual(r["rows"][0][0], db_count("SELECT count(*) FROM title WHERE media_type = 'tv'"))

    def test_execute_sql_limit_order_and_truncation(self):
        r = execute_sql("SELECT credit_id FROM credits ORDER BY credit_id DESC")
        self.assertEqual(r["row_count"], 100)
        self.assertTrue(r["truncated"])
        ids = [row[0] for row in r["rows"]]
        self.assertEqual(ids, sorted(ids, reverse=True))

    def test_execute_sql_errors_are_readable(self):
        r = run_tool("execute_sql", {"query": "SELECT nope FROM title"})
        self.assertFalse(r["ok"])
        self.assertIn("nope", r["error"])

    def test_unknown_tool_and_bad_arguments(self):
        self.assertFalse(run_tool("drop_everything", {})["ok"])
        self.assertFalse(run_tool("execute_sql", {"sql": "SELECT 1"})["ok"])

    def test_tool_definitions_are_valid(self):
        self.assertGreaterEqual(len(TOOL_DEFINITIONS), 3)
        for t in TOOL_DEFINITIONS:
            self.assertEqual(t["input_schema"]["type"], "object")


# --------------------------------------------------------------------------- agent loop
class AgentTests(unittest.TestCase):
    NOLAN_SQL = (
        "SELECT t.title, t.release_year FROM title t JOIN credits c ON c.title_id = t.title_id "
        "JOIN people p ON p.person_id = c.person_id WHERE p.name = 'Christopher Nolan' "
        "AND c.role_type = 'crew' AND c.role_detail = 'Director' AND t.media_type = 'movie' ORDER BY t.release_year"
    )

    def test_full_flow_schema_search_sql_answer(self):
        claude = ScriptedClaude(
            reply(tool_use("get_database_schema")),
            reply(tool_use("search_metadata", keywords="Christopher Nolan", kind="person")),
            reply(tool_use("execute_sql", query=self.NOLAN_SQL)),
            reply(text("Christopher Nolan directed 8 movies in this dataset."), stop="end_turn"),
        )
        out = run_agent(claude, "List movies directed by Christopher Nolan")
        self.assertEqual([s["tool"] for s in out["steps"]], ["get_database_schema", "search_metadata", "execute_sql"])
        self.assertTrue(all(s["ok"] for s in out["steps"]))
        expected = db_count(
            "SELECT count(*) FROM title t JOIN credits c ON c.title_id=t.title_id JOIN people p ON p.person_id=c.person_id "
            "WHERE p.name='Christopher Nolan' AND c.role_type='crew' AND c.role_detail='Director' AND t.media_type='movie'"
        )
        self.assertEqual(out["table"]["row_count"], expected)
        self.assertGreater(expected, 0)
        # the model really received each tool result (and the tools were offered to it)
        self.assertIn("Science Fiction", claude.requests[1]["messages"][-1]["content"][0]["content"])      # schema result
        self.assertIn("Christopher Nolan", claude.requests[2]["messages"][-1]["content"][0]["content"])    # search result
        self.assertIn("The Dark Knight", claude.requests[3]["messages"][-1]["content"][0]["content"])      # SQL result
        self.assertEqual(claude.requests[3]["messages"][-1]["content"][0]["type"], "tool_result")
        self.assertEqual({t["name"] for t in claude.requests[0]["tools"]}, {"get_database_schema", "search_metadata", "execute_sql"})

    def test_sql_error_is_returned_to_model_and_retry_works(self):
        claude = ScriptedClaude(
            reply(tool_use("execute_sql", query="SELECT titel FROM title LIMIT 1")),
            reply(tool_use("execute_sql", query="SELECT title FROM title LIMIT 1")),
            reply(text("Here is one title."), stop="end_turn"),
        )
        out = run_agent(claude, "Show me a title")
        self.assertEqual([s["ok"] for s in out["steps"]], [False, True])
        error_result = claude.requests[1]["messages"][-1]["content"][0]
        self.assertTrue(error_result.get("is_error"))
        self.assertIn("titel", error_result["content"])
        self.assertEqual(out["table"]["row_count"], 1)

    def test_total_does_not_replace_the_list_table(self):
        claude = ScriptedClaude(
            reply(tool_use("execute_sql", query="SELECT title FROM title ORDER BY title_id LIMIT 5")),
            reply(tool_use("execute_sql", query="SELECT count(*) FROM title")),
            reply(text("There are many titles; the first five are shown."), stop="end_turn"),
        )
        out = run_agent(claude, "List some titles and how many there are")
        self.assertEqual(out["table"]["row_count"], 5)

    def test_later_list_replaces_earlier_table(self):
        claude = ScriptedClaude(
            reply(tool_use("execute_sql", query="SELECT title FROM title LIMIT 5")),
            reply(tool_use("execute_sql", query="SELECT genre_name FROM genre LIMIT 3")),
            reply(text("Genres."), stop="end_turn"),
        )
        out = run_agent(claude, "Genres?")
        self.assertEqual(out["table"]["columns"], ["genre_name"])

    def test_write_attempt_blocked_and_data_intact(self):
        before = db_count("SELECT count(*) FROM people")
        claude = ScriptedClaude(
            reply(tool_use("execute_sql", query="DELETE FROM people")),
            reply(text("I can only read data, not delete it."), stop="end_turn"),
        )
        out = run_agent(claude, "Delete all people")
        self.assertFalse(out["steps"][0]["ok"])
        self.assertIsNone(out["table"])
        self.assertEqual(db_count("SELECT count(*) FROM people"), before)

    def test_empty_result_gives_no_table_and_a_note(self):
        claude = ScriptedClaude(
            reply(tool_use("execute_sql", query="SELECT title FROM title WHERE title = 'No Such Movie'")),
            reply(text("No titles matched."), stop="end_turn"),
        )
        out = run_agent(claude, "Find No Such Movie")
        self.assertIsNone(out["table"])
        self.assertIn("matched no rows", claude.requests[1]["messages"][-1]["content"][0]["content"])

    def test_gives_up_gracefully_after_too_many_steps(self):
        claude = ScriptedClaude(*[reply(tool_use("execute_sql", query="SELECT 1")) for _ in range(20)])
        out = run_agent(claude, "loop forever")
        self.assertIn("could not finish", out["answer"])
        self.assertLessEqual(len(claude.requests), 8)

    def test_history_is_passed_to_claude(self):
        claude = ScriptedClaude(reply(text("ok"), stop="end_turn"))
        run_agent(claude, "and TV shows?", history=[{"role": "user", "content": "movies?"}, {"role": "assistant", "content": "82"}])
        self.assertEqual(len(claude.requests[0]["messages"]), 3)

    def test_long_text_is_shortened_for_model_but_not_for_ui(self):
        claude = ScriptedClaude(
            reply(tool_use("execute_sql", query="SELECT overview FROM title WHERE overview IS NOT NULL ORDER BY length(overview) DESC LIMIT 1")),
            reply(text("done"), stop="end_turn"),
        )
        out = run_agent(claude, "longest overview")
        sent = claude.requests[1]["messages"][-1]["content"][0]["content"]
        self.assertIn("…", sent)
        self.assertGreater(len(out["table"]["rows"][0][0]), 200)


# --------------------------------------------------------------------------- web layer
def api_error(cls, status):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message="boom", response=httpx.Response(status, request=req), body=None)


class ServerTests(unittest.TestCase):
    def client_with(self, *responses):
        return create_app(ScriptedClaude(*responses)).test_client()

    def test_index_and_health(self):
        c = self.client_with()
        self.assertIn(b"Cinema Query", c.get("/").data)
        h = c.get("/api/health").get_json()
        self.assertTrue(h["database"])
        self.assertNotIn("DATABASE_URL", str(h))
        self.assertNotIn("sk-ant", str(h))

    def test_chat_returns_answer_table_and_steps(self):
        c = self.client_with(
            reply(tool_use("execute_sql", query="SELECT genre_name FROM genre ORDER BY genre_name LIMIT 3")),
            reply(text("Three genres."), stop="end_turn"),
        )
        r = c.post("/api/chat", json={"message": "list 3 genres"})
        body = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(body["answer"], "Three genres.")
        self.assertEqual(body["table"]["columns"], ["genre_name"])
        self.assertEqual(len(body["table"]["rows"]), 3)

    def test_input_validation(self):
        c = self.client_with()
        self.assertEqual(c.post("/api/chat", data="not json").status_code, 400)
        self.assertEqual(c.post("/api/chat", json={"message": "   "}).status_code, 400)
        self.assertEqual(c.post("/api/chat", json={"message": "x" * 1001}).status_code, 400)
        self.assertEqual(c.post("/api/chat", json={"message": 5}).status_code, 400)

    def test_history_is_sanitised(self):
        turns = clean_history([{"role": "assistant", "content": "stray"}, {"role": "system", "content": "x"},
                               {"role": "user", "content": "hi"}, 7, {"role": "assistant", "content": "hello"}])
        self.assertEqual([t["role"] for t in turns], ["user", "assistant"])

    def test_missing_api_key(self):
        old = os.environ.pop("ANTHROPIC_API_KEY", None)
        try:
            r = create_app().test_client().post("/api/chat", json={"message": "hi"})
            self.assertEqual(r.status_code, 503)
            self.assertIn("ANTHROPIC_API_KEY", r.get_json()["error"])
        finally:
            if old:
                os.environ["ANTHROPIC_API_KEY"] = old

    def test_claude_api_errors_become_friendly_messages(self):
        cases = [(anthropic.AuthenticationError, 401, "key was rejected"),
                 (anthropic.RateLimitError, 429, "rate-limiting"),
                 (anthropic.NotFoundError, 404, "model name")]
        for cls, status, snippet in cases:
            with self.subTest(cls=cls.__name__):
                r = self.client_with(api_error(cls, status)).post("/api/chat", json={"message": "hi"})
                self.assertIn(snippet, r.get_json()["error"])
                self.assertNotIn("Traceback", r.get_data(as_text=True))

    def test_database_down_is_reported_not_guessed(self):
        old = os.environ["DATABASE_URL"]
        os.environ["DATABASE_URL"] = old.rsplit(":", 1)[0] + ":1/nope"
        try:
            c = self.client_with(reply(tool_use("execute_sql", query="SELECT 1")))
            r = c.post("/api/chat", json={"message": "hi"})
            self.assertEqual(r.status_code, 503)
            self.assertIn("Cannot connect to PostgreSQL", r.get_json()["error"])
            self.assertFalse(c.get("/api/health").get_json()["database"])
        finally:
            os.environ["DATABASE_URL"] = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
