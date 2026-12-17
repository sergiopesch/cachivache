//! `--push-to-talk`: stay running, hold the talk shortcut (Super+T unless the
//! user picked other keys), speak, let go. Each request then runs like
//! `--listen`, with the stop shortcut (Super+Escape) live throughout.
//!
//! A tap of the talk keys (press and release in under half a second) turns
//! on hands-free listening instead: the microphone stays open, each
//! utterance is cut by a voice-activity detector and sent as a request, and
//! speech that is not a request is ignored quietly. The next tap of the talk
//! keys, or the stop shortcut, turns it off.
//!
//! One GlobalShortcuts session serves every request, so GNOME asks about
//! the keys once. The microphone is open only while the key is held or
//! hands-free listening is on (GNOME shows its indicator), and the audio
//! stays in memory.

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
    /// The shortcuts are gone: no way to stop, so take no more requests.
    Quit,
}

/// Which talk-key presses start a request while idle. A key still held
/// after a recording ended (cap reached, or sent by pressing again) keeps
/// sending key-repeat presses: those never reopen the mic. A press counts
/// again after the release, or after a pause no key repeat has (so a
/// release the compositor missed does not lock the key out).
#[derive(Debug)]
pub struct Gate {
    held: bool,
    last_down: Instant,
}

impl Gate {
    pub fn new(now: Instant) -> Self {
        Gate {
            held: false,
            last_down: now,
        }
    }

    pub fn step(&mut self, s: &Signal, now: Instant) -> Idle {
        match s {
            Signal::Lost => Idle::Quit,
            Signal::TalkUp => {
                self.held = false;
                Idle::Ignore
            }
            Signal::TalkDown => {
                let gap = now.saturating_duration_since(self.last_down);
                self.last_down = now;
                if self.held && gap < PRESS_AGAIN_GAP {
                    return Idle::Ignore;
                }
                self.held = false;
                Idle::Talk
            }
            _ => Idle::Ignore,
        }
    }

    /// After a recording: is the talk key still down?
    pub fn after(&mut self, end: &Hold, now: Instant) {
        // Only a release says the key is up; after a Stop, the cap or a
        // second press it may still be held and repeating.
        self.held = !matches!(end, Hold::Released);
        self.last_down = now;
    }
}

/// How a held talk key ended. Only `Released` sends anything.
#[derive(Debug, PartialEq)]
pub enum Hold {
    /// The key came up: send what was said.
    Released,
    /// The talk keys were pressed again (the release may have been missed):
    /// send, and treat the key as still down.
    PressedAgain,
    /// The stop shortcut: discard.
    Stopped,
    /// No release within the cap (a lost key-up looks like this): discard.
    TooLong,
    /// The shortcut session ended or a binding was revoked: discard and quit.
    Lost,
}

/// A second press of the talk keys also ends the recording, for when the
/// compositor misses the release (letting go of Super before T can do
/// that). Presses closer together than this are key repeat, not a press.
pub const PRESS_AGAIN_GAP: Duration = Duration::from_millis(600);

/// Wait on `rx` until the talk key comes up or is pressed again (or Stop,
/// the cap, or the shortcuts go away), then set `done` so the recorder stops.
pub fn hold(rx: &Receiver<Signal>, done: &AtomicBool, cap: Duration) -> Hold {
    let until = Instant::now() + cap;
    let mut last_down = Instant::now();
    let end = loop {
        let left = until.saturating_duration_since(Instant::now());
        if left.is_zero() {
            break Hold::TooLong;
        }
        match rx.recv_timeout(left) {
            Ok(Signal::TalkUp) => break Hold::Released,
            Ok(Signal::TalkDown) => {
                let gap = last_down.elapsed();
                last_down = Instant::now();
                if gap >= PRESS_AGAIN_GAP {
                    break Hold::PressedAgain;
                }
            }
            Ok(Signal::Stop) => break Hold::Stopped,
            Ok(Signal::Lost) | Err(RecvTimeoutError::Disconnected) => break Hold::Lost,
            Ok(Signal::User(_)) => {}
            Err(RecvTimeoutError::Timeout) => break Hold::TooLong,
        }
    };
    done.store(true, Ordering::SeqCst);
    end
}

