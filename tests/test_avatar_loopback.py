"""Loopback only. No model, external service, personal inputs or real key."""

import asyncio
import gc
import weakref
from dataclasses import replace
from pathlib import Path

import pytest
from websockets.exceptions import ConnectionClosedError, InvalidStatus


@pytest.fixture
def api(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gpu-worker"))
    import avatar_jobs
    import avatar_loopback

    return avatar_jobs, avatar_loopback.worker


def sample(jobs, revision="one"):
    return jobs.Capture(revision, 1700, b"\1\0", b"\1\1", b"\1\1\1")


def test_loopback_routes_concurrent_jobs_and_drops_late_events(api):
    jobs, worker = api

    async def run():
        saved, refs = [], []

        class Observed(jobs.SyntheticBackend):
            async def build(self, capture, progress):
                refs.append(weakref.ref(capture))
                saved.append(progress)
                return await super().build(capture, progress)

        async with worker(Observed()) as client:
            inputs = [sample(jobs), replace(sample(jobs, "two"), side=b"\0")]
            phases, results = [[], []], [[], []]
            tasks = [
                jobs.submit(client, item, current=lambda r=item.revision: r, progress=p.append, deliver=s.append)
                for item, p, s in zip(inputs, phases, results)
            ]
            assert await asyncio.gather(*tasks) == ["delivered"] * 2
            assert phases == [["warming", "body", "appearance"]] * 2
            for item, received in zip(inputs, results):
                assert received == [await jobs.SyntheticBackend().build(item, lambda _: None)]
        for callback in saved:
            for _ in range(4):
                callback("body")
        gc.collect()
        assert len(refs) == 2 and all(ref() is None for ref in refs)

    asyncio.run(run())


def test_authentication_precedes_warm_and_build(api):
    jobs, worker = api

    class Unused(jobs.SyntheticBackend):
        async def warm(self):
            pytest.fail("unauthenticated warm-up")

        async def build(self, capture, progress):
            pytest.fail("unauthenticated build")

    async def run():
        async with worker(Unused()) as client:
            assert client.key not in repr(client)
            wrong = replace(client, key="wrong")
            with pytest.raises(InvalidStatus) as failure:
                await wrong.warm()
            assert failure.value.response.status_code == 401
            with pytest.raises(InvalidStatus) as failure:
                await wrong.build(sample(jobs), pytest.fail)
            assert failure.value.response.status_code == 401

    asyncio.run(run())


@pytest.mark.parametrize("end", ["stop", "delete", "recapture"])
def test_progress_before_completion_and_no_result_after_stop_or_profile_change(api, end):
    jobs, worker = api

    async def run():
        seen, release, ended = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class Slow(jobs.SyntheticBackend):
            async def build(self, capture, progress):
                progress("body")
                try:
                    await release.wait()
                    progress("appearance")
                    return jobs.Result(capture.revision, b"late")
                finally:
                    ended.set()

        async with worker(Slow()) as client:
            revision = "one"
            phases, results = [], []

            def report(phase):
                phases.append(phase)
                if phase == "body":
                    seen.set()

            task = jobs.submit(client, sample(jobs), current=lambda: revision, progress=report, deliver=results.append)
            await asyncio.wait_for(seen.wait(), 3)
            if end == "stop":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                revision = None if end == "delete" else "two"
                release.set()
                assert await task == "stale"
            await asyncio.wait_for(ended.wait(), 3)
            assert phases == ["warming", "body"] and not results

    asyncio.run(run())


def test_invalid_views_are_rejected_before_build(api):
    jobs, worker = api

    class Unused(jobs.SyntheticBackend):
        async def build(self, capture, progress):
            pytest.fail("invalid capture")

    async def run():
        async with worker(Unused()) as client:
            for bad in (b"", b"photo", b"\1" * (1024 * 1024 + 1)):
                with pytest.raises(ConnectionClosedError):
                    await client.build(replace(sample(jobs), front=bad), pytest.fail)

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["exception", "phase", "late_phase", "revision"])
def test_no_provider_text_or_misrouted_payload_escapes(api, failure, caplog):
    jobs, worker = api

    class Broken(jobs.SyntheticBackend):
        async def build(self, capture, progress):
            if failure == "exception":
                raise RuntimeError("PRIVATE_FIXTURE")
            if failure == "late_phase":
                progress("appearance")
            if failure in ("phase", "late_phase"):
                progress("PRIVATE_FIXTURE")
                return jobs.Result(capture.revision, b"unexpected")
            return jobs.Result("wrong", b"PRIVATE_FIXTURE")

    async def run():
        async with worker(Broken()) as client:
            phases = []
            with pytest.raises(ConnectionClosedError) as error:
                await client.build(sample(jobs), phases.append)
            assert phases == [] or (failure == "late_phase" and phases == ["appearance"])
            assert error.value.rcvd.reason == "job failed"
            assert "PRIVATE_FIXTURE" not in caplog.text
            assert client.key not in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize("paced", [False, True])
def test_repeated_progress_keeps_both_phases_and_the_result(api, paced):
    jobs, worker = api

    class Noisy(jobs.SyntheticBackend):
        async def build(self, capture, progress):
            for phase in ("body", "appearance", "body"):
                for _ in range(100):
                    progress(phase)
                    if paced:
                        await asyncio.sleep(0)
            return jobs.Result(capture.revision, b"built")

    async def run():
        async with worker(Noisy()) as client:
            phases, results = [], []
            outcome = await jobs.submit(
                client, sample(jobs), current=lambda: "one", progress=phases.append, deliver=results.append
            )
            assert outcome == "delivered"
            assert phases == ["warming", "body", "appearance"]
            assert results == [jobs.Result("one", b"built")]

    asyncio.run(run())


def test_early_warm_reuses_one_authenticated_call_before_view_transfer(api):
    jobs, worker = api

    async def run():
        started = asyncio.Event()
        calls = []

        class Observed(jobs.SyntheticBackend):
            async def warm(self):
                calls.append("warm")
                started.set()

            async def build(self, capture, progress):
                calls.append("build")
                return await super().build(capture, progress)

        async with worker(Observed()) as client, jobs.prewarm(client) as prepared:
            await asyncio.wait_for(started.wait(), 2)
            assert calls == ["warm"]
            events, results = [], []
            task = jobs.submit(
                prepared, sample(jobs), current=lambda: "one", progress=events.append, deliver=results.append
            )
            assert await task == "delivered"
            assert events == ["warming", "body", "appearance"]
            assert len(results) == 1
        assert calls == ["warm", "build"]

    asyncio.run(run())
