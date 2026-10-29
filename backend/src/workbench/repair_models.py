"""Persistent audit records for supervised correction attempts."""
from pydantic import BaseModel, Field

class RepairAttempt(BaseModel):
    attempt: int = Field(ge=1)
    category: str
    fingerprint: str
    outcome: str
    modified_files: list[str] = Field(default_factory=list)
    test_status: str
    summary: str