/// The running task's user events: Stop and a lost shortcut session both
/// stop it now; a lost one is also latched in `lost` so no new request starts.
pub fn task_events(rx: &Receiver<Signal>, lost: &AtomicBool, t: f64) -> Vec<freefall_client_core::safety::UserEvent> {
    use std::sync::mpsc::TryRecvError;
    loop {
        match rx.try_recv() {
            Ok(Signal::Lost) | Err(TryRecvError::Disconnected) => {
                lost.store(true, Ordering::SeqCst);
                return crate::monitor::stop_events(t).to_vec();
            }
            Ok(Signal::Stop) => return crate::monitor::stop_events(t).to_vec(),
            Ok(_) => {}
            Err(TryRecvError::Empty) => return Vec::new(),
        }
    }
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
    use std::sync::{Arc, Mutex};

    use freefall_client_core::voice;

    /// Shorter than this is a slip of the finger, not a request.
    const MIN_SPEECH: Duration = Duration::from_millis(300);
    /// A press and release quicker than this is a tap: hands-free listening.
    const TAP: Duration = Duration::from_millis(500);

    if a.fake || a.text.is_some() || a.wav.is_some() || a.listen.is_some() {
        return Err("--push-to-talk takes no request of its own (no --text, --wav, --listen or --fake)".into());
    }
    let _instance = crate::instance::claim()?;
    let (tx, shortcuts) = std::sync::mpsc::channel();
    // Every stop reaches the standby session (#239) the moment GNOME sends
    // it, even while this loop is busy (joining the recorder, waiting for
    // the screen chooser): it is counted here, before it is queued.
    let stops = crate::standby::Stops::default();
    let rx = crate::standby::forward(shortcuts, stops.clone());
    let (stop_keys, talk_keys) = crate::portal_dbus::start_shortcuts(tx, true)
        .map_err(|e| format!("push to talk needs GNOME's global shortcuts: {e}"))?;
    // GNOME describes triggers as "Press <Super>t"; the prompts say the verb.
    let keys = |k: &str| k.strip_prefix("Press ").unwrap_or(k).to_string();
    let talk_keys = keys(&talk_keys.unwrap_or_default());
    let stop_keys = keys(&stop_keys);
    let rx = Arc::new(Mutex::new(rx));
    // Between requests a capture-free standby session keeps card Undo
    // working (#239).
    let quit = Arc::new(AtomicBool::new(false));
    let _quit_standby = crate::standby::QuitOnDrop(quit.clone());
    let _standby = crate::standby::spawn(
        a.brain.clone(),
        a.mode,
        a.private.is_some(),
        freefall_client_core::transport::launch_token_from_env(),
        stops.clone(),
        quit,
    );
    // Said before any request: with a saved restore token GNOME may share
    // the screen again with no picker.
    eprintln!("{}", crate::disclosure(&a));
    eprintln!("Ready. Hold {talk_keys}, say your request, let go. {stop_keys} stops everything. Ctrl+C quits.");
    eprintln!("Or tap {talk_keys} once to talk hands-free.");
    let mut gate = Gate::new(Instant::now());
    // The answer notification on screen, closed when the next request starts.
    let mut shown: Option<u32> = None;
    // CACHIVACHE_LISTEN_ON_START=1: start hands-free at once, as if tapped.
    if std::env::var("CACHIVACHE_LISTEN_ON_START").is_ok_and(|v| v == "1") {
        hands_free(&a, &rx, &mut gate, &mut shown, &talk_keys)?;
        eprintln!("Ready. Hold {talk_keys} to talk again.");
    }
    loop {
        let signal = rx.lock().map_err(|_| "shortcut channel")?.recv();
        let Ok(signal) = signal else {
            return Err(LOST.into());
        };
        match gate.step(&signal, Instant::now()) {
            Idle::Talk => {}
            Idle::Ignore => continue,
            Idle::Quit => return Err(LOST.into()),
        }
        if let Some(id) = shown.take() {
            crate::notify::close(id);
        }
        eprintln!("Listening… let go (or press {talk_keys} again) to send.");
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
        let end = hold(&guard, &done, Duration::from_secs(u64::from(voice::MAX_SECONDS)));
        let held = started.elapsed();
        gate.after(&end, Instant::now());
        drop(guard);
        let pcm = recorder.join().map_err(|_| "microphone thread failed")?;
        match end {
            Hold::Released | Hold::PressedAgain => {}
            Hold::Stopped => {
                eprintln!("Stopped. Nothing was sent.");
                continue;
            }
            Hold::TooLong => {
                eprintln!(
                    "✗ the talk key was not let go within {} s, so nothing was sent",
                    voice::MAX_SECONDS
                );
                continue;
            }
            Hold::Lost => return Err(format!("{LOST}; nothing was sent")),
        }
        // The hold itself, not the recorder's shutdown that follows it.
        if end == Hold::Released && held < TAP {
            // A tap (too short to say anything): listen hands-free until
            // the next tap or Stop. What the tap recorded is dropped.
            drop(pcm);
            hands_free(&a, &rx, &mut gate, &mut shown, &talk_keys)?;
            eprintln!("Ready. Hold {talk_keys} to talk again.");
            continue;
        }
        let pcm = match pcm {
            Ok(p) => p,
            Err(e) => {
                eprintln!("✗ {e}");
                continue;
            }
        };
        if held < MIN_SPEECH {
            eprintln!("(too short, hold the key while you speak)");
            continue;
        }
        request(&a, pcm, &rx, &mut shown, false)?;
        eprintln!("Ready. Hold {talk_keys} to talk again.");
    }
}

