//! `wifi` lines through NetworkManager's `nmcli`: the radio on or off, and
//! joining or leaving a *saved* Wi-Fi connection by name. Never creates a
//! connection, scans for new networks or asks for a password, so a network
//! the user never joined in GNOME's settings cannot be reached from here.
//! Hotspot (access point, ad-hoc, mesh) profiles are never joined.
//! Plain std, so it also builds in the Windows cross-check.
//!
//! Every change runs on a worker thread as a [`Pending`], so the session
//! keeps reading the stop shortcut. Stopped before the change, nothing
//! happens. Stopped while or after it ran, or failed after it was sent
//! (a timeout, a join that failed after NetworkManager dropped the old
//! network), it is undone: the radio back to its old state and the network
//! that was in use rejoined, a joined network left. A join NetworkManager
//! was already running on its own is only watched, never taken over. The
//! whole line, undo included, fits in 26 s, inside the brain's 30 s wait.

use std::ffi::OsString;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use freefall_client_core::backend::Pending;
use freefall_client_core::lines::Wifi;

const WIFI_TYPE: &str = "802-11-wireless";
/// Listing and the radio answer at once.
const QUICK: Duration = Duration::from_secs(3);
const UNCONFIRMED: &str = "wifi: Stop could not confirm that the Wi-Fi join was cancelled: NetworkManager never acknowledged it before the time ran out, and may still join that network; check Wi-Fi in Settings";
const UNDO_UNCONFIRMED: &str = "wifi: Stop could not confirm that the Wi-Fi change was undone; check Wi-Fi in Settings";
const UNCONFIRMED_CHANGE: &str = "wifi: Stop could not confirm that the Wi-Fi change was cancelled: NetworkManager may still carry it out; check Wi-Fi in Settings";
const STOPPED_EARLY: &str = "wifi_failed: stopped before the change was sent; nothing was changed";
const TOO_SLOW: &str = "wifi_failed: NetworkManager is too slow to answer; nothing was changed";
/// `nmcli --wait` for activation, and our own hard limit a little past it.
const JOIN_WAIT_S: u64 = 14;
const JOIN: Duration = Duration::from_secs(JOIN_WAIT_S + 3);
/// Rejoining after the radio comes back needs the device up first.
const REJOIN: Duration = Duration::from_secs(7);
/// The whole line, undo included, stays under the brain's 30 s wait for a
/// command result (`WireSink.execute`).
const BUDGET: Duration = Duration::from_secs(26);
const OBSERVE_EVERY: Duration = Duration::from_millis(300);
/// Between rejoin attempts the adapter refused (still coming back).
const REJOIN_RETRY: Duration = Duration::from_millis(500);
/// A profile seen up during rollback must stay up this long to be left
/// alone: the stopped change may still be taking it down.
const SETTLE: Duration = Duration::from_millis(1000);
/// After Stop kills a `connection up`, NetworkManager may still act on
/// the join request it already received but had not shown yet (a busy
/// daemon). Undoing a join watches the old network at least this long, so
/// a late switch is reversed too.
const LATE_JOIN: Duration = Duration::from_secs(2);
const SETTLE_POLL: Duration = Duration::from_millis(100);
const MAX_LISTED: usize = 10;
/// Past the line's deadline, how long Stop still waits for the worker (a
/// killed call being reaped) before the client may exit.
const EXIT_SLACK: Duration = Duration::from_secs(2);
/// Below this, there is no time to change anything safely: fail instead.
const MIN_APPLY: Duration = Duration::from_secs(1);

#[derive(Debug, Clone)]
pub struct Nmcli {
    program: PathBuf,
    /// Tests shorten the change's own call (the join, the radio switch)
    /// to this; discovery and rollback keep their limits.
    apply_cap: Option<Duration>,
    /// NetworkManager's state file, which keeps the Wi-Fi setting it
    /// saves (`WirelessEnabled`) apart from blocks it does not own.
    state_file: PathBuf,
    /// Where to find the running NetworkManager (`/proc`), whose
    /// `--state-file` option moves that file. None (tests): `state_file`.
    proc_dir: Option<PathBuf>,
    /// The kernel's network interfaces (`/sys/class/net`).
    net_dir: PathBuf,
    /// The kernel's rfkill switches (`/sys/class/rfkill`).
    rfkill: PathBuf,
    /// Tests: profile flags as lines `<uuid> <flags>` (missing: 0) instead
    /// of asking NetworkManager over D-Bus.
    profile_flags_file: Option<PathBuf>,
    /// Tests: UUIDs (one per line) whose saved profile differs from what
    /// is applied, instead of comparing them over D-Bus.
    edited_file: Option<PathBuf>,
    /// Tests: the final snapshot comes from the program (`__snapshot`:
    /// the radio line, then the listing, in one call) instead of D-Bus.
    snapshot_from_program: bool,
}

impl Default for Nmcli {
    fn default() -> Self {
        Nmcli {
            program: "nmcli".into(),
            apply_cap: None,
            state_file: "/var/lib/NetworkManager/NetworkManager.state".into(),
            proc_dir: Some("/proc".into()),
            net_dir: "/sys/class/net".into(),
            rfkill: "/sys/class/rfkill".into(),
            profile_flags_file: None,
            edited_file: None,
            snapshot_from_program: false,
        }
    }
}

impl Nmcli {
    /// Another nmcli (tests): its state file and rfkill switches are read
    /// from next to it.
    pub fn with_program(program: impl Into<PathBuf>) -> Self {
        let program: PathBuf = program.into();
        let dir = program.parent().unwrap_or(std::path::Path::new(".")).to_path_buf();
        Nmcli {
            program,
            apply_cap: None,
            state_file: dir.join("NetworkManager.state"),
            proc_dir: None,
            net_dir: dir.join("net"),
            rfkill: dir.join("rfkill"),
            profile_flags_file: Some(dir.join("profile_flags")),
            edited_file: Some(dir.join("edited")),
            snapshot_from_program: true,
        }
    }

    /// The radio (`[WIFI-HW, WIFI]` as nmcli words) and the (UUID,
    /// interface) pairs of the Wi-Fi connections that are up or coming up,
    /// read in one go, so nothing can change between the two.
    /// No read starts once `deadline` has passed, and each waits at most
    /// QUICK or the time left.
    fn snapshot(&self, deadline: Instant) -> Result<(Vec<String>, UpSet), String> {
        let left = QUICK.min(deadline.saturating_duration_since(Instant::now()));
        if left.is_zero() {
            return Err(TOO_SLOW.into());
        }
        if self.snapshot_from_program {
            let out = self.run(&["__snapshot"], left)?;
            let (radio, listing) = out.split_once('\n').unwrap_or((out.as_str(), ""));
            let up = up_set(&saved_for_change(listing)?);
            return Ok((terse_fields(radio.trim()), up));
        }
        within(deadline, move || snapshot_dbus(deadline))
    }

    /// NetworkManager's flags for the profile `uuid`
    /// (`Settings.Connection.Flags`). nmcli does not show them.
    fn profile_flags(&self, uuid: &str) -> Result<u32, String> {
        if let Some(file) = &self.profile_flags_file {
            let text = std::fs::read_to_string(file).unwrap_or_default();
            return Ok(text
                .lines()
                .filter_map(|l| l.split_once(' '))
                .find(|(u, _)| *u == uuid)
                .and_then(|(_, n)| n.trim().parse().ok())
                .unwrap_or(0));
        }
        profile_flags_dbus(uuid)
    }

    /// Whether the saved profile `uuid` was edited since it was applied on
    /// `device` (NetworkManager keeps the two apart while it is up): then a
    /// rejoin would join the edited network, not the one left.
    /// Ends by `deadline`, and at once on `stop` (nothing is sent).
    fn edited_since_joined(
        &self,
        uuid: &str,
        device: &str,
        stop: &AtomicBool,
        deadline: Instant,
    ) -> Result<bool, String> {
        if let Some(file) = &self.edited_file {
            let text = std::fs::read_to_string(file).unwrap_or_default();
            return Ok(text.lines().any(|l| l.trim() == uuid));
        }
        let (uuid, device) = (uuid.to_string(), device.to_string());
        within_or_stop(deadline, stop, move || {
            edited_since_joined_dbus(&uuid, &device, deadline)
        })
    }

