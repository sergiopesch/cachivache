//! The real Linux backends against Xvfb, at-spi2-core and two GTK fixture
//! windows (one the target, one another app stacked over it). Run by
//! `clients/linux/scripts/e2e.sh`, which starts all of that on a Linux
//! machine (CI: ubuntu-latest). Skipped unless FREEFALL_LINUX_E2E=1, and
//! compiled only on Linux.
//!
//! Everything happens on the virtual X server: nothing on a real screen is
//! captured, and XTest only types into Xvfb.

#![cfg(target_os = "linux")]

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use freefall_client_core::backend::{Accessibility, AxAction, Capture, Input};
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::{CaptureScope, ProcessProbe, TargetBinding, element_table, plan_capture};
use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::{self, Args, FAKE_TARGET, RunHooks};
use freefall_client_core::safety::{EVENT_TAG, UserEventKind};
use freefall_linux::atspi_dbus::DbusSource;
use freefall_linux::ax::AtspiAx;
use freefall_linux::monitor::ChannelMonitor;
use freefall_linux::proc::ProcProbe;
use freefall_linux::x11::{X11, X11Capture, XTestInput, start_monitor};
use serde_json::Value;

fn enabled() -> bool {
    if std::env::var("FREEFALL_LINUX_E2E").as_deref() == Ok("1") {
        return true;
    }
    eprintln!("skipped: run clients/linux/scripts/e2e.sh (sets FREEFALL_LINUX_E2E=1)");
    false
}

