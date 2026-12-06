"""An outer transaction must own the first nested write and its rollback."""

import sqlite3

import pytest

from chipcoin.storage.db import LockedSQLiteConnection, sqlite_transaction


def test_outer_transaction_rolls_back_nested_first_write() -> None:
    connection = sqlite3.connect(":memory:", check_same_thread=False, factory=LockedSQLiteConnection)
    connection.execute("CREATE TABLE observations(value INTEGER)")
    statements: list[str] = []
    connection.set_trace_callback(statements.append)
    try:
        with pytest.raises(RuntimeError, match="injected failure"):
            with sqlite_transaction(connection, phase="outer"):
                assert connection.in_transaction
                with sqlite_transaction(connection, phase="inner"):
                    connection.execute("INSERT INTO observations(value) VALUES (7)")
                raise RuntimeError("injected failure")
        assert connection.execute("SELECT value FROM observations").fetchall() == []
        controls = [statement.strip().upper() for statement in statements
                    if statement.strip().upper() in {"BEGIN", "COMMIT", "ROLLBACK"}]
        assert controls == ["BEGIN", "ROLLBACK"]
    finally:
        connection.close()


def test_existing_transaction_remains_owned_by_caller() -> None:
    connection = sqlite3.connect(":memory:", check_same_thread=False, factory=LockedSQLiteConnection)
    connection.execute("CREATE TABLE observations(value INTEGER)")
    try:
        connection.execute("BEGIN")
        with sqlite_transaction(connection, phase="inner"):
            connection.execute("INSERT INTO observations(value) VALUES (9)")
        assert connection.in_transaction
        connection.rollback()
        assert connection.execute("SELECT value FROM observations").fetchall() == []
    finally:
        connection.close()
