//! Wayland backends over xdg-desktop-portal (Linux only): ScreenCast capture
//! (frames from PipeWire), RemoteDesktop input for drive mode, and the
//! GlobalShortcuts stop shortcut.
//!
//! Never run on real Linux by its author: cross-checked from macOS. Needs a
//! portal backend (GNOME, KDE, wlroots, Hyprland) and, for frames, the
//! `pipewire` feature.

use std::collections::HashMap;
use std::rc::Rc;
use std::sync::mpsc::Sender;
use std::time::Duration;

use freefall_client_core::backend::{Acquired, Capture, Frame, Input};
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::{CapturePlan, TargetBinding, WindowInfo};
use freefall_client_core::protocol::{DisplayInfo, Mode};
use zbus::blocking::Connection;
use zbus::proxy::CacheProperties;
use zbus::zvariant::{ObjectPath, OwnedFd, OwnedObjectPath, OwnedValue, Value};

use crate::input::{self, Op};
use crate::keysyms;
use crate::monitor;
use crate::pixels::{self, PixelFormat};
use crate::portal::{self, DESTINATION, OBJECT, Stream};

fn e<E: std::fmt::Display>(err: E) -> String {
    format!("portal: {err}")
}

type Options<'a> = HashMap<&'a str, Value<'a>>;

/// One portal session on the session bus (closed when dropped).
pub struct Portal {
    conn: Connection,
    tokens: u32,
}

/// The app id this client claims on the portal. GNOME keys what the user
/// confirms (the stop shortcut, screen sharing) by app id. An unsandboxed
/// process otherwise gets one guessed from its systemd scope: the terminal's
/// (`app-ghostty-surface-transient-….scope` names no installed app, so GNOME
/// binds nothing), and a different one for every terminal. Registering a
/// fixed id makes the first confirmation stick for later runs.
pub const APP_ID: &str = "io.github.sergiopesch.Cachivache";

/// Claim `APP_ID` for this connection through
/// `org.freedesktop.host.portal.Registry` (xdg-desktop-portal 1.19+). It must
/// come before any other portal call on the connection. Best effort: an older
/// portal lacks the interface and keeps guessing the id as before.
fn register_app_id(conn: &Connection) {
    check_desktop_entry();
    let options: HashMap<&str, Value> = HashMap::new();
    if let Err(err) = conn.call_method(
        Some(DESTINATION),
        OBJECT,
        Some("org.freedesktop.host.portal.Registry"),
        "Register",
        &(APP_ID, options),
    ) {
        eprintln!("portal: could not register app id {APP_ID} ({err}); GNOME may not remember the stop shortcut");
    }
}

/// Where the desktop entry for [`APP_ID`] lives.
fn desktop_entry_path() -> Option<std::path::PathBuf> {
    std::env::var_os("XDG_DATA_HOME")
        .filter(|p| !p.is_empty())
        .map(std::path::PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| std::path::PathBuf::from(h).join(".local/share")))
        .map(|d| d.join("applications").join(format!("{APP_ID}.desktop")))
}

/// The Registry only accepts an app id with a matching desktop entry whose
/// program exists. Running the client never writes one (a dry run from a
/// temporary build would leave a launcher pointing nowhere); it only says
/// how to fix a missing or stale one.
fn check_desktop_entry() {
    let Some(path) = desktop_entry_path() else { return };
    let problem = match std::fs::read_to_string(&path) {
        Err(_) => "is missing",
        Ok(text) => match entry_exec(&text) {
            Some(exe) if std::path::Path::new(&exe).exists() => return,
            _ => "points to a program that no longer exists",
        },
    };
    eprintln!(
        "portal: the desktop entry {} {problem}, so GNOME may not keep the stop and talk shortcuts. \
         Run this client once with --install-desktop-entry to fix it.",
        path.display()
    );
}

/// `--install-desktop-entry`: write (or repair) the hidden entry for this
/// program. An AppImage names its stable `$APPIMAGE` path, not the
/// temporary mount it runs from. An entry the user wrote is left alone.
pub fn install_desktop_entry() -> Result<String, String> {
    let path = desktop_entry_path().ok_or("no HOME or XDG_DATA_HOME")?;
    if let Ok(old) = std::fs::read_to_string(&path)
        && !old.contains(GENERATED)
    {
        return Err(format!(
            "{} was not written by this client; edit it by hand",
            path.display()
        ));
    }
    let exe = std::env::var_os("APPIMAGE")
        .map(std::path::PathBuf::from)
        .filter(|p| p.is_absolute() && p.exists())
        .or_else(|| std::env::current_exe().ok())
        .ok_or("cannot tell where this program is")?;
    let exe = exe.display().to_string();
    if exe.chars().any(char::is_control) {
        return Err("this program's path has control characters".into());
    }
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    }
    std::fs::write(&path, desktop_entry(&exe)).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(format!("wrote {} (runs {exe})", path.display()))
}

