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

/// `pw-record` (pipewire-bin) writing raw samples to stdout, from the
/// default source, or the PipeWire node named in `CACHIVACHE_MIC_TARGET`
/// (a test source, or a microphone other than the default).
///
/// Speed: on a pipe pw-record's stdout is block-buffered (4096 bytes, one
/// block per 85 ms at 24 kHz), and its node asks for 100 ms latency. Measured
/// on the ThinkPad, the end of a sound reached us 183 ms late (median). Run
/// unbuffered (`stdbuf -o0`, coreutils; it execs pw-record, so the pid and
/// SIGTERM are pw-record's own) with a 20 ms node latency, it arrives 47 ms
/// late, in 512-byte reads every 10.7 ms.
pub fn pw_record() -> Command {
    pw_record_from(std::env::var("CACHIVACHE_MIC_TARGET").ok().as_deref())
}

/// The node latency pw-record asks for (see [`pw_record`]).
pub const LATENCY: &str = "20ms";

pub fn pw_record_from(target: Option<&str>) -> Command {
    let mut c = Command::new("stdbuf");
    c.args(["-o0", "pw-record", "--latency", LATENCY]);
    if let Some(t) = target.map(str::trim).filter(|t| !t.is_empty()) {
        c.arg("--target").arg(t);
    }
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

/// Hands-free listening: the microphone stays open and each spoken
/// utterance (cut by [`crate::vad`]) arrives on a channel as PCM16 bytes.
/// Audio stays in memory; dropping the listener closes the microphone.
pub struct Listener {
    child: std::process::Child,
    reader: Option<std::thread::JoinHandle<()>>,
    complete: Complete,
    said: Said,
}

/// How many utterances with enough voice to interrupt
/// (`vad::Params::interrupt_voiced_ms`) the detector has closed so far. A
/// request that is still running when this grows was talked over (see
/// `talk::Supersede`).
pub type Said = std::sync::Arc<std::sync::atomic::AtomicU64>;

/// The peek (its serial number and byte length) whose words the brain read
/// as one complete instant command, until the reader takes it at its next
/// read (every 20 ms). The detector then decides: only that very peek, only
/// while nothing was said after it ([`crate::vad::Vad::finish`]).
pub type Complete = std::sync::Arc<std::sync::Mutex<Option<(u64, usize)>>>;

impl Listener {
    /// Utterances come on the returned channel. The channel closes when the
    /// recorder ends (the microphone went away): the caller stops listening.
    pub fn start(
        mut source: Command,
        p: crate::vad::Params,
    ) -> Result<(Listener, mpsc::Receiver<(crate::vad::Heard, Instant)>), String> {
        let mut child = source
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("microphone: could not start {:?}: {e}", source.get_program()))?;
        let mut out = child.stdout.take().ok_or("microphone: no output")?;
        let (tx, rx) = mpsc::channel();
        let complete = Complete::default();
        let told = complete.clone();
        let said = Said::default();
        let counted = said.clone();
        let reader = std::thread::spawn(move || {
            let mut vad = crate::vad::Vad::new(p);
            let mut buf = [0u8; crate::vad::FRAME_BYTES];
            loop {
                match out.read(&mut buf) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => {
                        // The audio first: speech that resumed in this very
                        // read is heard before any answer about the peek.
                        let heard = vad.feed_heard(&buf[..n]);
                        if let Some((id, peeked)) = told.lock().ok().and_then(|mut t| t.take()) {
                            vad.finish(id, peeked);
                        }
                        for h in heard {
                            if let crate::vad::Heard::Utterance(u, _) = &h {
                                // One line per utterance, no content: the journal's
                                // timestamp marks when the VAD closed it, so the
                                // time from here to the transcript can be measured.
                                eprintln!("heard: {:.2} s of audio", u.len() as f64 / 2.0 / f64::from(voice::RATE));
                                // Only speech long enough to stop a running
                                // request is counted: a short word is still
                                // sent, a short burst of noise stops nothing.
                                if vad.interrupts() {
                                    counted.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                                }
                            }
                            // With the moment it was heard: speech that waits
                            // behind a long request must not act long after.
                            if tx.send((h, Instant::now())).is_err() {
                                return;
                            }
                        }
                    }
                }
            }
        });
        Ok((
            Listener {
                child,
                reader: Some(reader),
                complete,
                said,
            },
            rx,
        ))
    }
}

impl Listener {
    /// Where a peek's thread reports [`Complete`].
    pub fn complete(&self) -> Complete {
        self.complete.clone()
    }

    /// The count of closed utterances, for a running request to watch.
    pub fn said(&self) -> Said {
        self.said.clone()
    }
}

impl Drop for Listener {
    fn drop(&mut self) {
        terminate(&self.child);
        if wait_bounded(&mut self.child, GRACE).is_none() {
            let _ = self.child.kill(); // closes the microphone
        }
        let _ = self.child.wait();
        if let Some(r) = self.reader.take() {
            let _ = r.join();
        }
    }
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
        let c = pw_record_from(Some("cv_test.monitor"));
        let args: Vec<_> = c.get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        assert_eq!(
            &args[..6],
            ["-o0", "pw-record", "--latency", "20ms", "--target", "cv_test.monitor"]
        );
        let c = pw_record_from(Some(" "));
        assert_eq!(c.get_args().count(), 12);
        let c = pw_record_from(None);
        let args: Vec<_> = c.get_args().map(|a| a.to_string_lossy().into_owned()).collect();
        // Unbuffered, low latency: the end of speech reaches the VAD ~140 ms sooner.
        assert_eq!(c.get_program(), "stdbuf");
        assert_eq!(
            args,
            [
                "-o0",
                "pw-record",
                "--latency",
                "20ms",
                "--raw",
                "--rate",
                "24000",
                "--channels",
                "1",
                "--format",
                "s16",
                "-"
            ]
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

    #[test]
    fn a_listener_hands_over_each_utterance_and_closes_the_mic_when_dropped() {
        let rate = voice::RATE as usize;
        let mut samples = vec![0i16; rate / 2];
        samples.extend((0..rate).map(|i| ((i as f32 * 0.05).sin() * 8000.0) as i16));
        samples.extend(vec![0i16; rate]);
        let path = std::env::temp_dir().join(format!("listen-{}.pcm", std::process::id()));
        std::fs::write(&path, voice::to_bytes(&samples)).unwrap();
        let (l, rx) = Listener::start(
            sh(&format!("cat '{}'; exec sleep 30", path.display())),
            crate::vad::Params::default(),
        )
        .unwrap();
        let (crate::vad::Heard::Peek(peek, _), _) = rx.recv_timeout(Duration::from_secs(5)).expect("a peek") else {
            panic!("the hangover's peek comes first");
        };
        let (crate::vad::Heard::Utterance(u, peeked), _) =
            rx.recv_timeout(Duration::from_secs(5)).expect("one utterance")
        else {
            panic!("then the utterance");
        };
        assert!(u.len() / 2 >= rate, "the whole second of speech");
        assert_eq!(peeked, Some(peek.len()));
        let start = Instant::now();
        drop(l);
        assert!(start.elapsed() < Duration::from_secs(3), "the recorder was stopped");
        assert!(rx.recv_timeout(Duration::from_millis(100)).is_err());
        let _ = std::fs::remove_file(path);
    }
}
