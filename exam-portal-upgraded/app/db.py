"""Database access layer.

Design choices (kept deliberately simple and explainable):

* One short-lived sqlite3 connection per operation. Connections are cheap in
  SQLite, and this makes every service call thread-safe without any pooling
  machinery. The web layer, the API and the tests all go through the same
  `Database` object.
* WAL journal mode so readers do not block the single writer, foreign keys
  enforced on every connection, and a generous busy_timeout so concurrent
  booking attempts queue briefly instead of erroring.
* Write transactions use BEGIN IMMEDIATE: the write lock is taken up front,
  which serialises writers and avoids "database is locked" failures halfway
  through a multi-statement transaction (the classic SQLite upgrade deadlock).
"""
import os
import sqlite3
from contextlib import contextmanager

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema.sql")


class Database:
    def __init__(self, path: str):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("PRAGMA busy_timeout = 10000")
        return con

    @contextmanager
    def read(self):
        """Connection for read-only work."""
        con = self.connect()
        try:
            yield con
        finally:
            con.close()

    @contextmanager
    def write(self):
        """Connection inside a BEGIN IMMEDIATE transaction.

        Commits on clean exit, rolls back on any exception. Services perform
        a whole business operation (state change + audit + notification)
        inside one of these blocks so it is all-or-nothing.
        """
        con = self.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def init_schema(self) -> None:
        """Create tables/indexes/triggers if they do not exist (idempotent)."""
        with open(SCHEMA_PATH, "r", encoding="utf-8") as fh:
            schema_sql = fh.read()
        con = self.connect()
        try:
            con.executescript(schema_sql)
            con.commit()
        finally:
            con.close()
