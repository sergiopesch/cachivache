//! Keep an app we start for a background job (Spotify for music) out of
//! sight: minimise its window as soon as it maps. Spotify runs under
//! XWayland on GNOME, so this is an ICCCM `WM_CHANGE_STATE` request to the
//! window manager. Mutter honours it for X11 clients. Nothing is clicked.
//!
//! The decision logic is apart from X11 (`Windows`) so it is tested with a fake.

use std::collections::HashSet;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

/// How long to watch a launch: Spotify maps its window within a few seconds
/// and may re-show it once while it restores the last session.
pub const WATCH: Duration = Duration::from_secs(10);
#[cfg(target_os = "linux")]
const POLL: Duration = Duration::from_millis(30);
/// How long a `minimise "App"` reads its windows back before it reports
/// that they did not go (Round 64: Mutter iconified X11 windows in ~17 ms).
#[cfg(target_os = "linux")]
const MINIMISE_SEEN: Duration = Duration::from_millis(500);

/// What `minimise_new` needs from the display.
pub trait Windows {
    /// Top-level client windows whose WM_CLASS matches, with whether each is
    /// currently shown (ICCCM WM_STATE Normal).
    fn matching(&mut self, class: &str) -> Result<Vec<(u32, bool)>, String>;
    /// Ask the window manager to minimise one window.
    fn minimise(&mut self, id: u32) -> Result<(), String>;
}

/// Watch for `watch` and minimise every shown window of `class` that is not
/// in `existing` (windows that were open before the launch are the user's),
/// including one that re-shows itself while the app starts. Returns how many
/// requests were sent. `keep_going` is checked before every request, so a
/// cancelled or failed launch never minimises anything after that.
pub fn minimise_new(
    w: &mut dyn Windows,
    class: &str,
    existing: &HashSet<u32>,
    watch: Duration,
    poll: Duration,
    keep_going: &dyn Fn() -> bool,
) -> Result<usize, String> {
    let end = Instant::now() + watch;
    let mut sent = 0;
    loop {
        if !keep_going() {
            return Ok(sent);
        }
        for (id, shown) in w.matching(class)? {
            if shown && !existing.contains(&id) {
                if !keep_going() {
                    return Ok(sent);
                }
                w.minimise(id)?;
                sent += 1;
            }
        }
        if Instant::now() >= end {
            return Ok(sent);
        }
        std::thread::sleep(poll);
    }
}

/// A running watch. `stop` ends it before its next request; the launch
/// failed, or the user pressed Stop.
#[derive(Clone, Default)]
pub struct Watch(Arc<AtomicBool>);

impl Watch {
    pub fn stop(&self) {
        self.0.store(true, Ordering::SeqCst);
    }
    pub fn stopped(&self) -> bool {
        self.0.load(Ordering::SeqCst)
    }
}

/// Snapshot the `class` windows already open, then watch in the background
/// for new ones and minimise them. Call before launching the app. Errors (no
/// X display, say) are logged and dropped: the music still plays, only the
/// window may show.
#[cfg(target_os = "linux")]
pub fn spawn(class: &'static str) -> Watch {
    try_spawn(class, || false).unwrap_or_else(|e| {
        eprintln!("! could not keep {class} minimised: {e}");
        Watch::default()
    })
}

/// `spawn` for a launch nobody asked for: the error comes back, so the
/// caller can leave the app closed instead of showing its window, and
/// `stopped` (the user's Stop) is checked before every request beside the
/// watch's own flag, from the first poll, even while the launcher is still
/// starting the app.
#[cfg(target_os = "linux")]
pub fn try_spawn(class: &'static str, stopped: impl Fn() -> bool + Send + 'static) -> Result<Watch, String> {
    let watch = Watch::default();
    let mut x = X11Windows::connect()?;
    let existing: HashSet<u32> = x.matching(class)?.into_iter().map(|(id, _)| id).collect();
    let w = watch.clone();
    std::thread::spawn(move || {
        if let Err(e) = minimise_new(&mut x, class, &existing, WATCH, POLL, &keep_going(&w, &stopped)) {
            eprintln!("! could not keep {class} minimised: {e}");
        }
    });
    Ok(watch)
}