    /// Whether a Wi-Fi rfkill switch is not soft-blocked. NetworkManager
    /// sets that block on every Wi-Fi switch when it turns Wi-Fi off, and
    /// lifts it when it turns Wi-Fi on. No switches at all: false.
    fn wifi_switch_unblocked(&self) -> Result<bool, String> {
        let fail =
            |e: std::io::Error| format!("wifi_failed: could not read the rfkill switches ({e}); nothing was changed");
        let entries = match std::fs::read_dir(&self.rfkill) {
            Ok(e) => e,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
            Err(e) => return Err(fail(e)),
        };
        for entry in entries {
            let dir = entry.map_err(fail)?.path();
            let kind = std::fs::read_to_string(dir.join("type")).map_err(fail)?;
            if kind.trim() == "wlan" && std::fs::read_to_string(dir.join("soft")).map_err(fail)?.trim() == "0" {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// NetworkManager's Wi-Fi devices: the managed ones, and the unmanaged.
    fn wifi_devices(
        &self,
        nm: &impl Fn(&[&str], Duration) -> Result<String, String>,
    ) -> Result<(std::collections::HashSet<String>, Vec<String>), String> {
        let out = nm(&["-t", "-f", "DEVICE,TYPE,STATE", "device"], QUICK)?;
        let mut managed = std::collections::HashSet::new();
        let mut candidates = Vec::new();
        for l in out.lines() {
            let f = terse_fields(l);
            let [dev, kind, state] = f.as_slice() else {
                return Err(format!("wifi_failed: unexpected nmcli line {l:?}"));
            };
            if kind != "wifi" {
                continue;
            }
            if state == "unmanaged" {
                candidates.push(dev.clone());
            } else {
                managed.insert(dev.clone());
            }
        }
        Ok((managed, candidates))
    }

    /// A Wi-Fi interface NetworkManager does not manage but that is up (an
    /// access point started by hand, or a monitor-mode capture, which
    /// NetworkManager does not even list). Turning the radio off closes it,
    /// and nothing here could open it again. Looks at both NetworkManager's
    /// unmanaged Wi-Fi devices and the kernel's wireless interfaces.
    ///
    /// The first interface that is up among `unmanaged` and the kernel's
    /// wireless interfaces outside `managed`. Reads only `/sys`, never
    /// NetworkManager, so it is quick enough to run right before a change.
    fn kernel_wifi_up_outside(
        &self,
        managed: &std::collections::HashSet<String>,
        unmanaged: &[String],
    ) -> Result<Option<String>, String> {
        let mut candidates = unmanaged.to_vec();
        let fail = |e: std::io::Error| {
            format!("wifi_failed: could not read the network interfaces ({e}); nothing was changed")
        };
        // No inventory (a missing or unreadable /sys/class/net) refuses:
        // "none" and "could not look" are not the same.
        for entry in std::fs::read_dir(&self.net_dir).map_err(fail)? {
            let entry = entry.map_err(fail)?;
            let name = entry.file_name().to_string_lossy().into_owned();
            // Wireless interfaces have a `phy80211` link.
            if entry.path().join("phy80211").try_exists().map_err(fail)?
                && !managed.contains(&name)
                && !candidates.contains(&name)
            {
                candidates.push(name);
            }
        }
        for dev in candidates {
            // IFF_UP (0x1) in the interface flags; unreadable counts as up.
            let up = std::fs::read_to_string(self.net_dir.join(&dev).join("flags"))
                .ok()
                .and_then(|t| u32::from_str_radix(t.trim().trim_start_matches("0x"), 16).ok())
                .is_none_or(|flags| flags & 1 != 0);
            if up {
                return Ok(Some(dev));
            }
        }
        Ok(None)
    }

    /// Whether any Wi-Fi rfkill switch is hard-blocked (`hard` is 1).
    /// No switches at all: false.
    fn wifi_switch_hard_blocked(&self) -> Result<bool, String> {
        let fail =
            |e: std::io::Error| format!("wifi_failed: could not read the rfkill switches ({e}); nothing was changed");
        let entries = match std::fs::read_dir(&self.rfkill) {
            Ok(e) => e,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
            Err(e) => return Err(fail(e)),
        };
        for entry in entries {
            let dir = entry.map_err(fail)?.path();
            let kind = std::fs::read_to_string(dir.join("type")).map_err(fail)?;
            if kind.trim() == "wlan" && std::fs::read_to_string(dir.join("hard")).map_err(fail)?.trim() != "0" {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// The Wi-Fi setting NetworkManager saves (`WirelessEnabled` in its
    /// state file; on when the file or key is missing, its default).
    /// NetworkManager reports Wi-Fi off both when this is off and when an
    /// outside switch blocks it (airplane mode), and turning it off itself
    /// also sets the kernel rfkill block, so only this tells them apart.
    fn saved_wifi_setting(&self) -> Result<bool, String> {
        let state_file = match &self.proc_dir {
            Some(proc) => daemon_state_file(proc, &self.state_file)?,
            None => self.state_file.clone(),
        };
        let text = match std::fs::read_to_string(&state_file) {
            Ok(t) => t,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(true),
            // Standard installs keep NetworkManager's state directory
            // root-only. NetworkManager's own view cannot tell "off" from
            // an outside block (airplane mode), and Stop's "radio wifi off"
            // would save "off" over a preference that was on: refuse.
            Err(e) if e.kind() == std::io::ErrorKind::PermissionDenied => {
                return Err(format!(
                    "wifi_failed: could not read NetworkManager's saved Wi-Fi setting ({e}), so Stop could not restore it; turn Wi-Fi on in Settings. Nothing was changed"
                ));
            }
            Err(e) => {
                return Err(format!(
                    "wifi_failed: could not read NetworkManager's saved Wi-Fi setting ({e}); turn Wi-Fi on in Settings. Nothing was changed"
                ));
            }
        };
        let mut in_main = false;
        let mut value = None;
        for line in text.lines().map(str::trim) {
            if line.starts_with('[') {
                in_main = line == "[main]";
            } else if in_main && let Some(v) = line.strip_prefix("WirelessEnabled=") {
                value = Some(v.trim().to_ascii_lowercase());
            }
        }
        match value.as_deref() {
            None | Some("true") => Ok(true),
            Some("false") => Ok(false),
            Some(other) => Err(format!(
                "wifi_failed: unexpected saved Wi-Fi setting {other:?}; turn Wi-Fi on in Settings. Nothing was changed"
            )),
        }
    }

    /// Cap the change's own call (tests).
    pub fn with_apply_cap(mut self, cap: Duration) -> Self {
        self.apply_cap = Some(cap);
        self
    }

    fn run(&self, args: &[&str], wait: Duration) -> Result<String, String> {
        self.run_until(args, wait, None).map_err(String::from)
    }

    fn run_until(
        &self,
        args: &[&str],
        wait: Duration,
        stop: Option<&AtomicBool>,
    ) -> Result<String, crate::tool::Failure> {
        // Never colored: an inherited CLICOLOR_FORCE would add ANSI codes to
        // the terse output parsed below.
        let args: Vec<OsString> = ["--colors", "no"].iter().chain(args).map(OsString::from).collect();
        // The states parsed below ("enabled", "yes") are only English in
        // the C locale.
        let env = [("LC_ALL", "C.UTF-8"), ("LANG", "C.UTF-8")];
        crate::tool::run_until(&self.program, "nmcli", &args, &env, wait, "wifi_failed", stop)
    }
}

/// One saved connection from `nmcli -t -f NAME,UUID,TYPE,ACTIVE connection
/// show`. Names can repeat (across types too), so changes use the UUID.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Saved {
    pub name: String,
    pub uuid: String,
    /// An active-connection object exists (it may still be activating).
    pub active: bool,
    /// Fully up (`STATE` is `activated`).
    pub connected: bool,
    /// The interface it is active on (`DEVICE`), empty when inactive.
    pub device: String,
    /// `STATE`: activating, activated, deactivating, or empty.
    pub state: String,
}

impl Saved {
    /// Connected or connecting; a profile still going down is not up,
    /// although ACTIVE stays `yes` until it is gone.
    pub fn is_up(&self) -> bool {
        self.connected || self.state == "activating"
    }
}

/// Split one `nmcli -t` line: fields end at an unescaped `:`; `\:` and
/// `\\` are a literal colon and backslash.
pub fn terse_fields(line: &str) -> Vec<String> {
    let mut fields = vec![String::new()];
    let mut chars = line.chars();
    while let Some(c) = chars.next() {
        match c {
            '\\' => {
                if let Some(n) = chars.next() {
                    fields.last_mut().expect("one").push(n);
                }
            }
            ':' => fields.push(String::new()),
            c => fields.last_mut().expect("one").push(c),
        }
    }
    fields
}

/// The saved Wi-Fi connections, in nmcli's order. An ACTIVE value other
/// than `yes`/`no` fails the step: never guess a connection is inactive.
pub fn saved_wifi(listing: &str) -> Result<Vec<Saved>, String> {
    let mut saved = Vec::new();
    for l in listing.lines().filter(|l| !l.trim().is_empty()) {
        let f = terse_fields(l);
        let [name, uuid, kind, active, state, device] = f.as_slice() else {
            return Err(format!("wifi_failed: unexpected nmcli line {l:?}"));
        };
        if kind != WIFI_TYPE {
            continue;
        }
        let active = match active.as_str() {
            "yes" => true,
            "no" => false,
            other => return Err(format!("wifi_failed: unexpected nmcli ACTIVE value {other:?}")),
        };
        if name.is_empty() || uuid.is_empty() {
            return Err(format!("wifi_failed: unexpected nmcli line {l:?}"));
        }
        saved.push(Saved {
            name: name.clone(),
            uuid: uuid.clone(),
            active,
            connected: active && state == "activated",
            device: device.clone(),
            state: state.clone(),
        });
    }
    Ok(saved)
}

const LISTING_ARGS: [&str; 5] = ["-t", "-f", "NAME,UUID,TYPE,ACTIVE,STATE,DEVICE", "connection", "show"];

/// The saved Wi-Fi profiles, for a change that can take the network down.
/// A NetworkManager VPN started by hand (type `vpn`) drops with the device
/// under it and does not come back on its own, so Stop could not restore
/// it: refuse while one is active, and likewise while a Wi-Fi Direct link
/// is up. WireGuard has its own device and stays.
fn saved_for_change(listing: &str) -> Result<Vec<Saved>, String> {
    let saved = saved_wifi(listing)?;
    for l in listing.lines().filter(|l| !l.trim().is_empty()) {
        if let [name, _, kind, active, ..] = terse_fields(l).as_slice() {
            if kind == "vpn" && active == "yes" {
                return Err(format!(
                    "wifi_failed: the VPN {name:?} is connected and would drop; disconnect it first. Nothing was changed"
                ));
            }
            // Wi-Fi Direct (a wireless display, for one) uses throwaway
            // profiles that nothing brings back once the adapter drops them.
            if kind == "wifi-p2p" && active == "yes" {
                return Err(format!(
                    "wifi_failed: the Wi-Fi Direct link {name:?} (a wireless display?) would drop; end it first. Nothing was changed"
                ));
            }
        }
    }
    Ok(saved)
}

/// The saved network `query` names: the whole name, literal, then trimmed,
/// then ignoring case. Nothing looser: a name that shares the words, or
/// differs in punctuation ("O’Brien" for "O'Brien"), is another network
/// the user did not name. Anything else fails and lists the saved networks
/// (at most ten), so the model can retry with an exact name.
///
/// `is_client` says whether a profile joins networks (a hotspot profile
/// would start an access point instead): profiles it rejects never match.
pub fn pick_network<'a>(
    saved: &'a [Saved],
    query: &str,
    is_client: impl Fn(&Saved) -> Result<bool, String>,
) -> Result<&'a Saved, String> {
    let hotspots = std::cell::Cell::new(false);
    let listed = || {
        let mut names: Vec<String> = saved.iter().take(MAX_LISTED).map(|s| format!("{:?}", s.name)).collect();
        if saved.len() > MAX_LISTED {
            names.push("…".into());
        }
        names.join(", ")
    };
    if saved.is_empty() {
        return Err("wifi_failed: there are no saved Wi-Fi networks; join one in Settings first".into());
    }
    let only_hotspots = || {
        format!(
            "wifi_failed: {query:?} only matches hotspot profiles, which share this computer's connection instead of joining a network; saved: {}",
            listed()
        )
    };
    // `exact`: the name was given literally, so a hotspot with that name
    // fails instead of falling through to a lookalike network.
    let pick = |found: Vec<&'a Saved>, exact: bool| -> Option<Result<&'a Saved, String>> {
        let named = !found.is_empty();
        let mut joinable = Vec::new();
        for s in found {
            match is_client(s) {
                Ok(true) => joinable.push(s),
                Ok(false) => hotspots.set(true),
                Err(e) => return Some(Err(e)),
            }
        }
        match joinable.as_slice() {
            [] if exact && named => Some(Err(only_hotspots())),
            [] => None,
            [one] => Some(Ok(*one)),
            many => Some(Err(format!(
                "wifi_failed: {query:?} matches several saved networks: {}",
                many.iter()
                    .map(|s| format!("{:?}", s.name))
                    .collect::<Vec<_>>()
                    .join(", ")
            ))),
        }
    };
    // The literal name first, spaces and all, so "Office-Guest" or
    // "Office " can pick that profile even when "Office Guest" or "Office"
    // is saved too; then trimmed; then ignoring case.
    if let Some(r) = pick(saved.iter().filter(|s| s.name == query).collect(), true) {
        return r;
    }
    let literal = query.trim();
    if let Some(r) = pick(saved.iter().filter(|s| s.name == literal).collect(), true) {
        return r;
    }
    if let Some(r) = pick(
        saved
            .iter()
            .filter(|s| s.name.to_lowercase() == literal.to_lowercase())
            .collect(),
        true,
    ) {
        return r;
    }
    // A spoken request arrives with the sentence's own full stop ("join
    // Home."): only when no saved name has it, the name without it.
    let bare = literal.trim_end_matches(['.', '!']).trim_end();
    if bare != literal && !bare.is_empty() {
        if let Some(r) = pick(saved.iter().filter(|s| s.name == bare).collect(), true) {
            return r;
        }
        if let Some(r) = pick(
            saved
                .iter()
                .filter(|s| s.name.to_lowercase() == bare.to_lowercase())
                .collect(),
            true,
        ) {
            return r;
        }
    }
    // Never a name that only shares the words asked for ("Office" is not
    // "Office Guest"). The error lists the names to retry with.
    if hotspots.get() {
        return Err(only_hotspots());
    }
    Err(format!(
        "wifi_failed: no saved Wi-Fi network matches {query:?} (new networks are joined in Settings); saved: {}",
        listed()
    ))
}

/// What a `wifi` line does once the current state is known.
#[derive(Debug, PartialEq, Eq)]
enum Plan {
    /// Already as asked: nothing to change.
    Nothing,
    /// NetworkManager is already joining this profile on its own: wait for
    /// it to finish, but never take it over (Stop leaves it alone).
    Observe { uuid: String },
    /// Run `apply`. If it fails, times out or the user stops it, run every
    /// `undo` step, in order (each with its own limit).
    Change {
        apply: Vec<String>,
        wait: Duration,
        undo: Undo,
        /// The profile `apply` joins, if it is a join: Stop then lets
        /// nmcli run until NetworkManager shows that join (see
        /// [`await_shown`]).
        joins: Option<String>,
    },
}

fn refs(v: &[String]) -> Vec<&str> {
    v.iter().map(String::as_str).collect()
}

fn args(a: &[&str]) -> Vec<String> {
    a.iter().map(|s| s.to_string()).collect()
}

/// One rollback step and the limit for its change.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Step {
    /// Bring back a profile that was in use, on the adapter it used, but
    /// only if it is down now: asking NetworkManager to activate a profile
    /// that is still up restarts it, which would drop a working connection.
    Rejoin {
        uuid: String,
        device: String,
        wait_s: &'static str,
        /// Keep watching at least this long, even once it is back (see
        /// [`LATE_JOIN`]).
        watch: Duration,
    },
    /// Take a profile down, and keep watching: a join NetworkManager had
    /// accepted but not yet shown may only appear after the first
    /// `connection down` (which then says "not an active connection").
    Leave { uuid: String },
    /// Turn the radio back on after an "off", asking again until
    /// NetworkManager shows it on (the rejoins after it need the radio).
    RadioOn,
    /// Turn the radio back off after an "on", and make sure the kernel
    /// block came back with it (see [`radio_back_off`]).
    RadioOff,
}

type Undo = Vec<(Step, Duration)>;

/// The time a step may take: a rejoin reads the state first.
fn step_cost((step, limit): &(Step, Duration)) -> Duration {
    match step {
        Step::Rejoin { watch, .. } => (*limit + QUICK + SETTLE).max(*watch + SETTLE),
        Step::Leave { .. } => (*limit + QUICK + SETTLE).max(LATE_JOIN + SETTLE),
        Step::RadioOff => radio_back_off_budget(*limit),
        Step::RadioOn => 2 * *limit + SETTLE,
    }
}

/// Run `take_down` whenever `up` holds; done once it has not held for
/// SETTLE, or when time runs out. A failed listing counts as "look again".
/// Done once the profile has been down for SETTLE and at least
/// [`LATE_JOIN`] has passed: a join NetworkManager accepted may only show
/// up later.
fn keep_down(nm: &Nmcli, limit: Duration, up: impl Fn(&[Saved]) -> bool, take_down: &[&str]) {
    let started = Instant::now();
    let end = started + (limit + QUICK + SETTLE).max(LATE_JOIN + SETTLE);
    let mut down_since: Option<Instant> = None;
    loop {
        let left = end.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return;
        }
        match nm.run(&LISTING_ARGS, left.min(QUICK)).and_then(|l| saved_wifi(&l)) {
            Ok(saved) if up(&saved) => {
                down_since = None;
                let left = end.saturating_duration_since(Instant::now());
                let _ = nm.run(take_down, left.min(QUICK));
            }
            Ok(_) => {
                let since = *down_since.get_or_insert_with(Instant::now);
                if since.elapsed() >= SETTLE && started.elapsed() >= LATE_JOIN {
                    return;
                }
            }
            Err(_) => down_since = None,
        }
        std::thread::sleep(SETTLE_POLL.min(end.saturating_duration_since(Instant::now())));
    }
}

/// Wait (until `end`) for NetworkManager to report the Wi-Fi radio `want`.
fn await_radio(nm: &Nmcli, want: &str, end: Instant) -> bool {
    await_radio_until(nm, want, end, None)
}

/// As `await_radio`, but Stop (`stop` set) ends the wait at once, the read
/// in flight included, and counts as not reached.
fn await_radio_until(nm: &Nmcli, want: &str, end: Instant, stop: Option<&AtomicBool>) -> bool {
    let stopped = || stop.is_some_and(|s| s.load(Ordering::SeqCst));
    loop {
        let left = end.saturating_duration_since(Instant::now());
        if left.is_zero() || stopped() {
            return false;
        }
        if let Ok(out) = nm.run_until(&["-t", "-f", "WIFI-HW,WIFI", "radio"], left.min(QUICK), stop)
            && terse_fields(out.trim()).get(1).map(String::as_str) == Some(want)
        {
            return true;
        }
        let pause_end = Instant::now() + SETTLE_POLL.min(end.saturating_duration_since(Instant::now()));
        while !stopped() && Instant::now() < pause_end {
            std::thread::sleep(Duration::from_millis(10).min(pause_end.saturating_duration_since(Instant::now())));
        }
    }
}

/// Undo a "radio wifi on". NetworkManager writes the kernel rfkill block
/// only when its own view of the radio changes, and that view follows the
/// kernel's event a moment after "on". An "off" sent before then saves the
/// setting but leaves the kernel unblocked. So: wait until NetworkManager
/// shows the radio on, turn it off, and if the kernel block still did not
/// come back, go on and off once more (NetworkManager now sees each change).
fn radio_back_off(nm: &Nmcli, limit: Duration) {
    let end = Instant::now() + radio_back_off_budget(limit);
    let left = || end.saturating_duration_since(Instant::now());
    let off = ["radio", "wifi", "off"];
    await_radio(nm, "enabled", Instant::now() + limit);
    let _ = nm.run(&off, left().min(limit));
    // Done once the saved setting is off and no Wi-Fi switch is unblocked.
    let saved_off = || matches!(nm.saved_wifi_setting(), Ok(false));
    let done = || saved_off() && matches!(nm.wifi_switch_unblocked(), Ok(false));
    let by = (Instant::now() + SETTLE).min(end);
    while !done() {
        if Instant::now() >= by {
            break;
        }
        std::thread::sleep(SETTLE_POLL);
    }
    if done() {
        return;
    }
    // The last "off" keeps a whole `limit` of its own, and runs even when
    // an "on" before it failed or timed out: that "on" may have taken effect.
    let off_by = end.checked_sub(limit).unwrap_or(end);
    if saved_off() {
        // Saved off but the kernel block missed: on and off again, so
        // NetworkManager sees each change and writes the block.
        let _ = nm.run(
            &["radio", "wifi", "on"],
            off_by.saturating_duration_since(Instant::now()).min(limit),
        );
        await_radio(nm, "enabled", off_by);
    }
    // Otherwise the first "off" did not take: send it again.
    let _ = nm.run(&off, left().max(limit / 2));
}

/// The time [`radio_back_off`] may take: a wait, "off", the check, then
/// "on", a wait and "off" again.
fn radio_back_off_budget(limit: Duration) -> Duration {
    4 * limit + SETTLE
}

/// Run one rollback step (errors are ignored: the rest still runs).
/// Whether the step saw its own result hold when it ended (the radio as
/// asked, the network activated); false says nothing either way.
fn undo_step(nm: &Nmcli, (step, limit): &(Step, Duration)) -> bool {
    match step {
        Step::RadioOff => {
            radio_back_off(nm, *limit);
            false
        }
        Step::RadioOn => {
            let end = Instant::now() + 2 * *limit + SETTLE;
            loop {
                let left = end.saturating_duration_since(Instant::now());
                if left.is_zero() {
                    return false;
                }
                let _ = nm.run(&["radio", "wifi", "on"], left.min(*limit));
                if await_radio(nm, "enabled", (Instant::now() + SETTLE).min(end)) {
                    return true;
                }
            }
        }
        Step::Leave { uuid } => {
            keep_down(
                nm,
                *limit,
                |saved| saved.iter().any(|s| &s.uuid == uuid && s.active),
                &["connection", "down", "uuid", uuid],
            );
            false
        }
        Step::Rejoin {
            uuid,
            device,
            wait_s,
            watch,
        } => {
            // The adapter may still be coming back (radio just turned on):
            // NetworkManager then refuses the activation at once, so retry
            // until it is accepted. `--wait 0` returns once it is accepted,
            // not joined, so keep watching: done once the profile has been
            // activated on its adapter for SETTLE; while it is activating,
            // wait; if it falls back down (no association, no address), ask
            // again. All until time runs out.
            let started = Instant::now();
            let end = started + (*limit + QUICK + SETTLE).max(*watch + SETTLE);
            let mut up_since: Option<Instant> = None;
            loop {
                let left = end.saturating_duration_since(Instant::now());
                if left.is_zero() {
                    return false;
                }
                let seen = nm
                    .run(&LISTING_ARGS, left.min(QUICK))
                    .and_then(|l| saved_wifi(&l))
                    .map(|saved| {
                        // On the adapter it used, if it had one. ACTIVE stays
                        // `yes` while it is deactivating: not up.
                        saved
                            .into_iter()
                            .find(|s| &s.uuid == uuid && s.is_up() && (device.is_empty() || &s.device == device))
                    });
                // A read that failed proves nothing: `connection up` on a
                // profile that is in fact up would bounce it. Read again.
                let Ok(seen) = seen else {
                    up_since = None;
                    std::thread::sleep(SETTLE_POLL.min(end.saturating_duration_since(Instant::now())));
                    continue;
                };
                match seen {
                    // NetworkManager may still be tearing it down for the
                    // change we just stopped: only trust "joined" once it
                    // has stayed so for SETTLE.
                    Some(s) if s.connected => {
                        let since = *up_since.get_or_insert_with(Instant::now);
                        let settled = since.elapsed() >= SETTLE && started.elapsed() >= *watch;
                        if settled || Instant::now() + SETTLE_POLL >= end {
                            return true;
                        }
                    }
                    Some(_) => up_since = None, // activating: wait for it
                    None => {
                        up_since = None;
                        let mut a = args(&["--wait", wait_s, "connection", "up", "uuid", uuid]);
                        if !device.is_empty() {
                            a.extend(args(&["ifname", device]));
                        }
                        let left = end.saturating_duration_since(Instant::now());
                        if left.is_zero() {
                            return false;
                        }
                        if nm.run(&refs(&a), left).is_err() {
                            std::thread::sleep(REJOIN_RETRY.min(end.saturating_duration_since(Instant::now())));
                            continue;
                        }
                    }
                }
                std::thread::sleep(SETTLE_POLL.min(end.saturating_duration_since(Instant::now())));
            }
        }
    }
}

/// During a join: wait until NetworkManager shows the joined
/// profile as active (true), or nmcli has ended (`ended`: it finished, or
/// the line's apply time ran out and it was killed). No fixed cap: a join
/// NetworkManager has not acknowledged cannot be cancelled by any request,
/// so the only safe moment to undo it is once it shows.
///
/// None when no read finished before nmcli ended (it was too quick to
/// look): that says nothing either way.
fn await_shown(nm: &Nmcli, uuid: &str, ended: &AtomicBool) -> Option<bool> {
    let mut looked = false;
    while !ended.load(Ordering::SeqCst) {
        // Cut short as soon as nmcli ends: the undo must not wait on it.
        let read = nm.run_until(&LISTING_ARGS, QUICK, Some(ended)).map_err(String::from);
        if let Ok(saved) = read.and_then(|l| saved_wifi(&l)) {
            if saved.iter().any(|s| s.uuid == uuid && s.is_up()) {
                return Some(true);
            }
            looked = true;
        }
        std::thread::sleep(SETTLE_POLL);
    }
    looked.then_some(false)
}

/// What one listing (and the radio, when an undo step sets it) shows of
/// the state `undo` restores: whether `joined` is up, and for each step
/// whether it holds (every network to rejoin activated on its adapter,
/// every network to leave down, the radio as it was). None where a read
/// gave no answer: the radio and the listing are read separately, so one
/// failing says nothing about the other. Every read ends by `by` (no read
/// once it has passed), so a check never eats into the undo's time.
fn holds(nm: &Nmcli, undo: &Undo, joined: Option<&str>, by: Instant) -> (Option<bool>, Vec<Option<bool>>) {
    let left = || Some(by.saturating_duration_since(Instant::now())).filter(|d| !d.is_zero());
    // The listing only when a step or the join needs it.
    let needs_listing = joined.is_some()
        || undo
            .iter()
            .any(|(s, _)| matches!(s, Step::Rejoin { .. } | Step::Leave { .. }));
    let saved = if needs_listing {
        left().and_then(|d| nm.run(&LISTING_ARGS, d.min(QUICK)).and_then(|l| saved_wifi(&l)).ok())
    } else {
        None
    };
    let radio = if undo.iter().any(|(s, _)| matches!(s, Step::RadioOn | Step::RadioOff)) {
        left()
            .and_then(|d| nm.run(&["-t", "-f", "WIFI-HW,WIFI", "radio"], d.min(QUICK)).ok())
            .and_then(|r| terse_fields(r.trim()).get(1).cloned())
    } else {
        None
    };
    // No join to check is known not up.
    let joined_up = match joined {
        None => Some(false),
        Some(u) => saved
            .as_ref()
            .map(|saved| saved.iter().any(|s| s.uuid == u && s.is_up())),
    };
    let steps = undo
        .iter()
        .map(|(step, _)| match step {
            // Activated, not only activating: a rejoin can still fail.
            Step::Rejoin { uuid, device, .. } => saved.as_ref().map(|saved| {
                saved
                    .iter()
                    .any(|s| &s.uuid == uuid && s.connected && (device.is_empty() || &s.device == device))
            }),
            Step::Leave { uuid } => saved
                .as_ref()
                .map(|saved| !saved.iter().any(|s| &s.uuid == uuid && s.active)),
            Step::RadioOn => radio.as_deref().map(|r| r == "enabled"),
            // Off as [`radio_back_off`] leaves it: NetworkManager's radio,
            // its saved setting and the kernel block (a radio can show
            // disabled while either of the others is still on).
            Step::RadioOff => radio.as_deref().map(|r| r == "disabled").and_then(|off| {
                if !off {
                    return Some(false);
                }
                let saved = nm.saved_wifi_setting().ok()?;
                let unblocked = nm.wifi_switch_unblocked().ok()?;
                Some(!saved && !unblocked)
            }),
        })
        .collect();
    (joined_up, steps)
}

/// Whether one look shows everything `undo` restores, per [`holds`].
/// None: some read gave no answer.
fn restored(nm: &Nmcli, undo: &Undo, joined: Option<&str>, by: Instant) -> Option<bool> {
    let (joined_up, steps) = holds(nm, undo, joined, by);
    let all = steps.into_iter().collect::<Option<Vec<bool>>>()?;
    Some(!joined_up? && all.into_iter().all(|h| h))
}

/// Run `undo`, then check that it holds, running again whatever a read
/// shows does not (a read that fails is tried again). The checks go on
/// until there is only time left for the steps not yet seen to hold, so
/// they end by `deadline`: once the radio is seen back on, a rejoin still
/// to come keeps its own time, not the whole undo's. While `pending` (a
/// change sent but not yet seen to land, per `landed`) the watch goes on
/// even when all is back. Returns whether it is still pending at the end,
/// and whether a look showed everything back (with nothing pending).
fn undo_verified(
    nm: &Nmcli,
    undo: &Undo,
    joined: Option<&str>,
    deadline: Instant,
    mut pending: bool,
    landed: &dyn Fn(Instant) -> Option<bool>,
) -> (bool, bool) {
    // What each step was last seen to be (None: never seen), first as the
    // step itself saw it end.
    let mut seen: Vec<Option<bool>> = undo.iter().map(|step| undo_step(nm, step).then_some(true)).collect();
    // A change still pending may yet land and undo every step: until it
    // is seen to land, keep time for all of them.
    let until = |seen: &[Option<bool>], pending: bool| {
        let left: Duration = undo
            .iter()
            .zip(seen)
            .filter(|(_, h)| pending || **h != Some(true))
            .map(|(step, _)| step_cost(step))
            .sum();
        deadline.checked_sub(left).unwrap_or_else(Instant::now)
    };
    while Instant::now() < until(&seen, pending) {
        let by = until(&seen, pending);
        if pending && landed(by) == Some(true) {
            pending = false;
        }
        let (joined_up, steps) = holds(nm, undo, joined, by);
        // Success needs this look to show every step. For the time kept
        // per step, a read that gave no answer keeps the last thing seen
        // (a step seen to hold keeps needing no time) until a read shows
        // it does not hold.
        let all = !joined_up.unwrap_or(true) && steps.iter().all(|h| *h == Some(true));
        let off = joined_up == Some(true) || steps.contains(&Some(false));
        seen = steps.iter().zip(&seen).map(|(now, before)| now.or(*before)).collect();
        if off {
            // Look once more before the undo hides it: the change may
            // have landed between the two reads.
            if pending && landed(until(&seen, pending)) == Some(true) {
                pending = false;
            }
            // Only the steps not seen to hold, in order (a join still up
            // needs them all), and only one whose whole time still fits
            // before the deadline: a step seen to hold earlier had its
            // time given to the others, and must not run past Stop's wait.
            // Once a step runs, every later one runs too: a rejoin seen
            // up before the radio was put back may be going down with it.
            // What a step saw at its end counts for the time kept; success
            // still needs the next look.
            // Only a step this look saw hold is skipped: one remembered
            // from before (the radio, say) may have gone with the change.
            let mut ran = false;
            for ((step, h), now) in undo.iter().zip(seen.iter_mut()).zip(&steps) {
                let fits = Instant::now() + step_cost(step) <= deadline;
                if fits && (joined_up == Some(true) || ran || *now != Some(true)) {
                    *h = undo_step(nm, step).then_some(true);
                    ran = true;
                }
            }
        } else if all && !pending {
            return (false, true);
        }
        std::thread::sleep(SETTLE_POLL.min(until(&seen, pending).saturating_duration_since(Instant::now())));
    }
    (pending, false)
}

/// Bring back profiles that were in use, each on its own adapter.
fn rejoin(saved: &[Saved], except: Option<&str>, wait_s: &'static str, limit: Duration, watch: Duration) -> Undo {
    saved
        .iter()
        .filter(|s| s.is_up() && Some(s.uuid.as_str()) != except)
        .map(|s| {
            let step = Step::Rejoin {
                uuid: s.uuid.clone(),
                device: s.device.clone(),
                wait_s,
                watch,
            };
            (step, limit)
        })
        .collect()
}

/// The secret flags read to see whether a profile can be rejoined
/// unattended (flags only: the secrets themselves are never read).
/// Every secret-flag property of the Wi-Fi security and 802.1X settings
/// (NetworkManager 1.8 and later). An nmcli that does not know one of them
/// fails the read, and a failed read refuses the change.
const SECRET_FLAGS: &str = "802-11-wireless-security.psk-flags,802-11-wireless-security.wep-key-flags,\
802-11-wireless-security.leap-password-flags,802-1x.password-flags,802-1x.password-raw-flags,\
802-1x.pin-flags,802-1x.ca-cert-password-flags,802-1x.client-cert-password-flags,\
802-1x.private-key-password-flags,802-1x.phase2-ca-cert-password-flags,\
802-1x.phase2-client-cert-password-flags,802-1x.phase2-private-key-password-flags";

/// Profile flags (`NMSettingsConnectionFlags`) for a profile that
/// NetworkManager deletes once it goes down: NM_GENERATED (2), VOLATILE (4)
/// and EXTERNAL (8). An in-memory profile (UNSAVED, 1) stays until reboot.
const GONE_WHEN_DOWN: u32 = 2 | 4 | 8;

#[cfg(target_os = "linux")]
fn profile_flags_dbus(uuid: &str) -> Result<u32, String> {
    use zbus::zvariant::{OwnedObjectPath, OwnedValue};
    let e = |err: zbus::Error| {
        format!("wifi_failed: could not read the profile from NetworkManager ({err}); nothing was changed")
    };
    let conn = zbus::blocking::connection::Builder::system()
        .map_err(e)?
        .method_timeout(QUICK)
        .build()
        .map_err(e)?;
    let nm = "org.freedesktop.NetworkManager";
    let path: OwnedObjectPath = conn
        .call_method(
            Some(nm),
            "/org/freedesktop/NetworkManager/Settings",
            Some("org.freedesktop.NetworkManager.Settings"),
            "GetConnectionByUuid",
            &(uuid,),
        )
        .map_err(e)?
        .body()
        .deserialize()
        .map_err(e)?;
    let value: OwnedValue = conn
        .call_method(
            Some(nm),
            path.as_str(),
            Some("org.freedesktop.DBus.Properties"),
            "Get",
            &("org.freedesktop.NetworkManager.Settings.Connection", "Flags"),
        )
        .map_err(e)?
        .body()
        .deserialize()
        .map_err(e)?;
    u32::try_from(value).map_err(|err| e(err.into()))
}

/// The settings a rejoin depends on: every key in them is compared, so a
/// new requirement (PMF, a cipher, a band, an adapter binding, an EAP
/// method) counts, not only the keys we thought of. Secrets are never
/// asked for: both reads below leave them out.
#[cfg(target_os = "linux")]
const REJOIN_SETTINGS: [&str; 4] = ["connection", "802-11-wireless", "802-11-wireless-security", "802-1x"];

/// Bookkeeping NetworkManager updates on the saved profile on its own,
/// which says nothing about the network a rejoin joins.
#[cfg(target_os = "linux")]
const BOOKKEEPING: [(&str, &str); 2] = [("connection", "timestamp"), ("802-11-wireless", "seen-bssids")];

/// Compare the saved profile (`Settings.Connection.GetSettings`) with what
/// `device` has applied (`Device.GetAppliedConnection`), on [`REJOIN_SETTINGS`].
#[cfg(target_os = "linux")]
fn edited_since_joined_dbus(uuid: &str, device: &str, deadline: Instant) -> Result<bool, String> {
    use zbus::zvariant::OwnedObjectPath;
    type Settings = NmSettings;
    let e = |err: zbus::Error| {
        format!("wifi_failed: could not compare the network with its saved settings ({err}); nothing was changed")
    };
    let conn = zbus::blocking::connection::Builder::system()
        .map_err(e)?
        .method_timeout(QUICK.min(deadline.saturating_duration_since(Instant::now())))
        .build()
        .map_err(e)?;
    let nm = "org.freedesktop.NetworkManager";
    let profile: OwnedObjectPath = conn
        .call_method(
            Some(nm),
            "/org/freedesktop/NetworkManager/Settings",
            Some("org.freedesktop.NetworkManager.Settings"),
            "GetConnectionByUuid",
            &(uuid,),
        )
        .map_err(e)?
        .body()
        .deserialize()
        .map_err(e)?;
    let saved: Settings = conn
        .call_method(
            Some(nm),
            profile.as_str(),
            Some("org.freedesktop.NetworkManager.Settings.Connection"),
            "GetSettings",
            &(),
        )
        .map_err(e)?
        .body()
        .deserialize()
        .map_err(e)?;
    let dev: OwnedObjectPath = conn
        .call_method(
            Some(nm),
            "/org/freedesktop/NetworkManager",
            Some(nm),
            "GetDeviceByIpIface",
            &(device,),
        )
        .map_err(e)?
        .body()
        .deserialize()
        .map_err(e)?;
    let (applied, _version): (Settings, u64) = conn
        .call_method(
            Some(nm),
            dev.as_str(),
            Some("org.freedesktop.NetworkManager.Device"),
            "GetAppliedConnection",
            &(0u32,),
        )
        .map_err(e)?
        .body()
        .deserialize()
        .map_err(e)?;
    Ok(differs(&saved, &applied))
}

/// NetworkManager's settings as D-Bus returns them: setting, key, value.
#[cfg(target_os = "linux")]
type NmSettings = std::collections::HashMap<String, std::collections::HashMap<String, zbus::zvariant::OwnedValue>>;

/// Whether any key of [`REJOIN_SETTINGS`] differs, other than
/// [`BOOKKEEPING`] (present in one only counts).
#[cfg(target_os = "linux")]
fn differs(a: &NmSettings, b: &NmSettings) -> bool {
    REJOIN_SETTINGS.iter().any(|&setting| {
        let (x, y) = (a.get(setting), b.get(setting));
        let keys = x.into_iter().chain(y).flat_map(|kv| kv.keys());
        keys.filter(|k| !BOOKKEEPING.contains(&(setting, k.as_str())))
            .any(|k| x.and_then(|kv| kv.get(k)) != y.and_then(|kv| kv.get(k)))
    })
}

/// The state file the running NetworkManager uses: its `--state-file`
/// option, else `default`. Read from its command line in `proc`. Exactly
/// one NetworkManager process must be found; otherwise (none visible, such
/// as with `hidepid`, or several) the file cannot be known: refuse, since a
/// stale default file could make an outside block look like its own "off".
fn daemon_state_file(proc: &std::path::Path, default: &std::path::Path) -> Result<PathBuf, String> {
    let unknown = |why: &str| {
        format!(
            "wifi_failed: could not tell which state file NetworkManager uses ({why}), so Stop could not restore its Wi-Fi setting; turn Wi-Fi on in Settings. Nothing was changed"
        )
    };
    let entries = std::fs::read_dir(proc).map_err(|e| unknown(&e.to_string()))?;
    let mut found = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name();
        if !name.to_string_lossy().bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        // A process that exits meanwhile is simply skipped.
        let Ok(comm) = std::fs::read_to_string(entry.path().join("comm")) else {
            continue;
        };
        if comm.trim_end() != "NetworkManager" {
            continue;
        }
        let Ok(cmdline) = std::fs::read(entry.path().join("cmdline")) else {
            return Err(unknown("its command line is unreadable"));
        };
        found.push(cmdline);
    }
    let [cmdline] = found.as_slice() else {
        return Err(unknown(if found.is_empty() {
            "no NetworkManager process is visible"
        } else {
            "more than one NetworkManager process"
        }));
    };
    let args: Vec<String> = cmdline
        .split(|b| *b == 0)
        .filter(|a| !a.is_empty())
        .map(|a| String::from_utf8_lossy(a).into_owned())
        .collect();
    let mut file = None;
    for (i, a) in args.iter().enumerate() {
        if let Some(v) = a.strip_prefix("--state-file=") {
            file = Some(v.to_string());
        } else if a == "--state-file" {
            file = Some(
                args.get(i + 1)
                    .cloned()
                    .ok_or_else(|| unknown("--state-file without a value"))?,
            );
        }
    }
    match file.map(PathBuf::from) {
        None => Ok(default.to_path_buf()),
        // Relative to the daemon's own working directory, not ours.
        Some(f) if !f.is_absolute() => Err(unknown("its --state-file is a relative path")),
        Some(f) => Ok(f),
    }
}

