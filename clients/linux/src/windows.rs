//! Top-level windows as X11 lists them, and which of them a Private-mode
//! frame may be built from. Pure: the X11 backend fills `X11Window` from
//! `_NET_CLIENT_LIST_STACKING` (or the root's children without a window
//! manager), `_NET_WM_PID`, the geometry and the map state.

use std::collections::HashMap;
use std::time::{Duration, Instant};

use freefall_client_core::privacy::{ProcessProbe, TargetBinding, WindowInfo};

#[derive(Debug, Clone, PartialEq)]
pub struct X11Window {
    /// The client window (holds `_NET_WM_PID`).
    pub id: u32,
    /// Its top-level ancestor (the window manager's frame, or the window
    /// itself without one). Composite names a pixmap for this one.
    pub frame: u32,
    pub pid: Option<u32>,
    /// Client area in root coordinates (no decorations: the WM draws those).
    pub rect: [i32; 4],
    /// Client origin inside the frame.
    pub offset: [i32; 2],
    pub viewable: bool,
    /// `_NET_WM_STATE_HIDDEN` (minimized).
    pub hidden: bool,
}

/// A window with its owning app instance (pid plus /proc start time).
#[derive(Debug, Clone, PartialEq)]
pub struct Owned {
    pub win: X11Window,
    pub owner: TargetBinding,
}

/// Windows with a pid whose process still exists; bottom to top.
pub fn owned(windows: &[X11Window], probe: &dyn ProcessProbe) -> Vec<Owned> {
    windows
        .iter()
        .filter_map(|w| {
            let pid = w.pid?;
            let start_time = probe.start_time(pid)?;
            Some(Owned {
                win: w.clone(),
                owner: TargetBinding { pid, start_time },
            })
        })
        .collect()
}

pub fn infos(owned: &[Owned]) -> Vec<WindowInfo> {
    owned
        .iter()
        .map(|o| WindowInfo {
            owner: o.owner,
            rect: o.win.rect.map(|v| v as f64),
            on_screen: o.win.viewable && !o.win.hidden,
        })
        .collect()
}

/// The listing for Private mode: a window of `target` counts as on screen
/// only when `painted(frame)` says the app drew all of it since its pixmap
/// was made (see [`PaintTracker`]). Until then no frame shows it.
pub fn private_infos(owned: &[Owned], target: Option<TargetBinding>, painted: impl Fn(u32) -> bool) -> Vec<WindowInfo> {
    let mut out = infos(owned);
    if let Some(target) = target {
        for (info, o) in out.iter_mut().zip(owned) {
            if o.owner == target && !painted(o.win.frame) {
                info.on_screen = false;
            }
        }
    }
    out
}

fn clip(a: [f64; 4], b: [f64; 4]) -> Option<[f64; 4]> {
    let x1 = a[0].max(b[0]);
    let y1 = a[1].max(b[1]);
    let x2 = (a[0] + a[2]).min(b[0] + b[2]);
    let y2 = (a[1] + a[3]).min(b[1] + b[3]);
    (x2 > x1 && y2 > y1).then_some([x1, y1, x2 - x1, y2 - y1])
}

/// The target's windows a Private-mode frame is built from, bottom to top.
/// Every rect in `keep` must be one of them (clipped to the display), and
/// only windows owned by `target` are ever returned. Anything else is an
/// error: the frame is not built (fail closed).
pub fn private_sources(
    owned: &[Owned],
    target: TargetBinding,
    keep: &[[f64; 4]],
    display: [f64; 4],
) -> Result<Vec<X11Window>, String> {
    let mine: Vec<&Owned> = owned
        .iter()
        .filter(|o| o.owner == target && o.win.viewable && !o.win.hidden)
        .collect();
    let mut out: Vec<X11Window> = Vec::new();
    for k in keep {
        let found = mine
            .iter()
            .find(|o| clip(o.win.rect.map(|v| v as f64), display).is_some_and(|r| r == *k))
            .ok_or("a planned window is no longer the target's")?;
        if !out.iter().any(|w| w.id == found.win.id) {
            out.push(found.win.clone());
        }
    }
    if out.is_empty() {
        return Err("no target window".into());
    }
    // Keep the stacking order of the listing (bottom first).
    out.sort_by_key(|w| owned.iter().position(|o| o.win.id == w.id));
    Ok(out)
}

