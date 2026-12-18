"""Feed desktop stderr to the offline stage report without GTK or a real journal."""

import subprocess
import sys
from pathlib import Path

REPORT = Path(__file__).resolve().parents[1] / "assets/linux/stage/paint_report.py"
CARD = b"stage: card private_request ready painted in 25 ms"
WORKING = b"stage: working card acceptance to paint "


def run_report(*rows, expected=0):
    result = subprocess.run([sys.executable, str(REPORT)], input=b"\n".join(rows), capture_output=True)
    assert result.returncode == expected
    assert not result.stderr
    assert b"private_request" not in result.stdout
    return result.stdout.decode("ascii")


def test_separate_clocks_and_target_boundaries():
    report = run_report(
        CARD,  # older page
        CARD + b" first_callback=16.0 ms frame_gap=22.0 ms",
        CARD + b" first_callback=16.1 ms frame_gap=20.0 ms",
        WORKING + b"50.0 ms",
        WORKING + b"50.1 ms",
        WORKING + b"48.0 ms",
    )
    assert "Arrival to paint  n=3  median=25.00 ms  p95=25.0 ms" in report
    assert "Page to first callback  n=2  median=16.05 ms  p95=16.1 ms  <= 16 ms 1/2" in report
    assert "Frame gap  n=2  median=21.00 ms  p95=22.0 ms" in report
    assert "Working acceptance to paint  n=3  median=50.00 ms  p95=50.1 ms  <= 50 ms 2/3" in report


def test_nearest_rank_and_missing_timings():
    report = run_report(*(CARD.replace(b"25 ms", b"%d ms" % i) for i in range(20, 0, -1)))
    assert "n=20  median=10.50 ms  p95=19.0 ms" in report
    assert "Page to first callback  n=0\n" in report
    assert "Working acceptance to paint  n=0\n" in report


def test_picture_counts_are_per_update_and_need_a_positive_denominator():
    report = run_report(
        CARD + b" thumbnails=0",
        CARD + b" thumbnails=0 thumbnails_next=0 thumbnails_expected=0",
        CARD.replace(b"ready", b"pending") + b" thumbnails=12 thumbnails_next=12 thumbnails_expected=12",
        CARD + b" thumbnails=1 thumbnails_next=3 thumbnails_expected=3",
        CARD + b" thumbnails=0 thumbnails_next=0 thumbnails_expected=1",
    )
    assert "eligible=3  complete_first=1  complete_next=2" in report
    assert "Picture deadlines  timed=0  within_16ms=0  complete_within_16ms=0  untimed=3" in report
    assert "Zero expected=1  unknown expected=1  invalid records=0" in report


def test_no_raw_text_or_false_success_from_bad_records():
    report = run_report(
        b"private_request \xff" + CARD,
        CARD + b" private_request",
        CARD + b" first_callback=2.0 ms",
        CARD + b" first_callback=9.0 ms frame_gap=60000.1 ms",
        CARD + b" thumbnails=2 thumbnails_next=1 thumbnails_expected=3",
        CARD + b" thumbnails=0 thumbnails_next=0 thumbnails_expected=13",
        WORKING + b"9.0 ms private_request",
        expected=1,
    )
    assert "invalid records=6" in report
    assert "eligible=0" in report
    assert "median" not in report
    assert "invalid records=0" in run_report(expected=1)


def test_pictures_must_be_complete_and_on_time_on_the_same_update():
    on_time = CARD + b" first_callback=16.0 ms frame_gap=17.0 ms"
    late = CARD + b" first_callback=16.1 ms frame_gap=16.0 ms"
    full = b" thumbnails=3 thumbnails_next=3 thumbnails_expected=3"
    partial = b" thumbnails=2 thumbnails_next=3 thumbnails_expected=3"
    report = run_report(
        on_time + full,
        on_time + partial,
        late + full,
        CARD + full,  # no first callback timing
        on_time + b" thumbnails=0 thumbnails_next=0 thumbnails_expected=0",
        on_time + b" thumbnails=3",
        on_time + b" thumbnails=3 thumbnails_next=2 thumbnails_expected=3",
    )
    assert "eligible=4  complete_first=3  complete_next=4" in report
    assert "Picture deadlines  timed=3  within_16ms=2  complete_within_16ms=1  untimed=1" in report
    assert "invalid records=1" in report


def test_fast_partial_and_late_complete_updates_both_miss_the_deadline():
    report = run_report(
        CARD + b" first_callback=8.0 ms frame_gap=10.0 ms thumbnails=0 thumbnails_next=1 thumbnails_expected=1",
        CARD + b" first_callback=17.0 ms frame_gap=8.0 ms thumbnails=1 thumbnails_next=1 thumbnails_expected=1",
    )
    assert "Picture deadlines  timed=2  within_16ms=1  complete_within_16ms=0  untimed=0" in report