/// The check a watch makes before every request: not ended, and no Stop.
/// A Stop also ends the watch for good.
pub fn keep_going<'a>(watch: &'a Watch, stopped: &'a dyn Fn() -> bool) -> impl Fn() -> bool + 'a {
    move || {
        if stopped() {
            watch.stop();
        }
        !watch.stopped()
    }
}

#[cfg(target_os = "linux")]
pub struct X11Windows {
    conn: x11rb::rust_connection::RustConnection,
    root: u32,
    client_list: u32,
    wm_state: u32,
    change_state: u32,
    wm_pid: u32,
}

#[cfg(target_os = "linux")]
impl X11Windows {
    pub fn connect() -> Result<X11Windows, String> {
        use x11rb::connection::Connection;
        use x11rb::protocol::xproto::ConnectionExt;
        let e = |e: &dyn std::fmt::Display| e.to_string();
        let (conn, screen) = x11rb::rust_connection::RustConnection::connect(None).map_err(|x| e(&x))?;
        let root = conn.setup().roots[screen].root;
        let atom = |name: &[u8]| -> Result<u32, String> {
            Ok(conn
                .intern_atom(false, name)
                .map_err(|x| e(&x))?
                .reply()
                .map_err(|x| e(&x))?
                .atom)
        };
        let client_list = atom(b"_NET_CLIENT_LIST")?;
        let wm_state = atom(b"WM_STATE")?;
        let change_state = atom(b"WM_CHANGE_STATE")?;
        let wm_pid = atom(b"_NET_WM_PID")?;
        Ok(X11Windows {
            conn,
            root,
            client_list,
            wm_state,
            change_state,
            wm_pid,
        })
    }

    /// Every top-level client window with its pid, class and state.
    pub fn all(&mut self) -> Result<Vec<Win>, String> {
        use x11rb::protocol::xproto::{AtomEnum, ConnectionExt};
        let e = |x: &dyn std::fmt::Display| x.to_string();
        let list = self
            .conn
            .get_property(false, self.root, self.client_list, AtomEnum::WINDOW, 0, 4096)
            .map_err(|x| e(&x))?
            .reply()
            .map_err(|x| e(&x))?;
        let mut out = Vec::new();
        for id in list.value32().into_iter().flatten() {
            // A window can vanish between the list and these reads: skip it.
            let Ok(Ok(cls)) = self
                .conn
                .get_property(false, id, AtomEnum::WM_CLASS, AtomEnum::STRING, 0, 256)
                .map(|c| c.reply())
            else {
                continue;
            };
            let pid = match self
                .conn
                .get_property(false, id, self.wm_pid, AtomEnum::CARDINAL, 0, 1)
                .map(|c| c.reply())
            {
                Ok(Ok(p)) => p.value32().and_then(|mut v| v.next()),
                _ => None,
            };
            out.push(Win {
                id,
                pid,
                class: cls.value,
                state: self.state(id),
            });
        }
        Ok(out)
    }

    /// One window's ICCCM WM_STATE. Only a value the server gave counts:
    /// a lost connection, a missing or malformed property is `Unknown`,
    /// and only a BadWindow error says the window is gone (Codex on #993).
    fn state(&self, id: u32) -> WinState {
        use x11rb::errors::ReplyError;
        use x11rb::protocol::ErrorKind;
        use x11rb::protocol::xproto::ConnectionExt;
        let reply = match self.conn.get_property(false, id, self.wm_state, self.wm_state, 0, 2) {
            Ok(cookie) => cookie.reply(),
            Err(_) => return WinState::Unknown,
        };
        match reply {
            Ok(s) => WinState::from_wm_state(s.value32().and_then(|mut v| v.next())),
            Err(ReplyError::X11Error(e)) if e.error_kind == ErrorKind::Window => WinState::Gone,
            Err(_) => WinState::Unknown,
        }
    }
}

/// A window's state as read from the X server, for evidence. `Unknown`
/// is never taken as proof of anything.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WinState {
    /// ICCCM NormalState (1): showing.
    Normal,
    /// ICCCM IconicState (3): minimised.
    Iconic,
    /// ICCCM WithdrawnState (0): not mapped.
    Withdrawn,
    /// BadWindow: the window no longer exists.
    Gone,
    /// The read failed, or the property was missing or malformed.
    Unknown,
}

