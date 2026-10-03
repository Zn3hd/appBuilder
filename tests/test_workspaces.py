import pytest
import zipfile
from io import BytesIO
import logging
import threading
from fastapi.testclient import TestClient

from workbench.ai import AIResponseError, AIServiceUnavailableError
from workbench.main import create_app
from workbench.schemas import AIStatusResponse, SuggestedTask, WorkspacePlanSuggestion
from workbench.generation import (
    CodeFile,
    GenerationError,
    GenerationNotFoundError,
    GenerationPlan,
    GenerationService,
)
from workbench.sandbox import DockerTestSandbox
from workbench.storage import WorkspaceStore


class StubPlanSuggestionGenerator:
    def __init__(
        self,
        suggestion: WorkspacePlanSuggestion | None = None,
        error: Exception | None = None,
        status_error: Exception | None = None,
    ) -> None:
        self.suggestion = suggestion or WorkspacePlanSuggestion(
            title="Sample plan",
            goal="Build the described project.",
            tasks=[
                SuggestedTask(title="Create the foundation", description="Set up the project structure."),
                SuggestedTask(title="Implement the core", description="Build the main feature."),
                SuggestedTask(title="Verify the result", description="Add tests for the main behavior."),
            ],
        )
        self.error = error
        self.status_error = status_error
        self.call: tuple[str, str, int] | None = None

    def suggest_plan(self, workspace_name: str, description: str, task_count: int = 5) -> WorkspacePlanSuggestion:
        if self.error is not None:
            raise self.error
        self.call = workspace_name, description, task_count
        return self.suggestion

    def get_status(self) -> AIStatusResponse:
        if self.status_error is not None:
            raise self.status_error
        return AIStatusResponse(
            available=True,
            model_available=True,
            model="test-model",
            url="http://127.0.0.1:11434",
            message="Model is ready.",
        )

    def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, object]:
        if self.error is not None:
            raise self.error
        if "supervisor agent" in system_prompt:
            return {
                "summary": "Build a deployable notes API.",
                "deployment_target": "Local standalone application",
                "requirements": ["Users can create and read notes."],
                "assumptions": ["A local JSON store is acceptable."],
                "questions": ["Should accounts be supported in a later release?"],
                "tasks": [
                    {
                        "title": f"Implementation task {index}",
                        "description": f"Implement component {index}.",
                        "acceptance_criteria": [f"Component {index} works."],
                    }
                    for index in range(1, 4)
                ],
            }
        if "code generator agent" in system_prompt:
            return {
                "summary": "Generated a small Python application.",
                "files": [
                    {"path": "README.md", "content": "# Notes API\n\nRun with Python."},
                    {"path": "main.py", "content": "print('ready')\n"},
                ],
            }
        if "independent code review agent" in system_prompt:
            return {"summary": "Review complete.", "findings": []}
        if "tester agent" in system_prompt:
            return {
                "summary": "Verification checks derived from acceptance criteria.",
                "checks": [{"requirement": "Create notes", "verification": "Create one note and verify it is stored."}],
            }
        raise AssertionError("Unexpected AI agent prompt.")


def test_workspace_lifecycle_keeps_project_files(tmp_path):
    project_path = tmp_path / "sample-project"
    project_path.mkdir()
    marker_file = project_path / "keep.txt"
    marker_file.write_text("project data", encoding="utf-8")
    app = create_app(tmp_path / "data")

    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        created = client.post(
            "/api/workspaces",
            json={"name": "Sample", "path": str(project_path)},
        )
        assert created.status_code == 201
        workspace = created.json()
        assert workspace["name"] == "Sample"

        plan = client.post(
            f"/api/workspaces/{workspace['id']}/plan",
            json={"title": "First release", "goal": "Build a useful starter app."},
        )
        assert plan.status_code == 201
        task = client.post(
            f"/api/workspaces/{workspace['id']}/plan/tasks",
            json={"title": "Set up the API", "description": "Create the initial routes."},
        )
        assert task.status_code == 201

        listed = client.get("/api/workspaces")
        assert listed.status_code == 200
        assert listed.json() == [workspace]

        duplicate = client.post(
            "/api/workspaces",
            json={"name": "Another name", "path": str(project_path)},
        )
        assert duplicate.status_code == 409

        removed = client.delete(f"/api/workspaces/{workspace['id']}")
        assert removed.status_code == 204
        assert client.get("/api/workspaces").json() == []
        assert client.get(f"/api/workspaces/{workspace['id']}/plan").status_code == 404

    assert marker_file.read_text(encoding="utf-8") == "project data"


