import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from workbench.schemas import (
    WorkspacePlanResponse,
    WorkspaceResponse,
    WorkspaceTaskResponse,
    WorkspaceTaskStatus,
)


class DuplicateWorkspaceError(Exception):
    pass


class DuplicatePlanError(Exception):
    pass


class WorkspaceNotFoundError(Exception):
    pass


class PlanNotFoundError(Exception):
    pass


def default_data_dir() -> Path:
    configured_dir = os.environ.get("AI_WORKBENCH_DATA_DIR")
    if configured_dir:
        return Path(configured_dir).expanduser()

    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "AIWorkbench"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "AIWorkbench"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "ai-workbench"


class WorkspaceStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.database_path = data_dir / "workbench.sqlite3"

    def initialize(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS plans (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL UNIQUE REFERENCES workspaces(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('todo', 'in_progress', 'done')),
                    sort_order INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def list_workspaces(self) -> list[WorkspaceResponse]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, name, path, created_at FROM workspaces ORDER BY created_at, id"
            ).fetchall()
        return [self._to_response(row) for row in rows]

    def get_workspace(self, workspace_id: str) -> WorkspaceResponse | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id, name, path, created_at FROM workspaces WHERE id = ?",
                (workspace_id,),
            ).fetchone()
        return self._to_response(row) if row is not None else None

    def register_workspace(self, name: str, path: Path) -> WorkspaceResponse:
        canonical_path = os.path.normcase(str(path.resolve()))
        workspace_id = str(uuid4())
        created_at = datetime.now(UTC)
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO workspaces (id, name, path, created_at) VALUES (?, ?, ?, ?)",
                    (workspace_id, name, canonical_path, created_at.isoformat()),
                )
        except sqlite3.IntegrityError as error:
            raise DuplicateWorkspaceError from error
        return WorkspaceResponse(id=workspace_id, name=name, path=Path(canonical_path), created_at=created_at)

    def unregister_workspace(self, workspace_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
        return cursor.rowcount > 0

    def create_plan(self, workspace_id: str, title: str, goal: str) -> WorkspacePlanResponse:
        plan_id = str(uuid4())
        created_at = datetime.now(UTC)
        try:
            with self._connect() as connection:
                if not self._workspace_exists(connection, workspace_id):
                    raise WorkspaceNotFoundError
                connection.execute(
                    "INSERT INTO plans (id, workspace_id, title, goal, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (plan_id, workspace_id, title, goal, created_at.isoformat(), created_at.isoformat()),
                )
                row = connection.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
                return self._plan_response(connection, row)
        except sqlite3.IntegrityError as error:
            raise DuplicatePlanError from error

    def get_plan(self, workspace_id: str) -> WorkspacePlanResponse:
        with self._connect() as connection:
            if not self._workspace_exists(connection, workspace_id):
                raise WorkspaceNotFoundError
            row = connection.execute("SELECT * FROM plans WHERE workspace_id = ?", (workspace_id,)).fetchone()
            if row is None:
                raise PlanNotFoundError
            return self._plan_response(connection, row)

    def update_plan(
        self,
        workspace_id: str,
        title: str | None,
        goal: str | None,
    ) -> WorkspacePlanResponse:
        updates = {key: value for key, value in {"title": title, "goal": goal}.items() if value is not None}
        if not updates:
            raise ValueError("Provide at least one non-null field to update.")
        with self._connect() as connection:
            if not self._workspace_exists(connection, workspace_id):
                raise WorkspaceNotFoundError
            row = connection.execute("SELECT * FROM plans WHERE workspace_id = ?", (workspace_id,)).fetchone()
            if row is None:
                raise PlanNotFoundError
            assignments = ", ".join(f"{column} = ?" for column in updates)
            connection.execute(
                f"UPDATE plans SET {assignments}, updated_at = ? WHERE workspace_id = ?",
                (*updates.values(), datetime.now(UTC).isoformat(), workspace_id),
            )
            updated_row = connection.execute("SELECT * FROM plans WHERE workspace_id = ?", (workspace_id,)).fetchone()
            return self._plan_response(connection, updated_row)

    def create_task(
        self,
        workspace_id: str,
        title: str,
        description: str,
    ) -> WorkspacePlanResponse:
        task_id = str(uuid4())
        created_at = datetime.now(UTC)
        with self._connect() as connection:
            if not self._workspace_exists(connection, workspace_id):
                raise WorkspaceNotFoundError
            plan = connection.execute("SELECT id FROM plans WHERE workspace_id = ?", (workspace_id,)).fetchone()
            if plan is None:
                raise PlanNotFoundError
            sort_order = connection.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM tasks WHERE plan_id = ?",
                (plan["id"],),
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO tasks "
                "(id, plan_id, title, description, status, sort_order, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id,
                    plan["id"],
                    title,
                    description,
                    WorkspaceTaskStatus.TODO.value,
                    sort_order,
                    created_at.isoformat(),
                    created_at.isoformat(),
                ),
            )
            plan_row = connection.execute("SELECT * FROM plans WHERE id = ?", (plan["id"],)).fetchone()
            return self._plan_response(connection, plan_row)

    def update_task(
        self,
        workspace_id: str,
        task_id: str,
        title: str | None,
        description: str | None,
        task_status: WorkspaceTaskStatus | str | None,
        sort_order: int | None = None,
    ) -> WorkspacePlanResponse:
        if task_status is not None and not isinstance(task_status, WorkspaceTaskStatus):
            task_status = WorkspaceTaskStatus(task_status)
        updates = {
            key: value.value if isinstance(value, WorkspaceTaskStatus) else value
            for key, value in {
                "title": title,
                "description": description,
                "status": task_status,
                "sort_order": sort_order,
            }.items()
            if value is not None
        }
        if not updates:
            raise ValueError("Provide at least one non-null field to update.")
        with self._connect() as connection:
            if not self._workspace_exists(connection, workspace_id):
                raise WorkspaceNotFoundError
            plan = connection.execute("SELECT id FROM plans WHERE workspace_id = ?", (workspace_id,)).fetchone()
            if plan is None:
                raise PlanNotFoundError
            task = connection.execute(
                "SELECT id, sort_order FROM tasks WHERE id = ? AND plan_id = ?",
                (task_id, plan["id"]),
            ).fetchone()
            if task is None:
                raise PlanNotFoundError
            if sort_order is not None:
                self._reorder_task(connection, plan["id"], task_id, task["sort_order"], sort_order)
            assignments = ", ".join(f"{column} = ?" for column in updates if column != "sort_order")
            if assignments:
                connection.execute(
                    f"UPDATE tasks SET {assignments}, updated_at = ? WHERE id = ?",
                    (*[updates[column] for column in updates if column != "sort_order"], datetime.now(UTC).isoformat(), task_id),
                )
            plan_row = connection.execute("SELECT * FROM plans WHERE id = ?", (plan["id"],)).fetchone()
            return self._plan_response(connection, plan_row)

    @staticmethod
    def _reorder_task(connection: sqlite3.Connection, plan_id: str, task_id: str, old_sort_order: int, new_sort_order: int) -> None:
        if old_sort_order == new_sort_order:
            return
        rows = connection.execute(
            "SELECT id, sort_order FROM tasks WHERE plan_id = ? ORDER BY sort_order, created_at, id",
            (plan_id,),
        ).fetchall()
        ordered = [row["id"] for row in rows]
        if task_id not in ordered:
            raise PlanNotFoundError
        ordered.remove(task_id)
        if new_sort_order < 0:
            raise ValueError("Task sort order cannot be negative.")
        if new_sort_order >= len(ordered) + 1:
            ordered.append(task_id)
        else:
            ordered.insert(new_sort_order, task_id)
        for index, row_id in enumerate(ordered):
            connection.execute(
                "UPDATE tasks SET sort_order = ?, updated_at = ? WHERE id = ?",
                (index, datetime.now(UTC).isoformat(), row_id),
            )

    @staticmethod
    def _workspace_exists(connection: sqlite3.Connection, workspace_id: str) -> bool:
        return connection.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is not None

    @staticmethod
    def _plan_response(connection: sqlite3.Connection, row: sqlite3.Row) -> WorkspacePlanResponse:
        task_rows = connection.execute(
            "SELECT * FROM tasks WHERE plan_id = ? ORDER BY sort_order, created_at, id",
            (row["id"],),
        ).fetchall()
        tasks = [
            WorkspaceTaskResponse(
                id=task["id"],
                title=task["title"],
                description=task["description"],
                status=WorkspaceTaskStatus(task["status"]),
                sort_order=task["sort_order"],
                created_at=datetime.fromisoformat(task["created_at"]),
                updated_at=datetime.fromisoformat(task["updated_at"]),
            )
            for task in task_rows
        ]
        return WorkspacePlanResponse(
            id=row["id"],
            workspace_id=row["workspace_id"],
            title=row["title"],
            goal=row["goal"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            tasks=tasks,
        )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _to_response(row: sqlite3.Row) -> WorkspaceResponse:
        return WorkspaceResponse(
            id=row["id"],
            name=row["name"],
            path=Path(row["path"]),
            created_at=datetime.fromisoformat(row["created_at"]),
        )
