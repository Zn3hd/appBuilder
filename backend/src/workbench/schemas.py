from datetime import datetime
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class HealthResponse(BaseModel):
    status: str


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    path: str = Field(min_length=1, max_length=4096)

    @field_validator("name", "path")
    @classmethod
    def strip_whitespace(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Value cannot be empty.")
        return value


class WorkspaceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    path: Path
    created_at: datetime


class WorkspacePlanCreate(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    goal: str = Field(min_length=1, max_length=4000)

    @field_validator("title", "goal")
    @classmethod
    def strip_whitespace(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Value cannot be empty.")
        return value


class WorkspacePlanUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    goal: str | None = Field(default=None, min_length=1, max_length=4000)

    @field_validator("title", "goal")
    @classmethod
    def strip_optional_whitespace(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Value cannot be empty.")
        return value

    @model_validator(mode="after")
    def require_update(self) -> "WorkspacePlanUpdate":
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Provide at least one non-null field to update.")
        return self


class WorkspaceTaskStatus(str, Enum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    DONE = "done"


class WorkspaceTaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)

    @field_validator("title", "description")
    @classmethod
    def strip_whitespace(cls, value: str) -> str:
        return value.strip()

    @field_validator("title")
    @classmethod
    def require_title(cls, value: str) -> str:
        if not value:
            raise ValueError("Task title cannot be empty.")
        return value


class WorkspaceTaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    status: WorkspaceTaskStatus | None = None
    sort_order: int | None = Field(default=None, ge=0)

    @field_validator("title", "description")
    @classmethod
    def strip_optional_whitespace(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip()

    @model_validator(mode="after")
    def require_update(self) -> "WorkspaceTaskUpdate":
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Provide at least one non-null field to update.")
        if "title" in self.model_fields_set and not self.title:
            raise ValueError("Task title cannot be empty.")
        return self


class WorkspaceTaskResponse(BaseModel):
    id: str
    title: str
    description: str
    status: WorkspaceTaskStatus
    sort_order: int
    created_at: datetime
    updated_at: datetime


class WorkspacePlanResponse(BaseModel):
    id: str
    workspace_id: str
    title: str
    goal: str
    created_at: datetime
    updated_at: datetime
    tasks: list[WorkspaceTaskResponse]


class PlanSuggestionRequest(BaseModel):
    description: str = Field(min_length=1, max_length=4000)
    task_count: int = Field(default=5, ge=3, le=8)

    @field_validator("description")
    @classmethod
    def strip_description(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Project description cannot be empty.")
        return value


class SuggestedTask(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)

    @field_validator("title")
    @classmethod
    def strip_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Task title cannot be empty.")
        return value


class WorkspacePlanSuggestion(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    goal: str = Field(min_length=1, max_length=4000)
    tasks: list[SuggestedTask] = Field(min_length=3, max_length=8)

    @field_validator("title", "goal")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Value cannot be empty.")
        return value


class AIStatusResponse(BaseModel):
    available: bool
    model_available: bool
    model: str
    url: str
    message: str