/// Run `read` on its own thread and give up once `deadline` passes, so a
/// run of slow reads cannot outlast it. A read still in flight then only
/// finishes in the background (each is capped at QUICK) and is discarded:
/// reads change nothing.
fn within<T: Send + 'static>(
    deadline: Instant,
    read: impl FnOnce() -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let _ = tx.send(read());
    });
    rx.recv_timeout(deadline.saturating_duration_since(Instant::now()))
        .unwrap_or_else(|_| Err(TOO_SLOW.into()))
}

/// [`within`], but also ending at once when `stop` is set.
fn within_or_stop<T: Send + 'static>(
    deadline: Instant,
    stop: &AtomicBool,
    read: impl FnOnce() -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let _ = tx.send(read());
    });
    loop {
        if stop.load(Ordering::SeqCst) {
            return Err(STOPPED_EARLY.into());
        }
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(TOO_SLOW.into());
        }
        match rx.recv_timeout(left.min(Duration::from_millis(20))) {
            Ok(r) => return r,
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => return Err(TOO_SLOW.into()),
        }
    }
}

/// One `GetAll` on NetworkManager holds the radio and the set of active
/// connections at a single moment. A connection in that set that goes away
/// before its details are read fails the check (something changed).
#[cfg(target_os = "linux")]
fn snapshot_dbus(deadline: Instant) -> Result<(Vec<String>, UpSet), String> {
    use std::collections::HashMap;
    use zbus::zvariant::{OwnedObjectPath, OwnedValue};
    let e = |err: zbus::Error| {
        format!("wifi_failed: could not read Wi-Fi from NetworkManager ({err}); nothing was changed")
    };
    let conn = zbus::blocking::connection::Builder::system()
        .map_err(e)?
        .method_timeout(QUICK.min(deadline.saturating_duration_since(Instant::now())))
        .build()
        .map_err(e)?;
    // Each read waits at most the time left when the connection was made
    // (at most QUICK), and none starts past the deadline.
    let in_time = || -> Result<(), String> {
        if Instant::now() >= deadline {
            return Err(TOO_SLOW.into());
        }
        Ok(())
    };
    let nm = "org.freedesktop.NetworkManager";
    let props = "org.freedesktop.DBus.Properties";
    // The radio and the active connections, read in one GetAll.
    let top = || -> Result<(Vec<String>, Vec<OwnedObjectPath>), String> {
        in_time()?;
        let all: HashMap<String, OwnedValue> = conn
            .call_method(
                Some(nm),
                "/org/freedesktop/NetworkManager",
                Some(props),
                "GetAll",
                &(nm,),
            )
            .map_err(e)?
            .body()
            .deserialize()
            .map_err(e)?;
        let flag = |key: &str| -> Result<String, String> {
            let v = all
                .get(key)
                .ok_or_else(|| e(zbus::Error::Failure(format!("no {key}"))))?;
            let on = bool::try_from(v).map_err(|err| e(err.into()))?;
            Ok(if on { "enabled" } else { "disabled" }.to_string())
        };
        let radio = vec![flag("WirelessHardwareEnabled")?, flag("WirelessEnabled")?];
        let active = all
            .get("ActiveConnections")
            .ok_or_else(|| e(zbus::Error::Failure("no ActiveConnections".into())))?;
        let mut paths: Vec<OwnedObjectPath> = active
            .try_clone()
            .map_err(|err| e(err.into()))?
            .try_into()
            .map_err(|err: zbus::zvariant::Error| e(err.into()))?;
        paths.sort_by(|a, b| a.as_str().cmp(b.as_str()));
        Ok((radio, paths))
    };
    let (radio, paths) = top()?;
    let first = paths.clone();
    let mut up = Vec::new();
    let ac = "org.freedesktop.NetworkManager.Connection.Active";
    for path in paths {
        let get = |name: &str| -> Result<OwnedValue, String> {
            in_time()?;
            conn.call_method(Some(nm), path.as_str(), Some(props), "Get", &(ac, name))
                .map_err(e)?
                .body()
                .deserialize()
                .map_err(e)
        };
        let kind = String::try_from(get("Type")?).map_err(|err| e(err.into()))?;
        // Same refusals as the listing: a VPN or Wi-Fi Direct link that
        // came up since would drop and not come back.
        if kind == "vpn" || kind == "wifi-p2p" {
            return Err(format!(
                "wifi_failed: a {} link came up while checking and would drop; nothing was changed",
                if kind == "vpn" { "VPN" } else { "Wi-Fi Direct" }
            ));
        }
        if kind != "802-11-wireless" {
            continue;
        }
        // 1 activating, 2 activated (3 deactivating, 4 deactivated).
        let state = u32::try_from(get("State")?).map_err(|err| e(err.into()))?;
        if state == 1 || state == 2 {
            let uuid = String::try_from(get("Uuid")?).map_err(|err| e(err.into()))?;
            // The interface it is on: Stop rejoins the profile there, so a
            // profile that moved to another adapter must not pass. Without
            // exactly one device the mapping is unknown: refuse.
            let devices: Vec<OwnedObjectPath> = get("Devices")?
                .try_into()
                .map_err(|err: zbus::zvariant::Error| e(err.into()))?;
            let [device] = devices.as_slice() else {
                return Err("wifi_failed: Wi-Fi changed while checking; nothing was changed".into());
            };
            in_time()?;
            let iface: String = conn
                .call_method(
                    Some(nm),
                    device.as_str(),
                    Some(props),
                    "Get",
                    &("org.freedesktop.NetworkManager.Device", "Interface"),
                )
                .map_err(e)?
                .body()
                .deserialize::<OwnedValue>()
                .map_err(e)?
                .try_into()
                .map_err(|err: zbus::zvariant::Error| e(err.into()))?;
            up.push((uuid, iface));
        }
    }
    // A connection that came up (or went) while the details above were
    // read is not in `paths`: read the radio and the set again, and refuse
    // unless both are as they were.
    if top()? != (radio.clone(), first) {
        return Err("wifi_failed: Wi-Fi changed while checking; nothing was changed".into());
    }
    up.sort();
    Ok((radio, up))
}

#[cfg(not(target_os = "linux"))]
fn snapshot_dbus(_deadline: Instant) -> Result<(Vec<String>, UpSet), String> {
    Err("wifi_failed: NetworkManager is Linux only; nothing was changed".into())
}

#[cfg(not(target_os = "linux"))]
fn edited_since_joined_dbus(_uuid: &str, _device: &str, _deadline: Instant) -> Result<bool, String> {
    Err("wifi_failed: NetworkManager is Linux only; nothing was changed".into())
}

#[cfg(not(target_os = "linux"))]
fn profile_flags_dbus(_uuid: &str) -> Result<u32, String> {
    Err("wifi_failed: NetworkManager is Linux only; nothing was changed".into())
}

/// Refuse a change that drops a profile Stop could not bring back: one
/// whose secret is not saved (NetworkManager flag `not-saved`, 2), which
/// would ask the user for the password again, or a throwaway profile that
/// NetworkManager deletes once it goes down ([`GONE_WHEN_DOWN`]).
fn restorable(
    nmcli: &Nmcli,
    nm: &impl Fn(&[&str], Duration) -> Result<String, String>,
    saved: &[Saved],
    except: Option<&str>,
    stop: &AtomicBool,
    deadline: Instant,
) -> Result<(), String> {
    for s in saved.iter().filter(|s| s.is_up() && Some(s.uuid.as_str()) != except) {
        if nmcli.profile_flags(&s.uuid)? & GONE_WHEN_DOWN != 0 {
            return Err(format!(
                "wifi_failed: {:?} is a temporary profile that disappears once it disconnects, so Stop could not rejoin it; change Wi-Fi in Settings. Nothing was changed",
                s.name
            ));
        }
        // Without the interface nothing can be compared, and Stop would not
        // know which adapter to rejoin it on.
        if s.device.is_empty() {
            return Err(format!(
                "wifi_failed: nmcli shows no interface for {:?}; nothing was changed",
                s.name
            ));
        }
        if nmcli.edited_since_joined(&s.uuid, &s.device, stop, deadline)? {
            return Err(format!(
                "wifi_failed: {:?} was edited in Settings since it connected, so Stop would join the edited network instead; reconnect it first. Nothing was changed",
                s.name
            ));
        }
        if unsaved_secret(nm, &s.uuid)? {
            return Err(format!(
                "wifi_failed: {:?} asks for its password each time, so Stop could not rejoin it; change Wi-Fi in Settings. Nothing was changed",
                s.name
            ));
        }
    }
    Ok(())
}

/// Whether a secret of the profile is `not-saved` (flag 2), so joining it
/// asks for the password. Reads the flags only, never the secrets.
fn unsaved_secret(nm: &impl Fn(&[&str], Duration) -> Result<String, String>, uuid: &str) -> Result<bool, String> {
    let out = nm(&["-g", SECRET_FLAGS, "connection", "show", "uuid", uuid], QUICK)?;
    // `-g` prints one value per line, "0 (none)" or "2 (not saved)"; an
    // empty line is a setting the profile does not have. Anything else is
    // treated as unsaved.
    Ok(out.lines().map(str::trim).filter(|l| !l.is_empty()).any(|l| {
        let n: u32 = l
            .split_whitespace()
            .next()
            .and_then(|n| n.parse().ok())
            .unwrap_or(u32::MAX);
        n == u32::MAX || n & 2 != 0
    }))
}

/// Whether the profile joins networks (`infrastructure`, nmcli's default
/// when unset) rather than running a hotspot (`ap`), ad-hoc or mesh one.
fn joins_networks(nm: &impl Fn(&[&str], Duration) -> Result<String, String>, uuid: &str) -> Result<bool, String> {
    let mode = nm(
        &["-g", "802-11-wireless.mode", "connection", "show", "uuid", uuid],
        QUICK,
    )?;
    match mode.trim() {
        "" | "infrastructure" => Ok(true),
        "ap" | "adhoc" | "mesh" => Ok(false),
        other => Err(format!("wifi_failed: unexpected Wi-Fi mode {other:?}")),
    }
}

/// How many Wi-Fi adapters NetworkManager lists.
/// The Wi-Fi adapters NetworkManager lists, by interface name.
fn wifi_adapters(nm: &impl Fn(&[&str], Duration) -> Result<String, String>) -> Result<Vec<String>, String> {
    let out = nm(&["-t", "-f", "DEVICE,TYPE", "device"], QUICK)?;
    Ok(out
        .lines()
        .filter_map(|l| match terse_fields(l).as_slice() {
            [dev, kind] if kind == "wifi" => Some(dev.clone()),
            _ => None,
        })
        .collect())
}

/// Read the state `op` depends on and decide what to run.
/// (UUID, interface) of each Wi-Fi profile that is up, sorted.
type UpSet = Vec<(String, String)>;

/// The Wi-Fi profiles up (with their adapters), to compare two listings.
fn up_set(saved: &[Saved]) -> UpSet {
    let mut up: Vec<_> = saved
        .iter()
        .filter(|s| s.is_up())
        .map(|s| (s.uuid.clone(), s.device.clone()))
        .collect();
    up.sort();
    up
}

/// The rollback was planned from `saved`; the reads since (modes, secret
/// flags, adapters) take time. If another network came up or went down
/// meanwhile, the rollback would not cover it: change nothing.
fn still_as_planned(nm: &impl Fn(&[&str], Duration) -> Result<String, String>, saved: &[Saved]) -> Result<(), String> {
    // The final listing gets every refusal the first one did (a VPN or a
    // Wi-Fi Direct link that came up meanwhile), then the comparison.
    if up_set(&saved_for_change(&nm(&LISTING_ARGS, QUICK)?)?) != up_set(saved) {
        return Err("wifi_failed: Wi-Fi changed while checking; nothing was changed, try again".into());
    }
    Ok(())
}

fn plan(nmcli: &Nmcli, op: &Wifi, stop: &AtomicBool, deadline: Instant) -> Result<Plan, String> {
    let nm = nmcli;
    // Every read (one mode lookup per candidate too) counts against the
    // line's deadline, and none starts once it has passed.
    let nm = |args: &[&str], wait: Duration| {
        let wait = wait.min(deadline.saturating_duration_since(Instant::now()));
        if wait.is_zero() {
            return Err(TOO_SLOW.to_string());
        }
        nm.run_until(args, wait, Some(stop)).map_err(String::from)
    };
    match op {
        Wifi::Radio(on) => {
            // With networking off, NetworkManager ignores a radio change
            // yet nmcli reports success: refuse instead of claiming it.
            if nm(&["networking"], QUICK)?.trim() != "enabled" {
                return Err(
                    "wifi_failed: networking is turned off in NetworkManager, so the Wi-Fi radio cannot change; nothing was changed"
                        .into(),
                );
            }
            let state = nm(&["-t", "-f", "WIFI-HW,WIFI", "radio"], QUICK)?;
            let f = terse_fields(state.trim());
            let [hw, soft] = f.as_slice() else {
                return Err(format!("wifi_failed: unexpected radio state {:?}", state.trim()));
            };
            // With the hardware switch off (or no adapter), WIFI shows the
            // effective state, not the setting NetworkManager saves: an undo
            // could then store the wrong one. Change nothing.
            // WIFI-HW can read enabled while one adapter's own switch is
            // hard-blocked (NetworkManager prefers a platform switch), and
            // then "on" reports success on a radio that stays off.
            if hw != "enabled" || nmcli.wifi_switch_hard_blocked()? {
                return Err(
                    "wifi_failed: Wi-Fi is blocked by the hardware switch or missing; nothing was changed".into(),
                );
            }
            let was_on = match soft.as_str() {
                "enabled" => true,
                "disabled" => false,
                other => return Err(format!("wifi_failed: unexpected radio state {other:?}")),
            };
            // Off is NetworkManager's own only when its saved setting is off
            // and every Wi-Fi switch carries the block it sets. Anything
            // else (airplane mode, rfkill, a block lifted by another tool)
            // is a state "radio wifi on/off" would not restore: neither
            // "on" (Stop would add or save a block) nor "off" (already off,
            // but it would come back once the outside block lifts).
            if !was_on && (nmcli.saved_wifi_setting()? || nmcli.wifi_switch_unblocked()?) {
                return Err(
                    "wifi_failed: Wi-Fi is blocked outside NetworkManager (airplane mode or a switch); change it in Settings. Nothing was changed"
                        .into(),
                );
            }
            if was_on == *on {
                return Ok(Plan::Nothing);
            }
            let word = |on: bool| if on { "on" } else { "off" };
            let mut undo = vec![if was_on {
                (Step::RadioOn, QUICK)
            } else {
                (Step::RadioOff, QUICK)
            }];
            if !*on {
                // Turning the radio off drops the network in use, which may
                // not autoconnect: Stop turns the radio on and rejoins it
                // (a short wait, since the device needs a moment).
                let saved = saved_for_change(&nm(&LISTING_ARGS, QUICK)?)?;
                // Each adapter's network is rejoined in turn after the radio
                // comes back, and two rejoins do not fit the undo's time.
                if saved.iter().filter(|s| s.is_up()).count() > 1 {
                    return Err(
                        "wifi_failed: more than one Wi-Fi adapter is connected, and Stop could not bring both back in time; turn Wi-Fi off in Settings. Nothing was changed"
                            .into(),
                    );
                }
                restorable(nmcli, &nm, &saved, None, stop, deadline)?;
                let (managed, nm_unmanaged) = nmcli.wifi_devices(&nm)?;
                let outside = || -> Result<(), String> {
                    match nmcli.kernel_wifi_up_outside(&managed, &nm_unmanaged)? {
                        Some(dev) => Err(format!(
                            "wifi_failed: {dev} is in use outside NetworkManager and would not come back after Wi-Fi off; change it in Settings. Nothing was changed"
                        )),
                        None => Ok(()),
                    }
                };
                // An interface brought up by hand, checked before the final
                // reads (anything they would catch) and again after them.
                outside()?;
                // A network that came up during any read above would be left
                // out of the rejoin, and a radio switched in Settings would
                // be switched back by Stop: the final listing (every refusal
                // the first one had) and then one snapshot of the radio and
                // the active Wi-Fi connections, both as planned.
                still_as_planned(&nm, &saved)?;
                let (radio, up) = nmcli.snapshot(deadline)?;
                let planned = up_set(&saved);
                if radio != [hw.clone(), soft.clone()] || up != planned {
                    return Err("wifi_failed: Wi-Fi changed while checking; nothing was changed".into());
                }
                // Again right before the change, after the slower
                // NetworkManager reads: a monitor-mode capture started
                // meanwhile is closed by rfkill and never reopened. Only
                // `/sys` this time: another NetworkManager read here would
                // reopen the gap the snapshot closed.
                outside()?;
                undo.extend(rejoin(&saved, None, "5", REJOIN, Duration::ZERO));
            }
            Ok(Plan::Change {
                apply: args(&["radio", "wifi", word(*on)]),
                wait: QUICK,
                undo,
                joins: None,
            })
        }
        Wifi::Connect(name) => {
            let listing = nm(&LISTING_ARGS, QUICK)?;
            let saved = saved_wifi(&listing)?;
            let net = pick_network(&saved, name, |s| joins_networks(&nm, &s.uuid))?;
            if net.connected {
                return Ok(Plan::Nothing); // already there: nothing drops
            }
            saved_for_change(&listing)?;
            // A password NetworkManager does not keep would be asked for.
            if unsaved_secret(&nm, &net.uuid)? {
                return Err(format!(
                    "wifi_failed: {:?} asks for its password each time; join it in Settings. Nothing was changed",
                    net.name
                ));
            }
            if net.state == "activating" {
                return Ok(Plan::Observe { uuid: net.uuid.clone() });
            }
            if net.active {
                // Still going down (ACTIVE stays `yes` while deactivating):
                // neither a join to watch nor safe to start one now.
                return Err(format!(
                    "wifi_failed: {:?} is still disconnecting; nothing was changed, try again in a moment",
                    net.name
                ));
            }
            // Joining can drop the network in use first: if the join fails
            // or is stopped, bring the old one back. With one Wi-Fi adapter
            // that replaces the new network, and NetworkManager may still
            // rejoin it on its own later. `connection down` (which also
            // stops that until the user joins it, what stopping a join
            // means) is needed with no old network to return to, or with
            // several adapters, where the new one may be up on another.
            // With several adapters the join could land on another one,
            // where bringing the old network back does not replace it, and
            // only `connection down` (which blocks autoconnect) would undo
            // it: refuse rather than leave either behind.
            let adapters = wifi_adapters(&nm)?;
            let [adapter] = adapters.as_slice() else {
                return Err(
                    "wifi_failed: this computer has more than one Wi-Fi adapter (or none); join the network in Settings"
                        .into(),
                );
            };
            restorable(nmcli, &nm, &saved, Some(&net.uuid), stop, deadline)?;
            let mut undo = rejoin(&saved, Some(&net.uuid), "0", QUICK, LATE_JOIN);
            if undo.is_empty() {
                // Nothing to return to. An adapter the user disconnected
                // (autoconnect off) is refused: a join clears that block as
                // soon as it starts, and NetworkManager refuses `device
                // disconnect` on an idle adapter, so after a join that
                // failed nothing could put the block back (`device set ...
                // autoconnect no` would add a lasting one instead).
                let auto = nm(&["-g", "GENERAL.AUTOCONNECT", "device", "show", adapter], QUICK)?;
                match auto.trim() {
                    "no" => {
                        return Err(format!(
                            "wifi_failed: Wi-Fi was disconnected by hand, and Stop could not keep it that way; join {:?} in Settings. Nothing was changed",
                            net.name
                        ));
                    }
                    "yes" => undo.push((Step::Leave { uuid: net.uuid.clone() }, QUICK)),
                    other => return Err(format!("wifi_failed: unexpected adapter autoconnect {other:?}")),
                }
            }
            still_as_planned(&nm, &saved)?;
            let wait = JOIN_WAIT_S.to_string();
            Ok(Plan::Change {
                // Pinned to the adapter checked above: a join elsewhere
                // would fall outside the rollback.
                apply: args(&[
                    "--wait",
                    &wait,
                    "connection",
                    "up",
                    "uuid",
                    &net.uuid,
                    "ifname",
                    adapter,
                ]),
                wait: JOIN,
                undo,
                joins: Some(net.uuid.clone()),
            })
        }
        Wifi::Disconnect => {
            let saved = saved_for_change(&nm(&LISTING_ARGS, QUICK)?)?;
            let active: Vec<&Saved> = saved.iter().filter(|s| s.is_up()).collect();
            let net = match active.as_slice() {
                [] => return Err("wifi_failed: not connected to a Wi-Fi network".into()),
                [one] => *one,
                many => {
                    return Err(format!(
                        "wifi_failed: several Wi-Fi networks are active ({}); nothing was changed",
                        many.iter()
                            .map(|s| format!("{:?}", s.name))
                            .collect::<Vec<_>>()
                            .join(", ")
                    ));
                }
            };
            if net.device.is_empty() {
                return Err(format!(
                    "wifi_failed: nmcli shows no interface for {:?}; nothing was changed",
                    net.name
                ));
            }
            restorable(nmcli, &nm, std::slice::from_ref(net), None, stop, deadline)?;
            // Stop's rejoin lifts the adapter's autoconnect block, and a
            // late disconnect is told apart by the block it sets: an
            // adapter already blocked by hand is refused.
            let auto = nm(&["-g", "GENERAL.AUTOCONNECT", "device", "show", &net.device], QUICK)?;
            match auto.trim() {
                "yes" => {}
                "no" => {
                    return Err(format!(
                        "wifi_failed: automatic joining is off for this adapter, and Stop could not keep it that way; disconnect {:?} in Settings. Nothing was changed",
                        net.name
                    ));
                }
                other => return Err(format!("wifi_failed: unexpected adapter autoconnect {other:?}")),
            }
            still_as_planned(&nm, &saved)?;
            // `device disconnect` keeps the adapter from joining another
            // saved network on its own (`connection down` would not).
            // Undone by joining the same profile again, which allows that
            // again.
            Ok(Plan::Change {
                apply: args(&["device", "disconnect", &net.device]),
                wait: QUICK,
                undo: rejoin(&saved, None, "0", QUICK, Duration::ZERO),
                joins: None,
            })
        }
    }
}

