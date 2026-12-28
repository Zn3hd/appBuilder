# Staged CI/CD and branch rules: design

Status: approved by the repository owner on 2026-12-28.

## Intent

One contributor is about to join. They should be able to work freely without
being able to push to the wrong branch or break the version people rely on.

## Goals

- Four stages, each a protected branch: `dev`, `sandbox`, `staging`, `main` (prod).
- The contributor can push only to `feature/*` and `fix/*`.
- Code moves one stage at a time, by pull request, with passing tests.
- Sandbox and staging produce test builds. `main` produces numbered releases
  after the owner approves.

## Non-goals

- Hosting the app on a server. It has no login, so a public address would let
  anyone use it and spend the owner's AI credits.
- Changing application behaviour or the owner's uncommitted screen changes.

## Must not happen

- The owner is locked out because nobody else can approve their pull requests.
- A failing test is merged, by anyone.
- A test build reads or writes the data of the prod build.

## Approaches

| Approach | Trade-off |
| --- | --- |
| **Downloadable build per stage (chosen)** | Free, works with the app as it is. Testers run it on their own PC. |
| Hosted server per stage | A web address per stage, but needs a login first, plus paid hosting. |

## Design

```
feature/* or fix/*  ->  dev  ->  sandbox  ->  staging  ->  main (prod)
```

**Rules on GitHub**

| Rule | Contributor | Owner |
| --- | --- | --- |
| Push to `feature/*`, `fix/*` | yes | yes |
| Create or push any other branch | rejected | yes |
| Push straight to a stage branch | rejected | rejected |
| Force-push or delete a stage branch | rejected | rejected |
| Merge a pull request with failing tests or a skipped stage | blocked | blocked |
| Merge a pull request without the owner's approval | blocked | own pull requests allowed |
| Move or delete a `v*` release tag | rejected | allowed |

**Allowed pull requests:** `feature/*`, `fix/*` and Dependabot branches into
`dev`; `dev` into `sandbox`; `sandbox` into `staging`; `staging` into `main`.
Stage-to-stage merges use merge commits so the branches do not drift apart.

**Builds:** a Windows zip with the app, the exact dependency versions it was
tested with, and a start script. Every build is started once and health-checked
before it is offered.

| Stage | Data folder | Port | Where to get it |
| --- | --- | --- | --- |
| dev | chosen by the developer | 8768 | run from source |
| sandbox | `AIWorkbench-sandbox` | 8767 | workflow run, kept 90 days |
| staging | `AIWorkbench-staging` | 8766 | workflow run, kept 90 days |
| prod | `AIWorkbench` (existing data) | 8765 | GitHub Releases, after approval |

**Dependency updates:** Dependabot opens pull requests against `dev`. The five
open ones are redirected there.

## Builder's calls

- Release numbers are `v<major>.<minor>.<n>`. The first two come from
  `pyproject.toml`; the last one counts up automatically.
- Any change to the automation or its rules needs the owner's review, through
  `CODEOWNERS`.
- "Tests pass" and "no skipped stage" cannot be bypassed by anyone. Only the
  approval step can, and only by the owner on a pull request.
- `main` stays the default branch. (Changed later the same day: it is now `dev`.)

## Known limits

- GitHub reads the Dependabot settings from the default branch, so they take
  effect once this change reaches `main`. Security updates always target the
  default branch and must be redirected by hand.
- The rules prevent mistakes. Someone with write access can still run their own
  workflow code on a feature branch, so no secrets are stored in the repository.
- GitHub does not let its own automation bypass a rule against creating tags on
  a personal repository. A contributor could therefore create a `v*` tag or a
  release by hand. The alternative was a stored write key, which is riskier.
