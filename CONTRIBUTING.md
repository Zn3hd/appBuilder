# Contributing

Work on your own branch, then open a pull request into `dev`. The owner reviews
it and moves finished work through the later stages.

```
feature/* or fix/*  ->  dev  ->  sandbox  ->  staging  ->  main (prod)
```

## Make a change

1. Start from the latest `dev`:

   ```powershell
   git switch dev
   git pull
   git switch -c feature/short-name
   ```

   Use `fix/short-name` for a bug fix. GitHub rejects every other branch name.

2. Run the app from source with its own port and data, so it does not touch the
   version you use every day. See the [README](README.md#run-on-windows) for setup.

   ```powershell
   $env:AI_WORKBENCH_DATA_DIR = "$env:LOCALAPPDATA\AIWorkbench-dev"
   python -m uvicorn workbench.main:app --app-dir backend/src --host 127.0.0.1 --port 8768 --reload
   ```

3. Run the tests, then push:

   ```powershell
   python -m pytest
   git push -u origin feature/short-name
   ```

4. Open the pull request and **set the base branch to `dev`**. GitHub suggests
   `main` first.

It can be merged when `tests` and `stage-order` pass and the owner has approved.
Pushing again after an approval needs a new approval.

## If GitHub says no

| Message | What to do |
| --- | --- |
| Push rejected with "repository rule violations" | You are on `dev`, `main` or a branch with another name. Run `git switch -c feature/short-name` and push that. |
| `stage-order` failed | The pull request points at the wrong branch. Choose **Edit** next to its title and change the base to `dev`. |
| `tests` failed | Open the failed job to see which test it was, fix it and push again. |

## For the owner

- **Your own pull requests:** nobody else can approve them, so tick the option to
  bypass the approval rule when you merge. Failing tests still block the merge.
- **Promote a stage:** open a pull request from `dev` to `sandbox`, then
  `sandbox` to `staging`, then `staging` to `main`.
- **Test builds:** after a merge into `sandbox` or `staging`, open the **Stage
  release** run under Actions and download the build. It is kept for 90 days.
- **Release to prod:** after a merge into `main`, the run waits for you. Choose
  **Review deployments**, then approve. The release appears under Releases.
- **Version numbers:** the last number goes up by itself. For a bigger step,
  change `version` in `pyproject.toml`, for example to `0.2.0`.
- **Security updates:** Dependabot opens these against `main`. Change the base to `dev`.
- **Branch rules:** the files in `.github/rulesets` are a record of the rules.
  Editing them does not change GitHub; do that under Settings > Rules.