/// Marks an entry this client wrote, so `--install-desktop-entry` may repair it.
const GENERATED: &str = "X-Cachivache-Generated=true";

pub fn desktop_entry(exe: &str) -> String {
    // Exec is quoted per the Desktop Entry spec; the entry is hidden from menus.
    let exe = exe.replace('\\', "\\\\").replace('"', "\\\"");
    format!(
        "[Desktop Entry]\nType=Application\nName=Cachivache\nComment=Voice assistant for this computer\nExec=\"{exe}\"\nNoDisplay=true\nTerminal=true\n{GENERATED}\n"
    )
}

/// The program an entry's `Exec=` runs (first word, quotes undone).
pub fn entry_exec(text: &str) -> Option<String> {
    let line = text.lines().find_map(|l| l.strip_prefix("Exec="))?.trim();
    if let Some(rest) = line.strip_prefix('"') {
        let mut out = String::new();
        let mut chars = rest.chars();
        while let Some(c) = chars.next() {
            match c {
                '\\' => out.push(chars.next()?),
                '"' => return Some(out),
                c => out.push(c),
            }
        }
        None
    } else {
        line.split_whitespace().next().map(str::to_string)
    }
}

/// A portal method call itself (not the user's answer) must not hang.
const CALL_TIMEOUT: Duration = Duration::from_secs(10);
/// How long a Response may take: the user may be looking at a picker.
const RESPONSE_TIMEOUT: Duration = Duration::from_secs(120);

impl Portal {
    pub fn connect() -> Result<Portal, String> {
        let conn = zbus::blocking::connection::Builder::session()
            .map_err(e)?
            .method_timeout(CALL_TIMEOUT)
            .build()
            .map_err(e)?;
        register_app_id(&conn);
        Ok(Portal { conn, tokens: 0 })
    }

    fn token(&mut self) -> String {
        self.tokens += 1;
        format!("freefall_{}_{}", std::process::id(), self.tokens)
    }

    /// Call a portal method that answers through a Request object, and wait
    /// for its Response (the user may be looking at a dialog).
    fn request<B>(
        &self,
        iface: &str,
        method: &str,
        token: &str,
        body: &B,
    ) -> Result<HashMap<String, OwnedValue>, String>
    where
        B: serde::Serialize + zbus::zvariant::DynamicType,
    {
        let unique = self
            .conn
            .unique_name()
            .ok_or("no unique name on the session bus")?
            .to_string();
        let path = portal::request_path(&unique, token);
        let proxy = zbus::blocking::proxy::Builder::<zbus::blocking::Proxy>::new(&self.conn)
            .destination(DESTINATION)
            .map_err(e)?
            .path(path)
            .map_err(e)?
            .interface("org.freedesktop.portal.Request")
            .map_err(e)?
            .cache_properties(CacheProperties::No)
            .build()
            .map_err(e)?;
        // Subscribe before the call so the Response can not be missed; wait
        // for it on a helper thread so a portal that never answers times out.
        let mut responses = proxy.receive_signal("Response").map_err(e)?;
        let (answer, answered) = std::sync::mpsc::channel();
        std::thread::Builder::new()
            .name("freefall-portal-response".into())
            .spawn(move || {
                let _ = answer.send(responses.next());
            })
            .map_err(|err| format!("portal thread: {err}"))?;
        self.conn
            .call_method(Some(DESTINATION), OBJECT, Some(iface), method, body)
            .map_err(e)?;
        let msg = match answered.recv_timeout(RESPONSE_TIMEOUT) {
            Ok(Some(msg)) => msg,
            Ok(None) => return Err("the portal went away".into()),
            Err(_) => {
                return Err(format!(
                    "the portal did not answer {method} within {} s",
                    RESPONSE_TIMEOUT.as_secs()
                ));
            }
        };
        let (code, results): (u32, HashMap<String, OwnedValue>) = msg.body().deserialize().map_err(e)?;
        portal::response(code)?;
        Ok(results)
    }

    fn session_handle(results: &HashMap<String, OwnedValue>) -> Result<OwnedObjectPath, String> {
        let v = results.get("session_handle").ok_or("no session handle")?;
        let s: String = match &**v {
            Value::Str(s) => s.to_string(),
            Value::ObjectPath(p) => p.to_string(),
            _ => return Err("bad session handle".into()),
        };
        OwnedObjectPath::try_from(s).map_err(e)
    }