/// Wait until NetworkManager's own join of `uuid` is `activated`, fails, or
/// `deadline` passes. Never changes anything.
fn observe(nm: &Nmcli, uuid: &str, deadline: Instant, stop: &AtomicBool) -> Result<&'static str, String> {
    loop {
        let listing = nm.run_until(&LISTING_ARGS, QUICK, Some(stop)).map_err(String::from)?;
        let saved = saved_wifi(&listing)?;
        match saved.iter().find(|s| s.uuid == uuid) {
            Some(s) if s.connected => return Ok("nmcli"),
            Some(s) if s.is_up() => {}
            _ => return Err("wifi_failed: the network did not connect".into()),
        }
        if Instant::now() + OBSERVE_EVERY >= deadline {
            return Err("wifi_failed: the network is still connecting".into());
        }
        std::thread::sleep(OBSERVE_EVERY);
    }
}

enum State {
    /// Reading the radio or the saved networks: nothing changed yet.
    Finding,
    /// The change is running.
    Applying,
    /// The outcome, and the undo of a change that succeeded: kept until
    /// the session takes the result, so a Stop read first still undoes it.
    Done(Result<&'static str, String>, Option<Undo>),
    Taken,
    /// The user stopped: the worker changes nothing, or undoes the change.
    Stopped,
}

/// A `wifi` line on a worker thread (see the module docs).
pub struct WifiSwitch {
    state: Arc<Mutex<State>>,
    /// Set on Stop: kills the running nmcli call at once.
    stop: Arc<AtomicBool>,
    finished: crate::tool::Finished,
    /// Runs the kept undo when Stop arrives after the change finished.
    nm: Nmcli,
    /// The worker is done by then (every step is bounded by it), so Stop
    /// waits for any rollback until this, plus a little slack.
    deadline: Instant,
    /// Set by the worker when a Stop's undo could not be confirmed: what
    /// the user should check, returned by `cancel`.
    note: Arc<Mutex<Option<String>>>,
}

fn lock(m: &Mutex<State>) -> MutexGuard<'_, State> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl WifiSwitch {
    pub fn start(nm: Nmcli, op: Wifi) -> Self {
        let undo_nm = nm.clone();
        let state = Arc::new(Mutex::new(State::Finding));
        let shared = state.clone();
        let stop = Arc::new(AtomicBool::new(false));
        let stopping = stop.clone();
        let note = Arc::new(Mutex::new(None));
        let noting = note.clone();
        let finished = crate::tool::Finished::default();
        let guard = finished.guard();
        // One budget for the whole line, discovery and undo included, so the
        // result always reaches the brain before it gives up waiting.
        let deadline = Instant::now() + BUDGET;
        std::thread::spawn(move || {
            let _guard = guard;
            let planned = plan(&nm, &op, &stopping, deadline);
            let (apply, wait, undo, joins) = {
                let mut st = lock(&shared);
                if matches!(*st, State::Stopped) {
                    return;
                }
                match planned {
                    Ok(Plan::Nothing) => {
                        *st = State::Done(Ok("nmcli"), None);
                        return;
                    }
                    Ok(Plan::Observe { uuid }) => {
                        drop(st);
                        let r = observe(&nm, &uuid, deadline, &stopping);
                        let mut st = lock(&shared);
                        if !matches!(*st, State::Stopped) {
                            *st = State::Done(r, None);
                        }
                        return;
                    }
                    Ok(Plan::Change {
                        apply,
                        wait,
                        undo,
                        joins,
                    }) => {
                        *st = State::Applying;
                        (apply, wait, undo, joins)
                    }
                    Err(e) => {
                        *st = State::Done(Err(e), None);
                        return;
                    }
                }
            };
            // Keep the undo steps' full time after the change: the apply
            // ends by `deadline - reserve`, so the undo ends by `deadline`.
            let reserve: Duration = undo.iter().map(step_cost).sum();
            let apply_wait = wait.min(deadline.saturating_duration_since(Instant::now() + reserve));
            if apply_wait < MIN_APPLY {
                let mut st = lock(&shared);
                if !matches!(*st, State::Stopped) {
                    *st = State::Done(
                        Err("wifi_failed: no time left to change Wi-Fi safely; nothing was changed".into()),
                        None,
                    );
                }
                return;
            }
            // Stop kills this call at once; the undo below then runs. A join
            // is killed only once NetworkManager shows it (or nmcli ended,
            // or QUICK passed): a request NetworkManager has received but
            // not acted on yet could still land after the undo, while one
            // it shows is one the undo can see and reverse.
            let apply_wait = nm.apply_cap.map_or(apply_wait, |c| c.min(apply_wait));
            let apply_started = Instant::now();
            let kill = Arc::new(AtomicBool::new(false));
            let ended = Arc::new(AtomicBool::new(false));
            let joined = joins.clone();
            let watcher = joins.map(|uuid| {
                let (nm, stopping, kill, ended) = (nm.clone(), stopping.clone(), kill.clone(), ended.clone());
                std::thread::spawn(move || {
                    // From the start, not only after Stop: whether the join
                    // ever showed also decides what a timeout means.
                    let shown = await_shown(&nm, &uuid, &ended);
                    while !stopping.load(Ordering::SeqCst) && !ended.load(Ordering::SeqCst) {
                        std::thread::sleep(Duration::from_millis(5));
                    }
                    kill.store(true, Ordering::SeqCst);
                    shown
                })
            });
            let stop_apply: &AtomicBool = if watcher.is_some() { &kill } else { &stopping };
            // A Stop that came before the join was sent keeps it from
            // starting at all (the watcher only defers killing a running one).
            let mut result = if stopping.load(Ordering::SeqCst) {
                Err(crate::tool::Failure {
                    code: None,
                    timed_out: false,
                    started: false,
                    message: STOPPED_EARLY.into(),
                })
            } else {
                nm.run_until(&refs(&apply), apply_wait, Some(stop_apply))
            };
            ended.store(true, Ordering::SeqCst);
            // A join that timed out (killed at the end of the apply time,
            // or nmcli's own `--wait` running out, exit 3) before
            // NetworkManager ever showed it, Stop or not: NetworkManager may
            // not have taken the request on yet, and may still act on it
            // after the undo below. Said, never claimed restored.
            // No completed read at all (listings failing the whole time)
            // proves nothing either: only a join seen counts as seen.
            let shown = watcher.and_then(|w| w.join().ok().flatten());
            let mut unconfirmed = joined.is_some()
                && shown != Some(true)
                && matches!(&result, Err(f) if f.timed_out || f.code == Some(3));
            // Likewise a `device disconnect` or radio switch killed (Stop or
            // timeout) after it started: NetworkManager acts on either only
            // once authorized, so killing nmcli does not cancel a request it
            // already has.
            let other_change = matches!(apply.first().map(String::as_str), Some("device" | "radio"));
            if other_change && matches!(&result, Err(f) if f.started && f.code.is_none()) {
                unconfirmed = true;
            }
            // nmcli exits 0 even when NetworkManager could not lift the
            // kernel block (it only logs that): "on" counts once the radio
            // reads enabled, within the same apply time.
            if result.is_ok() && apply == args(&["radio", "wifi", "on"]) {
                let by = apply_started + apply_wait.max(MIN_APPLY);
                // Stop cuts this wait short; the undo below keeps its own.
                if !await_radio_until(&nm, "enabled", by, Some(&stopping)) {
                    result = Err(crate::tool::Failure {
                        code: None,
                        timed_out: false,
                        started: true,
                        message: "wifi_failed: Wi-Fi did not turn on (still blocked)".into(),
                    });
                }
            }
            // Likewise NetworkManager saves "off" but only logs a failed
            // kernel block: "off" counts once both are in place, so a later
            // "wifi on" does not mistake the half-done state for a block
            // from outside.
            if result.is_ok() && apply == args(&["radio", "wifi", "off"]) {
                let by = apply_started + apply_wait.max(MIN_APPLY);
                // NetworkManager's own view (its state file can live
                // elsewhere) and the kernel's switches.
                let off = || {
                    let left = by.saturating_duration_since(Instant::now()).clamp(MIN_APPLY, QUICK);
                    let radio = nm.run_until(&["-t", "-f", "WIFI-HW,WIFI", "radio"], left, Some(&stopping));
                    matches!(&radio, Ok(r) if terse_fields(r.trim()).get(1).map(String::as_str) == Some("disabled"))
                        && matches!(nm.wifi_switch_unblocked(), Ok(false))
                };
                let mut done = off();
                while !done && !stopping.load(Ordering::SeqCst) && Instant::now() < by {
                    std::thread::sleep(SETTLE_POLL.min(by.saturating_duration_since(Instant::now())));
                    done = off();
                }
                if !done && !stopping.load(Ordering::SeqCst) {
                    result = Err(crate::tool::Failure {
                        code: None,
                        timed_out: false,
                        started: true,
                        message: "wifi_failed: Wi-Fi did not turn off fully (the radio switch stayed on)".into(),
                    });
                }
            }
            // Any failure after the change was sent (a timeout, nmcli's own
            // `--wait` running out, a failed join that already dropped the
            // old network) is undone before it is reported: NetworkManager
            // could still finish a killed call, and the user stays online.
            // The rollback runs here, whichever of the failure or a Stop
            // (before or during it) asks for it, and is checked and redone
            // until it holds.
            // Nothing was sent when Stop came before nmcli started (or it
            // could not run): then there is nothing to undo either.
            let sent = !matches!(&result, Err(f) if !f.started);
            let undone = sent && (result.is_err() || stopping.load(Ordering::SeqCst));
            // Whether the sent change itself is seen to have landed, by its
            // own mark, never by a network that merely went down (which can
            // happen on its own): the join active, even if failing; the radio at the asked
            // setting; the adapter's autoconnect blocked, which only
            // `device disconnect` does (a rejoin lifts it again).
            let landed = |by: Instant| -> Option<bool> {
                let left = Some(by.saturating_duration_since(Instant::now())).filter(|d| !d.is_zero())?;
                match apply.iter().map(String::as_str).collect::<Vec<_>>().as_slice() {
                    ["radio", "wifi", want] => {
                        let r = nm.run(&["-t", "-f", "WIFI-HW,WIFI", "radio"], left.min(QUICK)).ok()?;
                        let asked = if *want == "off" { "disabled" } else { "enabled" };
                        Some(terse_fields(r.trim()).get(1).map(String::as_str) == Some(asked))
                    }
                    ["device", "disconnect", dev] => {
                        let r = nm
                            .run(&["-g", "GENERAL.AUTOCONNECT", "device", "show", dev], left.min(QUICK))
                            .ok()?;
                        Some(r.trim() == "no")
                    }
                    _ => {
                        let uuid = joined.as_deref()?;
                        let saved = nm
                            .run(&LISTING_ARGS, left.min(QUICK))
                            .and_then(|l| saved_wifi(&l))
                            .ok()?;
                        // Any active state counts, a failing (deactivating) join too.
                        Some(saved.iter().any(|s| s.uuid == uuid && s.active))
                    }
                }
            };
            // A disconnect or radio switch already seen to have landed is
            // no longer pending: the undo below reverses it like any other.
            // Only in time left over before the undo's own reserve.
            let until = deadline.checked_sub(reserve).unwrap_or_else(Instant::now);
            // Landed is not the same as put back: the watch still runs
            // until a read shows everything back, and redoes the undo if
            // it is not.
            let mut pending = unconfirmed;
            if unconfirmed && other_change && landed(until) == Some(true) {
                pending = false;
            }
            // Whether a look showed the old state back: the undo's own
            // check, which a failed read after it must not take back.
            let mut back = false;
            if undone {
                (pending, back) = undo_verified(&nm, &undo, joined.as_deref(), deadline, pending, &landed);
            }
            // The undo's watch stops early to keep time for another retry:
            // one more look by the deadline can still see it all back.
            if !pending && !back && (undone || unconfirmed) {
                back = restored(&nm, &undo, joined.as_deref(), deadline) == Some(true);
            }
            // Seen to land and rolled back: whether the old state came back
            // is `not_back` below, not a late change.
            if unconfirmed && !pending {
                unconfirmed = !undone && !back;
            }
            // Rolled back (a failure, or Stop while applying) but the old
            // state never shows back: the old network out of range, say.
            let not_back = undone && !unconfirmed && !back;
            if unconfirmed || not_back {
                // Kept for a Stop that comes now or just after this finished:
                // `cancel` carries it into the stopped command's result (#80).
                let why = if not_back {
                    UNDO_UNCONFIRMED
                } else if other_change {
                    UNCONFIRMED_CHANGE
                } else {
                    UNCONFIRMED
                };
                *noting.lock().unwrap_or_else(|e| e.into_inner()) = Some(why.to_string());
            }
            let mut st = lock(&shared);
            if matches!(*st, State::Stopped) {
                drop(st);
                // Finished, then undone here: the same check.
                let back =
                    !(sent && !undone) || undo_verified(&nm, &undo, joined.as_deref(), deadline, false, &|_| None).1;
                let mut note = noting.lock().unwrap_or_else(|e| e.into_inner());
                if note.is_none() && !back {
                    *note = Some(UNDO_UNCONFIRMED.to_string());
                }
                if let Some(why) = note.as_deref() {
                    eprintln!("{why}"); // also in the client log
                }
                return;
            }
            if unconfirmed && let Err(f) = &mut result {
                f.message.push_str(if other_change {
                    "; NetworkManager may still carry out the change later, check Wi-Fi in Settings"
                } else {
                    "; NetworkManager may still join that network later, check Wi-Fi in Settings"
                });
            }
            if not_back && let Err(f) = &mut result {
                f.message
                    .push_str("; the previous Wi-Fi state could not be confirmed back, check Wi-Fi in Settings");
            }
            *st = match result {
                Ok(_) => State::Done(Ok("nmcli"), Some(undo)),
                Err(e) => State::Done(Err(e.into()), None),
            };
        });
        WifiSwitch {
            state,
            stop,
            finished,
            nm: undo_nm,
            deadline,
            note,
        }
    }
}

impl Pending for WifiSwitch {
    fn poll(&mut self) -> Option<Result<&'static str, String>> {
        let mut st = lock(&self.state);
        match std::mem::replace(&mut *st, State::Taken) {
            State::Done(r, _) => Some(r),
            other => {
                *st = other;
                None
            }
        }
    }

    fn cancel(&mut self) -> Option<String> {
        // `applying`: a change may have been sent (Finding only reads).
        let (stopped, applying, undo) = {
            let mut st = lock(&self.state);
            match std::mem::replace(&mut *st, State::Stopped) {
                State::Finding => (true, false, None),
                State::Applying => (true, true, None),
                // Finished, but the session never took the result: undo it.
                State::Done(_, undo) => (false, false, undo),
                other => {
                    *st = other;
                    (false, false, None)
                }
            }
        };
        // A warning the worker kept (a failure that finished just before
        // Stop), or what the undo below finds. Still running: the worker
        // may yet set or change it, so it is read only once it is done.
        let mut note = if stopped {
            None
        } else {
            self.note.lock().unwrap_or_else(|e| e.into_inner()).take()
        };
        if let Some(undo) = undo {
            // Verified and redone, keeping each unfinished step's own time.
            if !undo_verified(&self.nm, &undo, None, self.deadline, false, &|_| None).1 {
                note = Some(UNDO_UNCONFIRMED.to_string());
            }
        }
        if stopped {
            self.stop.store(true, Ordering::SeqCst);
            // Do not return (and let the client exit) before the undo has
            // run: a killed join could otherwise still land.
            let done = self
                .finished
                .wait(self.deadline.saturating_duration_since(Instant::now()) + EXIT_SLACK);
            note = self.note.lock().unwrap_or_else(|e| e.into_inner()).take();
            // Still undoing when the wait ran out: nothing confirms it.
            if applying && !done && note.is_none() {
                note = Some(UNDO_UNCONFIRMED.to_string());
            }
        }
        note
    }
}

