# Avatar feasibility study

Codex is testing the job lifecycle for [#180](https://github.com/sergiopesch/cachivache/issues/180)
on `agent/codex/avatar-jobs`. This isolated experiment uses synthetic front,
side and back frames. Nothing in Cachivache imports it. See
[ADR 0004](../project/decisions/0004-wardrobe-demo.md) for the stage gates.

## What runs here

`avatar_jobs.submit` starts one in-memory task. Supply a fresh opaque revision
for every capture and a synchronous function that reads the current revision
(`None` after deletion). Keep profile changes and delivery on one event loop.
The caller owns the task, may cancel it, and must await it. Progress reports
only the phase. Delivery receives the result once, if it still belongs to
the current capture. Neither the task outcome nor the backend caches a result.

The synthetic backend counts foreground pixels separately in three masks.
Distinct counts make a view swap observable in the tests. No body or appearance
model runs here. A real backend must implement warm-up and build, dispose of
its own buffers, and honour cancellation. The local orchestrator must still
check the revision when saving or showing a result, including after any
asynchronous transfer.

## Offline results, 16 December 2026

From the repository root with the development environment installed, run

```sh
.venv/bin/python -m pytest tests/test_avatar_jobs.py
.venv/bin/python gpu-worker/bench_jobs.py
```

The tests cover interleaved jobs, incomplete inputs, cancelling a backend
that returns late, deletion during warm-up, recapture or deletion during
a build, misrouted results and failures. Weak references verify release of
the capture and result objects after successful delivery and capture release
after errors. This measures object lifetime in this process. It cannot establish
remote storage policy or secure memory erasure.

The harness alternated 50 submissions per path on a cloud Linux CPU. Each
job scanned three 1,280 × 720 byte masks. Timings start at submission and
end when the caller receives the outcome. They include the fake warm-up
and exclude mask and backend construction.

| Synthetic backend | Median | p95 |
| --- | ---: | ---: |
| Fresh instance | 2.547 ms | 3.139 ms |
| Reused instance | 2.588 ms | 3.258 ms |

The fake holds no model weights, so these numbers describe local processing
only. No GPU, hosted service, credentials or billable job was used. Provider
cold starts, GPU time and cost per build remain unmeasured. The 30-second
warm target needs a real three-view reconstruction benchmark. The next
comparison must check the side and back against those inputs, measure face
and hair fidelity, and check rig alignment and walking poses. Keep the
unaltered studio captures separate from the labelled reconstruction.
