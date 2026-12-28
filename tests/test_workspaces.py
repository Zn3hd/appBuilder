from helpers import wait_for_run
import pytest
import zipfile
import json
from io import BytesIO
import logging
import re
import threading
from fastapi.testclient import TestClient

import workbench.generation as generation_module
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
        if "context agent" in system_prompt:
            return {"summary": "No existing source files are needed.", "relevant_paths": []}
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


class PackagingPlanGenerator(StubPlanSuggestionGenerator):
    def __init__(self, target: str):
        super().__init__()
        self.target = target

    def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, object]:
        if "code generator agent" not in system_prompt:
            return super().generate_json(system_prompt, user_prompt)
        if self.target.startswith("Dockerized Node.js"):
            files = [
                {"path": "package.json", "content": '{"name":"sample-service","version":"1.0.0","scripts":{"start":"node server.js"}}'},
                {
                    "path": "server.js",
                    "content": (
                        "const http = require('node:http');\n"
                        "const port = Number(process.env.PORT || 3000);\n"
                        "http.createServer((_request, response) => { response.end('ready'); })"
                        ".listen(port, '0.0.0.0');\n"
                    ),
                },
            ]
        elif self.target.startswith("Dockerized Go"):
            files = [
                {"path": "go.mod", "content": "module example.com/sample\n\ngo 1.26\n"},
                {
                    "path": "main.go",
                    "content": (
                        "package main\n\n"
                        "import \"net/http\"\n\n"
                        "func main() { _ = http.ListenAndServe(\":8080\", nil) }\n"
                    ),
                },
            ]
        elif self.target.startswith("Dockerized Java"):
            files = [
                {
                    "path": "pom.xml",
                    "content": (
                        "<project><modelVersion>4.0.0</modelVersion>"
                        "<groupId>com.example</groupId><artifactId>sample</artifactId><version>1.0</version>"
                        "<properties><java.version>21</java.version></properties>"
                        "<dependencies><dependency><groupId>org.springframework.boot</groupId>"
                        "<artifactId>spring-boot-starter-web</artifactId></dependency></dependencies>"
                        "<build><plugins><plugin><groupId>org.springframework.boot</groupId>"
                        "<artifactId>spring-boot-maven-plugin</artifactId></plugin></plugins></build>"
                        "</project>"
                    ),
                },
                {
                    "path": "src/main/java/com/example/Application.java",
                    "content": (
                        "package com.example;\n"
                        "import org.springframework.boot.SpringApplication;\n"
                        "import org.springframework.boot.autoconfigure.SpringBootApplication;\n"
                        "@SpringBootApplication\n"
                        "public class Application {\n"
                        "    public static void main(String[] args) { SpringApplication.run(Application.class, args); }\n"
                        "}\n"
                    ),
                },
            ]
        else:
            files = [
                {
                    "path": "main.py",
                    "content": (
                        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
                        "import os\n\n"
                        "class Handler(BaseHTTPRequestHandler):\n"
                        "    def do_GET(self):\n"
                        "        self.send_response(200)\n"
                        "        self.end_headers()\n"
                        "        self.wfile.write(b'ready')\n\n"
                        "HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8000'))), Handler).serve_forever()\n"
                    ),
                },
                {"path": "requirements.txt", "content": ""},
            ]
        return {"summary": "Generated a target-specific service.", "files": files}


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


