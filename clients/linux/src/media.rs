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
    /// The current track from `Metadata`, as [`Track`].
    fn track(&self) -> Result<Track, String> {
        Err("media_failed: this player cannot say what is playing".into())
    }
}

/// What `media now` reports (observed `now`). Text is capped and URLs are
/// https only, so the brain can put them on a card as they are.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Track {
    pub title: String,
    pub artists: Vec<String>,
    pub album: String,
    pub art_url: String,
    pub url: String,
}

impl Track {
    pub fn clean(self) -> Track {
        fn cut(s: &str, n: usize) -> String {
            let s: String = s.chars().filter(|c| !c.is_control()).collect();
            s.trim().chars().take(n).collect()
        }
        fn https(u: &str) -> String {
            if u.starts_with("https://") && u.len() <= 2000 && !u.chars().any(char::is_whitespace) {
                u.to_string()
            } else {
                String::new()
            }
        }
        Track {
            title: cut(&self.title, 200),
            artists: self
                .artists
                .iter()
                .map(|a| cut(a, 100))
                .filter(|a| !a.is_empty())
                .take(8)
                .collect(),
            album: cut(&self.album, 200),
            art_url: https(&self.art_url),
            url: https(&self.url),
        }
    }

    pub fn to_json(&self, status: Option<&str>) -> serde_json::Value {
        serde_json::json!({
            "status": status.unwrap_or("Unknown"),
            "title": self.title,
            "artists": self.artists,
            "album": self.album,
            "art_url": self.art_url,
            "url": self.url,
        })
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
        Media::Now => "Metadata",
    }
}

/// Ops that may start Spotify when it is not running. Pause and skips on a
/// closed app fail instead: starting it to pause would be odd.
pub fn starts_app(op: &Media) -> bool {
    matches!(op, Media::Play | Media::Toggle | Media::Open(_))
}

/// Whether starting the voice client should start the music app: only a
/// client that acts for real, and not when the user turned it off
/// (`CACHIVACHE_WARM_MUSIC=0`). A dry run starts nothing.
pub fn warms(acts: bool, setting: Option<&str>) -> bool {
    acts && !matches!(setting, Some("0" | "false" | "off" | "no"))
}

/// Start the music app out of sight when the voice client starts, so the
/// first "play" does not wait for it (17 Dec: 6.6 s of a 13 s request).
/// Nothing is played and nothing is sent to an app that is already running;
/// its window is minimised as it maps, like one started for a play.
///
/// Nobody asked for this launch, so it is stricter than a play: with no
/// working window watch the app stays closed (its window would show), and a
/// Stop pressed at any point before the launch means no launch. Returns the
/// watch of the app it started, for the caller to end on a later Stop.
pub fn warm(
    player: &dyn Player,
    stopped: &dyn Fn() -> bool,
    watch: impl FnOnce() -> Result<crate::hide::Watch, String>,
    launch: impl FnOnce() -> Result<(), String>,
) -> Result<Option<crate::hide::Watch>, String> {
    if stopped() || player.running()? || stopped() {
        return Ok(None);
    }
    // Before the launch, so the windows already open are known to be the user's.
    let watch =
        watch().map_err(|e| format!("Spotify not started ahead of time: its window could not be kept hidden: {e}"))?;
    if stopped() {
        watch.stop();
        return Ok(None);
    }
    if let Err(e) = launch() {
        watch.stop();
        return Err(format!("could not start Spotify ahead of time: {e}"));
    }
    Ok(Some(watch))
}

