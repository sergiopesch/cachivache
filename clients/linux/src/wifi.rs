//! `wifi` lines through NetworkManager's `nmcli`: the radio on or off, and
//! joining or leaving a *saved* Wi-Fi connection by name. Never creates a
//! connection, scans for new networks or asks for a password, so a network
//! the user never joined in GNOME's settings cannot be reached from here.
//! Plain std, so it also builds in the Windows cross-check.
//!
//! Every change runs on a worker thread as a [`Pending`], so the session
//! keeps reading the stop shortcut. Stopped before the change, nothing
//! happens; stopped while or after it ran, it is undone (radio back to its
//! old state, the joined network left and the one it replaced rejoined,
//! the left network joined again). A
//! join that times out is undone too, since NetworkManager would otherwise
//! finish it after the step reported failure.

use std::ffi::OsString;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use freefall_client_core::backend::Pending;
use freefall_client_core::lines::Wifi;

const WIFI_TYPE: &str = "802-11-wireless";
/// Listing and the radio answer at once.
const QUICK: Duration = Duration::from_secs(3);
/// `nmcli --wait` for activation, and our own hard limit a little past it.
const JOIN_WAIT_S: u64 = 20;
const JOIN: Duration = Duration::from_secs(JOIN_WAIT_S + 5);
const MAX_LISTED: usize = 10;
/// How long Stop waits for a rollback to finish before the client may exit.
const ROLLBACK_WAIT: Duration = Duration::from_secs(5);

#[derive(Debug, Clone)]
pub struct Nmcli {
    program: PathBuf,
    /// Tests shorten every limit to this.
    cap: Option<Duration>,
}

impl Default for Nmcli {
    fn default() -> Self {
        Nmcli {
            program: "nmcli".into(),
            cap: None,
        }
    }
}

impl Nmcli {
    pub fn with_program(program: impl Into<PathBuf>) -> Self {
        Nmcli {
            program: program.into(),
            cap: None,
        }
    }

    /// Cap every wait (tests).
    pub fn with_cap(mut self, cap: Duration) -> Self {
        self.cap = Some(cap);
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
        let wait = self.cap.map_or(wait, |c| c.min(wait));
        let args: Vec<OsString> = args.iter().map(OsString::from).collect();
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
        let [name, uuid, kind, active, state] = f.as_slice() else {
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
        });
    }
    Ok(saved)
}

const LISTING_ARGS: [&str; 5] = ["-t", "-f", "NAME,UUID,TYPE,ACTIVE,STATE", "connection", "show"];

fn words(s: &str) -> Vec<String> {
    s.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .map(String::from)
        .collect()
}

