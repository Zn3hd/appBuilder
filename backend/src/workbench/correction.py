"""Policy-only correction controller; agent calls remain owned by GenerationService."""
from __future__ import annotations
from pathlib import PurePosixPath
from workbench.diagnostics import Diagnostic

MAX_RUNTIME_REPAIRS = 3


def _is_verification_control(path: str) -> bool:
    return PurePosixPath(path).name.casefold() in {
        "conftest.py", "pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg",
    }


def _is_test_file(path: str) -> bool:
    parts = PurePosixPath(path.casefold()).parts
    return ("tests" in parts[:-1] or parts[-1].startswith("test_")
            or parts[-1].endswith("_test.py"))


def protected_verification_changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Keep existing checks intact and reject new controls that could disable them.

    New tests are allowed. Configuration files are protected in their entirety
    because hooks and settings can silently change test collection or execution.
    """
    changed = {
        path for path, content in before.items()
        if (_is_test_file(path) or _is_verification_control(path)) and after.get(path) != content
    }
    changed.update(path for path in after if path not in before and _is_verification_control(path))
    return sorted(changed)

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
