"""Run complex document parsers in a disposable process with a deadline."""
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

from workbench.settings import positive_seconds


def extract_requirement(filename: str, content: bytes) -> str:
    from workbench.generation import GenerationError, _decode_requirement

    if Path(filename).suffix.lower() not in {".pdf", ".docx"}:
        return _decode_requirement(filename, content)
    timeout = positive_seconds("AI_WORKBENCH_EXTRACTION_TIMEOUT_SECONDS", 120)
    environment = os.environ.copy()
    # Also works when launched with uvicorn --app-dir rather than an editable install.
    source_root = str(Path(__file__).resolve().parents[1])
    environment["PYTHONPATH"] = source_root + os.pathsep + environment.get("PYTHONPATH", "")
    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "workbench.extract_document", filename],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=environment, start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except OSError as error:
        raise GenerationError(f"{filename}: could not start document extraction.") from error
    try:
        output, _ = process.communicate(input=content, timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            try:
                subprocess.run(
                    [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"),
                     "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.kill()
        process.communicate()
        raise GenerationError(f"{filename}: document extraction exceeded its {timeout:g}-second limit.") from None
    try:
        result = json.loads(output)
        if process.returncode != 0 or not isinstance(result, dict):
            raise ValueError
        if "error" in result:
            raise GenerationError(f"{filename}: {result['error']}")
        text = result["text"]
        if not isinstance(text, str):
            raise ValueError
        return text
    except (ValueError, KeyError, TypeError) as error:
        raise GenerationError(f"{filename}: document extraction failed.") from error


def main():
    # Parser diagnostics must never be mixed with the structured response.
    with redirect_stdout(sys.stderr):
        from workbench.generation import GenerationError, MAX_REQUIREMENT_BYTES, _decode_requirement
        try:
            content = sys.stdin.buffer.read(MAX_REQUIREMENT_BYTES + 1)
            if len(content) > MAX_REQUIREMENT_BYTES:
                raise GenerationError("Document exceeds the 12 MB upload limit.")
            result = {"text": _decode_requirement(sys.argv[1], content)}
        except GenerationError as error:
            result = {"error": str(error)}
        except Exception:
            result = {"error": "Could not read this document."}
    sys.stdout.write(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
