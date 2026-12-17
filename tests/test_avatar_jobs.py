"""Exercise the isolated worker prototype with synthetic views and an in-memory sink."""

import asyncio
import gc
import weakref
from dataclasses import replace
from pathlib import Path

import pytest


@pytest.fixture
def jobs(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gpu-worker"))
    import avatar_jobs

    return avatar_jobs


def sample(jobs, revision="a"):
    return jobs.Capture(revision, 1700, b"\1" * 8, b"\1" * 4, b"\1" * 7)


def test_shared_worker_isolates_jobs_and_releases_inputs_and_results(jobs):
    async def run():
        backend = jobs.SyntheticBackend()
        one = sample(jobs)
        two = replace(sample(jobs, "b"), side=b"\1" * 6)
        refs = [weakref.ref(one), weakref.ref(two)]
        sinks = [[], []]
        events = [[], []]
        tasks = [
            jobs.submit(backend, item, current=lambda r=item.revision: r, progress=phases.append, deliver=sink.append)
            for item, phases, sink in zip((one, two), events, sinks)
        ]
        del one, two
        assert await asyncio.gather(*tasks) == ["delivered"] * 2
        assert events == [["warming", "body", "appearance"]] * 2
        for sink, revision, side in zip(sinks, ("a", "b"), (4, 6)):
            result = sink.pop()
            refs.append(weakref.ref(result))
            assert result.revision == revision
            assert result.payload == b"".join(n.to_bytes(4, "big") for n in [1700, 8, side, 7])
            del result
        await asyncio.sleep(0)
        gc.collect()
        assert all(ref() is None for ref in refs)
        assert all(task.result() == "delivered" for task in tasks)

    asyncio.run(run())


@pytest.mark.parametrize("replacement", [None, "b"])
def test_profile_changes_while_provider_is_busy(jobs, replacement):
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        phases, results = [], []
        revision = "a"

        class Late(jobs.SyntheticBackend):
            async def build(self, capture, progress):
                started.set()
                await release.wait()
                return await super().build(capture, progress)

        task = jobs.submit(
            Late(), sample(jobs), current=lambda: revision, progress=phases.append, deliver=results.append
        )
        await asyncio.wait_for(started.wait(), 2)
        revision = replacement
        release.set()
        assert await task == "stale"
        assert phases == ["warming"] and not results

    asyncio.run(run())


def test_cancel_even_if_backend_finishes_after_stop(jobs):
    async def run():
        started = asyncio.Event()
        results = []

        class Slow(jobs.SyntheticBackend):
            async def build(self, capture, progress):
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    return jobs.Result(capture.revision, b"late")

        task = jobs.submit(Slow(), sample(jobs), current=lambda: "a", progress=lambda _: None, deliver=results.append)
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not results

    asyncio.run(run())


def test_failed_and_misrouted_jobs_never_publish(jobs, capsys):
    class Failed(jobs.SyntheticBackend):
        async def build(self, capture, progress):
            raise RuntimeError("PRIVATE_FIXTURE")

    class Wrong(jobs.SyntheticBackend):
        async def build(self, capture, progress):
            return jobs.Result("other", b"wrong job")

    async def run():
        for backend, outcome in ((Failed(), "failed"), (Wrong(), "stale")):
            ref = sample(jobs)
            weak = weakref.ref(ref)
            task = jobs.submit(backend, ref, current=lambda: "a", progress=lambda _: None, deliver=pytest.fail)
            del ref
            assert await task == outcome
            await asyncio.sleep(0)
            gc.collect()
            assert weak() is None

    asyncio.run(run())
    assert "PRIVATE_FIXTURE" not in str(capsys.readouterr())


@pytest.mark.parametrize("field", ["front", "side", "back", "height_mm", "revision"])
def test_incomplete_capture_is_rejected_before_scheduling(jobs, field):
    item = sample(jobs)
    invalid = replace(item, **{field: type(getattr(item, field))()})
    with pytest.raises(ValueError):
        jobs.submit(jobs.SyntheticBackend(), invalid, current=lambda: "a", progress=pytest.fail, deliver=pytest.fail)


def test_deletion_during_warmup_skips_build(jobs):
    async def run():
        revision = "a"
        phases = []

        class Warming(jobs.SyntheticBackend):
            async def warm(self):
                nonlocal revision
                revision = None

            async def build(self, capture, progress):
                pytest.fail("started a job for a deleted profile")

        task = jobs.submit(
            Warming(), sample(jobs), current=lambda: revision, progress=phases.append, deliver=pytest.fail
        )
        assert await task == "stale"
        assert phases == ["warming"]

    asyncio.run(run())


def test_a_stale_submission_never_warms_or_publishes(jobs):
    async def run():
        class Unused(jobs.SyntheticBackend):
            async def warm(self):
                pytest.fail("unexpected warm-up")

        task = jobs.submit(Unused(), sample(jobs), current=lambda: "new", progress=pytest.fail, deliver=pytest.fail)
        assert await task == "stale"

    asyncio.run(run())


@pytest.mark.parametrize("outcome", ["delivered", "failed", "stale", "cancelled"])
def test_saved_progress_callback_detaches_when_build_ends(jobs, outcome):
    async def run():
        revision = "a"
        phases = []
        started = asyncio.Event()

        class Retaining(jobs.SyntheticBackend):
            async def build(self, capture, progress):
                nonlocal revision
                self.saved = progress
                progress("body")
                started.set()
                if outcome == "cancelled":
                    await asyncio.Future()
                if outcome == "failed":
                    raise RuntimeError("build failed")
                if outcome == "stale":
                    revision = "b"
                return jobs.Result(capture.revision, b"result")

        backend = Retaining()
        item = sample(jobs)
        ref = weakref.ref(item)
        task = jobs.submit(backend, item, current=lambda: revision, progress=phases.append, deliver=lambda _: None)
        del item
        await asyncio.wait_for(started.wait(), 2)
        if outcome == "cancelled":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert await task == outcome

        # A provider may keep a listener or have one last callback queued.
        backend.saved("appearance")
        assert phases == ["warming", "body"]
        await asyncio.sleep(0)
        gc.collect()
        assert ref() is None

    asyncio.run(run())
