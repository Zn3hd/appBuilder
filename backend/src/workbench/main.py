from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
from logging.handlers import RotatingFileHandler
from time import perf_counter
from functools import partial

import anyio

from fastapi import FastAPI, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from workbench.ai import (
    AIResponseError,
    AIServiceUnavailableError,
    OllamaClient,
    PlanSuggestionGenerator,
)
from workbench.ai_providers import (
    PROVIDERS,
    ROLE_IDS,
    create_provider_client,
    daily_token_caps,
    provider_options,
    provider_status,
    redact_api_keys,
    role_defaults,
)
from workbench.generation import (
    ApproveGenerationRequest,
    GenerationConflictError,
    GenerationError,
    GenerationNotFoundError,
    GenerationService,
)
from workbench.jobs import DataDirectoryLock, JobQueue
from workbench.request_security import LocalRequestSecurity
from workbench.extract_document import extract_requirement
from workbench.schemas import (
    AIStatusResponse,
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
    app_logger = logging.getLogger(f"workbench.app.{id(store)}")
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = False
    ai_client_factory = create_provider_client if ai_client is None else None
    generation_service = GenerationService(
        store.data_dir,
        plan_suggestion_generator,
        app_logger,
        ai_client_factory=ai_client_factory,
    )
    job_queue = JobQueue(generation_service)
    directory_lock = DataDirectoryLock(generation_service.root)
    upload_limiter = anyio.CapacityLimiter(2)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        directory_lock.acquire()
        log_handler = None
        try:
            store.initialize()
            log_handler = RotatingFileHandler(
                store.data_dir / "app.log", maxBytes=2_000_000,
                backupCount=3, encoding="utf-8",
            )
            log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            app_logger.addHandler(log_handler)
            app_logger.info("Application started.")
            pending = job_queue.recover()
            recovered_runs = generation_service.recover_interrupted_runs(skip_run_ids=pending)
            if recovered_runs:
                app_logger.info("Recovered interrupted generation runs=%s", recovered_runs)
            job_queue.start()
            yield
        finally:
            try:
                job_queue.stop()
                pending = job_queue.recover()
                generation_service.recover_interrupted_runs(skip_run_ids=pending)
                # Retain data-directory ownership until in-flight workers finish.
                await anyio.to_thread.run_sync(job_queue.join)
                app_logger.info("Application stopped.")
            finally:
                if log_handler is not None:
                    app_logger.removeHandler(log_handler)
                    log_handler.close()
                directory_lock.release()

    app = FastAPI(
        title="AI Workbench API",
        version="0.1.0",
        description="Local-first project workspace service.",
        lifespan=lifespan,
    )
    static_dir = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
    app.state.workspace_store = store
    app.state.ai_client = plan_suggestion_generator
    app.state.generation_service = generation_service
    app.state.job_queue = job_queue
    app.add_middleware(LocalRequestSecurity)

    @app.middleware("http")
    async def log_requests(request, call_next):
        started_at = perf_counter()
        if (
            request.url.path == "/api/generation/runs"
            and request.headers.get("content-length", "").isdigit()
            and int(request.headers["content-length"]) > 60 * 1024 * 1024
        ):
            app_logger.warning("Generation upload rejected: request exceeded 60 MB.")
            return JSONResponse(status_code=413, content={"detail": "The complete upload must be 60 MB or smaller."})
        try:
            response = await call_next(request)
        except Exception:
            app_logger.exception(
                "Request failed method=%s path=%s",
                request.method,
                request.url.path,
            )
            raise

        duration_ms = (perf_counter() - started_at) * 1000
        log_method = app_logger.warning if response.status_code >= 400 else app_logger.info
        log_method(
            "Request method=%s path=%s status=%s duration_ms=%.1f",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
        )
        return response

    @app.get("/", include_in_schema=False)
    def frontend() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    @app.get("/api/health", response_model=HealthResponse, tags=["health"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/api/ai/status", response_model=AIStatusResponse, tags=["ai"])
    def ai_status() -> AIStatusResponse:
        try:
            return plan_suggestion_generator.get_status()
        except AIResponseError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error

    @app.get("/api/ai/providers", tags=["ai"])
    def ai_providers() -> dict[str, object]:
        return {
            "providers": provider_options(),
            "roles": role_defaults(),
            "daily_token_caps": daily_token_caps(),
        }

    @app.post("/api/generation/runs", status_code=status.HTTP_202_ACCEPTED, tags=["generation"])
    async def create_generation_run(
        requirements: list[UploadFile] = File(...),
        source_zip: UploadFile | None = File(default=None),
        deployment_target: str = Form(default="Local standalone application"),
        roles: str | None = Form(default=None),
        cloud_acknowledged: bool = Form(default=False),
        ai_provider: str | None = Form(default=None),
        ai_model: str | None = Form(default=None),
    ) -> dict[str, object]:
        try:
            selected_roles = json.loads(roles) if roles is not None else role_defaults()
        except (json.JSONDecodeError, TypeError) as error:
            raise HTTPException(status_code=422, detail="Role settings must be valid JSON.") from error
        if not isinstance(selected_roles, dict) or set(selected_roles) != set(ROLE_IDS):
            raise HTTPException(status_code=422, detail="Choose provider and model settings for every role.")
        if ai_provider is not None:
            if ai_provider not in PROVIDERS:
                raise HTTPException(status_code=422, detail="Choose a supported AI provider.")
            common_model = ai_model
            selected_roles = {
                role: {
                    **settings,
                    "provider": ai_provider,
                    "model": common_model or settings.get("model"),
                }
                for role, settings in selected_roles.items()
            }
        uses_cloud = any(
            isinstance(settings, dict)
            and isinstance(settings.get("provider"), str)
            and settings.get("provider") in PROVIDERS
            and not PROVIDERS[settings["provider"]]["local"]
            for settings in selected_roles.values()
        )
        for role, settings in selected_roles.items():
            if not isinstance(settings, dict):
                raise HTTPException(status_code=422, detail=f"Choose valid provider settings for {role}.")
            provider = settings.get("provider")
            if not isinstance(provider, str) or provider not in PROVIDERS or not isinstance(settings.get("model"), str):
                raise HTTPException(status_code=422, detail=f"Choose a supported provider and model for {role}.")
            if not isinstance(settings.get("fallback_to_ollama", False), bool):
                raise HTTPException(status_code=422, detail=f"Choose a valid fallback setting for {role}.")
            try:
                status_info = await anyio.to_thread.run_sync(
                    provider_status, provider, settings["model"], limiter=upload_limiter,
                )
            except ValueError as error:
                raise HTTPException(status_code=422, detail=f"{role}: {error}") from error
            if (
                not status_info.available
                and ai_client is None
                and not settings.get("fallback_to_ollama", False)
            ):
                raise HTTPException(status_code=503, detail=f"{role}: {status_info.message}")
        if uses_cloud and not cloud_acknowledged:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Acknowledge that requirements and source context will be sent to cloud providers "
                    "and that free tiers may use submitted content to improve their products."
                ),
            )
        if len(requirements) > 10:
            raise HTTPException(status_code=422, detail="Upload no more than 10 requirements documents.")
        requirement_files: list[tuple[str, bytes]] = []
        total_size = 0
        for upload in requirements:
            content = await upload.read(12 * 1024 * 1024 + 1)
            total_size += len(content)
            if len(content) > 12 * 1024 * 1024:
                filename = redact_api_keys(upload.filename or "Document")
                raise HTTPException(status_code=413, detail=f"{filename} exceeds the 12 MB file limit.")
            if total_size > 30 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="Requirements documents exceed the 30 MB total limit.")
            requirement_files.append((upload.filename or "requirements.txt", content))
        source_content = None
        if source_zip is not None and source_zip.filename:
            if Path(source_zip.filename).suffix.casefold() != ".zip":
                raise HTTPException(status_code=422, detail="The optional existing project must be a ZIP file.")
            source_content = await source_zip.read(25 * 1024 * 1024 + 1)
            if len(source_content) > 25 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="The optional source ZIP must be 25 MB or smaller.")
        try:
            run_id = await anyio.to_thread.run_sync(
                partial(generation_service.create_run, requirement_files, source_content,
                        deployment_target, role_settings=selected_roles, requirement_decoder=extract_requirement),
                limiter=upload_limiter,
            )
        except GenerationError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        await anyio.to_thread.run_sync(job_queue.enqueue, run_id, "analyze", limiter=upload_limiter)
        job_queue.notify()
        return await anyio.to_thread.run_sync(generation_service.get_run, run_id, limiter=upload_limiter)

    @app.get("/api/generation/runs/{run_id}", tags=["generation"])
    def get_generation_run(run_id: str) -> dict[str, object]:
        try:
            return generation_service.get_run(run_id)
        except GenerationNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/api/generation/runs/{run_id}/approve", status_code=status.HTTP_202_ACCEPTED, tags=["generation"])
    def approve_generation_run(
        run_id: str,
        request: ApproveGenerationRequest | None = None,
    ) -> dict[str, object]:
        try:
            generation_service.approve(
                run_id,
                request.plan if request is not None else None,
                request.acknowledge_questions if request is not None else False,
            )
            job_queue.enqueue(run_id, "generate")
        except GenerationNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except GenerationConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except GenerationError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        job_queue.notify()
        return generation_service.get_run(run_id)

    @app.post("/api/generation/runs/{run_id}/cancel", tags=["generation"])
    def cancel_generation_run(run_id: str) -> dict[str, object]:
        try:
            generation_service.cancel(run_id)
            return generation_service.get_run(run_id)
        except GenerationNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except GenerationConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/generation/runs/{run_id}/retry", status_code=status.HTTP_202_ACCEPTED, tags=["generation"])
    def retry_generation_run(run_id: str) -> dict[str, object]:
        return restart_generation_run(run_id, resume=False)

    @app.post("/api/generation/runs/{run_id}/resume", status_code=status.HTTP_202_ACCEPTED, tags=["generation"])
    def resume_generation_run(run_id: str) -> dict[str, object]:
        return restart_generation_run(run_id, resume=True)

    def restart_generation_run(run_id: str, resume: bool) -> dict[str, object]:
        try:
            run = generation_service.retry(run_id, resume=resume)
            job_queue.enqueue(run_id, "generate" if run["status"] == "generating" else "analyze")
            job_queue.notify()
            return generation_service.get_run(run_id)
        except GenerationNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except GenerationConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.delete("/api/generation/runs", tags=["generation"])
    def cleanup_generation_runs(
        retention_days: int = Query(default=30, ge=1, le=3650),
    ) -> dict[str, int]:
        try:
            return {"deleted": generation_service.cleanup_runs(retention_days)}
        except GenerationError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.delete("/api/generation/runs/{run_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["generation"])
    def delete_generation_run(run_id: str) -> Response:
        try:
            generation_service.delete_run(run_id)
        except GenerationNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except GenerationConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/api/generation/runs/{run_id}/artifact", tags=["generation"])
    def download_generation_artifact(run_id: str) -> FileResponse:
        try:
            artifact = generation_service.get_artifact(run_id)
        except GenerationNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except GenerationConflictError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return FileResponse(
            artifact,
            media_type="application/zip",
            filename=f"generated-project-{run_id[:8]}.zip",
        )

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
            return plan_suggestion_generator.suggest_plan(
                workspace.name,
                request.description,
                request.task_count,
            )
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