/// Whether each redirected top-level frame holds only its app's own pixels.
///
/// When Composite first redirects a window, or reallocates its pixmap (map
/// after a minimize, resize), the server seeds the pixmap from the screen,
/// other windows stacked on top included. A frame may use the window only
/// after the Damage extension has reported drawing, made after that moment,
/// that covers the whole client area. Until then the window counts as not
/// on screen, so Private mode sends no frame of it.
#[derive(Debug, Default)]
pub struct PaintTracker {
    frames: HashMap<u32, Paint>,
}

#[derive(Debug, Clone, PartialEq)]
struct Paint {
    /// The app's own (client) window inside the frame.
    window: u32,
    /// Client area inside the frame, `[x, y, w, h]`.
    client: [i32; 4],
    /// Frame size when tracking started, then from the last ConfigureNotify.
    size: [i32; 2],
    /// The parts of the client area no drawing has covered since the last
    /// reset (disjoint rectangles). Painted once none is left: a bounding
    /// box of the damage would count two drawn corners as the whole window.
    missing: Vec<[i32; 4]>,
    painted: bool,
    /// The pixmap is new (redirect, map, resize): the server fills it with
    /// whatever was on screen there, other apps included, and reports that
    /// as damage. Damage counts only once `settle` has run after a sync.
    seeding: bool,
    /// When `settle` last asked the app to repaint.
    asked: Option<Instant>,
    /// Nothing in the pixmap can be another app's: the part of the first
    /// seed that was not the target's own on-screen pixels was filled black
    /// while the server was grabbed. A later pixmap (map, resize) was seeded
    /// when we could not look, so `settle` fills all of it.
    trusted: bool,
}

/// The parts of `client` (root coordinates) not showing on screen: off
/// `screen`, or under any window in `above`. The server seeds a newly
/// redirected pixmap from the screen, so those parts of it hold other apps'
/// pixels (or nothing defined) until the app draws them.
pub fn hidden_parts(client: [i32; 4], screen: [i32; 4], above: &[[i32; 4]]) -> Vec<[i32; 4]> {
    let mut visible: Vec<[i32; 4]> = intersect(client, screen).into_iter().collect();
    for a in above {
        visible = visible.into_iter().flat_map(|v| subtract(v, *a)).collect();
    }
    let mut hidden = vec![client];
    for v in &visible {
        hidden = hidden.into_iter().flat_map(|h| subtract(h, *v)).collect();
    }
    hidden
}

fn intersect(a: [i32; 4], b: [i32; 4]) -> Option<[i32; 4]> {
    let (x1, y1) = (a[0].max(b[0]), a[1].max(b[1]));
    let (x2, y2) = ((a[0] + a[2]).min(b[0] + b[2]), (a[1] + a[3]).min(b[1] + b[3]));
    (x1 < x2 && y1 < y2).then_some([x1, y1, x2 - x1, y2 - y1])
}

/// What `settle` asks the caller to do for one window.
#[derive(Debug, Clone, PartialEq)]
pub struct Settled {
    pub frame: u32,
    /// The app's window: clear it with exposures so the app repaints.
    pub window: u32,
    /// Fill this client area (frame coordinates) black first: its pixmap was
    /// seeded from the screen while nobody could check what was there.
    pub fill: Option<[i32; 4]>,
}

/// More pieces than this and the window waits for a fresh repaint instead
/// (fail closed): a flood of tiny draws should not cost unbounded memory.
const MAX_MISSING: usize = 4096;

/// `r` minus `d`, as up to four disjoint rectangles `[x, y, w, h]`.
fn subtract(r: [i32; 4], d: [i32; 4]) -> Vec<[i32; 4]> {
    let (rx2, ry2) = (r[0] + r[2], r[1] + r[3]);
    let (dx2, dy2) = (d[0] + d[2], d[1] + d[3]);
    let (ix1, iy1, ix2, iy2) = (r[0].max(d[0]), r[1].max(d[1]), rx2.min(dx2), ry2.min(dy2));
    if d[2] <= 0 || d[3] <= 0 || ix1 >= ix2 || iy1 >= iy2 {
        return vec![r];
    }
    let mut out = Vec::with_capacity(4);
    // Above and below the overlap (full width), then left and right of it.
    if r[1] < iy1 {
        out.push([r[0], r[1], r[2], iy1 - r[1]]);
    }
    if iy2 < ry2 {
        out.push([r[0], iy2, r[2], ry2 - iy2]);
    }
    if r[0] < ix1 {
        out.push([r[0], iy1, ix1 - r[0], iy2 - iy1]);
    }
    if ix2 < rx2 {
        out.push([ix2, iy1, rx2 - ix2, iy2 - iy1]);
    }
    out
}

