from __future__ import annotations

from dataclasses import dataclass
import importlib.resources
from io import BytesIO
import json
import logging
import os
import re
import shutil
import subprocess
import threading
from time import monotonic, sleep
from typing import Callable, Literal
from uuid import uuid4
import zipfile

from pydantic import BaseModel, Field

from workbench.project_tests import ProjectKind, is_test_file, project_kind


MAX_SANDBOX_OUTPUT_BYTES = 64_000
MAX_SANDBOX_INPUT_BYTES = 11_000_000
SANDBOX_TIMEOUT_SECONDS = 90
SANDBOX_TEST_TIMEOUT_SECONDS = 60
SANDBOX_WEB_TIMEOUT_SECONDS = 210
SANDBOX_WEB_TEST_TIMEOUT_SECONDS = 150
SANDBOX_MEMORY = "512m"
SANDBOX_PIDS_LIMIT = "128"
SANDBOX_CPUS = "1"

# What the web container offers generated apps. Keep it in step with sandbox/web/requirements.txt.
WEB_LIBRARIES = (
    "Flask, Flask-SQLAlchemy, Flask-Login, Flask-WTF, FastAPI, Uvicorn, Django, SQLAlchemy, Jinja2, "
    "python-multipart, httpx, requests, python-dotenv, pydantic-settings, Waitress and Gunicorn"
)


@dataclass(frozen=True)
class _Limits:
    memory: str
    pids: str
    tmp: str
    test_seconds: int
    total_seconds: int
    extra: tuple[str, ...] = ()


def _limits(kind: ProjectKind) -> _Limits:
    if kind == "web":
        # Chromium needs shared memory; this is the container's own, not the host's.
        return _Limits("1536m", "256", "256m", SANDBOX_WEB_TEST_TIMEOUT_SECONDS,
                       SANDBOX_WEB_TIMEOUT_SECONDS, ("--shm-size=256m",))
    return _Limits(SANDBOX_MEMORY, SANDBOX_PIDS_LIMIT, "64m",
                   SANDBOX_TEST_TIMEOUT_SECONDS, SANDBOX_TIMEOUT_SECONDS)


def container_source(name: str) -> str:
    """The text of a file that runs inside the container, not here."""
    return importlib.resources.files("workbench").joinpath(name).read_text(encoding="utf-8")


class SandboxTestResult(BaseModel):
    status: Literal["passed", "failed", "timed_out", "not_run"]
    summary: str
    output: str = ""
    duration_seconds: float = 0
    return_code: int | None = None
    # Test files that failed because of their own mistakes, not because of the app.
    broken_tests: list[str] = Field(default_factory=list)


