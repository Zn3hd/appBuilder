import pytest
from fastapi.testclient import TestClient

from workbench.ai import AIServiceUnavailableError
from workbench.main import create_app
from workbench.schemas import SuggestedTask, WorkspacePlanSuggestion
from workbench.storage import WorkspaceStore


class StubPlanSuggestionGenerator:
    def __init__(
        self,
        suggestion: WorkspacePlanSuggestion | None = None,
        error: Exception | None = None,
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
        self.call: tuple[str, str] | None = None

    def suggest_plan(self, workspace_name: str, description: str) -> WorkspacePlanSuggestion:
        if self.error is not None:
            raise self.error
        self.call = workspace_name, description
        return self.suggestion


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
        assert ai_client.call == ("Sample", "A local-first note-taking app.")
        assert client.get(f"/api/workspaces/{workspace['id']}/plan").status_code == 404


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