impl WinState {
    pub fn from_wm_state(value: Option<u32>) -> Self {
        match value {
            Some(1) => WinState::Normal,
            Some(3) => WinState::Iconic,
            Some(0) => WinState::Withdrawn,
            _ => WinState::Unknown,
        }
    }
}

/// What the read-back after one iconify request shows: `Some` once every
/// asked window is confirmed minimised or gone, or at the deadline
/// (`last`) "unseen" when a window was read still showing, otherwise
/// "unknown" (a window unreadable, or withdrawn rather than minimised). `None` means keep reading.
pub fn minimise_verdict(states: &[WinState], last: bool) -> Option<&'static str> {
    if states.iter().all(|s| matches!(s, WinState::Iconic | WinState::Gone)) {
        return Some("x11-iconify-seen");
    }
    if !last {
        return None;
    }
    if states.contains(&WinState::Normal) {
        Some("x11-iconify-unseen")
    } else {
        Some("x11-iconify-unknown")
    }
}

/// One top-level client window, as `minimise "App"` reads it.
#[derive(Debug, Clone, PartialEq)]
pub struct Win {
    pub id: u32,
    /// `_NET_WM_PID`, when the window sets it.
    pub pid: Option<u32>,
    /// Raw WM_CLASS (instance and class, NUL-terminated).
    pub class: Vec<u8>,
    /// ICCCM WM_STATE as read when listed.
    pub state: WinState,
}

/// The class part of WM_CLASS (the second string), matched ignoring case.
pub fn class_is(raw: &[u8], class: &str) -> bool {
    !class.is_empty()
        && raw
            .split(|b| *b == 0)
            .nth(1)
            .is_some_and(|s| String::from_utf8_lossy(s).eq_ignore_ascii_case(class))
}

/// What a `minimise "App"` found: the windows to minimise, and whether
/// the app had any window here at all. A window whose state could not be
/// read is asked too (asking a minimised window again is harmless), so an
/// unknown read never becomes "already minimised"; a window gone since the
/// list is not the app's any more. A window
/// is the app's when its `_NET_WM_PID` is one of the app's processes.
/// Only a window that gives no pid may be matched by class instead, and
/// then only on the class part: a window of another process is never
/// taken for this app because its class looks alike (Codex on #843).
pub fn app_windows(wins: &[Win], class: Option<&str>, pids: &HashSet<u32>) -> (Vec<u32>, bool) {
    let ours: Vec<&Win> = wins
        .iter()
        .filter(|w| w.state != WinState::Gone)
        .filter(|w| match w.pid {
            Some(p) => pids.contains(&p),
            None => class.is_some_and(|c| class_is(&w.class, c)),
        })
        .collect();
    (
        ours.iter()
            .filter(|w| matches!(w.state, WinState::Normal | WinState::Unknown))
            .map(|w| w.id)
            .collect(),
        !ours.is_empty(),
    )
}

/// Minimise every shown window of one app: its processes (`pids`, from
/// its systemd scope), or for a window that gives no pid its window class. Only X11 windows
/// (XWayland apps such as Spotify) can be asked; a native Wayland window is
/// not listed here, so such an app reads as having no window this client
/// can minimise. Nothing is closed.
#[cfg(target_os = "linux")]
pub fn minimise_app(class: Option<&str>, pids: &HashSet<u32>, name: &str) -> Result<&'static str, String> {
    let mut x =
        X11Windows::connect().map_err(|e| format!("bad_command: cannot reach the windows to minimise {name} ({e})"))?;
    let wins = x.all()?;
    match app_windows(&wins, class, pids) {
        (ids, _) if !ids.is_empty() => {
            for &id in &ids {
                x.minimise(id)?;
            }
            // Evidence, not a claim: read each window's WM_STATE back. Only
            // IconicState or a BadWindow (gone) counts; one request only.
            let end = Instant::now() + MINIMISE_SEEN;
            loop {
                let states: Vec<WinState> = ids.iter().map(|&id| x.state(id)).collect();
                if let Some(via) = minimise_verdict(&states, Instant::now() >= end) {
                    return Ok(via);
                }
                std::thread::sleep(POLL);
            }
        }
        (_, true) => Ok("already-minimised"),
        (_, false) if pids.is_empty() => Err(format!("unknown_app: {name} is not running")),
        (_, false) => Err(format!(
            "bad_command: {name} has no window this client can minimise yet"
        )),
    }
}

