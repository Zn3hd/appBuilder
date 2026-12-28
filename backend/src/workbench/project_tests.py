"""Decides which kind of automated tests suit a generated project."""
from __future__ import annotations

from pathlib import PurePosixPath
import re
from typing import Literal

ProjectKind = Literal["web", "python", "other"]

# Importing one of these means `python main.py` is expected to start a web server.
_WEB_IMPORT = re.compile(
    r"^[ \t]*(?:from|import)[ \t]+(?:flask|fastapi|django|starlette|uvicorn|bottle|tornado|sanic|quart"
    r"|falcon|pyramid|cherrypy|litestar|waitress|streamlit|gradio|nicegui|dash|http\.server|wsgiref)\b",
    re.MULTILINE,
)


def is_test_file(path: str) -> bool:
    parts = PurePosixPath(path.casefold()).parts
    return ("tests" in parts[:-1] or parts[-1].startswith("test_")
            or parts[-1].endswith("_test.py"))


def project_kind(files: dict[str, str]) -> ProjectKind:
    # A pattern still works while the source has a syntax error; parsing would not.
    source = {path: text for path, text in files.items()
              if path.casefold().endswith(".py") and not is_test_file(path)}
    if "main.py" in source and any(_WEB_IMPORT.search(text) for text in source.values()):
        return "web"
    return "python" if source else "other"


_COMMON_RULES = (
    "Name each file tests/test_<name>.py, use new names, and do not add conftest.py or other files. "
    "There is no internet access."
)

TEST_INSTRUCTIONS: dict[ProjectKind, str] = {
    "web": (
        "Test files: return one or two pytest files that test this web app in a real browser with "
        "Playwright. Use the `page` fixture from pytest-playwright. The app is already running: "
        "page.goto(\"/\") opens it. Do not start it and do not import its code. Find elements with "
        "page.get_by_role(...) or page.get_by_label(...), using only text that appears in the source "
        "below. Check results with expect(...) from playwright.sync_api. All tests share one running "
        "app and its data, so each test must create what it needs, with its own unique text. "
        + _COMMON_RULES
    ),
    "python": (
        "Test files: return one or two pytest files that import this project's modules and check the "
        "acceptance criteria. Use only names that exist in the source below, plus pytest, the standard "
        "library and the libraries in requirements.txt. " + _COMMON_RULES
    ),
    "other": "Test files: return an empty files list. Automated tests are not run for this kind of project.",
}

HOW_TO_RUN: dict[ProjectKind, list[str]] = {
    "web": [
        "Start the app with `python main.py`, leave it running, then in a second terminal run:", "",
        "```", "python -m pip install pytest pytest-playwright", "python -m playwright install chromium",
        "python -m pytest -o base_url=http://127.0.0.1:8000", "```", "",
    ],
    "python": ["```", "python -m pip install pytest", "python -m pytest", "```", ""],
    "other": [],
}
