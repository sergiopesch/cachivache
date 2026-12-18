//! The command line both client binaries share.
//!
//! ```text
//! freefall-windows --fake [--brain ws://127.0.0.1:8765/v1/session] [--text "..." | --wav FILE | --listen SECONDS]
//!                  [--mode dry-run|background|drive] [--private NAME] [--seconds N]
//! ```
//!
//! Dry-run is the default. `--fake` uses the fake backends (fixture frame,
//! scripted accessibility tree, input recorder): nothing on this machine is
//! captured or touched. Without `--fake` the OS backends are used once they
//! exist. A headless client denies every confirmation. `--wav` sends a
//! recorded request (16-bit PCM WAV) as speech, as push to talk would;
//! `--listen` records one from the microphone (clients that can record set
//! [`Args::speech`] before running).

use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use crate::backend::{Backends, Launcher, NoLauncher};
use crate::fakes;
use crate::privacy::{CaptureScope, TargetBinding};
use crate::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use crate::session::{Client, ClientConfig, UserMonitor};
use crate::transport::{Transport, WsTransport};

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    /// A spoken request: a 16-bit PCM WAV file, sent as push to talk.
    pub wav: Option<String>,
    /// Allow sending speech to a brain whose speech-to-text is not local
    /// (a cloud service): off unless asked for.
    pub cloud_speech: bool,
    /// Record a spoken request from the microphone for this many seconds.
    pub listen: Option<u64>,
    /// The recorded request (PCM16 mono 24 kHz), set by a client that
    /// recorded it for `--listen`; never parsed from the command line.
    pub speech: Option<Vec<u8>>,
    /// Hands-free: the byte length of an earlier peek of `speech` that no
    /// speech followed ([`peek`]); the brain may reuse its transcript.
    pub peeked: Option<usize>,
    /// The request was heard hands-free; never parsed from the command line.
    pub hands_free: bool,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
}

pub fn parse_args(args: &[String]) -> Result<Args, String> {
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        wav: None,
        cloud_speech: false,
        listen: None,
        speech: None,
        peeked: None,
        hands_free: false,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--wav" => a.wav = Some(value()?),
            "--cloud-speech" => a.cloud_speech = true,
            "--listen" => {
                let seconds: u64 = value()?.parse().map_err(|_| "listen takes whole seconds")?;
                if !(1..=u64::from(crate::voice::MAX_SECONDS)).contains(&seconds) {
                    return Err(format!("--listen takes 1 to {} seconds", crate::voice::MAX_SECONDS));
                }
                a.listen = Some(seconds);
            }
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?,
            "--fake" => a.fake = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    // TODO(drive): drive stays refused until (1) a consent flow exists and
    // (2) the drive fixes from the #55 review have run on a real Windows
    // desktop: held keys left out of the modifier guard and released on Esc
    // twice, takeover, a cut-short SendInput and exit (plan::Held,
    // Input::release_all, Client's Drop); takeover firing while a batch runs
    // (Client::poll_user before every command); drive points and keys
    // refused outside the target in Private mode (keys::require_on_target).
    // All are built and tested with fakes; none has run on Windows yet.
    if a.mode == Mode::Drive {
        return Err("drive mode needs the app's consent flow, which this headless client does not have".into());
    }
    if a.text.as_ref().is_some_and(|text| text.trim().is_empty()) {
        return Err("--text needs a non-empty request".into());
    }
    if [a.text.is_some(), a.wav.is_some(), a.listen.is_some()]
        .iter()
        .filter(|&&x| x)
        .count()
        > 1
    {
        return Err("--text, --wav and --listen are each a request: give one".into());
    }
    Ok(a)
}

pub const USAGE: &str = "usage: --fake [--brain URL] [--text TEXT | --wav FILE | --listen SECONDS] [--cloud-speech] [--mode dry-run|background|guide] [--private NAME] [--seconds N]";

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const TASK_TIMEOUT: &str = "timed out before the task ended";

/// The binaries' exit code for a run: 0 when the task finished (or there was
/// no task, only a connection check), 1 with the reason on stderr otherwise.
/// Lines already went to stdout, so a failed task still shows its results.
pub fn exit_code(result: Result<(), String>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("error: {e}");
            1
        }
    }
}

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let backends = if a.fake {
        fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0
    } else {
        match real() {
            Ok(b) => b,
            Err(e) => {
                eprintln!("{e}");
                return 2;
            }
        }
    };
    exit_code(run_with_output(client_name, &a, backends, RunHooks::fake(), |line| {
        println!("{line}")
    }))
}

/// What an OS binary adds to [`run`]: the real Private-mode target and the
/// user-input monitor (low-level hooks on Windows).
pub struct RunHooks {
    /// The app instance `--private NAME` binds to.
    pub target: TargetBinding,
    /// User input from the OS monitor. The session owns it and polls it
    /// between brain messages and before every command (Esc twice stops
    /// everything, other input takes over).
    pub user_events: UserMonitor,
}

impl RunHooks {
    /// The hooks of a `--fake` run: the fake target and no user input.
    pub fn fake() -> Self {
        RunHooks {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
        }
    }
}

