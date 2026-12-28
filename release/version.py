"""Choose the next version: major.minor from pyproject.toml, the rest from release tags."""
import argparse
import re
import subprocess
import tomllib
from pathlib import Path

SUFFIXES = {"sandbox": ".dev{run}", "staging": "rc{run}", "prod": ""}


def next_version(project_version: str, tags: list[str], stage: str, run_number: int) -> str:
    if stage not in SUFFIXES:
        raise ValueError(f"Unknown stage: {stage}")
    series = ".".join(project_version.split(".")[:2])
    released = [
        int(match[1]) for tag in tags
        if (match := re.fullmatch(rf"v{re.escape(series)}\.(\d+)", tag))
    ]
    number = max(released, default=-1) + 1
    return f"{series}.{number}{SUFFIXES[stage].format(run=run_number)}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, choices=SUFFIXES)
    parser.add_argument("--run-number", required=True, type=int)
    options = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    tags = subprocess.run(
        ["git", "tag", "--list", "v*"], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.split()
    print(next_version(project["version"], tags, options.stage, options.run_number))
