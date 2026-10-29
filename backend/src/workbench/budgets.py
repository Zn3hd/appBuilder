"""Persistent token estimates with atomic admission checks across concurrent calls."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4


class BudgetExceededError(RuntimeError):
    pass


def positive_setting(name: str, default: int | None = None) -> int | None:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        parsed = int(value)
    except ValueError as error:
        raise ValueError(f"{name} must be a positive integer.") from error
    if parsed <= 0:
        raise ValueError(f"{name} must be a positive integer.")
    return parsed


class BudgetLedger:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "token-budget.sqlite3"

    @staticmethod
    def today() -> str:
        return datetime.now(UTC).date().isoformat()

    @contextmanager
    def connection(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, run_id TEXT NOT NULL, "
                       "provider TEXT NOT NULL, day TEXT NOT NULL, reserved INTEGER NOT NULL, charged INTEGER)")
            db.execute("CREATE INDEX IF NOT EXISTS calls_day_provider ON calls(day, provider)")
            db.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY)")
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM metadata WHERE key='legacy_usage_imported'").fetchone() is None:
                legacy = self.root / "daily-usage.json"
                if legacy.exists():
                    try:
                        usage = json.loads(legacy.read_text(encoding="utf-8"))
                        day, providers = usage["date"], usage["providers"]
                        if not isinstance(day, str) or not isinstance(providers, dict):
                            raise ValueError
                        for provider, amount in providers.items():
                            if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
                                raise ValueError
                            db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?)",
                                       (f"legacy:{provider}", "legacy", provider, day, amount, amount))
                    except (OSError, ValueError, KeyError, TypeError) as error:
                        raise BudgetExceededError("The previous daily usage record is unreadable; repair it before making model calls.") from error
                db.execute("INSERT INTO metadata VALUES ('legacy_usage_imported')")
            yield db

    def reserve(self, run_id: str, provider: str, amount: int,
                daily_cap: int | None, run_cap: int | None) -> str:
        with self.connection() as db:
            day = self.today()
            daily = db.execute("SELECT COALESCE(SUM(COALESCE(charged, reserved)), 0) FROM calls "
                               "WHERE day=? AND provider=?", (day, provider)).fetchone()[0]
            run_total = db.execute("SELECT COALESCE(SUM(COALESCE(charged, reserved)), 0) FROM calls "
                                   "WHERE run_id=?", (run_id,)).fetchone()[0]
            if daily_cap is not None and daily + amount > daily_cap:
                raise BudgetExceededError(f"{provider}: daily token budget would be exceeded "
                                          f"({daily} used/reserved + {amount} estimated; cap {daily_cap}).")
            if run_cap is not None and run_total + amount > run_cap:
                raise BudgetExceededError(f"Run token budget would be exceeded "
                                          f"({run_total} used/reserved + {amount} estimated; cap {run_cap}).")
            reservation = uuid4().hex
            db.execute("INSERT INTO calls VALUES (?, ?, ?, ?, ?, NULL)",
                       (reservation, run_id, provider, day, amount))
            return reservation

    def settle(self, reservation: str, tokens: int) -> None:
        with self.connection() as db:
            db.execute("UPDATE calls SET charged=? WHERE id=? AND charged IS NULL", (max(0, tokens), reservation))

    def totals(self) -> dict[str, dict[str, int]]:
        with self.connection() as db:
            rows = db.execute("SELECT provider, SUM(COALESCE(charged, 0)), "
                              "SUM(CASE WHEN charged IS NULL THEN reserved ELSE 0 END) "
                              "FROM calls WHERE day=? GROUP BY provider", (self.today(),)).fetchall()
        return {provider: {"tokens": charged, "reserved_tokens": reserved} for provider, charged, reserved in rows}