def test_workspace_registration_requires_existing_directory(tmp_path):
    app = create_app(tmp_path / "data")
    missing_path = tmp_path / "does-not-exist"
    file_path = tmp_path / "project.txt"
    file_path.write_text("not a directory", encoding="utf-8")

    with TestClient(app) as client:
        for invalid_path in (missing_path, file_path):
            response = client.post(
                "/api/workspaces",
                json={"name": "Invalid", "path": str(invalid_path)},
            )
            assert response.status_code == 422


def test_store_update_requires_a_real_change(tmp_path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    store = WorkspaceStore(tmp_path / "data")
    store.initialize()
    workspace = store.register_workspace("Project", project_dir)
    store.create_plan(workspace.id, "Plan", "Goal")
    task = store.create_task(workspace.id, "Task", "Detail")

    with pytest.raises(ValueError, match="Provide at least one non-null field to update"):
        store.update_plan(workspace.id, None, None)

    with pytest.raises(ValueError, match="Provide at least one non-null field to update"):
        store.update_task(workspace.id, task.tasks[0].id, None, None, None)


def test_patch_endpoints_reject_empty_updates(tmp_path):
    project_path = tmp_path / "sample-project"
    project_path.mkdir()
    app = create_app(tmp_path / "data")

    with TestClient(app) as client:
        workspace = client.post(
            "/api/workspaces",
            json={"name": "Sample", "path": str(project_path)},
        ).json()
        client.post(
            f"/api/workspaces/{workspace['id']}/plan",
            json={"title": "Plan", "goal": "Goal"},
        )
        task = client.post(
            f"/api/workspaces/{workspace['id']}/plan/tasks",
            json={"title": "Task", "description": "Description"},
        )
        task_id = task.json()["tasks"][0]["id"]

        empty_plan = client.patch(f"/api/workspaces/{workspace['id']}/plan", json={})
        assert empty_plan.status_code == 422

        empty_task = client.patch(
            f"/api/workspaces/{workspace['id']}/plan/tasks/{task_id}",
            json={},
        )
        assert empty_task.status_code == 422


def test_plan_suggestion_uses_local_ai_and_does_not_persist(tmp_path):
    project_path = tmp_path / "sample-project"
    project_path.mkdir()
    ai_client = StubPlanSuggestionGenerator()
    app = create_app(tmp_path / "data", ai_client=ai_client)

    with TestClient(app) as client:
        workspace = client.post(
            "/api/workspaces",
            json={"name": "Sample", "path": str(project_path)},
        ).json()
        response = client.post(
            f"/api/workspaces/{workspace['id']}/plan/suggestions",
            json={"description": "A local-first note-taking app."},
        )

        assert response.status_code == 200
        assert response.json()["title"] == "Sample plan"
        assert ai_client.call == ("Sample", "A local-first note-taking app.", 5)
        assert client.get(f"/api/workspaces/{workspace['id']}/plan").status_code == 404


def test_frontend_and_ai_status_are_served(tmp_path):
    app = create_app(tmp_path / "data", ai_client=StubPlanSuggestionGenerator())

    with TestClient(app) as client:
        frontend = client.get("/")
        script = client.get("/static/app.js")
        status = client.get("/api/ai/status")

    assert frontend.status_code == 200
    assert "AI Workbench" in frontend.text
    assert script.status_code == 200
    assert "Analyze requirements" in frontend.text
    assert "Existing project source" in frontend.text
    assert status.status_code == 200
    assert status.json()["model_available"] is True


def test_app_log_records_requests_without_logging_request_bodies(tmp_path):
    data_dir = tmp_path / "data"
    project_path = tmp_path / "private-project"
    project_path.mkdir()
    app = create_app(data_dir, ai_client=StubPlanSuggestionGenerator())

    with TestClient(app) as client:
        response = client.post(
            "/api/workspaces",
            json={"name": "Private workspace", "path": str(project_path)},
        )
        assert response.status_code == 201
        client.get("/api/health")

    log_path = data_dir / "app.log"
    assert log_path.is_file()
    log_contents = log_path.read_text(encoding="utf-8")
    assert "Application started." in log_contents
    assert "Application stopped." in log_contents
    assert "Request method=POST path=/api/workspaces status=201" in log_contents
    assert "Request method=GET path=/api/health status=200" in log_contents
    assert "Private workspace" not in log_contents
    assert str(project_path) not in log_contents


def test_ai_status_surfaces_malformed_runtime_response(tmp_path):
    app = create_app(
        tmp_path / "data",
        ai_client=StubPlanSuggestionGenerator(
            status_error=AIResponseError("Malformed runtime status."),
        ),
    )

    with TestClient(app) as client:
        response = client.get("/api/ai/status")

    assert response.status_code == 502
    assert response.json()["detail"] == "Malformed runtime status."


def test_generation_requires_documents_and_a_valid_optional_source_archive(tmp_path):
    app = create_app(tmp_path / "data", ai_client=StubPlanSuggestionGenerator())
    with TestClient(app) as client:
        missing_requirements = client.post("/api/generation/runs", data={"deployment_target": "Local"})
        invalid_document = client.post(
            "/api/generation/runs",
            files=[("requirements", ("requirements.exe", b"ignored"))],
            data={"deployment_target": "Local"},
        )
        invalid_archive = client.post(
            "/api/generation/runs",
            files=[
                ("requirements", ("requirements.md", b"Build a notes API.")),
                ("source_zip", ("source.zip", b"not a zip file")),
            ],
            data={"deployment_target": "Local"},
        )

    assert missing_requirements.status_code == 422
    assert invalid_document.status_code == 422
    assert invalid_archive.status_code == 422


def test_generation_plan_requires_approval_then_produces_safe_project_zip(tmp_path):
    source_buffer = BytesIO()
    with zipfile.ZipFile(source_buffer, "w") as archive:
        archive.writestr("existing.py", "def existing():\n    return 'context'\n")
        archive.writestr("private.bin", b"not sent to model")
    app = create_app(tmp_path / "data", ai_client=StubPlanSuggestionGenerator())

    with TestClient(app) as client:
        upload = client.post(
            "/api/generation/runs",
            files=[
                (
                    "requirements",
                    (
                        "product.md",
                        b"# Notes API\nUsers can create, read, update, and search personal notes. "
                        b"Notes must persist locally between application restarts. Validate all input.",
                        "text/markdown",
                    ),
                ),
                ("source_zip", ("source.zip", source_buffer.getvalue(), "application/zip")),
            ],
            data={"deployment_target": "Local Windows app"},
        )
        assert upload.status_code == 202
        run_id = upload.json()["id"]

        planned = client.get(f"/api/generation/runs/{run_id}")
        assert planned.status_code == 200
        assert planned.json()["status"] == "awaiting_approval"
        assert len(planned.json()["plan"]["tasks"]) == 3
        assert "requirements_text" not in planned.json()

        not_yet_ready = client.get(f"/api/generation/runs/{run_id}/artifact")
        assert not_yet_ready.status_code == 409

        missing_acknowledgement = client.post(
            f"/api/generation/runs/{run_id}/approve",
            json={},
        )
        assert missing_acknowledgement.status_code == 409

        approved = client.post(
            f"/api/generation/runs/{run_id}/approve",
            json={"acknowledge_questions": True},
        )
        assert approved.status_code == 202
        completed = client.get(f"/api/generation/runs/{run_id}")
        assert completed.status_code == 200
        assert completed.json()["status"] == "complete"
        assert completed.json()["test_report"]["sandbox_tests"]["status"] == "not_run"

        artifact = client.get(f"/api/generation/runs/{run_id}/artifact")
        assert artifact.status_code == 200
        with zipfile.ZipFile(BytesIO(artifact.content)) as archive:
            names = archive.namelist()
            assert "main.py" in names
            assert "TEST_PLAN.md" in names
            assert "AGENT_REPORT.md" in names
            assert "source-context.zip" not in names
            assert "private.bin" not in names
            assert "passed" in archive.read("AGENT_REPORT.md").decode("utf-8")


def test_generation_rejects_traversal_source_and_plan_approval_before_analysis(tmp_path):
    malicious_source = BytesIO()
    with zipfile.ZipFile(malicious_source, "w") as archive:
        archive.writestr("../outside.py", "print('bad')")
    app = create_app(tmp_path / "data", ai_client=StubPlanSuggestionGenerator())

    with TestClient(app) as client:
        unsafe_source = client.post(
            "/api/generation/runs",
            files=[
                (
                    "requirements",
                    (
                        "requirements.txt",
                        b"Build a safe local application with a clear user interface, input validation, "
                        b"persistent data storage, automated tests, and setup instructions.",
                    ),
                ),
                ("source_zip", ("source.zip", malicious_source.getvalue())),
            ],
            data={"deployment_target": "Local"},
        )
        missing_run = client.post("/api/generation/runs/not-a-run/approve", json={})

    assert unsafe_source.status_code == 422
    assert "Unsafe project file path" in unsafe_source.json()["detail"]
    assert missing_run.status_code == 404


def test_generation_rejects_unsafe_generated_files():
    for unsafe_path in ("../outside.py", "C:\\outside.py", ".env", "run.ps1", "nested/id_rsa"):
        with pytest.raises(GenerationError):
            GenerationService._validate_code_files(
                [CodeFile(path=unsafe_path, content="not safe to package")]
            )


def test_invalid_agent_response_gets_one_schema_correction_attempt(tmp_path):
    class CorrectingGenerator:
        def __init__(self):
            self.calls = 0

        def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, object]:
            self.calls += 1
            task_count = 1 if self.calls == 1 else 3
            return {
                "summary": "A valid plan.",
                "deployment_target": "Local",
                "requirements": ["Save notes locally."],
                "tasks": [
                    {
                        "title": f"Task {index}",
                        "description": "Implement an observable feature.",
                        "acceptance_criteria": ["The feature works."],
                    }
                    for index in range(task_count)
                ],
            }

    generator = CorrectingGenerator()
    service = GenerationService(tmp_path, generator, logging.getLogger("test-generation"))

    plan = service._ask_agent("supervisor", "Create a plan.", GenerationPlan)

    assert len(plan.tasks) == 3
    assert generator.calls == 2


