from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response, status

from workbench.ai import (
    AIResponseError,
    AIServiceUnavailableError,
    OllamaClient,
    PlanSuggestionGenerator,
)
from workbench.schemas import (
    HealthResponse,
    PlanSuggestionRequest,
    WorkspaceCreate,
    WorkspacePlanCreate,
    WorkspacePlanResponse,
    WorkspacePlanSuggestion,
    WorkspacePlanUpdate,
    WorkspaceResponse,
    WorkspaceTaskCreate,
    WorkspaceTaskUpdate,
)
from workbench.storage import (
    DuplicatePlanError,
    DuplicateWorkspaceError,
    PlanNotFoundError,
    WorkspaceNotFoundError,
    WorkspaceStore,
    default_data_dir,
)


def create_app(
    data_dir: Path | None = None,
    ai_client: PlanSuggestionGenerator | None = None,
) -> FastAPI:
    store = WorkspaceStore(data_dir or default_data_dir())
    plan_suggestion_generator = ai_client if ai_client is not None else OllamaClient()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        store.initialize()
        yield

    app = FastAPI(
        title="AI Workbench API",
        version="0.1.0",
        description="Local-first project workspace service.",
        lifespan=lifespan,
    )
    app.state.workspace_store = store
    app.state.ai_client = plan_suggestion_generator

    @app.get("/api/health", response_model=HealthResponse, tags=["health"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/api/workspaces", response_model=list[WorkspaceResponse], tags=["workspaces"])
    def list_workspaces() -> list[WorkspaceResponse]:
        return store.list_workspaces()

    @app.post(
        "/api/workspaces",
        response_model=WorkspaceResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["workspaces"],
    )
    def register_workspace(request: WorkspaceCreate) -> WorkspaceResponse:
        project_path = Path(request.path).expanduser()
        try:
            resolved_path = project_path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise HTTPException(status_code=422, detail="Project path does not exist or cannot be resolved.") from error

        if not resolved_path.is_dir():
            raise HTTPException(status_code=422, detail="Project path must be a directory.")

        try:
            return store.register_workspace(request.name, resolved_path)
        except DuplicateWorkspaceError as error:
            raise HTTPException(status_code=409, detail="This project directory is already registered.") from error

    @app.post(
        "/api/workspaces/{workspace_id}/plan",
        response_model=WorkspacePlanResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["plans"],
    )
    def create_plan(workspace_id: str, request: WorkspacePlanCreate) -> WorkspacePlanResponse:
        try:
            return store.create_plan(workspace_id, request.title, request.goal)
        except WorkspaceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Workspace not found.") from error
        except DuplicatePlanError as error:
            raise HTTPException(status_code=409, detail="This workspace already has a plan.") from error

    @app.get(
        "/api/workspaces/{workspace_id}/plan",
        response_model=WorkspacePlanResponse,
        tags=["plans"],
    )
    def get_plan(workspace_id: str) -> WorkspacePlanResponse:
        try:
            return store.get_plan(workspace_id)
        except WorkspaceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Workspace not found.") from error
        except PlanNotFoundError as error:
            raise HTTPException(status_code=404, detail="Plan not found.") from error

    @app.post(
        "/api/workspaces/{workspace_id}/plan/suggestions",
        response_model=WorkspacePlanSuggestion,
        tags=["ai"],
    )
    def suggest_plan(
        workspace_id: str,
        request: PlanSuggestionRequest,
    ) -> WorkspacePlanSuggestion:
        workspace = store.get_workspace(workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="Workspace not found.")
        try:
            return plan_suggestion_generator.suggest_plan(workspace.name, request.description)
        except AIServiceUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except AIResponseError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error

    @app.patch(
        "/api/workspaces/{workspace_id}/plan",
        response_model=WorkspacePlanResponse,
        tags=["plans"],
    )
    def update_plan(workspace_id: str, request: WorkspacePlanUpdate) -> WorkspacePlanResponse:
        try:
            return store.update_plan(workspace_id, request.title, request.goal)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkspaceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Workspace not found.") from error
        except PlanNotFoundError as error:
            raise HTTPException(status_code=404, detail="Plan not found.") from error

    @app.post(
        "/api/workspaces/{workspace_id}/plan/tasks",
        response_model=WorkspacePlanResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["tasks"],
    )
    def create_task(workspace_id: str, request: WorkspaceTaskCreate) -> WorkspacePlanResponse:
        try:
            return store.create_task(workspace_id, request.title, request.description)
        except WorkspaceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Workspace not found.") from error
        except PlanNotFoundError as error:
            raise HTTPException(status_code=404, detail="Plan not found.") from error

    @app.patch(
        "/api/workspaces/{workspace_id}/plan/tasks/{task_id}",
        response_model=WorkspacePlanResponse,
        tags=["tasks"],
    )
    def update_task(
        workspace_id: str,
        task_id: str,
        request: WorkspaceTaskUpdate,
    ) -> WorkspacePlanResponse:
        try:
            return store.update_task(
                workspace_id,
                task_id,
                request.title,
                request.description,
                request.status,
                request.sort_order,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except WorkspaceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Workspace not found.") from error
        except PlanNotFoundError as error:
            raise HTTPException(status_code=404, detail="Plan or task not found.") from error

    @app.delete("/api/workspaces/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["workspaces"])
    def unregister_workspace(workspace_id: str) -> Response:
        if not store.unregister_workspace(workspace_id):
            raise HTTPException(status_code=404, detail="Workspace not found.")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


app = create_app()
