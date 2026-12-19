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

/// What the shortcuts said while a request ran, kept after it ends.
#[derive(Default)]
pub struct Latch {
    /// The shortcut session went away: no new request may start.
    pub lost: AtomicBool,
    /// Stop was pressed: the task stops now and hands-free ends too.
    pub stopped: AtomicBool,
    /// Hands-free only: the talk keys were pressed again (the off tap). The
    /// request finishes; listening ends after it.
    pub off: AtomicBool,
    /// Hands-free only: he spoke again while this request was still running
    /// after [`SUPERSEDE_AFTER`]. The request was stopped so the new words run
    /// now; listening goes on.
    pub superseded: AtomicBool,
}

/// How long a request runs before new speech stops it. Instant requests
/// (music, volume, opens) end well within it, so a second request said
/// right after one waits its turn as before.
pub const SUPERSEDE_AFTER: Duration = Duration::from_secs(2);

/// Sergio's test, 19 Dec 12:28Z: seven requests said while a slow one ran
/// (10 to 35 s) waited past [`STALE`] and were dropped. Now new speech stops
/// a request that has run [`SUPERSEDE_AFTER`] or longer: the newest words win.
/// `said` counts the utterances heard; `at_start` is its value when the
/// request started (anything already queued then was counted before it).
pub struct Supersede {
    pub said: crate::mic::Said,
    pub at_start: u64,
}

impl Supersede {
    pub fn new(said: crate::mic::Said) -> Self {
        let at_start = said.load(Ordering::SeqCst);
        Supersede { said, at_start }
    }

    /// True once, when he has spoken since the start and the request has
    /// run long enough: the caller sends a Stop for this request only.
    pub fn due(&self, latch: &Latch, running: Duration) -> bool {
        running >= SUPERSEDE_AFTER
            && self.said.load(Ordering::SeqCst) > self.at_start
            && !latch.superseded.swap(true, Ordering::SeqCst)
    }
}

impl Latch {
    /// Hands-free must end: Stop, the off tap or a lost session.
    pub fn ends_listening(&self) -> bool {
        self.lost.load(Ordering::SeqCst) || self.stopped.load(Ordering::SeqCst) || self.off.load(Ordering::SeqCst)
    }
}

