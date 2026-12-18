//! The standby session (#239): while push to talk waits for the next
//! request, one capture-free session stays open on the brain so a stage
//! card's Undo still has a client to run on after the request that showed
//! the card has closed.
//!
//! It shares nothing: no screen capture backend (so GNOME shows no
//! screen-sharing indicator between requests), no frames, no text, no
//! audio. It answers `computer.commands` for system lines only (open,
//! volume, Bluetooth, Wi-Fi, media) through the same safety checks, and the
//! stop shortcut stops it like any request. It is opened only when the
//! desktop app started the client (a launch token; the brain uses a standby
//! session only for its own launch) and never in dry-run or Guide.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::{Duration, Instant};

use freefall_client_core::Client;
use freefall_client_core::session::UserMonitor;
use freefall_client_core::transport::Transport;

/// How long one wait for a brain message lasts before the stop shortcut
/// and the quit flag are read again.
pub const POLL: Duration = Duration::from_millis(250);

/// Counts presses of the stop shortcut (and a lost shortcut session). The
/// push-to-talk loop owns the shortcut channel; it bumps this so the
/// standby session sees every stop too.
#[derive(Clone, Default, Debug)]
pub struct Stops {
    count: Arc<AtomicU64>,
    /// The shortcut session is gone for good: nothing can stop an action
    /// any more, so no standby session may run one.
    lost: Arc<AtomicBool>,
    /// A standby session is connected and being served right now, so a
    /// Stop pressed while nothing runs reaches the brain. False at start,
    /// between sessions and while reconnecting.
    live: Arc<AtomicBool>,
}

impl Stops {
    /// Whether a Stop pressed now, with no request running, reaches the
    /// brain. Lookups ahead of a request are asked for only then
    /// (`runner::PeekFor`).
    pub fn reaches_brain(&self) -> bool {
        self.live.load(Ordering::SeqCst) && !self.lost()
    }

    fn set_live(&self, live: bool) {
        self.live.store(live, Ordering::SeqCst);
    }

    pub fn press(&self) {
        self.count.fetch_add(1, Ordering::SeqCst);
    }

    /// The stop shortcut went away: stop now and never serve again.
    pub fn lose(&self) {
        self.lost.store(true, Ordering::SeqCst);
        self.press();
    }

    pub fn lost(&self) -> bool {
        self.lost.load(Ordering::SeqCst)
    }

    fn count(&self) -> u64 {
        self.count.load(Ordering::SeqCst)
    }

    /// Whether the user has pressed Stop (or the stop shortcut was lost)
    /// since this call: for background work started outside a session.
    pub fn since(&self) -> impl Fn() -> bool + Clone + Send + Sync + 'static {
        let stops = self.clone();
        let seen = stops.count();
        move || stops.lost() || stops.count() != seen
    }

    /// A user monitor for one session: Esc twice for each stop pressed
    /// after it was made (earlier stops belong to earlier sessions).
    pub fn monitor(&self, started: Instant) -> UserMonitor {
        let stops = self.clone();
        let mut seen = stops.count();
        Box::new(move || {
            let now = stops.count();
            // With no shortcut left, every poll is a stop.
            if now == seen && !stops.lost() {
                return Vec::new();
            }
            seen = now;
            crate::monitor::stop_events(started.elapsed().as_secs_f64()).to_vec()
        })
    }
}

/// Why [`serve`] returned without an error.
#[derive(Debug, PartialEq)]
pub enum End {
    /// Push to talk is quitting.
    Quit,
    /// The user stopped it: open a fresh session (a stopped one runs nothing).
    Stopped,
}

/// Answer the brain until the client quits, the user stops, or the
/// connection fails (an error).
pub fn serve<T: Transport>(c: &mut Client<T>, quit: &AtomicBool, stops: &Stops) -> Result<End, String> {
    // Live only while this loop reads the stop count on an open session.
    struct Live<'a>(&'a Stops);
    impl Drop for Live<'_> {
        fn drop(&mut self) {
            self.0.set_live(false);
        }
    }
    stops.set_live(true);
    let _live = Live(stops);
    loop {
        if quit.load(Ordering::SeqCst) || stops.lost() {
            // Lost: the monitor has already stopped whatever was running.
            c.poll_user()?;
            return Ok(End::Quit);
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(End::Stopped);
        }
        c.pump(POLL)?;
        if c.stopped() {
            return Ok(End::Stopped);
        }
    }
}

/// Wait before reconnect attempt `n` (from 0): 1 s, doubling, at most 30 s.
pub fn backoff(n: u32) -> Duration {
    Duration::from_secs(1u64 << n.min(5)).min(Duration::from_secs(30))
}

