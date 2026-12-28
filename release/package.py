"""Build the Windows package for one stage. The checkout itself is not modified."""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAGES = {
    "sandbox": (8767, "AIWorkbench-sandbox"),
    "staging": (8766, "AIWorkbench-staging"),
    "prod": (8765, "AIWorkbench"),
}


def stage_config(stage: str, version: str) -> dict:
    if stage not in STAGES:
        raise ValueError(f"Unknown stage: {stage}")
    port, folder = STAGES[stage]
    return {"stage": stage, "version": version, "port": port, "dataFolder": folder}


def build_wheel(version: str, work: Path, target: Path) -> Path:
    source = work / "source"
    shutil.copytree(
        ROOT / "backend", source / "backend",
        ignore=shutil.ignore_patterns("*.egg-info", "__pycache__"),
    )
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    project, replaced = re.subn(r'(?m)^version = ".*"$', f'version = "{version}"', project)
    if replaced != 1:
        raise RuntimeError("pyproject.toml must contain exactly one version line.")
    (source / "pyproject.toml").write_text(project, encoding="utf-8")
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--quiet", "--disable-pip-version-check", "--no-deps", "--wheel-dir", target, source],
        check=True,
    )
    return next(target.glob("*.whl"))


def resolved_dependencies(wheel: Path, work: Path) -> str:
    """Return the exact dependency versions pip chooses, without installing them."""
    # A file, not stdout: pip cannot print every author name on a Windows console.
    report_file = work / "report.json"
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
         "--dry-run", "--ignore-installed", "--report", report_file, f"{wheel}[providers,agent]"],
        check=True,
    )
    report = json.loads(report_file.read_text(encoding="utf-8"))
    packages = [item["metadata"] for item in report["install"]]
    return "".join(sorted(
        f"{package['name']}=={package['version']}\n"
        for package in packages if package["name"] != "ai-workbench"
    ))


def build(stage: str, version: str, out: Path) -> Path:
    config = stage_config(stage, version)
    folder = out / f"ai-workbench-{stage}-{version}"
    folder.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as temporary:
        wheel = build_wheel(version, Path(temporary), folder)
        constraints = resolved_dependencies(wheel, Path(temporary))
    (folder / "constraints.txt").write_text(constraints, encoding="utf-8")
    (folder / "stage.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    for name in ("start.ps1", "start.cmd", "README.txt", "repair-agent.txt"):
        shutil.copy(ROOT / "release" / name, folder)
    shutil.copy(ROOT / ".env.example", folder)
    shutil.copytree(ROOT / "sandbox", folder / "sandbox")
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, choices=STAGES)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out", required=True, type=Path)
    options = parser.parse_args()
    print(build(options.stage, options.version, options.out.resolve()))