fn status(var: &str) -> Value {
    let path = std::env::var(var).unwrap_or_else(|_| panic!("{var} not set"));
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn wait_for(what: &str, mut ok: impl FnMut() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if ok() {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("timed out waiting for {what}");
}

fn binding(var: &str) -> TargetBinding {
    let pid = status(var)["pid"].as_u64().unwrap() as u32;
    TargetBinding {
        pid,
        start_time: ProcProbe.start_time(pid).expect("fixture is running"),
    }
}

fn is_red(p: &[u8]) -> bool {
    p[0] > 150 && p[1] < 100 && p[2] < 100
}

#[test]
fn xvfb_end_to_end() {
    if !enabled() {
        return;
    }
    let target = binding("FREEFALL_FIXTURE_STATUS");
    let other = binding("FREEFALL_OTHER_STATUS");

    // 1. Window list: both fixtures, owned by pid plus start time.
    let x = X11::connect().unwrap();
    let pointer_before = x.pointer().unwrap();
    let mut full = X11Capture::new(X11::connect().unwrap(), None).unwrap();
    let windows = full.windows();
    assert!(
        windows.iter().any(|w| w.owner == target && w.on_screen),
        "target window listed: {windows:?}"
    );
    assert!(
        windows.iter().any(|w| w.owner == other && w.on_screen),
        "other window listed"
    );
    let displays = full.displays();
    assert_eq!(displays.len(), 1);
    let bounds = full.display_bounds(1).unwrap();
    assert_eq!(bounds, [0.0, 0.0, 1280.0, 800.0]);

    // 2. Full screen (the default): the whole display, other apps included.
    let plan = plan_capture(&CaptureScope::FullScreen { display: 1 }, bounds, &windows).unwrap();
    let (canvas, owner) = full.grab_canvas(1, &plan).unwrap();
    assert_eq!((canvas.width, canvas.height, owner), (1280, 800, None));
    assert!(
        canvas.rgb.chunks(3).any(is_red),
        "the other app shows in a full-screen frame"
    );
    let frame = full.grab(1, &plan).unwrap();
    for _ in 0..40 {
        std::hint::black_box(full.grab(1, &plan).unwrap());
    }
    assert_eq!(&frame.jpeg[..2], &[0xff, 0xd8]);

    // 3. Private mode: only the target's own pixels, even where the other
    //    window covers it; black everywhere else.
    let scope = CaptureScope::Private {
        display: 1,
        binding: target,
        name: "freefall-fixture".into(),
    };
    let mut private = X11Capture::new(X11::connect().unwrap(), Some(target)).unwrap();
    // The target's window counts only once Damage reports the app redrew it
    // after the redirect; until then there is no Private frame at all.
    let mut seen_unpainted = false;
    wait_for("the target's first paint", || {
        let on = private.windows().iter().any(|w| w.owner == target && w.on_screen);
        seen_unpainted |= !on;
        on
    });
    eprintln!("private: target unpainted on the first listing: {seen_unpainted}");
    // Starting Private capture blanks the target's pixmap (no seeded pixel
    // is trusted) and asks the app to repaint: once it has, what the user
    // sees of the target is what it was before.
    let before = &canvas;
    let (after, _) = full
        .grab_canvas(
            1,
            &plan_capture(&CaptureScope::FullScreen { display: 1 }, bounds, &windows).unwrap(),
        )
        .unwrap();
    // Its main window (GTK also owns tiny helper windows).
    let r = windows
        .iter()
        .filter(|w| w.owner == target && w.on_screen)
        .map(|w| w.rect)
        .max_by(|a, b| (a[2] * a[3]).total_cmp(&(b[2] * b[3])))
        .unwrap();
    let (mut differ, mut total) = (0, 0);
    for y in r[1] as usize..(r[1] + r[3]) as usize {
        for x in r[0] as usize..(r[0] + r[2]) as usize {
            let i = (y * 1280 + x) * 3;
            total += 1;
            differ += (before.rgb[i..i + 3] != after.rgb[i..i + 3]) as usize;
        }
    }
    eprintln!("private: {differ} of {total} on-screen target pixels changed after the repaint, rect {r:?}");
    assert!(
        differ * 100 < total,
        "the user's view of the target is restored by its repaint"
    );
    let plan = plan_capture(&scope, bounds, &private.windows()).unwrap();
    assert_eq!(plan.windows, Some(1));
    let (canvas, owner) = private.grab_canvas(1, &plan).unwrap();
    assert_eq!(owner, Some(target));
    assert!(
        !canvas.rgb.chunks(3).any(is_red),
        "no pixel of the other app in a Private frame"
    );
    assert_eq!(&canvas.rgb[..3], &[0, 0, 0], "the padding around the window is black");
    assert!(
        canvas.rgb.chunks(3).filter(|p| p[2] > 150 && p[0] < 100).count() > 1000,
        "the target's blue shows"
    );

    // 4. Accessibility: the target only; the password is never listed.
    let mut ax = AtspiAx::new(DbusSource::connect().unwrap(), Box::new(ProcProbe));
    let size = [canvas.width, canvas.height];
    let tree = ax.tree(target, plan.region, size).unwrap();
    let (table, _) = element_table(&tree, target, size);
    let titles: Vec<String> = table.iter().filter_map(|e| e.title.clone()).collect();
    assert!(
        titles.contains(&"Press me".into()) && titles.contains(&"Name".into()),
        "{titles:?}"
    );
    assert!(
        !titles.contains(&"Password".into()),
        "password field listed: {titles:?}"
    );
    let dump = serde_json::to_string(&table).unwrap();
    assert!(!dump.contains("hunter2"), "the password text leaked");

    // 5. Background mode acts through AT-SPI without the pointer.
    let el = |t: &str| table.iter().find(|e| e.title.as_deref() == Some(t)).unwrap().clone();
    assert_eq!(ax.act(target, &el("Press me"), &AxAction::Press), Ok("ax-press"));
    wait_for("the press", || status("FREEFALL_FIXTURE_STATUS")["pressed"] == 1);
    assert_eq!(ax.act(target, &el("Name"), &AxAction::Focus), Ok("ax-focus"));
    assert_eq!(
        ax.act(target, &el("Name"), &AxAction::Insert("Ada".into())),
        Ok("ax-insert")
    );
    wait_for("the text", || {
        status("FREEFALL_FIXTURE_STATUS")["name"]
            .as_str()
            .unwrap_or("")
            .contains("Ada")
    });
    assert_eq!(
        status("FREEFALL_OTHER_STATUS")["pressed"],
        0,
        "the other app was not touched"
    );
    assert_eq!(x.pointer().unwrap(), pointer_before, "the pointer did not move");

    // 6. Esc twice monitor: XInput2 raw events arrive, and XTest (agent)
    //    input is tagged so it never counts as the user's.
    let (mut monitor, tx) = ChannelMonitor::new();
    start_monitor(tx).unwrap();
    std::thread::sleep(Duration::from_millis(200));
    let mut xtest = XTestInput::new(X11::connect().unwrap()).unwrap();
    let esc = [
        PlannedEvent::KeyDown { key: "escape".into() },
        PlannedEvent::KeyUp { key: "escape".into() },
    ];
    xtest.post(&esc, Mode::Drive, None).unwrap();
    let mut seen = Vec::new();
    wait_for("the raw Escape", || {
        seen.extend(monitor.drain());
        seen.iter().any(|u| u.kind == UserEventKind::KeyDown { escape: true })
    });
    assert!(
        seen.iter().all(|u| u.tag == EVENT_TAG),
        "XTest input is tagged as the agent's: {seen:?}"
    );

    // 7. The whole client against the real brain (fake model), Private mode.
    if let Ok(python) = std::env::var("FREEFALL_PYTHON") {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..");
        let data = root.join(".scratch/fake-brain-linux");
        std::fs::create_dir_all(&data).unwrap();
        let start_brain = |provider: &str| {
            let mut brain = Command::new(&python)
                .arg(root.join("clients/scripts/fake_brain.py"))
                .args(["--provider", provider])
                .arg("--data-dir")
                .arg(&data)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()
                .unwrap();
            let mut line = String::new();
            BufReader::new(brain.stdout.take().unwrap())
                .read_line(&mut line)
                .unwrap();
            let port = line.trim().strip_prefix("PORT ").unwrap().to_string();
            (brain, port)
        };
        let (mut brain, port) = start_brain("fake:demo");
        let real = freefall_linux::real_backends(Mode::DryRun, Some("freefall-fixture")).unwrap_or_else(|err| {
            let x11 = X11::connect().unwrap().candidates(&ProcProbe);
            let atspi = DbusSource::connect().map(|mut d| d.app_names()).unwrap_or_default();
            panic!("{err}\nX11 candidates: {x11:?}\nAT-SPI apps: {atspi:?}")
        });
        assert_eq!(real.target, Some(target), "--private resolved to the fixture");
        let args = Args {
            brain: format!("ws://127.0.0.1:{port}/v1/session"),
            text: Some("show me a dry run".into()),
            wav: None,
            cloud_speech: false,
            listen: None,
            speech: None,
            peeked: None,
            hands_free: false,
            mode: Mode::DryRun,
            private: Some("freefall-fixture".into()),
            fake: false,
            seconds: 20,
        };
        assert!(real.monitor.is_some(), "the XInput2 monitor started");
        let monitor = freefall_linux::require_monitor(Mode::DryRun, real.monitor).unwrap();
        let hooks = RunHooks {
            target: real.target.unwrap_or(FAKE_TARGET),
            user_events: freefall_linux::user_monitor(monitor),
        };
        let out = runner::run_with(freefall_linux::CLIENT_NAME, &args, real.backends, hooks).unwrap();
        drop(brain.stdin.take());
        let _ = brain.wait();
        assert!(out[0].starts_with("session "), "{out:?}");
        assert!(
            !out.iter().any(|l| l.contains("timed out") || l.contains("ok=false")),
            "{out:?}"
        );
        assert_eq!(out.iter().filter(|l| l.contains("ok=true")).count(), 5, "{out:?}");

        // The earlier direct AT-SPI check already pressed once and typed Ada.
        // Check the actual binary's replies AND the effect of this second run.
        let initial = status("FREEFALL_FIXTURE_STATUS");
        assert_eq!(initial["pressed"], 1);
        assert_eq!(initial["name"], "Ada");
        let (mut brain, port) = start_brain("fake:gtk-fixture");
        let result = Command::new(env!("CARGO_BIN_EXE_freefall-linux"))
            .args(["--brain", &format!("ws://127.0.0.1:{port}/v1/session")])
            .args(["--mode", "background", "--private", "freefall-fixture"])
            .args(["--text", "run the GTK fixture demo", "--seconds", "20"])
            .output()
            .unwrap();
        drop(brain.stdin.take());
        let _ = brain.wait();
        let out = String::from_utf8_lossy(&result.stdout);
        assert!(
            result.status.success(),
            "{out}\n{}",
            String::from_utf8_lossy(&result.stderr)
        );
        assert!(!out.contains("ok=false"), "{out}");
        assert_eq!(out.matches("ok=true").count(), 4, "{out}");
        wait_for("one more press and one insertion", || {
            let state = status("FREEFALL_FIXTURE_STATUS");
            state["pressed"] == 2 && state["name"] == "AdaFreefall"
        });
        assert_eq!(status("FREEFALL_OTHER_STATUS")["name"], "");
        assert_eq!(status("FREEFALL_OTHER_STATUS")["pressed"], 0);
        assert_eq!(x.pointer().unwrap(), pointer_before);
    }
}

/// Where the idle-window test puts its windows: clear of the GTK fixtures.
const IDLE_RECT: [i16; 4] = [880, 480, 300, 200];
/// The holder that never listens for Expose: clear of every other window,
/// since the tests run side by side.
const DEAF_RECT: [i16; 4] = [40, 560, 200, 150];

/// Run as a child process by `an_idle_covered_window_never_shows_the_app_over_it`:
/// one window with no background (like an idle app whose pixmap was never
/// repainted), tagged with this process's pid. It draws only when told on
/// stdin: `corners` paints two 1x1 blue pixels at opposite corners,
/// `diagonal` one thin line corner to corner, `grow` makes the window 40 px
/// wider and taller (a new pixmap), `fill` paints the whole window blue.
#[test]
fn idle_window_holder() {
    if std::env::var("FREEFALL_IDLE_HOLDER").as_deref() != Ok("1") {
        return;
    }
    use x11rb::connection::Connection;
    use x11rb::protocol::xproto::{
        AtomEnum, ConfigureWindowAux, ConnectionExt as _, CoordMode, CreateGCAux, CreateWindowAux, EventMask, Point,
        PropMode, Rectangle, WindowClass,
    };
    use x11rb::wrapper::ConnectionExt as _;
    let deaf = std::env::var("FREEFALL_IDLE_DEAF").as_deref() == Ok("1");
    let (c, screen) = x11rb::connect(None).unwrap();
    let root = c.setup().roots[screen].root;
    let w = c.generate_id().unwrap();
    let [x, y, mut width, mut height] = if deaf { DEAF_RECT } else { IDLE_RECT };
    c.create_window(
        0,
        w,
        root,
        x,
        y,
        width as u16,
        height as u16,
        0,
        WindowClass::INPUT_OUTPUT,
        0,
        // Listens for Expose like any toolkit (it never answers, which is
        // what the idle test needs), unless asked to be deaf to it.
        &if deaf {
            CreateWindowAux::new()
        } else {
            CreateWindowAux::new().event_mask(EventMask::EXPOSURE)
        },
    )
    .unwrap();
    let pid_atom = c.intern_atom(false, b"_NET_WM_PID").unwrap().reply().unwrap().atom;
    c.change_property32(
        PropMode::REPLACE,
        w,
        pid_atom,
        AtomEnum::CARDINAL,
        &[std::process::id()],
    )
    .unwrap();
    let gc = c.generate_id().unwrap();
    c.create_gc(gc, w, &CreateGCAux::new().foreground(0x2050c0)).unwrap();
    c.map_window(w).unwrap();
    c.sync().unwrap();
    if deaf {
        // Drawn once and never again.
        std::thread::sleep(Duration::from_millis(100));
        let all = Rectangle {
            x: 0,
            y: 0,
            width: width as u16,
            height: height as u16,
        };
        c.poly_fill_rectangle(w, gc, &[all]).unwrap();
        c.sync().unwrap();
    }
    println!("ready");
    let rect = |x, y, width, height| Rectangle { x, y, width, height };
    let mut line = String::new();
    // Until the parent closes stdin.
    while std::io::stdin().read_line(&mut line).unwrap_or(0) > 0 {
        match line.trim() {
            "corners" => {
                for r in [rect(0, 0, 1, 1), rect(width - 1, height - 1, 1, 1)] {
                    c.poly_fill_rectangle(w, gc, &[r]).unwrap();
                    c.sync().unwrap();
                    std::thread::sleep(Duration::from_millis(150));
                }
            }
            "diagonal" => {
                let corner = Point {
                    x: width - 1,
                    y: height - 1,
                };
                c.poly_line(CoordMode::ORIGIN, w, gc, &[Point { x: 0, y: 0 }, corner])
                    .unwrap();
                c.sync().unwrap();
            }
            "grow" => {
                (width, height) = (width + 40, height + 40);
                let size = ConfigureWindowAux::new().width(width as u32).height(height as u32);
                c.configure_window(w, &size).unwrap();
                c.sync().unwrap();
            }
            "fill" => {
                c.poly_fill_rectangle(w, gc, &[rect(0, 0, width as u16, height as u16)])
                    .unwrap();
                c.sync().unwrap();
            }
            _ => {}
        }
        println!("drawn");
        line.clear();
    }
}

/// An idle target under another app: redirecting it copies the other app's
/// pixels into its pixmap. Those pixels must never reach a Private frame:
/// not while the app has drawn nothing, nor after it draws two corners or a
/// thin diagonal (Damage reports a rectangle covering the whole window for
/// that line), nor after a resize seeds a new pixmap. The parts the screen
/// could not show are painted black before anything reads them. A full
/// repaint then shows the window, every pixel the app's own.
#[test]
fn an_idle_covered_window_never_shows_the_app_over_it() {
    if !enabled() {
        return;
    }
    // Covered while capture starts, then covered only before: a window with
    // no background keeps the departed cover's pixels on screen until it
    // repaints, so the visible part of the first seed is no safer.
    idle_covered_case(false);
    idle_covered_case(true);
}

fn idle_covered_case(uncover_before_capture: bool) {
    use std::io::Write;
    use x11rb::connection::Connection;
    use x11rb::protocol::xproto::{ConfigureWindowAux, ConnectionExt as _, CreateWindowAux, StackMode, WindowClass};
    use x11rb::wrapper::ConnectionExt as _;

    let mut holder = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "idle_window_holder", "--nocapture", "--test-threads=1"])
        .env("FREEFALL_IDLE_HOLDER", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut out = BufReader::new(holder.stdout.take().unwrap());
    let mut wait_line = |want: &str| {
        let mut line = String::new();
        while !line.contains(want) {
            line.clear();
            assert!(out.read_line(&mut line).unwrap() > 0, "the idle window holder exited");
        }
    };
    wait_line("ready");
    let mut tell = holder.stdin.take().unwrap();
    let target = TargetBinding {
        pid: holder.id(),
        start_time: ProcProbe.start_time(holder.id()).unwrap(),
    };

    // Another app's red window over the idle one, from this process.
    let (c, screen) = x11rb::connect(None).unwrap();
    let root = c.setup().roots[screen].root;
    let cover = c.generate_id().unwrap();
    let [x, y, w, h] = IDLE_RECT;
    c.create_window(
        0,
        cover,
        root,
        x + 50,
        y + 50,
        w as u16,
        h as u16,
        0,
        WindowClass::INPUT_OUTPUT,
        0,
        &CreateWindowAux::new().background_pixel(0xe02020),
    )
    .unwrap();
    c.map_window(cover).unwrap();
    c.configure_window(cover, &ConfigureWindowAux::new().stack_mode(StackMode::ABOVE))
        .unwrap();
    c.sync().unwrap();
    std::thread::sleep(Duration::from_millis(300));
    if uncover_before_capture {
        c.unmap_window(cover).unwrap();
        c.sync().unwrap();
    }
    eprintln!(
        "cover {}",
        if uncover_before_capture {
            "gone before capture"
        } else {
            "over the window"
        }
    );

    let mut private = X11Capture::new(X11::connect().unwrap(), Some(target)).unwrap();
    // Exactly the window as listed now (it grows later).
    let plan_for = |rect: [f64; 4]| freefall_client_core::privacy::CapturePlan {
        region: rect,
        keep: Some(vec![rect]),
        windows: Some(1),
    };
    // Lists and grabs for a while; no frame may hold a red pixel. Returns
    // whether the window was ever listed as painted.
    let watch = |private: &mut X11Capture, phase: &str| {
        let deadline = Instant::now() + Duration::from_millis(800);
        let (mut painted, mut grabs) = (false, 0);
        while Instant::now() < deadline {
            let windows = private.windows();
            let listed = windows.iter().find(|w| w.owner == target).expect("listed");
            painted |= listed.on_screen;
            // Grab whether or not it counts as painted: an unpainted window
            // gives no frame, a painted one never a red pixel.
            if let Ok((canvas, _)) = private.grab_canvas(1, &plan_for(listed.rect)) {
                let red = canvas.rgb.chunks(3).filter(|p| is_red(p)).count();
                assert_eq!(red, 0, "{phase}: the covering app's pixels in a Private frame");
                grabs += 1;
            }
            std::thread::sleep(Duration::from_millis(30));
        }
        eprintln!("{phase}: painted {painted}, {grabs} frames read, none with a red pixel");
        painted
    };
    assert!(
        !watch(&mut private, "idle"),
        "an app that drew nothing counts as painted"
    );
    for phase in ["corners", "diagonal", "grow", "diagonal"] {
        writeln!(tell, "{phase}").unwrap();
        wait_line("drawn");
        watch(&mut private, phase);
    }

    // A full repaint: now it shows, all blue, none of the cover's red.
    writeln!(tell, "fill").unwrap();
    wait_line("drawn");
    wait_for("the full repaint", || {
        private.windows().iter().any(|w| w.owner == target && w.on_screen)
    });
    let rect = private.windows().iter().find(|w| w.owner == target).unwrap().rect;
    assert_eq!(rect, [x as f64, y as f64, (w + 40) as f64, (h + 40) as f64], "grown");
    let (canvas, owner) = private.grab_canvas(1, &plan_for(rect)).unwrap();
    assert_eq!(owner, Some(target));
    assert_eq!(
        canvas.rgb.chunks(3).filter(|p| is_red(p)).count(),
        0,
        "after the repaint"
    );
    let blue = canvas.rgb.chunks(3).filter(|p| p[2] > 150 && p[0] < 100).count();
    assert_eq!(
        blue,
        ((w + 40) as usize) * ((h + 40) as usize),
        "every pixel is the app's own blue"
    );
    drop(tell);
    let _ = holder.wait();
}

#[test]
fn a_window_nobody_repaints_is_never_blanked_or_captured() {
    if !enabled() {
        return;
    }
    use x11rb::connection::Connection;
    use x11rb::protocol::xproto::{ConnectionExt as _, ImageFormat};

    let mut holder = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "idle_window_holder", "--nocapture", "--test-threads=1"])
        .env("FREEFALL_IDLE_HOLDER", "1")
        .env("FREEFALL_IDLE_DEAF", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut out = BufReader::new(holder.stdout.take().unwrap());
    let mut line = String::new();
    while !line.contains("ready") {
        line.clear();
        assert!(out.read_line(&mut line).unwrap() > 0, "the holder exited");
    }
    let target = TargetBinding {
        pid: holder.id(),
        start_time: ProcProbe.start_time(holder.id()).unwrap(),
    };
    let (c, screen) = x11rb::connect(None).unwrap();
    let root = c.setup().roots[screen].root;
    let [x, y, _, _] = DEAF_RECT;
    let pixel = || {
        let img = c
            .get_image(ImageFormat::Z_PIXMAP, root, x + 20, y + 20, 1, 1, !0)
            .unwrap()
            .reply()
            .unwrap();
        img.data[..3].to_vec()
    };
    let blue = pixel();
    assert_eq!(blue, [0xc0, 0x50, 0x20], "the holder painted itself blue (BGR)");

    let mut private = X11Capture::new(X11::connect().unwrap(), Some(target)).unwrap();
    let deadline = Instant::now() + Duration::from_millis(800);
    while Instant::now() < deadline {
        let windows = private.windows();
        let listed = windows.iter().find(|w| w.owner == target).expect("listed");
        assert!(!listed.on_screen, "a window nobody repaints is never captured");
        let plan = freefall_client_core::privacy::CapturePlan {
            region: listed.rect,
            keep: Some(vec![listed.rect]),
            windows: Some(1),
        };
        assert!(private.grab_canvas(1, &plan).is_err(), "no frame of it");
        std::thread::sleep(Duration::from_millis(50));
    }
    assert_eq!(pixel(), blue, "the user's screen is unchanged");
    drop(holder.stdin.take());
    let _ = holder.wait();
}
