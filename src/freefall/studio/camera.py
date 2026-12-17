"""The laptop camera as a stream of JPEG frames (ADR 0004 step B).

The ThinkPad's webcam is a UVC camera that already encodes MJPEG, up to
2592x1944 at 30 fps. ``ffmpeg`` reads it from V4L2 and copies the camera's own
JPEG frames to a pipe (no re-encode, so a kept frame is exactly what the
sensor's encoder produced), framed as multipart so each frame's length is
known and no byte scan is needed.

Only the newest frame is kept: the pose check is slower than the camera, and a
stale frame is worse than a dropped one. Frames live in memory only, nothing
is written to disk, and the camera (and its light) is on only between
``open`` and ``close``.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from dataclasses import dataclass

DEVICE = "/dev/video0"
SIZE = (1920, 1080)
FPS = 30
FRAME_MAX = 8 * 1024 * 1024  # a 5 MP MJPEG frame is about 1 MB: anything larger is not a frame
HEADER_MAX = 64  # header lines read before giving up on one part
FIRST_FRAME_S = 5.0  # a UVC camera delivers within about a second
CLOSE_S = 1.0


class CameraError(Exception):
    """The camera could not be opened or stopped delivering frames."""


@dataclass(frozen=True)
class Frame:
    t: float  # time.monotonic() when the frame was read
    jpeg: bytes
    n: int  # frame number since the camera opened, from 1


def command(device: str = DEVICE, size: tuple[int, int] = SIZE, fps: int = FPS) -> list[str]:
    """The ffmpeg line: camera MJPEG in, the same frames out as multipart."""
    return [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "v4l2",
        "-input_format",
        "mjpeg",
        "-video_size",
        f"{size[0]}x{size[1]}",
        "-framerate",
        str(fps),
        "-i",
        device,
        "-c:v",
        "copy",
        "-f",
        "mpjpeg",
        "-",
    ]


async def read_part(stream: asyncio.StreamReader) -> bytes | None:
    """One JPEG from ffmpeg's multipart stream, or None at its end.

    Each part is a boundary line, headers with a Content-length, a blank
    line and that many bytes. Anything that does not fit is an error rather
    than a guess: a wrong length would shift every later frame."""
    length = None
    for _ in range(HEADER_MAX):
        line = await stream.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            if length is None:
                continue  # the blank line that ends the previous part
            break
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            try:
                length = int(value.strip())
            except ValueError:
                raise CameraError("camera stream: unreadable frame length") from None
    else:
        raise CameraError("camera stream: no frame header")
    if not 4 <= length <= FRAME_MAX:
        raise CameraError(f"camera stream: frame of {length} bytes")
    try:
        data = await stream.readexactly(length)
    except asyncio.IncompleteReadError:
        return None
    if data[:2] != b"\xff\xd8":
        raise CameraError("camera stream: not a JPEG frame")
    return data


class Camera:
    """The camera while it is open. ``await camera.next()`` gives the newest
    frame not yet handed out, waiting for one if needed."""

    def __init__(self, device: str | None = None, size: tuple[int, int] = SIZE, fps: int = FPS, spawn=None):
        self.device = device or os.environ.get("CACHIVACHE_CAMERA") or DEVICE
        self.size = size
        self.fps = fps
        self._spawn = spawn or self._ffmpeg
        self._proc = None
        self._reader: asyncio.Task | None = None
        self._latest: Frame | None = None
        self._fresh = asyncio.Event()
        self._error: Exception | None = None
        self._ended = False
        self.frames = 0  # frames the camera delivered
        self.opened_at: float | None = None
        self.first_at: float | None = None

    async def _ffmpeg(self):
        if shutil.which("ffmpeg") is None:
            raise CameraError("ffmpeg is not installed")
        return await asyncio.create_subprocess_exec(
            *command(self.device, self.size, self.fps),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=FRAME_MAX,
        )

    async def open(self) -> Camera:
        if self._proc is not None:
            raise CameraError("the camera is already open")
        # Nothing of an earlier open survives: its last frame, its end and its
        # error belong to a camera that is closed.
        self._latest = None
        self._fresh = asyncio.Event()
        self._error = None
        self._ended = False
        self.frames = 0
        self.first_at = None
        self.opened_at = time.monotonic()
        try:
            self._proc = await self._spawn()
        except OSError as exc:
            raise CameraError(f"camera did not start: {type(exc).__name__}") from None
        self._reader = asyncio.get_running_loop().create_task(self._read())
        return self

    async def _read(self) -> None:
        try:
            while True:
                jpeg = await read_part(self._proc.stdout)
                if jpeg is None:
                    break
                self.frames += 1
                now = time.monotonic()
                if self.first_at is None:
                    self.first_at = now
                self._latest = Frame(now, jpeg, self.frames)
                self._fresh.set()
        except CameraError as exc:
            self._error = exc
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a broken pipe or reader limit: the stream is over
            self._error = CameraError(f"camera stream failed: {type(exc).__name__}")
        finally:
            self._ended = True
            self._fresh.set()

    async def _why(self) -> CameraError:
        if self._error is not None:
            return self._error  # type: ignore[return-value]
        said = b""
        stderr = getattr(self._proc, "stderr", None)
        if stderr is not None:
            try:
                said = await asyncio.wait_for(stderr.read(400), 0.5)
            except (TimeoutError, asyncio.TimeoutError):
                said = b""
        text = " ".join(said.decode("utf-8", "replace").split())[:200]
        # ffmpeg names the device and the reason (busy, missing, no permission).
        return CameraError(f"camera stopped: {text}" if text else "camera stopped")

    async def next(self, timeout: float = FIRST_FRAME_S) -> Frame:
        """The newest frame not yet returned. Raises CameraError when the
        camera ended or gave nothing within ``timeout`` seconds."""
        if self._proc is None:
            raise CameraError("the camera is not open")
        if not self._fresh.is_set():
            try:
                await asyncio.wait_for(self._fresh.wait(), timeout)
            except (TimeoutError, asyncio.TimeoutError):
                raise CameraError(f"no camera frame in {timeout:.0f} s") from None
        frame, self._latest = self._latest, None
        if frame is None:
            raise await self._why()
        if not self._ended:
            self._fresh.clear()
        return frame

    async def close(self) -> None:
        """Stop the camera. Safe to call twice; the light goes off here."""
        proc, self._proc = self._proc, None
        reader, self._reader = self._reader, None
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), CLOSE_S)
            except (TimeoutError, asyncio.TimeoutError):
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        self._latest = None

    async def __aenter__(self) -> Camera:
        return await self.open()

    async def __aexit__(self, *exc) -> None:
        await self.close()