/// Connect, send one request, answer the brain until the task ends or time is up.
/// A timeout or a task the brain stopped is an error; its lines are dropped
/// (the binaries use [`run_with_output`], which prints them first).
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    run_with_output(client_name, a, backends, hooks, |line| lines.push(line))?;
    Ok(lines)
}

/// [`run_with`] that hands each line to `output` as it comes, so command
/// results and replies stay visible even when the task fails.
pub fn run_with_output(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    output: impl FnMut(String),
) -> Result<(), String> {
    run_with_launcher(client_name, a, backends, hooks, Box::new(NoLauncher), output)
}

/// [`run_with_output`] for a client that can open apps and folders by name.
pub fn run_with_launcher(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    launcher: Box<dyn Launcher>,
    mut output: impl FnMut(String),
) -> Result<(), String> {
    // Don't submit a task the client would abandon at once.
    // Read the recording before connecting: a bad file costs no session.
    let speech = match (&a.wav, &a.speech) {
        (_, Some(pcm)) => Some(pcm.clone()),
        (Some(path), None) => {
            Some(crate::voice::read_wav_file(path.as_ref()).map_err(|e| format!("--wav {path}: {e}"))?)
        }
        (None, None) if a.listen.is_some() => {
            return Err("this client cannot record from a microphone; use --wav".into());
        }
        (None, None) => None,
    };
    if (a.text.is_some() || speech.is_some()) && a.seconds == 0 {
        return Err(TASK_TIMEOUT.into());
    }
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = a.mode;
    cfg.hands_free = a.hands_free;
    if let Some(name) = &a.private {
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: hooks.target,
            name: name.clone(),
        };
    }
    // Started by the desktop app: the launch token lets this session's
    // answers show as stage cards (ADR 0004). Absent, nothing changes.
    let launch = crate::transport::launch_token_from_env();
    let t = WsTransport::connect_with(&a.brain, Duration::from_secs(5), launch.as_deref())?;
    let mut c = Client::new(cfg, t, backends);
    c.set_launcher(launcher);
    c.set_user_monitor(hooks.user_events);
    let created = c.start(Duration::from_secs(5))?;
    output(format!("session {} with {}", created.session, created.brain));
    if let Some(model) = &created.answers {
        let web = match created.web_search.as_deref() {
            Some(w) => format!("; its web searches go to {w}"),
            None => String::new(),
        };
        output(format!("answers: the request text (no screen) goes to {model}{web}"));
    }
    if let Some(services) = created.decides.as_deref().filter(|s| !s.is_empty()) {
        output(format!(
            "decisions: everything you say as text (no screen, no audio) goes to {}",
            services.join(" and ")
        ));
    }
    // Voice stays on the machine unless the user picked otherwise.
    if speech.is_some() && created.voice_local != Some(true) {
        if !a.cloud_speech {
            return Err(
                "this brain could not confirm its speech-to-text stays on this computer, so nothing \
                 was sent; set a local speech model, or pass --cloud-speech to send it anyway"
                    .into(),
            );
        }
        output(
            "voice: this recording may be sent to the brain's speech-to-text service, which may not be on this computer"
                .into(),
        );
    }
    // Speech goes out before the first frame is grabbed: the brain
    // transcribes (about 0.2 s) while the frame is taken (about 55 ms on the
    // ThinkPad's screencast portal), instead of after it. The brain waits for
    // a first frame only when a request needs the screen.
    if speech.is_none() || a.text.is_some() {
        first_frame(&mut c)?;
    }
    let outcome = match (&a.text, &speech) {
        // Stopped before the request went out: it never goes.
        _ if c.stopped() => Ok(()),
        (None, None) => Ok(()), // a connection check
        (Some(text), _) => {
            c.send_text(text)?;
            let start = Instant::now();
            wait_for_task(&mut c, Duration::from_secs(a.seconds), || start.elapsed())
        }
        (None, Some(pcm)) => {
            // The clock starts with the speech: transcription is part of
            // the request's time.
            let start = Instant::now();
            // A budget too large for an Instant has no deadline at all.
            let deadline = start.checked_add(Duration::from_secs(a.seconds));
            if !send_speech_peeked(&mut c, pcm, deadline, a.peeked)? {
                Ok(()) // the user's own stop, reported below
            } else {
                first_frame(&mut c)?;
                match wait_for(
                    &mut c,
                    Duration::from_secs(a.seconds),
                    || start.elapsed(),
                    true,
                    |h| output(format!("heard: {h}")),
                ) {
                    Err(e) if e == SPOKEN_STOP => {
                        output("stopped: the brain paused before starting a task (a spoken or other stop)".into());
                        Ok(())
                    }
                    other => other,
                }
            }
        }
    };
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    for r in &c.results {
        output(format!(
            "{} ok={} {}",
            r.cmd_id,
            r.ok,
            r.error.as_deref().unwrap_or_default()
        ));
    }
    for s in &c.said {
        output(format!("say: {s}"));
    }
    if c.stopped() {
        output("stopped: Esc pressed twice".into());
    }
    if !released.is_empty() {
        output(format!("released: {}", released.join(", ")));
    }
    let timing = c.timings.summary();
    if !timing.is_empty() {
        output(timing);
    }
    outcome
}