def test_failed_supervisor_run_is_visible_and_logged_without_document_text(tmp_path):
    app = create_app(
        tmp_path / "data",
        ai_client=StubPlanSuggestionGenerator(
            error=AIServiceUnavailableError("Ollama is offline."),
        ),
    )
    requirement_text = b"Private requirement text that must not enter logs."
    with TestClient(app) as client:
        upload = client.post(
            "/api/generation/runs",
            files=[
                (
                    "requirements",
                    (
                        "requirements.txt",
                        requirement_text
                        + b" Include acceptance criteria, input validation, local persistence, and clear setup instructions.",
                    ),
                )
            ],
            data={"deployment_target": "Local"},
        )
        assert upload.status_code == 202
        run = client.get(f"/api/generation/runs/{upload.json()['id']}")
        assert run.status_code == 200
        assert run.json()["status"] == "failed"
        assert run.json()["error"] == "Ollama is offline."

    log_contents = (tmp_path / "data" / "app.log").read_text(encoding="utf-8")
    assert "Generation failed run_id=" in log_contents
    assert "Ollama is offline." in log_contents
    assert "Private requirement text" not in log_contents


def test_generation_retry_resumes_analysis_and_approved_generation(tmp_path):
    class FailOnceGenerator(StubPlanSuggestionGenerator):
        def __init__(self):
            super().__init__()
            self.fail_generation_once = True

        def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, object]:
            if "code generator agent" in system_prompt and self.fail_generation_once:
                self.fail_generation_once = False
                raise AIServiceUnavailableError("Temporary local model error.")
            return super().generate_json(system_prompt, user_prompt)

    generator = FailOnceGenerator()
    app = create_app(tmp_path / "data", ai_client=generator)
    requirement = (
        "Build a local notes application with persistent storage, safe input validation, "
        "a clear user workflow, automated tests, and setup instructions for Windows users."
    )

    with TestClient(app) as client:
        upload = client.post(
            "/api/generation/runs",
            files=[("requirements", ("requirements.txt", requirement.encode()))],
        )
        run_id = upload.json()["id"]
        approved = client.post(
            f"/api/generation/runs/{run_id}/approve",
            json={"acknowledge_questions": True},
        )
        assert approved.status_code == 202
        assert client.get(f"/api/generation/runs/{run_id}").json()["status"] == "failed"

        retried = client.post(f"/api/generation/runs/{run_id}/retry")
        assert retried.status_code == 202
        assert client.get(f"/api/generation/runs/{run_id}").json()["status"] == "complete"

        invalid_retry = client.post(f"/api/generation/runs/{run_id}/retry")
        assert invalid_retry.status_code == 409
        deleted = client.delete(f"/api/generation/runs/{run_id}")
        assert deleted.status_code == 204
        assert client.get(f"/api/generation/runs/{run_id}").status_code == 404


