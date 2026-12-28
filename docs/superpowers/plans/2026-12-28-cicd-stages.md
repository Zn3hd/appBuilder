# Staged CI/CD and Branch Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move code through `dev -> sandbox -> staging -> main` by tested pull requests, with a build per stage and rules that keep a contributor on `feature/*` and `fix/*`.

**Architecture:** Small Python scripts in `release/` decide stage order, version numbers and package contents, so they can be tested without GitHub. `tests.yml` runs the suite and builds and starts the Windows package; `release.yml` calls it and publishes that same build. GitHub rulesets, stored as JSON in the repo, enforce the branch rules.

**Tech Stack:** GitHub Actions, GitHub rulesets and environments, Python 3.12 standard library, Windows PowerShell 5.1, pytest.

**Spec:** `docs/superpowers/specs/2026-12-28-cicd-stages-design.md`

## Global Constraints

- App supports Python >= 3.11; packages are built and started on Python 3.12, Windows.
- Ports: prod 8765, staging 8766, sandbox 8767, dev 8768. Bind to `127.0.0.1` only.
- Data folders under `%LOCALAPPDATA%`: `AIWorkbench` (prod), `AIWorkbench-staging`, `AIWorkbench-sandbox`.
- Required check names: `tests` and `stage-order`. Nobody can bypass them.
- No repository secrets. No change to application code or to the owner's uncommitted files.

## Review Focus

- A push run reports a passing `tests` or `stage-order` for a commit whose pull request run failed: the names must only come from pull request runs (Task 3).
- The computer has `AI_WORKBENCH_DATA_DIR` set for prod: a sandbox or staging build must still use its own folder (Task 2).
- The port is already taken, for example by an older copy: the start script says so and stops (Task 2).
- A pull request is retargeted to another stage after its checks passed: the checks run again (Task 3).
- Release `v0.1.10` exists next to `v0.1.9`: the next one is `0.1.11`, not `0.1.10` (Task 1).

---

### Task 1: Stage order and version numbers

**Files:** Create `release/check_route.py`, `release/version.py`; test `tests/test_release_pipeline.py`

**Interfaces:**
- Produces: `check_route.problem(head: str, base: str, same_repo: bool) -> str | None` (None means allowed); command reads env `HEAD`, `BASE`, `HEAD_REPO`, `REPO`, exits 1 with the message.
- Produces: `version.next_version(project_version: str, tags: list[str], stage: str, run_number: int) -> str`; command `python release/version.py --stage S --run-number N` prints it, reading `pyproject.toml` and `git tag`.

- [ ] Write failing tests: every allowed route returns None; `feature/x -> main`, `feature/x -> sandbox`, `dev -> main`, `dev -> staging`, `sandbox -> dev`, `docs/x -> dev`, `feature -> dev` return a message naming the right target; `dev -> sandbox` from a fork is refused.
- [ ] Write failing tests: no tags gives `0.1.0`; `v0.1.9` and `v0.1.10` give `0.1.11`; tags from `v0.2.*` or `vfoo` are ignored; staging gives `0.1.0rc45`; sandbox gives `0.1.0.dev45`; an unknown stage raises `ValueError`.
- [ ] Run `python -m pytest -q tests/test_release_pipeline.py`, expect import failures; implement; expect pass; commit.

### Task 2: Windows package and start script

**Files:** Create `release/package.py`, `release/start.ps1`, `release/start.cmd`, `release/README.txt`, `release/smoke.ps1`; extend `tests/test_release_pipeline.py`

**Interfaces:**
- Produces: `package.stage_config(stage: str, version: str) -> dict` with keys `stage`, `version`, `port`, `dataFolder`; command `python release/package.py --stage S --version V --out DIR` creates `DIR/ai-workbench-S-V/` holding the wheel, `constraints.txt`, `stage.json`, `start.ps1`, `start.cmd`, `README.txt`, `.env.example`, `sandbox/Dockerfile`.
- Produces: `smoke.ps1 -Folder PATH`, which copies the package, runs its start script, checks `/api/health`, `/` and the data folder, stops what it started, and exits 0 or 1.

- [ ] Write failing tests for `stage_config`: exact port and folder per stage, all distinct, unknown stage raises `ValueError`.
- [ ] Implement. The wheel is built from a temporary copy with the version stamped in, so the checkout is not modified. `start.ps1` always sets the data folder for sandbox and staging, and leaves prod on the app's own default.
- [ ] Build a sandbox package, run `smoke.ps1` with `LOCALAPPDATA` pointed at a temporary folder and `AI_WORKBENCH_DATA_DIR` set to a decoy; expect exit 0 and an empty decoy. Run `start.ps1` with the port occupied; expect a clear message and exit 1. Commit.

### Task 3: Workflows, ownership and guide

**Files:** Modify `.github/workflows/tests.yml`, `.github/dependabot.yml`, `README.md`, `CHANGELOG.md`; create `.github/workflows/stage-order.yml`, `.github/workflows/release.yml`, `.github/CODEOWNERS`, `CONTRIBUTING.md`

- [ ] `tests.yml`: runs on pull requests (including `edited`), on pushes to `dev`, `feature/**`, `fix/**`, and by `workflow_call` with input `stage`. Adds a Windows `package` job, and a final job named `tests` only for pull requests, which fails unless every other job succeeded.
- [ ] `stage-order.yml`: pull requests only; runs `check_route.py`.
- [ ] `release.yml`: on push to `sandbox`, `staging`, `main`; calls `tests.yml`; publishes a test build (environment `sandbox` or `staging`) or a GitHub Release (environment `production`).
- [ ] `dependabot.yml`: `target-branch: dev`. `CODEOWNERS`: `/.github/` and `/release/` belong to the owner.
- [ ] Lint the workflows with actionlint; run the full suite; commit.

### Task 4: GitHub setup

**Files:** Create `.github/rulesets/stage-checks.json`, `stage-approval.json`, `contributor-branches.json`, `release-tags.json`

- [ ] Create `dev`, `sandbox`, `staging` from `main`; open the pull request into `dev`; expect `tests` and `stage-order` to pass.
- [ ] Create environments `sandbox`, `staging`, `production`, each limited to its branch; `production` requires the owner.
- [ ] Apply the four rulesets. Confirm with `GET /rules/branches/{branch}` for each stage, `feature/x`, `fix/a/b` and `random`.
- [ ] Prove enforcement with a temporary workflow whose token is not an admin: creating `feature/...` works; creating `random`, updating `dev`, deleting `sandbox` are refused. Remove it afterwards.
- [ ] Merge into `dev`, point the five Dependabot pull requests at `dev`, confirm their checks run.