#[cfg(target_os = "linux")]
const LOST: &str = "the stop or talk shortcut went away (GNOME closed the shortcut session or a binding was removed); start again to rebind";

/// One spoken request, run like `--listen`, with Stop live. `quiet`:
/// hands-free, where speech that was not a request shows nothing.
#[cfg(target_os = "linux")]
fn request(
    a: &Args,
    pcm: Vec<u8>,
    rx: &std::sync::Arc<std::sync::Mutex<Receiver<Signal>>>,
    shown: &mut Option<u32>,
    quiet: bool,
) -> Result<(), String> {
    use std::sync::Arc;

    use freefall_client_core::runner::{self, FAKE_TARGET, RunHooks};

    use crate::monitor;

    let mut req = a.clone();
    req.speech = Some(pcm);
    let real = match crate::real_backends_with(req.mode, req.private.as_deref(), false) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("✗ {e}");
            return Ok(());
        }
    };
    let monitor_rx = rx.clone();
    // A Lost seen while the task runs must also end the ready loop.
    let lost = Arc::new(AtomicBool::new(false));
    let lost_in_task = lost.clone();
    let t0 = Instant::now();
    let hooks = RunHooks {
        target: real.target.unwrap_or(FAKE_TARGET),
        user_events: Box::new(move || {
            let Ok(rx) = monitor_rx.lock() else {
                return monitor::stop_events(t0.elapsed().as_secs_f64()).to_vec();
            };
            task_events(&rx, &lost_in_task, t0.elapsed().as_secs_f64())
        }),
    };
    let mut printed = Vec::new();
    let result = runner::run_with_launcher(
        crate::CLIENT_NAME,
        &req,
        real.backends,
        hooks,
        Box::new(crate::apps::GioLauncher::default()),
        |line| {
            println!("{line}");
            printed.push(line);
        },
    );
    // Answers (a question looked up on the web) and search failures show
    // as a desktop notification: nothing is spoken back.
    let mut popup = crate::notify::from_output(&printed);
    match &result {
        Ok(()) => eprintln!("✓ done ({:.1} s)", t0.elapsed().as_secs_f64()),
        Err(e) => {
            eprintln!("✗ {e}");
            let unclear = e.starts_with("I heard more than one thing") || e.starts_with("I couldn't tell what to do");
            // Hands-free hears everything said in the room: speech that
            // was not a request is ignored quietly, never a popup.
            if e.starts_with("Web search failed") || (unclear && !quiet) {
                popup = Some(("Cachivache".into(), e.clone()));
            }
        }
    }
    if let Some((title, body)) = popup {
        match crate::notify::show(&title, &body) {
            Ok(id) => *shown = Some(id),
            Err(e) => eprintln!("(could not show the answer as a notification: {e})"),
        }
    }
    if lost.load(Ordering::SeqCst) {
        return Err(LOST.into());
    }
    Ok(())
}