def test_generation_cancellation_invalidates_inflight_worker_and_can_be_retried(tmp_path):
    entered_agent = threading.Event()
    release_agent = threading.Event()

    class BlockingGenerator(StubPlanSuggestionGenerator):
        def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, object]:
            entered_agent.set()
            assert release_agent.wait(timeout=5)
            return super().generate_json(system_prompt, user_prompt)

    generator = BlockingGenerator()
    service = GenerationService(tmp_path, generator, logging.getLogger("test-generation-cancel"))
    run_id = service.create_run(
        [
            (
                "requirements.txt",
                b"Build a local notes application with persistent storage, safe input validation, "
                b"automated tests, and complete setup instructions for Windows users.",
            )
        ],
        None,
        "Local Windows application",
    )
    old_attempt = service.get_attempt_id(run_id)
    worker = threading.Thread(target=service.analyze, args=(run_id, old_attempt))
    worker.start()
    assert entered_agent.wait(timeout=5)

    cancelled = service.cancel(run_id)
    assert cancelled["status"] == "cancelled"
    retried = service.retry(run_id)
    assert retried["status"] == "analyzing"
    retry_worker = threading.Thread(
        target=service.analyze,
        args=(run_id, service.get_attempt_id(run_id)),
    )
    retry_worker.start()
    release_agent.set()
    worker.join(timeout=5)
    retry_worker.join(timeout=5)

    assert not worker.is_alive()
    assert not retry_worker.is_alive()
    assert service.get_run(run_id)["status"] == "awaiting_approval"


