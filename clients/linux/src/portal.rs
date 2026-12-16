//! xdg-desktop-portal rules for Wayland, pure so they are tested on any OS.
//! The D-Bus calls are in `portal_dbus` (Linux only).
//!
//! - ScreenCast: full screen is a monitor source; Private mode a window
//!   source, so the compositor streams that one window and nothing else.
//!   The user picks the source in the compositor's dialog.
//! - RemoteDesktop (drive mode): keyboard and pointer, in the same session
//!   as the screencast so absolute pointer positions map to the stream.
//! - GlobalShortcuts: the stop shortcut (see `monitor`).

use freefall_client_core::privacy::{TargetBinding, WindowInfo};

pub const DESTINATION: &str = "org.freedesktop.portal.Desktop";
pub const OBJECT: &str = "/org/freedesktop/portal/desktop";

/// ScreenCast source types.
pub const SOURCE_MONITOR: u32 = 1;
pub const SOURCE_WINDOW: u32 = 2;
/// RemoteDesktop device types.
pub const DEVICE_KEYBOARD: u32 = 1;
pub const DEVICE_POINTER: u32 = 2;
/// ScreenCast cursor mode: drawn into the frames (so the model sees it).
pub const CURSOR_EMBEDDED: u32 = 2;

pub fn source_type(private: bool) -> u32 {
    if private { SOURCE_WINDOW } else { SOURCE_MONITOR }
}

/// The Request object a portal call will answer on: the sender's unique
/// name without ':' and with '.' as '_', then the handle token.
pub fn request_path(unique_name: &str, token: &str) -> String {
    let sender = unique_name.trim_start_matches(':').replace('.', "_");
    format!("{OBJECT}/request/{sender}/{token}")
}

/// Request.Response codes.
pub fn response(code: u32) -> Result<(), String> {
    match code {
        0 => Ok(()),
        1 => Err("the user cancelled the portal dialog".into()),
        _ => Err("the portal request failed".into()),
    }
}

/// One PipeWire stream the portal started.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Stream {
    pub node: u32,
    /// Position in the compositor's logical space (monitor sources).
    pub position: Option<[i32; 2]>,
    pub size: Option<[i32; 2]>,
    pub source_type: Option<u32>,
}

impl Stream {
    /// `[x, y, w, h]` in logical points, from the stream properties (or the
    /// frame size when the compositor gives none).
    pub fn bounds(&self, frame: Option<[u32; 2]>) -> Option<[f64; 4]> {
        let [x, y] = self.position.unwrap_or([0, 0]);
        let [w, h] = match (self.size, frame) {
            (Some(s), _) => s,
            (None, Some(f)) => [f[0] as i32, f[1] as i32],
            (None, None) => return None,
        };
        (w > 0 && h > 0).then_some([x as f64, y as f64, w as f64, h as f64])
    }
}

/// The window list a Wayland session can offer: in Private mode the one
/// window the user picked for the target, filling the stream. Wayland does
/// not say which process owns that window; the binding is the user's pick.
pub fn private_window(stream: &Stream, target: TargetBinding, frame: Option<[u32; 2]>) -> Vec<WindowInfo> {
    match (stream.source_type, stream.bounds(frame)) {
        (Some(SOURCE_WINDOW), Some(b)) => vec![WindowInfo {
            owner: target,
            rect: [0.0, 0.0, b[2], b[3]],
            on_screen: true,
        }],
        _ => Vec::new(),
    }
}

/// How long the first capture waits for the compositor's first frame. PipeWire
/// starts streaming a moment after the portal session opens; without a wait the
/// first grab races it and fails ("no frame from the compositor yet").
pub const FIRST_FRAME_WAIT: std::time::Duration = std::time::Duration::from_secs(3);
const FIRST_FRAME_POLL: std::time::Duration = std::time::Duration::from_millis(20);

/// `latest()` now, or after waiting up to `wait` for the first value. Once a frame
/// has arrived the newest one is always kept, so later grabs return at once.
pub fn wait_for<T>(latest: impl Fn() -> Option<T>, wait: std::time::Duration) -> Option<T> {
    let deadline = std::time::Instant::now() + wait;
    loop {
        if let Some(v) = latest() {
            return Some(v);
        }
        if std::time::Instant::now() >= deadline {
            return None;
        }
        std::thread::sleep(FIRST_FRAME_POLL);
    }
}

/// A buffer timestamp older than this is not trusted as a production time.
pub const MAX_BUFFER_AGE: std::time::Duration = std::time::Duration::from_secs(10);