/// Hands-free: after a tap of the talk keys the microphone stays open and
/// every utterance is sent as a request, until the talk keys are pressed
/// again, Stop, or the microphone goes away. The audio stays in memory.
#[cfg(target_os = "linux")]
fn hands_free(
    a: &Args,
    rx: &std::sync::Arc<std::sync::Mutex<Receiver<Signal>>>,
    gate: &mut Gate,
    shown: &mut Option<u32>,
    talk_keys: &str,
) -> Result<(), String> {
    let (listener, heard) = match crate::mic::Listener::start(crate::mic::pw_record(), crate::vad::Params::default()) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("✗ {e}");
            return Ok(());
        }
    };
    let listening = || eprintln!("Listening… hands-free, just speak. Press {talk_keys} again to stop listening.");
    listening();
    let end = loop {
        let signal = rx
            .lock()
            .map_err(|_| "shortcut channel")?
            .recv_timeout(Duration::from_millis(40));
        match signal {
            Ok(s @ (Signal::TalkDown | Signal::TalkUp)) => {
                if gate.step(&s, Instant::now()) == Idle::Talk {
                    // The press that turned it off may repeat: wait for its release.
                    gate.after(&Hold::PressedAgain, Instant::now());
                    break "Stopped listening.";
                }
            }
            Ok(Signal::Stop) => break "Stopped listening.",
            Ok(Signal::Lost) | Err(RecvTimeoutError::Disconnected) => return Err(LOST.into()),
            Ok(Signal::User(_)) | Err(RecvTimeoutError::Timeout) => {}
        }
        match heard.try_recv() {
            Ok(pcm) => {
                if let Some(id) = shown.take() {
                    crate::notify::close(id);
                }
                request(a, pcm, rx, shown, true)?;
                listening();
            }
            Err(std::sync::mpsc::TryRecvError::Empty) => {}
            Err(std::sync::mpsc::TryRecvError::Disconnected) => break "✗ the microphone stopped; stopped listening",
        }
    };
    drop(listener);
    eprintln!("{end}");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_talk_key_starts_a_request_and_losing_the_shortcuts_quits() {
        let t0 = Instant::now();
        let mut g = Gate::new(t0);
        assert_eq!(g.step(&Signal::TalkDown, t0), Idle::Talk);
        assert_eq!(g.step(&Signal::TalkUp, t0), Idle::Ignore);
        assert_eq!(g.step(&Signal::Stop, t0), Idle::Ignore);
        assert_eq!(g.step(&Signal::Lost, t0), Idle::Quit);
    }

    #[test]
    fn a_key_still_held_after_the_cap_does_not_reopen_the_mic() {
        let t0 = Instant::now();
        let ms = |n| t0 + Duration::from_millis(n);
        let mut g = Gate::new(t0);
        g.after(&Hold::TooLong, ms(0));
        // Key repeat while still held: ignored, however long it goes on.
        for i in 1..100 {
            assert_eq!(g.step(&Signal::TalkDown, ms(i * 33)), Idle::Ignore);
        }
        // Released, then pressed: a new request.
        assert_eq!(g.step(&Signal::TalkUp, ms(3400)), Idle::Ignore);
        assert_eq!(g.step(&Signal::TalkDown, ms(3500)), Idle::Talk);

        // Sent by pressing again; the release was missed; a later fresh press works.
        let mut g = Gate::new(t0);
        g.after(&Hold::PressedAgain, ms(0));
        assert_eq!(g.step(&Signal::TalkDown, ms(30)), Idle::Ignore);
        assert_eq!(g.step(&Signal::TalkDown, ms(2000)), Idle::Talk);

        // Stop while the key is held: repeats stay ignored until a release.
        let mut g = Gate::new(t0);
        assert_eq!(g.step(&Signal::TalkDown, ms(0)), Idle::Talk);
        g.after(&Hold::Stopped, ms(500));
        assert_eq!(g.step(&Signal::TalkDown, ms(530)), Idle::Ignore);
        assert_eq!(g.step(&Signal::TalkDown, ms(563)), Idle::Ignore);
        assert_eq!(g.step(&Signal::TalkUp, ms(900)), Idle::Ignore);
        assert_eq!(g.step(&Signal::TalkDown, ms(1200)), Idle::Talk);

        // After a normal release the next press starts at once.
        let mut g = Gate::new(t0);
        g.after(&Hold::Released, ms(0));
        assert_eq!(g.step(&Signal::TalkDown, ms(50)), Idle::Talk);
    }

    #[test]
    fn losing_the_shortcuts_mid_task_stops_it_and_is_remembered() {
        let (tx, rx) = std::sync::mpsc::channel();
        let lost = AtomicBool::new(false);
        assert!(task_events(&rx, &lost, 1.0).is_empty());
        tx.send(Signal::Stop).unwrap();
        assert_eq!(task_events(&rx, &lost, 1.0).len(), 2);
        assert!(!lost.load(Ordering::SeqCst), "a Stop only stops the task");
        tx.send(Signal::TalkDown).unwrap();
        tx.send(Signal::Lost).unwrap();
        assert_eq!(task_events(&rx, &lost, 1.0).len(), 2);
        assert!(lost.load(Ordering::SeqCst), "a Lost ends the ready loop too");
    }

    #[test]
    fn pressing_the_talk_keys_again_sends_but_key_repeat_does_not() {
        let (tx, rx) = std::sync::mpsc::channel();
        // Key repeat right after the press is not a second press.
        let t = std::thread::spawn(move || {
            for _ in 0..5 {
                tx.send(Signal::TalkDown).unwrap();
                std::thread::sleep(Duration::from_millis(30));
            }
            std::thread::sleep(PRESS_AGAIN_GAP + Duration::from_millis(100));
            tx.send(Signal::TalkDown).unwrap();
            tx
        });
        let done = AtomicBool::new(false);
        let start = Instant::now();
        assert_eq!(hold(&rx, &done, Duration::from_secs(5)), Hold::PressedAgain);
        assert!(start.elapsed() >= PRESS_AGAIN_GAP, "repeat did not end it early");
        drop(t.join().unwrap());
    }

    #[test]
    fn only_letting_go_sends_anything() {
        let (tx, rx) = std::sync::mpsc::channel();
        let done = AtomicBool::new(false);
        tx.send(Signal::TalkUp).unwrap();
        assert_eq!(hold(&rx, &done, Duration::from_secs(5)), Hold::Released);
        assert!(done.load(Ordering::SeqCst));

        let done = AtomicBool::new(false);
        tx.send(Signal::Stop).unwrap();
        assert_eq!(hold(&rx, &done, Duration::from_secs(5)), Hold::Stopped);
        assert!(done.load(Ordering::SeqCst));

        // A key-up that never arrives hits the cap, and the cap discards.
        let done = AtomicBool::new(false);
        let start = Instant::now();
        assert_eq!(hold(&rx, &done, Duration::from_millis(100)), Hold::TooLong);
        assert!(done.load(Ordering::SeqCst));
        assert!(start.elapsed() < Duration::from_secs(2));

        // A revoked binding or closed session (synthetic portal event).
        tx.send(Signal::Lost).unwrap();
        let done = AtomicBool::new(false);
        assert_eq!(hold(&rx, &done, Duration::from_secs(5)), Hold::Lost);

        // A lost shortcut channel counts the same.
        drop(tx);
        let done = AtomicBool::new(false);
        assert_eq!(hold(&rx, &done, Duration::from_secs(5)), Hold::Lost);
        assert!(done.load(Ordering::SeqCst));
    }

    #[test]
    fn a_tap_turns_hands_free_on_and_the_next_press_turns_it_off_once() {
        let t0 = Instant::now();
        let ms = |n| t0 + Duration::from_millis(n);
        let mut g = Gate::new(t0);
        assert_eq!(g.step(&Signal::TalkDown, ms(0)), Idle::Talk);
        g.after(&Hold::Released, ms(150)); // the tap
        // Listening: the next press turns it off...
        assert_eq!(g.step(&Signal::TalkDown, ms(5000)), Idle::Talk);
        g.after(&Hold::PressedAgain, ms(5000));
        // ...and its key repeat never turns it back on.
        for i in 1..20 {
            assert_eq!(g.step(&Signal::TalkDown, ms(5000 + i * 33)), Idle::Ignore);
        }
        assert_eq!(g.step(&Signal::TalkUp, ms(5800)), Idle::Ignore);
        assert_eq!(g.step(&Signal::TalkDown, ms(9000)), Idle::Talk);
    }
}