def test_generation_restart_recovery_and_retention_cleanup(tmp_path):
    generator = StubPlanSuggestionGenerator()
    service = GenerationService(tmp_path, generator, logging.getLogger("test-generation-retention"))
    run_id = service.create_run(
        [
            (
                "requirements.txt",
                b"Build a local notes application with persistent storage, safe input validation, "
                b"automated tests, and complete setup instructions for Windows users.",
            )
        ],
        None,
        "Local Windows application",
    )
    app = create_app(tmp_path, ai_client=generator)
    with TestClient(app) as client:
        recovered = client.get(f"/api/generation/runs/{run_id}")
        assert recovered.status_code == 200
        assert recovered.json()["status"] == "interrupted"
        retried = client.post(f"/api/generation/runs/{run_id}/retry")
        assert retried.status_code == 202
        assert client.get(f"/api/generation/runs/{run_id}").json()["status"] == "awaiting_approval"

    state, run_dir = service._load(run_id)
    state["status"] = "failed"
    state["updated_at"] = "2000-01-01T00:00:00+00:00"
    service._write_state(run_dir, state)
    active_id = service.create_run(
        [
            (
                "requirements.txt",
                b"Build a local notes application with persistent storage, safe input validation, "
                b"automated tests, and complete setup instructions for Windows users.",
            )
        ],
        None,
        "Local Windows application",
    )

    assert service.cleanup_runs(retention_days=1) == 1
    with pytest.raises(GenerationNotFoundError):
        service.get_run(run_id)
    assert service.get_run(active_id)["status"] == "analyzing"


def test_python_sandbox_fails_closed_without_container_runtime(monkeypatch):
    monkeypatch.setattr("workbench.sandbox.shutil.which", lambda _: None)
    sandbox = DockerTestSandbox(logging.getLogger("test-sandbox"))

    result = sandbox.run_python_tests({"tests/test_example.py": "def test_example(): pass\n"})

    assert result.status == "not_run"
    assert "not installed" in result.summary