/// The running task's user events: Stop and a lost shortcut session both
/// stop it now, and each is latched in `latch` so the caller sees it after
/// the task (a lost one means no new request starts). With `hands_free`, a
/// press of the talk keys is latched as the off tap.
pub fn task_events(
    rx: &Receiver<Signal>,
    latch: &Latch,
    hands_free: bool,
    t: f64,
) -> Vec<freefall_client_core::safety::UserEvent> {
    use std::sync::mpsc::TryRecvError;
    loop {
        match rx.try_recv() {
            Ok(Signal::Lost) | Err(TryRecvError::Disconnected) => {
                latch.lost.store(true, Ordering::SeqCst);
                return crate::monitor::stop_events(t).to_vec();
            }
            Ok(Signal::Stop) => {
                latch.stopped.store(true, Ordering::SeqCst);
                return crate::monitor::stop_events(t).to_vec();
            }
            Ok(Signal::TalkDown) if hands_free => latch.off.store(true, Ordering::SeqCst),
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

/// Start Spotify minimised while the client gets ready (Sergio, 17 Dec:
/// yes to keeping it open and hidden), on its own thread so "Ready" never
/// waits for it. A failure is one log line; the first play then starts the
/// app as before.
#[cfg(target_os = "linux")]
fn warm_music(mode: freefall_client_core::protocol::Mode, private: bool, stops: &crate::standby::Stops) {
    use freefall_client_core::backend::Launcher;
    use freefall_client_core::protocol::Mode;

    let setting = std::env::var("CACHIVACHE_WARM_MUSIC").ok();
    // A Private client acts inside one app only (media lines are refused
    // there): it starts no other app either.
    if !crate::media::warms(
        matches!(mode, Mode::Background | Mode::Drive) && !private,
        setting.as_deref(),
    ) {
        return;
    }
    // From here on: a Stop means no launch, and ends the window watch.
    let stopped = stops.since();
    std::thread::spawn(move || {
        let started = crate::media::Mpris::session().and_then(|player| {
            crate::media::warm(
                &player,
                &stopped,
                || crate::hide::try_spawn("spotify", stopped.clone()),
                || {
                    crate::apps::GioLauncher::default()
                        .open("Spotify", freefall_client_core::backend::OpenScope::AppOnly)
                        .map(|_| ())
                },
            )
        });
        // Quiet on success: the desktop app reads this stream for status.
        if let Err(e) = started {
            eprintln!("! {e}");
        }
    });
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
    warm_music(a.mode, a.private.is_some(), &stops);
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
        hands_free(&a, &rx, &mut gate, &mut shown, &talk_keys, &stops)?;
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
            hands_free(&a, &rx, &mut gate, &mut shown, &talk_keys, &stops)?;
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
        request(&a, pcm, None, &rx, &mut shown, false, None)?;
        eprintln!("Ready. Hold {talk_keys} to talk again.");
    }
}

const LOST: &str = "the stop or talk shortcut went away (GNOME closed the shortcut session or a binding was removed); start again to rebind";

/// One spoken request, run like `--listen`, with Stop live. `hands_free`:
/// speech that was not a request shows nothing, and a press of the talk
/// keys is latched as the off tap. Returns what the shortcuts said meanwhile.
#[cfg(target_os = "linux")]
fn request(
    a: &Args,
    pcm: Vec<u8>,
    peeked: Option<usize>,
    rx: &std::sync::Arc<std::sync::Mutex<Receiver<Signal>>>,
    shown: &mut Option<u32>,
    hands_free: bool,
    talked_over: Option<Supersede>,
) -> Result<std::sync::Arc<Latch>, String> {
    use std::sync::Arc;

    use freefall_client_core::runner::{self, FAKE_TARGET, RunHooks};

    use crate::monitor;

    let mut req = a.clone();
    req.speech = Some(pcm);
    req.peeked = peeked;
    req.hands_free = hands_free;
    let real = match crate::real_backends_with(req.mode, req.private.as_deref(), false) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("✗ {e}");
            return Ok(Arc::default());
        }
    };
    let monitor_rx = rx.clone();
    // A Lost seen while the task runs must also end the ready loop.
    let latch = Arc::new(Latch::default());
    let in_task = latch.clone();
    let t0 = Instant::now();
    let hooks = RunHooks {
        target: real.target.unwrap_or(FAKE_TARGET),
        user_events: Box::new(move || {
            let Ok(rx) = monitor_rx.lock() else {
                return monitor::stop_events(t0.elapsed().as_secs_f64()).to_vec();
            };
            let mut events = task_events(&rx, &in_task, hands_free, t0.elapsed().as_secs_f64());
            if events.is_empty() && talked_over.as_ref().is_some_and(|s| s.due(&in_task, t0.elapsed())) {
                // No content, only the time: his newer words run next.
                eprintln!(
                    "superseded: new speech after {:.1} s, stopping this request",
                    t0.elapsed().as_secs_f64()
                );
                events = monitor::stop_events(t0.elapsed().as_secs_f64()).to_vec();
            }
            events
        }),
    };
    let ordered = std::env::var("CACHIVACHE_ORDERED_OUTPUT").is_ok_and(|v| v == "1");
    let mut printed = Vec::new();
    let result = runner::run_with_launcher(
        crate::CLIENT_NAME,
        &req,
        real.backends,
        hooks,
        Box::new(crate::apps::GioLauncher::default()),
        |line| {
            if ordered {
                eprintln!("{}", desktop_output(&line));
            } else {
                println!("{line}");
            }
            printed.push(line);
        },
    );
    // Answers (a question looked up on the web) and search failures show
    // as a desktop notification: nothing is spoken back.
    let mut popup = crate::notify::from_output(&printed);
    match &result {
        Ok(()) => eprintln!("✓ done ({:.1} s)", t0.elapsed().as_secs_f64()),
        Err(e) => {
            let unclear = NOT_A_REQUEST.iter().any(|m| e.starts_with(m));
            if unclear && hands_free {
                // Hands-free hears everything said in the room: speech that
                // was not a request is ignored quietly, never an error.
                eprintln!("{IGNORED}");
            } else {
                eprintln!("{}", request_error(e, ordered));
            }
            // A model or search failure is shown hands-free too: the request
            // was heard and nothing happened, so the user has to know.
            let failed = e.starts_with("Web search failed")
                || e.starts_with("The answer model")
                || e.starts_with("Spotify search failed");
            if failed || (unclear && !hands_free) {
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
    if latch.lost.load(Ordering::SeqCst) {
        return Err(LOST.into());
    }
    Ok(latch)
}

// Use the same pipe as Listening and done in the desktop app. Keep a
// transcript or answer on one line so it cannot emit a status of its own.
#[cfg(any(target_os = "linux", test))]
fn desktop_output(line: &str) -> String {
    format!("@cachivache-output {}", line.replace(['\r', '\n'], " "))
}

// A speech error can quote the transcript too. Its continuation lines
// must not become a completion or a tagged request in the desktop reader.
#[cfg(any(target_os = "linux", test))]
fn request_error(e: &str, ordered: bool) -> String {
    let line = format!("✗ {e}");
    if ordered { line.replace(['\r', '\n'], " ") } else { line }
}

/// Printed for hands-free speech that was not a request (the desktop app
/// drops that turn).
#[cfg(target_os = "linux")]
const IGNORED: &str = "(ignored: not a request)";

/// The brain's `unclear` messages for speech that held no request
/// (session.py `_unclear` and `_not_a_request`). Hands-free, both are
/// ignored quietly. Sergio's test, 19 Dec 12:28Z: the second one was not
/// listed here and showed 24 error lines, four of them from a video.
#[cfg(any(target_os = "linux", test))]
const NOT_A_REQUEST: [&str; 2] = ["I heard more than one thing", "That didn't sound like a request"];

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
    stops: &crate::standby::Stops,
) -> Result<(), String> {
    let (listener, heard) = match crate::mic::Listener::start(crate::mic::pw_record(), crate::vad::Params::default()) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("✗ {e}");
            return Ok(());
        }
    };
    let listening = || eprintln!("Listening… hands-free, just speak. Press {talk_keys} again to stop listening.");
    let peek_args = a.clone();
    let peek_stops = stops.clone();
    let complete = listener.complete();
    let peek = move |pcm: Vec<u8>, id: u64, cancel: std::sync::Arc<AtomicBool>| {
        // In the background: the brain starts transcribing during the
        // hangover. A failed peek only costs the usual transcription.
        let a = peek_args.clone();
        let stops = peek_stops.clone();
        let complete = complete.clone();
        std::thread::spawn(move || {
            // Guide and Private listeners are handled in runner::PeekFor.
            // Lookups ahead also need a standby session connected at this
            // moment: it is what carries a Stop pressed while nothing runs
            // to the brain. Not at start-up or while it reconnects.
            let listener =
                freefall_client_core::runner::PeekFor::of(&a, cfg!(target_os = "linux"), stops.reaches_brain());
            // The brain may answer that these words are one complete
            // instant command ("Turn the volume down."): the utterance then
            // closes now, not at the end of its pause, if nothing was said since.
            if let Ok(true) = freefall_client_core::runner::peek(crate::CLIENT_NAME, &a, &pcm, listener, &cancel) {
                // By this peek's own number: a late answer names no other peek.
                if let Ok(mut told) = complete.lock() {
                    *told = Some((id, pcm.len()));
                }
            }
        });
    };
    let said = listener.said();
    let end = listen(rx, &heard, gate, listening, peek, |pcm, peeked| {
        if let Some(id) = shown.take() {
            crate::notify::close(id);
        }
        request(a, pcm, peeked, rx, shown, true, Some(Supersede::new(said.clone())))
    })?;
    drop(heard);
    drop(listener);
    eprintln!("{end}");
    Ok(())
}

