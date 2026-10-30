"""Durable serial dispatch for the existing analysis/generation service methods."""
from __future__ import annotations

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import threading
from uuid import uuid4

from workbench.generation import GenerationConflictError


class DataDirectoryLock:
    """One API process per data directory, on both Windows and POSIX."""
    def __init__(self, root: Path):
        self.root = root
        self.handle = None

    def acquire(self):
        self.root.mkdir(parents=True, exist_ok=True)
        handle = (self.root / "worker.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            handle.close()
            raise RuntimeError("Another workbench server owns this data directory. Run a single API worker.") from error
        self.handle = handle

    def release(self):
        if self.handle is not None:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()
            self.handle = None


class JobQueue:
    def __init__(self, service):
        self.service = service
        self.path = service.root / "jobs.sqlite3"
        self._dispatch_lock = threading.RLock()
        self._stopping = threading.Event()
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None

    def start(self):
        if self._worker is not None and self._worker.is_alive():
            raise RuntimeError("The generation dispatcher is already running.")
        self._stopping.clear()
        self._wake.set()
        self._worker = threading.Thread(target=self._serve, daemon=True, name="workbench-jobs")
        self._worker.start()

    def stop(self):
        self._stopping.set()
        self._wake.set()

    def join(self):
        if self._worker is not None:
            self._worker.join()
            self._worker = None

    def notify(self):
        self._wake.set()

    def _serve(self):
        while not self._stopping.is_set():
            self._wake.wait()
            self._wake.clear()
            if self._stopping.is_set():
                return
            try:
                self.run_pending()
            except Exception:
                self.service.app_logger.exception("Generation dispatcher failed; pending jobs will be retried.")
                # Retry durable jobs after transient database/filesystem failures.
                if not self._stopping.wait(1):
                    self._wake.set()

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, run_id TEXT NOT NULL, "
                       "attempt_id TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL, "
                       "error TEXT, sequence INTEGER, UNIQUE(run_id, attempt_id, stage))")
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            yield db

    def enqueue(self, run_id: str, stage: str) -> str:
        if stage not in {"analyze", "generate"}:
            raise ValueError("Unknown generation job stage.")
        with self.service._state_lock:
            state, run_dir = self.service._load(run_id)
            expected = "analyzing" if stage == "analyze" else "generating"
            if state["status"] != expected:
                raise GenerationConflictError("Run is not ready for this job stage.")
            with self.connection() as db:
                existing = db.execute("SELECT id FROM jobs WHERE run_id=? AND attempt_id=? AND stage=?",
                                      (run_id, state["attempt_id"], stage)).fetchone()
                if existing:
                    return existing["id"]
                job_id = uuid4().hex
                db.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, 'pending', NULL, "
                           "(SELECT COALESCE(MAX(sequence), 0) + 1 FROM jobs))",
                           (job_id, run_id, state["attempt_id"], stage))
            self.service._update(run_dir, state, expected_attempt_id=state["attempt_id"],
                                 job_id=job_id, stage=f"Queued for {stage}; waiting for the worker.")
            return job_id

    def get(self, job_id: str) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row) if row else {}

    def recover(self) -> set[str]:
        with self.connection() as db:
            db.execute("UPDATE jobs SET status='interrupted', error='Server restarted during execution.' "
                       "WHERE status='running'")
            pending = [dict(row) for row in db.execute("SELECT * FROM jobs WHERE status='pending'")]
        active_runs = set()
        for job in pending:
            expected = "analyzing" if job["stage"] == "analyze" else "generating"
            if self.service._is_worker_active(job["run_id"], job["attempt_id"], expected):
                active_runs.add(job["run_id"])
            else:
                with self.connection() as db:
                    db.execute("UPDATE jobs SET status='discarded' WHERE id=? AND status='pending'", (job["id"],))
        return active_runs

    def run_pending(self):
        # Serializes all model execution. Pending jobs remain durable if the
        # process stops; a claimed job needs explicit resume after restart.
        with self._dispatch_lock:
            while not self._stopping.is_set():
                with self.connection() as db:
                    row = db.execute("SELECT id FROM jobs WHERE status='pending' ORDER BY sequence LIMIT 1").fetchone()
                if row is None:
                    return
                self.dispatch(row["id"])

    def dispatch(self, job_id: str):
        with self._dispatch_lock:
            if self._stopping.is_set():
                return
            with self.connection() as db:
                row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row is None or row["status"] != "pending":
                    return
                job = dict(row)
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
            expected = "analyzing" if job["stage"] == "analyze" else "generating"
            outcome, error = "discarded", None
            try:
                if self.service._is_worker_active(job["run_id"], job["attempt_id"], expected):
                    method = self.service.analyze if job["stage"] == "analyze" else self.service.generate
                    method(job["run_id"], job["attempt_id"])
                    state, _ = self.service._load(job["run_id"])
                    outcome = ("discarded" if state["attempt_id"] != job["attempt_id"]
                               and state["status"] not in {"cancelled", "interrupted"}
                               else "done" if state["status"] in {"complete", "awaiting_approval"}
                               else state["status"] if state["status"] in {"cancelled", "interrupted", "failed"}
                               else "discarded")
                    error = state.get("error")
            except Exception:
                self.service.app_logger.exception("Generation job failed id=%s", job_id)
                outcome, error = "failed", "Job dispatch failed; inspect the local application log."
                if self.service._is_worker_active(job["run_id"], job["attempt_id"], expected):
                    state, run_dir = self.service._load(job["run_id"])
                    self.service._fail(run_dir, state, RuntimeError(error), job["attempt_id"])
            with self.connection() as db:
                db.execute("UPDATE jobs SET status=?, error=? WHERE id=?", (outcome, error, job_id))