    fn create_session(&mut self, iface: &str) -> Result<OwnedObjectPath, String> {
        let token = self.token();
        let session_token = self.token();
        let mut o = Options::new();
        o.insert("handle_token", Value::from(token.as_str()));
        o.insert("session_handle_token", Value::from(session_token.as_str()));
        let r = self.request(iface, "CreateSession", &token, &(o,))?;
        Self::session_handle(&r)
    }

    /// Start a screencast (and, for drive mode, remote input in the same
    /// session). Shows the compositor's picker.
    pub fn start(mut self, private: bool, remote: bool) -> Result<PortalSession, String> {
        const SC: &str = "org.freedesktop.portal.ScreenCast";
        const RD: &str = "org.freedesktop.portal.RemoteDesktop";
        let session = self.create_session(if remote { RD } else { SC })?;
        let handle = ObjectPath::from(&session);
        if remote {
            let token = self.token();
            let mut o = Options::new();
            o.insert("handle_token", Value::from(token.as_str()));
            o.insert("types", Value::from(portal::DEVICE_KEYBOARD | portal::DEVICE_POINTER));
            self.request(RD, "SelectDevices", &token, &(&handle, o))?;
        }
        let token = self.token();
        let mut o = Options::new();
        o.insert("handle_token", Value::from(token.as_str()));
        o.insert("types", Value::from(portal::source_type(private)));
        o.insert("multiple", Value::from(false));
        o.insert("cursor_mode", Value::from(portal::CURSOR_EMBEDDED));
        // A full-screen share is remembered (until revoked in GNOME's
        // settings), so the picker shows once, not on every run. Private
        // mode picks a window each time.
        let remember = !private && !remote;
        // A token works once: claimed (taken off disk) for this attempt only.
        let restore = if remember { restore::claim() } else { None };
        if remember {
            o.insert("persist_mode", Value::from(restore::PERSIST_UNTIL_REVOKED));
            if let Some(t) = &restore {
                o.insert("restore_token", Value::from(t.as_str()));
            }
        }
        if self.request(SC, "SelectSources", &token, &(&handle, o)).is_err() {
            // Some backends do not offer an embedded cursor: ask without it.
            let token = self.token();
            let mut o = Options::new();
            o.insert("handle_token", Value::from(token.as_str()));
            o.insert("types", Value::from(portal::source_type(private)));
            o.insert("multiple", Value::from(false));
            if remember {
                // No token here: the first attempt may have spent it.
                o.insert("persist_mode", Value::from(restore::PERSIST_UNTIL_REVOKED));
            }
            self.request(SC, "SelectSources", &token, &(&handle, o))?;
        }
        let token = self.token();
        let mut o = Options::new();
        o.insert("handle_token", Value::from(token.as_str()));
        let results = self.request(if remote { RD } else { SC }, "Start", &token, &(&handle, "", o))?;
        // Each token works once: keep the new one for the next run.
        if remember && let Some(t) = results.get("restore_token").and_then(|v| restore::token_of(v)) {
            restore::save(&t);
        }
        let streams = results.get("streams").map(|v| parse_streams(v)).unwrap_or_default();
        let stream = streams.into_iter().next().ok_or("the portal started no stream")?;
        if private && stream.source_type.is_some_and(|t| t != portal::SOURCE_WINDOW) {
            return Err("Private mode needs a window, and a whole screen was picked".into());
        }
        let fd: OwnedFd = self
            .conn
            .call_method(
                Some(DESTINATION),
                OBJECT,
                Some(SC),
                "OpenPipeWireRemote",
                &(&handle, Options::new()),
            )
            .map_err(e)?
            .body()
            .deserialize()
            .map_err(e)?;
        Ok(PortalSession {
            conn: self.conn,
            handle: session,
            stream,
            fd: Some(fd),
        })
    }
}

fn parse_streams(v: &Value) -> Vec<Stream> {
    let v = if let Value::Value(inner) = v { &**inner } else { v };
    let Value::Array(items) = v else { return Vec::new() };
    let mut out = Vec::new();
    for item in items.iter() {
        let item = if let Value::Value(inner) = item { &**inner } else { item };
        let Value::Structure(s) = item else { continue };
        let (Some(Value::U32(node)), Some(Value::Dict(props))) = (s.fields().first(), s.fields().get(1)) else {
            continue;
        };
        let mut stream = Stream {
            node: *node,
            ..Default::default()
        };
        for (k, val) in props.iter() {
            let val = if let Value::Value(inner) = val { &**inner } else { val };
            let pair = |v: &Value| match v {
                Value::Structure(p) => match p.fields() {
                    [Value::I32(a), Value::I32(b)] => Some([*a, *b]),
                    _ => None,
                },
                _ => None,
            };
            match (k, val) {
                (Value::Str(k), v) if k.as_str() == "position" => stream.position = pair(v),
                (Value::Str(k), v) if k.as_str() == "size" => stream.size = pair(v),
                (Value::Str(k), Value::U32(t)) if k.as_str() == "source_type" => stream.source_type = Some(*t),
                _ => {}
            }
        }
        out.push(stream);
    }
    out
}