/// Whether to open a standby session at all. Never for a Private launch:
/// that client acts on one app only, and a second full-screen session
/// would run media and other apps' `open` that it refuses.
pub fn wanted(mode: freefall_client_core::protocol::Mode, private: bool, launch: Option<&str>) -> bool {
    !mode.posts_nothing() && !private && launch.is_some_and(|t| !t.is_empty())
}

/// Pass the shortcut signals on to the push-to-talk loop, counting each
/// stop (and a lost shortcut session) in `stops` before it is queued, so
/// the standby session stops even while the loop is not reading.
pub fn forward(
    shortcuts: std::sync::mpsc::Receiver<crate::monitor::Signal>,
    stops: Stops,
) -> std::sync::mpsc::Receiver<crate::monitor::Signal> {
    use crate::monitor::Signal;
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for signal in shortcuts {
            match signal {
                Signal::Stop => stops.press(),
                Signal::Lost => stops.lose(),
                _ => {}
            }
            if tx.send(signal).is_err() {
                return;
            }
        }
        // The shortcut session is gone: no way to stop from here on.
        stops.lose();
    });
    rx
}

/// Sets the quit flag when push to talk returns, however it returns.
pub struct QuitOnDrop(pub Arc<AtomicBool>);

impl Drop for QuitOnDrop {
    fn drop(&mut self) {
        self.0.store(true, Ordering::SeqCst);
    }
}

#[cfg(target_os = "linux")]
pub use linux::spawn;

#[cfg(target_os = "linux")]
mod linux {
    use super::*;

    use freefall_client_core::ClientConfig;
    use freefall_client_core::backend::{Accessibility, AxAction, Backends, Capture, Frame};
    use freefall_client_core::privacy::{AxNode, CapturePlan, TargetBinding, WindowInfo};
    use freefall_client_core::protocol::{AxElement, DisplayInfo, Mode};
    use freefall_client_core::transport::WsTransport;

    /// No screen: a standby session never grabs a frame.
    struct NoCapture;

    impl Capture for NoCapture {
        fn displays(&self) -> Vec<DisplayInfo> {
            Vec::new()
        }
        fn display_bounds(&self, _display: u32) -> Option<[f64; 4]> {
            None
        }
        fn windows(&self) -> Vec<WindowInfo> {
            Vec::new()
        }
        fn grab(&mut self, _display: u32, _plan: &CapturePlan) -> Result<Frame, String> {
            Err("a standby session captures nothing".into())
        }
    }

    /// No app's tree is read.
    struct NoAx;