/// WM_CLASS is two NUL-terminated strings (instance, class).
pub fn class_matches(raw: &[u8], class: &str) -> bool {
    raw.split(|b| *b == 0)
        .filter(|s| !s.is_empty())
        .any(|s| String::from_utf8_lossy(s).eq_ignore_ascii_case(class))
}

#[cfg(target_os = "linux")]
impl Windows for X11Windows {
    fn matching(&mut self, class: &str) -> Result<Vec<(u32, bool)>, String> {
        use x11rb::protocol::xproto::{AtomEnum, ConnectionExt};
        let e = |x: &dyn std::fmt::Display| x.to_string();
        let list = self
            .conn
            .get_property(false, self.root, self.client_list, AtomEnum::WINDOW, 0, 4096)
            .map_err(|x| e(&x))?
            .reply()
            .map_err(|x| e(&x))?;
        let mut out = Vec::new();
        for id in list.value32().into_iter().flatten() {
            // A window can vanish between the list and these reads: skip it.
            let Ok(Ok(cls)) = self
                .conn
                .get_property(false, id, AtomEnum::WM_CLASS, AtomEnum::STRING, 0, 256)
                .map(|c| c.reply())
            else {
                continue;
            };
            if !class_matches(&cls.value, class) {
                continue;
            }
            let shown = match self
                .conn
                .get_property(false, id, self.wm_state, self.wm_state, 0, 2)
                .map(|c| c.reply())
            {
                // ICCCM: 1 = NormalState, 3 = IconicState.
                Ok(Ok(s)) => s.value32().and_then(|mut v| v.next()) == Some(1),
                _ => false,
            };
            out.push((id, shown));
        }
        Ok(out)
    }

