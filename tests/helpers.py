from time import monotonic, sleep


def wait_for_run(client, run_id, timeout=10):
    """Poll the public API as the UI does; accepted jobs execute asynchronously."""
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        response = client.get(f"/api/generation/runs/{run_id}")
        response.raise_for_status()
        run = response.json()
        if run["status"] not in {"analyzing", "generating"}:
            job = client.app.state.job_queue.get(run.get("job_id", ""))
            if job.get("status") not in {"pending", "running"}:
                return response
        sleep(.01)
    raise AssertionError(f"Run {run_id} did not finish its stage within {timeout} seconds")