impl PaintTracker {
    pub fn tracked(&self, frame: u32) -> bool {
        self.frames.contains_key(&frame)
    }

    /// Start tracking a frame right after redirecting it (and creating its
    /// Damage object). `window` is the app's window in it, at `client`
    /// relative to the frame; `size` is the frame's geometry, so the first
    /// resize already counts.
    pub fn track(&mut self, frame: u32, window: u32, client: [i32; 4], size: [i32; 2]) {
        self.frames.insert(
            frame,
            Paint {
                window,
                client,
                size,
                missing: vec![client],
                painted: false,
                seeding: true,
                asked: None,
                trusted: true,
            },
        );
    }

    pub fn forget(&mut self, frame: u32) {
        self.frames.remove(&frame);
    }

    fn reset(p: &mut Paint) {
        p.trusted = false;
        p.missing = vec![p.client];
        p.painted = false;
        p.seeding = true;
    }

    /// Call after a round trip with every event before it applied: the
    /// seed copy of any new pixmap has been reported (and ignored) by then.
    /// From now on damage is the app drawing. Returns the app windows to
    /// ask for a full repaint (an Expose), since an idle app draws nothing.
    /// For each: fill it black if asked, clear what the frame's Damage
    /// object has accumulated (so every later draw is reported), then ask the
    /// app to repaint.
    pub fn settle(&mut self) -> Vec<Settled> {
        let now = Instant::now();
        let mut repaint = Vec::new();
        for (frame, p) in self.frames.iter_mut().filter(|(_, p)| p.seeding) {
            p.seeding = false;
            p.asked = Some(now);
            repaint.push(Settled {
                frame: *frame,
                window: p.window,
                fill: (!p.trusted).then_some(p.client),
            });
            p.trusted = true;
        }
        repaint
    }

    /// A frame was asked to repaint less than `wait` ago and has not yet.
    pub fn awaiting_repaint(&self, wait: Duration) -> bool {
        self.frames
            .values()
            .any(|p| !p.painted && p.asked.is_some_and(|t| t.elapsed() < wait))
    }

    /// The listing saw the client area at `client`: a move or resize inside
    /// the frame means a new pixmap and a fresh wait.
    pub fn update_client(&mut self, frame: u32, client: [i32; 4]) {
        if let Some(p) = self.frames.get_mut(&frame)
            && p.client != client
        {
            p.client = client;
            Self::reset(p);
        }
    }

    /// DamageNotify with `area` relative to the frame.
    pub fn on_damage(&mut self, frame: u32, area: [i32; 4]) {
        if let Some(p) = self.frames.get_mut(&frame)
            && !p.seeding
        {
            p.missing = p.missing.iter().flat_map(|r| subtract(*r, area)).collect();
            if p.missing.len() > MAX_MISSING {
                // Too fragmented to follow: start over and wait for a repaint
                // that covers everything (seeding, so `settle` asks for one).
                Self::reset(p);
            }
            p.painted = p.missing.is_empty();
        }
    }

    /// MapNotify or UnmapNotify: the pixmap is new or gone.
    pub fn on_map_change(&mut self, frame: u32) {
        if let Some(p) = self.frames.get_mut(&frame) {
            Self::reset(p);
        }
    }

    /// ConfigureNotify: a new size means a new pixmap; a move does not.
    pub fn on_configure(&mut self, frame: u32, width: i32, height: i32) {
        if let Some(p) = self.frames.get_mut(&frame) {
            if p.size != [width, height] {
                Self::reset(p);
            }
            p.size = [width, height];
        }
    }

    pub fn painted(&self, frame: u32) -> bool {
        self.frames.get(&frame).is_some_and(|p| p.painted)
    }

