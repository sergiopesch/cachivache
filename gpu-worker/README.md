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

### Progress after a build

A provider can queue a final progress event or keep a listener on a
reused worker. The listener detaches when the build exits, before result
delivery, including on failure and cancellation. Later calls do nothing.
The tests keep the listener alive and check that it releases the synthetic
capture after delivery, failure, recapture and cancellation. This covers the
callback only. The provider must still release its own copy of any input.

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

## Three-view body check

Run `.venv/bin/python gpu-worker/silhouettes.py` for the synthetic part of
[#227](https://github.com/sergiopesch/cachivache/issues/227). A toy body
has one raised arm so a front/back swap is visible. The second projection
adds 30 mm to the front of the torso. Both sets use the same orthographic
cameras at 10 mm per pixel.

| View | Intersection over union | Mean gap | 95th percentile | Largest gap |
| --- | ---: | ---: | ---: | ---: |
| Front | 1.000 | 0 mm | 0 mm | 0 mm |
| Side | 0.944 | 5.06 mm | 30 mm | 30 mm |
| Back | 1.000 | 0 mm | 0 mm | 0 mm |

The side view catches a depth error that the other views miss. For each
foreground edge pixel, the check measures the distance to the nearest edge
pixel in the other mask. It pools both directions and uses the nearest rank
for the 95th percentile. Edges include holes and the image border.

Use binary masks from the same calibrated view and crop. A perspective
photo needs camera calibration before a pixel gap can be interpreted in
millimetres. A real body fit and a separate visual review are still outstanding.

### CPU cost of the three-view check

The search groups edge pixels by row. Within a row, only the closest pixel
on either side of the query can minimise the gap. Once the vertical distance
alone reaches the best gap, the search skips further rows in that direction.
Widely separated outlines can still require checking many rows.

Each timing covers all three views on a cloud Linux CPU. The larger masks
use nearest-neighbour enlargement with the pixel scale divided by three.
The median and p95 come from 20 runs per version, excluding mask creation.

| Mask size | Exhaustive median / p95 | Indexed median / p95 |
| --- | ---: | ---: |
| 101 × 181 | 213 / 227 ms | 13 / 16 ms |
| 303 × 543 | 2,096 / 2,232 ms | 91 / 98 ms |

The two searches returned identical scores at each resolution. Both caught
the 30 mm side error. The mean gap changes slightly with raster resolution.

### Extracting outlines on the CPU

The updated check finds foreground pixels with at least one background
neighbour. A 3 × 3 filter subtracts the eight neighbours from eight times
the centre. On a binary mask every positive result becomes 255. A black
border keeps edges on the image boundary. Scanning the resulting bytes
avoids creating a Python integer for every background pixel.

For this comparison each projection moves 10 mm sideways, so all three
views differ. The side also has the 30 mm depth error above. Each cell
reports median / p95 over 30 runs in ms on a shared Linux CPU. The two
versions ran in alternating order on the same masks, excluding creation.

| Mask size | Previous outlines | New outlines | Previous full score | New full score |
| --- | ---: | ---: | ---: | ---: |
| 101 × 181 | 16.10 / 26.81 | 2.48 / 5.24 | 22.89 / 40.12 | 11.08 / 18.68 |
| 303 × 543 | 87.26 / 117.83 | 10.74 / 19.34 | 119.43 / 169.90 | 45.67 / 77.45 |

Repeat the full three-view measurement from the repository root with
the same Python environment. The first command sequence runs the
benchmark against the previous scorer in a temporary directory.

```sh
before=$(mktemp -d)
git show 48007b3:gpu-worker/silhouettes.py > "$before/silhouettes.py"
cp gpu-worker/bench_silhouettes.py "$before/"
.venv/bin/python "$before/bench_silhouettes.py"
.venv/bin/python gpu-worker/bench_silhouettes.py
```

All four scores matched on 1,500 additional synthetic pairs. This measures
the geometry check alone. GPU reconstruction and likeness remain untested.
