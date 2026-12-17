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

### Cancellation and saved exceptions

A caller may retain a cancellation exception for diagnostics. Its traceback
used to keep the submitted masks alive, and sometimes a late result or an
exception raised by the provider. Once a job starts, the worker now raises
a fresh cancellation outside the provider's exception handler. It drops the
reference to the job in a completion callback, which also runs if Stop
arrives before the first coroutine step. Callers still see a cancelled task.
Do not rely on a cancellation message to identify a job.

Run `.venv/bin/python -m pytest tests/test_avatar_jobs.py -k saved_cancellation`
to check Stop before startup, during warm-up and during the build. The
tests keep the task and exception alive and check weak references after
the event loop runs the completion callback. They cover the worker's own
references. Providers and callers remain responsible for their own copies.

## Loopback job API

`avatar_loopback.worker(backend)` opens an ephemeral port on 127.0.0.1
inside an async context. It returns a client that implements the same
`Backend` interface for `submit`. Only synthetic binary masks are supported.
The running app has no connection to this experiment.

Each worker generates a new in-memory bearer key. It checks the handshake
before accepting a job. Proxy discovery and WebSocket frame logging are off.
Each operation has its own socket and a 60-second limit.

- `/warm` takes no capture and replies with `ready`.
- `/build` takes an opaque revision and height in millimetres as text,
  followed by three binary masks in front, side and back order. Each
  mask and result is limited to 1 MiB. The worker sends phase names
  as text, then one binary result for the submitted revision.
- Closing the connection cancels the operation. The backend must
  cooperate with cancellation. There is no result store or resume path.
  The worker rejects a mismatched revision before sending any payload.
  The client still checks the current profile before delivery.

### Repeated progress

The loopback worker sends each reported build phase at most once. Once
appearance starts, late body reports cannot move the display backwards.
The two queue slots can therefore hold every transition, even if the
provider never yields between reports. Unknown phases still fail the job.

In 50 synthetic jobs with three 720p masks, a burst of 100 body reports
and 100 appearance reports previously failed all 50 builds. All 50 now
deliver a result with two progress messages each. With a yield after
each report, both versions delivered all 50 jobs. Median time fell from
17.85 to 13.43 ms and p95 went from 27.75 to 28.08 ms. The reduction
from 200 messages to two applies only to the simulated noisy provider.

### Running the loopback check

Run from the repository root with the development dependencies installed.

```sh
.venv/bin/python -m pytest tests/test_avatar_loopback.py tests/test_avatar_jobs.py
.venv/bin/python gpu-worker/bench_jobs.py --loopback
```

On 17 December 2026 the cloud CPU ran 50 jobs per path, alternating
order, with three 1,280 × 720 synthetic masks and a reused backend.
Each timing includes warm-up, build and delivery. Loopback also includes
two authenticated connections, validation and transfer.

| Path | Median | p95 |
| --- | ---: | ---: |
| Direct | 3.084 ms | 6.949 ms |
| Loopback | 19.675 ms | 44.009 ms |

Keep this transport local. A hosted deployment still needs TLS, a
keyring credential, explicit consent, provider retention checks and
measurements of network time, cold start, reconstruction and cost.

### Starting the worker early

After a wardrobe request has permission to use the chosen worker,
start warming it while independent work runs. The warm call takes
no capture. Use the returned backend for submissions and await them
before leaving the request.

```python
async with prewarm(client) as prepared:
    await independent_work()
    outcome = await submit(prepared, capture, current=current, progress=progress, deliver=deliver)
```

All submissions in one scope wait for the same warm call. Cancelling
one waiter leaves the others running. A failed warm-up prevents the
build. Each job still checks the profile revision before sending its
views and before delivery. Exiting cancels and drains an unused warm-up.
A saved handle rejects new work and releases its references to the
provider and the warm-up task, including the task’s copy of the request
context. The caller can still reuse its own provider in a new scope.
There is no shared cache across requests.

Run `.venv/bin/python gpu-worker/bench_jobs.py --prewarm` to compare
scheduling on loopback. The test simulates 40 ms each for independent
work and worker start, then transfers three synthetic 720p masks and
checks delivery. It alternates the order over 30 runs per path.

| Simulated waits on loopback | Median | p95 |
| --- | ---: | ---: |
| Sequential | 100.65 ms | 135.50 ms |
| Overlapping | 59.67 ms | 72.64 ms |

The median saving was about one simulated wait. Real shop latency,
GPU cold starts and provider billing require separate measurements.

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