def test_frontend_and_ai_status_are_served(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-secret-provider-key")
    app = create_app(tmp_path / "data", ai_client=StubPlanSuggestionGenerator())

    with TestClient(app) as client:
        frontend = client.get("/")
        script = client.get("/static/app.js")
        status = client.get("/api/ai/status")
        providers = client.get("/api/ai/providers")

    assert frontend.status_code == 200
    assert "AI Workbench" in frontend.text
    assert script.status_code == 200
    assert "Analyze requirements" in frontend.text
    assert "Existing project source" in frontend.text
    assert "Local Python application (Python 3.12)" in frontend.text
    assert "Windows Python application (PyInstaller, Python 3.12)" in frontend.text
    assert "Windows Python installer (PyInstaller + Inno Setup, Python 3.12)" in frontend.text
    assert "macOS application bundle (Python 3.12)" in frontend.text
    assert "Dockerized Node.js web service (Node.js 22)" in frontend.text
    assert "Dockerized Go web service (Go 1.26)" in frontend.text
    assert "Dockerized Java web service (Java 21, Spring Boot)" in frontend.text
    assert "Supervisor / planner" in frontend.text
    assert "Use the same provider for all roles" in frontend.text
    assert "Free tiers may use submitted content to improve their products" in frontend.text
    assert "API keys are environment-only" in frontend.text
    assert 'value = "Local Python application (Python 3.12)"' in script.text
    assert status.status_code == 200
    assert status.json()["model_available"] is True
    assert providers.status_code == 200
    assert {provider["id"] for provider in providers.json()["providers"]} == {
        "ollama", "cloudflare", "gemini", "groq", "openrouter",
    }
    assert "test-secret-provider-key" not in providers.text
    assert set(providers.json()["roles"]) == {
        "supervisor", "context", "code_generator", "reviewer", "tester",
    }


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
            data={"deployment_target": "Local", "cloud_acknowledged": "true"},
        )
        invalid_archive = client.post(
            "/api/generation/runs",
            files=[
                ("requirements", ("requirements.md", b"Build a notes API.")),
                ("source_zip", ("source.zip", b"not a zip file")),
            ],
            data={"deployment_target": "Local", "cloud_acknowledged": "true"},
        )

    assert missing_requirements.status_code == 422
    assert invalid_document.status_code == 422
    assert invalid_archive.status_code == 422


def test_cloud_generation_requires_provider_key_before_accepting_run(tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    app = create_app(tmp_path / "data")

    with TestClient(app) as client:
        response = client.post(
            "/api/generation/runs",
            files=[("requirements", ("requirements.md", b"A detailed project brief with more than one hundred characters describing the desired application and its essential workflows."))],
            data={
                "ai_provider": "gemini",
                "ai_model": "test-model",
                "cloud_acknowledged": "true",
            },
        )

    assert response.status_code == 503
    assert "GOOGLE_API_KEY" in response.json()["detail"]


@pytest.mark.parametrize("unsafe_path", [
    ".git/config",
    ".ssh/authorized_keys",
    "secrets/app.pem",
    "keys/server.key",
    "certs/client.p12",
])
def test_generated_source_rejects_host_sensitive_paths(unsafe_path):
    with pytest.raises(GenerationError, match="Secret or host-sensitive files"):
        generation_module._safe_relative_path(unsafe_path)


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
            data={
                "deployment_target": "Local Windows app",
                "ai_provider": "groq",
                "ai_model": "test-model",
                "cloud_acknowledged": "true",
            },
        )
        if upload.status_code == 202:
            wait_for_run(client, upload.json()["id"])
        assert upload.status_code == 202
        run_id = upload.json()["id"]

        planned = client.get(f"/api/generation/runs/{run_id}")
        assert planned.status_code == 200
        assert planned.json()["status"] == "awaiting_approval"
        assert planned.json()["roles"]["supervisor"]["provider"] == "groq"
        assert planned.json()["roles"]["supervisor"]["model"] == "test-model"
        assert planned.json()["roles"]["context"]["provider"] == "groq"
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
        if approved.status_code == 202:
            wait_for_run(client, approved.json()["id"])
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


