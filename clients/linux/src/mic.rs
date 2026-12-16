//! The microphone: the default PipeWire source through `pw-record`, as PCM16
//! mono at 24 kHz (what the brain takes), read from its stdout.
//!
//! The source is open only while [`record`] runs and the audio stays in
//! memory: nothing is written to disk. GNOME shows its microphone indicator
//! while `pw-record` runs.

use std::io::Read;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, mpsc};
use std::time::{Duration, Instant};

use freefall_client_core::voice;

/// `pw-record` (pipewire-bin) writing raw samples to stdout.
pub fn pw_record() -> Command {
    let mut c = Command::new("pw-record");
    c.args(["--raw", "--rate", "24000", "--channels", "1", "--format", "s16", "-"]);
    c
}

/// Record from `source` (normally [`pw_record`]) for `length`, then stop it.
/// Fails when it cannot start, exits early with an error, or gave no audio
/// at all (no microphone, or PipeWire not running).
pub fn record(source: Command, length: Duration) -> Result<Vec<u8>, String> {
    record_until(source, length, &AtomicBool::new(false))
}

/// [`record`], but also stops early once `done` is set (the speaker pressed
/// Enter, or let go of the talk key).
pub fn record_until(mut source: Command, length: Duration, done: &AtomicBool) -> Result<Vec<u8>, String> {
    let mut child = source
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("microphone: could not start {:?}: {e}", source.get_program()))?;
    let mut out = child.stdout.take().ok_or("microphone: no output")?;
    let (tx, rx) = mpsc::channel();
    let reader = std::thread::spawn(move || {
        let mut pcm = Vec::new();
        let mut full = false;
        let mut buf = [0u8; voice::CHUNK_BYTES];
        // Bounded: never more than the brain would take.
        let cap = voice::RATE as usize * 2 * voice::MAX_SECONDS as usize;
        loop {
            match out.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    let room = cap.saturating_sub(pcm.len());
                    pcm.extend_from_slice(&buf[..n.min(room)]);
                    if room <= n {
                        full = true;
                        break;
                    }
                }
            }
        }
        let _ = tx.send(full);
        pcm
    });
    // Wait for the length, or for the recorder to end by itself.
    let until = Instant::now() + length;
    // Ended by itself (not because it filled the cap): its exit says why.
    let ended = loop {
        let left = until.saturating_duration_since(Instant::now());
        match rx.recv_timeout(left.min(Duration::from_millis(20))) {
            Err(mpsc::RecvTimeoutError::Timeout) if !left.is_zero() && !done.load(Ordering::SeqCst) => continue,
            other => break other,
        }
    };
    // Ended by itself: give it a moment to exit, then reap it either way.
    // Otherwise ask it to stop (SIGTERM lets pw-record flush what it still
    // buffers), keep reading until its output ends, and force it after a
    // bounded grace period.
    let status = if ended == Ok(false) {
        let status = wait_bounded(&mut child, GRACE);
        if status.is_none() {
            let _ = child.kill();
        }
        status
    } else {
        terminate(&child);
        if ended.is_err() {
            let _ = rx.recv_timeout(GRACE); // the reader sees the end of output
        }
        if wait_bounded(&mut child, GRACE).is_none() {
            let _ = child.kill(); // closes the microphone
        }
        None
    };
    let _ = child.wait();
    let mut pcm = reader.join().map_err(|_| "microphone: reader failed")?;
    if let Some(status) = status.filter(|s| !s.success()) {
        let mut why = String::new();
        if let Some(mut err) = child.stderr.take() {
            let _ = err.read_to_string(&mut why);
        }
        let why = why.lines().next().unwrap_or("no reason given").trim().to_string();
        return Err(format!("microphone: the recorder stopped ({status}): {why}"));
    }
    pcm.truncate(pcm.len() & !1); // whole samples only
    if pcm.is_empty() {
        return Err("microphone: no audio came in (is a microphone connected?)".into());
    }
    Ok(pcm)
}

/// How long a recorder may take to exit once asked.
const GRACE: Duration = Duration::from_millis(500);

/// Its exit status if it exits within `limit`.
fn wait_bounded(child: &mut std::process::Child, limit: Duration) -> Option<std::process::ExitStatus> {
    let until = Instant::now() + limit;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return Some(status),
            Ok(None) if Instant::now() < until => std::thread::sleep(Duration::from_millis(10)),
            _ => return None,
        }
    }
}