### Projecting an indexed mesh

The command above now compares the original box masks with a mesh of
48 vertices and 72 triangles. The same mesh produces all three views.
The 30 mm discrepancy remains visible only from the side.

`project_mesh` takes vertices in millimetres (right, up, depth) and
triangles as triples of zero-based vertex indices. Supply a shared
image size, pixel origin and millimetres per pixel. The horizontal
axis is right for front, depth for side and left for back. Up moves
towards the top of each image.

Each vertex rounds to the nearest pixel centre. A vertex outside any
grid after rounding fails the check. So does an entirely empty view.
The silhouette is the union of triangles with non-zero projected area.
Features below pixel resolution can disappear. This fixture assumes
orthographic cameras and a known pose. It cannot fit a camera, recover
an occluded surface or measure likeness.

With each face split into four triangles four times, all three
303 × 543 masks still matched the original mesh pixel for pixel.
The cloud CPU took these times to produce the three masks for 18,432
triangles, alternating the two layouts for 30 runs each. Timings
exclude mesh preparation and scoring.

| Vertex layout | Vertices | Median | p95 |
| --- | ---: | ---: | ---: |
| Separate corners per triangle | 55,296 | 115.41 ms | 156.50 ms |
| Shared vertices | 9,228 | 54.87 ms | 71.73 ms |

### Matching opposite outlines

For a fixed mesh and pose, opposite orthographic cameras see the same
outline reflected about the horizontal origin `cx`. A front column `u`
maps to `2 * cx - u`. If this lands on a pixel centre, the worker
draws the front once and reflects its binary mask. This avoids rounding
the same edge two different ways. The worker checks both projections
for clipping even when the origin is off centre. For other origins it
draws both views separately.

This applies only to the projected mesh outline. Each reference mask
still comes from its own view. The method cannot infer how the back
looks or compensate for a change in pose or perspective.

In a synthetic check of sloping triangles the two outlines previously
disagreed in 24 of 988 valid cases at a whole-pixel origin and in all
971 valid cases at a half-pixel origin. The revised check matched in
all those cases. Seven additional half-pixel cases produced a valid
outline because the rear projection no longer collapsed on rounding.

With the same 18,432-triangle fixture above, 30 alternating runs per
version on a cloud CPU gave the following three-view times. The box
masks matched exactly before and after.

| Projection | Median | p95 |
| --- | ---: | ---: |
| Draw three masks separately | 57.39 ms | 62.94 ms |
| Draw two and reflect the front | 40.41 ms | 47.13 ms |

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

The previous check found foreground pixels with at least one background
neighbour. A 3 × 3 filter subtracted the eight neighbours from eight times
the centre. On a binary mask every positive result became 255. A black
border kept edges on the image boundary. Scanning the resulting bytes
avoided creating a Python integer for every background pixel.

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
git show 0921940:gpu-worker/silhouettes.py > "$before/silhouettes.py"
.venv/bin/python "$before/bench_silhouettes.py"
```

All four scores matched on 1,500 additional synthetic pairs. This measures
the geometry check alone. GPU reconstruction and likeness remain untested.

### Comparing nearby outlines in bulk

The current scorer packs each binary mask into one bit per pixel. It
counts the overlap and union, then removes pixels surrounded by eight
foreground neighbours. A black border keeps adjacent rows separate
when the outline moves by up to three pixels.

To find short gaps, shift the target outline in order of increasing
distance. Each source pixel counts once, at its first match. For gaps
over three pixels, search the full target by row as above. When a query
lies beyond either end of a row, the nearest endpoint gives the answer
for that row. The three-pixel radius limits the shortcut, never the
reported error.

Each time in ms covers front, side and back on a shared Linux CPU.
We alternated the previous scorer (`0921940`) and this one for 30 runs
each after two warm-ups, excluding mask creation. The 130 mm case
adds 120 mm of blank space on opposite sides of each pair to test
larger errors without clipping. Both cases retain the side depth error.

| Shift | Mask size | Before median / p95 | After median / p95 |
| ---: | ---: | ---: | ---: |
| 10 mm | 101 × 181 | 5.39 / 7.90 | 1.65 / 2.05 |
| 10 mm | 303 × 543 | 39.75 / 53.72 | 12.53 / 13.89 |
| 130 mm | 113 × 181 | 15.54 / 20.80 | 10.73 / 11.82 |
| 130 mm | 339 × 543 | 149.72 / 175.76 | 98.34 / 122.56 |

All four metrics agreed exactly on both benchmarks and 2,500 additional
synthetic pairs. Run `.venv/bin/python gpu-worker/bench_silhouettes.py`
for the 10 mm case. [PR #357](https://github.com/sergiopesch/cachivache/pull/357)
includes the paired timing script. These results cover CPU scoring only.

## Checking alignment across poses

A garment can sit correctly in the reference pose and slide away from
the avatar as it moves. To detect this, fit **one** rotation and translation
from avatar to collider coordinates. Keep that placement for the whole clip.

After conversion, supply matching anatomical landmarks as dictionaries
of names to (x, y, z) positions in millimetres. Both rigs must use the same
physical scale, handedness and pose at each comparison. Include at least
four non-coplanar points in the reference pose, including a depth cue.
Use the same names in every frame.

```python
from rig_alignment import calibrate