/// Send `pcm` and end the utterance, checking for the user's stop before
/// each 100 ms frame and before the end: a stop means the brain never gets
/// the end, so it never transcribes or starts anything. False when stopped.
/// Past `deadline` (a slow brain) nothing more is sent: no further frame
/// and no end.
#[cfg(test)]
fn send_speech<T: Transport>(c: &mut Client<T>, pcm: &[u8], deadline: Option<Instant>) -> Result<bool, String> {
    send_speech_peeked(c, pcm, deadline, None)
}

fn send_speech_peeked<T: Transport>(
    c: &mut Client<T>,
    pcm: &[u8],
    deadline: Option<Instant>,
    peeked: Option<usize>,
) -> Result<bool, String> {
    let go = |c: &mut Client<T>| -> Result<bool, String> {
        c.poll_user()?;
        if c.stopped() {
            return Ok(false);
        }
        if deadline.is_some_and(|d| Instant::now() >= d) {
            return Err(TASK_TIMEOUT.into());
        }
        Ok(true)
    };
    for chunk in pcm.chunks(crate::voice::CHUNK_BYTES) {
        if !go(c)? {
            return Ok(false);
        }
        c.send_audio(chunk)?;
    }
    if !go(c)? {
        return Ok(false);
    }
    c.end_audio_peeked(peeked.filter(|&n| n <= pcm.len()))?;
    Ok(true)
}

/// Hands-free, while the detector's hangover runs: send the utterance so
/// far in a short session of its own and ask the brain to start
/// transcribing it ([`ev::INPUT_AUDIO_PEEK`](crate::protocol::ev)). The
/// request that follows names it with [`Args::peeked`]. Nothing is planned
/// or run from a peek, no screen is captured, and speech is only sent to a
/// brain whose speech-to-text stays on this computer (or with
/// `--cloud-speech`), as for the request itself.
///
/// `cancel` is the listening session's own: once it is set (Stop, the talk
/// keys again, the shortcuts lost or an error), nothing more is sent, so a
/// slow handshake never uploads speech after the user stopped listening.
///
/// What the peek's session tells the brain about the listening client is
/// decided by [`PeekFor::of`].
///
/// `Ok(true)`: the brain read these words as one complete instant command
/// ([`PeekFor::close`]); the listener may close the utterance now.
pub fn peek(client_name: &str, a: &Args, pcm: &[u8], listener: PeekFor, cancel: &AtomicBool) -> Result<bool, String> {
    if cancel.load(Ordering::SeqCst) {
        return Ok(false);
    }
    let launch = crate::transport::launch_token_from_env();
    let t = WsTransport::connect_with(&a.brain, Duration::from_secs(2), launch.as_deref())?;
    peek_over(client_name, t, a.cloud_speech, pcm, listener, || {
        cancel.load(Ordering::SeqCst)
    })
}

/// What a peek may say about the client that is listening. The peek's own
/// session is always dry-run and full screen, so the brain cannot see a
/// Guide or Private listener from it: the peek has to say less instead.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct PeekFor {
    /// `lookups.ahead`: the brain may start the request's lookups early.
    pub lookups: bool,
    /// `media.mpris`: the listener plays Spotify items.
    pub media: bool,
    /// `speech.close_early`: wait a moment for the brain to say that the
    /// words are one complete instant command. Nothing leaves the computer
    /// for it and nothing runs from it, so any hands-free listener may ask.
    pub close: bool,
}

impl PeekFor {
    /// Guide never acts and a Private capture stays in its app: for both
    /// the peek is transcribed and nothing else (no lookups, no media).
    /// The same when a Stop pressed while nothing runs would not reach the
    /// brain (`stop_reaches_brain` false: no standby connection), because
    /// the brain could then start a lookup after he stopped listening.
    pub fn of(a: &Args, media: bool, stop_reaches_brain: bool) -> Self {
        let lookups = stop_reaches_brain && a.mode != Mode::Guide && a.private.is_none();
        PeekFor {
            lookups,
            media: lookups && media,
            close: true,
        }
    }
}

/// What the listening client can do, for the peek's handshake only: the
/// peek session itself never runs a line.
struct PeekLauncher {
    media: bool,
}

impl Launcher for PeekLauncher {
    fn open(&self, _name: &str, _scope: crate::backend::OpenScope) -> Result<&'static str, String> {
        Err("bad_command: a peek session runs nothing".into())
    }

    fn supports_media(&self) -> bool {
        self.media
    }
}

/// How long a peek waits for `input.audio.complete`: the pause that closes
/// an utterance by itself is over by then (vad hangover 450 ms less the
/// 150 ms before a peek), and a later answer would close nothing.
pub const COMPLETE_WAIT: Duration = Duration::from_millis(300);