def test_python_sandbox_reports_unsupported_tests_as_not_run():
    sandbox = DockerTestSandbox(logging.getLogger("test-sandbox"))

    result = sandbox.run_python_tests({"tests/example.test.js": "test('example', () => {});\n"})

    assert result.status == "not_run"
    assert "No Python test files" in result.summary


def test_python_sandbox_runs_only_with_hardened_local_container(monkeypatch):
    commands = []

    class CompletedProcess:
        def __init__(self, *args, **kwargs):
            self.stdin = BytesIO()
            self.stdout = BytesIO(b"2 passed\nAI_WORKBENCH_TEST_RESULT=passed\n")
            self.returncode = 0

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    def fake_popen(command, **kwargs):
        commands.append(command)
        return CompletedProcess()

    monkeypatch.setattr("workbench.sandbox.shutil.which", lambda _: "docker")
    monkeypatch.setattr("workbench.sandbox.subprocess.Popen", fake_popen)
    sandbox = DockerTestSandbox(logging.getLogger("test-sandbox"))

    result = sandbox.run_python_tests({"tests/test_example.py": "def test_example(): pass\n"})

    assert result.status == "passed"
    assert result.return_code == 0
    command = commands[0]
    assert "--network=none" in command
    assert "--read-only" in command
    assert "--cap-drop=ALL" in command
    assert "--security-opt=no-new-privileges" in command
    assert "--pids-limit=128" in command
    assert "--memory=512m" in command
    assert "--pull=never" in command
    assert "--volume" not in command
    assert "-v" not in command


def test_python_sandbox_cancellation_removes_the_container(monkeypatch):
    stopped_containers = []

    class RunningProcess:
        def __init__(self, *args, **kwargs):
            self.stdin = BytesIO()
            self.stdout = BytesIO()
            self.returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr("workbench.sandbox.shutil.which", lambda _: "docker")
    monkeypatch.setattr("workbench.sandbox.subprocess.Popen", RunningProcess)
    monkeypatch.setattr(
        "workbench.sandbox.subprocess.run",
        lambda command, **kwargs: stopped_containers.append(command),
    )
    sandbox = DockerTestSandbox(logging.getLogger("test-sandbox"))

    result = sandbox.run_python_tests(
        {"tests/test_example.py": "def test_example(): pass\n"},
        cancelled=lambda: True,
    )

    assert result.status == "not_run"
    assert "cancelled" in result.summary
    assert stopped_containers[0][:3] == ["docker", "rm", "--force"]


def test_plan_suggestion_accepts_task_count_and_validates_bounds(tmp_path):
    project_path = tmp_path / "sample-project"
    project_path.mkdir()
    ai_client = StubPlanSuggestionGenerator()
    app = create_app(tmp_path / "data", ai_client=ai_client)

    with TestClient(app) as client:
        workspace = client.post(
            "/api/workspaces",
            json={"name": "Sample", "path": str(project_path)},
        ).json()
        suggestion_url = f"/api/workspaces/{workspace['id']}/plan/suggestions"
        response = client.post(
            suggestion_url,
            json={"description": "A project.", "task_count": 7},
        )
        too_few = client.post(suggestion_url, json={"description": "A project.", "task_count": 2})
        too_many = client.post(suggestion_url, json={"description": "A project.", "task_count": 9})

    assert response.status_code == 200
    assert ai_client.call == ("Sample", "A project.", 7)
    assert too_few.status_code == 422
    assert too_many.status_code == 422


def test_plan_suggestion_rejects_missing_workspace_and_blank_description(tmp_path):
    app = create_app(tmp_path / "data", ai_client=StubPlanSuggestionGenerator())

    with TestClient(app) as client:
        missing_workspace = client.post(
            "/api/workspaces/missing/plan/suggestions",
            json={"description": "A project."},
        )
        assert missing_workspace.status_code == 404

        project_path = tmp_path / "sample-project"
        project_path.mkdir()
        workspace = client.post(
            "/api/workspaces",
            json={"name": "Sample", "path": str(project_path)},
        ).json()
        blank_description = client.post(
            f"/api/workspaces/{workspace['id']}/plan/suggestions",
            json={"description": "  "},
        )
        assert blank_description.status_code == 422


