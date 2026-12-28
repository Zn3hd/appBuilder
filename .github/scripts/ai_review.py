"""Ask a free AI model to review a pull request, and post the result as one comment.

The model only reviews the code. The checklist comes from GitHub's own results, because a
model cannot know whether a build or a scan passed. Nothing from the pull request is run, and
the comment never approves or blocks anything: the owner decides.
"""
import html
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request

GITHUB = os.environ.get("GITHUB_API_URL", "https://api.github.com")
OPENROUTER = os.environ.get("AI_REVIEW_URL", "https://openrouter.ai/api/v1/chat/completions")
# The second one is used when the first is unavailable. It picks any free model that is up.
MODELS = ["z-ai/glm-5.3:free", "openrouter/free"]
PROMPT = Path(__file__).with_name("ai_review_prompt.md")
MARKER = "<!-- ai-review -->"
RETRY_WAITS = (20, 60)
MODEL_SECONDS = 300
CHECK_INTERVAL = 20
CHECK_ATTEMPTS = 30
MAX_FILE_CHARACTERS = 100_000
# About 100,000 tokens, which every model in the list can read.
MAX_CHARACTERS = 400_000
MAX_FINDINGS = 12

SEVERITIES = ["Critical", "High", "Medium", "Low", "Informational"]
# The names of the GitHub checks that answer each line. A line without a matching check is
# listed as "not set up", and is filled in by itself once such a check exists.
CHECKS = {
    "Build passes": ("package",),
    "Lint passes": ("lint",),
    "Type checking passes": ("type-check",),
    "Unit tests pass": ("regression",),
    "Integration tests pass": ("docker-integration", "browser-tests"),
    "CodeQL passes": ("codeql", "analyze"),
    "Dependency scan passes": ("dependency",),
    "Secret scan passes": ("secret",),
    "Container scan passes": ("container-scan",),
}


class ReviewFailed(Exception):
    """The model gave no usable review. The message says why."""


def request(url, token, data=None, method=None, timeout=60):
    call = urllib.request.Request(
        url, method=method, data=None if data is None else json.dumps(data).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "ai-review"},
    )
    with urllib.request.urlopen(call, timeout=timeout) as response:
        return json.load(response)


def all_pages(url, token, key=None):
    items, page = [], 1
    while True:
        batch = request(f"{url}?per_page=100&page={page}", token)
        batch = batch[key] if key else batch
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def numbered(patch):
    """Put the new file's line number before each line, so the model does not have to count."""
    lines, number = [], 0
    for line in patch.splitlines():
        start = re.match(r"@@ -\S+ \+(\d+)", line)
        if start:
            number = int(start.group(1))
            lines.append(line)
        elif line.startswith("-") or line.startswith("\\"):
            lines.append(f"      {line}")
        else:
            lines.append(f"{number:5} {line}")
            number += 1
    return "\n".join(lines)


def describe(files):
    """Return the changes as text, and the names of files that were left out."""
    parts, left_out, total = [], [], 0
    for file in files:
        text = f"### {file['filename']} ({file['status']})\n"
        if file["status"] not in {"removed", "renamed"} or file.get("patch"):
            patch = numbered(file.get("patch") or "")
            if not patch or len(patch) > MAX_FILE_CHARACTERS or total + len(patch) > MAX_CHARACTERS:
                left_out.append(file["filename"])
                continue
            text += patch
        total += len(text)
        parts.append(text)
    return "\n\n".join(parts), left_out


def parse(text):
    """Read the model's JSON, also when it put other text around it."""
    start, end = text.find("{"), text.rfind("}")
    try:
        answer = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(answer, dict) or not isinstance(answer.get("findings"), list) or not answer.get("summary"):
        return None
    return answer


def ask(key, prompt):
    data = {
        "models": MODELS, "max_tokens": 24_000, "temperature": 0.2, "reasoning": {"effort": "medium"},
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": PROMPT.read_text(encoding="utf-8")}, {"role": "user", "content": prompt},
        ],
    }
    reason = ""
    for wait in (*RETRY_WAITS, None):
        retry = True
        try:
            reply = request(OPENROUTER, key, data, timeout=MODEL_SECONDS)
            choice = (reply.get("choices") or [{}])[0]
            answer = parse((choice.get("message") or {}).get("content") or "")
            if answer:
                return answer, reply.get("model", MODELS[0])
            reason = "the model's answer was empty, cut off or not in the right format"
        except urllib.error.HTTPError as error:
            retry = error.code in {408, 429} or error.code >= 500
            reason = {
                401: "OpenRouter did not accept the key",
                404: "no free model is available. In OpenRouter's privacy settings, allow free models",
                429: "the free limit is used up for now",
            }.get(error.code, f"OpenRouter answered with error {error.code}")
        except (OSError, ValueError) as error:
            reason = f"OpenRouter could not be reached ({type(error).__name__})"
        if not retry or wait is None:
            break
        time.sleep(wait)
    raise ReviewFailed(reason)