/// BindShortcuts results: `shortcuts` is `a(sa{sv})`; each id with its
/// `trigger_description` (empty when the compositor gives none).
fn parse_shortcuts(v: &Value) -> Vec<(String, String)> {
    let v = if let Value::Value(inner) = v { &**inner } else { v };
    let Value::Array(items) = v else { return Vec::new() };
    let mut out = Vec::new();
    for item in items.iter() {
        let item = if let Value::Value(inner) = item { &**inner } else { item };
        let Value::Structure(s) = item else { continue };
        let (Some(Value::Str(id)), Some(Value::Dict(props))) = (s.fields().first(), s.fields().get(1)) else {
            continue;
        };
        let mut trigger = String::new();
        for (k, val) in props.iter() {
            let val = if let Value::Value(inner) = val { &**inner } else { val };
            if let (Value::Str(k), Value::Str(t)) = (k, val)
                && k.as_str() == "trigger_description"
            {
                trigger = t.to_string();
            }
        }
        out.push((id.to_string(), trigger));
    }
    out
}

/// A started screencast (and remote desktop) session.
pub struct PortalSession {
    conn: Connection,
    handle: OwnedObjectPath,
    pub stream: Stream,
    /// The PipeWire remote; taken by the frame source.
    pub fd: Option<OwnedFd>,
}

impl PortalSession {
    fn notify<B>(&self, method: &str, body: &B) -> Result<(), String>
    where
        B: serde::Serialize + zbus::zvariant::DynamicType,
    {
        self.conn
            .call_method(
                Some(DESTINATION),
                OBJECT,
                Some("org.freedesktop.portal.RemoteDesktop"),
                method,
                body,
            )
            .map(|_| ())
            .map_err(e)
    }
}

impl Drop for PortalSession {
    fn drop(&mut self) {
        let _ = self.conn.call_method(
            Some(DESTINATION),
            &self.handle,
            Some("org.freedesktop.portal.Session"),
            "Close",
            &(),
        );
    }
}

// ------------------------------------------------------------------ frames

/// The newest frame PipeWire delivered.
#[derive(Debug, Clone)]
pub struct RawFrame {
    pub width: u32,
    pub height: u32,
    pub stride: usize,
    pub format: PixelFormat,
    pub data: Vec<u8>,
    /// When the compositor produced the pixels, from the buffer's own
    /// timestamp (`portal::produced_at`). None: the buffer's age is unknown
    /// (no timestamp, or one that cannot be trusted), so it proves nothing.
    pub produced: Option<std::time::Instant>,
}

pub trait FrameSource {
    fn latest(&self) -> Option<RawFrame>;
}

/// Capture over a portal stream.
pub struct PortalCapture {
    log: crate::capture_log::CaptureLog,
    jpeg: pixels::JpegCache,
    session: Rc<PortalSession>,
    frames: Box<dyn FrameSource>,
    /// Private mode: the app instance the user picked the window for.
    target: Option<TargetBinding>,
    /// When the last grabbed frame's pixels were produced (a cached buffer
    /// may be older than the grab, and its copy or delivery later still).
    acquired: Acquired,
}

impl PortalCapture {
    pub fn new(session: Rc<PortalSession>, frames: Box<dyn FrameSource>, target: Option<TargetBinding>) -> Self {
        PortalCapture {
            log: Default::default(),
            jpeg: Default::default(),
            session,
            frames,
            target,
            acquired: Acquired::Unknown,
        }
    }

    fn frame_size(&self) -> Option<[u32; 2]> {
        self.frames.latest().map(|f| [f.width, f.height])
    }

    fn bounds(&self) -> Option<[f64; 4]> {
        let b = self.session.stream.bounds(self.frame_size())?;
        // A window stream is its own display: origin at 0,0.
        Some(if self.target.is_some() {
            [0.0, 0.0, b[2], b[3]]
        } else {
            b
        })
    }
}

impl Capture for PortalCapture {
    fn last_acquired(&self) -> Acquired {
        self.acquired
    }

