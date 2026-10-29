"""Policy-only correction controller; agent calls remain owned by GenerationService."""
from __future__ import annotations
from workbench.diagnostics import Diagnostic

MAX_RUNTIME_REPAIRS = 3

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
