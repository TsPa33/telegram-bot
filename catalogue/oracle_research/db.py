"""Read-only MySQL session layer (defence layers 1, 2, 6, 7).

* Dedicated identity from ORACLE_RESEARCH_MYSQL_*; root/admin and non-loopback
  hosts are refused; database must be td1q2018.
* Every session: SET SESSION TRANSACTION READ ONLY, START TRANSACTION READ ONLY,
  verified @@transaction_read_only = 1, max_execution_time, sql_select_limit.
* Connection is always rolled back and closed.
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from dataclasses import dataclass

from . import DATABASE

NORMAL_TIMEOUT_MS = 5000
DEEP_TIMEOUT_MS = 30000
INTERNAL_TIMEOUT_MS = 15000


class DatabaseUnavailable(RuntimeError):
    pass


class QueryFailed(RuntimeError):
    def __init__(self, code, message, mysql_errno=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.mysql_errno = mysql_errno


def settings() -> dict:
    names = ("HOST", "PORT", "USER", "PASSWORD", "DATABASE")
    values = {n: os.environ.get("ORACLE_RESEARCH_MYSQL_" + n, "") for n in names}
    if any(not values[n] for n in names):
        raise DatabaseUnavailable("Research database access not configured")
    if values["HOST"] not in ("127.0.0.1", "localhost"):
        raise DatabaseUnavailable("Loopback database connection required")
    if values["USER"].casefold() in ("root", "admin", "mysql.sys", "mysql.session"):
        raise DatabaseUnavailable("Dedicated read-only database identity required")
    if values["DATABASE"] != DATABASE:
        raise DatabaseUnavailable("Unexpected database")
    try:
        port = int(values["PORT"])
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise DatabaseUnavailable("Invalid database port") from None
    return dict(host=values["HOST"], port=port, user=values["USER"],
                password=values["PASSWORD"], database=values["DATABASE"])


@dataclass
class QueryResult:
    columns: list
    rows: list
    truncated: bool
    execute_ms: float
    fetch_ms: float

    @property
    def total_ms(self):
        return round(self.execute_ms + self.fetch_ms, 3)


class Session:
    """One read-only transaction. Use via ``read_only_session``."""

    def __init__(self, connection):
        self.connection = connection
        self.timeout_ms = None
        self.select_limit = None
        self.statements = 0

    def configure(self, timeout_ms: int, select_limit: int | None):
        with self.connection.cursor() as cur:
            if timeout_ms != self.timeout_ms:
                cur.execute("SET SESSION max_execution_time=%s", (int(timeout_ms),))
                self.timeout_ms = timeout_ms
            limit = "DEFAULT" if select_limit is None else str(int(select_limit))
            if select_limit != self.select_limit:
                cur.execute("SET SESSION sql_select_limit=" + limit)
                self.select_limit = select_limit

    def query(self, sql: str, args=None, *, max_rows: int = 200000,
              timeout_ms: int = INTERNAL_TIMEOUT_MS, select_limit: int | None = None,
              tuples: bool = False) -> QueryResult:
        import pymysql
        self.configure(timeout_ms, select_limit)
        cursor_class = pymysql.cursors.Cursor if tuples else pymysql.cursors.DictCursor
        started = time.perf_counter()
        try:
            with self.connection.cursor(cursor_class) as cur:
                cur.execute(sql, args)
                executed = time.perf_counter()
                rows = cur.fetchmany(max_rows + 1)
                columns = [d[0] for d in (cur.description or [])]
        except pymysql.err.MySQLError as error:
            errno = error.args[0] if error.args and isinstance(error.args[0], int) else None
            code = {3024: "timeout", 1142: "privilege_denied", 1143: "privilege_denied",
                    1044: "privilege_denied", 1227: "privilege_denied", 1792: "read_only_transaction",
                    1064: "syntax_error", 1054: "unknown_column", 1146: "unknown_table",
                    1226: "resource_limit", 1203: "resource_limit", 1040: "resource_limit"}.get(errno, "query_failed")
            message = str(error.args[1]) if len(error.args) > 1 else type(error).__name__
            raise QueryFailed(code, message[:300], errno) from None
        fetched = time.perf_counter()
        self.statements += 1
        truncated = len(rows) > max_rows
        return QueryResult(columns=columns, rows=list(rows[:max_rows]), truncated=truncated,
                           execute_ms=round((executed - started) * 1000, 3),
                           fetch_ms=round((fetched - executed) * 1000, 3))

    def scalar(self, sql, args=None, **kw):
        result = self.query(sql, args, max_rows=1, tuples=True, **kw)
        return result.rows[0][0] if result.rows else None


def _connect(cfg):
    import pymysql
    return pymysql.connect(**cfg, charset="utf8mb4", autocommit=False, connect_timeout=5,
                           read_timeout=40, write_timeout=10, cursorclass=pymysql.cursors.DictCursor,
                           client_flag=0, local_infile=False)


@contextmanager
def read_only_session(connect=None):
    cfg = settings() if connect is None else None
    try:
        connection = connect() if connect else _connect(cfg)
    except DatabaseUnavailable:
        raise
    except Exception as error:  # never leak DSN / password
        raise DatabaseUnavailable("Research database unavailable: " + type(error).__name__) from None
    session = Session(connection)
    try:
        with connection.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute("SELECT @@transaction_read_only AS ro, @@session.transaction_read_only AS sro")
            row = cur.fetchone()
            values = list(row.values()) if isinstance(row, dict) else list(row)
            if any(int(v) != 1 for v in values):
                raise DatabaseUnavailable("Read-only transaction not enforced")
        yield session
    finally:
        try:
            connection.rollback()
        finally:
            connection.close()
