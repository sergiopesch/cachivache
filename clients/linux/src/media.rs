//! Music on the Spotify desktop app over MPRIS (`org.mpris.MediaPlayer2`
//! on the session bus): play, pause, skip, or play one Spotify item by URI.
//! No clicks or key presses: one D-Bus call. If Spotify is not running, a
//! play starts it (the caller launches it) and waits for its bus name.
//!
//! The logic is kept apart from D-Bus (`Player`) so it is tested with a fake.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::time::{Duration, Instant};

use freefall_client_core::backend::Pending;
use freefall_client_core::lines::Media;

/// Spotify's well-known MPRIS name on the session bus.
pub const SPOTIFY: &str = "org.mpris.MediaPlayer2.spotify";
/// Spotify takes a few seconds to start and claim its name.
pub const START_WAIT: Duration = Duration::from_secs(15);
const POLL: Duration = Duration::from_millis(100);

/// What MediaRun needs from the bus.
pub trait Player: Send + Sync + 'static {
    /// The player owns its bus name now.
    fn running(&self) -> Result<bool, String>;
    /// `org.mpris.MediaPlayer2.Player.<method>`, with the URI for OpenUri.
    fn call(&self, method: &str, uri: Option<&str>) -> Result<(), String>;
    /// `PlaybackStatus` ("Playing", "Paused", "Stopped"), if the player says.
    fn status(&self) -> Option<String> {
        None
    }
}

/// A Spotify that was just started can own its bus name before it has
/// restored the last session, and then ignores Play. Keep asking until it
/// says Playing, for this long.
pub const SETTLE: Duration = Duration::from_secs(6);
const RETRY: Duration = Duration::from_millis(400);

fn method(op: &Media) -> &'static str {
    match op {
        Media::Play => "Play",
        Media::Pause => "Pause",
        Media::Toggle => "PlayPause",
        Media::Next => "Next",
        Media::Previous => "Previous",
        Media::Open(_) => "OpenUri",
    }
}

/// Ops that may start Spotify when it is not running. Pause and skips on a
/// closed app fail instead: starting it to pause would be odd.
pub fn starts_app(op: &Media) -> bool {
    matches!(op, Media::Play | Media::Toggle | Media::Open(_))
}

/// One `media` line in the background: waits for the player (when the caller
/// just launched it), then makes the call. A Stop before the call means it
/// never happens; a Stop after a play pauses again.
pub struct MediaRun {
    rx: mpsc::Receiver<Result<&'static str, String>>,
    cancelled: Arc<AtomicBool>,
    /// Held while the call is made, so Stop either comes first or sees `acted`
    /// (set once the call is attempted, even if its reply fails).
    acted: Arc<Mutex<bool>>,
    player: Arc<dyn Player>,
    undo_pause: bool,
    /// The window watch for an app this request launched: ended on Stop or
    /// when the request fails.
    watch: Option<crate::hide::Watch>,
}

impl MediaRun {
    /// `launched`: the caller started the app for this line, so wait for it
    /// (up to `wait`) instead of failing at once.
    pub fn start(player: Arc<dyn Player>, op: Media, launched: bool, wait: Duration) -> MediaRun {
        let (tx, rx) = mpsc::channel();
        let cancelled = Arc::new(AtomicBool::new(false));
        let acted = Arc::new(Mutex::new(false));
        // A toggle may have started playback; pausing again is harmless if it paused.
        let undo_pause = matches!(op, Media::Play | Media::Toggle | Media::Open(_));
        let (p, c, a) = (player.clone(), cancelled.clone(), acted.clone());
        std::thread::spawn(move || {
            let _ = tx.send(run(&*p, &op, launched, wait, &c, &a));
        });
        MediaRun {
            rx,
            cancelled,
            acted,
            player,
            undo_pause,
            watch: None,
        }
    }

    pub fn with_watch(mut self, watch: Option<crate::hide::Watch>) -> MediaRun {
        self.watch = watch;
        self
    }

    fn end_watch(&self) {
        if let Some(w) = &self.watch {
            w.stop();
        }
    }
}

