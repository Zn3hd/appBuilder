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

4. Open the pull request into `dev`, which GitHub suggests by itself.

It can be merged when `tests` and `stage-order` pass and the owner has approved.
The owner is asked to review automatically, and only their approval counts.
Pushing again after an approval needs a new approval.

An AI also reviews each pull request into `dev`. It writes one comment, which it
updates when you push again: what is good, a checklist of what is resolved and what
is not, and the things to revise. The checklist uses GitHub's real test results. The
rest is advice: it can be wrong, and it neither approves nor blocks anything.

## If GitHub says no

| Message | What to do |
| --- | --- |
| Push rejected with "repository rule violations" | You are on `dev`, `main` or a branch with another name. Run `git switch -c feature/short-name` and push that. |
| `stage-order` failed | The pull request points at the wrong branch. Choose **Edit** next to its title and change the base to `dev`. |
| `tests` failed | Open the failed job to see which test it was, fix it and push again. |

## For the owner

- **Your own pull requests:** nobody else can approve them, so tick the option to
  bypass the approval rule when you merge. Failing tests still block the merge.
- **AI review:** it uses free OpenRouter models, at least one of the 50 free requests a
  day for each push. Its key is `OPENROUTER_API_KEY` under Settings > Environments >
  **ai-review**. GitHub runs the copy of the job that is on `dev`.
  Pull requests from forks and Dependabot are not reviewed. To change what it looks
  for, edit `.github/scripts/ai_review_prompt.md`.
- **Promote a stage:** open a pull request from `dev` to `sandbox`, then
  `sandbox` to `staging`, then `staging` to `main`.
- **Test builds:** after a merge into `sandbox` or `staging`, open the **Stage
  release** run under Actions and download the build. It is kept for 90 days.
- **Release to prod:** after a merge into `main`, the run waits for you. Choose
  **Review deployments**, then approve. The release appears under Releases.
- **Version numbers:** the last number goes up by itself. For a bigger step,
  change `version` in `pyproject.toml`, for example to `0.2.0`.
- **Default branch:** it is `dev`, so new pull requests and Dependabot updates go there.
  The AI review runs from the default branch too. Prod releases still come from `main`.
- **CodeQL:** GitHub scans each pull request for security problems. Turn it on or off
  under Settings > Advanced Security.
- **Branch rules:** the files in `.github/rulesets` are a record of the rules.
  Editing them does not change GitHub; do that under Settings > Rules.