/// When the compositor produced a stream buffer, as an `Instant`, from its
/// PipeWire header `pts` (nanoseconds on CLOCK_MONOTONIC, the clock `Instant`
/// uses on Linux). Read `now` before `now_ns`, so a delay between the two
/// reads only makes the buffer look older (fails closed). None when the
/// timestamp is missing (0), in the future, or older than `MAX_BUFFER_AGE`:
/// another clock, or a value that cannot be trusted, so the frame's age is
/// unknown and it proves nothing about freshness.
pub fn produced_at(pts_ns: i64, now_ns: i64, now: std::time::Instant) -> Option<std::time::Instant> {
    if pts_ns <= 0 || pts_ns > now_ns {
        return None;
    }
    let age = std::time::Duration::from_nanos((now_ns - pts_ns) as u64);
    if age > MAX_BUFFER_AGE {
        return None;
    }
    now.checked_sub(age)
}

/// CLOCK_MONOTONIC now, in nanoseconds.
#[cfg(target_os = "linux")]
pub fn monotonic_ns() -> i64 {
    let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    // SAFETY: a valid pointer to a timespec; CLOCK_MONOTONIC always exists on Linux.
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    ts.tv_sec * 1_000_000_000 + ts.tv_nsec
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_buffer_timestamp_maps_to_when_its_pixels_were_produced() {
        use std::time::{Duration, Instant};
        let now = Instant::now();
        let now_ns = 50_000_000_000;
        // 30 ms old: produced 30 ms before now, however late it was copied.
        assert_eq!(
            produced_at(now_ns - 30_000_000, now_ns, now),
            now.checked_sub(Duration::from_millis(30))
        );
        assert_eq!(produced_at(now_ns, now_ns, now), Some(now));
        // `now` read first, then a 20 ms stall before `now_ns`: the buffer
        // looks 20 ms older than it is, never newer.
        let stalled = produced_at(now_ns - 30_000_000, now_ns + 20_000_000, now).unwrap();
        assert_eq!(now.duration_since(stalled), Duration::from_millis(50));
        // Missing, from the future or another clock, or too old: unknown age.
        assert_eq!(produced_at(0, now_ns, now), None);
        assert_eq!(produced_at(-5, now_ns, now), None);
        assert_eq!(produced_at(now_ns + 1, now_ns, now), None);
        assert_eq!(produced_at(1_765_900_000_000_000_000, now_ns, now), None); // realtime
        assert_eq!(produced_at(now_ns - 11_000_000_000, now_ns, now), None);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn the_monotonic_clock_matches_instant() {
        let a = monotonic_ns();
        let t = std::time::Instant::now();
        let b = monotonic_ns();
        // Read in pw.rs's order (Instant, then CLOCK_MONOTONIC): a pts taken
        // before `t` maps to no later than `t`.
        let p = produced_at(a, b, t).unwrap();
        assert!(p <= t);
        assert!(t.duration_since(p) <= std::time::Duration::from_nanos((b - a) as u64));
    }

    #[test]
    fn waits_for_the_first_frame_then_gives_up() {
        use std::cell::Cell;
        use std::time::Duration;
        // Arrives on the third poll.
        let calls = Cell::new(0);
        let got = wait_for(
            || {
                calls.set(calls.get() + 1);
                (calls.get() >= 3).then_some(7)
            },
            Duration::from_secs(2),
        );
        assert_eq!(got, Some(7));
        assert_eq!(calls.get(), 3);
        // Already there: no sleep.
        let start = std::time::Instant::now();
        assert_eq!(wait_for(|| Some(1), Duration::from_secs(2)), Some(1));
        assert!(start.elapsed() < Duration::from_millis(15));
        // Never arrives: None after the wait.
        let start = std::time::Instant::now();
        assert_eq!(wait_for(|| None::<u8>, Duration::from_millis(60)), None);
        assert!(start.elapsed() >= Duration::from_millis(60));
    }

    #[test]
    fn paths_codes_and_streams() {
        assert_eq!(
            request_path(":1.42", "ff_1"),
            "/org/freedesktop/portal/desktop/request/1_42/ff_1"
        );
        assert!(response(0).is_ok());
        assert!(response(1).unwrap_err().contains("cancelled"));
        assert!(response(2).is_err());
        assert_eq!(source_type(true), SOURCE_WINDOW);
        let monitor = Stream {
            node: 40,
            position: Some([1920, 0]),
            size: Some([2560, 1440]),
            source_type: Some(SOURCE_MONITOR),
        };
        assert_eq!(monitor.bounds(None), Some([1920.0, 0.0, 2560.0, 1440.0]));
        let t = TargetBinding { pid: 5, start_time: 6 };
        assert!(
            private_window(&monitor, t, None).is_empty(),
            "a monitor stream is never a Private-mode window"
        );
        let window = Stream {
            node: 41,
            position: None,
            size: None,
            source_type: Some(SOURCE_WINDOW),
        };
        assert_eq!(window.bounds(None), None);
        let w = private_window(&window, t, Some([800, 600]));
        assert_eq!(
            w,
            vec![WindowInfo {
                owner: t,
                rect: [0.0, 0.0, 800.0, 600.0],
                on_screen: true
            }]
        );
    }
}