/// [`peek`] over any transport. `cancelled` is checked after the handshake,
/// before each chunk and before the marker, and ends the wait for the
/// brain's answer.
pub fn peek_over<T: Transport>(
    client_name: &str,
    t: T,
    cloud_speech: bool,
    pcm: &[u8],
    listener: PeekFor,
    cancelled: impl Fn() -> bool,
) -> Result<bool, String> {
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = Mode::DryRun;
    cfg.look_ahead = listener.lookups;
    cfg.close_early = listener.close;
    let mut c = Client::new(cfg, t, crate::fakes::backends(None).0);
    c.set_launcher(Box::new(PeekLauncher {
        media: listener.lookups && listener.media,
    }));
    let created = c.start(Duration::from_secs(2))?;
    if created.voice_local != Some(true) && !cloud_speech {
        return Ok(false);
    }
    for chunk in pcm.chunks(crate::voice::CHUNK_BYTES) {
        if cancelled() {
            return Ok(false);
        }
        c.send_audio(chunk)?;
    }
    if cancelled() {
        return Ok(false);
    }
    c.peek_audio()?;
    if !listener.close {
        return Ok(false);
    }
    let sent = Instant::now();
    while let Some(left) = COMPLETE_WAIT.checked_sub(sent.elapsed()) {
        if cancelled() {
            break;
        }
        // Short reads: a cancel (the utterance closed or went on) ends the wait.
        if let Some(peeked) = c.await_complete(left.min(Duration::from_millis(10)))? {
            return Ok(peeked == pcm.len());
        }
    }
    Ok(false)
}

/// The first screen frame, unless a Stop came in while the request was
/// being read or the frame grabbed: a Stop pressed before anything is
/// shared shares nothing.
fn first_frame<T: Transport>(c: &mut Client<T>) -> Result<(), String> {
    c.poll_user()?;
    c.capture_first()?;
    Ok(())
}

/// Answer the brain until the task ends. `Ok` when it is done or the user
/// pressed Esc twice (their own stop, reported as a line); an error when the
/// brain stopped it or `budget` ran out. Polls take the remaining budget, so a
/// huge `--seconds` never overflows an `Instant`.
fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    elapsed: impl FnMut() -> Duration,
) -> Result<(), String> {
    wait_for(c, budget, elapsed, false, |_| {})
}

/// The brain heard "stop" (in any language) and stopped instead of
/// starting a task.
const SPOKEN_STOP: &str = "spoken stop";

/// A photo session guides, counts down and takes three poses by itself:
/// the brain ends it within two minutes, and Stop ends it at once.
const CAMERA_SESSION: Duration = Duration::from_secs(150);
/// The limit a request has when none was given (`Args::seconds`).
const USUAL_LIMIT: Duration = Duration::from_secs(30);