def usable_findings(answer, files):
    """Drop findings about files that are not in the pull request, and mark those without proof."""
    patches = {file["filename"]: " ".join((file.get("patch") or "").split()) for file in files}
    findings = []
    for item in answer["findings"]:
        if not isinstance(item, dict) or item.get("file") not in patches or not item.get("problem"):
            continue
        severity = str(item.get("severity", "")).strip().capitalize()
        evidence = " ".join(str(item.get("evidence") or "").split())
        proven = bool(evidence) and evidence.lstrip("+- ") in patches[item["file"]]
        findings.append({
            **item, "severity": severity if severity in SEVERITIES else "Medium",
            "confirmed": item.get("confirmed") is True and proven,
        })
    return sorted(findings, key=lambda item: SEVERITIES.index(item["severity"]))[:MAX_FINDINGS]


def wait_for_checks(url, token):
    """Return the check results, once "tests" and every check on the checklist have ended."""
    listed = tuple(prefix for prefixes in CHECKS.values() for prefix in prefixes)
    for attempt in range(CHECK_ATTEMPTS):
        runs = all_pages(url, token, "check_runs")
        running = any(run["status"] != "completed" and run["name"].casefold().startswith(listed) for run in runs)
        if not running and any(run["name"] == "tests" and run["status"] == "completed" for run in runs):
            break
        if attempt < CHECK_ATTEMPTS - 1:
            time.sleep(CHECK_INTERVAL)
    return runs


def checklist(pull, runs, findings, documentation):
    """Split the checklist into what is resolved, what is not, and what nothing here checks."""
    resolved, open_items, unknown = [], [], []

    def add(done, name, problem):
        (resolved if done else open_items).append(name if done else f"{name}: {problem}")

    conflicts = "GitHub is still checking" if pull.get("mergeable") is None else "there are conflicts"
    add(pull.get("mergeable"), "Merge conflicts resolved", conflicts)
    for name, prefixes in CHECKS.items():
        matching = [run for run in runs if run["name"].casefold().startswith(prefixes)]
        failed = sorted({run["name"] for run in matching
                         if run["status"] == "completed" and run["conclusion"] not in {"success", "neutral", "skipped"}})
        if not matching:
            unknown.append(name)
        elif failed:
            add(False, name, f"{', '.join(failed)} did not pass")
        else:
            add(all(run["status"] == "completed" for run in matching), name, "still running")
    if findings is not None:
        serious = sum(item["severity"] in {"Critical", "High"} for item in findings)
        add(documentation != "needed", "Documentation updated", "the AI thinks it needs an update")
        add(not serious, "No unresolved Critical or High findings", f"{serious} found")
    return resolved, open_items, unknown


def recommendation(pull, runs, findings):
    failed = any(run["status"] == "completed" and run["conclusion"] in {"failure", "timed_out"} for run in runs)
    if any(item["severity"] == "Critical" and item["confirmed"] for item in findings):
        return "Do not merge"
    if failed or pull.get("mergeable") is False or any(item["severity"] in {"Critical", "High"} for item in findings):
        return "Request changes"
    return "Approve with non-blocking comments" if findings else "Approve"


def safe(value, limit=700):
    """Model text as harmless HTML. A name after "@" would notify that person."""
    text = html.escape(str(value or "").strip()[:limit], quote=False).replace("@", "@\u200b")
    return re.sub(r"`([^`\n]+)`", r"<code>\1</code>", " ".join(text.split()))


def bullets(items):
    return "<ul>\n" + "\n".join(f"<li>{item}</li>" for item in items) + "\n</ul>"


def show_finding(item):
    line = f":{item['line']}" if isinstance(item.get("line"), int) else ""
    label = "" if item["confirmed"] else " <i>(check by hand)</i>"
    parts = [f"<b>Why it matters:</b> {safe(item.get('why'))}", f"<b>How to fix it:</b> {safe(item.get('fix'))}"]
    if item.get("evidence"):
        parts.insert(0, f"<b>Where:</b> <code>{safe(item['evidence'], 300)}</code>")
    block = "\n".join(f"<p>{part}</p>" for part in parts)
    if str(item.get("code") or "").strip():
        # A blank line would end the HTML block, so line breaks are written as entities.
        code = html.escape(str(item["code"]).strip("\n")[:1_500], quote=False).replace("@", "@\u200b")
        block += "\n<pre>" + code.replace("\r", "").replace("\n", "&#10;") + "</pre>"
    return (
        f"<details>\n<summary><b>{item['severity']}</b> · {safe(item.get('category'), 40)} · "
        f"<code>{safe(item['file'], 200)}{line}</code> · {safe(item['problem'], 300)}{label}</summary>\n{block}\n</details>"
    )


