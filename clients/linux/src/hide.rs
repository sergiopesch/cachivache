//! Keep an app we start for a background job (Spotify for music) out of
//! sight: minimise its window as soon as it maps. Spotify runs under
//! XWayland on GNOME, so this is an ICCCM `WM_CHANGE_STATE` request to the
//! window manager. Mutter honours it for X11 clients. Nothing is clicked.
//!
//! The decision logic is apart from X11 (`Windows`) so it is tested with a fake.

use std::time::{Duration, Instant};

/// How long to watch a launch: Spotify maps its window within a few seconds
/// and may re-show it once while it restores the last session.
pub const WATCH: Duration = Duration::from_secs(10);
#[cfg(target_os = "linux")]
const POLL: Duration = Duration::from_millis(30);

/// What `minimise_new` needs from the display.
pub trait Windows {
    /// Top-level client windows whose WM_CLASS matches, with whether each is
    /// currently shown (ICCCM WM_STATE Normal).
    fn matching(&mut self, class: &str) -> Result<Vec<(u32, bool)>, String>;
    /// Ask the window manager to minimise one window.
    fn minimise(&mut self, id: u32) -> Result<(), String>;
}

/// Watch for `watch` and minimise every shown window of `class`, including
/// one that re-shows itself while the app starts. Returns how many requests
/// were sent. `keep_going` lets the caller cut the watch short.
pub fn minimise_new(
    w: &mut dyn Windows,
    class: &str,
    watch: Duration,
    poll: Duration,
    keep_going: &dyn Fn() -> bool,
) -> Result<usize, String> {
    let end = Instant::now() + watch;
    let mut sent = 0;
    loop {
        for (id, shown) in w.matching(class)? {
            if shown {
                w.minimise(id)?;
                sent += 1;
            }
        }
        if Instant::now() >= end || !keep_going() {
            return Ok(sent);
        }
        std::thread::sleep(poll);
    }
}

/// Start watching in the background for `class` windows on the X display
/// and minimise them. Errors (no X display, say) are logged and dropped:
/// the music still plays, only the window may show.
#[cfg(target_os = "linux")]
pub fn spawn(class: &'static str) {
    std::thread::spawn(move || {
        let r = X11Windows::connect().and_then(|mut x| minimise_new(&mut x, class, WATCH, POLL, &|| true));
        if let Err(e) = r {
            eprintln!("! could not keep {class} minimised: {e}");
        }
    });
}

#[cfg(target_os = "linux")]
pub struct X11Windows {
    conn: x11rb::rust_connection::RustConnection,
    root: u32,
    client_list: u32,
    wm_state: u32,
    change_state: u32,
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
        Ok(X11Windows {
            conn,
            root,
            client_list,
            wm_state,
            change_state,
        })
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
        let n = minimise_new(&mut f, "spotify", Duration::from_millis(200), Duration::ZERO, &|| true).unwrap();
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
        let n = minimise_new(&mut f, "spotify", Duration::from_secs(60), Duration::ZERO, &|| false).unwrap();
        assert_eq!(n, 0);
        assert_eq!(f.at, 1);
    }
}