fn run(
    p: &dyn Player,
    op: &Media,
    launched: bool,
    wait: Duration,
    cancelled: &AtomicBool,
    acted: &Mutex<bool>,
) -> Result<&'static str, String> {
    let deadline = Instant::now() + wait;
    loop {
        if cancelled.load(Ordering::SeqCst) {
            return Err("media_failed: stopped before the music app answered".into());
        }
        if p.running()? {
            break;
        }
        if !launched {
            return Err("media_failed: Spotify is not running".into());
        }
        if Instant::now() >= deadline {
            return Err("media_failed: Spotify did not start in time; nothing was played".into());
        }
        std::thread::sleep(POLL);
    }
    let uri = match op {
        Media::Open(u) => Some(u.as_str()),
        _ => None,
    };
    let mut done = acted.lock().unwrap_or_else(|e| e.into_inner());
    if cancelled.load(Ordering::SeqCst) {
        return Err("media_failed: stopped before the music app answered".into());
    }
    // Marked before the call: a reply that times out may still have played,
    // so a Stop after this point always tries to undo it.
    *done = true;
    p.call(method(op), uri)?;
    drop(done);
    if launched && matches!(op, Media::Play) {
        settle(p, cancelled, acted, SETTLE)?;
    }
    Ok("mpris")
}

/// After a play on a freshly started player: repeat Play until it reports
/// Playing. A player that never reports a status is taken at its word.
fn settle(p: &dyn Player, cancelled: &AtomicBool, acted: &Mutex<bool>, within: Duration) -> Result<(), String> {
    let end = Instant::now() + within;
    loop {
        match p.status().as_deref() {
            None | Some("Playing") => return Ok(()),
            Some(_) => {}
        }
        if cancelled.load(Ordering::SeqCst) {
            return Err("media_failed: stopped before the music started".into());
        }
        if Instant::now() >= end {
            return Err("media_failed: Spotify started but did not begin playing".into());
        }
        std::thread::sleep(RETRY);
        // Held across the call, as for the first one: a Stop either comes
        // first (and no Play is sent) or pauses after it.
        let _held = acted.lock().unwrap_or_else(|e| e.into_inner());
        if cancelled.load(Ordering::SeqCst) {
            return Err("media_failed: stopped before the music started".into());
        }
        p.call("Play", None)?;
    }
}

impl Pending for MediaRun {
    fn poll(&mut self) -> Option<Result<&'static str, String>> {
        let r = match self.rx.try_recv() {
            Ok(r) => r,
            Err(mpsc::TryRecvError::Empty) => return None,
            Err(mpsc::TryRecvError::Disconnected) => Err("media_failed: the music call ended".into()),
        };
        if r.is_err() {
            // The request failed: a Spotify window that shows up later is
            // the user's own, never ours to minimise.
            self.end_watch();
        }
        Some(r)
    }

    fn cancel(&mut self) -> Option<String> {
        self.cancelled.store(true, Ordering::SeqCst);
        self.end_watch();
        let acted = *self.acted.lock().unwrap_or_else(|e| e.into_inner());
        if !acted {
            return None;
        }
        if self.undo_pause {
            return match self.player.call("Pause", None) {
                Ok(()) => None,
                Err(_) => Some("the music may still be playing: pause it in Spotify".into()),
            };
        }
        Some("the music change was already made".into())
    }
}

/// Spotify on the session bus.
#[cfg(target_os = "linux")]
pub struct Mpris {
    conn: zbus::blocking::Connection,
    name: &'static str,
}

#[cfg(target_os = "linux")]
impl Mpris {
    pub fn session() -> Result<Mpris, String> {
        let conn = zbus::blocking::connection::Builder::session()
            .map_err(|e| format!("media_failed: {e}"))?
            .method_timeout(Duration::from_secs(3))
            .build()
            .map_err(|e| format!("media_failed: {e}"))?;
        Ok(Mpris { conn, name: SPOTIFY })
    }
}

#[cfg(target_os = "linux")]
impl Player for Mpris {
    fn running(&self) -> Result<bool, String> {
        let reply = self
            .conn
            .call_method(
                Some("org.freedesktop.DBus"),
                "/org/freedesktop/DBus",
                Some("org.freedesktop.DBus"),
                "NameHasOwner",
                &(self.name,),
            )
            .map_err(|e| format!("media_failed: {e}"))?;
        reply.body().deserialize().map_err(|e| format!("media_failed: {e}"))
    }

    fn call(&self, method: &str, uri: Option<&str>) -> Result<(), String> {
        let path = "/org/mpris/MediaPlayer2";
        let iface = Some("org.mpris.MediaPlayer2.Player");
        let r = match uri {
            Some(u) => self.conn.call_method(Some(self.name), path, iface, method, &(u,)),
            None => self.conn.call_method(Some(self.name), path, iface, method, &()),
        };
        r.map(|_| ()).map_err(|e| {
            let e = e.to_string();
            if e.contains("AppArmor") {
                // Spotify's snap only takes media calls from plainly
                // unconfined processes; a client started under another
                // AppArmor label (an agent shell, say) is refused.
                format!("media_failed: Spotify refused {method} (AppArmor): start Cachivache from the app menu")
            } else {
                format!("media_failed: Spotify did not take {method}: {e}")
            }
        })
    }