    fn displays(&self) -> Vec<DisplayInfo> {
        let Some(b) = self.bounds() else { return Vec::new() };
        let scale = self.frame_size().map(|f| f[0] as f64 / b[2]).unwrap_or(1.0);
        vec![DisplayInfo {
            id: 1,
            width_pt: b[2],
            height_pt: b[3],
            scale,
            origin: [b[0], b[1]],
        }]
    }

    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        (display == 1).then(|| self.bounds()).flatten()
    }

    fn windows(&self) -> Vec<WindowInfo> {
        match self.target {
            Some(t) => portal::private_window(&self.session.stream, t, self.frame_size()),
            None => Vec::new(),
        }
    }

    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let f = portal::wait_for(|| self.frames.latest(), portal::FIRST_FRAME_WAIT)
            .ok_or("no frame from the compositor yet")?;
        // A cached buffer: its pixels are as old as the compositor says,
        // not this grab nor when PipeWire handed it over or it was copied.
        self.acquired = f.produced.map_or(Acquired::Unknown, Acquired::At);
        let bounds = self.bounds().ok_or("unknown stream size")?;
        // The plan's region in buffer pixels (HiDPI buffers are larger than points).
        let region = [
            plan.region[0] - bounds[0],
            plan.region[1] - bounds[1],
            plan.region[2],
            plan.region[3],
        ];
        let r = pixels::to_canvas(region, [0.0, 0.0, bounds[2], bounds[3]], [f.width, f.height]);
        let owner = match (plan.keep.is_some(), self.target) {
            (false, _) => None,
            // The compositor streams only the picked window.
            (true, Some(t)) if self.session.stream.source_type == Some(portal::SOURCE_WINDOW) => Some(t),
            (true, _) => return Err("Private mode without a window stream".into()),
        };
        // One pass from the PipeWire buffer: crop, convert and downscale.
        let canvas = pixels::frame_from_buffer(
            &f.data,
            f.width,
            f.height,
            f.stride,
            f.format,
            r,
            pixels::MAX_FRAME_WIDTH,
        )?;
        let (width, height) = (canvas.width, canvas.height);
        let frame = Frame {
            jpeg: self.jpeg.encode(canvas, pixels::JPEG_QUALITY)?,
            width,
            height,
            owner,
        };
        self.log
            .report("screencast portal", display, [f.width, f.height], &frame);
        Ok(frame)
    }
}

// ------------------------------------------------------------------ drive-mode input

/// RemoteDesktop portal input for drive mode (the user allowed it in the
/// compositor's dialog).
pub struct RemoteInput {
    session: Rc<PortalSession>,
}

impl RemoteInput {
    pub fn new(session: Rc<PortalSession>) -> Self {
        RemoteInput { session }
    }
}

impl Input for RemoteInput {
    fn name(&self) -> &'static str {
        "portal-remote-desktop"
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        if mode != Mode::Drive {
            return input::ElementsOnly.post(events, mode, target);
        }
        let s = &self.session;
        let handle = ObjectPath::from(&s.handle);
        let origin = s.stream.position.unwrap_or([0, 0]);
        for op in input::ops(events)? {
            match op {
                Op::Motion { x, y } => s.notify(
                    "NotifyPointerMotionAbsolute",
                    &(
                        &handle,
                        Options::new(),
                        s.stream.node,
                        x - origin[0] as f64,
                        y - origin[1] as f64,
                    ),
                )?,
                Op::Button { button, press } => s.notify(
                    "NotifyPointerButton",
                    &(&handle, Options::new(), keysyms::evdev_button(button), press as u32),
                )?,
                Op::Scroll { x_button, count } => {
                    let axis: u32 = if x_button >= 6 { 1 } else { 0 };
                    let steps = if x_button == 4 || x_button == 6 {
                        -(count as i32)
                    } else {
                        count as i32
                    };
                    s.notify("NotifyPointerAxisDiscrete", &(&handle, Options::new(), axis, steps))?
                }
                Op::Key { keysym, press } => s.notify(
                    "NotifyKeyboardKeysym",
                    &(&handle, Options::new(), keysym as i32, press as u32),
                )?,
                Op::Sleep { ms } => std::thread::sleep(std::time::Duration::from_millis(ms)),
            }
        }
        Ok("hid-events")
    }
}

// ------------------------------------------------------------------ stop shortcut

/// Bind the stop shortcut through the GlobalShortcuts portal and report its
/// activations from a thread. Fails when the portal backend lacks it.
pub fn start_shortcut_monitor(tx: Sender<monitor::Signal>) -> Result<(), String> {
    start_shortcuts(tx, false).map(|_| ())
}