impl Drop for WifiSwitch {
    fn drop(&mut self) {
        self.cancel();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[cfg(unix)]
    use std::time::Instant;

    const LISTING: &str = "\
Home\\:5G:u-home:802-11-wireless:yes:activated:wlp1s0
Wired connection 1:u-wired:802-3-ethernet:yes:activated:enp2s0
Office Guest:u-guest:802-11-wireless:no::
Office:u-office-eth:802-3-ethernet:no::
Office:u-office:802-11-wireless:no::
Phone:u-phone:802-11-wireless:no::
docker0:u-docker:bridge:yes:activated:docker0
";

    fn any(_: &Saved) -> Result<bool, String> {
        Ok(true)
    }

    fn saved(name: &str, uuid: &str, active: bool) -> Saved {
        Saved {
            name: name.into(),
            uuid: uuid.into(),
            active,
            connected: active,
            device: if active { "wlp1s0".into() } else { String::new() },
            state: if active { "activated".into() } else { String::new() },
        }
    }

    #[test]
    fn reads_saved_wifi_networks_from_terse_nmcli() {
        assert_eq!(terse_fields(r"a\:b:c\\d:"), vec!["a:b", r"c\d", ""]);
        assert_eq!(
            saved_wifi(LISTING).unwrap(),
            vec![
                saved("Home:5G", "u-home", true),
                saved("Office Guest", "u-guest", false),
                saved("Office", "u-office", false),
                saved("Phone", "u-phone", false)
            ]
        );
    }

    #[test]
    fn a_full_stop_is_part_of_the_name_when_a_saved_name_has_it() {
        let any = |_: &Saved| Ok(true);
        let both = vec![saved("Acme Inc.", "u-dot", false), saved("Acme Inc", "u-plain", false)];
        assert_eq!(pick_network(&both, "Acme Inc.", any).map(|n| &n.uuid[..]), Ok("u-dot"));
        assert_eq!(pick_network(&both, "Acme Inc", any).map(|n| &n.uuid[..]), Ok("u-plain"));
        // Only the plain name saved: the sentence's full stop is dropped.
        let plain = vec![saved("Acme Inc", "u-plain", false)];
        assert_eq!(
            pick_network(&plain, "Acme Inc.", any).map(|n| &n.uuid[..]),
            Ok("u-plain")
        );
        assert_eq!(
            pick_network(&plain, "acme inc!", any).map(|n| &n.uuid[..]),
            Ok("u-plain")
        );
        assert!(pick_network(&plain, ".", any).is_err());
    }

    #[test]
    fn picks_a_saved_network_by_name_and_never_guesses() {
        let s = saved_wifi(LISTING).unwrap();
        assert_eq!(pick_network(&s, "office", any).map(|n| &n.name[..]), Ok("Office"));
        assert_eq!(
            pick_network(&s, "Office guest", any).map(|n| &n.name[..]),
            Ok("Office Guest")
        );
        // Only some of the words: never another network ("Office" is not
        // "Office Guest"); the error lists the names instead.
        let err = pick_network(&s, "guest", any).unwrap_err();
        assert!(err.contains("\"Office Guest\""), "{err}");
        // Same words, other punctuation: not the name the user gave.
        assert!(pick_network(&s, "home 5g", any).unwrap_err().contains("\"Home:5G\""));
        assert_eq!(pick_network(&s, "home:5g", any).map(|n| &n.name[..]), Ok("Home:5G"));
        let apostrophes = vec![saved("O'Brien", "ob", false)];
        assert!(pick_network(&apostrophes, "O\u{2019}Brien", any).is_err());
        let err = pick_network(&s, "cafe", any).unwrap_err();
        assert!(
            err.contains("no saved Wi-Fi network matches") && err.contains("\"Office\""),
            "{err}"
        );
        assert!(
            pick_network(&[], "x", any)
                .unwrap_err()
                .contains("no saved Wi-Fi networks")
        );
        let two = vec![saved("Lab North", "a", false), saved("Lab South", "b", false)];
        let err = pick_network(&two, "lab", any).unwrap_err();
        assert!(
            err.contains("no saved Wi-Fi network matches") && err.contains("\"Lab North\""),
            "{err}"
        );
    }

    /// A fake nmcli that keeps the listing up to date like NetworkManager:
    /// a join first drops the other Wi-Fi profile when there is one adapter
    /// (`devices` lists more), radio off drops them all, `connection down`
    /// and `device disconnect` drop one, a rejoin brings one back. Sleeps
    /// come from the arguments and from `down_s` / `rejoin_s`; `ends` logs
    /// each call as it finishes.
    #[cfg(unix)]
    const FAKE_NMCLI: &str = r#"#!/bin/sh
D='@DIR@'
L="$D/listing"
[ "$1 $2" = "--colors no" ] || { echo "Error: --colors no missing" >&2; exit 99; }
shift 2
echo "$@" >> "$D/calls"
down() { sed -i "s/^\(.*:$1:802-11-wireless\):yes:[a-z]*:[^:]*\$/\1:no::/" "$L"; }
up() { sed -i "s/^\(.*:$1:802-11-wireless\):[a-z]*:[a-z]*:[^:]*\$/\1:yes:$2:wlp1s0/" "$L"; }
all_down() { sed -i 's/^\(.*:802-11-wireless\):yes:[a-z]*:[^:]*$/\1:no::/' "$L"; }
# The join of $1 replaces every other Wi-Fi network in one write, as
# NetworkManager does on one adapter: no read sees the old one down before
# the new one is up. The same write adds an inactive `u-landed` line, so a
# listing records whether the join landed.
switch_to() { sed -i -e 's/^\(.*:802-11-wireless\):yes:[a-z]*:[^:]*$/\1:no::/' -e "s/^\(.*:$1:802-11-wireless\):[a-z]*:[a-z]*:[^:]*\$/\1:yes:$2:wlp1s0/" -e '$a Landed:u-landed:dummy:no::' "$L"; }
adapters=1
[ -f "$D/devices" ] && adapters=$(grep -c ':wifi$' "$D/devices")
case "$*" in
  *'802-11-wireless.mode'*)
    # `up_on_lookup`: this profile comes up (once) during the lookup;
    # `line_on_lookup`: this listing line is added (once) then.
    if [ -f "$D/up_on_lookup" ]; then up "$(cat "$D/up_on_lookup")" activated; rm "$D/up_on_lookup"; fi
    if [ -f "$D/line_on_lookup" ]; then cat "$D/line_on_lookup" >> "$L"; rm "$D/line_on_lookup"; fi
    [ "$6" = u-phone ] && echo ap || echo infrastructure ;;
  *'-flags'*)
    # `flags`: lines "<uuid> <property> <value>"; every other asked
    # property is "0 (none)". `flags_fail`: the read fails (an older
    # nmcli that does not know a property).
    [ -f "$D/flags_fail" ] && { echo "Error: invalid field" >&2; exit 2; }
    # `device_states_on_flags`: becomes the device list during this read.
    if [ -f "$D/device_states_on_flags" ]; then mv "$D/device_states_on_flags" "$D/device_states"; fi
    for f in $(echo "$2" | tr ',' ' '); do
      # Most fixtures have no overrides. Avoid two processes per flag
      # eating the discovery timeout before the test reaches the join.
      v=
      if [ -f "$D/flags" ]; then v=$(grep "^$6 $f " "$D/flags" | cut -d' ' -f3-); fi
      echo "${v:-0 (none)}"
    done ;;
  *radio)
    # `radio_fail_at`: the first radio read at or after this time (seconds
    # since the epoch) fails, once.
    if [ -f "$D/radio_fail_at" ] && awk "BEGIN{exit !($(date +%s.%N) >= $(cat "$D/radio_fail_at"))}"; then
      rm "$D/radio_fail_at"; echo "Error: NetworkManager is busy" >&2; exit 8
    fi
    echo "$(cat "$D/hw" 2>/dev/null || echo enabled):$(cat "$D/radio" 2>/dev/null || echo @RADIO@)" ;;
  __snapshot)
    # `up_on_snapshot`: this profile came up just before the snapshot.
    if [ -f "$D/up_on_snapshot" ]; then up "$(cat "$D/up_on_snapshot")" activated; rm "$D/up_on_snapshot"; fi
    # `line_on_snapshot`: this listing line is added just before the snapshot.
    if [ -f "$D/line_on_snapshot" ]; then cat "$D/line_on_snapshot" >> "$L"; rm "$D/line_on_snapshot"; fi
    # `up_iface_on_snapshot`: this interface (outside NetworkManager) comes up with the snapshot.
    if [ -f "$D/up_iface_on_snapshot" ]; then i=$(cat "$D/up_iface_on_snapshot"); mkdir -p "$D/net/$i/phy80211"; echo 0x1003 > "$D/net/$i/flags"; rm "$D/up_iface_on_snapshot"; fi
    # `device_on_snapshot`: the active profile moves to this interface just before the snapshot.
    if [ -f "$D/device_on_snapshot" ]; then sed -i "s/:activated:wlp1s0\$/:activated:$(cat "$D/device_on_snapshot")/" "$L"; rm "$D/device_on_snapshot"; fi
    echo "$(cat "$D/hw" 2>/dev/null || echo enabled):$(cat "$D/radio" 2>/dev/null || echo @RADIO@)"
    cat "$L" ;;
  networking) cat "$D/networking" 2>/dev/null || echo enabled ;;
  *'DEVICE,TYPE device') cat "$D/devices" 2>/dev/null || printf 'enp2s0:ethernet\nwlp1s0:wifi\nlo:loopback\n' ;;
  *'DEVICE,TYPE,STATE device')
    # `radio_off_on_devices`: Wi-Fi is turned off (in Settings) during this read.
    if [ -f "$D/radio_off_on_devices" ]; then rm "$D/radio_off_on_devices"; all_down; echo disabled > "$D/radio"; fi
    # `up_on_devices`: this profile comes up (once) during this read.
    if [ -f "$D/up_on_devices" ]; then up "$(cat "$D/up_on_devices")" activated; rm "$D/up_on_devices"; fi
    cat "$D/device_states" 2>/dev/null || printf 'enp2s0:ethernet:connected\nwlp1s0:wifi:connected\nlo:loopback:unmanaged\n' ;;
  *'GENERAL.AUTOCONNECT device show'*)
    a=$(cat "$D/autoconnect" 2>/dev/null || echo yes)
    # `busy_after_no`: the first time it reads "no", the next listing fails.
    if [ "$a" = no ] && [ -f "$D/busy_after_no" ]; then rm "$D/busy_after_no"; echo 1 > "$D/list_fail"; fi
    echo "$a" ;;
  *'connection show')
    # Publish a late join on the first listing after the timed-out
    # nmcli has exited. Signal 0 checks existence without sending a signal.
    if [ -f "$D/pending_join" ] && read -r pid uuid < "$D/pending_join" && ! kill -0 "$pid" 2>/dev/null; then
      switch_to "$uuid" activating
      rm -f "$D/pending_join"
    fi
    # `list_fail`: how many more listings fail (NetworkManager busy).
    n=$(cat "$D/list_fail" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then
      echo $((n - 1)) > "$D/list_fail"; echo "Error: NetworkManager is busy" >&2; exit 8
    fi
    if [ -f "$D/list_fail_until" ] && awk "BEGIN{exit !($(date +%s.%N) < $(cat "$D/list_fail_until"))}"; then
      echo "Error: NetworkManager is busy" >&2; exit 8
    fi
    # `blind_join`: every listing fails while the join's nmcli runs.
    [ -f "$D/joining" ] && { echo "Error: NetworkManager is busy" >&2; exit 8; }
    # `radio_off_on_listing`: Wi-Fi is turned off (in Settings) during the Nth listing.
    if [ -f "$D/radio_off_on_listing" ]; then
      k=$(($(cat "$D/radio_off_on_listing") - 1)); echo "$k" > "$D/radio_off_on_listing"
      if [ "$k" -eq 0 ]; then rm "$D/radio_off_on_listing"; all_down; echo disabled > "$D/radio"; fi
    fi
    cat "$L" ;;
  'radio wifi off')
    # `off_fails_once`: this "off" fails and changes nothing (once).
    if [ -f "$D/off_fails_once" ]; then rm "$D/off_fails_once"; echo "Error: timeout" >&2; exit 1; fi
    # `off_late_s`: NetworkManager turns the radio off only that much later
    # (in the daemon, so killing nmcli does not stop it).
    if [ -f "$D/off_late_s" ]; then
      echo "$@" >> "$D/applied"
      w=$(cat "$D/off_late_s"); rm "$D/off_late_s"
      # `home_drop_s`: Home drops on its own that much later, meanwhile.
      [ -f "$D/home_drop_s" ] && (sleep "$(cat "$D/home_drop_s")"; down u-home) >/dev/null 2>&1 &
      (sleep "$w"; all_down; echo disabled > "$D/radio") >/dev/null 2>&1 &
      sleep "$w"; exit 0
    fi
    all_down; echo disabled > "$D/radio"
    printf '[main]\nWirelessEnabled=false\n' > "$D/NetworkManager.state"
    # `off_misses_rfkill`: this "off" (once) came before NetworkManager saw
    # the kernel's unblock, so it leaves the kernel block off.
    # `off_never_blocks`: every "off" does so.
    if [ -f "$D/off_never_blocks" ]; then :
    elif [ -f "$D/off_misses_rfkill" ]; then rm "$D/off_misses_rfkill"
    else for f in "$D"/rfkill/*/soft; do [ -f "$f" ] && echo 1 > "$f"; done; fi
    sleep @UP_S@ ;;
  'radio wifi on')
    # `on_fails_once`: this "on" fails and changes nothing (once).
    if [ -f "$D/on_fails_once" ]; then rm "$D/on_fails_once"; echo "Error: timeout" >&2; exit 1; fi
    # `on_noop`: exits 0 but the kernel block stays (NetworkManager only logs it).
    if [ -f "$D/on_noop" ]; then exit 0; fi
    echo enabled > "$D/radio"
    printf '[main]\nWirelessEnabled=true\n' > "$D/NetworkManager.state"
    for f in "$D"/rfkill/*/soft; do [ -f "$f" ] && echo 0 > "$f"; done
    # `on_slow_s`: answers that much later, after the change took effect.
    [ -f "$D/on_slow_s" ] && sleep "$(cat "$D/on_slow_s")"; true ;;
  *'--wait 14 connection up'*)
    if [ -f "$D/late_after_exit" ]; then
      echo "$$ $6" > "$D/pending_join"
      exit @UP_EXIT@
    fi
    # `drop_s`: NetworkManager drops the old network only that much later
    # (in the daemon, so killing nmcli does not stop it).
    if [ -f "$D/drop_s" ]; then
      # Its output goes nowhere, so it never holds nmcli's pipes open.
      # `late_state`: the state the join shows then (default activating).
      st=$(cat "$D/late_state" 2>/dev/null || echo activating)
      [ "$adapters" = 1 ] && (sleep "$(cat "$D/drop_s")"; switch_to "$6" "$st") >/dev/null 2>&1 &
    else
      [ "$adapters" = 1 ] && all_down
      up "$6" activating
    fi
    echo "$@" >> "$D/applied"
    [ -f "$D/blind_join" ] && touch "$D/joining"
    sleep @UP_S@
    rm -f "$D/joining"
    if [ @UP_EXIT@ -ne 0 ]; then
      down "$6"
      echo 'Error: Timeout expired (14 seconds)' >&2; exit @UP_EXIT@
    fi
    up "$6" activated ;;
  *'connection down'*) sleep $(cat "$D/down_s" 2>/dev/null || echo 0); down "$4" ;;
  'device disconnect '*)
    # `disconnect_s`: NetworkManager carries it out only that much later
    # (in the daemon, so killing nmcli does not stop it).
    if [ -f "$D/disconnect_s" ]; then
      echo "$@" >> "$D/applied"
      w=$(cat "$D/disconnect_s")
      [ -f "$D/home_drop_s" ] && (sleep "$(cat "$D/home_drop_s")"; down u-home) >/dev/null 2>&1 &
      # `list_fail_s`: listings fail that long once it lands.
      (sleep "$w"; sed -i "s/^\(.*:802-11-wireless\):yes:[a-z]*:$3\$/\1:no::/" "$L"; echo no > "$D/autoconnect"
       [ -f "$D/list_fail_s" ] && awk "BEGIN{printf \"%.3f\", $(date +%s.%N) + $(cat "$D/list_fail_s")}" > "$D/list_fail_until") >/dev/null 2>&1 &
      # `nmcli_extra_s`: nmcli itself answers that much after it landed.
      sleep "$w"; sleep "$(cat "$D/nmcli_extra_s" 2>/dev/null || echo 0)"
    else
      sed -i "s/^\(.*:802-11-wireless\):yes:[a-z]*:$3\$/\1:no::/" "$L"; echo no > "$D/autoconnect"
    fi ;;
  *'--wait '[05]' connection up'*)
    # Permanent refusal must survive a timeout killing this process
    # mid-write. A truncated retry counter would allow the next join.
    if [ -f "$D/refuse_always" ]; then
      echo "Error: device not ready" >&2; exit 4
    fi
    # `refuse` holds how many more attempts fail at once (adapter not ready).
    n=$(cat "$D/refuse" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then
      echo $((n - 1)) > "$D/refuse"; echo "Error: device not ready" >&2; exit 4
    fi
    sleep $(cat "$D/rejoin_s" 2>/dev/null || echo 0)
    # Joining lifts the block `device disconnect` put on the adapter.
    [ -f "$D/autoconnect" ] && echo yes > "$D/autoconnect"
    [ "$adapters" = 1 ] && all_down
    # `rejoin_fail`: how many more accepted joins fall back down (no
    # association) shortly after nmcli returned.
    n=$(cat "$D/rejoin_fail" 2>/dev/null || echo 0)
    # `rejoin_hang_s`: this join (once) stays activating that long, then fails.
    if [ -f "$D/rejoin_hang_s" ]; then
      h=$(cat "$D/rejoin_hang_s"); rm "$D/rejoin_hang_s"; up "$6" activating
      (sleep "$h"; down "$6") >/dev/null 2>&1 &
    elif [ "$n" -gt 0 ]; then
      echo $((n - 1)) > "$D/rejoin_fail"; up "$6" activating
      (sleep 0.3; down "$6") &
    else
      up "$6" activated
    fi ;;
esac
echo "$@" >> "$D/ends"
"#;

    /// A fake nmcli: logs calls, prints `LISTING` and the radio state from
    /// files, and sleeps `up_s` in `connection up`.
    #[cfg(unix)]
    fn fake(tag: &str, radio: &str, up_s: &str, up_exit: u8) -> (PathBuf, PathBuf) {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("freefall-nmcli-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("listing"), LISTING).unwrap();
        // The kernel's interfaces: none by default (an empty directory, not
        // a missing one, which refuses).
        std::fs::create_dir_all(dir.join("net")).unwrap();
        // NetworkManager's saved setting matches the radio it reports.
        std::fs::write(
            dir.join("NetworkManager.state"),
            format!(
                "[main]\nNetworkingEnabled=true\nWirelessEnabled={}\n",
                radio == "enabled"
            ),
        )
        .unwrap();
        let log = dir.join("calls");
        let body = FAKE_NMCLI
            .replace("@DIR@", &dir.display().to_string())
            .replace("@RADIO@", radio)
            .replace("@UP_S@", up_s)
            .replace("@UP_EXIT@", &up_exit.to_string());
        let prog = dir.join("nmcli");
        std::fs::write(&prog, body).unwrap();
        std::fs::set_permissions(&prog, std::fs::Permissions::from_mode(0o755)).unwrap();
        (prog, log)
    }

    /// Replace the fake's listing in one step: a reader never sees it empty.
    #[cfg(unix)]
    fn put(listing: &std::path::Path, text: String) -> std::io::Result<()> {
        let tmp = listing.with_extension("new");
        std::fs::write(&tmp, text)?;
        std::fs::rename(tmp, listing)
    }

    #[cfg(unix)]
    fn wait_done(mut sw: WifiSwitch) -> Result<&'static str, String> {
        let start = Instant::now();
        loop {
            if let Some(r) = sw.poll() {
                return r;
            }
            assert!(start.elapsed() < Duration::from_secs(10), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    /// The fake has started the join and changed its listing.
    #[cfg(unix)]
    fn applied(log: &std::path::Path) -> bool {
        log.with_file_name("applied").exists()
    }

    // The fake logs a call before it takes the network down. Wait for
    // the radio change itself so Stop actually has a network to rejoin.
    #[cfg(unix)]
    fn wait_for_radio_off(log: &std::path::Path) {
        let start = Instant::now();
        let radio = log.with_file_name("radio");
        while std::fs::read_to_string(&radio).unwrap_or_default().trim() != "disabled" {
            assert!(start.elapsed() < Duration::from_secs(5), "radio stayed on");
            std::thread::sleep(Duration::from_millis(5));
        }
        assert!(calls(log).iter().any(|line| line == "radio wifi off"));
    }

    /// The calls that change something (reads left out).
    #[cfg(unix)]
    fn changes(log: &std::path::Path) -> Vec<String> {
        calls(log)
            .into_iter()
            .filter(|l| {
                !l.contains("connection show")
                    && !l.ends_with(" radio")
                    && l != "networking"
                    && l != "__snapshot"
                    && !l.ends_with("TYPE device")
                    && !l.ends_with("STATE device")
                    && !l.contains("GENERAL.AUTOCONNECT")
            })
            .collect()
    }

    #[cfg(unix)]
    fn calls(log: &std::path::Path) -> Vec<String> {
        std::fs::read_to_string(log)
            .unwrap_or_default()
            .lines()
            .map(String::from)
            .collect()
    }

    #[cfg(unix)]
    #[test]
    fn wifi_lines_become_nmcli_calls_on_saved_networks_only() {
        let (prog, log) = fake("lines", "enabled", "0", 0);
        let nm = Nmcli::with_program(&prog);
        let run = |op: Wifi| {
            let _ = std::fs::remove_file(&log);
            // Each line starts from the same state: radio on, Home joined.
            let _ = std::fs::remove_file(prog.parent().unwrap().join("radio"));
            put(&prog.parent().unwrap().join("listing"), LISTING.into()).unwrap();
            let r = wait_done(WifiSwitch::start(nm.clone(), op));
            (r, calls(&log))
        };
        assert_eq!(
            run(Wifi::Radio(false)),
            (
                Ok("nmcli"),
                vec![
                    "networking".into(),
                    "-t -f WIFI-HW,WIFI radio".into(),
                    "-t -f NAME,UUID,TYPE,ACTIVE,STATE,DEVICE connection show".into(),
                    format!("-g {SECRET_FLAGS} connection show uuid u-home"),
                    "-t -f DEVICE,TYPE,STATE device".into(),
                    "-t -f NAME,UUID,TYPE,ACTIVE,STATE,DEVICE connection show".into(),
                    "__snapshot".into(),
                    "radio wifi off".into(),
                    "-t -f WIFI-HW,WIFI radio".into()
                ]
            )
        );
        // Already on: nothing to change.
        assert_eq!(
            run(Wifi::Radio(true)),
            (
                Ok("nmcli"),
                vec!["networking".into(), "-t -f WIFI-HW,WIFI radio".into()]
            )
        );
        let (r, c) = run(Wifi::Connect("office".into()));
        assert_eq!(r, Ok("nmcli"));
        // The join, then only the watcher's reads.
        let join = c
            .iter()
            .position(|l| l == "--wait 14 connection up uuid u-office ifname wlp1s0");
        assert!(join.is_some(), "{c:?}");
        assert!(
            c[join.unwrap() + 1..].iter().all(|l| l.starts_with("-t -f NAME")),
            "{c:?}"
        );
        // Already joined: nothing to change.
        let (r, c) = run(Wifi::Connect("Home:5G".into()));
        assert_eq!((r, c.len()), (Ok("nmcli"), 2), "listing and mode only");
        let (r, c) = run(Wifi::Disconnect);
        assert_eq!(r, Ok("nmcli"));
        assert_eq!(c.last().map(String::as_str), Some("device disconnect wlp1s0"));
        // Unknown network: refused, and no connection is ever created.
        let (r, c) = run(Wifi::Connect("Cafe Free".into()));
        assert!(r.unwrap_err().contains("no saved Wi-Fi network"));
        assert!(
            c.iter().all(|l| !l.contains(" up ") && !l.contains("wifi connect")),
            "{c:?}"
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_undoes_a_join_and_a_timed_out_join_is_undone_before_reporting() {
        let (prog, log) = fake("stop", "enabled", "0.4", 0);
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        std::thread::sleep(Duration::from_millis(900));
        assert_eq!(sw.poll(), None, "a stopped join reports nothing");
        assert_eq!(
            changes(&log).last().map(String::as_str),
            Some("--wait 0 connection up uuid u-home ifname wlp1s0")
        );

        // Stopped while reading the networks: nothing is joined.
        std::fs::remove_file(&log).unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        sw.cancel();
        drop(sw);
        std::thread::sleep(Duration::from_millis(300));
        assert!(
            calls(&log).iter().all(|l| !l.contains("connection up")),
            "{:?}",
            calls(&log)
        );

        // A join that outlives the limit is undone, then reported. (Stop
        // may have killed the listing before it logged anything.)
        let _ = std::fs::remove_file(&log);
        let nm = Nmcli::with_program(&prog).with_apply_cap(Duration::from_millis(150));
        let err = wait_done(WifiSwitch::start(nm, Wifi::Connect("Office".into()))).unwrap_err();
        assert!(err.contains("did not answer"), "{err}");
        assert_eq!(
            changes(&log).last().map(String::as_str),
            Some("--wait 0 connection up uuid u-home ifname wlp1s0")
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn stop_kills_a_slow_join_and_returns_only_after_leaving_it() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("slowjoin", "enabled", "5", 0);
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        let t = Instant::now();
        sw.cancel();
        // The client may exit right after cancel: the undo must be done by now
        // (it watches the old network for LATE_JOIN).
        assert!(t.elapsed() < Duration::from_secs(3), "Stop waited {:?}", t.elapsed());
        assert_eq!(
            changes(&log).last().map(String::as_str),
            Some("--wait 0 connection up uuid u-home ifname wlp1s0")
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[test]
    fn a_literal_name_wins_over_a_lookalike() {
        let s = vec![saved("Office-Guest", "a", false), saved("Office Guest", "b", false)];
        assert_eq!(pick_network(&s, "Office-Guest", any).map(|n| &n.uuid[..]), Ok("a"));
        assert_eq!(pick_network(&s, "office guest", any).map(|n| &n.uuid[..]), Ok("b"));
        // Same literal name twice: still refused.
        let dup = vec![saved("Lab", "a", false), saved("Lab", "b", false)];
        assert!(pick_network(&dup, "Lab", any).unwrap_err().contains("several"));
    }

    #[cfg(unix)]
    #[test]
    fn a_join_networkmanager_already_runs_is_watched_never_taken_over() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("observe", "enabled", "0", 0);
        let listing = prog.parent().unwrap().join("listing");
        put(
            &listing,
            LISTING.replace(
                "Office:u-office:802-11-wireless:no:",
                "Office:u-office:802-11-wireless:yes:activating",
            ),
        )
        .unwrap();
        let sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while calls(&log).len() < 3 {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        // It finishes on its own: reported as done.
        put(
            &listing,
            LISTING.replace(
                "Office:u-office:802-11-wireless:no:",
                "Office:u-office:802-11-wireless:yes:activated",
            ),
        )
        .unwrap();
        assert_eq!(wait_done(sw), Ok("nmcli"));
        // Stopped while watching: nothing is changed either way.
        put(
            &listing,
            LISTING.replace(
                "Office:u-office:802-11-wireless:no:",
                "Office:u-office:802-11-wireless:yes:activating",
            ),
        )
        .unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        std::thread::sleep(Duration::from_millis(400));
        sw.cancel();
        assert_eq!(sw.poll(), None);
        let c = calls(&log);
        assert!(c.iter().all(|l| l.contains("connection show")), "only reads: {c:?}");
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_stopped_or_failed_join_restores_the_network_it_replaced() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("restore", "enabled", "5", 0);
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        let c = changes(&log);
        assert_eq!(
            &c[c.len() - 2..],
            [
                "--wait 14 connection up uuid u-office ifname wlp1s0",
                "--wait 0 connection up uuid u-home ifname wlp1s0"
            ],
            "{c:?}"
        );
        // A join that fails (wrong password: exit 4) after NetworkManager
        // dropped the old network brings the old one back too.
        let (prog, log) = fake("failed", "enabled", "0.5", 4);
        let err = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ))
        .unwrap_err();
        assert!(err.contains("exit status: 4"), "{err}");
        let c = changes(&log);
        assert_eq!(
            &c[c.len() - 2..],
            [
                "--wait 14 connection up uuid u-office ifname wlp1s0",
                "--wait 0 connection up uuid u-home ifname wlp1s0"
            ],
            "{c:?}"
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[test]
    fn odd_listings_fail_instead_of_guessing() {
        // A localized or unknown ACTIVE value is never taken as "no".
        let err = saved_wifi("Home:u:802-11-wireless:sí:activated:wlp1s0\n").unwrap_err();
        assert!(err.contains("unexpected nmcli ACTIVE"), "{err}");
        assert!(saved_wifi("Home:802-11-wireless:yes\n").is_err(), "old field layout");
        // A wired profile with the same name never shadows the Wi-Fi one.
        let s = saved_wifi(LISTING).unwrap();
        assert_eq!(pick_network(&s, "Office", any).map(|n| &n.uuid[..]), Ok("u-office"));
    }

    #[cfg(unix)]
    #[test]
    fn nmcli_runs_in_the_c_locale_and_its_own_wait_timeout_is_undone() {
        // The join shows for 0.5 s before nmcli's own wait runs out, as
        // with NetworkManager (a join it never showed is a different case).
        let (prog, log) = fake("locale", "enabled", "0.5", 3);
        let dir = prog.parent().unwrap().to_path_buf();
        // Record the child's locale next to the calls.
        let script = std::fs::read_to_string(&prog).unwrap().replacen(
            "#!/bin/sh\n",
            &format!("#!/bin/sh\necho \"$LC_ALL\" > '{}'\n", dir.join("locale").display()),
            1,
        );
        std::fs::write(&prog, script).unwrap();
        let err = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ))
        .unwrap_err();
        // nmcli explains on stderr; the decision uses the exit code.
        assert!(err.contains("exit status: 3") && err.ends_with("(14 seconds)"), "{err}");
        assert_eq!(
            changes(&log).last().map(String::as_str),
            Some("--wait 0 connection up uuid u-home ifname wlp1s0"),
            "nmcli's --wait ran out: the join is left again"
        );
        assert_eq!(std::fs::read_to_string(dir.join("locale")).unwrap().trim(), "C.UTF-8");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn disconnect_refuses_when_several_wifi_networks_are_active() {
        let (prog, log) = fake("multi", "enabled", "0", 0);
        let listing = prog.parent().unwrap().join("listing");
        put(
            &listing,
            LISTING.replace("u-guest:802-11-wireless:no:", "u-guest:802-11-wireless:yes:activated"),
        )
        .unwrap();
        let err = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Disconnect)).unwrap_err();
        assert!(err.contains("several Wi-Fi networks are active"), "{err}");
        assert!(calls(&log).iter().all(|l| !l.contains("down")), "{:?}", calls(&log));
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_after_turning_the_radio_off_turns_it_on_and_rejoins() {
        use freefall_client_core::backend::Pending;
        // `radio wifi off` takes a moment here, so Stop lands during it.
        let (prog, log) = fake("radio", "enabled", "5", 0);
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false));
        wait_for_radio_off(&log);
        sw.cancel();
        let c = changes(&log);
        assert_eq!(
            &c[c.len() - 2..],
            ["radio wifi on", "--wait 5 connection up uuid u-home ifname wlp1s0"],
            "{c:?}"
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[test]
    fn the_whole_line_fits_the_brains_wait() {
        // Discovery, the join and the undo of one replaced network, each at
        // its limit, still stay within the 26 s budget (the brain waits 30 s).
        assert!(QUICK + JOIN + QUICK + QUICK <= BUDGET);
        assert!(BUDGET < Duration::from_secs(30));
    }

    #[test]
    fn exact_names_keep_their_spaces_and_hotspots_never_match() {
        let s = vec![saved("Office", "a", false), saved("Office ", "b", false)];
        assert_eq!(pick_network(&s, "Office ", any).map(|n| &n.uuid[..]), Ok("b"));
        assert_eq!(pick_network(&s, "Office", any).map(|n| &n.uuid[..]), Ok("a"));
        let client = |n: &Saved| Ok(n.uuid != "ap");
        // A hotspot only matched by words is skipped for the network.
        let s = vec![
            saved("Office-AP", "ap", false),
            saved("Office AP WiFi", "client", false),
        ];
        assert_eq!(
            pick_network(&s, "office ap wifi", client).map(|n| &n.uuid[..]),
            Ok("client")
        );
        let s = vec![saved("Lab Hotspot", "ap", false), saved("Lab Network", "client", false)];
        assert!(pick_network(&s, "lab", client).is_err(), "a partial name never joins");
        // A hotspot named exactly as asked never falls through to a lookalike.
        let s = vec![saved("Office", "ap", false), saved("Office Guest", "client", false)];
        let err = pick_network(&s, "Office", client).unwrap_err();
        assert!(err.contains("only matches hotspot"), "{err}");
        assert!(pick_network(&s, "office", client).is_err(), "case aside, still literal");
        let only = vec![saved("Phone", "ap", false)];
        let err = pick_network(&only, "phone", client).unwrap_err();
        assert!(err.contains("only matches hotspot"), "{err}");
        let broken = |_: &Saved| Err("wifi_failed: nmcli timed out".to_string());
        assert!(pick_network(&only, "phone", broken).unwrap_err().contains("timed out"));
    }

    #[cfg(unix)]
    #[test]
    fn joining_a_hotspot_profile_is_refused_before_any_change() {
        let (prog, log) = fake("hotspot", "enabled", "0", 0);
        let r = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Phone".into()),
        ));
        assert!(r.unwrap_err().contains("only matches hotspot"));
        let c = calls(&log);
        assert!(c.iter().all(|l| l.contains("connection show")), "only reads: {c:?}");
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_after_the_join_finished_but_before_it_was_taken_undoes_it() {
        let (prog, log) = fake("late", "enabled", "0", 0);
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !matches!(*lock(&sw.state), State::Done(..)) {
            assert!(start.elapsed() < Duration::from_secs(10), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        assert_eq!(sw.poll(), None, "a cancelled result is never reported");
        let c = changes(&log);
        let tail: Vec<&str> = c.iter().rev().take(2).rev().map(String::as_str).collect();
        assert_eq!(
            tail,
            vec![
                "--wait 14 connection up uuid u-office ifname wlp1s0",
                "--wait 0 connection up uuid u-home ifname wlp1s0"
            ]
        );
        // Taken first, the result stands and a late cancel changes nothing.
        let _ = std::fs::remove_file(&log);
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        let r = loop {
            if let Some(r) = sw.poll() {
                break r;
            }
            assert!(start.elapsed() < Duration::from_secs(10), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        };
        sw.cancel();
        assert_eq!(r, Ok("nmcli"));
        assert!(calls(&log).iter().all(|l| !l.contains("down")));
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_whose_rejoin_never_holds_says_so() {
        use freefall_client_core::backend::Pending;
        // The join shows at once (so NetworkManager clearly had it), Stop
        // takes it down, but every rejoin of the old network falls back
        // down: Stop says the change could not be confirmed undone.
        let (prog, log) = fake("rejoinnever", "enabled", "2", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("rejoin_fail"), "1000").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        std::thread::sleep(Duration::from_millis(200));
        assert_eq!(sw.cancel().as_deref(), Some(UNDO_UNCONFIRMED));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_whose_radio_off_misses_the_kernel_block_says_so() {
        // "wifi on" finished but was not taken. Stop turns the radio off,
        // NetworkManager shows it disabled, but the kernel block never
        // comes back: Stop says the change could not be confirmed undone.
        let (prog, _log) = fake("radiohalf", "disabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        let switch = dir.join("rfkill/rfkill0");
        std::fs::create_dir_all(&switch).unwrap();
        std::fs::write(switch.join("type"), "wlan\n").unwrap();
        std::fs::write(switch.join("soft"), "1\n").unwrap();
        std::fs::write(switch.join("hard"), "0\n").unwrap();
        std::fs::write(dir.join("NetworkManager.state"), "[main]\nWirelessEnabled=false\n").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(true));
        let start = Instant::now();
        while !matches!(*lock(&sw.state), State::Done(Ok(_), _)) {
            assert!(start.elapsed() < Duration::from_secs(10), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
        std::fs::write(dir.join("off_never_blocks"), "").unwrap();
        assert_eq!(sw.cancel().as_deref(), Some(UNDO_UNCONFIRMED));
        assert_eq!(std::fs::read_to_string(dir.join("radio")).unwrap().trim(), "disabled");
        // When the block does come back, no note.
        std::fs::remove_file(dir.join("off_never_blocks")).unwrap();
        std::fs::write(switch.join("soft"), "1\n").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(true));
        let start = Instant::now();
        while !matches!(*lock(&sw.state), State::Done(Ok(_), _)) {
            assert!(start.elapsed() < Duration::from_secs(10), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(sw.cancel(), None);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn a_stop_whose_wait_for_the_rollback_runs_out_says_so() {
        use freefall_client_core::backend::Pending;
        // The worker never finishes within Stop's wait: nothing confirms the
        // change was undone. Stopped while still finding the network (no
        // change sent yet) stays quiet.
        let make = |state| WifiSwitch {
            state: Arc::new(Mutex::new(state)),
            stop: Arc::new(AtomicBool::new(false)),
            finished: crate::tool::Finished::default(),
            nm: Nmcli::with_program(std::path::Path::new("/nonexistent/nmcli")),
            deadline: Instant::now(),
            note: Arc::new(Mutex::new(None)),
        };
        let mut sw = make(State::Applying);
        assert_eq!(sw.cancel().as_deref(), Some(UNDO_UNCONFIRMED));
        // Still finding: nothing was sent, so nothing to warn about.
        let mut sw = make(State::Finding);
        assert_eq!(sw.cancel(), None);
        let mut sw = make(State::Applying);
        *sw.note.lock().unwrap() = Some(UNCONFIRMED.to_string());
        assert_eq!(sw.cancel().as_deref(), Some(UNCONFIRMED));
        std::mem::forget(sw);
    }

    #[cfg(unix)]
    #[test]
    fn a_late_join_whose_rollback_is_refused_names_the_rollback() {
        use freefall_client_core::backend::Pending;
        // nmcli gives up, NetworkManager shows the join on a later read,
        // and every rejoin of Home is refused: Office is visibly up and
        // Home down, so the note is that the undo is unconfirmed, not that
        // NetworkManager may still join later.
        let (prog, log) = fake("laterefused", "enabled", "0", 3);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("late_after_exit"), "").unwrap();
        std::fs::write(dir.join("refuse_always"), "").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !matches!(*lock(&sw.state), State::Done(..)) {
            assert!(start.elapsed() < Duration::from_secs(90), "never finished");
            std::thread::sleep(Duration::from_millis(20));
        }
        let warning = sw.cancel();
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-office:802-11-wireless:yes:activating:wlp1s0"),
            "{listing}"
        );
        assert!(listing.contains("u-home:802-11-wireless:no::"), "{listing}");
        assert!(
            changes(&log)
                .iter()
                .any(|line| line == "--wait 0 connection up uuid u-home ifname wlp1s0")
        );
        assert_eq!(warning.as_deref(), Some(UNDO_UNCONFIRMED));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_whose_undo_cannot_be_checked_says_so() {
        // The join finished but was not taken; Stop undoes it while every
        // listing fails, so nothing shows the old network back. Stop says
        // so (the session adds it to the stopped result) rather than claim
        // it was undone. A confirmed undo carries no note.
        let (prog, log) = fake("uncheckable", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !matches!(*lock(&sw.state), State::Done(..)) {
            assert!(start.elapsed() < Duration::from_secs(10), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
        let until = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            + Duration::from_secs(120);
        std::fs::write(dir.join("list_fail_until"), format!("{:.3}", until.as_secs_f64())).unwrap();
        assert_eq!(sw.cancel().as_deref(), Some(UNDO_UNCONFIRMED));
        let _ = std::fs::remove_file(dir.join("list_fail_until"));
        let _ = std::fs::remove_file(&log);
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !matches!(*lock(&sw.state), State::Done(..)) {
            assert!(start.elapsed() < Duration::from_secs(10), "never finished");
            std::thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(sw.cancel(), None);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_stop_during_failure_cleanup_rolls_back_only_once() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("cleanup", "enabled", "0.5", 3);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("rejoin_s"), "0.15").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !calls(&log)
            .iter()
            .any(|l| l == "--wait 0 connection up uuid u-home ifname wlp1s0")
        {
            assert!(start.elapsed() < Duration::from_secs(10), "never rolled back");
            std::thread::sleep(Duration::from_millis(2));
        }
        sw.cancel();
        assert_eq!(sw.poll(), None);
        let c = calls(&log);
        let count = |x: &str| c.iter().filter(|l| *l == x).count();
        assert_eq!(count("--wait 0 connection up uuid u-home ifname wlp1s0"), 1, "{c:?}");
        assert_eq!(count("connection down uuid u-office"), 0, "{c:?}");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn stop_returns_only_after_a_slow_rollback_has_finished() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("slowundo", "enabled", "5", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        // The radio-off rejoin may take up to 7 s: past the old fixed 5 s.
        std::fs::write(dir.join("rejoin_s"), "5.5").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false));
        wait_for_radio_off(&log);
        sw.cancel();
        let ends = std::fs::read_to_string(dir.join("ends")).unwrap_or_default();
        assert!(
            ends.lines()
                .any(|l| l == "--wait 5 connection up uuid u-home ifname wlp1s0"),
            "cancel returned before the rejoin finished: {ends:?}"
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn no_change_is_sent_without_time_to_undo_it() {
        let (prog, log) = fake("budget", "enabled", "0", 0);
        // Every Wi-Fi profile active: rejoining them all needs the budget.
        let many: String = (0..9)
            .map(|i| format!("Net{i}:u-{i}:802-11-wireless:yes:activated:wlp{i}s0\n"))
            .collect();
        put(&prog.parent().unwrap().join("listing"), many).unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().to_lowercase().contains("nothing was changed"));
        assert!(calls(&log).iter().all(|l| l != "radio wifi off"));
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[test]
    fn a_literal_name_without_letters_still_matches() {
        let s = vec![saved("---", "dash", false), saved("Office", "o", false)];
        assert_eq!(pick_network(&s, "---", any).map(|n| &n.uuid[..]), Ok("dash"));
        assert!(
            pick_network(&s, "--", any)
                .unwrap_err()
                .contains("no saved Wi-Fi network matches")
        );
    }

    #[cfg(unix)]
    #[test]
    fn a_stopped_join_with_nothing_to_return_to_leaves_the_new_network() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("fresh", "enabled", "5", 0);
        put(
            &prog.parent().unwrap().join("listing"),
            LISTING.replace("802-11-wireless:yes:activated:wlp1s0", "802-11-wireless:no::"),
        )
        .unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        assert_eq!(
            changes(&log).last().map(String::as_str),
            Some("connection down uuid u-office")
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn disconnect_needs_the_interface_nmcli_reports() {
        let (prog, log) = fake("nodev", "enabled", "0", 0);
        put(
            &prog.parent().unwrap().join("listing"),
            LISTING.replace(":activated:wlp1s0", ":activated:"),
        )
        .unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Disconnect));
        assert!(r.unwrap_err().contains("no interface"));
        assert!(calls(&log).iter().all(|l| !l.contains("disconnect")));
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_join_is_refused_with_two_wifi_adapters_before_any_change() {
        let (prog, log) = fake("twoadapters", "enabled", "0", 0);
        std::fs::write(
            prog.parent().unwrap().join("devices"),
            "wlp1s0:wifi\nwlp2s0:wifi\nenp2s0:ethernet\n",
        )
        .unwrap();
        let r = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ));
        assert!(r.unwrap_err().contains("more than one Wi-Fi adapter"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn no_wifi_change_while_a_hand_started_vpn_is_connected() {
        let (prog, log) = fake("vpn", "enabled", "0", 0);
        let listing = prog.parent().unwrap().join("listing");
        put(&listing, format!("{LISTING}Work VPN:u-vpn:vpn:yes:activated:wlp1s0\n")).unwrap();
        for op in [Wifi::Radio(false), Wifi::Connect("Office".into()), Wifi::Disconnect] {
            let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), op));
            assert!(r.unwrap_err().contains("VPN \"Work VPN\" is connected"));
        }
        assert_eq!(changes(&log), Vec::<String>::new());
        put(
            &listing,
            format!("{LISTING}Screen:u-p2p:wifi-p2p:yes:activated:p2p-dev-wlp1s0\n"),
        )
        .unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("Wi-Fi Direct link \"Screen\""));
        assert_eq!(changes(&log), Vec::<String>::new());
        // An inactive VPN profile, or WireGuard (its own device), is fine.
        put(
            &listing,
            format!("{LISTING}Work VPN:u-vpn:vpn:no::\nwg0:u-wg:wireguard:yes:activated:wg0\n"),
        )
        .unwrap();
        assert!(wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Disconnect)).is_ok());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_rejoin_never_reactivates_a_profile_it_could_not_read() {
        // Home is up; the first listings fail. A rejoin must read again,
        // not run `connection up` (which would bounce a working network).
        let (prog, log) = fake("listfail", "enabled", "0", 0);
        std::fs::write(prog.parent().unwrap().join("list_fail"), "3").unwrap();
        let step = Step::Rejoin {
            uuid: "u-home".into(),
            device: "wlp1s0".into(),
            wait_s: "0",
            watch: Duration::ZERO,
        };
        undo_step(&Nmcli::with_program(&prog), &(step, QUICK));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_rejoin_that_falls_back_down_is_asked_for_again() {
        // `--wait 0` returns once NetworkManager accepts the join; here the
        // first one never associates. The rollback must notice and ask again.
        let (prog, log) = fake("rejoinfail", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::write(dir.join("rejoin_fail"), "1").unwrap();
        let step = Step::Rejoin {
            uuid: "u-office".into(),
            device: "wlp1s0".into(),
            wait_s: "0",
            watch: Duration::ZERO,
        };
        undo_step(&Nmcli::with_program(&prog), &(step, QUICK));
        let ups = changes(&log)
            .iter()
            .filter(|c| c.contains("connection up uuid u-office"))
            .count();
        assert_eq!(ups, 2);
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("Office:u-office:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_network_whose_password_is_not_saved_is_never_dropped() {
        // Home asks for its password each time (psk-flags 2): Stop could
        // not rejoin it unattended, so nothing that drops it runs.
        let (prog, log) = fake("notsaved", "enabled", "0", 0);
        std::fs::write(
            prog.parent().unwrap().join("flags"),
            "u-home 802-11-wireless-security.psk-flags 2 (not saved)\n",
        )
        .unwrap();
        for op in [Wifi::Radio(false), Wifi::Connect("Office".into()), Wifi::Disconnect] {
            let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), op));
            assert!(r.unwrap_err().contains("asks for its password each time"));
        }
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_join_that_would_ask_for_a_password_is_refused() {
        let (prog, log) = fake("targetnotsaved", "enabled", "0", 0);
        std::fs::write(
            prog.parent().unwrap().join("flags"),
            "u-office 802-11-wireless-security.psk-flags 2 (not saved)\n",
        )
        .unwrap();
        let r = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ));
        assert!(
            r.unwrap_err()
                .contains("asks for its password each time; join it in Settings")
        );
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn every_unsaved_secret_flag_refuses_both_join_and_drop() {
        // Each secret-flag property alone, set on the active network (Stop
        // could not rejoin it) and on the target (joining would ask).
        for f in [
            "password-raw",
            "ca-cert-password",
            "client-cert-password",
            "phase2-ca-cert-password",
            "phase2-client-cert-password",
            "phase2-private-key-password",
        ] {
            assert!(SECRET_FLAGS.split(',').any(|s| s == format!("802-1x.{f}-flags")), "{f}");
        }
        for (i, field) in SECRET_FLAGS.split(',').enumerate() {
            for (uuid, op) in [
                ("u-home", Wifi::Disconnect),
                ("u-home", Wifi::Radio(false)),
                ("u-office", Wifi::Connect("Office".into())),
            ] {
                let (prog, log) = fake(&format!("flag{i}{uuid}"), "enabled", "0", 0);
                std::fs::write(
                    prog.parent().unwrap().join("flags"),
                    format!("{uuid} {field} 6 (not saved, not required)\n"),
                )
                .unwrap();
                let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), op));
                assert!(
                    r.unwrap_err().contains("asks for its password each time"),
                    "{field} on {uuid}"
                );
                assert_eq!(changes(&log), Vec::<String>::new(), "{field} on {uuid}");
                let _ = std::fs::remove_dir_all(prog.parent().unwrap());
            }
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_network_on_a_profile_deleted_when_it_drops_is_never_dropped() {
        // NetworkManager deletes generated, volatile and external profiles
        // once they go down, so Stop could not rejoin them by UUID.
        for (flags, kept) in [("2", false), ("4", false), ("8", false), ("5", false), ("1", true)] {
            for op in [Wifi::Disconnect, Wifi::Radio(false), Wifi::Connect("Office".into())] {
                let (prog, log) = fake(&format!("volatile{flags}"), "enabled", "0", 0);
                std::fs::write(
                    prog.parent().unwrap().join("profile_flags"),
                    format!("u-home {flags}\n"),
                )
                .unwrap();
                let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), op.clone()));
                if kept {
                    // In memory only (unsaved): it stays until reboot.
                    assert_eq!(r, Ok("nmcli"), "{flags} {op:?}");
                } else {
                    assert!(r.unwrap_err().contains("temporary profile"), "{flags} {op:?}");
                    assert_eq!(changes(&log), Vec::<String>::new(), "{flags} {op:?}");
                }
                let _ = std::fs::remove_dir_all(prog.parent().unwrap());
            }
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_flags_read_that_fails_changes_nothing() {
        // An nmcli too old to know one of the properties fails the read.
        for op in [Wifi::Disconnect, Wifi::Connect("Office".into())] {
            let (prog, log) = fake("flagsfail", "enabled", "0", 0);
            std::fs::write(prog.parent().unwrap().join("flags_fail"), "").unwrap();
            assert!(wait_done(WifiSwitch::start(Nmcli::with_program(&prog), op)).is_err());
            assert_eq!(changes(&log), Vec::<String>::new());
            let _ = std::fs::remove_dir_all(prog.parent().unwrap());
        }
    }

    #[cfg(unix)]
    #[test]
    fn wifi_turned_off_here_turns_back_on_but_airplane_mode_is_left_alone() {
        // Off then on: NetworkManager saved "off" and set the rfkill block
        // itself, so "on" is fine.
        let (prog, log) = fake("roundtrip", "enabled", "0", 0);
        let switch = prog.parent().unwrap().join("rfkill/rfkill0");
        std::fs::create_dir_all(&switch).unwrap();
        std::fs::write(switch.join("type"), "wlan\n").unwrap();
        std::fs::write(switch.join("soft"), "0\n").unwrap();
        std::fs::write(switch.join("hard"), "0\n").unwrap();
        let nm = || Nmcli::with_program(&prog);
        assert_eq!(wait_done(WifiSwitch::start(nm(), Wifi::Radio(false))), Ok("nmcli"));
        assert_eq!(wait_done(WifiSwitch::start(nm(), Wifi::Radio(true))), Ok("nmcli"));
        assert_eq!(changes(&log).iter().filter(|l| l.starts_with("radio wifi")).count(), 2);
        // Off by NetworkManager, but another tool lifted the kernel block:
        // Stop's "off" would add a block that was not there. Refused.
        assert_eq!(wait_done(WifiSwitch::start(nm(), Wifi::Radio(false))), Ok("nmcli"));
        std::fs::write(switch.join("soft"), "0\n").unwrap();
        let _ = std::fs::remove_file(&log);
        let r = wait_done(WifiSwitch::start(nm(), Wifi::Radio(true)));
        assert!(r.unwrap_err().contains("blocked outside NetworkManager"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
        // Off while the saved setting is on (or the file is missing, which
        // means on): an outside block. Nothing changes.
        for state in [Some("[main]\nWirelessEnabled=true\n"), Some("[main]\n"), None] {
            let (prog, log) = fake("airplane", "disabled", "0", 0);
            let file = prog.parent().unwrap().join("NetworkManager.state");
            match state {
                Some(s) => std::fs::write(&file, s).unwrap(),
                None => std::fs::remove_file(&file).unwrap(),
            }
            // Neither "on" nor "off" (already off, but not saved as off).
            for on in [true, false] {
                let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(on)));
                assert!(
                    r.unwrap_err().contains("blocked outside NetworkManager"),
                    "{state:?} {on}"
                );
            }
            assert_eq!(changes(&log), Vec::<String>::new());
            let _ = std::fs::remove_dir_all(prog.parent().unwrap());
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_network_that_comes_up_while_checking_stops_the_change() {
        // Nothing up when listed; Home comes up during Office's lookup. The
        // rollback planned from the first listing would not restore Home.
        let (prog, log) = fake("racejoin", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        put(
            &dir.join("listing"),
            LISTING.replace("802-11-wireless:yes:activated:wlp1s0", "802-11-wireless:no::"),
        )
        .unwrap();
        std::fs::write(dir.join("up_on_lookup"), "u-home").unwrap();
        let r = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ));
        assert!(r.unwrap_err().contains("changed while checking"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
        // A VPN that comes up during the lookup, Wi-Fi unchanged: refused
        // as it would be had it been up from the start.
        let (prog, log) = fake("racevpn", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("line_on_lookup"), "Work VPN:u-vpn:vpn:yes:activated:wlp1s0\n").unwrap();
        let r = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ));
        assert!(r.unwrap_err().to_lowercase().contains("vpn"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_radio_change_with_networking_off_is_refused() {
        let (prog, log) = fake("netoff", "enabled", "0", 0);
        std::fs::write(prog.parent().unwrap().join("networking"), "disabled\n").unwrap();
        for on in [false, true] {
            let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(on)));
            assert!(r.unwrap_err().contains("networking is turned off"));
        }
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn asking_for_the_network_already_joined_is_fine_under_a_vpn() {
        let (prog, log) = fake("vpnnoop", "enabled", "0", 0);
        let listing = prog.parent().unwrap().join("listing");
        put(&listing, format!("{LISTING}Work VPN:u-vpn:vpn:yes:activated:wlp1s0\n")).unwrap();
        let r = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Home:5G".into()),
        ));
        assert_eq!(r, Ok("nmcli"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_join_that_only_appears_after_stop_is_still_taken_down() {
        // Idle adapter (autoconnect on). NetworkManager accepted the join
        // but shows it only later, after Stop's first look (1.4 s: after
        // the old one-second watch).
        for (delay, up_s) in [("0.5", "5"), ("1.4", "5"), ("2.4", "5"), ("5.6", "9")] {
            let (prog, _log) = fake(&format!("latejoin{delay}"), "enabled", up_s, 0);
            let dir = prog.parent().unwrap();
            let idle = LISTING.replace(
                "Home\\:5G:u-home:802-11-wireless:yes:activated:wlp1s0",
                "Home\\:5G:u-home:802-11-wireless:no::",
            );
            assert_ne!(idle, LISTING);
            put(&dir.join("listing"), idle).unwrap();
            std::fs::write(dir.join("drop_s"), delay).unwrap();
            let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
            let start = Instant::now();
            while !applied(&dir.join("calls")) {
                assert!(start.elapsed() < Duration::from_secs(5));
                std::thread::sleep(Duration::from_millis(5));
            }
            sw.cancel();
            std::thread::sleep(Duration::from_millis(1150));
            let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
            assert!(
                listing.contains("Office:u-office:802-11-wireless:no::"),
                "{delay}: {listing}"
            );
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(unix)]
    #[test]
    fn undoing_radio_on_brings_the_kernel_block_back() {
        for (missed, slow_on) in [(false, false), (true, false), (true, true)] {
            let (prog, log) = fake(&format!("backoff{missed}{slow_on}"), "enabled", "0", 0);
            let dir = prog.parent().unwrap();
            let switch = dir.join("rfkill/rfkill0");
            std::fs::create_dir_all(&switch).unwrap();
            std::fs::write(switch.join("type"), "wlan\n").unwrap();
            std::fs::write(switch.join("soft"), "0\n").unwrap();
            std::fs::write(switch.join("hard"), "0\n").unwrap();
            if missed {
                std::fs::write(dir.join("off_misses_rfkill"), "").unwrap();
            }
            // The corrective "on" takes effect but answers after its limit.
            let limit = if slow_on {
                std::fs::write(dir.join("on_slow_s"), "1").unwrap();
                Duration::from_millis(300)
            } else {
                QUICK
            };
            undo_step(&Nmcli::with_program(&prog), &(Step::RadioOff, limit));
            assert_eq!(
                std::fs::read_to_string(switch.join("soft")).unwrap().trim(),
                "1",
                "{missed} {slow_on}"
            );
            assert!(
                std::fs::read_to_string(dir.join("NetworkManager.state"))
                    .unwrap()
                    .contains("WirelessEnabled=false"),
                "{missed} {slow_on}"
            );
            let want: &[&str] = if missed {
                &["radio wifi off", "radio wifi on", "radio wifi off"]
            } else {
                &["radio wifi off"]
            };
            assert_eq!(changes(&log), want, "{missed} {slow_on}");
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(unix)]
    #[test]
    fn undoing_radio_on_retries_an_off_that_failed() {
        // No rfkill switch at all: only the saved setting shows the radio
        // is still on after a failed "off".
        let (prog, log) = fake("offfails", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::write(dir.join("NetworkManager.state"), "[main]\nWirelessEnabled=true\n").unwrap();
        std::fs::write(dir.join("off_fails_once"), "").unwrap();
        undo_step(&Nmcli::with_program(&prog), &(Step::RadioOff, QUICK));
        assert!(
            std::fs::read_to_string(dir.join("NetworkManager.state"))
                .unwrap()
                .contains("WirelessEnabled=false")
        );
        assert_eq!(changes(&log), ["radio wifi off", "radio wifi off"]);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn undoing_radio_off_asks_again_until_the_radio_is_on() {
        let (prog, log) = fake("onfails", "disabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::write(dir.join("on_fails_once"), "").unwrap();
        undo_step(&Nmcli::with_program(&prog), &(Step::RadioOn, QUICK));
        assert_eq!(std::fs::read_to_string(dir.join("radio")).unwrap().trim(), "enabled");
        assert_eq!(changes(&log), ["radio wifi on", "radio wifi on"]);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn an_unmanaged_interface_brought_up_while_checking_stops_wifi_off() {
        let (prog, log) = fake("unmanagedlate", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::create_dir_all(dir.join("net/wlx00c0ca")).unwrap();
        std::fs::write(dir.join("net/wlx00c0ca/flags"), "0x1003\n").unwrap();
        std::fs::write(
            dir.join("device_states_on_flags"),
            "wlp1s0:wifi:connected\nwlx00c0ca:wifi:unmanaged\n",
        )
        .unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("in use outside NetworkManager"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn an_unmanaged_interface_brought_up_during_the_snapshot_stops_wifi_off() {
        let (prog, log) = fake("unmanagedsnapshot", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::write(dir.join("up_iface_on_snapshot"), "wlx00c0ca").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("in use outside NetworkManager"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn wifi_turned_off_elsewhere_while_checking_stops_wifi_off() {
        let (prog, log) = fake("offelsewhere", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::write(dir.join("radio_off_on_devices"), "").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("changed while checking"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_network_that_comes_up_during_the_last_checks_stops_wifi_off() {
        let (prog, log) = fake("uplate", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        let none_up = LISTING.replace(
            "u-home:802-11-wireless:yes:activated:wlp1s0",
            "u-home:802-11-wireless:no::",
        );
        assert_ne!(none_up, LISTING);
        put(&dir.join("listing"), none_up).unwrap();
        std::fs::write(dir.join("up_on_devices"), "u-home").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("changed while checking"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn wifi_turned_off_elsewhere_during_the_last_listing_stops_wifi_off() {
        let (prog, log) = fake("offlastlisting", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        // Idle adapter: the listing looks the same after the radio goes off.
        let idle = LISTING.replace(
            "u-home:802-11-wireless:yes:activated:wlp1s0",
            "u-home:802-11-wireless:no::",
        );
        put(&dir.join("listing"), idle).unwrap();
        std::fs::write(dir.join("radio_off_on_listing"), "2").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("changed while checking"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_network_that_comes_up_after_the_last_listing_stops_wifi_off() {
        let (prog, log) = fake("upsnapshot", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        let idle = LISTING.replace(
            "u-home:802-11-wireless:yes:activated:wlp1s0",
            "u-home:802-11-wireless:no::",
        );
        put(&dir.join("listing"), idle).unwrap();
        std::fs::write(dir.join("up_on_snapshot"), "u-home").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("changed while checking"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_network_that_moves_to_another_adapter_after_the_last_listing_stops_wifi_off() {
        let (prog, log) = fake("movesnapshot", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        put(
            &dir.join("devices"),
            "enp2s0:ethernet\nwlp1s0:wifi\nwlp2s0:wifi\nlo:loopback\n".into(),
        )
        .unwrap();
        put(
            &dir.join("device_states"),
            "enp2s0:ethernet:connected\nwlp1s0:wifi:connected\nwlp2s0:wifi:disconnected\nlo:loopback:unmanaged\n"
                .into(),
        )
        .unwrap();
        std::fs::write(dir.join("device_on_snapshot"), "wlp2s0").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("changed while checking"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn the_final_snapshot_never_starts_past_the_deadline() {
        let (prog, log) = fake("snapshotlate", "enabled", "0", 0);
        let err = Nmcli::with_program(&prog).snapshot(Instant::now()).unwrap_err();
        assert!(err.contains("too slow"), "{err}");
        assert!(calls(&log).is_empty());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[test]
    fn slow_reads_in_a_row_stop_at_the_deadline() {
        // Each read alone is quick enough; together they are not.
        let start = Instant::now();
        let r = within(start + Duration::from_millis(300), || {
            for _ in 0..3 {
                std::thread::sleep(Duration::from_millis(200));
            }
            Ok(())
        });
        assert_eq!(r, Err(TOO_SLOW.to_string()));
        assert!(start.elapsed() < Duration::from_millis(400), "{:?}", start.elapsed());
        assert_eq!(within(Instant::now() + QUICK, || Ok(7)), Ok(7));
        // Stop ends the wait at once, long before the deadline.
        let stop = AtomicBool::new(false);
        let start = Instant::now();
        std::thread::scope(|sc| {
            sc.spawn(|| {
                std::thread::sleep(Duration::from_millis(100));
                stop.store(true, Ordering::SeqCst);
            });
            let r: Result<u8, String> = within_or_stop(start + QUICK, &stop, || {
                std::thread::sleep(Duration::from_secs(2));
                Ok(1)
            });
            assert_eq!(r, Err(STOPPED_EARLY.to_string()));
        });
        assert!(start.elapsed() < Duration::from_millis(1000));
        let never = AtomicBool::new(false);
        let r: Result<u8, String> = within_or_stop(Instant::now() + Duration::from_millis(100), &never, || {
            std::thread::sleep(Duration::from_secs(1));
            Ok(1)
        });
        assert_eq!(r, Err(TOO_SLOW.to_string()));
    }

    #[cfg(unix)]
    #[test]
    fn a_vpn_that_comes_up_after_the_last_listing_stops_wifi_off() {
        let (prog, log) = fake("vpnsnapshot", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::write(dir.join("line_on_snapshot"), "Work VPN:u-vpn:vpn:yes:activated:\n").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("VPN"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn the_state_file_is_the_one_the_running_networkmanager_uses() {
        let proc = std::env::temp_dir().join(format!("ff-proc-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&proc);
        let ps = |pid: &str, comm: &str, args: &[&str]| {
            let d = proc.join(pid);
            std::fs::create_dir_all(&d).unwrap();
            std::fs::write(d.join("comm"), format!("{comm}\n")).unwrap();
            std::fs::write(d.join("cmdline"), args.join("\0") + "\0").unwrap();
        };
        let default = std::path::Path::new("/var/lib/NetworkManager/NetworkManager.state");
        std::fs::create_dir_all(proc.join("self")).unwrap();
        ps("1", "systemd", &["/sbin/init"]);
        // None visible (hidepid): unknown, refuse.
        assert!(
            daemon_state_file(&proc, default)
                .unwrap_err()
                .contains("no NetworkManager")
        );
        ps("812", "NetworkManager", &["/usr/sbin/NetworkManager", "--no-daemon"]);
        assert_eq!(daemon_state_file(&proc, default).unwrap(), default);
        ps(
            "812",
            "NetworkManager",
            &["/usr/sbin/NetworkManager", "--state-file=/run/nm.state"],
        );
        assert_eq!(
            daemon_state_file(&proc, default).unwrap(),
            PathBuf::from("/run/nm.state")
        );
        ps(
            "812",
            "NetworkManager",
            &["/usr/sbin/NetworkManager", "--state-file", "/srv/nm.state"],
        );
        assert_eq!(
            daemon_state_file(&proc, default).unwrap(),
            PathBuf::from("/srv/nm.state")
        );
        ps(
            "812",
            "NetworkManager",
            &["/usr/sbin/NetworkManager", "--state-file=nm.state"],
        );
        assert!(daemon_state_file(&proc, default).unwrap_err().contains("relative"));
        ps("900", "NetworkManager", &["/usr/sbin/NetworkManager"]);
        assert!(daemon_state_file(&proc, default).unwrap_err().contains("more than one"));
        let _ = std::fs::remove_dir_all(&proc);
    }

    #[cfg(unix)]
    #[test]
    fn an_unreadable_state_file_refuses_wifi_on_from_off() {
        use std::os::unix::fs::PermissionsExt;
        let (prog, log) = fake("statelocked", "disabled", "0", 0);
        let dir = prog.parent().unwrap();
        let locked = dir.join("locked");
        std::fs::create_dir_all(&locked).unwrap();
        std::fs::write(locked.join("NetworkManager.state"), "[main]\nWirelessEnabled=false\n").unwrap();
        std::fs::set_permissions(&locked, std::fs::Permissions::from_mode(0o000)).unwrap();
        let mut nm = Nmcli::with_program(&prog);
        nm.state_file = locked.join("NetworkManager.state");
        if std::fs::read_to_string(&nm.state_file).is_ok() {
            // Running as root: permissions do not apply.
            std::fs::set_permissions(&locked, std::fs::Permissions::from_mode(0o755)).unwrap();
            let _ = std::fs::remove_dir_all(dir);
            return;
        }
        assert!(nm.saved_wifi_setting().is_err());
        let r = wait_done(WifiSwitch::start(nm, Wifi::Radio(true)));
        assert!(
            r.unwrap_err()
                .contains("could not read NetworkManager's saved Wi-Fi setting")
        );
        assert_eq!(changes(&log), Vec::<String>::new());
        std::fs::set_permissions(&locked, std::fs::Permissions::from_mode(0o755)).unwrap();
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn wifi_off_with_two_adapters_connected_is_refused_up_front() {
        let (prog, log) = fake("twoup", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        let two = LISTING.replace(
            "u-office:802-11-wireless:no::",
            "u-office:802-11-wireless:yes:activated:wlp2s0",
        );
        assert_ne!(two, LISTING);
        put(&dir.join("listing"), two).unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("more than one Wi-Fi adapter is connected"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn wifi_on_that_leaves_the_radio_blocked_is_a_failure() {
        let (prog, _log) = fake("onnoop", "disabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::write(dir.join("on_noop"), "").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(true)));
        assert!(r.unwrap_err().contains("did not turn on"));
        assert_eq!(
            std::fs::read_to_string(dir.join("radio")).unwrap_or_default().trim(),
            "disabled"
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn stop_after_wifi_on_needs_no_listing_to_finish() {
        // Undoing Wi-Fi on only turns the radio off: failing listings say
        // nothing about it, so Stop ends once the radio reads off.
        let (prog, _log) = fake("onlistfail", "disabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(true));
        let start = Instant::now();
        while !dir.join("ends").exists()
            || std::fs::read_to_string(dir.join("radio")).unwrap_or_default().trim() != "enabled"
        {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs_f64();
        std::fs::write(dir.join("list_fail_until"), format!("{:.3}", now + 60.0)).unwrap();
        let t = Instant::now();
        sw.cancel();
        let took = t.elapsed();
        let radio = std::fs::read_to_string(dir.join("radio")).unwrap();
        let _ = std::fs::remove_dir_all(dir);
        assert_eq!(radio.trim(), "disabled");
        assert!(took < Duration::from_secs(8), "cancel took {took:?}");
    }

    #[cfg(unix)]
    #[test]
    fn stop_while_waiting_for_wifi_on_skips_to_the_undo() {
        let (prog, log) = fake("onnoopstop", "disabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::write(dir.join("on_noop"), "").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(true));
        // Past the "on", into the wait for the radio to read enabled.
        let start = Instant::now();
        while !changes(&log).contains(&"radio wifi on".to_string()) {
            assert!(start.elapsed() < Duration::from_secs(5), "never applied");
            std::thread::sleep(Duration::from_millis(5));
        }
        std::thread::sleep(Duration::from_millis(300));
        let t = Instant::now();
        sw.cancel();
        let took = t.elapsed();
        // Only the undo's own wait (QUICK, the radio never reads enabled
        // here) remains, not the rest of the apply-side wait on top.
        assert!(took < QUICK + Duration::from_millis(1500), "cancel took {took:?}");
        assert_eq!(
            std::fs::read_to_string(dir.join("radio")).unwrap_or_default().trim(),
            "disabled"
        );
        assert_eq!(changes(&log), ["radio wifi on", "radio wifi off"]);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn wifi_off_that_leaves_the_switch_unblocked_is_undone() {
        let (prog, log) = fake("offhalf", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        let switch = dir.join("rfkill/rfkill0");
        std::fs::create_dir_all(&switch).unwrap();
        std::fs::write(switch.join("type"), "wlan\n").unwrap();
        std::fs::write(switch.join("soft"), "0\n").unwrap();
        std::fs::write(switch.join("hard"), "0\n").unwrap();
        std::fs::write(dir.join("off_misses_rfkill"), "").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("did not turn off fully"));
        // The undo turned the radio back on and rejoined the network.
        assert_eq!(std::fs::read_to_string(dir.join("radio")).unwrap().trim(), "enabled");
        let c = changes(&log);
        assert_eq!(c[0], "radio wifi off");
        assert!(c.contains(&"radio wifi on".to_string()), "{c:?}");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn wifi_off_is_refused_when_the_interfaces_cannot_be_listed() {
        let (prog, log) = fake("nonet", "enabled", "0", 0);
        let dir = prog.parent().unwrap();
        std::fs::remove_dir_all(dir.join("net")).unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
        assert!(r.unwrap_err().contains("could not read the network interfaces"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_monitor_interface_networkmanager_does_not_list_stops_wifi_off() {
        for (flags, refused) in [("0x1003", true), ("0x1002", false)] {
            let (prog, log) = fake(&format!("monitor{refused}"), "enabled", "0", 0);
            let dir = prog.parent().unwrap();
            for dev in ["wlp1s0", "mon0", "enp2s0"] {
                std::fs::create_dir_all(dir.join("net").join(dev)).unwrap();
            }
            // wlp1s0 is managed (listed), enp2s0 is not wireless.
            std::fs::create_dir_all(dir.join("net/wlp1s0/phy80211")).unwrap();
            std::fs::write(dir.join("net/wlp1s0/flags"), "0x1003\n").unwrap();
            std::fs::write(dir.join("net/enp2s0/flags"), "0x1003\n").unwrap();
            std::fs::create_dir_all(dir.join("net/mon0/phy80211")).unwrap();
            std::fs::write(dir.join("net/mon0/flags"), format!("{flags}\n")).unwrap();
            let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
            if refused {
                assert!(
                    r.unwrap_err().contains("mon0 is in use outside NetworkManager"),
                    "{flags}"
                );
                assert_eq!(changes(&log), Vec::<String>::new(), "{flags}");
            } else {
                assert_eq!(r, Ok("nmcli"), "{flags}");
            }
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(unix)]
    #[test]
    fn wifi_off_is_refused_while_an_unmanaged_wifi_interface_is_up() {
        // An access point started by hand on an adapter NetworkManager
        // leaves alone: "off" would close it and nothing reopens it.
        for (flags, refused) in [("0x1003", true), ("0x1002", false), ("", true)] {
            let (prog, log) = fake(&format!("unmanaged{refused}{}", flags.len()), "enabled", "0", 0);
            let dir = prog.parent().unwrap();
            std::fs::write(
                dir.join("device_states"),
                "wlp1s0:wifi:connected\nwlx00c0ca:wifi:unmanaged\np2p-dev-wlp1s0:wifi-p2p:disconnected\n",
            )
            .unwrap();
            if !flags.is_empty() {
                std::fs::create_dir_all(dir.join("net/wlx00c0ca")).unwrap();
                std::fs::write(dir.join("net/wlx00c0ca/flags"), format!("{flags}\n")).unwrap();
            }
            let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false)));
            if refused {
                assert!(
                    r.unwrap_err().contains("wlx00c0ca is in use outside NetworkManager"),
                    "{flags}"
                );
                assert_eq!(changes(&log), Vec::<String>::new(), "{flags}");
            } else {
                assert_eq!(r, Ok("nmcli"), "{flags}");
            }
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(unix)]
    #[test]
    fn the_radio_is_left_alone_when_the_hardware_switch_blocks_it() {
        let (prog, log) = fake("rfkill", "disabled", "0", 0);
        std::fs::write(prog.parent().unwrap().join("hw"), "disabled").unwrap();
        let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(true)));
        assert!(r.unwrap_err().contains("hardware switch"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
        // WIFI-HW enabled (a platform switch wins), but one adapter's own
        // switch is hard-blocked: "on" would not turn it on. Nothing changes.
        for on in [true, false] {
            let (prog, log) = fake("hardone", if on { "disabled" } else { "enabled" }, "0", 0);
            let dir = prog.parent().unwrap();
            std::fs::write(dir.join("NetworkManager.state"), "[main]\nWirelessEnabled=false\n").unwrap();
            for (name, kind, hard) in [
                ("rfkill0", "wlan", "0"),
                ("rfkill1", "wlan", "1"),
                ("rfkill2", "bluetooth", "0"),
            ] {
                let switch = dir.join("rfkill").join(name);
                std::fs::create_dir_all(&switch).unwrap();
                std::fs::write(switch.join("type"), format!("{kind}\n")).unwrap();
                std::fs::write(switch.join("soft"), "1\n").unwrap();
                std::fs::write(switch.join("hard"), format!("{hard}\n")).unwrap();
            }
            let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(on)));
            assert!(r.unwrap_err().contains("hardware switch"), "{on}");
            assert_eq!(changes(&log), Vec::<String>::new(), "{on}");
            // The same switches with no hard block: "on" goes ahead.
            if on {
                std::fs::write(dir.join("rfkill/rfkill1/hard"), "0\n").unwrap();
                let r = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(true)));
                assert_eq!(r, Ok("nmcli"));
            }
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_rejoin_restores_a_profile_still_deactivating_or_on_another_adapter() {
        let (prog, log) = fake("deact", "enabled", "0", 0);
        let listing = prog.parent().unwrap().join("listing");
        let nm = Nmcli::with_program(&prog);
        let step = (
            Step::Rejoin {
                uuid: "u-home".into(),
                device: "wlp1s0".into(),
                wait_s: "0",
                watch: Duration::ZERO,
            },
            QUICK,
        );
        for (line, rejoins) in [
            ("activated:wlp1s0", false),
            ("activating:wlp1s0", false),
            ("deactivating:wlp1s0", true),
            ("activated:wlp9s0", true),
        ] {
            put(&listing, LISTING.replace("activated:wlp1s0", line)).unwrap();
            let _ = std::fs::remove_file(&log);
            undo_step(&nm, &step);
            let rejoined = changes(&log).iter().any(|l| l.contains("connection up uuid u-home"));
            assert_eq!(rejoined, rejoins, "{line}");
        }
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_rejoin_the_adapter_refuses_is_retried_until_it_is_ready() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("refuse", "enabled", "5", 0);
        std::fs::write(prog.parent().unwrap().join("refuse"), "2").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false));
        wait_for_radio_off(&log);
        sw.cancel();
        let ups = changes(&log)
            .iter()
            .filter(|l| *l == "--wait 5 connection up uuid u-home ifname wlp1s0")
            .count();
        assert_eq!(ups, 3, "two refusals, then accepted");
        let listing = std::fs::read_to_string(prog.parent().unwrap().join("listing")).unwrap();
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[cfg(unix)]
    #[test]
    fn a_join_on_an_adapter_the_user_disconnected_is_refused() {
        // Nothing to return to and the adapter's autoconnect is blocked by
        // hand: a failed join would lose that block for good, so refuse.
        let (prog, log) = fake("userdisc", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        put(
            &dir.join("listing"),
            LISTING.replace("802-11-wireless:yes:activated:wlp1s0", "802-11-wireless:no::"),
        )
        .unwrap();
        std::fs::write(dir.join("autoconnect"), "no").unwrap();
        let r = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ));
        assert!(r.unwrap_err().contains("disconnected by hand"));
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_network_dropped_just_after_the_first_look_is_still_rejoined() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("latedrop", "enabled", "5", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        // NetworkManager drops Home only 0.3 s after the join was sent, so
        // the rollback's first look still sees it up.
        std::fs::write(dir.join("drop_s"), "0.3").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        // Past the late drop: what is left is the final state.
        std::thread::sleep(Duration::from_millis(600));
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        assert!(listing.contains("u-office:802-11-wireless:no::"), "{listing}");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_join_networkmanager_carries_out_after_stop_is_still_undone() {
        use freefall_client_core::backend::Pending;
        // NetworkManager switches only this long after the join was sent,
        // after Stop: nmcli is killed only once it shows the join.
        // 5.6 s: past any fixed wait, still inside nmcli's own 14 s.
        for (delay, up_s) in [("1.2", "5"), ("2.4", "5"), ("5.6", "9")] {
            let (prog, log) = fake(&format!("laterjoin{delay}"), "enabled", up_s, 0);
            let dir = prog.parent().unwrap().to_path_buf();
            std::fs::write(dir.join("drop_s"), delay).unwrap();
            let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
            let start = Instant::now();
            while !applied(&log) {
                assert!(start.elapsed() < Duration::from_secs(5));
                std::thread::sleep(Duration::from_millis(5));
            }
            sw.cancel();
            std::thread::sleep(Duration::from_millis(1150));
            let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
            assert!(
                listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
                "{delay}: {listing}"
            );
            assert!(listing.contains("u-office:802-11-wireless:no::"), "{delay}: {listing}");
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_join_nmcli_gave_up_on_is_reversed_when_it_lands_later() {
        use freefall_client_core::backend::Pending;
        // nmcli's own --wait runs out (exit 3) after 0.3 s, before
        // NetworkManager shows the join; it switches at 3 s.
        let (prog, log) = fake("nmtimeout", "enabled", "0.3", 3);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("drop_s"), "3.0").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        let stopping = Instant::now();
        sw.cancel();
        // Stop returns only once the rollback is done (the client may exit
        // then): the join has landed and been reversed by this point.
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-landed"),
            "Stop returned before the late join landed ({:?}): {listing}",
            stopping.elapsed()
        );
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        assert!(listing.contains("u-office:802-11-wireless:no::"), "{listing}");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_timed_out_join_that_lands_later_is_reversed_before_the_failure_is_reported() {
        // No Stop: nmcli's own --wait runs out (exit 3) after 0.3 s, before
        // NetworkManager shows the join; it switches at 3 s.
        let (prog, _log) = fake("nmtimeoutnostop", "enabled", "0.3", 3);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("drop_s"), "3.0").unwrap();
        let err = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ))
        .unwrap_err();
        assert!(
            err.contains("exit status: 3") && !err.contains("may still join"),
            "{err}"
        );
        // Reported only after the late join was reversed: nothing after it.
        std::thread::sleep(Duration::from_millis(1300));
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        assert!(listing.contains("u-office:802-11-wireless:no::"), "{listing}");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_timed_out_join_never_seen_because_every_listing_failed_is_still_reversed() {
        // As above, but no listing succeeds while nmcli runs: the watcher
        // never completes a read, which proves nothing about the join.
        let (prog, _log) = fake("nmblindjoin", "enabled", "0.3", 3);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("drop_s"), "3.0").unwrap();
        std::fs::write(dir.join("blind_join"), "").unwrap();
        let err = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ))
        .unwrap_err();
        assert!(
            err.contains("exit status: 3") && !err.contains("may still join"),
            "{err}"
        );
        std::thread::sleep(Duration::from_millis(1300));
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        assert!(listing.contains("u-office:802-11-wireless:no::"), "{listing}");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_disconnect_networkmanager_carries_out_after_stop_is_still_undone() {
        use freefall_client_core::backend::Pending;
        // NetworkManager drops Home only 2 s after the request, after Stop
        // killed nmcli: Stop does not return before Home is back.
        let (prog, log) = fake("laterdisconnect", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("disconnect_s"), "2").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Disconnect);
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        std::thread::sleep(Duration::from_millis(200));
        sw.cancel();
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        assert!(
            calls(&log).iter().any(|c| c.contains("connection up uuid u-home")),
            "the late disconnect was reversed"
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_radio_off_networkmanager_carries_out_after_stop_is_still_undone() {
        use freefall_client_core::backend::Pending;
        // NetworkManager turns Wi-Fi off only 2 s after the request, after
        // Stop killed nmcli: Stop does not return before Wi-Fi is back on.
        let (prog, log) = fake("lateradiooff", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("off_late_s"), "2").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false));
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        std::thread::sleep(Duration::from_millis(200));
        sw.cancel();
        // Past the late "off": it must have been reversed, not still ahead.
        std::thread::sleep(Duration::from_millis(2500).saturating_sub(start.elapsed()));
        let radio = std::fs::read_to_string(dir.join("radio")).unwrap();
        assert_eq!(radio.trim(), "enabled");
        assert!(
            calls(&log).iter().any(|c| c == "radio wifi on"),
            "the late radio off was reversed"
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_network_dropping_on_its_own_does_not_end_the_watch_for_a_pending_change() {
        use freefall_client_core::backend::Pending;
        // The change lands at 2 s, after Stop; Home drops on its own at
        // 0.1 s, before Stop and before it. That drop is put back, and the watch goes on
        // until the change itself lands and is reversed too.
        for (tag, knob, op) in [
            ("ownradio", "off_late_s", Wifi::Radio(false)),
            ("owndisconnect", "disconnect_s", Wifi::Disconnect),
        ] {
            let (prog, log) = fake(tag, "enabled", "0", 0);
            let dir = prog.parent().unwrap().to_path_buf();
            std::fs::write(dir.join(knob), "2").unwrap();
            std::fs::write(dir.join("home_drop_s"), "0.1").unwrap();
            let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), op);
            let start = Instant::now();
            while !applied(&log) {
                assert!(start.elapsed() < Duration::from_secs(5));
                std::thread::sleep(Duration::from_millis(5));
            }
            std::thread::sleep(Duration::from_millis(400));
            sw.cancel();
            std::thread::sleep(Duration::from_millis(2500).saturating_sub(start.elapsed()));
            let radio = std::fs::read_to_string(dir.join("radio")).unwrap_or_else(|_| "enabled".into());
            assert_eq!(radio.trim(), "enabled", "{tag}");
            let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
            assert!(
                listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
                "{tag}: {listing}"
            );
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_busy_read_after_a_late_disconnect_landed_does_not_end_the_recovery() {
        use freefall_client_core::backend::Pending;
        // The disconnect lands at 2 s, after Stop; the listing right after
        // it is seen to land fails once. Home must still come back.
        let (prog, log) = fake("busyafterno", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("disconnect_s"), "2").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Disconnect);
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        // Armed only after the plan's own autoconnect read.
        std::fs::write(dir.join("busy_after_no"), "").unwrap();
        std::thread::sleep(Duration::from_millis(200));
        sw.cancel();
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_disconnect_that_landed_before_stop_is_put_back_once_listings_work_again() {
        use freefall_client_core::backend::Pending;
        // The disconnect lands at 0.2 s, nmcli answers only at 2.2 s, Stop
        // comes at 0.5 s, and listings fail for 9 s after the landing: the
        // first rejoin gives up, the watch puts Home back afterwards.
        let (prog, log) = fake("landedbeforestop", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("disconnect_s"), "0.2").unwrap();
        std::fs::write(dir.join("nmcli_extra_s"), "2").unwrap();
        std::fs::write(dir.join("list_fail_s"), "9").unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Disconnect);
        let start = Instant::now();
        while !applied(&log) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        std::thread::sleep(Duration::from_millis(500));
        sw.cancel();
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    /// Disconnect, let it finish, then Stop before the result is taken.
    #[cfg(unix)]
    fn stop_after_a_finished_disconnect(tag: &str, knobs: &[(&str, &str)]) -> String {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake(tag, "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        for (k, v) in knobs {
            std::fs::write(dir.join(k), v).unwrap();
        }
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Disconnect);
        let start = Instant::now();
        while !log.with_file_name("ends").exists() || !calls(&log).iter().any(|c| c.starts_with("device disconnect")) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        std::thread::sleep(Duration::from_millis(600));
        sw.cancel();
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        let _ = std::fs::remove_dir_all(dir);
        listing
    }

    #[cfg(unix)]
    #[test]
    fn stop_after_a_finished_disconnect_retries_the_rejoin_once_listings_work_again() {
        // Listings fail for 9 s after the disconnect: the first rejoin's
        // own window passes, the check redoes it afterwards.
        let listing =
            stop_after_a_finished_disconnect("stopafterdone", &[("disconnect_s", "0.1"), ("list_fail_s", "9")]);
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
    }

    #[cfg(unix)]
    #[test]
    fn stop_after_wifi_off_still_rejoins_once_listings_work_again() {
        // Wi-Fi off finished; on Stop listings fail for 12 s, past the
        // rejoin's own window. Once the radio is seen back on, the check
        // keeps time for the rejoin alone, so Home is asked again (#110),
        // even after a radio read that gives no answer.
        let (prog, _log) = fake("offlistfail", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false));
        let start = Instant::now();
        while !dir.join("ends").exists()
            || std::fs::read_to_string(dir.join("radio")).unwrap_or_default().trim() != "disabled"
        {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs_f64();
        std::fs::write(dir.join("list_fail_until"), format!("{:.3}", now + 12.0)).unwrap();
        // One radio read fails too, 2 s before listings work again: the
        // radio already seen back on still needs no time.
        std::fs::write(dir.join("radio_fail_at"), format!("{:.3}", now + 10.0)).unwrap();
        let stopped = Instant::now();
        sw.cancel();
        assert!(stopped.elapsed() < BUDGET + EXIT_SLACK, "{:?}", stopped.elapsed());
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        let radio = std::fs::read_to_string(dir.join("radio")).unwrap();
        let _ = std::fs::remove_dir_all(dir);
        assert_eq!(radio.trim(), "enabled");
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
    }

    #[cfg(unix)]
    #[test]
    fn a_rejoin_stuck_activating_then_failing_is_asked_again() {
        // Home's first rejoin stays activating for 8 s, past its own
        // window, then fails: activating is not back, so it is asked again.
        let listing = stop_after_a_finished_disconnect("rejoinhang", &[("rejoin_hang_s", "8")]);
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
    }

    #[cfg(unix)]
    #[test]
    fn a_network_edited_since_it_connected_is_never_dropped() {
        // Home's saved profile no longer matches what is applied: Stop's
        // rejoin would join the edited network. Every change that drops
        // Home is refused, with nothing sent.
        for (tag, op) in [
            ("editedoff", Wifi::Radio(false)),
            ("editedjoin", Wifi::Connect("Office".into())),
            ("editeddisconnect", Wifi::Disconnect),
        ] {
            let (prog, log) = fake(tag, "enabled", "0", 0);
            let dir = prog.parent().unwrap().to_path_buf();
            std::fs::write(dir.join("edited"), "u-home\n").unwrap();
            let err = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), op)).unwrap_err();
            assert!(err.contains("was edited in Settings"), "{tag}: {err}");
            assert_eq!(changes(&log), Vec::<String>::new(), "{tag}");
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_change_that_drops_a_network_with_no_interface_is_refused() {
        // Without the interface the edited check cannot run, so the join
        // and radio off are refused like Disconnect, with nothing sent.
        for (tag, op) in [
            ("nodevoff", Wifi::Radio(false)),
            ("nodevjoin", Wifi::Connect("Office".into())),
        ] {
            let (prog, log) = fake(tag, "enabled", "0", 0);
            let dir = prog.parent().unwrap().to_path_buf();
            put(
                &dir.join("listing"),
                LISTING.replace(":activated:wlp1s0", ":activated:"),
            )
            .unwrap();
            std::fs::write(dir.join("edited"), "u-home\n").unwrap();
            let err = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), op)).unwrap_err();
            assert!(err.contains("no interface"), "{tag}: {err}");
            assert_eq!(changes(&log), Vec::<String>::new(), "{tag}");
            let _ = std::fs::remove_dir_all(dir);
        }
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn only_the_settings_a_rejoin_uses_count_as_edited() {
        use zbus::zvariant::{OwnedValue, Str};
        let s = |v: &str| OwnedValue::from(Str::from(v.to_string()));
        let mk = |ssid: &str, extra: Option<(&str, OwnedValue)>| {
            let mut w = std::collections::HashMap::new();
            w.insert(
                "ssid".to_string(),
                OwnedValue::try_from(zbus::zvariant::Value::from(ssid.as_bytes().to_vec())).unwrap(),
            );
            w.insert("mode".to_string(), s("infrastructure"));
            let mut c = std::collections::HashMap::new();
            c.insert("uuid".to_string(), s("u-home"));
            if let Some((k, v)) = extra {
                c.insert(k.to_string(), v);
            }
            let mut m = NmSettings::new();
            m.insert("802-11-wireless".to_string(), w);
            m.insert("connection".to_string(), c);
            m
        };
        assert!(!differs(&mk("Home", None), &mk("Home", None)));
        // A timestamp or other bookkeeping does not count.
        assert!(!differs(
            &mk("Home", Some(("timestamp", OwnedValue::from(5u64)))),
            &mk("Home", None)
        ));
        let mut seen = mk("Home", None);
        seen.get_mut("802-11-wireless")
            .unwrap()
            .insert("seen-bssids".into(), s("aa"));
        assert!(!differs(&seen, &mk("Home", None)));
        // Nor does a setting a rejoin does not depend on.
        let mut ip = mk("Home", None);
        ip.insert("ipv4".into(), [("method".to_string(), s("manual"))].into());
        assert!(!differs(&ip, &mk("Home", None)));
        // Any other key in the settings a rejoin uses counts, such as a
        // new PMF requirement in a security setting only one side has.
        let mut pmf = mk("Home", None);
        pmf.insert(
            "802-11-wireless-security".into(),
            [("pmf".to_string(), OwnedValue::from(3i32))].into(),
        );
        assert!(differs(&pmf, &mk("Home", None)));
        assert!(differs(&mk("Home", None), &mk("Home2", None)));
        // A band or channel set since it joined counts.
        let mut band = mk("Home", None);
        band.get_mut("802-11-wireless").unwrap().insert("band".into(), s("a"));
        assert!(differs(&band, &mk("Home", None)));
        let mut channel = mk("Home", None);
        channel
            .get_mut("802-11-wireless")
            .unwrap()
            .insert("channel".into(), OwnedValue::from(36u32));
        assert!(differs(&channel, &mk("Home", None)));
        // A newly set or changed adapter binding counts.
        assert!(differs(
            &mk("Home", Some(("interface-name", s("wlp2s0")))),
            &mk("Home", None)
        ));
        assert!(differs(
            &mk("Home", Some(("interface-name", s("wlp2s0")))),
            &mk("Home", Some(("interface-name", s("wlp1s0"))))
        ));
        let mut no_mode = mk("Home", None);
        no_mode.get_mut("802-11-wireless").unwrap().remove("mode");
        assert!(differs(&no_mode, &mk("Home", None)));
    }

    #[cfg(unix)]
    #[test]
    fn disconnect_is_refused_when_the_adapter_already_has_autoconnect_off() {
        let (prog, log) = fake("autooffdisconnect", "enabled", "0", 0);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("autoconnect"), "no").unwrap();
        let err = wait_done(WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Disconnect)).unwrap_err();
        assert!(err.contains("automatic joining is off"), "{err}");
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_late_join_that_fails_between_reads_still_gets_the_old_network_back() {
        // nmcli gives up (exit 3) at 0.3 s; at 3 s NetworkManager drops Home
        // and the join is already failing (deactivating) by the next read:
        // never seen up, yet Home is gone and must come back.
        let (prog, _log) = fake("latefail", "enabled", "0.3", 3);
        let dir = prog.parent().unwrap().to_path_buf();
        std::fs::write(dir.join("drop_s"), "3.0").unwrap();
        std::fs::write(dir.join("late_state"), "deactivating").unwrap();
        let err = wait_done(WifiSwitch::start(
            Nmcli::with_program(&prog),
            Wifi::Connect("Office".into()),
        ))
        .unwrap_err();
        assert!(!err.contains("may still join"), "{err}");
        std::thread::sleep(Duration::from_millis(1300));
        let listing = std::fs::read_to_string(dir.join("listing")).unwrap();
        assert!(
            listing.contains("u-home:802-11-wireless:yes:activated:wlp1s0"),
            "{listing}"
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[cfg(unix)]
    #[test]
    fn profiles_still_disconnecting_are_neither_restored_nor_watched() {
        let (prog, log) = fake("deactivating", "enabled", "0", 0);
        let listing = prog.parent().unwrap().join("listing");
        let nm = Nmcli::with_program(&prog);
        let leaving = LISTING.replace("yes:activated:wlp1s0", "yes:deactivating:wlp1s0");
        let stop = AtomicBool::new(false);
        let deadline = Instant::now() + BUDGET;
        // Radio off while Home is going down: Stop would not rejoin it.
        put(&listing, leaving.clone()).unwrap();
        let Ok(Plan::Change { undo, .. }) = plan(&nm, &Wifi::Radio(false), &stop, deadline) else {
            panic!("radio off is a change")
        };
        assert_eq!(undo, vec![(Step::RadioOn, QUICK)]);
        // Disconnect: nothing connected.
        let err = plan(&nm, &Wifi::Disconnect, &stop, deadline).unwrap_err();
        assert!(err.contains("not connected"), "{err}");
        // Joining the profile that is going down: refused, not watched.
        let err = plan(&nm, &Wifi::Connect("Home:5G".into()), &stop, deadline).unwrap_err();
        assert!(err.contains("still disconnecting"), "{err}");
        // While it is activating, it is watched.
        put(
            &listing,
            LISTING.replace("yes:activated:wlp1s0", "yes:activating:wlp1s0"),
        )
        .unwrap();
        assert_eq!(
            plan(&nm, &Wifi::Connect("Home:5G".into()), &stop, deadline),
            Ok(Plan::Observe { uuid: "u-home".into() })
        );
        assert_eq!(changes(&log), Vec::<String>::new());
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }
}
