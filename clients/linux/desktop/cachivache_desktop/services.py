"""Start, watch and stop the programs behind Cachivache.

Standard library only. Callbacks run on worker threads; the app hands them to
its main loop. Only processes this supervisor started are ever signalled: a
service whose port is already taken is used as it is ("external") and left
running on quit.
"""

from __future__ import annotations

import os
import signal
import socket
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .config import AppConfig, ServiceConfig, state_dir
from .state import ClientRedactor, Redactor

LOG_LIMIT = 5 * 1024 * 1024  # a log past this is started afresh

OnLine = Callable[[str, str, str], None]  # service, stream, line
OnState = Callable[[str, str, str], None]  # service, state, detail


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class Service:
    def __init__(
        self,
        cfg: ServiceConfig,
        log_dir: Path,
        keep_transcripts: bool,
        on_line: OnLine,
        on_state: OnState,
        extra_env: dict[str, str] | None = None,
    ):
        self.cfg = cfg
        # Set by the app, not the config file: the per-launch stage token path.
        self.extra_env = dict(extra_env or {})
        self.log_path = log_dir / f"{cfg.name}.log"
        self.keep_transcripts = keep_transcripts
        self.on_line = on_line
        self.on_state = on_state
        self.proc: subprocess.Popen[bytes] | None = None
        self.state = "stopped"
        self.detail = ""
        self.stopping = False
        self.last_error = ""
        self._log_lock = threading.Lock()
        self._log = None
        # The client prints what was heard; its log keeps only known status
        # lines. Other parts get the quote and "heard" filter.
        if cfg.name == "client":
            self._redact = {st: ClientRedactor(st, keep_transcripts) for st in ("stdout", "stderr")}
        else:
            self._redact = {"stdout": Redactor(keep_transcripts), "stderr": Redactor(keep_transcripts)}
        self.pid_path = state_dir() / f"{cfg.name}.pid"
        self.adopted_pgid: int | None = None  # ours from an earlier run of the app
        # Hands-free listening that a restart ended comes back by itself
        # (18 Dec: a restart left the app in hold mode and what was said
        # after it was never heard). The file is written when the
        # supervisor ends a client that was still listening, and used up by
        # the next start.
        self.listening_path = state_dir() / "hands-free"
        self._hands_free = False
        self._pumps: list[threading.Thread] = []
        self._reaper: threading.Thread | None = None

    # -- state ------------------------------------------------------------
    def _set(self, state: str, detail: str = "") -> None:
        self.state, self.detail = state, detail
        self.on_state(self.cfg.name, state, detail)

    @property
    def ours(self) -> bool:
        return self.proc is not None or self.adopted_pgid is not None

    def alive(self) -> bool:
        if self.state == "external" or self.adopted_pgid is not None:
            return self.cfg.port is None or port_open(self.cfg.port)
        return self.proc is not None and self.proc.poll() is None

    # -- logging ----------------------------------------------------------
    def _open_log(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a"
        try:
            if self.log_path.stat().st_size > LOG_LIMIT:
                mode = "w"
        except FileNotFoundError:
            pass
        self._log = open(self.log_path, mode, encoding="utf-8", buffering=1)  # noqa: SIM115
        self._log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} start: {' '.join(self.cfg.command)}\n")

    def _write_log(self, stream: str, line: str) -> None:
        with self._log_lock:
            if self._log:
                tag = "" if stream == "stdout" else "! "
                self._log.write(f"{time.strftime('%H:%M:%S')} {tag}{self._redact[stream](line)}\n")

    def _close_log(self) -> None:
        with self._log_lock:
            if self._log:
                self._log.close()
                self._log = None

    # -- lifecycle --------------------------------------------------------
    def start(self) -> bool:
        """Start (or adopt) the service and wait until it is ready."""
        if self.alive():
            return True
        self.stopping = False
        if self.cfg.port is not None and port_open(self.cfg.port):
            pgid = self._earlier_run()
            if pgid is not None:
                # Left behind when the app last stopped without cleaning up:
                # still ours, so Quit stops it.
                self.adopted_pgid = pgid
                self._set("running", "kept from the last run")
            else:
                self._set("external", f"already running on port {self.cfg.port}")
            return True
        exe = self.cfg.command[0]
        if os.sep in exe and not os.access(exe, os.X_OK):
            self.last_error = f"{exe} is missing or not executable"
            self._set("failed", self.last_error)
            return False
        self._set("starting")
        self._open_log()
        env = {**os.environ, **self.cfg.env, **self.extra_env, "PYTHONUNBUFFERED": "1"}
        if self.cfg.name == "client":
            # One pipe keeps the request and Stop ahead of the completion
            # line. Older clients still use the ordinary stdout reader.
            env["CACHIVACHE_ORDERED_OUTPUT"] = "1"
            # The mark alone decides: a flag inherited from the launch
            # environment does not open the microphone.
            env.pop("CACHIVACHE_LISTEN_ON_START", None)
            self._hands_free = False
            if self._was_listening():
                env["CACHIVACHE_LISTEN_ON_START"] = "1"
        try:
            self.proc = subprocess.Popen(
                self.cfg.command,
                cwd=self.cfg.cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,  # its own group: stop reaches wrappers and children
            )
        except OSError as e:
            self.last_error = str(e)
            self._close_log()
            self._set("failed", self.last_error)
            return False
        self._write_pid(self.proc.pid)
        self._pumps = []
        for stream, pipe in (("stdout", self.proc.stdout), ("stderr", self.proc.stderr)):
            pump = threading.Thread(target=self._pump, args=(stream, pipe), daemon=True)
            pump.start()
            self._pumps.append(pump)
        self._reaper = threading.Thread(target=self._reap, args=(self.proc, tuple(self._pumps)), daemon=True)
        self._reaper.start()
        if self.cfg.port is None:
            self._set("running")
            return True
        deadline = time.monotonic() + self.cfg.ready_timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                return False  # _reap reports it
            if port_open(self.cfg.port):
                self._set("running")
                return True
            time.sleep(0.1)
        self.last_error = f"not ready on port {self.cfg.port} after {self.cfg.ready_timeout:.0f} s"
        self.stop()
        self._set("failed", self.last_error)
        return False

    def _write_pid(self, pid: int) -> None:
        # pid plus its start time names the process even after a wrapper
        # execs into the real program (cmdline changes, start time does not).
        try:
            self.pid_path.parent.mkdir(parents=True, exist_ok=True)
            self.pid_path.write_text(f"{pid} {_start_time(pid)}\n", encoding="utf-8")
        except OSError:
            pass

    def _earlier_run(self) -> int | None:
        """The process group this app started last time, if it is still that process."""
        try:
            pid_text, started = self.pid_path.read_text(encoding="utf-8").split()
            pid = int(pid_text)
            if started == "None" or _start_time(pid) != started or os.getpgid(pid) != pid:
                return None
            return pid
        except (OSError, ValueError):
            return None

    def _pump(self, stream: str, pipe) -> None:
        for raw in iter(pipe.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            channel = stream
            if self.cfg.name == "client" and stream == "stderr" and line.startswith("@cachivache-output "):
                # Restore the private channel before logging or recording
                # service errors, even for text that looks like a status.
                channel = "stdout"
                line = line.removeprefix("@cachivache-output ")
            elif stream == "stderr" and line.strip():
                self.last_error = line.strip()
            if self.cfg.name == "client" and channel == "stderr":
                proc = self.proc
                # Lines of a client that was replaced say nothing about the new one.
                if proc is None or pipe in (proc.stdout, proc.stderr):
                    self._note_listening(line)
            self._write_log(channel, line)
            self.on_line(self.cfg.name, channel, line)
        pipe.close()

    # How long after the client ended its hands-free listening is restored.
    LISTEN_AGAIN_S = 600.0

    def _note_listening(self, line: str) -> None:
        """Whether the running client listens hands-free, from its own
        lines. Memory only: the file is written when the client has ended
        (see _reap) and never while it runs."""
        if line.startswith("Listening… hands-free"):
            self._hands_free = True
        elif line.startswith(("Stopped listening.", "✗ the microphone stopped")):
            # The user's own off tap or Stop, or the microphone was lost.
            # The client prints neither when the supervisor stops it, so
            # this holds during a shutdown too: an Off still in the pipe
            # wins over the restart. A mark an earlier start could not use
            # up goes too.
            self._hands_free = False
            self._drop_mark()

    def _drop_mark(self) -> None:
        try:
            os.unlink(self.listening_path)
        except OSError:
            pass  # still there: _was_listening restores only what it can remove

    def _mark_listening(self) -> bool:
        """Leave the mark for the next start: a new plain file, never an
        existing entry (a link, a pipe, a directory)."""
        try:
            self.listening_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.unlink(self.listening_path)
            except FileNotFoundError:
                pass
            fd = os.open(self.listening_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            return True
        except OSError:
            return False

    def _was_listening(self) -> bool:
        """Whether the client was listening hands-free when the supervisor
        last ended it, at most LISTEN_AGAIN_S ago. The mark is used up by
        this call: it restores listening once, and only if it could be
        removed. Anything but a plain file of ours with a time in that
        window (a directory, a link, a time in the future, an error) means
        hold-to-talk."""
        try:
            st = os.lstat(self.listening_path)
        except OSError:
            return False
        age = time.time() - st.st_mtime
        good = stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and 0 <= age <= self.LISTEN_AGAIN_S
        try:
            os.unlink(self.listening_path)
        except OSError:
            return False  # a mark that cannot be used up restores nothing
        return good

    # How long the end of a client waits for its last lines to be read.
    DRAIN_S = 1.0

    def _reap(self, proc: subprocess.Popen[bytes], pumps: tuple[threading.Thread, ...] = ()) -> None:
        code = proc.wait()
        if proc is not self.proc:
            return
        # What this client last printed is read before its end is recorded:
        # an Off just before the exit must not be overtaken. Shorter than
        # stop()'s wait for this thread, and only this client's readers.
        deadline = time.monotonic() + self.DRAIN_S
        for pump in pumps:
            pump.join(max(0.0, deadline - time.monotonic()))
        drained = not any(pump.is_alive() for pump in pumps)
        if proc is not self.proc:
            return  # another client was started meanwhile: its state is not ours
        self._write_log("stderr", f"exited with code {code}")
        self._close_log()
        self.proc = None
        self.pid_path.unlink(missing_ok=True)
        listening, self._hands_free = self._hands_free, False
        if self.cfg.name != "client":
            pass  # the mark is the client's: the brain or Whisper ending says nothing about it
        elif listening and drained:
            # Ended (by the supervisor, or a crash) while still listening,
            # with every line read: the next start may listen again.
            self._mark_listening()
        else:
            self._drop_mark()  # nothing left over from an earlier end counts
        if self.stopping:
            self._set("stopped")
        else:
            self._set("failed", self.last_error or f"exited with code {code}")

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the service if this supervisor started it."""
        self.stopping = True
        proc = self.proc
        if proc is None and self.adopted_pgid is not None:
            pgid, self.adopted_pgid = self.adopted_pgid, None
            for s in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(pgid, s)
                except ProcessLookupError:
                    break
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline and _group_alive(pgid):
                    time.sleep(0.05)
                if not _group_alive(pgid):
                    break
            self.pid_path.unlink(missing_ok=True)
            self._set("stopped")
            return
        if proc is None:
            if self.state == "external":
                self._set("stopped", "left running (not started here)")
            return
        # The client quits cleanly on Ctrl+C; servers on SIGTERM.
        sig = signal.SIGINT if self.cfg.name == "client" else signal.SIGTERM
        for s, wait in ((sig, timeout), (signal.SIGKILL, 2.0)):
            try:
                os.killpg(proc.pid, s)
            except ProcessLookupError:
                break
            try:
                proc.wait(wait)
                break
            except subprocess.TimeoutExpired:
                continue
        # Return only once the exit is recorded (state "stopped", proc cleared).
        reaper = self._reaper
        if reaper is not None and reaper is not threading.current_thread():
            reaper.join(2.0)


def _start_time(pid: int) -> str | None:
    """Clock ticks since boot when `pid` started (field 22 of /proc/pid/stat)."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            stat = f.read()
        return stat.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class Supervisor:
    """The services in order. Restarts a crashed client a few times."""

    CLIENT_RETRIES = 3  # per minute
    _ATTEMPTS = ("whisper", "brain", "client")

    # Services that get the launch env: the brain serves the stage with it,
    # the voice client presents it so its answers may show as cards.
    LAUNCH_ENV_FOR = ("brain", "client")

    def __init__(self, config: AppConfig, on_line: OnLine, on_state: OnState, launch_env: dict[str, str] | None = None):
        self.config = config
        self._on_state_outer = on_state
        self.services = {
            s.name: Service(
                s,
                config.log_dir,
                config.keep_transcripts,
                on_line,
                self._on_state,
                launch_env if s.name in self.LAUNCH_ENV_FOR else None,
            )
            for s in config.services
        }
        self._lock = threading.Lock()
        self._client_restarts: list[float] = []
        self.paused = False
        self.running = False
        self.closed = False  # set by shutdown(): nothing starts again

    def _on_state(self, name: str, state: str, detail: str) -> None:
        self._on_state_outer(name, state, detail)
        if state == "failed" and name == "client" and self.running and not self.paused:
            now = time.monotonic()
            self._client_restarts = [t for t in self._client_restarts if now - t < 60] + [now]
            if len(self._client_restarts) <= self.CLIENT_RETRIES:
                threading.Timer(2.0, self._restart_client).start()

    def _restart_client(self) -> None:
        with self._lock:
            if self.running and not self.paused and not self.closed and "client" in self.services:
                self.services["client"].start()

    def start(self) -> bool:
        """Start every service in order; stop at the first that fails."""
        with self._lock:
            if self.closed:
                return False
            self.running = True
            for name in self._ATTEMPTS:
                svc = self.services.get(name)
                if svc is None or (name == "client" and self.paused):
                    continue
                if not svc.start():
                    return False
            return True

    def pause(self) -> None:
        self.paused = True
        if "client" in self.services:
            self.services["client"].stop()

    def resume(self) -> bool:
        self.paused = False
        if not self.running:
            return self.start()
        with self._lock:
            return not self.closed and self.services["client"].start()

    def _stop_all(self) -> None:
        self.running = False
        for name in reversed(self._ATTEMPTS):
            svc = self.services.get(name)
            if svc is not None:
                svc.stop()

    def stop(self) -> None:
        with self._lock:
            self._stop_all()

    def shutdown(self) -> None:
        """Stop everything for good (Quit): later starts and retries do nothing."""
        self.closed = True
        self.stop()

    def restart(self) -> bool:
        with self._lock:
            if self.closed:
                return False
            self._stop_all()
            self._client_restarts.clear()
        return self.start()
