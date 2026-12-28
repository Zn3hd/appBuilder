"""Runs a project's tests inside the test container.

The workbench never runs this itself: it sends the source of this file into the
container. So it may use only the standard library, and nothing from workbench.
"""
import http.client
import importlib.metadata
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import sys
import time
import zipfile

WORKSPACE = Path("/work/project")
CHECKS = Path("/work/checks")
BROKEN_TESTS = Path("/tmp/broken_tests.json")
APP_LOG = Path("/tmp/app.log")
MAX_INPUT_BYTES = 11_000_000
MAX_FILES = 120
APP_START_SECONDS = 30
RESULT = "AI_WORKBENCH_TEST_RESULT="


def stop(message):
    print(message)
    raise SystemExit(125)


def unpack(payload):
    if len(payload) > MAX_INPUT_BYTES:
        stop("Sandbox input exceeded the project size limit.")
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES:
            stop("Sandbox input exceeded the file count limit.")
        for entry in entries:
            path = PurePosixPath(entry.filename)
            mode = entry.external_attr >> 16
            if (path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts)
                    or (mode & 0o170000) == 0o120000):
                stop("Sandbox input contained an unsafe path.")
            destination = WORKSPACE.joinpath(*path.parts)
            if entry.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(entry))


def missing_libraries(project, output):
    """Libraries the project asks for that this container lacks, if they broke the run."""
    wanted = set(re.findall(r"No module named '(\w+)", output))
    own = {path.stem for path in project.iterdir()}
    requirements = project / "requirements.txt"
    if not wanted - own or not requirements.is_file():
        return []
    missing = []
    for line in requirements.read_text(encoding="utf-8", errors="replace").splitlines():
        name = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if name is None:
            continue
        try:
            importlib.metadata.distribution(name[1])
        except importlib.metadata.PackageNotFoundError:
            missing.append(name[1])
    return missing


def readable_log(text):
    """The app's own messages, without request lines: their port numbers change on every run."""
    return "\n".join(line for line in text.splitlines() if " HTTP/1." not in line)[-6000:].strip()


def app_log():
    return readable_log(APP_LOG.read_text(encoding="utf-8", errors="replace"))


def listening_ports():
    ports = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        ports.update(int(row.split()[1].rpartition(":")[2], 16) for row in rows if row.split()[3] == "0A")
    # Nothing else runs here, so a listening port belongs to the app. Prefer the one it was given.
    return sorted(ports, key=lambda port: (port != 8000, port))


def answers(port):
    connection = http.client.HTTPConnection("localhost", port, timeout=5)
    try:
        connection.request("GET", "/")
        connection.getresponse()
        return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def start_app(environment):
    """Start `python main.py`. Returns the process and its port, or no port with the reason printed."""
    with APP_LOG.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-u", "main.py"], cwd=WORKSPACE, env={**environment, "PORT": "8000"},
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    deadline = time.monotonic() + APP_START_SECONDS
    while time.monotonic() < deadline:
        for port in listening_ports():
            if answers(port):
                return process, port
        if process.poll() is not None:
            print(f"The web app did not start: `python main.py` ended with exit code {process.returncode}.")
            return process, None
        time.sleep(0.2)
    print(f"The web app did not start: nothing answered on PORT 8000 within {APP_START_SECONDS} seconds.")
    return process, None


def run_tests(arguments, environment, seconds):
    """Return the result word and the test output."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-c", "/dev/null", f"--rootdir={WORKSPACE}",
             "-p", "no:cacheprovider", "-p", "sandbox_checks", *arguments],
            cwd=WORKSPACE, env={**environment, "PYTHONPATH": str(CHECKS)},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=seconds, check=False,
        )
    except subprocess.TimeoutExpired as error:
        return "timed_out", (error.stdout or b"").decode("utf-8", errors="replace")
    return "passed" if result.returncode == 0 else "failed", result.stdout.decode("utf-8", errors="replace")


def prepare(payload, checks_source):
    unpack(payload)
    CHECKS.mkdir(exist_ok=True)
    (CHECKS / "sandbox_checks.py").write_text(checks_source, encoding="utf-8")


def main(kind, seconds, selection=()):
    for library in ("pytest", "playwright") if kind == "web" else ("pytest",):
        if importlib.util.find_spec(library) is None:
            print(f"{library} is not installed in the configured sandbox image.")
            print(f"{RESULT}not_run")
            raise SystemExit(125)

    print("AI_WORKBENCH_TEST_STARTED", flush=True)
    BROKEN_TESTS.unlink(missing_ok=True)
    environment = {
        name: os.environ[name] for name in ("PATH", "PLAYWRIGHT_BROWSERS_PATH") if name in os.environ
    }
    environment.update(HOME="/tmp", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1")

    status, output, arguments = "failed", "", list(selection)
    app, port = start_app(environment) if kind == "web" else (None, None)
    try:
        if port is not None:
            arguments += ["-p", "playwright", "-o", f"base_url=http://localhost:{port}"]
        if kind != "web" or port is not None:
            status, output = run_tests(arguments, environment, seconds)
    finally:
        if app is not None:
            try:
                os.killpg(app.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    if kind == "web" and status != "passed" and app_log():
        output = f"Messages from the app:\n{app_log()}\n\n{output}"
    print(output[-60_000:])

    if status == "failed" and (missing := missing_libraries(WORKSPACE, output)):
        status = "missing:" + ",".join(missing)
    if BROKEN_TESTS.is_file():
        print(f"AI_WORKBENCH_TEST_BROKEN={json.dumps(json.loads(BROKEN_TESTS.read_text()))}")
    print(f"{RESULT}{status}")


if __name__ == "__main__":
    if sys.argv[0] == "-c":  # Sent as text, with the project on stdin. Otherwise both are already here.
        prepare(sys.stdin.buffer.read(MAX_INPUT_BYTES + 1), sys.argv[3])
        main(sys.argv[1], float(sys.argv[2]))
    else:
        main(sys.argv[1], float(sys.argv[2]), sys.argv[3:])
