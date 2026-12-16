//! `--push-to-talk`: stay running, hold the talk shortcut (Super+T unless the
//! user picked other keys), speak, let go. Each request then runs like
//! `--listen`, with the stop shortcut (Super+Escape) live throughout.
//!
//! One GlobalShortcuts session serves every request, so GNOME asks about
//! the keys once. The microphone is open only while the key is held and the
//! audio stays in memory.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError};
use std::time::{Duration, Instant};

use freefall_client_core::runner::Args;

use crate::monitor::Signal;

/// What to do with the next signal while idle.
#[derive(Debug, PartialEq)]
pub enum Idle {
    Talk,
    Ignore,
}

pub fn idle_step(s: &Signal) -> Idle {
    match s {
        Signal::TalkDown => Idle::Talk,
        _ => Idle::Ignore,
    }
}

/// Wait on `rx` until the talk key comes up (or Stop, or the shortcut
/// thread ends), then set `done`. Returns whether a Stop ended it.
pub fn hold(rx: &Receiver<Signal>, done: &AtomicBool, cap: Duration) -> bool {
    let until = Instant::now() + cap;
    let stopped = loop {
        let left = until.saturating_duration_since(Instant::now());
        if left.is_zero() {
            break false;
        }
        match rx.recv_timeout(left) {
            Ok(Signal::TalkUp) => break false,
            Ok(Signal::Stop) => break true,
            Ok(_) => {}
            Err(RecvTimeoutError::Timeout) => break false,
            Err(RecvTimeoutError::Disconnected) => break true,
        }
    };
    done.store(true, Ordering::SeqCst);
    stopped
}

pub fn push_to_talk(a: Args) -> Result<(), String> {
    #[cfg(target_os = "linux")]
    {
        run(a)
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = a;
        Err("push to talk runs on Linux only".into())
    }
}

#[cfg(target_os = "linux")]
fn run(a: Args) -> Result<(), String> {
    use std::sync::mpsc::TryRecvError;
    use std::sync::{Arc, Mutex};

    use freefall_client_core::runner::{self, FAKE_TARGET, RunHooks};
    use freefall_client_core::voice;

    use crate::monitor;

    /// Shorter than this is a slip of the finger, not a request.
    const MIN_SPEECH: Duration = Duration::from_millis(300);

    if a.fake || a.text.is_some() || a.wav.is_some() || a.listen.is_some() {
        return Err("--push-to-talk takes no request of its own (no --text, --wav, --listen or --fake)".into());
    }
    let (tx, rx) = std::sync::mpsc::channel();
    let (stop_keys, talk_keys) = crate::portal_dbus::start_shortcuts(tx, true)
        .map_err(|e| format!("push to talk needs GNOME's global shortcuts: {e}"))?;
    let talk_keys = talk_keys.unwrap_or_default();
    let rx = Arc::new(Mutex::new(rx));
    eprintln!("Ready. Hold {talk_keys}, say your request, let go. {stop_keys} stops everything. Ctrl+C quits.");
    loop {
        let signal = rx.lock().map_err(|_| "shortcut channel")?.recv();
        let Ok(signal) = signal else {
            return Err("the shortcut session ended".into());
        };
        if idle_step(&signal) != Idle::Talk {
            continue;
        }
        eprintln!("Listening…");
        let done = Arc::new(AtomicBool::new(false));
        let recorder = {
            let done = done.clone();
            std::thread::spawn(move || {
                crate::mic::record_until(
                    crate::mic::pw_record(),
                    Duration::from_secs(u64::from(voice::MAX_SECONDS)),
                    &done,
                )
            })
        };
        let started = Instant::now();
        let guard = rx.lock().map_err(|_| "shortcut channel")?;
        let stopped = hold(&guard, &done, Duration::from_secs(u64::from(voice::MAX_SECONDS)));
        drop(guard);
        let pcm = recorder.join().map_err(|_| "microphone thread failed")?;
        if stopped {
            eprintln!("Stopped. Nothing was sent.");
            continue;
        }
        let pcm = match pcm {
            Ok(p) => p,
            Err(e) => {
                eprintln!("✗ {e}");
                continue;
            }
        };
        if started.elapsed() < MIN_SPEECH {
            eprintln!("(too short, hold the key while you speak)");
            continue;
        }
        let mut req = a.clone();
        req.speech = Some(pcm);
        let real = match crate::real_backends_with(req.mode, req.private.as_deref(), false) {
            Ok(r) => r,
            Err(e) => {
                eprintln!("✗ {e}");
                continue;
            }
        };
        let monitor_rx = rx.clone();
        let t0 = Instant::now();
        let hooks = RunHooks {
            target: real.target.unwrap_or(FAKE_TARGET),
            user_events: Box::new(move || {
                let Ok(rx) = monitor_rx.lock() else {
                    return monitor::stop_events(t0.elapsed().as_secs_f64()).to_vec();
                };
                let mut out = Vec::new();
                loop {
                    match rx.try_recv() {
                        Ok(Signal::Stop) | Err(TryRecvError::Disconnected) => {
                            // A lost shortcut session is no way to stop: stop now.
                            out.extend(monitor::stop_events(t0.elapsed().as_secs_f64()));
                            break;
                        }
                        Ok(_) => {}
                        Err(TryRecvError::Empty) => break,
                    }
                }
                out
            }),
        };
        let result = runner::run_with_launcher(
            crate::CLIENT_NAME,
            &req,
            real.backends,
            hooks,
            Box::new(crate::apps::GioLauncher::default()),
            |line| println!("{line}"),
        );
        match result {
            Ok(()) => eprintln!("✓ done ({:.1} s)", t0.elapsed().as_secs_f64()),
            Err(e) => eprintln!("✗ {e}"),
        }
        eprintln!("Ready. Hold {talk_keys} to talk again.");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_talk_key_starts_a_request() {
        assert_eq!(idle_step(&Signal::TalkDown), Idle::Talk);
        assert_eq!(idle_step(&Signal::TalkUp), Idle::Ignore);
        assert_eq!(idle_step(&Signal::Stop), Idle::Ignore);
    }

    #[test]
    fn letting_go_ends_the_recording_and_stop_cancels_it() {
        let (tx, rx) = std::sync::mpsc::channel();
        let done = AtomicBool::new(false);
        tx.send(Signal::TalkUp).unwrap();
        assert!(!hold(&rx, &done, Duration::from_secs(5)));
        assert!(done.load(Ordering::SeqCst));

        let done = AtomicBool::new(false);
        tx.send(Signal::Stop).unwrap();
        assert!(hold(&rx, &done, Duration::from_secs(5)));
        assert!(done.load(Ordering::SeqCst));

        // The cap ends a key that is never let go.
        let done = AtomicBool::new(false);
        let start = Instant::now();
        assert!(!hold(&rx, &done, Duration::from_millis(100)));
        assert!(start.elapsed() < Duration::from_secs(2));

        // A lost shortcut session counts as a stop.
        drop(tx);
        let done = AtomicBool::new(false);
        assert!(hold(&rx, &done, Duration::from_secs(5)));
    }
}