    /// Pixels read per frame, kept only for frames still painted. Called after
    /// the events that arrived during the read are applied: a resize or remap
    /// between the check and the read means the read may hold a seed copy.
    pub fn keep_painted<T>(&self, reads: Vec<(u32, T)>) -> Vec<T> {
        reads
            .into_iter()
            .filter(|(frame, _)| self.painted(*frame))
            .map(|(_, r)| r)
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    #[test]
    fn a_window_counts_only_after_damage_covers_it_and_again_after_map_or_resize() {
        let mut t = PaintTracker::default();
        assert!(!t.painted(7), "untracked is never painted");
        t.on_damage(7, [0, 0, 100, 100]);
        assert!(!t.painted(7), "damage before tracking does not count");
        t.track(7, 70, [0, 20, 400, 300], [400, 320]);
        assert!(!t.painted(7), "freshly redirected: seeded from the screen");
        t.on_damage(7, [0, 0, 400, 320]);
        assert!(!t.painted(7), "the seed copy's damage is not the app drawing");
        assert_eq!(
            t.settle().iter().map(|s| (s.frame, s.window)).collect::<Vec<_>>(),
            vec![(7, 70)],
            "ask the app to repaint"
        );
        assert!(t.settle().is_empty(), "once");
        t.on_damage(7, [0, 20, 400, 150]);
        assert!(!t.painted(7), "half the client area drawn");
        t.on_damage(7, [0, 170, 400, 150]);
        assert!(t.painted(7), "the whole client area drawn");
        t.on_configure(7, 400, 320);
        t.on_configure(7, 400, 320);
        assert!(t.painted(7), "a move or a repeated size keeps it");
        t.on_configure(7, 500, 320);
        assert!(!t.painted(7), "resized: new pixmap");
        t.on_damage(7, [0, 0, 500, 320]);
        assert!(!t.painted(7), "the resized pixmap's seed");
        assert_eq!(t.settle()[0].window, 70);
        t.on_damage(7, [0, 0, 500, 320]);
        assert!(t.painted(7));
        t.on_map_change(7);
        assert!(!t.painted(7), "remapped after a minimize");
        t.on_damage(7, [0, 0, 500, 320]);
        assert!(!t.painted(7), "the remapped pixmap's seed");
        t.settle();
        t.on_damage(7, [0, 0, 500, 320]);
        t.update_client(7, [0, 20, 400, 300]);
        assert!(t.painted(7), "same client area");
        t.update_client(7, [0, 20, 410, 300]);
        assert!(!t.painted(7), "client area changed");
        t.on_damage(7, [0, 0, 500, 320]);
        assert!(!t.painted(7), "seeding again until the next settle");
        t.forget(7);
        assert!(!t.tracked(7));
    }

    #[test]
    fn only_drawing_that_covers_every_pixel_paints_a_window() {
        let mut t = PaintTracker::default();
        t.track(7, 70, [0, 0, 300, 200], [300, 200]);
        t.settle();
        // Two opposite corners: their bounding box is the whole window.
        t.on_damage(7, [0, 0, 1, 1]);
        t.on_damage(7, [299, 199, 1, 1]);
        assert!(!t.painted(7), "two drawn corners are not a repaint");
        // Everything but a one-pixel hole, in pieces.
        t.on_damage(7, [0, 0, 300, 100]);
        t.on_damage(7, [0, 100, 150, 100]);
        t.on_damage(7, [151, 100, 149, 100]);
        assert!(!t.painted(7), "a one-pixel column is still the seed");
        t.on_damage(7, [150, 150, 1, 50]);
        assert!(!t.painted(7), "half of that column");
        t.on_damage(7, [150, 100, 1, 50]);
        assert!(t.painted(7), "every pixel drawn");
        // Damage outside the client area (the frame's title bar) never counts.
        t.update_client(7, [0, 20, 300, 180]);
        t.settle();
        t.on_damage(7, [0, 0, 300, 20]);
        assert!(!t.painted(7));
        t.on_damage(7, [-10, 10, 400, 300]);
        assert!(t.painted(7), "one draw over all of it");
    }

    #[test]
    fn the_hidden_parts_are_off_screen_or_under_a_window_above() {
        let area = |v: &[[i32; 4]]| v.iter().map(|r| r[2] as i64 * r[3] as i64).sum::<i64>();
        let screen = [0, 0, 1280, 800];
        assert!(
            hidden_parts([100, 100, 300, 200], screen, &[]).is_empty(),
            "fully visible"
        );
        // The cover from the Xvfb test: 250x150 of the window is under it.
        let under = hidden_parts([880, 480, 300, 200], screen, &[[930, 530, 300, 200]]);
        assert_eq!(area(&under), 250 * 150);
        // Off the right edge and under a window: both hidden.
        let both = hidden_parts([1200, 0, 200, 100], screen, &[[1200, 0, 10, 10]]);
        assert_eq!(area(&both), 120 * 100 + 10 * 10);
        assert_eq!(
            hidden_parts([0, 0, 50, 50], screen, &[[-10, -10, 100, 100]]),
            vec![[0, 0, 50, 50]]
        );
    }

    #[test]
    fn only_a_pixmap_seeded_unseen_is_filled_before_the_repaint() {
        let mut t = PaintTracker::default();
        t.track(7, 70, [0, 20, 300, 200], [300, 220]);
        let first = t.settle();
        assert_eq!(
            first,
            vec![Settled {
                frame: 7,
                window: 70,
                fill: None
            }],
            "filled under the grab"
        );
        t.on_configure(7, 320, 220);
        let resized = t.settle();
        assert_eq!(resized[0].fill, Some([0, 20, 300, 200]), "seeded while nobody looked");
        t.update_client(7, [0, 20, 320, 200]);
        assert_eq!(t.settle()[0].fill, Some([0, 20, 320, 200]));
        assert!(t.settle().is_empty());
    }

    #[test]
    fn subtracting_rectangles_keeps_exactly_the_rest() {
        let area = |v: &[[i32; 4]]| v.iter().map(|r| r[2] as i64 * r[3] as i64).sum::<i64>();
        let r = [10, 10, 100, 50];
        assert_eq!(subtract(r, [0, 0, 5, 5]), vec![r], "apart");
        assert_eq!(subtract(r, [10, 10, 0, 50]), vec![r], "empty");
        assert!(subtract(r, [0, 0, 200, 200]).is_empty(), "covered");
        let inner = subtract(r, [50, 20, 10, 10]);
        assert_eq!((inner.len(), area(&inner)), (4, 5000 - 100), "a hole in the middle");
        let edge = subtract(r, [100, 0, 50, 100]);
        assert_eq!(edge, vec![[10, 10, 90, 50]], "the right end cut off");
    }

    #[test]
    fn a_listing_waits_only_for_a_repaint_it_just_asked_for() {
        let mut t = PaintTracker::default();
        let wait = Duration::from_millis(200);
        t.track(7, 70, [0, 0, 100, 100], [100, 100]);
        assert!(!t.awaiting_repaint(wait), "not asked yet: still seeding");
        t.settle();
        assert!(t.awaiting_repaint(wait), "asked, not yet drawn");
        t.on_damage(7, [0, 0, 100, 100]);
        assert!(!t.awaiting_repaint(wait), "drawn");
        t.on_map_change(7);
        t.settle();
        std::thread::sleep(wait);
        assert!(
            !t.awaiting_repaint(wait),
            "an app that never repaints is not waited on again"
        );
        assert!(!t.painted(7));
    }

    #[test]
    fn a_resize_right_after_tracking_unpaints_and_drops_what_was_read() {
        let mut t = PaintTracker::default();
        t.track(7, 70, [0, 20, 400, 300], [400, 320]);
        t.track(8, 80, [0, 0, 200, 100], [200, 100]);
        let mut asked: Vec<(u32, u32)> = t.settle().iter().map(|s| (s.frame, s.window)).collect();
        asked.sort();
        assert_eq!(asked, vec![(7, 70), (8, 80)]);
        t.on_damage(7, [0, 0, 400, 320]);
        t.on_damage(8, [0, 0, 200, 100]);
        assert!(t.painted(7) && t.painted(8));
        // The first ConfigureNotify since tracking already carries a new size.
        t.on_configure(7, 500, 320);
        assert!(!t.painted(7), "resized right after tracking: new pixmap");
        // Pixels read before that event was applied are dropped.
        assert_eq!(t.keep_painted(vec![(7, "seven"), (8, "eight")]), vec!["eight"]);
    }

    #[test]
    fn no_frame_is_sent_after_a_resize_right_after_tracking() {
        use freefall_client_core::fakes::{self, FakeCapture};
        use freefall_client_core::privacy::CaptureScope;
        use freefall_client_core::transport::{Transport, mem_pair};
        use freefall_client_core::{Client, ClientConfig};
        use std::time::Duration;

        let target = TargetBinding {
            pid: 10,
            start_time: 100,
        };
        let probe = Probe(HashMap::from([(10, 100)]));
        let owned = owned(&[win(1, Some(10), [100, 100, 400, 300])], &probe);
        let frame = owned[0].win.frame;
        let mut paint = PaintTracker::default();
        paint.track(frame, 1, [0, 0, 400, 300], [400, 300]);
        paint.settle();
        paint.on_damage(frame, [0, 0, 400, 300]);
        paint.on_configure(frame, 500, 300);

        let (mut backends, _) = fakes::backends(Some(target));
        let mut capture = FakeCapture::new();
        capture.owner = Some(target);
        capture.windows = private_infos(&owned, Some(target), |f| paint.painted(f));
        let grabs = capture.grabs.clone();
        backends.capture = Box::new(capture);
        let (client_end, mut brain) = mem_pair();
        let created = r#"{"type":"session.created","id":"e","session":"s_1","ts":1.0,"data":{"session":"s_1","brain":"freefall/0.2"}}"#;
        brain.send_text(created.into()).unwrap();
        let mut cfg = ClientConfig::new("freefall-linux");
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: target,
            name: "app".into(),
        };
        let mut c = Client::new(cfg, client_end, backends);
        c.start(Duration::from_secs(1)).unwrap();
        assert!(
            !c.capture_once().unwrap(),
            "the resized window is not painted: no frame"
        );
        assert_eq!(*grabs.borrow(), 0, "nothing was grabbed or sent");

        // Once the seed is settled and the app has drawn the new pixmap,
        // the window shows again.
        paint.on_damage(frame, [0, 0, 500, 300]);
        assert!(!private_infos(&owned, Some(target), |f| paint.painted(f))[0].on_screen);
        paint.settle();
        paint.on_damage(frame, [0, 0, 500, 300]);
        assert!(private_infos(&owned, Some(target), |f| paint.painted(f))[0].on_screen);
    }

