from __future__ import annotations

from io import BytesIO
import logging
import os
from pathlib import PurePosixPath
import re
import shutil
import subprocess
import threading
from time import monotonic, sleep
from typing import Callable, Literal
from uuid import uuid4
import zipfile

from pydantic import BaseModel


MAX_SANDBOX_OUTPUT_BYTES = 64_000
MAX_SANDBOX_INPUT_BYTES = 11_000_000
SANDBOX_TIMEOUT_SECONDS = 90
SANDBOX_TEST_TIMEOUT_SECONDS = 60
SANDBOX_MEMORY = "512m"
SANDBOX_PIDS_LIMIT = "128"
SANDBOX_CPUS = "1"

_PYTEST_BOOTSTRAP = r"""
import io
import importlib.util
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import zipfile

workspace = Path("/work/project")
workspace.mkdir(parents=True, exist_ok=True)
payload = sys.stdin.buffer.read(11_000_001)
if len(payload) > 11_000_000:
    print("Sandbox input exceeded the project size limit.")
    raise SystemExit(125)

with zipfile.ZipFile(io.BytesIO(payload)) as archive:
    entries = archive.infolist()
    if len(entries) > 100:
        print("Sandbox input exceeded the file count limit.")
        raise SystemExit(125)
    for entry in entries:
        path = PurePosixPath(entry.filename)
        mode = entry.external_attr >> 16
        if (path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts)
                or (mode & 0o170000) == 0o120000):
            print("Sandbox input contained an unsafe path.")
            raise SystemExit(125)
        destination = workspace.joinpath(*path.parts)
        if entry.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(entry))

if importlib.util.find_spec("pytest") is None:
    print("Pytest is not installed in the configured sandbox image.")
    print("AI_WORKBENCH_TEST_RESULT=not_run")
    raise SystemExit(125)

print("AI_WORKBENCH_TEST_STARTED", flush=True)
try:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-c", "/dev/null"],
        cwd=workspace,
        env={"PATH": os.environ.get("PATH", ""), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
        check=False,
    )
except subprocess.TimeoutExpired as error:
    output = error.stdout or b""
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    print(output[-64000:])
    print("AI_WORKBENCH_TEST_RESULT=timed_out")
else:
    print(result.stdout[-64000:])
    print(f"AI_WORKBENCH_TEST_RESULT={'passed' if result.returncode == 0 else 'failed'}")
"""


class SandboxTestResult(BaseModel):
    status: Literal["passed", "failed", "timed_out", "not_run"]
    summary: str
    output: str = ""
    duration_seconds: float = 0
    return_code: int | None = None


class DockerTestSandbox:
    def __init__(
        self,
        logger: logging.Logger,
        runtime: str | None = None,
        image: str | None = None,
    ) -> None:
        self.logger = logger
        self.runtime = runtime or os.environ.get("AI_WORKBENCH_CONTAINER_RUNTIME", "docker")
        self.image = image or os.environ.get("AI_WORKBENCH_SANDBOX_IMAGE", "ai-workbench-python-sandbox:1")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*", self.image):
            raise ValueError("The sandbox image must be a local image name, not a command or argument list.")

    def run_python_tests(
        self,
        files: dict[str, str],
        cancelled: Callable[[], bool] | None = None,
    ) -> SandboxTestResult:
        test_files = [
            path
            for path in files
            if path.casefold().endswith(".py")
            and (
                PurePosixPath(path).name.casefold().startswith("test_")
                or PurePosixPath(path).name.casefold().endswith("_test.py")
                or "tests" in {part.casefold() for part in PurePosixPath(path).parts[:-1]}
            )
        ]
        if not test_files:
            return SandboxTestResult(
                status="not_run",
                summary="No Python test files were generated; sandbox tests were not run.",
            )

        executable = shutil.which(self.runtime)
        if executable is None:
            return SandboxTestResult(
                status="not_run",
                summary=f"Python tests were not run: container runtime '{self.runtime}' is not installed.",
            )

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
            "--pull=never",
            "--name",
            container_name,
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--pids-limit={SANDBOX_PIDS_LIMIT}",
            f"--memory={SANDBOX_MEMORY}",
            f"--memory-swap={SANDBOX_MEMORY}",
            f"--cpus={SANDBOX_CPUS}",
            "--user=65534:65534",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
            "--tmpfs",
            "/work:rw,noexec,nosuid,nodev,size=128m,mode=1777",
            "--workdir",
            "/work",
            "--env",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
            self.image,
            "python",
            "-c",
            _PYTEST_BOOTSTRAP,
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

            deadline = started + SANDBOX_TIMEOUT_SECONDS
            while process.poll() is None:
                if cancelled is not None and cancelled():
                    cancelled_run = True
                    break
                if monotonic() >= deadline:
                    timed_out = True
                    break
                sleep(0.2)

            if timed_out or cancelled_run:
                self._stop_container(executable, container_name)
                process.kill()
                process.wait()
            reader.join(timeout=2)
        except (OSError, subprocess.SubprocessError) as error:
            self.logger.warning("Sandbox test runner unavailable: %s", error)
            if process is not None and process.poll() is None:
                self._stop_container(executable, container_name)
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
                summary=f"Python tests exceeded the {SANDBOX_TIMEOUT_SECONDS}-second sandbox limit.",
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
            )
        if result_marker == "AI_WORKBENCH_TEST_RESULT=timed_out":
            return SandboxTestResult(
                status="timed_out",
                summary=f"Python tests exceeded the {SANDBOX_TEST_TIMEOUT_SECONDS}-second sandbox limit.",
                output=captured,
                duration_seconds=round(monotonic() - started, 2),
            )
        if result_marker == "AI_WORKBENCH_TEST_RESULT=not_run":
            return SandboxTestResult(
                status="not_run",
                summary="Python tests were not run because pytest is missing from the configured sandbox image.",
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
                "Python tests were not run: the configured sandbox image is unavailable or its "
                "test runner could not start. See the test output and sandbox setup instructions."
            ),
            output=captured,
            duration_seconds=round(monotonic() - started, 2),
            return_code=process.returncode,
        )

    @staticmethod
    def _decoded_output(output: bytearray) -> str:
        text = output.decode("utf-8", errors="replace")
        if len(output) >= MAX_SANDBOX_OUTPUT_BYTES:
            text = "[Earlier sandbox output truncated.]\n" + text
        return text

    def _stop_container(self, executable: str, container_name: str) -> None:
        try:
            subprocess.run(
                [executable, "rm", "--force", container_name],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            self.logger.warning("Could not stop sandbox container %s: %s", container_name, error)