    fn status(&self) -> Option<String> {
        let reply = self
            .conn
            .call_method(
                Some(self.name),
                "/org/mpris/MediaPlayer2",
                Some("org.freedesktop.DBus.Properties"),
                "Get",
                &("org.mpris.MediaPlayer2.Player", "PlaybackStatus"),
            )
            .ok()?;
        let v: zbus::zvariant::OwnedValue = reply.body().deserialize().ok()?;
        String::try_from(v).ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;

    #[derive(Default)]
    struct Fake {
        fail_calls: AtomicBool,
        up_after: AtomicUsize, // running() returns true once this many checks have passed
        checks: AtomicUsize,
        calls: Mutex<Vec<(String, Option<String>)>>,
        /// Statuses reported in turn (the last repeats); empty: none.
        statuses: Mutex<Vec<&'static str>>,
    }

    impl Player for Fake {
        fn status(&self) -> Option<String> {
            let mut s = self.statuses.lock().unwrap();
            match s.len() {
                0 => None,
                1 => Some(s[0].to_string()),
                _ => Some(s.remove(0).to_string()),
            }
        }
        fn running(&self) -> Result<bool, String> {
            Ok(self.checks.fetch_add(1, Ordering::SeqCst) >= self.up_after.load(Ordering::SeqCst))
        }
        fn call(&self, method: &str, uri: Option<&str>) -> Result<(), String> {
            self.calls.lock().unwrap().push((method.into(), uri.map(String::from)));
            if self.fail_calls.load(Ordering::SeqCst) && method != "Pause" {
                return Err("media_failed: no reply in time".into());
            }
            Ok(())
        }
    }

    fn wait(run: &mut MediaRun) -> Result<&'static str, String> {
        let end = Instant::now() + Duration::from_secs(5);
        loop {
            if let Some(r) = run.poll() {
                return r;
            }
            assert!(Instant::now() < end, "never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    fn calls(f: &Fake) -> Vec<(String, Option<String>)> {
        f.calls.lock().unwrap().clone()
    }

    #[test]
    fn a_failed_request_ends_the_window_watch() {
        let f = Arc::new(Fake::default());
        f.fail_calls.store(true, Ordering::SeqCst);
        let watch = crate::hide::Watch::default();
        let mut r = MediaRun::start(f.clone(), Media::Play, false, Duration::ZERO).with_watch(Some(watch.clone()));
        assert!(wait(&mut r).is_err());
        assert!(watch.stopped());
    }

    #[test]
    fn a_vanished_worker_ends_the_window_watch() {
        let f = Arc::new(Fake::default());
        let watch = crate::hide::Watch::default();
        let mut r = MediaRun::start(f, Media::Play, false, Duration::ZERO).with_watch(Some(watch.clone()));
        let (_tx, rx) = mpsc::channel();
        drop(_tx);
        r.rx = rx;
        assert_eq!(r.poll(), Some(Err("media_failed: the music call ended".into())));
        assert!(watch.stopped());
    }

    #[test]
    fn a_played_request_keeps_the_window_watch() {
        let f = Arc::new(Fake::default());
        let watch = crate::hide::Watch::default();
        let mut r = MediaRun::start(f, Media::Play, false, Duration::ZERO).with_watch(Some(watch.clone()));
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert!(!watch.stopped());
    }

    #[test]
    fn a_running_player_gets_one_call() {
        let id = "37i9dQZF1DXcBWIGoYBM5M";
        for (op, m, uri) in [
            (Media::Play, "Play", None),
            (Media::Pause, "Pause", None),
            (Media::Toggle, "PlayPause", None),
            (Media::Next, "Next", None),
            (Media::Previous, "Previous", None),
            (
                Media::Open(format!("spotify:playlist:{id}")),
                "OpenUri",
                Some(format!("spotify:playlist:{id}")),
            ),
        ] {
            let f = Arc::new(Fake::default());
            let mut r = MediaRun::start(f.clone(), op, false, Duration::ZERO);
            assert_eq!(wait(&mut r), Ok("mpris"));
            assert_eq!(calls(&f), [(m.to_string(), uri)]);
        }
    }

    #[test]
    fn a_closed_player_fails_unless_it_was_just_launched() {
        let f = Arc::new(Fake::default());
        f.up_after.store(usize::MAX, Ordering::SeqCst);
        let mut r = MediaRun::start(f.clone(), Media::Next, false, START_WAIT);
        assert!(wait(&mut r).unwrap_err().contains("not running"));
        assert!(calls(&f).is_empty());

        let f = Arc::new(Fake::default());
        f.up_after.store(3, Ordering::SeqCst);
        let mut r = MediaRun::start(f.clone(), Media::Play, true, START_WAIT);
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert_eq!(calls(&f), [("Play".to_string(), None)]);

        let f = Arc::new(Fake::default());
        f.up_after.store(usize::MAX, Ordering::SeqCst);
        let mut r = MediaRun::start(f.clone(), Media::Play, true, Duration::from_millis(250));
        assert!(wait(&mut r).unwrap_err().contains("did not start"));
        assert!(calls(&f).is_empty(), "a late start never plays");
    }

    #[test]
    fn stop_before_the_call_plays_nothing_and_after_it_pauses() {
        let f = Arc::new(Fake::default());
        f.up_after.store(usize::MAX, Ordering::SeqCst);
        let mut r = MediaRun::start(f.clone(), Media::Play, true, START_WAIT);
        std::thread::sleep(Duration::from_millis(150));
        assert_eq!(r.cancel(), None);
        f.up_after.store(0, Ordering::SeqCst); // Spotify comes up after the Stop
        assert!(wait(&mut r).is_err());
        assert!(calls(&f).is_empty(), "nothing plays after Stop");

        let f = Arc::new(Fake::default());
        let mut r = MediaRun::start(f.clone(), Media::Play, false, Duration::ZERO);
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert_eq!(r.cancel(), None);
        assert_eq!(calls(&f), [("Play".to_string(), None), ("Pause".to_string(), None)]);

        let f = Arc::new(Fake::default());
        let mut r = MediaRun::start(f.clone(), Media::Toggle, false, Duration::ZERO);
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert_eq!(r.cancel(), None);
        assert_eq!(
            calls(&f),
            [("PlayPause".to_string(), None), ("Pause".to_string(), None)]
        );

        let f = Arc::new(Fake::default());
        let mut r = MediaRun::start(f.clone(), Media::Next, false, Duration::ZERO);
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert!(r.cancel().is_some(), "a skip can't be undone: say so");
        assert_eq!(calls(&f).len(), 1);
    }

    #[test]
    fn stop_after_an_unanswered_play_still_pauses() {
        let f = Arc::new(Fake::default());
        f.fail_calls.store(true, Ordering::SeqCst);
        let mut r = MediaRun::start(f.clone(), Media::Play, false, Duration::ZERO);
        assert!(wait(&mut r).is_err());
        assert_eq!(r.cancel(), None);
        assert_eq!(calls(&f), [("Play".to_string(), None), ("Pause".to_string(), None)]);
    }

    #[test]
    fn only_plays_may_start_the_app() {
        assert!(starts_app(&Media::Play) && starts_app(&Media::Toggle));
        assert!(starts_app(&Media::Open("spotify:track:0123456789abcdefghijkl".into())));
        for op in [Media::Pause, Media::Next, Media::Previous] {
            assert!(!starts_app(&op));
        }
    }

    #[test]
    fn a_just_started_player_is_asked_again_until_it_plays() {
        let f = Arc::new(Fake::default());
        *f.statuses.lock().unwrap() = vec!["Stopped", "Paused", "Playing"];
        let mut r = MediaRun::start(f.clone(), Media::Play, true, START_WAIT);
        assert_eq!(wait(&mut r), Ok("mpris"));
        let methods: Vec<String> = calls(&f).into_iter().map(|c| c.0).collect();
        assert_eq!(methods, ["Play", "Play", "Play"]);
    }

    #[test]
    fn an_already_running_player_is_not_pressed_twice() {
        let f = Arc::new(Fake::default());
        *f.statuses.lock().unwrap() = vec!["Paused"];
        let mut r = MediaRun::start(f.clone(), Media::Play, false, START_WAIT);
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert_eq!(calls(&f).len(), 1);
    }

    #[test]
    fn a_stop_while_settling_sends_no_more_plays_and_pauses() {
        let f = Arc::new(Fake::default());
        *f.statuses.lock().unwrap() = vec!["Stopped"];
        let mut r = MediaRun::start(f.clone(), Media::Play, true, START_WAIT);
        std::thread::sleep(Duration::from_millis(50));
        assert_eq!(r.cancel(), None);
        assert!(wait(&mut r).is_err());
        let methods: Vec<String> = calls(&f).into_iter().map(|c| c.0).collect();
        assert_eq!(methods.last().map(String::as_str), Some("Pause"));
        assert_eq!(methods.iter().filter(|m| *m == "Play").count(), 1);
    }
}
