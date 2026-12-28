"""Policy-only correction controller; agent calls remain owned by GenerationService."""
from __future__ import annotations
from pathlib import PurePosixPath
from workbench.diagnostics import Diagnostic
from workbench.project_tests import is_test_file

MAX_RUNTIME_REPAIRS = 3


def _is_verification_control(path: str) -> bool:
    return PurePosixPath(path).name.casefold() in {
        "conftest.py", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg",
    }


def protected_verification_changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Keep existing checks intact and reject new controls that could disable them.

    New tests are allowed. Configuration files are protected in their entirety
    because hooks and settings can silently change test collection or execution.
    """
    changed = {
        path for path, content in before.items()
        if (is_test_file(path) or _is_verification_control(path)) and after.get(path) != content
    }
    changed.update(path for path in after if path not in before and _is_verification_control(path))
    return sorted(changed)


def restore_protected(before: dict[str, str], after: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Undo changes to existing checks. Returns the corrected files and the paths that were undone."""
    undone = protected_verification_changes(before, after)
    kept = {path: content for path, content in after.items() if path not in undone}
    return {**kept, **{path: before[path] for path in undone if path in before}}, undone


class CorrectionController:
    def __init__(self, max_attempts: int = MAX_RUNTIME_REPAIRS):
        self.max_attempts = max_attempts
        self.seen: set[str] = set()

    def should_repair(self, diagnostic: Diagnostic, attempt: int) -> bool:
        if not diagnostic.repairable or attempt >= self.max_attempts:
            return False
        if diagnostic.fingerprint in self.seen:
            return False
        self.seen.add(diagnostic.fingerprint)
        return True