/// The saved network `query` names: the whole name, then the one name that
/// contains every word of it. Anything unclear fails and lists the saved
/// networks (at most ten), so the model can retry with an exact name.
pub fn pick_network<'a>(saved: &'a [Saved], query: &str) -> Result<&'a Saved, String> {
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
    let q = words(query);
    if q.is_empty() {
        return Err(format!("wifi_failed: name a saved network: {}", listed()));
    }
    let pick = |found: Vec<&'a Saved>| -> Option<Result<&'a Saved, String>> {
        match found.as_slice() {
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
    // The literal name first, so "Office-Guest" can pick that profile even
    // when "Office Guest" is saved too; then ignoring case; then words.
    let literal = query.trim();
    if let Some(r) = pick(saved.iter().filter(|s| s.name == literal).collect()) {
        return r;
    }
    if let Some(r) = pick(
        saved
            .iter()
            .filter(|s| s.name.to_lowercase() == literal.to_lowercase())
            .collect(),
    ) {
        return r;
    }
    if let Some(r) = pick(saved.iter().filter(|s| words(&s.name) == q).collect()) {
        return r;
    }
    let all_words = saved
        .iter()
        .filter(|s| {
            let w = words(&s.name);
            q.iter().all(|x| w.contains(x))
        })
        .collect();
    if let Some(r) = pick(all_words) {
        return r;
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
    /// Run `apply`; on Stop (or a timed-out apply) run `undo`, in order.
    Change {
        apply: Vec<String>,
        undo: Vec<Vec<String>>,
        wait: Duration,
    },
}

fn refs(v: &[String]) -> Vec<&str> {
    v.iter().map(String::as_str).collect()
}

fn args(a: &[&str]) -> Vec<String> {
    a.iter().map(|s| s.to_string()).collect()
}

/// Read the state `op` depends on and decide what to run.
fn plan(nm: &Nmcli, op: &Wifi, stop: &AtomicBool) -> Result<Plan, String> {
    let nm = |args: &[&str], wait| nm.run_until(args, wait, Some(stop)).map_err(String::from);
    match op {
        Wifi::Radio(on) => {
            let state = nm(&["-t", "-f", "WIFI", "radio"], QUICK)?;
            let was_on = match state.trim() {
                "enabled" => true,
                "disabled" => false,
                other => return Err(format!("wifi_failed: unexpected radio state {other:?}")),
            };
            if was_on == *on {
                return Ok(Plan::Nothing);
            }
            let word = |on: bool| if on { "on" } else { "off" };
            Ok(Plan::Change {
                apply: args(&["radio", "wifi", word(*on)]),
                undo: vec![args(&["radio", "wifi", word(was_on)])],
                wait: QUICK,
            })
        }
        Wifi::Connect(name) => {
            let saved = saved_wifi(&nm(&LISTING_ARGS, QUICK)?)?;
            let net = pick_network(&saved, name)?;
            if net.connected {
                return Ok(Plan::Nothing);
            }
            // Joining can drop the network in use first: on Stop, leave the
            // new one and bring the old one back (it may not autoconnect).
            let mut undo = vec![args(&["connection", "down", "uuid", &net.uuid])];
            undo.extend(
                saved
                    .iter()
                    .filter(|s| s.active && s.uuid != net.uuid)
                    .map(|s| args(&["--wait", "0", "connection", "up", "uuid", &s.uuid])),
            );
            let wait = JOIN_WAIT_S.to_string();
            Ok(Plan::Change {
                apply: args(&["--wait", &wait, "connection", "up", "uuid", &net.uuid]),
                undo,
                wait: JOIN,
            })
        }
        Wifi::Disconnect => {
            let saved = saved_wifi(&nm(&LISTING_ARGS, QUICK)?)?;
            let active: Vec<&Saved> = saved.iter().filter(|s| s.active).collect();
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
            Ok(Plan::Change {
                apply: args(&["connection", "down", "uuid", &net.uuid]),
                // `--wait 0`: ask NetworkManager and return, so Stop is quick.
                undo: vec![args(&["--wait", "0", "connection", "up", "uuid", &net.uuid])],
                wait: QUICK,
            })
        }
    }
}

enum State {
    /// Reading the radio or the saved networks: nothing changed yet.
    Finding,
    /// The change is running.
    Applying,
    Done(Result<&'static str, String>),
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
}

fn lock(m: &Mutex<State>) -> MutexGuard<'_, State> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl WifiSwitch {
    pub fn start(nm: Nmcli, op: Wifi) -> Self {
        let state = Arc::new(Mutex::new(State::Finding));
        let shared = state.clone();
        let stop = Arc::new(AtomicBool::new(false));
        let stopping = stop.clone();
        let finished = crate::tool::Finished::default();
        let guard = finished.guard();
        std::thread::spawn(move || {
            let _guard = guard;
            let planned = plan(&nm, &op, &stopping);
            let (apply, undo, wait) = {
                let mut st = lock(&shared);
                if matches!(*st, State::Stopped) {
                    return;
                }
                match planned {
                    Ok(Plan::Nothing) => {
                        *st = State::Done(Ok("nmcli"));
                        return;
                    }
                    Ok(Plan::Change { apply, undo, wait }) => {
                        *st = State::Applying;
                        (apply, undo, wait)
                    }
                    Err(e) => {
                        *st = State::Done(Err(e));
                        return;
                    }
                }
            };
            // Stop kills this call at once; the undo below then runs.
            let result = nm.run_until(&refs(&apply), wait, Some(&stopping));
            // A killed call can still be finished by NetworkManager: put
            // things back before reporting, so nothing lands after a failure.
            // Our watchdog, or nmcli's own `--wait` running out (exit 3,
            // whatever it printed on stderr).
            let timed_out = result.as_ref().is_err_and(|f| f.timed_out || f.code == Some(3));
            let result = result.map_err(String::from);
            let undo_all = || {
                for step in &undo {
                    let _ = nm.run(&refs(step), QUICK);
                }
            };
            if timed_out {
                undo_all();
            }
            let mut st = lock(&shared);
            if matches!(*st, State::Stopped) {
                drop(st);
                if !timed_out {
                    undo_all();
                }
                return;
            }
            *st = State::Done(result.map(|_| "nmcli"));
        });
        WifiSwitch { state, stop, finished }
    }
}

impl Pending for WifiSwitch {
    fn poll(&mut self) -> Option<Result<&'static str, String>> {
        let mut st = lock(&self.state);
        match std::mem::replace(&mut *st, State::Taken) {
            State::Done(r) => Some(r),
            other => {
                *st = other;
                None
            }
        }
    }

    fn cancel(&mut self) {
        let stopped = {
            let mut st = lock(&self.state);
            let running = matches!(*st, State::Finding | State::Applying);
            if running {
                *st = State::Stopped;
            }
            running
        };
        if stopped {
            self.stop.store(true, Ordering::SeqCst);
            // Do not return (and let the client exit) before the undo has
            // run: a killed join could otherwise still land.
            self.finished.wait(ROLLBACK_WAIT);
        }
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
Home\\:5G:u-home:802-11-wireless:yes:activated
Wired connection 1:u-wired:802-3-ethernet:yes:activated
Office Guest:u-guest:802-11-wireless:no:
Office:u-office-eth:802-3-ethernet:no:
Office:u-office:802-11-wireless:no:
docker0:u-docker:bridge:yes:activated
";

    fn saved(name: &str, uuid: &str, active: bool) -> Saved {
        Saved {
            name: name.into(),
            uuid: uuid.into(),
            active,
            connected: active,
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
                saved("Office", "u-office", false)
            ]
        );
    }

    #[test]
    fn picks_a_saved_network_by_name_and_never_guesses() {
        let s = saved_wifi(LISTING).unwrap();
        assert_eq!(pick_network(&s, "office").map(|n| &n.name[..]), Ok("Office"));
        assert_eq!(
            pick_network(&s, "Office guest").map(|n| &n.name[..]),
            Ok("Office Guest")
        );
        assert_eq!(pick_network(&s, "guest").map(|n| &n.name[..]), Ok("Office Guest"));
        assert_eq!(pick_network(&s, "home 5g").map(|n| &n.name[..]), Ok("Home:5G"));
        let err = pick_network(&s, "cafe").unwrap_err();
        assert!(
            err.contains("no saved Wi-Fi network matches") && err.contains("\"Office\""),
            "{err}"
        );
        assert!(pick_network(&[], "x").unwrap_err().contains("no saved Wi-Fi networks"));
        let two = vec![saved("Lab North", "a", false), saved("Lab South", "b", false)];
        assert!(pick_network(&two, "lab").unwrap_err().contains("several"));
    }

    /// A fake nmcli: logs calls, prints `LISTING` and the radio state from
    /// files, and sleeps `up_s` in `connection up`.
    #[cfg(unix)]
    fn fake(tag: &str, radio: &str, up_s: &str, up_exit: u8) -> (PathBuf, PathBuf) {
        use std::os::unix::fs::PermissionsExt;
        let dir = std::env::temp_dir().join(format!("freefall-nmcli-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("listing"), LISTING).unwrap();
        let log = dir.join("calls");
        let body = format!(
            "echo \"$@\" >> '{log}'\n\
             case \"$*\" in\n\
               *radio) echo {radio} ;;\n\
               *'connection show') cat '{listing}' ;;\n\
               *'--wait 20 connection up'*) sleep {up_s}; [ {up_exit} -ne 0 ] && echo 'Error: Timeout expired (20 seconds)' >&2; exit {up_exit} ;;\n\
             esac",
            log = log.display(),
            listing = dir.join("listing").display()
        );
        let prog = dir.join("nmcli");
        std::fs::write(&prog, format!("#!/bin/sh\n{body}\n")).unwrap();
        std::fs::set_permissions(&prog, std::fs::Permissions::from_mode(0o755)).unwrap();
        (prog, log)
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
            let r = wait_done(WifiSwitch::start(nm.clone(), op));
            (r, calls(&log))
        };
        assert_eq!(
            run(Wifi::Radio(false)),
            (Ok("nmcli"), vec!["-t -f WIFI radio".into(), "radio wifi off".into()])
        );
        // Already on: nothing to change.
        assert_eq!(run(Wifi::Radio(true)), (Ok("nmcli"), vec!["-t -f WIFI radio".into()]));
        let (r, c) = run(Wifi::Connect("office".into()));
        assert_eq!(r, Ok("nmcli"));
        assert_eq!(
            c.last().map(String::as_str),
            Some("--wait 20 connection up uuid u-office")
        );
        // Already joined: nothing to change.
        let (r, c) = run(Wifi::Connect("Home 5G".into()));
        assert_eq!((r, c.len()), (Ok("nmcli"), 1));
        let (r, c) = run(Wifi::Disconnect);
        assert_eq!(r, Ok("nmcli"));
        assert_eq!(c.last().map(String::as_str), Some("connection down uuid u-home"));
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
        while !calls(&log).iter().any(|l| l.contains("connection up")) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        std::thread::sleep(Duration::from_millis(900));
        assert_eq!(sw.poll(), None, "a stopped join reports nothing");
        assert_eq!(
            calls(&log).last().map(String::as_str),
            Some("--wait 0 connection up uuid u-home")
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
        let nm = Nmcli::with_program(&prog).with_cap(Duration::from_millis(150));
        let err = wait_done(WifiSwitch::start(nm, Wifi::Connect("Office".into()))).unwrap_err();
        assert!(err.contains("did not answer"), "{err}");
        assert_eq!(
            calls(&log).last().map(String::as_str),
            Some("--wait 0 connection up uuid u-home")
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
        while !calls(&log).iter().any(|l| l.contains("connection up")) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        let t = Instant::now();
        sw.cancel();
        // The client may exit right after cancel: the undo must be done by now.
        assert!(t.elapsed() < Duration::from_secs(2), "Stop waited {:?}", t.elapsed());
        assert_eq!(
            calls(&log).last().map(String::as_str),
            Some("--wait 0 connection up uuid u-home")
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[test]
    fn a_literal_name_wins_over_a_lookalike() {
        let s = vec![saved("Office-Guest", "a", false), saved("Office Guest", "b", false)];
        assert_eq!(pick_network(&s, "Office-Guest").map(|n| &n.uuid[..]), Ok("a"));
        assert_eq!(pick_network(&s, "office guest").map(|n| &n.uuid[..]), Ok("b"));
        // Same literal name twice: still refused.
        let dup = vec![saved("Lab", "a", false), saved("Lab", "b", false)];
        assert!(pick_network(&dup, "Lab").unwrap_err().contains("several"));
    }

    #[cfg(unix)]
    #[test]
    fn a_join_still_activating_is_joined_and_stop_restores_the_network_it_replaced() {
        use freefall_client_core::backend::Pending;
        let (prog, log) = fake("restore", "enabled", "5", 0);
        let listing = prog.parent().unwrap().join("listing");
        // Office is mid-activation: not a no-op.
        std::fs::write(
            &listing,
            LISTING.replace(
                "Office:u-office:802-11-wireless:no:",
                "Office:u-office:802-11-wireless:yes:activating",
            ),
        )
        .unwrap();
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Connect("Office".into()));
        let start = Instant::now();
        while !calls(&log).iter().any(|l| l.contains("connection up")) {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(5));
        }
        sw.cancel();
        let c = calls(&log);
        let n = c.len();
        assert_eq!(
            &c[n - 2..],
            ["connection down uuid u-office", "--wait 0 connection up uuid u-home"],
            "{c:?}"
        );
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }

    #[test]
    fn odd_listings_fail_instead_of_guessing() {
        // A localized or unknown ACTIVE value is never taken as "no".
        let err = saved_wifi("Home:u:802-11-wireless:sí:activated\n").unwrap_err();
        assert!(err.contains("unexpected nmcli ACTIVE"), "{err}");
        assert!(saved_wifi("Home:802-11-wireless:yes\n").is_err(), "old field layout");
        // A wired profile with the same name never shadows the Wi-Fi one.
        let s = saved_wifi(LISTING).unwrap();
        assert_eq!(pick_network(&s, "Office").map(|n| &n.uuid[..]), Ok("u-office"));
    }

    #[cfg(unix)]
    #[test]
    fn nmcli_runs_in_the_c_locale_and_its_own_wait_timeout_is_undone() {
        let (prog, log) = fake("locale", "enabled", "0", 3);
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
        assert!(err.contains("exit status: 3") && err.ends_with("(20 seconds)"), "{err}");
        assert_eq!(
            calls(&log).last().map(String::as_str),
            Some("--wait 0 connection up uuid u-home"),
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
        std::fs::write(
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
    fn a_stop_after_turning_the_radio_off_turns_it_back_on() {
        let (prog, log) = fake("radio", "enabled", "0", 0);
        let mut sw = WifiSwitch::start(Nmcli::with_program(&prog), Wifi::Radio(false));
        let start = Instant::now();
        // Cancel once the change was sent (the fake answers at once, so the
        // switch may already be done: then nothing is undone and that is right).
        while !calls(&log).iter().any(|l| l == "radio wifi off") {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(1));
        }
        sw.cancel();
        std::thread::sleep(Duration::from_millis(300));
        let c = calls(&log);
        match sw.poll() {
            None => assert_eq!(c.last().map(String::as_str), Some("radio wifi on"), "{c:?}"),
            Some(r) => assert_eq!((r, c.last().map(String::as_str)), (Ok("nmcli"), Some("radio wifi off"))),
        }
        let _ = std::fs::remove_dir_all(prog.parent().unwrap());
    }
}
