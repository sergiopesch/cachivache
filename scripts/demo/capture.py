"""Record a single take on record.sh's private GNOME display. No microphone."""

import json
import os
import socket
import subprocess as sp
import time
from pathlib import Path

from freefall import instant

HOME = Path.home()
CONTROL = HOME / ".freefall/control-18766.sock"
CLIENT = ["clients/target/debug/freefall-linux", "--brain", "ws://127.0.0.1:18766/v1/session"]
VIDEO = HOME / "take.mkv"
GIF = Path("assets/cachivache-desktop.gif")


def read(*args):
    return sp.check_output(args, text=True, timeout=12).strip()


def request(text, target=None):
    mode = ["background", "--private", target] if target else ["dry-run"]
    result = sp.run([*CLIENT, "--mode", *mode, "--text", text], text=True, capture_output=True, timeout=14)
    print(text, result.stdout, result.stderr, flush=True)
    if result.returncode or "ok=true" not in result.stdout + result.stderr:
        raise RuntimeError(text)


def check_volume(percent):
    level = read("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@")
    if level != f"Volume: {percent / 100:.2f}":
        raise RuntimeError(level)


def stop(text):
    with sp.Popen(
        [*CLIENT, "--mode", "dry-run", "--text", text], stdout=sp.PIPE, stderr=sp.STDOUT, text=True
    ) as client:
        time.sleep(2)
        with socket.socket(socket.AF_UNIX) as control:
            control.settimeout(5)
            control.connect(str(CONTROL))
            control.sendall(b'{"op":"stop"}\n')
            reply = json.loads(control.makefile().readline())
        log, _ = client.communicate(timeout=8)
        print(reply, log, flush=True)
        if reply != {"value": {"stopped": True}} or "task stopped" not in log or "ok=true" in log:
            raise RuntimeError("Stop did not interrupt the pending run")


def windows():
    return [w for w in read("wmctrl", "-lx").splitlines() if w.split()[1] == "1"]


def take(cue):
    if read("xdotool", "get_desktop") != "1" or windows():
        raise RuntimeError("The recording workspace must start empty")
    cue("ENGLISH", "Open Firefox", "New window")
    time.sleep(0.6)
    request("Open Firefox", "Firefox")
    time.sleep(1.6)
    opened = windows()
    if len(opened) != 1 or "Navigator.Firefox" not in opened[0]:
        raise RuntimeError(opened)
    cue("ENGLISH", "Set the volume to 30%", "GNOME  /  Sound")
    read("xdotool", "key", "super+s")
    time.sleep(1)
    request("Set the volume to 30%", "demo-volume")
    check_volume(30)
    cue("ENGLISH", "Set the volume to 30%", "Volume   30%")
    time.sleep(1.5)
    cue("ESPAÑOL", "Pon el volumen al 70%", "GNOME  /  Sonido")
    time.sleep(0.8)
    request("Pon el volumen al 70%", "demo-volume")
    check_volume(70)
    cue("ESPAÑOL", "Pon el volumen al 70%", "Volumen   70%")
    time.sleep(1.6)
    read("xdotool", "key", "Escape")
    text = "Connect my headphones"
    cue("DRY RUN   /   DEFAULT", text, "Planning…")
    request(text)
    (plan,) = instant.plan(instant.match(text, platform="linux"), 1440, 900)
    cue("DRY RUN   /   NO DEVICE CHANGED", text, plan)
    time.sleep(2.5)
    text = "Show me a dry run"
    cue("DRY RUN   /   DEFAULT", text, "Running…")
    stop(text)
    cue("STOP   /   DRY RUN", "Task stopped", "Wayland   Super + Esc     /     X11   Esc twice")
    time.sleep(3)


def record():
    if not HOME.match("/tmp/cachivache-demo.*") or not CONTROL.is_socket():
        raise SystemExit("Use scripts/demo/record.sh in an offline VM")
    if read("pactl", "get-default-sink") != "studio":
        raise RuntimeError("Expected the private null sink")
    read("wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "85%")
    time.sleep(0.4)
    check_volume(85)
    cues = []
    with sp.Popen(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "x11grab",
            "-framerate",
            "20",
            "-draw_mouse",
            "0",
            "-video_size",
            "1440x900",
            "-i",
            os.environ["DISPLAY"],
            "-c:v",
            "libx264rgb",
            "-crf",
            "0",
            "-preset",
            "ultrafast",
            str(VIDEO),
        ],
        stdin=sp.PIPE,
    ) as recorder:
        start = time.monotonic()
        try:
            take(lambda *labels: cues.append((time.monotonic() - start, labels)))
        finally:
            recorder.communicate(b"q", timeout=10)
    if recorder.returncode:
        raise RuntimeError("Capture failed")
    encode(cues)


def encode(cues):
    # Editorial captions occupy their own strip below the screen capture.
    filters = ["fps=20", "pad=1440:1040:0:0:color=0x10182e", "drawbox=0:900:iw:4:color=0x57e3c2:t=fill"]
    for i, (start, (label, prompt, result)) in enumerate(cues):
        if i == 0:
            start = 0
        end = cues[i + 1][0] if i + 1 < len(cues) else 31
        for text, x, y, size, colour, style in (
            (label, 46, 930, 21, "62ead1", "-Bold"),
            (prompt, 44, 967, 40, "ffffff", "-Bold"),
            (result, "w-tw-46", 971, 28, "e1eaff", ""),
        ):
            filters.append(
                f"drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans{style}.ttf:text='{text}':expansion=none:"
                f"x={x}:y={y}:fontsize={size}:fontcolor=0x{colour}:enable='gte(t,{start:.3f})*lt(t,{end:.3f})'"
            )
    filters.append(
        "split[a][b];[a]palettegen=reserve_transparent=1[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle"
    )
    print(cues, flush=True)
    output = HOME / "demo.gif"
    sp.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(VIDEO),
            "-filter_complex",
            ",".join(filters),
            "-loop",
            "0",
            str(output),
        ],
        check=True,
    )
    duration = float(read("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(output)))
    if not 15 <= duration <= 30 or duration < cues[-1][0] + 2:
        raise RuntimeError(f"Check the recording length ({duration} s)")
    if output.stat().st_size > 8_000_000:
        raise RuntimeError("GIF exceeds 8 MB")
    GIF.write_bytes(output.read_bytes())


if __name__ == "__main__":
    record()