@pytest.mark.parametrize(
    ("target", "profile", "packaged_paths"),
    [
        (
            "Local Python application (Python 3.12)",
            "local-python",
            {"main.py", "requirements.txt", "DEPLOYMENT.md"},
        ),
        (
            "Windows Python application (PyInstaller, Python 3.12)",
            "windows-pyinstaller",
            {"main.py", "requirements.txt", "requirements-build.txt", "BUILD_WINDOWS.md", "DEPLOYMENT.md"},
        ),
        (
            "Windows Python installer (PyInstaller + Inno Setup, Python 3.12)",
            "windows-inno",
            {
                "main.py",
                "requirements.txt",
                "requirements-build.txt",
                "installer.iss",
                "BUILD_WINDOWS.md",
                "DEPLOYMENT.md",
            },
        ),
        (
            "macOS application bundle (Python 3.12)",
            "macos-app",
            {"main.py", "requirements.txt", "requirements-build.txt", "BUILD_MACOS.md", "DEPLOYMENT.md"},
        ),
        (
            "Dockerized Python web service (Python 3.12)",
            "docker-python",
            {"main.py", "requirements.txt", "Dockerfile", "compose.yaml", ".dockerignore", "DEPLOYMENT.md"},
        ),
        (
            "Dockerized Node.js web service (Node.js 22)",
            "docker-node",
            {"package.json", "server.js", "Dockerfile", "compose.yaml", ".dockerignore", "DEPLOYMENT.md"},
        ),
        (
            "Dockerized Go web service (Go 1.26)",
            "docker-go",
            {"go.mod", "main.go", "Dockerfile", "compose.yaml", ".dockerignore", "DEPLOYMENT.md"},
        ),
        (
            "Dockerized Java web service (Java 21, Spring Boot)",
            "docker-java",
            {
                "pom.xml",
                "src/main/java/com/example/Application.java",
                "Dockerfile",
                "compose.yaml",
                ".dockerignore",
                "DEPLOYMENT.md",
            },
        ),
    ],
)
def test_supported_packaging_profiles_end_to_end(tmp_path, target, profile, packaged_paths):
    app = create_app(tmp_path / "data", ai_client=PackagingPlanGenerator(target))
    requirement_text = (
        "Build a small web application for users to create and retrieve notes. "
        "Validate input, return useful errors, and provide local setup and verification instructions."
    )

    with TestClient(app) as client:
        upload = client.post(
            "/api/generation/runs",
            files=[("requirements", ("requirements.md", requirement_text.encode()))],
            data={"deployment_target": target, "cloud_acknowledged": "true"},
        )
        if upload.status_code == 202:
            wait_for_run(client, upload.json()["id"])
        assert upload.status_code == 202
        run_id = upload.json()["id"]
        plan = client.get(f"/api/generation/runs/{run_id}").json()["plan"]
        assert plan["deployment_target"] == target

        approved = client.post(
            f"/api/generation/runs/{run_id}/approve",
            json={"acknowledge_questions": True},
        )
        if approved.status_code == 202:
            wait_for_run(client, approved.json()["id"])
        assert approved.status_code == 202
        completed = client.get(f"/api/generation/runs/{run_id}").json()
        assert completed["status"] == "complete", completed.get("error")
        assert completed["test_report"]["packaging"]["profile"] == profile
        assert all(
            check["result"] == "passed"
            for check in completed["test_report"]["packaging"]["checks"]
            if check["check"] not in {"Installer signing", "App signing"}
        )

        artifact = client.get(f"/api/generation/runs/{run_id}/artifact")
        assert artifact.status_code == 200
        with zipfile.ZipFile(BytesIO(artifact.content)) as archive:
            names = set(archive.namelist())
            assert packaged_paths <= names
            report = archive.read("AGENT_REPORT.md").decode("utf-8")
            assert f"Selected profile: {profile}." in report
            if profile == "windows-pyinstaller":
                build_requirements = archive.read("requirements-build.txt").decode("utf-8")
                build_instructions = archive.read("BUILD_WINDOWS.md").decode("utf-8")
                assert "-r requirements.txt" in build_requirements
                assert "PyInstaller>=6.14,<7" in build_requirements
                assert "python -m PyInstaller --clean --noconfirm --onefile --name app main.py" in build_instructions
                assert "The workbench does not run PyInstaller" in build_instructions
                assert completed["test_report"]["packaging"]["profile"] == profile
            elif profile == "macos-app":
                build_requirements = archive.read("requirements-build.txt").decode("utf-8")
                build_instructions = archive.read("BUILD_MACOS.md").decode("utf-8")
                assert "-r requirements.txt" in build_requirements
                assert "PyInstaller>=6.14,<7" in build_requirements
                assert "python -m PyInstaller --clean --noconfirm --windowed --name app main.py" in build_instructions
                assert "The workbench does not run PyInstaller" in build_instructions
                assert completed["test_report"]["packaging"]["profile"] == profile
                signing_check = next(
                    check for check in completed["test_report"]["packaging"]["checks"]
                    if check["check"] == "App signing"
                )
                assert signing_check["result"].startswith("not_run:")
            elif profile == "windows-inno":
                build_requirements = archive.read("requirements-build.txt").decode("utf-8")
                installer_script = archive.read("installer.iss").decode("utf-8")
                build_instructions = archive.read("BUILD_WINDOWS.md").decode("utf-8")
                assert "-r requirements.txt" in build_requirements
                assert "PyInstaller>=6.14,<7" in build_requirements
                assert "[Setup]" in installer_script
                assert re.search(r"(?m)^AppId=\{\{[0-9a-f-]{36}\}$", installer_script)
                assert "PrivilegesRequired=lowest" in installer_script
                assert 'Source: "dist\\app.exe"; DestDir: "{app}"' in installer_script
                assert "[Icons]" in installer_script and "[Run]" in installer_script
                assert "OutputDir=installer-output" in installer_script
                assert "ISCC.exe" in build_instructions
                assert "WINDOWS_SIGNING_CERT_THUMBPRINT" in build_instructions
                assert "signtool verify /pa /v" in build_instructions
                assert "certificate passwords" in build_instructions
                assert completed["test_report"]["packaging"]["profile"] == profile
                signing_check = next(
                    check for check in completed["test_report"]["packaging"]["checks"]
                    if check["check"] == "Installer signing"
                )
                assert signing_check["result"].startswith("not_run:")
            elif profile.startswith("docker-"):
                assert "Packaging template: Dockerfile: passed" in report
                dockerfile = archive.read("Dockerfile").decode("utf-8")
                compose = archive.read("compose.yaml").decode("utf-8")
                if profile == "docker-python":
                    assert "FROM python:3.12-slim" in dockerfile
                    assert 'CMD ["python", "main.py"]' in dockerfile
                    assert "${PORT:-8000}:8000" in compose
                elif profile == "docker-node":
                    assert "FROM node:22-alpine" in dockerfile
                    assert 'CMD ["npm", "start"]' in dockerfile
                    assert "${PORT:-3000}:3000" in compose
                elif profile == "docker-go":
                    assert "FROM golang:1.26-alpine AS build" in dockerfile
                    assert 'ENTRYPOINT ["/app/app"]' in dockerfile
                    assert "${PORT:-8080}:8080" in compose
                else:
                    assert "maven:3.9-eclipse-temurin-21-alpine AS build" in dockerfile
                    assert "eclipse-temurin:21-jre-alpine" in dockerfile
                    assert 'ENTRYPOINT ["java", "-jar", "/app/app.jar"]' in dockerfile
                    assert "SERVER_PORT: 8080" in compose