class DockerTestSandbox:
    def __init__(
        self,
        logger: logging.Logger,
        runtime: str | None = None,
        image: str | None = None,
        web_image: str | None = None,
    ) -> None:
        self.logger = logger
        self.runtime = runtime or os.environ.get("AI_WORKBENCH_CONTAINER_RUNTIME", "docker")
        self.image = image or os.environ.get("AI_WORKBENCH_SANDBOX_IMAGE", "ai-workbench-python-sandbox:1")
        self.web_image = web_image or os.environ.get("AI_WORKBENCH_WEB_SANDBOX_IMAGE", "ai-workbench-web-sandbox:1")
        for name in (self.image, self.web_image):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*", name):
                raise ValueError("The sandbox image must be a local image name, not a command or argument list.")

    def executable(self) -> str | None:
        return shutil.which(self.runtime)

    def container_options(self, kind: ProjectKind) -> tuple[list[str], str]:
        """The restrictions that every container for generated code gets, and its image."""
        limits = _limits(kind)
        return [
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--pids-limit={limits.pids}",
            f"--memory={limits.memory}",
            f"--memory-swap={limits.memory}",
            f"--cpus={SANDBOX_CPUS}",
            *limits.extra,
            "--user=65534:65534",
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,nodev,size={limits.tmp},mode=1777",
            "--tmpfs",
            "/work:rw,noexec,nosuid,nodev,size=128m,mode=1777",
            "--workdir",
            "/work",
        ], self.web_image if kind == "web" else self.image

    def run_python_tests(
        self,
        files: dict[str, str],
        cancelled: Callable[[], bool] | None = None,
    ) -> SandboxTestResult:
        test_files = [
            path
            for path in files
            if path.casefold().endswith(".py") and is_test_file(path)
        ]
        if not test_files:
            return SandboxTestResult(
                status="not_run",
                summary="No Python test files were generated; sandbox tests were not run.",
            )

        executable = self.executable()
        if executable is None:
            return SandboxTestResult(
                status="not_run",
                summary=f"Python tests were not run: container runtime '{self.runtime}' is not installed.",
            )

        kind = project_kind(files)
        limits = _limits(kind)
        options, image = self.container_options(kind)
        archive_buffer = BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, content in files.items():
                archive.writestr(path, content)
        payload = archive_buffer.getvalue()

        container_name = f"ai-workbench-test-{uuid4().hex}"
        command = [
            executable,
            "run",
            "--rm",
            "--interactive",
            "--name",
            container_name,
            *options,
            image,
            "python",
            "-c",
            container_source("sandbox_runner.py"),
            kind,
            str(limits.test_seconds),
            container_source("sandbox_checks.py"),
        ]
        started = monotonic()
        output = bytearray()
        output_lock = threading.Lock()
        timed_out = False
        cancelled_run = False
        process: subprocess.Popen[bytes] | None = None

        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

            def drain_output() -> None:
                assert process is not None and process.stdout is not None
                while chunk := process.stdout.read(8192):
                    with output_lock:
                        output.extend(chunk)
                        if len(output) > MAX_SANDBOX_OUTPUT_BYTES:
                            del output[: len(output) - MAX_SANDBOX_OUTPUT_BYTES]

            reader = threading.Thread(target=drain_output, daemon=True)
            reader.start()
            assert process.stdin is not None
            try:
                process.stdin.write(payload)
                process.stdin.close()
            except BrokenPipeError:
                process.stdin.close()

            deadline = started + limits.total_seconds
            while process.poll() is None:
                if cancelled is not None and cancelled():
                    cancelled_run = True
                    break
                if monotonic() >= deadline:
                    timed_out = True
                    break
                sleep(0.2)

            if timed_out or cancelled_run:
                self.remove_container(executable, container_name)
                process.kill()
                process.wait()
            reader.join(timeout=2)
        except (OSError, subprocess.SubprocessError) as error:
            self.logger.warning("Sandbox test runner unavailable: %s", error)
            if process is not None and process.poll() is None:
                self.remove_container(executable, container_name)
                process.kill()
                process.wait()
            return SandboxTestResult(
                status="not_run",
                summary=f"Python tests were not run because the sandbox runner failed: {error}",
                output=self._decoded_output(output),
                duration_seconds=round(monotonic() - started, 2),
            )

        captured = self._decoded_output(output)
        marker = output.decode("utf-8", errors="replace").rstrip().splitlines()[-1:]
        result_marker = marker[0] if marker else ""
        if cancelled_run:
            return SandboxTestResult(
                status="not_run",
                summary="Sandbox tests were stopped because the generation run was cancelled.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
            )
        if timed_out:
            return SandboxTestResult(
                status="timed_out",
                summary=f"Python tests exceeded the {limits.total_seconds}-second sandbox limit.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
            )
        if result_marker == "AI_WORKBENCH_TEST_RESULT=passed":
            return SandboxTestResult(
                status="passed",
                summary="Generated Python tests passed inside the isolated container.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
                return_code=0,
            )
        if result_marker == "AI_WORKBENCH_TEST_RESULT=failed":
            return SandboxTestResult(
                status="failed",
                summary="Generated Python tests failed inside the isolated container.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
                return_code=process.returncode,
                broken_tests=self._broken_tests(captured),
            )
        if result_marker.startswith("AI_WORKBENCH_TEST_RESULT=missing:"):
            libraries = ", ".join(result_marker.partition("missing:")[2].split(","))
            return SandboxTestResult(
                status="not_run",
                summary=f"Tests could not run: the test container does not have {libraries}.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
                return_code=process.returncode,
            )
        if result_marker == "AI_WORKBENCH_TEST_RESULT=timed_out":
            return SandboxTestResult(
                status="timed_out",
                summary=f"Python tests exceeded the {limits.test_seconds}-second sandbox limit.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
            )
        if result_marker == "AI_WORKBENCH_TEST_RESULT=not_run":
            return SandboxTestResult(
                status="not_run",
                summary="Python tests were not run because pytest or Playwright is missing from the configured sandbox image.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
                return_code=process.returncode,
            )
        if "AI_WORKBENCH_TEST_STARTED" in captured:
            return SandboxTestResult(
                status="failed",
                summary="The sandbox stopped before the Python test runner reported a result.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
                return_code=process.returncode,
            )
        return SandboxTestResult(
            status="not_run",
            summary=(
                f"Python tests were not run: the sandbox image {image} is unavailable or its "
                "test runner could not start. See the test output and the sandbox setup steps in the README."
            ),
            output=captured,
            duration_seconds=round(monotonic() - started, 2),
            return_code=process.returncode,
        )

    @staticmethod
    def _broken_tests(output: str) -> list[str]:
        reports = re.findall(r"^AI_WORKBENCH_TEST_BROKEN=(.*)$", output, re.MULTILINE)
        try:
            paths = json.loads(reports[-1]) if reports else []
        except json.JSONDecodeError:
            return []
        return [path for path in paths if isinstance(path, str)] if isinstance(paths, list) else []

    @staticmethod
    def _decoded_output(output: bytearray) -> str:
        text = output.decode("utf-8", errors="replace")
        if len(output) >= MAX_SANDBOX_OUTPUT_BYTES:
            text = "[Earlier sandbox output truncated.]\n" + text
        return text

    def remove_container(self, executable: str, container_name: str) -> None:
        try:
            subprocess.run(
                [executable, "rm", "--force", container_name],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            self.logger.warning("Could not stop sandbox container %s: %s", container_name, error)