/// [`start_shortcut_monitor`], and with `talk` the push-to-talk shortcut
/// too (its press and release). Returns the keys bound to (stop, talk).
pub fn start_shortcuts(tx: Sender<monitor::Signal>, talk: bool) -> Result<(String, Option<String>), String> {
    const GS: &str = "org.freedesktop.portal.GlobalShortcuts";
    let mut p = Portal::connect()?;
    let session = p.create_session(GS)?;
    let token = p.token();
    let mut o = Options::new();
    o.insert("handle_token", Value::from(token.as_str()));
    let mut props: HashMap<&str, Value> = HashMap::new();
    props.insert("description", Value::from("Stop Freefall (everything it is doing)"));
    props.insert("preferred_trigger", Value::from(monitor::STOP_SHORTCUT_TRIGGER));
    let mut shortcuts = vec![(monitor::STOP_SHORTCUT_ID, props)];
    if talk {
        let mut props: HashMap<&str, Value> = HashMap::new();
        props.insert("description", Value::from("Hold to talk to Cachivache"));
        props.insert("preferred_trigger", Value::from(monitor::TALK_SHORTCUT_TRIGGER));
        shortcuts.push((monitor::TALK_SHORTCUT_ID, props));
    }
    let proxy = zbus::blocking::proxy::Builder::<zbus::blocking::Proxy>::new(&p.conn)
        .destination(DESTINATION)
        .map_err(e)?
        .path(OBJECT)
        .map_err(e)?
        .interface(GS)
        .map_err(e)?
        .cache_properties(CacheProperties::No)
        .build()
        .map_err(e)?;
    // The session itself: GNOME closing it takes both shortcuts away.
    let closed = zbus::blocking::proxy::Builder::<zbus::blocking::Proxy>::new(&p.conn)
        .destination(DESTINATION)
        .map_err(e)?
        .path(session.clone())
        .map_err(e)?
        .interface("org.freedesktop.portal.Session")
        .map_err(e)?
        .cache_properties(CacheProperties::No)
        .build()
        .map_err(e)?
        .receive_signal("Closed")
        .map_err(e)?;
    // The portal service restarting or going away also ends the session,
    // and need not send Closed first.
    let owner = zbus::blocking::fdo::DBusProxy::new(&p.conn)
        .map_err(e)?
        .receive_name_owner_changed_with_args(&[(0, DESTINATION)])
        .map_err(e)?;
    // Activated, Deactivated (the talk key's release) and ShortcutsChanged
    // on one stream.
    let activated = proxy.receive_all_signals().map_err(e)?;
    // Every stream above is subscribed before the keys are bound, so a
    // binding the user removes during setup is still queued for the thread.
    let results = p.request(
        GS,
        "BindShortcuts",
        &token,
        &(ObjectPath::from(&session), shortcuts, "", o),
    )?;
    // Only a shortcut the compositor bound to real keys can stop the agent.
    let bound = results.get("shortcuts").map(|v| parse_shortcuts(v)).unwrap_or_default();
    let stop_keys = monitor::bound_trigger(&bound)?;
    let talk_keys = monitor::talk_trigger(&bound);
    if talk && talk_keys.is_none() {
        return Err("the compositor bound no keys to the talk shortcut".into());
    }
    let owner_tx = tx.clone();
    std::thread::Builder::new()
        .name("freefall-portal-owner".into())
        .spawn(move || {
            let mut owner = owner;
            let _ = owner.next();
            let _ = owner_tx.send(monitor::Signal::Lost);
        })
        .map_err(|err| format!("shortcut thread: {err}"))?;
    let lost_tx = tx.clone();
    std::thread::Builder::new()
        .name("freefall-shortcut-session".into())
        .spawn(move || {
            // The first Closed, or the bus going away, ends every shortcut.
            let mut closed = closed;
            let _ = closed.next();
            let _ = lost_tx.send(monitor::Signal::Lost);
        })
        .map_err(|err| format!("shortcut thread: {err}"))?;
    std::thread::Builder::new()
        .name("freefall-stop-shortcut".into())
        .spawn(move || {
            let _keep = (p, session.clone());
            for msg in activated {
                let header = msg.header();
                let pressed = match header.member().map(|m| m.as_str()) {
                    Some("Activated") => true,
                    Some("Deactivated") => false,
                    Some("ShortcutsChanged") => {
                        let Ok((handle, list)) = msg.body().deserialize::<ChangedShortcuts>() else {
                            continue;
                        };
                        if handle == session && !monitor::still_bound(&changed_triggers(list), talk) {
                            let _ = tx.send(monitor::Signal::Lost);
                            return;
                        }
                        continue;
                    }
                    _ => continue,
                };
                let Ok((handle, id, _ts, _o)) = msg
                    .body()
                    .deserialize::<(OwnedObjectPath, String, u64, HashMap<String, OwnedValue>)>()
                else {
                    continue;
                };
                if handle != session {
                    continue;
                }
                let ev = if pressed {
                    monitor::shortcut_activated(&id)
                } else {
                    monitor::shortcut_deactivated(&id)
                };
                if let Some(ev) = ev
                    && tx.send(ev).is_err()
                {
                    return;
                }
            }
            // The bus went away: no shortcut can reach us any more.
            let _ = tx.send(monitor::Signal::Lost);
        })
        .map_err(|err| format!("shortcut thread: {err}"))?;
    Ok((stop_keys, talk_keys))
}