def render(pull, runs, answer, findings, left_out, footer, failure=None):
    documentation = None if failure else str(answer.get("documentation", "")).strip().casefold()
    resolved, open_items, unknown = checklist(pull, runs, findings, documentation)
    page = [MARKER, "<h2>AI review</h2>"]
    if failure:
        page.append(f"<p>The AI could not review the code: {safe(failure)}. To try again, open the <b>AI review</b> run "
                    "under Actions and re-run it. The checklist below comes from GitHub and is still correct.</p>")
    else:
        page.append(f"<p><b>Recommendation: {recommendation(pull, runs, findings)}</b><br>{safe(answer['summary'])}</p>")
        good = [safe(item, 300) for item in answer.get("good") or [] if isinstance(item, str)][:5]
        page += ["<h3>What is good</h3>", bullets(good or ["Nothing specific was named."])]
    page += ["<h3>Final checklist</h3>", "<b>Already resolved</b>", bullets(f"✅ {safe(item)}" for item in resolved or ["Nothing yet"])]
    page += ["<b>To be resolved</b>", bullets([f"❌ {safe(item)}" for item in open_items] or ["Nothing"])]
    if unknown:
        unknown = [re.sub(r" pass(es)?$", "", name) for name in unknown]
        page.append(f"<p><b>Not checked, because this repo has no such check:</b> {safe(', '.join(unknown))}</p>")
    if not failure:
        page += ["<h3>Things to revise</h3>", *([show_finding(item) for item in findings] or ["<p>Nothing.</p>"])]
        tests = [item for item in answer.get("missing_tests") or [] if isinstance(item, dict) and item.get("name")][:5]
        if tests:
            page += ["<h3>Tests to add</h3>", "<table>\n<tr><th>Test</th><th>Scenario</th><th>Input</th><th>Expected</th></tr>"]
            page += ["<tr>" + "".join(f"<td>{safe(item.get(name), 300)}</td>" for name in ("name", "scenario", "input", "expected"))
                     + "</tr>" for item in tests] + ["</table>"]
    if left_out:
        names = ", ".join(f"<code>{safe(name, 200)}</code>" for name in left_out[:10])
        more = f" and {len(left_out) - 10} more" if len(left_out) > 10 else ""
        page.append(f"<p>Not reviewed, because they are too large or are not text: {names}{more}.</p>")
    page.append(f"<sub>{footer} for commit {pull['head']['sha'][:7]}. It can be wrong or miss things, "
                "and it does not count as an approval.</sub>")
    return "\n".join(page)


def post(comments, token, body):
    """Keep one comment per pull request. Only this job's own comment is replaced."""
    for comment in all_pages(comments, token):
        if comment["user"]["login"] == "github-actions[bot]" and comment["body"].startswith(MARKER):
            return request(comment["url"], token, {"body": body}, "PATCH")
    return request(comments, token, {"body": body}, "POST")


def main():
    key, token = os.environ.get("OPENROUTER_API_KEY", "").strip(), os.environ["GITHUB_TOKEN"]
    if not key:
        print("::warning::The AI review is not set up: add OPENROUTER_API_KEY to the ai-review environment.")
        return
    repo, number = f"{GITHUB}/repos/{os.environ['GITHUB_REPOSITORY']}", int(os.environ["PULL_REQUEST"])
    pull = request(f"{repo}/pulls/{number}", token)
    files = all_pages(f"{repo}/pulls/{number}/files", token)
    changes, left_out = describe(files)
    answer, findings, failure = {}, None, None
    footer = "Made without an AI model"
    try:
        if not changes:
            raise ReviewFailed("the changes are too large or are not text")
        answer, model = ask(key, (
            f"Title: {pull['title']}\n\nDescription:\n{(pull['body'] or '')[:4_000]}\n\n"
            f"Target branch: {pull['base']['ref']}\n\nChanges:\n{changes}"
        ))
        findings = usable_findings(answer, files)
        footer = f"Written by <code>{safe(model, 100)}</code>"
    except ReviewFailed as error:
        failure = str(error)
        print(f"::warning::The AI review did not run: {failure}.")
    runs = wait_for_checks(f"{repo}/commits/{pull['head']['sha']}/check-runs", token)
    # Asked again, because GitHub works out conflicts a little after a push.
    pull["mergeable"] = request(f"{repo}/pulls/{number}", token).get("mergeable")
    post(f"{repo}/issues/{number}/comments", token, render(pull, runs, answer, findings, left_out, footer, failure))


if __name__ == "__main__":
    sys.exit(main())