/// [`wait_for_task`]; for speech (`spoken`), the brain pausing before any
/// task started means the user said stop: [`SPOKEN_STOP`]. Once the brain
/// labels the request "Camera" (the camera card is up, the camera is about
/// to open), the budget is at least [`CAMERA_SESSION`]: the usual limit
/// would end the session before the first photo.
fn wait_for<T: Transport>(
    c: &mut Client<T>,
    mut budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
    spoken: bool,
    mut heard: impl FnMut(&str),
) -> Result<(), String> {
    let mut started = false;
    let mut last_frame = Duration::ZERO;
    // Every task's latest state: several spoken requests arrive as one
    // active task and queued ones behind it (capability requests.queue).
    let mut states: Vec<(String, String)> = Vec::new();
    loop {
        let remaining = budget.saturating_sub(elapsed());
        if remaining.is_zero() {
            break;
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let event = c.pump(remaining.min(Duration::from_millis(100)))?;
        if c.stopped() {
            return Ok(()); // Esc twice while a batch ran
        }
        match event {
            Some(BrainEvent::TaskUpdated(t)) => {
                if spoken && !started && !t.title.is_empty() {
                    heard(&t.title);
                }
                started = true;
                // Only the user's own requests are waited for: a task the
                // model added for later stays queued and is not ours.
                if t.origin.as_deref() == Some("user") {
                    let id = t.task_id.to_string();
                    match states.iter_mut().find(|(k, _)| *k == id) {
                        Some(known) => known.1 = t.state.clone(),
                        None => states.push((id, t.state.clone())),
                    }
                }
                match t.state.as_str() {
                    // Done once nothing else is queued or running.
                    "done" if !states.iter().any(|(_, s)| s == "queued" || s == "active") => {
                        return Ok(());
                    }
                    "stopped" => return Err("task stopped".into()),
                    _ => {}
                }
            }
            Some(BrainEvent::Label(l)) if l.label == "Camera" => {
                // A limit asked for on purpose (`--seconds 5`, `--seconds 60`)
                // stays as asked.
                if budget == USUAL_LIMIT {
                    budget = budget.max(CAMERA_SESSION);
                }
            }
            Some(BrainEvent::Label(l)) if spoken && !started && l.label == "Paused" => {
                return Err(SPOKEN_STOP.into());
            }
            // Speech that started no task (silence, no key, too long,
            // still busy): say why now instead of waiting out the budget.
            Some(BrainEvent::Error(e)) if e.code.starts_with("audio") => {
                return Err(format!("speech: {}", e.message));
            }
            // A question whose web search failed (no key, quota, offline),
            // speech the brain could not tell a single request in, or a
            // request the router failed on (nothing planned): say why
            // instead of a bare "task stopped".
            Some(BrainEvent::Error(e)) if e.code == "search" || e.code == "unclear" => {
                return Err(e.message);
            }
            _ => {}
        }
        // A read can cross both the refresh interval and the task timeout.
        let now = elapsed();
        if now >= budget {
            break;
        }
        if now.saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
    Err(TASK_TIMEOUT.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn refresh_only_while_the_task_is_pending() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |states: &[&str], seconds, expected, frames| {
            let (transport, mut brain) = mem_pair();
            let (backends, h) = fakes::backends(Some(FAKE_TARGET));
            let mut cfg = ClientConfig::new("test");
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding: FAKE_TARGET,
                name: "Fixture".into(),
            };
            let mut c = Client::new(cfg, transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            c.capture_once().unwrap();
            for (i, state) in states.iter().enumerate() {
                let task = json!({"task_id": 1, "state": state, "title": "test"});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            // The first read reaches the one-second refresh boundary.
            let budget = Duration::from_secs(seconds);
            let mut clock = [0, 1, 1, 1].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err(TASK_TIMEOUT.into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
    }

    /// A photo session outlasts the usual limit: once the brain labels the
    /// request "Camera", the task may run for the session's own two minutes.
    #[test]
    fn a_camera_session_is_not_cut_off_at_the_usual_limit() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let run_for = |label: Option<&str>, budget: u64| {
            let (transport, mut brain) = mem_pair();
            let (backends, _h) = fakes::backends(Some(FAKE_TARGET));
            let mut c = Client::new(ClientConfig::new("test"), transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            let mut seq = 2;
            let mut send = |name: &str, body: serde_json::Value| {
                brain.send_text(encode(name, Some("s_1"), 1.0, seq, &body)).unwrap();
                seq += 1;
            };
            if let Some(label) = label {
                send(ev::LABEL_UPDATED, json!({"label": label}));
            }
            send(
                ev::TASK_UPDATED,
                json!({"task_id": 1, "state": "active", "title": "test"}),
            );
            send(
                ev::TASK_UPDATED,
                json!({"task_id": 1, "state": "done", "title": "test"}),
            );
            // The first event is read at once; every later look at the
            // clock is past the 30 s limit and inside the session's own.
            let mut clock = [0u64].into_iter().chain(std::iter::repeat(31)).map(Duration::from_secs);
            wait_for_task(&mut c, Duration::from_secs(budget), || clock.next().unwrap())
        };
        let run = |label| run_for(label, 30);
        assert_eq!(run(Some("Camera")), Ok(()));
        assert_eq!(run(None), Err(TASK_TIMEOUT.into()));
        assert_eq!(run(Some("Working")), Err(TASK_TIMEOUT.into()));
        // A short limit asked for on purpose is kept, camera or not.
        assert_eq!(run_for(Some("Camera"), 5), Err(TASK_TIMEOUT.into()));
        assert_eq!(run_for(Some("Camera"), 20), Err(TASK_TIMEOUT.into()));
    }

    #[test]
    fn a_failed_web_search_is_reported_with_its_reason() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let (backends, _h) = fakes::backends(Some(FAKE_TARGET));
        let mut c = Client::new(ClientConfig::new("test"), transport, backends);
        let created = json!({"session": "s_1", "brain": "test"});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        c.start(Duration::from_secs(1)).unwrap();
        let err = json!({"code": "search", "message": "Web search failed: Brave Search: HTTP 429"});
        brain.send_text(encode(ev::ERROR, Some("s_1"), 1.0, 2, &err)).unwrap();
        let task = json!({"task_id": 1, "state": "stopped", "title": "weather"});
        brain
            .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, 3, &task))
            .unwrap();
        let budget = Duration::from_secs(5);
        let mut clock = [0, 0, 0].into_iter().map(Duration::from_secs);
        let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
        assert_eq!(outcome, Err("Web search failed: Brave Search: HTTP 429".into()));
    }

    #[test]
    fn queued_requests_keep_the_session_open_until_the_last_is_done() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |events: &[(u64, &str)], expected: Result<(), String>| {
            // Task 9 stands for one the model added: never the user's.
            let origin = |id: &u64| if *id == 9 { "model" } else { "user" };
            let (transport, mut brain) = mem_pair();
            let (backends, _h) = fakes::backends(Some(FAKE_TARGET));
            let mut c = Client::new(ClientConfig::new("test"), transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            for (i, (id, state)) in events.iter().enumerate() {
                let task = json!({"task_id": id, "state": state, "title": "test", "origin": origin(id)});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            let budget = Duration::from_secs(5);
            let mut clock = std::iter::repeat_n(Duration::ZERO, events.len() * 3 + 3);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget));
            assert_eq!(outcome, expected, "{events:?}");
        };
        // The first of two is done while the second waits: not finished.
        check(
            &[(1, "active"), (2, "queued"), (1, "done"), (2, "queued")],
            Err(TASK_TIMEOUT.into()),
        );
        check(
            &[
                (1, "active"),
                (2, "queued"),
                (1, "done"),
                (2, "active"),
                (1, "done"),
                (2, "done"),
            ],
            Ok(()),
        );
        // A task the model queued for later never holds the session open.
        check(&[(1, "active"), (9, "queued"), (1, "done"), (9, "queued")], Ok(()));
        // A failed request ends the wait at once.
        check(
            &[(1, "active"), (2, "queued"), (1, "stopped")],
            Err("task stopped".into()),
        );
    }

    #[test]
    fn a_wav_request_is_sent_as_speech_in_100_ms_frames() {
        use crate::media::{self, MediaKind};
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::json;

        let a = parse_args(&s(&["--fake", "--wav", "hi.wav"])).unwrap();
        assert_eq!((a.wav.as_deref(), a.text.as_deref()), (Some("hi.wav"), None));
        assert!(parse_args(&s(&["--text", "hi", "--wav", "hi.wav"])).is_err());
        assert_eq!(parse_args(&s(&["--listen", "5"])).unwrap().listen, Some(5));
        for bad in [
            &["--listen", "0"][..],
            &["--listen", "121"],
            &["--listen", "x"],
            &["--listen", "5", "--wav", "a"],
        ] {
            assert!(parse_args(&s(bad)).is_err(), "{bad:?}");
        }
        // A client that cannot record says so, before connecting anywhere.
        let mut listen = parse_args(&s(&[
            "--fake",
            "--brain",
            "ws://127.0.0.1:1/v1/session",
            "--listen",
            "5",
        ]))
        .unwrap();
        let err = run("test", &listen, fakes::backends(None).0).unwrap_err();
        assert!(err.contains("cannot record"), "{err}");
        listen.speech = Some(vec![0; 4]);
        let err = run("test", &listen, fakes::backends(None).0).unwrap_err();
        assert!(
            !err.contains("cannot record"),
            "recorded speech goes to the brain: {err}"
        );

        let (transport, mut brain) = mem_pair();
        let mut c = Client::new(ClientConfig::new("test"), transport, fakes::backends(None).0);
        let created = json!({"session": "s_1", "brain": "test"});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        c.start(Duration::from_secs(1)).unwrap();
        // 250 ms of audio: frames of 100, 100 and 50 ms, then the end.
        let pcm = vec![1u8; crate::voice::CHUNK_BYTES * 5 / 2];
        assert!(c.send_audio(&pcm[1..]).is_err(), "half a sample is refused");
        c.send_audio(&pcm).unwrap();
        c.end_audio().unwrap();
        let mut frames = Vec::new();
        let mut ended = false;
        while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
            match m {
                Incoming::Binary(b) => {
                    let (kind, _, seq, payload) = media::decode(&b).unwrap();
                    assert_eq!(kind, MediaKind::AudioIn);
                    frames.push((seq, payload.len()));
                }
                Incoming::Text(t) if t.contains(ev::INPUT_AUDIO_END) => ended = true,
                _ => {}
            }
        }
        assert_eq!(frames, [(1, 4_800), (2, 4_800), (3, 2_400)]);
        assert!(ended);
    }

    #[test]
    fn speech_sent_past_the_deadline_is_never_ended() {
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let mut c = Client::new(ClientConfig::new("test"), transport, fakes::backends(None).0);
        let created = json!({"session": "s_1", "brain": "test"});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        c.start(Duration::from_secs(1)).unwrap();
        let late = send_speech(&mut c, &[0; 14_400], Some(Instant::now()));
        assert_eq!(late.unwrap_err(), TASK_TIMEOUT);
        while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
            match m {
                Incoming::Text(t) => assert!(!t.contains(ev::INPUT_AUDIO_END), "{t}"),
                Incoming::Binary(_) => panic!("a frame was sent past the deadline"),
                _ => {}
            }
        }
        // `--seconds` past what an Instant holds: no deadline, no panic.
        assert!(Instant::now().checked_add(Duration::from_secs(u64::MAX)).is_none());
        assert!(send_speech(&mut c, &[0; 4_800], None).unwrap());
        let mut ended = false;
        while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
            if let Incoming::Text(t) = m {
                ended |= t.contains(ev::INPUT_AUDIO_END);
            }
        }
        assert!(ended);
    }

    #[test]
    fn a_stop_queued_before_the_request_sends_no_request() {
        use crate::protocol::{encode, ev};
        use tungstenite::Message;

        let pcm = crate::voice::tests::wav(24_000, 1, &[100; 2_400]);
        let wav = std::env::temp_dir().join(format!("stop-first-{}.wav", std::process::id()));
        std::fs::write(&wav, pcm).unwrap();
        for request in [["--text", "search"], ["--wav", wav.to_str().unwrap()]] {
            let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
            let port = listener.local_addr().unwrap().port();
            let brain = std::thread::spawn(move || {
                let (stream, _) = listener.accept().unwrap();
                stream.set_read_timeout(Some(Duration::from_millis(500))).unwrap();
                let mut ws = tungstenite::accept(stream).unwrap();
                let _create = ws.read().unwrap();
                let created = serde_json::json!({"session": "s_1", "brain": "test", "voice_local": true});
                ws.send(Message::text(encode(
                    ev::SESSION_CREATED,
                    Some("s_1"),
                    0.0,
                    1,
                    &created,
                )))
                .unwrap();
                let mut seen = Vec::new();
                while let Ok(m) = ws.read() {
                    match m {
                        Message::Binary(_) => seen.push("binary".to_string()),
                        Message::Text(t) => seen.push(t.to_string()),
                        Message::Close(_) => break,
                        _ => {}
                    }
                }
                seen
            });
            let mut argv = vec!["--fake".to_string(), "--brain".into()];
            argv.push(format!("ws://127.0.0.1:{port}/v1/session"));
            argv.extend(request.iter().map(|s| s.to_string()));
            let a = parse_args(&argv).unwrap();
            let mut first = true;
            let hooks = RunHooks {
                target: FAKE_TARGET,
                user_events: Box::new(move || {
                    let esc = |t| crate::safety::UserEvent {
                        kind: crate::safety::UserEventKind::KeyDown { escape: true },
                        tag: 0,
                        t,
                    };
                    let queued = if first { vec![esc(0.0), esc(0.1)] } else { vec![] };
                    first = false;
                    queued
                }),
            };
            let lines = run_with("test", &a, fakes::backends(None).0, hooks).unwrap();
            assert!(lines.iter().any(|l| l.contains("Esc pressed twice")), "{lines:?}");
            let seen = brain.join().unwrap();
            assert!(!seen.iter().any(|m| m == "binary"), "{request:?}: {seen:?}");
            assert!(!seen.iter().any(|m| m.contains("\"input.")), "{request:?}: {seen:?}");
        }
        let _ = std::fs::remove_file(&wav);
    }

    #[test]
    fn a_stop_pressed_before_the_first_frame_shares_no_frame() {
        use crate::protocol::{encode, ev};
        use crate::safety::{UserEvent, UserEventKind};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::json;

        // Stop at the first poll (before the grab) or the second (during it).
        for (stop, at) in [(false, 0), (true, 1), (true, 2)] {
            let (transport, mut brain) = mem_pair();
            let mut c = Client::new(ClientConfig::new("test"), transport, fakes::backends(None).0);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            let mut polls = 0;
            c.set_user_monitor(Box::new(move || {
                polls += 1;
                let esc = |t| UserEvent {
                    kind: UserEventKind::KeyDown { escape: true },
                    tag: 0,
                    t,
                };
                if polls == at { vec![esc(0.0), esc(0.1)] } else { vec![] }
            }));
            first_frame(&mut c).unwrap();
            let mut frames = 0;
            while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
                if let Incoming::Binary(_) = m {
                    frames += 1;
                }
            }
            assert_eq!(frames, usize::from(!stop), "stop at poll {at}");
        }
    }

    #[test]
    fn a_stop_while_speech_is_sent_never_ends_the_utterance() {
        use crate::protocol::{encode, ev};
        use crate::safety::{UserEvent, UserEventKind};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let mut c = Client::new(ClientConfig::new("test"), transport, fakes::backends(None).0);
        let created = json!({"session": "s_1", "brain": "test"});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        c.start(Duration::from_secs(1)).unwrap();
        // Esc twice arrives at the second poll: after the first frame.
        let mut polls = 0;
        c.set_user_monitor(Box::new(move || {
            polls += 1;
            let esc = |t| UserEvent {
                kind: UserEventKind::KeyDown { escape: true },
                tag: 0,
                t,
            };
            if polls == 2 { vec![esc(0.0), esc(0.1)] } else { vec![] }
        }));
        let pcm = vec![0u8; crate::voice::CHUNK_BYTES * 3];
        assert!(!send_speech(&mut c, &pcm, Some(Instant::now() + Duration::from_secs(9))).unwrap());
        assert!(c.stopped());
        let mut frames = 0;
        while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
            match m {
                Incoming::Binary(_) => frames += 1,
                Incoming::Text(t) => assert!(!t.contains(ev::INPUT_AUDIO_END), "{t}"),
                _ => {}
            }
        }
        assert_eq!(frames, 1);
    }

    /// What a fake brain received from a peek: (audio frames, peek marker).
    fn peek_with(voice_local: bool, cancelled: impl Fn() -> bool) -> (usize, bool) {
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        // The handshake is held back until the user has (maybe) stopped.
        let created = json!({"session": "s_1", "brain": "test", "voice_local": voice_local});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        let pcm = vec![0u8; crate::voice::CHUNK_BYTES * 3];
        peek_over("test", transport, false, &pcm, PeekFor::default(), cancelled).unwrap();
        let (mut frames, mut marker) = (0, false);
        while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
            match m {
                Incoming::Binary(_) => frames += 1,
                Incoming::Text(t) if t.contains(ev::INPUT_AUDIO_PEEK) => marker = true,
                Incoming::Closed => break,
                _ => {}
            }
        }
        (frames, marker)
    }

    /// What the peek reports when the brain answers `answer` (a peeked length) or nothing.
    fn peek_answered(listener: PeekFor, answer: Option<usize>) -> (bool, Vec<String>) {
        peek_answered_for(listener, answer, "s_1")
    }

    fn peek_answered_for(listener: PeekFor, answer: Option<usize>, session: &str) -> (bool, Vec<String>) {
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let created = json!({"session": "s_1", "brain": "test", "voice_local": true});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        if let Some(peeked) = answer {
            let done = json!({"peeked": peeked});
            brain
                .send_text(encode(ev::INPUT_AUDIO_COMPLETE, Some(session), 0.0, 2, &done))
                .unwrap();
        }
        let whole = peek_over("freefall-linux/0.1", transport, false, &[0u8; 8], listener, || false).unwrap();
        let mut caps = Vec::new();
        while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
            match m {
                Incoming::Text(t) => {
                    let v: serde_json::Value = serde_json::from_str(&t).unwrap();
                    if let Some(c) = v["data"]["capabilities"].as_array() {
                        caps = c.iter().map(|c| c.as_str().unwrap().to_string()).collect();
                    }
                }
                Incoming::Closed => break,
                Incoming::Binary(_) => {}
            }
        }
        (whole, caps)
    }

    /// The brain's word that the peek is one complete instant command is
    /// taken only for this peek's own bytes, and only by a peek that asked.
    #[test]
    fn a_peek_reports_a_complete_command_only_for_its_own_audio() {
        let asking = PeekFor {
            close: true,
            ..PeekFor::default()
        };
        let (whole, caps) = peek_answered(asking, Some(8));
        assert!(whole);
        assert!(caps.iter().any(|c| c == "speech.close_early"), "{caps:?}");
        // Another length is another peek's answer.
        assert!(!peek_answered(asking, Some(10)).0);
        // The right length from another session is not this peek's answer.
        assert!(!peek_answered_for(asking, Some(8), "s_2").0);
        // No answer within the wait: the pause closes the utterance as before.
        let t0 = Instant::now();
        assert!(!peek_answered(asking, None).0);
        assert!(t0.elapsed() >= COMPLETE_WAIT);
        // A peek that did not ask neither says so nor waits.
        let t0 = Instant::now();
        let (whole, caps) = peek_answered(PeekFor::default(), Some(8));
        assert!(!whole);
        assert!(!caps.iter().any(|c| c == "speech.close_early"), "{caps:?}");
        assert!(t0.elapsed() < COMPLETE_WAIT);
    }

    /// The capabilities a peek's session.create carried.
    fn peek_capabilities(listener: PeekFor) -> Vec<String> {
        use crate::protocol::{encode, ev};
        use crate::transport::{Incoming, mem_pair};
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let created = json!({"session": "s_1", "brain": "test", "voice_local": true});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        peek_over("freefall-linux/0.1", transport, false, &[0u8; 8], listener, || false).unwrap();
        while let Some(m) = brain.recv(Duration::from_millis(50)).unwrap() {
            if let Incoming::Text(t) = m {
                let v: serde_json::Value = serde_json::from_str(&t).unwrap();
                if let Some(caps) = v["data"]["capabilities"].as_array() {
                    return caps.iter().map(|c| c.as_str().unwrap().to_string()).collect();
                }
            }
        }
        panic!("no session.create");
    }

    /// From the listening client's own arguments to what the brain is told.
    #[test]
    fn a_peek_says_what_the_listening_client_allows_and_no_more() {
        let caps = |args: &[&str], media: bool| {
            let a = parse_args(&s(args)).unwrap();
            let c = peek_capabilities(PeekFor::of(&a, media, true));
            let has = |name: &str| c.iter().any(|x| x == name);
            // Never an opener or device capability: a peek runs nothing.
            assert!(
                !c.iter().any(|x| x.starts_with("open.") || x == "system.exact"),
                "{c:?}"
            );
            (has("lookups.ahead"), has("media.mpris"))
        };
        let normal = ["--fake", "--mode", "background", "--text", "x"];
        assert_eq!(caps(&normal, true), (true, true));
        // A listener that plays no media may still get answers early.
        assert_eq!(caps(&normal, false), (true, false));
        // Guide and a Private capture: transcribed, and nothing else.
        let guide = ["--fake", "--mode", "guide", "--text", "x"];
        assert_eq!(caps(&guide, true), (false, false));
        let private = ["--fake", "--private", "Text Editor", "--text", "x"];
        assert_eq!(caps(&private, true), (false, false));
        // No standby connection to carry an idle Stop: nothing either.
        let a = parse_args(&s(&normal)).unwrap();
        // It may still close a complete command early: that sends nothing anywhere.
        assert_eq!(
            PeekFor::of(&a, true, false),
            PeekFor {
                close: true,
                ..PeekFor::default()
            }
        );
        // A peek that was told nothing (an older caller) says nothing.
        assert_eq!(
            peek_capabilities(PeekFor::default())
                .iter()
                .filter(|c| *c == "lookups.ahead")
                .count(),
            0
        );
    }

    #[test]
    fn a_stop_during_a_slow_peek_handshake_sends_no_audio_and_no_marker() {
        assert_eq!(peek_with(true, || false), (3, true));
        assert_eq!(peek_with(true, || true), (0, false));
        assert_eq!(peek_with(false, || false), (0, false)); // cloud speech not chosen
        let flag = AtomicBool::new(false);
        let n = std::cell::Cell::new(0);
        let stop_after_one = || {
            n.set(n.get() + 1);
            if n.get() > 1 {
                flag.store(true, Ordering::SeqCst);
            }
            flag.load(Ordering::SeqCst)
        };
        assert_eq!(peek_with(true, stop_after_one), (1, false));
        // The public entry point checks before it even connects.
        let a = parse_args(&s(&["--brain", "ws://127.0.0.1:9/v1/session", "--text", "x"])).unwrap();
        assert!(peek("test", &a, &[0; 4], PeekFor::default(), &AtomicBool::new(true)).is_ok());
    }

    #[test]
    fn dry_run_is_the_default_and_drive_is_refused() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str()),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL)
        );
        assert!(parse_args(&s(&["--text", "  "])).is_err());
        assert!(parse_args(&s(&["--mode", "drive"])).is_err());
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert_eq!(
            parse_args(&s(&["--mode", "background", "--private", "FixtureApp"]))
                .unwrap()
                .private
                .as_deref(),
            Some("FixtureApp")
        );
    }
}
