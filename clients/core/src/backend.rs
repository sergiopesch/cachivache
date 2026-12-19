//! The OS seams. Each client implements these for its platform; `fakes`
//! implements them for tests on any OS.

use crate::plan::PlannedEvent;
use crate::privacy::{AxNode, CapturePlan, ProcessProbe, TargetBinding, WindowInfo};
use crate::protocol::{AxElement, DisplayInfo, Mode};

/// One encoded frame.
#[derive(Debug, Clone)]
pub struct Frame {
    pub jpeg: Vec<u8>,
    pub width: u32,
    pub height: u32,
    /// The process the pixels came from: Some(binding) for a Private-mode
    /// frame built only from that process's windows, None for full screen.
    pub owner: Option<TargetBinding>,
}

pub trait Capture {
    fn displays(&self) -> Vec<DisplayInfo>;
    /// `[x, y, w, h]` of a display in global points.
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]>;
    /// Top-level windows with their owning process (for Private mode).
    fn windows(&self) -> Vec<WindowInfo>;
    /// Capture what `plan` allows: its region, masked to `plan.keep` when set.
    /// Windows: Windows.Graphics.Capture (per window in Private mode).
    /// Linux: X11 per-window capture, or the ScreenCast portal on Wayland.
    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String>;
    /// When the pixels of the last grabbed frame were acquired. A stream
    /// that hands out a buffered frame says when the source produced it, or
    /// that it cannot tell: then the frame carries no freshness proof.
    fn last_acquired(&self) -> Acquired {
        Acquired::DuringGrab
    }
}

/// The default audio output's level, as `wpctl get-volume` reports it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VolumeLevel {
    /// Percent, 0 to 150 (wpctl allows boost above 100).
    pub percent: u16,
    pub muted: bool,
}

impl VolumeLevel {
    pub fn to_json(self) -> serde_json::Value {
        serde_json::json!({ "percent": self.percent, "muted": self.muted })
    }
}

/// When a grabbed frame's pixels were acquired (`Capture::last_acquired`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Acquired {
    /// Read from the screen during `grab`: its start is the acquisition time.
    DuringGrab,
    /// Produced by the source at this instant (the source's own timestamp,
    /// not when the copy was made or delivered).
    At(std::time::Instant),
    /// A buffered frame of unknown age: no proof it is newer than anything.
    Unknown,
}

#[derive(Debug, Clone, PartialEq)]
pub enum AxAction {
    Press,
    Focus,
    Insert(String),
}

pub trait Accessibility {
    /// The bound target's accessibility tree, rects in pixels of the frame
    /// that shows `region` at `frame` size. Reads only that process.
    /// Windows: UI Automation. Linux: AT-SPI.
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String>;
    /// Act on an element without the pointer (invoke, focus, set value).
    /// Returns the `observed.via` value: ax-press, ax-focus, ax-insert, ax-value.
    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String>;
}

pub trait Input {
    /// `input_backend` in session.create.
    fn name(&self) -> &'static str;
    /// Post events. Background mode delivers to `target` only (no pointer
    /// takeover); drive mode posts system input. Returns `observed.via`.
    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String>;
    /// Keys and buttons the agent holds down now (`plan::Held::names`). A
    /// backend that posts system input tracks them, leaves them out of its
    /// "user holds a modifier" check, and lets go of them in `release_all`.
    fn held(&self) -> Vec<String> {
        Vec::new()
    }
    /// Let go of everything the agent holds; returns what was released. The
    /// session calls it on Esc twice, user takeover, a failed post, `release
    /// all` and exit. A backend whose post fails part way through also
    /// releases before returning the error.
    fn release_all(&mut self) -> Result<Vec<String>, String> {
        Ok(Vec::new())
    }
    /// Let go as a stop does (Esc twice, takeover, a failed post, exit): a
    /// held mouse button first goes back to where it went down
    /// (`Held::let_go_events`), so the control it was dragged onto does not
    /// fire. Backends that hold a button override it.
    fn let_go(&mut self) -> Result<Vec<String>, String> {
        self.release_all()
    }
}

/// How to resolve a name after the session checks the target.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum OpenScope {
    /// Ordinary app and folder names.
    Normal,
    /// Ordinary app names only, even when a folder shares the target name.
    Private,
    /// An explicit app-only request can also use package aliases.
    AppOnly,
}

/// System actions that post no input events: opens an app or a folder by
/// the name the model wrote (`open "Files"`), and sets the volume. Actions run
/// only outside dry-run, after the mode and Private-mode checks.
pub trait Launcher {
    /// Opt in only when the launcher implements app-only name resolution.
    fn supports_app_only(&self) -> bool {
        false
    }

    /// Opt in only when `bluetooth_exact` and `audio_output_exact` work.
    fn supports_exact_devices(&self) -> bool {
        false
    }

    fn supports_brave_snap(&self) -> bool {
        false
    }

    /// An explicit desktop ID can narrow an app-only lookup.
    fn supports_desktop_id(&self) -> bool {
        false
    }

    /// `open "https://…"` hands a web address to the default browser.
    fn supports_url(&self) -> bool {
        false
    }

    /// The default browser for web addresses is Brave.
    fn supports_url_brave(&self) -> bool {
        false
    }

    /// Opt in only when `open_address_in` is implemented.
    fn supports_url_in_app(&self) -> bool {
        false
    }