/// The cancel flag shared by the peeks not yet retired. Retiring sets it
/// (a peek still connecting then sends nothing) and starts a fresh one for
/// the next utterance; dropping it retires too, so every way out of a
/// listening session (Stop, the talk keys, lost shortcuts, `?`, a panic)
/// cancels its peeks.
struct Peeks(std::sync::Arc<AtomicBool>);

impl Peeks {
    fn new() -> Self {
        Peeks(std::sync::Arc::new(AtomicBool::new(false)))
    }
    fn flag(&self) -> std::sync::Arc<AtomicBool> {
        self.0.clone()
    }
    fn retire(&mut self) {
        self.0.store(true, Ordering::SeqCst);
        self.0 = std::sync::Arc::new(AtomicBool::new(false));
    }
}

impl Drop for Peeks {
    fn drop(&mut self) {
        self.0.store(true, Ordering::SeqCst);
    }
}

/// How often the hands-free loop looks for a finished utterance.
const POLL: Duration = Duration::from_millis(10);

/// How long a finished utterance may wait behind a running request and
/// still be acted on. Past it the words are dropped, never run late.
const STALE: Duration = Duration::from_secs(8);

/// The hands-free loop: each utterance in `heard` runs through `run` until
/// the talk keys are pressed again, Stop, or the microphone goes away. A
/// Stop or off tap seen while a request runs ends listening right after it,
/// and utterances queued meanwhile are never run. Returns the closing line.
/// Peeks (the utterance so far, during the hangover) go to `peek`, unless
/// something newer is already queued behind them, with a cancel flag. The
/// flag is set when the utterance closes, before `run` blocks on its own
/// request (whose handshake can take seconds before it sees a Stop), and
/// when listening ends: a peek sends audio only while its utterance is
/// still being heard. One already sent stays usable by the brain.
pub fn listen(
    rx: &std::sync::Mutex<Receiver<Signal>>,
    heard: &Receiver<(crate::vad::Heard, Instant)>,
    gate: &mut Gate,
    listening: impl Fn(),
    mut peek: impl FnMut(Vec<u8>, u64, std::sync::Arc<AtomicBool>),
    mut run: impl FnMut(Vec<u8>, Option<usize>) -> Result<std::sync::Arc<Latch>, String>,
) -> Result<&'static str, String> {
    use crate::vad::Heard;
    use std::sync::mpsc::TryRecvError;
    const STOPPED: &str = "Stopped listening.";
    let mut peeks = Peeks::new();
    // What was already read from `heard` and waits its turn (after a
    // superseded request), ahead of anything newer on the channel.
    let mut backlog: std::collections::VecDeque<(Heard, Instant)> = std::collections::VecDeque::new();
    listening();
    loop {
        // Short: an utterance waits at most this long before its request
        // starts (it was 40 ms, 20 ms on average added to every request).
        let signal = rx.lock().map_err(|_| "shortcut channel")?.recv_timeout(POLL);
        match signal {
            Ok(s @ (Signal::TalkDown | Signal::TalkUp)) => {
                if gate.step(&s, Instant::now()) == Idle::Talk {
                    // The press that turned it off may repeat: wait for its release.
                    gate.after(&Hold::PressedAgain, Instant::now());
                    return Ok(STOPPED);
                }
            }
            Ok(Signal::Stop) => return Ok(STOPPED),
            Ok(Signal::Lost) | Err(RecvTimeoutError::Disconnected) => return Err(LOST.into()),
            Ok(Signal::User(_)) | Err(RecvTimeoutError::Timeout) => {}
        }
        let mut pull = || backlog.pop_front().map(Ok).unwrap_or_else(|| heard.try_recv());
        let mut next = pull();
        // A peek queued while a request ran is stale once more came after it.
        while matches!(next, Ok((Heard::Peek(..), _))) {
            match pull() {
                Ok(newer) => next = Ok(newer),
                Err(_) => break,
            }
        }
        match next {
            Ok((Heard::Peek(pcm, id), _)) => peek(pcm, id, peeks.flag()),
            Ok((Heard::Utterance(pcm, _), at)) if at.elapsed() > STALE => {
                // Said while an earlier request ran, and that request took
                // long: acting on it now would surprise (music that starts
                // half a minute late, a repeat that turns the volume down
                // twice). No content in the line, only the times.
                peeks.retire();
                eprintln!(
                    "skipped: {:.2} s of audio said {:.1} s ago, while an earlier request ran",
                    pcm.len() as f64 / 2.0 / f64::from(freefall_client_core::voice::RATE),
                    at.elapsed().as_secs_f64()
                );
            }
            Ok((Heard::Utterance(pcm, peeked), _)) => {
                peeks.retire();
                let latch = run(pcm, peeked)?;
                if latch.lost.load(Ordering::SeqCst) {
                    return Err(LOST.into());
                }
                if latch.off.load(Ordering::SeqCst) {
                    gate.after(&Hold::PressedAgain, Instant::now());
                }
                if latch.ends_listening() {
                    return Ok(STOPPED);
                }
                if latch.superseded.load(Ordering::SeqCst) {
                    // Stopped for newer words: of what he said meanwhile only
                    // the newest whole utterance runs (Codex on #827: B then
                    // C, and C is the correction). Peeks after it stay, in
                    // order, with the utterance still being heard.
                    backlog.extend(heard.try_iter());
                    if let Some(last) = backlog.iter().rposition(|(h, _)| matches!(h, Heard::Utterance(..))) {
                        let older = backlog
                            .drain(..last)
                            .filter(|(h, _)| matches!(h, Heard::Utterance(..)))
                            .count();
                        if older > 0 {
                            eprintln!("skipped: {older} older utterance(s), a newer one was said");
                        }
                    }
                }
                listening();
            }
            Err(TryRecvError::Empty) => {}
            Err(TryRecvError::Disconnected) => return Ok("✗ the microphone stopped; stopped listening"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn both_not_a_request_messages_match_the_brain() {
        let brain = include_str!("../../../src/freefall/server/session.py");
        for m in NOT_A_REQUEST {
            assert!(brain.contains(&format!("message = \"{m}")), "{m}");
        }
    }

    #[test]
    fn new_speech_stops_only_a_slow_request_and_only_once() {
        let said = crate::mic::Said::default();
        said.store(3, Ordering::SeqCst); // this request's own utterance and earlier ones
        let s = Supersede::new(said.clone());
        let latch = Latch::default();
        let slow = SUPERSEDE_AFTER + Duration::from_millis(1);
        assert!(!s.due(&latch, slow), "nothing said since it started");
        said.fetch_add(1, Ordering::SeqCst);
        assert!(!s.due(&latch, SUPERSEDE_AFTER / 2), "an instant request finishes first");
        assert!(s.due(&latch, slow));
        assert!(!s.due(&latch, slow), "one Stop per request");
        assert!(latch.superseded.load(Ordering::SeqCst));
        assert!(!latch.ends_listening(), "listening goes on for the new words");
    }

    #[test]
    fn desktop_output_keeps_multiline_speech_inside_one_private_record() {
        assert_eq!(
            desktop_output("heard: a\n✓ done (0.1 s)\rstopped: b"),
            "@cachivache-output heard: a ✓ done (0.1 s) stopped: b"
        );
    }

    #[test]
    fn only_the_desktop_folds_transcripts_quoted_in_speech_errors() {
        let error = "speech: Heard \"one\n✓ done (0.1 s)\r@cachivache-output heard: two\"";
        assert_eq!(
            request_error(error, true),
            "✗ speech: Heard \"one ✓ done (0.1 s) @cachivache-output heard: two\""
        );
        assert_eq!(request_error(error, false), format!("✗ {error}"));
    }

    /// The reviewer's case: a peek whose handshake is held until the
    /// utterance's request has started and a Stop is queued, then released
    /// before the request returns. The brain must see no audio and no marker.
    #[test]
    fn a_peek_released_during_the_request_sends_nothing() {
        use freefall_client_core::protocol::{encode, ev};
        use freefall_client_core::transport::{Incoming, Transport, mem_pair};
        use std::sync::{Arc, Mutex};

        let (tx, rx) = std::sync::mpsc::channel();
        let (htx, heard) = std::sync::mpsc::channel();
        htx.send((crate::vad::Heard::Peek(vec![0u8; 9_600], 1), Instant::now()))
            .unwrap();
        let rx = Mutex::new(rx);
        let mut gate = Gate::new(Instant::now());
        let (release_tx, release_rx) = std::sync::mpsc::channel::<()>();
        let release_rx = Mutex::new(Some(release_rx));
        let peek_thread: Mutex<Option<std::thread::JoinHandle<()>>> = Mutex::new(None);
        let brain_end: Mutex<Option<freefall_client_core::transport::MemTransport>> = Mutex::new(None);
        let mut ran = 0;
        let end = listen(
            &rx,
            &heard,
            &mut gate,
            || {},
            |pcm, _id, cancel| {
                let (transport, brain) = mem_pair();
                *brain_end.lock().unwrap() = Some(brain);
                let release = release_rx.lock().unwrap().take().unwrap();
                *peek_thread.lock().unwrap() = Some(std::thread::spawn(move || {
                    release.recv().unwrap(); // the handshake is held back
                    let _ = freefall_client_core::runner::peek_over(
                        "test",
                        transport,
                        false,
                        &pcm,
                        Default::default(),
                        || cancel.load(Ordering::SeqCst),
                    );
                }));
                // The utterance closes while the peek is still connecting.
                htx.send((
                    crate::vad::Heard::Utterance(vec![0u8; 19_200], Some(9_600)),
                    Instant::now(),
                ))
                .unwrap();
            },
            |_pcm, _peeked| {
                ran += 1;
                tx.send(Signal::Stop).unwrap(); // pressed while this request connects
                let mut brain = brain_end.lock().unwrap().take().unwrap();
                let created = serde_json::json!({"session": "s_1", "brain": "test", "voice_local": true});
                brain
                    .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                    .unwrap();
                release_tx.send(()).unwrap();
                peek_thread.lock().unwrap().take().unwrap().join().unwrap();
                let (mut frames, mut marker) = (0, false);
                while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
                    match m {
                        Incoming::Binary(_) => frames += 1,
                        Incoming::Text(t) if t.contains(ev::INPUT_AUDIO_PEEK) => marker = true,
                        Incoming::Closed => break,
                        _ => {}
                    }
                }
                assert_eq!((frames, marker), (0, false));
                Ok(Arc::new(Latch::default()))
            },
        );
        assert_eq!((end, ran), (Ok("Stopped listening."), 1));
    }

    #[test]
    fn retiring_or_dropping_cancels_outstanding_peeks() {
        let mut p = Peeks::new();
        let first = p.flag();
        p.retire();
        assert!(first.load(Ordering::SeqCst));
        let second = p.flag();
        assert!(!second.load(Ordering::SeqCst)); // the next utterance starts fresh
        let r = std::panic::catch_unwind(move || {
            let _p = p;
            panic!("an error path");
        });
        assert!(r.is_err() && second.load(Ordering::SeqCst));
    }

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
        let latch = Latch::default();
        assert!(task_events(&rx, &latch, false, 1.0).is_empty());
        tx.send(Signal::Stop).unwrap();
        assert_eq!(task_events(&rx, &latch, false, 1.0).len(), 2);
        assert!(!latch.lost.load(Ordering::SeqCst), "a Stop only stops the task");
        assert!(latch.stopped.load(Ordering::SeqCst), "and is remembered");
        tx.send(Signal::TalkDown).unwrap();
        tx.send(Signal::Lost).unwrap();
        assert_eq!(task_events(&rx, &latch, false, 1.0).len(), 2);
        assert!(latch.lost.load(Ordering::SeqCst), "a Lost ends the ready loop too");
        assert!(
            !latch.off.load(Ordering::SeqCst),
            "a press is no off tap outside hands-free"
        );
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

    /// Codex on #827: A runs, B stops it, C (the correction) closes before A
    /// returns. Only C runs next; later utterances keep their order.
    #[test]
    fn after_a_superseded_request_only_the_newest_utterance_runs() {
        use crate::vad::Heard;
        use std::sync::{Arc, Mutex};
        let (tx, rx) = std::sync::mpsc::channel();
        let (htx, heard) = std::sync::mpsc::channel();
        htx.send((Heard::Utterance(vec![b'A'], None), Instant::now())).unwrap();
        let rx = Mutex::new(rx);
        let mut gate = Gate::new(Instant::now());
        let mut ran = Vec::new();
        let mut peeked = Vec::new();
        let end = listen(
            &rx,
            &heard,
            &mut gate,
            || {},
            |pcm, _id, _cancel| peeked.push(pcm[0]),
            |pcm, _peeked| {
                ran.push(pcm[0]);
                let latch = Latch::default();
                match pcm[0] {
                    b'A' => {
                        for (h, _) in [
                            (Heard::Utterance(vec![b'B'], None), 0),
                            (Heard::Utterance(vec![b'C'], None), 0),
                            (Heard::Peek(vec![b'p'], 9), 0),
                        ] {
                            htx.send((h, Instant::now())).unwrap();
                        }
                        latch.superseded.store(true, Ordering::SeqCst);
                    }
                    _ => {
                        // Later utterances keep their order (FIFO) as before.
                        htx.send((Heard::Utterance(vec![b'D'], None), Instant::now())).unwrap();
                        htx.send((Heard::Utterance(vec![b'E'], None), Instant::now())).unwrap();
                        if pcm[0] == b'E' {
                            tx.send(Signal::Stop).unwrap();
                        }
                    }
                }
                Ok(Arc::new(latch))
            },
        );
        assert_eq!(end, Ok("Stopped listening."));
        assert_eq!(&ran[..4], b"ACDE");
        // The peek behind C was overtaken by D: stale, never sent.
        assert!(peeked.is_empty());
    }

    /// The hands-free loop with fake shortcuts and a fake microphone: two
    /// utterances queued, and `during` sent while the first request runs.
    fn hands_free_with(during: Option<Signal>) -> (Result<&'static str, String>, usize, Gate, Instant) {
        use std::sync::{Arc, Mutex};
        let (tx, rx) = std::sync::mpsc::channel();
        let (htx, heard) = std::sync::mpsc::channel();
        htx.send((crate::vad::Heard::Peek(vec![1u8], 1), Instant::now()))
            .unwrap(); // stale: more came after it
        htx.send((crate::vad::Heard::Utterance(vec![1u8], Some(1)), Instant::now()))
            .unwrap();
        htx.send((crate::vad::Heard::Utterance(vec![2u8], None), Instant::now()))
            .unwrap();
        let rx = Mutex::new(rx);
        let t0 = Instant::now();
        let mut gate = Gate::new(t0);
        assert_eq!(gate.step(&Signal::TalkDown, t0), Idle::Talk);
        gate.after(&Hold::Released, t0); // the tap that started listening
        let mut ran = 0;
        let end = listen(
            &rx,
            &heard,
            &mut gate,
            || {},
            |_pcm, _id, _cancel| panic!("a stale peek was sent"),
            |_pcm, _peeked| {
                ran += 1;
                let latch = Latch::default();
                if ran == 1
                    && let Some(s) = &during
                {
                    tx.send(s.clone()).unwrap();
                    // What request() would see through its monitor hook.
                    let mut events = task_events(&rx.lock().unwrap(), &latch, true, 1.0);
                    for _ in 0..3 {
                        tx.send(Signal::TalkDown).unwrap(); // key repeat of the same press
                    }
                    events.extend(task_events(&rx.lock().unwrap(), &latch, true, 1.5));
                    let _ = events;
                }
                if ran == 2 && during.is_none() {
                    tx.send(Signal::Stop).unwrap();
                }
                Ok(Arc::new(latch))
            },
        );
        drop(htx);
        (end, ran, gate, t0)
    }

    #[test]
    fn speech_that_waited_too_long_behind_a_request_is_skipped_not_run_late() {
        use std::sync::{Arc, Mutex};
        let (tx, rx) = std::sync::mpsc::channel();
        let (htx, heard) = std::sync::mpsc::channel();
        let now = Instant::now();
        let Some(old) = now.checked_sub(STALE + Duration::from_secs(1)) else {
            return; // a machine that started seconds ago has no such instant
        };
        htx.send((crate::vad::Heard::Utterance(vec![1u8], None), old)).unwrap();
        htx.send((crate::vad::Heard::Utterance(vec![2u8], None), now)).unwrap();
        let rx = Mutex::new(rx);
        let mut gate = Gate::new(now);
        assert_eq!(gate.step(&Signal::TalkDown, now), Idle::Talk);
        gate.after(&Hold::Released, now);
        let mut ran = Vec::new();
        let end = listen(
            &rx,
            &heard,
            &mut gate,
            || {},
            |_pcm, _id, _cancel| panic!("no peek was queued"),
            |pcm, _peeked| {
                ran.push(pcm);
                tx.send(Signal::Stop).unwrap();
                Ok(Arc::new(Latch::default()))
            },
        );
        drop(htx);
        assert_eq!(end, Ok("Stopped listening."));
        assert_eq!(ran, vec![vec![2u8]], "only the fresh utterance runs");
    }

    /// Timing of the hands-free queue, printed (cargo test -p freefall-linux
    /// --lib hands_free_queue_timing -- --ignored --nocapture): how long an
    /// utterance waits between the microphone closing it and its request
    /// starting, alone and behind a request, and how many are skipped.
    #[test]
    #[ignore = "a measurement, about 25 s"]
    fn hands_free_queue_timing() {
        use std::sync::{Arc, Mutex};
        // (how long the first request runs, utterances said 50 ms apart from its start)
        let case = |busy: Duration, count: u8| -> (Vec<f64>, usize) {
            let (tx, rx) = std::sync::mpsc::channel();
            let (htx, heard) = std::sync::mpsc::channel();
            let rx = Mutex::new(rx);
            let t0 = Instant::now();
            let mut gate = Gate::new(t0);
            assert_eq!(gate.step(&Signal::TalkDown, t0), Idle::Talk);
            gate.after(&Hold::Released, t0);
            let said: Arc<Mutex<Vec<Instant>>> = Arc::default();
            let feeder = {
                let said = said.clone();
                let tx = tx.clone();
                std::thread::spawn(move || {
                    for n in 0..count {
                        said.lock().unwrap().push(Instant::now());
                        htx.send((crate::vad::Heard::Utterance(vec![n], None), Instant::now()))
                            .unwrap();
                        std::thread::sleep(Duration::from_millis(50));
                    }
                    std::thread::sleep(busy + Duration::from_millis(300));
                    tx.send(Signal::Stop).unwrap();
                    htx
                })
            };
            let mut waits = Vec::new();
            let _ = listen(
                &rx,
                &heard,
                &mut gate,
                || {},
                |_pcm, _id, _cancel| {},
                |pcm, _peeked| {
                    let at = said.lock().unwrap()[usize::from(pcm[0])];
                    waits.push(at.elapsed().as_secs_f64() * 1000.0);
                    if pcm[0] == 0 {
                        std::thread::sleep(busy);
                    }
                    Ok(Arc::new(Latch::default()))
                },
            );
            drop(feeder.join().unwrap());
            (waits.clone(), usize::from(count) - waits.len())
        };
        let stats = |mut v: Vec<f64>| {
            v.sort_by(f64::total_cmp);
            (
                (v[(v.len() - 1) / 2] + v[v.len() / 2]) / 2.0,
                v[(v.len() * 95).div_ceil(100) - 1],
                v.len(),
            )
        };
        let (mut alone, mut skipped) = (Vec::new(), 0);
        for _ in 0..40 {
            let (w, s) = case(Duration::ZERO, 1);
            alone.extend(w);
            skipped += s;
        }
        let (m, p, n) = stats(alone);
        println!("alone: wait median {m:.1} ms p95 {p:.1} ms n={n} skipped {skipped}");
        let (mut behind, mut skipped) = (Vec::new(), 0);
        for _ in 0..20 {
            let (w, s) = case(Duration::from_millis(300), 3);
            behind.extend(w.into_iter().skip(1));
            skipped += s;
        }
        let (m, p, n) = stats(behind);
        println!("behind a 300 ms request: wait median {m:.1} ms p95 {p:.1} ms n={n} skipped {skipped}");
        let (w, s) = case(Duration::from_secs(9), 3);
        let late: Vec<String> = w.iter().skip(1).map(|ms| format!("{ms:.0}")).collect();
        println!(
            "behind a 9 s request: ran late at [{}] ms, skipped {s} of 2",
            late.join(", ")
        );
    }

    #[test]
    fn stop_during_a_hands_free_request_ends_listening_and_drops_queued_speech() {
        let (end, ran, _, _) = hands_free_with(Some(Signal::Stop));
        assert_eq!(end, Ok("Stopped listening."));
        assert_eq!(ran, 1, "the second utterance, queued meanwhile, never ran");
    }

    #[test]
    fn the_off_tap_during_a_hands_free_request_ends_listening_once() {
        let (end, ran, mut gate, t0) = hands_free_with(Some(Signal::TalkDown));
        assert_eq!(end, Ok("Stopped listening."));
        assert_eq!(ran, 1, "the second utterance, queued meanwhile, never ran");
        // The off press may keep repeating: it never starts a new request
        // until the key comes up.
        let later = Instant::now();
        assert!(later >= t0);
        assert_eq!(
            gate.step(&Signal::TalkDown, later + Duration::from_millis(30)),
            Idle::Ignore
        );
        assert_eq!(
            gate.step(&Signal::TalkUp, later + Duration::from_millis(60)),
            Idle::Ignore
        );
        assert_eq!(gate.step(&Signal::TalkDown, later + Duration::from_secs(3)), Idle::Talk);
    }

    #[test]
    fn without_a_stop_every_queued_utterance_runs() {
        let (end, ran, _, _) = hands_free_with(None);
        assert_eq!(end, Ok("Stopped listening."));
        assert_eq!(ran, 2);
    }

    #[test]
    fn a_lost_session_during_a_hands_free_request_ends_with_an_error() {
        let (end, ran, _, _) = hands_free_with(Some(Signal::Lost));
        assert!(end.unwrap_err().contains("shortcut"));
        assert_eq!(ran, 1);
    }
}