/// One `media` line in the background: waits for the player (when the caller
/// just launched it), then makes the call. A Stop before the call means it
/// never happens; a Stop after a play pauses again.
pub struct MediaRun {
    rx: mpsc::Receiver<(Result<&'static str, String>, Option<serde_json::Value>)>,
    observed: Option<serde_json::Value>,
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
            let out = if op == Media::Now {
                now(&*p)
            } else {
                (run(&*p, &op, launched, wait, &c, &a), None)
            };
            let _ = tx.send(out);
        });
        MediaRun {
            rx,
            observed: None,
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

/// `media now`: read only. A closed player is not an error: it reports
/// nothing playing (`now` null), so the card can say so.
fn now(p: &dyn Player) -> (Result<&'static str, String>, Option<serde_json::Value>) {
    match p.running() {
        Ok(false) => return (Ok("mpris"), Some(serde_json::json!({"now": null}))),
        Ok(true) => {}
        Err(e) => return (Err(e), None),
    }
    let status = p.status();
    match p.track() {
        Ok(t) => {
            let t = t.clean();
            let now = if t.title.is_empty() {
                serde_json::Value::Null
            } else {
                t.to_json(status.as_deref())
            };
            (Ok("mpris"), Some(serde_json::json!({ "now": now })))
        }
        Err(e) => (Err(e), None),
    }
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
            Ok((r, observed)) => {
                self.observed = observed;
                r
            }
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

    fn observed(&self) -> Option<serde_json::Value> {
        self.observed.clone()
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

    fn track(&self) -> Result<Track, String> {
        use std::collections::HashMap;
        use zbus::zvariant::{OwnedValue, Value};
        let reply = self
            .conn
            .call_method(
                Some(self.name),
                "/org/mpris/MediaPlayer2",
                Some("org.freedesktop.DBus.Properties"),
                "Get",
                &("org.mpris.MediaPlayer2.Player", "Metadata"),
            )
            .map_err(|e| format!("media_failed: Spotify did not say what is playing: {e}"))?;
        let v: OwnedValue = reply.body().deserialize().map_err(|e| format!("media_failed: {e}"))?;
        let map: HashMap<String, OwnedValue> =
            HashMap::try_from(v).map_err(|e| format!("media_failed: odd Metadata: {e}"))?;
        let text = |k: &str| -> String {
            map.get(k)
                .and_then(|v| match &**v {
                    Value::Str(s) => Some(s.to_string()),
                    _ => None,
                })
                .unwrap_or_default()
        };
        let artists = map
            .get("xesam:artist")
            .and_then(|v| match &**v {
                Value::Array(a) => Some(
                    a.iter()
                        .filter_map(|x| match x {
                            Value::Str(s) => Some(s.to_string()),
                            _ => None,
                        })
                        .collect(),
                ),
                _ => None,
            })
            .unwrap_or_default();
        Ok(Track {
            title: text("xesam:title"),
            artists,
            album: text("xesam:album"),
            art_url: text("mpris:artUrl"),
            url: text("xesam:url"),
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
        track: Mutex<Option<Track>>,
    }

    impl Player for Fake {
        fn track(&self) -> Result<Track, String> {
            self.track
                .lock()
                .unwrap()
                .clone()
                .ok_or_else(|| "media_failed: no reply".to_string())
        }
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

    fn closed() -> Fake {
        let f = Fake::default();
        f.up_after.store(usize::MAX, Ordering::SeqCst); // not running
        f
    }

    #[test]
    fn warming_starts_a_closed_player_hidden_and_plays_nothing() {
        let f = closed();
        let watch = crate::hide::Watch::default();
        let launched = AtomicBool::new(false);
        let started = warm(
            &f,
            &|| false,
            || Ok(watch.clone()),
            || {
                launched.store(true, Ordering::SeqCst);
                Ok(())
            },
        );
        assert!(started.unwrap().is_some());
        assert!(launched.load(Ordering::SeqCst) && !watch.stopped());
        assert!(calls(&f).is_empty(), "warming must never play, pause or open anything");
    }

    #[test]
    fn warming_leaves_a_running_player_and_its_windows_alone() {
        let f = Fake::default(); // running at the first check
        let started = warm(
            &f,
            &|| false,
            || panic!("no window watch for an app the user already has open"),
            || panic!("no second launch"),
        );
        assert!(started.unwrap().is_none());
        assert!(calls(&f).is_empty());
    }

    #[test]
    fn a_failed_warm_launch_ends_its_window_watch() {
        let f = closed();
        let watch = crate::hide::Watch::default();
        let r = warm(
            &f,
            &|| false,
            || Ok(watch.clone()),
            || Err("unknown_app: Spotify".into()),
        );
        assert!(r.err().unwrap().contains("ahead of time"));
        assert!(
            watch.stopped(),
            "a watch left running could minimise a window the user opens"
        );
    }

    #[test]
    fn warming_never_launches_when_the_window_cannot_be_kept_hidden() {
        // Codex on #457: no X display, or the window list unreadable. A
        // play the user asked for still starts the app; this launch does not.
        let f = closed();
        let r = warm(
            &f,
            &|| false,
            || Err("no display".into()),
            || panic!("a visible Spotify nobody asked for"),
        );
        assert!(r.err().unwrap().contains("could not be kept hidden"));
    }

    #[test]
    fn a_stop_while_the_player_is_probed_means_no_launch() {
        /// A player whose probe blocks until the test lets it go.
        struct Slow(Fake, Mutex<mpsc::Receiver<()>>);
        impl Player for Slow {
            fn track(&self) -> Result<Track, String> {
                self.0.track()
            }
            fn status(&self) -> Option<String> {
                self.0.status()
            }
            fn running(&self) -> Result<bool, String> {
                let _ = self.1.lock().unwrap().recv();
                self.0.running()
            }
            fn call(&self, method: &str, uri: Option<&str>) -> Result<(), String> {
                self.0.call(method, uri)
            }
        }
        let (go, gate) = mpsc::channel();
        let stop = Arc::new(AtomicBool::new(false));
        let s = stop.clone();
        let worker = std::thread::spawn(move || {
            let p = Slow(closed(), Mutex::new(gate));
            warm(
                &p,
                &|| s.load(Ordering::SeqCst),
                || panic!("no watch after a Stop"),
                || panic!("no launch after a Stop"),
            )
            .map(|w| w.is_some())
        });
        stop.store(true, Ordering::SeqCst); // Stop lands while running() is out
        go.send(()).unwrap();
        assert_eq!(worker.join().unwrap(), Ok(false));
    }

    #[test]
    fn a_stop_while_the_watch_is_set_up_ends_it_and_launches_nothing() {
        let f = closed();
        let watch = crate::hide::Watch::default();
        let stop = AtomicBool::new(false);
        let r = warm(
            &f,
            &|| stop.load(Ordering::SeqCst),
            || {
                stop.store(true, Ordering::SeqCst);
                Ok(watch.clone())
            },
            || panic!("no launch after a Stop"),
        );
        assert!(r.unwrap().is_none() && watch.stopped());
    }

    #[test]
    fn only_an_acting_client_warms_and_the_user_can_turn_it_off() {
        assert!(warms(true, None) && warms(true, Some("1")));
        assert!(!warms(false, None), "a dry run starts no app");
        for off in ["0", "false", "off", "no"] {
            assert!(!warms(true, Some(off)));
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

    #[test]
    fn now_reports_the_track_and_changes_nothing() {
        let f = Arc::new(Fake::default());
        *f.statuses.lock().unwrap() = vec!["Playing"];
        *f.track.lock().unwrap() = Some(Track {
            title: "God Gave Me Feet For Dancing\n".into(),
            artists: vec!["Ezra Collective".into(), "".into()],
            album: "Dance, No One's Watching".into(),
            art_url: "https://i.scdn.co/image/ab67".into(),
            url: "javascript:alert(1)".into(),
        });
        let mut r = MediaRun::start(f.clone(), Media::Now, false, Duration::ZERO);
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert!(calls(&f).is_empty(), "reading what plays presses nothing");
        assert_eq!(
            r.observed(),
            Some(serde_json::json!({"now": {
                "status": "Playing",
                "title": "God Gave Me Feet For Dancing",
                "artists": ["Ezra Collective"],
                "album": "Dance, No One's Watching",
                "art_url": "https://i.scdn.co/image/ab67",
                "url": "",
            }}))
        );
        assert_eq!(r.cancel(), None);
        assert!(calls(&f).is_empty(), "nothing to undo");
    }

    #[test]
    fn now_with_spotify_closed_or_no_track_is_nothing_playing() {
        let f = Arc::new(Fake::default());
        f.up_after.store(usize::MAX, Ordering::SeqCst);
        let mut r = MediaRun::start(f.clone(), Media::Now, false, Duration::ZERO);
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert_eq!(r.observed(), Some(serde_json::json!({"now": null})));

        let f = Arc::new(Fake::default());
        *f.track.lock().unwrap() = Some(Track::default());
        let mut r = MediaRun::start(f.clone(), Media::Now, false, Duration::ZERO);
        assert_eq!(wait(&mut r), Ok("mpris"));
        assert_eq!(r.observed(), Some(serde_json::json!({"now": null})));
    }
}
