from __future__ import annotations
from __future__ import annotations
"""The three tools the LLM agent can call. Each one talks to PostgreSQL.

    get_database_schema(table=None)    -> tables, columns, keys, constraints, value hints
    search_metadata(keywords, kind)    -> titles / people / genres matching free text (with IDs)
    execute_sql(query)                 -> rows from a read-only SELECT

All queries use parameters where user text is involved. `execute_sql` additionally
passes through sqlguard and is wrapped with a row limit.
"""
import datetime
import decimal

import psycopg2

from db import connect
from sqlguard import UnsafeQuery, validate_select

MAX_ROWS = 100          # rows returned by execute_sql (one extra is fetched to detect truncation)
SEARCH_LIMIT = 10       # matches returned per kind by search_metadata


class ToolError(Exception):
    """A tool failed in a way the agent can understand and correct (bad SQL, unknown table...)."""


# --------------------------------------------------------------------------- helpers
def _jsonable(value):
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return value


def _pg_message(exc: psycopg2.Error) -> str:
    diag = getattr(exc, "diag", None)
    msg = getattr(diag, "message_primary", None) or str(exc).strip().splitlines()[0]
    hint = getattr(diag, "message_hint", None)
    return f"{msg} (hint: {hint})" if hint else msg


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --------------------------------------------------------------------------- tool 1
SCHEMA_NOTES = [
    "title.media_type is 'movie' or 'tv'. title.origin_country is filled for TV shows only (NULL for movies); "
    "it can hold several country codes, so match it with ILIKE '%JP%' rather than '='.",
    "Movies and TV shows use DIFFERENT genre names. Movies: 'Science Fiction', 'Action', 'Adventure', 'Fantasy', "
    "'Thriller', 'Horror', 'Romance'... TV: 'Sci-Fi & Fantasy', 'Action & Adventure', 'Kids', 'Reality', 'Soap'... "
    "For a question about 'sci-fi' include both 'Science Fiction' and 'Sci-Fi & Fantasy' unless the user says movies or TV only.",
    "credits.role_type is 'cast' (role_detail = character name) or 'crew' (role_detail = job, e.g. 'Director', 'Writer'). "
    "role_detail can be NULL. A person can have several credit rows on one title.",
    "title.search_category is how the title was discovered: 'popular', 'top_rated' or 'trending'. "
    "title.popularity is TMDB's popularity score; vote_average is 0-10 and unreliable when vote_count is small.",
    "The database holds only a sample (about 1,000 titles), so 'top', 'most' and 'best' always mean within this dataset.",
]