    fn minimise(&mut self, id: u32) -> Result<(), String> {
        use x11rb::connection::Connection;
        use x11rb::protocol::xproto::{ClientMessageEvent, ConnectionExt, EventMask};
        // ICCCM 4.1.4: IconicState (3) to the root, redirect + notify.
        let ev = ClientMessageEvent::new(32, id, self.change_state, [3u32, 0, 0, 0, 0]);
        self.conn
            .send_event(
                false,
                self.root,
                EventMask::SUBSTRUCTURE_REDIRECT | EventMask::SUBSTRUCTURE_NOTIFY,
                ev,
            )
            .map_err(|x| x.to_string())?;
        self.conn.flush().map_err(|x| x.to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Fake {
        /// Per poll: the windows the display reports.
        frames: Vec<Vec<(u32, bool)>>,
        at: usize,
        sent: Vec<u32>,
    }

    impl Windows for Fake {
        fn matching(&mut self, _class: &str) -> Result<Vec<(u32, bool)>, String> {
            let f = self
                .frames
                .get(self.at)
                .or(self.frames.last())
                .cloned()
                .unwrap_or_default();
            self.at += 1;
            Ok(f)
        }
        fn minimise(&mut self, id: u32) -> Result<(), String> {
            self.sent.push(id);
            // The next frame reports it minimised unless the test says otherwise.
            Ok(())
        }
    }

    fn win(id: u32, pid: Option<u32>, class: &[u8], shown: bool) -> Win {
        let state = if shown { WinState::Normal } else { WinState::Iconic };
        Win {
            id,
            pid,
            class: class.to_vec(),
            state,
        }
    }

    fn at(id: u32, state: WinState) -> Win {
        Win {
            id,
            pid: Some(10),
            class: b"spotify\0Spotify\0".to_vec(),
            state,
        }
    }

    #[test]
    fn an_unreadable_window_is_asked_and_never_already_minimised() {
        // Codex on #993: an unknown read must not become "already minimised".
        let pids: HashSet<u32> = [10].into();
        let one = [at(1, WinState::Unknown)];
        assert_eq!(app_windows(&one, None, &pids), (vec![1], true));
        let mixed = [at(1, WinState::Iconic), at(2, WinState::Unknown)];
        assert_eq!(app_windows(&mixed, None, &pids), (vec![2], true));
        // Confirmed minimised or withdrawn: nothing to ask.
        let done = [at(1, WinState::Iconic), at(2, WinState::Withdrawn)];
        assert_eq!(app_windows(&done, None, &pids), (vec![], true));
        // Gone since the list: not a window of the app.
        assert_eq!(app_windows(&[at(1, WinState::Gone)], None, &pids), (vec![], false));
    }

    #[test]
    fn only_iconic_or_gone_is_evidence_of_a_minimise() {
        use WinState::*;
        assert_eq!(minimise_verdict(&[Iconic], false), Some("x11-iconify-seen"));
        assert_eq!(minimise_verdict(&[Gone], false), Some("x11-iconify-seen"));
        assert_eq!(minimise_verdict(&[Iconic, Gone], true), Some("x11-iconify-seen"));
        // Still reading before the deadline.
        for s in [Normal, Unknown, Withdrawn] {
            assert_eq!(minimise_verdict(&[Iconic, s], false), None);
        }
        // At the deadline: a window read showing is unseen; otherwise unknown.
        assert_eq!(minimise_verdict(&[Normal], true), Some("x11-iconify-unseen"));
        assert_eq!(minimise_verdict(&[Normal, Unknown], true), Some("x11-iconify-unseen"));
        assert_eq!(minimise_verdict(&[Unknown], true), Some("x11-iconify-unknown"));
        assert_eq!(minimise_verdict(&[Iconic, Unknown], true), Some("x11-iconify-unknown"));
        assert_eq!(
            minimise_verdict(&[Iconic, Withdrawn], true),
            Some("x11-iconify-unknown")
        );
    }

    #[test]
    fn wm_state_values_map_and_anything_else_is_unknown() {
        assert_eq!(WinState::from_wm_state(Some(1)), WinState::Normal);
        assert_eq!(WinState::from_wm_state(Some(3)), WinState::Iconic);
        assert_eq!(WinState::from_wm_state(Some(0)), WinState::Withdrawn);
        assert_eq!(WinState::from_wm_state(Some(7)), WinState::Unknown);
        assert_eq!(WinState::from_wm_state(None), WinState::Unknown);
    }

    #[test]
    fn an_apps_shown_windows_are_found_by_its_processes() {
        let wins = [
            win(1, Some(10), b"spotify\0Spotify\0", true),
            win(2, Some(10), b"spotify\0Spotify\0", false),
            win(3, None, b"spotify\0Spotify\0", true),
            win(4, Some(20), b"brave-browser\0Brave-browser\0", true),
            win(5, Some(30), b"spotify\0Spotify\0", true),
        ];
        let pids: HashSet<u32> = [10].into();
        // 1 by pid, 3 (no pid) by class; 2 is already minimised; 4 and 5
        // belong to other processes, 5 even with the same class.
        assert_eq!(app_windows(&wins, Some("spotify"), &pids), (vec![1, 3], true));
        assert_eq!(app_windows(&wins, None, &pids), (vec![1], true));
        // Every window already minimised: found, nothing to send.
        let hidden = [win(2, Some(10), b"spotify\0Spotify\0", false)];
        assert_eq!(app_windows(&hidden, None, &pids), (vec![], true));
        // No window of the app here at all (a Wayland app, or not running).
        assert_eq!(app_windows(&wins, Some("files"), &[99].into()), (vec![], false));
        assert_eq!(app_windows(&wins, Some(""), &HashSet::new()), (vec![], false));
    }

    #[test]
    fn another_process_with_a_lookalike_class_is_never_taken() {
        // Codex on #843: org.example.Code, StartupWMClass ExampleEditor, pid 42.
        let wins = [
            win(1, Some(42), b"editor\0ExampleEditor\0", true),
            win(2, Some(66), b"code\0Code\0", true),
            win(3, None, b"exampleeditor\0Other\0", true), // instance only
        ];
        assert_eq!(app_windows(&wins, Some("ExampleEditor"), &[42].into()), (vec![1], true));
    }

    #[test]
    fn class_is_matched_on_either_name_ignoring_case() {
        assert!(class_matches(b"spotify\0Spotify\0", "spotify"));
        assert!(class_matches(b"x\0Spotify\0", "SPOTIFY"));
        assert!(!class_matches(b"spotifyd\0Other\0", "spotify"));
        assert!(!class_matches(b"", "spotify"));
    }

    #[test]
    fn a_window_is_minimised_when_it_maps_and_again_if_it_reshows() {
        let mut f = Fake {
            frames: vec![
                vec![],
                vec![(7, false)], // mapped but not yet Normal
                vec![(7, true)],  // shown: minimise
                vec![(7, false)],
                vec![(7, true)], // re-shown while starting: minimise again
                vec![(7, false)],
            ],
            at: 0,
            sent: vec![],
        };
        let n = minimise_new(
            &mut f,
            "spotify",
            &HashSet::new(),
            Duration::from_millis(200),
            Duration::ZERO,
            &|| true,
        )
        .unwrap();
        assert_eq!(n, 2);
        assert_eq!(f.sent, [7, 7]);
    }

    #[test]
    fn hidden_windows_are_left_alone_and_the_watch_can_be_cut_short() {
        let mut f = Fake {
            frames: vec![vec![(1, false), (2, false)]],
            at: 0,
            sent: vec![],
        };
        let n = minimise_new(
            &mut f,
            "spotify",
            &HashSet::new(),
            Duration::from_secs(60),
            Duration::ZERO,
            &|| false,
        )
        .unwrap();
        assert_eq!(n, 0);
        assert_eq!(f.at, 0, "a stopped watch does not even look");
    }

    #[test]
    fn windows_open_before_the_launch_are_left_alone() {
        let mut f = Fake {
            frames: vec![vec![(1, true)], vec![(1, true), (2, true)], vec![(1, true), (2, false)]],
            at: 0,
            sent: vec![],
        };
        let existing: HashSet<u32> = [1].into();
        let n = minimise_new(
            &mut f,
            "spotify",
            &existing,
            Duration::from_millis(50),
            Duration::ZERO,
            &|| true,
        )
        .unwrap();
        assert!(n >= 1);
        assert!(f.sent.iter().all(|&id| id == 2), "only the new window: {:?}", f.sent);
    }

    #[test]
    fn a_stop_between_polls_sends_nothing_more() {
        let w = Watch::default();
        let mut f = Fake {
            frames: vec![vec![], vec![(9, true)]],
            at: 0,
            sent: vec![],
        };
        let calls = std::cell::Cell::new(0);
        let keep = || {
            calls.set(calls.get() + 1);
            if calls.get() == 2 {
                w.stop(); // the launch failed, or Stop, before the window mapped
            }
            !w.stopped()
        };
        let n = minimise_new(
            &mut f,
            "spotify",
            &HashSet::new(),
            Duration::from_secs(5),
            Duration::ZERO,
            &keep,
        )
        .unwrap();
        assert_eq!(n, 0);
        assert!(f.sent.is_empty());
    }

    #[test]
    fn a_stop_while_the_app_is_still_launching_minimises_nothing() {
        // Codex on #457: the watch starts before the launcher returns, and a
        // Stop pressed while the launcher was blocked still let one minimise
        // request through. The watch itself checks Stop before every request.
        let watch = Watch::default();
        let stop = AtomicBool::new(false);
        let stopped = || stop.load(Ordering::SeqCst);
        let mut f = Fake {
            frames: vec![vec![], vec![(7, true)]],
            at: 0,
            sent: vec![],
        };
        // No Stop: the window that maps is minimised.
        let sent = minimise_new(
            &mut f,
            "spotify",
            &HashSet::new(),
            Duration::from_millis(30),
            Duration::from_millis(1),
            &keep_going(&watch, &stopped),
        );
        assert!(sent.unwrap() >= 1 && !watch.stopped());
        // Stop, then a window maps: nothing is sent, and the watch is over.
        stop.store(true, Ordering::SeqCst);
        let mut f = Fake {
            frames: vec![vec![(8, true)]],
            at: 0,
            sent: vec![],
        };
        let sent = minimise_new(
            &mut f,
            "spotify",
            &HashSet::new(),
            WATCH,
            Duration::from_millis(1),
            &keep_going(&watch, &stopped),
        );
        assert_eq!((sent, f.sent.len()), (Ok(0), 0));
        assert!(watch.stopped());
    }
}