/// SIGTERM: a recorder that is asked to stop flushes its buffered samples.
fn terminate(child: &std::process::Child) {
    #[cfg(unix)]
    if let Ok(pid) = i32::try_from(child.id()) {
        // SAFETY: plain kill(2) on our own child's pid, which we have not reaped.
        unsafe {
            libc::kill(pid, libc::SIGTERM);
        }
    }
    #[cfg(not(unix))]
    let _ = child;
}

/// A flag set when a line (Enter) arrives on stdin. The reading thread is
/// left behind, blocked, if no line ever comes; the process exit ends it.
pub fn enter_pressed() -> Arc<AtomicBool> {
    let flag = Arc::new(AtomicBool::new(false));
    let set = flag.clone();
    std::thread::spawn(move || {
        let mut line = String::new();
        if std::io::stdin().read_line(&mut line).is_ok_and(|n| n > 0) {
            set.store(true, Ordering::SeqCst);
        }
    });
    flag
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sh(script: &str) -> Command {
        let mut c = Command::new("sh");
        c.args(["-c", script]);
        c
    }

    #[test]
    fn the_command_asks_for_what_the_brain_takes() {
        let c = pw_record();
        let args: Vec<_> = c.get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(c.get_program(), "pw-record");
        assert_eq!(
            args,
            ["--raw", "--rate", "24000", "--channels", "1", "--format", "s16", "-"]
        );
    }

    #[test]
    fn records_for_the_length_then_stops_the_source() {
        // A source that never ends by itself: stopped at the length.
        let start = Instant::now();
        let pcm = record(sh("head -c 9601 /dev/zero; exec sleep 30"), Duration::from_millis(300)).unwrap();
        assert!(start.elapsed() < Duration::from_secs(5), "stopped, not waited for");
        assert_eq!(pcm.len(), 9600, "whole samples only");
    }

    #[test]
    fn asking_it_to_stop_keeps_what_it_flushes_on_the_way_out() {
        // A recorder that writes its last buffer only when told to stop.
        let done = AtomicBool::new(true);
        let pcm = record_until(
            sh("trap 'head -c 4800 /dev/zero; exit 0' TERM; head -c 4800 /dev/zero; while :; do sleep 0.05; done"),
            Duration::from_secs(20),
            &done,
        )
        .unwrap();
        assert_eq!(pcm.len(), 9600, "the flushed tail is kept");
    }

    #[test]
    fn a_recorder_that_closes_its_output_but_lingers_is_not_waited_for() {
        let start = Instant::now();
        let pcm = record(
            sh("head -c 4800 /dev/zero; exec 1>&-; sleep 5"),
            Duration::from_millis(150),
        )
        .unwrap();
        assert_eq!(pcm.len(), 4800);
        assert!(start.elapsed() < Duration::from_secs(2), "{:?}", start.elapsed());
    }

    #[test]
    fn stops_early_when_told() {
        let done = Arc::new(AtomicBool::new(false));
        let set = done.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(200));
            set.store(true, Ordering::SeqCst);
        });
        let start = Instant::now();
        let pcm = record_until(
            sh("head -c 4800 /dev/zero; exec sleep 30"),
            Duration::from_secs(20),
            &done,
        )
        .unwrap();
        assert!(
            start.elapsed() < Duration::from_secs(5),
            "stopped at the signal, not the length"
        );
        assert_eq!(pcm.len(), 4800);
    }

    #[test]
    fn a_source_that_fails_or_gives_nothing_is_an_error() {
        let err = record(sh("echo 'no default source' >&2; exit 3"), Duration::from_secs(5)).unwrap_err();
        assert!(err.contains("no default source"), "{err}");
        let err = record(sh("exec sleep 30"), Duration::from_millis(200)).unwrap_err();
        assert!(err.contains("no audio"), "{err}");
        let err = record(Command::new("/nonexistent/pw-record"), Duration::from_millis(10)).unwrap_err();
        assert!(err.contains("could not start"), "{err}");
    }

    #[test]
    fn never_takes_more_than_the_brain_would() {
        let cap = voice::RATE as usize * 2 * voice::MAX_SECONDS as usize;
        let pcm = record(sh("exec cat /dev/zero"), Duration::from_secs(3)).unwrap();
        assert!(pcm.len() <= cap);
    }
}
