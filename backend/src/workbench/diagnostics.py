"""Deterministic, conservative diagnostics for generated project verification."""
from __future__ import annotations
import re
from hashlib import sha256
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
    elif re.search(r"(?:SyntaxError|IndentationError|TabError):|Safe (?:Python|JSON) syntax check failed", evidence):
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
    # Pytest's final line and the sandbox result marker describe the run, not
    # the failure. Match error details and test IDs, retaining assertion values.
    details = [line for line in lines if re.search(
        r"\b\w*Error\b|^E\s+|^(?:FAILED|ERROR)\s+|Safe (?:Python|JSON) syntax check failed", line
    )]
    if not details:
        details = [line for line in lines if not (
            line.startswith("AI_WORKBENCH_TEST_")
            or re.search(r"\b\d+ (?:failed|passed|errors?)\b.*\bin \d", line)
        )]
    identity = "\n".join(details) or summary or status
    identity = re.sub(r"\x1b\[[0-9;]*m", "", identity)
    identity = re.sub(r"\b0x[0-9a-fA-F]+\b", "<address>", identity)
    identity = re.sub(r"\b\d+(?:\.\d+)?(?:ms|s)\b", "<duration>", identity)
    normalized = "\n".join(sorted(set(identity.splitlines())))
    fingerprint = f"{category}:{sha256(normalized.encode('utf-8')).hexdigest()}"
    return Diagnostic(category=category, summary=(summary or identity)[:400], fingerprint=fingerprint, repairable=repairable)