    struct Probe(HashMap<u32, u64>);
    impl ProcessProbe for Probe {
        fn start_time(&self, pid: u32) -> Option<u64> {
            self.0.get(&pid).copied()
        }
    }

    fn win(id: u32, pid: Option<u32>, rect: [i32; 4]) -> X11Window {
        X11Window {
            id,
            frame: id + 1000,
            pid,
            rect,
            offset: [0, 0],
            viewable: true,
            hidden: false,
        }
    }

    #[test]
    fn owners_need_a_live_process_and_private_sources_are_the_targets_only() {
        let probe = Probe(HashMap::from([(10, 100), (20, 200)]));
        let mut minimized = win(4, Some(10), [0, 0, 50, 50]);
        minimized.hidden = true;
        let list = vec![
            win(1, Some(10), [100, 100, 400, 300]),
            win(2, Some(20), [100, 100, 400, 300]), // another app, same rect, above
            win(3, None, [0, 0, 1920, 1080]),       // no pid: never an owner
            win(5, Some(30), [0, 0, 10, 10]),       // process gone
            minimized,
            win(6, Some(10), [1800, 0, 400, 300]), // crosses the display edge
        ];
        let owned = owned(&list, &probe);
        assert_eq!(owned.iter().map(|o| o.win.id).collect::<Vec<_>>(), vec![1, 2, 4, 6]);
        let infos = infos(&owned);
        assert!(!infos[2].on_screen);
        let target = TargetBinding {
            pid: 10,
            start_time: 100,
        };
        let display = [0.0, 0.0, 1920.0, 1080.0];
        let keep = [[100.0, 100.0, 400.0, 300.0], [1800.0, 0.0, 120.0, 300.0]];
        let src = private_sources(&owned, target, &keep, display).unwrap();
        assert_eq!(src.iter().map(|w| w.id).collect::<Vec<_>>(), vec![1, 6]);
        // A rect that is no longer the target's: no frame.
        assert!(private_sources(&owned, target, &[[0.0, 0.0, 50.0, 50.0]], display).is_err());
        // A reused pid is another app instance.
        let reused = TargetBinding {
            pid: 10,
            start_time: 999,
        };
        assert!(private_sources(&owned, reused, &keep[..1], display).is_err());
        assert!(private_sources(&owned, target, &[], display).is_err());
    }
}