    /// Show the https `address` in the installed web browser `name` (a
    /// tab or a window of that browser, as it chooses). Never the default
    /// browser, never an app that is not a web browser. Returns how it was
    /// done (for `via`). Called only outside dry-run, full-screen sessions.
    fn open_address_in(&self, _name: &str, _address: &str) -> Result<&'static str, String> {
        Err("bad_command: this client cannot open an address in a named browser".into())
    }

    /// Opt in only when `quit` is implemented.
    fn supports_quit(&self) -> bool {
        false
    }

    /// Ask the running app `name` to quit: a polite request the app may
    /// answer with its own "save changes?" prompt, never a forced kill.
    /// Returns how it was done (for `via`). Called only outside dry-run.
    fn quit(&self, _name: &str) -> Result<&'static str, String> {
        Err("bad_command: this client cannot quit apps yet".into())
    }

    /// Opt in only when `minimise` is implemented.
    fn supports_minimise(&self) -> bool {
        false
    }

    /// Minimise the shown windows of the running app `name`. Nothing is
    /// closed. Returns how it was done (for `via`). Called only outside
    /// dry-run.
    fn minimise(&self, _name: &str) -> Result<&'static str, String> {
        Err("bad_command: this client cannot minimise apps yet".into())
    }

    /// Launch or bring forward `name`. Returns how it was done (for `via`).
    /// Only `OpenScope::Normal` may resolve to a folder.
    fn open(&self, name: &str, scope: OpenScope) -> Result<&'static str, String>;

    /// Change the default audio output's volume (`volume` lines other than
    /// `volume output`). Called
    /// only outside dry-run, after the mode checks.
    fn volume(&self, _change: &crate::lines::Volume) -> Result<&'static str, String> {
        Err("bad_command: this client cannot change the volume yet".into())
    }

    /// The default output's level and mute state, read around a `volume`
    /// change so the brain can offer Undo. None: unknown (no Undo offered).
    fn volume_level(&self) -> Option<VolumeLevel> {
        None
    }

    /// Drive the music app (`media` lines). Starting the app can take a
    /// few seconds, so it runs in the background like Bluetooth. Called only
    /// outside dry-run, after the mode checks.
    fn media(&self, _op: &crate::lines::Media) -> Result<Box<dyn Pending>, String> {
        Err("bad_command: this client cannot control music yet".into())
    }

    /// The client can run `media` lines (advertised as `media.mpris`).
    fn supports_media(&self) -> bool {
        false
    }

    /// Connect (or disconnect) the already paired Bluetooth device `device`
    /// names (`bluetooth` lines). Never pairs. Called only outside dry-run,
    /// after the mode checks.
    /// The call can take seconds, so it runs in the background: the session
    /// polls it and keeps reading the stop shortcut meanwhile.
    fn bluetooth(&self, _connect: bool, _device: &str) -> Result<Box<dyn Pending>, String> {
        Err("bad_command: this client cannot use Bluetooth yet".into())
    }

    /// Make the output `device` names the default (`volume output` lines).
    /// Finding it takes several calls, so it runs in the background like
    /// `bluetooth`; cancelled, it never switches (or switches back).
    fn audio_output(&self, _device: &str) -> Result<Box<dyn Pending>, String> {
        Err("bad_command: this client cannot choose the audio output yet".into())
    }

    /// `bluetooth` for the one paired device whose alias is exactly
    /// `alias` (a card's Undo): never a kind, word or partial match.
    fn bluetooth_exact(&self, _connect: bool, _alias: &str) -> Result<Box<dyn Pending>, String> {
        Err("bad_command: this client cannot name an exact Bluetooth device".into())
    }

    /// `audio_output` for the one output named exactly `name`.
    fn audio_output_exact(&self, _name: &str) -> Result<Box<dyn Pending>, String> {
        Err("bad_command: this client cannot name an exact audio output".into())
    }

    /// Wi-Fi on or off, or join or leave a saved network (`wifi` lines).
    /// Runs in the background like `bluetooth`; cancelled, it changes
    /// nothing or undoes what it did.
    fn wifi(&self, _op: &crate::lines::Wifi) -> Result<Box<dyn Pending>, String> {
        Err("bad_command: this client cannot control Wi-Fi yet".into())
    }
}

/// A system action still running. The session polls it between checks of
/// the user's input, and cancels it when the user stops the agent.
pub trait Pending {
    /// The outcome, once it is done (`via` or the error).
    fn poll(&mut self) -> Option<Result<&'static str, String>>;
    /// After a successful `poll`: what the action changed, merged into the
    /// result's `observed` so the brain can offer an exact Undo (the
    /// Bluetooth device it connected, the output it switched from).
    fn observed(&self) -> Option<serde_json::Value> {
        None
    }
    /// The user stopped the agent: undo whatever the action may still do.
    /// Returns a note for the user when the undo could not be confirmed
    /// (for example "check Wi-Fi in Settings"), carried in the result.
    fn cancel(&mut self) -> Option<String>;
}

/// An action that finished before it was returned.
pub struct Done(pub Option<Result<&'static str, String>>);

impl Pending for Done {
    fn poll(&mut self) -> Option<Result<&'static str, String>> {
        self.0.take()
    }

    fn cancel(&mut self) -> Option<String> {
        None
    }
}

/// For clients that cannot open apps yet: says so instead of acknowledging.
pub struct NoLauncher;

impl Launcher for NoLauncher {
    fn open(&self, _name: &str, _scope: OpenScope) -> Result<&'static str, String> {
        Err("bad_command: this client cannot open apps or folders yet".into())
    }
}

/// Every OS seam a client needs, boxed so the session is OS-neutral.
pub struct Backends {
    pub capture: Box<dyn Capture>,
    pub ax: Box<dyn Accessibility>,
    pub input: Box<dyn Input>,
    pub probe: Box<dyn ProcessProbe>,
}