def get_database_schema(table: str | None = None) -> dict:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT table_name, column_name, data_type, character_maximum_length, is_nullable
               FROM information_schema.columns
               WHERE table_schema = 'public'
               ORDER BY table_name, ordinal_position"""
        )
        tables: dict[str, dict] = {}
        for tname, col, dtype, maxlen, nullable in cur.fetchall():
            entry = tables.setdefault(tname, {"columns": [], "constraints": []})
            type_text = f"{dtype}({maxlen})" if maxlen else dtype
            entry["columns"].append({"name": col, "type": type_text, "nullable": nullable == "YES"})

        cur.execute(
            """SELECT conrelid::regclass::text, pg_get_constraintdef(oid)
               FROM pg_constraint
               WHERE connamespace = 'public'::regnamespace AND contype IN ('p', 'f', 'c', 'u')
               ORDER BY 1, contype DESC, 2"""
        )
        for tname, definition in cur.fetchall():
            if tname in tables:
                tables[tname]["constraints"].append(definition)

        if table is not None:
            wanted = table.strip().lower()
            if wanted not in tables:
                raise ToolError(f"Unknown table '{table}'. Available tables: {', '.join(sorted(tables))}.")
            tables = {wanted: tables[wanted]}

        for tname in tables:  # table names come from the catalog above, never from the user
            cur.execute(f'SELECT count(*) FROM "{tname}"')
            tables[tname]["row_count"] = cur.fetchone()[0]

        cur.execute("SELECT genre_name FROM genre ORDER BY genre_name")
        genres = [r[0] for r in cur.fetchall()]
        cur.execute(
            """SELECT role_detail FROM credits
               WHERE role_type = 'crew' AND role_detail IS NOT NULL
               GROUP BY role_detail ORDER BY count(*) DESC LIMIT 15"""
        )
        crew_jobs = [r[0] for r in cur.fetchall()]

    return {
        "tables": tables,
        "notes": SCHEMA_NOTES,
        "value_hints": {
            "genre.genre_name": genres,
            "title.media_type": ["movie", "tv"],
            "title.search_category": ["popular", "top_rated", "trending"],
            "credits.role_type": ["cast", "crew"],
            "common crew credits.role_detail": crew_jobs,
        },
    }


# --------------------------------------------------------------------------- tool 2
def search_metadata(keywords: str, kind: str = "all") -> dict:
    kw = (keywords or "").strip()
    if not kw:
        raise ToolError("keywords must not be empty.")
    if len(kw) > 100:
        raise ToolError("keywords is too long (max 100 characters).")
    if kind not in ("all", "title", "person", "genre"):
        raise ToolError("kind must be one of: all, title, person, genre.")
    pattern = "%" + _escape_like(kw) + "%"
    out: dict = {}
    with connect() as conn, conn.cursor() as cur:
        if kind in ("all", "title"):
            cur.execute(
                """SELECT title_id, title, media_type, release_year, vote_average, popularity
                   FROM title WHERE title ILIKE %s
                   ORDER BY (lower(title) = lower(%s)) DESC, popularity DESC NULLS LAST
                   LIMIT %s""",
                (pattern, kw, SEARCH_LIMIT),
            )
            cols = [d.name for d in cur.description]
            out["titles"] = [dict(zip(cols, map(_jsonable, r))) for r in cur.fetchall()]
        if kind in ("all", "person"):
            cur.execute(
                """SELECT p.person_id, p.name, count(c.credit_id) AS credits_in_dataset
                   FROM people p JOIN credits c ON c.person_id = p.person_id
                   WHERE p.name ILIKE %s
                   GROUP BY p.person_id, p.name
                   ORDER BY (lower(p.name) = lower(%s)) DESC, credits_in_dataset DESC
                   LIMIT %s""",
                (pattern, kw, SEARCH_LIMIT),
            )
            cols = [d.name for d in cur.description]
            out["people"] = [dict(zip(cols, map(_jsonable, r))) for r in cur.fetchall()]
        if kind in ("all", "genre"):
            cur.execute(
                "SELECT genre_id, genre_name FROM genre WHERE genre_name ILIKE %s ORDER BY genre_name LIMIT %s",
                (pattern, SEARCH_LIMIT),
            )
            cols = [d.name for d in cur.description]
            out["genres"] = [dict(zip(cols, r)) for r in cur.fetchall()]
    out["total_matches"] = sum(len(v) for v in out.values() if isinstance(v, list))
    return out


# --------------------------------------------------------------------------- tool 3
def execute_sql(query: str) -> dict:
    try:
        clean = validate_select(query)
    except UnsafeQuery as exc:
        raise ToolError(str(exc)) from exc

    wrapped = f"SELECT * FROM (\n{clean}\n) AS _q LIMIT {MAX_ROWS + 1}"
    with connect() as conn, conn.cursor() as cur:
        try:
            cur.execute(wrapped)
            columns = [d.name for d in cur.description]
            rows = cur.fetchall()
        except psycopg2.Error as exc:
            raise ToolError(_pg_message(exc)) from exc

    truncated = len(rows) > MAX_ROWS
    rows = [[_jsonable(v) for v in r] for r in rows[:MAX_ROWS]]
    return {
        "sql": clean,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": truncated,
    }


# --------------------------------------------------------------------------- registry
TOOL_FUNCTIONS = {
    "get_database_schema": get_database_schema,
    "search_metadata": search_metadata,
    "execute_sql": execute_sql,
}

TOOL_DEFINITIONS = [
    {
        "name": "get_database_schema",
        "description": (
            "Returns the structure of the PostgreSQL database: every table with its columns, types, primary/foreign "
            "keys and CHECK constraints, row counts, plus important notes about the data (e.g. genre names differ "
            "between movies and TV) and the exact allowed values for genres, media types and common crew jobs. "
            "Call this before writing SQL for the first time in a conversation."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "table": {
                    "type": "string",
                    "description": "Optional. Return only this table (title, genre, title_genre, people, credits).",
                }
            },
        },
    },
    {
        "name": "search_metadata",
        "description": (
            "Finds titles, people and genres whose name contains the given text (case-insensitive) and returns their "
            "IDs and key facts. Use it to turn a name from the user's request (e.g. 'Tom Holland', 'Inception', "
            "'sci-fi') into the exact stored spelling and ID BEFORE writing SQL. Returns at most 10 matches per kind."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "keywords": {"type": "string", "description": "Text to search for, e.g. 'nolan' or 'breaking bad'."},
                "kind": {
                    "type": "string",
                    "enum": ["all", "title", "person", "genre"],
                    "description": "What to search. Defaults to all.",
                },
            },
            "required": ["keywords"],
        },
    },
    {
        "name": "execute_sql",
        "description": (
            "Runs ONE read-only PostgreSQL SELECT query (WITH ... SELECT is fine) and returns the rows. Use it for "
            "filtering, joins, aggregation (AVG, COUNT, ...), ranking and comparisons. INSERT/UPDATE/DELETE/DDL are "
            "rejected. At most 100 rows are returned, so add ORDER BY and LIMIT for 'top N' questions. If the query "
            "fails, the error message is returned so you can fix the SQL and try again."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "A single PostgreSQL SELECT statement."}},
            "required": ["query"],
        },
    },
]


def run_tool(name: str, arguments: dict) -> dict:
    """Run a tool by name. Returns {"ok": True, "data": ...} or {"ok": False, "error": "..."}.

    DatabaseUnavailable is deliberately NOT caught here: it means the server is down,
    which the web layer reports to the user directly instead of letting the model guess.
    """
    func = TOOL_FUNCTIONS.get(name)
    if func is None:
        return {"ok": False, "error": f"Unknown tool '{name}'."}
    if not isinstance(arguments, dict):
        return {"ok": False, "error": "Tool arguments must be a JSON object."}
    try:
        return {"ok": True, "data": func(**arguments)}
    except ToolError as exc:
        return {"ok": False, "error": str(exc)}
    except TypeError as exc:  # wrong / missing argument names
        return {"ok": False, "error": f"Invalid arguments for {name}: {exc}"}