@pytest.mark.parametrize(
    ("target", "files", "message"),
    [
        (
            "Local Python application (Python 3.12)",
            {},
            "requires a root main.py entry point",
        ),
        (
            "Windows Python application (PyInstaller, Python 3.12)",
            {},
            "requires a root main.py entry point",
        ),
        (
            "macOS application bundle (Python 3.12)",
            {},
            "requires a root main.py entry point",
        ),
        (
            "Dockerized Node.js web service (Node.js 22)",
            {"package.json": '{"name":"missing-start"}', "server.js": ""},
            "requires a non-empty package.json scripts.start command",
        ),
        (
            "Dockerized Go web service (Go 1.26)",
            {"go.mod": "module example.com/sample", "main.go": "package service"},
            "must declare package main and func main()",
        ),
        (
            "Dockerized Java web service (Java 21, Spring Boot)",
            {
                "pom.xml": "<project><artifactId>sample</artifactId></project>",
                "src/main/java/com/example/Application.java": "public class Application {}",
            },
            "requires the spring-boot-starter-web dependency",
        ),
        (
            "Dockerized Java web service (Java 21, Spring Boot)",
            {
                "pom.xml": (
                    "<project><properties><java.version>21</java.version></properties>"
                    "<dependency><artifactId>spring-boot-starter-web</artifactId></dependency>"
                    "<plugin><artifactId>spring-boot-maven-plugin</artifactId></plugin></project>"
                ),
                "src/main/java/com/example/Application.java": (
                    "public class Application { public static void main(String[] args) {} }"
                ),
            },
            "requires a Java entry point",
        ),
    ],
)
def test_packaging_profiles_reject_incomplete_entrypoints(target, files, message):
    with pytest.raises(GenerationError, match=message):
        generation_module._apply_packaging_template(target, files)