placement = calibrate(avatar_rest, collider_rest)
rest_gaps = placement.gaps_mm(avatar_rest, collider_rest)
for avatar, collider in paired_poses:
    gaps = placement.gaps_mm(avatar, collider)
    print(max(gaps, key=gaps.get), max(gaps.values()))
```

The Kabsch fit uses equal weights and rejects a reflected solution.
It preserves scale, so a size error remains visible even at rest. Check
the reference gaps before interpreting motion. Wrong joint correspondences
can distort the fit. Small gaps alone cannot establish surface clearance
or likeness.

With 24 synthetic landmarks over 150 frames, refitting each frame hid a
5 mm displacement in every frame. Reusing the reference placement
reported the full 5 mm throughout. Across 30 runs per method on the cloud
CPU, the comparison took 4.23 ms median and 7.47 ms p95 with one placement,
versus 12.65 ms and 25.11 ms when refitting. See [#350](https://github.com/sergiopesch/cachivache/pull/350)
for the script. Run `python -m pytest tests/test_rig_alignment.py` with the
Python 3.12 development dependencies. This checks synthetic coordinates
only. Meta's MHR to SMPL-X conversion and joint mapping remain untested.

## WebGL 2 stage probe

This offline check for #180 opens a fresh GTK stage with one synthetic
private card on an isolated display. It needs the Linux desktop libraries,
WebKitGTK 6, Xvfb, D-Bus and Mesa. From the repository root, run

```sh
for disable in 0 1; do
  WEBKIT_DISABLE_DMABUF_RENDERER=$disable GSK_RENDERER=cairo \
    GDK_BACKEND=x11 GSETTINGS_BACKEND=memory PYTHONPATH=clients/linux/desktop \
    xvfb-run -a dbus-run-session -- /usr/bin/python3 gpu-worker/bench_viewer.py
