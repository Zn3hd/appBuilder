"""Check that a pull request moves code to the next stage and skips none."""
import os
import sys

NEXT_STAGE = {"dev": "sandbox", "sandbox": "staging", "staging": "main"}
WORK_PREFIXES = ("feature/", "fix/", "dependabot/")


def problem(head: str, base: str, same_repo: bool) -> str | None:
    """Return why the pull request is not allowed, or None if it is."""
    if head in NEXT_STAGE:
        if not same_repo:
            return f"'{head}' comes from a fork. Stages can only be promoted from this repository."
        target = NEXT_STAGE[head]
    elif any(head.startswith(prefix) and head != prefix for prefix in WORK_PREFIXES):
        target = "dev"
    else:
        return f"'{head}' is not a work branch. Name it feature/<name> or fix/<name> and open it into 'dev'."
    if base != target:
        return f"'{head}' cannot go into '{base}'. Change the base branch: it goes into '{target}'."
    return None


if __name__ == "__main__":
    message = problem(
        os.environ["HEAD"], os.environ["BASE"],
        same_repo=os.environ["HEAD_REPO"] == os.environ["REPO"],
    )
    if message:
        sys.exit(message)
    print(f"{os.environ['HEAD']} -> {os.environ['BASE']} is the right next stage.")
