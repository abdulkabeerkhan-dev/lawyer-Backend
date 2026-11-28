import asyncio
import os

os.environ.setdefault("ENVIRONMENT", "test")


def test_shutdown_waits_for_running_jobs_then_returns():
    import main

    main.jobs_store["job-x"] = {"status": "running", "user_id": "u"}

    async def finish_later():
        await asyncio.sleep(0.5)
        main.jobs_store["job-x"]["status"] = "done"

    async def run():
        t = asyncio.get_event_loop().time()
        await asyncio.gather(main.finish_running_jobs_before_exit(), finish_later())
        return asyncio.get_event_loop().time() - t

    try:
        waited = asyncio.run(run())
    finally:
        main.jobs_store.pop("job-x", None)
    assert 0.4 < waited < 10


def test_shutdown_gives_up_after_the_grace_period(monkeypatch):
    import main

    monkeypatch.setenv("SHUTDOWN_GRACE_SECONDS", "1")
    main.jobs_store["job-y"] = {"status": "running", "user_id": "u"}
    try:
        asyncio.run(main.finish_running_jobs_before_exit())
    finally:
        main.jobs_store.pop("job-y", None)