def test_plan_suggestion_returns_service_unavailable_when_local_ai_is_offline(tmp_path):
    project_path = tmp_path / "sample-project"
    project_path.mkdir()
    ai_client = StubPlanSuggestionGenerator(error=AIServiceUnavailableError("Ollama is offline."))
    app = create_app(tmp_path / "data", ai_client=ai_client)

    with TestClient(app) as client:
        workspace = client.post(
            "/api/workspaces",
            json={"name": "Sample", "path": str(project_path)},
        ).json()
        response = client.post(
            f"/api/workspaces/{workspace['id']}/plan/suggestions",
            json={"description": "A local-first note-taking app."},
        )

    assert response.status_code == 503
    assert response.json()["detail"] == "Ollama is offline."


def test_plan_and_tasks_persist_and_support_updates(tmp_path):
    project_path = tmp_path / "sample-project"
    project_path.mkdir()
    data_dir = tmp_path / "data"
    app = create_app(data_dir)

    with TestClient(app) as client:
        workspace = client.post(
            "/api/workspaces",
            json={"name": "Sample", "path": str(project_path)},
        ).json()
        workspace_id = workspace["id"]

        missing_plan_task = client.post(
            f"/api/workspaces/{workspace_id}/plan/tasks",
            json={"title": "Task"},
        )
        assert missing_plan_task.status_code == 404

        created_plan = client.post(
            f"/api/workspaces/{workspace_id}/plan",
            json={"title": "Initial plan", "goal": "Ship a first release."},
        )
        assert created_plan.status_code == 201
        assert created_plan.json()["tasks"] == []

        duplicate_plan = client.post(
            f"/api/workspaces/{workspace_id}/plan",
            json={"title": "Duplicate", "goal": "This should conflict."},
        )
        assert duplicate_plan.status_code == 409

        first_task = client.post(
            f"/api/workspaces/{workspace_id}/plan/tasks",
            json={"title": "Build API", "description": "Create backend routes."},
        )
        second_task = client.post(
            f"/api/workspaces/{workspace_id}/plan/tasks",
            json={"title": "Add tests"},
        )
        assert first_task.status_code == 201
        assert second_task.status_code == 201
        first_task_data = first_task.json()["tasks"][0]
        second_task_data = second_task.json()["tasks"][1]
        assert [first_task_data["sort_order"], second_task_data["sort_order"]] == [0, 1]
        assert second_task_data["status"] == "todo"

        task_update = client.patch(
            f"/api/workspaces/{workspace_id}/plan/tasks/{first_task_data['id']}",
            json={"status": "in_progress"},
        )
        assert task_update.status_code == 200
        assert task_update.json()["tasks"][0]["status"] == "in_progress"

        plan_update = client.patch(
            f"/api/workspaces/{workspace_id}/plan",
            json={"title": "Updated plan"},
        )
        assert plan_update.status_code == 200
        assert plan_update.json()["title"] == "Updated plan"
        assert len(plan_update.json()["tasks"]) == 2

        invalid_task_update = client.patch(
            f"/api/workspaces/{workspace_id}/plan/tasks/{first_task_data['id']}",
            json={"status": "blocked"},
        )
        assert invalid_task_update.status_code == 422

        reorder_task = client.patch(
            f"/api/workspaces/{workspace_id}/plan/tasks/{first_task_data['id']}",
            json={"sort_order": 1},
        )
        assert reorder_task.status_code == 200
        assert [task["id"] for task in reorder_task.json()["tasks"]] == [second_task_data["id"], first_task_data["id"]]

    reopened_app = create_app(data_dir)
    with TestClient(reopened_app) as client:
        persisted_plan = client.get(f"/api/workspaces/{workspace_id}/plan")
        assert persisted_plan.status_code == 200
        assert persisted_plan.json()["title"] == "Updated plan"
        assert [task["id"] for task in persisted_plan.json()["tasks"]] == [second_task_data["id"], first_task_data["id"]]
        assert [task["status"] for task in persisted_plan.json()["tasks"]] == ["todo", "in_progress"]
