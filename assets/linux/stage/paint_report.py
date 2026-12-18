"""Summarise desktop stage stderr from stdin. Never echo input, including card IDs."""

import math
import re
import statistics
import sys

FRAME_MS = 16

# Match whole, unprefixed records. Older pages omit both frame timings
# or report only the first picture count, with no denominator.
PAINT = re.compile(
    rb"stage: card [A-Za-z0-9_-]{1,64} (?:pending|ready|error) painted in (\d{1,12}) ms"
    rb"(?: first_callback=(\d{1,5}\.\d) ms frame_gap=(\d{1,5}\.\d) ms)?"
    rb"(?: thumbnails=(\d{1,2})(?: thumbnails_next=(\d{1,2}) thumbnails_expected=(\d{1,2}))?)?"
)
WORKING = re.compile(rb"stage: working card acceptance to paint (\d{1,12}\.\d) ms")


def timing(label, samples, target=None):
    if not samples:
        print(f"{label}  n=0")
        return
    samples.sort()
    n = len(samples)
    p95 = samples[math.ceil(0.95 * n) - 1]  # nearest rank
    line = f"{label}  n={n}  median={statistics.median(samples):.2f} ms  p95={p95:.1f} ms"
    if target is not None:
        line += f"  <= {target} ms {sum(x <= target for x in samples)}/{n}"
    print(line)


def report(lines):
    arrivals, callbacks, gaps, working = [], [], [], []
    eligible = first_full = next_full = no_pictures = unknown = invalid = 0
    timed = within = complete_within = 0
    for raw in lines:
        line = raw.rstrip(b"\r\n")
        if match := WORKING.fullmatch(line):
            working.append(float(match[1]))
            continue
        match = PAINT.fullmatch(line)
        if not match:
            if line.startswith((b"stage: card ", b"stage: working card ")):
                invalid += 1
            continue
        elapsed, callback, gap, first, following, expected = match.groups()
        if callback and max(float(callback), float(gap)) > 60_000:
            invalid += 1
            continue
        if first is not None:
            if int(first) > 12 or (expected and not int(first) <= int(following) <= int(expected) <= 12):
                invalid += 1
                continue
            if expected is None:
                unknown += 1
            elif int(expected) == 0:
                no_pictures += 1
            else:
                eligible += 1
                complete = int(first) == int(expected)
                first_full += complete
                if callback is not None:
                    timed += 1
                    if float(callback) <= FRAME_MS:
                        within += 1
                        complete_within += complete
                next_full += int(following) == int(expected)
        arrivals.append(int(elapsed))
        if callback:
            callbacks.append(float(callback))
            gaps.append(float(gap))

    timing("Arrival to paint", arrivals)
    timing("Page to first callback", callbacks, FRAME_MS)
    timing("Frame gap", gaps)
    timing("Working acceptance to paint", working, 50)
    print(f"Picture updates  eligible={eligible}  complete_first={first_full}  complete_next={next_full}")
    print(
        f"Picture deadlines  timed={timed}  within_{FRAME_MS}ms={within}"
        f"  complete_within_{FRAME_MS}ms={complete_within}  untimed={eligible - timed}"
    )
    print(f"Zero expected={no_pictures}  unknown expected={unknown}  invalid records={invalid}")
    return 0 if arrivals or working else 1


if __name__ == "__main__":
    sys.exit(report(sys.stdin.buffer))
