"""Persistent audit records for supervised correction attempts."""
from typing import Literal

from pydantic import BaseModel, Field

class RepairStep(BaseModel):
    thought: str
    command: str
    exit_code: int | None = None


class RepairAttempt(BaseModel):
    attempt: int = Field(ge=1)
    category: str
    fingerprint: str
    outcome: str
    modified_files: list[str] = Field(default_factory=list)
    test_status: str
    summary: str
    error: str | None = None
    method: Literal["rewrite", "agent"] = "rewrite"
    steps: list[RepairStep] = Field(default_factory=list)


def finish_pending_repairs(history: list[dict], outcome: str, error: str | None = None) -> list[dict]:
    """Finalize in-flight audit records without mutating earlier snapshots."""
    return [
        {**item, "outcome": outcome, "error": error}
        if item.get("outcome") in {"generating", "candidate_pending_verification"}
        else dict(item)
        for item in history
    ]
