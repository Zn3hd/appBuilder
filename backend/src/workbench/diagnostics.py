"""Deterministic, conservative diagnostics for generated project verification."""
from __future__ import annotations
import re
from pydantic import BaseModel

class Diagnostic(BaseModel):
    category: str
    summary: str
    fingerprint: str
    repairable: bool = True


def classify_failure(status: str, output: str, summary: str = "") -> Diagnostic:
    evidence = (output or summary or "")[-64000:]
    if status == "not_run":
        category, repairable = "infrastructure", False
    elif status == "timed_out":
        category, repairable = "timeout", False
    elif re.search(r"(?:SyntaxError|IndentationError|TabError):", evidence):
        category, repairable = "syntax_error", True
    elif "ModuleNotFoundError:" in evidence or "ImportError:" in evidence:
        category, repairable = "import_error", True
    elif re.search(r"(?:AssertionError|FAILED\s+\S+::)", evidence):
        category, repairable = "assertion_failure", True
    elif re.search(r"(?:Traceback \(most recent call last\)|\b\w+Error:)", evidence):
        category, repairable = "runtime_exception", True
    else:
        category, repairable = "unknown", status == "failed"
    lines = [line.strip() for line in evidence.splitlines() if line.strip()]
    last = lines[-1] if lines else summary or status
    normalized = re.sub(r"\b\d+\b", "#", last)[:240]
    return Diagnostic(category=category, summary=(summary or last)[:400], fingerprint=f"{category}:{normalized}", repairable=repairable)