def test_generation_tracks_requirement_traceability_and_ocr_for_scanned_pdfs(monkeypatch):
    plan = GenerationPlan(
        summary="Local notes app.",
        deployment_target="Local",
        requirements=["Users can save notes securely."],
        tasks=[
            {
                "title": "Design notes storage",
                "description": "Users can save notes securely and retrieve them later.",
                "acceptance_criteria": ["Saved notes persist locally."],
            },
            {
                "title": "Build notes API",
                "description": "Create the local API for reading and writing notes.",
                "acceptance_criteria": ["The API receives and stores note payloads."],
            },
            {
                "title": "Verify notes workflow",
                "description": "Support note lifecycle checks from create to read back.",
                "acceptance_criteria": ["Users confirm saved notes are returned."],
            },
        ],
    )
    traceability = generation_module._compute_traceability(plan)
    assert traceability == [{"requirement_id": "R1", "requirement": "Users can save notes securely.", "tasks": ["task-1"]}]

    class FakePage:
        def extract_text(self):
            return ""

        def get_text(self, *_args, **_kwargs):
            return ""

        def get_pixmap(self, dpi=None):
            class FakePixmap:
                width = 10
                height = 10
                samples = b"\x00" * 300

            return FakePixmap()

    class FakeReader:
        pages = [FakePage()]

    class FakeDocument:
        def __iter__(self):
            return iter([FakePage()])

        def close(self):
            return None

    monkeypatch.setattr(generation_module, "PdfReader", lambda *args, **kwargs: FakeReader())
    monkeypatch.setattr(generation_module, "fitz", type("FitzModule", (), {"open": lambda *args, **kwargs: FakeDocument()}))
    monkeypatch.setattr(generation_module, "Image", type("ImageModule", (), {"frombytes": lambda *args, **kwargs: object()}))
    monkeypatch.setattr(
        generation_module,
        "pytesseract",
        type("PytesseractModule", (), {"image_to_string": lambda *args, **kwargs: "Capture the user workflow and data retention requirements."}),
    )

    text = generation_module._decode_requirement("requirements.pdf", b"%PDF-1.4")
    assert "user workflow" in text.lower()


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
            data={"deployment_target": "Local", "cloud_acknowledged": "true"},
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
            self.correction_prompt = ""

        def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, object]:
            self.calls += 1
            if self.calls == 1:
                return {
                    "summary": "A valid plan.",
                    "deployment_target": "Local",
                    "requirements": ["Save notes locally."],
                    "tasks": [
                        "1. Create the notes API",
                        "2. Persist notes",
                        "3. Verify the notes workflow",
                    ],
                }
            self.correction_prompt = user_prompt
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
                    for index in range(1, 4)
                ],
            }

    generator = CorrectingGenerator()
    service = GenerationService(tmp_path, generator, logging.getLogger("test-generation"))

    plan = service._ask_agent("supervisor", "Create a plan.", GenerationPlan)

    assert len(plan.tasks) == 3
    assert generator.calls == 2
    assert "Required JSON schema" in generator.correction_prompt
    assert "acceptance_criteria" in generator.correction_prompt
    assert "do not use numbered task strings" in generator.correction_prompt


