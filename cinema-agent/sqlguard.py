from __future__ import annotations
from __future__ import annotations
"""Safety checks for SQL that the LLM agent wants to run.

This is one of several layers. The database itself is the real guard: the app
connects as a read-only role, inside a read-only transaction, with a statement
timeout. This module rejects obviously unsafe SQL early (with a clear message the
agent can learn from) and removes comments so the query can be safely wrapped.
"""
import re


class UnsafeQuery(ValueError):
    """Raised when a query is not an acceptable single read-only SELECT."""


MAX_QUERY_CHARS = 4000

# Statements / keywords that change data or schema (checked outside of string literals).
_FORBIDDEN_WORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|merge|into|lock)\b",
    re.IGNORECASE,
)
# Functions that read files, sleep, or interfere with the server.
_FORBIDDEN_FUNCS = re.compile(
    r"\b(pg_sleep\w*|pg_read_\w+|pg_ls_\w+|pg_stat_file|lo_\w+|dblink\w*|"
    r"pg_terminate_backend|pg_cancel_backend|pg_reload_conf|set_config|pg_advisory\w*)\b",
    re.IGNORECASE,
)


def _scan(sql: str):
    """Walk the SQL once and return (code_only, clean).

    code_only: comments removed and string literals / quoted identifiers blanked,
               so keyword checks cannot be fooled by text inside quotes.
    clean:     comments removed, literals kept intact (this is what we execute).
    """
    code, clean = [], []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if ch == "-" and nxt == "-":  # line comment
            j = sql.find("\n", i)
            i = n if j == -1 else j
            code.append(" ")
            clean.append(" ")
            continue

        if ch == "/" and nxt == "*":  # block comment (these nest in PostgreSQL)
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            if depth:
                raise UnsafeQuery("Unterminated /* comment.")
            code.append(" ")
            clean.append(" ")
            i = j
            continue

        if ch in ("'", '"'):  # string literal or quoted identifier
            # E'...' strings treat backslash as an escape character.
            backslash_escapes = (
                ch == "'" and i > 0 and sql[i - 1] in "eE"
                and (i < 2 or not (sql[i - 2].isalnum() or sql[i - 2] == "_"))
            )
            j = i + 1
            while True:
                if j >= n:
                    raise UnsafeQuery("Unterminated quoted string or identifier.")
                if backslash_escapes and sql[j] == "\\":
                    j += 2
                    continue
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:  # doubled quote = escaped quote
                        j += 2
                        continue
                    break
                j += 1
            clean.append(sql[i:j + 1])
            code.append(ch * 2)
            i = j + 1
            continue

        if ch == "$":  # dollar-quoted string: $$...$$ or $tag$...$tag$
            m = re.match(r"\$[A-Za-z_]*\$", sql[i:])
            if m:
                tag = m.group(0)
                end = sql.find(tag, i + len(tag))
                if end == -1:
                    raise UnsafeQuery("Unterminated dollar-quoted string.")
                clean.append(sql[i:end + len(tag)])
                code.append("''")
                i = end + len(tag)
                continue

        code.append(ch)
        clean.append(ch)
        i += 1
    return "".join(code), "".join(clean)


def _strip_trailing_semicolons(text: str) -> str:
    text = text.strip()
    while text.endswith(";"):
        text = text[:-1].rstrip()
    return text


def validate_select(sql: str) -> str:
    """Return the cleaned query if it is a single read-only SELECT, else raise UnsafeQuery."""
    if not isinstance(sql, str) or not sql.strip():
        raise UnsafeQuery("The query is empty.")
    if len(sql) > MAX_QUERY_CHARS:
        raise UnsafeQuery(f"The query is too long (limit {MAX_QUERY_CHARS} characters).")

    code, clean = _scan(sql)
    code = _strip_trailing_semicolons(code)
    clean = _strip_trailing_semicolons(clean)
    if not code:
        raise UnsafeQuery("The query is empty.")

    if ";" in code:
        raise UnsafeQuery("Only one SQL statement is allowed per call.")

    first = re.match(r"\s*\(*\s*(\w+)", code)
    if not first or first.group(1).lower() not in ("select", "with"):
        raise UnsafeQuery("Only SELECT queries are allowed (the database is read-only).")

    bad = _FORBIDDEN_WORDS.search(code)
    if bad:
        raise UnsafeQuery(
            f"The keyword '{bad.group(1).upper()}' is not allowed: this tool only reads data."
        )
    bad = _FORBIDDEN_FUNCS.search(code)
    if bad:
        raise UnsafeQuery(f"The function '{bad.group(1)}' is not allowed.")
    return clean