/// `ShortcutsChanged(o session_handle, a(sa{sv}) shortcuts)`.
type ChangedShortcuts = (OwnedObjectPath, Vec<(String, HashMap<String, OwnedValue>)>);

/// Each shortcut id with its `trigger_description` ("" when it has none).
fn changed_triggers(list: Vec<(String, HashMap<String, OwnedValue>)>) -> Vec<(String, String)> {
    list.into_iter()
        .map(|(id, props)| {
            let trigger = match props.get("trigger_description").map(|v| &**v) {
                Some(Value::Str(t)) => t.to_string(),
                _ => String::new(),
            };
            (id, trigger)
        })
        .collect()
}

/// The ScreenCast restore token: a handle GNOME gives back so the next run
/// can reuse the screen the user already shared without the picker. Kept in
/// the user's state directory, readable only by them.
mod restore {
    use std::path::{Path, PathBuf};
    use zbus::zvariant::Value;

    /// persist_mode 2: until the user revokes it.
    pub const PERSIST_UNTIL_REVOKED: u32 = 2;

    const FILE: &str = "screencast-restore-token";

    fn dir() -> Option<PathBuf> {
        let base = std::env::var_os("XDG_STATE_HOME")
            .filter(|p| !p.is_empty())
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/state")))?;
        Some(base.join("cachivache"))
    }

    pub fn claim() -> Option<String> {
        claim_in(&dir()?)
    }

    pub fn save(t: &str) {
        if let Some(d) = dir() {
            save_in(&d, t);
        }
    }

    /// The stored token, removed from disk so it is offered once: a run that
    /// gets no new token starts from the picker next time instead of
    /// replaying a spent one.
    pub fn claim_in(dir: &Path) -> Option<String> {
        // Rename first: of two runs claiming at once, only one rename wins,
        // and a replacement saved later is never the file we delete.
        static N: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
        let n = N.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let mine = dir.join(format!(".{FILE}.claim.{}.{n}", std::process::id()));
        std::fs::rename(dir.join(FILE), &mine).ok()?;
        let t = std::fs::read_to_string(&mine).ok();
        let _ = std::fs::remove_file(&mine);
        let t = t?;
        let t = t.trim();
        valid(t).then(|| t.to_string())
    }

    /// Tokens are short opaque strings (GNOME uses a UUID).
    pub fn valid(t: &str) -> bool {
        !t.is_empty() && t.len() <= 256 && t.chars().all(|c| c.is_ascii_graphic())
    }

    pub fn token_of(v: &Value) -> Option<String> {
        let v = if let Value::Value(inner) = v { &**inner } else { v };
        match v {
            Value::Str(s) if valid(s.as_str()) => Some(s.to_string()),
            _ => None,
        }
    }

    /// Written to a fresh private file (created new, mode 600, unique per
    /// write) and renamed into place.
    pub fn save_in(dir: &Path, t: &str) {
        use std::io::Write;
        use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
        if !valid(t) {
            return;
        }
        let _ = std::fs::DirBuilder::new().recursive(true).mode(0o700).create(dir);
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or_default();
        let tmp = dir.join(format!(".{FILE}.{}.{nanos}", std::process::id()));
        let written = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp)
            .and_then(|mut f| f.write_all(t.as_bytes()));
        if written.is_ok() && std::fs::rename(&tmp, dir.join(FILE)).is_ok() {
            return;
        }
        let _ = std::fs::remove_file(&tmp);
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use std::os::unix::fs::PermissionsExt;