@pytest.mark.parametrize("with_source", [False, True])
def test_generation_uses_selected_provider_and_model_for_each_agent_stage(tmp_path, with_source):
    calls = []
    agent = StubPlanSuggestionGenerator()

    def client_factory(provider, model):
        calls.append((provider, model))
        return agent

    service = GenerationService(
        tmp_path,
        agent,
        logging.getLogger("test-generation-provider-routing"),
        ai_client_factory=client_factory,
    )
    settings = {
        "supervisor": {"provider": "gemini", "model": "flash-plan", "fallback_to_ollama": False},
        "context": {"provider": "gemini", "model": "flash-context", "fallback_to_ollama": False},
        "code_generator": {"provider": "groq", "model": "Qwen3.8-27B", "fallback_to_ollama": False},
        "reviewer": {"provider": "groq", "model": "gpt-oss-120b", "fallback_to_ollama": False},
        "tester": {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_to_ollama": False},
    }
    source = BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("notes.py", "NOTES = []\n")
    run_id = service.create_run(
        [("requirements.md", b"Build a local notes application with persistent storage, clear input validation, useful errors, and a practical test plan for core user workflows.")],
        source.getvalue() if with_source else None,
        "Custom local deployment",
        role_settings=settings,
    )

    service.analyze(run_id)
    service.approve(run_id, acknowledge_questions=True)
    service.generate(run_id)

    completed = service.get_run(run_id)
    assert completed["status"] == "complete"
    # The context agent only picks from uploaded source, so it has no work without it.
    assert calls == [
        ("gemini", "flash-plan"),
        *([("gemini", "flash-context")] if with_source else []),
        ("groq", "Qwen3.8-27B"),
        ("groq", "gpt-oss-120b"),
        ("ollama", "qwen2.5-coder:3b"),
    ]
    assert completed["token_usage"]["total_tokens"] > 0
    assert completed["token_usage"]["by_provider"]["groq"]["total_tokens"] > 0
    with zipfile.ZipFile(service.get_artifact(run_id)) as archive:
        report = archive.read("AGENT_REPORT.md").decode("utf-8")
    assert "supervisor: configured gemini / flash-plan; used gemini / flash-plan." in report
    assert "reviewer: configured groq / gpt-oss-120b; used groq / gpt-oss-120b." in report
    assert ("context: not used (no readable source was uploaded)." in report) is not with_source
    assert "Run estimate:" in report


def test_generation_falls_back_to_ollama_and_records_the_actual_provider(tmp_path):
    agent = StubPlanSuggestionGenerator()
    calls = []

    def client_factory(provider, model):
        calls.append((provider, model))
        if provider == "groq":
            raise AIServiceUnavailableError("Provider unavailable.")
        return agent

    settings = {
        role: {"provider": "ollama", "model": "qwen2.5-coder:3b", "fallback_to_ollama": False}
        for role in ("supervisor", "context", "code_generator", "reviewer", "tester")
    }
    settings["supervisor"] = {
        "provider": "groq",
        "model": "configured-cloud-model",
        "fallback_to_ollama": True,
    }
    service = GenerationService(
        tmp_path,
        agent,
        logging.getLogger("test-generation-fallback"),
        ai_client_factory=client_factory,
    )
    run_id = service.create_run(
        [("requirements.md", b"Build a local notes application with persistent storage, clear input validation, useful errors, and testable workflows.")],
        None,
        "Custom local deployment",
        role_settings=settings,
    )

    service.analyze(run_id)
    run = service.get_run(run_id)

    assert run["status"] == "awaiting_approval"
    assert run["roles"]["supervisor"]["fallback_used"] is True
    assert run["roles"]["supervisor"]["actual_provider"] == "ollama"
    assert run["roles"]["supervisor"]["actual_model"] == "qwen2.5-coder:3b"
    assert calls[:2] == [
        ("groq", "configured-cloud-model"),
        ("ollama", "qwen2.5-coder:3b"),
    ]


def test_cloud_generation_requires_explicit_data_transfer_acknowledgement(tmp_path):
    app = create_app(tmp_path / "data", ai_client=StubPlanSuggestionGenerator())
    roles = {
        role: {
            "provider": "ollama" if role != "supervisor" else "gemini",
            "model": "test-model",
            "fallback_to_ollama": False,
        }
        for role in ("supervisor", "context", "code_generator", "reviewer", "tester")
    }
    requirements = (
        "Build a local notes application with persistent storage, clear validation, "
        "helpful errors, safe behavior, and a practical test workflow."
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/generation/runs",
            files=[("requirements", ("requirements.md", requirements.encode()))],
            data={"roles": json.dumps(roles)},
        )

    assert response.status_code == 422
    assert "Acknowledge" in response.json()["detail"]


def test_run_usage_and_report_are_role_specific_and_never_expose_api_keys(tmp_path, monkeypatch):
    secret = "never-return-this-provider-secret"
    monkeypatch.setenv("GROQ_API_KEY", secret)
    app = create_app(tmp_path / "data", ai_client=StubPlanSuggestionGenerator())
    roles = {
        role: {
            "provider": "ollama",
            "model": f"local-model-{role}",
            "fallback_to_ollama": False,
        }
        for role in ("supervisor", "context", "code_generator", "reviewer", "tester")
    }
    source_buffer = BytesIO()
    with zipfile.ZipFile(source_buffer, "w") as source_archive:
        source_archive.writestr("config.txt", f"provider_token={secret}")
    requirements = (
        "Build a local notes application with persistent storage, safe input validation, "
        f"useful errors, a clear user workflow, verifiable acceptance criteria, and token {secret}."
    )

    with TestClient(app) as client:
        provider_response = client.get("/api/ai/providers")
        upload = client.post(
            "/api/generation/runs",
            files=[
                ("requirements", ("requirements.md", requirements.encode())),
                ("source_zip", ("source.zip", source_buffer.getvalue())),
            ],
            data={"roles": json.dumps(roles)},
        )
        if upload.status_code == 202:
            wait_for_run(client, upload.json()["id"])
        assert upload.status_code == 202, upload.json()
        run_id = upload.json()["id"]
        approved = client.post(
            f"/api/generation/runs/{run_id}/approve",
            json={"acknowledge_questions": True},
        )
        if approved.status_code == 202:
            wait_for_run(client, approved.json()["id"])
        assert approved.status_code == 202
        run = client.get(f"/api/generation/runs/{run_id}").json()
        artifact = client.get(f"/api/generation/runs/{run_id}/artifact")

    response_text = json.dumps(provider_response.json()) + json.dumps(run)
    assert secret not in response_text
    assert run["status"] == "complete"
    assert run["roles"]["code_generator"]["provider"] == "ollama"
    assert run["token_usage"]["total_tokens"] > 0
    assert run["token_usage"]["by_provider"]["ollama"]["total_tokens"] > 0
    assert run["daily_usage"]["ollama"]["tokens"] > 0
    assert run["daily_usage"]["ollama"]["cap"] is None
    assert artifact.status_code == 200
    run_directory = tmp_path / "data" / "generations" / run_id
    assert secret not in (run_directory / "run.json").read_text(encoding="utf-8")
    assert not (run_directory / "source-context.zip").exists()
    assert not (run_directory / "requirements").exists()
    with zipfile.ZipFile(BytesIO(artifact.content)) as archive:
        report = archive.read("AGENT_REPORT.md").decode("utf-8")
    assert "supervisor: configured ollama / local-model-supervisor" in report
    assert "code_generator: configured ollama / local-model-code_generator" in report
    assert "Run estimate:" in report
    assert secret not in report
    assert secret.encode() not in artifact.content
    assert secret not in (tmp_path / "data" / "app.log").read_text(encoding="utf-8")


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
            data={"deployment_target": "Local", "cloud_acknowledged": "true"},
        )
        if upload.status_code == 202:
            wait_for_run(client, upload.json()["id"])
        assert upload.status_code == 202
        run = client.get(f"/api/generation/runs/{upload.json()['id']}")
        assert run.status_code == 200
        assert run.json()["status"] == "failed"
        assert run.json()["error"] == "supervisor: Ollama is offline."

    log_contents = (tmp_path / "data" / "app.log").read_text(encoding="utf-8")
    assert "Generation failed run_id=" in log_contents
    assert "error_type=AIServiceUnavailableError" in log_contents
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
            data={"cloud_acknowledged": "true"},
        )
        if upload.status_code == 202:
            wait_for_run(client, upload.json()["id"])
        run_id = upload.json()["id"]
        approved = client.post(
            f"/api/generation/runs/{run_id}/approve",
            json={"acknowledge_questions": True},
        )
        if approved.status_code == 202:
            wait_for_run(client, approved.json()["id"])
        assert approved.status_code == 202
        assert client.get(f"/api/generation/runs/{run_id}").json()["status"] == "failed"

        retried = client.post(f"/api/generation/runs/{run_id}/retry")
        if retried.status_code == 202:
            wait_for_run(client, retried.json()["id"])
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
        if retried.status_code == 202:
            wait_for_run(client, retried.json()["id"])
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