    impl Accessibility for NoAx {
        fn tree(&mut self, _t: TargetBinding, _r: [f64; 4], _f: [u32; 2]) -> Result<Vec<AxNode>, String> {
            Ok(Vec::new())
        }
        fn act(&mut self, _t: TargetBinding, _e: &AxElement, _a: &AxAction) -> Result<&'static str, String> {
            Err("no_target_app".into())
        }
    }

    fn backends() -> Backends {
        Backends {
            capture: Box::new(NoCapture),
            ax: Box::new(NoAx),
            input: Box::new(crate::input::ElementsOnly),
            probe: Box::new(crate::proc::ProcProbe),
        }
    }

    fn open(brain: &str, mode: Mode, launch: &str, stops: &Stops) -> Result<Client<WsTransport>, String> {
        let t = WsTransport::connect_with(brain, Duration::from_secs(5), Some(launch))?;
        let mut cfg = ClientConfig::new(crate::CLIENT_NAME);
        cfg.mode = mode;
        cfg.platform = Some("linux".into());
        cfg.standby = true;
        let mut c = Client::new(cfg, t, backends());
        c.set_launcher(Box::new(crate::apps::GioLauncher::default()));
        c.set_user_monitor(stops.monitor(Instant::now()));
        c.start(Duration::from_secs(5))?;
        Ok(c)
    }

    /// Keep a standby session open on `brain` until `quit`, reconnecting
    /// after a failure (with [`backoff`]) and after a stop (at once). None
    /// when no standby session is wanted ([`wanted`]).
    pub fn spawn(
        brain: String,
        mode: Mode,
        private: bool,
        launch: Option<String>,
        stops: Stops,
        quit: Arc<AtomicBool>,
    ) -> Option<std::thread::JoinHandle<()>> {
        if !wanted(mode, private, launch.as_deref()) {
            return None;
        }
        let launch = launch?;
        Some(std::thread::spawn(move || {
            let mut failures = 0u32;
            let mut said_down = false;
            while !quit.load(Ordering::SeqCst) && !stops.lost() {
                let outcome = open(&brain, mode, &launch, &stops).and_then(|mut c| {
                    failures = 0;
                    if std::mem::take(&mut said_down) {
                        eprintln!("(standby: back on the brain; card Undo works again)");
                    }
                    let end = serve(&mut c, &quit, &stops);
                    c.release_input();
                    end
                });
                match outcome {
                    Ok(End::Quit) => return,
                    Ok(End::Stopped) => {}
                    Err(e) => {
                        if !said_down {
                            eprintln!("(standby: {e}; card Undo needs the next request until it reconnects)");
                            said_down = true;
                        }
                        let until = Instant::now() + backoff(failures);
                        failures = failures.saturating_add(1);
                        while Instant::now() < until && !quit.load(Ordering::SeqCst) {
                            std::thread::sleep(POLL);
                        }
                    }
                }
            }
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::ClientConfig;
    use freefall_client_core::fakes;
    use freefall_client_core::protocol::Mode;
    use freefall_client_core::transport::{Incoming, MemTransport, mem_pair};
    use serde_json::{Value, json};

    fn standby() -> (Client<MemTransport>, MemTransport, Stops) {
        standby_with(&Stops::default())
    }

    fn standby_with(stops: &Stops) -> (Client<MemTransport>, MemTransport, Stops) {
        let (client_end, mut brain) = mem_pair();
        let (backends, h) = fakes::backends(None);
        let mut cfg = ClientConfig::new("freefall-linux/0.1");
        cfg.mode = Mode::Background;
        cfg.standby = true;
        let env = json!({"type": "session.created", "id": "e", "session": "s_1", "ts": 1.0,
            "data": {"session": "s_1", "brain": "freefall/0.2"}});
        brain.send_text(env.to_string()).unwrap();
        let mut c = Client::new(cfg, client_end, backends);
        c.set_launcher(Box::new(h.launcher()));
        let stops = stops.clone();
        c.set_user_monitor(stops.monitor(Instant::now()));
        c.start(Duration::from_secs(1)).unwrap();
        (c, brain, stops)
    }

    /// Codex on #507: lookups ahead may be asked for only while a Stop
    /// pressed with nothing running reaches the brain. That is while a
    /// standby session is being served: not before the first one, not
    /// after it ended (reconnecting), and again once one is back.
    #[test]
    fn a_stop_reaches_the_brain_only_while_a_standby_session_is_served() {
        use freefall_client_core::runner::{PeekFor, parse_args};

        let args: Vec<String> = ["--fake", "--mode", "background", "--text", "x"]
            .iter()
            .map(|s| s.to_string())
            .collect();
        let a = parse_args(&args).unwrap();
        let stops = Stops::default();
        // Start-up, with a token and Background mode: no session yet.
        assert!(!stops.reaches_brain());
        // Closing a complete command early sends nothing anywhere: always asked.
        let quiet = PeekFor {
            close: true,
            ..PeekFor::default()
        };
        assert_eq!(PeekFor::of(&a, true, stops.reaches_brain()), quiet);

        let (mut c, mut brain, stops) = standby_with(&stops);
        let quit = Arc::new(AtomicBool::new(false));
        let (seen_tx, seen_rx) = std::sync::mpsc::channel();
        let watcher = {
            let (stops, quit) = (stops.clone(), quit.clone());
            std::thread::spawn(move || {
                // While serve runs the flag is up; then a Stop ends it.
                let until = Instant::now() + Duration::from_secs(5);
                while !stops.reaches_brain() && Instant::now() < until {
                    std::thread::sleep(Duration::from_millis(5));
                }
                seen_tx.send(stops.reaches_brain()).unwrap();
                stops.press();
                let _ = quit;
            })
        };
        let end = serve(&mut c, &quit, &stops);
        watcher.join().unwrap();
        assert!(seen_rx.recv().unwrap(), "live while served");
        assert_eq!(end.unwrap(), End::Stopped);
        // The Stop went to the brain on that session.
        assert!(
            sent(&mut brain).iter().any(|k| k == "computer.input.nack"),
            "stop relayed"
        );
        // Between sessions (reconnect delay): down again, so a peek
        // uploaded now asks for nothing and an idle Stop has nothing to cancel.
        assert!(!stops.reaches_brain());
        assert_eq!(PeekFor::of(&a, true, stops.reaches_brain()), quiet);

        // A restored standby session enables lookups again.
        let (mut c, _brain, stops) = standby_with(&stops);
        let quit = Arc::new(AtomicBool::new(false));
        let watcher = {
            let (stops, quit) = (stops.clone(), quit.clone());
            std::thread::spawn(move || {
                let until = Instant::now() + Duration::from_secs(5);
                while !stops.reaches_brain() && Instant::now() < until {
                    std::thread::sleep(Duration::from_millis(5));
                }
                let listener = PeekFor::of(&a, true, stops.reaches_brain());
                quit.store(true, Ordering::SeqCst);
                listener
            })
        };
        assert_eq!(serve(&mut c, &quit, &stops).unwrap(), End::Quit);
        assert_eq!(
            watcher.join().unwrap(),
            PeekFor {
                lookups: true,
                media: true,
                close: true,
            }
        );
        // A lost stop shortcut: never again.
        stops.lose();
        assert!(!stops.reaches_brain());
    }

    fn sent(brain: &mut MemTransport) -> Vec<String> {
        let mut kinds = Vec::new();
        while let Some(m) = brain.recv(Duration::from_millis(20)).unwrap() {
            if let Incoming::Text(t) = m {
                let v: Value = serde_json::from_str(&t).unwrap();
                kinds.push(v["type"].as_str().unwrap().to_string());
            } else {
                kinds.push("binary".into());
            }
        }
        kinds
    }

    #[test]
    fn a_stop_pressed_before_the_session_opened_does_not_stop_it() {
        let stops = Stops::default();
        stops.press();
        let mut m = stops.monitor(Instant::now());
        assert!(m().is_empty());
        stops.press();
        assert_eq!(m().len(), 2, "Esc twice for one stop");
        assert!(m().is_empty(), "each stop is reported once");
    }

    #[test]
    fn serve_returns_on_quit_and_on_stop_and_sends_nothing_unasked() {
        let (mut c, mut brain, stops) = standby();
        assert_eq!(sent(&mut brain), ["session.create"]);
        let quit = AtomicBool::new(true);
        assert_eq!(serve(&mut c, &quit, &stops), Ok(End::Quit));
        quit.store(false, Ordering::SeqCst);
        stops.press();
        assert_eq!(serve(&mut c, &quit, &stops), Ok(End::Stopped));
        assert!(c.stopped());
        let after = sent(&mut brain);
        // Only what the brain accepts from a standby session (no frames, text or audio).
        let allowed = [
            "computer.command.results",
            "computer.input.nack",
            "confirm.reply",
            "client.state",
        ];
        assert!(after.iter().all(|k| allowed.contains(&k.as_str())), "{after:?}");
    }

    #[test]
    fn serve_ends_with_an_error_when_the_brain_goes_away() {
        let (mut c, brain, stops) = standby();
        drop(brain);
        assert!(serve(&mut c, &AtomicBool::new(false), &stops).is_err());
    }

    #[test]
    fn a_lost_shortcut_session_stops_every_standby_session_for_good() {
        use crate::monitor::Signal;
        let (tx, shortcuts) = std::sync::mpsc::channel();
        let stops = Stops::default();
        let _stalled = forward(shortcuts, stops.clone());
        // Ordinary Stop stays restartable.
        tx.send(Signal::Stop).unwrap();
        assert!(wait_for(&stops, 1));
        assert!(!stops.lost());
        let (mut c, _brain, _) = standby_with(&stops);
        assert!(!c.stopped(), "a fresh session after Stop serves again");
        // Lost, with the loop's receiver still unread.
        tx.send(Signal::Lost).unwrap();
        assert!(wait_for(&stops, 2));
        assert!(stops.lost());
        assert_eq!(serve(&mut c, &AtomicBool::new(false), &stops), Ok(End::Quit));
        assert!(c.stopped(), "the running session is stopped, not just left");
        // A session made after the loss (a reconnect) is stopped at its first poll.
        let (mut late, _brain, _) = standby_with(&stops);
        late.poll_user().unwrap();
        assert!(late.stopped());
        assert_eq!(serve(&mut late, &AtomicBool::new(false), &stops), Ok(End::Quit));
    }

    #[test]
    fn a_closed_shortcut_channel_counts_as_lost() {
        let (tx, shortcuts) = std::sync::mpsc::channel::<crate::monitor::Signal>();
        let stops = Stops::default();
        let _stalled = forward(shortcuts, stops.clone());
        drop(tx);
        assert!(wait_for(&stops, 1));
        assert!(stops.lost());
    }

    #[test]
    fn backoff_doubles_to_thirty_seconds() {
        let secs: Vec<u64> = (0..8).map(|n| backoff(n).as_secs()).collect();
        assert_eq!(secs, [1, 2, 4, 8, 16, 30, 30, 30]);
    }

    #[test]
    fn only_an_acting_full_screen_launch_by_the_desktop_app_stands_by() {
        assert!(wanted(Mode::Background, false, Some("tok")));
        assert!(wanted(Mode::Drive, false, Some("tok")));
        assert!(
            !wanted(Mode::Background, true, Some("tok")),
            "never beside a Private client"
        );
        assert!(!wanted(Mode::Drive, true, Some("tok")));
        assert!(!wanted(Mode::DryRun, false, Some("tok")));
        assert!(!wanted(Mode::Guide, false, Some("tok")));
        assert!(!wanted(Mode::Background, false, None));
        assert!(!wanted(Mode::Background, false, Some("")));
    }

    fn wait_for(stops: &Stops, n: u64) -> bool {
        let until = Instant::now() + Duration::from_secs(2);
        while Instant::now() < until {
            if stops.count() == n {
                return true;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        false
    }

    #[test]
    fn stops_reach_the_standby_session_while_the_loop_reads_nothing() {
        use crate::monitor::Signal;
        let (tx, shortcuts) = std::sync::mpsc::channel();
        let stops = Stops::default();
        // The loop is stalled: `rx` is not read until the end.
        let rx = forward(shortcuts, stops.clone());
        let mut standby = stops.monitor(Instant::now());
        tx.send(Signal::TalkDown).unwrap();
        tx.send(Signal::Stop).unwrap();
        assert!(wait_for(&stops, 1), "Stop counted before the loop reads it");
        assert_eq!(standby().len(), 2, "the standby session sees Esc twice");
        tx.send(Signal::Lost).unwrap();
        assert!(wait_for(&stops, 2), "Lost counted before the loop reads it");
        assert_eq!(standby().len(), 2);
        // Each event is counted once, and the loop still gets every signal.
        let got: Vec<_> = (0..3).map(|_| rx.recv().unwrap()).collect();
        assert!(
            matches!(got[..], [Signal::TalkDown, Signal::Stop, Signal::Lost]),
            "{got:?}"
        );
        assert_eq!(stops.count(), 2);
        drop(tx);
        assert!(wait_for(&stops, 3), "a closed shortcut session stops the standby too");
        assert!(stops.lost());
    }

    #[test]
    fn a_pending_standby_action_is_stopped_while_the_loop_is_stalled() {
        use crate::monitor::Signal;
        use freefall_client_core::backend::VolumeLevel;
        let (client_end, mut brain) = mem_pair();
        let (backends, h) = fakes::backends(None);
        let mut cfg = ClientConfig::new("freefall-linux/0.1");
        cfg.mode = Mode::Background;
        cfg.standby = true;
        brain
            .send_text(
                json!({"type": "session.created", "id": "e", "session": "s_1", "ts": 1.0,
                "data": {"session": "s_1", "brain": "freefall/0.2"}})
                .to_string(),
            )
            .unwrap();
        let mut c = Client::new(cfg, client_end, backends);
        c.set_launcher(Box::new(h.launcher()));
        let (tx, shortcuts) = std::sync::mpsc::channel();
        let stops = Stops::default();
        let _stalled = forward(shortcuts, stops.clone());
        c.set_user_monitor(stops.monitor(Instant::now()));
        c.start(Duration::from_secs(1)).unwrap();
        h.level.set(Some(VolumeLevel {
            percent: 45,
            muted: false,
        }));
        // Stop arrives before the Undo line is run; nobody reads `_stalled`.
        tx.send(Signal::Stop).unwrap();
        assert!(wait_for(&stops, 1));
        brain
            .send_text(
                json!({"type": "computer.commands", "id": "e2", "session": "s_1", "ts": 2.0,
                "data": {"cmds": [{"cmd_id": "u1", "line": "volume 45", "frame_seq": 0, "mode": "background"}]}})
                .to_string(),
            )
            .unwrap();
        let end = serve(&mut c, &AtomicBool::new(false), &stops);
        assert_eq!(end, Ok(End::Stopped));
        assert!(h.volume.borrow().is_empty(), "the Undo must not run after Stop");
    }

    #[test]
    fn since_sees_only_stops_pressed_after_it_and_a_lost_shortcut() {
        let stops = Stops::default();
        stops.press();
        let stopped = stops.since();
        assert!(!stopped(), "an earlier stop belongs to an earlier request");
        stops.press();
        assert!(stopped());
        let lost = Stops::default();
        let stopped = lost.since();
        lost.lose();
        assert!(stopped());
    }
}