        #[test]
        fn a_synthetic_shortcuts_changed_body_is_read_and_a_revoked_stop_is_lost() {
            use std::collections::HashMap;
            use zbus::zvariant::{OwnedObjectPath, OwnedValue};
            let mut stop = HashMap::new();
            stop.insert(
                "trigger_description".to_string(),
                OwnedValue::from(zbus::zvariant::Str::from("")),
            );
            let mut talk = HashMap::new();
            talk.insert(
                "trigger_description".to_string(),
                OwnedValue::from(zbus::zvariant::Str::from("Super+T")),
            );
            let body: super::super::ChangedShortcuts = (
                OwnedObjectPath::try_from("/org/freedesktop/portal/desktop/session/1_1/t").unwrap(),
                vec![
                    (crate::monitor::STOP_SHORTCUT_ID.to_string(), stop),
                    (crate::monitor::TALK_SHORTCUT_ID.to_string(), talk),
                ],
            );
            let ids = super::super::changed_triggers(body.1);
            assert_eq!(ids[1].1, "Super+T");
            assert_eq!(ids[0].1, "");
            assert!(!crate::monitor::still_bound(&ids, true));
        }

        #[test]
        fn only_one_of_many_simultaneous_claims_gets_the_token() {
            let d = scratch("race");
            for _ in 0..50 {
                save_in(&d, "tok-123");
                let barrier = std::sync::Arc::new(std::sync::Barrier::new(4));
                let wins: usize = (0..4)
                    .map(|_| {
                        let (b, d) = (barrier.clone(), d.clone());
                        std::thread::spawn(move || {
                            b.wait();
                            claim_in(&d).is_some()
                        })
                    })
                    .collect::<Vec<_>>()
                    .into_iter()
                    .map(|h| usize::from(h.join().unwrap()))
                    .sum();
                assert_eq!(wins, 1);
            }
            let left: Vec<_> = std::fs::read_dir(&d).unwrap().collect();
            assert!(left.is_empty(), "claim files are cleaned up: {left:?}");
            let _ = std::fs::remove_dir_all(&d);
        }

        #[test]
        fn a_desktop_entry_says_which_program_it_runs() {
            let e = crate::portal_dbus::desktop_entry("/opt/my \"apps\"/freefall-linux");
            assert_eq!(
                crate::portal_dbus::entry_exec(&e).as_deref(),
                Some("/opt/my \"apps\"/freefall-linux")
            );
            assert!(e.contains("X-Cachivache-Generated=true"));
            assert_eq!(
                crate::portal_dbus::entry_exec("[Desktop Entry]\nExec=/usr/bin/x --flag\n").as_deref(),
                Some("/usr/bin/x")
            );
            assert_eq!(crate::portal_dbus::entry_exec("[Desktop Entry]\n"), None);
        }

        #[test]
        fn the_desktop_entry_names_this_binary_and_stays_hidden() {
            let e = crate::portal_dbus::desktop_entry("/opt/my \"apps\"/freefall-linux");
            assert!(e.starts_with("[Desktop Entry]\nType=Application\n"), "{e}");
            assert!(e.contains("Exec=\"/opt/my \\\"apps\\\"/freefall-linux\"\n"), "{e}");
            assert!(e.contains("NoDisplay=true"), "{e}");
        }

        fn scratch(name: &str) -> PathBuf {
            let d = std::env::temp_dir().join(format!("cv-restore-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&d);
            d
        }

        #[test]
        fn a_token_is_offered_once_and_kept_private() {
            let d = scratch("once");
            assert_eq!(claim_in(&d), None);
            save_in(&d, "1b4e28ba-2fa1-11d2-883f-0016d3cca427");
            let mode = std::fs::metadata(d.join(FILE)).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o600);
            assert_eq!(claim_in(&d).as_deref(), Some("1b4e28ba-2fa1-11d2-883f-0016d3cca427"));
            assert_eq!(claim_in(&d), None, "a spent token is not offered again");
            let _ = std::fs::remove_dir_all(&d);
        }

        #[test]
        fn a_broad_leftover_file_never_widens_the_token() {
            let d = scratch("leftover");
            std::fs::create_dir_all(&d).unwrap();
            std::fs::write(d.join(FILE), "old").unwrap();
            std::fs::set_permissions(d.join(FILE), std::fs::Permissions::from_mode(0o644)).unwrap();
            save_in(&d, "new-token");
            let mode = std::fs::metadata(d.join(FILE)).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o600);
            assert_eq!(claim_in(&d).as_deref(), Some("new-token"));
            let _ = std::fs::remove_dir_all(&d);
        }

        #[test]
        fn junk_is_ignored() {
            let d = scratch("junk");
            std::fs::create_dir_all(&d).unwrap();
            std::fs::write(d.join(FILE), "bad token\n").unwrap();
            assert_eq!(claim_in(&d), None);
            save_in(&d, "has space");
            assert_eq!(claim_in(&d), None);
            assert_eq!(token_of(&Value::from("ok-1")).as_deref(), Some("ok-1"));
            assert_eq!(token_of(&Value::from(7u32)), None);
            let _ = std::fs::remove_dir_all(&d);
        }
    }
}