done
```

Add `--large` after `bench_viewer.py` to draw 81,919 points instead of
16,383. The larger run allows 45 seconds for the measurements on a
software renderer. Both sizes keep the same canvas and point size.

The vertex shader reads point centres from a floating-point texture.
The probe checks an off-centre marker and its mirror at each quarter
turn. It also draws two overlapping, half-opacity points. The nearer
colour must dominate and the farther colour must remain visible. The
colours swap places when the camera turns halfway round. Drawing in
input order failed this check on the first view.

For the rotating ellipsoid, points with a Gaussian opacity profile
share a 384 × 384 canvas. The probe sorts the centres from back to front
each frame and sends only the reordered indices to WebGL. Masking must
hide the window and remove both the private card and its canvas. After
masking, the probe closes the stage and checks that WebKit releases the
native view. Teardown is outside the frame timings. The installed stage
never loads this script.

### Depth ordering

The large cloud puts all four overlap markers above index 65,535.
Using 16-bit indices there wrapped the IDs and left the first test
pixel black. Both sizes now send 32-bit indices to WebGL 2.

Higher clip-space depth is farther away. For finite Float32 centres
the probe maps positive depth to a decreasing unsigned key below
0x80000000. Negative depth already has bits that increase with
magnitude. Both zeros map to 0x80000000. Four stable radix passes,
starting with the lowest byte, keep ties in input order and reuse
the same two index arrays. A separate check projects a pair of
markers to positive and negative zero.

For comparison, the previous sort packs a depth rank and point ID
into one number. The benchmark allows 17 bits for the ID so this
baseline can represent both clouds. It checks every index from both
methods against a direct depth comparison for all 35 views.

Cloud WebKit on the CPU, median / p95 in ms over 30 samples after five
warm-ups. The CPU columns give time per sort in batches of five,
alternating which method runs first. The last three columns show
animation frame intervals, including scheduling and, for the sorted
draw, radix sorting and index upload.

| Points | Disable DMA-BUF | CPU packed | CPU radix | Clear | Unsorted draw | Sorted draw |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 16,383 | 0 | 1.4 / 3 | 0.4 / 0.6 | 17 / 22 | 20.5 / 25 | 19 / 25 |
| 16,383 | 1 | 1.4 / 2.4 | 0.4 / 0.6 | 16 / 18 | 20 / 40 | 21 / 26 |
| 81,919 | 0 | 7.9 / 10.6 | 2 / 2.6 | 19.5 / 29 | 58 / 66 | 77 / 109 |
| 81,919 | 1 | 8.1 / 9.4 | 2 / 2.6 | 16 / 18 | 62.5 / 95 | 76.5 / 90 |

Even the unsorted large draw exceeded the 16.7 ms frame budget.
Frame intervals cannot establish GPU completion time or 60 fps on the
ThinkPad. The check covers centre depth for synthetic points only.
Real avatar geometry, an animated rig and a comparison with the
original captures remain open.

### Orbit controls

Add `--controls` to the [WebKit command](#webgl-2-stage-probe) to run the
interaction check in place of the sort and frame timing loops. Use
`--controls --large` for the larger cloud. The private card has Front
and Back buttons and a labelled slider from −180° to 180°. The slider
accepts keyboard and pointer input. Changes before the next animation
frame share a single draw at the latest angle.

For each of 35 views the check sends four slider updates in one turn.
It compares all 384 × 384 RGBA pixels with a reference that draws every
angle. It also checks both presets against direct draws, removes the
card with a request pending and verifies that the detached canvas gets
no draw. After restoring the card, the check queues one last frame.
It cancels that frame and disconnects the buttons and slider before
releasing both saved views. Neither the queued frame nor fresh input
may draw again. The host then masks the card and its controls.

On cloud WebKit, all pixels matched. The table shows median / p95 in ms
from the first draw through one full image readback. Each run alternates
the order of the two methods and keeps 30 samples after five warm-ups.

| Points | Disable DMA-BUF | Draw every angle | Draw latest angle |
| ---: | ---: | ---: | ---: |
| 16,383 | 0 | 53.5 / 87 | 14.5 / 35 |
| 16,383 | 1 | 50 / 72 | 14 / 19 |
| 81,919 | 0 | 194 / 261 | 54 / 72 |
| 81,919 | 1 | 214 / 280 | 61.5 / 100 |

This saves work when several updates arrive before a frame. The timings
exclude event dispatch and the wait for that frame. A single draw of
the large cloud still exceeds the 16.7 ms budget on this CPU.

### Returning to Front and Back

The same `--controls` check also measures repeat visits to the two
presets. At 0° and 180° the first draw saves the colour buffer in the
private card's WebGL context. Returning to that angle copies the saved
pixels. All other angles still sort and draw the points. Two 384 × 384
RGBA8 images cost 1.125 MiB before driver overhead. The probe deletes
both renderbuffers and framebuffers before returning to the host.

This only works for the fixed synthetic model and canvas. A change of
pose, geometry, appearance, lighting or canvas size would require
discarding both views. A walk cycle cannot reuse these stills.

Each of 18 rounds draws two references, then selects Front, Back, Front
and Back. The check compares every byte after each selection and counts
point draws. WebKit returned black pixels on a repeat until the probe
cleared the canvas immediately before copying the saved view.

Cloud WebKit on Xvfb, median / p95 in ms through full readback. Each
column includes 30 samples after three warm-up rounds. Timing starts
inside the animation callback and excludes the wait for that callback.

| Points | Disable DMA-BUF | Fresh draw | First visit including storage | Repeat visit |
| ---: | ---: | ---: | ---: | ---: |
| 16,383 | 0 | 13 / 16 | 13.5 / 27 | 2 / 3 |
| 16,383 | 1 | 15 / 20 | 15 / 28 | 1.5 / 6 |
| 81,919 | 0 | 58.5 / 106 | 65 / 85 | 2 / 5 |
| 81,919 | 1 | 52.5 / 77 | 52 / 64 | 1 / 4 |

All 288 preset selections matched their references. The first visit
can cost more than a fresh draw. These measurements cover a static
probe on a cloud CPU. Continuous rotation still exceeds the frame
budget there, and the Radeon remains unmeasured.
